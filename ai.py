import json
import os
import re
import urllib.request

MODEL = os.getenv("AI_MODEL", "claude-sonnet-5-5")

SYSTEM = """Ты помощник робототехнической команды. Тебе присылают черновик отчёта о проделанной работе.
Перепиши его аккуратно: исправь ошибки, убери мусор и повторы, раздели на короткие абзацы и пункты (пункты начинай с "• ").
Ничего не выдумывай: не добавляй факты, числа, имена и результаты, которых нет в черновике. Язык оставь исходный.
Длина не больше ~1500 символов, текст должен поместиться на одну страницу вместе с фото.
Если заголовок не дан, придумай короткий.
Верни ТОЛЬКО JSON без пояснений: {"title": "...", "body": "..."}. Переносы строк в body записывай как \\n."""


def polish(text: str, title: str | None):
    # Без SDK: обычный HTTPS-запрос, чтобы не зависеть от лишних библиотек
    payload = {
        "model": MODEL,
        "max_tokens": 1500,
        "system": SYSTEM,
        "messages": [{
            "role": "user",
            "content": f"Заголовок (может быть пустым): {title or ''}\n\nЧерновик:\n{text}",
        }],
    }
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "x-api-key": os.environ["ANTHROPIC_API_KEY"],
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        resp = json.load(r)
    raw = "".join(b["text"] for b in resp["content"] if b["type"] == "text")
    data = json.loads(re.search(r"\{.*\}", raw, re.S).group(0))
    return (data.get("title") or title), data["body"].strip()
