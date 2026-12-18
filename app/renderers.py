from datetime import datetime, timezone
from html import escape
from typing import Any


def _esc(val: Any) -> str:
    return escape(str(val if val is not None else ""))


def _short_ts(ts: float | int | None) -> str:
    if not ts:
        return "—"
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%d %b %y %H:%M")


def build_peer_picker_keyboard(public_url: str = "") -> dict[str, Any]:
    rows: list[list[dict[str, Any]]] = [
        [
            {
                "text": "👤 Inspect User",
                "style": "primary",
                "request_users": {
                    "request_id": 1,
                    "user_is_bot": False,
                    "max_quantity": 1,
                    "request_name": True,
                    "request_username": True,
                    "request_photo": True,
                },
            },
            {
                "text": "🤖 Inspect Bot",
                "style": "success",
                "request_users": {
                    "request_id": 2,
                    "user_is_bot": True,
                    "max_quantity": 1,
                    "request_name": True,
                    "request_username": True,
                    "request_photo": True,
                },
            },
        ],
        [
            {
                "text": "👥 Group / Forum",
                "style": "primary",
                "request_chat": {
                    "request_id": 3,
                    "chat_is_channel": False,
                    "request_title": True,
                    "request_username": True,
                    "request_photo": True,
                },
            },
            {
                "text": "📢 Channel",
                "style": "success",
                "request_chat": {
                    "request_id": 4,
                    "chat_is_channel": True,
                    "request_title": True,
                    "request_username": True,
                    "request_photo": True,
                },
            },
        ],
        [
            {"text": "📱 Share Contact", "request_contact": True},
            {"text": "📍 Share Location", "request_location": True},
            {"text": "👑 What I Own", "style": "primary"},
            {"text": "🪪 My Intel", "style": "danger"},
        ],
    ]
    if public_url:
        rows.append([
            {"text": "🌌 Open Galactic Studio (WebApp)", "style": "primary", "web_app": {"url": public_url}}
        ])
    return {"keyboard": rows, "resize_keyboard": True, "is_persistent": True}


_MIN_ADMIN_RIGHTS = {
    "is_anonymous": False,
    "can_manage_chat": True,
    "can_delete_messages": False,
    "can_manage_video_chats": False,
    "can_restrict_members": False,
    "can_promote_members": False,
    "can_change_info": False,
    "can_invite_users": False,
    "can_post_stories": False,
    "can_edit_stories": False,
    "can_delete_stories": False,
}


def build_ownership_picker_keyboard(public_url: str = "", is_owner: bool = False) -> dict[str, Any]:
    rows: list[list[dict[str, Any]]] = [
        [
            {
                "text": "🌐 Public Owned Channels",
                "style": "primary",
                "request_chat": {
                    "request_id": 11,
                    "chat_is_channel": True,
                    "chat_is_created": True,
                    "chat_has_username": True,
                    "request_title": True,
                    "request_username": True,
                    "request_photo": True,
                },
            },
            {
                "text": "🔒 Private Owned Channels",
                "style": "danger",
                "request_chat": {
                    "request_id": 12,
                    "chat_is_channel": True,
                    "chat_is_created": True,
                    "chat_has_username": False,
                    "request_title": True,
                    "request_username": True,
                    "request_photo": True,
                },
            },
        ],
        [
            {
                "text": "🌐 Public Owned Groups",
                "style": "success",
                "request_chat": {
                    "request_id": 13,
                    "chat_is_channel": False,
                    "chat_is_created": True,
                    "chat_has_username": True,
                    "request_title": True,
                    "request_username": True,
                    "request_photo": True,
                },
            },
            {
                "text": "🔒 Private Owned Groups",
                "style": "danger",
                "request_chat": {
                    "request_id": 14,
                    "chat_is_channel": False,
                    "chat_is_created": True,
                    "chat_has_username": False,
                    "request_title": True,
                    "request_username": True,
                    "request_photo": True,
                },
            },
        ],
        [
            {
                "text": "📬 Owned Forums",
                "style": "primary",
                "request_chat": {
                    "request_id": 15,
                    "chat_is_channel": False,
                    "chat_is_created": True,
                    "chat_is_forum": True,
                    "request_title": True,
                    "request_username": True,
                    "request_photo": True,
                },
            },
            {
                "text": "🛡️ Admined Channels",
                "request_chat": {
                    "request_id": 16,
                    "chat_is_channel": True,
                    "user_administrator_rights": _MIN_ADMIN_RIGHTS,
                    "request_title": True,
                    "request_username": True,
                    "request_photo": True,
                },
            },
            {
                "text": "🛡️ Admined Groups",
                "request_chat": {
                    "request_id": 17,
                    "chat_is_channel": False,
                    "user_administrator_rights": _MIN_ADMIN_RIGHTS,
                    "request_title": True,
                    "request_username": True,
                    "request_photo": True,
                },
            },
        ],
        [
            {"text": "👻 Left Owned Vault", "style": "danger"},
            {"text": "👑 What I Own", "style": "success"},
            {"text": "🔑 String Session", "style": "primary"},
            {"text": "🔙 Main Peer Picker"},
        ],
    ]
    if public_url:
        rows[-1].insert(3, {"text": "🏰 Empire App" if is_owner else "🔑 Studio String", "style": "primary", "web_app": {"url": f"{public_url}?tab=empire"}})
    return {"keyboard": rows, "resize_keyboard": True, "is_persistent": True}


def build_intel_inline_markup(
    intel: dict[str, Any],
    public_url: str = "",
    include_actions: bool = True,
    pfp_idx: int = 0,
    pfp_total: int = 0,
    is_watched: bool = False,
) -> dict[str, Any]:
    etype = intel.get("entity_type", "user")
    eid = intel.get("entity_id")
    username = (intel.get("username") or "").lstrip("@")
    pfp_count = int(pfp_total or intel.get("pfp_count") or 0)
    rows: list[list[dict[str, Any]]] = []

    row1: list[dict[str, Any]] = []
    if username:
        label = "📢 Open Channel" if etype == "channel" else ("👥 Open Chat" if etype in ("group", "supergroup", "forum") else "👤 View Profile")
        row1.append({"text": label, "url": f"https://t.me/{username}", "style": "primary"})
    elif etype == "contact" and intel.get("phone_number"):
        row1.append({"text": "📱 Open in Telegram", "url": f"https://t.me/{intel['phone_number']}", "style": "primary"})
    elif eid and etype in ("user", "bot"):
        row1.append({"text": "👤 Direct Link", "url": f"tg://user?id={eid}", "style": "primary"})

    if eid is not None:
        row1.append({"text": f"📋 Copy ID ({eid})", "copy_text": {"text": str(eid)}, "style": "success"})
    elif intel.get("phone_number"):
        row1.append({"text": "📋 Copy Phone", "copy_text": {"text": str(intel["phone_number"])}, "style": "success"})

    if row1:
        rows.append(row1)

    if include_actions and eid is not None:
        row2: list[dict[str, Any]] = []
        prefix = "u" if etype in ("user", "bot") else "c"
        if pfp_count > 0:
            lbl = f"📥 Album ({min(pfp_count, 5)})" if pfp_count > 1 else "🖼️ Download PFP"
            row2.append({"text": lbl, "callback_data": f"pfp:{prefix}:{eid}"[:64], "style": "primary"})
        row2.append({"text": "🕰️ History+", "callback_data": f"hist:{etype}:{eid}"[:64]})
        row2.append({"text": "🛡️ Risk", "callback_data": f"risk:{etype}:{eid}"[:64]})
        rows.append(row2)

        row3: list[dict[str, Any]] = [
            {
                "text": "🔕 Watching" if is_watched else "👁️ Watch",
                "callback_data": f"wtch:{etype}:{eid}"[:64],
                "style": "danger" if is_watched else "primary",
            },
            {"text": "🔄 Refresh", "callback_data": f"ref:{etype}:{eid}"[:64]},
            {"text": "📇 vCard", "callback_data": f"vcf:{etype}:{eid}"[:64], "style": "success"},
        ]
        rows.append(row3)
        if public_url:
            target_q = username or str(eid)
            rows.append([{"text": "🌌 Open Anime Studio View", "web_app": {"url": f"{public_url}?q={target_q}"}}])

    return {"inline_keyboard": rows}


