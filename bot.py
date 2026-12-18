import os
import time
import sqlite3
import traceback

import discord
from discord import app_commands
from discord.ext import tasks
from dotenv import load_dotenv

load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN")
GUILD_ID = os.getenv("GUILD_ID")  # اختياري: لو حطيته الأوامر بتظهر فورًا في السيرفر ده

BRAND = discord.Color.from_rgb(255, 105, 180)
COOLDOWN_SECONDS = 30   # الانتظار بين كل همسة والتانية لنفس الشخص
KEEP_DAYS = 7           # الهمسات بتتمسح من قاعدة البيانات بعد كام يوم
MAX_LEN = 1000

# ------------------------------------------------------------------ #
#                              Database                              #
# ------------------------------------------------------------------ #
db = sqlite3.connect(os.path.join(os.path.dirname(os.path.abspath(__file__)), "whispers.db"),
                     check_same_thread=False)
db.row_factory = sqlite3.Row
db.execute("PRAGMA journal_mode=WAL")
db.executescript(
    """
CREATE TABLE IF NOT EXISTS whispers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER, channel_id INTEGER, message_id INTEGER,
    sender_id INTEGER, target_id INTEGER, text TEXT,
    created REAL, opened INTEGER DEFAULT 0, reported INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS blocked (
    guild_id INTEGER, user_id INTEGER, PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE IF NOT EXISTS settings (
    guild_id INTEGER PRIMARY KEY, report_channel INTEGER
);
"""
)
db.commit()

last_sent: dict[tuple[int, int], float] = {}


def get_whisper(wid: int):
    return db.execute("SELECT * FROM whispers WHERE id=?", (wid,)).fetchone()


# ------------------------------------------------------------------ #
#                           Sending whispers                         #
# ------------------------------------------------------------------ #
async def send_whisper(interaction: discord.Interaction, target: discord.Member, text: str):
    await interaction.response.defer(ephemeral=True)
    g, sender = interaction.guild, interaction.user
    text = text.strip()

    if not text:
        return await interaction.followup.send("❌ الرسالة فاضية.", ephemeral=True)
    if target.bot or target.id == sender.id:
        return await interaction.followup.send("❌ مينفعش تبعت همسة للبوت أو لنفسك.", ephemeral=True)
    if db.execute("SELECT 1 FROM blocked WHERE guild_id=? AND user_id=?", (g.id, target.id)).fetchone():
        return await interaction.followup.send("🔕 العضو ده قافل استقبال الهمسات.", ephemeral=True)

    key = (g.id, sender.id)
    wait = COOLDOWN_SECONDS - (time.time() - last_sent.get(key, 0))
    if wait > 0:
        return await interaction.followup.send(f"⏳ استنى {int(wait) + 1} ثانية قبل الهمسة الجاية.", ephemeral=True)

    cur = db.execute(
        "INSERT INTO whispers (guild_id, channel_id, sender_id, target_id, text, created) "
        "VALUES (?,?,?,?,?,?)",
        (g.id, interaction.channel_id, sender.id, target.id, text, time.time()),
    )
    db.commit()
    wid = cur.lastrowid

    embed = discord.Embed(
        title="💌 همسة مجهولة",
        description=(f"وصلت همسة لـ {target.mention}\n"
                     "دوس على الزر عشان تفتحها، **محدش غيره يقدر يشوفها** 🤫"),
        color=BRAND,
    )
    try:
        msg = await interaction.channel.send(
            content=target.mention, embed=embed, view=WhisperView(),
            allowed_mentions=discord.AllowedMentions(users=[target]))
    except (discord.Forbidden, discord.HTTPException):
        db.execute("DELETE FROM whispers WHERE id=?", (wid,))
        db.commit()
        return await interaction.followup.send("❌ معنديش صلاحية الكتابة في الروم ده.", ephemeral=True)

    db.execute("UPDATE whispers SET message_id=? WHERE id=?", (msg.id, wid))
    db.commit()
    last_sent[key] = time.time()
    await interaction.followup.send(
        "✅ الهمسة اتبعتت وهويتك مخفية عن الكل 🤫\n"
        "_(الأدمن بيعرفوا هويتك بس لو المستلم بلّغ عن الهمسة)_", ephemeral=True)


class WhisperModal(discord.ui.Modal, title="💌 همسة مجهولة"):
    text = discord.ui.TextInput(
        label="رسالتك", style=discord.TextStyle.paragraph, max_length=MAX_LEN,
        placeholder="اكتب اللي عايز تقوله... (هويتك مخفية)")

    def __init__(self, target: discord.Member):
        super().__init__()
        self.target = target

    async def on_submit(self, interaction: discord.Interaction):
        await send_whisper(interaction, self.target, str(self.text))

    async def on_error(self, interaction: discord.Interaction, error: Exception):
        traceback.print_exception(type(error), error, error.__traceback__)
        if interaction.response.is_done():
            await interaction.followup.send("😵 حصل خطأ، جرّب تاني.", ephemeral=True)
        else:
            await interaction.response.send_message("😵 حصل خطأ، جرّب تاني.", ephemeral=True)


