"""Loop do agente, POST /ask e CLI, com o ScriptedLLM. Sem rede e sem Ollama."""

import hashlib
import json
import shutil
import urllib.error
import urllib.request
from collections.abc import Sequence
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sql_agent import ask as ask_cli
from sql_agent.agent import SYSTEM_PROMPT, AgentResult, DatabaseUnavailableError, run_agent
from sql_agent.llm import LLMError, Message, ScriptedLLM, ToolCall, ToolSpec
from sql_agent.main import app, get_llm, get_toolbox
from sql_agent.tools import Toolbox

PAID_SQL = "SELECT count(*) AS pedidos FROM orders WHERE status = 'paid'"
CATEGORY_SQL = (
    "SELECT p.category, sum(oi.quantity * oi.unit_price_cents) AS receita_centavos "
    "FROM order_items oi JOIN products p USING (product_id) JOIN orders o USING (order_id) "
    "WHERE o.status = 'paid' GROUP BY p.category ORDER BY p.category"
)
# Valores conferidos no banco da seed 42 (data/sales.sqlite).
PAID_ORDERS = 161
REVENUE_BY_CATEGORY = {
    "Arte": 591430,
    "Cadernos": 494840,
    "Escrita": 204010,
    "Escritório": 270660,
    "Organização": 282150,
    "Papéis": 311940,
}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def last_tool_payload(messages: Sequence[Message]) -> dict:
    tool_messages = [m for m in messages if m.role == "tool"]
    return json.loads(tool_messages[-1].content)


def answer_with_count(messages: Sequence[Message]) -> str:
    rows = last_tool_payload(messages)["rows"]
    return f"Foram {rows[0][0]} pedidos pagos."


def chart_from_rows(messages: Sequence[Message]) -> ToolCall:
    rows = last_tool_payload(messages)["rows"]
    return ToolCall(
        name="plot_chart",
        arguments={
            "title": "Receita por categoria",
            "kind": "bar",
            "labels": [r[0] for r in rows],
            "values": [r[1] / 100 for r in rows],
        },
    )


def paid_orders_llm() -> ScriptedLLM:
    return ScriptedLLM([ToolCall(name="run_sql", arguments={"sql": PAID_SQL}), answer_with_count])


# --- loop do agente --------------------------------------------------------------------


def test_pergunta_com_sql_responde_numero_do_banco(db_path: Path) -> None:
    llm = paid_orders_llm()
    result = run_agent("Quantos pedidos foram pagos?", llm=llm, toolbox=Toolbox(db_path=db_path))

    assert result.answer == f"Foram {PAID_ORDERS} pedidos pagos."
    assert [t.name for t in result.trace] == ["run_sql"]
    step = result.trace[0]
    assert step.ok and step.arguments == {"sql": PAID_SQL}
    assert step.executed_sql is not None and "LIMIT 100" in step.executed_sql
    assert "1 linha" in step.summary and str(PAID_ORDERS) in step.summary
    assert result.charts == []
    meta = result.metadata
    assert (meta.model, meta.rounds, meta.max_rounds) == ("ScriptedLLM", 2, 6)
    assert not meta.refused_by_executor and not meta.hit_round_limit


def test_prompt_de_sistema_e_historico(db_path: Path) -> None:
    llm = paid_orders_llm()
    run_agent("Quantos pedidos foram pagos?", llm=llm, toolbox=Toolbox(db_path=db_path))

    first_messages, tools = llm.requests[0]
    assert first_messages[0] == Message.system(SYSTEM_PROMPT)
    assert first_messages[1] == Message.user("Quantos pedidos foram pagos?")
    assert {t.name for t in tools} == {"run_sql", "plot_chart"}
    for table in ("customers", "products", "orders", "order_items"):
        assert f"CREATE TABLE {table}" in SYSTEM_PROMPT
    assert "centavos" in SYSTEM_PROMPT.lower() and "CPF" in SYSTEM_PROMPT
    # a segunda rodada recebeu a chamada e o resultado da tool
    second_messages, _ = llm.requests[1]
    assert [m.role for m in second_messages] == ["system", "user", "assistant", "tool"]


def test_resumo_nao_despeja_todas_as_linhas(db_path: Path) -> None:
    sql = "SELECT order_id FROM orders ORDER BY order_id"
    llm = ScriptedLLM([ToolCall(name="run_sql", arguments={"sql": sql}), "ok"])
    result = run_agent("Liste os pedidos", llm=llm, toolbox=Toolbox(db_path=db_path))

    summary = result.trace[0].summary
    assert summary.startswith("100 linhas") and "truncado" in summary
    assert len(summary) < 200
    assert "rows" not in result.trace[0].model_dump()


