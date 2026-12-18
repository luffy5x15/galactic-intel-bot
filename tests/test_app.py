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
        orig_dl = app_main.bot_api.download_file_by_id
        orig_post_rich = app_main.bot_api._post_rich

        async def mock_bot_call(method, payload=None):
            captured_calls.append((method, payload or {}))
            if method == "getChat":
                return {"ok": False, "description": "Bad Request: chat not found"}
            if method == "getUserProfilePhotos":
                return {"ok": True, "result": {"total_count": 2, "photos": [[{"file_id": fake_fid}]]}}
            if method in ("sendRichMessage", "sendMessage", "editMessageText"):
                return {"ok": True, "result": {"message_id": 100}}
            return {"ok": True, "result": True}

        async def mock_dl(fid):
            return b"\xff\xd8\xff\xe0MOCKJPEG", "image/jpeg"

        async def mock_post_rich(method, payload, media_items=None):
            captured_calls.append((method, {**payload, "_media_count": len(media_items or [])}))
            return {"ok": True, "result": {"message_id": 100}}

        app_main.bot_api.call = mock_bot_call
        app_main.bot_api.download_file_by_id = mock_dl
        app_main.bot_api._post_rich = mock_post_rich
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
            last_rich = rich_msgs[-1]
            html_out = last_rich["rich_message"]["html"]
            assert "1293913826" in html_out and "Ace" in html_out and "DC 5" in html_out
            assert 'tg://photo?id=pfp0' in html_out and last_rich["_media_count"] == 1
            assert "Entity Lookup Failed" not in html_out
            mk_str = json.dumps(last_rich["reply_markup"])
            assert "Prev" not in mk_str and "Next" not in mk_str

            # Interactive PFP callback (legacy flip button -> editMessageText)
            post_upd({
                "update_id": 2001,
                "callback_query": {
                    "id": "cb_flip_1",
                    "from": {"id": 5137934602, "first_name": "Luffy"},
                    "message": {"message_id": 100, "chat": {"id": 5137934602, "type": "private"}},
                    "data": "pfps:1293913826:1",
                },
            })
            edit_msgs = [p for m, p in captured_calls if m == "editMessageText"]
            assert edit_msgs, "Expected editMessageText on PFP flip"
            assert 'tg://photo?id=pfp0' in edit_msgs[-1]["rich_message"]["html"] and edit_msgs[-1]["_media_count"] == 1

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

            # Forward origin (unseen user) + SangMata passive observation name/username change!
            post_upd({
                "update_id": 202,
                "message": {
                    "message_id": 12,
                    "chat": {"id": 5137934602, "type": "private"},
                    "from": {"id": 5137934602, "first_name": "Luffy"},
                    "forward_origin": {
                        "type": "user",
                        "date": int(time.time()),
                        "sender_user": {"id": 999888777, "first_name": "Shanks", "username": "redhair_old", "is_bot": False, "is_premium": True},
                    },
                },
            })
            fwd_html = [p for m, p in captured_calls if m == "sendRichMessage"][-1]["rich_message"]["html"]
            assert "999888777" in fwd_html and "Shanks" in fwd_html and "Premium" in fwd_html

            # Passive group sighting with changed name + username -> should log SangMata+ diff!
            post_upd({
                "update_id": 2021,
                "message": {
                    "message_id": 120,
                    "chat": {"id": -100555666, "type": "supergroup", "title": "Grand Line"},
                    "from": {"id": 999888777, "first_name": "Emperor Shanks", "username": "redhair_new", "is_bot": False},
                    "text": "yo",
                },
            })
            post_upd({
                "update_id": 2022,
                "message": {
                    "message_id": 121,
                    "chat": {"id": 5137934602, "type": "private"},
                    "from": {"id": 5137934602, "first_name": "Luffy"},
                    "text": "/history 999888777",
                },
            })
            hist_html = [p for m, p in captured_calls if m == "sendRichMessage"][-1]["rich_message"]["html"]
            assert "SangMata+ History" in hist_html and "Emperor Shanks" in hist_html and "redhair_new" in hist_html

            # Interactive callback buttons: History+ (hist:), Watch (wtch:), Risk (risk:), Refresh (ref:)
            before_cnt = len(captured_calls)
            post_upd({
                "update_id": 2023,
                "callback_query": {
                    "id": "cb_hist_btn",
                    "from": {"id": 5137934602, "first_name": "Luffy"},
                    "message": {"message_id": 122, "chat": {"id": 5137934602, "type": "private"}},
                    "data": "hist:user:999888777",
                },
            })
            hist_cb_msgs = [p for m, p in captured_calls[before_cnt:] if m == "sendRichMessage"]
            assert hist_cb_msgs and "SangMata+ History" in hist_cb_msgs[-1]["rich_message"]["html"]

            post_upd({
                "update_id": 2024,
                "callback_query": {
                    "id": "cb_risk_btn",
                    "from": {"id": 5137934602, "first_name": "Luffy"},
                    "message": {"message_id": 122, "chat": {"id": 5137934602, "type": "private"}},
                    "data": "risk:user:999888777",
                },
            })
            assert "Galactic Risk Radar" in [p for m, p in captured_calls if m == "sendRichMessage"][-1]["rich_message"]["html"]

            # Focused SangMata commands (/check_name, /check_username, /allhistory) + Batch multi-target + Group /sg_on auto-alert
            post_upd({
                "update_id": 2026,
                "message": {
                    "message_id": 125,
                    "chat": {"id": 5137934602, "type": "private"},
                    "from": {"id": 5137934602, "first_name": "Luffy"},
                    "text": "/check_name 999888777",
                },
            })
            cname_html = [p for m, p in captured_calls if m == "sendRichMessage"][-1]["rich_message"]["html"]
            assert "Name History" in cname_html and "Username History" not in cname_html

            # Cross-account handle collision test: another user (888777666) taking @redhair_new!
            post_upd({
                "update_id": 2027,
                "message": {
                    "message_id": 126,
                    "chat": {"id": -100555666, "type": "supergroup", "title": "Grand Line"},
                    "from": {"id": 888777666, "first_name": "Clone", "username": "redhair_new", "is_bot": False},
                    "text": "hi",
                },
            })
            post_upd({
                "update_id": 2028,
                "message": {
                    "message_id": 127,
                    "chat": {"id": 5137934602, "type": "private"},
                    "from": {"id": 5137934602, "first_name": "Luffy"},
                    "text": "/check_username 999888777",
                },
            })
            cun_html = [p for m, p in captured_calls if m == "sendRichMessage"][-1]["rich_message"]["html"]
            assert "Collision Radar" in cun_html and "888777666" in cun_html

            # Free Batch ID Resolver (@username_to_id_bot Pro feature) via 2+ target message in DM
            post_upd({
                "update_id": 2029,
                "message": {
                    "message_id": 128,
                    "chat": {"id": 5137934602, "type": "private"},
                    "from": {"id": 5137934602, "first_name": "Luffy"},
                    "text": "999888777 888777666",
                },
            })
            batch_msg = [p for m, p in captured_calls if m == "sendRichMessage"][-1]
            assert "Batch ID &amp; Intel Resolver" in batch_msg["rich_message"]["html"]
            assert "batlook:999888777" in json.dumps(batch_msg["reply_markup"])

            # /sg_on Group Auto-Alert test
            post_upd({
                "update_id": 2030,
                "message": {
                    "message_id": 129,
                    "chat": {"id": -100555666, "type": "supergroup", "title": "Grand Line"},
                    "from": {"id": 5137934602, "first_name": "Luffy"},
                    "text": "/sg_on",
                },
            })
            post_upd({
                "update_id": 2031,
                "message": {
                    "message_id": 130,
                    "chat": {"id": -100555666, "type": "supergroup", "title": "Grand Line"},
                    "from": {"id": 888777666, "first_name": "Real Clone", "username": "redhair_new", "is_bot": False},
                    "text": "renamed!",
                },
            })
            assert "SangMata+ Live Change Detected" in [p for m, p in captured_calls if m == "sendMessage"][-1]["text"]

            post_upd({
                "update_id": 2025,
                "callback_query": {
                    "id": "cb_wtch_btn",
                    "from": {"id": 5137934602, "first_name": "Luffy"},
                    "message": {"message_id": 122, "chat": {"id": 5137934602, "type": "private"}},
                    "data": "wtch:user:999888777",
                },
            })
            assert "Live SangMata+ Watch" in [p for m, p in captured_calls if m == "sendMessage"][-1]["text"]

            # Old username lookup resolution via entity_history -> /api/intel/lookup resolves old @redhair_old to 999888777!
            old_lk = client.post("/api/intel/lookup", json={"target": "@redhair_old"}, headers=user_hdr)
            assert old_lk.status_code == 200 and old_lk.json()["ok"] is True
            assert old_lk.json()["intel"]["entity_id"] == 999888777 and len(old_lk.json()["history"]) >= 2

            # Deep History Mini App endpoint test
            dh = client.get("/api/intel/history/deep/999888777", headers=user_hdr)
            assert dh.status_code == 200 and dh.json()["ok"] is True

            # Watch toggle via Mini App API
            wr = client.post("/api/intel/watch", json={"entity_key": "user:999888777", "entity_id": 999888777, "full_name": "Emperor Shanks", "watch": True}, headers=user_hdr)
            assert wr.status_code == 200 and wr.json()["watched"] is True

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

            # 9. WhatIOwn & Left Channels RBAC + Separate Inactive + Rejoin Inline Buttons Tests
            assert client.get("/api/owner/whatiown", headers=user_hdr).status_code == 403
            assert client.post("/api/owner/whatiown/takeout", headers=user_hdr).status_code == 403
            assert client.post("/api/owner/whatiown/rejoin", json={"chat_id": -1001}, headers=user_hdr).status_code == 403

            orig_en_own = app_main.mtproto.enabled
            orig_scan_own = app_main.mtproto.scan_ownership
            app_main.mtproto.enabled = True
            async def mock_scan_own(force=False):
                return {
                    "ok": True, "latency_ms": 12, "takeout_scanned": False, "filtered_dead_count": 2,
                    "summary": {
                        "total": 4, "public_owned": 1, "private_owned": 1,
                        "inactive_owned": 1, "inactive_owned_public": 0, "inactive_owned_private": 1,
                        "left_owned": 1, "left_owned_public": 0, "left_owned_private": 1,
                        "admined": 0, "admined_active": 0, "admined_inactive": 0, "admined_left": 0, "public_slots_used": 1,
                    },
                    "items": [
                        {"chat_id": -100111, "raw_id": 111, "title": "Left Private Ch", "username": None, "kind": "channel", "visibility": "private", "role": "creator", "status": "left", "is_left": True, "members_count": 42, "created_str": "01 Jan 2025", "rights": ["👑 Full Creator"]},
                        {"chat_id": -100444, "raw_id": 444, "title": "Inactive Priv Grp", "username": None, "kind": "supergroup", "visibility": "private", "role": "creator", "status": "inactive", "is_left": False, "members_count": 12, "created_str": "04 Jan 2025", "rights": ["👑 Full Creator"]},
                        {"chat_id": -100222, "raw_id": 222, "title": "Public Ch", "username": "pub_ch", "kind": "channel", "visibility": "public", "role": "creator", "status": "active", "is_left": False, "members_count": 500, "created_str": "02 Jan 2025", "rights": ["👑 Full Creator"]},
                        {"chat_id": -100333, "raw_id": 333, "title": "Priv Grp", "username": None, "kind": "supergroup", "visibility": "private", "role": "creator", "status": "active", "is_left": False, "members_count": 15, "created_str": "03 Jan 2025", "rights": ["👑 Full Creator"]},
                    ],
                    "left_owned": [{"chat_id": -100111, "raw_id": 111, "title": "Left Private Ch", "username": None, "kind": "channel", "visibility": "private", "role": "creator", "status": "left", "is_left": True, "members_count": 42, "created_str": "01 Jan 2025", "rights": ["👑 Full Creator"]}],
                    "inactive_owned": [{"chat_id": -100444, "raw_id": 444, "title": "Inactive Priv Grp", "username": None, "kind": "supergroup", "visibility": "private", "role": "creator", "status": "inactive", "is_left": False, "members_count": 12, "created_str": "04 Jan 2025", "rights": ["👑 Full Creator"]}],
                    "public_owned": [{"chat_id": -100222, "raw_id": 222, "title": "Public Ch", "username": "pub_ch", "kind": "channel", "visibility": "public", "role": "creator", "status": "active", "is_left": False, "members_count": 500, "created_str": "02 Jan 2025", "rights": ["👑 Full Creator"]}],
                    "private_owned": [{"chat_id": -100333, "raw_id": 333, "title": "Priv Grp", "username": None, "kind": "supergroup", "visibility": "private", "role": "creator", "status": "active", "is_left": False, "members_count": 15, "created_str": "03 Jan 2025", "rights": ["👑 Full Creator"]}],
                    "admined": [],
                }
            app_main.mtproto.scan_ownership = mock_scan_own
            try:
                own_res = client.get("/api/owner/whatiown", headers=owner_hdr)
                assert own_res.status_code == 200 and own_res.json()["summary"]["left_owned"] == 1 and own_res.json()["summary"]["inactive_owned"] == 1

                # Non-owner gets Universal 7-Category Picker, NOT Owner's private chats!
                post_upd({
                    "update_id": 204,
                    "message": {
                        "message_id": 14,
                        "chat": {"id": 123456789, "type": "private"},
                        "from": {"id": 123456789, "first_name": "Guest"},
                        "text": "/whatiown",
                    },
                })
                guest_msg = [p for m, p in captured_calls if m == "sendRichMessage"][-1]
                assert "Left Private Ch" not in guest_msg["rich_message"]["html"]
                assert "Public Owned Channels" in json.dumps(guest_msg["reply_markup"])

                # Owner runs /leftowned -> proper inline Rejoin button, NO broken t.me/c/111 link!
                post_upd({
                    "update_id": 205,
                    "message": {
                        "message_id": 15,
                        "chat": {"id": 5137934602, "type": "private"},
                        "from": {"id": 5137934602, "first_name": "Luffy"},
                        "text": "/leftowned",
                    },
                })
                owner_msg = [p for m, p in captured_calls if m in ("sendRichMessage", "editMessageText")][-1]
                assert "Left Private Ch" in owner_msg["rich_message"]["html"]
                assert "t.me/c/111/1" not in owner_msg["rich_message"]["html"]
                mk_dump = json.dumps(owner_msg["reply_markup"])
                assert "worejoin:-100111:left:0" in mk_dump and "wo:inact:0" in mk_dump
                assert "Inactive Priv Grp" not in owner_msg["rich_message"]["html"]

                # Tap Inactive Owned tab -> shows ONLY Inactive Priv Grp (separated from Left!)
                post_upd({
                    "update_id": 206,
                    "callback_query": {
                        "id": "cb_inact",
                        "from": {"id": 5137934602, "first_name": "Luffy"},
                        "message": {"message_id": 100, "chat": {"id": 5137934602, "type": "private"}},
                        "data": "wo:inact:0",
                    },
                })
                inact_ed = [p for m, p in captured_calls if m == "editMessageText"][-1]
                assert "Inactive Priv Grp" in inact_ed["rich_message"]["html"]
                assert "Left Private Ch" not in inact_ed["rich_message"]["html"]

                # Tap Rejoin inline button -> calls mtproto.rejoin_channel(-100111) and updates message!
                orig_rj = app_main.mtproto.rejoin_channel
                rj_calls = []
                async def mock_rj(cid):
                    rj_calls.append(cid)
                    return {"ok": True, "chat_id": cid}
                app_main.mtproto.rejoin_channel = mock_rj
                try:
                    post_upd({
                        "update_id": 207,
                        "callback_query": {
                            "id": "cb_rj",
                            "from": {"id": 5137934602, "first_name": "Luffy"},
                            "message": {"message_id": 100, "chat": {"id": 5137934602, "type": "private"}},
                            "data": "worejoin:-100111:left:0",
                        },
                    })
                    assert rj_calls == [-100111]
                finally:
                    app_main.mtproto.rejoin_channel = orig_rj
            finally:
                app_main.mtproto.enabled = orig_en_own
                app_main.mtproto.scan_ownership = orig_scan_own

            # 12. Native <tg-slideshow> + Layer 220 Stars Level, Profile Music & Symmetrical Sections
            from app.renderers import build_intel_inline_markup, render_intel_rich_html
            rich_slide = render_intel_rich_html(
                {
                    "entity_type": "user",
                    "entity_id": 1293913826,
                    "full_name": "Ace",
                    "username": "FlAmE_GoD18",
                    "pfp_count": 7,
                    "rating_level": 7,
                    "rating_stars": 12500,
                    "rating_next_stars": 20000,
                    "saved_music": "YOASOBI — Idol (3:33)",
                    "gifts_policy": "Unique NFTs Only",
                    "stargifts_count": 14,
                    "emoji_status": "NFT: Plush Pepe",
                    "emoji_status_url": "https://t.me/nft/PlushPepe-1",
                    "accent_color": "Crimson (+Pattern)",
                    "profile_color": "Purple (+Pattern)",
                    "ttl_period": "7d",
                    "main_tab": "Gifts",
                    "active_stories": 2,
                    "has_stories": True,
                    "datacenter": "DC 5",
                    "region": "Asia-Pacific",
                },
                media_kind="slideshow",
                slide_count=4,
                pfp_total=7,
            )
            assert "<tg-slideshow>" in rich_slide and "<figcaption>" not in rich_slide
            assert 'tg://photo?id=s3' in rich_slide
            assert "Lvl 7" in rich_slide and "YOASOBI — Idol" in rich_slide and "Unique NFTs Only" in rich_slide
            assert "PlushPepe-1" in rich_slide and "Purple (+Pattern)" in rich_slide
            no_flip_mk = build_intel_inline_markup({"entity_id": 1293913826, "pfp_count": 7}, include_actions=True)
            assert "Prev" not in json.dumps(no_flip_mk) and "Next" not in json.dumps(no_flip_mk)

            ch_rich = render_intel_rich_html({
                "entity_type": "channel",
                "entity_id": -1001234567,
                "full_name": "Element Lab",
                "boost_level": 6,
                "boosts_applied": 31,
                "boosts_unrestrict": 5,
                "kicked_count": 14,
            })
            assert "Lvl 6" in ch_rich and "31 boosts" in ch_rich and "14" in ch_rich

            # 13. Clean Trust Score on normal public channel + zero fake Passive->Full history diffs + merged archive SangMata UI
            from app.intel import compute_risk_score
            from app.renderers import render_history_rich_html
            ch_rk = compute_risk_score({"entity_type": "channel", "username": "Manga_Galactic", "pfp_count": 1})
            assert ch_rk["score"] >= 65 and ch_rk["label"] in ("Clean", "High Trust"), ch_rk

            import asyncio as _aio
            async def _check_no_fake_diff():
                await app_main.db.record_passive_observation(-100777888, "channel", "Manga Galactic", "Manga_Galactic")
                snap_res = await app_main.db.save_snapshot_and_track_history({
                    "entity_type": "channel",
                    "entity_id": -100777888,
                    "full_name": "Manga Galactic",
                    "title": "Manga Galactic",
                    "username": "Manga_Galactic",
                    "bio": "All your favourite mangas",
                    "badges": ["Public"],
                    "pfp_count": 1,
                    "source": "Bot API + MTProto",
                })
                assert snap_res["new_changes"] == [], f"Unexpected noisy diff: {snap_res['new_changes']}"
            _aio.run(_check_no_fake_diff())

            hist_merged, _ = render_history_rich_html(
                "ORISS",
                8992881282,
                [{"field_name": "Status Badges", "old_value": "Passive Sighting", "new_value": "Standard", "detected_at": 1797550000}],
                archive_mentions=[
                    {"field": "Past Name", "value": "FOUNDER ROHAR PAY", "date": 1789043099, "chat": "@SangMata_BOT"},
                    {"field": "Archive Name", "value": "@@OrissPiro", "date": 1785836599, "chat": "ORISS GC"},
                    {"field": "Past @Handle", "value": "@FounderRoharPay", "date": 1789043099, "chat": "@SangMata_BOT"},
                    {"field": "Past @Handle", "value": "@RealOriss", "date": 1796876214, "chat": "@SangMata_BOT"},
                ],
                current_username="RealOriss",
            )
            assert "Status Badges" not in hist_merged and "Passive Sighting" not in hist_merged and "@@OrissPiro" not in hist_merged
            assert "FOUNDER ROHAR PAY" in hist_merged and "@FounderRoharPay" in hist_merged and "10 Dec 26 04:16" in hist_merged

            # 14. Alt/external account tapping Left Owned Vault gets clear Session Scope notice & safe picker
            post_upd({
                "update_id": 208,
                "message": {
                    "message_id": 20,
                    "chat": {"id": 5005777092, "type": "private"},
                    "from": {"id": 5005777092, "first_name": "Rias Gremory"},
                    "text": "👻 Left Owned Vault",
                },
            })
            alt_msg = [p for m, p in captured_calls if m == "sendRichMessage"][-1]
            assert "Connect String Session" in alt_msg["rich_message"]["html"] and "5005777092" in alt_msg["rich_message"]["html"]

            # 15. External viewer phone/contact privacy check (cannot leak owner's userbot phone or Mutual Contact badge)
            orig_mt_en = app_main.mtproto.enabled
            orig_insp = app_main.mtproto.inspect_peer
            app_main.intel_service.owner_id = 5137934602
            app_main.mtproto.enabled = True
            async def _mock_insp(tgt, bypass_cache=False):
                return {
                    "source": "Bot API + MTProto", "entity_type": "user", "entity_id": 5137934602,
                    "full_name": "Luffy", "username": "Monkey_D_luffy70", "all_usernames": ["Monkey_D_luffy70"],
                    "phone_number": "+919999999999", "badges": ["Mutual Contact"], "pfp_count": 2,
                }
            app_main.mtproto.inspect_peer = _mock_insp
            try:
                ext_r = _aio.run(app_main.intel_service.lookup(5137934602, actor_id=9999999))
                assert ext_r["intel"]["phone_number"] == "" and "Mutual Contact" not in ext_r["intel"]["badges"]
                own_r = _aio.run(app_main.intel_service.lookup(5137934602, actor_id=5137934602))
                assert own_r["intel"]["phone_number"] == "+919999999999" and "Mutual Contact" in own_r["intel"]["badges"]
            finally:
                app_main.mtproto.enabled = orig_mt_en
                app_main.mtproto.inspect_peer = orig_insp

            # 16. Encrypted Multi-User String Vault + Self-Delete + Owner Leave/Kick Controls
            app_main.db.set_vault_secret("super-secret-vault-key")
            raw_demo_sess = "BV_DEMO_" + ("X" * 90)
            _aio.run(app_main.db.save_user_session(5005777092, 5005777092, "Rias Gremory", "rias_alt", raw_demo_sess))
            raw_db_row = _aio.run(app_main.db._fetchone("SELECT enc_session FROM user_sessions WHERE user_id = ?", 5005777092))
            assert raw_db_row and raw_demo_sess not in raw_db_row["enc_session"]
            dec_row = _aio.run(app_main.db.get_user_session(5005777092))
            assert dec_row and dec_row["session_string"] == raw_demo_sess

            alt_hdr = {"X-Telegram-Init-Data": make_init_data(5005777092, "Rias Gremory")}
            assert client.get("/api/owner/vaults", headers=alt_hdr).status_code == 403
            assert client.post("/api/owner/vaults/kick", json={"target_user_id": 5005777092}, headers=alt_hdr).status_code == 403
            assert client.post("/api/owner/vaults/owner-leave", json={"action": "disable"}, headers=alt_hdr).status_code == 403

            orig_user_own = app_main.mtproto.scan_ownership_for_user
            async def _mock_u_own(u_id, s_str, force=False):
                return {"ok": True, "summary": {"total": 1, "left_owned": 1}, "items": [], "left_owned": []}
            app_main.mtproto.scan_ownership_for_user = _mock_u_own
            try:
                assert client.get("/api/owner/whatiown", headers=alt_hdr).status_code == 200
                ov_list = client.get("/api/owner/vaults", headers=owner_hdr).json()
                assert ov_list["ok"] and any(v["user_id"] == 5005777092 for v in ov_list["vaults"])
                # Alt user removes her own string
                del_res = client.post("/api/vault/delete", json={"revoke_telegram": False}, headers=alt_hdr).json()
                assert del_res["deleted"] is True
                assert client.get("/api/owner/whatiown", headers=alt_hdr).status_code == 403
                # Owner leaves primary string & re-enables
                lv = client.post("/api/owner/vaults/owner-leave", json={"action": "disable"}, headers=owner_hdr).json()
                assert lv["owner_disabled"] is True and app_main.mtproto.owner_disabled is True
                re = client.post("/api/owner/vaults/owner-leave", json={"action": "enable"}, headers=owner_hdr).json()
                assert re["owner_disabled"] is False and app_main.mtproto.owner_disabled is False
            finally:
                app_main.mtproto.scan_ownership_for_user = orig_user_own

            # 17. True Channel Creation Date (beat join-date Channel.date) + Pre-fix Bio noise cleanup
            from app.mtproto import resolve_true_channel_creation
            ts_op, str_op, ex_op = resolve_true_channel_creation(1961808064, 1790736736, first_msg_id=1, first_msg_ts=1684756955)
            assert ts_op == 1684756955 and "22 May 2023" in str_op and ex_op is True
            ts_wiped, str_wiped, ex_wiped = resolve_true_channel_creation(1961808064, 1790736736, first_msg_id=900, first_msg_ts=1750000000)
            assert "2023" in str_wiped and "2026" not in str_wiped and ex_wiped is False
            ts_el, str_el, ex_el = resolve_true_channel_creation(3345076211, 1765115836, first_msg_id=1, first_msg_ts=1765115836)
            assert ts_el == 1765115836 and "07 Dec 2025" in str_el and ex_el is True

            async def _check_hist_cleanup():
                await app_main.db._exec(
                    "INSERT INTO entity_history (entity_key, entity_id, field_name, old_value, new_value, detected_at) VALUES (?, ?, ?, ?, ?, ?)",
                    "channel:-1001961808064", -1001961808064, "Bio", "", "Fake initial bio", 1797552391.9,
                )
                await app_main.db.close()
                await app_main.db.init()
                rows = await app_main.db.get_history(entity_id=-1001961808064)
                assert rows == [], f"Expected bogus pre-fix Bio diff deleted, got {rows}"
            _aio.run(_check_hist_cleanup())
        finally:
            app_main.bot_api.call = orig_call
            app_main.bot_api.download_file_by_id = orig_dl
            app_main.bot_api._post_rich = orig_post_rich

    os.remove(tmp_db.name)
    print("[PASS] All FastAPI, Security, Webhook, Parser, Shared-Peer, and Mini App API tests passed!")


if __name__ == "__main__":
    run_tests()
