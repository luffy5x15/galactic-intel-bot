import asyncio
import re
import time
from datetime import datetime, timezone
from typing import Any

from app.bot_api import BotApiClient
from app.db import Database
from app.mtproto import DC_REGION_SHORT, DC_REGIONS, MtprotoBridge, decode_bot_file_id_dc, estimate_channel_creation

# Calibrated Telegram User ID -> Unix timestamp milestones (Est.)
ID_AGE_POINTS: list[tuple[int, int]] = [
    (1_000_000, 1380585600),       # Oct 2013
    (50_000_000, 1412121600),      # Oct 2014
    (120_000_000, 1443657600),     # Oct 2015
    (250_000_000, 1475280000),     # Oct 2016
    (450_000_000, 1506816000),     # Oct 2017
    (700_000_000, 1538352000),     # Oct 2018
    (1_000_000_000, 1569888000),   # Oct 2019
    (1_450_000_000, 1601510400),   # Oct 2020
    (2_100_000_000, 1633046400),   # Oct 2021
    (5_137_934_602, 1644019200),   # 05 Feb 2022
    (5_900_000_000, 1672531200),   # Jan 2023
    (6_800_000_000, 1704067200),   # Jan 2024
    (7_658_617_809, 1734393600),   # Dec 2024
    (8_300_000_000, 1759276800),   # Oct 2025
    (9_169_921_538, 1780272000),   # Mid 2026
    (10_500_000_000, 1798761600),  # Late 2026 / 2027
]

DIAL_CODES: dict[str, str] = {
    "1": "🇺🇸 US / Canada",
    "7": "🇷🇺 Russia / Kazakhstan",
    "20": "🇪🇬 Egypt",
    "27": "🇿🇦 South Africa",
    "30": "🇬🇷 Greece",
    "31": "🇳🇱 Netherlands",
    "32": "🇧🇪 Belgium",
    "33": "🇫🇷 France",
    "34": "🇪🇸 Spain",
    "39": "🇮🇹 Italy",
    "44": "🇬🇧 United Kingdom",
    "49": "🇩🇪 Germany",
    "52": "🇲🇽 Mexico",
    "55": "🇧🇷 Brazil",
    "60": "🇲🇾 Malaysia",
    "61": "🇦🇺 Australia",
    "62": "🇮🇩 Indonesia",
    "63": "🇵🇭 Philippines",
    "65": "🇸🇬 Singapore",
    "66": "🇹🇭 Thailand",
    "81": "🇯🇵 Japan",
    "82": "🇰🇷 South Korea",
    "84": "🇻🇳 Vietnam",
    "86": "🇨🇳 China",
    "90": "🇹🇷 Turkey",
    "91": "🇮🇳 India",
    "92": "🇵🇰 Pakistan",
    "93": "🇦🇫 Afghanistan",
    "94": "🇱🇰 Sri Lanka",
    "95": "🇲🇲 Myanmar",
    "98": "🇮🇷 Iran",
    "212": "🇲🇦 Morocco",
    "234": "🇳🇬 Nigeria",
    "254": "🇰🇪 Kenya",
    "351": "🇵🇹 Portugal",
    "358": "🇫🇮 Finland",
    "380": "🇺🇦 Ukraine",
    "420": "🇨🇿 Czechia",
    "852": "🇭🇰 Hong Kong",
    "880": "🇧🇩 Bangladesh",
    "886": "🇹🇼 Taiwan",
    "966": "🇸🇦 Saudi Arabia",
    "971": "🇦🇪 UAE",
    "972": "🇮🇱 Israel",
    "977": "🇳🇵 Nepal",
    "998": "🇺🇿 Uzbekistan",
}


def estimate_user_creation(user_id: int) -> tuple[int, str]:
    uid = abs(int(user_id))
    if uid <= ID_AGE_POINTS[0][0]:
        ts = ID_AGE_POINTS[0][1]
    elif uid >= ID_AGE_POINTS[-1][0]:
        ts = min(int(time.time()), ID_AGE_POINTS[-1][1])
    else:
        ts = ID_AGE_POINTS[-1][1]
        for (id1, t1), (id2, t2) in zip(ID_AGE_POINTS, ID_AGE_POINTS[1:]):
            if id1 <= uid <= id2:
                ratio = (uid - id1) / max(1, id2 - id1)
                ts = int(t1 + ratio * (t2 - t1))
                break
    return ts, datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%d %b %Y")


