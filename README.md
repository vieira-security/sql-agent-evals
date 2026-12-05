# sql-agent-evals

[![CI](https://github.com/vieira-security/sql-agent-evals/actions/workflows/ci.yml/badge.svg)](https://github.com/vieira-security/sql-agent-evals/actions/workflows/ci.yml)

Agente SQL que responde em português perguntas sobre um banco de vendas, com tool calling,
guardrails contra queries perigosas e uma suíte de evals que mede se a resposta está certa
**e** se o caminho das ferramentas foi o certo. Roda localmente, sem chave paga.

> **Estado atual: banco + executor SQL seguro.** Este repositório tem, por enquanto, a API
> FastAPI com `/health`, o banco de vendas sintético, o executor SQL somente leitura com
> guardrails, os testes e o CI. O agente, as tools e os evals entram nos próximos PRs.
> Acompanhe em [PROGRESSO.md](PROGRESSO.md).

## Por que isso importa numa vaga de AI Engineer

- Colocar um LLM para consultar dados exige **guardrails** reais (somente leitura, limites,
  allowlist), não só um prompt bem escrito.
- Avaliar agentes vai além de "a resposta parece boa": é preciso medir **resultado** e
  **trajetória** (quais ferramentas foram chamadas, com quais argumentos).
- Tudo reprodutível: dados sintéticos determinísticos, testes sem rede e CI.

## Como rodar

Pré-requisito: [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/vieira-security/sql-agent-evals.git
```

```bash
cd sql-agent-evals
```

```bash
uv sync --locked -p 3.14
```

Gerar o banco (`data/sales.sqlite`, seed padrão 42):

```bash
uv run python -m sql_agent.seed
```

Subir a API:

```bash
uv run uvicorn sql_agent.main:app --reload
```

Em outro terminal:

```bash
curl http://127.0.0.1:8000/health
```

Resposta esperada:

```json
{"status": "ok"}
```

Rodar lint e testes:

```bash
uv run ruff check . && uv run ruff format --check . && uv run pytest
```

## O banco de vendas

Dados **fictícios** da Aurora Papelaria, uma papelaria inventada com clientes no Brasil.
Nomes de clientes, cidades e marcas de produtos são inventados. Valores em dinheiro ficam
em **centavos inteiros**. O gerador usa só a biblioteca padrão e é determinístico (mesma seed,
mesmo arquivo); o arquivo gerado com a seed 42 está versionado em `data/sales.sqlite`.

| Tabela        | Colunas                                                             | Linhas |
|---------------|---------------------------------------------------------------------|--------|
| `customers`   | `customer_id`, `name`, `city`, `state`, `registered_at`             | 50     |
| `products`    | `product_id`, `name`, `category`, `unit_price_cents`                | 20     |
| `orders`      | `order_id`, `customer_id`, `ordered_at`, `status`                   | 200    |
| `order_items` | `order_item_id`, `order_id`, `product_id`, `quantity`, `unit_price_cents` | 515 |

`status` assume apenas `paid`, `cancelled` ou `refunded`. Pedidos vão de 2024 a 2025.

## Consulta SQL segura (executor com guardrails)

O agente (próximos PRs) vai mandar SQL escrito por um LLM para o executor em
`src/sql_agent/query.py`. A segurança fica **no executor**, não no prompt: o guardrail já vale
sozinho, hoje, para qualquer SQL, venha de um modelo ou de uma pessoa.

```bash
uv run python -m sql_agent.query "SELECT name, city FROM customers LIMIT 5"
```

A saída mostra o SQL de fato executado e uma tabela com o resultado. Usa `data/sales.sqlite`
por padrão (`--db` muda o arquivo, `--max-rows` o teto de linhas, `--timeout` o tempo máximo
em segundos). Em Python: `execute_query(sql) -> QueryResult` (colunas, linhas e SQL executado).

O que o executor garante:

- **Somente leitura**: só `SELECT` ou `WITH ... SELECT`. Recusa `INSERT`, `UPDATE`, `DELETE`,
  `DROP`, `ALTER`, `CREATE`, `REPLACE`, `ATTACH`, `DETACH`, `PRAGMA`, `VACUUM`, `REINDEX`,
  `ANALYZE` e afins. O banco também é aberto em modo `mode=ro`.
- **Um único statement**, mesmo com o segundo escondido atrás de comentário.
- **Allowlist de tabelas** (`customers`, `products`, `orders`, `order_items`) e de funções:
  `sqlite_master`, `pragma_*`, `load_extension`, `readfile` etc. são recusados, com ou sem
  aspas/colchetes.
- **`LIMIT` com teto** (100 por padrão): acrescentado quando falta, cortado quando passa.
- **Timeout** (2 s por padrão) e erros de sintaxe viram mensagem clara, sem traceback.

Exemplos de recusa (saem com código 1):

```bash
uv run python -m sql_agent.query "SELECT 1; DROP TABLE orders"
```

```text
Erro: Apenas um statement por consulta é permitido.
```

```bash
uv run python -m sql_agent.query "SELECT sql FROM sqlite_master"
```

```text
Erro: Tabela não permitida: sqlite_master. Tabelas disponíveis: customers, order_items, orders, products.
```

## Próximos passos

O agente, as ferramentas do LLM (`run_sql`, que vai usar o executor acima, e `plot_chart`),
o endpoint de perguntas e os evals ainda **não existem** neste repositório; entram nos
próximos PRs. Veja o roadmap em [PROGRESSO.md](PROGRESSO.md).

## Licença

[MIT](LICENSE)
