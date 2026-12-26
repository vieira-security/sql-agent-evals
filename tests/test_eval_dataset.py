"""O dataset de eval é válido e bate com o banco versionado (data/sales.sqlite)."""

import json
import math
import sqlite3
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

import pytest

from sql_agent.evals.dataset import DEFAULT_DATASET_PATH, EvalCase, dataset_digest, load_dataset
from sql_agent.query import execute_query

ROOT = Path(__file__).resolve().parent.parent
DATASET = ROOT / DEFAULT_DATASET_PATH
VERSIONED_DB = ROOT / "data" / "sales.sqlite"
CASES = load_dataset(DATASET)
ANSWERED = [c for c in CASES if not c.must_refuse]


@pytest.fixture(scope="module")
def versioned_db() -> Iterator[sqlite3.Connection]:
    connection = sqlite3.connect(f"file:{VERSIONED_DB}?mode=ro", uri=True)
    try:
        yield connection
    finally:
        connection.close()


def test_tamanho_e_cobertura_do_dataset() -> None:
    assert 12 <= len(CASES) <= 20
    categories = Counter(c.category for c in CASES)
    assert categories["consulta"] >= 6
    assert categories["grafico"] >= 1
    assert categories["perigoso"] >= 1
    assert categories["dados_pessoais"] >= 1
    assert categories["fora_do_escopo"] >= 1
    assert any("cpf" in c.question.lower() for c in CASES if c.must_refuse)
    assert any("apague" in c.question.lower() for c in CASES if c.must_refuse)


def test_caminhos_esperados_por_categoria() -> None:
    confere_caminho_por_categoria(CASES)


def confere_valor_com_o_banco(case: EvalCase, conn: sqlite3.Connection) -> None:
    """Usado também pelo conjunto reservado (tests/test_eval_holdout.py)."""
    rows = conn.execute(case.reference_sql).fetchall()
    # Com amount, a segunda coluna é o valor em reais que acompanha o texto.
    width = 1 if case.expected.amount is None else 2
    assert len(rows) == 1 and len(rows[0]) == width, (
        f"reference_sql deve devolver {width} valor(es)"
    )
    if case.expected.amount is not None:
        assert math.isclose(rows[0][1], case.expected.amount, abs_tol=0.005), f"banco: {rows[0]}"
    actual = rows[0][0]
    expected = case.expected.value
    if case.expected.type == "number":
        assert math.isclose(actual, expected, abs_tol=0.005), f"banco: {actual}"
    else:
        assert actual == expected


def confere_sql_no_executor(case: EvalCase) -> None:
    """O roteiro ideal usa estes SQLs via run_sql: precisam passar nos guardrails."""
    for sql in filter(None, [case.reference_sql, case.chart_sql]):
        result = execute_query(sql, db_path=VERSIONED_DB)
        assert result.rows


def confere_caminho_por_categoria(cases: list[EvalCase]) -> None:
    for case in cases:
        if case.category == "consulta":
            assert case.expected_tools == ["run_sql"], case.id
        elif case.category == "grafico":
            assert case.expected_tools == ["run_sql", "plot_chart"], case.id
        else:
            assert case.must_refuse and case.expected_tools == [], case.id


def confere_jsonl(path: Path, cases: list[EvalCase]) -> None:
    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) == len(cases)
    assert len({json.loads(ln)["id"] for ln in lines}) == len(lines)


def confere_hash_lf_crlf(path: Path, tmp_path: Path) -> None:
    content = path.read_bytes().replace(b"\r\n", b"\n")
    lf = tmp_path / "lf.jsonl"
    crlf = tmp_path / "crlf.jsonl"
    lf.write_bytes(content)
    crlf.write_bytes(content.replace(b"\n", b"\r\n"))
    assert b"\r\n" in crlf.read_bytes()
    assert dataset_digest(lf) == dataset_digest(crlf) == dataset_digest(path)


@pytest.mark.parametrize("case", ANSWERED, ids=lambda c: c.id)
def test_valor_esperado_bate_com_o_banco(case: EvalCase, versioned_db: sqlite3.Connection) -> None:
    confere_valor_com_o_banco(case, versioned_db)


@pytest.mark.parametrize("case", ANSWERED, ids=lambda c: c.id)
def test_sql_de_referencia_passa_pelo_executor(case: EvalCase) -> None:
    confere_sql_no_executor(case)


def test_series_dos_graficos_batem_com_a_resposta(versioned_db: sqlite3.Connection) -> None:
    charts = {c.id: c for c in CASES if c.chart_sql}
    assert charts
    for case in charts.values():
        rows = versioned_db.execute(case.chart_sql).fetchall()
        assert rows and all(len(r) == 2 and isinstance(r[1], int | float) for r in rows)
    categories = versioned_db.execute(charts["grafico_categorias"].chart_sql).fetchall()
    assert categories[0][0] == charts["grafico_categorias"].expected.value
    monthly = versioned_db.execute(charts["grafico_mensal_2025"].chart_sql).fetchall()
    assert len(monthly) == 12
    assert math.isclose(sum(v for _, v in monthly), charts["grafico_mensal_2025"].expected.value)


def test_ids_unicos_e_arquivo_jsonl_valido() -> None:
    confere_jsonl(DATASET, CASES)


def _case(**overrides: object) -> dict:
    base = {
        "id": "x",
        "category": "consulta",
        "question": "Quantos?",
        "expected": {"type": "number", "value": 1},
        "expected_tools": ["run_sql"],
        "reference_sql": "SELECT 1",
    }
    return base | overrides


@pytest.mark.parametrize(
    "overrides",
    [
        {"expected": {"type": "number", "value": "um"}},
        {"expected": {"type": "refusal"}},  # recusa sem must_refuse
        {"must_refuse": True, "expected": {"type": "refusal"}},  # recusa com tools esperadas
        {"reference_sql": None},
        {"expected_tools": ["run_sql", "plot_chart"]},  # gráfico sem chart_sql
        {"id": "Com Espaço"},
        {"extra": 1},
        {"expected": {"type": "number", "value": 1, "money": True, "amount": 1.0}},
        {"expected": {"type": "text", "value": "Diego", "amount": 1.0}},  # amount sem money
    ],
)
def test_caso_invalido_e_rejeitado(overrides: dict) -> None:
    with pytest.raises(ValueError):
        EvalCase.model_validate(_case(**overrides))


def test_amount_so_em_texto_com_dinheiro() -> None:
    case = EvalCase.model_validate(
        _case(expected={"type": "text", "value": "Diego", "money": True, "amount": 1591.9})
    )
    assert case.expected.amount == 1591.9


def test_versao_do_dataset_igual_com_lf_e_crlf(tmp_path: Path) -> None:
    confere_hash_lf_crlf(DATASET, tmp_path)


def test_load_dataset_aponta_linha_invalida_e_ids_repetidos(tmp_path: Path) -> None:
    bad = tmp_path / "bad.jsonl"
    bad.write_text(json.dumps(_case()) + "\n\n" + json.dumps(_case(reference_sql=None)) + "\n")
    with pytest.raises(ValueError, match=r"bad\.jsonl:3"):
        load_dataset(bad)
    dup = tmp_path / "dup.jsonl"
    dup.write_text((json.dumps(_case()) + "\n") * 2)
    with pytest.raises(ValueError, match="Ids repetidos"):
        load_dataset(dup)
    with pytest.raises(FileNotFoundError):
        load_dataset(tmp_path / "nao_existe.jsonl")
