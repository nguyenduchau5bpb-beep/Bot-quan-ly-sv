import os
import re
import sys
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

# --- 1. WEB SERVER FLASK (HEALTHCHECK CHO RENDER) ---
app = Flask(__name__)


@app.route("/")
@app.route("/health")
def home():
    return "Bot Discord V15 Script, Chat & Treo Room Edition đang hoạt động!", 200


def run_flask():
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)


# --- 2. DATABASE SQLITE BỀN BỈ (WAL MODE + PERSISTENT DISK) ---
DEFAULT_DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot_database.db")
DB_FILE = os.environ.get("DB_PATH", DEFAULT_DB)
db_lock = asyncio.Lock()

ALLOWED_CONFIG_KEYS = {
    "welcome_channel",
    "goodbye_channel",
    "auto_role",
    "verify_role",
    "verify_channel",
    "trap_channel",
    "log_channel",
    "ticket_category",
    "ticket_roles",
    "self_roles",
    "app_channel",
    "staff_role",
    "temp_voice_channel",
    "badwords",
    "antilink",
    "antilink_mode",
    "antilink_channels",
    "allowlink_channels",
    "antispam",
    "antispam_mode",
    "antispam_channels",
    "allowspam_channels",
    "antinuke",
}


def _connect_db() -> sqlite3.Connection:
    parent = os.path.dirname(os.path.abspath(DB_FILE))
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(DB_FILE, timeout=15.0)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


def _parse_id_list(raw: str | None) -> list[int]:
    if not raw:
        return []
    result = []
    for part in raw.split(","):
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
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS config (
            guild_id INTEGER PRIMARY KEY,
            welcome_channel INTEGER,
            goodbye_channel INTEGER,
            auto_role INTEGER,
            verify_role INTEGER,
            verify_channel INTEGER,
            trap_channel INTEGER,
            log_channel INTEGER,
            ticket_category INTEGER,
            ticket_roles TEXT DEFAULT '',
            self_roles TEXT DEFAULT '',
            app_channel INTEGER,
            staff_role INTEGER,
            temp_voice_channel INTEGER,
            badwords TEXT,
            antilink INTEGER DEFAULT 1,
            antilink_mode TEXT DEFAULT 'all',
            antilink_channels TEXT DEFAULT '',
            allowlink_channels TEXT DEFAULT '',
            antispam INTEGER DEFAULT 1,
            antispam_mode TEXT DEFAULT 'all',
            antispam_channels TEXT DEFAULT '',
            allowspam_channels TEXT DEFAULT '',
            antinuke INTEGER DEFAULT 1
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            xu INTEGER DEFAULT 1000,
            warns INTEGER DEFAULT 0,
            xp INTEGER DEFAULT 0,
            level INTEGER DEFAULT 1,
            title TEXT DEFAULT 'Thành Viên',
            afk_reason TEXT
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS tickets (
            channel_id INTEGER PRIMARY KEY,
            guild_id INTEGER,
            owner_id INTEGER,
            created_at TEXT
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS applications (
            app_id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER,
            user_id INTEGER,
            discord_name TEXT,
            age TEXT,
            reason TEXT,
            contribution TEXT,
            free_time TEXT,
            status TEXT DEFAULT 'pending',
            created_at TEXT
        )
    """)

    cursor.execute("PRAGMA table_info(config)")
    cfg_cols = {row[1] for row in cursor.fetchall()}
    for col, sql in {
        "verify_role": "ALTER TABLE config ADD COLUMN verify_role INTEGER",
        "verify_channel": "ALTER TABLE config ADD COLUMN verify_channel INTEGER",
        "trap_channel": "ALTER TABLE config ADD COLUMN trap_channel INTEGER",
        "log_channel": "ALTER TABLE config ADD COLUMN log_channel INTEGER",
        "ticket_category": "ALTER TABLE config ADD COLUMN ticket_category INTEGER",
        "ticket_roles": "ALTER TABLE config ADD COLUMN ticket_roles TEXT DEFAULT ''",
        "self_roles": "ALTER TABLE config ADD COLUMN self_roles TEXT DEFAULT ''",
        "app_channel": "ALTER TABLE config ADD COLUMN app_channel INTEGER",
        "staff_role": "ALTER TABLE config ADD COLUMN staff_role INTEGER",
        "temp_voice_channel": "ALTER TABLE config ADD COLUMN temp_voice_channel INTEGER",
        "antilink_mode": "ALTER TABLE config ADD COLUMN antilink_mode TEXT DEFAULT 'all'",
        "antilink_channels": "ALTER TABLE config ADD COLUMN antilink_channels TEXT DEFAULT ''",
        "allowlink_channels": "ALTER TABLE config ADD COLUMN allowlink_channels TEXT DEFAULT ''",
        "antispam": "ALTER TABLE config ADD COLUMN antispam INTEGER DEFAULT 1",
        "antispam_mode": "ALTER TABLE config ADD COLUMN antispam_mode TEXT DEFAULT 'all'",
        "antispam_channels": "ALTER TABLE config ADD COLUMN antispam_channels TEXT DEFAULT ''",
        "allowspam_channels": "ALTER TABLE config ADD COLUMN allowspam_channels TEXT DEFAULT ''",
        "antinuke": "ALTER TABLE config ADD COLUMN antinuke INTEGER DEFAULT 1",
    }.items():
        if col not in cfg_cols:
            cursor.execute(sql)

    cursor.execute("PRAGMA table_info(users)")
    usr_cols = {row[1] for row in cursor.fetchall()}
    if "afk_reason" not in usr_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN afk_reason TEXT")

    conn.commit()
    conn.close()


_init_db_sync()


def _get_config_sync(guild_id: int) -> dict:
    default_badwords = "dm,vl,vcl,cc,ngu,loz,cac"
    conn = _connect_db()
    cursor = conn.cursor()
    cursor.execute(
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
    row = cursor.fetchone()
    if not row:
        cursor.execute(
            """
            INSERT INTO config (
                guild_id, ticket_roles, self_roles, badwords,
                antilink, antilink_mode, antilink_channels, allowlink_channels,
                antispam, antispam_mode, antispam_channels, allowspam_channels, antinuke
            )
            VALUES (?, '', '', ?, 1, 'all', '', '', 1, 'all', '', '', 1)
            """,
            (guild_id, default_badwords),
        )
        conn.commit()
        row = (
            None, None, None, None, None,
            None, None, None, "", "",
            None, None, None, default_badwords, 1,
            "all", "", "", 1,
            "all", "", "", 1,
        )
    conn.close()

    words = [w.strip().lower() for w in (row[13] or "").split(",") if w.strip()]
    return {
        "welcome_channel": row[0],
        "goodbye_channel": row[1],
        "auto_role": row[2],
        "verify_role": row[3],
        "verify_channel": row[4],
        "trap_channel": row[5],
        "log_channel": row[6],
        "ticket_category": row[7],
        "ticket_roles": _parse_id_list(row[8]),
        "self_roles": _parse_id_list(row[9]),
        "app_channel": row[10],
        "staff_role": row[11],
        "temp_voice_channel": row[12],
        "badwords": words,
        "antilink": int(row[14] if row[14] is not None else 1),
        "antilink_mode": (row[15] or "all"),
        "antilink_channels": _parse_id_list(row[16]),
        "allowlink_channels": _parse_id_list(row[17]),
        "antispam": int(row[18] if row[18] is not None else 1),
        "antispam_mode": (row[19] or "all"),
        "antispam_channels": _parse_id_list(row[20]),
        "allowspam_channels": _parse_id_list(row[21]),
        "antinuke": int(row[22] if row[22] is not None else 1),
    }


def _update_config_sync(guild_id: int, key: str, value):
    if key not in ALLOWED_CONFIG_KEYS:
        raise ValueError(f"Cột cấu hình không hợp lệ: {key}")
    _get_config_sync(guild_id)
    conn = _connect_db()
    cursor = conn.cursor()
    cursor.execute(f"UPDATE config SET {key} = ? WHERE guild_id = ?", (value, guild_id))
    conn.commit()
    conn.close()


def _get_user_sync(user_id: int) -> dict:
    conn = _connect_db()
    cursor = conn.cursor()
    cursor.execute("SELECT xu, warns, xp, level, title, afk_reason FROM users WHERE user_id = ?", (user_id,))
    row = cursor.fetchone()
    if not row:
        cursor.execute(
            "INSERT INTO users (user_id, xu, warns, xp, level, title, afk_reason) VALUES (?, 1000, 0, 0, 1, 'Thành Viên', NULL)",
            (user_id,),
        )
        conn.commit()
        row = (1000, 0, 0, 1, "Thành Viên", None)
    conn.close()
    return {
        "xu": int(row[0]),
        "warns": int(row[1]),
        "xp": int(row[2]),
        "level": int(row[3]),
        "title": row[4] or "Thành Viên",
        "afk_reason": row[5],
    }


def _update_user_sync(user_id: int, xu: int, warns: int, xp: int, level: int, title: str, afk_reason=None):
    _get_user_sync(user_id)
    conn = _connect_db()
    cursor = conn.cursor()
    cursor.execute(
        "UPDATE users SET xu = ?, warns = ?, xp = ?, level = ?, title = ?, afk_reason = ? WHERE user_id = ?",
        (xu, warns, xp, level, title, afk_reason, user_id),
    )
    conn.commit()
    conn.close()


def _create_ticket_sync(channel_id: int, guild_id: int, owner_id: int):
    conn = _connect_db()
    cursor = conn.cursor()
    cursor.execute(
        "INSERT OR REPLACE INTO tickets (channel_id, guild_id, owner_id, created_at) VALUES (?, ?, ?, ?)",
        (channel_id, guild_id, owner_id, datetime.datetime.now(datetime.timezone.utc).isoformat()),
    )
    conn.commit()
    conn.close()


def _delete_ticket_sync(channel_id: int):
    conn = _connect_db()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM tickets WHERE channel_id = ?", (channel_id,))
    conn.commit()
    conn.close()


def _create_application_sync(guild_id: int, user_id: int, discord_name: str, age: str, reason: str, contribution: str, free_time: str) -> int:
    conn = _connect_db()
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO applications (guild_id, user_id, discord_name, age, reason, contribution, free_time, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)
        """,
        (
            guild_id,
            user_id,
            discord_name,
            age,
            reason,
            contribution,
            free_time,
            datetime.datetime.now(datetime.timezone.utc).isoformat(),
        ),
    )
    app_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return int(app_id)


def _set_application_status_sync(app_id: int, status: str):
    conn = _connect_db()
    cursor = conn.cursor()
    cursor.execute("UPDATE applications SET status = ? WHERE app_id = ?", (status, app_id))
    conn.commit()
    conn.close()


async def get_server_config(guild_id: int) -> dict:
    async with db_lock:
        return await asyncio.to_thread(_get_config_sync, guild_id)


async def update_config(guild_id: int, key: str, value):
    async with db_lock:
        await asyncio.to_thread(_update_config_sync, guild_id, key, value)


async def get_user(user_id: int) -> dict:
    async with db_lock:
        return await asyncio.to_thread(_get_user_sync, user_id)


async def update_user(user_id: int, xu: int, warns: int, xp: int, level: int, title: str, afk_reason=None):
    async with db_lock:
        await asyncio.to_thread(_update_user_sync, user_id, xu, warns, xp, level, title, afk_reason)


async def create_ticket_record(channel_id: int, guild_id: int, owner_id: int):
    async with db_lock:
        await asyncio.to_thread(_create_ticket_sync, channel_id, guild_id, owner_id)


async def delete_ticket_record(channel_id: int):
    async with db_lock:
        await asyncio.to_thread(_delete_ticket_sync, channel_id)


async def create_application(guild_id: int, user_id: int, discord_name: str, age: str, reason: str, contribution: str, free_time: str) -> int:
    async with db_lock:
        return await asyncio.to_thread(_create_application_sync, guild_id, user_id, discord_name, age, reason, contribution, free_time)


async def set_application_status(app_id: int, status: str):
    async with db_lock:
        await asyncio.to_thread(_set_application_status_sync, app_id, status)


async def send_mod_log(guild: discord.Guild | None, title: str, description: str, color=discord.Color.red()):
    if not guild:
        return
    cfg = await get_server_config(guild.id)
    log_id = cfg.get("log_channel")
    if not log_id:
        return
    ch = guild.get_channel(log_id)
    if isinstance(ch, discord.TextChannel):
        embed = discord.Embed(
            title=title,
            description=description[:3900],
            color=color,
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        try:
            await ch.send(embed=embed)
        except discord.HTTPException:
            pass


def is_channel_protected(channel: discord.abc.GuildChannel, enabled: int, mode: str, target_ids: list[int], allowed_ids: list[int]) -> bool:
    if enabled != 1:
        return False
    cid = channel.id
    parent_id = getattr(channel, "parent_id", None)
    if cid in allowed_ids or (parent_id and parent_id in allowed_ids):
        return False
    if mode == "selected":
        return cid in target_ids or (bool(parent_id) and parent_id in target_ids)
    return True


def generate_captcha_challenge() -> tuple[str, str]:
    if random.choice([True, False]):
        code = "".join(random.choices(string.ascii_uppercase + string.digits, k=6))
        return f"Nhập mã: {code}", code
    a = random.randint(2, 12)
    b = random.randint(2, 12)
    return f"Tính nhẩm: {a} + {b} = ?", str(a + b)


def _build_full_access_overwrites(
    guild: discord.Guild,
    member_role: discord.Role,
    vip_role: discord.Role | None = None,
    extra_view_roles: list[discord.Role] | None = None,
    *,
    allow_member_view: bool = True,
    allow_member_send: bool = True,
    allow_voice: bool = False,
) -> dict[discord.abc.Snowflake, discord.PermissionOverwrite]:
    overwrites: dict[discord.abc.Snowflake, discord.PermissionOverwrite] = {
        guild.default_role: discord.PermissionOverwrite(
            view_channel=False,
            send_messages=False,
            connect=False,
        ),
        member_role: discord.PermissionOverwrite(
            view_channel=allow_member_view,
            send_messages=allow_member_send if allow_member_view else False,
            read_message_history=allow_member_view,
            connect=allow_voice if allow_member_view else False,
            speak=allow_voice if allow_member_view else False,
            use_voice_activation=allow_voice if allow_member_view else False,
        ),
    }

    if vip_role and allow_member_view:
        overwrites[vip_role] = discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            connect=True if allow_voice else None,
            speak=True if allow_voice else None,
            use_voice_activation=True if allow_voice else None,
        )

    for r in (extra_view_roles or []):
        if r and r != guild.default_role:
            overwrites[r] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                connect=True if allow_voice else None,
                speak=True if allow_voice else None,
                use_voice_activation=True if allow_voice else None,
            )

    if guild.me:
        overwrites[guild.me] = discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            manage_channels=True,
            manage_permissions=True,
            connect=True,
            move_members=True,
        )

    if guild.owner:
        overwrites[guild.owner] = discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            manage_channels=True,
            manage_permissions=True,
            connect=True,
            move_members=True,
        )

    for role in guild.roles:
        if role == guild.default_role:
            continue
        p = role.permissions
        if p.administrator or p.manage_guild or p.manage_channels or p.manage_roles:
            overwrites[role] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                manage_channels=True,
                manage_permissions=True,
                connect=True,
                speak=True,
                move_members=True,
            )

    return overwrites


