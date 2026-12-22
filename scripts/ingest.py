"""Collect Mandal Insurance's public web content into data/kb.json.

mandal.mn is a Next.js site: the visible HTML only says "loading", while the real
content sits in the React Server Components payload inside the page. We decode that
payload instead of driving a browser, so ingestion needs only the standard library.

Usage: python scripts/ingest.py
"""
from __future__ import annotations

import html
import json
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

BASE = "https://www.mandal.mn"
OUT = Path(__file__).resolve().parent.parent / "data" / "kb.json"
PRODUCT_IDS = range(1, 6)
MAX_CHARS = 1100
BLOCK_TAGS = {"p", "div", "li", "br", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "section", "button", "summary"}


def fetch(path: str) -> str:
    req = urllib.request.Request(BASE + path, headers={"User-Agent": "Mozilla/5.0 (compatible; kb-ingest)"})
    with urllib.request.urlopen(req, timeout=30) as res:
        return res.read().decode("utf-8")


# --- Next.js payload ---------------------------------------------------------
def flight_payload(page: str) -> str:
    parts = re.findall(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)', page)
    return "".join(json.loads(p) for p in parts)


def flight_rows(payload: str) -> dict[str, str]:
    """Rows are `id:value\\n`, or `id:T<hex byte length>,<text>` for long strings."""
    data, rows, i = payload.encode("utf-8"), {}, 0
    head, text = re.compile(rb"([0-9a-f]+):"), re.compile(rb"T([0-9a-f]+),")
    while i < len(data):
        m = head.match(data, i)
        if not m:
            j = data.find(b"\n", i)
            i = len(data) if j < 0 else j + 1
            continue
        key, i = m.group(1).decode(), m.end()
        if t := text.match(data, i):
            end = t.end() + int(t.group(1), 16)
            rows[key], i = data[t.end():end].decode("utf-8", "replace"), end
        else:
            j = data.find(b"\n", i)
            j = len(data) if j < 0 else j
            rows[key], i = data[i:j].decode("utf-8", "replace"), j + 1
    return rows


def resolve(value, rows: dict[str, str]):
    if isinstance(value, dict):
        return {k: resolve(v, rows) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve(v, rows) for v in value]
    if isinstance(value, str) and re.fullmatch(r"\$[0-9a-f]+", value):
        return rows.get(value[1:], "")
    return value


def objects(payload: str, pattern: str) -> list[dict]:
    rows, decoder, found = flight_rows(payload), json.JSONDecoder(), []
    for m in re.finditer(pattern, payload):
        try:
            found.append(resolve(decoder.raw_decode(payload, m.start())[0], rows))
        except json.JSONDecodeError:
            continue
    return found


