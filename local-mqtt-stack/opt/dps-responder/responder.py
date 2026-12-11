#!/usr/bin/env python3
"""Azure DPS + IoT Hub shim, Domusa frame decoder, and write bridge for HA."""
from __future__ import annotations

import json
import re
import ssl
import struct
import time
from pathlib import Path
from typing import Any, Optional

import paho.mqtt.client as mqtt

HOST = "127.0.0.1"
PORT = 8884  # plaintext loopback backend; public 8883 enforces boiler mTLS
CA = "/etc/mosquitto/certs/server.crt"
ASSIGNED_HUB = "ic-iot-hub.azure-devices.net"
# Overridden at runtime from DPS registration / telemetry topics.
DEFAULT_DEVICE = "unknown-device"
PREFIX = "domusa"
DEVICE_ID_PATH = Path("/var/lib/dps-responder/device_id")

TYPE01_MAP = {
    # Familia1 ESTADO_R — @domusa/hexframes
    10: ("heating_target_temp", 10.0, "float"),   # tempconsignacd
    12: ("dhw_target_temp", 10.0, "float"),        # tempconsignaacs
    21: ("heating_current_temp", 10.0, "float"),   # temprealcd
    23: ("dhw_current_temp", 10.0, "float"),       # temprealacs
    35: ("outdoor_probe_temp", 10.0, "float"),     # tempsondaexterior (signed handled below)
    39: ("system_pressure", 1000.0, "float"),      # presionagua
}

TYPE03_MAP = {
    # Familia1 CONFIG_R subset
    19: ("dhw_target_temp_cfg", 10.0, "float"),  # legacy; prefer ESTADO_R
}

TYPE06_MAP = {
    # Familia1 CONTADORES_R
    10: ("burner_hours", 1.0, "int"),   # contquemador
    12: ("pellets_kg", 0.1, "float"),   # contkilos (decenas de kg → *10)
}

# iConnect / app icons: Off, SoloCal, Invierno, Verano
WORK_MODE_NAMES = {
    0: "boiler_off",
    1: "heating_only",
    2: "winter",
    3: "summer",
}

state: dict[str, Any] = {
    "boiler": {},
    "thermostat": {},
    "contadores": {},
    "config": {},
    "raw": {},
    "meta": {
        "mapping": "provisional",
        "device_id": DEFAULT_DEVICE,
        "write": "devicebound_scaffold",
    },
}
last_type03: Optional[bytearray] = None
last_type01: Optional[bytearray] = None
LAST01_PATH = Path("/var/lib/dps-responder/last_type01.hex")
last_seq = 0
published_cache: dict[str, str] = {}
current_device_id = DEFAULT_DEVICE


def set_device_id(device_id: str) -> None:
    global current_device_id
    device_id = (device_id or "").strip()
    if not device_id or device_id == current_device_id:
        return
    current_device_id = device_id
    state["meta"]["device_id"] = device_id
    try:
        DEVICE_ID_PATH.parent.mkdir(parents=True, exist_ok=True)
        DEVICE_ID_PATH.write_text(device_id + "\n", encoding="utf-8")
    except Exception as e:
        log(f"save device_id failed: {e}")
    log(f"device_id={device_id}")


def load_device_id() -> None:
    try:
        if DEVICE_ID_PATH.exists():
            set_device_id(DEVICE_ID_PATH.read_text(encoding="utf-8").strip())
    except Exception as e:
        log(f"load device_id failed: {e}")


def load_last_type01() -> None:
    global last_type01
    try:
        if LAST01_PATH.exists():
            last_type01 = bytearray(bytes.fromhex(LAST01_PATH.read_text().strip()))
            log(f"loaded last_type01 ({len(last_type01)}B)")
    except Exception as e:
        log(f"load last_type01 failed: {e}")


def save_last_type01(frame: bytes) -> None:
    try:
        LAST01_PATH.parent.mkdir(parents=True, exist_ok=True)
        LAST01_PATH.write_text(frame.hex())
    except Exception as e:
        log(f"save last_type01 failed: {e}")

def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def rid_from_topic(topic: str) -> str:
    m = re.search(r"\$?rid=([^&]+)", topic)
    return m.group(1) if m else "1"


