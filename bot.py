# -*- coding: utf-8 -*-
# Бот приёма заказов NICK PERFUMERY.
# Клиент на сайте жмёт "Оформить в Telegram" и попадает в бота по ссылке
# вида https://t.me/ИМЯ_БОТА?start=КОД. Бот расшифровывает корзину из кода,
# сам считает скидки на наборы (так же, как сайт) и рассылает заказ
# всем владельцам из списка OWNER_IDS.

import json
import os
import re
import urllib.request

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

# ===================== НАСТРОЙКИ — ЗАПОЛНИТЕ =====================
# Токен НЕ храните в коде: Bothost передаёт его переменной окружения
# TELEGRAM_BOT_TOKEN из поля Bot Token в панели. Если переменной нет,
# впишите токен в кавычки ниже (но не публикуйте этот файл с токеном!).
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

_catalog = None
_catalog_error = None


def _to_json_text(text):
    """Приводит кусок JavaScript-массива к строгому JSON, если нужно."""
    # Ключи без кавычек: {id: "x", prices: {3: 12}} -> {"id": "x", ...}
    text = re.sub(r'([{,]\s*)([A-Za-z_$][\w$]*)\s*:', r'\1"\2":', text)
    # Одинарные кавычки -> двойные (простой случай, без кавычек внутри строк)
    text = text.replace("'", '"')
    # Лишние запятые перед ] или }
    text = re.sub(r',\s*([\]}])', r'\1', text)
    return text


def load_catalog():
    """Скачивает каталог с сайта и держит в памяти. Бросает понятную ошибку."""
    global _catalog, _catalog_error
    if _catalog is not None:
        return _catalog
    try:
        with urllib.request.urlopen(DATA_URL, timeout=15) as r:
            if r.status != 200:
                raise ValueError(f"сервер вернул код {r.status}")
            text = r.read().decode("utf-8")
    except Exception as e:
        _catalog_error = f"не удалось скачать DATA_URL: {e}"
        raise ValueError(_catalog_error)
    if "PERFUMES" not in text:
        _catalog_error = "в файле нет слова PERFUMES (возможно, открылся не тот файл или страница ошибки)"
        raise ValueError(_catalog_error)
    start = text.find("[")
    depth = 0
    end = -1
    for i in range(start, len(text)):
        if text[i] == "[":
            depth += 1
        elif text[i] == "]":
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    if end == -1:
        _catalog_error = "в data.js не найден массив PERFUMES"
        raise ValueError(_catalog_error)
    raw = text[start:end]
    try:
        _catalog = json.loads(raw)
    except Exception:
        try:
            _catalog = json.loads(_to_json_text(raw))
        except Exception as e:
            _catalog_error = f"не удалось разобрать data.js: {e}"
            raise ValueError(_catalog_error)
    _catalog_error = None
    return _catalog


def build_order_text(payload):
    """Собирает текст заказа из кода ссылки и считает скидки на наборы."""
    perfumes = load_catalog()
    items = []
    for chunk in payload.split("_"):
        parts = chunk.split("-")
        if len(parts) < 3:
            raise ValueError(f"непонятный фрагмент заказа: {chunk!r}")
        idx, size, qty = int(parts[0]), int(parts[1]), int(parts[2])
        gid = int(parts[3]) if len(parts) > 3 else None
        count = int(parts[4]) if len(parts) > 4 else None
        if not (0 <= idx < len(perfumes)):
            raise ValueError(f"нет аромата с индексом {idx} (в каталоге {len(perfumes)} позиций)")
        items.append({"p": perfumes[idx], "size": size, "qty": qty,
                      "gid": gid, "count": count})
    if not items:
        raise ValueError("пустой заказ")

    lines = ["Заказ парфюмерии:"]
    total = 0
    for it in items:
        p = it["p"]
        key = str(it["size"])
        if key not in p["prices"]:
            raise ValueError(f"у аромата {p.get('name')} нет объёма {it['size']} мл")
        full = p["prices"][key] * it["qty"]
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


async def notify_owners(context, text):
    for owner_id in OWNER_IDS:
        try:
            await context.bot.send_message(owner_id, text)
        except Exception:
            pass


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    payload = context.args[0] if context.args else ""
    user = update.effective_user
    order = None
    if payload:
        try:
            order = build_order_text(payload)
        except Exception as e:
            order = None
            # Причина ошибки — владельцам и в консоль: так видно, что сломалось
            print("ОШИБКА ЗАКАЗА:", e)
            await notify_owners(context, f"Ошибка разбора заказа от {user.first_name}:\n{e}\n\nКод: {payload}")
    if order:
        await notify_owners(context, order)
        await update.message.reply_text(
            "Заказ принят! Мы уже получили его и скоро свяжемся с вами.\n\n" + order
        )
        return
    if payload:
        await update.message.reply_text(
            "Не удалось прочитать заказ. Попробуйте оформить его ещё раз "
            "на сайте или просто напишите нам сообщение сюда."
        )
        return
    await update.message.reply_text(
        f"Привет, {user.first_name}! Это бот NICK PERFUMERY.\n"
        f"Оформляйте заказ на сайте — кнопка ведёт прямо сюда:\n{SITE_URL}"
    )


async def cmd_debug(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Только для владельцев: показывает, видит ли бот каталог."""
    if update.effective_user.id not in OWNER_IDS:
        return
    try:
        perfumes = load_catalog()
        names = ", ".join(p.get("name", "?") for p in perfumes[:5])
        await update.message.reply_text(
            f"Каталог ок: {len(perfumes)} позиций.\nПервые: {names}"
        )
    except Exception as e:
        await update.message.reply_text(f"Каталог НЕ читается. Причина: {_catalog_error or e}")


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Любое обычное сообщение пересылаем всем владельцам."""
    user = update.effective_user
    username = "@" + user.username if user.username else "без username"
    for owner_id in OWNER_IDS:
        try:
            await context.bot.send_message(
                owner_id,
                f"Сообщение от {user.first_name} ({username}):\n{update.message.text}"
            )
        except Exception:
            pass
    await update.message.reply_text("Передал ваше сообщение владельцам.")


def main():
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("debug", cmd_debug))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    print("Бот запущен")
    app.run_polling()


if __name__ == "__main__":
    main()
