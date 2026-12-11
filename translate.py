"""Перевод ru/en/he без ключей: основной сервис Google (gtx), запасной MyMemory."""
import json
import logging
import re
import time
import urllib.parse
import urllib.request

log = logging.getLogger("translate")

LANGS = {"ru": "Русский", "en": "English", "he": "עברית"}
_GOOGLE = {"ru": "ru", "en": "en", "he": "iw"}
_skip_google_until = 0.0


def _google(text, src, tgt):
    url = "https://translate.googleapis.com/translate_a/single?" + urllib.parse.urlencode(
        {"client": "gtx", "sl": _GOOGLE[src], "tl": _GOOGLE[tgt], "dt": "t"})
    req = urllib.request.Request(
        url, data=urllib.parse.urlencode({"q": text}).encode(), headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        js = json.loads(r.read().decode("utf-8"))
    return "".join(seg[0] for seg in js[0] if seg and seg[0])


def _mymemory(text, src, tgt):
    url = "https://api.mymemory.translated.net/get?" + urllib.parse.urlencode(
        {"q": text, "langpair": f"{src}|{tgt}"})
    with urllib.request.urlopen(url, timeout=15) as r:
        js = json.loads(r.read().decode("utf-8"))
    if str(js.get("responseStatus")) != "200":
        raise RuntimeError(js.get("responseDetails") or "MyMemory error")
    return js["responseData"]["translatedText"]


def _pieces(line, limit=350):
    """MyMemory принимает до ~500 байт: режем по предложениям/словам."""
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
    """Один кусок текста: Google, при сбое MyMemory."""
    global _skip_google_until
    if time.time() >= _skip_google_until:
        try:
            return _google(text, src, tgt)
        except Exception as e:
            log.warning("google failed: %s", e)
            _skip_google_until = time.time() + 600  # 10 минут не пробуем
    return " ".join(_mymemory(p, src, tgt) for p in _pieces(text.replace("\n", " ")))


def _translate_lines(lines, src, tgt):
    out, batch, size = [], [], 0

    def flush():
        if not batch:
            return
        try:
            res = _one("\n".join(batch), src, tgt).split("\n")
            if len(res) == len(batch):
                out.extend(res)
                return
        except Exception as e:
            log.warning("batch failed: %s", e)
        out.extend(_one(line, src, tgt).replace("\n", " ") for line in batch)  # построчно

    for line in lines:
        if batch and size + len(line) + 1 > 1500:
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
    for i, t in zip(idx, _translate_lines([lines[i] for i in idx], src, tgt)):
        lines[i] = t.strip()
    return "\n".join(lines)