def be_u16(buf: bytes, off: int) -> int:
    return struct.unpack_from(">H", buf, off)[0]


def be_s16(buf: bytes, off: int) -> int:
    return struct.unpack_from(">h", buf, off)[0]


def le_u16(buf: bytes, off: int) -> int:
    return struct.unpack_from("<H", buf, off)[0]


def put_be_u16(buf: bytearray, off: int, value: int) -> None:
    struct.pack_into(">H", buf, off, value & 0xFFFF)


def put_le_u16(buf: bytearray, off: int, value: int) -> None:
    struct.pack_into("<H", buf, off, value & 0xFFFF)


def make_assigned(registration_id: str) -> str:
    now = time.strftime("%Y-%m-%dT%H:%M:%S.0000000Z", time.gmtime())
    return json.dumps(
        {
            "operationId": "1.local-op",
            "status": "assigned",
            "registrationState": {
                "registrationId": registration_id,
                "createdDateTimeUtc": now,
                "assignedHub": ASSIGNED_HUB,
                "deviceId": registration_id,
                "status": "assigned",
                "substatus": "initialAssignment",
                "lastUpdatedDateTimeUtc": now,
            },
        },
        separators=(",", ":"),
    )


def make_twin() -> str:
    desired = {"$version": state.get("desired_version", 1)}
    for key in (
        "heating_target_temp",
        "max_heating_target_temp",
        "dhw_target_temp",
        "work_mode",
    ):
        if key in state["boiler"]:
            desired[key] = state["boiler"][key]
    return json.dumps(
        {"desired": desired, "reported": {"$version": 1, **state["boiler"]}},
        separators=(",", ":"),
    )


def decode_mapped(buf: bytes, mapping: dict) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for off, (name, scale, kind) in mapping.items():
        if off + 2 > len(buf):
            continue
        raw = be_u16(buf, off)
        if kind == "float":
            out[name] = round(raw / scale, 3)
        else:
            out[name] = raw
    return out


