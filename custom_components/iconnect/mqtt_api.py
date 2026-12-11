"""Local MQTT backend for Domusa iConnect (via Proxmox decoder → domusa/#)."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Callable, Awaitable

from homeassistant.components import mqtt
from homeassistant.core import HomeAssistant, callback

from .api import IConnectApiError

_LOGGER = logging.getLogger(__name__)

# Map decoder topics / JSON keys → cloud estado field names used by entities.
_BOILER_TO_ESTADO = {
    "heating_current_temp": "temprealcd",
    "heating_target_temp": "tempconsignacd",
    "heating_active_setpoint": "tempconsignacdactiva",
    "dhw_current_temp": "temprealacs",
    "dhw_target_temp": "tempconsignaacs",
    "outdoor_probe_temp": "tempsondaexterior",
    "system_pressure": "presionagua",
    "work_mode": "modofunccaldera",
    "flame_status": "demandaquemador",
    "heating_status": "demandacalefaccioncd",
    "dhw_active": "demandaacs",
    "demanda_acs": "demandaacs",
    "demanda_calefaccion": "demandacalefaccioncd",
    "demanda_quemador": "demandaquemador",
    "modotermoacs": "modotermoacs",
    "m_ecodx": "m_ecodx",
    "m_plusdx": "m_plusdx",
    "modomanualcd": "modomanualcd",
    "modomanualacs": "modomanualacs",
    "modomanualconfortcd": "modomanualconfortcd",
    "modoconfortcd": "modoconfortcd",
    "estadocontrol": "estadocontrol",
    "error": "error",
    "warning": "warning",
    "calderaon": "calderaon",
    "antihielo": "antihielo",
    "bomba_acs": "bombaacs",
    "bomba_cd": "bombacd",
    "contadorkgpelletsconsumido": "contadorkgpelletsconsumido",
    "lux_photocell": "luxesfotocelula",
    "lux_flame": "luxllamaquemador",
}

_INT_KEYS = {
    "work_mode",
    "modotermoacs",
    "m_ecodx",
    "m_plusdx",
    "modomanualcd",
    "modomanualacs",
    "modomanualconfortcd",
    "modoconfortcd",
    "estadocontrol",
    "error",
    "warning",
    "calderaon",
    "antihielo",
    "bomba_acs",
    "bomba_cd",
    "demanda_acs",
    "demanda_calefaccion",
    "demanda_quemador",
    "contadorkgpelletsconsumido",
    "lux_photocell",
    "lux_flame",
}

_SET_TOPIC = {
    "tempconsignacd": "heating_target_temp",
    "tempconsignamaxcd": "max_heating_target_temp",
    "tempconsignaacs": "dhw_target_temp",
    "modofunccaldera": "work_mode",
}


class IConnectMqttApi:
    """Duck-types IConnectApi using local MQTT topics published by dps-responder."""

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        topic_prefix: str = "domusa",
        on_update: Callable[[], Awaitable[None] | None] | None = None,
    ) -> None:
        self.hass = hass
        self.topic_prefix = topic_prefix.rstrip("/")
        self._on_update = on_update
        self._estado: dict[str, Any] = {}
        self._config: dict[str, Any] = {
            "acs": True,
            "circuitomezclado1": False,
            "circuitomezclado2": False,
            "familia": 1,
        }
        self._contadores: dict[str, Any] = {}
        self._config_caldera: dict[str, Any] = {}
        self._energy: dict[str, Any] = {}
        self._available = True  # assume online until availability says otherwise
        self._saw_availability = False
        self._unsubs: list[Callable[[], None]] = []
        self._write_lock = asyncio.Lock()
        self._notify_task: asyncio.Task | None = None
        self.access_token: str | None = "local-mqtt"
        self.refresh_token: str | None = None

    @property
    def available(self) -> bool:
        return self._available

    async def async_start(self) -> None:
        """Subscribe to decoder topics via HA's MQTT integration."""
        # Prefer wait helper when available (HA 2024.4+); fall back to is_connected.
        wait = getattr(mqtt, "async_wait_for_mqtt_client", None)
        if wait is not None:
            ready = await asyncio.wait_for(wait(self.hass), timeout=30)
            if not ready:
                raise IConnectApiError(0, "MQTT not connected in Home Assistant")
        elif not mqtt.is_connected(self.hass):
            raise IConnectApiError(0, "MQTT not connected in Home Assistant")

        prefix = self.topic_prefix
        topics = (
            f"{prefix}/state",
            f"{prefix}/availability",
            f"{prefix}/boiler/#",
            f"{prefix}/thermostat/#",
            f"{prefix}/contadores/#",
            f"{prefix}/config/#",
        )
        for topic in topics:
            unsub = await mqtt.async_subscribe(
                self.hass, topic, self._mqtt_message, qos=0
            )
            self._unsubs.append(unsub)
        _LOGGER.info("iConnect local MQTT subscribed to %s/*", prefix)

    @callback
    def async_stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()

    def set_on_update(
        self, on_update: Callable[[], Awaitable[None] | None] | None
    ) -> None:
        self._on_update = on_update

    async def _notify_debounced(self) -> None:
        await asyncio.sleep(0.3)
        if not self._on_update:
            return
        result = self._on_update()
        if asyncio.iscoroutine(result):
            await result

    def _schedule_notify(self) -> None:
        if self._notify_task and not self._notify_task.done():
            self._notify_task.cancel()
        self._notify_task = self.hass.async_create_task(self._notify_debounced())

    @callback
    def _mqtt_message(self, msg: mqtt.ReceiveMessage) -> None:
        topic = msg.topic
        payload = msg.payload
        if isinstance(payload, bytes):
            try:
                payload = payload.decode("utf-8")
            except Exception:  # noqa: BLE001
                return

        prefix = self.topic_prefix
        if topic == f"{prefix}/availability":
            self._saw_availability = True
            self._available = str(payload).strip().lower() == "online"
            self._schedule_notify()
            return

        if topic == f"{prefix}/state":
            try:
                data = json.loads(payload)
            except json.JSONDecodeError:
                _LOGGER.debug("iConnect MQTT state JSON invalid")
                return
            self._apply_state_json(data)
            self._available = True
            self._schedule_notify()
            return

        boiler_pfx = f"{prefix}/boiler/"
        thermo_pfx = f"{prefix}/thermostat/"
        cont_pfx = f"{prefix}/contadores/"
        cfg_pfx = f"{prefix}/config/"
        if topic.startswith(boiler_pfx):
            key = topic[len(boiler_pfx) :]
            self._apply_boiler_field(key, payload)
            # Mirror counter aliases published on boiler/* into contadores
            if key == "burner_hours":
                num = self._num(payload)
                if num is not None:
                    self._contadores["contquemador"] = int(num)
            elif key == "pellets_kg":
                num = self._num(payload)
                if num is not None:
                    self._contadores["contkilos"] = num
            self._available = True
            self._schedule_notify()
        elif topic.startswith(thermo_pfx):
            key = topic[len(thermo_pfx) :]
            if key == "current_temp":
                self._estado["tempambientecd"] = self._num(payload)
                self._estado["unixtime"] = int(time.time())
                self._available = True
                self._schedule_notify()
        elif topic.startswith(cont_pfx):
            key = topic[len(cont_pfx) :]
            num = self._num(payload)
            if num is not None:
                self._contadores[key] = int(num) if key == "contquemador" else num
                self._available = True
                self._schedule_notify()
        elif topic.startswith(cfg_pfx):
            key = topic[len(cfg_pfx) :]
            self._apply_config_field(key, payload)
            self._available = True
            self._schedule_notify()

    def _apply_state_json(self, data: dict[str, Any]) -> None:
        boiler = data.get("boiler") or {}
        thermo = data.get("thermostat") or {}
        for src, dest in _BOILER_TO_ESTADO.items():
            if src in boiler and boiler[src] is not None:
                self._estado[dest] = self._coerce(src, boiler[src])
        if "current_temp" in thermo:
            self._estado["tempambientecd"] = thermo["current_temp"]
        if "target_temp" in thermo:
            self._estado["tempambienteconsignacd"] = thermo["target_temp"]
        cont = data.get("contadores") or {}
        if "contquemador" in cont:
            self._contadores["contquemador"] = cont["contquemador"]
        if "contkilos" in cont:
            self._contadores["contkilos"] = cont["contkilos"]
        cfg = data.get("config") or {}
        self._apply_config_dict(cfg)
        if "calderaon" not in self._estado:
            self._estado["calderaon"] = 1 if self._estado else 0
        self._estado["unixtime"] = int(time.time())

    def _apply_config_field(self, key: str, payload: str) -> None:
        mapping = {
            "cfg_acs": "acs",
            "cfg_cm1": "circuitomezclado1",
            "cfg_cm2": "circuitomezclado2",
            "e_ceni": "e_ceni",
            "familia": "familia",
            "modelocaldera": "modelocaldera",
        }
        dest = mapping.get(key)
        if not dest:
            return
        if key.startswith("cfg_"):
            self._config[dest] = str(payload).strip().lower() in ("1", "true")
        else:
            num = self._num(payload)
            if num is not None:
                self._config[dest] = int(num)

    def _apply_config_dict(self, cfg: dict[str, Any]) -> None:
        if "cfg_acs" in cfg:
            self._config["acs"] = bool(cfg["cfg_acs"])
        if "cfg_cm1" in cfg:
            self._config["circuitomezclado1"] = bool(cfg["cfg_cm1"])
        if "cfg_cm2" in cfg:
            self._config["circuitomezclado2"] = bool(cfg["cfg_cm2"])
        for k in ("e_ceni", "familia", "modelocaldera"):
            if k in cfg and cfg[k] is not None:
                self._config[k] = cfg[k]

    def _coerce(self, key: str, val: Any) -> Any:
        if key in _INT_KEYS or key in (
            "demanda_acs",
            "demanda_calefaccion",
            "demanda_quemador",
        ):
            try:
                if isinstance(val, bool):
                    return int(val)
                return int(float(val))
            except (TypeError, ValueError):
                return val
        return val

    def _apply_boiler_field(self, key: str, payload: str) -> None:
        dest = _BOILER_TO_ESTADO.get(key)
        if not dest:
            return
        val: Any
        if key in _INT_KEYS:
            try:
                # bool strings from decoder
                low = str(payload).strip().lower()
                if low in ("true", "false"):
                    val = 1 if low == "true" else 0
                else:
                    val = int(float(payload))
            except (TypeError, ValueError):
                return
        else:
            val = self._num(payload)
            if val is None:
                return
        self._estado[dest] = val
        self._estado["unixtime"] = int(time.time())
        if key != "calderaon":
            self._estado.setdefault("calderaon", 1)

    @staticmethod
    def _num(val: Any) -> float | None:
        try:
            if val is None or val == "":
                return None
            return float(val)
        except (TypeError, ValueError):
            return None

    async def async_login(self) -> dict[str, Any]:
        return {"token": "local-mqtt"}

    async def async_ensure_auth(self) -> None:
        return None

    async def async_refresh(self) -> bool:
        return True

    async def async_list_boilers(self) -> list[dict[str, Any]]:
        return [{"idcaldera": "local", "alias": "Local MQTT"}]

    async def async_get_estado(self, boiler_id: str) -> dict[str, Any]:
        if self._saw_availability and not self._available:
            raise IConnectApiError(0, "Decoder Domusa offline (domusa/availability)")
        if len(self._estado) <= 1:
            # Still return a skeleton so coordinator can start; retained may lag.
            return {"unixtime": int(time.time()), "calderaon": 0}
        return dict(self._estado)

    async def async_get_config(self, boiler_id: str) -> dict[str, Any]:
        return dict(self._config)

    async def async_get_config_caldera(self, boiler_id: str) -> dict[str, Any]:
        return dict(self._config_caldera)

    async def async_get_contadores(self, boiler_id: str) -> dict[str, Any]:
        return dict(self._contadores)

    async def async_get_grafico_cons(
        self, boiler_id: str, period: str
    ) -> list[dict[str, Any]]:
        return []

    async def async_get_grafico_cons_dia(
        self, boiler_id: str, *, ts_dia_utc: int, ts_dia_local: int
    ) -> list[dict[str, Any]]:
        return []

    async def async_reset_contadores(
        self, boiler_id: str, fields: dict[str, Any]
    ) -> Any:
        raise IConnectApiError(501, "Counter reset is not available in local MQTT mode")

    async def async_set_schedule(
        self, boiler_id: str, program_type: str, schedule: dict[str, Any]
    ) -> Any:
        raise IConnectApiError(501, "Schedules are not available in local MQTT mode")

    async def async_set_estado(self, boiler_id: str, patch: dict[str, Any]) -> Any:
        async with self._write_lock:
            for key, value in patch.items():
                set_name = _SET_TOPIC.get(key)
                if not set_name:
                    _LOGGER.warning("iConnect MQTT set ignored: %s=%s", key, value)
                    continue
                topic = f"{self.topic_prefix}/set/{set_name}"
                await mqtt.async_publish(
                    self.hass, topic, str(value), qos=1, retain=False
                )
                _LOGGER.info("iConnect MQTT TX %s = %s", topic, value)
                # Optimistic local mirror
                self._estado[key] = value
                self._estado["unixtime"] = int(time.time())
        return {"ok": True}

    async def async_set_temp_manual(
        self, boiler_id: str, zona: str, new_modo: dict[str, Any]
    ) -> Any:
        """Local MQTT: ACS eco/plus via ESTADO_W bits; CD ambient via byte9."""
        # Familia1 ACS (app setTempManual + termostato2): modoEcoPlus → m_ecodx/m_plusdx
        if "modoEcoPlus" in new_modo or zona == "acs":
            if "modoEcoPlus" in new_modo:
                level = int(new_modo.get("modoEcoPlus") or 0)
                topic = f"{self.topic_prefix}/set/modotermoacs"
                await mqtt.async_publish(self.hass, topic, str(level), qos=1)
                self._estado["modotermoacs"] = level
                self._estado["m_ecodx"] = 1 if (level & 1) else 0
                self._estado["m_plusdx"] = 1 if (level & 2) else 0
                self._estado["unixtime"] = int(time.time())
                _LOGGER.info("iConnect MQTT ACS eco/plus level=%s", level)
                return {"ok": True}
            # ACS without modoEcoPlus: ignore ambient-style payload
            raise IConnectApiError(501, "ACS local requereix modoEcoPlus")

        temp = (
            new_modo.get("tempambienteconsigna")
            or new_modo.get("temperatura")
            or new_modo.get("tempConsigna")
        )
        if temp is None:
            raise IConnectApiError(
                501, "Consigna ambient manual no present al payload"
            )
        topic = f"{self.topic_prefix}/set/room_target_temp"
        await mqtt.async_publish(self.hass, topic, str(temp), qos=1)
        self._estado["tempambienteconsignacd"] = float(temp)
        self._estado["unixtime"] = int(time.time())
        return {"ok": True}

    async def async_set_temp_mmp(
        self, boiler_id: str, zona: str, new_modo: dict[str, Any]
    ) -> Any:
        return await self.async_set_temp_manual(boiler_id, zona, new_modo)

    async def async_set_modo_programa(
        self, boiler_id: str, zona: str, new_modo: dict[str, Any]
    ) -> Any:
        """Local: modomanual*=0 programa, =1 manual (ESTADO_W)."""
        programacion = new_modo.get("programacion")
        manual = 1 if programacion is False else 0
        field = {
            "acs": "modomanualacs",
            "cd": "modomanualcd",
            "cm1": "modomanualcm1",
            "cm2": "modomanualcm2",
        }.get(zona)
        if not field:
            raise IConnectApiError(501, f"Zona programa desconeguda: {zona}")
        # cm1/cm2 not encoded yet in responder — only cd/acs for now
        if field in ("modomanualcm1", "modomanualcm2"):
            raise IConnectApiError(501, f"{field} encara no mapejat a ESTADO_W local")
        topic = f"{self.topic_prefix}/set/{field}"
        await mqtt.async_publish(self.hass, topic, str(manual), qos=1)
        self._estado[field] = manual
        self._estado["unixtime"] = int(time.time())
        _LOGGER.info("iConnect MQTT setModoPrograma %s manual=%s", zona, manual)
        return {"ok": True}

    async def async_set_operating_mode(self, boiler_id: str, modo: int) -> Any:
        return await self.async_set_estado(boiler_id, {"modofunccaldera": modo})
