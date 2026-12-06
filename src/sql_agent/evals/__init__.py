"""Avaliação do agente: dataset versionado, métricas e runner.

- ``dataset``: casos de ``evals/dataset.jsonl`` (pergunta, resposta e caminho esperados);
- ``metrics``: ``answer_correct`` e ``tool_path_correct``;
- ``runner``: roda o agente em todos os casos e devolve um ``EvalReport``;
- ``scripted``: roteiros do ``ScriptedLLM`` para rodar sem Ollama;
- ``python -m sql_agent.evals``: CLI com tabela por caso e agregados.
"""

from sql_agent.evals.dataset import EvalCase, ExpectedAnswer, load_dataset
from sql_agent.evals.metrics import MetricResult, answer_correct, tool_path_correct
from sql_agent.evals.runner import CaseResult, EvalReport, run_evals

__all__ = [
    "CaseResult",
    "EvalCase",
    "EvalReport",
    "ExpectedAnswer",
    "MetricResult",
    "answer_correct",
    "load_dataset",
    "run_evals",
    "tool_path_correct",
]
