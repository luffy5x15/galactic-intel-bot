import asyncio
import base64
import io
import struct
import time
from datetime import datetime, timezone
from typing import Any

# Python 3.14 raises RuntimeError on import-time asyncio.get_event_loop() inside pyrogram.sync
try:
    asyncio.get_event_loop()
except RuntimeError:
    asyncio.set_event_loop(asyncio.new_event_loop())

from pyrogram import Client, raw

DC_REGIONS = {
    1: "DC 1 — Miami, US (Pluto)",
    2: "DC 2 — Amsterdam, NL (Venus)",
    3: "DC 3 — Miami, US (Aurora)",
    4: "DC 4 — Amsterdam, NL (Vesta)",
    5: "DC 5 — Singapore, SG (Flora)",
}

DC_REGION_SHORT = {
    1: "🇺🇸 North America (DC 1)",
    2: "🇳🇱 Europe (DC 2)",
    3: "🇺🇸 North America (DC 3)",
    4: "🇳🇱 Europe (DC 4)",
    5: "🇸🇬 Asia-Pacific (DC 5)",
}

ACCENT_COLORS = {
    0: "Red", 1: "Orange", 2: "Purple", 3: "Green", 4: "Cyan", 5: "Blue", 6: "Pink",
    7: "Crimson", 8: "Amber", 9: "Violet", 10: "Emerald", 11: "Teal", 12: "Indigo",
    13: "Magenta", 14: "Ruby", 15: "Gold", 16: "Lavender", 17: "Mint", 18: "Sky", 19: "Rose",
}


def decode_bot_file_id_dc(file_id: str | None) -> int | None:
    """Decode Datacenter ID (1..5) directly from a Telegram Bot API file_id."""
    if not file_id:
        return None
    try:
        pad = "=" * ((4 - len(file_id) % 4) % 4)
        raw_bytes = base64.urlsafe_b64decode(file_id + pad)
        out = bytearray()
        i = 0
        while i < len(raw_bytes):
            b = raw_bytes[i]
            if b == 0 and i + 1 < len(raw_bytes):
                out.extend(b"\x00" * raw_bytes[i + 1])
                i += 2
            else:
                out.append(b)
                i += 1
        if len(out) >= 8:
            _, dc_id = struct.unpack_from("<ii", out, 0)
            if 1 <= dc_id <= 10:
                return dc_id
    except Exception:
        return None
    return None


def _format_delta_ago(ts: int | None) -> str:
    if not ts:
        return ""
    sec = max(0, int(time.time() - ts))
    if sec < 60:
        return f"{sec}s ago"
    mins = sec // 60
    if mins < 60:
        return f"{mins}m ago"
    hrs, rem_m = divmod(mins, 60)
    if hrs < 24:
        return f"{hrs}h {rem_m}m ago" if rem_m else f"{hrs}h ago"
    days = hrs // 24
    return f"{days}d ago"


def _status_text(status_obj: Any, is_bot: bool) -> str:
    if is_bot:
        return "🤖 Bot Account"
    name = type(status_obj).__name__ if status_obj else ""
    if name == "UserStatusOffline":
        ago = _format_delta_ago(getattr(status_obj, "was_online", None))
        return f"⚫ Offline ({ago})" if ago else "⚫ Offline"
    mapping = {
        "UserStatusOnline": "🟢 Online Now",
        "UserStatusRecently": "🟡 Recently",
        "UserStatusLastWeek": "🟠 Within a week",
        "UserStatusLastMonth": "🔴 Within a month",
    }
    return mapping.get(name, "⚪ Hidden / Long ago")


def _extract_usernames(obj: Any) -> list[str]:
    out = []
    primary = getattr(obj, "username", None)
    if primary:
        out.append(primary)
    for u in getattr(obj, "usernames", None) or []:
        uname = getattr(u, "username", None)
        if uname and uname not in out and getattr(u, "active", True):
            out.append(uname)
    return out