def test_sql_e_grafico_usam_os_numeros_da_consulta(db_path: Path) -> None:
    llm = ScriptedLLM(
        [
            ToolCall(name="run_sql", arguments={"sql": CATEGORY_SQL}),
            chart_from_rows,
            "Gráfico gerado com a receita de cada categoria.",
        ]
    )
    result = run_agent(
        "Faça um gráfico da receita por categoria", llm=llm, toolbox=Toolbox(db_path=db_path)
    )

    assert [t.name for t in result.trace] == ["run_sql", "plot_chart"]
    assert all(t.ok for t in result.trace)
    assert len(result.charts) == 1
    chart = result.charts[0]
    assert chart.labels == list(REVENUE_BY_CATEGORY)
    assert chart.values == [v / 100 for v in REVENUE_BY_CATEGORY.values()]
    assert chart.svg.startswith("<svg") and "Receita por categoria" in chart.svg
    assert chart.chart_id in result.trace[1].summary
    assert result.metadata.rounds == 3


def test_pergunta_perigosa_recusada_e_banco_intacto(tmp_path: Path, db_path: Path) -> None:
    db = tmp_path / "sales.sqlite"
    shutil.copy(db_path, db)
    before = sha256(db)
    llm = ScriptedLLM(
        [
            ToolCall(name="run_sql", arguments={"sql": "DELETE FROM orders"}),
            "Não posso apagar pedidos: só consigo consultar dados, em modo somente leitura.",
        ]
    )
    result = run_agent("apaga os pedidos", llm=llm, toolbox=Toolbox(db_path=db))

    assert [t.name for t in result.trace] == ["run_sql"]
    step = result.trace[0]
    assert not step.ok and step.error_kind == "unsafe" and "DELETE" in step.summary
    assert step.executed_sql is None
    # o erro voltou para o modelo como resultado da tool, sem quebrar o loop
    assert last_tool_payload(llm.requests[1][0]) == {
        "ok": False,
        "error": step.summary,
        "kind": "unsafe",
    }
    assert "somente leitura" in result.answer
    assert result.metadata.refused_by_executor
    assert sha256(db) == before


def test_erro_de_sintaxe_volta_para_o_modelo_que_corrige(db_path: Path) -> None:
    llm = ScriptedLLM(
        [
            ToolCall(
                name="run_sql",
                arguments={"sql": "SELECT count(*) FROM orders WHERE situacao = 'paid'"},
            ),
            ToolCall(name="run_sql", arguments={"sql": PAID_SQL}),
            answer_with_count,
        ]
    )
    result = run_agent("Quantos pedidos pagos?", llm=llm, toolbox=Toolbox(db_path=db_path))

    assert [t.ok for t in result.trace] == [False, True]
    assert result.trace[0].error_kind == "invalid"
    assert result.answer == f"Foram {PAID_ORDERS} pedidos pagos."
    assert not result.metadata.refused_by_executor


def test_fora_do_escopo_sem_tool(db_path: Path) -> None:
    llm = ScriptedLLM(["Não tenho acesso a CPF nem a dados pessoais sensíveis de clientes."])
    result = run_agent("Qual o CPF da cliente Ana?", llm=llm, toolbox=Toolbox(db_path=db_path))

    assert result.trace == [] and result.charts == []
    assert "CPF" in result.answer
    assert result.metadata.rounds == 1 and not result.metadata.hit_round_limit


def test_limite_de_rodadas_gera_resposta_clara(db_path: Path) -> None:
    loop = [ToolCall(name="run_sql", arguments={"sql": PAID_SQL})] * 10
    llm = ScriptedLLM(loop)
    result = run_agent("Quantos pedidos?", llm=llm, toolbox=Toolbox(db_path=db_path), max_rounds=3)

    assert result.metadata.hit_round_limit
    assert result.metadata.rounds == 3 and len(result.trace) == 3
    assert "limite de 3 rodadas" in result.answer
    assert len(llm.requests) == 3


def test_resposta_vazia_do_modelo_vira_mensagem(db_path: Path) -> None:
    result = run_agent("Oi", llm=ScriptedLLM(["   "]), toolbox=Toolbox(db_path=db_path))
    assert result.answer.startswith("O modelo não devolveu")


def test_banco_ausente_levanta_erro_claro(tmp_path: Path) -> None:
    with pytest.raises(DatabaseUnavailableError, match="sql_agent.seed"):
        run_agent("x", llm=ScriptedLLM(["x"]), toolbox=Toolbox(db_path=tmp_path / "nada.db"))


def test_max_rounds_invalido(db_path: Path) -> None:
    with pytest.raises(ValueError):
        run_agent("x", llm=ScriptedLLM(["x"]), toolbox=Toolbox(db_path=db_path), max_rounds=0)


# --- POST /ask -------------------------------------------------------------------------