def build_history_inline_markup(eid: int | str, etype: str = "user", is_watched: bool = False, public_url: str = "", username: str = "") -> dict[str, Any]:
    rows: list[list[dict[str, Any]]] = [
        [
            {
                "text": "🔕 Stop Live Watch" if is_watched else "👁️ Watch Changes Live",
                "callback_data": f"wtch:{etype}:{eid}"[:64],
                "style": "danger" if is_watched else "success",
            },
            {"text": "🔄 Scan Now", "callback_data": f"histref:{etype}:{eid}"[:64], "style": "primary"},
        ],
        [
            {"text": "🔍 Archive Scan", "callback_data": f"histdeep:{etype}:{eid}"[:64]},
            {"text": "🪪 Full Dossier", "callback_data": f"ref:{etype}:{eid}"[:64]},
        ],
    ]
    if public_url:
        q = username or str(eid)
        rows.append([{"text": "🌌 Studio History", "web_app": {"url": f"{public_url}?q={q}"}}])
    return {"inline_keyboard": rows}


def _tr(label: str, value: str) -> str:
    return f"<tr><td><b>{_esc(label)}</b></td><td>{value}</td></tr>"


def render_intel_rich_html(
    intel: dict[str, Any],
    history: list[dict[str, Any]] | None = None,
    new_changes: list[dict[str, Any]] | None = None,
    bot_username: str = "GalacticIntel_bot",
    media_kind: str = "",
    pfp_idx: int = 0,
    pfp_total: int = 0,
    slide_count: int = 0,
) -> str:
    etype = intel.get("entity_type", "user")
    type_labels = {
        "user": "👤 User Intelligence",
        "bot": "🤖 Bot Intelligence",
        "channel": "📢 Channel Intelligence",
        "supergroup": "👥 Supergroup Intelligence",
        "forum": "📬 Forum Supergroup Intelligence",
        "group": "👥 Group Intelligence",
        "contact": "📇 Contact Intelligence",
    }
    risk = intel.get("risk") or {"score": 60, "label": "Clean", "emoji": "✅"}
    speed_ms = intel.get("latency_ms")
    speed_str = f" · ⚡ <code>{speed_ms} ms</code>" if speed_ms is not None else ""
    lvl_chip = ""
    if etype in ("user", "bot") and intel.get("rating_level") is not None:
        lvl_chip = f" · ⭐ <b>Lvl:</b> <code>{intel['rating_level']}</code>"
    elif intel.get("boost_level"):
        lvl_chip = f" · ⚡ <b>Boost:</b> <code>Lvl {intel['boost_level']}</code>"

    header = f"<h3>{_esc(type_labels.get(etype, '🌌 Entity Intel'))} · {_esc(risk['emoji'])} {_esc(risk['label'])}</h3>"
    status_line = (
        f"<p>🛡️ <b>Trust:</b> <code>{risk['score']}/100</code>{lvl_chip}"
        f" · 🔎 <code>{intel.get('lookup_count', 1)}</code>{speed_str}</p>"
    )
    media_block = ""
    if media_kind == "slideshow" and slide_count > 0:
        items_html = "".join(f'<img src="tg://photo?id=s{i}"/>' for i in range(slide_count))
        media_block = f"<tg-slideshow>{items_html}</tg-slideshow>"
    elif media_kind == "photo":
        media_block = '<figure><img src="tg://photo?id=pfp0"/></figure>'
    elif media_kind == "video":
        media_block = '<figure><video src="tg://video?id=pfp0"></video></figure>'
    header = f"{header}{status_line}{media_block}"
    status_line = ""

    if etype == "contact" and not intel.get("entity_id"):
        t_rows = "".join([
            _tr("👤 Name", _esc(intel.get("full_name", "Phone Lookup"))),
            _tr("📱 Mobile", f"<code>{_esc(intel.get('formatted_phone') or intel.get('phone_number'))}</code>"),
            _tr("🌍 Country", _esc(intel.get("country", "International"))),
            _tr("🔗 Dial Code", f"<code>{_esc(intel.get('dial_code', 'Unknown'))}</code>"),
            _tr("🪪 Telegram ID", "<i>Not Shared / Private</i>"),
        ])
        return f"{header}{status_line}<table bordered striped compact><tr><th>Field</th><th>Value</th></tr>{t_rows}</table><footer>🌌 @{_esc(bot_username)} · Contact Lookup</footer>"

    # Section 1: Identity & Status
    eid = intel.get("entity_id")
    usernames = intel.get("all_usernames") or ([] if not intel.get("username") else [intel["username"]])
    un_str = ", ".join(f"@{_esc(u)}" for u in usernames) if usernames else "<i>None</i>"
    badges_str = " · ".join(_esc(b) for b in (intel.get("badges") or ["Standard"]))
    pfp_count = int(intel.get("pfp_count") or 0)
    pfp_str = f"<code>{pfp_count}</code> available{' (Video)' if intel.get('has_video_pfp') else ''}" if pfp_count else "<i>None</i>"

    id_rows = [
        _tr("🪪 Entity ID", f"<code>{_esc(eid)}</code>"),
        _tr("👤 Name / Title", f"<b>{_esc(intel.get('full_name') or intel.get('title'))}</b>"),
        _tr("🔗 Username(s)", un_str),
        _tr("✨ Status Badges", badges_str),
        _tr("🖼️ Profile Media", pfp_str),
    ]
    if intel.get("emoji_status"):
        est = _esc(intel["emoji_status"])
        if intel.get("emoji_status_url"):
            est = f'<a href="{_esc(intel["emoji_status_url"])}">{est}</a>'
        id_rows.append(_tr("🎭 Emoji Status", est))
    if intel.get("active_stories") or intel.get("has_stories"):
        st_cnt = int(intel.get("active_stories") or 0)
        id_rows.append(_tr("📖 Stories", f"<code>{st_cnt} active</code>" if st_cnt else "Available"))
    if etype in ("user", "bot"):
        id_rows.append(_tr("👀 Last Seen", _esc(intel.get("last_seen") or "Unknown")))
    if intel.get("members_count"):
        online = intel.get("online_count")
        mem_txt = f"<code>{intel['members_count']:,}</code>" + (f" (🟢 {online:,})" if online else "")
        id_rows.append(_tr("👥 Members", mem_txt))
    if intel.get("admins_count"):
        id_rows.append(_tr("👑 Admins", f"<code>{intel['admins_count']}</code>"))
    if intel.get("banned_count"):
        id_rows.append(_tr("🚫 Banned", f"<code>{intel['banned_count']:,}</code>"))
    if intel.get("kicked_count"):
        id_rows.append(_tr("🥾 Kicked", f"<code>{intel['kicked_count']:,}</code>"))

    # Section 2: Datacenter & Timeline
    net_rows = [
        _tr("🌍 Datacenter", _esc(intel.get("datacenter") or "Unknown")),
        _tr("🗺️ Region", _esc(intel.get("region") or "Unknown")),
        _tr("🗓️ Created", _esc(intel.get("created_str") or "Unknown")),
        _tr("⏳ Account Age", _esc(intel.get("age_str") or "Unknown")),
        _tr("🔎 Telemetry Src", f"<i>{_esc(intel.get('source', 'Hybrid'))}</i>"),
    ]

    # Section 3: Level, Economy & Appearance / Channel Governance
    prof_rows: list[str] = []
    pref_rows: list[str] = []

    if etype in ("user", "bot"):
        if intel.get("rating_level") is not None:
            rl = intel["rating_level"]
            rs = int(intel.get("rating_stars") or 0)
            rnext = intel.get("rating_next_stars")
            rtxt = f"<code>Lvl {rl}</code> · {rs:,} ★"
            if rnext:
                rtxt += f" <i>(Next: {int(rnext):,})</i>"
            if intel.get("rating_pending_level") is not None:
                rtxt += f" · Pending Lvl {intel['rating_pending_level']}"
            prof_rows.append(_tr("⭐ Stars Level", rtxt))
        gifts_cnt = int(intel.get("stargifts_count") or 0)
        g_pol = intel.get("gifts_policy")
        if gifts_cnt or g_pol:
            g_str = f"<code>{gifts_cnt}</code>" + (f" ({_esc(g_pol)})" if g_pol else "")
            if intel.get("display_gifts_button"):
                g_str += " · Button On"
            prof_rows.append(_tr("🎁 Star Gifts", g_str))
        if intel.get("saved_music"):
            prof_rows.append(_tr("🎵 Profile Music", _esc(intel["saved_music"])))
        if intel.get("personal_channel"):
            pch = intel["personal_channel"]
            pch_lbl = _esc(pch.get("title", "Channel"))
            if pch.get("username"):
                pch_lbl = f'<a href="https://t.me/{_esc(pch["username"])}">{pch_lbl}</a>'
            prof_rows.append(_tr("📢 Personal Ch.", pch_lbl))
        if intel.get("common_chats_count") is not None:
            prof_rows.append(_tr("🤝 Common Chats", f"<code>{intel['common_chats_count']}</code>"))
        if intel.get("send_paid_stars"):
            prof_rows.append(_tr("💎 Paid Msg Fee", f"<code>{intel['send_paid_stars']} ★</code>"))
        if intel.get("voice_calls") or intel.get("video_calls"):
            c_txt = "Voice" + (" + Video" if intel.get("video_calls") else "") + (" (Private)" if intel.get("calls_private") else "")
            prof_rows.append(_tr("📞 Calls", _esc(c_txt)))
        if etype == "bot" and intel.get("bot_active_users"):
            prof_rows.append(_tr("📈 Monthly Users", f"<code>{int(intel['bot_active_users']):,}</code>"))

        phone_txt = "<i>🔒 Hidden by Privacy</i>" if intel.get("phone_hidden_by_admin") else (
            f"<code>{_esc(intel['phone_number'])}</code>" if intel.get("phone_number") else "<i>Hidden / Private</i>"
        )
        pref_rows.append(_tr("📱 Phone", phone_txt))
        if intel.get("lang_code"):
            pref_rows.append(_tr("🌐 Language", f"<code>{_esc(intel['lang_code'].upper())}</code>"))
        if intel.get("birthday"):
            pref_rows.append(_tr("🎂 Birthday", f"<code>{_esc(intel['birthday'])}</code>"))
        if intel.get("accent_color"):
            pref_rows.append(_tr("🎨 Name Color", _esc(intel["accent_color"])))
        if intel.get("profile_color"):
            pref_rows.append(_tr("🖼️ Profile Color", _esc(intel["profile_color"])))
        if intel.get("main_tab"):
            pref_rows.append(_tr("🗂️ Profile Tab", _esc(intel["main_tab"])))
        if intel.get("ttl_period"):
            pref_rows.append(_tr("⏱️ Auto-Delete", f"<code>{_esc(intel['ttl_period'])}</code>"))
        if intel.get("business_summary"):
            pref_rows.append(_tr("🏢 Business", _esc(intel["business_summary"])))
        if intel.get("bot_verif_desc"):
            pref_rows.append(_tr("🏛️ Verified By", _esc(intel["bot_verif_desc"])))
        if etype == "bot" and intel.get("bot_features"):
            pref_rows.append(_tr("⚙️ Bot Features", _esc(" · ".join(intel["bot_features"]))))
        if intel.get("privacy_flags"):
            pref_rows.append(_tr("🔒 Privacy Flags", _esc(" · ".join(intel["privacy_flags"]))))
    else:
        bl = int(intel.get("boost_level") or 0)
        ba = int(intel.get("boosts_applied") or 0)
        bu = int(intel.get("boosts_unrestrict") or 0)
        if bl or ba:
            b_txt = f"<code>Lvl {bl}</code> ({ba} boosts" + (f", unrestrict: {bu}" if bu else "") + ")"
            prof_rows.append(_tr("⚡ Boost Status", b_txt))
        if intel.get("linked_chat_id"):
            prof_rows.append(_tr("🔗 Linked Chat", f"<code>{intel['linked_chat_id']}</code>"))
        if intel.get("stargifts_count"):
            prof_rows.append(_tr("🎁 Star Gifts", f"<code>{intel['stargifts_count']}</code>"))
        if intel.get("requests_pending"):
            prof_rows.append(_tr("📬 Join Requests", f"<code>{intel['requests_pending']}</code>"))
        if intel.get("send_paid_stars"):
            prof_rows.append(_tr("💎 Paid Msg Fee", f"<code>{intel['send_paid_stars']} ★</code>"))
        if intel.get("stickerset"):
            ss = _esc(intel["stickerset"])
            prof_rows.append(_tr("🎭 Sticker Set", f'<a href="https://t.me/addstickers/{ss}">{ss}</a>'))
        if intel.get("emojiset"):
            es = _esc(intel["emojiset"])
            prof_rows.append(_tr("✨ Emoji Set", f'<a href="https://t.me/addemoji/{es}">{es}</a>'))

        if intel.get("accent_color"):
            pref_rows.append(_tr("🎨 Name Color", _esc(intel["accent_color"])))
        if intel.get("profile_color"):
            pref_rows.append(_tr("🖼️ Profile Color", _esc(intel["profile_color"])))
        if intel.get("chat_location"):
            pref_rows.append(_tr("📍 Location", _esc(intel["chat_location"])))
        if intel.get("ttl_period"):
            pref_rows.append(_tr("⏱️ Auto-Delete", f"<code>{_esc(intel['ttl_period'])}</code>"))
        if intel.get("main_tab"):
            pref_rows.append(_tr("🗂️ Profile Tab", _esc(intel["main_tab"])))
        if intel.get("flags"):
            pref_rows.append(_tr("🚩 Chat Flags", _esc(" · ".join(intel["flags"]))))

    tbl1 = f"<table bordered striped compact><caption>🪪 Identity &amp; Status</caption><tr><th>Field</th><th>Value</th></tr>{''.join(id_rows)}</table>"
    tbl2 = f"<table bordered striped compact><caption>🌍 Datacenter &amp; Timeline</caption><tr><th>Metric</th><th>Telemetry</th></tr>{''.join(net_rows)}</table>"
    cap3 = "⭐ Level, Economy &amp; Gifts" if etype in ("user", "bot") else "⚡ Boosts, Links &amp; Governance"
    cap4 = "🎨 Appearance &amp; Privacy" if etype in ("user", "bot") else "🎨 Appearance &amp; Moderation"
    tbl3 = (
        f"<table bordered striped compact><caption>{cap3}</caption><tr><th>Signal</th><th>Details</th></tr>{''.join(prof_rows)}</table>"
        if prof_rows else ""
    )
    tbl4 = (
        f"<table bordered striped compact><caption>{cap4}</caption><tr><th>Property</th><th>State</th></tr>{''.join(pref_rows)}</table>"
        if pref_rows else ""
    )

    extra_blocks = []
    if intel.get("bio"):
        extra_blocks.append(f"<blockquote><b>📝 Bio / Description:</b><br>{_esc(intel['bio'][:600])}</blockquote>")

    if new_changes:
        clean_new = [c for c in new_changes if c.get("field") not in ("Status Badges", "Profile Media")]
        if clean_new:
            chg_lines = "<br>".join(
                f"• <b>{_esc(c['field'])}</b>: <code>{_esc(c['old'] or '∅')}</code> ➔ <code>{_esc(c['new'] or '∅')}</code>"
                for c in clean_new
            )
            extra_blocks.append(f"<blockquote expandable><b>🔔 New Changes Detected Now:</b><br>{chg_lines}</blockquote>")
    elif history:
        clean_h = [
            h for h in history
            if h.get("field_name") not in ("Status Badges", "Profile Media")
            and h.get("old_value") not in ("Auto-Tracked", "Passive Sighting")
        ]
        if clean_h:
            h_lines = "<br>".join(
                f"• [{_short_ts(h.get('detected_at'))}] <b>{_esc(h['field_name'])}</b>: <code>{_esc(h.get('old_value') or '∅')}</code> ➔ <code>{_esc(h.get('new_value') or '∅')}</code>"
                for h in clean_h[:5]
            )
            extra_blocks.append(f"<blockquote expandable><b>🕰️ Recent History ({len(clean_h)} recorded):</b><br>{h_lines}</blockquote>")

    footer = f"<footer>🌌 @{_esc(bot_username)} · Galactic Intelligence Engine</footer>"
    return f"{header}{status_line}{tbl1}{tbl2}{tbl3}{tbl4}{''.join(extra_blocks)}{footer}"


