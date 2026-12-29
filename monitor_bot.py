cp /root/server_bot/bot.py /root/server_bot/bot.py.bak && grep -q "SBP_INFO" /root/server_bot/config.py || echo 'SBP_INFO = "Укажите номер карты или СБП в config.py"' >> /root/server_bot/config.py && cat << 'EOF' > /root/server_bot/update_house.py
with open("/root/server_bot/bot.py", "r", encoding="utf-8") as f:
    code = f.read()

# 1. Добавляем импорт SBP_INFO и state для чеков
code = code.replace("XUI_USER", "XUI_USER\ntry:\n    from config import SBP_INFO\nexcept ImportError:\n    SBP_INFO = 'Реквизиты не заданы'\nWAIT_RECEIPT = set()")

# 2. Ставим лимит 100 ГБ на новых клиентов, чтобы не грузили твой канал
code = code.replace('"totalGB": 0,', '"totalGB": 107374182400,')

# 3. Обновляем оформление профиля, кнопок и оплаты с проверкой чеков + Stars
new_ui = '''
def build_profile_text(uid, u):
    exp = datetime.strptime(u["exp"], "%Y-%m-%d").date()
    active = exp >= datetime.now().date()
    st = "🟢 Активна" if active else "🔴 Не активна"
    gb = round(xui_get_traffic(u["email"]), 2)
    return (
        f"🛡 **House VPN — Личный кабинет**\\n"
        f"━━━━━━━━━━━━━━━━━━━━\\n"
        f"👤 **ID профиля:** `{uid}`\\n"
        f"📡 **Статус:** {st}\\n"
        f"📅 **Действует до:** `{u['exp']}`\\n"
        f"📊 **Трафик:** `{gb} / 100 ГБ`\\n"
        f"📱 **Лимит:** `1 устройство`\\n"
        f"━━━━━━━━━━━━━━━━━━━━\\n"
        f"Выберите нужное действие ниже:"
    )

def client_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📲 Подключиться", callback_data="c_connect"),
         InlineKeyboardButton(text="💳 Продлить (50 ₽ / 30 дн.)", callback_data="c_pay")],
        [InlineKeyboardButton(text="📖 Инструкция", callback_data="c_help"),
         InlineKeyboardButton(text="📄 Правила", callback_data="c_rules")],
    ])

@dp.callback_query(F.data == "c_rules")
async def cb_rules(call: types.CallbackQuery):
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ Назад в кабинет", callback_data="c_back")]])
    await call.message.edit_text(
        "📄 **Правила сервиса House VPN**\\n\\n"
        "• Доступ предоставляется на **1 устройство** (до 100 ГБ/мес).\\n"
        "• Передача личной ссылки третьим лицам запрещена (автоблокировка при превышении лимита устройств).\\n"
        "• Запрещено использование сервиса для спама, DDoS и скачивания торрентов.\\n"
        "• По всем вопросам обращайтесь в поддержку через бота.",
        reply_markup=kb, parse_mode="Markdown"
    )

@dp.callback_query(F.data == "c_pay")
async def cb_pay(call: types.CallbackQuery):
    get_or_create_user(call.from_user.id, call.from_user.username or call.from_user.first_name)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⭐ Telegram Stars (35 ⭐ — авто)", callback_data="pay_stars")],
        [InlineKeyboardButton(text="💳 Перевод СБП / Карта (50 ₽ — по чеку)", callback_data="pay_sbp")],
        [InlineKeyboardButton(text="⬅️ Назад в кабинет", callback_data="c_back")],
    ])
    await call.message.edit_text(
        "💳 **Оплата подписки House VPN**\\n\\n"
        "📦 **Тариф:** `30 дней` (1 устройство, до 100 ГБ)\\n"
        "💰 **Стоимость:** `50 ₽` (или `35 ⭐`)\\n\\n"
        "Выберите удобный способ оплаты:",
        reply_markup=kb, parse_mode="Markdown"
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
        new_exp = ((cur if cur > datetime.now() else datetime.now()) + timedelta(days=30)).strftime("%Y-%m-%d")
        users[uid]["exp"] = new_exp
        save_users(users)
        xui_sync_client(users[uid]["email"], new_exp, users[uid]["sub_id"])
        await message.answer(f"✅ **Оплата Stars прошла!**\\nПодписка активна до `{new_exp}`.", reply_markup=client_kb(), parse_mode="Markdown")

@dp.callback_query(F.data == "pay_sbp")
async def cb_pay_sbp(call: types.CallbackQuery):
    WAIT_RECEIPT.add(call.from_user.id)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="c_back")]])
    await call.message.edit_text(
        f"💳 **Оплата переводом (50 ₽)**\\n\\n"
        f"1. Переведите ровно **50 ₽** по реквизитам:\\n`{SBP_INFO}`\\n\\n"
        f"2. **Отправьте в этот чат скриншот или PDF-чек** об оплате.\\n"
        f"_(Без скриншота чека заявка не отправляется)_.",
        reply_markup=kb, parse_mode="Markdown"
    )

@dp.message(F.photo | F.document)
async def on_receipt(message: types.Message):
    if message.from_user.id not in WAIT_RECEIPT:
        return
    WAIT_RECEIPT.discard(message.from_user.id)
    uid = message.from_user.id
    uname = f"@{message.from_user.username}" if message.from_user.username else message.from_user.first_name
    adm_kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Выдать +30 дн.", callback_data=f"ok_chk_{uid}"),
        InlineKeyboardButton(text="❌ Отклонить", callback_data=f"no_chk_{uid}")
    ]])
    await message.forward(ADMIN_ID)
    await bot.send_message(ADMIN_ID, f"🧾 **Новый чек на 50 ₽**\\nОт: {uname} (`{uid}`)", reply_markup=adm_kb, parse_mode="Markdown")
    await message.answer("⏳ **Чек отправлен на проверку!**\\nОбычно подтверждение занимает пару минут.", reply_markup=client_kb(), parse_mode="Markdown")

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
        new_exp = ((cur if cur > datetime.now() else datetime.now()) + timedelta(days=30)).strftime("%Y-%m-%d")
        users[uid]["exp"] = new_exp
        save_users(users)
        xui_sync_client(users[uid]["email"], new_exp, users[uid]["sub_id"])
        await call.message.edit_text(f"✅ Выдано 30 дней пользователю `{uid}` (до `{new_exp}`).", parse_mode="Markdown")
        await bot.send_message(int(uid), f"🎉 **Оплата подтверждена!**\\nВаша подписка **House VPN** продлена до `{new_exp}`.", reply_markup=client_kb(), parse_mode="Markdown")

@dp.callback_query(F.data.startswith("no_chk_"))
async def adm_no_chk(call: types.CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    uid = call.data.split("_")[-1]
    await call.message.edit_text(f"❌ Чек пользователя `{uid}` отклонён.", parse_mode="Markdown")
    await bot.send_message(int(uid), "❌ **Оплата не подтверждена.**\\nПожалуйста, проверьте реквизиты и отправьте корректный чек.", reply_markup=client_kb(), parse_mode="Markdown")
'''

start_idx = code.find("def build_profile_text")
end_idx = code.find("@dp.callback_query(F.data == \"c_help\")")
if start_idx != -1 and end_idx != -1:
    old_block = code[start_idx:end_idx]
    # Сохраняем cb_back и cb_connect из старого блока
    cb_back_idx = old_block.find("@dp.callback_query(F.data == \"c_back\")")
    cb_pay_idx = old_block.find("@dp.callback_query(F.data == \"c_pay\")")
    middle_handlers = old_block[cb_back_idx:cb_pay_idx]
    code = code[:start_idx] + new_ui + "\n" + middle_handlers + "\n" + code[end_idx:]

with open("/root/server_bot/bot.py", "w", encoding="utf-8") as f:
    f.write(code)
print("HOUSE_VPN_UPDATED")
EOF
python3 /root/server_bot/update_house.py && systemctl restart server_bot && systemctl status server_bot --no-pager -n 5