# --- HTML to text ------------------------------------------------------------
class TextExtractor(HTMLParser):
    """HTML to lines. Table rows become `a | b | c`; check icons become words."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lines: list[str] = []
        self.buf = ""
        self.row: list[str] | None = None
        self.skip = 0

    def flush(self) -> None:
        line = re.sub(r"\s+", " ", self.buf).strip()
        self.buf = ""
        if line:
            self.lines.append(line)

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        elif tag == "tr":
            self.flush()
            self.row = []
        elif tag == "img" and self.row is not None and "check" in (dict(attrs).get("src") or ""):
            self.buf += " ✓ хамаарна "
        elif tag in BLOCK_TAGS:
            if self.row is None:
                self.flush()
            else:
                self.buf += " "

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)
        elif tag in ("td", "th") and self.row is not None:
            self.row.append(re.sub(r"\s+", " ", self.buf).strip())
            self.buf = ""
        elif tag == "tr" and self.row is not None:
            if any(self.row):
                self.lines.append(" | ".join(c for c in self.row if c))
            self.row = None
        elif tag in BLOCK_TAGS and self.row is None:
            self.flush()

    def handle_data(self, data):
        if not self.skip:
            self.buf += data


def to_lines(markup: str) -> list[str]:
    parser = TextExtractor()
    parser.feed(markup or "")
    parser.flush()
    return parser.lines


def plain(markup: str) -> str:
    return " ".join(to_lines(markup))


def faq_lines(markup: str) -> list[str]:
    """Some answers put several numbered questions in one paragraph; give each its own line."""
    text = "\n".join(to_lines(markup))
    text = re.sub(r"(?<=[.?!])\s+(?=\d{1,2}\.\s?[А-ЯӨҮЁ])", "\n", text)
    text = re.sub(r"(^\d{1,2}\.\s[^?\n]{5,120}\?)[ \t]+", r"\1\n", text, flags=re.M)
    return [x.strip() for x in text.split("\n") if x.strip()]


# --- Chunking ----------------------------------------------------------------
HEADING = re.compile(r"^(?:[А-ЯӨҮЁ]+\.\s*)?[IVX\d.\-РҮЭСГЧД]*\s*[А-ЯӨҮЁ][А-ЯӨҮЁ\s,/.“”\"–\-()]{5,}$")
NUMBERED = re.compile(r"^\d+(?:\.\d+)?\.\s*\S.{3,110}$")
QUESTION = re.compile(r"^\d+\.\s.*\?\s*$")


def split_sections(lines: list[str], default: str) -> list[tuple[str, list[str]]]:
    """Split on ALL-CAPS headings; numbered questions nest under the heading above them."""
    sections: list[tuple[str, list[str]]] = [(default, [])]
    parent = ""
    for line in lines:
        short = len(line) < 130 and "|" not in line
        if short and QUESTION.match(line):
            sections.append((f"{parent} › {line}" if parent else line, []))
        elif short and HEADING.match(line):
            parent = line.strip(" .:")
            sections.append((parent, []))
        else:
            sections[-1][1].append(line)
    return [(h, body) for h, body in sections if body]


def pack(lines: list[str]) -> list[str]:
    """Join lines into passages; one line of overlap keeps lists attached to their intro."""
    out, cur = [], []
    for line in lines:
        size = sum(len(x) + 1 for x in cur)
        if cur and (size + len(line) > MAX_CHARS or (size > MAX_CHARS * 0.6 and NUMBERED.match(line))):
            out.append("\n".join(cur))
            cur = [cur[-1]] if len(cur[-1]) < 200 and not NUMBERED.match(line) else []
        cur.append(line)
    if cur:
        out.append("\n".join(cur))
    return out


class KB:
    def __init__(self) -> None:
        self.chunks: list[dict] = []

    def add(self, *, kind: str, title: str, url: str, lines: list[str], product: int | None = None,
            section: str = "", keep: re.Pattern | None = None, split: bool = True) -> None:
        for heading, body in split_sections(lines, section) if split else [(section, lines)]:
            for text in pack(body):
                if len(text) < 25 or (keep and not keep.search(text)):
                    continue
                self.chunks.append({
                    "id": f"c{len(self.chunks):04d}", "kind": kind, "product": product,
                    "title": title, "section": heading, "url": url, "text": text,
                })


# --- Sources -----------------------------------------------------------------
def add_product(kb: KB, payload: str, pid: int) -> dict:
    p = next(o for o in objects(payload, r'\{"id":%d,"title":"[^"]*","sub_title"' % pid) if "contract_text" in o)
    name, url = p["title"].strip(), f"{BASE}/products/{pid}"
    coverage = to_lines(p["body"])
    features = [f"{f['title'].strip()}: {plain(f['body'])}" for f in p["features"]]
    risks = [f"{r['title'].strip()}: {plain(r['body'])}" for r in p["risks"]]

    kb.add(kind="product", product=pid, title=name, url=url, section="Хамгаалалтын хүснэгт", lines=coverage)
    kb.add(kind="product", product=pid, title=name, url=url, section="Онцлог, давуу тал",
           lines=[plain(p["sub_title"])] + features)
    kb.add(kind="product", product=pid, title=name, url=url, section="Хамаарах эрсдэл", lines=risks)
    for c in p["conditions"]:
        kb.add(kind="faq", product=pid, title=name, url=url, section=c["title"].strip(), lines=faq_lines(c["body"]))

    pdf = p.get("contract_pdf_url") or url
    kb.add(kind="contract", product=pid, title=f"{name} – гэрээний нөхцөл", url=pdf,
           section="Гэрээ", lines=to_lines(p["contract_text"]))
    # A second contract variant is near-identical; keep only the passages that differ in substance.
    if len(p.get("contract_covid") or "") > 100:
        kb.add(kind="contract", product=pid, title=f"{name} – ковид-19 багтсан гэрээний хувилбар", url=url,
               section="Гэрээ", lines=to_lines(p["contract_covid"]), keep=re.compile("ковид|covid", re.I))
    return {"id": pid, "name": name, "subtitle": plain(p["sub_title"]), "url": url, "contract_pdf": pdf,
            "coverage": coverage, "features": features, "risks": risks}


def add_news(kb: KB, payload: str) -> int:
    seen: set[str] = set()
    for n in objects(payload, r'\{"id":\d+,"category_id"') + objects(payload, r'\{"id":\d+,"title":"[^"]*","sub_title"'):
        title = html.unescape(n.get("title") or "").strip()
        if "reading_time" not in n or not title or title in seen or not n.get("active"):
            continue
        seen.add(title)
        date = str(n.get("created_date") or n.get("created_at") or "")[:10]
        kb.add(kind="news", title=f"{title} ({date})", url=f"{BASE}/news/{n['id']}", section="Мэдээ, блог",
               lines=to_lines(n.get("body") or ""))
    return len(seen)


def decode_emails(page: str) -> str:
    """Undo Cloudflare's e-mail obfuscation so the public contact addresses survive."""
    def decode(m: re.Match) -> str:
        raw = bytes.fromhex(m.group(1))
        return "".join(chr(b ^ raw[0]) for b in raw[1:])
    return re.sub(r'<(?:a|span)\b[^>]*data-cfemail="([0-9a-f]+)"[^>]*>.*?</(?:a|span)>', decode, page, flags=re.S)


