import socket
import sqlite3
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from sql_agent.seed import generate


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nenhum teste abre conexão de rede (nem com o Ollama). Se algum tentar, falha.

    Única exceção: o `connect` feito *dentro* de `socket.socketpair()`. No Windows não há
    `socketpair` nativo e o Python o emula conectando dois sockets no localhost; o event loop
    do asyncio (usado pelo `TestClient`) depende disso. A liberação vale só durante essa
    chamada e só na thread que a fez, nunca por endereço: 127.0.0.1 e localhost seguem
    bloqueados fora dela, porque o Ollama roda neles.
    """
    connect_original = socket.socket.connect
    socketpair_original = socket.socketpair
    estado = threading.local()

    def connect_protegido(self: socket.socket, address: object) -> None:
        if getattr(estado, "em_socketpair", 0) > 0:
            return connect_original(self, address)
        raise AssertionError("Teste tentou abrir uma conexão de rede.")

    def socketpair_protegido(*args: object, **kwargs: object) -> tuple[socket.socket, ...]:
        estado.em_socketpair = getattr(estado, "em_socketpair", 0) + 1
        try:
            return socketpair_original(*args, **kwargs)
        finally:
            estado.em_socketpair -= 1

    def bloqueado(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("Teste tentou abrir uma conexão de rede.")

    monkeypatch.setattr(socket.socket, "connect", connect_protegido)
    monkeypatch.setattr(socket, "socketpair", socketpair_protegido)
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
