import asyncio
import json
import os
import subprocess
import uuid
from datetime import datetime, timedelta

import psutil
import requests
import urllib3
from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

from config import ADMIN_ID, BOT_TOKEN, SUB_URL, XUI_PASS, XUI_URL, XUI_USER

try:
    from config import SBP_INFO
except ImportError:
    SBP_INFO = "+7 999 000-00-00 (Укажите реквизиты в config.py)"

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

USERS_FILE = "/root/server_bot/users.json"
WAIT_RECEIPT = set()

admin_kb = ReplyKeyboardMarkup(
    keyboard=[
        [
            KeyboardButton(text="📊 Системный монитор"),
            KeyboardButton(text="👥 Пользователи"),
        ],
        [KeyboardButton(text="/profile")],
    ],
    resize_keyboard=True,
)


def load_users():
    if not os.path.exists(USERS_FILE):
        return {}
    with open(USERS_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_users(data):
    with open(USERS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def xui_login():
    s = requests.Session()
    s.verify = False
    try:
        r = s.post(
            f"{XUI_URL}/login",
            data={"username": XUI_USER, "password": XUI_PASS},
            timeout=5,
        )
        if r.status_code == 200 and r.json().get("success"):
            return s
    except Exception:
        pass
    return None


def xui_sync_client(email, exp_date_str, sub_id, enable=True):
    s = xui_login()
    if not s:
        return False
    exp_dt = datetime.strptime(exp_date_str, "%Y-%m-%d").replace(hour=23, minute=59)
    exp_ms = int(exp_dt.timestamp() * 1000)

    try:
        inbounds = s.get(f"{XUI_URL}/panel/api/inbounds/list", timeout=5).json()
        if not inbounds.get("success"):
            return False

        for ib in inbounds.get("obj", []):
            ib_id = ib["id"]
            settings = json.loads(ib.get("settings", "{}"))
            clients = settings.get("clients", [])
            found = [c for c in clients if c.get("email") == email]

            if found:
                c = found[0]
                c["expiryTime"] = exp_ms
                c["enable"] = enable
                c["subId"] = sub_id
                c["limitIp"] = 1
                if c.get("totalGB", 0) == 0:
                    c["totalGB"] = 107374182400  # 100 ГБ защита канала
                s.post(
                    f"{XUI_URL}/panel/api/inbounds/updateClient/{c['id']}",
                    json={"id": ib_id, "settings": json.dumps({"clients": [c]})},
                    timeout=5,
                )
            elif enable:
                new_c = {
                    "id": str(uuid.uuid4()),
                    "flow": "xtls-rprx-vision" if str(ib.get("port")) == "443" else "",
                    "email": email,
                    "limitIp": 1,
                    "totalGB": 107374182400,  # 100 ГБ на клиента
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
    except Exception:
        return False


def xui_get_traffic(email):
    s = xui_login()
    if not s:
        return 0.0
    try:
        res = s.get(
            f"{XUI_URL}/panel/api/inbounds/getClientTraffics/{email}", timeout=5
        ).json()
        if res.get("success") and res.get("obj"):
            return (res["obj"].get("up", 0) + res["obj"].get("down", 0)) / (1024**3)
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
    exp = datetime.strptime(u["exp"], "%Y-%m-%d").date()
    active = exp >= datetime.now().date()
    st = "🟢 Активна" if active else "🔴 Не активна"
    gb = round(xui_get_traffic(u["email"]), 2)
    return (
        f"🛡 **House VPN — Личный кабинет**\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 **ID профиля:** `{uid}`\n"
        f"📡 **Статус:** {st}\n"
        f"📅 **Действует до:** `{u['exp']}`\n"
        f"📊 **Трафик:** `{gb} / 100 ГБ`\n"
        f"📱 **Лимит:** `1 устройство`\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Выберите нужное действие ниже:"
    )


def client_kb():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📲 Подключиться", callback_data="c_connect"),
                InlineKeyboardButton(
                    text="💳 Продлить (50 ₽ / 30 дн.)", callback_data="c_pay"
                ),
            ],
            [
                InlineKeyboardButton(text="📖 Инструкция", callback_data="c_help"),
                InlineKeyboardButton(text="📄 Правила", callback_data="c_rules"),
            ],
        ]
    )


@dp.message(Command("start", "profile"))
async def cmd_start(message: types.Message):
    u = get_or_create_user(
        message.from_user.id, message.from_user.username or message.from_user.first_name
    )
    kb = admin_kb if message.from_user.id == ADMIN_ID else None
    if kb:
        await message.answer("👑 Панель администратора активна", reply_markup=kb)
    await message.answer(
        build_profile_text(str(message.from_user.id), u),
        reply_markup=client_kb(),
        parse_mode="Markdown",
    )


