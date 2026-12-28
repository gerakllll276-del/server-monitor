cp /root/server_bot/bot.py /root/server_bot/bot.py.bak && cat << 'EOF' > /root/server_bot/bot.py
import asyncio, json, os, uuid, subprocess, secrets
from datetime import datetime, timedelta
import requests, urllib3
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, ReplyKeyboardMarkup, KeyboardButton
from config import BOT_TOKEN, ADMIN_ID, XUI_URL, XUI_USER, XUI_PASS, PAY_INFO, SUB_URL, CRYPTO_TOKEN

urllib3.disable_warnings()
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
USERS_FILE = "/root/server_bot/users.json"
PENDING = {}

TARIFFS = {
    "1m": {"days": 30, "price": 50, "label": "🔥 1 месяц — 50 ₽"},
    "3m": {"days": 90, "price": 130, "label": "⚡️ 3 месяца — 130 ₽ (выгода 20 ₽)"},
    "6m": {"days": 180, "price": 240, "label": "💎 6 месяцев — 240 ₽ (выгода 60 ₽)"},
}


def load_users():
    if os.path.exists(USERS_FILE):
        with open(USERS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_users(data):
    with open(USERS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def xui_login():
    s = requests.Session()
    s.verify = False
    try:
        r = s.post(f"{XUI_URL}/login", data={"username": XUI_USER, "password": XUI_PASS}, timeout=5).json()
        if r.get("success"):
            return s
    except Exception:
        pass
    return None


def xui_sync_client(email, exp_date_str, sub_id, enable=True):
    s = xui_login()
    if not s:
        return False
    try:
        exp_ms = int((datetime.strptime(exp_date_str, "%Y-%m-%d") + timedelta(hours=23, minutes=59)).timestamp() * 1000)
        inbounds_res = s.get(f"{XUI_URL}/panel/api/inbounds/list", timeout=5).json()
        if not inbounds_res.get("success"):
            return False
        for ib in inbounds_res.get("obj", []):
            if not ib.get("enable", True):
                continue
            ib_id = ib["id"]
            c_email = email if ib_id == 1 else f"{email}_in{ib_id}"
            settings = json.loads(ib["settings"])
            clients = settings.get("clients", [])
            found = next((c for c in clients if c.get("email") == c_email), None)
            if found:
                found["expiryTime"], found["enable"], found["subId"], found["limitIp"] = exp_ms, enable, sub_id, 2
                s.post(
                    f"{XUI_URL}/panel/api/inbounds/updateClient/{found['id']}",
                    json={"id": ib_id, "settings": json.dumps({"clients": [found]})},
                    timeout=5,
                )
            elif enable:
                new_c = {
                    "id": str(uuid.uuid4()),
                    "flow": "xtls-rprx-vision" if str(ib.get("port")) == "443" else "",
                    "email": c_email,
                    "limitIp": 2,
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
    except Exception:
        return False


def xui_get_traffic(email):
    s = xui_login()
    if not s:
        return 0.0
    total = 0.0
    for suffix in ("", "_in2"):
        try:
            res = s.get(f"{XUI_URL}/panel/api/inbounds/getClientTraffics/{email}{suffix}", timeout=4).json()
            if res.get("success") and res.get("obj"):
                total += (res["obj"].get("up", 0) + res["obj"].get("down", 0)) / (1024 ** 3)
        except Exception:
            pass
    return total


def get_or_create_user(tg_id, username, ref_by=None):
    users = load_users()
    uid = str(tg_id)
    if uid not in users:
        today = datetime.now().strftime("%Y-%m-%d")
        exp = (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%d")
        sub_id = secrets.token_hex(8)
        email = f"{username or 'user'}_{uid[:5]}"
        users[uid] = {
            "name": f"@{username}" if username else f"ID {uid}",
            "email": email,
            "sub_id": sub_id,
            "start": today,
            "exp": exp,
            "banned": False,
            "trial_used": True,
            "ref_by": ref_by,
            "refs": 0,
        }
        save_users(users)
        xui_sync_client(email, exp, sub_id, True)
        if ref_by and str(ref_by) in users and str(ref_by) != uid:
            users[str(ref_by)]["refs"] = users[str(ref_by)].get("refs", 0) + 1
            save_users(users)
    return users[uid]


def is_active(u):
    if u.get("banned"):
        return False
    return datetime.strptime(u["exp"], "%Y-%m-%d") >= datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)


def main_reply_kb(uid):
    rows = [
        [KeyboardButton(text="🚀 Подключиться"), KeyboardButton(text="👤 Мой профиль")],
        [KeyboardButton(text="💳 Продлить доступ"), KeyboardButton(text="🎁 Пригласить друга")],
    ]
    if int(uid) == int(ADMIN_ID):
        rows.append([KeyboardButton(text="⚙️ Админка"), KeyboardButton(text="📊 Сервер")])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def home_inline_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🚀 Подключиться в 2 клика", callback_data="menu_connect")],
        [
            InlineKeyboardButton(text="👤 Мой профиль", callback_data="menu_profile"),
            InlineKeyboardButton(text="💳 Продлить", callback_data="menu_pay"),
        ],
        [
            InlineKeyboardButton(text="🎁 Бонус +7 дней за друга", callback_data="menu_ref"),
            InlineKeyboardButton(text="💬 Поддержка", callback_data="menu_help"),
        ],
    ])


def build_profile_text(uid, u):
    active = is_active(u)
    days_left = max(0, (datetime.strptime(u["exp"], "%Y-%m-%d") - datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)).days)
    status = f"🟢 Активна (осталось {days_left} дн.)" if active else ("⛔️ Заблокирована" if u.get("banned") else "🔴 Истекла")
    gb = xui_get_traffic(u["email"])
    return (
        f"👤 **Личный кабинет — {u['name']}**\n\n"
        f"├ **Статус:** {status}\n"
        f"├ **Действует до:** `{u['exp']}`\n"
        f"├ **Локации:** 🇩🇪 Германия + 🇷🇺 Мост (Обход МТС)\n"
        f"├ **Лимит устройств:** до 2 одновременно\n"
        f"└ **Трафик:** `{gb:.2f} ГБ`\n\n"
        f"💡 _Нажми «Подключиться», чтобы получить ссылку и инструкцию под твой телефон._"
    )


