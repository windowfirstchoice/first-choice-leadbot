"""Read Jack's upcoming schedule from CleanRound (read-only).

Signs in once through CleanRound's AI App Connections (OAuth): Jack opens
/cleanround/connect, approves read-only access, and the tokens are stored.
Only the get_day_visits tool is used. Nothing is ever changed in CleanRound.
"""
import asyncio
import json
import time

import httpx2
from datetime import date, timedelta

from mcp import ClientSession
from mcp.client.auth import OAuthClientProvider, TokenStorage
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import (AuthorizationCodeResult, OAuthClientInformationFull,
                             OAuthClientMetadata, OAuthToken)

from . import config, store
from .area import Visit


class DbTokenStorage(TokenStorage):
    async def get_tokens(self):
        v = store.kv_get("cr_tokens")
        return OAuthToken.model_validate_json(v) if v else None

    async def set_tokens(self, tokens):
        store.kv_set("cr_tokens", tokens.model_dump_json())

    async def get_client_info(self):
        v = store.kv_get("cr_client")
        return OAuthClientInformationFull.model_validate_json(v) if v else None

    async def set_client_info(self, info):
        store.kv_set("cr_client", info.model_dump_json())


class SignIn:
    """Bridges the OAuth flow to two web routes: /cleanround/connect and /cleanround/callback."""
    def __init__(self):
        self.auth_url: asyncio.Future | None = None
        self.code: asyncio.Future | None = None

    def reset(self):
        loop = asyncio.get_running_loop()
        self.auth_url, self.code = loop.create_future(), loop.create_future()

    async def redirect_handler(self, url: str):
        if self.auth_url is None or self.auth_url.done():
            raise RuntimeError("CleanRound is not connected: open /cleanround/connect?key=... to sign in")
        self.auth_url.set_result(url)

    async def callback_handler(self) -> AuthorizationCodeResult:
        if self.code is None:
            raise RuntimeError("CleanRound is not connected: open /cleanround/connect?key=... to sign in")
        code, state, iss = await asyncio.wait_for(self.code, timeout=600)
        return AuthorizationCodeResult(code=code, state=state, iss=iss)


SIGN_IN = SignIn()
CONNECT_TASK: dict = {"task": None}   # strong reference so the sign-in task can't be dropped


def status() -> dict:
    """Is CleanRound connected? (Never shows the tokens.)"""
    import os
    tok = store.kv_get("cr_tokens")
    return {"cleanround_tokens_saved": bool(tok), "cleanround_client_registered": bool(store.kv_get("cr_client")),
            "db_path": config.DB_PATH,
            "db_on_persistent_disk": os.path.ismount(os.path.dirname(os.path.abspath(config.DB_PATH)))}


def _auth():
    return OAuthClientProvider(
        server_url=config.CLEANROUND_MCP_URL,
        client_metadata=OAuthClientMetadata(
            client_name="First Choice enquiry assistant",
            redirect_uris=[f"{config.BASE_URL}/cleanround/callback"],
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
        ),
        storage=DbTokenStorage(),
        redirect_handler=SIGN_IN.redirect_handler,
        callback_handler=SIGN_IN.callback_handler,
    )


async def _call(tool: str | None, args: dict | None = None):
    """Call one CleanRound tool. tool=None only opens the session (used to sign in)."""
    async with httpx2.AsyncClient(auth=_auth(), timeout=60) as http:
        async with streamable_http_client(config.CLEANROUND_MCP_URL, http_client=http) as streams:
            read, write = streams[0], streams[1]
            async with ClientSession(read, write) as session:
                await session.initialize()
                if tool is None:
                    return None
                res = await session.call_tool(tool, args or {})
                text = "".join(getattr(c, "text", "") for c in res.content)
                return json.loads(text)


async def connect():
    """Start the one-time sign-in. Any failure is passed to the waiting web page."""
    try:
        await _call(None)
        if not SIGN_IN.auth_url.done():   # already signed in, no redirect needed
            SIGN_IN.auth_url.set_result(None)
    except Exception as e:
        if not SIGN_IN.auth_url.done():
            SIGN_IN.auth_url.set_exception(e)
        raise


def _text(v):
    """CleanRound wraps customer-typed fields as {"untrustedCustomerText": ...}."""
    return v.get("untrustedCustomerText", "") if isinstance(v, dict) else (v or "")


def _street(address: str) -> str:
    parts = address.split(" ", 1)
    return parts[1] if len(parts) == 2 and parts[0][:1].isdigit() else address


async def fetch_visits(days: int | None = None) -> list[Visit]:
    days = days or config.SCHEDULE_DAYS
    out, today = [], date.today()
    for i in range(1, days + 1):
        d = today + timedelta(days=i)
        if d.weekday() >= 5:
            continue
        data = await _call("get_day_visits", {"date": d.isoformat(), "unbookedLimit": 0})
        for v in data.get("booked", []):
            if v.get("postcode"):
                out.append(Visit(d, v["postcode"], _street(_text(v.get("address")))))
    return out


_cache = {"at": 0.0, "visits": []}


async def upcoming_visits() -> list[Visit]:
    if time.time() - _cache["at"] > config.SCHEDULE_CACHE_MINUTES * 60:
        _cache["visits"] = await fetch_visits()
        _cache["at"] = time.time()
    return _cache["visits"]
