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
from aiogram.filters import Command
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

from config import (
    ADMIN_ID,
    BOT_TOKEN,
    CRYPTO_TOKEN,
    PAY_INFO,
    SUB_URL,
    XUI_PASS,
    XUI_URL,
    XUI_USER,
)

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("server_bot")

USERS_FILE = "/root/server_bot/users.json"
CRYPTO_API_URL = "https://pay.crypt.bot/api"
PRICE_RUB = "50"
SUB_DAYS = 30
DEVICE_LIMIT = 1
WATCHED_SERVICES = ("x-ui", "AdGuardHome")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

# invoice_id -> tg_id (хранится в памяти до перезапуска бота)
PENDING: dict[str, str] = {}

admin_kb = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text="📊 Системный монитор")]],
    resize_keyboard=True,
)

start_kb = InlineKeyboardMarkup(
    inline_keyboard=[
        [InlineKeyboardButton(text=f"💳 Оплатить подписку ({PRICE_RUB} ₽)", callback_data="choose_pay")]
    ]
)

WELCOME_TEXT = (
    "🛡 <b>House VPN — персональный быстрый доступ в сеть</b>\n\n"
    "• <b>Локация:</b> Германия 🇩🇪 (высокая скорость без просадок)\n"
    "• <b>Протоколы:</b> VLESS Reality / XHTTP (максимальная маскировка)\n"
    f"• <b>Лимит:</b> <b>строго {DEVICE_LIMIT} устройство</b> на ключ, трафик безлимитный\n"
    f"• <b>Тариф:</b> <b>{PRICE_RUB} ₽ / {SUB_DAYS} дней</b>\n\n"
    "Нажмите кнопку ниже, чтобы выбрать способ оплаты и получить ключ:"
)


