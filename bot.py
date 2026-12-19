# -*- coding: utf-8 -*-
# Бот приёма заказов NICK PERFUMERY.
# Клиент на сайте жмёт "Оформить в Telegram" и попадает в бота по ссылке
# вида https://t.me/ИМЯ_БОТА?start=КОД. Бот расшифровывает корзину из кода,
# сам считает скидки на наборы (так же, как сайт) и рассылает заказ
# задаёт клиенту вопросы из CUSTOM_FIELDS и рассылает готовый заказ
# всем владельцам из списка OWNER_IDS.

import json
import os
import re
import urllib.request

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

# ===================== НАСТРОЙКИ =====================
# Токен НЕ держим в коде: Bothost подставит его как переменную окружения
# TELEGRAM_BOT_TOKEN из поля "Bot Token". Вставлять сюда ничего не нужно.
BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "9162758853:AAGAC_cljROAu9qLGuMYpDYY5gJZNNW-sOQ")

# Telegram ID владельцев — заказы придут КАЖДОМУ из списка.
OWNER_IDS = [1778770949, 1782830903]

# Адрес файла каталога на сайте. Проверьте в браузере: должен открыться
# текст, начинающийся со слова "const PERFUMES".
DATA_URL = "https://nparf.vercel.app/data.js"

# Адрес главной сайта — подставляется в приветствие бота.
SITE_URL = "https://nparf.vercel.app"
# ================================================================

# Лестница скидок на наборы — должна совпадать с SET_DISCOUNTS в site.js!
SET_DISCOUNTS = {2: 10, 3: 10, 4: 10, 5: 10}

# ============ ФОРМА ДАННЫХ КЛИЕНТА ============
# Поля задаёте вы. Чтобы добавить поле, допишите ещё одну строку по образцу:
#   {"key": "любой_ключ", "title": "что спросить у клиента",
#    "required": True (обязательно) или False (можно /skip)}
# key - латиницей без пробелов (служебное имя), title - текст вопроса,
# порядок строк = порядок вопросов бота.
CUSTOM_FIELDS = [
    {"key": "phone", "title": "Номер телефона (начинается на +375/+7/...):", "required": True},
    {"key": "name", "title": "ФИО полностью для отправки заказа:", "required": True},
    {"key": "post", "title": "Каким способом доставить заказ? (белпочта/европочта/курьером ПО МИНСКУ (10BYN))", "required": True},
    {"key": "number", "title": "Если вы указали европочту, напишите адрес ПВЗ или его номер (/skip если выбрали белпочту или курьера):", "required": False},
    {"key": "adres", "title": "Укажите адрес для доставки курьером или белпочтой (город, улица, дом (корпус если есть), подъезд, квартира) (/skip если выбрали европочту):", "required": True},
    {"key": "telegram", "title": "Телеграм юзернейм (ссылкой вида t.me/username):", "required": True},
]

_catalog = None
_catalog_error = None


# ---------- Терпеливый разбор data.js ----------
# data.js — это JavaScript, а не строгий JSON: ключи могут быть без кавычек,
# кавычки одинарные, висячие запятые, комментарии. Всё это приводим к JSON
# и разбираем. Строгий JSON тоже проходит без изменений.

