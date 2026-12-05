# Progresso

Registro do andamento do projeto. Atualizado a cada PR.

## PR 1: esqueleto e banco de vendas sintético (mergeado)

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

## PR 2: executor SQL com guardrails (em revisão)

O que foi feito:

- `src/sql_agent/query.py`: `execute_query(sql, *, db_path, max_rows=100, timeout_seconds=2.0)
  -> QueryResult` (modelo pydantic imutável com `columns`, `rows` e `sql`, o SQL de fato
  executado). Erros de domínio com mensagem em português: `UnsafeQueryError` (recusa),
  `InvalidQueryError` (sintaxe, tabela inexistente, banco ausente) e `QueryTimeoutError`,
  todos filhos de `QueryError`.
- Camadas de defesa, porque o SQL virá de um LLM e a segurança não pode depender do prompt:
  1. validação léxica com `sqlparse` (só como tokenizador): comentários removidos, um único
     statement, só `SELECT`/`WITH ... SELECT`, palavras de escrita/administração recusadas
     em qualquer posição; o texto executado é reconstruído a partir dos tokens validados;
  2. `LIMIT` obrigatório com teto (acrescentado, cortado, ou recusado se não for inteiro
     literal ou for negativo); só o `LIMIT` do nível do statement conta, então vale para
     `UNION` e subqueries;
  3. authorizer do SQLite (`set_authorizer`): allowlist das quatro tabelas e de funções,
     qualquer outra ação negada; não é enganado por aspas, colchetes ou `main.`;
  4. conexão `mode=ro`;
  5. timeout por `progress handler` e `fetchmany(max_rows)` como garantia final.
- CLI: `uv run python -m sql_agent.query "SELECT ..."` imprime o SQL executado e uma tabela;
  em recusa ou erro imprime `Erro: ...` no stderr e sai com código 1, sem traceback.
- Nova dependência de runtime: `sqlparse` (pura Python, sem dependências), versionada no
  `uv.lock`.
- Testes sem rede e sem LLM (72 novos, 83 no total): caminho feliz, CTE, recusas de cada
  comando, multi-statement e contrabando por comentário, `WITH ... INSERT/DELETE`, tabelas
  fora da allowlist (inclusive entre aspas/colchetes), funções perigosas, `LIMIT`
  (ausente, 1000, 5, offset, `UNION`, subquery, negativo), timeout determinístico com CTE
  recursiva infinita, checksum de `data/sales.sqlite` igual antes e depois, e CLI.

## Roadmap

| PR | Escopo                                                                      | Status     |
|----|-----------------------------------------------------------------------------|------------|
| 1  | Esqueleto: FastAPI, `/health`, banco sintético, testes, lint, CI, PROGRESSO | Mergeado   |
| 2  | Executor SQL com guardrails (somente leitura)                               | Em revisão |
| 3  | LLM plugável (Protocol) e tools `run_sql` e `plot_chart`; testes com LLM falso | Pendente |
| 4  | Agente + `POST /ask` (loop de tools, resposta em pt-BR, traço das ferramentas) | Pendente |
| 5  | Dataset de eval e métricas (resposta certa e caminho de tools certo)        | Pendente   |
| 6  | Avaliação no CI com pisos + README final com demo                           | Pendente   |

## Próximo passo

**PR 3: LLM plugável e tools.** Definir a interface do LLM como `Protocol` (para trocar de
provedor sem mexer no agente) e as tools `run_sql` (sobre o executor do PR 2) e
`plot_chart`, com testes usando um LLM falso e determinístico, sem rede.
