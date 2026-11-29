import os
import io
import sqlite3
import datetime
import aiohttp
import matplotlib.pyplot as plt
import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

# Load variables from the .env file
load_dotenv()
DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
GUILD_ID = int(os.getenv("GUILD_ID"))

# --- VERSION TRACKING ---
BOT_VERSION = "v1.5"
LAST_UPDATE_DATE = "2026-11-28"

intents = discord.Intents.default()
intents.message_content = True
bot = commands.Bot(command_prefix="!", intents=intents)

# Optional: Paste your Bloxlink API key here to verify Roblox accounts via API (leave empty to skip)
BLOXLINK_API_KEY = ""

# Database Setup
conn = sqlite3.connect("dino_values.db")
c = conn.cursor()
c.execute('''CREATE TABLE IF NOT EXISTS skins 
             (name TEXT PRIMARY KEY, set_val REAL, voted_val REAL, demand TEXT)''')
c.execute('''CREATE TABLE IF NOT EXISTS history 
             (name TEXT, set_val REAL, voted_val REAL, date TEXT)''')
c.execute('''CREATE TABLE IF NOT EXISTS settings 
             (guild_id INTEGER PRIMARY KEY, sub_channel_id INTEGER)''')
c.execute('''CREATE TABLE IF NOT EXISTS wfl_settings 
             (guild_id INTEGER PRIMARY KEY, wfl_channel_id INTEGER)''')
c.execute('''CREATE TABLE IF NOT EXISTS lf_settings 
             (guild_id INTEGER PRIMARY KEY, lf_channel_id INTEGER, message_id INTEGER)''')
c.execute('''CREATE TABLE IF NOT EXISTS lf_listings 
             (id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER, user_id INTEGER, username TEXT, have_text TEXT, looking_text TEXT, extra_text TEXT)''')
c.execute('''CREATE TABLE IF NOT EXISTS skin_aliases 
             (alias TEXT PRIMARY KEY, skin_name TEXT)''')
conn.commit()

async def check_bloxlink(guild_id: int, user_id: int):
    if not BLOXLINK_API_KEY:
        return True, "Skipped"
    url = f"https://api.blox.link/v4/public/guilds/{guild_id}/discord-to-roblox/{user_id}"
    headers = {"Authorization": BLOXLINK_API_KEY}
    async with aiohttp.ClientSession() as session:
        async with session.get(url, headers=headers) as resp:
            if resp.status == 200:
                data = await resp.json()
                return True, data.get("robloxID")
            return False, None

def resolve_skin(name_input: str) -> str:
    key = name_input.lower().strip()
    c.execute("SELECT skin_name FROM skin_aliases WHERE alias = ?", (key,))
    row = c.fetchone()
    if row:
        return row[0]
    return key

async def update_lf_board(guild: discord.Guild):
    c.execute("SELECT lf_channel_id, message_id FROM lf_settings WHERE guild_id = ?", (guild.id,))
    setting = c.fetchone()
    if not setting or not setting[0]:
        return
    
    channel_id, message_id = setting
    channel = guild.get_channel(channel_id)
    if not channel:
        return

    c.execute("SELECT id, user_id, username, have_text, looking_text, extra_text FROM lf_listings WHERE guild_id = ?", (guild.id,))
    listings = c.fetchall()

    view = LFBoardView(listings, guild.id)
    embed = view.build_embed(guild.name)

    try:
        if message_id:
            msg = await channel.fetch_message(message_id)
            await msg.edit(embed=embed, view=view)
        else:
            msg = await channel.send(embed=embed, view=view)
            c.execute("UPDATE lf_settings SET message_id = ? WHERE guild_id = ?", (msg.id, guild.id))
            conn.commit()
    except discord.NotFound:
        msg = await channel.send(embed=embed, view=view)
        c.execute("UPDATE lf_settings SET message_id = ? WHERE guild_id = ?", (msg.id, guild.id))
        conn.commit()

@bot.event
async def on_ready():
    guild = discord.Object(id=GUILD_ID)
    bot.tree.copy_global_to(guild=guild)
    await bot.tree.sync(guild=guild)
    bot.tree.clear_commands(guild=None)
    await bot.tree.sync()
    print(f"Logged in as {bot.user} | ValU Bot ({BOT_VERSION})! Duplicates cleared and commands synced.")

