# ============================================================
# 🕵️ DARK-INFO BOT — RENDER READY
# Local: polling | Render: webhook + health check + persistent disk
# ============================================================
import os
import re
import html
import time
import sqlite3
import asyncio
import logging
from collections import defaultdict
from datetime import datetime, timezone

import httpx
from dotenv import load_dotenv
from aiohttp import web
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    filters,
    ContextTypes,
)
from telegram.constants import ParseMode

# ============================================================
# ⚙️ CONFIG
# ============================================================
load_dotenv()

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
DARK_API_URL   = "https://dark-info.site/test/api.php"
DARK_API_KEY   = "Dark-info?008"

ALLOWED_USERS = []
RATE_LIMIT    = 10
RATE_WINDOW   = 60

# ============================================================
# 📝 LOGGING
# ============================================================
logging.basicConfig(
    format="%(asctime)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("telegram").setLevel(logging.WARNING)

# ============================================================
# 🗄️ DATABASE — Persistent Disk (Render) / Local fallback
# ============================================================
if os.path.isdir("/data") and os.access("/data", os.W_OK):
    DB_PATH = "/data/history.db"
    logger.info(f"📁 Using persistent disk DB: {DB_PATH}")
else:
    DB_PATH = "history.db"
    logger.info(f"📁 Using local DB: {DB_PATH}")

conn = sqlite3.connect(DB_PATH, check_same_thread=False)

try:
    cols = [r[1] for r in conn.execute("PRAGMA table_info(history)").fetchall()]
    if cols and "phone" not in cols:
        conn.execute("ALTER TABLE history ADD COLUMN phone TEXT")
        conn.commit()
        logger.info("✅ Migrated old history table: added 'phone' column")
except Exception as e:
    logger.warning(f"Migration skipped: {e}")

conn.execute("""
    CREATE TABLE IF NOT EXISTS history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        phone TEXT,
        timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
    )
""")
conn.execute("""
    CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY,
        first_name TEXT,
        username TEXT,
        joined_at DATETIME DEFAULT CURRENT_TIMESTAMP
    )
""")
conn.commit()

# ============================================================
# 🚦 RATE LIMIT & AUTH
# ============================================================
user_requests = defaultdict(list)

def check_rate_limit(user_id: int) -> bool:
    now = time.time()
    user_requests[user_id] = [t for t in user_requests[user_id] if now - t < RATE_WINDOW]
    if len(user_requests[user_id]) >= RATE_LIMIT:
        return False
    user_requests[user_id].append(now)
    return True

def is_allowed(user_id: int) -> bool:
    return True if not ALLOWED_USERS else user_id in ALLOWED_USERS

def register_user(update: Update):
    u = update.effective_user
    conn.execute(
        "INSERT OR IGNORE INTO users (user_id, first_name, username) VALUES (?, ?, ?)",
        (u.id, u.first_name or "", u.username or ""),
    )
    conn.commit()

# ============================================================
# 🌐 API CALL
# ============================================================
async def call_dark_api(phone_with_91: str) -> dict:
    params = {"key": DARK_API_KEY, "num": phone_with_91}
    async with httpx.AsyncClient(timeout=40) as client:
        r = await client.get(DARK_API_URL, params=params)
        r.raise_for_status()
        return r.json()

# ============================================================
# 🎨 FORMATTER
# ============================================================
FIELD_ICONS = {
    "Mobile": "📱", "Full Name": "👤", "Father's Name": "👨",
    "Mother's Name": "👩", "Wife Name": "💑", "Husband Name": "💑",
    "Son Name": "👦", "Daughter Name": "👧", "Brother Name": "🧑",
    "Sister Name": "👩‍🦰", "Address": "🏠", "Adres": "🏠",
    "Document Number": "🆔", "Email": "📧", "DOB": "🎂",
    "Gender": "⚧", "Alt Number": "☎️", "Circle": "🗺️",
    "Operator": "📡", "ID": "🔖",
}

def _clean(v) -> bool:
    if v is None:
        return False
    s = str(v).strip()
    return s != "" and s.lower() not in ("null", "none", "n/a", "-", "na")

def format_dark_info(data: dict, phone: str) -> str:
    try:
        details = data["Data"]["Main≠details"]["Details"][0]
    except (KeyError, IndexError, TypeError):
        logger.warning(f"Unexpected API structure: {data}")
        return (
            "╭──────────────────────╮\n"
            "   ❌ <b>NO RECORD FOUND</b>\n"
            "╰──────────────────────╯\n\n"
            f"🔎 Number : <code>{html.escape(phone)}</code>\n"
            "💡 Try another number."
        )

    name = details.get("Full Name") or "Unknown"
    lines = [
        "╔═══════════════════════╗",
        "   🕵️  <b>DARK-INFO REPORT</b>",
        "╚═══════════════════════╝",
        "",
        f"📞 <b>Query:</b> <code>+91 {html.escape(phone)}</code>",
        f"👤 <b>Name :</b> <b>{html.escape(str(name))}</b>",
        "━" * 22,
        "",
    ]

    primary_keys  = ["Full Name", "Father's Name", "Mother's Name", "DOB", "Gender"]
    contact_keys  = ["Mobile", "Alt Number", "Email"]
    family_keys   = ["Wife Name", "Husband Name", "Son Name", "Daughter Name", "Brother Name", "Sister Name"]
    location_keys = ["Address", "Adres", "Circle", "Operator"]
    id_keys       = ["Document Number", "ID"]

    shown = set()

    def add_section(title, keys):
        block = []
        for k in keys:
            if k in details and _clean(details[k]):
                icon = FIELD_ICONS.get(k, "🔹")
                block.append(f"{icon} <b>{html.escape(k)}:</b> <code>{html.escape(str(details[k]))}</code>")
                shown.add(k)
        if block:
            lines.append(title)
            lines.extend(block)
            lines.append("")

    add_section("🧾 <b>IDENTITY</b>", primary_keys)
    add_section("📞 <b>CONTACT</b>", contact_keys)
    add_section("👨‍👩‍👧 <b>FAMILY</b>", family_keys)
    add_section("📍 <b>LOCATION</b>", location_keys)
    add_section("🆔 <b>DOCUMENTS</b>", id_keys)

    extras = {k: v for k, v in details.items() if k not in shown and _clean(v)}
    if extras:
        lines.append("📦 <b>OTHER</b>")
        for k, v in extras.items():
            lines.append(f"🔹 <b>{html.escape(str(k))}:</b> <code>{html.escape(str(v))}</code>")
        lines.append("")

    lines.append("━" * 22)
    lines.append(f"🕒 <i>{datetime.now(timezone.utc).strftime('%d %b %Y • %H:%M UTC')}</i>")
    return "\n".join(lines)

# ============================================================
# 🎛️ KEYBOARDS
# ============================================================
def main_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔍  New Number Lookup", callback_data="search")],
        [
            InlineKeyboardButton("📜 History", callback_data="history"),
            InlineKeyboardButton("📊 Stats",   callback_data="stats"),
        ],
        [InlineKeyboardButton("ℹ️ Help", callback_data="help")],
    ])

