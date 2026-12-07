import os
import re
import io
import json
import sqlite3
import datetime
import asyncio
import aiohttp
import secrets
import random
import matplotlib.pyplot as plt
import discord
from discord import app_commands
from discord.ext import commands, tasks
from dotenv import load_dotenv

# Load variables from the .env file
load_dotenv()
DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")

# --- BOT OWNER USER ID (Replace with your actual Discord User ID) ---
BOT_OWNER_ID = 1485768250963787911

# --- VERSION TRACKING ---
BOT_VERSION = "SPEAKEASY-4.7"
LAST_UPDATE_DATE = "2026-12-06"

intents = discord.Intents.default()
intents.message_content = True
intents.guilds = True
intents.members = True
intents.bans = True

class ValUBot(commands.Bot):
    def __init__(self):
        super().__init__(command_prefix="!", intents=intents)

    async def setup_hook(self):
        self.add_view(PublicTradeVotingView(sub_id=0))
        self.add_view(TradeTicketView(creator_id=0, target_id=0))
        self.add_view(LFBoardView(listings=[], guild_id=0))
        self.add_view(SingleSkinVoteView(skin_name="", direction="", ends_at=datetime.datetime.now()))
        self.add_view(CompareSkinVoteView(skin1="", skin2="", ends_at=datetime.datetime.now()))
        self.add_view(ReferenceMessageView())

bot = ValUBot()

# Database Setup
conn = sqlite3.connect("dino_values.db")
c = conn.cursor()

# --- LICENSING, PERMISSIONS & LINKING TABLES ---
c.execute('''CREATE TABLE IF NOT EXISTS guild_licenses 
             (guild_id INTEGER PRIMARY KEY, licensed_at TEXT, expires_at TEXT, is_active INTEGER DEFAULT 1)''')
c.execute('''CREATE TABLE IF NOT EXISTS temp_keys 
             (key TEXT PRIMARY KEY, generated_by INTEGER, expires_at TEXT)''')
c.execute('''CREATE TABLE IF NOT EXISTS server_links 
             (id INTEGER PRIMARY KEY AUTOINCREMENT, source_guild_id INTEGER, target_guild_id INTEGER, feature_type TEXT)''')
c.execute('''CREATE TABLE IF NOT EXISTS link_tokens 
             (token TEXT PRIMARY KEY, source_guild_id INTEGER, feature_type TEXT, expires_at TEXT)''')
c.execute('''CREATE TABLE IF NOT EXISTS role_permissions 
             (guild_id INTEGER, role_id INTEGER, permission TEXT, PRIMARY KEY (guild_id, role_id, permission))''')

# --- CORE TABLES (Isolated by guild_id, supporting numeric ranges) ---
c.execute('''CREATE TABLE IF NOT EXISTS skins 
             (guild_id INTEGER, name TEXT, set_min REAL, set_max REAL, voted_min REAL, voted_max REAL, demand TEXT, category TEXT DEFAULT 'Uncategorized', PRIMARY KEY (guild_id, name))''')
c.execute('''CREATE TABLE IF NOT EXISTS category_order 
             (guild_id INTEGER, category TEXT, position INTEGER, PRIMARY KEY (guild_id, category))''')
c.execute('''CREATE TABLE IF NOT EXISTS history 
             (guild_id INTEGER, name TEXT, set_min REAL, set_max REAL, voted_min REAL, voted_max REAL, date TEXT)''')
c.execute('''CREATE TABLE IF NOT EXISTS skin_aliases 
             (guild_id INTEGER, alias TEXT, skin_name TEXT, PRIMARY KEY (guild_id, alias))''')
c.execute('''CREATE TABLE IF NOT EXISTS votes 
             (id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER, sub_id INTEGER, user_id INTEGER, skin_name TEXT, vote_type TEXT, impact_value REAL)''')
c.execute('''CREATE TABLE IF NOT EXISTS role_impacts 
             (guild_id INTEGER, role_id INTEGER, impact_value REAL, PRIMARY KEY (guild_id, role_id))''')

# --- SETTING TABLES ---
c.execute('''CREATE TABLE IF NOT EXISTS wfl_settings 
             (guild_id INTEGER PRIMARY KEY, wfl_channel_id INTEGER)''')
c.execute('''CREATE TABLE IF NOT EXISTS poll_settings 
             (guild_id INTEGER PRIMARY KEY, poll_channel_id INTEGER)''')
c.execute('''CREATE TABLE IF NOT EXISTS lf_settings 
             (guild_id INTEGER PRIMARY KEY, lf_channel_id INTEGER, message_id INTEGER)''')
c.execute('''CREATE TABLE IF NOT EXISTS lf_listings 
             (id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER, user_id INTEGER, username TEXT, have_text TEXT, looking_text TEXT, extra_text TEXT, expires_at TEXT)''')
c.execute('''CREATE TABLE IF NOT EXISTS valuelist_settings 
             (guild_id INTEGER PRIMARY KEY, channel_id INTEGER, message_id INTEGER, message_ids TEXT)''')
c.execute('''CREATE TABLE IF NOT EXISTS valuereference_settings 
             (guild_id INTEGER PRIMARY KEY, channel_id INTEGER)''')
c.execute('''CREATE TABLE IF NOT EXISTS tsub_settings 
             (guild_id INTEGER PRIMARY KEY, pub_channel_id INTEGER, priv_channel_id INTEGER)''')
c.execute('''CREATE TABLE IF NOT EXISTS vote_role_settings 
             (guild_id INTEGER PRIMARY KEY, role_id INTEGER)''')
c.execute('''CREATE TABLE IF NOT EXISTS blacklist_role_settings 
             (guild_id INTEGER PRIMARY KEY, role_id INTEGER)''')
c.execute('''CREATE TABLE IF NOT EXISTS trade_submissions 
             (id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER, submitter_id INTEGER, submitter_name TEXT, image_url TEXT, status TEXT, weight REAL, created_at TEXT)''')
c.execute('''CREATE TABLE IF NOT EXISTS trade_user_settings 
             (user_id INTEGER PRIMARY KEY, allow_trades INTEGER DEFAULT 1)''')
c.execute('''CREATE TABLE IF NOT EXISTS trade_blocks 
             (user_id INTEGER, blocked_user_id INTEGER, PRIMARY KEY (user_id, blocked_user_id))''')
c.execute('''CREATE TABLE IF NOT EXISTS active_trades 
             (channel_id INTEGER PRIMARY KEY, message_id INTEGER, user1_id INTEGER, user2_id INTEGER, user1_offers TEXT, user2_offers TEXT)''')

# Automatic migration for legacy databases lacking message_ids or range columns
try:
    c.execute("ALTER TABLE valuelist_settings ADD COLUMN message_ids TEXT;")
except sqlite3.OperationalError:
    pass
try:
    c.execute("ALTER TABLE skins ADD COLUMN set_min REAL;")
    c.execute("ALTER TABLE skins ADD COLUMN set_max REAL;")
    c.execute("ALTER TABLE skins ADD COLUMN voted_min REAL;")
    c.execute("ALTER TABLE skins ADD COLUMN voted_max REAL;")
    c.execute("ALTER TABLE history ADD COLUMN set_min REAL;")
    c.execute("ALTER TABLE history ADD COLUMN set_max REAL;")
    c.execute("ALTER TABLE history ADD COLUMN voted_min REAL;")
    c.execute("ALTER TABLE history ADD COLUMN voted_max REAL;")
except sqlite3.OperationalError:
    pass
conn.commit()

# --- HELPER FUNCTIONS, LICENSE & ACCESS CHECKERS ---
def is_guild_licensed(guild_id: int) -> bool:
    c.execute("SELECT is_active, expires_at FROM guild_licenses WHERE guild_id = ?", (guild_id,))
    row = c.fetchone()
    if not row:
        return False
    is_active, expires_at = row
    if is_active == 0:
        return False
    if expires_at and datetime.datetime.now().isoformat() > expires_at:
        return False
    return True

async def check_license_predicate(interaction: discord.Interaction) -> bool:
    if not interaction.guild:
        return False
    if not is_guild_licensed(interaction.guild.id):
        await interaction.response.send_message("❌ This server's license is missing or has been revoked! Ask the server owner to run `/key [key]` to unlock the bot.", ephemeral=True)
        return False
    return True

def has_bot_permission(guild: discord.Guild, member: discord.Member, required_perm: str) -> bool:
    if not guild or not member:
        return False
    if member.id == guild.owner_id:
        return True
    role_ids = [r.id for r in member.roles]
    if not role_ids:
        return False
    placeholders = ",".join("?" for _ in role_ids)
    query = f"SELECT 1 FROM role_permissions WHERE guild_id = ? AND role_id IN ({placeholders}) AND permission IN (?, 'All')"
    c.execute(query, [guild.id] + role_ids + [required_perm])
    return c.fetchone() is not None

async def check_access_predicate(interaction: discord.Interaction, required_perm: str) -> bool:
    if not await check_license_predicate(interaction):
        return False
    if not has_bot_permission(interaction.guild, interaction.user, required_perm):
        await interaction.response.send_message(
            f"❌ Access Denied: Only the **Server Owner** or roles granted the `{required_perm}` (or `All`) permission via `/accessrole` can use this command.",
            ephemeral=True
        )
        return False
    return True

def get_effective_guild_id(guild_id: int, feature_type: str) -> int:
    c.execute("SELECT source_guild_id FROM server_links WHERE target_guild_id = ? AND feature_type = ?", (guild_id, feature_type))
    row = c.fetchone()
    return row[0] if row else guild_id

def has_vote_role(guild: discord.Guild, member: discord.Member) -> tuple[bool, int | None]:
    if not guild or not member:
        return False, None
    eff_guild_id = get_effective_guild_id(guild.id, "ValuePolls")
    c.execute("SELECT role_id FROM vote_role_settings WHERE guild_id = ?", (eff_guild_id,))
    row = c.fetchone()
    if not row or not row[0]:
        return True, None
    required_role_id = row[0]
    if member.id == guild.owner_id:
        return True, required_role_id
    if any(r.id == required_role_id for r in member.roles):
        return True, required_role_id
    return False, required_role_id

def get_member_vote_weight(guild: discord.Guild, member: discord.Member) -> float:
    if not guild or not member:
        return 1.0
    role_ids = [r.id for r in member.roles]
    if not role_ids:
        return 1.0
    placeholders = ",".join("?" for _ in role_ids)
    c.execute(f"SELECT MAX(impact_value) FROM role_impacts WHERE guild_id = ? AND role_id IN ({placeholders})", [guild.id] + role_ids)
    row = c.fetchone()
    if row and row[0] is not None:
        return float(row[0])
    return 1.0

def parse_value_input(val_input: str) -> tuple[float, float]:
    clean_str = str(val_input).strip().replace(",", "")
    if "-" in clean_str:
        parts = clean_str.split("-", 1)
        try:
            low = float(parts[0].strip())
            high = float(parts[1].strip())
            return (min(low, high), max(low, high))
        except ValueError:
            pass
    try:
        single = float(clean_str)
        return (single, single)
    except ValueError:
        return (0.0, 0.0)

def format_value_display(min_val: float, max_val: float) -> str:
    if min_val == max_val:
        return f"`{min_val}`"
    return f"`{min_val} - {max_val}`"

def parse_demand_value(demand_str: str) -> float:
    if not demand_str:
        return 4.0
    clean_str = demand_str.lower().strip()
    if "/" in clean_str:
        try:
            parts = clean_str.split("/")
            numerator = float(parts[0].strip())
            denominator = float(parts[1].strip())
            if denominator > 0:
                return round((numerator / denominator) * 8.0, 1)
        except ValueError:
            pass
    word_map = {"very low": 1.0, "low": 2.5, "medium": 4.0, "mid": 4.0, "high": 6.0, "very high": 8.0}
    if clean_str in word_map:
        return word_map[clean_str]
    try:
        return float(clean_str)
    except ValueError:
        return 4.0

def calculate_offer_stats(guild_id: int, skin_list: list):
    if not skin_list:
        return "(0.0)", "(0.0)", "0.0/8"
    eff_id = get_effective_guild_id(guild_id, "ValueList")
    min_set_total = 0.0
    max_set_total = 0.0
    min_voted_total = 0.0
    max_voted_total = 0.0
    demand_sum = 0.0
    valid_count = 0
    for skin_key in skin_list:
        c.execute("SELECT set_min, set_max, voted_min, voted_max, demand FROM skins WHERE guild_id = ? AND name = ?", (eff_id, skin_key))
        row = c.fetchone()
        if row:
            min_set_total += (row[0] if row[0] is not None else 0.0)
            max_set_total += (row[1] if row[1] is not None else row[0] if row[0] is not None else 0.0)
            min_voted_total += (row[2] if row[2] is not None else 0.0)
            max_voted_total += (row[3] if row[3] is not None else row[2] if row[2] is not None else 0.0)
            demand_sum += parse_demand_value(row[4])
            valid_count += 1
    if valid_count == 0:
        return "(0.0)", "(0.0)", "0.0/8"
    avg_demand = round(demand_sum / valid_count, 1)
    
    set_str = f"`{round(min_set_total, 1)}`" if min_set_total == max_set_total else f"`{round(min_set_total, 1)} - {round(max_set_total, 1)}`"
    voted_str = f"`{round(min_voted_total, 1)}`" if min_voted_total == max_voted_total else f"`{round(min_voted_total, 1)} - {round(max_voted_total, 1)}`"
    return set_str, voted_str, f"{avg_demand}/8"

def build_trade_offer_embed(guild: discord.Guild, user1_id: int, user2_id: int, user1_offers: list, user2_offers: list):
    u1 = guild.get_member(user1_id)
    u2 = guild.get_member(user2_id)
    u1_name = u1.display_name if u1 else "Player 1"
    u2_name = u2.display_name if u2 else "Player 2"
    u1_set, u1_voted, u1_demand = calculate_offer_stats(guild.id, user1_offers)
    u2_set, u2_voted, u2_demand = calculate_offer_stats(guild.id, user2_offers)
    u1_items_str = "\n".join([f"• {s.title()}" for s in user1_offers]) if user1_offers else "*No items added yet*"
    u2_items_str = "\n".join([f"• {s.title()}" for s in user2_offers]) if user2_offers else "*No items added yet*"
    embed = discord.Embed(title="⚖️ Live Trade Offer Calculator", description="Use `/addoffer` and `/removeoffer` to update your side of the trade.", color=discord.Color.blurple())
    u1_field = f"🛡️ **Total Set Value:** {u1_set}\n🗳️ **Total Voted Value:** {u1_voted}\n📊 **Average Demand:** `{u1_demand}`\n───────────────\n{u1_items_str}"
    u2_field = f"🛡️ **Total Set Value:** {u2_set}\n🗳️ **Total Voted Value:** {u2_voted}\n📊 **Average Demand:** `{u2_demand}`\n───────────────\n{u2_items_str}"
    embed.add_field(name=f"🟢 {u1_name}'s Offer", value=u1_field, inline=True)
    embed.add_field(name=f"🔵 {u2_name}'s Offer", value=u2_field, inline=True)
    return embed

