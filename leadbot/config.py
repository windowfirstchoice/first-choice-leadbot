"""Settings, all from environment variables (set on the hosting service, never in code)."""
import os


def env(name: str, default: str | None = None) -> str:
    val = os.environ.get(name, default)
    if val is None:
        raise RuntimeError(f"Missing setting {name}")
    return val


BASE_URL = env("BASE_URL", "http://localhost:8000")          # public address of this service
DB_PATH = env("DB_PATH", "leadbot.sqlite3")

# Facebook / Meta
META_VERIFY_TOKEN = env("META_VERIFY_TOKEN", "")
META_APP_SECRET = env("META_APP_SECRET", "")
META_PAGE_TOKEN = env("META_PAGE_TOKEN", "")
META_PAGE_ID = env("META_PAGE_ID", "")
META_APP_ID = env("META_APP_ID", "1676866640851193")   # not secret: marks the bot's own sent messages

# Step 2: the bot replies to customers itself. Off unless BOT_REPLIES=on (or switched on at /autoreply).
BOT_REPLIES = env("BOT_REPLIES", "off").lower() == "on"

# CleanRound (Settings -> AI App Connections -> Connector URL)
CLEANROUND_MCP_URL = env("CLEANROUND_MCP_URL", "")
SCHEDULE_DAYS = int(env("SCHEDULE_DAYS", "28"))
SCHEDULE_CACHE_MINUTES = int(env("SCHEDULE_CACHE_MINUTES", "180"))

# Claude (Anthropic). ANTHROPIC_API_KEY is read by the SDK itself.
CLAUDE_MODEL = env("CLAUDE_MODEL", "claude-opus-5-5")

# Email to Jack (Gmail app password)
GMAIL_ADDRESS = env("GMAIL_ADDRESS", "")
GMAIL_APP_PASSWORD = env("GMAIL_APP_PASSWORD", "")
LEADS_TO = env("LEADS_TO", GMAIL_ADDRESS.replace("@", "+leads@") if GMAIL_ADDRESS else "")

# Admin page protection
ADMIN_KEY = env("ADMIN_KEY", "")
