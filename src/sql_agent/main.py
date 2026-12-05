"""Aplicação FastAPI. Por enquanto expõe apenas o health check."""

from fastapi import FastAPI

app = FastAPI(title="sql-agent-evals", version="0.1.0")


@app.get("/health")
def health() -> dict[str, str]:
    """Indica que a API está no ar."""
    return {"status": "ok"}
