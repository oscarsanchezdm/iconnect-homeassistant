# Domusa iConnect binary frames (family 1)

Byte layout for **familia 1** (e.g. BioClass iC), from Domusa’s `@domusa/hexframes` plantillas in the iConnect app.

Frames travel as hex inside MQTT JSON. **D2C** (boiler → hub) is observed exactly as:

```json
{"frame" : "<HEX>","deviceid":"<registrationId>"}
```

Topic: `devices/<registrationId>/messages/events/` (QoS 1, no property bag). Full D2C notes and C2D size probes: [`c2d-attempts.md`](c2d-attempts.md).

Endianness for multi-byte integers is **big-endian**. Bit `0` is the least-significant bit of the byte.

Where the plantilla only gives a cryptic name and no clear UI meaning, the **Meaning** column says **unknown**.

## Encoding cheat-sheet

| Schema | Meaning |
|--------|---------|
| `UInt` / `UFixed` | Unsigned integer |
| `Fixed` | Signed integer (two’s complement) |
| `decimal: 1` | Physical value = raw ÷ 10 (e.g. °C) |
| `decimal: 3` | Physical value = raw ÷ 1000 (e.g. bar) |
| `offset: 10` | Physical value = (raw ÷ 10) + 10 |
| `Bit` | Boolean flag in a byte |
| `BitsString` | Multi-bit / packed switch string |
| `negated: true` | Logical value = NOT bit |
| Sentinel `0x00` / `0xFF` / `-255` | Often “unset” for setpoints |

---

## Frame types

| `tipo` (byte 0) | Name | Direction | Typical use |
|-----------------|------|-----------|-------------|
| `0x01` | **ESTADO_R** | Boiler → cloud | Live state |
| `0x02` | **ESTADO_W** | Cloud → boiler | Write / command (27 bytes) |

---

## ESTADO_R (`tipo = 0x01`) — complete plantilla

### Multi-byte / numeric fields (by offset)

