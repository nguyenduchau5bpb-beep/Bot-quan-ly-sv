"""
admin_tools.py — Bộ công cụ ADMIN + BẢO VỆ NÂNG CAO cho Bot V15 (chạy trên Render)

Cách gắn: xem hướng dẫn cuối file (2 bước, chỉ thêm 1 đoạn nhỏ vào bot.py).

Gồm:
  /admin kenh ...      tạo/xóa/đổi tên/ẩn/hiện/nhân bản/làm mới kênh
  /admin danhmuc ...   tạo/xóa/đổi tên danh mục (thư mục)
  /admin role ...      tạo/xóa/đổi màu/đổi tên role
  /admin server ...    đổi tên server, tạo invite, ban theo ID
  /baove ...           anti-nuke, whitelist, raid mode, lockdown, cấu hình ngưỡng
  Listener tự động:    anti-nuke nâng cao (xóa/tạo kênh, xóa/tạo role, webhook, kick hàng loạt,
                       thêm bot lạ), anti-raid, chống mass-mention, chống spam lặp tin,
                       chống link trần (không cần http), chống invite.
  Người không phải Admin/Chủ box dùng lệnh admin => bị chửi công khai.
"""
import asyncio
import datetime
import random
import re
import time
from collections import defaultdict, deque
from typing import Optional

import discord
from discord import app_commands
from discord.ui import View

H: dict = {}                       # hàm/biến được bot.py truyền vào
_gs: dict[int, dict] = {}          # cache cấu hình bảo vệ
_wl: dict[int, set[int]] = {}      # cache whitelist
_hits: dict = defaultdict(deque)   # đếm hành động nuke
_joins: dict = defaultdict(deque)  # đếm join (raid)
_msgs: dict = defaultdict(deque)   # tin nhắn lặp

DEFAULTS = {
    "nuke_limit": 3,
    "nuke_punish": "strip",   # strip | kick | ban
    "mention_limit": 5,
    "raid_limit": 6,
    "min_age_days": 3,
    "raid_mode": 0,
}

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
]


def roast_line(user: discord.abc.User) -> str:
    return random.choice(ROASTS).format(u=user.mention)


