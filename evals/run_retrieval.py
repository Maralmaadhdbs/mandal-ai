"""Search quality and speed. Needs no API key.  python evals/run_retrieval.py"""
import json
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")
from app.chat import K, ChatService, plan_search  # noqa: E402
from app.retrieval import Index  # noqa: E402


def evaluate(index: Index, name: str = "questions.json") -> dict:
    rows = [r for r in json.loads((Path(__file__).parent / name).read_text(encoding="utf-8")) if not r.get("unanswerable")]
    catalog = "\n".join(d["source"]["data"] for d in ChatService(index, client=object()).catalog)
    ranks, times, misses, in_context = [], [], [], 0
    for r in rows:
        start = time.perf_counter()
        products = plan_search(r["q"], set())[0]
        hits = index.search(r["q"], products=products, k=K)
        times.append((time.perf_counter() - start) * 1000)
        seen = catalog + "\n".join(c.text for c in index.gather(r["q"], products=products, k=K))
        in_context += any(e in seen for e in r["evidence"])
        rank = next((i for i, c in enumerate(hits, 1) if any(e in c.text for e in r["evidence"])), 0)
        ranks.append(rank)
        if not rank:
            misses.append((r["q"], [f"{c.title} / {c.section}" for c in hits[:4]]))
    n = len(rows)
    return {"n": n, "hit@1": sum(r == 1 for r in ranks) / n, "hit@3": sum(0 < r <= 3 for r in ranks) / n,
            f"hit@{K}": sum(r > 0 for r in ranks) / n, "evidence_in_prompt": in_context / n, "median_ms": statistics.median(times), "misses": misses}


if __name__ == "__main__":
    index = Index()
    for name in ("questions.json", "heldout.json"):
        print(f"\n{name}")
        for key, value in evaluate(index, name).items():
            print(f"  {key}: {value:.2f}" if isinstance(value, float) else f"  {key}: {value}")
