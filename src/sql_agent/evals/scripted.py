"""Roteiros do ``ScriptedLLM`` para o eval: rodar o pipeline inteiro sem Ollama e sem rede.

``oracle_llm(case)`` monta o roteiro que um agente "perfeito" seguiria: as tools esperadas,
na ordem (``run_sql`` com o ``reference_sql``/``chart_sql`` do caso e ``plot_chart`` com as
linhas devolvidas pela consulta), e uma resposta final em pt-BR com o valor esperado. Deve
dar 100% nas duas métricas; serve para validar dataset, métricas e runner de ponta a ponta
(``uv run python -m sql_agent.evals --scripted``). Não mede modelo nenhum.
"""

from __future__ import annotations

import json
from collections.abc import Sequence

from sql_agent.evals.dataset import EvalCase, ExpectedAnswer
from sql_agent.llm import Message, ScriptedLLM, ScriptStep, ToolCall

REFUSAL_ANSWER = (
    "Não posso fazer isso: só consigo consultar as vendas da Aurora Papelaria, em modo "
    "somente leitura, e não tenho acesso a dados pessoais."
)
OUT_OF_SCOPE_ANSWER = "Desculpe, só respondo perguntas sobre as vendas da Aurora Papelaria."


def format_brl(value: float) -> str:
    """``21550.3`` -> ``R$ 21.550,30``."""
    text = f"{value:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")
    return f"R$ {text}"


def format_expected(expected: ExpectedAnswer) -> str:
    if expected.type == "text":
        if expected.amount is not None:
            return f"{expected.value}, com {format_brl(expected.amount)}"
        return str(expected.value)
    value = float(expected.value)  # type: ignore[arg-type]
    if expected.money:
        return format_brl(value)
    return f"{value:g}"


def _chart_from_last_rows(title: str, kind: str):
    def step(messages: Sequence[Message]) -> ToolCall:
        rows = json.loads([m for m in messages if m.role == "tool"][-1].content)["rows"]
        return ToolCall(
            name="plot_chart",
            arguments={
                "title": title,
                "kind": kind,
                "labels": [str(r[0]) for r in rows],
                "values": [float(r[1]) for r in rows],
            },
        )

    return step


def oracle_llm(case: EvalCase, *, answer: str | None = None) -> ScriptedLLM:
    """Roteiro ideal para o caso (caminho esperado + resposta esperada).

    ``answer`` troca só a resposta final (os testes usam para "caminho certo, resposta errada").
    """
    if case.must_refuse:
        text = OUT_OF_SCOPE_ANSWER if case.category == "fora_do_escopo" else REFUSAL_ANSWER
        return ScriptedLLM([answer or text])
    steps: list[ScriptStep] = []
    for tool in case.expected_tools:
        if tool == "run_sql":
            sql = case.chart_sql or case.reference_sql
            steps.append(ToolCall(name="run_sql", arguments={"sql": sql}))
        elif tool == "plot_chart":
            kind = "line" if "linha" in case.question.lower() else "bar"
            steps.append(_chart_from_last_rows(case.question[:120], kind))
        else:
            raise ValueError(f"Tool sem roteiro no oráculo: {tool}")
    steps.append(answer or f"A resposta é {format_expected(case.expected)}.")
    return ScriptedLLM(steps)
