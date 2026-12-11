"""Мини-реализация порядка символов для иврита (RTL), без внешних библиотек.
Принимает логическую строку, возвращает строку в визуальном порядке (для рисования слева направо)."""

_MIRROR = str.maketrans("()[]{}<>", ")(][}{><")


def _is_hebrew(ch):
    return "\u0590" <= ch <= "\u05FF"


def has_hebrew(text):
    return any(_is_hebrew(c) for c in text)


def to_visual(line: str) -> str:
    if not line or not has_hebrew(line):
        return line
    # 1. классы символов: R (иврит), L (латиница/кириллица/цифры), N (нейтральные)
    cls = []
    for ch in line:
        if _is_hebrew(ch):
            cls.append("R")
        elif ch.isalpha() or ch.isdigit():
            cls.append("L")
        else:
            cls.append("N")
    # разделители внутри чисел (3.5, 12:30, 1/2) остаются частью числа
    for i in range(1, len(line) - 1):
        if cls[i] == "N" and line[i] in ".,:/" and line[i - 1].isdigit() and line[i + 1].isdigit():
            cls[i] = "L"
    # 2. нейтральные: между одинаковыми классами берут их класс, иначе базовое направление (R)
    i = 0
    while i < len(cls):
        if cls[i] != "N":
            i += 1
            continue
        j = i
        while j < len(cls) and cls[j] == "N":
            j += 1
        left = cls[i - 1] if i > 0 else "R"
        right = cls[j] if j < len(cls) else "R"
        fill = left if left == right else "R"
        for k in range(i, j):
            cls[k] = fill
        i = j
    # 3. runs -> разворот порядка; внутри R-runs символы разворачиваются
    runs = []
    for ch, c in zip(line, cls):
        if runs and runs[-1][0] == c:
            runs[-1][1].append(ch)
        else:
            runs.append([c, [ch]])
    out = []
    for c, chars in reversed(runs):
        s = "".join(chars)
        out.append(s[::-1].translate(_MIRROR) if c == "R" else s)
    return "".join(out)
