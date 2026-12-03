import asyncio
import json
import os
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.error import TelegramError
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# ==========================================
# 1. CONFIGURATION & ENV VARIABLES
# ==========================================
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
OWNER_ID = int(os.environ.get("OWNER_ID", "0"))

FORCE_SUB_CHAT = os.environ.get("FORCE_SUB_CHANNEL", "").strip()
if FORCE_SUB_CHAT and not FORCE_SUB_CHAT.startswith("@") and not FORCE_SUB_CHAT.lstrip("-").isdigit():
    FORCE_SUB_CHAT = f"@{FORCE_SUB_CHAT}"

FORCE_SUB_URL = os.environ.get(
    "FORCE_SUB_URL",
    f"https://t.me/{FORCE_SUB_CHAT.lstrip('@')}" if FORCE_SUB_CHAT.startswith("@") else "https://t.me/",
)

DB_FILE = os.environ.get("DB_FILE", "auraa_bot_db.json")
DEFAULT_CREDITS = int(os.environ.get("DEFAULT_CREDITS", "0"))  # Shuru mein 0 credits
REFERRAL_BONUS = int(os.environ.get("REFERRAL_BONUS", "0"))    # Bina owner ke free credit nahi
DAILY_BONUS = int(os.environ.get("DAILY_BONUS", "0"))          # Bina owner ke free credit nahi
LOOKUP_COST = int(os.environ.get("LOOKUP_COST", "1"))
AUTO_DELETE_SECONDS = 180  # 3 minutes

if not BOT_TOKEN:
    raise RuntimeError("Missing BOT_TOKEN environment variable.")


# ==========================================
# 2. RENDER HEALTH SERVER (DUMMY HTTP)
# ==========================================
class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"OK - Bot is running")

    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, format, *args):
        return


def start_health_server():
    port = int(os.environ.get("PORT", "10000"))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()


# ==========================================
# 3. JSON DATABASE HELPERS
# ==========================================
db_lock = threading.Lock()


def load_db() -> dict:
    default_data = {
        "users": {},
        "coupons": {},
        "observed_profiles": {},
    }
    if not os.path.exists(DB_FILE):
        return default_data
    try:
        with open(DB_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        for k, v in default_data.items():
            data.setdefault(k, v)
        return data
    except Exception:
        return default_data


def save_db(data: dict):
    with db_lock:
        tmp_file = f"{DB_FILE}.tmp"
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(tmp_file, DB_FILE)


db = load_db()


def ensure_user(user_id: int, referrer_id: int | None = None) -> tuple[dict, bool]:
    uid_str = str(user_id)
    users = db.setdefault("users", {})
    is_new = uid_str not in users

    if is_new:
        users[uid_str] = {
            "credits": DEFAULT_CREDITS,
            "referrals": 0,
            "referred_by": None,
            "claimed_coupons": [],
            "last_daily": 0,
            "pending_mode": None,
            "joined_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        if referrer_id and referrer_id != user_id:
            ref_str = str(referrer_id)
            if ref_str in users:
                users[uid_str]["referred_by"] = referrer_id
                users[ref_str]["referrals"] = users[ref_str].get("referrals", 0) + 1
                if REFERRAL_BONUS > 0:
                    users[ref_str]["credits"] = users[ref_str].get("credits", 0) + REFERRAL_BONUS

        save_db(db)
    else:
        users[uid_str].setdefault("pending_mode", None)

    return users[uid_str], is_new


def set_user_mode(user_id: int, mode: str | None):
    u, _ = ensure_user(user_id)
    u["pending_mode"] = mode
    save_db(db)


# ==========================================
# 4. KEYBOARDS & MENUS (MAIN + PAGE 1 & 2)
# ==========================================
UNAVAILABLE_BUTTONS = {
    "📱 NUMBER",
    "👨‍👩‍👧 AADHAR-FAM",
    "🪪 AADHAR-INFO",
    "🚗 VEHICLE-NUM",
    "🚘 VEHICLE-INFO",
    "🗂️ LEAK-OSINT",
    "🗳️ VOTER-INFO",
    "📄 MOBILE-RC",
    "💸 UPI-INFO",
    "🔥 LPG-INFO",
    "🌐 PAK-INFO",
    "🚦 CHALLAN",
    "📲 IMEI",
    "🍚 RATION",
}


def force_sub_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📢 JOIN CHANNEL", url=FORCE_SUB_URL)],
        [InlineKeyboardButton("✅ VERIFY NOW", callback_data="verify_sub")],
    ])


