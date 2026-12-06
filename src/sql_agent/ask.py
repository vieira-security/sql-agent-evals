"""CLI do agente: faz uma pergunta usando o Ollama local e imprime resposta e traço.

    uv run python -m sql_agent.ask "Quantos pedidos foram pagos?"

Precisa do Ollama no ar com o modelo de ``OLLAMA_MODEL`` baixado. Em erro (Ollama fora do
ar, banco ausente) imprime ``Erro: ...`` no stderr e sai com código 1, sem traceback.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from sql_agent.agent import DEFAULT_MAX_ROUNDS, AgentResult, DatabaseUnavailableError, run_agent
from sql_agent.llm import LLMClient, LLMError, OllamaClient
from sql_agent.query import DEFAULT_DB_PATH
from sql_agent.tools import Toolbox


def format_result(result: AgentResult) -> str:
    lines = [result.answer, "", "Ferramentas:"]
    if not result.trace:
        lines.append("  (nenhuma)")
    for i, step in enumerate(result.trace, 1):
        status = "ok" if step.ok else f"erro ({step.error_kind})"
        args = json.dumps(step.arguments, ensure_ascii=False)
        lines.append(f"  {i}. {step.name} {args}")
        lines.append(f"     -> {status}: {step.summary}")
    for chart in result.charts:
        lines.append(f"Gráfico: {chart.title} ({chart.path or chart.chart_id})")
    meta = result.metadata
    lines.append(
        f"Modelo: {meta.model} | rodadas: {meta.rounds}/{meta.max_rounds}"
        + (" | limite atingido" if meta.hit_round_limit else "")
        + (" | recusa do executor" if meta.refused_by_executor else "")
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None, llm: LLMClient | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pergunta ao agente SQL (usa o Ollama local).")
    parser.add_argument("question", help="Pergunta em português.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help="Arquivo SQLite.")
    parser.add_argument("--max-rounds", type=int, default=DEFAULT_MAX_ROUNDS)
    parser.add_argument("--chart-dir", type=Path, default=None, help="Onde gravar os SVGs.")
    args = parser.parse_args(argv)

    question = args.question.strip()
    if not question:
        print("Erro: a pergunta está vazia.", file=sys.stderr)
        return 1
    toolbox = Toolbox(db_path=args.db, chart_dir=args.chart_dir)
    try:
        result = run_agent(
            question,
            llm=llm or OllamaClient.from_env(),
            toolbox=toolbox,
            max_rounds=args.max_rounds,
        )
    except (DatabaseUnavailableError, LLMError, ValueError) as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 1
    print(format_result(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
