import base64
import hashlib
import hmac
import json
import os
import time
from typing import Any
import aiosqlite

try:
    import asyncpg
except ImportError:
    asyncpg = None


SCHEMA_SQL_PG = [
    """CREATE TABLE IF NOT EXISTS entity_snapshots (
        entity_key TEXT PRIMARY KEY,
        entity_id BIGINT,
        entity_type TEXT NOT NULL,
        title TEXT,
        username TEXT,
        phone_number TEXT,
        dc_id INT,
        lookup_count INT DEFAULT 1,
        snapshot_json TEXT NOT NULL,
        updated_at DOUBLE PRECISION NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS entity_history (
        id SERIAL PRIMARY KEY,
        entity_key TEXT NOT NULL,
        entity_id BIGINT,
        field_name TEXT NOT NULL,
        old_value TEXT,
        new_value TEXT,
        detected_at DOUBLE PRECISION NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_history_key ON entity_history (entity_key, detected_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_history_eid ON entity_history (entity_id, detected_at DESC)",
    """CREATE TABLE IF NOT EXISTS contact_exports (
        contact_key TEXT PRIMARY KEY,
        contact_user_id BIGINT,
        full_name TEXT,
        phone_number TEXT,
        username TEXT,
        country TEXT,
        vcard_raw TEXT,
        saved_by BIGINT,
        updated_at DOUBLE PRECISION NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS users (
        user_id BIGINT PRIMARY KEY,
        first_name TEXT,
        username TEXT,
        is_banned BOOLEAN DEFAULT FALSE,
        ban_reason TEXT,
        lookups_made INT DEFAULT 0,
        first_seen DOUBLE PRECISION NOT NULL,
        last_seen DOUBLE PRECISION NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS groups (
        chat_id BIGINT PRIMARY KEY,
        title TEXT,
        chat_type TEXT,
        username TEXT,
        member_count INT DEFAULT 0,
        last_seen DOUBLE PRECISION NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS hidden_contacts (
        target_key TEXT PRIMARY KEY,
        label TEXT,
        added_at DOUBLE PRECISION NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS event_logs (
        id SERIAL PRIMARY KEY,
        level TEXT NOT NULL,
        event_type TEXT NOT NULL,
        actor_id BIGINT,
        target_key TEXT,
        detail TEXT,
        created_at DOUBLE PRECISION NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS watched_peers (
        target_key TEXT PRIMARY KEY,
        entity_id BIGINT,
        username TEXT,
        entity_type TEXT,
        full_name TEXT,
        watcher_id BIGINT NOT NULL,
        notify BOOLEAN DEFAULT TRUE,
        added_at DOUBLE PRECISION NOT NULL,
        last_checked_at DOUBLE PRECISION NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS user_sessions (
        user_id BIGINT PRIMARY KEY,
        account_id BIGINT,
        account_name TEXT DEFAULT '',
        account_username TEXT DEFAULT '',
        enc_session TEXT NOT NULL,
        created_at DOUBLE PRECISION NOT NULL,
        updated_at DOUBLE PRECISION NOT NULL
    )""",
]

SCHEMA_SQL_SQLITE = [
    """CREATE TABLE IF NOT EXISTS entity_snapshots (
        entity_key TEXT PRIMARY KEY,
        entity_id INTEGER,
        entity_type TEXT NOT NULL,
        title TEXT,
        username TEXT,
        phone_number TEXT,
        dc_id INTEGER,
        lookup_count INTEGER DEFAULT 1,
        snapshot_json TEXT NOT NULL,
        updated_at REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS entity_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        entity_key TEXT NOT NULL,
        entity_id INTEGER,
        field_name TEXT NOT NULL,
        old_value TEXT,
        new_value TEXT,
        detected_at REAL NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_history_key ON entity_history (entity_key, detected_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_history_eid ON entity_history (entity_id, detected_at DESC)",
    """CREATE TABLE IF NOT EXISTS contact_exports (
        contact_key TEXT PRIMARY KEY,
        contact_user_id INTEGER,
        full_name TEXT,
        phone_number TEXT,
        username TEXT,
        country TEXT,
        vcard_raw TEXT,
        saved_by INTEGER,
        updated_at REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY,
        first_name TEXT,
        username TEXT,
        is_banned INTEGER DEFAULT 0,
        ban_reason TEXT,
        lookups_made INTEGER DEFAULT 0,
        first_seen REAL NOT NULL,
        last_seen REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS groups (
        chat_id INTEGER PRIMARY KEY,
        title TEXT,
        chat_type TEXT,
        username TEXT,
        member_count INTEGER DEFAULT 0,
        last_seen REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS hidden_contacts (
        target_key TEXT PRIMARY KEY,
        label TEXT,
        added_at REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS event_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        level TEXT NOT NULL,
        event_type TEXT NOT NULL,
        actor_id INTEGER,
        target_key TEXT,
        detail TEXT,
        created_at REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS watched_peers (
        target_key TEXT PRIMARY KEY,
        entity_id INTEGER,
        username TEXT,
        entity_type TEXT,
        full_name TEXT,
        watcher_id INTEGER NOT NULL,
        notify INTEGER DEFAULT 1,
        added_at REAL NOT NULL,
        last_checked_at REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS user_sessions (
        user_id INTEGER PRIMARY KEY,
        account_id INTEGER,
        account_name TEXT DEFAULT '',
        account_username TEXT DEFAULT '',
        enc_session TEXT NOT NULL,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL
    )""",
]

DEFAULT_SETTINGS = {
    "AUTO_SAVE_SNAPSHOTS": "true",
    "RICH_UI_ENABLED": "true",
    "EPHEMERAL_GROUP_REPLIES": "true",
    "INLINE_MODE_ENABLED": "true",
    "GROUP_LOOKUP_ENABLED": "true",
    "MULTI_PFP_MAX": "5",
    "HISTORY_TRACKING_ENABLED": "true",
    "OWNER_VAULT_DISABLED": "false",
}


class Database:
    """Dual Postgres (Render/Neon) + SQLite async storage layer."""

    def __init__(self, database_url: str = "", sqlite_path: str = "galactic_intel.db"):
        self.database_url = database_url
        self.sqlite_path = sqlite_path
        self.is_pg = bool(database_url and asyncpg is not None)
        self._pool = None
        self._sqlite: aiosqlite.Connection | None = None
        self._settings_cache: tuple[float, dict[str, str]] | None = None
        self._hidden_cache: tuple[float, set[str]] | None = None
        self._ban_cache: dict[int, tuple[float, tuple[bool, str]]] = {}
        self._touch_cache: dict[int, float] = {}
        self._passive_mem: dict[int, tuple[str, str, float]] = {}
        self._watched_cache: tuple[float, set[int], set[str]] | None = None
        self._snap_mem: dict[str, dict[str, Any]] = {}
        self._hist_mem: dict[str, tuple[float, list[dict[str, Any]]]] = {}
        self._vault_key: bytes = hashlib.sha256(b"galactic-vault-default-dev-key").digest()

    def set_vault_secret(self, secret: str) -> None:
        if secret:
            self._vault_key = hashlib.sha256(f"galactic-vault-v1:{secret}".encode("utf-8")).digest()

    def _encrypt_session(self, raw_session: str) -> str:
        nonce = os.urandom(16)
        data = raw_session.encode("utf-8")
        out = bytearray(len(data))
        offset = 0
        blk = 0
        while offset < len(data):
            pad = hashlib.sha256(self._vault_key + nonce + blk.to_bytes(4, "big")).digest()
            take = min(32, len(data) - offset)
            for i in range(take):
                out[offset + i] = data[offset + i] ^ pad[i]
            offset += take
            blk += 1
        ct = bytes(out)
        mac = hmac.new(self._vault_key, b"v1:" + nonce + ct, hashlib.sha256).digest()
        return f"v1:{base64.urlsafe_b64encode(nonce).decode()}:{base64.urlsafe_b64encode(ct).decode()}:{base64.urlsafe_b64encode(mac).decode()}"

    def _decrypt_session(self, token: str) -> str | None:
        try:
            parts = token.split(":")
            if len(parts) != 4 or parts[0] != "v1":
                return None
            nonce = base64.urlsafe_b64decode(parts[1])
            ct = base64.urlsafe_b64decode(parts[2])
            mac = base64.urlsafe_b64decode(parts[3])
            expected = hmac.new(self._vault_key, b"v1:" + nonce + ct, hashlib.sha256).digest()
            if not hmac.compare_digest(mac, expected):
                return None
            out = bytearray(len(ct))
            offset = 0
            blk = 0
            while offset < len(ct):
                pad = hashlib.sha256(self._vault_key + nonce + blk.to_bytes(4, "big")).digest()
                take = min(32, len(ct) - offset)
                for i in range(take):
                    out[offset + i] = ct[offset + i] ^ pad[i]
                offset += take
                blk += 1
            return bytes(out).decode("utf-8")
        except Exception:
            return None

    async def init(self) -> None:
        if self.is_pg:
            try:
                self._pool = await asyncpg.create_pool(self.database_url, min_size=1, max_size=5)
                async with self._pool.acquire() as conn:
                    for stmt in SCHEMA_SQL_PG:
                        await conn.execute(stmt)
                    await conn.execute(
                        "DELETE FROM entity_history WHERE field_name IN ('Status Badges', 'Profile Media') OR old_value IN ('Auto-Tracked', 'Passive Sighting') OR (detected_at < 1797553500 AND field_name IN ('Bio', 'Phone', 'Personal Channel', 'Extra Usernames', 'Profile Photo') AND (old_value IS NULL OR old_value = ''))"
                    )
                await self._seed_defaults()
                return
            except Exception as e:
                print(f"[DB] Postgres init failed ({e}), falling back to SQLite")
                self.is_pg = False

        self._sqlite = await aiosqlite.connect(self.sqlite_path)
        self._sqlite.row_factory = aiosqlite.Row
        for stmt in SCHEMA_SQL_SQLITE:
            await self._sqlite.execute(stmt)
        await self._sqlite.execute(
            "DELETE FROM entity_history WHERE field_name IN ('Status Badges', 'Profile Media') OR old_value IN ('Auto-Tracked', 'Passive Sighting') OR (detected_at < 1797553500 AND field_name IN ('Bio', 'Phone', 'Personal Channel', 'Extra Usernames', 'Profile Photo') AND (old_value IS NULL OR old_value = ''))"
        )
        await self._sqlite.commit()
        await self._seed_defaults()

    async def close(self) -> None:
        if self._pool:
            await self._pool.close()
        if self._sqlite:
            await self._sqlite.close()

    def _ph(self, query: str) -> str:
        if self.is_pg:
            idx = 0
            out = []
            for ch in query:
                if ch == "?":
                    idx += 1
                    out.append(f"${idx}")
                else:
                    out.append(ch)
            return "".join(out)
        return query

    async def _exec(self, query: str, *args: Any) -> None:
        q = self._ph(query)
        if self.is_pg:
            async with self._pool.acquire() as c:
                await c.execute(q, *args)
        else:
            await self._sqlite.execute(q, args)
            await self._sqlite.commit()

    async def _fetchone(self, query: str, *args: Any) -> dict[str, Any] | None:
        q = self._ph(query)
        if self.is_pg:
            async with self._pool.acquire() as c:
                row = await c.fetchrow(q, *args)
                return dict(row) if row else None
        cur = await self._sqlite.execute(q, args)
        row = await cur.fetchone()
        return dict(row) if row else None

    async def _fetchall(self, query: str, *args: Any) -> list[dict[str, Any]]:
        q = self._ph(query)
        if self.is_pg:
            async with self._pool.acquire() as c:
                rows = await c.fetch(q, *args)
                return [dict(r) for r in rows]
        cur = await self._sqlite.execute(q, args)
        rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def _seed_defaults(self) -> None:
        for k, v in DEFAULT_SETTINGS.items():
            row = await self._fetchone("SELECT key FROM settings WHERE key = ?", k)
            if not row:
                await self._exec("INSERT INTO settings (key, value) VALUES (?, ?)", k, v)

    async def get_settings(self) -> dict[str, str]:
        now = time.time()
        if self._settings_cache and (now - self._settings_cache[0]) < 20.0:
            return dict(self._settings_cache[1])
        rows = await self._fetchall("SELECT key, value FROM settings")
        merged = dict(DEFAULT_SETTINGS)
        for r in rows:
            merged[r["key"]] = r["value"]
        self._settings_cache = (now, merged)
        return dict(merged)

    async def set_setting(self, key: str, value: str) -> None:
        if self.is_pg:
            await self._exec(
                "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                key,
                value,
            )
        else:
            await self._exec("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", key, value)
        self._settings_cache = None

    async def touch_user(self, user_id: int, first_name: str = "", username: str = "", inc_lookup: bool = False) -> dict[str, Any]:
        now = time.time()
        # Avoid redundant DB write round-trips when user was already touched recently without lookup increment
        if not inc_lookup:
            last_t = self._touch_cache.get(user_id, 0.0)
            if (now - last_t) < 45.0:
                return {"user_id": user_id, "cached": True}

        row = await self._fetchone("SELECT * FROM users WHERE user_id = ?", user_id)
        if not row:
            await self._exec(
                "INSERT INTO users (user_id, first_name, username, is_banned, lookups_made, first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?, ?)",
                user_id,
                first_name or "",
                username or "",
                False if self.is_pg else 0,
                1 if inc_lookup else 0,
                now,
                now,
            )
            self._touch_cache[user_id] = now
            return {"user_id": user_id, "is_banned": False, "lookups_made": 1 if inc_lookup else 0}

        new_count = int(row.get("lookups_made") or 0) + (1 if inc_lookup else 0)
        await self._exec(
            "UPDATE users SET first_name = ?, username = ?, lookups_made = ?, last_seen = ? WHERE user_id = ?",
            first_name or row.get("first_name") or "",
            username or row.get("username") or "",
            new_count,
            now,
            user_id,
        )
        self._touch_cache[user_id] = now
        row["lookups_made"] = new_count
        return row

    async def is_user_banned(self, user_id: int) -> tuple[bool, str]:
        now = time.time()
        hit = self._ban_cache.get(user_id)
        if hit and (now - hit[0]) < 20.0:
            return hit[1]
        row = await self._fetchone("SELECT is_banned, ban_reason FROM users WHERE user_id = ?", user_id)
        res = (bool(row.get("is_banned")), row.get("ban_reason") or "") if row else (False, "")
        self._ban_cache[user_id] = (now, res)
        return res

    async def set_user_ban(self, user_id: int, banned: bool, reason: str = "") -> None:
        now = time.time()
        row = await self._fetchone("SELECT user_id FROM users WHERE user_id = ?", user_id)
        val = banned if self.is_pg else (1 if banned else 0)
        if row:
            await self._exec("UPDATE users SET is_banned = ?, ban_reason = ? WHERE user_id = ?", val, reason, user_id)
        else:
            await self._exec(
                "INSERT INTO users (user_id, first_name, username, is_banned, ban_reason, lookups_made, first_seen, last_seen) VALUES (?, ?, ?, ?, ?, 0, ?, ?)",
                user_id, "", "", val, reason, now, now
            )
        self._ban_cache[user_id] = (now, (banned, reason))

    async def touch_group(self, chat_id: int, title: str = "", chat_type: str = "", username: str = "", member_count: int = 0) -> None:
        now = time.time()
        if self.is_pg:
            await self._exec(
                """INSERT INTO groups (chat_id, title, chat_type, username, member_count, last_seen)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT (chat_id) DO UPDATE SET title=EXCLUDED.title, chat_type=EXCLUDED.chat_type, username=EXCLUDED.username, member_count=EXCLUDED.member_count, last_seen=EXCLUDED.last_seen""",
                chat_id, title, chat_type, username, member_count, now,
            )
        else:
            await self._exec(
                "INSERT OR REPLACE INTO groups (chat_id, title, chat_type, username, member_count, last_seen) VALUES (?, ?, ?, ?, ?, ?)",
                chat_id, title, chat_type, username, member_count, now,
            )

    async def is_contact_hidden(self, entity_id: int | None, username: str | None) -> bool:
        now = time.time()
        if not self._hidden_cache or (now - self._hidden_cache[0]) >= 20.0:
            rows = await self._fetchall("SELECT target_key FROM hidden_contacts")
            self._hidden_cache = (now, {r["target_key"].lower() for r in rows})
        hidden = self._hidden_cache[1]
        if entity_id and str(entity_id) in hidden:
            return True
        if username and username.lstrip("@").lower() in hidden:
            return True
        return False

    async def add_hidden_contact(self, target: str, label: str = "") -> None:
        key = target.strip().lstrip("@").lower()
        now = time.time()
        if self.is_pg:
            await self._exec(
                "INSERT INTO hidden_contacts (target_key, label, added_at) VALUES (?, ?, ?) ON CONFLICT (target_key) DO NOTHING",
                key, label or key, now,
            )
        else:
            await self._exec("INSERT OR IGNORE INTO hidden_contacts (target_key, label, added_at) VALUES (?, ?, ?)", key, label or key, now)
        self._hidden_cache = None

    async def remove_hidden_contact(self, target: str) -> None:
        key = target.strip().lstrip("@").lower()
        await self._exec("DELETE FROM hidden_contacts WHERE target_key = ?", key)
        self._hidden_cache = None

    async def list_hidden_contacts(self) -> list[dict[str, Any]]:
        return await self._fetchall("SELECT target_key, label, added_at FROM hidden_contacts ORDER BY added_at DESC")

    async def save_snapshot_and_track_history(self, intel: dict[str, Any], track_history: bool = True) -> dict[str, Any]:
        """Store entity snapshot and record SangMata+ diffs across Name, @Username, Bio, PFP, Phone & Status."""
        now = time.time()
        eid = intel.get("entity_id")
        etype = intel.get("entity_type") or "unknown"
        ekey = f"{etype}:{eid}" if eid else f"{etype}:{intel.get('query') or 'unknown'}"
        title = intel.get("full_name") or intel.get("title") or ""
        username = (intel.get("username") or "").lstrip("@")
        phone = intel.get("phone_number") or ""
        dc_id = intel.get("dc_id")

        prev_data: dict[str, Any] | None = self._snap_mem.get(ekey)
        prev_row: dict[str, Any] | None = None
        if prev_data is None:
            prev_row = await self._fetchone("SELECT * FROM entity_snapshots WHERE entity_key = ?", ekey)
            if prev_row:
                try:
                    prev_data = json.loads(prev_row["snapshot_json"])
                    prev_data["lookup_count"] = prev_row.get("lookup_count") or 1
                    prev_data["updated_at"] = prev_row.get("updated_at") or now
                except Exception:
                    prev_data = {}

        changes: list[dict[str, Any]] = []
        lookup_count = 1
        first_seen_ts = now

        if prev_data is not None:
            lookup_count = int(prev_data.get("lookup_count") or 1) + 1
            first_seen_ts = float(prev_data.get("first_seen_ts") or prev_data.get("updated_at") or now)

            if track_history:
                prev_badges = prev_data.get("badges") or []
                prev_src = str(prev_data.get("source") or "")
                is_prev_partial = bool(
                    prev_data.get("is_partial")
                    or prev_src.startswith(("Passive", "MTProto Warmup"))
                    or any(b in prev_badges for b in ("Passive Sighting", "Auto-Tracked"))
                )
                is_cur_partial = bool(intel.get("is_partial"))

                watched_fields = [
                    ("Name", (prev_data.get("full_name") or prev_data.get("title") or "").strip(), title.strip()),
                    ("Username", (prev_data.get("username") or "").lstrip("@"), username),
                ]
                if not is_prev_partial and not is_cur_partial:
                    prev_extras = ", ".join(f"@{u}" for u in (prev_data.get("all_usernames") or [])[1:])
                    cur_extras = ", ".join(f"@{u}" for u in (intel.get("all_usernames") or [])[1:])
                    prev_pch = (prev_data.get("personal_channel") or {}).get("title") or ""
                    cur_pch = (intel.get("personal_channel") or {}).get("title") or ""
                    watched_fields.extend([
                        ("Extra Usernames", prev_extras, cur_extras),
                        ("Bio", (prev_data.get("bio") or "").strip(), (intel.get("bio") or "").strip()),
                        ("Phone", prev_data.get("phone_number") or "", phone),
                        ("Personal Channel", prev_pch, cur_pch),
                    ])

                placeholder_nm = f"User {eid}" if eid else ""
                for fname, old_v, new_v in watched_fields:
                    if fname == "Name" and placeholder_nm and old_v == placeholder_nm:
                        continue
                    if new_v != old_v and (old_v or new_v):
                        changes.append({"field": fname, "old": old_v, "new": new_v, "at": now})
                        await self._exec(
                            "INSERT INTO entity_history (entity_key, entity_id, field_name, old_value, new_value, detected_at) VALUES (?, ?, ?, ?, ?, ?)",
                            ekey, eid, fname, old_v, new_v, now,
                        )

                if not is_prev_partial and not is_cur_partial:
                    prev_pfp_id = str(prev_data.get("top_pfp_id") or "")
                    cur_pfp_id = str(intel.get("top_pfp_id") or "")
                    prev_cnt = str(prev_data.get("pfp_count") or 0)
                    cur_cnt = str(intel.get("pfp_count") or 0)
                    if prev_pfp_id and cur_pfp_id and cur_pfp_id != prev_pfp_id:
                        ov, nv = f"Photo #{prev_cnt}", f"Updated PFP #{cur_cnt}"
                        changes.append({"field": "Profile Photo", "old": ov, "new": nv, "at": now})
                        await self._exec(
                            "INSERT INTO entity_history (entity_key, entity_id, field_name, old_value, new_value, detected_at) VALUES (?, ?, ?, ?, ?, ?)",
                            ekey, eid, "Profile Photo", ov, nv, now,
                        )

        intel["first_seen_ts"] = first_seen_ts
        intel["lookup_count"] = lookup_count
        if eid:
            self._passive_mem[int(eid)] = (title, username, now)
        if len(self._snap_mem) > 600:
            self._snap_mem.clear()
        self._snap_mem[ekey] = dict(intel, updated_at=now)
        snap_json = json.dumps(intel, ensure_ascii=False)
        if self.is_pg:
            await self._exec(
                """INSERT INTO entity_snapshots (entity_key, entity_id, entity_type, title, username, phone_number, dc_id, lookup_count, snapshot_json, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT (entity_key) DO UPDATE SET
                   entity_id=EXCLUDED.entity_id, title=EXCLUDED.title, username=EXCLUDED.username,
                   phone_number=EXCLUDED.phone_number, dc_id=EXCLUDED.dc_id, lookup_count=EXCLUDED.lookup_count,
                   snapshot_json=EXCLUDED.snapshot_json, updated_at=EXCLUDED.updated_at""",
                ekey, eid, etype, title, username, phone, dc_id, lookup_count, snap_json, now,
            )
        else:
            await self._exec(
                "INSERT OR REPLACE INTO entity_snapshots (entity_key, entity_id, entity_type, title, username, phone_number, dc_id, lookup_count, snapshot_json, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ekey, eid, etype, title, username, phone, dc_id, lookup_count, snap_json, now,
            )

        if changes or ekey not in self._hist_mem:
            history = await self.get_history(entity_id=eid, entity_key=ekey, limit=40)
            self._hist_mem[ekey] = (now, history)
        else:
            history = self._hist_mem[ekey][1]
        return {
            "entity_key": ekey,
            "lookup_count": lookup_count,
            "first_seen_ts": first_seen_ts,
            "new_changes": changes,
            "history": history,
        }

    async def record_passive_observation(
        self,
        entity_id: int,
        entity_type: str,
        full_name: str,
        username: str | None = None,
    ) -> list[dict[str, Any]]:
        """SangMata-style zero-cost passive tracker from group messages, replies & forwards."""
        if not entity_id:
            return []
        uname = (username or "").lstrip("@")
        name_clean = (full_name or "").strip() or f"User {entity_id}"
        now = time.time()
        mem = self._passive_mem.get(entity_id)
        if mem and mem[0] == name_clean and mem[1] == uname and (now - mem[2]) < 300.0:
            return []

        ekey = f"{entity_type}:{entity_id}"
        prev = await self._fetchone("SELECT * FROM entity_snapshots WHERE entity_key = ? OR entity_id = ? LIMIT 1", ekey, entity_id)
        changes: list[dict[str, Any]] = []

        if not prev:
            base_snap = {
                "source": "Passive Group/Chat Observer",
                "is_partial": True,
                "entity_type": entity_type,
                "entity_id": entity_id,
                "peer_id": abs(int(str(entity_id).replace("-100", ""))),
                "title": name_clean,
                "full_name": name_clean,
                "username": uname or None,
                "all_usernames": [uname] if uname else [],
                "first_seen_ts": now,
                "lookup_count": 1,
                "badges": ["Standard"],
            }
            snap_json = json.dumps(base_snap, ensure_ascii=False)
            if self.is_pg:
                await self._exec(
                    """INSERT INTO entity_snapshots (entity_key, entity_id, entity_type, title, username, phone_number, dc_id, lookup_count, snapshot_json, updated_at)
                       VALUES (?, ?, ?, ?, ?, '', NULL, 1, ?, ?)
                       ON CONFLICT (entity_key) DO NOTHING""",
                    ekey, entity_id, entity_type, name_clean, uname, snap_json, now,
                )
            else:
                await self._exec(
                    "INSERT OR IGNORE INTO entity_snapshots (entity_key, entity_id, entity_type, title, username, phone_number, dc_id, lookup_count, snapshot_json, updated_at) VALUES (?, ?, ?, ?, ?, '', NULL, 1, ?, ?)",
                    ekey, entity_id, entity_type, name_clean, uname, snap_json, now,
                )
            self._passive_mem[entity_id] = (name_clean, uname, now)
            return []

        try:
            prev_data = json.loads(prev["snapshot_json"])
        except Exception:
            prev_data = {}

        old_name = prev_data.get("full_name") or prev_data.get("title") or prev.get("title") or ""
        old_un = (prev_data.get("username") or prev.get("username") or "").lstrip("@")
        diffs = [("Name", old_name, name_clean), ("Username", old_un, uname)]
        for fname, ov, nv in diffs:
            if nv != ov and (ov or nv):
                changes.append({"field": fname, "old": ov, "new": nv, "at": now})
                await self._exec(
                    "INSERT INTO entity_history (entity_key, entity_id, field_name, old_value, new_value, detected_at) VALUES (?, ?, ?, ?, ?, ?)",
                    prev["entity_key"], entity_id, fname, ov, nv, now,
                )

        if changes:
            self._snap_mem.pop(prev["entity_key"], None)
            self._hist_mem.pop(prev["entity_key"], None)
            prev_data["full_name"] = name_clean
            prev_data["title"] = name_clean
            prev_data["username"] = uname or None
            if uname and uname not in (prev_data.get("all_usernames") or []):
                prev_data["all_usernames"] = [uname] + [u for u in (prev_data.get("all_usernames") or []) if u != uname]
            prev_data.setdefault("first_seen_ts", prev.get("updated_at") or now)
            await self._exec(
                "UPDATE entity_snapshots SET title = ?, username = ?, snapshot_json = ?, updated_at = ? WHERE entity_key = ?",
                name_clean, uname, json.dumps(prev_data, ensure_ascii=False), now, prev["entity_key"],
            )

        if len(self._passive_mem) > 4000:
            self._passive_mem.clear()
        self._passive_mem[entity_id] = (name_clean, uname, now)
        return changes

    async def sync_passive_batch(self, peers: list[tuple[Any, ...]]) -> list[tuple[int, list[dict[str, Any]]]]:
        """Single-query startup/warmup baseline sync + offline change detector across 200+ dialogs & contacts."""
        now = time.time()
        deduped: dict[int, tuple[int, str, str, str, bool]] = {}
        for item in peers:
            eid, etype, fname, un = item[0], item[1], item[2], item[3]
            full_un = bool(item[4]) if len(item) > 4 else True
            if not eid:
                continue
            un_c = (un or "").lstrip("@")
            nm_c = (fname or "").strip() or f"User {eid}"
            mem = self._passive_mem.get(eid)
            prev_full = deduped.get(eid)
            if prev_full and prev_full[4] and not full_un:
                continue
            if mem and mem[0] == nm_c and (mem[1] == un_c or (not full_un and not un_c and mem[1])):
                continue
            deduped[eid] = (eid, etype, nm_c, un_c, full_un)
        if not deduped:
            return []

        ids = list(deduped.keys())
        if self.is_pg:
            existing_rows = await self._fetchall(
                "SELECT entity_key, entity_id, title, username, snapshot_json, updated_at FROM entity_snapshots WHERE entity_id = ANY($1::bigint[])",
                ids,
            )
        else:
            ph = ",".join("?" for _ in ids)
            existing_rows = await self._fetchall(
                f"SELECT entity_key, entity_id, title, username, snapshot_json, updated_at FROM entity_snapshots WHERE entity_id IN ({ph})",
                *ids,
            )
        by_eid: dict[int, dict[str, Any]] = {}
        for r in existing_rows:
            if r.get("entity_id") is not None:
                by_eid[int(r["entity_id"])] = r

        detected_all: list[tuple[int, list[dict[str, Any]]]] = []
        for eid, (_, etype, nm_c, un_c, full_un) in deduped.items():
            prev = by_eid.get(eid)
            ekey = f"{etype}:{eid}"
            if not prev:
                base_snap = {
                    "source": "MTProto Warmup Baseline",
                    "is_partial": True,
                    "entity_type": etype,
                    "entity_id": eid,
                    "peer_id": abs(int(str(eid).replace("-100", ""))),
                    "title": nm_c,
                    "full_name": nm_c,
                    "username": un_c or None,
                    "all_usernames": [un_c] if un_c else [],
                    "first_seen_ts": now,
                    "lookup_count": 1,
                    "badges": ["Standard"],
                }
                sjson = json.dumps(base_snap, ensure_ascii=False)
                if self.is_pg:
                    await self._exec(
                        "INSERT INTO entity_snapshots (entity_key, entity_id, entity_type, title, username, phone_number, dc_id, lookup_count, snapshot_json, updated_at) VALUES (?, ?, ?, ?, ?, '', NULL, 1, ?, ?) ON CONFLICT (entity_key) DO NOTHING",
                        ekey, eid, etype, nm_c, un_c, sjson, now,
                    )
                else:
                    await self._exec(
                        "INSERT OR IGNORE INTO entity_snapshots (entity_key, entity_id, entity_type, title, username, phone_number, dc_id, lookup_count, snapshot_json, updated_at) VALUES (?, ?, ?, ?, ?, '', NULL, 1, ?, ?)",
                        ekey, eid, etype, nm_c, un_c, sjson, now,
                    )
                self._passive_mem[eid] = (nm_c, un_c, now)
                continue

            try:
                pdata = json.loads(prev["snapshot_json"])
            except Exception:
                pdata = {}
            old_nm = (pdata.get("full_name") or pdata.get("title") or prev.get("title") or "").strip()
            old_un = (pdata.get("username") or prev.get("username") or "").lstrip("@")
            # Never clear an existing collectible/chat username when dialog source omitted user.usernames
            effective_un = old_un if (not full_un and not un_c and old_un) else un_c
            changes: list[dict[str, Any]] = []
            for fname_k, ov, nv in [("Name", old_nm, nm_c), ("Username", old_un, effective_un)]:
                if nv != ov and (ov or nv):
                    changes.append({"field": fname_k, "old": ov, "new": nv, "at": now})
                    await self._exec(
                        "INSERT INTO entity_history (entity_key, entity_id, field_name, old_value, new_value, detected_at) VALUES (?, ?, ?, ?, ?, ?)",
                        prev["entity_key"], eid, fname_k, ov, nv, now,
                    )
            if changes:
                self._snap_mem.pop(prev["entity_key"], None)
                self._hist_mem.pop(prev["entity_key"], None)
                pdata["full_name"] = nm_c
                pdata["title"] = nm_c
                pdata["username"] = effective_un or None
                if effective_un and effective_un not in (pdata.get("all_usernames") or []):
                    pdata["all_usernames"] = [effective_un] + [u for u in (pdata.get("all_usernames") or []) if u != effective_un]
                pdata.setdefault("first_seen_ts", prev.get("updated_at") or now)
                await self._exec(
                    "UPDATE entity_snapshots SET title = ?, username = ?, snapshot_json = ?, updated_at = ? WHERE entity_key = ?",
                    nm_c, effective_un, json.dumps(pdata, ensure_ascii=False), now, prev["entity_key"],
                )
                detected_all.append((eid, changes))
            self._passive_mem[eid] = (nm_c, effective_un, now)
        return detected_all

    async def resolve_entity_id_by_old_username(self, username: str) -> int | None:
        un = (username or "").strip().lstrip("@").lower()
        if not un:
            return None
        row = await self._fetchone(
            "SELECT entity_id FROM entity_history WHERE entity_id IS NOT NULL AND field_name IN ('Username', 'username', 'Extra Usernames') AND (LOWER(old_value) = ? OR LOWER(new_value) = ?) ORDER BY detected_at DESC LIMIT 1",
            un, un,
        )
        return int(row["entity_id"]) if row and row.get("entity_id") else None

    async def find_collisions(self, entity_id: int | None, usernames: list[str] | None, full_name: str = "") -> list[dict[str, Any]]:
        """Detect reclaimed @handles or display-name clones/impostors across different Entity IDs."""
        if not entity_id:
            return []
        hits: list[dict[str, Any]] = []
        seen_eids: set[int] = set()
        for un in (usernames or [])[:3]:
            ul = (un or "").strip().lstrip("@").lower()
            if not ul:
                continue
            rows_su = await self._fetchall(
                "SELECT entity_id, title, updated_at FROM entity_snapshots WHERE entity_id IS NOT NULL AND entity_id != ? AND LOWER(username) = ? ORDER BY updated_at DESC LIMIT 4",
                entity_id, ul,
            )
            for r in rows_su:
                oid = int(r["entity_id"])
                if oid not in seen_eids:
                    seen_eids.add(oid)
                    hits.append({"kind": f"@{un} active on other peer ({r.get('title') or oid})", "other_id": oid, "at": r.get("updated_at")})
            rows_h = await self._fetchall(
                "SELECT entity_id, MAX(detected_at) AS detected_at FROM entity_history WHERE entity_id IS NOT NULL AND entity_id != ? AND field_name IN ('Username', 'username', 'Extra Usernames') AND (LOWER(old_value) = ? OR LOWER(new_value) = ?) GROUP BY entity_id ORDER BY detected_at DESC LIMIT 4",
                entity_id, ul, ul,
            )
            for r in rows_h:
                oid = int(r["entity_id"])
                if oid not in seen_eids:
                    seen_eids.add(oid)
                    hits.append({"kind": f"@{un} handle reuse", "other_id": oid, "at": r.get("detected_at")})
        nm = (full_name or "").strip().lower()
        if len(nm) >= 3 and not nm.startswith("user "):
            rows_s = await self._fetchall(
                "SELECT entity_id, username, updated_at FROM entity_snapshots WHERE entity_id IS NOT NULL AND entity_id != ? AND LOWER(title) = ? ORDER BY updated_at DESC LIMIT 4",
                entity_id, nm,
            )
            for r in rows_s:
                oid = int(r["entity_id"])
                if oid not in seen_eids:
                    seen_eids.add(oid)
                    hits.append({"kind": f"Same name clone (@{r.get('username') or 'no_un'})", "other_id": oid, "at": r.get("updated_at")})
        return hits[:5]

    async def watch_peer(self, target_key: str, entity_id: int | None, username: str | None, entity_type: str, full_name: str, watcher_id: int, notify: bool = True) -> None:
        now = time.time()
        nval = notify if self.is_pg else (1 if notify else 0)
        un = (username or "").lstrip("@")
        if self.is_pg:
            await self._exec(
                """INSERT INTO watched_peers (target_key, entity_id, username, entity_type, full_name, watcher_id, notify, added_at, last_checked_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT (target_key) DO UPDATE SET username=EXCLUDED.username, full_name=EXCLUDED.full_name, watcher_id=EXCLUDED.watcher_id, notify=EXCLUDED.notify""",
                target_key, entity_id, un, entity_type, full_name, watcher_id, nval, now, now,
            )
        else:
            await self._exec(
                "INSERT OR REPLACE INTO watched_peers (target_key, entity_id, username, entity_type, full_name, watcher_id, notify, added_at, last_checked_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                target_key, entity_id, un, entity_type, full_name, watcher_id, nval, now, now,
            )
        self._watched_cache = None

    async def unwatch_peer(self, entity_id: int | None = None, target_key: str = "") -> None:
        if entity_id:
            await self._exec("DELETE FROM watched_peers WHERE entity_id = ?", entity_id)
        if target_key:
            await self._exec("DELETE FROM watched_peers WHERE target_key = ?", target_key)
        self._watched_cache = None

    async def is_watched(self, entity_id: int | None = None, target_key: str = "") -> bool:
        now = time.time()
        if not self._watched_cache or (now - self._watched_cache[0]) >= 30.0:
            rows = await self._fetchall("SELECT target_key, entity_id FROM watched_peers")
            eids = {int(r["entity_id"]) for r in rows if r.get("entity_id")}
            tkeys = {str(r["target_key"]) for r in rows if r.get("target_key")}
            self._watched_cache = (now, eids, tkeys)
        _, eids, tkeys = self._watched_cache
        if entity_id and int(entity_id) in eids:
            return True
        if target_key and target_key in tkeys:
            return True
        return False

    async def list_watched_peers(self, limit: int = 30) -> list[dict[str, Any]]:
        return await self._fetchall("SELECT * FROM watched_peers ORDER BY last_checked_at ASC LIMIT ?", limit)

    async def update_watched_check(self, target_key: str) -> None:
        await self._exec("UPDATE watched_peers SET last_checked_at = ? WHERE target_key = ?", time.time(), target_key)

    async def get_snapshot(self, entity_key: str = "", entity_id: int | None = None, username: str = "") -> dict[str, Any] | None:
        row = None
        if entity_key:
            row = await self._fetchone("SELECT * FROM entity_snapshots WHERE entity_key = ?", entity_key)
        elif entity_id:
            row = await self._fetchone("SELECT * FROM entity_snapshots WHERE entity_id = ? ORDER BY updated_at DESC LIMIT 1", entity_id)
        elif username:
            un = username.lstrip("@").lower()
            row = await self._fetchone("SELECT * FROM entity_snapshots WHERE LOWER(username) = ? ORDER BY updated_at DESC LIMIT 1", un)
        if not row:
            return None
        try:
            data = json.loads(row["snapshot_json"])
            data["lookup_count"] = row["lookup_count"]
            return data
        except Exception:
            return None

    async def get_history(self, entity_id: int | None = None, entity_key: str = "", limit: int = 20) -> list[dict[str, Any]]:
        if entity_id:
            return await self._fetchall(
                "SELECT field_name, old_value, new_value, detected_at FROM entity_history WHERE entity_id = ? AND field_name NOT IN ('Status Badges', 'Profile Media') ORDER BY detected_at DESC LIMIT ?",
                entity_id, limit,
            )
        if entity_key:
            return await self._fetchall(
                "SELECT field_name, old_value, new_value, detected_at FROM entity_history WHERE entity_key = ? AND field_name NOT IN ('Status Badges', 'Profile Media') ORDER BY detected_at DESC LIMIT ?",
                entity_key, limit,
            )
        return []

    async def list_snapshots(self, entity_type: str = "all", q: str = "", limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
        clauses = []
        args: list[Any] = []
        if entity_type and entity_type != "all":
            if entity_type == "group":
                clauses.append("entity_type IN ('group', 'supergroup', 'forum')")
            else:
                clauses.append("entity_type = ?")
                args.append(entity_type)
        if q:
            like = f"%{q.lower()}%"
            clauses.append("(LOWER(title) LIKE ? OR LOWER(username) LIKE ? OR CAST(entity_id AS TEXT) LIKE ? OR LOWER(phone_number) LIKE ?)")
            args.extend([like, like, like, like])
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        args.extend([limit, offset])
        rows = await self._fetchall(
            f"SELECT entity_key, entity_id, entity_type, title, username, phone_number, dc_id, lookup_count, snapshot_json, updated_at FROM entity_snapshots {where} ORDER BY updated_at DESC LIMIT ? OFFSET ?",
            *args,
        )
        return rows

    async def delete_snapshot(self, entity_key: str) -> None:
        await self._exec("DELETE FROM entity_snapshots WHERE entity_key = ?", entity_key)

    async def save_contact(self, rec: dict[str, Any]) -> None:
        now = time.time()
        ckey = rec.get("contact_key") or f"c:{rec.get('phone_number') or rec.get('contact_user_id')}"
        if self.is_pg:
            await self._exec(
                """INSERT INTO contact_exports (contact_key, contact_user_id, full_name, phone_number, username, country, vcard_raw, saved_by, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT (contact_key) DO UPDATE SET full_name=EXCLUDED.full_name, phone_number=EXCLUDED.phone_number, username=EXCLUDED.username, country=EXCLUDED.country, vcard_raw=EXCLUDED.vcard_raw, updated_at=EXCLUDED.updated_at""",
                ckey, rec.get("contact_user_id"), rec.get("full_name"), rec.get("phone_number"),
                rec.get("username"), rec.get("country"), rec.get("vcard_raw"), rec.get("saved_by"), now,
            )
        else:
            await self._exec(
                "INSERT OR REPLACE INTO contact_exports (contact_key, contact_user_id, full_name, phone_number, username, country, vcard_raw, saved_by, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ckey, rec.get("contact_user_id"), rec.get("full_name"), rec.get("phone_number"),
                rec.get("username"), rec.get("country"), rec.get("vcard_raw"), rec.get("saved_by"), now,
            )

    async def list_contacts(self, q: str = "", limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
        if q:
            like = f"%{q.lower()}%"
            return await self._fetchall(
                "SELECT * FROM contact_exports WHERE LOWER(full_name) LIKE ? OR LOWER(phone_number) LIKE ? OR LOWER(username) LIKE ? ORDER BY updated_at DESC LIMIT ? OFFSET ?",
                like, like, like, limit, offset,
            )
        return await self._fetchall("SELECT * FROM contact_exports ORDER BY updated_at DESC LIMIT ? OFFSET ?", limit, offset)

    async def log_event(self, level: str, event_type: str, actor_id: int | None = None, target_key: str = "", detail: str = "") -> None:
        await self._exec(
            "INSERT INTO event_logs (level, event_type, actor_id, target_key, detail, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            level, event_type, actor_id, target_key, detail[:800], time.time(),
        )

    async def save_user_session(
        self,
        user_id: int,
        account_id: int,
        account_name: str,
        account_username: str,
        session_string: str,
    ) -> None:
        now = time.time()
        enc = self._encrypt_session(session_string.strip())
        if self.is_pg:
            await self._exec(
                """INSERT INTO user_sessions (user_id, account_id, account_name, account_username, enc_session, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT (user_id) DO UPDATE SET
                   account_id=EXCLUDED.account_id, account_name=EXCLUDED.account_name,
                   account_username=EXCLUDED.account_username, enc_session=EXCLUDED.enc_session,
                   updated_at=EXCLUDED.updated_at""",
                user_id, account_id, account_name, (account_username or "").lstrip("@"), enc, now, now,
            )
        else:
            await self._exec(
                """INSERT OR REPLACE INTO user_sessions
                   (user_id, account_id, account_name, account_username, enc_session, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                user_id, account_id, account_name, (account_username or "").lstrip("@"), enc, now, now,
            )

    async def get_user_session(self, user_id: int) -> dict[str, Any] | None:
        row = await self._fetchone("SELECT * FROM user_sessions WHERE user_id = ?", user_id)
        if not row:
            return None
        dec = self._decrypt_session(row["enc_session"])
        if not dec:
            return None
        return {
            "user_id": int(row["user_id"]),
            "account_id": int(row["account_id"] or 0),
            "account_name": row.get("account_name") or "",
            "account_username": row.get("account_username") or "",
            "session_string": dec,
            "created_at": row.get("created_at"),
            "updated_at": row.get("updated_at"),
        }

    async def delete_user_session(self, user_id: int) -> bool:
        row = await self._fetchone("SELECT user_id FROM user_sessions WHERE user_id = ?", user_id)
        if not row:
            return False
        await self._exec("DELETE FROM user_sessions WHERE user_id = ?", user_id)
        return True

    async def list_user_sessions_safe(self) -> list[dict[str, Any]]:
        rows = await self._fetchall(
            "SELECT user_id, account_id, account_name, account_username, created_at, updated_at FROM user_sessions ORDER BY updated_at DESC"
        )
        return [
            {
                "user_id": int(r["user_id"]),
                "account_id": int(r["account_id"] or 0),
                "account_name": r.get("account_name") or "",
                "account_username": r.get("account_username") or "",
                "created_at": r.get("created_at"),
                "updated_at": r.get("updated_at"),
            }
            for r in rows
        ]

    async def get_stats(self) -> dict[str, int]:
        counts = {}
        for tbl in ("entity_snapshots", "entity_history", "contact_exports", "users", "groups", "event_logs"):
            row = await self._fetchone(f"SELECT COUNT(*) AS cnt FROM {tbl}")
            counts[tbl] = int((row or {}).get("cnt") or 0)
        return counts
