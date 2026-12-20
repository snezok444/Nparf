# -*- coding: utf-8 -*-
# Бот приёма заказов NICK PERFUMERY.
# Клиент на сайте жмёт "Оформить в Telegram" и попадает в бота по ссылке
# вида https://t.me/ИМЯ_БОТА?start=КОД. Бот расшифровывает корзину из кода,
# сам считает скидки на наборы (так же, как сайт), задаёт клиенту вопросы
# из CUSTOM_FIELDS и рассылает готовый заказ всем владельцам из OWNER_IDS.
# Владелец может отвечать клиенту: reply на его сообщение либо /reply ID текст.
# Фото от клиентов тоже пересылаются владельцам.

import json
import os
import re
import urllib.request

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

# ===================== НАСТРОЙКИ =====================
# Токен НЕ держим в коде: Bothost подставит его как переменную окружения
# TELEGRAM_BOT_TOKEN из поля "Bot Token". Вставлять сюда ничего не нужно.
BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")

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
    {"key": "phone", "title": "номер телефона (начинается на +375/+7/...)", "required": True},
    {"key": "name", "title": "ФИО полностью для отправки заказа", "required": True},
    {"key": "post", "title": "каким способом доставить заказ? (белпочта/европочта/курьером ПО МИНСКУ (10BYN))", "required": True},
    {"key": "number", "title": "адрес ПВЗ или его номер, если вы выбрали европочту (/skip если выбрали белпочту или курьера)", "required": False},
    {"key": "adres", "title": "адрес для доставки курьером или белпочтой (город, улица, дом (корпус если есть), подъезд, квартира) (/skip если выбрали европочту)", "required": True},
]

RESPONSE_PREFIX = "Ответ от магазина:\n"

_catalog = None
_accessories = None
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


def _extract_array(text, anchor_word="PERFUMES"):
    anchor = text.find(anchor_word)
    if anchor == -1:
        raise ValueError("в data.js нет слова " + anchor_word)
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
    global _catalog, _accessories, _catalog_error
    if _catalog is not None:
        return _catalog
    try:
        with urllib.request.urlopen(DATA_URL, timeout=15) as r:
            text = r.read().decode("utf-8")
        _catalog = parse_catalog(_extract_array(text, "PERFUMES"))
        for p in _catalog:
            if isinstance(p.get("prices"), dict):
                p["prices"] = {str(k): v for k, v in p["prices"].items()}
        try:
            _accessories = parse_catalog(_extract_array(text, "ACCESSORIES"))
        except (ValueError, json.JSONDecodeError):
            _accessories = []  # блока аксессуаров нет — работаем без него
        _catalog_error = None
    except Exception as e:
        _catalog = None
        _catalog_error = str(e)
        raise
    return _catalog


def build_order_text(payload):
    """Собирает текст заказа из кода ссылки и считает скидки на наборы.
    Парфюм кодируется как "номер-объём-количество(-группа-размер)",
    аксессуар — как "Aномер-количество". Оба формата читаются из data.js."""
    perfumes = load_catalog()
    accs = _accessories or []
    items = []
    acc_items = []
    for chunk in payload.split("_"):
        if not chunk:
            continue
        if chunk.startswith("A") and chunk[1:2].isdigit():
            parts = chunk[1:].split("-")
            try:
                idx, qty = int(parts[0]), int(parts[1])
            except (IndexError, ValueError):
                raise ValueError("не удалось разобрать часть кода заказа: " + chunk)
            if not (0 <= idx < len(accs)):
                raise ValueError("в каталоге нет аксессуара с номером " + str(idx))
            acc_items.append({"a": accs[idx], "qty": qty})
            continue
        parts = chunk.split("-")
        try:
            idx, size, qty = int(parts[0]), int(parts[1]), int(parts[2])
            gid = int(parts[3]) if len(parts) > 3 else None
            count = int(parts[4]) if len(parts) > 4 else None
        except (IndexError, ValueError):
            raise ValueError("не удалось разобрать часть кода заказа: " + chunk)
        if not (0 <= idx < len(perfumes)):
            raise ValueError("в каталоге нет аромата с номером " + str(idx))
        items.append({"p": perfumes[idx], "size": size, "qty": qty,
                      "gid": gid, "count": count})

    if not items and not acc_items:
        raise ValueError("в заказе нет ни одного товара")

    lines = []
    total = 0
    if items:
        lines.append("Заказ парфюмерии:")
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
    if acc_items:
        if items:
            lines.append("")
            lines.append("Аксессуары:")
        else:
            lines.append("Заказ аксессуаров:")
        for it in acc_items:
            a = it["a"]
            price = a.get("price")
            if price is None:
                raise ValueError(f'у аксессуара "{a.get("name", "")}" нет цены')
            lines.append(f"{a.get('name', '')} x {it['qty']} = {round(price * it['qty'])} BYN")
            total += round(price * it['qty'])
    lines.append(f"Итого: {total} BYN")
    return "\n".join(lines)


