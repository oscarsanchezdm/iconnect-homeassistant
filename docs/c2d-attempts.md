# Local C2D write attempts (negative results)

Catalogue of **cloud-to-device** formats tried against a Domusa iConnect ESP module on a local Azure IoT Hub / DPS shim, plus **what we measured on the wire** from real Azure sessions.

**Outcome of every local probe below:** the boiler usually **PUBACKs** MQTT QoS 1 (message accepted on the wire), but **telemetry does not change** (`modofunccaldera` / `work_mode`, setpoints, etc.). Direct methods typically return **`-1`**. Twin desired patches do not apply either.

Until we capture a real Azure C2D in cleartext (UART / firmware / client key), these are documented so we do not repeat blind probes.

Device id on the wire is the Azure `registrationId` (certificate CN). Below it is written as `<deviceId>` (lab example length **18** chars).

---

## Device-to-cloud (D2C) — known good reference

Telemetry from the ESP is **clear** on the local shim (and was observed the same way toward Azure). Use this as the ground-truth wrapper when guessing C2D.

### Topic

```text
devices/<deviceId>/messages/events/
```

- Trailing `/`, **no** property bag (`$mid` / `$ct` / …) in captures.
- QoS **1**, retain **0**.

### Payload (exact JSON spacing)

```json
{"frame" : "<HEX>","deviceid":"<deviceId>"}
```

Observed quirks (stable across frames):

| Detail | Value |
|--------|--------|
| Key order | `frame` then `deviceid` |
| Spacing | **space before and after** `:` after `"frame"`; **no** space after `,` before `"deviceid"` |
| Hex | contiguous, typically **uppercase**, no `0x` / spaces |
| `deviceid` | same string as MQTT client id / cert CN |

Lab examples (real publishes):

```text
# ESTADO_R (254 B JSON)
devices/…/messages/events/
{"frame" : "0100XXXXXXXXXXXX08E2022602580000000000ffff02a102a90000000005dc0000000000000000077c00010014000000000000010018760104b00000000000000000003d000000024000000000000000000001f4a40100000bcc0000491814ffffffffffffffffff","deviceid":"<deviceId>"}

# CONTADORES_R (102 B JSON)
{"frame" : "0600XXXXXXXXXXXX08E2059a000c0574001a0027000000a100020000","deviceid":"<deviceId>"}
```

### Observed MQTT payload sizes (JSON body only)

| `tipo` (byte 0) | Name | Approx. JSON body length |
|-----------------|------|--------------------------|
| `0x01` | ESTADO_R (live state) | **254 B** |
| `0x03` | CONFIG_R | **272 B** |
| `0x06` | CONTADORES_R | **102 B** |

Frame lengths vary by model/family; the JSON wrapper above is constant. Byte maps for family 1: [`frames.md`](frames.md).

### Relation to C2D

We mirrored this exact D2C JSON (spaced `"frame" :`) on **devicebound** with a 27-byte `ESTADO_W` hex — PUBACK, **no apply**. So C2D is **not** simply “same wrapper, opposite direction,” or else the W frame / property bag / signing still differs.

---

## Network capture (real Azure C2D) — sizes only

Source: PCAP of a live cloud session while the app issued heating **manual → program → manual → off** (`/tmp/domusa-cloud-handshake.pcap` on the lab host). Traffic is **TLS-encrypted**; only record lengths and handshake metadata are usable.

### TLS / handshake facts

| Item | Value |
|------|--------|
| Protocol | TLS **1.2** |
| Cipher | `0xc02f` = `ECDHE-RSA-AES128-GCM-SHA256` |
| Client cert | Required by Azure; ESP sends leaf `O=DOMUSA_TEKNIK, CN=<deviceId>` + intermediate `CN=iConnectSigner` |
| Cleartext | **Not** recovered (AES-GCM; no client private key) |

AES-GCM TLS record overhead ≈ **24 bytes** (8 IV + 16 auth tag). Therefore:

```text
MQTT plaintext length ≈ TLS record length − 24
```

(TCP segment length is a few bytes larger still; use **TLS Application Data length**, not TCP payload.)

### Observed C2D sizes (hub → boiler)

| App action (approx.) | TCP ≈ | TLS record length | MQTT plaintext (TLS − 24) |
|----------------------|-------|-------------------|---------------------------|
| Manual / program / manual style | 192 | **187** | **163 bytes** |
| Boiler **off** (~08:20:32 lab time) | 136 | **131** | **107 bytes** |

So the backend sends **variable-length** MQTT PUBLISHes, not a fixed raw 27-byte `ESTADO_W` alone for every command.

### MQTT size budget (QoS 1 PUBLISH)

```text
total = 1 (fixed header) + 1 (remaining-length byte, if rem < 128)
      + 2 (topic length) + len(topic) + 2 (packet id) + len(payload)
```

For an 18-char `<deviceId>`:

