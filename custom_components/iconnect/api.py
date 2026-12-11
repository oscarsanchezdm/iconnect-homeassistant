"""Async client for Domusa iConnect cloud API (from app reverse-engineering)."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from typing import Any

import aiohttp

from .const import API_BASE, APP_ID

_LOGGER = logging.getLogger(__name__)

# Boiler rejected the cloud frame — often because the mobile app has the
# device busy, or two commands overlap. Retry with backoff.
_BOILER_BUSY_STATUS = 554
_WRITE_RETRIES = 4
_WRITE_RETRY_DELAYS = (2.0, 4.0, 6.0, 10.0)
# Minimum gap between writes — boiler often returns 554 if frames overlap.
_WRITE_COOLDOWN = 1.0
# Refresh access token this many seconds before JWT exp (access ≈ 24 h).
_TOKEN_REFRESH_MARGIN = 3600


def _jwt_exp_unix(token: str | None) -> int | None:
    """Return JWT exp claim without verifying signature."""
    if not token:
        return None
    try:
        payload = token.split(".")[1]
        padded = payload + "=" * (-len(payload) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded))
        exp = data.get("exp")
        return int(exp) if exp is not None else None
    except (IndexError, TypeError, ValueError, json.JSONDecodeError):
        return None


class IConnectAuthError(Exception):
    """Authentication failed."""


class IConnectApiError(Exception):
    """API returned an error."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"HTTP {status}: {message}")
        self.status = status
        self.message = message

    @property
    def boiler_busy(self) -> bool:
        return self.status == _BOILER_BUSY_STATUS


