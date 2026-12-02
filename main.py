import os
import re
import json
import asyncio
from datetime import datetime
from telethon import TelegramClient, events, Button
from telethon.sessions import StringSession
from telethon.tl.types import PeerUser
from telethon.tl.functions.channels import GetParticipantRequest
from telethon.errors import UserNotParticipantError

# ==========================================
# CONFIGURATION (ENV VARIABLES SE SET KAREIN)
# ==========================================
API_ID = int(os.environ.get("API_ID", "39105091"))
API_HASH = os.environ.get("API_HASH", "257594e70a9926b6bb44644e17be94a9")
BOT_TOKEN = os.environ.get("BOT_TOKEN", "PASTE_YOUR_NEW_BOT_TOKEN_HERE")
OWNER_ID = int(os.environ.get("OWNER_ID", "9239452757"))

# Force-Subscribe Channel Settings (Bot ko is channel mein Admin banana zaroori hai)
FORCE_CHANNEL = os.environ.get("FORCE_CHANNEL", "@YourChannelUsername")
FORCE_CHANNEL_URL = os.environ.get("FORCE_CHANNEL_URL", "https://t.me/YourChannelUsername")

BOT_TITLE = "AURAA OSINT BOT"
DB_FILE = "auraa_bot_db.json"

bot = TelegramClient(StringSession(), API_ID, API_HASH)


