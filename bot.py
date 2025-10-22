# bot.py
# Telegram "Detox from Betting" self-help bot
# Features:
# - Daily check-in with inline buttons ✅/⚠️/❌ at a user-set time (default 21:30 Asia/Almaty)
# - Streak counter, 7/14/30-day stats, CSV export
# - Panic button with coping strategies
# - All data local in SQLite (no PII beyond chat_id)
#
# Run: BOT_TOKEN=123... python bot.py

import asyncio
import logging
import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, date, time
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandObject
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, FSInputFile
from aiogram.utils.keyboard import InlineKeyboardBuilder

DB_PATH = os.environ.get("DB_PATH", "detox.sqlite3")
BOT_TOKEN = os.environ.get("BOT_TOKEN")
DEFAULT_TZ = ZoneInfo(os.environ.get("TZ", "Asia/Almaty"))
DEFAULT_REMINDER = os.environ.get("REMINDER", "21:30")  # HH:MM in 24h

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("detox-bot")

if not BOT_TOKEN:
    raise RuntimeError("Please set BOT_TOKEN env var")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

# ------------------------ DB LAYER ------------------------

def ensure_db():
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users(
                chat_id INTEGER PRIMARY KEY,
                reminder_time TEXT NOT NULL,
                timezone TEXT NOT NULL DEFAULT 'Asia/Almaty',
                last_prompt_date TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS logs(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                dt TEXT NOT NULL,               -- ISO date e.g. 2025-10-23
                status TEXT NOT NULL,           -- 'clean' | 'urge' | 'relapse'
                notes TEXT
            )
        """)
        conn.commit()

def get_user(chat_id:int):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        row = conn.execute("SELECT chat_id, reminder_time, timezone, last_prompt_date FROM users WHERE chat_id=?",(chat_id,)).fetchone()
        return row

def upsert_user(chat_id:int, reminder_time:str, timezone:str="Asia/Almaty"):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute("""
            INSERT INTO users(chat_id, reminder_time, timezone) VALUES(?,?,?)
            ON CONFLICT(chat_id) DO UPDATE SET reminder_time=excluded.reminder_time, timezone=excluded.timezone
        """,(chat_id, reminder_time, timezone))
        conn.commit()

def set_last_prompt_date(chat_id:int, iso_date:str):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute("UPDATE users SET last_prompt_date=? WHERE chat_id=?", (iso_date, chat_id))
        conn.commit()

def all_users():
    with closing(sqlite3.connect(DB_PATH)) as conn:
        return list(conn.execute("SELECT chat_id, reminder_time, timezone, last_prompt_date FROM users"))

def upsert_log(chat_id:int, iso_date:str, status:str, notes:str|None):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        existing = conn.execute("SELECT id FROM logs WHERE chat_id=? AND dt=?", (chat_id, iso_date)).fetchone()
        if existing:
            conn.execute("UPDATE logs SET status=?, notes=? WHERE id=?", (status, notes, existing[0]))
        else:
            conn.execute("INSERT INTO logs(chat_id, dt, status, notes) VALUES(?,?,?,?)",(chat_id, iso_date, status, notes))
        conn.commit()

def get_logs(chat_id:int, days:int|None=None):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        if days:
            since = (date.today() - timedelta(days=days-1)).isoformat()
            rows = conn.execute("SELECT dt, status, COALESCE(notes,'') FROM logs WHERE chat_id=? AND dt>=? ORDER BY dt DESC", (chat_id, since)).fetchall()
        else:
            rows = conn.execute("SELECT dt, status, COALESCE(notes,'') FROM logs WHERE chat_id=? ORDER BY dt DESC", (chat_id,)).fetchall()
        return rows

def last_relapse_date(chat_id:int):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        row = conn.execute("SELECT dt FROM logs WHERE chat_id=? AND status='relapse' ORDER BY dt DESC LIMIT 1",(chat_id,)).fetchone()
        return row[0] if row else None

# ------------------------ UTILITIES ------------------------

def parse_hhmm(s:str)->time:
    try:
        hh, mm = s.strip().split(":")
        return time(hour=int(hh), minute=int(mm))
    except Exception:
        raise ValueError("Время должно быть в формате HH:MM, например 21:30")

def today_local(tz_name:str)->date:
    tz = ZoneInfo(tz_name) if tz_name else DEFAULT_TZ
    return datetime.now(tz).date()

async def send_prompt(chat_id:int):
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Чисто", callback_data="checkin:clean")
    kb.button(text="⚠️ Тяга, удержался", callback_data="checkin:urge")
    kb.button(text="❌ Срыв", callback_data="checkin:relapse")
    kb.adjust(3)
    text = (
        "Вечерняя проверка «Антизависимость»\n"
        "Как прошёл день?\n\n"
        "Нажмите кнопку и при желании добавьте заметку ответным сообщением."
    )
    await bot.send_message(chat_id, text, reply_markup=kb.as_markup())

# ------------------------ COMMANDS ------------------------

@dp.message(Command("start"))
async def cmd_start(message: Message):
    ensure_db()
    chat_id = message.chat.id
    # On /start register user with default reminder
    if not get_user(chat_id):
        upsert_user(chat_id, DEFAULT_REMINDER, "Asia/Almaty")
    await message.answer(
        "Привет! Это бот для детокса от ставок.\n"
        "Каждый вечер я буду спрашивать про ваш день и вести счётчик «чистоты».\n\n"
        f"Текущее время напоминания: {DEFAULT_REMINDER} (Asia/Almaty).\n"
        "Команды:\n"
        "/settime HH:MM — установить время напоминания\n"
        "/streak — текущая серия «чистых» дней\n"
        "/status [7|14|30] — сводка за период\n"
        "/export — экспорт CSV\n"
        "/panic — срочная помощь при тяге\n"
        "/help — все команды\n"
        "/privacy — как храню данные\n"
    )

@dp.message(Command("help"))
async def cmd_help(message: Message):
    await message.answer(
        "Команды:\n"
        "/settime HH:MM — установить время напоминания (по умолчанию 21:30)\n"
        "/streak — текущая серия «чистых» дней\n"
        "/status [7|14|30] — сводка за период (по умолчанию 14)\n"
        "/export — экспорт CSV журнала\n"
        "/panic — срочная помощь при тяге\n"
        "/privacy — о хранении данных\n"
    )

@dp.message(Command("privacy"))
async def cmd_privacy(message: Message):
    await message.answer(
        "Все данные хранятся ЛОКАЛЬНО в файле SQLite на сервере бота (detox.sqlite3).\n"
        "Собираю только chat_id, время напоминания и ваши отметки. Никаких имён/телефонов.\n"
        "Вы можете удалить файл на сервере — данные исчезнут."
    )

@dp.message(Command("settime"))
async def cmd_settime(message: Message, command: CommandObject):
    ensure_db()
    chat_id = message.chat.id
    args = (command.args or "").strip()
    try:
        t = parse_hhmm(args) if args else parse_hhmm(DEFAULT_REMINDER)
        upsert_user(chat_id, f"{t.hour:02d}:{t.minute:02d}")
        await message.answer(f"Готово. Буду напоминать в {t.hour:02d}:{t.minute:02d} (Asia/Almaty).")
    except Exception as e:
        await message.answer(str(e))

@dp.message(Command("status"))
async def cmd_status(message: Message, command: CommandObject):
    ensure_db()
    chat_id = message.chat.id
    n = 14
    if command.args:
        try:
            n = int(command.args.strip())
            n = max(1, min(60, n))
        except:
            pass
    rows = get_logs(chat_id, n)
    if not rows:
        await message.answer("Пока нет отметок. Нажимайте кнопки в ежедневном напоминании.")
        return
    symbols = {"clean":"✅", "urge":"⚠️", "relapse":"❌"}
    lines = [f"{dt}: {symbols.get(status,status)} {notes}".strip() for dt, status, notes in rows]
    await message.answer("Отчёт:\n" + "\n".join(lines))

@dp.message(Command("streak"))
async def cmd_streak(message: Message):
    ensure_db()
    chat_id = message.chat.id
    # streak = days since last relapse with continuous logs or today's clean/urge entries
    # We count consecutive days back until the first 'relapse' or missing day with no entry.
    rows = list(reversed(get_logs(chat_id)))  # oldest->newest
    today_iso = date.today().isoformat()
    # Build set of statuses by date
    by_day = {}
    for dt_iso, status, _ in rows:
        by_day[dt_iso] = status
    streak = 0
    cur = date.today()
    while True:
        d_iso = cur.isoformat()
        st = by_day.get(d_iso)
        if st is None:
            # no entry today: we still allow continuing if it's today and time hasn't come yet; otherwise break
            # We'll stop the streak when a previous day is missing
            if d_iso == today_iso:
                break
            else:
                break
        if st == "relapse":
            break
        streak += 1
        cur = cur - timedelta(days=1)
    await message.answer(f"Текущая серия «чистоты»: {streak} дн.")

@dp.message(Command("export"))
async def cmd_export(message: Message):
    ensure_db()
    chat_id = message.chat.id
    rows = get_logs(chat_id)
    if not rows:
        await message.answer("Пока нет данных для экспорта.")
        return
    path = f"export_{chat_id}.csv"
    with open(path, "w", encoding="utf-8") as f:
        f.write("date,status,notes\n")
        for dt_iso, status, notes in rows:
            f.write(f"{dt_iso},{status},{notes.replace(',', ';')}\n")
    await message.answer_document(FSInputFile(path))

@dp.message(Command("panic"))
async def cmd_panic(message: Message):
    await message.answer(
        "План на 5 минут при сильной тяге:\n"
        "1) 20 глубоких вдохов (4-4-6). \n"
        "2) Выйдите на 10-минутную прогулку. \n"
        "3) Напишите: «Что я получу через 24 часа, если сдержусь?» \n"
        "4) Позвоните/напишите надёжному человеку (или мне отметку «⚠️»). \n"
        "5) Вернитесь и сделайте 20 отжиманий/приседаний."
    )

@dp.callback_query(F.data.startswith("checkin:"))
async def handle_checkin(cb: CallbackQuery):
    ensure_db()
    chat_id = cb.message.chat.id
    status_key = cb.data.split(":")[1]
    status_map = {"clean":"✅ Чисто", "urge":"⚠️ Тяга, удержался", "relapse":"❌ Срыв"}
    tz_name = "Asia/Almaty"
    # fetch user timezone if needed later
    user = get_user(chat_id)
    if user and user[2]:
        tz_name = user[2]
    today = today_local(tz_name).isoformat()
    upsert_log(chat_id, today, status_key, None)
    await cb.answer("Отмечено")
    await cb.message.reply(f"Записал: {status_map.get(status_key,status_key)} — {today}.\n"
                           "Можно дописать комментарий отдельным сообщением.")

# Any text immediately after a check-in can be saved as note for today
@dp.message(F.text & ~F.text.startswith("/"))
async def handle_note(message: Message):
    ensure_db()
    chat_id = message.chat.id
    user = get_user(chat_id)
    if not user:
        return
    tz_name = user[2] or "Asia/Almaty"
    today = today_local(tz_name).isoformat()
    # append note to today's log if exists, else create with status 'urge' (neutral)
    with closing(sqlite3.connect(DB_PATH)) as conn:
        row = conn.execute("SELECT id, COALESCE(notes,'') FROM logs WHERE chat_id=? AND dt=?", (chat_id, today)).fetchone()
        if row:
            new_notes = (row[1] + " " + message.text).strip()
            conn.execute("UPDATE logs SET notes=? WHERE id=?", (new_notes, row[0]))
        else:
            conn.execute("INSERT INTO logs(chat_id, dt, status, notes) VALUES(?,?,?,?)", (chat_id, today, "urge", message.text))
        conn.commit()
    await message.reply("Заметку добавил.")

# ------------------------ SCHEDULER ------------------------

async def ticker():
    """Wake up every 60s and send prompts to users whose time matches and not yet sent today."""
    ensure_db()
    while True:
        try:
            for chat_id, reminder_time, tz_name, last_prompt in all_users():
                tz = ZoneInfo(tz_name or "Asia/Almaty")
                now = datetime.now(tz)
                hhmm = reminder_time or DEFAULT_REMINDER
                try:
                    hh, mm = hhmm.split(":")
                    target = time(hour=int(hh), minute=int(mm))
                except:
                    target = parse_hhmm(DEFAULT_REMINDER)
                # if same day but after reminder time and not prompted yet -> send
                today_iso = now.date().isoformat()
                already = (last_prompt == today_iso)
                if (now.time().hour == target.hour and now.time().minute == target.minute) and not already:
                    await send_prompt(chat_id)
                    set_last_prompt_date(chat_id, today_iso)
        except Exception as e:
            logger.exception("ticker error: %s", e)
        await asyncio.sleep(60)

async def main():
    ensure_db()
    # Start background ticker
    asyncio.create_task(ticker())
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
