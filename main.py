import asyncio
import hmac
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from app.auth import verify_init_data
from app.bot_api import BotApiClient
from app.config import Settings, load_settings
from app.db import Database
from app.handlers import BotRouter
from app.intel import IntelligenceService
from app.mtproto import MtprotoBridge
from app.renderers import _esc

WEB_DIR = Path(__file__).parent / "web"
ASSETS_DIR = (WEB_DIR / "assets").resolve()

settings: Settings = load_settings()
db = Database(database_url=settings.database_url)
bot_api = BotApiClient(settings.bot_token)
mtproto = MtprotoBridge(settings.api_id, settings.api_hash, settings.session_string, cache_ttl=min(20, settings.cache_ttl_sec))
intel_service = IntelligenceService(bot_api, mtproto, db, owner_id=settings.owner_id)
router: BotRouter | None = None


async def _notify_watchers_if_changed(eid: int, changes: list[dict[str, Any]], label_name: str = "") -> None:
    if not changes:
        return
    try:
        if not await db.is_watched(entity_id=eid):
            return
        peers = await db.list_watched_peers(limit=30)
        targets = [p for p in peers if p.get("entity_id") == eid and p.get("notify")]
        if not targets:
            return
        title_s = _esc(label_name or targets[0].get("full_name") or str(eid))
        chg_rows = "".join(
            f"<tr><td><b>{_esc(c['field'])}</b></td><td>{_esc(c['old'] or '∅')} ➔ <b>{_esc(c['new'] or '∅')}</b></td></tr>"
            for c in changes
        )
        rich = f"<h3>🔔 Live Update Detected · {title_s}</h3><p>🆔 <code>{eid}</code></p><table bordered striped compact><tr><th>Field</th><th>Change</th></tr>{chg_rows}</table>"
        fb = f"🔔 <b>Live Change Detected: {title_s}</b> (<code>{eid}</code>)\n" + "\n".join(
            f"• <b>{_esc(c['field'])}</b>: {_esc(c['old'] or '∅')} ➔ <b>{_esc(c['new'] or '∅')}</b>"
            for c in changes
        )
        for wp in targets:
            await bot_api.send_rich_message(wp["watcher_id"], rich, fb)
    except Exception as e:
        print(f"[LiveWatcher] alert err: {e}")


async def _on_mtproto_peer_obs(eid: int, etype: str, full_name: str, username: str) -> None:
    changes = await db.record_passive_observation(eid, etype, full_name, username)
    if changes:
        mtproto.invalidate_peer(eid)
        await _notify_watchers_if_changed(eid, changes, full_name)


async def _on_mtproto_batch_obs(peers: list[tuple[Any, ...]]) -> None:
    try:
        changed_list = await db.sync_passive_batch(peers)
        for eid, changes in changed_list:
            mtproto.invalidate_peer(eid)
            await _notify_watchers_if_changed(eid, changes)
        if changed_list:
            print(f"[WarmupDiff] Caught {len(changed_list)} offline peer changes!")
    except Exception as e:
        print(f"[WarmupDiff] error: {e}")


async def _save_left_cache(rows: list[dict[str, Any]]) -> None:
    await db.set_setting("OWNER_TAKEOUT_LEFT_CACHE", json.dumps(rows, ensure_ascii=False))


async def _load_left_cache() -> list[dict[str, Any]]:
    raw_val = (await db.get_settings()).get("OWNER_TAKEOUT_LEFT_CACHE", "")
    if not raw_val:
        return []
    try:
        parsed = json.loads(raw_val)
        return parsed if isinstance(parsed, list) else []
    except Exception:
        return []


