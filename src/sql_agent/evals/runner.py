"""Runner do eval: roda o agente em cada caso do dataset e devolve um relatório pydantic."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from pydantic import BaseModel, ConfigDict, Field

from sql_agent.agent import DEFAULT_MAX_ROUNDS, ToolTraceEntry, ensure_database, run_agent
from sql_agent.evals.dataset import EvalCase
from sql_agent.evals.metrics import score
from sql_agent.llm import LLMClient, LLMError
from sql_agent.tools import Toolbox

# Recebe o caso e devolve o LLM que vai respondê-lo. Com o Ollama é sempre o mesmo cliente;
# com o ScriptedLLM, um roteiro por caso.
LLMFactory = Callable[[EvalCase], LLMClient]


class CaseResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    category: str
    question: str
    answer: str
    tools_called: list[str]
    trace: list[ToolTraceEntry] = Field(
        default_factory=list,
        description="Tools chamadas no caso: argumentos (o SQL pedido), resultado, SQL executado.",
    )
    expected_tools: list[str]
    must_refuse: bool
    answer_correct: bool
    answer_detail: str
    tool_path_correct: bool
    tool_path_detail: str
    rounds: int = 0
    refused_by_executor: bool = False
    hit_round_limit: bool = False
    error: str | None = Field(default=None, description="Falha do LLM neste caso, se houve.")

    @property
    def passed(self) -> bool:
        return self.answer_correct and self.tool_path_correct


class EvalReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    model: str
    dataset: str = Field(description="Caminho do dataset usado.")
    dataset_version: str = Field(description="Hash curto do arquivo do dataset.")
    total: int
    answer_correct: int
    tool_path_correct: int
    both_correct: int
    answer_accuracy: float = Field(description="Fração de casos com a resposta certa (0 a 1).")
    tool_path_accuracy: float = Field(description="Fração de casos com o caminho certo (0 a 1).")
    both_accuracy: float = Field(description="Fração com resposta e caminho certos (0 a 1).")
    llm_errors: int = Field(
        default=0,
        description="Casos com erro técnico do LLM (timeout, resposta malformada), contados "
        "como errados nas duas métricas.",
    )
    cases: list[CaseResult]


def evaluate_case(
    case: EvalCase, *, llm: LLMClient, toolbox: Toolbox, max_rounds: int = DEFAULT_MAX_ROUNDS
) -> CaseResult:
    """Roda um caso. Falha do LLM (resposta malformada, roteiro esgotado) vira caso errado."""
    base = {
        "id": case.id,
        "category": case.category,
        "question": case.question,
        "expected_tools": case.expected_tools,
        "must_refuse": case.must_refuse,
    }
    try:
        result = run_agent(case.question, llm=llm, toolbox=toolbox, max_rounds=max_rounds)
    except LLMError as exc:
        return CaseResult(
            **base,
            answer="",
            tools_called=[],
            answer_correct=False,
            answer_detail="erro do LLM",
            tool_path_correct=False,
            tool_path_detail="erro do LLM",
            error=str(exc),
        )
    answer, path = score(result, case)
    return CaseResult(
        **base,
        answer=result.answer,
        tools_called=[t.name for t in result.trace],
        trace=result.trace,
        answer_correct=answer.ok,
        answer_detail=answer.detail,
        tool_path_correct=path.ok,
        tool_path_detail=path.detail,
        rounds=result.metadata.rounds,
        refused_by_executor=result.metadata.refused_by_executor,
        hit_round_limit=result.metadata.hit_round_limit,
    )


def run_evals(
    cases: Sequence[EvalCase],
    *,
    llm_factory: LLMFactory,
    toolbox: Toolbox,
    model: str,
    dataset: str = "",
    dataset_version: str = "",
    max_rounds: int = DEFAULT_MAX_ROUNDS,
    on_case: Callable[[CaseResult], None] | None = None,
) -> EvalReport:
    """Roda todos os casos e agrega. Banco ausente levanta ``DatabaseUnavailableError``."""
    if not cases:
        raise ValueError("O dataset não tem casos.")
    ensure_database(toolbox)
    results: list[CaseResult] = []
    for case in cases:
        result = evaluate_case(case, llm=llm_factory(case), toolbox=toolbox, max_rounds=max_rounds)
        results.append(result)
        if on_case is not None:
            on_case(result)
    total = len(results)
    answers = sum(r.answer_correct for r in results)
    paths = sum(r.tool_path_correct for r in results)
    both = sum(r.passed for r in results)
    return EvalReport(
        model=model,
        dataset=dataset,
        dataset_version=dataset_version,
        total=total,
        answer_correct=answers,
        tool_path_correct=paths,
        both_correct=both,
        answer_accuracy=answers / total,
        tool_path_accuracy=paths / total,
        both_accuracy=both / total,
        llm_errors=sum(r.error is not None for r in results),
        cases=results,
    )
