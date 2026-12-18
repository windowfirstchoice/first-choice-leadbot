"""Facebook Page (Messenger) helpers: webhook signature check and the customer's first name."""
import hashlib
import hmac

import httpx

from . import config

GRAPH = "https://graph.facebook.com/v21.0"


def signature_ok(body: bytes, header: str | None) -> bool:
    if not header or not header.startswith("sha256="):
        return False
    want = hmac.new(config.META_APP_SECRET.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(want, header[7:])


def first_name(psid: str) -> str | None:
    try:
        r = httpx.get(f"{GRAPH}/{psid}", params={"fields": "first_name",
                                                 "access_token": config.META_PAGE_TOKEN}, timeout=15)
        return r.json().get("first_name") if r.is_success else None
    except httpx.HTTPError:
        return None