| Offset | Size | Field | Encode | Meaning / values |
|--------|------|-------|--------|------------------|
| 0 | 1 | `tipo` | UInt | Always `0x01` |
| 1 | 5 | `idcaldera` | UInt | Boiler id (packed) |
| 6 | 4 | `unixtime` | UInt | Timestamp |
| 10 | 2 | `tempconsignacd` | UFixed ÷10 °C; `0`→−255 | Heating flow setpoint (CD) |
| 12 | 2 | `tempconsignaacs` | UFixed ÷10 °C; `0`→−255 | DHW flow setpoint |
| 14 | 2 | `tempconsignacm1` | UFixed ÷10 °C; `0`→−255 | Mixed circuit 1 flow setpoint |
| 16 | 2 | `tempconsignacm2` | UFixed ÷10 °C; `0`→−255 | Mixed circuit 2 flow setpoint |
| 18 | 1 | `tempambienteconsignacd` | UFixed ÷10 +10 °C; `0xFF`→−255 | Room setpoint CD |
| 19 | 1 | `tempambienteconsignacm1` | UFixed ÷10 +10 °C; `0xFF`→−255 | Room setpoint CM1 |
| 20 | 1 | `tempambienteconsignacm2` | UFixed ÷10 +10 °C; `0xFF`→−255 | Room setpoint CM2 |
| 21 | 2 | `temprealcd` | UFixed ÷10 °C | Actual CD / boiler flow temperature |
| 23 | 2 | `temprealacs` | UFixed ÷10 °C | Actual DHW temperature |
| 25 | 2 | `tempsondacm1` | UFixed ÷10 °C | CM1 probe temperature |
| 27 | 2 | `tempsondacm2` | UFixed ÷10 °C | CM2 probe temperature |
| 29 | 2 | `tempambientecd` | Fixed ÷10 °C | Room temperature CD (large/sentinel = no ambient sensor) |
| 31 | 2 | `tempambientecm1` | Fixed ÷10 °C | Room temperature CM1 |
| 33 | 2 | `tempambientecm2` | Fixed ÷10 °C | Room temperature CM2 |
| 35 | 2 | `tempsondaexterior` | Fixed ÷10 °C | Outdoor probe (`Sext`) |
| 37 | 2 | `tempsondabt` | UFixed ÷10 °C | Buffer tank probe |
| 39 | 2 | `presionagua` | UFixed ÷1000 bar | Water pressure |
| 41 | 2 | `luxesfotocelula` | UInt | Photocell lux |
| 43 | 2 | `estadocontrol` | UInt | Control state code (enum details **unknown**) |
| 45 | 2 | `error` | UInt | Error / alarm code |
| 47 | 2 | `warning` | UInt | Warning code |
| 49 | 2 | `tempconsignacdactiva` | UFixed ÷10 °C | Active heating flow setpoint |
| 55 | 1 | `m_freq` | UInt | **unknown** (frequency-related mode byte) |
| 56 | 2 | `e_freq` | UInt | **unknown** (frequency-related value) |
| 58 | 2 | `e_p` | UInt | **unknown** |
| 60 | 2 | `e_pmod` | UInt | **unknown** |
| 62 | 2 | `e_pv` | UInt | **unknown** |
| 64 | 2 | `e_frpm` | UInt | **unknown** (name suggests RPM-related) |
| 66 | 2 | `e_tspa` | UFixed ÷10 | **unknown** |
| 68 | 2 | `luxllamaquemador` | UInt | Burner flame lux |
| 70 | 2 | `e_switches` | BitsString | **unknown** (packed switches) |
| 74 | 2 | `e_stalago` | UFixed ÷10 | **unknown** |
| 76 | 2 | `e_stclagom1_copia` | UFixed ÷10 | **unknown** |
| 78 | 2 | `e_stclagom2_copia` | UFixed ÷10 | **unknown** |
| 80 | 2 | `contadorcombustible` | UFixed ÷1000 | Fuel counter (**unknown** unit semantics beyond name) |
| 82 | 2 | `contadorkgpelletsconsumido` | UInt | Pellets consumed since ash empty (raw) |
| 86 | 2 | `e_pob` | UInt | **unknown** |
| 88 | 2 | `e_mcal1` | UInt | **unknown** |
| 90 | 1 | `modofunccaldera` | UInt | `0` Off · `1` Heating only · `2` Winter · `3` Summer (DHW) |
| 91 | 4 | `E_ckilosABS` | UInt | Absolute pellet kg counter |
| 95 | 3 | `E_cManProg` | UInt | MMP countdown CD; **`0xFFFFFF` (16777215) = idle** |
| 98 | 3 | `E_cManProg1` | UInt | MMP CM1; `0xFFFFFF` = idle |
| 101 | 3 | `E_cManProg2` | UInt | MMP CM2; `0xFFFFFF` = idle |

Commented-out in the same plantilla (not active in familia 1 map): buffer/solar/cold setpoints at former offsets 20–28 / 42–46 — not listed as live fields.

### Bit fields (by byte, then bit)

