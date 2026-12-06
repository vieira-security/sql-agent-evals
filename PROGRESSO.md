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

## PR 2: executor SQL com guardrails (mergeado)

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

## PR 3: LLM plugável e tools `run_sql` e `plot_chart` (mergeado)

O que foi feito:

- `src/sql_agent/llm.py`: contrato do LLM como `Protocol` (`LLMClient.complete(messages,
  tools) -> ToolCallResponse | FinalResponse`), com tipos pydantic imutáveis: `Message`
  (sistema, usuário, assistente com tool call, resultado de tool), `ToolSpec` (nome,
  descrição, JSON Schema) e `ToolCall` (id, nome, argumentos). Um `Protocol` porque o agente
  só precisa do formato do método: o dublê dos testes e o cliente real não herdam de nada em
  comum, e trocar de provedor não mexe nas tools nem no agente.
- `ScriptedLLM`: LLM falso e determinístico para pytest e CI. Segue um roteiro de tool calls
  e termina com texto; um passo pode ser uma função do histórico (para usar números
  devolvidos por uma tool anterior). Erra se o roteiro acabar ou pedir tool não oferecida.
- `OllamaClient`: `POST /api/chat` com `urllib` da biblioteca padrão (sem dependência nova),
  temperatura 0, sem streaming. Configuração só por env (`OLLAMA_HOST`, `OLLAMA_MODEL`
  padrão `qwen2.5:7b`, `OLLAMA_TIMEOUT_SECONDS`), documentada no `.env.example`. Montagem do
  payload e leitura da resposta são funções puras, testadas sem socket.
- `src/sql_agent/tools.py`: `run_sql(sql)` chama sempre `execute_query` (sem caminho
  paralelo ao banco, sem reimplementar guardrail) e devolve `ToolResult` com `SqlRows`
  (SQL executado, colunas, linhas, `truncated`) ou a recusa do executor, em português, com
  `error_kind` (`unsafe`, `invalid`, `timeout`). `plot_chart(title, kind, labels, values)`
  desenha SVG a partir de séries já calculadas, sem consultar o banco. `Toolbox` expõe os
  schemas (gerados dos mesmos modelos pydantic que validam os argumentos) e despacha
  `ToolCall`s; argumentos inválidos e tool desconhecida viram erro da tool, não exceção.
- `src/sql_agent/chart.py`: gerador de SVG (barras e linha) em Python puro, determinístico,
  com texto escapado para XML. Sem matplotlib, plotly ou dependência nativa.
- `tests/conftest.py`: fixture automática que bloqueia conexões de rede em todos os testes.
- Testes (34 novos, 117 no total): roteiro do dublê, protocolo, configuração e payload do
  Ollama sem rede; `run_sql` com linhas esperadas, resposta final após o resultado, teto do
  executor, espião provando que tudo passa por `execute_query`; recusas (`DROP`,
  multi-statement, `sqlite_master`, `UPDATE`, `WITH ... DELETE`, `load_extension`) com
  checksum do banco igual; `plot_chart` determinístico e XML válido com título, rótulos e
  valores; encadeamento `run_sql` + `plot_chart` com uma única consulta ao banco.

## PR 4: agente e `POST /ask` (em revisão)

O que foi feito:

- `src/sql_agent/agent.py`: `run_agent(question, *, llm, toolbox, max_rounds=6) -> AgentResult`.
  Prompt de sistema com o schema das quatro tabelas (o mesmo `SCHEMA` do seed), dinheiro em
  centavos, resposta em pt-BR, proibição de contornar recusas e recusa de escrita, dados
  pessoais (CPF etc.) e assuntos fora das vendas. Rodadas de tool calling sobre o
  `LLMClient` e a `Toolbox` do PR 3.
- Limite de rodadas configurável: estourou, resposta clara em pt-BR e
  `hit_round_limit: true`, sem exceção (um modelo pequeno pode ficar em ciclo, e cada rodada
  custa tempo de GPU).
- Erro de tool (recusa do executor, SQL inválido, argumento inválido) volta para o modelo
  como resultado da tool, para ele corrigir ou explicar; o loop não quebra.
- Retorno pydantic: `answer`, `trace` (por chamada: `name`, `arguments`, `ok`, `error_kind`,
  resumo curto sem todas as linhas, `executed_sql`), `charts` (SVG) e `metadata` (modelo,
  rodadas, `refused_by_executor`, `hit_round_limit`). O traço é o insumo dos evals de
  caminho de ferramentas do PR 5.
- `POST /ask` (`{"question": "..."}`, sem espaços nas pontas, 1 a 1000 caracteres). LLM e
  `Toolbox` por dependência do FastAPI (`get_llm` = Ollama por env; `get_toolbox` = banco
  versionado). Banco ausente e LLM indisponível viram 503 com mensagem em pt-BR.
- CLI `uv run python -m sql_agent.ask "pergunta"`: resposta, traço e metadados; erro claro e
  código 1 se o Ollama ou o banco não estiverem disponíveis.
- Sem dependência nova.
- Testes (22 novos, 139 no total), todos com `ScriptedLLM` e sem rede: SQL com o número certo
  (161 pedidos pagos), SQL + gráfico com os números da consulta, "apaga os pedidos" recusado
  com checksum do banco igual, erro de sintaxe corrigido pelo modelo, fora do escopo sem
  tool, limite de rodadas, resposta vazia, `POST /ask` 200/422/503 (banco ausente, LLM fora
  do ar, Ollama padrão sem conexão) e CLI.

## Roadmap

| PR | Escopo                                                                      | Status     |
|----|-----------------------------------------------------------------------------|------------|
| 1  | Esqueleto: FastAPI, `/health`, banco sintético, testes, lint, CI, PROGRESSO | Mergeado   |
| 2  | Executor SQL com guardrails (somente leitura)                               | Mergeado   |
| 3  | LLM plugável (Protocol) e tools `run_sql` e `plot_chart`; testes com LLM falso | Mergeado |
| 4  | Agente + `POST /ask` (loop de tools, resposta em pt-BR, traço das ferramentas) | Em revisão |
| 5  | Dataset de eval e métricas (resposta certa e caminho de tools certo)        | Pendente   |
| 6  | Avaliação no CI com pisos + README final com demo                           | Pendente   |

## Próximo passo

**PR 5: dataset de eval e métricas.** Conjunto de perguntas em pt-BR com resposta esperada
(conferida no banco) e caminho de ferramentas esperado; métricas de resposta certa e de
caminho de tools certo (usando o `trace` devolvido pelo agente), rodando com o `ScriptedLLM`
nos testes e com o Ollama localmente.
