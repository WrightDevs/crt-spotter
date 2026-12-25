"""CRT chart renderer — matplotlib Agg, dark theme, returns PNG bytes.

Draws daily/weekly candlesticks for a CRT setup or heads-up signal.
Identifies C1/C2 by their open times (not position) so chained CRTs
draw correctly. Never fabricates prices — only draws candles from the
provider.
"""
from __future__ import annotations

import io
from datetime import datetime

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle

from .config import Config
from .models import Candle, HeadsUp, Setup

BG = "#0b1026"          # deep navy background
BULLISH = "#2ee6c8"     # teal for up / bullish
BEARISH = "#ff6b6b"     # coral for down / bearish
EQ_COLOR = "#f1c40f"    # yellow for EQ
TEXT_COLOR = "#e8e8e8"
GRID_COLOR = "#2a2a4a"


def _fmt_price(symbol: str, value: float) -> str:
    """Per-symbol price formatting, same as text alerts."""
    if symbol == "XAUUSD":
        return f"{value:.2f}"
    if symbol.endswith("JPY") or symbol == "XAGUSD":
        return f"{value:.3f}"
    return f"{value:.5f}"


def _find_index(candles: list[Candle], open_time: datetime) -> int | None:
    """Return index of candle matching open_time, or None."""
    for i, c in enumerate(candles):
        if c.open_time == open_time:
            return i
    return None


def _candle_color(c: Candle) -> str:
    return BULLISH if c.close >= c.open else BEARISH


