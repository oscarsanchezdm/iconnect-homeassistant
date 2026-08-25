"""Bidirectional sync between Domusa programaciones and HA Schedule helpers."""

from __future__ import annotations

import asyncio
import logging
from datetime import time
from typing import Any

from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity_component import DATA_INSTANCES

from .api import IConnectApi, IConnectApiError
from .const import CONF_SCHEDULE_ACS_ID, CONF_SCHEDULE_HEAT_ID, DOMAIN
from .schedule_format import (
    HA_WEEKDAYS,
    domusa_to_ha,
    empty_ha_week,
    ha_to_domusa,
    heating_program_type,
    schedule_fingerprint,
)

_LOGGER = logging.getLogger(__name__)

# Debounce HA Schedule UI edits before pushing to Domusa.
_HA_EDIT_DEBOUNCE_SECONDS = 2.0


class _WsCapture:
    """Minimal websocket connection stand-in for schedule CRUD.

    HA wraps schedule handlers with ``async_response``, which schedules a
    background task. We must wait on ``done`` after invoking the handler.
    """

    def __init__(self, user: Any) -> None:
        self.user = user
        self.result: Any = None
        self.error: tuple[str, str] | None = None
        self.done = asyncio.Event()

    @callback
    def send_result(self, msg_id: int, result: Any = None) -> None:
        self.result = result
        self.done.set()

    @callback
    def send_error(
        self,
        msg_id: int,
        code: str,
        message: str,
        **_kwargs: Any,
    ) -> None:
        self.error = (code, message)
        self.done.set()

    @callback
    def async_handle_exception(self, msg: dict[str, Any], err: Exception) -> None:
        self.error = ("exception", str(err))
        self.done.set()

    @callback
    def send_message(self, message: Any) -> None:
        """Some HA paths serialize via send_message instead of send_result."""
        # Bytes / str JSON from result_message — ignore; prefer send_result.
        if isinstance(message, dict):
            if message.get("success") is False:
                err = message.get("error") or {}
                self.error = (
                    str(err.get("code", "error")),
                    str(err.get("message", message)),
                )
                self.done.set()
            elif "result" in message:
                self.result = message["result"]
                self.done.set()


async def _ws_call(
    hass: HomeAssistant, command: str, payload: dict[str, Any], *, timeout: float = 15.0
) -> Any:
    handlers = hass.data.get("websocket_api") or {}
    if command not in handlers:
        raise HomeAssistantError(
            f"Ordre websocket '{command}' no disponible "
            "(cal tenir la integració Schedule carregada)."
        )
    handler, _schema = handlers[command]
    users = await hass.auth.async_get_users()
    admin = next((u for u in users if u.is_admin), None)
    if admin is None:
        raise HomeAssistantError("Cal un usuari admin per sincronitzar schedules.")

    conn = _WsCapture(admin)
    msg = {"id": 1, "type": command, **payload}
    try:
        maybe = handler(hass, conn, msg)
        if asyncio.iscoroutine(maybe):
            await maybe
    except Exception as err:  # noqa: BLE001 — surface as HomeAssistantError
        raise HomeAssistantError(f"Schedule WS {command}: {err}") from err

    if not conn.done.is_set():
        try:
            await asyncio.wait_for(conn.done.wait(), timeout=timeout)
        except TimeoutError as err:
            raise HomeAssistantError(
                f"Schedule WS {command} sense resposta (timeout {timeout}s)"
            ) from err

    if conn.error:
        raise HomeAssistantError(f"Schedule WS {command}: {conn.error[1]}")
    return conn.result


def _time_to_ha_str(value: Any) -> str:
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


