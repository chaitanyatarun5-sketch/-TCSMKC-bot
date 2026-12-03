import asyncio
import io
import json
import os
import socket
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

import phonenumbers
import qrcode
from phonenumbers import carrier, geocoder, timezone as pn_timezone
from telegram import (
    ChatPermissions,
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
DEFAULT_GC_ID = os.environ.get("DEFAULT_GC_ID", "").strip()

SUDO_LOCK_MESSAGE = (
    "ᴏʏᴇ ʙᴋʟ ᴛᴇʀᴇ ʙᴀᴀᴩ ᴋᴀ ʙᴏᴛ ɴᴀʜɪ ʜ ᴊᴀᴀ @ADARSHUU17 ᴋᴏ ʙᴀᴀᴩ ʙᴏʟ ᴋᴇ ᴀᴀ ᴡᴏ ᴅᴇɴɢᴇ ᴛᴇʀᴋᴏ ꜱᴜᴅᴏ"
)


def normalize_chat_ref(raw: str) -> str:
    cleaned = raw.strip()
    if not cleaned:
        return ""
    if "t.me/" in cleaned:
        cleaned = cleaned.split("t.me/", 1)[-1].strip("/")
    if cleaned.startswith("+"):
        return ""
    if not cleaned.startswith("@") and not cleaned.lstrip("-").isdigit():
        return f"@{cleaned}"
    return cleaned


def parse_force_sub_channels() -> list[tuple[str, str]]:
    raw_multi = os.environ.get("FORCE_SUB_CHANNELS", "").strip()
    raw_urls = os.environ.get("FORCE_SUB_URLS", "").strip()

    if raw_multi:
        raw_parts = [p.strip() for p in raw_multi.split(",") if p.strip()]
        urls = [u.strip() for u in raw_urls.split(",") if u.strip()]
    else:
        single_chat = os.environ.get("FORCE_SUB_CHANNEL", "").strip()
        single_url = os.environ.get("FORCE_SUB_URL", "").strip()
        raw_parts = [single_chat] if single_chat else []
        urls = [single_url] if single_url else []

    items: list[tuple[str, str]] = []
    for idx, part in enumerate(raw_parts[:3], start=1):
        chat_ref = normalize_chat_ref(part)
        if idx - 1 < len(urls) and urls[idx - 1]:
            url = urls[idx - 1]
        elif part.startswith("http"):
            url = part
        elif chat_ref.startswith("@"):
            url = f"https://t.me/{chat_ref.lstrip('@')}"
        else:
            url = "https://t.me/"
        items.append((chat_ref, url))
    return items


FORCE_SUB_ITEMS = parse_force_sub_channels()

DB_FILE = os.environ.get("DB_FILE", "auraa_bot_db.json")
DEFAULT_CREDITS = int(os.environ.get("DEFAULT_CREDITS", "0"))
REFERRAL_BONUS = int(os.environ.get("REFERRAL_BONUS", "0"))
DAILY_BONUS = int(os.environ.get("DAILY_BONUS", "0"))
LOOKUP_COST = int(os.environ.get("LOOKUP_COST", "1"))
AUTO_DELETE_SECONDS = 180
START_TS = time.time()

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
        "sudo_users": [],
        "coupons": {},
        "observed_profiles": {},
        "saved_gcs": {},
        "gc_logs": {},
        "gc_filters": {},
        "owner_state": {
            "active_gc": None,
            "last_gc": None,
            "live_mirror": True,
        },
    }
    if not os.path.exists(DB_FILE):
        return default_data
    try:
        with open(DB_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        for k, v in default_data.items():
            if k not in data:
                data[k] = v
        data.setdefault("sudo_users", [])
        data.setdefault("gc_filters", {})
        data.setdefault("owner_state", {"active_gc": None, "last_gc": None, "live_mirror": True})
        data["owner_state"].setdefault("last_gc", None)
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


def has_sudo(user_id: int) -> bool:
    if user_id == OWNER_ID:
        return True
    sudo_list = [int(x) for x in db.get("sudo_users", []) if str(x).lstrip("-").isdigit()]
    return user_id in sudo_list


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


def resolve_gc_target(raw_target: str) -> tuple[int | str | None, str]:
    cleaned = raw_target.strip()
    saved_gcs = db.setdefault("saved_gcs", {})

    for cid_str, info in saved_gcs.items():
        alias = (info.get("name") or "").strip().lower()
        if alias and alias == cleaned.lower():
            return int(cid_str), info.get("name") or cid_str

    if cleaned.lstrip("-").isdigit():
        cid = int(cleaned)
        label = saved_gcs.get(str(cid), {}).get("name") or str(cid)
        return cid, label

    if cleaned.startswith("@") and len(cleaned) > 1:
        return cleaned, cleaned

    return None, cleaned


def get_target_gc() -> tuple[int | str | None, str]:
    state = db.setdefault("owner_state", {})
    saved_gcs = db.setdefault("saved_gcs", {})

    for candidate in (state.get("active_gc"), state.get("last_gc")):
        if candidate is not None:
            label = saved_gcs.get(str(candidate), {}).get("name") or str(candidate)
            return int(candidate) if str(candidate).lstrip("-").isdigit() else candidate, label

    if DEFAULT_GC_ID:
        return resolve_gc_target(DEFAULT_GC_ID)

    if len(saved_gcs) >= 1:
        last_cid = list(saved_gcs.keys())[-1]
        label = saved_gcs[last_cid].get("name") or last_cid
        return int(last_cid), label

    return None, ""


def append_gc_log(chat_id: int, chat_title: str, sender_name: str, sender_id: int | None, text_content: str):
    cid_str = str(chat_id)
    logs = db.setdefault("gc_logs", {}).setdefault(cid_str, [])
    logs.append({
        "time": datetime.now().strftime("%H:%M:%S"),
        "chat_title": chat_title,
        "sender_name": sender_name,
        "sender_id": sender_id,
        "text": text_content,
    })
    if len(logs) > 30:
        db["gc_logs"][cid_str] = logs[-30:]
    save_db(db)


def format_uptime(seconds: float) -> str:
    sec = int(max(0, seconds))
    hrs = sec // 3600
    mins = (sec % 3600) // 60
    rem_s = sec % 60
    return f"{hrs}h {mins}m {rem_s}s"


# ==========================================
# 4. KEYBOARDS & MENUS (MAIN + PAGE 1 & 2)
# ==========================================
ALL_MENU_BUTTONS = {
    "🔍 TELEGRAM",
    "📱 NUMBER",
    "👤 SELECT USER",
    "📂 OPEN-OSINT-MENU",
    "🎟️ COUPON",
    "🎁 REFER & EARN",
    "💳 BUY CREDIT",
    "👤 MY-ACCOUNT-INFO",
    "🆔 MY ID",
    "⚡ QUICK TOOLS",
    "👨‍👩‍👧 AADHAR-FAM",
    "🪪 AADHAR-INFO",
    "🚗 VEHICLE-NUM",
    "🚘 VEHICLE-INFO",
    "🌐 IP-INFO",
    "📮 PIN-CODE",
    "🏦 IFSC",
    "🔄 SWITCH-PAGE 2",
    "🔄 SWITCH-PAGE 1",
    "🏠 MAIN MENU",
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

UNAVAILABLE_BUTTONS = {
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
    rows: list[list[InlineKeyboardButton]] = []
    for idx, (chat_ref, url) in enumerate(FORCE_SUB_ITEMS, start=1):
        label_name = chat_ref if chat_ref.startswith("@") else f"CHANNEL {idx}"
        rows.append([InlineKeyboardButton(f"📢 JOIN {label_name}", url=url)])
    rows.append([InlineKeyboardButton("✅ VERIFY NOW", callback_data="verify_sub")])
    return InlineKeyboardMarkup(rows)


def main_reply_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton("🔍 TELEGRAM"), KeyboardButton("📱 NUMBER"), KeyboardButton("👤 SELECT USER")],
            [KeyboardButton("📂 OPEN-OSINT-MENU")],
            [KeyboardButton("🎟️ COUPON"), KeyboardButton("🎁 REFER & EARN"), KeyboardButton("💳 BUY CREDIT")],
            [KeyboardButton("👤 MY-ACCOUNT-INFO")],
            [KeyboardButton("🆔 MY ID"), KeyboardButton("⚡ QUICK TOOLS")],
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
# 5. SAFE LOOKUP HELPERS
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
            cleaned = query_text.strip().replace("https://t.me/", "").replace("http://t.me/", "").replace("t.me/", "")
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
                names_hist_str = " -> ".join(hist["names"][-5:])
            if hist["usernames"]:
                unames_hist_str = " -> ".join(hist["usernames"][-5:])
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


def build_number_report(raw_num: str) -> str:
    cleaned = "".join(ch for ch in raw_num.strip() if ch.isdigit() or ch == "+")
    if not cleaned:
        return "❌ Valid phone number bhejo (e.g. +919876543210 ya 9876543210)."

    if not cleaned.startswith("+") and len(cleaned) == 10 and cleaned[0] in "6789":
        parse_input = f"+91{cleaned}"
    elif not cleaned.startswith("+"):
        parse_input = f"+{cleaned}"
    else:
        parse_input = cleaned

    try:
        parsed = phonenumbers.parse(parse_input, None)
    except Exception:
        return "❌ Number parse nahi ho saka. Country code ke saath try karo (e.g. +919876543210)."

    valid_flag = "Yes" if phonenumbers.is_valid_number(parsed) else "Possible / Unverified"
    region_name = geocoder.description_for_number(parsed, "en") or "Region/Country Level Only"
    carrier_name = carrier.name_for_number(parsed, "en") or "Series/Operator Unlisted"
    tz_list = pn_timezone.time_zones_for_number(parsed)
    tz_str = ", ".join(tz_list) if tz_list else "N/A"
    intl_fmt = phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.INTERNATIONAL)

    return (
        "╭──────〔 📱 NUMBER SERIES REPORT 〕──────╮\n"
        f"📞 NUMBER : {intl_fmt}\n"
        f"🌍 REGION / COUNTRY : {region_name}\n"
        f"📡 SERIES / CARRIER : {carrier_name}\n"
        f"🕒 TIMEZONE(S) : {tz_str}\n"
        f"✅ FORMAT STATUS : {valid_flag}\n"
        "──────────────────────────────────────\n"
        "Note: Private phone numbers public bot API\n"
        "se directly available nahi hote.\n"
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
        return "❌ Valid 6-digit Indian PIN code bhejo (e.g. 452001)."
    res = await asyncio.to_thread(fetch_json_sync, f"https://api.postalpincode.in/pincode/{pin_clean}")
    if not res or res[0].get("Status") != "Success" or not res[0].get("PostOffice"):
        return f"❌ PIN code {pin_clean} ke liye data nahi mila."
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
        return "❌ Valid 11-character IFSC code bhejo (e.g. SBIN0000456)."
    try:
        data = await asyncio.to_thread(fetch_json_sync, f"https://ifsc.razorpay.com/{code}")
    except urllib.error.HTTPError:
        return f"❌ IFSC {code} nahi mila."
    return (
        "╭──────〔 🏦 IFSC BANK REPORT 〕──────╮\n"
        f"🏦 Bank : {data.get('BANK', 'N/A')}\n"
        f"🔑 IFSC : {data.get('IFSC', code)}\n"
        f"🏢 Branch : {data.get('BRANCH', 'N/A')}\n"
        f"📍 City / State : {data.get('CITY', 'N/A')} / {data.get('STATE', 'N/A')}\n"
        "╰──────────────────────────────────╯\n"
        "Result Auto-Delete in 3 Minutes"
    )


async def build_whois_report(domain_raw: str) -> str:
    domain = domain_raw.strip().lower().replace("https://", "").replace("http://", "").split("/")[0]
    if not domain or "." not in domain:
        return "❌ Valid domain bhejo (e.g. example.com)."
    try:
        resolved_ip = await asyncio.to_thread(socket.gethostbyname, domain)
    except Exception:
        resolved_ip = "Not resolved"
    return (
        "╭──────〔 🌍 DOMAIN / DNS REPORT 〕──────╮\n"
        f"🔗 DOMAIN : {domain}\n"
        f"🔹 RESOLVED IP : {resolved_ip}\n"
        "╰──────────────────────────────────────╯\n"
        "Result Auto-Delete in 3 Minutes"
    )


# ==========================================
# 6. FORCE-SUB & USER COMMANDS
# ==========================================
async def get_missing_channels(user_id: int, context: ContextTypes.DEFAULT_TYPE) -> list[str]:
    if not FORCE_SUB_ITEMS or has_sudo(user_id):
        return []
    missing: list[str] = []
    for idx, (chat_ref, _) in enumerate(FORCE_SUB_ITEMS, start=1):
        label = chat_ref if chat_ref.startswith("@") else f"Channel {idx}"
        if not chat_ref:
            missing.append(label)
            continue
        try:
            chat_arg = int(chat_ref) if chat_ref.lstrip("-").isdigit() else chat_ref
            member = await context.bot.get_chat_member(chat_id=chat_arg, user_id=user_id)
            if member.status not in ("member", "administrator", "creator", "owner"):
                missing.append(label)
        except TelegramError:
            missing.append(label)
    return missing


async def is_user_subscribed(user_id: int, context: ContextTypes.DEFAULT_TYPE) -> bool:
    return len(await get_missing_channels(user_id, context)) == 0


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

    missing = await get_missing_channels(sender.id, context)
    if missing:
        count_txt = f"{len(FORCE_SUB_ITEMS)} Channels" if len(FORCE_SUB_ITEMS) > 1 else "Channel"
        await update.effective_message.reply_text(
            f"⚠️ ACCESS LOCKED\n\nBot use karne ke liye sabhi {count_txt} join karo aur VERIFY NOW dabao.",
            reply_markup=force_sub_keyboard(),
        )
        return

    await update.effective_message.reply_text(
        "╭──────〔 ✅ ACCESS GRANTED 〕──────╮\n"
        f"👋 Welcome, {sender.first_name or 'User'}!\n"
        f"🆔 Your ID: {sender.id}\n"
        f"💳 Credits: {user_data['credits']}\n"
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

    missing = await get_missing_channels(user_id, context)
    if not missing:
        await query.answer("Verified!")
        await query.edit_message_text("✅ ACCESS GRANTED — /start ya niche ke buttons use karo.")
    else:
        await query.answer(f"❌ Abhi join karna baaki hai: {', '.join(missing)}", show_alert=True)


async def id_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if not msg or not user:
        return

    target_user = user
    if msg.reply_to_message and msg.reply_to_message.from_user:
        target_user = msg.reply_to_message.from_user

    await msg.reply_text(
        f"🆔 Target User ID: {target_user.id}\n"
        f"👤 Name: {target_user.full_name}\n"
        f"💬 Current Chat ID: {chat.id if chat else 'N/A'}"
    )


async def status_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user:
        return
    u, _ = ensure_user(user.id)
    state = db.get("owner_state", {})
    await update.effective_message.reply_text(
        "╭──────〔 ⚡ BOT STATUS 〕──────╮\n"
        f"⏱️ Uptime : {format_uptime(time.time() - START_TS)}\n"
        f"💳 Your Credits : {u.get('credits', 0)}\n"
        f"🔄 Active Mode : {u.get('pending_mode') or 'None'}\n"
        f"🔔 GC Mirror : {'ON' if state.get('live_mirror', True) else 'OFF'}\n"
        f"💬 Active GC : {state.get('active_gc') or state.get('last_gc') or 'None'}\n"
        "╰──────────────────────────────╯"
    )


async def clearmode_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user:
        return
    set_user_mode(user.id, None)
    await update.effective_message.reply_text("🧹 Pending input mode cleared.", reply_markup=main_reply_keyboard())


async def seen_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user:
        return
    if not await is_user_subscribed(user.id, context):
        await update.effective_message.reply_text("⚠️ Pehle sabhi channels join karke VERIFY NOW karo.", reply_markup=force_sub_keyboard())
        return
    if not context.args:
        await update.effective_message.reply_text("Usage: /seen <user_id or @username>")
        return

    raw = context.args[0].strip()
    key = None
    if raw.lstrip("-").isdigit():
        key = str(int(raw))
    else:
        uname = raw.lower() if raw.startswith("@") else f"@{raw.lower()}"
        for uid_k, info in db.get("observed_profiles", {}).items():
            known_u = [x.lower() for x in info.get("usernames", [])]
            if uname in known_u:
                key = uid_k
                break

    if not key or key not in db.get("observed_profiles", {}):
        await update.effective_message.reply_text("❌ Is target ka koi saved observation record nahi mila.")
        return

    rec = db["observed_profiles"][key]
    names = " -> ".join(rec.get("names", [])) or "None"
    unames = " -> ".join(rec.get("usernames", [])) or "None"
    await update.effective_message.reply_text(
        f"🔎 Observed Record ({key})\n"
        f"🕒 Last Seen: {rec.get('last_seen', 'N/A')}\n"
        f"📝 Names: {names}\n"
        f"🏷️ Usernames: {unames}"
    )


async def uname_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.effective_message.reply_text("Usage: /uname <@username>")
        return
    raw = context.args[0].strip().replace("https://t.me/", "").replace("http://t.me/", "").replace("t.me/", "")
    target = raw if raw.startswith("@") else f"@{raw}"
    await run_paid_tool(update, context, "tg", target)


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
        await update.effective_message.reply_text("⚠️ Pehle sabhi channels join karke VERIFY NOW karo.", reply_markup=force_sub_keyboard())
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
        await update.effective_message.reply_text("⚠️ Pehle sabhi channels join karke VERIFY NOW karo.", reply_markup=force_sub_keyboard())
        return
    await send_referral_info(update, context)


async def daily_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user:
        return
    if not await is_user_subscribed(user.id, context):
        await update.effective_message.reply_text("⚠️ Pehle sabhi channels join karke VERIFY NOW karo.", reply_markup=force_sub_keyboard())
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
        await update.effective_message.reply_text("⚠️ Pehle sabhi channels join karke VERIFY NOW karo.", reply_markup=force_sub_keyboard())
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


async def qr_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user:
        return
    if not await is_user_subscribed(user.id, context):
        await update.effective_message.reply_text("⚠️ Pehle sabhi channels join karke VERIFY NOW karo.", reply_markup=force_sub_keyboard())
        return
    if not context.args:
        await update.effective_message.reply_text("Usage: /qr <text or link>")
        return
    payload = " ".join(context.args).strip()
    img = qrcode.make(payload)
    bio = io.BytesIO()
    img.save(bio, format="PNG")
    bio.seek(0)
    await update.effective_message.reply_photo(photo=bio, caption=f"🔳 QR Code generated for:\n{payload[:200]}")


async def whois_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.effective_message.reply_text("Usage: /whois <domain>")
        return
    await run_paid_tool(update, context, "whois", " ".join(context.args))


async def numinfo_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.effective_message.reply_text("Usage: /numinfo <number>")
        return
    await run_paid_tool(update, context, "num", " ".join(context.args))


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "📖 Available Commands\n"
        "• /start — Start & main menu\n"
        "• /id — Apna ya reply kiye user ka ID\n"
        "• /status — Bot & credit status\n"
        "• /clearmode — Pending mode reset\n"
        "• /seen <id/@username> — Saved profile observation\n"
        "• /uname <@username> — Username profile/ID lookup\n"
        "• /tginfo <id/@username> — Telegram profile report\n"
        "• /numinfo <number> — Number region/series/timezone info\n"
        "• /whois <domain> — Domain DNS/IP info\n"
        "• /qr <text/url> — Generate QR code image\n"
        "• /credits — Check credit balance\n"
        "• /referral — Get invite link\n"
        "• /daily — Check credit status\n"
        "• /redeem <code> — Redeem coupon\n"
        "• /ping — Bot latency\n"
        "• /help — Show commands\n\n"
        "GC Filter Commands:\n"
        "• /filter <keyword> <reply> — GC mein keyword filter set karna\n"
        "• /delfilter <keyword> — GC se filter hatana\n"
        "• /filters — GC ke sabhi filters dekhna\n\n"
        "Owner & GC Commands:\n"
        "• /addsudo <user_id>, /delsudo <user_id>, /sudos\n"
        "• /bak <message> — GC mein bot ke zariye message bhejna\n"
        "• /gctarget <gc_id_or_name> — Target GC set karna\n"
        "• /gcannounce <message> — GC mein announcement bhejna\n"
        "• /gclock & /gcunlock — GC lock / unlock\n"
        "• /gclast [count] — Active/last GC ki recent chat\n"
        "• /userinfo <user_id> — Kisi user ki poori details\n"
        "• /gcid, /addgc, /delgc, /gcs, /gclog\n"
        "• /gcchat, /gcstop, /gcmirror, /gcoff, /gcon\n"
        "• /gcsend, /gcall\n"
        "• /addcredit, /removecredit, /resetcredit, /users\n"
        "• /addcoupon, /delcoupon, /backup, /send, /broadcast, /stats"
    )


# ==========================================
# 7. GC FILTER COMMANDS & TRIGGER HELPER
# ==========================================
def parse_filter_args(raw_text: str) -> tuple[str, str]:
    body = raw_text.strip()
    if "|" in body:
        left, right = body.split("|", 1)
        return left.strip().lower(), right.strip()
    parts = body.split(maxsplit=1)
    if len(parts) < 2:
        return "", ""
    return parts[0].strip().lower(), parts[1].strip()


async def filter_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if not msg or not chat or not user:
        return

    if chat.type not in ("group", "supergroup"):
        await msg.reply_text("⚠️ Ye command GC ke andar chalao: `/filter <keyword> <reply>`")
        return

    if not has_sudo(user.id):
        await msg.reply_text(SUDO_LOCK_MESSAGE)
        return

    full_args_text = " ".join(context.args).strip() if context.args else ""
    keyword, reply_text = parse_filter_args(full_args_text)
    if not keyword or not reply_text:
        await msg.reply_text("Usage: `/filter <keyword> <message>` ya `/filter <keyword> | <message>`")
        return

    cid_str = str(chat.id)
    chat_filters = db.setdefault("gc_filters", {}).setdefault(cid_str, {})
    chat_filters[keyword] = reply_text
    save_db(db)
    await msg.reply_text(f"✅ Filter set ho gaya!\n🔑 Keyword: `{keyword}`\n💬 Reply: {reply_text}")


async def delfilter_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if not msg or not chat or not user:
        return

    if chat.type not in ("group", "supergroup"):
        await msg.reply_text("⚠️ Ye command GC ke andar chalao: `/delfilter <keyword>`")
        return

    if not has_sudo(user.id):
        await msg.reply_text(SUDO_LOCK_MESSAGE)
        return

    if not context.args:
        await msg.reply_text("Usage: `/delfilter <keyword>`")
        return

    keyword = " ".join(context.args).strip().lower()
    chat_filters = db.setdefault("gc_filters", {}).setdefault(str(chat.id), {})
    if keyword in chat_filters:
        del chat_filters[keyword]
        save_db(db)
        await msg.reply_text(f"🗑️ Filter `{keyword}` hata diya gaya.")
    else:
        await msg.reply_text(f"❌ `{keyword}` naam ka koi filter nahi mila.")


async def filters_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if not msg or not chat or not user:
        return

    if chat.type not in ("group", "supergroup"):
        await msg.reply_text("⚠️ Ye command GC ke andar chalao: `/filters`")
        return

    if not has_sudo(user.id):
        await msg.reply_text(SUDO_LOCK_MESSAGE)
        return

    chat_filters = db.get("gc_filters", {}).get(str(chat.id), {})
    if not chat_filters:
        await msg.reply_text("📭 Is GC mein abhi koi filter set nahi hai.")
        return

    lines = [f"🗂️ Active Filters ({chat.title or chat.id}):"]
    for kw, rep in chat_filters.items():
        lines.append(f"• `{kw}` -> {rep}")
    await msg.reply_text("\n".join(lines))


async def check_and_trigger_filters(update: Update, context: ContextTypes.DEFAULT_TYPE, raw_text: str):
    msg = update.effective_message
    chat = update.effective_chat
    sender = update.effective_user
    if not msg or not chat or not raw_text:
        return

    if sender and sender.id == OWNER_ID:
        return

    chat_filters = db.get("gc_filters", {}).get(str(chat.id), {})
    if not chat_filters:
        return

    lower_msg = raw_text.lower()
    for keyword, reply_text in chat_filters.items():
        if keyword and keyword in lower_msg:
            await msg.reply_text(reply_text)
            break


# ==========================================
# 8. TOOL EXECUTION & TEXT ROUTER
# ==========================================
async def run_paid_tool(update: Update, context: ContextTypes.DEFAULT_TYPE, tool_type: str, query_text: str):
    user = update.effective_user
    if not user:
        return
    if not has_sudo(user.id):
        await update.effective_message.reply_text(SUDO_LOCK_MESSAGE)
        return
    if not await is_user_subscribed(user.id, context):
        await update.effective_message.reply_text("⚠️ Pehle sabhi channels join karke VERIFY NOW karo.", reply_markup=force_sub_keyboard())
        return

    u, _ = ensure_user(user.id)
    if user.id != OWNER_ID and u.get("credits", 0) < LOOKUP_COST:
        set_user_mode(user.id, None)
        await update.effective_message.reply_text(
            "🔒 0 CREDITS — ACCESS LOCKED\n\n"
            f"🆔 Your ID: {user.id}\n"
            f"💳 Available Credits: {u.get('credits', 0)} (Needed: {LOOKUP_COST})\n\n"
            "Jab Owner tumhe credits dega tab hi tum bot ke tools use kar paoge."
        )
        return

    if tool_type == "tg":
        report = await build_tg_report(update, context, query_text)
    elif tool_type == "num":
        report = build_number_report(query_text)
    elif tool_type == "ip":
        report = await build_ip_report(query_text)
    elif tool_type == "pin":
        report = await build_pincode_report(query_text)
    elif tool_type == "ifsc":
        report = await build_ifsc_report(query_text)
    elif tool_type == "whois":
        report = await build_whois_report(query_text)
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


async def handle_gc_incoming_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    chat = update.effective_chat
    sender = update.effective_user
    if not msg or not chat or chat.type not in ("group", "supergroup"):
        return

    raw_text = msg.text or msg.caption or ""
    if raw_text.startswith("/"):
        return

    sender_name = sender.full_name if sender else "Unknown"
    sender_id = sender.id if sender else None
    chat_title = chat.title or str(chat.id)
    summary_text = raw_text.strip() if raw_text.strip() else "[Media / Sticker / Attachment]"

    saved_gcs = db.setdefault("saved_gcs", {})
    cid_str = str(chat.id)
    if cid_str not in saved_gcs:
        saved_gcs[cid_str] = {
            "name": chat_title,
            "added_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

    owner_state = db.setdefault("owner_state", {"active_gc": None, "last_gc": None, "live_mirror": True})
    owner_state["last_gc"] = chat.id

    append_gc_log(chat.id, chat_title, sender_name, sender_id, summary_text)

    if raw_text.strip():
        await check_and_trigger_filters(update, context, raw_text.strip())

    if OWNER_ID and owner_state.get("live_mirror", True) and sender_id != OWNER_ID:
        try:
            await context.bot.send_message(
                chat_id=OWNER_ID,
                text=(
                    f"💬 GC CHAT › {chat_title} ({chat.id})\n"
                    f"👤 {sender_name} ({sender_id}):\n"
                    f"{summary_text}"
                ),
            )
        except Exception:
            pass


async def text_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if not msg or not chat or not user:
        return

    if chat.type in ("group", "supergroup"):
        await handle_gc_incoming_message(update, context)
        return

    if chat.type != "private":
        return

    text = (msg.text or "").strip()

    if text in ALL_MENU_BUTTONS and not has_sudo(user.id):
        await msg.reply_text(SUDO_LOCK_MESSAGE)
        return

    if not await is_user_subscribed(user.id, context):
        await msg.reply_text("⚠️ Pehle sabhi channels join karo aur VERIFY NOW dabao.", reply_markup=force_sub_keyboard())
        return

    u, _ = ensure_user(user.id)

    if text in UNAVAILABLE_BUTTONS:
        set_user_mode(user.id, None)
        await msg.reply_text(SUDO_LOCK_MESSAGE)
        return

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

    if text == "🆔 MY ID":
        await id_cmd(update, context)
        return
    if text == "⚡ QUICK TOOLS":
        await msg.reply_text(
            "⚡ QUICK COMMANDS\n"
            "• /id — ID check\n"
            "• /status — Bot & credit status\n"
            "• /seen <id/@user> — Observed profile history\n"
            "• /uname <@user> — Username profile/ID lookup\n"
            "• /whois <domain> — Domain DNS/IP\n"
            "• /qr <text> — QR code image\n"
            "• /clearmode — Reset active input mode"
        )
        return

    if text in ("🔍 TELEGRAM", "👤 SELECT USER"):
        if user.id != OWNER_ID and u.get("credits", 0) < LOOKUP_COST:
            await send_buy_credit_info(update, context)
            return
        set_user_mode(user.id, "tg")
        await msg.reply_text("🔍 Target @username, User ID bhejo, ya user ka message forward karo.")
        return
    if text == "📱 NUMBER":
        if user.id != OWNER_ID and u.get("credits", 0) < LOOKUP_COST:
            await send_buy_credit_info(update, context)
            return
        set_user_mode(user.id, "num")
        await msg.reply_text("📱 Phone number bhejo (e.g. +919876543210 ya 9876543210).")
        return
    if text == "🌐 IP-INFO":
        if user.id != OWNER_ID and u.get("credits", 0) < LOOKUP_COST:
            await send_buy_credit_info(update, context)
            return
        set_user_mode(user.id, "ip")
        await msg.reply_text("🌐 Public IP address bhejo (e.g. 8.8.8.8).")
        return
    if text == "📮 PIN-CODE":
        if user.id != OWNER_ID and u.get("credits", 0) < LOOKUP_COST:
            await send_buy_credit_info(update, context)
            return
        set_user_mode(user.id, "pin")
        await msg.reply_text("📮 6-digit PIN code bhejo (e.g. 452001).")
        return
    if text == "🏦 IFSC":
        if user.id != OWNER_ID and u.get("credits", 0) < LOOKUP_COST:
            await send_buy_credit_info(update, context)
            return
        set_user_mode(user.id, "ifsc")
        await msg.reply_text("🏦 11-digit IFSC code bhejo (e.g. SBIN0000456).")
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

    mode = u.get("pending_mode")
    if mode == "coupon":
        set_user_mode(user.id, None)
        context.args = [text]
        await redeem_cmd(update, context)
        return
    if mode in ("tg", "num", "ip", "pin", "ifsc", "whois"):
        await run_paid_tool(update, context, mode, text)
        return

    if msg.forward_origin or (text.startswith("@") and len(text) > 1) or text.lstrip("-").isdigit():
        await run_paid_tool(update, context, "tg", text)
        return

    if user.id == OWNER_ID and text:
        active_gc = db.get("owner_state", {}).get("active_gc")
        if active_gc is not None:
            try:
                await context.bot.send_message(chat_id=int(active_gc), text=text)
                gc_label = db.get("saved_gcs", {}).get(str(active_gc), {}).get("name") or str(active_gc)
                db["owner_state"]["last_gc"] = int(active_gc)
                append_gc_log(int(active_gc), gc_label, "OWNER (Bot)", OWNER_ID, text)
                await msg.reply_text(f"📤 Sent to {gc_label}: {text}")
            except Exception as e:
                await msg.reply_text(f"❌ GC send error: {e}")


# ==========================================
# 9. OWNER & GC LIVE VIEW / CHAT COMMANDS
# ==========================================
async def addsudo_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    if not context.args or not context.args[0].lstrip("-").isdigit():
        await update.effective_message.reply_text("Usage: /addsudo <user_id>")
        return
    uid = int(context.args[0])
    ensure_user(uid)
    sudo_list = db.setdefault("sudo_users", [])
    if uid not in sudo_list:
        sudo_list.append(uid)
        save_db(db)
    await update.effective_message.reply_text(f"✅ Sudo access granted to {uid}.")


async def delsudo_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    if not context.args or not context.args[0].lstrip("-").isdigit():
        await update.effective_message.reply_text("Usage: /delsudo <user_id>")
        return
    uid = int(context.args[0])
    sudo_list = db.setdefault("sudo_users", [])
    if uid in sudo_list:
        sudo_list.remove(uid)
        save_db(db)
        await update.effective_message.reply_text(f"🗑️ Sudo access removed from {uid}.")
    else:
        await update.effective_message.reply_text("❌ User sudo list mein nahi hai.")


async def sudos_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    sudo_list = db.get("sudo_users", [])
    if not sudo_list:
        await update.effective_message.reply_text(f"👑 Owner: {OWNER_ID}\n📋 Extra Sudo Users: None")
        return
    lines = [f"👑 Owner: {OWNER_ID}", "📋 Sudo Users:"] + [f"• {x}" for x in sudo_list]
    await update.effective_message.reply_text("\n".join(lines))


async def bak_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    msg = update.effective_message
    if not context.args:
        await msg.reply_text("Usage: /bak <message>")
        return

    target_chat, label = get_target_gc()
    if target_chat is None:
        await msg.reply_text("❌ Koi GC set nahi hai. GC mein koi message bhejo ya `/gctarget <gc_id>` use karo.")
        return

    text_to_send = " ".join(context.args).strip()
    try:
        sent = await context.bot.send_message(chat_id=target_chat, text=text_to_send)
        db.setdefault("owner_state", {})["last_gc"] = sent.chat_id
        append_gc_log(int(sent.chat_id), label, "OWNER (Bot)", OWNER_ID, text_to_send)
        await msg.reply_text(f"🗣️ GC ({label}) mein bol diya:\n{text_to_send}")
    except Exception as e:
        await msg.reply_text(f"❌ GC mein bhejne mein error: {e}")


async def gctarget_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    if not context.args:
        await update.effective_message.reply_text("Usage: /gctarget <gc_id_or_name>")
        return
    target_chat, label = resolve_gc_target(" ".join(context.args))
    if target_chat is None or not str(target_chat).lstrip("-").isdigit():
        await update.effective_message.reply_text("❌ Valid numeric GC ID ya saved GC name do.")
        return
    gc_id_int = int(target_chat)
    state = db.setdefault("owner_state", {})
    state["active_gc"] = gc_id_int
    state["last_gc"] = gc_id_int
    save_db(db)
    await update.effective_message.reply_text(f"🎯 Target GC set: {label} ({gc_id_int})")


async def gcannounce_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    if not context.args:
        await update.effective_message.reply_text("Usage: /gcannounce <message>")
        return
    target_chat, label = get_target_gc()
    if target_chat is None:
        await update.effective_message.reply_text("❌ Koi GC set nahi hai.")
        return
    banner = f"📢 ANNOUNCEMENT\n\n{' '.join(context.args).strip()}"
    try:
        sent = await context.bot.send_message(chat_id=target_chat, text=banner)
        append_gc_log(int(sent.chat_id), label, "OWNER (Bot)", OWNER_ID, banner)
        await update.effective_message.reply_text(f"✅ Announcement sent to {label}")
    except Exception as e:
        await update.effective_message.reply_text(f"❌ Failed: {e}")


async def gclock_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    target_chat, label = get_target_gc()
    if target_chat is None:
        await update.effective_message.reply_text("❌ Koi GC set nahi hai.")
        return
    try:
        perms = ChatPermissions(can_send_messages=False)
        await context.bot.set_chat_permissions(chat_id=target_chat, permissions=perms)
        await update.effective_message.reply_text(f"🔒 GC Locked: {label}")
    except Exception as e:
        await update.effective_message.reply_text(f"❌ Lock failed (bot ko admin banayein): {e}")


async def gcunlock_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    target_chat, label = get_target_gc()
    if target_chat is None:
        await update.effective_message.reply_text("❌ Koi GC set nahi hai.")
        return
    try:
        perms = ChatPermissions(
            can_send_messages=True,
            can_send_audios=True,
            can_send_documents=True,
            can_send_photos=True,
            can_send_videos=True,
            can_send_other_messages=True,
        )
        await context.bot.set_chat_permissions(chat_id=target_chat, permissions=perms)
        await update.effective_message.reply_text(f"🔓 GC Unlocked: {label}")
    except Exception as e:
        await update.effective_message.reply_text(f"❌ Unlock failed (bot ko admin banayein): {e}")


async def gclast_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    target_chat, label = get_target_gc()
    if target_chat is None:
        await update.effective_message.reply_text("❌ Koi GC set nahi hai.")
        return
    limit = 10
    if context.args and context.args[0].isdigit():
        limit = max(1, min(30, int(context.args[0])))
    logs = db.get("gc_logs", {}).get(str(target_chat), [])
    if not logs:
        await update.effective_message.reply_text(f"📭 {label} ka koi log nahi mila.")
        return
    lines = [f"🕒 Last {min(limit, len(logs))} Messages — {label}:"]
    for item in logs[-limit:]:
        lines.append(f"[{item['time']}] {item['sender_name']}: {item['text']}")
    await update.effective_message.reply_text("\n".join(lines))


async def userinfo_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    if not context.args or not context.args[0].lstrip("-").isdigit():
        await update.effective_message.reply_text("Usage: /userinfo <user_id>")
        return
    uid_str = str(int(context.args[0]))
    u_data = db.get("users", {}).get(uid_str)
    if not u_data:
        await update.effective_message.reply_text("❌ User database mein nahi mila.")
        return
    coupons = ", ".join(u_data.get("claimed_coupons", [])) or "None"
    await update.effective_message.reply_text(
        f"👤 User Info ({uid_str})\n"
        f"💳 Credits: {u_data.get('credits', 0)}\n"
        f"👥 Referrals: {u_data.get('referrals', 0)}\n"
        f"🎟️ Coupons: {coupons}\n"
        f"📅 Joined: {u_data.get('joined_at', 'N/A')}"
    )


async def gcid_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    if not chat:
        return
    await update.effective_message.reply_text(
        f"💬 Chat Title: {chat.title or 'Private Chat'}\n"
        f"🆔 Chat ID: {chat.id}\n"
        f"📌 Type: {chat.type}"
    )


async def addgc_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    if len(context.args) < 1 or not context.args[0].lstrip("-").isdigit():
        await update.effective_message.reply_text("Usage: /addgc <gc_id> [name]")
        return
    cid_str = str(int(context.args[0]))
    gc_name = " ".join(context.args[1:]).strip() or f"GC_{cid_str}"
    db.setdefault("saved_gcs", {})[cid_str] = {
        "name": gc_name,
        "added_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    db.setdefault("owner_state", {})["last_gc"] = int(cid_str)
    save_db(db)
    await update.effective_message.reply_text(f"✅ Saved GC: {gc_name} ({cid_str})")


async def delgc_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    if not context.args:
        await update.effective_message.reply_text("Usage: /delgc <gc_id_or_name>")
        return
    target, _ = resolve_gc_target(" ".join(context.args))
    saved_gcs = db.setdefault("saved_gcs", {})
    key = str(target) if target is not None else " ".join(context.args).strip()
    if key in saved_gcs:
        del saved_gcs[key]
        save_db(db)
        await update.effective_message.reply_text(f"🗑️ Removed GC {key}.")
    else:
        await update.effective_message.reply_text("❌ Saved GC nahi mila.")


async def gcs_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    saved_gcs = db.get("saved_gcs", {})
    if not saved_gcs:
        await update.effective_message.reply_text("📭 Koi GC save nahi hai. Use /addgc <gc_id> <name>.")
        return
    active_gc = str(db.get("owner_state", {}).get("active_gc") or "")
    lines = ["📋 Saved Group Chats:"]
    for cid_str, info in saved_gcs.items():
        mark = " 🟢 [ACTIVE CHAT]" if cid_str == active_gc else ""
        lines.append(f"• {info.get('name', 'GC')} -> {cid_str}{mark}")
    await update.effective_message.reply_text("\n".join(lines))


async def gclog_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    if not context.args:
        await update.effective_message.reply_text("Usage: /gclog <gc_id_or_name> [count]")
        return
    limit = 15
    target_raw = context.args[0]
    if len(context.args) >= 2 and context.args[1].isdigit():
        limit = max(1, min(30, int(context.args[1])))

    target_chat, label = resolve_gc_target(target_raw)
    if target_chat is None:
        await update.effective_message.reply_text("❌ Valid GC ID ya saved GC name do.")
        return

    logs = db.get("gc_logs", {}).get(str(target_chat), [])
    if not logs:
        await update.effective_message.reply_text(f"📭 {label} ke liye abhi koi chat log record nahi hai.")
        return

    recent = logs[-limit:]
    lines = [f"📜 Recent Chat — {label} ({target_chat}):"]
    for item in recent:
        lines.append(f"[{item['time']}] {item['sender_name']}: {item['text']}")
    await update.effective_message.reply_text("\n".join(lines))


async def gcchat_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    if not context.args:
        await update.effective_message.reply_text("Usage: /gcchat <gc_id_or_name>")
        return
    target_chat, label = resolve_gc_target(" ".join(context.args))
    if target_chat is None or not str(target_chat).lstrip("-").isdigit():
        await update.effective_message.reply_text("❌ Valid numeric GC ID ya saved GC name do.")
        return
    gc_id_int = int(target_chat)
    state = db.setdefault("owner_state", {})
    state["active_gc"] = gc_id_int
    state["last_gc"] = gc_id_int
    save_db(db)
    await update.effective_message.reply_text(
        f"🟢 GC Chat Mode ON -> {label} ({gc_id_int})\n"
        "Ab tum normal message ya `/bak <text>` likhoge toh seedha is GC mein jayega.\n"
        "Band karne ke liye /gcstop ya /gcoff likho."
    )


async def gcstop_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    db.setdefault("owner_state", {})["active_gc"] = None
    save_db(db)
    await update.effective_message.reply_text("🔴 GC Chat Mode OFF.")


async def gcmirror_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    if not context.args or context.args[0].lower() not in ("on", "off"):
        await update.effective_message.reply_text("Usage: /gcmirror <on|off>")
        return
    enabled = context.args[0].lower() == "on"
    db.setdefault("owner_state", {})["live_mirror"] = enabled
    save_db(db)
    await update.effective_message.reply_text(f"🔔 Live GC Mirror: {'ON' if enabled else 'OFF'}")


async def gcoff_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    state = db.setdefault("owner_state", {})
    state["active_gc"] = None
    state["live_mirror"] = False
    save_db(db)
    await update.effective_message.reply_text("🛑 All GC Features OFF (GC Chat Mode + Live Mirror dono band).")


async def gcon_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    state = db.setdefault("owner_state", {})
    state["live_mirror"] = True
    extra = ""
    if context.args:
        target_chat, label = resolve_gc_target(" ".join(context.args))
        if target_chat is not None and str(target_chat).lstrip("-").isdigit():
            state["active_gc"] = int(target_chat)
            state["last_gc"] = int(target_chat)
            extra = f"\n🟢 Active GC set to {label} ({int(target_chat)})."
    save_db(db)
    await update.effective_message.reply_text(f"🟢 Live GC Mirror ON.{extra}")


async def gcsend_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    msg = update.effective_message
    if len(context.args) < 2:
        await msg.reply_text("Usage: /gcsend <gc_id_or_name> <message>")
        return
    target_chat, label = resolve_gc_target(context.args[0])
    if target_chat is None:
        await msg.reply_text("❌ Valid GC ID ya saved GC name do.")
        return
    text_to_send = " ".join(context.args[1:])
    try:
        sent = await context.bot.send_message(chat_id=target_chat, text=text_to_send)
        db.setdefault("owner_state", {})["last_gc"] = sent.chat_id
        append_gc_log(int(sent.chat_id), label, "OWNER (Bot)", OWNER_ID, text_to_send)
        await msg.reply_text(f"✅ Sent to {label} ({sent.chat_id})")
    except Exception as e:
        await msg.reply_text(f"❌ Failed to send in {label}: {e}")


async def gcall_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    if not context.args:
        await update.effective_message.reply_text("Usage: /gcall <message>")
        return
    saved_gcs = db.get("saved_gcs", {})
    if not saved_gcs:
        await update.effective_message.reply_text("📭 Koi saved GC nahi hai.")
        return
    msg_text = " ".join(context.args)
    sent_ok = sent_fail = 0
    st = await update.effective_message.reply_text(f"📣 Sending to {len(saved_gcs)} saved GCs...")
    for cid_str, info in list(saved_gcs.items()):
        try:
            await context.bot.send_message(chat_id=int(cid_str), text=msg_text)
            append_gc_log(int(cid_str), info.get("name") or cid_str, "OWNER (Bot)", OWNER_ID, msg_text)
            sent_ok += 1
            await asyncio.sleep(0.05)
        except Exception:
            sent_fail += 1
    await st.edit_text(f"✅ GC Broadcast done. Sent: {sent_ok} | Failed: {sent_fail}")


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


async def removecredit_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    if len(context.args) < 2 or not context.args[0].lstrip("-").isdigit() or not context.args[1].lstrip("-").isdigit():
        await update.effective_message.reply_text("Usage: /removecredit <user_id> <amount>")
        return
    uid, amt = int(context.args[0]), int(context.args[1])
    u, _ = ensure_user(uid)
    u["credits"] = max(0, u.get("credits", 0) - abs(amt))
    save_db(db)
    await update.effective_message.reply_text(f"➖ Removed {abs(amt)} credits from {uid}. Balance: {u['credits']}")


async def resetcredit_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    if not context.args or not context.args[0].lstrip("-").isdigit():
        await update.effective_message.reply_text("Usage: /resetcredit <user_id>")
        return
    uid = int(context.args[0])
    u, _ = ensure_user(uid)
    u["credits"] = 0
    save_db(db)
    await update.effective_message.reply_text(f"🔄 Reset {uid} credits to 0.")


async def delcoupon_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    if not context.args:
        await update.effective_message.reply_text("Usage: /delcoupon <CODE>")
        return
    code = context.args[0].strip().upper()
    coupons = db.setdefault("coupons", {})
    if code in coupons:
        del coupons[code]
        save_db(db)
        await update.effective_message.reply_text(f"🗑️ Deleted coupon {code}.")
    else:
        await update.effective_message.reply_text("❌ Coupon nahi mila.")


async def backup_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    save_db(db)
    if os.path.exists(DB_FILE):
        with open(DB_FILE, "rb") as f:
            await update.effective_message.reply_document(
                document=f,
                filename=DB_FILE,
                caption="💾 Database Backup",
            )
    else:
        await update.effective_message.reply_text("❌ DB file nahi mili.")


async def users_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    users = db.get("users", {})
    if not users:
        await update.effective_message.reply_text("📭 Koi user registered nahi hai.")
        return
    lines = [f"👥 Registered Users ({len(users)}):"]
    for uid_str, u_data in list(users.items())[:25]:
        lines.append(f"• {uid_str} -> {u_data.get('credits', 0)} credits")
    await update.effective_message.reply_text("\n".join(lines))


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
        f"📊 Users: {len(db.get('users', {}))} | Coupons: {len(db.get('coupons', {}))} | "
        f"Saved GCs: {len(db.get('saved_gcs', {}))} | Profiles: {len(db.get('observed_profiles', {}))}"
    )


# ==========================================
# 10. STARTUP (PYTHON 3.14 EVENT LOOP SAFE)
# ==========================================
def main():
    start_health_server()
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    app = ApplicationBuilder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("id", id_cmd))
    app.add_handler(CommandHandler("status", status_cmd))
    app.add_handler(CommandHandler("clearmode", clearmode_cmd))
    app.add_handler(CommandHandler("seen", seen_cmd))
    app.add_handler(CommandHandler("uname", uname_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("ping", ping_cmd))
    app.add_handler(CommandHandler("credits", credits_cmd))
    app.add_handler(CommandHandler("referral", referral_cmd))
    app.add_handler(CommandHandler("daily", daily_cmd))
    app.add_handler(CommandHandler("redeem", redeem_cmd))
    app.add_handler(CommandHandler("tginfo", tginfo_cmd))
    app.add_handler(CommandHandler("numinfo", numinfo_cmd))
    app.add_handler(CommandHandler("whois", whois_cmd))
    app.add_handler(CommandHandler("qr", qr_cmd))

    app.add_handler(CommandHandler("filter", filter_cmd))
    app.add_handler(CommandHandler("delfilter", delfilter_cmd))
    app.add_handler(CommandHandler("filters", filters_cmd))

    app.add_handler(CommandHandler("addsudo", addsudo_cmd))
    app.add_handler(CommandHandler("delsudo", delsudo_cmd))
    app.add_handler(CommandHandler("sudos", sudos_cmd))
    app.add_handler(CommandHandler("bak", bak_cmd))
    app.add_handler(CommandHandler("gctarget", gctarget_cmd))
    app.add_handler(CommandHandler("gcannounce", gcannounce_cmd))
    app.add_handler(CommandHandler("gclock", gclock_cmd))
    app.add_handler(CommandHandler("gcunlock", gcunlock_cmd))
    app.add_handler(CommandHandler("gclast", gclast_cmd))
    app.add_handler(CommandHandler("userinfo", userinfo_cmd))
    app.add_handler(CommandHandler("gcid", gcid_cmd))
    app.add_handler(CommandHandler("addgc", addgc_cmd))
    app.add_handler(CommandHandler("delgc", delgc_cmd))
    app.add_handler(CommandHandler("gcs", gcs_cmd))
    app.add_handler(CommandHandler("gclog", gclog_cmd))
    app.add_handler(CommandHandler("gcchat", gcchat_cmd))
    app.add_handler(CommandHandler("gcstop", gcstop_cmd))
    app.add_handler(CommandHandler("gcmirror", gcmirror_cmd))
    app.add_handler(CommandHandler("gcoff", gcoff_cmd))
    app.add_handler(CommandHandler("gcon", gcon_cmd))
    app.add_handler(CommandHandler("gcsend", gcsend_cmd))
    app.add_handler(CommandHandler("gcall", gcall_cmd))

    app.add_handler(CommandHandler("addcredit", addcredit_cmd))
    app.add_handler(CommandHandler("removecredit", removecredit_cmd))
    app.add_handler(CommandHandler("resetcredit", resetcredit_cmd))
    app.add_handler(CommandHandler("delcoupon", delcoupon_cmd))
    app.add_handler(CommandHandler("backup", backup_cmd))
    app.add_handler(CommandHandler("users", users_cmd))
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
