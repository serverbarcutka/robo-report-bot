"""Перевод ru/en/he без ключей. Пробуем по очереди:
1) Google (gtx), 2) Google (веб-версия), 3) MyMemory.
Если все отказали, поднимается ошибка с причинами каждого."""
import html
import json
import logging
import os
import re
import urllib.parse
import urllib.request

log = logging.getLogger("translate")

LANGS = {"ru": "Русский", "en": "English", "he": "עברית"}
_GOOGLE = {"ru": "ru", "en": "en", "he": "iw"}
_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                     "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"}
BATCH = 600      # символов за один запрос
LONG_LINE = 550  # строки длиннее режем по предложениям


def _http(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=_UA), timeout=15) as r:
        return r.read().decode("utf-8", "replace")


def _google_gtx(text, src, tgt):
    q = urllib.parse.urlencode({"client": "gtx", "sl": _GOOGLE[src], "tl": _GOOGLE[tgt], "dt": "t", "q": text})
    js = json.loads(_http("https://translate.googleapis.com/translate_a/single?" + q))
    return "".join(seg[0] for seg in js[0] if seg and seg[0])


def _google_web(text, src, tgt):
    q = urllib.parse.urlencode({"sl": _GOOGLE[src], "tl": _GOOGLE[tgt], "q": text})
    page = _http("https://translate.google.com/m?" + q)
    m = re.search(r'class="result-container">(.*?)</div>', page, re.S)
    if not m:
        raise RuntimeError("нет результата в ответе")
    return html.unescape(m.group(1))


def _mymemory(text, src, tgt):
    params = {"q": text, "langpair": f"{src}|{tgt}"}
    if os.getenv("MYMEMORY_EMAIL"):
        params["de"] = os.environ["MYMEMORY_EMAIL"]  # с почтой лимит в день выше
    js = json.loads(_http("https://api.mymemory.translated.net/get?" + urllib.parse.urlencode(params)))
    if str(js.get("responseStatus")) != "200":
        raise RuntimeError(str(js.get("responseDetails") or js.get("responseStatus"))[:120])
    return js["responseData"]["translatedText"]


def _pieces(line, limit=350):
    """Режем длинную строку по предложениям/словам на куски не длиннее limit."""
    out, cur = [], ""
    for sent in re.split(r"(?<=[.!?])\s+", line):
        for word in sent.split():
            while len(word) > limit:
                if cur:
                    out.append(cur)
                    cur = ""
                out.append(word[:limit])
                word = word[limit:]
            if len(cur) + len(word) + 1 > limit and cur:
                out.append(cur)
                cur = word
            else:
                cur = (cur + " " + word).strip()
    if cur:
        out.append(cur)
    return out


def _one(text, src, tgt):
    errs = []
    for name, fn in (("google", _google_gtx), ("google-web", _google_web)):
        try:
            return fn(text, src, tgt)
        except Exception as e:
            errs.append(f"{name}: {e}")
            log.warning("%s failed: %s", name, e)
    try:
        return " ".join(_mymemory(p, src, tgt) for p in _pieces(text.replace("\n", " ")))
    except Exception as e:
        errs.append(f"mymemory: {e}")
        log.warning("mymemory failed: %s", e)
    raise RuntimeError(" | ".join(errs))


def _translate_lines(lines, src, tgt):
    out, batch, size = [], [], 0

    def flush():
        if not batch:
            return
        res = _one("\n".join(batch), src, tgt).split("\n")  # если все сервисы отказали, это поднимет ошибку
        if len(res) == len(batch):
            out.extend(res)
        else:  # сервис склеил или потерял переносы: переводим построчно
            out.extend(_one(line, src, tgt).replace("\n", " ") for line in batch)

    for line in lines:
        if batch and size + len(line) + 1 > BATCH:
            flush()
            batch, size = [], 0
        batch.append(line)
        size += len(line) + 1
    flush()
    return out


def translate_text(text, src, tgt):
    if not text.strip() or src == tgt:
        return text
    lines = text.split("\n")
    idx = [i for i, l in enumerate(lines) if l.strip()]
    flat, counts = [], []
    for i in idx:  # длинные строки режем на куски, потом склеиваем обратно
        segs = [lines[i]] if len(lines[i]) <= LONG_LINE else _pieces(lines[i], 500)
        flat += segs
        counts.append(len(segs))
    tr = _translate_lines(flat, src, tgt)
    pos = 0
    for i, n in zip(idx, counts):
        lines[i] = " ".join(t.strip() for t in tr[pos:pos + n])
        pos += n
    return "\n".join(lines)