def render_intel_fallback_html(intel: dict[str, Any], bot_username: str = "GalacticIntel_bot") -> str:
    """Clean classic Telegram HTML (safe for Inline Queries & non-Rich fallback)."""
    etype = intel.get("entity_type", "user")
    risk = intel.get("risk") or {"score": 60, "label": "Clean", "emoji": "✅"}
    if etype == "contact" and not intel.get("entity_id"):
        return (
            f"🌌 <b>Galactic Intel Bot</b>\n"
            f"📱 <b>Contact Intelligence</b>\n\n"
            f"┌ <b>Details</b>\n"
            f"├ 👤 <b>Name:</b> {_esc(intel.get('full_name'))}\n"
            f"├ 📱 <b>Mobile:</b> <code>{_esc(intel.get('formatted_phone') or intel.get('phone_number'))}</code>\n"
            f"├ 🌍 <b>Country:</b> {_esc(intel.get('country'))}\n"
            f"└ 🔗 <b>Dial Code:</b> <code>{_esc(intel.get('dial_code'))}</code>\n"
            f"<i>🌌 @{_esc(bot_username)}</i>"
        )

    un = f"@{_esc(intel['username'])}" if intel.get("username") else "<i>None</i>"
    lines = [
        f"🌌 <b>Galactic Intel Bot</b>",
        f"🪪 <b>{_esc(etype.title())} Intelligence</b> · {_esc(risk['emoji'])} <b>{risk['score']}/100 ({_esc(risk['label'])})</b>\n",
        f"┌ <b>Identity</b>",
        f"├ 🪪 <b>ID:</b> <code>{_esc(intel.get('entity_id'))}</code>",
        f"├ 👤 <b>Name:</b> {_esc(intel.get('full_name') or intel.get('title'))}",
        f"├ 🔗 <b>Username:</b> {un}",
        f"├ ✨ <b>Badges:</b> {_esc(' · '.join(intel.get('badges') or ['Standard']))}",
        f"└ 🖼️ <b>PFPs:</b> {int(intel.get('pfp_count') or 0)} available\n",
        f"┌ <b>DC &amp; Telemetry</b>",
        f"├ 🌍 <b>DC:</b> {_esc(intel.get('datacenter') or 'Unknown')}",
        f"├ 🗓️ <b>Created:</b> {_esc(intel.get('created_str') or 'Unknown')} ({_esc(intel.get('age_str') or '?')})",
    ]
    if intel.get("rating_level") is not None:
        lines.append(f"├ ⭐ <b>Level:</b> {intel['rating_level']} ({int(intel.get('rating_stars') or 0):,} ★)")
    elif intel.get("boost_level"):
        lines.append(f"├ ⚡ <b>Boost Level:</b> Lvl {intel['boost_level']} ({int(intel.get('boosts_applied') or 0)} boosts)")
    if intel.get("members_count"):
        lines.append(f"├ 👥 <b>Members:</b> {intel['members_count']:,}")
    if intel.get("last_seen"):
        lines.append(f"├ 👀 <b>Last Seen:</b> {_esc(intel['last_seen'])}")
    if intel.get("saved_music"):
        lines.append(f"├ 🎵 <b>Music:</b> {_esc(intel['saved_music'])}")
    if intel.get("bot_active_users"):
        lines.append(f"├ 📈 <b>Monthly Users:</b> {int(intel['bot_active_users']):,}")
    if intel.get("stargifts_count"):
        lines.append(f"├ 🎁 <b>Star Gifts:</b> {intel['stargifts_count']}")
    if intel.get("birthday"):
        lines.append(f"├ 🎂 <b>Birthday:</b> <code>{_esc(intel['birthday'])}</code>")
    sp_txt = f" ({intel['latency_ms']} ms)" if intel.get("latency_ms") is not None else ""
    lines.append(f"└ 🔎 <b>Source:</b> <i>{_esc(intel.get('source', 'Hybrid'))}{sp_txt}</i>")
    if intel.get("bio"):
        lines.append(f"\n📝 <b>Bio:</b> {_esc(intel['bio'][:300])}")
    lines.append(f"\n<i>🌌 @{_esc(bot_username)}</i>")
    return "\n".join(lines)


