import asyncio
import time
from pathlib import Path
from typing import Any

from app.bot_api import BotApiClient
from app.config import Settings
from app.db import Database
from app.intel import IntelligenceService, build_entity_vcard, lookup_phone_meta
from app.mtproto import DC_REGIONS, DC_REGION_SHORT, MtprotoBridge, decode_bot_file_id_dc
from app.renderers import (
    _esc,
    build_intel_inline_markup,
    build_peer_picker_keyboard,
    render_compare_rich_html,
    render_geo_rich_html,
    render_history_rich_html,
    render_intel_compact_html,
    render_intel_fallback_html,
    render_intel_rich_html,
    render_risk_rich_html,
)


class BotRouter:
    """Routes Telegram Bot API 10.5 Webhook / Polling Updates."""

    def __init__(
        self,
        settings: Settings,
        bot_api: BotApiClient,
        mtproto: MtprotoBridge,
        intel: IntelligenceService,
        db: Database,
        bot_username: str = "GalacticIntel_bot",
    ):
        self.settings = settings
        self.bot_api = bot_api
        self.mtproto = mtproto
        self.intel = intel
        self.db = db
        self.bot_username = bot_username
        self._assets_dir = Path(__file__).resolve().parent.parent / "web" / "assets"
        self._cached_hero_fid: str | None = None
        self._cached_hero_tag: str = ""

    async def handle_update(self, upd: dict[str, Any]) -> None:
        if "message" in upd:
            await self._on_message(upd["message"])
        elif "callback_query" in upd:
            await self._on_callback(upd["callback_query"])
        elif "inline_query" in upd:
            await self._on_inline(upd["inline_query"])

    async def _send_intel_card(
        self,
        chat_id: int,
        res: dict[str, Any],
        reply_to_id: int | None = None,
        thread_id: int | None = None,
        ephemeral_params: dict[str, Any] | None = None,
        is_group: bool = False,
    ) -> None:
        if not res.get("ok"):
            err = _esc(res.get("error") or "Entity not found.")
            rich_err = (
                f"<h3>⚠️ Entity Lookup Failed</h3>"
                f"<table bordered striped compact><tr><th>Target</th><td><code>{_esc(res.get('target', '?'))}</code></td></tr>"
                f"<tr><th>Reason</th><td>{err}</td></tr></table>"
            )
            await self.bot_api.send_rich_message(
                chat_id=chat_id,
                html_body=rich_err,
                fallback_html=f"⚠️ <b>Lookup Failed:</b> {err}",
                reply_to_message_id=reply_to_id,
                message_thread_id=thread_id,
                ephemeral_params=ephemeral_params,
            )
            return

        data = res["intel"]
        rich = render_intel_rich_html(data, res.get("history"), res.get("new_changes"), self.bot_username)
        fallback = render_intel_fallback_html(data, self.bot_username)
        markup = build_intel_inline_markup(
            data,
            public_url="" if is_group else self.settings.public_url,
            include_actions=True,
        )
        await self.bot_api.send_rich_message(
            chat_id=chat_id,
            html_body=rich,
            fallback_html=fallback,
            reply_markup=markup,
            reply_to_message_id=reply_to_id,
            message_thread_id=thread_id,
            ephemeral_params=ephemeral_params,
        )

    async def _on_message(self, msg: dict[str, Any]) -> None:
        chat = msg.get("chat") or {}
        chat_id = chat.get("id")
        chat_type = chat.get("type", "private")
        is_private = chat_type == "private"
        thread_id = msg.get("message_thread_id")
        msg_id = msg.get("message_id")
        sender = msg.get("from") or {}
        uid = sender.get("id")
        if not chat_id or not uid:
            return

        await self.db.touch_user(uid, sender.get("first_name", ""), sender.get("username", ""), inc_lookup=False)
        if not is_private:
            await self.db.touch_group(chat_id, chat.get("title", ""), chat_type, chat.get("username", ""))

        banned, reason = await self.db.is_user_banned(uid)
        if banned and uid not in self.settings.admin_ids:
            if is_private:
                await self.bot_api.send_message(chat_id, f"🚫 <b>Access Restricted</b>\nReason: {_esc(reason or 'Policy violation')}")
            return

        bot_settings = await self.db.get_settings()
        if not is_private and bot_settings.get("GROUP_LOOKUP_ENABLED", "true") != "true":
            return

        ephemeral_group = (
            {"receiver_user_id": uid}
            if (not is_private and bot_settings.get("EPHEMERAL_GROUP_REPLIES", "true") == "true")
            else None
        )

        # 1. ReplyKeyboard Picker responses (extract full SharedUser/ChatShared hint + photo DC!)
        if "users_shared" in msg:
            us = msg["users_shared"]
            req_id = us.get("request_id")
            is_bot_pick = req_id == 2
            picked = us.get("users") or [{"user_id": i} for i in (us.get("user_ids") or [])]
            for item in picked[:3]:
                tid = item.get("user_id")
                if not tid:
                    continue
                fname = " ".join(p for p in [item.get("first_name", ""), item.get("last_name", "")] if p).strip()
                un = (item.get("username") or "").lstrip("@")
                photos = item.get("photo") or []
                best_fid = photos[-1].get("file_id") if photos else None
                dc_dec = decode_bot_file_id_dc(best_fid)
                hint = {
                    "source": "Telegram Shared Picker",
                    "entity_type": "bot" if is_bot_pick else "user",
                    "entity_id": tid,
                    "peer_id": tid,
                    "title": fname or (f"@{un}" if un else f"User {tid}"),
                    "full_name": fname or (f"@{un}" if un else f"User {tid}"),
                    "first_name": item.get("first_name", ""),
                    "last_name": item.get("last_name", ""),
                    "username": un or None,
                    "all_usernames": [un] if un else [],
                    "dc_id": dc_dec,
                    "datacenter": DC_REGIONS.get(dc_dec, "Shared Picker (Limited Privacy)"),
                    "region": DC_REGION_SHORT.get(dc_dec, "Telegram CDN" if dc_dec else "Private"),
                    "pfp_count": 1 if best_fid else 0,
                    "shared_photo_file_id": best_fid,
                    "badges": ["Bot" if is_bot_pick else "Shared User"] + (["Public"] if un else ["Private ID"]),
                    "is_bot": is_bot_pick,
                }
                lookup_q: str | int = un if un else tid
                res = await self.intel.lookup(lookup_q, actor_id=uid, fallback_hint=hint)
                await self.db.touch_user(uid, inc_lookup=True)
                await self._send_intel_card(chat_id, res, reply_to_id=msg_id, is_group=not is_private)
            return

        if "chat_shared" in msg:
            cs = msg["chat_shared"]
            cid = cs.get("chat_id")
            if cid:
                req_id = cs.get("request_id")
                etype = "channel" if req_id == 4 else "group"
                un = (cs.get("username") or "").lstrip("@")
                title = cs.get("title") or (f"@{un}" if un else f"Chat {cid}")
                photos = cs.get("photo") or []
                best_fid = photos[-1].get("file_id") if photos else None
                dc_dec = decode_bot_file_id_dc(best_fid)
                hint = {
                    "source": "Telegram Shared Chat Picker",
                    "entity_type": etype,
                    "entity_id": cid,
                    "peer_id": abs(int(str(cid).replace("-100", ""))),
                    "title": title,
                    "full_name": title,
                    "username": un or None,
                    "all_usernames": [un] if un else [],
                    "dc_id": dc_dec,
                    "datacenter": DC_REGIONS.get(dc_dec, "Shared Chat Picker"),
                    "region": DC_REGION_SHORT.get(dc_dec, "Telegram CDN" if dc_dec else "Private"),
                    "pfp_count": 1 if best_fid else 0,
                    "shared_photo_file_id": best_fid,
                    "badges": ["Channel" if etype == "channel" else "Group"] + (["Public"] if un else ["Private Chat"]),
                }
                lookup_q = un if un else cid
                res = await self.intel.lookup(lookup_q, actor_id=uid, fallback_hint=hint)
                await self.db.touch_user(uid, inc_lookup=True)
                await self._send_intel_card(chat_id, res, reply_to_id=msg_id, is_group=not is_private)
            return

        # 2. Shared Contact / vCard
        if "contact" in msg:
            c = msg["contact"]
            phone = c.get("phone_number", "")
            if not phone.startswith("+") and phone:
                phone = "+" + phone
            p_meta = lookup_phone_meta(phone) if phone else {}
            fname = " ".join(p for p in [c.get("first_name", ""), c.get("last_name", "")] if p).strip() or "Contact"
            cuid = c.get("user_id")
            await self.db.save_contact({
                "contact_key": f"c:{cuid or phone}",
                "contact_user_id": cuid,
                "full_name": fname,
                "phone_number": phone,
                "username": None,
                "country": p_meta.get("country", "Unknown"),
                "vcard_raw": c.get("vcard") or f"BEGIN:VCARD\nVERSION:3.0\nFN:{fname}\nTEL:{phone}\nEND:VCARD",
                "saved_by": uid,
            })
            if cuid:
                hint = {
                    "entity_type": "user",
                    "entity_id": cuid,
                    "full_name": fname,
                    "phone_number": phone,
                    "source": "Shared Contact + Hybrid",
                    "badges": ["Contact"],
                }
                res = await self.intel.lookup(cuid, actor_id=uid, fallback_hint=hint)
                if res.get("ok") and phone and not res["intel"].get("phone_number") and not res["intel"].get("phone_hidden_by_admin"):
                    res["intel"]["phone_number"] = phone
                await self._send_intel_card(chat_id, res, reply_to_id=msg_id, is_group=not is_private)
            else:
                res = {"ok": True, "intel": {**p_meta, "full_name": fname}, "history": [], "new_changes": []}
                await self._send_intel_card(chat_id, res, reply_to_id=msg_id, is_group=not is_private)
            return

        # 3. Location / Venue
        if "location" in msg:
            loc = msg["location"]
            venue_title = (msg.get("venue") or {}).get("title", "")
            rich, fb, mk = render_geo_rich_html(loc["latitude"], loc["longitude"], venue_title, self.bot_username)
            await self.bot_api.send_rich_message(chat_id, rich, fb, reply_markup=mk, reply_to_message_id=msg_id)
            return

        # 4. Forwarded Message inspection (private DM only to avoid group spam)
        if is_private and "forward_origin" in msg and not (msg.get("text") or "").startswith("/"):
            await self._handle_forward_origin(chat_id, msg_id, uid, msg["forward_origin"])
            return

        text = (msg.get("text") or msg.get("caption") or "").strip()
        if not text:
            return

        # Strip @botusername suffix in groups
        cmd_word = text.split()[0]
        if "@" in cmd_word:
            cmd_base, cmd_bot = cmd_word.split("@", 1)
            if cmd_bot.lower() != self.bot_username.lower():
                return
        else:
            cmd_base = cmd_word

        cmd_lower = cmd_base.lower()
        rest = text[len(cmd_word):].strip()

        if cmd_lower == "/start":
            if rest.startswith("info_"):
                target = rest[len("info_"):]
                res = await self.intel.lookup(target, actor_id=uid)
                await self._send_intel_card(chat_id, res, reply_to_id=msg_id, is_group=not is_private)
                return
            await self._handle_start(chat_id, msg_id, sender, is_private)
            return

        if cmd_lower == "/help":
            await self._handle_help(chat_id, msg_id, thread_id, ephemeral_group)
            return

        if cmd_lower == "/id":
            await self._handle_id(chat_id, msg, uid, thread_id, ephemeral_group)
            return

        if cmd_lower == "/settings":
            await self._handle_settings_cmd(chat_id, uid, msg_id)
            return

        if cmd_lower in ("/ping", "/speed"):
            t_p = time.perf_counter()
            stats = await self.db.get_stats()
            db_ms = max(1, round((time.perf_counter() - t_p) * 1000))
            warm_age = (
                f"{int(time.time() - self.mtproto._last_warm_ts)}s ago"
                if self.mtproto._last_warm_ts
                else "Pending"
            )
            rich = (
                f"<h3>⚡ Galactic Telemetry &amp; Speed</h3>"
                f"<table bordered striped compact>"
                f"<tr><th>Subsystem</th><th>Status</th></tr>"
                f"<tr><td>🚀 Engine</td><td><b>FastAPI + Bot API 10.5 Rich HTML</b></td></tr>"
                f"<tr><td>🔌 MTProto Bridge</td><td>{'🟢 Active' if self.mtproto.enabled else '⚪ Disabled'} (Warm: {warm_age})</td></tr>"
                f"<tr><td>🗄️ Database</td><td>{'🐘 Postgres' if self.db.is_pg else '📦 SQLite'} · <code>{db_ms} ms</code></td></tr>"
                f"<tr><td>🧠 Memory Cache</td><td><code>{len(self.mtproto._cache)}</code> hot peers</td></tr>"
                f"<tr><td>📊 Tracked Archive</td><td><code>{stats.get('entity_snapshots', 0)}</code> snapshots · <code>{stats.get('entity_history', 0)}</code> changes</td></tr>"
                f"</table>"
                f"<footer>🌌 @{_esc(self.bot_username)} · High-Speed Node</footer>"
            )
            fb = f"⚡ <b>Pong!</b> DB: <code>{db_ms} ms</code> · Hot Peers: <code>{len(self.mtproto._cache)}</code> · Snapshots: <code>{stats.get('entity_snapshots', 0)}</code>"
            await self.bot_api.send_rich_message(chat_id, rich, fb, reply_to_message_id=msg_id, message_thread_id=thread_id, ephemeral_params=ephemeral_group)
            return

        if cmd_lower == "/vcard":
            target, hint = self._extract_reply_target_and_hint(msg)
            target_q = rest or target or str(uid)
            res = await self.intel.lookup(target_q, actor_id=uid, fallback_hint=hint)
            if not res.get("ok"):
                await self.bot_api.send_message(chat_id, f"⚠️ {_esc(res.get('error'))}", reply_to_message_id=msg_id)
                return
            vcf = build_entity_vcard(res["intel"]).encode("utf-8")
            eid = res["intel"].get("entity_id") or "contact"
            await self.bot_api.send_document_bytes(
                chat_id, vcf, f"galactic_{eid}.vcf",
                caption=f"📇 <b>vCard Export</b> — {_esc(res['intel'].get('full_name'))}",
                reply_to_message_id=msg_id,
            )
            return

        if cmd_lower == "/compare":
            parts = rest.split()
            if len(parts) < 2:
                await self.bot_api.send_message(chat_id, "⚖️ <b>Usage:</b> <code>/compare @user1 @user2</code> or IDs", reply_to_message_id=msg_id)
                return
            cmp_res = await self.intel.compare(parts[0], parts[1], actor_id=uid)
            if not cmp_res.get("ok"):
                await self.bot_api.send_message(chat_id, f"⚠️ {_esc(cmp_res.get('error'))}", reply_to_message_id=msg_id)
                return
            rich, fb = render_compare_rich_html(cmp_res, self.bot_username)
            await self.bot_api.send_rich_message(chat_id, rich, fb, reply_to_message_id=msg_id, message_thread_id=thread_id, ephemeral_params=ephemeral_group)
            return

        if cmd_lower == "/history":
            rep_t, hint = self._extract_reply_target_and_hint(msg)
            target = rest or rep_t or str(uid)
            res = await self.intel.lookup(target, actor_id=uid, fallback_hint=hint)
            if not res.get("ok"):
                await self.bot_api.send_message(chat_id, f"⚠️ {_esc(res.get('error'))}", reply_to_message_id=msg_id)
                return
            data = res["intel"]
            rich, fb = render_history_rich_html(data.get("full_name", target), data.get("entity_id") or target, res.get("history") or [], self.bot_username)
            await self.bot_api.send_rich_message(chat_id, rich, fb, reply_to_message_id=msg_id, message_thread_id=thread_id, ephemeral_params=ephemeral_group)
            return

        if cmd_lower == "/risk":
            rep_t, hint = self._extract_reply_target_and_hint(msg)
            target = rest or rep_t or str(uid)
            res = await self.intel.lookup(target, actor_id=uid, fallback_hint=hint)
            if not res.get("ok"):
                await self.bot_api.send_message(chat_id, f"⚠️ {_esc(res.get('error'))}", reply_to_message_id=msg_id)
                return
            rich, fb = render_risk_rich_html(res["intel"], self.bot_username)
            await self.bot_api.send_rich_message(chat_id, rich, fb, reply_to_message_id=msg_id, message_thread_id=thread_id, ephemeral_params=ephemeral_group)
            return

        if cmd_lower == "/pfp":
            rep_t, _ = self._extract_reply_target_and_hint(msg)
            target = rest or rep_t or str(uid)
            await self._deliver_pfps(chat_id, target, msg_id)
            return

        if cmd_lower == "/info":
            rep_t, hint = self._extract_reply_target_and_hint(msg)
            target = rest or rep_t or str(uid)
            if not rest and not rep_t:
                hint = self._hint_from_tg_user(sender)
            await self.db.touch_user(uid, inc_lookup=True)
            res = await self.intel.lookup(target, actor_id=uid, fallback_hint=hint)
            await self._send_intel_card(chat_id, res, reply_to_id=msg_id, thread_id=thread_id, ephemeral_params=ephemeral_group, is_group=not is_private)
            return

        # Plain DM lookups (no /command needed)
        if is_private:
            if "my intel" in text.lower():
                await self.db.touch_user(uid, inc_lookup=True)
                res = await self.intel.lookup(uid, actor_id=uid, fallback_hint=self._hint_from_tg_user(sender))
                await self._send_intel_card(chat_id, res, reply_to_id=msg_id, is_group=False)
                return
            await self.db.touch_user(uid, inc_lookup=True)
            res = await self.intel.lookup(text, actor_id=uid)
            await self._send_intel_card(chat_id, res, reply_to_id=msg_id, is_group=False)

    def _hint_from_tg_user(self, u: dict[str, Any]) -> dict[str, Any]:
        uid = u.get("id")
        is_bot = bool(u.get("is_bot"))
        fname = " ".join(p for p in [u.get("first_name", ""), u.get("last_name", "")] if p).strip()
        un = (u.get("username") or "").lstrip("@")
        badges = []
        if u.get("is_premium"):
            badges.append("Premium")
        if is_bot:
            badges.append("Bot")
        return {
            "source": "Telegram Message Context",
            "entity_type": "bot" if is_bot else "user",
            "entity_id": uid,
            "peer_id": uid,
            "title": fname or f"User {uid}",
            "full_name": fname or f"User {uid}",
            "first_name": u.get("first_name", ""),
            "last_name": u.get("last_name", ""),
            "username": un or None,
            "all_usernames": [un] if un else [],
            "lang_code": u.get("language_code"),
            "is_premium": bool(u.get("is_premium")),
            "is_bot": is_bot,
            "badges": badges or ["User"],
            "datacenter": "Telegram Context",
            "region": "Unknown",
            "pfp_count": 0,
        }

    def _extract_reply_target_and_hint(self, msg: dict[str, Any]) -> tuple[str | None, dict[str, Any] | None]:
        rep = msg.get("reply_to_message")
        if not rep:
            return None, None
        fo = rep.get("forward_origin") or {}
        if fo.get("sender_user"):
            su = fo["sender_user"]
            return str(su.get("username") or su["id"]), self._hint_from_tg_user(su)
        if fo.get("chat"):
            ch = fo["chat"]
            return str(ch.get("username") or ch["id"]), {"entity_type": ch.get("type", "group"), "entity_id": ch["id"], "full_name": ch.get("title", "Chat"), "title": ch.get("title", "Chat"), "username": ch.get("username")}
        if fo.get("sender_chat"):
            sc = fo["sender_chat"]
            return str(sc.get("username") or sc["id"]), {"entity_type": sc.get("type", "channel"), "entity_id": sc["id"], "full_name": sc.get("title", "Channel"), "title": sc.get("title", "Channel"), "username": sc.get("username")}
        if rep.get("sender_chat"):
            sc = rep["sender_chat"]
            return str(sc.get("username") or sc["id"]), {"entity_type": sc.get("type", "channel"), "entity_id": sc["id"], "full_name": sc.get("title", "Chat"), "title": sc.get("title", "Chat"), "username": sc.get("username")}
        if rep.get("from"):
            fu = rep["from"]
            return str(fu.get("username") or fu["id"]), self._hint_from_tg_user(fu)
        return None, None

    async def _handle_forward_origin(self, chat_id: int, msg_id: int, actor_id: int, fo: dict[str, Any]) -> None:
        ftype = fo.get("type")
        if ftype == "user" and fo.get("sender_user"):
            su = fo["sender_user"]
            t_q = su.get("username") or su["id"]
            res = await self.intel.lookup(t_q, actor_id=actor_id, fallback_hint=self._hint_from_tg_user(su))
            await self._send_intel_card(chat_id, res, reply_to_id=msg_id)
        elif ftype in ("chat", "channel"):
            ch = fo.get("chat") or fo.get("sender_chat") or {}
            if ch.get("id"):
                t_q = ch.get("username") or ch["id"]
                hint = {"entity_type": ch.get("type", ftype), "entity_id": ch["id"], "full_name": ch.get("title", "Channel"), "title": ch.get("title", "Channel"), "username": ch.get("username")}
                res = await self.intel.lookup(t_q, actor_id=actor_id, fallback_hint=hint)
                await self._send_intel_card(chat_id, res, reply_to_id=msg_id)
        elif ftype == "hidden_user":
            name = fo.get("sender_user_name", "Hidden User")
            dt = fo.get("date")
            rich = (
                f"<h3>🔒 Forwarded Message — Hidden Identity</h3>"
                f"<table bordered striped compact>"
                f"<tr><th>Display Name</th><td>{_esc(name)}</td></tr>"
                f"<tr><th>Privacy</th><td>User enabled <b>Private Forwards</b> — Telegram hides their numeric User ID.</td></tr>"
                f"<tr><th>Original Date</th><td><code>{dt}</code></td></tr>"
                f"</table>"
            )
            await self.bot_api.send_rich_message(chat_id, rich, f"🔒 <b>Hidden Forward:</b> {_esc(name)}", reply_to_message_id=msg_id)

    async def _send_start_hero_animation(self, chat_id: int, sender: dict[str, Any], msg_id: int) -> None:
        hero_path = self._assets_dir / "hero_welcome.mp4"
        if not hero_path.is_file():
            return
        name = _esc(sender.get("first_name") or "Explorer")
        tag = str(hero_path.stat().st_size)
        caption = (
            f"✦ <b>GALACTIC INTEL OBSERVATORY</b> ✦\n"
            f"Welcome aboard, <b>{name}</b>!\n\n"
            f"◈ <i>Anime-Powered OSINT · Bot API 10.5 · Hybrid MTProto</i>\n"
            f"Send any <code>@username</code>, numeric ID, <code>-100chat</code>, "
            f"<code>t.me/link</code>, forward, or <code>+phone</code>."
        )
        inline_rows: list[list[dict[str, Any]]] = []
        row1: list[dict[str, Any]] = [
            {"text": "🪪 Scan My Intel", "callback_data": "self_intel", "style": "primary"},
            {"text": "🔎 Try Inline", "switch_inline_query_current_chat": "/info", "style": "success"},
        ]
        inline_rows.append(row1)
        if self.settings.public_url:
            inline_rows.append([
                {"text": "🌌 Launch Anime Galactic Studio", "web_app": {"url": self.settings.public_url}, "style": "primary"}
            ])
        markup = {"inline_keyboard": inline_rows}

        # Check memory or persisted DB cache for instant Telegram file_id delivery
        cached_fid = self._cached_hero_fid if self._cached_hero_tag == tag else None
        if not cached_fid:
            saved = (await self.db.get_settings()).get("HERO_ANIM_FILE_ID", "")
            if saved.startswith(f"{tag}:"):
                cached_fid = saved.split(":", 1)[1]
                self._cached_hero_fid = cached_fid
                self._cached_hero_tag = tag

        if cached_fid:
            res = await self.bot_api.send_animation(
                chat_id, cached_fid, caption=caption, reply_markup=markup, reply_to_message_id=msg_id
            )
            if res.get("ok"):
                return

        res = await self.bot_api.send_animation(
            chat_id,
            hero_path.read_bytes(),
            caption=caption,
            filename="galactic_observatory.mp4",
            reply_markup=markup,
            reply_to_message_id=msg_id,
            width=960,
            height=540,
        )
        if res.get("ok"):
            anim_obj = (res.get("result") or {}).get("animation") or (res.get("result") or {}).get("video") or {}
            fid = anim_obj.get("file_id")
            if fid:
                self._cached_hero_fid = fid
                self._cached_hero_tag = tag
                await self.db.set_setting("HERO_ANIM_FILE_ID", f"{tag}:{fid}")

    async def _handle_start(self, chat_id: int, msg_id: int, sender: dict[str, Any], is_private: bool) -> None:
        name = _esc(sender.get("first_name") or "Explorer")
        if is_private:
            await self._send_start_hero_animation(chat_id, sender, msg_id)

        rich = (
            f"<h3>🌌 Celestial Command Deck</h3>"
            f"<p>Ready for <b>{name}</b> · Pick any target below or paste an identifier.</p>"
            f"<table bordered striped compact>"
            f"<tr><th>✦ Module</th><th>◈ Intelligence Scope</th></tr>"
            f"<tr><td>🎯 Colored Picker</td><td>User, Bot, Group, Forum, Channel, Contact or Location</td></tr>"
            f"<tr><td>⚡ Live Dossier</td><td>Datacenter, Creation Age, Star Gifts, Common Chats, Bio</td></tr>"
            f"<tr><td>🕰️ Change Radar</td><td><code>/history</code> tracks Name, @Username &amp; Bio edits</td></tr>"
            f"<tr><td>⚖️ Compare &amp; Risk</td><td><code>/compare @a @b</code> · <code>/risk</code> · <code>/pfp</code> · <code>/vcard</code></td></tr>"
            f"</table>"
            f"<footer>🌌 @{_esc(self.bot_username)} · Hybrid Intelligence Engine</footer>"
        )
        fb = (
            f"🌌 <b>Galactic Intel Command Deck</b>\n"
            f"Use the colored buttons below or send any <code>@username</code>, ID, link, forward, or <code>+phone</code>."
        )
        kb = build_peer_picker_keyboard(self.settings.public_url) if is_private else None
        await self.bot_api.send_rich_message(
            chat_id,
            rich,
            fb,
            reply_markup=kb,
            reply_to_message_id=None if is_private else msg_id,
        )

    async def _handle_help(self, chat_id: int, msg_id: int, thread_id: int | None, ephem: dict[str, Any] | None) -> None:
        rich = (
            f"<h3>📖 Galactic Intel Bot — Reference</h3>"
            f"<table bordered striped compact>"
            f"<tr><th>Command</th><th>Function</th></tr>"
            f"<tr><td><code>/start</code></td><td>Open Colored Peer Picker &amp; Studio</td></tr>"
            f"<tr><td><code>/info [target]</code></td><td>Full Dossier (DC, Age, Badges, Gifts, Bio)</td></tr>"
            f"<tr><td><code>/id</code></td><td>Chat, Topic, User, Reply &amp; Forward IDs</td></tr>"
            f"<tr><td><code>/compare a b</code></td><td>Compare 2 Users, Bots, or Channels</td></tr>"
            f"<tr><td><code>/history [target]</code></td><td>Name, @Username &amp; Bio Change Log</td></tr>"
            f"<tr><td><code>/risk [target]</code></td><td>Trust &amp; Risk Score (0–100) Radar</td></tr>"
            f"<tr><td><code>/pfp [target]</code></td><td>Download Multi-PFP HD Gallery</td></tr>"
            f"<tr><td><code>/vcard [target]</code></td><td>Export Downloadable .vcf Contact Card</td></tr>"
            f"<tr><td><code>/ping</code></td><td>Live Bot, MTProto &amp; DB Latency Check</td></tr>"
            f"</table>"
            f"<p>Inline Mode: Type <code>@{_esc(self.bot_username)} @username</code> in any chat!</p>"
        )
        fb = (
            f"📖 <b>Galactic Intel Commands</b>\n"
            f"• <code>/info [target]</code> — Full Intelligence\n"
            f"• <code>/id</code> — Quick IDs\n"
            f"• <code>/compare @a @b</code> — Side-by-side compare\n"
            f"• <code>/history [target]</code> — Change timeline\n"
            f"• <code>/risk [target]</code> — Trust Score 0-100\n"
            f"• <code>/pfp [target]</code> — Download HD PFPs"
        )
        rows = [
            [{"text": "🔎 Try Inline Search", "switch_inline_query_current_chat": "/info", "style": "success"}]
        ]
        if self.settings.public_url:
            rows[0].insert(0, {"text": "🌌 Open Galactic Studio", "web_app": {"url": self.settings.public_url}, "style": "primary"})
        await self.bot_api.send_rich_message(
            chat_id,
            rich,
            fb,
            reply_markup={"inline_keyboard": rows},
            reply_to_message_id=msg_id,
            message_thread_id=thread_id,
            ephemeral_params=ephem,
        )

    async def _handle_id(self, chat_id: int, msg: dict[str, Any], uid: int, thread_id: int | None, ephem: dict[str, Any] | None) -> None:
        rows = [
            f"<tr><td><b>Your User ID</b></td><td><code>{uid}</code></td></tr>",
            f"<tr><td><b>Chat ID</b></td><td><code>{chat_id}</code></td></tr>",
            f"<tr><td><b>Message ID</b></td><td><code>{msg.get('message_id')}</code></td></tr>",
        ]
        if thread_id:
            rows.append(f"<tr><td><b>Topic Thread ID</b></td><td><code>{thread_id}</code></td></tr>")
        rep = msg.get("reply_to_message")
        copy_target = str(chat_id)
        if rep:
            if rep.get("from"):
                rid = rep["from"]["id"]
                rows.append(f"<tr><td><b>Replied User ID</b></td><td><code>{rid}</code></td></tr>")
                copy_target = str(rid)
            if rep.get("forward_origin"):
                fo = rep["forward_origin"]
                fid = (fo.get("sender_user") or fo.get("chat") or fo.get("sender_chat") or {}).get("id")
                if fid:
                    rows.append(f"<tr><td><b>Forward Origin ID</b></td><td><code>{fid}</code></td></tr>")
                    copy_target = str(fid)

        rich = f"<h3>🆔 Quick ID Extractor</h3><table bordered striped compact><tr><th>Entity</th><th>ID</th></tr>{''.join(rows)}</table>"
        fb = f"🆔 <b>Quick IDs</b>\n• You: <code>{uid}</code>\n• Chat: <code>{chat_id}</code>"
        mk = {"inline_keyboard": [[{"text": f"📋 Copy {copy_target}", "copy_text": {"text": copy_target}, "style": "success"}]]}
        await self.bot_api.send_rich_message(chat_id, rich, fb, reply_markup=mk, reply_to_message_id=msg.get("message_id"), message_thread_id=thread_id, ephemeral_params=ephem)

    async def _handle_settings_cmd(self, chat_id: int, uid: int, msg_id: int) -> None:
        if uid not in self.settings.admin_ids:
            await self.bot_api.send_message(chat_id, "🔒 Admin access only.", reply_to_message_id=msg_id)
            return
        if not self.settings.public_url:
            await self.bot_api.send_message(chat_id, "⚠️ <code>PUBLIC_URL</code> not set yet.", reply_to_message_id=msg_id)
            return
        mk = {"inline_keyboard": [[{"text": "👑 Open Control Studio", "web_app": {"url": f"{self.settings.public_url}?tab=admin"}, "style": "primary"}]]}
        await self.bot_api.send_message(chat_id, "👑 <b>Galactic Admin Control Studio</b>", reply_markup=mk, reply_to_message_id=msg_id)

    async def _deliver_pfps(self, chat_id: int, target: str | int, reply_to_id: int | None = None) -> None:
        settings = await self.db.get_settings()
        max_n = max(1, min(10, int(settings.get("MULTI_PFP_MAX", "5") or "5")))
        target_arg: str | int = int(target) if isinstance(target, str) and target.lstrip("-").isdigit() else str(target).lstrip("@")

        photos = await self.mtproto.download_pfps(target_arg, limit=max_n)
        if not photos and isinstance(target_arg, int) and target_arg > 0:
            # Bot API fallback for single/latest PFP
            ph = await self.bot_api.call("getUserProfilePhotos", {"user_id": target_arg, "limit": 1})
            if ph.get("ok") and ph["result"].get("photos"):
                fid = ph["result"]["photos"][0][-1]["file_id"]
                downloaded = await self.bot_api.download_file_by_id(fid)
                if downloaded:
                    photos = [(downloaded[0], "pfp_1.jpg")]

        if not photos:
            # Shared Picker photo file_id fallback from saved snapshot
            snap = await self.db.get_snapshot(
                entity_id=target_arg if isinstance(target_arg, int) else None,
                username=str(target_arg) if isinstance(target_arg, str) else "",
            )
            shared_fid = (snap or {}).get("shared_photo_file_id")
            if shared_fid:
                downloaded = await self.bot_api.download_file_by_id(shared_fid)
                if downloaded:
                    photos = [(downloaded[0], "pfp_1.jpg")]

        if not photos:
            await self.bot_api.send_message(chat_id, "⬜ No downloadable profile photos found (private or empty).", reply_to_message_id=reply_to_id)
            return

        caption = f"🖼️ <b>HD Profile Gallery</b> — <code>{_esc(target)}</code> ({len(photos)} items)\n<i>🌌 @{_esc(self.bot_username)}</i>"
        await self.bot_api.send_media_group_bytes(chat_id, photos, caption=caption)

    async def _on_callback(self, cb: dict[str, Any]) -> None:
        cb_id = cb.get("id")
        data = cb.get("data") or ""
        msg = cb.get("message") or {}
        chat = msg.get("chat") or {}
        chat_id = chat.get("id")
        uid = (cb.get("from") or {}).get("id")
        is_group = chat.get("type", "private") != "private"

        await self.bot_api.call("answerCallbackQuery", {"callback_query_id": cb_id, "text": "⏳ Fetching..."})
        if not chat_id or not data:
            return

        bot_settings = await self.db.get_settings()
        ephem_cb = {"callback_query_id": cb_id} if (is_group and bot_settings.get("EPHEMERAL_GROUP_REPLIES", "true") == "true") else None

        parts = data.split(":", 2)
        action = parts[0]
        if action == "self_intel" and uid:
            await self.db.touch_user(uid, inc_lookup=True)
            res = await self.intel.lookup(uid, actor_id=uid)
            await self._send_intel_card(chat_id, res, reply_to_id=msg.get("message_id"), is_group=is_group)
        elif action == "pfp" and len(parts) == 3:
            await self._deliver_pfps(chat_id, parts[2], msg.get("message_id"))
        elif action == "hist" and len(parts) == 3:
            eid = int(parts[2]) if parts[2].lstrip("-").isdigit() else None
            hist = await self.db.get_history(entity_id=eid, limit=15)
            snap = await self.db.get_snapshot(entity_id=eid)
            title = (snap or {}).get("full_name") or parts[2]
            rich, fb = render_history_rich_html(title, parts[2], hist, self.bot_username)
            await self.bot_api.send_rich_message(chat_id, rich, fb, ephemeral_params=ephem_cb)
        elif action == "risk" and len(parts) == 3:
            res = await self.intel.lookup(parts[2], actor_id=uid)
            if res.get("ok"):
                rich, fb = render_risk_rich_html(res["intel"], self.bot_username)
                await self.bot_api.send_rich_message(chat_id, rich, fb, ephemeral_params=ephem_cb)
        elif action == "ref" and len(parts) == 3:
            res = await self.intel.lookup(parts[2], actor_id=uid, force_refresh=True)
            await self._send_intel_card(chat_id, res, reply_to_id=msg.get("message_id"), is_group=is_group)
        elif action == "vcf" and len(parts) == 3:
            eid_arg = parts[2]
            snap = await self.db.get_snapshot(entity_id=int(eid_arg) if eid_arg.lstrip("-").isdigit() else None)
            if snap:
                vcf = build_entity_vcard(snap).encode("utf-8")
                await self.bot_api.send_document_bytes(chat_id, vcf, f"galactic_{eid_arg}.vcf", caption=f"📇 <b>vCard</b> — {_esc(snap.get('full_name'))}")
            else:
                await self.bot_api.send_message(chat_id, "⚠️ Run a lookup first before exporting vCard.")

    async def _on_inline(self, iq: dict[str, Any]) -> None:
        iq_id = iq.get("id")
        sender = iq.get("from") or {}
        uid = sender.get("id")
        raw_q = (iq.get("query") or "").strip()

        bot_settings = await self.db.get_settings()
        if bot_settings.get("INLINE_MODE_ENABLED", "true") != "true":
            await self.bot_api.call("answerInlineQuery", {"inline_query_id": iq_id, "results": [], "cache_time": 10})
            return

        # Inline compare mode: `@GalacticIntel_bot compare @a @b`
        if raw_q.lower().startswith("compare "):
            parts = raw_q.split()[1:]
            if len(parts) >= 2:
                cmp_res = await self.intel.compare(parts[0], parts[1], actor_id=uid)
                if cmp_res.get("ok"):
                    _, fb = render_compare_rich_html(cmp_res, self.bot_username)
                    await self.bot_api.call("answerInlineQuery", {
                        "inline_query_id": iq_id,
                        "results": [{
                            "type": "article",
                            "id": f"cmp2_{int(time.time())}",
                            "title": f"⚖️ Compare {cmp_res['a']['full_name']} vs {cmp_res['b']['full_name']}",
                            "description": f"Safer: {cmp_res['summary']['safer']} · {cmp_res['summary']['age_diff']}",
                            "input_message_content": {"message_text": fb, "parse_mode": "HTML", "link_preview_options": {"is_disabled": True}},
                        }],
                        "cache_time": 15,
                        "is_personal": True,
                    })
                    return

        target = raw_q if raw_q and raw_q.lower() not in ("/info", "me") else str(uid)
        hint = self._hint_from_tg_user(sender) if target == str(uid) else None
        res = await self.intel.lookup(target, actor_id=uid, fallback_hint=hint)
        if not res.get("ok"):
            err_msg = f"⚠️ <b>Not Found:</b> <code>{_esc(target)}</code>\n<i>{_esc(res.get('error'))}</i>"
            results = [{
                "type": "article",
                "id": f"err_{int(time.time())}",
                "title": f"❌ Not Found: {target}",
                "description": str(res.get("error", ""))[:100],
                "input_message_content": {"message_text": err_msg, "parse_mode": "HTML", "link_preview_options": {"is_disabled": True}},
            }]
        else:
            data = res["intel"]
            markup = build_intel_inline_markup(data, public_url="", include_actions=True)
            full_html = render_intel_fallback_html(data, self.bot_username)
            compact_html = render_intel_compact_html(data, self.bot_username)
            _, risk_html = render_risk_rich_html(data, self.bot_username)
            title = data.get("full_name") or data.get("title") or target
            eid_label = data.get("entity_id") or data.get("phone_number") or ""
            dc_label = data.get("datacenter") or "Telegram"
            results = [
                {
                    "type": "article",
                    "id": f"full_{eid_label}_{int(time.time())}",
                    "title": f"🪪 Full Dossier — {title}",
                    "description": f"ID: {eid_label} · {dc_label} · Trust {data['risk']['score']}/100 ({data.get('latency_ms', 0)}ms)",
                    "input_message_content": {"message_text": full_html, "parse_mode": "HTML", "link_preview_options": {"is_disabled": True}},
                    "reply_markup": markup,
                },
                {
                    "type": "article",
                    "id": f"cmp_{eid_label}_{int(time.time())}",
                    "title": f"🆔 Compact Card — {title}",
                    "description": f"Compact ID, Username, DC & Trust Score",
                    "input_message_content": {"message_text": compact_html, "parse_mode": "HTML", "link_preview_options": {"is_disabled": True}},
                    "reply_markup": markup,
                },
                {
                    "type": "article",
                    "id": f"rsk_{eid_label}_{int(time.time())}",
                    "title": f"🛡️ Risk Radar — {title} ({data['risk']['score']}/100)",
                    "description": f"Trust & Security Breakdown ({data['risk']['label']})",
                    "input_message_content": {"message_text": risk_html, "parse_mode": "HTML", "link_preview_options": {"is_disabled": True}},
                    "reply_markup": markup,
                },
            ]

        await self.bot_api.call("answerInlineQuery", {
            "inline_query_id": iq_id,
            "results": results,
            "cache_time": 15,
            "is_personal": True,
        })
