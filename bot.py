import asyncio
import json
import logging
import re
import sqlite3
from pathlib import Path

from telethon import TelegramClient, events
from telethon.tl.functions.channels import EditBannedRequest
from telethon.tl.types import ChatBannedRights


# ==========================================
# BOT CONFIGURATION
# ==========================================

API_ID = 30622452
API_HASH = "0731601de4e00df208ed51823bd70ead"
BOT_TOKEN = "8215210952:AAE0MVOlPdSDO7GGw1Slu0ZjRreNDzQcKJc"
OWNER_ID = 5761109431

SESSION_NAME = "thuya_bot_session"

DEFAULT_ADMINS = {
    OWNER_ID,
    7854564124,
}


# ==========================================
# COMMAND CONFIGURATION
# ==========================================

TRIG_AUTO_DELETE = "ဖျက်"
TRIG_STOP_AUTO_DELETE = "ဖျက်တာရပ်"

TRIG_START_MENTION = "ကိုက်လေ"
TRIG_STOP_MENTION = "Okay"

TRIG_START_REPLY = "Mal"
TRIG_STOP_REPLY = "Flm"

CMD_ADD_MENTION_MSG = "/addmentionmsg"
CMD_ADD_REPLY = "/addreply"
CMD_SAVE_SESSION = "save"

CMD_LIST_MENTION_MSG = "/listmentionmsg"
CMD_DEL_MENTION_MSG = "/delmentionmsg"

CMD_LIST_REPLY = "/listreply"
CMD_DEL_REPLY = "/delreply"

CMD_SET_MENTION_DELAY = "/setmentiondelay"
CMD_SET_REPLY_DELAY = "/setreplydelay"

CMD_MASS_REMOVE = "/ဖယ်ရှား"

CMD_GET_ID = "/getid"
CMD_STATUS = "/status"
CMD_HELP = "/help"

CMD_ADD_ADMIN = "/addadmin"
CMD_REMOVE_ADMIN = "/removeadmin"
CMD_LIST_ADMINS = "/listadmins"
CMD_STOP_BOT = "/stopbot"
CMD_START_BOT = "/startbot"


# ==========================================
# LOGGING
# ==========================================