def load_users() -> dict:
    if not os.path.exists(USERS_FILE):
        return {}
    try:
        with open(USERS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        logger.error("Ошибка чтения %s: %s", USERS_FILE, e)
        return {}


def save_users(data: dict) -> None:
    os.makedirs(os.path.dirname(USERS_FILE), exist_ok=True)
    tmp_file = f"{USERS_FILE}.tmp"
    with open(tmp_file, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp_file, USERS_FILE)


def get_user(tg_id: int, name: str | None) -> dict:
    users = load_users()
    uid = str(tg_id)
    if uid not in users:
        users[uid] = {
            "name": name or f"user_{uid[-4:]}",
            "email": f"tg_{uid}",
            "sub_id": uuid.uuid4().hex[:12],
            "exp": (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d"),
        }
        save_users(users)
    return users[uid]


def is_sub_active(exp_str: str) -> bool:
    try:
        return datetime.strptime(exp_str, "%Y-%m-%d").date() >= datetime.now().date()
    except ValueError:
        return False


def calc_new_exp(cur_exp_str: str) -> str:
    try:
        cur_dt = datetime.strptime(cur_exp_str, "%Y-%m-%d")
    except ValueError:
        cur_dt = datetime.now()
    base_dt = cur_dt if cur_dt > datetime.now() else datetime.now()
    return (base_dt + timedelta(days=SUB_DAYS)).strftime("%Y-%m-%d")


def xui_sync_client(email: str, exp_date_str: str, sub_id: str) -> bool:
    base_url = XUI_URL.rstrip("/")
    exp_dt = datetime.strptime(exp_date_str, "%Y-%m-%d") + timedelta(hours=23, minutes=59)
    exp_ms = int(exp_dt.timestamp() * 1000)

    try:
        with requests.Session() as s:
            s.verify = False
            login_res = s.post(
                f"{base_url}/login",
                data={"username": XUI_USER, "password": XUI_PASS},
                timeout=8,
            )
            login_res.raise_for_status()
            if not login_res.json().get("success"):
                logger.error("Неудачный вход в 3X-UI")
                return False

            inbounds_res = s.get(f"{base_url}/panel/api/inbounds/list", timeout=8).json()
            if not inbounds_res.get("success"):
                logger.error("Ошибка получения inbounds из 3X-UI: %s", inbounds_res)
                return False

            for ib in inbounds_res.get("obj", []):
                ib_id = ib["id"]
                settings = json.loads(ib["settings"])
                clients = settings.get("clients", [])
                found = next((c for c in clients if c.get("email") == email), None)

                if found:
                    found["expiryTime"] = exp_ms
                    found["enable"] = True
                    found["subId"] = sub_id
                    found["limitIp"] = DEVICE_LIMIT
                    res = s.post(
                        f"{base_url}/panel/api/inbounds/updateClient/{found['id']}",
                        json={"id": ib_id, "settings": json.dumps({"clients": [found]})},
                        timeout=8,
                    )
                else:
                    new_client = {
                        "id": str(uuid.uuid4()),
                        "flow": "xtls-rprx-vision" if str(ib.get("port")) == "443" else "",
                        "email": email,
                        "limitIp": DEVICE_LIMIT,
                        "totalGB": 0,
                        "expiryTime": exp_ms,
                        "enable": True,
                        "tgId": "",
                        "subId": sub_id,
                    }
                    res = s.post(
                        f"{base_url}/panel/api/inbounds/addClient",
                        json={"id": ib_id, "settings": json.dumps({"clients": [new_client]})},
                        timeout=8,
                    )

                if not res.ok or not res.json().get("success"):
                    logger.error("Ошибка обновления inbound %s: %s", ib_id, res.text)
                    return False

        return True
    except Exception as e:
        logger.exception("Ошибка синхронизации с 3X-UI: %s", e)
        return False


def create_crypto_invoice(uid: int) -> str | None:
    headers = {"Crypto-Pay-API-Token": CRYPTO_TOKEN}
    payload = {
        "currency_type": "fiat",
        "fiat": "RUB",
        "amount": PRICE_RUB,
        "description": f"House VPN — {SUB_DAYS} дней ({DEVICE_LIMIT} устройство)",
        "expires_in": 3600,
    }
    try:
        resp = requests.post(
            f"{CRYPTO_API_URL}/createInvoice",
            headers=headers,
            json=payload,
            timeout=10,
        )
        data = resp.json()
        if resp.ok and data.get("ok"):
            inv = data["result"]
            PENDING[str(inv["invoice_id"])] = str(uid)
            return inv["bot_invoice_url"]
        logger.error("Ошибка создания счёта CryptoPay: %s", data)
    except Exception as e:
        logger.exception("Исключение при создании счёта CryptoPay: %s", e)
    return None


def fetch_invoices_status(invoice_ids: str) -> list[dict]:
    headers = {"Crypto-Pay-API-Token": CRYPTO_TOKEN}
    resp = requests.get(
        f"{CRYPTO_API_URL}/getInvoices",
        headers=headers,
        params={"invoice_ids": invoice_ids},
        timeout=10,
    )
    data = resp.json()
    if resp.ok and data.get("ok"):
        return data["result"].get("items", [])
    logger.error("Ошибка проверки счетов CryptoPay: %s", data)
    return []


def is_service_active(service_name: str) -> bool:
    res = subprocess.run(
        ["systemctl", "is-active", service_name],
        capture_output=True,
        text=True,
    )
    return res.stdout.strip() == "active"


def collect_sys_stats() -> dict:
    cpu = psutil.cpu_percent(0.5)
    ram = psutil.virtual_memory()
    disk = psutil.disk_usage("/")
    net = psutil.net_io_counters()
    uptime_sec = int(time.time() - psutil.boot_time())
    services = {srv: is_service_active(srv) for srv in WATCHED_SERVICES}
    return {
        "cpu": cpu,
        "ram": ram.percent,
        "disk": disk.percent,
        "uptime_d": uptime_sec // 86400,
        "uptime_h": (uptime_sec % 86400) // 3600,
        "sent_gb": net.bytes_sent / (1024**3),
        "recv_gb": net.bytes_recv / (1024**3),
        "services": services,
    }


def key_and_guide_text(sub_id: str, exp_str: str) -> str:
    sub_link = html.escape(f"{SUB_URL}{sub_id}")
    return (
        f"🎉 <b>Доступ активирован до {exp_str}!</b>\n\n"
        f"🔑 <b>Ваша личная ссылка подписки (строго на {DEVICE_LIMIT} устройство):</b>\n"
        f"<code>{sub_link}</code>\n\n"
        f"⚠️ <i>Ключ привязывается к 1 IP-адресу. При передаче другому человеку доступ автоматически блокируется.</i>\n\n"
        f"📖 <b>Инструкция по подключению:</b>\n"
        f"1. Скачайте <b>Happ</b> или <b>MantaRay</b> (Android), <b>Happ</b> / <b>Streisand</b> (iOS), <b>Hiddify</b> / <b>v2rayN</b> (ПК).\n"
        f"2. Нажмите на ссылку выше, чтобы скопировать её.\n"
        f"3. В приложении нажмите <b>«+»</b> → <b>«Импорт из буфера обмена»</b> и включите соединение."
    )


def active_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔑 Показать ключ и инструкцию", callback_data="my_key")],
            [InlineKeyboardButton(text=f"💳 Продлить ещё на {SUB_DAYS} дней ({PRICE_RUB} ₽)", callback_data="choose_pay")],
        ]
    )