| Topic | `len(topic)` |
|-------|--------------|
| `devices/<deviceId>/messages/devicebound/` (bare) | **48** |
| …`/%24.mid=<24 hex chars>` | **80** |
| …`/$.mid=<24 hex>` | **78** |
| …`/?%24.mid=<24 hex>` | **81** |
| …`/?$.mid=<24 hex>` | **79** |

### Hypotheses that **exactly match 107 bytes**

Two independent reconstructions hit **107** (same size as the captured “off” command). Both were sent locally → **PUBACK, no apply**.

| # | Topic | Payload | Notes |
|---|-------|---------|--------|
| H1 | bare `…/devicebound/` (48) | `{"modofunccaldera":0,"deviceid":"<deviceId>"}` (**53** B) | Matches REST-shaped patch + `deviceid`; no property bag |
| H2 | `…/%24.mid=<24 hex>` (80) | `{"modofunccaldera":0}` (**21** B) | 24-char mid looks like Mongo ObjectId; Azure often sets `$mid` |

Other mid spellings (`$.mid`, `?%24.mid`, …) yield **105–108** — close to capture but not identical to 107.

### Hypotheses that **exactly match 163 bytes**

| # | Topic | Payload | Notes |
|---|-------|---------|--------|
| H3 | `…/%24.mid=00` (short mid) | compact `{"frame":"<54 hex chars>","deviceid":"<deviceId>"}` | Full official 27-byte `ESTADO_W` as hex; size-tuned with short `$mid` |

Sent locally → **PUBACK, no apply**. So **matching the Azure ciphertext length is not enough**; content and/or other MQTT properties still differ, or firmware rejects our frame semantics.

### What the sizes imply

1. **Not always a naked 27-byte binary** — 107 and 163 are both far larger than 27.
2. **Variable bodies** — “off” vs mode/program commands differ by ~56 bytes → different JSON / wrapper / property bag.
3. **Size oracle is useful but incomplete** — several topic+body pairs can share the same length; only cleartext (or a controlled length-oracle matrix against live Azure) can disambiguate H1 vs H2 and the 163-byte wrapper.
4. D2C format is fully known (section above); mirroring that wrapper on C2D did not apply.

### Still useful next capture (if cloud is briefly available)

Send REST patches of **known JSON lengths** while capturing TLS record sizes. If MQTT size tracks `len(JSON)` 1:1 (plus a fixed topic overhead), you can solve for topic length and rule out H1 vs H2 without decrypting.

---

## Channels exercised

| Channel | Topic pattern | Result |
|---------|---------------|--------|
| C2D devicebound | `devices/<deviceId>/messages/devicebound/…` | PUBACK; **no apply** |
| Direct methods | `$iothub/methods/POST/<name>/?$rid=…` | Response **`-1`**; **no apply** |
| Twin desired | `$iothub/twin/PATCH/properties/desired/?$rid=…` | **no apply** |
| Twin GET response seeding | `$iothub/twin/res/200/?$rid=…` with desired `modofunccaldera` | **no apply** (module asks twin; does not honour our desired as a write) |

Subscribes observed on the boiler (so it *listens*):

- `devices/<deviceId>/messages/devicebound/#`
- `$iothub/twin/res/#`
- `$iothub/twin/PATCH/properties/desired/#`
- `$iothub/methods/POST/#`

---

## C2D topic property-bag variants

All under `devices/<deviceId>/messages/devicebound/` unless noted. QoS **1**.

| Variant | Suffix / property bag | MQTT total (partial `{"modofunccaldera":2}`) |
|---------|------------------------|-----------------------------------------------|
| Bare | *(empty — trailing `/` only)* | depends on payload |
| Content-type | `%24.ct=application%2Fjson` | — |
| Content-type + encoding | `%24.ct=application%2Fjson&%24.ce=utf-8` | — |
| Message id (URL-encoded `$`) | `%24.mid=<id>` | **107** with 24-hex mid + 21 B body |
| Message id (literal `$`) | `$.mid=<id>` | **105** (24-hex) |
| Query-style mid | `?%24.mid=<id>` / `?$.mid=<id>` | **108** / **106** |
| Mid + ct + ce | `%24.mid=<id>&%24.ct=…&%24.ce=…` | — |
| `$to` + mid | `%24.to=%2Fdevices%2F…%2Fdevicebound&%24.mid=<id>` | — |

`<id>` tried as: short (`00`, `probe1`, `local<unix>`), zero-padded 24 hex, and Mongo-style 24-hex ObjectIds.

Exact **107-byte** reconstructions (H1, H2) and **163-byte** (H3): PUBACK, **no apply**.

---

## C2D payload variants (devicebound)

Targeting typically `modofunccaldera` / winter↔off, or a heating setpoint nudge, so a change would show on the next `ESTADO_R` (`tipo=0x01`).

### A. Hex / binary `ESTADO_W` (27 bytes, `tipo=0x02`)

Built from last `ESTADO_R` seed + desired mode (official plantilla layout).

