"""Parse Domusa graficoCons energy series into daily totals."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

from homeassistant.util import dt as dt_util


def resolve_energy_tz(config_caldera: dict[str, Any] | None = None) -> tzinfo:
    """Prefer boiler timeZone/offsetUTC; else HA local TZ."""
    cfg = config_caldera or {}
    name = cfg.get("timeZone") or cfg.get("timezone")
    if isinstance(name, str) and name.strip():
        try:
            return ZoneInfo(name.strip())
        except Exception:  # noqa: BLE001
            pass
    try:
        # App: minutes east of UTC (JS getTimezoneOffset * -1).
        return timezone(timedelta(minutes=int(cfg["offsetUTC"])))
    except (KeyError, TypeError, ValueError):
        return dt_util.DEFAULT_TIME_ZONE


def local_day_timestamps(day: date, tz: tzinfo | None = None) -> tuple[int, int]:
    """Return (tsDiaUTC, tsDiaLocal) like the iConnect app."""
    start = datetime.combine(day, time.min, tzinfo=tz or dt_util.DEFAULT_TIME_ZONE)
    ts_local = int(start.timestamp())
    # JS getTimezoneOffset = minutes to add to local to get UTC.
    js_off = -int((start.utcoffset() or timedelta(0)).total_seconds() / 60)
    return ts_local - js_off * 60, ts_local


def _num(val: Any) -> float | None:
    try:
        return None if val is None else float(val)
    except (TypeError, ValueError):
        return None


def _point(point: dict[str, Any]) -> tuple[float, float | None, float | None]:
    total = _num(point.get("energia")) or 0.0
    cacs = _num(point.get("cacs"))
    if cacs is None:
        return total, None, None
    acs = total * cacs
    return total, acs, total - acs


def _bucket(points: list[dict[str, Any]], day: date | None = None) -> dict[str, Any]:
    total = acs = heat = 0.0
    n = 0
    split = False
    for point in points:
        t, a, h = _point(point)
        total += t
        n += 1
        if a is not None and h is not None:
            split = True
            acs += a
            heat += h
    if n == 0:
        return {}
    out: dict[str, Any] = {"total_kwh": round(total, 3)}
    if split:
        out["acs_kwh"] = round(acs, 3)
        out["heating_kwh"] = round(heat, 3)
    if day is not None:
        out["date"] = day.isoformat()
    return out


def empty_day_totals(day: date) -> dict[str, Any]:
    """Empty / not-yet-reported day → sensors show 0, not unavailable."""
    return {
        "total_kwh": 0.0,
        "acs_kwh": 0.0,
        "heating_kwh": 0.0,
        "date": day.isoformat(),
    }


def sum_energy_points(points: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Sum energia points (hourly day series or multi-day)."""
    return _bucket([p for p in (points or []) if isinstance(p, dict)])


def _iter_ts(
    points: list[dict[str, Any]] | None,
) -> list[tuple[float, dict[str, Any]]]:
    out: list[tuple[float, dict[str, Any]]] = []
    for point in points or []:
        if not isinstance(point, dict):
            continue
        ts = _num(point.get("timestamp"))
        if ts is not None:
            out.append((ts, point))
    return out


def energy_for_day(
    points: list[dict[str, Any]] | None,
    day: date,
    tz: tzinfo | None = None,
) -> dict[str, Any] | None:
    """Daily point(s) for ``day`` — Domusa timestamps are local midnight unix."""
    zone = tz or dt_util.DEFAULT_TIME_ZONE
    start = local_day_timestamps(day, zone)[1]
    end = local_day_timestamps(day + timedelta(days=1), zone)[1]
    matches = [p for ts, p in _iter_ts(points) if start <= ts < end]
    return _bucket(matches, day) or None


def energy_latest_before(
    points: list[dict[str, Any]] | None,
    before_ts: int,
    day: date,
) -> dict[str, Any] | None:
    """Last daily point strictly before ``before_ts`` (TZ-mismatch fallback)."""
    prior = [(ts, p) for ts, p in _iter_ts(points) if ts < before_ts]
    if not prior:
        return None
    return _bucket([max(prior, key=lambda item: item[0])[1]], day)


def day_energy(
    hourly: list[dict[str, Any]] | None,
    series_7d: list[dict[str, Any]] | None,
    day: date,
    tz: tzinfo,
    *,
    before_ts: int | None = None,
) -> dict[str, Any] | None:
    """Hourly → 7d day match → optional latest-before. None if nothing matched."""
    totals = sum_energy_points(hourly)
    if totals:
        totals["date"] = day.isoformat()
        return totals
    return energy_for_day(series_7d, day, tz) or (
        energy_latest_before(series_7d, before_ts, day) if before_ts is not None else None
    )