def main_reply_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton("🔍 TELEGRAM"), KeyboardButton("📱 NUMBER"), KeyboardButton("👤 SELECT USER")],
            [KeyboardButton("📂 OPEN-OSINT-MENU")],
            [KeyboardButton("🎟️ COUPON"), KeyboardButton("🎁 REFER & EARN"), KeyboardButton("💳 BUY CREDIT")],
            [KeyboardButton("👤 MY-ACCOUNT-INFO")],
        ],
        resize_keyboard=True,
    )


def page1_reply_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton("🔍 TELEGRAM"), KeyboardButton("📱 NUMBER"), KeyboardButton("👨‍👩‍👧 AADHAR-FAM")],
            [KeyboardButton("🪪 AADHAR-INFO"), KeyboardButton("🚗 VEHICLE-NUM"), KeyboardButton("🚘 VEHICLE-INFO")],
            [KeyboardButton("🌐 IP-INFO"), KeyboardButton("📮 PIN-CODE"), KeyboardButton("🏦 IFSC")],
            [KeyboardButton("🔄 SWITCH-PAGE 2"), KeyboardButton("🏠 MAIN MENU")],
        ],
        resize_keyboard=True,
    )


def page2_reply_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton("🗂️ LEAK-OSINT"), KeyboardButton("🗳️ VOTER-INFO"), KeyboardButton("📄 MOBILE-RC")],
            [KeyboardButton("💸 UPI-INFO"), KeyboardButton("🔥 LPG-INFO"), KeyboardButton("🌐 PAK-INFO")],
            [KeyboardButton("🚦 CHALLAN"), KeyboardButton("📲 IMEI"), KeyboardButton("🍚 RATION")],
            [KeyboardButton("🔄 SWITCH-PAGE 1"), KeyboardButton("🏠 MAIN MENU")],
        ],
        resize_keyboard=True,
    )


def osint_menu_card_text() -> str:
    return (
        "╭──────〔 🛠️ OSINT-MENU 〕──────╮\n"
        "🌐 PUBLIC / SAFE OSINT TOOLS\n"
        "👇 CHOOSE A TOOL BELOW\n"
        "──────────────────────────────────\n"
        "📄 PAGE 1\n"
        "TELEGRAM | NUMBER | AADHAR-FAM\n"
        "AADHAR-INFO | VEHICLE-NUM | VEHICLE-INFO\n"
        "IP-INFO | PIN-CODE | IFSC\n\n"
        "📄 PAGE 2\n"
        "LEAK-OSINT | VOTER-INFO | MOBILE-RC\n"
        "UPI-INFO | LPG-INFO | PAK-INFO\n"
        "CHALLAN | IMEI | RATION\n"
        "╰──────────────────────────────────╯"
    )


async def schedule_auto_delete(context: ContextTypes.DEFAULT_TYPE, chat_id: int, message_id: int, delay: int = AUTO_DELETE_SECONDS):
    await asyncio.sleep(delay)
    try:
        await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
    except Exception:
        pass


# ==========================================
# 5. SAFE LOOKUP HELPERS (TG / IP / PIN / IFSC)
# ==========================================
def estimate_tg_age(uid: int) -> str:
    if uid <= 0:
        return "Non-user / Channel / Group Entity"
    if uid < 100_000_000:
        return "Approx. 2013 – 2016 (Early IDs)"
    if uid < 500_000_000:
        return "Approx. 2016 – 2019"
    if uid < 1_500_000_000:
        return "Approx. 2019 – 2021"
    if uid < 5_500_000_000:
        return "Approx. 2021 – 2023"
    if uid < 7_500_000_000:
        return "Approx. 2023 – 2025"
    return "Approx. 2025 – 2026+ (Recent IDs)"


