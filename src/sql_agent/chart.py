"""Gerador mínimo de gráficos SVG (barras e linha), só com a biblioteca padrão.

Determinístico: a mesma série gera sempre o mesmo texto SVG, byte a byte (coordenadas com
duas casas decimais fixas, sem data, sem id aleatório). Todo texto vindo de fora (título,
rótulos) é escapado para XML.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal
from xml.sax.saxutils import escape

ChartKind = Literal["bar", "line"]

WIDTH = 640
HEIGHT = 400
MARGIN_LEFT = 70
MARGIN_RIGHT = 20
MARGIN_TOP = 50
MARGIN_BOTTOM = 70
COLOR = "#2a6f97"


def _n(value: float) -> str:
    """Coordenada com formato fixo (determinismo)."""
    return f"{value:.2f}"


def _attr(text: str) -> str:
    """Texto escapado para valor de atributo XML entre aspas duplas."""
    return escape(text, {'"': "&quot;"})


def format_value(value: float) -> str:
    """Valor para exibir, no formato brasileiro: inteiro sem casas, senão até duas casas
    com vírgula decimal (ex.: ``1234``, ``2,5``)."""
    if float(value).is_integer():
        return str(int(value))
    return f"{value:.2f}".rstrip("0").rstrip(".").replace(".", ",")


def render_svg(title: str, kind: ChartKind, labels: Sequence[str], values: Sequence[float]) -> str:
    """Desenha a série como SVG. ``labels`` e ``values`` têm o mesmo tamanho (>= 1)."""
    if len(labels) != len(values) or not labels:
        raise ValueError("labels e values precisam ter o mesmo tamanho (pelo menos 1)")

    plot_w = WIDTH - MARGIN_LEFT - MARGIN_RIGHT
    plot_h = HEIGHT - MARGIN_TOP - MARGIN_BOTTOM
    low = min(0.0, *values)
    high = max(0.0, *values)
    span = (high - low) or 1.0

    def y(value: float) -> float:
        return MARGIN_TOP + plot_h * (high - value) / span

    step = plot_w / len(values)
    centers = [MARGIN_LEFT + step * (i + 0.5) for i in range(len(values))]
    baseline = y(0.0)

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" '
        f'viewBox="0 0 {WIDTH} {HEIGHT}" role="img" aria-label="{_attr(title)}">',
        f"<title>{escape(title)}</title>",
        f'<rect width="{WIDTH}" height="{HEIGHT}" fill="#ffffff"/>',
        f'<text x="{WIDTH / 2:.2f}" y="28.00" text-anchor="middle" font-family="sans-serif" '
        f'font-size="18" font-weight="bold">{escape(title)}</text>',
        f'<line x1="{MARGIN_LEFT}" y1="{_n(baseline)}" x2="{WIDTH - MARGIN_RIGHT}" '
        f'y2="{_n(baseline)}" stroke="#333333" stroke-width="1"/>',
    ]

    if kind == "bar":
        bar_w = step * 0.6
        for cx, value in zip(centers, values, strict=True):
            top = min(y(value), baseline)
            height = abs(baseline - y(value))
            parts.append(
                f'<rect class="bar" x="{_n(cx - bar_w / 2)}" y="{_n(top)}" '
                f'width="{_n(bar_w)}" height="{_n(height)}" fill="{COLOR}"/>'
            )
    else:
        points = " ".join(f"{_n(cx)},{_n(y(v))}" for cx, v in zip(centers, values, strict=True))
        parts.append(
            f'<polyline class="line" points="{points}" fill="none" stroke="{COLOR}" '
            f'stroke-width="2"/>'
        )
        for cx, value in zip(centers, values, strict=True):
            parts.append(f'<circle cx="{_n(cx)}" cy="{_n(y(value))}" r="3" fill="{COLOR}"/>')

    for cx, label, value in zip(centers, labels, values, strict=True):
        value_y = y(value) - 6 if value >= 0 else y(value) + 16
        parts.append(
            f'<text class="value" x="{_n(cx)}" y="{_n(value_y)}" text-anchor="middle" '
            f'font-family="sans-serif" font-size="12">{escape(format_value(value))}</text>'
        )
        parts.append(
            f'<text class="label" x="{_n(cx)}" y="{_n(HEIGHT - MARGIN_BOTTOM + 20)}" '
            f'text-anchor="middle" font-family="sans-serif" font-size="12">'
            f"{escape(label)}</text>"
        )

    parts.append("</svg>")
    return "\n".join(parts) + "\n"