def render_chart(
    candles: list[Candle],
    signal,
    cfg: Config,
    forming: Candle | None = None,
) -> bytes:
    """Render a PNG chart of a CRT setup or heads-up.

    Parameters
    ----------
    candles : list[Candle]
        Aggregated candles for the symbol/timeframe (closed + forming,
        chronological). C1/C2 are located by open_time match.
    signal : Setup | HeadsUp
        The alert record. Identifies C1 by c1_open; C2 by c2_open
        (Setup only). Provides CRH/CRL/EQ/sweep_extreme.
    cfg : Config
        Configuration (unused directly here, kept for symmetry).
    forming : Candle | None
        The currently-forming candle (C3 for a setup, C2 for a heads-up).

    Returns
    -------
    bytes
        PNG image bytes.
    """
    symbol = signal.symbol

    # Locate C1 and C2 by open time, not by position.
    c1_idx = _find_index(candles, signal.c1_open)
    c2_idx = None
    if isinstance(signal, Setup):
        c2_idx = _find_index(candles, signal.c2_open)

    # Build the draw list: up to 3 context candles before C1, then C1,
    # then C2, then the forming candle if present.
    draw: list[Candle] = []
    labels: list[str] = []
    roles: list[str | None] = []  # "c1", "c2", "forming", or None

    start = 0
    if c1_idx is not None:
        start = max(0, c1_idx - 3)
        for i in range(start, c1_idx):
            c = candles[i]
            draw.append(c)
            labels.append(c.open_time.strftime("%b %d"))
            roles.append(None)
        draw.append(candles[c1_idx])
        labels.append("C1\n" + candles[c1_idx].open_time.strftime("%b %d"))
        roles.append("c1")

    if c2_idx is not None:
        draw.append(candles[c2_idx])
        labels.append("C2\n" + candles[c2_idx].open_time.strftime("%b %d"))
        roles.append("c2")

    if forming is not None:
        draw.append(forming)
        kind = "C3" if isinstance(signal, Setup) else "C2"
        labels.append(f"{kind}\n(forming)")
        roles.append("forming")

    if not draw:
        # Fallback: draw last few candles if we can't locate C1/C2.
        draw = candles[-5:] if candles else []
        labels = [c.open_time.strftime("%b %d") for c in draw]
        roles = [None] * len(draw)

    # ---- Plot ----
    fig, ax = plt.subplots(figsize=(16, 10), dpi=100)
    fig.patch.set_facecolor(BG)
    ax.set_facecolor(BG)

    n = len(draw)
    x = list(range(n))

    # Draw wicks and bodies.
    for i, c in enumerate(draw):
        color = _candle_color(c)
        # Wick: thin line from low to high.
        ax.plot([x[i], x[i]], [c.low, c.high],
                color=color, linewidth=1, zorder=1, solid_capstyle="round")
        # Body: rectangle from open to close.
        body_bottom = min(c.open, c.close)
        body_top = max(c.open, c.close)
        body_height = max(body_top - body_bottom, 0.00001)
        rect = Rectangle(
            (x[i] - 0.28, body_bottom), 0.56, body_height,
            facecolor=color, edgecolor=color, alpha=0.9, zorder=2,
        )
        ax.add_patch(rect)

    # Horizontal dashed lines for CRH, EQ, CRL with labels.
    if hasattr(signal, "crh"):
        # Stagger label x-positions so they don't overlap.
        ax.axhline(signal.crh, color=BULLISH, linestyle="--",
                   linewidth=1.5, alpha=0.9, zorder=3)
        ax.text(n - 0.45, signal.crh,
                f"CRH {_fmt_price(symbol, signal.crh)}",
                color=BULLISH, fontsize=12, fontweight="bold",
                va="center", ha="right", backgroundcolor=BG, zorder=4)
        ax.axhline(signal.crl, color=BEARISH, linestyle="--",
                   linewidth=1.5, alpha=0.9, zorder=3)
        ax.text(n - 0.45, signal.crl,
                f"CRL {_fmt_price(symbol, signal.crl)}",
                color=BEARISH, fontsize=12, fontweight="bold",
                va="center", ha="right", backgroundcolor=BG, zorder=4)
        ax.axhline(signal.eq, color=EQ_COLOR, linestyle="--",
                   linewidth=1.5, alpha=0.9, zorder=3)
        ax.text(n - 0.45, signal.eq,
                f"EQ {_fmt_price(symbol, signal.eq)}",
                color=EQ_COLOR, fontsize=12, fontweight="bold",
                va="center", ha="right", backgroundcolor=BG, zorder=4)

    # Annotate sweep extreme with arrow and price.
    if hasattr(signal, "sweep_extreme"):
        sweep_x = len(draw) - 1  # right-most drawn candle
        y_range = max(c.high for c in draw) - min(c.low for c in draw)
        # Label inside the axes, offset from the sweep tip so it
        # never collides with the title.
        bearish = signal.direction == "bearish"
        ax.annotate(
            f"sweep {_fmt_price(symbol, signal.sweep_extreme)}",
            xy=(sweep_x, signal.sweep_extreme),
            xytext=(-110, -42 if bearish else 30),
            textcoords="offset points",
            arrowprops=dict(arrowstyle="->", color="white", lw=1.6),
            color="white", fontsize=12, fontweight="bold",
            ha="right",
            bbox=dict(boxstyle="round,pad=0.35",
                      facecolor="#1a1a2e", alpha=0.95, zorder=5),
            zorder=6,
        )

    # X axis: candle dates.
    ax.set_xticks(x)
    tick_labels = []
    for i, (lbl, role) in enumerate(zip(labels, roles)):
        if role == "c1":
            tick_labels.append(f"* {lbl}")
        elif role == "c2":
            tick_labels.append(f"> {lbl}")
        elif role == "forming":
            tick_labels.append(f"~ {lbl}")
        else:
            tick_labels.append(lbl)
    ax.set_xticklabels(tick_labels, color=TEXT_COLOR, fontsize=9)
    for i, role in enumerate(roles):
        if role:
            ax.get_xticklabels()[i].set_color("white")
            ax.get_xticklabels()[i].set_fontweight("bold")

    # Y axis and spines.
    ax.tick_params(axis="y", colors=TEXT_COLOR, labelsize=9)
    for spine in ("bottom", "top", "left", "right"):
        ax.spines[spine].set_color(GRID_COLOR)
    ax.grid(True, color=GRID_COLOR, linestyle=":", alpha=0.5, zorder=0)

    # Title.
    arrow = "^" if signal.direction == "bullish" else "v"
    title = f"{arrow} {signal.symbol} {signal.timeframe.capitalize()} CRT — {signal.direction}"
    if isinstance(signal, HeadsUp):
        title += " (developing)"
    ax.set_title(title, color="white", fontsize=15, fontweight="bold", pad=18)

    # Axis limits with padding.
    ax.set_xlim(-0.5, n - 0.05)  # small right padding for labels
    all_lows = [c.low for c in draw]
    all_highs = [c.high for c in draw]
    y_min = min(all_lows)
    y_max = max(all_highs)
    y_range = y_max - y_min
    pad = y_range * 0.18 if y_range else 0.01
    ax.set_ylim(y_min - pad, y_max + pad + (y_range * 0.1))

    plt.tight_layout()

    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=BG, dpi=100)
    plt.close(fig)
    buf.seek(0)
    return buf.read()
