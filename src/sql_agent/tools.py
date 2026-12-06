"""Tools do agente: ``run_sql`` e ``plot_chart``.

- ``run_sql`` passa **obrigatoriamente** pelo ``execute_query`` do executor (mesmo teto de
  ``LIMIT``, timeout, allowlist e modo somente leitura). Não há caminho paralelo ao banco e
  nenhum guardrail é reimplementado aqui: se o executor recusa, a tool devolve a recusa,
  com a mensagem em português do próprio executor. A tool também não tenta "consertar" SQL.
- ``plot_chart`` desenha um SVG a partir de séries **já calculadas** (rótulos e valores
  passados como argumento). Não consulta o banco.

As duas devolvem um ``ToolResult`` (ok ou erro), e ``Toolbox.call`` despacha uma
``ToolCall`` do LLM para a tool certa, validando os argumentos com o mesmo schema que é
mostrado ao modelo (``Toolbox.specs``). Assim o dublê dos testes e, no PR 4, o loop do
agente chamam as tools do mesmo jeito.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from sql_agent.chart import ChartKind, render_svg
from sql_agent.llm import ToolCall, ToolSpec
from sql_agent.query import (
    DEFAULT_DB_PATH,
    DEFAULT_MAX_ROWS,
    DEFAULT_TIMEOUT_SECONDS,
    QueryError,
    QueryTimeoutError,
    UnsafeQueryError,
    execute_query,
)

MAX_CHART_POINTS = 50

ErrorKind = Literal["unsafe", "invalid", "timeout", "invalid_arguments", "unknown_tool"]


# --- argumentos (o JSON Schema destes modelos é o que o LLM vê) ------------------------


class RunSqlArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sql: str = Field(
        description=(
            "Uma única consulta SQLite de leitura (SELECT ou WITH ... SELECT) sobre as "
            "tabelas customers, products, orders e order_items."
        )
    )


class PlotChartArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=120, description="Título do gráfico.")
    kind: ChartKind = Field(description="Tipo do gráfico: 'bar' (barras) ou 'line' (linha).")
    labels: list[str] = Field(
        min_length=1, max_length=MAX_CHART_POINTS, description="Rótulos do eixo X, em ordem."
    )
    values: list[float] = Field(
        min_length=1,
        max_length=MAX_CHART_POINTS,
        description="Valores numéricos já calculados, um por rótulo, na mesma ordem.",
    )

    @field_validator("values")
    @classmethod
    def _finite(cls, values: list[float]) -> list[float]:
        if not all(math.isfinite(v) for v in values):
            raise ValueError("os valores precisam ser números finitos")
        return values

    @model_validator(mode="after")
    def _same_length(self) -> PlotChartArgs:
        if len(self.labels) != len(self.values):
            raise ValueError(
                f"labels ({len(self.labels)}) e values ({len(self.values)}) precisam ter o "
                "mesmo tamanho"
            )
        return self


# --- saídas ----------------------------------------------------------------------------


class SqlRows(BaseModel):
    """Saída compacta de ``run_sql``: o SQL de fato executado, colunas e linhas."""

    model_config = ConfigDict(frozen=True)

    sql: str
    columns: list[str]
    rows: list[list[Any]]
    row_count: int
    truncated: bool = Field(description="True se o teto de linhas foi atingido.")


class ChartArtifact(BaseModel):
    """Saída de ``plot_chart``: o SVG, um id estável (hash do conteúdo) e, se gravado, o
    caminho do arquivo."""

    model_config = ConfigDict(frozen=True)

    chart_id: str
    title: str
    kind: ChartKind
    labels: list[str]
    values: list[float]
    svg: str
    path: str | None = None


class ToolResult(BaseModel):
    """Retorno de qualquer tool: ``ok`` com ``data``, ou erro com mensagem em português."""

    model_config = ConfigDict(frozen=True)

    tool: str
    ok: bool
    data: SqlRows | ChartArtifact | None = None
    error: str | None = None
    error_kind: ErrorKind | None = None

    @classmethod
    def failure(cls, tool: str, kind: ErrorKind, message: str) -> ToolResult:
        return cls(tool=tool, ok=False, error=message, error_kind=kind)

    def to_llm_content(self) -> str:
        """Texto (JSON) que volta para o modelo na próxima rodada.

        Para gráficos, o SVG não é reenviado ao modelo (só id, título e caminho).
        """
        if not self.ok:
            payload: dict[str, Any] = {"ok": False, "error": self.error, "kind": self.error_kind}
        elif isinstance(self.data, ChartArtifact):
            payload = {"ok": True, **self.data.model_dump(exclude={"svg"})}
        else:
            payload = {"ok": True, **(self.data.model_dump() if self.data else {})}
        return json.dumps(payload, ensure_ascii=False, default=str)


# --- tools -----------------------------------------------------------------------------


def _error_kind(exc: QueryError) -> ErrorKind:
    if isinstance(exc, UnsafeQueryError):
        return "unsafe"
    if isinstance(exc, QueryTimeoutError):
        return "timeout"
    return "invalid"


def run_sql(
    sql: str,
    *,
    db_path: Path | str = DEFAULT_DB_PATH,
    max_rows: int = DEFAULT_MAX_ROWS,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> ToolResult:
    """Roda uma consulta pelo executor com guardrails. Recusa do executor vira erro da tool."""
    try:
        result = execute_query(
            sql, db_path=db_path, max_rows=max_rows, timeout_seconds=timeout_seconds
        )
    except QueryError as exc:
        return ToolResult.failure("run_sql", _error_kind(exc), str(exc))
    rows = SqlRows(
        sql=result.sql,
        columns=result.columns,
        rows=[list(r) for r in result.rows],
        row_count=result.row_count,
        truncated=result.row_count >= max_rows,
    )
    return ToolResult(tool="run_sql", ok=True, data=rows)


def plot_chart(
    title: str,
    kind: ChartKind,
    labels: list[str],
    values: list[float],
    *,
    output_dir: Path | str | None = None,
) -> ToolResult:
    """Desenha um gráfico SVG a partir de uma série já calculada. Não consulta o banco.

    Com ``output_dir``, grava ``<chart_id>.svg`` nesse diretório e devolve o caminho.
    """
    try:
        args = PlotChartArgs(title=title, kind=kind, labels=labels, values=values)
    except ValidationError as exc:
        return ToolResult.failure("plot_chart", "invalid_arguments", _describe(exc))
    svg = render_svg(args.title, args.kind, args.labels, args.values)
    chart_id = "chart_" + hashlib.sha256(svg.encode("utf-8")).hexdigest()[:12]
    path = None
    if output_dir is not None:
        directory = Path(output_dir)
        directory.mkdir(parents=True, exist_ok=True)
        file = directory / f"{chart_id}.svg"
        file.write_text(svg, encoding="utf-8")
        path = str(file)
    artifact = ChartArtifact(
        chart_id=chart_id,
        title=args.title,
        kind=args.kind,
        labels=args.labels,
        values=args.values,
        svg=svg,
        path=path,
    )
    return ToolResult(tool="plot_chart", ok=True, data=artifact)


def _describe(exc: ValidationError) -> str:
    problems = []
    for error in exc.errors():
        where = ".".join(str(p) for p in error["loc"]) or "argumentos"
        problems.append(f"{where}: {error['msg'].removeprefix('Value error, ')}")
    return "Argumentos inválidos: " + "; ".join(problems) + "."


# --- catálogo e despacho ---------------------------------------------------------------

RUN_SQL_SPEC = ToolSpec(
    name="run_sql",
    description=(
        "Executa uma consulta SQL somente leitura no banco de vendas da Aurora Papelaria e "
        "devolve colunas e linhas. Valores em dinheiro estão em centavos inteiros. "
        "Consultas que não sejam leitura são recusadas."
    ),
    parameters=RunSqlArgs.model_json_schema(),
)

PLOT_CHART_SPEC = ToolSpec(
    name="plot_chart",
    description=(
        "Desenha um gráfico simples (barras ou linha) a partir de rótulos e valores já "
        "calculados, por exemplo os devolvidos por run_sql. Não consulta o banco."
    ),
    parameters=PlotChartArgs.model_json_schema(),
)


class Toolbox:
    """As tools disponíveis para o LLM, já configuradas (banco, teto, timeout, pasta)."""

    def __init__(
        self,
        *,
        db_path: Path | str = DEFAULT_DB_PATH,
        max_rows: int = DEFAULT_MAX_ROWS,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        chart_dir: Path | str | None = None,
    ) -> None:
        self.db_path = db_path
        self.max_rows = max_rows
        self.timeout_seconds = timeout_seconds
        self.chart_dir = chart_dir

    @property
    def specs(self) -> list[ToolSpec]:
        return [RUN_SQL_SPEC, PLOT_CHART_SPEC]

    def call(self, call: ToolCall) -> ToolResult:
        """Valida os argumentos da chamada e roda a tool. Nunca levanta exceção de domínio."""
        if call.name == "run_sql":
            try:
                sql_args = RunSqlArgs.model_validate(call.arguments)
            except ValidationError as exc:
                return ToolResult.failure("run_sql", "invalid_arguments", _describe(exc))
            return run_sql(
                sql_args.sql,
                db_path=self.db_path,
                max_rows=self.max_rows,
                timeout_seconds=self.timeout_seconds,
            )
        if call.name == "plot_chart":
            try:
                chart_args = PlotChartArgs.model_validate(call.arguments)
            except ValidationError as exc:
                return ToolResult.failure("plot_chart", "invalid_arguments", _describe(exc))
            return plot_chart(
                chart_args.title,
                chart_args.kind,
                chart_args.labels,
                chart_args.values,
                output_dir=self.chart_dir,
            )
        available = ", ".join(s.name for s in self.specs)
        return ToolResult.failure(
            call.name, "unknown_tool", f"Tool desconhecida: {call.name}. Disponíveis: {available}."
        )