@asynccontextmanager
async def lifespan(app: FastAPI):
    global router
    await db.init()
    db.set_vault_secret(f"{settings.bot_token}:{settings.webhook_secret}")
    mtproto.owner_disabled = (await db.get_settings()).get("OWNER_VAULT_DISABLED", "false") == "true"
    mtproto.set_observation_callbacks(on_peer_obs=_on_mtproto_peer_obs, on_batch_obs=_on_mtproto_batch_obs)
    mtproto.set_left_cache_callbacks(on_save=_save_left_cache, on_load=_load_left_cache)
    bot_username = "GalacticIntel_bot"
    if settings.bot_token:
        me = await bot_api.call("getMe")
        if me.get("ok"):
            bot_username = me["result"].get("username", bot_username)
        if settings.public_url:
            wh_url = f"{settings.public_url}/webhook"
            await bot_api.call("setWebhook", {
                "url": wh_url,
                "secret_token": settings.webhook_secret,
                "allowed_updates": [
                    "message",
                    "edited_message",
                    "channel_post",
                    "chat_member",
                    "my_chat_member",
                    "callback_query",
                    "inline_query",
                ],
                "drop_pending_updates": False,
            })
            await bot_api.call("setChatMenuButton", {
                "menu_button": {
                    "type": "web_app",
                    "text": "🌌 Studio",
                    "web_app": {"url": settings.public_url},
                }
            })
            await bot_api.call("setMyCommands", {
                "commands": [
                    {"command": "start", "description": "Open Command Deck & Peer Picker"},
                    {"command": "info", "description": "Full Dossier (ID, DC, Age, Gifts, Bio)"},
                    {"command": "history", "description": "SangMata+ Name, Username & PFP History"},
                    {"command": "allhistory", "description": "Deep History + Common Groups + Archive"},
                    {"command": "check_name", "description": "Past Names & Impostor Check"},
                    {"command": "check_username", "description": "Past Handles & Reuse Collision Check"},
                    {"command": "batch", "description": "Bulk ID Lookup (up to 10 targets, Free)"},
                    {"command": "id", "description": "Extract Chat, User, Reply & Forward IDs"},
                    {"command": "compare", "description": "Side-by-Side Entity Comparison"},
                    {"command": "risk", "description": "Trust & Risk Score (0-100)"},
                    {"command": "pfp", "description": "Download HD Multi-PFP Album"},
                    {"command": "vcard", "description": "Export Downloadable .vcf Contact"},
                    {"command": "track", "description": "Watch Live Changes With DM Alerts"},
                    {"command": "watchlist", "description": "Manage Watched Peers"},
                    {"command": "whatiown", "description": "Owned, Inactive & Left Channel Vault"},
                    {"command": "leftowned", "description": "Left Owned Channels With Rejoin Buttons"},
                    {"command": "string", "description": "Generate, Link or Remove String Session"},
                    {"command": "sg_on", "description": "Enable Group Change Alerts (Admins)"},
                    {"command": "ping", "description": "Live Speed & Latency Telemetry"},
                    {"command": "help", "description": "Full Command Guide"},
                ]
            })
    router = BotRouter(settings, bot_api, mtproto, intel_service, db, bot_username=bot_username)
    # Warm MTProto dialogs + contacts in background so numeric IDs resolve instantly without slowing boot
    mtproto_active = mtproto.enabled and not mtproto.owner_disabled
    warm_task = asyncio.create_task(mtproto.warmup(limit=200)) if mtproto_active else None
    watch_task = asyncio.create_task(_sangmata_watch_loop()) if mtproto_active else None
    try:
        yield
    finally:
        for t in (warm_task, watch_task):
            if t and not t.done():
                t.cancel()
        await mtproto.close()
        await bot_api.close()
        await db.close()


