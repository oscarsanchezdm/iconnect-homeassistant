#!/usr/bin/env python3
"""TLS MQTT front proxy: log CONNECT handshake, forward to local mosquitto."""
from __future__ import annotations

import asyncio
import json
import ssl
import time
from datetime import datetime, timezone
from pathlib import Path

LISTEN_HOST = "0.0.0.0"
LISTEN_PORT = 8883
BACKEND_HOST = "127.0.0.1"
BACKEND_PORT = 8884
CERT = "/etc/mosquitto/certs/server.crt"
KEY = "/etc/mosquitto/certs/server.key"
LOG_PATH = Path("/var/log/mqtt-handshake.log")
JSON_PATH = Path("/var/lib/dps-responder/last-handshake.json")
READY_PATH = Path("/var/lib/dps-responder/handshake-ready")


def log_line(msg: str) -> None:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    try:
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception as e:
        print(f"log write failed: {e}", flush=True)


def decode_mqtt_string(buf: bytes, off: int) -> tuple[str, int]:
    if off + 2 > len(buf):
        raise ValueError("short mqtt string header")
    n = (buf[off] << 8) | buf[off + 1]
    off += 2
    if off + n > len(buf):
        raise ValueError("short mqtt string body")
    return buf[off : off + n].decode("utf-8", "replace"), off + n


def parse_connect(packet: bytes) -> dict:
    if not packet or (packet[0] >> 4) != 1:
        return {"error": "not_connect", "first_byte": packet[:1].hex() if packet else ""}
    # skip fixed header
    i = 1
    mul = 1
    remaining = 0
    while i < len(packet):
        enc = packet[i]
        i += 1
        remaining += (enc & 127) * mul
        if (enc & 128) == 0:
            break
        mul *= 128
        if mul > 128 * 128 * 128:
            return {"error": "bad_remaining_length"}
    payload = packet[i : i + remaining]
    off = 0
    protocol, off = decode_mqtt_string(payload, off)
    if off >= len(payload):
        return {"error": "short_after_protocol", "protocol": protocol}
    proto_level = payload[off]
    off += 1
    flags = payload[off]
    off += 1
    keepalive = (payload[off] << 8) | payload[off + 1]
    off += 2
    client_id, off = decode_mqtt_string(payload, off)
    out = {
        "protocol": protocol,
        "protocol_level": proto_level,
        "connect_flags": flags,
        "keepalive": keepalive,
        "client_id": client_id,
        "has_username": bool(flags & 0x80),
        "has_password": bool(flags & 0x40),
        "clean_session": bool(flags & 0x02),
    }
    # Will
    if flags & 0x04:
        will_topic, off = decode_mqtt_string(payload, off)
        will_msg, off = decode_mqtt_string(payload, off)
        out["will_topic"] = will_topic
        out["will_message_len"] = len(will_msg)
    if flags & 0x80:
        username, off = decode_mqtt_string(payload, off)
        out["username"] = username
    if flags & 0x40:
        password, off = decode_mqtt_string(payload, off)
        out["password"] = password
        out["password_len"] = len(password)
        out["password_prefix"] = password[:24]
    return out


async def read_mqtt_packet(reader: asyncio.StreamReader) -> bytes:
    first = await reader.readexactly(1)
    remaining = 0
    mul = 1
    rl_bytes = bytearray()
    while True:
        b = await reader.readexactly(1)
        rl_bytes.append(b[0])
        remaining += (b[0] & 127) * mul
        if (b[0] & 128) == 0:
            break
        mul *= 128
        if mul > 128 ** 3:
            raise ValueError("remaining length too large")
    body = await reader.readexactly(remaining) if remaining else b""
    return first + bytes(rl_bytes) + body


async def pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, label: str) -> None:
    try:
        while True:
            data = await reader.read(65536)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except Exception:
        pass
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass


