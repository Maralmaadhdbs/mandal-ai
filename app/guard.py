"""Number guard: a figure reaches the user only if it exists in the evidence.

In insurance the most damaging hallucination is a wrong amount, percentage or deadline. Text is
released sentence by sentence; a sentence with a figure that is not in the sources is withheld.
Source markers such as [3] are collected and removed on the way.
"""
from __future__ import annotations

import re

NOTICE = "Энэ хэсгийн тоон мэдээллийг албан эх сурвалжаас баталгаажуулж чадсангүй тул 7575-2000 дугаараас лавлана уу."

_NUM = re.compile(r"\d{1,3}(?:[,\u00a0 ]\d{3})+(?!\d)|\d+(?:\.\d+)?")
_SCALE = [("их наяд", 10**12), ("тэрбум", 10**9), ("сая", 10**6), ("мянга", 10**3), ("мянган", 10**3)]
_UNIT = re.compile(r"\s*(?:%|₮|\$|хувь|төг|ам\.?\s?дол|дол|хоног|өдөр|өдр|цаг|сар|жил|нас|мян|сая|тэрбум|минут)", re.I)
_LIST_MARKER = re.compile(r"^\s*(?:[-*•]\s*)?(?:\*\*)?\d{1,2}[.)]\s", re.M)
# Figures written as words that `digits` could not read cannot be checked, so they are not let through.
_SPELLED = re.compile(r"(?<!\w)(?<!\d )(?:арав|арван|хорь|хорин|гуч|гучин|дөч|дөчин|тавь|тавин|жар|жаран|дал|далан|ная|наян|ер(?! нь)|ерэн"
                      r"|зуу|зуун|мянга|мянган|сая)(?!\w)", re.I)
_ONES = {w: n for n, ws in enumerate(("нэг нэгэн", "хоёр", "гурав гурван", "дөрөв дөрвөн", "тав таван", "зургаа зургаан",
                                       "долоо долоон", "найм найман", "ес есөн"), 1) for w in ws.split()}
_TENS = {w: n * 10 for n, ws in enumerate(("арав арван", "хорь хорин", "гуч гучин", "дөч дөчин", "тавь тавин", "жар жаран",
                                            "дал далан", "ная наян", "ер ерэн"), 1) for w in ws.split()}
_WORD = "|".join(sorted([*_ONES, *_TENS, "зуу", "зуун", "мянга", "мянган", "сая"], key=len, reverse=True))
_RUN = re.compile(rf"(?<!\w)(?<!\d )(?:{_WORD})(?:\s+(?:{_WORD}))*(?!\w)(?! нь)", re.I)
# "102" once came back as "нэг зуу" (100). 100 is also a real percentage, so a phone number in words is never converted.
_PHONE = re.compile(r"дугаар|утас|залга", re.I)
_MARKER = re.compile(r"\s*\[(\d{1,2}(?:\s*,\s*\d{1,2})*)\]")
# A marker can follow the full stop ("... 80%. [3] Next"), so it belongs to the sentence before it.
_BOUNDARY = re.compile(r"\n+|(?:(?<=[^\d\s][.!?…])|(?<=\d%[.!?])|(?<=\]))\s+(?!\s*\[)")


def _value(words: list[str]) -> int | None:
    """Value of a spelled-out figure below a million; None when the words do not form one number."""
    total, group, one, last = 0, 0, 0, 10**6  # `last`: size of the previous part, which must keep shrinking
    for w in words:
        if w in _ONES:
            if one or last <= 1:
                return None
            one = _ONES[w]
        elif w in _TENS:
            ten = _TENS[w]
            if one and ten != 10 or last <= 10:  # "найман арав" is 80, "найман хорь" is nothing
                return None
            group, one, last = group + ten * (one or 1), 0, 10
        elif w.startswith("зуу"):
            if last <= 100:
                return None
            group, one, last = group + 100 * (one or 1), 0, 100
        else:  # мянга
            if total or not (group or one):
                return None
            total, group, one, last = (group + one) * 1000, 0, 0, 1000
    return total + group + one


def digits(sentence: str) -> str:
    """Rewrites figures spelled out in words as digits, so that they can be checked like any other."""
    if _PHONE.search(sentence):
        return sentence

    def rewrite(m: re.Match) -> str:
        words = m.group().lower().split()
        million = words[-1] == "сая"
        value = _value(words[:-1] if million else words)
        if not value or not million and all(w in _ONES for w in words):  # "нэг удаа" stays as it is
            return m.group()
        return f"{value:,}" + (" сая" if million else "")

    return _RUN.sub(rewrite, sentence)


def _numbers(text: str) -> list[tuple[float, float, bool]]:
    """(value as written, value with сая/мянга applied, carries a unit) for each figure."""
    out = []
    for m in _NUM.finditer(text):
        value = float(re.sub(r"[,\u00a0 ]", "", m.group()))
        tail = text[m.end():m.end() + 12].lower().lstrip()
        scale = next((s for word, s in _SCALE if tail.startswith(word)), 1)
        has_unit = bool(_UNIT.match(text[m.end():])) or text[:m.start()].rstrip().endswith("$")
        out.append((value, round(value * scale, 4), has_unit))
    return out


def evidence_numbers(*texts: str) -> set[float]:
    return {v for t in texts for raw, scaled, _ in _numbers(t) for v in (raw, scaled)}


def unsupported(sentence: str, allowed: set[float]) -> list[float]:
    body = _LIST_MARKER.sub("", re.sub(r"https?://\S+", "", sentence))
    bad = []
    for raw, scaled, has_unit in _numbers(body):
        if raw <= 10 and raw == scaled and not has_unit:
            continue  # counting words such as "3 багц"
        if scaled not in allowed:
            bad.append(scaled)
    return bad


class SentenceGate:
    """Buffers streamed text and releases complete sentences whose figures are all supported."""

    def __init__(self, allowed: set[float], spelled: bool = True):
        self.spelled = spelled  # whether figures written as words are acceptable
        self.allowed, self.buf, self.blocked, self._noticed = allowed, "", [], False
        self.cited: list[int] = []

    def _check(self, sentence: str) -> str:
        markers = [int(n) for m in _MARKER.finditer(sentence) for n in m.group(1).split(",")]
        sentence = _MARKER.sub("", sentence)
        if not self.spelled:
            sentence = digits(sentence)
        bad = unsupported(sentence, self.allowed)
        if not self.spelled:
            bad = bad + _SPELLED.findall(sentence)
        if not bad:
            self.cited += markers
            return sentence
        self.blocked += bad
        end = re.search(r"\s*$", sentence).group()
        if self._noticed:
            return end
        self._noticed = True
        return NOTICE + (end or " ")

    def feed(self, text: str) -> str:
        self.buf += text
        out, start = "", 0
        for m in _BOUNDARY.finditer(self.buf):
            if m.end() == len(self.buf):
                break  # the boundary may still be growing
            out += self._check(self.buf[start:m.end()])
            start = m.end()
        self.buf = self.buf[start:]
        return out

    def flush(self) -> str:
        rest, self.buf = self.buf, ""
        return self._check(rest) if rest else ""