def decode_frame(hex_frame: str) -> dict[str, Any]:
    global last_type03, last_seq
    frame = bytes.fromhex(hex_frame)
    if len(frame) < 10:
        return {"error": "short_frame"}

    ftype = frame[0]
    seq = frame[9]
    last_seq = seq
    info: dict[str, Any] = {
        "type": ftype,
        "seq": seq,
        "device_token": frame[2:8].hex(),
        "len": len(frame),
    }

    if ftype == 0x01:
        vals = decode_mapped(frame, TYPE01_MAP)
        # Familia1 ESTADO_R bitfields + extras (@domusa/hexframes)
        if len(frame) > 90:
            def _bit(off: int, b: int) -> bool:
                return bool((frame[off] >> b) & 1)

            # signed outdoor (Fixed__) — 0.0 with no variation often = no probe / unset
            if len(frame) >= 37:
                outdoor = be_s16(frame, 35) / 10.0
                # Ambients: 0xFE0C → -50.0 is a common invalid sentinel on this line
                if len(frame) >= 31:
                    amb = be_s16(frame, 29) / 10.0
                    if -40.0 <= amb <= 50.0:
                        vals["room_temp"] = amb
                if -40.0 <= outdoor <= 60.0 and not (outdoor == 0.0 and be_u16(frame, 35) == 0):
                    vals["outdoor_probe_temp"] = outdoor
                elif be_u16(frame, 35) == 0:
                    # explicit zero probe reading — still publish 0 for parity with APK
                    vals["outdoor_probe_temp"] = 0.0
            vals["estadocontrol"] = be_u16(frame, 43)
            vals["error"] = be_u16(frame, 45)
            vals["warning"] = be_u16(frame, 47)
            vals["heating_active_setpoint"] = be_u16(frame, 49) / 10.0  # tempconsignacdactiva
            # pumps / demands
            vals["calderaon"] = int(not _bit(51, 0))  # negated in plantilla
            vals["bomba_acs"] = int(_bit(51, 4))
            vals["bomba_cd"] = int(_bit(51, 5))
            vals["antihielo"] = int(_bit(52, 2))
            vals["demanda_calefaccion"] = _bit(52, 3)
            vals["demanda_acs"] = _bit(52, 4)
            vals["demanda_quemador"] = _bit(53, 0)
            vals["modomanualcd"] = int(_bit(53, 2))
            vals["modoconfortcd"] = int(_bit(53, 5))
            vals["modomanualconfortcd"] = int(_bit(54, 0))
            vals["modomanualacs"] = int(_bit(54, 3))
            vals["m_ecodx"] = int(_bit(72, 6))
            vals["m_plusdx"] = int(_bit(72, 7))
            if vals["m_plusdx"]:
                vals["acs_mode"] = "plus"
                vals["modotermoacs"] = 2
            elif vals["m_ecodx"]:
                vals["acs_mode"] = "eco"
                vals["modotermoacs"] = 1
            else:
                vals["acs_mode"] = "off"
                vals["modotermoacs"] = 0
            vals["heating_program"] = not bool(vals["modomanualcd"])
            vals["acs_program"] = not bool(vals["modomanualacs"])
            # ash / pellets since empty (for ash % with config e_ceni)
            if len(frame) >= 84:
                vals["contadorkgpelletsconsumido"] = be_u16(frame, 82)
            # work mode also on ESTADO_R @90 (prefer over CONFIG)
            if len(frame) > 90:
                mode = frame[90]
                if mode in WORK_MODE_NAMES:
                    vals["work_mode"] = mode
                    vals["work_mode_name"] = WORK_MODE_NAMES[mode]
            vals["lux_photocell"] = be_u16(frame, 41)
            vals["lux_flame"] = be_u16(frame, 68)
            # ambient setpoint: UFixed@18 size1 dec1 offset10 (0xFF=unset)
            if frame[18] != 0xFF:
                vals["room_target_temp"] = frame[18] / 10.0 + 10.0
        info["values"] = vals
        for k in (
            "heating_current_temp",
            "dhw_current_temp",
            "system_pressure",
            "outdoor_probe_temp",
            "acs_mode",
            "modotermoacs",
            "m_plusdx",
            "m_ecodx",
            "demanda_acs",
            "demanda_calefaccion",
            "demanda_quemador",
            "modomanualcd",
            "modomanualacs",
            "modomanualconfortcd",
            "modoconfortcd",
            "heating_program",
            "acs_program",
            "estadocontrol",
            "error",
            "warning",
            "calderaon",
            "antihielo",
            "bomba_acs",
            "bomba_cd",
            "work_mode",
            "work_mode_name",
            "contadorkgpelletsconsumido",
            "heating_active_setpoint",
            "lux_photocell",
            "lux_flame",
        ):
            if k in vals:
                state["boiler"][k] = vals[k]
        for k in ("heating_target_temp", "dhw_target_temp"):
            v = vals.get(k)
            if v not in (None, 0, 0.0):
                state["boiler"][k] = v
        if "room_temp" in vals:
            state["thermostat"]["current_temp"] = vals["room_temp"]
        if "room_target_temp" in vals:
            state["thermostat"]["target_temp"] = vals["room_target_temp"]
            state["boiler"]["room_target_temp"] = vals["room_target_temp"]
        global last_type01
        last_type01 = bytearray(frame)
        save_last_type01(frame)
        state["raw"]["type01"] = hex_frame
    elif ftype == 0x03:
        last_type03 = bytearray(frame)
        vals = {}
        # CONFIG_R: capabilities + ash threshold e_ceni @76
        if len(frame) > 10:
            b10 = frame[10]
            vals["cfg_acs"] = bool(b10 & 0x01)
            vals["cfg_cm1"] = bool(b10 & 0x04)
            vals["cfg_cm2"] = bool(b10 & 0x08)
        if len(frame) >= 13:
            vals["modelocaldera"] = be_u16(frame, 11)
        if len(frame) >= 78:
            e_ceni = be_u16(frame, 76)
            if e_ceni not in (0, 0xFFFF):
                vals["e_ceni"] = e_ceni
        if len(frame) > 107:
            vals["familia"] = frame[107]
        # work_mode lives on ESTADO_R @90; keep last_type03 for writes
        info["values"] = vals
        state["boiler"].update({k: v for k, v in vals.items() if k in ("modelocaldera", "familia")})
        state.setdefault("config", {})
        for k in ("cfg_acs", "cfg_cm1", "cfg_cm2", "e_ceni", "familia", "modelocaldera"):
            if k in vals:
                state["config"][k] = vals[k]
        state["raw"]["type03"] = hex_frame
    elif ftype == 0x06:
        # CONTADORES_R (not outdoor) — contquemador @10, contkilos @12 (decenas→kg)
        vals = {}
        if len(frame) >= 14:
            vals["burner_hours"] = be_u16(frame, 10)  # contquemador
            vals["pellets_kg"] = be_u16(frame, 12) * 10  # contkilos
            if len(frame) >= 16:
                vals["ignitions"] = be_u16(frame, 14)
        info["values"] = vals
        state["boiler"].update({k: vals[k] for k in ("burner_hours", "pellets_kg") if k in vals})
        state.setdefault("contadores", {})
        if "burner_hours" in vals:
            state["contadores"]["contquemador"] = vals["burner_hours"]
        if "pellets_kg" in vals:
            state["contadores"]["contkilos"] = vals["pellets_kg"]
        state["raw"]["type06"] = hex_frame
    else:
        info["values"] = {}
        state["raw"][f"type{ftype:02x}"] = hex_frame

    state["meta"]["last_seq"] = seq
    state["meta"]["last_type"] = ftype
    state["meta"]["updated"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return info


def pub(client: mqtt.Client, topic: str, payload: str, retain: bool = True) -> None:
    if published_cache.get(topic) == payload and retain:
        return
    published_cache[topic] = payload
    client.publish(topic, payload, qos=0, retain=retain)


def _mqtt_val(val: Any) -> str:
    if isinstance(val, bool):
        return "1" if val else "0"
    return str(val)


def publish_state(client: mqtt.Client) -> None:
    for key, val in state["boiler"].items():
        pub(client, f"{PREFIX}/boiler/{key}", _mqtt_val(val), retain=True)
    for key, val in state["thermostat"].items():
        pub(client, f"{PREFIX}/thermostat/{key}", _mqtt_val(val), retain=True)
    for key, val in state.get("contadores", {}).items():
        pub(client, f"{PREFIX}/contadores/{key}", _mqtt_val(val), retain=True)
    for key, val in state.get("config", {}).items():
        pub(client, f"{PREFIX}/config/{key}", _mqtt_val(val), retain=True)
    pub(client, f"{PREFIX}/state", json.dumps(state, separators=(",", ":")), retain=True)
    pub(client, f"{PREFIX}/availability", "online", retain=True)


def _bit_set(buf: bytearray, off: int, bit: int, val: bool) -> None:
    if val:
        buf[off] = (buf[off] | (1 << bit)) & 0xFF
    else:
        buf[off] = (buf[off] & ~(1 << bit)) & 0xFF


def build_estado_w(patches: dict[str, Any]) -> str:
    """Familia1 ESTADO_W (0x02): official @domusa/hexframes layout (27 bytes)."""
    global last_type01
    # Plantilla max offset: E_cManProg2 @24 size 3 → length 27
    buf = bytearray(27)
    buf[0] = 0x02
    boiler = state.get("boiler") or {}
    cfg = state.get("config") or {}
    r = bytes(last_type01) if last_type01 is not None else b""

    def rbit(off: int, b: int) -> bool:
        return bool((r[off] >> b) & 1) if len(r) > off else False

    # --- seed from ESTADO_R (R→W field map from Plantillas_F1) ---
    if len(r) >= 91:
        put_be_u16(buf, 1, be_u16(r, 10))  # tempconsignacd
        put_be_u16(buf, 3, be_u16(r, 12))  # tempconsignaacs
        put_be_u16(buf, 5, be_u16(r, 14))  # cm1
        put_be_u16(buf, 7, be_u16(r, 16))  # cm2
        buf[9] = r[18]  # tempambienteconsignacd
        buf[10] = r[19]
        buf[11] = r[20]
        # byte12: resetalarmas@1 must stay 0; manual/confort bits
        # Preserve live R bits exactly (do not zero CM bits via cfg gates)
        _bit_set(buf, 12, 2, rbit(53, 2))  # modomanualcd
        _bit_set(buf, 12, 3, rbit(53, 3))  # modomanualcm1
        _bit_set(buf, 12, 4, rbit(53, 4))  # modomanualcm2
        _bit_set(buf, 12, 5, rbit(54, 0))  # modomanualconfortcd
        _bit_set(buf, 12, 6, rbit(54, 1))  # modomanualconfortcm1
        _bit_set(buf, 12, 7, rbit(54, 2))  # modomanualconfortcm2
        buf[13] = r[55] if len(r) > 55 else 0  # m_freq
        if len(r) >= 58:
            put_be_u16(buf, 14, be_u16(r, 56))  # e_freq
        buf[16] = r[90]  # modofunccaldera
        _bit_set(buf, 17, 0, rbit(54, 3))  # modomanualacs
        _bit_set(buf, 17, 1, rbit(54, 4))  # modomanualcaldera
        _bit_set(buf, 17, 2, rbit(54, 5))  # modomanualcvs
        _bit_set(buf, 17, 3, rbit(54, 6))  # modomanualreciracs
        _bit_set(buf, 17, 4, rbit(72, 6))  # m_ecodx
        _bit_set(buf, 17, 5, rbit(72, 7))  # m_plusdx
        if len(r) >= 104:
            buf[18:21] = r[95:98]
            buf[21:24] = r[98:101]
            buf[24:27] = r[101:104]
        else:
            buf[18:27] = b"\xff" * 9
    else:
        ht = boiler.get("heating_target_temp")
        if ht not in (None, ""):
            put_be_u16(buf, 1, int(round(float(ht) * 10)))
        acs = boiler.get("dhw_target_temp")
        if acs not in (None, "", 0, 0.0):
            put_be_u16(buf, 3, int(round(float(acs) * 10)))
        mode = boiler.get("work_mode")
        if mode is not None:
            buf[16] = int(mode) & 0xFF
        buf[18:27] = b"\xff" * 9

    # --- apply patches ---
    if "tempconsignacd" in patches:
        put_be_u16(buf, 1, int(round(float(patches["tempconsignacd"]) * 10)))
    if "tempconsignaacs" in patches:
        put_be_u16(buf, 3, int(round(float(patches["tempconsignaacs"]) * 10)))
    if "tempambienteconsignacd" in patches:
        enc = int(round((float(patches["tempambienteconsignacd"]) - 10.0) * 10))
        buf[9] = 0xFF if enc < 0 or enc > 254 else enc & 0xFF
    if "modofunccaldera" in patches:
        buf[16] = int(patches["modofunccaldera"]) & 0xFF
    for name, off, bit in (
        ("modomanualcd", 12, 2),
        ("modomanualconfortcd", 12, 5),
        ("modomanualacs", 17, 0),
        ("m_ecodx", 17, 4),
        ("m_plusdx", 17, 5),
        ("resetalarmas", 12, 1),
    ):
        if name in patches:
            _bit_set(buf, off, bit, bool(int(patches[name])))

    return buf.hex()


def build_devicebound_frame(set_name: str, value: float) -> Optional[str]:
    """Map domusa/set/* to ESTADO_W (0x02) patches."""
    if last_type01 is None:
        log("SET refused: no ESTADO_R seed yet (boiler offline?)" )
        return None
    patches: dict[str, Any] = {}

    if set_name in ("heating_target_temp", "tempconsignacd"):
        patches["tempconsignacd"] = float(value)
    elif set_name in ("dhw_target_temp", "tempconsignaacs"):
        patches["tempconsignaacs"] = float(value)
    elif set_name in ("room_target_temp", "tempambienteconsignacd"):
        patches["tempambienteconsignacd"] = float(value)
    elif set_name == "work_mode":
        patches["modofunccaldera"] = int(value)
    elif set_name == "modotermoacs":
        level = int(value)
        patches["m_ecodx"] = 1 if (level & 1) else 0
        patches["m_plusdx"] = 1 if (level & 2) else 0
        # turning on ACS thermo implies leaving pure off bits
        if level:
            patches["modomanualacs"] = 1  # manual eco/plus like app setTempManual
    elif set_name == "acs_mode":
        # handled via string in handle_set — numeric fallback
        level = int(value)
        patches["m_ecodx"] = 1 if level == 1 else 0
        patches["m_plusdx"] = 1 if level == 2 else 0
        if level:
            patches["modomanualacs"] = 1
    elif set_name == "m_ecodx":
        patches["m_ecodx"] = int(value)
    elif set_name == "m_plusdx":
        patches["m_plusdx"] = int(value)
    elif set_name == "modomanualacs":
        patches["modomanualacs"] = int(value)
    elif set_name == "modomanualcd":
        patches["modomanualcd"] = int(value)
    else:
        return None

    return build_estado_w(patches)


def handle_set(client: mqtt.Client, topic: str, body: str) -> None:
    parts = topic.split("/")
    if len(parts) < 3:
        return
    field = parts[2]
    try:
        body_s = body.strip().lower()
        if field == "work_mode":
            if body_s.isdigit():
                value: Any = int(body_s)
            else:
                aliases = {
                    **{v: k for k, v in WORK_MODE_NAMES.items()},
                    "off": 0,
                    "boiler_off": 0,
                    "heating_only": 1,
                    "solocal": 1,
                    "winter": 2,
                    "invierno": 2,
                    "hivern": 2,
                    "summer": 3,
                    "verano": 3,
                    "estiu": 3,
                }
                if body_s not in aliases:
                    raise ValueError(f"unknown work_mode {body}")
                value = aliases[body_s]
        elif field == "acs_mode":
            aliases = {"off": 0, "eco": 1, "plus": 2, "0": 0, "1": 1, "2": 2}
            if body_s not in aliases:
                raise ValueError(f"unknown acs_mode {body}")
            value = aliases[body_s]
            # normalize to modotermoacs path
            field = "modotermoacs"
        elif field in (
            "modotermoacs",
            "m_ecodx",
            "m_plusdx",
            "modomanualacs",
            "modomanualcd",
        ):
            if body_s in ("true", "false"):
                value = 1 if body_s == "true" else 0
            else:
                value = int(float(body_s))
        else:
            value = float(body.strip())
    except Exception as e:
        log(f"SET bad payload {topic}: {body!r} ({e})")
        pub(client, f"{PREFIX}/set_result", json.dumps({"ok": False, "error": str(e)}), False)
        return

    # Do not optimistically overwrite live boiler telemetry; only track last requested set.
    state.setdefault("pending_set", {})[field] = value

    hex_frame = build_devicebound_frame(field, float(value))
    device_id = current_device_id
    c2d_topic = f"devices/{device_id}/messages/devicebound/"
    result = {
        "ok": True,
        "field": field,
        "value": value,
        "devicebound": bool(hex_frame),
        "note": "ESTADO_W 27B hexframes + D2C-style JSON",
    }

    if hex_frame:
        # Match boiler D2C JSON exactly: {"frame" : "HEX","deviceid":"ID"}
        payload = '{"frame" : "%s","deviceid":"%s"}' % (hex_frame, device_id)
        # Azure typically delivers C2D with system properties in the topic.
        mid = int(time.time())
        topic = (
            f"devices/{device_id}/messages/devicebound/"
            f"%24.mid=local{mid}&%24.ct=application%2Fjson&%24.ce=utf-8"
        )
        client.publish(topic, payload, qos=1)
        log(f"TX C2D {topic}: {payload[:220]}")
        result["frame"] = hex_frame
        result["frame_len"] = len(hex_frame) // 2
    else:
        state["desired_version"] = int(state.get("desired_version", 1)) + 1
        twin_patch = json.dumps({field: value, "$version": state["desired_version"]})
        twin_topic = f"$iothub/twin/PATCH/properties/desired/?$rid=set{int(time.time())}"
        client.publish(twin_topic, twin_patch, qos=0)
        log(f"TX twin desired {twin_topic}: {twin_patch}")
        result["twin_desired"] = True
        result["note"] = "no frame encoder yet for this field; sent twin desired only"

    pub(client, f"{PREFIX}/set_result", json.dumps(result), False)
    publish_state(client)


def on_connect(client, userdata, flags, reason_code, properties=None):
    rc = getattr(reason_code, "value", reason_code)
    log(f"connected rc={rc}")
    load_device_id()
    load_last_type01()
    for t in ("$dps/#", "$iothub/#", "devices/#", f"{PREFIX}/set/#"):
        client.subscribe(t, qos=1)
        log(f"subscribed {t}")
    publish_state(client)


def on_message(client, userdata, msg):
    topic = msg.topic
    try:
        body = msg.payload.decode("utf-8", errors="replace")
    except Exception:
        body = repr(msg.payload)

    if topic.startswith(f"{PREFIX}/set/"):
        log(f"SET {topic}: {body}")
        handle_set(client, topic, body)
        return

    if topic.startswith(f"{PREFIX}/"):
        return
    if topic.startswith("$dps/registrations/res/"):
        return
    if topic.startswith("$iothub/twin/res/"):
        return
    if "/messages/devicebound/" in topic:
        log(f"RX C2D echo {topic}: {body[:300]}")
        return

    log(f"RX {topic} ({len(msg.payload)}B): {body[:300]}")

    if "/PUT/iotdps-register/" in topic:
        rid = rid_from_topic(topic)
        reg_id = current_device_id
        try:
            data = json.loads(body) if body else {}
            if isinstance(data, dict) and data.get("registrationId"):
                reg_id = str(data["registrationId"])
        except Exception:
            pass
        set_device_id(reg_id)
        resp = f"$dps/registrations/res/200/?$rid={rid}"
        payload = make_assigned(reg_id)
        client.publish(resp, payload, qos=1)
        log(f"TX {resp}: {payload}")
        return

    if "/GET/iotdps-get-operationstatus/" in topic:
        rid = rid_from_topic(topic)
        resp = f"$dps/registrations/res/200/?$rid={rid}"
        client.publish(resp, make_assigned(current_device_id), qos=1)
        log(f"TX (poll) {resp}")
        return

    if "$iothub/twin/GET/" in topic:
        rid = rid_from_topic(topic)
        resp = f"$iothub/twin/res/200/?$rid={rid}"
        payload = make_twin()
        client.publish(resp, payload, qos=0)
        log(f"TX {resp}: {payload}")
        return

    if "$iothub/twin/PATCH/properties/reported/" in topic:
        rid = rid_from_topic(topic)
        client.publish(f"$iothub/twin/res/204/?$rid={rid}", "", qos=0)
        log(f"TX twin 204 ack")
        return

    if topic.startswith("devices/") and "/messages/events" in topic:
        parts = topic.split("/")
        if len(parts) >= 2 and parts[1]:
            set_device_id(parts[1])
        try:
            data = json.loads(body)
        except Exception:
            log("TELEMETRY non-json")
            return
        if isinstance(data, dict) and data.get("deviceid"):
            set_device_id(str(data["deviceid"]))
        hex_frame = data.get("frame")
        if not hex_frame:
            return
        info = decode_frame(hex_frame)
        log(f"DECODE type={info.get('type')} values={info.get('values')}")
        publish_state(client)


def on_disconnect(client, userdata, flags, reason_code, properties=None):
    log(f"disconnected: {reason_code}")


def seed_last_type03_if_known() -> None:
    """Re-parse a recently seen type-03 so work_mode is available after restart."""
    sample = (
        "030083CCB0216B185FC001000200190064006401901388000000000001"
        "000a00000002025800030000000000050000000a00c3000000e501c200"
        "3244000200010000002d000a0001001b0ad2041a000002d002d000000000"
        "00640019010000060000000000000002d0c7a901000000ff0c"
    )
    decode_frame(sample)


def main():
    try:
        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id="dps-responder-local",
            protocol=mqtt.MQTTv311,
        )
    except Exception:
        client = mqtt.Client(client_id="dps-responder-local", protocol=mqtt.MQTTv311)

    client.will_set(f"{PREFIX}/availability", "offline", retain=True)
    client.on_connect = on_connect
    client.on_message = on_message
    client.on_disconnect = on_disconnect
    if PORT == 8883:
        client.tls_set(ca_certs=CA, cert_reqs=ssl.CERT_NONE)
        client.tls_insecure_set(True)
    load_device_id()
    seed_last_type03_if_known()
    log(f"connecting {HOST}:{PORT} device_id={current_device_id}")
    client.connect(HOST, PORT, 60)
    client.loop_forever()


if __name__ == "__main__":
    main()
