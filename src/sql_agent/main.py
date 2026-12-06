"""Aplicação FastAPI: ``GET /health`` e ``POST /ask``.

O LLM e a ``Toolbox`` entram por dependência (``get_llm``, ``get_toolbox``): em produção,
Ollama configurado por variáveis de ambiente e o banco ``data/sales.sqlite``; nos testes,
``app.dependency_overrides`` troca por um ``ScriptedLLM`` e um banco temporário.
"""

from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, StringConstraints

from sql_agent.agent import (
    MAX_QUESTION_LENGTH,
    AgentResult,
    DatabaseUnavailableError,
    run_agent,
)
from sql_agent.llm import LLMClient, LLMError, OllamaClient
from sql_agent.tools import Toolbox

app = FastAPI(title="sql-agent-evals", version="0.1.0")


class AskRequest(BaseModel):
    question: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_QUESTION_LENGTH),
    ]


def get_llm() -> LLMClient:
    """LLM padrão: Ollama local, configurado por ``OLLAMA_*`` (não abre conexão aqui)."""
    return OllamaClient.from_env()


def get_toolbox() -> Toolbox:
    return Toolbox()


@app.get("/health")
def health() -> dict[str, str]:
    """Indica que a API está no ar."""
    return {"status": "ok"}


@app.post("/ask", response_model=AgentResult)
def ask(
    body: AskRequest,
    llm: Annotated[LLMClient, Depends(get_llm)],
    toolbox: Annotated[Toolbox, Depends(get_toolbox)],
) -> AgentResult:
    """Responde uma pergunta em pt-BR sobre as vendas, com o traço das ferramentas."""
    try:
        return run_agent(body.question, llm=llm, toolbox=toolbox)
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=f"Banco indisponível: {exc}") from None
    except LLMError as exc:
        raise HTTPException(
            status_code=503,
            detail=(
                f"LLM indisponível: {exc} Verifique se o Ollama está rodando e se o modelo "
                "configurado em OLLAMA_MODEL foi baixado (ollama pull)."
            ),
        ) from None
