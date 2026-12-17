import json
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
]

DEFAULT_SETTINGS = {
    "AUTO_SAVE_SNAPSHOTS": "true",
    "RICH_UI_ENABLED": "true",
    "EPHEMERAL_GROUP_REPLIES": "true",
    "INLINE_MODE_ENABLED": "true",
    "GROUP_LOOKUP_ENABLED": "true",
    "MULTI_PFP_MAX": "5",
    "HISTORY_TRACKING_ENABLED": "true",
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

    async def init(self) -> None:
        if self.is_pg:
            try:
                self._pool = await asyncpg.create_pool(self.database_url, min_size=1, max_size=5)
                async with self._pool.acquire() as conn:
                    for stmt in SCHEMA_SQL_PG:
                        await conn.execute(stmt)
                await self._seed_defaults()
                return
            except Exception as e:
                print(f"[DB] Postgres init failed ({e}), falling back to SQLite")
                self.is_pg = False

        self._sqlite = await aiosqlite.connect(self.sqlite_path)
        self._sqlite.row_factory = aiosqlite.Row
        for stmt in SCHEMA_SQL_SQLITE:
            await self._sqlite.execute(stmt)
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
        """Store entity snapshot and record any Name/Username/Bio/PFP/Phone changes."""
        now = time.time()
        eid = intel.get("entity_id")
        etype = intel.get("entity_type") or "unknown"
        ekey = f"{etype}:{eid}" if eid else f"{etype}:{intel.get('query') or 'unknown'}"
        title = intel.get("full_name") or intel.get("title") or ""
        username = (intel.get("username") or "").lstrip("@")
        phone = intel.get("phone_number") or ""
        dc_id = intel.get("dc_id")

        prev = await self._fetchone("SELECT * FROM entity_snapshots WHERE entity_key = ?", ekey)
        changes: list[dict[str, Any]] = []
        lookup_count = 1

        if prev:
            lookup_count = int(prev.get("lookup_count") or 1) + 1
            try:
                prev_data = json.loads(prev["snapshot_json"])
            except Exception:
                prev_data = {}

            if track_history:
                watched_fields = [
                    ("full_name", prev_data.get("full_name") or prev_data.get("title") or "", title),
                    ("username", (prev_data.get("username") or "").lstrip("@"), username),
                    ("bio", (prev_data.get("bio") or "").strip(), (intel.get("bio") or "").strip()),
                    ("pfp_count", str(prev_data.get("pfp_count") or 0), str(intel.get("pfp_count") or 0)),
                    ("phone_number", prev_data.get("phone_number") or "", phone),
                ]
                for fname, old_v, new_v in watched_fields:
                    if new_v != old_v and (old_v or new_v):
                        changes.append({"field": fname, "old": old_v, "new": new_v, "at": now})
                        await self._exec(
                            "INSERT INTO entity_history (entity_key, entity_id, field_name, old_value, new_value, detected_at) VALUES (?, ?, ?, ?, ?, ?)",
                            ekey, eid, fname, old_v, new_v, now,
                        )

        intel["lookup_count"] = lookup_count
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

        history = await self.get_history(entity_id=eid, entity_key=ekey, limit=15)
        return {"entity_key": ekey, "lookup_count": lookup_count, "new_changes": changes, "history": history}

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
                "SELECT field_name, old_value, new_value, detected_at FROM entity_history WHERE entity_id = ? ORDER BY detected_at DESC LIMIT ?",
                entity_id, limit,
            )
        if entity_key:
            return await self._fetchall(
                "SELECT field_name, old_value, new_value, detected_at FROM entity_history WHERE entity_key = ? ORDER BY detected_at DESC LIMIT ?",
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

    async def get_stats(self) -> dict[str, int]:
        counts = {}
        for tbl in ("entity_snapshots", "entity_history", "contact_exports", "users", "groups", "event_logs"):
            row = await self._fetchone(f"SELECT COUNT(*) AS cnt FROM {tbl}")
            counts[tbl] = int((row or {}).get("cnt") or 0)
        return counts
