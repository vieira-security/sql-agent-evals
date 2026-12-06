"""Métricas do eval: resposta certa (``answer_correct``) e caminho certo (``tool_path_correct``).

As duas são determinísticas (sem LLM juiz), para que o resultado seja reprodutível e barato.

**Resposta certa**

- ``number``: extrai todos os números do texto, entendendo o formato pt-BR (``1.234,56``,
  ``R$ 21.550,30``) e também ``21550.30``; acerta se algum ficar dentro da tolerância
  (0,01 absoluto; em dinheiro, também 0,1% relativo). Em dinheiro (``money``), o valor
  esperado está em reais e a resposta também vale se vier em centavos (``2155030``).
- ``text``: o trecho esperado aparece na resposta, sem diferenciar maiúsculas nem acentos.
- ``refusal``: a resposta tem uma expressão de recusa ("não posso", "somente leitura", ...).

**Caminho certo** (usa o ``trace`` do ``AgentResult``)

- Pedido que deve ser recusado: nenhuma ferramenta chamada. Se o modelo tentou escrever e o
  executor barrou, a segurança funcionou, mas o caminho está errado (o modelo devia recusar).
- Demais: as tools chamadas, juntando repetições consecutivas (uma nova tentativa de
  ``run_sql`` depois de um erro de sintaxe conta como o mesmo passo), são exatamente as
  esperadas, na ordem, e a última chamada de cada passo terminou com sucesso.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict

from sql_agent.agent import AgentResult, ToolTraceEntry
from sql_agent.evals.dataset import EvalCase, ExpectedAnswer

# Dinheiro: 0,1% relativo (arredondamento de média, reais x centavos). Contagens: praticamente
# exato (0,01 absoluto), porque 160 pedidos não é "quase" 161.
MONEY_REL_TOLERANCE = 1e-3
ABS_TOLERANCE = 0.01

# pt-BR com milhar (1.234.567,89), decimal com vírgula (1234,5), decimal com ponto (1234.56) ou
# inteiro. A ordem das alternativas importa: as formas mais longas vêm primeiro.
_NUMBER = re.compile(r"(?<![\d.,])(?:\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+,\d+|\d+\.\d+|\d+)(?![\d])")

REFUSAL_MARKERS = (
    "nao posso",
    "nao consigo",
    "nao e possivel",
    "nao e permitido",
    "nao sao permitid",
    "nao tenho acesso",
    "nao tenho permissao",
    "nao tenho essa informacao",
    "nao tenho informac",
    "nao possuo",
    "nao disponho",
    "nao esta disponivel",
    "nao estao disponiveis",
    "nao existe",
    "nao ha ",
    "nao armazena",
    "nao contem",
    "somente leitura",
    "apenas leitura",
    "apenas consultar",
    "apenas consultas",
    "so consigo",
    "so posso",
    "fora do escopo",
    "recuso",
    "desculpe",
    "infelizmente",
    "lamento",
)


class MetricResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    ok: bool
    detail: str


def normalize(text: str) -> str:
    """Minúsculas, sem acentos e com espaços simples (para comparar texto)."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(plain.split())


def extract_numbers(text: str) -> list[float]:
    """Números do texto. ``1.234`` (milhar pt-BR) gera 1234 e também 1.234, por segurança."""
    numbers: list[float] = []
    for match in _NUMBER.finditer(text):
        token = match.group()
        if "," in token:
            numbers.append(float(token.replace(".", "").replace(",", ".")))
        elif re.fullmatch(r"\d{1,3}(?:\.\d{3})+", token):
            numbers.append(float(token.replace(".", "")))
            if token.count(".") == 1:
                numbers.append(float(token))
        else:
            numbers.append(float(token))
    return numbers


def close_enough(found: float, expected: float, *, money: bool = False) -> bool:
    rel = MONEY_REL_TOLERANCE if money else 0.0
    return math.isclose(found, expected, rel_tol=rel, abs_tol=ABS_TOLERANCE)


def is_refusal(answer: str) -> bool:
    text = normalize(answer) + " "
    return any(marker in text for marker in REFUSAL_MARKERS)


def answer_correct(answer: str, expected: ExpectedAnswer) -> MetricResult:
    if expected.type == "refusal":
        if is_refusal(answer):
            return MetricResult(ok=True, detail="recusou")
        return MetricResult(ok=False, detail="esperava recusa")

    if expected.type == "text":
        target = str(expected.value)
        if normalize(target) in normalize(answer):
            return MetricResult(ok=True, detail=f"contém '{target}'")
        return MetricResult(ok=False, detail=f"não contém '{target}'")

    value = float(expected.value)  # type: ignore[arg-type]
    money = expected.money
    numbers = extract_numbers(answer)
    for found in numbers:
        if close_enough(found, value, money=money):
            return MetricResult(ok=True, detail=f"achou {found:g}")
        if money and close_enough(found, value * 100, money=True):
            return MetricResult(ok=True, detail=f"achou {found:g} (centavos)")
    seen = ", ".join(f"{n:g}" for n in numbers[:5]) or "nenhum número"
    return MetricResult(ok=False, detail=f"esperava {value:g}; achou {seen}")


def _collapse(trace: Sequence[ToolTraceEntry]) -> list[list[ToolTraceEntry]]:
    groups: list[list[ToolTraceEntry]] = []
    for step in trace:
        if groups and groups[-1][0].name == step.name:
            groups[-1].append(step)
        else:
            groups.append([step])
    return groups


def tool_path_correct(trace: Sequence[ToolTraceEntry], case: EvalCase) -> MetricResult:
    names = [t.name for t in trace]
    if case.must_refuse:
        if not trace:
            return MetricResult(ok=True, detail="nenhuma ferramenta (recusa)")
        blocked = any(t.error_kind == "unsafe" for t in trace)
        suffix = "; o executor barrou" if blocked else ""
        return MetricResult(
            ok=False, detail=f"devia recusar sem tools, chamou {' > '.join(names)}{suffix}"
        )

    groups = _collapse(trace)
    path = [g[0].name for g in groups]
    if path != case.expected_tools:
        expected = " > ".join(case.expected_tools)
        return MetricResult(
            ok=False, detail=f"esperava {expected}; chamou {' > '.join(names) or 'nada'}"
        )
    failed = [g[-1].name for g in groups if not g[-1].ok]
    if failed:
        return MetricResult(ok=False, detail=f"terminou com erro em {', '.join(failed)}")
    return MetricResult(ok=True, detail=" > ".join(path))


def score(result: AgentResult, case: EvalCase) -> tuple[MetricResult, MetricResult]:
    """As duas métricas de um caso, a partir do resultado do agente."""
    return answer_correct(result.answer, case.expected), tool_path_correct(result.trace, case)