@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    if message.from_user.id == ADMIN_ID:
        await message.answer(
            "🖥 <b>Системный монитор активен.</b>\n"
            f"Гибридная оплата (Ozon Банк + CryptoBot) и лимит {DEVICE_LIMIT} устройство работают.",
            reply_markup=admin_kb,
            parse_mode="HTML",
        )
        return

    user = get_user(
        message.from_user.id,
        message.from_user.username or message.from_user.first_name,
    )
    if is_sub_active(user["exp"]):
        await message.answer(
            f"✅ <b>Ваша подписка активна до {user['exp']}</b>",
            reply_markup=active_menu_kb(),
            parse_mode="HTML",
        )
    else:
        await message.answer(WELCOME_TEXT, reply_markup=start_kb, parse_mode="HTML")


@dp.callback_query(F.data == "choose_pay")
async def cb_choose(call: types.CallbackQuery):
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"💳 Картой РФ / Ozon Банк ({PRICE_RUB} ₽)", callback_data="pay_card")],
            [InlineKeyboardButton(text=f"⚡ CryptoBot — автовыдача ({PRICE_RUB} ₽)", callback_data="pay_crypto")],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data="to_start")],
        ]
    )
    await call.message.edit_text(
        f"💳 <b>Выберите удобный способ оплаты ({PRICE_RUB} ₽ / {SUB_DAYS} дней):</b>",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await call.answer()


@dp.callback_query(F.data == "pay_card")
async def cb_pay_card(call: types.CallbackQuery):
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"✅ Я перевёл {PRICE_RUB} ₽", callback_data="paid_done")],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data="choose_pay")],
        ]
    )
    await call.message.edit_text(
        f"💳 <b>Оплата переводом на карту ({PRICE_RUB} ₽)</b>\n\n"
        f"Переведите ровно <b>{PRICE_RUB} ₽</b> на карту:\n"
        f"<code>{html.escape(str(PAY_INFO))}</code>\n\n"
        f"После перевода нажмите кнопку <b>«✅ Я перевёл {PRICE_RUB} ₽»</b> — ключ придёт сразу после проверки.",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await call.answer()


@dp.callback_query(F.data == "paid_done")
async def cb_paid_done(call: types.CallbackQuery):
    uid = str(call.from_user.id)
    user = get_user(call.from_user.id, call.from_user.username or call.from_user.first_name)
    adm_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=f"✅ Выдать ключ (+{SUB_DAYS} дн.)", callback_data=f"ok_{uid}"),
                InlineKeyboardButton(text="❌ Не пришло", callback_data=f"no_{uid}"),
            ]
        ]
    )
    await bot.send_message(
        ADMIN_ID,
        f"💰 <b>Перевод {PRICE_RUB} ₽ на Ozon Банк?</b>\n"
        f"От: <b>{html.escape(user['name'])}</b> (<code>{uid}</code>)",
        reply_markup=adm_kb,
        parse_mode="HTML",
    )
    await call.message.edit_text(
        "⏳ <b>Заявка отправлена на проверку!</b> Ключ и инструкция придут в этот чат сразу после подтверждения.",
        parse_mode="HTML",
    )
    await call.answer()


