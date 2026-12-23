import asyncio
import json
import os
import subprocess
import time
import uuid
from datetime import datetime, timedelta

import psutil
import requests
import urllib3
from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup

from config import ADMIN_ID, BOT_TOKEN, CP_LOGIN, CP_SECRET, SUB_URL, XUI_PASS, XUI_URL, XUI_USER

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
USERS_FILE = "/root/server_bot/users.json"
PENDING = {}

admin_kb = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="📊 Системный монитор"), KeyboardButton(text="👥 Пользователи")],
        [KeyboardButton(text="/profile")],
    ],
    resize_keyboard=True,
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


def xui_login():
    s = requests.Session()
    s.verify = False
    try:
        res = s.post(f"{XUI_URL}/login", data={"username": XUI_USER, "password": XUI_PASS}, timeout=5)
        if res.status_code == 200 and res.json().get("success"):
            return s
    except Exception:
        pass
    return None


def xui_sync_client(email, exp_date_str, sub_id, enable=True):
    s = xui_login()
    if not s:
        return False
    exp_ms = int((datetime.strptime(exp_date_str, "%Y-%m-%d") + timedelta(hours=23, minutes=59)).timestamp() * 1000)
    inbounds_res = s.get(f"{XUI_URL}/panel/api/inbounds/list", timeout=5).json()
    if not inbounds_res.get("success"):
        return False
    for ib in inbounds_res.get("obj", []):
        ib_id = ib["id"]
        settings = json.loads(ib["settings"])
        clients = settings.get("clients", [])
        found = next((c for c in clients if c.get("email") == email), None)
        if found:
            found["expiryTime"], found["enable"], found["subId"], found["limitIp"] = exp_ms, enable, sub_id, 1
            s.post(
                f"{XUI_URL}/panel/api/inbounds/updateClient/{found['id']}",
                json={"id": ib_id, "settings": json.dumps({"clients": [found]})},
                timeout=5,
            )
        elif enable:
            new_c = {
                "id": str(uuid.uuid4()),
                "flow": "xtls-rprx-vision" if str(ib.get("port")) == "443" else "",
                "email": email,
                "limitIp": 1,
                "totalGB": 0,
                "expiryTime": exp_ms,
                "enable": True,
                "tgId": "",
                "subId": sub_id,
            }
            s.post(
                f"{XUI_URL}/panel/api/inbounds/addClient",
                json={"id": ib_id, "settings": json.dumps({"clients": [new_c]})},
                timeout=5,
            )
    return True


def xui_get_traffic(email):
    s = xui_login()
    if not s:
        return 0.0
    try:
        res = s.get(f"{XUI_URL}/panel/api/inbounds/getClientTraffics/{email}", timeout=5).json()
        if res.get("success") and res.get("obj"):
            return (res["obj"].get("up", 0) + res["obj"].get("down", 0)) / (1024 ** 3)
    except Exception:
        pass
    return 0.0


def get_or_create_user(tg_id, username):
    users = load_users()
    uid = str(tg_id)
    if uid not in users:
        users[uid] = {
            "name": username or f"user_{uid[-4:]}",
            "email": f"tg_{uid}",
            "sub_id": uuid.uuid4().hex[:12],
            "start": datetime.now().strftime("%Y-%m-%d"),
            "exp": (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d"),
        }
        save_users(users)
    return users[uid]


def build_profile_text(uid, u):
    active = datetime.strptime(u["exp"], "%Y-%m-%d").date() >= datetime.now().date()
    st = f"✅ Активна (до {u['exp']})" if active else "❌ Не оплачена"
    tr = xui_get_traffic(u["email"])
    return (
        f"🪪 **ID:** `{uid}`\n"
        f"👤 **Профиль:** `{u['name']}`\n\n"
        f"ℹ️ **Информация о подписке:**\n"
        f"├ **Сервер:** Германия 🇩🇪 (High-Speed DNS / Reality)\n"
        f"├ **Тариф:** 30 дней — 50 ₽\n"
        f"├ **Статус:** {st}\n"
        f"├ **Дата начала:** {u['start']}\n"
        f"├ **Дата окончания:** {u['exp']}\n"
        f"└ **Лимит устройств:** 1 (привязка по IP)\n\n"
        f"📊 **Использование трафика:**\n"
        f"└ **Общий:** `{tr:.2f} ГБ` из ∞"
    )


def client_kb():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔌 Подключиться", callback_data="c_connect")],
            [InlineKeyboardButton(text="💳 Оплатить / Продлить (50 ₽)", callback_data="c_pay")],
            [InlineKeyboardButton(text="📖 Инструкция", callback_data="c_help")],
        ]
    )


def create_cp_invoice(uid):
    payload = {
        "auth_login": CP_LOGIN,
        "auth_secret": CP_SECRET,
        "amount": 50,
        "amount_currency": "RUB",
        "type": "purchase",
        "description": "House Cloud DNS — 30 дней",
        "lifetime": 60,
    }
    try:
        r = requests.post("https://crystalpay.io", json=payload, timeout=10).json()
        if not r.get("error"):
            PENDING[str(r["id"])] = str(uid)
            return r["url"]
    except Exception:
        pass
    return None