# 1. Bot Info Command
@bot.tree.command(name="info", description="View ValU bot version, last update date, and total tracked skins")
async def info(interaction: discord.Interaction):
    c.execute("SELECT COUNT(*) FROM skins")
    total_skins = c.fetchone()[0]
    c.execute("SELECT MAX(date) FROM history")
    latest_db_date = c.fetchone()[0]
    last_updated = latest_db_date if latest_db_date else LAST_UPDATE_DATE

    embed = discord.Embed(title="🦖 ValU Bot Information", color=discord.Color.blurple())
    embed.add_field(name="🏷️ Version", value=f"**{BOT_VERSION}**", inline=True)
    embed.add_field(name="📅 Last Update", value=f"**{last_updated}**", inline=True)
    embed.add_field(name="📦 Total Items Tracked", value=f"**{total_skins}** skins", inline=True)
    await interaction.response.send_message(embed=embed)

# 2. Set Mod Channels
@bot.tree.command(name="subchannelset", description="Set moderator channel for trade submissions")
@app_commands.checks.has_permissions(manage_messages=True)
async def subchannelset(interaction: discord.Interaction, channel: discord.TextChannel):
    c.execute("REPLACE INTO settings (guild_id, sub_channel_id) VALUES (?, ?)", (interaction.guild.id, channel.id))
    conn.commit()
    await interaction.response.send_message(f"✅ Trade submissions will now be sent to {channel.mention}.", ephemeral=True)

@bot.tree.command(name="wflchannelset", description="Set designated channel for W/F/L trade requests")
@app_commands.checks.has_permissions(manage_messages=True)
async def wflchannelset(interaction: discord.Interaction, channel: discord.TextChannel):
    c.execute("REPLACE INTO wfl_settings (guild_id, wfl_channel_id) VALUES (?, ?)", (interaction.guild.id, channel.id))
    conn.commit()
    await interaction.response.send_message(f"✅ W/F/L trade polls will now be sent to {channel.mention}.", ephemeral=True)

@bot.tree.command(name="lfchannelset", description="Set designated persistent channel for Looking For listings")
@app_commands.checks.has_permissions(manage_messages=True)
async def lfchannelset(interaction: discord.Interaction, channel: discord.TextChannel):
    c.execute("REPLACE INTO lf_settings (guild_id, lf_channel_id, message_id) VALUES (?, ?, NULL)", (interaction.guild.id, channel.id))
    conn.commit()
    await interaction.response.send_message(f"✅ Looking For board channel set to {channel.mention}. Posting live board now...", ephemeral=True)
    await update_lf_board(interaction.guild)

# 3. Moderator Set Value
@bot.tree.command(name="setvalue", description="Moderator: Set official Set Value of a skin")
@app_commands.checks.has_permissions(manage_messages=True)
async def setvalue(interaction: discord.Interaction, skin: str, value: float, demand: str = "Medium"):
    skin_key = resolve_skin(skin)
    today = datetime.date.today().strftime("%Y-%m-%d")
    c.execute("SELECT voted_val FROM skins WHERE name = ?", (skin_key,))
    row = c.fetchone()
    voted_val = row[0] if row else value

    c.execute("REPLACE INTO skins (name, set_val, voted_val, demand) VALUES (?, ?, ?, ?)", (skin_key, value, voted_val, demand))
    c.execute("INSERT INTO history (name, set_val, voted_val, date) VALUES (?, ?, ?, ?)", (skin_key, value, voted_val, today))
    conn.commit()
    await interaction.response.send_message(f"✅ **{skin_key.title()}** official **Set Value** updated to **{value}**.", ephemeral=True)

# 4. Add Skin Alias
@bot.tree.command(name="aliasadd", description="Moderator: Add abbreviation or keyword for a skin")
@app_commands.checks.has_permissions(manage_messages=True)
async def aliasadd(interaction: discord.Interaction, skin: str, alias: str):
    skin_key = resolve_skin(skin)
    alias_key = alias.lower().strip()
    c.execute("SELECT name FROM skins WHERE name = ?", (skin_key,))
    if not c.fetchone():
        await interaction.response.send_message(f"❌ Skin **{skin}** doesn't exist yet.", ephemeral=True)
        return
    c.execute("REPLACE INTO skin_aliases (alias, skin_name) VALUES (?, ?)", (alias_key, skin_key))
    conn.commit()
    await interaction.response.send_message(f"✅ Added abbreviation **{alias_key}** for skin **{skin_key.title()}**.", ephemeral=True)