| Byte | Bit | Field | Meaning |
|------|-----|-------|---------|
| 51 | 0 | `calderaon` | Boiler on — **negated** in plantilla (logical on = NOT bit) |
| 51 | 1 | `termostatoambientecd` | Ambient thermostat contact CD |
| 51 | 2 | `termostatoambientecm1` | Ambient thermostat contact CM1 |
| 51 | 3 | `termostatoambientecm2` | Ambient thermostat contact CM2 |
| 51 | 4 | `bombaacs` | DHW pump |
| 51 | 5 | `bombacd` | CD pump |
| 51 | 6 | `bombacm1` | CM1 pump |
| 51 | 7 | `bombacm2` | CM2 pump |
| 52 | 0 | `bombabt` | Buffer pump |
| 52 | 1 | `aspiradorcvs` | CVS aspirator |
| 52 | 2 | `antihielo` | Frost protection |
| 52 | 3 | `demandacalefaccioncd` | Heating demand CD |
| 52 | 4 | `demandaacs` | DHW demand |
| 52 | 5 | `demandacalefaccioncm1` | Heating demand CM1 |
| 52 | 6 | `demandacalefaccioncm2` | Heating demand CM2 |
| 52 | 7 | `demandabt` | Buffer demand |
| 53 | 0 | `demandaquemador` | Burner demand |
| 53 | 1 | `resetalarmas` | Alarm reset |
| 53 | 2 | `modomanualcd` | `1` Manual · `0` Program (CD) |
| 53 | 3 | `modomanualcm1` | Manual CM1 |
| 53 | 4 | `modomanualcm2` | Manual CM2 |
| 53 | 5 | `modoconfortcd` | Program Comfort (`1`) / Reduced (`0`) CD |
| 53 | 6 | `modoconfortcm1` | Program Comfort CM1 |
| 53 | 7 | `modoconfortcm2` | Program Comfort CM2 |
| 54 | 0 | `modomanualconfortcd` | Manual/MMP Comfort (`1`) / Reduced (`0`) CD |
| 54 | 1 | `modomanualconfortcm1` | Manual Comfort CM1 |
| 54 | 2 | `modomanualconfortcm2` | Manual Comfort CM2 |
| 54 | 3 | `modomanualacs` | DHW Manual (`1`) / Program (`0`) |
| 54 | 4 | `modomanualcaldera` | Manual boiler flag |
| 54 | 5 | `modomanualcvs` | Manual CVS flag |
| 54 | 6 | `modomanualreciracs` | Manual DHW recirculation |
| 54 | 7 | `m_estadoacs` | ACS state flag (**unknown** finer meaning) |
| 72 | 0 | `copia_abriendov1` | **unknown** (valve 1 opening copy?) |
| 72 | 1 | `copia_cerrandov1` | **unknown** (valve 1 closing copy?) |
| 72 | 2 | `copia_abriendov2` | **unknown** (valve 2 opening copy?) |
| 72 | 3 | `copia_cerrandov2` | **unknown** (valve 2 closing copy?) |
| 72 | 4 | `bcd` | **unknown** |
| 72 | 5 | `demandamin` | Minimum demand flag (**unknown** detail) |
| 72 | 6 | `m_ecodx` | DHW Eco |
| 72 | 7 | `m_plusdx` | DHW Plus |
| 84 | 0 | `e_axvis` | **unknown** |
| 84 | 1 | `e_lc1` | **unknown** |
| 84 | 2 | `e_lc2` | **unknown** |
| 84 | 3 | `e_lph` | **unknown** |
| 84 | 4 | `e_r` | **unknown** |
| 84 | 5 | `e_fcp_copia` | **unknown** |
| 84 | 6 | `e_raux` | **unknown** |
| 84 | 7 | `e_fcq_copia` | **unknown** |
| 85 | 0 | `onportelefono` | On via phone |
| 85 | 1 | `lcenizasactiva` | Ash level control active |
| 85 | 2 | `senalts` | **unknown** |
| 85 | 3 | `senalte` | **unknown** |
| 85 | 4 | `limpiezamanual` | Manual cleaning |
| 85 | 5 | `spider1` | **unknown** |
| 85 | 6 | `spider2` | **unknown** |
| 85 | 7 | `dp_valor` | **unknown** |

Plantilla comments mark byte 73 bits 0–7 as unused (`nothing`).

### Comfort / Reduced / Eco–Plus (summary)

| UI | In **Program** (no MMP) | In **Manual** or **MMP** |
|----|-------------------------|---------------------------|
| Comfort | `modoconfortcd = 1` | `modomanualconfortcd = 1` |
| Reduced | `modoconfortcd = 0` | `modomanualconfortcd = 0` |

| DHW | `m_ecodx` | `m_plusdx` |
|-----|-----------|------------|
| Off | 0 | 0 |
| Eco | 1 | 0 |
| Plus | 0 | 1 |

`modoconfort*` is **not** on ESTADO_W (schedule-driven on read).

---

## ESTADO_W (`tipo = 0x02`) — complete plantilla (27 bytes)

Official write frame. **No CRC.** Byte 12 bit 0 is not named in the plantilla (**unknown** / unused).