async def _sangmata_watch_loop() -> None:
    """Periodic SangMata+ change monitor for watched users, bots & channels."""
    try:
        await asyncio.sleep(90)
        while True:
            try:
                peers = await db.list_watched_peers(limit=20)
                now = asyncio.get_running_loop().time()
                _ = now
                import time as _t
                for wp in peers:
                    if _t.time() - float(wp.get("last_checked_at") or 0) < 170:
                        continue
                    target = wp.get("username") or wp.get("entity_id")
                    if not target:
                        continue
                    res = await intel_service.lookup(target, force_refresh=True)
                    await db.update_watched_check(wp["target_key"])
                    if res.get("ok") and res.get("new_changes") and wp.get("notify"):
                        d = res["intel"]
                        chg_rows = "".join(
                            f"<tr><td><b>{_esc(c['field'])}</b></td><td>{_esc(c['old'] or '∅')} ➔ <b>{_esc(c['new'] or '∅')}</b></td></tr>"
                            for c in res["new_changes"]
                        )
                        rich = (
                            f"<h3>🔔 SangMata+ Live Alert · {_esc(d.get('full_name'))}</h3>"
                            f"<p>🆔 <code>{_esc(d.get('entity_id'))}</code></p>"
                            f"<table bordered striped compact><tr><th>Field</th><th>Change Detected</th></tr>{chg_rows}</table>"
                        )
                        fb = f"🔔 <b>Live Change Alert: {_esc(d.get('full_name'))}</b> (<code>{d.get('entity_id')}</code>)\n" + "\n".join(
                            f"• <b>{_esc(c['field'])}</b>: {_esc(c['old'] or '∅')} ➔ <b>{_esc(c['new'] or '∅')}</b>"
                            for c in res["new_changes"]
                        )
                        await bot_api.send_rich_message(wp["watcher_id"], rich, fb)
                    await asyncio.sleep(2.0)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                print(f"[Watcher] cycle error: {e}")
            await asyncio.sleep(180)
    except asyncio.CancelledError:
        return


app = FastAPI(
    title="Galactic Intel Bot",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)

allowed_origins = ["https://web.telegram.org"]
if settings.public_url:
    allowed_origins.append(settings.public_url)

app.add_middleware(GZipMiddleware, minimum_size=700)
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Content-Type", "X-Telegram-Init-Data"],
)


def require_tg_user(x_telegram_init_data: str = Header("", alias="X-Telegram-Init-Data")) -> dict[str, Any]:
    verified = verify_init_data(x_telegram_init_data, settings.bot_token)
    if not verified or not verified.get("user", {}).get("id"):
        raise HTTPException(status_code=401, detail="Open this Mini App inside Telegram.")
    return verified["user"]


def require_admin(user: dict[str, Any] = Depends(require_tg_user)) -> dict[str, Any]:
    if int(user["id"]) not in settings.admin_ids:
        raise HTTPException(status_code=403, detail="Owner / Admin access required.")
    return user


def require_owner(user: dict[str, Any] = Depends(require_tg_user)) -> dict[str, Any]:
    if int(user["id"]) != settings.owner_id:
        raise HTTPException(status_code=403, detail="Owner access only.")
    return user


class RejoinReq(BaseModel):
    chat_id: int


class LookupReq(BaseModel):
    target: str = Field(..., min_length=1, max_length=128)
    force_refresh: bool = False


class CompareReq(BaseModel):
    target_a: str = Field(..., min_length=1, max_length=128)
    target_b: str = Field(..., min_length=1, max_length=128)


class SettingReq(BaseModel):
    key: str = Field(..., min_length=1, max_length=64)
    value: str = Field(..., max_length=512)


class HiddenContactReq(BaseModel):
    target: str = Field(..., min_length=1, max_length=128)


class BanReq(BaseModel):
    user_id: int
    banned: bool
    reason: str = Field(default="", max_length=200)


class VaultPhoneReq(BaseModel):
    phone: str = Field(..., min_length=6, max_length=32)


class VaultCodeReq(BaseModel):
    code: str = Field(..., min_length=3, max_length=16)


class Vault2FAReq(BaseModel):
    password: str = Field(..., min_length=1, max_length=256)


class VaultLinkReq(BaseModel):
    session_string: str = Field(..., min_length=50, max_length=2048)


class VaultDeleteReq(BaseModel):
    revoke_telegram: bool = False


class OwnerKickVaultReq(BaseModel):
    target_user_id: int
    revoke_telegram: bool = False


class OwnerLeaveVaultReq(BaseModel):
    action: str = Field(..., pattern="^(disable|logout|enable)$")


@app.api_route("/", methods=["GET", "HEAD"])
async def serve_webapp():
    return FileResponse(WEB_DIR / "index.html")


