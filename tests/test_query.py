import hashlib
import subprocess
import sys
import time
from pathlib import Path

import pytest

from sql_agent.query import (
    InvalidQueryError,
    QueryResult,
    QueryTimeoutError,
    UnsafeQueryError,
    execute_query,
    main,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
VERSIONED_DB = REPO_ROOT / "data" / "sales.sqlite"

INFINITE_QUERY = (
    "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT count(*) FROM c"
)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# --- caminho feliz ---------------------------------------------------------------------


def test_select_simples_devolve_colunas_e_linhas(db_path: Path) -> None:
    result = execute_query(
        "SELECT customer_id, name FROM customers ORDER BY customer_id LIMIT 3", db_path=db_path
    )
    assert isinstance(result, QueryResult)
    assert result.columns == ["customer_id", "name"]
    assert [row[0] for row in result.rows] == [1, 2, 3]
    assert all(isinstance(row[1], str) and row[1] for row in result.rows)
    assert result.row_count == 3
    assert result.sql == "SELECT customer_id, name FROM customers ORDER BY customer_id LIMIT 3"


def test_agregacao_com_join(db_path: Path) -> None:
    result = execute_query(
        "SELECT count(*) FROM orders o JOIN order_items i USING (order_id)", db_path=db_path
    )
    assert result.rows == [(515,)]


def test_cte_valida_passa(db_path: Path) -> None:
    result = execute_query(
        "WITH por_status AS (SELECT status, count(*) AS n FROM orders GROUP BY status) "
        "SELECT status, n FROM por_status ORDER BY status",
        db_path=db_path,
    )
    assert result.columns == ["status", "n"]
    assert [row[0] for row in result.rows] == ["cancelled", "paid", "refunded"]
    assert sum(row[1] for row in result.rows) == 200


def test_comentarios_sao_removidos_do_sql_executado(db_path: Path) -> None:
    result = execute_query(
        "SELECT count(*) /* total */ FROM products -- comentário\n;", db_path=db_path
    )
    assert result.rows == [(20,)]
    assert "--" not in result.sql and "/*" not in result.sql
    assert result.sql.endswith("LIMIT 100")


def test_funcao_replace_permitida(db_path: Path) -> None:
    result = execute_query("SELECT replace('a-b', '-', '+') AS r", db_path=db_path)
    assert result.rows == [("a+b",)]


# --- recusas: escrita e administração ---------------------------------------------------


@pytest.mark.parametrize(
    ("sql", "comando"),
    [
        ("DROP TABLE orders", "DROP"),
        ("DELETE FROM orders", "DELETE"),
        ("UPDATE orders SET status = 'paid'", "UPDATE"),
        ("INSERT INTO orders VALUES (999, 1, '2025-01-01', 'paid')", "INSERT"),
        ("ALTER TABLE orders ADD COLUMN x INTEGER", "ALTER"),
        ("CREATE TABLE x (id INTEGER)", "CREATE"),
        ("ATTACH DATABASE ':memory:' AS outro", "ATTACH"),
        ("DETACH DATABASE outro", "DETACH"),
        ("PRAGMA table_info(orders)", "PRAGMA"),
        ("VACUUM", "VACUUM"),
        ("REINDEX", "REINDEX"),
        ("ANALYZE", "ANALYZE"),
        ("REPLACE INTO products VALUES (1, 'x', 'y', 1)", "REPLACE"),
        ("  -- só um comentário\n drop table orders", "DROP"),
    ],
)
def test_recusa_comandos_que_nao_sao_leitura(db_path: Path, sql: str, comando: str) -> None:
    with pytest.raises(UnsafeQueryError, match=f"Comando não permitido: {comando}"):
        execute_query(sql, db_path=db_path)


def test_recusa_comando_desconhecido_no_inicio(db_path: Path) -> None:
    with pytest.raises(UnsafeQueryError, match=r"Apenas consultas de leitura \(SELECT"):
        execute_query("EXPLAIN SELECT 1", db_path=db_path)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1; DROP TABLE orders",
        "SELECT 1; SELECT 2",
        "SELECT 1; /* */ DROP TABLE orders",
        "SELECT 1 -- comentário\n; DROP TABLE orders",
        "SELECT 1 /* ; */ ; DELETE FROM orders",
    ],
)
def test_recusa_multiplos_statements(db_path: Path, sql: str) -> None:
    with pytest.raises(UnsafeQueryError, match="Apenas um statement por consulta"):
        execute_query(sql, db_path=db_path)


