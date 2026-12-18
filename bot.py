import asyncio
import io
import json
import logging
import os
import threading
import time
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

from PIL import Image, ImageOps
from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, InputMediaDocument, Update
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler, ContextTypes,
                          MessageHandler, filters)

import report
import storage
import translate

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("bot")

TOKEN = os.environ["BOT_TOKEN"]
REPORTS_CHAT_ID = int(os.getenv("REPORTS_CHAT_ID") or 0) or None
ALLOWED = {int(x) for x in os.getenv("ALLOWED_USER_IDS", "").replace(" ", "").split(",") if x}
TEAM = os.getenv("TEAM_NAME", "")
SETTINGS_FILE = os.getenv("SETTINGS_FILE", "settings.json")
MAX_PHOTOS = 12

DEFAULT_TITLES = {
    "ru": "Отчёт о проделанной работе",
    "en": "Work Progress Report",
    "he": "דוח על העבודה שבוצעה",
}
FIELDS = {"title": "Заголовок", "author": "Имя автора", "team": "Название команды"}

COMMANDS = [
    ("done", "Собрать отчёт и отправить"),
    ("preview", "Посмотреть PDF (только тебе)"),
    ("lang", "Язык отчёта и автоперевод"),
    ("list", "Показать черновик"),
    ("edit", "Изменить текст по номеру"),
    ("del", "Удалить текст по номеру"),
    ("delphoto", "Удалить фото по номеру"),
    ("title", "Заголовок отчёта"),
    ("author", "Имя автора в шапке"),
    ("team", "Название команды в шапке"),
    ("cancel", "Сбросить черновик"),
]

HELP = (
    "Привет! Я собираю отчёты на одну страницу.\n\n"
    "1. Присылай текст и фото (в любом порядке и количестве)\n"
    "2. /preview: посмотреть PDF только себе\n"
    "3. /done: собрать PDF и отправить тебе и в общую группу\n\n"
    "Язык и перевод:\n"
    "/lang: выбери язык, на котором пишешь, и включи автоперевод. "
    "С переводом /done пришлёт PDF на русском, английском и иврите.\n\n"
    "Изменить:\n"
    "/title: заголовок отчёта (только для этого отчёта)\n"
    "/author: имя автора в шапке (запоминается)\n"
    "/team: название команды в шапке (запоминается)\n"
    "Можно сразу с текстом: /title Отчёт за неделю. Чтобы сбросить: /title -\n\n"
    "Черновик:\n"
    "/list: показать, что собрано\n"
    "/edit 2: заменить текст №2 (или /edit 2 новый текст)\n"
    "/del 2: удалить текст №2\n"
    "/delphoto 1: удалить фото №1\n"
    "/cancel: сбросить всё"
)


# ---------- настройки (автор, команда, язык): Supabase, иначе локальный файл ----------
def _load_settings():
    try:
        data = storage.load_settings()
        if data is not None:
            return data
    except Exception:
        log.exception("supabase settings load failed")
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


SETTINGS = _load_settings()


def user_cfg(uid):
    return SETTINGS.setdefault(str(uid), {})


def _push_settings(uid, cfg):
    try:
        storage.save_settings(uid, cfg)
    except Exception:
        log.exception("supabase settings save failed")


def save_cfg(uid, key, value):
    cfg = user_cfg(uid)
    if value:
        cfg[key] = value
    else:
        cfg.pop(key, None)
    try:
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(SETTINGS, f, ensure_ascii=False, indent=1)
    except Exception:
        pass
    threading.Thread(target=_push_settings, args=(uid, dict(cfg)), daemon=True).start()


def src_lang(uid):
    lg = user_cfg(uid).get("lang", "ru")
    return lg if lg in translate.LANGS else "ru"


def translate_on(uid):
    return user_cfg(uid).get("translate") == "1"


# ---------- вспомогательное ----------
def st(ctx):
    d = ctx.user_data
    d.setdefault("texts", [])
    d.setdefault("photos", [])
    d.setdefault("title", None)
    d.setdefault("await", None)  # ждём следующее сообщение: ("title",) / ("edit", индекс)
    return d


def arg_text(update: Update) -> str:
    parts = update.message.text.split(maxsplit=1)
    return parts[1].strip() if len(parts) > 1 else ""


async def allowed(update: Update) -> bool:
    if ALLOWED and update.effective_user.id not in ALLOWED:
        await update.effective_message.reply_text("Нет доступа. Напиши администратору команды.")
        return False
    return True


async def ack(update: Update):
    try:
        await update.message.set_reaction("👍")
    except Exception:
        pass


def prep_image(raw: bytes) -> bytes:
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(raw))).convert("RGB")
    img.thumbnail((1600, 1600))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=85)
    return out.getvalue()