@app.get("/assets/{filename}")
async def serve_asset(filename: str):
    target = (ASSETS_DIR / filename).resolve()
    if target.parent != ASSETS_DIR or not target.is_file():
        raise HTTPException(status_code=404, detail="Asset not found")
    return FileResponse(target, headers={"Cache-Control": "public, max-age=86400"})


@app.api_route("/health", methods=["GET", "HEAD"])
async def health():
    return {
        "ok": True,
        "service": "Galactic Intel Bot",
        "mtproto_enabled": mtproto.enabled,
        "db_backend": "postgres" if db.is_pg else "sqlite",
    }


@app.post("/webhook")
async def telegram_webhook(
    update: dict[str, Any],
    x_telegram_bot_api_secret_token: str = Header("", alias="X-Telegram-Bot-Api-Secret-Token"),
):
    if settings.webhook_secret and not hmac.compare_digest(x_telegram_bot_api_secret_token, settings.webhook_secret):
        raise HTTPException(status_code=403, detail="Invalid webhook secret")
    if router:
        asyncio.create_task(router.handle_update(update))
    return {"ok": True}


# ---------------- PUBLIC MINI APP INTELLIGENCE API ----------------

@app.get("/api/intel/me")
async def intel_me(user: dict[str, Any] = Depends(require_tg_user)):
    uid = int(user["id"])
    is_own = uid == settings.owner_id
    uv = await db.get_user_session(uid)
    has_uv = bool(uv and uv.get("session_string"))
    can_emp = (is_own and mtproto.enabled and not mtproto.owner_disabled) or has_uv
    return {
        "ok": True,
        "user": user,
        "is_admin": uid in settings.admin_ids,
        "is_owner": is_own,
        "mtproto_enabled": mtproto.enabled and not mtproto.owner_disabled,
        "owner_disabled": mtproto.owner_disabled,
        "has_user_vault": has_uv,
        "can_use_empire": can_emp,
        "api_configured": bool(settings.api_id and settings.api_hash),
        "bot_username": router.bot_username if router else "GalacticIntel_bot",
    }


@app.post("/api/intel/lookup")
async def intel_lookup(req: LookupReq, user: dict[str, Any] = Depends(require_tg_user)):
    uid = int(user["id"])
    banned, reason = await db.is_user_banned(uid)
    if banned and uid not in settings.admin_ids:
        raise HTTPException(status_code=403, detail=f"Banned: {reason or 'Policy violation'}")
    await db.touch_user(uid, user.get("first_name", ""), user.get("username", ""), inc_lookup=True)
    return await intel_service.lookup(req.target, actor_id=uid, force_refresh=req.force_refresh)


@app.get("/api/intel/history/deep/{target}")
async def intel_history_deep(target: str, user: dict[str, Any] = Depends(require_tg_user)):
    uid = int(user["id"])
    banned, reason = await db.is_user_banned(uid)
    if banned and uid not in settings.admin_ids:
        raise HTTPException(status_code=403, detail=f"Banned: {reason or 'Policy violation'}")
    res = await intel_service.lookup(target, actor_id=uid, force_refresh=True)
    if not res.get("ok"):
        return res
    d = res["intel"]
    eid = d.get("entity_id")
    t_arg = (d.get("username") or "").lstrip("@") or eid
    pfp_tl, arch_hits = await asyncio.gather(
        mtproto.get_pfp_timeline(t_arg) if (mtproto.enabled and int(d.get("pfp_count") or 0) > 0) else asyncio.sleep(0, result=[]),
        mtproto.search_archive_mentions(eid, d.get("all_usernames"), deep=True) if (mtproto.enabled and eid) else asyncio.sleep(0, result=[]),
    )
    res["pfp_timeline"] = pfp_tl
    res["archive_mentions"] = arch_hits
    return res


@app.post("/api/intel/compare")
async def intel_compare(req: CompareReq, user: dict[str, Any] = Depends(require_tg_user)):
    uid = int(user["id"])
    banned, reason = await db.is_user_banned(uid)
    if banned and uid not in settings.admin_ids:
        raise HTTPException(status_code=403, detail=f"Banned: {reason or 'Policy violation'}")
    return await intel_service.compare(req.target_a, req.target_b, actor_id=uid)