@dp.callback_query(F.data == "c_back")
async def cb_back(call: types.CallbackQuery):
    WAIT_RECEIPT.discard(call.from_user.id)
    u = get_or_create_user(
        call.from_user.id, call.from_user.username or call.from_user.first_name
    )
    await call.message.edit_text(
        build_profile_text(str(call.from_user.id), u),
        reply_markup=client_kb(),
        parse_mode="Markdown",
    )


@dp.callback_query(F.data == "c_connect")
async def cb_connect(call: types.CallbackQuery):
    u = get_or_create_user(
        call.from_user.id, call.from_user.username or call.from_user.first_name
    )
    if datetime.strptime(u["exp"], "%Y-%m-%d").date() < datetime.now().date():
        await call.answer("Сначала оплатите подписку (50 ₽ / 30 дней)!", show_alert=True)
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ Назад в кабинет", callback_data="c_back")]
        ]
    )
    await call.message.edit_text(
        f"🔑 **Ваша личная ссылка подписки (строго 1 устройство):**\n\n"
        f"`{SUB_URL}{u['sub_id']}`\n\n"
        f"1. Нажмите на ссылку выше, чтобы скопировать.\n"
        f"2. Откройте приложение **Happ** (или **MantaRay** / **v2rayNG**).\n"
        f"3. Нажмите **«+» → «Импорт из буфера обмена»**.",
        reply_markup=kb,
        parse_mode="Markdown",
    )


@dp.callback_query(F.data == "c_help")
async def cb_help(call: types.CallbackQuery):
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ Назад в кабинет", callback_data="c_back")]
        ]
    )
    await call.message.edit_text(
        "📖 **Инструкция по подключению House VPN**\n\n"
        "• **Android:** установите **Happ** или **MantaRay**.\n"
        "• **iPhone / iPad:** установите **Happ** или **Streisand** из App Store.\n"
        "• **Windows / Mac:** установите **Hiddify** или **v2rayN**.\n\n"
        "Скопируйте личную ссылку в разделе **«📲 Подключиться»** и добавьте её в приложение через буфер обмена.\n"
        "_(При смене сети или блокировках нажимайте кнопку обновления ↻ рядом с подпиской)_.",
        reply_markup=kb,
        parse_mode="Markdown",
    )


@dp.callback_query(F.data == "c_rules")
async def cb_rules(call: types.CallbackQuery):
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ Назад в кабинет", callback_data="c_back")]
        ]
    )
    await call.message.edit_text(
        "📄 **Правила сервиса House VPN**\n\n"
        "• Подписка действует **30 дней** на **1 устройство** (лимит трафика — 100 ГБ/мес).\n"
        "• Передача личной ссылки третьим лицам запрещена.\n"
        "• Запрещено использование сервиса для спама, DDoS и скачивания торрентов.\n"
        "• Возврат средств после активации и выдачи ключа не производится.",
        reply_markup=kb,
        parse_mode="Markdown",
    )


@dp.callback_query(F.data == "c_pay")
async def cb_pay(call: types.CallbackQuery):
    get_or_create_user(
        call.from_user.id, call.from_user.username or call.from_user.first_name
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="⭐ Telegram Stars (35 ⭐ — авто)", callback_data="pay_stars"
                )
            ],
            [
                InlineKeyboardButton(
                    text="💳 Перевод СБП / Карта (50 ₽ — по чеку)",
                    callback_data="pay_sbp",
                )
            ],
            [InlineKeyboardButton(text="⬅️ Назад в кабинет", callback_data="c_back")],
        ]
    )
    await call.message.edit_text(
        "💳 **Оплата подписки House VPN**\n\n"
        "📦 **Тариф:** `30 дней` (1 устройство, до 100 ГБ)\n"
        "💰 **Стоимость:** `50 ₽` (или `35 ⭐`)\n\n"
        "Выберите удобный способ оплаты:",
        reply_markup=kb,
        parse_mode="Markdown",
    )


@dp.callback_query(F.data == "pay_stars")
async def cb_pay_stars(call: types.CallbackQuery):
    await call.answer()
    await bot.send_invoice(
        chat_id=call.from_user.id,
        title="House VPN — 30 дней",
        description="Доступ к House VPN на 30 дней (1 устройство, до 100 ГБ)",
        payload=f"vpn30_{call.from_user.id}",
        currency="XTR",
        prices=[types.LabeledPrice(label="30 дней", amount=35)],
    )


@dp.pre_checkout_query()
async def pre_checkout(q: types.PreCheckoutQuery):
    await q.answer(ok=True)


