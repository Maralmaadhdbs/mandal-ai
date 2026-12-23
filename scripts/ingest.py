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
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

BASE = "https://www.mandal.mn"
OUT = Path(__file__).resolve().parent.parent / "data" / "kb.json"
# Terms that only the contract PDFs give. Their fonts cannot be read as text, so they were copied by hand.
# The model always sees them (chat.py, _build_catalog), so they are not search passages as well.
PDF_FACTS = json.loads((Path(__file__).parent / "pdf_facts.json").read_text(encoding="utf-8"))
# Мандал Хуримтлал is a fund of a sister company with its own site, but customers ask Mandal about it.
SAVINGS = "https://www.mandalasset.mn"
SAVINGS_ID = 201  # as in app/retrieval.py: these passages are used only when the question is about savings
SAVINGS_GUIDES = ["create", "link-card", "card", "cancel"]
PRODUCT_IDS = range(1, 6)
BUSINESS_IDS = range(1, 9)  # /company-products/N, stored as product 100 + N
MAX_CHARS = 1100
BLOCK_TAGS = {"p", "div", "li", "br", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "section", "button", "summary"}


def fetch(path: str) -> str:
    req = urllib.request.Request(path if path.startswith("http") else BASE + path, headers={"User-Agent": "Mozilla/5.0 (compatible; kb-ingest)"})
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
        elif tag == "img" and self.row is not None:
            icon = dict(attrs).get("src") or ""
            self.buf += " ✓ хамаарна " if "check" in icon else " ✗ хамаарахгүй " if "close" in icon else ""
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


def self_contained(table: list[str]) -> list[str]:
    """Repeats in each row what only a heading above it said, so a figure cannot be read against the wrong heading.

    `1 | Улаанбаатар` / `1.6 | Мөргөх | 100%` becomes `1.6 | Улаанбаатар: Мөргөх | 100%`; wide tables get column names."""
    out, group, header = [], "", table[0].split(" | ") if table else []
    for line in table:
        cells = line.split(" | ")
        if re.fullmatch(r"\d", cells[0]) and len(cells) == 2:
            group = re.sub(r"\s*/([^/]*)/", r", \1", cells[1])
        elif re.fullmatch(r"\d", cells[0]):
            group = ""
        elif group and re.fullmatch(r"\d\.\d+", cells[0]) and len(cells) == 3:
            cells[1] = f"{group}: {cells[1]}"
        elif len(cells) == len(header) > 4 and line != table[0]:
            cells[1:] = [f"{name}: {value}" for name, value in zip(header[1:], cells[1:])]
        out.append(" | ".join(cells))
    return out


def spread_reduction(markup: str) -> str:
    """"In these cases we pay up to 50%:" is said once above a list. Without it a single case reads like an exclusion."""
    def spread(m: re.Match) -> str:
        label = f"Хохирлын {m.group(2)} дүнгээс хариуцах хэсгийг хасаж нөхөн төлбөр ОЛГОНО: "
        return m.group(1) + re.sub(r"<li\b[^>]*>(?:<p\b[^>]*>)?", lambda li: li.group() + label, m.group(3))
    return re.sub(r"((\d+% хүртэл) дүнгээс хариуцах хэсгийг хассан[^<]*Үүнд:\s*</p>\s*)(<ul\b.*?</ul>)", spread, markup, flags=re.S)


def delay_totals(lines: list[str]) -> list[str]:
    """Adds up "over 6 hours 45, over 12 hours another 45..." on each line, so that the model never has to."""
    out, total = [], 0
    for line in lines:
        m = re.search(r"(\d+) цагаас илүү хугацаагаар нислэг хойшлогдсон тохиолдолд (нэмэлт )?(\d+) ам\.доллар", line)
        if m:
            total = int(m.group(3)) + (total if m.group(2) else 0)
            line += f" ({m.group(1)} цагаас илүү бол нийт {total} ам.доллар хүртэл)"
        out.append(line)
    return out


def benefit_limits(contract: list[str]) -> list[str]:
    """Per-case limit and own share of each benefit, which the coverage table on the product page leaves out."""
    out, name = [], ""
    for line in contract:
        if re.match(r"\d\.\d+\.\s", line):
            name = line[:120]
        elif name and re.match(r"(Нэг удаагийн.*тохиолдол|Даатгуулагчийн хариуцах хэсэг).*\d", line) and len(line) < 160:
            out.append(f"{name} – {line}")
    return list(dict.fromkeys(out))