@app.get("/api/intel/pfp/{target}")
async def intel_pfp_proxy(target: str, idx: int = Query(0, ge=0, le=200), init_data: str = Query("")):
    verified = verify_init_data(init_data, settings.bot_token)
    if not verified:
        raise HTTPException(status_code=401, detail="Auth required")
    arg: str | int = int(target) if target.lstrip("-").isdigit() else target.lstrip("@")
    got = await mtproto.get_pfp_at(arg, idx)
    if got:
        blob, fname, _, _ = got
        media_type = "video/mp4" if fname.endswith(".mp4") else "image/jpeg"
        return Response(content=blob, media_type=media_type, headers={"Cache-Control": "public, max-age=300", "X-Media-Type": media_type})
    if isinstance(arg, int) and arg > 0:
        ph = await bot_api.call("getUserProfilePhotos", {"user_id": arg, "offset": idx, "limit": 1})
        if ph.get("ok") and ph["result"].get("photos"):
            fid = ph["result"]["photos"][0][-1]["file_id"]
            dl = await bot_api.download_file_by_id(fid)
            if dl:
                return Response(content=dl[0], media_type=dl[1], headers={"Cache-Control": "public, max-age=300", "X-Media-Type": dl[1]})
    snap = await db.get_snapshot(
        entity_id=arg if isinstance(arg, int) else None,
        username=arg if isinstance(arg, str) else "",
    )
    shared_fid = (snap or {}).get("shared_photo_file_id")
    if shared_fid and idx == 0:
        dl = await bot_api.download_file_by_id(shared_fid)
        if dl:
            return Response(content=dl[0], media_type=dl[1], headers={"Cache-Control": "public, max-age=300", "X-Media-Type": dl[1]})
    raise HTTPException(status_code=404, detail="No profile photo")


class WatchReq(BaseModel):
    entity_key: str = Field(..., min_length=1, max_length=128)
    entity_id: int | None = None
    username: str = ""
    entity_type: str = "user"
    full_name: str = ""
    watch: bool = True


@app.post("/api/intel/watch")
async def intel_watch_toggle(req: WatchReq, user: dict[str, Any] = Depends(require_tg_user)):
    uid = int(user["id"])
    if req.watch:
        await db.watch_peer(req.entity_key, req.entity_id, req.username, req.entity_type, req.full_name or req.entity_key, watcher_id=uid, notify=True)
    else:
        await db.unwatch_peer(entity_id=req.entity_id, target_key=req.entity_key)
    return {"ok": True, "watched": req.watch}


# ---------------- OWNER / ADMIN CONTROL STUDIO API ----------------

@app.get("/api/admin/overview")
async def admin_overview(_: dict[str, Any] = Depends(require_admin)):
    all_sets = await db.get_settings()
    pub_sets = {k: v for k, v in all_sets.items() if k != "OWNER_TAKEOUT_LEFT_CACHE"}
    return {
        "ok": True,
        "stats": await db.get_stats(),
        "settings": pub_sets,
        "hidden_contacts": await db.list_hidden_contacts(),
        "mtproto_enabled": mtproto.enabled,
        "db_backend": "postgres" if db.is_pg else "sqlite",
    }


@app.get("/api/admin/snapshots")
async def admin_snapshots(
    entity_type: str = "all",
    q: str = "",
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    _: dict[str, Any] = Depends(require_admin),
):
    rows = await db.list_snapshots(entity_type=entity_type, q=q, limit=limit, offset=offset)
    return {"ok": True, "rows": rows}


@app.delete("/api/admin/snapshots/{entity_key:path}")
async def admin_delete_snapshot(entity_key: str, _: dict[str, Any] = Depends(require_admin)):
    await db.delete_snapshot(entity_key)
    return {"ok": True}


@app.get("/api/admin/contacts")
async def admin_contacts(q: str = "", _: dict[str, Any] = Depends(require_admin)):
    rows = await db.list_contacts(q=q, limit=100, offset=0)
    return {"ok": True, "rows": rows}


