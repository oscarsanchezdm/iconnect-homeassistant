# Domusa iConnect binary frames (family 1)

Byte layout for **familia 1** (e.g. BioClass iC), from Domusa’s `@domusa/hexframes` plantillas in the iConnect app, plus notes from our local decoder.

Frames travel as hex inside MQTT JSON, typically:

```json
{"frame" : "<hex>","deviceid":"<registrationId>"}
```

Endianness for multi-byte integers is **big-endian**. Bit `0` is the least-significant bit of the byte.

## Encoding cheat-sheet

| Schema | Meaning |
|--------|---------|
| `UInt` / `UFixed` | Unsigned integer |
| `Fixed` | Signed integer (two’s complement) |
| `decimal: 1` | Physical value = raw ÷ 10 (e.g. °C) |
| `decimal: 3` | Physical value = raw ÷ 1000 (e.g. bar) |
| `offset: 10` | Physical value = (raw ÷ 10) + 10 |
| `Bit` | Boolean flag in a byte |
| `negated: true` | Logical value = NOT bit |
| Sentinel `0x00` / `0xFF` / `-255` | Often “unset” for setpoints |

---

## Frame types we see on the wire

| `tipo` (byte 0) | Name | Direction | Typical use |
|-----------------|------|-----------|-------------|
| `0x01` | **ESTADO_R** | Boiler → cloud | Live state (temperatures, modes, demands…) |
| `0x02` | **ESTADO_W** | Cloud → boiler | Write / command (27 bytes) |
| `0x03` | **CONFIG_R** | Boiler → cloud | Capabilities / config snapshot |
| `0x06` | **CONTADORES_R** | Boiler → cloud | Counters (burner hours, pellets…) |

---

## ESTADO_R (`tipo = 0x01`) — read state

Large status frame (well over 100 bytes on this line). Header + fields used by HA / the app:

### Header

| Offset | Size | Field | Values / notes |
|--------|------|-------|----------------|
| 0 | 1 | `tipo` | Always `0x01` |
| 1 | 5 | `idcaldera` | Boiler id (packed) |
| 6 | 4 | `unixtime` | Cloud/boiler timestamp ( Domusa often refreshes ~20 min) |
| 9 | 1 | *(seq / misc in some dumps)* | Local decoder treats byte 9 as sequence |

### Temperatures & setpoints

| Offset | Size | Field | Scale | Possible / typical values |
|--------|------|-------|-------|---------------------------|
| 10 | 2 | `tempconsignacd` | ÷10 °C | Flow heating setpoint; `0` → unset (−255) |
| 12 | 2 | `tempconsignaacs` | ÷10 °C | DHW flow setpoint; `0` → unset |
| 14 | 2 | `tempconsignacm1` | ÷10 °C | Mixed circuit 1 flow SP |
| 16 | 2 | `tempconsignacm2` | ÷10 °C | Mixed circuit 2 flow SP |
| 18 | 1 | `tempambienteconsignacd` | ÷10 + 10 °C | Room SP zone CD; `0xFF` → unset |
| 19 | 1 | `tempambienteconsignacm1` | ÷10 + 10 °C | Room SP CM1; `0xFF` → unset |
| 20 | 1 | `tempambienteconsignacm2` | ÷10 + 10 °C | Room SP CM2; `0xFF` → unset |
| 21 | 2 | `temprealcd` | ÷10 °C | Actual boiler / CD flow temp |
| 23 | 2 | `temprealacs` | ÷10 °C | Actual DHW temp |
| 25 | 2 | `tempsondacm1` | ÷10 °C | CM1 probe |
| 27 | 2 | `tempsondacm2` | ÷10 °C | CM2 probe |
| 29 | 2 | `tempambientecd` | signed ÷10 °C | Room temp CD; ~150 / out-of-range = no ambient sensor (thermostat contact) |
| 31 | 2 | `tempambientecm1` | signed ÷10 °C | Room temp CM1 |
| 33 | 2 | `tempambientecm2` | signed ÷10 °C | Room temp CM2 |
| 35 | 2 | `tempsondaexterior` | signed ÷10 °C | Outdoor probe (`Sext`); `0` may mean no reading |
| 37 | 2 | `tempsondabt` | ÷10 °C | Buffer tank probe |
| 39 | 2 | `presionagua` | ÷1000 bar | System water pressure |
| 41 | 2 | `luxesfotocelula` | raw | Photocell lux |
| 43 | 2 | `estadocontrol` | raw | Control state code |
| 45 | 2 | `error` | raw | Alarm / error code (`E-xx` via model catalog) |
| 47 | 2 | `warning` | raw | Warning code |
| 49 | 2 | `tempconsignacdactiva` | ÷10 °C | Active heating flow setpoint |

### Status bits (bytes 51–54, 72, …)