def result_kb(phone: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("📋 Copy Number", callback_data=f"copy_{phone}"),
            InlineKeyboardButton("🔁 Recheck",     callback_data=f"re_{phone}"),
        ],
        [InlineKeyboardButton("🔍 New Lookup", callback_data="search")],
        [InlineKeyboardButton("🏠 Main Menu",  callback_data="menu")],
    ])

async def show_main_menu(target, edit=False):
    text = (
        "╔═══════════════════════╗\n"
        "     🕵️  <b>DARK-INFO BOT</b>\n"
        "╚═══════════════════════╝\n\n"
        "Ek premium number intelligence tool.\n"
        "Sirf ek number bhejo — poori details milegi. ✨\n\n"
        "📌 <b>Features</b>\n"
        "  ├ 📱 Indian mobile number lookup\n"
        "  ├ 👤 Name, family, address\n"
        "  ├ 🆔 Documents & contact info\n"
        "  └ 📜 Personal history & stats\n\n"
        "👉 <b>Private:</b> sirf number bhejo\n"
        "👉 <b>Group:</b> <code>/num 9876543210</code>"
    )
    kb = main_menu_kb()
    if edit:
        await target.edit_message_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    else:
        await target.reply_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)

# ============================================================
# 🏁 COMMANDS
# ============================================================
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update.effective_user.id):
        await update.message.reply_text("⛔ Aap authorized user nahi hain.")
        return
    register_user(update)
    context.user_data.clear()
    await show_main_menu(update.message)

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (
        "📖 <b>How to Use</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "💬 <b>Private Chat:</b>\n"
        "  Koi bhi 10-digit number bhejo\n"
        "  Example: <code>9876543210</code>\n\n"
        "👥 <b>Group Chat:</b>\n"
        "  <code>/num 9876543210</code> bhejo\n\n"
        "📌 <b>Commands</b>\n"
        "/start    — Main menu\n"
        "/num      — Group lookup\n"
        "/history  — Last searches\n"
        "/stats    — Bot statistics\n"
        "/help     — Yeh message\n\n"
        "💡 <i>Tip: +91 ke saath bhi bhej sakte ho</i>"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)