@dp.callback_query(F.data == "pay_crypto")
async def cb_pay_crypto(call: types.CallbackQuery):
    get_user(call.from_user.id, call.from_user.username or call.from_user.first_name)
    url = await asyncio.to_thread(create_crypto_invoice, call.from_user.id)
    if not url:
        await call.answer("Ошибка создания счёта CryptoBot!", show_alert=True)
        return

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"💸 Перейти к оплате ({PRICE_RUB} ₽)", url=url)],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data="choose_pay")],
        ]
    )
    await call.message.edit_text(
        f"⚡ <b>Автооплата через CryptoBot ({PRICE_RUB} ₽)</b>\n\n"
        "Нажмите кнопку ниже — ключ и инструкция придут автоматически через 5–10 секунд после оплаты.",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await call.answer()


@dp.callback_query(F.data == "to_start")
async def cb_to_start(call: types.CallbackQuery):
    user = get_user(call.from_user.id, call.from_user.username or call.from_user.first_name)
    if is_sub_active(user["exp"]):
        await call.message.edit_text(
            f"✅ <b>Ваша подписка активна до {user['exp']}</b>",
            reply_markup=active_menu_kb(),
            parse_mode="HTML",
        )
    else:
        await call.message.edit_text(WELCOME_TEXT, reply_markup=start_kb, parse_mode="HTML")
    await call.answer()


@dp.callback_query(F.data == "my_key")
async def cb_my_key(call: types.CallbackQuery):
    user = get_user(call.from_user.id, call.from_user.username or call.from_user.first_name)
    if not is_sub_active(user["exp"]):
        await call.message.edit_text(WELCOME_TEXT, reply_markup=start_kb, parse_mode="HTML")
        await call.answer("Срок действия подписки истёк.", show_alert=True)
        return

    back_kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="⬅️ Назад", callback_data="to_start")]]
    )
    await call.message.edit_text(
        key_and_guide_text(user["sub_id"], user["exp"]),
        reply_markup=back_kb,
        parse_mode="HTML",
    )
    await call.answer()