def create_cp_invoice(uid, tariff_key):
    if not CRYPTO_TOKEN:
        return None
    t = TARIFFS[tariff_key]
    try:
        r = requests.post(
            "https://pay.crypt.bot/api/createInvoice",
            headers={"Crypto-Pay-API-Token": CRYPTO_TOKEN},
            json={
                "currency_type": "fiat",
                "fiat": "RUB",
                "amount": str(t["price"]),
                "description": f"Подписка ({t['days']} дн.)",
                "payload": f"{uid}:{tariff_key}",
            },
            timeout=6,
        ).json()
        if r.get("ok"):
            inv = r["result"]
            PENDING[str(inv["invoice_id"])] = {"uid": str(uid), "days": t["days"]}
            return inv["bot_invoice_url"]
    except Exception:
        pass
    return None


@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    args = message.text.split()
    ref_by = args[1] if len(args) > 1 and args[1].isdigit() else None
    is_new = str(message.from_user.id) not in load_users()
    get_or_create_user(message.from_user.id, message.from_user.username, ref_by)
    bonus_msg = "\n🎁 **Тебе активирован бесплатный тест на 3 дня!**\n" if is_new else ""
    text = (
        f"⚡️ **Добро пожаловать в личный шлюз!**\n"
        f"{bonus_msg}\n"
        f"• Высокая скорость без рекламы и задержек\n"
        f"• Работает на Wi-Fi и при жёстких ограничениях мобильной сети\n"
        f"• Подключение за 30 секунд на iPhone, Android и ПК\n\n"
        f"Выбери нужное действие ниже 👇"
    )
    await message.answer(text, reply_markup=main_reply_kb(message.from_user.id), parse_mode="Markdown")
    await message.answer("📌 **Быстрое меню:**", reply_markup=home_inline_kb(), parse_mode="Markdown")