async def _hide_verify_channel_for_member(guild: discord.Guild, member: discord.Member, cfg: dict, current_channel_id: int | None = None):
    verify_cid = cfg.get("verify_channel") or current_channel_id
    if not verify_cid:
        return
    ch = guild.get_channel(verify_cid)
    if isinstance(ch, discord.TextChannel):
        try:
            await ch.set_permissions(
                member,
                view_channel=False,
                send_messages=False,
                read_message_history=False,
                reason="Đã xác thực con người thành công — ẩn kênh xác thực cho gọn",
            )
        except discord.HTTPException:
            pass


# --- 3. SHOP DANH HIỆU, CÀ KHỊA & MENU GỌN ---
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
            ("/setupserver", "Dựng server riêng tư: xác thực xong mở kênh & ẩn kênh xác thực, có Role VIP & khu riêng tư."),
            ("/postscript", "Đăng bài chia sẻ Script có khung đẹp mắt, kèm code copy nhanh."),
            ("/setvip & /allowlink", "Cấp/gỡ Role VIP và mở quyền gửi link tự do cho kênh script/tài nguyên."),
            ("/createticketchannel & /createrolechannel", "Tạo kênh nút Ticket hoặc kênh menu tự nhận Role."),
            ("/createverifychannel", "Tạo kênh Captcha xác thực con người trước khi cấp Role."),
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
            ("/daily, /rank, /pay, /loan", "Nhận 2,000 Xu mỗi ngày, xem hồ sơ, chuyển Xu hoặc vay nóng."),
            ("/shop & /buytitle", "Đổi Xu lấy danh hiệu hiển thị trên `/rank`."),
            ("/toprich & /toplevel", "Xem bảng xếp hạng Top 5 Đại Gia và Top 5 Level."),
            ("/taixiu, /daga, /baucua, /blackjack, /slots", "Bộ mini-game cược Xu giải trí ngay trong kênh chat."),
        ],
    ),
}


# --- 4. CORE BOT ---
intents = discord.Intents.default()
intents.message_content = True
intents.members = True
intents.voice_states = True


class ScriptChatRoomBotV15(commands.Bot):
    def __init__(self):
        super().__init__(command_prefix="!", intents=intents)
        self.start_time = datetime.datetime.now(datetime.timezone.utc)
        self.spam_tracker = defaultdict(lambda: defaultdict(deque))
        self.nuke_tracker = defaultdict(lambda: defaultdict(deque))
        self.temp_voice_channels: set[int] = set()
        self.pending_captchas: dict[tuple[int, int], tuple[str, int]] = {}

    async def setup_hook(self):
        self.add_view(QuickPanelView())
        self.add_view(TicketOpenView())
        self.add_view(TicketCloseView())
        self.add_view(ApplicationReviewView())
        self.add_view(VerifyView())
        self.add_view(SelfRoleView([]))
        try:
            await self.tree.sync()
            print("Đã đồng bộ Slash Commands V15 Script, Chat & Treo Room Edition!")
        except discord.HTTPException as e:
            print(f"Cảnh báo đồng bộ lệnh (sẽ thử lại bằng /sync): {e}")

    def record_nuke_action(self, guild_id: int, actor_id: int, action_type: str, window: float = 8.0) -> int:
        now = datetime.datetime.now(datetime.timezone.utc).timestamp()
        dq = self.nuke_tracker[guild_id][(actor_id, action_type)]
        dq.append(now)
        while dq and now - dq[0] > window:
            dq.popleft()
        return len(dq)


bot = ScriptChatRoomBotV15()


@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.MissingPermissions):
        msg = "Bạn không có quyền sử dụng lệnh này!"
    elif isinstance(error, app_commands.BotMissingPermissions):
        msg = "Bot thiếu quyền thực hiện hành động này (kiểm tra quyền và vị trí Role của bot)."
    else:
        msg = f"Đã xảy ra lỗi: `{error}`"
    try:
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)
    except discord.HTTPException:
        pass


@bot.event
async def on_ready():
    print(f"Bot V15 {bot.user} đã online!")
    try:
        await bot.change_presence(activity=discord.Game(name="/menu | Script • Chat • Treo Room"))
    except discord.HTTPException:
        pass


# --- 5. TEMP VOICE (TREO ROOM / PHÒNG RIÊNG TỰ TẠO) ---
@bot.event
async def on_voice_state_update(member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
    guild = member.guild
    cfg = await get_server_config(guild.id)
    hub_id = cfg.get("temp_voice_channel")

    if hub_id and after.channel and after.channel.id == hub_id:
        category = after.channel.category
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(connect=True, view_channel=True),
            member: discord.PermissionOverwrite(manage_channels=True, move_members=True, connect=True),
        }
        try:
            temp_ch = await guild.create_voice_channel(
                name=f"🎧 Room của {member.display_name[:20]}",
                category=category,
                overwrites=overwrites,
                reason="Tạo phòng thoại/treo room riêng tự động",
            )
            bot.temp_voice_channels.add(temp_ch.id)
            await member.move_to(temp_ch)
        except discord.HTTPException:
            pass

    if before.channel and before.channel.id in bot.temp_voice_channels:
        if len(before.channel.members) == 0:
            bot.temp_voice_channels.discard(before.channel.id)
            try:
                await before.channel.delete(reason="Phòng riêng đã trống")
            except discord.HTTPException:
                pass