def record_observed_profile(uid: int, full_name: str, username: str | None) -> dict:
    key = str(uid)
    hist = db.setdefault("observed_profiles", {}).setdefault(
        key, {"names": [], "usernames": [], "last_seen": None}
    )
    hist["last_seen"] = datetime.now().strftime("%d %b %Y, %I:%M %p")

    if full_name and full_name not in hist["names"]:
        hist["names"].append(full_name)

    if username:
        clean_u = username if username.startswith("@") else f"@{username}"
        if clean_u not in hist["usernames"]:
            hist["usernames"].append(clean_u)

    save_db(db)
    return hist


async def build_tg_report(update: Update, context: ContextTypes.DEFAULT_TYPE, query_text: str) -> str:
    fetched_time = datetime.now().strftime("%H:%M:%S")
    msg = update.effective_message

    target_id = None
    name_val = "Unknown"
    uname_val = "None"
    bot_flag = "No"
    age_est = "Unknown"
    names_hist_str = "Not recorded yet"
    unames_hist_str = "Not recorded yet"

    try:
        target_chat = None
        if msg and msg.forward_origin:
            origin = msg.forward_origin
            if getattr(origin, "sender_user", None):
                u = origin.sender_user
                target_id = u.id
                name_val = f"{u.first_name or ''} {u.last_name or ''}".strip() or "User"
                uname_val = f"@{u.username}" if u.username else "None"
                bot_flag = "Yes" if u.is_bot else "No"
            elif getattr(origin, "sender_user_name", None):
                name_val = origin.sender_user_name
            elif getattr(origin, "chat", None):
                target_chat = origin.chat
        elif query_text:
            cleaned = query_text.strip()
            target_arg = int(cleaned) if cleaned.lstrip("-").isdigit() else (cleaned if cleaned.startswith("@") else f"@{cleaned}")
            target_chat = await context.bot.get_chat(target_arg)

        if target_chat is not None:
            target_id = target_chat.id
            if target_chat.type == "private":
                name_val = f"{target_chat.first_name or ''} {target_chat.last_name or ''}".strip() or "User"
                bot_flag = "Yes" if getattr(target_chat, "is_bot", False) else "No"
            else:
                name_val = target_chat.title or "Chat / Channel"
            uname_val = f"@{target_chat.username}" if target_chat.username else "None"

        if isinstance(target_id, int):
            age_est = estimate_tg_age(target_id)
            hist = record_observed_profile(target_id, name_val, None if uname_val == "None" else uname_val)
            if hist["names"]:
                names_hist_str = " → ".join(hist["names"][-5:])
            if hist["usernames"]:
                unames_hist_str = " → ".join(hist["usernames"][-5:])
    except Exception as exc:
        name_val = f"Lookup Note: {exc}"

    return (
        "╭──────〔 🆔 TELEGRAM PROFILE REPORT 〕──────╮\n"
        f"🎯 TARGET ID › {target_id if target_id is not None else 'Hidden / Unknown'}\n"
        f"🕒 FETCHED › {fetched_time}\n"
        "──────────────────────────────────────\n"
        f"👤 CURRENT NAME : {name_val}\n"
        f"🔗 CURRENT USERNAME : {uname_val}\n"
        f"🤖 IS BOT : {bot_flag}\n"
        f"📅 EST. ACCOUNT AGE : {age_est}\n"
        f"📝 SEEN NAMES : {names_hist_str}\n"
        f"🏷️ SEEN USERNAMES : {unames_hist_str}\n"
        "╰──────────────────────────────────────╯\n"
        "Result Auto-Delete in 3 Minutes"
    )


def fetch_json_sync(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=8) as resp:
        return json.loads(resp.read().decode("utf-8"))