| Name | Body |
|------|------|
| D2C-style spaced JSON | `{"frame" : "<hex>","deviceid":"<deviceId>"}` |
| Compact JSON | `{"frame":"<hex>","deviceid":"<deviceId>"}` |
| Uppercase hex | same with `FRAME` hex uppercased |
| Frame only | `{"frame":"<hex>"}` |
| Camel `deviceId` | `{"frame":"<hex>","deviceId":"<deviceId>"}` |
| Hex string only | raw `"<hex>"` as MQTT payload |
| Hex with spaces | `"02 02 26 …"` |
| Base64 in JSON | `{"frame":"<b64>","deviceid":"…"}` |
| Base64 raw | MQTT payload = base64 string |
| Byte array JSON | `{"frame":[2,2,38,…],"deviceid":"…"}` |
| Raw binary | MQTT payload = 27 raw bytes |
| Heat nudge frame | same wrappers with `tempconsignacd` forced to 64.0 °C |
| Zeros frame | 27-byte W with only `tipo=0x02` and `modofunccaldera=0` |
| Tiny frame | `0200` or 17-byte truncated W |
| Full-bits vs reduced byte12 | alternate seeding of manual/comfort bits on byte 12 |

### B. Partial JSON (API-shaped, no hex)

| Name | Body |
|------|------|
| Single field | `{"modofunccaldera":0}` or `2` |
| With device id | `{"modofunccaldera":2,"deviceid":"<deviceId>"}` ← size-match H1 |
| With tipo | `{"tipo":2,"modofunccaldera":0}` |
| Nested wrappers | `{"frame":{…}}`, `{"data":{…}}`, `{"estado":{…}}` (± spaces) |
| Full Estado_W object | JSON of plantilla fields (temps, manuals, eco/plus, `E_cManProg*`, …) |
| Full W + deviceid | same + `"deviceid"` |
| Guessed EN/ES property names | various (no effect) |

### C. Direct methods (`$iothub/methods/POST/…`)

Payloads: partial JSON and/or spaced frame JSON. Names tried include:

`setEstado`, `SetEstado`, `estado`, `sendFrameW`, `setTempManual`, `write`

→ responses **`-1`**, no state change.

### D. Twin

- `PATCH` desired with `modofunccaldera` and/or full W-shaped object + `$version`
- Seeding desired mode inside twin `GET` **200** response

→ no apply.

---

## Transport notes

- Probes were run both **before** and **after** enabling local mTLS (Domusa client cert validation). Failure mode was the same: accept MQTT, ignore semantics.
- Local stack: TLS front `:8883` → Mosquitto `:8884` → `dps-responder`; C2D published into the broker so the connected boiler receives it.
- Matching Azure **TLS record length** locally is optional; the ESP MQTT parser should not care, but size-matched probes still failed.
- D2C (events) is the opposite direction of C2D (devicebound); both use Azure IoT Hub MQTT topic conventions.

---

## Still missing (blocker)

1. Exact Azure C2D **cleartext** (topic property bag + body) for a known command.  
2. Whether firmware expects extra wrapping, signing, sequence, or non-JSON framing beyond the plantilla.  
3. Client private key / firmware dump to decrypt live cloud C2D or emulate the device.

---

## References

- Lab notes from local MQTT shim probing (Lab, Dec 2025–2026).  
- Azure C2D **sizes** from TLS PCAP of real cloud sessions (contents encrypted).  
- Frame field layout: [`frames.md`](frames.md) (from iConnect APK `@domusa/hexframes`).

---

# Intents d’escriptura C2D local *(català)*

## D2C (telemetria) — format conegut

```text
Topic:   devices/<deviceId>/messages/events/
Payload: {"frame" : "<HEX>","deviceid":"<deviceId>"}
```

Espais al voltant de `:` després de `"frame"`; hex en majúscules; QoS 1; sense property bag. Mides típiques del JSON: **254 B** (`01`), **272 B** (`03`), **102 B** (`06`). Aquest mateix embolcall enviat a `devicebound` **no** aplica.

## Captura de xarxa (Azure real)

Sessió TLS 1.2 / `AES128-GCM`: plaintext MQTT ≈ longitud del record TLS − **24**. Ordres capturades:

| Acció | MQTT útil |
|-------|-----------|
| Manual / programa (típic) | **163 B** |
| Apagat | **107 B** |

Dues hipòtesis encaixen **exactament** amb 107 B (topic bare + JSON amb `deviceid`, o `$mid` de 24 hex + JSON curt). La de 163 B encaixa amb `{"frame":"…27B…","deviceid":"…"}` i un `$mid` curt. Totes enviades en local → **PUBACK, sense aplicació**.

Conclusió: casar la **mida** del C2D d’Azure **no basta**; cal el plaintext (UART / firmware / clau) o un oracle de mides més fi contra el núvol.

## Proves locals

Hem provat embolcalls **devicebound** (JSON amb `frame` hex, JSON parcial, binari, base64, arrays), **property bags** (`$mid` / `$ct` / `$ce` / `$to`), **direct methods** (`-1`) i **twin desired**. Detall: secció anglesa més amunt.