async def history_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rows = conn.execute(
        "SELECT phone, timestamp FROM history WHERE user_id=? ORDER BY id DESC LIMIT 10",
        (update.effective_user.id,),
    ).fetchall()
    if not rows:
        await update.message.reply_text("📭 Aapki koi history nahi hai.")
        return
    text = "📜 <b>Your Last 10 Lookups</b>\n━━━━━━━━━━━━━━━━━━\n\n"
    for i, (ph, ts) in enumerate(rows, 1):
        text += f"<b>{i}.</b> <code>{html.escape(ph or '?')}</code>\n     <i>{ts}</i>\n"
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)

async def stats_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    total = conn.execute("SELECT COUNT(*) FROM history").fetchone()[0]
    today = conn.execute(
        "SELECT COUNT(*) FROM history WHERE DATE(timestamp)=DATE('now')"
    ).fetchone()[0]
    users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    text = (
        "📊 <b>Bot Statistics</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        f"👥 Users         : <code>{users}</code>\n"
        f"🔍 Total Lookups : <code>{total}</code>\n"
        f"📅 Today         : <code>{today}</code>"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)

# ============================================================
# 🎯 /num COMMAND (Group + Private)
# ============================================================
PHONE_RE = re.compile(r"[6-9]\d{9}")

async def num_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user

    if not is_allowed(user.id):
        await update.message.reply_text("⛔ Aap authorized user nahi hain.")
        return

    if not check_rate_limit(user.id):
        await update.message.reply_text(
            f"⏳ <b>Slow down!</b>\n\n{RATE_WINDOW} seconds baad try karein.",
            parse_mode=ParseMode.HTML,
        )
        return

    if not context.args:
        await update.message.reply_text(
            "📖 <b>Usage:</b> <code>/num 9876543210</code>\n\n"
            "Number ke saath command bhejo.",
            parse_mode=ParseMode.HTML,
        )
        return

    text = " ".join(context.args)
    digits = re.sub(r"\D", "", text)

    if digits.startswith("91") and len(digits) == 12:
        digits = digits[2:]

    if not PHONE_RE.fullmatch(digits):
        await update.message.reply_text(
            "❌ <b>Invalid Number</b>\n\n"
            "Valid 10-digit Indian mobile number bhejo.\n\n"
            "✅ Example: <code>/num 9876543210</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    register_user(update)
    api_query = "91" + digits
    await run_lookup(update.message, user.id, api_query, display_phone=digits)

# ============================================================
# 🔘 CALLBACK HANDLER
# ============================================================
async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()

    if not is_allowed(q.from_user.id):
        await q.edit_message_text("⛔ Aap authorized user nahi hain.")
        return

    data = q.data

    if data == "search":
        context.user_data["awaiting"] = True
        await q.edit_message_text(
            "🔍 <b>Number bhejo</b>\n\n"
            "Example: <code>9876543210</code>\n"
            "Ya <code>+91 9876543210</code>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("↩️ Back", callback_data="menu")]]
            ),
        )

    elif data == "menu":
        await show_main_menu(q, edit=True)

    elif data == "history":
        rows = conn.execute(
            "SELECT phone, timestamp FROM history WHERE user_id=? ORDER BY id DESC LIMIT 10",
            (q.from_user.id,),
        ).fetchall()
        txt = "📭 Aapki koi history nahi hai." if not rows else (
            "📜 <b>Your Last 10 Lookups</b>\n━━━━━━━━━━━━━━━━━━\n\n"
            + "\n".join(
                f"<b>{i}.</b> <code>{html.escape(ph or '?')}</code>\n     <i>{ts}</i>"
                for i, (ph, ts) in enumerate(rows, 1)
            )
        )
        await q.edit_message_text(
            txt, parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("🏠 Menu", callback_data="menu")]]
            ),
        )

    elif data == "stats":
        total = conn.execute("SELECT COUNT(*) FROM history").fetchone()[0]
        today = conn.execute(
            "SELECT COUNT(*) FROM history WHERE DATE(timestamp)=DATE('now')"
        ).fetchone()[0]
        users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        txt = (
            "📊 <b>Bot Statistics</b>\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            f"👥 Users         : <code>{users}</code>\n"
            f"🔍 Total Lookups : <code>{total}</code>\n"
            f"📅 Today         : <code>{today}</code>"
        )
        await q.edit_message_text(
            txt, parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("🏠 Menu", callback_data="menu")]]
            ),
        )

    elif data == "help":
        txt = (
            "📖 <b>How to Use</b>\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            "💬 <b>Private:</b> number bhejo\n"
            "👥 <b>Group:</b> <code>/num 9876543210</code>\n\n"
            "💡 <i>Tip: +91 ke saath bhi bhej sakte ho</i>"
        )
        await q.edit_message_text(
            txt, parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("🏠 Menu", callback_data="menu")]]
            ),
        )

    elif data.startswith("copy_"):
        phone = data.replace("copy_", "")
        await q.answer(f"📋 {phone}", show_alert=True)

    elif data.startswith("re_"):
        phone = data.replace("re_", "")
        await run_lookup(q.message, q.from_user.id, "91" + phone, display_phone=phone)

