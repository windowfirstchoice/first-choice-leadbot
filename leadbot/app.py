"""Web service: receives Facebook Page messages and handles new window-cleaning enquiries.

Step 1: Jack gets one email per new lead with the reply to copy into Messenger.
Step 2 (Jack, 2026-12-18, "auto-reply when it's sure"; on only when BOT_REPLIES is on):
when the bot has a price and a day it sends the quote itself, collects the frequency, address
and mobile, then emails Jack the booking with an Approve link. Anything else is emailed to Jack
and the bot stops in that chat. Existing customers and chats Jack has answered are left alone.
"""
import asyncio
import hashlib
import html
import logging
import secrets
import time

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse

from . import cleanround, config, meta, store
from .compose import Lead, nice_day, reply_only_text
from .convo import booking_email, confirmation, next_step
from .extract import extract, read_followup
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
            if msg.get("is_echo"):                       # sent by the Page (Jack, the bot or an automation)
                psid = ev["recipient"]["id"]
                if (str(msg.get("app_id", "")) == config.META_APP_ID
                        or store.kv_get(_sent_key(psid, text))):
                    who = 3                              # this bot
                elif text.startswith(AUTO_REPLY_STARTS):
                    who = 2                              # the Page's own automatic reply
                else:
                    who = 1                              # Jack himself
                store.add_message(psid, msg["mid"], who, text)
            else:
                psid = ev["sender"]["id"]
                store.add_message(psid, msg["mid"], 0, text)
                tasks.add_task(handle_after_pause, psid, time.time())
    return Response(status_code=200)


LOCKS: dict[str, asyncio.Lock] = {}
CONVO = ("quoted", "need_frequency", "need_address", "need_mobile")
DONE = ("texted", "handed_to_jack", "ignored", "closed", "booked")
STALLED_SECONDS = 3 * 3600     # said yes, then stopped answering: hand to Jack to chase


def _sent_key(psid: str, text: str) -> str:
    return "botsent:" + hashlib.sha256(f"{psid}|{(text or '').strip()}".encode()).hexdigest()[:24]


def bot_on() -> bool:
    v = store.kv_get("bot_replies")
    return config.BOT_REPLIES if v is None else v == "on"


async def bot_say(psid: str, text: str):
    store.kv_set(_sent_key(psid, text), "1")          # so the echo isn't mistaken for Jack
    mid = await asyncio.to_thread(meta.send_text, psid, text)
    store.add_message(psid, mid or f"bot-{time.time()}", 3, text)


async def hand_to_jack(psid: str, state: dict, reason: str):
    chat = store.chat(psid)
    said = "\n".join(f"{who}: {t}" for who, t in chat)
    known = [f"{k}: {state[k]}" for k in ("name", "property", "address", "mobile", "frequency", "day_text")
             if state.get(k)]
    body = ("The bot has stopped in this chat, so please reply to them in Messenger.\n\n"
            + "\n".join(known))
    await asyncio.to_thread(email_jack, f"Needs you: {state.get('name') or 'a customer'} - {reason}",
                            body, said)
    store.set_lead(psid, "handed_to_jack", state)
    _note(psid, "handed to Jack", reason=reason)


async def handle_after_pause(psid: str, received_at: float):
    _note(psid, "received, waiting for more messages")
    await asyncio.sleep(DEBOUNCE_SECONDS)
    if store.last_customer_ts(psid) > received_at:
        return                                        # a newer message will be handled instead
    lock = LOCKS.setdefault(psid, asyncio.Lock())
    try:
        async with lock:
            await handle_chat(psid)
    except Exception as e:  # keep the webhook healthy; Jack still sees the chat in his inbox
        log.exception("lead %s: handling failed", _ref(psid))
        _note(psid, "error", error=f"{type(e).__name__}: {str(e)[:200]}")
        try:   # never lose a lead silently: tell Jack to answer this one himself
            status, state = store.lead(psid)
            if status not in DONE and not store.jack_has_replied(psid):
                await hand_to_jack(psid, state or {}, f"the bot hit an error ({type(e).__name__})")
        except Exception:
            log.exception("lead %s: could not email Jack about the error", _ref(psid))


