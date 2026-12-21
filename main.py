import os
import asyncio
import logging
import time
import json
import re
import html
import shutil
import tempfile

from telethon import TelegramClient, events, Button, functions, types
from telethon.sessions import StringSession
from telethon.errors import FloodWaitError, SlowModeWaitError
from aiohttp import web
import firebase_admin
from firebase_admin import credentials, db

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

API_ID = int(os.environ["API_ID"])
API_HASH = os.environ["API_HASH"]
SESSION_STRING = os.environ["SESSION_STRING"]
BOT_TOKEN = os.environ["BOT_TOKEN"]
ADMIN_ID = int(os.environ["ADMIN_ID"])

COOLDOWN_TIME = 3600
MAX_FLOOD_WAIT = 90  # seconds; longer waits are skipped instead of blocking the whole run
GROUPS_PER_PAGE = 10
last_post_time = 0
waiting_users = set()
selected_groups = set()
group_dialogs_cache = []
access_data = {"known": set(), "approved": set(), "banned": {}, "pending": set()}

# Firebase Realtime Database
firebase_ready = False
access_ref = None
groups_ref = None
try:
    service_json = os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON")
    database_url = os.environ.get("FIREBASE_DATABASE_URL")
    if service_json and database_url:
        service_info = json.loads(service_json)
        if not firebase_admin._apps:
            firebase_admin.initialize_app(
                credentials.Certificate(service_info),
                {"databaseURL": database_url}
            )
        access_ref = db.reference("jisanv1/access_control")
        groups_ref = db.reference("jisanv1/selected_groups")
        firebase_ready = True
        logger.info("Firebase Realtime Database connected.")
    else:
        logger.warning("Firebase env vars missing; using local JSON fallback.")
except Exception:
    logger.exception("Firebase initialization failed; local JSON fallback enabled.")

def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default

def save_local(path, data):
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception:
        logger.exception("Could not save %s", path)

def load_groups():
    if firebase_ready:
        try:
            return set(int(x) for x in (groups_ref.get() or []))
        except Exception:
            logger.exception("Firebase group load failed")
    return set(int(x) for x in load_json("selected_groups.json", []))

def save_groups():
    data = sorted(selected_groups)
    if firebase_ready:
        try:
            groups_ref.set(data)
        except Exception:
            logger.exception("Firebase group save failed")
    save_local("selected_groups.json", data)

def normalize_access(data):
    data = data or {}
    return {
        "known": set(map(int, data.get("known", []))),
        "approved": set(map(int, data.get("approved", []))),
        "banned": {str(int(k)): str(v) for k, v in (data.get("banned", {}) or {}).items()},
        "pending": set(map(int, data.get("pending", []))),
    }

def load_access():
    if firebase_ready:
        try:
            return normalize_access(access_ref.get())
        except Exception:
            logger.exception("Firebase access load failed")
    return normalize_access(load_json("user_access.json", {}))

def save_access():
    data = {
        "known": sorted(access_data["known"]),
        "approved": sorted(access_data["approved"]),
        "banned": access_data["banned"],
        "pending": sorted(access_data["pending"]),
    }
    if firebase_ready:
        try:
            access_ref.set(data)
        except Exception:
            logger.exception("Firebase access save failed")
    save_local("user_access.json", data)

selected_groups = load_groups()
access_data = load_access()
bot_users = access_data["known"]

userbot = TelegramClient(StringSession(SESSION_STRING), API_ID, API_HASH)
bot = TelegramClient("bot_session", API_ID, API_HASH)

def is_admin(user_id):
    return user_id == ADMIN_ID

BANNER_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "post_banner_v3.jpg")

def to_bold(text):
    out = []
    for ch in text:
        if "A" <= ch <= "Z":
            out.append(chr(ord(ch) - ord("A") + 0x1D400))
        elif "a" <= ch <= "z":
            out.append(chr(ord(ch) - ord("a") + 0x1D41A))
        elif "0" <= ch <= "9":
            out.append(chr(ord(ch) - ord("0") + 0x1D7CE))
        else:
            out.append(ch)
    return "".join(out)

def clean_name(sender, fallback="Friend"):
    name = " ".join(filter(None, [
        getattr(sender, "first_name", "") or "",
        getattr(sender, "last_name", "") or "",
    ])).strip()
    return name[:32] or fallback