async def handle(client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter) -> None:
    peer = client_writer.get_extra_info("peername")
    peer_s = f"{peer[0]}:{peer[1]}" if peer else "unknown"
    backend_reader = backend_writer = None
    try:
        backend_reader, backend_writer = await asyncio.open_connection(BACKEND_HOST, BACKEND_PORT)
        packet = await asyncio.wait_for(read_mqtt_packet(client_reader), timeout=20)
        info = parse_connect(packet)
        info.update(
            {
                "peer": peer_s,
                "captured_at": datetime.now(timezone.utc).isoformat(),
                "packet_len": len(packet),
                "raw_connect_hex": packet.hex(),
            }
        )
        # Capture TLS client certificate if presented
        try:
            ssl_obj = client_writer.get_extra_info("ssl_object")
            if ssl_obj is not None:
                cert_bin = ssl_obj.getpeercert(binary_form=True)
                cert_info = ssl_obj.getpeercert()
                info["client_cert_present"] = bool(cert_bin)
                if cert_bin:
                    import pathlib
                    cert_path = Path("/var/lib/dps-responder/last-client.crt.der")
                    cert_path.write_bytes(cert_bin)
                    cert_path.chmod(0o600)
                    info["client_cert_der_path"] = str(cert_path)
                    info["client_cert_subject"] = cert_info.get("subject") if cert_info else None
                    # also PEM
                    import base64
                    pem = b"-----BEGIN CERTIFICATE-----\n" + base64.encodebytes(cert_bin) + b"-----END CERTIFICATE-----\n"
                    pem_path = Path("/var/lib/dps-responder/last-client.crt.pem")
                    pem_path.write_bytes(pem)
                    pem_path.chmod(0o600)
                    info["client_cert_pem_path"] = str(pem_path)
                else:
                    info["client_cert_present"] = False
        except Exception as e:
            info["client_cert_error"] = f"{type(e).__name__}: {e}"
        # Persist full handshake JSON (needed for local IoT compatibility)
        JSON_PATH.write_text(json.dumps(info, indent=2), encoding="utf-8")
        JSON_PATH.chmod(0o600)
        safe = {
            k: info.get(k)
            for k in (
                "peer",
                "captured_at",
                "client_id",
                "username",
                "has_password",
                "password_len",
                "password_prefix",
                "protocol",
                "protocol_level",
                "keepalive",
                "clean_session",
            )
        }
        log_line(f"CONNECT from {peer_s} {json.dumps(safe, ensure_ascii=False)}")
        if info.get("client_id") or info.get("username"):
            log_line("BOILER_HANDSHAKE_CAPTURED")
        backend_writer.write(packet)
        await backend_writer.drain()
        await asyncio.gather(
            pipe(client_reader, backend_writer, "c2b"),
            pipe(backend_reader, client_writer, "b2c"),
        )
    except Exception as e:
        log_line(f"session error peer={peer_s}: {type(e).__name__}: {e}")
    finally:
        for w in (client_writer, backend_writer):
            if w is None:
                continue
            try:
                w.close()
                await w.wait_closed()
            except Exception:
                pass


async def main() -> None:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    # Match the Azure IoT Hub handshake captured from Domusa ESP modules.
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    ctx.set_ciphers("ECDHE-RSA-AES128-GCM-SHA256")
    ctx.load_cert_chain(CERT, KEY)
    # Default: no client certificate required. The boiler accepts a local
    # self-signed server cert. Optional mTLS: create the flag file and place
    # a CA PEM at /opt/mqtt-handshake-logger/client-ca.pem
    cert_auth_flag = Path("/var/lib/dps-responder/require-client-cert")
    ca_file = Path("/opt/mqtt-handshake-logger/client-ca.pem")
    if cert_auth_flag.exists() and ca_file.exists():
        ctx.load_verify_locations(cafile=str(ca_file))
        if hasattr(ssl, "VERIFY_X509_PARTIAL_CHAIN"):
            ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        ctx.verify_mode = ssl.CERT_REQUIRED
        log_line(f"TLS client-cert validation enabled ({ca_file})")
    else:
        ctx.verify_mode = ssl.CERT_NONE
        log_line("TLS client-cert validation disabled (anonymous TLS)")
    server = await asyncio.start_server(handle, LISTEN_HOST, LISTEN_PORT, ssl=ctx)
    READY_PATH.write_text(f"ready {datetime.now().isoformat()}\n", encoding="utf-8")
    log_line(f"handshake logger listening on {LISTEN_HOST}:{LISTEN_PORT} -> {BACKEND_HOST}:{BACKEND_PORT}")
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
