# sql-agent-evals

[![CI](https://github.com/vieira-security/sql-agent-evals/actions/workflows/ci.yml/badge.svg)](https://github.com/vieira-security/sql-agent-evals/actions/workflows/ci.yml)

Agente SQL que responde em português perguntas sobre um banco de vendas, com tool calling,
guardrails contra queries perigosas e uma suíte de evals que mede se a resposta está certa
**e** se o caminho das ferramentas foi o certo. Roda localmente, sem chave paga.

> **Estado atual: agente e `POST /ask`.** Este repositório tem a API FastAPI (`/health` e
> `POST /ask`), o banco de vendas sintético, o executor SQL somente leitura com guardrails, a
> interface plugável do LLM (cliente Ollama e um LLM falso para testes), as tools `run_sql` e
> `plot_chart`, o loop do agente com traço das ferramentas, uma CLI, os testes e o CI. O
> dataset de eval e as métricas entram nos próximos PRs. Acompanhe em [PROGRESSO.md](PROGRESSO.md).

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

O agente manda SQL escrito por um LLM para o executor em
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

## LLM plugável e tools (`run_sql`, `plot_chart`)

O agente conversa com o LLM em rodadas de *tool calling*. O contrato fica em
`src/sql_agent/llm.py`: `LLMClient` é um `Protocol` com um único método,
`complete(messages, tools)`, que recebe o histórico (sistema + conversa) e as tools
disponíveis (nome, descrição e JSON Schema dos argumentos) e devolve **ou** uma
`ToolCallResponse` (nome + argumentos) **ou** uma `FinalResponse` (texto). Depois que a tool
roda, o chamador acrescenta ao histórico a chamada e o resultado (ok ou erro) e pede a
próxima rodada. Trocar de provedor é escrever outra classe com o mesmo método; tools e
agente não mudam.

Implementações:

- `ScriptedLLM`: LLM falso e determinístico, que segue um roteiro prefixado de tool calls e
  termina com uma resposta em texto. É o que **os testes e o CI usam: sem rede, sem Ollama**.
- `OllamaClient`: fala com um [Ollama](https://ollama.com) local (`POST /api/chat`), só com
  a biblioteca padrão. **Opcional**, configurado só por variáveis de ambiente (veja
  `.env.example`): `OLLAMA_HOST` (padrão `http://127.0.0.1:11434`), `OLLAMA_MODEL` (padrão
  `qwen2.5:7b`, licença Apache 2.0, com tool calling) e `OLLAMA_TIMEOUT_SECONDS` (padrão 120).
  Nenhuma chave é necessária.

As tools ficam em `src/sql_agent/tools.py` e devolvem um `ToolResult` (ok com dados, ou erro
com mensagem em português). `Toolbox` junta as duas, expõe os schemas (`specs`) e despacha
uma `ToolCall` do modelo validando os argumentos:

- `run_sql(sql)` passa **sempre** pelo `execute_query` do executor acima (mesmo teto de
  `LIMIT`, timeout, allowlist, modo somente leitura). Não existe caminho paralelo ao banco:
  se o executor recusa, a tool devolve a recusa, sem tentar "consertar" o SQL.
- `plot_chart(title, kind, labels, values)` desenha um gráfico SVG (`bar` ou `line`) a
  partir de números **já calculados**, com um gerador pequeno em Python puro (sem
  matplotlib nem dependência nativa). Não consulta o banco. A saída tem o SVG, um id estável
  (hash do conteúdo) e, se a `Toolbox` tiver `chart_dir`, o caminho do arquivo gravado.

Exemplo por código, com dados fixos:

```python
from sql_agent.tools import plot_chart, run_sql

resultado = run_sql("SELECT status, count(*) AS pedidos FROM orders GROUP BY status")
print(resultado.data.rows)  # [['cancelled', 25], ['paid', 161], ['refunded', 14]]

recusa = run_sql("DROP TABLE orders")
print(recusa.error)  # Comando não permitido: DROP. Apenas consultas de leitura ...

grafico = plot_chart("Pedidos por status", "bar", ["cancelled", "paid", "refunded"], [25, 161, 14])
print(grafico.data.svg[:4])  # <svg
```

## Agente e `POST /ask`

O loop do agente fica em `src/sql_agent/agent.py`. Ele recebe uma pergunta em português,
monta o prompt de sistema (schema das quatro tabelas, dinheiro em centavos, responder em
pt-BR, não tentar contornar recusas, recusar escrita e dados pessoais como CPF) e roda
rodadas de *tool calling* sobre o `LLMClient` e a `Toolbox` até a resposta final:

- **Limite de rodadas** (6 por padrão, parâmetro `max_rounds`): se o modelo ficar em ciclo, o
  agente para e responde em português que não conseguiu concluir, sem exceção.
- **Erro de tool volta para o modelo** como resultado da tool (`ok: false` e a mensagem do
  executor): o modelo pode corrigir o SQL ou explicar a recusa; o loop não quebra.
- **Traço devolvido**: para cada chamada, `name`, `arguments`, `ok`, `error_kind`, um resumo
  curto do resultado (sem todas as linhas) e o SQL de fato executado. Também vêm os gráficos
  gerados (SVG) e metadados (modelo, rodadas, recusa do executor, limite atingido).

**Uso real precisa do [Ollama](https://ollama.com) rodando com o modelo baixado** (padrão
`qwen2.5:7b`, configurável em `OLLAMA_MODEL`, veja `.env.example`):

```bash
ollama pull qwen2.5:7b
```

```bash
uv run uvicorn sql_agent.main:app
```

```bash
curl -s -X POST http://127.0.0.1:8000/ask -H 'Content-Type: application/json' -d '{"question": "Quantos pedidos foram pagos?"}'
```

Formato da resposta (este exemplo é o do teste com o LLM falso; o número 161 é o do banco
versionado, e com o Ollama o texto da resposta e o SQL dependem do modelo):

```json
{
  "question": "Quantos pedidos foram pagos?",
  "answer": "Foram 161 pedidos pagos.",
  "trace": [
    {
      "name": "run_sql",
      "arguments": {"sql": "SELECT count(*) AS pedidos FROM orders WHERE status = 'paid'"},
      "ok": true,
      "summary": "1 linha; colunas: pedidos; primeira: [161]",
      "error_kind": null,
      "executed_sql": "SELECT count(*) AS pedidos FROM orders WHERE status = 'paid' LIMIT 100"
    }
  ],
  "charts": [],
  "metadata": {
    "model": "ScriptedLLM",
    "rounds": 2,
    "max_rounds": 6,
    "refused_by_executor": false,
    "hit_round_limit": false
  }
}
```

Erros: pergunta vazia ou com mais de 1000 caracteres devolve **422**; banco ausente ou
Ollama fora do ar devolvem **503** com mensagem em português (sem traceback).

CLI (também usa o Ollama; se ele não estiver no ar, imprime `Erro: ...` e sai com código 1):

```bash
uv run python -m sql_agent.ask "Quantos pedidos foram pagos?"
```

A saída mostra a resposta, cada ferramenta chamada (argumentos, ok/erro e resumo) e os
metadados. Opções: `--db`, `--max-rounds` e `--chart-dir` (onde gravar os SVGs).

**Testes e CI não usam o Ollama**: o LLM é trocado pelo `ScriptedLLM` via
`app.dependency_overrides`, e a rede fica bloqueada em todos os testes.

## Próximos passos

O dataset de eval, as métricas (resposta certa e caminho de ferramentas certo) e a avaliação
no CI ainda **não existem** neste repositório; entram nos próximos PRs. Veja o roadmap em
[PROGRESSO.md](PROGRESSO.md).

## Licença

[MIT](LICENSE)