# ============================================================
# 💬 MESSAGE HANDLER (Private only — group me silent)
# ============================================================
async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    chat_type = update.effective_chat.type

    if chat_type in ("group", "supergroup", "channel"):
        return

    if not is_allowed(user.id):
        await update.message.reply_text("⛔ Aap authorized user nahi hain.")
        return

    if not check_rate_limit(user.id):
        await update.message.reply_text(
            f"⏳ <b>Slow down!</b>\n\n{RATE_WINDOW} seconds baad try karein.",
            parse_mode=ParseMode.HTML,
        )
        return

    text = update.message.text.strip()
    digits = re.sub(r"\D", "", text)

    if digits.startswith("91") and len(digits) == 12:
        digits = digits[2:]

    if not PHONE_RE.fullmatch(digits):
        await update.message.reply_text(
            "❌ <b>Invalid Number</b>\n\n"
            "Valid 10-digit Indian mobile number bhejo.\n\n"
            "✅ Example: <code>9876543210</code>\n"
            "📌 Group me: <code>/num 9876543210</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    register_user(update)
    api_query = "91" + digits
    await run_lookup(update.message, user.id, api_query, display_phone=digits)

# ============================================================
# 🔎 LOOKUP ENGINE
# ============================================================
async def run_lookup(message_obj, user_id: int, phone: str, display_phone: str = None):
    shown = display_phone or phone

    progress = await message_obj.reply_text(
        f"🔎 <b>Searching…</b>\n\n📞 <code>{html.escape(shown)}</code>\n⏳ Please wait…",
        parse_mode=ParseMode.HTML,
    )

    await asyncio.sleep(0.5)
    try:
        await progress.edit_text(
            f"🛰️ <b>Querying database…</b>\n\n📞 <code>{html.escape(shown)}</code>\n📡 Connecting…",
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        pass

    try:
        data = await call_dark_api(phone)
        logger.info(f"API RESPONSE for {phone}: {data}")

        formatted = format_dark_info(data, shown)
        if len(formatted) > 4000:
            formatted = formatted[:4000] + "\n…<i>truncated</i>"

        await progress.edit_text(
            formatted,
            parse_mode=ParseMode.HTML,
            reply_markup=result_kb(shown),
        )

        conn.execute(
            "INSERT INTO history (user_id, phone) VALUES (?, ?)",
            (user_id, shown),
        )
        conn.commit()

    except httpx.TimeoutException:
        await progress.edit_text(
            "⏰ <b>Timeout</b>\n\nServer ne response nahi diya. Thodi der baad try karein.",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("🔁 Retry", callback_data=f"re_{shown}")]]
            ),
        )
    except Exception as e:
        logger.exception("Lookup failed")
        await progress.edit_text(
            f"❌ <b>Error</b>\n\n<code>{html.escape(str(e))}</code>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("🏠 Menu", callback_data="menu")]]
            ),
        )