def with_limits(coverage: list[str], limits: list[str]) -> list[str]:
    """Writes a per-case limit next to the total it restricts: "$50,000" alone reads as if one illness could get it all."""
    out = []
    for row in coverage:
        name = re.sub(r"^\d+\.\s*", "", row.split(" | ")[0]).lower()
        key = " ".join(name.split()[:2])
        notes = [x.split(" – ")[-1].rstrip(". ") for x in limits if key and key in x.lower()] if " | " in row else []
        out.append(f"{row} ({'; '.join(notes)})" if notes else row)
    return out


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
    coverage = self_contained(to_lines(p["body"]))
    contract = delay_totals(to_lines(spread_reduction(p["contract_text"])))
    limits = benefit_limits(contract)
    coverage = with_limits(coverage, limits)
    pdf = p.get("contract_pdf_url") or url
    facts = PDF_FACTS.get(str(pid))
    if facts:
        if not pdf.endswith(facts["pdf"]):
            raise SystemExit(f"{name}: гэрээний PDF солигдсон байна ({pdf}). scripts/pdf_facts.json-ийг шинэчилнэ үү. kb.json хэвээр үлдлээ.")
        if replaced := facts.get("replaces"):  # one total for several benefits, which the PDF gives one by one
            coverage = [f"{x.split(' | ')[0]} | дүн нь тус бүр өөр, гэрээний PDF-ийн хүснэгтэд бий" if replaced in x else x for x in coverage]
    features = [f"{f['title'].strip()}: {plain(f['body'])}" for f in p["features"]]
    risks = [f"{r['title'].strip()}: {plain(r['body'])}" for r in p["risks"]]

    kb.add(kind="product", product=pid, title=name, url=url, section="Хамгаалалтын хүснэгт", lines=coverage)
    kb.add(kind="product", product=pid, title=name, url=url, section="Онцлог, давуу тал",
           lines=[plain(p["sub_title"])] + features)
    kb.add(kind="product", product=pid, title=name, url=url, section="Хамаарах эрсдэл", lines=risks)
    for c in p["conditions"]:
        kb.add(kind="faq", product=pid, title=name, url=url, section=c["title"].strip(), lines=faq_lines(c["body"]))

    kb.add(kind="contract", product=pid, title=f"{name} – гэрээний нөхцөл", url=pdf,
           section="Гэрээ", lines=contract)
    # A second contract variant is near-identical; keep only the passages that differ in substance.
    if len(p.get("contract_covid") or "") > 100:
        kb.add(kind="contract", product=pid, title=f"{name} – ковид-19 багтсан гэрээний хувилбар", url=url,
               section="Гэрээ", lines=to_lines(p["contract_covid"]), keep=re.compile("ковид|covid", re.I))
    return {"id": pid, "name": name, "subtitle": plain(p["sub_title"]), "url": url, "contract_pdf": pdf,
            "coverage": coverage, "limits": limits, "features": features, "risks": risks,
            "pdf_facts": facts["lines"] if facts else []}


def add_business(kb: KB, pages: list[str]) -> list[dict]:
    """Products for companies: a name, one sentence and a table each."""
    lines, out = [page_lines(p) for p in pages], []
    chrome = set(lines[0]).intersection(*lines[1:])
    for n, page in zip(BUSINESS_IDS, lines):
        name, subtitle, *table = [x for x in page if x not in chrome or " | " in x]
        # The heading of the table is the same on most pages; keep everything from the first row on.
        table = self_contained([x for x in table if " | " in x])
        url = f"{BASE}/company-products/{n}"
        kb.add(kind="product", product=100 + n, title=f"{name} (байгууллагад)", url=url, section="Даатгалын хамгаалалт",
               lines=[subtitle, *table], split=False)
        out.append({"id": 100 + n, "name": name, "subtitle": subtitle, "url": url})
    return out


def claim_steps(script: str) -> list[dict]:
    """The claims page keeps its steps in a script, as a JavaScript literal: `[{id:"car",title:"...",sections:[...`."""
    start = script.index('[{id:"car"')
    literal = re.sub(r"'((?:[^'\\]|\\.)*)'", lambda m: json.dumps(m.group(1), ensure_ascii=False), script[start:]) \
        if "'" in script[start:] else script[start:]
    # Quote the property names, leaving everything inside strings alone.
    parts = re.split(r'("(?:[^"\\]|\\.)*")', literal)
    parts[::2] = [re.sub(r"([{,])(\w+):", r'\1"\2":', p) for p in parts[::2]]
    return json.JSONDecoder().raw_decode("".join(parts))[0]


