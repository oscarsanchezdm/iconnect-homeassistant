"""Convert between Domusa programaciones and HA Schedule helper format."""

from __future__ import annotations

from datetime import time
from typing import Any

# Domusa: "1"=Monday .. "7"=Sunday
# HA Schedule: monday .. sunday (Python weekday 0=Monday)
DOMUSA_DAY_TO_HA = {
    "1": "monday",
    "2": "tuesday",
    "3": "wednesday",
    "4": "thursday",
    "5": "friday",
    "6": "saturday",
    "7": "sunday",
}
HA_DAY_TO_DOMUSA = {v: k for k, v in DOMUSA_DAY_TO_HA.items()}

HA_WEEKDAYS = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)

# configCaldera.programacd values → programaciones key
PROG_CD_TO_TYPE = {
    "prog1": "calefaccion1",
    "prog2": "calefaccion2",
    "prog3": "calefaccion3",
    "prog4": "calefaccion4",
    "prog5": "calefaccion5",
}


def normalize_ha_time_str(value: Any) -> str:
    """Normalize HA Schedule period times to HH:MM:SS (24:00:00 = end of day)."""
    if isinstance(value, time):
        if value == time.max or (
            value.hour == 23 and value.minute == 59 and value.second == 59
        ):
            return "24:00:00"
        return f"{value.hour:02d}:{value.minute:02d}:00"
    text = str(value)
    if text.startswith("24:") or text.startswith("23:59:59"):
        return "24:00:00"
    parts = text.split(":")
    if len(parts) >= 2:
        return f"{int(parts[0]):02d}:{int(parts[1]):02d}:00"
    return text


def minutes_to_ha_time(mins: int | float) -> str:
    """Domusa minutes-from-midnight → HA 'HH:MM:SS' (24:00:00 for end of day)."""
    total = int(mins)
    if total >= 1440:
        return "24:00:00"
    if total < 0:
        total = 0
    hours, minutes = divmod(total, 60)
    return f"{hours:02d}:{minutes:02d}:00"


def ha_time_to_minutes(value: str | time) -> int:
    """HA time → Domusa minutes (24:00:00 → 1440)."""
    if isinstance(value, time):
        if value.hour == 23 and value.minute == 59 and value.second >= 59:
            return 1440
        # time.max used by HA for end-of-day
        if value == time.max:
            return 1440
        return value.hour * 60 + value.minute

    text = str(value)
    if text.startswith("24:"):
        return 1440
    parts = text.split(":")
    hours = int(parts[0])
    minutes = int(parts[1]) if len(parts) > 1 else 0
    if hours == 24:
        return 1440
    return hours * 60 + minutes


def empty_ha_week() -> dict[str, list[dict[str, str]]]:
    return {day: [] for day in HA_WEEKDAYS}


def domusa_to_ha(domusa_week: dict[str, Any] | None) -> dict[str, list[dict[str, str]]]:
    """Convert Domusa week {\"1\":[{timeStart,timeEnd},...],...} → HA schedule days."""
    result = empty_ha_week()
    if not isinstance(domusa_week, dict):
        return result

    for domusa_day, ha_day in DOMUSA_DAY_TO_HA.items():
        periods = domusa_week.get(domusa_day) or []
        converted: list[dict[str, str]] = []
        for period in periods:
            if not isinstance(period, dict):
                continue
            try:
                start = int(period.get("timeStart", 0))
                end = int(period.get("timeEnd", 0))
            except (TypeError, ValueError):
                continue
            if end <= start:
                continue
            converted.append(
                {
                    "from": minutes_to_ha_time(start),
                    "to": minutes_to_ha_time(end),
                }
            )
        # HA requires sorted non-overlapping ranges
        converted.sort(key=lambda p: p["from"])
        result[ha_day] = converted
    return result


def ha_to_domusa(ha_week: dict[str, Any] | None) -> dict[str, list[dict[str, int]]]:
    """Convert HA schedule days → Domusa week."""
    result: dict[str, list[dict[str, int]]] = {str(i): [] for i in range(1, 8)}
    if not isinstance(ha_week, dict):
        return result

    for ha_day, domusa_day in HA_DAY_TO_DOMUSA.items():
        periods = ha_week.get(ha_day) or []
        converted: list[dict[str, int]] = []
        for period in periods:
            if not isinstance(period, dict):
                continue
            if "from" not in period or "to" not in period:
                continue
            start = ha_time_to_minutes(period["from"])
            end = ha_time_to_minutes(period["to"])
            if end <= start:
                continue
            entry: dict[str, int] = {"timeStart": start, "timeEnd": end}
            # Preserve day field if Domusa expects it (app demo includes day)
            entry["day"] = int(domusa_day)
            converted.append(entry)
        converted.sort(key=lambda p: p["timeStart"])
        result[domusa_day] = converted
    return result


def schedule_fingerprint(ha_week: dict[str, Any] | None) -> str:
    """Stable fingerprint for change detection (normalize via Domusa round-trip)."""
    if not ha_week:
        week = empty_ha_week()
    else:
        # Accept HA week; round-trip normalizes times / ordering.
        week = domusa_to_ha(ha_to_domusa(ha_week))
    parts: list[str] = []
    for day in HA_WEEKDAYS:
        for period in week.get(day) or []:
            parts.append(f"{day}:{period['from']}-{period['to']}")
    return "|".join(parts)


def heating_program_type(config_caldera: dict[str, Any] | None) -> str:
    """Resolve which calefaccionN program the direct zone uses."""
    if not config_caldera:
        return "calefaccion1"
    prog = config_caldera.get("programacd") or "prog1"
    return PROG_CD_TO_TYPE.get(str(prog), "calefaccion1")