class MtprotoBridge:
    """Lazy, thread-safe, in-memory Pyrogram MTProto client with TTL cache."""

    def __init__(self, api_id: int, api_hash: str, session_string: str, cache_ttl: int = 300):
        self.api_id = api_id
        self.api_hash = api_hash
        self.session_string = session_string
        self.cache_ttl = cache_ttl
        self.enabled = bool(api_id and api_hash and session_string)
        self._client: Client | None = None
        self._lock = asyncio.Lock()
        self._warm_lock = asyncio.Lock()
        self._last_warm_ts: float = 0.0
        self._cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._pfp_meta_cache: dict[str, tuple[float, list[tuple[str, bool]]]] = {}
        self._pfp_blob_cache: dict[tuple[str, int], tuple[float, tuple[bytes, str]]] = {}
        self._own_cache: tuple[float, dict[str, Any]] | None = None
        self._channel_hashes: dict[int, int] = {}
        self._takeout_left_raw: list[Any] = []
        self._prefetch_inflight: set[tuple[str, int]] = set()

    async def _ensure_client(self) -> Client | None:
        if not self.enabled:
            return None
        async with self._lock:
            if self._client is not None and self._client.is_connected:
                return self._client
            try:
                client = Client(
                    "galactic_mtproto_bridge",
                    api_id=self.api_id,
                    api_hash=self.api_hash,
                    session_string=self.session_string,
                    in_memory=True,
                    no_updates=True,
                )
                await client.start()
                self._client = client
                return self._client
            except Exception as e:
                print(f"[MTProto] Connection failed: {e}")
                self._client = None
                return None

    async def warmup(self, force: bool = False, limit: int = 200) -> int:
        """Populate Pyrogram's in-memory peer cache (dialogs + contacts) so numeric IDs resolve fast."""
        if not self.enabled:
            return 0
        now = time.time()
        if not force and self._last_warm_ts and (now - self._last_warm_ts) < 180:
            return 0
        async with self._warm_lock:
            if not force and self._last_warm_ts and (time.time() - self._last_warm_ts) < 180:
                return 0
            client = await self._ensure_client()
            if not client:
                return 0
            count = 0
            try:
                async def _load_dlgs():
                    n = 0
                    async for _ in client.get_dialogs(limit=limit):
                        n += 1
                    return n

                async def _load_contacts():
                    cs = await client.get_contacts()
                    return len(cs or [])

                d_cnt, c_cnt = await asyncio.gather(_load_dlgs(), _load_contacts(), return_exceptions=True)
                if isinstance(d_cnt, int):
                    count += d_cnt
                if isinstance(c_cnt, int):
                    count += c_cnt
                self._last_warm_ts = time.time()
                print(f"[MTProto] Warmed peer cache ({d_cnt} dialogs, {c_cnt} contacts)")
                # Pre-warm ownership & left-channel vault silently if not cached yet
                if not self._own_cache:
                    asyncio.create_task(self.scan_ownership())
            except Exception as e:
                print(f"[MTProto] Warmup error: {e}")
            return count

    async def close(self) -> None:
        async with self._lock:
            if self._client is not None:
                try:
                    await self._client.stop()
                except Exception:
                    pass
                self._client = None

    def _cache_get(self, key: str) -> dict[str, Any] | None:
        hit = self._cache.get(key)
        if not hit:
            return None
        ts, data = hit
        if time.time() - ts > self.cache_ttl:
            self._cache.pop(key, None)
            return None
        return dict(data)

    def _cache_set(self, key: str, data: dict[str, Any]) -> None:
        if len(self._cache) > 500:
            # Evict oldest quarter cleanly
            oldest = sorted(self._cache.items(), key=lambda kv: kv[1][0])[:125]
            for k, _ in oldest:
                self._cache.pop(k, None)
        self._cache[key] = (time.time(), dict(data))

    async def inspect_peer(self, target: str | int, bypass_cache: bool = False) -> dict[str, Any] | None:
        norm_key = str(target).strip().lstrip("@").lower()
        if not bypass_cache:
            cached = self._cache_get(norm_key)
            if cached:
                return cached

        client = await self._ensure_client()
        if not client:
            return None

        try:
            lookup_arg: str | int = target
            if isinstance(target, str) and target.strip().lstrip("-").isdigit():
                lookup_arg = int(target.strip())

            try:
                peer = await client.resolve_peer(lookup_arg)
            except Exception as resolve_err:
                if isinstance(lookup_arg, int) and ("PEER_ID_INVALID" in str(resolve_err) or "ID not found" in str(resolve_err)):
                    await self.warmup(force=not bool(self._last_warm_ts), limit=250)
                    peer = await client.resolve_peer(lookup_arg)
                else:
                    raise

            if isinstance(peer, (raw.types.InputPeerUser, raw.types.InputPeerSelf)):
                result = await self._inspect_user(client, peer)
            elif isinstance(peer, raw.types.InputPeerChannel):
                result = await self._inspect_channel(client, peer)
            elif isinstance(peer, raw.types.InputPeerChat):
                result = await self._inspect_basic_group(client, peer)
            else:
                result = None

            if result:
                self._cache_set(norm_key, result)
                if result.get("entity_id"):
                    self._cache_set(str(result["entity_id"]), result)
                if result.get("username"):
                    self._cache_set(result["username"].lstrip("@").lower(), result)
            return result
        except Exception as e:
            print(f"[MTProto] inspect_peer({target}) failed: {e}")
            return None

    async def _inspect_user(self, client: Client, peer: Any) -> dict[str, Any]:
        input_user = (
            raw.types.InputUser(user_id=peer.user_id, access_hash=peer.access_hash)
            if isinstance(peer, raw.types.InputPeerUser)
            else raw.types.InputUserSelf()
        )
        full, photos_res = await asyncio.gather(
            client.invoke(raw.functions.users.GetFullUser(id=peer)),
            client.invoke(raw.functions.photos.GetUserPhotos(user_id=input_user, offset=0, max_id=0, limit=1)),
            return_exceptions=True,
        )
        if isinstance(full, Exception):
            raise full
        u = full.users[0]
        fu = full.full_user
        is_bot = bool(getattr(u, "bot", False))
        usernames = _extract_usernames(u)
        primary_un = usernames[0] if usernames else None

        photo = getattr(u, "photo", None)
        dc_id = getattr(photo, "dc_id", None) if photo else None
        if not dc_id:
            for alt_p in (getattr(fu, "profile_photo", None), getattr(fu, "fallback_photo", None), getattr(fu, "personal_photo", None)):
                if alt_p and getattr(alt_p, "dc_id", None):
                    dc_id = alt_p.dc_id
                    break

        if not isinstance(photos_res, Exception):
            pfp_count = getattr(photos_res, "count", None)
            if pfp_count is None:
                pfp_count = len(getattr(photos_res, "photos", []) or [])
        else:
            pfp_count = 1 if dc_id else 0

        # Personal channel resolution from embedded chats list
        personal_ch = None
        pch_id = getattr(fu, "personal_channel_id", None)
        if pch_id:
            for ch in getattr(full, "chats", []) or []:
                if getattr(ch, "id", None) == pch_id:
                    personal_ch = {
                        "id": int(f"-100{ch.id}"),
                        "title": getattr(ch, "title", "Channel"),
                        "username": getattr(ch, "username", None),
                    }
                    break

        color_obj = getattr(u, "color", None)
        accent = ACCENT_COLORS.get(getattr(color_obj, "color", -1), None) if color_obj else None

        bday_obj = getattr(fu, "birthday", None)
        birthday_str = ""
        if bday_obj and getattr(bday_obj, "day", None) and getattr(bday_obj, "month", None):
            yr = getattr(bday_obj, "year", None)
            birthday_str = f"{bday_obj.day:02d}/{bday_obj.month:02d}" + (f"/{yr}" if yr else "")

        privacy_flags = []
        if getattr(fu, "private_forward_name", None):
            privacy_flags.append("Private Forwards")
        if getattr(fu, "voice_messages_forbidden", False):
            privacy_flags.append("No Voice Msgs")
        if getattr(fu, "read_dates_private", False):
            privacy_flags.append("Hidden Read Dates")
        if getattr(fu, "contact_require_premium", False):
            privacy_flags.append("Premium DM Only")
        if getattr(u, "stories_hidden", False) or getattr(u, "stories_unavailable", False):
            privacy_flags.append("Hidden Stories")

        bot_features = []
        if is_bot:
            bot_features.append("Groups OK" if not getattr(u, "bot_nochats", False) else "No Groups")
            bot_features.append("Reads All Msgs" if getattr(u, "bot_chat_history", False) else "Privacy Mode")
            if getattr(u, "bot_inline_placeholder", None):
                bot_features.append("Inline")
            if getattr(u, "bot_has_main_app", False):
                bot_features.append("Main Mini App")
            if getattr(u, "bot_business", False):
                bot_features.append("Business")
            if getattr(fu, "starref_program", None):
                permille = getattr(fu.starref_program, "commission_permille", 0)
                if permille:
                    bot_features.append(f"Affiliate {permille / 10:.1f}%")

        badges = []
        if getattr(u, "verified", False):
            badges.append("Verified")
        if getattr(u, "premium", False):
            badges.append("Premium")
        if getattr(u, "support", False):
            badges.append("Telegram Support")
        if getattr(u, "mutual_contact", False):
            badges.append("Mutual Contact")
        elif getattr(u, "contact", False):
            badges.append("Saved Contact")
        if getattr(u, "bot_business", False):
            badges.append("Business Bot")
        if is_bot:
            badges.append("Bot")
        if getattr(u, "deleted", False):
            badges.append("Deleted Account")

        full_name = " ".join(p for p in [getattr(u, "first_name", ""), getattr(u, "last_name", "")] if p).strip()
        bot_verif = getattr(fu, "bot_verification", None)

        return {
            "source": "Bot API + MTProto",
            "entity_type": "bot" if is_bot else "user",
            "entity_id": u.id,
            "peer_id": u.id,
            "full_name": full_name or "(No Name)",
            "first_name": getattr(u, "first_name", "") or "",
            "last_name": getattr(u, "last_name", "") or "",
            "username": primary_un,
            "all_usernames": usernames,
            "phone_number": f"+{u.phone}" if getattr(u, "phone", None) else "",
            "bio": getattr(fu, "about", "") or "",
            "dc_id": dc_id,
            "datacenter": DC_REGIONS.get(dc_id, "Hidden / No PFP"),
            "region": DC_REGION_SHORT.get(dc_id, "Hidden / No PFP"),
            "last_seen": _status_text(getattr(u, "status", None), is_bot),
            "lang_code": getattr(u, "lang_code", None),
            "pfp_count": pfp_count,
            "has_video_pfp": bool(getattr(photo, "has_video", False)) if photo else False,
            "badges": badges or ["Standard"],
            "is_verified": bool(getattr(u, "verified", False)),
            "is_premium": bool(getattr(u, "premium", False)),
            "is_scam": bool(getattr(u, "scam", False)),
            "is_fake": bool(getattr(u, "fake", False)),
            "is_restricted": bool(getattr(u, "restricted", False)),
            "is_deleted": bool(getattr(u, "deleted", False)),
            "is_bot": is_bot,
            "accent_color": accent,
            "birthday": birthday_str,
            "common_chats_count": int(getattr(fu, "common_chats_count", 0) or 0),
            "stargifts_count": int(getattr(fu, "stargifts_count", 0) or 0),
            "personal_channel": personal_ch,
            "voice_calls": bool(getattr(fu, "phone_calls_available", False)),
            "calls_private": bool(getattr(fu, "phone_calls_private", False)),
            "video_calls": bool(getattr(fu, "video_calls_available", False)),
            "privacy_flags": privacy_flags,
            "bot_features": bot_features,
            "bot_inline_placeholder": getattr(u, "bot_inline_placeholder", None),
            "bot_active_users": getattr(u, "bot_active_users", None),
            "bot_verif_desc": getattr(bot_verif, "description", None) if bot_verif else None,
            "send_paid_stars": getattr(fu, "send_paid_messages_stars", None) or getattr(u, "send_paid_messages_stars", None),
        }

    async def _inspect_channel(self, client: Client, peer: Any) -> dict[str, Any]:
        full = await client.invoke(raw.functions.channels.GetFullChannel(channel=peer))
        ch = full.chats[0]
        fc = full.full_chat
        chat_id = int(f"-100{ch.id}")
        usernames = _extract_usernames(ch)
        primary_un = usernames[0] if usernames else None
        is_broadcast = bool(getattr(ch, "broadcast", False))
        is_forum = bool(getattr(ch, "forum", False))
        is_giga = bool(getattr(ch, "gigagroup", False))

        etype = "channel" if is_broadcast else ("forum" if is_forum else "supergroup")
        photo = getattr(ch, "photo", None)
        chat_photo = getattr(fc, "chat_photo", None)
        dc_id = getattr(photo, "dc_id", None) or getattr(chat_photo, "dc_id", None) or getattr(fc, "stats_dc", None)
        has_real_photo = bool(
            (photo and type(photo).__name__ != "ChatPhotoEmpty")
            or (chat_photo and type(chat_photo).__name__ != "PhotoEmpty")
        )
        if has_real_photo:
            try:
                pfp_count = await client.get_chat_photos_count(chat_id)
            except Exception:
                pfp_count = 1
        else:
            pfp_count = 0

        cdate = getattr(ch, "date", None)
        created_iso = datetime.fromtimestamp(cdate, tz=timezone.utc).strftime("%d %b %Y, %I:%M %p UTC") if cdate else None

        color_obj = getattr(ch, "color", None)
        accent = ACCENT_COLORS.get(getattr(color_obj, "color", -1), None) if color_obj else None
        sset = getattr(fc, "stickerset", None)
        eset = getattr(fc, "emojiset", None)
        linked_id = getattr(fc, "linked_chat_id", None)
        loc_obj = getattr(fc, "location", None)

        flags = []
        if is_giga:
            flags.append("Gigagroup")
        if getattr(ch, "noforwards", False):
            flags.append("Protected Content")
        if getattr(ch, "join_request", False):
            flags.append("Approval Req.")
        if getattr(ch, "join_to_send", False):
            flags.append("Join To Send")
        if getattr(fc, "antispam", False):
            flags.append("Aggressive Anti-Spam")
        if getattr(fc, "paid_media_allowed", False):
            flags.append("Paid Media")
        if getattr(ch, "autotranslation", False):
            flags.append("Auto-Translate")
        if getattr(ch, "call_active", False):
            flags.append("Live Voice Chat")
        if getattr(ch, "slowmode_enabled", False):
            flags.append(f"Slowmode {getattr(fc, 'slowmode_seconds', 0)}s")

        badges = []
        if getattr(ch, "verified", False):
            badges.append("Verified")
        if getattr(ch, "level", 0):
            badges.append(f"Boost Lvl {ch.level}")
        if is_forum:
            badges.append("Forum Topics")

        return {
            "source": "Bot API + MTProto",
            "entity_type": etype,
            "entity_id": chat_id,
            "peer_id": ch.id,
            "title": getattr(ch, "title", "") or "(No Title)",
            "full_name": getattr(ch, "title", "") or "(No Title)",
            "username": primary_un,
            "all_usernames": usernames,
            "bio": getattr(fc, "about", "") or "",
            "dc_id": dc_id,
            "datacenter": DC_REGIONS.get(dc_id, "Unknown"),
            "region": DC_REGION_SHORT.get(dc_id, "Unknown"),
            "created_ts": cdate,
            "created_str": created_iso,
            "created_exact": True,
            "members_count": int(getattr(fc, "participants_count", 0) or getattr(ch, "participants_count", 0) or 0),
            "online_count": int(getattr(fc, "online_count", 0) or 0),
            "admins_count": int(getattr(fc, "admins_count", 0) or 0),
            "banned_count": int(getattr(fc, "banned_count", 0) or 0),
            "pfp_count": pfp_count,
            "linked_chat_id": int(f"-100{linked_id}") if linked_id else None,
            "stickerset": getattr(sset, "short_name", None) if sset else None,
            "emojiset": getattr(eset, "short_name", None) if eset else None,
            "chat_location": getattr(loc_obj, "address", None) if loc_obj else None,
            "stargifts_count": int(getattr(fc, "stargifts_count", 0) or 0),
            "requests_pending": int(getattr(fc, "requests_pending", 0) or 0),
            "send_paid_stars": getattr(ch, "send_paid_messages_stars", None),
            "accent_color": accent,
            "boosts_applied": int(getattr(fc, "boosts_applied", 0) or 0),
            "badges": badges or ["Public" if primary_un else "Private"],
            "is_verified": bool(getattr(ch, "verified", False)),
            "is_scam": bool(getattr(ch, "scam", False)),
            "is_fake": bool(getattr(ch, "fake", False)),
            "is_restricted": bool(getattr(ch, "restricted", False)),
            "protected_content": bool(getattr(ch, "noforwards", False)),
            "flags": flags,
        }

    async def _inspect_basic_group(self, client: Client, peer: Any) -> dict[str, Any]:
        full = await client.invoke(raw.functions.messages.GetFullChat(chat_id=peer.chat_id))
        ch = full.chats[0]
        fc = full.full_chat
        chat_id = -abs(ch.id)
        photo = getattr(ch, "photo", None)
        dc_id = getattr(photo, "dc_id", None) if photo else None
        cdate = getattr(ch, "date", None)
        return {
            "source": "Bot API + MTProto",
            "entity_type": "group",
            "entity_id": chat_id,
            "peer_id": ch.id,
            "title": getattr(ch, "title", "") or "Group",
            "full_name": getattr(ch, "title", "") or "Group",
            "username": None,
            "all_usernames": [],
            "bio": getattr(fc, "about", "") or "",
            "dc_id": dc_id,
            "datacenter": DC_REGIONS.get(dc_id, "Unknown"),
            "region": DC_REGION_SHORT.get(dc_id, "Unknown"),
            "created_ts": cdate,
            "created_str": datetime.fromtimestamp(cdate, tz=timezone.utc).strftime("%d %b %Y, %I:%M %p UTC") if cdate else None,
            "created_exact": bool(cdate),
            "members_count": int(getattr(ch, "participants_count", 0) or 0),
            "online_count": 0,
            "admins_count": 0,
            "pfp_count": 1 if photo else 0,
            "badges": ["Basic Group"],
            "is_verified": False,
            "is_scam": False,
            "is_fake": False,
            "is_restricted": False,
            "flags": [],
        }

    @staticmethod
    def _read_downloaded_bytes(res: Any, default_is_vid: bool = False) -> tuple[bytes, str] | None:
        try:
            if isinstance(res, io.BytesIO):
                blob = res.getvalue()
                fname = getattr(res, "name", "") or ""
            elif isinstance(res, (bytes, bytearray)):
                blob = bytes(res)
                fname = ""
            else:
                return None
            if not blob:
                return None
            ext = "mp4" if (fname.endswith(".mp4") or default_is_vid) else "jpg"
            return blob, ext
        finally:
            if isinstance(res, io.BytesIO):
                res.close()

    async def _get_pfp_meta_list(self, target: int | str, min_count: int = 25) -> list[tuple[str, str, bool]]:
        norm_key = str(target).strip().lstrip("@").lower()
        now = time.time()
        hit = self._pfp_meta_cache.get(norm_key)
        if hit and (now - hit[0]) < self.cache_ttl:
            if min_count <= len(hit[1]) or len(hit[1]) < 25:
                return hit[1]

        client = await self._ensure_client()
        if not client:
            return []

        items: list[tuple[str, str, bool]] = []
        target_arg: int | str = int(target) if isinstance(target, str) and target.strip().lstrip("-").isdigit() else target
        lim = max(25, min(200, min_count + 15))
        try:
            async for photo in client.get_chat_photos(target_arg, limit=lim):
                fid = getattr(photo, "file_id", None)
                if not fid:
                    continue
                is_vid = bool(getattr(photo, "video_sizes", None))
                prev_fid = fid
                if not is_vid and (getattr(photo, "file_size", 0) or 0) > 45000:
                    thumbs = getattr(photo, "thumbs", None) or []
                    good = [th for th in thumbs if (getattr(th, "width", 0) or 0) >= 320 and getattr(th, "file_id", None)]
                    if good:
                        prev_fid = min(good, key=lambda th: getattr(th, "file_size", 999999) or 999999).file_id
                items.append((fid, prev_fid, is_vid))
        except Exception as e:
            print(f"[MTProto] _get_pfp_meta_list({target}) err: {e}")
        if items:
            if len(self._pfp_meta_cache) > 250:
                self._pfp_meta_cache.clear()
            self._pfp_meta_cache[norm_key] = (now, items)
        return items

    async def get_pfp_at(self, target: int | str, index: int = 0, fast_preview: bool = True) -> tuple[bytes, str, int, int] | None:
        """Fetch and cache a single PFP (photo or video) at zero-based index."""
        norm_key = str(target).strip().lstrip("@").lower()
        req_count = max(1, index + 2) if index >= 0 else 1
        meta_list = await self._get_pfp_meta_list(target, min_count=req_count)
        if not meta_list:
            return None

        total = len(meta_list)
        actual_idx = index % total
        now = time.time()
        blob_key = (norm_key, actual_idx)
        cached = self._pfp_blob_cache.get(blob_key)
        if cached and (now - cached[0]) < self.cache_ttl:
            blob, fname = cached[1]
            return blob, fname, actual_idx, total

        client = await self._ensure_client()
        if not client:
            return None

        full_fid, prev_fid, is_vid = meta_list[actual_idx]
        dl_fid = prev_fid if (fast_preview and not is_vid) else full_fid
        try:
            res = await client.download_media(dl_fid, in_memory=True)
            parsed = self._read_downloaded_bytes(res, default_is_vid=is_vid)
            if not parsed:
                return None
            blob, ext = parsed
            fname = f"pfp_{actual_idx + 1}.{ext}"
            if len(self._pfp_blob_cache) > 160:
                oldest = sorted(self._pfp_blob_cache.items(), key=lambda kv: kv[1][0])[:50]
                for k, _ in oldest:
                    self._pfp_blob_cache.pop(k, None)
            self._pfp_blob_cache[blob_key] = (now, (blob, fname))
            return blob, fname, actual_idx, total
        except Exception as e:
            print(f"[MTProto] get_pfp_at({target}, {index}) err: {e}")
            return None

    async def prefetch_neighbors(self, target: int | str, cur_idx: int, total: int) -> None:
        """Silently warm Next & Prev PFPs in RAM so flip clicks feel instantaneous."""
        if not self.enabled or total <= 1:
            return
        norm_key = str(target).strip().lstrip("@").lower()
        neighbors = [(cur_idx + 1) % total]
        if total > 2:
            neighbors.append((cur_idx - 1) % total)
        for ni in neighbors:
            key = (norm_key, ni)
            if key in self._prefetch_inflight:
                continue
            cached = self._pfp_blob_cache.get(key)
            if cached and (time.time() - cached[0]) < self.cache_ttl:
                continue
            self._prefetch_inflight.add(key)
            try:
                await self.get_pfp_at(target, ni, fast_preview=True)
            finally:
                self._prefetch_inflight.discard(key)

    async def get_pfp_batch(self, target: int | str, start: int = 0, count: int = 8, fast_preview: bool = False) -> list[tuple[bytes, str, int]]:
        """Download up to `count` PFPs in parallel for native slideshow / album view."""
        meta_list = await self._get_pfp_meta_list(target, min_count=start + count)
        if not meta_list:
            return []
        total = len(meta_list)
        take = min(count, total)
        indices = [(start + i) % total for i in range(take)]
        fetched = await asyncio.gather(*(self.get_pfp_at(target, idx, fast_preview=fast_preview) for idx in indices), return_exceptions=True)
        out: list[tuple[bytes, str, int]] = []
        for item in fetched:
            if isinstance(item, tuple) and len(item) == 4:
                out.append((item[0], item[1], item[2]))
        return out

    async def download_pfps(self, target: int | str, limit: int = 5) -> list[tuple[bytes, str]]:
        batch = await self.get_pfp_batch(target, start=0, count=limit)
        return [(blob, fname) for blob, fname, _ in batch]

    @staticmethod
    def _format_admin_rights(rights: Any, is_creator: bool) -> list[str]:
        if is_creator:
            return ["👑 Full Creator"]
        if not rights:
            return []
        flags = [
            ("change_info", "Info"),
            ("post_messages", "Post"),
            ("edit_messages", "Edit"),
            ("delete_messages", "Delete"),
            ("ban_users", "Ban"),
            ("invite_users", "Invite"),
            ("pin_messages", "Pin"),
            ("manage_topics", "Topics"),
            ("manage_call", "Calls"),
            ("add_admins", "AddAdmins"),
            ("anonymous", "Anon"),
            ("post_stories", "Stories"),
        ]
        # Support both raw.types.ChatAdminRights and Pyrogram ChatPrivileges attributes
        out = []
        for attr, label in flags:
            if getattr(rights, attr, False) or getattr(rights, f"can_{attr}", False):
                out.append(label)
        return out or ["Admin"]

    def _serialize_owned_chat(self, c: Any, status: str, is_creator: bool, rights_obj: Any = None, source_tag: str = "Dialogs") -> dict[str, Any]:
        is_channel_obj = bool(getattr(c, "broadcast", False) or getattr(c, "megagroup", False) or getattr(c, "access_hash", None))
        if hasattr(c, "type") and not hasattr(c, "access_hash"):
            # Pyrogram high-level Chat fallback
            ctype = str(c.type).split(".")[-1].lower()
            chat_id = c.id
            raw_id = abs(int(str(chat_id).replace("-100", "")))
            usernames = [c.username] if c.username else []
            cdate = None
            dc_id = getattr(getattr(c, "photo", None), "dc_id", None) if getattr(c, "photo", None) else None
            members = int(getattr(c, "members_count", 0) or 0)
            boost_lvl = 0
        else:
            raw_id = int(c.id)
            chat_id = int(f"-100{raw_id}") if is_channel_obj else -abs(raw_id)
            if getattr(c, "access_hash", None):
                self._channel_hashes[raw_id] = int(c.access_hash)
            if getattr(c, "broadcast", False):
                ctype = "channel"
            elif getattr(c, "forum", False):
                ctype = "forum"
            elif getattr(c, "megagroup", False):
                ctype = "supergroup"
            else:
                ctype = "group"
            usernames = _extract_usernames(c)
            cdate = getattr(c, "date", None)
            photo = getattr(c, "photo", None)
            dc_id = getattr(photo, "dc_id", None) if photo else None
            members = int(getattr(c, "participants_count", 0) or 0)
            boost_lvl = int(getattr(c, "level", 0) or 0)

        primary_un = usernames[0] if usernames else None
        vis = "public" if primary_un else "private"
        role = "creator" if is_creator else "admin"
        created_str = datetime.fromtimestamp(cdate, tz=timezone.utc).strftime("%d %b %Y") if cdate else "—"

        return {
            "chat_id": chat_id,
            "raw_id": raw_id,
            "title": getattr(c, "title", "") or "(Untitled Chat)",
            "username": primary_un,
            "all_usernames": usernames,
            "kind": ctype,
            "visibility": vis,
            "role": role,
            "status": status,
            "is_left": status in ("left", "inactive"),
            "members_count": members,
            "dc_id": dc_id,
            "created_ts": cdate,
            "created_str": created_str,
            "boost_level": boost_lvl,
            "verified": bool(getattr(c, "verified", False)),
            "scam": bool(getattr(c, "scam", False)),
            "rights": self._format_admin_rights(rights_obj, is_creator),
            "sources": [source_tag],
        }

    async def scan_ownership(self, force: bool = False) -> dict[str, Any]:
        """Deep audit of Public Owned, Private Owned, Left/Inactive Owned, and Admined Chats."""
        now = time.time()
        if not force and self._own_cache and (now - self._own_cache[0]) < 120.0:
            return self._own_cache[1]

        client = await self._ensure_client()
        if not client:
            return {"ok": False, "error": "MTProto bridge is disabled."}

        t0 = time.perf_counter()

        async def _load_dialogs():
            items = []
            async for d in client.get_dialogs(limit=500):
                items.append(d)
            return items

        pub_res, inact_res, disc_res, dlgs_res = await asyncio.gather(
            client.invoke(raw.functions.channels.GetAdminedPublicChannels()),
            client.invoke(raw.functions.channels.GetInactiveChannels()),
            client.invoke(raw.functions.channels.GetGroupsForDiscussion()),
            _load_dialogs(),
            return_exceptions=True,
        )

        merged: dict[int, dict[str, Any]] = {}
        active_chat_ids: set[int] = set()

        def _upsert(entry: dict[str, Any]) -> None:
            cid = entry["chat_id"]
            existing = merged.get(cid)
            if not existing:
                merged[cid] = entry
                return
            # Prefer creator over admin, active or explicit left carefully resolved, richer metadata wins
            for s in entry["sources"]:
                if s not in existing["sources"]:
                    existing["sources"].append(s)
            if entry["role"] == "creator":
                existing["role"] = "creator"
                existing["rights"] = ["👑 Full Creator"]
            elif not existing["rights"] and entry["rights"]:
                existing["rights"] = entry["rights"]
            if entry["status"] == "left":
                existing["status"] = "left"
                existing["is_left"] = True
            elif entry["status"] == "active":
                existing["status"] = "active"
                existing["is_left"] = False
            if entry["members_count"] > existing["members_count"]:
                existing["members_count"] = entry["members_count"]
            if not existing["created_ts"] and entry["created_ts"]:
                existing["created_ts"] = entry["created_ts"]
                existing["created_str"] = entry["created_str"]
            if not existing["username"] and entry["username"]:
                existing["username"] = entry["username"]
                existing["visibility"] = "public"
            for u in entry["all_usernames"]:
                if u not in existing["all_usernames"]:
                    existing["all_usernames"].append(u)

        # 1. Dialogs (active chats)
        if isinstance(dlgs_res, list):
            for d in dlgs_res:
                c = getattr(d, "chat", None)
                if not c:
                    continue
                rc = getattr(c, "_raw", None)
                is_creator = bool(getattr(c, "is_creator", False) or getattr(rc, "creator", False))
                adm = getattr(rc, "admin_rights", None) or getattr(c, "privileges", None)
                is_left = bool(getattr(rc, "left", False))
                if not is_left:
                    active_chat_ids.add(c.id)
                if not (is_creator or adm):
                    continue
                raw_obj = rc if rc is not None else c
                # Keep Pyrogram chat.members_count / id if rc lacks participants_count
                entry = self._serialize_owned_chat(raw_obj, "left" if is_left else "active", is_creator, adm, "Dialogs")
                if not entry["members_count"] and getattr(c, "members_count", None):
                    entry["members_count"] = int(c.members_count)
                _upsert(entry)

        # 2. Public Owned / Admined (includes left=True public channels!)
        if not isinstance(pub_res, Exception):
            for c in getattr(pub_res, "chats", []) or []:
                is_creator = bool(getattr(c, "creator", False))
                adm = getattr(c, "admin_rights", None)
                if not (is_creator or adm):
                    continue
                st = "left" if getattr(c, "left", False) else "active"
                _upsert(self._serialize_owned_chat(c, st, is_creator, adm, "AdminedPublic"))

        # 3. Discussion-eligible Supergroups / Linked Groups
        if not isinstance(disc_res, Exception):
            for c in getattr(disc_res, "chats", []) or []:
                is_creator = bool(getattr(c, "creator", False))
                adm = getattr(c, "admin_rights", None)
                if not (is_creator or adm):
                    continue
                st = "left" if getattr(c, "left", False) else ("active" if int(f"-100{c.id}") in active_chat_ids else "inactive")
                _upsert(self._serialize_owned_chat(c, st, is_creator, adm, "DiscussionGroups"))

        # 4. Inactive / Left Channels (often reveals private & public channels you left/archived!)
        if not isinstance(inact_res, Exception):
            for c in getattr(inact_res, "chats", []) or []:
                is_creator = bool(getattr(c, "creator", False))
                adm = getattr(c, "admin_rights", None)
                if not (is_creator or adm):
                    continue
                cid_norm = int(f"-100{c.id}")
                st = "left" if getattr(c, "left", False) else ("active" if cid_norm in active_chat_ids else "inactive")
                _upsert(self._serialize_owned_chat(c, st, is_creator, adm, "InactiveChannels"))

        # 5. Any cached Takeout Left Channels from explicit scan_left_channels_takeout()
        for c in self._takeout_left_raw:
            is_creator = bool(getattr(c, "creator", False))
            adm = getattr(c, "admin_rights", None)
            if not (is_creator or adm):
                continue
            _upsert(self._serialize_owned_chat(c, "left", is_creator, adm, "TakeoutLeft"))

        items = sorted(merged.values(), key=lambda x: (x["created_ts"] or 0), reverse=True)

        left_owned = [x for x in items if x["role"] == "creator" and x["is_left"]]
        pub_owned = [x for x in items if x["role"] == "creator" and not x["is_left"] and x["visibility"] == "public"]
        priv_owned = [x for x in items if x["role"] == "creator" and not x["is_left"] and x["visibility"] == "private"]
        admined = [x for x in items if x["role"] == "admin"]

        # Count how many public owned+admined slots occupy Telegram's public link quota
        pub_slots = sum(1 for x in items if x["role"] == "creator" and x["visibility"] == "public")

        payload = {
            "ok": True,
            "latency_ms": max(1, round((time.perf_counter() - t0) * 1000)),
            "takeout_scanned": bool(self._takeout_left_raw),
            "summary": {
                "total": len(items),
                "public_owned": len(pub_owned),
                "private_owned": len(priv_owned),
                "left_owned": len(left_owned),
                "left_owned_public": sum(1 for x in left_owned if x["visibility"] == "public"),
                "left_owned_private": sum(1 for x in left_owned if x["visibility"] == "private"),
                "admined": len(admined),
                "admined_left": sum(1 for x in admined if x["is_left"]),
                "public_slots_used": pub_slots,
            },
            "items": items,
            "left_owned": left_owned,
            "public_owned": pub_owned,
            "private_owned": priv_owned,
            "admined": admined,
        }
        self._own_cache = (time.time(), payload)
        return payload

    async def scan_left_channels_takeout(self) -> dict[str, Any]:
        """Use Telegram Takeout + channels.GetLeftChannels to uncover ALL left owned/admined chats."""
        client = await self._ensure_client()
        if not client:
            return {"ok": False, "error": "MTProto bridge not connected."}
        try:
            tk = await client.invoke(raw.functions.account.InitTakeoutSession(message_channels=True, message_megagroups=True))
        except Exception as e:
            msg = str(e)
            if "TAKEOUT_INIT_DELAY" in msg:
                return {
                    "ok": False,
                    "needs_approval": True,
                    "error": f"Telegram requires approval in your `777000` Service Chat ({msg}). Open Telegram's message from Telegram (777000), tap Allow Export, then re-run!",
                }
            return {"ok": False, "error": msg}

        collected: list[Any] = []
        try:
            offset = 0
            for _ in range(15):
                res = await client.invoke(
                    raw.functions.InvokeWithTakeout(
                        takeout_id=tk.id,
                        query=raw.functions.channels.GetLeftChannels(offset=offset),
                    )
                )
                chats = getattr(res, "chats", []) or []
                if not chats:
                    break
                collected.extend(chats)
                offset += len(chats)
                total = getattr(res, "count", None)
                if total is not None and len(collected) >= total:
                    break
        finally:
            try:
                await client.invoke(raw.functions.account.FinishTakeoutSession(success=True))
            except Exception:
                pass

        self._takeout_left_raw = collected
        self._own_cache = None
        return await self.scan_ownership(force=True)

    async def rejoin_channel(self, chat_id: int) -> dict[str, Any]:
        """Attempt to rejoin one of the Owner's own Left Channels/Supergroups using cached access_hash."""
        client = await self._ensure_client()
        if not client:
            return {"ok": False, "error": "MTProto not connected."}
        raw_id = abs(int(str(chat_id).replace("-100", "")))
        if raw_id not in self._channel_hashes:
            await self.scan_ownership(force=True)
        ah = self._channel_hashes.get(raw_id)
        try:
            if ah:
                await client.invoke(raw.functions.channels.JoinChannel(channel=raw.types.InputChannel(channel_id=raw_id, access_hash=ah)))
            else:
                await client.join_chat(chat_id)
            self._own_cache = None
            return {"ok": True, "chat_id": chat_id}
        except Exception as e:
            return {"ok": False, "error": str(e)}
