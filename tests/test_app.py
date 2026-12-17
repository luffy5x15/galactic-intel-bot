import hashlib
import hmac
import json
import os
import sys
import tempfile
import time
from urllib.parse import urlencode

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

# Configure isolated test environment before importing main
TEST_TOKEN = "999999:TEST_BOT_TOKEN_FOR_CI"
tmp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
tmp_db.close()
os.environ["BOT_TOKEN"] = TEST_TOKEN
os.environ["OWNER_ID"] = "5137934602"
os.environ["ADMIN_IDS"] = "5137934602"
os.environ["WEBHOOK_SECRET"] = "test-secret-123"
os.environ["DATABASE_URL"] = ""
os.environ["SESSION_STRING"] = ""

from fastapi.testclient import TestClient
import main as app_main
from app.db import Database


def make_init_data(user_id: int, first_name: str = "Tester") -> str:
    fields = {
        "auth_date": str(int(time.time())),
        "user": json.dumps({"id": user_id, "first_name": first_name}, separators=(",", ":")),
    }
    data_check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", TEST_TOKEN.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, data_check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


def run_tests():
    app_main.db = Database(sqlite_path=tmp_db.name)
    app_main.intel_service.db = app_main.db

    with TestClient(app_main.app) as client:
        # 1. Health, Assets & WebApp root (both GET and HEAD)
        r_health = client.get("/health")
        assert r_health.status_code == 200 and r_health.json()["ok"] is True
        assert client.head("/health").status_code == 200

        r_root = client.get("/")
        assert r_root.status_code == 200 and "Galactic Intel Studio" in r_root.text
        assert client.head("/").status_code == 200

        assert client.get("/assets/hero_banner.webp").status_code == 200
        assert client.get("/assets/avatar.webp").status_code == 200
        assert client.get("/assets/../main.py").status_code == 404

        # 2. Webhook secret guard
        assert client.post("/webhook", json={"update_id": 1}).status_code == 403
        assert client.post(
            "/webhook",
            json={"update_id": 1},
            headers={"X-Telegram-Bot-Api-Secret-Token": "test-secret-123"},
        ).status_code == 200

        # 3. InitData auth checks
        assert client.get("/api/intel/me").status_code == 401
        owner_hdr = {"X-Telegram-Init-Data": make_init_data(5137934602, "Luffy")}
        user_hdr = {"X-Telegram-Init-Data": make_init_data(123456789, "RegularUser")}

        me_owner = client.get("/api/intel/me", headers=owner_hdr)
        assert me_owner.status_code == 200 and me_owner.json()["is_owner"] is True

        me_user = client.get("/api/intel/me", headers=user_hdr)
        assert me_user.status_code == 200 and me_user.json()["is_admin"] is False

        # 4. Admin isolation check (regular user must get 403)
        assert client.get("/api/admin/overview", headers=user_hdr).status_code == 403
        ov = client.get("/api/admin/overview", headers=owner_hdr)
        assert ov.status_code == 200 and ov.json()["ok"] is True

        # 5. Phone intel API end-to-end
        lk = client.post("/api/intel/lookup", json={"target": "+919876543210"}, headers=user_hdr)
        assert lk.status_code == 200 and lk.json()["intel"]["dial_code"] == "+91"

        # 6. Admin toggle setting
        st = client.post("/api/admin/setting", json={"key": "EPHEMERAL_GROUP_REPLIES", "value": "false"}, headers=owner_hdr)
        assert st.status_code == 200 and st.json()["value"] == "false"

    os.remove(tmp_db.name)
    print("[PASS] All FastAPI, Security, Webhook, and Mini App API tests passed!")


if __name__ == "__main__":
    run_tests()