async def build_ip_report(ip_str: str) -> str:
    ip_clean = ip_str.strip()
    data = await asyncio.to_thread(fetch_json_sync, f"http://ip-api.com/json/{ip_clean}")
    if data.get("status") != "success":
        return f"❌ IP Lookup failed: {data.get('message', 'Invalid IP')}"
    return (
        "╭──────〔 🌐 PUBLIC IP REPORT 〕──────╮\n"
        f"🔹 IP : {data.get('query', ip_clean)}\n"
        f"🌍 Country : {data.get('country', 'N/A')} ({data.get('countryCode', '')})\n"
        f"🏙️ Region / City : {data.get('regionName', 'N/A')} / {data.get('city', 'N/A')}\n"
        f"🏢 ISP : {data.get('isp', 'N/A')}\n"
        f"📡 ASN / Org : {data.get('as', 'N/A')}\n"
        "╰────────────────────────────────────╯\n"
        "Result Auto-Delete in 3 Minutes"
    )


async def build_pincode_report(pin_str: str) -> str:
    pin_clean = pin_str.strip()
    if not pin_clean.isdigit() or len(pin_clean) != 6:
        return "❌ Valid 6-digit Indian PIN code bhejo (e.g. `452001`)."
    res = await asyncio.to_thread(fetch_json_sync, f"https://api.postalpincode.in/pincode/{pin_clean}")
    if not res or res[0].get("Status") != "Success" or not res[0].get("PostOffice"):
        return f"❌ PIN code `{pin_clean}` ke liye data nahi mila."
    offices = res[0]["PostOffice"]
    first = offices[0]
    sample_names = ", ".join(o.get("Name", "") for o in offices[:4])
    return (
        "╭──────〔 📮 PIN CODE REPORT 〕──────╮\n"
        f"🔢 PIN : {pin_clean}\n"
        f"🏛️ District : {first.get('District', 'N/A')}\n"
        f"🗺️ State : {first.get('State', 'N/A')}\n"
        f"📮 Sample Post Offices : {sample_names}\n"
        "╰──────────────────────────────────╯\n"
        "Result Auto-Delete in 3 Minutes"
    )


async def build_ifsc_report(ifsc_str: str) -> str:
    code = ifsc_str.strip().upper()
    if len(code) != 11:
        return "❌ Valid 11-character IFSC code bhejo (e.g. `SBIN0000456`)."
    try:
        data = await asyncio.to_thread(fetch_json_sync, f"https://ifsc.razorpay.com/{code}")
    except urllib.error.HTTPError:
        return f"❌ IFSC `{code}` nahi mila."
    return (
        "╭──────〔 🏦 IFSC BANK REPORT 〕──────╮\n"
        f"🏦 Bank : {data.get('BANK', 'N/A')}\n"
        f"🔑 IFSC : {data.get('IFSC', code)}\n"
        f"🏢 Branch : {data.get('BRANCH', 'N/A')}\n"
        f"📍 City / State : {data.get('CITY', 'N/A')} / {data.get('STATE', 'N/A')}\n"
        "╰──────────────────────────────────╯\n"
        "Result Auto-Delete in 3 Minutes"
    )