# 5. View Skin Values
@bot.tree.command(name="value", description="Check a skin's Set Value, Voted Value, and history graph")
async def value(interaction: discord.Interaction, skin: str):
    skin_key = resolve_skin(skin)
    c.execute("SELECT set_val, voted_val, demand FROM skins WHERE name = ?", (skin_key,))
    row = c.fetchone()
    if not row:
        await interaction.response.send_message(f"❌ Skin **{skin}** not found.", ephemeral=True)
        return

    set_val, voted_val, demand = row
    c.execute("SELECT date, set_val, voted_val FROM history WHERE name = ?", (skin_key,))
    hist = c.fetchall()
    dates = [h[0] for h in hist]
    set_vals = [h[1] for h in hist]
    voted_vals = [h[2] for h in hist]
    
    plt.figure(figsize=(6, 3))
    plt.plot(dates, set_vals, marker='o', color='#2ecc71', linewidth=2, label='Set Value')
    plt.plot(dates, voted_vals, marker='s', color='#3498db', linestyle='--', linewidth=2, label='Voted Value')
    plt.title(f"{skin_key.title()} Value History")
    plt.ylabel("Value")
    plt.legend()
    plt.grid(True, linestyle=':', alpha=0.5)
    plt.tight_layout()
    
    buf = io.BytesIO()
    plt.savefig(buf, format='png')
    buf.seek(0)
    plt.close()

    file = discord.File(buf, filename="graph.png")
    embed = discord.Embed(title=f"🦖 {skin_key.title()}", color=discord.Color.green())
    embed.add_field(name="🛡️ Set Value", value=f"**{set_val}**", inline=True)
    embed.add_field(name="🗳️ Voted Value", value=f"**{voted_val}**", inline=True)
    embed.add_field(name="📊 Demand", value=demand, inline=True)
    embed.set_image(url="attachment://graph.png")
    await interaction.response.send_message(embed=embed, file=file)

# 6. Mod Review View for /submit
class TradeReviewView(discord.ui.View):
    def __init__(self, skin_key: str, proposed_val: float, submitter: discord.User):
        super().__init__(timeout=None)
        self.skin_key = skin_key
        self.proposed_val = proposed_val
        self.submitter = submitter

    @discord.ui.button(label="Valid Trade", style=discord.ButtonStyle.green, emoji="✅")
    async def approve(self, interaction: discord.Interaction, button: discord.ui.Button):
        c.execute("SELECT set_val, voted_val, demand FROM skins WHERE name = ?", (self.skin_key,))
        row = c.fetchone()
        if not row:
            await interaction.response.send_message("❌ Skin no longer exists.", ephemeral=True)
            return
        set_val, old_voted, demand = row
        new_voted = round((old_voted + self.proposed_val) / 2, 1)
        today = datetime.date.today().strftime("%Y-%m-%d")
        c.execute("UPDATE skins SET voted_val = ? WHERE name = ?", (new_voted, self.skin_key))
        c.execute("INSERT INTO history (name, set_val, voted_val, date) VALUES (?, ?, ?, ?)", (self.skin_key, set_val, new_voted, today))
        conn.commit()
        for item in self.children:
            item.disabled = True
        await interaction.message.edit(content=f"✅ **Approved by {interaction.user.mention}** — Voted Value updated to **{new_voted}**.", view=self)
        await interaction.response.send_message("Trade approved!", ephemeral=True)

    @discord.ui.button(label="Invalid Trade", style=discord.ButtonStyle.red, emoji="❌")
    async def reject(self, interaction: discord.Interaction, button: discord.ui.Button):
        for item in self.children:
            item.disabled = True
        await interaction.message.edit(content=f"❌ **Rejected by {interaction.user.mention}**.", view=self)
        await interaction.response.send_message("Trade marked invalid.", ephemeral=True)