def parse_user_id(raw_text):
    parts = (raw_text or "").strip().split(maxsplit=1)
    if len(parts) != 2:
        return None
    try:
        return int(parts[1].strip())
    except ValueError:
        return None

def admin_contact_message():
    return (
        "🔒 **Access is restricted.**\n\n"
        "You need administrator approval to use this bot.\n"
        "Please contact **@ZinnBro** and send your Telegram ID using `/id`."
    )

async def handle(request):
    return web.Response(text="JisanV1 Engine is Alive!")

async def start_dummy_server():
    app = web.Application()
    app.router.add_get("/", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", 8080))
    await web.TCPSite(runner, "0.0.0.0", port).start()
    logger.info("Web server running on port %s", port)

# Access gate: only approved users (and the /id request command) can proceed.
async def notify_admin_access_request(event, user_id):
    sender = await event.get_sender()
    name = " ".join(filter(None, [
        getattr(sender, "first_name", ""),
        getattr(sender, "last_name", "")
    ])) or "Unknown"
    username = getattr(sender, "username", None)
    username_line = f"🔗 Username: @{username}" if username else "🔗 Username: Not set"
    await bot.send_message(
        ADMIN_ID,
        "🔔 **New access request — JisanV1_Bot**\n\n"
        f"👤 Name: {name}\n"
        f"{username_line}\n"
        f"🆔 User ID: `{user_id}`\n\n"
        f"Approve: `/approve {user_id}`\n"
        f"Deny: `/deny {user_id}`\n"
        f"Ban: `/ban {user_id}`"
    )


@bot.on(events.NewMessage)
async def access_control_gate(event):
    user_id = event.sender_id
    if not user_id or is_admin(user_id):
        return

    raw_text = (event.raw_text or "").strip()
    is_id_command = bool(re.match(r"^/id(?:@\w+)?(?:\s|$)", raw_text, re.IGNORECASE))

    access_data["known"].add(user_id)
    bot_users.add(user_id)

    if str(user_id) in access_data["banned"]:
        reason = access_data["banned"].get(str(user_id), "")
        reason_text = f"\n\nReason: {reason}" if reason else ""
        await event.reply(
            "⛔ **Your access has been disabled by the administrator.**"
            f"{reason_text}\n\nContact **@ZinnBro** if you think this is a mistake."
        )
        raise events.StopPropagation

    # /id is the one allowed command for unapproved users, so they can request access.
    if is_id_command:
        return

    if user_id not in access_data["approved"]:
        first_request = user_id not in access_data["pending"]
        access_data["pending"].add(user_id)
        save_access()
        await event.reply(admin_contact_message())
        if first_request:
            try:
                await notify_admin_access_request(event, user_id)
            except Exception:
                logger.exception("Could not notify admin about access request")
        raise events.StopPropagation


@bot.on(events.NewMessage(pattern=r"^/id(?:@\w+)?(?:\s|$)"))
async def show_id(event):
    user_id = event.sender_id
    if not user_id:
        return
    if str(user_id) in access_data["banned"]:
        await event.reply("⛔ Your access has been disabled by the administrator. Contact @ZinnBro.")
        return

    access_data["known"].add(user_id)
    bot_users.add(user_id)
    if user_id not in access_data["approved"]:
        first_request = user_id not in access_data["pending"]
        access_data["pending"].add(user_id)
        save_access()
        if first_request:
            try:
                await notify_admin_access_request(event, user_id)
            except Exception:
                logger.exception("Could not notify admin about /id access request")
    await event.reply(f"🆔 Your Telegram ID: `{user_id}`\n\nSend this ID to @ZinnBro if you need approval.")

@bot.on(events.NewMessage(pattern=r"^/approve(?:\s|$)"))
async def approve_user(event):
    if not is_admin(event.sender_id):
        return
    uid = parse_user_id(event.raw_text)
    if uid is None:
        await event.reply("Usage: `/approve USER_ID`")
        return
    access_data["known"].add(uid)
    access_data["approved"].add(uid)
    access_data["pending"].discard(uid)
    access_data["banned"].pop(str(uid), None)
    save_access()
    try:
        await bot.send_message(
            uid,
            "✅ **Access Approved!**\n\n"
            "Your access request has been approved by the administrator.\n\n"
            "You can now use JisanV1_Bot and enjoy all available features. 🌷\n"
            "Send /start to open the bot."
        )
    except Exception:
        pass
    await event.reply(f"✅ User `{uid}` approved.")

@bot.on(events.NewMessage(pattern=r"^/deny(?:\s|$)"))
async def deny_user(event):
    if not is_admin(event.sender_id):
        return
    uid = parse_user_id(event.raw_text)
    if uid is None:
        await event.reply("Usage: `/deny USER_ID`")
        return
    access_data["pending"].discard(uid)
    save_access()
    await event.reply(f"Request for `{uid}` cleared.")

@bot.on(events.NewMessage(pattern=r"^/ban(?:\s|$)"))
async def ban_user(event):
    if not is_admin(event.sender_id):
        return
    parts = (event.raw_text or "").split(maxsplit=2)
    if len(parts) < 2:
        await event.reply("Usage: `/ban USER_ID [reason]`")
        return
    try:
        uid = int(parts[1])
    except ValueError:
        await event.reply("User ID must be numeric.")
        return
    reason = parts[2] if len(parts) > 2 else ""
    access_data["known"].add(uid)
    access_data["approved"].discard(uid)
    access_data["pending"].discard(uid)
    access_data["banned"][str(uid)] = reason
    waiting_users.discard(uid)
    save_access()
    try:
        await bot.send_message(uid, "⛔ Your access has been disabled by the administrator.\nContact @ZinnBro for assistance.")
    except Exception:
        pass
    await event.reply(f"⛔ User `{uid}` banned.")

@bot.on(events.NewMessage(pattern=r"^/unban(?:\s|$)"))
async def unban_user(event):
    if not is_admin(event.sender_id):
        return
    uid = parse_user_id(event.raw_text)
    if uid is None:
        await event.reply("Usage: `/unban USER_ID`")
        return
    existed = access_data["banned"].pop(str(uid), None) is not None
    save_access()
    await event.reply(
        f"✅ Ban removed for `{uid}`. They still need approval."
        if existed else f"ℹ️ User `{uid}` is not banned."
    )

@bot.on(events.NewMessage(pattern=r"^/find(?:\s|$)"))
async def find_user(event):
    if not is_admin(event.sender_id):
        return
    uid = parse_user_id(event.raw_text)
    if uid is None:
        await event.reply("Usage: `/find USER_ID`")
        return
    status = (
        "⛔ BANNED" if str(uid) in access_data["banned"] else
        "✅ APPROVED" if uid in access_data["approved"] else
        "🕓 PENDING" if uid in access_data["pending"] else
        "⚪ NOT IN USER RECORDS"
    )
    reason = access_data["banned"].get(str(uid), "")
    await event.reply(
        f"🔎 **User lookup**\n\nID: `{uid}`\nStatus: {status}"
        + (f"\nReason: {reason}" if reason else "")
    )

@bot.on(events.NewMessage(pattern=r"^/users(?:\s|$)"))
async def list_users(event):
    if not is_admin(event.sender_id):
        return
    ids = sorted(access_data["known"])[-50:]
    if not ids:
        await event.reply("No recorded users.")
        return
    lines = []
    for uid in ids:
        state = (
            "⛔ Banned" if str(uid) in access_data["banned"] else
            "✅ Approved" if uid in access_data["approved"] else "🕓 Pending"
        )
        lines.append(f"`{uid}` — {state}")
    await event.reply("👥 **Recent users**\n\n" + "\n".join(lines))

@bot.on(events.NewMessage(pattern=r"^/accesshelp(?:\s|$)"))
async def access_help(event):
    if not is_admin(event.sender_id):
        return
    await event.reply(
        "🛡️ **Access commands**\n\n"
        "`/approve ID` — approve\n`/deny ID` — clear request\n"
        "`/ban ID reason` — ban\n`/unban ID` — unban\n"
        "`/find ID` — search ID\n`/users` — list users\n"
        "`/dbstatus` — Firebase status"
    )


@bot.on(events.NewMessage(pattern=r"^/start(?:\s|$)"))
async def start_handler(event):
    sender = await event.get_sender()
    name = html.escape(clean_name(sender))

    message = (
        f"{to_bold('Hey!')} 👋\n"
        f'<a href="tg://user?id={event.sender_id}">{name}</a> ᥫ᭡\n\n'
        f"{to_bold('Get real views on your channel posts, fast and effortless.')}\n\n"
        "<blockquote>"
        f"/start - {to_bold('Open the main menu')}\n"
        f"/post - {to_bold('Get views on your post')}\n"
        f"/help - {to_bold('See how it works')}"
        "</blockquote>\n"
        f"{to_bold('Tap a command to get started.')} 😉"
    )
    await event.reply(message, parse_mode="html", link_preview=False)


@bot.on(events.NewMessage(pattern=r"^/help(?:\s|$)"))
async def help_handler(event):
    if is_admin(event.sender_id):
        message = (
            "╭━━━━━━━━━━━━━━━━━━╮\n"
            "       📚 **ADMIN GUIDE**\n"
            "╰━━━━━━━━━━━━━━━━━━╯\n\n"
            "• `/post` — Start a broadcast\n"
            "• `/groups` — Select target groups\n"
            "• `/stats` — View bot statistics\n"
            "• `/users` — View recorded users\n"
            "• `/approve ID` — Approve a user\n"
            "• `/ban ID` / `/unban ID` — Manage access\n\n"
            "Use the Telegram **Menu** button for the full command list."
        )
    else:
        message = (
            "╭━━━━━━━━━━━━━━━━━━╮\n"
            "          📚 **USER GUIDE**\n"
            "╰━━━━━━━━━━━━━━━━━━╯\n\n"
            "1. Tap `/post` to begin.\n"
            "2. Send your message when prompted.\n"
            "3. The bot will broadcast it to the configured target groups.\n\n"
            "Use the Telegram **Menu** button to view your available commands."
        )
    await event.reply(message)


def group_page_markup(page):
    total = len(group_dialogs_cache)
    pages = max(1, (total + GROUPS_PER_PAGE - 1) // GROUPS_PER_PAGE)
    page = max(0, min(page, pages - 1))
    offset = page * GROUPS_PER_PAGE
    subset = group_dialogs_cache[offset:offset + GROUPS_PER_PAGE]
    buttons = []
    for g in subset:
        mark = "✅" if g.id in selected_groups else "▫️"
        buttons.append([Button.inline(f"{mark} {(g.title or 'Group')[:24]}", data=f"gt:{g.id}:{page}")])
    nav = []
    if page:
        nav.append(Button.inline("⬅️ Previous", data=f"gp:{page - 1}"))
    if page < pages - 1:
        nav.append(Button.inline("Next ➡️", data=f"gp:{page + 1}"))
    if nav:
        buttons.append(nav)
    buttons.append([Button.inline("💾 Save & Close", data="close_groups")])
    first = offset + 1 if total else 0
    last = min(offset + len(subset), total)
    text = (
        "⚙️ **Target Group Selection**\n\n"
        f"Page: **{page + 1}/{pages}** · Showing **{first}-{last}** of **{total}**\n"
        f"Selected: **{len(selected_groups)}**\n\n"
        "✅ Selected · ▫️ Not selected\nTap a group to toggle."
    )
    return text, buttons

@bot.on(events.NewMessage(pattern=r"^/groups(?:\s|$)"))
async def groups_manager(event):
    global group_dialogs_cache
    if event.sender_id != ADMIN_ID:
        await event.reply("Admin only.")
        return
    msg = await event.reply("⏳ Fetching groups...")
    try:
        dialogs = await userbot.get_dialogs()
        group_dialogs_cache = [d for d in dialogs if d.is_group]
        if not group_dialogs_cache:
            await msg.edit("No groups found.")
            return
        text, buttons = group_page_markup(0)
        await msg.edit(text, buttons=buttons)
    except Exception as e:
        logger.exception("Could not fetch groups")
        await msg.edit(f"❌ Error fetching groups: `{str(e)[:120]}`")

@bot.on(events.CallbackQuery(pattern=rb"^gp:(\d+)$"))
async def group_page_callback(event):
    if event.sender_id != ADMIN_ID:
        await event.answer("Admin only.", alert=True)
        return
    if not group_dialogs_cache:
        await event.answer("Send /groups again.", alert=True)
        return
    page = int(event.pattern_match.group(1))
    text, buttons = group_page_markup(page)
    await event.edit(text, buttons=buttons)
    await event.answer()

@bot.on(events.CallbackQuery(pattern=rb"^gt:(-?\d+):(\d+)$"))
async def toggle_group_callback(event):
    if event.sender_id != ADMIN_ID:
        await event.answer("Admin only.", alert=True)
        return
    group_id = int(event.pattern_match.group(1))
    page = int(event.pattern_match.group(2))
    if group_id in selected_groups:
        selected_groups.remove(group_id)
    else:
        selected_groups.add(group_id)
    save_groups()
    text, buttons = group_page_markup(page)
    await event.edit(text, buttons=buttons)
    await event.answer("Updated!")

@bot.on(events.CallbackQuery(pattern=rb"^close_groups$"))
async def close_groups_callback(event):
    if event.sender_id != ADMIN_ID:
        await event.answer("Admin only.", alert=True)
        return
    await event.edit(
        f"✅ **Target Groups Saved!**\n\nSelected groups: `{len(selected_groups)}`"
    )

@bot.on(events.NewMessage(pattern=r"^/stats"))
async def stats_handler(event):
    if not is_admin(event.sender_id):
        return
    await event.reply(
        "📊 **JisanV1 Statistics**\n\n"
        f"👥 Recorded users: `{len(bot_users)}`\n"
        f"✅ Approved: `{len(access_data['approved'])}`\n"
        f"⛔ Banned: `{len(access_data['banned'])}`\n"
        f"🎯 Selected groups: `{len(selected_groups)}`\n"
        f"🔥 Firebase: `{'Connected' if firebase_ready else 'Not connected'}`"
    )

@bot.on(events.NewMessage(pattern=r"^/dbstatus(?:\s|$)"))
async def db_status_handler(event):
    if is_admin(event.sender_id):
        await event.reply(
            f"🔥 Firebase Realtime Database: **{'Connected' if firebase_ready else 'Not connected'}**"
        )

@bot.on(events.NewMessage(pattern=r"^/post"))
async def post_handler(event):
    global last_post_time
    uid = event.sender_id
    if uid != ADMIN_ID and (str(uid) in access_data["banned"] or uid not in access_data["approved"]):
        return
    if not selected_groups:
        await event.reply("❌ No target groups selected. Ask admin to configure `/groups`.")
        return
    elapsed = time.time() - last_post_time
    if elapsed < COOLDOWN_TIME:
        remain = int(COOLDOWN_TIME - elapsed)
        await event.reply(f"⏳ Cooldown active. Wait {remain // 60}m {remain % 60}s.")
        return
    waiting_users.add(uid)
    caption = (
        f"{to_bold('Ready when you are')} ✨\n\n"
        f"{to_bold('Send or forward your post now.')}"
    )
    try:
        await bot.send_file(event.chat_id, BANNER_PATH, caption=caption, reply_to=event.id)
    except Exception:
        logger.exception("Banner send failed, falling back to text")
        await event.reply(caption)


def progress_text(done, total):
    pct = int(done * 100 / total) if total else 100
    filled = round(pct / 100 * 8)
    bar = "▰" * filled + "▱" * (8 - filled)
    return f"{to_bold('Sending your post')} ⏳\n\n{bar}  {pct}%"

async def send_one(group_id, text, entities, media_src, attributes):
    """Send the post to one target using the userbot account."""
    if media_src is not None:
        return await userbot.send_file(
            group_id,
            media_src,
            caption=text,
            formatting_entities=entities,
            attributes=attributes if isinstance(media_src, str) else None,
        )
    return await userbot.send_message(group_id, text, formatting_entities=entities)

@bot.on(events.NewMessage)
async def content_handler(event):
    global last_post_time
    uid = event.sender_id
    if not uid or (uid != ADMIN_ID and (str(uid) in access_data["banned"] or uid not in access_data["approved"])):
        waiting_users.discard(uid)
        return
    if uid not in waiting_users:
        return
    if event.raw_text and event.raw_text.startswith("/"):
        return
    waiting_users.discard(uid)

    message = event.message
    text = message.message or ""
    entities = message.entities
    has_media = bool(message.photo or message.document)
    attributes = message.document.attributes if message.document else None
    targets = list(selected_groups)
    total = len(targets)

    status = await event.reply(progress_text(0, total))
    sent = failed = 0
    tmp_dir = None
    media_src = None  # local file path first, then the userbot's own uploaded media

    try:
        # The bot's media cannot be reused by the userbot account, so download it once
        # and let the userbot upload it itself.
        if has_media:
            try:
                tmp_dir = tempfile.mkdtemp(prefix="post_")
                media_src = await bot.download_media(message, file=tmp_dir + os.sep)
            except Exception:
                logger.exception("Could not download media from the bot chat")
            if not media_src:
                failed = total
                targets = []

        last_filled = 0
        for index, group_id in enumerate(targets, 1):
            delivered = False
            for attempt in range(2):
                try:
                    result = await send_one(group_id, text, entities, media_src, attributes)
                    # Reuse the userbot's own uploaded media for the remaining targets.
                    if has_media and isinstance(media_src, str) and getattr(result, "media", None):
                        media_src = result.media
                    delivered = True
                    break
                except (FloodWaitError, SlowModeWaitError) as e:
                    wait = int(getattr(e, "seconds", 0) or 0)
                    logger.warning("Wait of %ss requested for group %s (attempt %s)", wait, group_id, attempt + 1)
                    if attempt == 1 or wait > MAX_FLOOD_WAIT:
                        break
                    await asyncio.sleep(wait + 1)
                except Exception as e:
                    logger.error("Failed to send to group %s: %s: %s", group_id, type(e).__name__, e)
                    break
            if delivered:
                sent += 1
                await asyncio.sleep(2)
            else:
                failed += 1
                await asyncio.sleep(1)

            filled = round(index / total * 8)
            if filled != last_filled and index != total:
                last_filled = filled
                try:
                    await status.edit(progress_text(index, total))
                except Exception:
                    pass
    finally:
        if tmp_dir:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    last_post_time = time.time()
    await status.edit(
        f"{to_bold('Done')} ✅\n\n"
        f"{to_bold('Your post is on its way.')}\n"
        f"{to_bold('Next request available in 1 hour.')}\n\n"
        f"{to_bold('Report')}\n"
        f"{to_bold('Sent')}: {sent}  ·  {to_bold('Failed')}: {failed}"
    )


async def configure_telegram_menu():
    """Set Telegram's native Menu button and role-specific command lists."""
    user_commands = [
        types.BotCommand(command="start", description="Open the main menu"),
        types.BotCommand(command="post", description="Start a broadcast"),
        types.BotCommand(command="help", description="View usage instructions"),
        types.BotCommand(command="id", description="Show your Telegram ID"),
    ]
    admin_commands = user_commands + [
        types.BotCommand(command="groups", description="Manage target groups"),
        types.BotCommand(command="stats", description="View bot statistics"),
        types.BotCommand(command="users", description="View recorded users"),
        types.BotCommand(command="approve", description="Approve a user by ID"),
        types.BotCommand(command="deny", description="Clear an access request"),
        types.BotCommand(command="ban", description="Ban a user by ID"),
        types.BotCommand(command="unban", description="Unban a user by ID"),
        types.BotCommand(command="find", description="Search a user by ID"),
        types.BotCommand(command="accesshelp", description="Access control commands"),
        types.BotCommand(command="dbstatus", description="Check Firebase connection"),
    ]

    # Regular approved users see only regular-user commands.
    await bot(functions.bots.SetBotCommandsRequest(
        scope=types.BotCommandScopeDefault(),
        lang_code="",
        commands=user_commands
    ))

    # Only the owner's private chat receives the admin command list.
    admin_peer = await bot.get_input_entity(ADMIN_ID)
    await bot(functions.bots.SetBotCommandsRequest(
        scope=types.BotCommandScopePeer(peer=admin_peer),
        lang_code="",
        commands=admin_commands
    ))

    # Make Telegram's bottom "Menu" button open the native command list.
    await bot(functions.bots.SetBotMenuButtonRequest(
        user_id=types.InputUserEmpty(),
        button=types.BotMenuButtonCommands()
    ))
    logger.info("Telegram native Menu button and role-specific commands configured.")


async def main():
    logger.info("Starting JisanV1...")
    await start_dummy_server()
    await userbot.start()
    await bot.start(bot_token=BOT_TOKEN)
    try:
        await configure_telegram_menu()
    except Exception:
        logger.exception('Could not configure Telegram native menu/commands')
    logger.info("JisanV1 is online. Firebase=%s", firebase_ready)
    await asyncio.gather(userbot.run_until_disconnected(), bot.run_until_disconnected())

if __name__ == "__main__":
    asyncio.run(main())