def block_lines(blocks: list[dict]) -> list[str]:
    out = []
    for b in blocks:
        if b["kind"] == "group":
            out += [b["title"], *block_lines(b["blocks"])]
        elif b["kind"] == "list":
            out += ["- " + (x if isinstance(x, str) else " ".join([x["text"], x.get("downloadHref", "")]).strip()) for x in b["items"]]
        else:
            out.append(b["text"])
    return out


def add_claim_steps(kb: KB, page: str) -> int:
    for src in dict.fromkeys(re.findall(r'/_next/static/chunks/[^"\\?]+\.js', page)):
        script = fetch(src)
        if '[{id:"car"' in script and "sections:[" in script:
            break
    else:
        raise SystemExit("Нөхөн төлбөрийн алхмууд олдсонгүй: сайтын бүтэц өөрчлөгдсөн бололтой.")
    steps, product = claim_steps(script), {"car": 1, "travel": 2, "health": 103}
    for s in steps:
        title = s["title"].capitalize() if s["title"].isupper() else s["title"]
        for part in s["sections"]:
            kb.add(kind="claims", product=product.get(s["id"]), title=f"Нөхөн төлбөр авах алхам: {title}", url=f"{BASE}/compensation",
                   section=part["title"], lines=block_lines(part["blocks"]), split=False)
    return len(steps)


def article(news_id: int) -> str:
    """The text of one news item: the last piece of raw HTML on its page (the earlier ones are site styles and metadata)."""
    payload = flight_payload(fetch(f"/news/{news_id}"))
    found = re.findall(r'"__html":("(?:[^"\\]|\\.)*")', payload)
    text = resolve(json.loads(found[-1]), flight_rows(payload)) if found else ""
    return text if text.lstrip().startswith("<") else ""


def add_news(kb: KB, payload: str) -> int:
    seen: set[str] = set()
    items = objects(payload, r'\{"id":\d+,"category_id"') + objects(payload, r'\{"id":\d+,"title":"[^"]*","sub_title"')
    def day(n: dict) -> str:
        return str(n.get("created_date") or n.get("created_at") or "")[:10]
    # Dozens of older articles carry the day they were copied to the new site, which says nothing about their age.
    per_day = Counter(day(n) for n in {n["id"]: n for n in items}.values())
    chosen = []
    for n in items:
        title = html.unescape(n.get("title") or "").strip()
        if "reading_time" in n and title and title not in seen and n.get("active"):
            seen.add(title)
            chosen.append((title, n))
    with ThreadPoolExecutor(4) as pool:  # since 2026-12-23 the list no longer carries the texts
        bodies = list(pool.map(lambda item: item[1].get("body") or article(item[1]["id"]), chosen))
    for (title, n), body in zip(chosen, bodies):
        date = day(n) if per_day[day(n)] <= 5 else "хуучин мэдээ, огноо нь тодорхойгүй"
        kb.add(kind="news", title=f"{title} ({date})", url=f"{BASE}/news/{n['id']}", section="Мэдээ, блог",
               lines=to_lines(body))
    return sum(1 for body in bodies if body)


def decode_emails(page: str) -> str:
    """Undo Cloudflare's e-mail obfuscation so the public contact addresses survive."""
    def decode(m: re.Match) -> str:
        raw = bytes.fromhex(m.group(1))
        return "".join(chr(b ^ raw[0]) for b in raw[1:])
    return re.sub(r'<(?:a|span)\b[^>]*data-cfemail="([0-9a-f]+)"[^>]*>.*?</(?:a|span)>', decode, page, flags=re.S)


def page_lines(page: str) -> list[str]:
    return [x for x in to_lines(decode_emails(page))
            if re.search(r"[А-Яа-яӨөҮү\d@]", x) and "ачаалж байна" not in x.lower()]


