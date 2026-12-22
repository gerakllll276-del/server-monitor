import asyncio
import html
import json
import logging
import os
import subprocess
import time
import uuid
from datetime import datetime, timedelta

import psutil
import requests
import urllib3
from aiogram import Bot, Dispatcher, F, types
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

from config import ADMIN_ID, BOT_TOKEN, PAY_INFO, SUB_URL, XUI_PASS, XUI_URL, XUI_USER

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

BASE_XUI_URL = XUI_URL.rstrip("/")
USERS_FILE = "/root/server_bot/users.json"

bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher()


class Form(StatesGroup):
    add_name = State()


admin_kb = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="📊 Системный монитор"), KeyboardButton(text="⚙️ Статус служб")],
        [KeyboardButton(text="👥 Пользователи"), KeyboardButton(text="🔄 Перезапустить X-UI")],
    ],
    resize_keyboard=True,
)


def load_users() -> dict:
    if not os.path.exists(USERS_FILE):
        return {}
    try:
        with open(USERS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception as e:
        logging.error("Ошибка чтения %s: %s", USERS_FILE, e)
        return {}


def save_users(data: dict) -> None:
    os.makedirs(os.path.dirname(USERS_FILE), exist_ok=True)
    tmp_file = f"{USERS_FILE}.tmp"
    with open(tmp_file, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp_file, USERS_FILE)


def xui_login() -> requests.Session | None:
    s = requests.Session()
    s.verify = False
    try:
        res = s.post(
            f"{BASE_XUI_URL}/login",
            data={"username": XUI_USER, "password": XUI_PASS},
            timeout=5,
        )
        if res.status_code == 200 and res.json().get("success"):
            return s
    except Exception as e:
        logging.warning("Ошибка входа в 3X-UI: %s", e)
    return None


def xui_sync_client(email: str, exp_date_str: str, sub_id: str) -> bool:
    s = xui_login()
    if not s:
        return False

    try:
        exp_dt = datetime.strptime(exp_date_str, "%Y-%m-%d") + timedelta(hours=23, minutes=59)
        exp_ms = int(exp_dt.timestamp() * 1000)

        inbounds_res = s.get(f"{BASE_XUI_URL}/panel/api/inbounds/list", timeout=5).json()
        if not inbounds_res.get("success"):
            return False

        for ib in inbounds_res.get("obj", []):
            ib_id = ib["id"]
            try:
                settings = json.loads(ib.get("settings") or "{}")
            except json.JSONDecodeError:
                continue

            clients = settings.get("clients", [])
            found = next((c for c in clients if c.get("email") == email), None)

            if found and "id" in found:
                found["expiryTime"] = exp_ms
                found["enable"] = True
                found["subId"] = sub_id
                s.post(
                    f"{BASE_XUI_URL}/panel/api/inbounds/updateClient/{found['id']}",
                    json={"id": ib_id, "settings": json.dumps({"clients": [found]})},
                    timeout=5,
                )
            elif not found:
                new_c = {
                    "id": str(uuid.uuid4()),
                    "flow": "xtls-rprx-vision" if str(ib.get("port")) == "443" else "",
                    "email": email,
                    "limitIp": 3,
                    "totalGB": 0,
                    "expiryTime": exp_ms,
                    "enable": True,
                    "tgId": "",
                    "subId": sub_id,
                }
                s.post(
                    f"{BASE_XUI_URL}/panel/api/inbounds/addClient",
                    json={"id": ib_id, "settings": json.dumps({"clients": [new_c]})},
                    timeout=5,
                )
        return True
    except Exception as e:
        logging.error("Ошибка синхронизации клиента %s в 3X-UI: %s", email, e)
        return False


def xui_get_traffic(email: str) -> float:
    s = xui_login()
    if not s:
        return 0.0
    try:
        res = s.get(f"{BASE_XUI_URL}/panel/api/inbounds/getClientTraffics/{email}", timeout=5).json()
        if res.get("success") and res.get("obj"):
            obj = res["obj"]
            return (obj.get("up", 0) + obj.get("down", 0)) / (1024 ** 3)
    except Exception as e:
        logging.warning("Ошибка получения трафика для %s: %s", email, e)
    return 0.0


def get_or_create_user(tg_id: int, username: str | None) -> dict:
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


async def build_profile_text(uid: int | str, udata: dict) -> str:
    active = datetime.strptime(udata["exp"], "%Y-%m-%d").date() >= datetime.now().date()
    st = f"✅ Активна (до {udata['exp']})" if active else "❌ Не оплачена"
    tr = await asyncio.to_thread(xui_get_traffic, udata["email"])
    safe_name = html.escape(str(udata["name"]))

    return (
        f"🪪 <b>ID:</b> <code>{uid}</code>\n"
        f"👤 <b>Профиль:</b> <code>{safe_name}</code>\n\n"
        f"ℹ️ <b>Подписка (50 ₽ / 30 дн.):</b>\n"
        f"├ <b>Статус:</b> {st}\n"
        f"├ <b>Начало:</b> {udata['start']}\n"
        f"├ <b>Окончание:</b> {udata['exp']}\n"
        f"└ <b>Устройств:</b> до 3\n\n"
        f"📊 <b>Трафик:</b> <code>{tr:.2f} ГБ</code> из ∞"
    )


def client_inline_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔌 Подключиться", callback_data="c_connect")],
            [InlineKeyboardButton(text="💳 Оплатить / Продлить (50 ₽)", callback_data="c_pay")],
            [InlineKeyboardButton(text="📖 Инструкция", callback_data="c_help")],
        ]
    )


