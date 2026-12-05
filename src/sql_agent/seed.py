"""Gera o banco de vendas sintético da Aurora Papelaria (loja fictícia).

Uso:
    uv run python -m sql_agent.seed [--seed 42] [--output data/sales.sqlite]

O gerador é determinístico: a mesma seed produz o mesmo arquivo. Não usa a data
atual nem rede; todas as datas derivam de uma data-base fixa. Valores em dinheiro
ficam em centavos inteiros.
"""

from __future__ import annotations

import argparse
import random
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

DEFAULT_SEED = 42
DEFAULT_OUTPUT = Path("data") / "sales.sqlite"

# Números fixos do conjunto de dados.
NUM_CUSTOMERS = 50
NUM_ORDERS = 200
MAX_ITEMS_PER_ORDER = 4

# Janelas de datas fixas (nada depende do relógio da máquina).
REGISTRATION_START = datetime(2024, 1, 1, 9, 0, 0)
REGISTRATION_DAYS = 365
ORDERS_END = datetime(2025, 12, 31, 23, 59, 59)

ORDER_STATUSES = ("paid", "cancelled", "refunded")
STATUS_WEIGHTS = (80, 12, 8)

SCHEMA = """
CREATE TABLE customers (
    customer_id   INTEGER PRIMARY KEY,
    name          TEXT    NOT NULL,
    city          TEXT    NOT NULL,
    state         TEXT    NOT NULL,
    registered_at TEXT    NOT NULL
);

CREATE TABLE products (
    product_id       INTEGER PRIMARY KEY,
    name             TEXT    NOT NULL,
    category         TEXT    NOT NULL,
    unit_price_cents INTEGER NOT NULL CHECK (unit_price_cents >= 0)
);

CREATE TABLE orders (
    order_id    INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers (customer_id),
    ordered_at  TEXT    NOT NULL,
    status      TEXT    NOT NULL CHECK (status IN ('paid', 'cancelled', 'refunded'))
);

CREATE TABLE order_items (
    order_item_id    INTEGER PRIMARY KEY,
    order_id         INTEGER NOT NULL REFERENCES orders (order_id),
    product_id       INTEGER NOT NULL REFERENCES products (product_id),
    quantity         INTEGER NOT NULL CHECK (quantity > 0),
    unit_price_cents INTEGER NOT NULL CHECK (unit_price_cents >= 0)
);
"""

TABLES = ("customers", "products", "orders", "order_items")

FIRST_NAMES = (
    "Ana", "Bruno", "Camila", "Diego", "Elisa", "Fábio", "Gabriela", "Heitor",
    "Isadora", "João", "Larissa", "Marcos", "Natália", "Otávio", "Paula", "Rafael",
    "Sabrina", "Tiago", "Úrsula", "Vinícius",
)  # fmt: skip

LAST_NAMES = (
    "Albuquerque", "Barreto", "Cardoso", "Damasceno", "Esteves", "Figueira",
    "Guimarães", "Holanda", "Ibiapina", "Junqueira", "Lacerda", "Moreira",
    "Nogueira", "Oliveira", "Pacheco", "Queiroz",
)  # fmt: skip

# Cidades inventadas, associadas a siglas de UF reais.
CITIES = (
    ("Vale das Araras", "MG"),
    ("Porto Serrano", "SC"),
    ("Campo Alvorada", "GO"),
    ("Lagoa do Sabiá", "BA"),
    ("Monte Ipê", "SP"),
    ("Rio das Lontras", "PR"),
    ("Serra do Cajueiro", "CE"),
    ("Baía dos Coqueiros", "PE"),
    ("Pedra Lilás", "RS"),
    ("Nova Jandaia", "RJ"),
)

