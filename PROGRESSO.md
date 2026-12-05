# Progresso

Registro do andamento do projeto. Atualizado a cada PR.

## PR 1: esqueleto e banco de vendas sintético

O que foi feito:

- Projeto Python (`requires-python >=3.11`) gerenciado com uv, `uv.lock` versionado,
  pacote em `src/sql_agent/`.
- Dependências de runtime: FastAPI, uvicorn e pydantic. Desenvolvimento: pytest, ruff e
  httpx2 (cliente HTTP exigido pelo `TestClient` do Starlette).
- API FastAPI com `GET /health` retornando `{"status": "ok"}`.
- Gerador determinístico do banco da Aurora Papelaria (`uv run python -m sql_agent.seed`),
  só com `sqlite3` da biblioteca padrão: 50 clientes, 20 produtos, 200 pedidos e 515 itens,
  dinheiro em centavos inteiros, datas fixas. `data/sales.sqlite` (~36 KB) versionado.
- Testes sem rede: `/health`, determinismo do seed (duas gerações byte a byte iguais),
  arquivo versionado igual ao gerado, schema exato, valores de `status`, preços e
  quantidades inteiros não negativos, integridade das FKs.
- Ruff (line-length 100, py311, regras E/F/W/I/B/UP/SIM) e CI no GitHub Actions com matriz
  Python 3.11, 3.12, 3.13 e 3.14.
- README parcial, LICENSE MIT, `.gitignore` e `.env.example` (sem segredos).

## Roadmap

| PR | Escopo                                                                      | Status     |
|----|-----------------------------------------------------------------------------|------------|
| 1  | Esqueleto: FastAPI, `/health`, banco sintético, testes, lint, CI, PROGRESSO | Em revisão |
| 2  | Executor SQL com guardrails (somente leitura)                               | Pendente   |
| 3  | LLM plugável (Protocol) e tools `run_sql` e `plot_chart`; testes com LLM falso | Pendente |
| 4  | Agente + `POST /ask` (loop de tools, resposta em pt-BR, traço das ferramentas) | Pendente |
| 5  | Dataset de eval e métricas (resposta certa e caminho de tools certo)        | Pendente   |
| 6  | Avaliação no CI com pisos + README final com demo                           | Pendente   |

## Próximo passo

**PR 2: executor SQL com guardrails.** Executar consultas no `data/sales.sqlite` apenas em
modo somente leitura, bloqueando DDL/DML e múltiplos statements, aplicando `LIMIT` e
timeout, e permitindo só as quatro tabelas (`customers`, `products`, `orders`,
`order_items`).