@dp.message(Command("profile"))
async def cmd_profile(message: types.Message):
    u = get_or_create_user(message.from_user.id, message.from_user.username or message.from_user.first_name)
    await message.answer(build_profile_text(message.from_user.id, u), reply_markup=client_kb(), parse_mode="Markdown")


@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    if message.from_user.id == ADMIN_ID:
        await message.answer("🖥 **Панель разработчика активна.**", reply_markup=admin_kb, parse_mode="Markdown")
        return
    u = get_or_create_user(message.from_user.id, message.from_user.username or message.from_user.first_name)
    await message.answer(build_profile_text(message.from_user.id, u), reply_markup=client_kb(), parse_mode="Markdown")


@dp.message(F.text == "👥 Пользователи")
async def adm_users(message: types.Message):
    if message.from_user.id != ADMIN_ID:
        return
    users = load_users()
    if not users:
        await message.answer("Список пользователей пока пуст.")
        return
    rows = []
    for uid, u in users.items():
        active = datetime.strptime(u["exp"], "%Y-%m-%d").date() >= datetime.now().date()
        icon = "🟢" if active else "🔴"
        rows.append([InlineKeyboardButton(text=f"{icon} {u['name']} (до {u['exp']})", callback_data=f"u_{uid}")])
    await message.answer(
        f"👥 **Пользователи ({len(users)}):**",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="Markdown",
    )


@dp.callback_query(F.data.startswith("u_"))
async def adm_user_card(call: types.CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    uid = call.data.replace("u_", "", 1)
    users = load_users()
    if uid not in users:
        return
    u = users[uid]
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="➕ Продлить на 30 дней", callback_data=f"add30_{uid}")],
            [InlineKeyboardButton(text="🚫 Отключить доступ", callback_data=f"ban_{uid}")],
            [InlineKeyboardButton(text="⬅️ К списку", callback_data="u_list")],
        ]
    )
    await call.message.edit_text(
        f"👤 **{u['name']}** (`{uid}`)\n📅 Подписка до: **{u['exp']}**\n🔑 SubID: `{u['sub_id']}`",
        reply_markup=kb,
        parse_mode="Markdown",
    )