def add_savings(kb: KB, pages: dict[str, str]) -> int:
    def body(path: str, start: str) -> list[str]:
        """Lines from the last heading that is exactly `start` to the footer."""
        lines = to_lines(pages[SAVINGS + path])
        lines = lines[:len(lines) - lines[::-1].index("Бидний тухай") - 1]
        return lines[len(lines) - lines[::-1].index(start):]

    def add(path: str, section: str, lines: list[str], kind: str = "product") -> None:
        kb.add(kind=kind, title="Мандал Хуримтлал", url=SAVINGS + path, section=section, lines=lines, product=SAVINGS_ID, split=False)

    before, footer = len(kb.chunks), to_lines(pages[f"{SAVINGS}/msf"])
    contact = [x for x in footer if x.startswith("7575-") or x.startswith("support@") or "тоот" in x]
    app = [x for x in body("/msf", "Үрдэг биш Хуримтлуулдаг апп") if len(x) > 25]
    app = app[:next(i for i, x in enumerate(app) if x.startswith("Ажилтан"))]
    add("/msf", "Хуримтлалын апп", ["[Мандал Санхүүгийн Нэгдлийн Мандал Ассет Менежмент ХХК-ийн хөрөнгө оруулалтын сан, даатгал биш.]", *app,
                                    "Мандал Ассет Менежмент ХХК-тай холбогдох: " + ", ".join(contact)])
    # The worked example is left out: its monthly payments do not add up to the totals the page shows.
    pension = [x for x in body("/msf/pension", "Ажилтны тэтгэврийн сан") if x.startswith(("Ажилтан", "Тухайн", "Санхүүгийн зохицуулах"))]
    add("/msf/pension", "Ажилтны тэтгэврийн сан", pension)
    for name in SAVINGS_GUIDES:
        page = f"/guide/msf/{name}"
        title = to_lines(pages[SAVINGS + page])[0].split(" · ")[0]
        add(page, title, body(page, title))
    question, answer = "", []
    for line in [*body("/guide/faq", "Түгээмэл асуулт хариулт"), "?"]:
        if line.endswith("?"):
            if question:
                add("/guide/faq", question, answer, "faq")
            question, answer = line, []
        else:
            answer.append(line)
    return len(kb.chunks) - before


def main() -> None:
    paths = [f"/products/{i}" for i in PRODUCT_IDS] + [f"/company-products/{i}" for i in BUSINESS_IDS] \
        + ["/compensation", "/about", "/news"] \
        + [SAVINGS + p for p in ("/msf", "/msf/pension", "/guide/faq", *(f"/guide/msf/{g}" for g in SAVINGS_GUIDES))]
    with ThreadPoolExecutor(4) as pool:
        pages = dict(zip(paths, pool.map(fetch, paths)))

    kb = KB()
    products = [add_product(kb, flight_payload(pages[f"/products/{i}"]), i) for i in PRODUCT_IDS]
    business = add_business(kb, [pages[f"/company-products/{i}"] for i in BUSINESS_IDS])
    # Lines on both pages are site chrome (menu, footer); only the contact details are worth keeping.
    claims, about = page_lines(pages["/compensation"]), page_lines(pages["/about"])
    chrome = set(claims) & set(about)
    contact = [x for x in dict.fromkeys(claims) if x in chrome
               and re.search(r"дүүрэг|өргөн чөлөө|барилга|төв:|Бямба|7575", x)]
    kb.add(kind="company", title="Холбоо барих, цагийн хуваарь", url=BASE, section="Хаяг, утас, ажлын цаг",
           lines=contact, split=False)
    overview = [x for x in dict.fromkeys(claims) if x not in chrome and len(x) > 2]
    overview = overview[:next(i for i, x in enumerate(overview) if x.isupper())]  # the guides follow, see add_claim_steps
    kb.add(kind="claims", title="Нөхөн төлбөр авах заавар", url=f"{BASE}/compensation",
           section="Нөхөн төлбөр", lines=overview)
    steps = add_claim_steps(kb, pages["/compensation"])
    kb.add(kind="company", title="Мандал даатгалын тухай", url=f"{BASE}/about", section="Компанийн тухай",
           lines=[x for x in about if x not in chrome or x == "Нөхөн төлбөр"], split=False)
    news = add_news(kb, flight_payload(pages["/news"]))
    savings = add_savings(kb, pages)

    if len(products) != 5 or any(not p["coverage"] for p in products) or len(business) != 8 or steps < 6 or savings < 12 or news < 30 or len(kb.chunks) < 300:
        raise SystemExit("Сайтын бүтэц өөрчлөгдсөн бололтой: kb.json-ийг дарж бичсэнгүй.")
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps({
        "source": BASE, "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "products": products, "business": business, "chunks": kb.chunks,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"OK: {len(products)} + {len(business)} products, {steps} claim guides, {news} news, {savings} savings passages, {len(kb.chunks)} chunks -> {OUT}")


if __name__ == "__main__":
    main()
