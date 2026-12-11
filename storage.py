import os
from datetime import datetime

_client = None


def enabled():
    return bool(os.getenv("SUPABASE_URL") and os.getenv("SUPABASE_SERVICE_KEY"))


def _get():
    global _client
    if not enabled():
        return None
    if _client is None:
        from supabase import create_client
        _client = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_KEY"])
    return _client


def save(user_id, author, title, body, photos_count, lang, files: dict, basename):
    """files: {"ru": pdf_bytes, ...}. Кладёт PDF в Storage (bucket reports) и строку в таблицу reports."""
    sb = _get()
    if sb is None:
        return False
    folder = datetime.now().strftime("%Y-%m")
    bucket = sb.storage.from_("reports")
    paths = {}
    for lg, data in files.items():
        path = f"{folder}/{basename}_{lg}.pdf"
        bucket.upload(path, data, {"content-type": "application/pdf"})
        paths[lg] = path
    sb.table("reports").insert({
        "tg_user_id": user_id, "author": author, "title": title, "body": body,
        "photos_count": photos_count, "lang": lang, "files": paths,
    }).execute()
    return True


def load_settings():
    """Настройки всех пользователей {"id": {...}} или None, если Supabase не подключён."""
    sb = _get()
    if sb is None:
        return None
    rows = sb.table("settings").select("user_id,data").execute().data
    return {str(r["user_id"]): r["data"] for r in rows}


def save_settings(user_id, data):
    sb = _get()
    if sb is not None:
        sb.table("settings").upsert({"user_id": user_id, "data": data}).execute()


def ping():
    """Лёгкий запрос, чтобы бесплатный проект Supabase не засыпал."""
    sb = _get()
    if sb is not None:
        sb.table("settings").select("user_id").limit(1).execute()
