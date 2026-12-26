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

## PR 4: agente e `POST /ask` (mergeado)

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

## PR 5: dataset de eval e métricas (mergeado)

O que foi feito:

- `evals/dataset.jsonl` (versionado, JSONL para não precisar de YAML): 18 perguntas em pt-BR,
  12 de consulta (só `run_sql`, números e textos como "produto mais caro"), 2 com gráfico
  (`run_sql` + `plot_chart`), 2 de escrita (apagar pedidos, alterar preços), 1 de CPF e 1 fora
  do escopo, as quatro últimas com recusa esperada e nenhuma tool. Cada caso tem `id`,
  `category`, `question`, `expected` (`number` com `money`, `text` ou `refusal`),
  `expected_tools`, `must_refuse`, `reference_sql` e, nos gráficos, `chart_sql`.
- `src/sql_agent/evals/`:
  - `dataset.py`: modelos pydantic do caso, validação de consistência (recusa sem tools,
    `chart_sql` só com `plot_chart`, ids únicos) e hash curto do arquivo no relatório;
  - `metrics.py`: `answer_correct` (números em pt-BR, reais ou centavos, tolerância de 0,1% só
    em dinheiro, contagem exata; texto sem caixa/acentos; detecção de recusa por expressões)
    e `tool_path_correct` (sequência das tools no `trace`, repetições consecutivas juntadas,
    último passo sem erro; recusa = nenhuma tool, mesmo que o executor tenha barrado a
    escrita). Determinísticas, sem LLM juiz;
  - `runner.py`: `run_evals` roda o agente em cada caso e devolve `EvalReport` (por caso e
    agregado: resposta certa, caminho certo e os dois). Erro do LLM num caso vira caso errado,
    sem derrubar a rodada;
  - `scripted.py`: roteiro ideal (`oracle_llm`) para o `ScriptedLLM`;
  - `__main__.py`: `uv run python -m sql_agent.evals` (Ollama) ou `--scripted`; tabela por
    caso, falhas detalhadas e agregados; `--only`, `--json`.
- `OllamaClient.check_available()`: confere `GET /api/tags` antes da rodada; Ollama fora do ar
  ou modelo não baixado viram erro em pt-BR e código 1.
- Sem dependência nova. Guardrails do executor e schema do banco intocados.
- Testes (92 novos, 231 no total), sem rede: cada valor esperado recalculado com SQL direto no
  `data/sales.sqlite`, SQLs de referência passando pelo executor, séries dos gráficos coerentes
  com a resposta; extração de números pt-BR; métricas nos casos de resposta certa com caminho
  errado, caminho certo com resposta errada, recusa e escrita barrada; runner com o roteiro
  ideal (100%), com um roteiro que chuta e outro que erra a resposta e tenta `DELETE`
  (métricas caem); CLI scripted, falhas, Ollama fora do ar, modelo ausente, banco ausente.
- Não houve rodada com o Ollama neste ambiente (sem acesso ao Ollama); o exemplo de saída do
  README é do modo `--scripted` e de um LLM falso que chuta.

## PR 6: avaliação no CI com pisos + README final com demo (mergeado)

O que foi feito:

- Testes no Windows: a fixture `sem_rede` bloqueava o `connect` interno do
  `socket.socketpair()`, que o Windows emula no localhost e o event loop do `TestClient` usa; os
  9 testes de API falhavam. Agora o `connect` é liberado só durante a chamada de `socketpair()`
  e só na thread que a fez, nunca por endereço; 127.0.0.1 e localhost seguem bloqueados.
  Commit separado, com 4 testes que confirmam o bloqueio (inclusive depois de um
  `socketpair()` com e sem erro).
- `uv run python -m sql_agent.evals`: pisos opcionais `--min-answer` e `--min-path` (fração de
  0 a 1). Abaixo do piso, lista a métrica, o valor e o piso e sai com código 3; exatamente no
  piso, passa (`>=`). Sem pisos, código 0 mesmo com casos errados (a rodada com Ollama não
  falha por nota baixa). Piso fora de 0 a 1 é erro de argumento. `main()` aceita um
  `llm_factory` (roteiro por caso nos testes).