@dp.message(F.text.in_({"👤 Мой профиль", "/profile"}))
async def msg_profile(message: types.Message):
    u = get_or_create_user(message.from_user.id, message.from_user.username)
    await message.answer(build_profile_text(message.from_user.id, u), reply_markup=home_inline_kb(), parse_mode="Markdown")


@dp.message(F.text == "🚀 Подключиться")
async def msg_connect(message: types.Message):
    u = get_or_create_user(message.from_user.id, message.from_user.username)
    await send_connect_menu(message, u, edit=False)


@dp.message(F.text == "💳 Продлить доступ")
async def msg_pay(message: types.Message):
    await send_pay_menu(message, edit=False)


@dp.message(F.text == "🎁 Пригласить друга")
async def msg_ref(message: types.Message):
    u = get_or_create_user(message.from_user.id, message.from_user.username)
    await send_ref_menu(message, message.from_user.id, u, edit=False)


async def send_connect_menu(target, u, edit=True):
    if not is_active(u):
        txt = "🔴 **Срок действия подписки истёк.**\n\nПродли доступ в разделе «💳 Продлить», и ключ автоматически возобновит работу."
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="💳 Продлить доступ", callback_data="menu_pay")],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data="menu_home")],
        ])
    else:
        link = f"{SUB_URL}{u['sub_id']}"
        txt = (
            f"🔑 **Твоя персональная ссылка подключения:**\n"
            f"_(нажми на ссылку ниже, чтобы скопировать)_\n\n"
            f"`{link}`\n\n"
            f"🧭 **Какой профиль выбрать внутри приложения:**\n"
            f"• **🇩🇪 Германия | Стандарт** — для дома, Wi-Fi и обычного 4G\n"
            f"• **🇷🇺➡️🇩🇪 РФ Мост (МТС Белые списки)** — если мобильный оператор глушит сеть\n\n"
            f"Выбери своё устройство для быстрой настройки 👇"
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [
                InlineKeyboardButton(text="📱 iPhone / iPad", callback_data="guide_ios"),
                InlineKeyboardButton(text="🤖 Android", callback_data="guide_android"),
            ],
            [InlineKeyboardButton(text="💻 Windows / Mac", callback_data="guide_pc")],
            [InlineKeyboardButton(text="⬅️ В главное меню", callback_data="menu_home")],
        ])
    if edit:
        await target.edit_text(txt, reply_markup=kb, parse_mode="Markdown")
    else:
        await target.answer(txt, reply_markup=kb, parse_mode="Markdown")


async def send_pay_menu(target, edit=True):
    txt = (
        f"💳 **Выбери тариф продления:**\n\n"
        f"• 1 месяц — 50 ₽\n"
        f"• 3 месяца — 130 ₽ (экономия 20 ₽)\n"
        f"• 6 месяцев — 240 ₽ (экономия 60 ₽)\n\n"
        f"⚡️ После оплаты через CryptoBot подписка продлевается автоматически за 5 секунд."
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=TARIFFS["1m"]["label"], callback_data="buy_1m")],
        [InlineKeyboardButton(text=TARIFFS["3m"]["label"], callback_data="buy_3m")],
        [InlineKeyboardButton(text=TARIFFS["6m"]["label"], callback_data="buy_6m")],
        [InlineKeyboardButton(text="🏦 Оплата переводом (Ozon Банк)", callback_data="buy_card")],
        [InlineKeyboardButton(text="⬅️ В главное меню", callback_data="menu_home")],
    ])
    if edit:
        await target.edit_text(txt, reply_markup=kb, parse_mode="Markdown")
    else:
        await target.answer(txt, reply_markup=kb, parse_mode="Markdown")