@app.post("/api/admin/setting")
async def admin_update_setting(req: SettingReq, _: dict[str, Any] = Depends(require_admin)):
    allowed_keys = {
        "AUTO_SAVE_SNAPSHOTS",
        "RICH_UI_ENABLED",
        "EPHEMERAL_GROUP_REPLIES",
        "INLINE_MODE_ENABLED",
        "GROUP_LOOKUP_ENABLED",
        "MULTI_PFP_MAX",
        "HISTORY_TRACKING_ENABLED",
    }
    if req.key not in allowed_keys:
        raise HTTPException(status_code=400, detail="Unsupported setting key")
    await db.set_setting(req.key, req.value)
    return {"ok": True, "key": req.key, "value": req.value}


@app.post("/api/admin/hidden-contact")
async def admin_hide_contact(req: HiddenContactReq, _: dict[str, Any] = Depends(require_admin)):
    await db.add_hidden_contact(req.target, req.target)
    return {"ok": True, "hidden_contacts": await db.list_hidden_contacts()}


@app.delete("/api/admin/hidden-contact")
async def admin_unhide_contact(target: str = Query(...), _: dict[str, Any] = Depends(require_admin)):
    await db.remove_hidden_contact(target)
    return {"ok": True, "hidden_contacts": await db.list_hidden_contacts()}


@app.post("/api/admin/ban")
async def admin_ban_user(req: BanReq, _: dict[str, Any] = Depends(require_admin)):
    await db.set_user_ban(req.user_id, req.banned, req.reason)
    return {"ok": True}


@app.get("/api/admin/test-mtproto")
async def admin_test_mtproto(_: dict[str, Any] = Depends(require_admin)):
    if not mtproto.enabled:
        return {"ok": False, "message": "MTProto credentials not configured"}
    res = await mtproto.inspect_peer(settings.owner_id, bypass_cache=True)
    if res:
        return {"ok": True, "message": f"Connected as bridge · Inspected {res.get('full_name')} (DC {res.get('dc_id')})"}
    return {"ok": False, "message": "MTProto client failed to connect"}


# ---------------- STRING SESSION GENERATOR & MULTI-USER VAULT ----------------

@app.get("/api/vault/status")
async def vault_status(user: dict[str, Any] = Depends(require_tg_user)):
    uid = int(user["id"])
    uv = await db.get_user_session(uid)
    safe_uv = (
        {
            "account_id": uv["account_id"],
            "account_name": uv["account_name"],
            "account_username": uv["account_username"],
            "created_at": uv["created_at"],
        }
        if uv
        else None
    )
    return {
        "ok": True,
        "has_user_vault": bool(uv),
        "vault": safe_uv,
        "is_owner": uid == settings.owner_id,
        "owner_primary_active": bool(uid == settings.owner_id and mtproto.enabled and not mtproto.owner_disabled),
        "owner_disabled": mtproto.owner_disabled,
        "api_configured": bool(settings.api_id and settings.api_hash),
    }


@app.post("/api/vault/login/start")
async def vault_login_start(req: VaultPhoneReq, user: dict[str, Any] = Depends(require_tg_user)):
    return await mtproto.start_string_login(int(user["id"]), req.phone)


@app.post("/api/vault/login/verify")
async def vault_login_verify(req: VaultCodeReq, user: dict[str, Any] = Depends(require_tg_user)):
    uid = int(user["id"])
    res = await mtproto.verify_string_code(uid, req.code)
    if res.get("ok") and res.get("session_string"):
        acc = res["account"]
        await db.save_user_session(uid, acc["id"], acc["full_name"], acc["username"], res["session_string"])
        mtproto._user_vaults.pop(uid, None)
    return res


@app.post("/api/vault/login/2fa")
async def vault_login_2fa(req: Vault2FAReq, user: dict[str, Any] = Depends(require_tg_user)):
    uid = int(user["id"])
    res = await mtproto.verify_string_2fa(uid, req.password)
    if res.get("ok") and res.get("session_string"):
        acc = res["account"]
        await db.save_user_session(uid, acc["id"], acc["full_name"], acc["username"], res["session_string"])
        mtproto._user_vaults.pop(uid, None)
    return res