| Offset | Size / bit | Field | Encode / values |
|--------|------------|-------|-----------------|
| 0 | 1 | `tipo` | Always `0x02` |
| 1 | 2 | `tempconsignacd` | UFixed ÷10 °C; `0`→−255 |
| 3 | 2 | `tempconsignaacs` | UFixed ÷10 °C; `0`→−255 |
| 5 | 2 | `tempconsignacm1` | UFixed ÷10 °C; `0`→−255 |
| 7 | 2 | `tempconsignacm2` | UFixed ÷10 °C; `0`→−255 |
| 9 | 1 | `tempambienteconsignacd` | UFixed ÷10 +10 °C; `0xFF`→−255 |
| 10 | 1 | `tempambienteconsignacm1` | UFixed ÷10 +10 °C; `0xFF`→−255 |
| 11 | 1 | `tempambienteconsignacm2` | UFixed ÷10 +10 °C; `0xFF`→−255 |
| 12 | bit 1 | `resetalarmas` | Alarm reset |
| 12 | bit 2 | `modomanualcd` | Manual CD |
| 12 | bit 3 | `modomanualcm1` | Manual CM1 |
| 12 | bit 4 | `modomanualcm2` | Manual CM2 |
| 12 | bit 5 | `modomanualconfortcd` | Manual Comfort CD |
| 12 | bit 6 | `modomanualconfortcm1` | Manual Comfort CM1 |
| 12 | bit 7 | `modomanualconfortcm2` | Manual Comfort CM2 |
| 13 | 1 | `m_freq` | **unknown** (same name as on R) |
| 14 | 2 | `e_freq` | **unknown** (same name as on R) |
| 16 | 1 | `modofunccaldera` | `0` / `1` / `2` / `3` |
| 17 | bit 0 | `modomanualacs` | Manual DHW |
| 17 | bit 1 | `modomanualcaldera` | Manual boiler |
| 17 | bit 2 | `modomanualcvs` | Manual CVS |
| 17 | bit 3 | `modomanualreciracs` | Manual DHW recirculation |
| 17 | bit 4 | `m_ecodx` | Eco |
| 17 | bit 5 | `m_plusdx` | Plus |
| 17 | bits 6–7 | — | **unknown** (not named in plantilla) |
| 18 | 3 | `E_cManProg` | MMP CD; `0xFFFFFF` idle |
| 21 | 3 | `E_cManProg1` | MMP CM1 |
| 24 | 3 | `E_cManProg2` | MMP CM2 |

---

## Cloud JSON ↔ bits (API)

The mobile app rarely sends raw frames; it sends REST patches that the Domusa backend turns into ESTADO_W / C2D:

| App / API intent | REST helper | Bits / fields touched |
|------------------|-------------|------------------------|
| Program ↔ Manual (heating) | `setModoPrograma` | `modomanualcd` (W @12 bit2) |
| Comfort ↔ Reduced (manual) | `setTempManual` + `modoConfort` | `modomanualconfortcd` |
| Comfort ↔ Reduced (while Program) | `setTempMMP` | `modomanualconfortcd` + `E_cManProg` |
| Eco / Plus (DHW) | `setTempManual` + `modoEcoPlus` | `m_ecodx` / `m_plusdx` |
| Off / Winter / Summer / Heat-only | `setEstado` `{modofunccaldera}` | byte 16 on W / 90 on R |

---

## References

- Domusa iConnect Android app (`es.domusa.iconnect`), package `@domusa/hexframes`: `PLANTILLA_ESTADO_R` / `PLANTILLA_ESTADO_W` (familia 1), plus related `BufferSchema` encoders in the same plantillas.
- Local C2D formats tried and Azure TLS size captures (107 / 163 B): [`c2d-attempts.md`](c2d-attempts.md).

Corrections and captures from other families welcome via GitHub issues.

---

# Frames binaris Domusa iConnect (família 1) *(català)*

Mapa de bytes per a **familia 1** (p.ex. BioClass iC), a partir de les plantilles `@domusa/hexframes` de l’app iConnect. **Tots** els camps de `PLANTILLA_ESTADO_R` / `PLANTILLA_ESTADO_W` estan a la secció anglesa; on el nom de l’APK no aclareix el significat hi posa **unknown**.

## Tipus

| `tipo` | Nom | Ús |
|--------|-----|-----|
| `0x01` | ESTADO_R | Estat en viu (caldera → núvol) |
| `0x02` | ESTADO_W | Ordre (27 B, núvol → caldera) |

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
