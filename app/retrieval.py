"""In-process search for Mongolian text: Cyrillic, Latin transliteration ("galig") and typos.

Three ideas make this work without an embedding service (no extra key, about a millisecond per query):
1. Every word, Cyrillic or Latin, is folded to one Latin skeleton. Vowels people mix up when typing
   (о/ө/у/ү) collapse, so "нөхөн төлбөр", "nuhun tulbur" and "nohon tolbor" are the same query.
2. BM25 runs over whole words, 5- and 3-letter prefixes (Mongolian is suffix-heavy: шүд/шүдний) and
   character 4-grams (typos).
3. When the product is known, from this question or the previous turn, its passages are boosted.
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

KB_PATH = Path(__file__).resolve().parent.parent / "data" / "kb.json"

_CYR = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yu", "ж": "j", "з": "z", "и": "i",
    "й": "i", "к": "k", "л": "l", "м": "m", "н": "n", "о": "u", "ө": "u", "п": "p", "р": "r", "с": "s",
    "т": "t", "у": "u", "ү": "u", "ф": "f", "х": "h", "ц": "c", "ч": "c", "ш": "q", "щ": "q", "ъ": "",
    "ы": "i", "ь": "", "э": "e", "ю": "yu", "я": "ya",
})
_LATIN = [("sh", "q"), ("ch", "c"), ("ts", "c"), ("kh", "h"), ("zh", "j"), ("x", "h"), ("w", "v"),
          ("vv", "u"), ("ye", "e"), ("ö", "u"), ("ü", "u"), ("o", "u")]
_WORD = re.compile(r"[a-zöüа-яёөү]+|\d+(?:[.,]\d+)*")


def fold(word: str) -> str:
    if re.search("[a-zöü]", word):
        for src, dst in _LATIN:
            word = word.replace(src, dst)
        word = re.sub(r"(?<![aeiuy])v(?![aeiuy])", "u", word)  # "tulbvr": v typed for ү
        word = re.sub(r"y(?![aeu])", "i", word)
    else:
        word = word.translate(_CYR)
    return re.sub(r"(.)\1+", r"\1", word) if not word[:1].isdigit() else word.replace(",", "")


STOP = {fold(w) for w in """ба бол нь юм вэ бэ уу үү юу ямар хэрхэн яаж би та танай манай минь надад намайг энэ тэр эсвэл болон
мөн гэж гэсэн байна байгаа байдаг байх болох вэ шүү даа л ч тухай талаар хэлж өгөөч өгнө үү хэд хэдэн хүсэж сайн уу
the is a of what how do i my for to and in""".split()}


def words(text: str) -> list[str]:
    return [w for w in (fold(x) for x in _WORD.findall(text.lower())) if w and w not in STOP]


def features(text: str) -> Counter:
    out: Counter = Counter()
    for w in words(text):
        out["w:" + w] += 1
        if len(w) >= 3 and not w[0].isdigit():
            out["s:" + w[:3]] += 1
        if len(w) >= 5:
            out["p:" + w[:5]] += 1
        if len(w) >= 4 and not w[0].isdigit():
            for i in range(len(w) - 3):
                out["g:" + w[i:i + 4]] += 1
    return out


WEIGHT = {"w": 1.0, "p": 1.0, "s": 0.35, "g": 0.25}

# Everyday wording -> the wording Mandal's documents use. Keys are matched on folded prefixes.
SYNONYMS = {
    "машин": "тээврийн хэрэгсэл автомашин", "каско": "автомашины даатгал сайн дурын", "үнэ": "хураамж", "төлөх": "хураамж",
    "хямд": "хураамж", "виз": "шенген гадаад аялал", "schengen": "шенген", "онгоц": "нислэг", "flight": "нислэг",
    "чемодан": "ачаа тээш", "багаж": "ачаа тээш", "паспорт": "бичиг баримт", "согтуу": "согтууруулах ундаа", "архи": "согтууруулах ундаа",
    "аваар": "осол мөргөлдөх", "мөргүүлсэн": "мөргөлдөх осол", "хулгайлагдсан": "хулгай", "бичиг": "материал", "баримт": "материал",
    "франшиз": "даатгуулагчийн хариуцах хэсэг", "deductible": "даатгуулагчийн хариуцах хэсэг", "цуцлах": "гэрээг цуцлах буцаан",
    "хаана": "хаяг", "байршил": "хаяг дүүрэг", "утас": "лавлах төв 7575-2000", "холбогдох": "хаяг лавлах төв", "claim": "нөхөн төлбөр", "insurance": "даатгал",
    "travel": "аяллын", "child": "хүүхдийн", "цагийн": "ажлын цаг", "ажилладаг": "ажлын цаг хуваарь",
    "covid": "ковид", "корона": "ковид", "байгуулагдсан": "компани анхны гараагаа эхлүүлж", "захирал": "захирал гүйцэтгэх", "дивиденд": "ногдол ашиг",
    "зарах": "гэрээг цуцлах хураамж эргүүлэн буцаан", "зарсан": "гэрээг цуцлах хураамж эргүүлэн буцаан",
    "зарчих": "гэрээг цуцлах хураамж эргүүлэн буцаан", "буцааж": "гэрээг цуцлах хураамж эргүүлэн буцаан",
}
_SYN = {fold(k): words(v) for k, v in SYNONYMS.items()}

PRODUCT_TERMS = {
    1: ["автомашин", "машин", "тээврийн хэрэгсэл", "жолооч", "каско", "толин", "дугуй", "мөргөлдсөн", "мөргүүлсэн"],
    2: ["гадаад", "виз", "шенген", "schengen", "нислэг", "онгоц", "travel", "европ", "солонгос", "япон", "хятад", "турк", "тайланд", "америк"],
    3: ["дотоод", "хөдөө", "орон нутаг аялал"],
    4: ["хүүхэд", "хүүхдийн", "хүүхдээ", "охин", "сурагч", "child"],
    5: ["хувь хүн", "гэнэтийн ослын даатгал", "45000"],
    101: ["хүнд машин", "машин механизм", "экскаватор", "кран", "бульдозер"],
    102: ["ачаа тээврийн", "карго", "cargo"],
    103: ["эрүүл мэндийн даатгал", "ажилтны эрүүл мэнд", "жаргалан", "health"],
    104: ["удирдах албан тушаалтан", "захирлын хариуцлага", "удирдлагын хариуцлага"],
    105: ["ерөнхий хариуцлага", "байгууллагын хариуцлага"],
    106: ["ажил олгогч", "үйлдвэрлэлийн осол"],
    107: ["давхар даатгал"],
    108: ["барилга угсралт", "барилгын ажил", "гүйцэтгэгчийн эрсдэл"],
}
SAVINGS = 201  # Мандал Хуримтлал, an investment fund of a sister company
PRODUCT_TERMS[SAVINGS] = ["хуримтлал", "хуримтлуулах", "мандал ассет", "mandal asset", "mandal savings", "хөрөнгө оруулалтын сан", "нэгж эрх"]
_TERMS = {pid: [[w[:6] for w in words(t)] for t in terms] for pid, terms in PRODUCT_TERMS.items()}


def detect_products(text: str) -> set[int]:
    ws = words(text)
    return {pid for pid, terms in _TERMS.items()
            if any(all(any(w.startswith(p) for w in ws) for p in term) for term in terms)}


@dataclass(frozen=True)
class Chunk:
    id: str
    kind: str
    product: int | None
    title: str
    section: str
    url: str
    text: str


_POSTS = re.compile(r"захирал|удирдлага|zahiral|udirdlaga|\bceo\b|director", re.I)
_DETAIL = re.compile(rf"(?:^| )(?:{fold('дэлгэрэнгүй')[:7]}|{fold('танилцуул')[:7]}|{fold('тайлбарла')[:7]})")
KIND_BOOST = {"product": 1.2, "faq": 1.25, "claims": 1.15, "company": 1.0, "contract": 1.0, "news": 0.55}


class Index:
    K1, B = 1.3, 0.6

    def __init__(self, path: Path = KB_PATH):
        raw = json.loads(path.read_text(encoding="utf-8"))
        self.products: list[dict] = raw["products"]
        self.business: list[dict] = raw["business"]
        self.fetched_at: str = raw["fetched_at"]
        self.chunks = [Chunk(**c) for c in raw["chunks"]]
        self.postings: dict[str, list[tuple[int, int]]] = defaultdict(list)
        self.length: list[int] = []
        for i, c in enumerate(self.chunks):
            # Title and section are repeated: a passage under the right heading should win.
            feats = features(f"{c.title} {c.section} {c.section} {c.text}")
            self.length.append(sum(n for f, n in feats.items() if f[0] == "w"))
            for f, n in feats.items():
                self.postings[f].append((i, n))
        self.avg = sum(self.length) / len(self.length)

    def exclusions(self, product: int) -> list[Chunk]:
        """A product's "we do not pay when..." lists: the short FAQ version first, then the contract."""
        found = [c for c in self.chunks if c.product == product and re.search("ОЛГОХГҮЙ|ХАМААРАХГҮЙ", c.section.upper())]
        return sorted(found, key=lambda c: c.kind != "faq")[:4]

    def gather(self, text: str, *, context: str = "", products: set[int] | None = None,
               related: set[int] = frozenset(), k: int = 7) -> list[Chunk]:
        """Search results plus the exclusions of the product in question.

        "Will it pay if...?" must never be answered from the coverage side alone.
        `related`: products of the previous turn, for a short follow-up that may still be about them."""
        hits = self.search(text, context=context, products=products, related=related, k=k)
        if products and len(products) <= 2:
            hits += [c for p in sorted(products) for c in self.exclusions(p) if c not in hits]
        if products and len(products) == 1 and _DETAIL.search(" ".join(words(text))):
            hits += [c for c in self.chunks if c.product in products and c not in hits and (
                c.kind in ("product", "faq") or re.search("ОЛГОХГҮЙ|НӨХӨН ТӨЛБӨР", c.section.upper()))][:14]
        return hits

    def _query(self, text: str, context: str) -> dict[str, float]:
        query: dict[str, float] = defaultdict(float)
        for f in features(text):
            query[f] = 1.0
        for w in words(text):
            for key, extra in _SYN.items():
                if w == key or (len(key) >= 4 and w.startswith(key)):
                    for f in features(" ".join(extra)):
                        query[f] = max(query[f], 0.6)
        for f in features(context):  # previous question, for follow-ups such as "тэгвэл хөдөө бол?"
            query[f] = max(query[f], 0.25)
        return query

    def search(self, text: str, *, context: str = "", products: set[int] | None = None,
               related: set[int] = frozenset(), k: int = 7) -> list[Chunk]:
        scores: dict[int, float] = defaultdict(float)
        n = len(self.chunks)
        for f, qw in self._query(text, context).items():
            posting = self.postings.get(f)
            if not posting:
                continue
            idf = math.log(1 + (n - len(posting) + 0.5) / (len(posting) + 0.5))
            for i, tf in posting:
                norm = tf + self.K1 * (1 - self.B + self.B * self.length[i] / self.avg)
                scores[i] += WEIGHT[f[0]] * qw * idf * tf * (self.K1 + 1) / norm
        for i in scores:
            c = self.chunks[i]
            scores[i] *= KIND_BOOST[c.kind]
            if c.product == SAVINGS and SAVINGS not in (products or ()):
                scores[i] = 0.0  # how to close a savings plan is no answer to "how do I cancel my policy?"
            if products and c.product is not None:
                scores[i] *= 1.5 if c.product in products else 0.5
                if c.kind == "claims" and c.product not in products | related:
                    scores[i] = 0.0  # the steps of one product are wrong advice for another
            if c.kind == "news" and _POSTS.search(text):
                scores[i] = 0.0  # an old appointment must not compete with the company page
        ranked = sorted((i for i in scores if scores[i]), key=lambda i: (-scores[i], i))[:k]
        return [self.chunks[i] for i in ranked]