def render_intel_compact_html(intel: dict[str, Any], bot_username: str = "GalacticIntel_bot") -> str:
    risk = intel.get("risk") or {"score": 60, "label": "Clean", "emoji": "✅"}
    un = f"@{_esc(intel['username'])}" if intel.get("username") else "None"
    return (
        f"🌌 <b>Galactic ID Card</b>\n"
        f"🆔 <b>{_esc(intel.get('full_name') or intel.get('title'))}</b>\n"
        f"├ 🪪 <b>ID:</b> <code>{_esc(intel.get('entity_id') or intel.get('phone_number'))}</code>\n"
        f"├ 🔗 <b>Username:</b> {un}\n"
        f"├ 🌍 <b>DC:</b> {_esc(intel.get('datacenter') or 'N/A')}\n"
        f"├ 🗓️ <b>Created:</b> {_esc(intel.get('created_str') or 'N/A')}\n"
        f"└ 🛡️ <b>Trust:</b> {_esc(risk['emoji'])} {risk['score']}/100 ({_esc(risk['label'])})\n"
        f"<i>🌌 @{_esc(bot_username)}</i>"
    )


def render_compare_rich_html(cmp_data: dict[str, Any], bot_username: str = "GalacticIntel_bot") -> tuple[str, str]:
    a, b, s = cmp_data["a"], cmp_data["b"], cmp_data["summary"]
    def _lvl(x: dict[str, Any]) -> str:
        if x.get("rating_level") is not None:
            return f"⭐ Lvl {x['rating_level']}"
        if x.get("boost_level"):
            return f"⚡ Boost Lvl {x['boost_level']}"
        return "—"
    rows = "".join([
        f"<tr><td><b>Name</b></td><td>{_esc(a['full_name'])}</td><td>{_esc(b['full_name'])}</td></tr>",
        f"<tr><td><b>ID</b></td><td><code>{_esc(a.get('entity_id'))}</code></td><td><code>{_esc(b.get('entity_id'))}</code></td></tr>",
        f"<tr><td><b>Username</b></td><td>@{_esc(a.get('username') or 'none')}</td><td>@{_esc(b.get('username') or 'none')}</td></tr>",
        f"<tr><td><b>Type</b></td><td>{_esc(a.get('entity_type'))}</td><td>{_esc(b.get('entity_type'))}</td></tr>",
        f"<tr><td><b>DC</b></td><td>DC {_esc(a.get('dc_id') or '?')}</td><td>DC {_esc(b.get('dc_id') or '?')}</td></tr>",
        f"<tr><td><b>Age</b></td><td>{_esc(a.get('age_str') or '?')}</td><td>{_esc(b.get('age_str') or '?')}</td></tr>",
        f"<tr><td><b>Trust Score</b></td><td>{_esc(a['risk']['emoji'])} {a['risk']['score']}/100</td><td>{_esc(b['risk']['emoji'])} {b['risk']['score']}/100</td></tr>",
        f"<tr><td><b>Level</b></td><td>{_lvl(a)}</td><td>{_lvl(b)}</td></tr>",
        f"<tr><td><b>Gifts / PFPs</b></td><td>{a.get('stargifts_count', 0)} 🎁 · {a.get('pfp_count', 0)} 🖼️</td><td>{b.get('stargifts_count', 0)} 🎁 · {b.get('pfp_count', 0)} 🖼️</td></tr>",
    ])
    rich = (
        f"<h3>⚖️ Galactic Side-by-Side Comparison</h3>"
        f"<p>🌍 <b>Same DC:</b> {'✅ Yes' if s['same_dc'] else '❌ No'} · ⏳ <b>Age Gap:</b> {_esc(s['age_diff'])} · 🏆 <b>Higher Trust:</b> {_esc(s['safer'])}</p>"
        f"<table bordered striped compact><tr><th>Metric</th><th>Target A</th><th>Target B</th></tr>{rows}</table>"
        f"<footer>🌌 @{_esc(bot_username)} · Comparison Engine</footer>"
    )
    fallback = (
        f"⚖️ <b>Comparison</b>\n"
        f"• A: <b>{_esc(a['full_name'])}</b> (<code>{a.get('entity_id')}</code>, Trust {a['risk']['score']}/100)\n"
        f"• B: <b>{_esc(b['full_name'])}</b> (<code>{b.get('entity_id')}</code>, Trust {b['risk']['score']}/100)\n"
        f"• Same DC: {'Yes' if s['same_dc'] else 'No'} | Gap: {_esc(s['age_diff'])}"
    )
    return rich, fallback


