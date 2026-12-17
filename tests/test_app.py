import asyncio
import base64
import hashlib
import hmac
import json
import os
import struct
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
from app.intel import build_entity_vcard, parse_target
from app.mtproto import decode_bot_file_id_dc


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

        # 7. Target parser + file_id DC decoder + vCard tests
        assert parse_target("tg://user?id=1293913826") == {"kind": "peer", "target": 1293913826}
        assert parse_target("tg://resolve?domain=BotFather") == {"kind": "peer", "target": "BotFather"}
        assert parse_target("https://t.me/@Telegram?start=1") == {"kind": "peer", "target": "Telegram", "post_id": None}
        assert parse_target("https://t.me/c/1234567/42") == {"kind": "peer", "target": -1001234567, "post_id": 42}
        assert parse_target("t.me/+919876543210") == {"kind": "phone", "target": "+919876543210"}

        # Synthesize a valid Telegram Bot API v4 RLE-encoded file_id for DC 5
        rle_raw = b"\x02\x00\x02\x02\x05\x00\x03\x15\x00\x01\x04\x19"
        fake_fid = base64.urlsafe_b64encode(rle_raw).decode().rstrip("=")
        assert decode_bot_file_id_dc(fake_fid) == 5

        vcf = build_entity_vcard({"full_name": "Ace", "entity_id": 1293913826, "username": "FlAmE_GoD18", "datacenter": "DC 5"})
        assert "BEGIN:VCARD" in vcf and "https://t.me/FlAmE_GoD18" in vcf

        # 8. Simulated Shared User / Shared Chat / Forward Origin / /ping via /webhook (same portal event loop!)
        captured_calls = []
        orig_call = app_main.bot_api.call

        async def mock_bot_call(method, payload=None):
            captured_calls.append((method, payload or {}))
            if method == "getChat":
                return {"ok": False, "description": "Bad Request: chat not found"}
            if method in ("sendRichMessage", "sendMessage"):
                return {"ok": True, "result": {"message_id": 100}}
            return {"ok": True, "result": True}

        app_main.bot_api.call = mock_bot_call
        wh_hdr = {"X-Telegram-Bot-Api-Secret-Token": "test-secret-123"}
        try:
            def post_upd(upd):
                assert client.post("/webhook", json=upd, headers=wh_hdr).status_code == 200
                time.sleep(0.15)  # allow background router task inside TestClient portal to finish

            # Shared unseen user (no username, with photo file_id encoding DC 5)
            post_upd({
                "update_id": 200,
                "message": {
                    "message_id": 10,
                    "chat": {"id": 5137934602, "type": "private"},
                    "from": {"id": 5137934602, "first_name": "Luffy"},
                    "users_shared": {
                        "request_id": 1,
                        "users": [{"user_id": 1293913826, "first_name": "Ace", "photo": [{"file_id": fake_fid}]}],
                    },
                },
            })
            rich_msgs = [p for m, p in captured_calls if m == "sendRichMessage"]
            assert rich_msgs, "Expected sendRichMessage for shared user"
            html_out = rich_msgs[-1]["rich_message"]["html"]
            assert "1293913826" in html_out and "Ace" in html_out and "DC 5" in html_out
            assert "Entity Lookup Failed" not in html_out

            # Shared channel
            post_upd({
                "update_id": 201,
                "message": {
                    "message_id": 11,
                    "chat": {"id": 5137934602, "type": "private"},
                    "from": {"id": 5137934602, "first_name": "Luffy"},
                    "chat_shared": {
                        "request_id": 4,
                        "chat_id": -1001999999999,
                        "title": "Galactic Feed",
                        "photo": [{"file_id": fake_fid}],
                    },
                },
            })
            assert "-1001999999999" in [p for m, p in captured_calls if m == "sendRichMessage"][-1]["rich_message"]["html"]

            # Forward origin (unseen user) + /ping
            post_upd({
                "update_id": 202,
                "message": {
                    "message_id": 12,
                    "chat": {"id": 5137934602, "type": "private"},
                    "from": {"id": 5137934602, "first_name": "Luffy"},
                    "forward_origin": {
                        "type": "user",
                        "date": int(time.time()),
                        "sender_user": {"id": 999888777, "first_name": "Shanks", "is_bot": False, "is_premium": True},
                    },
                },
            })
            fwd_html = [p for m, p in captured_calls if m == "sendRichMessage"][-1]["rich_message"]["html"]
            assert "999888777" in fwd_html and "Shanks" in fwd_html and "Premium" in fwd_html

            post_upd({
                "update_id": 203,
                "message": {
                    "message_id": 13,
                    "chat": {"id": 5137934602, "type": "private"},
                    "from": {"id": 5137934602, "first_name": "Luffy"},
                    "text": "/ping",
                },
            })
            ping_html = [p for m, p in captured_calls if m == "sendRichMessage"][-1]["rich_message"]["html"]
            assert "Galactic Telemetry" in ping_html
        finally:
            app_main.bot_api.call = orig_call

    os.remove(tmp_db.name)
    print("[PASS] All FastAPI, Security, Webhook, Parser, Shared-Peer, and Mini App API tests passed!")


if __name__ == "__main__":
    run_tests()