class IConnectScheduleSync:
    """Keep two HA Schedule helpers in sync with Domusa ACS + heating programs."""

    def __init__(
        self,
        hass: HomeAssistant,
        api: IConnectApi,
        boiler_id: str,
        alias: str,
        *,
        acs_schedule_id: str | None = None,
        heat_schedule_id: str | None = None,
    ) -> None:
        self.hass = hass
        self.api = api
        self.boiler_id = boiler_id
        self.alias = alias
        self.acs_schedule_id = acs_schedule_id
        self.heat_schedule_id = heat_schedule_id
        self._last_acs_fp: str | None = None
        self._last_heat_fp: str | None = None
        self._syncing = False
        self._last_config_caldera: dict[str, Any] = {}
        self._unsub_state: Any = None
        self._ha_edit_task: asyncio.Task[None] | None = None

    @property
    def _acs_name(self) -> str:
        return f"iConnect ACS ({self.alias})"

    @property
    def _heat_name(self) -> str:
        return f"iConnect Calefacció ({self.alias})"

    async def async_setup(self) -> dict[str, str]:
        """Ensure helpers exist; return schedule storage ids."""
        if "schedule" not in self.hass.config.components:
            from homeassistant.setup import async_setup_component

            await async_setup_component(self.hass, "schedule", {})

        self.acs_schedule_id = await self._async_ensure_helper(
            self.acs_schedule_id, self._acs_name
        )
        self.heat_schedule_id = await self._async_ensure_helper(
            self.heat_schedule_id, self._heat_name
        )
        self._async_hook_schedule_config_updates()
        self._async_start_ha_listener()
        return {
            CONF_SCHEDULE_ACS_ID: self.acs_schedule_id,
            CONF_SCHEDULE_HEAT_ID: self.heat_schedule_id,
        }

    def async_unload(self) -> None:
        """Remove Schedule listeners."""
        if self._ha_edit_task and not self._ha_edit_task.done():
            self._ha_edit_task.cancel()
        self._ha_edit_task = None
        if self._unsub_state is not None:
            self._unsub_state()
            self._unsub_state = None

    def _schedule_entity_ids(self) -> set[str]:
        ids: set[str] = set()
        for schedule_id in (self.acs_schedule_id, self.heat_schedule_id):
            if not schedule_id:
                continue
            entity = self._find_schedule_entity(schedule_id)
            if entity is not None:
                ids.add(entity.entity_id)
            else:
                ids.add(f"schedule.{schedule_id}")
        return ids

    def _async_hook_schedule_config_updates(self) -> None:
        """Detect Schedule UI edits even when on/off and next_event stay the same.

        HA Schedule only exposes next_event in state attributes, so removing a
        block often does not fire state_changed — but async_update_config always
        runs. Adding a block usually changes next_event, which is why push
        appeared to work only for additions.
        """
        for schedule_id in (self.acs_schedule_id, self.heat_schedule_id):
            if not schedule_id:
                continue
            entity = self._find_schedule_entity(schedule_id)
            if entity is None or getattr(entity, "_iconnect_push_hooked", False):
                continue
            original = entity.async_update_config

            async def _wrapped(
                config: dict[str, Any],
                *,
                _orig: Any = original,
            ) -> None:
                await _orig(config)
                self._async_schedule_push_from_ha_edit()

            entity.async_update_config = _wrapped  # type: ignore[method-assign]
            entity._iconnect_push_hooked = True  # type: ignore[attr-defined]

    def _async_schedule_push_from_ha_edit(self) -> None:
        """Debounce a Domusa push after a local Schedule helper edit."""
        if self._syncing:
            return
        if self._ha_edit_task and not self._ha_edit_task.done():
            self._ha_edit_task.cancel()
        self._ha_edit_task = self.hass.async_create_task(
            self._async_push_after_ha_edit()
        )

    def _async_start_ha_listener(self) -> None:
        """Backup: state_changed when next_event / on-off does change."""
        if self._unsub_state is not None:
            return
        watched = self._schedule_entity_ids()

        @callback
        def _on_state_changed(event: Event) -> None:
            entity_id = event.data.get("entity_id")
            if entity_id not in watched:
                # Entity id may appear after first create; refresh watch set lazily.
                watched.update(self._schedule_entity_ids())
                if entity_id not in watched:
                    return
                self._async_hook_schedule_config_updates()
            self._async_schedule_push_from_ha_edit()

        self._unsub_state = self.hass.bus.async_listen(
            EVENT_STATE_CHANGED, _on_state_changed
        )

    async def _async_push_after_ha_edit(self) -> None:
        try:
            await asyncio.sleep(_HA_EDIT_DEBOUNCE_SECONDS)
        except asyncio.CancelledError:
            return
        if self._syncing:
            return
        caldera = self._last_config_caldera
        if not caldera:
            try:
                caldera = await self.api.async_get_config_caldera(self.boiler_id) or {}
            except IConnectApiError as err:
                _LOGGER.warning("Could not load configCaldera to push schedules: %s", err)
                return
            self._last_config_caldera = caldera
        await self.async_sync_from_coordinator(caldera)

    def async_attach_to_boiler_device(self) -> None:
        """Link Schedule helpers to the Domusa boiler device (still helpers)."""
        device = dr.async_get(self.hass).async_get_device(
            identifiers={(DOMAIN, self.boiler_id)}
        )
        if device is None:
            _LOGGER.debug(
                "Boiler device not registered yet; schedules stay under Helpers only"
            )
            return

        registry = er.async_get(self.hass)
        for schedule_id in (self.acs_schedule_id, self.heat_schedule_id):
            if not schedule_id:
                continue
            entry = self._registry_entry_for_schedule(schedule_id)
            if entry is None:
                _LOGGER.debug("Schedule %s not in entity registry", schedule_id)
                continue
            if entry.device_id == device.id:
                continue
            registry.async_update_entity(entry.entity_id, device_id=device.id)
            _LOGGER.info(
                "Attached schedule %s to device %s",
                entry.entity_id,
                device.name or self.boiler_id,
            )
        self._async_hook_schedule_config_updates()

    def _registry_entry_for_schedule(self, schedule_id: str) -> Any | None:
        registry = er.async_get(self.hass)
        by_id = registry.async_get(f"schedule.{schedule_id}")
        if by_id is not None:
            return by_id
        for entry in registry.entities.values():
            if entry.domain == "schedule" and entry.unique_id == schedule_id:
                return entry
        return None

    async def _async_ensure_helper(self, schedule_id: str | None, name: str) -> str:
        """Reuse stored id / existing helper by name, or create once."""
        if schedule_id and self._schedule_id_exists(schedule_id):
            return schedule_id

        existing = self._find_id_by_name(name)
        if existing:
            _LOGGER.info("Reusing existing schedule helper %s (%s)", name, existing)
            return existing

        return await self._async_create_helper(name, empty_ha_week())

    def _schedule_id_exists(self, schedule_id: str) -> bool:
        if self._find_schedule_entity(schedule_id) is not None:
            return True
        registry = er.async_get(self.hass)
        for entry in registry.entities.values():
            if entry.domain == "schedule" and entry.unique_id == schedule_id:
                return True
        return False

    def _find_id_by_name(self, name: str) -> str | None:
        """Match an existing helper by entity name / registry name."""
        component = self.hass.data.get(DATA_INSTANCES, {}).get("schedule")
        if component is not None:
            for entity in component.entities:
                if getattr(entity, "name", None) == name:
                    uid = getattr(entity, "unique_id", None)
                    if isinstance(uid, str) and uid:
                        return uid
                # Storage schedules: entity_id schedule.<id>
                cfg_name = getattr(entity, "_attr_name", None) or getattr(
                    entity, "name", None
                )
                if cfg_name == name:
                    uid = getattr(entity, "unique_id", None)
                    if isinstance(uid, str) and uid:
                        return uid

        registry = er.async_get(self.hass)
        for entry in registry.entities.values():
            if entry.domain != "schedule":
                continue
            if entry.original_name == name or entry.name == name:
                return entry.unique_id

        # Fallback: state friendly_name
        for state in self.hass.states.async_all("schedule"):
            if state.name == name or state.attributes.get("friendly_name") == name:
                # entity_id schedule.<unique_id> for storage helpers
                eid = state.entity_id
                if eid.startswith("schedule."):
                    return eid.removeprefix("schedule.")
        return None

    async def _async_create_helper(
        self, name: str, week: dict[str, list[dict[str, str]]]
    ) -> str:
        payload = {"name": name, **week}
        item = await _ws_call(self.hass, "schedule/create", payload)
        if not isinstance(item, dict) or "id" not in item:
            # Create may have succeeded; recover by name.
            recovered = self._find_id_by_name(name)
            if recovered:
                _LOGGER.warning(
                    "schedule/create no va retornar id; reutilitzant %s (%s)",
                    name,
                    recovered,
                )
                return recovered
            raise HomeAssistantError(
                f"schedule/create no ha retornat un item vàlid per '{name}': {item!r}"
            )
        item_id = item["id"]
        _LOGGER.info("Created schedule helper %s (%s)", name, item_id)
        return item_id

    def _find_schedule_entity(self, schedule_id: str) -> Any | None:
        component = self.hass.data.get(DATA_INSTANCES, {}).get("schedule")
        if component is None:
            return None
        entity = component.get_entity(f"schedule.{schedule_id}")
        if entity is not None:
            return entity
        registry = er.async_get(self.hass)
        for entry in registry.entities.values():
            if entry.domain == "schedule" and entry.unique_id == schedule_id:
                return component.get_entity(entry.entity_id)
        return None

    async def _async_update_helper(
        self, schedule_id: str, name: str, week: dict[str, list[dict[str, str]]]
    ) -> None:
        # Always send all 7 days (including []) so cleared days stay cleared.
        payload = {"schedule_id": schedule_id, "name": name}
        for day in HA_WEEKDAYS:
            payload[day] = list(week.get(day) or [])
        try:
            await _ws_call(self.hass, "schedule/update", payload)
            return
        except HomeAssistantError as err:
            _LOGGER.debug("schedule/update via WS failed: %s — trying entity", err)

        entity = self._find_schedule_entity(schedule_id)
        if entity is None:
            raise HomeAssistantError(f"Schedule entity for {schedule_id} not found")
        config = {"id": schedule_id, "name": name, **payload}
        config.pop("schedule_id", None)
        await entity.async_update_config(config)

    async def async_get_ha_week(self, schedule_id: str) -> dict[str, Any]:
        entity = self._find_schedule_entity(schedule_id)
        if entity is None or not hasattr(entity, "get_schedule"):
            return empty_ha_week()
        week = entity.get_schedule()
        normalized = empty_ha_week()
        for day in HA_WEEKDAYS:
            fixed: list[dict[str, str]] = []
            for period in week.get(day) or []:
                fixed.append(
                    {
                        "from": _time_to_ha_str(period["from"]),
                        "to": _time_to_ha_str(period["to"]),
                    }
                )
            normalized[day] = fixed
        return normalized

    async def async_sync_from_coordinator(
        self, config_caldera: dict[str, Any]
    ) -> None:
        """Pull/push after a Domusa poll or an HA Schedule edit."""
        if self._syncing or not self.acs_schedule_id or not self.heat_schedule_id:
            return
        self._syncing = True
        try:
            if config_caldera:
                self._last_config_caldera = config_caldera
            await self._async_sync(self._last_config_caldera or config_caldera or {})
        finally:
            self._syncing = False

    async def _async_sync(self, config_caldera: dict[str, Any]) -> None:
        programs = config_caldera.get("programaciones") or {}
        heat_type = heating_program_type(config_caldera)

        ha_acs_from_domusa = domusa_to_ha(programs.get("ACS"))
        ha_heat_from_domusa = domusa_to_ha(programs.get(heat_type))
        fp_domusa_acs = schedule_fingerprint(ha_acs_from_domusa)
        fp_domusa_heat = schedule_fingerprint(ha_heat_from_domusa)

        ha_acs = await self.async_get_ha_week(self.acs_schedule_id)
        ha_heat = await self.async_get_ha_week(self.heat_schedule_id)
        fp_ha_acs = schedule_fingerprint(ha_acs)
        fp_ha_heat = schedule_fingerprint(ha_heat)

        # First run: seed helpers from Domusa.
        if self._last_acs_fp is None:
            await self._pull_one(
                self.acs_schedule_id,
                self._acs_name,
                ha_acs_from_domusa,
                fp_domusa_acs,
                "acs",
            )
        # HA edited since last sync → push (do not overwrite local edits).
        elif fp_ha_acs != self._last_acs_fp:
            if fp_ha_acs != fp_domusa_acs:
                await self._push_one("ACS", ha_acs, fp_ha_acs, "acs")
            else:
                self._last_acs_fp = fp_ha_acs
        # Domusa edited (app) → pull into HA.
        elif fp_domusa_acs != self._last_acs_fp:
            await self._pull_one(
                self.acs_schedule_id,
                self._acs_name,
                ha_acs_from_domusa,
                fp_domusa_acs,
                "acs",
            )

        if self._last_heat_fp is None:
            await self._pull_one(
                self.heat_schedule_id,
                self._heat_name,
                ha_heat_from_domusa,
                fp_domusa_heat,
                "heat",
            )
        elif fp_ha_heat != self._last_heat_fp:
            if fp_ha_heat != fp_domusa_heat:
                await self._push_one(heat_type, ha_heat, fp_ha_heat, "heat")
            else:
                self._last_heat_fp = fp_ha_heat
        elif fp_domusa_heat != self._last_heat_fp:
            await self._pull_one(
                self.heat_schedule_id,
                self._heat_name,
                ha_heat_from_domusa,
                fp_domusa_heat,
                "heat",
            )

    async def _pull_one(
        self,
        schedule_id: str,
        name: str,
        week: dict[str, list[dict[str, str]]],
        fingerprint: str,
        which: str,
    ) -> None:
        try:
            await self._async_update_helper(schedule_id, name, week)
        except HomeAssistantError as err:
            _LOGGER.warning("Could not pull %s schedule to HA: %s", which, err)
            return
        if which == "acs":
            self._last_acs_fp = fingerprint
        else:
            self._last_heat_fp = fingerprint
        _LOGGER.debug("Pulled Domusa → HA schedule (%s) fp=%s", which, fingerprint)

    async def _push_one(
        self, program_type: str, ha_week: dict[str, Any], fingerprint: str, which: str
    ) -> None:
        domusa_week = ha_to_domusa(ha_week)
        try:
            await self.api.async_set_schedule(
                self.boiler_id, program_type, domusa_week
            )
        except IConnectApiError as err:
            _LOGGER.warning("Could not push %s schedule to Domusa: %s", which, err)
            return
        # Keep cached Domusa programs aligned so the next poll does not pull
        # a stale copy and wipe the HA edit we just pushed.
        programs = self._last_config_caldera.setdefault("programaciones", {})
        programs[program_type] = domusa_week
        if which == "acs":
            self._last_acs_fp = fingerprint
        else:
            self._last_heat_fp = fingerprint
        _LOGGER.info("Pushed HA → Domusa schedule %s", program_type)

    async def async_force_pull(self, config_caldera: dict[str, Any]) -> None:
        """Force Domusa → HA for both schedules."""
        programs = config_caldera.get("programaciones") or {}
        heat_type = heating_program_type(config_caldera)
        acs_week = domusa_to_ha(programs.get("ACS"))
        heat_week = domusa_to_ha(programs.get(heat_type))
        if self.acs_schedule_id:
            await self._pull_one(
                self.acs_schedule_id,
                self._acs_name,
                acs_week,
                schedule_fingerprint(acs_week),
                "acs",
            )
        if self.heat_schedule_id:
            await self._pull_one(
                self.heat_schedule_id,
                self._heat_name,
                heat_week,
                schedule_fingerprint(heat_week),
                "heat",
            )

    async def async_force_push(self, config_caldera: dict[str, Any]) -> None:
        """Force HA → Domusa for both schedules."""
        heat_type = heating_program_type(config_caldera)
        if self.acs_schedule_id:
            ha_acs = await self.async_get_ha_week(self.acs_schedule_id)
            await self._push_one("ACS", ha_acs, schedule_fingerprint(ha_acs), "acs")
        if self.heat_schedule_id:
            ha_heat = await self.async_get_ha_week(self.heat_schedule_id)
            await self._push_one(
                heat_type, ha_heat, schedule_fingerprint(ha_heat), "heat"
            )