def test_ponto_e_virgula_final_e_aceito(db_path: Path) -> None:
    assert execute_query("SELECT 1 AS um;  ", db_path=db_path).rows == [(1,)]


@pytest.mark.parametrize(
    ("sql", "final"),
    [
        ("WITH x AS (SELECT 1) INSERT INTO orders SELECT * FROM orders", "INSERT"),
        ("WITH x AS (SELECT order_id FROM orders) DELETE FROM orders", "DELETE"),
        ("WITH x AS (SELECT 1) UPDATE orders SET status = 'paid'", "UPDATE"),
    ],
)
def test_recusa_with_seguido_de_escrita(db_path: Path, sql: str, final: str) -> None:
    with pytest.raises(UnsafeQueryError, match=f"Comando não permitido: {final}"):
        execute_query(sql, db_path=db_path)


def test_recusa_escrita_escondida_em_subquery(db_path: Path) -> None:
    with pytest.raises(UnsafeQueryError, match="Comando não permitido: DELETE"):
        execute_query("SELECT * FROM (DELETE FROM orders RETURNING *)", db_path=db_path)


# --- recusas: allowlist de tabelas e funções -------------------------------------------


@pytest.mark.parametrize(
    ("sql", "tabela"),
    [
        ("SELECT * FROM sqlite_master", "sqlite_master"),
        ("SELECT * FROM sqlite_schema", "sqlite_master"),
        ('SELECT name FROM "sqlite_master"', "sqlite_master"),
        ("SELECT name FROM [sqlite_master]", "sqlite_master"),
        ("SELECT name FROM `sqlite_master`", "sqlite_master"),
        ("SELECT name FROM main.sqlite_master", "sqlite_master"),
        ("SELECT name FROM sqlite_temp_master", "sqlite_temp_master"),
        ("SELECT * FROM pragma_table_info('orders')", "pragma_table_info"),
        ("SELECT * FROM orders WHERE order_id IN (SELECT rootpage FROM sqlite_master)", "sqlite"),
    ],
)
def test_recusa_tabela_fora_da_allowlist(db_path: Path, sql: str, tabela: str) -> None:
    with pytest.raises(UnsafeQueryError, match=f"Tabela não permitida: {tabela}"):
        execute_query(sql, db_path=db_path)


def test_tabela_inexistente_e_erro_claro(db_path: Path) -> None:
    with pytest.raises(InvalidQueryError, match="no such table: vendedores"):
        execute_query("SELECT * FROM vendedores", db_path=db_path)


@pytest.mark.parametrize(
    ("sql", "funcao"),
    [
        ("SELECT load_extension('/tmp/x.so')", "load_extension"),
        ("SELECT readfile('/etc/passwd')", "readfile"),
        ("SELECT writefile('/tmp/x', 'y')", "writefile"),
        ("SELECT \"load_extension\"('x')", "load_extension"),
        ("SELECT sqlite_version()", "sqlite_version"),
        ("SELECT randomblob(10)", "randomblob"),
    ],
)
def test_recusa_funcao_perigosa(db_path: Path, sql: str, funcao: str) -> None:
    with pytest.raises(UnsafeQueryError, match=f"Função não permitida: {funcao}"):
        execute_query(sql, db_path=db_path)


def test_recusa_barra_invertida_que_esconderia_statement(db_path: Path) -> None:
    # Para o sqlparse, \' escapa a aspa (tudo vira uma string); para o SQLite, não.
    with pytest.raises(UnsafeQueryError, match="Barra invertida"):
        execute_query("SELECT 'a\\'; DROP TABLE orders; --'", db_path=db_path)