# ==========================================
# DATABASE (USERS, VERIFICATION, CREDITS, COUPONS)
# ==========================================
def load_db():
    if os.path.exists(DB_FILE):
        try:
            with open(DB_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {
        "users": {},
        "coupons": {
            "AURAA5": {"credits": 5.0, "used_by": []},
            "WELCOME2": {"credits": 2.0, "used_by": []},
        },
    }


def save_db(data):
    try:
        with open(DB_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"DB Save Error: {e}", flush=True)


db = load_db()
pending_mode = {}  # uid -> "number" | "telegram" | "coupon"


def get_user(uid: int, name: str = "User", username: str = ""):
    key = str(uid)
    users = db.setdefault("users", {})
    if key not in users:
        users[key] = {
            "name": name,
            "username": username,
            "verified": False,
            "bonus_claimed": False,
            "credits": 0.0,
            "referrals": 0,
            "referred_by": None,
            "joined_at": datetime.now().strftime("%d %b %Y, %I:%M %p"),
        }
        save_db(db)
    else:
        users[key]["name"] = name or users[key].get("name", "User")
        users[key]["username"] = username
    return users[key]


# ==========================================
# FORCE-SUBSCRIBE CHECK
# ==========================================
async def is_user_joined(uid: int) -> bool:
    if uid == OWNER_ID:
        return True
    if not FORCE_CHANNEL or "YourChannelUsername" in FORCE_CHANNEL:
        # Agar channel abhi set nahi kiya hai toh bypass rakha hai taaki bot atak na jaye
        return True
    try:
        ch = int(FORCE_CHANNEL) if FORCE_CHANNEL.lstrip("-").isdigit() else FORCE_CHANNEL
        await bot(GetParticipantRequest(ch, uid))
        return True
    except UserNotParticipantError:
        return False
    except Exception:
        return False


def force_sub_buttons():
    return [
        [Button.url("📣 CHANNEL 1", FORCE_CHANNEL_URL)],
        [Button.inline("✅ VERIFY NOW", b"verify_join")],
    ]


def force_sub_text():
    return (
        "⚠️ **YOU DON'T HAVE ACCESS TO THIS BOT**\n\n"
        "📌 **To Unlock All Features:**\n"
        "➡️ **JOIN ALL REQUIRED CHANNELS**\n"
        "➡️ **CLICK ON VERIFY ✅**"
    )


# ==========================================
# KEYBOARDS & AUTO-DELETE
# ==========================================
def reply_menu():
    return [
        [Button.text("TELEGRAM", resize=True), Button.text("NUMBER", resize=True), Button.text("SELECT USER", resize=True)],
        [Button.text("OPEN-OSINT-MENU", resize=True)],
        [Button.text("COUPON", resize=True), Button.text("REFER & EARN", resize=True), Button.text("BUY CREDIT", resize=True)],
        [Button.text("MY-ACCOUNT-INFO", resize=True)],
    ]


def inline_menu():
    return [
        [Button.inline("🆔 TELEGRAM SCAN", b"act_tg"), Button.inline("📱 NUMBER SCAN", b"act_num")],
        [Button.inline("🎟️ COUPON", b"act_coupon"), Button.inline("💰 REFER & EARN", b"act_refer")],
        [Button.inline("👤 MY ACCOUNT", b"act_acc"), Button.inline("💎 BUY CREDIT", b"act_buy")],
    ]


async def delete_after(msg, seconds: int = 180):
    await asyncio.sleep(seconds)
    try:
        await msg.delete()
    except Exception:
        pass


# ==========================================
# SAFE PUBLIC LOOKUP FORMATTERS
# ==========================================
def format_phone_check(raw_text: str) -> str:
    digits = re.sub(r"\D", "", raw_text)
    if digits.startswith("91") and len(digits) == 12:
        num = digits[2:]
        country = "India (+91)"
    elif len(digits) == 10:
        num = digits
        country = "India (+91)"
    else:
        num = digits
        country = "International / Other"

    prefix = num[:4] if len(num) >= 4 else "N/A"
    fetched_time = datetime.now().strftime("%H:%M:%S")

    return (
        "╭──────〔 📱 **NUMBER RESULT** 〕──────╮\n"
        "✅ **SCAN SUCCESSFUL**\n\n"
        f"🎯 **TARGET ›** `{num}`\n"
        f"🕒 **FETCHED ›** `{fetched_time}`\n"
        "──────────────────────────────\n"
        f"🌍 **COUNTRY :** `{country}`\n"
        f"📡 **SERIES PREFIX :** `{prefix}`\n"
        f"🔢 **LENGTH :** `{len(num)} digits`\n"
        "ℹ️ **NOTE :** `Public format check only (connect authorized API for carrier data)`\n"
        "╰──────────────────────────────╯\n\n"
        "*Must Save it Anywhere*\n"
        "*Result Auto-Delete in 3 Minutes*"
    )


async def format_tg_check(raw_text: str, msg_event) -> str:
    fetched_time = datetime.now().strftime("%H:%M:%S")
    target_id = "Unknown"
    name_val = "Unknown"
    uname_val = "None"
    bot_flag = "No"

    try:
        entity = None
        if msg_event.fwd_from:
            fwd = msg_event.fwd_from
            if isinstance(fwd.from_id, PeerUser):
                entity = await bot.get_entity(fwd.from_id.user_id)
            elif fwd.from_name:
                name_val = fwd.from_name
                target_id = "Hidden (Forward Privacy ON)"
        elif raw_text:
            cleaned = raw_text.strip()
            target = int(cleaned) if cleaned.lstrip("-").isdigit() else cleaned
            entity = await bot.get_entity(target)

        if entity:
            target_id = str(getattr(entity, "id", "Unknown"))
            fn = getattr(entity, "first_name", "") or ""
            ln = getattr(entity, "last_name", "") or ""
            name_val = f"{fn} {ln}".strip() or getattr(entity, "title", "Unknown")
            uname_val = f"@{entity.username}" if getattr(entity, "username", None) else "None"
            bot_flag = "Yes" if getattr(entity, "bot", False) else "No"
    except Exception as exc:
        name_val = f"Lookup Note: {exc}"

    return (
        "╭──────〔 🆔 **TELEGRAM REPORT** 〕──────╮\n"
        "✅ **DETAILS FETCHED**\n\n"
        f"🎯 **TARGET ›** `{target_id}`\n"
        f"🕒 **FETCHED ›** `{fetched_time}`\n"
        "──────────────────────────────\n"
        f"👤 **NAME :** `{name_val}`\n"
        f"🔗 **USERNAME :** `{uname_val}`\n"
        f"🤖 **IS BOT :** `{bot_flag}`\n"
        "📞 **PHONE :** `Protected by Telegram Privacy`\n"
        "╰──────────────────────────────╯\n\n"
        "*Must Save it Anywhere*\n"
        "*Result Auto-Delete in 3 Minutes*"
    )


# ==========================================
# /START & VERIFY HANDLERS
# ==========================================
@bot.on(events.NewMessage(pattern=r"^/start(?:\s+(\d+))?$"))
async def on_start(event):
    sender = await event.get_sender()
    uid = sender.id
    full_name = f"{getattr(sender, 'first_name', '') or ''} {getattr(sender, 'last_name', '') or ''}".strip() or "User"
    uname = getattr(sender, "username", "") or ""

    is_new_user = str(uid) not in db.get("users", {})
    udata = get_user(uid, full_name, uname)

    ref_str = event.pattern_match.group(1)
    if is_new_user and ref_str and ref_str.isdigit():
        ref_id = int(ref_str)
        if ref_id != uid and str(ref_id) in db.get("users", {}):
            udata["referred_by"] = ref_id
            save_db(db)

    joined = await is_user_joined(uid)
    if not joined:
        await event.respond(force_sub_text(), buttons=force_sub_buttons())
        return

    if not udata.get("bonus_claimed", False):
        udata["verified"] = True
        udata["bonus_claimed"] = True
        udata["credits"] = round(udata.get("credits", 0.0) + 2.0, 1)
        ref_id = udata.get("referred_by")
        if ref_id and str(ref_id) in db.get("users", {}):
            db["users"][str(ref_id)]["credits"] = round(db["users"][str(ref_id)].get("credits", 0.0) + 2.0, 1)
            db["users"][str(ref_id)]["referrals"] = db["users"][str(ref_id)].get("referrals", 0) + 1
            try:
                await bot.send_message(ref_id, f"🎉 **New Referral Verified!** `{full_name}` ne join kiya (`+2.0 Credits`).")
            except Exception:
                pass
        save_db(db)

    granted_box = (
        f"╭───〔 ✅ **ACCESS GRANTED** 〕───╮\n"
        f"👤 **USER :** `{full_name}`\n"
        f"💎 **FREE BONUS :** `2 CREDITS`\n"
        f"💰 **BALANCE :** `{udata['credits']:.1f}`\n"
        f"╰──────────────────────────────╯\n\n"
        "👇 **MAIN MENU OPENED**"
    )
    await event.respond(granted_box, buttons=reply_menu())


@bot.on(events.CallbackQuery(data=b"verify_join"))
async def on_verify_cb(event):
    sender = await event.get_sender()
    uid = sender.id
    full_name = f"{getattr(sender, 'first_name', '') or ''} {getattr(sender, 'last_name', '') or ''}".strip() or "User"
    uname = getattr(sender, "username", "") or ""
    udata = get_user(uid, full_name, uname)

    joined = await is_user_joined(uid)
    if not joined:
        await event.answer("❌ Pehle Channel join karein, phir Verify dabayein!", alert=True)
        return

    await event.answer("✅ Verification Successful!", alert=False)
    if not udata.get("bonus_claimed", False):
        udata["verified"] = True
        udata["bonus_claimed"] = True
        udata["credits"] = round(udata.get("credits", 0.0) + 2.0, 1)
        ref_id = udata.get("referred_by")
        if ref_id and str(ref_id) in db.get("users", {}):
            db["users"][str(ref_id)]["credits"] = round(db["users"][str(ref_id)].get("credits", 0.0) + 2.0, 1)
            db["users"][str(ref_id)]["referrals"] = db["users"][str(ref_id)].get("referrals", 0) + 1
        save_db(db)

    try:
        await event.delete()
    except Exception:
        pass

    granted_box = (
        f"╭───〔 ✅ **ACCESS GRANTED** 〕───╮\n"
        f"👤 **USER :** `{full_name}`\n"
        f"💎 **FREE BONUS :** `2 CREDITS`\n"
        f"💰 **BALANCE :** `{udata['credits']:.1f}`\n"
        f"╰──────────────────────────────╯\n\n"
        "👇 **MAIN MENU OPENED**"
    )
    await bot.send_message(uid, granted_box, buttons=reply_menu())


# ==========================================
# OWNER ADMIN COMMANDS
# ==========================================
@bot.on(events.NewMessage(pattern=r"^/addcredit\s+(\d+)\s+([0-9.]+)$"))
async def cmd_addcredit(event):
    if event.sender_id != OWNER_ID:
        return
    tid = event.pattern_match.group(1)
    amt = float(event.pattern_match.group(2))
    udata = get_user(int(tid))
    udata["credits"] = round(udata.get("credits", 0.0) + amt, 1)
    save_db(db)
    await event.respond(f"✅ **Added `+{amt:.1f}` credits to `{tid}`. Balance:** `{udata['credits']:.1f}`")


@bot.on(events.NewMessage(pattern=r"^/addcoupon\s+(\S+)\s+([0-9.]+)$"))
async def cmd_addcoupon(event):
    if event.sender_id != OWNER_ID:
        return
    code = event.pattern_match.group(1).upper()
    amt = float(event.pattern_match.group(2))
    db.setdefault("coupons", {})[code] = {"credits": amt, "used_by": []}
    save_db(db)
    await event.respond(f"🎟️ **Coupon `{code}` (`+{amt:.1f}` credits) created.**")


# ==========================================
# INLINE CALLBACKS
# ==========================================
@bot.on(events.CallbackQuery(pattern=r"^act_(\w+)$"))
async def on_inline_action(event):
    act = event.pattern_match.group(1)
    if isinstance(act, bytes):
        act = act.decode()
    uid = event.sender_id
    udata = get_user(uid)

    if act == "tg":
        pending_mode[uid] = "telegram"
        await event.answer("Telegram scan mode")
        await event.respond("🆔 **Username, User ID bhejein ya message forward karein:**")
    elif act == "num":
        pending_mode[uid] = "number"
        await event.answer("Number scan mode")
        await event.respond("📱 **Phone number bhejein (Example: `9876543210` ya `+919876543210`):**")
    elif act == "coupon":
        pending_mode[uid] = "coupon"
        await event.answer("Coupon mode")
        await event.respond("🎟️ **Coupon code bhejein (`AURAA5` ya `WELCOME2`):**")
    elif act == "refer":
        me = await bot.get_me()
        link = f"https://t.me/{me.username}?start={uid}"
        await event.answer("Referral link")
        await event.respond(
            f"💰 **REFER & EARN**\n• **Per Verified Referral:** `+2.0 Credits`\n• **Total Referrals:** `{udata.get('referrals', 0)}`\n• **Link:** `{link}`"
        )
    elif act == "acc":
        await event.answer("Account info")
        await event.respond(
            f"👤 **MY ACCOUNT INFO**\n• **User ID:** `{uid}`\n• **Balance:** `{udata.get('credits', 0.0):.1f}`\n• **Referrals:** `{udata.get('referrals', 0)}`"
        )
    elif act == "buy":
        await event.answer("Contact Owner")
        await event.respond(f"💎 **BUY CREDITS**\n• **Owner ID:** `{OWNER_ID}`\n• Credits ke liye Owner se contact karein.")


# ==========================================
# PRIVATE MENU & INPUT ROUTER
# ==========================================
@bot.on(events.NewMessage(incoming=True, func=lambda e: e.is_private))
async def on_private_msg(event):
    raw = (event.raw_text or "").strip()
    if raw.startswith("/"):
        return

    sender = await event.get_sender()
    uid = sender.id
    full_name = f"{getattr(sender, 'first_name', '') or ''} {getattr(sender, 'last_name', '') or ''}".strip() or "User"
    uname = getattr(sender, "username", "") or ""
    udata = get_user(uid, full_name, uname)

    if not await is_user_joined(uid):
        await event.respond(force_sub_text(), buttons=force_sub_buttons())
        return

    if raw == "TELEGRAM":
        pending_mode[uid] = "telegram"
        await event.respond("🆔 **Username, User ID bhejein ya message forward karein:**")
        return

    if raw == "NUMBER":
        pending_mode[uid] = "number"
        await event.respond("📱 **Phone number bhejein (Example: `9876543210` ya `+919876543210`):**")
        return

    if raw == "SELECT USER":
        pending_mode[uid] = "telegram"
        await event.respond("👤 **Kisi user ka `@username`, `User ID`, ya forwarded message bhejein:**")
        return

    if raw == "OPEN-OSINT-MENU":
        pending_mode.pop(uid, None)
        await event.respond(f"⚡ **{BOT_TITLE} MENU**\n💰 **Balance:** `{udata['credits']:.1f}`", buttons=inline_menu())
        return

    if raw == "COUPON":
        pending_mode[uid] = "coupon"
        await event.respond("🎟️ **Coupon code bhejein (`AURAA5` ya `WELCOME2`):**")
        return

    if raw == "REFER & EARN":
        me = await bot.get_me()
        link = f"https://t.me/{me.username}?start={uid}"
        await event.respond(
            f"💰 **REFER & EARN**\n• **Per Verified Referral:** `+2.0 Credits`\n• **Total Referrals:** `{udata.get('referrals', 0)}`\n• **Link:** `{link}`"
        )
        return

    if raw == "BUY CREDIT":
        await event.respond(f"💎 **BUY CREDITS**\n• **Owner ID:** `{OWNER_ID}`\n• Credits ke liye Owner se contact karein.")
        return

    if raw == "MY-ACCOUNT-INFO":
        await event.respond(
            f"👤 **MY ACCOUNT INFO**\n• **User:** `{udata.get('name', 'User')}`\n• **User ID:** `{uid}`\n• **Balance:** `{udata.get('credits', 0.0):.1f}`\n• **Referrals:** `{udata.get('referrals', 0)}`\n• **Joined:** `{udata.get('joined_at', 'N/A')}`"
        )
        return

    mode = pending_mode.get(uid)
    if not mode:
        return

    if mode == "coupon":
        code = raw.upper()
        pending_mode.pop(uid, None)
        c_data = db.get("coupons", {}).get(code)
        if not c_data:
            await event.respond("❌ **Invalid coupon code!**")
            return
        if uid in c_data.get("used_by", []):
            await event.respond("⚠️ **Yeh coupon aap pehle use kar chuke hain.**")
            return
        c_data.setdefault("used_by", []).append(uid)
        udata["credits"] = round(udata.get("credits", 0.0) + c_data["credits"], 1)
        save_db(db)
        await event.respond(f"✅ **Coupon applied! `+{c_data['credits']:.1f}` credits added. Balance:** `{udata['credits']:.1f}`")
        return

    if udata.get("credits", 0.0) < 1.0:
        pending_mode.pop(uid, None)
        await event.respond("❌ **Credits khatam ho gaye hain! `REFER & EARN` ya `BUY CREDIT` use karein.**")
        return

    if mode == "number":
        digits = re.sub(r"\D", "", raw)
        if len(digits) < 10:
            await event.respond("❌ **Kam se kam 10 digit ka valid number bhejein.**")
            return
        pending_mode.pop(uid, None)
        udata["credits"] = round(udata.get("credits", 0.0) - 1.0, 1)
        save_db(db)
        text = format_phone_check(raw)
        sent = await event.respond(f"{text}\n\n💰 **BALANCE LEFT :** `{udata['credits']:.1f}`")
        asyncio.create_task(delete_after(sent, 180))
        return

    if mode == "telegram":
        if not raw and not event.fwd_from:
            await event.respond("❌ **Username, User ID, ya forwarded message bhejein.**")
            return
        pending_mode.pop(uid, None)
        udata["credits"] = round(udata.get("credits", 0.0) - 1.0, 1)
        save_db(db)
        text = await format_tg_check(raw, event)
        sent = await event.respond(f"{text}\n\n💰 **BALANCE LEFT :** `{udata['credits']:.1f}`")
        asyncio.create_task(delete_after(sent, 180))


async def main():
    await bot.start(bot_token=BOT_TOKEN)
    print(f"{BOT_TITLE} IS LIVE!", flush=True)
    await bot.run_until_disconnected()


if __name__ == "__main__":
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(main())
    finally:
        loop.close()