@dp.message(F.successful_payment)
async def on_stars_paid(message: types.Message):
    uid = str(message.from_user.id)
    users = load_users()
    if uid in users:
        cur = datetime.strptime(users[uid]["exp"], "%Y-%m-%d")
        if cur.date() < datetime.now().date():
            users[uid]["start"] = datetime.now().strftime("%Y-%m-%d")
        new_exp = (
            (cur if cur > datetime.now() else datetime.now()) + timedelta(days=30)
        ).strftime("%Y-%m-%d")
        users[uid]["exp"] = new_exp
        save_users(users)
        xui_sync_client(users[uid]["email"], new_exp, users[uid]["sub_id"])
        await message.answer(
            f"✅ Оплата Stars прошла!\nПодписка House VPN активна до {new_exp}.",
            reply_markup=client_kb(),
            parse_mode="Markdown",
        )


@dp.callback_query(F.data == "pay_sbp")
async def cb_pay_sbp(call: types.CallbackQuery):
    WAIT_RECEIPT.add(call.from_user.id)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="❌ Отмена", callback_data="c_back")]
        ]
    )
    await call.message.edit_text(
        f"💳 Оплата переводом (50 ₽)\n\n"
        f"1. Переведите ровно 50 ₽ по реквизитам:\n{SBP_INFO}\n\n"
        f"2. Отправьте в этот чат скриншот или PDF-чек об оплате.\n"
        f"(Без прикреплённого чека заявка не отправляется).",
        reply_markup=kb,
        parse_mode="Markdown",
    )


@dp.message(F.photo | F.document)
async def on_receipt(message: types.Message):
    if message.from_user.id not in WAIT_RECEIPT:
        return
    WAIT_RECEIPT.discard(message.from_user.id)
    uid = message.from_user.id
    uname = (
        f"@{message.from_user.username}"
        if message.from_user.username
        else message.from_user.first_name
    )
    adm_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Выдать +30 дн.", callback_data=f"ok_chk_{uid}"
                ),
                InlineKeyboardButton(
                    text="❌ Отклонить", callback_data=f"no_chk_{uid}"
                ),
            ]
        ]
    )
    await message.forward(ADMIN_ID)
    await bot.send_message(
        ADMIN_ID,
        f"🧾 Новый чек на 50 ₽\nОт: {uname} ({uid})",
        reply_markup=adm_kb,
        parse_mode="Markdown",
    )
    await message.answer(
        "⏳ Чек отправлен на проверку!\nОбычно подтверждение занимает пару минут.",
        reply_markup=client_kb(),
        parse_mode="Markdown",
    )


