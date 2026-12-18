import asyncio
import base64
import io
import struct
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

# Python 3.14 raises RuntimeError on import-time asyncio.get_event_loop() inside pyrogram.sync
try:
    asyncio.get_event_loop()
except RuntimeError:
    asyncio.set_event_loop(asyncio.new_event_loop())

from pyrogram import Client, handlers, raw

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

CHANNEL_ID_AGE_POINTS: list[tuple[int, int]] = [
    (1_005_640_892, 1442801664),   # Sep 2015 (@telegram)
    (1_172_107_443, 1601577338),   # Oct 2020
    (1_186_745_542, 1622994956),   # Jun 2021
    (1_593_947_578, 1629797348),   # Aug 2021
    (1_915_266_792, 1684756955),   # May-Sep 2023 (partitions)
    (1_980_000_000, 1696612215),   # Oct 2023
    (2_390_224_052, 1734982688),   # Dec 2024
    (2_496_288_922, 1737546418),   # Jan 2025
    (2_787_890_305, 1749393878),   # Jun 2025
    (3_060_431_631, 1756660000),   # Aug 2025
    (3_345_076_211, 1765115836),   # Dec 2025
    (3_812_140_702, 1772314490),   # Feb 2026
    (4_297_801_990, 1780414839),   # Jun 2026
    (4_430_870_954, 1791363604),   # Oct 2026
    (5_781_300_809, 1797151627),   # Dec 2026
    (5_923_344_193, 1797354864),   # Mid Dec 2026
]


def estimate_channel_creation(peer_id: int) -> tuple[int, str]:
    """Estimate channel/supergroup creation date from calibrated MTProto peer_id."""
    cid = abs(int(str(peer_id).replace("-100", "")))
    if cid <= CHANNEL_ID_AGE_POINTS[0][0]:
        ts = CHANNEL_ID_AGE_POINTS[0][1]
    elif cid >= CHANNEL_ID_AGE_POINTS[-1][0]:
        ts = min(int(time.time()), CHANNEL_ID_AGE_POINTS[-1][1])
    else:
        ts = CHANNEL_ID_AGE_POINTS[-1][1]
        for (id1, t1), (id2, t2) in zip(CHANNEL_ID_AGE_POINTS, CHANNEL_ID_AGE_POINTS[1:]):
            if id1 <= cid <= id2:
                ratio = (cid - id1) / max(1, id2 - id1)
                ts = int(t1 + ratio * (t2 - t1))
                break
    return ts, datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%d %b %Y")


def resolve_true_channel_creation(
    peer_id: int,
    raw_ch_date: int | None,
    first_msg_id: int | None = None,
    first_msg_ts: int | None = None,
    is_create_service: bool = False,
) -> tuple[int | None, str | None, bool]:
    """
    Resolve actual channel/supergroup creation date instead of Telegram's join-date `Channel.date`.
    Prefers msg #1 / ChannelCreate service message, or calibrated peer_id estimate when `ch.date` is much newer.
    """
    est_ts, est_str = estimate_channel_creation(peer_id)
    fmt = lambda ts: datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%d %b %Y, %I:%M %p UTC")

    if first_msg_ts and (is_create_service or (first_msg_id is not None and first_msg_id <= 3)):
        true_ts = first_msg_ts
        if raw_ch_date and raw_ch_date < first_msg_ts and abs(raw_ch_date - est_ts) <= 120 * 86400:
            true_ts = raw_ch_date
        return true_ts, fmt(true_ts), True

    if first_msg_ts:
        cand = min(first_msg_ts, raw_ch_date) if raw_ch_date else first_msg_ts
        if (cand - est_ts) > 90 * 86400:
            return est_ts, f"{est_str} (Est.)", False
        exact_flag = bool(raw_ch_date and cand == raw_ch_date)
        label = fmt(cand) if exact_flag else f"{datetime.fromtimestamp(cand, tz=timezone.utc).strftime('%d %b %Y')} (1st Visible Post)"
        return cand, label, exact_flag

    if raw_ch_date:
        if (raw_ch_date - est_ts) > 90 * 86400:
            return est_ts, f"{est_str} (Est.)", False
        return raw_ch_date, fmt(raw_ch_date), True

    return est_ts, f"{est_str} (Est.)", False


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


def _extract_peer_color(color_obj: Any) -> str | None:
    if not color_obj:
        return None
    cid = getattr(color_obj, "color", None)
    name = ACCENT_COLORS.get(cid) if cid is not None else None
    has_bg = bool(getattr(color_obj, "background_emoji_id", None))
    if name and has_bg:
        return f"{name} (+Pattern)"
    if name:
        return name
    if cid is not None:
        return f"Color #{cid}" + (" (+Pattern)" if has_bg else "")
    return "Custom Pattern" if has_bg else None


def _extract_emoji_status(status_obj: Any) -> tuple[str | None, str | None]:
    if not status_obj:
        return None, None
    sname = type(status_obj).__name__
    if "Empty" in sname:
        return None, None
    title = getattr(status_obj, "title", None)
    slug = getattr(status_obj, "slug", None)
    if title and slug:
        return f"NFT: {title}", f"https://t.me/nft/{slug}"
    if title:
        return str(title), None
    doc_id = getattr(status_obj, "document_id", None)
    if doc_id:
        return f"Custom Emoji (#{str(doc_id)[-6:]})", None
    return None, None


def _extract_saved_music(doc: Any) -> str | None:
    if not doc:
        return None
    for attr in getattr(doc, "attributes", None) or []:
        if "Audio" in type(attr).__name__:
            title = (getattr(attr, "title", None) or "").strip()
            perf = (getattr(attr, "performer", None) or "").strip()
            dur = int(getattr(attr, "duration", 0) or 0)
            dur_str = f" ({dur // 60}:{dur % 60:02d})" if dur > 0 else ""
            if perf and title:
                return f"{perf} — {title}{dur_str}"
            if title or perf:
                return f"{title or perf}{dur_str}"
            return f"Saved Audio{dur_str}"
    return "Saved Audio Track"


def _extract_gifts_policy(dg: Any) -> str:
    if not dg:
        return "All Accepted"
    checks = [
        ("disallow_unlimited_stargifts", "Standard"),
        ("disallow_limited_stargifts", "Limited"),
        ("disallow_unique_stargifts", "Unique NFTs"),
        ("disallow_premium_gifts", "Premium"),
        ("disallow_stargifts_from_channels", "Channel Gifts"),
    ]
    allowed = [label for attr, label in checks if not getattr(dg, attr, False)]
    if not allowed:
        return "Disabled"
    if len(allowed) == len(checks):
        return "All Accepted"
    return ", ".join(allowed) + " Only"


def _format_ttl(seconds: int | None) -> str | None:
    if not seconds or int(seconds) <= 0:
        return None
    s = int(seconds)
    if s % 86400 == 0:
        return f"{s // 86400}d"
    if s % 3600 == 0:
        return f"{s // 3600}h"
    if s % 60 == 0:
        return f"{s // 60}m"
    return f"{s}s"


def _extract_profile_tab(tab_obj: Any) -> str | None:
    if not tab_obj:
        return None
    name = type(tab_obj).__name__.replace("ProfileTab", "")
    return name or None


def _extract_stars_rating(sr: Any) -> dict[str, Any]:
    if not sr:
        return {}
    return {
        "level": int(getattr(sr, "level", 0) or 0),
        "stars": int(getattr(sr, "stars", 0) or 0),
        "current_level_stars": int(getattr(sr, "current_level_stars", 0) or 0),
        "next_level_stars": getattr(sr, "next_level_stars", None),
    }