class IConnectApi:
    """Thin wrapper around the Azure iConnect REST API used by the mobile app."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        username: str,
        password: str,
        *,
        access_token: str | None = None,
        refresh_token: str | None = None,
        lang: str = "ca",
    ) -> None:
        self._session = session
        self._username = username
        self._password = password
        self._access_token = access_token
        self._refresh_token = refresh_token
        self._lang = lang
        self._write_lock = asyncio.Lock()
        self._last_write_at: float = 0.0

    @property
    def access_token(self) -> str | None:
        return self._access_token

    @property
    def refresh_token(self) -> str | None:
        return self._refresh_token

    async def async_login(self) -> dict[str, Any]:
        """Authenticate and store tokens."""
        payload = {
            "username": self._username,
            "password": self._password,
            "tokenNotificaciones": "null",
            "idApp": APP_ID,
            "langDevice": self._lang,
        }
        data = await self._request(
            "POST",
            "/v1/auth/login",
            json_body=payload,
            auth=False,
        )
        if not data or not data.get("token"):
            raise IConnectAuthError("Login response missing token")
        self._access_token = data["token"]
        self._refresh_token = data.get("refreshToken")
        _LOGGER.info("iConnect login OK for %s", self._username)
        return data

    async def async_ensure_auth(self) -> None:
        """Login or refresh before the access token expires (~24 h)."""
        if not self._access_token:
            await self.async_login()
            return
        exp = _jwt_exp_unix(self._access_token)
        if exp is None:
            return
        if time.time() < exp - _TOKEN_REFRESH_MARGIN:
            return
        _LOGGER.info("iConnect access token caduca aviat — refrescant")
        if await self.async_refresh():
            return
        _LOGGER.info("iConnect refresh fallit — tornant a login")
        await self.async_login()

    async def async_refresh(self) -> bool:
        """Refresh access token. Returns False if refresh fails."""
        if not self._refresh_token:
            return False
        try:
            data = await self._request(
                "GET",
                "/v1/auth/refresh",
                auth_token=self._refresh_token,
                auth=False,
            )
        except (IConnectApiError, IConnectAuthError, aiohttp.ClientError):
            _LOGGER.warning("Token refresh failed", exc_info=True)
            return False
        if not data or not data.get("token"):
            return False
        self._access_token = data["token"]
        if data.get("refreshToken"):
            self._refresh_token = data["refreshToken"]
        _LOGGER.info("iConnect token refresh OK")
        return True

    async def async_list_boilers(self) -> list[dict[str, Any]]:
        data = await self._request("GET", "/v1/usuario/calderas/list")
        if isinstance(data, list):
            return data
        if isinstance(data, dict) and "calderas" in data:
            return data["calderas"]
        raise IConnectApiError(0, f"Unexpected boiler list: {data!r}")

    async def async_get_estado(self, boiler_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/v2/calderas/{boiler_id}/estado")

    async def async_get_config(self, boiler_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/v2/calderas/{boiler_id}/configuracion")

    async def async_get_config_caldera(self, boiler_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/v2/calderas/{boiler_id}/configCaldera")

    async def async_get_contadores(self, boiler_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/v2/calderas/{boiler_id}/contadores")

    async def _async_get_list(self, path: str) -> list[dict[str, Any]]:
        data = await self._request("GET", path)
        return data if isinstance(data, list) else []

    async def async_get_grafico_cons(
        self, boiler_id: str, period: str
    ) -> list[dict[str, Any]]:
        """Daily/monthly energy series (same as app graphs: 7d, 30d, 12m)."""
        return await self._async_get_list(
            f"/v2/calderas/{boiler_id}/graficoCons/{period}"
        )

    async def async_get_grafico_cons_dia(
        self, boiler_id: str, *, ts_dia_utc: int, ts_dia_local: int
    ) -> list[dict[str, Any]]:
        """Hourly energy for one calendar day (app graficoConsDia)."""
        return await self._async_get_list(
            f"/v2/calderas/{boiler_id}/graficoConsDia"
            f"?tsDiaUTC={ts_dia_utc}&tsDiaLocal={ts_dia_local}"
        )

    async def async_reset_contadores(
        self, boiler_id: str, fields: dict[str, Any]
    ) -> Any:
        """Reset counters (same as app: PUT /contadores with e.g. {contkilos: 0})."""
        return await self._request_write(
            "PUT",
            f"/v2/calderas/{boiler_id}/contadores",
            json_body=fields,
        )

    async def async_set_schedule(
        self, boiler_id: str, program_type: str, schedule: dict[str, Any]
    ) -> Any:
        """Write one weekly program.

        program_type examples: ACS, calefaccion1..5, recirculacionACS,
        pellets, caldera, refrigeracion1..5.

        schedule: {"1": [{"timeStart": mins, "timeEnd": mins}, ...], ... "7": [...]}
        Days are Monday=1 .. Sunday=7. Times are minutes from midnight (0–1440).
        """
        return await self._request_write(
            "PUT",
            f"/v2/calderas/{boiler_id}/programaciones",
            json_body={program_type: schedule},
        )

    async def async_set_estado(self, boiler_id: str, patch: dict[str, Any]) -> Any:
        """Send a partial estado frame (same as app sendFrameW)."""
        return await self._request_write(
            "PUT",
            f"/v2/calderas/{boiler_id}/estado",
            json_body=patch,
        )

    async def async_set_temp_manual(
        self, boiler_id: str, zona: str, new_modo: dict[str, Any]
    ) -> Any:
        return await self._request_write(
            "PUT",
            f"/v2/calderas/{boiler_id}/setTempManual",
            json_body={"zona": zona, "newModo": new_modo},
        )

    async def async_set_temp_mmp(
        self, boiler_id: str, zona: str, new_modo: dict[str, Any]
    ) -> Any:
        """Temporary override while a weekly program is active (app setTempMMP)."""
        return await self._request_write(
            "PUT",
            f"/v2/calderas/{boiler_id}/setTempMMP",
            json_body={"zona": zona, "newModo": new_modo},
        )

    async def async_set_modo_programa(
        self, boiler_id: str, zona: str, new_modo: dict[str, Any]
    ) -> Any:
        return await self._request_write(
            "PUT",
            f"/v2/calderas/{boiler_id}/setModoPrograma",
            json_body={"zona": zona, "newModo": new_modo},
        )

    async def async_set_operating_mode(self, boiler_id: str, modo: int) -> Any:
        """Set modofunccaldera: 0 off, 1 heating-only, 2 winter, 3 summer."""
        return await self.async_set_estado(boiler_id, {"modofunccaldera": modo})

    async def _request_write(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        """Serialize writes and retry on HTTP 554 (boiler busy / rejected)."""
        async with self._write_lock:
            since = time.monotonic() - self._last_write_at
            if since < _WRITE_COOLDOWN:
                await asyncio.sleep(_WRITE_COOLDOWN - since)
            last_err: IConnectApiError | None = None
            for attempt in range(_WRITE_RETRIES):
                try:
                    result = await self._request(method, path, json_body=json_body)
                    self._last_write_at = time.monotonic()
                    return result
                except IConnectApiError as err:
                    last_err = err
                    if not err.boiler_busy or attempt >= _WRITE_RETRIES - 1:
                        raise
                    delay = _WRITE_RETRY_DELAYS[
                        min(attempt, len(_WRITE_RETRY_DELAYS) - 1)
                    ]
                    _LOGGER.warning(
                        "iConnect 554 (caldera ocupada/rebutjada) a %s — "
                        "reintent %s/%s en %.1fs. Tanca l'app del mòbil si està oberta.",
                        path,
                        attempt + 1,
                        _WRITE_RETRIES,
                        delay,
                    )
                    await asyncio.sleep(delay)
            assert last_err is not None
            raise last_err

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        auth: bool = True,
        auth_token: str | None = None,
        _retried: bool = False,
    ) -> Any:
        headers: dict[str, str] = {
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
        }
        token = auth_token
        if auth:
            if not self._access_token:
                await self.async_login()
            token = self._access_token
        if token:
            headers["Authorization"] = f"Bearer {token}"

        url = f"{API_BASE}{path}"
        try:
            async with self._session.request(
                method,
                url,
                headers=headers,
                json=json_body,
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                text = await resp.text()
                if resp.status in (401, 440) and auth and not _retried:
                    _LOGGER.info(
                        "iConnect auth %s — refreshing / re-login", resp.status
                    )
                    if not await self.async_refresh():
                        await self.async_login()
                    return await self._request(
                        method,
                        path,
                        json_body=json_body,
                        auth=auth,
                        _retried=True,
                    )
                if resp.status == 401:
                    raise IConnectAuthError(text or "Unauthorized")
                if resp.status >= 400:
                    raise IConnectApiError(resp.status, text)
                if not text:
                    return None
                try:
                    return json.loads(text)
                except json.JSONDecodeError as err:
                    raise IConnectApiError(
                        resp.status, f"Invalid JSON: {text[:200]}"
                    ) from err
        except aiohttp.ClientError as err:
            raise IConnectApiError(0, str(err)) from err