# ------------------------------------------------------------------ #
#                       Opening / replying / report                  #
# ------------------------------------------------------------------ #
class ReplyView(discord.ui.View):
    """بتظهر للمستلم بس (ephemeral) مع الهمسة."""

    def __init__(self, wid: int):
        super().__init__(timeout=900)
        self.wid = wid

    @discord.ui.button(label="رد بهمسة", emoji="↩️", style=discord.ButtonStyle.secondary)
    async def reply(self, interaction: discord.Interaction, button: discord.ui.Button):
        row = get_whisper(self.wid)
        if not row:
            return await interaction.response.send_message("⌛ الهمسة دي انتهت.", ephemeral=True)
        try:
            sender = await interaction.guild.fetch_member(row["sender_id"])
        except discord.HTTPException:
            return await interaction.response.send_message("❌ صاحب الهمسة مش موجود في السيرفر.", ephemeral=True)
        await interaction.response.send_modal(WhisperModal(sender))

    @discord.ui.button(label="إبلاغ", emoji="🚩", style=discord.ButtonStyle.danger)
    async def report(self, interaction: discord.Interaction, button: discord.ui.Button):
        row = get_whisper(self.wid)
        if not row:
            return await interaction.response.send_message("⌛ الهمسة دي انتهت.", ephemeral=True)
        if row["reported"]:
            return await interaction.response.send_message("✅ الهمسة دي اتبلّغ عنها قبل كده.", ephemeral=True)
        cfg = db.execute("SELECT report_channel FROM settings WHERE guild_id=?", (row["guild_id"],)).fetchone()
        ch = interaction.guild.get_channel(cfg["report_channel"]) if cfg and cfg["report_channel"] else None
        if not ch:
            return await interaction.response.send_message(
                "⚠️ السيرفر ماحطش قناة للبلاغات. كلّم الأدمن، أو استخدم `/منع_الهمسات`.", ephemeral=True)
        e = discord.Embed(title="🚩 بلاغ عن همسة", description=row["text"], color=discord.Color.red())
        e.add_field(name="المرسل", value=f"<@{row['sender_id']}> (`{row['sender_id']}`)")
        e.add_field(name="المستلم", value=f"<@{row['target_id']}>")
        if row["message_id"]:
            e.add_field(name="الرسالة", inline=False, value=(
                f"https://discord.com/channels/{row['guild_id']}/{row['channel_id']}/{row['message_id']}"))
        try:
            await ch.send(embed=e)
        except discord.HTTPException:
            return await interaction.response.send_message("❌ مقدرتش أبعت البلاغ لقناة الأدمن.", ephemeral=True)
        db.execute("UPDATE whispers SET reported=1 WHERE id=?", (self.wid,))
        db.commit()
        await interaction.response.send_message("✅ تم الإبلاغ، الأدمن هيراجعها.", ephemeral=True)


class WhisperView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="افتح الهمسة", emoji="🔓", style=discord.ButtonStyle.primary,
                       custom_id="whisper:open")
    async def open(self, interaction: discord.Interaction, button: discord.ui.Button):
        row = db.execute("SELECT * FROM whispers WHERE message_id=?", (interaction.message.id,)).fetchone()
        if not row:
            return await interaction.response.send_message("⌛ الهمسة دي انتهت صلاحيتها.", ephemeral=True)
        if interaction.user.id != row["target_id"]:
            return await interaction.response.send_message("🙈 الهمسة دي مش ليك.", ephemeral=True)

        e = discord.Embed(title="💌 همسة مجهولة ليك", description=row["text"], color=BRAND)
        e.set_footer(text="من: مجهول 🕵️ • الرسالة دي ظاهرة ليك أنت بس")
        await interaction.response.send_message(embed=e, view=ReplyView(row["id"]), ephemeral=True)

        if not row["opened"]:
            db.execute("UPDATE whispers SET opened=1 WHERE id=?", (row["id"],))
            db.commit()
            opened = discord.Embed(title="💌 همسة مجهولة",
                                   description=f"✅ {interaction.user.mention} فتح الهمسة", color=BRAND)
            try:
                await interaction.message.edit(embed=opened)
            except discord.HTTPException:
                pass