def resolve_skin(guild_id: int, name_input: str) -> tuple[str, list[str]]:
    eff_id = get_effective_guild_id(guild_id, "ValueList")
    key = name_input.lower().strip()
    c.execute("SELECT skin_name FROM skin_aliases WHERE guild_id = ? AND alias = ?", (eff_id, key))
    row = c.fetchone()
    if row:
        return row[0], []
    c.execute("SELECT name FROM skins WHERE guild_id = ? AND name = ?", (eff_id, key))
    if c.fetchone():
        return key, []
    c.execute("SELECT name FROM skins WHERE guild_id = ?", (eff_id,))
    all_skins = [r[0] for r in c.fetchall()]
    matches = [s for s in all_skins if key in s]
    if len(matches) == 1:
        return matches[0], []
    elif len(matches) > 1:
        return "", matches
    return key, []

def parse_bulk_skin_messages(content: str, embeds: list) -> list[tuple[str, float, float, str, str]]:
    text_to_parse = content
    if not text_to_parse and embeds:
        emb = embeds[0]
        text_to_parse = f"{emb.title or ''}\n{emb.description or ''}\n" + "\n".join([f"{f.name}: {f.value}" for f in emb.fields])

    if not text_to_parse:
        return []

    lines = [line.strip() for line in text_to_parse.split('\n') if line.strip()]
    parsed_skins = []

    has_labels = any(
        l.lower().startswith("skin:") or l.lower().startswith("item:") or l.lower().startswith("name:") or
        l.lower().startswith("value:") or l.lower().startswith("set value:") or
        l.lower().startswith("demand:") or
        l.lower().startswith("tier:") or l.lower().startswith("category:") or l.lower().startswith("cat:")
        for l in lines
    )

    if has_labels:
        current_skin, current_min, current_max, current_demand, current_tier = None, None, None, None, None
        for line in lines:
            lower_line = line.lower()
            if lower_line.startswith("skin:") or lower_line.startswith("item:") or lower_line.startswith("name:"):
                if current_skin and current_min is not None:
                    parsed_skins.append((current_skin, current_min, current_max, current_demand or "8/8", current_tier or "Uncategorized"))
                    current_skin, current_min, current_max, current_demand, current_tier = None, None, None, None, None
                current_skin = line.split(":", 1)[1].strip().lower()
            elif lower_line.startswith("value:") or lower_line.startswith("set value:"):
                val_raw = line.split(":", 1)[1].strip()
                current_min, current_max = parse_value_input(val_raw)
            elif lower_line.startswith("demand:"):
                current_demand = line.split(":", 1)[1].strip()
            elif lower_line.startswith("tier:") or lower_line.startswith("category:") or lower_line.startswith("cat:"):
                current_tier = line.split(":", 1)[1].strip()

        if current_skin and current_min is not None:
            parsed_skins.append((current_skin, current_min, current_max, current_demand or "8/8", current_tier or "Uncategorized"))
    else:
        i = 0
        while i < len(lines):
            if i + 1 < len(lines):
                skin_name = lines[i].lower()
                try:
                    val_min, val_max = parse_value_input(lines[i+1])
                    demand = lines[i+2] if i + 2 < len(lines) else "8/8"
                    tier = lines[i+3] if i + 3 < len(lines) else "Uncategorized"
                    parsed_skins.append((skin_name, val_min, val_max, demand, tier))
                    i += 4
                except ValueError:
                    i += 1
            else:
                break

    return parsed_skins

async def apply_reference_reaction(message: discord.Message, valid_count: int):
    target_emoji = "✅" if valid_count > 0 else "❌"
    try:
        for reaction in message.reactions:
            if reaction.me and str(reaction.emoji) != target_emoji:
                await message.remove_reaction(reaction.emoji, bot.user)
        if target_emoji not in [str(r.emoji) for r in message.reactions if r.me]:
            await message.add_reaction(target_emoji)
    except Exception:
        pass