@dp.callback_query(F.data.startswith("ok_chk_"))
async def adm_ok_chk(call: types.CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    uid = call.data.split("_")[-1]
    users = load_users()
    if uid in users:
        cur = datetime.strptime(users[uid]["exp"], "%Y-%m-%d")
        if cur.date() < datetime.now().date():
            users[uid]["start"] = datetime.now().strftime("%Y-%m-%d")
        new_exp = (
            (cur if cur > datetime.now() else datetime.now()) + timedelta(days=30)
        ).strftime("%Y-%m-%d")
        users[uid]["exp"] = new_exp
        save_users(users)
        xui_sync_client(users[uid]["email"], new_exp, users[uid]["sub_id"])
        await call.message.edit_text(
            f"✅ Выдано 30 дней пользователю {uid} (до {new_exp}).",
            parse_mode="Markdown",
        )
        await bot.send_message(
            int(uid),
            f"🎉 Оплата подтверждена!\nВаша подписка House VPN продлена до {new_exp}.",
            reply_markup=client_kb(),
            parse_mode="Markdown",
        )


@dp.callback_query(F.data.startswith("no_chk_"))
async def adm_no_chk(call: types.CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    uid = call.data.split("_")[-1]
    await call.message.edit_text(
        f"❌ Чек пользователя {uid} отклонён.", parse_mode="Markdown"
    )
    await bot.send_message(
        int(uid),
        "❌ Оплата не подтверждена.\nПожалуйста, проверьте реквизиты и отправьте корректный чек.",
        reply_markup=client_kb(),
        parse_mode="Markdown",
    )


# --- АДМИН-ПАНЕЛЬ ---


@dp.message(F.text == "📊 Системный монитор")
async def sys_mon(message: types.Message):
    if message.from_user.id != ADMIN_ID:
        return
    cpu = psutil.cpu_percent(interval=0.5)
    ram = psutil.virtual_memory()
    disk = psutil.disk_usage("/")
    xui_st = (
        "🟢"
        if subprocess.run(
            ["systemctl", "is-active", "x-ui"], capture_output=True, text=True
        ).stdout.strip()
        == "active"
        else "🔴"
    )
    adg_st = (
        "🟢"
        if subprocess.run(
            ["systemctl", "is-active", "AdGuardHome"], capture_output=True, text=True
        ).stdout.strip()
        == "active"
        else "🔴"
    )
    await message.answer(
        f"🖥 Мониторинг сервера House VPN\n\n"
        f"• CPU: {cpu}%\n"
        f"• RAM: {ram.percent}% ({round(ram.used / 1024**3, 1)} / {round(ram.total / 1024**3, 1)} ГБ)\n"
        f"• Диск: {disk.percent}%\n"
        f"• Службы: 3X-UI {xui_st} | AdGuard {adg_st}",
        parse_mode="Markdown",
    )


@dp.message(F.text == "👥 Пользователи")
async def adm_users(message: types.Message):
    if message.from_user.id != ADMIN_ID:
        return
    users = load_users()
    if not users:
        await message.answer("Пользователей пока нет.")
        return
    btns = [
        [
            InlineKeyboardButton(
                text=f"{u['name']} (до {u['exp']})", callback_data=f"u_card_{uid}"
            )
        ]
        for uid, u in list(users.items())[:25]
    ]
    await message.answer(
        f"👥 Всего пользователей: {len(users)}",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=btns),
        parse_mode="Markdown",
    )


@dp.callback_query(F.data.startswith("u_card_"))
async def adm_user_card(call: types.CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    uid = call.data.split("_")[-1]
    u = load_users().get(uid)
    if not u:
        return
    gb = round(xui_get_traffic(u["email"]), 2)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="➕ +30 дней", callback_data=f"u_add30_{uid}"
                ),
                InlineKeyboardButton(text="🚫 Отключить", callback_data=f"u_ban_{uid}"),
            ],
            [InlineKeyboardButton(text="⬅️ К списку", callback_data="u_list")],
        ]
    )
    await call.message.edit_text(
        f"👤 {u['name']} ({uid})\n"
        f"📅 До: {u['exp']}\n"
        f"📊 Трафик: {gb} / 100 ГБ\n"
        f"🔗 {SUB_URL}{u['sub_id']}",
        reply_markup=kb,
        parse_mode="Markdown",
    )


@dp.callback_query(F.data == "u_list")
async def adm_u_list(call: types.CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    users = load_users()
    btns = [
        [
            InlineKeyboardButton(
                text=f"{u['name']} (до {u['exp']})", callback_data=f"u_card_{uid}"
            )
        ]
        for uid, u in list(users.items())[:25]
    ]
    await call.message.edit_text(
        f"👥 Всего пользователей: {len(users)}",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=btns),
        parse_mode="Markdown",
    )


@dp.callback_query(F.data.startswith("u_add30_"))
async def adm_add30(call: types.CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    uid = call.data.split("_")[-1]
    users = load_users()
    if uid in users:
        cur = datetime.strptime(users[uid]["exp"], "%Y-%m-%d")
        new_exp = (
            (cur if cur > datetime.now() else datetime.now()) + timedelta(days=30)
        ).strftime("%Y-%m-%d")
        users[uid]["exp"] = new_exp
        save_users(users)
        xui_sync_client(users[uid]["email"], new_exp, users[uid]["sub_id"])
        await call.answer(f"Продлено до {new_exp}", show_alert=True)
        await adm_user_card(call)


@dp.callback_query(F.data.startswith("u_ban_"))
async def adm_ban(call: types.CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    uid = call.data.split("_")[-1]
    users = load_users()
    if uid in users:
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        users[uid]["exp"] = yesterday
        save_users(users)
        xui_sync_client(users[uid]["email"], yesterday, users[uid]["sub_id"], enable=False)
        await call.answer("Доступ отключён", show_alert=True)
        await adm_user_card(call)


async def watchdog():
    alerts = {"x-ui": False, "AdGuardHome": False}
    while True:
        await asyncio.sleep(60)
        for s in ("x-ui", "AdGuardHome"):
            ok = (
                subprocess.run(
                    ["systemctl", "is-active", s], capture_output=True, text=True
                ).stdout.strip()
                == "active"
            )
            if not ok and not alerts[s]:
                alerts[s] = True
                try:
                    await bot.send_message(
                        ADMIN_ID, f"⚠️ Служба {s} упала!", parse_mode="Markdown"
                    )
                except Exception:
                    pass
            elif ok and alerts[s]:
                alerts[s] = False


async def main():
    asyncio.create_task(watchdog())
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
