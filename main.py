import discord
from discord import app_commands
from discord.ext import commands
import os
import json
import io
import random
import hashlib
from datetime import datetime, timezone
import asyncio
from aiohttp import web

TOKEN = os.environ['DISCORD_BOT_TOKEN']
_BASE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS_FILE = os.path.join(_BASE, "scripts.json")
NOTIFY_FILE  = os.path.join(_BASE, "notify.json")
ROLES_FILE   = os.path.join(_BASE, "admin_roles.json")
MATCHA_GREEN = 0x88B04B
NO_GROUP_LABEL = "（未分類）"

intents = discord.Intents.default()
intents.message_content = True
bot = commands.Bot(command_prefix="!", intents=intents)


def default_entry(code: str, group: str = ""):
    now = datetime.now(timezone.utc).isoformat()
    return {"code": code, "group": group, "created_at": now, "updated_at": now, "uses": 0}


def _normalize_scripts_dict(raw: dict) -> dict:
    upgraded = {}
    for k, v in raw.items():
        now = datetime.now(timezone.utc).isoformat()
        if isinstance(v, str):
            upgraded[k] = default_entry(v)
        elif isinstance(v, dict) and "code" in v:
            upgraded[k] = {
                "code": v.get("code", ""),
                "group": v.get("group", ""),
                "created_at": v.get("created_at", now),
                "updated_at": v.get("updated_at", v.get("created_at", now)),
                "uses": int(v.get("uses", 0)),
            }
    return upgraded


