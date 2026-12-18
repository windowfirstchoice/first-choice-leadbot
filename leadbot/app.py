"""Web service: receives Facebook Page messages, emails Jack a ready-to-send reply for new leads.

Step 1 (now): nothing is sent to customers. Jack gets one email per new lead with the reply
to copy into Messenger. Existing customers and chats Jack has already answered are left alone.
"""
import asyncio
import logging
import time

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse

from . import cleanround, config, meta, store
from .compose import Lead, reply_only_text
from .extract import extract
from .pricing import quote_windows
from .mailer import email_jack

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
for _noisy in ("httpx", "httpx2", "httpcore", "mcp"):   # these log full URLs, which can carry tokens
    logging.getLogger(_noisy).setLevel(logging.WARNING)
log = logging.getLogger("leadbot")


def _ref(psid: str) -> str:
    """Short, non-identifying reference for a chat in logs."""
    import hashlib
    return hashlib.sha256(psid.encode()).hexdigest()[:8]


def _note(psid: str, step: str, **extra):
    """Record the last step for this chat (no message text), visible on /leads."""
    import json as _json
    log.info("lead %s: %s %s", _ref(psid), step, extra or "")
    store.kv_set(f"step:{psid}", _json.dumps({"step": step, "at": time.strftime("%H:%M:%S"), **extra}))
app = FastAPI()

DEBOUNCE_SECONDS = 60          # customers often send 2-3 messages in a row
GIVE_UP_WAITING_SECONDS = 900
RETENTION_DAYS = 90  # after 15 min, text Jack with whatever we have
AUTO_REPLY_STARTS = ("Hi thanks for getting in touch", "Thanks for messaging First Choice")

# Rough postcode districts for towns Jack covers (used when a lead gives a town, not a postcode).
# Specific places first: "Ashby, Scunthorpe" must match Ashby, not Scunthorpe.
TOWN_DISTRICT = {"ashby": "DN16", "bottesford": "DN16", "brumby": "DN16", "frodingham": "DN16",
                 "yaddlethorpe": "DN17", "westcliff": "DN17", "messingham": "DN17",
                 "burringham": "DN17", "crosby": "DN15", "gunness": "DN15", "winterton": "DN15",
                 "brigg": "DN20", "broughton": "DN20", "hibaldstow": "DN20", "scawby": "DN20",
                 "kirton in lindsey": "DN21", "scunthorpe": "DN15"}


def town_district(town: str | None) -> str:
    t = (town or "").lower().strip()
    if not t:
        return ""
    for name, district in TOWN_DISTRICT.items():
        if t == name or name in t or (len(t) >= 4 and t in name):
            return district
    return ""


def _admin(key: str | None):
    if not config.ADMIN_KEY or key != config.ADMIN_KEY:
        raise HTTPException(403)


@app.get("/health")
def health():
    return {"ok": True}


# ---------- Facebook webhook ----------
@app.get("/webhook")
def verify(request: Request):
    q = request.query_params
    if q.get("hub.mode") == "subscribe" and q.get("hub.verify_token") == config.META_VERIFY_TOKEN:
        return PlainTextResponse(q.get("hub.challenge", ""))
    raise HTTPException(403)


@app.post("/webhook")
async def receive(request: Request, tasks: BackgroundTasks):
    body = await request.body()
    if not meta.signature_ok(body, request.headers.get("X-Hub-Signature-256")):
        raise HTTPException(403)
    data = await request.json()
    for entry in data.get("entry", []):
        for ev in entry.get("messaging", []):
            msg = ev.get("message") or {}
            if not msg.get("mid"):
                continue
            text = msg.get("text", "")
            if msg.get("is_echo"):                       # sent by the Page (Jack or an automation)
                psid = ev["recipient"]["id"]
                who = 2 if text.startswith(AUTO_REPLY_STARTS) else 1
                store.add_message(psid, msg["mid"], who, text)
            else:
                psid = ev["sender"]["id"]
                store.add_message(psid, msg["mid"], 0, text)
                tasks.add_task(handle_after_pause, psid, time.time())
    return Response(status_code=200)


async def handle_after_pause(psid: str, received_at: float):
    _note(psid, "received, waiting for more messages")
    await asyncio.sleep(DEBOUNCE_SECONDS)
    try:
        await handle_chat(psid)
    except Exception as e:  # keep the webhook healthy; Jack still sees the chat in his inbox
        log.exception("lead %s: handling failed", _ref(psid))
        _note(psid, "error", error=f"{type(e).__name__}: {str(e)[:200]}")


