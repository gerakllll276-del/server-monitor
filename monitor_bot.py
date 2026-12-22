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
    CP_LOGIN,
    CP_SECRET,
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
CRYSTALPAY_API_URL = "https://api.crystalpay.io/v2"
PRICE_RUB = 50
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


def is_sub_active(exp_str: str) -> bool:
    try:
        return datetime.strptime(exp_str, "%Y-%m-%d").date() >= datetime.now().date()
    except ValueError:
        return False


def xui_login() -> requests.Session | None:
    base_url = XUI_URL.rstrip("/")
    s = requests.Session()
    s.verify = False
    try:
        res = s.post(
            f"{base_url}/login",
            data={"username": XUI_USER, "password": XUI_PASS},
            timeout=5,
        )
        if res.status_code == 200 and res.json().get("success"):
            return s
    except Exception as e:
        logger.error("Ошибка авторизации в 3X-UI: %s", e)
    s.close()
    return None


def xui_sync_client(email: str, exp_date_str: str, sub_id: str) -> bool:
    s = xui_login()
    if not s:
        return False

    base_url = XUI_URL.rstrip("/")
    exp_dt = datetime.strptime(exp_date_str, "%Y-%m-%d") + timedelta(hours=23, minutes=59)
    exp_ms = int(exp_dt.timestamp() * 1000)

    try:
        with s:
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


def xui_get_traffic(email: str) -> float:
    s = xui_login()
    if not s:
        return 0.0

    base_url = XUI_URL.rstrip("/")
    try:
        with s:
            res = s.get(
                f"{base_url}/panel/api/inbounds/getClientTraffics/{email}",
                timeout=5,
            ).json()
            if res.get("success") and res.get("obj"):
                obj = res["obj"]
                return (obj.get("up", 0) + obj.get("down", 0)) / (1024**3)
    except Exception as e:
        logger.error("Ошибка получения трафика для %s: %s", email, e)
    return 0.0


def build_profile_text(uid: int, u: dict, traffic_gb: float) -> str:
    active = is_sub_active(u["exp"])
    status_str = f"✅ Активна (до {u['exp']})" if active else "❌ Не оплачена"
    start_date = u.get("start", "—")
    name = html.escape(str(u.get("name", "")))

    return (
        f"🪪 <b>ID:</b> <code>{uid}</code>\n"
        f"👤 <b>Профиль:</b> <code>{name}</code>\n\n"
        f"ℹ️ <b>Информация о подписке:</b>\n"
        f"├ <b>Сервер:</b> Германия 🇩🇪 (High-Speed DNS / Reality)\n"
        f"├ <b>Тариф:</b> {SUB_DAYS} дней — {PRICE_RUB} ₽\n"
        f"├ <b>Статус:</b> {status_str}\n"
        f"├ <b>Дата начала:</b> {start_date}\n"
        f"├ <b>Дата окончания:</b> {u['exp']}\n"
        f"└ <b>Лимит устройств:</b> {DEVICE_LIMIT} (привязка по IP)\n\n"
        f"📊 <b>Использование трафика:</b>\n"
        f"└ <b>Общий:</b> <code>{traffic_gb:.2f} ГБ</code> из ∞"
    )


def client_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔌 Подключиться", callback_data="c_connect")],
            [InlineKeyboardButton(text=f"💳 Оплатить / Продлить ({PRICE_RUB} ₽)", callback_data="c_pay")],
            [InlineKeyboardButton(text="📖 Инструкция", callback_data="c_help")],
        ]
    )


def create_cp_invoice(uid: int) -> str | None:
    payload = {
        "auth_login": CP_LOGIN,
        "auth_secret": CP_SECRET,
        "amount": PRICE_RUB,
        "amount_currency": "RUB",
        "type": "purchase",
        "description": f"House Cloud DNS — подписка на {SUB_DAYS} дней ({DEVICE_LIMIT} устройство)",
        "lifetime": 60,
    }
    try:
        resp = requests.post(
            f"{CRYSTALPAY_API_URL}/invoice/create/",
            json=payload,
            timeout=10,
        )
        data = resp.json()
        if resp.ok and not data.get("error"):
            PENDING[str(data["id"])] = str(uid)
            return data["url"]
        logger.error("Ошибка создания счёта CrystalPay: %s", data)
    except Exception as e:
        logger.exception("Исключение при создании счёта CrystalPay: %s", e)
    return None


def fetch_cp_invoice_state(inv_id: str) -> str | None:
    resp = requests.post(
        f"{CRYSTALPAY_API_URL}/invoice/info/",
        json={
            "auth_login": CP_LOGIN,
            "auth_secret": CP_SECRET,
            "id": inv_id,
        },
        timeout=8,
    )
    data = resp.json()
    if resp.ok and not data.get("error"):
        return data.get("state")
    logger.error("Ошибка проверки счёта %s в CrystalPay: %s", inv_id, data)
    return None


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


