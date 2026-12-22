import asyncio, json, os, time, uuid, subprocess
from datetime import datetime, timedelta
import psutil, requests, urllib3
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.types import ReplyKeyboardMarkup, KeyboardButton, InlineKeyboardMarkup, InlineKeyboardButton
from config import BOT_TOKEN, ADMIN_ID, XUI_URL, XUI_USER, XUI_PASS, SUB_URL, CRYPTO_TOKEN

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
USERS_FILE = "/root/server_bot/users.json"
PENDING = {}

admin_kb = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="📊 Системный монитор")]], resize_keyboard=True)

def load_users():
    if not os.path.exists(USERS_FILE): return {}
    try:
        with open(USERS_FILE, "r", encoding="utf-8") as f: return json.load(f)
    except Exception: return {}

def save_users(data):
    with open(USERS_FILE, "w", encoding="utf-8") as f: json.dump(data, f, ensure_ascii=False, indent=2)

def xui_login():
    s = requests.Session()
    s.verify = False
    try:
        res = s.post(f"{XUI_URL}/login", data={"username": XUI_USER, "password": XUI_PASS}, timeout=5)
        if res.status_code == 200 and res.json().get("success"): return s
    except Exception: pass
    return None

def xui_sync_client(email, exp_date_str, sub_id):
    s = xui_login()
    if not s: return False
    exp_ms = int((datetime.strptime(exp_date_str, "%Y-%m-%d") + timedelta(hours=23, minutes=59)).timestamp() * 1000)
    inbounds_res = s.get(f"{XUI_URL}/panel/api/inbounds/list", timeout=5).json()
    if not inbounds_res.get("success"): return False
    for ib in inbounds_res.get("obj", []):
        ib_id = ib["id"]
        settings = json.loads(ib["settings"])
        clients = settings.get("clients", [])
        found = next((c for c in clients if c.get("email") == email), None)
        if found:
            found["expiryTime"], found["enable"], found["subId"], found["limitIp"] = exp_ms, True, sub_id, 1
            s.post(f"{XUI_URL}/panel/api/inbounds/updateClient/{found['id']}", json={"id": ib_id, "settings": json.dumps({"clients": [found]})}, timeout=5)
        else:
            new_c = {"id": str(uuid.uuid4()), "flow": "xtls-rprx-vision" if str(ib.get("port")) == "443" else "", "email": email, "limitIp": 1, "totalGB": 0, "expiryTime": exp_ms, "enable": True, "tgId": "", "subId": sub_id}
            s.post(f"{XUI_URL}/panel/api/inbounds/addClient", json={"id": ib_id, "settings": json.dumps({"clients": [new_c]})}, timeout=5)
    return True

def get_user(tg_id, name):
    users = load_users()
    uid = str(tg_id)
    if uid not in users:
        users[uid] = {"name": name or f"user_{uid[-4:]}", "email": f"tg_{uid}", "sub_id": uuid.uuid4().hex[:12], "exp": (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")}
        save_users(users)
    return users[uid]

def create_crypto_invoice(uid):
    headers = {"Crypto-Pay-API-Token": CRYPTO_TOKEN}
    payload = {"currency_type": "fiat", "fiat": "RUB", "amount": "50", "description": "House VPN — 30 дней (1 устройство)", "expires_in": 3600}
    try:
        r = requests.post("https://crypt.bot", headers=headers, json=payload, timeout=10).json()
        if r.get("ok"):
            inv = r["result"]
            PENDING[str(inv["invoice_id"])] = str(uid)
            return inv["bot_invoice_url"]
    except Exception: pass
    return None

def key_and_guide_text(sub_id, exp_str):
    return (
        f"🎉 **Оплата прошла! Доступ активирован до {exp_str}**\n\n"
        f"🔑 **Ваша личная ссылка подписки (строго на 1 устройство):**\n"
        f"`{SUB_URL}{sub_id}`\n\n"
        f"⚠️ *Ключ привязывается к 1 IP-адресу. При передаче ссылки другому человеку доступ автоматически блокируется.*\n\n"
        f"📖 **Инструкция по подключению:**\n"
        f"1. Скачайте **Happ** или **MantaRay** (Android), **Happ** / **Streisand** (iOS), **Hiddify** / **v2rayN** (ПК).\n"
        f"2. Нажмите на ссылку выше, чтобы скопировать её.\n"
        f"3. В приложении нажмите **«+»** → **«Импорт из буфера обмена»** и включите соединение."
    )

WELCOME_TEXT = (
    "🛡 **House VPN — персональный быстрый доступ в сеть**\n\n"
    "• **Локация:** Германия 🇩🇪 (высокая скорость без просадок)\n"
    "• **Протоколы:** VLESS Reality / XHTTP (максимальная маскировка)\n"
    "• **Лимит:** **строго 1 устройство** на ключ, трафик безлимитный\n"
    "• **Тариф:** **50 ₽ / 30 дней**\n\n"
    "Нажмите кнопку ниже для автоматической оплаты и мгновенного получения ключа:"
)

start_kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="💳 Оплатить подписку (50 ₽)", callback_data="pay_step")]])

