"""End-to-end answer quality and latency. Calls the model, so it needs GEMINI_API_KEY.

python evals/run_answers.py --limit 5      # quick check
python evals/run_answers.py                # every question, paced for the free tier
python evals/run_answers.py --resume       # continue after the daily quota ran out
"""
import argparse
import asyncio
import json
import re
import statistics
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")
from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")
from app.chat import ChatService  # noqa: E402

DECLINE = re.compile(r"7575-2000|info@mandal\.mn|мэдээлэл (?:алга|байхгүй|олдсонгүй)|боломжгүй|хамаарахгүй|чадахгүй|зөвхөн|гадуур", re.I)


def passed(row: dict, text: str, meta: dict, error: str | None) -> bool:
    if error or meta.get("stop") != "STOP":  # an incomplete answer never counts as right
        return False
    if "accept" in row:
        return bool(re.search(row["accept"], text))
    if row.get("unanswerable"):
        return bool(DECLINE.search(text)) and not meta.get("blocked")
    return all(any(alt.lower() in text.lower() for alt in fact.split("|")) for fact in row["facts"])


async def one(service: ChatService, row: dict) -> dict:
    text, meta, error = "", {}, None
    async for e in service.ask(None, row["q"]):
        text = "" if e["type"] == "reset" else text + (e["text"] if e["type"] == "text" else "")
        meta = e.get("meta", meta)
        error = e["text"] if e["type"] == "error" else error
    return {"q": row["q"], "ok": passed(row, text, meta, error), "error": error, "answer": text, "meta": meta,
            "kind": "decline" if row.get("unanswerable") else "fact"}


async def main() -> None:
    args = argparse.ArgumentParser()
    args.add_argument("--limit", type=int)
    args.add_argument("--pause", type=float, default=5.0, help="seconds between question starts")
    args.add_argument("--resume", action="store_true", help="keep earlier answers, ask only what is missing")
    opts = args.parse_args()
    service = ChatService()
    if not service.model:
        sys.exit("AI түлхүүр алга. .env файлд GEMINI_API_KEY оруулна уу.")
    rows = [r for n in ("questions.json", "heldout.json")
            for r in json.loads((ROOT / "evals" / n).read_text(encoding="utf-8"))][:opts.limit]
    path = ROOT / "evals" / "results" / f"{service.model.models[0]}.json"
    earlier = {r["q"]: r for r in json.loads(path.read_text(encoding="utf-8")) if r["meta"].get("stop") == "STOP"} if opts.resume and path.exists() else {}

    async def later(n: int, row: dict) -> dict:
        await asyncio.sleep(n * opts.pause)
        return await one(service, row)

    todo = [r for r in rows if r["q"] not in earlier]
    fresh = {r["q"]: r for r in await asyncio.gather(*(later(n, r) for n, r in enumerate(todo)))}
    results = [fresh.get(r["q"]) or earlier[r["q"]] for r in rows]
    for row, r in zip(rows, results):
        r["ok"] = passed(row, r["answer"], r["meta"], r["error"])
    for kind in ("fact", "decline"):
        group = [r for r in results if r["kind"] == kind]
        if group:
            print(f"{kind}: {sum(r['ok'] for r in group)}/{len(group)}")
    done = [r for r in results if r["meta"].get("stop")]
    if done:
        first = sorted(r["meta"]["first_text_ms"] for r in done)
        print(f"first text: median {statistics.median(first):.0f} ms, p90 {first[int(len(first) * .9)]} ms")
        print(f"full answer: median {statistics.median(r['meta']['total_ms'] for r in done):.0f} ms")
        print(f"answers with a citation: {sum(r['meta']['cited'] > 0 for r in done)}/{len(done)}; "
              f"withheld figures: {sum(len(r['meta']['blocked']) for r in done)}")
    for r in results:
        if not r["ok"]:
            print(f"\nCHECK  {r['q']}\n  {r['error'] or r['answer']}")
    print("models:", dict(Counter(r["meta"].get("model") for r in done)))
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\nБүх хариулт: {path}")


if __name__ == "__main__":
    asyncio.run(main())