@dp.callback_query(F.data == "u_list")
async def adm_u_list(call: types.CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    users = load_users()
    rows = [
        [
            InlineKeyboardButton(
                text=f"{'🟢' if datetime.strptime(u['exp'], '%Y-%m-%d').date() >= datetime.now().date() else '🔴'} {u['name']} (до {u['exp']})",
                callback_data=f"u_{uid}",
            )
        ]
        for uid, u in users.items()
    ]
    await call.message.edit_text(
        f"👥 **Пользователи ({len(users)}):**",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="Markdown",
    )


@dp.callback_query(F.data.startswith("add30_"))
async def adm_add30(call: types.CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    uid = call.data.replace("add30_", "", 1)
    users = load_users()
    if uid not in users:
        return
    cur = datetime.strptime(users[uid]["exp"], "%Y-%m-%d")
    if cur.date() < datetime.now().date():
        users[uid]["start"] = datetime.now().strftime("%Y-%m-%d")
    new_exp = ((cur if cur > datetime.now() else datetime.now()) + timedelta(days=30)).strftime("%Y-%m-%d")
    users[uid]["exp"] = new_exp
    save_users(users)
    synced = xui_sync_client(users[uid]["email"], new_exp, users[uid]["sub_id"], True)
    await call.answer(f"Продлено до {new_exp} ({'3X-UI OK' if synced else 'ошибка входа 3X-UI'})", show_alert=True)
    await adm_user_card(call)


@dp.callback_query(F.data.startswith("ban_"))
async def adm_ban(call: types.CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    uid = call.data.replace("ban_", "", 1)
    users = load_users()
    if uid not in users:
        return
    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    users[uid]["exp"] = yesterday
    save_users(users)
    xui_sync_client(users[uid]["email"], yesterday, users[uid]["sub_id"], False)
    await call.answer("Доступ отключён!", show_alert=True)
    await adm_user_card(call)


@dp.callback_query(F.data == "c_back")
async def cb_back(call: types.CallbackQuery):
    u = get_or_create_user(call.from_user.id, call.from_user.username or call.from_user.first_name)
    await call.message.edit_text(build_profile_text(call.from_user.id, u), reply_markup=client_kb(), parse_mode="Markdown")


@dp.callback_query(F.data == "c_connect")
async def cb_connect(call: types.CallbackQuery):
    u = get_or_create_user(call.from_user.id, call.from_user.username or call.from_user.first_name)
    if datetime.strptime(u["exp"], "%Y-%m-%d").date() < datetime.now().date():
        await call.answer("Сначала оплатите подписку (50 ₽ / 30 дней)!", show_alert=True)
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ Назад в профиль", callback_data="c_back")]])
    await call.message.edit_text(
        f"🔌 **Ваша личная ссылка подписки (строго 1 устройство):**\n\n`{SUB_URL}{u['sub_id']}`\n\n"
        f"1. Скопируйте ссылку.\n2. Откройте **Happ** или **MantaRay** → **«+»** → **«Импорт из буфера обмена»**.",
        reply_markup=kb,
        parse_mode="Markdown",
    )


@dp.callback_query(F.data == "c_pay")
async def cb_pay(call: types.CallbackQuery):
    get_or_create_user(call.from_user.id, call.from_user.username or call.from_user.first_name)
    url = create_cp_invoice(call.from_user.id)
    if not url:
        await call.answer("Ошибка создания счёта! Проверьте CP_LOGIN / CP_SECRET в config.py", show_alert=True)
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💳 Перейти к оплате (50 ₽)", url=url)],
            [InlineKeyboardButton(text="⬅️ Назад в профиль", callback_data="c_back")],
        ]
    )
    await call.message.edit_text(
        "💳 **Оплата подписки — 50 ₽ (30 дней)**\n\n"
        "Нажмите кнопку ниже для оплаты — доступ активируется автоматически через 5–10 секунд.",
        reply_markup=kb,
        parse_mode="Markdown",
    )


@dp.callback_query(F.data == "c_help")
async def cb_help(call: types.CallbackQuery):
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ Назад в профиль", callback_data="c_back")]])
    await call.message.edit_text(
        "📖 **Инструкция:**\n\n"
        "• **Android:** **Happ** / **MantaRay**\n"
        "• **iOS:** **Happ** / **Streisand**\n"
        "• **ПК:** **Hiddify** / **v2rayN**\n\n"
        "Скопируйте ссылку из раздела **«🔌 Подключиться»** и добавьте из буфера обмена (лимит 1 устройство).",
        reply_markup=kb,
        parse_mode="Markdown",
    )


@dp.message(F.text == "📊 Системный монитор")
async def sys_mon(message: types.Message):
    if message.from_user.id != ADMIN_ID:
        return
    cpu = psutil.cpu_percent(0.5)
    ram = psutil.virtual_memory()
    disk = psutil.disk_usage("/")
    net = psutil.net_io_counters()
    sec = int(time.time() - psutil.boot_time())
    xui_ok = "✅" if subprocess.run(["systemctl", "is-active", "x-ui"], capture_output=True, text=True).stdout.strip() == "active" else "❌"
    adg_ok = "✅" if subprocess.run(["systemctl", "is-active", "AdGuardHome"], capture_output=True, text=True).stdout.strip() == "active" else "❌"
    await message.answer(
        f"🖥 **Системный монитор:**\n\n"
        f"⚡ **ЦП:** `{cpu}%` | 🧠 **RAM:** `{ram.percent}%`\n"
        f"💾 **Диск:** `{disk.percent}%` | ⏱ **Аптайм:** `{sec // 86400}д {(sec % 86400) // 3600}ч`\n"
        f"🌐 **Трафик:** ⬆️ `{net.bytes_sent / (1024 ** 3):.1f} ГБ` | ⬇️ `{net.bytes_recv / (1024 ** 3):.1f} ГБ`\n"
        f"⚙️ **Службы:** 3X-UI {xui_ok} | AdGuard {adg_ok}",
        parse_mode="Markdown",
    )


async def payment_checker():
    while True:
        await asyncio.sleep(5)
        if not PENDING:
            continue
        for inv_id, uid in list(PENDING.items()):
            try:
                r = requests.post(
                    "https://crystalpay.io",
                    json={"auth_login": CP_LOGIN, "auth_secret": CP_SECRET, "id": inv_id},
                    timeout=8,
                ).json()
                if not r.get("error"):
                    if r.get("state") == "payed":
                        PENDING.pop(inv_id, None)
                        users = load_users()
                        if uid in users:
                            cur = datetime.strptime(users[uid]["exp"], "%Y-%m-%d")
                            if cur.date() < datetime.now().date():
                                users[uid]["start"] = datetime.now().strftime("%Y-%m-%d")
                            new_exp = ((cur if cur > datetime.now() else datetime.now()) + timedelta(days=30)).strftime("%Y-%m-%d")
                            users[uid]["exp"] = new_exp
                            save_users(users)
                            xui_sync_client(users[uid]["email"], new_exp, users[uid]["sub_id"])
                            await bot.send_message(
                                int(uid),
                                f"🎉 Оплата прошла! Подписка активна до {new_exp}.",
                                reply_markup=client_kb(),
                                parse_mode="Markdown",
                            )
                    elif r.get("state") in ("expired", "failed"):
                        PENDING.pop(inv_id, None)
            except Exception:
                pass


async def watchdog():
    alerts = {"x-ui": False, "AdGuardHome": False}
    while True:
        await asyncio.sleep(60)
        for s in ("x-ui", "AdGuardHome"):
            ok = subprocess.run(["systemctl", "is-active", s], capture_output=True, text=True).stdout.strip() == "active"
            if not ok and not alerts[s]:
                alerts[s] = True
                try:
                    await bot.send_message(ADMIN_ID, f"🚨 Служба {s} упала!", parse_mode="Markdown")
                except Exception:
                    pass
            elif ok and alerts[s]:
                alerts[s] = False


async def main():
    asyncio.create_task(watchdog())
    asyncio.create_task(payment_checker())
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
