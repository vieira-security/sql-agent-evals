"""CLI do eval: roda o agente em todo o dataset e imprime uma tabela por caso e os agregados.

    uv run python -m sql_agent.evals              # Ollama local (OLLAMA_* do .env.example)
    uv run python -m sql_agent.evals --scripted   # ScriptedLLM (oráculo), sem Ollama

Pisos opcionais: ``--min-answer`` e ``--min-path`` (fração de 0 a 1). Com eles, se a fração
de resposta certa ou de caminho certo ficar abaixo do piso, sai com código 3. Sem eles, a
rodada não falha por nota baixa (código 0 mesmo com casos errados).

O CI roda ``--scripted --min-answer 1.0 --min-path 1.0``. O roteiro ideal dá 100% por
construção, então esse piso pega regressão no código (métricas, runner, agente, tools,
executor, SQL de referência que dá erro). Não pega valor esperado errado no dataset: a
resposta final do roteiro é montada a partir de ``case.expected`` e continua em 100%. Quem
confere o valor esperado contra o banco é o pytest (``test_valor_esperado_bate_com_o_banco``,
em ``tests/test_eval_dataset.py``). Não mede a qualidade de modelo nenhum.

``--summary-only`` mostra só os totais (e quantos casos tiveram erro técnico do LLM), sem
casos, falhas nem progresso por caso; não combina com ``--json`` nem com ``--only``. É o modo
do conjunto reservado (``evals/holdout.jsonl``), que não serve para ajustar o agente.

Códigos de saída: 0 ok; 1 erro de ambiente (Ollama fora do ar, banco ausente, dataset
inválido); 2 argumento inválido (argparse); 3 abaixo do piso.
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

EXIT_BELOW_FLOOR = 3


def _fraction(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"piso inválido: {text!r} (use 0 a 1)") from None
    if not 0.0 <= value <= 1.0:
        raise argparse.ArgumentTypeError(f"piso fora de 0 a 1: {text}")
    return value


def check_floors(
    report: EvalReport, *, min_answer: float | None, min_path: float | None
) -> list[str]:
    """Devolve uma linha por métrica abaixo do piso (lista vazia = pisos atendidos).

    A comparação é ``>=``: ficar exatamente no piso passa.
    """
    below = []
    checks = [
        ("resposta certa", report.answer_accuracy, min_answer),
        ("caminho certo", report.tool_path_accuracy, min_path),
    ]
    for name, value, floor in checks:
        if floor is not None and value < floor:
            below.append(f"{name} {value:.1%} < piso {floor:.1%}")
    return below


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


def format_summary(report: EvalReport) -> str:
    """Só os totais: nenhum id, pergunta, resposta ou falha de caso."""
    n = report.total
    return "\n".join(
        [
            f"Modelo: {report.model} | dataset: {report.dataset} ({report.dataset_version}), "
            f"{n} casos",
            f"Resposta certa: {report.answer_correct}/{n} ({report.answer_accuracy:.0%})",
            f"Caminho certo:  {report.tool_path_correct}/{n} ({report.tool_path_accuracy:.0%})",
            f"Os dois certos: {report.both_correct}/{n} ({report.both_accuracy:.0%})",
            f"Erros técnicos do LLM: {report.llm_errors}/{n} (contados como errados)",
        ]
    )


def main(
    argv: list[str] | None = None,
    llm: LLMClient | None = None,
    llm_factory: LLMFactory | None = None,
) -> int:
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
    parser.add_argument(
        "--summary-only",
        action="store_true",
        help="Mostra só os totais, sem casos nem falhas (modo do conjunto reservado). "
        "Não combina com --json nem com --only.",
    )
    parser.add_argument(
        "--min-answer",
        type=_fraction,
        default=None,
        help="Piso de resposta certa (0 a 1). Abaixo dele, sai com código 3.",
    )
    parser.add_argument(
        "--min-path",
        type=_fraction,
        default=None,
        help="Piso de caminho certo (0 a 1). Abaixo dele, sai com código 3.",
    )
    args = parser.parse_args(argv)
    if args.summary_only and args.json is not None:
        parser.error("--summary-only não pode ser usado junto com --json.")
    if args.summary_only and args.only:
        parser.error("--summary-only não pode ser usado junto com --only.")

    try:
        cases = load_dataset(args.dataset)
        if args.only:
            unknown = sorted(set(args.only) - {c.id for c in cases})
            if unknown:
                raise ValueError(f"Caso(s) inexistente(s): {', '.join(unknown)}")
            cases = [c for c in cases if c.id in args.only]

        factory: LLMFactory
        if llm_factory is not None:
            factory, model = llm_factory, getattr(llm_factory, "__name__", "LLM injetado")
        elif args.scripted:
            factory, model = oracle_llm, "ScriptedLLM (oráculo)"
        else:
            client = llm or OllamaClient.from_env()
            if isinstance(client, OllamaClient):
                client.check_available()
            factory, model = (lambda _case: client), model_name(client)

        def progress(result: CaseResult) -> None:
            if not args.summary_only:  # o id e o resultado de cada caso ficam escondidos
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
    print(format_summary(report) if args.summary_only else format_report(report))
    print(f"Tempo: {time.monotonic() - started:.1f} s", file=sys.stderr)
    if args.json is not None:
        args.json.write_text(report.model_dump_json(indent=2), encoding="utf-8")
        print(f"Relatório JSON em {args.json}", file=sys.stderr)
    if args.min_answer is None and args.min_path is None:
        return 0
    below = check_floors(report, min_answer=args.min_answer, min_path=args.min_path)
    if below:
        print(f"\nAbaixo do piso: {'; '.join(below)}")
        return EXIT_BELOW_FLOOR
    print("\nPisos: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