def load_data():
    if not os.path.exists(SCRIPTS_FILE):
        return {}, set()
    try:
        with open(SCRIPTS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and "scripts" in data and isinstance(data["scripts"], dict):
            scripts_part = _normalize_scripts_dict(data["scripts"])
            groups_part = set(str(g) for g in data.get("groups", []) if str(g).strip())
        else:
            scripts_part = _normalize_scripts_dict(data if isinstance(data, dict) else {})
            groups_part = set()
        for v in scripts_part.values():
            g = (v.get("group", "") or "").strip()
            if g:
                groups_part.add(g)
        return scripts_part, groups_part
    except (json.JSONDecodeError, OSError):
        return {}, set()


def save_scripts():
    payload = {"scripts": scripts, "groups": sorted(known_groups)}
    with open(SCRIPTS_FILE, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


scripts, known_groups = load_data()


# ============================================================
# 通知チャンネル設定
# ============================================================

def load_notify() -> dict:
    if not os.path.exists(NOTIFY_FILE):
        return {}
    try:
        with open(NOTIFY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return {}

def save_notify():
    with open(NOTIFY_FILE, "w", encoding="utf-8") as f:
        json.dump(notify_channels, f, ensure_ascii=False, indent=2)

notify_channels: dict = load_notify()


# ============================================================
# 管理者ロール設定
# ============================================================

def load_roles() -> dict:
    if not os.path.exists(ROLES_FILE):
        return {}
    try:
        with open(ROLES_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return {}

def save_roles():
    with open(ROLES_FILE, "w", encoding="utf-8") as f:
        json.dump(admin_roles, f, ensure_ascii=False, indent=2)

admin_roles: dict = load_roles()

def get_admin_role_ids(guild_id: int) -> list[str]:
    return admin_roles.get(str(guild_id), [])

def has_admin_role(member: discord.Member) -> bool:
    role_ids = get_admin_role_ids(member.guild.id)
    if not role_ids:
        return True
    return any(str(r.id) in role_ids for r in member.roles)

def is_restricted(name: str) -> bool:
    entry = scripts.get(name)
    return bool(entry and entry.get("restricted"))


async def send_notify(guild_id: int, embed: discord.Embed):
    ch_id = notify_channels.get(str(guild_id))
    if not ch_id:
        return
    ch = bot.get_channel(int(ch_id))
    if ch is None:
        return
    try:
        await ch.send(embed=embed)
    except Exception as e:
        print(f"⚠️ 通知送信失敗 (guild={guild_id}): {e}")


def hash_pw(password: str) -> str:
    return hashlib.sha256(password.encode()).hexdigest()

def is_locked(name: str) -> bool:
    entry = scripts.get(name)
    return bool(entry and entry.get("password_hash"))

def check_pw(name: str, password: str) -> bool:
    entry = scripts.get(name)
    if not entry:
        return False
    stored = entry.get("password_hash", "")
    return stored == hash_pw(password)


def get_code(name: str) -> str | None:
    entry = scripts.get(name)
    return entry["code"] if entry else None


def get_group(name: str) -> str:
    entry = scripts.get(name)
    return (entry.get("group", "") if entry else "") or ""


def list_groups() -> dict:
    groups = {}
    for g in known_groups:
        groups.setdefault(g, [])
    for n, v in scripts.items():
        g = (v.get("group", "") or "")
        groups.setdefault(g, []).append(n)
    for g in groups:
        groups[g].sort()
    return groups


def bump_uses(name: str, user_display: str = ""):
    if name in scripts:
        scripts[name]["uses"] = int(scripts[name].get("uses", 0)) + 1
        if user_display:
            history = scripts[name].get("access_history", [])
            history.append({
                "user": user_display,
                "at": datetime.now(timezone.utc).isoformat()
            })
            scripts[name]["access_history"] = history[-20:]
        save_scripts()


def make_code_embed(name: str, code: str) -> discord.Embed:
    display_code = code if len(code) <= 3900 else code[:3900] + "\n-- ...(略)..."
    g = get_group(name)
    title = f"🚀 {name}"
    if g:
        title = f"🚀 [{g}] {name}"
    embed = discord.Embed(
        title=title,
        description=f"```lua\n{display_code}\n```",
        color=MATCHA_GREEN,
    )
    return embed


async def name_autocomplete(interaction: discord.Interaction, current: str):
    try:
        cur = (current or "").lower()
        items = []
        for n in scripts.keys():
            if cur in n.lower():
                g = get_group(n)
                lock = ("🔒" if is_restricted(n) else "") + ("🔐" if is_locked(n) else "")
                prefix = f"{lock} " if lock else ""
                label = f"{prefix}[{g}] {n}" if g else f"{prefix}{n}"
                items.append((label, n))
        items.sort(key=lambda x: x[0])
        return [app_commands.Choice(name=label[:100], value=value[:100]) for label, value in items[:25]]
    except Exception as e:
        print(f"⚠️ name_autocomplete失敗: {e}")
        return []


async def group_autocomplete(interaction: discord.Interaction, current: str):
    try:
        cur = (current or "").lower()
        all_groups = set(known_groups)
        for v in scripts.values():
            g = (v.get("group", "") or "")
            if g:
                all_groups.add(g)
        groups = sorted(g for g in all_groups if g and cur in g.lower())
        return [app_commands.Choice(name=g[:100], value=g[:100]) for g in groups[:25]]
    except Exception as e:
        print(f"⚠️ group_autocomplete失敗: {e}")
        return []


@bot.event
async def on_ready():
    print(f"✅ まっちゃBot ログイン成功！(サーバー数: {len(bot.guilds)})")
    print(f"🆔 アプリケーションID: {bot.application_id}")
    try:
        app_info = await bot.application_info()
        await bot.http.bulk_upsert_global_commands(app_info.id, [])
        print("🧹 グローバル登録を掃除したで（重複防止）")
    except Exception as e:
        print(f"⚠️ グローバル掃除失敗: {e}")
    for guild in bot.guilds:
        try:
            bot.tree.copy_global_to(guild=guild)
            synced = await bot.tree.sync(guild=guild)
            print(f"  ⚡ 「{guild.name}」に {len(synced)} 個 即同期したで")
        except Exception as e:
            print(f"  ⚠️ 「{guild.name}」同期失敗: {e}")


@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    msg = "⚠️ コマンド実行中にエラーが起きたで！もう一回試してな。"
    if isinstance(error, app_commands.MissingPermissions):
        msg = "🚫 そのコマンドを使う権限がないで！"
    elif isinstance(error, app_commands.CommandOnCooldown):
        msg = f"⏳ クールダウン中やで！{error.retry_after:.1f}秒後に試してな。"
    elif isinstance(error, app_commands.BotMissingPermissions):
        msg = "🚫 ボットに必要な権限がないで！"
    try:
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)
    except Exception as e:
        print(f"⚠️ エラーハンドラー自体が失敗: {e}")
    print(f"⚠️ コマンドエラー [{interaction.command.name if interaction.command else '?'}]: {error}")


@bot.event
async def on_guild_join(guild: discord.Guild):
    try:
        bot.tree.copy_global_to(guild=guild)
        synced = await bot.tree.sync(guild=guild)
        print(f"➕ 新しい鯖「{guild.name}」に {len(synced)} 個即同期したで")
    except Exception as e:
        print(f"⚠️ 新鯖同期失敗: {e}")


# ============================================================
# Views & Modals
# ============================================================

class ShareUserSelect(discord.ui.UserSelect):
    def __init__(self, author_id, name, code):
        self.author_id = author_id
        self.script_name = name
        self.script_code = code
        super().__init__(placeholder="DMで送りたい人を選んでな（複数選択OK・Botは除外）", min_values=1, max_values=10)

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("これはあんた用のメニューちゃうで！", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        sent_users, failed_users, bot_users = [], [], []
        for user in self.values:
            if user.bot:
                bot_users.append(user)
                continue
            try:
                embed = make_code_embed(self.script_name, self.script_code)
                embed.set_footer(text=f"📤 {interaction.user.display_name} さんから共有されたで")
                await user.send(
                    content=f"📩 **{interaction.user.display_name}** さんからスクリプトの共有や！",
                    embed=embed,
                )
                sent_users.append(user)
            except discord.Forbidden:
                failed_users.append(user)
            except Exception as e:
                print(f"⚠️ DM送信失敗 ({user}): {e}")
                failed_users.append(user)
        lines = []
        if sent_users:
            lines.append(f"✅ DM送信成功（{len(sent_users)}人）：" + ", ".join(u.display_name for u in sent_users))
        if failed_users:
            lines.append(
                f"⚠️ DM送れんかった人（{len(failed_users)}人）：" + ", ".join(u.display_name for u in failed_users)
                + "\n　→ DMブロック中かもしれへんで"
            )
        if bot_users:
            lines.append(f"🤖 Botは除外したで：" + ", ".join(u.display_name for u in bot_users))
        await interaction.followup.send("\n".join(lines) or "誰にも送れんかったわ…", ephemeral=True)


class ShareView(discord.ui.View):
    def __init__(self, author_id, name, code):
        super().__init__(timeout=120)
        self.add_item(ShareUserSelect(author_id, name, code))


class ScriptSelect(discord.ui.Select):
    def __init__(self, author_id, names: list[str] | None = None):
        self.author_id = author_id
        targets = names if names is not None else list(scripts.keys())
        options = []
        for name in targets[:25]:
            g = get_group(name)
            label = name[:100]
            description = f"グループ: {g}" if g else None
            options.append(discord.SelectOption(label=label, value=name, description=description))
        if not options:
            options = [discord.SelectOption(label="（該当なし）", value="__none__")]
        super().__init__(placeholder="スクリプトを選んでな…", min_values=1, max_values=1, options=options)

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("これはあんた用のメニューちゃうで！", ephemeral=True)
            return
        name = self.values[0]
        if name == "__none__":
            await interaction.response.send_message("該当なしや。", ephemeral=True)
            return
        code = get_code(name)
        if code is None:
            await interaction.response.send_message("そのスクリプトはもう無いみたいや。", ephemeral=True)
            return
        if is_restricted(name) and not has_admin_role(interaction.user):
            await interaction.response.send_message("🚫 このスクリプトは管理者専用やで！", ephemeral=True)
            return
        if is_locked(name):
            await interaction.response.send_modal(PasswordModal(name, self.author_id))
            return
        bump_uses(name, interaction.user.display_name)
        embed = make_code_embed(name, code)
        share_view = ShareView(self.author_id, name, code)
        await interaction.response.send_message(
            content="👇 他の人にDMで送りたい場合は下から選んでな（あんたしか見えてへんで）",
            embed=embed, view=share_view, ephemeral=True,
        )


class ScriptSelectView(discord.ui.View):
    def __init__(self, author_id, names: list[str] | None = None):
        super().__init__(timeout=60)
        self.add_item(ScriptSelect(author_id, names))


class OverwriteConfirmView(discord.ui.View):
    def __init__(self, author_id, name, code, group: str = ""):
        super().__init__(timeout=30)
        self.author_id = author_id
        self.name = name
        self.code = code
        self.group = group

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("これはあんた用のメニューちゃうで！", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="はい、上書きする", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.name in scripts:
            scripts[self.name]["code"] = self.code
            if self.group:
                scripts[self.name]["group"] = self.group
            scripts[self.name]["updated_at"] = datetime.now(timezone.utc).isoformat()
        else:
            scripts[self.name] = default_entry(self.code, self.group)
        if self.group:
            known_groups.add(self.group)
        save_scripts()
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(content=f"✅ 「{self.name}」を上書き保存したで！", view=self)
        self.stop()
        notify_embed = discord.Embed(title="✅ スクリプト上書き保存", color=MATCHA_GREEN)
        notify_embed.add_field(name="名前", value=f"`{self.name}`", inline=True)
        if self.group:
            notify_embed.add_field(name="グループ", value=f"`{self.group}`", inline=True)
        notify_embed.set_footer(text=f"上書き者: {interaction.user.display_name}")
        await send_notify(interaction.guild_id, notify_embed)

    @discord.ui.button(label="やめとく", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(content=f"❎ 上書きやめたで。「{self.name}」はそのままや。", view=self)
        self.stop()


class DeleteConfirmView(discord.ui.View):
    def __init__(self, author_id: int, name: str):
        super().__init__(timeout=30)
        self.author_id = author_id
        self.name = name

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("これはあんた用のメニューちゃうで！", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="削除する", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.name in scripts:
            del scripts[self.name]
            save_scripts()
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(content=f"🗑️ 「{self.name}」を削除したで！", view=self)
        self.stop()
        notify_embed = discord.Embed(title="🗑️ スクリプト削除", color=0xFF4444)
        notify_embed.add_field(name="名前", value=f"`{self.name}`", inline=True)
        notify_embed.set_footer(text=f"削除者: {interaction.user.display_name}")
        await send_notify(interaction.guild_id, notify_embed)

    @discord.ui.button(label="キャンセル", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(content=f"❎ 削除キャンセルしたで。", view=self)
        self.stop()


class DeleteGroupConfirmView(discord.ui.View):
    def __init__(self, author_id: int, group: str, names: list[str]):
        super().__init__(timeout=30)
        self.author_id = author_id
        self.group = group
        self.names = names

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("これはあんた用のメニューちゃうで！", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="全部削除", style=discord.ButtonStyle.danger)
    async def delete_all(self, interaction: discord.Interaction, button: discord.ui.Button):
        deleted = 0
        for n in list(self.names):
            if n in scripts and (scripts[n].get("group", "") or "") == self.group:
                del scripts[n]
                deleted += 1
        known_groups.discard(self.group)
        save_scripts()
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(
            content=f"🗑️ グループ「{self.group}」とその中の {deleted} 個のスクリプトを削除したで！",
            view=self,
        )
        self.stop()

    @discord.ui.button(label="グループだけ解除", style=discord.ButtonStyle.primary)
    async def unlink_only(self, interaction: discord.Interaction, button: discord.ui.Button):
        moved = 0
        for n in list(self.names):
            if n in scripts and (scripts[n].get("group", "") or "") == self.group:
                scripts[n]["group"] = ""
                scripts[n]["updated_at"] = datetime.now(timezone.utc).isoformat()
                moved += 1
        known_groups.discard(self.group)
        save_scripts()
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(
            content=f"📤 グループ「{self.group}」を解除したで（{moved} 個を未分類に移動）",
            view=self,
        )
        self.stop()

    @discord.ui.button(label="キャンセル", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(content=f"❎ キャンセルしたで。", view=self)
        self.stop()


class SaveCodeModal(discord.ui.Modal, title="スクリプトを保存"):
    def __init__(self, name: str, group: str = ""):
        super().__init__()
        self.script_name = name.lower()
        self.group = group.strip()
        label = f"「{self.script_name}」のコード"
        if self.group:
            label = f"[{self.group}] 「{self.script_name}」のコード"
        self.code_input = discord.ui.TextInput(
            label=label[:45],
            style=discord.TextStyle.paragraph,
            placeholder="ここにLuaコードを貼ってな",
            required=True,
            max_length=4000,
        )
        self.add_item(self.code_input)

    async def on_submit(self, interaction: discord.Interaction):
        code = str(self.code_input.value)
        if self.script_name in scripts:
            view = OverwriteConfirmView(interaction.user.id, self.script_name, code, self.group)
            await interaction.response.send_message(
                f"⚠️ 「{self.script_name}」はもう登録されてんで。上書きする？",
                view=view, ephemeral=True,
            )
            return
        scripts[self.script_name] = default_entry(code, self.group)
        if self.group:
            known_groups.add(self.group)
        save_scripts()
        msg = f"✅ 「{self.script_name}」を保存したで！"
        if self.group:
            msg += f"（グループ：`{self.group}`）"
        await interaction.response.send_message(msg, ephemeral=True)
        notify_embed = discord.Embed(title="✅ スクリプト保存", color=MATCHA_GREEN)
        notify_embed.add_field(name="名前", value=f"`{self.script_name}`", inline=True)
        if self.group:
            notify_embed.add_field(name="グループ", value=f"`{self.group}`", inline=True)
        notify_embed.set_footer(text=f"保存者: {interaction.user.display_name}")
        await send_notify(interaction.guild_id, notify_embed)


class EditCodeModal(discord.ui.Modal, title="スクリプトを編集"):
    def __init__(self, name: str, current_code: str):
        super().__init__()
        self.script_name = name
        self.code_input = discord.ui.TextInput(
            label=f"「{name}」のコード"[:45],
            style=discord.TextStyle.paragraph,
            default=current_code[:4000],
            required=True,
            max_length=4000,
        )
        self.add_item(self.code_input)

    async def on_submit(self, interaction: discord.Interaction):
        code = str(self.code_input.value)
        if self.script_name not in scripts:
            await interaction.response.send_message("そのスクリプトはもう無いみたいや。", ephemeral=True)
            return
        scripts[self.script_name]["code"] = code
        scripts[self.script_name]["updated_at"] = datetime.now(timezone.utc).isoformat()
        save_scripts()
        await interaction.response.send_message(f"✏️ 「{self.script_name}」を更新したで！", ephemeral=True)
        notify_embed = discord.Embed(title="✏️ スクリプト編集", color=0xF0A500)
        notify_embed.add_field(name="名前", value=f"`{self.script_name}`", inline=True)
        g = get_group(self.script_name)
        if g:
            notify_embed.add_field(name="グループ", value=f"`{g}`", inline=True)
        notify_embed.set_footer(text=f"編集者: {interaction.user.display_name}")
        await send_notify(interaction.guild_id, notify_embed)


class PasswordModal(discord.ui.Modal, title="🔐 パスワードを入力してな"):
    def __init__(self, name: str, author_id: int):
        super().__init__()
        self.script_name = name
        self.author_id = author_id
        self.pw_input = discord.ui.TextInput(
            label=f"「{name}」のパスワード",
            style=discord.TextStyle.short,
            placeholder="パスワードを入力してな",
            required=True,
            max_length=100,
        )
        self.add_item(self.pw_input)

    async def on_submit(self, interaction: discord.Interaction):
        if not check_pw(self.script_name, str(self.pw_input.value)):
            await interaction.response.send_message("❌ パスワードが違うで！", ephemeral=True)
            return
        code = get_code(self.script_name)
        if code is None:
            await interaction.response.send_message("そのスクリプトはもう無いみたいや。", ephemeral=True)
            return
        bump_uses(self.script_name, interaction.user.display_name)
        embed = make_code_embed(self.script_name, code)
        embed.set_footer(text="🔐 パスワード認証済み")
        share_view = ShareView(self.author_id, self.script_name, code)
        await interaction.response.send_message(
            content="👇 他の人にDMで送りたい場合は下から選んでな（あんたしか見えてへんで）",
            embed=embed, view=share_view, ephemeral=True,
        )


# ============================================================
# Slash Commands
# ============================================================

@bot.tree.command(name="list", description="保存済みスクリプト一覧を表示するで")
@app_commands.describe(group="表示したいグループ（省略したら全部グループ別に表示）")
@app_commands.autocomplete(group=group_autocomplete)
async def slash_list(interaction: discord.Interaction, group: str = None):
    if not scripts:
        await interaction.response.send_message("まだ何も保存されてへんで！", ephemeral=True)
        return

    if group is not None:
        target = group.strip()
        names = [n for n, v in scripts.items() if (v.get("group", "") or "") == target]
        if not names:
            await interaction.response.send_message(
                f"グループ「{target}」には何も入ってへんで！", ephemeral=True
            )
            return
        names.sort()
        embed = discord.Embed(
            title=f"📂 グループ「{target or NO_GROUP_LABEL}」（{len(names)}個）",
            description="\n".join(f"・`{n}`" for n in names)[:4000],
            color=MATCHA_GREEN,
        )
        embed.set_footer(text="`/get` で取得")
        await interaction.response.send_message(embed=embed)
        return

    groups = list_groups()
    embed = discord.Embed(
        title=f"📜 保存済みスクリプト一覧（全 {len(scripts)} 個）",
        color=MATCHA_GREEN,
    )
    sorted_group_keys = sorted([g for g in groups.keys() if g]) + ([""] if "" in groups else [])
    body_used = 0
    for g in sorted_group_keys:
        names = groups[g]
        title_g = g if g else NO_GROUP_LABEL
        def _flags(n):
            return ("🔒" if is_restricted(n) else "") + ("🔐" if is_locked(n) else "")
        value = "\n".join(f"・`{n}` {_flags(n)}" for n in names)
        if len(value) > 1024:
            value = value[:1000] + "\n…(以下略)"
        body_used += len(value)
        if body_used > 5500:
            embed.add_field(name="…", value="(以降は `/list グループ名` で見てな)", inline=False)
            break
        embed.add_field(name=f"📂 {title_g} ({len(names)})", value=value, inline=False)
    embed.set_footer(text="`/list グループ名` でグループ単位の一覧表示")
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="get", description="スクリプトを取得するで")
@app_commands.describe(
    name="取得したいスクリプト名（省略したらドロップダウン出すで）",
    group="このグループ内から探す（任意）",
)
@app_commands.autocomplete(name=name_autocomplete, group=group_autocomplete)
async def slash_get(interaction: discord.Interaction, name: str = None, group: str = None):
    if not scripts:
        await interaction.response.send_message("まだ何も保存されてへんで！", ephemeral=True)
        return
    if name is None:
        if group:
            target = group.strip()
            names = sorted(n for n, v in scripts.items() if (v.get("group", "") or "") == target)
            if not names:
                await interaction.response.send_message(
                    f"グループ「{target}」には何も入ってへんで！", ephemeral=True
                )
                return
            view = ScriptSelectView(interaction.user.id, names)
            await interaction.response.send_message(
                f"📂 グループ「{target}」から選んでな（あんたしか見えへんで）",
                view=view, ephemeral=True,
            )
            return
        view = ScriptSelectView(interaction.user.id)
        await interaction.response.send_message(
            "📜 どのスクリプトが欲しい？（あんたしか結果は見えへんで）",
            view=view, ephemeral=True,
        )
        return
    name = name.lower()
    code = get_code(name)
    if code is None:
        await interaction.response.send_message("そんな名前のは登録されてへんわ。", ephemeral=True)
        return
    if is_restricted(name) and not has_admin_role(interaction.user):
        await interaction.response.send_message("🚫 このスクリプトは管理者専用やで！", ephemeral=True)
        return
    if is_locked(name):
        await interaction.response.send_modal(PasswordModal(name, interaction.user.id))
        return
    bump_uses(name, interaction.user.display_name)
    embed = make_code_embed(name, code)
    share_view = ShareView(interaction.user.id, name, code)
    await interaction.response.send_message(
        content="👇 他の人にDMで送りたい場合は下から選んでな",
        embed=embed, view=share_view, ephemeral=True,
    )


@bot.tree.command(name="save", description="スクリプトを新しく保存するで（コードはポップアップで入力）")
@app_commands.describe(name="保存する名前", group="グループ名（任意・新しい名前でも既存でもOK）")
@app_commands.autocomplete(group=group_autocomplete)
async def slash_save(interaction: discord.Interaction, name: str, group: str = ""):
    await interaction.response.send_modal(SaveCodeModal(name, group or ""))


@bot.tree.command(name="edit", description="既存スクリプトの中身を編集するで")
@app_commands.describe(name="編集したいスクリプト名")
@app_commands.autocomplete(name=name_autocomplete)
async def slash_edit(interaction: discord.Interaction, name: str):
    name = name.lower()
    code = get_code(name)
    if code is None:
        await interaction.response.send_message("そんな名前のは登録されてへんわ。", ephemeral=True)
        return
    await interaction.response.send_modal(EditCodeModal(name, code))


@bot.tree.command(name="delete", description="スクリプトを削除するで（確認あり）")
@app_commands.describe(name="削除するスクリプト名")
@app_commands.autocomplete(name=name_autocomplete)
async def slash_delete(interaction: discord.Interaction, name: str):
    name = name.lower()
    if name not in scripts:
        await interaction.response.send_message("そんな名前のは登録されてへんわ。", ephemeral=True)
        return
    view = DeleteConfirmView(interaction.user.id, name)
    await interaction.response.send_message(
        f"⚠️ ホンマに「{name}」削除する？戻されへんで！",
        view=view, ephemeral=True,
    )


@bot.tree.command(name="rename", description="スクリプトの名前を変更するで")
@app_commands.describe(old_name="今の名前", new_name="新しい名前")
@app_commands.autocomplete(old_name=name_autocomplete)
async def slash_rename(interaction: discord.Interaction, old_name: str, new_name: str):
    old_name = old_name.lower()
    new_name = new_name.lower()
    if old_name not in scripts:
        await interaction.response.send_message(f"「{old_name}」は登録されてへんわ。", ephemeral=True)
        return
    if old_name == new_name:
        await interaction.response.send_message("名前一緒やん！変える意味ないで。", ephemeral=True)
        return
    if new_name in scripts:
        await interaction.response.send_message(
            f"⚠️ 「{new_name}」はもう存在しとるで。先に `/delete {new_name}` してから試してな。",
            ephemeral=True,
        )
        return
    scripts[new_name] = scripts.pop(old_name)
    save_scripts()
    await interaction.response.send_message(f"✏️ 「{old_name}」→「{new_name}」に名前変えたで！")
    notify_embed = discord.Embed(title="🔤 スクリプト名変更", color=0x7289DA)
    notify_embed.add_field(name="変更前", value=f"`{old_name}`", inline=True)
    notify_embed.add_field(name="変更後", value=f"`{new_name}`", inline=True)
    notify_embed.set_footer(text=f"変更者: {interaction.user.display_name}")
    await send_notify(interaction.guild_id, notify_embed)


@bot.tree.command(name="move", description="スクリプトを別のグループに移動（または未分類に戻す）")
@app_commands.describe(
    name="移動したいスクリプト名",
    group="新しいグループ名（空欄にしたら未分類に戻る）",
)
@app_commands.autocomplete(name=name_autocomplete, group=group_autocomplete)
async def slash_move(interaction: discord.Interaction, name: str, group: str = ""):
    name = name.lower()
    if name not in scripts:
        await interaction.response.send_message("そんな名前のは登録されてへんわ。", ephemeral=True)
        return
    new_group = (group or "").strip()
    old_group = scripts[name].get("group", "") or ""
    if old_group == new_group:
        await interaction.response.send_message("もう同じグループや！", ephemeral=True)
        return
    scripts[name]["group"] = new_group
    scripts[name]["updated_at"] = datetime.now(timezone.utc).isoformat()
    if new_group:
        known_groups.add(new_group)
    save_scripts()
    if new_group:
        msg = f"📂 「{name}」を `{old_group or NO_GROUP_LABEL}` → `{new_group}` に移したで！"
    else:
        msg = f"📤 「{name}」を `{old_group}` から外して未分類にしたで！"
    await interaction.response.send_message(msg)
    notify_embed = discord.Embed(title="📂 グループ変更", color=0xF0A500)
    notify_embed.add_field(name="スクリプト", value=f"`{name}`", inline=True)
    notify_embed.add_field(name="変更前", value=f"`{old_group or NO_GROUP_LABEL}`", inline=True)
    notify_embed.add_field(name="変更後", value=f"`{new_group or NO_GROUP_LABEL}`", inline=True)
    notify_embed.set_footer(text=f"変更者: {interaction.user.display_name}")
    await send_notify(interaction.guild_id, notify_embed)


@bot.tree.command(name="add_group", description="空のグループを新しく作るで（中身はあとで /move か /save で入れてな）")
@app_commands.describe(group="作りたいグループ名")
async def slash_add_group(interaction: discord.Interaction, group: str):
    new_g = group.strip()
    if not new_g:
        await interaction.response.send_message("グループ名は空にできへんで！", ephemeral=True)
        return
    if len(new_g) > 80:
        await interaction.response.send_message("グループ名は80文字以内にしてな。", ephemeral=True)
        return
    existing = set(known_groups) | {(v.get("group", "") or "") for v in scripts.values()}
    if new_g in existing:
        await interaction.response.send_message(f"⚠️ 「{new_g}」っていうグループはもうあるで！", ephemeral=True)
        return
    known_groups.add(new_g)
    save_scripts()
    await interaction.response.send_message(
        f"✅ 空のグループ「{new_g}」作ったで！\n"
        f"`/save name:なまえ group:{new_g}` か `/move name:なまえ group:{new_g}` で中身入れてな〜"
    )


@bot.tree.command(name="groups", description="グループの一覧と件数を表示するで")
async def slash_groups(interaction: discord.Interaction):
    groups = list_groups()
    if not groups:
        await interaction.response.send_message("まだグループないで。`/save` 時にグループ指定できるで！", ephemeral=True)
        return
    embed = discord.Embed(
        title=f"📂 グループ一覧（{len([g for g in groups if g])}個 + 未分類）",
        color=MATCHA_GREEN,
    )
    sorted_keys = sorted([g for g in groups.keys() if g]) + ([""] if "" in groups else [])
    for g in sorted_keys:
        title_g = g if g else NO_GROUP_LABEL
        embed.add_field(name=f"📁 {title_g}", value=f"{len(groups[g])} 個", inline=True)
    embed.set_footer(text="`/list グループ名` で中身を見れるで！")
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="rename_group", description="グループ名をまとめて変更するで")
@app_commands.describe(old_group="今のグループ名", new_group="新しいグループ名（空欄で全部を未分類に）")
@app_commands.autocomplete(old_group=group_autocomplete, new_group=group_autocomplete)
async def slash_rename_group(interaction: discord.Interaction, old_group: str, new_group: str = ""):
    old_g = old_group.strip()
    new_g = (new_group or "").strip()
    if not old_g:
        await interaction.response.send_message("元のグループ名を入れてな！", ephemeral=True)
        return
    targets = [n for n, v in scripts.items() if (v.get("group", "") or "") == old_g]
    if not targets and old_g not in known_groups:
        await interaction.response.send_message(f"「{old_g}」というグループは無いで。", ephemeral=True)
        return
    now = datetime.now(timezone.utc).isoformat()
    for n in targets:
        scripts[n]["group"] = new_g
        scripts[n]["updated_at"] = now
    known_groups.discard(old_g)
    if new_g:
        known_groups.add(new_g)
    save_scripts()
    if new_g:
        msg = f"✏️ グループ「{old_g}」→「{new_g}」に変えたで！（{len(targets)} 個）"
    else:
        msg = f"📤 グループ「{old_g}」を解除して、{len(targets)} 個を未分類にしたで！"
    await interaction.response.send_message(msg)


@bot.tree.command(name="delete_group", description="グループを削除（中身ごと削除 or 解除を選べるで）")
@app_commands.describe(group="削除するグループ名")
@app_commands.autocomplete(group=group_autocomplete)
async def slash_delete_group(interaction: discord.Interaction, group: str):
    target = group.strip()
    if not target:
        await interaction.response.send_message("グループ名を入れてな！", ephemeral=True)
        return
    names = [n for n, v in scripts.items() if (v.get("group", "") or "") == target]
    if not names and target not in known_groups:
        await interaction.response.send_message(f"「{target}」というグループは無いで。", ephemeral=True)
        return
    if not names:
        known_groups.discard(target)
        save_scripts()
        await interaction.response.send_message(
            f"🗑️ 空のグループ「{target}」を削除したで！", ephemeral=True
        )
        return
    view = DeleteGroupConfirmView(interaction.user.id, target, names)
    await interaction.response.send_message(
        f"⚠️ グループ「{target}」には **{len(names)} 個** のスクリプトがあるで。どうする？\n"
        f"・**全部削除** = グループとスクリプト両方消す\n"
        f"・**グループだけ解除** = スクリプトは残して未分類に移す",
        view=view, ephemeral=True,
    )


@bot.tree.command(name="search", description="スクリプトを名前や中身で検索するで")
@app_commands.describe(keyword="検索キーワード", group="このグループ内だけで検索（任意）")
@app_commands.autocomplete(group=group_autocomplete)
async def slash_search(interaction: discord.Interaction, keyword: str, group: str = None):
    if not scripts:
        await interaction.response.send_message("まだ何も保存されてへんで！", ephemeral=True)
        return
    kw = keyword.lower()
    target_filter = (group or "").strip() if group else None

    def in_group(n):
        if target_filter is None:
            return True
        return (scripts[n].get("group", "") or "") == target_filter

    name_hits = [n for n in scripts.keys() if kw in n.lower() and in_group(n)]
    code_hits = [n for n, v in scripts.items() if kw in v["code"].lower() and n not in name_hits and in_group(n)]
    if not name_hits and not code_hits:
        scope = f"（グループ「{target_filter}」内）" if target_filter else ""
        await interaction.response.send_message(f"🔍 「{keyword}」に合うスクリプトは見つからんかったわ。{scope}", ephemeral=True)
        return

    title = f"🔍 「{keyword}」の検索結果"
    if target_filter:
        title += f"（グループ：{target_filter}）"
    embed = discord.Embed(title=title, color=MATCHA_GREEN)
    if name_hits:
        embed.add_field(
            name="📛 名前でヒット",
            value="\n".join(f"・`{n}` " + (f"[{get_group(n)}]" if get_group(n) else "") for n in name_hits)[:1024],
            inline=False,
        )
    if code_hits:
        embed.add_field(
            name="📝 中身でヒット",
            value="\n".join(f"・`{n}` " + (f"[{get_group(n)}]" if get_group(n) else "") for n in code_hits)[:1024],
            inline=False,
        )
    embed.set_footer(text="`/get` で中身見れるで！")
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="random", description="ランダムにスクリプト1個出すで")
@app_commands.describe(group="このグループから抽選（任意）")
@app_commands.autocomplete(group=group_autocomplete)
async def slash_random(interaction: discord.Interaction, group: str = None):
    if not scripts:
        await interaction.response.send_message("まだ何も保存されてへんで！", ephemeral=True)
        return
    target = (group or "").strip() if group else None
    pool = [n for n, v in scripts.items() if (target is None or (v.get("group", "") or "") == target)]
    if not pool:
        await interaction.response.send_message(f"グループ「{target}」には何も入ってへんで！", ephemeral=True)
        return
    name = random.choice(pool)
    code = get_code(name)
    bump_uses(name, interaction.user.display_name)
    embed = make_code_embed(name, code)
    embed.set_author(name="🎲 ランダム抽選")
    share_view = ShareView(interaction.user.id, name, code)
    await interaction.response.send_message(
        content="👇 他の人にDMで送りたい場合は下から選んでな",
        embed=embed, view=share_view, ephemeral=True,
    )


@bot.tree.command(name="info", description="スクリプトの詳細情報を表示するで")
@app_commands.describe(name="情報見たいスクリプト名")
@app_commands.autocomplete(name=name_autocomplete)
async def slash_info(interaction: discord.Interaction, name: str):
    name = name.lower()
    entry = scripts.get(name)
    if entry is None:
        await interaction.response.send_message("そんな名前のは登録されてへんわ。", ephemeral=True)
        return
    code = entry["code"]
    lines = code.count("\n") + 1
    chars = len(code)
    g = entry.get("group", "") or NO_GROUP_LABEL
    created = entry.get("created_at", "不明")
    updated = entry.get("updated_at", "不明")
    uses = entry.get("uses", 0)
    lock_status = []
    if is_restricted(name):
        lock_status.append("🔒 管理者専用")
    if is_locked(name):
        lock_status.append("🔐 パスワード保護")
    if not lock_status:
        lock_status.append("🔓 制限なし")
    embed = discord.Embed(title=f"📊 {name} の詳細", color=MATCHA_GREEN)
    embed.add_field(name="グループ", value=f"`{g}`", inline=True)
    embed.add_field(name="行数", value=f"{lines} 行", inline=True)
    embed.add_field(name="文字数", value=f"{chars} 文字", inline=True)
    embed.add_field(name="使用回数", value=f"{uses} 回", inline=True)
    embed.add_field(name="アクセス制限", value=" / ".join(lock_status), inline=False)
    embed.add_field(name="作成日時", value=created[:19].replace("T", " ") + " UTC", inline=False)
    embed.add_field(name="更新日時", value=updated[:19].replace("T", " ") + " UTC", inline=False)
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="export", description="全スクリプトをJSONファイルでエクスポートするで")
async def slash_export(interaction: discord.Interaction):
    if not scripts:
        await interaction.response.send_message("まだ何も保存されてへんで！", ephemeral=True)
        return
    payload = {"scripts": scripts, "groups": sorted(known_groups)}
    data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    file = discord.File(io.BytesIO(data), filename="matcha_scripts_export.json")
    await interaction.response.send_message(
        f"📦 {len(scripts)} 個のスクリプトをエクスポートしたで！", file=file, ephemeral=True
    )


@bot.tree.command(name="import", description="JSONファイルからスクリプトをインポートするで")
async def slash_import(interaction: discord.Interaction, file: discord.Attachment):
    if not file.filename.endswith(".json"):
        await interaction.response.send_message("JSONファイルを送ってな！", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    try:
        raw = await file.read()
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        await interaction.followup.send("JSONの読み込みに失敗したで。ファイル壊れてへん？", ephemeral=True)
        return
    if isinstance(data, dict) and "scripts" in data:
        incoming = _normalize_scripts_dict(data["scripts"])
        extra_groups = set(str(g) for g in data.get("groups", []) if str(g).strip())
    elif isinstance(data, dict):
        incoming = _normalize_scripts_dict(data)
        extra_groups = set()
    else:
        await interaction.followup.send("形式がおかしいで。エクスポートしたJSONを使ってな。", ephemeral=True)
        return
    added, skipped = 0, 0
    for k, v in incoming.items():
        if k in scripts:
            skipped += 1
        else:
            scripts[k] = v
            added += 1
            g = (v.get("group", "") or "").strip()
            if g:
                known_groups.add(g)
    known_groups.update(extra_groups)
    save_scripts()
    await interaction.followup.send(
        f"✅ インポート完了！追加: {added} 個 / スキップ（重複）: {skipped} 個",
        ephemeral=True,
    )


@bot.tree.command(name="set_admin_role", description="管理者ロールを追加するで（このロールがないと制限スクリプトは見れへん）")
@app_commands.describe(role="管理者として設定するロール")
@app_commands.checks.has_permissions(manage_guild=True)
async def slash_set_admin_role(interaction: discord.Interaction, role: discord.Role):
    gid = str(interaction.guild_id)
    current = admin_roles.get(gid, [])
    if str(role.id) in current:
        await interaction.response.send_message(f"⚠️ 「{role.name}」はもう管理者ロールに設定されてるで！", ephemeral=True)
        return
    current.append(str(role.id))
    admin_roles[gid] = current
    save_roles()
    await interaction.response.send_message(
        f"✅ 「{role.name}」を管理者ロールに設定したで！\n"
        f"このロールを持つメンバーが `/restrict` したスクリプトにアクセスできるで。",
        ephemeral=True,
    )

@slash_set_admin_role.error
async def set_admin_role_error(interaction: discord.Interaction, error):
    if isinstance(error, app_commands.MissingPermissions):
        await interaction.response.send_message("⚠️ サーバー管理権限が必要やで！", ephemeral=True)


@bot.tree.command(name="remove_admin_role", description="管理者ロールを解除するで")
@app_commands.describe(role="解除するロール")
@app_commands.checks.has_permissions(manage_guild=True)
async def slash_remove_admin_role(interaction: discord.Interaction, role: discord.Role):
    gid = str(interaction.guild_id)
    current = admin_roles.get(gid, [])
    if str(role.id) not in current:
        await interaction.response.send_message(f"「{role.name}」は管理者ロールに設定されてへんで。", ephemeral=True)
        return
    current.remove(str(role.id))
    if current:
        admin_roles[gid] = current
    else:
        admin_roles.pop(gid, None)
    save_roles()
    await interaction.response.send_message(f"🗑️ 「{role.name}」の管理者ロールを解除したで！", ephemeral=True)

@slash_remove_admin_role.error
async def remove_admin_role_error(interaction: discord.Interaction, error):
    if isinstance(error, app_commands.MissingPermissions):
        await interaction.response.send_message("⚠️ サーバー管理権限が必要やで！", ephemeral=True)


@bot.tree.command(name="admin_roles", description="設定中の管理者ロール一覧を表示するで")
async def slash_admin_roles(interaction: discord.Interaction):
    gid = str(interaction.guild_id)
    role_ids = admin_roles.get(gid, [])
    if not role_ids:
        await interaction.response.send_message(
            "管理者ロールは未設定やで。\n"
            "`/set_admin_role` で設定すると制限スクリプト機能が使えるで！",
            ephemeral=True,
        )
        return
    roles = []
    for rid in role_ids:
        r = interaction.guild.get_role(int(rid))
        roles.append(f"・{r.mention}" if r else f"・(削除済みロール: {rid})")
    embed = discord.Embed(
        title="👑 管理者ロール一覧",
        description="\n".join(roles),
        color=MATCHA_GREEN,
    )
    embed.set_footer(text="このロールを持つメンバーのみ🔒スクリプトを取得できるで")
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="restrict", description="スクリプトを管理者ロール専用にするで")
@app_commands.describe(name="制限するスクリプト名")
@app_commands.autocomplete(name=name_autocomplete)
async def slash_restrict(interaction: discord.Interaction, name: str):
    name = name.lower()
    if name not in scripts:
        await interaction.response.send_message("そんな名前のは登録されてへんわ。", ephemeral=True)
        return
    if not has_admin_role(interaction.user):
        await interaction.response.send_message("🚫 管理者ロールがないと設定できへんで！", ephemeral=True)
        return
    scripts[name]["restricted"] = True
    scripts[name]["updated_at"] = datetime.now(timezone.utc).isoformat()
    save_scripts()
    await interaction.response.send_message(
        f"🔒 「{name}」を管理者専用にしたで！\n管理者ロールを持つメンバーだけが取得できるで。",
        ephemeral=True,
    )


@bot.tree.command(name="unrestrict", description="スクリプトの管理者専用制限を解除するで")
@app_commands.describe(name="制限解除するスクリプト名")
@app_commands.autocomplete(name=name_autocomplete)
async def slash_unrestrict(interaction: discord.Interaction, name: str):
    name = name.lower()
    if name not in scripts:
        await interaction.response.send_message("そんな名前のは登録されてへんわ。", ephemeral=True)
        return
    if not has_admin_role(interaction.user):
        await interaction.response.send_message("🚫 管理者ロールがないと設定できへんで！", ephemeral=True)
        return
    scripts[name].pop("restricted", None)
    scripts[name]["updated_at"] = datetime.now(timezone.utc).isoformat()
    save_scripts()
    await interaction.response.send_message(f"🔓 「{name}」の管理者専用制限を解除したで！", ephemeral=True)


@bot.tree.command(name="lock", description="スクリプトにパスワードをかけるで")
@app_commands.describe(name="ロックするスクリプト名", password="設定するパスワード")
@app_commands.autocomplete(name=name_autocomplete)
async def slash_lock(interaction: discord.Interaction, name: str, password: str):
    name = name.lower()
    if name not in scripts:
        await interaction.response.send_message("そんな名前のは登録されてへんわ。", ephemeral=True)
        return
    if len(password) < 1:
        await interaction.response.send_message("パスワードは1文字以上にしてな！", ephemeral=True)
        return
    scripts[name]["password_hash"] = hash_pw(password)
    scripts[name]["updated_at"] = datetime.now(timezone.utc).isoformat()
    save_scripts()
    await interaction.response.send_message(
        f"🔐 「{name}」にパスワードをかけたで！\n`/get` で取得するときにパスワードが必要になるで。",
        ephemeral=True,
    )


@bot.tree.command(name="unlock", description="スクリプトのパスワードを解除するで")
@app_commands.describe(name="解除するスクリプト名", password="現在のパスワード")
@app_commands.autocomplete(name=name_autocomplete)
async def slash_unlock(interaction: discord.Interaction, name: str, password: str):
    name = name.lower()
    if name not in scripts:
        await interaction.response.send_message("そんな名前のは登録されてへんわ。", ephemeral=True)
        return
    if not is_locked(name):
        await interaction.response.send_message(f"「{name}」はパスワードかかってへんで！", ephemeral=True)
        return
    if not check_pw(name, password):
        await interaction.response.send_message("❌ パスワードが違うで！", ephemeral=True)
        return
    scripts[name].pop("password_hash", None)
    scripts[name]["updated_at"] = datetime.now(timezone.utc).isoformat()
    save_scripts()
    await interaction.response.send_message(f"🔓 「{name}」のパスワードを解除したで！", ephemeral=True)


@bot.tree.command(name="notify_channel", description="スクリプト更新通知を送るチャンネルを設定・解除するで")
@app_commands.describe(channel="通知を送るチャンネル（省略したら解除）")
@app_commands.checks.has_permissions(manage_guild=True)
async def slash_notify_channel(interaction: discord.Interaction, channel: discord.TextChannel = None):
    gid = str(interaction.guild_id)
    if channel is None:
        notify_channels.pop(gid, None)
        save_notify()
        await interaction.response.send_message("🔕 通知チャンネルを解除したで！", ephemeral=True)
        return
    notify_channels[gid] = str(channel.id)
    save_notify()
    embed = discord.Embed(
        title="🔔 通知チャンネル設定完了",
        description=f"{channel.mention} にスクリプトの更新通知を送るで！\n\n"
                    "通知されるイベント：\n"
                    "・✅ スクリプト保存\n"
                    "・✏️ スクリプト編集\n"
                    "・🗑️ スクリプト削除\n"
                    "・🔤 スクリプト名変更\n"
                    "・📂 グループ変更",
        color=MATCHA_GREEN,
    )
    await interaction.response.send_message(embed=embed, ephemeral=True)
    await send_notify(interaction.guild_id, discord.Embed(
        title="🔔 通知チャンネル設定完了！",
        description=f"ここにまっちゃBotのスクリプト更新通知が届くで！",
        color=MATCHA_GREEN,
    ))

@slash_notify_channel.error
async def notify_channel_error(interaction: discord.Interaction, error):
    if isinstance(error, app_commands.MissingPermissions):
        await interaction.response.send_message("⚠️ サーバー管理権限が必要やで！", ephemeral=True)


@bot.tree.command(name="history", description="スクリプトを最近誰が見たか履歴を表示するで")
@app_commands.describe(name="履歴を見たいスクリプト名")
@app_commands.autocomplete(name=name_autocomplete)
async def slash_history(interaction: discord.Interaction, name: str):
    name = name.lower()
    entry = scripts.get(name)
    if entry is None:
        await interaction.response.send_message("そんな名前のは登録されてへんわ。", ephemeral=True)
        return
    history = entry.get("access_history", [])
    if not history:
        await interaction.response.send_message(f"「{name}」はまだ誰も見てへんで！", ephemeral=True)
        return
    embed = discord.Embed(
        title=f"📋 「{name}」の閲覧履歴（直近{len(history)}件）",
        color=MATCHA_GREEN,
    )
    lines = []
    for record in reversed(history[-10:]):
        user = record.get("user", "不明")
        at = record.get("at", "")[:16].replace("T", " ")
        lines.append(f"・**{user}** — {at} UTC")
    embed.description = "\n".join(lines)
    embed.set_footer(text=f"合計使用回数: {int(entry.get('uses', 0))} 回")
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="ranking", description="使用回数Top10のスクリプトを表示するで")
@app_commands.describe(group="このグループ内でランキング（任意）")
@app_commands.autocomplete(group=group_autocomplete)
async def slash_ranking(interaction: discord.Interaction, group: str = None):
    if not scripts:
        await interaction.response.send_message("まだ何も保存されてへんで！", ephemeral=True)
        return
    target = (group or "").strip() if group else None
    pool = {
        n: v for n, v in scripts.items()
        if target is None or (v.get("group", "") or "") == target
    }
    if not pool:
        await interaction.response.send_message(f"グループ「{target}」には何も入ってへんで！", ephemeral=True)
        return
    ranked = sorted(pool.items(), key=lambda x: int(x[1].get("uses", 0)), reverse=True)[:10]
    title = "🏆 使用回数ランキング Top10"
    if target:
        title += f"（グループ：{target}）"
    embed = discord.Embed(title=title, color=MATCHA_GREEN)
    medals = ["🥇", "🥈", "🥉"]
    lines = []
    for i, (name, entry) in enumerate(ranked):
        medal = medals[i] if i < 3 else f"`{i+1}.`"
        g = entry.get("group", "") or ""
        group_label = f" [{g}]" if g else ""
        uses = int(entry.get("uses", 0))
        lines.append(f"{medal} **{name}**{group_label} — {uses} 回")
    embed.description = "\n".join(lines) if lines else "まだ使用記録がないで！"
    embed.set_footer(text="`/get` でスクリプトを取得できるで！")
    await interaction.response.send_message(embed=embed)


# ============================================================
# Keep-alive HTTP server for Cron-job.org
# ============================================================

async def handle_ping(request):
    return web.Response(text="🍵 まっちゃBot is alive!", content_type="text/plain")

async def start_web_server():
    # Replit VM本番環境のみスキップ（REPL_IDで判定）
    if os.environ.get("REPL_ID") and os.environ.get("NODE_ENV") == "production":
        print("🌐 Replit VM本番環境：Keep-aliveサーバーはスキップ")
        return
    port = int(os.environ.get("PORT", 8000))
    app_web = web.Application()
    app_web.router.add_get("/", handle_ping)
    app_web.router.add_get("/ping", handle_ping)
    runner = web.AppRunner(app_web)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    print(f"🌐 Keep-alive サーバー起動！ port={port}")


async def main():
    await start_web_server()
    await bot.start(TOKEN)

if __name__ == "__main__":
    asyncio.run(main())