# ------------------------------------------------------------------ #
#                                Client                              #
# ------------------------------------------------------------------ #
class WhisperBot(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents.default())
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        self.add_view(WhisperView())
        cleanup.start()
        if GUILD_ID:
            g = discord.Object(int(GUILD_ID))
            self.tree.copy_global_to(guild=g)
            await self.tree.sync(guild=g)
        else:
            await self.tree.sync()


bot = WhisperBot()
tree = bot.tree


@tasks.loop(hours=1)
async def cleanup():
    db.execute("DELETE FROM whispers WHERE created < ?", (time.time() - KEEP_DAYS * 86400,))
    db.commit()


@bot.event
async def on_ready():
    await bot.change_presence(activity=discord.Game(name="همسة 💌 | /همسة"))
    print(f"Logged in as {bot.user}")


@tree.error
async def on_app_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.MissingPermissions):
        msg = "❌ ماعندكش الصلاحية للأمر ده."
    else:
        traceback.print_exception(type(error), error, error.__traceback__)
        msg = "😵 حصل خطأ غير متوقع، جرّب تاني."
    if interaction.response.is_done():
        await interaction.followup.send(msg, ephemeral=True)
    else:
        await interaction.response.send_message(msg, ephemeral=True)


# ------------------------------------------------------------------ #
#                               Commands                             #
# ------------------------------------------------------------------ #
@tree.command(name="همسة", description="ابعت رسالة مجهولة لعضو، محدش يشوفها غيره")
@app_commands.guild_only()
@app_commands.rename(member="العضو")
@app_commands.describe(member="الشخص اللي هتبعتله الهمسة")
async def whisper(interaction: discord.Interaction, member: discord.Member):
    await interaction.response.send_modal(WhisperModal(member))


@tree.context_menu(name="ابعت همسة")
@app_commands.guild_only()
async def whisper_ctx(interaction: discord.Interaction, member: discord.Member):
    await interaction.response.send_modal(WhisperModal(member))


@tree.command(name="منع_الهمسات", description="قفل أو فتح استقبال الهمسات ليك")
@app_commands.guild_only()
async def toggle_block(interaction: discord.Interaction):
    g, u = interaction.guild_id, interaction.user.id
    if db.execute("SELECT 1 FROM blocked WHERE guild_id=? AND user_id=?", (g, u)).fetchone():
        db.execute("DELETE FROM blocked WHERE guild_id=? AND user_id=?", (g, u))
        msg = "🔔 اتفتح استقبال الهمسات."
    else:
        db.execute("INSERT INTO blocked (guild_id, user_id) VALUES (?, ?)", (g, u))
        msg = "🔕 اتقفل استقبال الهمسات. محدش هيقدر يبعتلك."
    db.commit()
    await interaction.response.send_message(msg, ephemeral=True)


@tree.command(name="قناة_البلاغات", description="(أدمن) تحديد القناة اللي بتوصلها بلاغات الهمسات")
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
@app_commands.checks.has_permissions(manage_guild=True)
@app_commands.rename(channel="القناة")
async def set_report_channel(interaction: discord.Interaction, channel: discord.TextChannel):
    db.execute("INSERT INTO settings (guild_id, report_channel) VALUES (?, ?) "
               "ON CONFLICT(guild_id) DO UPDATE SET report_channel=excluded.report_channel",
               (interaction.guild_id, channel.id))
    db.commit()
    await interaction.response.send_message(f"✅ بلاغات الهمسات هتوصل في {channel.mention}", ephemeral=True)


@tree.command(name="مساعدة_همسة", description="إزاي بتشتغل الهمسة؟")
async def help_cmd(interaction: discord.Interaction):
    e = discord.Embed(title="💌 بوت همسة", color=BRAND, description=(
        "ابعت رسالة مجهولة لأي عضو، ومحدش غيره يقدر يقراها.\n\n"
        "**إزاي؟**\n"
        "1️⃣ اكتب `/همسة` واختار العضو (أو كليك يمين على العضو ← Apps ← ابعت همسة)\n"
        "2️⃣ اكتب رسالتك في النافذة اللي هتفتح\n"
        "3️⃣ هتظهر رسالة في الروم للمستلم بزرار «افتح الهمسة»، هو بس اللي يقدر يفتحها\n\n"
        "**أوامر تانية**\n"
        "`/منع_الهمسات` قفل أو فتح استقبال الهمسات\n"
        "`/قناة_البلاغات` (أدمن) تحديد قناة البلاغات\n\n"
        f"🔒 هويتك مخفية عن الكل. الأدمن بيعرفوها بس لو المستلم بلّغ عن الهمسة.\n"
        f"🗑️ الهمسات بتتمسح تلقائي بعد {KEEP_DAYS} أيام."))
    await interaction.response.send_message(embed=e, ephemeral=True)


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("حط DISCORD_TOKEN في ملف .env")
    bot.run(TOKEN)
