import os
from datetime import datetime

_client = None


def _get():
    global _client
    url, key = os.getenv("SUPABASE_URL"), os.getenv("SUPABASE_SERVICE_KEY")
    if not url or not key:
        return None
    if _client is None:
        from supabase import create_client
        _client = create_client(url, key)
    return _client


def save(user_id: int, author: str, title: str, body: str, photos_count: int,
         pdf: bytes, docx: bytes, basename: str):
    """Кладёт файлы в Storage (bucket reports) и строку в таблицу reports."""
    sb = _get()
    if sb is None:
        return False
    folder = datetime.now().strftime("%Y-%m")
    pdf_path = f"{folder}/{basename}.pdf"
    docx_path = f"{folder}/{basename}.docx"
    bucket = sb.storage.from_("reports")
    bucket.upload(pdf_path, pdf, {"content-type": "application/pdf"})
    bucket.upload(
        docx_path, docx,
        {"content-type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"},
    )
    sb.table("reports").insert({
        "tg_user_id": user_id, "author": author, "title": title, "body": body,
        "photos_count": photos_count, "pdf_path": pdf_path, "docx_path": docx_path,
    }).execute()
    return True