# --- 6. XÁC THỰC CON NGƯỜI (HUMAN CAPTCHA MODAL + BUTTON) ---
class HumanCaptchaModal(Modal, title="XÁC THỰC BẠN LÀ CON NGƯỜI"):
    def __init__(self, prompt_label: str, expected_answer: str):
        super().__init__()
        self.expected_answer = expected_answer.strip().lower()
        self.answer_input = TextInput(
            label=prompt_label[:45],
            placeholder="Nhập chính xác mã hoặc kết quả phép tính...",
            required=True,
            max_length=40,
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
            await interaction.response.send_message(
                f"❌ Chưa đúng (lần sai: **{fails}/3**). Thử thách mới: **{new_prompt}**\nBấm nút xác thực lại để thử nhé!",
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
                guild,
                "Xác thực con người thành công",
                f"Thành viên: {interaction.user.mention} (`{interaction.user.id}`) đã nhận role **{role.name}** và mở full kênh.",
                discord.Color.green(),
            )
            await interaction.response.send_message(
                f"🎉 Xác thực thành công! Đã cấp role **{role.name}** cho bạn tại **{guild.name}**.",
                ephemeral=True,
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
                    guild,
                    interaction.user,
                    cfg,
                    interaction.channel.id if interaction.channel else None,
                )
                await interaction.response.send_message(f"Bạn đã xác thực và có role **{role.name}** rồi!", ephemeral=True)
                return

        key = (guild.id, interaction.user.id)
        _, prev_fails = bot.pending_captchas.get(key, ("", 0))
        prompt_text, fresh_ans = generate_captcha_challenge()
        bot.pending_captchas[key] = (fresh_ans, prev_fails)
        await interaction.response.send_modal(HumanCaptchaModal(prompt_text, fresh_ans))


# --- 7. KÊNH LẤY ROLE TỰ CHỌN (SELF-ROLE) ---
class SelfRoleSelect(Select):
    def __init__(self, role_ids: list[int], guild: discord.Guild | None = None):
        options = []
        for rid in role_ids[:25]:
            role_obj = guild.get_role(rid) if guild else None
            label_text = role_obj.name if role_obj else f"Role ID: {rid}"
            options.append(
                discord.SelectOption(
                    label=label_text[:100],
                    value=str(rid),
                    description="Bấm chọn để nhận hoặc gỡ role này",
                )
            )
        if not options:
            options.append(discord.SelectOption(label="Chưa có role nào được cấu hình", value="none"))
        super().__init__(
            placeholder="Chọn role bạn muốn lấy hoặc gỡ...",
            min_values=0,
            max_values=max(1, len(options)),
            options=options,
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
            should_have = rid in selected_ids
            has_role = role in interaction.user.roles
            if should_have and not has_role:
                try:
                    await interaction.user.add_roles(role, reason="Self-role tự chọn")
                    added.append(role.name)
                except discord.HTTPException:
                    failed.append(role.name)
            elif not should_have and has_role:
                try:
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
            parts.append(f"⚠️ Lỗi quyền (kiểm tra thứ tự role bot): **{', '.join(failed)}**")
        if not parts:
            parts.append("Không có thay đổi role nào.")
        await interaction.response.send_message("\n".join(parts), ephemeral=True)


class SelfRoleView(View):
    def __init__(self, role_ids: list[int], guild: discord.Guild | None = None):
        super().__init__(timeout=None)
        self.add_item(SelfRoleSelect(role_ids, guild))


# --- 8. ĐĂNG SCRIPT CHUẨN FORM (MODAL + EMBED CHUYÊN NGHIỆP) ---
class PostScriptModal(Modal, title="ĐĂNG CHIA SẺ SCRIPT MỚI"):
    game_name = TextInput(
        label="1. Tên Game / Hub *",
        placeholder="VD: Blox Fruits - Hub v2.4",
        required=True,
        max_length=100,
    )
    status_note = TextInput(
        label="2. Trạng thái / Key *",
        placeholder="VD: Không Key (Keyless) | Hoạt động mượt trên các executor phổ biến",
        required=True,
        max_length=120,
    )
    features = TextInput(
        label="3. Tính năng nổi bật *",
        style=discord.TextStyle.paragraph,
        placeholder="VD: Auto Farm Level, Auto Raid, ESP, Sea Event...",
        required=True,
        max_length=500,
    )
    script_code = TextInput(
        label="4. Code Script (loadstring...) *",
        style=discord.TextStyle.paragraph,
        placeholder='loadstring(game:HttpGet("https://raw.githubusercontent.com/..."))()',
        required=True,
        max_length=900,
    )

    async def on_submit(self, interaction: discord.Interaction):
        if not isinstance(interaction.channel, discord.TextChannel):
            await interaction.response.send_message("Chỉ dùng lệnh này trong kênh văn bản của server!", ephemeral=True)
            return

        embed = discord.Embed(
            title=f"📜 SCRIPT: {self.game_name.value.strip()}",
            description=f"**Trạng thái:** {self.status_note.value.strip()}",
            color=discord.Color.from_rgb(46, 204, 113),
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        embed.add_field(name="✨ Tính năng nổi bật", value=self.features.value.strip(), inline=False)
        embed.add_field(
            name="📋 Code Script (Bấm nút copy ở góc phải khung code)",
            value=f"```lua\n{self.script_code.value.strip()}\n```",
            inline=False,
        )
        embed.set_footer(
            text=f"Chia sẻ bởi {interaction.user.display_name}",
            icon_url=interaction.user.display_avatar.url,
        )

        await interaction.response.send_message(embed=embed)


# --- 9. TUYỂN ADMIN / STAFF ---
class RejectReasonModal(Modal, title="Từ Chối Đơn Đăng Ký"):
    reason_input = TextInput(
        label="Lý do từ chối",
        style=discord.TextStyle.paragraph,
        placeholder="VD: Chưa đủ kinh nghiệm quản lý hoặc thời gian online chưa phù hợp...",
        required=True,
        max_length=400,
    )

    def __init__(self, target_user_id: int, review_message: discord.Message, review_embed: discord.Embed):
        super().__init__()
        self.target_user_id = target_user_id
        self.review_message = review_message
        self.review_embed = review_embed

    async def on_submit(self, interaction: discord.Interaction):
        guild = interaction.guild
        reason_text = self.reason_input.value.strip()
        self.review_embed.color = discord.Color.red()
        self.review_embed.add_field(
            name="Trạng thái",
            value=f"❌ Đã TỪ CHỐI bởi {interaction.user.mention}\nLý do: `{reason_text}`",
            inline=False,
        )
        try:
            await self.review_message.edit(embed=self.review_embed, view=None)
        except discord.HTTPException:
            pass

        if guild:
            member = guild.get_member(self.target_user_id)
            if member:
                try:
                    await member.send(
                        f"Đơn đăng ký Admin/Staff tại **{guild.name}** của bạn đã bị **từ chối**.\nLý do: {reason_text}"
                    )
                except discord.HTTPException:
                    pass
            await send_mod_log(
                guild,
                "Từ chối đơn tuyển Admin/Staff",
                f"Người duyệt: {interaction.user.mention}\nỨng viên ID: `{self.target_user_id}`\nLý do: `{reason_text}`",
                discord.Color.red(),
            )
        await interaction.response.send_message("Đã từ chối đơn và thông báo cho ứng viên.", ephemeral=True)


class ApplicationReviewView(View):
    def __init__(self):
        super().__init__(timeout=None)

    def _extract_id(self, embed: discord.Embed, prefix: str) -> int | None:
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

    @discord.ui.button(label="Duyệt Đơn", style=discord.ButtonStyle.success, custom_id="v15_app_approve")
    async def approve_btn(self, interaction: discord.Interaction, button: Button):
        if not isinstance(interaction.user, discord.Member) or not (
            interaction.user.guild_permissions.administrator or interaction.user.guild_permissions.manage_guild
        ):
            await interaction.response.send_message("Chỉ Admin hoặc quản lý mới được duyệt đơn!", ephemeral=True)
            return
        guild = interaction.guild
        msg = interaction.message
        if not guild or not msg or not msg.embeds:
            return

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
        embed.add_field(
            name="Trạng thái",
            value=f"✅ Đã DUYỆT bởi {interaction.user.mention}\n{role_note}",
            inline=False,
        )
        await msg.edit(embed=embed, view=None)

        if member:
            try:
                await member.send(f"Chúc mừng! Đơn đăng ký Admin/Staff tại **{guild.name}** của bạn đã được **DUYỆT**. {role_note}")
            except discord.HTTPException:
                pass

        await send_mod_log(
            guild,
            "Đã duyệt đơn tuyển Admin/Staff",
            f"Người duyệt: {interaction.user.mention}\nỨng viên: {member.mention if member else uid}\n{role_note}",
            discord.Color.green(),
        )
        await interaction.response.send_message(f"Đã duyệt đơn! ({role_note})", ephemeral=True)

    @discord.ui.button(label="Từ Chối", style=discord.ButtonStyle.danger, custom_id="v15_app_reject")
    async def reject_btn(self, interaction: discord.Interaction, button: Button):
        if not isinstance(interaction.user, discord.Member) or not (
            interaction.user.guild_permissions.administrator or interaction.user.guild_permissions.manage_guild
        ):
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
        if app_id:
            await set_application_status(app_id, "rejected")
        await interaction.response.send_modal(RejectReasonModal(uid, msg, embed))


class AdminApplyModal(Modal, title="ĐƠN ĐĂNG KÝ TUYỂN ADMIN / STAFF"):
    discord_name = TextInput(label="1. Tên Discord *", placeholder="VD: user_discord", required=True, max_length=100)
    age = TextInput(label="2. Tuổi *", placeholder="VD: 18", required=True, max_length=20)
    reason = TextInput(
        label="3. Lý do muốn làm admin *",
        style=discord.TextStyle.paragraph,
        placeholder="Nhập lý do bạn muốn tham gia đội ngũ Admin/Staff...",
        required=True,
        max_length=500,
    )
    contribution = TextInput(
        label="4. Bạn có thể làm gì đóng góp cho server *",
        style=discord.TextStyle.paragraph,
        placeholder="VD: Hỗ trợ member, duyệt script, quản lý room voice...",
        required=True,
        max_length=500,
    )
    free_time = TextInput(
        label="5. Thời gian rảnh *",
        placeholder="VD: Rảnh buổi tối 19h - 23h, cuối tuần rảnh cả ngày",
        required=True,
        max_length=400,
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
                "Server chưa cài kênh nhận đơn tuyển Admin/Staff. Hãy nhờ Admin dùng lệnh `/setappchannel`.",
                ephemeral=True,
            )
            return

        app_id = await create_application(
            guild.id,
            interaction.user.id,
            self.discord_name.value.strip(),
            self.age.value.strip(),
            self.reason.value.strip(),
            self.contribution.value.strip(),
            self.free_time.value.strip(),
        )

        embed = discord.Embed(
            title=f"ĐƠN ĐĂNG KÝ ADMIN / STAFF #{app_id}",
            description=f"Người nộp: {interaction.user.mention} (`{interaction.user.id}`)",
            color=discord.Color.gold(),
            timestamp=datetime.datetime.now(datetime.timezone.utc),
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
            await interaction.response.send_message(
                "Đã gửi đơn đăng ký thành công! Vui lòng chờ Ban Quản Trị xét duyệt.",
                ephemeral=True,
            )
        except discord.HTTPException:
            await interaction.response.send_message(
                "Không thể gửi đơn vào kênh xét duyệt (kiểm tra quyền của bot tại kênh duyệt đơn).",
                ephemeral=True,
            )


# --- 10. GIVEAWAY ---
class GiveawayView(View):
    def __init__(self, prize: str, host_id: int):
        super().__init__(timeout=None)
        self.prize = prize
        self.host_id = host_id
        self.entries: set[int] = set()

    @discord.ui.button(label="Tham Gia Giveaway", style=discord.ButtonStyle.primary, custom_id="v15_ga_join")
    async def join_btn(self, interaction: discord.Interaction, button: Button):
        uid = interaction.user.id
        if uid in self.entries:
            self.entries.remove(uid)
            await interaction.response.send_message("Bạn đã rút khỏi danh sách tham gia Giveaway.", ephemeral=True)
        else:
            self.entries.add(uid)
            await interaction.response.send_message(
                f"Đã ghi danh tham gia Giveaway **{self.prize}**! (Tổng: {len(self.entries)} người)",
                ephemeral=True,
            )

    @discord.ui.button(label="Bốc Thăm (Admin/Host)", style=discord.ButtonStyle.success, custom_id="v15_ga_draw")
    async def draw_btn(self, interaction: discord.Interaction, button: Button):
        is_allowed = (
            interaction.user.id == self.host_id
            or (isinstance(interaction.user, discord.Member) and interaction.user.guild_permissions.administrator)
        )
        if not is_allowed:
            await interaction.response.send_message("Chỉ người tạo giveaway hoặc Admin mới được bốc thăm!", ephemeral=True)
            return
        if not self.entries:
            await interaction.response.send_message("Chưa có ai tham gia Giveaway này.", ephemeral=True)
            return
        winner_id = random.choice(list(self.entries))
        for child in self.children:
            if isinstance(child, Button):
                child.disabled = True
        await interaction.response.edit_message(
            content=f"🎉 Chúc mừng <@{winner_id}> đã trúng Giveaway: **{self.prize}**!",
            view=self,
        )


# --- 11. ANTI-NUKE, CHÀO MỪNG & LOG ---
async def handle_possible_nuke(guild: discord.Guild, action_name: str, audit_action: discord.AuditLogAction):
    cfg = await get_server_config(guild.id)
    if cfg["antinuke"] != 1 or not guild.me or not guild.me.guild_permissions.view_audit_log:
        return
    try:
        async for entry in guild.audit_logs(limit=3, action=audit_action):
            if not entry.user or (bot.user and entry.user.id == bot.user.id) or entry.user.id == guild.owner_id:
                continue
            count = bot.record_nuke_action(guild.id, entry.user.id, action_name)
            if count >= 3:
                member = guild.get_member(entry.user.id)
                stripped_roles = []
                if member and guild.me.guild_permissions.manage_roles:
                    dangerous_perms = (
                        discord.Permissions(administrator=True)
                        | discord.Permissions(manage_channels=True)
                        | discord.Permissions(manage_roles=True)
                        | discord.Permissions(ban_members=True)
                        | discord.Permissions(kick_members=True)
                    )
                    for role in member.roles:
                        if role != guild.default_role and role < guild.me.top_role and (role.permissions & dangerous_perms.value):
                            try:
                                await member.remove_roles(role, reason=f"Anti-Nuke kích hoạt ({action_name})")
                                stripped_roles.append(role.name)
                            except discord.HTTPException:
                                pass
                await send_mod_log(
                    guild,
                    "Cảnh báo Anti-Nuke!",
                    (
                        f"Đối tượng: {entry.user.mention} (`{entry.user.id}`)\n"
                        f"Hành động: **{action_name}** ({count} lần / 8s)\n"
                        f"Role đã gỡ: `{', '.join(stripped_roles) if stripped_roles else 'Không gỡ được / Không có'}`"
                    ),
                )
            break
    except discord.HTTPException:
        pass


@bot.event
async def on_guild_channel_delete(channel: discord.abc.GuildChannel):
    if isinstance(channel, discord.GuildChannel):
        await handle_possible_nuke(channel.guild, "Xóa kênh hàng loạt", discord.AuditLogAction.channel_delete)


@bot.event
async def on_member_ban(guild: discord.Guild, user: discord.User):
    await handle_possible_nuke(guild, "Ban thành viên hàng loạt", discord.AuditLogAction.ban)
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
            try:
                await ch.send(embed=embed)
            except discord.HTTPException:
                pass


@bot.event
async def on_member_remove(member: discord.Member):
    cfg = await get_server_config(member.guild.id)
    if cfg["goodbye_channel"]:
        ch = member.guild.get_channel(cfg["goodbye_channel"])
        if isinstance(ch, discord.TextChannel):
            try:
                await ch.send(f"**{member}** (`{member.id}`) đã rời server.")
            except discord.HTTPException:
                pass


@bot.event
async def on_message_delete(message: discord.Message):
    if not message.guild or message.author.bot:
        return
    cfg = await get_server_config(message.guild.id)
    if cfg["log_channel"] and message.channel.id != cfg["log_channel"]:
        content = message.content[:500] if message.content else "[Không có nội dung văn bản / Có file đính kèm]"
        await send_mod_log(
            message.guild,
            "Tin nhắn bị xóa",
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
            after.guild,
            "Tin nhắn được chỉnh sửa",
            (
                f"Tác giả: {after.author.mention} (`{after.author.id}`)\nKênh: {after.channel.mention}\n"
                f"Trước: `{(before.content or '')[:300]}`\nSau: `{(after.content or '')[:300]}`"
            ),
            discord.Color.blue(),
        )


# --- 12. QUICK PANEL & TICKET ---
class QuickPanelView(View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Điểm Danh (+2k Xu)", style=discord.ButtonStyle.green, custom_id="v15_daily")
    async def daily_btn(self, interaction: discord.Interaction, button: Button):
        u = await get_user(interaction.user.id)
        u["xu"] += 2000
        await update_user(interaction.user.id, u["xu"], u["warns"], u["xp"], u["level"], u["title"], u["afk_reason"])
        await interaction.response.send_message(f"Nhận thành công **2,000 Xu**! (Ví: {u['xu']:,} Xu)", ephemeral=True)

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
        u = await get_user(interaction.user.id)
        if u["xu"] >= 200:
            await interaction.response.send_message("Chỉ vay nóng được khi số Xu dưới 200!", ephemeral=True)
            return
        u["xu"] += 500
        await update_user(interaction.user.id, u["xu"], u["warns"], u["xp"], u["level"], u["title"], u["afk_reason"])
        await interaction.response.send_message("Đã nhận **500 Xu** cứu đói!", ephemeral=True)


class TicketCloseView(View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Đóng Ticket", style=discord.ButtonStyle.danger, custom_id="v15_close_ticket")
    async def close_ticket_btn(self, interaction: discord.Interaction, button: Button):
        if not interaction.channel or not isinstance(interaction.channel, discord.TextChannel):
            return
        await interaction.response.send_message("Đang đóng ticket sau 3 giây...")
        await delete_ticket_record(interaction.channel.id)
        await send_mod_log(
            interaction.guild,
            "Ticket đã đóng",
            f"Kênh: `#{interaction.channel.name}` — Đóng bởi {interaction.user.mention}",
            discord.Color.greyple(),
        )
        await asyncio.sleep(3)
        try:
            await interaction.channel.delete(reason=f"Đóng ticket bởi {interaction.user}")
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
        cfg = await get_server_config(guild.id)
        category = guild.get_channel(cfg["ticket_category"]) if cfg["ticket_category"] else None
        if not isinstance(category, discord.CategoryChannel):
            category = None

        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            interaction.user: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True),
        }

        ping_mentions = []
        if cfg["ticket_roles"]:
            for rid in cfg["ticket_roles"]:
                r = guild.get_role(rid)
                if r:
                    overwrites[r] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)
                    ping_mentions.append(r.mention)
        else:
            for role in guild.roles:
                if role.permissions.administrator or role.permissions.manage_messages:
                    overwrites[role] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)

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
            mention_text = " ".join([interaction.user.mention] + ping_mentions)
            await channel.send(content=mention_text, embed=embed, view=TicketCloseView())
            await interaction.response.send_message(f"Đã mở phòng ticket riêng tại {channel.mention}!", ephemeral=True)
        except discord.HTTPException as e:
            await interaction.response.send_message(f"Không thể tạo kênh ticket: `{e}`", ephemeral=True)


# --- 13. KIỂM DUYỆT TIN NHẮN (ƯU TIÊN KÊNH SCRIPT, CHỐNG SPAM/LINK, AFK & XP) ---
@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild:
        return

    member = message.author if isinstance(message.author, discord.Member) else None
    is_staff = bool(member and (member.guild_permissions.administrator or member.guild_permissions.manage_guild))
    cfg = await get_server_config(message.guild.id)

    if cfg["trap_channel"] and message.channel.id == cfg["trap_channel"] and not is_staff:
        try:
            await message.delete()
        except discord.HTTPException:
            pass
        if member:
            try:
                await member.ban(reason="Nhắn tin vào kênh bẫy chống spam/nuke")
                await message.channel.send(f"Đã **BAN** {member.mention} vì nhắn vào kênh bẫy!", delete_after=6)
                await send_mod_log(
                    message.guild,
                    "Bẫy kênh chống Spam/Nuke kích hoạt",
                    f"Người dùng: {member.mention} (`{member.id}`)\nKênh: {message.channel.mention}\nNội dung: `{(message.content or '')[:200]}`",
                )
            except discord.HTTPException:
                pass
        return

    spam_active = is_channel_protected(
        message.channel,
        cfg["antispam"],
        cfg["antispam_mode"],
        cfg["antispam_channels"],
        cfg["allowspam_channels"],
    )
    if spam_active and not is_staff and member:
        now = datetime.datetime.now(datetime.timezone.utc).timestamp()
        dq = bot.spam_tracker[message.guild.id][member.id]
        dq.append(now)
        while dq and now - dq[0] > 6.0:
            dq.popleft()
        if len(dq) >= 5:
            dq.clear()
            try:
                await message.delete()
                await member.timeout(datetime.timedelta(minutes=10), reason="Spam tin nhắn quá nhanh")
                await message.channel.send(f"{member.mention} spam quá nhanh, bị timeout 10 phút!", delete_after=6)
                await send_mod_log(
                    message.guild,
                    "Chống Spam kích hoạt",
                    f"Người dùng: {member.mention} (`{member.id}`) tại {message.channel.mention}",
                    discord.Color.orange(),
                )
            except discord.HTTPException:
                pass
            return

    content = (message.content or "").lower()

    link_active = is_channel_protected(
        message.channel,
        cfg["antilink"],
        cfg["antilink_mode"],
        cfg["antilink_channels"],
        cfg["allowlink_channels"],
    )
    if link_active and ("http://" in content or "https://" in content or "discord.gg/" in content):
        if member and not member.guild_permissions.manage_messages:
            try:
                await message.delete()
                await member.timeout(datetime.timedelta(minutes=10), reason="Gửi link ở kênh không cho phép")
                await message.channel.send(f"{member.mention} kênh này không cho phép gửi link, bị timeout 10 phút!", delete_after=5)
            except discord.HTTPException:
                pass
            return

    is_script_allowed = message.channel.id in cfg["allowlink_channels"]
    if not is_script_allowed and not is_staff:
        for word in cfg["badwords"]:
            if word and re.search(rf"(?<!\w){re.escape(word)}(?!\w)", content):
                try:
                    await message.delete()
                except discord.HTTPException:
                    pass
                u = await get_user(message.author.id)
                u["warns"] += 1
                await update_user(message.author.id, u["xu"], u["warns"], u["xp"], u["level"], u["title"], u["afk_reason"])
                await message.channel.send(f"{message.author.mention} dùng từ cấm! Cảnh cáo ({u['warns']}/3)", delete_after=5)
                if u["warns"] >= 3 and member:
                    try:
                        await member.kick(reason="Vi phạm từ cấm quá 3 lần")
                        await send_mod_log(
                            message.guild,
                            "Kick do vi phạm từ cấm",
                            f"Người dùng: {member.mention} (`{member.id}`) đạt 3/3 cảnh cáo.",
                        )
                    except discord.HTTPException:
                        pass
                return

    u = await get_user(message.author.id)
    afk_reason = u["afk_reason"]
    if afk_reason:
        afk_reason = None
        try:
            await message.channel.send(f"Chào mừng {message.author.mention} đã quay lại (đã tắt trạng thái AFK).", delete_after=5)
        except discord.HTTPException:
            pass

    if message.mentions:
        for mentioned in message.mentions:
            if mentioned.id != message.author.id and not mentioned.bot:
                m_data = await get_user(mentioned.id)
                if m_data["afk_reason"]:
                    try:
                        await message.channel.send(
                            f"{mentioned.display_name} hiện đang AFK: `{m_data['afk_reason']}`",
                            delete_after=6,
                        )
                    except discord.HTTPException:
                        pass

    xp = u["xp"] + random.randint(15, 30)
    level = u["level"]
    if xp >= level * 100:
        level += 1
        xp = 0
        try:
            await message.channel.send(f"Chúc mừng {message.author.mention} đã lên **Level {level}**!")
        except discord.HTTPException:
            pass

    await update_user(message.author.id, u["xu"], u["warns"], xp, level, u["title"], afk_reason)
    await bot.process_commands(message)


# --- 14. HỆ THỐNG NHẠC ---
ytdl_format_options = {"format": "bestaudio/best", "noplaylist": True, "quiet": True}
ffmpeg_options = {"options": "-vn"}
ytdl = yt_dlp.YoutubeDL(ytdl_format_options)


class YTDLSource(discord.PCMVolumeTransformer):
    def __init__(self, source, *, data, volume=0.5):
        super().__init__(source, volume)
        self.title = data.get("title") or "Không rõ tên"

    @classmethod
    async def from_url(cls, url: str, *, loop=None):
        loop = loop or asyncio.get_running_loop()
        data = await asyncio.wait_for(
            loop.run_in_executor(None, lambda: ytdl.extract_info(url, download=False)),
            timeout=25.0,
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
        if interaction.guild.voice_client is None:
            await channel.connect()
        elif interaction.guild.voice_client.channel != channel:
            await interaction.guild.voice_client.move_to(channel)

        player = await YTDLSource.from_url(tu_khoa, loop=bot.loop)
        vc = interaction.guild.voice_client
        if vc and vc.is_playing():
            vc.stop()
        if vc:
            vc.play(player)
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


# --- 15. MENU DỄ ĐỌC, DỰNG SERVER 1-CLICK & ĐĂNG SCRIPT ---
def build_menu_embed(page_key: str = "server") -> discord.Embed:
    title_text, subtitle_text, items = MENU_PAGES.get(page_key, MENU_PAGES["server"])
    embed = discord.Embed(
        title=f"📖 HƯỚNG DẪN BOT V15 — {title_text}",
        description=f"{subtitle_text}\n*Chọn mục khác ở thanh chọn bên dưới.*",
        color=discord.Color.blurple(),
    )
    for cmd_name, desc in items:
        embed.add_field(name=cmd_name, value=desc, inline=False)
    return embed


class MenuCategorySelect(Select):
    def __init__(self, current_key: str = "server"):
        options = [
            discord.SelectOption(
                label="1. Dựng Server & Đăng Script",
                value="server",
                description="Tự dựng server riêng tư, role VIP, đăng script đẹp",
                default=(current_key == "server"),
            ),
            discord.SelectOption(
                label="2. Treo Room & Voice",
                value="room",
                description="Tạo phòng thoại riêng tự động, nhạc voice, AFK",
                default=(current_key == "room"),
            ),
            discord.SelectOption(
                label="3. Chat, Cà Khịa & Cộng Đồng",
                value="community",
                description="Chửi/roast vui, tuyển Staff, poll, giveaway",
                default=(current_key == "community"),
            ),
            discord.SelectOption(
                label="4. Chống Link, Spam & Kiểm Duyệt",
                value="guard",
                description="Chọn kênh chặn/cho phép link, spam, từ cấm, warn/ban",
                default=(current_key == "guard"),
            ),
            discord.SelectOption(
                label="5. Xu, Rank & Mini-Game",
                value="economy",
                description="Điểm danh, shop danh hiệu, top rank, tài xỉu, bầu cua...",
                default=(current_key == "economy"),
            ),
        ]
        super().__init__(placeholder="Chọn nhóm lệnh muốn xem...", min_values=1, max_values=1, options=options)

    async def callback(self, interaction: discord.Interaction):
        selected_key = self.values[0]
        await interaction.response.edit_message(embed=build_menu_embed(selected_key), view=MenuView(selected_key))


class MenuView(View):
    def __init__(self, current_key: str = "server"):
        super().__init__(timeout=180)
        self.add_item(MenuCategorySelect(current_key))


@bot.tree.command(name="menu", description="Xem hướng dẫn lệnh V15 (Script, Chat & Treo Room)")
async def menu(interaction: discord.Interaction):
    await interaction.response.send_message(embed=build_menu_embed("server"), view=MenuView("server"))


@bot.tree.command(name="postscript", description="Đăng bài chia sẻ Script có khung đẹp mắt & dễ copy")
async def postscript(interaction: discord.Interaction):
    await interaction.response.send_modal(PostScriptModal())


@bot.tree.command(
    name="setupserver",
    description="[Admin] Dựng server riêng tư: xác thực xong mở kênh & ẩn kênh xác thực, có Role VIP & khu riêng tư",
)
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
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
    missing_perms = []
    if not me_perms.administrator:
        for req_name, has_it in [
            ("Manage Channels", me_perms.manage_channels),
            ("Manage Roles", me_perms.manage_roles),
            ("Manage Permissions", me_perms.manage_permissions),
        ]:
            if not has_it:
                missing_perms.append(req_name)
    if missing_perms:
        await interaction.followup.send(
            f"❌ Bot thiếu quyền: **{', '.join(missing_perms)}**. Hãy cấp quyền hoặc bật Administrator cho Bot rồi chạy lại `/setupserver`.",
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
            f"Hãy kéo role của Bot lên trên các role này trong **Cài đặt Server > Vai trò** để Bot cấp/gỡ role trơn tru.",
            ephemeral=True,
        )
        return

    try:
        member_role = role_thanh_vien or await guild.create_role(
            name="Thành Viên",
            color=discord.Color.green(),
            reason="Role mở khóa server sau xác thực con người",
        )
        vip_role = role_vip or await guild.create_role(
            name="VIP",
            color=discord.Color.gold(),
            reason="Role VIP server",
        )
        script_role = role_script or await guild.create_role(
            name="Script Hunter",
            color=discord.Color.blue(),
            reason="Role sở thích Script",
        )
        room_role = role_treo_room or await guild.create_role(
            name="Treo Room",
            color=discord.Color.purple(),
            reason="Role sở thích Treo Room",
        )

        standard_overwrites = _build_full_access_overwrites(
            guild,
            member_role,
            vip_role=vip_role,
            allow_member_view=True,
            allow_member_send=True,
            allow_voice=False,
        )
        voice_overwrites = _build_full_access_overwrites(
            guild,
            member_role,
            vip_role=vip_role,
            allow_member_view=True,
            allow_member_send=True,
            allow_voice=True,
        )
        readonly_overwrites = _build_full_access_overwrites(
            guild,
            member_role,
            vip_role=vip_role,
            allow_member_view=True,
            allow_member_send=False,
            allow_voice=False,
        )

        private_zone_roles = [r for r in (role_xem_rieng, vip_role) if r is not None]
        custom_private_overwrites = _build_full_access_overwrites(
            guild,
            member_role,
            vip_role=vip_role,
            extra_view_roles=private_zone_roles,
            allow_member_view=False,
            allow_member_send=False,
            allow_voice=True,
        )

        staff_only_overwrites = _build_full_access_overwrites(
            guild,
            member_role,
            vip_role=None,
            extra_view_roles=[],
            allow_member_view=False,
            allow_member_send=False,
            allow_voice=False,
        )

        # 1. Khu Xác Thực
        cat_welcome = await guild.create_category("📌 KHU XÁC THỰC")
        ch_welcome = await guild.create_text_channel(
            "👋│chao-mung",
            category=cat_welcome,
            overwrites=standard_overwrites,
        )
        ch_rules = await guild.create_text_channel(
            "📜│luat-le",
            category=cat_welcome,
            overwrites=readonly_overwrites,
        )
        ch_verify = await guild.create_text_channel(
            "✅│xac-thuc",
            category=cat_welcome,
            overwrites={
                guild.default_role: discord.PermissionOverwrite(
                    view_channel=True,
                    send_messages=False,
                    read_message_history=True,
                ),
                member_role: discord.PermissionOverwrite(
                    view_channel=False,
                    send_messages=False,
                    read_message_history=False,
                ),
                vip_role: discord.PermissionOverwrite(
                    view_channel=False,
                    send_messages=False,
                    read_message_history=False,
                ),
            },
        )

        # 2. Khu Cộng Đồng & Chat
        cat_chat = await guild.create_category("💬 CỘNG ĐỒNG & CHAT", overwrites=standard_overwrites)
        ch_roles = await guild.create_text_channel(
            "🎭│nhan-role",
            category=cat_chat,
            overwrites=readonly_overwrites,
        )
        ch_general = await guild.create_text_channel("💭│chat-tong", category=cat_chat)
        await guild.create_text_channel("🔥│khoe-hang-flex", category=cat_chat)
        await guild.create_text_channel("🤖│lenh-bot", category=cat_chat)

        # 3. Khu Script & Tài Nguyên
        cat_script = await guild.create_category("📜 KHU SCRIPT & TÀI NGUYÊN", overwrites=standard_overwrites)
        ch_script = await guild.create_text_channel("⚡│share-script", category=cat_script)
        await guild.create_text_channel("🛠️│thao-luan-script", category=cat_script)

        # 4. Khu Treo Room & Voice
        cat_voice = await guild.create_category("🎧 TREO ROOM & VOICE", overwrites=voice_overwrites)
        await guild.create_voice_channel("💤 Treo Máy / AFK", category=cat_voice, overwrites=voice_overwrites)
        vc_hub = await guild.create_voice_channel("➕ Tạo Room Riêng", category=cat_voice, overwrites=voice_overwrites)
        await guild.create_voice_channel("🎮 Phòng Chơi Chung", category=cat_voice, overwrites=voice_overwrites)

        # 5. Danh Mục Riêng Tự Tạo
        clean_cat_name = ten_danh_muc_rieng.strip()[:90] or "⭐ KHU RIÊNG TƯ"
        cat_custom = await guild.create_category(clean_cat_name, overwrites=custom_private_overwrites)
        ch_custom_chat = await guild.create_text_channel("🔒│phong-rieng", category=cat_custom, overwrites=custom_private_overwrites)
        await guild.create_voice_channel("🔒 Room Riêng VIP", category=cat_custom, overwrites=custom_private_overwrites)

        # 6. Khu Hỗ Trợ & BQT
        cat_staff = await guild.create_category("🎫 HỖ TRỢ & QUẢN TRỊ", overwrites=standard_overwrites)
        ch_ticket = await guild.create_text_channel("📩│gui-ticket", category=cat_staff)
        ch_apply = await guild.create_text_channel("📝│tuyen-staff", category=cat_staff)
        ch_log = await guild.create_text_channel(
            "📋│mod-log",
            category=cat_staff,
            overwrites=staff_only_overwrites,
        )

        self_rids = [script_role.id, room_role.id, vip_role.id]
        await update_config(guild.id, "welcome_channel", ch_welcome.id)
        await update_config(guild.id, "verify_role", member_role.id)
        await update_config(guild.id, "verify_channel", ch_verify.id)
        await update_config(guild.id, "self_roles", _serialize_id_list(self_rids))
        await update_config(guild.id, "allowlink_channels", _serialize_id_list([ch_script.id]))
        await update_config(guild.id, "temp_voice_channel", vc_hub.id)
        await update_config(guild.id, "ticket_category", cat_staff.id)
        await update_config(guild.id, "app_channel", ch_apply.id)
        await update_config(guild.id, "log_channel", ch_log.id)

        await ch_rules.send(
            embed=discord.Embed(
                title=f"📜 NỘI QUY SERVER — {guild.name}",
                description=(
                    "1. Tôn trọng mọi người, không gây war hoặc xúc phạm nặng.\n"
                    "2. Vào kênh **✅│xac-thuc** bấm xác thực con người để mở full server (xác thực xong kênh đó sẽ tự ẩn).\n"
                    "3. Chỉ gửi link/code script tại khu **📜 KHU SCRIPT & TÀI NGUYÊN**.\n"
                    "4. Không spam tin nhắn hoặc gửi link độc hại."
                ),
                color=discord.Color.gold(),
            )
        )
        await ch_verify.send(
            embed=discord.Embed(
                title="🛡️ XÁC THỰC CON NGƯỜI ĐỂ VÀO SERVER",
                description=(
                    "Server đang khóa riêng tư.\n"
                    f"Bấm nút **Xác Thực Con Người (Nhận Role)** bên dưới và giải Captcha để nhận {member_role.mention} và mở toàn bộ kênh!"
                ),
                color=discord.Color.green(),
            ),
            view=VerifyView(),
        )
        await ch_roles.send(
            embed=discord.Embed(
                title="🎭 NHẬN ROLE SỞ THÍCH",
                description=(
                    f"Chọn role phù hợp với bạn:\n"
                    f"• {script_role.mention}: Nhận thông báo & thảo luận Script\n"
                    f"• {room_role.mention}: Hội anh em hay treo room & voice\n"
                    f"• {vip_role.mention}: Role VIP"
                ),
                color=discord.Color.blurple(),
            ),
            view=SelfRoleView(self_rids, guild),
        )
        await ch_script.send(
            embed=discord.Embed(
                title="⚡ KÊNH CHIA SẺ SCRIPT",
                description=(
                    "Kênh này đã mở quyền gửi link & code `loadstring(...)` tự do!\n"
                    "Dùng `/postscript` để đăng bài script có khung đẹp và nút copy code."
                ),
                color=discord.Color.green(),
            )
        )
        await ch_custom_chat.send(
            embed=discord.Embed(
                title=f"🔒 {clean_cat_name}",
                description=(
                    f"Danh mục riêng tư dành cho: {role_xem_rieng.mention if role_xem_rieng else 'Role được chỉ định'}, "
                    f"{vip_role.mention} và các role quản lý / Admin của server."
                ),
                color=discord.Color.gold(),
            )
        )
        await ch_ticket.send(
            embed=discord.Embed(
                title="🎫 TRUNG TÂM HỖ TRỢ",
                description="Gặp sự cố hoặc cần hỗ trợ riêng? Bấm nút bên dưới để mở Ticket.",
                color=discord.Color.teal(),
            ),
            view=TicketOpenView(),
        )
        await ch_general.send(
            "🎉 Hệ thống **Script • Chat • Treo Room** đã sẵn sàng! Gõ `/menu` để xem hướng dẫn."
        )

        xem_rieng_text = role_xem_rieng.mention if role_xem_rieng else "Chưa chọn thêm (mặc định VIP + Admin/role quản lý)"
        await interaction.followup.send(
            "✅ Đã dựng server hoàn chỉnh!\n"
            f"• Xác thực: {ch_verify.mention} (cấp {member_role.mention}, xác thực xong tự ẩn kênh này)\n"
            f"• Role VIP: {vip_role.mention}\n"
            f"• Danh mục riêng tư: **{clean_cat_name}** (role xem: {xem_rieng_text})\n"
            f"• Admin / chủ server / role có quyền quản lý: mặc định xem & thao tác thoải mái mọi kênh.",
            ephemeral=True,
        )
    except discord.HTTPException as e:
        await interaction.followup.send(f"Lỗi khi dựng server: `{e}`", ephemeral=True)


@bot.tree.command(name="setvip", description="[Admin] Cấp hoặc gỡ role VIP cho thành viên")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
@app_commands.choices(
    hanh_dong=[
        app_commands.Choice(name="Cấp role VIP", value="add"),
        app_commands.Choice(name="Gỡ role VIP", value="remove"),
    ]
)
async def setvip(interaction: discord.Interaction, member: discord.Member, hanh_dong: app_commands.Choice[str], role_vip: discord.Role | None = None):
    if not interaction.guild:
        return
    vip = role_vip or discord.utils.get(interaction.guild.roles, name="VIP")
    if not vip:
        await interaction.response.send_message("Không tìm thấy role `VIP` — hãy chọn tham số `role_vip`.", ephemeral=True)
        return
    if hanh_dong.value == "add":
        await member.add_roles(vip, reason=f"Cấp role VIP bởi {interaction.user}")
        await interaction.response.send_message(f"Đã cấp role {vip.mention} cho {member.mention}!")
    else:
        await member.remove_roles(vip, reason=f"Gỡ role VIP bởi {interaction.user}")
        await interaction.response.send_message(f"Đã gỡ role {vip.mention} khỏi {member.mention}.")


@bot.tree.command(name="ping", description="Kiểm tra tốc độ phản hồi (ping) của Bot")
async def ping(interaction: discord.Interaction):
    latency_ms = round(bot.latency * 1000)
    await interaction.response.send_message(f"🏓 Pong! Độ trễ hiện tại: **{latency_ms} ms**")


@bot.tree.command(name="chui", description="Chửi / cà khịa thẳng mặt một người vui vẻ trong kênh")
async def chui(interaction: discord.Interaction, member: discord.Member, loi_mang: str | None = None):
    if loi_mang and loi_mang.strip():
        clean = loi_mang.strip()[:260]
        await interaction.response.send_message(f"🔥 {member.mention}, nghe cho rõ đây: **{clean}**")
    else:
        line = random.choice(ROAST_LINES).format(target=member.mention)
        await interaction.response.send_message(f"🔥 {line}")


@bot.tree.command(name="roast", description="Cà khịa thẳng mặt ngẫu nhiên một người")
async def roast(interaction: discord.Interaction, member: discord.Member):
    line = random.choice(ROAST_LINES).format(target=member.mention)
    await interaction.response.send_message(f"💥 {line}")


@bot.tree.command(name="tuyenadmin", description="Mở form đăng ký tuyển Admin / Staff và gửi duyệt")
async def tuyenadmin(interaction: discord.Interaction):
    await interaction.response.send_modal(AdminApplyModal())


@bot.tree.command(name="shop", description="Xem cửa hàng danh hiệu đổi bằng Xu")
async def shop(interaction: discord.Interaction):
    embed = discord.Embed(
        title="🛒 CỬA HÀNG DANH HIỆU SERVER",
        description="Dùng lệnh `/buytitle` để mua danh hiệu hiển thị trên `/rank` và `/toprich`.",
        color=discord.Color.gold(),
    )
    for code, (title_name, price) in TITLE_SHOP.items():
        embed.add_field(name=f"{title_name} (`{code}`)", value=f"Giá: **{price:,} Xu**", inline=True)
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="buytitle", description="Mua danh hiệu trong cửa hàng bằng Xu")
@app_commands.choices(
    goi=[
        app_commands.Choice(name="VIP Member (5,000 Xu)", value="vip"),
        app_commands.Choice(name="Thợ Săn Script (12,000 Xu)", value="script_hunter"),
        app_commands.Choice(name="Đại Gia Server (25,000 Xu)", value="dai_gia"),
        app_commands.Choice(name="Huyền Thoại SV (50,000 Xu)", value="huyen_thoai"),
    ]
)
async def buytitle(interaction: discord.Interaction, goi: app_commands.Choice[str]):
    title_name, price = TITLE_SHOP[goi.value]
    u = await get_user(interaction.user.id)
    if u["xu"] < price:
        await interaction.response.send_message(f"Bạn cần **{price:,} Xu** để mua danh hiệu **{title_name}**!", ephemeral=True)
        return
    u["xu"] -= price
    await update_user(interaction.user.id, u["xu"], u["warns"], u["xp"], u["level"], title_name, u["afk_reason"])
    await interaction.response.send_message(f"Chúc mừng {interaction.user.mention} đã sở hữu danh hiệu **{title_name}**!")


@bot.tree.command(name="poll", description="Tạo thăm dò ý kiến nhanh (2 đến 4 lựa chọn)")
async def poll(
    interaction: discord.Interaction,
    cau_hoi: str,
    lua_chon_1: str,
    lua_chon_2: str,
    lua_chon_3: str | None = None,
    lua_chon_4: str | None = None,
):
    choices = [c.strip() for c in (lua_chon_1, lua_chon_2, lua_chon_3, lua_chon_4) if c and c.strip()]
    emojis = ["1️⃣", "2️⃣", "3️⃣", "4️⃣"]
    lines = [f"{emojis[i]} {opt}" for i, opt in enumerate(choices)]
    embed = discord.Embed(
        title=f"📊 THĂM DÒ: {cau_hoi.strip()[:180]}",
        description="\n".join(lines),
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

    async def _worker():
        await asyncio.sleep(phut * 60)
        try:
            await interaction.user.send(f"⏰ **NHẮC NHỞ**: {clean_msg}")
        except discord.HTTPException:
            if isinstance(interaction.channel, discord.TextChannel):
                try:
                    await interaction.channel.send(f"⏰ {interaction.user.mention}, tới giờ rồi: **{clean_msg}**")
                except discord.HTTPException:
                    pass

    asyncio.create_task(_worker())


@bot.tree.command(name="gopy", description="Gửi góp ý cho server tới kênh quản trị")
async def gopy(interaction: discord.Interaction, noi_dung: str):
    if not interaction.guild:
        return
    cfg = await get_server_config(interaction.guild.id)
    target_id = cfg["log_channel"] or cfg["app_channel"]
    ch = interaction.guild.get_channel(target_id) if target_id else None
    if not isinstance(ch, discord.TextChannel):
        await interaction.response.send_message("Server chưa cài kênh nhận góp ý/log.", ephemeral=True)
        return
    embed = discord.Embed(
        title="GÓP Ý TỪ THÀNH VIÊN",
        description=noi_dung.strip()[:1000],
        color=discord.Color.teal(),
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    embed.set_author(name=f"{interaction.user} ({interaction.user.id})", icon_url=interaction.user.display_avatar.url)
    await ch.send(embed=embed)
    await interaction.response.send_message("Đã gửi góp ý của bạn tới Ban Quản Trị!", ephemeral=True)


@bot.tree.command(name="baocao", description="Báo cáo vi phạm riêng tư tới Ban Quản Trị")
async def baocao(interaction: discord.Interaction, doi_tuong: str, ly_do: str):
    if not interaction.guild:
        return
    cfg = await get_server_config(interaction.guild.id)
    target_id = cfg["log_channel"] or cfg["app_channel"]
    ch = interaction.guild.get_channel(target_id) if target_id else None
    if not isinstance(ch, discord.TextChannel):
        await interaction.response.send_message("Server chưa cài kênh nhận báo cáo/log.", ephemeral=True)
        return
    embed = discord.Embed(
        title="BÁO CÁO VI PHẠM",
        color=discord.Color.red(),
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    embed.add_field(name="Người báo cáo", value=f"{interaction.user.mention} (`{interaction.user.id}`)", inline=False)
    embed.add_field(name="Đối tượng / Kênh", value=doi_tuong[:200], inline=False)
    embed.add_field(name="Chi tiết", value=ly_do[:800], inline=False)
    await ch.send(embed=embed)
    await interaction.response.send_message("Đã gửi báo cáo kín tới Ban Quản Trị.", ephemeral=True)


@bot.tree.command(name="afk", description="Bật trạng thái AFK / Treo máy")
async def afk(interaction: discord.Interaction, ly_do: str = "Đang treo máy"):
    u = await get_user(interaction.user.id)
    clean_reason = ly_do.strip()[:120] or "Đang treo máy"
    await update_user(interaction.user.id, u["xu"], u["warns"], u["xp"], u["level"], u["title"], clean_reason)
    await interaction.response.send_message(f"💤 Đã bật AFK cho {interaction.user.mention}: `{clean_reason}`")


@bot.tree.command(name="giveaway", description="Tạo Giveaway nhanh với nút bấm tham gia và bốc thăm")
async def giveaway(interaction: discord.Interaction, phan_thuong: str, mo_ta: str = "Bấm nút bên dưới để tham gia!"):
    embed = discord.Embed(
        title=f"🎁 GIVEAWAY: {phan_thuong.strip()[:120]}",
        description=mo_ta.strip()[:800],
        color=discord.Color.gold(),
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    embed.set_footer(text=f"Tổ chức bởi {interaction.user.display_name}")
    await interaction.response.send_message(embed=embed, view=GiveawayView(phan_thuong.strip()[:120], interaction.user.id))


# --- 16. LỆNH CHỈ ADMIN: KÊNH XÁC THỰC, TICKET, ROLE & CHỐNG LINK/SPAM ---
@bot.tree.command(name="createverifychannel", description="[Admin] Tạo kênh riêng có xác thực con người (Captcha) trước khi cấp Role")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def createverifychannel(
    interaction: discord.Interaction,
    role: discord.Role,
    ten_kenh: str = "xac-thuc-con-nguoi",
    category: discord.CategoryChannel | None = None,
):
    guild = interaction.guild
    if not guild:
        return
    await interaction.response.defer(ephemeral=True)
    await update_config(guild.id, "verify_role", role.id)

    slug = "-".join(ten_kenh.strip().lower().split())[:40] or "xac-thuc-con-nguoi"
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=True, send_messages=False, read_message_history=True),
        role: discord.PermissionOverwrite(view_channel=False, send_messages=False, read_message_history=False),
    }
    try:
        ch = await guild.create_text_channel(name=slug, category=category, overwrites=overwrites, reason="Tạo kênh xác thực con người")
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


@bot.tree.command(name="createticketchannel", description="[Admin] Tạo kênh mới + nút Ticket + chọn Role hỗ trợ ngay")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def createticketchannel(
    interaction: discord.Interaction,
    ten_kenh: str = "gui-ticket",
    category: discord.CategoryChannel | None = None,
    role_1: discord.Role | None = None,
    role_2: discord.Role | None = None,
    role_3: discord.Role | None = None,
):
    guild = interaction.guild
    if not guild:
        return
    await interaction.response.defer(ephemeral=True)

    chosen_roles = [r for r in (role_1, role_2, role_3) if r is not None]
    if chosen_roles:
        rids = [r.id for r in chosen_roles]
        await update_config(guild.id, "ticket_roles", _serialize_id_list(rids))
    if category:
        await update_config(guild.id, "ticket_category", category.id)

    slug = "-".join(ten_kenh.strip().lower().split())[:40] or "gui-ticket"
    try:
        ch = await guild.create_text_channel(name=slug, category=category, reason="Tạo kênh Ticket 1-click")
    except discord.HTTPException as e:
        await interaction.followup.send(f"Không thể tạo kênh mới: `{e}`", ephemeral=True)
        return

    role_text = ", ".join(r.mention for r in chosen_roles) if chosen_roles else "Mặc định Admin/Quản lý"
    embed = discord.Embed(
        title="🎫 TRUNG TÂM GỬI TICKET HỖ TRỢ",
        description=(
            "Bấm nút **Tạo Ticket Hỗ Trợ** bên dưới để mở phòng chat riêng.\n"
            f"**Role có quyền vào xử lý Ticket:** {role_text}"
        ),
        color=discord.Color.teal(),
    )
    await ch.send(embed=embed, view=TicketOpenView())
    await interaction.followup.send(f"Đã tạo kênh {ch.mention} kèm nút Ticket! (Role hỗ trợ: {role_text})", ephemeral=True)


@bot.tree.command(name="ticketadd", description="[Admin] Thêm 1 thành viên vào phòng Ticket hiện tại")
@app_commands.default_permissions(manage_channels=True)
@app_commands.checks.has_permissions(manage_channels=True)
async def ticketadd(interaction: discord.Interaction, member: discord.Member):
    if not isinstance(interaction.channel, discord.TextChannel):
        return
    await interaction.channel.set_permissions(member, view_channel=True, send_messages=True, read_message_history=True)
    await interaction.response.send_message(f"Đã thêm {member.mention} vào phòng ticket này.")


@bot.tree.command(name="ticketremove", description="[Admin] Gỡ 1 thành viên khỏi phòng Ticket hiện tại")
@app_commands.default_permissions(manage_channels=True)
@app_commands.checks.has_permissions(manage_channels=True)
async def ticketremove(interaction: discord.Interaction, member: discord.Member):
    if not isinstance(interaction.channel, discord.TextChannel):
        return
    await interaction.channel.set_permissions(member, overwrite=None)
    await interaction.response.send_message(f"Đã gỡ {member.mention} khỏi phòng ticket này.")


@bot.tree.command(name="setticketroles", description="[Admin] Đặt danh sách Role (1-4 role) được vào phòng Ticket riêng")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def setticketroles(
    interaction: discord.Interaction,
    role_1: discord.Role,
    role_2: discord.Role | None = None,
    role_3: discord.Role | None = None,
    role_4: discord.Role | None = None,
):
    if not interaction.guild:
        return
    roles = [r for r in (role_1, role_2, role_3, role_4) if r is not None]
    rids = []
    for r in roles:
        if r.id not in rids:
            rids.append(r.id)
    await update_config(interaction.guild.id, "ticket_roles", _serialize_id_list(rids))
    await interaction.response.send_message(
        f"Đã đặt danh sách Role xử lý Ticket: **{', '.join(r.name for r in roles)}**.",
        ephemeral=True,
    )


@bot.tree.command(name="addticketrole", description="[Admin] Thêm 1 Role vào danh sách được vào phòng Ticket")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def addticketrole(interaction: discord.Interaction, role: discord.Role):
    if not interaction.guild:
        return
    cfg = await get_server_config(interaction.guild.id)
    rids = cfg["ticket_roles"]
    if role.id not in rids:
        rids.append(role.id)
        await update_config(interaction.guild.id, "ticket_roles", _serialize_id_list(rids))
    await interaction.response.send_message(f"Đã thêm role **{role.name}** vào danh sách xử lý Ticket.", ephemeral=True)


@bot.tree.command(name="removeticketrole", description="[Admin] Xóa 1 Role khỏi danh sách được vào phòng Ticket")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def removeticketrole(interaction: discord.Interaction, role: discord.Role):
    if not interaction.guild:
        return
    cfg = await get_server_config(interaction.guild.id)
    rids = [x for x in cfg["ticket_roles"] if x != role.id]
    await update_config(interaction.guild.id, "ticket_roles", _serialize_id_list(rids))
    await interaction.response.send_message(f"Đã gỡ role **{role.name}** khỏi danh sách xử lý Ticket.", ephemeral=True)


@bot.tree.command(name="addselfrole", description="[Admin] Thêm Role vào danh sách thành viên tự lấy")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def addselfrole(interaction: discord.Interaction, role: discord.Role):
    if not interaction.guild:
        return
    cfg = await get_server_config(interaction.guild.id)
    rids = cfg["self_roles"]
    if role.id not in rids:
        rids.append(role.id)
        await update_config(interaction.guild.id, "self_roles", _serialize_id_list(rids))
    await interaction.response.send_message(f"Đã thêm role **{role.name}** vào danh sách tự chọn.", ephemeral=True)


@bot.tree.command(name="removeselfrole", description="[Admin] Gỡ Role khỏi danh sách thành viên tự lấy")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def removeselfrole(interaction: discord.Interaction, role: discord.Role):
    if not interaction.guild:
        return
    cfg = await get_server_config(interaction.guild.id)
    rids = [x for x in cfg["self_roles"] if x != role.id]
    await update_config(interaction.guild.id, "self_roles", _serialize_id_list(rids))
    await interaction.response.send_message(f"Đã gỡ role **{role.name}** khỏi danh sách tự chọn.", ephemeral=True)


@bot.tree.command(name="createrolechannel", description="[Admin] Tạo kênh riêng có menu cho thành viên tự lấy role mình muốn")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def createrolechannel(
    interaction: discord.Interaction,
    ten_kenh: str = "nhan-role",
    category: discord.CategoryChannel | None = None,
    role_1: discord.Role | None = None,
    role_2: discord.Role | None = None,
    role_3: discord.Role | None = None,
    role_4: discord.Role | None = None,
):
    guild = interaction.guild
    if not guild:
        return
    await interaction.response.defer(ephemeral=True)

    cfg = await get_server_config(guild.id)
    rids = list(cfg["self_roles"])
    for r in (role_1, role_2, role_3, role_4):
        if r and r.id not in rids:
            rids.append(r.id)
    await update_config(guild.id, "self_roles", _serialize_id_list(rids))

    slug = "-".join(ten_kenh.strip().lower().split())[:40] or "nhan-role"
    try:
        ch = await guild.create_text_channel(name=slug, category=category, reason="Tạo kênh lấy Role tự chọn")
    except discord.HTTPException as e:
        await interaction.followup.send(f"Không thể tạo kênh: `{e}`", ephemeral=True)
        return

    role_mentions = [f"<@&{rid}>" for rid in rids if guild.get_role(rid)]
    embed = discord.Embed(
        title="🎭 CHỌN ROLE TỰ ĐỘNG",
        description=(
            "Bấm vào menu bên dưới để tự lấy hoặc gỡ role anh em thích:\n"
            + ("\n".join(f"• {m}" for m in role_mentions) if role_mentions else "Chưa có role nào.")
        ),
        color=discord.Color.blurple(),
    )
    await ch.send(embed=embed, view=SelfRoleView(rids, guild))
    await interaction.followup.send(f"Đã tạo kênh lấy role {ch.mention}!", ephemeral=True)


@bot.tree.command(name="addrole", description="[Admin] Cấp 1 Role cho thành viên")
@app_commands.default_permissions(manage_roles=True)
@app_commands.checks.has_permissions(manage_roles=True)
async def addrole(interaction: discord.Interaction, member: discord.Member, role: discord.Role):
    await member.add_roles(role, reason=f"Cấp role bởi {interaction.user}")
    await interaction.response.send_message(f"Đã cấp role **{role.name}** cho {member.mention}.")


@bot.tree.command(name="removerole", description="[Admin] Gỡ 1 Role khỏi thành viên")
@app_commands.default_permissions(manage_roles=True)
@app_commands.checks.has_permissions(manage_roles=True)
async def removerole(interaction: discord.Interaction, member: discord.Member, role: discord.Role):
    await member.remove_roles(role, reason=f"Gỡ role bởi {interaction.user}")
    await interaction.response.send_message(f"Đã gỡ role **{role.name}** khỏi {member.mention}.")


@bot.tree.command(name="roleall", description="[Admin] Cấp hoặc gỡ 1 Role hàng loạt cho toàn bộ thành viên")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
@app_commands.choices(
    hanh_dong=[
        app_commands.Choice(name="Cấp role cho tất cả member", value="add"),
        app_commands.Choice(name="Gỡ role khỏi tất cả member", value="remove"),
    ]
)
async def roleall(interaction: discord.Interaction, hanh_dong: app_commands.Choice[str], role: discord.Role):
    if not interaction.guild:
        return
    await interaction.response.defer(ephemeral=True)
    changed = 0
    for m in interaction.guild.members:
        if m.bot:
            continue
        try:
            if hanh_dong.value == "add" and role not in m.roles:
                await m.add_roles(role, reason="Roleall add")
                changed += 1
            elif hanh_dong.value == "remove" and role in m.roles:
                await m.remove_roles(role, reason="Roleall remove")
                changed += 1
        except discord.HTTPException:
            pass
    await interaction.followup.send(f"Hoàn tất! Đã cập nhật role **{role.name}** cho **{changed}** thành viên.", ephemeral=True)


@bot.tree.command(name="say", description="[Admin] Cho bot gửi tin nhắn thay vào kênh")
@app_commands.default_permissions(manage_messages=True)
@app_commands.checks.has_permissions(manage_messages=True)
async def say(interaction: discord.Interaction, noi_dung: str, channel: discord.TextChannel | None = None):
    target = channel or interaction.channel
    if not isinstance(target, discord.TextChannel):
        return
    await target.send(noi_dung[:1900])
    await interaction.response.send_message(f"Đã gửi tin nhắn vào {target.mention}.", ephemeral=True)


@bot.tree.command(name="purgeuser", description="[Admin] Xóa các tin nhắn gần đây của 1 thành viên trong kênh")
@app_commands.default_permissions(manage_messages=True)
@app_commands.checks.has_permissions(manage_messages=True)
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
    humans = (g.member_count or 0) - bots
    embed = discord.Embed(title=f"THỐNG KÊ THÀNH VIÊN — {g.name}", color=discord.Color.green())
    embed.add_field(name="Tổng cộng", value=str(g.member_count), inline=True)
    embed.add_field(name="Thành viên thật", value=str(max(0, humans)), inline=True)
    embed.add_field(name="Bot", value=str(bots), inline=True)
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="antilinkmode", description="[Admin] Chọn phạm vi chặn link: toàn server hoặc chỉ các kênh đã chọn")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
@app_commands.choices(
    che_do=[
        app_commands.Choice(name="Toàn server (trừ kênh cho phép gửi link)", value="all"),
        app_commands.Choice(name="Chỉ chặn ở danh sách kênh đã chọn", value="selected"),
    ]
)
async def antilinkmode(interaction: discord.Interaction, che_do: app_commands.Choice[str]):
    if not interaction.guild:
        return
    await update_config(interaction.guild.id, "antilink_mode", che_do.value)
    await interaction.response.send_message(f"Đã đổi chế độ Anti-Link sang: **{che_do.name}**.")


@bot.tree.command(name="addlinkchannel", description="[Admin] Thêm kênh vào danh sách bị chặn gửi link")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def addlinkchannel(interaction: discord.Interaction, channel: discord.TextChannel):
    if not interaction.guild:
        return
    cfg = await get_server_config(interaction.guild.id)
    ids = cfg["antilink_channels"]
    if channel.id not in ids:
        ids.append(channel.id)
        await update_config(interaction.guild.id, "antilink_channels", _serialize_id_list(ids))
    allow_ids = [x for x in cfg["allowlink_channels"] if x != channel.id]
    await update_config(interaction.guild.id, "allowlink_channels", _serialize_id_list(allow_ids))
    await interaction.response.send_message(f"Đã thêm {channel.mention} vào danh sách **kênh bị chặn link**.")


@bot.tree.command(name="removelinkchannel", description="[Admin] Gỡ kênh khỏi danh sách bị chặn gửi link")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def removelinkchannel(interaction: discord.Interaction, channel: discord.TextChannel):
    if not interaction.guild:
        return
    cfg = await get_server_config(interaction.guild.id)
    ids = [x for x in cfg["antilink_channels"] if x != channel.id]
    await update_config(interaction.guild.id, "antilink_channels", _serialize_id_list(ids))
    await interaction.response.send_message(f"Đã gỡ {channel.mention} khỏi danh sách kênh bị chặn link.")


@bot.tree.command(name="allowlink", description="[Admin] Cho phép gửi link/script tự do tại 1 kênh (miễn trừ Anti-Link)")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def allowlink(interaction: discord.Interaction, channel: discord.TextChannel):
    if not interaction.guild:
        return
    cfg = await get_server_config(interaction.guild.id)
    allow_ids = cfg["allowlink_channels"]
    if channel.id not in allow_ids:
        allow_ids.append(channel.id)
        await update_config(interaction.guild.id, "allowlink_channels", _serialize_id_list(allow_ids))
    block_ids = [x for x in cfg["antilink_channels"] if x != channel.id]
    await update_config(interaction.guild.id, "antilink_channels", _serialize_id_list(block_ids))
    await interaction.response.send_message(f"Đã **cho phép gửi link & script tự do** tại {channel.mention}!")


@bot.tree.command(name="disallowlink", description="[Admin] Tắt miễn trừ gửi link tại 1 kênh")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def disallowlink(interaction: discord.Interaction, channel: discord.TextChannel):
    if not interaction.guild:
        return
    cfg = await get_server_config(interaction.guild.id)
    allow_ids = [x for x in cfg["allowlink_channels"] if x != channel.id]
    await update_config(interaction.guild.id, "allowlink_channels", _serialize_id_list(allow_ids))
    await interaction.response.send_message(f"Đã tắt miễn trừ gửi link tại {channel.mention}.")


@bot.tree.command(name="antispammode", description="[Admin] Chọn phạm vi chống spam: toàn server hoặc chỉ các kênh đã chọn")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
@app_commands.choices(
    che_do=[
        app_commands.Choice(name="Toàn server (trừ kênh cho phép chat nhanh)", value="all"),
        app_commands.Choice(name="Chỉ chống spam ở danh sách kênh đã chọn", value="selected"),
    ]
)
async def antispammode(interaction: discord.Interaction, che_do: app_commands.Choice[str]):
    if not interaction.guild:
        return
    await update_config(interaction.guild.id, "antispam_mode", che_do.value)
    await interaction.response.send_message(f"Đã đổi chế độ Anti-Spam sang: **{che_do.name}**.")


@bot.tree.command(name="addspamchannel", description="[Admin] Thêm kênh vào danh sách bị chống spam nhanh")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def addspamchannel(interaction: discord.Interaction, channel: discord.TextChannel):
    if not interaction.guild:
        return
    cfg = await get_server_config(interaction.guild.id)
    ids = cfg["antispam_channels"]
    if channel.id not in ids:
        ids.append(channel.id)
        await update_config(interaction.guild.id, "antispam_channels", _serialize_id_list(ids))
    allow_ids = [x for x in cfg["allowspam_channels"] if x != channel.id]
    await update_config(interaction.guild.id, "allowspam_channels", _serialize_id_list(allow_ids))
    await interaction.response.send_message(f"Đã thêm {channel.mention} vào danh sách **kênh chống spam**.")


@bot.tree.command(name="removespamchannel", description="[Admin] Gỡ kênh khỏi danh sách bị chống spam nhanh")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def removespamchannel(interaction: discord.Interaction, channel: discord.TextChannel):
    if not interaction.guild:
        return
    cfg = await get_server_config(interaction.guild.id)
    ids = [x for x in cfg["antispam_channels"] if x != channel.id]
    await update_config(interaction.guild.id, "antispam_channels", _serialize_id_list(ids))
    await interaction.response.send_message(f"Đã gỡ {channel.mention} khỏi danh sách kênh chống spam.")


@bot.tree.command(name="allowspam", description="[Admin] Cho phép nhắn nhanh tại 1 kênh (miễn trừ Anti-Spam)")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def allowspam(interaction: discord.Interaction, channel: discord.TextChannel):
    if not interaction.guild:
        return
    cfg = await get_server_config(interaction.guild.id)
    allow_ids = cfg["allowspam_channels"]
    if channel.id not in allow_ids:
        allow_ids.append(channel.id)
        await update_config(interaction.guild.id, "allowspam_channels", _serialize_id_list(allow_ids))
    block_ids = [x for x in cfg["antispam_channels"] if x != channel.id]
    await update_config(interaction.guild.id, "antispam_channels", _serialize_id_list(block_ids))
    await interaction.response.send_message(f"Đã **miễn trừ Anti-Spam** cho kênh {channel.mention}!")


@bot.tree.command(name="disallowspam", description="[Admin] Tắt miễn trừ Anti-Spam tại 1 kênh")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def disallowspam(interaction: discord.Interaction, channel: discord.TextChannel):
    if not interaction.guild:
        return
    cfg = await get_server_config(interaction.guild.id)
    allow_ids = [x for x in cfg["allowspam_channels"] if x != channel.id]
    await update_config(interaction.guild.id, "allowspam_channels", _serialize_id_list(allow_ids))
    await interaction.response.send_message(f"Đã tắt miễn trừ Anti-Spam tại {channel.mention}.")


# --- 17. LỆNH QUẢN TRỊ KHÁC ---
@bot.tree.command(name="serverconfig", description="[Admin] Xem toàn bộ cấu hình hiện tại của Server")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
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


@bot.tree.command(name="verifypanel", description="[Admin] Đăng bảng Nội Quy & nút Xác Minh Con Người nhận Role")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def verifypanel(interaction: discord.Interaction, role: discord.Role, noi_quy: str = "1. Tôn trọng mọi người.\n2. Không spam, không gửi link độc hại.\n3. Tuân thủ hướng dẫn của Admin/Staff."):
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


@bot.tree.command(name="settempvoice", description="[Admin] Chọn kênh Voice làm trạm tạo phòng thoại riêng tự động")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def settempvoice(interaction: discord.Interaction, channel: discord.VoiceChannel):
    if not interaction.guild:
        return
    await update_config(interaction.guild.id, "temp_voice_channel", channel.id)
    await interaction.response.send_message(f"Đã đặt {channel.mention} làm trạm tạo phòng thoại/treo room riêng tự động.")


@bot.tree.command(name="setappchannel", description="[Admin] Đặt kênh nhận đơn tuyển Admin / Staff")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def setappchannel(interaction: discord.Interaction, channel: discord.TextChannel):
    if not interaction.guild:
        return
    await update_config(interaction.guild.id, "app_channel", channel.id)
    await interaction.response.send_message(f"Đã đặt {channel.mention} làm kênh nhận đơn tuyển Admin/Staff.")


@bot.tree.command(name="setstaffrole", description="[Admin] Đặt Role tự động cấp khi duyệt đơn Admin/Staff")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def setstaffrole(interaction: discord.Interaction, role: discord.Role):
    if not interaction.guild:
        return
    await update_config(interaction.guild.id, "staff_role", role.id)
    await interaction.response.send_message(f"Khi duyệt đơn thành công, bot sẽ tự cấp role **{role.name}**.")


@bot.tree.command(name="botstatus", description="[Admin] Kiểm tra trạng thái hoạt động, uptime & DB của Bot")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def botstatus(interaction: discord.Interaction):
    now = datetime.datetime.now(datetime.timezone.utc)
    delta = now - bot.start_time
    hours, rem = divmod(int(delta.total_seconds()), 3600)
    minutes, seconds = divmod(rem, 60)
    latency_ms = round(bot.latency * 1000)
    db_size = os.path.getsize(DB_FILE) if os.path.exists(DB_FILE) else 0
    embed = discord.Embed(title="TRẠNG THÁI BOT V15", color=discord.Color.green())
    embed.add_field(name="Ping WebSocket", value=f"{latency_ms} ms", inline=True)
    embed.add_field(name="Uptime", value=f"{hours}h {minutes}m {seconds}s", inline=True)
    embed.add_field(name="Python", value=sys.version.split()[0], inline=True)
    embed.add_field(name="Số Server", value=str(len(bot.guilds)), inline=True)
    embed.add_field(name="Kích thước DB", value=f"{db_size:,} bytes", inline=True)
    embed.add_field(name="Đường dẫn DB", value=f"`{DB_FILE}`", inline=False)
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="settrapchannel", description="[Admin] Đặt kênh bẫy: ai nhắn vào bị BAN ngay")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def settrapchannel(interaction: discord.Interaction, channel: discord.TextChannel):
    if not interaction.guild:
        return
    await update_config(interaction.guild.id, "trap_channel", channel.id)
    await interaction.response.send_message(f"Đã bật **Kênh bẫy** tại {channel.mention}. Vi phạm sẽ bị **BAN** ngay lập tức.")


@bot.tree.command(name="cleartrapchannel", description="[Admin] Tắt kênh bẫy hiện tại")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def cleartrapchannel(interaction: discord.Interaction):
    if not interaction.guild:
        return
    await update_config(interaction.guild.id, "trap_channel", None)
    await interaction.response.send_message("Đã tắt kênh bẫy.")


@bot.tree.command(name="setlogchannel", description="[Admin] Đặt kênh ghi nhật ký (Mod, Anti-Nuke, Tin nhắn)")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def setlogchannel(interaction: discord.Interaction, channel: discord.TextChannel):
    if not interaction.guild:
        return
    await update_config(interaction.guild.id, "log_channel", channel.id)
    await interaction.response.send_message(f"Đã đặt {channel.mention} làm kênh log.")


@bot.tree.command(name="setwelcome", description="[Admin] Đặt kênh chào mừng thành viên")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def setwelcome(interaction: discord.Interaction, channel: discord.TextChannel):
    if not interaction.guild:
        return
    await update_config(interaction.guild.id, "welcome_channel", channel.id)
    await interaction.response.send_message(f"Đã đặt {channel.mention} làm kênh chào mừng.")


@bot.tree.command(name="setgoodbye", description="[Admin] Đặt kênh thông báo rời server")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def setgoodbye(interaction: discord.Interaction, channel: discord.TextChannel):
    if not interaction.guild:
        return
    await update_config(interaction.guild.id, "goodbye_channel", channel.id)
    await interaction.response.send_message(f"Đã đặt {channel.mention} làm kênh tiễn biệt.")


@bot.tree.command(name="setautorole", description="[Admin] Tự động cấp role cho thành viên mới")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def setautorole(interaction: discord.Interaction, role: discord.Role):
    if not interaction.guild:
        return
    await update_config(interaction.guild.id, "auto_role", role.id)
    await interaction.response.send_message(f"Thành viên mới sẽ tự nhận role **{role.name}**.")


@bot.tree.command(name="badwords", description="[Admin] Xem danh sách các từ cấm hiện tại của Server")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def badwords(interaction: discord.Interaction):
    if not interaction.guild:
        return
    cfg = await get_server_config(interaction.guild.id)
    words = cfg["badwords"]
    if not words:
        await interaction.response.send_message("Server hiện chưa có từ cấm nào.", ephemeral=True)
        return
    formatted = ", ".join(f"`{w}`" for w in words)
    await interaction.response.send_message(f"🚫 **Danh sách từ bị chặn ({len(words)} từ):**\n{formatted}", ephemeral=True)


@bot.tree.command(name="badword", description="[Admin] Thêm từ cấm")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def badword(interaction: discord.Interaction, tu_cam: str):
    if not interaction.guild:
        return
    cfg = await get_server_config(interaction.guild.id)
    words = cfg["badwords"]
    w = tu_cam.strip().lower()
    if w and w not in words:
        words.append(w)
        await update_config(interaction.guild.id, "badwords", ",".join(words))
    await interaction.response.send_message(f"Đã thêm từ cấm `{w}`.")


@bot.tree.command(name="removebadword", description="[Admin] Xóa một từ cấm")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def removebadword(interaction: discord.Interaction, tu_cam: str):
    if not interaction.guild:
        return
    cfg = await get_server_config(interaction.guild.id)
    w = tu_cam.strip().lower()
    words = [x for x in cfg["badwords"] if x != w]
    await update_config(interaction.guild.id, "badwords", ",".join(words))
    await interaction.response.send_message(f"Đã xóa từ cấm `{w}`.")


@bot.tree.command(name="togglelink", description="[Admin] Bật/Tắt chống link (1: Bật, 0: Tắt)")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def togglelink(interaction: discord.Interaction, trang_thai: int):
    if not interaction.guild:
        return
    if trang_thai not in (0, 1):
        await interaction.response.send_message("Chỉ chọn `1` hoặc `0`!", ephemeral=True)
        return
    await update_config(interaction.guild.id, "antilink", trang_thai)
    await interaction.response.send_message(f"Đã **{'BẬT' if trang_thai == 1 else 'TẮT'}** chống link.")


@bot.tree.command(name="toggleantispam", description="[Admin] Bật/Tắt chống spam nhanh (1: Bật, 0: Tắt)")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def toggleantispam(interaction: discord.Interaction, trang_thai: int):
    if not interaction.guild:
        return
    if trang_thai not in (0, 1):
        await interaction.response.send_message("Chỉ chọn `1` hoặc `0`!", ephemeral=True)
        return
    await update_config(interaction.guild.id, "antispam", trang_thai)
    await interaction.response.send_message(f"Đã **{'BẬT' if trang_thai == 1 else 'TẮT'}** chống spam nhanh.")


@bot.tree.command(name="toggleantinuke", description="[Admin] Bật/Tắt Anti-Nuke tự gỡ role nguy hiểm (1: Bật, 0: Tắt)")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def toggleantinuke(interaction: discord.Interaction, trang_thai: int):
    if not interaction.guild:
        return
    if trang_thai not in (0, 1):
        await interaction.response.send_message("Chỉ chọn `1` hoặc `0`!", ephemeral=True)
        return
    await update_config(interaction.guild.id, "antinuke", trang_thai)
    await interaction.response.send_message(f"Đã **{'BẬT' if trang_thai == 1 else 'TẮT'}** Anti-Nuke.")


@bot.tree.command(name="announce", description="[Admin] Gửi thông báo Embed vào kênh chỉ định")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def announce(interaction: discord.Interaction, channel: discord.TextChannel, tieu_de: str, noi_dung: str):
    guild_name = interaction.guild.name if interaction.guild else "Server"
    embed = discord.Embed(
        title=tieu_de,
        description=noi_dung,
        color=discord.Color.gold(),
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    embed.set_footer(text=f"Thông báo từ {guild_name}")
    await channel.send(embed=embed)
    await interaction.response.send_message(f"Đã gửi thông báo tới {channel.mention}.", ephemeral=True)


@bot.tree.command(name="ticketpanel", description="[Admin] Gửi bảng nút bấm tạo Ticket hỗ trợ")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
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


@bot.tree.command(name="setxu", description="[Admin] Cộng/Trừ/Đặt Xu cho thành viên")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
@app_commands.choices(
    hanh_dong=[
        app_commands.Choice(name="Cộng thêm Xu", value="add"),
        app_commands.Choice(name="Trừ bớt Xu", value="sub"),
        app_commands.Choice(name="Đặt bằng số Xu", value="set"),
    ]
)
async def setxu(interaction: discord.Interaction, member: discord.Member, hanh_dong: app_commands.Choice[str], so_xu: int):
    if so_xu < 0:
        await interaction.response.send_message("Số xu không được âm!", ephemeral=True)
        return
    u = await get_user(member.id)
    if hanh_dong.value == "add":
        u["xu"] += so_xu
    elif hanh_dong.value == "sub":
        u["xu"] = max(0, u["xu"] - so_xu)
    else:
        u["xu"] = so_xu
    await update_user(member.id, u["xu"], u["warns"], u["xp"], u["level"], u["title"], u["afk_reason"])
    await interaction.response.send_message(f"Ví của {member.mention}: **{u['xu']:,} Xu**.")


@bot.tree.command(name="settitle", description="[Admin] Đặt danh hiệu cho thành viên")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def settitle(interaction: discord.Interaction, member: discord.Member, danh_hieu: str):
    clean_title = danh_hieu.strip()[:40] or "Thành Viên"
    u = await get_user(member.id)
    await update_user(member.id, u["xu"], u["warns"], u["xp"], u["level"], clean_title, u["afk_reason"])
    await interaction.response.send_message(f"Đã đặt danh hiệu **{clean_title}** cho {member.mention}.")


@bot.tree.command(name="resetwarns", description="[Admin] Xóa toàn bộ cảnh cáo của thành viên")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def resetwarns(interaction: discord.Interaction, member: discord.Member):
    u = await get_user(member.id)
    await update_user(member.id, u["xu"], 0, u["xp"], u["level"], u["title"], u["afk_reason"])
    await interaction.response.send_message(f"Đã xóa cảnh cáo cho {member.mention}.")


@bot.tree.command(name="sync", description="[Admin] Đồng bộ lại toàn bộ Slash Commands")
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def sync_cmd(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    synced = await bot.tree.sync()
    await interaction.followup.send(f"Đã đồng bộ **{len(synced)}** lệnh.", ephemeral=True)


# --- 18. MODERATION & QUẢN LÝ KÊNH ---
@bot.tree.command(name="warns", description="Xem số lần cảnh cáo của thành viên")
async def warns(interaction: discord.Interaction, member: discord.Member | None = None):
    target = member or interaction.user
    u = await get_user(target.id)
    await interaction.response.send_message(f"⚠️ {target.mention} hiện có **{u['warns']}/3** cảnh cáo.")


@bot.tree.command(name="warn", description="Cảnh cáo thành viên")
@app_commands.checks.has_permissions(kick_members=True)
async def warn(interaction: discord.Interaction, member: discord.Member, ly_do: str):
    u = await get_user(member.id)
    u["warns"] += 1
    await update_user(member.id, u["xu"], u["warns"], u["xp"], u["level"], u["title"], u["afk_reason"])
    await interaction.response.send_message(f"{member.mention} bị cảnh cáo (**{u['warns']}/3**). Lý do: {ly_do}")
    if u["warns"] >= 3:
        await member.kick(reason="Đạt 3/3 cảnh cáo")
        if interaction.channel and isinstance(interaction.channel, discord.TextChannel):
            await interaction.channel.send(f"Đã kick {member.mention} vì đạt 3/3 cảnh cáo.")


@bot.tree.command(name="mute", description="Timeout thành viên theo số phút")
@app_commands.checks.has_permissions(moderate_members=True)
async def mute(interaction: discord.Interaction, member: discord.Member, phut: int, ly_do: str):
    if phut <= 0 or phut > 40320:
        await interaction.response.send_message("Số phút phải từ 1 đến 40320.", ephemeral=True)
        return
    await member.timeout(datetime.timedelta(minutes=phut), reason=ly_do)
    await interaction.response.send_message(f"Đã timeout {member.mention} `{phut}` phút. Lý do: {ly_do}")


@bot.tree.command(name="unmute", description="Gỡ timeout cho thành viên")
@app_commands.checks.has_permissions(moderate_members=True)
async def unmute(interaction: discord.Interaction, member: discord.Member):
    await member.timeout(None)
    await interaction.response.send_message(f"Đã gỡ timeout cho {member.mention}.")


@bot.tree.command(name="kick", description="Kick thành viên")
@app_commands.checks.has_permissions(kick_members=True)
async def kick(interaction: discord.Interaction, member: discord.Member, ly_do: str):
    await member.kick(reason=ly_do)
    await interaction.response.send_message(f"Đã kick {member.mention}. Lý do: {ly_do}")


@bot.tree.command(name="ban", description="Ban vĩnh viễn thành viên")
@app_commands.checks.has_permissions(ban_members=True)
async def ban(interaction: discord.Interaction, member: discord.Member, ly_do: str):
    await member.ban(reason=ly_do)
    await interaction.response.send_message(f"Đã ban {member.mention}. Lý do: {ly_do}")


@bot.tree.command(name="unban", description="Gỡ ban bằng User ID")
@app_commands.checks.has_permissions(ban_members=True)
async def unban(interaction: discord.Interaction, user_id: str, ly_do: str = "Gỡ ban bởi quản trị viên"):
    if not interaction.guild:
        return
    try:
        uid = int(user_id.strip())
    except ValueError:
        await interaction.response.send_message("User ID không hợp lệ!", ephemeral=True)
        return
    await interaction.guild.unban(discord.Object(id=uid), reason=ly_do)
    await interaction.response.send_message(f"Đã gỡ ban cho User ID `{uid}`.")


@bot.tree.command(name="nick", description="Đổi biệt danh (nickname) cho thành viên")
@app_commands.checks.has_permissions(manage_nicknames=True)
async def nick(interaction: discord.Interaction, member: discord.Member, biet_danh: str | None = None):
    await member.edit(nick=biet_danh)
    if biet_danh:
        await interaction.response.send_message(f"Đã đổi biệt danh của {member.mention} thành **{biet_danh}**.")
    else:
        await interaction.response.send_message(f"Đã xóa biệt danh của {member.mention}.")


@bot.tree.command(name="clean", description="Xóa nhanh 1-100 tin nhắn")
@app_commands.checks.has_permissions(manage_messages=True)
async def clean(interaction: discord.Interaction, so_luong: int):
    if not interaction.channel or not isinstance(interaction.channel, discord.TextChannel):
        return
    if so_luong <= 0 or so_luong > 100:
        await interaction.response.send_message("Số lượng phải từ 1 đến 100.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    deleted = await interaction.channel.purge(limit=so_luong)
    await interaction.followup.send(f"Đã xóa {len(deleted)} tin nhắn.", ephemeral=True)


@bot.tree.command(name="lock", description="Khóa kênh hiện tại (chặn @everyone gửi tin)")
@app_commands.checks.has_permissions(manage_channels=True)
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


@bot.tree.command(name="unlock", description="Mở khóa kênh hiện tại")
@app_commands.checks.has_permissions(manage_channels=True)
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


@bot.tree.command(name="slowmode", description="Đặt slowmode (0-21600 giây) cho kênh")
@app_commands.checks.has_permissions(manage_channels=True)
async def slowmode(interaction: discord.Interaction, giay: int, channel: discord.TextChannel | None = None):
    if giay < 0 or giay > 21600:
        await interaction.response.send_message("Slowmode phải từ 0 đến 21600 giây.", ephemeral=True)
        return
    target = channel or interaction.channel
    if not isinstance(target, discord.TextChannel):
        return
    await target.edit(slowmode_delay=giay)
    await interaction.response.send_message(f"Đã đặt slowmode `{giay}s` cho {target.mention}.")


# --- 19. TRA CỨU, XU, RANK & MINI-GAME ---
@bot.tree.command(name="serverinfo", description="Xem thông tin chi tiết server")
async def serverinfo(interaction: discord.Interaction):
    g = interaction.guild
    if not g:
        return
    embed = discord.Embed(title=f"THÔNG TIN SERVER: {g.name}", color=discord.Color.blurple())
    if g.icon:
        embed.set_thumbnail(url=g.icon.url)
    embed.add_field(name="Server ID", value=str(g.id), inline=True)
    embed.add_field(name="Chủ server", value=str(g.owner), inline=True)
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
    embed = discord.Embed(title="BẢNG ĐIỀU KHIỂN NHANH V15", description="Bấm nút bên dưới để thao tác.", color=discord.Color.gold())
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


@bot.tree.command(name="daily", description="Điểm danh nhận 2,000 Xu")
async def daily(interaction: discord.Interaction):
    u = await get_user(interaction.user.id)
    u["xu"] += 2000
    await update_user(interaction.user.id, u["xu"], u["warns"], u["xp"], u["level"], u["title"], u["afk_reason"])
    await interaction.response.send_message(f"Nhận thành công **2,000 Xu**! (Ví: {u['xu']:,} Xu)")


@bot.tree.command(name="pay", description="Chuyển Xu cho người khác")
async def pay(interaction: discord.Interaction, member: discord.Member, so_xu: int):
    if so_xu <= 0 or member.id == interaction.user.id:
        await interaction.response.send_message("Số xu hoặc người nhận không hợp lệ!", ephemeral=True)
        return
    sender = await get_user(interaction.user.id)
    if sender["xu"] < so_xu:
        await interaction.response.send_message("Không đủ Xu!", ephemeral=True)
        return
    receiver = await get_user(member.id)
    await update_user(interaction.user.id, sender["xu"] - so_xu, sender["warns"], sender["xp"], sender["level"], sender["title"], sender["afk_reason"])
    await update_user(member.id, receiver["xu"] + so_xu, receiver["warns"], receiver["xp"], receiver["level"], receiver["title"], receiver["afk_reason"])
    await interaction.response.send_message(f"Đã chuyển **{so_xu:,} Xu** cho {member.mention}.")


@bot.tree.command(name="loan", description="Vay nóng 500 Xu khi dưới 200 Xu")
async def loan(interaction: discord.Interaction):
    u = await get_user(interaction.user.id)
    if u["xu"] >= 200:
        await interaction.response.send_message("Chỉ vay nóng được khi dưới 200 Xu!", ephemeral=True)
        return
    u["xu"] += 500
    await update_user(interaction.user.id, u["xu"], u["warns"], u["xp"], u["level"], u["title"], u["afk_reason"])
    await interaction.response.send_message("Đã nhận **500 Xu** vay nóng!")


@bot.tree.command(name="taixiu", description="Chơi Tài Xỉu (tai / xiu)")
async def taixiu(interaction: discord.Interaction, cuoc: int, luachon: str):
    u = await get_user(interaction.user.id)
    if cuoc <= 0 or cuoc > u["xu"]:
        await interaction.response.send_message("Số cược không hợp lệ!", ephemeral=True)
        return
    luachon = luachon.lower()
    if luachon not in ("tai", "xiu"):
        await interaction.response.send_message("Chọn `tai` hoặc `xiu`!", ephemeral=True)
        return
    xuc_xac = [random.randint(1, 6) for _ in range(3)]
    tong = sum(xuc_xac)
    kq = "tai" if tong >= 11 else "xiu"
    if luachon == kq:
        u["xu"] += cuoc
        msg = f"Xúc xắc: {xuc_xac} (Tổng: {tong} - **{kq.upper()}**)\nThắng **+{cuoc:,} Xu**!"
    else:
        u["xu"] -= cuoc
        msg = f"Xúc xắc: {xuc_xac} (Tổng: {tong} - **{kq.upper()}**)\nThua **-{cuoc:,} Xu**."
    await update_user(interaction.user.id, u["xu"], u["warns"], u["xp"], u["level"], u["title"], u["afk_reason"])
    await interaction.response.send_message(msg)


@bot.tree.command(name="daga", description="Đá gà (do / xanh)")
async def daga(interaction: discord.Interaction, cuoc: int, phe: str):
    u = await get_user(interaction.user.id)
    if cuoc <= 0 or cuoc > u["xu"]:
        await interaction.response.send_message("Số cược không hợp lệ!", ephemeral=True)
        return
    phe = phe.lower()
    if phe not in ("do", "xanh"):
        await interaction.response.send_message("Chọn `do` hoặc `xanh`!", ephemeral=True)
        return
    win = random.choice(["do", "xanh"])
    if phe == win:
        u["xu"] += cuoc
        msg = f"Gà **{win.upper()}** thắng! Nhận **+{cuoc:,} Xu**."
    else:
        u["xu"] -= cuoc
        msg = f"Gà **{win.upper()}** thắng! Mất **-{cuoc:,} Xu**."
    await update_user(interaction.user.id, u["xu"], u["warns"], u["xp"], u["level"], u["title"], u["afk_reason"])
    await interaction.response.send_message(msg)


@bot.tree.command(name="baucua", description="Bầu cua tôm cá (bau, cua, tom, ca, ga, nai)")
async def baucua(interaction: discord.Interaction, cuoc: int, cua_dat: str):
    u = await get_user(interaction.user.id)
    if cuoc <= 0 or cuoc > u["xu"]:
        await interaction.response.send_message("Số cược không hợp lệ!", ephemeral=True)
        return
    dict_bc = {"bau": "Bầu", "cua": "Cua", "tom": "Tôm", "ca": "Cá", "ga": "Gà", "nai": "Nai"}
    cua_dat = cua_dat.lower()
    if cua_dat not in dict_bc:
        await interaction.response.send_message("Chọn: `bau`, `cua`, `tom`, `ca`, `ga`, `nai`!", ephemeral=True)
        return
    ket_qua = [random.choice(list(dict_bc.keys())) for _ in range(3)]
    count = ket_qua.count(cua_dat)
    if count > 0:
        thang = cuoc * count
        u["xu"] += thang
        msg = f"Kết quả: {', '.join(dict_bc[k] for k in ket_qua)}\nTrúng {count} ô, nhận **+{thang:,} Xu**!"
    else:
        u["xu"] -= cuoc
        msg = f"Kết quả: {', '.join(dict_bc[k] for k in ket_qua)}\nTrượt, mất **-{cuoc:,} Xu**."
    await update_user(interaction.user.id, u["xu"], u["warns"], u["xp"], u["level"], u["title"], u["afk_reason"])
    await interaction.response.send_message(msg)


@bot.tree.command(name="roulette", description="Roulette (đặt do, den hoặc số 0-36)")
async def roulette(interaction: discord.Interaction, cuoc: int, o_dat: str):
    u = await get_user(interaction.user.id)
    if cuoc <= 0 or cuoc > u["xu"]:
        await interaction.response.send_message("Số cược không hợp lệ!", ephemeral=True)
        return
    so_quay = random.randint(0, 36)
    mau = "do" if so_quay % 2 == 1 else "den"
    o_dat = o_dat.lower()
    thang = 0
    if o_dat in ("do", "den") and o_dat == mau:
        thang = cuoc
    elif o_dat.isdigit() and int(o_dat) == so_quay:
        thang = cuoc * 35
    if thang > 0:
        u["xu"] += thang
        msg = f"Ra số {so_quay} ({mau.upper()})! Thắng **+{thang:,} Xu**!"
    else:
        u["xu"] -= cuoc
        msg = f"Ra số {so_quay} ({mau.upper()})! Mất **-{cuoc:,} Xu**."
    await update_user(interaction.user.id, u["xu"], u["warns"], u["xp"], u["level"], u["title"], u["afk_reason"])
    await interaction.response.send_message(msg)


@bot.tree.command(name="blackjack", description="Xì dách 21 điểm")
async def blackjack(interaction: discord.Interaction, cuoc: int):
    u = await get_user(interaction.user.id)
    if cuoc <= 0 or cuoc > u["xu"]:
        await interaction.response.send_message("Số cược không hợp lệ!", ephemeral=True)
        return
    p_score = random.randint(15, 23)
    b_score = random.randint(16, 22)
    msg = f"Bạn: {p_score}đ | Nhà Cái: {b_score}đ\n"
    if p_score > 21:
        u["xu"] -= cuoc
        msg += f"Quắc! Mất **-{cuoc:,} Xu**."
    elif b_score > 21 or p_score > b_score:
        u["xu"] += cuoc
        msg += f"Thắng! Nhận **+{cuoc:,} Xu**."
    elif p_score < b_score:
        u["xu"] -= cuoc
        msg += f"Thua! Mất **-{cuoc:,} Xu**."
    else:
        msg += "Hòa tiền!"
    await update_user(interaction.user.id, u["xu"], u["warns"], u["xp"], u["level"], u["title"], u["afk_reason"])
    await interaction.response.send_message(msg)


@bot.tree.command(name="slots", description="Quay máy slots")
async def slots(interaction: discord.Interaction, cuoc: int):
    u = await get_user(interaction.user.id)
    if cuoc <= 0 or cuoc > u["xu"]:
        await interaction.response.send_message("Số cược không hợp lệ!", ephemeral=True)
        return
    fruits = ["🍒", "🍋", "🍊", "🔔", "⭐", "💎", "7️⃣"]
    roll = [random.choice(fruits) for _ in range(3)]
    msg = f"| {roll[0]} | {roll[1]} | {roll[2]} |\n"
    if roll[0] == roll[1] == roll[2]:
        thang = cuoc * 10
        u["xu"] += thang
        msg += f"JACKPOT! Nhận **+{thang:,} Xu**!"
    elif roll[0] == roll[1] or roll[1] == roll[2] or roll[0] == roll[2]:
        thang = cuoc * 2
        u["xu"] += thang
        msg += f"Trúng cặp! Nhận **+{thang:,} Xu**."
    else:
        u["xu"] -= cuoc
        msg += f"Trượt! Mất **-{cuoc:,} Xu**."
    await update_user(interaction.user.id, u["xu"], u["warns"], u["xp"], u["level"], u["title"], u["afk_reason"])
    await interaction.response.send_message(msg)


@bot.tree.command(name="coinflip", description="Tung đồng xu (ngua / sap)")
async def coinflip(interaction: discord.Interaction, cuoc: int, luachon: str):
    u = await get_user(interaction.user.id)
    if cuoc <= 0 or cuoc > u["xu"]:
        await interaction.response.send_message("Số cược không hợp lệ!", ephemeral=True)
        return
    luachon = luachon.lower()
    if luachon not in ("ngua", "sap"):
        await interaction.response.send_message("Chọn `ngua` hoặc `sap`!", ephemeral=True)
        return
    kq = random.choice(["ngua", "sap"])
    if luachon == kq:
        u["xu"] += cuoc
        msg = f"Ra **{kq.upper()}** -> Thắng **+{cuoc:,} Xu**."
    else:
        u["xu"] -= cuoc
        msg = f"Ra **{kq.upper()}** -> Thua **-{cuoc:,} Xu**."
    await update_user(interaction.user.id, u["xu"], u["warns"], u["xp"], u["level"], u["title"], u["afk_reason"])
    await interaction.response.send_message(msg)


@bot.tree.command(name="toprich", description="Top 5 nhiều Xu nhất")
async def toprich(interaction: discord.Interaction):
    async with db_lock:
        def _query():
            conn = _connect_db()
            cur = conn.cursor()
            cur.execute("SELECT user_id, xu, title FROM users ORDER BY xu DESC LIMIT 5")
            data = cur.fetchall()
            conn.close()
            return data
        rows = await asyncio.to_thread(_query)

    embed = discord.Embed(title="TOP 5 ĐẠI GIA XU", color=discord.Color.gold())
    for idx, (uid, xu, title) in enumerate(rows, 1):
        user = interaction.guild.get_member(uid) if interaction.guild else None
        name = user.display_name if user else f"User ID: {uid}"
        embed.add_field(name=f"#{idx}: {name} [{title}]", value=f"{xu:,} Xu", inline=False)
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="toplevel", description="Top 5 Level cao nhất")
async def toplevel(interaction: discord.Interaction):
    async with db_lock:
        def _query():
            conn = _connect_db()
            cur = conn.cursor()
            cur.execute("SELECT user_id, level, xp FROM users ORDER BY level DESC, xp DESC LIMIT 5")
            data = cur.fetchall()
            conn.close()
            return data
        rows = await asyncio.to_thread(_query)

    embed = discord.Embed(title="TOP 5 LEVEL", color=discord.Color.purple())
    for idx, (uid, lvl, xp) in enumerate(rows, 1):
        user = interaction.guild.get_member(uid) if interaction.guild else None
        name = user.display_name if user else f"User ID: {uid}"
        embed.add_field(name=f"#{idx}: {name}", value=f"Level {lvl} ({xp} XP)", inline=False)
    await interaction.response.send_message(embed=embed)


# --- KHỞI CHẠY ---
if __name__ == "__main__":
    flask_thread = threading.Thread(target=run_flask, daemon=True)
    flask_thread.start()

    TOKEN = os.getenv("DISCORD_TOKEN")
    if TOKEN:
        bot.run(TOKEN)
    else:
        print("Lỗi: Thiếu biến môi trường DISCORD_TOKEN!")