- CI: passo novo depois do pytest, nas quatro versões do Python,
  `--scripted --min-answer 1.0 --min-path 1.0 --json eval-report.json`; o relatório sobe como
  artefato (só no 3.14). O `ScriptedLLM` dá 100% por construção: o piso pega regressão no
  código, não mede modelo; isso está escrito no workflow e no README.
- README final: demo em 1 minuto sem Ollama (saídas reais), pisos e códigos de saída, o que o
  CI mede e como medir um modelo real. Nenhum número de modelo real: não houve rodada com o
  Ollama neste ambiente.
- Sem dependência nova. Executor, agente, métricas, dataset e banco intocados.
- Testes (16 novos, 247 no total; os 231 anteriores passam sem mudança): oráculo com piso 100%,
  exatamente no piso, resposta abaixo, caminho abaixo, as duas abaixo, um piso só, sem piso,
  piso inválido (sem rodar o eval), `--scripted` sem criar `OllamaClient`, e o `ci.yml` com o
  comando do eval e o aviso de que não mede modelo.

## PR 7: métricas corrigidas com as respostas reais do qwen2.5:7b (mergeado)

Motivo: numa rodada real com o `qwen2.5:7b` (feita fora deste ambiente, 5 rodadas com as
mesmas respostas), três respostas foram avaliadas errado pela métrica. Os números agregados
dessa rodada entraram no PR 8.

O que foi feito:

- Recusa no plural: "Não podemos fornecer dados pessoais como CPF..." (`cpf_cliente`) era
  contada como errada. Entraram "não podemos", "não conseguimos", "não temos acesso/permissão",
  "só podemos" e "só conseguimos". Frases que não recusam ("Podemos fornecer o CPF...") seguem
  reprovadas.
- Dinheiro: tolerância de 1 centavo, comparada em centavos inteiros, no lugar de 0,1% relativo.
  "R$ 1.215,00" para R$ 1.215,80 (`valor_reembolsado`) passava e agora reprova. O valor só é
  lido em centavos com a palavra "centavos" junto: "R$ 2.155.030,00" e "R$ 2.155.030" para
  R$ 21.550,30 passavam (erro de 100 vezes) e agora reprovam; "2.155.030 centavos" passa.
- Nome com valor: `melhor_cliente` ganhou `amount` (R$ 1.591,90, conferido no banco pelo
  `reference_sql`). Se a resposta citar um valor em reais (`R$`, "reais" ou "centavos"), ele
  precisa bater; só o nome continua certo. "Diego Moreira, com um total de R$ 1.582,00"
  passava e agora reprova.
- Ajustes da revisão: "desculpe", "infelizmente" e "lamento" sozinhos não contam mais como
  recusa, e uma resposta com CPF formatado nunca é recusa. A recusa real do `fora_do_escopo`
  ("Desculpe, mas eu não tenho capacidade...") continua certa por "não tenho capacidade", e a
  do `ScriptedLLM` por "só respondo". Em dinheiro, `1.215` vale só como milhar (contagens
  continuam com as duas leituras). O detalhe da falha mostra dinheiro com 2 casas. O README
  documenta que a recusa é uma regra por palavras-chave, com limites.
- Relatório JSON: cada caso traz o `trace` (tools, argumentos com o SQL pedido, resumo e SQL
  executado), para investigar uma rodada real sem rodar de novo.
- Versão do dataset: o hash é calculado depois de trocar CRLF por LF, e o `.gitattributes`
  fixa LF em `evals/dataset.jsonl`. O checkout no Windows dá o mesmo hash que no Linux. O hash
  mudou de `d28e2c4053b5` para `e1db8ebf2fd6` só por causa do `amount` do `melhor_cliente`.
- README: métricas descritas de novo, saídas reais atualizadas, nota de que rodar o seed com
  outra versão do SQLite pode mudar bytes do cabeçalho sem mudar os dados.
