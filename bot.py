import os
import re
import sys
import time
import hashlib
import logging
import threading
import asyncio
import sqlite3
import random
import string
import datetime
from collections import defaultdict, deque
import discord
from discord.ext import commands
from discord import app_commands
from discord.ui import Button, View, Modal, TextInput, Select
from flask import Flask
import yt_dlp

import admin_tools  # Bộ công cụ /admin, /baove + anti-nuke/raid/mention/spam

# =============================================================================
# 1. WEB SERVER FLASK (HEALTHCHECK CHO RENDER)
# =============================================================================
app = Flask(__name__)
logging.getLogger("werkzeug").setLevel(logging.ERROR)


@app.route("/")
@app.route("/health")
def home():
    return "Bot Discord V16 đang hoạt động!", 200


def run_flask():
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)


# =============================================================================
# 2. DATABASE SQLITE (WAL MODE)
# =============================================================================
DEFAULT_DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot_database.db")
DB_FILE = os.environ.get("DB_PATH", DEFAULT_DB)
db_lock = asyncio.Lock()

ALLOWED_CONFIG_KEYS = {
    "welcome_channel", "goodbye_channel", "auto_role", "verify_role", "verify_channel",
    "trap_channel", "log_channel", "ticket_category", "ticket_roles", "self_roles",
    "app_channel", "staff_role", "temp_voice_channel", "badwords", "antilink",
    "antilink_mode", "antilink_channels", "allowlink_channels", "antispam",
    "antispam_mode", "antispam_channels", "allowspam_channels", "antinuke",
}

USER_FIELDS = {"xu", "warns", "xp", "level", "title", "afk_reason", "last_daily"}


def _connect_db() -> sqlite3.Connection:
    parent = os.path.dirname(os.path.abspath(DB_FILE))
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(DB_FILE, timeout=15.0)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


def _parse_id_list(raw) -> list[int]:
    if not raw:
        return []
    result = []
    for part in str(raw).split(","):
        part = part.strip()
        if part.isdigit():
            val = int(part)
            if val not in result:
                result.append(val)
    return result


def _serialize_id_list(ids: list[int]) -> str:
    return ",".join(str(x) for x in ids)


def _init_db_sync():
    conn = _connect_db()
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS config (
            guild_id INTEGER PRIMARY KEY,
            welcome_channel INTEGER, goodbye_channel INTEGER, auto_role INTEGER,
            verify_role INTEGER, verify_channel INTEGER, trap_channel INTEGER,
            log_channel INTEGER, ticket_category INTEGER,
            ticket_roles TEXT DEFAULT '', self_roles TEXT DEFAULT '',
            app_channel INTEGER, staff_role INTEGER, temp_voice_channel INTEGER,
            badwords TEXT,
            antilink INTEGER DEFAULT 1, antilink_mode TEXT DEFAULT 'all',
            antilink_channels TEXT DEFAULT '', allowlink_channels TEXT DEFAULT '',
            antispam INTEGER DEFAULT 1, antispam_mode TEXT DEFAULT 'all',
            antispam_channels TEXT DEFAULT '', allowspam_channels TEXT DEFAULT '',
            antinuke INTEGER DEFAULT 1
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            xu INTEGER DEFAULT 1000, warns INTEGER DEFAULT 0, xp INTEGER DEFAULT 0,
            level INTEGER DEFAULT 1, title TEXT DEFAULT 'Thành Viên',
            afk_reason TEXT, last_daily INTEGER DEFAULT 0
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS tickets (
            channel_id INTEGER PRIMARY KEY, guild_id INTEGER, owner_id INTEGER, created_at TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS applications (
            app_id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER, user_id INTEGER,
            discord_name TEXT, age TEXT, reason TEXT, contribution TEXT, free_time TEXT,
            status TEXT DEFAULT 'pending', created_at TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS giveaways (
            message_id INTEGER PRIMARY KEY, guild_id INTEGER, prize TEXT, host_id INTEGER,
            entries TEXT DEFAULT '', ended INTEGER DEFAULT 0
        )
    """)

    cur.execute("PRAGMA table_info(config)")
    cfg_cols = {row[1] for row in cur.fetchall()}
    migrations = {
        "verify_role": "INTEGER", "verify_channel": "INTEGER", "trap_channel": "INTEGER",
        "log_channel": "INTEGER", "ticket_category": "INTEGER",
        "ticket_roles": "TEXT DEFAULT ''", "self_roles": "TEXT DEFAULT ''",
        "app_channel": "INTEGER", "staff_role": "INTEGER", "temp_voice_channel": "INTEGER",
        "antilink_mode": "TEXT DEFAULT 'all'", "antilink_channels": "TEXT DEFAULT ''",
        "allowlink_channels": "TEXT DEFAULT ''", "antispam": "INTEGER DEFAULT 1",
        "antispam_mode": "TEXT DEFAULT 'all'", "antispam_channels": "TEXT DEFAULT ''",
        "allowspam_channels": "TEXT DEFAULT ''", "antinuke": "INTEGER DEFAULT 1",
    }
    for col, decl in migrations.items():
        if col not in cfg_cols:
            cur.execute(f"ALTER TABLE config ADD COLUMN {col} {decl}")

    cur.execute("PRAGMA table_info(users)")
    usr_cols = {row[1] for row in cur.fetchall()}
    if "afk_reason" not in usr_cols:
        cur.execute("ALTER TABLE users ADD COLUMN afk_reason TEXT")
    if "last_daily" not in usr_cols:
        cur.execute("ALTER TABLE users ADD COLUMN last_daily INTEGER DEFAULT 0")

    conn.commit()
    conn.close()


_init_db_sync()

DEFAULT_BADWORDS = "dm,vl,vcl,cc,ngu,loz,cac"


def _get_config_sync(guild_id: int) -> dict:
    conn = _connect_db()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT welcome_channel, goodbye_channel, auto_role, verify_role, verify_channel,
               trap_channel, log_channel, ticket_category, ticket_roles, self_roles,
               app_channel, staff_role, temp_voice_channel, badwords, antilink,
               antilink_mode, antilink_channels, allowlink_channels, antispam,
               antispam_mode, antispam_channels, allowspam_channels, antinuke
        FROM config WHERE guild_id = ?
        """,
        (guild_id,),
    )
    row = cur.fetchone()
    if not row:
        cur.execute(
            "INSERT OR IGNORE INTO config (guild_id, ticket_roles, self_roles, badwords, antilink, antilink_mode, "
            "antilink_channels, allowlink_channels, antispam, antispam_mode, antispam_channels, allowspam_channels, antinuke) "
            "VALUES (?, '', '', ?, 1, 'all', '', '', 1, 'all', '', '', 1)",
            (guild_id, DEFAULT_BADWORDS),
        )
        conn.commit()
        row = (None, None, None, None, None, None, None, None, "", "", None, None, None,
               DEFAULT_BADWORDS, 1, "all", "", "", 1, "all", "", "", 1)
    conn.close()

    words = [w.strip().lower() for w in (row[13] or "").split(",") if w.strip()]
    return {
        "welcome_channel": row[0], "goodbye_channel": row[1], "auto_role": row[2],
        "verify_role": row[3], "verify_channel": row[4], "trap_channel": row[5],
        "log_channel": row[6], "ticket_category": row[7],
        "ticket_roles": _parse_id_list(row[8]), "self_roles": _parse_id_list(row[9]),
        "app_channel": row[10], "staff_role": row[11], "temp_voice_channel": row[12],
        "badwords": words,
        "antilink": int(row[14] if row[14] is not None else 1),
        "antilink_mode": row[15] or "all",
        "antilink_channels": _parse_id_list(row[16]),
        "allowlink_channels": _parse_id_list(row[17]),
        "antispam": int(row[18] if row[18] is not None else 1),
        "antispam_mode": row[19] or "all",
        "antispam_channels": _parse_id_list(row[20]),
        "allowspam_channels": _parse_id_list(row[21]),
        "antinuke": int(row[22] if row[22] is not None else 1),
    }


def _update_config_sync(guild_id: int, key: str, value):
    if key not in ALLOWED_CONFIG_KEYS:
        raise ValueError(f"Cột cấu hình không hợp lệ: {key}")
    _get_config_sync(guild_id)
    conn = _connect_db()
    conn.execute(f"UPDATE config SET {key} = ? WHERE guild_id = ?", (value, guild_id))
    conn.commit()
    conn.close()


# ---- Người dùng: thao tác nguyên tử, không ghi đè dữ liệu cũ ----
def _ensure_user(cur, uid: int):
    cur.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (uid,))


def _get_user_sync(uid: int) -> dict:
    conn = _connect_db()
    cur = conn.cursor()
    _ensure_user(cur, uid)
    conn.commit()
    cur.execute("SELECT xu, warns, xp, level, title, afk_reason, last_daily FROM users WHERE user_id = ?", (uid,))
    row = cur.fetchone()
    conn.close()
    return {
        "xu": int(row[0]), "warns": int(row[1]), "xp": int(row[2]), "level": int(row[3]),
        "title": row[4] or "Thành Viên", "afk_reason": row[5], "last_daily": int(row[6] or 0),
    }


def _set_fields_sync(uid: int, fields: dict):
    items = [(k, v) for k, v in fields.items() if k in USER_FIELDS]
    if not items:
        return
    conn = _connect_db()
    cur = conn.cursor()
    _ensure_user(cur, uid)
    for k, v in items:
        cur.execute(f"UPDATE users SET {k} = ? WHERE user_id = ?", (v, uid))
    conn.commit()
    conn.close()


def _add_sync(uid: int, col: str, delta: int) -> int:
    if col not in ("xu", "warns"):
        raise ValueError("Cột không hợp lệ")
    conn = _connect_db()
    cur = conn.cursor()
    _ensure_user(cur, uid)
    cur.execute(f"UPDATE users SET {col} = MAX(0, {col} + ?) WHERE user_id = ?", (delta, uid))
    conn.commit()
    cur.execute(f"SELECT {col} FROM users WHERE user_id = ?", (uid,))
    val = int(cur.fetchone()[0])
    conn.close()
    return val


def _transfer_sync(src: int, dst: int, amount: int) -> bool:
    conn = _connect_db()
    cur = conn.cursor()
    _ensure_user(cur, src)
    _ensure_user(cur, dst)
    cur.execute("UPDATE users SET xu = xu - ? WHERE user_id = ? AND xu >= ?", (amount, src, amount))
    if cur.rowcount != 1:
        conn.rollback()
        conn.close()
        return False
    cur.execute("UPDATE users SET xu = xu + ? WHERE user_id = ?", (amount, dst))
    conn.commit()
    conn.close()
    return True


def _claim_daily_sync(uid: int, amount: int, cooldown: int):
    now = int(time.time())
    conn = _connect_db()
    cur = conn.cursor()
    _ensure_user(cur, uid)
    cur.execute("SELECT last_daily FROM users WHERE user_id = ?", (uid,))
    last = int(cur.fetchone()[0] or 0)
    if now - last < cooldown:
        conn.close()
        return False, cooldown - (now - last), 0
    cur.execute("UPDATE users SET xu = xu + ?, last_daily = ? WHERE user_id = ?", (amount, now, uid))
    conn.commit()
    cur.execute("SELECT xu FROM users WHERE user_id = ?", (uid,))
    xu = int(cur.fetchone()[0])
    conn.close()
    return True, 0, xu


def _load_afk_sync() -> dict:
    conn = _connect_db()
    cur = conn.cursor()
    cur.execute("SELECT user_id, afk_reason FROM users WHERE afk_reason IS NOT NULL AND afk_reason != ''")
    data = {int(r[0]): r[1] for r in cur.fetchall()}
    conn.close()
    return data


def _top_sync(order_sql: str) -> list:
    conn = _connect_db()
    cur = conn.cursor()
    cur.execute(f"SELECT user_id, xu, title, level, xp FROM users ORDER BY {order_sql} LIMIT 300")
    data = cur.fetchall()
    conn.close()
    return data


# ---- Ticket / Đơn tuyển / Giveaway ----
def _create_ticket_sync(channel_id: int, guild_id: int, owner_id: int):
    conn = _connect_db()
    conn.execute(
        "INSERT OR REPLACE INTO tickets (channel_id, guild_id, owner_id, created_at) VALUES (?, ?, ?, ?)",
        (channel_id, guild_id, owner_id, datetime.datetime.now(datetime.timezone.utc).isoformat()),
    )
    conn.commit()
    conn.close()


def _delete_ticket_sync(channel_id: int):
    conn = _connect_db()
    conn.execute("DELETE FROM tickets WHERE channel_id = ?", (channel_id,))
    conn.commit()
    conn.close()


def _ticket_owner_sync(channel_id: int):
    conn = _connect_db()
    cur = conn.cursor()
    cur.execute("SELECT owner_id FROM tickets WHERE channel_id = ?", (channel_id,))
    row = cur.fetchone()
    conn.close()
    return int(row[0]) if row else None


def _user_tickets_sync(guild_id: int, owner_id: int) -> list[int]:
    conn = _connect_db()
    cur = conn.cursor()
    cur.execute("SELECT channel_id FROM tickets WHERE guild_id = ? AND owner_id = ?", (guild_id, owner_id))
    data = [int(r[0]) for r in cur.fetchall()]
    conn.close()
    return data


def _create_application_sync(guild_id, user_id, discord_name, age, reason, contribution, free_time) -> int:
    conn = _connect_db()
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


def _set_application_status_sync(app_id: int, status: str):
    conn = _connect_db()
    conn.execute("UPDATE applications SET status = ? WHERE app_id = ?", (status, app_id))
    conn.commit()
    conn.close()


def _ga_create_sync(message_id: int, guild_id: int, prize: str, host_id: int):
    conn = _connect_db()
    conn.execute(
        "INSERT OR REPLACE INTO giveaways (message_id, guild_id, prize, host_id, entries, ended) VALUES (?, ?, ?, ?, '', 0)",
        (message_id, guild_id, prize, host_id),
    )
    conn.commit()
    conn.close()


def _ga_get_sync(message_id: int):
    conn = _connect_db()
    cur = conn.cursor()
    cur.execute("SELECT prize, host_id, entries, ended FROM giveaways WHERE message_id = ?", (message_id,))
    row = cur.fetchone()
    conn.close()
    if not row:
        return None
    return {"prize": row[0], "host_id": int(row[1]), "entries": _parse_id_list(row[2]), "ended": int(row[3])}


def _ga_toggle_sync(message_id: int, uid: int):
    conn = _connect_db()
    cur = conn.cursor()
    cur.execute("SELECT entries, ended FROM giveaways WHERE message_id = ?", (message_id,))
    row = cur.fetchone()
    if not row or row[1]:
        conn.close()
        return None
    entries = _parse_id_list(row[0])
    if uid in entries:
        entries.remove(uid)
        joined = False
    else:
        entries.append(uid)
        joined = True
    cur.execute("UPDATE giveaways SET entries = ? WHERE message_id = ?", (_serialize_id_list(entries), message_id))
    conn.commit()
    conn.close()
    return joined, len(entries)


def _ga_end_sync(message_id: int):
    conn = _connect_db()
    conn.execute("UPDATE giveaways SET ended = 1 WHERE message_id = ?", (message_id,))
    conn.commit()
    conn.close()


# ---- Wrapper async ----
_cfg_cache: dict[int, dict] = {}


def _copy_cfg(cfg: dict) -> dict:
    return {k: (list(v) if isinstance(v, list) else v) for k, v in cfg.items()}


async def _db(fn, *args):
    async with db_lock:
        return await asyncio.to_thread(fn, *args)


async def get_server_config(guild_id: int) -> dict:
    cached = _cfg_cache.get(guild_id)
    if cached is not None:
        return _copy_cfg(cached)
    cfg = await _db(_get_config_sync, guild_id)
    _cfg_cache[guild_id] = cfg
    return _copy_cfg(cfg)


async def update_config(guild_id: int, key: str, value):
    await _db(_update_config_sync, guild_id, key, value)
    _cfg_cache.pop(guild_id, None)


async def get_user(uid: int) -> dict:
    return await _db(_get_user_sync, uid)


async def set_user_fields(uid: int, **fields):
    await _db(_set_fields_sync, uid, fields)


async def add_xu(uid: int, delta: int) -> int:
    return await _db(_add_sync, uid, "xu", delta)


async def add_warns(uid: int, delta: int) -> int:
    return await _db(_add_sync, uid, "warns", delta)


async def transfer_xu(src: int, dst: int, amount: int) -> bool:
    return await _db(_transfer_sync, src, dst, amount)


async def claim_daily(uid: int):
    return await _db(_claim_daily_sync, uid, 2000, 86400)


async def create_ticket_record(channel_id, guild_id, owner_id):
    await _db(_create_ticket_sync, channel_id, guild_id, owner_id)


async def delete_ticket_record(channel_id):
    await _db(_delete_ticket_sync, channel_id)


async def get_ticket_owner(channel_id):
    return await _db(_ticket_owner_sync, channel_id)


async def get_user_tickets(guild_id, owner_id):
    return await _db(_user_tickets_sync, guild_id, owner_id)


async def create_application(*args) -> int:
    return await _db(_create_application_sync, *args)


async def set_application_status(app_id, status):
    await _db(_set_application_status_sync, app_id, status)


# ---- Tiện ích dùng chung ----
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


async def safe_send(channel, *args, **kwargs):
    try:
        return await channel.send(*args, **kwargs)
    except discord.HTTPException:
        return None


async def send_mod_log(guild, title: str, description: str, color=discord.Color.red()):
    if not guild:
        return
    cfg = await get_server_config(guild.id)
    log_id = cfg.get("log_channel")
    if not log_id:
        return
    ch = guild.get_channel(log_id)
    if isinstance(ch, discord.TextChannel):
        embed = discord.Embed(
            title=title, description=description[:3900], color=color,
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        await safe_send(ch, embed=embed)


def is_channel_protected(channel, enabled: int, mode: str, target_ids: list[int], allowed_ids: list[int]) -> bool:
    if enabled != 1:
        return False
    cid = channel.id
    parent_id = getattr(channel, "parent_id", None)
    if cid in allowed_ids or (parent_id and parent_id in allowed_ids):
        return False
    if mode == "selected":
        return cid in target_ids or (bool(parent_id) and parent_id in target_ids)
    return True


CAPTCHA_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def generate_captcha_challenge() -> tuple[str, str]:
    if random.choice([True, False]):
        code = "".join(random.choices(CAPTCHA_CHARS, k=6))
        return f"Nhập mã: {code}", code
    a, b = random.randint(2, 12), random.randint(2, 12)
    return f"Tính nhẩm: {a} + {b} = ?", str(a + b)


def _build_full_access_overwrites(
    guild, member_role, vip_role=None, extra_view_roles=None,
    *, allow_member_view=True, allow_member_send=True, allow_voice=False,
):
    po = discord.PermissionOverwrite
    overwrites = {
        guild.default_role: po(view_channel=False, send_messages=False, connect=False),
        member_role: po(
            view_channel=allow_member_view,
            send_messages=allow_member_send if allow_member_view else False,
            read_message_history=allow_member_view,
            connect=allow_voice if allow_member_view else False,
            speak=allow_voice if allow_member_view else False,
            use_voice_activation=allow_voice if allow_member_view else False,
        ),
    }
    voice_on = True if allow_voice else None

    if vip_role and allow_member_view:
        overwrites[vip_role] = po(
            view_channel=True, send_messages=True, read_message_history=True,
            connect=voice_on, speak=voice_on, use_voice_activation=voice_on,
        )
    for r in (extra_view_roles or []):
        if r and r != guild.default_role:
            overwrites[r] = po(
                view_channel=True, send_messages=True, read_message_history=True,
                connect=voice_on, speak=voice_on, use_voice_activation=voice_on,
            )
    if guild.me:
        overwrites[guild.me] = po(
            view_channel=True, send_messages=True, read_message_history=True,
            manage_channels=True, manage_permissions=True, connect=True, move_members=True,
        )
    if guild.owner:
        overwrites[guild.owner] = po(
            view_channel=True, send_messages=True, read_message_history=True,
            manage_channels=True, manage_permissions=True, connect=True, move_members=True,
        )
    for role in guild.roles:
        if role == guild.default_role or role == member_role:
            continue
        p = role.permissions
        if p.administrator or p.manage_guild or p.manage_channels or p.manage_roles:
            overwrites[role] = po(
                view_channel=True, send_messages=True, read_message_history=True,
                manage_channels=True, manage_permissions=True, connect=True, speak=True, move_members=True,
            )
    return overwrites


async def _hide_verify_channel_for_member(guild, member, cfg: dict, current_channel_id=None):
    verify_cid = cfg.get("verify_channel") or current_channel_id
    ch = guild.get_channel(verify_cid) if verify_cid else None
    if not isinstance(ch, discord.TextChannel):
        return
    role_id = cfg.get("verify_role") or cfg.get("auto_role")
    role = guild.get_role(role_id) if role_id else None
    # Kênh đã tự ẩn với role xác thực => không tạo overwrite riêng (tránh chạm giới hạn 500 overwrite)
    if role and ch.overwrites_for(role).view_channel is False:
        return
    try:
        await ch.set_permissions(
            member, view_channel=False, send_messages=False, read_message_history=False,
            reason="Đã xác thực con người thành công — ẩn kênh xác thực",
        )
    except discord.HTTPException:
        pass


# =============================================================================
# 3. SHOP, CÀ KHỊA & MENU
# =============================================================================
TITLE_SHOP = {
    "vip": ("VIP Member", 5000),
    "script_hunter": ("Thợ Săn Script", 12000),
    "dai_gia": ("Đại Gia Server", 25000),
    "huyen_thoai": ("Huyền Thoại SV", 50000),
}

ROAST_LINES = [
    "{target}, nói chuyện nghe như đang đọc sớ lúc nửa đêm vậy mày?",
    "Ê {target}, bớt làm màu lại đi, nhìn ngứa mắt thật sự!",
    "{target}, não đang chạy bằng cơm nguội hay sao mà phát biểu ngáo thế?",
    "Thôi {target}, im bặt 5 phút cho anh em được thở cái nào!",
    "{target}, độ tự tin của mày vượt xa trình độ thực tế cả chục cây số rồi đấy!",
    "Nhìn {target} lú chưa kìa, tấu hài đỉnh của chóp luôn!",
]

MENU_PAGES: dict[str, tuple[str, str, list[tuple[str, str]]]] = {
    "server": (
        "🏗️ Dựng Server & Đăng Script",
        "Xây dựng bố cục server riêng tư chuẩn và đăng bài chia sẻ script chuyên nghiệp.",
        [
            ("/setupserver", "Dựng server riêng tư: xác thực xong mở kênh, có Role VIP & khu riêng tư."),
            ("/postscript", "Đăng bài chia sẻ Script có khung đẹp mắt, kèm code copy nhanh."),
            ("/setvip & /allowlink", "Cấp/gỡ Role VIP và mở quyền gửi link tự do cho kênh script."),
            ("/createticketchannel & /createrolechannel", "Tạo kênh nút Ticket hoặc kênh menu tự nhận Role."),
            ("/createverifychannel", "Tạo kênh Captcha xác thực con người trước khi cấp Role."),
        ],
    ),
    "admin": (
        "👑 Admin & Bảo Vệ (chỉ Admin/Chủ box)",
        "Người không có quyền dùng sẽ bị bot chửi công khai.",
        [
            ("/admin kenh", "taotext, taovoice, xoa, doiten, an, hien, nhanban, datlai, chude."),
            ("/admin danhmuc", "tao, xoa (kèm xóa kênh con), doiten."),
            ("/admin role", "tao, xoa, doimau, doiten."),
            ("/admin server", "doiten, taoinvite, banid."),
            ("/baove", "trangthai, cauhinh, whitelist, raidmode, lockdown, mokhoa."),
        ],
    ),
    "room": (
        "🎧 Treo Room & Voice",
        "Tạo phòng thoại riêng tự động, treo máy AFK và phát nhạc chung.",
        [
            ("/settempvoice", "Đặt 1 kênh Voice làm trạm tạo phòng thoại riêng khi member bước vào."),
            ("/play & /stop", "Phát nhạc từ YouTube/từ khóa vào phòng Voice hoặc dừng nhạc."),
            ("/afk", "Bật trạng thái AFK treo máy — ai tag sẽ tự báo lý do."),
            ("/remind", "Đặt hẹn giờ nhắc nhở sau số phút (1–1440 phút)."),
        ],
    ),
    "community": (
        "💬 Chat, Cà Khịa & Cộng Đồng",
        "Tạo không khí sôi nổi cho kênh chat chung và tuyển đội ngũ Staff.",
        [
            ("/chui & /roast", "Cà khịa / mắng vui một thành viên trong kênh."),
            ("/tuyenadmin", "Mở form đăng ký tuyển Admin/Staff, gửi duyệt có nút Duyệt / Từ Chối."),
            ("/poll & /giveaway", "Tạo bình chọn nhanh hoặc tổ chức Giveaway bốc thăm."),
            ("/gopy & /baocao", "Gửi góp ý server hoặc báo cáo kín về kênh quản trị."),
        ],
    ),
    "guard": (
        "🛡️ Chống Link, Spam & Kiểm Duyệt",
        "Giữ kênh chat sạch sẽ mà không làm phiền kênh gửi script.",
        [
            ("/antilinkmode, /addlinkchannel, /allowlink", "Chọn kênh bị chặn link hoặc kênh được phép gửi link tự do."),
            ("/antispammode, /addspamchannel, /allowspam", "Kiểm soát chống spam tin nhắn theo từng kênh."),
            ("/badwords, /badword, /removebadword", "Xem, thêm hoặc xóa từ cấm."),
            ("/warn, /warns, /mute, /kick, /ban", "Cảnh cáo, timeout, kick, ban và xem cấu hình `/serverconfig`."),
        ],
    ),
    "economy": (
        "🎮 Xu, Rank & Mini-Game",
        "Điểm danh cày Xu, đua Top Level và giải trí nhanh.",
        [
            ("/daily, /rank, /pay, /loan", "Nhận 2,000 Xu mỗi 24h, xem hồ sơ, chuyển Xu hoặc vay nóng."),
            ("/shop & /buytitle", "Đổi Xu lấy danh hiệu hiển thị trên `/rank`."),
            ("/toprich & /toplevel", "Xem bảng xếp hạng Top 5 Đại Gia và Top 5 Level trong server."),
            ("/taixiu, /daga, /baucua, /blackjack, /slots, /roulette, /coinflip", "Bộ mini-game cược Xu."),
        ],
    ),
}


# =============================================================================
# 4. CORE BOT
# =============================================================================
intents = discord.Intents.default()
intents.message_content = True
intents.members = True
intents.voice_states = True

SYNC_HASH_FILE = os.path.join(os.path.dirname(os.path.abspath(DB_FILE)), ".command_sync_hash")


def _commands_signature(tree: app_commands.CommandTree) -> str:
    parts = []
    for cmd in tree.walk_commands():
        params = []
        for p in getattr(cmd, "parameters", []):
            choices = ",".join(c.name for c in (getattr(p, "choices", None) or []))
            params.append(
                f"{p.name}:{getattr(p.type, 'value', p.type)}:{p.required}:{p.description}:{choices}:"
                f"{getattr(p, 'min_value', None)}:{getattr(p, 'max_value', None)}"
            )
        parts.append(f"{cmd.qualified_name}|{cmd.description}|{';'.join(params)}")
    return hashlib.sha256("\n".join(sorted(parts)).encode()).hexdigest()


class ScriptChatRoomBotV16(commands.Bot):
    def __init__(self):
        super().__init__(
            command_prefix="!",
            intents=intents,
            help_command=None,
            allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True),
        )
        self.start_time = datetime.datetime.now(datetime.timezone.utc)
        self.spam_tracker = defaultdict(lambda: defaultdict(deque))
        self.temp_voice_channels: set[int] = set()
        self.pending_captchas: dict[tuple[int, int], tuple[str, int]] = {}
        self.afk_users: dict[int, str] = {}
        self.xp_cooldown: dict[int, float] = {}
        self.bg_tasks: set[asyncio.Task] = set()
        self._ready_once = False

    async def setup_hook(self):
        self.add_view(QuickPanelView())
        self.add_view(TicketOpenView())
        self.add_view(TicketCloseView())
        self.add_view(ApplicationReviewView())
        self.add_view(VerifyView())
        self.add_view(SelfRoleView([]))
        self.add_view(GiveawayView())
        try:
            sig = _commands_signature(self.tree)
            last = ""
            if os.path.exists(SYNC_HASH_FILE):
                with open(SYNC_HASH_FILE, "r", encoding="utf-8") as f:
                    last = f.read().strip()
            if sig != last:
                await self.tree.sync()
                try:
                    with open(SYNC_HASH_FILE, "w", encoding="utf-8") as f:
                        f.write(sig)
                except OSError:
                    pass
                print("Đã đồng bộ Slash Commands (có thay đổi).")
            else:
                print("Slash Commands không đổi — bỏ qua đồng bộ.")
        except discord.HTTPException as e:
            print(f"Cảnh báo đồng bộ lệnh (dùng /sync để thử lại): {e}")

    def spawn(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self.bg_tasks.add(task)
        task.add_done_callback(self.bg_tasks.discard)
        return task


bot = ScriptChatRoomBotV16()


@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.MissingPermissions):
        msg = "Bạn không có quyền sử dụng lệnh này!"
    elif isinstance(error, app_commands.BotMissingPermissions):
        msg = "Bot thiếu quyền thực hiện hành động này (kiểm tra quyền và vị trí Role của bot)."
    else:
        original = getattr(error, "original", error)
        if isinstance(original, discord.Forbidden):
            msg = "Bot thiếu quyền hoặc Role của Bot thấp hơn đối tượng. Hãy kéo Role Bot lên cao nhất."
        else:
            print(f"[LỖI LỆNH] {type(original).__name__}: {original}")
            msg = f"Đã xảy ra lỗi: `{original}`"
    try:
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)
    except discord.HTTPException:
        pass