# ----------------------------------------------------------------------------
# DATABASE (dùng chung file SQLite của bot, thêm bảng riêng)
# ----------------------------------------------------------------------------
def _init_tables():
    conn = H["connect_db"]()
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS guard_settings (
            guild_id INTEGER PRIMARY KEY,
            nuke_limit INTEGER DEFAULT 3,
            nuke_punish TEXT DEFAULT 'strip',
            mention_limit INTEGER DEFAULT 5,
            raid_limit INTEGER DEFAULT 6,
            min_age_days INTEGER DEFAULT 3,
            raid_mode INTEGER DEFAULT 0
        )
        """
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS guard_whitelist (guild_id INTEGER, user_id INTEGER, PRIMARY KEY (guild_id, user_id))"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS guard_lockdown (guild_id INTEGER, channel_id INTEGER, prev INTEGER, PRIMARY KEY (guild_id, channel_id))"
    )
    conn.commit()
    conn.close()


async def _db(fn):
    async with H["db_lock"]:
        return await asyncio.to_thread(fn)


async def get_gs(gid: int) -> dict:
    if gid in _gs:
        return _gs[gid]

    def q():
        c = H["connect_db"]()
        cur = c.cursor()
        cur.execute(
            "SELECT nuke_limit, nuke_punish, mention_limit, raid_limit, min_age_days, raid_mode "
            "FROM guard_settings WHERE guild_id = ?",
            (gid,),
        )
        row = cur.fetchone()
        if not row:
            cur.execute("INSERT OR IGNORE INTO guard_settings (guild_id) VALUES (?)", (gid,))
            c.commit()
            row = tuple(DEFAULTS.values())
        cur.execute("SELECT user_id FROM guard_whitelist WHERE guild_id = ?", (gid,))
        wl = {r[0] for r in cur.fetchall()}
        c.close()
        return row, wl

    row, wl = await _db(q)
    _gs[gid] = dict(zip(DEFAULTS.keys(), row))
    _wl[gid] = wl
    return _gs[gid]


async def set_gs(gid: int, **kw):
    await get_gs(gid)
    items = [(k, v) for k, v in kw.items() if k in DEFAULTS]

    def w():
        c = H["connect_db"]()
        for k, v in items:
            c.execute(f"UPDATE guard_settings SET {k} = ? WHERE guild_id = ?", (v, gid))
        c.commit()
        c.close()

    await _db(w)
    _gs[gid].update(dict(items))


async def wl_change(gid: int, uid: int, add: bool):
    await get_gs(gid)

    def w():
        c = H["connect_db"]()
        if add:
            c.execute("INSERT OR IGNORE INTO guard_whitelist (guild_id, user_id) VALUES (?, ?)", (gid, uid))
        else:
            c.execute("DELETE FROM guard_whitelist WHERE guild_id = ? AND user_id = ?", (gid, uid))
        c.commit()
        c.close()

    await _db(w)
    if add:
        _wl[gid].add(uid)
    else:
        _wl[gid].discard(uid)


async def is_trusted(guild: discord.Guild, uid: int) -> bool:
    if uid == guild.owner_id or (guild.me and uid == guild.me.id):
        return True
    await get_gs(guild.id)
    return uid in _wl[guild.id]


async def _log(guild, title, desc, color=discord.Color.red()):
    try:
        await H["send_mod_log"](guild, title, desc, color)
    except Exception:
        pass


# ----------------------------------------------------------------------------
# QUYỀN ADMIN + CHỬI NGƯỜI KHÔNG CÓ QUYỀN
# ----------------------------------------------------------------------------
class AdminOnly(app_commands.CheckFailure):
    pass


def _is_boss(i: discord.Interaction) -> bool:
    if not i.guild:
        return False
    if i.user.id == i.guild.owner_id:
        return True
    return isinstance(i.user, discord.Member) and i.user.guild_permissions.administrator


class BossGroup(app_commands.Group):
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if _is_boss(interaction):
            return True
        try:
            await interaction.response.send_message(roast_line(interaction.user))
        except discord.HTTPException:
            pass
        raise AdminOnly()


admin = BossGroup(name="admin", description="[Admin] Bộ công cụ quản trị server", guild_only=True)
kenh = BossGroup(name="kenh", description="Quản lý kênh", parent=admin)
danhmuc = BossGroup(name="danhmuc", description="Quản lý danh mục (thư mục)", parent=admin)
role_g = BossGroup(name="role", description="Quản lý role", parent=admin)
server_g = BossGroup(name="server", description="Quản lý server", parent=admin)
baove = BossGroup(name="baove", description="[Admin] Bảo vệ: anti-nuke, raid, lockdown", guild_only=True)


# ----------------------------------------------------------------------------
# TIỆN ÍCH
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


def _slug(s: str, limit: int = 90) -> str:
    return "-".join(s.strip().lower().split())[:limit] or "kenh-moi"


def _parse_color(s: Optional[str]) -> Optional[discord.Color]:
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


def _private_ow(i: discord.Interaction) -> dict:
    g = i.guild
    po = discord.PermissionOverwrite
    return {
        g.default_role: po(view_channel=False),
        g.me: po(view_channel=True, send_messages=True, manage_channels=True, connect=True),
        i.user: po(view_channel=True, send_messages=True, connect=True),
    }


def _role_block(i: discord.Interaction, role: discord.Role) -> Optional[str]:
    if role.is_default():
        return "Không đụng được vào @everyone."
    if role.managed:
        return "Role này do bot/tích hợp quản lý, không sửa được."
    if role >= i.guild.me.top_role:
        return "Role này cao hơn hoặc ngang role của Bot. Kéo role Bot lên trên trong Cài đặt > Vai trò."
    if i.user.id != i.guild.owner_id and role >= i.user.top_role:
        return "Role này cao hơn hoặc ngang role của bạn."
    return None


# ----------------------------------------------------------------------------
# /admin kenh
# ----------------------------------------------------------------------------
@kenh.command(name="taotext", description="Tạo kênh chat mới")
@app_commands.describe(ten="Tên kênh", danhmuc="Danh mục chứa kênh", rieng_tu="Ẩn khỏi @everyone", chu_de="Chủ đề kênh")
async def k_taotext(
    i: discord.Interaction,
    ten: str,
    danhmuc: Optional[discord.CategoryChannel] = None,
    rieng_tu: bool = False,
    chu_de: Optional[str] = None,
):
    await i.response.defer(ephemeral=True)
    ch = await i.guild.create_text_channel(
        _slug(ten),
        category=danhmuc,
        topic=chu_de,
        overwrites=_private_ow(i) if rieng_tu else {},
        reason=f"/admin kenh taotext bởi {i.user}",
    )
    await i.followup.send(f"✅ Đã tạo kênh {ch.mention}", ephemeral=True)


@kenh.command(name="taovoice", description="Tạo kênh thoại mới")
@app_commands.describe(ten="Tên kênh", danhmuc="Danh mục chứa kênh", gioi_han="Giới hạn người (0 = không giới hạn)", rieng_tu="Ẩn khỏi @everyone")
async def k_taovoice(
    i: discord.Interaction,
    ten: str,
    danhmuc: Optional[discord.CategoryChannel] = None,
    gioi_han: app_commands.Range[int, 0, 99] = 0,
    rieng_tu: bool = False,
):
    await i.response.defer(ephemeral=True)
    ch = await i.guild.create_voice_channel(
        ten.strip()[:90] or "Room mới",
        category=danhmuc,
        user_limit=gioi_han,
        overwrites=_private_ow(i) if rieng_tu else {},
        reason=f"/admin kenh taovoice bởi {i.user}",
    )
    await i.followup.send(f"✅ Đã tạo kênh thoại {ch.mention}", ephemeral=True)


@kenh.command(name="xoa", description="Xóa vĩnh viễn một kênh")
@app_commands.describe(kenh="Kênh cần xóa")
async def k_xoa(i: discord.Interaction, kenh: discord.abc.GuildChannel):
    if isinstance(kenh, discord.CategoryChannel):
        await i.response.send_message("Đây là danh mục — dùng `/admin danhmuc xoa`.", ephemeral=True)
        return
    if not await confirm(i, f"⚠️ Xóa vĩnh viễn kênh **{kenh.name}**? Không khôi phục được!"):
        return
    name = kenh.name
    await kenh.delete(reason=f"/admin kenh xoa bởi {i.user}")
    await _log(i.guild, "Admin xóa kênh", f"{i.user.mention} đã xóa kênh `{name}`", discord.Color.orange())
    try:
        await i.edit_original_response(content=f"🗑️ Đã xóa kênh `{name}`.", view=None)
    except discord.HTTPException:
        pass


@kenh.command(name="doiten", description="Đổi tên kênh")
async def k_doiten(i: discord.Interaction, kenh: discord.abc.GuildChannel, ten_moi: str):
    await kenh.edit(name=ten_moi.strip()[:100], reason=f"/admin kenh doiten bởi {i.user}")
    await i.response.send_message(f"✅ Đã đổi tên thành **{ten_moi.strip()[:100]}**", ephemeral=True)


@kenh.command(name="an", description="Ẩn kênh khỏi @everyone")
async def k_an(i: discord.Interaction, kenh: discord.abc.GuildChannel):
    await kenh.set_permissions(i.guild.default_role, view_channel=False, reason=f"Ẩn kênh bởi {i.user}")
    await i.response.send_message(f"🙈 Đã ẩn **{kenh.name}** khỏi @everyone.", ephemeral=True)


@kenh.command(name="hien", description="Hiện lại kênh (xóa chặn xem của @everyone)")
async def k_hien(i: discord.Interaction, kenh: discord.abc.GuildChannel):
    await kenh.set_permissions(i.guild.default_role, view_channel=None, reason=f"Hiện kênh bởi {i.user}")
    await i.response.send_message(f"👀 Đã hiện **{kenh.name}**.", ephemeral=True)


@kenh.command(name="nhanban", description="Nhân bản kênh (giữ nguyên quyền)")
async def k_nhanban(i: discord.Interaction, kenh: discord.abc.GuildChannel):
    await i.response.defer(ephemeral=True)
    new = await kenh.clone(reason=f"Nhân bản bởi {i.user}")
    await i.followup.send(f"✅ Đã nhân bản: {new.mention}", ephemeral=True)


@kenh.command(name="datlai", description="Xóa sạch tin nhắn bằng cách tạo lại kênh (giữ quyền & vị trí)")
async def k_datlai(i: discord.Interaction, kenh: discord.TextChannel):
    if not await confirm(
        i,
        f"⚠️ Làm mới kênh **{kenh.name}** (xóa sạch toàn bộ tin nhắn)?\n"
        "Nếu kênh này đang được đặt làm log/xác thực/chào mừng... bạn phải đặt lại sau đó.",
    ):
        return
    new = await kenh.clone(reason=f"Làm mới kênh bởi {i.user}")
    await new.edit(position=kenh.position)
    await kenh.delete(reason=f"Làm mới kênh bởi {i.user}")
    await new.send(f"💥 Kênh đã được dọn sạch bởi {i.user.mention}.")
    try:
        await i.edit_original_response(content=f"✅ Đã làm mới: {new.mention}", view=None)
    except discord.HTTPException:
        pass


@kenh.command(name="chude", description="Đặt chủ đề (topic) cho kênh chat")
async def k_chude(i: discord.Interaction, kenh: discord.TextChannel, noi_dung: str):
    await kenh.edit(topic=noi_dung[:1000], reason=f"Đổi topic bởi {i.user}")
    await i.response.send_message(f"✅ Đã đặt chủ đề cho {kenh.mention}.", ephemeral=True)


# ----------------------------------------------------------------------------
# /admin danhmuc
# ----------------------------------------------------------------------------
@danhmuc.command(name="tao", description="Tạo danh mục mới")
async def d_tao(i: discord.Interaction, ten: str, rieng_tu: bool = False):
    await i.response.defer(ephemeral=True)
    cat = await i.guild.create_category(
        ten.strip()[:90] or "DANH MỤC MỚI",
        overwrites=_private_ow(i) if rieng_tu else {},
        reason=f"/admin danhmuc tao bởi {i.user}",
    )
    await i.followup.send(f"✅ Đã tạo danh mục **{cat.name}**", ephemeral=True)


@danhmuc.command(name="xoa", description="Xóa danh mục (tùy chọn xóa luôn kênh bên trong)")
@app_commands.describe(danhmuc="Danh mục cần xóa", xoa_kenh_con="Xóa luôn tất cả kênh con")
async def d_xoa(i: discord.Interaction, danhmuc: discord.CategoryChannel, xoa_kenh_con: bool = False):
    n = len(danhmuc.channels)
    if xoa_kenh_con:
        txt = f"⚠️ Xóa danh mục **{danhmuc.name}** cùng **{n}** kênh bên trong? Không khôi phục được!"
    else:
        txt = f"⚠️ Xóa danh mục **{danhmuc.name}**? ({n} kênh con sẽ được giữ lại)"
    if not await confirm(i, txt):
        return
    name = danhmuc.name
    deleted = 0
    if xoa_kenh_con:
        for ch in list(danhmuc.channels):
            try:
                await ch.delete(reason=f"/admin danhmuc xoa bởi {i.user}")
                deleted += 1
                await asyncio.sleep(0.4)
            except discord.HTTPException:
                pass
    await danhmuc.delete(reason=f"/admin danhmuc xoa bởi {i.user}")
    await _log(i.guild, "Admin xóa danh mục", f"{i.user.mention} xóa `{name}` (kênh con đã xóa: {deleted})", discord.Color.orange())
    try:
        await i.edit_original_response(content=f"🗑️ Đã xóa danh mục `{name}` (xóa {deleted} kênh con).", view=None)
    except discord.HTTPException:
        pass


@danhmuc.command(name="doiten", description="Đổi tên danh mục")
async def d_doiten(i: discord.Interaction, danhmuc: discord.CategoryChannel, ten_moi: str):
    await danhmuc.edit(name=ten_moi.strip()[:90], reason=f"Đổi tên danh mục bởi {i.user}")
    await i.response.send_message("✅ Đã đổi tên danh mục.", ephemeral=True)


# ----------------------------------------------------------------------------
# /admin role
# ----------------------------------------------------------------------------
@role_g.command(name="tao", description="Tạo role mới")
@app_commands.describe(ten="Tên role", mau="Màu hex, VD: ff0000", hien_thi_rieng="Hiện riêng trong danh sách thành viên", mention="Cho phép mention")
async def r_tao(i: discord.Interaction, ten: str, mau: Optional[str] = None, hien_thi_rieng: bool = False, mention: bool = False):
    color = _parse_color(mau)
    if mau and not color:
        await i.response.send_message("Mã màu không hợp lệ (VD: `ff0000`).", ephemeral=True)
        return
    r = await i.guild.create_role(
        name=ten.strip()[:100],
        colour=color or discord.Color.default(),
        hoist=hien_thi_rieng,
        mentionable=mention,
        reason=f"/admin role tao bởi {i.user}",
    )
    await i.response.send_message(f"✅ Đã tạo role {r.mention}", ephemeral=True)


@role_g.command(name="xoa", description="Xóa role")
async def r_xoa(i: discord.Interaction, role: discord.Role):
    block = _role_block(i, role)
    if block:
        await i.response.send_message(f"❌ {block}", ephemeral=True)
        return
    if not await confirm(i, f"⚠️ Xóa role **{role.name}** ({len(role.members)} thành viên đang có)?"):
        return
    name = role.name
    await role.delete(reason=f"/admin role xoa bởi {i.user}")
    await _log(i.guild, "Admin xóa role", f"{i.user.mention} xóa role `{name}`", discord.Color.orange())
    try:
        await i.edit_original_response(content=f"🗑️ Đã xóa role `{name}`.", view=None)
    except discord.HTTPException:
        pass


@role_g.command(name="doimau", description="Đổi màu role")
async def r_doimau(i: discord.Interaction, role: discord.Role, mau: str):
    block = _role_block(i, role)
    if block:
        await i.response.send_message(f"❌ {block}", ephemeral=True)
        return
    color = _parse_color(mau)
    if not color:
        await i.response.send_message("Mã màu không hợp lệ (VD: `00ff88`).", ephemeral=True)
        return
    await role.edit(colour=color, reason=f"Đổi màu bởi {i.user}")
    await i.response.send_message(f"🎨 Đã đổi màu role {role.mention}.", ephemeral=True)


@role_g.command(name="doiten", description="Đổi tên role")
async def r_doiten(i: discord.Interaction, role: discord.Role, ten_moi: str):
    block = _role_block(i, role)
    if block:
        await i.response.send_message(f"❌ {block}", ephemeral=True)
        return
    await role.edit(name=ten_moi.strip()[:100], reason=f"Đổi tên role bởi {i.user}")
    await i.response.send_message("✅ Đã đổi tên role.", ephemeral=True)


# ----------------------------------------------------------------------------
# /admin server
# ----------------------------------------------------------------------------
@server_g.command(name="doiten", description="Đổi tên server")
async def s_doiten(i: discord.Interaction, ten: str):
    await i.guild.edit(name=ten.strip()[:100], reason=f"Đổi tên server bởi {i.user}")
    await i.response.send_message("✅ Đã đổi tên server.", ephemeral=True)


@server_g.command(name="taoinvite", description="Tạo link mời")
@app_commands.describe(kenh="Kênh tạo invite (mặc định kênh hiện tại)", het_han_gio="Hết hạn sau bao nhiêu giờ (0 = vĩnh viễn)", so_lan="Số lần dùng tối đa (0 = vô hạn)")
async def s_invite(
    i: discord.Interaction,
    kenh: Optional[discord.TextChannel] = None,
    het_han_gio: app_commands.Range[int, 0, 168] = 24,
    so_lan: app_commands.Range[int, 0, 100] = 0,
):
    target = kenh or i.channel
    inv = await target.create_invite(max_age=het_han_gio * 3600, max_uses=so_lan, unique=True, reason=f"Tạo invite bởi {i.user}")
    await i.response.send_message(f"🔗 {inv.url}", ephemeral=True)


@server_g.command(name="banid", description="Ban theo User ID (kể cả người đã rời server)")
async def s_banid(i: discord.Interaction, user_id: str, ly_do: str = "Ban bởi Admin"):
    if not user_id.strip().isdigit():
        await i.response.send_message("User ID không hợp lệ.", ephemeral=True)
        return
    uid = int(user_id.strip())
    if uid in (i.guild.owner_id, i.guild.me.id, i.user.id):
        await i.response.send_message("Không ban được đối tượng này.", ephemeral=True)
        return
    await i.guild.ban(discord.Object(id=uid), reason=f"{ly_do} | bởi {i.user}")
    await i.response.send_message(f"🔨 Đã ban ID `{uid}`.", ephemeral=True)


# ----------------------------------------------------------------------------
# /baove
# ----------------------------------------------------------------------------
@baove.command(name="trangthai", description="Xem trạng thái hệ thống bảo vệ")
async def b_status(i: discord.Interaction):
    g = i.guild
    cfg = await H["get_server_config"](g.id)
    gs = await get_gs(g.id)
    e = discord.Embed(title=f"🛡️ BẢO VỆ — {g.name}", color=discord.Color.blurple())
    e.add_field(name="Anti-Nuke", value="BẬT" if cfg["antinuke"] else "TẮT", inline=True)
    e.add_field(name="Ngưỡng nuke", value=f"{gs['nuke_limit']} hành động / 10s", inline=True)
    e.add_field(name="Hình phạt", value=gs["nuke_punish"], inline=True)
    e.add_field(name="Anti-Link", value="BẬT" if cfg["antilink"] else "TẮT", inline=True)
    e.add_field(name="Anti-Spam", value="BẬT" if cfg["antispam"] else "TẮT", inline=True)
    e.add_field(name="Mass-mention", value=f"≥ {gs['mention_limit']} mention", inline=True)
    e.add_field(name="Raid mode", value="ĐANG BẬT" if gs["raid_mode"] else "Tắt", inline=True)
    e.add_field(name="Ngưỡng raid", value=f"{gs['raid_limit']} join / 10s", inline=True)
    e.add_field(name="Tuổi acc tối thiểu (raid)", value=f"{gs['min_age_days']} ngày", inline=True)
    e.add_field(name="Whitelist", value=f"{len(_wl.get(g.id, ()))} người", inline=True)
    perms_ok = g.me.guild_permissions.view_audit_log
    e.add_field(name="Quyền xem Audit Log", value="✅" if perms_ok else "❌ THIẾU — anti-nuke sẽ không hoạt động", inline=False)
    await i.response.send_message(embed=e, ephemeral=True)


@baove.command(name="cauhinh", description="Chỉnh các ngưỡng bảo vệ")
@app_commands.describe(
    nguong_nuke="Số hành động phá hoại trong 10s thì bị phạt (2-10)",
    hinh_phat="Hình phạt khi nuke",
    nguong_mention="Số mention tối đa trong 1 tin nhắn (3-20)",
    nguong_raid="Số người join trong 10s thì bật raid mode (3-30)",
    tuoi_acc="Tuổi tài khoản tối thiểu (ngày) khi raid mode bật (0-30)",
)
@app_commands.choices(
    hinh_phat=[
        app_commands.Choice(name="Chỉ gỡ role nguy hiểm", value="strip"),
        app_commands.Choice(name="Gỡ role + Kick", value="kick"),
        app_commands.Choice(name="Gỡ role + Ban", value="ban"),
    ]
)
async def b_cfg(
    i: discord.Interaction,
    nguong_nuke: Optional[app_commands.Range[int, 2, 10]] = None,
    hinh_phat: Optional[app_commands.Choice[str]] = None,
    nguong_mention: Optional[app_commands.Range[int, 3, 20]] = None,
    nguong_raid: Optional[app_commands.Range[int, 3, 30]] = None,
    tuoi_acc: Optional[app_commands.Range[int, 0, 30]] = None,
):
    kw = {}
    if nguong_nuke is not None:
        kw["nuke_limit"] = nguong_nuke
    if hinh_phat is not None:
        kw["nuke_punish"] = hinh_phat.value
    if nguong_mention is not None:
        kw["mention_limit"] = nguong_mention
    if nguong_raid is not None:
        kw["raid_limit"] = nguong_raid
    if tuoi_acc is not None:
        kw["min_age_days"] = tuoi_acc
    if not kw:
        await i.response.send_message("Chưa chọn thông số nào để đổi.", ephemeral=True)
        return
    await set_gs(i.guild.id, **kw)
    await i.response.send_message("✅ Đã cập nhật cấu hình bảo vệ. Xem lại bằng `/baove trangthai`.", ephemeral=True)


@baove.command(name="whitelist_them", description="Thêm người tin cậy (miễn anti-nuke/mention/spam)")
async def b_wl_add(i: discord.Interaction, member: discord.Member):
    await wl_change(i.guild.id, member.id, True)
    await i.response.send_message(f"✅ Đã thêm {member.mention} vào whitelist.", ephemeral=True)


@baove.command(name="whitelist_xoa", description="Gỡ người khỏi whitelist")
async def b_wl_del(i: discord.Interaction, member: discord.Member):
    await wl_change(i.guild.id, member.id, False)
    await i.response.send_message(f"✅ Đã gỡ {member.mention} khỏi whitelist.", ephemeral=True)


@baove.command(name="whitelist_ds", description="Xem danh sách whitelist")
async def b_wl_list(i: discord.Interaction):
    await get_gs(i.guild.id)
    ids = _wl.get(i.guild.id, set())
    txt = "\n".join(f"• <@{x}>" for x in ids) if ids else "Trống (chủ server luôn được miễn trừ)."
    await i.response.send_message(f"**Whitelist:**\n{txt}", ephemeral=True)


@baove.command(name="raidmode", description="Bật/tắt Raid mode (kick acc mới tạo khi vào server)")
async def b_raid(i: discord.Interaction, bat: bool):
    await set_gs(i.guild.id, raid_mode=1 if bat else 0)
    if bat:
        asyncio.create_task(_raid_auto_off(i.guild.id, 1800))
    await i.response.send_message(
        "🚨 Raid mode **BẬT** (tự tắt sau 30 phút)." if bat else "✅ Raid mode **TẮT**.", ephemeral=True
    )


@baove.command(name="lockdown", description="KHẨN CẤP: khóa chat toàn bộ kênh text của @everyone")
async def b_lockdown(i: discord.Interaction, ly_do: str = "Khẩn cấp"):
    await i.response.defer()
    g = i.guild
    rows = []
    for ch in g.text_channels:
        ow = ch.overwrites_for(g.default_role)
        if ow.send_messages is False:
            continue
        prev = -1 if ow.send_messages is None else 1
        ow.send_messages = False
        try:
            await ch.set_permissions(g.default_role, overwrite=ow, reason=f"Lockdown bởi {i.user}: {ly_do}")
            rows.append((g.id, ch.id, prev))
            await asyncio.sleep(0.35)
        except discord.HTTPException:
            pass

    def save():
        c = H["connect_db"]()
        c.executemany("INSERT OR REPLACE INTO guard_lockdown (guild_id, channel_id, prev) VALUES (?, ?, ?)", rows)
        c.commit()
        c.close()

    await _db(save)
    await _log(g, "LOCKDOWN", f"{i.user.mention} khóa **{len(rows)}** kênh. Lý do: {ly_do}")
    await i.followup.send(f"🔒 Đã khóa **{len(rows)}** kênh. Lý do: {ly_do}\nMở lại bằng `/baove mokhoa`.")


@baove.command(name="mokhoa", description="Mở khóa các kênh đã bị lockdown")
async def b_unlock(i: discord.Interaction):
    await i.response.defer()
    g = i.guild

    def load():
        c = H["connect_db"]()
        cur = c.cursor()
        cur.execute("SELECT channel_id, prev FROM guard_lockdown WHERE guild_id = ?", (g.id,))
        data = cur.fetchall()
        cur.execute("DELETE FROM guard_lockdown WHERE guild_id = ?", (g.id,))
        c.commit()
        c.close()
        return data

    rows = await _db(load)
    done = 0
    for cid, prev in rows:
        ch = g.get_channel(cid)
        if not isinstance(ch, discord.TextChannel):
            continue
        ow = ch.overwrites_for(g.default_role)
        ow.send_messages = None if prev == -1 else True
        try:
            await ch.set_permissions(g.default_role, overwrite=ow, reason=f"Mở khóa bởi {i.user}")
            done += 1
            await asyncio.sleep(0.35)
        except discord.HTTPException:
            pass
    await _log(g, "Mở khóa lockdown", f"{i.user.mention} mở lại **{done}** kênh.", discord.Color.green())
    await i.followup.send(f"🔓 Đã mở khóa **{done}** kênh.")


# ----------------------------------------------------------------------------
# ANTI-NUKE NÂNG CAO
# ----------------------------------------------------------------------------
DANGEROUS = ("administrator", "manage_guild", "manage_channels", "manage_roles", "ban_members", "kick_members", "manage_webhooks")


def _is_dangerous(role: discord.Role) -> bool:
    p = role.permissions
    return any(getattr(p, n) for n in DANGEROUS)


def _hit(key, window: float) -> int:
    now = time.monotonic()
    dq = _hits[key]
    dq.append(now)
    while dq and now - dq[0] > window:
        dq.popleft()
    return len(dq)


async def _punish(guild: discord.Guild, user: discord.abc.User, label: str, count: int, gs: dict):
    me = guild.me
    member = guild.get_member(user.id)
    stripped = []
    if member and me.guild_permissions.manage_roles:
        for r in list(member.roles):
            if r.is_default() or r.managed:
                continue
            if r < me.top_role and _is_dangerous(r):
                try:
                    await member.remove_roles(r, reason=f"Anti-Nuke: {label}")
                    stripped.append(r.name)
                except discord.HTTPException:
                    pass
    mode = gs["nuke_punish"]
    action = "Chỉ gỡ role nguy hiểm"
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
    await _log(
        guild,
        "🚨 ANTI-NUKE KÍCH HOẠT",
        f"Đối tượng: {user.mention} (`{user.id}`)\nHành động: **{label}** ({count} lần / 10s)\n"
        f"Xử lý: **{action}**\nRole đã gỡ: `{', '.join(stripped) if stripped else 'Không có'}`",
    )


async def _nuke_check(guild: discord.Guild, audit_action: discord.AuditLogAction, label: str, target_id: Optional[int] = None, bonus: int = 0):
    cfg = await H["get_server_config"](guild.id)
    if cfg.get("antinuke") != 1:
        return
    me = guild.me
    if not me or not me.guild_permissions.view_audit_log:
        return
    gs = await get_gs(guild.id)
    await asyncio.sleep(0.5)
    try:
        async for entry in guild.audit_logs(limit=5, action=audit_action):
            if (discord.utils.utcnow() - entry.created_at).total_seconds() > 10:
                continue
            if target_id and getattr(entry.target, "id", None) != target_id:
                continue
            user = entry.user
            if not user or await is_trusted(guild, user.id):
                return
            key = (guild.id, user.id, label)
            count = _hit(key, 10.0)
            if count >= gs["nuke_limit"] + bonus:
                _hits[key].clear()
                await _punish(guild, user, label, count, gs)
            return
    except discord.HTTPException:
        pass


async def _on_channel_create(channel: discord.abc.GuildChannel):
    await _nuke_check(channel.guild, discord.AuditLogAction.channel_create, "Tạo kênh hàng loạt", bonus=2)


async def _on_role_delete(role: discord.Role):
    await _nuke_check(role.guild, discord.AuditLogAction.role_delete, "Xóa role hàng loạt")


async def _on_role_create(role: discord.Role):
    await _nuke_check(role.guild, discord.AuditLogAction.role_create, "Tạo role hàng loạt", bonus=2)


async def _on_webhooks_update(channel: discord.abc.GuildChannel):
    await _nuke_check(channel.guild, discord.AuditLogAction.webhook_create, "Tạo webhook hàng loạt", bonus=1)


async def _on_member_remove(member: discord.Member):
    await _nuke_check(member.guild, discord.AuditLogAction.kick, "Kick hàng loạt", target_id=member.id)


# ----------------------------------------------------------------------------
# ANTI-RAID + CHẶN BOT LẠ
# ----------------------------------------------------------------------------
async def _raid_auto_off(gid: int, secs: int):
    await asyncio.sleep(secs)
    gs = await get_gs(gid)
    if gs["raid_mode"] == 1:
        await set_gs(gid, raid_mode=0)


async def _on_member_join(member: discord.Member):
    guild = member.guild
    gs = await get_gs(guild.id)
    cfg = await H["get_server_config"](guild.id)

    if member.bot:
        if cfg.get("antinuke") != 1 or not guild.me or not guild.me.guild_permissions.view_audit_log:
            return
        await asyncio.sleep(0.8)
        try:
            async for e in guild.audit_logs(limit=5, action=discord.AuditLogAction.bot_add):
                if getattr(e.target, "id", None) == member.id:
                    if e.user and not await is_trusted(guild, e.user.id):
                        try:
                            await member.kick(reason="Anti-Nuke: bot do người không tin cậy thêm vào")
                            await _log(
                                guild,
                                "Chặn bot lạ",
                                f"{e.user.mention} thêm bot **{member}** — đã kick bot. Thêm người đó vào `/baove whitelist_them` nếu tin cậy.",
                                discord.Color.orange(),
                            )
                        except discord.HTTPException:
                            pass
                    break
        except discord.HTTPException:
            pass
        return

    now = time.monotonic()
    dq = _joins[guild.id]
    dq.append(now)
    while dq and now - dq[0] > 10:
        dq.popleft()
    if gs["raid_mode"] == 0 and len(dq) >= gs["raid_limit"]:
        await set_gs(guild.id, raid_mode=1)
        asyncio.create_task(_raid_auto_off(guild.id, 600))
        await _log(guild, "🚨 PHÁT HIỆN RAID", f"{len(dq)} người vào trong 10 giây. Raid mode tự BẬT 10 phút.")

    if gs["raid_mode"] == 1:
        age_days = (discord.utils.utcnow() - member.created_at).days
        if age_days < gs["min_age_days"]:
            try:
                await member.kick(reason=f"Raid mode: acc quá mới ({age_days} ngày)")
                await _log(guild, "Raid mode kick", f"Kick {member} (`{member.id}`) — acc {age_days} ngày tuổi.", discord.Color.orange())
            except discord.HTTPException:
                pass


# ----------------------------------------------------------------------------
# CHỐNG MASS-MENTION, SPAM LẶP, LINK TRẦN
# ----------------------------------------------------------------------------
LINK_RE = re.compile(
    r"(?:https?://|www\.)\S+"
    r"|discord(?:app)?\.com/invite/\S+"
    r"|\b[a-z0-9][a-z0-9-]{1,}\.(?:com|net|org|io|gg|xyz|tk|ml|ga|cf|gq|ru|cn|site|online|top|club|link|me|tv|app|dev|vn|ly|cc|shop|store|live)\b(?:/\S*)?",
    re.I,
)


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


async def _say(channel, text: str):
    try:
        await channel.send(text, delete_after=6)
    except discord.HTTPException:
        pass


async def _guard_message(message: discord.Message):
    if message.author.bot or not message.guild or not isinstance(message.author, discord.Member):
        return
    m = message.author
    guild = message.guild
    p = m.guild_permissions
    if p.administrator or p.manage_guild or await is_trusted(guild, m.id):
        return
    gs = await get_gs(guild.id)

    # 1) Mass-mention
    pings = len({u.id for u in message.mentions}) + len(message.role_mentions)
    if message.mention_everyone:
        pings += gs["mention_limit"]
    if pings >= gs["mention_limit"]:
        await _delete(message)
        ok = await _timeout(m, 30, "Mass-mention")
        await _say(message.channel, f"{m.mention} tag hàng loạt là ăn timeout 30 phút nhé!" if ok else f"{m.mention} cấm tag hàng loạt!")
        await _log(guild, "Chống mass-mention", f"{m.mention} tag **{pings}** lần tại {message.channel.mention}", discord.Color.orange())
        return

    content = (message.content or "").strip().lower()

    # 2) Spam lặp nội dung (cùng 1 câu >= 4 lần / 15s)
    if len(content) >= 4:
        key = (guild.id, m.id)
        now = time.monotonic()
        dq = _msgs[key]
        dq.append((now, content))
        while dq and now - dq[0][0] > 15:
            dq.popleft()
        if sum(1 for _, c in dq if c == content) >= 4:
            dq.clear()
            await _delete(message)
            ok = await _timeout(m, 10, "Spam lặp tin nhắn")
            await _say(message.channel, f"{m.mention} spam lặp tin, timeout 10 phút!" if ok else f"{m.mention} đừng spam lặp tin nữa!")
            await _log(guild, "Chống spam lặp", f"{m.mention} lặp tin tại {message.channel.mention}", discord.Color.orange())
            return

    # 3) Link trần (không có http) + invite discord.com/invite
    if content and not p.manage_messages:
        if not any(x in content for x in ("http://", "https://", "discord.gg/")) and LINK_RE.search(content):
            cfg = await H["get_server_config"](guild.id)
            if H["is_channel_protected"](
                message.channel, cfg["antilink"], cfg["antilink_mode"], cfg["antilink_channels"], cfg["allowlink_channels"]
            ):
                await _delete(message)
                ok = await _timeout(m, 10, "Gửi link ở kênh không cho phép")
                await _say(message.channel, f"{m.mention} kênh này cấm gửi link!" + (" Timeout 10 phút." if ok else ""))
                await _log(guild, "Chống link trần", f"{m.mention} gửi link tại {message.channel.mention}", discord.Color.orange())


# ----------------------------------------------------------------------------
# LỖI LỆNH: chửi người thiếu quyền, báo lỗi bot thiếu quyền
# ----------------------------------------------------------------------------
def _wrap_error_handler(bot):
    old = bot.tree.on_error

    async def handler(interaction: discord.Interaction, error: app_commands.AppCommandError):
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
        if isinstance(error, app_commands.CommandInvokeError) and isinstance(error.original, discord.Forbidden):
            await reply("❌ Bot thiếu quyền hoặc role của Bot đang thấp hơn đối tượng. Kéo role Bot lên cao nhất và bật quyền cần thiết.")
            return
        await old(interaction, error)

    bot.tree.on_error = handler


# ----------------------------------------------------------------------------
# CÀI ĐẶT VÀO BOT
# ----------------------------------------------------------------------------
def install(bot, *, get_server_config, connect_db, db_lock, send_mod_log, is_channel_protected):
    H.update(
        get_server_config=get_server_config,
        connect_db=connect_db,
        db_lock=db_lock,
        send_mod_log=send_mod_log,
        is_channel_protected=is_channel_protected,
    )
    _init_tables()
    bot.tree.add_command(admin)
    bot.tree.add_command(baove)
    for fn, event in (
        (_on_channel_create, "on_guild_channel_create"),
        (_on_role_delete, "on_guild_role_delete"),
        (_on_role_create, "on_guild_role_create"),
        (_on_webhooks_update, "on_webhooks_update"),
        (_on_member_remove, "on_member_remove"),
        (_on_member_join, "on_member_join"),
        (_guard_message, "on_message"),
    ):
        bot.add_listener(fn, event)
    _wrap_error_handler(bot)
    print("admin_tools: đã nạp /admin, /baove và các listener bảo vệ.")


"""
HƯỚNG DẪN GẮN VÀO bot.py (chỉ 1 đoạn):

Trong bot.py, kéo xuống gần cuối, NGAY TRÊN dòng:
    # --- KHỞI CHẠY ---
dán đoạn sau:

    import admin_tools
    admin_tools.install(
        bot,
        get_server_config=get_server_config,
        connect_db=_connect_db,
        db_lock=db_lock,
        send_mod_log=send_mod_log,
        is_channel_protected=is_channel_protected,
    )

Rồi upload admin_tools.py lên GitHub cùng thư mục với bot.py. Render sẽ tự deploy lại.
"""