| Byte | Bit | Field | Meaning when true (unless noted) |
|------|-----|-------|----------------------------------|
| 51 | 0 | `calderaon` | **Negated in plantilla**: bit 0 = off → logical “boiler on” = NOT bit |
| 51 | 1 | `termostatoambientecd` | Ambient thermostat contact CD |
| 51 | 2–3 | `termostatoambientecm1/2` | Contacts CM1/CM2 |
| 51 | 4 | `bombaacs` | DHW pump |
| 51 | 5 | `bombacd` | CD pump |
| 51 | 6–7 | `bombacm1/2` | Mixed pumps |
| 52 | 0 | `bombabt` | Buffer pump |
| 52 | 1 | `aspiradorcvs` | CVS aspirator |
| 52 | 2 | `antihielo` | Frost protection |
| 52 | 3 | `demandacalefaccioncd` | Heating demand CD |
| 52 | 4 | `demandaacs` | DHW demand |
| 52 | 5–6 | `demandacalefaccioncm1/2` | Heating demand CM1/CM2 |
| 52 | 7 | `demandabt` | Buffer demand |
| 53 | 0 | `demandaquemador` | Burner demand |
| 53 | 1 | `resetalarmas` | Alarm reset (write-oriented; also appears on R) |
| 53 | 2 | `modomanualcd` | **1 = Manual**, **0 = Program** (zone CD) |
| 53 | 3–4 | `modomanualcm1/2` | Manual CM1/CM2 |
| 53 | 5 | `modoconfortcd` | **Program** Comfort (**1**) / Reduced (**0**) for CD |
| 53 | 6–7 | `modoconfortcm1/2` | Program Comfort CM1/CM2 |
| 54 | 0 | `modomanualconfortcd` | **Manual/MMP** Comfort (**1**) / Reduced (**0**) for CD |
| 54 | 1–2 | `modomanualconfortcm1/2` | Manual Comfort CM1/CM2 |
| 54 | 3 | `modomanualacs` | DHW Manual (**1**) / Program (**0**) |
| 54 | 4–6 | `modomanualcaldera/cvs/reciracs` | Other manual flags |
| 54 | 7 | `m_estadoacs` | ACS state flag |
| 72 | 6 | `m_ecodx` | DHW **Eco** |
| 72 | 7 | `m_plusdx` | DHW **Plus** |

**Comfort vs Reduced (heating):**

| UI | In **Program** (no MMP) | In **Manual** or **MMP** |
|----|-------------------------|---------------------------|
| Comfort | `modoconfortcd = 1` | `modomanualconfortcd = 1` |
| Reduced | `modoconfortcd = 0` | `modomanualconfortcd = 0` |

`modoconfort*` is **not** present on ESTADO_W (schedule-driven on read). Leaving Program without seeding Manual can leave `modomanualconfort*` stale.

**DHW Eco / Plus / Off (familia 1):**

| Mode | `m_ecodx` | `m_plusdx` | App / HA |
|------|-----------|------------|----------|
| Off | 0 | 0 | Off |
| Eco | 1 | 0 | Eco |
| Plus | 0 | 1 | Plus |

### Operating mode & MMP

| Offset | Size | Field | Values |
|--------|------|-------|--------|
| 90 | 1 | `modofunccaldera` | `0` Off · `1` Heating only · `2` Winter · `3` Summer (DHW) |
| 95 | 3 | `E_cManProg` | MMP countdown (seconds-ish). **`16777215` (`0xFFFFFF`) = idle** (no temporary override) |
| 98 | 3 | `E_cManProg1` | MMP CM1 |
| 101 | 3 | `E_cManProg2` | MMP CM2 |

### Other useful fields

| Offset | Size | Field | Notes |
|--------|------|-------|-------|
| 55 | 1 | `m_freq` | Frequency mode flag |
| 56 | 2 | `e_freq` | Frequency-related |
| 68 | 2 | `luxllamaquemador` | Flame lux |
| 82 | 2 | `contadorkgpelletsconsumido` | Pellets since ash empty (raw units) |
| 91 | 4 | `E_ckilosABS` | Absolute pellet kg counter |

*(Many more plantilla fields exist at 58–89, 84–88, etc. — pellet/combustion internals; listed in the app plantilla if needed.)*

---

## ESTADO_W (`tipo = 0x02`) — write (27 bytes)

Official write frame used by `setTempManual` / `setTempMMP` / `setModoPrograma` (after REST→C2D). **No CRC.**