class MtprotoBridge:
    """Lazy, thread-safe, in-memory Pyrogram MTProto client with TTL cache."""

    def __init__(self, api_id: int, api_hash: str, session_string: str, cache_ttl: int = 20):
        self.api_id = api_id
        self.api_hash = api_hash
        self.session_string = session_string
        self.cache_ttl = cache_ttl
        self.media_cache_ttl = 300
        self.enabled = bool(api_id and api_hash and session_string)
        self._client: Client | None = None
        self._lock = asyncio.Lock()
        self._warm_lock = asyncio.Lock()
        self._last_warm_ts: float = 0.0
        self._cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._pfp_meta_cache: dict[str, tuple[float, list[tuple[str, str, bool, int | None]]]] = {}
        self._pfp_blob_cache: dict[tuple[str, int], tuple[float, tuple[bytes, str]]] = {}
        self._archive_cache: dict[int, tuple[float, list[dict[str, Any]]]] = {}
        self._common_cache: dict[int, tuple[float, list[dict[str, Any]]]] = {}
        self._own_cache: tuple[float, dict[str, Any]] | None = None
        self._channel_hashes: dict[int, int] = {}
        self._takeout_left_raw: list[Any] = []
        self._dead_chat_ids: set[int] = set()
        self._verified_chats_cache: dict[int, tuple[float, Any]] = {}
        self._verified_full_cache: dict[int, tuple[float, int, int]] = {}
        self._prefetch_inflight: set[tuple[str, int]] = set()
        self._live_seen: dict[int, tuple[str, str]] = {}
        self._on_peer_obs: Any = None
        self._on_batch_obs: Any = None
        self._on_save_left_cache: Any = None
        self._on_load_left_cache: Any = None
        self._left_cache_loaded: bool = False
        self._raw_handler_attached: bool = False
        self._obs_sem = asyncio.Semaphore(2)
        self.owner_disabled: bool = False
        self._pending_auth: dict[int, dict[str, Any]] = {}
        self._user_vaults: dict[int, dict[str, Any]] = {}

    def set_observation_callbacks(self, on_peer_obs: Any = None, on_batch_obs: Any = None) -> None:
        self._on_peer_obs = on_peer_obs
        self._on_batch_obs = on_batch_obs

    def set_left_cache_callbacks(self, on_save: Any = None, on_load: Any = None) -> None:
        self._on_save_left_cache = on_save
        self._on_load_left_cache = on_load

    def invalidate_peer(self, target: str | int) -> None:
        norm = str(target).strip().lstrip("@").lower()
        if norm:
            self._cache.pop(norm, None)
        if isinstance(target, int) or str(target).strip().lstrip("-").isdigit():
            sid = str(target).strip()
            for k, (_, data) in list(self._cache.items()):
                if str(data.get("entity_id")) == sid:
                    self._cache.pop(k, None)

    async def _dispatch_raw_update(self, client: Client, update: Any, users: dict[int, Any], chats: dict[int, Any]) -> None:
        """Real-time zero-quota SangMata listener: catches UpdateUserName & live peer updates in <1s."""
        try:
            obs: list[tuple[int, str, str, str]] = []
            # 1. Explicit instant Name / Username update event
            if isinstance(update, raw.types.UpdateUserName):
                uid = int(getattr(update, "user_id", 0) or 0)
                if uid:
                    fn = " ".join(p for p in [getattr(update, "first_name", "") or "", getattr(update, "last_name", "") or ""] if p).strip()
                    uns = _extract_usernames(update)
                    un = uns[0] if uns else ""
                    prev = self._live_seen.get(uid)
                    if not prev or prev[0] != (fn or prev[0]) or prev[1] != un:
                        self._live_seen[uid] = (fn or f"User {uid}", un)
                        self.invalidate_peer(uid)
                        if un:
                            self.invalidate_peer(un)
                        obs.append((uid, "user", fn, un))

            # 2. Fresh users & chats bundled with ANY incoming Telegram update
            for uid, u in (users or {}).items():
                if not u or getattr(u, "min", False):
                    continue
                fn = " ".join(p for p in [getattr(u, "first_name", "") or "", getattr(u, "last_name", "") or ""] if p).strip()
                uns = _extract_usernames(u)
                un = uns[0] if uns else ""
                if not fn and not un:
                    continue
                prev = self._live_seen.get(int(uid))
                if not prev:
                    if len(self._live_seen) > 4000:
                        self._live_seen.clear()
                    self._live_seen[int(uid)] = (fn, un)
                    obs.append((int(uid), "bot" if getattr(u, "bot", False) else "user", fn, un))
                elif prev != (fn, un):
                    self._live_seen[int(uid)] = (fn, un)
                    self.invalidate_peer(int(uid))
                    obs.append((int(uid), "bot" if getattr(u, "bot", False) else "user", fn, un))

            for cid, ch in (chats or {}).items():
                if not ch or getattr(ch, "min", False) or self._is_dead_raw_chat(ch):
                    continue
                title = (getattr(ch, "title", "") or "").strip()
                uns = _extract_usernames(ch)
                un = uns[0] if uns else ""
                if not title:
                    continue
                is_ch_obj = bool(getattr(ch, "broadcast", False) or getattr(ch, "megagroup", False) or getattr(ch, "access_hash", None))
                full_cid = int(f"-100{cid}") if is_ch_obj else -abs(int(cid))
                ctype = "channel" if getattr(ch, "broadcast", False) else ("forum" if getattr(ch, "forum", False) else ("supergroup" if getattr(ch, "megagroup", False) else "group"))
                prev = self._live_seen.get(full_cid)
                if not prev:
                    self._live_seen[full_cid] = (title, un)
                    obs.append((full_cid, ctype, title, un))
                elif prev != (title, un):
                    self._live_seen[full_cid] = (title, un)
                    self.invalidate_peer(full_cid)
                    obs.append((full_cid, ctype, title, un))

            if obs and self._on_peer_obs:
                async def _flush():
                    async with self._obs_sem:
                        for row in obs[:15]:
                            try:
                                await self._on_peer_obs(*row)
                            except Exception:
                                pass
                asyncio.create_task(_flush())
        except Exception:
            pass

    async def _ensure_client(self) -> Client | None:
        if not self.enabled or self.owner_disabled:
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
                    no_updates=False,
                )
                client.add_handler(handlers.RawUpdateHandler(self._dispatch_raw_update))
                await client.start()
                self._client = client
                return self._client
            except Exception as e:
                print(f"[MTProto] Connection failed: {e}")
                self._client = None
                return None

    async def warmup(self, force: bool = False, limit: int = 200) -> int:
        """Populate Pyrogram's in-memory peer cache & sync baseline snapshots to catch offline edits."""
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
            observed_peers: list[tuple[int, str, str, str, bool]] = []
            try:
                async def _load_dlgs():
                    n = 0
                    peers_d: list[tuple[int, str, str, str, bool]] = []
                    async for d in client.get_dialogs(limit=limit):
                        n += 1
                        c = getattr(d, "chat", None)
                        if c and getattr(c, "id", None):
                            ctype = str(getattr(c, "type", "")).split(".")[-1].lower()
                            if ctype == "private":
                                name = " ".join(p for p in [getattr(c, "first_name", "") or "", getattr(c, "last_name", "") or ""] if p).strip() or getattr(c, "title", "") or ""
                                etype = "user"
                            else:
                                name = (getattr(c, "title", "") or "").strip()
                                etype = ctype if ctype in ("channel", "supergroup", "forum", "group", "bot") else "group"
                            uns = [x.username for x in (getattr(c, "usernames", None) or []) if getattr(x, "username", None) and getattr(x, "active", True)]
                            un = (getattr(c, "username", None) or (uns[0] if uns else "") or "").lstrip("@")
                            if name or un:
                                peers_d.append((int(c.id), etype, name, un, False))
                    return n, peers_d

                async def _load_contacts():
                    cs = await client.get_contacts()
                    peers_c: list[tuple[int, str, str, str, bool]] = []
                    for u in cs or []:
                        if getattr(u, "id", None):
                            name = " ".join(p for p in [getattr(u, "first_name", "") or "", getattr(u, "last_name", "") or ""] if p).strip()
                            uns = [x.username for x in (getattr(u, "usernames", None) or []) if getattr(x, "username", None) and getattr(x, "active", True)]
                            un = (getattr(u, "username", None) or (uns[0] if uns else "") or "").lstrip("@")
                            etype = "bot" if getattr(u, "is_bot", False) else "user"
                            if name or un:
                                self._live_seen[int(u.id)] = (name, un)
                                peers_c.append((int(u.id), etype, name, un, True))
                    return len(cs or []), peers_c

                d_res, c_res = await asyncio.gather(_load_dlgs(), _load_contacts(), return_exceptions=True)
                d_cnt = d_res[0] if isinstance(d_res, tuple) else 0
                c_cnt = c_res[0] if isinstance(c_res, tuple) else 0
                if isinstance(d_res, tuple):
                    observed_peers.extend(d_res[1])
                if isinstance(c_res, tuple):
                    observed_peers.extend(c_res[1])
                count += d_cnt + c_cnt
                self._last_warm_ts = time.time()
                print(f"[MTProto] Warmed peer cache ({d_cnt} dialogs, {c_cnt} contacts)")
                if observed_peers and self._on_batch_obs:
                    asyncio.create_task(self._on_batch_obs(observed_peers))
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
        accent = _extract_peer_color(color_obj)
        profile_color = _extract_peer_color(getattr(u, "profile_color", None))
        emoji_status, emoji_status_url = _extract_emoji_status(getattr(u, "emoji_status", None))
        saved_music = _extract_saved_music(getattr(fu, "saved_music", None))
        gifts_policy = _extract_gifts_policy(getattr(fu, "disallowed_gifts", None))
        rating_info = _extract_stars_rating(getattr(fu, "stars_rating", None))
        pending_rating = _extract_stars_rating(getattr(fu, "stars_my_pending_rating", None))
        ttl_period = _format_ttl(getattr(fu, "ttl_period", None))
        main_tab = _extract_profile_tab(getattr(fu, "main_tab", None))
        stories_obj = getattr(fu, "stories", None)
        active_stories = len(getattr(stories_obj, "stories", None) or [])
        has_stories = bool(getattr(u, "stories_max_id", None) or active_stories)

        bday_obj = getattr(fu, "birthday", None)
        birthday_str = ""
        if bday_obj and getattr(bday_obj, "day", None) and getattr(bday_obj, "month", None):
            yr = getattr(bday_obj, "year", None)
            birthday_str = f"{bday_obj.day:02d}/{bday_obj.month:02d}" + (f"/{yr}" if yr else "")

        biz_parts = []
        if getattr(fu, "business_location", None) and getattr(fu.business_location, "address", None):
            biz_parts.append(fu.business_location.address)
        if getattr(fu, "business_work_hours", None) and getattr(fu.business_work_hours, "timezone_id", None):
            biz_parts.append(fu.business_work_hours.timezone_id)
        if getattr(fu, "business_intro", None) and getattr(fu.business_intro, "title", None):
            biz_parts.append(fu.business_intro.title)
        business_summary = " · ".join(biz_parts)

        privacy_flags = []
        if getattr(fu, "private_forward_name", None):
            privacy_flags.append("Private Forwards")
        if getattr(fu, "voice_messages_forbidden", False):
            privacy_flags.append("No Voice Msgs")
        if getattr(fu, "read_dates_private", False):
            privacy_flags.append("Hidden Read Dates")
        if getattr(fu, "contact_require_premium", False) or getattr(u, "contact_require_premium", False):
            privacy_flags.append("Premium DM Only")
        if getattr(u, "stories_hidden", False) or getattr(u, "stories_unavailable", False):
            privacy_flags.append("Hidden Stories")
        if getattr(fu, "blocked_my_stories_from", False):
            privacy_flags.append("Blocked Our Stories")
        if getattr(fu, "translations_disabled", False):
            privacy_flags.append("No Auto-Translate")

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
            "top_pfp_id": str(getattr(photo, "photo_id", "") or getattr(getattr(fu, "profile_photo", None), "id", "") or ""),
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
            "profile_color": profile_color,
            "emoji_status": emoji_status,
            "emoji_status_url": emoji_status_url,
            "birthday": birthday_str,
            "common_chats_count": int(getattr(fu, "common_chats_count", 0) or 0),
            "stargifts_count": int(getattr(fu, "stargifts_count", 0) or 0),
            "gifts_policy": gifts_policy,
            "display_gifts_button": bool(getattr(fu, "display_gifts_button", False)),
            "rating_level": rating_info.get("level"),
            "rating_stars": rating_info.get("stars"),
            "rating_cur_stars": rating_info.get("current_level_stars"),
            "rating_next_stars": rating_info.get("next_level_stars"),
            "rating_pending_level": pending_rating.get("level"),
            "saved_music": saved_music,
            "ttl_period": ttl_period,
            "main_tab": main_tab,
            "active_stories": active_stories,
            "has_stories": has_stories,
            "business_summary": business_summary,
            "can_pin_message": bool(getattr(fu, "can_pin_message", False)),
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
        full, hist_res = await asyncio.gather(
            client.invoke(raw.functions.channels.GetFullChannel(channel=peer)),
            client.invoke(
                raw.functions.messages.GetHistory(
                    peer=peer, offset_id=1, offset_date=0, add_offset=-5, limit=5, max_id=0, min_id=0, hash=0
                )
            ),
            return_exceptions=True,
        )
        if isinstance(full, Exception):
            raise full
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
                cnt = await client.get_chat_photos_count(chat_id)
                pfp_count = max(1, int(cnt or 0))
            except Exception:
                pfp_count = 1
        else:
            pfp_count = 0

        first_msg_id: int | None = None
        first_msg_ts: int | None = None
        is_create_srv = False
        if not isinstance(hist_res, Exception):
            msgs = [m for m in (getattr(hist_res, "messages", None) or []) if getattr(m, "id", None)]
            if msgs:
                earliest = min(msgs, key=lambda m: int(m.id))
                first_msg_id = int(earliest.id)
                first_msg_ts = int(getattr(earliest, "date", 0) or 0) or None
                act_name = type(getattr(earliest, "action", None)).__name__
                is_create_srv = act_name in ("MessageActionChannelCreate", "MessageActionChatMigrateTo")

        cdate, created_iso, created_exact = resolve_true_channel_creation(
            ch.id,
            getattr(ch, "date", None),
            first_msg_id=first_msg_id,
            first_msg_ts=first_msg_ts,
            is_create_service=is_create_srv,
        )

        color_obj = getattr(ch, "color", None)
        accent = _extract_peer_color(color_obj)
        profile_color = _extract_peer_color(getattr(ch, "profile_color", None))
        emoji_status, emoji_status_url = _extract_emoji_status(getattr(ch, "emoji_status", None))
        sset = getattr(fc, "stickerset", None)
        eset = getattr(fc, "emojiset", None)
        linked_id = getattr(fc, "linked_chat_id", None)
        loc_obj = getattr(fc, "location", None)
        ttl_period = _format_ttl(getattr(fc, "ttl_period", None))
        main_tab = _extract_profile_tab(getattr(fc, "main_tab", None))
        stories_obj = getattr(fc, "stories", None)
        active_stories = len(getattr(stories_obj, "stories", None) or [])
        has_stories = bool(getattr(ch, "stories_max_id", None) or active_stories)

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
        if getattr(fc, "paid_reactions_available", False):
            flags.append("Star Reactions")
        if getattr(fc, "stargifts_available", False):
            flags.append("Channel Gifts")
        if getattr(fc, "hidden_prehistory", False):
            flags.append("Hidden History")
        if getattr(fc, "participants_hidden", False):
            flags.append("Members Hidden")
        if getattr(ch, "autotranslation", False):
            flags.append("Auto-Translate")
        if getattr(ch, "call_active", False):
            flags.append("Live Voice Chat")
        if getattr(ch, "slowmode_enabled", False):
            flags.append(f"Slowmode {getattr(fc, 'slowmode_seconds', 0)}s")

        boost_level = int(getattr(ch, "level", 0) or 0)
        badges = []
        if getattr(ch, "verified", False):
            badges.append("Verified")
        if boost_level:
            badges.append(f"Boost Lvl {boost_level}")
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
            "created_exact": created_exact,
            "members_count": int(getattr(fc, "participants_count", 0) or getattr(ch, "participants_count", 0) or 0),
            "online_count": int(getattr(fc, "online_count", 0) or 0),
            "admins_count": int(getattr(fc, "admins_count", 0) or 0),
            "banned_count": int(getattr(fc, "banned_count", 0) or 0),
            "kicked_count": int(getattr(fc, "kicked_count", 0) or 0),
            "pfp_count": pfp_count,
            "top_pfp_id": str(getattr(photo, "photo_id", "") or getattr(chat_photo, "id", "") or ""),
            "linked_chat_id": int(f"-100{linked_id}") if linked_id else None,
            "stickerset": getattr(sset, "short_name", None) if sset else None,
            "emojiset": getattr(eset, "short_name", None) if eset else None,
            "chat_location": getattr(loc_obj, "address", None) if loc_obj else None,
            "stargifts_count": int(getattr(fc, "stargifts_count", 0) or 0),
            "requests_pending": int(getattr(fc, "requests_pending", 0) or 0),
            "send_paid_stars": getattr(ch, "send_paid_messages_stars", None),
            "accent_color": accent,
            "profile_color": profile_color,
            "emoji_status": emoji_status,
            "emoji_status_url": emoji_status_url,
            "boost_level": boost_level,
            "boosts_applied": int(getattr(fc, "boosts_applied", 0) or 0),
            "boosts_unrestrict": int(getattr(fc, "boosts_unrestrict", 0) or 0),
            "ttl_period": ttl_period,
            "main_tab": main_tab,
            "active_stories": active_stories,
            "has_stories": has_stories,
            "reactions_limit": getattr(fc, "reactions_limit", None),
            "can_view_participants": bool(getattr(fc, "can_view_participants", False)),
            "hidden_prehistory": bool(getattr(fc, "hidden_prehistory", False)),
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

    async def _get_pfp_meta_list(self, target: int | str, min_count: int = 25) -> list[tuple[str, str, bool, int | None]]:
        norm_key = str(target).strip().lstrip("@").lower()
        now = time.time()
        hit = self._pfp_meta_cache.get(norm_key)
        if hit and (now - hit[0]) < self.media_cache_ttl:
            if min_count <= len(hit[1]) or len(hit[1]) < 25:
                return hit[1]

        client = await self._ensure_client()
        if not client:
            return []

        items: list[tuple[str, str, bool, int | None]] = []
        target_arg: int | str = int(target) if isinstance(target, str) and target.strip().lstrip("-").isdigit() else target
        lim = max(25, min(200, min_count + 15))
        try:
            async for photo in client.get_chat_photos(target_arg, limit=lim):
                fid = getattr(photo, "file_id", None)
                if not fid:
                    continue
                is_vid = bool(getattr(photo, "video_sizes", None))
                pdate = getattr(photo, "date", None)
                dts = int(pdate.timestamp()) if hasattr(pdate, "timestamp") else (int(pdate) if isinstance(pdate, (int, float)) else None)
                prev_fid = fid
                thumbs = getattr(photo, "thumbs", None) or []
                good = [th for th in thumbs if (getattr(th, "width", 0) or 0) >= 320 and getattr(th, "file_id", None)]
                if is_vid:
                    if good:
                        prev_fid = min(good, key=lambda th: getattr(th, "file_size", 999999) or 999999).file_id
                    elif thumbs and getattr(thumbs[-1], "file_id", None):
                        prev_fid = thumbs[-1].file_id
                elif (getattr(photo, "file_size", 0) or 0) > 45000 and good:
                    prev_fid = min(good, key=lambda th: getattr(th, "file_size", 999999) or 999999).file_id
                items.append((fid, prev_fid, is_vid, dts))
        except Exception as e:
            print(f"[MTProto] _get_pfp_meta_list({target}) err: {e}")
        if items:
            if len(self._pfp_meta_cache) > 250:
                self._pfp_meta_cache.clear()
            self._pfp_meta_cache[norm_key] = (now, items)
        return items

    async def get_pfp_timeline(self, target: int | str, limit: int = 20) -> list[dict[str, Any]]:
        """Return historical profile photo upload timestamps from Telegram without external quota."""
        meta = await self._get_pfp_meta_list(target, min_count=min(limit, 25))
        return [
            {"index": i + 1, "date": row[3], "is_video": row[2]}
            for i, row in enumerate(meta[:limit])
            if len(row) >= 4 and row[3]
        ]

    async def search_archive_mentions(self, entity_id: int | str, known_usernames: list[str] | None = None, deep: bool = False, force_refresh: bool = False) -> list[dict[str, Any]]:
        """Zero-quota paginated scan of Userbot's own Telegram dialogs & bot archives for frozen past records."""
        import re
        try:
            eid_int = int(str(entity_id).replace("-100", ""))
        except Exception:
            return []
        hit = self._archive_cache.get(eid_int)
        if not deep and not force_refresh and hit and (time.time() - hit[0]) < 180.0:
            return hit[1]
        client = await self._ensure_client()
        if not client:
            return []

        results: list[dict[str, Any]] = []
        seen_sigs: set[tuple[str, str]] = set()
        bot_handles = {
            "galacticintel_bot", "teleinfoappbot", "sangmata_beta_bot", "sangmata_bot",
            "missrose_bot", "creationdatebot", "username_to_id_bot", "coco_management_bot", "grouphelpbot",
        }
        self_chat_names = {"@galacticintel_bot", "galactic intel bot"}
        cur_uns = {u.lstrip("@").lower() for u in (known_usernames or []) if u}

        def _parse_bracket_ts(raw_dt: str, fallback: int) -> int:
            for fmt in ("%d/%m/%y %H:%M:%S", "%d/%m/%Y %H:%M:%S", "%d/%m/%y %H:%M", "%d/%m/%Y %H:%M", "%Y-%m-%d %H:%M:%S", "%d/%m/%y", "%d/%m/%Y", "%Y-%m-%d"):
                try:
                    return int(datetime.strptime(raw_dt.strip(), fmt).replace(tzinfo=timezone.utc).timestamp())
                except Exception:
                    continue
            return fallback

        def _parse_msg_text(txt: str, mdate: int, src_name: str) -> None:
            if not txt:
                return
            src_handle = src_name.lstrip("@").lower()
            is_known_bot = src_handle in bot_handles
            # Reject multi-user admin rosters / bulk member lists to avoid attributing other users' names/handles!
            id_nums = set(re.findall(r"(?<!\d)\d{7,15}(?!\d)", txt))
            if len(id_nums) > 1 and not is_known_bot:
                return
            # Strip Bio / Description section so linked channels in Bio aren't treated as user's own @username
            head_txt = re.split(r"\n\s*(?:Bio|Description|About)\s*[:\-]", txt, maxsplit=1, flags=re.IGNORECASE)[0]

            # Section-aware SangMata parser: separates Names vs Usernames & extracts real dates inside [...]
            sec = ""
            found_structured = False
            for raw_ln in head_txt.splitlines():
                ln = raw_ln.strip()
                if not ln:
                    continue
                low_ln = ln.lower().rstrip(":-")
                if low_ln in ("names", "name history", "previous names", "past names") or low_ln.startswith("names history"):
                    sec = "Past Name"
                    continue
                if low_ln in ("usernames", "username history", "previous usernames", "past usernames", "handles") or low_ln.startswith("usernames history"):
                    sec = "Past @Handle"
                    continue
                bm = re.match(r"^(?:\d{1,3}\.\s*|•\s*)?\[([^\]]{4,25})\]\s*(.+)$", ln)
                if bm:
                    dt_str, val_raw = bm.group(1), bm.group(2).strip(" •|:")
                    vl = val_raw.lstrip("@").lower()
                    if vl and vl not in bot_handles and vl != src_handle and vl not in ("(empty)", "empty", "none", "(none)", "unknown", "(no username)", "-"):
                        ftype = sec or ("Past @Handle" if val_raw.startswith("@") else "Past Name")
                        if ftype == "Past Name" and val_raw.startswith("@"):
                            ftype = "Past @Handle"
                        found_structured = True
                        sig = (ftype, vl)
                        if sig not in seen_sigs:
                            seen_sigs.add(sig)
                            out_v = f"@{val_raw.lstrip('@')}" if ftype == "Past @Handle" else val_raw
                            results.append({"field": ftype, "value": out_v, "date": _parse_bracket_ts(dt_str, mdate), "chat": src_name})

            if not found_structured:
                for pat, ftype in [
                    (r"(?:Name|Title|First Name|Full Name)\s*[:\-]\s*([^\n|]{2,64})", "Archive Name"),
                    (r"(?:Username|Handle|User)\s*[:\-]\s*@([A-Za-z0-9_]{3,32})", "Archive @Handle"),
                ]:
                    for match in re.findall(pat, head_txt, flags=re.IGNORECASE):
                        val = match.strip(" •|:-")
                        vl = val.lstrip("@").lower()
                        if not val or vl in bot_handles or vl == src_handle or vl in ("none", "empty", "unknown", "(no username)"):
                            continue
                        if ftype == "Archive Name" and (val.startswith("@") or "@" in val):
                            continue
                        if val.lstrip("@").isdigit() or (ftype == "Archive @Handle" and vl in cur_uns):
                            continue
                        if val.startswith("@") and vl in cur_uns:
                            continue
                        sig = (ftype, vl)
                        if sig not in seen_sigs:
                            seen_sigs.add(sig)
                            out_val = f"@{val.lstrip('@')}" if ftype == "Archive @Handle" else val
                            results.append({"field": ftype, "value": out_val, "date": mdate, "chat": src_name})

                if any(k in head_txt.lower() for k in ("username", "history", "names", "id:", "first name", "sangmata", "teleinfo", "creation")):
                    for uh in re.findall(r"@([A-Za-z0-9_]{4,32})", head_txt):
                        ul = uh.lower()
                        if ul in bot_handles or ul == src_handle or ul in cur_uns:
                            continue
                        sig = ("Archive @Handle", ul)
                        if sig not in seen_sigs:
                            seen_sigs.add(sig)
                            results.append({"field": "Archive @Handle", "value": f"@{uh}", "date": mdate, "chat": src_name})

        # 1. Paginated global search for numeric entity ID (skips @GalacticIntel_bot self-messages!)
        off_rate = 0
        off_id = 0
        off_peer: Any = raw.types.InputPeerEmpty()
        pages = 3 if deep else 2
        for _ in range(pages):
            try:
                res = await client.invoke(
                    raw.functions.messages.SearchGlobal(
                        q=str(eid_int),
                        filter=raw.types.InputMessagesFilterEmpty(),
                        min_date=0,
                        max_date=0,
                        offset_rate=off_rate,
                        offset_peer=off_peer,
                        offset_id=off_id,
                        limit=30,
                    )
                )
            except Exception:
                break
            msgs = getattr(res, "messages", []) or []
            if not msgs:
                break

            chat_titles: dict[int, str] = {}
            peers_by_id: dict[int, Any] = {}
            for ch in getattr(res, "chats", []) or []:
                chat_titles[int(ch.id)] = getattr(ch, "title", "") or f"Chat {ch.id}"
                if getattr(ch, "access_hash", None):
                    peers_by_id[int(ch.id)] = raw.types.InputPeerChannel(channel_id=ch.id, access_hash=ch.access_hash)
            for u in getattr(res, "users", []) or []:
                un_u = getattr(u, "username", None)
                chat_titles[int(u.id)] = f"@{un_u}" if un_u else (getattr(u, "first_name", "") or f"User {u.id}")
                if getattr(u, "access_hash", None):
                    peers_by_id[int(u.id)] = raw.types.InputPeerUser(user_id=u.id, access_hash=u.access_hash)

            for m in msgs:
                txt = getattr(m, "message", "") or ""
                peer = getattr(m, "peer_id", None)
                pid = getattr(peer, "channel_id", None) or getattr(peer, "chat_id", None) or getattr(peer, "user_id", None) or 0
                src_name = chat_titles.get(int(pid), "Archive Chat")
                if src_name.lower() in self_chat_names:
                    continue
                if str(eid_int) not in txt:
                    continue
                _parse_msg_text(txt, int(getattr(m, "date", 0) or 0), src_name)

            last_m = msgs[-1]
            off_id = int(getattr(last_m, "id", 0) or 0)
            off_rate = int(getattr(last_m, "date", 0) or 0)
            lpeer = getattr(last_m, "peer_id", None)
            lpid = getattr(lpeer, "channel_id", None) or getattr(lpeer, "chat_id", None) or getattr(lpeer, "user_id", None) or 0
            off_peer = peers_by_id.get(int(lpid), raw.types.InputPeerEmpty())
            if len(results) >= 12 or len(msgs) < 30:
                break

        # 2. Check existing Info/SangMata bot DMs for inline tg://user?id= links & full SangMata blocks (zero quota!)
        if deep or len(results) < 5:
            try:
                bot_chats = []
                async for d in client.get_dialogs(limit=80):
                    c = getattr(d, "chat", None)
                    un_d = (getattr(c, "username", "") or "").lower()
                    if not un_d or un_d == "galacticintel_bot":
                        continue
                    if any(k in un_d for k in ("sangmata", "teleinfo", "usinfo", "creation", "funstat", "username_to_id")):
                        bot_chats.append((c.id, un_d))

                async def _scan_bot_dm(cid_b: int, un_b: str) -> None:
                    lim_b = 50 if deep else 25
                    async for msg_h in client.get_chat_history(cid_b, limit=lim_b):
                        mtxt = getattr(msg_h, "text", None) or getattr(msg_h, "caption", None) or ""
                        ents = getattr(msg_h, "entities", None) or getattr(msg_h, "caption_entities", None) or []
                        has_mention_id = any(getattr(getattr(e, "user", None), "id", None) == eid_int for e in ents)
                        if str(eid_int) in mtxt or has_mention_id:
                            dts = int(msg_h.date.timestamp()) if getattr(msg_h, "date", None) else 0
                            _parse_msg_text(mtxt, dts, f"@{un_b}")

                if bot_chats:
                    await asyncio.gather(*(_scan_bot_dm(cid_b, un_b) for cid_b, un_b in bot_chats[:6]), return_exceptions=True)
            except Exception:
                pass

        self._archive_cache[eid_int] = (time.time(), results[:15])
        return results[:15]

    async def get_common_chats(self, target: int | str, limit: int = 25) -> list[dict[str, Any]]:
        """Fetch shared groups with a target user (zero quota, like SangMata allhistory context)."""
        client = await self._ensure_client()
        if not client:
            return []
        try:
            arg: int | str = int(target) if isinstance(target, str) and target.strip().lstrip("-").isdigit() else target
            peer = await client.resolve_peer(arg)
            if not isinstance(peer, raw.types.InputPeerUser):
                return []
            uid = int(peer.user_id)
            hit = self._common_cache.get(uid)
            if hit and (time.time() - hit[0]) < 120.0:
                return hit[1]
            res = await client.invoke(raw.functions.messages.GetCommonChats(user_id=peer, max_id=0, limit=limit))
            out: list[dict[str, Any]] = []
            for ch in getattr(res, "chats", []) or []:
                is_ch = bool(getattr(ch, "broadcast", False) or getattr(ch, "megagroup", False) or getattr(ch, "access_hash", None))
                cid = int(f"-100{ch.id}") if is_ch else -abs(int(ch.id))
                uns = _extract_usernames(ch)
                out.append({
                    "chat_id": cid,
                    "title": getattr(ch, "title", "") or f"Chat {cid}",
                    "username": uns[0] if uns else None,
                    "members_count": int(getattr(ch, "participants_count", 0) or 0),
                })
            self._common_cache[uid] = (time.time(), out)
            return out
        except Exception:
            return []

    async def get_pfp_at(self, target: int | str, index: int = 0, fast_preview: bool = True, force_photo: bool = False) -> tuple[bytes, str, int, int] | None:
        """Fetch and cache a single PFP (photo or video) at zero-based index."""
        norm_key = str(target).strip().lstrip("@").lower()
        req_count = max(1, index + 2) if index >= 0 else 1
        meta_list = await self._get_pfp_meta_list(target, min_count=req_count)
        if not meta_list:
            return None

        total = len(meta_list)
        actual_idx = index % total
        full_fid, prev_fid, is_vid = meta_list[actual_idx][:3]
        want_static_thumb = bool(force_photo and is_vid and prev_fid and prev_fid != full_fid)
        effective_vid = bool(is_vid and not want_static_thumb)
        cache_scope = f"{norm_key}#p" if want_static_thumb else norm_key
        now = time.time()
        blob_key = (cache_scope, actual_idx)
        cached = self._pfp_blob_cache.get(blob_key)
        if cached and (now - cached[0]) < self.media_cache_ttl:
            blob, fname = cached[1]
            return blob, fname, actual_idx, total

        client = await self._ensure_client()
        if not client:
            return None

        dl_fid = prev_fid if (want_static_thumb or (fast_preview and not is_vid)) else full_fid
        try:
            res = await client.download_media(dl_fid, in_memory=True)
            parsed = self._read_downloaded_bytes(res, default_is_vid=effective_vid)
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
            if cached and (time.time() - cached[0]) < self.media_cache_ttl:
                continue
            self._prefetch_inflight.add(key)
            try:
                await self.get_pfp_at(target, ni, fast_preview=True)
            finally:
                self._prefetch_inflight.discard(key)

    async def get_pfp_batch(self, target: int | str, start: int = 0, count: int = 8, fast_preview: bool = False, force_photo: bool = False) -> list[tuple[bytes, str, int]]:
        """Download up to `count` PFPs in parallel for native slideshow / album view."""
        meta_list = await self._get_pfp_meta_list(target, min_count=start + count)
        if not meta_list:
            return []
        total = len(meta_list)
        take = min(count, total)
        indices = [(start + i) % total for i in range(take)]
        fetched = await asyncio.gather(*(self.get_pfp_at(target, idx, fast_preview=fast_preview, force_photo=force_photo) for idx in indices), return_exceptions=True)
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

    def _serialize_owned_chat(
        self,
        c: Any,
        status: str,
        is_creator: bool,
        rights_obj: Any = None,
        source_tag: str = "Dialogs",
        hashes_map: dict[int, int] | None = None,
    ) -> dict[str, Any]:
        hmap = self._channel_hashes if hashes_map is None else hashes_map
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
                hmap[raw_id] = int(c.access_hash)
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
            "is_left": status == "left",
            "is_inactive": status == "inactive",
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

    @staticmethod
    def _is_dead_raw_chat(c: Any) -> bool:
        if not c:
            return True
        cname = type(c).__name__
        if cname in ("ChatEmpty", "ChatForbidden", "ChannelForbidden"):
            return True
        if getattr(c, "deactivated", False) or getattr(c, "migrated_to", None) is not None:
            return True
        return False

    async def _probe_channels_chunk(
        self,
        client: Client,
        chunk: list[tuple[int, int]],
        dead_ids: set[int] | None = None,
        verified_chats: dict[int, tuple[float, Any]] | None = None,
    ) -> None:
        if not chunk:
            return
        d_ids = self._dead_chat_ids if dead_ids is None else dead_ids
        v_chats = self._verified_chats_cache if verified_chats is None else verified_chats
        try:
            res = await client.invoke(
                raw.functions.channels.GetChannels(
                    id=[raw.types.InputChannel(channel_id=rid, access_hash=ah) for rid, ah in chunk]
                )
            )
            by_id = {int(c.id): c for c in (getattr(res, "chats", []) or []) if getattr(c, "id", None)}
            now_ts = time.time()
            for rid, _ in chunk:
                ch_obj = by_id.get(rid)
                if self._is_dead_raw_chat(ch_obj):
                    d_ids.add(rid)
                else:
                    v_chats[rid] = (now_ts, ch_obj)
        except Exception as e:
            if len(chunk) > 1:
                mid = len(chunk) // 2
                await self._probe_channels_chunk(client, chunk[:mid], d_ids, v_chats)
                await self._probe_channels_chunk(client, chunk[mid:], d_ids, v_chats)
            else:
                rid = chunk[0][0]
                err = str(e).upper()
                if any(tok in err for tok in ("CHANNEL_INVALID", "CHANNEL_PRIVATE", "CHAT_INVALID", "PEER_ID_INVALID", "CHANNEL_BANNED")):
                    d_ids.add(rid)

    async def _verify_and_hydrate_chats(
        self,
        client: Client,
        merged: dict[int, dict[str, Any]],
        active_chat_ids: set[int],
        hashes_map: dict[int, int] | None = None,
        dead_ids: set[int] | None = None,
        verified_chats: dict[int, tuple[float, Any]] | None = None,
        verified_full: dict[int, tuple[float, int, int]] | None = None,
    ) -> list[dict[str, Any]]:
        now_ts = time.time()
        hmap = self._channel_hashes if hashes_map is None else hashes_map
        d_ids = self._dead_chat_ids if dead_ids is None else dead_ids
        v_chats = self._verified_chats_cache if verified_chats is None else verified_chats
        v_full = self._verified_full_cache if verified_full is None else verified_full
        to_probe_channels: list[tuple[int, int]] = []
        to_probe_groups: list[int] = []

        for cid, entry in list(merged.items()):
            rid = int(entry["raw_id"])
            if rid in d_ids:
                merged.pop(cid, None)
                continue
            if cid in active_chat_ids:
                continue
            hit = v_chats.get(rid)
            if hit and (now_ts - hit[0]) < 300.0:
                continue
            if entry["kind"] == "group":
                to_probe_groups.append(rid)
            else:
                ah = hmap.get(rid)
                if ah is not None:
                    to_probe_channels.append((rid, ah))

        # Batch verify channels/supergroups (40 per batch) & legacy basic groups
        tasks = []
        for i in range(0, len(to_probe_channels), 40):
            tasks.append(self._probe_channels_chunk(client, to_probe_channels[i : i + 40], d_ids, v_chats))
        if to_probe_groups:
            async def _probe_groups(gids: list[int]) -> None:
                try:
                    res = await client.invoke(raw.functions.messages.GetChats(id=gids))
                    by_id = {int(c.id): c for c in (getattr(res, "chats", []) or []) if getattr(c, "id", None)}
                    ts_now = time.time()
                    for gid in gids:
                        cobj = by_id.get(gid)
                        if self._is_dead_raw_chat(cobj):
                            d_ids.add(gid)
                        else:
                            v_chats[gid] = (ts_now, cobj)
                except Exception:
                    pass
            tasks.append(_probe_groups(to_probe_groups[:60]))

        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        # Hydrate live left channels via GetFullChannel to filter non-existent / 0-member empty shells!
        left_probe_targets: list[tuple[int, int]] = []
        for entry in merged.values():
            rid = int(entry["raw_id"])
            if rid in d_ids or entry["chat_id"] in active_chat_ids:
                continue
            cobj = (v_chats.get(rid) or (0, None))[1]
            is_left_live = entry["status"] == "left" or (cobj is not None and bool(getattr(cobj, "left", False)))
            fhit = v_full.get(rid)
            if is_left_live and entry["kind"] != "group" and not (fhit and (now_ts - fhit[0]) < 300.0):
                ah = hmap.get(rid)
                if ah is not None:
                    left_probe_targets.append((rid, ah))

        if left_probe_targets:
            sem = asyncio.Semaphore(6)
            async def _probe_left_full(rid: int, ah: int) -> None:
                async with sem:
                    try:
                        full = await client.invoke(
                            raw.functions.channels.GetFullChannel(
                                channel=raw.types.InputChannel(channel_id=rid, access_hash=ah)
                            )
                        )
                        ch = (getattr(full, "chats", None) or [None])[0]
                        fc = getattr(full, "full_chat", None)
                        if self._is_dead_raw_chat(ch):
                            d_ids.add(rid)
                            return
                        mc = int(getattr(fc, "participants_count", 0) or getattr(ch, "participants_count", 0) or 0)
                        ac = int(getattr(fc, "admins_count", 0) or 0)
                        v_chats[rid] = (time.time(), ch)
                        v_full[rid] = (time.time(), mc, ac)
                    except Exception as e:
                        err = str(e).upper()
                        if any(tok in err for tok in ("CHANNEL_INVALID", "CHANNEL_PRIVATE", "CHAT_INVALID", "PEER_ID_INVALID", "CHANNEL_BANNED")):
                            d_ids.add(rid)
            await asyncio.gather(*(_probe_left_full(rid, ah) for rid, ah in left_probe_targets[:45]), return_exceptions=True)

        # Hydrate live title, username, member counts, and strip non-existent / 0-member empty left shells
        out: list[dict[str, Any]] = []
        for entry in merged.values():
            rid = int(entry["raw_id"])
            if rid in d_ids:
                continue
            hit = v_chats.get(rid)
            if hit:
                c = hit[1]
                if self._is_dead_raw_chat(c):
                    d_ids.add(rid)
                    continue
                if getattr(c, "title", None):
                    entry["title"] = c.title
                uns = _extract_usernames(c)
                if uns:
                    entry["username"] = uns[0]
                    entry["all_usernames"] = uns
                    entry["visibility"] = "public"
                mc = int(getattr(c, "participants_count", 0) or 0)
                if mc > entry.get("members_count", 0):
                    entry["members_count"] = mc
                # Sync live left flag if not already proven active in Dialogs
                if entry["chat_id"] not in active_chat_ids:
                    if getattr(c, "left", False):
                        entry["status"] = "left"
                        entry["is_left"] = True
                        entry["is_inactive"] = False
            fhit = v_full.get(rid)
            if fhit:
                _, fmc, fac = fhit
                if fmc > entry.get("members_count", 0):
                    entry["members_count"] = fmc
                # Drop empty ghost/deleted 0-member left channels that no longer exist for anyone
                if entry["status"] == "left" and fmc == 0 and fac == 0:
                    d_ids.add(rid)
                    continue
            out.append(entry)
        return out

    @staticmethod
    def _serialize_takeout_stub(c: Any) -> dict[str, Any] | None:
        cid = int(getattr(c, "id", 0) or 0)
        if not cid:
            return None
        uns = _extract_usernames(c)
        return {
            "id": cid,
            "access_hash": getattr(c, "access_hash", None),
            "title": getattr(c, "title", "") or "",
            "username": uns[0] if uns else None,
            "date": getattr(c, "date", None),
            "broadcast": bool(getattr(c, "broadcast", False)),
            "megagroup": bool(getattr(c, "megagroup", False)),
            "forum": bool(getattr(c, "forum", False)),
            "creator": bool(getattr(c, "creator", False)),
            "has_admin": bool(getattr(c, "admin_rights", None)),
        }

    @staticmethod
    def _deserialize_takeout_stub(d: dict[str, Any]) -> Any:
        return SimpleNamespace(
            id=int(d["id"]),
            access_hash=d.get("access_hash"),
            title=d.get("title", ""),
            username=d.get("username"),
            date=d.get("date"),
            broadcast=bool(d.get("broadcast", False)),
            megagroup=bool(d.get("megagroup", False)),
            forum=bool(d.get("forum", False)),
            creator=bool(d.get("creator", False)),
            admin_rights=(SimpleNamespace(can_manage_chat=True) if d.get("has_admin") else None),
            left=True,
        )

    async def _persist_takeout_cache(self) -> None:
        if not self._on_save_left_cache:
            return
        rows = []
        for c in self._takeout_left_raw:
            rid = int(getattr(c, "id", 0) or 0)
            if rid in self._dead_chat_ids:
                continue
            stub = self._serialize_takeout_stub(c)
            if stub:
                rows.append(stub)
        try:
            await self._on_save_left_cache(rows)
        except Exception:
            pass

    def _get_user_vault_state(self, user_id: int) -> dict[str, Any]:
        st = self._user_vaults.get(user_id)
        if not st:
            st = {
                "own_cache": None,
                "channel_hashes": {},
                "takeout_left_raw": [],
                "dead_chat_ids": set(),
                "verified_chats": {},
                "verified_full": {},
            }
            self._user_vaults[user_id] = st
        return st

    async def _scan_ownership_core(
        self,
        client: Client,
        hashes_map: dict[int, int],
        dead_ids: set[int],
        verified_chats: dict[int, tuple[float, Any]],
        verified_full: dict[int, tuple[float, int, int]],
        takeout_raw: list[Any],
    ) -> dict[str, Any]:
        t0 = time.perf_counter()

        async def _load_dialogs():
            items = []
            async for d in client.get_dialogs(limit=600):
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
            for s in entry["sources"]:
                if s not in existing["sources"]:
                    existing["sources"].append(s)
            if entry["role"] == "creator":
                existing["role"] = "creator"
                existing["rights"] = ["👑 Full Creator"]
            elif not existing["rights"] and entry["rights"]:
                existing["rights"] = entry["rights"]
            if cid in active_chat_ids or entry["status"] == "active":
                existing["status"] = "active"
                existing["is_left"] = False
                existing["is_inactive"] = False
            elif entry["status"] == "left" and existing["status"] != "active":
                existing["status"] = "left"
                existing["is_left"] = True
                existing["is_inactive"] = False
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

        if isinstance(dlgs_res, list):
            for d in dlgs_res:
                c = getattr(d, "chat", None)
                if not c:
                    continue
                rc = getattr(c, "_raw", None)
                raw_obj = rc if rc is not None else c
                if self._is_dead_raw_chat(raw_obj):
                    continue
                is_creator = bool(getattr(c, "is_creator", False) or getattr(rc, "creator", False))
                adm = getattr(rc, "admin_rights", None) or getattr(c, "privileges", None)
                is_left = bool(getattr(rc, "left", False))
                if not is_left:
                    active_chat_ids.add(c.id)
                if not (is_creator or adm):
                    continue
                entry = self._serialize_owned_chat(raw_obj, "left" if is_left else "active", is_creator, adm, "Dialogs", hashes_map=hashes_map)
                if not entry["members_count"] and getattr(c, "members_count", None):
                    entry["members_count"] = int(c.members_count)
                _upsert(entry)

        if not isinstance(pub_res, Exception):
            for c in getattr(pub_res, "chats", []) or []:
                if self._is_dead_raw_chat(c):
                    continue
                is_creator = bool(getattr(c, "creator", False))
                adm = getattr(c, "admin_rights", None)
                if not (is_creator or adm):
                    continue
                is_left = bool(getattr(c, "left", False))
                st = "left" if is_left else "active"
                if not is_left:
                    active_chat_ids.add(int(f"-100{c.id}"))
                _upsert(self._serialize_owned_chat(c, st, is_creator, adm, "AdminedPublic", hashes_map=hashes_map))

        if not isinstance(disc_res, Exception):
            for c in getattr(disc_res, "chats", []) or []:
                if self._is_dead_raw_chat(c):
                    continue
                is_creator = bool(getattr(c, "creator", False))
                adm = getattr(c, "admin_rights", None)
                if not (is_creator or adm):
                    continue
                is_channel_obj = bool(getattr(c, "broadcast", False) or getattr(c, "megagroup", False) or getattr(c, "access_hash", None))
                cid_norm = int(f"-100{c.id}") if is_channel_obj else -abs(int(c.id))
                st = "left" if getattr(c, "left", False) else ("active" if cid_norm in active_chat_ids else "inactive")
                _upsert(self._serialize_owned_chat(c, st, is_creator, adm, "DiscussionGroups", hashes_map=hashes_map))

        if not isinstance(inact_res, Exception):
            for c in getattr(inact_res, "chats", []) or []:
                if self._is_dead_raw_chat(c):
                    continue
                is_creator = bool(getattr(c, "creator", False))
                adm = getattr(c, "admin_rights", None)
                if not (is_creator or adm):
                    continue
                cid_norm = int(f"-100{c.id}")
                st = "left" if getattr(c, "left", False) else ("active" if cid_norm in active_chat_ids else "inactive")
                _upsert(self._serialize_owned_chat(c, st, is_creator, adm, "InactiveChannels", hashes_map=hashes_map))

        for c in takeout_raw:
            if self._is_dead_raw_chat(c):
                continue
            is_creator = bool(getattr(c, "creator", False))
            adm = getattr(c, "admin_rights", None)
            if not (is_creator or adm):
                continue
            is_channel_obj = bool(getattr(c, "broadcast", False) or getattr(c, "megagroup", False) or getattr(c, "access_hash", None))
            cid_norm = int(f"-100{c.id}") if is_channel_obj else -abs(int(c.id))
            if cid_norm in active_chat_ids:
                continue
            _upsert(self._serialize_owned_chat(c, "left", is_creator, adm, "TakeoutLeft", hashes_map=hashes_map))

        live_items = await self._verify_and_hydrate_chats(
            client, merged, active_chat_ids, hashes_map=hashes_map, dead_ids=dead_ids, verified_chats=verified_chats, verified_full=verified_full
        )
        items = sorted(live_items, key=lambda x: (x["created_ts"] or 0), reverse=True)

        left_owned = [x for x in items if x["role"] == "creator" and x["status"] == "left"]
        inactive_owned = [x for x in items if x["role"] == "creator" and x["status"] == "inactive"]
        pub_owned = [x for x in items if x["role"] == "creator" and x["status"] == "active" and x["visibility"] == "public"]
        priv_owned = [x for x in items if x["role"] == "creator" and x["status"] == "active" and x["visibility"] == "private"]
        admined = [x for x in items if x["role"] == "admin"]
        pub_slots = sum(1 for x in items if x["role"] == "creator" and x["visibility"] == "public")

        return {
            "ok": True,
            "latency_ms": max(1, round((time.perf_counter() - t0) * 1000)),
            "takeout_scanned": bool(takeout_raw),
            "filtered_dead_count": len(dead_ids),
            "summary": {
                "total": len(items),
                "public_owned": len(pub_owned),
                "private_owned": len(priv_owned),
                "inactive_owned": len(inactive_owned),
                "inactive_owned_public": sum(1 for x in inactive_owned if x["visibility"] == "public"),
                "inactive_owned_private": sum(1 for x in inactive_owned if x["visibility"] == "private"),
                "left_owned": len(left_owned),
                "left_owned_public": sum(1 for x in left_owned if x["visibility"] == "public"),
                "left_owned_private": sum(1 for x in left_owned if x["visibility"] == "private"),
                "admined": len(admined),
                "admined_active": sum(1 for x in admined if x["status"] == "active"),
                "admined_inactive": sum(1 for x in admined if x["status"] == "inactive"),
                "admined_left": sum(1 for x in admined if x["status"] == "left"),
                "public_slots_used": pub_slots,
            },
            "items": items,
            "left_owned": left_owned,
            "inactive_owned": inactive_owned,
            "public_owned": pub_owned,
            "private_owned": priv_owned,
            "admined": admined,
        }

    async def scan_ownership(self, force: bool = False) -> dict[str, Any]:
        """Deep audit of Public Owned, Private Owned, Inactive Owned, Left Owned, and Admined Chats (Owner vault)."""
        now = time.time()
        if not force and self._own_cache and (now - self._own_cache[0]) < 120.0:
            return self._own_cache[1]

        client = await self._ensure_client()
        if not client:
            return {"ok": False, "error": "Owner MTProto vault is disabled / disconnected."}

        if not self._left_cache_loaded and not self._takeout_left_raw and self._on_load_left_cache:
            self._left_cache_loaded = True
            try:
                saved_rows = await self._on_load_left_cache()
                if saved_rows:
                    self._takeout_left_raw = [self._deserialize_takeout_stub(r) for r in saved_rows if r.get("id")]
            except Exception:
                pass

        payload = await self._scan_ownership_core(
            client, self._channel_hashes, self._dead_chat_ids, self._verified_chats_cache, self._verified_full_cache, self._takeout_left_raw
        )
        self._own_cache = (time.time(), payload)
        return payload

    async def scan_ownership_for_user(self, user_id: int, session_string: str, force: bool = False) -> dict[str, Any]:
        """Run isolated WhatIOwn & Left Owned scan using a user's linked String Session."""
        if not (self.api_id and self.api_hash and session_string):
            return {"ok": False, "error": "Linked String Session missing or Telegram API credentials unavailable."}
        st = self._get_user_vault_state(user_id)
        now = time.time()
        if not force and st["own_cache"] and (now - st["own_cache"][0]) < 120.0:
            return st["own_cache"][1]
        cli = Client(f":user_{user_id}:", api_id=self.api_id, api_hash=self.api_hash, session_string=session_string, in_memory=True, no_updates=True)
        try:
            async with cli:
                payload = await self._scan_ownership_core(
                    cli, st["channel_hashes"], st["dead_chat_ids"], st["verified_chats"], st["verified_full"], st["takeout_left_raw"]
                )
            st["own_cache"] = (time.time(), payload)
            return payload
        except Exception as e:
            return {"ok": False, "error": f"Vault session error: {e}"}

    async def _run_takeout_left(self, client: Client) -> tuple[bool, list[Any], str]:
        try:
            tk = await client.invoke(raw.functions.account.InitTakeoutSession(message_channels=True, message_megagroups=True))
        except Exception as e:
            msg = str(e)
            if "TAKEOUT_INIT_DELAY" in msg:
                return False, [], f"Telegram requires approval in your `777000` Service Chat ({msg}). Open Telegram's message from Telegram (777000), tap Allow Export, then re-run!"
            return False, [], msg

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
        return True, collected, ""

    async def scan_left_channels_takeout(self) -> dict[str, Any]:
        """Use Telegram Takeout + channels.GetLeftChannels to uncover ALL left owned/admined chats."""
        client = await self._ensure_client()
        if not client:
            return {"ok": False, "error": "Owner MTProto vault is disconnected."}
        ok, collected, err = await self._run_takeout_left(client)
        if not ok:
            return {"ok": False, "needs_approval": "TAKEOUT_INIT_DELAY" in err, "error": err}
        self._takeout_left_raw = collected
        self._left_cache_loaded = True
        self._own_cache = None
        await self._persist_takeout_cache()
        return await self.scan_ownership(force=True)

    async def scan_left_channels_takeout_for_user(self, user_id: int, session_string: str) -> dict[str, Any]:
        if not (self.api_id and self.api_hash and session_string):
            return {"ok": False, "error": "Vault session unavailable."}
        st = self._get_user_vault_state(user_id)
        cli = Client(f":utk_{user_id}:", api_id=self.api_id, api_hash=self.api_hash, session_string=session_string, in_memory=True, no_updates=True)
        try:
            async with cli:
                ok, collected, err = await self._run_takeout_left(cli)
                if not ok:
                    return {"ok": False, "needs_approval": "TAKEOUT_INIT_DELAY" in err, "error": err}
                st["takeout_left_raw"] = collected
                st["own_cache"] = None
                payload = await self._scan_ownership_core(
                    cli, st["channel_hashes"], st["dead_chat_ids"], st["verified_chats"], st["verified_full"], st["takeout_left_raw"]
                )
            st["own_cache"] = (time.time(), payload)
            return payload
        except Exception as e:
            return {"ok": False, "error": f"Takeout error: {e}"}

    async def _rejoin_with_client(self, client: Client, chat_id: int, hashes_map: dict[int, int], takeout_raw: list[Any], verified_chats: dict[int, Any]) -> dict[str, Any]:
        raw_id = abs(int(str(chat_id).replace("-100", "")))
        ah = hashes_map.get(raw_id)
        try:
            if ah:
                await client.invoke(raw.functions.channels.JoinChannel(channel=raw.types.InputChannel(channel_id=raw_id, access_hash=ah)))
            else:
                await client.join_chat(chat_id)
            takeout_raw[:] = [c for c in takeout_raw if int(getattr(c, "id", 0) or 0) != raw_id]
            verified_chats.pop(raw_id, None)
            return {"ok": True, "chat_id": chat_id}
        except Exception as e:
            err = str(e)
            err_u = err.upper()
            dead = any(tok in err_u for tok in ("CHANNEL_INVALID", "CHANNEL_PRIVATE", "CHAT_INVALID", "PEER_ID_INVALID", "CHANNEL_BANNED"))
            if dead:
                takeout_raw[:] = [c for c in takeout_raw if int(getattr(c, "id", 0) or 0) != raw_id]
            return {"ok": False, "error": err, "dead": dead, "chat_id": chat_id, "raw_id": raw_id}

    async def rejoin_channel(self, chat_id: int) -> dict[str, Any]:
        """Attempt to rejoin one of the Owner's own Left Channels/Supergroups using cached access_hash."""
        client = await self._ensure_client()
        if not client:
            return {"ok": False, "error": "Owner MTProto vault is disconnected."}
        raw_id = abs(int(str(chat_id).replace("-100", "")))
        if raw_id not in self._channel_hashes:
            await self.scan_ownership(force=True)
        res = await self._rejoin_with_client(client, chat_id, self._channel_hashes, self._takeout_left_raw, self._verified_chats_cache)
        if res.get("dead"):
            self._dead_chat_ids.add(raw_id)
        self._own_cache = None
        if res.get("ok") or res.get("dead"):
            await self._persist_takeout_cache()
        return res

    async def rejoin_channel_for_user(self, user_id: int, session_string: str, chat_id: int) -> dict[str, Any]:
        if not (self.api_id and self.api_hash and session_string):
            return {"ok": False, "error": "Vault session unavailable."}
        st = self._get_user_vault_state(user_id)
        cli = Client(f":urj_{user_id}:", api_id=self.api_id, api_hash=self.api_hash, session_string=session_string, in_memory=True, no_updates=True)
        try:
            async with cli:
                res = await self._rejoin_with_client(cli, chat_id, st["channel_hashes"], st["takeout_left_raw"], st["verified_chats"])
            if res.get("dead"):
                st["dead_chat_ids"].add(res.get("raw_id"))
            st["own_cache"] = None
            return res
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ---------------- STRING SESSION GENERATOR & VAULT LIFECYCLE ----------------

    async def _cleanup_pending_auth(self, user_id: int) -> None:
        old = self._pending_auth.pop(user_id, None)
        if old and old.get("client"):
            try:
                await old["client"].disconnect()
            except Exception:
                pass

    async def start_string_login(self, user_id: int, phone: str) -> dict[str, Any]:
        if not (self.api_id and self.api_hash):
            return {"ok": False, "error": "Telegram API_ID / API_HASH not configured on server."}
        clean_phone = "+" + "".join(ch for ch in phone if ch.isdigit())
        if len(clean_phone) < 8:
            return {"ok": False, "error": "Enter a valid international phone number (e.g. +919876543210)."}
        await self._cleanup_pending_auth(user_id)
        cli = Client(f":auth_{user_id}_{int(time.time())}:", api_id=self.api_id, api_hash=self.api_hash, in_memory=True, no_updates=True)
        try:
            await cli.connect()
            sent = await cli.send_code(clean_phone)
            self._pending_auth[user_id] = {
                "client": cli,
                "phone": clean_phone,
                "hash": sent.phone_code_hash,
                "ts": time.time(),
            }
            return {"ok": True, "phone": clean_phone}
        except Exception as e:
            try:
                await cli.disconnect()
            except Exception:
                pass
            return {"ok": False, "error": f"Failed to send code: {e}"}

    async def verify_string_code(self, user_id: int, code: str) -> dict[str, Any]:
        flow = self._pending_auth.get(user_id)
        if not flow or (time.time() - flow["ts"]) > 300:
            await self._cleanup_pending_auth(user_id)
            return {"ok": False, "error": "Login session expired. Request a new code."}
        cli: Client = flow["client"]
        clean_code = "".join(ch for ch in (code or "") if ch.isdigit())
        try:
            await cli.sign_in(flow["phone"], flow["hash"], clean_code)
            s_str = await cli.export_session_string()
            me = await cli.get_me()
            await self._cleanup_pending_auth(user_id)
            return {
                "ok": True,
                "session_string": s_str,
                "account": {
                    "id": int(me.id),
                    "full_name": " ".join(p for p in [getattr(me, "first_name", ""), getattr(me, "last_name", "")] if p).strip() or "Account",
                    "username": getattr(me, "username", "") or "",
                },
            }
        except Exception as e:
            ename = type(e).__name__.upper() + " " + str(e).upper()
            if "SESSION_PASSWORD_NEEDED" in ename or "SESSIONPASSWORDNEEDED" in ename:
                flow["ts"] = time.time()
                return {"ok": False, "need_2fa": True, "error": "Two-step verification password required."}
            return {"ok": False, "error": f"Invalid or expired OTP code: {e}"}

    async def verify_string_2fa(self, user_id: int, password: str) -> dict[str, Any]:
        flow = self._pending_auth.get(user_id)
        if not flow or (time.time() - flow["ts"]) > 300:
            await self._cleanup_pending_auth(user_id)
            return {"ok": False, "error": "Login session expired. Start again."}
        cli: Client = flow["client"]
        try:
            await cli.check_password(password)
            s_str = await cli.export_session_string()
            me = await cli.get_me()
            await self._cleanup_pending_auth(user_id)
            return {
                "ok": True,
                "session_string": s_str,
                "account": {
                    "id": int(me.id),
                    "full_name": " ".join(p for p in [getattr(me, "first_name", ""), getattr(me, "last_name", "")] if p).strip() or "Account",
                    "username": getattr(me, "username", "") or "",
                },
            }
        except Exception as e:
            return {"ok": False, "error": f"Invalid 2FA password: {e}"}

    async def validate_session_string(self, session_string: str) -> dict[str, Any]:
        if not (self.api_id and self.api_hash):
            return {"ok": False, "error": "Server API credentials missing."}
        s_clean = (session_string or "").strip()
        if len(s_clean) < 80:
            return {"ok": False, "error": "Invalid Pyrogram session string format."}
        cli = Client(":val_sess:", api_id=self.api_id, api_hash=self.api_hash, session_string=s_clean, in_memory=True, no_updates=True)
        try:
            async with cli:
                me = await cli.get_me()
            return {
                "ok": True,
                "account": {
                    "id": int(me.id),
                    "full_name": " ".join(p for p in [getattr(me, "first_name", ""), getattr(me, "last_name", "")] if p).strip() or "Account",
                    "username": getattr(me, "username", "") or "",
                },
            }
        except Exception as e:
            return {"ok": False, "error": f"Session string invalid or revoked: {e}"}

    async def revoke_and_clear_user_vault(self, user_id: int, session_string: str = "", log_out_telegram: bool = False) -> dict[str, Any]:
        self._user_vaults.pop(user_id, None)
        await self._cleanup_pending_auth(user_id)
        logged_out = False
        if log_out_telegram and session_string and self.api_id and self.api_hash:
            cli = Client(f":logout_{user_id}:", api_id=self.api_id, api_hash=self.api_hash, session_string=session_string, in_memory=True, no_updates=True)
            try:
                await cli.connect()
                await cli.log_out()
                logged_out = True
            except Exception as e:
                try:
                    await cli.disconnect()
                except Exception:
                    pass
                return {"ok": True, "logged_out_telegram": False, "note": f"Removed from bot, Telegram log_out notice: {e}"}
        return {"ok": True, "logged_out_telegram": logged_out}

    async def set_owner_vault_state(self, action: str) -> dict[str, Any]:
        if action in ("disable", "logout"):
            self.owner_disabled = True
            logged_out = False
            if action == "logout" and self.session_string and self.api_id and self.api_hash:
                async with self._lock:
                    if self._client is not None:
                        try:
                            await self._client.log_out()
                            logged_out = True
                        except Exception:
                            try:
                                await self._client.stop()
                            except Exception:
                                pass
                        self._client = None
                if not logged_out:
                    cli = Client(":own_logout:", api_id=self.api_id, api_hash=self.api_hash, session_string=self.session_string, in_memory=True, no_updates=True)
                    try:
                        await cli.connect()
                        await cli.log_out()
                        logged_out = True
                    except Exception:
                        try:
                            await cli.disconnect()
                        except Exception:
                            pass
            else:
                await self.close()
            self._own_cache = None
            self._takeout_left_raw = []
            self._channel_hashes.clear()
            self._verified_chats_cache.clear()
            self._verified_full_cache.clear()
            if self._on_save_left_cache:
                try:
                    await self._on_save_left_cache([])
                except Exception:
                    pass
            return {"ok": True, "owner_disabled": True, "logged_out_telegram": logged_out}
        self.owner_disabled = False
        self._own_cache = None
        return {"ok": True, "owner_disabled": False}
