import asyncio
import re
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
    _short_ts,
    build_history_inline_markup,
    build_intel_inline_markup,
    build_ownership_picker_keyboard,
    build_peer_picker_keyboard,
    render_batch_rich_html,
    render_compare_rich_html,
    render_geo_rich_html,
    render_history_rich_html,
    render_intel_compact_html,
    render_intel_fallback_html,
    render_intel_rich_html,
    render_ownership_rich_html,
    render_risk_rich_html,
    render_vault_manager_rich_html,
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
        self._bg_tasks: set[asyncio.Task[Any]] = set()

    def _bg(self, coro: Any) -> None:
        """Schedule non-blocking housekeeping without losing unhandled exceptions."""
        try:
            task = asyncio.create_task(coro)
            self._bg_tasks.add(task)
            task.add_done_callback(lambda t: (self._bg_tasks.discard(t), t.exception() if not t.cancelled() else None))
        except Exception:
            pass

    async def handle_update(self, upd: dict[str, Any]) -> None:
        if "message" in upd:
            await self._on_message(upd["message"])
        elif "edited_message" in upd:
            await self._passive_track_msg_peers(upd["edited_message"])
        elif "channel_post" in upd:
            await self._passive_track_msg_peers(upd["channel_post"])
        elif "chat_member" in upd or "my_chat_member" in upd:
            cm = upd.get("chat_member") or upd.get("my_chat_member") or {}
            await self._passive_track_member_update(cm)
        elif "callback_query" in upd:
            await self._on_callback(upd["callback_query"])
        elif "inline_query" in upd:
            await self._on_inline(upd["inline_query"])

    async def _resolve_card_media(
        self,
        data: dict[str, Any],
        pfp_idx: int = 0,
        timeout_sec: float = 1.6,
    ) -> tuple[list[tuple[str, bytes, str, str]] | None, str, int, int]:
        """Resolve profile media: native multi-slide <tg-slideshow> when pfp_count > 1, else single PFP."""
        eid = data.get("entity_id")
        un = (data.get("username") or "").lstrip("@")
        target_arg: str | int = un or eid
        pfp_count = int(data.get("pfp_count") or 0)
        if not target_arg or pfp_count <= 0:
            return None, "", 0, pfp_count

        if pfp_count > 1 and pfp_idx == 0 and self.mtproto.enabled:
            try:
                batch = await asyncio.wait_for(
                    self.mtproto.get_pfp_batch(
                        target_arg, start=0, count=min(6, pfp_count), fast_preview=True, force_photo=True
                    ),
                    timeout=timeout_sec,
                )
                slide_items = [
                    (f"s{i}", b, fn if not fn.endswith(".mp4") else f"s{i}.jpg", "photo")
                    for i, (b, fn, _) in enumerate(batch)
                    if b and not fn.endswith(".mp4")
                ]
                if len(slide_items) >= 2:
                    return slide_items, "slideshow", 0, max(pfp_count, len(slide_items))
                if len(slide_items) == 1:
                    return [("pfp0", slide_items[0][1], slide_items[0][2], "photo")], "photo", 0, pfp_count
            except asyncio.TimeoutError:
                pass
            except Exception as e:
                print(f"[PFP] slideshow mtproto fetch err: {e}")

        blob: bytes | None = None
        fname = "pfp.jpg"
        actual_idx = pfp_idx
        total = pfp_count

        if self.mtproto.enabled:
            try:
                got = await asyncio.wait_for(self.mtproto.get_pfp_at(target_arg, pfp_idx, fast_preview=True), timeout=timeout_sec)
                if got:
                    blob, fname, actual_idx, got_total = got
                    total = max(pfp_count, got_total)
            except asyncio.TimeoutError:
                pass
            except Exception as e:
                print(f"[PFP] inline mtproto fetch err: {e}")

        if not blob and pfp_idx == 0 and data.get("shared_photo_file_id"):
            dl = await self.bot_api.download_file_by_id(data["shared_photo_file_id"])
            if dl:
                blob = dl[0]
                fname = "pfp.jpg"

        if not blob and isinstance(eid, int) and eid > 0 and data.get("entity_type") in ("user", "bot") and not self.mtproto.enabled:
            ph = await self.bot_api.call("getUserProfilePhotos", {"user_id": eid, "offset": max(0, pfp_idx), "limit": 1})
            ph_res = ph.get("result")
            if ph.get("ok") and isinstance(ph_res, dict) and ph_res.get("photos"):
                total = max(total, int(ph_res.get("total_count") or 1))
                fid = ph_res["photos"][0][-1]["file_id"]
                dl = await self.bot_api.download_file_by_id(fid)
                if dl:
                    blob = dl[0]
                    fname = "pfp.mp4" if dl[1] == "video/mp4" else "pfp.jpg"

        if not blob:
            return None, "", 0, total

        kind = "video" if fname.endswith(".mp4") else "photo"
        return [("pfp0", blob, fname, kind)], kind, actual_idx, total

    async def _upgrade_card_with_pfp(
        self,
        chat_id: int,
        message_id: int,
        res: dict[str, Any],
        is_group: bool,
        pfp_idx: int,
        watched: bool,
    ) -> None:
        """Background progressive PFP / slideshow attachment when cross-DC download exceeded timeout."""
        data = res["intel"]
        media_items, mkind, actual_idx, total = await self._resolve_card_media(data, pfp_idx, timeout_sec=8.5)
        if not media_items:
            return
        slide_cnt = len(media_items) if mkind == "slideshow" else 0
        rich = render_intel_rich_html(
            data, res.get("history"), res.get("new_changes"), self.bot_username,
            media_kind=mkind, pfp_idx=actual_idx, pfp_total=total, slide_count=slide_cnt,
        )
        markup = build_intel_inline_markup(
            data, public_url="" if is_group else self.settings.public_url,
            include_actions=True, pfp_idx=actual_idx, pfp_total=total, is_watched=watched,
        )
        await self.bot_api.edit_rich_message(chat_id, message_id, rich, reply_markup=markup, media_items=media_items)

    async def _send_intel_card(
        self,
        chat_id: int,
        res: dict[str, Any],
        reply_to_id: int | None = None,
        thread_id: int | None = None,
        ephemeral_params: dict[str, Any] | None = None,
        is_group: bool = False,
        pfp_idx: int = 0,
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
        eid = data.get("entity_id")
        pfp_count = int(data.get("pfp_count") or 0)
        (media_items, mkind, actual_idx, total), watched = await asyncio.gather(
            self._resolve_card_media(data, pfp_idx, timeout_sec=1.6),
            self.db.is_watched(entity_id=eid) if eid else asyncio.sleep(0, result=False),
        )
        slide_cnt = len(media_items) if mkind == "slideshow" else 0

        rich = render_intel_rich_html(
            data,
            res.get("history"),
            res.get("new_changes"),
            self.bot_username,
            media_kind=mkind,
            pfp_idx=actual_idx,
            pfp_total=total,
            slide_count=slide_cnt,
        )
        rich_no_media = (
            render_intel_rich_html(data, res.get("history"), res.get("new_changes"), self.bot_username)
            if mkind
            else rich
        )
        fallback = render_intel_fallback_html(data, self.bot_username)
        markup = build_intel_inline_markup(
            data,
            public_url="" if is_group else self.settings.public_url,
            include_actions=True,
            pfp_idx=actual_idx,
            pfp_total=total,
            is_watched=bool(watched),
        )
        sent = await self.bot_api.send_rich_message(
            chat_id=chat_id,
            html_body=rich,
            fallback_html=fallback,
            reply_markup=markup,
            reply_to_message_id=reply_to_id,
            message_thread_id=thread_id,
            ephemeral_params=ephemeral_params,
            media_items=media_items,
            html_no_media=rich_no_media,
        )
        if not media_items and pfp_count > 0 and self.mtproto.enabled and not ephemeral_params:
            sent_mid = (sent.get("result") or {}).get("message_id")
            if sent_mid:
                self._bg(self._upgrade_card_with_pfp(chat_id, sent_mid, res, is_group, pfp_idx, bool(watched)))

    async def _passive_track_member_update(self, cm: dict[str, Any]) -> None:
        nc = cm.get("new_chat_member") or {}
        u = nc.get("user") or cm.get("from")
        if u and u.get("id"):
            fname = " ".join(p for p in [u.get("first_name", ""), u.get("last_name", "")] if p).strip()
            etype = "bot" if u.get("is_bot") else "user"
            changes = await self.db.record_passive_observation(int(u["id"]), etype, fname, u.get("username"))
            if changes:
                self.mtproto.invalidate_peer(int(u["id"]))

    async def _passive_track_msg_peers(self, msg: dict[str, Any]) -> None:
        """Record passive Name/Username changes from senders, replies, forwards, shared users & invalidate stale MTProto cache."""
        candidates = []
        if msg.get("from"):
            candidates.append(msg["from"])
        rep = msg.get("reply_to_message") or {}
        if rep.get("from"):
            candidates.append(rep["from"])
        for obj in (msg.get("forward_origin") or {}, rep.get("forward_origin") or {}):
            if obj.get("sender_user"):
                candidates.append(obj["sender_user"])
        for us_u in (msg.get("users_shared") or {}).get("users") or []:
            if us_u.get("user_id") and (us_u.get("first_name") or us_u.get("username")):
                candidates.append({
                    "id": us_u["user_id"],
                    "first_name": us_u.get("first_name", ""),
                    "last_name": us_u.get("last_name", ""),
                    "username": us_u.get("username"),
                })

        for u in candidates:
            uid = u.get("id")
            if not uid:
                continue
            fname = " ".join(p for p in [u.get("first_name", ""), u.get("last_name", "")] if p).strip()
            if not fname and not u.get("username"):
                continue
            etype = "bot" if u.get("is_bot") else "user"
            changes = await self.db.record_passive_observation(int(uid), etype, fname, u.get("username"))
            if changes:
                self.mtproto.invalidate_peer(int(uid))
                if u.get("username"):
                    self.mtproto.invalidate_peer(u["username"])
                await self._maybe_broadcast_group_sg(msg, int(uid), fname, changes)

        for ch_key in ("sender_chat", "chat"):
            ch = msg.get(ch_key) or {}
            cid = ch.get("id")
            if cid and ch.get("title") and ch.get("type") in ("channel", "group", "supergroup"):
                ch_changes = await self.db.record_passive_observation(int(cid), ch.get("type", "channel"), ch["title"], ch.get("username"))
                if ch_changes:
                    self.mtproto.invalidate_peer(int(cid))

    async def _maybe_broadcast_group_sg(self, msg: dict[str, Any], target_uid: int, label_name: str, changes: list[dict[str, Any]]) -> None:
        chat = msg.get("chat") or {}
        cid = chat.get("id")
        if not cid or chat.get("type", "private") == "private":
            return
        if (await self.db.get_settings()).get(f"SG_GROUP_{cid}", "false") != "true":
            return
        lines = "\n".join(
            f"• <b>{_esc(c['field'])}</b>: <code>{_esc(c['old'] or '∅')}</code> ➔ <b>{_esc(c['new'] or '∅')}</b>"
            for c in changes
        )
        await self.bot_api.send_message(
            cid,
            f"👁️ <b>SangMata+ Live Change Detected</b>\n👤 <b>{_esc(label_name)}</b> (<code>{target_uid}</code>)\n{lines}",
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

        if is_private:
            self._bg(self.bot_api.send_chat_action(chat_id, "typing", thread_id))
        self._bg(self.db.touch_user(uid, sender.get("first_name", ""), sender.get("username", ""), inc_lookup=False))
        if not is_private:
            self._bg(self.db.touch_group(chat_id, chat.get("title", ""), chat_type, chat.get("username", "")))
        await self._passive_track_msg_peers(msg)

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
                etype = "channel" if req_id in (4, 11, 12, 16) else ("forum" if req_id == 15 else "group")
                extra_badges = []
                if req_id in (11, 13):
                    extra_badges = ["👑 Owned", "🌐 Public"]
                elif req_id in (12, 14):
                    extra_badges = ["👑 Owned", "🔒 Private"]
                elif req_id == 15:
                    extra_badges = ["👑 Owned", "📬 Forum"]
                elif req_id in (16, 17):
                    extra_badges = ["🛡️ Admin"]
                un = (cs.get("username") or "").lstrip("@")
                title = cs.get("title") or (f"@{un}" if un else f"Chat {cid}")
                photos = cs.get("photo") or []
                best_fid = photos[-1].get("file_id") if photos else None
                dc_dec = decode_bot_file_id_dc(best_fid)
                hint = {
                    "source": "Telegram Shared Chat Picker",
                    "is_partial": True,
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
                    "badges": extra_badges or (["Channel" if etype == "channel" else "Group"] + (["Public"] if un else ["Private Chat"])),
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
            await self._handle_forward_origin(chat_id, msg_id, uid, msg["forward_origin"], via_bot=msg.get("via_bot"), sticker=msg.get("sticker"))
            return

        text = (msg.get("text") or msg.get("caption") or "").strip()
        if not text:
            return

        # SangMata reply shortcuts in groups ("history" / "allhistory" without slash on a reply)
        if not is_private and msg.get("reply_to_message") and text.lower() in ("history", "allhistory"):
            rep_t, hint = self._extract_reply_target_and_hint(msg)
            if rep_t:
                await self._handle_history_cmd(
                    chat_id, msg_id, uid, rep_t, hint=hint, thread_id=thread_id, ephem=ephemeral_group,
                    is_private=False, deep=(text.lower() == "allhistory"),
                )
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

        if cmd_lower in ("/whatiown", "/owned", "/leftowned", "/ownpicker"):
            if not is_private:
                await self.bot_api.send_message(chat_id, "🔒 Please use <code>/whatiown</code> inside DM with the bot for privacy!", reply_to_message_id=msg_id)
                return
            fk = "left" if cmd_lower == "/leftowned" else "all"
            await self._handle_whatiown(chat_id, msg_id, uid, filter_key=fk, picker_only=(cmd_lower == "/ownpicker"))
            return

        if cmd_lower in ("/string", "/connect_vault", "/genstring", "/vaults", "/leave_string"):
            if not is_private:
                await self.bot_api.send_message(chat_id, "🔐 Please run <code>/string</code> inside private DM with the bot.", reply_to_message_id=msg_id)
                return
            await self._handle_vault_manager(chat_id, msg_id, uid, owner_panel=(cmd_lower in ("/vaults", "/leave_string")))
            return

        if cmd_lower == "/link":
            if not is_private:
                await self.bot_api.send_message(chat_id, "🔒 Only use <code>/link</code> inside private DM!", reply_to_message_id=msg_id)
                return
            if msg_id:
                self._bg(self.bot_api.call("deleteMessage", {"chat_id": chat_id, "message_id": msg_id}))
            if not rest:
                await self.bot_api.send_message(chat_id, "🔑 Usage: <code>/link &lt;pyrogram_session_string&gt;</code> — or tap <b>🔑 String Session</b> to generate one securely via WebApp!")
                return
            val = await self.mtproto.validate_session_string(rest)
            if not val.get("ok"):
                await self.bot_api.send_message(chat_id, f"⚠️ {_esc(val.get('error'))}")
                return
            acc = val["account"]
            await self.db.save_user_session(uid, acc["id"], acc["full_name"], acc["username"], rest.strip())
            self.mtproto._user_vaults.pop(uid, None)
            await self.bot_api.send_message(chat_id, f"🔐 <b>String Vault Connected!</b>\nAccount: <b>{_esc(acc['full_name'])}</b> (<code>{acc['id']}</code>)\nTap <b>👻 Left Owned Vault</b> or run <code>/leftowned</code> anytime!")
            return

        if cmd_lower in ("/disconnect_vault", "/removestring", "/delstring"):
            if not is_private:
                await self.bot_api.send_message(chat_id, "🔐 Please run inside DM with the bot.", reply_to_message_id=msg_id)
                return
            uv = await self.db.get_user_session(uid)
            if not uv:
                await self.bot_api.send_message(chat_id, "⚪ No personal String Session is linked for your account.")
                return
            await self.mtproto.revoke_and_clear_user_vault(uid, uv.get("session_string", ""), log_out_telegram=False)
            await self.db.delete_user_session(uid)
            await self.bot_api.send_message(chat_id, "🗑️ <b>Your String Session has been removed from this bot.</b>\n<i>Tip: Use <code>/string</code> and tap Log Out &amp; Delete if you also want to terminate it inside Telegram Devices.</i>")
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

        if cmd_lower in ("/history", "/allhistory", "/check_name", "/check_username", "/impostor"):
            rep_t, hint = self._extract_reply_target_and_hint(msg)
            target = rest or rep_t or str(uid)
            focus = "name" if cmd_lower == "/check_name" else ("username" if cmd_lower == "/check_username" else "all")
            await self._handle_history_cmd(
                chat_id, msg_id, uid, target, hint=hint, thread_id=thread_id, ephem=ephemeral_group,
                is_private=is_private, deep=(cmd_lower in ("/allhistory", "/impostor")), focus=focus,
            )
            return

        if cmd_lower in ("/sg_on", "/sg_off"):
            if is_private:
                await self.bot_api.send_message(chat_id, "ℹ️ Use <code>/sg_on</code> or <code>/sg_off</code> inside a group to toggle automatic member Name/Username change alerts!", reply_to_message_id=msg_id)
                return
            is_admin = uid in self.settings.admin_ids
            if not is_admin:
                cm = await self.bot_api.call("getChatMember", {"chat_id": chat_id, "user_id": uid})
                st = (cm.get("result") or {}).get("status", "")
                is_admin = st in ("creator", "administrator")
            if not is_admin:
                await self.bot_api.send_message(chat_id, "🔒 Group admins only.", reply_to_message_id=msg_id)
                return
            enabled = cmd_lower == "/sg_on"
            await self.db.set_setting(f"SG_GROUP_{chat_id}", "true" if enabled else "false")
            await self.bot_api.send_message(
                chat_id,
                f"{'🟢' if enabled else '⚪'} <b>SangMata+ Group Auto-Alerts {'ON' if enabled else 'OFF'}</b> for this group!",
                reply_to_message_id=msg_id,
            )
            return

        if cmd_lower == "/batch":
            tokens = [t for t in re.split(r"[\s,]+", rest) if t]
            if not tokens:
                await self.bot_api.send_message(chat_id, "🪪 <b>Batch ID &amp; Intel Mode:</b>\nSend <code>/batch @user1 @user2 123456 t.me/channel</code> (up to 10 targets) — 100% Free!", reply_to_message_id=msg_id)
                return
            await self._handle_batch_lookup(chat_id, msg_id, uid, tokens, thread_id=thread_id, ephem=ephemeral_group)
            return

        if cmd_lower in ("/track", "/watch"):
            rep_t, hint = self._extract_reply_target_and_hint(msg)
            target = rest or rep_t or str(uid)
            res = await self.intel.lookup(target, actor_id=uid, fallback_hint=hint)
            if not res.get("ok"):
                await self.bot_api.send_message(chat_id, f"⚠️ {_esc(res.get('error'))}", reply_to_message_id=msg_id)
                return
            d = res["intel"]
            ekey = d.get("entity_key") or f"{d.get('entity_type','user')}:{d.get('entity_id') or target}"
            await self.db.watch_peer(ekey, d.get("entity_id"), d.get("username"), d.get("entity_type", "user"), d.get("full_name", target), watcher_id=uid, notify=True)
            await self.bot_api.send_message(
                chat_id,
                f"👁️ <b>Live SangMata+ Watch Activated!</b>\nTarget: <b>{_esc(d.get('full_name'))}</b> (<code>{_esc(d.get('entity_id'))}</code>)\nYou'll get an automatic DM alert whenever their Name, @Username, Bio, or PFPs change.",
                reply_to_message_id=msg_id,
            )
            return

        if cmd_lower in ("/untrack", "/unwatch"):
            rep_t, _ = self._extract_reply_target_and_hint(msg)
            target = rest or rep_t or str(uid)
            eid = int(target) if str(target).lstrip("-").isdigit() else None
            await self.db.unwatch_peer(entity_id=eid, target_key=str(target))
            await self.bot_api.send_message(chat_id, f"🔕 Stopped watching <code>{_esc(target)}</code>.", reply_to_message_id=msg_id)
            return

        if cmd_lower == "/watchlist":
            rows = [w for w in await self.db.list_watched_peers(limit=30) if int(w.get("watcher_id") or 0) == uid or uid in self.settings.admin_ids]
            if not rows:
                await self.bot_api.send_message(chat_id, "👁️ Your watchlist is empty. Use <code>/track @username</code> or tap <b>👁️ Watch</b> on any profile!", reply_to_message_id=msg_id)
                return
            tr_rows = "".join(
                f"<tr><td><b>{_esc(w.get('full_name'))}</b></td><td><code>{_esc(w.get('entity_id'))}</code></td><td>@{_esc(w.get('username') or '—')}</td></tr>"
                for w in rows
            )
            rich = f"<h3>👁️ Live SangMata+ Watchlist ({len(rows)})</h3><table bordered striped compact><tr><th>Name</th><th>ID</th><th>Username</th></tr>{tr_rows}</table>"
            fb = "👁️ <b>Watchlist:</b>\n" + "\n".join(f"• {_esc(w.get('full_name'))} (<code>{w.get('entity_id')}</code>)" for w in rows)
            await self.bot_api.send_rich_message(chat_id, rich, fb, reply_to_message_id=msg_id)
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
            self._bg(self.db.touch_user(uid, inc_lookup=True))
            res = await self.intel.lookup(target, actor_id=uid, fallback_hint=hint)
            await self._send_intel_card(chat_id, res, reply_to_id=msg_id, thread_id=thread_id, ephemeral_params=ephemeral_group, is_group=not is_private)
            return

        # Plain DM lookups (no /command needed)
        if is_private:
            t_low = text.lower()
            if "left owned" in t_low:
                await self._handle_whatiown(chat_id, msg_id, uid, filter_key="left")
                return
            if "string session" in t_low or "connect string" in t_low:
                await self._handle_vault_manager(chat_id, msg_id, uid)
                return
            if "what i own" in t_low:
                await self._handle_whatiown(chat_id, msg_id, uid, filter_key="all")
                return
            if "main peer picker" in t_low:
                await self.bot_api.send_message(
                    chat_id,
                    "🎯 Switched back to **Main Peer Picker**.",
                    parse_mode="Markdown",
                    reply_markup=build_peer_picker_keyboard(self.settings.public_url),
                    reply_to_message_id=msg_id,
                )
                return
            if "my intel" in t_low:
                self._bg(self.db.touch_user(uid, inc_lookup=True))
                res = await self.intel.lookup(uid, actor_id=uid, fallback_hint=self._hint_from_tg_user(sender))
                await self._send_intel_card(chat_id, res, reply_to_id=msg_id, is_group=False)
                return
            # Auto-detect Multi-Target Batch ID/Username paste (2-10 valid targets in one DM!)
            parts_dm = [t.strip(",;") for t in re.split(r"[\s,]+", text) if t.strip(",;")]
            if 2 <= len(parts_dm) <= 10 and all(
                re.match(r"^(@[A-Za-z0-9_]{3,}|-?\d{5,15}|(https?://)?(t\.me|telegram\.me)/\S+|tg://\S+|\+\d{6,15})$", p, flags=re.IGNORECASE)
                for p in parts_dm
            ):
                await self._handle_batch_lookup(chat_id, msg_id, uid, parts_dm)
                return
            self._bg(self.db.touch_user(uid, inc_lookup=True))
            res = await self.intel.lookup(text, actor_id=uid)
            await self._send_intel_card(chat_id, res, reply_to_id=msg_id, is_group=False)

    async def _handle_batch_lookup(
        self,
        chat_id: int,
        msg_id: int,
        uid: int,
        targets: list[str],
        thread_id: int | None = None,
        ephem: dict[str, Any] | None = None,
    ) -> None:
        self._bg(self.db.touch_user(uid, inc_lookup=True))
        res = await self.intel.batch_lookup(targets, actor_id=uid)
        if not res.get("ok"):
            await self.bot_api.send_message(chat_id, f"⚠️ {_esc(res.get('error'))}", reply_to_message_id=msg_id)
            return
        rich, fb, mk = render_batch_rich_html(res, self.bot_username)
        await self.bot_api.send_rich_message(chat_id, rich, fb, reply_markup=mk, reply_to_message_id=msg_id, message_thread_id=thread_id, ephemeral_params=ephem)

    async def _handle_history_cmd(
        self,
        chat_id: int,
        msg_id: int | None,
        uid: int,
        target: str | int,
        hint: dict[str, Any] | None = None,
        thread_id: int | None = None,
        ephem: dict[str, Any] | None = None,
        is_private: bool = True,
        deep: bool = False,
        focus: str = "all",
        edit_msg_id: int | None = None,
    ) -> None:
        res = await self.intel.lookup(target, actor_id=uid, force_refresh=True, fallback_hint=hint)
        data = res.get("intel") if res.get("ok") else (
            await self.db.get_snapshot(entity_id=int(target) if str(target).lstrip("-").isdigit() else None)
        )
        if not data:
            await self.bot_api.send_message(chat_id, f"⚠️ {_esc(res.get('error') or 'Not found')}", reply_to_message_id=msg_id)
            return
        eid = data.get("entity_id") or target
        eid_int = eid if isinstance(eid, int) else (int(eid) if str(eid).lstrip("-").isdigit() else None)
        etype = data.get("entity_type") or "user"
        hist = res.get("history") if res.get("ok") else await self.db.get_history(entity_id=eid_int, limit=40)
        t_arg = (data.get("username") or "").lstrip("@") or eid
        pfp_tl, is_w, collisions, arch_hits, common_chats = await asyncio.gather(
            self.mtproto.get_pfp_timeline(t_arg) if (self.mtproto.enabled and int(data.get("pfp_count") or 0) > 0 and focus == "all") else asyncio.sleep(0, result=[]),
            self.db.is_watched(entity_id=eid_int),
            self.db.find_collisions(eid_int, data.get("all_usernames"), data.get("full_name") or ""),
            (
                self.mtproto.search_archive_mentions(eid_int, data.get("all_usernames"), deep=True, force_refresh=True)
                if deep and self.mtproto.enabled and eid_int
                else (
                    asyncio.wait_for(self.mtproto.search_archive_mentions(eid_int, data.get("all_usernames"), deep=False, force_refresh=bool(edit_msg_id)), timeout=1.6)
                    if self.mtproto.enabled and eid_int
                    else asyncio.sleep(0, result=[])
                )
            ),
            self.mtproto.get_common_chats(t_arg) if (deep and self.mtproto.enabled and etype == "user") else asyncio.sleep(0, result=[]),
            return_exceptions=True,
        )
        is_w_b = False if isinstance(is_w, Exception) else bool(is_w)
        rich, fb = render_history_rich_html(
            data.get("full_name", str(target)),
            eid,
            hist or [],
            self.bot_username,
            first_seen_ts=data.get("first_seen_ts"),
            lookup_count=int(data.get("lookup_count") or 1),
            current_username=data.get("username"),
            is_watched=is_w_b,
            pfp_timeline=[] if isinstance(pfp_tl, Exception) else pfp_tl,
            archive_mentions=[] if isinstance(arch_hits, Exception) else arch_hits,
            common_chats=[] if isinstance(common_chats, Exception) else common_chats,
            collisions=[] if isinstance(collisions, Exception) else collisions,
            focus=focus,
        )
        mk = build_history_inline_markup(
            eid,
            etype=etype,
            is_watched=is_w_b,
            public_url="" if not is_private else self.settings.public_url,
            username=(data.get("username") or ""),
        )
        if edit_msg_id:
            ed = await self.bot_api.edit_rich_message(chat_id, edit_msg_id, rich, reply_markup=mk)
            if not ed.get("ok") and "not modified" not in str(ed.get("description") or "").lower():
                await self.bot_api.send_rich_message(chat_id, rich, fb, reply_markup=mk, ephemeral_params=ephem)
        else:
            await self.bot_api.send_rich_message(chat_id, rich, fb, reply_markup=mk, reply_to_message_id=msg_id, message_thread_id=thread_id, ephemeral_params=ephem)

    async def _get_vault_context(self, uid: int) -> tuple[str, dict[str, Any] | None]:
        """Resolve which ownership engine runs for uid: ('owner', None), ('user', session_dict), or ('none', None)."""
        if uid == self.settings.owner_id and not self.mtproto.owner_disabled and self.mtproto.enabled:
            return "owner", None
        uv = await self.db.get_user_session(uid)
        if uv and uv.get("session_string"):
            return "user", uv
        return "none", None

    async def _handle_vault_manager(self, chat_id: int, msg_id: int | None, uid: int, owner_panel: bool = False, edit_mid: int | None = None) -> None:
        is_owner = uid == self.settings.owner_id
        uv = await self.db.get_user_session(uid)
        all_vaults = await self.db.list_user_sessions_safe() if is_owner else []
        rich, fb, mk = render_vault_manager_rich_html(
            uid,
            user_vault=uv,
            is_owner=(is_owner or owner_panel),
            owner_disabled=self.mtproto.owner_disabled,
            all_vaults=all_vaults,
            public_url=self.settings.public_url,
            bot_username=self.bot_username,
        )
        if edit_mid:
            ed = await self.bot_api.edit_rich_message(chat_id, edit_mid, rich, reply_markup=mk)
            if ed.get("ok") or "not modified" in str(ed.get("description") or "").lower():
                return
        await self.bot_api.send_rich_message(chat_id, rich, fb, reply_markup=mk, reply_to_message_id=msg_id)

    async def _handle_whatiown(
        self,
        chat_id: int,
        msg_id: int,
        uid: int,
        filter_key: str = "all",
        picker_only: bool = False,
    ) -> None:
        is_owner = uid == self.settings.owner_id
        mode, uv = await self._get_vault_context(uid)
        kb = build_ownership_picker_keyboard(self.settings.public_url, is_owner=is_owner)
        if mode == "none" or picker_only:
            if mode == "none" and filter_key == "left":
                rich = (
                    f"<h3>👻 Left Owned Vault — Connect String Session</h3>"
                    f"<p>Telegram Bot API cannot read <b>left or inactive channels</b> without an authenticated session for your Telegram account (<code>{uid}</code>).</p>"
                    f"<table bordered striped compact>"
                    f"<tr><th>Option</th><th>How To Use</th></tr>"
                    f"<tr><td><b>🔑 Generate String</b></td><td>Tap <b>🔑 Generate / Manage String</b> below to generate &amp; link a String Session safely in Studio</td></tr>"
                    f"<tr><td><b>📋 Existing String</b></td><td>Or run <code>/link &lt;pyrogram_string&gt;</code> (your message auto-deletes)</td></tr>"
                    f"<tr><td><b>✅ Active Pickers</b></td><td>All 7 colored buttons below work right now with zero login</td></tr>"
                    f"</table>"
                    f"<footer>🌌 @{_esc(self.bot_username)} · Multi-Account String Vault</footer>"
                )
                fb = (
                    f"👻 <b>Left Owned Vault ({uid})</b>\n"
                    f"Generate or connect your String Session via <code>/string</code> or the Studio button below to unlock Left Owned &amp; Takeout Scan!\n"
                    f"All active <b>Public / Private / Forum / Admined</b> pickers below already work."
                )
                inline_rows = []
                if self.settings.public_url:
                    inline_rows.append([{"text": "🔑 Generate / Connect String (Studio)", "web_app": {"url": f"{self.settings.public_url}?tab=empire"}, "style": "primary"}])
                await self.bot_api.send_rich_message(
                    chat_id, rich, fb,
                    reply_markup={"inline_keyboard": inline_rows} if inline_rows else kb,
                    reply_to_message_id=msg_id,
                )
                await self.bot_api.send_message(chat_id, "🎯 Use the <b>🔑 String Session</b> or active <b>Public / Private</b> keyboard buttons below:", reply_markup=kb)
                return

            rich = (
                f"<h3>👑 What Do I Own &amp; Admin Picker</h3>"
                f"<p>Select any category from the colored keyboard below to inspect your owned or admined chats separated cleanly into <b>Public</b>, <b>Private</b>, and <b>Forums</b>.</p>"
                f"<table bordered striped compact>"
                f"<tr><th>Button</th><th>Filter Scope</th></tr>"
                f"<tr><td>🌐 Public Owned</td><td>Channels &amp; Groups you founded with an @username</td></tr>"
                f"<tr><td>🔒 Private Owned</td><td>Private Channels &amp; Groups you founded without @username</td></tr>"
                f"<tr><td>📬 Owned Forums</td><td>Topic Forums owned by you</td></tr>"
                f"<tr><td>🛡️ Admined Chats</td><td>Channels &amp; Groups where you hold Admin rights</td></tr>"
                f"<tr><td>👻 Left Owned Vault</td><td>Requires your personal String Session (tap <b>🔑 String Session</b>)</td></tr>"
                f"</table>"
                f"<footer>🌌 @{_esc(self.bot_username)} · Ownership Picker</footer>"
            )
            fb = "👑 <b>What Do I Own & Admin Picker</b>\nUse the colored keyboard below or tap <b>🔑 String Session</b> to unlock Left Owned channels!"
            await self.bot_api.send_rich_message(chat_id, rich, fb, reply_markup=kb, reply_to_message_id=msg_id)
            return

        # Send immediate progress message when cache is cold so user sees instant feedback
        has_warm_own = bool(self.mtproto._own_cache if mode == "owner" else (self.mtproto._user_vaults.get(uid) or {}).get("own_cache"))
        prog_mid = None
        if not has_warm_own:
            prog = await self.bot_api.send_message(
                chat_id,
                "👑 <b>Scanning Public, Private, Left &amp; Admined Chats…</b>",
                reply_to_message_id=msg_id,
            )
            prog_mid = (prog.get("result") or {}).get("message_id")

        own = (
            await self.mtproto.scan_ownership()
            if mode == "owner"
            else await self.mtproto.scan_ownership_for_user(uid, uv["session_string"])
        )
        if not own.get("ok"):
            await self.bot_api.send_message(chat_id, f"⚠️ {_esc(own.get('error'))}", reply_markup=kb, reply_to_message_id=msg_id)
            return
        rich, fb, inline_mk = render_ownership_rich_html(
            own, filter_key=filter_key, page=0, bot_username=self.bot_username, public_url=self.settings.public_url, has_user_vault=(mode == "user")
        )
        if prog_mid:
            ed = await self.bot_api.edit_rich_message(chat_id, prog_mid, rich, reply_markup=inline_mk)
            if not ed.get("ok"):
                await self.bot_api.send_rich_message(chat_id, rich, fb, reply_markup=inline_mk, reply_to_message_id=msg_id)
        else:
            await self.bot_api.send_rich_message(chat_id, rich, fb, reply_markup=inline_mk, reply_to_message_id=msg_id)
        await self.bot_api.send_message(
            chat_id,
            "🎯 <i>Optional:</i> Use the <b>Public / Private / Forum</b> picker or <b>🔑 String Session</b> keyboard below!",
            reply_markup=kb,
        )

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
            "is_partial": True,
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
            return str(ch.get("username") or ch["id"]), {"is_partial": True, "entity_type": ch.get("type", "group"), "entity_id": ch["id"], "full_name": ch.get("title", "Chat"), "title": ch.get("title", "Chat"), "username": ch.get("username")}
        if fo.get("sender_chat"):
            sc = fo["sender_chat"]
            return str(sc.get("username") or sc["id"]), {"is_partial": True, "entity_type": sc.get("type", "channel"), "entity_id": sc["id"], "full_name": sc.get("title", "Channel"), "title": sc.get("title", "Channel"), "username": sc.get("username")}
        if rep.get("sender_chat"):
            sc = rep["sender_chat"]
            return str(sc.get("username") or sc["id"]), {"is_partial": True, "entity_type": sc.get("type", "channel"), "entity_id": sc["id"], "full_name": sc.get("title", "Chat"), "title": sc.get("title", "Chat"), "username": sc.get("username")}
        if rep.get("from"):
            fu = rep["from"]
            return str(fu.get("username") or fu["id"]), self._hint_from_tg_user(fu)
        return None, None

    async def _handle_forward_origin(self, chat_id: int, msg_id: int, actor_id: int, fo: dict[str, Any], via_bot: dict[str, Any] | None = None, sticker: dict[str, Any] | None = None) -> None:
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
                hint = {"is_partial": True, "entity_type": ch.get("type", ftype), "entity_id": ch["id"], "full_name": ch.get("title", "Channel"), "title": ch.get("title", "Channel"), "username": ch.get("username")}
                res = await self.intel.lookup(t_q, actor_id=actor_id, fallback_hint=hint)
                await self._send_intel_card(chat_id, res, reply_to_id=msg_id)
        elif ftype == "hidden_user":
            name = fo.get("sender_user_name", "Hidden User")
            dt_str = _short_ts(fo.get("date"))
            extra_rows = ""
            if via_bot and via_bot.get("id"):
                extra_rows += f"<tr><td><b>🤖 Inline Bot</b></td><td>@{_esc(via_bot.get('username') or 'bot')} (<code>{via_bot['id']}</code>)</td></tr>"
            if sticker and sticker.get("set_name"):
                ss = _esc(sticker["set_name"])
                extra_rows += f'<tr><td><b>🎭 Sticker Pack</b></td><td><a href="https://t.me/addstickers/{ss}">{ss}</a></td></tr>'
            possible = await self.db.list_snapshots(q=name, limit=3) if len(name) >= 3 else []
            if possible:
                cand_txt = "<br>".join(f"<code>{p.get('entity_id')}</code> — {_esc(p.get('title'))}" for p in possible[:3])
                extra_rows += f"<tr><td><b>🔎 Name Matches</b></td><td>{cand_txt}<br><small><i>Unverified display-name match</i></small></td></tr>"
            rich = (
                f"<h3>🔒 Forwarded Message — Private Sender</h3>"
                f"<table bordered striped compact>"
                f"<tr><th>Field</th><th>Details</th></tr>"
                f"<tr><td><b>👤 Display Name</b></td><td>{_esc(name)}</td></tr>"
                f"<tr><td><b>🛡️ Privacy Mode</b></td><td>User enabled <b>Private Forwards</b> — Telegram hides their numeric ID.</td></tr>"
                f"<tr><td><b>🕒 Sent (UTC)</b></td><td><code>{dt_str}</code></td></tr>{extra_rows}"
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
            f"<tr><td><code>/batch a b c</code></td><td>Bulk ID &amp; Intel Resolver (up to 10 targets, Free)</td></tr>"
            f"<tr><td><code>/history [target]</code></td><td>SangMata+ Name, Username, Bio &amp; PFP History</td></tr>"
            f"<tr><td><code>/allhistory [target]</code></td><td>Full History + Common Groups + Archive Deep Scan</td></tr>"
            f"<tr><td><code>/check_name</code> · <code>/check_username</code></td><td>Focused Past Names / Handles &amp; Clone Check</td></tr>"
            f"<tr><td><code>/sg_on</code> · <code>/sg_off</code></td><td>Auto-Alert Name/Username Changes in Group</td></tr>"
            f"<tr><td><code>/risk [target]</code></td><td>Trust &amp; Risk Score (0–100) Radar</td></tr>"
            f"<tr><td><code>/pfp [target]</code></td><td>Download Multi-PFP HD Gallery</td></tr>"
            f"<tr><td><code>/vcard [target]</code></td><td>Export Downloadable .vcf Contact Card</td></tr>"
            f"<tr><td><code>/whatiown</code> · <code>/leftowned</code></td><td>Owned &amp; Left Channel Vault (Owner)</td></tr>"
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
            if rep.get("via_bot"):
                vb = rep["via_bot"]
                rows.append(f"<tr><td><b>Via Bot ID</b></td><td><code>{vb.get('id')}</code> (@{_esc(vb.get('username') or 'bot')})</td></tr>")
            if rep.get("sticker") and rep["sticker"].get("set_name"):
                rows.append(f"<tr><td><b>Sticker Set</b></td><td><code>{_esc(rep['sticker']['set_name'])}</code></td></tr>")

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
        ephem_cb: dict[str, Any] | None = None
        if is_group and uid:
            bot_settings = await self.db.get_settings()
            if bot_settings.get("EPHEMERAL_GROUP_REPLIES", "true") == "true":
                ephem_cb = {"receiver_user_id": uid}

        parts = data.split(":", 2)
        action = parts[0]

        async def _ack(txt: str = ""):
            try:
                await self.bot_api.call("answerCallbackQuery", {"callback_query_id": cb_id, **({"text": txt} if txt else {})})
            except Exception:
                pass

        if action == "self_intel" and uid:
            await _ack("⏳ Scanning...")
            await self.db.touch_user(uid, inc_lookup=True)
            res = await self.intel.lookup(uid, actor_id=uid)
            await self._send_intel_card(chat_id, res, reply_to_id=msg.get("message_id"), is_group=is_group)
            return

        if action == "pfps" and len(parts) == 3:
            target_id, req_idx_s = parts[1], parts[2]
            req_idx = int(req_idx_s) if req_idx_s.lstrip("-").isdigit() else 0
            await _ack("🖼️ Loading Gallery...")
            res = await self.intel.lookup(target_id, actor_id=uid)
            if not res.get("ok"):
                return
            d = res["intel"]
            media_items, mkind, actual_idx, total = await self._resolve_card_media(d, req_idx, timeout_sec=8.5)
            if not media_items:
                return
            is_w = await self.db.is_watched(entity_id=d.get("entity_id"))
            slide_cnt = len(media_items) if mkind == "slideshow" else 0
            rich = render_intel_rich_html(
                d, res.get("history"), res.get("new_changes"), self.bot_username,
                media_kind=mkind, pfp_idx=actual_idx, pfp_total=total, slide_count=slide_cnt,
            )
            mk = build_intel_inline_markup(
                d, public_url="" if is_group else self.settings.public_url,
                include_actions=True, pfp_idx=actual_idx, pfp_total=total, is_watched=is_w,
            )
            await self.bot_api.edit_rich_message(chat_id, msg.get("message_id"), rich, reply_markup=mk, media_items=media_items)
            return

        if action == "pfpg" and len(parts) == 3:
            target_id, req_idx_s = parts[1], parts[2]
            start_i = int(req_idx_s) if req_idx_s.lstrip("-").isdigit() else 0
            await _ack("🖼️ Loading Swipe Gallery...")
            res = await self.intel.lookup(target_id, actor_id=uid)
            if not res.get("ok"):
                return
            d = res["intel"]
            target_arg = (d.get("username") or "").lstrip("@") or d.get("entity_id")
            batch = await self.mtproto.get_pfp_batch(target_arg, start=start_i, count=8, fast_preview=True) if self.mtproto.enabled else []
            # Slideshow works cleanest with photos; send mixed/video via album if needed
            photo_items = [(f"s{i}", b, fn, "photo") for i, (b, fn, _) in enumerate(batch) if not fn.endswith(".mp4")]
            if not photo_items:
                await self._deliver_pfps(chat_id, target_arg, msg.get("message_id"))
                return
            is_w = await self.db.is_watched(entity_id=d.get("entity_id"))
            total = max(int(d.get("pfp_count") or 0), len(photo_items))
            rich = render_intel_rich_html(
                d, res.get("history"), res.get("new_changes"), self.bot_username,
                media_kind="slideshow", slide_count=len(photo_items), pfp_total=total,
            )
            mk = build_intel_inline_markup(
                d, public_url="" if is_group else self.settings.public_url,
                include_actions=True, pfp_idx=start_i, pfp_total=total, is_watched=is_w,
            )
            await self.bot_api.edit_rich_message(chat_id, msg.get("message_id"), rich, reply_markup=mk, media_items=photo_items)
            return

        if action == "batlook" and len(parts) >= 2:
            tgt_id = data.split(":", 1)[1]
            await _ack("🔍 Opening Full Dossier...")
            res = await self.intel.lookup(tgt_id, actor_id=uid)
            await self._send_intel_card(chat_id, res, reply_to_id=msg.get("message_id"), is_group=is_group)
            return

        if action == "wonop":
            await _ack("")
            return

        if action == "vaultdel" and uid:
            hard = (parts[1] if len(parts) > 1 else "soft") == "hard"
            uv = await self.db.get_user_session(uid)
            if not uv:
                await _ack("⚪ No linked string found.")
                return
            await self.mtproto.revoke_and_clear_user_vault(uid, uv.get("session_string", ""), log_out_telegram=hard)
            await self.db.delete_user_session(uid)
            await _ack("💥 Logged out & removed string!" if hard else "🗑️ Removed string from bot!")
            await self._handle_vault_manager(chat_id, None, uid, edit_mid=msg.get("message_id"))
            return

        if action in ("vaultkick", "vaultnuke") and len(parts) >= 2:
            if uid != self.settings.owner_id:
                await _ack("🔒 Owner only!")
                return
            target_uid = int(parts[1]) if parts[1].isdigit() else 0
            hard = action == "vaultnuke"
            uv = await self.db.get_user_session(target_uid)
            if uv:
                await self.mtproto.revoke_and_clear_user_vault(target_uid, uv.get("session_string", ""), log_out_telegram=hard)
                await self.db.delete_user_session(target_uid)
            await _ack(f"🗑️ Removed User {target_uid} string!")
            await self._handle_vault_manager(chat_id, None, uid, owner_panel=True, edit_mid=msg.get("message_id"))
            return

        if action == "vaultown" and len(parts) >= 2:
            if uid != self.settings.owner_id:
                await _ack("🔒 Owner only!")
                return
            sub = parts[1]
            res_own = await self.mtproto.set_owner_vault_state(sub)
            await self.db.set_setting("OWNER_VAULT_DISABLED", "true" if res_own.get("owner_disabled") else "false")
            await _ack("🛑 Owner String Left / Disabled!" if res_own.get("owner_disabled") else "🟢 Owner Vault Re-Enabled!")
            await self._handle_vault_manager(chat_id, None, uid, owner_panel=True, edit_mid=msg.get("message_id"))
            return

        if action in ("wo", "woref", "wotk", "worejoin", "wolook"):
            mode, uv = await self._get_vault_context(uid or 0)
            if mode == "none":
                await _ack("🔑 Connect your String Session first (/string)!")
                return
            if action == "wolook":
                tgt_cid = parts[1] if len(parts) > 1 else ""
                await _ack("🔍 Inspecting Owned Chat...")
                res = await self.intel.lookup(tgt_cid, actor_id=uid, force_refresh=True)
                await self._send_intel_card(chat_id, res, reply_to_id=msg.get("message_id"), is_group=is_group)
                return
            if action == "worejoin":
                rest_parts = data.split(":", 3)
                cid_s = rest_parts[1] if len(rest_parts) > 1 else "0"
                fk = rest_parts[2] if len(rest_parts) > 2 else "left"
                pg = int(rest_parts[3]) if len(rest_parts) > 3 and rest_parts[3].isdigit() else 0
                cid_i = int(cid_s) if cid_s.lstrip("-").isdigit() else 0
                rj = (
                    await self.mtproto.rejoin_channel(cid_i)
                    if mode == "owner"
                    else await self.mtproto.rejoin_channel_for_user(uid, uv["session_string"], cid_i)
                )
                if rj.get("ok"):
                    await _ack("🟢 Rejoined channel!")
                elif rj.get("dead"):
                    await _ack("⚠️ Channel no longer exists — removed from list!")
                else:
                    await _ack(f"⚠️ {str(rj.get('error') or 'Cannot rejoin')[:120]}")
                own = (
                    await self.mtproto.scan_ownership(force=bool(rj.get("ok")))
                    if mode == "owner"
                    else await self.mtproto.scan_ownership_for_user(uid, uv["session_string"], force=bool(rj.get("ok")))
                )
                if not own.get("ok"):
                    return
                rich, fb, inline_mk = render_ownership_rich_html(
                    own, filter_key=fk, page=pg, bot_username=self.bot_username, public_url=self.settings.public_url, has_user_vault=(mode == "user")
                )
                await self.bot_api.edit_rich_message(chat_id, msg.get("message_id"), rich, reply_markup=inline_mk)
                return
            if action == "wotk":
                await _ack("👻 Running Takeout Left Scan...")
                own = (
                    await self.mtproto.scan_left_channels_takeout()
                    if mode == "owner"
                    else await self.mtproto.scan_left_channels_takeout_for_user(uid, uv["session_string"])
                )
                if not own.get("ok"):
                    await self.bot_api.send_message(chat_id, f"⚠️ <b>Takeout Scan Notice:</b>\n{_esc(own.get('error'))}")
                    return
                fk, pg = "left", 0
            elif action == "woref":
                await _ack("🔄 Rescanning...")
                own = (
                    await self.mtproto.scan_ownership(force=True)
                    if mode == "owner"
                    else await self.mtproto.scan_ownership_for_user(uid, uv["session_string"], force=True)
                )
                fk, pg = (parts[1] if len(parts) > 1 else "all"), 0
            else:
                fk = parts[1] if len(parts) > 1 else "all"
                pg = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
                await _ack(f"📂 {fk.upper()} p.{pg + 1}")
                own = (
                    await self.mtproto.scan_ownership()
                    if mode == "owner"
                    else await self.mtproto.scan_ownership_for_user(uid, uv["session_string"])
                )
            if not own.get("ok"):
                return
            rich, fb, inline_mk = render_ownership_rich_html(
                own, filter_key=fk, page=pg, bot_username=self.bot_username, public_url=self.settings.public_url, has_user_vault=(mode == "user")
            )
            res_ed = await self.bot_api.edit_rich_message(chat_id, msg.get("message_id"), rich, reply_markup=inline_mk)
            if not res_ed.get("ok"):
                await self.bot_api.send_rich_message(chat_id, rich, fb, reply_markup=inline_mk)
            return

        if action in ("hist", "histref", "histdeep") and len(parts) == 3:
            eid_str = parts[2]
            await _ack("🔍 Deep Scanning Archive..." if action == "histdeep" else ("🔄 Refreshing Live History..." if action == "histref" else "🕰️ Checking Live History..."))
            await self._handle_history_cmd(
                chat_id,
                None,
                uid or 0,
                eid_str,
                ephem=ephem_cb,
                is_private=not is_group,
                deep=(action == "histdeep"),
                edit_msg_id=msg.get("message_id") if action in ("histref", "histdeep") else None,
            )
            return

        await _ack("⏳ Fetching...")
        if action == "pfp" and len(parts) == 3:
            await self._deliver_pfps(chat_id, parts[2], msg.get("message_id"))
        elif action == "wtch" and len(parts) == 3 and uid:
            etype, eid_str = parts[1], parts[2]
            eid = int(eid_str) if eid_str.lstrip("-").isdigit() else None
            ekey = f"{etype}:{eid_str}"
            currently = await self.db.is_watched(entity_id=eid, target_key=ekey)
            if currently:
                await self.db.unwatch_peer(entity_id=eid, target_key=ekey)
                await self.bot_api.send_message(chat_id, f"🔕 Stopped watching <code>{_esc(eid_str)}</code>.", ephemeral_params=ephem_cb)
            else:
                snap = await self.db.get_snapshot(entity_id=eid) or {}
                await self.db.watch_peer(ekey, eid, snap.get("username"), etype, snap.get("full_name") or eid_str, watcher_id=uid, notify=True)
                await self.bot_api.send_message(chat_id, f"👁️ <b>Live SangMata+ Watch ON</b> for <b>{_esc(snap.get('full_name') or eid_str)}</b>! Any Name, @Username, Bio or PFP change will alert you.", ephemeral_params=ephem_cb)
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
            instant_id_txt = f"🆔 <b>{_esc(title)}</b>\n• ID: <code>{_esc(eid_label)}</code>\n• Handle: {('@' + _esc(data['username'])) if data.get('username') else '<i>None</i>'}\n• DC: {_esc(dc_label)}"
            _, hist_fb = render_history_rich_html(
                title, eid_label, res.get("history") or [], self.bot_username,
                first_seen_ts=data.get("first_seen_ts"), lookup_count=int(data.get("lookup_count") or 1),
                current_username=data.get("username"),
            )
            results = [
                {
                    "type": "article",
                    "id": f"id_{eid_label}_{int(time.time())}",
                    "title": f"🆔 Instant ID: {eid_label} — {title}",
                    "description": f"Tap to drop Permanent ID + DC ({data.get('latency_ms', 0)}ms)",
                    "input_message_content": {"message_text": instant_id_txt, "parse_mode": "HTML", "link_preview_options": {"is_disabled": True}},
                    "reply_markup": {"inline_keyboard": [[{"text": f"📋 Copy ID ({eid_label})", "copy_text": {"text": str(eid_label)}, "style": "success"}]]},
                },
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
                    "id": f"hist_{eid_label}_{int(time.time())}",
                    "title": f"🕰️ SangMata+ History — {title} ({len(res.get('history') or [])} changes)",
                    "description": f"Name & Username History · Tracked since first lookup",
                    "input_message_content": {"message_text": hist_fb, "parse_mode": "HTML", "link_preview_options": {"is_disabled": True}},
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