@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    if message.from_user.id == ADMIN_ID:
        await message.answer(
            "🖥 <b>Системный монитор активен.</b>\n"
            f"Оплата по картам РФ / СБП через CrystalPay и выдача ключей ({DEVICE_LIMIT} устройство) работают автоматически.",
            reply_markup=admin_kb,
            parse_mode="HTML",
        )
        return

    user = get_or_create_user(
        message.from_user.id,
        message.from_user.username or message.from_user.first_name,
    )
    traffic = await asyncio.to_thread(xui_get_traffic, user["email"])
    await message.answer(
        build_profile_text(message.from_user.id, user, traffic),
        reply_markup=client_kb(),
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "c_back")
async def cb_back(call: types.CallbackQuery):
    user = get_or_create_user(
        call.from_user.id,
        call.from_user.username or call.from_user.first_name,
    )
    traffic = await asyncio.to_thread(xui_get_traffic, user["email"])
    await call.message.edit_text(
        build_profile_text(call.from_user.id, user, traffic),
        reply_markup=client_kb(),
        parse_mode="HTML",
    )
    await call.answer()


@dp.callback_query(F.data == "c_connect")
async def cb_connect(call: types.CallbackQuery):
    user = get_or_create_user(
        call.from_user.id,
        call.from_user.username or call.from_user.first_name,
    )
    if not is_sub_active(user["exp"]):
        await call.answer(
            f"Сначала оплатите подписку ({PRICE_RUB} ₽ / {SUB_DAYS} дней)!",
            show_alert=True,
        )
        return

    sub_link = html.escape(f"{SUB_URL}{user['sub_id']}")
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="⬅️ Назад в профиль", callback_data="c_back")]]
    )
    await call.message.edit_text(
        f"🔌 <b>Ваша личная ссылка подписки (строго {DEVICE_LIMIT} устройство):</b>\n\n"
        f"<code>{sub_link}</code>\n\n"
        "1. Нажмите на ссылку выше, чтобы скопировать её.\n"
        "2. Откройте <b>Happ</b> или <b>MantaRay</b> → нажмите <b>«+»</b> → <b>«Импорт из буфера обмена»</b>.\n"
        "3. Выберите сервер и включите соединение.",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await call.answer()


@dp.callback_query(F.data == "c_pay")
async def cb_pay(call: types.CallbackQuery):
    get_or_create_user(
        call.from_user.id,
        call.from_user.username or call.from_user.first_name,
    )
    url = await asyncio.to_thread(create_cp_invoice, call.from_user.id)
    if not url:
        await call.answer(
            "Ошибка создания счёта! Проверьте CP_LOGIN / CP_SECRET в config.py",
            show_alert=True,
        )
        return

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"💳 Оплатить {PRICE_RUB} ₽ (Карта РФ / СБП)", url=url)],
            [InlineKeyboardButton(text="⬅️ Назад в профиль", callback_data="c_back")],
        ]
    )
    await call.message.edit_text(
        f"💳 <b>Оплата подписки — {PRICE_RUB} ₽ ({SUB_DAYS} дней)</b>\n\n"
        "1. Нажмите кнопку ниже и выберите оплату <b>банковской картой РФ</b> или через <b>СБП</b>.\n"
        "2. После успешного платежа подписка активируется <b>автоматически через 5–10 секунд</b> — "
        "просто нажмите <b>«🔌 Подключиться»</b>.",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await call.answer()


@dp.callback_query(F.data == "c_help")
async def cb_help(call: types.CallbackQuery):
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="⬅️ Назад в профиль", callback_data="c_back")]]
    )
    await call.message.edit_text(
        "📖 <b>Инструкция по подключению:</b>\n\n"
        "• <b>Android:</b> установите <b>Happ</b> или <b>MantaRay</b> (Google Play / GitHub).\n"
        "• <b>iPhone / iPad:</b> установите <b>Happ</b> или <b>Streisand</b> (App Store).\n"
        "• <b>Windows / Mac:</b> установите <b>Hiddify</b> или <b>v2rayN</b>.\n\n"
        "После оплаты скопируйте ссылку в разделе <b>«🔌 Подключиться»</b> и добавьте через буфер обмена. "
        f"Ключ привязывается к <b>{DEVICE_LIMIT} устройству</b>.",
        reply_markup=kb,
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

        for inv_id, uid in list(PENDING.items()):
            try:
                state = await asyncio.to_thread(fetch_cp_invoice_state, inv_id)
                if state == "payed":
                    PENDING.pop(inv_id, None)
                    users = load_users()
                    if uid not in users:
                        continue

                    cur = datetime.strptime(users[uid]["exp"], "%Y-%m-%d")
                    if cur.date() < datetime.now().date():
                        users[uid]["start"] = datetime.now().strftime("%Y-%m-%d")
                    base_dt = cur if cur > datetime.now() else datetime.now()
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
                                "но синхронизация с 3X-UI не удалась!",
                                parse_mode="HTML",
                            )
                        except Exception as e:
                            logger.error("Не удалось уведомить админа: %s", e)

                    try:
                        await bot.send_message(
                            int(uid),
                            f"🎉 <b>Оплата {PRICE_RUB} ₽ прошла! Подписка активна до {new_exp}.</b>\n"
                            "Нажмите «🔌 Подключиться», чтобы забрать ключ.",
                            reply_markup=client_kb(),
                            parse_mode="HTML",
                        )
                    except Exception as e:
                        logger.error("Не удалось отправить уведомление пользователю %s: %s", uid, e)

                elif state in ("expired", "failed", "unavailable"):
                    PENDING.pop(inv_id, None)

            except Exception as e:
                logger.exception("Ошибка в payment_checker для счёта %s: %s", inv_id, e)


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