@dp.callback_query(F.data.startswith("ok_"))
async def cb_ok(call: types.CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        await call.answer()
        return

    uid = call.data.replace("ok_", "", 1)
    users = load_users()
    if uid not in users:
        await call.answer("Пользователь не найден.", show_alert=True)
        return

    new_exp = calc_new_exp(users[uid]["exp"])
    users[uid]["exp"] = new_exp
    save_users(users)

    synced = await asyncio.to_thread(
        xui_sync_client,
        users[uid]["email"],
        new_exp,
        users[uid]["sub_id"],
    )
    note = "✅ Ключ создан в 3X-UI" if synced else "⚠️ Проверьте XUI_URL/логин в config.py"

    await call.message.edit_text(
        f"✅ Выдан доступ <b>{html.escape(users[uid]['name'])}</b> до <b>{new_exp}</b>\n{note}",
        parse_mode="HTML",
    )
    try:
        await bot.send_message(
            int(uid),
            key_and_guide_text(users[uid]["sub_id"], new_exp),
            parse_mode="HTML",
        )
    except Exception as e:
        logger.error("Не удалось отправить ключ пользователю %s: %s", uid, e)
    await call.answer("Доступ выдан")


@dp.callback_query(F.data.startswith("no_"))
async def cb_no(call: types.CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        await call.answer()
        return

    uid = call.data.replace("no_", "", 1)
    await call.message.edit_text(f"❌ Отклонено (<code>{uid}</code>).", parse_mode="HTML")
    try:
        await bot.send_message(
            int(uid),
            f"❌ Перевод на {PRICE_RUB} ₽ не найден. Проверьте реквизиты и попробуйте снова.",
            reply_markup=start_kb,
        )
    except Exception as e:
        logger.error("Не удалось отправить отказ пользователю %s: %s", uid, e)
    await call.answer("Отклонено")


@dp.message(F.text == "📊 Системный монитор")
async def sys_mon(message: types.Message):
    if message.from_user.id != ADMIN_ID:
        return

    stats = await asyncio.to_thread(collect_sys_stats)
    xui_ok = "✅" if stats["services"]["x-ui"] else "❌"
    adg_ok = "✅" if stats["services"]["AdGuardHome"] else "❌"

    await message.answer(
        "🖥 <b>Монитор:</b>\n"
        f"⚡ ЦП: <code>{stats['cpu']}%</code> | 🧠 RAM: <code>{stats['ram']}%</code>\n"
        f"💾 Диск: <code>{stats['disk']}%</code> | ⏱ Аптайм: <code>{stats['uptime_d']}д {stats['uptime_h']}ч</code>\n"
        f"🌐 Трафик: ⬆️ <code>{stats['sent_gb']:.1f} ГБ</code> | ⬇️ <code>{stats['recv_gb']:.1f} ГБ</code>\n"
        f"⚙️ Службы: 3X-UI {xui_ok} | AdGuard {adg_ok}",
        parse_mode="HTML",
    )


async def payment_checker():
    while True:
        await asyncio.sleep(5)
        if not PENDING:
            continue
        try:
            ids = ",".join(PENDING.keys())
            items = await asyncio.to_thread(fetch_invoices_status, ids)
            for inv in items:
                inv_id = str(inv["invoice_id"])
                status = inv.get("status")

                if status == "paid" and inv_id in PENDING:
                    uid = PENDING.pop(inv_id)
                    users = load_users()
                    if uid not in users:
                        continue

                    new_exp = calc_new_exp(users[uid]["exp"])
                    users[uid]["exp"] = new_exp
                    save_users(users)

                    synced = await asyncio.to_thread(
                        xui_sync_client,
                        users[uid]["email"],
                        new_exp,
                        users[uid]["sub_id"],
                    )
                    if not synced:
                        try:
                            await bot.send_message(
                                ADMIN_ID,
                                f"⚠️ Пользователь <code>{uid}</code> оплатил через CryptoBot до {new_exp}, "
                                "но синхронизация с 3X-UI не удалась!",
                                parse_mode="HTML",
                            )
                        except Exception as e:
                            logger.error("Не удалось уведомить админа: %s", e)

                    try:
                        await bot.send_message(
                            int(uid),
                            key_and_guide_text(users[uid]["sub_id"], new_exp),
                            parse_mode="HTML",
                        )
                    except Exception as e:
                        logger.error("Не удалось отправить ключ пользователю %s: %s", uid, e)

                elif status == "expired" and inv_id in PENDING:
                    PENDING.pop(inv_id, None)

        except Exception as e:
            logger.exception("Ошибка в payment_checker: %s", e)


async def watchdog():
    alerts = {srv: False for srv in WATCHED_SERVICES}
    while True:
        await asyncio.sleep(60)
        for service in WATCHED_SERVICES:
            try:
                ok = await asyncio.to_thread(is_service_active, service)
                if not ok and not alerts[service]:
                    alerts[service] = True
                    await bot.send_message(
                        ADMIN_ID,
                        f"🚨 Служба <code>{service}</code> упала!",
                        parse_mode="HTML",
                    )
                elif ok and alerts[service]:
                    alerts[service] = False
                    await bot.send_message(
                        ADMIN_ID,
                        f"✅ Служба <code>{service}</code> снова работает.",
                        parse_mode="HTML",
                    )
            except Exception as e:
                logger.error("Ошибка в watchdog для %s: %s", service, e)


async def main():
    tasks = [
        asyncio.create_task(payment_checker()),
        asyncio.create_task(watchdog()),
    ]
    try:
        await dp.start_polling(bot)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
