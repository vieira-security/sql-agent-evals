import socket
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from sql_agent.seed import generate


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nenhum teste abre conexão de rede (nem com o Ollama). Se algum tentar, falha."""

    def bloqueado(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("Teste tentou abrir uma conexão de rede.")

    monkeypatch.setattr(socket.socket, "connect", bloqueado)
    monkeypatch.setattr(socket, "create_connection", bloqueado)


@pytest.fixture(scope="session")
def db_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("db") / "sales.sqlite"
    generate(path)
    return path


@pytest.fixture
def conn(db_path: Path) -> Iterator[sqlite3.Connection]:
    connection = sqlite3.connect(db_path)
    try:
        yield connection
    finally:
        connection.close()