# ==========================================
# 6. FORCE-SUB & USER COMMANDS
# ==========================================
async def is_user_subscribed(user_id: int, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if not FORCE_SUB_CHAT or user_id == OWNER_ID:
        return True
    try:
        member = await context.bot.get_chat_member(chat_id=FORCE_SUB_CHAT, user_id=user_id)
        return member.status in ("member", "administrator", "creator", "owner")
    except TelegramError:
        return False


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    sender = update.effective_user
    if not sender:
        return

    referrer_id = None
    if context.args and context.args[0].startswith("ref_"):
        ref_num = context.args[0].replace("ref_", "", 1).strip()
        if ref_num.isdigit():
            referrer_id = int(ref_num)

    user_data, _ = ensure_user(sender.id, referrer_id=referrer_id)
    set_user_mode(sender.id, None)

    if not await is_user_subscribed(sender.id, context):
        await update.effective_message.reply_text(
            "⚠️ ACCESS LOCKED\n\nChannel join karo aur VERIFY NOW dabao.",
            reply_markup=force_sub_keyboard(),
        )
        return

    await update.effective_message.reply_text(
        "╭──────〔 ✅ ACCESS GRANTED 〕──────╮\n"
        f"👋 Welcome, {sender.first_name or 'User'}!\n"
        f"🆔 Your ID: {sender.id}\n"
        f"💳 Credits: {user_data['credits']} (Owner se credit milne par tools chalenge)\n"
        "╰──────────────────────────────────╯\n\n"
        "📌 MAIN MENU OPENED",
        reply_markup=main_reply_keyboard(),
    )


async def verify_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query:
        return
    user_id = query.from_user.id
    ensure_user(user_id)

    if await is_user_subscribed(user_id, context):
        await query.answer("Verified!")
        await query.edit_message_text("✅ ACCESS GRANTED — /start ya niche ke buttons use karo.")
    else:
        await query.answer("❌ Pehle channel join karo!", show_alert=True)


async def send_account_info(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user:
        return
    u, _ = ensure_user(user.id)
    await update.effective_message.reply_text(
        "╭──────〔 👤 MY-ACCOUNT-INFO 〕──────╮\n"
        f"🆔 User ID : {user.id}\n"
        f"👤 Name : {user.full_name}\n"
        f"🔗 Username : {'@' + user.username if user.username else 'None'}\n"
        f"💳 Credits : {u.get('credits', 0)}\n"
        f"👥 Referrals : {u.get('referrals', 0)}\n"
        f"📅 Joined : {u.get('joined_at', 'N/A')}\n"
        "╰───────────────────────────────────╯"
    )


async def send_referral_info(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user:
        return
    me = await context.bot.get_me()
    u, _ = ensure_user(user.id)
    await update.effective_message.reply_text(
        "🎁 REFER & EARN\n"
        f"Your Link: https://t.me/{me.username}?start=ref_{user.id}\n"
        f"Total Referrals: {u.get('referrals', 0)}\n"
        "Note: Credits sirf Owner (/addcredit) ya valid Coupon se milte hain."
    )


async def send_buy_credit_info(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user:
        return
    u, _ = ensure_user(user.id)
    await update.effective_message.reply_text(
        "💳 CREDITS LOCKED / BUY CREDIT\n"
        f"🆔 Your ID: {user.id}\n"
        f"💳 Current Credits: {u.get('credits', 0)}\n\n"
        "Bot use karne ke liye pehle Owner se credits lo.\n"
        "Apna User ID bhej kar Owner se credit add karwao."
    )


async def credits_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user:
        return
    if not await is_user_subscribed(user.id, context):
        await update.effective_message.reply_text("⚠️ Pehle channel join karke VERIFY NOW karo.", reply_markup=force_sub_keyboard())
        return
    u, _ = ensure_user(user.id)
    await update.effective_message.reply_text(
        f"💳 Your Credits: {u.get('credits', 0)}\n"
        f"🔍 Cost per Lookup: {LOOKUP_COST} credit\n"
        "Owner jab credit dega tabhi tools kaam karenge."
    )


async def referral_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user:
        return
    if not await is_user_subscribed(update.effective_user.id, context):
        await update.effective_message.reply_text("⚠️ Pehle channel join karke VERIFY NOW karo.", reply_markup=force_sub_keyboard())
        return
    await send_referral_info(update, context)


async def daily_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user:
        return
    if not await is_user_subscribed(user.id, context):
        await update.effective_message.reply_text("⚠️ Pehle channel join karke VERIFY NOW karo.", reply_markup=force_sub_keyboard())
        return
    u, _ = ensure_user(user.id)
    await update.effective_message.reply_text(
        f"💳 Current Credits: {u.get('credits', 0)}\n"
        "Auto free daily credit band hai — use karne ke liye Owner se credit lo."
    )


async def redeem_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user:
        return
    if not await is_user_subscribed(user.id, context):
        await update.effective_message.reply_text("⚠️ Pehle channel join karke VERIFY NOW karo.", reply_markup=force_sub_keyboard())
        return
    if not context.args:
        set_user_mode(user.id, "coupon")
        await update.effective_message.reply_text("🎟️ Apna COUPON code bhejo:")
        return

    code = context.args[0].strip().upper()
    u, _ = ensure_user(user.id)
    coupon = db.setdefault("coupons", {}).get(code)
    if not coupon:
        await update.effective_message.reply_text("❌ Invalid coupon code.")
        return
    if code in u.get("claimed_coupons", []):
        await update.effective_message.reply_text("⚠️ Ye coupon pehle hi claim ho chuka hai.")
        return
    if coupon.get("used", 0) >= coupon.get("max_uses", 1):
        await update.effective_message.reply_text("❌ Coupon limit khatam ho gayi hai.")
        return

    reward = int(coupon.get("credits", 0))
    u["credits"] = u.get("credits", 0) + reward
    u.setdefault("claimed_coupons", []).append(code)
    coupon["used"] = coupon.get("used", 0) + 1
    save_db(db)
    await update.effective_message.reply_text(f"✅ Redeemed +{reward} credits! Balance: {u['credits']}")


async def ping_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    t0 = time.perf_counter()
    m = await update.effective_message.reply_text("🏓 Pinging...")
    ms = (time.perf_counter() - t0) * 1000
    await m.edit_text(f"🏓 Pong: {ms:.1f} ms")


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "📖 Available Commands\n"
        "• /start — Start & main menu\n"
        "• /tginfo <id/@username> — Telegram profile report\n"
        "• /credits — Check credit balance\n"
        "• /referral — Get invite link\n"
        "• /daily — Check credit status\n"
        "• /redeem <code> — Redeem coupon\n"
        "• /ping — Bot latency\n"
        "• /help — Show commands\n\n"
        "Owner Commands:\n"
        "• /addcredit <user_id> <amount>\n"
        "• /addcoupon <CODE> <credits> <max_uses>\n"
        "• /send <chat_id/@username> <message> (or reply /send <message>)\n"
        "• /broadcast <message>\n"
        "• /stats"
    )


# ==========================================
# 7. TOOL EXECUTION & TEXT ROUTER
# ==========================================
async def run_paid_tool(update: Update, context: ContextTypes.DEFAULT_TYPE, tool_type: str, query_text: str):
    user = update.effective_user
    if not user:
        return
    if not await is_user_subscribed(user.id, context):
        await update.effective_message.reply_text("⚠️ Pehle channel join karke VERIFY NOW karo.", reply_markup=force_sub_keyboard())
        return

    u, _ = ensure_user(user.id)
    if user.id != OWNER_ID and u.get("credits", 0) < LOOKUP_COST:
        set_user_mode(user.id, None)
        await update.effective_message.reply_text(
            "🔒 **0 CREDITS — ACCESS LOCKED**\n\n"
            f"🆔 Your ID: `{user.id}`\n"
            f"💳 Available Credits: `{u.get('credits', 0)}` (Needed: `{LOOKUP_COST}`)\n\n"
            "Jab Owner tumhe credits dega tab hi tum bot ke tools use kar paoge."
        )
        return

    if tool_type == "tg":
        report = await build_tg_report(update, context, query_text)
    elif tool_type == "ip":
        report = await build_ip_report(query_text)
    elif tool_type == "pin":
        report = await build_pincode_report(query_text)
    elif tool_type == "ifsc":
        report = await build_ifsc_report(query_text)
    else:
        report = "❌ Unknown tool."

    if user.id != OWNER_ID:
        u["credits"] = max(0, u.get("credits", 0) - LOOKUP_COST)
        save_db(db)

    set_user_mode(user.id, None)
    sent = await update.effective_message.reply_text(report)
    asyncio.create_task(schedule_auto_delete(context, sent.chat_id, sent.message_id, AUTO_DELETE_SECONDS))


async def tginfo_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = " ".join(context.args).strip() if context.args else ""
    msg = update.effective_message
    if not q and not (msg and msg.forward_origin):
        await msg.reply_text("Usage: /tginfo <@username or user_id> ya kisi ka message forward karo.")
        return
    await run_paid_tool(update, context, "tg", q)


async def text_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    user = update.effective_user
    if not msg or not user or msg.chat.type != "private":
        return

    if not await is_user_subscribed(user.id, context):
        await msg.reply_text("⚠️ Channel join karo aur VERIFY NOW dabao.", reply_markup=force_sub_keyboard())
        return

    text = (msg.text or "").strip()
    u, _ = ensure_user(user.id)

    # Inactive / Placeholder buttons (UI present, no lookup action, 0 credit deducted)
    if text in UNAVAILABLE_BUTTONS:
        set_user_mode(user.id, None)
        label = text.split(maxsplit=1)[-1]
        await msg.reply_text(
            f"⚠️ {label} tool abhi available nahi hai (Under Maintenance).\n"
            "Koi credit deduct nahi hua hai."
        )
        return

    # Navigation & menu switching
    if text == "📂 OPEN-OSINT-MENU":
        set_user_mode(user.id, None)
        await msg.reply_text(osint_menu_card_text(), reply_markup=page1_reply_keyboard())
        return
    if text == "🔄 SWITCH-PAGE 2":
        set_user_mode(user.id, None)
        await msg.reply_text("📄 Switched to PAGE 2", reply_markup=page2_reply_keyboard())
        return
    if text == "🔄 SWITCH-PAGE 1":
        set_user_mode(user.id, None)
        await msg.reply_text("📄 Switched to PAGE 1", reply_markup=page1_reply_keyboard())
        return
    if text == "🏠 MAIN MENU":
        set_user_mode(user.id, None)
        await msg.reply_text("🏠 MAIN MENU OPENED", reply_markup=main_reply_keyboard())
        return

    # Paid/Credit-gated tools
    if text in ("🔍 TELEGRAM", "👤 SELECT USER"):
        if user.id != OWNER_ID and u.get("credits", 0) < LOOKUP_COST:
            await send_buy_credit_info(update, context)
            return
        set_user_mode(user.id, "tg")
        await msg.reply_text("🔍 Target @username, User ID bhejo, ya user ka message forward karo.")
        return
    if text == "🌐 IP-INFO":
        if user.id != OWNER_ID and u.get("credits", 0) < LOOKUP_COST:
            await send_buy_credit_info(update, context)
            return
        set_user_mode(user.id, "ip")
        await msg.reply_text("🌐 Public IP address bhejo (e.g. `8.8.8.8`).")
        return
    if text == "📮 PIN-CODE":
        if user.id != OWNER_ID and u.get("credits", 0) < LOOKUP_COST:
            await send_buy_credit_info(update, context)
            return
        set_user_mode(user.id, "pin")
        await msg.reply_text("📮 6-digit PIN code bhejo (e.g. `452001`).")
        return
    if text == "🏦 IFSC":
        if user.id != OWNER_ID and u.get("credits", 0) < LOOKUP_COST:
            await send_buy_credit_info(update, context)
            return
        set_user_mode(user.id, "ifsc")
        await msg.reply_text("🏦 11-digit IFSC code bhejo (e.g. `SBIN0000456`).")
        return

    if text == "🎟️ COUPON":
        set_user_mode(user.id, "coupon")
        await msg.reply_text("🎟️ Coupon code bhejo:")
        return
    if text == "🎁 REFER & EARN":
        await send_referral_info(update, context)
        return
    if text == "💳 BUY CREDIT":
        await send_buy_credit_info(update, context)
        return
    if text == "👤 MY-ACCOUNT-INFO":
        await send_account_info(update, context)
        return

    # Pending input handling
    mode = u.get("pending_mode")
    if mode == "coupon":
        set_user_mode(user.id, None)
        context.args = [text]
        await redeem_cmd(update, context)
        return
    if mode in ("tg", "ip", "pin", "ifsc"):
        await run_paid_tool(update, context, mode, text)
        return

    # Direct forwarded message / @username / numeric ID
    if msg.forward_origin or (text.startswith("@") and len(text) > 1) or text.lstrip("-").isdigit():
        await run_paid_tool(update, context, "tg", text)


# ==========================================
# 8. OWNER COMMANDS
# ==========================================
async def addcredit_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    if len(context.args) < 2 or not context.args[0].lstrip("-").isdigit() or not context.args[1].lstrip("-").isdigit():
        await update.effective_message.reply_text("Usage: /addcredit <user_id> <amount>")
        return
    uid, amt = int(context.args[0]), int(context.args[1])
    u, _ = ensure_user(uid)
    u["credits"] = u.get("credits", 0) + amt
    save_db(db)
    await update.effective_message.reply_text(f"✅ Added {amt} credits to {uid}. Balance: {u['credits']}")


async def addcoupon_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    if len(context.args) < 3 or not context.args[1].isdigit() or not context.args[2].isdigit():
        await update.effective_message.reply_text("Usage: /addcoupon <CODE> <credits> <max_uses>")
        return
    code, c_val, max_u = context.args[0].upper(), int(context.args[1]), int(context.args[2])
    db.setdefault("coupons", {})[code] = {"credits": c_val, "max_uses": max_u, "used": 0}
    save_db(db)
    await update.effective_message.reply_text(f"✅ Coupon {code} created (+{c_val} credits, max {max_u}).")


async def send_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    msg = update.effective_message
    if msg.reply_to_message and msg.reply_to_message.from_user and context.args:
        target_chat = msg.reply_to_message.from_user.id
        text_to_send = " ".join(context.args)
    else:
        if len(context.args) < 2:
            await msg.reply_text("Usage: /send <chat_id/@username> <message>")
            return
        t_raw = context.args[0].strip()
        target_chat = int(t_raw) if t_raw.lstrip("-").isdigit() else (t_raw if t_raw.startswith("@") else f"@{t_raw}")
        text_to_send = " ".join(context.args[1:])
    try:
        sent = await context.bot.send_message(chat_id=target_chat, text=text_to_send)
        await msg.reply_text(f"✅ Sent to {sent.chat_id}")
    except Exception as e:
        await msg.reply_text(f"❌ Failed: {e}")


async def broadcast_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    if not context.args:
        await update.effective_message.reply_text("Usage: /broadcast <message>")
        return
    msg_text = " ".join(context.args)
    uids = list(db.get("users", {}).keys())
    sent = failed = 0
    st = await update.effective_message.reply_text(f"📣 Broadcasting to {len(uids)} users...")
    for u_str in uids:
        try:
            await context.bot.send_message(chat_id=int(u_str), text=msg_text)
            sent += 1
            await asyncio.sleep(0.05)
        except Exception:
            failed += 1
    await st.edit_text(f"✅ Broadcast done. Sent: {sent} | Failed: {failed}")


async def stats_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    await update.effective_message.reply_text(
        f"📊 Users: {len(db.get('users', {}))} | Coupons: {len(db.get('coupons', {}))} | Profiles: {len(db.get('observed_profiles', {}))}"
    )


# ==========================================
# 9. STARTUP (PYTHON 3.14 EVENT LOOP SAFE)
# ==========================================
def main():
    start_health_server()
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    app = ApplicationBuilder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("ping", ping_cmd))
    app.add_handler(CommandHandler("credits", credits_cmd))
    app.add_handler(CommandHandler("referral", referral_cmd))
    app.add_handler(CommandHandler("daily", daily_cmd))
    app.add_handler(CommandHandler("redeem", redeem_cmd))
    app.add_handler(CommandHandler("tginfo", tginfo_cmd))

    app.add_handler(CommandHandler("addcredit", addcredit_cmd))
    app.add_handler(CommandHandler("addcoupon", addcoupon_cmd))
    app.add_handler(CommandHandler("send", send_cmd))
    app.add_handler(CommandHandler("broadcast", broadcast_cmd))
    app.add_handler(CommandHandler("stats", stats_cmd))

    app.add_handler(CallbackQueryHandler(verify_callback, pattern="^verify_sub$"))
    app.add_handler(MessageHandler((filters.TEXT | filters.FORWARDED) & ~filters.COMMAND, text_router))

    print("Starting AURAA Multi-Page Bot...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