async def handle_chat(psid: str, force: bool = False):
    status, _ = store.lead(psid)
    if status in ("texted", "ignored"):
        _note(psid, f"skipped: already {status}")
        return
    if store.jack_has_replied(psid):
        _note(psid, "skipped: Jack already replied in this chat")
        return
    chat = store.chat(psid)
    info = await asyncio.to_thread(extract, chat, await asyncio.to_thread(meta.first_name, psid))
    _note(psid, "read by Claude", kind=info.get("kind"), service=info.get("service"),
          house_type=info.get("house_type"), bedrooms=info.get("bedrooms"),
          has_postcode=bool(info.get("postcode")), town=info.get("town"))
    if info.get("kind") != "new_enquiry":
        store.set_lead(psid, "ignored", info)
        _note(psid, f"ignored: not a new enquiry ({info.get('kind')})")
        return
    have_area = bool(info.get("postcode") or info.get("town"))
    have_property = info.get("house_type") not in (None, "unknown")
    first_seen = store.lead(psid)[1] or {}
    started = first_seen.get("_first", time.time())
    if not (have_area and have_property) and not force and time.time() - started < GIVE_UP_WAITING_SECONDS:
        store.set_lead(psid, "waiting", {**info, "_first": started})
        _note(psid, "waiting for postcode/town or property type (emails anyway after 15 min)")
        return
    text, subject = await build_reply(info, chat)
    customer_said = "\n".join(t for who, t in chat if who == "Customer")
    await asyncio.to_thread(email_jack, subject, text, customer_said)
    store.set_lead(psid, "texted", info)
    _note(psid, "emailed to Jack", subject_has_day="no day found" not in subject)


async def build_reply(info: dict, chat) -> str:
    quote = None
    if info.get("service") in ("windows", "unknown") and info.get("bedrooms"):
        quote = quote_windows(info.get("house_type", ""), info["bedrooms"],
                              info.get("conservatory", False), info.get("extension", False))
    pc = info.get("postcode") or town_district(info.get("town"))
    area = None
    if pc:
        area = await cleanround.next_day_near(pc if " " in pc or len(pc) > 4 else f"{pc} 0")
        if area and not info.get("postcode"):
            area.match = "district"
    customer_text = " ".join(t for who, t in chat if who == "Customer")
    lead = Lead(info.get("first_name") or "there", "Facebook", pc, "", customer_text=customer_text,
                frequency_weeks=info.get("frequency_weeks"))
    reply = reply_only_text(lead, quote, area)
    if not quote:
        price = "needs pricing"
    elif info.get("frequency_weeks") == 8:
        price = f"£{quote.eight_weekly} 8-wkly"
    elif info.get("frequency_weeks") == 4:
        price = f"£{quote.four_weekly} 4-wkly"
    else:
        price = f"£{quote.four_weekly}/£{quote.eight_weekly}"
    day = area.day.strftime("%a %-d %b") if area else "no day found"
    where = info.get("postcode") or (f"{info['town']} ({pc})" if pc else info.get("town")) or "no postcode"
    subject = f"New lead: {lead.first_name}, {where} - {price} - {day}"
    return reply, subject


# ---------- CleanRound one-time sign-in ----------
@app.get("/cleanround/connect")
async def cr_connect(key: str):
    _admin(key)
    cleanround.SIGN_IN.reset()
    cleanround.CONNECT_TASK["task"] = asyncio.create_task(cleanround.connect())  # starts sign-in
    try:
        url = await asyncio.wait_for(cleanround.SIGN_IN.auth_url, timeout=60)
    except Exception as e:
        log.exception("CleanRound sign-in could not start")
        return HTMLResponse(f"<h2>Could not start CleanRound sign-in</h2><p>{type(e).__name__}: "
                            f"{str(e)[:300]}</p>", status_code=502)
    if url is None:
        return HTMLResponse("<h2>CleanRound is already connected.</h2>")
    return RedirectResponse(url)


@app.get("/cleanround/callback")
async def cr_callback(code: str, state: str | None = None, iss: str | None = None):
    fut = cleanround.SIGN_IN.code
    if fut is None or fut.done():
        return HTMLResponse("<h2>No sign-in in progress. Open /cleanround/connect again.</h2>", status_code=409)
    fut.set_result((code, state, iss))
    task = cleanround.CONNECT_TASK["task"]
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout=90)   # finish token exchange + first call
    except Exception as e:
        log.exception("CleanRound sign-in did not finish")
        return HTMLResponse(f"<h2>CleanRound sign-in failed</h2><p>{type(e).__name__}: {str(e)[:300]}</p>",
                            status_code=502)
    st = cleanround.status()
    if not st["cleanround_tokens_saved"]:
        return HTMLResponse("<h2>Sign-in finished but no tokens were saved.</h2>", status_code=502)
    return HTMLResponse("<h2>CleanRound connected and saved. You can close this page.</h2>")