def render_history_rich_html(
    title: str,
    eid: int | str,
    history: list[dict[str, Any]],
    bot_username: str = "GalacticIntel_bot",
    first_seen_ts: float | None = None,
    lookup_count: int = 1,
    current_username: str | None = None,
    is_watched: bool = False,
    pfp_timeline: list[dict[str, Any]] | None = None,
    archive_mentions: list[dict[str, Any]] | None = None,
    common_chats: list[dict[str, Any]] | None = None,
    collisions: list[dict[str, Any]] | None = None,
    focus: str = "all",
) -> tuple[str, str]:
    clean_hist = [
        h for h in history
        if h.get("field_name") not in ("Status Badges", "Profile Media")
        and h.get("old_value") not in ("Auto-Tracked", "Passive Sighting")
    ]
    name_events = [h for h in clean_hist if h.get("field_name") in ("Name", "full_name", "First Name")]
    user_events = [h for h in clean_hist if h.get("field_name") in ("Username", "username", "Extra Usernames")]
    other_events = [h for h in clean_hist if h not in name_events and h not in user_events]

    fs_unix = int(first_seen_ts) if first_seen_ts else int(datetime.now(timezone.utc).timestamp())
    watch_badge = "🟢 Active" if is_watched else "⚪ Off"
    summary_line = (
        f"<p>🆔 <code>{_esc(eid)}</code> · 👁️ Tracked: <code>{_short_ts(fs_unix)}</code>"
        f" · 🔎 Checks: <code>{lookup_count}</code> · 📡 {watch_badge}</p>"
    )

    arch_list = archive_mentions or []
    arch_names = [a for a in arch_list if "name" in str(a.get("field", "")).lower()]
    arch_handles = [a for a in arch_list if "handle" in str(a.get("field", "")).lower()]
    arch_other = [a for a in arch_list if a not in arch_names and a not in arch_handles]

    # 1. Unified SangMata+ Name History (merges live diffs + archive recoveries newest-first!)
    name_entries: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for h in name_events:
        ts = int(h.get("detected_at") or fs_unix)
        nv = (h.get("new_value") or "").strip()
        ov = (h.get("old_value") or "").strip()
        if nv and nv.lower() not in seen_names:
            seen_names.add(nv.lower())
            name_entries.append({"ts": ts, "text": f"{_esc(ov or '∅')} ➔ <b>{_esc(nv)}</b>", "plain": nv, "src": "Live Diff"})
        if ov and ov.lower() not in seen_names:
            seen_names.add(ov.lower())
            name_entries.append({"ts": max(1, ts - 1), "text": f"<b>{_esc(ov)}</b>", "plain": ov, "src": "Previous"})
    for a in arch_names:
        val = (a.get("value") or "").strip()
        if not val or val.startswith("@"):
            continue
        if val.lower() not in seen_names:
            seen_names.add(val.lower())
            ts = int(a.get("date") or fs_unix)
            src = a.get("chat") or "Archive"
            name_entries.append({"ts": ts, "text": f"<b>{_esc(val)}</b> <i>({_esc(src)})</i>", "plain": val, "src": src})
    name_entries.sort(key=lambda x: x["ts"], reverse=True)
    if title and title.strip().lower() not in seen_names:
        name_entries.insert(0, {"ts": fs_unix, "text": f"<b>{_esc(title)}</b> <i>(Current)</i>", "plain": title, "src": "Current"})

    name_rows = [
        f'<tr><td><code>#{idx}</code></td><td><code>{_short_ts(it["ts"])}</code></td><td>{it["text"]}</td></tr>'
        for idx, it in enumerate(name_entries[:15], 1)
    ]
    tbl_names = f"<table bordered striped compact><caption>🪪 Name History ({len(name_entries)})</caption><tr><th>#</th><th>Date (UTC)</th><th>Name</th></tr>{''.join(name_rows)}</table>"

    # 2. Unified SangMata+ Username History (merges live diffs + archive handles newest-first!)
    un_entries: list[dict[str, Any]] = []
    seen_uns: set[str] = set()
    for h in user_events:
        ts = int(h.get("detected_at") or fs_unix)
        ov_raw = str(h.get("old_value") or "").strip().lstrip("@")
        nv_raw = str(h.get("new_value") or "").strip().lstrip("@")
        ov_d = f"@{_esc(ov_raw)}" if ov_raw and ov_raw.lower() != "none" else "<i>(empty)</i>"
        nv_d = f"@{_esc(nv_raw)}" if nv_raw and nv_raw.lower() != "none" else "<i>(empty)</i>"
        sig_key = f"{ov_raw.lower()}->{nv_raw.lower()}"
        if sig_key not in seen_uns:
            seen_uns.add(sig_key)
            un_entries.append({"ts": ts, "text": f"{ov_d} ➔ <b>{nv_d}</b>", "plain": nv_d})
        if ov_raw and ov_raw.lower() not in ("none", "(empty)", "") and ov_raw.lower() not in seen_uns:
            seen_uns.add(ov_raw.lower())
    for a in arch_handles:
        uh = str(a.get("value") or "").strip().lstrip("@")
        if uh and uh.lower() not in seen_uns:
            seen_uns.add(uh.lower())
            ts = int(a.get("date") or fs_unix)
            src = a.get("chat") or "Archive"
            un_entries.append({"ts": ts, "text": f"<b>@{_esc(uh)}</b> <i>({_esc(src)})</i>", "plain": f"@{uh}"})
    un_entries.sort(key=lambda x: x["ts"], reverse=True)
    cur_un_clean = (current_username or "").strip().lstrip("@")
    cur_tag = f"@{_esc(cur_un_clean)}" if cur_un_clean else "<i>(No Username)</i>"
    already_cur = bool(
        cur_un_clean
        and any(cur_un_clean.lower() == str(x["plain"]).strip().lstrip("@").lower() for x in un_entries)
    )
    if not already_cur:
        un_entries.insert(0, {"ts": fs_unix, "text": f"<b>{cur_tag}</b> <i>(Current)</i>", "plain": f"@{cur_un_clean}" if cur_un_clean else "(empty)"})

    un_rows = [
        f'<tr><td><code>#{idx}</code></td><td><code>{_short_ts(it["ts"])}</code></td><td>{it["text"]}</td></tr>'
        for idx, it in enumerate(un_entries[:15], 1)
    ]
    tbl_un = f"<table bordered striped compact><caption>🔗 Username History ({len(un_entries)})</caption><tr><th>#</th><th>Date (UTC)</th><th>Username</th></tr>{''.join(un_rows)}</table>"

    # 3. Real Bio / PFP Photo / Phone Changes Only (no noisy metadata diffs!)
    extra_block = ""
    if other_events and focus == "all":
        ex_rows = "".join(
            f'<tr><td><code>{_short_ts(h.get("detected_at"))}</code></td>'
            f'<td><b>{_esc(h["field_name"])}</b></td>'
            f'<td>{_esc(h.get("old_value") or "∅")} ➔ <b>{_esc(h.get("new_value") or "∅")}</b></td></tr>'
            for h in other_events[:8]
        )
        extra_block = f"<table bordered striped compact><caption>📝 Bio, Phone &amp; Photo Edits ({len(other_events)})</caption><tr><th>Date (UTC)</th><th>Field</th><th>Transition</th></tr>{ex_rows}</table>"

    # 4. Historical Profile Photo Upload Dates (Direct Telegram metadata, zero quota!)
    pfp_block = ""
    if pfp_timeline and focus == "all":
        p_rows = "".join(
            f'<tr><td><code>#{p["index"]}</code></td><td><code>{_short_ts(p["date"])}</code></td>'
            f'<td>{"🎬 Video PFP" if p.get("is_video") else "🖼️ Profile Photo"}</td></tr>'
            for p in pfp_timeline[:8]
        )
        pfp_block = f"<table bordered striped compact><caption>🖼️ PFP Upload Timeline ({len(pfp_timeline)})</caption><tr><th>#</th><th>Date (UTC)</th><th>Media</th></tr>{p_rows}</table>"

    # 5. Other Archive Hits (non-name/non-handle if any)
    arch_block = ""
    if arch_other and focus == "all":
        a_rows = "".join(
            f'<tr><td><code>{_esc(a.get("field"))}</code></td><td><b>{_esc(a.get("value"))}</b></td>'
            f'<td>{_esc(a.get("chat") or "Archive")}<br><small>{_short_ts(a.get("date"))}</small></td></tr>'
            for a in arch_other[:6]
        )
        arch_block = f"<table bordered striped compact><caption>📜 Extra Archive Hits ({len(arch_other)})</caption><tr><th>Type</th><th>Value</th><th>Source</th></tr>{a_rows}</table>"

    # 6. Cross-Account Impostor / Reclaimed Handle Collision Radar
    col_block = ""
    if collisions:
        c_rows = "".join(
            f'<tr><td>{_esc(c.get("kind"))}</td><td><code>{c.get("other_id")}</code></td><td><code>{_short_ts(c.get("at"))}</code></td></tr>'
            for c in collisions[:5]
        )
        col_block = f"<table bordered striped compact><caption>🚨 Alias &amp; Handle Collision Radar ({len(collisions)})</caption><tr><th>Signal</th><th>Other ID</th><th>Seen</th></tr>{c_rows}</table>"

    # 7. Common Chats (/allhistory SangMata cross-chat context)
    common_block = ""
    if common_chats:
        cm_rows = "".join(
            f'<tr><td>{_esc(c.get("title"))}</td><td><code>{c.get("chat_id")}</code></td><td>{("@" + _esc(c["username"])) if c.get("username") else "<i>Private</i>"}</td></tr>'
            for c in common_chats[:10]
        )
        common_block = f"<table bordered striped compact><caption>🤝 Common Groups ({len(common_chats)})</caption><tr><th>Group</th><th>Chat ID</th><th>Handle</th></tr>{cm_rows}</table>"

    main_tables = f"{tbl_names}" if focus == "name" else (f"{tbl_un}" if focus == "username" else f"{tbl_names}{tbl_un}")
    tip = (
        ""
        if (clean_hist or arch_list)
        else "<p><i>⚡ Real-time MTProto stream is monitoring every future Name, @Username, Bio &amp; PFP edit in &lt;1s (zero quota).</i></p>"
    )
    rich = (
        f"<h3>🕰️ SangMata+ History · {_esc(title)}</h3>"
        f"{summary_line}{main_tables}{extra_block}{col_block}{pfp_block}{arch_block}{common_block}{tip}"
        f"<footer>🌌 @{_esc(bot_username)} · Real-Time Zero-Quota Change Tracker</footer>"
    )

    fb_lines = [
        f"🕰️ <b>SangMata+ History · {_esc(title)}</b> (<code>{_esc(eid)}</code>)",
        f"👁️ Tracked: <code>{_short_ts(fs_unix)}</code> · Checks: <code>{lookup_count}</code> · Watch: {watch_badge}\n",
    ]
    if focus in ("all", "name"):
        fb_lines.append(f"<b>🪪 Names ({len(name_entries)})</b>")
        for idx, it in enumerate(name_entries[:8], 1):
            fb_lines.append(f"{idx}. [<code>{_short_ts(it['ts'])}</code>] {_esc(it['plain'])}")
    if focus in ("all", "username"):
        fb_lines.append(f"\n<b>🔗 Usernames ({len(un_entries)})</b>")
        for idx, it in enumerate(un_entries[:8], 1):
            fb_lines.append(f"{idx}. [<code>{_short_ts(it['ts'])}</code>] {_esc(it['plain'])}")
    if other_events and focus == "all":
        fb_lines.append(f"\n<b>📝 Bio &amp; Photo Edits ({len(other_events)})</b>")
        for h in other_events[:5]:
            fb_lines.append(f"• {_esc(h['field_name'])}: {_esc(h.get('old_value') or '∅')} ➔ <b>{_esc(h.get('new_value') or '∅')}</b>")
    if collisions:
        fb_lines.append(f"\n<b>🚨 Collisions ({len(collisions)}):</b> " + ", ".join(f"{_esc(c['kind'])} ({c['other_id']})" for c in collisions[:3]))
    if pfp_timeline and focus == "all":
        fb_lines.append(f"\n<b>🖼️ PFP Upload Timeline ({len(pfp_timeline)})</b>")
        for p in pfp_timeline[:5]:
            fb_lines.append(f"• #{p['index']} — <code>{_short_ts(p['date'])}</code> ({'🎬 Video' if p.get('is_video') else '🖼️ Photo'})")
    if common_chats:
        fb_lines.append(f"\n<b>🤝 Common Groups ({len(common_chats)}):</b> " + ", ".join(_esc(c["title"]) for c in common_chats[:5]))
    return rich, "\n".join(fb_lines)


