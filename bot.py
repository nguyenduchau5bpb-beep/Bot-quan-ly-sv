"""bot.py — BOT QUẢN LÝ SERVER DISCORD (1 file duy nhất, chạy trên Render).

Nhóm lệnh: /menu /ping /cauhinh /kenh /danhmuc /role /admin /baove /mod /thongke /tudong /voice /nhac /phong /xu /game /tienich /congdong
/chu (chỉ chủ bot) để điều hành tất cả server.
Dashboard web: mở địa chỉ Render của bot để xem trang thống kê trực tiếp (+ /bangvang/<id server> nếu bật).
Thông báo vào/rời: embed có icon + card GIF động tự tạo (hoặc GIF riêng) — /cauhinh kieuchao, gif, xemthu.
Nhạc: SoundCloud (tự động), radio, file mp3 — không phụ thuộc YouTube. Tùy chọn: YT_COOKIES_FILE, YT_PROXY, YT_CLIENTS, MUSIC_PREFER.
Biến môi trường thêm: ERROR_CHANNEL_ID (báo lỗi tự động), INVITE_URL (link mời tùy chỉnh).
Lưu trữ: SQLite (đặt DB_PATH vào Persistent Disk) + sao lưu tự động lên kênh Discord (BACKUP_CHANNEL_ID).
Biến môi trường: DISCORD_TOKEN (bắt buộc), DB_PATH, BACKUP_CHANNEL_ID, BACKUP_HOURS, YT_COOKIES_FILE.
"""
import asyncio
import colorsys
import datetime
import hashlib
import html
import io
import json
import logging
import math
import os
import random
import re
import shutil
import sys
import sqlite3
import threading
import time
import traceback
import unicodedata
from collections import defaultdict, deque
from typing import Optional

import aiohttp
import discord
import yt_dlp
from discord import app_commands
from discord.ext import commands, tasks
from discord.ui import Button, Modal, Select, TextInput, View
from flask import Flask, jsonify

try:
    from PIL import Image, ImageDraw, ImageFont
    PIL_OK = True
except Exception:  # chưa cài Pillow -> thông báo vào/rời dùng embed thường
    PIL_OK = False


# ============================================================================
# 1. DATABASE (SQLite bền vững, cache cấu hình, thao tác nguyên tử)
# ============================================================================

DEFAULT_DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot_database.db")
DB_FILE = os.environ.get("DB_PATH", DEFAULT_DB)
_lock = asyncio.Lock()


def connect() -> sqlite3.Connection:
    parent = os.path.dirname(os.path.abspath(DB_FILE))
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(DB_FILE, timeout=20.0)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=20000;")
    return conn


async def run(fn, *args):
    """Chạy hàm đồng bộ trong thread, tuần tự hóa bằng khóa để tránh 'database is locked'."""
    async with _lock:
        return await asyncio.to_thread(fn, *args)


# ----------------------------------------------------------------------------
# CẤU HÌNH SERVER (key-value, có kiểu và giá trị mặc định)
# ----------------------------------------------------------------------------
DEFAULT_BADWORDS = ["dm", "vl", "vcl", "cc", "ngu", "loz", "cac"]

SPEC: dict[str, tuple[str, object]] = {
    # kênh / role
    "welcome_channel": ("int", None), "goodbye_channel": ("int", None), "log_channel": ("int", None),
    "app_channel": ("int", None), "trap_channel": ("int", None), "verify_channel": ("int", None),
    "ticket_category": ("int", None), "temp_voice_channel": ("int", None), "voice247": ("int", None),
    "auto_role": ("int", None), "verify_role": ("int", None), "staff_role": ("int", None),
    "ticket_roles": ("list", []), "self_roles": ("list", []), "whitelist": ("list", []),
    "welcome_text": ("str", None), "lockdown_state": ("str", ""),
    # bảo vệ
    "antilink": ("int", 1), "antilink_mode": ("str", "all"),
    "antilink_channels": ("list", []), "allowlink_channels": ("list", []),
    "antispam": ("int", 1), "antispam_mode": ("str", "all"),
    "antispam_channels": ("list", []), "allowspam_channels": ("list", []),
    "antinuke": ("int", 1), "nuke_limit": ("int", 3), "nuke_punish": ("str", "strip"),
    "antimention": ("int", 1), "mention_limit": ("int", 5), "antidup": ("int", 1),
    "antiraid": ("int", 1), "raid_limit": ("int", 6), "min_age_days": ("int", 3), "raid_mode": ("int", 0),
    "badwords": ("words", DEFAULT_BADWORDS),
}

_cache: dict[int, dict] = {}


def parse_ids(raw) -> list[int]:
    out: list[int] = []
    for part in str(raw or "").split(","):
        part = part.strip()
        if part.isdigit() and int(part) not in out:
            out.append(int(part))
    return out


def _parse(kind: str, raw, default):
    if raw is None:
        return list(default) if isinstance(default, list) else default
    if kind == "int":
        try:
            return int(raw)
        except (TypeError, ValueError):
            return default
    if kind == "list":
        return parse_ids(raw)
    if kind == "words":
        return [w.strip().lower() for w in str(raw).split(",") if w.strip()]
    return str(raw)


def _ser(value) -> str:
    if isinstance(value, (list, tuple, set)):
        return ",".join(str(x) for x in value)
    return str(value)


def _load_sync(gid: int) -> dict:
    conn = connect()
    rows = conn.execute("SELECT key, value FROM settings WHERE guild_id = ?", (gid,)).fetchall()
    conn.close()
    raw = dict(rows)
    return {k: _parse(kind, raw.get(k), default) for k, (kind, default) in SPEC.items()}


async def cfg(gid: int) -> dict:
    """Lấy cấu hình server (bản sao, có thể sửa tự do)."""
    c = _cache.get(gid)
    if c is None:
        c = await run(_load_sync, gid)
        _cache[gid] = c
    return {k: (list(v) if isinstance(v, list) else v) for k, v in c.items()}


async def set_cfg(gid: int, key: str, value):
    if key not in SPEC:
        raise KeyError(f"Cấu hình không hợp lệ: {key}")

    def w():
        conn = connect()
        if value is None:
            conn.execute("DELETE FROM settings WHERE guild_id = ? AND key = ?", (gid, key))
        else:
            conn.execute("INSERT OR REPLACE INTO settings (guild_id, key, value) VALUES (?, ?, ?)", (gid, key, _ser(value)))
        conn.commit()
        conn.close()

    await run(w)
    c = _cache.get(gid)
    if c is not None:
        kind, default = SPEC[key]
        c[key] = _parse(kind, None if value is None else _ser(value), default)


def clear_cache():
    _cache.clear()


# ----------------------------------------------------------------------------
# KHỞI TẠO SCHEMA + MIGRATION TỪ BẢN CŨ
# ----------------------------------------------------------------------------
def init():
    conn = connect()
    cur = conn.cursor()
    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS settings (
            guild_id INTEGER, key TEXT, value TEXT, PRIMARY KEY (guild_id, key)
        );
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            xu INTEGER DEFAULT 1000, warns INTEGER DEFAULT 0, xp INTEGER DEFAULT 0,
            level INTEGER DEFAULT 1, title TEXT DEFAULT 'Thành Viên', afk_reason TEXT,
            last_daily INTEGER DEFAULT 0, streak INTEGER DEFAULT 0, last_work INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS tickets (
            channel_id INTEGER PRIMARY KEY, guild_id INTEGER, owner_id INTEGER, created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS applications (
            app_id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER, user_id INTEGER,
            discord_name TEXT, age TEXT, reason TEXT, contribution TEXT, free_time TEXT,
            status TEXT DEFAULT 'pending', created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS giveaways (
            message_id INTEGER PRIMARY KEY, guild_id INTEGER, channel_id INTEGER, prize TEXT,
            host_id INTEGER, entries TEXT DEFAULT '', ended INTEGER DEFAULT 0,
            end_ts INTEGER DEFAULT 0, winners INTEGER DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS reminders (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, channel_id INTEGER,
            text TEXT, due_ts INTEGER, done INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS warnlog (
            id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER, user_id INTEGER,
            mod_id INTEGER, reason TEXT, ts INTEGER
        );
        CREATE INDEX IF NOT EXISTS idx_warn ON warnlog (guild_id, user_id);
        CREATE INDEX IF NOT EXISTS idx_rem ON reminders (done, due_ts);
        """
    )

    def add_cols(table: str, cols: dict):
        existing = {r[1] for r in cur.execute(f"PRAGMA table_info({table})").fetchall()}
        for col, decl in cols.items():
            if col not in existing:
                cur.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")

    add_cols("users", {"afk_reason": "TEXT", "last_daily": "INTEGER DEFAULT 0", "streak": "INTEGER DEFAULT 0", "last_work": "INTEGER DEFAULT 0"})
    add_cols("giveaways", {"channel_id": "INTEGER", "end_ts": "INTEGER DEFAULT 0", "winners": "INTEGER DEFAULT 1"})

    # Migration: bảng config cũ (mỗi cột 1 cấu hình) -> bảng settings mới
    has_old = cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='config'").fetchone()
    has_new = cur.execute("SELECT 1 FROM settings LIMIT 1").fetchone()
    if has_old and not has_new:
        cols = [r[1] for r in cur.execute("PRAGMA table_info(config)").fetchall()]
        for row in cur.execute("SELECT * FROM config").fetchall():
            gid = row[cols.index("guild_id")]
            for c, v in zip(cols, row):
                if c in SPEC and v is not None and v != "":
                    cur.execute("INSERT OR REPLACE INTO settings (guild_id, key, value) VALUES (?, ?, ?)", (gid, c, str(v)))
    conn.commit()
    conn.close()


init()


# ----------------------------------------------------------------------------
# NGƯỜI DÙNG: XU / LEVEL / DAILY / WORK
# ----------------------------------------------------------------------------
USER_FIELDS = {"xu", "warns", "xp", "level", "title", "afk_reason", "last_daily", "streak", "last_work"}


def _ensure(cur, uid: int):
    cur.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (uid,))


def _get_user_sync(uid: int) -> dict:
    conn = connect()
    cur = conn.cursor()
    _ensure(cur, uid)
    conn.commit()
    row = cur.execute(
        "SELECT xu, xp, level, title, afk_reason, last_daily, streak, last_work FROM users WHERE user_id = ?", (uid,)
    ).fetchone()
    conn.close()
    return {
        "xu": int(row[0]), "xp": int(row[1]), "level": int(row[2]), "title": row[3] or "Thành Viên",
        "afk_reason": row[4], "last_daily": int(row[5] or 0), "streak": int(row[6] or 0), "last_work": int(row[7] or 0),
    }


async def get_user(uid: int) -> dict:
    return await run(_get_user_sync, uid)


async def set_fields(uid: int, **fields):
    items = [(k, v) for k, v in fields.items() if k in USER_FIELDS]
    if not items:
        return

    def w():
        conn = connect()
        cur = conn.cursor()
        _ensure(cur, uid)
        for k, v in items:
            cur.execute(f"UPDATE users SET {k} = ? WHERE user_id = ?", (v, uid))
        conn.commit()
        conn.close()

    await run(w)


async def add_xu(uid: int, delta: int) -> int:
    def w():
        conn = connect()
        cur = conn.cursor()
        _ensure(cur, uid)
        cur.execute("UPDATE users SET xu = MAX(0, xu + ?) WHERE user_id = ?", (delta, uid))
        conn.commit()
        val = int(cur.execute("SELECT xu FROM users WHERE user_id = ?", (uid,)).fetchone()[0])
        conn.close()
        return val

    return await run(w)


async def transfer(src: int, dst: int, amount: int) -> bool:
    def w():
        conn = connect()
        cur = conn.cursor()
        _ensure(cur, src)
        _ensure(cur, dst)
        cur.execute("UPDATE users SET xu = xu - ? WHERE user_id = ? AND xu >= ?", (amount, src, amount))
        if cur.rowcount != 1:
            conn.rollback()
            conn.close()
            return False
        cur.execute("UPDATE users SET xu = xu + ? WHERE user_id = ?", (amount, dst))
        conn.commit()
        conn.close()
        return True

    return await run(w)


async def claim_daily(uid: int, base: int = 2000, step: int = 250, cooldown: int = 86400):
    """Trả (ok, giây_còn_lại, xu_mới, streak, thưởng). Streak tăng nếu điểm danh liên tiếp trong 48h."""
    def w():
        now = int(time.time())
        conn = connect()
        cur = conn.cursor()
        _ensure(cur, uid)
        last, streak = cur.execute("SELECT last_daily, streak FROM users WHERE user_id = ?", (uid,)).fetchone()
        last, streak = int(last or 0), int(streak or 0)
        if now - last < cooldown:
            conn.close()
            return False, cooldown - (now - last), 0, streak, 0
        streak = streak + 1 if (last and now - last <= cooldown * 2) else 1
        reward = base + min(streak, 7) * step
        cur.execute("UPDATE users SET xu = xu + ?, last_daily = ?, streak = ? WHERE user_id = ?", (reward, now, streak, uid))
        conn.commit()
        xu = int(cur.execute("SELECT xu FROM users WHERE user_id = ?", (uid,)).fetchone()[0])
        conn.close()
        return True, 0, xu, streak, reward

    return await run(w)


async def claim_work(uid: int, cooldown: int = 3600, lo: int = 300, hi: int = 900):
    def w():
        now = int(time.time())
        conn = connect()
        cur = conn.cursor()
        _ensure(cur, uid)
        last = int(cur.execute("SELECT last_work FROM users WHERE user_id = ?", (uid,)).fetchone()[0] or 0)
        if now - last < cooldown:
            conn.close()
            return False, cooldown - (now - last), 0, 0
        reward = random.randint(lo, hi)
        cur.execute("UPDATE users SET xu = xu + ?, last_work = ? WHERE user_id = ?", (reward, now, uid))
        conn.commit()
        xu = int(cur.execute("SELECT xu FROM users WHERE user_id = ?", (uid,)).fetchone()[0])
        conn.close()
        return True, 0, xu, reward

    return await run(w)


def load_afk_sync() -> dict:
    conn = connect()
    data = {int(r[0]): r[1] for r in conn.execute("SELECT user_id, afk_reason FROM users WHERE afk_reason IS NOT NULL AND afk_reason != ''")}
    conn.close()
    return data


async def top_users(order_sql: str) -> list:
    def w():
        conn = connect()
        rows = conn.execute(f"SELECT user_id, xu, title, level, xp FROM users ORDER BY {order_sql} LIMIT 300").fetchall()
        conn.close()
        return rows

    return await run(w)


# ----------------------------------------------------------------------------
# CẢNH CÁO (theo từng server)
# ----------------------------------------------------------------------------
async def warn_add(gid: int, uid: int, mod_id: int, reason: str) -> int:
    def w():
        conn = connect()
        conn.execute("INSERT INTO warnlog (guild_id, user_id, mod_id, reason, ts) VALUES (?, ?, ?, ?, ?)",
                     (gid, uid, mod_id, reason[:300], int(time.time())))
        conn.commit()
        n = conn.execute("SELECT COUNT(*) FROM warnlog WHERE guild_id = ? AND user_id = ?", (gid, uid)).fetchone()[0]
        conn.close()
        return int(n)

    return await run(w)


async def warn_count(gid: int, uid: int) -> int:
    def w():
        conn = connect()
        n = conn.execute("SELECT COUNT(*) FROM warnlog WHERE guild_id = ? AND user_id = ?", (gid, uid)).fetchone()[0]
        conn.close()
        return int(n)

    return await run(w)


async def warn_list(gid: int, uid: int, limit: int = 10) -> list:
    def w():
        conn = connect()
        rows = conn.execute("SELECT mod_id, reason, ts FROM warnlog WHERE guild_id = ? AND user_id = ? ORDER BY id DESC LIMIT ?",
                            (gid, uid, limit)).fetchall()
        conn.close()
        return rows

    return await run(w)


async def warn_clear(gid: int, uid: int):
    def w():
        conn = connect()
        conn.execute("DELETE FROM warnlog WHERE guild_id = ? AND user_id = ?", (gid, uid))
        conn.commit()
        conn.close()

    await run(w)


# ----------------------------------------------------------------------------
# TICKET / ĐƠN TUYỂN
# ----------------------------------------------------------------------------
async def ticket_create(channel_id: int, guild_id: int, owner_id: int):
    def w():
        import datetime
        conn = connect()
        conn.execute("INSERT OR REPLACE INTO tickets (channel_id, guild_id, owner_id, created_at) VALUES (?, ?, ?, ?)",
                     (channel_id, guild_id, owner_id, datetime.datetime.now(datetime.timezone.utc).isoformat()))
        conn.commit()
        conn.close()

    await run(w)


async def ticket_delete(channel_id: int):
    def w():
        conn = connect()
        conn.execute("DELETE FROM tickets WHERE channel_id = ?", (channel_id,))
        conn.commit()
        conn.close()

    await run(w)


async def ticket_owner(channel_id: int):
    def w():
        conn = connect()
        row = conn.execute("SELECT owner_id FROM tickets WHERE channel_id = ?", (channel_id,)).fetchone()
        conn.close()
        return int(row[0]) if row else None

    return await run(w)


async def user_tickets(guild_id: int, owner_id: int) -> list[int]:
    def w():
        conn = connect()
        rows = conn.execute("SELECT channel_id FROM tickets WHERE guild_id = ? AND owner_id = ?", (guild_id, owner_id)).fetchall()
        conn.close()
        return [int(r[0]) for r in rows]

    return await run(w)


async def app_create(guild_id, user_id, discord_name, age, reason, contribution, free_time) -> int:
    def w():
        import datetime
        conn = connect()
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO applications (guild_id, user_id, discord_name, age, reason, contribution, free_time, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)",
            (guild_id, user_id, discord_name, age, reason, contribution, free_time,
             datetime.datetime.now(datetime.timezone.utc).isoformat()),
        )
        app_id = cur.lastrowid
        conn.commit()
        conn.close()
        return int(app_id)

    return await run(w)


async def app_status(app_id: int, status: str):
    def w():
        conn = connect()
        conn.execute("UPDATE applications SET status = ? WHERE app_id = ?", (status, app_id))
        conn.commit()
        conn.close()

    await run(w)


# ----------------------------------------------------------------------------
# GIVEAWAY (có hẹn giờ tự bốc thăm)
# ----------------------------------------------------------------------------
async def ga_create(message_id, guild_id, channel_id, prize, host_id, end_ts, winners):
    def w():
        conn = connect()
        conn.execute(
            "INSERT OR REPLACE INTO giveaways (message_id, guild_id, channel_id, prize, host_id, entries, ended, end_ts, winners) "
            "VALUES (?, ?, ?, ?, ?, '', 0, ?, ?)",
            (message_id, guild_id, channel_id, prize, host_id, end_ts, winners),
        )
        conn.commit()
        conn.close()

    await run(w)


async def ga_get(message_id: int):
    def w():
        conn = connect()
        row = conn.execute(
            "SELECT guild_id, channel_id, prize, host_id, entries, ended, end_ts, winners FROM giveaways WHERE message_id = ?",
            (message_id,),
        ).fetchone()
        conn.close()
        if not row:
            return None
        return {"guild_id": row[0], "channel_id": row[1], "prize": row[2], "host_id": int(row[3]),
                "entries": parse_ids(row[4]), "ended": int(row[5]), "end_ts": int(row[6] or 0), "winners": int(row[7] or 1)}

    return await run(w)


async def ga_toggle(message_id: int, uid: int):
    def w():
        conn = connect()
        cur = conn.cursor()
        row = cur.execute("SELECT entries, ended FROM giveaways WHERE message_id = ?", (message_id,)).fetchone()
        if not row or row[1]:
            conn.close()
            return None
        entries = parse_ids(row[0])
        if uid in entries:
            entries.remove(uid)
            joined = False
        else:
            entries.append(uid)
            joined = True
        cur.execute("UPDATE giveaways SET entries = ? WHERE message_id = ?", (_ser(entries), message_id))
        conn.commit()
        conn.close()
        return joined, len(entries)

    return await run(w)


async def ga_end(message_id: int):
    def w():
        conn = connect()
        conn.execute("UPDATE giveaways SET ended = 1 WHERE message_id = ?", (message_id,))
        conn.commit()
        conn.close()

    await run(w)


async def ga_due(now: int) -> list[int]:
    def w():
        conn = connect()
        rows = conn.execute("SELECT message_id FROM giveaways WHERE ended = 0 AND end_ts > 0 AND end_ts <= ?", (now,)).fetchall()
        conn.close()
        return [int(r[0]) for r in rows]

    return await run(w)


# ----------------------------------------------------------------------------
# NHẮC NHỞ (lưu DB, sống sót qua restart)
# ----------------------------------------------------------------------------
async def rem_add(user_id: int, channel_id: int | None, text: str, due_ts: int) -> int:
    def w():
        conn = connect()
        cur = conn.cursor()
        cur.execute("INSERT INTO reminders (user_id, channel_id, text, due_ts) VALUES (?, ?, ?, ?)", (user_id, channel_id, text, due_ts))
        rid = cur.lastrowid
        conn.commit()
        conn.close()
        return int(rid)

    return await run(w)


async def rem_due(now: int) -> list:
    def w():
        conn = connect()
        rows = conn.execute("SELECT id, user_id, channel_id, text FROM reminders WHERE done = 0 AND due_ts <= ? LIMIT 50", (now,)).fetchall()
        conn.close()
        return rows

    return await run(w)


async def rem_done(rid: int):
    def w():
        conn = connect()
        conn.execute("UPDATE reminders SET done = 1 WHERE id = ?", (rid,))
        conn.commit()
        conn.close()

    await run(w)


async def rem_list(user_id: int) -> list:
    def w():
        conn = connect()
        rows = conn.execute("SELECT id, text, due_ts FROM reminders WHERE user_id = ? AND done = 0 ORDER BY due_ts LIMIT 15", (user_id,)).fetchall()
        conn.close()
        return rows

    return await run(w)


async def rem_cancel(user_id: int, rid: int) -> bool:
    def w():
        conn = connect()
        cur = conn.cursor()
        cur.execute("UPDATE reminders SET done = 1 WHERE id = ? AND user_id = ? AND done = 0", (rid, user_id))
        ok = cur.rowcount == 1
        conn.commit()
        conn.close()
        return ok

    return await run(w)


# ----------------------------------------------------------------------------
# SAO LƯU / KHÔI PHỤC
# ----------------------------------------------------------------------------
def backup_sync(path: str):
    src = connect()
    dst = sqlite3.connect(path)
    with dst:
        src.backup(dst)
    dst.close()
    src.close()


def is_fresh_sync() -> bool:
    conn = connect()
    a = conn.execute("SELECT COUNT(*) FROM settings").fetchone()[0]
    b = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    conn.close()
    return a == 0 and b == 0


def restore_bytes_sync(data: bytes):
    tmp = DB_FILE + ".restore"
    with open(tmp, "wb") as f:
        f.write(data)
    test = sqlite3.connect(tmp)
    test.execute("SELECT name FROM sqlite_master LIMIT 1").fetchall()
    test.close()
    for suffix in ("-wal", "-shm"):
        try:
            os.remove(DB_FILE + suffix)
        except OSError:
            pass
    os.replace(tmp, DB_FILE)
    _cache.clear()
    init()


def size_bytes() -> int:
    return os.path.getsize(DB_FILE) if os.path.exists(DB_FILE) else 0


# ----------------------------------------------------------------------------
# MỞ RỘNG V2: thống kê, tự trả lời, lịch đăng, tempban, hồ sơ vi phạm, mời, sao lưu cấu trúc, ngân hàng
# ----------------------------------------------------------------------------
SPEC.update({
    "stat_channels": ("list", []), "starboard_channel": ("int", None), "star_threshold": ("int", 3),
    "level_roles": ("str", ""),
})


def init_extra():
    conn = connect()
    cur = conn.cursor()
    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS activity (
            guild_id INTEGER, user_id INTEGER, messages INTEGER DEFAULT 0, voice_min INTEGER DEFAULT 0,
            PRIMARY KEY (guild_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS daily_stats (
            guild_id INTEGER, day TEXT, messages INTEGER DEFAULT 0, joins INTEGER DEFAULT 0, leaves INTEGER DEFAULT 0,
            PRIMARY KEY (guild_id, day)
        );
        CREATE TABLE IF NOT EXISTS autoresponders (
            id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER, word TEXT, reply TEXT, exact INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS schedules (
            id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER, channel_id INTEGER, text TEXT,
            next_ts INTEGER, interval_s INTEGER DEFAULT 0, done INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS tempbans (
            id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER, user_id INTEGER, unban_ts INTEGER, done INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS cases (
            id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER, user_id INTEGER, mod_id INTEGER,
            action TEXT, reason TEXT, ts INTEGER
        );
        CREATE INDEX IF NOT EXISTS idx_cases ON cases (guild_id, user_id);
        CREATE TABLE IF NOT EXISTS starboard (message_id INTEGER PRIMARY KEY, guild_id INTEGER, post_id INTEGER);
        CREATE TABLE IF NOT EXISTS invite_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER, inviter_id INTEGER, invitee_id INTEGER, code TEXT, ts INTEGER
        );
        CREATE INDEX IF NOT EXISTS idx_inv ON invite_log (guild_id, inviter_id);
        CREATE TABLE IF NOT EXISTS snapshots (id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER, ts INTEGER, data TEXT);
        """
    )
    existing = {r[1] for r in cur.execute("PRAGMA table_info(users)").fetchall()}
    for col, decl in (("bank", "INTEGER DEFAULT 0"), ("bank_ts", "INTEGER DEFAULT 0")):
        if col not in existing:
            cur.execute(f"ALTER TABLE users ADD COLUMN {col} {decl}")
    conn.commit()
    conn.close()


init_extra()

VN_TZ = datetime.timezone(datetime.timedelta(hours=7))


def today_vn() -> str:
    return datetime.datetime.now(VN_TZ).strftime("%Y-%m-%d")


# ---- Hoạt động: đệm trong RAM, ghi DB theo lô để nhẹ máy ----
_act_buf: dict = defaultdict(lambda: [0, 0])      # (guild, user) -> [tin nhắn, phút voice]
_day_buf: dict = defaultdict(lambda: [0, 0, 0])   # (guild, ngày) -> [tin nhắn, vào, rời]


def track_message(gid: int, uid: int):
    _act_buf[(gid, uid)][0] += 1
    _day_buf[(gid, today_vn())][0] += 1


def track_voice(gid: int, uid: int):
    _act_buf[(gid, uid)][1] += 1


def track_member(gid: int, joined: bool):
    _day_buf[(gid, today_vn())][1 if joined else 2] += 1


async def flush_activity():
    if not _act_buf and not _day_buf:
        return
    acts = [(g, u, m, v) for (g, u), (m, v) in _act_buf.items()]
    days = [(g, d, m, j, l) for (g, d), (m, j, l) in _day_buf.items()]
    _act_buf.clear()
    _day_buf.clear()

    def w():
        conn = connect()
        conn.executemany(
            "INSERT INTO activity (guild_id, user_id, messages, voice_min) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(guild_id, user_id) DO UPDATE SET messages = messages + excluded.messages, voice_min = voice_min + excluded.voice_min",
            acts)
        conn.executemany(
            "INSERT INTO daily_stats (guild_id, day, messages, joins, leaves) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(guild_id, day) DO UPDATE SET messages = messages + excluded.messages, joins = joins + excluded.joins, leaves = leaves + excluded.leaves",
            days)
        conn.commit()
        conn.close()

    await run(w)


async def act_top(gid: int, col: str, limit: int = 40) -> list:
    if col not in ("messages", "voice_min"):
        raise ValueError(col)

    def w():
        conn = connect()
        rows = conn.execute(f"SELECT user_id, {col} FROM activity WHERE guild_id = ? AND {col} > 0 ORDER BY {col} DESC LIMIT ?", (gid, limit)).fetchall()
        conn.close()
        return rows

    return await run(w)


async def act_user(gid: int, uid: int) -> tuple:
    def w():
        conn = connect()
        row = conn.execute("SELECT messages, voice_min FROM activity WHERE guild_id = ? AND user_id = ?", (gid, uid)).fetchone()
        conn.close()
        return (int(row[0]), int(row[1])) if row else (0, 0)

    return await run(w)


async def day_stats(gid: int, n: int = 7) -> list:
    """Trả [(ngày, tin nhắn, vào, rời)] của n ngày gần nhất, cũ -> mới, ngày trống = 0."""
    days = [(datetime.datetime.now(VN_TZ) - datetime.timedelta(days=k)).strftime("%Y-%m-%d") for k in range(n - 1, -1, -1)]

    def w():
        conn = connect()
        rows = conn.execute("SELECT day, messages, joins, leaves FROM daily_stats WHERE guild_id = ? AND day >= ?", (gid, days[0])).fetchall()
        conn.close()
        return {r[0]: r for r in rows}

    data = await run(w)
    return [(d, *(data[d][1:] if d in data else (0, 0, 0))) for d in days]


# ---- Tự động trả lời ----
async def ar_add(gid: int, word: str, reply: str, exact: bool) -> int:
    def w():
        conn = connect()
        cur = conn.cursor()
        cur.execute("INSERT INTO autoresponders (guild_id, word, reply, exact) VALUES (?, ?, ?, ?)", (gid, word, reply, 1 if exact else 0))
        rid = cur.lastrowid
        conn.commit()
        conn.close()
        return int(rid)

    return await run(w)


async def ar_del(gid: int, rid: int) -> bool:
    def w():
        conn = connect()
        cur = conn.cursor()
        cur.execute("DELETE FROM autoresponders WHERE guild_id = ? AND id = ?", (gid, rid))
        ok = cur.rowcount == 1
        conn.commit()
        conn.close()
        return ok

    return await run(w)


async def ar_list(gid: int) -> list:
    def w():
        conn = connect()
        rows = conn.execute("SELECT id, word, reply, exact FROM autoresponders WHERE guild_id = ? ORDER BY id", (gid,)).fetchall()
        conn.close()
        return rows

    return await run(w)


# ---- Lịch đăng thông báo & tempban ----
async def sch_add(gid: int, cid: int, text: str, next_ts: int, interval_s: int) -> int:
    def w():
        conn = connect()
        cur = conn.cursor()
        cur.execute("INSERT INTO schedules (guild_id, channel_id, text, next_ts, interval_s) VALUES (?, ?, ?, ?, ?)", (gid, cid, text, next_ts, interval_s))
        sid = cur.lastrowid
        conn.commit()
        conn.close()
        return int(sid)

    return await run(w)


async def sch_due(now: int) -> list:
    def w():
        conn = connect()
        rows = conn.execute("SELECT id, guild_id, channel_id, text, interval_s FROM schedules WHERE done = 0 AND next_ts <= ? LIMIT 30", (now,)).fetchall()
        conn.close()
        return rows

    return await run(w)


async def sch_advance(sid: int, next_ts: Optional[int]):
    def w():
        conn = connect()
        if next_ts is None:
            conn.execute("UPDATE schedules SET done = 1 WHERE id = ?", (sid,))
        else:
            conn.execute("UPDATE schedules SET next_ts = ? WHERE id = ?", (next_ts, sid))
        conn.commit()
        conn.close()

    await run(w)


async def sch_list(gid: int) -> list:
    def w():
        conn = connect()
        rows = conn.execute("SELECT id, channel_id, text, next_ts, interval_s FROM schedules WHERE guild_id = ? AND done = 0 ORDER BY next_ts LIMIT 20", (gid,)).fetchall()
        conn.close()
        return rows

    return await run(w)


async def sch_del(gid: int, sid: int) -> bool:
    def w():
        conn = connect()
        cur = conn.cursor()
        cur.execute("UPDATE schedules SET done = 1 WHERE id = ? AND guild_id = ? AND done = 0", (sid, gid))
        ok = cur.rowcount == 1
        conn.commit()
        conn.close()
        return ok

    return await run(w)


async def tb_add(gid: int, uid: int, unban_ts: int):
    def w():
        conn = connect()
        conn.execute("INSERT INTO tempbans (guild_id, user_id, unban_ts) VALUES (?, ?, ?)", (gid, uid, unban_ts))
        conn.commit()
        conn.close()

    await run(w)


async def tb_due(now: int) -> list:
    def w():
        conn = connect()
        rows = conn.execute("SELECT id, guild_id, user_id FROM tempbans WHERE done = 0 AND unban_ts <= ? LIMIT 30", (now,)).fetchall()
        conn.close()
        return rows

    return await run(w)


async def tb_done(tid: int):
    def w():
        conn = connect()
        conn.execute("UPDATE tempbans SET done = 1 WHERE id = ?", (tid,))
        conn.commit()
        conn.close()

    await run(w)


# ---- Hồ sơ vi phạm (cases) ----
async def case_add(gid: int, uid: int, mod_id: int, action: str, reason: str):
    def w():
        conn = connect()
        conn.execute("INSERT INTO cases (guild_id, user_id, mod_id, action, reason, ts) VALUES (?, ?, ?, ?, ?, ?)",
                     (gid, uid, mod_id, action, reason[:300], int(time.time())))
        conn.commit()
        conn.close()

    await run(w)


async def case_list(gid: int, uid: int, limit: int = 8) -> list:
    def w():
        conn = connect()
        rows = conn.execute("SELECT id, mod_id, action, reason, ts FROM cases WHERE guild_id = ? AND user_id = ? ORDER BY id DESC LIMIT ?", (gid, uid, limit)).fetchall()
        conn.close()
        return rows

    return await run(w)


# ---- Starboard ----
async def star_get(message_id: int) -> Optional[int]:
    def w():
        conn = connect()
        row = conn.execute("SELECT post_id FROM starboard WHERE message_id = ?", (message_id,)).fetchone()
        conn.close()
        return int(row[0]) if row else None

    return await run(w)


async def star_set(message_id: int, gid: int, post_id: int):
    def w():
        conn = connect()
        conn.execute("INSERT OR REPLACE INTO starboard (message_id, guild_id, post_id) VALUES (?, ?, ?)", (message_id, gid, post_id))
        conn.commit()
        conn.close()

    await run(w)


# ---- Theo dõi lời mời ----
async def inv_add(gid: int, inviter: int, invitee: int, code: str):
    def w():
        conn = connect()
        conn.execute("INSERT INTO invite_log (guild_id, inviter_id, invitee_id, code, ts) VALUES (?, ?, ?, ?, ?)", (gid, inviter, invitee, code, int(time.time())))
        conn.commit()
        conn.close()

    await run(w)


async def inv_count(gid: int, inviter: int) -> int:
    def w():
        conn = connect()
        n = conn.execute("SELECT COUNT(*) FROM invite_log WHERE guild_id = ? AND inviter_id = ?", (gid, inviter)).fetchone()[0]
        conn.close()
        return int(n)

    return await run(w)


async def inv_who(gid: int, invitee: int) -> Optional[int]:
    def w():
        conn = connect()
        row = conn.execute("SELECT inviter_id FROM invite_log WHERE guild_id = ? AND invitee_id = ? ORDER BY id DESC LIMIT 1", (gid, invitee)).fetchone()
        conn.close()
        return int(row[0]) if row else None

    return await run(w)


async def inv_recent(gid: int, inviter: int, limit: int = 8) -> list:
    def w():
        conn = connect()
        rows = conn.execute("SELECT invitee_id, ts FROM invite_log WHERE guild_id = ? AND inviter_id = ? ORDER BY id DESC LIMIT ?", (gid, inviter, limit)).fetchall()
        conn.close()
        return rows

    return await run(w)


# ---- Bản chụp cấu trúc server (khôi phục sau nuke) ----
async def snap_save(gid: int, data: str, keep: int = 4):
    def w():
        conn = connect()
        conn.execute("INSERT INTO snapshots (guild_id, ts, data) VALUES (?, ?, ?)", (gid, int(time.time()), data))
        conn.execute("DELETE FROM snapshots WHERE guild_id = ? AND id NOT IN (SELECT id FROM snapshots WHERE guild_id = ? ORDER BY id DESC LIMIT ?)", (gid, gid, keep))
        conn.commit()
        conn.close()

    await run(w)


async def snap_list(gid: int) -> list:
    def w():
        conn = connect()
        rows = conn.execute("SELECT id, ts, LENGTH(data) FROM snapshots WHERE guild_id = ? ORDER BY id DESC", (gid,)).fetchall()
        conn.close()
        return rows

    return await run(w)


async def snap_get(gid: int, index: int = 0) -> Optional[tuple]:
    def w():
        conn = connect()
        row = conn.execute("SELECT ts, data FROM snapshots WHERE guild_id = ? ORDER BY id DESC LIMIT 1 OFFSET ?", (gid, index)).fetchone()
        conn.close()
        return (int(row[0]), row[1]) if row else None

    return await run(w)


# ---- Ngân hàng (lãi 2%/ngày, tối đa 7 ngày dồn) ----
async def bank_op(uid: int, action: str, amount: int = 0):
    """Trả (ok, thông_báo_lỗi, xu_ví, xu_ngân_hàng, tiền_lãi_vừa_cộng)."""
    def w():
        now = int(time.time())
        conn = connect()
        cur = conn.cursor()
        _ensure(cur, uid)
        xu, bank, bts = cur.execute("SELECT xu, bank, bank_ts FROM users WHERE user_id = ?", (uid,)).fetchone()
        xu, bank, bts = int(xu), int(bank or 0), int(bts or 0)
        interest = 0
        if bank > 0 and bts:
            days = min(7, (now - bts) // 86400)
            if days >= 1:
                interest = int(bank * 0.02 * days)
                bank += interest
                bts += days * 86400
        if bank == 0 or not bts:
            bts = now
        if action == "gui":
            if amount > xu:
                conn.close()
                return False, "Không đủ Xu trong ví!", xu, bank - interest, 0
            xu -= amount
            bank += amount
        elif action == "rut":
            if amount > bank:
                conn.close()
                return False, "Ngân hàng không đủ Xu để rút!", xu, bank - interest, 0
            bank -= amount
            xu += amount
        cur.execute("UPDATE users SET xu = ?, bank = ?, bank_ts = ? WHERE user_id = ?", (xu, bank, bts, uid))
        conn.commit()
        conn.close()
        return True, "", xu, bank, interest

    return await run(w)


# ----------------------------------------------------------------------------
# MỞ RỘNG V3: blacklist toàn hệ thống, thống kê lệnh
# ----------------------------------------------------------------------------
SPEC.update({"logs_detail": ("int", 1), "antigban": ("int", 1)})


def init_v3():
    conn = connect()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS gbans (user_id INTEGER PRIMARY KEY, reason TEXT, ts INTEGER);
        CREATE TABLE IF NOT EXISTS cmd_usage (name TEXT PRIMARY KEY, uses INTEGER DEFAULT 0);
        """
    )
    conn.commit()
    conn.close()


init_v3()


async def gban_add(uid: int, reason: str):
    def w():
        conn = connect()
        conn.execute("INSERT OR REPLACE INTO gbans (user_id, reason, ts) VALUES (?, ?, ?)", (uid, reason[:200], int(time.time())))
        conn.commit()
        conn.close()

    await run(w)


async def gban_del(uid: int) -> bool:
    def w():
        conn = connect()
        cur = conn.cursor()
        cur.execute("DELETE FROM gbans WHERE user_id = ?", (uid,))
        ok = cur.rowcount == 1
        conn.commit()
        conn.close()
        return ok

    return await run(w)


async def gban_all() -> dict:
    def w():
        conn = connect()
        rows = conn.execute("SELECT user_id, reason FROM gbans").fetchall()
        conn.close()
        return {int(u): r for u, r in rows}

    return await run(w)


async def usage_flush(items: list):
    def w():
        conn = connect()
        conn.executemany("INSERT INTO cmd_usage (name, uses) VALUES (?, ?) ON CONFLICT(name) DO UPDATE SET uses = uses + excluded.uses", items)
        conn.commit()
        conn.close()

    await run(w)


async def usage_top(limit: int = 15) -> list:
    def w():
        conn = connect()
        rows = conn.execute("SELECT name, uses FROM cmd_usage ORDER BY uses DESC LIMIT ?", (limit,)).fetchall()
        conn.close()
        return rows

    return await run(w)


# ----------------------------------------------------------------------------
# MỞ RỘNG V4: nghề nghiệp, vật phẩm, huy hiệu, nhiệm vụ, đề xuất, sinh nhật, đếm số, bảng vàng
# ----------------------------------------------------------------------------
SPEC.update({
    "count_channel": ("int", None), "suggest_channel": ("int", None), "birthday_channel": ("int", None),
    "public_board": ("int", 0), "anticaps": ("int", 1), "antiemoji": ("int", 1), "antizalgo": ("int", 1),
})

JOBS = {  # khóa: (tên, lương tối thiểu, lương tối đa, level yêu cầu)
    "tudo": ("🧰 Lao động tự do", 250, 700, 1),
    "shipper": ("🛵 Shipper", 400, 1000, 3),
    "tho": ("🔧 Thợ sửa xe", 600, 1400, 6),
    "dev": ("👨‍💻 Lập trình viên", 900, 2000, 10),
    "bacsi": ("🩺 Bác sĩ", 1400, 3000, 18),
    "ceo": ("👑 CEO", 2500, 5500, 30),
}


def job_level(job_xp: int) -> int:
    return min(10, 1 + int(job_xp) // 8)


def init_v4():
    conn = connect()
    cur = conn.cursor()
    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS inventory (user_id INTEGER, item TEXT, qty INTEGER DEFAULT 0, PRIMARY KEY (user_id, item));
        CREATE TABLE IF NOT EXISTS effects (user_id INTEGER, effect TEXT, until_ts INTEGER DEFAULT 0, PRIMARY KEY (user_id, effect));
        CREATE TABLE IF NOT EXISTS badges (user_id INTEGER, badge TEXT, ts INTEGER, PRIMARY KEY (user_id, badge));
        CREATE TABLE IF NOT EXISTS quests (
            user_id INTEGER, day TEXT, key TEXT, progress INTEGER DEFAULT 0, claimed INTEGER DEFAULT 0, PRIMARY KEY (user_id, day, key)
        );
        CREATE TABLE IF NOT EXISTS suggestions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER, channel_id INTEGER, message_id INTEGER, user_id INTEGER,
            text TEXT, status TEXT DEFAULT 'pending', yes TEXT DEFAULT '', no TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS birthdays (
            guild_id INTEGER, user_id INTEGER, day INTEGER, month INTEGER, last_year INTEGER DEFAULT 0, PRIMARY KEY (guild_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS counting (guild_id INTEGER PRIMARY KEY, current INTEGER DEFAULT 0, last_user INTEGER DEFAULT 0, best INTEGER DEFAULT 0);
        """
    )
    existing = {r[1] for r in cur.execute("PRAGMA table_info(users)").fetchall()}
    for col, decl in (("job", "TEXT"), ("job_xp", "INTEGER DEFAULT 0")):
        if col not in existing:
            cur.execute(f"ALTER TABLE users ADD COLUMN {col} {decl}")
    conn.commit()
    conn.close()


init_v4()


# ---- Nghề nghiệp + làm việc ----
async def claim_work2(uid: int, cooldown: int = 3600):
    """Trả (ok, giây_còn_lại, xu_mới, thưởng, khóa_nghề, cấp_nghề)."""
    def w():
        now = int(time.time())
        conn = connect()
        cur = conn.cursor()
        _ensure(cur, uid)
        last, job, jxp = cur.execute("SELECT last_work, job, job_xp FROM users WHERE user_id = ?", (uid,)).fetchone()
        last, jxp = int(last or 0), int(jxp or 0)
        job = job if job in JOBS else "tudo"
        if now - last < cooldown:
            conn.close()
            return False, cooldown - (now - last), 0, 0, job, job_level(jxp)
        lo, hi = JOBS[job][1], JOBS[job][2]
        jl = job_level(jxp)
        laptop = cur.execute("SELECT qty FROM inventory WHERE user_id = ? AND item = 'laptop'", (uid,)).fetchone()
        boost = cur.execute("SELECT until_ts FROM effects WHERE user_id = ? AND effect = 'boost'", (uid,)).fetchone()
        reward = random.randint(lo, hi) * (1 + 0.1 * (jl - 1))
        if laptop and laptop[0] > 0:
            reward *= 1.25
        if boost and boost[0] > now:
            reward *= 2
        reward = int(reward)
        cur.execute("UPDATE users SET xu = xu + ?, last_work = ?, job_xp = job_xp + 1 WHERE user_id = ?", (reward, now, uid))
        conn.commit()
        xu = int(cur.execute("SELECT xu FROM users WHERE user_id = ?", (uid,)).fetchone()[0])
        conn.close()
        return True, 0, xu, reward, job, job_level(jxp + 1)

    return await run(w)


async def job_info(uid: int) -> tuple:
    def w():
        conn = connect()
        cur = conn.cursor()
        _ensure(cur, uid)
        conn.commit()
        row = cur.execute("SELECT job, job_xp FROM users WHERE user_id = ?", (uid,)).fetchone()
        conn.close()
        job = row[0] if row[0] in JOBS else "tudo"
        return job, int(row[1] or 0)

    return await run(w)


async def job_set(uid: int, job: str):
    await set_fields_raw(uid, "job", job)


async def set_fields_raw(uid: int, col: str, value):
    if col not in ("job", "job_xp"):
        raise ValueError(col)

    def w():
        conn = connect()
        cur = conn.cursor()
        _ensure(cur, uid)
        cur.execute(f"UPDATE users SET {col} = ? WHERE user_id = ?", (value, uid))
        conn.commit()
        conn.close()

    await run(w)


# ---- Vật phẩm & hiệu ứng ----
async def inv_items(uid: int) -> dict:
    def w():
        conn = connect()
        rows = conn.execute("SELECT item, qty FROM inventory WHERE user_id = ? AND qty > 0", (uid,)).fetchall()
        conn.close()
        return {r[0]: int(r[1]) for r in rows}

    return await run(w)


async def inv_give(uid: int, item: str, qty: int = 1):
    def w():
        conn = connect()
        conn.execute("INSERT INTO inventory (user_id, item, qty) VALUES (?, ?, ?) ON CONFLICT(user_id, item) DO UPDATE SET qty = qty + excluded.qty", (uid, item, qty))
        conn.commit()
        conn.close()

    await run(w)


async def eff_extend(uid: int, effect: str, seconds: int) -> int:
    def w():
        now = int(time.time())
        conn = connect()
        row = conn.execute("SELECT until_ts FROM effects WHERE user_id = ? AND effect = ?", (uid, effect)).fetchone()
        until = max(now, int(row[0]) if row else 0) + seconds
        conn.execute("INSERT OR REPLACE INTO effects (user_id, effect, until_ts) VALUES (?, ?, ?)", (uid, effect, until))
        conn.commit()
        conn.close()
        return until

    return await run(w)


async def eff_active(uid: int) -> dict:
    def w():
        conn = connect()
        rows = conn.execute("SELECT effect, until_ts FROM effects WHERE user_id = ? AND until_ts > ?", (uid, int(time.time()))).fetchall()
        conn.close()
        return {r[0]: int(r[1]) for r in rows}

    return await run(w)


# ---- Huy hiệu ----
async def badge_give(uid: int, badge: str) -> bool:
    def w():
        conn = connect()
        cur = conn.cursor()
        cur.execute("INSERT OR IGNORE INTO badges (user_id, badge, ts) VALUES (?, ?, ?)", (uid, badge, int(time.time())))
        ok = cur.rowcount == 1
        conn.commit()
        conn.close()
        return ok

    return await run(w)


async def badge_list(uid: int) -> list:
    def w():
        conn = connect()
        rows = conn.execute("SELECT badge FROM badges WHERE user_id = ? ORDER BY ts", (uid,)).fetchall()
        conn.close()
        return [r[0] for r in rows]

    return await run(w)


# ---- Nhiệm vụ ngày ----
async def quest_flush(items: list):
    def w():
        conn = connect()
        conn.executemany(
            "INSERT INTO quests (user_id, day, key, progress) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(user_id, day, key) DO UPDATE SET progress = progress + excluded.progress", items)
        conn.commit()
        conn.close()

    await run(w)


async def quest_state(uid: int, day: str) -> dict:
    def w():
        conn = connect()
        rows = conn.execute("SELECT key, progress, claimed FROM quests WHERE user_id = ? AND day = ?", (uid, day)).fetchall()
        conn.close()
        return {r[0]: (int(r[1]), int(r[2])) for r in rows}

    return await run(w)


async def quest_claim(uid: int, day: str, key: str) -> bool:
    def w():
        conn = connect()
        cur = conn.cursor()
        cur.execute("INSERT OR IGNORE INTO quests (user_id, day, key) VALUES (?, ?, ?)", (uid, day, key))
        cur.execute("UPDATE quests SET claimed = 1 WHERE user_id = ? AND day = ? AND key = ? AND claimed = 0", (uid, day, key))
        ok = cur.rowcount == 1
        conn.commit()
        conn.close()
        return ok

    return await run(w)


# ---- Đề xuất có bình chọn ----
async def sug_create(gid: int, cid: int, uid: int, text: str) -> int:
    def w():
        conn = connect()
        cur = conn.cursor()
        cur.execute("INSERT INTO suggestions (guild_id, channel_id, user_id, text) VALUES (?, ?, ?, ?)", (gid, cid, uid, text))
        sid = cur.lastrowid
        conn.commit()
        conn.close()
        return int(sid)

    return await run(w)


async def sug_set_msg(sid: int, mid: int):
    def w():
        conn = connect()
        conn.execute("UPDATE suggestions SET message_id = ? WHERE id = ?", (mid, sid))
        conn.commit()
        conn.close()

    await run(w)


def _sug_row(row) -> dict:
    return {"id": row[0], "guild_id": row[1], "channel_id": row[2], "message_id": row[3], "user_id": row[4], "text": row[5],
            "status": row[6], "yes": len(parse_ids(row[7])), "no": len(parse_ids(row[8]))}


_SUG_COLS = "id, guild_id, channel_id, message_id, user_id, text, status, yes, no"


async def sug_by_msg(mid: int) -> Optional[dict]:
    def w():
        conn = connect()
        row = conn.execute(f"SELECT {_SUG_COLS} FROM suggestions WHERE message_id = ?", (mid,)).fetchone()
        conn.close()
        return _sug_row(row) if row else None

    return await run(w)


async def sug_by_id(gid: int, sid: int) -> Optional[dict]:
    def w():
        conn = connect()
        row = conn.execute(f"SELECT {_SUG_COLS} FROM suggestions WHERE guild_id = ? AND id = ?", (gid, sid)).fetchone()
        conn.close()
        return _sug_row(row) if row else None

    return await run(w)


async def sug_vote(mid: int, uid: int, choice: str) -> Optional[tuple]:
    def w():
        conn = connect()
        row = conn.execute("SELECT yes, no, status FROM suggestions WHERE message_id = ?", (mid,)).fetchone()
        if not row or row[2] in ("approved", "denied"):
            conn.close()
            return None
        yes, no = parse_ids(row[0]), parse_ids(row[1])
        mine, other = (yes, no) if choice == "yes" else (no, yes)
        if uid in mine:
            mine.remove(uid)
        else:
            mine.append(uid)
            if uid in other:
                other.remove(uid)
        conn.execute("UPDATE suggestions SET yes = ?, no = ? WHERE message_id = ?", (_ser(yes), _ser(no), mid))
        conn.commit()
        conn.close()
        return len(yes), len(no)

    return await run(w)


async def sug_status(sid: int, status: str):
    def w():
        conn = connect()
        conn.execute("UPDATE suggestions SET status = ? WHERE id = ?", (status, sid))
        conn.commit()
        conn.close()

    await run(w)


# ---- Sinh nhật ----
async def bd_set(gid: int, uid: int, day: int, month: int):
    def w():
        conn = connect()
        conn.execute("INSERT OR REPLACE INTO birthdays (guild_id, user_id, day, month, last_year) VALUES (?, ?, ?, ?, 0)", (gid, uid, day, month))
        conn.commit()
        conn.close()

    await run(w)


async def bd_del(gid: int, uid: int) -> bool:
    def w():
        conn = connect()
        cur = conn.cursor()
        cur.execute("DELETE FROM birthdays WHERE guild_id = ? AND user_id = ?", (gid, uid))
        ok = cur.rowcount == 1
        conn.commit()
        conn.close()
        return ok

    return await run(w)


async def bd_guild(gid: int) -> list:
    def w():
        conn = connect()
        rows = conn.execute("SELECT user_id, day, month FROM birthdays WHERE guild_id = ?", (gid,)).fetchall()
        conn.close()
        return rows

    return await run(w)


async def bd_due(day: int, month: int, year: int) -> list:
    def w():
        conn = connect()
        rows = conn.execute("SELECT guild_id, user_id FROM birthdays WHERE day = ? AND month = ? AND last_year < ?", (day, month, year)).fetchall()
        conn.close()
        return rows

    return await run(w)


async def bd_mark(gid: int, uid: int, year: int):
    def w():
        conn = connect()
        conn.execute("UPDATE birthdays SET last_year = ? WHERE guild_id = ? AND user_id = ?", (year, gid, uid))
        conn.commit()
        conn.close()

    await run(w)


# ---- Đếm số ----
async def count_get(gid: int) -> tuple:
    def w():
        conn = connect()
        row = conn.execute("SELECT current, last_user, best FROM counting WHERE guild_id = ?", (gid,)).fetchone()
        conn.close()
        return (int(row[0]), int(row[1]), int(row[2])) if row else (0, 0, 0)

    return await run(w)


async def count_set(gid: int, current: int, last_user: int, best: int):
    def w():
        conn = connect()
        conn.execute("INSERT OR REPLACE INTO counting (guild_id, current, last_user, best) VALUES (?, ?, ?, ?)", (gid, current, last_user, best))
        conn.commit()
        conn.close()

    await run(w)


# ---- Bảng vàng web (đồng bộ, dùng cho Flask) ----
def board_sync(gid: int) -> dict:
    conn = connect()
    data = {
        "level": conn.execute("SELECT user_id, level, xp FROM users ORDER BY level DESC, xp DESC LIMIT 200").fetchall(),
        "xu": conn.execute("SELECT user_id, xu FROM users ORDER BY xu DESC LIMIT 200").fetchall(),
        "chat": conn.execute("SELECT user_id, messages FROM activity WHERE guild_id = ? ORDER BY messages DESC LIMIT 100", (gid,)).fetchall(),
        "voice": conn.execute("SELECT user_id, voice_min FROM activity WHERE guild_id = ? ORDER BY voice_min DESC LIMIT 100", (gid,)).fetchall(),
    }
    conn.close()
    return data


# ============================================================================
# 2. TIỆN ÍCH: QUYỀN ADMIN, CHỬI NGƯỜI THIẾU QUYỀN, XÁC NHẬN
# ============================================================================

# ----------------------------------------------------------------------------
# QUYỀN & CHỬI NGƯỜI KHÔNG CÓ QUYỀN
# ----------------------------------------------------------------------------
DANGEROUS = ("administrator", "manage_guild", "manage_channels", "manage_roles", "ban_members", "kick_members", "manage_webhooks")

ROASTS = [
    "{u} ơi, lệnh này của Admin. Mày lấy tư cách gì mà bấm vậy hả? 🤡",
    "Ê {u}, quyền Admin không mọc trên cây. Về chỗ ngồi chơi đi con! 💀",
    "{u} định giả vờ làm chủ server à? Não để dành mai dùng hay sao? 🧠❌",
    "Trời ơi nhìn {u} kìa, không có quyền mà bấm lệnh hăng như có quyền vậy. Cười xỉu! 😂",
    "{u}, tao là bot chứ không phải osin của mày. Muốn dùng lệnh này thì làm Admin đi! 🖕",
    "Thôi {u}, bấm thêm cái nữa là tao đọc tên mày lên loa cho cả server nghe đấy! 📢",
    "{u} tưởng gõ lệnh là có quyền hả? Ảo tưởng sức mạnh tới mức này là bệnh đó! 🏥",
    "Quyền gì mà quyền, {u} chỉ có mỗi cái gan là to thôi! 🫵",
    "{u}, lệnh này không dành cho hạng như mày. Lùi về sau đi, đừng làm phiền người lớn làm việc! 🚪",
    "Chủ server còn chưa dám bấm bừa, {u} là cái thá gì mà dám hả? 🐸",
]

# Cà khịa vui giữa thành viên (/congdong chui, /congdong roast)
FUN_ROASTS = [
    "{target}, nói chuyện nghe như đang đọc sớ lúc nửa đêm vậy mày?",
    "Ê {target}, bớt làm màu lại đi, nhìn ngứa mắt thật sự!",
    "{target}, não đang chạy bằng cơm nguội hay sao mà phát biểu ngáo thế?",
    "Thôi {target}, im bặt 5 phút cho anh em được thở cái nào!",
    "{target}, độ tự tin của mày vượt xa trình độ thực tế cả chục cây số rồi đấy!",
    "Nhìn {target} lú chưa kìa, tấu hài đỉnh của chóp luôn!",
]


def roast_line(user) -> str:
    return random.choice(ROASTS).format(u=user.mention)


class AdminOnly(app_commands.CheckFailure):
    """Ném ra khi người không phải Admin/chủ box bấm lệnh Admin (đã chửi xong, không báo lỗi thêm)."""


def is_dangerous(role: discord.Role) -> bool:
    p = role.permissions
    return any(getattr(p, n) for n in DANGEROUS)


def is_boss(i: discord.Interaction) -> bool:
    if not i.guild:
        return False
    if i.user.id == i.guild.owner_id:
        return True
    return isinstance(i.user, discord.Member) and i.user.guild_permissions.administrator


class BossGroup(app_commands.Group):
    """Nhóm lệnh chỉ Admin/Chủ box dùng được. Người khác bấm vào sẽ bị chửi công khai."""

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if is_boss(interaction):
            return True
        try:
            await interaction.response.send_message(roast_line(interaction.user))
        except discord.HTTPException:
            pass
        raise AdminOnly()


# ----------------------------------------------------------------------------
# TRẠNG THÁI DÙNG CHUNG (RAM)
# ----------------------------------------------------------------------------
AFK: dict[int, str] = {}
_user_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
_cooldowns: dict[tuple, float] = {}


def user_lock(uid: int) -> asyncio.Lock:
    return _user_locks[uid]


def cooldown_left(uid: int, key: str, seconds: float) -> int:
    """Trả 0 và bắt đầu tính cooldown nếu được phép; ngược lại trả số giây còn lại."""
    now = time.monotonic()
    last = _cooldowns.get((uid, key))
    if last is not None and now - last < seconds:
        return int(seconds - (now - last)) + 1
    _cooldowns[(uid, key)] = now
    return 0


# ----------------------------------------------------------------------------
# TIỆN ÍCH CHUNG
# ----------------------------------------------------------------------------
async def safe_send(channel, *args, **kwargs):
    try:
        return await channel.send(*args, **kwargs)
    except (discord.HTTPException, AttributeError):
        return None


async def log(guild: Optional[discord.Guild], title: str, desc: str, color: discord.Color = discord.Color.red()):
    if not guild:
        return
    c = await cfg(guild.id)
    ch = guild.get_channel(c["log_channel"]) if c["log_channel"] else None
    if isinstance(ch, discord.TextChannel):
        await safe_send(ch, embed=discord.Embed(title=title, description=desc[:3900], color=color, timestamp=discord.utcnow()))


def slug(text: str, default: str = "kenh-moi", limit: int = 90) -> str:
    return "-".join(text.strip().lower().split())[:limit] or default


def parse_color(s: Optional[str]) -> Optional[discord.Color]:
    if not s:
        return None
    s = s.strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) != 6:
        return None
    try:
        return discord.Color(int(s, 16))
    except ValueError:
        return None


def fmt_wait(seconds: int) -> str:
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h} giờ {m} phút"
    return f"{m} phút {s} giây" if m else f"{s} giây"


def is_protected(channel, enabled: int, mode: str, target_ids: list[int], allowed_ids: list[int]) -> bool:
    if enabled != 1:
        return False
    cid = channel.id
    parent_id = getattr(channel, "parent_id", None)
    if cid in allowed_ids or (parent_id and parent_id in allowed_ids):
        return False
    if mode == "selected":
        return cid in target_ids or (bool(parent_id) and parent_id in target_ids)
    return True


def role_block(i: discord.Interaction, role: discord.Role) -> Optional[str]:
    """Trả lý do không được đụng vào role (hoặc None nếu được)."""
    if role.is_default():
        return "Không đụng được vào @everyone."
    if role.managed:
        return "Role này do bot/tích hợp quản lý, không sửa được."
    if role >= i.guild.me.top_role:
        return "Role này cao hơn hoặc ngang role của Bot. Kéo role Bot lên trên trong Cài đặt > Vai trò."
    if i.user.id != i.guild.owner_id and role >= i.user.top_role:
        return "Role này cao hơn hoặc ngang role của bạn."
    return None


def mod_block(i: discord.Interaction, member: discord.Member) -> Optional[str]:
    g = i.guild
    if member.id == i.user.id:
        return "Không thể tự thực hiện lên chính mình."
    if member.id == g.owner_id:
        return "Không đụng được vào chủ server."
    if member.id == g.me.id:
        return "Đừng hòng bắt bot tự xử chính mình."
    if i.user.id != g.owner_id and member.top_role >= i.user.top_role:
        return "Người này có role cao hơn hoặc ngang bạn."
    if member.top_role >= g.me.top_role:
        return "Role của người này cao hơn hoặc ngang Bot. Hãy kéo role Bot lên cao hơn."
    return None


async def apply_warn(guild: discord.Guild, member: discord.Member, mod_id: int, reason: str) -> tuple[int, bool]:
    """Thêm cảnh cáo. Đạt 3 lần => timeout 60 phút và xóa cảnh cáo. Trả (số_cảnh_cáo, bị_phạt)."""
    count = await warn_add(guild.id, member.id, mod_id, reason)
    if count >= 3:
        try:
            await member.timeout(datetime.timedelta(minutes=60), reason="Đạt 3/3 cảnh cáo")
            await warn_clear(guild.id, member.id)
            return count, True
        except discord.HTTPException:
            return count, False
    return count, False


# ----------------------------------------------------------------------------
# XÁC NHẬN (nút Xác nhận / Hủy)
# ----------------------------------------------------------------------------
class ConfirmView(View):
    def __init__(self, author_id: int):
        super().__init__(timeout=30)
        self.author_id = author_id
        self.ok: Optional[bool] = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("Nút này không phải của mày.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Xác nhận", style=discord.ButtonStyle.danger)
    async def yes(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.ok = True
        await interaction.response.edit_message(content="⏳ Đang xử lý...", view=None)
        self.stop()

    @discord.ui.button(label="Hủy", style=discord.ButtonStyle.secondary)
    async def no(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.ok = False
        await interaction.response.edit_message(content="Đã hủy.", view=None)
        self.stop()


async def confirm(i: discord.Interaction, text: str) -> bool:
    v = ConfirmView(i.user.id)
    await i.response.send_message(text, view=v, ephemeral=True)
    await v.wait()
    if v.ok is None:
        try:
            await i.edit_original_response(content="Hết thời gian, đã hủy.", view=None)
        except discord.HTTPException:
            pass
    return bool(v.ok)


async def finish(i: discord.Interaction, text: str):
    """Sửa tin nhắn xác nhận thành kết quả cuối."""
    try:
        await i.edit_original_response(content=text, view=None)
    except discord.HTTPException:
        pass


# ============================================================================
# 3. PANEL BỀN VỮNG: XÁC THỰC, TICKET, SELF-ROLE, TUYỂN STAFF, GIVEAWAY
# ============================================================================

PENDING_CAPTCHA: dict[tuple[int, int], tuple[str, int]] = {}
CAPTCHA_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def new_captcha() -> tuple[str, str]:
    if random.choice([True, False]):
        code = "".join(random.choices(CAPTCHA_CHARS, k=6))
        return f"Nhập mã: {code}", code
    a, b = random.randint(2, 12), random.randint(2, 12)
    return f"Tính nhẩm: {a} + {b} = ?", str(a + b)


# ============================================================================
# XÁC THỰC CON NGƯỜI
# ============================================================================
async def hide_verify_channel(guild: discord.Guild, member: discord.Member, c: dict, current_channel_id=None):
    cid = c.get("verify_channel") or current_channel_id
    ch = guild.get_channel(cid) if cid else None
    if not isinstance(ch, discord.TextChannel):
        return
    role_id = c.get("verify_role") or c.get("auto_role")
    role = guild.get_role(role_id) if role_id else None
    # Kênh đã tự ẩn với role xác thực => không cần overwrite riêng (tránh chạm giới hạn 500 overwrite)
    if role and ch.overwrites_for(role).view_channel is False:
        return
    try:
        await ch.set_permissions(member, view_channel=False, send_messages=False, read_message_history=False,
                                 reason="Đã xác thực con người — ẩn kênh xác thực")
    except discord.HTTPException:
        pass


class HumanCaptchaModal(Modal, title="XÁC THỰC BẠN LÀ CON NGƯỜI"):
    def __init__(self, prompt_label: str, expected: str):
        super().__init__()
        self.expected = expected.strip().lower()
        self.answer = TextInput(label=prompt_label[:45], placeholder="Nhập chính xác mã hoặc kết quả phép tính...",
                                required=True, max_length=40)
        self.add_item(self.answer)

    async def on_submit(self, interaction: discord.Interaction):
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return
        key = (guild.id, interaction.user.id)

        if self.answer.value.strip().lower() != self.expected:
            _, fails = PENDING_CAPTCHA.get(key, ("", 0))
            fails += 1
            prompt, ans = new_captcha()
            PENDING_CAPTCHA[key] = (ans, fails)
            extra = ""
            if fails >= 5:
                try:
                    await interaction.user.timeout(datetime.timedelta(minutes=5), reason="Sai captcha quá nhiều lần")
                    PENDING_CAPTCHA.pop(key, None)
                    extra = "\n⏳ Sai quá nhiều lần, bạn bị khóa 5 phút."
                except discord.HTTPException:
                    pass
            await interaction.response.send_message(
                f"❌ Chưa đúng (lần sai: **{fails}**). Thử thách mới: **{prompt}**\nBấm nút xác thực lại để thử nhé!{extra}",
                ephemeral=True)
            return

        PENDING_CAPTCHA.pop(key, None)
        c = await cfg(guild.id)
        role_id = c["verify_role"] or c["auto_role"]
        role = guild.get_role(role_id) if role_id else None
        if not role:
            await interaction.response.send_message("✅ Xác thực đúng, nhưng server chưa đặt Role xác minh (`/cauhinh role`).", ephemeral=True)
            return
        cur_cid = interaction.channel.id if interaction.channel else None
        if cur_cid and not c.get("verify_channel"):
            await set_cfg(guild.id, "verify_channel", cur_cid)
            c["verify_channel"] = cur_cid
        if role in interaction.user.roles:
            await hide_verify_channel(guild, interaction.user, c, cur_cid)
            await interaction.response.send_message(f"✅ Bạn đã có role **{role.name}** rồi!", ephemeral=True)
            return
        try:
            await interaction.user.add_roles(role, reason="Vượt qua xác thực con người")
            await hide_verify_channel(guild, interaction.user, c, cur_cid)
            await log(guild, "Xác thực con người thành công",
                      f"Thành viên: {interaction.user.mention} (`{interaction.user.id}`) nhận role **{role.name}**.", discord.Color.green())
            await interaction.response.send_message(f"🎉 Xác thực thành công! Đã cấp role **{role.name}** tại **{guild.name}**.", ephemeral=True)
        except discord.HTTPException:
            await interaction.response.send_message("❌ Xác thực đúng nhưng Bot thiếu quyền cấp role (kéo role Bot lên cao hơn).", ephemeral=True)


class VerifyView(View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Xác Thực Con Người (Nhận Role)", style=discord.ButtonStyle.success, custom_id="v15_verify_btn")
    async def verify_btn(self, interaction: discord.Interaction, button: Button):
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return
        c = await cfg(guild.id)
        role_id = c["verify_role"] or c["auto_role"]
        role = guild.get_role(role_id) if role_id else None
        if role and role in interaction.user.roles:
            await hide_verify_channel(guild, interaction.user, c, interaction.channel.id if interaction.channel else None)
            await interaction.response.send_message(f"Bạn đã xác thực và có role **{role.name}** rồi!", ephemeral=True)
            return
        key = (guild.id, interaction.user.id)
        _, prev = PENDING_CAPTCHA.get(key, ("", 0))
        prompt, ans = new_captcha()
        PENDING_CAPTCHA[key] = (ans, prev)
        await interaction.response.send_modal(HumanCaptchaModal(prompt, ans))


# ============================================================================
# SELF-ROLE
# ============================================================================
class SelfRoleSelect(Select):
    def __init__(self, role_ids: list[int], guild: discord.Guild | None = None):
        options = []
        for rid in role_ids[:25]:
            r = guild.get_role(rid) if guild else None
            options.append(discord.SelectOption(label=(r.name if r else f"Role ID: {rid}")[:100], value=str(rid),
                                                description="Bấm chọn để nhận hoặc gỡ role này"))
        if not options:
            options.append(discord.SelectOption(label="Chưa có role nào được cấu hình", value="none"))
        super().__init__(placeholder="Chọn role bạn muốn lấy hoặc gỡ...", min_values=0, max_values=max(1, len(options)),
                         options=options, custom_id="v15_selfrole_select")

    async def callback(self, interaction: discord.Interaction):
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return
        c = await cfg(guild.id)
        configured = set(c["self_roles"])
        if not configured:
            await interaction.response.send_message("Server chưa cấu hình Self-Role (`/cauhinh nhanrole`).", ephemeral=True)
            return
        selected = {int(v) for v in self.values if v.isdigit()}
        added, removed, failed = [], [], []
        for rid in configured:
            role = guild.get_role(rid)
            if not role:
                continue
            if is_dangerous(role) or role >= guild.me.top_role or role.managed:
                if rid in selected:
                    failed.append(role.name)
                continue
            want, has = rid in selected, role in interaction.user.roles
            try:
                if want and not has:
                    await interaction.user.add_roles(role, reason="Self-role")
                    added.append(role.name)
                elif not want and has:
                    await interaction.user.remove_roles(role, reason="Self-role gỡ")
                    removed.append(role.name)
            except discord.HTTPException:
                failed.append(role.name)
        parts = []
        if added:
            parts.append(f"✅ Đã thêm: **{', '.join(added)}**")
        if removed:
            parts.append(f"🗑️ Đã gỡ: **{', '.join(removed)}**")
        if failed:
            parts.append(f"⚠️ Không thể cấp (role nguy hiểm/quá cao so với Bot): **{', '.join(failed)}**")
        await interaction.response.send_message("\n".join(parts) or "Không có thay đổi role nào.", ephemeral=True)


class SelfRoleView(View):
    def __init__(self, role_ids: list[int], guild: discord.Guild | None = None):
        super().__init__(timeout=None)
        self.add_item(SelfRoleSelect(role_ids, guild))


# ============================================================================
# TICKET
# ============================================================================
class TicketCloseView(View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Nhận Xử Lý", style=discord.ButtonStyle.primary, custom_id="v16_claim_ticket")
    async def claim_btn(self, interaction: discord.Interaction, button: Button):
        p = interaction.user.guild_permissions
        if not (p.administrator or p.manage_channels or p.manage_messages):
            await interaction.response.send_message("Chỉ Staff mới nhận xử lý ticket được!", ephemeral=True)
            return
        try:
            await interaction.channel.edit(topic=f"Đang được xử lý bởi {interaction.user.display_name}")
        except discord.HTTPException:
            pass
        await interaction.response.send_message(f"🙋 {interaction.user.mention} đã nhận xử lý ticket này!")

    @discord.ui.button(label="Đóng Ticket", style=discord.ButtonStyle.danger, custom_id="v15_close_ticket")
    async def close_btn(self, interaction: discord.Interaction, button: Button):
        ch = interaction.channel
        if not isinstance(ch, discord.TextChannel) or not isinstance(interaction.user, discord.Member):
            return
        owner = await ticket_owner(ch.id)
        p = interaction.user.guild_permissions
        if interaction.user.id != owner and not (p.administrator or p.manage_channels or p.manage_messages):
            await interaction.response.send_message("Chỉ chủ ticket hoặc Staff mới được đóng ticket!", ephemeral=True)
            return
        await interaction.response.send_message("Đang đóng ticket sau 3 giây...")
        await send_transcript(ch, interaction.user)
        await ticket_delete(ch.id)
        await log(interaction.guild, "Ticket đã đóng", f"Kênh: `#{ch.name}` — đóng bởi {interaction.user.mention}", discord.Color.greyple())
        await asyncio.sleep(3)
        try:
            await ch.delete(reason=f"Đóng ticket bởi {interaction.user}")
        except discord.HTTPException:
            pass


class TicketOpenView(View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Tạo Ticket Hỗ Trợ", style=discord.ButtonStyle.green, custom_id="v15_open_ticket")
    async def open_btn(self, interaction: discord.Interaction, button: Button):
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return
        await interaction.response.defer(ephemeral=True)
        for cid in await user_tickets(guild.id, interaction.user.id):
            existing = guild.get_channel(cid)
            if existing:
                await interaction.followup.send(f"Bạn đang có ticket mở rồi: {existing.mention}", ephemeral=True)
                return
            await ticket_delete(cid)

        c = await cfg(guild.id)
        category = guild.get_channel(c["ticket_category"]) if c["ticket_category"] else None
        if not isinstance(category, discord.CategoryChannel):
            category = None
        po = discord.PermissionOverwrite
        overwrites = {
            guild.default_role: po(view_channel=False),
            interaction.user: po(view_channel=True, send_messages=True, read_message_history=True),
            guild.me: po(view_channel=True, send_messages=True, manage_channels=True),
        }
        pings = []
        if c["ticket_roles"]:
            for rid in c["ticket_roles"]:
                r = guild.get_role(rid)
                if r:
                    overwrites[r] = po(view_channel=True, send_messages=True, read_message_history=True)
                    pings.append(r.mention)
        else:
            for r in guild.roles:
                if r.permissions.administrator or r.permissions.manage_messages:
                    overwrites[r] = po(view_channel=True, send_messages=True, read_message_history=True)
        try:
            ch = await guild.create_text_channel(
                name=f"ticket-{interaction.user.name.lower()[:12]}-{random.randint(100, 999)}",
                category=category, overwrites=overwrites, reason="Mở ticket hỗ trợ")
            await ticket_create(ch.id, guild.id, interaction.user.id)
            embed = discord.Embed(
                title="TICKET HỖ TRỢ RIÊNG",
                description=f"Chào {interaction.user.mention}, phòng chat riêng của bạn đã sẵn sàng!\n"
                            f"Đội ngũ hỗ trợ: {', '.join(pings) if pings else 'Ban Quản Trị'}",
                color=discord.Color.green())
            await ch.send(content=" ".join([interaction.user.mention] + pings), embed=embed, view=TicketCloseView(),
                          allowed_mentions=discord.AllowedMentions(users=True, roles=True))
            await interaction.followup.send(f"Đã mở phòng ticket riêng tại {ch.mention}!", ephemeral=True)
        except discord.HTTPException as e:
            await interaction.followup.send(f"Không thể tạo kênh ticket: `{e}`", ephemeral=True)


# ============================================================================
# TUYỂN ADMIN / STAFF
# ============================================================================
class RejectReasonModal(Modal, title="Từ Chối Đơn Đăng Ký"):
    reason_input = TextInput(label="Lý do từ chối", style=discord.TextStyle.paragraph,
                             placeholder="VD: Chưa đủ kinh nghiệm hoặc thời gian online chưa phù hợp...",
                             required=True, max_length=400)

    def __init__(self, target_uid: int, message: discord.Message, embed: discord.Embed, app_id: int | None):
        super().__init__()
        self.target_uid, self.review_message, self.review_embed, self.app_id = target_uid, message, embed, app_id

    async def on_submit(self, interaction: discord.Interaction):
        guild = interaction.guild
        reason = self.reason_input.value.strip()
        if self.app_id:
            await app_status(self.app_id, "rejected")
        self.review_embed.color = discord.Color.red()
        self.review_embed.add_field(name="Trạng thái", value=f"❌ Đã TỪ CHỐI bởi {interaction.user.mention}\nLý do: `{reason}`", inline=False)
        try:
            await self.review_message.edit(embed=self.review_embed, view=None)
        except discord.HTTPException:
            pass
        if guild:
            m = guild.get_member(self.target_uid)
            if m:
                try:
                    await m.send(f"Đơn đăng ký Admin/Staff tại **{guild.name}** của bạn đã bị **từ chối**.\nLý do: {reason}")
                except discord.HTTPException:
                    pass
            await log(guild, "Từ chối đơn tuyển Admin/Staff",
                      f"Người duyệt: {interaction.user.mention}\nỨng viên ID: `{self.target_uid}`\nLý do: `{reason}`")
        await interaction.response.send_message("Đã từ chối đơn và thông báo cho ứng viên.", ephemeral=True)


class ApplicationReviewView(View):
    def __init__(self):
        super().__init__(timeout=None)

    @staticmethod
    def _id(embed: discord.Embed, prefix: str):
        for part in ((embed.footer.text if embed.footer else "") or "").split("|"):
            part = part.strip()
            if part.startswith(prefix):
                try:
                    return int(part.split(":", 1)[1].strip())
                except ValueError:
                    return None
        return None

    @staticmethod
    def _can(user) -> bool:
        return isinstance(user, discord.Member) and (user.guild_permissions.administrator or user.guild_permissions.manage_guild)

    @discord.ui.button(label="Duyệt Đơn", style=discord.ButtonStyle.success, custom_id="v15_app_approve")
    async def approve_btn(self, interaction: discord.Interaction, button: Button):
        if not self._can(interaction.user):
            await interaction.response.send_message("Chỉ Admin hoặc quản lý mới được duyệt đơn!", ephemeral=True)
            return
        guild, msg = interaction.guild, interaction.message
        if not guild or not msg or not msg.embeds:
            return
        await interaction.response.defer(ephemeral=True)
        embed = msg.embeds[0].copy()
        uid, app_id = self._id(embed, "UserID:"), self._id(embed, "AppID:")
        if app_id:
            await app_status(app_id, "approved")
        note = "Chưa cấu hình role tự cấp (`/cauhinh role`)."
        member = guild.get_member(uid) if uid else None
        c = await cfg(guild.id)
        if member and c["staff_role"]:
            role = guild.get_role(c["staff_role"])
            if role:
                try:
                    await member.add_roles(role, reason=f"Duyệt đơn tuyển bởi {interaction.user}")
                    note = f"Đã cấp role **{role.name}**."
                except discord.HTTPException:
                    note = "Không cấp được role (kiểm tra thứ tự Role của bot)."
        embed.color = discord.Color.green()
        embed.add_field(name="Trạng thái", value=f"✅ Đã DUYỆT bởi {interaction.user.mention}\n{note}", inline=False)
        try:
            await msg.edit(embed=embed, view=None)
        except discord.HTTPException:
            pass
        if member:
            try:
                await member.send(f"Chúc mừng! Đơn đăng ký Admin/Staff tại **{guild.name}** đã được **DUYỆT**. {note}")
            except discord.HTTPException:
                pass
        await log(guild, "Đã duyệt đơn tuyển Admin/Staff",
                  f"Người duyệt: {interaction.user.mention}\nỨng viên: {member.mention if member else uid}\n{note}", discord.Color.green())
        await interaction.followup.send(f"Đã duyệt đơn! ({note})", ephemeral=True)

    @discord.ui.button(label="Từ Chối", style=discord.ButtonStyle.danger, custom_id="v15_app_reject")
    async def reject_btn(self, interaction: discord.Interaction, button: Button):
        if not self._can(interaction.user):
            await interaction.response.send_message("Chỉ Admin hoặc quản lý mới được từ chối đơn!", ephemeral=True)
            return
        msg = interaction.message
        if not msg or not msg.embeds:
            return
        embed = msg.embeds[0].copy()
        uid = self._id(embed, "UserID:")
        if not uid:
            await interaction.response.send_message("Không tìm thấy thông tin ứng viên trên phiếu đơn.", ephemeral=True)
            return
        await interaction.response.send_modal(RejectReasonModal(uid, msg, embed, self._id(embed, "AppID:")))


class AdminApplyModal(Modal, title="ĐƠN ĐĂNG KÝ TUYỂN ADMIN / STAFF"):
    discord_name = TextInput(label="1. Tên Discord *", placeholder="VD: user_discord", required=True, max_length=100)
    age = TextInput(label="2. Tuổi *", placeholder="VD: 18", required=True, max_length=20)
    reason = TextInput(label="3. Lý do muốn làm admin *", style=discord.TextStyle.paragraph,
                       placeholder="Nhập lý do bạn muốn tham gia đội ngũ Admin/Staff...", required=True, max_length=500)
    contribution = TextInput(label="4. Bạn đóng góp gì cho server *", style=discord.TextStyle.paragraph,
                             placeholder="VD: Hỗ trợ member, duyệt script, quản lý room voice...", required=True, max_length=500)
    free_time = TextInput(label="5. Thời gian rảnh *", placeholder="VD: Tối 19h - 23h, cuối tuần rảnh cả ngày",
                          required=True, max_length=400)

    async def on_submit(self, interaction: discord.Interaction):
        guild = interaction.guild
        if not guild:
            await interaction.response.send_message("Lệnh này chỉ dùng được trong server.", ephemeral=True)
            return
        c = await cfg(guild.id)
        ch = guild.get_channel(c["app_channel"]) if c["app_channel"] else None
        if not isinstance(ch, discord.TextChannel):
            await interaction.response.send_message("Server chưa cài kênh nhận đơn. Nhờ Admin dùng `/cauhinh kenh`.", ephemeral=True)
            return
        v = lambda t: t.value.strip()  # noqa: E731
        app_id = await app_create(guild.id, interaction.user.id, v(self.discord_name), v(self.age), v(self.reason),
                                     v(self.contribution), v(self.free_time))
        e = discord.Embed(title=f"ĐƠN ĐĂNG KÝ ADMIN / STAFF #{app_id}",
                          description=f"Người nộp: {interaction.user.mention} (`{interaction.user.id}`)",
                          color=discord.Color.gold(), timestamp=discord.utcnow())
        e.set_thumbnail(url=interaction.user.display_avatar.url)
        e.add_field(name="1. Tên Discord", value=v(self.discord_name), inline=True)
        e.add_field(name="2. Tuổi", value=v(self.age), inline=True)
        e.add_field(name="3. Lý do muốn làm admin", value=v(self.reason), inline=False)
        e.add_field(name="4. Đóng góp cho server", value=v(self.contribution), inline=False)
        e.add_field(name="5. Thời gian rảnh", value=v(self.free_time), inline=False)
        e.set_footer(text=f"UserID: {interaction.user.id} | AppID: {app_id}")
        try:
            await ch.send(embed=e, view=ApplicationReviewView())
            await interaction.response.send_message("Đã gửi đơn đăng ký thành công! Vui lòng chờ Ban Quản Trị xét duyệt.", ephemeral=True)
        except discord.HTTPException:
            await interaction.response.send_message("Không thể gửi đơn vào kênh xét duyệt (kiểm tra quyền của bot).", ephemeral=True)


# ============================================================================
# GIVEAWAY (lưu DB, tự bốc thăm khi hết giờ)
# ============================================================================
def giveaway_embed(prize: str, desc: str, host_name: str, end_ts: int, winners: int) -> discord.Embed:
    e = discord.Embed(title=f"🎁 GIVEAWAY: {prize}"[:256], description=desc[:800], color=discord.Color.gold())
    e.add_field(name="Kết thúc", value=f"<t:{end_ts}:R> (<t:{end_ts}:f>)" if end_ts else "Host tự bốc thăm", inline=True)
    e.add_field(name="Số giải", value=str(winners), inline=True)
    e.set_footer(text=f"Tổ chức bởi {host_name}")
    return e


async def finish_giveaway(bot, message_id: int) -> bool:
    ga = await ga_get(message_id)
    if not ga or ga["ended"]:
        return False
    await ga_end(message_id)
    ch = bot.get_channel(ga["channel_id"]) if ga["channel_id"] else None
    guild = bot.get_guild(ga["guild_id"])
    pool = [u for u in ga["entries"] if guild and guild.get_member(u)] or []
    winners = random.sample(pool, min(ga["winners"], len(pool))) if pool else []
    text = ("🎉 Chúc mừng " + ", ".join(f"<@{w}>" for w in winners) + f" đã trúng **{ga['prize']}**!") if winners \
        else f"😢 Giveaway **{ga['prize']}** kết thúc mà không có ai tham gia."
    if ch:
        try:
            msg = await ch.fetch_message(message_id)
            e = discord.Embed(title=f"🎁 GIVEAWAY ĐÃ KẾT THÚC: {ga['prize']}"[:256], description=text, color=discord.Color.dark_grey())
            await msg.edit(embed=e, view=None)
        except discord.HTTPException:
            pass
        await safe_send(ch, text, allowed_mentions=discord.AllowedMentions(users=True))
    return True


class GiveawayView(View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Tham Gia Giveaway", style=discord.ButtonStyle.primary, custom_id="v15_ga_join")
    async def join_btn(self, interaction: discord.Interaction, button: Button):
        res = await ga_toggle(interaction.message.id, interaction.user.id)
        if res is None:
            await interaction.response.send_message("Giveaway này đã kết thúc hoặc không còn tồn tại.", ephemeral=True)
            return
        joined, count = res
        await interaction.response.send_message(
            f"Đã ghi danh tham gia Giveaway! (Tổng: {count} người)" if joined else "Bạn đã rút khỏi Giveaway.", ephemeral=True)

    @discord.ui.button(label="Bốc Thăm Ngay (Admin/Host)", style=discord.ButtonStyle.success, custom_id="v15_ga_draw")
    async def draw_btn(self, interaction: discord.Interaction, button: Button):
        ga = await ga_get(interaction.message.id)
        if not ga or ga["ended"]:
            await interaction.response.send_message("Giveaway này đã kết thúc hoặc không còn tồn tại.", ephemeral=True)
            return
        if not (interaction.user.id == ga["host_id"] or is_boss(interaction)):
            await interaction.response.send_message("Chỉ người tạo giveaway hoặc Admin mới được bốc thăm!", ephemeral=True)
            return
        await interaction.response.send_message("Đang bốc thăm...", ephemeral=True)
        await finish_giveaway(interaction.client, interaction.message.id)


# ============================================================================
# ĐĂNG SCRIPT
# ============================================================================
class PostScriptModal(Modal, title="ĐĂNG CHIA SẺ SCRIPT MỚI"):
    game_name = TextInput(label="1. Tên Game / Hub *", placeholder="VD: Blox Fruits - Hub v2.4", required=True, max_length=100)
    status_note = TextInput(label="2. Trạng thái / Key *", placeholder="VD: Không Key (Keyless) | Chạy mượt trên executor phổ biến",
                            required=True, max_length=120)
    features = TextInput(label="3. Tính năng nổi bật *", style=discord.TextStyle.paragraph,
                         placeholder="VD: Auto Farm Level, Auto Raid, ESP, Sea Event...", required=True, max_length=500)
    script_code = TextInput(label="4. Code Script (loadstring...) *", style=discord.TextStyle.paragraph,
                            placeholder='loadstring(game:HttpGet("https://raw.githubusercontent.com/..."))()',
                            required=True, max_length=900)

    async def on_submit(self, interaction: discord.Interaction):
        if not isinstance(interaction.channel, discord.TextChannel):
            await interaction.response.send_message("Chỉ dùng lệnh này trong kênh văn bản của server!", ephemeral=True)
            return
        code = self.script_code.value.strip().replace("```", "'''")
        e = discord.Embed(title=f"📜 SCRIPT: {self.game_name.value.strip()}"[:256],
                          description=f"**Trạng thái:** {self.status_note.value.strip()}",
                          color=discord.Color.from_rgb(46, 204, 113), timestamp=discord.utcnow())
        e.add_field(name="✨ Tính năng nổi bật", value=self.features.value.strip()[:1024], inline=False)
        e.add_field(name="📋 Code Script (bấm nút copy ở góc khung code)", value=f"```lua\n{code}\n```"[:1024], inline=False)
        e.set_footer(text=f"Chia sẻ bởi {interaction.user.display_name}", icon_url=interaction.user.display_avatar.url)
        await interaction.response.send_message(embed=e)


async def setup_panels(bot):
    bot.add_view(VerifyView())
    bot.add_view(TicketOpenView())
    bot.add_view(TicketCloseView())
    bot.add_view(ApplicationReviewView())
    bot.add_view(SelfRoleView([]))
    bot.add_view(GiveawayView())


# ============================================================================
# 4. BẢO VỆ: ANTI-NUKE / RAID / SPAM / LINK / MENTION + /baove
# ============================================================================

_hits: dict = defaultdict(deque)
_joins: dict = defaultdict(deque)
_msgs: dict = defaultdict(deque)
_spam: dict = defaultdict(deque)

baove = BossGroup(name="baove", description="[Admin] Bảo vệ: anti-nuke, raid, spam, link, lockdown", guild_only=True)


# ----------------------------------------------------------------------------
# TIỆN ÍCH
# ----------------------------------------------------------------------------
def trusted(guild: discord.Guild, uid: int, c: dict) -> bool:
    return uid == guild.owner_id or (guild.me is not None and uid == guild.me.id) or uid in c["whitelist"]


def _hit(key, window: float) -> int:
    now = time.monotonic()
    dq = _hits[key]
    dq.append(now)
    while dq and now - dq[0] > window:
        dq.popleft()
    return len(dq)


async def _delete(message: discord.Message):
    try:
        await message.delete()
    except discord.HTTPException:
        pass


async def _timeout(member: discord.Member, minutes: int, reason: str) -> bool:
    try:
        await member.timeout(datetime.timedelta(minutes=minutes), reason=reason)
        return True
    except discord.HTTPException:
        return False


# ----------------------------------------------------------------------------
# ANTI-NUKE
# ----------------------------------------------------------------------------
async def _punish(guild: discord.Guild, user, label: str, count: int, c: dict):
    me = guild.me
    member = guild.get_member(user.id)
    stripped = []
    if member and me.guild_permissions.manage_roles:
        for r in list(member.roles):
            if r.is_default() or r.managed:
                continue
            if r < me.top_role and is_dangerous(r):
                try:
                    await member.remove_roles(r, reason=f"Anti-Nuke: {label}")
                    stripped.append(r.name)
                except discord.HTTPException:
                    pass
    mode, action = c["nuke_punish"], "Chỉ gỡ role nguy hiểm"
    try:
        if mode == "ban" and (not member or member.top_role < me.top_role):
            await guild.ban(user, reason=f"Anti-Nuke: {label}")
            action = "BAN"
        elif mode == "kick" and member and member.top_role < me.top_role:
            await member.kick(reason=f"Anti-Nuke: {label}")
            action = "KICK"
        elif mode in ("ban", "kick"):
            action = "Không phạt được (role đối tượng cao hơn Bot)"
    except discord.HTTPException:
        action = "Phạt thất bại (kiểm tra quyền/vị trí role của Bot)"
    await log(guild, "🚨 ANTI-NUKE KÍCH HOẠT",
              f"Đối tượng: {user.mention} (`{user.id}`)\nHành động: **{label}** ({count} lần / 10s)\n"
              f"Xử lý: **{action}**\nRole đã gỡ: `{', '.join(stripped) if stripped else 'Không có'}`")


async def nuke_check(guild: discord.Guild, audit_action, label: str, target_id: Optional[int] = None, bonus: int = 0):
    c = await cfg(guild.id)
    if c["antinuke"] != 1 or not guild.me or not guild.me.guild_permissions.view_audit_log:
        return
    await asyncio.sleep(0.5)  # chờ audit log ghi
    try:
        async for entry in guild.audit_logs(limit=5, action=audit_action):
            if (discord.utcnow() - entry.created_at).total_seconds() > 10:
                continue
            if target_id and getattr(entry.target, "id", None) != target_id:
                continue
            user = entry.user
            if not user or trusted(guild, user.id, c):
                return
            key = (guild.id, user.id, label)
            count = _hit(key, 10.0)
            if count >= c["nuke_limit"] + bonus:
                _hits[key].clear()
                await _punish(guild, user, label, count, c)
            return
    except discord.HTTPException:
        pass


async def on_guild_channel_delete(ch):
    await nuke_check(ch.guild, discord.AuditLogAction.channel_delete, "Xóa kênh hàng loạt")


async def on_guild_channel_create(ch):
    await nuke_check(ch.guild, discord.AuditLogAction.channel_create, "Tạo kênh hàng loạt", bonus=2)


async def on_guild_role_delete(role):
    await nuke_check(role.guild, discord.AuditLogAction.role_delete, "Xóa role hàng loạt")


async def on_guild_role_create(role):
    await nuke_check(role.guild, discord.AuditLogAction.role_create, "Tạo role hàng loạt", bonus=2)


async def on_webhooks_update(ch):
    await nuke_check(ch.guild, discord.AuditLogAction.webhook_create, "Tạo webhook hàng loạt", bonus=1)


async def on_member_remove_guard(member: discord.Member):
    await nuke_check(member.guild, discord.AuditLogAction.kick, "Kick hàng loạt", target_id=member.id)


async def on_member_ban_guard(guild: discord.Guild, user):
    await nuke_check(guild, discord.AuditLogAction.ban, "Ban hàng loạt", target_id=user.id)


# ----------------------------------------------------------------------------
# ANTI-RAID + CHẶN BOT LẠ
# ----------------------------------------------------------------------------
async def _raid_off_later(gid: int, secs: int):
    await asyncio.sleep(secs)
    await set_cfg(gid, "raid_mode", 0)


async def on_member_join_guard(member: discord.Member):
    guild = member.guild
    c = await cfg(guild.id)

    if member.bot:
        if c["antinuke"] != 1 or not guild.me or not guild.me.guild_permissions.view_audit_log:
            return
        await asyncio.sleep(0.8)
        try:
            async for e in guild.audit_logs(limit=5, action=discord.AuditLogAction.bot_add):
                if getattr(e.target, "id", None) == member.id:
                    if e.user and not trusted(guild, e.user.id, c):
                        try:
                            await member.kick(reason="Anti-Nuke: bot do người không tin cậy thêm vào")
                            await log(guild, "Chặn bot lạ",
                                      f"{e.user.mention} thêm bot **{member}** — đã kick bot. Thêm người đó vào whitelist nếu tin cậy.",
                                      discord.Color.orange())
                        except discord.HTTPException:
                            pass
                    break
        except discord.HTTPException:
            pass
        return

    if c["antiraid"] != 1:
        return
    now = time.monotonic()
    dq = _joins[guild.id]
    dq.append(now)
    while dq and now - dq[0] > 10:
        dq.popleft()
    if c["raid_mode"] == 0 and len(dq) >= c["raid_limit"]:
        await set_cfg(guild.id, "raid_mode", 1)
        c["raid_mode"] = 1
        bot.spawn(_raid_off_later(guild.id, 600))
        await log(guild, "🚨 PHÁT HIỆN RAID", f"{len(dq)} người vào trong 10 giây. Raid mode tự BẬT 10 phút.")
    if c["raid_mode"] == 1:
        age = (discord.utcnow() - member.created_at).days
        if age < c["min_age_days"]:
            try:
                await member.kick(reason=f"Raid mode: tài khoản quá mới ({age} ngày)")
                await log(guild, "Raid mode kick", f"Kick {member} (`{member.id}`) — tài khoản {age} ngày tuổi.", discord.Color.orange())
            except discord.HTTPException:
                pass


# ----------------------------------------------------------------------------
# KIỂM DUYỆT TIN NHẮN
# ----------------------------------------------------------------------------
LINK_RE = re.compile(
    r"(?:https?://|www\.)\S+"
    r"|discord(?:app)?\.(?:gg|com/invite)/\S+"
    r"|\b[a-z0-9][a-z0-9-]{1,}\.(?:com|net|org|io|gg|xyz|tk|ml|ga|cf|gq|ru|cn|site|online|top|club|link|me|tv|app|dev|vn|ly|cc|shop|store|live)\b(?:/\S*)?",
    re.I,
)


async def on_message_guard(message: discord.Message):
    if message.author.bot or not message.guild:
        return
    guild = message.guild
    member = message.author if isinstance(message.author, discord.Member) else None
    c = await cfg(guild.id)
    perms = member.guild_permissions if member else None
    staff = bool(member and (perms.administrator or perms.manage_guild or trusted(guild, member.id, c)))

    # --- Kênh bẫy ---
    if c["trap_channel"] and message.channel.id == c["trap_channel"] and not staff:
        await _delete(message)
        if member:
            try:
                await member.ban(reason="Nhắn tin vào kênh bẫy")
                await safe_send(message.channel, f"Đã **BAN** {member.mention} vì nhắn vào kênh bẫy!", delete_after=6)
                await log(guild, "Bẫy kênh kích hoạt", f"Người dùng: {member.mention} (`{member.id}`)\n"
                                                         f"Nội dung: `{(message.content or '')[:200]}`")
            except discord.HTTPException:
                pass
        return
    if staff or not member:
        return

    # --- Chống spam nhanh (5 tin / 6 giây) ---
    if is_protected(message.channel, c["antispam"], c["antispam_mode"], c["antispam_channels"], c["allowspam_channels"]):
        now = time.monotonic()
        dq = _spam[(guild.id, member.id)]
        dq.append(now)
        while dq and now - dq[0] > 6.0:
            dq.popleft()
        if len(dq) >= 5:
            dq.clear()
            await _delete(message)
            ok = await _timeout(member, 10, "Spam tin nhắn quá nhanh")
            await safe_send(message.channel, f"{member.mention} spam quá nhanh" + (", bị timeout 10 phút!" if ok else "!"), delete_after=6)
            await log(guild, "Chống Spam kích hoạt", f"{member.mention} tại {message.channel.mention}", discord.Color.orange())
            return

    # --- Mass-mention ---
    if c["antimention"] == 1:
        pings = len({u.id for u in message.mentions}) + len(message.role_mentions) + (c["mention_limit"] if message.mention_everyone else 0)
        if pings >= c["mention_limit"]:
            await _delete(message)
            ok = await _timeout(member, 30, "Mass-mention")
            await safe_send(message.channel, f"{member.mention} tag hàng loạt" + (" là ăn timeout 30 phút nhé!" if ok else " là không được!"), delete_after=6)
            await log(guild, "Chống mass-mention", f"{member.mention} tag **{pings}** lần tại {message.channel.mention}", discord.Color.orange())
            return

    content = (message.content or "").strip().lower()

    # --- Spam lặp nội dung (cùng 1 câu >= 4 lần / 15 giây) ---
    if c["antidup"] == 1 and len(content) >= 4:
        now = time.monotonic()
        dq = _msgs[(guild.id, member.id)]
        dq.append((now, content))
        while dq and now - dq[0][0] > 15:
            dq.popleft()
        if sum(1 for _, t in dq if t == content) >= 4:
            dq.clear()
            await _delete(message)
            ok = await _timeout(member, 10, "Spam lặp tin nhắn")
            await safe_send(message.channel, f"{member.mention} spam lặp tin" + (", timeout 10 phút!" if ok else "!"), delete_after=6)
            await log(guild, "Chống spam lặp", f"{member.mention} tại {message.channel.mention}", discord.Color.orange())
            return

    # --- Chống lừa đảo (free nitro, steam gift, link giả mạo) ---
    if content and LINK_RE.search(content) and SCAM_RE.search(content):
        await _delete(message)
        ok = await _timeout(member, 60, "Nghi ngờ link lừa đảo")
        await safe_send(message.channel, f"🚨 {member.mention} bị xóa tin nhắn nghi lừa đảo" + (" và timeout 60 phút." if ok else "."), delete_after=8)
        await log(guild, "🚨 Chặn link lừa đảo", f"{member.mention} tại {message.channel.mention}\nNội dung: `{content[:200]}`")
        return

    # --- Chống link (có http / invite / link trần dạng abc.com) ---
    if content and not perms.manage_messages and LINK_RE.search(content):
        if is_protected(message.channel, c["antilink"], c["antilink_mode"], c["antilink_channels"], c["allowlink_channels"]):
            await _delete(message)
            ok = await _timeout(member, 10, "Gửi link ở kênh không cho phép")
            await safe_send(message.channel, f"{member.mention} kênh này cấm gửi link!" + (" Timeout 10 phút." if ok else ""), delete_after=6)
            await log(guild, "Chống link", f"{member.mention} gửi link tại {message.channel.mention}", discord.Color.orange())
            return

    # --- Từ cấm (bỏ qua kênh script/được phép gửi link) ---
    if content and message.channel.id not in c["allowlink_channels"]:
        for word in c["badwords"]:
            if word and re.search(rf"(?<!\w){re.escape(word)}(?!\w)", content):
                await _delete(message)
                count, punished = await apply_warn(guild, member, guild.me.id if guild.me else 0, f"Dùng từ cấm: {word}")
                await safe_send(message.channel,
                                f"{member.mention} dùng từ cấm! Cảnh cáo ({count}/3)" + (" — đã bị timeout 60 phút." if punished else ""),
                                delete_after=6)
                return


# ----------------------------------------------------------------------------
# /baove
# ----------------------------------------------------------------------------
MODULES = [
    app_commands.Choice(name="Chống link", value="antilink"),
    app_commands.Choice(name="Chống spam nhanh", value="antispam"),
    app_commands.Choice(name="Chống lặp tin", value="antidup"),
    app_commands.Choice(name="Chống mass-mention", value="antimention"),
    app_commands.Choice(name="Anti-Nuke", value="antinuke"),
    app_commands.Choice(name="Anti-Raid", value="antiraid"),
    app_commands.Choice(name="Blacklist toàn hệ thống", value="antigban"),
    app_commands.Choice(name="Chống viết HOA", value="anticaps"),
    app_commands.Choice(name="Chống spam emoji", value="antiemoji"),
    app_commands.Choice(name="Chống chữ lỗi (zalgo)", value="antizalgo"),
]


@baove.command(name="trangthai", description="Xem trạng thái toàn bộ hệ thống bảo vệ")
async def b_status(i: discord.Interaction):
    g = i.guild
    c = await cfg(g.id)
    on = lambda k: "🟢 BẬT" if c[k] else "🔴 TẮT"  # noqa: E731
    e = discord.Embed(title=f"🛡️ BẢO VỆ — {g.name}", color=discord.Color.blurple())
    e.add_field(name="Chống link", value=f"{on('antilink')} ({c['antilink_mode']})", inline=True)
    e.add_field(name="Chống spam", value=f"{on('antispam')} ({c['antispam_mode']})", inline=True)
    e.add_field(name="Chống lặp tin", value=on("antidup"), inline=True)
    e.add_field(name="Mass-mention", value=f"{on('antimention')} (≥ {c['mention_limit']})", inline=True)
    e.add_field(name="Anti-Nuke", value=f"{on('antinuke')} ({c['nuke_limit']}/10s, phạt: {c['nuke_punish']})", inline=True)
    e.add_field(name="Anti-Raid", value=f"{on('antiraid')} ({c['raid_limit']} join/10s)", inline=True)
    e.add_field(name="Raid mode", value="🚨 ĐANG BẬT" if c["raid_mode"] else "Tắt", inline=True)
    e.add_field(name="Tuổi acc tối thiểu (raid)", value=f"{c['min_age_days']} ngày", inline=True)
    e.add_field(name="Whitelist", value=f"{len(c['whitelist'])} người", inline=True)
    e.add_field(name="Từ cấm", value=f"{len(c['badwords'])} từ", inline=True)
    e.add_field(name="Kênh bẫy", value=f"<#{c['trap_channel']}>" if c["trap_channel"] else "Chưa đặt", inline=True)
    if not g.me.guild_permissions.view_audit_log:
        e.add_field(name="⚠️ Thiếu quyền", value="Bot chưa có **View Audit Log** — Anti-Nuke sẽ không hoạt động.", inline=False)
    await i.response.send_message(embed=e, ephemeral=True)


@baove.command(name="bat", description="Bật/tắt một module bảo vệ")
@app_commands.describe(module="Module cần chỉnh", trang_thai="1 = Bật, 0 = Tắt")
@app_commands.choices(module=MODULES)
async def b_toggle(i: discord.Interaction, module: app_commands.Choice[str], trang_thai: app_commands.Range[int, 0, 1]):
    await set_cfg(i.guild.id, module.value, trang_thai)
    await i.response.send_message(f"Đã **{'BẬT' if trang_thai else 'TẮT'}** {module.name}.", ephemeral=True)


@baove.command(name="chedo", description="Chặn link/spam toàn server hay chỉ ở kênh đã chọn")
@app_commands.describe(module="Link hoặc Spam", che_do="Phạm vi áp dụng")
@app_commands.choices(
    module=[app_commands.Choice(name="Chống link", value="antilink_mode"), app_commands.Choice(name="Chống spam", value="antispam_mode")],
    che_do=[app_commands.Choice(name="Toàn server (trừ kênh được miễn)", value="all"),
            app_commands.Choice(name="Chỉ ở các kênh đã chọn", value="selected")],
)
async def b_mode(i: discord.Interaction, module: app_commands.Choice[str], che_do: app_commands.Choice[str]):
    await set_cfg(i.guild.id, module.value, che_do.value)
    await i.response.send_message(f"Đã đổi {module.name} sang: **{che_do.name}**.", ephemeral=True)


LIST_KEYS = {
    "chanlink": ("antilink_channels", "allowlink_channels"),
    "cholink": ("allowlink_channels", "antilink_channels"),
    "chanspam": ("antispam_channels", "allowspam_channels"),
    "chospam": ("allowspam_channels", "antispam_channels"),
}


@baove.command(name="kenh", description="Thêm/xóa kênh vào danh sách chặn hoặc miễn trừ link/spam")
@app_commands.describe(loai="Danh sách cần chỉnh", hanh_dong="Thêm hoặc xóa", kenh="Kênh áp dụng")
@app_commands.choices(
    loai=[app_commands.Choice(name="Kênh BỊ CHẶN link", value="chanlink"), app_commands.Choice(name="Kênh ĐƯỢC GỬI link/script", value="cholink"),
          app_commands.Choice(name="Kênh BỊ chống spam", value="chanspam"), app_commands.Choice(name="Kênh ĐƯỢC nhắn nhanh", value="chospam")],
    hanh_dong=[app_commands.Choice(name="Thêm", value="add"), app_commands.Choice(name="Xóa", value="remove")],
)
async def b_channels(i: discord.Interaction, loai: app_commands.Choice[str], hanh_dong: app_commands.Choice[str], kenh: discord.TextChannel):
    main_key, other_key = LIST_KEYS[loai.value]
    c = await cfg(i.guild.id)
    if hanh_dong.value == "add":
        ids = c[main_key]
        if kenh.id not in ids:
            ids.append(kenh.id)
        await set_cfg(i.guild.id, main_key, ids)
        await set_cfg(i.guild.id, other_key, [x for x in c[other_key] if x != kenh.id])
        await i.response.send_message(f"Đã thêm {kenh.mention} vào **{loai.name}**.", ephemeral=True)
    else:
        await set_cfg(i.guild.id, main_key, [x for x in c[main_key] if x != kenh.id])
        await i.response.send_message(f"Đã gỡ {kenh.mention} khỏi **{loai.name}**.", ephemeral=True)


@baove.command(name="tucam", description="Quản lý danh sách từ cấm")
@app_commands.describe(hanh_dong="Xem / Thêm / Xóa", tu="Từ cần thêm hoặc xóa")
@app_commands.choices(hanh_dong=[app_commands.Choice(name="Xem danh sách", value="list"), app_commands.Choice(name="Thêm từ", value="add"),
                                 app_commands.Choice(name="Xóa từ", value="remove")])
async def b_badwords(i: discord.Interaction, hanh_dong: app_commands.Choice[str], tu: Optional[str] = None):
    c = await cfg(i.guild.id)
    words = c["badwords"]
    if hanh_dong.value == "list":
        txt = ", ".join(f"`{w}`" for w in words) or "Trống"
        await i.response.send_message(f"🚫 **Từ cấm ({len(words)}):** {txt}"[:1990], ephemeral=True)
        return
    w = (tu or "").strip().lower().replace(",", "")
    if not w:
        await i.response.send_message("Hãy nhập từ cần thêm/xóa.", ephemeral=True)
        return
    if hanh_dong.value == "add" and w not in words:
        words.append(w)
    elif hanh_dong.value == "remove":
        words = [x for x in words if x != w]
    await set_cfg(i.guild.id, "badwords", words)
    await i.response.send_message(f"Đã {'thêm' if hanh_dong.value == 'add' else 'xóa'} từ cấm `{w}`.", ephemeral=True)


@baove.command(name="cauhinh", description="Chỉnh ngưỡng nhạy của anti-nuke / mention / raid")
@app_commands.describe(nguong_nuke="Số hành động phá hoại trong 10s thì bị phạt (2-10)", hinh_phat="Hình phạt khi nuke",
                       nguong_mention="Số mention tối đa trong 1 tin (3-20)", nguong_raid="Số người join trong 10s thì bật raid mode (3-30)",
                       tuoi_acc="Tuổi acc tối thiểu (ngày) khi raid mode bật (0-30)")
@app_commands.choices(hinh_phat=[app_commands.Choice(name="Chỉ gỡ role nguy hiểm", value="strip"),
                                 app_commands.Choice(name="Gỡ role + Kick", value="kick"),
                                 app_commands.Choice(name="Gỡ role + Ban", value="ban")])
async def b_config(i: discord.Interaction, nguong_nuke: Optional[app_commands.Range[int, 2, 10]] = None,
                   hinh_phat: Optional[app_commands.Choice[str]] = None,
                   nguong_mention: Optional[app_commands.Range[int, 3, 20]] = None,
                   nguong_raid: Optional[app_commands.Range[int, 3, 30]] = None,
                   tuoi_acc: Optional[app_commands.Range[int, 0, 30]] = None):
    changes = {"nuke_limit": nguong_nuke, "nuke_punish": hinh_phat.value if hinh_phat else None, "mention_limit": nguong_mention,
               "raid_limit": nguong_raid, "min_age_days": tuoi_acc}
    changes = {k: v for k, v in changes.items() if v is not None}
    if not changes:
        await i.response.send_message("Chưa chọn thông số nào để đổi.", ephemeral=True)
        return
    for k, v in changes.items():
        await set_cfg(i.guild.id, k, v)
    await i.response.send_message("✅ Đã cập nhật. Xem lại bằng `/baove trangthai`.", ephemeral=True)


@baove.command(name="whitelist", description="Quản lý người tin cậy (miễn anti-nuke/spam/mention)")
@app_commands.describe(hanh_dong="Xem / Thêm / Xóa", thanh_vien="Thành viên cần thêm/xóa")
@app_commands.choices(hanh_dong=[app_commands.Choice(name="Xem danh sách", value="list"), app_commands.Choice(name="Thêm", value="add"),
                                 app_commands.Choice(name="Xóa", value="remove")])
async def b_whitelist(i: discord.Interaction, hanh_dong: app_commands.Choice[str], thanh_vien: Optional[discord.Member] = None):
    c = await cfg(i.guild.id)
    ids = c["whitelist"]
    if hanh_dong.value == "list":
        txt = "\n".join(f"• <@{x}>" for x in ids) or "Trống (chủ server luôn được miễn trừ)."
        await i.response.send_message(f"**Whitelist:**\n{txt}", ephemeral=True)
        return
    if not thanh_vien:
        await i.response.send_message("Hãy chọn thành viên.", ephemeral=True)
        return
    if hanh_dong.value == "add" and thanh_vien.id not in ids:
        ids.append(thanh_vien.id)
    elif hanh_dong.value == "remove":
        ids = [x for x in ids if x != thanh_vien.id]
    await set_cfg(i.guild.id, "whitelist", ids)
    await i.response.send_message(f"✅ Đã {'thêm' if hanh_dong.value == 'add' else 'gỡ'} {thanh_vien.mention} {'vào' if hanh_dong.value == 'add' else 'khỏi'} whitelist.", ephemeral=True)


@baove.command(name="bay", description="Đặt/tắt kênh bẫy: ai nhắn vào bị BAN ngay")
@app_commands.describe(kenh="Kênh bẫy (bỏ trống để tắt)")
async def b_trap(i: discord.Interaction, kenh: Optional[discord.TextChannel] = None):
    await set_cfg(i.guild.id, "trap_channel", kenh.id if kenh else None)
    await i.response.send_message(f"Đã bật **Kênh bẫy** tại {kenh.mention}. Ai nhắn vào sẽ bị **BAN**." if kenh else "Đã tắt kênh bẫy.", ephemeral=True)


@baove.command(name="raidmode", description="Bật/tắt Raid mode (kick tài khoản mới tạo khi vào server)")
async def b_raid(i: discord.Interaction, bat: bool):
    await set_cfg(i.guild.id, "raid_mode", 1 if bat else 0)
    if bat:
        bot.spawn(_raid_off_later(i.guild.id, 1800))
    await i.response.send_message("🚨 Raid mode **BẬT** (tự tắt sau 30 phút)." if bat else "✅ Raid mode **TẮT**.", ephemeral=True)


@baove.command(name="lockdown", description="KHẨN CẤP: khóa chat toàn bộ kênh text của @everyone")
async def b_lockdown(i: discord.Interaction, ly_do: str = "Khẩn cấp"):
    await i.response.defer()
    g = i.guild
    state, count = [], 0
    for ch in g.text_channels:
        ow = ch.overwrites_for(g.default_role)
        if ow.send_messages is False:
            continue
        prev = -1 if ow.send_messages is None else 1
        ow.send_messages = False
        try:
            await ch.set_permissions(g.default_role, overwrite=ow, reason=f"Lockdown bởi {i.user}: {ly_do}")
            state.append(f"{ch.id}:{prev}")
            count += 1
            await asyncio.sleep(0.35)
        except discord.HTTPException:
            pass
    await set_cfg(g.id, "lockdown_state", ",".join(state) if state else None)
    await log(g, "🔒 LOCKDOWN", f"{i.user.mention} khóa **{count}** kênh. Lý do: {ly_do}")
    await i.followup.send(f"🔒 Đã khóa **{count}** kênh. Lý do: {ly_do}\nMở lại bằng `/baove mokhoa`.")


@baove.command(name="mokhoa", description="Mở khóa các kênh đã bị lockdown")
async def b_unlock(i: discord.Interaction):
    await i.response.defer()
    g = i.guild
    c = await cfg(g.id)
    done = 0
    for item in [x for x in c["lockdown_state"].split(",") if ":" in x]:
        cid, prev = item.split(":")
        ch = g.get_channel(int(cid))
        if not isinstance(ch, discord.TextChannel):
            continue
        ow = ch.overwrites_for(g.default_role)
        ow.send_messages = None if prev == "-1" else True
        try:
            await ch.set_permissions(g.default_role, overwrite=ow, reason=f"Mở khóa bởi {i.user}")
            done += 1
            await asyncio.sleep(0.35)
        except discord.HTTPException:
            pass
    await set_cfg(g.id, "lockdown_state", None)
    await log(g, "🔓 Mở khóa lockdown", f"{i.user.mention} mở lại **{done}** kênh.", discord.Color.green())
    await i.followup.send(f"🔓 Đã mở khóa **{done}** kênh.")


async def setup_guard(bot):
    bot.tree.add_command(baove)
    for fn, event in (
        (on_guild_channel_delete, "on_guild_channel_delete"), (on_guild_channel_create, "on_guild_channel_create"),
        (on_guild_role_delete, "on_guild_role_delete"), (on_guild_role_create, "on_guild_role_create"),
        (on_webhooks_update, "on_webhooks_update"), (on_member_remove_guard, "on_member_remove"),
        (on_member_ban_guard, "on_member_ban"), (on_member_join_guard, "on_member_join"),
        (on_message_guard, "on_message"),
    ):
        bot.add_listener(fn, event)


# ============================================================================
# 5. QUẢN TRỊ: /kenh /danhmuc /role /admin /mod
# ============================================================================

kenh_g = BossGroup(name="kenh", description="[Admin] Quản lý kênh chat/voice", guild_only=True)
danhmuc_g = BossGroup(name="danhmuc", description="[Admin] Quản lý danh mục (thư mục)", guild_only=True)
role_g = BossGroup(name="role", description="[Admin] Quản lý role", guild_only=True)
admin_g = BossGroup(name="admin", description="[Admin] Công cụ riêng cho Admin & chủ box", guild_only=True)
mod_g = app_commands.Group(name="mod", description="Kiểm duyệt: cảnh cáo, mute, kick, ban, dọn chat...", guild_only=True)

PO = discord.PermissionOverwrite


def _private_ow(i: discord.Interaction) -> dict:
    g = i.guild
    return {
        g.default_role: PO(view_channel=False),
        g.me: PO(view_channel=True, send_messages=True, manage_channels=True, connect=True),
        i.user: PO(view_channel=True, send_messages=True, connect=True),
    }


# ============================================================================
# /kenh
# ============================================================================
@kenh_g.command(name="taotext", description="Tạo kênh chat mới")
@app_commands.describe(ten="Tên kênh", danhmuc="Danh mục chứa kênh", rieng_tu="Ẩn khỏi @everyone", chu_de="Chủ đề kênh")
async def k_taotext(i: discord.Interaction, ten: str, danhmuc: Optional[discord.CategoryChannel] = None,
                    rieng_tu: bool = False, chu_de: Optional[str] = None):
    await i.response.defer(ephemeral=True)
    ch = await i.guild.create_text_channel(slug(ten), category=danhmuc, topic=chu_de,
                                           overwrites=_private_ow(i) if rieng_tu else {}, reason=f"/kenh taotext bởi {i.user}")
    await i.followup.send(f"✅ Đã tạo kênh {ch.mention}", ephemeral=True)


@kenh_g.command(name="taovoice", description="Tạo kênh thoại mới")
@app_commands.describe(ten="Tên kênh", danhmuc="Danh mục chứa kênh", gioi_han="Giới hạn người (0 = không giới hạn)", rieng_tu="Ẩn khỏi @everyone")
async def k_taovoice(i: discord.Interaction, ten: str, danhmuc: Optional[discord.CategoryChannel] = None,
                     gioi_han: app_commands.Range[int, 0, 99] = 0, rieng_tu: bool = False):
    await i.response.defer(ephemeral=True)
    ch = await i.guild.create_voice_channel(ten.strip()[:90] or "Room mới", category=danhmuc, user_limit=gioi_han,
                                            overwrites=_private_ow(i) if rieng_tu else {}, reason=f"/kenh taovoice bởi {i.user}")
    await i.followup.send(f"✅ Đã tạo kênh thoại {ch.mention}", ephemeral=True)


@kenh_g.command(name="xoa", description="Xóa vĩnh viễn một kênh")
@app_commands.describe(kenh="Kênh cần xóa")
async def k_xoa(i: discord.Interaction, kenh: discord.abc.GuildChannel):
    if isinstance(kenh, discord.CategoryChannel):
        await i.response.send_message("Đây là danh mục — dùng `/danhmuc xoa`.", ephemeral=True)
        return
    if not await confirm(i, f"⚠️ Xóa vĩnh viễn kênh **{kenh.name}**? Không khôi phục được!"):
        return
    name = kenh.name
    await kenh.delete(reason=f"/kenh xoa bởi {i.user}")
    await log(i.guild, "Admin xóa kênh", f"{i.user.mention} đã xóa kênh `{name}`", discord.Color.orange())
    await finish(i, f"🗑️ Đã xóa kênh `{name}`.")


@kenh_g.command(name="doiten", description="Đổi tên kênh")
async def k_doiten(i: discord.Interaction, kenh: discord.abc.GuildChannel, ten_moi: str):
    await kenh.edit(name=ten_moi.strip()[:100], reason=f"Đổi tên bởi {i.user}")
    await i.response.send_message(f"✅ Đã đổi tên thành **{ten_moi.strip()[:100]}**", ephemeral=True)


@kenh_g.command(name="an", description="Ẩn kênh khỏi @everyone")
async def k_an(i: discord.Interaction, kenh: discord.abc.GuildChannel):
    await kenh.set_permissions(i.guild.default_role, view_channel=False, reason=f"Ẩn kênh bởi {i.user}")
    await i.response.send_message(f"🙈 Đã ẩn **{kenh.name}** khỏi @everyone.", ephemeral=True)


@kenh_g.command(name="hien", description="Hiện lại kênh (bỏ chặn xem của @everyone)")
async def k_hien(i: discord.Interaction, kenh: discord.abc.GuildChannel):
    await kenh.set_permissions(i.guild.default_role, view_channel=None, reason=f"Hiện kênh bởi {i.user}")
    await i.response.send_message(f"👀 Đã hiện **{kenh.name}**.", ephemeral=True)


@kenh_g.command(name="nhanban", description="Nhân bản kênh (giữ nguyên quyền)")
async def k_nhanban(i: discord.Interaction, kenh: discord.abc.GuildChannel):
    await i.response.defer(ephemeral=True)
    new = await kenh.clone(reason=f"Nhân bản bởi {i.user}")
    await i.followup.send(f"✅ Đã nhân bản: {new.mention}", ephemeral=True)


@kenh_g.command(name="datlai", description="Xóa sạch tin nhắn bằng cách tạo lại kênh (giữ quyền & vị trí)")
async def k_datlai(i: discord.Interaction, kenh: discord.TextChannel):
    if not await confirm(i, f"⚠️ Làm mới kênh **{kenh.name}** (xóa sạch toàn bộ tin nhắn)?\n"
                            "Nếu kênh này đang được đặt làm log/xác thực/chào mừng... bạn phải đặt lại sau đó."):
        return
    new = await kenh.clone(reason=f"Làm mới kênh bởi {i.user}")
    await new.edit(position=kenh.position)
    await kenh.delete(reason=f"Làm mới kênh bởi {i.user}")
    await new.send(f"💥 Kênh đã được dọn sạch bởi {i.user.mention}.")
    await finish(i, f"✅ Đã làm mới: {new.mention}")


@kenh_g.command(name="chude", description="Đặt chủ đề (topic) cho kênh chat")
async def k_chude(i: discord.Interaction, kenh: discord.TextChannel, noi_dung: str):
    await kenh.edit(topic=noi_dung[:1000], reason=f"Đổi topic bởi {i.user}")
    await i.response.send_message(f"✅ Đã đặt chủ đề cho {kenh.mention}.", ephemeral=True)


# ============================================================================
# /danhmuc
# ============================================================================
@danhmuc_g.command(name="tao", description="Tạo danh mục mới")
async def d_tao(i: discord.Interaction, ten: str, rieng_tu: bool = False):
    await i.response.defer(ephemeral=True)
    cat = await i.guild.create_category(ten.strip()[:90] or "DANH MỤC MỚI", overwrites=_private_ow(i) if rieng_tu else {},
                                        reason=f"/danhmuc tao bởi {i.user}")
    await i.followup.send(f"✅ Đã tạo danh mục **{cat.name}**", ephemeral=True)


@danhmuc_g.command(name="xoa", description="Xóa danh mục (tùy chọn xóa luôn kênh bên trong)")
@app_commands.describe(danhmuc="Danh mục cần xóa", xoa_kenh_con="Xóa luôn tất cả kênh con")
async def d_xoa(i: discord.Interaction, danhmuc: discord.CategoryChannel, xoa_kenh_con: bool = False):
    n = len(danhmuc.channels)
    txt = (f"⚠️ Xóa danh mục **{danhmuc.name}** cùng **{n}** kênh bên trong? Không khôi phục được!" if xoa_kenh_con
           else f"⚠️ Xóa danh mục **{danhmuc.name}**? ({n} kênh con sẽ được giữ lại)")
    if not await confirm(i, txt):
        return
    name, deleted = danhmuc.name, 0
    if xoa_kenh_con:
        for ch in list(danhmuc.channels):
            try:
                await ch.delete(reason=f"/danhmuc xoa bởi {i.user}")
                deleted += 1
                await asyncio.sleep(0.4)
            except discord.HTTPException:
                pass
    await danhmuc.delete(reason=f"/danhmuc xoa bởi {i.user}")
    await log(i.guild, "Admin xóa danh mục", f"{i.user.mention} xóa `{name}` (kênh con đã xóa: {deleted})", discord.Color.orange())
    await finish(i, f"🗑️ Đã xóa danh mục `{name}` (xóa {deleted} kênh con).")


@danhmuc_g.command(name="doiten", description="Đổi tên danh mục")
async def d_doiten(i: discord.Interaction, danhmuc: discord.CategoryChannel, ten_moi: str):
    await danhmuc.edit(name=ten_moi.strip()[:90], reason=f"Đổi tên danh mục bởi {i.user}")
    await i.response.send_message("✅ Đã đổi tên danh mục.", ephemeral=True)


# ============================================================================
# /role
# ============================================================================
async def _role_guard(i: discord.Interaction, role: discord.Role) -> bool:
    block = role_block(i, role)
    if block:
        await i.response.send_message(f"❌ {block}", ephemeral=True)
        return False
    return True


@role_g.command(name="tao", description="Tạo role mới")
@app_commands.describe(ten="Tên role", mau="Màu hex, VD: ff0000", hien_thi_rieng="Hiện riêng trong danh sách thành viên", mention="Cho phép mention")
async def r_tao(i: discord.Interaction, ten: str, mau: Optional[str] = None, hien_thi_rieng: bool = False, mention: bool = False):
    color = parse_color(mau)
    if mau and not color:
        await i.response.send_message("Mã màu không hợp lệ (VD: `ff0000`).", ephemeral=True)
        return
    r = await i.guild.create_role(name=ten.strip()[:100], colour=color or discord.Color.default(), hoist=hien_thi_rieng,
                                  mentionable=mention, reason=f"/role tao bởi {i.user}")
    await i.response.send_message(f"✅ Đã tạo role {r.mention}", ephemeral=True)


@role_g.command(name="xoa", description="Xóa role")
async def r_xoa(i: discord.Interaction, role: discord.Role):
    if not await _role_guard(i, role):
        return
    if not await confirm(i, f"⚠️ Xóa role **{role.name}** ({len(role.members)} thành viên đang có)?"):
        return
    name = role.name
    await role.delete(reason=f"/role xoa bởi {i.user}")
    await log(i.guild, "Admin xóa role", f"{i.user.mention} xóa role `{name}`", discord.Color.orange())
    await finish(i, f"🗑️ Đã xóa role `{name}`.")


@role_g.command(name="doimau", description="Đổi màu role")
async def r_doimau(i: discord.Interaction, role: discord.Role, mau: str):
    if not await _role_guard(i, role):
        return
    color = parse_color(mau)
    if not color:
        await i.response.send_message("Mã màu không hợp lệ (VD: `00ff88`).", ephemeral=True)
        return
    await role.edit(colour=color, reason=f"Đổi màu bởi {i.user}")
    await i.response.send_message(f"🎨 Đã đổi màu role {role.mention}.", ephemeral=True)


@role_g.command(name="doiten", description="Đổi tên role")
async def r_doiten(i: discord.Interaction, role: discord.Role, ten_moi: str):
    if not await _role_guard(i, role):
        return
    await role.edit(name=ten_moi.strip()[:100], reason=f"Đổi tên role bởi {i.user}")
    await i.response.send_message("✅ Đã đổi tên role.", ephemeral=True)


@role_g.command(name="cap", description="Cấp một role cho thành viên")
async def r_cap(i: discord.Interaction, thanh_vien: discord.Member, role: discord.Role):
    if not await _role_guard(i, role):
        return
    await thanh_vien.add_roles(role, reason=f"Cấp role bởi {i.user}")
    await i.response.send_message(f"✅ Đã cấp {role.mention} cho {thanh_vien.mention}.")


@role_g.command(name="go", description="Gỡ một role khỏi thành viên")
async def r_go(i: discord.Interaction, thanh_vien: discord.Member, role: discord.Role):
    if not await _role_guard(i, role):
        return
    await thanh_vien.remove_roles(role, reason=f"Gỡ role bởi {i.user}")
    await i.response.send_message(f"✅ Đã gỡ {role.mention} khỏi {thanh_vien.mention}.")


@role_g.command(name="hangloat", description="Cấp hoặc gỡ 1 role hàng loạt cho toàn bộ thành viên")
@app_commands.choices(hanh_dong=[app_commands.Choice(name="Cấp role cho tất cả", value="add"),
                                 app_commands.Choice(name="Gỡ role khỏi tất cả", value="remove")])
async def r_bulk(i: discord.Interaction, hanh_dong: app_commands.Choice[str], role: discord.Role):
    if not await _role_guard(i, role):
        return
    if not await confirm(i, f"⚠️ {hanh_dong.name} — role **{role.name}**? Có thể mất vài phút với server đông."):
        return
    changed = 0
    for m in list(i.guild.members):
        if m.bot:
            continue
        try:
            if hanh_dong.value == "add" and role not in m.roles:
                await m.add_roles(role, reason="Role hàng loạt")
                changed += 1
                await asyncio.sleep(0.3)
            elif hanh_dong.value == "remove" and role in m.roles:
                await m.remove_roles(role, reason="Role hàng loạt")
                changed += 1
                await asyncio.sleep(0.3)
        except discord.HTTPException:
            pass
    await finish(i, f"Hoàn tất! Đã cập nhật role **{role.name}** cho **{changed}** thành viên.")


# ============================================================================
# /admin (mục riêng cho Admin & chủ box)
# ============================================================================
@admin_g.command(name="noi", description="Cho bot gửi tin nhắn thay bạn vào kênh")
async def a_say(i: discord.Interaction, noi_dung: str, kenh: Optional[discord.TextChannel] = None):
    target = kenh or i.channel
    if not isinstance(target, discord.TextChannel):
        return
    await target.send(noi_dung[:1900], allowed_mentions=discord.AllowedMentions.none())
    await i.response.send_message(f"Đã gửi tin nhắn vào {target.mention}.", ephemeral=True)


@admin_g.command(name="thongbao", description="Gửi thông báo Embed vào kênh chỉ định")
async def a_announce(i: discord.Interaction, kenh: discord.TextChannel, tieu_de: str, noi_dung: str):
    e = discord.Embed(title=tieu_de[:256], description=noi_dung[:4000], color=discord.Color.gold(), timestamp=discord.utcnow())
    e.set_footer(text=f"Thông báo từ {i.guild.name}")
    await kenh.send(embed=e)
    await i.response.send_message(f"Đã gửi thông báo tới {kenh.mention}.", ephemeral=True)


@admin_g.command(name="xu", description="Cộng/Trừ/Đặt Xu cho thành viên")
@app_commands.choices(hanh_dong=[app_commands.Choice(name="Cộng thêm Xu", value="add"), app_commands.Choice(name="Trừ bớt Xu", value="sub"),
                                 app_commands.Choice(name="Đặt bằng số Xu", value="set")])
async def a_xu(i: discord.Interaction, thanh_vien: discord.Member, hanh_dong: app_commands.Choice[str], so_xu: app_commands.Range[int, 0, 1_000_000_000]):
    async with user_lock(thanh_vien.id):
        if hanh_dong.value == "add":
            xu = await add_xu(thanh_vien.id, so_xu)
        elif hanh_dong.value == "sub":
            xu = await add_xu(thanh_vien.id, -so_xu)
        else:
            await set_fields(thanh_vien.id, xu=so_xu)
            xu = so_xu
    await i.response.send_message(f"Ví của {thanh_vien.mention}: **{xu:,} Xu**.")


@admin_g.command(name="danhhieu", description="Đặt danh hiệu cho thành viên")
async def a_title(i: discord.Interaction, thanh_vien: discord.Member, danh_hieu: str):
    title = danh_hieu.strip()[:40] or "Thành Viên"
    await set_fields(thanh_vien.id, title=title)
    await i.response.send_message(f"Đã đặt danh hiệu **{title}** cho {thanh_vien.mention}.")


@admin_g.command(name="banid", description="Ban theo User ID (kể cả người đã rời server)")
async def a_banid(i: discord.Interaction, user_id: str, ly_do: str = "Ban bởi Admin"):
    if not user_id.strip().isdigit():
        await i.response.send_message("User ID không hợp lệ.", ephemeral=True)
        return
    uid = int(user_id.strip())
    if uid in (i.guild.owner_id, i.guild.me.id, i.user.id):
        await i.response.send_message("Không ban được đối tượng này.", ephemeral=True)
        return
    await i.guild.ban(discord.Object(id=uid), reason=f"{ly_do} | bởi {i.user}")
    await i.response.send_message(f"🔨 Đã ban ID `{uid}`.", ephemeral=True)


@admin_g.command(name="tenserver", description="Đổi tên server")
async def a_rename(i: discord.Interaction, ten: str):
    await i.guild.edit(name=ten.strip()[:100], reason=f"Đổi tên server bởi {i.user}")
    await i.response.send_message("✅ Đã đổi tên server.", ephemeral=True)


@admin_g.command(name="invite", description="Tạo link mời")
@app_commands.describe(kenh="Kênh tạo invite (mặc định kênh hiện tại)", het_han_gio="Hết hạn sau bao nhiêu giờ (0 = vĩnh viễn)", so_lan="Số lần dùng tối đa (0 = vô hạn)")
async def a_invite(i: discord.Interaction, kenh: Optional[discord.TextChannel] = None,
                   het_han_gio: app_commands.Range[int, 0, 168] = 24, so_lan: app_commands.Range[int, 0, 100] = 0):
    inv = await (kenh or i.channel).create_invite(max_age=het_han_gio * 3600, max_uses=so_lan, unique=True, reason=f"Tạo invite bởi {i.user}")
    await i.response.send_message(f"🔗 {inv.url}", ephemeral=True)


@admin_g.command(name="trangthai", description="Trạng thái bot: ping, uptime, dữ liệu, sao lưu")
async def a_status(i: discord.Interaction):
    bot = i.client
    delta = datetime.datetime.now(datetime.timezone.utc) - bot.start_time
    h, rem = divmod(int(delta.total_seconds()), 3600)
    m, s = divmod(rem, 60)
    e = discord.Embed(title="TRẠNG THÁI BOT", color=discord.Color.green())
    e.add_field(name="Ping", value=f"{round(bot.latency * 1000)} ms", inline=True)
    e.add_field(name="Uptime", value=f"{h}h {m}m {s}s", inline=True)
    e.add_field(name="Python", value=sys.version.split()[0], inline=True)
    e.add_field(name="Server / Lệnh", value=f"{len(bot.guilds)} / {len(bot.tree.get_commands())} nhóm", inline=True)
    e.add_field(name="Dữ liệu", value=f"{size_bytes():,} bytes", inline=True)
    e.add_field(name="Sao lưu", value=bot.backup_info(), inline=True)
    e.add_field(name="Đường dẫn DB", value=f"`{DB_FILE}`", inline=False)
    await i.response.send_message(embed=e, ephemeral=True)


@admin_g.command(name="saoluu", description="Sao lưu dữ liệu ngay và nhận file backup")
async def a_backup(i: discord.Interaction):
    await i.response.defer(ephemeral=True)
    path = await i.client.backup_now()
    if not path:
        await i.followup.send("❌ Sao lưu thất bại, xem log trên Render.", ephemeral=True)
        return
    await i.followup.send("✅ Đã sao lưu. File dưới đây chứa toàn bộ dữ liệu bot — giữ kín nhé!",
                          file=discord.File(path, filename=os.path.basename(path)), ephemeral=True)


@admin_g.command(name="dongbo", description="Đồng bộ lại toàn bộ Slash Commands lên Discord")
async def a_sync(i: discord.Interaction):
    await i.response.defer(ephemeral=True)
    n = await i.client.sync_commands(force=True)
    await i.followup.send(f"Đã đồng bộ **{n}** lệnh.", ephemeral=True)


# ============================================================================
# /mod (theo quyền, không bắt buộc Admin)
# ============================================================================
async def _mod_guard(i: discord.Interaction, member: discord.Member) -> bool:
    block = mod_block(i, member)
    if block:
        await i.response.send_message(f"❌ {block}", ephemeral=True)
        return False
    return True


@mod_g.command(name="warn", description="Cảnh cáo thành viên (đủ 3 lần sẽ bị timeout 60 phút)")
@app_commands.checks.has_permissions(kick_members=True)
async def m_warn(i: discord.Interaction, thanh_vien: discord.Member, ly_do: str):
    if not await _mod_guard(i, thanh_vien):
        return
    count, punished = await apply_warn(i.guild, thanh_vien, i.user.id, ly_do)
    await case_add(i.guild.id, thanh_vien.id, i.user.id, "warn", ly_do)
    await i.response.send_message(f"⚠️ {thanh_vien.mention} bị cảnh cáo (**{count}/3**). Lý do: {ly_do}"
                                  + ("\n⏳ Đủ 3 cảnh cáo — đã timeout 60 phút." if punished else ""))


@mod_g.command(name="warns", description="Xem lịch sử cảnh cáo của thành viên")
async def m_warns(i: discord.Interaction, thanh_vien: Optional[discord.Member] = None):
    t = thanh_vien or i.user
    rows = await warn_list(i.guild.id, t.id)
    total = await warn_count(i.guild.id, t.id)
    lines = [f"• <t:{ts}:d> — {reason} (bởi <@{mid}>)" for mid, reason, ts in rows]
    await i.response.send_message(f"⚠️ {t.mention} có **{total}/3** cảnh cáo.\n" + ("\n".join(lines) if lines else "Sạch sẽ!"))


@mod_g.command(name="xoawarn", description="Xóa toàn bộ cảnh cáo của thành viên")
@app_commands.checks.has_permissions(moderate_members=True)
async def m_clearwarn(i: discord.Interaction, thanh_vien: discord.Member):
    await warn_clear(i.guild.id, thanh_vien.id)
    await i.response.send_message(f"Đã xóa cảnh cáo của {thanh_vien.mention}.")


@mod_g.command(name="mute", description="Timeout thành viên theo số phút")
@app_commands.checks.has_permissions(moderate_members=True)
async def m_mute(i: discord.Interaction, thanh_vien: discord.Member, phut: app_commands.Range[int, 1, 40320], ly_do: str = "Không có lý do"):
    if not await _mod_guard(i, thanh_vien):
        return
    await thanh_vien.timeout(datetime.timedelta(minutes=phut), reason=f"{ly_do} | bởi {i.user}")
    await case_add(i.guild.id, thanh_vien.id, i.user.id, "mute", f"{phut} phút — {ly_do}")
    await i.response.send_message(f"🔇 Đã timeout {thanh_vien.mention} `{phut}` phút. Lý do: {ly_do}")


@mod_g.command(name="unmute", description="Gỡ timeout cho thành viên")
@app_commands.checks.has_permissions(moderate_members=True)
async def m_unmute(i: discord.Interaction, thanh_vien: discord.Member):
    await thanh_vien.timeout(None)
    await i.response.send_message(f"🔊 Đã gỡ timeout cho {thanh_vien.mention}.")


@mod_g.command(name="kick", description="Kick thành viên")
@app_commands.checks.has_permissions(kick_members=True)
async def m_kick(i: discord.Interaction, thanh_vien: discord.Member, ly_do: str = "Không có lý do"):
    if not await _mod_guard(i, thanh_vien):
        return
    await thanh_vien.kick(reason=f"{ly_do} | bởi {i.user}")
    await case_add(i.guild.id, thanh_vien.id, i.user.id, "kick", ly_do)
    await i.response.send_message(f"👢 Đã kick {thanh_vien.mention}. Lý do: {ly_do}")


@mod_g.command(name="ban", description="Ban vĩnh viễn thành viên")
@app_commands.checks.has_permissions(ban_members=True)
async def m_ban(i: discord.Interaction, thanh_vien: discord.Member, ly_do: str = "Không có lý do"):
    if not await _mod_guard(i, thanh_vien):
        return
    await thanh_vien.ban(reason=f"{ly_do} | bởi {i.user}")
    await case_add(i.guild.id, thanh_vien.id, i.user.id, "ban", ly_do)
    await i.response.send_message(f"🔨 Đã ban {thanh_vien.mention}. Lý do: {ly_do}")


@mod_g.command(name="unban", description="Gỡ ban bằng User ID")
@app_commands.checks.has_permissions(ban_members=True)
async def m_unban(i: discord.Interaction, user_id: str, ly_do: str = "Gỡ ban bởi quản trị viên"):
    if not user_id.strip().isdigit():
        await i.response.send_message("User ID không hợp lệ!", ephemeral=True)
        return
    try:
        await i.guild.unban(discord.Object(id=int(user_id.strip())), reason=ly_do)
    except discord.NotFound:
        await i.response.send_message("ID này hiện không bị ban.", ephemeral=True)
        return
    await i.response.send_message(f"✅ Đã gỡ ban cho ID `{user_id.strip()}`.")


@mod_g.command(name="nick", description="Đổi biệt danh (nickname) cho thành viên")
@app_commands.checks.has_permissions(manage_nicknames=True)
async def m_nick(i: discord.Interaction, thanh_vien: discord.Member, biet_danh: Optional[str] = None):
    if thanh_vien.id != i.user.id and not await _mod_guard(i, thanh_vien):
        return
    await thanh_vien.edit(nick=biet_danh[:32] if biet_danh else None)
    await i.response.send_message(f"Đã đổi biệt danh của {thanh_vien.mention} thành **{biet_danh[:32]}**." if biet_danh
                                  else f"Đã xóa biệt danh của {thanh_vien.mention}.")


@mod_g.command(name="donchat", description="Xóa nhanh 1-100 tin nhắn gần nhất")
@app_commands.checks.has_permissions(manage_messages=True)
async def m_clean(i: discord.Interaction, so_luong: app_commands.Range[int, 1, 100]):
    if not isinstance(i.channel, discord.TextChannel):
        return
    await i.response.defer(ephemeral=True)
    deleted = await i.channel.purge(limit=so_luong)
    await i.followup.send(f"Đã xóa {len(deleted)} tin nhắn.", ephemeral=True)


@mod_g.command(name="xoatin", description="Xóa tin nhắn gần đây của 1 thành viên trong kênh")
@app_commands.checks.has_permissions(manage_messages=True)
async def m_purge_user(i: discord.Interaction, thanh_vien: discord.Member, so_luong_quet: app_commands.Range[int, 1, 100] = 50):
    if not isinstance(i.channel, discord.TextChannel):
        return
    await i.response.defer(ephemeral=True)
    deleted = await i.channel.purge(limit=so_luong_quet, check=lambda m: m.author.id == thanh_vien.id)
    await i.followup.send(f"Đã xóa **{len(deleted)}** tin nhắn của {thanh_vien.mention}.", ephemeral=True)


@mod_g.command(name="khoa", description="Khóa kênh (chặn @everyone gửi tin)")
@app_commands.checks.has_permissions(manage_channels=True)
async def m_lock(i: discord.Interaction, kenh: Optional[discord.TextChannel] = None):
    target = kenh or i.channel
    ow = target.overwrites_for(i.guild.default_role)
    ow.send_messages = False
    await target.set_permissions(i.guild.default_role, overwrite=ow, reason=f"Khóa kênh bởi {i.user}")
    await i.response.send_message(f"🔒 Đã khóa kênh {target.mention}.")


@mod_g.command(name="mokhoa", description="Mở khóa kênh")
@app_commands.checks.has_permissions(manage_channels=True)
async def m_unlock(i: discord.Interaction, kenh: Optional[discord.TextChannel] = None):
    target = kenh or i.channel
    ow = target.overwrites_for(i.guild.default_role)
    ow.send_messages = None
    await target.set_permissions(i.guild.default_role, overwrite=ow, reason=f"Mở khóa kênh bởi {i.user}")
    await i.response.send_message(f"🔓 Đã mở khóa kênh {target.mention}.")


@mod_g.command(name="slowmode", description="Đặt slowmode (0-21600 giây) cho kênh")
@app_commands.checks.has_permissions(manage_channels=True)
async def m_slow(i: discord.Interaction, giay: app_commands.Range[int, 0, 21600], kenh: Optional[discord.TextChannel] = None):
    target = kenh or i.channel
    await target.edit(slowmode_delay=giay)
    await i.response.send_message(f"🐌 Đã đặt slowmode `{giay}s` cho {target.mention}.")


async def setup_admin(bot):
    for g in (kenh_g, danhmuc_g, role_g, admin_g, mod_g):
        bot.tree.add_command(g)


# ============================================================================
# /cauhinh — CẤU HÌNH BOT & DỰNG SERVER MẪU (chỉ Admin)
# ============================================================================
cauhinh = BossGroup(name="cauhinh", description="[Admin] Cấu hình bot và dựng server mẫu", guild_only=True)

CHANNEL_CHOICES = [
    app_commands.Choice(name="Kênh chào mừng", value="welcome_channel"),
    app_commands.Choice(name="Kênh tiễn biệt", value="goodbye_channel"),
    app_commands.Choice(name="Kênh nhật ký (log)", value="log_channel"),
    app_commands.Choice(name="Kênh nhận đơn tuyển Staff", value="app_channel"),
    app_commands.Choice(name="Kênh xác thực", value="verify_channel"),
]
ROLE_CHOICES = [
    app_commands.Choice(name="Role tự cấp khi vào server", value="auto_role"),
    app_commands.Choice(name="Role cấp sau khi xác thực", value="verify_role"),
    app_commands.Choice(name="Role cấp khi duyệt đơn Staff", value="staff_role"),
]
CLEAR_CHOICES = CHANNEL_CHOICES + ROLE_CHOICES + [
    app_commands.Choice(name="Phòng tạo voice riêng", value="temp_voice_channel"),
    app_commands.Choice(name="Lời chào tùy chỉnh", value="welcome_text"),
    app_commands.Choice(name="Danh mục Ticket", value="ticket_category"),
]


@cauhinh.command(name="xem", description="Xem toàn bộ cấu hình hiện tại của server")
async def c_view(i: discord.Interaction):
    c = await cfg(i.guild.id)
    ch = lambda k: f"<#{c[k]}>" if c[k] else "`Chưa đặt`"  # noqa: E731
    ro = lambda k: f"<@&{c[k]}>" if c[k] else "`Chưa đặt`"  # noqa: E731
    rl = lambda k: ", ".join(f"<@&{x}>" for x in c[k][:12]) or "`Trống`"  # noqa: E731
    e = discord.Embed(title=f"⚙️ CẤU HÌNH — {i.guild.name}", color=discord.Color.blurple())
    e.add_field(name="Chào mừng", value=ch("welcome_channel"), inline=True)
    e.add_field(name="Tiễn biệt", value=ch("goodbye_channel"), inline=True)
    e.add_field(name="Log", value=ch("log_channel"), inline=True)
    e.add_field(name="Nhận đơn Staff", value=ch("app_channel"), inline=True)
    e.add_field(name="Xác thực", value=ch("verify_channel"), inline=True)
    e.add_field(name="Phòng tạo voice riêng", value=ch("temp_voice_channel"), inline=True)
    e.add_field(name="Voice 24/7", value=ch("voice247"), inline=True)
    e.add_field(name="Role tự cấp", value=ro("auto_role"), inline=True)
    e.add_field(name="Role xác thực", value=ro("verify_role"), inline=True)
    e.add_field(name="Role Staff", value=ro("staff_role"), inline=True)
    e.add_field(name="Role xử lý Ticket", value=rl("ticket_roles"), inline=False)
    e.add_field(name="Self-Role", value=rl("self_roles"), inline=False)
    e.add_field(name="Bảo vệ", value="Xem chi tiết bằng `/baove trangthai`", inline=False)
    await i.response.send_message(embed=e, ephemeral=True)


@cauhinh.command(name="kenh", description="Đặt kênh chào mừng / tiễn biệt / log / nhận đơn / xác thực")
@app_commands.describe(loai="Loại kênh cần đặt", kenh="Kênh được chọn")
@app_commands.choices(loai=CHANNEL_CHOICES)
async def c_channel(i: discord.Interaction, loai: app_commands.Choice[str], kenh: discord.TextChannel):
    await set_cfg(i.guild.id, loai.value, kenh.id)
    await i.response.send_message(f"✅ Đã đặt **{loai.name}** = {kenh.mention}", ephemeral=True)


@cauhinh.command(name="role", description="Đặt role tự cấp / role xác thực / role Staff")
@app_commands.describe(loai="Loại role cần đặt", role="Role được chọn")
@app_commands.choices(loai=ROLE_CHOICES)
async def c_role(i: discord.Interaction, loai: app_commands.Choice[str], role: discord.Role):
    block = role_block(i, role)
    if block:
        await i.response.send_message(f"❌ {block}", ephemeral=True)
        return
    await set_cfg(i.guild.id, loai.value, role.id)
    await i.response.send_message(f"✅ Đã đặt **{loai.name}** = {role.mention}", ephemeral=True)


@cauhinh.command(name="xoa", description="Xóa một mục cấu hình về trạng thái chưa đặt")
@app_commands.choices(muc=CLEAR_CHOICES)
async def c_clear(i: discord.Interaction, muc: app_commands.Choice[str]):
    await set_cfg(i.guild.id, muc.value, None)
    await i.response.send_message(f"🧹 Đã xóa cấu hình **{muc.name}**.", ephemeral=True)


@cauhinh.command(name="tempvoice", description="Chọn kênh Voice làm trạm tạo phòng thoại riêng tự động")
async def c_tempvoice(i: discord.Interaction, kenh: discord.VoiceChannel):
    await set_cfg(i.guild.id, "temp_voice_channel", kenh.id)
    await i.response.send_message(f"✅ {kenh.mention} giờ là trạm tạo phòng riêng. Ai vào đó sẽ có phòng riêng!", ephemeral=True)


@cauhinh.command(name="loichao", description="Đặt lời chào thành viên mới ({user} {server} {count}); bỏ trống để reset")
async def c_welcome_text(i: discord.Interaction, noi_dung: Optional[str] = None):
    await set_cfg(i.guild.id, "welcome_text", noi_dung[:1000] if noi_dung else None)
    await i.response.send_message("✅ Đã cập nhật lời chào." if noi_dung else "✅ Đã reset lời chào mặc định.", ephemeral=True)


@cauhinh.command(name="ticket", description="Đặt danh mục và các role được xử lý Ticket")
async def c_ticket(i: discord.Interaction, danh_muc: Optional[discord.CategoryChannel] = None,
                   role_1: Optional[discord.Role] = None, role_2: Optional[discord.Role] = None, role_3: Optional[discord.Role] = None):
    if danh_muc:
        await set_cfg(i.guild.id, "ticket_category", danh_muc.id)
    roles = [r for r in (role_1, role_2, role_3) if r]
    if roles:
        await set_cfg(i.guild.id, "ticket_roles", [r.id for r in roles])
    await i.response.send_message("✅ Đã cập nhật Ticket. Đăng bảng bằng `/cauhinh panel loai:Ticket`.", ephemeral=True)


@cauhinh.command(name="nhanrole", description="Thêm/xóa role vào menu thành viên tự lấy")
@app_commands.choices(hanh_dong=[app_commands.Choice(name="Thêm", value="add"), app_commands.Choice(name="Xóa", value="remove")])
async def c_selfrole(i: discord.Interaction, hanh_dong: app_commands.Choice[str], role: discord.Role):
    c = await cfg(i.guild.id)
    ids = c["self_roles"]
    if hanh_dong.value == "add":
        if is_dangerous(role):
            await i.response.send_message("❌ Role có quyền quản trị không được đưa vào danh sách tự lấy.", ephemeral=True)
            return
        if role.id not in ids:
            ids.append(role.id)
    else:
        ids = [x for x in ids if x != role.id]
    await set_cfg(i.guild.id, "self_roles", ids)
    await i.response.send_message(f"✅ Đã {'thêm' if hanh_dong.value == 'add' else 'xóa'} {role.mention}. Đăng menu bằng `/cauhinh panel`.", ephemeral=True)


@cauhinh.command(name="panel", description="Đăng bảng điều khiển vào kênh hiện tại")
@app_commands.choices(loai=[
    app_commands.Choice(name="Xác thực con người", value="xacthuc"), app_commands.Choice(name="Ticket hỗ trợ", value="ticket"),
    app_commands.Choice(name="Menu nhận role", value="nhanrole"), app_commands.Choice(name="Bảng điểm danh / hồ sơ", value="quick"),
])
async def c_panel(i: discord.Interaction, loai: app_commands.Choice[str]):
    if not isinstance(i.channel, discord.TextChannel):
        return
    c = await cfg(i.guild.id)
    if loai.value == "xacthuc":
        role = i.guild.get_role(c["verify_role"] or 0)
        if not role:
            await i.response.send_message("Hãy đặt role xác thực trước: `/cauhinh role`.", ephemeral=True)
            return
        await set_cfg(i.guild.id, "verify_channel", i.channel.id)
        e = discord.Embed(title=f"🛡️ XÁC THỰC CON NGƯỜI — {i.guild.name}",
                          description=f"Bấm nút bên dưới và giải Captcha để nhận role {role.mention}.", color=discord.Color.green())
        await i.channel.send(embed=e, view=VerifyView())
    elif loai.value == "ticket":
        e = discord.Embed(title="🎫 TRUNG TÂM HỖ TRỢ", description="Bấm nút bên dưới để mở phòng chat riêng với Ban Quản Trị.", color=discord.Color.teal())
        await i.channel.send(embed=e, view=TicketOpenView())
    elif loai.value == "nhanrole":
        mentions = [f"• <@&{r}>" for r in c["self_roles"] if i.guild.get_role(r)]
        e = discord.Embed(title="🎭 NHẬN ROLE", description="Chọn role bạn thích:\n" + ("\n".join(mentions) or "Chưa có role nào."), color=discord.Color.blurple())
        await i.channel.send(embed=e, view=SelfRoleView(c["self_roles"], i.guild))
    else:
        await i.channel.send(embed=discord.Embed(title="BẢNG ĐIỀU KHIỂN NHANH", description="Bấm nút để thao tác.", color=discord.Color.gold()),
                             view=QuickPanelView())
    await i.response.send_message("✅ Đã đăng bảng!", ephemeral=True)


def build_overwrites(guild, member_role, vip_role=None, extra_roles=None, *, view=True, send=True, voice=False):
    po = discord.PermissionOverwrite
    ow = {
        guild.default_role: po(view_channel=False, send_messages=False, connect=False),
        member_role: po(view_channel=view, send_messages=send if view else False, read_message_history=view,
                        connect=voice if view else False, speak=voice if view else False),
    }
    vo = True if voice else None
    for r in ([vip_role] if (vip_role and view) else []) + [x for x in (extra_roles or []) if x]:
        ow[r] = po(view_channel=True, send_messages=True, read_message_history=True, connect=vo, speak=vo)
    if guild.me:
        ow[guild.me] = po(view_channel=True, send_messages=True, read_message_history=True, manage_channels=True,
                          manage_permissions=True, connect=True, move_members=True)
    if guild.owner:
        ow[guild.owner] = po(view_channel=True, send_messages=True, read_message_history=True, manage_channels=True,
                             manage_permissions=True, connect=True, move_members=True)
    for r in guild.roles:
        if r == guild.default_role or r == member_role:
            continue
        p = r.permissions
        if p.administrator or p.manage_guild or p.manage_channels or p.manage_roles:
            ow[r] = po(view_channel=True, send_messages=True, read_message_history=True, manage_channels=True,
                       manage_permissions=True, connect=True, speak=True, move_members=True)
    return ow


@cauhinh.command(name="dungserver", description="Dựng server mẫu: xác thực, chat, voice, ticket, log, khu riêng tư")
@app_commands.describe(role_thanh_vien="Role mở khóa server sau xác thực (bỏ trống = tạo mới)", role_vip="Role VIP (bỏ trống = tạo mới)",
                       role_xem_rieng="Role được xem khu riêng tư", ten_danh_muc_rieng="Tên danh mục riêng tư",
                       co_script="Có khu Script & Tài nguyên", co_riengtu="Có khu riêng tư")
async def c_build(i: discord.Interaction, role_thanh_vien: Optional[discord.Role] = None, role_vip: Optional[discord.Role] = None,
                  role_xem_rieng: Optional[discord.Role] = None, ten_danh_muc_rieng: str = "⭐ KHU RIÊNG TƯ",
                  co_script: bool = True, co_riengtu: bool = True):
    guild = i.guild
    me = guild.me.guild_permissions
    if not me.administrator and not (me.manage_channels and me.manage_roles):
        await i.response.send_message("❌ Bot thiếu quyền **Manage Channels** / **Manage Roles**. Hãy bật Administrator cho Bot.", ephemeral=True)
        return
    bad = [r for r in (role_thanh_vien, role_vip, role_xem_rieng) if r and r >= guild.me.top_role and not r.is_default()]
    if bad:
        await i.response.send_message(f"⚠️ Role {', '.join(r.name for r in bad)} cao hơn/ngang Bot. Kéo role Bot lên trên rồi chạy lại.", ephemeral=True)
        return
    if not await confirm(i, "⚠️ Bot sẽ tạo nhiều danh mục, kênh và role mới. Chỉ nên chạy 1 lần trên server mới. Tiếp tục?"):
        return
    try:
        member_role = role_thanh_vien or await guild.create_role(name="Thành Viên", color=discord.Color.green(), reason="Dựng server")
        vip_role = role_vip or await guild.create_role(name="VIP", color=discord.Color.gold(), reason="Dựng server")
        script_role = await guild.create_role(name="Script Hunter", color=discord.Color.blue(), reason="Dựng server")
        room_role = await guild.create_role(name="Treo Room", color=discord.Color.purple(), reason="Dựng server")

        std = build_overwrites(guild, member_role, vip_role)
        vc_ow = build_overwrites(guild, member_role, vip_role, voice=True)
        ro_ow = build_overwrites(guild, member_role, vip_role, send=False)
        pub_ro = build_overwrites(guild, member_role, vip_role, send=False)
        pub_ro[guild.default_role] = discord.PermissionOverwrite(view_channel=True, send_messages=False, read_message_history=True)
        priv = build_overwrites(guild, member_role, vip_role, [role_xem_rieng, vip_role], view=False, send=False, voice=True)
        staff_only = build_overwrites(guild, member_role, None, [], view=False, send=False)

        cat = await guild.create_category("📌 KHU XÁC THỰC")
        ch_welcome = await guild.create_text_channel("👋│chao-mung", category=cat, overwrites=pub_ro)
        ch_rules = await guild.create_text_channel("📜│luat-le", category=cat, overwrites=pub_ro)
        ch_verify = await guild.create_text_channel("✅│xac-thuc", category=cat, overwrites={
            guild.default_role: discord.PermissionOverwrite(view_channel=True, send_messages=False, read_message_history=True),
            member_role: discord.PermissionOverwrite(view_channel=False),
            vip_role: discord.PermissionOverwrite(view_channel=False),
        })

        cat_chat = await guild.create_category("💬 CỘNG ĐỒNG & CHAT", overwrites=std)
        ch_roles = await guild.create_text_channel("🎭│nhan-role", category=cat_chat, overwrites=ro_ow)
        ch_general = await guild.create_text_channel("💭│chat-tong", category=cat_chat)
        await guild.create_text_channel("🔥│khoe-hang-flex", category=cat_chat)
        await guild.create_text_channel("🤖│lenh-bot", category=cat_chat)

        ch_script = None
        if co_script:
            cat_script = await guild.create_category("📜 KHU SCRIPT & TÀI NGUYÊN", overwrites=std)
            ch_script = await guild.create_text_channel("⚡│share-script", category=cat_script)
            await guild.create_text_channel("🛠️│thao-luan-script", category=cat_script)

        cat_voice = await guild.create_category("🎧 TREO ROOM & VOICE", overwrites=vc_ow)
        await guild.create_voice_channel("💤 Treo Máy / AFK", category=cat_voice)
        vc_hub = await guild.create_voice_channel("➕ Tạo Room Riêng", category=cat_voice)
        await guild.create_voice_channel("🎮 Phòng Chơi Chung", category=cat_voice)

        private_name = ten_danh_muc_rieng.strip()[:90] or "⭐ KHU RIÊNG TƯ"
        if co_riengtu:
            cat_priv = await guild.create_category(private_name, overwrites=priv)
            ch_priv = await guild.create_text_channel("🔒│phong-rieng", category=cat_priv)
            await guild.create_voice_channel("🔒 Room Riêng VIP", category=cat_priv)
            await ch_priv.send(f"🔒 Khu riêng tư dành cho {vip_role.mention}{' & ' + role_xem_rieng.mention if role_xem_rieng else ''} và Admin.")

        cat_staff = await guild.create_category("🎫 HỖ TRỢ & QUẢN TRỊ", overwrites=std)
        ch_ticket = await guild.create_text_channel("📩│gui-ticket", category=cat_staff)
        ch_apply = await guild.create_text_channel("📝│tuyen-staff", category=cat_staff)
        ch_log = await guild.create_text_channel("📋│mod-log", category=cat_staff, overwrites=staff_only)

        for key, val in (("welcome_channel", ch_welcome.id), ("verify_role", member_role.id), ("verify_channel", ch_verify.id),
                         ("self_roles", [script_role.id, room_role.id]), ("temp_voice_channel", vc_hub.id),
                         ("ticket_category", cat_staff.id), ("app_channel", ch_apply.id), ("log_channel", ch_log.id)):
            await set_cfg(guild.id, key, val)
        if ch_script:
            await set_cfg(guild.id, "allowlink_channels", [ch_script.id])

        await ch_rules.send(embed=discord.Embed(title=f"📜 NỘI QUY — {guild.name}", color=discord.Color.gold(), description=(
            "1. Tôn trọng mọi người, không gây war.\n2. Vào **✅│xac-thuc** để xác thực con người và mở full server.\n"
            "3. Chỉ gửi link/code script ở khu Script.\n4. Không spam, không gửi link độc hại.")))
        await ch_verify.send(embed=discord.Embed(title="🛡️ XÁC THỰC CON NGƯỜI", color=discord.Color.green(),
                                                 description=f"Bấm nút bên dưới và giải Captcha để nhận {member_role.mention}."), view=VerifyView())
        await ch_roles.send(embed=discord.Embed(title="🎭 NHẬN ROLE SỞ THÍCH", color=discord.Color.blurple(),
                                                description=f"• {script_role.mention}: thảo luận Script\n• {room_role.mention}: hội treo room & voice"),
                            view=SelfRoleView([script_role.id, room_role.id], guild))
        await ch_ticket.send(embed=discord.Embed(title="🎫 TRUNG TÂM HỖ TRỢ", description="Bấm nút để mở Ticket.", color=discord.Color.teal()),
                             view=TicketOpenView())
        await ch_general.send("🎉 Server đã sẵn sàng! Gõ `/menu` để xem hướng dẫn.")
        await finish(i, f"✅ Đã dựng xong! Xác thực: {ch_verify.mention} • Role thành viên: {member_role.mention} • VIP: {vip_role.mention}")
    except discord.HTTPException as e:
        await finish(i, f"❌ Lỗi khi dựng server: `{e}`")


async def setup_config(bot):
    bot.tree.add_command(cauhinh)


# ============================================================================
# VOICE: PHÒNG RIÊNG TỰ TẠO, VOICE 24/7 TỰ KẾT NỐI LẠI, NHẠC CÓ HÀNG ĐỢI
# ============================================================================
TEMP_PREFIX = "🎧 Room của "
voice_g = app_commands.Group(name="voice", description="Voice: vào/rời phòng, treo 24/7 tự kết nối lại", guild_only=True)
nhac_g = app_commands.Group(name="nhac", description="Nghe nhạc từ YouTube có hàng đợi", guild_only=True)
phong_g = app_commands.Group(name="phong", description="Quản lý phòng voice riêng của bạn", guild_only=True)


def find_ffmpeg() -> str:
    p = shutil.which("ffmpeg")
    if p:
        return p
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return "ffmpeg"


FFMPEG = find_ffmpeg()
FFMPEG_OPTS = {"before_options": "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5", "options": "-vn"}
YTDL_OPTS = {"format": "bestaudio/best", "noplaylist": True, "quiet": True, "no_warnings": True,
             "default_search": "ytsearch", "socket_timeout": 15, "source_address": "0.0.0.0"}
_cookie = os.environ.get("YT_COOKIES_FILE")
if _cookie and os.path.exists(_cookie):
    try:  # Render Secret File chỉ đọc -> sao chép sang /tmp để yt-dlp ghi được
        shutil.copyfile(_cookie, "/tmp/yt_cookies.txt")
        YTDL_OPTS["cookiefile"] = "/tmp/yt_cookies.txt"
    except OSError:
        YTDL_OPTS["cookiefile"] = _cookie
if os.environ.get("YT_PROXY"):
    YTDL_OPTS["proxy"] = os.environ["YT_PROXY"]
if os.environ.get("YT_CLIENTS"):
    YTDL_OPTS["extractor_args"] = {"youtube": {"player_client": [c.strip() for c in os.environ["YT_CLIENTS"].split(",") if c.strip()]}}
ytdl = yt_dlp.YoutubeDL(YTDL_OPTS)


async def resolve_track(query: str) -> dict:
    loop = asyncio.get_running_loop()
    data = await asyncio.wait_for(loop.run_in_executor(None, lambda: ytdl.extract_info(query, download=False)), timeout=40)
    if not data:
        raise RuntimeError("Không lấy được dữ liệu bài nhạc.")
    if data.get("entries"):
        data = data["entries"][0]
    return data


class Player:
    def __init__(self, guild: discord.Guild):
        self.guild = guild
        self.queue: deque = deque()
        self.current = None
        self.loop = False
        self.volume = 0.5
        self.text_channel_id = None

    async def say(self, text: str):
        ch = self.guild.get_channel(self.text_channel_id) if self.text_channel_id else None
        if ch:
            await safe_send(ch, text)

    def _after(self, error):
        if error:
            print(f"[NHẠC] Lỗi phát: {error}")
        asyncio.run_coroutine_threadsafe(self.play_next(), bot.loop)

    async def play_next(self):
        vc = self.guild.voice_client
        if not vc or not vc.is_connected():
            self.current = None
            return
        if self.loop and self.current:
            track = self.current
        elif self.queue:
            track = self.queue.popleft()
        else:
            self.current = None
            return
        self.current = track
        try:
            stream = track["url"] if track.get("direct") else (await resolve_track(track["url"]))["url"]
            src = discord.PCMVolumeTransformer(discord.FFmpegPCMAudio(stream, executable=FFMPEG, **FFMPEG_OPTS), volume=self.volume)
            vc.play(src, after=self._after)
            await self.announce(track)
        except Exception as e:
            self.loop = False
            self.current = None
            await self.say(f"❌ Không phát được **{track['title']}**: `{str(e)[:150]}`")
            await self.play_next()


_players: dict[int, Player] = {}


def get_player(guild: discord.Guild) -> Player:
    if guild.id not in _players:
        _players[guild.id] = Player(guild)
    return _players[guild.id]


async def ensure_voice(i: discord.Interaction):
    """Đảm bảo người dùng ở trong voice và bot đã vào cùng phòng. Trả VoiceClient hoặc None."""
    if not isinstance(i.user, discord.Member) or not i.user.voice or not i.user.voice.channel:
        await i.followup.send("Bạn cần vào một kênh Voice trước!", ephemeral=True) if i.response.is_done() \
            else await i.response.send_message("Bạn cần vào một kênh Voice trước!", ephemeral=True)
        return None
    channel = i.user.voice.channel
    vc = i.guild.voice_client
    if vc is None or not vc.is_connected():
        if vc:
            await vc.disconnect(force=True)
        vc = await channel.connect(self_deaf=True)
    elif vc.channel != channel:
        await vc.move_to(channel)
    return vc


# ----------------------------------------------------------------------------
# /voice
# ----------------------------------------------------------------------------
@voice_g.command(name="vao", description="Cho bot vào kênh voice bạn đang ở")
async def v_join(i: discord.Interaction):
    await i.response.defer(ephemeral=True)
    vc = await ensure_voice(i)
    if vc:
        await i.followup.send(f"✅ Đã vào {vc.channel.mention}.", ephemeral=True)


@voice_g.command(name="roi", description="Cho bot rời voice (tắt cả nhạc)")
async def v_leave(i: discord.Interaction):
    vc = i.guild.voice_client
    if not vc:
        await i.response.send_message("Bot hiện không ở trong Voice Channel.", ephemeral=True)
        return
    p = get_player(i.guild)
    p.queue.clear()
    p.current = None
    await vc.disconnect(force=True)
    await i.response.send_message("👋 Đã rời Voice.")


@voice_g.command(name="treo", description="Treo bot 24/7 trong một kênh voice, tự kết nối lại khi rớt")
@app_commands.describe(kenh="Kênh voice để treo bot")
@app_commands.checks.has_permissions(manage_guild=True)
async def v_hold(i: discord.Interaction, kenh: discord.VoiceChannel):
    await i.response.defer(ephemeral=True)
    await set_cfg(i.guild.id, "voice247", kenh.id)
    try:
        vc = i.guild.voice_client
        if vc and vc.is_connected():
            await vc.move_to(kenh)
        else:
            await kenh.connect(self_deaf=True)
        await i.followup.send(f"✅ Bot sẽ treo 24/7 tại {kenh.mention} và tự kết nối lại nếu bị rớt hoặc sau khi restart.", ephemeral=True)
    except Exception as e:
        await i.followup.send(f"⚠️ Đã lưu cấu hình nhưng chưa vào được lúc này (`{str(e)[:120]}`). Bot sẽ tự thử lại.", ephemeral=True)


@voice_g.command(name="huytreo", description="Tắt chế độ treo 24/7")
@app_commands.checks.has_permissions(manage_guild=True)
async def v_unhold(i: discord.Interaction):
    await set_cfg(i.guild.id, "voice247", None)
    await i.response.send_message("✅ Đã tắt treo 24/7 (bot vẫn ở phòng cho tới khi bạn dùng `/voice roi`).", ephemeral=True)


@voice_g.command(name="trangthai", description="Xem trạng thái kết nối voice của bot")
async def v_status(i: discord.Interaction):
    c = await cfg(i.guild.id)
    vc = i.guild.voice_client
    where = vc.channel.mention if vc and vc.is_connected() else "Chưa kết nối"
    hold = f"<#{c['voice247']}>" if c["voice247"] else "Tắt"
    await i.response.send_message(f"🔊 Đang ở: {where}\n♾️ Treo 24/7: {hold}\n📡 Độ trễ voice: "
                                  f"{round(vc.latency * 1000) if vc and vc.is_connected() else '-'} ms", ephemeral=True)


@tasks.loop(seconds=30)
async def voice_keeper():
    """Tự kết nối lại voice 24/7 cho mọi server đã bật chế độ treo."""
    for guild in list(bot.guilds):
        try:
            c = await cfg(guild.id)
            ch = guild.get_channel(c["voice247"]) if c["voice247"] else None
            if not isinstance(ch, (discord.VoiceChannel, discord.StageChannel)):
                continue
            vc = guild.voice_client
            if vc is None or not vc.is_connected():
                if vc:
                    await vc.disconnect(force=True)
                await ch.connect(timeout=20, self_deaf=True)
                print(f"[VOICE] Đã kết nối lại {guild.name} / {ch.name}")
            elif vc.channel.id != ch.id and not vc.is_playing():
                await vc.move_to(ch)
        except Exception as e:
            print(f"[VOICE] Chưa kết nối lại được {guild.name}: {e}")


@voice_keeper.before_loop
async def _before_keeper():
    await bot.wait_until_ready()


# ----------------------------------------------------------------------------
# /nhac
# ----------------------------------------------------------------------------
@nhac_g.command(name="boqua", description="Bỏ qua bài đang phát")
async def n_skip(i: discord.Interaction):
    vc = i.guild.voice_client
    if not vc or not (vc.is_playing() or vc.is_paused()):
        await i.response.send_message("Không có bài nào đang phát.", ephemeral=True)
        return
    get_player(i.guild).loop = False
    vc.stop()
    await i.response.send_message("⏭️ Đã bỏ qua bài hiện tại.")


@nhac_g.command(name="tamdung", description="Tạm dừng nhạc")
async def n_pause(i: discord.Interaction):
    vc = i.guild.voice_client
    if vc and vc.is_playing():
        vc.pause()
        await i.response.send_message("⏸️ Đã tạm dừng.")
    else:
        await i.response.send_message("Không có bài nào đang phát.", ephemeral=True)


@nhac_g.command(name="tieptuc", description="Tiếp tục phát nhạc")
async def n_resume(i: discord.Interaction):
    vc = i.guild.voice_client
    if vc and vc.is_paused():
        vc.resume()
        await i.response.send_message("▶️ Tiếp tục phát.")
    else:
        await i.response.send_message("Nhạc không ở trạng thái tạm dừng.", ephemeral=True)


@nhac_g.command(name="dung", description="Dừng nhạc và xóa hàng đợi (bot ở lại nếu đang treo 24/7)")
async def n_stop(i: discord.Interaction):
    vc = i.guild.voice_client
    if not vc:
        await i.response.send_message("Bot hiện không ở trong Voice Channel.", ephemeral=True)
        return
    p = get_player(i.guild)
    p.queue.clear()
    p.loop = False
    p.current = None
    if vc.is_playing() or vc.is_paused():
        vc.stop()
    c = await cfg(i.guild.id)
    if c["voice247"]:
        await i.response.send_message("⏹️ Đã dừng nhạc và xóa hàng đợi (bot vẫn treo 24/7).")
    else:
        await vc.disconnect(force=True)
        await i.response.send_message("⏹️ Đã dừng nhạc và rời Voice.")


@nhac_g.command(name="hangdoi", description="Xem hàng đợi nhạc")
async def n_queue(i: discord.Interaction):
    p = get_player(i.guild)
    lines = [f"**Đang phát:** {p.current['title']}" + (" 🔁" if p.loop else "")] if p.current else ["Chưa phát bài nào."]
    for idx, t in enumerate(list(p.queue)[:10], 1):
        lines.append(f"`{idx}.` {t['title']}")
    if len(p.queue) > 10:
        lines.append(f"... và {len(p.queue) - 10} bài nữa")
    await i.response.send_message("\n".join(lines))


@nhac_g.command(name="dangphat", description="Xem bài đang phát")
async def n_now(i: discord.Interaction):
    p = get_player(i.guild)
    await i.response.send_message(f"🎵 **{p.current['title']}**\n{p.current['url']}" if p.current else "Chưa phát bài nào.")


@nhac_g.command(name="lap", description="Bật/tắt lặp lại bài đang phát")
async def n_loop(i: discord.Interaction):
    p = get_player(i.guild)
    p.loop = not p.loop
    await i.response.send_message(f"🔁 Lặp bài: **{'BẬT' if p.loop else 'TẮT'}**")


@nhac_g.command(name="amluong", description="Chỉnh âm lượng nhạc (1-100)")
async def n_volume(i: discord.Interaction, muc: app_commands.Range[int, 1, 100]):
    p = get_player(i.guild)
    p.volume = muc / 100
    vc = i.guild.voice_client
    if vc and vc.source and hasattr(vc.source, "volume"):
        vc.source.volume = p.volume
    await i.response.send_message(f"🔊 Âm lượng: **{muc}%**")


# ----------------------------------------------------------------------------
# PHÒNG RIÊNG TỰ TẠO
# ----------------------------------------------------------------------------
async def on_voice_state_update_voice(member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
    guild = member.guild

    # Nhạc: rời khi chỉ còn bot (trừ khi đang treo 24/7 ở đúng phòng đó)
    vc = guild.voice_client
    if vc and vc.is_connected() and vc.channel and before.channel == vc.channel and all(m.bot for m in vc.channel.members):
        c0 = await cfg(guild.id)
        if c0["voice247"] != vc.channel.id:
            try:
                await vc.disconnect(force=True)
            except discord.HTTPException:
                pass

    c = await cfg(guild.id)
    hub = c["temp_voice_channel"]
    if hub and after.channel and after.channel.id == hub and not member.bot:
        if cooldown_left(member.id, "temproom", 5) == 0:
            ow = {guild.default_role: discord.PermissionOverwrite(connect=True, view_channel=True),
                  member: discord.PermissionOverwrite(manage_channels=True, move_members=True, connect=True)}
            try:
                room = await guild.create_voice_channel(name=f"{TEMP_PREFIX}{member.display_name[:20]}", category=after.channel.category,
                                                        overwrites=ow, reason="Tạo phòng riêng tự động")
                await member.move_to(room)
            except discord.HTTPException:
                pass

    ch = before.channel
    if ch and ch.id != hub and ch.name.startswith(TEMP_PREFIX) and len(ch.members) == 0:
        try:
            await ch.delete(reason="Phòng riêng đã trống")
        except discord.HTTPException:
            pass


async def cleanup_temp_rooms():
    """Xóa các phòng riêng bị bỏ lại trống (ví dụ sau khi bot restart)."""
    for guild in bot.guilds:
        for ch in guild.voice_channels:
            if ch.name.startswith(TEMP_PREFIX) and len(ch.members) == 0:
                try:
                    await ch.delete(reason="Dọn phòng riêng trống")
                except discord.HTTPException:
                    pass


async def my_room(i: discord.Interaction):
    ch = i.user.voice.channel if isinstance(i.user, discord.Member) and i.user.voice else None
    if not ch or not ch.name.startswith(TEMP_PREFIX):
        await i.response.send_message("Bạn cần đang ở trong **phòng riêng** của mình (vào trạm tạo phòng để có phòng).", ephemeral=True)
        return None
    if not (ch.overwrites_for(i.user).manage_channels or is_boss(i)):
        await i.response.send_message("Đây không phải phòng của bạn!", ephemeral=True)
        return None
    return ch


@phong_g.command(name="ten", description="Đổi tên phòng riêng của bạn")
async def p_name(i: discord.Interaction, ten_moi: str):
    ch = await my_room(i)
    if ch:
        await ch.edit(name=f"{TEMP_PREFIX}{ten_moi.strip()[:30]}")
        await i.response.send_message("✅ Đã đổi tên phòng.", ephemeral=True)


@phong_g.command(name="gioihan", description="Giới hạn số người trong phòng (0 = không giới hạn)")
async def p_limit(i: discord.Interaction, so_nguoi: app_commands.Range[int, 0, 99]):
    ch = await my_room(i)
    if ch:
        await ch.edit(user_limit=so_nguoi)
        await i.response.send_message(f"✅ Giới hạn phòng: **{so_nguoi or 'không giới hạn'}**.", ephemeral=True)


@phong_g.command(name="khoa", description="Khóa phòng: người lạ không vào được")
async def p_lock(i: discord.Interaction):
    ch = await my_room(i)
    if ch:
        await ch.set_permissions(i.guild.default_role, connect=False)
        await i.response.send_message("🔒 Đã khóa phòng. Dùng `/phong moi` để mời người vào.", ephemeral=True)


@phong_g.command(name="mo", description="Mở khóa phòng cho mọi người")
async def p_unlock(i: discord.Interaction):
    ch = await my_room(i)
    if ch:
        await ch.set_permissions(i.guild.default_role, connect=True)
        await i.response.send_message("🔓 Đã mở khóa phòng.", ephemeral=True)


@phong_g.command(name="moi", description="Cho phép một người vào phòng đã khóa")
async def p_invite(i: discord.Interaction, thanh_vien: discord.Member):
    ch = await my_room(i)
    if ch:
        await ch.set_permissions(thanh_vien, connect=True, view_channel=True)
        await i.response.send_message(f"✅ Đã mời {thanh_vien.mention} vào phòng.", ephemeral=True)


@phong_g.command(name="duoi", description="Đuổi một người khỏi phòng của bạn")
async def p_kick(i: discord.Interaction, thanh_vien: discord.Member):
    ch = await my_room(i)
    if not ch:
        return
    if thanh_vien.id == i.user.id or thanh_vien.voice is None or thanh_vien.voice.channel != ch:
        await i.response.send_message("Người này không ở trong phòng của bạn.", ephemeral=True)
        return
    await thanh_vien.move_to(None)
    await ch.set_permissions(thanh_vien, connect=False)
    await i.response.send_message(f"👢 Đã đuổi {thanh_vien.mention} khỏi phòng.", ephemeral=True)


async def setup_voice(bot):
    for g in (voice_g, nhac_g, phong_g):
        bot.tree.add_command(g)
    bot.add_listener(on_voice_state_update_voice, "on_voice_state_update")
    voice_keeper.start()


# ============================================================================
# KINH TẾ: /xu và /game
# ============================================================================
xu_g = app_commands.Group(name="xu", description="Xu: điểm danh, làm việc, ví, chuyển Xu, cửa hàng, xếp hạng", guild_only=True)
game_g = app_commands.Group(name="game", description="Mini-game cược Xu: tài xỉu, bầu cua, xì dách, slots...", guild_only=True)

TITLE_SHOP = {
    "vip": ("VIP Member", 5000),
    "script_hunter": ("Thợ Săn Script", 12000),
    "dai_gia": ("Đại Gia Server", 25000),
    "huyen_thoai": ("Huyền Thoại SV", 50000),
}


async def do_daily(uid: int) -> str:
    ok, remaining, xu, streak, reward = await claim_daily(uid)
    if not ok:
        return f"⏳ Bạn đã điểm danh rồi! Quay lại sau **{fmt_wait(remaining)}**."
    return f"✅ Điểm danh ngày **{streak}** liên tiếp: nhận **{reward:,} Xu**! (Ví: {xu:,} Xu)\n*Điểm danh liên tục mỗi ngày để tăng thưởng (tối đa 7 ngày).*"


async def do_loan(uid: int) -> str:
    async with user_lock(uid):
        u = await get_user(uid)
        if u["xu"] >= 200:
            return "Chỉ vay nóng được khi số Xu dưới 200!"
        left = cooldown_left(uid, "loan", 1800)
        if left:
            return f"⏳ Chờ **{left} giây** nữa mới vay nóng tiếp được."
        await add_xu(uid, 500)
    return "💸 Đã nhận **500 Xu** cứu đói!"


def profile_embed(member, u: dict) -> discord.Embed:
    need = u["level"] * 100
    filled = min(10, int(u["xp"] / need * 10)) if need else 0
    e = discord.Embed(title=f"HỒ SƠ: {member.display_name}", color=discord.Color.blue())
    e.set_thumbnail(url=member.display_avatar.url)
    e.add_field(name="Danh hiệu", value=u["title"], inline=False)
    e.add_field(name="Level", value=str(u["level"]), inline=True)
    e.add_field(name="Tài sản", value=f"{u['xu']:,} Xu", inline=True)
    e.add_field(name="Điểm danh liên tiếp", value=f"{u['streak']} ngày", inline=True)
    e.add_field(name="XP", value=f"`{'█' * filled}{'░' * (10 - filled)}` {u['xp']}/{need}", inline=False)
    return e


class QuickPanelView(View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Điểm Danh", style=discord.ButtonStyle.green, custom_id="v15_daily")
    async def daily_btn(self, interaction: discord.Interaction, button: Button):
        await interaction.response.send_message(await do_daily(interaction.user.id), ephemeral=True)

    @discord.ui.button(label="Đi Làm", style=discord.ButtonStyle.primary, custom_id="v16_work")
    async def work_btn(self, interaction: discord.Interaction, button: Button):
        await interaction.response.send_message(await do_work(interaction.user.id), ephemeral=True)

    @discord.ui.button(label="Xem Hồ Sơ", style=discord.ButtonStyle.blurple, custom_id="v15_rank")
    async def rank_btn(self, interaction: discord.Interaction, button: Button):
        await interaction.response.send_message(embed=profile_embed(interaction.user, await get_user(interaction.user.id)), ephemeral=True)

    @discord.ui.button(label="Vay Nóng", style=discord.ButtonStyle.red, custom_id="v15_loan")
    async def loan_btn(self, interaction: discord.Interaction, button: Button):
        await interaction.response.send_message(await do_loan(interaction.user.id), ephemeral=True)


# ----------------------------------------------------------------------------
# /xu
# ----------------------------------------------------------------------------
@xu_g.command(name="diemdanh", description="Điểm danh mỗi 24 giờ — liên tục càng lâu thưởng càng cao")
async def xu_daily(i: discord.Interaction):
    await i.response.send_message(await do_daily(i.user.id))


@xu_g.command(name="lamviec", description="Đi làm kiếm Xu (mỗi 1 giờ)")
async def xu_work(i: discord.Interaction):
    await i.response.send_message(await do_work(i.user.id))


@xu_g.command(name="vi", description="Xem hồ sơ Xu / Level / Danh hiệu")
async def xu_profile(i: discord.Interaction, thanh_vien: Optional[discord.Member] = None):
    t = thanh_vien or i.user
    await i.response.defer()
    e = profile_embed(t, await get_user(t.id))
    if isinstance(t, discord.Member):
        await check_badges(t)
    names = [BADGES[b] for b in await badge_list(t.id) if b in BADGES]
    e.add_field(name="🏅 Huy hiệu", value=" • ".join(names) or "Chưa có huy hiệu nào", inline=False)
    await i.followup.send(embed=e)


@xu_g.command(name="chuyen", description="Chuyển Xu cho người khác")
async def xu_pay(i: discord.Interaction, thanh_vien: discord.Member, so_xu: app_commands.Range[int, 1, 1_000_000_000]):
    if thanh_vien.id == i.user.id or thanh_vien.bot:
        await i.response.send_message("Người nhận không hợp lệ!", ephemeral=True)
        return
    async with user_lock(i.user.id):
        ok = await transfer(i.user.id, thanh_vien.id, so_xu)
    if not ok:
        await i.response.send_message("Không đủ Xu!", ephemeral=True)
        return
    await i.response.send_message(f"💸 Đã chuyển **{so_xu:,} Xu** cho {thanh_vien.mention}.")


@xu_g.command(name="vay", description="Vay nóng 500 Xu khi dưới 200 Xu")
async def xu_loan(i: discord.Interaction):
    await i.response.send_message(await do_loan(i.user.id))


@xu_g.command(name="cuahang", description="Xem cửa hàng danh hiệu đổi bằng Xu")
async def xu_shop(i: discord.Interaction):
    e = discord.Embed(title="🛒 CỬA HÀNG DANH HIỆU", description="Dùng `/xu mua` để mua danh hiệu hiển thị trên hồ sơ.", color=discord.Color.gold())
    for code, (name, price) in TITLE_SHOP.items():
        e.add_field(name=name, value=f"Giá: **{price:,} Xu**", inline=True)
    await i.response.send_message(embed=e)


@xu_g.command(name="mua", description="Mua danh hiệu trong cửa hàng bằng Xu")
@app_commands.choices(goi=[app_commands.Choice(name=f"{n} ({p:,} Xu)", value=k) for k, (n, p) in TITLE_SHOP.items()])
async def xu_buy(i: discord.Interaction, goi: app_commands.Choice[str]):
    name, price = TITLE_SHOP[goi.value]
    async with user_lock(i.user.id):
        u = await get_user(i.user.id)
        if u["xu"] < price:
            await i.response.send_message(f"Bạn cần **{price:,} Xu** để mua danh hiệu **{name}**!", ephemeral=True)
            return
        await add_xu(i.user.id, -price)
        await set_fields(i.user.id, title=name)
    await i.response.send_message(f"🎉 Chúc mừng {i.user.mention} đã sở hữu danh hiệu **{name}**!")


@xu_g.command(name="top", description="Bảng xếp hạng Top 5 trong server")
@app_commands.choices(loai=[app_commands.Choice(name="Đại gia (nhiều Xu)", value="xu"), app_commands.Choice(name="Level cao nhất", value="level")])
async def xu_top(i: discord.Interaction, loai: app_commands.Choice[str]):
    rows = await top_users("xu DESC" if loai.value == "xu" else "level DESC, xp DESC")
    rows = [r for r in rows if i.guild.get_member(r[0])][:5]
    e = discord.Embed(title="🏆 TOP 5 ĐẠI GIA XU" if loai.value == "xu" else "🏆 TOP 5 LEVEL", color=discord.Color.gold())
    if not rows:
        e.description = "Chưa có dữ liệu."
    for idx, (uid, xu, title, lvl, xp) in enumerate(rows, 1):
        val = f"{xu:,} Xu" if loai.value == "xu" else f"Level {lvl} ({xp} XP)"
        e.add_field(name=f"#{idx}: {i.guild.get_member(uid).display_name} [{title}]", value=val, inline=False)
    await i.response.send_message(embed=e)


# ----------------------------------------------------------------------------
# /game (khóa theo người chơi, cập nhật nguyên tử)
# ----------------------------------------------------------------------------
async def run_bet(i: discord.Interaction, bet: int, resolver):
    """resolver() -> (delta, message). delta âm = thua, dương = lãi ròng."""
    uid = i.user.id
    async with user_lock(uid):
        u = await get_user(uid)
        if bet > u["xu"]:
            await i.response.send_message(f"Bạn chỉ có **{u['xu']:,} Xu**, không đủ để cược!", ephemeral=True)
            return
        delta, msg = resolver()
        await add_xu(uid, delta)
        quest_track(uid, "game")
    await i.response.send_message(msg)


BET = app_commands.Range[int, 1, 1_000_000_000]


@game_g.command(name="taixiu", description="Tài Xỉu — bão (3 xúc xắc giống nhau) nhà cái ăn")
@app_commands.choices(lua_chon=[app_commands.Choice(name="Tài (11-18)", value="tai"), app_commands.Choice(name="Xỉu (3-10)", value="xiu")])
async def g_taixiu(i: discord.Interaction, cuoc: BET, lua_chon: app_commands.Choice[str]):
    def resolve():
        dice = [random.randint(1, 6) for _ in range(3)]
        total = sum(dice)
        result = "tai" if total >= 11 else "xiu"
        storm = dice[0] == dice[1] == dice[2]
        head = f"🎲 {dice} (Tổng {total} — **{'BÃO' if storm else result.upper()}**)\n"
        if not storm and lua_chon.value == result:
            return cuoc, head + f"Thắng **+{cuoc:,} Xu**!"
        return -cuoc, head + f"Thua **-{cuoc:,} Xu**."

    await run_bet(i, cuoc, resolve)


@game_g.command(name="daga", description="Đá gà (đỏ / xanh)")
@app_commands.choices(phe=[app_commands.Choice(name="Gà Đỏ", value="do"), app_commands.Choice(name="Gà Xanh", value="xanh")])
async def g_daga(i: discord.Interaction, cuoc: BET, phe: app_commands.Choice[str]):
    def resolve():
        win = random.choice(["do", "xanh"])
        if phe.value == win:
            return cuoc, f"🐓 Gà **{win.upper()}** thắng! Nhận **+{cuoc:,} Xu**."
        return -cuoc, f"🐓 Gà **{win.upper()}** thắng! Mất **-{cuoc:,} Xu**."

    await run_bet(i, cuoc, resolve)


BAUCUA = {"bau": "Bầu", "cua": "Cua", "tom": "Tôm", "ca": "Cá", "ga": "Gà", "nai": "Nai"}


@game_g.command(name="baucua", description="Bầu cua tôm cá")
@app_commands.choices(cua_dat=[app_commands.Choice(name=v, value=k) for k, v in BAUCUA.items()])
async def g_baucua(i: discord.Interaction, cuoc: BET, cua_dat: app_commands.Choice[str]):
    def resolve():
        res = [random.choice(list(BAUCUA)) for _ in range(3)]
        n = res.count(cua_dat.value)
        head = f"🎰 Kết quả: {', '.join(BAUCUA[k] for k in res)}\n"
        if n:
            return cuoc * n, head + f"Trúng {n} ô, nhận **+{cuoc * n:,} Xu**!"
        return -cuoc, head + f"Trượt, mất **-{cuoc:,} Xu**."

    await run_bet(i, cuoc, resolve)


RED_NUMBERS = {1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36}


@game_g.command(name="roulette", description="Roulette: đặt do, den hoặc một số từ 0 đến 36")
async def g_roulette(i: discord.Interaction, cuoc: BET, o_dat: str):
    pick = o_dat.lower().strip()
    is_num = pick.isdigit() and 0 <= int(pick) <= 36
    if pick not in ("do", "den") and not is_num:
        await i.response.send_message("Đặt `do`, `den` hoặc một số từ 0 đến 36!", ephemeral=True)
        return

    def resolve():
        n = random.randint(0, 36)
        color = "xanh" if n == 0 else ("do" if n in RED_NUMBERS else "den")
        head = f"🎡 Ra số {n} ({color.upper()})! "
        if is_num and int(pick) == n:
            return cuoc * 35, head + f"Thắng **+{cuoc * 35:,} Xu**!"
        if pick in ("do", "den") and pick == color:
            return cuoc, head + f"Thắng **+{cuoc:,} Xu**!"
        return -cuoc, head + f"Mất **-{cuoc:,} Xu**."

    await run_bet(i, cuoc, resolve)


@game_g.command(name="slots", description="Quay máy slots (3 giống nhau x10, cặp x1)")
async def g_slots(i: discord.Interaction, cuoc: BET):
    def resolve():
        roll = [random.choice(["🍒", "🍋", "🍊", "🔔", "⭐", "💎", "7️⃣"]) for _ in range(3)]
        head = f"| {roll[0]} | {roll[1]} | {roll[2]} |\n"
        if roll[0] == roll[1] == roll[2]:
            return cuoc * 10, head + f"JACKPOT! Nhận **+{cuoc * 10:,} Xu**!"
        if len(set(roll)) == 2:
            return cuoc, head + f"Trúng cặp! Nhận **+{cuoc:,} Xu**."
        return -cuoc, head + f"Trượt! Mất **-{cuoc:,} Xu**."

    await run_bet(i, cuoc, resolve)


@game_g.command(name="tungxu", description="Tung đồng xu (ngửa / sấp)")
@app_commands.choices(lua_chon=[app_commands.Choice(name="Ngửa", value="ngua"), app_commands.Choice(name="Sấp", value="sap")])
async def g_coin(i: discord.Interaction, cuoc: BET, lua_chon: app_commands.Choice[str]):
    def resolve():
        r = random.choice(["ngua", "sap"])
        if r == lua_chon.value:
            return cuoc, f"🪙 Ra **{r.upper()}** → Thắng **+{cuoc:,} Xu**."
        return -cuoc, f"🪙 Ra **{r.upper()}** → Thua **-{cuoc:,} Xu**."

    await run_bet(i, cuoc, resolve)


RANKS = ["A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K"]
SUITS = ["♠", "♥", "♦", "♣"]


def hand_value(hand) -> int:
    total, aces = 0, 0
    for r, _ in hand:
        if r == "A":
            total += 11
            aces += 1
        elif r in ("J", "Q", "K"):
            total += 10
        else:
            total += int(r)
    while total > 21 and aces:
        total -= 10
        aces -= 1
    return total


def fmt_hand(hand) -> str:
    return " ".join(f"`{r}{s}`" for r, s in hand)


class BlackjackView(View):
    def __init__(self, user_id: int, bet: int, deck: list, player: list, dealer: list):
        super().__init__(timeout=90)
        self.user_id, self.bet, self.deck, self.player, self.dealer = user_id, bet, deck, player, dealer
        self.finished = False
        self.message = None

    def build_embed(self, reveal: bool = False, footer: str = "") -> discord.Embed:
        e = discord.Embed(title=f"🃏 XÌ DÁCH — cược {self.bet:,} Xu", description=footer or None, color=discord.Color.dark_green())
        e.add_field(name="Bài của bạn", value=f"{fmt_hand(self.player)} = **{hand_value(self.player)}**", inline=False)
        if reveal:
            e.add_field(name="Nhà cái", value=f"{fmt_hand(self.dealer)} = **{hand_value(self.dealer)}**", inline=False)
        else:
            r, s = self.dealer[0]
            e.add_field(name="Nhà cái", value=f"`{r}{s}` `??`", inline=False)
        return e

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("Đây không phải ván bài của bạn!", ephemeral=True)
            return False
        return True

    async def settle(self) -> discord.Embed:
        self.finished = True
        while hand_value(self.dealer) < 17:
            self.dealer.append(self.deck.pop())
        p, d = hand_value(self.player), hand_value(self.dealer)
        p_nat, d_nat = len(self.player) == 2 and p == 21, len(self.dealer) == 2 and d == 21
        if p > 21:
            payout, text = 0, f"💥 Quắc! Mất **-{self.bet:,} Xu**."
        elif p_nat and not d_nat:
            payout = int(self.bet * 2.5)
            text = f"🎉 Xì dách! Nhận **+{payout - self.bet:,} Xu**."
        elif d_nat and not p_nat:
            payout, text = 0, f"Nhà cái xì dách! Mất **-{self.bet:,} Xu**."
        elif d > 21 or p > d:
            payout, text = self.bet * 2, f"🎉 Thắng! Nhận **+{self.bet:,} Xu**."
        elif p == d:
            payout, text = self.bet, "Hòa — hoàn lại tiền cược."
        else:
            payout, text = 0, f"Thua! Mất **-{self.bet:,} Xu**."
        if payout:
            await add_xu(self.user_id, payout)
        return self.build_embed(reveal=True, footer=text)

    @discord.ui.button(label="Rút bài", style=discord.ButtonStyle.success)
    async def hit(self, interaction: discord.Interaction, button: Button):
        if self.finished:
            return
        self.player.append(self.deck.pop())
        if hand_value(self.player) >= 21:
            await interaction.response.edit_message(embed=await self.settle(), view=None)
            self.stop()
            return
        await interaction.response.edit_message(embed=self.build_embed())

    @discord.ui.button(label="Dừng", style=discord.ButtonStyle.danger)
    async def stand(self, interaction: discord.Interaction, button: Button):
        if self.finished:
            return
        await interaction.response.edit_message(embed=await self.settle(), view=None)
        self.stop()

    async def on_timeout(self):
        if self.finished:
            return
        embed = await self.settle()
        if self.message:
            try:
                await self.message.edit(embed=embed, view=None)
            except discord.HTTPException:
                pass


@game_g.command(name="blackjack", description="Xì dách 21 điểm (rút bài / dừng)")
async def g_blackjack(i: discord.Interaction, cuoc: BET):
    uid = i.user.id
    async with user_lock(uid):
        u = await get_user(uid)
        if cuoc > u["xu"]:
            await i.response.send_message(f"Bạn chỉ có **{u['xu']:,} Xu**, không đủ để cược!", ephemeral=True)
            return
        await add_xu(uid, -cuoc)  # giữ tiền cược, trả lại khi kết thúc ván
    deck = [(r, s) for r in RANKS for s in SUITS]
    random.shuffle(deck)
    view = BlackjackView(uid, cuoc, deck, [deck.pop(), deck.pop()], [deck.pop(), deck.pop()])
    if hand_value(view.player) == 21:
        await i.response.send_message(embed=await view.settle())
        return
    await i.response.send_message(embed=view.build_embed(), view=view)
    view.message = await i.original_response()


async def setup_economy(bot):
    bot.tree.add_command(xu_g)
    bot.tree.add_command(game_g)
    bot.add_view(QuickPanelView())


# ============================================================================
# CỘNG ĐỒNG & TIỆN ÍCH: /menu /ping /tienich /congdong + XP/AFK
# ============================================================================
tienich_g = app_commands.Group(name="tienich", description="Tiện ích: nhắc nhở, poll, AFK, thông tin...", guild_only=True)
congdong_g = app_commands.Group(name="congdong", description="Cộng đồng: giveaway, cà khịa, góp ý, tuyển staff...", guild_only=True)


@app_commands.command(name="ping", description="Kiểm tra tốc độ phản hồi của bot")
async def ping_cmd(i: discord.Interaction):
    await i.response.send_message(f"🏓 Pong! **{round(i.client.latency * 1000)} ms**")


# ----------------------------------------------------------------------------
# /tienich
# ----------------------------------------------------------------------------
@tienich_g.command(name="nhacnho", description="Đặt nhắc nhở sau số phút (lưu bền, không mất khi bot restart)")
@app_commands.describe(phut="Sau bao nhiêu phút (1-10080)", noi_dung="Nội dung cần nhắc")
async def t_remind(i: discord.Interaction, phut: app_commands.Range[int, 1, 10080], noi_dung: str):
    due = int(time.time()) + phut * 60
    rid = await rem_add(i.user.id, i.channel_id, noi_dung.strip()[:300], due)
    await i.response.send_message(f"⏰ Đã hẹn nhắc bạn <t:{due}:R> (mã `#{rid}`): `{noi_dung.strip()[:300]}`", ephemeral=True)


@tienich_g.command(name="dsnhac", description="Xem các nhắc nhở đang chờ của bạn")
async def t_remind_list(i: discord.Interaction):
    rows = await rem_list(i.user.id)
    if not rows:
        await i.response.send_message("Bạn không có nhắc nhở nào đang chờ.", ephemeral=True)
        return
    await i.response.send_message("\n".join(f"`#{rid}` <t:{due}:R> — {text}" for rid, text, due in rows), ephemeral=True)


@tienich_g.command(name="huynhac", description="Hủy một nhắc nhở theo mã")
async def t_remind_cancel(i: discord.Interaction, ma: int):
    ok = await rem_cancel(i.user.id, ma)
    await i.response.send_message("✅ Đã hủy nhắc nhở." if ok else "Không tìm thấy nhắc nhở này.", ephemeral=True)


@tienich_g.command(name="poll", description="Tạo thăm dò ý kiến nhanh (2 đến 4 lựa chọn)")
async def t_poll(i: discord.Interaction, cau_hoi: str, lua_chon_1: str, lua_chon_2: str,
                 lua_chon_3: Optional[str] = None, lua_chon_4: Optional[str] = None):
    choices = [c.strip() for c in (lua_chon_1, lua_chon_2, lua_chon_3, lua_chon_4) if c and c.strip()]
    emojis = ["1️⃣", "2️⃣", "3️⃣", "4️⃣"]
    e = discord.Embed(title=f"📊 THĂM DÒ: {cau_hoi.strip()[:180]}", description="\n".join(f"{emojis[n]} {o}" for n, o in enumerate(choices)),
                      color=discord.Color.teal())
    e.set_footer(text=f"Tạo bởi {i.user.display_name}")
    await i.response.send_message(embed=e)
    msg = await i.original_response()
    for n in range(len(choices)):
        try:
            await msg.add_reaction(emojis[n])
        except discord.HTTPException:
            pass


@tienich_g.command(name="afk", description="Bật trạng thái AFK — ai tag bạn bot sẽ tự báo lý do")
async def t_afk(i: discord.Interaction, ly_do: str = "Đang treo máy"):
    reason = ly_do.strip()[:120] or "Đang treo máy"
    AFK[i.user.id] = reason
    await set_fields(i.user.id, afk_reason=reason)
    await i.response.send_message(f"💤 Đã bật AFK cho {i.user.mention}: `{reason}`")


@tienich_g.command(name="avatar", description="Xem avatar lớn của người dùng")
async def t_avatar(i: discord.Interaction, nguoi_dung: Optional[discord.User] = None):
    t = nguoi_dung or i.user
    e = discord.Embed(title=f"AVATAR: {t.display_name}", color=discord.Color.blue())
    e.set_image(url=t.display_avatar.url)
    await i.response.send_message(embed=e)


@tienich_g.command(name="thongtin", description="Xem thông tin thành viên")
async def t_userinfo(i: discord.Interaction, thanh_vien: Optional[discord.Member] = None):
    m = thanh_vien or i.user
    roles = [r.mention for r in m.roles[1:]]
    e = discord.Embed(title=f"THÔNG TIN: {m.display_name}", color=discord.Color.green())
    e.set_thumbnail(url=m.display_avatar.url)
    e.add_field(name="User ID", value=str(m.id), inline=True)
    e.add_field(name="Tài khoản tạo", value=f"<t:{int(m.created_at.timestamp())}:D>", inline=True)
    if m.joined_at:
        e.add_field(name="Vào server", value=f"<t:{int(m.joined_at.timestamp())}:D>", inline=True)
    e.add_field(name="Roles", value=", ".join(roles[:10]) or "Không có", inline=False)
    await i.response.send_message(embed=e)


@tienich_g.command(name="server", description="Xem thông tin chi tiết server")
async def t_serverinfo(i: discord.Interaction):
    g = i.guild
    e = discord.Embed(title=f"THÔNG TIN SERVER: {g.name}", color=discord.Color.blurple())
    if g.icon:
        e.set_thumbnail(url=g.icon.url)
    bots = sum(1 for m in g.members if m.bot)
    e.add_field(name="Chủ server", value=f"<@{g.owner_id}>", inline=True)
    e.add_field(name="Thành viên", value=f"{g.member_count} ({max(0, (g.member_count or 0) - bots)} người, {bots} bot)", inline=True)
    e.add_field(name="Kênh Text / Voice", value=f"{len(g.text_channels)} / {len(g.voice_channels)}", inline=True)
    e.add_field(name="Số Role", value=str(len(g.roles)), inline=True)
    e.add_field(name="Ngày tạo", value=f"<t:{int(g.created_at.timestamp())}:D>", inline=True)
    await i.response.send_message(embed=e)


@tienich_g.command(name="roleinfo", description="Xem thông tin một Role")
async def t_roleinfo(i: discord.Interaction, role: discord.Role):
    e = discord.Embed(title=f"ROLE: {role.name}", color=role.color if role.color.value else discord.Color.default())
    e.add_field(name="Role ID", value=str(role.id), inline=True)
    e.add_field(name="Số thành viên", value=str(len(role.members)), inline=True)
    e.add_field(name="Mention được", value="Có" if role.mentionable else "Không", inline=True)
    await i.response.send_message(embed=e)


@tienich_g.command(name="chon", description="Bot chọn ngẫu nhiên 1 trong các lựa chọn (cách nhau bằng dấu phẩy)")
async def t_choose(i: discord.Interaction, cac_lua_chon: str):
    options = [o.strip() for o in cac_lua_chon.split(",") if o.strip()]
    if len(options) < 2:
        await i.response.send_message("Nhập ít nhất 2 lựa chọn, cách nhau bằng dấu phẩy.", ephemeral=True)
        return
    await i.response.send_message(f"🎯 Bot chọn: **{random.choice(options)}**")


@tienich_g.command(name="xucxac", description="Tung xúc xắc")
async def t_dice(i: discord.Interaction, so_mat: app_commands.Range[int, 2, 1000] = 6, so_vien: app_commands.Range[int, 1, 20] = 1):
    rolls = [random.randint(1, so_mat) for _ in range(so_vien)]
    await i.response.send_message(f"🎲 {so_vien}d{so_mat}: {rolls} → tổng **{sum(rolls)}**")


# ----------------------------------------------------------------------------
# /congdong
# ----------------------------------------------------------------------------
@congdong_g.command(name="chui", description="Cà khịa vui một thành viên (có thể tự nhập lời)")
async def cd_chui(i: discord.Interaction, thanh_vien: discord.Member, loi_mang: Optional[str] = None):
    if loi_mang and loi_mang.strip():
        await i.response.send_message(f"🔥 {thanh_vien.mention}, nghe cho rõ đây: **{loi_mang.strip()[:260]}**")
    else:
        await i.response.send_message(f"🔥 {random.choice(FUN_ROASTS).format(target=thanh_vien.mention)}")


@congdong_g.command(name="roast", description="Cà khịa ngẫu nhiên một người")
async def cd_roast(i: discord.Interaction, thanh_vien: discord.Member):
    await i.response.send_message(f"💥 {random.choice(FUN_ROASTS).format(target=thanh_vien.mention)}")


@congdong_g.command(name="giveaway", description="Tạo Giveaway có hẹn giờ, tự bốc thăm khi hết giờ")
@app_commands.describe(phan_thuong="Phần thưởng", phut="Kết thúc sau bao nhiêu phút (0 = host tự bốc thăm)", so_giai="Số người thắng", mo_ta="Mô tả thêm")
async def cd_giveaway(i: discord.Interaction, phan_thuong: str, phut: app_commands.Range[int, 0, 10080] = 60,
                      so_giai: app_commands.Range[int, 1, 20] = 1, mo_ta: str = "Bấm nút bên dưới để tham gia!"):
    prize = phan_thuong.strip()[:120]
    end_ts = int(time.time()) + phut * 60 if phut else 0
    await i.response.send_message(embed=giveaway_embed(prize, mo_ta, i.user.display_name, end_ts, so_giai), view=GiveawayView())
    msg = await i.original_response()
    await ga_create(msg.id, i.guild.id, i.channel_id, prize, i.user.id, end_ts, so_giai)


async def _staff_channel(guild: discord.Guild):
    c = await cfg(guild.id)
    cid = c["log_channel"] or c["app_channel"]
    ch = guild.get_channel(cid) if cid else None
    return ch if isinstance(ch, discord.TextChannel) else None


@congdong_g.command(name="gopy", description="Gửi góp ý cho server tới kênh quản trị")
async def cd_feedback(i: discord.Interaction, noi_dung: str):
    ch = await _staff_channel(i.guild)
    if not ch:
        await i.response.send_message("Server chưa cài kênh nhận góp ý/log.", ephemeral=True)
        return
    e = discord.Embed(title="GÓP Ý TỪ THÀNH VIÊN", description=noi_dung.strip()[:1000], color=discord.Color.teal(), timestamp=discord.utils.utcnow())
    e.set_author(name=f"{i.user} ({i.user.id})", icon_url=i.user.display_avatar.url)
    await safe_send(ch, embed=e)
    await i.response.send_message("Đã gửi góp ý của bạn tới Ban Quản Trị!", ephemeral=True)


@congdong_g.command(name="baocao", description="Báo cáo vi phạm kín tới Ban Quản Trị")
async def cd_report(i: discord.Interaction, doi_tuong: str, ly_do: str):
    ch = await _staff_channel(i.guild)
    if not ch:
        await i.response.send_message("Server chưa cài kênh nhận báo cáo/log.", ephemeral=True)
        return
    e = discord.Embed(title="BÁO CÁO VI PHẠM", color=discord.Color.red(), timestamp=discord.utils.utcnow())
    e.add_field(name="Người báo cáo", value=f"{i.user.mention} (`{i.user.id}`)", inline=False)
    e.add_field(name="Đối tượng / Kênh", value=doi_tuong[:200], inline=False)
    e.add_field(name="Chi tiết", value=ly_do[:800], inline=False)
    await safe_send(ch, embed=e)
    await i.response.send_message("Đã gửi báo cáo kín tới Ban Quản Trị.", ephemeral=True)


@congdong_g.command(name="tuyen", description="Mở form đăng ký tuyển Admin / Staff")
async def cd_apply(i: discord.Interaction):
    await i.response.send_modal(AdminApplyModal())


@congdong_g.command(name="postscript", description="Đăng bài chia sẻ Script có khung đẹp và dễ copy")
async def cd_postscript(i: discord.Interaction):
    await i.response.send_modal(PostScriptModal())


# ----------------------------------------------------------------------------
# XP + AFK (cooldown 30s để chống cày & giảm tải DB)
# ----------------------------------------------------------------------------
_xp_cd: dict[int, float] = {}


async def on_message_xp(message: discord.Message):
    if message.author.bot or not message.guild:
        return
    uid = message.author.id
    if uid in AFK:
        AFK.pop(uid, None)
        await set_fields(uid, afk_reason=None)
        await safe_send(message.channel, f"👋 Chào mừng {message.author.mention} đã quay lại (đã tắt AFK).", delete_after=5)
    for m in message.mentions:
        reason = AFK.get(m.id)
        if reason and m.id != uid and not m.bot:
            await safe_send(message.channel, f"💤 {m.display_name} hiện đang AFK: `{reason}`", delete_after=6)

    now = time.monotonic()
    if now - _xp_cd.get(uid, 0) < 30:
        return
    _xp_cd[uid] = now
    if isinstance(message.author, discord.Member):
        await grant_xp(message.author, random.randint(15, 30), message.channel)


async def setup_community(bot):
    AFK.update(await run(load_afk_sync))
    for cmd in (menu_cmd, ping_cmd, tienich_g, congdong_g):
        bot.tree.add_command(cmd)
    bot.add_listener(on_message_xp, "on_message")


# ============================================================================
# NÂNG CẤP V2: THỐNG KÊ • VOICE XP • ROLE THEO LEVEL • KHÔI PHỤC CẤU TRÚC • AN NINH • STARBOARD
#              INVITE TRACKER • TỰ TRẢ LỜI • LỊCH ĐĂNG • TEMPBAN • NGÂN HÀNG • ĐIỀU HÀNH ĐA SERVER
# ============================================================================
SCAM_RE = re.compile(r"free\s*nitro|nitro\s*(gift|free)|steam\s*gift|claim\s*(your\s*)?(gift|nitro|reward)|airdrop|dlscord|disc0rd|discorcl|steamcomrnunity|steamcommunlty", re.I)

thongke_g = app_commands.Group(name="thongke", description="Thống kê hoạt động server: tin nhắn, voice, tăng trưởng", guild_only=True)
tudong_g = app_commands.Group(name="tudong", description="Tự động trả lời theo từ khóa", guild_only=True)


class OwnerGroup(app_commands.Group):
    """Nhóm lệnh chỉ CHỦ BOT (người sở hữu ứng dụng Discord) dùng được."""

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if await interaction.client.is_owner(interaction.user):
            return True
        try:
            await interaction.response.send_message(roast_line(interaction.user))
        except discord.HTTPException:
            pass
        raise AdminOnly()


chu_g = OwnerGroup(name="chu", description="[Chủ bot] Điều hành tất cả server bot đang quản lý")


# ----------------------------------------------------------------------------
# XP / LEVEL / ROLE THEO LEVEL
# ----------------------------------------------------------------------------
def parse_level_roles(text: str) -> dict:
    out = {}
    for part in (text or "").split(","):
        if ":" in part:
            a, b = part.split(":", 1)
            if a.strip().isdigit() and b.strip().isdigit():
                out[int(a)] = int(b)
    return out


async def grant_xp(member: discord.Member, amount: int, channel=None):
    u = await get_user(member.id)
    xp, level, leveled = u["xp"] + amount, u["level"], False
    while xp >= level * 100:
        xp -= level * 100
        level += 1
        leveled = True
    await set_fields(member.id, xp=xp, level=level)
    if not leveled:
        return
    bot.spawn(check_badges(member, channel))
    bonus = 100 * level
    await add_xu(member.id, bonus)
    c = await cfg(member.guild.id)
    gained = []
    for lvl, rid in sorted(parse_level_roles(c["level_roles"]).items()):
        role = member.guild.get_role(rid)
        if (role and lvl <= level and role not in member.roles and not role.managed
                and role < member.guild.me.top_role and not is_dangerous(role)):
            try:
                await member.add_roles(role, reason=f"Đạt level {lvl}")
                gained.append(role.mention)
            except discord.HTTPException:
                pass
    if channel:
        extra = f"\n🎖️ Nhận role: {', '.join(gained)}" if gained else ""
        await safe_send(channel, f"🎉 Chúc mừng {member.mention} đã lên **Level {level}**! Thưởng **{bonus:,} Xu**.{extra}")


@cauhinh.command(name="phanthuong", description="Tự cấp role khi thành viên đạt level nhất định")
@app_commands.describe(hanh_dong="Thêm hoặc xóa mốc thưởng", level="Level cần đạt (2-200)", role="Role thưởng (khi thêm)")
@app_commands.choices(hanh_dong=[app_commands.Choice(name="Thêm / sửa mốc", value="add"), app_commands.Choice(name="Xóa mốc", value="remove"),
                                 app_commands.Choice(name="Xem các mốc", value="list")])
async def c_levelrole(i: discord.Interaction, hanh_dong: app_commands.Choice[str], level: Optional[app_commands.Range[int, 2, 200]] = None,
                      role: Optional[discord.Role] = None):
    c = await cfg(i.guild.id)
    mp = parse_level_roles(c["level_roles"])
    if hanh_dong.value in ("add", "remove") and level is None:
        await i.response.send_message("Hãy nhập level.", ephemeral=True)
        return
    if hanh_dong.value == "add":
        if not role:
            await i.response.send_message("Hãy chọn role thưởng.", ephemeral=True)
            return
        block = role_block(i, role)
        if block or is_dangerous(role):
            await i.response.send_message(f"❌ {block or 'Role có quyền quản trị không được dùng làm phần thưởng.'}", ephemeral=True)
            return
        mp[level] = role.id
    elif hanh_dong.value == "remove":
        mp.pop(level, None)
    if hanh_dong.value != "list":
        await set_cfg(i.guild.id, "level_roles", ",".join(f"{k}:{v}" for k, v in sorted(mp.items())) or None)
    lines = [f"• Level **{k}** → <@&{v}>" for k, v in sorted(mp.items())] or ["Chưa có mốc nào."]
    await i.response.send_message("🎖️ **Role thưởng theo level:**\n" + "\n".join(lines), ephemeral=True)


# ----------------------------------------------------------------------------
# THEO DÕI HOẠT ĐỘNG + VOICE XP
# ----------------------------------------------------------------------------
async def on_message_activity(message: discord.Message):
    if message.author.bot or not message.guild:
        return
    track_message(message.guild.id, message.author.id)
    quest_track(message.author.id, "chat")


async def on_member_join_stats(member: discord.Member):
    if not member.bot:
        track_member(member.guild.id, True)


async def on_member_remove_stats(member: discord.Member):
    if not member.bot:
        track_member(member.guild.id, False)


_voice_acc: dict = defaultdict(int)


@tasks.loop(minutes=1)
async def voice_tracker():
    """Mỗi phút ở voice (có ≥2 người, không tự tắt loa) được tính giờ; mỗi 5 phút nhận 50 Xu + 25 XP."""
    for guild in list(bot.guilds):
        afk_id = guild.afk_channel.id if guild.afk_channel else None
        for ch in guild.voice_channels:
            if ch.id == afk_id:
                continue
            humans = [m for m in ch.members if not m.bot]
            if len(humans) < 2:
                continue
            for m in humans:
                if m.voice and m.voice.self_deaf:
                    continue
                track_voice(guild.id, m.id)
                quest_track(m.id, "voice")
                _voice_acc[m.id] += 1
                if _voice_acc[m.id] >= 5:
                    _voice_acc[m.id] = 0
                    await add_xu(m.id, 50)
                    await grant_xp(m, 25)


@voice_tracker.before_loop
async def _before_voice_tracker():
    await bot.wait_until_ready()


# ----------------------------------------------------------------------------
# /thongke
# ----------------------------------------------------------------------------
def bar(value: int, top: int, width: int = 14) -> str:
    return "█" * (round(value / top * width) if top else 0) or "▏"


@thongke_g.command(name="tongquan", description="Tổng quan server hôm nay và 7 ngày qua")
async def st_overview(i: discord.Interaction):
    await i.response.defer()
    await flush_activity()
    g = i.guild
    days = await day_stats(g.id, 7)
    bots = sum(1 for m in g.members if m.bot)
    top = [r for r in await act_top(g.id, "messages", 20) if g.get_member(r[0])][:3]
    e = discord.Embed(title=f"📊 TỔNG QUAN — {g.name}", color=discord.Color.blurple(), timestamp=discord.utils.utcnow())
    if g.icon:
        e.set_thumbnail(url=g.icon.url)
    e.add_field(name="👥 Thành viên", value=f"{max(0, (g.member_count or 0) - bots):,} người • {bots} bot", inline=True)
    e.add_field(name="💬 Tin nhắn hôm nay", value=f"{days[-1][1]:,}", inline=True)
    e.add_field(name="📈 Hôm nay vào / rời", value=f"+{days[-1][2]} / -{days[-1][3]}", inline=True)
    e.add_field(name="🗓️ 7 ngày qua", value=f"{sum(d[1] for d in days):,} tin nhắn • +{sum(d[2] for d in days)} vào • -{sum(d[3] for d in days)} rời", inline=False)
    medals = ["🥇", "🥈", "🥉"]
    e.add_field(name="🔥 Top chat", value="\n".join(f"{medals[n]} <@{u}> — {c:,} tin" for n, (u, c) in enumerate(top)) or "Chưa có dữ liệu", inline=False)
    await i.followup.send(embed=e)


@thongke_g.command(name="bieudo", description="Biểu đồ tin nhắn và tăng trưởng thành viên 7 ngày")
async def st_chart(i: discord.Interaction):
    await i.response.defer()
    await flush_activity()
    days = await day_stats(i.guild.id, 7)
    top_msg = max((d[1] for d in days), default=0) or 1
    msg_lines = [f"{d[0][5:]} {bar(d[1], top_msg)} {d[1]:,}" for d in days]
    net = [d[2] - d[3] for d in days]
    top_net = max((abs(x) for x in net), default=0) or 1
    net_lines = [f"{d[0][5:]} {'+' if n >= 0 else '-'}{bar(abs(n), top_net, 10)} {n:+d}" for d, n in zip(days, net)]
    e = discord.Embed(title=f"📈 BIỂU ĐỒ 7 NGÀY — {i.guild.name}", color=discord.Color.green())
    e.add_field(name="💬 Tin nhắn mỗi ngày", value="```\n" + "\n".join(msg_lines) + "\n```", inline=False)
    e.add_field(name="👥 Tăng trưởng thành viên (vào − rời)", value="```\n" + "\n".join(net_lines) + "\n```", inline=False)
    await i.followup.send(embed=e)


@thongke_g.command(name="bxh", description="Bảng xếp hạng thành viên năng nổ nhất (chat hoặc voice)")
@app_commands.choices(loai=[app_commands.Choice(name="Chat nhiều nhất", value="messages"), app_commands.Choice(name="Treo voice nhiều nhất", value="voice_min")])
async def st_top(i: discord.Interaction, loai: app_commands.Choice[str]):
    await i.response.defer()
    await flush_activity()
    rows = [r for r in await act_top(i.guild.id, loai.value, 60) if i.guild.get_member(r[0])][:10]
    if not rows:
        await i.followup.send("Chưa có dữ liệu hoạt động.")
        return
    lines = []
    for n, (uid, v) in enumerate(rows, 1):
        val = f"{v:,} tin nhắn" if loai.value == "messages" else f"{v // 60}h {v % 60}p"
        lines.append(f"`{n:>2}.` <@{uid}> — **{val}**")
    await i.followup.send(embed=discord.Embed(title=f"🏆 TOP 10 — {loai.name}", description="\n".join(lines), color=discord.Color.gold()))


@thongke_g.command(name="cuatoi", description="Xem thống kê hoạt động của bạn (hoặc người khác)")
async def st_me(i: discord.Interaction, thanh_vien: Optional[discord.Member] = None):
    await flush_activity()
    m = thanh_vien or i.user
    msgs, vmin = await act_user(i.guild.id, m.id)
    invited = await inv_count(i.guild.id, m.id)
    u = await get_user(m.id)
    e = discord.Embed(title=f"📌 HOẠT ĐỘNG — {m.display_name}", color=discord.Color.teal())
    e.set_thumbnail(url=m.display_avatar.url)
    e.add_field(name="💬 Tin nhắn", value=f"{msgs:,}", inline=True)
    e.add_field(name="🎧 Thời gian voice", value=f"{vmin // 60}h {vmin % 60}p", inline=True)
    e.add_field(name="📨 Đã mời", value=f"{invited} người", inline=True)
    e.add_field(name="⭐ Level", value=str(u["level"]), inline=True)
    await i.response.send_message(embed=e)


# ----------------------------------------------------------------------------
# KÊNH THỐNG KÊ TỰ CẬP NHẬT
# ----------------------------------------------------------------------------
async def update_stat_channels(guild: discord.Guild):
    c = await cfg(guild.id)
    if len(c["stat_channels"]) < 3:
        return
    await flush_activity()
    bots = sum(1 for m in guild.members if m.bot)
    today = (await day_stats(guild.id, 1))[-1][1]
    names = [f"👥 Thành viên: {max(0, (guild.member_count or 0) - bots):,}", f"🤖 Bot: {bots}", f"💬 Tin hôm nay: {today:,}"]
    for cid, name in zip(c["stat_channels"], names):
        ch = guild.get_channel(cid)
        if ch and ch.name != name:
            try:
                await ch.edit(name=name, reason="Cập nhật thống kê tự động")
            except discord.HTTPException:
                pass


@tasks.loop(minutes=10)
async def stats_loop():
    for guild in list(bot.guilds):
        try:
            await update_stat_channels(guild)
        except Exception as e:
            print(f"[THỐNG KÊ] {guild.name}: {e}")


@stats_loop.before_loop
async def _before_stats():
    await bot.wait_until_ready()


@cauhinh.command(name="thongkekenh", description="Tạo 3 kênh voice thống kê tự cập nhật (thành viên, bot, tin hôm nay)")
async def c_statchannels(i: discord.Interaction):
    await i.response.defer(ephemeral=True)
    g = i.guild
    ow = {g.default_role: discord.PermissionOverwrite(view_channel=True, connect=False), g.me: discord.PermissionOverwrite(view_channel=True, connect=True, manage_channels=True)}
    cat = await g.create_category("📊 THỐNG KÊ SERVER", overwrites=ow, reason="Kênh thống kê")
    await cat.edit(position=0)
    ids = []
    for name in ("👥 Thành viên: ...", "🤖 Bot: ...", "💬 Tin hôm nay: ..."):
        ids.append((await g.create_voice_channel(name, category=cat, overwrites=ow, reason="Kênh thống kê")).id)
    await set_cfg(g.id, "stat_channels", ids)
    await update_stat_channels(g)
    await i.followup.send("✅ Đã tạo kênh thống kê. Chúng tự cập nhật mỗi 10 phút.", ephemeral=True)


# ----------------------------------------------------------------------------
# STARBOARD
# ----------------------------------------------------------------------------
_star_lock = asyncio.Lock()


async def on_raw_reaction_add_star(payload: discord.RawReactionActionEvent):
    if not payload.guild_id or str(payload.emoji) != "⭐":
        return
    c = await cfg(payload.guild_id)
    if not c["starboard_channel"] or payload.channel_id == c["starboard_channel"]:
        return
    guild = bot.get_guild(payload.guild_id)
    ch = guild.get_channel_or_thread(payload.channel_id) if guild else None
    sb = guild.get_channel(c["starboard_channel"]) if guild else None
    if not ch or not isinstance(sb, discord.TextChannel):
        return
    async with _star_lock:
        try:
            msg = await ch.fetch_message(payload.message_id)
        except discord.HTTPException:
            return
        if msg.author.bot:
            return
        star = discord.utils.get(msg.reactions, emoji="⭐")
        count = star.count if star else 0
        if star:
            async for u in star.users(limit=100):
                if u.id == msg.author.id:
                    count -= 1
                    break
        if count < c["star_threshold"]:
            return
        text = f"⭐ **{count}** • {ch.mention}"
        post_id = await star_get(msg.id)
        if post_id:
            try:
                post = await sb.fetch_message(post_id)
                await post.edit(content=text)
            except discord.HTTPException:
                pass
            return
        e = discord.Embed(description=msg.content[:2000] or "[Tin nhắn không có chữ]", color=discord.Color.gold(), timestamp=msg.created_at)
        e.set_author(name=msg.author.display_name, icon_url=msg.author.display_avatar.url)
        e.add_field(name="Nguồn", value=f"[Nhảy tới tin nhắn]({msg.jump_url})", inline=False)
        img = next((a.url for a in msg.attachments if (a.content_type or "").startswith("image")), None)
        if img:
            e.set_image(url=img)
        post = await safe_send(sb, text, embed=e)
        if post:
            await star_set(msg.id, guild.id, post.id)


@cauhinh.command(name="starboard", description="Đặt kênh Starboard: tin nhắn đủ ⭐ sẽ được vinh danh")
@app_commands.describe(kenh="Kênh Starboard (bỏ trống để tắt)", nguong="Số ⭐ tối thiểu (2-20)")
async def c_starboard(i: discord.Interaction, kenh: Optional[discord.TextChannel] = None, nguong: app_commands.Range[int, 2, 20] = 3):
    await set_cfg(i.guild.id, "starboard_channel", kenh.id if kenh else None)
    await set_cfg(i.guild.id, "star_threshold", nguong)
    await i.response.send_message(f"⭐ Starboard: {kenh.mention} (cần **{nguong}** ⭐)" if kenh else "Đã tắt Starboard.", ephemeral=True)


# ----------------------------------------------------------------------------
# THEO DÕI LỜI MỜI (ai mời ai)
# ----------------------------------------------------------------------------
_invites: dict = {}
_inv_ready = False


async def cache_invites(guild: discord.Guild):
    if not guild.me or not guild.me.guild_permissions.manage_guild:
        return
    try:
        _invites[guild.id] = {inv.code: inv.uses or 0 for inv in await guild.invites()}
    except discord.HTTPException:
        pass


async def on_ready_invites():
    global _inv_ready
    if _inv_ready:
        return
    _inv_ready = True
    for g in bot.guilds:
        await cache_invites(g)


async def on_invite_create_cache(invite: discord.Invite):
    if invite.guild:
        _invites.setdefault(invite.guild.id, {})[invite.code] = invite.uses or 0


async def on_invite_delete_cache(invite: discord.Invite):
    if invite.guild:
        _invites.get(invite.guild.id, {}).pop(invite.code, None)


async def on_guild_join_cache(guild: discord.Guild):
    await cache_invites(guild)


@tienich_g.command(name="loimoi", description="Xem số người đã mời vào server của bạn (hoặc người khác)")
async def t_invites(i: discord.Interaction, thanh_vien: Optional[discord.Member] = None):
    m = thanh_vien or i.user
    n = await inv_count(i.guild.id, m.id)
    rows = await inv_recent(i.guild.id, m.id)
    lines = [f"• <@{uid}> — <t:{ts}:R>" for uid, ts in rows]
    await i.response.send_message(f"📨 {m.mention} đã mời **{n}** người.\n" + ("\n".join(lines) if lines else "*Chưa có ai (hoặc bot chưa có quyền Manage Server để theo dõi).*"))


# ----------------------------------------------------------------------------
# TỰ ĐỘNG TRẢ LỜI
# ----------------------------------------------------------------------------
_ar_cache: dict = {}


async def ar_rules(gid: int) -> list:
    if gid not in _ar_cache:
        _ar_cache[gid] = await ar_list(gid)
    return _ar_cache[gid]


async def on_message_autoreply(message: discord.Message):
    if message.author.bot or not message.guild or not message.content:
        return
    rules = await ar_rules(message.guild.id)
    if not rules:
        return
    text = message.content.lower().strip()
    for rid, word, reply, exact in rules:
        if (text == word) if exact else (word in text):
            if cooldown_left(message.channel.id, f"ar{rid}", 8):
                return
            await safe_send(message.channel, reply.replace("{user}", message.author.mention)[:1900],
                            allowed_mentions=discord.AllowedMentions(users=True))
            return


@tudong_g.command(name="them", description="Thêm luật tự trả lời: khi có từ khóa, bot sẽ phản hồi ({user} = người nhắn)")
@app_commands.describe(tu_khoa="Từ khóa kích hoạt", tra_loi="Nội dung bot trả lời", chinh_xac="Chỉ trả lời khi tin nhắn đúng y hệt từ khóa")
@app_commands.checks.has_permissions(manage_guild=True)
async def td_add(i: discord.Interaction, tu_khoa: str, tra_loi: str, chinh_xac: bool = False):
    if len(await ar_rules(i.guild.id)) >= 50:
        await i.response.send_message("Mỗi server tối đa 50 luật tự trả lời.", ephemeral=True)
        return
    rid = await ar_add(i.guild.id, tu_khoa.strip().lower()[:100], tra_loi.strip()[:1500], chinh_xac)
    _ar_cache.pop(i.guild.id, None)
    await i.response.send_message(f"✅ Đã thêm luật `#{rid}`: `{tu_khoa.strip()[:100]}` → {tra_loi.strip()[:200]}", ephemeral=True)


@tudong_g.command(name="xoa", description="Xóa một luật tự trả lời theo mã")
@app_commands.checks.has_permissions(manage_guild=True)
async def td_del(i: discord.Interaction, ma: int):
    ok = await ar_del(i.guild.id, ma)
    _ar_cache.pop(i.guild.id, None)
    await i.response.send_message("✅ Đã xóa luật." if ok else "Không tìm thấy mã này.", ephemeral=True)


@tudong_g.command(name="ds", description="Xem danh sách luật tự trả lời")
async def td_list(i: discord.Interaction):
    rules = await ar_rules(i.guild.id)
    if not rules:
        await i.response.send_message("Server chưa có luật tự trả lời nào.", ephemeral=True)
        return
    lines = [f"`#{rid}` {'[đúng y hệt] ' if ex else ''}`{w}` → {r[:80]}" for rid, w, r, ex in rules]
    await i.response.send_message("\n".join(lines)[:1990], ephemeral=True)


# ----------------------------------------------------------------------------
# LỊCH ĐĂNG THÔNG BÁO + TEMPBAN + HỒ SƠ VI PHẠM
# ----------------------------------------------------------------------------
@admin_g.command(name="lichdang_them", description="Hẹn giờ tự đăng thông báo vào kênh (có thể lặp lại)")
@app_commands.describe(kenh="Kênh đăng", noi_dung="Nội dung thông báo", sau_phut="Đăng sau bao nhiêu phút (1-43200)",
                       lap_lai_phut="Lặp lại mỗi bao nhiêu phút (0 = chỉ 1 lần, tối thiểu 5)")
async def a_sch_add(i: discord.Interaction, kenh: discord.TextChannel, noi_dung: str, sau_phut: app_commands.Range[int, 1, 43200],
                    lap_lai_phut: app_commands.Range[int, 0, 43200] = 0):
    if 0 < lap_lai_phut < 5:
        await i.response.send_message("Chu kỳ lặp tối thiểu là 5 phút.", ephemeral=True)
        return
    due = int(time.time()) + sau_phut * 60
    sid = await sch_add(i.guild.id, kenh.id, noi_dung[:1800], due, lap_lai_phut * 60)
    await i.response.send_message(f"🗓️ Đã hẹn `#{sid}`: đăng vào {kenh.mention} <t:{due}:R>" + (f", lặp mỗi {lap_lai_phut} phút." if lap_lai_phut else "."), ephemeral=True)


@admin_g.command(name="lichdang_ds", description="Xem các lịch đăng thông báo đang chờ")
async def a_sch_list(i: discord.Interaction):
    rows = await sch_list(i.guild.id)
    if not rows:
        await i.response.send_message("Không có lịch đăng nào đang chờ.", ephemeral=True)
        return
    await i.response.send_message("\n".join(f"`#{sid}` <#{cid}> <t:{ts}:R>{' 🔁' + str(iv // 60) + 'p' if iv else ''} — {t[:60]}" for sid, cid, t, ts, iv in rows), ephemeral=True)


@admin_g.command(name="lichdang_xoa", description="Hủy một lịch đăng theo mã")
async def a_sch_del(i: discord.Interaction, ma: int):
    ok = await sch_del(i.guild.id, ma)
    await i.response.send_message("✅ Đã hủy lịch." if ok else "Không tìm thấy mã này.", ephemeral=True)


@mod_g.command(name="tamban", description="Ban tạm thời, tự động gỡ ban khi hết giờ")
@app_commands.describe(gio="Số giờ bị ban (1-720)")
@app_commands.checks.has_permissions(ban_members=True)
async def m_tempban(i: discord.Interaction, thanh_vien: discord.Member, gio: app_commands.Range[int, 1, 720], ly_do: str = "Không có lý do"):
    if not await _mod_guard(i, thanh_vien):
        return
    await thanh_vien.ban(reason=f"[Tempban {gio}h] {ly_do} | bởi {i.user}")
    await tb_add(i.guild.id, thanh_vien.id, int(time.time()) + gio * 3600)
    await case_add(i.guild.id, thanh_vien.id, i.user.id, "tempban", f"{gio} giờ — {ly_do}")
    await i.response.send_message(f"⏳ Đã ban {thanh_vien.mention} trong **{gio} giờ** (tự gỡ ban sau đó). Lý do: {ly_do}")


@mod_g.command(name="hoso", description="Hồ sơ vi phạm: cảnh cáo, mute, kick, ban của thành viên")
@app_commands.checks.has_permissions(moderate_members=True)
async def m_record(i: discord.Interaction, thanh_vien: discord.Member):
    cases = await case_list(i.guild.id, thanh_vien.id, 8)
    warns = await warn_count(i.guild.id, thanh_vien.id)
    inviter = await inv_who(i.guild.id, thanh_vien.id)
    e = discord.Embed(title=f"🗂️ HỒ SƠ — {thanh_vien.display_name}", color=discord.Color.orange())
    e.set_thumbnail(url=thanh_vien.display_avatar.url)
    e.add_field(name="Tài khoản tạo", value=f"<t:{int(thanh_vien.created_at.timestamp())}:R>", inline=True)
    e.add_field(name="Vào server", value=f"<t:{int(thanh_vien.joined_at.timestamp())}:R>" if thanh_vien.joined_at else "?", inline=True)
    e.add_field(name="Được mời bởi", value=f"<@{inviter}>" if inviter else "Không rõ", inline=True)
    e.add_field(name="Cảnh cáo hiện có", value=f"{warns}/3", inline=True)
    e.add_field(name="Lịch sử xử lý", value="\n".join(f"`#{cid}` <t:{ts}:d> **{a}** — {r} (bởi <@{m}>)" for cid, m, a, r, ts in cases) or "Sạch sẽ ✨", inline=False)
    await i.response.send_message(embed=e)


async def run_scheduled_jobs(b, now: int):
    for sid, gid, cid, text, interval in await sch_due(now):
        ch = b.get_channel(cid)
        if ch:
            await safe_send(ch, text, allowed_mentions=discord.AllowedMentions(roles=True, users=True))
        await sch_advance(sid, now + interval if interval else None)
    for tid, gid, uid in await tb_due(now):
        await tb_done(tid)
        guild = b.get_guild(gid)
        if guild:
            try:
                await guild.unban(discord.Object(id=uid), reason="Hết hạn tempban")
                await log(guild, "Tempban hết hạn", f"Đã gỡ ban cho <@{uid}> (`{uid}`).", discord.Color.green())
            except discord.HTTPException:
                pass


_maint_ticks = 0


async def maybe_flush():
    global _maint_ticks
    _maint_ticks += 1
    if _maint_ticks % 4 == 0:
        await flush_activity()
        await flush_usage()
        await flush_quests()


# ----------------------------------------------------------------------------
# NGÂN HÀNG
# ----------------------------------------------------------------------------
@xu_g.command(name="nganhang", description="Gửi/rút Xu ngân hàng — lãi 2%/ngày (dồn tối đa 7 ngày)")
@app_commands.choices(hanh_dong=[app_commands.Choice(name="Xem số dư", value="xem"), app_commands.Choice(name="Gửi vào", value="gui"),
                                 app_commands.Choice(name="Rút ra", value="rut")])
async def xu_bank(i: discord.Interaction, hanh_dong: app_commands.Choice[str], so_xu: Optional[app_commands.Range[int, 1, 1_000_000_000]] = None):
    if hanh_dong.value != "xem" and not so_xu:
        await i.response.send_message("Hãy nhập số Xu.", ephemeral=True)
        return
    async with user_lock(i.user.id):
        ok, err, xu, bank, interest = await bank_op(i.user.id, hanh_dong.value, so_xu or 0)
    if not ok:
        await i.response.send_message(f"❌ {err}", ephemeral=True)
        return
    note = f"\n💰 Lãi vừa cộng: **+{interest:,} Xu**" if interest else ""
    verb = {"xem": "Số dư", "gui": f"Đã gửi {so_xu or 0:,} Xu. Số dư", "rut": f"Đã rút {so_xu or 0:,} Xu. Số dư"}[hanh_dong.value]
    await i.response.send_message(f"🏦 {verb}: ví **{xu:,} Xu** • ngân hàng **{bank:,} Xu**{note}")


# ----------------------------------------------------------------------------
# KHÔI PHỤC CẤU TRÚC SERVER (chống nuke)
# ----------------------------------------------------------------------------
def build_snapshot(guild: discord.Guild) -> dict:
    def ows(ch):
        out = {}
        for target, ow in ch.overwrites.items():
            if isinstance(target, discord.Role):
                a, d = ow.pair()
                out["@everyone" if target.is_default() else target.name] = [a.value, d.value]
        return out

    roles = [{"name": r.name, "color": r.color.value, "hoist": r.hoist, "mentionable": r.mentionable, "perms": r.permissions.value}
             for r in sorted(guild.roles, key=lambda x: x.position) if not r.is_default() and not r.managed]
    cats = [{"name": c.name, "ows": ows(c)} for c in guild.categories]
    chans = []
    for ch in sorted(guild.channels, key=lambda x: x.position):
        if isinstance(ch, discord.TextChannel):
            chans.append({"name": ch.name, "type": "text", "cat": ch.category.name if ch.category else None, "ows": ows(ch),
                          "topic": ch.topic, "nsfw": ch.nsfw, "slow": ch.slowmode_delay})
        elif isinstance(ch, discord.VoiceChannel):
            chans.append({"name": ch.name, "type": "voice", "cat": ch.category.name if ch.category else None, "ows": ows(ch), "limit": ch.user_limit})
    return {"roles": roles, "cats": cats, "chans": chans}


async def restore_snapshot(guild: discord.Guild, data: dict) -> dict:
    made = {"roles": 0, "cats": 0, "chans": 0}
    role_map = {"@everyone": guild.default_role}
    for r in guild.roles:
        role_map.setdefault(r.name, r)
    for r in data.get("roles", []):
        if r["name"] not in role_map:
            try:
                role_map[r["name"]] = await guild.create_role(
                    name=r["name"], colour=discord.Color(r["color"]), hoist=r["hoist"], mentionable=r["mentionable"],
                    permissions=discord.Permissions(r["perms"]), reason="Khôi phục cấu trúc server")
                made["roles"] += 1
                await asyncio.sleep(0.4)
            except discord.HTTPException:
                pass

    def build_ow(raw: dict) -> dict:
        out = {}
        for name, (a, d) in raw.items():
            role = role_map.get(name)
            if role:
                out[role] = discord.PermissionOverwrite.from_pair(discord.Permissions(a), discord.Permissions(d))
        return out

    cat_map = {c.name: c for c in guild.categories}
    for c in data.get("cats", []):
        if c["name"] not in cat_map:
            try:
                cat_map[c["name"]] = await guild.create_category(c["name"], overwrites=build_ow(c["ows"]), reason="Khôi phục cấu trúc server")
                made["cats"] += 1
                await asyncio.sleep(0.4)
            except discord.HTTPException:
                pass

    def kind(ch):
        return "text" if isinstance(ch, discord.TextChannel) else "voice" if isinstance(ch, discord.VoiceChannel) else ""

    existing = {(ch.name, kind(ch), ch.category.name if ch.category else None) for ch in guild.channels}
    for ch in data.get("chans", []):
        if (ch["name"], ch["type"], ch["cat"]) in existing:
            continue
        cat = cat_map.get(ch["cat"]) if ch["cat"] else None
        try:
            if ch["type"] == "text":
                await guild.create_text_channel(ch["name"], category=cat, topic=ch.get("topic"), nsfw=bool(ch.get("nsfw")),
                                                slowmode_delay=ch.get("slow") or 0, overwrites=build_ow(ch["ows"]), reason="Khôi phục cấu trúc server")
            else:
                await guild.create_voice_channel(ch["name"], category=cat, user_limit=ch.get("limit") or 0,
                                                 overwrites=build_ow(ch["ows"]), reason="Khôi phục cấu trúc server")
            made["chans"] += 1
            await asyncio.sleep(0.4)
        except discord.HTTPException:
            pass
    return made


@tasks.loop(hours=6)
async def snapshot_loop():
    """Tự chụp cấu trúc server mỗi 6 giờ. Bỏ qua nếu số kênh tụt đột ngột (nghi bị nuke) để không ghi đè bản tốt."""
    if snapshot_loop.current_loop == 0:
        return
    for guild in list(bot.guilds):
        try:
            data = build_snapshot(guild)
            last = await snap_get(guild.id, 0)
            if last:
                old = json.loads(last[1])
                if len(old["chans"]) >= 5 and len(data["chans"]) < 0.6 * len(old["chans"]):
                    await log(guild, "⚠️ Bỏ qua bản chụp tự động",
                              "Số kênh giảm mạnh bất thường nên bot giữ nguyên bản chụp tốt cũ. Dùng `/baove khoiphuc` nếu server vừa bị phá.")
                    continue
            await snap_save(guild.id, json.dumps(data, ensure_ascii=False))
        except Exception as e:
            print(f"[BẢN CHỤP] {guild.name}: {e}")


@snapshot_loop.before_loop
async def _before_snapshot():
    await bot.wait_until_ready()
    for guild in list(bot.guilds):  # lần đầu: chụp ngay nếu server chưa có bản chụp nào
        try:
            if not await snap_list(guild.id):
                await snap_save(guild.id, json.dumps(build_snapshot(guild), ensure_ascii=False))
        except Exception as e:
            print(f"[BẢN CHỤP] {guild.name}: {e}")


@baove.command(name="luucauhinh", description="Chụp và lưu cấu trúc server (role, danh mục, kênh, quyền) ngay bây giờ")
async def b_snapshot(i: discord.Interaction):
    await i.response.defer(ephemeral=True)
    data = build_snapshot(i.guild)
    await snap_save(i.guild.id, json.dumps(data, ensure_ascii=False))
    await i.followup.send(f"📸 Đã lưu: **{len(data['roles'])}** role • **{len(data['cats'])}** danh mục • **{len(data['chans'])}** kênh. "
                          "Bot cũng tự chụp mỗi 6 giờ và giữ 4 bản gần nhất.", ephemeral=True)


@baove.command(name="khoiphuc", description="Dựng lại role/danh mục/kênh bị xóa từ bản chụp (không đụng đồ còn nguyên)")
@app_commands.describe(phien="Chọn bản chụp để khôi phục")
@app_commands.choices(phien=[app_commands.Choice(name="Mới nhất", value=0), app_commands.Choice(name="Bản trước đó", value=1),
                             app_commands.Choice(name="Cũ hơn nữa", value=2)])
async def b_restore(i: discord.Interaction, phien: app_commands.Choice[int]):
    snap = await snap_get(i.guild.id, phien.value)
    if not snap:
        await i.response.send_message("Chưa có bản chụp nào. Dùng `/baove luucauhinh` trước.", ephemeral=True)
        return
    if not await confirm(i, f"⚠️ Khôi phục từ bản chụp <t:{snap[0]}:f>? Bot chỉ tạo lại thứ đang THIẾU, không xóa hay sửa thứ còn nguyên."):
        return
    made = await restore_snapshot(i.guild, json.loads(snap[1]))
    await log(i.guild, "♻️ Khôi phục cấu trúc server", f"{i.user.mention} đã khôi phục: {made['roles']} role, {made['cats']} danh mục, {made['chans']} kênh.", discord.Color.green())
    await finish(i, f"✅ Đã dựng lại **{made['roles']}** role • **{made['cats']}** danh mục • **{made['chans']}** kênh.\n"
                    "Tin nhắn cũ trong kênh đã mất thì không khôi phục được.")


# ----------------------------------------------------------------------------
# CHẤM ĐIỂM AN NINH SERVER
# ----------------------------------------------------------------------------
@baove.command(name="kiemtra", description="Chấm điểm an ninh server và chỉ ra điểm yếu cần sửa")
async def b_audit(i: discord.Interaction):
    await i.response.defer(ephemeral=True)
    g = i.guild
    c = await cfg(g.id)
    me = g.me.guild_permissions
    score, lines = 100, []

    def good(t):
        lines.append(f"✅ {t}")

    def bad(t, pts):
        nonlocal score
        score -= pts
        lines.append(f"⚠️ {t} *(-{pts})*")

    need = ["view_audit_log", "manage_roles", "manage_channels", "kick_members", "ban_members", "moderate_members", "manage_messages"]
    missing = [n for n in need if not getattr(me, n)] if not me.administrator else []
    good("Bot có đủ quyền cần thiết") if not missing else bad(f"Bot thiếu quyền: {', '.join(missing)}", 15)
    admin_roles = [r for r in g.roles if r.permissions.administrator and not r.managed and not r.is_default()]
    if any(r >= g.me.top_role for r in admin_roles):
        bad("Role của Bot thấp hơn role quản trị — anti-nuke không phạt được người đó. Kéo role Bot lên cao nhất", 10)
    else:
        good("Role của Bot nằm trên các role quản trị")
    bad_perm = [n for n in ("administrator", "manage_guild", "manage_channels", "manage_roles", "kick_members", "ban_members", "mention_everyone", "manage_webhooks")
                if getattr(g.default_role.permissions, n)]
    bad(f"@everyone đang có quyền nguy hiểm: {', '.join(bad_perm)}", 20) if bad_perm else good("@everyone không có quyền nguy hiểm")
    bad(f"Có {len(admin_roles)} role Administrator — nên giảm xuống tối đa 3", 5) if len(admin_roles) > 3 else good("Số role Administrator hợp lý")
    bad("Mức xác minh server thấp (nên từ Trung bình trở lên)", 5) if g.verification_level < discord.VerificationLevel.medium else good("Mức xác minh server tốt")
    bad("Server chưa bắt buộc 2FA cho quản trị viên", 5) if g.mfa_level == discord.MFALevel.disabled else good("Đã bật 2FA cho quản trị viên")
    bad("Chưa bật bộ lọc nội dung nhạy cảm của Discord", 5) if g.explicit_content_filter == discord.ContentFilter.disabled else good("Bộ lọc nội dung nhạy cảm đang bật")
    for key, name in (("antinuke", "Anti-Nuke"), ("antiraid", "Anti-Raid"), ("antilink", "Chống link"), ("antispam", "Chống spam"), ("antimention", "Chống mass-mention")):
        good(f"{name} đang bật") if c[key] else bad(f"{name} đang TẮT (`/baove bat`)", 5)
    good("Đã có kênh log") if c["log_channel"] else bad("Chưa đặt kênh log (`/cauhinh kenh`)", 5)
    good("Đã có bản chụp cấu trúc để khôi phục") if await snap_list(g.id) else bad("Chưa có bản chụp cấu trúc (`/baove luucauhinh`)", 5)

    score = max(0, score)
    grade = ("🟢 RẤT AN TOÀN", discord.Color.green()) if score >= 85 else ("🟡 TẠM ỔN", discord.Color.gold()) if score >= 60 else ("🔴 CẦN XỬ LÝ NGAY", discord.Color.red())
    e = discord.Embed(title=f"🛡️ ĐIỂM AN NINH: {score}/100 — {grade[0]}", description="\n".join(lines)[:4000], color=grade[1])
    await i.followup.send(embed=e, ephemeral=True)


# ----------------------------------------------------------------------------
# BẢN GHI TICKET
# ----------------------------------------------------------------------------
async def send_transcript(channel: discord.TextChannel, closer):
    try:
        lines = []
        async for m in channel.history(limit=500, oldest_first=True):
            att = " ".join(a.url for a in m.attachments)
            lines.append(f"[{m.created_at.astimezone(VN_TZ).strftime('%d/%m %H:%M')}] {m.author}: {m.content} {att}".strip())
        c = await cfg(channel.guild.id)
        log_ch = channel.guild.get_channel(c["log_channel"]) if c["log_channel"] else None
        if lines and isinstance(log_ch, discord.TextChannel):
            await log_ch.send(f"📄 Bản ghi ticket `#{channel.name}` — đóng bởi {closer.mention}",
                              file=discord.File(io.BytesIO("\n".join(lines).encode("utf-8")), filename=f"{channel.name}.txt"))
    except Exception as e:
        print(f"[TRANSCRIPT] {e}")


# ----------------------------------------------------------------------------
# /chu — ĐIỀU HÀNH TẤT CẢ SERVER (chỉ chủ bot)
# ----------------------------------------------------------------------------
@chu_g.command(name="servers", description="Danh sách tất cả server bot đang quản lý")
async def chu_servers(i: discord.Interaction):
    gs = sorted(i.client.guilds, key=lambda g: g.member_count or 0, reverse=True)
    lines = [f"`{n:>2}.` **{g.name}** — {g.member_count:,} thành viên — `{g.id}`" for n, g in enumerate(gs[:25], 1)]
    total = sum(g.member_count or 0 for g in gs)
    await i.response.send_message(f"🌐 **{len(gs)} server • {total:,} thành viên**\n" + "\n".join(lines), ephemeral=True)


@chu_g.command(name="tongquan", description="Tổng quan toàn hệ thống: server, thành viên, dữ liệu, tài nguyên")
async def chu_overview(i: discord.Interaction):
    b = i.client
    users = await run(lambda: (lambda c: (c.execute("SELECT COUNT(*) FROM users").fetchone()[0], c.close())[0])(connect()))
    up = int(time.time() - START_TIME)
    e = discord.Embed(title="🌐 TỔNG QUAN HỆ THỐNG", color=discord.Color.blurple())
    e.add_field(name="Server", value=str(len(b.guilds)), inline=True)
    e.add_field(name="Thành viên", value=f"{sum(g.member_count or 0 for g in b.guilds):,}", inline=True)
    e.add_field(name="Hồ sơ người chơi", value=f"{users:,}", inline=True)
    e.add_field(name="Ping", value=f"{round(b.latency * 1000)} ms", inline=True)
    e.add_field(name="Uptime", value=f"{up // 3600}h {up % 3600 // 60}m", inline=True)
    e.add_field(name="Voice đang kết nối", value=str(len(b.voice_clients)), inline=True)
    e.add_field(name="Dữ liệu / Sao lưu", value=f"{size_bytes():,} B • {b.backup_info()}", inline=False)
    await i.response.send_message(embed=e, ephemeral=True)


@chu_g.command(name="thongbao", description="Gửi thông báo tới TẤT CẢ server (kênh chào mừng/hệ thống)")
async def chu_broadcast(i: discord.Interaction, tieu_de: str, noi_dung: str):
    b = i.client
    if not await confirm(i, f"⚠️ Gửi thông báo **{tieu_de[:100]}** tới **{len(b.guilds)}** server?"):
        return
    sent = 0
    for g in b.guilds:
        c = await cfg(g.id)
        ch = g.get_channel(c["welcome_channel"]) if c["welcome_channel"] else None
        ch = ch or g.system_channel or next((x for x in g.text_channels if x.permissions_for(g.me).send_messages), None)
        if ch and await safe_send(ch, embed=discord.Embed(title=tieu_de[:256], description=noi_dung[:4000], color=discord.Color.gold())):
            sent += 1
        await asyncio.sleep(0.5)
    await finish(i, f"📢 Đã gửi tới **{sent}/{len(b.guilds)}** server.")


@chu_g.command(name="roi", description="Cho bot rời một server theo ID")
async def chu_leave(i: discord.Interaction, server_id: str):
    g = i.client.get_guild(int(server_id)) if server_id.strip().isdigit() else None
    if not g:
        await i.response.send_message("Không tìm thấy server này.", ephemeral=True)
        return
    if not await confirm(i, f"⚠️ Bot sẽ rời server **{g.name}** ({g.member_count:,} thành viên)?"):
        return
    await g.leave()
    await finish(i, f"👋 Đã rời **{g.name}**.")


# ----------------------------------------------------------------------------
# TRẠNG THÁI BOT LUÂN PHIÊN
# ----------------------------------------------------------------------------
@tasks.loop(minutes=1)
async def presence_loop():
    members = sum(g.member_count or 0 for g in bot.guilds)
    hours = int(time.time() - START_TIME) // 3600
    texts = [f"/menu • {len(bot.guilds)} server", f"Quản lý {members:,} thành viên", "🛡️ Anti-Nuke 24/7", f"Chạy ổn định {hours} giờ"]
    try:
        await bot.change_presence(activity=discord.Activity(type=discord.ActivityType.watching, name=texts[presence_loop.current_loop % len(texts)]))
    except discord.HTTPException:
        pass


@presence_loop.before_loop
async def _before_presence():
    await bot.wait_until_ready()


async def setup_extra(bot):
    for g in (thongke_g, tudong_g, chu_g):
        bot.tree.add_command(g)
    for fn, event in (
        (on_message_activity, "on_message"), (on_message_autoreply, "on_message"),
        (on_member_join_stats, "on_member_join"), (on_member_remove_stats, "on_member_remove"),
        (on_raw_reaction_add_star, "on_raw_reaction_add"),
        (on_ready_invites, "on_ready"), (on_invite_create_cache, "on_invite_create"), (on_invite_delete_cache, "on_invite_delete"),
        (on_guild_join_cache, "on_guild_join"), (on_member_join_invite, "on_member_join"),
    ):
        bot.add_listener(fn, event)
    for loop in (voice_tracker, stats_loop, snapshot_loop, presence_loop):
        loop.start()


# ============================================================================
# NÂNG CẤP V3: DASHBOARD WEB • BẢNG ĐIỀU KHIỂN NHẠC • NHẬT KÝ CHI TIẾT • PvP • BLACKLIST TOÀN HỆ THỐNG
#              XUẤT/NHẬP CẤU TRÚC SERVER • BÁO LỖI TỰ ĐỘNG • THỐNG KÊ LỆNH
# ============================================================================
ERROR_CHANNEL_ID = int(os.environ.get("ERROR_CHANNEL_ID", "0") or 0)
GBANS: dict = {}
_usage: dict = defaultdict(int)
ytdl_flat = yt_dlp.YoutubeDL({**YTDL_OPTS, "extract_flat": "in_playlist"})


# ----------------------------------------------------------------------------
# BẢNG ĐIỀU KHIỂN NHẠC (nút bấm) + TÌM KIẾM CHỌN BÀI
# ----------------------------------------------------------------------------
class MusicPanel(View):
    def __init__(self, player):
        super().__init__(timeout=900)
        self.player = player

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        vc = self.player.guild.voice_client
        m = interaction.user
        if not vc or not isinstance(m, discord.Member) or not m.voice or m.voice.channel != vc.channel:
            await interaction.response.send_message("Bạn cần ở cùng phòng voice với bot để điều khiển nhạc!", ephemeral=True)
            return False
        return True

    @discord.ui.button(emoji="⏯️", style=discord.ButtonStyle.secondary, row=0)
    async def toggle_btn(self, interaction: discord.Interaction, button: Button):
        vc = self.player.guild.voice_client
        if vc.is_paused():
            vc.resume()
            msg = "▶️ Tiếp tục phát."
        elif vc.is_playing():
            vc.pause()
            msg = "⏸️ Đã tạm dừng."
        else:
            msg = "Không có bài nào đang phát."
        await interaction.response.send_message(msg, ephemeral=True)

    @discord.ui.button(emoji="⏭️", style=discord.ButtonStyle.primary, row=0)
    async def skip_btn(self, interaction: discord.Interaction, button: Button):
        vc = self.player.guild.voice_client
        self.player.loop = False
        if vc.is_playing() or vc.is_paused():
            vc.stop()
        await interaction.response.send_message(f"⏭️ {interaction.user.display_name} đã bỏ qua bài.")

    @discord.ui.button(emoji="🔁", style=discord.ButtonStyle.secondary, row=0)
    async def loop_btn(self, interaction: discord.Interaction, button: Button):
        self.player.loop = not self.player.loop
        await interaction.response.send_message(f"🔁 Lặp bài: **{'BẬT' if self.player.loop else 'TẮT'}**", ephemeral=True)

    @discord.ui.button(emoji="⏹️", style=discord.ButtonStyle.danger, row=0)
    async def stop_btn(self, interaction: discord.Interaction, button: Button):
        p, vc = self.player, self.player.guild.voice_client
        p.queue.clear()
        p.loop = False
        p.current = None
        if vc.is_playing() or vc.is_paused():
            vc.stop()
        c = await cfg(p.guild.id)
        if not c["voice247"]:
            await vc.disconnect(force=True)
        await interaction.response.send_message("⏹️ Đã dừng nhạc và xóa hàng đợi.")
        self.stop()

    @discord.ui.button(emoji="🔉", style=discord.ButtonStyle.secondary, row=1)
    async def vol_down(self, interaction: discord.Interaction, button: Button):
        await self._vol(interaction, -0.1)

    @discord.ui.button(emoji="🔊", style=discord.ButtonStyle.secondary, row=1)
    async def vol_up(self, interaction: discord.Interaction, button: Button):
        await self._vol(interaction, 0.1)

    async def _vol(self, interaction: discord.Interaction, delta: float):
        p = self.player
        p.volume = max(0.05, min(1.0, p.volume + delta))
        vc = p.guild.voice_client
        if vc and vc.source and hasattr(vc.source, "volume"):
            vc.source.volume = p.volume
        await interaction.response.send_message(f"🔊 Âm lượng: **{round(p.volume * 100)}%**", ephemeral=True)


async def _player_announce(self, track: dict):
    ch = self.guild.get_channel(self.text_channel_id) if self.text_channel_id else None
    if not ch:
        return
    mins, secs = divmod(int(track.get("duration") or 0), 60)
    e = discord.Embed(title="🎶 ĐANG PHÁT", description=f"**[{track['title']}]({track['url']})**", color=discord.Color.blurple())
    e.add_field(name="Thời lượng", value=f"{mins}:{secs:02d}" if track.get("duration") else "Trực tiếp", inline=True)
    e.add_field(name="Hàng đợi", value=f"{len(self.queue)} bài", inline=True)
    e.add_field(name="Yêu cầu bởi", value=f"<@{track['by']}>", inline=True)
    await safe_send(ch, embed=e, view=MusicPanel(self))


Player.announce = _player_announce


class SearchSelect(Select):
    def __init__(self, entries: list):
        self.entries = entries
        opts = [discord.SelectOption(label=(e.get("title") or "?")[:100], value=str(n), description=(e.get("uploader") or e.get("channel") or "YouTube")[:100])
                for n, e in enumerate(entries)]
        super().__init__(placeholder="Chọn bài muốn phát...", min_values=1, max_values=1, options=opts)

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer()
        e = self.entries[int(self.values[0])]
        vc = await ensure_voice(interaction)
        if not vc:
            return
        url = e.get("url") or f"https://www.youtube.com/watch?v={e.get('id')}"
        track = {"title": e.get("title") or "Không rõ tên", "url": url, "duration": e.get("duration") or 0, "by": interaction.user.id}
        p = get_player(interaction.guild)
        p.text_channel_id = interaction.channel.id if interaction.channel else None
        p.queue.append(track)
        try:
            await interaction.edit_original_response(content=f"✅ Đã chọn: **{track['title']}**", view=None)
        except discord.HTTPException:
            pass
        if vc.is_playing() or vc.is_paused():
            await interaction.followup.send(f"➕ Đã thêm vào hàng đợi (#{len(p.queue)}): **{track['title']}**")
        else:
            await p.play_next()


# ----------------------------------------------------------------------------
# GAME MỚI: THÁCH ĐẤU PvP • CÂU CÁ • HỘP QUÀ
# ----------------------------------------------------------------------------
class DuelView(View):
    def __init__(self, challenger: discord.Member, target: discord.Member, bet: int):
        super().__init__(timeout=60)
        self.challenger, self.target, self.bet = challenger, target, bet
        self.message = None
        self.done = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.target.id:
            await interaction.response.send_message("Chỉ người được thách đấu mới bấm được!", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Chấp nhận", style=discord.ButtonStyle.success)
    async def accept(self, interaction: discord.Interaction, button: Button):
        if self.done:
            return
        self.done = True
        first, second = sorted([self.challenger.id, self.target.id])
        result = None
        async with user_lock(first):
            async with user_lock(second):
                ua, ub = await get_user(self.challenger.id), await get_user(self.target.id)
                if ua["xu"] < self.bet or ub["xu"] < self.bet:
                    result = "❌ Một trong hai người không còn đủ Xu — trận đấu bị hủy."
                else:
                    winner = random.choice([self.challenger, self.target])
                    loser = self.target if winner.id == self.challenger.id else self.challenger
                    await transfer(loser.id, winner.id, self.bet)
                    result = f"⚔️ **{winner.display_name}** thắng và ăn **{self.bet:,} Xu** của {loser.mention}!"
        await interaction.response.edit_message(content=result, view=None)
        self.stop()

    @discord.ui.button(label="Từ chối", style=discord.ButtonStyle.danger)
    async def decline(self, interaction: discord.Interaction, button: Button):
        self.done = True
        await interaction.response.edit_message(content=f"🏳️ {self.target.display_name} đã từ chối lời thách đấu.", view=None)
        self.stop()

    async def on_timeout(self):
        if not self.done and self.message:
            try:
                await self.message.edit(content="⌛ Lời thách đấu đã hết hạn.", view=None)
            except discord.HTTPException:
                pass


@game_g.command(name="thachdau", description="Thách đấu một người, thắng ăn trọn tiền cược (tỉ lệ 50/50)")
async def g_duel(i: discord.Interaction, doi_thu: discord.Member, cuoc: BET):
    if doi_thu.id == i.user.id or doi_thu.bot:
        await i.response.send_message("Đối thủ không hợp lệ!", ephemeral=True)
        return
    if (await get_user(i.user.id))["xu"] < cuoc:
        await i.response.send_message("Bạn không đủ Xu để thách đấu!", ephemeral=True)
        return
    view = DuelView(i.user, doi_thu, cuoc)
    await i.response.send_message(f"⚔️ {doi_thu.mention}, **{i.user.display_name}** thách bạn đấu cược **{cuoc:,} Xu**! Dám nhận không?", view=view,
                                  allowed_mentions=discord.AllowedMentions(users=True))
    view.message = await i.original_response()


FISH = [("👢 Chiếc giày rách", 0, 20), ("🐟 Cá rô", 90, 30), ("🦐 Tôm", 120, 12), ("🐠 Cá hề", 180, 20), ("🐡 Cá nóc", 300, 12), ("🦈 Cá mập", 900, 5), ("💎 Rương kho báu", 3000, 1)]


@game_g.command(name="cauca", description="Câu cá kiếm Xu (mỗi 5 phút một lần)")
async def g_fish(i: discord.Interaction):
    left = cooldown_left(i.user.id, "fish", 300)
    if left:
        await i.response.send_message(f"🎣 Cá chưa cắn câu! Thử lại sau **{fmt_wait(left)}**.", ephemeral=True)
        return
    name, value, _ = random.choices(FISH, weights=[f[2] for f in FISH])[0]
    if value:
        if "canvang" in await inv_items(i.user.id):
            value = int(value * 1.5)
        if "boost" in await eff_active(i.user.id):
            value *= 2
    async with user_lock(i.user.id):
        if value:
            await add_xu(i.user.id, value)
    await i.response.send_message(f"🎣 Bạn câu được **{name}**" + (f" và bán được **{value:,} Xu**!" if value else " — chẳng bán được gì, xui quá!"))


LOOT = [(0, 40), (250, 25), (500, 18), (1000, 10), (2000, 5), (5000, 2)]


@game_g.command(name="hopqua", description="Mở hộp quà bí ẩn giá 500 Xu (có thể trúng tới 5,000 Xu)")
async def g_lootbox(i: discord.Interaction):
    async with user_lock(i.user.id):
        u = await get_user(i.user.id)
        if u["xu"] < 500:
            await i.response.send_message("Bạn cần **500 Xu** để mở hộp quà!", ephemeral=True)
            return
        prize = random.choices([x[0] for x in LOOT], weights=[x[1] for x in LOOT])[0]
        await add_xu(i.user.id, prize - 500)
    await i.response.send_message(f"🎁 Bạn mở hộp quà và nhận **{prize:,} Xu**!" + (" 🎉 JACKPOT!" if prize >= 5000 else "" if prize else " 😢 Hộp rỗng..."))


# ----------------------------------------------------------------------------
# NHẬT KÝ CHI TIẾT (voice, role, biệt danh, timeout, kênh, unban)
# ----------------------------------------------------------------------------
async def _dlog(guild: discord.Guild, title: str, desc: str, color: discord.Color):
    c = await cfg(guild.id)
    if c["logs_detail"] == 1 and c["log_channel"]:
        await log(guild, title, desc, color)


async def on_voice_log(member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
    if member.bot or before.channel == after.channel:
        return
    if not before.channel:
        txt = f"{member.mention} vào {after.channel.mention}"
    elif not after.channel:
        txt = f"{member.mention} rời {before.channel.mention}"
    else:
        txt = f"{member.mention} chuyển {before.channel.mention} → {after.channel.mention}"
    await _dlog(member.guild, "🎧 Voice", txt, discord.Color.light_grey())


async def on_member_update_log(before: discord.Member, after: discord.Member):
    if after.bot:
        return
    if before.nick != after.nick:
        await _dlog(after.guild, "✏️ Đổi biệt danh", f"{after.mention}: `{before.nick or before.name}` → `{after.nick or after.name}`", discord.Color.blue())
    added, removed = set(after.roles) - set(before.roles), set(before.roles) - set(after.roles)
    if added or removed:
        parts = [f"➕ {', '.join(r.mention for r in added)}" if added else "", f"➖ {', '.join(r.mention for r in removed)}" if removed else ""]
        await _dlog(after.guild, "🎭 Thay đổi role", f"{after.mention}\n" + "\n".join(p for p in parts if p), discord.Color.purple())
    if before.timed_out_until != after.timed_out_until:
        txt = f"bị timeout đến <t:{int(after.timed_out_until.timestamp())}:f>" if after.timed_out_until else "được gỡ timeout"
        await _dlog(after.guild, "🔇 Timeout", f"{after.mention} {txt}", discord.Color.orange())


async def on_channel_create_log(ch: discord.abc.GuildChannel):
    await _dlog(ch.guild, "📁 Kênh mới", f"Đã tạo `{ch.name}` ({str(ch.type)})", discord.Color.green())


async def on_channel_delete_log(ch: discord.abc.GuildChannel):
    await _dlog(ch.guild, "🗑️ Kênh bị xóa", f"Đã xóa `{ch.name}` ({str(ch.type)})", discord.Color.red())


async def on_role_create_log(role: discord.Role):
    await _dlog(role.guild, "🆕 Role mới", f"Đã tạo role `{role.name}`", discord.Color.green())


async def on_role_delete_log(role: discord.Role):
    await _dlog(role.guild, "🗑️ Role bị xóa", f"Đã xóa role `{role.name}`", discord.Color.red())


async def on_unban_log(guild: discord.Guild, user: discord.User):
    await _dlog(guild, "✅ Gỡ ban", f"**{user}** (`{user.id}`) đã được gỡ ban", discord.Color.green())


@cauhinh.command(name="nhatky", description="Bật/tắt nhật ký chi tiết (voice, role, biệt danh, kênh...)")
async def c_detail_log(i: discord.Interaction, trang_thai: app_commands.Range[int, 0, 1]):
    await set_cfg(i.guild.id, "logs_detail", trang_thai)
    await i.response.send_message(f"📜 Nhật ký chi tiết: **{'BẬT' if trang_thai else 'TẮT'}** (ghi vào kênh log).", ephemeral=True)


# ----------------------------------------------------------------------------
# XUẤT / NHẬP CẤU TRÚC SERVER • SAO CHÉP GIỮA CÁC SERVER
# ----------------------------------------------------------------------------
@admin_g.command(name="xuatcauhinh", description="Xuất cấu trúc server (role, kênh, quyền) ra file JSON để mang đi dùng")
async def a_export(i: discord.Interaction):
    await i.response.defer(ephemeral=True)
    data = json.dumps(build_snapshot(i.guild), ensure_ascii=False, indent=1)
    await i.followup.send("📦 File cấu trúc server của bạn. Dùng `/admin nhapcauhinh` ở server khác để dựng lại.",
                          file=discord.File(io.BytesIO(data.encode("utf-8")), filename="cauhinh_server.json"), ephemeral=True)


@admin_g.command(name="nhapcauhinh", description="Dựng cấu trúc server từ file JSON đã xuất (chỉ tạo phần thiếu)")
@app_commands.describe(tep="File cauhinh_server.json")
async def a_import(i: discord.Interaction, tep: discord.Attachment):
    if tep.size > 2 * 1024 * 1024 or not tep.filename.endswith(".json"):
        await i.response.send_message("Hãy gửi file `.json` nhỏ hơn 2MB.", ephemeral=True)
        return
    try:
        data = json.loads((await tep.read()).decode("utf-8"))
        assert isinstance(data.get("roles"), list) and isinstance(data.get("cats"), list) and isinstance(data.get("chans"), list)
    except Exception:
        await i.response.send_message("❌ File không đúng định dạng cấu trúc server.", ephemeral=True)
        return
    if not await confirm(i, f"⚠️ Dựng **{len(data['roles'])}** role, **{len(data['cats'])}** danh mục, **{len(data['chans'])}** kênh từ file? Chỉ tạo phần còn thiếu."):
        return
    made = await restore_snapshot(i.guild, data)
    await finish(i, f"✅ Đã tạo **{made['roles']}** role • **{made['cats']}** danh mục • **{made['chans']}** kênh.")


@chu_g.command(name="saochep", description="Sao chép cấu trúc từ server khác (bot phải ở cả 2) sang server này")
@app_commands.describe(nguon_id="ID server nguồn")
async def chu_clone(i: discord.Interaction, nguon_id: str):
    src = i.client.get_guild(int(nguon_id)) if nguon_id.strip().isdigit() else None
    if not src or src.id == i.guild.id:
        await i.response.send_message("Không tìm thấy server nguồn (bot phải đang ở trong đó).", ephemeral=True)
        return
    if not await confirm(i, f"⚠️ Sao chép cấu trúc từ **{src.name}** sang **{i.guild.name}**? Chỉ tạo phần còn thiếu."):
        return
    made = await restore_snapshot(i.guild, build_snapshot(src))
    await finish(i, f"✅ Đã sao chép: **{made['roles']}** role • **{made['cats']}** danh mục • **{made['chans']}** kênh từ **{src.name}**.")


# ----------------------------------------------------------------------------
# BLACKLIST TOÀN HỆ THỐNG (chủ bot) — kẻ xấu bị chặn ở MỌI server
# ----------------------------------------------------------------------------
async def on_member_join_gban(member: discord.Member):
    reason = GBANS.get(member.id)
    if reason is None:
        return
    c = await cfg(member.guild.id)
    if c["antigban"] != 1:
        return
    try:
        await member.ban(reason=f"[Blacklist toàn hệ thống] {reason}")
        await log(member.guild, "🚫 Chặn kẻ trong blacklist", f"{member.mention} (`{member.id}`) bị ban tự động. Lý do: {reason}")
    except discord.HTTPException:
        pass


@chu_g.command(name="cam", description="Đưa người vào blacklist: tự ban ở MỌI server bot quản lý")
@app_commands.describe(user_id="User ID cần cấm", ly_do="Lý do")
async def chu_gban(i: discord.Interaction, user_id: str, ly_do: str = "Vi phạm nghiêm trọng"):
    if not user_id.strip().isdigit() or int(user_id) == i.user.id:
        await i.response.send_message("User ID không hợp lệ.", ephemeral=True)
        return
    uid = int(user_id)
    if not await confirm(i, f"⚠️ Ban `{uid}` khỏi TẤT CẢ {len(i.client.guilds)} server? Lý do: {ly_do}"):
        return
    await gban_add(uid, ly_do)
    GBANS[uid] = ly_do
    banned = 0
    for g in i.client.guilds:
        if uid == g.owner_id:
            continue
        c = await cfg(g.id)
        if c["antigban"] != 1 or not g.me.guild_permissions.ban_members:
            continue
        try:
            await g.ban(discord.Object(id=uid), reason=f"[Blacklist toàn hệ thống] {ly_do}")
            banned += 1
        except discord.HTTPException:
            pass
        await asyncio.sleep(0.4)
    await finish(i, f"🚫 Đã đưa `{uid}` vào blacklist và ban ở **{banned}** server. Người này sẽ bị ban ngay khi vào bất kỳ server nào.")


@chu_g.command(name="bocam", description="Gỡ người khỏi blacklist toàn hệ thống (ban cũ giữ nguyên)")
async def chu_ungban(i: discord.Interaction, user_id: str):
    ok = user_id.strip().isdigit() and await gban_del(int(user_id))
    if ok:
        GBANS.pop(int(user_id), None)
    await i.response.send_message("✅ Đã gỡ khỏi blacklist (các lệnh ban đã áp dụng ở từng server vẫn còn)." if ok else "ID này không có trong blacklist.", ephemeral=True)


@chu_g.command(name="dscam", description="Xem danh sách blacklist toàn hệ thống")
async def chu_gban_list(i: discord.Interaction):
    if not GBANS:
        await i.response.send_message("Blacklist đang trống.", ephemeral=True)
        return
    await i.response.send_message("\n".join(f"`{u}` — {r}" for u, r in list(GBANS.items())[:30]), ephemeral=True)


# ----------------------------------------------------------------------------
# THỐNG KÊ LỆNH • BÁO LỖI TỰ ĐỘNG
# ----------------------------------------------------------------------------
async def on_cmd_done(interaction: discord.Interaction, command):
    _usage[command.qualified_name] += 1


async def flush_usage():
    items = list(_usage.items())
    _usage.clear()
    if items:
        await usage_flush(items)


@chu_g.command(name="lenh", description="Top lệnh được dùng nhiều nhất toàn hệ thống")
async def chu_usage(i: discord.Interaction):
    await flush_usage()
    rows = await usage_top(15)
    await i.response.send_message("\n".join(f"`{n:>2}.` **/{name}** — {uses:,} lượt" for n, (name, uses) in enumerate(rows, 1)) or "Chưa có dữ liệu.", ephemeral=True)


async def report_error(interaction: discord.Interaction, error: BaseException):
    if not ERROR_CHANNEL_ID:
        return
    try:
        ch = bot.get_channel(ERROR_CHANNEL_ID) or await bot.fetch_channel(ERROR_CHANNEL_ID)
        tb = "".join(traceback.format_exception(type(error), error, error.__traceback__))[-1500:]
        e = discord.Embed(title="🐞 LỖI LỆNH", color=discord.Color.red(), timestamp=discord.utils.utcnow())
        e.add_field(name="Lệnh", value=f"/{interaction.command.qualified_name}" if interaction.command else "?", inline=True)
        e.add_field(name="Người dùng", value=f"{interaction.user} (`{interaction.user.id}`)", inline=True)
        e.add_field(name="Server", value=f"{interaction.guild.name if interaction.guild else 'DM'}", inline=True)
        e.description = f"```py\n{tb}\n```"
        await ch.send(embed=e)
    except Exception as ex:
        print(f"[BÁO LỖI] {ex}")


# ----------------------------------------------------------------------------
# DASHBOARD WEB — trang công khai để khoe bot (chỉ hiển thị số liệu tổng, không lộ dữ liệu riêng tư)
# ----------------------------------------------------------------------------
def live_stats() -> dict:
    try:
        b = bot
        lat = b.latency
        ms = round(lat * 1000) if lat == lat and lat != float("inf") else None
        try:
            conn = connect()
            tops = conn.execute("SELECT name, uses FROM cmd_usage ORDER BY uses DESC LIMIT 5").fetchall()
            conn.close()
        except Exception:
            tops = []
        total_cmds = 0
        for c in b.tree.get_commands():
            total_cmds += sum(1 for x in c.walk_commands() if isinstance(x, app_commands.Command)) if isinstance(c, app_commands.Group) else 1
        return {"online": b.is_ready(), "servers": len(b.guilds), "members": sum(g.member_count or 0 for g in b.guilds), "latency_ms": ms,
                "uptime_s": int(time.time() - START_TIME), "commands": total_cmds, "voice": len(b.voice_clients),
                "top": [{"name": n, "uses": u} for n, u in tops], "backup": b.last_backup}
    except Exception as ex:
        return {"online": False, "error": str(ex)}


DASH_HTML = """<!doctype html><html lang="vi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>__NAME__ — Bot quản lý server</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;color:#e8eaff;
background:radial-gradient(1200px 600px at 10% -10%,#4b3bff55,transparent),radial-gradient(900px 500px at 100% 0%,#00d4ff33,transparent),#0b0d1a;min-height:100vh}
.wrap{max-width:1100px;margin:0 auto;padding:40px 20px 60px}
.hero{text-align:center;padding:30px 0 10px}.hero h1{font-size:clamp(30px,6vw,54px);font-weight:800;background:linear-gradient(90deg,#8b7bff,#00d4ff);-webkit-background-clip:text;color:transparent}
.hero p{margin-top:12px;color:#a9b0e0;font-size:18px}
.live{display:inline-flex;align-items:center;gap:8px;margin-top:18px;padding:8px 16px;border-radius:99px;background:#ffffff10;border:1px solid #ffffff18;font-size:14px}
.dot{width:10px;height:10px;border-radius:50%;background:#2dff8a;box-shadow:0 0 0 0 #2dff8a99;animation:p 1.8s infinite}.off .dot{background:#ff4d6d;animation:none}
@keyframes p{70%{box-shadow:0 0 0 12px #2dff8a00}100%{box-shadow:0 0 0 0 #2dff8a00}}
.btn{display:inline-block;margin-top:24px;padding:14px 28px;border-radius:14px;background:linear-gradient(90deg,#6c5cff,#00b7ff);color:#fff;text-decoration:none;font-weight:700;box-shadow:0 10px 30px #5b4bff55;transition:.2s}
.btn:hover{transform:translateY(-2px)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:16px;margin-top:40px}
.card{background:#ffffff0d;border:1px solid #ffffff14;border-radius:18px;padding:20px;backdrop-filter:blur(8px)}
.stat b{display:block;font-size:34px;font-weight:800;color:#fff}.stat span{color:#9aa3d6;font-size:14px}
h2{margin:46px 0 6px;font-size:26px}.sub{color:#9aa3d6;margin-bottom:18px}
.feat h3{color:#8fe3ff;font-size:18px}.feat p{margin:8px 0 12px;color:#b8bfe8;font-size:14px;line-height:1.5}
.feat span{font-size:12px;padding:4px 10px;border-radius:99px;background:#6c5cff33;color:#c9c2ff}
.top{display:flex;gap:10px;flex-wrap:wrap}.top div{padding:8px 14px;border-radius:12px;background:#ffffff0d;border:1px solid #ffffff14;font-size:14px}
footer{margin-top:50px;text-align:center;color:#6f77a8;font-size:13px}
</style></head><body><div class="wrap">
<div class="hero"><h1>__NAME__</h1><p>Máy chủ điều hành mọi server Discord — bảo vệ, quản trị, âm nhạc, kinh tế, thống kê.</p>
<div id="live" class="live off"><span class="dot"></span><span id="status">Đang kết nối...</span></div><br>__INVITE__</div>
<div class="grid">
<div class="card stat"><b id="servers">–</b><span>Server đang quản lý</span></div>
<div class="card stat"><b id="members">–</b><span>Thành viên</span></div>
<div class="card stat"><b id="commands">–</b><span>Lệnh</span></div>
<div class="card stat"><b id="latency">–</b><span>Độ trễ (ms)</span></div>
<div class="card stat"><b id="uptime">–</b><span>Thời gian hoạt động</span></div>
<div class="card stat"><b id="voice">–</b><span>Phòng voice đang treo</span></div></div>
<h2>🔥 Lệnh được dùng nhiều nhất</h2><div class="top" id="top"><div>Đang tải...</div></div>
<h2>✨ Tính năng</h2><p class="sub">Tất cả nhóm lệnh của bot — gõ <b>/menu</b> trong Discord để xem chi tiết.</p>
<div class="grid">__CARDS__</div>
<footer>Dữ liệu được lưu bền vững và sao lưu tự động • Cập nhật trực tiếp mỗi 10 giây</footer></div>
<script>
const f=n=>n==null?'–':Number(n).toLocaleString('vi-VN');
function up(s){const h=Math.floor(s/3600),m=Math.floor(s%3600/60);return h>=24?Math.floor(h/24)+'n '+(h%24)+'g':h+'g '+m+'p'}
async function tick(){try{const d=await (await fetch('/api/stats')).json();
document.getElementById('live').className='live'+(d.online?'':' off');
document.getElementById('status').textContent=d.online?'Đang trực tuyến':'Đang khởi động...';
for(const k of ['servers','members','commands','voice'])document.getElementById(k).textContent=f(d[k]);
document.getElementById('latency').textContent=f(d.latency_ms);document.getElementById('uptime').textContent=up(d.uptime_s||0);
document.getElementById('top').innerHTML=(d.top&&d.top.length?d.top.map(t=>'<div>/'+t.name+' · '+f(t.uses)+'</div>').join(''):'<div>Chưa có dữ liệu</div>');
}catch(e){document.getElementById('status').textContent='Mất kết nối'}}
tick();setInterval(tick,10000);
</script></body></html>"""


def render_dashboard() -> str:
    esc = html.escape
    cards = []
    for cmd in sorted(bot.tree.get_commands(), key=lambda c: c.name):
        if isinstance(cmd, app_commands.Group):
            n = sum(1 for x in cmd.walk_commands() if isinstance(x, app_commands.Command))
            cards.append(f'<div class="card feat"><h3>/{esc(cmd.name)}</h3><p>{esc(cmd.description)}</p><span>{n} lệnh</span></div>')
    name = esc(bot.user.name) if bot.user else "Discord Bot"
    invite = ""
    if bot.user:
        url = os.environ.get("INVITE_URL") or f"https://discord.com/oauth2/authorize?client_id={bot.user.id}&permissions=8&scope=bot%20applications.commands"
        invite = f'<a class="btn" href="{esc(url)}" target="_blank" rel="noopener">➕ Thêm bot vào server của bạn</a>'
    return DASH_HTML.replace("__NAME__", name).replace("__INVITE__", invite).replace("__CARDS__", "".join(cards))


async def setup_v3(bot):
    GBANS.update(await gban_all())
    bot.add_listener(on_voice_log, "on_voice_state_update")
    for fn, event in (
        (on_member_update_log, "on_member_update"), (on_channel_create_log, "on_guild_channel_create"),
        (on_channel_delete_log, "on_guild_channel_delete"), (on_role_create_log, "on_guild_role_create"),
        (on_role_delete_log, "on_guild_role_delete"), (on_unban_log, "on_member_unban"),
        (on_member_join_gban, "on_member_join"), (on_cmd_done, "on_app_command_completion"),
    ):
        bot.add_listener(fn, event)


# ============================================================================
# NÂNG CẤP V4: NGHỀ NGHIỆP • VẬT PHẨM • TRỘM • HUY HIỆU • NHIỆM VỤ NGÀY • ĐỀ XUẤT • SINH NHẬT • ĐẾM SỐ
#              AUTOMOD+ • BẢNG VÀNG WEB • NHẠC ĐA NGUỒN (SoundCloud/Radio/File) • MENU TƯƠNG TÁC
# ============================================================================

# ----------------------------------------------------------------------------
# VẬT PHẨM • NGHỀ • TRỘM
# ----------------------------------------------------------------------------
ITEMS = {  # khóa: (tên, giá, mô tả, giây hiệu lực — 0 = vĩnh viễn)
    "khien": ("🛡️ Khiên chống trộm", 1500, "Chặn mọi vụ trộm nhắm vào bạn trong 24 giờ", 86400),
    "bua": ("🍀 Bùa tài lộc", 2500, "x2 Xu từ làm việc & câu cá trong 1 giờ", 3600),
    "canvang": ("🎣 Cần câu vàng", 8000, "Vĩnh viễn: cá bán được +50% giá", 0),
    "laptop": ("💻 Laptop", 12000, "Vĩnh viễn: tiền làm việc +25%", 0),
}
EFFECT_OF = {"khien": "shield", "bua": "boost"}


async def do_work(uid: int) -> str:
    ok, remaining, xu, reward, job, jl = await claim_work2(uid)
    if not ok:
        return f"⏳ Bạn đang mệt! Nghỉ **{fmt_wait(remaining)}** rồi hãy đi làm tiếp."
    quest_track(uid, "work")
    return f"💼 **{JOBS[job][0]}** (nghề cấp {jl}/10) — bạn kiếm được **{reward:,} Xu**! (Ví: {xu:,} Xu)"


@xu_g.command(name="vatpham", description="Xem cửa hàng vật phẩm: khiên, bùa, cần câu vàng, laptop")
async def xu_items(i: discord.Interaction):
    e = discord.Embed(title="🛍️ CỬA HÀNG VẬT PHẨM", description="Mua bằng `/xu muavp`. Vật phẩm vĩnh viễn nằm trong `/xu tuido`.", color=discord.Color.gold())
    for key, (name, price, desc, _) in ITEMS.items():
        e.add_field(name=f"{name} — {price:,} Xu", value=desc, inline=False)
    await i.response.send_message(embed=e)


@xu_g.command(name="muavp", description="Mua vật phẩm trong cửa hàng bằng Xu")
@app_commands.choices(vat_pham=[app_commands.Choice(name=f"{v[0]} ({v[1]:,} Xu)", value=k) for k, v in ITEMS.items()])
async def xu_buy_item(i: discord.Interaction, vat_pham: app_commands.Choice[str]):
    name, price, desc, secs = ITEMS[vat_pham.value]
    uid = i.user.id
    async with user_lock(uid):
        if (await get_user(uid))["xu"] < price:
            await i.response.send_message(f"Bạn cần **{price:,} Xu** để mua {name}!", ephemeral=True)
            return
        if not secs and vat_pham.value in await inv_items(uid):
            await i.response.send_message(f"Bạn đã sở hữu {name} rồi!", ephemeral=True)
            return
        await add_xu(uid, -price)
        if secs:
            until = await eff_extend(uid, EFFECT_OF[vat_pham.value], secs)
            msg = f"✅ Đã kích hoạt {name} — hiệu lực đến <t:{until}:R>."
        else:
            await inv_give(uid, vat_pham.value)
            msg = f"✅ Bạn đã sở hữu {name}! ({desc})"
    await i.response.send_message(msg)


@xu_g.command(name="nghe", description="Xem danh sách nghề hoặc chọn nghề nghiệp để làm việc ra nhiều Xu hơn")
@app_commands.choices(chon=[app_commands.Choice(name=f"{v[0]} (cần Level {v[3]})", value=k) for k, v in JOBS.items()])
async def xu_job(i: discord.Interaction, chon: Optional[app_commands.Choice[str]] = None):
    uid = i.user.id
    cur, jxp = await job_info(uid)
    if chon:
        u = await get_user(uid)
        need = JOBS[chon.value][3]
        if u["level"] < need:
            await i.response.send_message(f"❌ Nghề này cần **Level {need}** (bạn đang Level {u['level']}).", ephemeral=True)
            return
        await job_set(uid, chon.value)
        await i.response.send_message(f"✅ Bạn đã chọn nghề **{JOBS[chon.value][0]}**. Lương {JOBS[chon.value][1]:,}–{JOBS[chon.value][2]:,} Xu/lần, tăng thêm theo cấp nghề.")
        return
    e = discord.Embed(title="👔 NGHỀ NGHIỆP", description=f"Nghề hiện tại: **{JOBS[cur][0]}** — cấp **{job_level(jxp)}/10** ({jxp} lần làm).\n"
                                                            "Mỗi 8 lần làm việc tăng 1 cấp nghề (+10% lương).", color=discord.Color.blurple())
    for key, (name, lo, hi, lv) in JOBS.items():
        e.add_field(name=name, value=f"{lo:,}–{hi:,} Xu • cần Level {lv}", inline=True)
    await i.response.send_message(embed=e)


@xu_g.command(name="tuido", description="Xem túi đồ: nghề, vật phẩm, hiệu ứng, huy hiệu")
async def xu_bag(i: discord.Interaction):
    await i.response.defer()
    uid = i.user.id
    await check_badges(i.user)
    items, eff = await inv_items(uid), await eff_active(uid)
    job, jxp = await job_info(uid)
    e = discord.Embed(title=f"🎒 TÚI ĐỒ — {i.user.display_name}", color=discord.Color.teal())
    e.set_thumbnail(url=i.user.display_avatar.url)
    e.add_field(name="Nghề", value=f"{JOBS[job][0]} (cấp {job_level(jxp)})", inline=True)
    e.add_field(name="Vật phẩm", value="\n".join(f"{ITEMS[k][0]}" for k in items if k in ITEMS) or "Trống", inline=True)
    names = {"shield": "🛡️ Khiên", "boost": "🍀 Bùa tài lộc"}
    e.add_field(name="Hiệu ứng đang chạy", value="\n".join(f"{names.get(k, k)} — hết <t:{t}:R>" for k, t in eff.items()) or "Không có", inline=False)
    e.add_field(name="🏅 Huy hiệu", value=" • ".join(BADGES[b] for b in await badge_list(uid) if b in BADGES) or "Chưa có", inline=False)
    await i.followup.send(embed=e)


@xu_g.command(name="trom", description="Thử vận may trộm Xu người khác (45% thành công; bị bắt sẽ phải đền)")
async def xu_rob(i: discord.Interaction, nan_nhan: discord.Member):
    if nan_nhan.id == i.user.id or nan_nhan.bot:
        await i.response.send_message("Nạn nhân không hợp lệ!", ephemeral=True)
        return
    first, second = sorted([i.user.id, nan_nhan.id])
    async with user_lock(first):
        async with user_lock(second):
            thief, victim = await get_user(i.user.id), await get_user(nan_nhan.id)
            if thief["xu"] < 500:
                await i.response.send_message("Bạn cần ít nhất **500 Xu** làm vốn (bị bắt sẽ phải đền).", ephemeral=True)
                return
            if victim["xu"] < 500:
                await i.response.send_message(f"{nan_nhan.display_name} nghèo quá, trộm không đáng!", ephemeral=True)
                return
            left = cooldown_left(i.user.id, "rob", 3600)
            if left:
                await i.response.send_message(f"🚔 Cảnh sát đang canh gắt! Thử lại sau **{fmt_wait(left)}**.", ephemeral=True)
                return
            if "shield" in await eff_active(nan_nhan.id):
                msg = f"🛡️ {nan_nhan.mention} đang có **Khiên** — vụ trộm của {i.user.mention} bị chặn đứng!"
            elif random.random() < 0.45:
                amount = min(5000, max(100, int(victim["xu"] * random.randint(10, 25) / 100)))
                await transfer(nan_nhan.id, i.user.id, amount)
                msg = f"🦹 {i.user.mention} trộm thành công **{amount:,} Xu** của {nan_nhan.mention}!"
            else:
                fine = min(thief["xu"], max(300, int(thief["xu"] * 0.1)))
                await transfer(i.user.id, nan_nhan.id, fine)
                msg = f"🚔 {i.user.mention} bị bắt quả tang và phải đền **{fine:,} Xu** cho {nan_nhan.mention}!"
    await i.response.send_message(msg, allowed_mentions=discord.AllowedMentions(users=True))


# ----------------------------------------------------------------------------
# HUY HIỆU
# ----------------------------------------------------------------------------
BADGES = {
    "lv10": "⭐ Level 10", "lv30": "🌟 Level 30", "rich": "💰 Triệu phú (100k Xu)", "streak7": "🔥 Chuyên cần (7 ngày)",
    "voice50": "🎧 Chúa treo room (50h voice)", "chat5000": "🗣️ Nhà hùng biện (5000 tin)", "job10": "👑 Tinh anh nghề (cấp 10)",
    "inviter10": "📨 Cầu nối (mời 10 người)",
}


async def check_badges(member: discord.Member, channel=None) -> list:
    uid, gid = member.id, member.guild.id
    u = await get_user(uid)
    msgs, vmin = await act_user(gid, uid)
    invited = await inv_count(gid, uid)
    _, jxp = await job_info(uid)
    conds = {"lv10": u["level"] >= 10, "lv30": u["level"] >= 30, "rich": u["xu"] >= 100000, "streak7": u["streak"] >= 7,
             "voice50": vmin >= 3000, "chat5000": msgs >= 5000, "job10": job_level(jxp) >= 10, "inviter10": invited >= 10}
    new = [k for k, ok in conds.items() if ok and await badge_give(uid, k)]
    if new and channel:
        await safe_send(channel, f"🏅 {member.mention} vừa nhận huy hiệu: **{', '.join(BADGES[k] for k in new)}**")
    return new


# ----------------------------------------------------------------------------
# NHIỆM VỤ HẰNG NGÀY
# ----------------------------------------------------------------------------
QUESTS = {
    "chat": ("💬 Nhắn {n} tin nhắn", [30, 60, 100], [400, 800, 1300]),
    "voice": ("🎧 Ở voice cùng người khác {n} phút", [15, 30, 60], [500, 900, 1600]),
    "game": ("🎮 Chơi {n} ván mini-game", [3, 6, 10], [400, 800, 1300]),
    "work": ("💼 Đi làm {n} lần", [1, 2, 3], [400, 800, 1200]),
}
_quest_buf: dict = defaultdict(int)


def quest_track(uid: int, key: str, n: int = 1):
    _quest_buf[(uid, key)] += n


async def flush_quests():
    if not _quest_buf:
        return
    day = today_vn()
    items = [(uid, day, key, n) for (uid, key), n in _quest_buf.items()]
    _quest_buf.clear()
    await quest_flush(items)


def daily_quests(uid: int, day: str) -> list:
    rng = random.Random(f"{uid}:{day}")
    out = []
    for key in rng.sample(list(QUESTS), 3):
        label, targets, rewards = QUESTS[key]
        tier = rng.randrange(3)
        out.append((key, label.format(n=targets[tier]), targets[tier], rewards[tier]))
    return out


@xu_g.command(name="nhiemvu", description="Nhiệm vụ hằng ngày: hoàn thành để nhận Xu (tự nhận thưởng)")
async def xu_quests(i: discord.Interaction):
    await i.response.defer()
    await flush_quests()
    uid, day = i.user.id, today_vn()
    state = await quest_state(uid, day)
    lines, got, all_done = [], 0, True
    for key, label, target, reward in daily_quests(uid, day):
        prog, claimed = state.get(key, (0, 0))
        if prog >= target and not claimed and await quest_claim(uid, day, key):
            await add_xu(uid, reward)
            claimed, got = 1, got + reward
        all_done = all_done and bool(claimed)
        lines.append(f"{'✅' if claimed else '⬜'} {label} — **{min(prog, target)}/{target}** *(+{reward:,} Xu)*")
    bonus = ""
    if all_done and await quest_claim(uid, day, "_bonus"):
        await add_xu(uid, 1000)
        got += 1000
        bonus = "\n🎊 Hoàn thành cả 3 nhiệm vụ: **+1,000 Xu** thưởng thêm!"
    e = discord.Embed(title="📜 NHIỆM VỤ HÔM NAY", description="\n".join(lines) + bonus, color=discord.Color.orange())
    e.set_footer(text=(f"Vừa nhận {got:,} Xu • " if got else "") + "Nhiệm vụ làm mới lúc 0h (giờ Việt Nam)")
    await i.followup.send(embed=e)


# ----------------------------------------------------------------------------
# ĐỀ XUẤT CÓ BÌNH CHỌN
# ----------------------------------------------------------------------------
SUG_LABEL = {"pending": "⏳ Đang chờ", "approved": "✅ Đã duyệt", "denied": "❌ Từ chối", "review": "🔍 Đang xem xét"}
SUG_COLOR = {"pending": discord.Color.gold(), "approved": discord.Color.green(), "denied": discord.Color.red(), "review": discord.Color.blue()}


def sug_embed(row: dict, author, note: str = "") -> discord.Embed:
    e = discord.Embed(title=f"💡 ĐỀ XUẤT #{row['id']}", description=row["text"][:3500], color=SUG_COLOR.get(row["status"], discord.Color.gold()))
    if author:
        e.set_author(name=author.display_name, icon_url=author.display_avatar.url)
    e.add_field(name="Trạng thái", value=SUG_LABEL.get(row["status"], row["status"]), inline=True)
    e.add_field(name="Bình chọn", value=f"👍 {row['yes']}  •  👎 {row['no']}", inline=True)
    if note:
        e.add_field(name="Phản hồi của BQT", value=note[:900], inline=False)
    return e


class SuggestView(View):
    def __init__(self):
        super().__init__(timeout=None)

    async def _vote(self, interaction: discord.Interaction, choice: str):
        res = await sug_vote(interaction.message.id, interaction.user.id, choice)
        if res is None:
            await interaction.response.send_message("Đề xuất này đã đóng bình chọn.", ephemeral=True)
            return
        e = interaction.message.embeds[0]
        for n, f in enumerate(e.fields):
            if f.name == "Bình chọn":
                e.set_field_at(n, name="Bình chọn", value=f"👍 {res[0]}  •  👎 {res[1]}", inline=True)
        await interaction.response.edit_message(embed=e)

    @discord.ui.button(label="Đồng ý", emoji="👍", style=discord.ButtonStyle.success, custom_id="v16_sug_yes")
    async def yes_btn(self, interaction: discord.Interaction, button: Button):
        await self._vote(interaction, "yes")

    @discord.ui.button(label="Không", emoji="👎", style=discord.ButtonStyle.danger, custom_id="v16_sug_no")
    async def no_btn(self, interaction: discord.Interaction, button: Button):
        await self._vote(interaction, "no")


@congdong_g.command(name="dexuat", description="Gửi đề xuất cho server — thành viên bình chọn, BQT xét duyệt")
async def cd_suggest(i: discord.Interaction, noi_dung: str):
    c = await cfg(i.guild.id)
    ch = i.guild.get_channel(c["suggest_channel"]) if c["suggest_channel"] else None
    if not isinstance(ch, discord.TextChannel):
        await i.response.send_message("Server chưa đặt kênh đề xuất. Nhờ Admin dùng `/cauhinh kenhphu`.", ephemeral=True)
        return
    sid = await sug_create(i.guild.id, ch.id, i.user.id, noi_dung.strip()[:3500])
    row = {"id": sid, "text": noi_dung.strip()[:3500], "status": "pending", "yes": 0, "no": 0}
    msg = await safe_send(ch, embed=sug_embed(row, i.user), view=SuggestView())
    if not msg:
        await i.response.send_message("Bot không gửi được vào kênh đề xuất (thiếu quyền).", ephemeral=True)
        return
    await sug_set_msg(sid, msg.id)
    await i.response.send_message(f"✅ Đã gửi đề xuất `#{sid}` tới {ch.mention}!", ephemeral=True)


@mod_g.command(name="xulydexuat", description="Duyệt / từ chối / xem xét một đề xuất của thành viên")
@app_commands.describe(ma="Mã đề xuất", trang_thai="Quyết định", phan_hoi="Lời nhắn gửi thành viên")
@app_commands.choices(trang_thai=[app_commands.Choice(name="Duyệt", value="approved"), app_commands.Choice(name="Từ chối", value="denied"),
                                  app_commands.Choice(name="Đang xem xét", value="review")])
@app_commands.checks.has_permissions(manage_guild=True)
async def m_suggest_decide(i: discord.Interaction, ma: int, trang_thai: app_commands.Choice[str], phan_hoi: Optional[str] = None):
    row = await sug_by_id(i.guild.id, ma)
    if not row:
        await i.response.send_message("Không tìm thấy đề xuất này.", ephemeral=True)
        return
    await sug_status(ma, trang_thai.value)
    row["status"] = trang_thai.value
    ch = i.guild.get_channel(row["channel_id"])
    author = i.guild.get_member(row["user_id"])
    if ch and row["message_id"]:
        try:
            msg = await ch.fetch_message(row["message_id"])
            await msg.edit(embed=sug_embed(row, author, phan_hoi or ""), view=None if trang_thai.value != "review" else SuggestView())
        except discord.HTTPException:
            pass
    if author:
        try:
            await author.send(f"Đề xuất `#{ma}` của bạn tại **{i.guild.name}**: **{SUG_LABEL[trang_thai.value]}**" + (f"\nPhản hồi: {phan_hoi}" if phan_hoi else ""))
        except discord.HTTPException:
            pass
    await i.response.send_message(f"✅ Đã cập nhật đề xuất `#{ma}`: {SUG_LABEL[trang_thai.value]}", ephemeral=True)


# ----------------------------------------------------------------------------
# SINH NHẬT
# ----------------------------------------------------------------------------
@tienich_g.command(name="sinhnhat", description="Đặt/xóa/xem sinh nhật — bot chúc mừng và tặng 1,000 Xu")
@app_commands.choices(hanh_dong=[app_commands.Choice(name="Đặt sinh nhật của tôi", value="set"), app_commands.Choice(name="Xóa sinh nhật của tôi", value="del"),
                                 app_commands.Choice(name="Xem sinh nhật sắp tới", value="list")])
async def t_birthday(i: discord.Interaction, hanh_dong: app_commands.Choice[str], ngay: Optional[app_commands.Range[int, 1, 31]] = None,
                     thang: Optional[app_commands.Range[int, 1, 12]] = None):
    if hanh_dong.value == "set":
        try:
            datetime.date(2024, thang or 0, ngay or 0)
        except ValueError:
            await i.response.send_message("Ngày/tháng không hợp lệ! Ví dụ: ngay=15 thang=8.", ephemeral=True)
            return
        await bd_set(i.guild.id, i.user.id, ngay, thang)
        await i.response.send_message(f"🎂 Đã lưu sinh nhật của bạn: **{ngay}/{thang}**. Bot sẽ chúc mừng và tặng quà!", ephemeral=True)
    elif hanh_dong.value == "del":
        ok = await bd_del(i.guild.id, i.user.id)
        await i.response.send_message("✅ Đã xóa sinh nhật." if ok else "Bạn chưa đặt sinh nhật.", ephemeral=True)
    else:
        today = datetime.datetime.now(VN_TZ).date()
        rows = []
        for uid, d, m in await bd_guild(i.guild.id):
            if not i.guild.get_member(uid):
                continue
            try:
                nxt = datetime.date(today.year, m, d)
            except ValueError:
                nxt = datetime.date(today.year, m, 28)
            if nxt < today:
                nxt = nxt.replace(year=today.year + 1)
            rows.append(((nxt - today).days, uid, d, m))
        rows.sort()
        lines = [f"🎂 <@{u}> — **{d}/{m}** ({'hôm nay!' if left == 0 else f'còn {left} ngày'})" for left, u, d, m in rows[:10]]
        await i.response.send_message("\n".join(lines) or "Chưa ai đặt sinh nhật.")


@tasks.loop(minutes=20)
async def birthday_loop():
    now = datetime.datetime.now(VN_TZ)
    for gid, uid in await bd_due(now.day, now.month, now.year):
        await bd_mark(gid, uid, now.year)
        guild = bot.get_guild(gid)
        member = guild.get_member(uid) if guild else None
        if not member:
            continue
        await add_xu(uid, 1000)
        c = await cfg(gid)
        ch = guild.get_channel(c["birthday_channel"]) if c["birthday_channel"] else None
        if isinstance(ch, discord.TextChannel):
            e = discord.Embed(title="🎂 CHÚC MỪNG SINH NHẬT!", description=f"Hôm nay là sinh nhật của {member.mention}! Cả server chúc bạn thật nhiều niềm vui 🎉\n🎁 Quà: **1,000 Xu**",
                              color=discord.Color.magenta())
            e.set_thumbnail(url=member.display_avatar.url)
            await safe_send(ch, content=member.mention, embed=e, allowed_mentions=discord.AllowedMentions(users=True))


@birthday_loop.before_loop
async def _before_birthday():
    await bot.wait_until_ready()


# ----------------------------------------------------------------------------
# KÊNH ĐẾM SỐ
# ----------------------------------------------------------------------------
_count_locks: dict = defaultdict(asyncio.Lock)


async def on_message_counting(message: discord.Message):
    if message.author.bot or not message.guild:
        return
    c = await cfg(message.guild.id)
    if not c["count_channel"] or message.channel.id != c["count_channel"]:
        return
    text = message.content.strip()
    if not text.isdigit():
        return
    gid, n = message.guild.id, int(text)
    async with _count_locks[gid]:
        cur, last, best = await count_get(gid)
        if message.author.id == last:
            reason = "đếm 2 lần liên tiếp"
        elif n != cur + 1:
            reason = f"đếm sai (số tiếp theo phải là {cur + 1})"
        else:
            await count_set(gid, n, message.author.id, max(best, n))
            try:
                await message.add_reaction("🏆" if n > best and n > 10 else "✅")
            except discord.HTTPException:
                pass
            return
        await count_set(gid, 0, 0, best)
    try:
        await message.add_reaction("❌")
    except discord.HTTPException:
        pass
    await safe_send(message.channel, f"💥 {message.author.mention} {reason}! Chuỗi dừng ở **{cur}** (kỷ lục: **{best}**). Bắt đầu lại từ **1**.")


@congdong_g.command(name="demso", description="Xem chuỗi đếm số hiện tại và kỷ lục của server")
async def cd_counting(i: discord.Interaction):
    cur, last, best = await count_get(i.guild.id)
    c = await cfg(i.guild.id)
    where = f"<#{c['count_channel']}>" if c["count_channel"] else "chưa đặt (`/cauhinh kenhphu`)"
    await i.response.send_message(f"🔢 Kênh đếm số: {where}\nHiện tại: **{cur}** • Kỷ lục: **{best}**" + (f" • Người đếm gần nhất: <@{last}>" if last else ""))


# ----------------------------------------------------------------------------
# AUTOMOD NÂNG CAO + GHOST PING
# ----------------------------------------------------------------------------
EMOJI_RE = re.compile(r"<a?:\w+:\d+>|[\U0001F300-\U0001FAFF\u2600-\u27BF]")
ZALGO_RE = re.compile(r"[\u0300-\u036f]{4,}")


async def on_message_automod(message: discord.Message):
    if message.author.bot or not message.guild or not isinstance(message.author, discord.Member):
        return
    m = message.author
    p = m.guild_permissions
    c = await cfg(message.guild.id)
    if p.administrator or p.manage_guild or p.manage_messages or m.id in c["whitelist"]:
        return
    text = message.content or ""
    letters = [ch for ch in text if ch.isalpha()]
    reason = None
    if c["anticaps"] == 1 and len(letters) >= 12 and sum(1 for ch in letters if ch.isupper()) / len(letters) >= 0.7:
        reason = "viết HOA quá nhiều"
    elif c["antiemoji"] == 1 and len(EMOJI_RE.findall(text)) >= 10:
        reason = "spam emoji"
    elif c["antizalgo"] == 1 and ZALGO_RE.search(text):
        reason = "dùng chữ lỗi (zalgo)"
    if reason:
        try:
            await message.delete()
        except discord.HTTPException:
            return
        await safe_send(message.channel, f"{m.mention} tin nhắn bị xóa vì {reason}.", delete_after=5)


async def on_message_delete_ghost(message: discord.Message):
    if not message.guild or message.author.bot:
        return
    if not (message.mentions or message.role_mentions or message.mention_everyone):
        return
    if (discord.utils.utcnow() - message.created_at).total_seconds() > 120:
        return
    await _dlog(message.guild, "👻 Ghost ping", f"{message.author.mention} đã tag rồi xóa tin ở {message.channel.mention}\nNội dung: `{(message.content or '')[:300]}`", discord.Color.orange())


# ----------------------------------------------------------------------------
# CẤU HÌNH BỔ SUNG
# ----------------------------------------------------------------------------
@cauhinh.command(name="kenhphu", description="Đặt kênh Đề xuất / Sinh nhật / Đếm số (bỏ trống kênh để tắt)")
@app_commands.choices(loai=[app_commands.Choice(name="Kênh đề xuất", value="suggest_channel"), app_commands.Choice(name="Kênh chúc mừng sinh nhật", value="birthday_channel"),
                            app_commands.Choice(name="Kênh đếm số", value="count_channel")])
async def c_extra_channel(i: discord.Interaction, loai: app_commands.Choice[str], kenh: Optional[discord.TextChannel] = None):
    await set_cfg(i.guild.id, loai.value, kenh.id if kenh else None)
    if loai.value == "count_channel":
        _, _, best = await count_get(i.guild.id)
        await count_set(i.guild.id, 0, 0, best)
    await i.response.send_message(f"✅ **{loai.name}**: {kenh.mention if kenh else 'đã tắt'}", ephemeral=True)


@cauhinh.command(name="bangvang", description="Bật/tắt trang web bảng vàng công khai của server (top level, Xu, chat, voice)")
async def c_board(i: discord.Interaction, trang_thai: app_commands.Range[int, 0, 1]):
    await set_cfg(i.guild.id, "public_board", trang_thai)
    base = SELF_URL.rstrip("/") if SELF_URL else "<địa chỉ Render của bot>"
    await i.response.send_message((f"🏆 Đã BẬT bảng vàng công khai!\nLink chia sẻ: {base}/bangvang/{i.guild.id}" if trang_thai else "Đã TẮT bảng vàng công khai."), ephemeral=True)


# ----------------------------------------------------------------------------
# BẢNG VÀNG WEB (công khai, chỉ khi server bật)
# ----------------------------------------------------------------------------
BOARD_HTML = """<!doctype html><html lang="vi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Bảng vàng — __TITLE__</title><style>
*{box-sizing:border-box;margin:0;padding:0}body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;color:#e8eaff;
background:radial-gradient(1000px 500px at 0% -10%,#ffb34733,transparent),radial-gradient(900px 500px at 100% 0%,#6c5cff44,transparent),#0b0d1a;min-height:100vh}
.wrap{max-width:1100px;margin:0 auto;padding:36px 18px 60px}.hero{display:flex;align-items:center;gap:16px;margin-bottom:28px}
.hero img{width:64px;height:64px;border-radius:18px}.hero h1{font-size:clamp(24px,5vw,40px);background:linear-gradient(90deg,#ffd166,#ff8fab);-webkit-background-clip:text;color:transparent}
.hero p{color:#9aa3d6}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:16px}
.card{background:#ffffff0d;border:1px solid #ffffff14;border-radius:18px;padding:18px}.card h3{margin-bottom:12px;color:#ffd166}
ol{list-style:none;counter-reset:n}li{counter-increment:n;display:flex;align-items:center;gap:10px;padding:8px 0;border-bottom:1px solid #ffffff0d}
li:before{content:counter(n);width:22px;color:#8d96c9;font-weight:700}li img{width:32px;height:32px;border-radius:50%}li span{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
li b{color:#8fe3ff}li:nth-child(1):before{color:#ffd700}li:nth-child(2):before{color:#c0c0c0}li:nth-child(3):before{color:#cd7f32}
footer{margin-top:36px;text-align:center;color:#6f77a8;font-size:13px}
</style></head><body><div class="wrap"><div class="hero">__ICON__<div><h1>🏆 __TITLE__</h1><p>Bảng vàng thành viên — cập nhật trực tiếp</p></div></div>
<div class="grid">__COLS__</div><footer>Chỉ hiển thị khi quản trị viên server bật bảng vàng công khai.</footer></div></body></html>"""


def render_board(gid: int):
    guild = bot.get_guild(gid)
    if not guild:
        return "Bot không ở trong server này.", 404
    if _load_sync(gid)["public_board"] != 1:
        return "Server này chưa bật bảng vàng công khai.", 403
    data = board_sync(gid)
    esc = html.escape

    def column(title, rows, fmt):
        items = []
        for uid, *vals in rows:
            m = guild.get_member(uid)
            if not m:
                continue
            items.append(f'<li><img src="{esc(str(m.display_avatar.replace(size=64).url))}" alt=""><span>{esc(m.display_name)}</span><b>{esc(fmt(*vals))}</b></li>')
            if len(items) >= 10:
                break
        return f'<div class="card"><h3>{title}</h3><ol>{"".join(items) or "<li><span>Chưa có dữ liệu</span></li>"}</ol></div>'

    cols = (column("⭐ Level cao nhất", data["level"], lambda lv, xp: f"Lv {lv}")
            + column("💰 Giàu nhất", data["xu"], lambda xu: f"{xu:,} Xu")
            + column("💬 Chat nhiều nhất", data["chat"], lambda n: f"{n:,} tin")
            + column("🎧 Treo voice nhiều nhất", data["voice"], lambda v: f"{v // 60}h {v % 60}p"))
    icon = f'<img src="{esc(str(guild.icon.url))}" alt="">' if guild.icon else ""
    return BOARD_HTML.replace("__TITLE__", esc(guild.name)).replace("__ICON__", icon).replace("__COLS__", cols), 200


# ----------------------------------------------------------------------------
# NHẠC ĐA NGUỒN: SoundCloud • Radio • File tải lên (không phụ thuộc YouTube, chạy tốt trên Render)
# ----------------------------------------------------------------------------
URL_RE = re.compile(r"^https?://", re.I)
RADIOS = {
    "groovesalad": ("🎧 SomaFM Groove Salad (chill)", "https://ice1.somafm.com/groovesalad-128-mp3"),
    "lush": ("🌸 SomaFM Lush (nhẹ nhàng)", "https://ice1.somafm.com/lush-128-mp3"),
    "deepspace": ("🌌 SomaFM Deep Space One", "https://ice1.somafm.com/deepspaceone-128-mp3"),
    "defcon": ("💻 SomaFM DEF CON (hacker)", "https://ice1.somafm.com/defcon-128-mp3"),
    "secretagent": ("🕵️ SomaFM Secret Agent", "https://ice1.somafm.com/secretagent-128-mp3"),
    "lofi": ("📻 laut.fm Lofi", "https://stream.laut.fm/lofi"),
}


async def _extract_async(query: str, timeout: int = 40) -> dict:
    loop = asyncio.get_running_loop()
    data = await asyncio.wait_for(loop.run_in_executor(None, lambda: ytdl.extract_info(query, download=False)), timeout=timeout)
    if data and data.get("entries"):
        data = next((e for e in data["entries"] if e), None)
    if not data:
        raise RuntimeError("Không tìm thấy kết quả.")
    return data


async def smart_resolve(query: str, source: str = "auto") -> dict:
    """Link thì mở thẳng. Tên bài: tự động ưu tiên SoundCloud (ít bị chặn), rồi mới tới YouTube."""
    q = query.strip()
    if URL_RE.match(q):
        order = [q]
    elif source == "youtube":
        order = [f"ytsearch1:{q}"]
    elif source == "soundcloud":
        order = [f"scsearch1:{q}"]
    elif os.environ.get("MUSIC_PREFER", "soundcloud") == "youtube":
        order = [f"ytsearch1:{q}", f"scsearch1:{q}"]
    else:
        order = [f"scsearch1:{q}", f"ytsearch1:{q}"]
    errors = []
    for item in order:
        try:
            return await _extract_async(item)
        except Exception as e:
            errors.append(str(e)[:150])
    raise RuntimeError(" | ".join(errors) or "Không tìm thấy bài hát.")


def explain_music_error(e: Exception) -> str:
    s = str(e)
    if isinstance(e, asyncio.TimeoutError):
        return "⌛ Quá thời gian tải nhạc, hãy thử lại."
    if any(k in s.lower() for k in ("sign in", "confirm you", "not a bot", "403", "429", "blocked")):
        return ("🚫 YouTube đang chặn IP của máy chủ. Hãy dùng **tên bài** (bot tự chuyển sang SoundCloud), link SoundCloud, "
                "`/nhac radio`, hoặc `/nhac tep` để phát file mp3 bạn gửi lên.")
    return f"Lỗi tải nhạc: `{s[:220]}`"


async def _enqueue(i: discord.Interaction, vc, track: dict):
    p = get_player(i.guild)
    p.text_channel_id = i.channel.id if i.channel else None
    p.queue.append(track)
    if vc.is_playing() or vc.is_paused():
        await i.followup.send(f"➕ Đã thêm vào hàng đợi (#{len(p.queue)}): **{track['title']}**")
    else:
        await i.followup.send(f"🎶 Chuẩn bị phát: **{track['title']}**")
        await p.play_next()


@nhac_g.command(name="phat", description="Phát nhạc từ tên bài hoặc link (tự chuyển nguồn nếu YouTube bị chặn)")
@app_commands.describe(tu_khoa="Tên bài hát hoặc link (SoundCloud, YouTube, mp3...)", nguon="Nguồn tìm khi nhập tên bài")
@app_commands.choices(nguon=[app_commands.Choice(name="Tự động (khuyên dùng)", value="auto"), app_commands.Choice(name="SoundCloud", value="soundcloud"),
                             app_commands.Choice(name="YouTube", value="youtube")])
async def n_play(i: discord.Interaction, tu_khoa: str, nguon: Optional[app_commands.Choice[str]] = None):
    await i.response.defer()
    try:
        vc = await ensure_voice(i)
        if not vc:
            return
        data = await smart_resolve(tu_khoa, nguon.value if nguon else "auto")
    except Exception as e:
        await i.followup.send(explain_music_error(e), ephemeral=True)
        return
    track = {"title": data.get("title") or "Không rõ tên", "url": data.get("webpage_url") or data.get("original_url") or tu_khoa,
             "duration": data.get("duration") or 0, "by": i.user.id}
    await _enqueue(i, vc, track)


@nhac_g.command(name="radio", description="Phát radio trực tuyến 24/7 (không phụ thuộc YouTube)")
@app_commands.describe(dai="Chọn đài có sẵn", link="Hoặc dán link luồng radio/mp3 trực tiếp")
@app_commands.choices(dai=[app_commands.Choice(name=v[0], value=k) for k, v in RADIOS.items()])
async def n_radio(i: discord.Interaction, dai: Optional[app_commands.Choice[str]] = None, link: Optional[str] = None):
    if not dai and not (link and URL_RE.match(link.strip())):
        await i.response.send_message("Hãy chọn một đài hoặc dán link luồng radio (bắt đầu bằng http).", ephemeral=True)
        return
    await i.response.defer()
    vc = await ensure_voice(i)
    if not vc:
        return
    name, url = (RADIOS[dai.value] if dai else ("📻 Radio tùy chỉnh", link.strip()))
    await _enqueue(i, vc, {"title": name, "url": url, "duration": 0, "by": i.user.id, "direct": True})


@nhac_g.command(name="tep", description="Phát file nhạc bạn tải lên (mp3, wav, ogg, m4a, flac) — chắc chắn chạy trên Render")
@app_commands.describe(tep="File âm thanh")
async def n_file(i: discord.Interaction, tep: discord.Attachment):
    if not tep.filename.lower().endswith((".mp3", ".wav", ".ogg", ".m4a", ".flac", ".opus", ".aac", ".webm")) and not (tep.content_type or "").startswith("audio"):
        await i.response.send_message("Hãy gửi file âm thanh (mp3, wav, ogg, m4a, flac...).", ephemeral=True)
        return
    await i.response.defer()
    vc = await ensure_voice(i)
    if not vc:
        return
    await _enqueue(i, vc, {"title": tep.filename, "url": tep.url, "duration": 0, "by": i.user.id, "direct": True})


@nhac_g.command(name="timkiem", description="Tìm bài (SoundCloud/YouTube) và chọn bài muốn phát")
@app_commands.describe(tu_khoa="Tên bài hát hoặc ca sĩ", nguon="Nguồn tìm kiếm")
@app_commands.choices(nguon=[app_commands.Choice(name="SoundCloud (khuyên dùng)", value="sc"), app_commands.Choice(name="YouTube", value="yt")])
async def n_search(i: discord.Interaction, tu_khoa: str, nguon: Optional[app_commands.Choice[str]] = None):
    await i.response.defer(ephemeral=True)
    prefix = "ytsearch5" if nguon and nguon.value == "yt" else "scsearch5"
    try:
        loop = asyncio.get_running_loop()
        data = await asyncio.wait_for(loop.run_in_executor(None, lambda: ytdl_flat.extract_info(f"{prefix}:{tu_khoa}", download=False)), timeout=40)
    except Exception as ex:
        await i.followup.send(explain_music_error(ex), ephemeral=True)
        return
    entries = [x for x in (data.get("entries") or []) if x][:5]
    if not entries:
        await i.followup.send("Không tìm thấy kết quả nào.", ephemeral=True)
        return
    view = View(timeout=90)
    view.add_item(SearchSelect(entries))
    await i.followup.send(f"🔎 Kết quả cho **{tu_khoa[:80]}**:", view=view, ephemeral=True)


# ----------------------------------------------------------------------------
# MENU TƯƠNG TÁC: trang chủ • từng nhóm lệnh có cú pháp chi tiết • phân trang • nút hành động • tìm lệnh
# ----------------------------------------------------------------------------
HELP_META = {
    "xu": ("💰", "Kinh tế", "Điểm danh, nghề nghiệp, nhiệm vụ, ngân hàng, cửa hàng, trộm Xu, xếp hạng."),
    "game": ("🎮", "Mini-game", "Tài xỉu, xì dách, bầu cua, roulette, thách đấu PvP, câu cá, hộp quà."),
    "nhac": ("🎵", "Âm nhạc", "Phát nhạc SoundCloud/YouTube, radio, file mp3, hàng đợi, bảng nút điều khiển."),
    "voice": ("🔊", "Voice 24/7", "Cho bot vào phòng, treo 24/7 tự kết nối lại."),
    "phong": ("🎙️", "Phòng riêng", "Quản lý phòng voice riêng tự tạo: đổi tên, khóa, mời, đuổi."),
    "tienich": ("🧰", "Tiện ích", "Nhắc nhở, poll, AFK, sinh nhật, lời mời, thông tin thành viên/server."),
    "congdong": ("🎉", "Cộng đồng", "Giveaway hẹn giờ, đề xuất bình chọn, đếm số, góp ý, báo cáo, tuyển staff."),
    "thongke": ("📊", "Thống kê", "Tổng quan, biểu đồ 7 ngày, bảng xếp hạng chat/voice."),
    "tudong": ("🤖", "Tự trả lời", "Tạo luật phản hồi tự động theo từ khóa."),
    "mod": ("🔨", "Kiểm duyệt", "Cảnh cáo, mute, kick, ban, tempban, hồ sơ vi phạm, dọn chat, khóa kênh."),
    "baove": ("🛡️", "Bảo vệ", "Anti-nuke, raid, spam, link; lockdown; khôi phục cấu trúc; chấm điểm an ninh."),
    "kenh": ("📁", "Quản lý kênh", "Tạo, xóa, đổi tên, ẩn/hiện, nhân bản, làm mới kênh."),
    "danhmuc": ("🗂️", "Danh mục", "Tạo, xóa, đổi tên danh mục (thư mục kênh)."),
    "role": ("🎭", "Quản lý role", "Tạo, xóa, đổi màu/tên, cấp/gỡ role, role hàng loạt."),
    "cauhinh": ("⚙️", "Cấu hình", "Đặt kênh/role, bảng điều khiển, dựng server mẫu, thống kê, starboard, bảng vàng."),
    "admin": ("👑", "Khu riêng Admin", "Thông báo, chỉnh Xu, ban theo ID, sao lưu, lịch đăng, xuất/nhập cấu trúc."),
    "chu": ("🌐", "Chủ bot", "Điều hành mọi server: thông báo toàn hệ thống, blacklist, sao chép cấu trúc."),
}
HELP_ORDER = list(HELP_META)
PER_PAGE = 7


def usage_of(cmd) -> str:
    parts = [f"/{cmd.qualified_name}"]
    for p in getattr(cmd, "parameters", []):
        parts.append(f"<{p.name}>" if p.required else f"[{p.name}]")
    return " ".join(parts)


def audience_of(group) -> str:
    if isinstance(group, OwnerGroup):
        return "🌐 Chỉ chủ bot"
    if isinstance(group, BossGroup):
        return "👑 Chỉ Admin / chủ server"
    if group.name == "mod":
        return "🔨 Cần quyền Mod tương ứng"
    return "👥 Mọi người (một số lệnh cần quyền)"


def help_groups(b) -> dict:
    out = {}
    for cmd in b.tree.get_commands():
        if isinstance(cmd, app_commands.Group):
            out[cmd.name] = cmd
    ordered = {k: out[k] for k in HELP_ORDER if k in out}
    ordered.update({k: v for k, v in out.items() if k not in ordered})
    return ordered


def help_commands(group) -> list:
    return [c for c in group.walk_commands() if isinstance(c, app_commands.Command)]


def help_home_embed(b) -> discord.Embed:
    groups = help_groups(b)
    total = sum(len(help_commands(g)) for g in groups.values()) + 2
    e = discord.Embed(title=f"📖 {b.user.name if b.user else 'Bot'} — TRUNG TÂM HƯỚNG DẪN",
                      description=("Chọn nhóm lệnh ở menu bên dưới hoặc bấm **◀ ▶** để lật trang.\n"
                                   "• Gõ `/menu tim:<từ khóa>` để tìm nhanh một lệnh.\n"
                                   "• 👑 = chỉ Admin dùng được • 🌐 = chỉ chủ bot • người không đủ quyền bấm vào sẽ bị bot chửi 😈\n"
                                   "• Lệnh chung: **/menu**, **/ping**"),
                      color=discord.Color.blurple(), timestamp=discord.utils.utcnow())
    if b.user:
        e.set_thumbnail(url=b.user.display_avatar.url)
    for name, g in groups.items():
        emoji, title, blurb = HELP_META.get(name, ("📌", name.title(), g.description))
        tag = "👑 " if isinstance(g, BossGroup) else "🌐 " if isinstance(g, OwnerGroup) else ""
        e.add_field(name=f"{emoji} {tag}{title}", value=f"`/{name}` • **{len(help_commands(g))}** lệnh\n{blurb[:90]}", inline=True)
    lat = b.latency
    ms = f"{round(lat * 1000)} ms" if lat == lat and lat != float("inf") else "-"
    e.set_footer(text=f"{len(b.guilds)} server • {sum(g.member_count or 0 for g in b.guilds):,} thành viên • {total} lệnh • ping {ms}")
    return e


def help_group_embed(b, key: str, page: int) -> tuple:
    g = help_groups(b).get(key)
    if not g:
        return help_home_embed(b), 1
    emoji, title, blurb = HELP_META.get(key, ("📌", key.title(), g.description))
    cmds = help_commands(g)
    pages = max(1, -(-len(cmds) // PER_PAGE))
    page = max(0, min(page, pages - 1))
    chunk = cmds[page * PER_PAGE:(page + 1) * PER_PAGE]
    lines = [f"**`{usage_of(c)}`**\n└ {c.description}" for c in chunk]
    e = discord.Embed(title=f"{emoji} {title} — /{key}", description=f"*{blurb}*\n**Ai dùng được:** {audience_of(g)}\n\n" + "\n\n".join(lines), color=discord.Color.blurple())
    e.set_footer(text=f"Trang {page + 1}/{pages} • <bắt buộc>  [tùy chọn] • Gõ / rồi chọn lệnh, Discord sẽ gợi ý tham số")
    return e, pages


class HelpSelect(Select):
    def __init__(self, b, key: str):
        opts = [discord.SelectOption(label="Trang chủ", value="home", emoji="🏠", description="Tổng quan tất cả nhóm lệnh", default=(key == "home"))]
        for name, g in help_groups(b).items():
            emoji, title, blurb = HELP_META.get(name, ("📌", name.title(), g.description))
            opts.append(discord.SelectOption(label=f"/{name} — {title}"[:100], value=name, emoji=emoji, description=blurb[:100], default=(key == name)))
        super().__init__(placeholder="📂 Chọn nhóm lệnh để xem chi tiết...", min_values=1, max_values=1, options=opts[:25], row=0)

    async def callback(self, interaction: discord.Interaction):
        await self.view.show(interaction, self.values[0], 0)


class HelpView(View):
    def __init__(self, b, key: str = "home", page: int = 0):
        super().__init__(timeout=300)
        self.b, self.key, self.page = b, key, page
        self.pages = help_group_embed(b, key, page)[1] if key != "home" else 1
        self.add_item(HelpSelect(b, key))
        self.prev_btn.disabled = key == "home" or page <= 0
        self.next_btn.disabled = key == "home" or page >= self.pages - 1
        self.home_btn.disabled = key == "home"
        if b.user:
            invite = os.environ.get("INVITE_URL") or f"https://discord.com/oauth2/authorize?client_id={b.user.id}&permissions=8&scope=bot%20applications.commands"
            self.add_item(Button(label="Mời bot", emoji="➕", url=invite, style=discord.ButtonStyle.link, row=2))
        if SELF_URL:
            self.add_item(Button(label="Dashboard", emoji="🌐", url=SELF_URL, style=discord.ButtonStyle.link, row=2))

    async def show(self, interaction: discord.Interaction, key: str, page: int):
        embed = help_home_embed(self.b) if key == "home" else help_group_embed(self.b, key, page)[0]
        await interaction.response.edit_message(embed=embed, view=HelpView(self.b, key, page))

    @discord.ui.button(label="Trang chủ", emoji="🏠", style=discord.ButtonStyle.secondary, row=1)
    async def home_btn(self, interaction: discord.Interaction, button: Button):
        await self.show(interaction, "home", 0)

    @discord.ui.button(label="Trước", emoji="◀️", style=discord.ButtonStyle.primary, row=1)
    async def prev_btn(self, interaction: discord.Interaction, button: Button):
        await self.show(interaction, self.key, self.page - 1)

    @discord.ui.button(label="Sau", emoji="▶️", style=discord.ButtonStyle.primary, row=1)
    async def next_btn(self, interaction: discord.Interaction, button: Button):
        await self.show(interaction, self.key, self.page + 1)

    @discord.ui.button(label="Điểm danh", emoji="💰", style=discord.ButtonStyle.success, row=2)
    async def daily_btn(self, interaction: discord.Interaction, button: Button):
        await interaction.response.send_message(await do_daily(interaction.user.id), ephemeral=True)

    @discord.ui.button(label="Đi làm", emoji="💼", style=discord.ButtonStyle.success, row=2)
    async def work_btn(self, interaction: discord.Interaction, button: Button):
        await interaction.response.send_message(await do_work(interaction.user.id), ephemeral=True)


@app_commands.command(name="menu", description="Trung tâm hướng dẫn: xem mọi lệnh, cú pháp chi tiết, tìm lệnh nhanh")
@app_commands.describe(tim="Từ khóa để tìm lệnh (vd: ban, nhạc, xu)")
async def menu_cmd(i: discord.Interaction, tim: Optional[str] = None):
    b = i.client
    if tim:
        kw = tim.lower().strip()
        hits = []
        for name, g in help_groups(b).items():
            for c in help_commands(g):
                if kw in c.qualified_name.lower() or kw in c.description.lower():
                    hits.append(f"**`{usage_of(c)}`**\n└ {c.description}")
        e = discord.Embed(title=f"🔎 Kết quả cho “{tim[:40]}”", description="\n\n".join(hits[:12])[:4000] or "Không có lệnh nào khớp. Thử từ khóa khác!",
                          color=discord.Color.teal())
        if len(hits) > 12:
            e.set_footer(text=f"Còn {len(hits) - 12} kết quả nữa — hãy tìm cụ thể hơn")
        await i.response.send_message(embed=e, view=HelpView(b), ephemeral=True)
        return
    await i.response.send_message(embed=help_home_embed(b), view=HelpView(b), ephemeral=True)


async def setup_v4(bot):
    bot.add_view(SuggestView())
    for fn, event in ((on_message_counting, "on_message"), (on_message_automod, "on_message"), (on_message_delete_ghost, "on_message_delete")):
        bot.add_listener(fn, event)
    birthday_loop.start()


# ============================================================================
# NÂNG CẤP V5: THÔNG BÁO VÀO/RỜI SERVER CÓ ICON + GIF ĐỘNG (card tự tạo hoặc GIF tùy chỉnh) • BOOST • CỘT MỐC
# ============================================================================
SPEC.update({
    "welcome_style": ("str", "card"), "bye_style": ("str", "card"), "welcome_gifs": ("str", ""), "bye_gifs": ("str", ""), "bye_text": ("str", None),
})

CARD_W, CARD_H, CARD_FRAMES = 640, 240, 14
FONT_CANDIDATES = [
    os.environ.get("CARD_FONT", ""), "/tmp/cardfont.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
]
FONT_URLS = [
    "https://github.com/dejavu-fonts/dejavu-fonts/raw/master/ttf/DejaVuSans-Bold.ttf",
    "https://cdn.jsdelivr.net/gh/dejavu-fonts/dejavu-fonts@master/ttf/DejaVuSans-Bold.ttf",
]
_font_state = {"path": None, "tried": False}


def _find_font() -> Optional[str]:
    for p in FONT_CANDIDATES:
        if p and os.path.exists(p):
            return p
    return None


async def ensure_font():
    """Tìm font hỗ trợ tiếng Việt; nếu máy chủ không có thì thử tải 1 lần. Không có => card dùng chữ không dấu."""
    if _font_state["path"] or _font_state["tried"]:
        return
    _font_state["path"] = _find_font()
    if _font_state["path"]:
        return
    _font_state["tried"] = True
    try:
        async with aiohttp.ClientSession() as s:
            for url in FONT_URLS:
                try:
                    async with s.get(url, timeout=aiohttp.ClientTimeout(total=20)) as r:
                        data = await r.read()
                    if r.status == 200 and len(data) > 50_000:
                        with open("/tmp/cardfont.ttf", "wb") as f:
                            f.write(data)
                        _font_state["path"] = "/tmp/cardfont.ttf"
                        return
                except Exception:
                    continue
    except Exception:
        pass


def _fold(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c)).replace("đ", "d").replace("Đ", "D")


def _font(size: int):
    if _font_state["path"]:
        try:
            return ImageFont.truetype(_font_state["path"], size), True
        except Exception:
            pass
    try:
        return ImageFont.load_default(size), False
    except TypeError:
        return ImageFont.load_default(), False


def make_card_gif(avatar_bytes: bytes, title: str, name: str, sub: str, hue: float) -> bytes:
    """Tạo card GIF động: nền gradient đổi màu, sao lấp lánh, avatar tròn có vòng sáng nhấp nháy, chữ có bóng."""
    W, H, N = CARD_W, CARD_H, CARD_FRAMES
    av = Image.open(io.BytesIO(avatar_bytes)).convert("RGBA").resize((136, 136))
    mask = Image.new("L", (136, 136), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, 135, 135), fill=255)
    f_title, vi1 = _font(40)
    f_name, vi2 = _font(34)
    f_sub, vi3 = _font(21)
    if not (vi1 and vi2 and vi3):
        title, name, sub = _fold(title), _fold(name), _fold(sub)
    max_w = W - 24 - 224 - 12
    probe = ImageDraw.Draw(Image.new("RGB", (4, 4)))
    size = 34
    while probe.textlength(name, font=f_name) > max_w and size > 16:
        size -= 2
        f_name, _ = _font(size)
    while len(name) > 3 and probe.textlength(name, font=f_name) > max_w:
        name = name[:-2] + "…"
    rng = random.Random(name)
    stars = [(rng.randrange(W), rng.randrange(H), rng.random() * 6.28, rng.choice((2, 3, 4))) for _ in range(28)]
    panel = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(panel).rounded_rectangle((204, 30, W - 22, H - 30), 26, fill=(0, 0, 0, 95))
    cx, cy = 106, H // 2
    frames = []
    for t in range(N):
        ph = t / N
        h = (hue + 0.10 * math.sin(ph * 2 * math.pi)) % 1
        c1 = tuple(int(v * 255) for v in colorsys.hsv_to_rgb(h, 0.65, 0.62))
        c2 = tuple(int(v * 255) for v in colorsys.hsv_to_rgb((h + 0.09) % 1, 0.80, 0.24))
        img = Image.new("RGB", (W, H))
        d = ImageDraw.Draw(img)
        for y in range(H):
            k = y / (H - 1)
            d.line([(0, y), (W, y)], fill=tuple(int(c1[j] * (1 - k) + c2[j] * k) for j in range(3)))
        for sx, sy, sp, ss in stars:
            a = 0.5 + 0.5 * math.sin(ph * 4 * math.pi + sp)
            if a > 0.35:
                r = ss * a
                d.ellipse((sx - r, sy - r, sx + r, sy + r), fill=(255, 255, 255))
                if ss >= 3 and a > 0.8:
                    d.line([(sx - 7, sy), (sx + 7, sy)], fill=(255, 255, 255), width=1)
                    d.line([(sx, sy - 7), (sx, sy + 7)], fill=(255, 255, 255), width=1)
        img = Image.alpha_composite(img.convert("RGBA"), panel)
        d = ImageDraw.Draw(img)
        ring = 78 + 4 * math.sin(ph * 2 * math.pi)
        d.ellipse((cx - ring, cy - ring, cx + ring, cy + ring), outline=(255, 255, 255, 235), width=4)
        d.ellipse((cx - 71, cy - 71, cx + 71, cy + 71), fill=(255, 255, 255, 255))
        img.paste(av, (cx - 68, cy - 68), mask)
        for text, font, y, fill in ((title, f_title, 40, (255, 232, 140)), (name, f_name, 100, (255, 255, 255)), (sub, f_sub, 160, (225, 232, 255))):
            d.text((227, y + 2), text, font=font, fill=(0, 0, 0, 150))
            d.text((225, y), text, font=font, fill=fill)
        frames.append(img.convert("RGB"))
    adaptive = getattr(getattr(Image, "Palette", Image), "ADAPTIVE")
    pal = [f.convert("P", palette=adaptive, colors=112) for f in frames]
    buf = io.BytesIO()
    pal[0].save(buf, format="GIF", save_all=True, append_images=pal[1:], duration=80, loop=0, optimize=False, disposal=1)
    return buf.getvalue()


# ----------------------------------------------------------------------------
# GỬI THÔNG BÁO VÀO / RỜI
# ----------------------------------------------------------------------------
_welcome_times: dict = defaultdict(deque)
WELCOME_COLORS = [discord.Color.green(), discord.Color.teal(), discord.Color.blurple(), discord.Color.magenta(), discord.Color.gold()]


def _pick_gif(pool: str) -> Optional[str]:
    urls = [u for u in (pool or "").split("|") if u.startswith("http")]
    return random.choice(urls) if urls else None


async def _greeting_media(member: discord.Member, c: dict, kind: str, title: str, sub: str, hue: float):
    """Trả (file, url_ảnh) — card GIF động tự tạo, GIF tùy chỉnh, hoặc (None, None)."""
    style = c["welcome_style"] if kind == "welcome" else c["bye_style"]
    pool = c["welcome_gifs"] if kind == "welcome" else c["bye_gifs"]
    if style == "gif" and _pick_gif(pool):
        return None, _pick_gif(pool)
    if style in ("card", "gif") and PIL_OK:
        try:
            await ensure_font()
            avatar = await member.display_avatar.replace(size=128, format="png").read()
            data = await asyncio.to_thread(make_card_gif, avatar, title, member.display_name, sub, hue)
            return discord.File(io.BytesIO(data), filename=f"{kind}.gif"), f"attachment://{kind}.gif"
        except Exception as e:
            print(f"[CARD] {e}")
    return None, None


def _span(seconds: float) -> str:
    d, rem = divmod(int(seconds), 86400)
    h = rem // 3600
    return f"{d} ngày {h} giờ" if d else (f"{h} giờ {rem % 3600 // 60} phút" if h else f"{rem // 60} phút")


async def send_welcome(member: discord.Member, inviter=None, inviter_count: int = 0, preview: bool = False, channel=None):
    guild = member.guild
    c = await cfg(guild.id)
    if c["welcome_style"] == "tat" and not preview:
        return
    ch = channel or (guild.get_channel(c["welcome_channel"]) if c["welcome_channel"] else None)
    if not isinstance(ch, discord.TextChannel):
        return
    if not preview:
        now = time.monotonic()
        dq = _welcome_times[guild.id]
        dq.append(now)
        while dq and now - dq[0] > 15:
            dq.popleft()
        if c["raid_mode"] == 1 or len(dq) > 6:  # raid / vào ồ ạt: không spam kênh
            return
    count = guild.member_count or 0
    created = int(member.created_at.timestamp())
    new_acc = (discord.utils.utcnow() - member.created_at).days < 7
    default = "Chào {user} đã ghé **{server}**! 🎊\nChúc bạn có những giây phút thật vui vẻ ở đây."
    text = (c["welcome_text"] or default).replace("{user}", member.mention).replace("{server}", guild.name).replace("{count}", f"{count:,}")
    e = discord.Embed(title=f"🎉 CHÀO MỪNG {member.display_name}!"[:256], description=text[:3800], color=random.choice(WELCOME_COLORS), timestamp=discord.utils.utcnow())
    e.set_thumbnail(url=member.display_avatar.url)
    e.add_field(name="🆔 Tài khoản", value=f"<t:{created}:R>" + (" ⚠️ mới tạo!" if new_acc else ""), inline=True)
    e.add_field(name="👥 Thành viên thứ", value=f"**#{count:,}**", inline=True)
    e.add_field(name="📨 Mời bởi", value=f"{inviter.mention} (**{inviter_count}** lượt mời)" if inviter else "Link tùy chỉnh / không rõ", inline=True)
    role = guild.get_role(c["verify_role"]) if c["verify_role"] else None
    if role and c["verify_channel"] and role not in member.roles:
        e.add_field(name="✅ Bước tiếp theo", value=f"Hãy xác thực tại <#{c['verify_channel']}> để mở toàn bộ kênh!", inline=False)
    file, url = await _greeting_media(member, c, "welcome", "WELCOME!", f"Thanh vien thu #{count:,}", random.random())
    if url:
        e.set_image(url=url)
    e.set_footer(text=guild.name, icon_url=guild.icon.url if guild.icon else None)
    kw = {"embed": e, "content": member.mention, "allowed_mentions": discord.AllowedMentions(users=True)}
    if file:
        kw["file"] = file
    msg = await safe_send(ch, **kw)
    if msg:
        for emoji in ("👋", "🎉"):
            try:
                await msg.add_reaction(emoji)
            except discord.HTTPException:
                break
    if not preview and count and count % 100 == 0:
        m = discord.Embed(title="🎊 CỘT MỐC MỚI!", description=f"**{guild.name}** vừa đạt **{count:,} thành viên**! Cảm ơn mọi người đã đồng hành 💖", color=discord.Color.gold())
        await safe_send(ch, embed=m)


async def leave_reason(member: discord.Member) -> str:
    guild = member.guild
    if guild.me and guild.me.guild_permissions.view_audit_log:
        await asyncio.sleep(1.0)
        for action, label in ((discord.AuditLogAction.kick, "👢 Bị kick"), (discord.AuditLogAction.ban, "🔨 Bị ban")):
            try:
                async for entry in guild.audit_logs(limit=3, action=action):
                    if entry.target and entry.target.id == member.id and (discord.utils.utcnow() - entry.created_at).total_seconds() < 15:
                        return f"{label}" + (f" bởi {entry.user.mention}" if entry.user else "") + (f" — {entry.reason}" if entry.reason else "")
            except discord.HTTPException:
                break
    return "🚪 Tự rời server"


async def send_goodbye(member: discord.Member, preview: bool = False, channel=None):
    guild = member.guild
    c = await cfg(guild.id)
    if c["bye_style"] == "tat" and not preview:
        return
    ch = channel or (guild.get_channel(c["goodbye_channel"]) if c["goodbye_channel"] else None)
    if not isinstance(ch, discord.TextChannel):
        return
    count = guild.member_count or 0
    default = "**{user}** đã rời **{server}**. Hẹn gặp lại bạn nhé! 👋"
    text = (c["bye_text"] or default).replace("{user}", member.display_name).replace("{server}", guild.name).replace("{count}", f"{count:,}")
    e = discord.Embed(title=f"😢 {member.display_name} ĐÃ RỜI SERVER"[:256], description=text[:3800], color=discord.Color.from_rgb(237, 100, 120), timestamp=discord.utils.utcnow())
    e.set_thumbnail(url=member.display_avatar.url)
    if member.joined_at:
        e.add_field(name="⏳ Đã ở lại", value=_span((discord.utils.utcnow() - member.joined_at).total_seconds()), inline=True)
    roles = [r.name for r in sorted(member.roles, key=lambda r: r.position, reverse=True) if not r.is_default()][:3]
    e.add_field(name="🎭 Vai trò", value=", ".join(roles) or "Không có", inline=True)
    e.add_field(name="👥 Còn lại", value=f"**{count:,}** thành viên", inline=True)
    e.add_field(name="📌 Lý do", value="🚪 Tự rời server" if preview else await leave_reason(member), inline=False)
    file, url = await _greeting_media(member, c, "bye", "GOODBYE", f"Con lai {count:,} thanh vien", 0.98)
    if url:
        e.set_image(url=url)
    e.set_footer(text=guild.name, icon_url=guild.icon.url if guild.icon else None)
    kw = {"embed": e}
    if file:
        kw["file"] = file
    await safe_send(ch, **kw)


async def on_member_join_invite(member: discord.Member):
    """Theo dõi ai mời → rồi gửi thông báo chào mừng (kèm người mời nếu biết)."""
    guild = member.guild
    inviter, n = None, 0
    if not member.bot and guild.me and guild.me.guild_permissions.manage_guild:
        old = _invites.get(guild.id)
        if old is None:
            await cache_invites(guild)
        else:
            try:
                current = await guild.invites()
            except discord.HTTPException:
                current = None
            if current is not None:
                used = next((inv for inv in current if (inv.uses or 0) > old.get(inv.code, 0)), None)
                _invites[guild.id] = {inv.code: inv.uses or 0 for inv in current}
                if used and used.inviter:
                    inviter = used.inviter
                    await inv_add(guild.id, inviter.id, member.id, used.code)
                    n = await inv_count(guild.id, inviter.id)
                    await log(guild, "📨 Thành viên mới vào bằng lời mời",
                              f"{member.mention} vào bằng link `{used.code}` của {inviter.mention}.\nNgười này đã mời tổng cộng **{n}** người.", discord.Color.green())
    if member.bot:
        c = await cfg(guild.id)
        ch = guild.get_channel(c["welcome_channel"]) if c["welcome_channel"] else None
        if isinstance(ch, discord.TextChannel):
            await safe_send(ch, embed=discord.Embed(title="🤖 BOT MỚI", description=f"{member.mention} vừa được thêm vào server.", color=discord.Color.light_grey()))
        return
    await send_welcome(member, inviter, n)


async def on_member_update_boost(before: discord.Member, after: discord.Member):
    if before.premium_since is not None or after.premium_since is None:
        return
    guild = after.guild
    c = await cfg(guild.id)
    ch = guild.get_channel(c["welcome_channel"]) if c["welcome_channel"] else guild.system_channel
    if not isinstance(ch, discord.TextChannel):
        return
    e = discord.Embed(title="💎 SERVER ĐƯỢC BOOST!", description=f"Cảm ơn {after.mention} đã boost **{guild.name}**! 🚀💖\nServer hiện có **{guild.premium_subscription_count}** lượt boost.",
                      color=discord.Color.from_rgb(255, 115, 250), timestamp=discord.utils.utcnow())
    e.set_thumbnail(url=after.display_avatar.url)
    gif = _pick_gif(c["welcome_gifs"])
    if gif:
        e.set_image(url=gif)
    await safe_send(ch, content=after.mention, embed=e, allowed_mentions=discord.AllowedMentions(users=True))


# ----------------------------------------------------------------------------
# CẤU HÌNH THÔNG BÁO VÀO / RỜI
# ----------------------------------------------------------------------------
GREET_KIND = [app_commands.Choice(name="Chào mừng (khi có người vào)", value="welcome"), app_commands.Choice(name="Tạm biệt (khi có người rời)", value="bye")]


@cauhinh.command(name="kieuchao", description="Chọn kiểu thông báo khi có người vào/rời: card GIF động, GIF riêng, chỉ chữ, tắt")
@app_commands.describe(loai="Vào hay rời server", kieu="Kiểu hiển thị")
@app_commands.choices(loai=GREET_KIND, kieu=[
    app_commands.Choice(name="🎞️ Card GIF động tự tạo (avatar + tên bạn)", value="card"),
    app_commands.Choice(name="🖼️ GIF/ảnh tùy chỉnh của server", value="gif"),
    app_commands.Choice(name="📝 Chỉ embed có icon, không ảnh", value="embed"),
    app_commands.Choice(name="🔕 Tắt thông báo", value="tat"),
])
async def c_greet_style(i: discord.Interaction, loai: app_commands.Choice[str], kieu: app_commands.Choice[str]):
    await set_cfg(i.guild.id, "welcome_style" if loai.value == "welcome" else "bye_style", kieu.value)
    note = "\nDùng `/cauhinh gif` để thêm GIF của bạn." if kieu.value == "gif" else ("\n⚠️ Máy chủ chưa cài Pillow nên sẽ dùng embed thường." if kieu.value == "card" and not PIL_OK else "")
    await i.response.send_message(f"✅ {loai.name}: **{kieu.name}**{note}\nThử ngay bằng `/cauhinh xemthu`.", ephemeral=True)


@cauhinh.command(name="gif", description="Thêm/xóa GIF cho thông báo vào/rời (bot chọn ngẫu nhiên một ảnh)")
@app_commands.describe(loai="Vào hay rời server", hanh_dong="Thêm, xóa hoặc xem danh sách", link="Link ảnh/GIF trực tiếp (kết thúc .gif/.png) hoặc link Discord CDN")
@app_commands.choices(loai=GREET_KIND, hanh_dong=[app_commands.Choice(name="Thêm", value="add"), app_commands.Choice(name="Xóa", value="remove"),
                                                  app_commands.Choice(name="Xem danh sách", value="list"), app_commands.Choice(name="Xóa hết", value="clear")])
async def c_greet_gif(i: discord.Interaction, loai: app_commands.Choice[str], hanh_dong: app_commands.Choice[str], link: Optional[str] = None):
    key = "welcome_gifs" if loai.value == "welcome" else "bye_gifs"
    c = await cfg(i.guild.id)
    urls = [u for u in c[key].split("|") if u]
    if hanh_dong.value == "list":
        await i.response.send_message(("\n".join(f"`{n}.` {u}" for n, u in enumerate(urls, 1)) or "Chưa có GIF nào.")[:1900], ephemeral=True)
        return
    if hanh_dong.value == "clear":
        await set_cfg(i.guild.id, key, None)
        await i.response.send_message("🧹 Đã xóa hết GIF.", ephemeral=True)
        return
    link = (link or "").strip()
    if not link.startswith(("http://", "https://")) or len(link) > 300 or "|" in link:
        await i.response.send_message("Hãy dán một link hợp lệ (bắt đầu bằng http).", ephemeral=True)
        return
    if re.search(r"tenor\.com/view|giphy\.com/gifs/|imgur\.com/(a|gallery)/", link):
        await i.response.send_message("❌ Đó là link *trang web*, Discord không hiển thị được. Hãy dùng link GIF trực tiếp (kết thúc `.gif`) — hoặc tải GIF lên một kênh Discord rồi chuột phải → *Sao chép liên kết*.", ephemeral=True)
        return
    if hanh_dong.value == "add":
        if len(urls) >= 10:
            await i.response.send_message("Tối đa 10 GIF mỗi loại.", ephemeral=True)
            return
        if link not in urls:
            urls.append(link)
    else:
        urls = [u for u in urls if u != link]
    await set_cfg(i.guild.id, key, "|".join(urls) or None)
    await i.response.send_message(f"✅ Đã cập nhật ({len(urls)} GIF). Nhớ chọn kiểu GIF bằng `/cauhinh kieuchao`.", ephemeral=True)


@cauhinh.command(name="loitambiet", description="Đặt lời tạm biệt ({user} {server} {count}); bỏ trống để dùng mặc định")
async def c_bye_text(i: discord.Interaction, noi_dung: Optional[str] = None):
    await set_cfg(i.guild.id, "bye_text", noi_dung[:1000] if noi_dung else None)
    await i.response.send_message("✅ Đã cập nhật lời tạm biệt." if noi_dung else "✅ Đã dùng lại lời tạm biệt mặc định.", ephemeral=True)


@cauhinh.command(name="xemthu", description="Gửi thử thông báo vào/rời bằng chính bạn vào kênh này để xem giao diện")
@app_commands.choices(loai=GREET_KIND)
async def c_greet_preview(i: discord.Interaction, loai: app_commands.Choice[str]):
    if not isinstance(i.channel, discord.TextChannel) or not isinstance(i.user, discord.Member):
        await i.response.send_message("Hãy dùng lệnh trong một kênh chat của server.", ephemeral=True)
        return
    await i.response.send_message("⏳ Đang tạo bản xem thử...", ephemeral=True)
    if loai.value == "welcome":
        await send_welcome(i.user, inviter=i.client.user, inviter_count=7, preview=True, channel=i.channel)
    else:
        await send_goodbye(i.user, preview=True, channel=i.channel)
    await i.edit_original_response(content="✅ Đã gửi bản xem thử vào kênh này (đây chỉ là bản thử, không ảnh hưởng thành viên thật).")


async def setup_v5(bot):
    bot.add_listener(on_member_update_boost, "on_member_update")
    if PIL_OK:
        bot.spawn(ensure_font())  # tải sẵn font để lần chào đầu tiên không bị chậm


# ============================================================================
# LÕI BOT: SAO LƯU TỰ ĐỘNG, TỰ KẾT NỐI, ĐỒNG BỘ LỆNH, SỰ KIỆN
# ============================================================================
START_TIME = time.time()
BACKUP_CHANNEL_ID = int(os.environ.get("BACKUP_CHANNEL_ID", "0") or 0)
BACKUP_MINUTES = max(10, int(float(os.environ.get("BACKUP_HOURS", "6")) * 60))
BACKUP_DIR = os.path.join(os.path.dirname(os.path.abspath(DB_FILE)), "backups")
SYNC_HASH_FILE = os.path.join(os.path.dirname(os.path.abspath(DB_FILE)), ".command_sync_hash")
SELF_URL = os.environ.get("RENDER_EXTERNAL_URL") or os.environ.get("SELF_URL") or ""

intents = discord.Intents.default()
intents.message_content = True
intents.members = True
intents.voice_states = True


def commands_signature(tree: app_commands.CommandTree) -> str:
    parts = []
    for cmd in tree.walk_commands():
        params = []
        for p in getattr(cmd, "parameters", []):
            choices = ",".join(c.name for c in (getattr(p, "choices", None) or []))
            params.append(f"{p.name}:{getattr(p.type, 'value', p.type)}:{p.required}:{p.description}:{choices}:"
                          f"{getattr(p, 'min_value', None)}:{getattr(p, 'max_value', None)}")
        parts.append(f"{cmd.qualified_name}|{cmd.description}|{';'.join(params)}")
    return hashlib.sha256("\n".join(sorted(parts)).encode()).hexdigest()


class ServerBot(commands.Bot):
    def __init__(self):
        super().__init__(command_prefix="!", intents=intents, help_command=None,
                         allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True))
        self.start_time = datetime.datetime.now(datetime.timezone.utc)
        self.bg_tasks: set = set()
        self.last_backup = "chưa có"
        self._ready_once = False

    # ---- khởi động ----
    async def setup_hook(self):
        await self.restore_if_needed()
        for setup in (setup_panels, setup_guard, setup_admin, setup_config, setup_voice, setup_economy, setup_community, setup_extra, setup_v3, setup_v4, setup_v5):
            await setup(self)
        self.maintenance_loop.start()
        self.backup_loop.start()
        if SELF_URL:
            self.keepalive_loop.start()
        await self.sync_commands()

    def spawn(self, coro):
        task = asyncio.create_task(coro)
        self.bg_tasks.add(task)
        task.add_done_callback(self.bg_tasks.discard)
        return task

    async def sync_commands(self, force: bool = False) -> int:
        """Chỉ đồng bộ khi danh sách lệnh thay đổi (tránh bị Discord giới hạn). Lệnh cũ không còn sẽ tự bị xóa."""
        sig = commands_signature(self.tree)
        last = ""
        if os.path.exists(SYNC_HASH_FILE):
            try:
                with open(SYNC_HASH_FILE, "r", encoding="utf-8") as f:
                    last = f.read().strip()
            except OSError:
                pass
        if not force and sig == last:
            print("Slash Commands không đổi — bỏ qua đồng bộ.")
            return len(self.tree.get_commands())
        try:
            synced = await self.tree.sync()
            try:
                with open(SYNC_HASH_FILE, "w", encoding="utf-8") as f:
                    f.write(sig)
            except OSError:
                pass
            print(f"Đã đồng bộ {len(synced)} lệnh lên Discord.")
            return len(synced)
        except discord.HTTPException as e:
            print(f"[LỖI] Đồng bộ lệnh thất bại: {e}")
            return 0

    # ---- sao lưu & khôi phục ----
    def backup_info(self) -> str:
        return f"{self.last_backup} • mỗi {BACKUP_MINUTES // 60}h" + (" • lên Discord ✅" if BACKUP_CHANNEL_ID else " • chỉ lưu đĩa")

    async def backup_now(self, upload: bool = True):
        try:
            os.makedirs(BACKUP_DIR, exist_ok=True)
            path = os.path.join(BACKUP_DIR, f"backup_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.db")
            await run(backup_sync, path)
            files = sorted(f for f in os.listdir(BACKUP_DIR) if f.startswith("backup_"))
            for old in files[:-5]:
                try:
                    os.remove(os.path.join(BACKUP_DIR, old))
                except OSError:
                    pass
            self.last_backup = datetime.datetime.now().strftime("%d/%m %H:%M")
            if upload and BACKUP_CHANNEL_ID and os.path.getsize(path) < 24 * 1024 * 1024:
                try:
                    ch = self.get_channel(BACKUP_CHANNEL_ID) or await self.fetch_channel(BACKUP_CHANNEL_ID)
                    await ch.send(f"💾 Sao lưu tự động • {self.last_backup}", file=discord.File(path, filename=os.path.basename(path)))
                except Exception as e:
                    print(f"[SAO LƯU] Không gửi được lên kênh Discord: {e}")
            return path
        except Exception as e:
            print(f"[SAO LƯU] Lỗi: {e}")
            return None

    async def restore_if_needed(self):
        """Nếu DB trống (vd. Render xóa đĩa khi deploy) và có kênh sao lưu => tự khôi phục từ bản backup mới nhất."""
        if not BACKUP_CHANNEL_ID:
            return
        try:
            if not await run(is_fresh_sync):
                return
            ch = await self.fetch_channel(BACKUP_CHANNEL_ID)
            async for msg in ch.history(limit=50):
                for att in msg.attachments:
                    if att.filename.startswith("backup_") and att.filename.endswith(".db"):
                        data = await att.read()
                        await run(restore_bytes_sync, data)
                        print(f"✅ Đã khôi phục dữ liệu từ bản sao lưu {att.filename}")
                        return
            print("Không tìm thấy bản sao lưu nào để khôi phục.")
        except Exception as e:
            print(f"[KHÔI PHỤC] Lỗi: {e}")

    # ---- tác vụ nền ----
    @tasks.loop(seconds=15)
    async def maintenance_loop(self):
        """Nhắc nhở đến hạn + Giveaway hết giờ."""
        try:
            now = int(time.time())
            for rid, uid, cid, text in await rem_due(now):
                await rem_done(rid)
                user = self.get_user(uid) or await self.fetch_user(uid)
                try:
                    await user.send(f"⏰ **NHẮC NHỞ**: {text}")
                except discord.HTTPException:
                    ch = self.get_channel(cid) if cid else None
                    if ch:
                        await safe_send(ch, f"⏰ {user.mention}, tới giờ rồi: **{text}**")
            for mid in await ga_due(now):
                await finish_giveaway(self, mid)
            await run_scheduled_jobs(self, now)
            await maybe_flush()
        except Exception as e:
            print(f"[NỀN] Lỗi: {e}")

    @maintenance_loop.before_loop
    async def _before_maintenance(self):
        await self.wait_until_ready()

    @tasks.loop(minutes=BACKUP_MINUTES)
    async def backup_loop(self):
        if self.backup_loop.current_loop == 0:
            return
        await self.backup_now()

    @backup_loop.before_loop
    async def _before_backup(self):
        await self.wait_until_ready()

    @tasks.loop(minutes=8)
    async def keepalive_loop(self):
        """Tự ping chính mình để Render không cho bot ngủ (gói miễn phí)."""
        try:
            async with aiohttp.ClientSession() as s:
                async with s.get(f"{SELF_URL.rstrip('/')}/health", timeout=aiohttp.ClientTimeout(total=15)) as r:
                    await r.read()
        except Exception as e:
            print(f"[KEEPALIVE] {e}")

    @keepalive_loop.before_loop
    async def _before_keepalive(self):
        await self.wait_until_ready()


bot = ServerBot()


@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    async def reply(text: str, public: bool = False):
        try:
            if interaction.response.is_done():
                await interaction.followup.send(text, ephemeral=not public)
            else:
                await interaction.response.send_message(text, ephemeral=not public)
        except discord.HTTPException:
            pass

    if isinstance(error, AdminOnly):
        return
    if isinstance(error, app_commands.MissingPermissions):
        await reply(roast_line(interaction.user), public=True)
        return
    if isinstance(error, app_commands.BotMissingPermissions):
        await reply("Bot thiếu quyền thực hiện hành động này (kiểm tra quyền và vị trí Role của bot).")
        return
    if isinstance(error, app_commands.CommandOnCooldown):
        await reply(f"⏳ Đợi {error.retry_after:.0f} giây nữa rồi thử lại.")
        return
    original = getattr(error, "original", error)
    if isinstance(original, discord.Forbidden):
        await reply("❌ Bot thiếu quyền hoặc Role của Bot thấp hơn đối tượng. Hãy kéo Role Bot lên cao nhất.")
        return
    print(f"[LỖI LỆNH] {type(original).__name__}: {original}")
    await report_error(interaction, original)
    await reply(f"Đã xảy ra lỗi: `{original}`")


@bot.event
async def on_ready():
    print(f"Bot {bot.user} đã online!")
    if not bot._ready_once:
        bot._ready_once = True
        await cleanup_temp_rooms()
        bot.spawn(bot.backup_now(upload=False))
    try:
        await bot.change_presence(activity=discord.Game(name="/menu | Quản lý • Voice • Game"))
    except discord.HTTPException:
        pass


@bot.event
async def on_member_join(member: discord.Member):
    c = await cfg(member.guild.id)
    if c["auto_role"] and not c["verify_role"]:
        role = member.guild.get_role(c["auto_role"])
        if role:
            try:
                await member.add_roles(role, reason="Auto role thành viên mới")
            except discord.HTTPException:
                pass
    # Lời chào (kèm người mời, GIF động) được gửi bởi on_member_join_invite trong khối V5


@bot.event
async def on_member_remove(member: discord.Member):
    await send_goodbye(member)


@bot.event
async def on_member_ban(guild: discord.Guild, user: discord.User):
    await log(guild, "Thành viên bị Ban", f"Người dùng: **{user}** (`{user.id}`)", discord.Color.dark_red())


@bot.event
async def on_message_delete(message: discord.Message):
    if not message.guild or message.author.bot:
        return
    c = await cfg(message.guild.id)
    if c["log_channel"] and message.channel.id != c["log_channel"]:
        content = message.content[:500] if message.content else "[Không có chữ / có file đính kèm]"
        await log(message.guild, "Tin nhắn bị xóa", f"Tác giả: {message.author.mention}\nKênh: {message.channel.mention}\nNội dung: `{content}`",
                  discord.Color.orange())


@bot.event
async def on_message_edit(before: discord.Message, after: discord.Message):
    if not after.guild or after.author.bot or before.content == after.content:
        return
    c = await cfg(after.guild.id)
    if c["log_channel"] and after.channel.id != c["log_channel"]:
        await log(after.guild, "Tin nhắn được sửa",
                  f"Tác giả: {after.author.mention}\nKênh: {after.channel.mention}\nTrước: `{(before.content or '')[:300]}`\nSau: `{(after.content or '')[:300]}`",
                  discord.Color.blue())


# ============================================================================
# WEB SERVER (HEALTHCHECK CHO RENDER) + KHỞI CHẠY
# ============================================================================
app = Flask(__name__)
logging.getLogger("werkzeug").setLevel(logging.ERROR)


@app.route("/health")
def health():
    return f"OK • uptime {int(time.time() - START_TIME)}s", 200


@app.route("/api/stats")
def api_stats():
    return jsonify(live_stats())


@app.route("/")
def dashboard():
    try:
        return render_dashboard()
    except Exception as ex:
        return f"Bot đang khởi động... ({ex})", 200


@app.route("/bangvang/<int:gid>")
def board_page(gid):
    try:
        return render_board(gid)
    except Exception as ex:
        return f"Lỗi: {ex}", 500


def run_flask():
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)), debug=False, use_reloader=False)


if __name__ == "__main__":
    threading.Thread(target=run_flask, daemon=True).start()
    TOKEN = os.getenv("DISCORD_TOKEN")
    if TOKEN:
        bot.run(TOKEN)
    else:
        print("Lỗi: Thiếu biến môi trường DISCORD_TOKEN!")
