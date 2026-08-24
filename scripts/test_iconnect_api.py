"""
CLI ràpid per provar l'API iConnect amb les teves credencials.

Ús:
  python3 scripts/test_iconnect_api.py USER PASSWORD
"""

from __future__ import annotations

import asyncio
import json
import sys

import aiohttp

API = "https://ic-api-app.azurewebsites.net/api"
APP_ID = "com.domusateknik.iconnect"


async def main(user: str, password: str) -> None:
    async with aiohttp.ClientSession() as session:
        async with session.post(
            f"{API}/v1/auth/login",
            json={
                "username": user,
                "password": password,
                "tokenNotificaciones": "null",
                "idApp": APP_ID,
                "langDevice": "ca",
            },
        ) as resp:
            text = await resp.text()
            print("LOGIN", resp.status, text[:500])
            resp.raise_for_status()
            data = json.loads(text)
            token = data["token"]

        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=utf-8",
        }
        async with session.get(
            f"{API}/v1/usuario/calderas/list", headers=headers
        ) as resp:
            boilers = await resp.json(content_type=None)
            print("BOILERS", json.dumps(boilers, indent=2, ensure_ascii=False))

        if not boilers:
            return
        bid = boilers[0]["idcaldera"]
        for path in (
            f"/v2/calderas/{bid}/estado",
            f"/v2/calderas/{bid}/configuracion",
            f"/v2/calderas/{bid}/contadores",
        ):
            async with session.get(f"{API}{path}", headers=headers) as resp:
                body = await resp.text()
                print(f"\n=== {path} ({resp.status}) ===")
                try:
                    print(json.dumps(json.loads(body), indent=2, ensure_ascii=False)[:3000])
                except json.JSONDecodeError:
                    print(body[:1000])


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(__doc__)
        sys.exit(1)
    asyncio.run(main(sys.argv[1], sys.argv[2]))
