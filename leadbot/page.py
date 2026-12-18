"""The page Jack opens from the text link: lead details and the reply with a Copy button."""
import html

from .compose import Lead, draft_reply, lead_text_for_jack


def render_page(lead: Lead, quote, area) -> str:
    summary = html.escape(lead_text_for_jack(lead, quote, area).split("\n\nReply to copy:")[0])
    reply = html.escape(draft_reply(lead, quote, area))
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>New lead</title>
<style>
 body{{font:17px/1.45 system-ui,sans-serif;margin:0;padding:16px;background:#f4f6f8;color:#111}}
 .card{{background:#fff;border-radius:12px;padding:14px 16px;margin-bottom:14px;box-shadow:0 1px 3px #0002}}
 pre{{white-space:pre-wrap;font:inherit;margin:0}}
 h2{{font-size:15px;margin:0 0 8px;color:#555;text-transform:uppercase;letter-spacing:.04em}}
 button{{width:100%;font-size:19px;padding:14px;border:0;border-radius:10px;background:#1877f2;color:#fff}}
</style></head><body>
<div class="card"><h2>Lead</h2><pre>{summary}</pre></div>
<div class="card"><h2>Reply to send</h2><pre id="r">{reply}</pre></div>
<button onclick="navigator.clipboard.writeText(document.getElementById('r').innerText).then(()=>this.textContent='Copied ✓')">Copy reply</button>
</body></html>"""
