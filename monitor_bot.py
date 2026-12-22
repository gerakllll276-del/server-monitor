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
        [InlineKeyboardButton(text=f"💳 Оплатить подписку ({PRICE_RUB} ₽)", callback_data="pay_step")]
    ]
)

WELCOME_TEXT = (
    "🛡 <b>House VPN — быстрый и стабильный доступ в сеть</b>\n\n"
    "• <b>Локация:</b> Германия 🇩🇪 (высокая скорость без просадок)\n"
    "• <b>Протоколы:</b> VLESS Reality / XHTTP (максимальная маскировка трафика)\n"
    "• <b>Лимит:</b> до 3 устройств, без ограничений по трафику\n"
    f"• <b>Тариф:</b> <b>{PRICE_RUB} ₽ / {SUB_DAYS} дней</b>\n\n"
    "Нажмите кнопку ниже для автоматической оплаты и мгновенного получения ключа:"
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
                        "limitIp": 3,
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
        "description": f"House VPN — подписка на {SUB_DAYS} дней",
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


def key_and_guide_text(sub_id: str, exp_str: str, paid: bool = False) -> str:
    header = (
        f"🎉 <b>Оплата прошла! Доступ активирован до {exp_str}</b>"
        if paid
        else f"🔑 <b>Ваша подписка активна до {exp_str}</b>"
    )
    sub_link = html.escape(f"{SUB_URL}{sub_id}")
    return (
        f"{header}\n\n"
        f"🔑 <b>Ваша персональная ссылка подписки (нажмите, чтобы скопировать):</b>\n"
        f"<code>{sub_link}</code>\n\n"
        f"📖 <b>Пошаговая инструкция по подключению:</b>\n\n"
        f"<b>1. Скачайте приложение под ваше устройство:</b>\n"
        f"• <b>Android:</b> <b>Happ</b> или <b>MantaRay</b> (Google Play / GitHub)\n"
        f"• <b>iPhone / iPad:</b> <b>Happ</b> или <b>Streisand</b> (App Store)\n"
        f"• <b>Windows / Mac:</b> <b>Hiddify</b> или <b>v2rayN</b>\n\n"
        f"<b>2. Добавьте ключ в приложение:</b>\n"
        f"• Скопируйте ссылку выше одним нажатием.\n"
        f"• Откройте приложение → нажмите <b>«+»</b> → выберите <b>«Импорт из буфера обмена»</b> (или <i>Добавить из буфера</i>).\n"
        f"• Выберите любой сервер из списка и нажмите кнопку подключения."
    )


def active_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔑 Показать ключ и инструкцию", callback_data="my_key")],
            [InlineKeyboardButton(text=f"💳 Продлить ещё на {SUB_DAYS} дней ({PRICE_RUB} ₽)", callback_data="pay_step")],
        ]
    )


@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    if message.from_user.id == ADMIN_ID:
        await message.answer(
            "🖥 <b>Системный монитор активен.</b>\n"
            "Оплата и выдача ключей пользователям работают полностью автоматически.",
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


@dp.callback_query(F.data == "pay_step")
async def cb_pay(call: types.CallbackQuery):
    get_user(call.from_user.id, call.from_user.username or call.from_user.first_name)
    url = await asyncio.to_thread(create_crypto_invoice, call.from_user.id)
    if not url:
        await call.answer("Ошибка создания счёта, проверьте CRYPTO_TOKEN!", show_alert=True)
        return

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"💸 Перейти к оплате ({PRICE_RUB} ₽)", url=url)],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data="to_start")],
        ]
    )
    await call.message.edit_text(
        f"💳 <b>Счёт на {PRICE_RUB} ₽ ({SUB_DAYS} дней) сформирован!</b>\n\n"
        f"1. Нажмите <b>«💸 Перейти к оплате ({PRICE_RUB} ₽)»</b> (можно оплатить картой через P2P или криптовалютой в CryptoBot).\n"
        "2. Сразу после оплаты ключ и инструкция <b>автоматически придут в этот чат</b> в течение 5–10 секунд.",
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
        key_and_guide_text(user["sub_id"], user["exp"], paid=False),
        reply_markup=back_kb,
        parse_mode="HTML",
    )
    await call.answer()


@dp.message(F.text == "📊 Системный монитор")
async def sys_mon(message: types.Message):
    if message.from_user.id != ADMIN_ID:
        return

    stats = await asyncio.to_thread(collect_sys_stats)
    xui_ok = "✅" if stats["services"]["x-ui"] else "❌"
    adg_ok = "✅" if stats["services"]["AdGuardHome"] else "❌"

    await message.answer(
        "🖥 <b>Системный монитор:</b>\n\n"
        f"⚡ <b>ЦП:</b> <code>{stats['cpu']}%</code> | 🧠 <b>RAM:</b> <code>{stats['ram']}%</code>\n"
        f"💾 <b>Диск:</b> <code>{stats['disk']}%</code> | ⏱ <b>Аптайм:</b> <code>{stats['uptime_d']}д {stats['uptime_h']}ч</code>\n"
        f"🌐 <b>Трафик:</b> ⬆️ <code>{stats['sent_gb']:.1f} ГБ</code> | ⬇️ <code>{stats['recv_gb']:.1f} ГБ</code>\n"
        f"⚙️ <b>Службы:</b> 3X-UI {xui_ok} | AdGuard {adg_ok}",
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

                    cur_exp = datetime.strptime(users[uid]["exp"], "%Y-%m-%d")
                    base_dt = cur_exp if cur_exp > datetime.now() else datetime.now()
                    new_exp = (base_dt + timedelta(days=SUB_DAYS)).strftime("%Y-%m-%d")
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
                                f"⚠️ Пользователь <code>{uid}</code> оплатил подписку до {new_exp}, "
                                f"но синхронизация с 3X-UI не удалась!",
                                parse_mode="HTML",
                            )
                        except Exception as e:
                            logger.error("Не удалось уведомить админа: %s", e)

                    try:
                        await bot.send_message(
                            int(uid),
                            key_and_guide_text(users[uid]["sub_id"], new_exp, paid=True),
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
                        f"🚨 <b>ВНИМАНИЕ!</b> Служба <code>{service}</code> упала!",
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