| Offset | Size | Field | Notes |
|--------|------|-------|-------|
| 0 | 1 | `tipo` | Always `0x02` |
| 1 | 2 | `tempconsignacd` | ÷10 °C; `0` → unset |
| 3 | 2 | `tempconsignaacs` | ÷10 °C |
| 5 | 2 | `tempconsignacm1` | ÷10 °C |
| 7 | 2 | `tempconsignacm2` | ÷10 °C |
| 9 | 1 | `tempambienteconsignacd` | ÷10 + 10 °C; `0xFF` unset |
| 10 | 1 | `tempambienteconsignacm1` | idem |
| 11 | 1 | `tempambienteconsignacm2` | idem |
| 12 | bit1 | `resetalarmas` | |
| 12 | bit2 | `modomanualcd` | Manual CD |
| 12 | bit3–4 | `modomanualcm1/2` | |
| 12 | bit5 | `modomanualconfortcd` | Manual Comfort CD |
| 12 | bit6–7 | `modomanualconfortcm1/2` | |
| 13 | 1 | `m_freq` | |
| 14 | 2 | `e_freq` | |
| 16 | 1 | `modofunccaldera` | 0 / 1 / 2 / 3 (same as R) |
| 17 | bit0 | `modomanualacs` | |
| 17 | bit1–3 | `modomanualcaldera/cvs/reciracs` | |
| 17 | bit4 | `m_ecodx` | Eco |
| 17 | bit5 | `m_plusdx` | Plus |
| 18 | 3 | `E_cManProg` | MMP CD (`0xFFFFFF` idle) |
| 21 | 3 | `E_cManProg1` | |
| 24 | 3 | `E_cManProg2` | |

There is **no** `modoconfortcd` on W — program Comfort/Reduced is not written here as that bit.

---

## CONFIG_R (`tipo = 0x03`) — partial (decoder)

Not the full plantilla; fields our local stack uses:

| Offset | Field | Notes |
|--------|-------|-------|
| 0 | `tipo` | `0x03` |
| 10 | capability bits | e.g. ACS / mixed circuits |
| 11–12 | `modelocaldera` | Model code |
| 76–77 | `e_ceni` | Ash threshold (for ash %) |
| 107 | `familia` | Frame family (`1` = this map) |

---

## CONTADORES_R (`tipo = 0x06`) — partial (decoder)

| Offset | Size | Field | Scale |
|--------|------|-------|-------|
| 0 | 1 | `tipo` | `0x06` |
| 10 | 2 | `contquemador` / burner hours | raw hours |
| 12 | 2 | `contkilos` | ×10 → kg pellets (decoder) |
| 14 | 2 | ignitions (if present) | raw |

---

## Cloud JSON ↔ bits (API)

The mobile app rarely sends raw frames; it sends REST patches. Mapping used by HA:

| App / API intent | REST helper | Bits / fields touched |
|------------------|-------------|------------------------|
| Program ↔ Manual (heating) | `setModoPrograma` | `modomanualcd` (W @12 bit2) |
| Comfort ↔ Reduced (manual) | `setTempManual` + `modoConfort` | `modomanualconfortcd` |
| Comfort ↔ Reduced (while Program) | `setTempMMP` | `modomanualconfortcd` + `E_cManProg` |
| Eco / Plus (DHW) | `setTempManual` + `modoEcoPlus` | `m_ecodx` / `m_plusdx` |
| Off / Winter / Summer / Heat-only | `setEstado` `{modofunccaldera}` | byte 16 on W / 90 on R |

---

## References

- Source: iConnect APK `@domusa/hexframes` → `PLANTILLA_ESTADO_R` / `PLANTILLA_ESTADO_W` (familia 1).
- Local decode/encode: [`local-mqtt-stack/opt/dps-responder/responder.py`](../local-mqtt-stack/opt/dps-responder/responder.py).
- HA climate mapping: [`custom_components/iconnect/climate.py`](../custom_components/iconnect/climate.py).

Corrections and captures from other families welcome via GitHub issues.

---

# Frames binaris Domusa iConnect (família 1) *(català)*

Mapa de bytes per a **familia 1** (p.ex. BioClass iC), a partir de les plantilles `@domusa/hexframes` de l’app i del decoder local.

## Tipus

| `tipo` | Nom | Ús |
|--------|-----|-----|
| `0x01` | ESTADO_R | Estat en viu (caldera → núvol) |
| `0x02` | ESTADO_W | Ordre (27 B, núvol → caldera) |
| `0x03` | CONFIG_R | Config / capacitats |
| `0x06` | CONTADORES_R | Comptadors |

## Modes que més es confonen

| UI | Programa (sense MMP) | Manual / MMP |
|----|----------------------|--------------|
| **Confort** | `modoconfortcd = 1` (@53 bit5) | `modomanualconfortcd = 1` (@54 bit0) |
| **Reduït** | `modoconfortcd = 0` | `modomanualconfortcd = 0` |
| **Programa** | `modomanualcd = 0` | — |
| **Manual** | — | `modomanualcd = 1` |
| **MMP idle** | `E_cManProg = 16777215` | |

ACS: `m_ecodx` / `m_plusdx` (@72 bits 6/7 a R; @17 bits 4/5 a W) → Eco / Plus.

`modofunccaldera`: `0` Apagat · `1` Només calefacció · `2` Hivern · `3` Estiu.

Detall complet d’offsets: secció anglesa més amunt.