async def safe_edit_text(message: types.Message, text: str, reply_markup: InlineKeyboardMarkup | None = None):
    try:
        await message.edit_text(text, reply_markup=reply_markup)
    except TelegramBadRequest as e:
        if "message is not modified" not in str(e):
            raise


@dp.message(Command("start"))
async def cmd_start(message: types.Message, state: FSMContext):
    await state.clear()
    if message.from_user.id == ADMIN_ID:
        await message.answer("👋 Панель администратора активна!", reply_markup=admin_kb)
        return

    u = get_or_create_user(
        message.from_user.id,
        message.from_user.username or message.from_user.first_name,
    )
    text = await build_profile_text(message.from_user.id, u)
    await message.answer(text, reply_markup=client_inline_kb())


@dp.callback_query(F.data == "c_back")
async def cb_back(call: types.CallbackQuery):
    u = get_or_create_user(
        call.from_user.id,
        call.from_user.username or call.from_user.first_name,
    )
    text = await build_profile_text(call.from_user.id, u)
    await safe_edit_text(call.message, text, reply_markup=client_inline_kb())
    await call.answer()


@dp.callback_query(F.data == "c_connect")
async def cb_conn(call: types.CallbackQuery):
    u = get_or_create_user(
        call.from_user.id,
        call.from_user.username or call.from_user.first_name,
    )
    if datetime.strptime(u["exp"], "%Y-%m-%d").date() < datetime.now().date():
        await call.answer("Сначала оплатите подписку (50 ₽ / 30 дней)!", show_alert=True)
        return

    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="⬅️ Назад", callback_data="c_back")]]
    )
    sub_link = html.escape(f"{SUB_URL}{u['sub_id']}")
    await safe_edit_text(
        call.message,
        f"🔌 <b>Ваша ссылка подписки:</b>\n\n"
        f"<code>{sub_link}</code>\n\n"
        f"Скопируйте её и добавьте в <b>Happ</b> или <b>MantaRay</b> через «Импорт из буфера обмена».",
        reply_markup=kb,
    )
    await call.answer()


@dp.callback_query(F.data == "c_pay")
async def cb_pay(call: types.CallbackQuery):
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ Я оплатил (50 ₽)", callback_data="c_paid")],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data="c_back")],
        ]
    )
    await safe_edit_text(
        call.message,
        f"💳 <b>Оплата (30 дней — 50 ₽)</b>\n\n"
        f"Переведите <b>50 ₽</b> на реквизиты:\n"
        f"<code>{html.escape(str(PAY_INFO))}</code>\n\n"
        f"После перевода нажмите кнопку ниже.",
        reply_markup=kb,
    )
    await call.answer()


@dp.callback_query(F.data == "c_paid")
async def cb_paid(call: types.CallbackQuery):
    uid = str(call.from_user.id)
    u = get_or_create_user(
        call.from_user.id,
        call.from_user.username or call.from_user.first_name,
    )
    adm_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Подтвердить (+30 дн.)", callback_data=f"ok_{uid}"),
                InlineKeyboardButton(text="❌ Отклонить", callback_data=f"no_{uid}"),
            ]
        ]
    )
    safe_name = html.escape(str(u["name"]))
    await bot.send_message(
        ADMIN_ID,
        f"💰 <b>Заявка на оплату (50 ₽)!</b>\nОт: <b>{safe_name}</b> (<code>{uid}</code>)",
        reply_markup=adm_kb,
    )
    await safe_edit_text(
        call.message,
        "⏳ <b>Заявка отправлена!</b> Ожидайте подтверждения платежа.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="⬅️ В профиль", callback_data="c_back")]]
        ),
    )
    await call.answer()