# ============================================================
# 🌐 WEBHOOK SERVER (Render)
# ============================================================
async def run_webhook(app: Application, port: int, webhook_url: str):
    """Start aiohttp server with Telegram webhook + health check."""

    await app.initialize()
    await app.start()

    await app.bot.set_webhook(
        webhook_url,
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=True,
    )

    async def telegram_webhook(request):
        try:
            data = await request.json()
            update = Update.de_json(data, app.bot)
            await app.update_queue.put(update)
            return web.Response(text="OK")
        except Exception:
            logger.exception("Webhook processing error")
            return web.Response(text="Error", status=500)

    async def health(request):
        return web.Response(text="OK")

    async def root(request):
        return web.Response(
            text=f"🤖 Dark-Info Bot is running!\nWebhook: {webhook_url}"
        )

    web_app = web.Application()
    web_app.router.add_get("/", root)
    web_app.router.add_get("/health", health)
    web_app.router.add_post("/webhook", telegram_webhook)

    runner = web.AppRunner(web_app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()

    logger.info(f"✅ Webhook server running on port {port}")
    logger.info(f"✅ Webhook URL: {webhook_url}")

    # Keep running forever
    await asyncio.Event().wait()

# ============================================================
# 🏁 MAIN
# ============================================================
def build_app() -> Application:
    app = Application.builder().token(TELEGRAM_TOKEN).build()

    app.add_handler(CommandHandler("start",   start_cmd))
    app.add_handler(CommandHandler("help",    help_cmd))
    app.add_handler(CommandHandler("history", history_cmd))
    app.add_handler(CommandHandler("stats",   stats_cmd))
    app.add_handler(CommandHandler("num",     num_cmd))
    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    return app


def main():
    if not TELEGRAM_TOKEN:
        print("❌ TELEGRAM_TOKEN set nahi hai!")
        print("   Local: .env file me daalo")
        print("   Render: Environment tab me TELEGRAM_TOKEN add karo")
        return

    app = build_app()
    render_url = os.getenv("RENDER_EXTERNAL_URL")

    if render_url:
        # ☁️ Render — webhook mode
        port = int(os.getenv("PORT", 8080))
        webhook_url = f"{render_url}/webhook"
        logger.info(f"🌐 Starting WEBHOOK mode: {webhook_url}")
        asyncio.run(run_webhook(app, port, webhook_url))
    else:
        # 💻 Local — polling mode
        logger.info("💻 Starting POLLING mode (local)")
        print("🤖 Dark-Info Bot chalu hai… (polling)")
        app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