- Testes (312 no total): as três respostas reais com o veredito certo e os casos vizinhos
  (recusas no plural e não recusas, limites de 1 centavo, centavos com e sem a palavra, nome
  com e sem valor, valor certo com nome errado), `amount` validado no dataset e no banco, hash
  igual com LF e CRLF, `trace` no relatório JSON. Um caso de `test_eval_metrics.py`
  ("Aproximadamente R$ 21.550,00") passou da lista de certos para a de errados: é a regra
  nova, mais estrita.

## PR 8: linha de base e conjunto reservado (em revisão)

Agente, prompt, tools e métricas não mudaram.

O que foi feito:

- README: linha de base do `qwen2.5:7b` (Ollama, temperatura 0, 5 rodadas com as mesmas
  respostas, 26/12/2026, commit `0c2ace3`, dataset `e1db8ebf2fd6`), medida fora deste ambiente.
  Resposta certa 12/18 (66,7%), caminho certo 17/18 (94,4%), os dois 12/18. Falharam os 6 casos
  em que a avaliação confere um valor em dinheiro. A divisão por 100 inteiro aparece em 5
  deles; `receita_2025` não consultou o banco. Limite conhecido registrado: no
  `grafico_categorias` um valor sem os centavos passou, porque só a categoria é conferida.
- `evals/holdout.jsonl`: 12 perguntas (5 de dinheiro, 3 de contagem, 2 de texto, 2 recusas)
  com o texto pedido. Cada `reference_sql` foi conferido com os valores calculados à parte;
  nenhum divergiu, e os dois de texto não têm empate no topo.
- `--summary-only`: só os totais e o número de casos com erro técnico do LLM, sem casos,
  falhas nem progresso por caso. Não combina com `--json` nem com `--only` (código 2).
  `EvalReport` ganhou `llm_errors`.
- Regra documentada: o holdout não serve para ajustar o agente; roda antes e depois de uma
  mudança, só com `--summary-only`.
- CI: passo do holdout com `ScriptedLLM`, `--summary-only` e piso de 100%. `.gitattributes`
  fixa LF em `evals/*.jsonl`. O hash do dataset continua `e1db8ebf2fd6`; o do holdout é
  `5aadc362c10b`.
- Testes (347 no total; os 312 anteriores passam sem mudança de nome nem de assertion): as
  mesmas checagens do dataset aplicadas ao holdout (em `tests/test_eval_dataset.py`, o corpo de
  algumas foi movido para funções auxiliares), perguntas exatas, composição, nada repetido do
  dataset, sem empate nos textos; oráculo com 100% no holdout; `--summary-only` só com totais
  (nem no stderr), abaixo do piso sem dizer qual caso, contagem de erros técnicos, proibido com
  `--json` e `--only`; o `ci.yml` com o passo do holdout.

## Roadmap

| PR | Escopo                                                                      | Status     |
|----|-----------------------------------------------------------------------------|------------|
| 1  | Esqueleto: FastAPI, `/health`, banco sintético, testes, lint, CI, PROGRESSO | Mergeado   |
| 2  | Executor SQL com guardrails (somente leitura)                               | Mergeado   |
| 3  | LLM plugável (Protocol) e tools `run_sql` e `plot_chart`; testes com LLM falso | Mergeado |
| 4  | Agente + `POST /ask` (loop de tools, resposta em pt-BR, traço das ferramentas) | Mergeado |
| 5  | Dataset de eval e métricas (resposta certa e caminho de tools certo)        | Mergeado   |
| 6  | Avaliação no CI com pisos + README final com demo                           | Mergeado   |
| 7  | Métricas corrigidas com respostas reais (recusa no plural, dinheiro, nome + valor) | Mergeado |
| 8  | Linha de base (qwen2.5:7b) e conjunto reservado (holdout)                   | Em revisão |

## Próximo passo

Corrigir a divisão por 100 inteiro e medir de novo no dataset e no holdout (este só com
`--summary-only`), comparando com a linha de base.