@app.get("/diag")
def diag(key: str):
    """Admin check of the Claude key without revealing it."""
    _admin(key)
    import os
    import httpx
    from .extract import _client, claude_key
    k = claude_key()
    raw = os.environ.get("ANTHROPIC_API_KEY") or ""
    out = {
        "key_start": k[:10], "key_length": len(k),
        "had_spaces_or_newlines": raw != k,
        "auth_header_sent": sorted(_client.auth_headers.keys()),
        **cleanround.status(),
        "other_anthropic_env_set": sorted(n for n in os.environ
                                          if n.startswith("ANTHROPIC_") and n != "ANTHROPIC_API_KEY"),
    }
    for label, headers in (("x-api-key", {"x-api-key": k}), ("bearer", {"Authorization": f"Bearer {k}"})):
        try:
            r = httpx.get("https://api.anthropic.com/v1/models",
                          headers={**headers, "anthropic-version": "2023-06-01"}, timeout=20)
            out[f"models_call_{label}"] = {"status": r.status_code,
                                           "error": (r.json().get("error") if not r.is_success else None)}
        except Exception as e:
            out[f"models_call_{label}"] = {"exception": type(e).__name__}
    return out


@app.get("/area")
async def area_check(key: str, postcode: str):
    """Admin check: Jack's next day near a postcode, and what the lookup saw (no customer details)."""
    _admin(key)
    m = await cleanround.next_day_near(postcode)
    return {"result": None if m is None else {"day": m.day.isoformat(), "match": m.match,
                                              "customers_due_that_day": m.jobs_nearby},
            "lookup": cleanround.LAST_FETCH}


@app.get("/leads")
async def leads(key: str, reprocess: bool = False):
    """Admin check: the last 10 chats and what happened (no names or message text).
    reprocess=true runs any chat that wasn't emailed through again, straight away."""
    _admin(key)
    import json as _json
    from contextlib import closing
    with closing(store.db()) as con:
        rows = con.execute("SELECT psid, MAX(ts) FROM messages GROUP BY psid ORDER BY MAX(ts) DESC LIMIT 10").fetchall()
    out = []
    for psid, ts in rows:
        status, _ = store.lead(psid)
        if reprocess and status != "texted":
            store.set_lead(psid, "retry", {})
            try:
                await handle_chat(psid, force=True)
            except Exception as e:
                _note(psid, "error", error=f"{type(e).__name__}: {str(e)[:200]}")
            status, _ = store.lead(psid)
        step = store.kv_get(f"step:{psid}")
        out.append({"chat": _ref(psid), "last_message": time.strftime("%Y-%m-%d %H:%M", time.gmtime(ts)),
                    "status": status, "last_step": _json.loads(step) if step else None})
    return out


@app.get("/test")
async def test_lead(key: str, msg: str):
    """Admin check: /test?key=...&msg=3 bed semi DN16 3 how much? Returns the text Jack would get."""
    _admin(key)
    st = cleanround.status()
    if not st["cleanround_tokens_saved"]:
        return PlainTextResponse(f"CleanRound is not connected yet: open /cleanround/connect?key=... first.\n{st}",
                                 status_code=409)
    info = await asyncio.to_thread(extract, [("Customer", msg)], "Test")
    reply, subject = await build_reply(info, [("Customer", msg)])
    return PlainTextResponse(subject + "\n\n" + reply)


# ---------- Leads that never gave full details ----------
async def _sweep_waiting():
    from contextlib import closing
    while True:
        await asyncio.sleep(300)
        with closing(store.db()) as con, con:
            cutoff = time.time() - RETENTION_DAYS * 86400     # keep customer messages 90 days at most
            con.execute("DELETE FROM messages WHERE ts < ?", (cutoff,))
            con.execute("DELETE FROM leads WHERE ts < ?", (cutoff,))
            rows = con.execute("SELECT psid FROM leads WHERE status='waiting'").fetchall()
        for (psid,) in rows:
            _, data = store.lead(psid)
            if time.time() - (data or {}).get("_first", time.time()) >= GIVE_UP_WAITING_SECONDS:
                try:
                    await handle_chat(psid, force=True)
                except Exception:
                    log.exception("sweep failed for a chat")


@app.on_event("startup")
async def _start_sweep():
    asyncio.create_task(_sweep_waiting())
