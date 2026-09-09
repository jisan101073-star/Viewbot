import os
import asyncio
import logging
import time
import json
from telethon import TelegramClient, events, Button
from telethon.sessions import StringSession
from aiohttp import web

# Logging Setup
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# Environment Variables
API_ID = int(os.environ.get("API_ID"))
API_HASH = os.environ.get("API_HASH")
SESSION_STRING = os.environ.get("SESSION_STRING")
BOT_TOKEN = os.environ.get("BOT_TOKEN")
ADMIN_ID = int(os.environ.get("ADMIN_ID"))

COOLDOWN_TIME = 3600  # 1 hour in seconds
last_post_time = 0
waiting_users = set()
bot_users = set()

# Selected Groups File
GROUPS_FILE = "selected_groups.json"

def load_selected_groups():
    if os.path.exists(GROUPS_FILE):
        try:
            with open(GROUPS_FILE, "r") as f:
                return set(json.load(f))
        except Exception:
            return set()
    return set()

def save_selected_groups(groups_set):
    try:
        with open(GROUPS_FILE, "w") as f:
            json.dump(list(groups_set), f)
    except Exception as e:
        logger.error(f"Failed to save groups: {e}")

selected_groups = load_selected_groups()

# Telethon Clients
userbot = TelegramClient(StringSession(SESSION_STRING), API_ID, API_HASH)
bot = TelegramClient('bot_session', API_ID, API_HASH)

# Dummy Web Server to satisfy Render Web Service Port check
async def handle(request):
    return web.Response(text="JisanV1 Engine is Alive!")

async def start_dummy_server():
    app = web.Application()
    app.router.add_get('/', handle)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", 8080))
    site = web.TCPSite(runner, '0.0.0.0', port)
    await site.start()
    logger.info(f"Dummy Web Server running on port {port}")

@bot.on(events.NewMessage(pattern=r'^/start'))
async def start_handler(event):
    bot_users.add(event.sender_id)
    await event.reply(
        "🏴‍☠️ **Welcome to JisanV1_Bot!** 🩸\n\n"
        "👑 *The official View & Engagement automation bot by Jisan Brand.*\n\n"
        "⚡ **Available Commands:**\n"
        "• `/post` — Broadcast message to your target groups (1 hour cooldown)\n"
        "• `/groups` — Select/Manage target groups for broadcast\n"
        "• `/stats` — View total bot active users (Admin only)\n"
        "• `/help` — How to use this bot\n\n"
        "🎯 Send `/groups` first to select your target groups!"
    )

@bot.on(events.NewMessage(pattern=r'^/help'))
async def help_handler(event):
    bot_users.add(event.sender_id)
    await event.reply(
        "📚 **Help & Instructions** ⚔️\n\n"
        "1. First, send `/groups` to select which groups to target.\n"
        "2. Click on the group buttons to turn them **✅ ON** or **❌ OFF**.\n"
        "3. Send `/post` command to initiate broadcast.\n"
        "4. Send your content (Text, Photo, or Video) to push to target groups."
    )

@bot.on(events.NewMessage(pattern=r'^/groups'))
async def groups_manager(event):
    if event.sender_id != ADMIN_ID:
        await event.reply("❌ **Unauthorized Access! Only Admin can manage target groups.**")
        return

    msg = await event.reply("⏳ **Fetching joined groups from Userbot...**")
    try:
        dialogs = await userbot.get_dialogs()
        group_dialogs = [d for d in dialogs if d.is_group]

        if not group_dialogs:
            await msg.edit("❌ **No groups found in your Userbot account!**")
            return

        buttons = []
        for g in group_dialogs:
            is_active = g.id in selected_groups
            status_symbol = "✅" if is_active else "❌"
            button_text = f"{status_symbol} {g.title[:25]}"
            buttons.append([Button.inline(button_text, data=f"toggle_{g.id}")])

        buttons.append([Button.inline("💾 Save & Close", data="close_groups")])

        await msg.edit(
            "⚙️ **Target Group Selection** ⚔️\n\n"
            "Click a button to toggle target status:\n"
            "• **✅** = Post will be sent here\n"
            "• **❌** = Post will NOT be sent here",
            buttons=buttons
        )

    except Exception as e:
        logger.error(f"Error fetching groups: {str(e)}")
        await msg.edit(f"❌ **Error fetching groups:** `{str(e)[:100]}`")

