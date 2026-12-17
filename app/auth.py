import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl


def verify_init_data(init_data: str, bot_token: str, max_age_sec: int = 86400) -> dict | None:
    """Validate Telegram Mini App initData using HMAC-SHA256 WebAppData signature."""
    if not init_data or not bot_token:
        return None
    try:
        parsed = dict(parse_qsl(init_data, keep_blank_values=True))
        hash_received = parsed.pop("hash", "")
        if not hash_received:
            return None

        auth_date = int(parsed.get("auth_date", "0") or "0")
        if max_age_sec and auth_date and (time.time() - auth_date > max_age_sec):
            return None

        data_check = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
        secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
        expected_hash = hmac.new(secret_key, data_check.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected_hash, hash_received):
            return None

        user = json.loads(parsed.get("user", "{}")) if "user" in parsed else {}
        return {"user": user, "parsed": parsed}
    except Exception:
        return None