async def handle_chat(psid: str, force: bool = False):
    status, state = store.lead(psid)
    if status in DONE:
        _note(psid, f"skipped: already {status}")
        return
    if store.jack_has_replied(psid):
        if status in CONVO or status == "awaiting_approval":
            store.set_lead(psid, "handed_to_jack", state)
        _note(psid, "skipped: Jack already replied in this chat")
        return
    if status in CONVO:
        return await continue_chat(psid, state)
    if status == "awaiting_approval":
        return await hand_to_jack(psid, state, "messaged again while the booking waits for you")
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
    text, subject, convo = await build_reply(info, chat)
    if bot_on() and convo["sure"]:
        try:
            await bot_say(psid, text)
        except meta.SendError as e:
            _note(psid, "bot could not send, emailing Jack instead", error=str(e))
        else:
            store.set_lead(psid, "quoted", {**info, **convo, "_first": started})
            _note(psid, "bot sent the quote")
            return
    customer_said = "\n".join(t for who, t in chat if who == "Customer")
    await asyncio.to_thread(email_jack, subject, text, customer_said)
    store.set_lead(psid, "texted", info)
    _note(psid, "emailed to Jack", subject_has_day="no day found" not in subject)


async def continue_chat(psid: str, state: dict):
    """After the bot's quote: work out the next question, or the booking, or hand to Jack."""
    chat = store.chat(psid)
    follow = await asyncio.to_thread(read_followup, chat)
    _note(psid, "follow-up read by Claude", intent=follow.get("intent"),
          has_address=bool(follow.get("address")), has_mobile=bool(follow.get("mobile")))
    customer_text = " ".join(t for who, t in chat if who == "Customer")
    step = next_step(state, follow, customer_text)
    state = {**state, **step.updates}
    if step.handover:
        return await hand_to_jack(psid, state, step.handover)
    try:
        if step.say:
            await bot_say(psid, step.say)
    except meta.SendError as e:
        return await hand_to_jack(psid, state, f"the bot couldn't send a message ({e})")
    if step.book:
        token = secrets.token_urlsafe(24)
        store.kv_set(f"approve:{token}", psid)
        subject, body = booking_email(state, f"{config.BASE_URL}/approve/{token}")
        await asyncio.to_thread(email_jack, subject, body, "\n".join(f"{w}: {t}" for w, t in store.chat(psid)))
    store.set_lead(psid, step.status, state)
    _note(psid, f"bot step: {step.status}")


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
    name = info.get("first_name") or "there"
    lead = Lead(name, "Facebook", pc, "", customer_text=customer_text,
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
    prop = " ".join(str(x) for x in (f"{info['bedrooms']}-bed" if info.get("bedrooms") else "",
                                     info.get("house_type") or "", "with conservatory" if info.get("conservatory") else "",
                                     "with extension" if info.get("extension") else "") if x).strip()
    convo = {"sure": bool(quote and area),
             "name": name if name != "there" else None, "property": prop,
             "four": quote.four_weekly if quote else None, "eight": quote.eight_weekly if quote else None,
             "frequency": info.get("frequency_weeks"),
             "day_text": nice_day(area.day) if area else None, "day_short": day if area else None,
             "postcode": info.get("postcode")}
    return reply, subject, convo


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
        if reprocess and status in (None, "waiting", "retry"):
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
    reply, subject, convo = await build_reply(info, [("Customer", msg)])
    would = "the bot would send this itself" if convo["sure"] else "this would be emailed to Jack"
    return PlainTextResponse(f"{subject}\n({would}; bot replies are {'ON' if bot_on() else 'OFF'})\n\n{reply}")


@app.get("/reset")
def reset_chat(key: str, chat: str):
    """Admin: forget one chat completely (its messages and lead status), so it starts fresh.
    chat = the short reference shown on /leads. For testing from Jack's own account."""
    _admin(key)
    import re as _re
    from contextlib import closing
    want = _re.sub(r"[^0-9a-f]", "", chat.lower())
    with closing(store.db()) as con, con:
        all_psids = {str(p) for (p,) in con.execute("SELECT psid FROM messages")}
        all_psids |= {str(p) for (p,) in con.execute("SELECT psid FROM leads")}
        psids = [p for p in all_psids if want and _ref(p).startswith(want)] if len(want) >= 6 else []
        for p in psids:
            con.execute("DELETE FROM messages WHERE CAST(psid AS TEXT)=?", (p,))
            con.execute("DELETE FROM leads WHERE CAST(psid AS TEXT)=?", (p,))
            con.execute("DELETE FROM kv WHERE k=?", (f"step:{p}",))
    return {"chats_reset": len(psids), "looked_for": want,
            "chats_known": sorted(_ref(p) for p in all_psids)}


@app.get("/autoreply")
def autoreply(key: str, on: bool | None = None):
    """Admin switch: /autoreply?key=...&on=true (or false). Without on=, shows the current setting."""
    _admin(key)
    if on is not None:
        store.kv_set("bot_replies", "on" if on else "off")
    return {"bot_replies": "on" if bot_on() else "off"}


# ---------- Jack approves a booking (link in the booking email) ----------
def _page(title: str, body: str = "", status: int = 200) -> HTMLResponse:
    return HTMLResponse("<!doctype html><meta name=viewport content='width=device-width,initial-scale=1'>"
                        "<body style='font-family:system-ui;max-width:32rem;margin:2rem auto;padding:0 1rem'>"
                        f"<h2>{title}</h2>{body}</body>", status_code=status)


@app.get("/approve/{token}")
def approve_page(token: str):
    psid = store.kv_get(f"approve:{token}")
    if not psid:
        return _page("This link isn't valid any more.", status=404)
    status, st = store.lead(psid)
    if status != "awaiting_approval":
        return _page("Nothing to approve", f"<p>This booking is already {html.escape(str(status))}.</p>")
    rows = "".join(f"<p><b>{k}:</b> {html.escape(str(st.get(f) or '-'))}</p>" for k, f in (
        ("Name", "name"), ("Address", "address"), ("Mobile", "mobile"), ("Property", "property"),
        ("Every", "frequency"), ("First clean", "day_text")))
    # A button (POST) rather than the link itself, so email link scanners can't approve by visiting.
    return _page("Approve this booking?", rows +
                 "<form method=post><button style='font-size:1.2rem;padding:.7rem 1.4rem'>"
                 "Approve and send confirmation</button></form>"
                 "<p>To change anything, reply to them in Messenger yourself instead.</p>")


@app.post("/approve/{token}")
async def approve(token: str):
    psid = store.kv_get(f"approve:{token}")
    if not psid:
        return _page("This link isn't valid any more.", status=404)
    status, st = store.lead(psid)
    if status != "awaiting_approval":
        return _page("Nothing to approve", f"<p>This booking is already {html.escape(str(status))}.</p>")
    if time.time() - store.last_customer_ts(psid) > 23.5 * 3600:
        store.set_lead(psid, "handed_to_jack", st)
        return _page("Please message them yourself",
                     "<p>It's been over 24 hours since they last messaged, so Facebook won't let the "
                     "bot send the confirmation. Send it from Messenger instead.</p>")
    customer_text = " ".join(t for w, t in store.chat(psid) if w == "Customer")
    try:
        await bot_say(psid, confirmation(st, customer_text))
    except meta.SendError as e:
        return _page("Couldn't send the confirmation", f"<p>{html.escape(str(e))}</p>"
                     "<p>Please confirm with them in Messenger.</p>", status=502)
    store.set_lead(psid, "booked", st)
    store.kv_set(f"approve:{token}", "")
    _note(psid, "booked: Jack approved")
    return _page("Booked ✅", "<p>The confirmation has been sent. Remember to add them to CleanRound "
                 "and send your payment link.</p>")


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
            stalled = con.execute("SELECT psid FROM leads WHERE status LIKE 'need_%' AND ts < ?",
                                  (time.time() - STALLED_SECONDS,)).fetchall()
        for (psid,) in stalled:
            try:
                await hand_to_jack(psid, store.lead(psid)[1] or {}, "they stopped replying before booking")
            except Exception:
                log.exception("stalled hand-over failed")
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
