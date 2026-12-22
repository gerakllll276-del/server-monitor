import asyncio
import json
import os
import time
import subprocess
from datetime import datetime, timedelta
import psutil
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import ReplyKeyboardMarkup, KeyboardButton, InlineKeyboardMarkup, InlineKeyboardButton
from config import BOT_TOKEN, ADMIN_ID

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
USERS_FILE = "/root/server_bot/users.json"

class Form(StatesGroup):
    add_name = State()

kb = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="📊 Системный монитор"), KeyboardButton(text="⚙️ Статус служб")],
        [KeyboardButton(text="👥 Пользователи"), KeyboardButton(text="🔄 Перезапустить X-UI")]
    ],
    resize_keyboard=True
)

def load_users():
    if not os.path.exists(USERS_FILE):
        return {}
    try:
        with open(USERS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

def save_users(data):
    with open(USERS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def get_uptime():
    sec = int(time.time() - psutil.boot_time())
    d, rem = divmod(sec, 86400)
    h, rem = divmod(rem, 3600)
    m, _ = divmod(rem, 60)
    return f"{d}д {h}ч {m}м"

def is_active(name):
    res = subprocess.run(["systemctl", "is-active", name], capture_output=True, text=True)
    return res.stdout.strip() == "active"

def format_users_text():
    users = load_users()
    if not users:
        return "👥 **Список пользователей пуст.**\nНажми кнопку ниже, чтобы добавить первого человека на 30 дней."
    now = datetime.now()
    lines = ["👥 **Учёт пользователей и сроков:**\n"]
    for idx, (name, exp_str) in enumerate(users.items(), 1):
        exp = datetime.strptime(exp_str, "%Y-%m-%d")
        days = (exp.date() - now.date()).days
        if days > 3:
            status = f"✅ осталось {days} дн. (до {exp_str})"
        elif days >= 0:
            status = f"⚠️ истекает через {days} дн. (до {exp_str})"
        else:
            status = f"❌ истёк {-days} дн. назад ({exp_str})"
        lines.append(f"{idx}. **{name}** — {status}")
    return "\n".join(lines)

def users_inline_kb():
    users = load_users()
    buttons = [[InlineKeyboardButton(text="➕ Добавить пользователя (+30 дн.)", callback_data="u_add")]]
    for name in users.keys():
        buttons.append([
            InlineKeyboardButton(text=f"⏳ +30д: {name}", callback_data=f"u_ext:{name}"),
            InlineKeyboardButton(text=f"🗑 {name}", callback_data=f"u_del:{name}")
        ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)

@dp.message(Command("start"))
async def cmd_start(message: types.Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    await state.clear()
    await message.answer("👋 Панель управления и авто-мониторинга активна!", reply_markup=kb)

@dp.message(F.text == "📊 Системный монитор")
async def sys_mon(message: types.Message):
    if message.from_user.id != ADMIN_ID:
        return
    cpu = psutil.cpu_percent(interval=0.5)
    ram = psutil.virtual_memory()
    disk = psutil.disk_usage("/")
    net = psutil.net_io_counters()
    text = (
        f"🖥 **Системный монитор сервера**\n\n"
        f"⚡ **ЦП (CPU):** `{cpu}%`\n"
        f"🧠 **Память (RAM):** `{ram.used // (1024**2)} МБ / {ram.total // (1024**2)} МБ ({ram.percent}%)`\n"
        f"💾 **Диск (/):** `{disk.used // (1024**3)} ГБ / {disk.total // (1024**3)} ГБ ({disk.percent}%)`\n"
        f"🌐 **Трафик с запуска:** ⬆️ `{net.bytes_sent / (1024**3):.2f} ГБ` | ⬇️ `{net.bytes_recv / (1024**3):.2f} ГБ`\n"
        f"⏱ **Аптайм:** `{get_uptime()}`"
    )
    await message.answer(text, parse_mode="Markdown")

@dp.message(F.text == "⚙️ Статус служб")
async def srv_status(message: types.Message):
    if message.from_user.id != ADMIN_ID:
        return
    s_xui = "✅ Работает" if is_active("x-ui") else "❌ Остановлен"
    s_adg = "✅ Работает" if is_active("AdGuardHome") else "❌ Остановлен"
    text = (
        f"⚙️ **Состояние служб сервера:**\n\n"
        f"• **3X-UI панель:** {s_xui}\n"
        f"• **AdGuard Home:** {s_adg}\n"
        f"• **Авто-контроль (Watchdog):** ✅ Включён (проверка каждую минуту)"
    )
    await message.answer(text, parse_mode="Markdown")

@dp.message(F.text == "🔄 Перезапустить X-UI")
async def restart_xui(message: types.Message):
    if message.from_user.id != ADMIN_ID:
        return
    subprocess.run(["systemctl", "restart", "x-ui"])
    await message.answer("🔄 Служба **3X-UI** успешно перезапущена!", parse_mode="Markdown")

@dp.message(F.text == "👥 Пользователи")
async def show_users(message: types.Message):
    if message.from_user.id != ADMIN_ID:
        return
    await message.answer(format_users_text(), reply_markup=users_inline_kb(), parse_mode="Markdown")

@dp.callback_query(F.data == "u_add")
async def cb_add_user(call: types.CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    await state.set_state(Form.add_name)
    await call.message.answer("✍️ Напиши имя или ник человека (например, `Брат` или `Вика`):", parse_mode="Markdown")
    await call.answer()

@dp.message(Form.add_name)
async def process_add_name(message: types.Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    name = message.text.strip()[:25]
    users = load_users()
    exp = (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d")
    users[name] = exp
    save_users(users)
    await state.clear()
    await message.answer(f"✅ Пользователь **{name}** добавлен до **{exp}**!", parse_mode="Markdown")
    await message.answer(format_users_text(), reply_markup=users_inline_kb(), parse_mode="Markdown")

@dp.callback_query(F.data.startswith("u_ext:"))
async def cb_ext_user(call: types.CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    name = call.data.split(":", 1)[1]
    users = load_users()
    if name in users:
        cur = datetime.strptime(users[name], "%Y-%m-%d")
        base = cur if cur > datetime.now() else datetime.now()
        new_exp = (base + timedelta(days=30)).strftime("%Y-%m-%d")
        users[name] = new_exp
        save_users(users)
        await call.answer(f"Продлено до {new_exp}!")
        await call.message.edit_text(format_users_text(), reply_markup=users_inline_kb(), parse_mode="Markdown")

@dp.callback_query(F.data.startswith("u_del:"))
async def cb_del_user(call: types.CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    name = call.data.split(":", 1)[1]
    users = load_users()
    if name in users:
        del users[name]
        save_users(users)
        await call.answer(f"Удалён: {name}")
        await call.message.edit_text(format_users_text(), reply_markup=users_inline_kb(), parse_mode="Markdown")

async def watchdog_task():
    alerts = {"x-ui": False, "AdGuardHome": False, "load": False}
    last_exp_check = ""
    while True:
        await asyncio.sleep(60)
        try:
            for srv in ("x-ui", "AdGuardHome"):
                ok = is_active(srv)
                if not ok and not alerts[srv]:
                    alerts[srv] = True
                    await bot.send_message(ADMIN_ID, f"🚨 **ВНИМАНИЕ!** Служба **{srv}** остановилась! Нажми «🔄 Перезапустить X-UI» или проверь сервер.", parse_mode="Markdown")
                elif ok and alerts[srv]:
                    alerts[srv] = False
                    await bot.send_message(ADMIN_ID, f"✅ Служба **{srv}** снова работает в штатном режиме.", parse_mode="Markdown")

            cpu = psutil.cpu_percent(interval=0.5)
            ram = psutil.virtual_memory().percent
            if (cpu > 85 or ram > 85) and not alerts["load"]:
                alerts["load"] = True
                await bot.send_message(ADMIN_ID, f"⚠️ **Высокая нагрузка на сервер!**\nЦП: `{cpu}%` | Память: `{ram}%`", parse_mode="Markdown")
            elif cpu < 70 and ram < 75 and alerts["load"]:
                alerts["load"] = False

            today = datetime.now().strftime("%Y-%m-%d")
            if datetime.now().hour == 12 and last_exp_check != today:
                last_exp_check = today
                users = load_users()
                now_d = datetime.now().date()
                expiring = []
                for name, exp_str in users.items():
                    days = (datetime.strptime(exp_str, "%Y-%m-%d").date() - now_d).days
                    if days <= 1:
                        expiring.append(f"• **{name}** (срок: `{exp_str}`)")
                if expiring:
                    await bot.send_message(ADMIN_ID, "⏰ **Напоминание по срокам доступа:**\n\n" + "\n".join(expiring), parse_mode="Markdown")
        except Exception:
            pass

async def main():
    asyncio.create_task(watchdog_task())
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
