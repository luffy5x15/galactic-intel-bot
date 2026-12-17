import os
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()


def _parse_int_set(raw: str, default: tuple[int, ...] = ()) -> set[int]:
    out = set(default)
    for part in (raw or "").split(","):
        p = part.strip()
        if p.lstrip("-").isdigit():
            out.add(int(p))
    return out


@dataclass(frozen=True)
class Settings:
    bot_token: str
    webhook_secret: str
    public_url: str
    owner_id: int
    admin_ids: set[int]
    api_id: int
    api_hash: str
    session_string: str
    database_url: str
    db_channel_id: str
    port: int
    cache_ttl_sec: int = 300


def load_settings() -> Settings:
    owner = int(os.getenv("OWNER_ID", "5137934602") or "5137934602")
    admins = _parse_int_set(os.getenv("ADMIN_IDS", ""), default=(owner,))
    raw_db = os.getenv("DATABASE_URL", "").strip()
    if raw_db.startswith("postgres://"):
        raw_db = "postgresql://" + raw_db[len("postgres://"):]

    public_url = (os.getenv("PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").strip().rstrip("/")
    return Settings(
        bot_token=os.getenv("BOT_TOKEN", "").strip(),
        webhook_secret=os.getenv("WEBHOOK_SECRET", "galactic-webhook-secret").strip(),
        public_url=public_url,
        owner_id=owner,
        admin_ids=admins,
        api_id=int(os.getenv("TELEGRAM_API_ID", os.getenv("API_ID", "0")) or "0"),
        api_hash=os.getenv("TELEGRAM_API_HASH", os.getenv("API_HASH", "")).strip(),
        session_string=os.getenv("SESSION_STRING", "").strip(),
        database_url=raw_db,
        db_channel_id=os.getenv("DB_CHANNEL_ID", "").strip(),
        port=int(os.getenv("PORT", "8000") or "8000"),
    )
