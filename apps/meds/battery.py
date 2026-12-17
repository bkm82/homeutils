"""Battery status and history chart for a medication's bottle sensor: turns
DeviceReports into what the card and the device page show, and the voltage
history into SVG coordinates (like networth/chart.py, no chart library)."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from django.utils import timezone

from .models import DeviceReport, Medication

# A single-cell LiPo: about 4.2 V full, and the XIAO's regulator gives out
# a little under 3.4 V. Linear in between is rough (the real curve is flat
# in the middle) but good enough to see the trend and when to charge.
FULL_V = 4.2
EMPTY_V = 3.4
LOW_V = 3.5
# The sensor checks in at least daily; longer than this without hearing
# from it means a flat battery, lost Wi-Fi or broken firmware.
STALE_AFTER = timedelta(hours=36)

HISTORY_DAYS = 90
HISTORY_ROWS = 50


def battery_percent(volts: float) -> int:
    fraction = (volts - EMPTY_V) / (FULL_V - EMPTY_V)
    return round(100 * min(1.0, max(0.0, fraction)))


@dataclass(frozen=True)
class DeviceStatus:
    last_seen: datetime
    stale: bool
    battery_v: float | None
    battery_percent: int | None
    low: bool


def device_status(medication: Medication, now: datetime | None = None) -> DeviceStatus | None:
    """The bottle sensor's latest state, or None if no device ever reported."""
    now = now or timezone.now()
    last = medication.device_reports.first()
    if last is None:
        return None
    reading = medication.device_reports.filter(battery_v__isnull=False).first()
    volts = reading.battery_v if reading else None
    return DeviceStatus(
        last_seen=last.received_at,
        stale=now - last.received_at > STALE_AFTER,
        battery_v=volts,
        battery_percent=battery_percent(volts) if volts is not None else None,
        low=volts is not None and volts < LOW_V,
    )


WIDTH = 800
HEIGHT = 240
PAD_LEFT = 48
PAD_RIGHT = 16
PAD_TOP = 12
PAD_BOTTOM = 28
Y_MIN = 3.3
Y_MAX = 4.3
Y_TICKS = [3.4, 3.6, 3.8, 4.0, 4.2]


@dataclass(frozen=True)
class Tick:
    pos: float
    label: str


@dataclass(frozen=True)
class BatteryChart:
    width: int
    height: int
    plot_left: int
    plot_right: int
    plot_top: int
    plot_bottom: int
    path: str
    low_y: float
    points: list[tuple[float, float]]
    y_ticks: list[Tick]
    x_ticks: list[Tick]


def battery_chart(reports: list[DeviceReport]) -> BatteryChart | None:
    """Voltage over time, oldest first; None without at least one reading."""
    readings = sorted((r.received_at, r.battery_v) for r in reports if r.battery_v is not None)
    if not readings:
        return None

    left, right = PAD_LEFT, WIDTH - PAD_RIGHT
    top, bottom = PAD_TOP, HEIGHT - PAD_BOTTOM
    start, end = readings[0][0], readings[-1][0]
    span = (end - start).total_seconds()

    def x_of(when: datetime) -> float:
        if span == 0:
            return (left + right) / 2
        return left + (right - left) * (when - start).total_seconds() / span

    def y_of(volts: float) -> float:
        clamped = min(Y_MAX, max(Y_MIN, volts))
        return bottom - (bottom - top) * (clamped - Y_MIN) / (Y_MAX - Y_MIN)

    points = [(round(x_of(when), 1), round(y_of(volts), 1)) for when, volts in readings]
    path = "M" + " L".join(f"{x},{y}" for x, y in points)

    local_start, local_end = timezone.localtime(start), timezone.localtime(end)
    x_ticks = [Tick(left, f"{local_start:%b} {local_start.day}")]
    if span > 0:
        x_ticks.append(Tick(right, f"{local_end:%b} {local_end.day}"))

    return BatteryChart(
        width=WIDTH,
        height=HEIGHT,
        plot_left=left,
        plot_right=right,
        plot_top=top,
        plot_bottom=bottom,
        path=path,
        low_y=round(y_of(LOW_V), 1),
        points=points,
        y_ticks=[Tick(round(y_of(v), 1), f"{v:.1f} V") for v in Y_TICKS],
        x_ticks=x_ticks,
    )


def history(medication: Medication, now: datetime | None = None) -> dict:
    """Everything the device page shows: status, the chart over the last
    HISTORY_DAYS, and the most recent reports."""
    now = now or timezone.now()
    recent = list(
        medication.device_reports.filter(received_at__gte=now - timedelta(days=HISTORY_DAYS))
    )
    return {
        "status": device_status(medication, now),
        "chart": battery_chart(recent),
        "reports": recent[:HISTORY_ROWS],
    }