async def send_ref_menu(target, uid, u, edit=True):
    me = await bot.get_me()
    ref_link = f"https://t.me/{me.username}?start={uid}"
    txt = (
        f"🎁 **Приглашай друзей и пользуйся бесплатно!**\n\n"
        f"За каждого друга, который перейдёт по твоей ссылке и продлит подписку, ты получишь **+7 дней** к своему сроку!\n\n"
        f"👥 **Приглашено друзей:** `{u.get('refs', 0)}`\n"
        f"🔗 **Твоя ссылка (нажми, чтобы скопировать):**\n`{ref_link}`"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ В главное меню", callback_data="menu_home")]])
    if edit:
        await target.edit_text(txt, reply_markup=kb, parse_mode="Markdown")
    else:
        await target.answer(txt, reply_markup=kb, parse_mode="Markdown")


@dp.callback_query(F.data == "menu_home")
async def cb_home(call: types.CallbackQuery):
    await call.message.edit_text("📌 **Главное меню — выбери действие:**", reply_markup=home_inline_kb(), parse_mode="Markdown")


@dp.callback_query(F.data == "menu_profile")
async def cb_profile(call: types.CallbackQuery):
    u = get_or_create_user(call.from_user.id, call.from_user.username)
    await call.message.edit_text(build_profile_text(call.from_user.id, u), reply_markup=home_inline_kb(), parse_mode="Markdown")


@dp.callback_query(F.data == "menu_connect")
async def cb_connect(call: types.CallbackQuery):
    u = get_or_create_user(call.from_user.id, call.from_user.username)
    await send_connect_menu(call.message, u, edit=True)


@dp.callback_query(F.data == "menu_pay")
async def cb_pay(call: types.CallbackQuery):
    await send_pay_menu(call.message, edit=True)


@dp.callback_query(F.data == "menu_ref")
async def cb_ref(call: types.CallbackQuery):
    u = get_or_create_user(call.from_user.id, call.from_user.username)
    await send_ref_menu(call.message, call.from_user.id, u, edit=True)


@dp.callback_query(F.data == "menu_help")
async def cb_help(call: types.CallbackQuery):
    txt = (
        "💬 **Помощь и ответы на частые вопросы:**\n\n"
        "1️⃣ Не подключается на мобильном МТС: переключи профиль внутри приложения на 🇷🇺➡️🇩🇪 РФ Мост.\n"
        "2️⃣ Появилась новая локация: нажми значок обновления ↻ справа от названия подписки.\n"
        "3️⃣ Остались вопросы: напиши администратору напрямую."
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ В главное меню", callback_data="menu_home")]])
    await call.message.edit_text(txt, reply_markup=kb, parse_mode="Markdown")


@dp.callback_query(F.data.startswith("guide_"))
async def cb_guide(call: types.CallbackQuery):
    u = get_or_create_user(call.from_user.id, call.from_user.username)
    link = f"{SUB_URL}{u['sub_id']}"
    platform = call.data.split("_")[1]
    if platform == "ios":
        app_line = "1️⃣ Скачай бесплатное приложение **Happ** в App Store."
    elif platform == "android":
        app_line = "1️⃣ Скачай бесплатное приложение **Happ** (или v2rayNG) в Google Play."
    else:
        app_line = "1️⃣ Скачай бесплатное приложение **Happ** или **Hiddify** для Windows / Mac."
    txt = (
        f"📲 **Инструкция за 30 секунд:**\n\n"
        f"{app_line}\n"
        f"2️⃣ Скопируй свою ссылку (нажми на неё):\n`{link}`\n"
        f"3️⃣ Открой приложение → нажми `+` в правом верхнем углу → «Импорт из буфера обмена».\n"
        f"4️⃣ Выбери локацию и нажми большую кнопку включения!\n\n"
        f"🔄 Чтобы обновить список серверов позже — просто нажми значок ↻ справа от подписки."
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ Назад к выбору устройства", callback_data="menu_connect")]])
    await call.message.edit_text(txt, reply_markup=kb, parse_mode="Markdown")


@dp.callback_query(F.data.startswith("buy_"))
async def cb_buy(call: types.CallbackQuery):
    key = call.data.split("_")[1]
    if key == "card":
        txt = (
            f"🏦 **Оплата переводом на карту:**\n\n"
            f"Реквизиты: `{PAY_INFO}`\n\n"
            f"После перевода отправь чек или скриншот администратору — подписка будет продлена вручную в течение нескольких минут."
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ Назад к тарифам", callback_data="menu_pay")]])
        await call.message.edit_text(txt, reply_markup=kb, parse_mode="Markdown")
        return
    url = create_cp_invoice(call.from_user.id, key)
    if not url:
        await call.answer("Временно недоступно, выбери перевод на карту", show_alert=True)
        return
    t = TARIFFS[key]
    txt = f"💳 **Счёт сформирован:** {t['label']}\n\nНажми кнопку ниже для оплаты через CryptoBot. Срок обновится автоматически сразу после перевода!"
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💸 Перейти к оплате", url=url)],
        [InlineKeyboardButton(text="⬅️ Назад к тарифам", callback_data="menu_pay")],
    ])
    await call.message.edit_text(txt, reply_markup=kb, parse_mode="Markdown")


async def show_user_card(call: types.CallbackQuery, uid: str):
    users = load_users()
    u = users.get(uid)
    if not u:
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="➕ Продлить +30 дн.", callback_data=f"add30_{uid}"),
            InlineKeyboardButton(text="🚫 Бан / Разбан", callback_data=f"ban_{uid}"),
        ],
        [InlineKeyboardButton(text="⬅️ К списку", callback_data="ulist")],
    ])
    await call.message.edit_text(build_profile_text(uid, u), reply_markup=kb, parse_mode="Markdown")


