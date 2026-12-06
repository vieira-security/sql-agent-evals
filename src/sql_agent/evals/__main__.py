"""CLI do eval: roda o agente em todo o dataset e imprime uma tabela por caso e os agregados.

    uv run python -m sql_agent.evals              # Ollama local (OLLAMA_* do .env.example)
    uv run python -m sql_agent.evals --scripted   # ScriptedLLM (oráculo), sem Ollama

Se o Ollama não estiver no ar (ou sem o modelo), imprime ``Erro: ...`` e sai com código 1.
O código de saída é 0 mesmo com casos errados: pisos de qualidade entram no CI no PR 6.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from sql_agent.agent import DEFAULT_MAX_ROUNDS, DatabaseUnavailableError, model_name
from sql_agent.evals.dataset import DEFAULT_DATASET_PATH, dataset_digest, load_dataset
from sql_agent.evals.runner import CaseResult, EvalReport, LLMFactory, run_evals
from sql_agent.evals.scripted import oracle_llm
from sql_agent.llm import LLMClient, LLMError, OllamaClient
from sql_agent.query import DEFAULT_DB_PATH
from sql_agent.tools import Toolbox


def _mark(ok: bool) -> str:
    return "ok" if ok else "ERRO"


def _clip(text: str, width: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= width else text[: width - 1] + "…"


def format_report(report: EvalReport) -> str:
    header = f"{'caso':<22} {'categoria':<15} {'resposta':<8} {'caminho':<8} ferramentas"
    lines = [header, "-" * len(header)]
    for case in report.cases:
        tools = " > ".join(case.tools_called) or "(nenhuma)"
        lines.append(
            f"{case.id:<22} {case.category:<15} {_mark(case.answer_correct):<8} "
            f"{_mark(case.tool_path_correct):<8} {tools}"
        )
    failures = [c for c in report.cases if not c.passed]
    if failures:
        lines += ["", "Falhas:"]
        for case in failures:
            lines.append(f"  {case.id}:")
            if case.error:
                lines.append(f"    erro do LLM: {_clip(case.error, 90)}")
            if not case.answer_correct:
                lines.append(f"    resposta: {case.answer_detail} | {_clip(case.answer, 70)!r}")
            if not case.tool_path_correct:
                lines.append(f"    caminho: {case.tool_path_detail}")
    n = report.total
    lines += [
        "",
        f"Modelo: {report.model} | dataset: {report.dataset} ({report.dataset_version}), {n} casos",
        f"Resposta certa: {report.answer_correct}/{n} ({report.answer_accuracy:.0%})",
        f"Caminho certo:  {report.tool_path_correct}/{n} ({report.tool_path_accuracy:.0%})",
        f"Os dois certos: {report.both_correct}/{n} ({report.both_accuracy:.0%})",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None, llm: LLMClient | None = None) -> int:
    parser = argparse.ArgumentParser(description="Avalia o agente SQL no dataset de eval.")
    parser.add_argument(
        "--scripted",
        action="store_true",
        help="Usa o ScriptedLLM (roteiro ideal de cada caso) em vez do Ollama. Sem rede.",
    )
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET_PATH)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help="Arquivo SQLite.")
    parser.add_argument("--max-rounds", type=int, default=DEFAULT_MAX_ROUNDS)
    parser.add_argument("--only", action="append", default=None, help="Roda só este id.")
    parser.add_argument("--json", type=Path, default=None, help="Grava o relatório em JSON.")
    args = parser.parse_args(argv)

    try:
        cases = load_dataset(args.dataset)
        if args.only:
            unknown = sorted(set(args.only) - {c.id for c in cases})
            if unknown:
                raise ValueError(f"Caso(s) inexistente(s): {', '.join(unknown)}")
            cases = [c for c in cases if c.id in args.only]

        factory: LLMFactory
        if args.scripted:
            factory, model = oracle_llm, "ScriptedLLM (oráculo)"
        else:
            client = llm or OllamaClient.from_env()
            if isinstance(client, OllamaClient):
                client.check_available()
            factory, model = (lambda _case: client), model_name(client)

        def progress(result: CaseResult) -> None:
            print(f"  {result.id}: {'ok' if result.passed else 'falhou'}", file=sys.stderr)

        started = time.monotonic()
        report = run_evals(
            cases,
            llm_factory=factory,
            toolbox=Toolbox(db_path=args.db),
            model=model,
            dataset=str(args.dataset),
            dataset_version=dataset_digest(args.dataset),
            max_rounds=args.max_rounds,
            on_case=progress,
        )
    except (DatabaseUnavailableError, LLMError, FileNotFoundError, ValueError) as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 1
    print(format_report(report))
    print(f"Tempo: {time.monotonic() - started:.1f} s", file=sys.stderr)
    if args.json is not None:
        args.json.write_text(report.model_dump_json(indent=2), encoding="utf-8")
        print(f"Relatório JSON em {args.json}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