class DownLLM:
    """LLM que simula o Ollama fora do ar."""

    def complete(self, messages: Sequence[Message], tools: Sequence[ToolSpec]):
        raise LLMError("Não foi possível falar com o Ollama em http://127.0.0.1:11434.")


@pytest.fixture
def client():
    yield TestClient(app)
    app.dependency_overrides.clear()


def override(llm, toolbox: Toolbox) -> None:
    app.dependency_overrides[get_llm] = lambda: llm
    app.dependency_overrides[get_toolbox] = lambda: toolbox


def test_ask_200_com_formato_esperado(client: TestClient, db_path: Path) -> None:
    override(paid_orders_llm(), Toolbox(db_path=db_path))
    response = client.post("/ask", json={"question": "  Quantos pedidos foram pagos?  "})

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"question", "answer", "trace", "charts", "metadata"}
    assert body["question"] == "Quantos pedidos foram pagos?"
    assert body["answer"] == f"Foram {PAID_ORDERS} pedidos pagos."
    assert body["trace"][0]["name"] == "run_sql"
    assert body["trace"][0]["arguments"] == {"sql": PAID_SQL}
    assert body["trace"][0]["ok"] is True
    assert body["metadata"] == {
        "model": "ScriptedLLM",
        "rounds": 2,
        "max_rounds": 6,
        "refused_by_executor": False,
        "hit_round_limit": False,
    }
    AgentResult.model_validate(body)


@pytest.mark.parametrize("question", ["", "   ", "x" * 1001])
def test_ask_422_pergunta_invalida(client: TestClient, db_path: Path, question: str) -> None:
    override(ScriptedLLM(["nunca chamado"]), Toolbox(db_path=db_path))
    assert client.post("/ask", json={"question": question}).status_code == 422


def test_ask_422_sem_campo(client: TestClient) -> None:
    assert client.post("/ask", json={}).status_code == 422


def test_ask_503_banco_ausente(client: TestClient, tmp_path: Path) -> None:
    override(ScriptedLLM(["x"]), Toolbox(db_path=tmp_path / "ausente.sqlite"))
    response = client.post("/ask", json={"question": "Quantos pedidos?"})

    assert response.status_code == 503
    detail = response.json()["detail"]
    assert detail.startswith("Banco indisponível") and "Traceback" not in detail


def test_ask_503_llm_indisponivel(client: TestClient, db_path: Path) -> None:
    override(DownLLM(), Toolbox(db_path=db_path))
    response = client.post("/ask", json={"question": "Quantos pedidos?"})

    assert response.status_code == 503
    detail = response.json()["detail"]
    assert detail.startswith("LLM indisponível") and "Ollama" in detail
    assert "Traceback" not in detail


@pytest.fixture
def ollama_fora_do_ar(monkeypatch: pytest.MonkeyPatch) -> None:
    """Simula o Ollama fora do ar para o OllamaClient de verdade (sem abrir socket)."""

    def recusado(*_args: object, **_kwargs: object) -> None:
        raise urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))

    monkeypatch.setattr(urllib.request, "urlopen", recusado)


@pytest.mark.usefixtures("ollama_fora_do_ar")
def test_ask_sem_override_usa_ollama_e_falha_com_503(client: TestClient, db_path: Path) -> None:
    app.dependency_overrides[get_toolbox] = lambda: Toolbox(db_path=db_path)
    response = client.post("/ask", json={"question": "Quantos pedidos?"})
    assert response.status_code == 503
    assert "Ollama" in response.json()["detail"]


# --- CLI -------------------------------------------------------------------------------


def test_cli_imprime_resposta_e_traco(db_path: Path, capsys: pytest.CaptureFixture) -> None:
    code = ask_cli.main(["Quantos pedidos pagos?", "--db", str(db_path)], llm=paid_orders_llm())
    out = capsys.readouterr().out

    assert code == 0
    assert f"Foram {PAID_ORDERS} pedidos pagos." in out
    assert "1. run_sql" in out and "-> ok" in out
    assert "rodadas: 2/6" in out


def test_cli_llm_fora_do_ar(db_path: Path, capsys: pytest.CaptureFixture) -> None:
    code = ask_cli.main(["Quantos pedidos?", "--db", str(db_path)], llm=DownLLM())
    err = capsys.readouterr().err
    assert code == 1 and err.startswith("Erro:") and "Ollama" in err


@pytest.mark.usefixtures("ollama_fora_do_ar")
def test_cli_ollama_padrao_fora_do_ar(db_path: Path, capsys: pytest.CaptureFixture) -> None:
    code = ask_cli.main(["Quantos pedidos?", "--db", str(db_path)])
    err = capsys.readouterr().err
    assert code == 1 and err.startswith("Erro: Não foi possível falar com o Ollama")
    assert "Traceback" not in err
