import os
import asyncio
import logging
import time
from telethon import TelegramClient, events
from telethon.sessions import StringSession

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

# Telethon Clients
userbot = TelegramClient(StringSession(SESSION_STRING), API_ID, API_HASH)
bot = TelegramClient('bot_session', API_ID, API_HASH)

@bot.on(events.NewMessage(pattern=r'^/start'))
async def start_handler(event):
    bot_users.add(event.sender_id)
    await event.reply(
        "👋 **Telegram Broadcast Bot**\n\n"
        "Commands:\n"
        "• `/post` - Broadcast a message to all groups (1 hour cooldown)\n"
        "• `/stats` - View bot statistics (Admin only)\n"
        "• `/help` - Show help message"
    )

@bot.on(events.NewMessage(pattern=r'^/help'))
async def help_handler(event):
    await event.reply(
        "📚 **Help & Instructions**\n\n"
        "1. Send `/post` to start broadcasting.\n"
        "2. If 1 hour cooldown is clear, send your message (text, image, or video).\n"
        "3. The bot will automatically post it to all joined groups."
    )

@bot.on(events.NewMessage(pattern=r'^/stats'))
async def stats_handler(event):
    if event.sender_id != ADMIN_ID:
        await event.reply("❌ Unauthorized. Admin only.")
        return
    await event.reply(f"📊 **Bot Statistics**\n\n• Total unique users: `{len(bot_users)}`")

@bot.on(events.NewMessage(pattern=r'^/post'))
async def post_handler(event):
    global last_post_time
    user_id = event.sender_id
    bot_users.add(user_id)

    current_time = time.time()
    elapsed = current_time - last_post_time

    # Global 1-Hour Cooldown Check
    if elapsed < COOLDOWN_TIME:
        remaining = int(COOLDOWN_TIME - elapsed)
        mins, secs = remaining // 60, remaining % 60
        await event.reply(f"⏳ **Cooldown Active!**\n\nPlease wait **{mins}m {secs}s** before next broadcast.")
        return

    waiting_users.add(user_id)
    await event.reply("📨 **Ready to Broadcast**\n\nPlease send or forward the message (text, photo, video) you want to broadcast now:")

@bot.on(events.NewMessage)
async def content_handler(event):
    global last_post_time
    user_id = event.sender_id

    if user_id in waiting_users:
        if event.text and event.text.startswith('/'):
            return

        waiting_users.remove(user_id)
        processing_msg = await event.reply("⏳ Processing... Broadcasting to all groups...")

        try:
            dialogs = await userbot.get_dialogs()
            group_dialogs = [d for d in dialogs if d.is_group]

            success_count = 0
            failed_count = 0

            for dialog in group_dialogs:
                try:
                    # Directly send the content using userbot
                    await userbot.send_message(dialog.id, event.message)
                    success_count += 1
                    await asyncio.sleep(2)  # Anti-spam delay
                except Exception as e:
                    failed_count += 1
                    logger.error(f"Failed to post to {dialog.title}: {str(e)}")
                    await asyncio.sleep(1)

            last_post_time = time.time()  # Update global timer

            await processing_msg.edit(
                f"✅ **Broadcast Complete**\n\n"
                f"📊 Results:\n"
                f"• **Successful**: {success_count} groups\n"
                f"• **Failed**: {failed_count} groups\n\n"
                f"⏱️ Next broadcast available in 1 hour."
            )

        except Exception as e:
            logger.error(f"Broadcast error: {str(e)}")
            await processing_msg.edit(f"❌ **Error:** `{str(e)[:100]}`")

async def main():
    logger.info("Starting Telegram Userbot + Controller Bot...")
    await userbot.start()
    await bot.start(bot_token=BOT_TOKEN)
    logger.info("🚀 Both clients are active!")
    await asyncio.gather(
        userbot.run_until_disconnected(),
        bot.run_until_disconnected()
    )

if __name__ == '__main__':
    asyncio.run(main())
        