def render_batch_rich_html(batch_res: dict[str, Any], bot_username: str = "GalacticIntel_bot") -> tuple[str, str, dict[str, Any]]:
    items = batch_res.get("items") or []
    ok_ids = [str(x["entity_id"]) for x in items if x.get("ok") and x.get("entity_id") is not None]
    rows = []
    fb_lines = [f"🪪 <b>Batch ID &amp; Intel Resolver</b> ({len(ok_ids)}/{len(items)} resolved · ⚡ {batch_res.get('latency_ms', 0)} ms)"]
    btn_buf: list[dict[str, Any]] = []
    kb_rows: list[list[dict[str, Any]]] = []
    for idx, it in enumerate(items, 1):
        if not it.get("ok"):
            rows.append(f"<tr><td><code>{idx}</code></td><td><code>{_esc(it.get('query'))}</code></td><td>—</td><td>❌ {_esc(it.get('error'))}</td><td>—</td></tr>")
            fb_lines.append(f"├ #{idx} <code>{_esc(it.get('query'))}</code> — ❌ {_esc(it.get('error'))}")
            continue
        eid = it["entity_id"]
        un_s = f"@{_esc(it['username'])}" if it.get("username") else "<i>Private</i>"
        dc_s = f"DC {it['dc_id']}" if it.get("dc_id") else "—"
        rk = it.get("risk") or {}
        rows.append(
            f"<tr><td><code>{idx}</code></td><td><b>{_esc(it['full_name'])}</b><br>{un_s}</td>"
            f"<td><code>{eid}</code></td><td>{_esc(it['entity_type'])} · {dc_s}</td><td>{_esc(rk.get('emoji', '✅'))} {rk.get('score', 60)}</td></tr>"
        )
        fb_lines.append(f"├ #{idx} <b>{_esc(it['full_name'])}</b> ({un_s}) ➔ <code>{eid}</code> [{dc_s}]")
        btn_buf.append({"text": f"🔍 #{idx} · {str(it['full_name'])[:16]}", "callback_data": f"batlook:{eid}"[:64]})
        if len(btn_buf) == 2:
            kb_rows.append(btn_buf)
            btn_buf = []
    if btn_buf:
        kb_rows.append(btn_buf)
    if ok_ids:
        kb_rows.insert(0, [{"text": f"📋 Copy All IDs ({len(ok_ids)})", "copy_text": {"text": "\n".join(ok_ids)}, "style": "success"}])

    rich = (
        f"<h3>🪪 Galactic Batch ID &amp; Intel Resolver</h3>"
        f"<p>⚡ Resolved <code>{len(ok_ids)}/{len(items)}</code> targets in <code>{batch_res.get('latency_ms', 0)} ms</code> (Free Unlimited Mode)</p>"
        f"<table bordered striped compact><tr><th>#</th><th>Entity</th><th>Permanent ID</th><th>Type / DC</th><th>Trust</th></tr>{''.join(rows)}</table>"
        f"<footer>🌌 @{_esc(bot_username)} · Batch ID &amp; OSINT Engine</footer>"
    )
    return rich, "\n".join(fb_lines), {"inline_keyboard": kb_rows}


def render_risk_rich_html(intel: dict[str, Any], bot_username: str = "GalacticIntel_bot") -> tuple[str, str]:
    risk = intel["risk"]
    rows = "".join(
        f"<tr><td>{idx + 1}</td><td>{_esc(sig)}</td></tr>"
        for idx, sig in enumerate(risk.get("signals") or ["Standard baseline account signals"])
    )
    rich = (
        f"<h3>🛡️ Galactic Risk Radar · {_esc(intel.get('full_name'))}</h3>"
        f"<p>{_esc(risk['emoji'])} <b>Score:</b> <code>{risk['score']}/100</code> — <b>{_esc(risk['label'])}</b></p>"
        f"<table bordered striped compact><tr><th>#</th><th>Detected Signal</th></tr>{rows}</table>"
        f"<footer>🌌 @{_esc(bot_username)} · Trust Analyzer</footer>"
    )
    fb = f"🛡️ <b>Risk Radar: {_esc(intel.get('full_name'))}</b>\nScore: {risk['emoji']} <b>{risk['score']}/100 ({_esc(risk['label'])})</b>\n" + "\n".join(f"• {_esc(s)}" for s in risk.get("signals", []))
    return rich, fb