def page_lines(page: str) -> list[str]:
    return [x for x in to_lines(decode_emails(page))
            if re.search(r"[А-Яа-яӨөҮү\d@]", x) and "ачаалж байна" not in x.lower()]


def main() -> None:
    paths = [f"/products/{i}" for i in PRODUCT_IDS] + ["/", "/compensation", "/about", "/news"]
    with ThreadPoolExecutor(4) as pool:
        pages = dict(zip(paths, pool.map(fetch, paths)))

    kb = KB()
    products = [add_product(kb, flight_payload(pages[f"/products/{i}"]), i) for i in PRODUCT_IDS]
    # Lines on both pages are site chrome (menu, footer); only the contact details are worth keeping.
    claims, about = page_lines(pages["/compensation"]), page_lines(pages["/about"])
    chrome = set(claims) & set(about)
    contact = [x for x in dict.fromkeys(claims) if x in chrome
               and re.search(r"дүүрэг|өргөн чөлөө|барилга|төв:|Бямба|7575", x)]
    kb.add(kind="company", title="Холбоо барих, цагийн хуваарь", url=BASE, section="Хаяг, утас, ажлын цаг",
           lines=contact, split=False)
    kb.add(kind="claims", title="Нөхөн төлбөр авах заавар", url=f"{BASE}/compensation",
           section="Нөхөн төлбөр", lines=[x for x in dict.fromkeys(claims) if x not in chrome])
    kb.add(kind="company", title="Мандал даатгалын тухай", url=f"{BASE}/about", section="Компанийн тухай",
           lines=[x for x in about if x not in chrome or x == "Нөхөн төлбөр"], split=False)
    news = add_news(kb, flight_payload(pages["/news"]))

    if len(products) != 5 or any(not p["coverage"] for p in products) or len(kb.chunks) < 100:
        raise SystemExit("Сайтын бүтэц өөрчлөгдсөн бололтой: kb.json-ийг дарж бичсэнгүй.")
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps({
        "source": BASE, "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "products": products, "chunks": kb.chunks,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"OK: {len(products)} products, {news} news, {len(kb.chunks)} chunks -> {OUT}")


if __name__ == "__main__":
    main()