@bot.on(events.CallbackQuery(pattern=r'^toggle_(-?\d+)'))
async def toggle_group_callback(event):
    if event.sender_id != ADMIN_ID:
        await event.answer("❌ Admin only action!", alert=True)
        return

    group_id = int(event.data_match.group(1))

    if group_id in selected_groups:
        selected_groups.remove(group_id)
    else:
        selected_groups.add(group_id)

    save_selected_groups(selected_groups)

    try:
        dialogs = await userbot.get_dialogs()
        group_dialogs = [d for d in dialogs if d.is_group]

        buttons = []
        for g in group_dialogs:
            is_active = g.id in selected_groups
            status_symbol = "✅" if is_active else "❌"
            button_text = f"{status_symbol} {g.title[:25]}"
            buttons.append([Button.inline(button_text, data=f"toggle_{g.id}")])

        buttons.append([Button.inline("💾 Save & Close", data="close_groups")])

        await event.edit("⚙️ **Target Group Selection** ⚔️\n\nClick a button to toggle target status:", buttons=buttons)
        await event.answer("Updated!")
    except Exception as e:
        logger.error(f"Failed to update keyboard: {e}")

@bot.on(events.CallbackQuery(pattern=r'^close_groups$'))
async def close_groups_callback(event):
    await event.edit(f"✅ **Target Groups Saved!**\n\n🎯 Total selected groups: `{len(selected_groups)}`\n\nYou can now run `/post` to broadcast.")

@bot.on(events.NewMessage(pattern=r'^/stats'))
async def stats_handler(event):
    if event.sender_id != ADMIN_ID:
        await event.reply("❌ **Unauthorized Access! Admin command only.**")
        return
    await event.reply(
        f"📊 **JisanV1 Engine Statistics** 💀\n\n"
        f"👥 Total unique bot users: `{len(bot_users)}`\n"
        f"🎯 Active target groups set: `{len(selected_groups)}`"
    )

@bot.on(events.NewMessage(pattern=r'^/post'))
async def post_handler(event):
    global last_post_time
    user_id = event.sender_id
    bot_users.add(user_id)

    if not selected_groups:
        await event.reply("❌ **No target groups selected!**\n\nPlease run `/groups` first to select where you want to broadcast.")
        return

    current_time = time.time()
    elapsed = current_time - last_post_time

    if elapsed < COOLDOWN_TIME:
        remaining = int(COOLDOWN_TIME - elapsed)
        mins, secs = remaining // 60, remaining % 60
        await event.reply(f"⏳ **Cooldown Active!** ☠️\n\nPlease wait **{mins}m {secs}s** before next broadcast.")
        return

    waiting_users.add(user_id)
    await event.reply(f"📨 **Ready for Broadcast Execution** ⚔️\n\n🎯 Target Groups: **{len(selected_groups)}**\nSend/forward your message (Text, Photo, or Video) now:")

@bot.on(events.NewMessage)
async def content_handler(event):
    global last_post_time
    user_id = event.sender_id

    if user_id in waiting_users:
        if event.text and event.text.startswith('/'):
            return

        waiting_users.remove(user_id)
        processing_msg = await event.reply("⏳ **Processing... Initiating targeted broadcast...** 💣")

        success_count = 0
        failed_count = 0

        for group_id in list(selected_groups):
            try:
                await userbot.send_message(group_id, event.message)
                success_count += 1
                await asyncio.sleep(2)
            except Exception as e:
                failed_count += 1
                logger.error(f"Failed to post to group {group_id}: {str(e)}")
                await asyncio.sleep(1)

        last_post_time = time.time()

        await processing_msg.edit(
            f"✅ **Targeted Broadcast Complete** 🩸\n\n"
            f"📊 **Summary:**\n"
            f"• **Successful**: {success_count} groups ⚡\n"
            f"• **Failed**: {failed_count} groups ❌\n\n"
            f"⏱️ Next broadcast system reset in 1 hour."
        )

async def main():
    logger.info("Starting JisanV1 Engine (Telegram Userbot + Controller Bot)...")
    await start_dummy_server()
    await userbot.start()
    await bot.start(bot_token=BOT_TOKEN)
    logger.info("🚀 JisanV1 Engine is Online!")
    await asyncio.gather(
        userbot.run_until_disconnected(),
        bot.run_until_disconnected()
    )

if __name__ == '__main__':
    asyncio.run(main())
            