def render_geo_rich_html(lat: float, lon: float, title: str = "", bot_username: str = "GalacticIntel_bot") -> tuple[str, str, dict[str, Any]]:
    gmaps = f"https://maps.google.com/?q={lat},{lon}"
    osm = f"https://www.openstreetmap.org/?mlat={lat}&mlon={lon}#map=15/{lat}/{lon}"
    title_block = _tr("📍 Place", _esc(title)) if title else ""
    rich = (
        f"<h3>📍 Galactic Geo Intelligence</h3>"
        f'<tg-map lat="{lat}" long="{lon}" zoom="14"/>'
        f"<table bordered striped compact><tr><th>Coordinate</th><th>Value</th></tr>"
        f"{title_block}{_tr('🌐 Latitude', f'<code>{lat:.6f}</code>')}{_tr('🌐 Longitude', f'<code>{lon:.6f}</code>')}</table>"
        f"<footer>🌌 @{_esc(bot_username)} · Geo Tracker</footer>"
    )
    fb = f"📍 <b>Geo Coordinates</b>\nLat: <code>{lat:.6f}</code>\nLon: <code>{lon:.6f}</code>"
    markup = {
        "inline_keyboard": [[
            {"text": "🗺️ Google Maps", "url": gmaps, "style": "primary"},
            {"text": "🌍 OpenStreetMap", "url": osm, "style": "success"},
            {"text": "📋 Copy Coords", "copy_text": {"text": f"{lat:.6f}, {lon:.6f}"}},
        ]]
    }
    return rich, fb, markup


