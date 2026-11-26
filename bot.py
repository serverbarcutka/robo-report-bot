import asyncio
import io
import json
import logging
import os
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

from PIL import Image, ImageOps
from telegram import BotCommand, Update
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

import report
import storage

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("bot")

TOKEN = os.environ["BOT_TOKEN"]
REPORTS_CHAT_ID = int(os.getenv("REPORTS_CHAT_ID") or 0) or None
ALLOWED = {int(x) for x in os.getenv("ALLOWED_USER_IDS", "").replace(" ", "").split(",") if x}
TEAM = os.getenv("TEAM_NAME", "")
SETTINGS_FILE = os.getenv("SETTINGS_FILE", "settings.json")
DEFAULT_TITLE = "Отчёт о проделанной работе"
MAX_PHOTOS = 12

FIELDS = {"title": "Заголовок", "author": "Имя автора", "team": "Название команды"}

COMMANDS = [
    ("done", "Собрать отчёт и отправить"),
    ("preview", "Посмотреть PDF (только тебе)"),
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
    "3. /done: собрать PDF и DOCX и отправить тебе и в общую группу\n\n"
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


# ---------- настройки (имя автора, команда) ----------
def _load_settings():
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


SETTINGS = _load_settings()


def user_cfg(uid):
    return SETTINGS.setdefault(str(uid), {})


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
        log.exception("cannot save settings")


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


async def cmd_list(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await allowed(update):
        return
    s = st(ctx)
    uid = update.effective_user.id
    cfg = user_cfg(uid)
    lines = [
        f"Заголовок: {s['title'] or DEFAULT_TITLE}",
        f"Автор: {cfg.get('author') or update.effective_user.full_name}",
        f"Команда: {cfg.get('team') or TEAM or '—'}",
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
async def make_report(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    s = st(ctx)
    user = update.effective_user
    cfg = user_cfg(user.id)
    rep = report.Report(
        title=s["title"] or DEFAULT_TITLE,
        body="\n\n".join(s["texts"]),
        author=cfg.get("author") or user.full_name,
        team=cfg.get("team") or TEAM,
        date=datetime.now().strftime("%d.%m.%Y"),
        photos=list(s["photos"]),
    )
    pdf, docx, final_body = await asyncio.to_thread(report.build_both, rep)
    return rep, pdf, docx, final_body


async def cmd_preview(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await allowed(update):
        return
    s = st(ctx)
    if not s["texts"] and not s["photos"]:
        await update.message.reply_text("Пока пусто. Пришли текст или фото.")
        return
    try:
        rep, pdf, _, _ = await make_report(update, ctx)
    except Exception:
        log.exception("preview failed")
        await update.message.reply_text("Не получилось собрать предпросмотр 😕")
        return
    await update.message.reply_document(pdf, filename="preview.pdf",
                                        caption="Предпросмотр. Никуда не отправлено, /done отправит.")


async def cmd_done(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not await allowed(update):
        return
    s = st(ctx)
    if not s["texts"] and not s["photos"]:
        await update.message.reply_text("Пока пусто. Пришли текст или фото.")
        return

    status = await update.message.reply_text("⏳ Собираю отчёт…")
    user = update.effective_user
    try:
        rep, pdf, docx, final_body = await make_report(update, ctx)
    except Exception:
        log.exception("build failed")
        await status.edit_text("Не получилось собрать отчёт 😕 Черновик сохранён, попробуй ещё раз.")
        return

    base = f"report_{datetime.now():%Y-%m-%d_%H%M}_{user.id}"
    caption = f"📄 {rep.title}\n👤 {rep.author} · {rep.date}"

    await update.message.reply_document(pdf, filename=base + ".pdf")
    await update.message.reply_document(docx, filename=base + ".docx")

    if REPORTS_CHAT_ID:
        try:
            await ctx.bot.send_document(REPORTS_CHAT_ID, pdf, filename=base + ".pdf", caption=caption)
            await ctx.bot.send_document(REPORTS_CHAT_ID, docx, filename=base + ".docx")
        except Exception:
            log.exception("send to group failed")
            await update.message.reply_text("⚠️ Не смог отправить в общую группу (бот добавлен в неё?).")

    try:
        await asyncio.to_thread(storage.save, user.id, rep.author, rep.title, final_body,
                                len(rep.photos), pdf, docx, base)
    except Exception:
        log.exception("supabase failed")

    s["texts"].clear()
    s["photos"].clear()
    s["title"] = None
    await status.delete()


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
    asyncio.set_event_loop(asyncio.new_event_loop())  # нужно для Python 3.14+
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
