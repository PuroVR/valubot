import os
import re
import io
import json
import sqlite3
import datetime
import asyncio
import aiohttp
import secrets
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
BOT_VERSION = "v3.5-S"
LAST_UPDATE_DATE = "2026-11-30"

intents = discord.Intents.default()
intents.message_content = True
intents.guilds = True
intents.members = True

class ValUBot(commands.Bot):
    def __init__(self):
        super().__init__(command_prefix="!", intents=intents)

    async def setup_hook(self):
        self.add_view(PublicTradeVotingView(sub_id=0))
        self.add_view(TradeTicketView(creator_id=0, target_id=0))
        self.add_view(LFBoardView(listings=[], guild_id=0))
        self.add_view(SingleSkinVoteView(skin_name="", direction="", ends_at=datetime.datetime.now()))
        self.add_view(CompareSkinVoteView(skin1="", skin2="", ends_at=datetime.datetime.now()))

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

# --- CORE TABLES (Isolated by guild_id) ---
c.execute('''CREATE TABLE IF NOT EXISTS skins 
             (guild_id INTEGER, name TEXT, set_val REAL, voted_val REAL, demand TEXT, category TEXT DEFAULT 'Uncategorized', PRIMARY KEY (guild_id, name))''')
c.execute('''CREATE TABLE IF NOT EXISTS history 
             (guild_id INTEGER, name TEXT, set_val REAL, voted_val REAL, date TEXT)''')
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
             (guild_id INTEGER PRIMARY KEY, channel_id INTEGER, message_id INTEGER)''')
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
        return 0.0, 0.0, "0.0/8"
    eff_id = get_effective_guild_id(guild_id, "ValueList")
    total_set = 0.0
    total_voted = 0.0
    demand_sum = 0.0
    valid_count = 0
    for skin_key in skin_list:
        c.execute("SELECT set_val, voted_val, demand FROM skins WHERE guild_id = ? AND name = ?", (eff_id, skin_key))
        row = c.fetchone()
        if row:
            total_set += row[0]
            total_voted += row[1]
            demand_sum += parse_demand_value(row[2])
            valid_count += 1
    if valid_count == 0:
        return 0.0, 0.0, "0.0/8"
    avg_demand = round(demand_sum / valid_count, 1)
    return round(total_set, 1), round(total_voted, 1), f"{avg_demand}/8"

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
    u1_field = f"🛡️ **Total Set Value:** `{u1_set}`\n🗳️ **Total Voted Value:** `{u1_voted}`\n📊 **Average Demand:** `{u1_demand}`\n───────────────\n{u1_items_str}"
    u2_field = f"🛡️ **Total Set Value:** `{u2_set}`\n🗳️ **Total Voted Value:** `{u2_voted}`\n📊 **Average Demand:** `{u2_demand}`\n───────────────\n{u2_items_str}"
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

def validate_skin_list(guild_id: int, skin_string: str) -> tuple[bool, str, list[str]]:
    eff_id = get_effective_guild_id(guild_id, "ValueList")
    skin_names = [s.strip() for s in skin_string.split(",")]
    for name in skin_names:
        resolved, ambiguous = resolve_skin(guild_id, name)
        if ambiguous:
            return False, f"Ambiguous: {name}", ambiguous
        c.execute("SELECT name FROM skins WHERE guild_id = ? AND name = ?", (eff_id, resolved))
        if not c.fetchone():
            return False, name, []
    return True, "", []

def is_blacklisted(member: discord.Member, guild_id: int) -> bool:
    c.execute("SELECT role_id FROM blacklist_role_settings WHERE guild_id = ?", (guild_id,))
    row = c.fetchone()
    if not row:
        return False
    blacklist_role_id = row[0]
    return any(role.id == blacklist_role_id for role in member.roles)

def get_user_vote_impact(guild: discord.Guild, member: discord.Member) -> float:
    c.execute("SELECT role_id, impact_value FROM role_impacts WHERE guild_id = ?", (guild.id,))
    rows = c.fetchall()
    highest_impact = 0.0
    for role_id, impact in rows:
        role = guild.get_role(role_id)
        if role and role in member.roles:
            if impact > highest_impact:
                highest_impact = impact
    if highest_impact > 0.0:
        return highest_impact
    if member.id == guild.owner_id:
        return 1.0
    c.execute("SELECT role_id FROM vote_role_settings WHERE guild_id = ?", (guild.id,))
    row = c.fetchone()
    if not row:
        return 0.2
    required_role_id = row[0]
    if any(role.id == required_role_id for role in member.roles):
        return 0.2
    return 0.0

def check_voter_permissions(interaction: discord.Interaction) -> bool:
    if is_blacklisted(interaction.user, interaction.guild.id):
        return False
    if interaction.user.id == interaction.guild.owner_id:
        return True
    c.execute("SELECT role_id FROM vote_role_settings WHERE guild_id = ?", (interaction.guild.id,))
    row = c.fetchone()
    if not row:
        return True
    required_role_id = row[0]
    return any(role.id == required_role_id for role in interaction.user.roles)

def update_skin_value_delta(guild_id: int, skin_name: str, delta: float):
    eff_id = get_effective_guild_id(guild_id, "VotedValue")
    if eff_id == guild_id:
        eff_id = get_effective_guild_id(guild_id, "ValueList")
    c.execute("SELECT set_val, voted_val FROM skins WHERE guild_id = ? AND name = ?", (eff_id, skin_name))
    row = c.fetchone()
    if not row:
        return
    set_val, old_voted = row
    new_voted = max(0.1, round(old_voted + delta, 2))
    today = datetime.date.today().strftime("%Y-%m-%d")
    c.execute("UPDATE skins SET voted_val = ? WHERE guild_id = ? AND name = ?", (new_voted, eff_id, skin_name))
    c.execute("INSERT INTO history (guild_id, name, set_val, voted_val, date) VALUES (?, ?, ?, ?, ?)", (eff_id, skin_name, set_val, new_voted, today))
    conn.commit()

# --- REFERENCE CHANNEL PARSER & SCANNER ---
def parse_skin_message(content: str, embeds: list) -> tuple[str | None, float | None, str | None, str | None, int]:
    """
    Parses a message for [Name, Value, Demand, Tier].
    Returns: (skin_name, val, demand, tier, match_score)
    match_score:
      4 = All 4 present (Green Check)
      1-3 = Some present (Red Exclamation)
      0 = Unrecognized format (Red X)
    """
    text_to_parse = content
    if not text_to_parse and embeds:
        emb = embeds[0]
        text_to_parse = f"{emb.title or ''}\n{emb.description or ''}\n" + "\n".join([f"{f.name}: {f.value}" for f in emb.fields])

    if not text_to_parse:
        return None, None, None, None, 0

    lines = [line.strip() for line in text_to_parse.split('\n') if line.strip()]
    skin_name, val, demand, tier = None, None, None, None
    found_count = 0

    # Parse labeled lines
    for line in lines:
        lower_line = line.lower()
        if lower_line.startswith("skin:") or lower_line.startswith("item:") or lower_line.startswith("name:"):
            skin_name = line.split(":", 1)[1].strip().lower()
            if skin_name:
                found_count += 1
        elif lower_line.startswith("value:") or lower_line.startswith("set value:"):
            try:
                val = float(line.split(":", 1)[1].strip().replace(",", ""))
                found_count += 1
            except ValueError:
                pass
        elif lower_line.startswith("demand:"):
            demand = line.split(":", 1)[1].strip()
            if demand:
                found_count += 1
        elif lower_line.startswith("tier:") or lower_line.startswith("category:") or lower_line.startswith("cat:"):
            tier = line.split(":", 1)[1].strip()
            if tier:
                found_count += 1

    # Fallback for strict order (Name, Value, Demand, Tier) if labels aren't used
    if found_count == 0 and len(lines) >= 1:
        # Check if line 2 is a valid float so random chat messages get a Red X instead of a partial match
        if len(lines) >= 2:
            try:
                val = float(lines[1].replace(",", ""))
                skin_name = lines[0].lower()
                found_count = 2
                if len(lines) >= 3:
                    demand = lines[2]
                    found_count = 3
                if len(lines) >= 4:
                    tier = lines[3]
                    found_count = 4
            except ValueError:
                return None, None, None, None, 0
        else:
            return None, None, None, None, 0

    if found_count == 4 and skin_name and val is not None and demand and tier:
        return skin_name, val, demand, tier, 4
    elif found_count > 0:
        return skin_name, val, demand, tier, found_count
    return None, None, None, None, 0

async def apply_reference_reaction(message: discord.Message, score: int):
    target_emoji = "✅" if score == 4 else ("❗" if score > 0 else "❌")
    try:
        for reaction in message.reactions:
            if reaction.me and str(reaction.emoji) != target_emoji:
                await message.remove_reaction(reaction.emoji, bot.user)
        if target_emoji not in [str(r.emoji) for r in message.reactions if r.me]:
            await message.add_reaction(target_emoji)
    except Exception:
        pass

async def scan_reference_channel(guild: discord.Guild, channel: discord.TextChannel) -> tuple[int, int, int]:
    """Scans the reference channel, updates/syncs valid skins, removes orphaned skins, and returns stats."""
    eff_id = get_effective_guild_id(guild.id, "ValueList")
    count_added = 0
    count_updated = 0
    scanned_skins = set()

    async for message in channel.history(limit=500):
        if message.author.bot and message.author.id == bot.user.id:
            continue
        
        skin_name, val, demand, tier, score = parse_skin_message(message.content, message.embeds)
        await apply_reference_reaction(message, score)

        if score == 4 and skin_name and val is not None:
            scanned_skins.add(skin_name)
            c.execute("SELECT voted_val FROM skins WHERE guild_id = ? AND name = ?", (eff_id, skin_name))
            existing = c.fetchone()
            voted_val = existing[0] if existing else val
            
            today = datetime.date.today().strftime("%Y-%m-%d")
            c.execute("REPLACE INTO skins (guild_id, name, set_val, voted_val, demand, category) VALUES (?, ?, ?, ?, ?, ?)",
                      (eff_id, skin_name, val, voted_val, demand, tier))
            c.execute("INSERT INTO history (guild_id, name, set_val, voted_val, date) VALUES (?, ?, ?, ?, ?)",
                      (eff_id, skin_name, val, voted_val, today))
            if existing:
                count_updated += 1
            else:
                count_added += 1

    # Remove skins that are in the database but no longer present in the reference channel
    c.execute("SELECT name FROM skins WHERE guild_id = ?", (eff_id,))
    db_skins = [row[0] for row in c.fetchall()]
    orphaned_skins = [s for s in db_skins if s not in scanned_skins]
    
    if orphaned_skins:
        placeholders = ",".join("?" for _ in orphaned_skins)
        c.execute(f"DELETE FROM skins WHERE guild_id = ? AND name IN ({placeholders})", [eff_id] + orphaned_skins)
        c.execute(f"DELETE FROM history WHERE guild_id = ? AND name IN ({placeholders})", [eff_id] + orphaned_skins)

    conn.commit()
    return count_added, count_updated, len(orphaned_skins)

@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild:
        await bot.process_commands(message)
        return

    c.execute("SELECT channel_id FROM valuereference_settings WHERE guild_id = ?", (message.guild.id,))
    row = c.fetchone()
    if row and row[0] == message.channel.id:
        if is_guild_licensed(message.guild.id):
            skin_name, val, demand, tier, score = parse_skin_message(message.content, message.embeds)
            await apply_reference_reaction(message, score)
            if score == 4 and skin_name and val is not None:
                eff_id = get_effective_guild_id(message.guild.id, "ValueList")
                c.execute("SELECT voted_val FROM skins WHERE guild_id = ? AND name = ?", (eff_id, skin_name))
                existing = c.fetchone()
                voted_val = existing[0] if existing else val
                today = datetime.date.today().strftime("%Y-%m-%d")
                c.execute("REPLACE INTO skins (guild_id, name, set_val, voted_val, demand, category) VALUES (?, ?, ?, ?, ?, ?)",
                          (eff_id, skin_name, val, voted_val, demand, tier))
                c.execute("INSERT INTO history (guild_id, name, set_val, voted_val, date) VALUES (?, ?, ?, ?, ?)",
                          (eff_id, skin_name, val, voted_val, today))
                conn.commit()
                await update_valuelist_board(message.guild)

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
    c.execute("SELECT channel_id, message_id FROM valuelist_settings WHERE guild_id = ?", (guild.id,))
    setting = c.fetchone()
    if not setting or not setting[0]:
        return
    channel_id, message_id = setting
    channel = guild.get_channel(channel_id)
    if not channel:
        return
    c.execute("SELECT name, set_val, voted_val, demand, category FROM skins WHERE guild_id = ? ORDER BY voted_val DESC", (eff_id,))
    skins = c.fetchall()
    embed = discord.Embed(title="📈 Live Dinosaur Value List", color=discord.Color.gold(), timestamp=datetime.datetime.now())
    if not skins:
        embed.description = "No verified skins tracked yet! Add valid messages to your reference channel and run `/vupdate`."
    else:
        categories = {}
        for name, set_val, voted_val, demand, cat in skins:
            cat_name = cat if cat else "Uncategorized"
            if cat_name not in categories:
                categories[cat_name] = []
            categories[cat_name].append(f"**{name.title()}** — Voted: `{voted_val}` | Set: `{set_val}` | Demand: `{demand}`")
        for cat_name, items in categories.items():
            current_chunk = []
            current_length = 0
            chunk_index = 1
            for item in items:
                line_len = len(item) + 1
                if current_length + line_len > 1000:
                    field_title = f"📁 {cat_name} (Part {chunk_index})" if chunk_index > 1 or len(current_chunk) < len(items) else f"📁 {cat_name}"
                    if chunk_index == 1:
                        field_title = f"📁 {cat_name} (Part 1)"
                    embed.add_field(name=field_title, value="\n".join(current_chunk), inline=False)
                    current_chunk = [item]
                    current_length = line_len
                    chunk_index += 1
                else:
                    current_chunk.append(item)
                    current_length += line_len
            if current_chunk:
                field_title = f"📁 {cat_name} (Part {chunk_index})" if chunk_index > 1 else f"📁 {cat_name}"
                embed.add_field(name=field_title, value="\n".join(current_chunk), inline=False)
    embed.set_footer(text="Updates automatically every 5 minutes")
    try:
        if message_id:
            try:
                msg = await channel.fetch_message(message_id)
                await msg.edit(embed=embed, view=None)
                return
            except discord.NotFound:
                pass
        msg = await channel.send(embed=embed)
        c.execute("UPDATE valuelist_settings SET message_id = ? WHERE guild_id = ?", (msg.id, guild.id))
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

# --- COMMAND DEPLOYMENT & AUDIT LOGGING ---
EXPECTED_COMMANDS = [
    "generatekey", "revokekey", "key", "accessrole", "link",
    "help", "info", "postupdatelog", "say",
    "blacklistroleset", "blacklist",
    "pollchannelset", "setvoterole", "wflchannelset", "lfchannelset",
    "valuelistchannelset", "valuereference", "vupdate",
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

# --- BOT OWNER LICENSING COMMANDS (/generatekey, /revokekey & /key) ---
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
    embed.set_footer(text="This key expires in 20 minutes and can only be used once.")
    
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
    c.execute("SELECT is_active FROM guild_licenses WHERE guild_id = ?", (target_guild_id,))
    row = c.fetchone()
    
    if not row or row[0] == 0:
        await interaction.response.send_message(f"❌ Server ID `{target_guild_id}` does not currently have an active license.", ephemeral=True)
        return
    
    c.execute("UPDATE guild_licenses SET is_active = 0 WHERE guild_id = ?", (target_guild_id,))
    c.execute("DELETE FROM server_links WHERE source_guild_id = ? OR target_guild_id = ?", (target_guild_id, target_guild_id))
    conn.commit()
    
    await interaction.response.send_message(f"🔒 License for Server ID `{target_guild_id}` has been **revoked** and any active server links were severed.", ephemeral=True)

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
    
    await interaction.response.send_message(
        "🎉 **Success!** This server has been unlocked. As the **Server Owner**, only you can run administrative commands until you assign role permissions with `/accessrole`.",
        ephemeral=True
    )

# --- SERVER OWNER ROLE ACCESS CONTROL (/accessrole) ---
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
            await interaction.response.send_message("ℹ️ No roles have been granted bot permissions yet. Only you (the Server Owner) can use admin commands.", ephemeral=True)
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
        c.execute("REPLACE INTO role_permissions (guild_id, role_id, permission) VALUES (?, ?, ?)",
                  (interaction.guild.id, role.id, permission))
        conn.commit()
        await interaction.response.send_message(f"✅ Granted `{permission}` permission to {role.mention}.", ephemeral=True)
    elif action == "revoke":
        c.execute("DELETE FROM role_permissions WHERE guild_id = ? AND role_id = ? AND permission = ?",
                  (interaction.guild.id, role.id, permission))
        conn.commit()
        await interaction.response.send_message(f"🗑️ Revoked `{permission}` permission from {role.mention}.", ephemeral=True)

# --- CROSS-SERVER LINKING COMMAND (/link) ---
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
        
        c.execute("INSERT INTO link_tokens (token, source_guild_id, feature_type, expires_at) VALUES (?, ?, ?, ?)",
                  (token, interaction.guild.id, feature, expires_at))
        conn.commit()
        
        embed = discord.Embed(title=f"🔗 Feature Link Token: {feature}", color=discord.Color.blurple())
        embed.description = f"Share this linking token with the target server owner/admin.\n\n**Token:** `{token}`\n\n*(Valid for 15 minutes)*"
        await interaction.response.send_message(embed=embed, ephemeral=True)

class LinkFeatureView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=60)
        self.add_item(LinkFeatureSelect())

@bot.tree.command(name="link", description="Link server features (ValueList, VotedValue, ValuePolls, LFList, A/D) using tokens")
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
    
    c.execute("REPLACE INTO server_links (source_guild_id, target_guild_id, feature_type) VALUES (?, ?, ?)",
              (source_guild_id, interaction.guild.id, feature_type))
    c.execute("DELETE FROM link_tokens WHERE token = ?", (clean_token,))
    conn.commit()
    
    await interaction.response.send_message(f"✅ Successfully linked **{feature_type}** with source server ID `{source_guild_id}`!", ephemeral=True)

# --- VOTE VIEWS ---
class SingleSkinVoteView(discord.ui.View):
    def __init__(self, skin_name: str, direction: str, ends_at: datetime.datetime):
        super().__init__(timeout=None)
        self.skin_name = skin_name
        self.direction = direction
        self.ends_at = ends_at
        self.voted_users = set()

        if not self.direction:
            self.yes_btn.label = "Rise"
            self.yes_btn.style = discord.ButtonStyle.green
            self.no_btn.label = "Fall"
            self.no_btn.style = discord.ButtonStyle.red

    def check_expired(self) -> bool:
        return datetime.datetime.now() > self.ends_at

    @discord.ui.button(label="Yes", style=discord.ButtonStyle.green, custom_id="vote_yes")
    async def yes_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_guild_licensed(interaction.guild.id):
            await interaction.response.send_message("❌ Server license expired or revoked.", ephemeral=True)
            return
        if is_blacklisted(interaction.user, interaction.guild.id):
            await interaction.response.send_message("❌ You are blacklisted and cannot vote on value polls.", ephemeral=True)
            return
        if self.check_expired():
            await interaction.response.send_message("❌ This poll has expired (48-hour limit reached).", ephemeral=True)
            return
        if not check_voter_permissions(interaction):
            await interaction.response.send_message("❌ You do not have the required role to vote on value polls.", ephemeral=True)
            return
        if interaction.user.id in self.voted_users:
            await interaction.response.send_message("❌ You have already voted on this poll!", ephemeral=True)
            return
        self.voted_users.add(interaction.user.id)
        
        impact = get_user_vote_impact(interaction.guild, interaction.user)
        delta = impact if (not self.direction or self.direction == "rise") else -impact
        
        update_skin_value_delta(interaction.guild.id, self.skin_name, delta)
        await update_valuelist_board(interaction.guild)
        await interaction.response.send_message(f"✅ Vote recorded! Voted value adjusted by `{delta:+.2f}`.", ephemeral=True)

    @discord.ui.button(label="Same", style=discord.ButtonStyle.secondary, custom_id="vote_same")
    async def same_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_guild_licensed(interaction.guild.id):
            await interaction.response.send_message("❌ Server license expired or revoked.", ephemeral=True)
            return
        if is_blacklisted(interaction.user, interaction.guild.id):
            await interaction.response.send_message("❌ You are blacklisted and cannot vote on value polls.", ephemeral=True)
            return
        if self.check_expired():
            await interaction.response.send_message("❌ This poll has expired (48-hour limit reached).", ephemeral=True)
            return
        if not check_voter_permissions(interaction):
            await interaction.response.send_message("❌ You do not have the required role to vote on value polls.", ephemeral=True)
            return
        if interaction.user.id in self.voted_users:
            await interaction.response.send_message("❌ You have already voted on this poll!", ephemeral=True)
            return
        self.voted_users.add(interaction.user.id)
        await interaction.response.send_message("✅ Vote recorded as Neutral (No value change).", ephemeral=True)

    @discord.ui.button(label="No", style=discord.ButtonStyle.red, custom_id="vote_no")
    async def no_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_guild_licensed(interaction.guild.id):
            await interaction.response.send_message("❌ Server license expired or revoked.", ephemeral=True)
            return
        if is_blacklisted(interaction.user, interaction.guild.id):
            await interaction.response.send_message("❌ You are blacklisted and cannot vote on value polls.", ephemeral=True)
            return
        if self.check_expired():
            await interaction.response.send_message("❌ This poll has expired (48-hour limit reached).", ephemeral=True)
            return
        if not check_voter_permissions(interaction):
            await interaction.response.send_message("❌ You do not have the required role to vote on value polls.", ephemeral=True)
            return
        if interaction.user.id in self.voted_users:
            await interaction.response.send_message("❌ You have already voted on this poll!", ephemeral=True)
            return
        self.voted_users.add(interaction.user.id)
        
        impact = get_user_vote_impact(interaction.guild, interaction.user)
        delta = -impact if (not self.direction or self.direction == "rise") else impact
        
        update_skin_value_delta(interaction.guild.id, self.skin_name, delta)
        await update_valuelist_board(interaction.guild)
        await interaction.response.send_message(f"✅ Vote recorded! Voted value adjusted by `{delta:+.2f}`.", ephemeral=True)

class CompareSelect(discord.ui.Select):
    def __init__(self, skin1: str, skin2: str, parent_view):
        self.skin1 = skin1
        self.skin2 = skin2
        self.parent_view = parent_view
        options = [
            discord.SelectOption(label=skin1.title(), value=skin1, description=f"Vote {skin1.title()} is worth more"),
            discord.SelectOption(label=skin2.title(), value=skin2, description=f"Vote {skin2.title()} is worth more"),
            discord.SelectOption(label="Both Values are Fine", value="both_fine", description="Neither is worth more (Neutral vote)")
        ]
        super().__init__(placeholder="Select which skin is worth more...", min_values=1, max_values=1, options=options, custom_id="compare_select")

    async def callback(self, interaction: discord.Interaction):
        if not is_guild_licensed(interaction.guild.id):
            await interaction.response.send_message("❌ Server license expired or revoked.", ephemeral=True)
            return
        if is_blacklisted(interaction.user, interaction.guild.id):
            await interaction.response.send_message("❌ You are blacklisted and cannot vote on comparison polls.", ephemeral=True)
            return
        if self.parent_view.check_expired():
            await interaction.response.send_message("❌ This comparison poll has expired (48-hour limit reached).", ephemeral=True)
            return
        if not check_voter_permissions(interaction):
            await interaction.response.send_message("❌ You do not have the required role to vote on value polls.", ephemeral=True)
            return
        if interaction.user.id in self.parent_view.voted_users:
            await interaction.response.send_message("❌ You have already voted on this comparison!", ephemeral=True)
            return
        
        chosen_val = self.values[0]
        self.parent_view.voted_users.add(interaction.user.id)

        if chosen_val == "both_fine":
            await interaction.response.send_message("✅ Vote recorded as Neutral! Both skin values remain unchanged.", ephemeral=True)
        else:
            chosen_skin = chosen_val
            other_skin = self.skin2 if chosen_skin == self.skin1 else self.skin1
            update_skin_value_delta(interaction.guild.id, chosen_skin, 0.3)
            update_skin_value_delta(interaction.guild.id, other_skin, -0.3)
            await update_valuelist_board(interaction.guild)
            await interaction.response.send_message(f"✅ Vote recorded! **{chosen_skin.title()}** value increased and **{other_skin.title()}** value decreased.", ephemeral=True)

class CompareSkinVoteView(discord.ui.View):
    def __init__(self, skin1: str, skin2: str, ends_at: datetime.datetime):
        super().__init__(timeout=None)
        self.skin1 = skin1
        self.skin2 = skin2
        self.ends_at = ends_at
        self.voted_users = set()
        self.add_item(CompareSelect(skin1, skin2, self))

    def check_expired(self) -> bool:
        return datetime.datetime.now() > self.ends_at

# --- INTERACTIVE VIEWS ---
class TradeTicketView(discord.ui.View):
    def __init__(self, creator_id: int, target_id: int):
        super().__init__(timeout=None)
        self.creator_id = creator_id
        self.target_id = target_id

    @discord.ui.button(label="Cancel / Close Trade", style=discord.ButtonStyle.red, emoji="🔒", custom_id="close_trade")
    async def close_trade(self, interaction: discord.Interaction, button: discord.ui.Button):
        c.execute("SELECT user1_id, user2_id FROM active_trades WHERE channel_id = ?", (interaction.channel.id,))
        row = c.fetchone()
        u1 = row[0] if row else self.creator_id
        u2 = row[1] if row else self.target_id

        if interaction.user.id not in [u1, u2] and interaction.user.id != interaction.guild.owner_id:
            await interaction.response.send_message("❌ Only the participants or the Server Owner can close this trade channel.", ephemeral=True)
            return
        
        c.execute("DELETE FROM active_trades WHERE channel_id = ?", (interaction.channel.id,))
        conn.commit()
        await interaction.response.send_message("🔒 Closing trade channel in 5 seconds...", ephemeral=True)
        await asyncio.sleep(5)
        await interaction.channel.delete()

class ADView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.accepts = set()
        self.fairs = set()
        self.declines = set()

    async def update_labels(self, inter: discord.Interaction):
        for child in self.children:
            if child.custom_id == "accept":
                child.label = f"🟢 Accept ({len(self.accepts)})"
            elif child.custom_id == "fair":
                child.label = f"🟡 Fair ({len(self.fairs)})"
            elif child.custom_id == "decline":
                child.label = f"🔴 Decline ({len(self.declines)})"
        await inter.message.edit(view=self)

    @discord.ui.button(label="🟢 Accept (0)", style=discord.ButtonStyle.secondary, custom_id="accept")
    async def accept_btn(self, inter: discord.Interaction, button: discord.ui.Button):
        if not is_guild_licensed(inter.guild.id):
            await inter.response.send_message("❌ Server license expired or revoked.", ephemeral=True)
            return
        if is_blacklisted(inter.user, inter.guild.id):
            await inter.response.send_message("❌ You are blacklisted and cannot participate in A/D messages.", ephemeral=True)
            return
        uid = inter.user.id
        self.fairs.discard(uid)
        self.declines.discard(uid)
        if uid in self.accepts:
            self.accepts.remove(uid)
            await inter.response.send_message("Removed your **Accept** vote.", ephemeral=True)
        else:
            self.accepts.add(uid)
            await inter.response.send_message("Voted **Accept**!", ephemeral=True)
        await self.update_labels(inter)

    @discord.ui.button(label="🟡 Fair (0)", style=discord.ButtonStyle.secondary, custom_id="fair")
    async def fair_btn(self, inter: discord.Interaction, button: discord.ui.Button):
        if not is_guild_licensed(inter.guild.id):
            await inter.response.send_message("❌ Server license expired or revoked.", ephemeral=True)
            return
        if is_blacklisted(inter.user, inter.guild.id):
            await inter.response.send_message("❌ You are blacklisted and cannot participate in A/D messages.", ephemeral=True)
            return
        uid = inter.user.id
        self.accepts.discard(uid)
        self.declines.discard(uid)
        if uid in self.fairs:
            self.fairs.remove(uid)
            await inter.response.send_message("Removed your **Fair** vote.", ephemeral=True)
        else:
            self.fairs.add(uid)
            await inter.response.send_message("Voted **Fair**!", ephemeral=True)
        await self.update_labels(inter)

    @discord.ui.button(label="🔴 Decline (0)", style=discord.ButtonStyle.secondary, custom_id="decline")
    async def decline_btn(self, inter: discord.Interaction, button: discord.ui.Button):
        if not is_guild_licensed(inter.guild.id):
            await inter.response.send_message("❌ Server license expired or revoked.", ephemeral=True)
            return
        if is_blacklisted(inter.user, inter.guild.id):
            await inter.response.send_message("❌ You are blacklisted and cannot participate in A/D messages.", ephemeral=True)
            return
        uid = inter.user.id
        self.accepts.discard(uid)
        self.fairs.discard(uid)
        if uid in self.declines:
            self.declines.remove(uid)
            await inter.response.send_message("Removed your **Decline** vote.", ephemeral=True)
        else:
            self.declines.add(uid)
            await inter.response.send_message("Voted **Decline**!", ephemeral=True)
        await self.update_labels(inter)

def extract_sub_id_from_message(message: discord.Message) -> int:
    if message.embeds and message.embeds[0].title:
        match = re.search(r"#(\d+)", message.embeds[0].title)
        if match:
            return int(match.group(1))
    return 0

class SkinSelectModal(discord.ui.Modal, title="Endorse Item Value"):
    skin_input = discord.ui.TextInput(label="Which item/skin are you endorsing?", placeholder="e.g. T-Rex")

    def __init__(self, vote_type: str, sub_id: int):
        super().__init__()
        self.vote_type = vote_type
        self.sub_id = sub_id

    async def on_submit(self, interaction: discord.Interaction):
        if not is_guild_licensed(interaction.guild.id):
            await interaction.response.send_message("❌ Server license expired or revoked.", ephemeral=True)
            return
        if is_blacklisted(interaction.user, interaction.guild.id):
            await interaction.response.send_message("❌ You are blacklisted and cannot vote in trades.", ephemeral=True)
            return
        if self.sub_id <= 0:
            await interaction.response.send_message("❌ This post is from an older bot version! Ask an admin to run `/resend` on it.", ephemeral=True)
            return
        impact = get_user_vote_impact(interaction.guild, interaction.user)
        if impact <= 0.0:
            await interaction.response.send_message("❌ You do not have a role with voting permissions to impact values.", ephemeral=True)
            return
        c.execute("SELECT submitter_id, status, weight FROM trade_submissions WHERE id = ?", (self.sub_id,))
        sub_row = c.fetchone()
        if not sub_row:
            await interaction.response.send_message("❌ Submission no longer exists.", ephemeral=True)
            return
        submitter_id, status, sub_weight = sub_row
        if interaction.user.id == submitter_id:
            await interaction.response.send_message("❌ You cannot vote on your own trade submission!", ephemeral=True)
            return
        if status == "Voided":
            await interaction.response.send_message("❌ This submission has been voided.", ephemeral=True)
            return
        resolved_skin, ambiguous_list = resolve_skin(interaction.guild.id, self.skin_input.value)
        if ambiguous_list:
            matches_str = ", ".join([f"**{m.title()}**" for m in ambiguous_list])
            await interaction.response.send_message(f"❌ Shorthand **'{self.skin_input.value}'** matches multiple items. Did you mean: {matches_str}?", ephemeral=True)
            return
        eff_id = get_effective_guild_id(interaction.guild.id, "VotedValue")
        if eff_id == interaction.guild.id:
            eff_id = get_effective_guild_id(interaction.guild.id, "ValueList")
        c.execute("SELECT set_val, voted_val, demand FROM skins WHERE guild_id = ? AND name = ?", (eff_id, resolved_skin))
        skin_row = c.fetchone()
        if not skin_row:
            await interaction.response.send_message(f"❌ Skin **{self.skin_input.value}** not found in database.", ephemeral=True)
            return
        set_val, old_voted, demand = skin_row
        effective_impact = impact * sub_weight
        if self.vote_type == "green":
            new_voted = round(old_voted + effective_impact, 2)
            msg_text = "Accept (Increase) vote"
        elif self.vote_type == "red":
            new_voted = max(0.1, round(old_voted - effective_impact, 2))
            msg_text = "Decline (Decrease) vote"
        else:
            new_voted = old_voted
            msg_text = "Fair (Neutral) vote"
        today = datetime.date.today().strftime("%Y-%m-%d")
        c.execute("UPDATE skins SET voted_val = ? WHERE guild_id = ? AND name = ?", (new_voted, eff_id, resolved_skin))
        c.execute("INSERT INTO history (guild_id, name, set_val, voted_val, date) VALUES (?, ?, ?, ?, ?)", (eff_id, resolved_skin, set_val, new_voted, today))
        c.execute("INSERT INTO votes (guild_id, sub_id, user_id, skin_name, vote_type, impact_value) VALUES (?, ?, ?, ?, ?, ?)", 
                  (eff_id, self.sub_id, interaction.user.id, resolved_skin, self.vote_type, effective_impact))
        conn.commit()
        await update_valuelist_board(interaction.guild)
        await interaction.response.send_message(f"✅ Recorded your **{resolved_skin.title()}** {msg_text}! Voted value updated to **{new_voted}**.", ephemeral=True)

class PublicTradeVotingView(discord.ui.View):
    def __init__(self, sub_id: int = 0):
        super().__init__(timeout=None)
        self.sub_id = sub_id

    def get_active_sub_id(self, interaction: discord.Interaction) -> int:
        if self.sub_id > 0:
            return self.sub_id
        return extract_sub_id_from_message(interaction.message)

    @discord.ui.button(label="Accept / Increase", style=discord.ButtonStyle.green, emoji="🟢", custom_id="tsub_green")
    async def green_vote(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_guild_licensed(interaction.guild.id):
            await interaction.response.send_message("❌ Server license expired or revoked.", ephemeral=True)
            return
        if is_blacklisted(interaction.user, interaction.guild.id):
            await interaction.response.send_message("❌ You are blacklisted and cannot vote in trades.", ephemeral=True)
            return
        active_id = self.get_active_sub_id(interaction)
        if active_id <= 0:
            await interaction.response.send_message("❌ This post is broken from an older version! Ask an admin to run `/resend`.", ephemeral=True)
            return
        await interaction.response.send_modal(SkinSelectModal("green", active_id))

    @discord.ui.button(label="Fair / Keep", style=discord.ButtonStyle.secondary, emoji="🟡", custom_id="tsub_yellow")
    async def yellow_vote(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_guild_licensed(interaction.guild.id):
            await interaction.response.send_message("❌ Server license expired or revoked.", ephemeral=True)
            return
        if is_blacklisted(interaction.user, interaction.guild.id):
            await interaction.response.send_message("❌ You are blacklisted and cannot vote in trades.", ephemeral=True)
            return
        active_id = self.get_active_sub_id(interaction)
        if active_id <= 0:
            await interaction.response.send_message("❌ This post is broken from an older version! Ask an admin to run `/resend`.", ephemeral=True)
            return
        await interaction.response.send_modal(SkinSelectModal("yellow", active_id))

    @discord.ui.button(label="Decline / Lower", style=discord.ButtonStyle.red, emoji="🔴", custom_id="tsub_red")
    async def red_vote(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_guild_licensed(interaction.guild.id):
            await interaction.response.send_message("❌ Server license expired or revoked.", ephemeral=True)
            return
        if is_blacklisted(interaction.user, interaction.guild.id):
            await interaction.response.send_message("❌ You are blacklisted and cannot vote in trades.", ephemeral=True)
            return
        active_id = self.get_active_sub_id(interaction)
        if active_id <= 0:
            await interaction.response.send_message("❌ This post is broken from an older version! Ask an admin to run `/resend`.", ephemeral=True)
            return
        await interaction.response.send_modal(SkinSelectModal("red", active_id))

    @discord.ui.button(label="Void Post", style=discord.ButtonStyle.grey, emoji="✖️", custom_id="tsub_void")
    async def void_vote(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not has_bot_permission(interaction.guild, interaction.user, "VoidPosts"):
            await interaction.response.send_message("❌ Access Denied: Requires `VoidPosts` permission.", ephemeral=True)
            return
        active_id = self.get_active_sub_id(interaction)
        if active_id <= 0:
            await interaction.response.send_message("❌ This post is broken from an older version! Use `/resend` to clean it up.", ephemeral=True)
            return
        c.execute("DELETE FROM votes WHERE sub_id = ?", (active_id,))
        c.execute("UPDATE trade_submissions SET status = 'Voided' WHERE id = ?", (active_id,))
        conn.commit()
        await update_valuelist_board(interaction.guild)
        for child in self.children:
            child.disabled = True
        await interaction.message.edit(view=self)
        await interaction.response.send_message("✖️ Post successfully voided. All votes reverted.", ephemeral=True)

class PrivateModReviewView(discord.ui.View):
    def __init__(self, sub_id: int):
        super().__init__(timeout=None)
        self.sub_id = sub_id

    @discord.ui.button(label="Approve (Boost Weight)", style=discord.ButtonStyle.green, emoji="✅")
    async def approve(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not has_bot_permission(interaction.guild, interaction.user, "VoidPosts"):
            await interaction.response.send_message("❌ Access Denied: Requires `VoidPosts` permission.", ephemeral=True)
            return
        c.execute("UPDATE trade_submissions SET status = 'Approved', weight = 1.5 WHERE id = ?", (self.sub_id,))
        conn.commit()
        for child in self.children:
            child.disabled = True
        await interaction.message.edit(content=f"✅ **Approved by {interaction.user.mention}** (Vote weight boosted to 1.5x).", view=self)
        await interaction.response.send_message("Submission approved with boost!", ephemeral=True)

    @discord.ui.button(label="Stale (Standard)", style=discord.ButtonStyle.blurple, emoji="⚖️")
    async def stale(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not has_bot_permission(interaction.guild, interaction.user, "VoidPosts"):
            await interaction.response.send_message("❌ Access Denied: Requires `VoidPosts` permission.", ephemeral=True)
            return
        c.execute("UPDATE trade_submissions SET status = 'Stale', weight = 1.0 WHERE id = ?", (self.sub_id,))
        conn.commit()
        for child in self.children:
            child.disabled = True
        await interaction.message.edit(content=f"⚖️ **Marked Stale by {interaction.user.mention}** (Standard weight 1.0x).", view=self)
        await interaction.response.send_message("Submission marked stale.", ephemeral=True)

    @discord.ui.button(label="Void", style=discord.ButtonStyle.gray, emoji="✖️")
    async def void(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not has_bot_permission(interaction.guild, interaction.user, "VoidPosts"):
            await interaction.response.send_message("❌ Access Denied: Requires `VoidPosts` permission.", ephemeral=True)
            return
        c.execute("DELETE FROM votes WHERE sub_id = ?", (self.sub_id,))
        c.execute("UPDATE trade_submissions SET status = 'Voided' WHERE id = ?", (self.sub_id,))
        conn.commit()
        await update_valuelist_board(interaction.guild)
        for child in self.children:
            child.disabled = True
        await interaction.message.edit(content=f"✖️ **Voided by {interaction.user.mention}** (Votes reverted).", view=self)
        await interaction.response.send_message("Submission voided and votes reverted.", ephemeral=True)

    @discord.ui.button(label="Delete", style=discord.ButtonStyle.red, emoji="🗑️")
    async def delete(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not has_bot_permission(interaction.guild, interaction.user, "VoidPosts"):
            await interaction.response.send_message("❌ Access Denied: Requires `VoidPosts` permission.", ephemeral=True)
            return
        c.execute("DELETE FROM votes WHERE sub_id = ?", (self.sub_id,))
        c.execute("DELETE FROM trade_submissions WHERE id = ?", (self.sub_id,))
        conn.commit()
        await update_valuelist_board(interaction.guild)
        await interaction.message.delete()
        await interaction.response.send_message("🗑️ Submission deleted and votes reverted.", ephemeral=True)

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
        current_chunk = self.listings[start:end]
        for item_id, user_id, username, have, looking, extra in current_chunk:
            field_name = f"🆔 #{item_id} | Posted by {username}"
            field_val = f"🟢 **Have:** {have}\n🎯 **Looking For:** {looking}"
            if extra and extra != "None":
                field_val += f"\n📝 **Note:** {extra}"
            embed.add_field(name=field_name, value=field_val, inline=False)
        embed.set_footer(text=f"Page {self.page + 1} of {max_pages} • Total Matches: {len(self.listings)}")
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

    def build_embed(self, guild_name):
        embed = discord.Embed(title="📋 Active Server Looking For (L/F) Board", color=discord.Color.teal(), timestamp=datetime.datetime.now())
        if not self.listings:
            embed.description = "No active trade listings right now! Use `/lfcreate` to post one."
            embed.set_footer(text="Updates automatically every minute")
            return embed
        max_pages = (len(self.listings) + self.per_page - 1) // self.per_page
        self.page = max(0, min(self.page, max_pages - 1))
        start = self.page * self.per_page
        end = start + self.per_page
        current_chunk = self.listings[start:end]
        for item_id, user_id, username, have, looking, extra in current_chunk:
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

# --- HELP & INFO COMMANDS ---
@bot.tree.command(name="help", description="View all ValU bot commands and how to use them")
async def help_cmd(interaction: discord.Interaction):
    if not await check_license_predicate(interaction):
        return
    embed = discord.Embed(title=f"🦖 ValU Bot Help Menu ({BOT_VERSION})", description="Here is a breakdown of all available commands:", color=discord.Color.blurple())
    embed.add_field(
        name="📊 Values & Polls",
        value=(
            "`/value [skin]` — View a skin's Set Value, Voted Value, Demand, and price history graph.\n"
            "`/wfl [my] [their]` — Post a community Accept / Fair / Decline trade poll.\n"
            "`/tradesubmit` — Submit a completed trade screenshot for community value voting.\n"
            "`/votecreate [skin] [rise/fall]` — Create a 48h single-skin market prediction poll.\n"
            "`/comparevotecreate [skin1] [skin2]` — Create a 48h head-to-head comparison poll.\n"
            "`/info` — View bot version, update date, and total tracked skins."
        ),
        inline=False
    )
    embed.add_field(
        name="🤝 Private Trade Rooms",
        value=(
            "`/trade [user]` — Open a private negotiation ticket channel with another player.\n"
            "`/addoffer [skin]` — Add a skin to your side of the live calculator inside a trade channel.\n"
            "`/removeoffer [skin]` — Remove a skin from your side of the live calculator.\n"
            "`/tradesettings [allow]` — Enable or disable incoming trade requests.\n"
            "`/tradeblock [user]` — Block a specific player from opening trade rooms with you."
        ),
        inline=False
    )
    embed.add_field(
        name="📋 Looking For (L/F) Board",
        value=(
            "`/lfcreate [have] [looking] [duration_minutes]` — Post a timed listing to the L/F board.\n"
            "`/lfsearch` — Search active L/F listings by item or ID.\n"
            "`/lfremove [listing_id]` — Remove one of your active L/F listings."
        ),
        inline=False
    )
    if interaction.user.id == interaction.guild.owner_id:
        embed.add_field(
            name="👑 Server Owner Access Management",
            value=(
                "`/accessrole [add/revoke/view] [@role] [permission]` — Grant or revoke bot admin permissions (`All`, `ValueEdits`, `VoidPosts`, `Blacklist`, `AliasAdd`, `Resend`, `ClearVoteValue`, `ChannelSet`, `Say`).\n"
                "`/key [key]` — Activate or renew this server's bot license."
            ),
            inline=False
        )
    if interaction.user.id == interaction.guild.owner_id or any(
        has_bot_permission(interaction.guild, interaction.user, p)
        for p in ["ValueEdits", "VoidPosts", "Blacklist", "AliasAdd", "Resend", "ClearVoteValue", "ChannelSet", "Say"]
    ):
        embed.add_field(
            name="🛡️ Staff & Admin Commands",
            value=(
                "`/valuereference` & `/vupdate` — Configure and scan/prune channel-based skin catalogs (`ValueEdits`).\n"
                "`/clearvotevalue` — Reset voted value back to Set Value (`ClearVoteValue`).\n"
                "`/aliasadd` — Add skin abbreviations (`AliasAdd`).\n"
                "`/blacklistroleset` & `/blacklist` — Manage blacklisted users (`Blacklist`).\n"
                "`/resend` — Fix broken older bot posts (`Resend`).\n"
                "`/say [message] [channel]` — Send a message through the bot (`Say`).\n"
                "`/link` & channel setup commands — Configure boards, polls, and cross-server links (`ChannelSet`)."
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
    c.execute("SELECT MAX(date) FROM history WHERE guild_id = ?", (eff_id,))
    latest_db_date = c.fetchone()[0]
    last_updated = latest_db_date if latest_db_date else LAST_UPDATE_DATE

    embed = discord.Embed(title="🦖 ValU Bot Information", color=discord.Color.blurple())
    embed.add_field(name="🏷️ Version", value=f"**{BOT_VERSION}**", inline=True)
    embed.add_field(name="📅 Last Update", value=f"**{last_updated}**", inline=True)
    embed.add_field(name="📦 Total Items Tracked", value=f"**{total_skins}** skins", inline=True)
    await interaction.response.send_message(embed=embed)

# --- UPDATE LOG & SAY COMMANDS ---
@bot.tree.command(name="postupdatelog", description="Admin: Post the official bot update log and current version")
async def postupdatelog(interaction: discord.Interaction, channel: discord.TextChannel):
    if not await check_access_predicate(interaction, "ChannelSet"):
        return
    embed = discord.Embed(
        title=f"🚀 Update {BOT_VERSION}",
        description="Here are the latest changes and improvements added to ValU Bot:",
        color=discord.Color.green(),
        timestamp=datetime.datetime.now()
    )
    embed.add_field(
        name="V3.5-S",
        value=(
            "• Replaced manual value commands with live channel scanning (`/valuereference` & `/vupdate`).\n"
            "• Added real-time emoji verification (`✅`, `❗`, `❌`) for messages sent in the reference channel and automatic pruning of unlisted items.\n"
            "• Added `/say [message] [channel]` with dedicated `Say` role permission support."
        ),
        inline=False
    )
    embed.set_footer(text=f"ValU Bot • Last Updated {LAST_UPDATE_DATE}")

    try:
        await channel.send(embed=embed)
        await interaction.response.send_message(f"✅ Update log successfully posted to {channel.mention}!", ephemeral=True)
    except discord.Forbidden:
        await interaction.response.send_message("❌ Bot lacks permission to send messages in that channel.", ephemeral=True)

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

# --- BLACKLIST COMMANDS ---
@bot.tree.command(name="blacklistroleset", description="Set the role assigned to blacklisted users")
async def blacklistroleset(interaction: discord.Interaction, role: discord.Role):
    if not await check_access_predicate(interaction, "Blacklist"):
        return
    c.execute("REPLACE INTO blacklist_role_settings (guild_id, role_id) VALUES (?, ?)", (interaction.guild.id, role.id))
    conn.commit()
    await interaction.response.send_message(f"✅ Blacklist role successfully set to {role.mention}.", ephemeral=True)

@bot.tree.command(name="blacklist", description="Give the blacklist role to a user")
async def blacklist(interaction: discord.Interaction, user: discord.Member):
    if not await check_access_predicate(interaction, "Blacklist"):
        return
    c.execute("SELECT role_id FROM blacklist_role_settings WHERE guild_id = ?", (interaction.guild.id,))
    row = c.fetchone()
    if not row:
        await interaction.response.send_message("❌ No blacklist role has been configured yet! Run `/blacklistroleset [role]` first.", ephemeral=True)
        return

    role_id = row[0]
    role = interaction.guild.get_role(role_id)
    if not role:
        await interaction.response.send_message("❌ The configured blacklist role no longer exists in this server. Please reconfigure it.", ephemeral=True)
        return

    try:
        await user.add_roles(role, reason=f"Blacklisted by {interaction.user}")
        await interaction.response.send_message(f"✅ Successfully blacklisted {user.mention} (assigned role {role.mention}).", ephemeral=True)
    except discord.Forbidden:
        await interaction.response.send_message("❌ Bot lacks permissions to assign roles to this user. Check role hierarchy.", ephemeral=True)

# --- POLL, CHANNEL & VALUE REFERENCE SETTINGS ---
@bot.tree.command(name="pollchannelset", description="Set designated channel for prediction and comparison polls")
async def pollchannelset(interaction: discord.Interaction, channel: discord.TextChannel):
    if not await check_access_predicate(interaction, "ChannelSet"):
        return
    c.execute("REPLACE INTO poll_settings (guild_id, poll_channel_id) VALUES (?, ?)", (interaction.guild.id, channel.id))
    conn.commit()
    await interaction.response.send_message(f"✅ Poll channel set to {channel.mention}.", ephemeral=True)

@bot.tree.command(name="setvoterole", description="Set the required role for users to participate in community votes")
async def setvoterole(interaction: discord.Interaction, role: discord.Role):
    if not await check_access_predicate(interaction, "ChannelSet"):
        return
    c.execute("REPLACE INTO vote_role_settings (guild_id, role_id) VALUES (?, ?)", (interaction.guild.id, role.id))
    conn.commit()
    await interaction.response.send_message(f"✅ Required voting role successfully set to {role.mention}.", ephemeral=True)

@bot.tree.command(name="wflchannelset", description="Set designated channel for A/D trade requests")
async def wflchannelset(interaction: discord.Interaction, channel: discord.TextChannel):
    if not await check_access_predicate(interaction, "ChannelSet"):
        return
    c.execute("REPLACE INTO wfl_settings (guild_id, wfl_channel_id) VALUES (?, ?)", (interaction.guild.id, channel.id))
    conn.commit()
    await interaction.response.send_message(f"✅ A/D trade polls set to {channel.mention}.", ephemeral=True)

@bot.tree.command(name="lfchannelset", description="Set designated persistent channel for Looking For listings")
async def lfchannelset(interaction: discord.Interaction, channel: discord.TextChannel):
    if not await check_access_predicate(interaction, "ChannelSet"):
        return
    c.execute("REPLACE INTO lf_settings (guild_id, lf_channel_id, message_id) VALUES (?, ?, NULL)", (interaction.guild.id, channel.id))
    conn.commit()
    await interaction.response.send_message(f"✅ L/F channel set to {channel.mention}. Posting board...", ephemeral=True)
    await update_lf_board(interaction.guild)

@bot.tree.command(name="valuelistchannelset", description="Set persistent live updating value list channel")
async def valuelistchannelset(interaction: discord.Interaction, channel: discord.TextChannel):
    if not await check_access_predicate(interaction, "ChannelSet"):
        return
    c.execute("REPLACE INTO valuelist_settings (guild_id, channel_id, message_id) VALUES (?, ?, NULL)", (interaction.guild.id, channel.id))
    conn.commit()
    await interaction.response.send_message(f"✅ Value list board channel set to {channel.mention}. Posting live list...", ephemeral=True)
    await update_valuelist_board(interaction.guild)

@bot.tree.command(name="valuereference", description="Set the reference channel to scan for skin values, demand, and tiers")
async def valuereference(interaction: discord.Interaction, channel: discord.TextChannel):
    if not await check_access_predicate(interaction, "ValueEdits"):
        return
    c.execute("REPLACE INTO valuereference_settings (guild_id, channel_id) VALUES (?, ?)", (interaction.guild.id, channel.id))
    conn.commit()
    await interaction.response.send_message(f"✅ Value reference channel set to {channel.mention}. Run `/vupdate` to scan, sync, and prune unlisted values.", ephemeral=True)

@bot.tree.command(name="vupdate", description="Scan reference channel, sync values, and prune unlisted items")
async def vupdate_cmd(interaction: discord.Interaction):
    if not await check_access_predicate(interaction, "ValueEdits"):
        return
    
    c.execute("SELECT channel_id FROM valuereference_settings WHERE guild_id = ?", (interaction.guild.id,))
    row = c.fetchone()
    if not row or not row[0]:
        await interaction.response.send_message("❌ No reference channel has been set yet! Use `/valuereference [channel]` first.", ephemeral=True)
        return
    
    channel = interaction.guild.get_channel(row[0])
    if not channel:
        await interaction.response.send_message("❌ The configured reference channel could not be found.", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)
    
    try:
        added, updated, pruned = await scan_reference_channel(interaction.guild, channel)
        await update_valuelist_board(interaction.guild)
        await interaction.followup.send(
            f"✅ Successfully ran `/vupdate`!\n"
            f"• Added: **{added}** new skins\n"
            f"• Updated: **{updated}** existing skins\n"
            f"• Pruned: **{pruned}** unlisted items removed",
            ephemeral=True
        )
    except Exception as e:
        await interaction.followup.send(f"❌ An error occurred during `/vupdate`: {e}", ephemeral=True)

@bot.tree.command(name="tsubchannelsetpub", description="Set public channel for community trade voting posts")
async def tsubchannelsetpub(interaction: discord.Interaction, channel: discord.TextChannel):
    if not await check_access_predicate(interaction, "ChannelSet"):
        return
    c.execute("SELECT priv_channel_id FROM tsub_settings WHERE guild_id = ?", (interaction.guild.id,))
    row = c.fetchone()
    priv = row[0] if row else None
    c.execute("REPLACE INTO tsub_settings (guild_id, pub_channel_id, priv_channel_id) VALUES (?, ?, ?)", (interaction.guild.id, channel.id, priv))
    conn.commit()
    await interaction.response.send_message(f"✅ Public trade voting channel set to {channel.mention}.", ephemeral=True)

@bot.tree.command(name="tsubchannelsetpriv", description="Set private review channel for trade post reviews")
async def tsubchannelsetpriv(interaction: discord.Interaction, channel: discord.TextChannel):
    if not await check_access_predicate(interaction, "ChannelSet"):
        return
    c.execute("SELECT pub_channel_id FROM tsub_settings WHERE guild_id = ?", (interaction.guild.id,))
    row = c.fetchone()
    pub = row[0] if row else None
    c.execute("REPLACE INTO tsub_settings (guild_id, pub_channel_id, priv_channel_id) VALUES (?, ?, ?)", (interaction.guild.id, pub, channel.id))
    conn.commit()
    await interaction.response.send_message(f"✅ Private review channel set to {channel.mention}.", ephemeral=True)

@bot.tree.command(name="tradeimpactroleadd", description="Set the vote impact percentage for a specific role")
async def tradeimpactroleadd(interaction: discord.Interaction, role: discord.Role, percentage: float):
    if not await check_access_predicate(interaction, "ChannelSet"):
        return
    c.execute("REPLACE INTO role_impacts (guild_id, role_id, impact_value) VALUES (?, ?, ?)", (interaction.guild.id, role.id, percentage))
    conn.commit()
    await interaction.response.send_message(f"✅ Role **{role.name}** vote impact set to **{percentage}**.", ephemeral=True)

@bot.tree.command(name="tradeimpactroleview", description="View all roles and their voting impact values")
async def tradeimpactroleview(interaction: discord.Interaction):
    if not await check_license_predicate(interaction):
        return
    c.execute("SELECT role_id, impact_value FROM role_impacts WHERE guild_id = ?", (interaction.guild.id,))
    rows = c.fetchall()
    if not rows:
        await interaction.response.send_message("❌ No special role impacts have been configured yet (`/tradeimpactroleadd`).", ephemeral=True)
        return
    embed = discord.Embed(title="🛡️ Trade Vote Impact Roles", color=discord.Color.blurple())
    for role_id, impact in rows:
        role = interaction.guild.get_role(role_id)
        role_name = role.mention if role else f"Deleted Role (ID: {role_id})"
        embed.add_field(name=role_name, value=f"Impact: **+{impact}**", inline=False)
    await interaction.response.send_message(embed=embed, ephemeral=True)

# --- VOTE CREATION COMMANDS ---
@bot.tree.command(name="votecreate", description="Create a single-skin market prediction vote (48-hour limit)")
@app_commands.choices(rise_or_fall=[
    app_commands.Choice(name="Rise", value="rise"),
    app_commands.Choice(name="Fall", value="fall")
])
async def votecreate(interaction: discord.Interaction, skin: str, rise_or_fall: str = None):
    if not await check_access_predicate(interaction, "ChannelSet"):
        return
    eff_id = get_effective_guild_id(interaction.guild.id, "ValueList")
    resolved_skin, ambiguous_list = resolve_skin(interaction.guild.id, skin)
    if ambiguous_list:
        matches_str = ", ".join([f"**{m.title()}**" for m in ambiguous_list])
        await interaction.response.send_message(f"❌ Shorthand **'{skin}'** matches multiple items. Did you mean: {matches_str}?", ephemeral=True)
        return

    c.execute("SELECT name FROM skins WHERE guild_id = ? AND name = ?", (eff_id, resolved_skin))
    if not c.fetchone():
        await interaction.response.send_message(f"❌ Skin **{skin}** does not exist in the database! Update your reference channel and run `/vupdate`.", ephemeral=True)
        return

    poll_guild_id = get_effective_guild_id(interaction.guild.id, "ValuePolls")
    c.execute("SELECT poll_channel_id FROM poll_settings WHERE guild_id = ?", (poll_guild_id,))
    poll_setting = c.fetchone()
    target_channel = interaction.guild.get_channel(poll_setting[0]) if poll_setting and poll_setting[0] else interaction.channel

    ends_at = datetime.datetime.now() + datetime.timedelta(hours=48)
    timestamp_str = f"<t:{int(ends_at.timestamp())}:R>"

    if rise_or_fall:
        title_str = f"📊 Market Prediction Poll: {resolved_skin.title()}"
        desc_str = f"Will **{resolved_skin.title()}** **{rise_or_fall.upper()}** in value?\n\n⏳ **Expires:** {timestamp_str} (48 hours)"
    else:
        title_str = f"📊 Market Prediction Poll: {resolved_skin.title()}"
        desc_str = f"Do you think **{resolved_skin.title()}** will **rise** or **fall** in value?\n\n⏳ **Expires:** {timestamp_str} (48 hours)"

    embed = discord.Embed(title=title_str, description=desc_str, color=discord.Color.gold())

    view = SingleSkinVoteView(resolved_skin, rise_or_fall, ends_at)
    await target_channel.send(embed=embed, view=view)
    await interaction.response.send_message(f"✅ Successfully created prediction poll for **{resolved_skin.title()}** in {target_channel.mention}!", ephemeral=True)

@bot.tree.command(name="comparevotecreate", description="Create a head-to-head comparison poll between two skins (48-hour limit)")
async def comparevotecreate(interaction: discord.Interaction, skin1: str, skin2: str):
    if not await check_access_predicate(interaction, "ChannelSet"):
        return
    eff_id = get_effective_guild_id(interaction.guild.id, "ValueList")
    res1, amb1 = resolve_skin(interaction.guild.id, skin1)
    if amb1:
        await interaction.response.send_message(f"❌ Ambiguous skin1: **{skin1}**", ephemeral=True)
        return
    res2, amb2 = resolve_skin(interaction.guild.id, skin2)
    if amb2:
        await interaction.response.send_message(f"❌ Ambiguous skin2: **{skin2}**", ephemeral=True)
        return

    c.execute("SELECT set_val, voted_val, demand FROM skins WHERE guild_id = ? AND name = ?", (eff_id, res1))
    row1 = c.fetchone()
    c.execute("SELECT set_val, voted_val, demand FROM skins WHERE guild_id = ? AND name = ?", (eff_id, res2))
    row2 = c.fetchone()

    if not row1 or not row2:
        await interaction.response.send_message("❌ One or both skins do not exist in the database.", ephemeral=True)
        return

    poll_guild_id = get_effective_guild_id(interaction.guild.id, "ValuePolls")
    c.execute("SELECT poll_channel_id FROM poll_settings WHERE guild_id = ?", (poll_guild_id,))
    poll_setting = c.fetchone()
    target_channel = interaction.guild.get_channel(poll_setting[0]) if poll_setting and poll_setting[0] else interaction.channel

    ends_at = datetime.datetime.now() + datetime.timedelta(hours=48)
    timestamp_str = f"<t:{int(ends_at.timestamp())}:R>"

    embed = discord.Embed(
        title="⚖️ Head-to-Head Skin Comparison",
        description=f"Which skin is worth more? (Or select 'Both Values are Fine')\n\n⏳ **Expires:** {timestamp_str} (48 hours)",
        color=discord.Color.blurple()
    )
    embed.add_field(
        name=f"🟢 {res1.title()}",
        value=f"🛡️ Set Value: `{row1[0]}`\n🗳️ Voted Value: `{row1[1]}`\n📊 Demand: `{row1[2]}`",
        inline=True
    )
    embed.add_field(
        name=f"🔵 {res2.title()}",
        value=f"🛡️ Set Value: `{row2[0]}`\n🗳️ Voted Value: `{row2[1]}`\n📊 Demand: `{row2[2]}`",
        inline=True
    )

    view = CompareSkinVoteView(res1, res2, ends_at)
    await target_channel.send(embed=embed, view=view)
    await interaction.response.send_message(f"✅ Successfully created comparison poll between **{res1.title()}** and **{res2.title()}** in {target_channel.mention}!", ephemeral=True)

# --- RESEND BROKEN POST COMMAND ---
@bot.tree.command(name="resend", description="Resend a broken bot message from an older version")
async def resend(interaction: discord.Interaction, messageid: str):
    if not await check_access_predicate(interaction, "Resend"):
        return
    if not messageid.isdigit():
        await interaction.response.send_message("❌ Please provide a valid numeric Discord Message ID.", ephemeral=True)
        return

    msg_id = int(messageid)
    try:
        old_msg = await interaction.channel.fetch_message(msg_id)
    except discord.NotFound:
        await interaction.response.send_message("❌ Message not found in this channel.", ephemeral=True)
        return
    except discord.Forbidden:
        await interaction.response.send_message("❌ Bot lacks permission to view message history in this channel.", ephemeral=True)
        return

    if old_msg.author.id != bot.user.id:
        await interaction.response.send_message("❌ That message was not sent by this bot.", ephemeral=True)
        return

    if not old_msg.embeds:
        await old_msg.delete()
        await interaction.response.send_message("🗑️ Message had no embed data to recover, so it was deleted.", ephemeral=True)
        return

    old_embed = old_msg.embeds[0]
    title = old_embed.title or ""

    if "Community Trade Valuation" in title:
        sub_id = extract_sub_id_from_message(old_msg)
        c.execute("SELECT submitter_name, image_url, status FROM trade_submissions WHERE id = ?", (sub_id,))
        sub_row = c.fetchone()
        if sub_id > 0 and sub_row and sub_row[2] != "Voided":
            new_embed = discord.Embed(title=f"📊 Community Trade Valuation #{sub_id}", description=old_embed.description, color=discord.Color.gold())
            if old_embed.image and old_embed.image.url:
                new_embed.set_image(url=old_embed.image.url)
            elif sub_row[1]:
                new_embed.set_image(url=sub_row[1])
            if old_embed.footer and old_embed.footer.text:
                new_embed.set_footer(text=old_embed.footer.text)
            await interaction.channel.send(embed=new_embed, view=PublicTradeVotingView(sub_id))
            await old_msg.delete()
            await interaction.response.send_message(f"✅ Resent **Community Trade Valuation #{sub_id}** with fresh voting buttons!", ephemeral=True)
            return
        else:
            await old_msg.delete()
            await interaction.response.send_message("🗑️ Submission could not be recovered, so the broken post was deleted.", ephemeral=True)
            return

    if "Moderator Review: Submission" in title:
        sub_id = extract_sub_id_from_message(old_msg)
        c.execute("SELECT status FROM trade_submissions WHERE id = ?", (sub_id,))
        sub_row = c.fetchone()
        if sub_id > 0 and sub_row:
            new_embed = discord.Embed(title=f"🔒 Moderator Review: Submission #{sub_id}", description=old_embed.description, color=discord.Color.orange())
            if old_embed.image and old_embed.image.url:
                new_embed.set_image(url=old_embed.image.url)
            if old_embed.footer and old_embed.footer.text:
                new_embed.set_footer(text=old_embed.footer.text)
            await interaction.channel.send(embed=new_embed, view=PrivateModReviewView(sub_id))
            await old_msg.delete()
            await interaction.response.send_message(f"✅ Resent **Moderator Review #{sub_id}** with fresh review buttons!", ephemeral=True)
            return
        else:
            await old_msg.delete()
            await interaction.response.send_message("🗑️ Review post could not be recovered, so it was deleted.", ephemeral=True)
            return

    if "Trade Accept / Decline Check" in title and len(old_embed.fields) >= 2:
        new_embed = discord.Embed(title="⚖️ Trade Accept / Decline Check", color=discord.Color.gold())
        new_embed.add_field(name=old_embed.fields[0].name, value=old_embed.fields[0].value, inline=False)
        new_embed.add_field(name=old_embed.fields[1].name, value=old_embed.fields[1].value, inline=False)
        if old_embed.footer and old_embed.footer.text:
            new_embed.set_footer(text=old_embed.footer.text, icon_url=old_embed.footer.icon_url)
        await interaction.channel.send(embed=new_embed, view=ADView())
        await old_msg.delete()
        await interaction.response.send_message("✅ Resent the **W/F/L Trade Poll** with fresh voting buttons!", ephemeral=True)
        return

    await old_msg.delete()
    await interaction.response.send_message("🗑️ Could not recover that post format, so the old message was deleted.", ephemeral=True)

# --- ECONOMY / SKIN COMMANDS ---
@bot.tree.command(name="clearvotevalue", description="Reset a skin's voted value back to its Set Value and clear votes")
async def clearvotevalue(interaction: discord.Interaction, skin: str):
    if not await check_access_predicate(interaction, "ClearVoteValue"):
        return
    eff_id = get_effective_guild_id(interaction.guild.id, "ValueList")
    resolved_skin, ambiguous_list = resolve_skin(interaction.guild.id, skin)
    if ambiguous_list:
        matches_str = ", ".join([f"**{m.title()}**" for m in ambiguous_list])
        await interaction.response.send_message(f"❌ Shorthand **'{skin}'** matches multiple items. Did you mean: {matches_str}?", ephemeral=True)
        return
    c.execute("SELECT set_val FROM skins WHERE guild_id = ? AND name = ?", (eff_id, resolved_skin))
    row = c.fetchone()
    if not row:
        await interaction.response.send_message(f"❌ Skin **{skin}** not found in the database.", ephemeral=True)
        return
    set_val = row[0]
    today = datetime.date.today().strftime("%Y-%m-%d")
    c.execute("UPDATE skins SET voted_val = ? WHERE guild_id = ? AND name = ?", (set_val, eff_id, resolved_skin))
    c.execute("INSERT INTO history (guild_id, name, set_val, voted_val, date) VALUES (?, ?, ?, ?, ?)", (eff_id, resolved_skin, set_val, set_val, today))
    c.execute("DELETE FROM votes WHERE guild_id = ? AND skin_name = ?", (eff_id, resolved_skin))
    conn.commit()
    await update_valuelist_board(interaction.guild)
    await interaction.response.send_message(f"✅ Successfully cleared and reset voted value for **{resolved_skin.title()}** back to its Set Value (`{set_val}`).", ephemeral=True)

@bot.tree.command(name="aliasadd", description="Add abbreviation or keyword for a skin")
async def aliasadd(interaction: discord.Interaction, skin: str, alias: str):
    if not await check_access_predicate(interaction, "AliasAdd"):
        return
    eff_id = get_effective_guild_id(interaction.guild.id, "ValueList")
    resolved_skin, ambiguous_list = resolve_skin(interaction.guild.id, skin)
    if ambiguous_list:
        matches_str = ", ".join([f"**{m.title()}**" for m in ambiguous_list])
        await interaction.response.send_message(f"❌ Shorthand **'{skin}'** matches multiple items. Did you mean: {matches_str}?", ephemeral=True)
        return
    alias_key = alias.lower().strip()
    c.execute("SELECT name FROM skins WHERE guild_id = ? AND name = ?", (eff_id, resolved_skin))
    if not c.fetchone():
        await interaction.response.send_message(f"❌ Skin **{skin}** doesn't exist yet.", ephemeral=True)
        return
    c.execute("REPLACE INTO skin_aliases (guild_id, alias, skin_name) VALUES (?, ?, ?)", (eff_id, alias_key, resolved_skin))
    conn.commit()
    await interaction.response.send_message(f"✅ Added abbreviation **{alias_key}** for skin **{resolved_skin.title()}**.", ephemeral=True)

@bot.tree.command(name="value", description="Check a skin's Set Value, Voted Value, and history graph")
async def value(interaction: discord.Interaction, skin: str):
    if not await check_license_predicate(interaction):
        return
    eff_id = get_effective_guild_id(interaction.guild.id, "ValueList")
    resolved_skin, ambiguous_list = resolve_skin(interaction.guild.id, skin)
    if ambiguous_list:
        matches_str = ", ".join([f"**{m.title()}**" for m in ambiguous_list])
        await interaction.response.send_message(f"❌ Shorthand **'{skin}'** matches multiple items. Did you mean: {matches_str}?", ephemeral=True)
        return
    c.execute("SELECT set_val, voted_val, demand FROM skins WHERE guild_id = ? AND name = ?", (eff_id, resolved_skin))
    row = c.fetchone()
    if not row:
        await interaction.response.send_message(f"❌ Skin **{skin}** not found.", ephemeral=True)
        return
    set_val, voted_val, demand = row
    c.execute("SELECT date, set_val, voted_val FROM history WHERE guild_id = ? AND name = ?", (eff_id, resolved_skin))
    hist = c.fetchall()
    dates = [h[0] for h in hist]
    set_vals = [h[1] for h in hist]
    voted_vals = [h[2] for h in hist]
    plt.figure(figsize=(6, 3))
    plt.plot(dates, set_vals, marker='o', color='#2ecc71', linewidth=2, label='Set Value')
    plt.plot(dates, voted_vals, marker='s', color='#3498db', linestyle='--', linewidth=2, label='Voted Value')
    plt.title(f"{resolved_skin.title()} Value History")
    plt.ylabel("Value")
    plt.legend()
    plt.grid(True, linestyle=':', alpha=0.5)
    plt.tight_layout()
    buf = io.BytesIO()
    plt.savefig(buf, format='png')
    buf.seek(0)
    plt.close()
    file = discord.File(buf, filename="graph.png")
    embed = discord.Embed(title=f"🦖 {resolved_skin.title()}", color=discord.Color.green())
    embed.add_field(name="🛡️ Set Value", value=f"**{set_val}**", inline=True)
    embed.add_field(name="🗳️ Voted Value", value=f"**{voted_val}**", inline=True)
    embed.add_field(name="📊 Demand", value=demand, inline=True)
    embed.set_image(url="attachment://graph.png")
    await interaction.response.send_message(embed=embed, file=file)

# --- W/F/L (A/D) POLL COMMAND ---
@bot.tree.command(name="wfl", description="Post an Accept / Decline trade poll")
async def wfl(interaction: discord.Interaction, my: str, their: str):
    if not await check_license_predicate(interaction):
        return
    if is_blacklisted(interaction.user, interaction.guild.id):
        await interaction.response.send_message("❌ You are blacklisted and cannot post A/D polls.", ephemeral=True)
        return
    eff_id = get_effective_guild_id(interaction.guild.id, "A/D")
    c.execute("SELECT wfl_channel_id FROM wfl_settings WHERE guild_id = ?", (eff_id,))
    setting = c.fetchone()
    target_channel = bot.get_channel(setting[0]) if setting else interaction.channel
    embed = discord.Embed(title="⚖️ Trade Accept / Decline Check", color=discord.Color.gold())
    embed.add_field(name="🟢 My Offer", value=my, inline=False)
    embed.add_field(name="🔴 Their Offer", value=their, inline=False)
    embed.set_footer(text=f"Requested by {interaction.user.display_name}", icon_url=interaction.user.display_avatar.url)
    view = ADView()
    if target_channel != interaction.channel:
        await target_channel.send(embed=embed, view=view)
        await interaction.response.send_message(f"✅ A/D poll posted to {target_channel.mention}!", ephemeral=True)
    else:
        await interaction.response.send_message(embed=embed, view=view)

# --- TRADE ROOM COMMANDS ---
@bot.tree.command(name="tradesettings", description="Toggle whether you allow incoming private trade requests")
async def tradesettings(interaction: discord.Interaction, allow: bool):
    if not await check_license_predicate(interaction):
        return
    allow_val = 1 if allow else 0
    c.execute("REPLACE INTO trade_user_settings (user_id, allow_trades) VALUES (?, ?)", (interaction.user.id, allow_val))
    conn.commit()
    status = "enabled" if allow else "disabled"
    await interaction.response.send_message(f"✅ Your private trade requests have been **{status}**.", ephemeral=True)

@bot.tree.command(name="tradeblock", description="Block a specific user from starting trades with you")
async def tradeblock(interaction: discord.Interaction, user: discord.Member):
    if not await check_license_predicate(interaction):
        return
    if user.id == interaction.user.id:
        await interaction.response.send_message("❌ You cannot block yourself.", ephemeral=True)
        return
    c.execute("REPLACE INTO trade_blocks (user_id, blocked_user_id) VALUES (?, ?)", (interaction.user.id, user.id))
    conn.commit()
    await interaction.response.send_message(f"✅ Successfully blocked trades from {user.mention}.", ephemeral=True)

@bot.tree.command(name="trade", description="Open a private negotiation ticket channel with another user")
async def trade(interaction: discord.Interaction, user: discord.Member):
    if not await check_license_predicate(interaction):
        return
    if is_blacklisted(interaction.user, interaction.guild.id):
        await interaction.response.send_message("❌ You are blacklisted and cannot open trade channels.", ephemeral=True)
        return
    if user.id == interaction.user.id:
        await interaction.response.send_message("❌ You cannot trade with yourself.", ephemeral=True)
        return
    if user.bot:
        await interaction.response.send_message("❌ You cannot trade with a bot.", ephemeral=True)
        return
    c.execute("SELECT allow_trades FROM trade_user_settings WHERE user_id = ?", (user.id,))
    row = c.fetchone()
    if row and row[0] == 0:
        await interaction.response.send_message("❌ This user has disabled incoming trade requests.", ephemeral=True)
        return
    c.execute("SELECT 1 FROM trade_blocks WHERE user_id = ? AND blocked_user_id = ?", (user.id, interaction.user.id))
    if c.fetchone():
        await interaction.response.send_message("❌ You have been blocked from trading with this user.", ephemeral=True)
        return

    guild = interaction.guild
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(read_messages=False),
        guild.me: discord.PermissionOverwrite(read_messages=True, send_messages=True, manage_channels=True),
        interaction.user: discord.PermissionOverwrite(read_messages=True, send_messages=True),
        user: discord.PermissionOverwrite(read_messages=True, send_messages=True)
    }
    try:
        channel_name = f"trade-{interaction.user.name}-{user.name}".lower()[:99]
        trade_channel = await guild.create_text_channel(name=channel_name, overwrites=overwrites)
        header_embed = discord.Embed(title="🤝 Trade Negotiation Room", description=f"Private trade channel opened between {interaction.user.mention} and {user.mention}.", color=discord.Color.green())
        view = TradeTicketView(interaction.user.id, user.id)
        await trade_channel.send(content=f"{interaction.user.mention} {user.mention}", embed=header_embed, view=view)
        offer_embed = build_trade_offer_embed(guild, interaction.user.id, user.id, [], [])
        offer_msg = await trade_channel.send(embed=offer_embed)
        c.execute("INSERT INTO active_trades (channel_id, message_id, user1_id, user2_id, user1_offers, user2_offers) VALUES (?, ?, ?, ?, ?, ?)",
                  (trade_channel.id, offer_msg.id, interaction.user.id, user.id, "[]", "[]"))
        conn.commit()
        await interaction.response.send_message(f"✅ Trade channel created successfully: {trade_channel.mention}", ephemeral=True)
    except discord.Forbidden:
        await interaction.response.send_message("❌ Bot lacks permission to create channels.", ephemeral=True)

@bot.tree.command(name="addoffer", description="Add a skin to your side of the trade inside an active trade channel")
async def addoffer(interaction: discord.Interaction, skin: str):
    if not await check_license_predicate(interaction):
        return
    c.execute("SELECT message_id, user1_id, user2_id, user1_offers, user2_offers FROM active_trades WHERE channel_id = ?", (interaction.channel.id,))
    trade_row = c.fetchone()
    if not trade_row:
        await interaction.response.send_message("❌ This command can only be used inside an active `/trade` channel.", ephemeral=True)
        return
    msg_id, u1_id, u2_id, u1_json, u2_json = trade_row
    if interaction.user.id not in [u1_id, u2_id]:
        await interaction.response.send_message("❌ Only the trade participants can modify offers.", ephemeral=True)
        return
    eff_id = get_effective_guild_id(interaction.guild.id, "ValueList")
    resolved_skin, ambiguous_list = resolve_skin(interaction.guild.id, skin)
    if ambiguous_list:
        matches_str = ", ".join([f"**{m.title()}**" for m in ambiguous_list])
        await interaction.response.send_message(f"❌ Shorthand **'{skin}'** matches multiple items. Did you mean: {matches_str}?", ephemeral=True)
        return
    c.execute("SELECT name FROM skins WHERE guild_id = ? AND name = ?", (eff_id, resolved_skin))
    if not c.fetchone():
        await interaction.response.send_message(f"❌ Skin **{skin}** does not exist in the value list.", ephemeral=True)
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
    updated_embed = build_trade_offer_embed(interaction.guild, u1_id, u2_id, u1_offers, u2_offers)
    try:
        offer_msg = await interaction.channel.fetch_message(msg_id)
        await offer_msg.edit(embed=updated_embed)
    except discord.NotFound:
        new_msg = await interaction.channel.send(embed=updated_embed)
        c.execute("UPDATE active_trades SET message_id = ? WHERE channel_id = ?", (new_msg.id, interaction.channel.id))
        conn.commit()
    await interaction.response.send_message(f"✅ Added **{resolved_skin.title()}** to your offer.", ephemeral=True)

@bot.tree.command(name="removeoffer", description="Remove a skin from your side of the trade inside an active trade channel")
async def removeoffer(interaction: discord.Interaction, skin: str):
    if not await check_license_predicate(interaction):
        return
    c.execute("SELECT message_id, user1_id, user2_id, user1_offers, user2_offers FROM active_trades WHERE channel_id = ?", (interaction.channel.id,))
    trade_row = c.fetchone()
    if not trade_row:
        await interaction.response.send_message("❌ This command can only be used inside an active `/trade` channel.", ephemeral=True)
        return
    msg_id, u1_id, u2_id, u1_json, u2_json = trade_row
    if interaction.user.id not in [u1_id, u2_id]:
        await interaction.response.send_message("❌ Only the trade participants can modify offers.", ephemeral=True)
        return
    resolved_skin, ambiguous_list = resolve_skin(interaction.guild.id, skin)
    if ambiguous_list:
        matches_str = ", ".join([f"**{m.title()}**" for m in ambiguous_list])
        await interaction.response.send_message(f"❌ Shorthand **'{skin}'** matches multiple items. Did you mean: {matches_str}?", ephemeral=True)
        return
    u1_offers = json.loads(u1_json)
    u2_offers = json.loads(u2_json)
    target_list = u1_offers if interaction.user.id == u1_id else u2_offers
    if resolved_skin not in target_list:
        await interaction.response.send_message(f"❌ **{resolved_skin.title()}** is not currently in your offer.", ephemeral=True)
        return
    target_list.remove(resolved_skin)
    c.execute("UPDATE active_trades SET user1_offers = ?, user2_offers = ? WHERE channel_id = ?",
              (json.dumps(u1_offers), json.dumps(u2_offers), interaction.channel.id))
    conn.commit()
    updated_embed = build_trade_offer_embed(interaction.guild, u1_id, u2_id, u1_offers, u2_offers)
    try:
        offer_msg = await interaction.channel.fetch_message(msg_id)
        await offer_msg.edit(embed=updated_embed)
    except discord.NotFound:
        new_msg = await interaction.channel.send(embed=updated_embed)
        c.execute("UPDATE active_trades SET message_id = ? WHERE channel_id = ?", (new_msg.id, interaction.channel.id))
        conn.commit()
    await interaction.response.send_message(f"✅ Removed **{resolved_skin.title()}** from your offer.", ephemeral=True)

# --- LOOKING FOR COMMANDS ---
@bot.tree.command(name="lfcreate", description="Add your trade listing to the Looking For board with a required timer")
async def lfcreate(interaction: discord.Interaction, have: str, looking: str, duration_minutes: int, extra_info: str = "None"):
    if not await check_license_predicate(interaction):
        return
    if is_blacklisted(interaction.user, interaction.guild.id):
        await interaction.response.send_message("❌ You are blacklisted and cannot post Looking For listings.", ephemeral=True)
        return
    c.execute("SELECT lf_channel_id FROM lf_settings WHERE guild_id = ?", (interaction.guild.id,))
    if not c.fetchone():
        await interaction.response.send_message("❌ Admins haven't set up the Looking For channel yet (`/lfchannelset`).", ephemeral=True)
        return
    eff_id = get_effective_guild_id(interaction.guild.id, "LFList")
    expires_at = (datetime.datetime.now() + datetime.timedelta(minutes=duration_minutes)).isoformat()
    c.execute("INSERT INTO lf_listings (guild_id, user_id, username, have_text, looking_text, extra_text, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
              (eff_id, interaction.user.id, interaction.user.display_name, have, looking, extra_info, expires_at))
    conn.commit()
    await interaction.response.send_message(f"✅ Your listing has been added to the L/F board (expires in {duration_minutes} mins)!", ephemeral=True)
    await update_lf_board(interaction.guild)

@bot.tree.command(name="lfsearch", description="Search active Looking For listings privately")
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
        query += " AND have_text LIKE ?"
        params.append(f"%{have}%")
    if looking:
        query += " AND looking_text LIKE ?"
        params.append(f"%{looking}%")
    c.execute(query, params)
    listings = c.fetchall()
    view = EphemeralLFView(listings, interaction.guild.name)
    await interaction.response.send_message(embed=view.build_embed(), view=view, ephemeral=True)

@bot.tree.command(name="lfremove", description="Remove one of your active trade listings using its ID number")
async def lfremove(interaction: discord.Interaction, listing_id: int):
    if not await check_license_predicate(interaction):
        return
    eff_id = get_effective_guild_id(interaction.guild.id, "LFList")
    c.execute("SELECT user_id FROM lf_listings WHERE id = ? AND guild_id = ?", (listing_id, eff_id))
    row = c.fetchone()
    if not row:
        await interaction.response.send_message("❌ Listing ID not found or already expired/removed.", ephemeral=True)
        return
    if row[0] != interaction.user.id and not has_bot_permission(interaction.guild, interaction.user, "VoidPosts"):
        await interaction.response.send_message("❌ You can only remove your own listings (unless granted `VoidPosts` permission).", ephemeral=True)
        return
    c.execute("DELETE FROM lf_listings WHERE id = ?", (listing_id,))
    conn.commit()
    await interaction.response.send_message(f"✅ Listing #{listing_id} has been removed.", ephemeral=True)
    await update_lf_board(interaction.guild)

# --- DETAILED TRADE SUBMISSION COMMAND ---
@bot.tree.command(name="tradesubmit", description="Submit a trade screenshot with complete details for community valuation")
async def tradesubmit(
    interaction: discord.Interaction, 
    proof: discord.Attachment, 
    your_skins: str, 
    their_skins: str, 
    their_user: str, 
    your_user: str = "None", 
    time_completed: str = "None", 
    your_dna_offered: int = 0, 
    their_dna_offered: int = 0
):
    if not await check_license_predicate(interaction):
        return
    if is_blacklisted(interaction.user, interaction.guild.id):
        await interaction.response.send_message("❌ You are blacklisted and cannot submit trades.", ephemeral=True)
        return
    c.execute("SELECT pub_channel_id, priv_channel_id FROM tsub_settings WHERE guild_id = ?", (interaction.guild.id,))
    setting = c.fetchone()
    if not setting or not setting[0] or not setting[1]:
        await interaction.response.send_message("❌ Admins have not set up the public and private trade channels yet (`/tsubchannelsetpub` & `/tsubchannelsetpriv`).", ephemeral=True)
        return

    valid_y, bad_y, amb_y = validate_skin_list(interaction.guild.id, your_skins)
    if not valid_y:
        if amb_y:
            matches_str = ", ".join([f"**{m.title()}**" for m in amb_y])
            await interaction.response.send_message(f"❌ Shorthand **'{bad_y}'** matches multiple items. Did you mean: {matches_str}?", ephemeral=True)
        else:
            await interaction.response.send_message(f"❌ Skin **'{bad_y}'** in your skins list is not valid or doesn't exist in the database yet.", ephemeral=True)
        return

    valid_t, bad_t, amb_t = validate_skin_list(interaction.guild.id, their_skins)
    if not valid_t:
        if amb_t:
            matches_str = ", ".join([f"**{m.title()}**" for m in amb_t])
            await interaction.response.send_message(f"❌ Shorthand **'{bad_t}'** matches multiple items. Did you mean: {matches_str}?", ephemeral=True)
        else:
            await interaction.response.send_message(f"❌ Skin **'{bad_t}'** in their skins list is not valid or doesn't exist in the database yet.", ephemeral=True)
        return

    pub_channel_id, priv_channel_id = setting
    pub_channel = interaction.guild.get_channel(pub_channel_id)
    priv_channel = interaction.guild.get_channel(priv_channel_id)
    if not pub_channel or not priv_channel:
        await interaction.response.send_message("❌ Configured channels could not be found. Please reset them.", ephemeral=True)
        return

    created_now = datetime.datetime.now().isoformat()
    c.execute("INSERT INTO trade_submissions (guild_id, submitter_id, submitter_name, image_url, status, weight, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
              (interaction.guild.id, interaction.user.id, interaction.user.display_name, proof.url, "Pending", 1.0, created_now))
    conn.commit()
    sub_id = c.lastrowid

    submitter_display = your_user if your_user != "None" else interaction.user.display_name
    embed_desc = (
        f"🟢 **Your Skins:** {your_skins}\n"
        f"🔴 **Their Skins:** {their_skins}\n"
        f"👤 **Your User:** {submitter_display}\n"
        f"👤 **Their User:** {their_user}\n"
        f"🧬 **Your DNA Offered:** {your_dna_offered}\n"
        f"🧬 **Their DNA Offered:** {their_dna_offered}\n"
        f"⏰ **Time Completed:** {time_completed}"
    )

    pub_embed = discord.Embed(title=f"📊 Community Trade Valuation #{sub_id}", description=embed_desc, color=discord.Color.gold())
    pub_embed.set_image(url=proof.url)
    pub_embed.set_footer(text=f"Submitted by {interaction.user.display_name}")
    pub_view = PublicTradeVotingView(sub_id)
    await pub_channel.send(embed=pub_embed, view=pub_view)

    priv_embed = discord.Embed(title=f"🔒 Moderator Review: Submission #{sub_id}", description=embed_desc, color=discord.Color.orange())
    priv_embed.set_image(url=proof.url)
    priv_embed.set_footer(text=f"Submitter ID: {interaction.user.id}")
    priv_view = PrivateModReviewView(sub_id)
    await priv_channel.send(embed=priv_embed, view=priv_view)

    await interaction.response.send_message("✅ Your detailed trade submission has been successfully posted for community voting and sent for review!", ephemeral=True)

bot.run(DISCORD_TOKEN)