def render_ownership_rich_html(
    own_data: dict[str, Any],
    filter_key: str = "all",
    page: int = 0,
    per_page: int = 6,
    bot_username: str = "GalacticIntel_bot",
    public_url: str = "",
    has_user_vault: bool = False,
) -> tuple[str, str, dict[str, Any]]:
    s = own_data.get("summary") or {}
    buckets = {
        "left": own_data.get("left_owned") or [],
        "inact": own_data.get("inactive_owned") or [],
        "pub": own_data.get("public_owned") or [],
        "priv": own_data.get("private_owned") or [],
        "admin": own_data.get("admined") or [],
        "all": own_data.get("items") or [],
    }
    labels = {
        "left": "👻 Left Owned (Existing Only)",
        "inact": "🗃️ Inactive Owned",
        "pub": "🌐 Public Owned",
        "priv": "🔒 Private Owned",
        "admin": "🛡️ Admined Chats",
        "all": "👑 All Owned & Admined",
    }
    active_list = buckets.get(filter_key, buckets["all"])
    total_items = len(active_list)
    total_pages = max(1, (total_items + per_page - 1) // per_page)
    cur_page = max(0, min(page, total_pages - 1))
    page_slice = active_list[cur_page * per_page : (cur_page + 1) * per_page]

    dead_filtered = int(own_data.get("filtered_dead_count") or 0)
    dead_note = f" · 🧹 {dead_filtered} non-existent/empty hidden" if dead_filtered else ""

    sum_rows = (
        f"<tr><td>🌐 <b>Public Owned</b></td><td><code>{s.get('public_owned', 0)}</code> (Public Slots Used: <code>{s.get('public_slots_used', 0)}</code>)</td></tr>"
        f"<tr><td>🔒 <b>Private Owned</b></td><td><code>{s.get('private_owned', 0)}</code></td></tr>"
        f"<tr><td>🗃️ <b>Inactive Owned</b></td><td><code>{s.get('inactive_owned', 0)}</code> (Pub: <code>{s.get('inactive_owned_public', 0)}</code> · Priv: <code>{s.get('inactive_owned_private', 0)}</code>)</td></tr>"
        f"<tr><td>👻 <b>Left Owned</b></td><td><code>{s.get('left_owned', 0)}</code> (Pub: <code>{s.get('left_owned_public', 0)}</code> · Priv: <code>{s.get('left_owned_private', 0)}</code>)</td></tr>"
        f"<tr><td>🛡️ <b>Admined Chats</b></td><td><code>{s.get('admined', 0)}</code> (Active: <code>{s.get('admined_active', 0)}</code> · Inact: <code>{s.get('admined_inactive', 0)}</code> · Left: <code>{s.get('admined_left', 0)}</code>)</td></tr>"
    )
    summary_tbl = f"<table bordered striped compact><caption>📊 Account Ownership Breakdown · ⚡ {own_data.get('latency_ms', 0)} ms{dead_note}</caption><tr><th>Category</th><th>Count</th></tr>{sum_rows}</table>"

    item_rows = []
    for idx, ch in enumerate(page_slice, cur_page * per_page + 1):
        title_e = _esc(ch.get("title") or "Untitled")
        cid = ch.get("chat_id")
        raw_id = ch.get("raw_id")
        un = ch.get("username")
        if un:
            link_html = f'<a href="https://t.me/{_esc(un)}"><b>{title_e}</b></a><br><code>@{_esc(un)}</code> · <code>{cid}</code>'
        elif ch.get("status") == "left":
            # Avoid broken t.me/c/ link for left private channels (Telegram shows "channel doesn't exist" before rejoining!)
            link_html = f'<b>{title_e}</b><br><code>{cid}</code> · <i>Tap 🚪 Rejoin below</i>'
        else:
            link_html = f'<a href="https://t.me/c/{raw_id}/1"><b>{title_e}</b></a><br><code>{cid}</code>'

        st_badge = "👻 Left" if ch["status"] == "left" else ("🗃️ Inactive" if ch["status"] == "inactive" else "🟢 Active")
        vis_badge = "🌐 Pub" if ch["visibility"] == "public" else "🔒 Priv"
        kind_ico = "📢" if ch["kind"] == "channel" else ("📬" if ch["kind"] == "forum" else "👥")
        role_txt = "👑 Owner" if ch["role"] == "creator" else ("🛡️ " + _esc(", ".join(ch.get("rights") or ["Admin"])))
        mem_txt = f"<code>{int(ch.get('members_count') or 0):,}</code>" if ch.get("members_count") else "—"
        item_rows.append(
            f"<tr><td><code>{idx}</code></td><td>{kind_ico} {link_html}</td>"
            f"<td>{st_badge}<br>{vis_badge}</td><td>{mem_txt}</td><td>{role_txt}<br><small>{_esc(ch.get('created_str', '—'))}</small></td></tr>"
        )

    if item_rows:
        items_tbl = (
            f"<table bordered striped compact><caption>{_esc(labels.get(filter_key, 'All'))} · Page {cur_page + 1}/{total_pages} ({total_items} items)</caption>"
            f"<tr><th>#</th><th>Chat &amp; Handle / ID</th><th>State</th><th>Members</th><th>Role &amp; Created</th></tr>{''.join(item_rows)}</table>"
        )
    else:
        items_tbl = f"<p>⬜ No chats in <b>{_esc(labels.get(filter_key, filter_key))}</b>. Tap <b>👻 Takeout Left Scan</b> below to uncover archived left channels!</p>"

    takeout_note = (
        "<p><i>✅ Deep Takeout Left-Channel Archive merged &amp; non-existent chats filtered! Tap any channel button below to <b>🚪 Rejoin</b> or <b>🔍 Inspect</b>.</i></p>"
        if own_data.get("takeout_scanned")
        else "<p><i>💡 Left &amp; Inactive are separated. Tap any item button below to <b>🚪 Rejoin</b> or <b>🔍 Inspect</b>, or run <b>👻 Takeout Left Scan</b> for deep left history.</i></p>"
    )
    rich = (
        f"<h3>👑 Galactic What I Own &amp; Left-Channel Vault</h3>"
        f"{summary_tbl}{items_tbl}{takeout_note}"
        f"<footer>🌌 @{_esc(bot_username)} · Ownership Intelligence</footer>"
    )

    fb_lines = [
        f"👑 <b>Galactic Ownership Vault — {_esc(labels.get(filter_key, 'All'))}</b>",
        f"🌐 Pub: <b>{s.get('public_owned', 0)}</b> | 🔒 Priv: <b>{s.get('private_owned', 0)}</b> | 🗃️ Inact: <b>{s.get('inactive_owned', 0)}</b> | 👻 Left: <b>{s.get('left_owned', 0)}</b> | 🛡️ Adm: <b>{s.get('admined', 0)}</b>\n",
    ]
    for idx, ch in enumerate(page_slice, cur_page * per_page + 1):
        tag = f"@{ch['username']}" if ch.get("username") else f"<code>{ch['chat_id']}</code>"
        fb_lines.append(f"{idx}. <b>{_esc(ch['title'])}</b> [{ch['status']}/{ch['visibility']}] — {tag}")
    fallback = "\n".join(fb_lines)

    def _short(txt: str, mx: int = 18) -> str:
        t = (txt or "Chat").strip()
        return t if len(t) <= mx else (t[: mx - 1] + "…")

    kb_rows: list[list[dict[str, Any]]] = [
        [
            {"text": f"👻 Left ({s.get('left_owned', 0)})", "callback_data": "wo:left:0", "style": "danger" if filter_key == "left" else "primary"},
            {"text": f"🗃️ Inact ({s.get('inactive_owned', 0)})", "callback_data": "wo:inact:0", "style": "success" if filter_key == "inact" else "primary"},
            {"text": f"🌐 Pub ({s.get('public_owned', 0)})", "callback_data": "wo:pub:0", "style": "success" if filter_key == "pub" else "primary"},
        ],
        [
            {"text": f"🔒 Priv ({s.get('private_owned', 0)})", "callback_data": "wo:priv:0", "style": "success" if filter_key == "priv" else "primary"},
            {"text": f"🛡️ Adm ({s.get('admined', 0)})", "callback_data": "wo:admin:0", "style": "success" if filter_key == "admin" else "primary"},
            {"text": f"📋 All ({s.get('total', 0)})", "callback_data": "wo:all:0", "style": "success" if filter_key == "all" else "primary"},
        ],
    ]

    # Proper inline action buttons for Left Owned (🚪 Rejoin + 🔍 Inspect) & Owned/Inactive/Admined chats
    pair_buf: list[dict[str, Any]] = []
    for idx, ch in enumerate(page_slice, cur_page * per_page + 1):
        cid = ch.get("chat_id")
        st_lbl = _short(ch.get("title") or str(cid), 17)
        if ch.get("status") == "left":
            if pair_buf:
                kb_rows.append(pair_buf)
                pair_buf = []
            kb_rows.append([
                {"text": f"🚪 Rejoin #{idx} · {st_lbl}", "callback_data": f"worejoin:{cid}:{filter_key}:{cur_page}"[:64], "style": "success"},
                {"text": f"🔍 #{idx}", "callback_data": f"wolook:{cid}"[:64], "style": "primary"},
            ])
        else:
            ico = "🗃️" if ch.get("status") == "inactive" else ("🛡️" if ch.get("role") == "admin" else "👑")
            pair_buf.append({"text": f"{ico} #{idx} · {_short(ch.get('title') or str(cid), 15)}", "callback_data": f"wolook:{cid}"[:64]})
            if len(pair_buf) == 2:
                kb_rows.append(pair_buf)
                pair_buf = []
    if pair_buf:
        kb_rows.append(pair_buf)

    if total_pages > 1:
        nav_row: list[dict[str, Any]] = []
        if cur_page > 0:
            nav_row.append({"text": "◀️ Prev", "callback_data": f"wo:{filter_key}:{cur_page - 1}"})
        nav_row.append({"text": f"📄 Page {cur_page + 1}/{total_pages}", "callback_data": "wonop"})
        if cur_page + 1 < total_pages:
            nav_row.append({"text": "Next ▶️", "callback_data": f"wo:{filter_key}:{cur_page + 1}"})
        kb_rows.append(nav_row)

    act_row: list[dict[str, Any]] = [
        {"text": "👻 Takeout Left Scan", "callback_data": "wotk", "style": "danger"},
        {"text": "🔄 Rescan", "callback_data": f"woref:{filter_key}", "style": "success"},
    ]
    if public_url:
        act_row.append({"text": "🏰 Empire App", "web_app": {"url": f"{public_url}?tab=empire"}, "style": "primary"})
    kb_rows.append(act_row)
    if has_user_vault:
        kb_rows.append([
            {"text": "🗑️ Remove String", "callback_data": "vaultdel:soft"},
            {"text": "💥 Log Out & Delete String", "callback_data": "vaultdel:hard", "style": "danger"},
        ])

    return rich, fallback, {"inline_keyboard": kb_rows}


def render_vault_manager_rich_html(
    uid: int,
    user_vault: dict[str, Any] | None = None,
    is_owner: bool = False,
    owner_disabled: bool = False,
    all_vaults: list[dict[str, Any]] | None = None,
    public_url: str = "",
    bot_username: str = "GalacticIntel_bot",
) -> tuple[str, str, dict[str, Any]]:
    rows: list[str] = []
    kb_rows: list[list[dict[str, Any]]] = []

    if public_url:
        kb_rows.append([{"text": "🔑 Generate / Manage String (Studio)", "web_app": {"url": f"{public_url}?tab=empire"}, "style": "primary"}])

    if user_vault:
        un_s = f"@{_esc(user_vault['account_username'])}" if user_vault.get("account_username") else "<i>No username</i>"
        rows.extend([
            _tr("🔐 Personal Vault", "🟢 Connected (Encrypted)"),
            _tr("👤 Account", f"<b>{_esc(user_vault.get('account_name') or 'User')}</b> ({un_s})"),
            _tr("🪪 Account ID", f"<code>{user_vault.get('account_id')}</code>"),
            _tr("🕒 Connected", f"<code>{_short_ts(user_vault.get('created_at'))}</code>"),
        ])
        kb_rows.append([
            {"text": "👑 Scan What I Own", "callback_data": "wo:all:0", "style": "success"},
            {"text": "👻 Left Owned", "callback_data": "wo:left:0", "style": "primary"},
        ])
        kb_rows.append([
            {"text": "🗑️ Remove String (Unlink)", "callback_data": "vaultdel:soft"},
            {"text": "💥 Log Out & Delete", "callback_data": "vaultdel:hard", "style": "danger"},
        ])
    else:
        rows.extend([
            _tr("🔐 Personal Vault", "⚪ Not Linked"),
            _tr("📱 Generate String", "Tap <b>Generate / Manage String</b> above (Phone + OTP inside secure WebApp)"),
            _tr("📋 Link Existing", "Or run <code>/link &lt;pyrogram_string&gt;</code> (your message auto-deletes!)"),
            _tr("🗑️ Full Removal", "Unlink or permanently log out anytime in 1 tap"),
        ])

    owner_tbl = ""
    if is_owner:
        st_lbl = "🔴 Left / Disabled by Owner" if owner_disabled else "🟢 Active Primary Bot Vault"
        v_list = all_vaults or []
        own_rows = [_tr("👑 Owner Primary String", st_lbl), _tr("👥 Linked User Vaults", f"<code>{len(v_list)}</code> accounts")]
        for idx, v in enumerate(v_list[:8], 1):
            vu = f"@{_esc(v['account_username'])}" if v.get("account_username") else f"ID {v.get('account_id')}"
            own_rows.append(_tr(f"#{idx} User {v['user_id']}", f"<b>{_esc(v.get('account_name') or 'User')}</b> ({vu})"))
            kb_rows.append([
                {"text": f"🗑️ Delete User #{idx} String", "callback_data": f"vaultkick:{v['user_id']}"[:64]},
                {"text": f"💥 LogOut #{idx}", "callback_data": f"vaultnuke:{v['user_id']}"[:64], "style": "danger"},
            ])
        owner_tbl = f"<table bordered striped compact><caption>👑 Owner Bot String Controls</caption><tr><th>Control</th><th>Status</th></tr>{''.join(own_rows)}</table>"
        if owner_disabled:
            kb_rows.append([{"text": "🔄 Re-Enable Owner Bot String", "callback_data": "vaultown:enable", "style": "success"}])
        else:
            kb_rows.append([
                {"text": "🛑 Leave / Disable Owner String", "callback_data": "vaultown:disable"},
                {"text": "💥 Log Out Owner String", "callback_data": "vaultown:logout", "style": "danger"},
            ])

    rich = (
        f"<h3>🔑 String Session &amp; Vault Manager</h3>"
        f"<p>Generate a Pyrogram String Session safely or connect an existing string to unlock <b>👻 Left Owned</b>, <b>Takeout Scan</b> &amp; <b>Rejoin</b> for your account (<code>{uid}</code>).</p>"
        f"<table bordered striped compact><caption>🔐 Your Vault Status</caption><tr><th>Setting</th><th>State</th></tr>{''.join(rows)}</table>"
        f"{owner_tbl}"
        f"<footer>🌌 @{_esc(bot_username)} · Encrypted String Vault</footer>"
    )
    fb = (
        f"🔑 <b>String Session &amp; Vault Manager</b>\n"
        f"Status: {'🟢 Connected' if user_vault else '⚪ Not Connected'}\n"
        f"Use <b>Studio</b> WebApp to generate/connect a string, or <code>/link &lt;string&gt;</code> / <code>/disconnect_vault</code>."
    )
    return rich, fb, {"inline_keyboard": kb_rows}
