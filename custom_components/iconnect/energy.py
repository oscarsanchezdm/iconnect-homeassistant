"""Parse Domusa graficoCons energy series into daily totals."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any

from homeassistant.util import dt as dt_util


def local_day_timestamps(day: date) -> tuple[int, int]:
    """Return (tsDiaUTC, tsDiaLocal) the same way the iConnect app does."""
    start = dt_util.as_local(datetime.combine(day, time.min))
    ts_local = int(start.timestamp())
    offset = start.utcoffset() or timedelta(0)
    # JS Date#getTimezoneOffset = minutes to add to local to get UTC.
    js_timezone_offset_min = -int(offset.total_seconds() / 60)
    ts_utc = ts_local - js_timezone_offset_min * 60
    return ts_utc, ts_local


def _point_energy(point: dict[str, Any]) -> tuple[float, float | None, float | None]:
    """Return (total_kwh, acs_kwh|None, heating_kwh|None)."""
    try:
        total = float(point.get("energia") or 0)
    except (TypeError, ValueError):
        return 0.0, None, None
    cacs = point.get("cacs")
    if cacs is None:
        return total, None, None
    try:
        fraction = float(cacs)
    except (TypeError, ValueError):
        return total, None, None
    acs = total * fraction
    return total, acs, total - acs


def sum_energy_points(points: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Sum energia points (hourly day series or multi-day)."""
    if not points:
        return {}
    total = 0.0
    acs_sum = 0.0
    heat_sum = 0.0
    has_split = False
    count = 0
    for point in points:
        if not isinstance(point, dict):
            continue
        t, acs, heat = _point_energy(point)
        total += t
        count += 1
        if acs is not None and heat is not None:
            has_split = True
            acs_sum += acs
            heat_sum += heat
    if count == 0:
        return {}
    result: dict[str, Any] = {
        "total_kwh": round(total, 3),
    }
    if has_split:
        result["acs_kwh"] = round(acs_sum, 3)
        result["heating_kwh"] = round(heat_sum, 3)
    return result


def energy_for_day(
    points: list[dict[str, Any]] | None, day: date
) -> dict[str, Any] | None:
    """Pick the daily point whose local date matches ``day`` (7d/30d series)."""
    if not points:
        return None
    day_start = dt_util.as_local(datetime.combine(day, time.min))
    day_end = day_start + timedelta(days=1)
    start_ts = day_start.timestamp()
    end_ts = day_end.timestamp()
    matches: list[dict[str, Any]] = []
    for point in points:
        if not isinstance(point, dict):
            continue
        try:
            ts = float(point.get("timestamp"))
        except (TypeError, ValueError):
            continue
        if start_ts <= ts < end_ts:
            matches.append(point)
    if not matches:
        return None
    if len(matches) == 1:
        total, acs, heat = _point_energy(matches[0])
        result: dict[str, Any] = {"total_kwh": round(total, 3), "date": day.isoformat()}
        if acs is not None and heat is not None:
            result["acs_kwh"] = round(acs, 3)
            result["heating_kwh"] = round(heat, 3)
        return result
    summed = sum_energy_points(matches)
    summed["date"] = day.isoformat()
    return summed