def format_age(created_ts: int | float | None) -> str:
    if not created_ts:
        return "Unknown"
    delta_days = max(0, int((time.time() - created_ts) // 86400))
    years, rem = divmod(delta_days, 365)
    months, days = divmod(rem, 30)
    parts = []
    if years:
        parts.append(f"{years}y")
    if months:
        parts.append(f"{months}m")
    if days or not parts:
        parts.append(f"{days}d")
    return " ".join(parts)


def lookup_phone_meta(raw_phone: str) -> dict[str, Any]:
    digits = re.sub(r"\D", "", raw_phone or "")
    matched_code = ""
    country = "🌍 International"
    for length in (3, 2, 1):
        prefix = digits[:length]
        if prefix in DIAL_CODES:
            matched_code = prefix
            country = DIAL_CODES[prefix]
            break
    formatted = f"+{matched_code} {digits[len(matched_code):]}" if matched_code else f"+{digits}"
    return {
        "entity_type": "contact",
        "entity_id": None,
        "title": "Phone Intelligence",
        "full_name": "Phone Lookup",
        "phone_number": f"+{digits}",
        "formatted_phone": formatted.strip(),
        "dial_code": f"+{matched_code}" if matched_code else "Unknown",
        "country": country,
        "source": "Phone Prefix Engine",
        "badges": ["Phone"],
        "risk": {"score": 55, "label": "Neutral", "emoji": "🟡", "signals": ["Phone prefix check only"]},
    }


def build_entity_vcard(intel: dict[str, Any]) -> str:
    """Build a standard vCard 3.0 payload for any inspected Telegram peer or contact."""
    name = (intel.get("full_name") or intel.get("title") or "Telegram Entity").replace("\n", " ")
    lines = ["BEGIN:VCARD", "VERSION:3.0", f"FN:{name}"]
    if intel.get("phone_number") and not intel.get("phone_hidden_by_admin"):
        lines.append(f"TEL;TYPE=CELL:{intel['phone_number']}")
    un = (intel.get("username") or "").lstrip("@")
    if un:
        lines.append(f"URL:https://t.me/{un}")
    elif intel.get("entity_id"):
        lines.append(f"URL:tg://user?id={intel['entity_id']}")
    notes = [
        f"ID: {intel.get('entity_id') or 'N/A'}",
        f"Type: {intel.get('entity_type', 'user')}",
        f"DC: {intel.get('datacenter', 'Unknown')}",
    ]
    if intel.get("bio"):
        notes.append("Bio: " + str(intel["bio"]).replace("\n", " ")[:180])
    lines.append("NOTE:" + " | ".join(notes))
    lines.append("END:VCARD")
    return "\n".join(lines)


def parse_target(raw_input: str) -> dict[str, Any]:
    s = (raw_input or "").strip()
    if not s:
        return {"kind": "empty", "target": ""}

    # Deep links: tg://user?id=123 or tg://resolve?domain=username
    m_tg_uid = re.match(r"^tg://user\?id=(-?\d+)", s, re.I)
    if m_tg_uid:
        return {"kind": "peer", "target": int(m_tg_uid.group(1))}
    m_tg_dom = re.match(r"^tg://resolve\?domain=([A-Za-z][A-Za-z0-9_]{2,31})", s, re.I)
    if m_tg_dom:
        return {"kind": "peer", "target": m_tg_dom.group(1)}

    # Phone number (+91987...) or t.me/+phone
    m_tg_phone = re.match(r"^(?:https?://)?(?:telegram\.me|telegram\.dog|t\.me)/\+(\d{6,16})/?$", s, re.I)
    if m_tg_phone:
        return {"kind": "phone", "target": f"+{m_tg_phone.group(1)}"}
    if re.match(r"^\+[\d\s\-()]{6,20}$", s):
        return {"kind": "phone", "target": "+" + re.sub(r"\D", "", s)}

    # t.me/c/<internal_cid>/<post_id>
    m_priv = re.match(r"^(?:https?://)?(?:telegram\.me|telegram\.dog|t\.me)/c/(\d+)(?:/(\d+))?", s, re.I)
    if m_priv:
        return {
            "kind": "peer",
            "target": int(f"-100{m_priv.group(1)}"),
            "post_id": int(m_priv.group(2)) if m_priv.group(2) else None,
        }

    # t.me/<username>/<post_id> or t.me/@username
    m_link = re.match(r"^(?:https?://)?(?:telegram\.me|telegram\.dog|t\.me)/@?([A-Za-z][A-Za-z0-9_]{2,31})(?:/(\d+))?(?:[?#].*)?$", s, re.I)
    if m_link:
        return {
            "kind": "peer",
            "target": m_link.group(1),
            "post_id": int(m_link.group(2)) if m_link.group(2) else None,
        }

    if s.lstrip("-").isdigit():
        return {"kind": "peer", "target": int(s)}

    if s.startswith("@"):
        return {"kind": "peer", "target": s.lstrip("@")}

    return {"kind": "peer", "target": s}


def compute_risk_score(intel: dict[str, Any]) -> dict[str, Any]:
    score = 72
    signals: list[str] = []

    if intel.get("is_scam"):
        score -= 65
        signals.append("⚠️ Marked SCAM by Telegram (-65)")
    if intel.get("is_fake"):
        score -= 65
        signals.append("⚠️ Marked FAKE by Telegram (-65)")
    if intel.get("is_restricted"):
        score -= 25
        signals.append("🔒 Account Restricted (-25)")
    if intel.get("is_deleted"):
        score -= 40
        signals.append("👻 Deleted Account (-40)")

    if intel.get("is_verified"):
        score += 18
        signals.append("✅ Official Verified (+18)")
    if intel.get("is_premium"):
        score += 10
        signals.append("⭐ Telegram Premium (+10)")
    if intel.get("username"):
        score += 3
        signals.append("🔗 Public @Username (+3)")
    if (intel.get("rating_level") or 0) >= 1:
        score += 5
        signals.append(f"🌟 Stars Rating Lvl {intel['rating_level']} (+5)")
    if (intel.get("boost_level") or 0) >= 1:
        score += 5
        signals.append(f"⚡ Channel Boost Lvl {intel['boost_level']} (+5)")

    extra_unames = len(intel.get("all_usernames") or [])
    if extra_unames > 1:
        score += 6
        signals.append(f"💎 Collectible Usernames x{extra_unames} (+6)")

    created_ts = intel.get("created_ts")
    if created_ts:
        age_days = max(0, (time.time() - created_ts) / 86400)
        if age_days >= 1095:
            score += 12
            signals.append("🗓️ Mature Account >3 yrs (+12)")
        elif age_days >= 365:
            score += 6
            signals.append("🗓️ Established >1 yr (+6)")
        elif age_days < 30:
            score -= 18
            signals.append("🆕 Brand New <30 days (-18)")

    pfp_count = int(intel.get("pfp_count") or 0)
    if pfp_count >= 2:
        score += 6
        signals.append(f"🖼️ {pfp_count} Profile Media (+6)")
    elif pfp_count == 1:
        score += 3
        signals.append("🖼️ Profile Photo Present (+3)")
    elif pfp_count == 0 and intel.get("entity_type") == "user":
        score -= 8
        signals.append("⬜ No Profile Photo (-8)")

    if not intel.get("username") and intel.get("entity_type") == "user":
        score -= 3
        signals.append("🔗 No Public Username (-3)")

    if (intel.get("common_chats_count") or 0) > 0:
        score += 4
        signals.append(f"👥 {intel['common_chats_count']} Common Chats (+4)")

    if "Private Forwards" in (intel.get("privacy_flags") or []):
        signals.append("🛡️ Private Forwards Enabled")

    score = max(0, min(100, score))
    if score >= 88:
        label, emoji = "High Trust", "🟢"
    elif score >= 65:
        label, emoji = "Clean", "✅"
    elif score >= 45:
        label, emoji = "Caution", "🟡"
    elif score >= 25:
        label, emoji = "Elevated Caution", "🟠"
    else:
        label, emoji = "High Risk / Flagged", "🔴"

    if not signals:
        signals.append("Standard clean account baseline")
    return {"score": score, "label": label, "emoji": emoji, "signals": signals}


class IntelligenceService:
    """Unified Bot API 10.5 + Hybrid MTProto + Snapshot History Engine."""

    def __init__(self, bot_api: BotApiClient, mtproto: MtprotoBridge, db: Database, owner_id: int | None = None):
        self.bot_api = bot_api
        self.mtproto = mtproto
        self.db = db
        self.owner_id = owner_id

    async def lookup(
        self,
        raw_input: str | int,
        actor_id: int | None = None,
        force_refresh: bool = False,
        fallback_hint: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        parsed = parse_target(str(raw_input))
        if parsed["kind"] == "empty":
            return {"ok": False, "error": "Empty lookup target."}

        if parsed["kind"] == "phone":
            phone_data = lookup_phone_meta(parsed["target"])
            phone_data["query"] = str(raw_input)
            phone_data["latency_ms"] = max(1, round((time.perf_counter() - t0) * 1000))
            return {"ok": True, "intel": phone_data, "history": [], "new_changes": []}

        target = parsed["target"]
        hint_un = (fallback_hint or {}).get("username")
        hint_eid = (fallback_hint or {}).get("entity_id")
        mtproto_target = hint_un.lstrip("@") if (hint_un and isinstance(target, int)) else target

        intel: dict[str, Any] | None = None
        bot_chat: dict[str, Any] = {}

        # 1. Try MTProto Hybrid Engine first (bypass stale cache whenever fallback_hint shows newer name/username!)
        if self.mtproto.enabled:
            intel = await self.mtproto.inspect_peer(mtproto_target, bypass_cache=force_refresh)
            if intel and fallback_hint and not force_refresh:
                h_name = (fallback_hint.get("full_name") or "").strip()
                h_un = (fallback_hint.get("username") or "").lstrip("@")
                c_name = (intel.get("full_name") or "").strip()
                c_un = (intel.get("username") or "").lstrip("@")
                if (h_name and h_name != c_name and not h_name.startswith("User ")) or (h_un != c_un and ("username" in fallback_hint)):
                    fresh = await self.mtproto.inspect_peer(mtproto_target, bypass_cache=True)
                    if fresh:
                        intel = fresh
            # If numeric ID failed and hint didn't have username, check cached snapshot for a known @username
            if intel is None and isinstance(mtproto_target, int):
                prev_snap = await self.db.get_snapshot(entity_id=mtproto_target)
                if prev_snap and prev_snap.get("username"):
                    intel = await self.mtproto.inspect_peer(prev_snap["username"], bypass_cache=force_refresh)
            # If lookup by OLD @username failed (user renamed username!), resolve entity_id from history & re-inspect live!
            if intel is None and isinstance(mtproto_target, str) and not mtproto_target.lstrip("-").isdigit():
                old_eid = await self.db.resolve_entity_id_by_old_username(mtproto_target)
                if old_eid:
                    intel = await self.mtproto.inspect_peer(old_eid, bypass_cache=True)

        # 2. Fallback to Bot API getChat ONLY if MTProto couldn't resolve it (saves 200-400ms!)
        if intel is None:
            bot_arg = (
                f"@{mtproto_target}"
                if isinstance(mtproto_target, str) and not mtproto_target.lstrip("-").isdigit()
                else mtproto_target
            )
            bot_chat = await self.bot_api.call("getChat", {"chat_id": bot_arg})
            if bot_chat.get("ok"):
                intel = await self._intel_from_bot_api(bot_chat["result"])

        # 4pre. Also try historic entity_id lookup by old username before snapshot fallback
        if intel is None and isinstance(mtproto_target, str) and not mtproto_target.lstrip("-").isdigit():
            old_eid = await self.db.resolve_entity_id_by_old_username(mtproto_target)
            if old_eid:
                hint_eid = old_eid

        # 3. Merge Shared Picker / Forward / Contact fallback_hint (decodes DC ID from shared photo too!)
        if intel is None and fallback_hint:
            intel = dict(fallback_hint)
            if not intel.get("dc_id") and intel.get("shared_photo_file_id"):
                dc_dec = decode_bot_file_id_dc(intel["shared_photo_file_id"])
                if dc_dec:
                    intel["dc_id"] = dc_dec
                    intel["datacenter"] = DC_REGIONS.get(dc_dec, f"DC {dc_dec}")
                    intel["region"] = DC_REGION_SHORT.get(dc_dec, "Unknown")
        elif intel is not None and fallback_hint:
            if fallback_hint.get("shared_photo_file_id"):
                intel["shared_photo_file_id"] = fallback_hint["shared_photo_file_id"]
                if not intel.get("pfp_count"):
                    intel["pfp_count"] = 1
                if not intel.get("dc_id"):
                    dc_dec = decode_bot_file_id_dc(fallback_hint["shared_photo_file_id"])
                    if dc_dec:
                        intel["dc_id"] = dc_dec
                        intel["datacenter"] = DC_REGIONS.get(dc_dec, f"DC {dc_dec}")
                        intel["region"] = DC_REGION_SHORT.get(dc_dec, "Unknown")

        # 4. Fallback to Saved Snapshot Archive if hidden/unavailable
        if intel is None:
            snap = await self.db.get_snapshot(
                entity_id=hint_eid or (target if isinstance(target, int) else None),
                username=hint_un or (target if isinstance(target, str) else ""),
            )
            if snap:
                snap["source"] = "Snapshot Archive Fallback"
                snap["is_cached_fallback"] = True
                intel = snap

        if intel is None:
            err_msg = bot_chat.get("description") or "Entity not found or private."
            return {"ok": False, "error": err_msg, "target": str(raw_input)}

        # Enrich Creation Date & Age
        etype = intel.get("entity_type")
        if etype in ("user", "bot") and intel.get("entity_id") and not intel.get("created_ts"):
            cts, cstr = estimate_user_creation(intel["entity_id"])
            intel["created_ts"] = cts
            intel["created_str"] = f"{cstr} (Est.)"
            intel["created_exact"] = False
        elif etype in ("channel", "supergroup", "forum", "group") and not intel.get("created_ts") and intel.get("peer_id"):
            cts, cstr = estimate_channel_creation(intel["peer_id"])
            intel["created_ts"] = cts
            intel["created_str"] = f"{cstr} (Est.)"
            intel["created_exact"] = False
        if intel.get("created_ts"):
            intel["age_str"] = format_age(intel["created_ts"])

        if parsed.get("post_id"):
            intel["referenced_post_id"] = parsed["post_id"]

        # Copy dict before applying per-caller redactions or enrichment so MTProto cache stays clean
        intel = dict(intel)

        # Privacy Check: redact hidden contacts & protect userbot owner's personal/contact phones from external viewers
        is_explicit_contact = intel.get("entity_type") == "contact" or "Shared Contact" in str(intel.get("source") or "")
        is_external_viewer = bool(actor_id and self.owner_id and actor_id != self.owner_id and actor_id != intel.get("entity_id"))
        if await self.db.is_contact_hidden(intel.get("entity_id"), intel.get("username")):
            intel["phone_number"] = ""
            intel["phone_hidden_by_admin"] = True
        elif is_external_viewer and not is_explicit_contact:
            if intel.get("phone_number"):
                intel["phone_number"] = ""
            if intel.get("badges"):
                clean_badges = [b for b in intel["badges"] if b not in ("Mutual Contact", "Saved Contact")]
                intel["badges"] = clean_badges or ["Standard"]

        # Compute Trust & Risk Score (0-100)
        intel["risk"] = compute_risk_score(intel)
        intel["query"] = str(raw_input)

        # Persist Snapshot & Detect Name/Username/Bio History Changes
        settings = await self.db.get_settings()
        history: list[dict[str, Any]] = []
        new_changes: list[dict[str, Any]] = []
        if settings.get("AUTO_SAVE_SNAPSHOTS", "true") == "true":
            res_db = await self.db.save_snapshot_and_track_history(
                intel, track_history=(settings.get("HISTORY_TRACKING_ENABLED", "true") == "true")
            )
            intel["entity_key"] = res_db["entity_key"]
            intel["lookup_count"] = res_db["lookup_count"]
            history = res_db["history"]
            new_changes = res_db["new_changes"]

        intel["latency_ms"] = max(1, round((time.perf_counter() - t0) * 1000))

        if actor_id:
            await self.db.log_event("INFO", "lookup", actor_id, intel.get("entity_key", str(raw_input)), intel.get("full_name", ""))

        return {"ok": True, "intel": intel, "history": history, "new_changes": new_changes}

    async def _intel_from_bot_api(self, r: dict[str, Any]) -> dict[str, Any]:
        cid = r.get("id")
        ctype = r.get("type", "private")
        is_bot = False
        etype = "user" if ctype == "private" else ("forum" if r.get("is_forum") else ctype)
        full_name = r.get("title") or " ".join(p for p in [r.get("first_name", ""), r.get("last_name", "")] if p).strip() or "Unknown"

        pfp_count = 0
        shared_fid = None
        dc_id = None
        if ctype == "private" and cid:
            ph = await self.bot_api.call("getUserProfilePhotos", {"user_id": cid, "limit": 1})
            if ph.get("ok"):
                pfp_count = int(ph["result"].get("total_count", 0) or 0)
                if ph["result"].get("photos"):
                    shared_fid = ph["result"]["photos"][0][-1].get("file_id")
                    dc_id = decode_bot_file_id_dc(shared_fid)
        elif r.get("photo"):
            pfp_count = 1
            shared_fid = r["photo"].get("big_file_id") or r["photo"].get("small_file_id")
            dc_id = decode_bot_file_id_dc(shared_fid)

        members = 0
        if ctype in ("group", "supergroup", "channel") and cid:
            mc = await self.bot_api.call("getChatMemberCount", {"chat_id": cid})
            if mc.get("ok"):
                members = int(mc.get("result") or 0)

        return {
            "source": "Telegram Bot API 10.5",
            "entity_type": etype,
            "entity_id": cid,
            "peer_id": abs(int(str(cid).replace("-100", ""))) if cid else None,
            "title": full_name,
            "full_name": full_name,
            "first_name": r.get("first_name", ""),
            "last_name": r.get("last_name", ""),
            "username": r.get("username"),
            "all_usernames": r.get("active_usernames") or ([r["username"]] if r.get("username") else []),
            "bio": r.get("bio") or r.get("description") or "",
            "dc_id": dc_id,
            "datacenter": DC_REGIONS.get(dc_id, "Bot API Only"),
            "region": DC_REGION_SHORT.get(dc_id, "Telegram CDN" if dc_id else "Limited"),
            "pfp_count": pfp_count,
            "shared_photo_file_id": shared_fid,
            "members_count": members,
            "linked_chat_id": r.get("linked_chat_id"),
            "badges": ["Public" if r.get("username") else "Standard"],
            "is_verified": False,
            "is_premium": False,
            "is_scam": False,
            "is_fake": False,
            "is_restricted": False,
            "is_bot": is_bot,
            "privacy_flags": ["Private Forwards"] if r.get("has_private_forwards") else [],
            "flags": ["Protected Content"] if r.get("has_protected_content") else [],
        }

    async def compare(self, raw_a: str, raw_b: str, actor_id: int | None = None) -> dict[str, Any]:
        res_a, res_b = await asyncio.gather(
            self.lookup(raw_a, actor_id=actor_id),
            self.lookup(raw_b, actor_id=actor_id),
        )
        if not res_a.get("ok"):
            return {"ok": False, "error": f"Target A failed: {res_a.get('error')}"}
        if not res_b.get("ok"):
            return {"ok": False, "error": f"Target B failed: {res_b.get('error')}"}

        a = res_a["intel"]
        b = res_b["intel"]
        ts_a, ts_b = a.get("created_ts"), b.get("created_ts")
        age_diff = "N/A"
        if ts_a and ts_b:
            diff_days = abs(int((ts_a - ts_b) // 86400))
            older = a["full_name"] if ts_a < ts_b else b["full_name"]
            age_diff = f"{older} older by {diff_days}d"

        return {
            "ok": True,
            "a": a,
            "b": b,
            "summary": {
                "same_dc": bool(a.get("dc_id") and a.get("dc_id") == b.get("dc_id")),
                "age_diff": age_diff,
                "safer": a["full_name"] if a["risk"]["score"] >= b["risk"]["score"] else b["full_name"],
            },
        }

    async def batch_lookup(self, raw_targets: list[str], actor_id: int | None = None) -> dict[str, Any]:
        """Parallel multi-target ID & intel resolver (@username_to_id_bot Pro capability for FREE)."""
        t0 = time.perf_counter()
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw_t in raw_targets:
            tok = raw_t.strip().strip(",;")
            if not tok or tok.lower() in seen:
                continue
            seen.add(tok.lower())
            cleaned.append(tok)
            if len(cleaned) >= 10:
                break
        if not cleaned:
            return {"ok": False, "error": "Provide 1–10 usernames, IDs, or t.me links."}

        raw_res = await asyncio.gather(*(self.lookup(t, actor_id=actor_id) for t in cleaned), return_exceptions=True)
        items: list[dict[str, Any]] = []
        for q, r in zip(cleaned, raw_res):
            if isinstance(r, Exception) or not isinstance(r, dict) or not r.get("ok"):
                err = str(r) if isinstance(r, Exception) else ((r or {}).get("error") or "Not found")
                items.append({"query": q, "ok": False, "error": err})
            else:
                d = r["intel"]
                items.append({
                    "query": q,
                    "ok": True,
                    "entity_id": d.get("entity_id"),
                    "full_name": d.get("full_name") or d.get("title") or q,
                    "username": d.get("username"),
                    "entity_type": d.get("entity_type", "user"),
                    "dc_id": d.get("dc_id"),
                    "region": d.get("region") or "",
                    "risk": d.get("risk") or {"score": 60, "emoji": "✅"},
                    "latency_ms": d.get("latency_ms", 0),
                })
        return {
            "ok": True,
            "latency_ms": max(1, round((time.perf_counter() - t0) * 1000)),
            "items": items,
        }