async def scan_reference_channel(guild: discord.Guild, channel: discord.TextChannel) -> tuple[int, int, int]:
    eff_id = get_effective_guild_id(guild.id, "ValueList")
    count_added = 0
    count_updated = 0
    scanned_skins = set()

    async for message in channel.history(limit=500):
        if message.author.bot and message.author.id == bot.user.id:
            if not message.components:
                try:
                    await message.edit(view=ReferenceMessageView())
                except Exception:
                    pass
        
        extracted_skins = parse_bulk_skin_messages(message.content, message.embeds)
        await apply_reference_reaction(message, len(extracted_skins))

        for skin_name, v_min, v_max, demand, tier in extracted_skins:
            if skin_name and v_min is not None:
                scanned_skins.add(skin_name)
                c.execute("SELECT voted_min, voted_max FROM skins WHERE guild_id = ? AND name = ?", (eff_id, skin_name))
                existing = c.fetchone()
                voted_min = existing[0] if existing and existing[0] is not None else v_min
                voted_max = existing[1] if existing and existing[1] is not None else v_max
                
                today = datetime.date.today().strftime("%Y-%m-%d")
                c.execute("REPLACE INTO skins (guild_id, name, set_min, set_max, voted_min, voted_max, demand, category) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                          (eff_id, skin_name, v_min, v_max, voted_min, voted_max, demand, tier))
                c.execute("INSERT INTO history (guild_id, name, set_min, set_max, voted_min, voted_max, date) VALUES (?, ?, ?, ?, ?, ?, ?)",
                          (eff_id, skin_name, v_min, v_max, voted_min, voted_max, today))
                if existing:
                    count_updated += 1
                else:
                    count_added += 1

    c.execute("SELECT name FROM skins WHERE guild_id = ?", (eff_id,))
    db_skins = [row[0] for row in c.fetchall()]
    orphaned_skins = [s for s in db_skins if s not in scanned_skins]
    
    if orphaned_skins:
        placeholders = ",".join("?" for _ in orphaned_skins)
        c.execute(f"DELETE FROM skins WHERE guild_id = ? AND name IN ({placeholders})", [eff_id] + orphaned_skins)
        c.execute(f"DELETE FROM history WHERE guild_id = ? AND name IN ({placeholders})", [eff_id] + orphaned_skins)

    conn.commit()
    return count_added, count_updated, len(orphaned_skins)

# --- INTERACTIVE REFERENCE MESSAGE VIEW & MODAL ---
class ReferenceEditModal(discord.ui.Modal, title="Edit Reference Skin Entry"):
    content_input = discord.ui.TextInput(
        label="Skin Data (Standard Format)",
        style=discord.TextStyle.paragraph,
        placeholder="Skin\nValue Range\nDemand\nTier",
        required=True,
        max_length=2000
    )

    def __init__(self, message: discord.Message):
        super().__init__()
        self.message = message
        self.content_input.default = message.content

    async def on_submit(self, interaction: discord.Interaction):
        if not await check_license_predicate(interaction):
            return
        if not has_bot_permission(interaction.guild, interaction.user, "ValueEdits") and interaction.user.id != interaction.guild.owner_id:
            await interaction.response.send_message("❌ You lack permission to edit reference entries.", ephemeral=True)
            return

        new_content = self.content_input.value
        extracted_skins = parse_bulk_skin_messages(new_content, [])
        if not extracted_skins:
            await interaction.response.send_message("❌ Invalid format! Could not parse any skins from your input.", ephemeral=True)
            return

        eff_id = get_effective_guild_id(interaction.guild.id, "ValueList")

        old_skins = parse_bulk_skin_messages(self.message.content, self.message.embeds)
        for skin_name, _, _, _, _ in old_skins:
            c.execute("DELETE FROM skins WHERE guild_id = ? AND name = ?", (eff_id, skin_name))
            c.execute("DELETE FROM history WHERE guild_id = ? AND name = ?", (eff_id, skin_name))

        today = datetime.date.today().strftime("%Y-%m-%d")
        for skin_name, v_min, v_max, demand, tier in extracted_skins:
            c.execute("SELECT voted_min, voted_max FROM skins WHERE guild_id = ? AND name = ?", (eff_id, skin_name))
            existing = c.fetchone()
            v_min_voted = existing[0] if existing and existing[0] is not None else v_min
            v_max_voted = existing[1] if existing and existing[1] is not None else v_max
            c.execute("REPLACE INTO skins (guild_id, name, set_min, set_max, voted_min, voted_max, demand, category) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                      (eff_id, skin_name, v_min, v_max, v_min_voted, v_max_voted, demand, tier))
            c.execute("INSERT INTO history (guild_id, name, set_min, set_max, voted_min, voted_max, date) VALUES (?, ?, ?, ?, ?, ?, ?)",
                      (eff_id, skin_name, v_min, v_max, v_min_voted, v_max_voted, today))
        conn.commit()

        formatted_lines = []
        for skin_name, v_min, v_max, demand, tier in extracted_skins:
            val_str = f"{int(v_min) if v_min.is_integer() else v_min} - {int(v_max) if v_max.is_integer() else v_max}" if v_min != v_max else str(int(v_min) if v_min.is_integer() else v_min)
            formatted_lines.extend([skin_name.title(), val_str, demand, tier])
        new_text = "\n".join(formatted_lines)

        try:
            await self.message.edit(content=new_text, view=ReferenceMessageView())
        except Exception as e:
            print(f"[ERROR] Failed to edit reference message: {e}")

        await update_valuelist_board(interaction.guild)
        await interaction.response.send_message("✅ Reference entry updated successfully!", ephemeral=True)

class ReferenceMessageView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="✏️ Edit", style=discord.ButtonStyle.primary, custom_id="ref_edit_btn")
    async def edit_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(ReferenceEditModal(interaction.message))

    @discord.ui.button(label="🗑️ Delete", style=discord.ButtonStyle.red, custom_id="ref_delete_btn")
    async def delete_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await check_license_predicate(interaction):
            return
        if not has_bot_permission(interaction.guild, interaction.user, "ValueEdits") and interaction.user.id != interaction.guild.owner_id:
            await interaction.response.send_message("❌ You lack permission to delete reference entries.", ephemeral=True)
            return

        extracted_skins = parse_bulk_skin_messages(interaction.message.content, interaction.message.embeds)
        eff_id = get_effective_guild_id(interaction.guild.id, "ValueList")
        
        for skin_name, _, _, _, _ in extracted_skins:
            c.execute("DELETE FROM skins WHERE guild_id = ? AND name = ?", (eff_id, skin_name))
            c.execute("DELETE FROM history WHERE guild_id = ? AND name = ?", (eff_id, skin_name))
        conn.commit()

        try:
            await interaction.message.delete()
        except Exception:
            pass

        await update_valuelist_board(interaction.guild)
        await interaction.response.send_message("🗑️ Reference entry deleted and skins removed.", ephemeral=True)

# --- BOT OWNER & NON-OWNER CONVERSATIONAL MODERATION POOLS ---
owner_listening_windows = {}
non_owner_listening_windows = {}

# Load system dictionary if available on Linux/Mac host, otherwise use fallback
SYSTEM_WORDS = []
if os.path.exists("/usr/share/dict/words"):
    try:
        with open("/usr/share/dict/words", "r", encoding="utf-8") as f:
            SYSTEM_WORDS = [w.strip().lower() for w in f if w.strip().isalpha() and 3 <= len(w.strip()) <= 12]
    except Exception:
        pass

FALLBACK_WORDS = [
    "photosynthesis", "spatula", "flibbertigibbet", "kumquat", "dodecahedron",
    "bamboozled", "platypus", "toaster", "defenestrate", "onomatopoeia",
    "kerfuffle", "waffle", "gargoyle", "shenanigans", "discombobulate",
    "rutabaga", "persimmon", "brouhaha", "lollygag", "snickerdoodle"
]

async def get_random_english_word() -> str:
    if SYSTEM_WORDS:
        return random.choice(SYSTEM_WORDS)
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get("https://random-word-api.herokuapp.com/word", timeout=3) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    if data and isinstance(data, list):
                        return data[0].lower()
    except Exception:
        pass
    return random.choice(FALLBACK_WORDS)

INTRO_RESPONSES = [
    "yeah?", "what", "huh", "que?", "si?", "sir?", "what u want", "wsp",
    "yo", "sup", "talk to me", "what's up?", "yeah, what's good?", "you called?",
    "present", "listening", "go ahead", "i'm here", "shoot", "what do you need?",
    "hm?", "yes?", "reporting for duty", "what's on your mind?", "talk to your bot",
    "ready when you are", "whatcha need?", "i'm listening", "state your business", "need something?"
]

COMPLETION_RESPONSES = [
    "done", "all done", "completed", "executed", "say less", "on it", "ok", "bet",
    "alright", "gotchu", "got it", "handled", "consider it done", "easy",
    "working on it... boom, done", "locked in", "piece of cake", "sorted", "finished",
    "took care of it", "ready", "executed successfully", "you got it", "that's done",
    "moving on", "clean and crisp", "delivered", "mission accomplished", "wrapped up", "all set"
]

NVM_RESPONSES = [
    "damn ok", "alr", "bro 💀", "smh", "this guy", "fine then", "ok whatever",
    "whatever", "bet", "ghosted", "my bad", "guess not"
]

class ModConfirmView(discord.ui.View):
    def __init__(self, action: str, target: discord.Member | discord.User | str, duration_mins: int = 10):
        super().__init__(timeout=60)
        self.action = action
        self.target = target
        self.duration_mins = duration_mins

    @discord.ui.button(label="YES", style=discord.ButtonStyle.green)
    async def confirm_yes(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != BOT_OWNER_ID:
            await interaction.response.send_message("❌ Not for you.", ephemeral=True)
            return

        try:
            msg_text = random.choice(COMPLETION_RESPONSES)
            if self.action == "mute":
                until = discord.utils.utcnow() + datetime.timedelta(minutes=self.duration_mins)
                await self.target.timeout(until, reason=f"Muted by Bot Owner ({interaction.user})")
                await interaction.response.edit_message(
                    content=f"✅ {msg_text} (Muted {self.target.mention} for {self.duration_mins}m)",
                    view=None
                )
            elif self.action == "unmute":
                await self.target.timeout(None, reason=f"Unmuted by Bot Owner ({interaction.user})")
                await interaction.response.edit_message(
                    content=f"✅ {msg_text} (Unmuted {self.target.mention})",
                    view=None
                )
            elif self.action == "kick":
                await self.target.kick(reason=f"Kicked by Bot Owner ({interaction.user})")
                await interaction.response.edit_message(
                    content=f"✅ {msg_text} (Kicked {self.target.mention})",
                    view=None
                )
            elif self.action == "ban":
                await self.target.ban(reason=f"Banned by Bot Owner ({interaction.user})", delete_message_days=0)
                await interaction.response.edit_message(
                    content=f"✅ {msg_text} (Banned {self.target.mention})",
                    view=None
                )
            elif self.action == "unban":
                await interaction.guild.unban(self.target, reason=f"Unbanned by Bot Owner ({interaction.user})")
                name_str = getattr(self.target, "name", str(self.target))
                await interaction.response.edit_message(
                    content=f"✅ {msg_text} (Unbanned **{name_str}**)",
                    view=None
                )
        except discord.Forbidden:
            await interaction.response.edit_message(
                content=f"❌ I lack permissions or role hierarchy to execute {self.action}.",
                view=None
            )
        except Exception as e:
            await interaction.response.edit_message(
                content=f"❌ Failed to execute {self.action}: `{e}`",
                view=None
            )

    @discord.ui.button(label="NO", style=discord.ButtonStyle.red)
    async def confirm_no(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != BOT_OWNER_ID:
            await interaction.response.send_message("❌ Not for you.", ephemeral=True)
            return
        await interaction.response.edit_message(content="❌ Action cancelled.", view=None)


class ModTriggerView(discord.ui.View):
    def __init__(self, action: str, target: discord.Member | discord.User | str, duration_mins: int = 10):
        super().__init__(timeout=60)
        self.action = action
        self.target = target
        self.duration_mins = duration_mins

    @discord.ui.button(label="Confirm Action", style=discord.ButtonStyle.secondary)
    async def open_ephemeral_confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != BOT_OWNER_ID:
            await interaction.response.send_message("❌ Only the bot owner can use this.", ephemeral=True)
            return

        button.disabled = True
        await interaction.message.edit(view=self)

        label_extra = f" ({self.duration_mins}m)" if self.action == "mute" else ""
        target_display = self.target.mention if isinstance(self.target, (discord.Member, discord.User)) else f"**{self.target}**"
        confirm_view = ModConfirmView(self.action, self.target, self.duration_mins)
        await interaction.response.send_message(
            content=f"Confirm **{self.action}{label_extra}** on {target_display}?",
            view=confirm_view,
            ephemeral=True
        )

@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild:
        await bot.process_commands(message)
        return

    # --- 1. BOT OWNER CONVERSATIONAL MODERATION ---
    if message.author.id == BOT_OWNER_ID:
        win_key = (message.guild.id, message.channel.id)
        lower_content = message.content.lower()

        # Check for nvm / nevermind
        if re.search(r'\b(nvm|nevermind)\b', lower_content):
            if win_key in owner_listening_windows:
                del owner_listening_windows[win_key]
            nvm_reply = random.choice(NVM_RESPONSES)
            await message.channel.send(nvm_reply)
            await bot.process_commands(message)
            return

        if win_key in owner_listening_windows:
            if datetime.datetime.now() <= owner_listening_windows[win_key]:
                action = None
                if re.search(r'\bunban\b', lower_content):
                    action = "unban"
                elif re.search(r'\bban\b', lower_content):
                    action = "ban"
                elif re.search(r'\bunmute\b', lower_content):
                    action = "unmute"
                elif re.search(r'\bmute\b', lower_content):
                    action = "mute"
                elif re.search(r'\bkick\b', lower_content):
                    action = "kick"

                if action:
                    del owner_listening_windows[win_key]
                    target_member = None

                    if action == "unban":
                        unban_query = None
                        if message.mentions:
                            unban_query = str(message.mentions[0].id)
                        else:
                            parts = message.content.split()
                            for i, p in enumerate(parts):
                                if p.lower() == "unban" and i + 1 < len(parts):
                                    unban_query = " ".join(parts[i+1:]).strip()
                                    break
                            if not unban_query:
                                unban_query = message.content.replace("unban", "").strip()

                        if unban_query:
                            try:
                                bans = [entry async for entry in message.guild.bans()]
                                for b in bans:
                                    u = b.user
                                    if str(u.id) == unban_query or unban_query.lower() in u.name.lower() or unban_query.lower() in str(u).lower():
                                        target_member = u
                                        break
                            except Exception:
                                pass

                        if not target_member:
                            await message.channel.send("couldn't find that banned user. provide exact username or user ID")
                            await bot.process_commands(message)
                            return
                    else:
                        if message.reference and message.reference.message_id:
                            try:
                                replied_msg = message.reference.resolved
                                if not isinstance(replied_msg, discord.Message):
                                    replied_msg = await message.channel.fetch_message(message.reference.message_id)
                                if replied_msg and isinstance(replied_msg.author, discord.Member):
                                    target_member = replied_msg.author
                            except Exception:
                                pass

                        if not target_member and message.mentions:
                            target_member = message.mentions[0]

                        if not target_member:
                            await message.channel.send("who? reply to their message or ping em")
                            await bot.process_commands(message)
                            return

                        if target_member.id == BOT_OWNER_ID or target_member.bot:
                            await message.channel.send("nah i ain't doing that")
                            await bot.process_commands(message)
                            return

                    duration_mins = 10
                    if action == "mute":
                        dur_match = re.search(r'(?:for\s+)?(\d+)\s*(m|min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days)\b', lower_content)
                        if dur_match:
                            val = int(dur_match.group(1))
                            unit = dur_match.group(2).lower()
                            if unit.startswith('h'):
                                duration_mins = val * 60
                            elif unit.startswith('d'):
                                duration_mins = val * 1440
                            else:
                                duration_mins = val
                            duration_mins = max(1, min(40320, duration_mins))

                    trigger_view = ModTriggerView(action, target_member, duration_mins)
                    comp_text = random.choice(COMPLETION_RESPONSES)
                    await message.channel.send(comp_text, view=trigger_view)
                    await bot.process_commands(message)
                    return
            else:
                del owner_listening_windows[win_key]

        if re.search(r'\bvalu\b', lower_content):
            owner_listening_windows[win_key] = datetime.datetime.now() + datetime.timedelta(seconds=30)
            intro_text = random.choice(INTRO_RESPONSES)
            await message.channel.send(intro_text)
            await bot.process_commands(message)
            return

    # --- 1.5 NON-OWNER TROLL INTERACTION ---
    else:
        non_owner_key = (message.guild.id, message.channel.id, message.author.id)
        lower_content = message.content.lower()

        if non_owner_key in non_owner_listening_windows:
            expires_at = non_owner_listening_windows.pop(non_owner_key)
            if datetime.datetime.now() <= expires_at:
                random_word = await get_random_english_word()
                await message.channel.send(random_word)
                await bot.process_commands(message)
                return

        if re.search(r'\bvalu\b', lower_content):
            non_owner_listening_windows[non_owner_key] = datetime.datetime.now() + datetime.timedelta(seconds=30)
            intro_text = random.choice(INTRO_RESPONSES)
            await message.channel.send(intro_text)
            await bot.process_commands(message)
            return

    # --- 2. VALUE REFERENCE CHANNEL LISTENER ---
    c.execute("SELECT channel_id FROM valuereference_settings WHERE guild_id = ?", (message.guild.id,))
    row = c.fetchone()
    if row and row[0] == message.channel.id:
        if is_guild_licensed(message.guild.id):
            extracted_skins = parse_bulk_skin_messages(message.content, message.embeds)
            await apply_reference_reaction(message, len(extracted_skins))
            if extracted_skins:
                eff_id = get_effective_guild_id(message.guild.id, "ValueList")
                for skin_name, v_min, v_max, demand, tier in extracted_skins:
                    if skin_name and v_min is not None:
                        c.execute("SELECT voted_min, voted_max FROM skins WHERE guild_id = ? AND name = ?", (eff_id, skin_name))
                        existing = c.fetchone()
                        v_min_voted = existing[0] if existing and existing[0] is not None else v_min
                        v_max_voted = existing[1] if existing and existing[1] is not None else v_max
                        today = datetime.date.today().strftime("%Y-%m-%d")
                        c.execute("REPLACE INTO skins (guild_id, name, set_min, set_max, voted_min, voted_max, demand, category) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                                  (eff_id, skin_name, v_min, v_max, v_min_voted, v_max_voted, demand, tier))
                        c.execute("INSERT INTO history (guild_id, name, set_min, set_max, voted_min, voted_max, date) VALUES (?, ?, ?, ?, ?, ?, ?)",
                                  (eff_id, skin_name, v_min, v_max, v_min_voted, v_max_voted, today))
                conn.commit()
                await update_valuelist_board(message.guild)

                formatted_lines = []
                for skin_name, v_min, v_max, demand, tier in extracted_skins:
                    val_str = f"{int(v_min) if v_min.is_integer() else v_min} - {int(v_max) if v_max.is_integer() else v_max}" if v_min != v_max else str(int(v_min) if v_min.is_integer() else v_min)
                    formatted_lines.extend([skin_name.title(), val_str, demand, tier])
                bot_message_text = "\n".join(formatted_lines)

                try:
                    await message.delete()
                except Exception:
                    pass

                await message.channel.send(content=bot_message_text, view=ReferenceMessageView())

    await bot.process_commands(message)

async def update_lf_board(guild: discord.Guild):
    eff_id = get_effective_guild_id(guild.id, "LFList")
    now_str = datetime.datetime.now().isoformat()
    c.execute("DELETE FROM lf_listings WHERE guild_id = ? AND expires_at IS NOT NULL AND expires_at < ?", (eff_id, now_str))
    conn.commit()
    c.execute("SELECT lf_channel_id, message_id FROM lf_settings WHERE guild_id = ?", (guild.id,))
    setting = c.fetchone()
    if not setting or not setting[0]:
        return
    channel_id, message_id = setting
    channel = guild.get_channel(channel_id)
    if not channel:
        return
    c.execute("SELECT id, user_id, username, have_text, looking_text, extra_text FROM lf_listings WHERE guild_id = ?", (eff_id,))
    listings = c.fetchall()
    view = LFBoardView(listings, guild.id)
    embed = view.build_embed(guild.name)
    try:
        if message_id:
            try:
                msg = await channel.fetch_message(message_id)
                await msg.edit(embed=embed, view=view)
                return
            except discord.NotFound:
                pass
        msg = await channel.send(embed=embed, view=view)
        c.execute("UPDATE lf_settings SET message_id = ? WHERE guild_id = ?", (msg.id, guild.id))
        conn.commit()
    except Exception as e:
        print(f"[ERROR] Updating LF board in {guild.name}: {e}")

async def update_valuelist_board(guild: discord.Guild):
    eff_id = get_effective_guild_id(guild.id, "ValueList")
    c.execute("SELECT name, set_min, set_max, voted_min, voted_max, demand, category FROM skins WHERE guild_id = ? ORDER BY voted_max DESC", (eff_id,))
    skins = c.fetchall()
    
    c.execute("SELECT channel_id, message_ids FROM valuelist_settings WHERE guild_id = ?", (guild.id,))
    setting = c.fetchone()
    if not setting or not setting[0]:
        return
    channel_id, old_msg_ids_json = setting
    channel = guild.get_channel(channel_id)
    if not channel:
        return

    old_msg_ids = json.loads(old_msg_ids_json) if old_msg_ids_json else []

    if not skins:
        embed = discord.Embed(title="📈 Live Dinosaur Value List", color=discord.Color.gold(), timestamp=datetime.datetime.now())
        embed.description = "No verified skins tracked yet! Add valid messages to your reference channel and run `/vupdate`."
        embed.set_footer(text="Updates automatically every 5 minutes")
        
        try:
            if old_msg_ids:
                try:
                    msg = await channel.fetch_message(old_msg_ids[0])
                    await msg.edit(embed=embed, view=None)
                    for extra_id in old_msg_ids[1:]:
                        try:
                            extra_msg = await channel.fetch_message(extra_id)
                            await extra_msg.delete()
                        except Exception:
                            pass
                    return
                except discord.NotFound:
                    pass
            msg = await channel.send(embed=embed)
            c.execute("UPDATE valuelist_settings SET message_ids = ? WHERE guild_id = ?", (json.dumps([msg.id]), guild.id))
            conn.commit()
        except Exception as e:
            print(f"[ERROR] Updating value list board in {guild.name}: {e}")
        return

    categories = {}
    for name, s_min, s_max, v_min, v_max, demand, cat in skins:
        cat_name = cat if cat else "Uncategorized"
        if cat_name not in categories:
            categories[cat_name] = []
        voted_str = format_value_display(v_min, v_max)
        set_str = format_value_display(s_min, s_max)
        categories[cat_name].append(f"**{name.title()}** — Voted: {voted_str} | Set: {set_str} | Demand: `{demand}`")

    c.execute("SELECT category, position FROM category_order WHERE guild_id = ?", (eff_id,))
    order_map = {row[0]: row[1] for row in c.fetchall()}

    def get_category_sort_key(item):
        cat_name = item[0]
        if cat_name in order_map:
            return order_map[cat_name]
        return 999

    sorted_categories = sorted(categories.items(), key=get_category_sort_key)

    embeds = []
    current_embed = discord.Embed(title="📈 Live Dinosaur Value List", color=discord.Color.gold(), timestamp=datetime.datetime.now())
    current_char_count = len(current_embed.title) + 50

    for cat_name, items in sorted_categories:
        current_chunk = []
        current_length = 0
        chunk_index = 1
        
        for item in items:
            line_len = len(item) + 1
            if current_length + line_len > 1000:
                field_title = f"📁 {cat_name} (Part {chunk_index})"
                field_val = "\n".join(current_chunk)
                
                if current_char_count + len(field_title) + len(field_val) > 5500 or len(current_embed.fields) >= 25:
                    current_embed.set_footer(text="Updates automatically every 5 minutes (Continued below...)")
                    embeds.append(current_embed)
                    current_embed = discord.Embed(color=discord.Color.gold(), timestamp=datetime.datetime.now())
                    current_char_count = 50
                    chunk_index = 1

                current_embed.add_field(name=field_title, value=field_val, inline=False)
                current_char_count += len(field_title) + len(field_val)
                
                current_chunk = [item]
                current_length = line_len
                chunk_index += 1
            else:
                current_chunk.append(item)
                current_length += line_len
                
        if current_chunk:
            field_title = f"📁 {cat_name} (Part {chunk_index})" if chunk_index > 1 else f"📁 {cat_name}"
            field_val = "\n".join(current_chunk)
            
            if current_char_count + len(field_title) + len(field_val) > 5500 or len(current_embed.fields) >= 25:
                current_embed.set_footer(text="Updates automatically every 5 minutes (Continued below...)")
                embeds.append(current_embed)
                current_embed = discord.Embed(color=discord.Color.gold(), timestamp=datetime.datetime.now())
                current_char_count = 50

            current_embed.add_field(name=field_title, value=field_val, inline=False)
            current_char_count += len(field_title) + len(field_val)

    current_embed.set_footer(text="Updates automatically every 5 minutes")
    embeds.append(current_embed)

    try:
        new_msg_ids = []
        for i, emb in enumerate(embeds):
            if i < len(old_msg_ids):
                try:
                    msg = await channel.fetch_message(old_msg_ids[i])
                    await msg.edit(embed=emb, view=None)
                    new_msg_ids.append(msg.id)
                    continue
                except discord.NotFound:
                    pass
            msg = await channel.send(embed=emb)
            new_msg_ids.append(msg.id)

        for extra_id in old_msg_ids[len(embeds):]:
            try:
                extra_msg = await channel.fetch_message(extra_id)
                await extra_msg.delete()
            except Exception:
                pass

        c.execute("UPDATE valuelist_settings SET message_ids = ? WHERE guild_id = ?", (json.dumps(new_msg_ids), guild.id))
        conn.commit()
    except Exception as e:
        print(f"[ERROR] Updating value list board in {guild.name}: {e}")

@tasks.loop(minutes=5)
async def periodic_value_list_update():
    for guild_obj in bot.guilds:
        if is_guild_licensed(guild_obj.id):
            await update_valuelist_board(guild_obj)

@tasks.loop(minutes=1)
async def periodic_lf_board_update():
    for guild_obj in bot.guilds:
        if is_guild_licensed(guild_obj.id):
            await update_lf_board(guild_obj)

# --- VIEWS & POLLS ---
class SingleSkinVoteView(discord.ui.View):
    def __init__(self, skin_name: str, direction: str, ends_at: datetime.datetime):
        super().__init__(timeout=None)
        self.skin_name = skin_name
        self.direction = direction
        self.ends_at = ends_at
        self.voted_users = set()

    @discord.ui.button(label="Yes", style=discord.ButtonStyle.green, custom_id="vote_yes")
    async def yes_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_guild_licensed(interaction.guild.id):
            await interaction.response.send_message("❌ Server license expired.", ephemeral=True)
            return
        allowed, req_role_id = has_vote_role(interaction.guild, interaction.user)
        if not allowed:
            await interaction.response.send_message(f"❌ You must have the <@&{req_role_id}> role to vote on polls.", ephemeral=True)
            return
        if datetime.datetime.now() > self.ends_at:
            await interaction.response.send_message("❌ This poll has expired.", ephemeral=True)
            return
        if interaction.user.id in self.voted_users:
            await interaction.response.send_message("❌ You have already voted on this poll.", ephemeral=True)
            return
        self.voted_users.add(interaction.user.id)
        weight = get_member_vote_weight(interaction.guild, interaction.user)
        delta = (1.0 if self.direction == "Rise" else -1.0) * weight
        update_skin_value_delta(interaction.guild.id, self.skin_name, delta)
        await update_valuelist_board(interaction.guild)
        await interaction.response.send_message("✅ Vote recorded and value adjusted!", ephemeral=True)

    @discord.ui.button(label="Same", style=discord.ButtonStyle.secondary, custom_id="vote_same")
    async def same_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_guild_licensed(interaction.guild.id):
            await interaction.response.send_message("❌ Server license expired.", ephemeral=True)
            return
        allowed, req_role_id = has_vote_role(interaction.guild, interaction.user)
        if not allowed:
            await interaction.response.send_message(f"❌ You must have the <@&{req_role_id}> role to vote on polls.", ephemeral=True)
            return
        if datetime.datetime.now() > self.ends_at:
            await interaction.response.send_message("❌ This poll has expired.", ephemeral=True)
            return
        if interaction.user.id in self.voted_users:
            await interaction.response.send_message("❌ You have already voted on this poll.", ephemeral=True)
            return
        self.voted_users.add(interaction.user.id)
        await interaction.response.send_message("✅ Vote recorded as Neutral.", ephemeral=True)

    @discord.ui.button(label="No", style=discord.ButtonStyle.red, custom_id="vote_no")
    async def no_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_guild_licensed(interaction.guild.id):
            await interaction.response.send_message("❌ Server license expired.", ephemeral=True)
            return
        allowed, req_role_id = has_vote_role(interaction.guild, interaction.user)
        if not allowed:
            await interaction.response.send_message(f"❌ You must have the <@&{req_role_id}> role to vote on polls.", ephemeral=True)
            return
        if datetime.datetime.now() > self.ends_at:
            await interaction.response.send_message("❌ This poll has expired.", ephemeral=True)
            return
        if interaction.user.id in self.voted_users:
            await interaction.response.send_message("❌ You have already voted on this poll.", ephemeral=True)
            return
        self.voted_users.add(interaction.user.id)
        weight = get_member_vote_weight(interaction.guild, interaction.user)
        delta = (-1.0 if self.direction == "Rise" else 1.0) * weight
        update_skin_value_delta(interaction.guild.id, self.skin_name, delta)
        await update_valuelist_board(interaction.guild)
        await interaction.response.send_message("✅ Vote recorded and value adjusted!", ephemeral=True)

def update_skin_value_delta(guild_id: int, skin_name: str, delta: float):
    eff_id = get_effective_guild_id(guild_id, "VotedValue")
    if eff_id == guild_id:
        eff_id = get_effective_guild_id(guild_id, "ValueList")
    c.execute("SELECT set_min, set_max, voted_min, voted_max FROM skins WHERE guild_id = ? AND name = ?", (eff_id, skin_name))
    row = c.fetchone()
    if not row:
        return
    s_min, s_max, old_min, old_max = row
    new_min = max(0.1, round(old_min + delta, 2))
    new_max = max(0.1, round(old_max + delta, 2))
    today = datetime.date.today().strftime("%Y-%m-%d")
    c.execute("UPDATE skins SET voted_min = ?, voted_max = ? WHERE guild_id = ? AND name = ?", (new_min, new_max, eff_id, skin_name))
    c.execute("INSERT INTO history (guild_id, name, set_min, set_max, voted_min, voted_max, date) VALUES (?, ?, ?, ?, ?, ?, ?)", (eff_id, skin_name, s_min, s_max, new_min, new_max, today))
    conn.commit()

class CompareSelect(discord.ui.Select):
    def __init__(self, skin1: str, skin2: str, parent_view):
        options = [
            discord.SelectOption(label=skin1.title(), value=skin1),
            discord.SelectOption(label=skin2.title(), value=skin2),
            discord.SelectOption(label="Both Values are Fine", value="both_fine")
        ]
        super().__init__(placeholder="Select which skin is worth more...", min_values=1, max_values=1, options=options, custom_id="compare_select")
        self.parent_view = parent_view

    async def callback(self, interaction: discord.Interaction):
        if not is_guild_licensed(interaction.guild.id):
            await interaction.response.send_message("❌ Server license expired.", ephemeral=True)
            return
        allowed, req_role_id = has_vote_role(interaction.guild, interaction.user)
        if not allowed:
            await interaction.response.send_message(f"❌ You must have the <@&{req_role_id}> role to vote on polls.", ephemeral=True)
            return
        if datetime.datetime.now() > self.parent_view.ends_at:
            await interaction.response.send_message("❌ This poll has expired.", ephemeral=True)
            return
        if interaction.user.id in self.parent_view.voted_users:
            await interaction.response.send_message("❌ You have already voted on this poll.", ephemeral=True)
            return
        self.parent_view.voted_users.add(interaction.user.id)
        await interaction.response.send_message("✅ Comparison vote recorded!", ephemeral=True)

class CompareSkinVoteView(discord.ui.View):
    def __init__(self, skin1: str, skin2: str, ends_at: datetime.datetime):
        super().__init__(timeout=None)
        self.ends_at = ends_at
        self.voted_users = set()
        self.add_item(CompareSelect(skin1, skin2, self))

class TradeTicketView(discord.ui.View):
    def __init__(self, creator_id: int, target_id: int):
        super().__init__(timeout=None)
        self.creator_id = creator_id
        self.target_id = target_id

    @discord.ui.button(label="🔒 Close Trade", style=discord.ButtonStyle.red, custom_id="close_trade_ticket")
    async def close_trade_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        c.execute("SELECT user1_id, user2_id FROM active_trades WHERE channel_id = ?", (interaction.channel.id,))
        row = c.fetchone()
        if row:
            u1_id, u2_id = row
            if interaction.user.id not in (u1_id, u2_id) and not interaction.user.guild_permissions.manage_channels:
                await interaction.response.send_message("❌ Only trade participants or staff can close this ticket.", ephemeral=True)
                return
        c.execute("DELETE FROM active_trades WHERE channel_id = ?", (interaction.channel.id,))
        conn.commit()
        await interaction.response.send_message("🔒 Closing trade channel in 3 seconds...")
        await asyncio.sleep(3)
        try:
            await interaction.channel.delete(reason="Trade ticket closed")
        except Exception:
            pass

class PublicTradeVotingView(discord.ui.View):
    def __init__(self, sub_id: int = 0):
        super().__init__(timeout=None)
        self.sub_id = sub_id

    @discord.ui.button(label="✅ Valid Trade", style=discord.ButtonStyle.green, custom_id="tsub_valid")
    async def valid_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_guild_licensed(interaction.guild.id):
            await interaction.response.send_message("❌ Server license expired.", ephemeral=True)
            return
        allowed, req_role_id = has_vote_role(interaction.guild, interaction.user)
        if not allowed:
            await interaction.response.send_message(f"❌ You must have the <@&{req_role_id}> role to vote on trade submissions.", ephemeral=True)
            return
        await interaction.response.send_message("✅ Recorded vote: **Valid Trade**.", ephemeral=True)

    @discord.ui.button(label="❌ Invalid / Fake", style=discord.ButtonStyle.red, custom_id="tsub_invalid")
    async def invalid_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_guild_licensed(interaction.guild.id):
            await interaction.response.send_message("❌ Server license expired.", ephemeral=True)
            return
        allowed, req_role_id = has_vote_role(interaction.guild, interaction.user)
        if not allowed:
            await interaction.response.send_message(f"❌ You must have the <@&{req_role_id}> role to vote on trade submissions.", ephemeral=True)
            return
        await interaction.response.send_message("✅ Recorded vote: **Invalid Trade**.", ephemeral=True)

class EphemeralLFView(discord.ui.View):
    def __init__(self, listings, guild_name):
        super().__init__(timeout=180)
        self.listings = listings
        self.guild_name = guild_name
        self.page = 0
        self.per_page = 5
        self.update_buttons()

    def update_buttons(self):
        max_pages = max(1, (len(self.listings) + self.per_page - 1) // self.per_page)
        self.prev_button.disabled = self.page <= 0
        self.next_button.disabled = self.page >= max_pages - 1

    def build_embed(self):
        embed = discord.Embed(title="🔍 L/F Search Results", color=discord.Color.teal())
        if not self.listings:
            embed.description = "No listings found matching your search criteria."
            return embed
        max_pages = (len(self.listings) + self.per_page - 1) // self.per_page
        self.page = max(0, min(self.page, max_pages - 1))
        start = self.page * self.per_page
        end = start + self.per_page
        for item_id, user_id, username, have, looking, extra in self.listings[start:end]:
            field_name = f"🆔 #{item_id} | Posted by {username}"
            field_val = f"🟢 **Have:** {have}\n🎯 **Looking For:** {looking}"
            if extra and extra != "None":
                field_val += f"\n📝 **Note:** {extra}"
            embed.add_field(name=field_name, value=field_val, inline=False)
        embed.set_footer(text=f"Page {self.page + 1} of {max_pages}")
        return embed

    @discord.ui.button(label="◀️ Previous", style=discord.ButtonStyle.blurple, custom_id="e_lf_prev")
    async def prev_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page -= 1
        self.update_buttons()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @discord.ui.button(label="▶️ Next", style=discord.ButtonStyle.blurple, custom_id="e_lf_next")
    async def next_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page += 1
        self.update_buttons()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

class LFBoardView(discord.ui.View):
    def __init__(self, listings, guild_id):
        super().__init__(timeout=None)
        self.listings = listings
        self.guild_id = guild_id
        self.page = 0
        self.per_page = 5
        self.update_buttons()

    def refresh_listings(self, guild_id: int):
        eff_id = get_effective_guild_id(guild_id, "LFList")
        now_str = datetime.datetime.now().isoformat()
        c.execute("DELETE FROM lf_listings WHERE guild_id = ? AND expires_at IS NOT NULL AND expires_at < ?", (eff_id, now_str))
        conn.commit()
        c.execute("SELECT id, user_id, username, have_text, looking_text, extra_text FROM lf_listings WHERE guild_id = ?", (eff_id,))
        self.listings = c.fetchall()

    def update_buttons(self):
        max_pages = max(1, (len(self.listings) + self.per_page - 1) // self.per_page)
        self.prev_button.disabled = self.page <= 0
        self.next_button.disabled = self.page >= max_pages - 1

    def build_embed(self, guild_name: str) -> discord.Embed:
        embed = discord.Embed(title="📋 Active Server Looking For (L/F) Board", color=discord.Color.teal(), timestamp=datetime.datetime.now())
        if not self.listings:
            embed.description = "No active trade listings right now! Use `/lfcreate` to post one."
            embed.set_footer(text="Updates automatically every minute")
            return embed
        max_pages = (len(self.listings) + self.per_page - 1) // self.per_page
        self.page = max(0, min(self.page, max_pages - 1))
        start = self.page * self.per_page
        end = start + self.per_page
        for item_id, user_id, username, have, looking, extra in self.listings[start:end]:
            field_name = f"🆔 #{item_id} | Posted by {username}"
            field_val = f"🟢 **Have:** {have}\n🎯 **Looking For:** {looking}"
            if extra and extra != "None":
                field_val += f"\n📝 **Note:** {extra}"
            embed.add_field(name=field_name, value=field_val, inline=False)
        embed.set_footer(text=f"Page {self.page + 1} of {max_pages} • Total Listings: {len(self.listings)} • Auto-updates every minute")
        return embed

    @discord.ui.button(label="◀️ Previous", style=discord.ButtonStyle.blurple, custom_id="lf_prev")
    async def prev_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.refresh_listings(interaction.guild.id)
        self.page -= 1
        self.update_buttons()
        await interaction.response.send_message(embed=self.build_embed(interaction.guild.name), view=self, ephemeral=True)

    @discord.ui.button(label="▶️ Next", style=discord.ButtonStyle.blurple, custom_id="lf_next")
    async def next_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.refresh_listings(interaction.guild.id)
        self.page += 1
        self.update_buttons()
        await interaction.response.send_message(embed=self.build_embed(interaction.guild.name), view=self, ephemeral=True)

# --- COMMAND DEPLOYMENT & AUDIT LOGGING ---
EXPECTED_COMMANDS = [
    "generatekey", "revokekey", "key", "accessrole", "link",
    "help", "info", "postupdatelog", "say",
    "blacklistroleset", "blacklist",
    "pollchannelset", "setvoterole", "wflchannelset", "lfchannelset",
    "valuelistchannelset", "valuereference", "vupdate", "orderset",
    "tsubchannelsetpub", "tsubchannelsetpriv",
    "tradeimpactroleadd", "tradeimpactroleview",
    "votecreate", "comparevotecreate", "resend",
    "clearvotevalue", "aliasadd", "value",
    "wfl", "tradesettings", "tradeblock", "trade", "addoffer", "removeoffer",
    "lfcreate", "lfsearch", "lfremove", "tradesubmit"
]

@bot.event
async def on_ready():
    print("\n==========================================")
    print(f"Starting ValU Bot ({BOT_VERSION}) Command Audit...")
    print("==========================================")

    registered_cmds = {cmd.name: cmd for cmd in bot.tree.get_commands()}
    missing_count = 0

    for cmd_name in EXPECTED_COMMANDS:
        if cmd_name in registered_cmds:
            print(f"  [OK] /{cmd_name} loaded and verified.")
        else:
            print(f"  [MISSING] /{cmd_name} FAILED to register!")
            missing_count += 1

    print("------------------------------------------")
    print(f"Command Audit Complete: {len(registered_cmds)}/{len(EXPECTED_COMMANDS)} commands active ({missing_count} missing).")
    print("------------------------------------------")

    for guild in bot.guilds:
        try:
            bot.tree.clear_commands(guild=guild)
            await bot.tree.sync(guild=guild)
            print(f"[CLEANUP] Cleared duplicate guild commands in {guild.name} ({guild.id}).")
        except Exception as e:
            print(f"[CLEANUP ERROR] {guild.name} ({guild.id}) -> {e}")

    try:
        global_synced = await bot.tree.sync()
        print(f"[GLOBAL SYNC] Synced {len(global_synced)} commands globally.")
    except Exception as e:
        print(f"[GLOBAL SYNC ERROR] {e}")

    if not periodic_value_list_update.is_running():
        periodic_value_list_update.start()
    if not periodic_lf_board_update.is_running():
        periodic_lf_board_update.start()

    print("==========================================")
    print(f"Logged in as {bot.user} | Ready across {len(bot.guilds)} server(s)!")
    print("==========================================\n")

# --- BOT OWNER LICENSING COMMANDS ---
@bot.tree.command(name="generatekey", description="Bot Owner Only: Generate a 20-minute temporary key to license a server")
async def generatekey(interaction: discord.Interaction):
    if interaction.user.id != BOT_OWNER_ID:
        await interaction.response.send_message("❌ You are not authorized to generate server licenses.", ephemeral=True)
        return
    
    key_str = f"VALU-{secrets.token_hex(4).upper()}-{secrets.token_hex(4).upper()}"
    expires_at = (datetime.datetime.now() + datetime.timedelta(minutes=20)).isoformat()
    c.execute("INSERT INTO temp_keys (key, generated_by, expires_at) VALUES (?, ?, ?)", (key_str, interaction.user.id, expires_at))
    conn.commit()
    
    embed = discord.Embed(title="🔑 Server License Key Generated", color=discord.Color.green())
    embed.add_field(name="Key", value=f"`{key_str}`", inline=False)
    embed.add_field(name="Expires", value=f"<t:{int((datetime.datetime.now() + datetime.timedelta(minutes=20)).timestamp())}:R>", inline=False)
    await interaction.response.send_message(embed=embed, ephemeral=True)

@bot.tree.command(name="revokekey", description="Bot Owner Only: Revoke a server's license and lock bot functionality")
async def revokekey(interaction: discord.Interaction, serverid: str):
    if interaction.user.id != BOT_OWNER_ID:
        await interaction.response.send_message("❌ You are not authorized to revoke server licenses.", ephemeral=True)
        return
    if not serverid.strip().isdigit():
        await interaction.response.send_message("❌ Please provide a valid numeric Server ID.", ephemeral=True)
        return
    
    target_guild_id = int(serverid.strip())
    c.execute("UPDATE guild_licenses SET is_active = 0 WHERE guild_id = ?", (target_guild_id,))
    c.execute("DELETE FROM server_links WHERE source_guild_id = ? OR target_guild_id = ?", (target_guild_id, target_guild_id))
    conn.commit()
    await interaction.response.send_message(f"🔒 License for Server ID `{target_guild_id}` has been **revoked**.", ephemeral=True)

@bot.tree.command(name="key", description="Server Owner: Unlock and license this server using a temporary key")
async def key_cmd(interaction: discord.Interaction, key: str):
    if not interaction.guild or interaction.user.id != interaction.guild.owner_id:
        await interaction.response.send_message("❌ Only the **Server Owner** can activate a license key for this server.", ephemeral=True)
        return

    clean_key = key.strip().upper()
    c.execute("SELECT generated_by, expires_at FROM temp_keys WHERE key = ?", (clean_key,))
    row = c.fetchone()
    if not row:
        await interaction.response.send_message("❌ Invalid license key provided.", ephemeral=True)
        return
    
    generated_by, expires_at = row
    if datetime.datetime.now().isoformat() > expires_at:
        await interaction.response.send_message("❌ This license key has expired.", ephemeral=True)
        c.execute("DELETE FROM temp_keys WHERE key = ?", (clean_key,))
        conn.commit()
        return
    
    now_str = datetime.datetime.now().isoformat()
    c.execute("REPLACE INTO guild_licenses (guild_id, licensed_at, expires_at, is_active) VALUES (?, ?, NULL, 1)", (interaction.guild.id, now_str))
    c.execute("DELETE FROM temp_keys WHERE key = ?", (clean_key,))
    conn.commit()
    await interaction.response.send_message("🎉 **Success!** This server has been unlocked.", ephemeral=True)

# --- ACCESS ROLE CONTROL (/accessrole) ---
@bot.tree.command(name="accessrole", description="Server Owner Only: Manage role access to bot administrative commands")
@app_commands.choices(
    action=[
        app_commands.Choice(name="Add", value="add"),
        app_commands.Choice(name="Revoke", value="revoke"),
        app_commands.Choice(name="View", value="view")
    ],
    permission=[
        app_commands.Choice(name="All", value="All"),
        app_commands.Choice(name="ValueEdits", value="ValueEdits"),
        app_commands.Choice(name="VoidPosts", value="VoidPosts"),
        app_commands.Choice(name="Blacklist", value="Blacklist"),
        app_commands.Choice(name="AliasAdd", value="AliasAdd"),
        app_commands.Choice(name="Resend", value="Resend"),
        app_commands.Choice(name="ClearVoteValue", value="ClearVoteValue"),
        app_commands.Choice(name="ChannelSet", value="ChannelSet"),
        app_commands.Choice(name="Say", value="Say")
    ]
)
async def accessrole(interaction: discord.Interaction, action: str, role: discord.Role = None, permission: str = None):
    if not await check_license_predicate(interaction):
        return
    if interaction.user.id != interaction.guild.owner_id:
        await interaction.response.send_message("❌ Only the **Server Owner** can manage bot role access.", ephemeral=True)
        return

    if action == "view":
        c.execute("SELECT role_id, permission FROM role_permissions WHERE guild_id = ?", (interaction.guild.id,))
        rows = c.fetchall()
        if not rows:
            await interaction.response.send_message("ℹ️ No roles have been granted bot permissions yet.", ephemeral=True)
            return
        embed = discord.Embed(title="🔐 Configured Bot Access Roles", color=discord.Color.blurple())
        role_map = {}
        for r_id, perm in rows:
            role_map.setdefault(r_id, []).append(f"`{perm}`")
        for r_id, perms in role_map.items():
            r_obj = interaction.guild.get_role(r_id)
            r_name = r_obj.mention if r_obj else f"Deleted Role ({r_id})"
            embed.add_field(name=r_name, value=", ".join(perms), inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)
        return

    if not role or not permission:
        await interaction.response.send_message("❌ You must specify both a `@role` and a `permission` when adding or revoking access.", ephemeral=True)
        return

    if action == "add":
        c.execute("REPLACE INTO role_permissions (guild_id, role_id, permission) VALUES (?, ?, ?)", (interaction.guild.id, role.id, permission))
        conn.commit()
        await interaction.response.send_message(f"✅ Granted `{permission}` permission to {role.mention}.", ephemeral=True)
    elif action == "revoke":
        c.execute("DELETE FROM role_permissions WHERE guild_id = ? AND role_id = ? AND permission = ?", (interaction.guild.id, role.id, permission))
        conn.commit()
        await interaction.response.send_message(f"🗑️ Revoked `{permission}` permission from {role.mention}.", ephemeral=True)

# --- CROSS-SERVER LINKING ---
class LinkFeatureSelect(discord.ui.Select):
    def __init__(self):
        options = [
            discord.SelectOption(label="Value List", value="ValueList", description="Sync live skin values and market data"),
            discord.SelectOption(label="Voted Value", value="VotedValue", description="Sync community voted value modifications"),
            discord.SelectOption(label="Value Polls", value="ValuePolls", description="Sync prediction and comparison poll settings"),
            discord.SelectOption(label="LF List", value="LFList", description="Sync Looking For boards"),
            discord.SelectOption(label="A/D Polls", value="A/D", description="Sync Accept/Decline poll channels")
        ]
        super().__init__(placeholder="Select feature to link...", min_values=1, max_values=1, options=options)

    async def callback(self, interaction: discord.Interaction):
        feature = self.values[0]
        token = f"LINK-{secrets.token_hex(3).upper()}-{secrets.token_hex(3).upper()}"
        expires_at = (datetime.datetime.now() + datetime.timedelta(minutes=15)).isoformat()
        c.execute("INSERT INTO link_tokens (token, source_guild_id, feature_type, expires_at) VALUES (?, ?, ?, ?)", (token, interaction.guild.id, feature, expires_at))
        conn.commit()
        embed = discord.Embed(title=f"🔗 Feature Link Token: {feature}", color=discord.Color.blurple())
        embed.description = f"Share this linking token with the target server owner/admin.\n\n**Token:** `{token}`\n\n*(Valid for 15 minutes)*"
        await interaction.response.send_message(embed=embed, ephemeral=True)

class LinkFeatureView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=60)
        self.add_item(LinkFeatureSelect())

@bot.tree.command(name="link", description="Link server features using tokens")
async def link_cmd(interaction: discord.Interaction, token: str = None):
    if not await check_access_predicate(interaction, "ChannelSet"):
        return
    if not token:
        view = LinkFeatureView()
        await interaction.response.send_message("📋 Select which feature from this server you would like to share/link:", view=view, ephemeral=True)
        return
    
    clean_token = token.strip().upper()
    c.execute("SELECT source_guild_id, feature_type, expires_at FROM link_tokens WHERE token = ?", (clean_token,))
    row = c.fetchone()
    if not row:
        await interaction.response.send_message("❌ Invalid linking token.", ephemeral=True)
        return
    source_guild_id, feature_type, expires_at = row
    if datetime.datetime.now().isoformat() > expires_at:
        await interaction.response.send_message("❌ This linking token has expired.", ephemeral=True)
        c.execute("DELETE FROM link_tokens WHERE token = ?", (clean_token,))
        conn.commit()
        return
    if source_guild_id == interaction.guild.id:
        await interaction.response.send_message("❌ You cannot link a server to itself.", ephemeral=True)
        return
    
    c.execute("REPLACE INTO server_links (source_guild_id, target_guild_id, feature_type) VALUES (?, ?, ?)", (source_guild_id, interaction.guild.id, feature_type))
    c.execute("DELETE FROM link_tokens WHERE token = ?", (clean_token,))
    conn.commit()
    await interaction.response.send_message(f"✅ Successfully linked **{feature_type}** with source server ID `{source_guild_id}`!", ephemeral=True)

# --- HELP & INFO COMMANDS ---
@bot.tree.command(name="help", description="View all ValU bot commands and how to use them")
async def help_cmd(interaction: discord.Interaction):
    if not await check_license_predicate(interaction):
        return
    embed = discord.Embed(title=f"🦖 ValU Bot Help Menu ({BOT_VERSION})", description="Here is a complete breakdown of all available commands:", color=discord.Color.blurple())
    embed.add_field(
        name="📊 Values & Market",
        value=(
            "`/value [skin]` — Check a skin's value range, demand, and dual-line history graph.\n"
            "`/vupdate` — Scan reference channel to sync values and prune unlisted items (`ValueEdits`).\n"
            "`/orderset [categories]` — Set category order left-to-right (bottom-to-top) (`ValueEdits`).\n"
            "`/valuereference` — Set the reference channel (`ValueEdits`).\n"
            "`/valuelistchannelset` — Set the live value list board channel (`ChannelSet`).\n"
            "`/aliasadd` — Add a custom alias for a skin."
        ),
        inline=False
    )
    embed.add_field(
        name="⚖️ Trading & Offers",
        value=(
            "`/trade [user]` — Open a private negotiation ticket channel.\n"
            "`/addoffer` / `/removeoffer` — Manage items in your trade offer.\n"
            "`/wfl` — Post a Win/Fair/Lose poll in the WFL channel.\n"
            "`/tradesubmit` — Submit a completed trade for review.\n"
            "`/lfcreate` / `/lfsearch` / `/lfremove` — Manage Looking For listings (max 3 active, up to 12 hrs)."
        ),
        inline=False
    )
    embed.add_field(
        name="🗳️ Voting & Polls",
        value=(
            "`/votecreate` — Create a single skin rise/fall vote.\n"
            "`/comparevotecreate` — Create a comparison vote between two skins.\n"
            "`/setvoterole` — Set the required role to vote on polls (`ChannelSet`).\n"
            "`/clearvotevalue` — Reset a skin's community voted value (`ClearVoteValue`)."
        ),
        inline=False
    )
    embed.add_field(
        name="🛡️ Staff & Admin Commands",
        value=(
            "`/say [message] [channel]` — Send a message as the bot (`Say`).\n"
            "`/accessrole` — Manage role permissions for bot commands.\n"
            "`/link` — Connect cross-server features using secure tokens.\n"
            "`/postupdatelog` — Post official update logs."
        ),
        inline=False
    )
    await interaction.response.send_message(embed=embed, ephemeral=True)

@bot.tree.command(name="info", description="View ValU bot version, last update date, and total tracked skins")
async def info(interaction: discord.Interaction):
    if not await check_license_predicate(interaction):
        return
    eff_id = get_effective_guild_id(interaction.guild.id, "ValueList")
    c.execute("SELECT COUNT(*) FROM skins WHERE guild_id = ?", (eff_id,))
    total_skins = c.fetchone()[0]
    embed = discord.Embed(title="🦖 ValU Bot Information", color=discord.Color.blurple())
    embed.add_field(name="🏷️ Version", value=f"**{BOT_VERSION}**", inline=True)
    embed.add_field(name="📦 Total Items Tracked", value=f"**{total_skins}** skins", inline=True)
    await interaction.response.send_message(embed=embed)

@bot.tree.command(name="postupdatelog", description="Admin: Post the official bot update log and current version")
async def postupdatelog(interaction: discord.Interaction, channel: discord.TextChannel):
    if not await check_access_predicate(interaction, "ChannelSet"):
        return
    embed = discord.Embed(
        title=f"🚀 Update {BOT_VERSION}",
        description=(
            "• Added **Non-Owner Troll Interaction**: non-owners who talk to the bot get baited into an intro and then hit with a random English word.\n"
            "• Fully updated with all conversational moderation features, durations, unbans, and unmutes."
        ),
        color=discord.Color.green()
    )
    await channel.send(embed=embed)
    await interaction.response.send_message("✅ Update log posted.", ephemeral=True)

@bot.tree.command(name="say", description="Send a message as the bot to a specified channel")
async def say_cmd(interaction: discord.Interaction, message: str, channel: discord.TextChannel = None):
    if not await check_access_predicate(interaction, "Say"):
        return
    target_channel = channel or interaction.channel
    try:
        await target_channel.send(message)
        await interaction.response.send_message(f"✅ Message sent to {target_channel.mention}.", ephemeral=True)
    except discord.Forbidden:
        await interaction.response.send_message("❌ Bot lacks permission to send messages in that channel.", ephemeral=True)

# --- CHANNEL & ROLE CONFIGURATION COMMANDS ---
@bot.tree.command(name="blacklistroleset", description="Set blacklist role")
async def blacklistroleset(interaction: discord.Interaction, role: discord.Role):
    if not await check_access_predicate(interaction, "Blacklist"):
        return
    c.execute("REPLACE INTO blacklist_role_settings (guild_id, role_id) VALUES (?, ?)", (interaction.guild.id, role.id))
    conn.commit()
    await interaction.response.send_message(f"✅ Blacklist role set to {role.mention}.", ephemeral=True)

@bot.tree.command(name="blacklist", description="Blacklist a user")
async def blacklist(interaction: discord.Interaction, user: discord.Member):
    if not await check_access_predicate(interaction, "Blacklist"):
        return
    c.execute("SELECT role_id FROM blacklist_role_settings WHERE guild_id = ?", (interaction.guild.id,))
    row = c.fetchone()
    if not row or not row[0]:
        await interaction.response.send_message("❌ No blacklist role configured! Run `/blacklistroleset` first.", ephemeral=True)
        return
    role = interaction.guild.get_role(row[0])
    if not role:
        await interaction.response.send_message("❌ Configured blacklist role no longer exists.", ephemeral=True)
        return
    try:
        await user.add_roles(role, reason=f"Blacklisted by {interaction.user}")
        await interaction.response.send_message(f"✅ Blacklisted {user.mention}.", ephemeral=True)
    except Exception as e:
        await interaction.response.send_message(f"❌ Failed to assign blacklist role: `{e}`", ephemeral=True)

@bot.tree.command(name="pollchannelset", description="Set the channel where value and comparison polls will be posted")
async def pollchannelset(interaction: discord.Interaction, channel: discord.TextChannel):
    if not await check_access_predicate(interaction, "ChannelSet"):
        return
    c.execute("REPLACE INTO poll_settings (guild_id, poll_channel_id) VALUES (?, ?)", (interaction.guild.id, channel.id))
    conn.commit()
    await interaction.response.send_message(f"✅ Poll channel set to {channel.mention}.", ephemeral=True)

@bot.tree.command(name="setvoterole", description="Set the required role allowed to vote on polls and trade submissions")
async def setvoterole(interaction: discord.Interaction, role: discord.Role):
    if not await check_access_predicate(interaction, "ChannelSet"):
        return
    c.execute("REPLACE INTO vote_role_settings (guild_id, role_id) VALUES (?, ?)", (interaction.guild.id, role.id))
    conn.commit()
    await interaction.response.send_message(f"✅ Vote role set to {role.mention}. Only members with this role can now vote on polls.", ephemeral=True)

@bot.tree.command(name="wflchannelset", description="Set the channel where W/F/L polls will be posted")
async def wflchannelset(interaction: discord.Interaction, channel: discord.TextChannel):
    if not await check_access_predicate(interaction, "ChannelSet"):
        return
    c.execute("REPLACE INTO wfl_settings (guild_id, wfl_channel_id) VALUES (?, ?)", (interaction.guild.id, channel.id))
    conn.commit()
    await interaction.response.send_message(f"✅ WFL channel set to {channel.mention}.", ephemeral=True)

@bot.tree.command(name="lfchannelset", description="Set the channel where the live Looking For (L/F) board will be posted")
async def lfchannelset(interaction: discord.Interaction, channel: discord.TextChannel):
    if not await check_access_predicate(interaction, "ChannelSet"):
        return
    c.execute("REPLACE INTO lf_settings (guild_id, lf_channel_id, message_id) VALUES (?, ?, NULL)", (interaction.guild.id, channel.id))
    conn.commit()
    await interaction.response.defer(ephemeral=True)
    await update_lf_board(interaction.guild)
    await interaction.followup.send(f"✅ LF channel set to {channel.mention} and board posted!", ephemeral=True)

@bot.tree.command(name="valuelistchannelset", description="Set the channel where the live value list board will be posted")
async def valuelistchannelset(interaction: discord.Interaction, channel: discord.TextChannel):
    if not await check_access_predicate(interaction, "ChannelSet"):
        return
    c.execute("REPLACE INTO valuelist_settings (guild_id, channel_id, message_ids) VALUES (?, ?, NULL)", (interaction.guild.id, channel.id))
    conn.commit()
    await interaction.response.defer(ephemeral=True)
    await update_valuelist_board(interaction.guild)
    await interaction.followup.send(f"✅ Value list channel set to {channel.mention} and board posted!", ephemeral=True)

@bot.tree.command(name="valuereference", description="Set reference channel")
async def valuereference(interaction: discord.Interaction, channel: discord.TextChannel):
    if not await check_access_predicate(interaction, "ValueEdits"):
        return
    c.execute("REPLACE INTO valuereference_settings (guild_id, channel_id) VALUES (?, ?)", (interaction.guild.id, channel.id))
    conn.commit()
    await interaction.response.send_message(f"✅ Reference channel set to {channel.mention}.", ephemeral=True)

@bot.tree.command(name="vupdate", description="Scan reference channel, sync values, and prune unlisted items")
async def vupdate_cmd(interaction: discord.Interaction):
    if not await check_access_predicate(interaction, "ValueEdits"):
        return
    c.execute("SELECT channel_id FROM valuereference_settings WHERE guild_id = ?", (interaction.guild.id,))
    row = c.fetchone()
    if not row or not row[0]:
        await interaction.response.send_message("❌ No reference channel set.", ephemeral=True)
        return
    channel = interaction.guild.get_channel(row[0])
    await interaction.response.defer(ephemeral=True)
    added, updated, pruned = await scan_reference_channel(interaction.guild, channel)
    await update_valuelist_board(interaction.guild)
    await interaction.followup.send(f"✅ `/vupdate` complete! Added: {added}, Updated: {updated}, Pruned: {pruned}", ephemeral=True)

@bot.tree.command(name="orderset", description="Set category order by listing them (left to right = bottom to top)")
async def orderset(interaction: discord.Interaction, categories: str):
    if not await check_access_predicate(interaction, "ValueEdits"):
        return

    eff_id = get_effective_guild_id(interaction.guild.id, "ValueList")
    input_cats = [c_name.strip().title() for c_name in categories.split(",") if c_name.strip()]
    if not input_cats:
        await interaction.response.send_message("❌ Please provide at least one category name.", ephemeral=True)
        return

    c.execute("SELECT DISTINCT category FROM skins WHERE guild_id = ?", (eff_id,))
    all_db_cats = {r[0] if r[0] else "Uncategorized" for r in c.fetchall()}

    c.execute("DELETE FROM category_order WHERE guild_id = ?", (eff_id,))
    for idx, cat_name in enumerate(input_cats):
        c.execute("REPLACE INTO category_order (guild_id, category, position) VALUES (?, ?, ?)", (eff_id, cat_name, idx))
    
    max_idx = len(input_cats)
    for cat_name in all_db_cats:
        if cat_name not in input_cats:
            c.execute("REPLACE INTO category_order (guild_id, category, position) VALUES (?, ?, ?)", (eff_id, cat_name, max_idx))
            max_idx += 1

    conn.commit()
    await update_valuelist_board(interaction.guild)
    await interaction.response.send_message(f"✅ Value list category order successfully updated!\n**Bottom to Top order:** `{' > '.join(input_cats)}`", ephemeral=True)

@bot.tree.command(name="tsubchannelsetpub", description="Set the public channel for community trade submission voting")
async def tsubchannelsetpub(interaction: discord.Interaction, channel: discord.TextChannel):
    if not await check_access_predicate(interaction, "ChannelSet"):
        return
    c.execute("SELECT priv_channel_id FROM tsub_settings WHERE guild_id = ?", (interaction.guild.id,))
    row = c.fetchone()
    priv_id = row[0] if row else None
    c.execute("REPLACE INTO tsub_settings (guild_id, pub_channel_id, priv_channel_id) VALUES (?, ?, ?)", (interaction.guild.id, channel.id, priv_id))
    conn.commit()
    await interaction.response.send_message(f"✅ Public trade voting channel set to {channel.mention}.", ephemeral=True)

@bot.tree.command(name="tsubchannelsetpriv", description="Set the private staff review channel for trade submissions")
async def tsubchannelsetpriv(interaction: discord.Interaction, channel: discord.TextChannel):
    if not await check_access_predicate(interaction, "ChannelSet"):
        return
    c.execute("SELECT pub_channel_id FROM tsub_settings WHERE guild_id = ?", (interaction.guild.id,))
    row = c.fetchone()
    pub_id = row[0] if row else None
    c.execute("REPLACE INTO tsub_settings (guild_id, pub_channel_id, priv_channel_id) VALUES (?, ?, ?)", (interaction.guild.id, pub_id, channel.id))
    conn.commit()
    await interaction.response.send_message(f"✅ Private review channel set to {channel.mention}.", ephemeral=True)

@bot.tree.command(name="tradeimpactroleadd", description="Set vote weight multiplier for a specific role")
async def tradeimpactroleadd(interaction: discord.Interaction, role: discord.Role, multiplier: float):
    if not await check_access_predicate(interaction, "ChannelSet"):
        return
    c.execute("REPLACE INTO role_impacts (guild_id, role_id, impact_value) VALUES (?, ?, ?)", (interaction.guild.id, role.id, multiplier))
    conn.commit()
    await interaction.response.send_message(f"✅ Set vote weight multiplier for {role.mention} to `{multiplier}x`.", ephemeral=True)

@bot.tree.command(name="tradeimpactroleview", description="View configured role vote weight multipliers")
async def tradeimpactroleview(interaction: discord.Interaction):
    if not await check_license_predicate(interaction):
        return
    c.execute("SELECT role_id, impact_value FROM role_impacts WHERE guild_id = ?", (interaction.guild.id,))
    rows = c.fetchall()
    if not rows:
        await interaction.response.send_message("ℹ️ No custom vote weight roles configured.", ephemeral=True)
        return
    lines = []
    for r_id, val in rows:
        r_obj = interaction.guild.get_role(r_id)
        lines.append(f"• {r_obj.mention if r_obj else r_id}: `{val}x`")
    await interaction.response.send_message("\n".join(lines), ephemeral=True)

# --- POLL & VALUE COMMANDS ---
@bot.tree.command(name="votecreate", description="Create a rise/fall value poll for a skin")
@app_commands.choices(direction=[
    app_commands.Choice(name="Rise", value="Rise"),
    app_commands.Choice(name="Fall", value="Fall")
])
async def votecreate(interaction: discord.Interaction, skin: str, direction: str, duration_hours: int = 24):
    if not await check_access_predicate(interaction, "ValueEdits"):
        return

    eff_poll_guild = get_effective_guild_id(interaction.guild.id, "ValuePolls")
    c.execute("SELECT poll_channel_id FROM poll_settings WHERE guild_id = ?", (eff_poll_guild,))
    row = c.fetchone()
    if not row or not row[0]:
        await interaction.response.send_message("❌ No poll channel set! Run `/pollchannelset` first.", ephemeral=True)
        return

    poll_channel = bot.get_channel(row[0])
    if not poll_channel:
        await interaction.response.send_message("❌ Configured poll channel could not be found.", ephemeral=True)
        return

    resolved_skin, ambiguous = resolve_skin(interaction.guild.id, skin)
    if ambiguous:
        await interaction.response.send_message(f"❌ Ambiguous skin match. Did you mean: {', '.join(ambiguous)}?", ephemeral=True)
        return

    eff_val_guild = get_effective_guild_id(interaction.guild.id, "ValueList")
    c.execute("SELECT set_min, set_max, voted_min, voted_max, demand FROM skins WHERE guild_id = ? AND name = ?", (eff_val_guild, resolved_skin))
    skin_row = c.fetchone()
    if not skin_row:
        await interaction.response.send_message(f"❌ Skin **{skin}** not found in the value list.", ephemeral=True)
        return

    s_min, s_max, v_min, v_max, demand = skin_row
    set_str = format_value_display(s_min, s_max)
    voted_str = format_value_display(v_min, v_max)
    ends_at = datetime.datetime.now() + datetime.timedelta(hours=max(1, duration_hours))

    embed = discord.Embed(
        title=f"🗳️ Value Poll: Should {resolved_skin.title()} {direction}?",
        description=(
            f"🛡️ **Set Value:** {set_str}\n"
            f"🗳️ **Current Voted Value:** {voted_str}\n"
            f"📊 **Demand:** `{demand}`\n\n"
            f"⏰ **Ends:** <t:{int(ends_at.timestamp())}:R>"
        ),
        color=discord.Color.green() if direction == "Rise" else discord.Color.red()
    )
    view = SingleSkinVoteView(skin_name=resolved_skin, direction=direction, ends_at=ends_at)

    try:
        await poll_channel.send(embed=embed, view=view)
        await interaction.response.send_message(f"✅ Value poll posted in {poll_channel.mention}.", ephemeral=True)
    except Exception as e:
        await interaction.response.send_message(f"❌ Failed to post poll in {poll_channel.mention}: `{e}`", ephemeral=True)

@bot.tree.command(name="comparevotecreate", description="Create a comparison poll between two skins")
async def comparevotecreate(interaction: discord.Interaction, skin1: str, skin2: str, duration_hours: int = 24):
    if not await check_access_predicate(interaction, "ValueEdits"):
        return

    eff_poll_guild = get_effective_guild_id(interaction.guild.id, "ValuePolls")
    c.execute("SELECT poll_channel_id FROM poll_settings WHERE guild_id = ?", (eff_poll_guild,))
    row = c.fetchone()
    if not row or not row[0]:
        await interaction.response.send_message("❌ No poll channel set! Run `/pollchannelset` first.", ephemeral=True)
        return

    poll_channel = bot.get_channel(row[0])
    if not poll_channel:
        await interaction.response.send_message("❌ Configured poll channel could not be found.", ephemeral=True)
        return

    res1, amb1 = resolve_skin(interaction.guild.id, skin1)
    res2, amb2 = resolve_skin(interaction.guild.id, skin2)
    if amb1 or amb2:
        await interaction.response.send_message("❌ One of your skin names was ambiguous. Please be more specific.", ephemeral=True)
        return

    eff_val_guild = get_effective_guild_id(interaction.guild.id, "ValueList")
    c.execute("SELECT set_min, set_max, voted_min, voted_max, demand FROM skins WHERE guild_id = ? AND name = ?", (eff_val_guild, res1))
    s1_row = c.fetchone()
    c.execute("SELECT set_min, set_max, voted_min, voted_max, demand FROM skins WHERE guild_id = ? AND name = ?", (eff_val_guild, res2))
    s2_row = c.fetchone()
    if not s1_row or not s2_row:
        await interaction.response.send_message("❌ One or both skins were not found in the value list.", ephemeral=True)
        return

    ends_at = datetime.datetime.now() + datetime.timedelta(hours=max(1, duration_hours))
    embed = discord.Embed(
        title=f"⚖️ Comparison Poll: {res1.title()} vs {res2.title()}",
        description=f"Vote on which skin holds higher value right now.\n⏰ **Ends:** <t:{int(ends_at.timestamp())}:R>",
        color=discord.Color.blurple()
    )
    embed.add_field(name=res1.title(), value=f"Set: {format_value_display(s1_row[0], s1_row[1])} | Voted: {format_value_display(s1_row[2], s1_row[3])} | Demand: `{s1_row[4]}`", inline=True)
    embed.add_field(name=res2.title(), value=f"Set: {format_value_display(s2_row[0], s2_row[1])} | Voted: {format_value_display(s2_row[2], s2_row[3])} | Demand: `{s2_row[4]}`", inline=True)

    view = CompareSkinVoteView(skin1=res1, skin2=res2, ends_at=ends_at)
    try:
        await poll_channel.send(embed=embed, view=view)
        await interaction.response.send_message(f"✅ Comparison poll posted in {poll_channel.mention}.", ephemeral=True)
    except Exception as e:
        await interaction.response.send_message(f"❌ Failed to post comparison poll: `{e}`", ephemeral=True)

@bot.tree.command(name="resend", description="Resend bot message")
async def resend(interaction: discord.Interaction, messageid: str):
    if not await check_access_predicate(interaction, "Resend"):
        return
    if not messageid.strip().isdigit():
        await interaction.response.send_message("❌ Invalid message ID.", ephemeral=True)
        return
    try:
        old_msg = await interaction.channel.fetch_message(int(messageid.strip()))
        await interaction.channel.send(content=old_msg.content or None, embeds=old_msg.embeds)
        await interaction.response.send_message("✅ Message resent.", ephemeral=True)
    except Exception as e:
        await interaction.response.send_message(f"❌ Failed to resend message: `{e}`", ephemeral=True)

@bot.tree.command(name="clearvotevalue", description="Reset a skin's voted value range back to its set value range")
async def clearvotevalue(interaction: discord.Interaction, skin: str):
    if not await check_access_predicate(interaction, "ClearVoteValue"):
        return

    eff_id = get_effective_guild_id(interaction.guild.id, "VotedValue")
    if eff_id == interaction.guild.id:
        eff_id = get_effective_guild_id(interaction.guild.id, "ValueList")

    resolved_skin, ambiguous_list = resolve_skin(interaction.guild.id, skin)
    if ambiguous_list:
        await interaction.response.send_message(f"❌ Ambiguous skin match. Did you mean: {', '.join(ambiguous_list)}?", ephemeral=True)
        return

    c.execute("SELECT set_min, set_max, voted_min, voted_max FROM skins WHERE guild_id = ? AND name = ?", (eff_id, resolved_skin))
    row = c.fetchone()
    if not row:
        await interaction.response.send_message(f"❌ Skin **{skin}** not found.", ephemeral=True)
        return

    s_min, s_max, old_min, old_max = row
    today = datetime.date.today().strftime("%Y-%m-%d")

    c.execute("UPDATE skins SET voted_min = ?, voted_max = ? WHERE guild_id = ? AND name = ?", (s_min, s_max, eff_id, resolved_skin))
    c.execute("INSERT INTO history (guild_id, name, set_min, set_max, voted_min, voted_max, date) VALUES (?, ?, ?, ?, ?, ?, ?)", (eff_id, resolved_skin, s_min, s_max, s_min, s_max, today))
    conn.commit()

    await update_valuelist_board(interaction.guild)
    await interaction.response.send_message(
        f"✅ Reset **{resolved_skin.title()}** voted value range back to its set value range ({format_value_display(s_min, s_max)}).",
        ephemeral=True
    )

@bot.tree.command(name="aliasadd", description="Add skin alias")
async def aliasadd(interaction: discord.Interaction, skin: str, alias: str):
    if not await check_access_predicate(interaction, "AliasAdd"):
        return
    eff_id = get_effective_guild_id(interaction.guild.id, "ValueList")
    resolved_skin, ambiguous = resolve_skin(interaction.guild.id, skin)
    if ambiguous:
        await interaction.response.send_message(f"❌ Ambiguous skin match: {', '.join(ambiguous)}", ephemeral=True)
        return
    c.execute("SELECT 1 FROM skins WHERE guild_id = ? AND name = ?", (eff_id, resolved_skin))
    if not c.fetchone():
        await interaction.response.send_message(f"❌ Skin **{skin}** not found.", ephemeral=True)
        return
    clean_alias = alias.lower().strip()
    c.execute("REPLACE INTO skin_aliases (guild_id, alias, skin_name) VALUES (?, ?, ?)", (eff_id, clean_alias, resolved_skin))
    conn.commit()
    await interaction.response.send_message(f"✅ Added alias `{clean_alias}` for **{resolved_skin.title()}**.", ephemeral=True)

@bot.tree.command(name="value", description="Check skin value range, demand, and dual-line historical graph")
async def value(interaction: discord.Interaction, skin: str):
    await interaction.response.defer(ephemeral=True)

    if not await check_license_predicate(interaction):
        return
    eff_id = get_effective_guild_id(interaction.guild.id, "ValueList")
    resolved_skin, ambiguous_list = resolve_skin(interaction.guild.id, skin)
    if ambiguous_list:
        await interaction.followup.send(f"❌ Ambiguous skin match. Did you mean: {', '.join(ambiguous_list)}?", ephemeral=True)
        return
    
    c.execute("SELECT set_min, set_max, voted_min, voted_max, demand FROM skins WHERE guild_id = ? AND name = ?", (eff_id, resolved_skin))
    row = c.fetchone()
    if not row:
        await interaction.followup.send(f"❌ Skin **{skin}** not found.", ephemeral=True)
        return
    
    s_min, s_max, v_min, v_max, demand = row

    c.execute("SELECT date, set_min, set_max, voted_min, voted_max FROM history WHERE guild_id = ? AND name = ? ORDER BY date ASC", (eff_id, resolved_skin))
    history_rows = c.fetchall()

    file = None
    if history_rows:
        dates = [r[0] for r in history_rows]
        set_mins = [r[1] if r[1] is not None else 0.0 for r in history_rows]
        set_maxs = [r[2] if r[2] is not None else set_mins[i] for i, r in enumerate(history_rows)]
        voted_mins = [r[3] if r[3] is not None else 0.0 for r in history_rows]
        voted_maxs = [r[4] if r[4] is not None else voted_mins[i] for i, r in enumerate(history_rows)]

        plt.figure(figsize=(6, 3))
        plt.plot(dates, set_mins, marker='o', color='#ed4245', linestyle='--', linewidth=1.5, label='Set Min')
        plt.plot(dates, set_maxs, marker='o', color='#ed4245', linewidth=2, label='Set Max')
        plt.plot(dates, voted_mins, marker='s', color='#5865F2', linestyle='--', linewidth=1.5, label='Voted Min')
        plt.plot(dates, voted_maxs, marker='s', color='#5865F2', linewidth=2, label='Voted Max')
        
        plt.title(f"{resolved_skin.title()} Dual-Line Value History", color='white')
        plt.xlabel("Date", color='white')
        plt.ylabel("Value", color='white')
        plt.xticks(rotation=45, color='white')
        plt.yticks(color='white')
        plt.legend(facecolor='#2f3136', edgecolor='none', labelcolor='white', fontsize=8)
        plt.gca().set_facecolor('#2f3136')
        plt.gcf().patch.set_facecolor('#2f3136')
        plt.tight_layout()

        buf = io.BytesIO()
        plt.savefig(buf, format='png', facecolor='#2f3136')
        buf.seek(0)
        plt.close()
        file = discord.File(buf, filename="value_history.png")

    embed = discord.Embed(title=f"🦖 {resolved_skin.title()} Market Stats", color=discord.Color.blurple())
    embed.add_field(name="🛡️ Set Value", value=format_value_display(s_min, s_max), inline=True)
    embed.add_field(name="🗳️ Voted Value", value=format_value_display(v_min, v_max), inline=True)
    embed.add_field(name="📊 Demand", value=f"`{demand}`", inline=True)

    if file:
        embed.set_image(url="attachment://value_history.png")
        await interaction.followup.send(embed=embed, file=file)
    else:
        await interaction.followup.send(embed=embed)

# --- WFL, TRADING, L/F, & SUBMISSION COMMANDS ---
@bot.tree.command(name="wfl", description="Post a Win / Fair / Lose (W/F/L) poll")
async def wfl(interaction: discord.Interaction, my: str, their: str):
    if not await check_license_predicate(interaction):
        return

    c.execute("SELECT wfl_channel_id FROM wfl_settings WHERE guild_id = ?", (interaction.guild.id,))
    row = c.fetchone()
    if not row or not row[0]:
        await interaction.response.send_message("❌ No WFL channel set! Ask an admin to run `/wflchannelset` first.", ephemeral=True)
        return

    wfl_channel = interaction.guild.get_channel(row[0])
    if not wfl_channel:
        await interaction.response.send_message("❌ Configured WFL channel could not be found.", ephemeral=True)
        return

    my_list = [resolve_skin(interaction.guild.id, s.strip())[0] for s in my.split(",") if s.strip()]
    their_list = [resolve_skin(interaction.guild.id, s.strip())[0] for s in their.split(",") if s.strip()]

    my_set, my_voted, my_dem = calculate_offer_stats(interaction.guild.id, my_list)
    th_set, th_voted, th_dem = calculate_offer_stats(interaction.guild.id, their_list)

    embed = discord.Embed(
        title="⚖️ Trade W / F / L Poll",
        description=f"Posted by {interaction.user.mention} — React below with **W**, **F**, or **L**!",
        color=discord.Color.gold(),
        timestamp=datetime.datetime.now()
    )
    embed.add_field(
        name="🟢 My Offer",
        value=f"{my}\n───────────────\n🛡️ Set: {my_set} | 🗳️ Voted: {my_voted} | 📊 Demand: `{my_dem}`",
        inline=False
    )
    embed.add_field(
        name="🔵 Their Offer",
        value=f"{their}\n───────────────\n🛡️ Set: {th_set} | 🗳️ Voted: {th_voted} | 📊 Demand: `{th_dem}`",
        inline=False
    )

    try:
        msg = await wfl_channel.send(embed=embed)
        for emoji in ("🇼", "🇫", "🇱"):
            await msg.add_reaction(emoji)
        await interaction.response.send_message(f"✅ WFL poll posted in {wfl_channel.mention}!", ephemeral=True)
    except Exception as e:
        await interaction.response.send_message(f"❌ Failed to post WFL poll in {wfl_channel.mention}: `{e}`", ephemeral=True)

@bot.tree.command(name="tradesettings", description="Enable or disable incoming trade requests")
async def tradesettings(interaction: discord.Interaction, allow: bool):
    if not await check_license_predicate(interaction):
        return
    c.execute("REPLACE INTO trade_user_settings (user_id, allow_trades) VALUES (?, ?)", (interaction.user.id, 1 if allow else 0))
    conn.commit()
    status_str = "enabled" if allow else "disabled"
    await interaction.response.send_message(f"✅ Incoming trade requests **{status_str}**.", ephemeral=True)

@bot.tree.command(name="tradeblock", description="Block a user from opening trade tickets with you")
async def tradeblock(interaction: discord.Interaction, user: discord.Member):
    if not await check_license_predicate(interaction):
        return
    c.execute("REPLACE INTO trade_blocks (user_id, blocked_user_id) VALUES (?, ?)", (interaction.user.id, user.id))
    conn.commit()
    await interaction.response.send_message(f"✅ Blocked {user.mention} from opening trades with you.", ephemeral=True)

@bot.tree.command(name="trade", description="Open a private trade negotiation channel with another user")
async def trade(interaction: discord.Interaction, user: discord.Member):
    if not await check_license_predicate(interaction):
        return
    if user.bot or user.id == interaction.user.id:
        await interaction.response.send_message("❌ You cannot open a trade with yourself or a bot.", ephemeral=True)
        return

    c.execute("SELECT allow_trades FROM trade_user_settings WHERE user_id = ?", (user.id,))
    setting = c.fetchone()
    if setting and setting[0] == 0:
        await interaction.response.send_message(f"❌ **{user.display_name}** currently has trade requests disabled.", ephemeral=True)
        return

    c.execute("SELECT 1 FROM trade_blocks WHERE (user_id = ? AND blocked_user_id = ?) OR (user_id = ? AND blocked_user_id = ?)",
              (user.id, interaction.user.id, interaction.user.id, user.id))
    if c.fetchone():
        await interaction.response.send_message("❌ Cannot open a trade because one of the users has blocked the other.", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)

    overwrites = {
        interaction.guild.default_role: discord.PermissionOverwrite(view_channel=False),
        interaction.guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True, embed_links=True),
        interaction.user: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True),
        user: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)
    }

    safe_u1 = re.sub(r'[^a-zA-Z0-9]', '', interaction.user.name.lower())[:12] or "user1"
    safe_u2 = re.sub(r'[^a-zA-Z0-9]', '', user.name.lower())[:12] or "user2"
    channel_name = f"trade-{safe_u1}-{safe_u2}"

    try:
        trade_channel = await interaction.guild.create_text_channel(
            name=channel_name,
            overwrites=overwrites,
            reason=f"Trade ticket between {interaction.user} and {user}"
        )
        if not trade_channel:
            await interaction.followup.send("❌ Trade command failed.", ephemeral=True)
            return

        embed = build_trade_offer_embed(interaction.guild, interaction.user.id, user.id, [], [])
        view = TradeTicketView(creator_id=interaction.user.id, target_id=user.id)
        calc_msg = await trade_channel.send(
            content=f"🤝 {interaction.user.mention} & {user.mention} — Private trade room opened!",
            embed=embed,
            view=view
        )

        c.execute(
            "REPLACE INTO active_trades (channel_id, message_id, user1_id, user2_id, user1_offers, user2_offers) VALUES (?, ?, ?, ?, ?, ?)",
            (trade_channel.id, calc_msg.id, interaction.user.id, user.id, "[]", "[]")
        )
        conn.commit()

        await interaction.followup.send(f"✅ Trade channel created: {trade_channel.mention}", ephemeral=True)
    except Exception as e:
        print(f"[TRADE ERROR] Failed to create trade channel in {interaction.guild.name}: {e}")
        await interaction.followup.send("❌ Trade command failed.", ephemeral=True)

@bot.tree.command(name="addoffer", description="Add a skin to your side of the active trade")
async def addoffer(interaction: discord.Interaction, skin: str):
    if not await check_license_predicate(interaction):
        return
    c.execute("SELECT message_id, user1_id, user2_id, user1_offers, user2_offers FROM active_trades WHERE channel_id = ?", (interaction.channel.id,))
    row = c.fetchone()
    if not row:
        await interaction.response.send_message("❌ This command can only be used inside an active `/trade` channel.", ephemeral=True)
        return

    message_id, u1_id, u2_id, u1_json, u2_json = row
    if interaction.user.id not in (u1_id, u2_id):
        await interaction.response.send_message("❌ You are not a participant in this trade.", ephemeral=True)
        return

    resolved_skin, ambiguous = resolve_skin(interaction.guild.id, skin)
    if ambiguous:
        await interaction.response.send_message(f"❌ Ambiguous skin match. Did you mean: {', '.join(ambiguous)}?", ephemeral=True)
        return

    eff_id = get_effective_guild_id(interaction.guild.id, "ValueList")
    c.execute("SELECT 1 FROM skins WHERE guild_id = ? AND name = ?", (eff_id, resolved_skin))
    if not c.fetchone():
        await interaction.response.send_message(f"❌ Skin **{skin}** was not found in the value list.", ephemeral=True)
        return

    u1_offers = json.loads(u1_json)
    u2_offers = json.loads(u2_json)

    if interaction.user.id == u1_id:
        u1_offers.append(resolved_skin)
    else:
        u2_offers.append(resolved_skin)

    c.execute("UPDATE active_trades SET user1_offers = ?, user2_offers = ? WHERE channel_id = ?",
              (json.dumps(u1_offers), json.dumps(u2_offers), interaction.channel.id))
    conn.commit()

    embed = build_trade_offer_embed(interaction.guild, u1_id, u2_id, u1_offers, u2_offers)
    try:
        msg = await interaction.channel.fetch_message(message_id)
        await msg.edit(embed=embed)
    except Exception:
        pass
    await interaction.response.send_message(f"✅ Added **{resolved_skin.title()}** to your offer.", ephemeral=True)

@bot.tree.command(name="removeoffer", description="Remove a skin from your side of the active trade")
async def removeoffer(interaction: discord.Interaction, skin: str):
    if not await check_license_predicate(interaction):
        return
    c.execute("SELECT message_id, user1_id, user2_id, user1_offers, user2_offers FROM active_trades WHERE channel_id = ?", (interaction.channel.id,))
    row = c.fetchone()
    if not row:
        await interaction.response.send_message("❌ This command can only be used inside an active `/trade` channel.", ephemeral=True)
        return

    message_id, u1_id, u2_id, u1_json, u2_json = row
    if interaction.user.id not in (u1_id, u2_id):
        await interaction.response.send_message("❌ You are not a participant in this trade.", ephemeral=True)
        return

    resolved_skin, _ = resolve_skin(interaction.guild.id, skin)
    u1_offers = json.loads(u1_json)
    u2_offers = json.loads(u2_json)

    target_list = u1_offers if interaction.user.id == u1_id else u2_offers
    if resolved_skin not in target_list:
        await interaction.response.send_message(f"❌ **{resolved_skin.title()}** is not in your current offer.", ephemeral=True)
        return

    target_list.remove(resolved_skin)
    c.execute("UPDATE active_trades SET user1_offers = ?, user2_offers = ? WHERE channel_id = ?",
              (json.dumps(u1_offers), json.dumps(u2_offers), interaction.channel.id))
    conn.commit()

    embed = build_trade_offer_embed(interaction.guild, u1_id, u2_id, u1_offers, u2_offers)
    try:
        msg = await interaction.channel.fetch_message(message_id)
        await msg.edit(embed=embed)
    except Exception:
        pass
    await interaction.response.send_message(f"🗑️ Removed **{resolved_skin.title()}** from your offer.", ephemeral=True)

@bot.tree.command(name="lfcreate", description="Create a Looking For (L/F) listing on the server board (Max 3 active, max 12 hrs)")
async def lfcreate(interaction: discord.Interaction, have: str, looking: str, duration_minutes: int = 60, extra_info: str = "None"):
    if not await check_license_predicate(interaction):
        return

    eff_id = get_effective_guild_id(interaction.guild.id, "LFList")
    c.execute("SELECT lf_channel_id FROM lf_settings WHERE guild_id = ?", (interaction.guild.id,))
    row = c.fetchone()
    if not row or not row[0]:
        await interaction.response.send_message("❌ No L/F channel set! Ask an admin to run `/lfchannelset` first.", ephemeral=True)
        return

    now_str = datetime.datetime.now().isoformat()
    c.execute("DELETE FROM lf_listings WHERE guild_id = ? AND expires_at IS NOT NULL AND expires_at < ?", (eff_id, now_str))
    conn.commit()

    c.execute("SELECT COUNT(*) FROM lf_listings WHERE guild_id = ? AND user_id = ?", (eff_id, interaction.user.id))
    active_count = c.fetchone()[0]
    if active_count >= 3:
        await interaction.response.send_message(
            "❌ You already have **3 active L/F listings** (the maximum allowed). Use `/lfremove [listing_id]` to remove an old one or wait for one to expire.",
            ephemeral=True
        )
        return

    if duration_minutes > 720:
        await interaction.response.send_message(
            "❌ Maximum duration for an L/F listing is **12 hours (720 minutes)**.",
            ephemeral=True
        )
        return

    clamped_mins = max(5, min(720, duration_minutes))
    expires_at = (datetime.datetime.now() + datetime.timedelta(minutes=clamped_mins)).isoformat()

    c.execute(
        "INSERT INTO lf_listings (guild_id, user_id, username, have_text, looking_text, extra_text, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (eff_id, interaction.user.id, interaction.user.display_name, have, looking, extra_info, expires_at)
    )
    listing_id = c.lastrowid
    conn.commit()

    await interaction.response.defer(ephemeral=True)
    await update_lf_board(interaction.guild)
    await interaction.followup.send(
        f"✅ Created L/F listing **#{listing_id}** ({active_count + 1}/3 active slots used, expires in {clamped_mins} mins) and updated the board!",
        ephemeral=True
    )

@bot.tree.command(name="lfsearch", description="Search active Looking For (L/F) listings")
async def lfsearch(interaction: discord.Interaction, have: str = None, looking: str = None, id: int = None):
    if not await check_license_predicate(interaction):
        return
    eff_id = get_effective_guild_id(interaction.guild.id, "LFList")
    query = "SELECT id, user_id, username, have_text, looking_text, extra_text FROM lf_listings WHERE guild_id = ?"
    params = [eff_id]
    if id is not None:
        query += " AND id = ?"
        params.append(id)
    if have:
        query += " AND LOWER(have_text) LIKE ?"
        params.append(f"%{have.lower()}%")
    if looking:
        query += " AND LOWER(looking_text) LIKE ?"
        params.append(f"%{looking.lower()}%")
    c.execute(query, params)
    results = c.fetchall()
    view = EphemeralLFView(results, interaction.guild.name)
    await interaction.response.send_message(embed=view.build_embed(), view=view, ephemeral=True)

@bot.tree.command(name="lfremove", description="Remove one of your Looking For (L/F) listings")
async def lfremove(interaction: discord.Interaction, listing_id: int):
    if not await check_license_predicate(interaction):
        return
    eff_id = get_effective_guild_id(interaction.guild.id, "LFList")
    c.execute("SELECT user_id FROM lf_listings WHERE guild_id = ? AND id = ?", (eff_id, listing_id))
    row = c.fetchone()
    if not row:
        await interaction.response.send_message(f"❌ Listing **#{listing_id}** not found.", ephemeral=True)
        return
    if row[0] != interaction.user.id and not has_bot_permission(interaction.guild, interaction.user, "VoidPosts"):
        await interaction.response.send_message("❌ You can only delete your own listings.", ephemeral=True)
        return
    c.execute("DELETE FROM lf_listings WHERE guild_id = ? AND id = ?", (eff_id, listing_id))
    conn.commit()
    await interaction.response.defer(ephemeral=True)
    await update_lf_board(interaction.guild)
    await interaction.followup.send(f"🗑️ Removed L/F listing **#{listing_id}**.", ephemeral=True)

@bot.tree.command(name="tradesubmit", description="Submit a completed trade for review and community value voting")
async def tradesubmit(interaction: discord.Interaction, proof: discord.Attachment, your_skins: str, their_skins: str, their_user: str, your_user: str = "None", time_completed: str = "None", your_dna_offered: int = 0, their_dna_offered: int = 0):
    if not await check_license_predicate(interaction):
        return

    c.execute("SELECT pub_channel_id, priv_channel_id FROM tsub_settings WHERE guild_id = ?", (interaction.guild.id,))
    row = c.fetchone()
    if not row or (not row[0] and not row[1]):
        await interaction.response.send_message("❌ Trade submission channels are not configured! Run `/tsubchannelsetpub` or `/tsubchannelsetpriv` first.", ephemeral=True)
        return

    pub_channel_id, priv_channel_id = row
    target_channel = interaction.guild.get_channel(priv_channel_id) or interaction.guild.get_channel(pub_channel_id)
    if not target_channel:
        await interaction.response.send_message("❌ Configured trade submission channel could not be found.", ephemeral=True)
        return

    now_str = datetime.datetime.now().isoformat()
    c.execute(
        "INSERT INTO trade_submissions (guild_id, submitter_id, submitter_name, image_url, status, weight, created_at) VALUES (?, ?, ?, ?, 'pending', 1.0, ?)",
        (interaction.guild.id, interaction.user.id, interaction.user.display_name, proof.url, now_str)
    )
    sub_id = c.lastrowid
    conn.commit()

    embed = discord.Embed(
        title=f"📜 Trade Submission #{sub_id}",
        description=f"Submitted by {interaction.user.mention} (`{interaction.user.id}`)",
        color=discord.Color.orange(),
        timestamp=datetime.datetime.now()
    )
    embed.add_field(name=f"🟢 Your Side ({your_user if your_user != 'None' else interaction.user.display_name})", value=f"**Skins:** {your_skins}\n**DNA:** `{your_dna_offered}`", inline=True)
    embed.add_field(name=f"🔵 Their Side ({their_user})", value=f"**Skins:** {their_skins}\n**DNA:** `{their_dna_offered}`", inline=True)
    if time_completed != "None":
        embed.add_field(name="⏰ Time Completed", value=time_completed, inline=False)
    embed.set_image(url=proof.url)

    try:
        view = PublicTradeVotingView(sub_id=sub_id)
        await target_channel.send(embed=embed, view=view)
        await interaction.response.send_message(f"✅ Trade submission **#{sub_id}** posted in {target_channel.mention}!", ephemeral=True)
    except Exception as e:
        await interaction.response.send_message(f"❌ Failed to post trade submission in {target_channel.mention}: `{e}`", ephemeral=True)

bot.run(DISCORD_TOKEN)
