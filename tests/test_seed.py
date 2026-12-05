import sqlite3
from pathlib import Path

from sql_agent.seed import NUM_CUSTOMERS, NUM_ORDERS, PRODUCTS, generate, main

EXPECTED_SCHEMA = {
    "customers": ["customer_id", "name", "city", "state", "registered_at"],
    "products": ["product_id", "name", "category", "unit_price_cents"],
    "orders": ["order_id", "customer_id", "ordered_at", "status"],
    "order_items": ["order_item_id", "order_id", "product_id", "quantity", "unit_price_cents"],
}

REPO_DB = Path(__file__).resolve().parent.parent / "data" / "sales.sqlite"


def _dump(path: Path) -> list[str]:
    conn = sqlite3.connect(path)
    try:
        return list(conn.iterdump())
    finally:
        conn.close()


def test_same_seed_produces_identical_file(tmp_path: Path) -> None:
    first = tmp_path / "a" / "sales.sqlite"
    second = tmp_path / "b" / "sales.sqlite"
    generate(first, seed=42)
    generate(second, seed=42)
    assert first.read_bytes() == second.read_bytes()


def test_different_seed_produces_different_data(tmp_path: Path) -> None:
    generate(tmp_path / "a.sqlite", seed=42)
    generate(tmp_path / "b.sqlite", seed=7)
    assert _dump(tmp_path / "a.sqlite") != _dump(tmp_path / "b.sqlite")


def test_versioned_database_matches_generator(tmp_path: Path) -> None:
    fresh = tmp_path / "sales.sqlite"
    generate(fresh)
    assert _dump(REPO_DB) == _dump(fresh)


def test_cli_prints_row_counts(tmp_path: Path, capsys) -> None:
    out = tmp_path / "sales.sqlite"
    main(["--output", str(out)])
    printed = capsys.readouterr().out
    assert out.exists()
    for table in EXPECTED_SCHEMA:
        assert table in printed


def test_schema_has_exact_tables_and_columns(conn: sqlite3.Connection) -> None:
    tables = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
    }
    assert tables == set(EXPECTED_SCHEMA)
    for table, columns in EXPECTED_SCHEMA.items():
        actual = [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]
        assert actual == columns


def test_row_counts(conn: sqlite3.Connection) -> None:
    def count(table: str) -> int:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    assert count("customers") == NUM_CUSTOMERS
    assert count("products") == len(PRODUCTS)
    assert count("orders") == NUM_ORDERS
    assert count("order_items") >= NUM_ORDERS


def test_status_only_allowed_values(conn: sqlite3.Connection) -> None:
    statuses = {row[0] for row in conn.execute("SELECT DISTINCT status FROM orders")}
    assert statuses == {"paid", "cancelled", "refunded"}


def test_prices_and_quantities_are_non_negative_integers(conn: sqlite3.Connection) -> None:
    checks = [
        "SELECT unit_price_cents FROM products",
        "SELECT unit_price_cents FROM order_items",
        "SELECT quantity FROM order_items",
    ]
    for query in checks:
        values = [row[0] for row in conn.execute(query)]
        assert values
        assert all(isinstance(v, int) and v >= 0 for v in values), query
    assert all(row[0] > 0 for row in conn.execute("SELECT quantity FROM order_items"))


def test_foreign_keys_are_consistent(conn: sqlite3.Connection) -> None:
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    orphan_queries = [
        "SELECT COUNT(*) FROM orders o LEFT JOIN customers c USING (customer_id) "
        "WHERE c.customer_id IS NULL",
        "SELECT COUNT(*) FROM order_items i LEFT JOIN orders o USING (order_id) "
        "WHERE o.order_id IS NULL",
        "SELECT COUNT(*) FROM order_items i LEFT JOIN products p USING (product_id) "
        "WHERE p.product_id IS NULL",
        "SELECT COUNT(*) FROM orders o LEFT JOIN order_items i USING (order_id) "
        "WHERE i.order_id IS NULL",
    ]
    for query in orphan_queries:
        assert conn.execute(query).fetchone()[0] == 0, query


def test_orders_happen_after_customer_registration(conn: sqlite3.Connection) -> None:
    bad = conn.execute(
        "SELECT COUNT(*) FROM orders o JOIN customers c USING (customer_id) "
        "WHERE o.ordered_at < c.registered_at"
    ).fetchone()[0]
    assert bad == 0