# 6b. W/F/L View
class WFLView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.wins = set()
        self.fairs = set()
        self.loses = set()

    async def update_button_labels(self, interaction: discord.Interaction):
        for child in self.children:
            if child.custom_id == "win":
                child.label = f"🟢 Win ({len(self.wins)})"
            elif child.custom_id == "fair":
                child.label = f"🟡 Fair ({len(self.fairs)})"
            elif child.custom_id == "lose":
                child.label = f"🔴 Lose ({len(self.loses)})"
        await interaction.message.edit(view=self)

    @discord.ui.button(label="🟢 Win (0)", style=discord.ButtonStyle.secondary, custom_id="win")
    async def win_vote(self, interaction: discord.Interaction, button: discord.ui.Button):
        user_id = interaction.user.id
        self.fairs.discard(user_id)
        self.loses.discard(user_id)
        if user_id in self.wins:
            self.wins.remove(user_id)
            await interaction.response.send_message("Removed your **Win** vote.", ephemeral=True)
        else:
            self.wins.add(user_id)
            await interaction.response.send_message("Voted **Win**!", ephemeral=True)
        await self.update_button_labels(interaction)

    @discord.ui.button(label="🟡 Fair (0)", style=discord.ButtonStyle.secondary, custom_id="fair")
    async def fair_vote(self, interaction: discord.Interaction, button: discord.ui.Button):
        user_id = interaction.user.id
        self.wins.discard(user_id)
        self.loses.discard(user_id)
        if user_id in self.fairs:
            self.fairs.remove(user_id)
            await interaction.response.send_message("Removed your **Fair** vote.", ephemeral=True)
        else:
            self.fairs.add(user_id)
            await interaction.response.send_message("Voted **Fair**!", ephemeral=True)
        await self.update_button_labels(interaction)

    @discord.ui.button(label="🔴 Lose (0)", style=discord.ButtonStyle.secondary, custom_id="lose")
    async def lose_vote(self, interaction: discord.Interaction, button: discord.ui.Button):
        user_id = interaction.user.id
        self.wins.discard(user_id)
        self.fairs.discard(user_id)
        if user_id in self.loses:
            self.loses.remove(user_id)
            await interaction.response.send_message("Removed your **Lose** vote.", ephemeral=True)
        else:
            self.loses.add(user_id)
            await interaction.response.send_message("Voted **Lose**!", ephemeral=True)
        await self.update_button_labels(interaction)