def apply_field(uid, ctx, field, value) -> str:
    value = value.strip()
    if value == "-":
        value = ""
    if field == "title":
        ctx.user_data["title"] = value or None
    else:
        save_cfg(uid, field, value)
    label = FIELDS[field]
    return f"✅ {label}: {value}" if value else f"{label} сброшен(о) на стандартное."


def short(t, n=70):
    t = " ".join(t.split())
    return t if len(t) <= n else t[: n - 1] + "…"


# ---------- команды ----------
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if await allowed(update):
        await update.message.reply_text(HELP)


async def cmd_chatid(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(f"ID этого чата: {update.effective_chat.id}")


def make_field_cmd(field):
    async def handler(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if not await allowed(update):
            return
        s = st(ctx)
        arg = arg_text(update)
        if arg:
            s["await"] = None
            await update.message.reply_text(apply_field(update.effective_user.id, ctx, field, arg))
        else:
            s["await"] = (field,)
            await update.message.reply_text(
                f"Пришли новое значение ({FIELDS[field].lower()}) следующим сообщением.\n"
                "Сбросить на стандартное: отправь «-». Отмена: /cancel"
            )
    return handler


def lang_keyboard(uid):
    src = src_lang(uid)
    row = [InlineKeyboardButton(("✅ " if code == src else "") + name, callback_data=f"src:{code}")
           for code, name in translate.LANGS.items()]
    tr = "ВКЛ" if translate_on(uid) else "ВЫКЛ"
    return InlineKeyboardMarkup([row, [InlineKeyboardButton(f"🌐 Автоперевод на 3 языка: {tr}", callback_data="tr")]])


async def cmd_lang(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await allowed(update):
        return
    await update.message.reply_text(
        "Выбери язык, на котором ты пишешь отчёт (с него будет перевод).\n"
        "Если автоперевод включён, /done пришлёт PDF на русском, английском и иврите.",
        reply_markup=lang_keyboard(update.effective_user.id),
    )


async def on_lang_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    uid = q.from_user.id
    if ALLOWED and uid not in ALLOWED:
        await q.answer("Нет доступа", show_alert=True)
        return
    data = q.data or ""
    if data.startswith("src:") and data[4:] in translate.LANGS:
        save_cfg(uid, "lang", data[4:])
    elif data == "tr":
        save_cfg(uid, "translate", "" if translate_on(uid) else "1")
    await q.answer()
    try:
        await q.edit_message_reply_markup(reply_markup=lang_keyboard(uid))
    except Exception:
        pass  # кнопки не изменились


async def cmd_list(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await allowed(update):
        return
    s = st(ctx)
    uid = update.effective_user.id
    cfg = user_cfg(uid)
    src = src_lang(uid)
    lines = [
        f"Заголовок: {s['title'] or DEFAULT_TITLES[src]}",
        f"Автор: {cfg.get('author') or update.effective_user.full_name}",
        f"Команда: {cfg.get('team') or TEAM or '—'}",
        f"Язык отчёта: {translate.LANGS[src]}; автоперевод: {'вкл' if translate_on(uid) else 'выкл'}",
        "",
    ]
    if s["texts"]:
        lines.append("Тексты:")
        lines += [f"{i}. {short(t)}" for i, t in enumerate(s["texts"], 1)]
    else:
        lines.append("Текстов нет.")
    lines.append(f"\nФото: {len(s['photos'])}" + (" (удалить: /delphoto номер)" if s["photos"] else ""))
    await update.message.reply_text("\n".join(lines))


def _parse_index(arg, items):
    parts = arg.split(maxsplit=1)
    if not parts or not parts[0].isdigit():
        return None, ""
    i = int(parts[0]) - 1
    if not 0 <= i < len(items):
        return -1, ""
    return i, (parts[1].strip() if len(parts) > 1 else "")


async def cmd_edit(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await allowed(update):
        return
    s = st(ctx)
    i, new = _parse_index(arg_text(update), s["texts"])
    if i is None:
        await update.message.reply_text("Напиши номер текста: /edit 2 (номера смотри в /list).")
    elif i == -1:
        await update.message.reply_text("Нет текста с таким номером. Смотри /list.")
    elif new:
        s["texts"][i] = new
        await update.message.reply_text(f"✏️ Текст {i + 1} обновлён.")
    else:
        s["await"] = ("edit", i)
        await update.message.reply_text(f"Текущий текст {i + 1}:\n{s['texts'][i]}\n\nПришли новый текст следующим сообщением.")


async def cmd_del(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await allowed(update):
        return
    s = st(ctx)
    i, _ = _parse_index(arg_text(update), s["texts"])
    if i is None:
        await update.message.reply_text("Напиши номер текста: /del 2 (номера смотри в /list).")
    elif i == -1:
        await update.message.reply_text("Нет текста с таким номером. Смотри /list.")
    else:
        s["texts"].pop(i)
        await update.message.reply_text(f"🗑 Текст {i + 1} удалён.")


async def cmd_delphoto(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await allowed(update):
        return
    s = st(ctx)
    i, _ = _parse_index(arg_text(update), s["photos"])
    if i is None:
        await update.message.reply_text("Напиши номер фото (по порядку отправки): /delphoto 1")
    elif i == -1:
        await update.message.reply_text(f"Нет фото с таким номером. Сейчас фото: {len(s['photos'])}.")
    else:
        s["photos"].pop(i)
        await update.message.reply_text(f"🗑 Фото {i + 1} удалено.")


async def cmd_cancel(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await allowed(update):
        return
    s = st(ctx)
    s["texts"].clear()
    s["photos"].clear()
    s["title"] = None
    s["await"] = None
    await update.message.reply_text("Черновик сброшен.")


# ---------- приём сообщений ----------
async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await allowed(update):
        return
    s = st(ctx)
    text = update.message.text.strip()
    aw, s["await"] = s["await"], None
    if aw:
        if aw[0] in FIELDS:
            await update.message.reply_text(apply_field(update.effective_user.id, ctx, aw[0], text))
        elif aw[0] == "edit" and aw[1] < len(s["texts"]):
            s["texts"][aw[1]] = text
            await update.message.reply_text(f"✏️ Текст {aw[1] + 1} обновлён.")
        return
    s["texts"].append(text)
    await ack(update)


async def on_image(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await allowed(update):
        return
    s = st(ctx)
    msg = update.message
    if len(s["photos"]) >= MAX_PHOTOS:
        await msg.reply_text(f"Максимум {MAX_PHOTOS} фото на страницу.")
        return
    tg_file = await (msg.photo[-1] if msg.photo else msg.document).get_file()
    raw = bytes(await tg_file.download_as_bytearray())
    s["photos"].append(await asyncio.to_thread(prep_image, raw))
    if msg.caption:
        s["texts"].append(msg.caption.strip())
    await ack(update)


# ---------- сборка ----------
async def build_reports(update: Update, ctx: ContextTypes.DEFAULT_TYPE, with_translation=True):
    """Возвращает (результаты, не_получилось). Результат: (lang, Report, pdf, итоговый_текст).
    Первым всегда идёт язык, на котором пишет пользователь."""
    s = st(ctx)
    user = update.effective_user
    cfg = user_cfg(user.id)
    src = src_lang(user.id)
    langs = [src]
    if with_translation and translate_on(user.id):
        langs += [lg for lg in translate.LANGS if lg != src]

    body = "\n\n".join(s["texts"])
    custom_title = s["title"]
    results, failed = [], []
    for lg in langs:
        title, text = custom_title or DEFAULT_TITLES[lg], body
        if lg != src:
            try:
                if custom_title:
                    title = await asyncio.to_thread(translate.translate_text, custom_title, src, lg)
                if body:
                    text = await asyncio.to_thread(translate.translate_text, body, src, lg)
            except Exception as e:
                log.exception("translate to %s failed", lg)
                failed.append((lg, str(e)))
                continue
        rep = report.Report(
            title=title, body=text, author=cfg.get("author") or user.full_name,
            team=cfg.get("team") or TEAM, date=datetime.now().strftime("%d.%m.%Y"),
            photos=list(s["photos"]), lang=lg,
        )
        pdf, final_text = await asyncio.to_thread(report.build, rep)
        results.append((lg, rep, pdf, final_text))
    return results, failed


async def cmd_preview(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await allowed(update):
        return
    s = st(ctx)
    if not s["texts"] and not s["photos"]:
        await update.message.reply_text("Пока пусто. Пришли текст или фото.")
        return
    try:
        results, _ = await build_reports(update, ctx, with_translation=False)
    except Exception:
        log.exception("preview failed")
        await update.message.reply_text("Не получилось собрать предпросмотр 😕")
        return
    await update.message.reply_document(
        results[0][2], filename="preview.pdf",
        caption="Предпросмотр на твоём языке. Никуда не отправлено, /done отправит (с переводом, если он включён).")


async def cmd_done(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await allowed(update):
        return
    s = st(ctx)
    if not s["texts"] and not s["photos"]:
        await update.message.reply_text("Пока пусто. Пришли текст или фото.")
        return

    user = update.effective_user
    status = await update.message.reply_text(
        "⏳ Собираю отчёт и перевожу…" if translate_on(user.id) else "⏳ Собираю отчёт…")
    try:
        results, failed = await build_reports(update, ctx)
    except Exception:
        log.exception("build failed")
        await status.edit_text("Не получилось собрать отчёт 😕 Черновик сохранён, попробуй ещё раз.")
        return
    if not results:
        await status.edit_text("Не получилось собрать отчёт 😕 Черновик сохранён, попробуй ещё раз.")
        return

    lg0, rep0, _, final0 = results[0]
    base = f"report_{datetime.now():%Y-%m-%d_%H%M}_{user.id}"
    multi = len(results) > 1
    caption = f"📄 {rep0.title}\n👤 {rep0.author} · {rep0.date}"

    def fname(lg):
        return f"{base}_{lg}.pdf" if multi else f"{base}.pdf"

    def media(with_caption):
        return [InputMediaDocument(pdf, filename=fname(lg), caption=(caption if with_caption and i == 0 else None))
                for i, (lg, _, pdf, _) in enumerate(results)]

    if multi:
        await update.message.reply_media_group(media(False))
    else:
        await update.message.reply_document(results[0][2], filename=fname(lg0))
    if failed:
        await update.message.reply_text(
            "⚠️ Не удалось перевести на: " + ", ".join(translate.LANGS[l] for l, _ in failed)
            + ". Остальные файлы готовы, можно попробовать ещё раз позже.\nПричина: " + failed[0][1][:400])

    if REPORTS_CHAT_ID:
        try:
            if multi:
                await ctx.bot.send_media_group(REPORTS_CHAT_ID, media(True))
            else:
                await ctx.bot.send_document(REPORTS_CHAT_ID, results[0][2], filename=fname(lg0), caption=caption)
        except Exception:
            log.exception("send to group failed")
            await update.message.reply_text("⚠️ Не смог отправить в общую группу (бот добавлен в неё?).")

    try:
        await asyncio.to_thread(storage.save, user.id, rep0.author, rep0.title, final0, len(rep0.photos),
                                lg0, {lg: pdf for lg, _, pdf, _ in results}, base)
    except Exception:
        log.exception("supabase failed")

    s["texts"].clear()
    s["photos"].clear()
    s["title"] = None
    await status.delete()


# ---------- запуск ----------
def start_health_server():
    """Для хостингов (Render и т.п.), которым нужен открытый порт."""
    port = os.getenv("PORT")
    if not port:
        return

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *a):
            pass

    threading.Thread(target=HTTPServer(("0.0.0.0", int(port)), H).serve_forever, daemon=True).start()


def start_keepalive():
    """Раз в 12 часов трогаем Supabase, чтобы бесплатный проект не уходил в паузу."""
    if not storage.enabled():
        return

    def loop():
        while True:
            try:
                storage.ping()
            except Exception:
                log.exception("supabase ping failed")
            time.sleep(12 * 3600)

    threading.Thread(target=loop, daemon=True).start()


def start_selfping():
    """Render сам задаёт RENDER_EXTERNAL_URL. Обращаемся к своему адресу каждые 10 минут,
    чтобы бесплатный сервис не засыпал (засыпает после 15 минут без входящих запросов)."""
    url = os.getenv("RENDER_EXTERNAL_URL")
    if not url:
        return

    def loop():
        time.sleep(60)
        while True:
            try:
                urllib.request.urlopen(url, timeout=30).read()
            except Exception as e:
                log.warning("self-ping failed: %s", e)
            time.sleep(10 * 60)

    threading.Thread(target=loop, daemon=True).start()


async def post_init(app: Application):
    try:
        await app.bot.set_my_commands([BotCommand(c, d) for c, d in COMMANDS])
    except Exception:
        log.exception("set_my_commands failed")


def main():
    app = Application.builder().token(TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_start))
    app.add_handler(CommandHandler("chatid", cmd_chatid))
    for field in FIELDS:
        app.add_handler(CommandHandler(field, make_field_cmd(field)))
    app.add_handler(CommandHandler("lang", cmd_lang))
    app.add_handler(CallbackQueryHandler(on_lang_button))
    app.add_handler(CommandHandler("list", cmd_list))
    app.add_handler(CommandHandler("edit", cmd_edit))
    app.add_handler(CommandHandler("del", cmd_del))
    app.add_handler(CommandHandler("delphoto", cmd_delphoto))
    app.add_handler(CommandHandler("cancel", cmd_cancel))
    app.add_handler(CommandHandler("preview", cmd_preview))
    app.add_handler(CommandHandler("done", cmd_done))
    app.add_handler(MessageHandler(filters.PHOTO | filters.Document.IMAGE, on_image))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    start_health_server()
    start_keepalive()
    start_selfping()
    asyncio.set_event_loop(asyncio.new_event_loop())  # нужно для Python 3.14+
    app.run_polling()  # сообщения, пришедшие пока бот спал, обработаются после пробуждения


if __name__ == "__main__":
    main()
