"""Server-side geometry for the net worth chart: turns check-in totals into
SVG coordinates, so the page needs no charting library."""

import math
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from .selectors import SnapshotTotals

RANGES = {"1y": ("1Y", 365), "3y": ("3Y", 3 * 365), "5y": ("5Y", 5 * 365), "all": ("All", None)}
DEFAULT_RANGE = "all"

WIDTH = 800
HEIGHT = 300
PAD_LEFT = 64
PAD_RIGHT = 16
PAD_TOP = 16
PAD_BOTTOM = 30


@dataclass(frozen=True)
class ChartPoint:
    x: float
    y: float
    assets_y: float
    date: date
    net_worth: Decimal
    assets: Decimal
    liabilities: Decimal


@dataclass(frozen=True)
class Tick:
    pos: float
    label: str


@dataclass(frozen=True)
class Chart:
    width: int
    height: int
    plot_left: int
    plot_right: int
    plot_bottom: int
    points: list[ChartPoint]
    net_worth_path: str
    area_path: str
    assets_path: str
    zero_y: float | None
    y_ticks: list[Tick]
    x_ticks: list[Tick]


def _nice_step(span: float, target_ticks: int = 4) -> float:
    raw = span / target_ticks
    magnitude = 10 ** math.floor(math.log10(raw))
    for multiplier in (1, 2, 2.5, 5, 10):
        if raw <= multiplier * magnitude:
            return multiplier * magnitude
    return 10 * magnitude


def compact_money(value: float) -> str:
    sign = "-" if value < 0 else ""
    value = abs(value)
    if value >= 1_000_000:
        text = f"{value / 1_000_000:.2f}".rstrip("0").rstrip(".") + "M"
    elif value >= 1_000:
        text = f"{value / 1_000:.1f}".rstrip("0").rstrip(".") + "k"
    else:
        text = f"{value:.0f}"
    return f"{sign}${text}"


def _x_ticks(start: date, end: date, x_of) -> list[Tick]:
    span_days = (end - start).days
    ticks = []
    if span_days > 2 * 365:
        for year in range(start.year + 1, end.year + 1):
            ticks.append(Tick(pos=x_of(date(year, 1, 1)), label=str(year)))
    else:
        months = 1 if span_days <= 180 else 3 if span_days <= 400 else 6
        cursor = date(start.year, start.month, 1)
        while cursor <= end:
            if cursor > start and (cursor.month - 1) % months == 0:
                label = cursor.strftime("%b") if cursor.month != 1 else str(cursor.year)
                ticks.append(Tick(pos=x_of(cursor), label=label))
            cursor = (cursor + timedelta(days=32)).replace(day=1)
    return ticks


def build_chart(totals: list[SnapshotTotals], range_key: str = DEFAULT_RANGE) -> Chart | None:
    if range_key not in RANGES:
        range_key = DEFAULT_RANGE
    days = RANGES[range_key][1]
    if days is not None and totals:
        cutoff = totals[-1].date - timedelta(days=days)
        totals = [t for t in totals if t.date >= cutoff]
    if len(totals) < 2:
        return None

    plot_left, plot_right = PAD_LEFT, WIDTH - PAD_RIGHT
    plot_top, plot_bottom = PAD_TOP, HEIGHT - PAD_BOTTOM

    start, end = totals[0].date, totals[-1].date
    span_days = max((end - start).days, 1)

    def x_of(day: date) -> float:
        return round(plot_left + (day - start).days / span_days * (plot_right - plot_left), 1)

    values = [float(t.net_worth) for t in totals] + [float(t.assets) for t in totals]
    low, high = min(values + [0.0]), max(values)
    step = _nice_step(high - low or 1.0)
    low = math.floor(low / step) * step
    high = math.ceil(high / step) * step
    if high == low:
        high = low + step

    def y_of(value: float) -> float:
        return round(plot_bottom - (value - low) / (high - low) * (plot_bottom - plot_top), 1)

    points = [
        ChartPoint(
            x=x_of(t.date),
            y=y_of(float(t.net_worth)),
            assets_y=y_of(float(t.assets)),
            date=t.date,
            net_worth=t.net_worth,
            assets=t.assets,
            liabilities=t.liabilities,
        )
        for t in totals
    ]

    line = " ".join(f"{'M' if i == 0 else 'L'}{p.x},{p.y}" for i, p in enumerate(points))
    assets_line = " ".join(
        f"{'M' if i == 0 else 'L'}{p.x},{p.assets_y}" for i, p in enumerate(points)
    )
    baseline = y_of(max(low, 0.0))
    area = f"{line} L{points[-1].x},{baseline} L{points[0].x},{baseline} Z"

    tick_count = round((high - low) / step)
    y_ticks = [
        Tick(pos=y_of(low + i * step), label=compact_money(low + i * step))
        for i in range(tick_count + 1)
    ]

    return Chart(
        width=WIDTH,
        height=HEIGHT,
        plot_left=plot_left,
        plot_right=plot_right,
        plot_bottom=plot_bottom,
        points=points,
        net_worth_path=line,
        area_path=area,
        assets_path=assets_line,
        zero_y=y_of(0.0) if low < 0 < high else None,
        y_ticks=y_ticks,
        x_ticks=_x_ticks(start, end, x_of),
    )