# 6c. Looking For Board View (Pagination & Delete)
class LFBoardView(discord.ui.View):
    def __init__(self, listings, guild_id):
        super().__init__(timeout=None)
        self.listings = listings
        self.guild_id = guild_id
        self.page = 0
        self.per_page = 5
        self.update_buttons()

    def update_buttons(self):
        max_pages = max(1, (len(self.listings) + self.per_page - 1) // self.per_page)
        self.prev_button.disabled = self.page <= 0
        self.next_button.disabled = self.page >= max_pages - 1

    def build_embed(self, guild_name):
        embed = discord.Embed(title=f"📋 Active Server Looking For (L/F) Board", color=discord.Color.teal())
        if not self.listings:
            embed.description = "No active trade listings right now! Use `/lfcreate` to post one."
            return embed

        max_pages = (len(self.listings) + self.per_page - 1) // self.per_page
        self.page = max(0, min(self.page, max_pages - 1))

        start = self.page * self.per_page
        end = start + self.per_page
        current_chunk = self.listings[start:end]

        for item_id, user_id, username, have, looking, extra in current_chunk:
            field_name = f"🆔 #{item_id} | Posted by {username}"
            field_val = f"🟢 **Have:** {have}\n🎯 **Looking For:** {looking}"
            if extra:
                field_val += f"\n📝 **Note:** {extra}"
            embed.add_field(name=field_name, value=field_val, inline=False)

        embed.set_footer(text=f"Page {self.page + 1} of {max_pages} • Total Listings: {len(self.listings)}")
        return embed

    @discord.ui.button(label="◀️ Previous", style=discord.ButtonStyle.blurple, custom_id="lf_prev")
    async def prev_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page -= 1
        self.update_buttons()
        await interaction.response.edit_message(embed=self.build_embed(interaction.guild.name), view=self)

    @discord.ui.button(label="▶️ Next", style=discord.ButtonStyle.blurple, custom_id="lf_next")
    async def next_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page += 1
        self.update_buttons()
        await interaction.response.edit_message(embed=self.build_embed(interaction.guild.name), view=self)

# 7. User Trade Submission Command
@bot.tree.command(name="submit", description="Submit trade screenshot proof to update a skin's Voted Value")
async def submit(interaction: discord.Interaction, skin: str, trade_value: float, proof: discord.Attachment):
    verified, roblox_id = await check_bloxlink(interaction.guild.id, interaction.user.id)
    if not verified:
        await interaction.response.send_message("❌ Verify your Roblox account with **Bloxlink** first!", ephemeral=True)
        return

    c.execute("SELECT sub_channel_id FROM settings WHERE guild_id = ?", (interaction.guild.id,))
    setting = c.fetchone()
    if not setting:
        await interaction.response.send_message("❌ Moderators haven't set a submission channel yet (`/subchannelset`).", ephemeral=True)
        return

    skin_key = resolve_skin(skin)
    c.execute("SELECT set_val, voted_val FROM skins WHERE name = ?", (skin_key,))
    if not c.fetchone():
        await interaction.response.send_message(f"❌ Skin **{skin}** isn't in the database.", ephemeral=True)
        return

    mod_channel = bot.get_channel(setting[0])
    embed = discord.Embed(title=f"📩 Trade Proof: {skin_key.title()}", color=discord.Color.orange())
    embed.add_field(name="Submitted By", value=f"{interaction.user.mention} (Roblox ID: `{roblox_id}`)", inline=False)
    embed.add_field(name="Proposed Trade Value", value=f"**{trade_value}**", inline=True)
    embed.set_image(url=proof.url)

    view = TradeReviewView(skin_key, trade_value, interaction.user)
    await mod_channel.send(embed=embed, view=view)
    await interaction.response.send_message("✅ Trade proof sent to moderators!", ephemeral=True)

# 8. W/F/L Command
@bot.tree.command(name="wfl", description="Post a Win / Fair / Lose trade poll")
async def wfl(interaction: discord.Interaction, my: str, their: str):
    c.execute("SELECT wfl_channel_id FROM wfl_settings WHERE guild_id = ?", (interaction.guild.id,))
    setting = c.fetchone()
    target_channel = bot.get_channel(setting[0]) if setting else interaction.channel

    embed = discord.Embed(title="⚖️ Trade W / F / L Check", color=discord.Color.gold())
    embed.add_field(name="🟢 My Offer", value=my, inline=False)
    embed.add_field(name="🔴 Their Offer", value=their, inline=False)
    embed.set_footer(text=f"Requested by {interaction.user.display_name}", icon_url=interaction.user.display_avatar.url)

    view = WFLView()
    if target_channel != interaction.channel:
        await target_channel.send(embed=embed, view=view)
        await interaction.response.send_message(f"✅ W/F/L poll posted to {target_channel.mention}!", ephemeral=True)
    else:
        await interaction.response.send_message(embed=embed, view=view)

# 9. Looking For Commands (/lfcreate & /lfdelete)
@bot.tree.command(name="lfcreate", description="Add your trade listing to the server's Looking For board")
async def lfcreate(interaction: discord.Interaction, have: str, looking: str, extra_info: str = "None"):
    c.execute("SELECT lf_channel_id FROM lf_settings WHERE guild_id = ?", (interaction.guild.id,))
    if not c.fetchone():
        await interaction.response.send_message("❌ Moderators haven't set up the Looking For channel yet (`/lfchannelset`).", ephemeral=True)
        return

    c.execute("INSERT INTO lf_listings (guild_id, user_id, username, have_text, looking_text, extra_text) VALUES (?, ?, ?, ?, ?, ?)",
              (interaction.guild.id, interaction.user.id, interaction.user.display_name, have, looking, extra_info))
    conn.commit()

    await interaction.response.send_message("✅ Your trade listing has been added to the L/F board!", ephemeral=True)
    await update_lf_board(interaction.guild)

@bot.tree.command(name="lfdelete", description="Delete one of your active trade listings using its ID number")
async def lfdelete(interaction: discord.Interaction, listing_id: int):
    c.execute("SELECT user_id FROM lf_listings WHERE id = ? AND guild_id = ?", (listing_id, interaction.guild.id))
    row = c.fetchone()
    if not row:
        await interaction.response.send_message("❌ Listing ID not found.", ephemeral=True)
        return
    
    if row[0] != interaction.user.id and not interaction.user.guild_permissions.manage_messages:
        await interaction.response.send_message("❌ You can only delete your own listings (unless you are a moderator).", ephemeral=True)
        return

    c.execute("DELETE FROM lf_listings WHERE id = ?", (listing_id,))
    conn.commit()

    await interaction.response.send_message(f"✅ Listing #{listing_id} has been removed.", ephemeral=True)
    await update_lf_board(interaction.guild)

bot.run(DISCORD_TOKEN)