@app.post("/api/vault/link")
async def vault_link_existing(req: VaultLinkReq, user: dict[str, Any] = Depends(require_tg_user)):
    uid = int(user["id"])
    val = await mtproto.validate_session_string(req.session_string)
    if not val.get("ok"):
        return val
    acc = val["account"]
    await db.save_user_session(uid, acc["id"], acc["full_name"], acc["username"], req.session_string.strip())
    mtproto._user_vaults.pop(uid, None)
    return {"ok": True, "account": acc}


@app.post("/api/vault/delete")
async def vault_delete_self(req: VaultDeleteReq, user: dict[str, Any] = Depends(require_tg_user)):
    uid = int(user["id"])
    uv = await db.get_user_session(uid)
    if not uv:
        return {"ok": True, "deleted": False, "logged_out_telegram": False}
    rev = await mtproto.revoke_and_clear_user_vault(uid, uv.get("session_string", ""), log_out_telegram=req.revoke_telegram)
    await db.delete_user_session(uid)
    return {"ok": True, "deleted": True, **rev}


@app.get("/api/owner/vaults")
async def owner_list_vaults(_: dict[str, Any] = Depends(require_owner)):
    return {
        "ok": True,
        "owner_disabled": mtproto.owner_disabled,
        "owner_has_env_string": bool(mtproto.session_string),
        "vaults": await db.list_user_sessions_safe(),
    }


@app.post("/api/owner/vaults/kick")
async def owner_kick_user_vault(req: OwnerKickVaultReq, _: dict[str, Any] = Depends(require_owner)):
    uv = await db.get_user_session(req.target_user_id)
    rev = await mtproto.revoke_and_clear_user_vault(
        req.target_user_id, (uv or {}).get("session_string", ""), log_out_telegram=req.revoke_telegram
    )
    deleted = await db.delete_user_session(req.target_user_id)
    return {"ok": True, "deleted": deleted, "target_user_id": req.target_user_id, **rev}


@app.post("/api/owner/vaults/owner-leave")
async def owner_leave_primary_vault(req: OwnerLeaveVaultReq, _: dict[str, Any] = Depends(require_owner)):
    res = await mtproto.set_owner_vault_state(req.action)
    await db.set_setting("OWNER_VAULT_DISABLED", "true" if res.get("owner_disabled") else "false")
    return res


# ---------------- WHAT-I-OWN & LEFT CHANNELS VAULT (OWNER OR USER STRING) ----------------

async def _resolve_api_vault(user: dict[str, Any]) -> tuple[str, int, str]:
    uid = int(user["id"])
    if uid == settings.owner_id and mtproto.enabled and not mtproto.owner_disabled:
        return "owner", uid, ""
    uv = await db.get_user_session(uid)
    if uv and uv.get("session_string"):
        return "user", uid, uv["session_string"]
    raise HTTPException(status_code=403, detail="Connect your String Session in Empire Vault first.")


@app.get("/api/owner/whatiown")
async def owner_whatiown(refresh: bool = Query(False), user: dict[str, Any] = Depends(require_tg_user)):
    mode, uid, s_str = await _resolve_api_vault(user)
    if mode == "owner":
        return await mtproto.scan_ownership(force=refresh)
    return await mtproto.scan_ownership_for_user(uid, s_str, force=refresh)


@app.post("/api/owner/whatiown/takeout")
async def owner_whatiown_takeout(user: dict[str, Any] = Depends(require_tg_user)):
    mode, uid, s_str = await _resolve_api_vault(user)
    if mode == "owner":
        return await mtproto.scan_left_channels_takeout()
    return await mtproto.scan_left_channels_takeout_for_user(uid, s_str)


@app.post("/api/owner/whatiown/rejoin")
async def owner_whatiown_rejoin(req: RejoinReq, user: dict[str, Any] = Depends(require_tg_user)):
    mode, uid, s_str = await _resolve_api_vault(user)
    if mode == "owner":
        return await mtproto.rejoin_channel(req.chat_id)
    return await mtproto.rejoin_channel_for_user(uid, s_str, req.chat_id)