def _who(user, with_id=True):
    username = "@" + user.username if user.username else "без username"
    s = f"{user.full_name} ({username}"
    if with_id:
        s += f", id {user.id}"
    return s + ")"


# ---------- Пересылка сообщений клиент <-> владелец ----------

def _map_client(context, message_id, client_id):
    context.bot_data.setdefault("client_map", {})[message_id] = client_id


def _client_by_reply(context, reply_to_message):
    if reply_to_message is None:
        return None
    return context.bot_data.get("client_map", {}).get(reply_to_message.message_id)


async def deliver_owner_reply(update: Update, context: ContextTypes.DEFAULT_TYPE,
                              client_id: int, text: str = None, photo_file_id: str = None):
    """Отправляет ответ владельца клиенту и подтверждает владельцу."""
    try:
        if photo_file_id:
            await context.bot.send_photo(client_id, photo_file_id, caption=RESPONSE_PREFIX.strip())
        else:
            await context.bot.send_message(client_id, RESPONSE_PREFIX + text)
    except Exception as e:
        await update.message.reply_text(f"Не удалось доставить клиенту: {e}")
        return
    await update.message.reply_text("Ответ отправлен клиенту ✅")


# ---------- Обработчики ----------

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
    hint = ""
    if step == 0:
        hint = "\n\nЕсли передумали — /cancel, после отмены сможете просто написать нам сообщение."
    await update.message.reply_text(f"Укажите {field['title']}{req}.{hint}")


async def handle_form_answer(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str):
    """Ответ на очередной вопрос формы (текст или осознанный skip)."""
    field = CUSTOM_FIELDS[context.user_data["step"]]
    if text.lower() in ("/skip", "skip", "пропустить", "-"):
        if field.get("required", True):
            await update.message.reply_text(
                "Это поле обязательно. Введите значение или напишите /cancel, чтобы отменить заказ."
            )
            return
        # необязательное поле пропущено — останется прочерк
    else:
        context.user_data.setdefault("answers", {})[field["key"]] = text
    context.user_data["step"] += 1
    await ask_field(update, context)