# (nome, categoria, preço em centavos). Marcas fictícias.
PRODUCTS = (
    ("Caderno Aurora 96 folhas", "Cadernos", 1890),
    ("Caderno Aurora 10 matérias", "Cadernos", 3490),
    ("Caderneta Brisa de bolso", "Cadernos", 1250),
    ("Bloco de notas Girassol", "Cadernos", 790),
    ("Caneta gel Brisa azul", "Escrita", 450),
    ("Caneta gel Brisa preta", "Escrita", 450),
    ("Lápis grafite Pinhão nº 2", "Escrita", 180),
    ("Marca-texto Vagalume amarelo", "Escrita", 560),
    ("Lapiseira Cometa 0,7 mm", "Escrita", 1290),
    ("Borracha Nuvem branca", "Escrita", 250),
    ("Lápis de cor Arco-Íris 24 cores", "Arte", 2990),
    ("Aquarela Maré 12 cores", "Arte", 3890),
    ("Pincel Colibri nº 6", "Arte", 990),
    ("Bloco de desenho Tucano A4", "Arte", 2190),
    ("Papel sulfite Aurora A4 500 folhas", "Papéis", 3290),
    ("Papel colorido Jabuticaba 100 folhas", "Papéis", 1590),
    ("Pasta com elástico Ipê", "Organização", 690),
    ("Fichário Aurora 4 argolas", "Organização", 4590),
    ("Grampeador Tatu médio", "Escritório", 2790),
    ("Cola bastão Mandacaru 40 g", "Escritório", 890),
)


def _random_datetime(rng: random.Random, start: datetime, end: datetime) -> datetime:
    """Datetime uniforme entre start e end, com resolução de segundos."""
    span = int((end - start).total_seconds())
    return start + timedelta(seconds=rng.randint(0, span))


def _iso(value: datetime) -> str:
    return value.strftime("%Y-%m-%d %H:%M:%S")


def generate(output: Path, seed: int = DEFAULT_SEED) -> dict[str, int]:
    """Cria o banco em `output` (sobrescrevendo) e devolve a contagem por tabela."""
    rng = random.Random(seed)
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()

    customers = []
    registered: dict[int, datetime] = {}
    for customer_id in range(1, NUM_CUSTOMERS + 1):
        name = f"{rng.choice(FIRST_NAMES)} {rng.choice(LAST_NAMES)}"
        city, state = rng.choice(CITIES)
        reg = REGISTRATION_START + timedelta(
            days=rng.randint(0, REGISTRATION_DAYS - 1),
            minutes=rng.randint(0, 9 * 60),
        )
        registered[customer_id] = reg
        customers.append((customer_id, name, city, state, _iso(reg)))

    products = [
        (product_id, name, category, price)
        for product_id, (name, category, price) in enumerate(PRODUCTS, start=1)
    ]
    price_by_product = {p[0]: p[3] for p in products}

    orders = []
    items = []
    order_item_id = 0
    for order_id in range(1, NUM_ORDERS + 1):
        customer_id = rng.randint(1, NUM_CUSTOMERS)
        ordered_at = _random_datetime(rng, registered[customer_id], ORDERS_END)
        status = rng.choices(ORDER_STATUSES, weights=STATUS_WEIGHTS)[0]
        orders.append((order_id, customer_id, _iso(ordered_at), status))

        n_items = rng.randint(1, MAX_ITEMS_PER_ORDER)
        for product_id in sorted(rng.sample(sorted(price_by_product), n_items)):
            order_item_id += 1
            quantity = rng.randint(1, 5)
            items.append(
                (order_item_id, order_id, product_id, quantity, price_by_product[product_id])
            )

    conn = sqlite3.connect(output)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(SCHEMA)
        conn.executemany("INSERT INTO customers VALUES (?, ?, ?, ?, ?)", customers)
        conn.executemany("INSERT INTO products VALUES (?, ?, ?, ?)", products)
        conn.executemany("INSERT INTO orders VALUES (?, ?, ?, ?)", orders)
        conn.executemany("INSERT INTO order_items VALUES (?, ?, ?, ?, ?)", items)
        conn.commit()
        counts = {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in TABLES
        }
    finally:
        conn.close()
    return counts


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Gera o banco de vendas sintético.")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="seed do gerador")
    parser.add_argument(
        "--output", type=Path, default=DEFAULT_OUTPUT, help="caminho do arquivo SQLite"
    )
    args = parser.parse_args(argv)

    counts = generate(args.output, seed=args.seed)
    print(f"Banco gerado em {args.output} (seed {args.seed})")
    for table, count in counts.items():
        print(f"  {table}: {count} linhas")


if __name__ == "__main__":
    main()