@bot.event
async def on_ready():
    print(f"Bot V16 {bot.user} đã online!")
    if not bot._ready_once:
        bot._ready_once = True
        try:
            bot.afk_users = await _db(_load_afk_sync)
        except Exception as e:
            print(f"Không tải được danh sách AFK: {e}")
    try:
        await bot.change_presence(activity=discord.Game(name="/menu | Script • Chat • Treo Room"))
    except discord.HTTPException:
        pass


# ---- Factory đăng ký lệnh ----
def admin_cmd(name: str, description: str):
    """Lệnh chỉ Administrator."""
    def deco(fn):
        fn = app_commands.checks.has_permissions(administrator=True)(fn)
        fn = app_commands.default_permissions(administrator=True)(fn)
        return bot.tree.command(name=name, description=description)(fn)
    return deco


def perm_cmd(name: str, description: str, **perms):
    """Lệnh cần quyền cụ thể (kick_members, ban_members, ...)."""
    def deco(fn):
        fn = app_commands.checks.has_permissions(**perms)(fn)
        fn = app_commands.default_permissions(**perms)(fn)
        return bot.tree.command(name=name, description=description)(fn)
    return deco


def _mod_block(i: discord.Interaction, member: discord.Member):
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


# =============================================================================
# 5. TEMP VOICE (TREO ROOM / PHÒNG RIÊNG TỰ TẠO)
# =============================================================================
TEMP_PREFIX = "🎧 Room của "