async def finish_order(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    order = context.user_data["order"]
    answers = context.user_data["answers"]
    who = user.full_name + (f" (@{user.username})" if user.username else "") + f" (id {user.id})"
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


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (update.message.text or "").strip()
    if not text:
        return
    user = update.effective_user

    # --- сообщения владельцев ---
    if user.id in OWNER_IDS:
        client_id = _client_by_reply(context, update.message.reply_to_message)
        if client_id is not None:
            await deliver_owner_reply(update, context, client_id, text=text)
            return
        # владелец заполняет форму (тестовый заказ)? тогда это ответ на вопрос
        if "order" in context.user_data and context.user_data.get("step", 0) < len(CUSTOM_FIELDS):
            await handle_form_answer(update, context, text)
            return
        await update.message.reply_text(
            "Чтобы ответить клиенту, ответьте (reply) на его сообщение "
            "или напишите /reply ID_клиента текст."
        )
        return

    # --- сообщения клиентов ---
    if "order" in context.user_data and context.user_data.get("step", 0) < len(CUSTOM_FIELDS):
        await handle_form_answer(update, context, text)
        return

    who = _who(user)
    for owner_id in OWNER_IDS:
        try:
            sent = await context.bot.send_message(owner_id, f"Сообщение от {who}:\n{text}")
            _map_client(context, sent.message_id, user.id)
        except Exception:
            pass
    await update.message.reply_text("Передал ваше сообщение владельцам — скоро ответим 🙂")


async def on_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    user = update.effective_user

    # --- фото владельцев ---
    if user.id in OWNER_IDS:
        client_id = _client_by_reply(context, msg.reply_to_message)
        if client_id is not None:
            await deliver_owner_reply(update, context, client_id,
                                      photo_file_id=msg.photo[-1].file_id)
        else:
            await msg.reply_text("Чтобы отправить фото клиенту, ответьте (reply) на его сообщение.")
        return

    # --- фото клиентов: пересылаем владельцам ---
    who = _who(user)
    label = f"Фото от {who}:"
    if (msg.caption or "").strip():
        label += "\n" + msg.caption.strip()
    for owner_id in OWNER_IDS:
        try:
            await context.bot.send_message(owner_id, label)
            sent = await context.bot.copy_message(owner_id, msg.chat_id, msg.message_id)
            _map_client(context, sent.message_id, user.id)
        except Exception:
            pass
    await msg.reply_text("Передал ваше фото владельцам — скоро ответим 🙂")


async def cmd_reply(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Ответ клиенту по его ID: /reply 123456789 Здравствуйте!"""
    if update.effective_user.id not in OWNER_IDS:
        return
    args = context.args or []
    if len(args) < 2:
        await update.message.reply_text("Формат: /reply ID_клиента текст ответа")
        return
    try:
        client_id = int(args[0])
    except ValueError:
        await update.message.reply_text("ID клиента должен быть числом. Формат: /reply ID_клиента текст")
        return
    await deliver_owner_reply(update, context, client_id, text=" ".join(args[1:]))


async def cmd_skip(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Пропуск необязательного поля формы."""
    if "order" in context.user_data and context.user_data.get("step", 0) < len(CUSTOM_FIELDS):
        field = CUSTOM_FIELDS[context.user_data["step"]]
        if field.get("required", True):
            await update.message.reply_text(
                "Это поле обязательно. Введите значение или напишите /cancel, чтобы отменить заказ."
            )
            return
        context.user_data["step"] += 1
        await ask_field(update, context)
    else:
        await update.message.reply_text("Сейчас пропускать нечего — форма не активна.")


async def cmd_debug(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Только для владельцев: видит ли бот каталог."""
    if update.effective_user.id not in OWNER_IDS:
        return
    try:
        perfumes = load_catalog()
        names = ", ".join(f"{p.get('brand', '')} {p.get('name', '')}".strip() for p in perfumes[:5])
        msg = f"Каталог ок: {len(perfumes)} парфюмов, {len(_accessories or [])} аксессуаров. Первые: {names}"
        await update.message.reply_text(msg)
    except Exception as e:
        await update.message.reply_text(f"Каталог не читается: {e}")


async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if "order" in context.user_data:
        context.user_data.clear()
        await update.message.reply_text("Оформление отменено. Начать заново — кнопкой на сайте.")
    else:
        await update.message.reply_text("Нечего отменять 🙂")


def main():
    if not BOT_TOKEN or BOT_TOKEN == "ВСТАВЬТЕ_ТОКЕН":
        raise SystemExit("Токен не задан: заполните поле Bot Token в панели хостинга (переменная TELEGRAM_BOT_TOKEN)")
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("debug", cmd_debug))
    app.add_handler(CommandHandler("cancel", cmd_cancel))
    app.add_handler(CommandHandler("skip", cmd_skip))
    app.add_handler(CommandHandler("reply", cmd_reply))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.add_handler(MessageHandler(filters.PHOTO, on_photo))
    print("Бот запущен")
    app.run_polling()


if __name__ == "__main__":
    main()