@dp.message(F.text.in_({"⚙️ Админка", "/users"}))
async def adm_users(message: types.Message):
    if int(message.from_user.id) != int(ADMIN_ID):
        return
    users = load_users()
    rows = [[InlineKeyboardButton(text=f"{'🟢' if is_active(u) else '🔴'} {u['name']} ({u['exp']})", callback_data=f"u_{uid}")] for uid, u in users.items()]
    await message.answer(f"👥 Пользователи ({len(users)}):", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows), parse_mode="Markdown")


@dp.callback_query(F.data.startswith("u_"))
async def adm_user_card(call: types.CallbackQuery):
    if int(call.from_user.id) != int(ADMIN_ID):
        return
    await show_user_card(call, call.data[2:])


@dp.callback_query(F.data == "ulist")
async def adm_u_list(call: types.CallbackQuery):
    if int(call.from_user.id) != int(ADMIN_ID):
        return
    users = load_users()
    rows = [[InlineKeyboardButton(text=f"{'🟢' if is_active(u) else '🔴'} {u['name']} ({u['exp']})", callback_data=f"u_{uid}")] for uid, u in users.items()]
    await call.message.edit_text(f"👥 Пользователи ({len(users)}):", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows), parse_mode="Markdown")


@dp.callback_query(F.data.startswith("add30_"))
async def adm_add30(call: types.CallbackQuery):
    if int(call.from_user.id) != int(ADMIN_ID):
        return
    uid = call.data.split("_")[1]
    users = load_users()
    u = users[uid]
    base = max(datetime.now(), datetime.strptime(u["exp"], "%Y-%m-%d"))
    u["exp"] = (base + timedelta(days=30)).strftime("%Y-%m-%d")
    u["banned"] = False
    save_users(users)
    xui_sync_client(u["email"], u["exp"], u["sub_id"], True)
    await call.answer("Продлено на 30 дней!")
    await show_user_card(call, uid)


