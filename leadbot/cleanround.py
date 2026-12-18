"""Read Jack's upcoming schedule from CleanRound (read-only).

Signs in once through CleanRound's AI App Connections (OAuth): Jack opens
/cleanround/connect, approves read-only access, and the tokens are stored.
Only the get_day_visits tool is used. Nothing is ever changed in CleanRound.
"""
import asyncio
import json
import logging
import re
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


log = logging.getLogger("leadbot.cleanround")
LAST_FETCH: dict = {}   # what the last schedule read found, for /schedule


def _parse(res) -> dict:
    text = "".join(getattr(c, "text", "") for c in res.content)
    data = getattr(res, "structuredContent", None)
    if not data:
        try:
            data = json.loads(text)
        except ValueError:
            data = {"_text": text[:300]}
    if getattr(res, "isError", False) and "error" not in data:
        data = {"error": text[:300]}
    return data


def _retry_after(data: dict) -> float | None:
    blob = json.dumps(data).lower()
    if "rate" not in blob and "slow down" not in blob and "too many" not in blob:
        return None
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:s\b|sec|second)", blob) or re.search(r"retry[^0-9]{0,20}(\d+)", blob)
    return min(float(m.group(1)) if m else 5.0, 60.0)


async def fetch_visits(days: int | None = None) -> list[Visit]:
    """Read booked visits for the coming weekdays, in ONE CleanRound session (rate-limit aware)."""
    days = days or config.SCHEDULE_DAYS
    out, today = [], date.today()
    report = {"days_checked": 0, "days_with_visits": 0, "visits": 0, "errors": []}
    async with httpx2.AsyncClient(auth=_auth(), timeout=60) as http:
        async with streamable_http_client(config.CLEANROUND_MCP_URL, http_client=http) as streams:
            async with ClientSession(streams[0], streams[1]) as session:
                await session.initialize()
                for i in range(1, days + 1):
                    d = today + timedelta(days=i)
                    if d.weekday() >= 5:
                        continue
                    report["days_checked"] += 1
                    data = {}
                    for attempt in range(4):
                        data = _parse(await session.call_tool(
                            "get_day_visits", {"date": d.isoformat(), "unbookedLimit": 0}))
                        wait = _retry_after(data) if "booked" not in data else None
                        if wait is None:
                            break
                        await asyncio.sleep(wait)
                    booked = data.get("booked")
                    if booked is None:
                        report["errors"].append({"date": d.isoformat(), "reply": json.dumps(data)[:300]})
                        log.warning("get_day_visits %s gave no booked list: %s", d, json.dumps(data)[:300])
                        continue
                    n = 0
                    for v in booked:
                        if v.get("postcode"):
                            out.append(Visit(d, v["postcode"], _street(_text(v.get("address")))))
                            n += 1
                    report["visits"] += n
                    report["days_with_visits"] += bool(n)
    report["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    LAST_FETCH.clear()
    LAST_FETCH.update(report)
    log.info("schedule read: %s", {k: v for k, v in report.items() if k != "errors"})
    return out


_cache = {"at": 0.0, "visits": []}


async def upcoming_visits() -> list[Visit]:
    if not _cache["visits"] or time.time() - _cache["at"] > config.SCHEDULE_CACHE_MINUTES * 60:
        visits = await fetch_visits()
        if visits:                      # never cache an empty read
            _cache["visits"], _cache["at"] = visits, time.time()
        return visits
    return _cache["visits"]


# ---------- Read-only area lookup (works without the bookings/routes permission) ----------
SAMPLE_CUSTOMERS = 15


async def _tool(session, name: str, args: dict) -> dict:
    """Call a read tool, waiting and retrying if CleanRound says to slow down."""
    data = {}
    for _ in range(4):
        data = _parse(await session.call_tool(name, args))
        wait = _retry_after(data) if "error" in data else None
        if wait is None:
            return data
        await asyncio.sleep(wait)
    return data


async def _upcoming_dates_for(session, customer_id: str, today: date) -> list[date]:
    data = await _tool(session, "get_customer_profile", {"customerId": customer_id})
    days = set()
    for v in data.get("recentVisits") or []:
        sd = v.get("scheduledDate") or v.get("dueDate")
        if v.get("status") == "scheduled" and sd:
            days.add(date.fromisoformat(sd[:10]))
    if not days:
        for j in data.get("jobs") or []:
            if j.get("status") == "active" and j.get("nextDueDate"):
                days.add(date.fromisoformat(j["nextDueDate"][:10]))
    return [d for d in days if d > today]


async def next_day_near(postcode: str):
    """Jack's next working day near this postcode, from his active customers there.

    Uses only read tools: query_customers (by postcode sector, then district) and
    get_customer_profile (their next scheduled visit). Customer details are not kept.
    """
    from collections import Counter
    from .area import AreaMatch, split_postcode
    district, sector = split_postcode(postcode)
    if not district:
        return None
    today = date.today()
    report = {"postcode": postcode, "levels": []}
    async with httpx2.AsyncClient(auth=_auth(), timeout=60) as http:
        async with streamable_http_client(config.CLEANROUND_MCP_URL, http_client=http) as streams:
            async with ClientSession(streams[0], streams[1]) as session:
                await session.initialize()
                for level, prefix in (("sector", sector), ("district", district + " ")):
                    q = await _tool(session, "query_customers", {
                        "postcodePrefix": prefix, "status": ["active"], "limit": SAMPLE_CUSTOMERS}))
                    ids = (q.get("customerIds") or [])[:SAMPLE_CUSTOMERS]
                    counts = Counter()
                    for cid in ids:
                        for d in await _upcoming_dates_for(session, cid, today):
                            counts[d] += 1
                    report["levels"].append({"level": level, "customers_in_area": q.get("count"),
                                             "checked": len(ids), "error": q.get("error")})
                    if counts:
                        day = min(counts)
                        LAST_FETCH.clear(); LAST_FETCH.update(report)
                        return AreaMatch(day, level, counts[day], [])
    LAST_FETCH.clear(); LAST_FETCH.update(report)
    return None