@bot.event
async def on_voice_state_update(member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
    guild = member.guild

    # Nhạc: tự rời khi chỉ còn bot trong phòng
    vc = guild.voice_client
    if vc and vc.is_connected() and vc.channel and before.channel == vc.channel:
        if all(m.bot for m in vc.channel.members):
            try:
                await vc.disconnect()
            except discord.HTTPException:
                pass

    cfg = await get_server_config(guild.id)
    hub_id = cfg.get("temp_voice_channel")

    if hub_id and after.channel and after.channel.id == hub_id and not member.bot:
        if cooldown_left(member.id, "temproom", 5) == 0:
            overwrites = {
                guild.default_role: discord.PermissionOverwrite(connect=True, view_channel=True),
                member: discord.PermissionOverwrite(manage_channels=True, move_members=True, connect=True),
            }
            try:
                temp_ch = await guild.create_voice_channel(
                    name=f"{TEMP_PREFIX}{member.display_name[:20]}",
                    category=after.channel.category,
                    overwrites=overwrites,
                    reason="Tạo phòng thoại/treo room riêng tự động",
                )
                bot.temp_voice_channels.add(temp_ch.id)
                await member.move_to(temp_ch)
            except discord.HTTPException:
                pass

    ch = before.channel
    if ch and ch.id != hub_id and (ch.id in bot.temp_voice_channels or ch.name.startswith(TEMP_PREFIX)):
        if len(ch.members) == 0:
            bot.temp_voice_channels.discard(ch.id)
            try:
                await ch.delete(reason="Phòng riêng đã trống")
            except discord.HTTPException:
                pass


# =============================================================================
# 6. XÁC THỰC CON NGƯỜI
# =============================================================================
class HumanCaptchaModal(Modal, title="XÁC THỰC BẠN LÀ CON NGƯỜI"):
    def __init__(self, prompt_label: str, expected_answer: str):
        super().__init__()
        self.expected_answer = expected_answer.strip().lower()
        self.answer_input = TextInput(
            label=prompt_label[:45],
            placeholder="Nhập chính xác mã hoặc kết quả phép tính...",
            required=True, max_length=40,
        )
        self.add_item(self.answer_input)

    async def on_submit(self, interaction: discord.Interaction):
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return
        key = (guild.id, interaction.user.id)
        user_ans = self.answer_input.value.strip().lower()

        if user_ans != self.expected_answer:
            _, fails = bot.pending_captchas.get(key, (self.expected_answer, 0))
            fails += 1
            new_prompt, new_ans = generate_captcha_challenge()
            bot.pending_captchas[key] = (new_ans, fails)
            extra = ""
            if fails >= 5:
                try:
                    await interaction.user.timeout(datetime.timedelta(minutes=5), reason="Sai captcha quá nhiều lần")
                    bot.pending_captchas.pop(key, None)
                    extra = "\n⏳ Sai quá nhiều lần, bạn bị khóa 5 phút."
                except discord.HTTPException:
                    pass
            await interaction.response.send_message(
                f"❌ Chưa đúng (lần sai: **{fails}**). Thử thách mới: **{new_prompt}**\nBấm nút xác thực lại để thử nhé!{extra}",
                ephemeral=True,
            )
            return

        bot.pending_captchas.pop(key, None)
        cfg = await get_server_config(guild.id)
        role_id = cfg["verify_role"] or cfg["auto_role"]
        if not role_id:
            await interaction.response.send_message(
                "✅ Xác thực thành công! (Chưa đặt Role xác minh — dùng `/createverifychannel` hoặc `/setautorole`).",
                ephemeral=True,
            )
            return
        role = guild.get_role(role_id)
        if not role:
            await interaction.response.send_message("Không tìm thấy Role xác minh.", ephemeral=True)
            return

        current_cid = interaction.channel.id if interaction.channel else None
        if current_cid and not cfg.get("verify_channel"):
            await update_config(guild.id, "verify_channel", current_cid)
            cfg["verify_channel"] = current_cid

        if role in interaction.user.roles:
            await _hide_verify_channel_for_member(guild, interaction.user, cfg, current_cid)
            await interaction.response.send_message(f"✅ Bạn đã xác thực và đang có role **{role.name}** rồi!", ephemeral=True)
            return

        try:
            await interaction.user.add_roles(role, reason="Vượt qua xác thực con người (Human Captcha)")
            await _hide_verify_channel_for_member(guild, interaction.user, cfg, current_cid)
            await send_mod_log(
                guild, "Xác thực con người thành công",
                f"Thành viên: {interaction.user.mention} (`{interaction.user.id}`) đã nhận role **{role.name}**.",
                discord.Color.green(),
            )
            await interaction.response.send_message(
                f"🎉 Xác thực thành công! Đã cấp role **{role.name}** cho bạn tại **{guild.name}**.", ephemeral=True,
            )
        except discord.HTTPException:
            await interaction.response.send_message(
                "❌ Xác thực đúng nhưng Bot thiếu quyền cấp role (kéo role của Bot lên cao hơn role cần cấp).",
                ephemeral=True,
            )


class VerifyView(View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Xác Thực Con Người (Nhận Role)", style=discord.ButtonStyle.success, custom_id="v15_verify_btn")
    async def verify_btn(self, interaction: discord.Interaction, button: Button):
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return
        cfg = await get_server_config(guild.id)
        role_id = cfg["verify_role"] or cfg["auto_role"]
        if role_id:
            role = guild.get_role(role_id)
            if role and role in interaction.user.roles:
                await _hide_verify_channel_for_member(
                    guild, interaction.user, cfg, interaction.channel.id if interaction.channel else None
                )
                await interaction.response.send_message(f"Bạn đã xác thực và có role **{role.name}** rồi!", ephemeral=True)
                return
        key = (guild.id, interaction.user.id)
        _, prev_fails = bot.pending_captchas.get(key, ("", 0))
        prompt_text, fresh_ans = generate_captcha_challenge()
        bot.pending_captchas[key] = (fresh_ans, prev_fails)
        await interaction.response.send_modal(HumanCaptchaModal(prompt_text, fresh_ans))


# =============================================================================
# 7. SELF-ROLE
# =============================================================================
class SelfRoleSelect(Select):
    def __init__(self, role_ids: list[int], guild: discord.Guild | None = None):
        options = []
        for rid in role_ids[:25]:
            role_obj = guild.get_role(rid) if guild else None
            label_text = role_obj.name if role_obj else f"Role ID: {rid}"
            options.append(
                discord.SelectOption(label=label_text[:100], value=str(rid), description="Bấm chọn để nhận hoặc gỡ role này")
            )
        if not options:
            options.append(discord.SelectOption(label="Chưa có role nào được cấu hình", value="none"))
        super().__init__(
            placeholder="Chọn role bạn muốn lấy hoặc gỡ...",
            min_values=0, max_values=max(1, len(options)), options=options,
            custom_id="v15_selfrole_select",
        )

    async def callback(self, interaction: discord.Interaction):
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return
        cfg = await get_server_config(guild.id)
        configured_ids = set(cfg["self_roles"])
        if not configured_ids:
            await interaction.response.send_message("Server chưa cấu hình danh sách Self-Role (`/addselfrole`).", ephemeral=True)
            return

        selected_ids = {int(v) for v in self.values if v.isdigit()}
        added, removed, failed = [], [], []
        for rid in configured_ids:
            role = guild.get_role(rid)
            if not role:
                continue
            # Không cho tự lấy role có quyền quản trị (chống leo thang quyền)
            if admin_tools._is_dangerous(role) or role >= guild.me.top_role or role.managed:
                if rid in selected_ids:
                    failed.append(role.name)
                continue
            should_have = rid in selected_ids
            has_role = role in interaction.user.roles
            try:
                if should_have and not has_role:
                    await interaction.user.add_roles(role, reason="Self-role tự chọn")
                    added.append(role.name)
                elif not should_have and has_role:
                    await interaction.user.remove_roles(role, reason="Self-role gỡ bỏ")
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
        if not parts:
            parts.append("Không có thay đổi role nào.")
        await interaction.response.send_message("\n".join(parts), ephemeral=True)


class SelfRoleView(View):
    def __init__(self, role_ids: list[int], guild: discord.Guild | None = None):
        super().__init__(timeout=None)
        self.add_item(SelfRoleSelect(role_ids, guild))


# =============================================================================
# 8. ĐĂNG SCRIPT
# =============================================================================
class PostScriptModal(Modal, title="ĐĂNG CHIA SẺ SCRIPT MỚI"):
    game_name = TextInput(label="1. Tên Game / Hub *", placeholder="VD: Blox Fruits - Hub v2.4", required=True, max_length=100)
    status_note = TextInput(
        label="2. Trạng thái / Key *",
        placeholder="VD: Không Key (Keyless) | Hoạt động mượt trên các executor phổ biến",
        required=True, max_length=120,
    )
    features = TextInput(
        label="3. Tính năng nổi bật *", style=discord.TextStyle.paragraph,
        placeholder="VD: Auto Farm Level, Auto Raid, ESP, Sea Event...", required=True, max_length=500,
    )
    script_code = TextInput(
        label="4. Code Script (loadstring...) *", style=discord.TextStyle.paragraph,
        placeholder='loadstring(game:HttpGet("https://raw.githubusercontent.com/..."))()',
        required=True, max_length=900,
    )

    async def on_submit(self, interaction: discord.Interaction):
        if not isinstance(interaction.channel, discord.TextChannel):
            await interaction.response.send_message("Chỉ dùng lệnh này trong kênh văn bản của server!", ephemeral=True)
            return
        code = self.script_code.value.strip().replace("```", "'''")
        embed = discord.Embed(
            title=f"📜 SCRIPT: {self.game_name.value.strip()}"[:256],
            description=f"**Trạng thái:** {self.status_note.value.strip()}",
            color=discord.Color.from_rgb(46, 204, 113),
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        embed.add_field(name="✨ Tính năng nổi bật", value=self.features.value.strip()[:1024], inline=False)
        embed.add_field(
            name="📋 Code Script (Bấm nút copy ở góc phải khung code)",
            value=f"```lua\n{code}\n```"[:1024], inline=False,
        )
        embed.set_footer(text=f"Chia sẻ bởi {interaction.user.display_name}", icon_url=interaction.user.display_avatar.url)
        await interaction.response.send_message(embed=embed)


# =============================================================================
# 9. TUYỂN ADMIN / STAFF
# =============================================================================
class RejectReasonModal(Modal, title="Từ Chối Đơn Đăng Ký"):
    reason_input = TextInput(
        label="Lý do từ chối", style=discord.TextStyle.paragraph,
        placeholder="VD: Chưa đủ kinh nghiệm quản lý hoặc thời gian online chưa phù hợp...",
        required=True, max_length=400,
    )

    def __init__(self, target_user_id: int, review_message: discord.Message, review_embed: discord.Embed, app_id: int | None):
        super().__init__()
        self.target_user_id = target_user_id
        self.review_message = review_message
        self.review_embed = review_embed
        self.app_id = app_id

    async def on_submit(self, interaction: discord.Interaction):
        guild = interaction.guild
        reason_text = self.reason_input.value.strip()
        if self.app_id:
            await set_application_status(self.app_id, "rejected")
        self.review_embed.color = discord.Color.red()
        self.review_embed.add_field(
            name="Trạng thái",
            value=f"❌ Đã TỪ CHỐI bởi {interaction.user.mention}\nLý do: `{reason_text}`", inline=False,
        )
        try:
            await self.review_message.edit(embed=self.review_embed, view=None)
        except discord.HTTPException:
            pass
        if guild:
            member = guild.get_member(self.target_user_id)
            if member:
                try:
                    await member.send(f"Đơn đăng ký Admin/Staff tại **{guild.name}** của bạn đã bị **từ chối**.\nLý do: {reason_text}")
                except discord.HTTPException:
                    pass
            await send_mod_log(
                guild, "Từ chối đơn tuyển Admin/Staff",
                f"Người duyệt: {interaction.user.mention}\nỨng viên ID: `{self.target_user_id}`\nLý do: `{reason_text}`",
                discord.Color.red(),
            )
        await interaction.response.send_message("Đã từ chối đơn và thông báo cho ứng viên.", ephemeral=True)


class ApplicationReviewView(View):
    def __init__(self):
        super().__init__(timeout=None)

    @staticmethod
    def _extract_id(embed: discord.Embed, prefix: str) -> int | None:
        if not embed.footer or not embed.footer.text:
            return None
        for part in embed.footer.text.split("|"):
            part = part.strip()
            if part.startswith(prefix):
                try:
                    return int(part.split(":", 1)[1].strip())
                except ValueError:
                    return None
        return None

    @staticmethod
    def _can_review(user) -> bool:
        return isinstance(user, discord.Member) and (
            user.guild_permissions.administrator or user.guild_permissions.manage_guild
        )

    @discord.ui.button(label="Duyệt Đơn", style=discord.ButtonStyle.success, custom_id="v15_app_approve")
    async def approve_btn(self, interaction: discord.Interaction, button: Button):
        if not self._can_review(interaction.user):
            await interaction.response.send_message("Chỉ Admin hoặc quản lý mới được duyệt đơn!", ephemeral=True)
            return
        guild, msg = interaction.guild, interaction.message
        if not guild or not msg or not msg.embeds:
            return
        await interaction.response.defer(ephemeral=True)

        embed = msg.embeds[0].copy()
        uid = self._extract_id(embed, "UserID:")
        app_id = self._extract_id(embed, "AppID:")
        if app_id:
            await set_application_status(app_id, "approved")

        role_note = "Chưa cấu hình role tự cấp (`/setstaffrole`)."
        member = guild.get_member(uid) if uid else None
        cfg = await get_server_config(guild.id)
        if member and cfg["staff_role"]:
            role = guild.get_role(cfg["staff_role"])
            if role:
                try:
                    await member.add_roles(role, reason=f"Duyệt đơn tuyển Admin/Staff bởi {interaction.user}")
                    role_note = f"Đã cấp role **{role.name}**."
                except discord.HTTPException:
                    role_note = "Không cấp được role (kiểm tra thứ tự Role của bot)."

        embed.color = discord.Color.green()
        embed.add_field(name="Trạng thái", value=f"✅ Đã DUYỆT bởi {interaction.user.mention}\n{role_note}", inline=False)
        try:
            await msg.edit(embed=embed, view=None)
        except discord.HTTPException:
            pass
        if member:
            try:
                await member.send(f"Chúc mừng! Đơn đăng ký Admin/Staff tại **{guild.name}** của bạn đã được **DUYỆT**. {role_note}")
            except discord.HTTPException:
                pass
        await send_mod_log(
            guild, "Đã duyệt đơn tuyển Admin/Staff",
            f"Người duyệt: {interaction.user.mention}\nỨng viên: {member.mention if member else uid}\n{role_note}",
            discord.Color.green(),
        )
        await interaction.followup.send(f"Đã duyệt đơn! ({role_note})", ephemeral=True)

    @discord.ui.button(label="Từ Chối", style=discord.ButtonStyle.danger, custom_id="v15_app_reject")
    async def reject_btn(self, interaction: discord.Interaction, button: Button):
        if not self._can_review(interaction.user):
            await interaction.response.send_message("Chỉ Admin hoặc quản lý mới được từ chối đơn!", ephemeral=True)
            return
        msg = interaction.message
        if not msg or not msg.embeds:
            return
        embed = msg.embeds[0].copy()
        uid = self._extract_id(embed, "UserID:")
        app_id = self._extract_id(embed, "AppID:")
        if not uid:
            await interaction.response.send_message("Không tìm thấy thông tin ứng viên trên phiếu đơn.", ephemeral=True)
            return
        await interaction.response.send_modal(RejectReasonModal(uid, msg, embed, app_id))


class AdminApplyModal(Modal, title="ĐƠN ĐĂNG KÝ TUYỂN ADMIN / STAFF"):
    discord_name = TextInput(label="1. Tên Discord *", placeholder="VD: user_discord", required=True, max_length=100)
    age = TextInput(label="2. Tuổi *", placeholder="VD: 18", required=True, max_length=20)
    reason = TextInput(
        label="3. Lý do muốn làm admin *", style=discord.TextStyle.paragraph,
        placeholder="Nhập lý do bạn muốn tham gia đội ngũ Admin/Staff...", required=True, max_length=500,
    )
    contribution = TextInput(
        label="4. Bạn có thể đóng góp gì cho server *", style=discord.TextStyle.paragraph,
        placeholder="VD: Hỗ trợ member, duyệt script, quản lý room voice...", required=True, max_length=500,
    )
    free_time = TextInput(
        label="5. Thời gian rảnh *",
        placeholder="VD: Rảnh buổi tối 19h - 23h, cuối tuần rảnh cả ngày", required=True, max_length=400,
    )

    async def on_submit(self, interaction: discord.Interaction):
        guild = interaction.guild
        if not guild:
            await interaction.response.send_message("Lệnh này chỉ dùng được trong server.", ephemeral=True)
            return
        cfg = await get_server_config(guild.id)
        review_channel = guild.get_channel(cfg["app_channel"]) if cfg["app_channel"] else None
        if not isinstance(review_channel, discord.TextChannel):
            await interaction.response.send_message(
                "Server chưa cài kênh nhận đơn tuyển Admin/Staff. Hãy nhờ Admin dùng lệnh `/setappchannel`.", ephemeral=True,
            )
            return

        app_id = await create_application(
            guild.id, interaction.user.id, self.discord_name.value.strip(), self.age.value.strip(),
            self.reason.value.strip(), self.contribution.value.strip(), self.free_time.value.strip(),
        )
        embed = discord.Embed(
            title=f"ĐƠN ĐĂNG KÝ ADMIN / STAFF #{app_id}",
            description=f"Người nộp: {interaction.user.mention} (`{interaction.user.id}`)",
            color=discord.Color.gold(), timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        embed.set_thumbnail(url=interaction.user.display_avatar.url)
        embed.add_field(name="1. Tên Discord", value=self.discord_name.value.strip(), inline=True)
        embed.add_field(name="2. Tuổi", value=self.age.value.strip(), inline=True)
        embed.add_field(name="3. Lý do muốn làm admin", value=self.reason.value.strip(), inline=False)
        embed.add_field(name="4. Đóng góp cho server", value=self.contribution.value.strip(), inline=False)
        embed.add_field(name="5. Thời gian rảnh", value=self.free_time.value.strip(), inline=False)
        embed.set_footer(text=f"UserID: {interaction.user.id} | AppID: {app_id}")
        try:
            await review_channel.send(embed=embed, view=ApplicationReviewView())
            await interaction.response.send_message("Đã gửi đơn đăng ký thành công! Vui lòng chờ Ban Quản Trị xét duyệt.", ephemeral=True)
        except discord.HTTPException:
            await interaction.response.send_message(
                "Không thể gửi đơn vào kênh xét duyệt (kiểm tra quyền của bot tại kênh duyệt đơn).", ephemeral=True,
            )


# =============================================================================
# 10. GIVEAWAY (lưu DB, sống sót qua restart)
# =============================================================================
class GiveawayView(View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Tham Gia Giveaway", style=discord.ButtonStyle.primary, custom_id="v15_ga_join")
    async def join_btn(self, interaction: discord.Interaction, button: Button):
        res = await _db(_ga_toggle_sync, interaction.message.id, interaction.user.id)
        if res is None:
            await interaction.response.send_message("Giveaway này đã kết thúc hoặc không còn tồn tại.", ephemeral=True)
            return
        joined, count = res
        if joined:
            await interaction.response.send_message(f"Đã ghi danh tham gia Giveaway! (Tổng: {count} người)", ephemeral=True)
        else:
            await interaction.response.send_message("Bạn đã rút khỏi danh sách tham gia Giveaway.", ephemeral=True)

    @discord.ui.button(label="Bốc Thăm (Admin/Host)", style=discord.ButtonStyle.success, custom_id="v15_ga_draw")
    async def draw_btn(self, interaction: discord.Interaction, button: Button):
        ga = await _db(_ga_get_sync, interaction.message.id)
        if not ga or ga["ended"]:
            await interaction.response.send_message("Giveaway này đã kết thúc hoặc không còn tồn tại.", ephemeral=True)
            return
        allowed = interaction.user.id == ga["host_id"] or (
            isinstance(interaction.user, discord.Member) and interaction.user.guild_permissions.administrator
        )
        if not allowed:
            await interaction.response.send_message("Chỉ người tạo giveaway hoặc Admin mới được bốc thăm!", ephemeral=True)
            return
        entries = ga["entries"]
        if interaction.guild:
            present = [u for u in entries if interaction.guild.get_member(u)]
            entries = present or entries
        if not entries:
            await interaction.response.send_message("Chưa có ai tham gia Giveaway này.", ephemeral=True)
            return
        winner_id = random.choice(entries)
        await _db(_ga_end_sync, interaction.message.id)
        for child in self.children:
            if isinstance(child, Button):
                child.disabled = True
        await interaction.response.edit_message(
            content=f"🎉 Chúc mừng <@{winner_id}> đã trúng Giveaway: **{ga['prize']}**!", view=self,
            allowed_mentions=discord.AllowedMentions(users=True),
        )


# =============================================================================
# 11. LOG & CHÀO MỪNG (Anti-Nuke nằm trong admin_tools.py)
# =============================================================================
@bot.event
async def on_member_ban(guild: discord.Guild, user: discord.User):
    await send_mod_log(guild, "Thành viên bị Ban", f"Người dùng: **{user}** (`{user.id}`)", discord.Color.dark_red())


@bot.event
async def on_member_join(member: discord.Member):
    cfg = await get_server_config(member.guild.id)
    if cfg["auto_role"] and not cfg["verify_role"]:
        role = member.guild.get_role(cfg["auto_role"])
        if role:
            try:
                await member.add_roles(role, reason="Auto role thành viên mới")
            except discord.HTTPException:
                pass
    if cfg["welcome_channel"]:
        ch = member.guild.get_channel(cfg["welcome_channel"])
        if isinstance(ch, discord.TextChannel):
            embed = discord.Embed(
                title="👋 Chào mừng thành viên mới!",
                description=(
                    f"Chào {member.mention} đã ghé **{member.guild.name}**!\n"
                    f"• Nhớ xác thực con người để mở đầy đủ kênh Script / Chat / Treo Room.\n"
                    f"• Thành viên thứ: **{member.guild.member_count}**"
                ),
                color=discord.Color.green(),
            )
            embed.set_thumbnail(url=member.display_avatar.url)
            await safe_send(ch, embed=embed)


@bot.event
async def on_member_remove(member: discord.Member):
    cfg = await get_server_config(member.guild.id)
    if cfg["goodbye_channel"]:
        ch = member.guild.get_channel(cfg["goodbye_channel"])
        if isinstance(ch, discord.TextChannel):
            await safe_send(ch, f"**{member}** (`{member.id}`) đã rời server.")


@bot.event
async def on_message_delete(message: discord.Message):
    if not message.guild or message.author.bot:
        return
    cfg = await get_server_config(message.guild.id)
    if cfg["log_channel"] and message.channel.id != cfg["log_channel"]:
        content = message.content[:500] if message.content else "[Không có nội dung văn bản / Có file đính kèm]"
        await send_mod_log(
            message.guild, "Tin nhắn bị xóa",
            f"Tác giả: {message.author.mention} (`{message.author.id}`)\nKênh: {message.channel.mention}\nNội dung: `{content}`",
            discord.Color.orange(),
        )


@bot.event
async def on_message_edit(before: discord.Message, after: discord.Message):
    if not after.guild or after.author.bot or before.content == after.content:
        return
    cfg = await get_server_config(after.guild.id)
    if cfg["log_channel"] and after.channel.id != cfg["log_channel"]:
        await send_mod_log(
            after.guild, "Tin nhắn được chỉnh sửa",
            f"Tác giả: {after.author.mention} (`{after.author.id}`)\nKênh: {after.channel.mention}\n"
            f"Trước: `{(before.content or '')[:300]}`\nSau: `{(after.content or '')[:300]}`",
            discord.Color.blue(),
        )


# =============================================================================
# 12. XU: DAILY / LOAN (dùng chung cho nút & lệnh)
# =============================================================================
def _fmt_wait(seconds: int) -> str:
    h, rem = divmod(int(seconds), 3600)
    m = rem // 60
    return f"{h} giờ {m} phút" if h else f"{m} phút"


async def do_daily(uid: int) -> str:
    ok, remaining, xu = await claim_daily(uid)
    if not ok:
        return f"⏳ Bạn đã điểm danh rồi! Quay lại sau **{_fmt_wait(remaining)}**."
    return f"Nhận thành công **2,000 Xu**! (Ví: {xu:,} Xu)"


async def do_loan(uid: int) -> str:
    async with user_lock(uid):
        u = await get_user(uid)
        if u["xu"] >= 200:
            return "Chỉ vay nóng được khi số Xu dưới 200!"
        left = cooldown_left(uid, "loan", 1800)
        if left:
            return f"⏳ Chờ **{left} giây** nữa mới vay nóng tiếp được."
        await add_xu(uid, 500)
    return "Đã nhận **500 Xu** cứu đói!"


class QuickPanelView(View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Điểm Danh (+2k Xu)", style=discord.ButtonStyle.green, custom_id="v15_daily")
    async def daily_btn(self, interaction: discord.Interaction, button: Button):
        await interaction.response.send_message(await do_daily(interaction.user.id), ephemeral=True)

    @discord.ui.button(label="Xem Hồ Sơ", style=discord.ButtonStyle.blurple, custom_id="v15_rank")
    async def rank_btn(self, interaction: discord.Interaction, button: Button):
        u = await get_user(interaction.user.id)
        embed = discord.Embed(title=f"HỒ SƠ: {interaction.user.display_name}", color=discord.Color.dark_blue())
        embed.set_thumbnail(url=interaction.user.display_avatar.url)
        embed.add_field(name="Danh hiệu", value=u["title"], inline=False)
        embed.add_field(name="Level", value=str(u["level"]), inline=True)
        embed.add_field(name="Tài sản", value=f"{u['xu']:,} Xu", inline=True)
        embed.add_field(name="Cảnh cáo", value=f"{u['warns']}/3", inline=True)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @discord.ui.button(label="Vay Nóng", style=discord.ButtonStyle.red, custom_id="v15_loan")
    async def loan_btn(self, interaction: discord.Interaction, button: Button):
        await interaction.response.send_message(await do_loan(interaction.user.id), ephemeral=True)


# =============================================================================
# 13. TICKET
# =============================================================================
class TicketCloseView(View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Đóng Ticket", style=discord.ButtonStyle.danger, custom_id="v15_close_ticket")
    async def close_ticket_btn(self, interaction: discord.Interaction, button: Button):
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel) or not isinstance(interaction.user, discord.Member):
            return
        owner_id = await get_ticket_owner(channel.id)
        perms = interaction.user.guild_permissions
        if interaction.user.id != owner_id and not (perms.administrator or perms.manage_channels or perms.manage_messages):
            await interaction.response.send_message("Chỉ chủ ticket hoặc Staff mới được đóng ticket!", ephemeral=True)
            return
        await interaction.response.send_message("Đang đóng ticket sau 3 giây...")
        await delete_ticket_record(channel.id)
        await send_mod_log(
            interaction.guild, "Ticket đã đóng",
            f"Kênh: `#{channel.name}` — Đóng bởi {interaction.user.mention}", discord.Color.greyple(),
        )
        await asyncio.sleep(3)
        try:
            await channel.delete(reason=f"Đóng ticket bởi {interaction.user}")
        except discord.HTTPException:
            pass


class TicketOpenView(View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Tạo Ticket Hỗ Trợ", style=discord.ButtonStyle.green, custom_id="v15_open_ticket")
    async def open_ticket_btn(self, interaction: discord.Interaction, button: Button):
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member) or not guild.me:
            return
        await interaction.response.defer(ephemeral=True)

        for cid in await get_user_tickets(guild.id, interaction.user.id):
            existing = guild.get_channel(cid)
            if existing:
                await interaction.followup.send(f"Bạn đang có ticket mở rồi: {existing.mention}", ephemeral=True)
                return
            await delete_ticket_record(cid)

        cfg = await get_server_config(guild.id)
        category = guild.get_channel(cfg["ticket_category"]) if cfg["ticket_category"] else None
        if not isinstance(category, discord.CategoryChannel):
            category = None

        po = discord.PermissionOverwrite
        overwrites = {
            guild.default_role: po(view_channel=False),
            interaction.user: po(view_channel=True, send_messages=True, read_message_history=True),
            guild.me: po(view_channel=True, send_messages=True, manage_channels=True),
        }
        ping_mentions = []
        if cfg["ticket_roles"]:
            for rid in cfg["ticket_roles"]:
                r = guild.get_role(rid)
                if r:
                    overwrites[r] = po(view_channel=True, send_messages=True, read_message_history=True)
                    ping_mentions.append(r.mention)
        else:
            for role in guild.roles:
                if role.permissions.administrator or role.permissions.manage_messages:
                    overwrites[role] = po(view_channel=True, send_messages=True, read_message_history=True)

        safe_name = f"ticket-{interaction.user.name.lower()[:12]}-{random.randint(100, 999)}"
        try:
            channel = await guild.create_text_channel(name=safe_name, category=category, overwrites=overwrites, reason="Mở ticket hỗ trợ")
            await create_ticket_record(channel.id, guild.id, interaction.user.id)
            embed = discord.Embed(
                title="TICKET HỖ TRỢ RIÊNG",
                description=(
                    f"Chào {interaction.user.mention}, phòng chat riêng của bạn đã sẵn sàng!\n"
                    f"Đội ngũ hỗ trợ: {', '.join(ping_mentions) if ping_mentions else 'Ban Quản Trị'}"
                ),
                color=discord.Color.green(),
            )
            await channel.send(
                content=" ".join([interaction.user.mention] + ping_mentions), embed=embed, view=TicketCloseView(),
                allowed_mentions=discord.AllowedMentions(users=True, roles=True),
            )
            await interaction.followup.send(f"Đã mở phòng ticket riêng tại {channel.mention}!", ephemeral=True)
        except discord.HTTPException as e:
            await interaction.followup.send(f"Không thể tạo kênh ticket: `{e}`", ephemeral=True)


# =============================================================================
# 14. KIỂM DUYỆT TIN NHẮN (TRAP, SPAM, LINK, TỪ CẤM, AFK, XP)
# =============================================================================
@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild:
        return

    member = message.author if isinstance(message.author, discord.Member) else None
    is_staff = bool(member and (member.guild_permissions.administrator or member.guild_permissions.manage_guild))
    cfg = await get_server_config(message.guild.id)

    # --- Kênh bẫy ---
    if cfg["trap_channel"] and message.channel.id == cfg["trap_channel"] and not is_staff:
        try:
            await message.delete()
        except discord.HTTPException:
            pass
        if member:
            try:
                await member.ban(reason="Nhắn tin vào kênh bẫy chống spam/nuke")
                await safe_send(message.channel, f"Đã **BAN** {member.mention} vì nhắn vào kênh bẫy!", delete_after=6)
                await send_mod_log(
                    message.guild, "Bẫy kênh chống Spam/Nuke kích hoạt",
                    f"Người dùng: {member.mention} (`{member.id}`)\nKênh: {message.channel.mention}\nNội dung: `{(message.content or '')[:200]}`",
                )
            except discord.HTTPException:
                pass
        return

    # --- Chống spam nhanh ---
    spam_active = is_channel_protected(
        message.channel, cfg["antispam"], cfg["antispam_mode"], cfg["antispam_channels"], cfg["allowspam_channels"],
    )
    if spam_active and not is_staff and member:
        now = time.monotonic()
        dq = bot.spam_tracker[message.guild.id][member.id]
        dq.append(now)
        while dq and now - dq[0] > 6.0:
            dq.popleft()
        if len(dq) >= 5:
            dq.clear()
            try:
                await message.delete()
            except discord.HTTPException:
                pass
            try:
                await member.timeout(datetime.timedelta(minutes=10), reason="Spam tin nhắn quá nhanh")
                await safe_send(message.channel, f"{member.mention} spam quá nhanh, bị timeout 10 phút!", delete_after=6)
                await send_mod_log(
                    message.guild, "Chống Spam kích hoạt",
                    f"Người dùng: {member.mention} (`{member.id}`) tại {message.channel.mention}", discord.Color.orange(),
                )
            except discord.HTTPException:
                pass
            return

    content = (message.content or "").lower()

    # --- Chống link ---
    link_active = is_channel_protected(
        message.channel, cfg["antilink"], cfg["antilink_mode"], cfg["antilink_channels"], cfg["allowlink_channels"],
    )
    if link_active and ("http://" in content or "https://" in content or "discord.gg/" in content):
        if member and not member.guild_permissions.manage_messages:
            try:
                await message.delete()
            except discord.HTTPException:
                pass
            try:
                await member.timeout(datetime.timedelta(minutes=10), reason="Gửi link ở kênh không cho phép")
                await safe_send(message.channel, f"{member.mention} kênh này không cho phép gửi link, bị timeout 10 phút!", delete_after=5)
            except discord.HTTPException:
                pass
            return

    # --- Từ cấm ---
    is_script_allowed = message.channel.id in cfg["allowlink_channels"]
    if not is_script_allowed and not is_staff:
        for word in cfg["badwords"]:
            if word and re.search(rf"(?<!\w){re.escape(word)}(?!\w)", content):
                try:
                    await message.delete()
                except discord.HTTPException:
                    pass
                warns = await add_warns(message.author.id, 1)
                await safe_send(message.channel, f"{message.author.mention} dùng từ cấm! Cảnh cáo ({warns}/3)", delete_after=5)
                if warns >= 3 and member:
                    try:
                        await member.kick(reason="Vi phạm từ cấm quá 3 lần")
                        await set_user_fields(message.author.id, warns=0)
                        await send_mod_log(
                            message.guild, "Kick do vi phạm từ cấm",
                            f"Người dùng: {member.mention} (`{member.id}`) đạt 3/3 cảnh cáo.",
                        )
                    except discord.HTTPException:
                        pass
                return

    # --- AFK (dùng cache bộ nhớ, không đọc DB mỗi tin) ---
    uid = message.author.id
    if uid in bot.afk_users:
        bot.afk_users.pop(uid, None)
        await set_user_fields(uid, afk_reason=None)
        await safe_send(message.channel, f"Chào mừng {message.author.mention} đã quay lại (đã tắt trạng thái AFK).", delete_after=5)

    for mentioned in message.mentions:
        reason = bot.afk_users.get(mentioned.id)
        if reason and mentioned.id != uid and not mentioned.bot:
            await safe_send(message.channel, f"{mentioned.display_name} hiện đang AFK: `{reason}`", delete_after=6)

    # --- XP (cooldown 30 giây để chống cày & giảm tải DB) ---
    now = time.monotonic()
    if now - bot.xp_cooldown.get(uid, 0) >= 30:
        bot.xp_cooldown[uid] = now
        u = await get_user(uid)
        xp = u["xp"] + random.randint(15, 30)
        level = u["level"]
        if xp >= level * 100:
            level += 1
            xp = 0
            await safe_send(message.channel, f"Chúc mừng {message.author.mention} đã lên **Level {level}**!")
        await set_user_fields(uid, xp=xp, level=level)

    await bot.process_commands(message)


# =============================================================================
# 15. HỆ THỐNG NHẠC
# =============================================================================
ytdl_format_options = {
    "format": "bestaudio/best",
    "noplaylist": True,
    "quiet": True,
    "no_warnings": True,
    "default_search": "ytsearch",
    "socket_timeout": 15,
    "source_address": "0.0.0.0",
}
ffmpeg_options = {
    "before_options": "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5",
    "options": "-vn",
}
ytdl = yt_dlp.YoutubeDL(ytdl_format_options)


class YTDLSource(discord.PCMVolumeTransformer):
    def __init__(self, source, *, data, volume=0.5):
        super().__init__(source, volume)
        self.title = data.get("title") or "Không rõ tên"

    @classmethod
    async def from_url(cls, url: str, *, loop=None):
        loop = loop or asyncio.get_running_loop()
        data = await asyncio.wait_for(
            loop.run_in_executor(None, lambda: ytdl.extract_info(url, download=False)), timeout=25.0,
        )
        if not data:
            raise RuntimeError("Không lấy được dữ liệu bài nhạc.")
        if "entries" in data and data["entries"]:
            data = data["entries"][0]
        stream_url = data.get("url")
        if not stream_url:
            raise RuntimeError("Không tìm thấy luồng âm thanh.")
        return cls(discord.FFmpegPCMAudio(stream_url, **ffmpeg_options), data=data)


@bot.tree.command(name="play", description="Phát nhạc từ YouTube/từ khóa vào Voice")
async def play(interaction: discord.Interaction, tu_khoa: str):
    if not isinstance(interaction.user, discord.Member) or not interaction.user.voice or not interaction.user.voice.channel:
        await interaction.response.send_message("Bạn cần vào Voice Channel trước!", ephemeral=True)
        return
    if not interaction.guild:
        return
    channel = interaction.user.voice.channel
    await interaction.response.defer()
    try:
        vc = interaction.guild.voice_client
        if vc is None:
            vc = await channel.connect()
        elif vc.channel != channel:
            await vc.move_to(channel)

        player = await YTDLSource.from_url(tu_khoa, loop=bot.loop)
        if vc.is_playing():
            vc.stop()
        vc.play(player, after=lambda e: print(f"Lỗi phát nhạc: {e}") if e else None)
        await interaction.followup.send(f"🎵 Đang phát: **{player.title}**")
    except asyncio.TimeoutError:
        await interaction.followup.send("Quá thời gian tải nhạc (timeout). Hãy thử lại.", ephemeral=True)
    except Exception as e:
        await interaction.followup.send(f"Lỗi phát nhạc: `{e}`", ephemeral=True)


@bot.tree.command(name="stop", description="Dừng nhạc và rời Voice")
async def stop(interaction: discord.Interaction):
    if interaction.guild and interaction.guild.voice_client:
        await interaction.guild.voice_client.disconnect()
        await interaction.response.send_message("Đã dừng nhạc và rời Voice.")
    else:
        await interaction.response.send_message("Bot hiện không ở trong Voice Channel.", ephemeral=True)


# =============================================================================
# 16. MENU, DỰNG SERVER, ĐĂNG SCRIPT
# =============================================================================
def build_menu_embed(page_key: str = "server") -> discord.Embed:
    title_text, subtitle_text, items = MENU_PAGES.get(page_key, MENU_PAGES["server"])
    embed = discord.Embed(
        title=f"📖 HƯỚNG DẪN BOT V16 — {title_text}",
        description=f"{subtitle_text}\n*Chọn mục khác ở thanh chọn bên dưới.*",
        color=discord.Color.blurple(),
    )
    for cmd_name, desc in items:
        embed.add_field(name=cmd_name, value=desc, inline=False)
    return embed


class MenuCategorySelect(Select):
    def __init__(self, current_key: str = "server"):
        spec = [
            ("1. Dựng Server & Đăng Script", "server", "Tự dựng server riêng tư, role VIP, đăng script đẹp"),
            ("2. Admin & Bảo Vệ", "admin", "/admin, /baove: kênh, role, anti-nuke, lockdown"),
            ("3. Treo Room & Voice", "room", "Phòng thoại riêng tự động, nhạc voice, AFK"),
            ("4. Chat, Cà Khịa & Cộng Đồng", "community", "Chửi/roast vui, tuyển Staff, poll, giveaway"),
            ("5. Chống Link, Spam & Kiểm Duyệt", "guard", "Chặn/cho phép link, spam, từ cấm, warn/ban"),
            ("6. Xu, Rank & Mini-Game", "economy", "Điểm danh, shop danh hiệu, top rank, tài xỉu..."),
        ]
        options = [
            discord.SelectOption(label=lbl, value=val, description=desc, default=(current_key == val))
            for lbl, val, desc in spec
        ]
        super().__init__(placeholder="Chọn nhóm lệnh muốn xem...", min_values=1, max_values=1, options=options)

    async def callback(self, interaction: discord.Interaction):
        key = self.values[0]
        await interaction.response.edit_message(embed=build_menu_embed(key), view=MenuView(key))


class MenuView(View):
    def __init__(self, current_key: str = "server"):
        super().__init__(timeout=180)
        self.add_item(MenuCategorySelect(current_key))


@bot.tree.command(name="menu", description="Xem hướng dẫn lệnh V16 (Script, Chat & Treo Room)")
async def menu(interaction: discord.Interaction):
    await interaction.response.send_message(embed=build_menu_embed("server"), view=MenuView("server"))


@bot.tree.command(name="postscript", description="Đăng bài chia sẻ Script có khung đẹp mắt & dễ copy")
async def postscript(interaction: discord.Interaction):
    await interaction.response.send_modal(PostScriptModal())


@admin_cmd("setupserver", "[Admin] Dựng server riêng tư: xác thực xong mở kênh, có Role VIP & khu riêng tư")
async def setupserver(
    interaction: discord.Interaction,
    role_thanh_vien: discord.Role | None = None,
    role_vip: discord.Role | None = None,
    role_script: discord.Role | None = None,
    role_treo_room: discord.Role | None = None,
    ten_danh_muc_rieng: str = "⭐ KHU RIÊNG TƯ",
    role_xem_rieng: discord.Role | None = None,
):
    guild = interaction.guild
    if not guild or not guild.me:
        return
    await interaction.response.defer(ephemeral=True)

    me_perms = guild.me.guild_permissions
    missing = []
    if not me_perms.administrator:
        for req_name, has_it in [("Manage Channels", me_perms.manage_channels), ("Manage Roles", me_perms.manage_roles)]:
            if not has_it:
                missing.append(req_name)
    if missing:
        await interaction.followup.send(
            f"❌ Bot thiếu quyền: **{', '.join(missing)}**. Hãy cấp quyền hoặc bật Administrator cho Bot rồi chạy lại `/setupserver`.",
            ephemeral=True,
        )
        return

    bot_top = guild.me.top_role
    high_roles = [
        r for r in (role_thanh_vien, role_vip, role_script, role_treo_room, role_xem_rieng)
        if r is not None and r >= bot_top and r != guild.default_role
    ]
    if high_roles:
        names = ", ".join(f"`{r.name}`" for r in high_roles)
        await interaction.followup.send(
            f"⚠️ Các role sau đang nằm **cao hơn hoặc ngang hàng** với role của Bot (`{bot_top.name}`): {names}.\n"
            f"Hãy kéo role của Bot lên trên các role này trong **Cài đặt Server > Vai trò**.",
            ephemeral=True,
        )
        return

    try:
        member_role = role_thanh_vien or await guild.create_role(
            name="Thành Viên", color=discord.Color.green(), reason="Role mở khóa server sau xác thực con người")
        vip_role = role_vip or await guild.create_role(name="VIP", color=discord.Color.gold(), reason="Role VIP server")
        script_role = role_script or await guild.create_role(
            name="Script Hunter", color=discord.Color.blue(), reason="Role sở thích Script")
        room_role = role_treo_room or await guild.create_role(
            name="Treo Room", color=discord.Color.purple(), reason="Role sở thích Treo Room")

        standard_ow = _build_full_access_overwrites(guild, member_role, vip_role=vip_role)
        voice_ow = _build_full_access_overwrites(guild, member_role, vip_role=vip_role, allow_voice=True)
        readonly_ow = _build_full_access_overwrites(guild, member_role, vip_role=vip_role, allow_member_send=False)

        # Kênh chào mừng & luật: ai cũng đọc được (kể cả chưa xác thực), không ai chat được
        public_readonly_ow = _build_full_access_overwrites(guild, member_role, vip_role=vip_role, allow_member_send=False)
        public_readonly_ow[guild.default_role] = discord.PermissionOverwrite(
            view_channel=True, send_messages=False, read_message_history=True)

        private_zone_roles = [r for r in (role_xem_rieng, vip_role) if r is not None]
        custom_private_ow = _build_full_access_overwrites(
            guild, member_role, vip_role=vip_role, extra_view_roles=private_zone_roles,
            allow_member_view=False, allow_member_send=False, allow_voice=True)
        staff_only_ow = _build_full_access_overwrites(
            guild, member_role, vip_role=None, extra_view_roles=[],
            allow_member_view=False, allow_member_send=False)

        # 1. Khu Xác Thực
        cat_welcome = await guild.create_category("📌 KHU XÁC THỰC")
        ch_welcome = await guild.create_text_channel("👋│chao-mung", category=cat_welcome, overwrites=public_readonly_ow)
        ch_rules = await guild.create_text_channel("📜│luat-le", category=cat_welcome, overwrites=public_readonly_ow)
        ch_verify = await guild.create_text_channel(
            "✅│xac-thuc", category=cat_welcome,
            overwrites={
                guild.default_role: discord.PermissionOverwrite(view_channel=True, send_messages=False, read_message_history=True),
                member_role: discord.PermissionOverwrite(view_channel=False, send_messages=False, read_message_history=False),
                vip_role: discord.PermissionOverwrite(view_channel=False, send_messages=False, read_message_history=False),
            },
        )

        # 2. Cộng đồng & Chat
        cat_chat = await guild.create_category("💬 CỘNG ĐỒNG & CHAT", overwrites=standard_ow)
        ch_roles = await guild.create_text_channel("🎭│nhan-role", category=cat_chat, overwrites=readonly_ow)
        ch_general = await guild.create_text_channel("💭│chat-tong", category=cat_chat)
        await guild.create_text_channel("🔥│khoe-hang-flex", category=cat_chat)
        await guild.create_text_channel("🤖│lenh-bot", category=cat_chat)

        # 3. Script & Tài nguyên
        cat_script = await guild.create_category("📜 KHU SCRIPT & TÀI NGUYÊN", overwrites=standard_ow)
        ch_script = await guild.create_text_channel("⚡│share-script", category=cat_script)
        await guild.create_text_channel("🛠️│thao-luan-script", category=cat_script)

        # 4. Treo Room & Voice
        cat_voice = await guild.create_category("🎧 TREO ROOM & VOICE", overwrites=voice_ow)
        await guild.create_voice_channel("💤 Treo Máy / AFK", category=cat_voice)
        vc_hub = await guild.create_voice_channel("➕ Tạo Room Riêng", category=cat_voice)
        await guild.create_voice_channel("🎮 Phòng Chơi Chung", category=cat_voice)

        # 5. Danh mục riêng
        clean_cat_name = ten_danh_muc_rieng.strip()[:90] or "⭐ KHU RIÊNG TƯ"
        cat_custom = await guild.create_category(clean_cat_name, overwrites=custom_private_ow)
        ch_custom_chat = await guild.create_text_channel("🔒│phong-rieng", category=cat_custom)
        await guild.create_voice_channel("🔒 Room Riêng VIP", category=cat_custom)

        # 6. Hỗ trợ & BQT
        cat_staff = await guild.create_category("🎫 HỖ TRỢ & QUẢN TRỊ", overwrites=standard_ow)
        ch_ticket = await guild.create_text_channel("📩│gui-ticket", category=cat_staff)
        ch_apply = await guild.create_text_channel("📝│tuyen-staff", category=cat_staff)
        ch_log = await guild.create_text_channel("📋│mod-log", category=cat_staff, overwrites=staff_only_ow)

        # Self-role: KHÔNG gồm VIP (tránh member tự cấp VIP cho mình)
        self_rids = [script_role.id, room_role.id]
        await update_config(guild.id, "welcome_channel", ch_welcome.id)
        await update_config(guild.id, "verify_role", member_role.id)
        await update_config(guild.id, "verify_channel", ch_verify.id)
        await update_config(guild.id, "self_roles", _serialize_id_list(self_rids))
        await update_config(guild.id, "allowlink_channels", _serialize_id_list([ch_script.id]))
        await update_config(guild.id, "temp_voice_channel", vc_hub.id)
        await update_config(guild.id, "ticket_category", cat_staff.id)
        await update_config(guild.id, "app_channel", ch_apply.id)
        await update_config(guild.id, "log_channel", ch_log.id)

        await ch_rules.send(embed=discord.Embed(
            title=f"📜 NỘI QUY SERVER — {guild.name}",
            description=(
                "1. Tôn trọng mọi người, không gây war hoặc xúc phạm nặng.\n"
                "2. Vào kênh **✅│xac-thuc** bấm xác thực con người để mở full server (xác thực xong kênh đó sẽ tự ẩn).\n"
                "3. Chỉ gửi link/code script tại khu **📜 KHU SCRIPT & TÀI NGUYÊN**.\n"
                "4. Không spam tin nhắn hoặc gửi link độc hại."
            ),
            color=discord.Color.gold(),
        ))
        await ch_verify.send(embed=discord.Embed(
            title="🛡️ XÁC THỰC CON NGƯỜI ĐỂ VÀO SERVER",
            description=(
                "Server đang khóa riêng tư.\n"
                f"Bấm nút **Xác Thực Con Người (Nhận Role)** bên dưới và giải Captcha để nhận {member_role.mention} và mở toàn bộ kênh!"
            ),
            color=discord.Color.green(),
        ), view=VerifyView())
        await ch_roles.send(embed=discord.Embed(
            title="🎭 NHẬN ROLE SỞ THÍCH",
            description=(
                f"Chọn role phù hợp với bạn:\n"
                f"• {script_role.mention}: Nhận thông báo & thảo luận Script\n"
                f"• {room_role.mention}: Hội anh em hay treo room & voice"
            ),
            color=discord.Color.blurple(),
        ), view=SelfRoleView(self_rids, guild))
        await ch_script.send(embed=discord.Embed(
            title="⚡ KÊNH CHIA SẺ SCRIPT",
            description=(
                "Kênh này đã mở quyền gửi link & code `loadstring(...)` tự do!\n"
                "Dùng `/postscript` để đăng bài script có khung đẹp và nút copy code."
            ),
            color=discord.Color.green(),
        ))
        await ch_custom_chat.send(embed=discord.Embed(
            title=f"🔒 {clean_cat_name}",
            description=(
                f"Danh mục riêng tư dành cho: {role_xem_rieng.mention if role_xem_rieng else 'Role được chỉ định'}, "
                f"{vip_role.mention} và các role quản lý / Admin của server."
            ),
            color=discord.Color.gold(),
        ))
        await ch_ticket.send(embed=discord.Embed(
            title="🎫 TRUNG TÂM HỖ TRỢ",
            description="Gặp sự cố hoặc cần hỗ trợ riêng? Bấm nút bên dưới để mở Ticket.",
            color=discord.Color.teal(),
        ), view=TicketOpenView())
        await ch_general.send("🎉 Hệ thống **Script • Chat • Treo Room** đã sẵn sàng! Gõ `/menu` để xem hướng dẫn.")

        xem_rieng_text = role_xem_rieng.mention if role_xem_rieng else "Chưa chọn thêm (mặc định VIP + Admin/role quản lý)"
        await interaction.followup.send(
            "✅ Đã dựng server hoàn chỉnh!\n"
            f"• Xác thực: {ch_verify.mention} (cấp {member_role.mention}, xác thực xong tự ẩn kênh này)\n"
            f"• Role VIP: {vip_role.mention} (do Admin cấp bằng `/setvip`)\n"
            f"• Danh mục riêng tư: **{clean_cat_name}** (role xem: {xem_rieng_text})\n"
            f"• Admin / chủ server / role quản lý: xem & thao tác mọi kênh.",
            ephemeral=True,
        )
    except discord.HTTPException as e:
        await interaction.followup.send(f"Lỗi khi dựng server: `{e}`", ephemeral=True)


@admin_cmd("setvip", "[Admin] Cấp hoặc gỡ role VIP cho thành viên")
@app_commands.choices(hanh_dong=[
    app_commands.Choice(name="Cấp role VIP", value="add"),
    app_commands.Choice(name="Gỡ role VIP", value="remove"),
])
async def setvip(interaction: discord.Interaction, member: discord.Member, hanh_dong: app_commands.Choice[str], role_vip: discord.Role | None = None):
    if not interaction.guild:
        return
    vip = role_vip or discord.utils.get(interaction.guild.roles, name="VIP")
    if not vip:
        await interaction.response.send_message("Không tìm thấy role `VIP` — hãy chọn tham số `role_vip`.", ephemeral=True)
        return
    block = admin_tools._role_block(interaction, vip)
    if block:
        await interaction.response.send_message(f"❌ {block}", ephemeral=True)
        return
    if hanh_dong.value == "add":
        await member.add_roles(vip, reason=f"Cấp role VIP bởi {interaction.user}")
        await interaction.response.send_message(f"Đã cấp role {vip.mention} cho {member.mention}!")
    else:
        await member.remove_roles(vip, reason=f"Gỡ role VIP bởi {interaction.user}")
        await interaction.response.send_message(f"Đã gỡ role {vip.mention} khỏi {member.mention}.")


@bot.tree.command(name="ping", description="Kiểm tra tốc độ phản hồi (ping) của Bot")
async def ping(interaction: discord.Interaction):
    await interaction.response.send_message(f"🏓 Pong! Độ trễ hiện tại: **{round(bot.latency * 1000)} ms**")


@bot.tree.command(name="chui", description="Chửi / cà khịa thẳng mặt một người vui vẻ trong kênh")
async def chui(interaction: discord.Interaction, member: discord.Member, loi_mang: str | None = None):
    if loi_mang and loi_mang.strip():
        await interaction.response.send_message(f"🔥 {member.mention}, nghe cho rõ đây: **{loi_mang.strip()[:260]}**")
    else:
        await interaction.response.send_message(f"🔥 {random.choice(ROAST_LINES).format(target=member.mention)}")


@bot.tree.command(name="roast", description="Cà khịa thẳng mặt ngẫu nhiên một người")
async def roast(interaction: discord.Interaction, member: discord.Member):
    await interaction.response.send_message(f"💥 {random.choice(ROAST_LINES).format(target=member.mention)}")


@bot.tree.command(name="tuyenadmin", description="Mở form đăng ký tuyển Admin / Staff và gửi duyệt")
async def tuyenadmin(interaction: discord.Interaction):
    await interaction.response.send_modal(AdminApplyModal())


@bot.tree.command(name="shop", description="Xem cửa hàng danh hiệu đổi bằng Xu")
async def shop(interaction: discord.Interaction):
    embed = discord.Embed(
        title="🛒 CỬA HÀNG DANH HIỆU SERVER",
        description="Dùng lệnh `/buytitle` để mua danh hiệu hiển thị trên `/rank`.",
        color=discord.Color.gold(),
    )
    for code, (title_name, price) in TITLE_SHOP.items():
        embed.add_field(name=f"{title_name} (`{code}`)", value=f"Giá: **{price:,} Xu**", inline=True)
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="buytitle", description="Mua danh hiệu trong cửa hàng bằng Xu")
@app_commands.choices(goi=[
    app_commands.Choice(name="VIP Member (5,000 Xu)", value="vip"),
    app_commands.Choice(name="Thợ Săn Script (12,000 Xu)", value="script_hunter"),
    app_commands.Choice(name="Đại Gia Server (25,000 Xu)", value="dai_gia"),
    app_commands.Choice(name="Huyền Thoại SV (50,000 Xu)", value="huyen_thoai"),
])
async def buytitle(interaction: discord.Interaction, goi: app_commands.Choice[str]):
    title_name, price = TITLE_SHOP[goi.value]
    uid = interaction.user.id
    async with user_lock(uid):
        u = await get_user(uid)
        if u["xu"] < price:
            await interaction.response.send_message(f"Bạn cần **{price:,} Xu** để mua danh hiệu **{title_name}**!", ephemeral=True)
            return
        await add_xu(uid, -price)
        await set_user_fields(uid, title=title_name)
    await interaction.response.send_message(f"Chúc mừng {interaction.user.mention} đã sở hữu danh hiệu **{title_name}**!")


@bot.tree.command(name="poll", description="Tạo thăm dò ý kiến nhanh (2 đến 4 lựa chọn)")
async def poll(
    interaction: discord.Interaction, cau_hoi: str, lua_chon_1: str, lua_chon_2: str,
    lua_chon_3: str | None = None, lua_chon_4: str | None = None,
):
    choices = [c.strip() for c in (lua_chon_1, lua_chon_2, lua_chon_3, lua_chon_4) if c and c.strip()]
    emojis = ["1️⃣", "2️⃣", "3️⃣", "4️⃣"]
    embed = discord.Embed(
        title=f"📊 THĂM DÒ: {cau_hoi.strip()[:180]}",
        description="\n".join(f"{emojis[i]} {opt}" for i, opt in enumerate(choices)),
        color=discord.Color.teal(),
    )
    embed.set_footer(text=f"Tạo bởi {interaction.user.display_name}")
    await interaction.response.send_message(embed=embed)
    msg = await interaction.original_response()
    for i in range(len(choices)):
        try:
            await msg.add_reaction(emojis[i])
        except discord.HTTPException:
            pass


@bot.tree.command(name="remind", description="Đặt nhắc nhở sau số phút (1 - 1440 phút)")
async def remind(interaction: discord.Interaction, phut: int, noi_dung: str):
    if phut < 1 or phut > 1440:
        await interaction.response.send_message("Số phút phải từ 1 đến 1440!", ephemeral=True)
        return
    clean_msg = noi_dung.strip()[:300]
    await interaction.response.send_message(f"⏰ Đã hẹn nhắc bạn sau **{phut} phút**: `{clean_msg}`", ephemeral=True)
    user, channel = interaction.user, interaction.channel

    async def _worker():
        await asyncio.sleep(phut * 60)
        try:
            await user.send(f"⏰ **NHẮC NHỞ**: {clean_msg}")
        except discord.HTTPException:
            if isinstance(channel, discord.TextChannel):
                await safe_send(channel, f"⏰ {user.mention}, tới giờ rồi: **{clean_msg}**")

    bot.spawn(_worker())


async def _admin_target_channel(guild: discord.Guild):
    cfg = await get_server_config(guild.id)
    target_id = cfg["log_channel"] or cfg["app_channel"]
    ch = guild.get_channel(target_id) if target_id else None
    return ch if isinstance(ch, discord.TextChannel) else None


@bot.tree.command(name="gopy", description="Gửi góp ý cho server tới kênh quản trị")
async def gopy(interaction: discord.Interaction, noi_dung: str):
    if not interaction.guild:
        return
    ch = await _admin_target_channel(interaction.guild)
    if not ch:
        await interaction.response.send_message("Server chưa cài kênh nhận góp ý/log.", ephemeral=True)
        return
    embed = discord.Embed(
        title="GÓP Ý TỪ THÀNH VIÊN", description=noi_dung.strip()[:1000],
        color=discord.Color.teal(), timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    embed.set_author(name=f"{interaction.user} ({interaction.user.id})", icon_url=interaction.user.display_avatar.url)
    await safe_send(ch, embed=embed)
    await interaction.response.send_message("Đã gửi góp ý của bạn tới Ban Quản Trị!", ephemeral=True)


@bot.tree.command(name="baocao", description="Báo cáo vi phạm riêng tư tới Ban Quản Trị")
async def baocao(interaction: discord.Interaction, doi_tuong: str, ly_do: str):
    if not interaction.guild:
        return
    ch = await _admin_target_channel(interaction.guild)
    if not ch:
        await interaction.response.send_message("Server chưa cài kênh nhận báo cáo/log.", ephemeral=True)
        return
    embed = discord.Embed(title="BÁO CÁO VI PHẠM", color=discord.Color.red(), timestamp=datetime.datetime.now(datetime.timezone.utc))
    embed.add_field(name="Người báo cáo", value=f"{interaction.user.mention} (`{interaction.user.id}`)", inline=False)
    embed.add_field(name="Đối tượng / Kênh", value=doi_tuong[:200], inline=False)
    embed.add_field(name="Chi tiết", value=ly_do[:800], inline=False)
    await safe_send(ch, embed=embed)
    await interaction.response.send_message("Đã gửi báo cáo kín tới Ban Quản Trị.", ephemeral=True)


@bot.tree.command(name="afk", description="Bật trạng thái AFK / Treo máy")
async def afk(interaction: discord.Interaction, ly_do: str = "Đang treo máy"):
    clean_reason = ly_do.strip()[:120] or "Đang treo máy"
    bot.afk_users[interaction.user.id] = clean_reason
    await set_user_fields(interaction.user.id, afk_reason=clean_reason)
    await interaction.response.send_message(f"💤 Đã bật AFK cho {interaction.user.mention}: `{clean_reason}`")


@bot.tree.command(name="giveaway", description="Tạo Giveaway nhanh với nút bấm tham gia và bốc thăm")
async def giveaway(interaction: discord.Interaction, phan_thuong: str, mo_ta: str = "Bấm nút bên dưới để tham gia!"):
    if not interaction.guild:
        return
    prize = phan_thuong.strip()[:120]
    embed = discord.Embed(
        title=f"🎁 GIVEAWAY: {prize}", description=mo_ta.strip()[:800],
        color=discord.Color.gold(), timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    embed.set_footer(text=f"Tổ chức bởi {interaction.user.display_name}")
    await interaction.response.send_message(embed=embed, view=GiveawayView())
    msg = await interaction.original_response()
    await _db(_ga_create_sync, msg.id, interaction.guild.id, prize, interaction.user.id)


# =============================================================================
# 17. LỆNH ADMIN: KÊNH XÁC THỰC, TICKET, ROLE
# =============================================================================
def _slug(text: str, default: str) -> str:
    return "-".join(text.strip().lower().split())[:40] or default


@admin_cmd("createverifychannel", "[Admin] Tạo kênh riêng có xác thực con người (Captcha) trước khi cấp Role")
async def createverifychannel(
    interaction: discord.Interaction, role: discord.Role,
    ten_kenh: str = "xac-thuc-con-nguoi", category: discord.CategoryChannel | None = None,
):
    guild = interaction.guild
    if not guild:
        return
    await interaction.response.defer(ephemeral=True)
    await update_config(guild.id, "verify_role", role.id)
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=True, send_messages=False, read_message_history=True),
        role: discord.PermissionOverwrite(view_channel=False, send_messages=False, read_message_history=False),
    }
    try:
        ch = await guild.create_text_channel(
            name=_slug(ten_kenh, "xac-thuc-con-nguoi"), category=category, overwrites=overwrites,
            reason="Tạo kênh xác thực con người")
    except discord.HTTPException as e:
        await interaction.followup.send(f"Không thể tạo kênh: `{e}`", ephemeral=True)
        return
    await update_config(guild.id, "verify_channel", ch.id)
    embed = discord.Embed(
        title="🛡️ XÁC THỰC CON NGƯỜI TRƯỚC KHI NHẬN ROLE",
        description=(
            f"Chào mừng bạn đến **{guild.name}**!\n"
            f"Để chống bot/spam, hãy bấm nút **Xác Thực Con Người (Nhận Role)** bên dưới và vượt qua thử thách Captcha.\n"
            f"Sau khi xác thực đúng, bạn sẽ tự động nhận role {role.mention} và kênh này sẽ tự ẩn."
        ),
        color=discord.Color.green(),
    )
    await ch.send(embed=embed, view=VerifyView())
    await interaction.followup.send(f"Đã tạo kênh xác thực {ch.mention} (cấp role **{role.name}** sau Captcha)!", ephemeral=True)


@admin_cmd("createticketchannel", "[Admin] Tạo kênh mới + nút Ticket + chọn Role hỗ trợ ngay")
async def createticketchannel(
    interaction: discord.Interaction, ten_kenh: str = "gui-ticket",
    category: discord.CategoryChannel | None = None,
    role_1: discord.Role | None = None, role_2: discord.Role | None = None, role_3: discord.Role | None = None,
):
    guild = interaction.guild
    if not guild:
        return
    await interaction.response.defer(ephemeral=True)
    chosen = [r for r in (role_1, role_2, role_3) if r is not None]
    if chosen:
        await update_config(guild.id, "ticket_roles", _serialize_id_list([r.id for r in chosen]))
    if category:
        await update_config(guild.id, "ticket_category", category.id)
    try:
        ch = await guild.create_text_channel(name=_slug(ten_kenh, "gui-ticket"), category=category, reason="Tạo kênh Ticket 1-click")
    except discord.HTTPException as e:
        await interaction.followup.send(f"Không thể tạo kênh mới: `{e}`", ephemeral=True)
        return
    role_text = ", ".join(r.mention for r in chosen) if chosen else "Mặc định Admin/Quản lý"
    embed = discord.Embed(
        title="🎫 TRUNG TÂM GỬI TICKET HỖ TRỢ",
        description=f"Bấm nút **Tạo Ticket Hỗ Trợ** bên dưới để mở phòng chat riêng.\n**Role có quyền vào xử lý Ticket:** {role_text}",
        color=discord.Color.teal(),
    )
    await ch.send(embed=embed, view=TicketOpenView())
    await interaction.followup.send(f"Đã tạo kênh {ch.mention} kèm nút Ticket! (Role hỗ trợ: {role_text})", ephemeral=True)


async def _is_ticket_channel(channel) -> bool:
    return isinstance(channel, discord.TextChannel) and (await get_ticket_owner(channel.id)) is not None


@perm_cmd("ticketadd", "[Admin] Thêm 1 thành viên vào phòng Ticket hiện tại", manage_channels=True)
async def ticketadd(interaction: discord.Interaction, member: discord.Member):
    if not await _is_ticket_channel(interaction.channel):
        await interaction.response.send_message("Lệnh này chỉ dùng trong phòng Ticket!", ephemeral=True)
        return
    await interaction.channel.set_permissions(member, view_channel=True, send_messages=True, read_message_history=True)
    await interaction.response.send_message(f"Đã thêm {member.mention} vào phòng ticket này.")


@perm_cmd("ticketremove", "[Admin] Gỡ 1 thành viên khỏi phòng Ticket hiện tại", manage_channels=True)
async def ticketremove(interaction: discord.Interaction, member: discord.Member):
    if not await _is_ticket_channel(interaction.channel):
        await interaction.response.send_message("Lệnh này chỉ dùng trong phòng Ticket!", ephemeral=True)
        return
    await interaction.channel.set_permissions(member, overwrite=None)
    await interaction.response.send_message(f"Đã gỡ {member.mention} khỏi phòng ticket này.")


@admin_cmd("setticketroles", "[Admin] Đặt danh sách Role (1-4 role) được vào phòng Ticket riêng")
async def setticketroles(
    interaction: discord.Interaction, role_1: discord.Role, role_2: discord.Role | None = None,
    role_3: discord.Role | None = None, role_4: discord.Role | None = None,
):
    if not interaction.guild:
        return
    roles = [r for r in (role_1, role_2, role_3, role_4) if r is not None]
    rids = list(dict.fromkeys(r.id for r in roles))
    await update_config(interaction.guild.id, "ticket_roles", _serialize_id_list(rids))
    await interaction.response.send_message(f"Đã đặt danh sách Role xử lý Ticket: **{', '.join(r.name for r in roles)}**.", ephemeral=True)


def _make_role_list_cmds(prefix: str, key: str, label: str):
    @admin_cmd(f"add{prefix}", f"[Admin] Thêm 1 Role vào danh sách {label}")
    async def _add(interaction: discord.Interaction, role: discord.Role):
        if not interaction.guild:
            return
        cfg = await get_server_config(interaction.guild.id)
        rids = cfg[key]
        if role.id not in rids:
            rids.append(role.id)
            await update_config(interaction.guild.id, key, _serialize_id_list(rids))
        await interaction.response.send_message(f"Đã thêm role **{role.name}** vào danh sách {label}.", ephemeral=True)

    @admin_cmd(f"remove{prefix}", f"[Admin] Xóa 1 Role khỏi danh sách {label}")
    async def _remove(interaction: discord.Interaction, role: discord.Role):
        if not interaction.guild:
            return
        cfg = await get_server_config(interaction.guild.id)
        rids = [x for x in cfg[key] if x != role.id]
        await update_config(interaction.guild.id, key, _serialize_id_list(rids))
        await interaction.response.send_message(f"Đã gỡ role **{role.name}** khỏi danh sách {label}.", ephemeral=True)


_make_role_list_cmds("ticketrole", "ticket_roles", "xử lý Ticket")


@admin_cmd("addselfrole", "[Admin] Thêm Role vào danh sách thành viên tự lấy")
async def addselfrole(interaction: discord.Interaction, role: discord.Role):
    if not interaction.guild:
        return
    if admin_tools._is_dangerous(role):
        await interaction.response.send_message("❌ Role có quyền quản trị không được đưa vào danh sách tự lấy.", ephemeral=True)
        return
    cfg = await get_server_config(interaction.guild.id)
    rids = cfg["self_roles"]
    if role.id not in rids:
        rids.append(role.id)
        await update_config(interaction.guild.id, "self_roles", _serialize_id_list(rids))
    await interaction.response.send_message(f"Đã thêm role **{role.name}** vào danh sách tự chọn.", ephemeral=True)


@admin_cmd("removeselfrole", "[Admin] Gỡ Role khỏi danh sách thành viên tự lấy")
async def removeselfrole(interaction: discord.Interaction, role: discord.Role):
    if not interaction.guild:
        return
    cfg = await get_server_config(interaction.guild.id)
    rids = [x for x in cfg["self_roles"] if x != role.id]
    await update_config(interaction.guild.id, "self_roles", _serialize_id_list(rids))
    await interaction.response.send_message(f"Đã gỡ role **{role.name}** khỏi danh sách tự chọn.", ephemeral=True)


@admin_cmd("createrolechannel", "[Admin] Tạo kênh riêng có menu cho thành viên tự lấy role mình muốn")
async def createrolechannel(
    interaction: discord.Interaction, ten_kenh: str = "nhan-role",
    category: discord.CategoryChannel | None = None,
    role_1: discord.Role | None = None, role_2: discord.Role | None = None,
    role_3: discord.Role | None = None, role_4: discord.Role | None = None,
):
    guild = interaction.guild
    if not guild:
        return
    await interaction.response.defer(ephemeral=True)
    cfg = await get_server_config(guild.id)
    rids = list(cfg["self_roles"])
    for r in (role_1, role_2, role_3, role_4):
        if r and r.id not in rids and not admin_tools._is_dangerous(r):
            rids.append(r.id)
    await update_config(guild.id, "self_roles", _serialize_id_list(rids))
    try:
        ch = await guild.create_text_channel(name=_slug(ten_kenh, "nhan-role"), category=category, reason="Tạo kênh lấy Role tự chọn")
    except discord.HTTPException as e:
        await interaction.followup.send(f"Không thể tạo kênh: `{e}`", ephemeral=True)
        return
    role_mentions = [f"<@&{rid}>" for rid in rids if guild.get_role(rid)]
    embed = discord.Embed(
        title="🎭 CHỌN ROLE TỰ ĐỘNG",
        description="Bấm vào menu bên dưới để tự lấy hoặc gỡ role anh em thích:\n"
        + ("\n".join(f"• {m}" for m in role_mentions) if role_mentions else "Chưa có role nào."),
        color=discord.Color.blurple(),
    )
    await ch.send(embed=embed, view=SelfRoleView(rids, guild))
    await interaction.followup.send(f"Đã tạo kênh lấy role {ch.mention}!", ephemeral=True)


@perm_cmd("addrole", "[Admin] Cấp 1 Role cho thành viên", manage_roles=True)
async def addrole(interaction: discord.Interaction, member: discord.Member, role: discord.Role):
    block = admin_tools._role_block(interaction, role)
    if block:
        await interaction.response.send_message(f"❌ {block}", ephemeral=True)
        return
    await member.add_roles(role, reason=f"Cấp role bởi {interaction.user}")
    await interaction.response.send_message(f"Đã cấp role **{role.name}** cho {member.mention}.")


@perm_cmd("removerole", "[Admin] Gỡ 1 Role khỏi thành viên", manage_roles=True)
async def removerole(interaction: discord.Interaction, member: discord.Member, role: discord.Role):
    block = admin_tools._role_block(interaction, role)
    if block:
        await interaction.response.send_message(f"❌ {block}", ephemeral=True)
        return
    await member.remove_roles(role, reason=f"Gỡ role bởi {interaction.user}")
    await interaction.response.send_message(f"Đã gỡ role **{role.name}** khỏi {member.mention}.")


@admin_cmd("roleall", "[Admin] Cấp hoặc gỡ 1 Role hàng loạt cho toàn bộ thành viên")
@app_commands.choices(hanh_dong=[
    app_commands.Choice(name="Cấp role cho tất cả member", value="add"),
    app_commands.Choice(name="Gỡ role khỏi tất cả member", value="remove"),
])
async def roleall(interaction: discord.Interaction, hanh_dong: app_commands.Choice[str], role: discord.Role):
    if not interaction.guild:
        return
    block = admin_tools._role_block(interaction, role)
    if block:
        await interaction.response.send_message(f"❌ {block}", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    changed = 0
    for m in list(interaction.guild.members):
        if m.bot:
            continue
        try:
            if hanh_dong.value == "add" and role not in m.roles:
                await m.add_roles(role, reason="Roleall add")
                changed += 1
                await asyncio.sleep(0.3)
            elif hanh_dong.value == "remove" and role in m.roles:
                await m.remove_roles(role, reason="Roleall remove")
                changed += 1
                await asyncio.sleep(0.3)
        except discord.HTTPException:
            pass
    await interaction.followup.send(f"Hoàn tất! Đã cập nhật role **{role.name}** cho **{changed}** thành viên.", ephemeral=True)


@perm_cmd("say", "[Admin] Cho bot gửi tin nhắn thay vào kênh", manage_messages=True)
async def say(interaction: discord.Interaction, noi_dung: str, channel: discord.TextChannel | None = None):
    target = channel or interaction.channel
    if not isinstance(target, discord.TextChannel):
        return
    await target.send(noi_dung[:1900], allowed_mentions=discord.AllowedMentions.none())
    await interaction.response.send_message(f"Đã gửi tin nhắn vào {target.mention}.", ephemeral=True)


@perm_cmd("purgeuser", "[Admin] Xóa các tin nhắn gần đây của 1 thành viên trong kênh", manage_messages=True)
async def purgeuser(interaction: discord.Interaction, member: discord.Member, so_luong_quet: int = 50):
    if not isinstance(interaction.channel, discord.TextChannel):
        return
    limit_val = max(1, min(100, so_luong_quet))
    await interaction.response.defer(ephemeral=True)
    deleted = await interaction.channel.purge(limit=limit_val, check=lambda m: m.author.id == member.id)
    await interaction.followup.send(f"Đã xóa **{len(deleted)}** tin nhắn của {member.mention}.", ephemeral=True)


@bot.tree.command(name="membercount", description="Xem thống kê số lượng thành viên và bot của server")
async def membercount(interaction: discord.Interaction):
    g = interaction.guild
    if not g:
        return
    bots = sum(1 for m in g.members if m.bot)
    humans = max(0, (g.member_count or 0) - bots)
    embed = discord.Embed(title=f"THỐNG KÊ THÀNH VIÊN — {g.name}", color=discord.Color.green())
    embed.add_field(name="Tổng cộng", value=str(g.member_count), inline=True)
    embed.add_field(name="Thành viên thật", value=str(humans), inline=True)
    embed.add_field(name="Bot", value=str(bots), inline=True)
    await interaction.response.send_message(embed=embed)


# ---- Anti-Link / Anti-Spam: cấu hình theo kênh ----
def _make_mode_cmd(name: str, desc: str, key: str, label: str, choices: list):
    @admin_cmd(name, desc)
    @app_commands.choices(che_do=choices)
    async def _cmd(interaction: discord.Interaction, che_do: app_commands.Choice[str]):
        if not interaction.guild:
            return
        await update_config(interaction.guild.id, key, che_do.value)
        await interaction.response.send_message(f"Đã đổi chế độ {label} sang: **{che_do.name}**.")


_make_mode_cmd(
    "antilinkmode", "[Admin] Chọn phạm vi chặn link: toàn server hoặc chỉ các kênh đã chọn", "antilink_mode", "Anti-Link",
    [app_commands.Choice(name="Toàn server (trừ kênh cho phép gửi link)", value="all"),
     app_commands.Choice(name="Chỉ chặn ở danh sách kênh đã chọn", value="selected")],
)
_make_mode_cmd(
    "antispammode", "[Admin] Chọn phạm vi chống spam: toàn server hoặc chỉ các kênh đã chọn", "antispam_mode", "Anti-Spam",
    [app_commands.Choice(name="Toàn server (trừ kênh cho phép chat nhanh)", value="all"),
     app_commands.Choice(name="Chỉ chống spam ở danh sách kênh đã chọn", value="selected")],
)


def _make_channel_list_cmd(name: str, desc: str, add_key: str | None, remove_key: str | None, reply: str):
    @admin_cmd(name, desc)
    async def _cmd(interaction: discord.Interaction, channel: discord.TextChannel):
        if not interaction.guild:
            return
        cfg = await get_server_config(interaction.guild.id)
        if add_key:
            ids = cfg[add_key]
            if channel.id not in ids:
                ids.append(channel.id)
                await update_config(interaction.guild.id, add_key, _serialize_id_list(ids))
        if remove_key:
            ids = [x for x in cfg[remove_key] if x != channel.id]
            await update_config(interaction.guild.id, remove_key, _serialize_id_list(ids))
        await interaction.response.send_message(reply.format(ch=channel.mention))


_make_channel_list_cmd("addlinkchannel", "[Admin] Thêm kênh vào danh sách bị chặn gửi link",
                       "antilink_channels", "allowlink_channels", "Đã thêm {ch} vào danh sách **kênh bị chặn link**.")
_make_channel_list_cmd("removelinkchannel", "[Admin] Gỡ kênh khỏi danh sách bị chặn gửi link",
                       None, "antilink_channels", "Đã gỡ {ch} khỏi danh sách kênh bị chặn link.")
_make_channel_list_cmd("allowlink", "[Admin] Cho phép gửi link/script tự do tại 1 kênh (miễn trừ Anti-Link)",
                       "allowlink_channels", "antilink_channels", "Đã **cho phép gửi link & script tự do** tại {ch}!")
_make_channel_list_cmd("disallowlink", "[Admin] Tắt miễn trừ gửi link tại 1 kênh",
                       None, "allowlink_channels", "Đã tắt miễn trừ gửi link tại {ch}.")
_make_channel_list_cmd("addspamchannel", "[Admin] Thêm kênh vào danh sách bị chống spam nhanh",
                       "antispam_channels", "allowspam_channels", "Đã thêm {ch} vào danh sách **kênh chống spam**.")
_make_channel_list_cmd("removespamchannel", "[Admin] Gỡ kênh khỏi danh sách bị chống spam nhanh",
                       None, "antispam_channels", "Đã gỡ {ch} khỏi danh sách kênh chống spam.")
_make_channel_list_cmd("allowspam", "[Admin] Cho phép nhắn nhanh tại 1 kênh (miễn trừ Anti-Spam)",
                       "allowspam_channels", "antispam_channels", "Đã **miễn trừ Anti-Spam** cho kênh {ch}!")
_make_channel_list_cmd("disallowspam", "[Admin] Tắt miễn trừ Anti-Spam tại 1 kênh",
                       None, "allowspam_channels", "Đã tắt miễn trừ Anti-Spam tại {ch}.")


# =============================================================================
# 18. LỆNH QUẢN TRỊ KHÁC
# =============================================================================
@admin_cmd("serverconfig", "[Admin] Xem toàn bộ cấu hình hiện tại của Server")
async def serverconfig(interaction: discord.Interaction):
    g = interaction.guild
    if not g:
        return
    cfg = await get_server_config(g.id)

    def fmt_ch(cid):
        return f"<#{cid}>" if cid else "`Chưa đặt`"

    def fmt_ch_list(cids):
        return ", ".join(f"<#{x}>" for x in cids[:12]) if cids else "`Trống`"

    def fmt_role_list(rids):
        return ", ".join(f"<@&{x}>" for x in rids[:12]) if rids else "`Mặc định Admin/Mod`"

    def fmt_role(rid):
        return f"<@&{rid}>" if rid else "`Chưa đặt`"

    embed = discord.Embed(title=f"CẤU HÌNH SERVER: {g.name}", color=discord.Color.blurple())
    embed.add_field(name="Kênh Chào Mừng", value=fmt_ch(cfg["welcome_channel"]), inline=True)
    embed.add_field(name="Kênh Tiễn Biệt", value=fmt_ch(cfg["goodbye_channel"]), inline=True)
    embed.add_field(name="Kênh Log", value=fmt_ch(cfg["log_channel"]), inline=True)
    embed.add_field(name="Kênh Duyệt Đơn Admin", value=fmt_ch(cfg["app_channel"]), inline=True)
    embed.add_field(name="Kênh Bẫy Anti-Nuke", value=fmt_ch(cfg["trap_channel"]), inline=True)
    embed.add_field(name="Trạm Tạo Room Riêng", value=fmt_ch(cfg["temp_voice_channel"]), inline=True)
    embed.add_field(name="Auto Role", value=fmt_role(cfg["auto_role"]), inline=True)
    embed.add_field(name="Verify Role", value=fmt_role(cfg["verify_role"]), inline=True)
    embed.add_field(name="Kênh Xác Thực", value=fmt_ch(cfg["verify_channel"]), inline=True)
    embed.add_field(name="Staff Role", value=fmt_role(cfg["staff_role"]), inline=True)
    embed.add_field(name="Role Xử Lý Ticket", value=fmt_role_list(cfg["ticket_roles"]), inline=False)
    embed.add_field(name="Self-Role Tự Chọn", value=fmt_role_list(cfg["self_roles"]), inline=False)
    embed.add_field(
        name=f"Anti-Link ({'BẬT' if cfg['antilink'] else 'TẮT'} — Mode: {cfg['antilink_mode']})",
        value=f"Kênh chặn: {fmt_ch_list(cfg['antilink_channels'])}\nKênh cho phép link/script: {fmt_ch_list(cfg['allowlink_channels'])}",
        inline=False,
    )
    embed.add_field(
        name=f"Anti-Spam ({'BẬT' if cfg['antispam'] else 'TẮT'} — Mode: {cfg['antispam_mode']}) | Anti-Nuke: {'BẬT' if cfg['antinuke'] else 'TẮT'}",
        value=f"Kênh chặn spam: {fmt_ch_list(cfg['antispam_channels'])}\nKênh miễn trừ spam: {fmt_ch_list(cfg['allowspam_channels'])}",
        inline=False,
    )
    await interaction.response.send_message(embed=embed, ephemeral=True)


@admin_cmd("verifypanel", "[Admin] Đăng bảng Nội Quy & nút Xác Minh Con Người nhận Role")
async def verifypanel(
    interaction: discord.Interaction, role: discord.Role,
    noi_quy: str = "1. Tôn trọng mọi người.\n2. Không spam, không gửi link độc hại.\n3. Tuân thủ hướng dẫn của Admin/Staff.",
):
    if not interaction.guild or not isinstance(interaction.channel, discord.TextChannel):
        return
    await update_config(interaction.guild.id, "verify_role", role.id)
    await update_config(interaction.guild.id, "verify_channel", interaction.channel.id)
    embed = discord.Embed(
        title=f"🛡️ NỘI QUY & XÁC THỰC CON NGƯỜI — {interaction.guild.name}",
        description=f"{noi_quy}\n\nBấm nút **Xác Thực Con Người (Nhận Role)** bên dưới và giải Captcha để nhận role {role.mention}!",
        color=discord.Color.green(),
    )
    await interaction.channel.send(embed=embed, view=VerifyView())
    await interaction.response.send_message(f"Đã đăng bảng Xác Thực Con Người (cấp role **{role.name}**).", ephemeral=True)


@admin_cmd("settempvoice", "[Admin] Chọn kênh Voice làm trạm tạo phòng thoại riêng tự động")
async def settempvoice(interaction: discord.Interaction, channel: discord.VoiceChannel):
    if not interaction.guild:
        return
    await update_config(interaction.guild.id, "temp_voice_channel", channel.id)
    await interaction.response.send_message(f"Đã đặt {channel.mention} làm trạm tạo phòng thoại/treo room riêng tự động.")


def _make_channel_setter(name: str, key: str, desc: str, reply: str):
    @admin_cmd(name, desc)
    async def _cmd(interaction: discord.Interaction, channel: discord.TextChannel):
        if not interaction.guild:
            return
        await update_config(interaction.guild.id, key, channel.id)
        await interaction.response.send_message(reply.format(ch=channel.mention))


_make_channel_setter("setappchannel", "app_channel", "[Admin] Đặt kênh nhận đơn tuyển Admin / Staff", "Đã đặt {ch} làm kênh nhận đơn tuyển Admin/Staff.")
_make_channel_setter("settrapchannel", "trap_channel", "[Admin] Đặt kênh bẫy: ai nhắn vào bị BAN ngay", "Đã bật **Kênh bẫy** tại {ch}. Vi phạm sẽ bị **BAN** ngay lập tức.")
_make_channel_setter("setlogchannel", "log_channel", "[Admin] Đặt kênh ghi nhật ký (Mod, Anti-Nuke, Tin nhắn)", "Đã đặt {ch} làm kênh log.")
_make_channel_setter("setwelcome", "welcome_channel", "[Admin] Đặt kênh chào mừng thành viên", "Đã đặt {ch} làm kênh chào mừng.")
_make_channel_setter("setgoodbye", "goodbye_channel", "[Admin] Đặt kênh thông báo rời server", "Đã đặt {ch} làm kênh tiễn biệt.")


@admin_cmd("setstaffrole", "[Admin] Đặt Role tự động cấp khi duyệt đơn Admin/Staff")
async def setstaffrole(interaction: discord.Interaction, role: discord.Role):
    if not interaction.guild:
        return
    await update_config(interaction.guild.id, "staff_role", role.id)
    await interaction.response.send_message(f"Khi duyệt đơn thành công, bot sẽ tự cấp role **{role.name}**.")


@admin_cmd("setautorole", "[Admin] Tự động cấp role cho thành viên mới")
async def setautorole(interaction: discord.Interaction, role: discord.Role):
    if not interaction.guild:
        return
    await update_config(interaction.guild.id, "auto_role", role.id)
    await interaction.response.send_message(f"Thành viên mới sẽ tự nhận role **{role.name}**.")


@admin_cmd("cleartrapchannel", "[Admin] Tắt kênh bẫy hiện tại")
async def cleartrapchannel(interaction: discord.Interaction):
    if not interaction.guild:
        return
    await update_config(interaction.guild.id, "trap_channel", None)
    await interaction.response.send_message("Đã tắt kênh bẫy.")


@admin_cmd("botstatus", "[Admin] Kiểm tra trạng thái hoạt động, uptime & DB của Bot")
async def botstatus(interaction: discord.Interaction):
    delta = datetime.datetime.now(datetime.timezone.utc) - bot.start_time
    hours, rem = divmod(int(delta.total_seconds()), 3600)
    minutes, seconds = divmod(rem, 60)
    db_size = os.path.getsize(DB_FILE) if os.path.exists(DB_FILE) else 0
    embed = discord.Embed(title="TRẠNG THÁI BOT V16", color=discord.Color.green())
    embed.add_field(name="Ping WebSocket", value=f"{round(bot.latency * 1000)} ms", inline=True)
    embed.add_field(name="Uptime", value=f"{hours}h {minutes}m {seconds}s", inline=True)
    embed.add_field(name="Python", value=sys.version.split()[0], inline=True)
    embed.add_field(name="Số Server", value=str(len(bot.guilds)), inline=True)
    embed.add_field(name="Kích thước DB", value=f"{db_size:,} bytes", inline=True)
    embed.add_field(name="Đường dẫn DB", value=f"`{DB_FILE}`", inline=False)
    await interaction.response.send_message(embed=embed, ephemeral=True)


@admin_cmd("badwords", "[Admin] Xem danh sách các từ cấm hiện tại của Server")
async def badwords(interaction: discord.Interaction):
    if not interaction.guild:
        return
    words = (await get_server_config(interaction.guild.id))["badwords"]
    if not words:
        await interaction.response.send_message("Server hiện chưa có từ cấm nào.", ephemeral=True)
        return
    formatted = ", ".join(f"`{w}`" for w in words)
    await interaction.response.send_message(f"🚫 **Danh sách từ bị chặn ({len(words)} từ):**\n{formatted}"[:1990], ephemeral=True)


@admin_cmd("badword", "[Admin] Thêm từ cấm")
async def badword(interaction: discord.Interaction, tu_cam: str):
    if not interaction.guild:
        return
    words = (await get_server_config(interaction.guild.id))["badwords"]
    w = tu_cam.strip().lower().replace(",", "")
    if w and w not in words:
        words.append(w)
        await update_config(interaction.guild.id, "badwords", ",".join(words))
    await interaction.response.send_message(f"Đã thêm từ cấm `{w}`.")


@admin_cmd("removebadword", "[Admin] Xóa một từ cấm")
async def removebadword(interaction: discord.Interaction, tu_cam: str):
    if not interaction.guild:
        return
    w = tu_cam.strip().lower()
    words = [x for x in (await get_server_config(interaction.guild.id))["badwords"] if x != w]
    await update_config(interaction.guild.id, "badwords", ",".join(words))
    await interaction.response.send_message(f"Đã xóa từ cấm `{w}`.")


def _make_toggle_cmd(name: str, desc: str, key: str, label: str):
    @admin_cmd(name, desc)
    async def _cmd(interaction: discord.Interaction, trang_thai: app_commands.Range[int, 0, 1]):
        if not interaction.guild:
            return
        await update_config(interaction.guild.id, key, trang_thai)
        await interaction.response.send_message(f"Đã **{'BẬT' if trang_thai == 1 else 'TẮT'}** {label}.")


_make_toggle_cmd("togglelink", "[Admin] Bật/Tắt chống link (1: Bật, 0: Tắt)", "antilink", "chống link")
_make_toggle_cmd("toggleantispam", "[Admin] Bật/Tắt chống spam nhanh (1: Bật, 0: Tắt)", "antispam", "chống spam nhanh")
_make_toggle_cmd("toggleantinuke", "[Admin] Bật/Tắt Anti-Nuke tự gỡ role nguy hiểm (1: Bật, 0: Tắt)", "antinuke", "Anti-Nuke")


@admin_cmd("announce", "[Admin] Gửi thông báo Embed vào kênh chỉ định")
async def announce(interaction: discord.Interaction, channel: discord.TextChannel, tieu_de: str, noi_dung: str):
    embed = discord.Embed(
        title=tieu_de[:256], description=noi_dung[:4000], color=discord.Color.gold(),
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    embed.set_footer(text=f"Thông báo từ {interaction.guild.name if interaction.guild else 'Server'}")
    await channel.send(embed=embed)
    await interaction.response.send_message(f"Đã gửi thông báo tới {channel.mention}.", ephemeral=True)


@admin_cmd("ticketpanel", "[Admin] Gửi bảng nút bấm tạo Ticket hỗ trợ")
async def ticketpanel(interaction: discord.Interaction, category: discord.CategoryChannel | None = None):
    if not interaction.guild or not isinstance(interaction.channel, discord.TextChannel):
        return
    if category:
        await update_config(interaction.guild.id, "ticket_category", category.id)
    embed = discord.Embed(
        title="HỖ TRỢ & KHIẾU NẠI",
        description="Bấm nút **Tạo Ticket Hỗ Trợ** bên dưới để mở kênh riêng trao đổi với Ban Quản Trị.",
        color=discord.Color.teal(),
    )
    await interaction.channel.send(embed=embed, view=TicketOpenView())
    await interaction.response.send_message("Đã đăng bảng Ticket!", ephemeral=True)


@admin_cmd("setxu", "[Admin] Cộng/Trừ/Đặt Xu cho thành viên")
@app_commands.choices(hanh_dong=[
    app_commands.Choice(name="Cộng thêm Xu", value="add"),
    app_commands.Choice(name="Trừ bớt Xu", value="sub"),
    app_commands.Choice(name="Đặt bằng số Xu", value="set"),
])
async def setxu(interaction: discord.Interaction, member: discord.Member, hanh_dong: app_commands.Choice[str], so_xu: int):
    if so_xu < 0:
        await interaction.response.send_message("Số xu không được âm!", ephemeral=True)
        return
    async with user_lock(member.id):
        if hanh_dong.value == "add":
            xu = await add_xu(member.id, so_xu)
        elif hanh_dong.value == "sub":
            xu = await add_xu(member.id, -so_xu)
        else:
            await set_user_fields(member.id, xu=so_xu)
            xu = so_xu
    await interaction.response.send_message(f"Ví của {member.mention}: **{xu:,} Xu**.")


@admin_cmd("settitle", "[Admin] Đặt danh hiệu cho thành viên")
async def settitle(interaction: discord.Interaction, member: discord.Member, danh_hieu: str):
    clean_title = danh_hieu.strip()[:40] or "Thành Viên"
    await set_user_fields(member.id, title=clean_title)
    await interaction.response.send_message(f"Đã đặt danh hiệu **{clean_title}** cho {member.mention}.")


@admin_cmd("resetwarns", "[Admin] Xóa toàn bộ cảnh cáo của thành viên")
async def resetwarns(interaction: discord.Interaction, member: discord.Member):
    await set_user_fields(member.id, warns=0)
    await interaction.response.send_message(f"Đã xóa cảnh cáo cho {member.mention}.")


@admin_cmd("sync", "[Admin] Đồng bộ lại toàn bộ Slash Commands")
async def sync_cmd(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    synced = await bot.tree.sync()
    try:
        with open(SYNC_HASH_FILE, "w", encoding="utf-8") as f:
            f.write(_commands_signature(bot.tree))
    except OSError:
        pass
    await interaction.followup.send(f"Đã đồng bộ **{len(synced)}** lệnh.", ephemeral=True)


# =============================================================================
# 19. MODERATION & QUẢN LÝ KÊNH
# =============================================================================
@bot.tree.command(name="warns", description="Xem số lần cảnh cáo của thành viên")
async def warns(interaction: discord.Interaction, member: discord.Member | None = None):
    target = member or interaction.user
    u = await get_user(target.id)
    await interaction.response.send_message(f"⚠️ {target.mention} hiện có **{u['warns']}/3** cảnh cáo.")


@perm_cmd("warn", "Cảnh cáo thành viên", kick_members=True)
async def warn(interaction: discord.Interaction, member: discord.Member, ly_do: str):
    block = _mod_block(interaction, member)
    if block:
        await interaction.response.send_message(f"❌ {block}", ephemeral=True)
        return
    count = await add_warns(member.id, 1)
    await interaction.response.send_message(f"{member.mention} bị cảnh cáo (**{count}/3**). Lý do: {ly_do}")
    if count >= 3:
        try:
            await member.kick(reason="Đạt 3/3 cảnh cáo")
            await set_user_fields(member.id, warns=0)
            await safe_send(interaction.channel, f"Đã kick {member.mention} vì đạt 3/3 cảnh cáo.")
        except discord.HTTPException:
            await safe_send(interaction.channel, f"Không kick được {member.mention} (kiểm tra role của Bot).")


@perm_cmd("mute", "Timeout thành viên theo số phút", moderate_members=True)
async def mute(interaction: discord.Interaction, member: discord.Member, phut: int, ly_do: str):
    if phut <= 0 or phut > 40320:
        await interaction.response.send_message("Số phút phải từ 1 đến 40320.", ephemeral=True)
        return
    block = _mod_block(interaction, member)
    if block:
        await interaction.response.send_message(f"❌ {block}", ephemeral=True)
        return
    await member.timeout(datetime.timedelta(minutes=phut), reason=ly_do)
    await interaction.response.send_message(f"Đã timeout {member.mention} `{phut}` phút. Lý do: {ly_do}")


@perm_cmd("unmute", "Gỡ timeout cho thành viên", moderate_members=True)
async def unmute(interaction: discord.Interaction, member: discord.Member):
    await member.timeout(None)
    await interaction.response.send_message(f"Đã gỡ timeout cho {member.mention}.")


@perm_cmd("kick", "Kick thành viên", kick_members=True)
async def kick(interaction: discord.Interaction, member: discord.Member, ly_do: str):
    block = _mod_block(interaction, member)
    if block:
        await interaction.response.send_message(f"❌ {block}", ephemeral=True)
        return
    await member.kick(reason=f"{ly_do} | bởi {interaction.user}")
    await interaction.response.send_message(f"Đã kick {member.mention}. Lý do: {ly_do}")


@perm_cmd("ban", "Ban vĩnh viễn thành viên", ban_members=True)
async def ban(interaction: discord.Interaction, member: discord.Member, ly_do: str):
    block = _mod_block(interaction, member)
    if block:
        await interaction.response.send_message(f"❌ {block}", ephemeral=True)
        return
    await member.ban(reason=f"{ly_do} | bởi {interaction.user}")
    await interaction.response.send_message(f"Đã ban {member.mention}. Lý do: {ly_do}")


@perm_cmd("unban", "Gỡ ban bằng User ID", ban_members=True)
async def unban(interaction: discord.Interaction, user_id: str, ly_do: str = "Gỡ ban bởi quản trị viên"):
    if not interaction.guild:
        return
    try:
        uid = int(user_id.strip())
    except ValueError:
        await interaction.response.send_message("User ID không hợp lệ!", ephemeral=True)
        return
    try:
        await interaction.guild.unban(discord.Object(id=uid), reason=ly_do)
    except discord.NotFound:
        await interaction.response.send_message("ID này hiện không bị ban.", ephemeral=True)
        return
    await interaction.response.send_message(f"Đã gỡ ban cho User ID `{uid}`.")


@perm_cmd("nick", "Đổi biệt danh (nickname) cho thành viên", manage_nicknames=True)
async def nick(interaction: discord.Interaction, member: discord.Member, biet_danh: str | None = None):
    block = _mod_block(interaction, member) if member.id != interaction.user.id else None
    if block:
        await interaction.response.send_message(f"❌ {block}", ephemeral=True)
        return
    await member.edit(nick=biet_danh[:32] if biet_danh else None)
    if biet_danh:
        await interaction.response.send_message(f"Đã đổi biệt danh của {member.mention} thành **{biet_danh[:32]}**.")
    else:
        await interaction.response.send_message(f"Đã xóa biệt danh của {member.mention}.")


@perm_cmd("clean", "Xóa nhanh 1-100 tin nhắn", manage_messages=True)
async def clean(interaction: discord.Interaction, so_luong: int):
    if not isinstance(interaction.channel, discord.TextChannel):
        return
    if so_luong <= 0 or so_luong > 100:
        await interaction.response.send_message("Số lượng phải từ 1 đến 100.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    deleted = await interaction.channel.purge(limit=so_luong)
    await interaction.followup.send(f"Đã xóa {len(deleted)} tin nhắn.", ephemeral=True)


@perm_cmd("lock", "Khóa kênh hiện tại (chặn @everyone gửi tin)", manage_channels=True)
async def lock(interaction: discord.Interaction, channel: discord.TextChannel | None = None):
    if not interaction.guild:
        return
    target = channel or interaction.channel
    if not isinstance(target, discord.TextChannel):
        return
    overwrite = target.overwrites_for(interaction.guild.default_role)
    overwrite.send_messages = False
    await target.set_permissions(interaction.guild.default_role, overwrite=overwrite, reason="Khóa kênh")
    await interaction.response.send_message(f"Đã khóa kênh {target.mention}.")


@perm_cmd("unlock", "Mở khóa kênh hiện tại", manage_channels=True)
async def unlock(interaction: discord.Interaction, channel: discord.TextChannel | None = None):
    if not interaction.guild:
        return
    target = channel or interaction.channel
    if not isinstance(target, discord.TextChannel):
        return
    overwrite = target.overwrites_for(interaction.guild.default_role)
    overwrite.send_messages = None
    await target.set_permissions(interaction.guild.default_role, overwrite=overwrite, reason="Mở khóa kênh")
    await interaction.response.send_message(f"Đã mở khóa kênh {target.mention}.")


@perm_cmd("slowmode", "Đặt slowmode (0-21600 giây) cho kênh", manage_channels=True)
async def slowmode(interaction: discord.Interaction, giay: int, channel: discord.TextChannel | None = None):
    if giay < 0 or giay > 21600:
        await interaction.response.send_message("Slowmode phải từ 0 đến 21600 giây.", ephemeral=True)
        return
    target = channel or interaction.channel
    if not isinstance(target, discord.TextChannel):
        return
    await target.edit(slowmode_delay=giay)
    await interaction.response.send_message(f"Đã đặt slowmode `{giay}s` cho {target.mention}.")


# =============================================================================
# 20. TRA CỨU, XU, RANK
# =============================================================================
@bot.tree.command(name="serverinfo", description="Xem thông tin chi tiết server")
async def serverinfo(interaction: discord.Interaction):
    g = interaction.guild
    if not g:
        return
    embed = discord.Embed(title=f"THÔNG TIN SERVER: {g.name}", color=discord.Color.blurple())
    if g.icon:
        embed.set_thumbnail(url=g.icon.url)
    embed.add_field(name="Server ID", value=str(g.id), inline=True)
    embed.add_field(name="Chủ server", value=str(g.owner) if g.owner else f"<@{g.owner_id}>", inline=True)
    embed.add_field(name="Thành viên", value=str(g.member_count), inline=True)
    embed.add_field(name="Kênh Text / Voice", value=f"{len(g.text_channels)} / {len(g.voice_channels)}", inline=True)
    embed.add_field(name="Số Role", value=str(len(g.roles)), inline=True)
    embed.add_field(name="Ngày tạo", value=g.created_at.strftime("%d/%m/%Y"), inline=True)
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="userinfo", description="Xem thông tin thành viên")
async def userinfo(interaction: discord.Interaction, member: discord.Member | None = None):
    m = member or interaction.user
    roles = [r.mention for r in m.roles[1:]] if isinstance(m, discord.Member) else []
    embed = discord.Embed(title=f"THÔNG TIN: {m.display_name}", color=discord.Color.green())
    embed.set_thumbnail(url=m.display_avatar.url)
    embed.add_field(name="User ID", value=str(m.id), inline=True)
    embed.add_field(name="Tài khoản tạo", value=m.created_at.strftime("%d/%m/%Y"), inline=True)
    if isinstance(m, discord.Member) and m.joined_at:
        embed.add_field(name="Vào server", value=m.joined_at.strftime("%d/%m/%Y"), inline=True)
    embed.add_field(name="Roles", value=", ".join(roles[:10]) if roles else "Không có", inline=False)
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="roleinfo", description="Xem thông tin một Role")
async def roleinfo(interaction: discord.Interaction, role: discord.Role):
    embed = discord.Embed(title=f"ROLE: {role.name}", color=role.color if role.color.value else discord.Color.default())
    embed.add_field(name="Role ID", value=str(role.id), inline=True)
    embed.add_field(name="Số thành viên", value=str(len(role.members)), inline=True)
    embed.add_field(name="Mentionable", value="Có" if role.mentionable else "Không", inline=True)
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="avatar", description="Xem avatar lớn của người dùng")
async def avatar(interaction: discord.Interaction, member: discord.User | None = None):
    target = member or interaction.user
    embed = discord.Embed(title=f"AVATAR: {target.display_name}", color=discord.Color.blue())
    embed.set_image(url=target.display_avatar.url)
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="panel", description="Mở bảng nút bấm nhanh")
async def panel(interaction: discord.Interaction):
    embed = discord.Embed(title="BẢNG ĐIỀU KHIỂN NHANH V16", description="Bấm nút bên dưới để thao tác.", color=discord.Color.gold())
    await interaction.response.send_message(embed=embed, view=QuickPanelView())


@bot.tree.command(name="rank", description="Xem hồ sơ Xu / Level / Cảnh cáo")
async def rank(interaction: discord.Interaction, member: discord.Member | None = None):
    target = member or interaction.user
    u = await get_user(target.id)
    embed = discord.Embed(title=f"HỒ SƠ: {target.display_name}", color=discord.Color.blue())
    embed.set_thumbnail(url=target.display_avatar.url)
    embed.add_field(name="Danh hiệu", value=u["title"], inline=False)
    embed.add_field(name="Level", value=str(u["level"]), inline=True)
    embed.add_field(name="Tài sản", value=f"{u['xu']:,} Xu", inline=True)
    embed.add_field(name="Cảnh cáo", value=f"{u['warns']}/3", inline=True)
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="daily", description="Điểm danh nhận 2,000 Xu (mỗi 24 giờ)")
async def daily(interaction: discord.Interaction):
    await interaction.response.send_message(await do_daily(interaction.user.id))


@bot.tree.command(name="pay", description="Chuyển Xu cho người khác")
async def pay(interaction: discord.Interaction, member: discord.Member, so_xu: int):
    if so_xu <= 0 or member.id == interaction.user.id or member.bot:
        await interaction.response.send_message("Số xu hoặc người nhận không hợp lệ!", ephemeral=True)
        return
    async with user_lock(interaction.user.id):
        ok = await transfer_xu(interaction.user.id, member.id, so_xu)
    if not ok:
        await interaction.response.send_message("Không đủ Xu!", ephemeral=True)
        return
    await interaction.response.send_message(f"Đã chuyển **{so_xu:,} Xu** cho {member.mention}.")


@bot.tree.command(name="loan", description="Vay nóng 500 Xu khi dưới 200 Xu")
async def loan(interaction: discord.Interaction):
    await interaction.response.send_message(await do_loan(interaction.user.id))


# =============================================================================
# 21. MINI-GAME (khóa theo người chơi + cập nhật nguyên tử)
# =============================================================================
async def run_bet(interaction: discord.Interaction, cuoc: int, resolver):
    """resolver() -> (delta, message). delta âm = thua, dương = lãi ròng."""
    uid = interaction.user.id
    async with user_lock(uid):
        u = await get_user(uid)
        if cuoc <= 0 or cuoc > u["xu"]:
            await interaction.response.send_message("Số cược không hợp lệ!", ephemeral=True)
            return
        delta, msg = resolver()
        await add_xu(uid, delta)
    await interaction.response.send_message(msg)


@bot.tree.command(name="taixiu", description="Chơi Tài Xỉu (tai / xiu) — bão (3 xúc xắc giống nhau) nhà cái ăn")
async def taixiu(interaction: discord.Interaction, cuoc: int, luachon: str):
    luachon = luachon.lower()
    if luachon not in ("tai", "xiu"):
        await interaction.response.send_message("Chọn `tai` hoặc `xiu`!", ephemeral=True)
        return

    def resolve():
        dice = [random.randint(1, 6) for _ in range(3)]
        tong = sum(dice)
        kq = "tai" if tong >= 11 else "xiu"
        bao = dice[0] == dice[1] == dice[2]
        head = f"Xúc xắc: {dice} (Tổng: {tong} - **{'BÃO' if bao else kq.upper()}**)\n"
        if not bao and luachon == kq:
            return cuoc, head + f"Thắng **+{cuoc:,} Xu**!"
        return -cuoc, head + f"Thua **-{cuoc:,} Xu**."

    await run_bet(interaction, cuoc, resolve)


@bot.tree.command(name="daga", description="Đá gà (do / xanh)")
async def daga(interaction: discord.Interaction, cuoc: int, phe: str):
    phe = phe.lower()
    if phe not in ("do", "xanh"):
        await interaction.response.send_message("Chọn `do` hoặc `xanh`!", ephemeral=True)
        return

    def resolve():
        win = random.choice(["do", "xanh"])
        if phe == win:
            return cuoc, f"Gà **{win.upper()}** thắng! Nhận **+{cuoc:,} Xu**."
        return -cuoc, f"Gà **{win.upper()}** thắng! Mất **-{cuoc:,} Xu**."

    await run_bet(interaction, cuoc, resolve)


BAUCUA = {"bau": "Bầu", "cua": "Cua", "tom": "Tôm", "ca": "Cá", "ga": "Gà", "nai": "Nai"}


@bot.tree.command(name="baucua", description="Bầu cua tôm cá (bau, cua, tom, ca, ga, nai)")
async def baucua(interaction: discord.Interaction, cuoc: int, cua_dat: str):
    cua_dat = cua_dat.lower()
    if cua_dat not in BAUCUA:
        await interaction.response.send_message("Chọn: `bau`, `cua`, `tom`, `ca`, `ga`, `nai`!", ephemeral=True)
        return

    def resolve():
        result = [random.choice(list(BAUCUA.keys())) for _ in range(3)]
        count = result.count(cua_dat)
        head = f"Kết quả: {', '.join(BAUCUA[k] for k in result)}\n"
        if count > 0:
            return cuoc * count, head + f"Trúng {count} ô, nhận **+{cuoc * count:,} Xu**!"
        return -cuoc, head + f"Trượt, mất **-{cuoc:,} Xu**."

    await run_bet(interaction, cuoc, resolve)


RED_NUMBERS = {1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36}


@bot.tree.command(name="roulette", description="Roulette (đặt do, den hoặc số 0-36)")
async def roulette(interaction: discord.Interaction, cuoc: int, o_dat: str):
    o_dat = o_dat.lower().strip()
    is_number = o_dat.isdigit() and 0 <= int(o_dat) <= 36
    if o_dat not in ("do", "den") and not is_number:
        await interaction.response.send_message("Đặt `do`, `den` hoặc một số từ 0 đến 36!", ephemeral=True)
        return

    def resolve():
        so = random.randint(0, 36)
        mau = "xanh" if so == 0 else ("do" if so in RED_NUMBERS else "den")
        head = f"Ra số {so} ({mau.upper()})! "
        if is_number and int(o_dat) == so:
            return cuoc * 35, head + f"Thắng **+{cuoc * 35:,} Xu**!"
        if o_dat in ("do", "den") and o_dat == mau:
            return cuoc, head + f"Thắng **+{cuoc:,} Xu**!"
        return -cuoc, head + f"Mất **-{cuoc:,} Xu**."

    await run_bet(interaction, cuoc, resolve)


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
        self.user_id, self.bet, self.deck = user_id, bet, deck
        self.player, self.dealer = player, dealer
        self.finished = False
        self.message: discord.Message | None = None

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
        p_nat = len(self.player) == 2 and p == 21
        d_nat = len(self.dealer) == 2 and d == 21
        if p > 21:
            payout, text = 0, f"💥 Quắc! Mất **-{self.bet:,} Xu**."
        elif p_nat and not d_nat:
            payout = int(self.bet * 2.5)
            text = f"🎉 Xì dách! Nhận **+{payout - self.bet:,} Xu**."
        elif d_nat and not p_nat:
            payout, text = 0, f"Nhà cái xì dách! Mất **-{self.bet:,} Xu**."
        elif d > 21 or p > d:
            payout = self.bet * 2
            text = f"🎉 Thắng! Nhận **+{self.bet:,} Xu**."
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
            embed = await self.settle()
            await interaction.response.edit_message(embed=embed, view=None)
            self.stop()
            return
        await interaction.response.edit_message(embed=self.build_embed())

    @discord.ui.button(label="Dừng", style=discord.ButtonStyle.danger)
    async def stand(self, interaction: discord.Interaction, button: Button):
        if self.finished:
            return
        embed = await self.settle()
        await interaction.response.edit_message(embed=embed, view=None)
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


@bot.tree.command(name="blackjack", description="Xì dách 21 điểm (rút bài / dừng)")
async def blackjack(interaction: discord.Interaction, cuoc: int):
    uid = interaction.user.id
    async with user_lock(uid):
        u = await get_user(uid)
        if cuoc <= 0 or cuoc > u["xu"]:
            await interaction.response.send_message("Số cược không hợp lệ!", ephemeral=True)
            return
        await add_xu(uid, -cuoc)  # giữ tiền cược, trả lại khi kết thúc ván

    deck = [(r, s) for r in RANKS for s in SUITS]
    random.shuffle(deck)
    player, dealer = [deck.pop(), deck.pop()], [deck.pop(), deck.pop()]
    view = BlackjackView(uid, cuoc, deck, player, dealer)
    if hand_value(player) == 21:
        embed = await view.settle()
        await interaction.response.send_message(embed=embed)
        return
    await interaction.response.send_message(embed=view.build_embed(), view=view)
    view.message = await interaction.original_response()


@bot.tree.command(name="slots", description="Quay máy slots")
async def slots(interaction: discord.Interaction, cuoc: int):
    def resolve():
        fruits = ["🍒", "🍋", "🍊", "🔔", "⭐", "💎", "7️⃣"]
        roll = [random.choice(fruits) for _ in range(3)]
        head = f"| {roll[0]} | {roll[1]} | {roll[2]} |\n"
        if roll[0] == roll[1] == roll[2]:
            return cuoc * 10, head + f"JACKPOT! Nhận **+{cuoc * 10:,} Xu**!"
        if roll[0] == roll[1] or roll[1] == roll[2] or roll[0] == roll[2]:
            return cuoc, head + f"Trúng cặp! Nhận **+{cuoc:,} Xu**."
        return -cuoc, head + f"Trượt! Mất **-{cuoc:,} Xu**."

    await run_bet(interaction, cuoc, resolve)


@bot.tree.command(name="coinflip", description="Tung đồng xu (ngua / sap)")
async def coinflip(interaction: discord.Interaction, cuoc: int, luachon: str):
    luachon = luachon.lower()
    if luachon not in ("ngua", "sap"):
        await interaction.response.send_message("Chọn `ngua` hoặc `sap`!", ephemeral=True)
        return

    def resolve():
        kq = random.choice(["ngua", "sap"])
        if luachon == kq:
            return cuoc, f"Ra **{kq.upper()}** -> Thắng **+{cuoc:,} Xu**."
        return -cuoc, f"Ra **{kq.upper()}** -> Thua **-{cuoc:,} Xu**."

    await run_bet(interaction, cuoc, resolve)


@bot.tree.command(name="toprich", description="Top 5 nhiều Xu nhất trong server")
async def toprich(interaction: discord.Interaction):
    rows = await _db(_top_sync, "xu DESC")
    guild = interaction.guild
    rows = [r for r in rows if guild and guild.get_member(r[0])][:5]
    embed = discord.Embed(title="TOP 5 ĐẠI GIA XU", color=discord.Color.gold())
    if not rows:
        embed.description = "Chưa có dữ liệu."
    for idx, (uid, xu, title, _lvl, _xp) in enumerate(rows, 1):
        embed.add_field(name=f"#{idx}: {guild.get_member(uid).display_name} [{title}]", value=f"{xu:,} Xu", inline=False)
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="toplevel", description="Top 5 Level cao nhất trong server")
async def toplevel(interaction: discord.Interaction):
    rows = await _db(_top_sync, "level DESC, xp DESC")
    guild = interaction.guild
    rows = [r for r in rows if guild and guild.get_member(r[0])][:5]
    embed = discord.Embed(title="TOP 5 LEVEL", color=discord.Color.purple())
    if not rows:
        embed.description = "Chưa có dữ liệu."
    for idx, (uid, _xu, _title, lvl, xp) in enumerate(rows, 1):
        embed.add_field(name=f"#{idx}: {guild.get_member(uid).display_name}", value=f"Level {lvl} ({xp} XP)", inline=False)
    await interaction.response.send_message(embed=embed)


# =============================================================================
# 22. GẮN BỘ CÔNG CỤ ADMIN + BẢO VỆ (phải đặt SAU khi định nghĩa xong mọi lệnh)
# =============================================================================
admin_tools.install(
    bot,
    get_server_config=get_server_config,
    connect_db=_connect_db,
    db_lock=db_lock,
    send_mod_log=send_mod_log,
    is_channel_protected=is_channel_protected,
)


# =============================================================================
# KHỞI CHẠY
# =============================================================================
if __name__ == "__main__":
    flask_thread = threading.Thread(target=run_flask, daemon=True)
    flask_thread.start()

    TOKEN = os.getenv("DISCORD_TOKEN")
    if TOKEN:
        bot.run(TOKEN)
    else:
        print("Lỗi: Thiếu biến môi trường DISCORD_TOKEN!")
