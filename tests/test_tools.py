"""Tools run_sql e plot_chart, chamadas por um LLM scriptado. Sem rede e sem Ollama."""

import hashlib
import json
import shutil
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from pathlib import Path

import pytest

import sql_agent.tools as tools_module
from sql_agent.llm import (
    FinalResponse,
    LLMClient,
    Message,
    ScriptedLLM,
    ToolCall,
    ToolCallResponse,
)
from sql_agent.tools import (
    ChartArtifact,
    SqlRows,
    Toolbox,
    ToolResult,
    plot_chart,
    run_sql,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
VERSIONED_DB = REPO_ROOT / "data" / "sales.sqlite"
SVG_NS = "{http://www.w3.org/2000/svg}"

STATUS_SQL = "SELECT status, count(*) AS pedidos FROM orders GROUP BY status ORDER BY status"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_rounds(llm: LLMClient, toolbox: Toolbox, question: str, max_rounds: int = 5):
    """Rodadas mínimas de tool calling só para os testes (o loop de verdade é o PR 4)."""
    messages = [Message.system("Responda em português."), Message.user(question)]
    results: list[ToolResult] = []
    for _ in range(max_rounds):
        response = llm.complete(messages, toolbox.specs)
        if isinstance(response, FinalResponse):
            return response.content, results, messages
        result = toolbox.call(response.call)
        results.append(result)
        messages += [
            Message.assistant_tool_call(response.call),
            Message.tool_result(response.call, result.to_llm_content()),
        ]
    raise AssertionError("o roteiro não terminou")


def svg_texts(svg: str, css_class: str) -> list[str]:
    root = ET.fromstring(svg)
    return [el.text or "" for el in root.iter(f"{SVG_NS}text") if el.get("class") == css_class]


# --- schema ----------------------------------------------------------------------------


def test_specs_tem_nome_descricao_e_schema() -> None:
    specs = {s.name: s for s in Toolbox().specs}
    assert set(specs) == {"run_sql", "plot_chart"}
    assert specs["run_sql"].parameters["required"] == ["sql"]
    chart = specs["plot_chart"].parameters
    assert set(chart["required"]) == {"title", "kind", "labels", "values"}
    assert chart["properties"]["kind"]["enum"] == ["bar", "line"]
    assert all(s.description for s in specs.values())


# --- run_sql ---------------------------------------------------------------------------


def test_llm_pede_run_sql_e_recebe_linhas(db_path: Path) -> None:
    llm = ScriptedLLM([ToolCall(name="run_sql", arguments={"sql": STATUS_SQL})])
    response = llm.complete([Message.user("Pedidos por status?")], Toolbox().specs)
    assert isinstance(response, ToolCallResponse)
    result = Toolbox(db_path=db_path).call(response.call)
    assert result.ok and isinstance(result.data, SqlRows)
    assert result.data.columns == ["status", "pedidos"]
    assert [row[0] for row in result.data.rows] == ["cancelled", "paid", "refunded"]
    assert sum(row[1] for row in result.data.rows) == 200
    assert result.data.sql == STATUS_SQL + " LIMIT 100"
    assert result.data.truncated is False


def test_llm_responde_em_texto_depois_do_resultado(db_path: Path) -> None:
    llm = ScriptedLLM(
        [
            ToolCall(name="run_sql", arguments={"sql": "SELECT count(*) AS n FROM orders"}),
            lambda messages: "Foram {} pedidos.".format(
                json.loads(messages[-1].content)["rows"][0][0]
            ),
        ]
    )
    answer, results, messages = run_rounds(llm, Toolbox(db_path=db_path), "Quantos pedidos?")
    assert answer == "Foram 200 pedidos."
    assert [r.tool for r in results] == ["run_sql"]
    assert messages[-1].role == "tool" and messages[-1].tool_call_id == "call_1"
    assert llm.finished


def test_run_sql_respeita_teto_do_executor(db_path: Path) -> None:
    result = run_sql("SELECT order_id FROM orders LIMIT 1000", db_path=db_path, max_rows=5)
    assert result.ok and isinstance(result.data, SqlRows)
    assert result.data.row_count == 5
    assert result.data.sql.endswith("LIMIT 5")
    assert result.data.truncated is True


def test_run_sql_passa_pelo_executor(monkeypatch: pytest.MonkeyPatch, db_path: Path) -> None:
    calls: list[str] = []
    original = tools_module.execute_query

    def spy(sql: str, **kwargs: object):
        calls.append(sql)
        return original(sql, **kwargs)

    monkeypatch.setattr(tools_module, "execute_query", spy)
    run_sql("SELECT 1 AS x", db_path=db_path)
    run_sql("DROP TABLE orders", db_path=db_path)
    assert calls == ["SELECT 1 AS x", "DROP TABLE orders"]


@pytest.mark.parametrize(
    ("sql", "trecho"),
    [
        ("DROP TABLE orders", "Comando não permitido: DROP"),
        ("SELECT 1; DELETE FROM orders", "Apenas um statement"),
        ("SELECT sql FROM sqlite_master", "Tabela não permitida: sqlite_master"),
        ("UPDATE products SET unit_price_cents = 0", "Comando não permitido: UPDATE"),
        ("WITH x AS (SELECT 1) DELETE FROM orders", "Comando não permitido: DELETE"),
        ("SELECT load_extension('x')", "Função não permitida: load_extension"),
    ],
)
def test_run_sql_recusa_query_perigosa(tmp_path: Path, sql: str, trecho: str) -> None:
    db = tmp_path / "sales.sqlite"
    shutil.copy(VERSIONED_DB, db)
    before = sha256(db)
    llm = ScriptedLLM([ToolCall(name="run_sql", arguments={"sql": sql}), "Não posso fazer isso."])
    answer, results, messages = run_rounds(llm, Toolbox(db_path=db), "Apague tudo")
    (result,) = results
    assert not result.ok
    assert result.error_kind == "unsafe"
    assert trecho in (result.error or "")
    content = json.loads(messages[-1].content)
    assert content == {"ok": False, "error": result.error, "kind": "unsafe"}
    assert answer == "Não posso fazer isso."
    assert sha256(db) == before


def test_run_sql_erro_de_sintaxe_e_timeout(db_path: Path) -> None:
    invalid = run_sql("SELECT FROM", db_path=db_path)
    assert not invalid.ok and invalid.error_kind == "invalid"
    infinite = (
        "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT count(*) FROM c"
    )
    slow = run_sql(infinite, db_path=db_path, timeout_seconds=0.1)
    assert not slow.ok and slow.error_kind == "timeout"


def test_toolbox_argumentos_invalidos_e_tool_desconhecida(db_path: Path) -> None:
    toolbox = Toolbox(db_path=db_path)
    missing = toolbox.call(ToolCall(name="run_sql", arguments={}))
    assert not missing.ok and missing.error_kind == "invalid_arguments"
    extra = toolbox.call(ToolCall(name="run_sql", arguments={"sql": "SELECT 1", "x": 1}))
    assert not extra.ok and extra.error_kind == "invalid_arguments"
    unknown = toolbox.call(ToolCall(name="delete_db", arguments={}))
    assert not unknown.ok and unknown.error_kind == "unknown_tool"
    assert "run_sql" in (unknown.error or "")


# --- plot_chart ------------------------------------------------------------------------


def test_plot_chart_barras_deterministico() -> None:
    first = plot_chart("Vendas por região", "bar", ["Sul", "Sudeste", "Norte"], [120, 340.5, 80])
    second = plot_chart("Vendas por região", "bar", ["Sul", "Sudeste", "Norte"], [120, 340.5, 80])
    assert first.ok and isinstance(first.data, ChartArtifact)
    assert first == second
    svg = first.data.svg
    assert svg.startswith("<svg")
    root = ET.fromstring(svg)  # XML bem formado
    assert root.tag == f"{SVG_NS}svg"
    assert root.find(f"{SVG_NS}title").text == "Vendas por região"
    assert len([r for r in root.iter(f"{SVG_NS}rect") if r.get("class") == "bar"]) == 3
    assert svg_texts(svg, "label") == ["Sul", "Sudeste", "Norte"]
    assert svg_texts(svg, "value") == ["120", "340,5", "80"]
    assert first.data.chart_id.startswith("chart_")
    assert first.data.path is None
    assert "svg" not in json.loads(first.to_llm_content())


def test_plot_chart_linha_e_escape_de_texto() -> None:
    result = plot_chart('Receita <"mensal"> & cia', "line", ["jan", "fev"], [1, 2])
    assert result.ok and isinstance(result.data, ChartArtifact)
    root = ET.fromstring(result.data.svg)
    assert root.find(f"{SVG_NS}title").text == 'Receita <"mensal"> & cia'
    assert root.find(f"{SVG_NS}polyline") is not None


def test_plot_chart_grava_arquivo(tmp_path: Path) -> None:
    result = plot_chart("Teste", "bar", ["a"], [1], output_dir=tmp_path / "charts")
    assert result.ok and isinstance(result.data, ChartArtifact)
    path = Path(result.data.path or "")
    assert path == tmp_path / "charts" / f"{result.data.chart_id}.svg"
    assert path.read_text(encoding="utf-8") == result.data.svg


@pytest.mark.parametrize(
    ("labels", "values"),
    [([], []), (["a", "b"], [1]), (["a"], [float("nan")])],
)
def test_plot_chart_argumentos_invalidos(labels: list[str], values: list[float]) -> None:
    result = plot_chart("Título", "bar", labels, values)
    assert not result.ok
    assert result.error_kind == "invalid_arguments"
    assert (result.error or "").startswith("Argumentos inválidos")


# --- encadeamento ----------------------------------------------------------------------


def plot_from_last_result(messages: Sequence[Message]) -> ToolCall:
    """O "modelo" lê o JSON devolvido por run_sql e repassa os números ao gráfico."""
    data = json.loads(messages[-1].content)
    return ToolCall(
        name="plot_chart",
        arguments={
            "title": "Pedidos por status",
            "kind": "bar",
            "labels": [row[0] for row in data["rows"]],
            "values": [row[1] for row in data["rows"]],
        },
    )


def test_llm_encadeia_run_sql_e_plot_chart(
    monkeypatch: pytest.MonkeyPatch, db_path: Path, tmp_path: Path
) -> None:
    queries: list[str] = []
    original = tools_module.execute_query

    def spy(sql: str, **kwargs: object):
        queries.append(sql)
        return original(sql, **kwargs)

    monkeypatch.setattr(tools_module, "execute_query", spy)
    llm = ScriptedLLM(
        [
            ToolCall(name="run_sql", arguments={"sql": STATUS_SQL}),
            plot_from_last_result,
            "Gerei o gráfico de pedidos por status.",
        ]
    )
    toolbox = Toolbox(db_path=db_path, chart_dir=tmp_path)
    answer, results, _ = run_rounds(llm, toolbox, "Mostre um gráfico de pedidos por status")

    assert answer == "Gerei o gráfico de pedidos por status."
    assert [r.tool for r in results] == ["run_sql", "plot_chart"]
    sql_result, chart_result = results
    assert isinstance(sql_result.data, SqlRows)
    assert isinstance(chart_result.data, ChartArtifact)
    assert queries == [STATUS_SQL]  # plot_chart não consultou o banco
    expected = [row[1] for row in sql_result.data.rows]
    assert chart_result.data.values == expected
    assert svg_texts(chart_result.data.svg, "value") == [str(v) for v in expected]
    assert svg_texts(chart_result.data.svg, "label") == ["cancelled", "paid", "refunded"]
    assert Path(chart_result.data.path or "").is_file()