def _strip_comments(s):
    out = []
    i, n = 0, len(s)
    in_str = None
    while i < n:
        c = s[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(s[i + 1])
                i += 2
                continue
            if c == in_str:
                in_str = None
            i += 1
        else:
            if c in "\"'":
                in_str = c
                out.append(c)
                i += 1
            elif c == "/" and i + 1 < n and s[i + 1] == "/":
                while i < n and s[i] != "\n":
                    i += 1
            elif c == "/" and i + 1 < n and s[i + 1] == "*":
                i += 2
                while i + 1 < n and not (s[i] == "*" and s[i + 1] == "/"):
                    i += 1
                i += 2
            else:
                out.append(c)
                i += 1
    return "".join(out)


def _single_to_double(s):
    out = []
    i, n = 0, len(s)
    while i < n:
        c = s[i]
        if c == "'":
            j = i + 1
            buf = []
            while j < n and s[j] != "'":
                if s[j] == "\\" and j + 1 < n:
                    nxt = s[j + 1]
                    buf.append("'" if nxt == "'" else "\\" + nxt)
                    j += 2
                else:
                    buf.append(s[j])
                    j += 1
            out.append('"' + "".join(buf).replace('"', '\\"') + '"')
            i = j + 1
        elif c == '"':
            j = i + 1
            while j < n:
                if s[j] == "\\":
                    j += 2
                    continue
                if s[j] == '"':
                    break
                j += 1
            out.append(s[i:j + 1])
            i = j + 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _unquoted_strings(s):
    out = []
    i, n = 0, len(s)
    in_str = None
    keywords = {"true", "false", "null", "None", "undefined"}
    while i < n:
        c = s[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(s[i + 1])
                i += 2
                continue
            if c == in_str:
                in_str = None
            i += 1
        elif c == '"':
            in_str = c
            out.append(c)
            i += 1
        elif c == ":":
            out.append(c)
            i += 1
            while i < n and s[i] in " \t\r\n":
                out.append(s[i])
                i += 1
            m = re.match(r'[A-Za-z_$][A-Za-z0-9_$. \-]*?(?=\s*[,}\]])', s[i:])
            if m:
                word = m.group(0).strip()
                if word not in keywords and not re.match(r'^-?\d+(\.\d+)?$', word):
                    out.append('"' + word + '"')
                    i += len(word)
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _extract_array(text):
    anchor = text.find("PERFUMES")
    if anchor == -1:
        raise ValueError("в data.js нет слова PERFUMES")
    start = text.find("[", anchor)
    if start == -1:
        raise ValueError("в data.js не найден массив")
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "[":
            depth += 1
        elif text[i] == "]":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    raise ValueError("массив в data.js не закрыт ]")


def parse_catalog(raw_array):
    s = _strip_comments(raw_array)
    s = _single_to_double(s)
    s = re.sub(r'([{,]\s*)([A-Za-z_$][A-Za-z0-9_$]*)\s*:', r'\1"\2":', s)
    s = re.sub(r'([{,]\s*)(\d+)\s*:', r'\1"\2":', s)
    s = re.sub(r',\s*([}\]])', r'\1', s)
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        return json.loads(_unquoted_strings(s))


def load_catalog():
    global _catalog, _catalog_error
    if _catalog is not None:
        return _catalog
    try:
        with urllib.request.urlopen(DATA_URL, timeout=15) as r:
            text = r.read().decode("utf-8")
        _catalog = parse_catalog(_extract_array(text))
        for p in _catalog:
            if isinstance(p.get("prices"), dict):
                p["prices"] = {str(k): v for k, v in p["prices"].items()}
        _catalog_error = None
    except Exception as e:
        _catalog = None
        _catalog_error = str(e)
        raise
    return _catalog


def build_order_text(payload):
    """Собирает текст заказа из кода ссылки и считает скидки на наборы."""
    perfumes = load_catalog()
    items = []
    for chunk in payload.split("_"):
        parts = chunk.split("-")
        idx, size, qty = int(parts[0]), int(parts[1]), int(parts[2])
        gid = int(parts[3]) if len(parts) > 3 else None
        count = int(parts[4]) if len(parts) > 4 else None
        if not (0 <= idx < len(perfumes)):
            raise ValueError("в каталоге нет аромата с номером " + str(idx))
        items.append({"p": perfumes[idx], "size": size, "qty": qty,
                      "gid": gid, "count": count})

    lines = ["Заказ парфюмерии:"]
    total = 0
    for it in items:
        p = it["p"]
        price = p.get("prices", {}).get(str(it["size"]))
        if price is None:
            raise ValueError(f'у "{p.get("brand", "")} {p.get("name", "")}" нет объёма {it["size"]} мл')
        full = price * it["qty"]
        disc = 0
        if it["gid"] is not None:
            peers = sum(1 for x in items if x["gid"] == it["gid"])
            need = it["count"] or 0
            if peers >= need:
                disc = SET_DISCOUNTS.get(need, 0)
        fin = round(full * (100 - disc) / 100) if disc else full
        if it["gid"] is not None:
            note = f" (набор из {it['count']}, скидка {disc}%)" if disc else f" (набор из {it['count']})"
        else:
            note = ""
        lines.append(f"{p['brand']} {p['name']}, {it['size']} мл x {it['qty']}{note} = {fin} BYN")
        total += fin
    lines.append(f"Итого: {total} BYN")
    return "\n".join(lines)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    payload = context.args[0] if context.args else ""
    user = update.effective_user
    if not payload:
        await update.message.reply_text(
            f"Привет, {user.first_name}! Это бот NICK PERFUMERY.\n"
            f"Оформляйте заказ на сайте — кнопка ведёт прямо сюда:\n{SITE_URL}"
        )
        return
    try:
        order = build_order_text(payload)
    except Exception as e:
        # причина ошибки — владельцам, чтобы быстро починить
        detail = "Ошибка разбора заказа от " + (user.first_name or "клиента") + ": " + str(e)
        if _catalog_error:
            detail += " | каталог: " + _catalog_error
        for owner_id in OWNER_IDS:
            try:
                await context.bot.send_message(owner_id, detail)
            except Exception:
                pass
        await update.message.reply_text(
            "Не удалось прочитать заказ. Попробуйте оформить его ещё раз "
            "на сайте или просто напишите нам сообщение сюда."
        )
        return
    context.user_data.clear()
    context.user_data["order"] = order
    context.user_data["step"] = 0
    context.user_data["answers"] = {}
    await update.message.reply_text(
        order + "\n\nОтветьте на пару вопросов — и заказ уйдёт нам ✍️"
    )
    await ask_field(update, context)


async def ask_field(update: Update, context: ContextTypes.DEFAULT_TYPE):
    step = context.user_data.get("step", 0)
    if step >= len(CUSTOM_FIELDS):
        await finish_order(update, context)
        return
    field = CUSTOM_FIELDS[step]
    req = " (обязательно)" if field.get("required", True) else ""
    await update.message.reply_text(f"Укажите {field['title']}{req}.")


async def finish_order(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    order = context.user_data["order"]
    answers = context.user_data["answers"]
    who = user.full_name + (f" (@{user.username})" if user.username else "")
    text = order + "\n\n👤 Клиент: " + who + "\n"
    for f in CUSTOM_FIELDS:
        val = str(answers.get(f["key"], "—")).replace("<", "&lt;").replace(">", "&gt;")
        label = f["title"].split(" (")[0]
        text += f"{label}: {val}\n"
    delivered = 0
    for owner_id in OWNER_IDS:
        try:
            await context.bot.send_message(owner_id, text)
            delivered += 1
        except Exception:
            pass  # один владелец недоступен — остальные всё равно получат заказ
    context.user_data.clear()
    if delivered:
        await update.message.reply_text(
            "Спасибо! Заказ отправлен — свяжемся с вами в ближайшее время 🌿"
        )
    else:
        await update.message.reply_text(
            "Заказ сохранён, но владельцы пока не открыли бота — напишите нам ещё раз чуть позже."
        )


async def cmd_debug(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Только для владельцев: видит ли бот каталог."""
    if update.effective_user.id not in OWNER_IDS:
        return
    try:
        perfumes = load_catalog()
        names = ", ".join(f"{p.get('brand', '')} {p.get('name', '')}".strip() for p in perfumes[:5])
        await update.message.reply_text(f"Каталог ок: {len(perfumes)} позиций. Первые: {names}")
    except Exception as e:
        await update.message.reply_text(f"Каталог не читается: {e}")


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (update.message.text or "").strip()
    if not text:
        return
    # Если идёт заполнение формы — это ответ на очередной вопрос
    if "order" in context.user_data and context.user_data.get("step", 0) < len(CUSTOM_FIELDS):
        field = CUSTOM_FIELDS[context.user_data["step"]]
        if text.lower() in ("/skip", "skip", "пропустить", "-"):
            if field.get("required", True):
                await update.message.reply_text(
                    "Это поле обязательно. Введите значение или напишите /cancel, чтобы отменить заказ."
                )
                return
            # необязательное поле пропущено — оставляем прочерк
        else:
            context.user_data.setdefault("answers", {})[field["key"]] = text
        context.user_data["step"] += 1
        await ask_field(update, context)
        return
    # Обычное сообщение пересылаем всем владельцам
    user = update.effective_user
    username = "@" + user.username if user.username else "без username"
    for owner_id in OWNER_IDS:
        try:
            await context.bot.send_message(
                owner_id,
                f"Сообщение от {user.first_name} ({username}):\n{text}"
            )
        except Exception:
            pass
    await update.message.reply_text("Передал ваше сообщение владельцам.")


async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if "order" in context.user_data:
        context.user_data.clear()
        await update.message.reply_text("Оформление отменено. Начать заново — кнопкой на сайте.")
    else:
        await update.message.reply_text("Нечего отменять 🙂")


def main():
    if not BOT_TOKEN:
        raise SystemExit("Токен не задан: заполните поле Bot Token в панели хостинга (переменная TELEGRAM_BOT_TOKEN)")
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("debug", cmd_debug))
    app.add_handler(CommandHandler("cancel", cmd_cancel))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    print("Бот запущен")
    app.run_polling()


if __name__ == "__main__":
    main()