@dp.callback_query(F.data.startswith("ban_"))
async def adm_ban(call: types.CallbackQuery):
    if int(call.from_user.id) != int(ADMIN_ID):
        return
    uid = call.data.split("_")[1]
    users = load_users()
    u = users[uid]
    u["banned"] = not u.get("banned", False)
    save_users(users)
    xui_sync_client(u["email"], u["exp"], u["sub_id"], not u["banned"])
    await call.answer("Статус изменён!")
    await show_user_card(call, uid)


@dp.message(F.text.in_({"📊 Сервер", "/status"}))
async def sys_mon(message: types.Message):
    if int(message.from_user.id) != int(ADMIN_ID):
        return
    xui_st = subprocess.run(["systemctl", "is-active", "x-ui"], capture_output=True, text=True).stdout.strip()
    adg_st = subprocess.run(["systemctl", "is-active", "AdGuardHome"], capture_output=True, text=True).stdout.strip()
    uptime = subprocess.run(["uptime", "-p"], capture_output=True, text=True).stdout.strip()
    await message.answer(f"🖥 **Мониторинг сервера:**\n\n• 3X-UI: `{xui_st}`\n• AdGuard: `{adg_st}`\n• Аптайм: `{uptime}`", parse_mode="Markdown")


async def payment_checker():
    while True:
        await asyncio.sleep(10)
        if not PENDING or not CRYPTO_TOKEN:
            continue
        try:
            ids = ",".join(PENDING.keys())
            res = requests.get(
                f"https://pay.crypt.bot/api/getInvoices?invoice_ids={ids}",
                headers={"Crypto-Pay-API-Token": CRYPTO_TOKEN},
                timeout=5,
            ).json()
            if res.get("ok"):
                users = load_users()
                for inv in res["result"].get("items", []):
                    inv_id = str(inv["invoice_id"])
                    if inv.get("status") == "paid" and inv_id in PENDING:
                        info = PENDING.pop(inv_id)
                        uid, days = info["uid"], info["days"]
                        if uid in users:
                            base = max(datetime.now(), datetime.strptime(users[uid]["exp"], "%Y-%m-%d"))
                            new_exp = (base + timedelta(days=days)).strftime("%Y-%m-%d")
                            users[uid]["exp"] = new_exp
                            users[uid]["banned"] = False
                            ref_by = users[uid].get("ref_by")
                            if ref_by and str(ref_by) in users and not users[uid].get("ref_rewarded"):
                                r_base = max(datetime.now(), datetime.strptime(users[str(ref_by)]["exp"], "%Y-%m-%d"))
                                users[str(ref_by)]["exp"] = (r_base + timedelta(days=7)).strftime("%Y-%m-%d")
                                users[uid]["ref_rewarded"] = True
                                xui_sync_client(users[str(ref_by)]["email"], users[str(ref_by)]["exp"], users[str(ref_by)]["sub_id"], True)
                                try:
                                    await bot.send_message(int(ref_by), "🎁 Бонус +7 дней начислен! Твой друг продлил подписку.", parse_mode="Markdown")
                                except Exception:
                                    pass
                            save_users(users)
                            xui_sync_client(users[uid]["email"], new_exp, users[uid]["sub_id"], True)
                            await bot.send_message(int(uid), f"✅ Оплата прошла! Подписка продлена до `{new_exp}`.", parse_mode="Markdown")
                    elif inv.get("status") in ("expired", "failed"):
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
                    await bot.send_message(ADMIN_ID, f"⚠️ Служба `{s}` упала!", parse_mode="Markdown")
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
EOF
systemctl restart server_bot 2>/dev/null || { pkill -f /root/server_bot/bot.py; sleep 1; nohup /root/server_bot/venv/bin/python /root/server_bot/bot.py >/root/server_bot/bot.log 2>&1 & }
sleep 2 && tail -n 10 /root/server_bot/bot.log && echo "BOT_UPDATED_OK"
