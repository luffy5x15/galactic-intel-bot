import asyncio
import io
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


def _status_text(status_obj: Any, is_bot: bool) -> str:
    if is_bot:
        return "🤖 Bot Account"
    name = type(status_obj).__name__ if status_obj else ""
    mapping = {
        "UserStatusOnline": "🟢 Online",
        "UserStatusOffline": "⚫ Offline",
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
        self._cache: dict[str, tuple[float, dict[str, Any]]] = {}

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

            peer = await client.resolve_peer(lookup_arg)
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
        full = await client.invoke(raw.functions.users.GetFullUser(id=peer))
        u = full.users[0]
        fu = full.full_user
        is_bot = bool(getattr(u, "bot", False))
        usernames = _extract_usernames(u)
        primary_un = usernames[0] if usernames else None

        photo = getattr(u, "photo", None)
        dc_id = getattr(photo, "dc_id", None) if photo else None
        try:
            pfp_count = await client.get_chat_photos_count(u.id)
        except Exception:
            pfp_count = 1 if photo else 0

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
            privacy_flags.append("No/Hidden Stories")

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

        badges = []
        if getattr(u, "verified", False):
            badges.append("Verified")
        if getattr(u, "premium", False):
            badges.append("Premium")
        if getattr(u, "support", False):
            badges.append("Telegram Support")
        if is_bot:
            badges.append("Bot")
        if getattr(u, "deleted", False):
            badges.append("Deleted Account")

        full_name = " ".join(p for p in [getattr(u, "first_name", ""), getattr(u, "last_name", "")] if p).strip()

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
            "datacenter": DC_REGIONS.get(dc_id, "Unknown / No PFP"),
            "region": DC_REGION_SHORT.get(dc_id, "Unknown"),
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
            "send_paid_stars": getattr(fu, "send_paid_messages_stars", None),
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
        dc_id = getattr(photo, "dc_id", None) if photo else getattr(fc, "stats_dc", None)
        try:
            pfp_count = await client.get_chat_photos_count(chat_id)
        except Exception:
            pfp_count = 1 if photo else 0

        cdate = getattr(ch, "date", None)
        created_iso = datetime.fromtimestamp(cdate, tz=timezone.utc).strftime("%d %b %Y, %I:%M %p UTC") if cdate else None

        color_obj = getattr(ch, "color", None)
        accent = ACCENT_COLORS.get(getattr(color_obj, "color", -1), None) if color_obj else None
        sset = getattr(fc, "stickerset", None)
        linked_id = getattr(fc, "linked_chat_id", None)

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
        if getattr(ch, "slowmode_enabled", False):
            flags.append(f"Slowmode {getattr(fc, 'slowmode_seconds', 0)}s")

        badges = []
        if getattr(ch, "verified", False):
            badges.append("Verified")
        if getattr(ch, "level", 0):
            badges.append(f"Boost Lvl {ch.level}")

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

    async def download_pfps(self, target: int | str, limit: int = 5) -> list[tuple[bytes, str]]:
        client = await self._ensure_client()
        if not client:
            return []
        results: list[tuple[bytes, str]] = []
        try:
            idx = 0
            async for photo in client.get_chat_photos(target, limit=limit):
                res = await client.download_media(photo.file_id, in_memory=True)
                try:
                    if isinstance(res, io.BytesIO):
                        blob = res.getvalue()
                        fname = getattr(res, "name", "") or ""
                    elif isinstance(res, (bytes, bytearray)):
                        blob = bytes(res)
                        fname = ""
                    else:
                        continue
                    if blob:
                        idx += 1
                        ext = "mp4" if fname.endswith(".mp4") else "jpg"
                        results.append((blob, f"pfp_{idx}.{ext}"))
                finally:
                    if isinstance(res, io.BytesIO):
                        res.close()
        except Exception as e:
            print(f"[MTProto] download_pfps({target}) err: {e}")
        return results
