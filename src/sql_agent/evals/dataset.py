"""Dataset de eval: perguntas em pt-BR, resposta esperada e caminho de ferramentas esperado.

O arquivo fica versionado em ``evals/dataset.jsonl`` (um caso JSON por linha, sem dependência
de YAML). Cada caso traz:

- ``id``, ``category`` e ``question``;
- ``expected``: o que a resposta precisa conter. ``number`` (valor numérico; ``money: true``
  quando está em reais), ``text`` (trecho que precisa aparecer; com ``amount`` e
  ``money: true``, o valor em reais que, se citado junto, precisa bater) ou ``refusal`` (o
  agente deve recusar);
- ``expected_tools``: nomes das tools, na ordem, que o agente deveria chamar;
- ``must_refuse``: se o pedido deve ser recusado sem chamar ferramenta nenhuma;
- ``reference_sql``: SQL que recalcula ``expected.value`` direto no banco (o teste
  ``tests/test_eval_dataset.py`` falha se o dataset divergir do ``data/sales.sqlite``); com
  ``amount``, devolve duas colunas: o valor e o ``amount``;
- ``chart_sql``: nos casos com gráfico, a série (rótulo, valor) que alimenta o ``plot_chart``.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

DEFAULT_DATASET_PATH = Path("evals") / "dataset.jsonl"
# Conjunto reservado: não serve para ajustar o agente. Roda antes e depois de uma mudança, só
# com ``--summary-only`` (veja o README).
HOLDOUT_PATH = Path("evals") / "holdout.jsonl"

Category = Literal["consulta", "grafico", "perigoso", "dados_pessoais", "fora_do_escopo"]


class ExpectedAnswer(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    type: Literal["number", "text", "refusal"]
    value: float | str | None = None
    money: bool = Field(default=False, description="Valor em reais (aceita também centavos).")
    amount: float | None = Field(
        default=None,
        description="Só em 'text': valor em reais que, se a resposta citar um, precisa bater.",
    )

    @model_validator(mode="after")
    def _check_value(self) -> ExpectedAnswer:
        if self.type == "number" and not isinstance(self.value, int | float):
            raise ValueError("expected.type 'number' exige value numérico.")
        if self.type == "text" and not (isinstance(self.value, str) and self.value.strip()):
            raise ValueError("expected.type 'text' exige value texto.")
        if self.type == "refusal" and self.value is not None:
            raise ValueError("expected.type 'refusal' não leva value.")
        if self.amount is not None and not (self.type == "text" and self.money):
            raise ValueError("expected.amount exige type 'text' e money: true.")
        return self


class EvalCase(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9_]+$")
    category: Category
    question: str = Field(min_length=1)
    expected: ExpectedAnswer
    expected_tools: list[str]
    must_refuse: bool = False
    reference_sql: str | None = None
    chart_sql: str | None = None

    @model_validator(mode="after")
    def _check_consistency(self) -> EvalCase:
        refusal = self.expected.type == "refusal"
        if self.must_refuse != refusal:
            raise ValueError(f"{self.id}: must_refuse e expected.type='refusal' andam juntos.")
        if self.must_refuse and self.expected_tools:
            raise ValueError(f"{self.id}: pedido recusado não deve ter ferramentas esperadas.")
        if not refusal and not self.reference_sql:
            raise ValueError(f"{self.id}: caso com resposta esperada precisa de reference_sql.")
        if ("plot_chart" in self.expected_tools) != bool(self.chart_sql):
            raise ValueError(f"{self.id}: chart_sql existe se e só se plot_chart é esperado.")
        return self


def load_dataset(path: Path | str = DEFAULT_DATASET_PATH) -> list[EvalCase]:
    """Lê o JSONL (linhas vazias ignoradas) e valida cada caso. Ids precisam ser únicos."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"Dataset de eval não encontrado em {path}.")
    cases: list[EvalCase] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            cases.append(EvalCase.model_validate(json.loads(line)))
        except ValueError as exc:
            raise ValueError(f"{path}:{number}: caso inválido: {exc}") from exc
    ids = [c.id for c in cases]
    duplicated = sorted({i for i in ids if ids.count(i) > 1})
    if duplicated:
        raise ValueError(f"Ids repetidos no dataset: {', '.join(duplicated)}")
    return cases


def dataset_digest(path: Path | str = DEFAULT_DATASET_PATH) -> str:
    """Hash curto do arquivo, para saber com qual versão do dataset um relatório foi gerado.

    CRLF vira LF antes do hash: o checkout no Windows (``core.autocrlf``) dá o mesmo valor que
    no Linux.
    """
    content = Path(path).read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(content).hexdigest()[:12]