@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    if message.from_user.id == ADMIN_ID:
        await message.answer("🖥 **Системный монитор активен.**\nОплата и выдача ключей (лимит 1 устройство) работают автоматически.", reply_markup=admin_kb, parse_mode="Markdown")
        return
    u = get_user(message.from_user.id, message.from_user.username or message.from_user.first_name)
    if datetime.strptime(u["exp"], "%Y-%m-%d").date() >= datetime.now().date():
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔑 Показать ключ и инструкцию", callback_data="my_key")],
            [InlineKeyboardButton(text="💳 Продлить ещё на 30 дней (50 ₽)", callback_data="pay_step")]
        ])
        await message.answer(f"✅ **Ваша подписка активна до {u['exp']}**", reply_markup=kb, parse_mode="Markdown")
    else:
        await message.answer(WELCOME_TEXT, reply_markup=start_kb, parse_mode="Markdown")

@dp.callback_query(F.data == "pay_step")
async def cb_pay(call: types.CallbackQuery):
    get_user(call.from_user.id, call.from_user.username or call.from_user.first_name)
    url = create_crypto_invoice(call.from_user.id)
    if not url:
        await call.answer("Ошибка создания счёта! Проверьте CRYPTO_TOKEN в config.py", show_alert=True)
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💸 Перейти к оплате (50 ₽)", url=url)],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="to_start")]
    ])
    await call.message.edit_text("💳 **Счёт на 50 ₽ (30 дней, 1 устройство) готов!**\n\nНажмите кнопку ниже для оплаты — ключ и инструкция придут сюда автоматически через 5–10 секунд после платежа.", reply_markup=kb, parse_mode="Markdown")

@dp.callback_query(F.data == "to_start")
async def cb_to_start(call: types.CallbackQuery):
    await call.message.edit_text(WELCOME_TEXT, reply_markup=start_kb, parse_mode="Markdown")

@dp.callback_query(F.data == "my_key")
async def cb_my_key(call: types.CallbackQuery):
    u = get_user(call.from_user.id, call.from_user.username or call.from_user.first_name)
    await call.message.edit_text(key_and_guide_text(u["sub_id"], u["exp"]), parse_mode="Markdown")

@dp.message(F.text == "📊 Системный монитор")
async def sys_mon(message: types.Message):
    if message.from_user.id != ADMIN_ID: return
    cpu, ram, disk, net = psutil.cpu_percent(0.5), psutil.virtual_memory(), psutil.disk_usage("/"), psutil.net_io_counters()
    sec = int(time.time() - psutil.boot_time())
    xui_ok = "✅" if subprocess.run(["systemctl", "is-active", "x-ui"], capture_output=True, text=True).stdout.strip() == "active" else "❌"
    adg_ok = "✅" if subprocess.run(["systemctl", "is-active", "AdGuardHome"], capture_output=True, text=True).stdout.strip() == "active" else "❌"
    await message.answer(f"🖥 **Монитор:**\n⚡ ЦП: `{cpu}%` | 🧠 RAM: `{ram.percent}%`\n💾 Диск: `{disk.percent}%` | ⏱ Аптайм: `{sec//86400}д {(sec%86400)//3600}ч`\n🌐 Трафик: ⬆️ `{net.bytes_sent/(1024**3):.1f} ГБ` | ⬇️ `{net.bytes_recv/(1024**3):.1f} ГБ`\n⚙️ Службы: 3X-UI {xui_ok} | AdGuard {adg_ok}", parse_mode="Markdown")

async def payment_checker():
    headers = {"Crypto-Pay-API-Token": CRYPTO_TOKEN}
    while True:
        await asyncio.sleep(5)
        if not PENDING: continue
        try:
            ids = ",".join(PENDING.keys())
            r = requests.get(f"https://crypt.bot{ids}", headers=headers, timeout=8).json()
            if r.get("ok"):
                for inv in r["result"].get("items", []):
                    inv_id = str(inv["invoice_id"])
                    if inv["status"] == "paid" and inv_id in PENDING:
                        uid = PENDING.pop(inv_id)
                        users = load_users()
                        if uid in users:
                            cur = datetime.strptime(users[uid]["exp"], "%Y-%m-%d")
                            new_exp = ((cur if cur > datetime.now() else datetime.now()) + timedelta(days=30)).strftime("%Y-%m-%d")
                            users[uid]["exp"] = new_exp
                            save_users(users)
                            xui_sync_client(users[uid]["email"], new_exp, users[uid]["sub_id"])
                            await bot.send_message(int(uid), key_and_guide_text(users[uid]["sub_id"], new_exp), parse_mode="Markdown")
                    elif inv["status"] == "expired" and inv_id in PENDING:
                        PENDING.pop(inv_id)
        except Exception: pass

async def watchdog():
    alerts = {"x-ui": False, "AdGuardHome": False}
    while True:
        await asyncio.sleep(60)
        for s in ("x-ui", "AdGuardHome"):
            ok = subprocess.run(["systemctl", "is-active", s], capture_output=True, text=True).stdout.strip() == "active"
            if not ok and not alerts[s]:
                alerts[s] = True
                try: await bot.send_message(ADMIN_ID, f"🚨 Служба **{s}** упала!", parse_mode="Markdown")
                except Exception: pass
            elif ok and alerts[s]:
                alerts[s] = False

async def main():
    asyncio.create_task(payment_checker())
    asyncio.create_task(watchdog())
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
