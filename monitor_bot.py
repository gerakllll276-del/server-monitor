import asyncio
import time
import subprocess
import psutil
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.types import ReplyKeyboardMarkup, KeyboardButton
from config import BOT_TOKEN, ADMIN_ID

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

kb = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="📊 Системный монитор"), KeyboardButton(text="⚙️ Статус служб")],
        [KeyboardButton(text="🔄 Перезапустить X-UI")]
    ],
    resize_keyboard=True
)

def get_uptime():
    sec = int(time.time() - psutil.boot_time())
    d, rem = divmod(sec, 86400)
    h, rem = divmod(rem, 3600)
    m, _ = divmod(rem, 60)
    return f"{d}д {h}ч {m}м"

def check_service(name):
    res = subprocess.run(["systemctl", "is-active", name], capture_output=True, text=True)
    return "✅ Работает" if res.stdout.strip() == "active" else "❌ Остановлен"

@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    if message.from_user.id != ADMIN_ID:
        return
    await message.answer("👋 Привет! Панель мониторинга сервера готова.", reply_markup=kb)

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
    text = (
        f"⚙️ **Состояние служб сервера:**\n\n"
        f"• **3X-UI панель:** {check_service('x-ui')}\n"
        f"• **AdGuard Home:** {check_service('AdGuardHome')}"
    )
    await message.answer(text, parse_mode="Markdown")

@dp.message(F.text == "🔄 Перезапустить X-UI")
async def restart_xui(message: types.Message):
    if message.from_user.id != ADMIN_ID:
        return
    subprocess.run(["systemctl", "restart", "x-ui"])
    await message.answer("🔄 Служба **3X-UI** успешно перезапущена!", parse_mode="Markdown")

async def main():
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