@dp.callback_query(F.data == "c_help")
async def cb_help(call: types.CallbackQuery):
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="⬅️ Назад", callback_data="c_back")]]
    )
    await safe_edit_text(
        call.message,
        "📖 <b>Приложения:</b>\n"
        "• Android: <b>Happ</b> / <b>MantaRay</b>\n"
        "• iOS: <b>Happ</b> / <b>Streisand</b>\n"
        "• ПК: <b>Hiddify</b> / <b>v2rayN</b>",
        reply_markup=kb,
    )
    await call.answer()


@dp.callback_query(F.data.startswith("ok_"))
async def cb_ok(call: types.CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        await call.answer("Нет доступа", show_alert=True)
        return

    uid = call.data.removeprefix("ok_")
    users = load_users()
    if uid not in users:
        await call.answer("Пользователь не найден", show_alert=True)
        return

    cur = datetime.strptime(users[uid]["exp"], "%Y-%m-%d")
    base_dt = cur if cur > datetime.now() else datetime.now()
    new_exp = (base_dt + timedelta(days=30)).strftime("%Y-%m-%d")
    users[uid]["exp"] = new_exp
    save_users(users)

    synced = await asyncio.to_thread(
        xui_sync_client, users[uid]["email"], new_exp, users[uid]["sub_id"]
    )
    note = "✅ Ключ в 3X-UI активирован" if synced else "⚠️ Проверьте логин/пароль 3X-UI в config.py"
    safe_name = html.escape(str(users[uid]["name"]))

    await safe_edit_text(
        call.message,
        f"✅ Оплата <b>{safe_name}</b> подтверждена до <b>{new_exp}</b>!\n{note}",
    )
    await call.answer("Подтверждено")

    try:
        await bot.send_message(
            int(uid),
            f"🎉 <b>Оплата подтверждена!</b> Доступ открыт до <b>{new_exp}</b>.",
            reply_markup=client_inline_kb(),
        )
    except Exception as e:
        logging.warning("Не удалось уведомить пользователя %s: %s", uid, e)


@dp.callback_query(F.data.startswith("no_"))
async def cb_no(call: types.CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        await call.answer("Нет доступа", show_alert=True)
        return

    uid = call.data.removeprefix("no_")
    await safe_edit_text(call.message, f"❌ Заявка <code>{html.escape(uid)}</code> отклонена.")
    await call.answer("Отклонено")

    try:
        await bot.send_message(int(uid), "❌ Оплата не найдена. Напишите администратору.")
    except Exception as e:
        logging.warning("Не удалось уведомить пользователя %s: %s", uid, e)


def is_active(name: str) -> bool:
    try:
        res = subprocess.run(["systemctl", "is-active", name], capture_output=True, text=True, timeout=5)
        return res.stdout.strip() == "active"
    except Exception:
        return False


def users_view() -> tuple[str, InlineKeyboardMarkup]:
    users = load_users()
    now = datetime.now().date()
    lines = ["👥 <b>Пользователи:</b>\n"] if users else ["👥 <b>Список пуст.</b>"]
    btns = [[InlineKeyboardButton(text="➕ Добавить вручную (+30 дн.)", callback_data="u_add")]]

    for i, (uid, u) in enumerate(users.items(), 1):
        days = (datetime.strptime(u["exp"], "%Y-%m-%d").date() - now).days
        status = f"✅ +{days} дн." if days >= 0 else "❌ истёк"
        safe_name = html.escape(str(u["name"]))
        lines.append(f"{i}. <b>{safe_name}</b> (<code>{html.escape(uid)}</code>) — {status} ({u['exp']})")
        btns.append(
            [
                InlineKeyboardButton(text=f"⏳ +30д: {u['name'][:15]}", callback_data=f"ext_{uid}"),
                InlineKeyboardButton(text=f"🗑 {u['name'][:15]}", callback_data=f"del_{uid}"),
            ]
        )

    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=btns)


def get_system_stats() -> tuple[float, float, float, int, float, float]:
    cpu = psutil.cpu_percent(0.5)
    ram = psutil.virtual_memory().percent
    disk = psutil.disk_usage("/").percent
    net = psutil.net_io_counters()
    sec = int(time.time() - psutil.boot_time())
    sent_gb = net.bytes_sent / (1024 ** 3)
    recv_gb = net.bytes_recv / (1024 ** 3)
    return cpu, ram, disk, sec, sent_gb, recv_gb


@dp.message(F.text == "📊 Системный монитор")
async def sys_mon(message: types.Message):
    if message.from_user.id != ADMIN_ID:
        return

    cpu, ram, disk, sec, sent_gb, recv_gb = await asyncio.to_thread(get_system_stats)
    await message.answer(
        f"🖥 <b>Монитор:</b>\n"
        f"⚡ ЦП: {cpu}% | 🧠 RAM: {ram}%\n"
        f"💾 Диск: {disk}% | ⏱ Аптайм: {sec // 86400}д {(sec % 86400) // 3600}ч\n"
        f"🌐 Трафик: ⬆️ {sent_gb:.1f} ГБ | ⬇️ {recv_gb:.1f} ГБ"
    )


@dp.message(F.text == "⚙️ Статус служб")
async def srv_status(message: types.Message):
    if message.from_user.id != ADMIN_ID:
        return

    xui_ok, adg_ok = await asyncio.gather(
        asyncio.to_thread(is_active, "x-ui"),
        asyncio.to_thread(is_active, "AdGuardHome"),
    )
    await message.answer(
        f"⚙️ <b>Службы:</b>\n"
        f"• 3X-UI: {'✅' if xui_ok else '❌'}\n"
        f"• AdGuard: {'✅' if adg_ok else '❌'}"
    )


@dp.message(F.text == "🔄 Перезапустить X-UI")
async def restart_xui(message: types.Message):
    if message.from_user.id != ADMIN_ID:
        return

    await asyncio.to_thread(subprocess.run, ["systemctl", "restart", "x-ui"], timeout=15)
    await message.answer("🔄 3X-UI перезапущен!")


@dp.message(F.text == "👥 Пользователи")
async def show_users(message: types.Message):
    if message.from_user.id != ADMIN_ID:
        return

    t, kb = users_view()
    await message.answer(t, reply_markup=kb)


@dp.callback_query(F.data == "u_add")
async def cb_add(call: types.CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        await call.answer("Нет доступа", show_alert=True)
        return

    await state.set_state(Form.add_name)
    await call.message.answer("✍️ Введите имя:")
    await call.answer()


@dp.message(Form.add_name)
async def proc_add(message: types.Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return

    if not message.text or not message.text.strip():
        await message.answer("✍️ Введите текстовое имя:")
        return

    name = message.text.strip()[:25]
    uid = f"man_{uuid.uuid4().hex[:6]}"
    exp = (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d")

    users = load_users()
    users[uid] = {
        "name": name,
        "email": uid,
        "sub_id": uuid.uuid4().hex[:12],
        "start": datetime.now().strftime("%Y-%m-%d"),
        "exp": exp,
    }
    save_users(users)

    synced = await asyncio.to_thread(xui_sync_client, uid, exp, users[uid]["sub_id"])
    await state.clear()

    sub_link = html.escape(f"{SUB_URL}{users[uid]['sub_id']}")
    warn = "" if synced else "\n⚠️ Не удалось синхронизировать с 3X-UI"
    await message.answer(
        f"✅ Добавлен <b>{html.escape(name)}</b> до <b>{exp}</b>\n<code>{sub_link}</code>{warn}"
    )


@dp.callback_query(F.data.startswith("ext_"))
async def cb_ext(call: types.CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        await call.answer("Нет доступа", show_alert=True)
        return

    uid = call.data.removeprefix("ext_")
    users = load_users()
    if uid in users:
        cur = datetime.strptime(users[uid]["exp"], "%Y-%m-%d")
        base_dt = cur if cur > datetime.now() else datetime.now()
        users[uid]["exp"] = (base_dt + timedelta(days=30)).strftime("%Y-%m-%d")
        save_users(users)

        await asyncio.to_thread(
            xui_sync_client, users[uid]["email"], users[uid]["exp"], users[uid]["sub_id"]
        )

    t, kb = users_view()
    await safe_edit_text(call.message, t, reply_markup=kb)
    await call.answer("Продлено на 30 дней")


@dp.callback_query(F.data.startswith("del_"))
async def cb_del(call: types.CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        await call.answer("Нет доступа", show_alert=True)
        return

    uid = call.data.removeprefix("del_")
    users = load_users()
    if uid in users:
        del users[uid]
        save_users(users)

    t, kb = users_view()
    await safe_edit_text(call.message, t, reply_markup=kb)
    await call.answer("Удалено из списка")


async def watchdog():
    alerts = {"x-ui": False, "AdGuardHome": False}
    while True:
        await asyncio.sleep(60)
        for s in ("x-ui", "AdGuardHome"):
            ok = await asyncio.to_thread(is_active, s)
            if not ok and not alerts[s]:
                alerts[s] = True
                try:
                    await bot.send_message(ADMIN_ID, f"🚨 Служба <b>{s}</b> упала!")
                except Exception as e:
                    logging.warning("Ошибка отправки алерта по %s: %s", s, e)
            elif ok and alerts[s]:
                alerts[s] = False


async def main():
    wd_task = asyncio.create_task(watchdog())
    try:
        await dp.start_polling(bot)
    finally:
        wd_task.cancel()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