logging.basicConfig(
    format="[%(asctime)s] [%(levelname)s] %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("ThuYaBot")


# ==========================================
# TELEGRAM BOT CLIENT
# ==========================================

bot = TelegramClient(SESSION_NAME, API_ID, API_HASH)


# ==========================================
# DATABASE
# ==========================================

DB_PATH = Path("thuya_bot_data.db")


class BotDatabase:
    def __init__(self, db_file=DB_PATH):
        self.conn = sqlite3.connect(db_file, check_same_thread=False, timeout=30)
        self.conn.execute("PRAGMA busy_timeout = 30000")
        self.cursor = self.conn.cursor()
        self.create_tables()

    def create_tables(self):
        self.cursor.execute(
            "CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)"
        )
        self.cursor.execute(
            "CREATE TABLE IF NOT EXISTS admins (user_id INTEGER PRIMARY KEY)"
        )
        self.cursor.execute(
            "CREATE TABLE IF NOT EXISTS target_users (user_id INTEGER PRIMARY KEY)"
        )
        for adm in DEFAULT_ADMINS:
            self.cursor.execute(
                "INSERT OR IGNORE INTO admins (user_id) VALUES (?)",
                (adm,),
            )
        self.conn.commit()

    def set_setting(self, key, value):
        self.cursor.execute(
            "INSERT OR REPLACE INTO settings VALUES (?, ?)",
            (str(key), str(value)),
        )
        self.conn.commit()

    def get_setting(self, key, default=None):
        row = self.cursor.execute(
            "SELECT value FROM settings WHERE key = ?",
            (str(key),),
        ).fetchone()
        return row[0] if row else default

    def get_list_setting(self, key):
        raw = self.get_setting(key, "[]")
        try:
            data = json.loads(raw)
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def save_list_setting(self, key, items):
        self.set_setting(key, json.dumps(items, ensure_ascii=False))

    def get_admins(self):
        rows = self.cursor.execute("SELECT user_id FROM admins").fetchall()
        return {r[0] for r in rows}

    def add_admin(self, user_id):
        self.cursor.execute(
            "INSERT OR IGNORE INTO admins (user_id) VALUES (?)",
            (user_id,),
        )
        self.conn.commit()

    def remove_admin(self, user_id):
        if user_id == OWNER_ID:
            return False
        self.cursor.execute("DELETE FROM admins WHERE user_id = ?", (user_id,))
        self.conn.commit()
        return self.cursor.rowcount > 0

    def add_target_user(self, user_id):
        self.cursor.execute(
            "INSERT OR IGNORE INTO target_users (user_id) VALUES (?)",
            (user_id,),
        )
        self.conn.commit()

    def remove_target_user(self, user_id):
        self.cursor.execute(
            "DELETE FROM target_users WHERE user_id = ?",
            (user_id,),
        )
        self.conn.commit()

    def is_target_user(self, user_id):
        row = self.cursor.execute(
            "SELECT user_id FROM target_users WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        return row is not None


db = BotDatabase()


def is_admin(user_id):
    return user_id in db.get_admins()


# ==========================================
# RUNTIME STATE
# ==========================================

active_mention_tasks = {}
active_delete_targets = {}
active_debounce_tasks = {}
active_batch_sessions = {}
reply_indices = {}

bot_active_state = db.get_setting("bot_active", "True") == "True"


# ==========================================
# HELPERS
# ==========================================

async def send_control_response(event, message, sender_user=None):
    sender_id = event.sender_id
    try:
        await bot.send_message(sender_id, message)
    except Exception as e:
        logger.warning(f"Cannot DM admin {sender_id} (start bot first): {e}")
        await event.reply(message)

    if sender_user and sender_user.id != OWNER_ID:
        name = getattr(sender_user, "first_name", "Admin")
        username = f"@{sender_user.username}" if sender_user.username else "No Username"
        alert = (
            "🚨 **ADMIN ACTIVITY ALERT**\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"• Admin: {name}\n"
            f"• ID: `{sender_user.id}`\n"
            f"• Username: {username}\n"
            f"• Command: `{event.raw_text}`\n"
            f"• Chat ID: `{event.chat_id}`"
        )
        try:
            await bot.send_message(OWNER_ID, alert)
        except Exception as e:
            logger.error(f"Owner alert error: {e}")


# ==========================================
# 1. AUTO-DELETE
# ==========================================

@bot.on(events.NewMessage(incoming=True))
async def auto_delete_listener(event):
    if not bot_active_state:
        return
    sender_id = event.sender_id
    targets = active_delete_targets.get(event.chat_id)
    if sender_id and targets and sender_id in targets:
        try:
            await event.delete()
        except Exception as e:
            logger.error(f"Delete failed: {e}")


# ==========================================
# 2. AUTO-REPLY (Mal / Flm)
# ==========================================

@bot.on(events.NewMessage(incoming=True))
async def auto_reply_listener(event):
    if not bot_active_state or event.out:
        return
    sender_id = event.sender_id
    if not sender_id or is_admin(sender_id):
        return

    sender = await event.get_sender()
    if sender and getattr(sender, "bot", False):
        return

    if not db.is_target_user(sender_id):
        return

    key = (event.chat_id, sender_id)
    existing = active_debounce_tasks.get(key)
    if existing and not existing.done():
        return

    active_debounce_tasks[key] = asyncio.create_task(debounce_and_reply(event, sender_id, key))


async def debounce_and_reply(event, sender_id, key):
    msg_id = event.id
    try:
        delay = float(db.get_setting("reply_delay", "2.0"))
        if delay > 0:
            async with bot.action(event.chat_id, "typing"):
                await asyncio.sleep(delay)

        msgs = db.get_list_setting("reply_msgs") or [
            "ဟုတ်ကဲ့ ဆက်ပြောပါ...",
            "အာ ရတယ်လေ၊ ဆက်စဉ်းစားကြည့်ဦးမယ်။",
        ]
        idx = reply_indices.get(sender_id, 0) % len(msgs)
        reply_indices[sender_id] = idx + 1

        await bot.send_message(event.chat_id, msgs[idx], reply_to=msg_id)
    except Exception as e:
        logger.error(f"Auto-reply error: {e}")
    finally:
        if active_debounce_tasks.get(key) is asyncio.current_task():
            del active_debounce_tasks[key]


# ==========================================
# 3. ADMIN COMMANDS & BATCH MODE
# ==========================================

@bot.on(events.NewMessage(incoming=True))
async def admin_command_handler(event):
    global bot_active_state

    sender_id = event.sender_id
    if not sender_id or not is_admin(sender_id):
        return

    text = (event.raw_text or "").strip()
    if not text:
        return

    sender_user = await event.get_sender()

    # Batch Session
    if sender_id in active_batch_sessions:
        mode = active_batch_sessions[sender_id]
        key = "reply_msgs" if mode == "reply" else "mention_msgs"
        if text.lower() == CMD_SAVE_SESSION:
            active_batch_sessions.pop(sender_id, None)
            total = len(db.get_list_setting(key))
            await send_control_response(event, f"✅ Saved `{key}` ({total} items).", sender_user)
            return
        msgs = db.get_list_setting(key)
        msgs.append(text)
        db.save_list_setting(key, msgs)
        await send_control_response(event, f"➕ Queued ({len(msgs)}). Send next or type `save`.", sender_user)
        return

    # Bot On / Off
    if text == CMD_STOP_BOT:
        bot_active_state = False
        db.set_setting("bot_active", "False")
        await send_control_response(event, "🔴 ThuYa Bot stopped.", sender_user)
        return

    if text == CMD_START_BOT:
        bot_active_state = True
        db.set_setting("bot_active", "True")
        await send_control_response(event, "🟢 ThuYa Bot started.", sender_user)
        return

    if not bot_active_state:
        return

    # Stop Mentions
    if text == TRIG_STOP_MENTION:
        if active_mention_tasks:
            for task in active_mention_tasks.values():
                task.cancel()
            active_mention_tasks.clear()
            await send_control_response(event, "🛑 Stopped all active mentions.", sender_user)
        else:
            await send_control_response(event, "ℹ️ No active mentions.", sender_user)
        return

    # Batch Starters
    if text == CMD_ADD_REPLY:
        active_batch_sessions[sender_id] = "reply"
        await send_control_response(event, "📥 Reply Batch Mode ON. Send lines, then `save`.", sender_user)
        return

    if text == CMD_ADD_MENTION_MSG:
        active_batch_sessions[sender_id] = "mention"
        await send_control_response(event, "📥 Mention Batch Mode ON. Send lines, then `save`.", sender_user)
        return

    # Owner Admin Management
    if text.startswith(CMD_ADD_ADMIN):
        if sender_id != OWNER_ID:
            await send_control_response(event, "⚠️ Owner သာ Admin ထည့်နိုင်ပါသည်။", sender_user)
            return
        parts = text.split()
        if len(parts) > 1 and parts[1].isdigit():
            db.add_admin(int(parts[1]))
            await send_control_response(event, f"✅ Added admin `{parts[1]}`.", sender_user)
        else:
            await send_control_response(event, "⚠️ Usage: `/addadmin <user_id>`", sender_user)
        return

    if text.startswith(CMD_REMOVE_ADMIN):
        if sender_id != OWNER_ID:
            await send_control_response(event, "⚠️ Owner သာ Admin ဖယ်ရှားနိုင်ပါသည်။", sender_user)
            return
        parts = text.split()
        if len(parts) > 1 and parts[1].isdigit():
            ok = db.remove_admin(int(parts[1]))
            msg = f"🗑️ Removed admin `{parts[1]}`." if ok else "⚠️ Cannot remove owner or not found."
            await send_control_response(event, msg, sender_user)
        else:
            await send_control_response(event, "⚠️ Usage: `/removeadmin <user_id>`", sender_user)
        return

    if text == CMD_LIST_ADMINS:
        lines = [
            f"👑 Owner: `{a}`" if a == OWNER_ID else f"🛡️ Admin: `{a}`"
            for a in sorted(db.get_admins())
        ]
        await send_control_response(event, "👥 **Admins**\n\n" + "\n".join(lines), sender_user)
        return

    # Delays
    if text.startswith(CMD_SET_MENTION_DELAY):
        parts = text.split()
        if len(parts) > 1:
            try:
                val = float(parts[1])
                db.set_setting("mention_delay", str(val))
                await send_control_response(event, f"⏱️ Mention delay: {val}s", sender_user)
            except ValueError:
                await send_control_response(event, "⚠️ Invalid number.", sender_user)
        return

    if text.startswith(CMD_SET_REPLY_DELAY):
        parts = text.split()
        if len(parts) > 1:
            try:
                val = float(parts[1])
                db.set_setting("reply_delay", str(val))
                await send_control_response(event, f"⏱️ Reply delay: {val}s", sender_user)
            except ValueError:
                await send_control_response(event, "⚠️ Invalid number.", sender_user)
        return

    # Auto-delete Targets
    if text == TRIG_AUTO_DELETE:
        reply = await event.get_reply_message()
        if reply and reply.sender_id:
            active_delete_targets.setdefault(event.chat_id, set()).add(reply.sender_id)
            await send_control_response(event, f"🗑️ Auto-delete ON for `{reply.sender_id}`.", sender_user)
        else:
            await send_control_response(event, "⚠️ Reply to a user's message with `ဖျက်`.", sender_user)
        return

    if text == TRIG_STOP_AUTO_DELETE:
        reply = await event.get_reply_message()
        targets = active_delete_targets.get(event.chat_id)
        if reply and reply.sender_id and targets:
            targets.discard(reply.sender_id)
            await send_control_response(event, f"🛑 Auto-delete OFF for `{reply.sender_id}`.", sender_user)
        elif targets is not None:
            targets.clear()
            await send_control_response(event, "🛑 Cleared auto-delete targets in this chat.", sender_user)
        return

    # Mention Start
    if text.startswith(TRIG_START_MENTION):
        target_user = None
        reply = await event.get_reply_message()
        if reply and reply.sender_id:
            target_user = await reply.get_sender()
        else:
            parts = text.split()
            if len(parts) > 1 and parts[1].isdigit():
                try:
                    target_user = await bot.get_entity(int(parts[1]))
                except Exception:
                    target_user = None

        if not target_user:
            await send_control_response(event, "⚠️ Reply to user or use `ကိုက်လေ <user_id>`.", sender_user)
            return

        key = (event.chat_id, target_user.id)
        if key in active_mention_tasks and not active_mention_tasks[key].done():
            await send_control_response(event, "⚠️ Mention already active for this user.", sender_user)
            return

        msgs = db.get_list_setting("mention_msgs") or ["ဟေ့လူ စာပြန်ပါဦး။"]
        active_mention_tasks[key] = asyncio.create_task(run_mention_loop(event.chat_id, target_user, msgs))
        await send_control_response(event, f"🚀 Mention started for `{target_user.id}`.", sender_user)
        return

    # Mal / Flm
    if text == TRIG_START_REPLY:
        reply = await event.get_reply_message()
        if reply and reply.sender_id:
            db.add_target_user(reply.sender_id)
            await send_control_response(event, f"🤖 `Mal` ON for `{reply.sender_id}`.", sender_user)
        else:
            await send_control_response(event, "⚠️ Reply to user with `Mal`.", sender_user)
        return

    if text == TRIG_STOP_REPLY:
        reply = await event.get_reply_message()
        if reply and reply.sender_id:
            db.remove_target_user(reply.sender_id)
            await send_control_response(event, f"🛑 `Flm` OFF for `{reply.sender_id}`.", sender_user)
        else:
            await send_control_response(event, "⚠️ Reply to user with `Flm`.", sender_user)
        return

    # List / Delete Messages
    if text == CMD_LIST_MENTION_MSG:
        msgs = db.get_list_setting("mention_msgs")
        body = "\n".join(f"{i+1}. {m}" for i, m in enumerate(msgs)) or "Empty"
        await send_control_response(event, "📜 **Mention Messages**\n\n" + body, sender_user)
        return

    m = re.match(r"^/delmentionmsg\s+(\d+)$", text)
    if m:
        idx = int(m.group(1)) - 1
        msgs = db.get_list_setting("mention_msgs")
        if 0 <= idx < len(msgs):
            removed = msgs.pop(idx)
            db.save_list_setting("mention_msgs", msgs)
            await send_control_response(event, f"🗑️ Removed: {removed}", sender_user)
        return

    if text == CMD_LIST_REPLY:
        msgs = db.get_list_setting("reply_msgs")
        body = "\n".join(f"{i+1}. {m}" for i, m in enumerate(msgs)) or "Empty"
        await send_control_response(event, "📜 **Reply Messages**\n\n" + body, sender_user)
        return

    m = re.match(r"^/delreply\s+(\d+)$", text)
    if m:
        idx = int(m.group(1)) - 1
        msgs = db.get_list_setting("reply_msgs")
        if 0 <= idx < len(msgs):
            removed = msgs.pop(idx)
            db.save_list_setting("reply_msgs", msgs)
            await send_control_response(event, f"🗑️ Removed: {removed}", sender_user)
        return

    # Group Mass Remove (Bot API ban rights required)
    if text.startswith(CMD_MASS_REMOVE):
        if not event.is_group:
            await send_control_response(event, "⚠️ Groups only.", sender_user)
            return
        mode = text.split()[1] if len(text.split()) > 1 else "all"
        admins = db.get_admins()
        rights = ChatBannedRights(until_date=None, view_messages=True)
        removed_count = 0
        try:
            async for user in bot.iter_participants(event.chat_id):
                if user.bot or user.id in admins:
                    continue
                if mode == "nophoto" and user.photo:
                    continue
                try:
                    await bot(EditBannedRequest(event.chat_id, user.id, rights))
                    removed_count += 1
                    await asyncio.sleep(1)
                except Exception:
                    pass
            await send_control_response(event, f"✅ Removed {removed_count} members.", sender_user)
        except Exception as e:
            await send_control_response(event, f"⚠️ Mass remove failed: {e}", sender_user)
        return

    # Info & Help
    if text == CMD_GET_ID:
        await send_control_response(event, f"🆔 Chat: `{event.chat_id}`\n👤 User: `{sender_id}`", sender_user)
        return

    if text == CMD_STATUS:
        await send_control_response(
            event,
            f"📊 **ThuYa Bot Status**\n"
            f"• Active: {bot_active_state}\n"
            f"• Mentions: {len(active_mention_tasks)}\n"
            f"• Owner: `{OWNER_ID}`\n"
            f"• Admins: {len(db.get_admins())}",
            sender_user,
        )
        return

    if text == CMD_HELP:
        help_text = (
            "⚡ **THUYA BOT (BOT API)**\n"
            "• `Mal` / `Flm` — Auto-reply target\n"
            "• `ကိုက်လေ` / `Okay` — Mention start / stop all\n"
            "• `ဖျက်` / `ဖျက်တာရပ်` — Auto-delete\n"
            "• `/addreply` / `/addmentionmsg` + `save`\n"
            "• `/listreply` / `/listmentionmsg` / `/delreply <n>` / `/delmentionmsg <n>`\n"
            "• `/setreplydelay <sec>` / `/setmentiondelay <sec>`\n"
            "• `/addadmin <id>` / `/removeadmin <id>` / `/listadmins`\n"
            "• `/ဖယ်ရှား [all|nophoto]` / `/status` / `/getid` / `/stopbot` / `/startbot`"
        )
        await send_control_response(event, help_text, sender_user)


# ==========================================
# BACKGROUND LOOP
# ==========================================

async def run_mention_loop(chat_id, target_user, messages):
    idx = 0
    name = getattr(target_user, "first_name", "User")
    try:
        while True:
            delay = float(db.get_setting("mention_delay", "5.0"))
            msg = messages[idx % len(messages)]
            idx += 1
            await bot.send_message(
                chat_id,
                f"[{name}](tg://user?id={target_user.id}) {msg}",
                parse_mode="markdown",
            )
            await asyncio.sleep(delay)
    except asyncio.CancelledError:
        pass
    except Exception as e:
        logger.error(f"Mention loop error: {e}")


# ==========================================
# MAIN
# ==========================================

async def main():
    if BOT_TOKEN == "YOUR_BOTFATHER_TOKEN_HERE":
        raise RuntimeError("Set BOT_TOKEN from @BotFather before running.")
    await bot.start(bot_token=BOT_TOKEN)
    me = await bot.get_me()
    logger.info(f"Bot online: @{me.username} ({me.id})")
    await bot.run_until_disconnected()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
