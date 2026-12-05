"""Executor SQL somente leitura, com guardrails, para o banco de vendas.

O agente (PRs seguintes) vai mandar para cá SQL escrito por um LLM. Por isso a segurança
fica aqui, no executor, e não no prompt: qualquer SQL, venha de onde vier, passa pelas
mesmas camadas antes de tocar no banco.

Camadas, da primeira à última:

1. Validação léxica (sqlparse como tokenizador, sem regex): remove comentários, exige um
   único statement, exige ``SELECT`` ou ``WITH ... SELECT`` e recusa palavras de escrita ou
   administração (``INSERT``, ``DROP``, ``ATTACH``, ``PRAGMA`` etc.) em qualquer posição.
2. ``LIMIT`` obrigatório: acrescentado quando falta, cortado no teto quando passa dele.
   O texto executado é reconstruído a partir dos mesmos tokens validados.
3. Authorizer do SQLite (``set_authorizer``): na compilação da query, o próprio SQLite
   informa cada tabela lida e cada função chamada. Só passam as quatro tabelas da
   allowlist e funções de uma allowlist; qualquer outra ação (escrita, PRAGMA, ATTACH,
   ``sqlite_master``) é negada. Aspas, colchetes ou comentários não enganam essa camada.
4. Conexão aberta em modo somente leitura (``mode=ro``).
5. Timeout por ``progress handler`` e, por garantia, no máximo ``max_rows`` linhas lidas.

Uso pela linha de comando:
    uv run python -m sql_agent.query "SELECT name, city FROM customers LIMIT 5"
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict
from sqlparse import lexer
from sqlparse import tokens as T

DEFAULT_DB_PATH = Path("data") / "sales.sqlite"
DEFAULT_MAX_ROWS = 100
DEFAULT_TIMEOUT_SECONDS = 2.0
MAX_SQL_LENGTH = 10_000

ALLOWED_TABLES = frozenset({"customers", "products", "orders", "order_items"})

# Funções que uma consulta analítica precisa. Qualquer outra (load_extension, readfile,
# writefile, fts3_tokenizer, sqlite_* etc.) é negada pelo authorizer.
ALLOWED_FUNCTIONS = frozenset(
    {
        # agregação
        "avg", "count", "group_concat", "max", "min", "string_agg", "sum", "total",
        # janela
        "cume_dist", "dense_rank", "first_value", "lag", "last_value", "lead",
        "nth_value", "ntile", "percent_rank", "rank", "row_number",
        # escalares
        "abs", "char", "coalesce", "concat", "concat_ws", "format", "glob", "hex", "iif",
        "ifnull", "instr", "length", "like", "likely", "lower", "ltrim", "nullif", "printf",
        "replace", "round", "rtrim", "sign", "substr", "substring", "trim", "typeof",
        "unicode", "unlikely", "upper",
        # datas
        "date", "datetime", "julianday", "strftime", "time", "timediff", "unixepoch",
    }
)  # fmt: skip

# Nomes recusados já na validação léxica, com mensagem própria (mesmo que a função nem
# exista nesta build do SQLite, a resposta deve ser "não permitido", não "não existe").
DANGEROUS_FUNCTIONS = frozenset(
    {"load_extension", "readfile", "writefile", "edit", "fts3_tokenizer", "zipfile"}
)

# Palavras que nunca aparecem numa consulta de leitura.
FORBIDDEN_KEYWORDS = frozenset(
    {
        "ALTER", "ANALYZE", "ATTACH", "CREATE", "DELETE", "DETACH", "DROP", "INSERT",
        "MERGE", "PRAGMA", "REINDEX", "RENAME", "REPLACE", "TRUNCATE", "UPDATE", "UPSERT",
        "VACUUM",
    }
)  # fmt: skip

_ALLOWED_ACTIONS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION}
_ALLOWED_ACTIONS.add(getattr(sqlite3, "SQLITE_RECURSIVE", 33))


class QueryResult(BaseModel):
    """Resultado de uma consulta: colunas, linhas e o SQL de fato executado."""

    model_config = ConfigDict(frozen=True)

    columns: list[str]
    rows: list[tuple[Any, ...]]
    sql: str

    @property
    def row_count(self) -> int:
        return len(self.rows)


class QueryError(Exception):
    """Erro de domínio do executor. A mensagem já vem pronta para o usuário."""


class UnsafeQueryError(QueryError):
    """A consulta foi recusada pelos guardrails (não é somente leitura, tabela fora da
    allowlist, mais de um statement etc.)."""


class InvalidQueryError(QueryError):
    """A consulta é inválida (sintaxe, coluna inexistente, banco ausente etc.)."""


class QueryTimeoutError(QueryError):
    """A consulta passou do tempo máximo e foi interrompida."""


_Token = tuple[Any, str]


def _tokenize(sql: str) -> list[_Token]:
    return list(lexer.Lexer.get_default_instance().get_tokens(sql))


def _is_blank(token: _Token) -> bool:
    ttype, _ = token
    return ttype in T.Whitespace or ttype in T.Newline or ttype in T.Comment


def _meaningful(tokens: Iterable[_Token]) -> list[_Token]:
    return [t for t in tokens if not _is_blank(t)]


def _strip_comments(tokens: list[_Token]) -> list[_Token]:
    """Troca cada comentário por um espaço. Os tokens resultantes são exatamente o que
    será validado e executado: nada escondido em comentário chega ao SQLite."""
    return [(T.Whitespace, " ") if t[0] in T.Comment else t for t in tokens]


def _split_statements(tokens: list[_Token]) -> list[list[_Token]]:
    statements: list[list[_Token]] = [[]]
    for token in tokens:
        if token[0] in T.Punctuation and token[1] == ";":
            statements.append([])
        else:
            statements[-1].append(token)
    return [s for s in statements if _meaningful(s)]


def _depths(tokens: Sequence[_Token]) -> list[int]:
    """Profundidade de parênteses de cada token (0 = nível do statement)."""
    depth = 0
    result = []
    for ttype, value in tokens:
        if ttype in T.Punctuation and value == ")":
            depth -= 1
        result.append(depth)
        if ttype in T.Punctuation and value == "(":
            depth += 1
    return result


def _validate(tokens: list[_Token]) -> None:
    words = _meaningful(tokens)
    first = words[0][1].upper()
    if first not in {"SELECT", "WITH"}:
        prefix = f"Comando não permitido: {first}. " if first in FORBIDDEN_KEYWORDS else ""
        raise UnsafeQueryError(
            f"{prefix}Apenas consultas de leitura (SELECT ou WITH ... SELECT) são aceitas."
        )

    for i, (ttype, value) in enumerate(words):
        upper = value.upper()
        if ttype in T.Error:
            raise InvalidQueryError(f"Erro de sintaxe perto de {value!r}.")
        if ttype in T.String and "\\" in value:
            # O sqlparse trata \' como escape (estilo MySQL); o SQLite não. Para que o
            # texto validado e o texto executado nunca divirjam, recusamos o caso.
            raise UnsafeQueryError("Barra invertida (\\) em texto entre aspas não é aceita.")
        if ttype in T.Keyword and upper in FORBIDDEN_KEYWORDS:
            next_value = words[i + 1][1] if i + 1 < len(words) else ""
            if upper == "REPLACE" and next_value == "(":
                continue  # a função replace(texto, de, para) é permitida
            raise UnsafeQueryError(
                f"Comando não permitido: {upper}. Apenas consultas de leitura são aceitas."
            )
        name = value.strip('"`[]').lower()
        if ttype in (T.Name, T.String.Symbol) and name in DANGEROUS_FUNCTIONS:
            raise UnsafeQueryError(f"Função não permitida: {name}.")

    if first == "WITH":
        # Num WITH, o statement final (fora dos parênteses das CTEs) tem que ser SELECT.
        final = next(
            (
                value.upper()
                for (ttype, value), depth in zip(words, _depths(words), strict=True)
                if depth == 0 and ttype in T.Keyword.DML
            ),
            None,
        )
        if final != "SELECT":
            raise UnsafeQueryError(
                "Num WITH, o statement final precisa ser um SELECT "
                f"(encontrado: {final or 'nenhum'})."
            )


def _apply_limit(tokens: list[_Token], max_rows: int) -> str:
    """Devolve o SQL a executar, com o LIMIT do nível do statement garantido e <= teto.

    Só o último LIMIT fora de parênteses limita o resultado final (num UNION ele vale
    para o composto inteiro). LIMITs de subqueries não importam: o externo manda.
    """
    tokens = list(tokens)
    while tokens and _is_blank(tokens[-1]):
        tokens.pop()
    depths = _depths(tokens)
    limit_positions = [
        i
        for i, ((ttype, value), depth) in enumerate(zip(tokens, depths, strict=True))
        if depth == 0 and ttype in T.Keyword and value.upper() == "LIMIT"
    ]
    if not limit_positions:
        return "".join(v for _, v in tokens).strip() + f" LIMIT {max_rows}"

    start = limit_positions[-1]
    tail = [(i, t) for i, t in enumerate(tokens) if i > start and not _is_blank(t)]
    shape = ["int" if ttype in T.Number.Integer else value.upper() for _, (ttype, value) in tail]
    # Formas aceitas: LIMIT n | LIMIT n OFFSET m | LIMIT m, n (no SQLite, m é o offset).
    if shape == ["int"] or shape == ["int", "OFFSET", "int"]:
        limit_index = tail[0][0]
    elif shape == ["int", ",", "int"]:
        limit_index = tail[2][0]
    else:
        raise UnsafeQueryError(
            "O LIMIT precisa ser um número inteiro literal (ex.: LIMIT 10 ou LIMIT 10 OFFSET 20)."
        )
    requested = int(tokens[limit_index][1])
    if requested < 0:
        raise UnsafeQueryError("LIMIT negativo não é aceito (no SQLite ele significa sem limite).")
    tokens[limit_index] = (T.Number.Integer, str(min(requested, max_rows)))
    return "".join(v for _, v in tokens).strip()


def _cte_names(sql: str) -> frozenset[str]:
    """Nomes definidos como CTE (``nome AS (`` ou ``nome(colunas) AS (``).

    Uma CTE recursiva lida sem colunas (ex.: ``SELECT count(*) FROM c``) aparece no
    authorizer como leitura da "tabela" ``c``. Esses nomes são liberados só nesse caso;
    nomes de tabelas internas (``sqlite_*``, ``pragma_*``) nunca entram.
    """
    words = _meaningful(_tokenize(sql))
    names = set()
    for i, (ttype, value) in enumerate(words):
        if not (ttype in T.Name or ttype in T.String.Symbol):
            continue
        j = i + 1
        if j < len(words) and words[j][1] == "(":  # lista de colunas opcional
            depths = _depths(words[j:])
            j += next((k for k, d in enumerate(depths) if k and d == 0), len(depths))
            j += 1
        if j + 1 < len(words) and words[j][1].upper() == "AS" and words[j + 1][1] == "(":
            names.add(value.strip('"`[]').lower())
    return frozenset(n for n in names if not n.startswith(("sqlite_", "pragma_")))


def prepare_query(sql: str, *, max_rows: int = DEFAULT_MAX_ROWS) -> str:
    """Valida o SQL e devolve o texto que será executado (sem comentários, com LIMIT).

    Não toca no banco. Levanta ``UnsafeQueryError`` ou ``InvalidQueryError``.
    """
    if max_rows < 1:
        raise ValueError("max_rows precisa ser pelo menos 1")
    if len(sql) > MAX_SQL_LENGTH:
        raise UnsafeQueryError(f"Consulta longa demais (máximo de {MAX_SQL_LENGTH} caracteres).")
    tokens = _strip_comments(_tokenize(sql))
    statements = _split_statements(tokens)
    if not statements:
        raise InvalidQueryError("Consulta vazia.")
    if len(statements) > 1:
        raise UnsafeQueryError("Apenas um statement por consulta é permitido.")
    statement = statements[0]
    _validate(statement)
    return _apply_limit(statement, max_rows)


def _authorizer(denials: list[str], cte_names: frozenset[str]):
    def authorize(
        action: int, arg1: str | None, arg2: str | None, db_name: str | None, _source: str | None
    ) -> int:
        if action not in _ALLOWED_ACTIONS:
            denials.append("Operação não permitida: apenas leitura das tabelas de vendas.")
            return sqlite3.SQLITE_DENY
        is_cte_read = arg2 == "" and db_name is None and (arg1 or "").lower() in cte_names
        if action == sqlite3.SQLITE_READ and is_cte_read:
            return sqlite3.SQLITE_OK  # leitura sem coluna de uma CTE, não de tabela do banco
        if action == sqlite3.SQLITE_READ and (
            db_name not in (None, "main") or (arg1 or "").lower() not in ALLOWED_TABLES
        ):
            denials.append(
                f"Tabela não permitida: {arg1}. Tabelas disponíveis: "
                + ", ".join(sorted(ALLOWED_TABLES))
                + "."
            )
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() not in ALLOWED_FUNCTIONS:
            denials.append(f"Função não permitida: {arg2}.")
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    return authorize


def _open_readonly(db_path: Path) -> sqlite3.Connection:
    if not db_path.is_file():
        raise InvalidQueryError(
            f"Banco não encontrado em {db_path}. Gere-o com: uv run python -m sql_agent.seed"
        )
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    return sqlite3.connect(uri, uri=True)


def execute_query(
    sql: str,
    *,
    db_path: Path | str = DEFAULT_DB_PATH,
    max_rows: int = DEFAULT_MAX_ROWS,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> QueryResult:
    """Executa uma consulta de leitura com todos os guardrails.

    Levanta ``UnsafeQueryError`` (recusa), ``InvalidQueryError`` (sintaxe, banco ausente)
    ou ``QueryTimeoutError`` (tempo esgotado). Nunca escreve no banco.
    """
    executed_sql = prepare_query(sql, max_rows=max_rows)
    conn = _open_readonly(Path(db_path))
    denials: list[str] = []
    timed_out = False
    deadline = time.monotonic() + timeout_seconds

    def check_deadline() -> int:
        nonlocal timed_out
        if time.monotonic() > deadline:
            timed_out = True
            return 1  # valor diferente de zero interrompe a query
        return 0

    try:
        conn.set_authorizer(_authorizer(denials, _cte_names(executed_sql)))
        conn.set_progress_handler(check_deadline, 1_000)
        cursor = conn.execute(executed_sql)
        rows = cursor.fetchmany(max_rows)  # garantia extra: nunca mais que o teto
        columns = [d[0] for d in cursor.description or ()]
    except (sqlite3.Error, sqlite3.Warning) as exc:
        if timed_out:
            raise QueryTimeoutError(
                f"A consulta passou do tempo máximo de {timeout_seconds:g} s e foi interrompida."
            ) from None
        if denials:
            raise UnsafeQueryError(denials[0]) from None
        message = str(exc)
        if "one statement at a time" in message:
            raise UnsafeQueryError("Apenas um statement por consulta é permitido.") from None
        if "readonly" in message:
            raise UnsafeQueryError("O banco é somente leitura.") from None
        raise InvalidQueryError(f"Consulta inválida: {message}.") from None
    finally:
        conn.close()
    return QueryResult(columns=columns, rows=[tuple(r) for r in rows], sql=executed_sql)


def _format_value(value: Any) -> str:
    return "NULL" if value is None else str(value)


def format_result(result: QueryResult) -> str:
    """Tabela em texto simples, alinhada, para a CLI."""
    cells = [[_format_value(v) for v in row] for row in result.rows]
    widths = [len(c) for c in result.columns]
    for row in cells:
        widths = [max(w, len(v)) for w, v in zip(widths, row, strict=True)]
    header = " | ".join(c.ljust(w) for c, w in zip(result.columns, widths, strict=True))
    separator = "-+-".join("-" * w for w in widths)
    body = [" | ".join(v.ljust(w) for v, w in zip(row, widths, strict=True)) for row in cells]
    noun = "linha" if result.row_count == 1 else "linhas"
    lines = [f"SQL executado: {result.sql}", "", header, separator, *body]
    lines += ["", f"({result.row_count} {noun})"]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m sql_agent.query",
        description="Executa uma consulta SQL somente leitura no banco de vendas.",
    )
    parser.add_argument("sql", help="consulta SELECT (ou WITH ... SELECT)")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help="arquivo SQLite")
    parser.add_argument("--max-rows", type=int, default=DEFAULT_MAX_ROWS, help="teto de linhas")
    parser.add_argument(
        "--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS, help="tempo máximo em segundos"
    )
    args = parser.parse_args(argv)
    if args.max_rows < 1:
        parser.error("--max-rows precisa ser pelo menos 1")
    try:
        result = execute_query(
            args.sql, db_path=args.db, max_rows=args.max_rows, timeout_seconds=args.timeout
        )
    except QueryError as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 1
    print(format_result(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