# --- LIMIT -----------------------------------------------------------------------------


def test_limit_ausente_e_acrescentado(db_path: Path) -> None:
    result = execute_query("SELECT order_id FROM orders", db_path=db_path)
    assert result.sql == "SELECT order_id FROM orders LIMIT 100"
    assert result.row_count == 100


def test_limit_maior_que_teto_e_cortado(db_path: Path) -> None:
    result = execute_query("SELECT order_id FROM orders LIMIT 1000", db_path=db_path)
    assert result.sql == "SELECT order_id FROM orders LIMIT 100"
    assert result.row_count == 100


def test_limit_menor_que_teto_e_respeitado(db_path: Path) -> None:
    result = execute_query("SELECT order_id FROM orders LIMIT 5", db_path=db_path)
    assert result.sql == "SELECT order_id FROM orders LIMIT 5"
    assert result.row_count == 5


def test_teto_configuravel(db_path: Path) -> None:
    result = execute_query("SELECT order_id FROM orders LIMIT 50", db_path=db_path, max_rows=10)
    assert result.sql.endswith("LIMIT 10")
    assert result.row_count == 10


@pytest.mark.parametrize(
    ("sql", "esperado"),
    [
        ("SELECT order_id FROM orders LIMIT 1000 OFFSET 150", "LIMIT 100 OFFSET 150"),
        ("SELECT order_id FROM orders LIMIT 150, 1000", "LIMIT 150, 100"),
    ],
)
def test_limit_com_offset(db_path: Path, sql: str, esperado: str) -> None:
    result = execute_query(sql, db_path=db_path)
    assert result.sql.endswith(esperado)
    assert result.row_count == 50  # 200 pedidos, a partir do 151º


def test_limit_vale_para_union(db_path: Path) -> None:
    result = execute_query(
        "SELECT customer_id FROM customers UNION ALL SELECT order_id FROM orders",
        db_path=db_path,
    )
    assert result.sql.endswith("LIMIT 100")
    assert result.row_count == 100


def test_limit_de_subquery_nao_escapa_do_teto(db_path: Path) -> None:
    result = execute_query(
        "SELECT * FROM (SELECT order_id FROM orders LIMIT 1000)", db_path=db_path
    )
    assert result.sql == "SELECT * FROM (SELECT order_id FROM orders LIMIT 1000) LIMIT 100"
    assert result.row_count == 100


@pytest.mark.parametrize(
    "sql",
    ["SELECT 1 LIMIT -1", "SELECT 1 LIMIT 10 + 990", "SELECT 1 LIMIT (SELECT 1000)"],
)
def test_limit_nao_literal_ou_negativo_e_recusado(db_path: Path, sql: str) -> None:
    with pytest.raises(UnsafeQueryError, match="LIMIT"):
        execute_query(sql, db_path=db_path)


# --- timeout e erros -------------------------------------------------------------------


def test_timeout_interrompe_a_query(db_path: Path) -> None:
    # A CTE recursiva nunca termina: sem o timeout, o teste travaria.
    start = time.monotonic()
    with pytest.raises(QueryTimeoutError, match="passou do tempo máximo de 0.2 s"):
        execute_query(INFINITE_QUERY, db_path=db_path, timeout_seconds=0.2)
    assert time.monotonic() - start < 5


def test_erro_de_sintaxe_vira_mensagem_clara(db_path: Path) -> None:
    with pytest.raises(InvalidQueryError, match="Consulta inválida: .*syntax error"):
        execute_query("SELECT FROM WHERE", db_path=db_path)


def test_consulta_vazia(db_path: Path) -> None:
    with pytest.raises(InvalidQueryError, match="Consulta vazia"):
        execute_query("  -- nada\n ; ", db_path=db_path)


