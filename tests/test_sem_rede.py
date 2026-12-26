"""A fixture `sem_rede` (conftest.py) barra rede de verdade e só libera o `socketpair()`."""

import socket

import pytest

MENSAGEM = "Teste tentou abrir uma conexão de rede."
OLLAMA = ("127.0.0.1", 11434)


def _confere_bloqueio() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        with pytest.raises(AssertionError, match=MENSAGEM):
            sock.connect(OLLAMA)
        with pytest.raises(AssertionError, match=MENSAGEM):
            sock.connect(("localhost", 11434))
    with pytest.raises(AssertionError, match=MENSAGEM):
        socket.create_connection(OLLAMA, timeout=1)
    with pytest.raises(AssertionError, match=MENSAGEM):
        socket.create_connection(("localhost", 11434), timeout=1)


def test_connect_direto_no_ollama_bloqueado() -> None:
    _confere_bloqueio()


def test_socketpair_funciona() -> None:
    a, b = socket.socketpair()
    with a, b:
        a.sendall(b"ok")
        assert b.recv(2) == b"ok"


def test_bloqueio_continua_depois_de_socketpair() -> None:
    a, b = socket.socketpair()
    a.close()
    b.close()
    _confere_bloqueio()


def test_bloqueio_continua_depois_de_socketpair_com_erro() -> None:
    with pytest.raises((OSError, ValueError)):
        socket.socketpair(family=999)
    _confere_bloqueio()