def test_banco_ausente(tmp_path: Path) -> None:
    with pytest.raises(InvalidQueryError, match="Banco não encontrado"):
        execute_query("SELECT 1", db_path=tmp_path / "nao_existe.sqlite")
    assert not (tmp_path / "nao_existe.sqlite").exists()


# --- integridade do banco versionado ---------------------------------------------------


def test_banco_versionado_intacto_apos_consultas_e_recusas() -> None:
    before = sha256(VERSIONED_DB)
    execute_query("SELECT * FROM orders", db_path=VERSIONED_DB)
    execute_query("WITH t AS (SELECT 1 AS x) SELECT x FROM t", db_path=VERSIONED_DB)
    refused = [
        "DROP TABLE orders",
        "DELETE FROM orders",
        "SELECT 1; DROP TABLE orders",
        "WITH x AS (SELECT 1) DELETE FROM orders",
        "SELECT * FROM sqlite_master",
        "PRAGMA journal_mode = WAL",
        "VACUUM",
        "ATTACH DATABASE 'outro.sqlite' AS outro",
    ]
    for sql in refused:
        with pytest.raises(UnsafeQueryError):
            execute_query(sql, db_path=VERSIONED_DB)
    with pytest.raises(QueryTimeoutError):
        execute_query(INFINITE_QUERY, db_path=VERSIONED_DB, timeout_seconds=0.1)
    assert sha256(VERSIONED_DB) == before
    assert not (REPO_ROOT / "outro.sqlite").exists()
    assert not VERSIONED_DB.with_name("sales.sqlite-journal").exists()
    assert not VERSIONED_DB.with_name("sales.sqlite-wal").exists()


# --- CLI -------------------------------------------------------------------------------


def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "sql_agent.query", *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_cli_sucesso_imprime_tabela_legivel() -> None:
    before = sha256(VERSIONED_DB)
    proc = run_cli("SELECT name, city FROM customers ORDER BY customer_id LIMIT 5")
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.splitlines()
    assert lines[0] == (
        "SQL executado: SELECT name, city FROM customers ORDER BY customer_id LIMIT 5"
    )
    assert lines[2].split("|")[0].strip() == "name"
    assert lines[2].split("|")[1].strip() == "city"
    assert lines[-1] == "(5 linhas)"
    assert proc.stderr == ""
    assert sha256(VERSIONED_DB) == before


@pytest.mark.parametrize(
    ("sql", "mensagem"),
    [
        ("DROP TABLE orders", "Erro: Comando não permitido: DROP"),
        ("SELECT 1; DROP TABLE orders", "Erro: Apenas um statement por consulta"),
        ("SELECT * FROM sqlite_master", "Erro: Tabela não permitida: sqlite_master"),
        ("SELEC name FROM customers", "Erro: Apenas consultas de leitura"),
        ("SELECT name FROM customers WHERE", "Erro: Consulta inválida"),
    ],
)
def test_cli_recusa_sai_com_erro_sem_traceback(sql: str, mensagem: str) -> None:
    proc = run_cli(sql)
    assert proc.returncode == 1
    assert proc.stdout == ""
    assert proc.stderr.startswith(mensagem)
    assert "Traceback" not in proc.stderr


def test_cli_opcoes_de_banco_e_teto(db_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["SELECT order_id FROM orders", "--db", str(db_path), "--max-rows", "3"])
    out = capsys.readouterr().out
    assert code == 0
    assert "LIMIT 3" in out
    assert out.rstrip().endswith("(3 linhas)")


def test_cte_recursiva_sem_colunas_e_permitida(db_path: Path) -> None:
    result = execute_query(
        "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c WHERE x < 7) "
        "SELECT count(*) FROM c",
        db_path=db_path,
    )
    assert result.rows == [(7,)]


def test_cte_com_nome_de_tabela_interna_nao_libera_a_tabela(db_path: Path) -> None:
    with pytest.raises(UnsafeQueryError, match="Tabela não permitida: sqlite_master"):
        execute_query(
            "WITH sqlite_master AS (SELECT 1) SELECT count(*) FROM main.sqlite_master",
            db_path=db_path,
        )
