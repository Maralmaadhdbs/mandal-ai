import asyncio
from types import SimpleNamespace as NS

import anthropic
import httpx
import pytest
from fastapi.testclient import TestClient

from app.chat import ChatService
from app.guard import NOTICE, SentenceGate, evidence_numbers, unsupported
from app.retrieval import Index, detect_products, fold
from evals.run_retrieval import evaluate

INDEX = Index()


# --- retrieval ---------------------------------------------------------------
@pytest.mark.parametrize("cyrillic,latin", [
    ("нөхөн", "nuhun"), ("нөхөн", "nohon"), ("төлбөр", "tulbur"), ("даатгал", "daatgal"), ("даатгал", "datgal"),
    ("хүүхэд", "huuhed"), ("хүүхэд", "hvvhed"), ("хүүхэд", "khuukhed"), ("машин", "mashin"), ("шенген", "shengen"),
])
def test_latin_typing_matches_cyrillic(cyrillic, latin):
    assert fold(cyrillic) == fold(latin)


def test_search_quality_does_not_regress():
    result = evaluate(INDEX)
    assert result["hit@7"] >= 0.9, result["misses"]


def test_product_detection():
    assert detect_products("mashinii daatgal") == {1}
    assert 2 in detect_products("Япон явах гэж байна")
    assert detect_products("нөхөн төлбөр") == set()


# --- number guard ------------------------------------------------------------
def test_number_formats_are_equivalent():
    allowed = evidence_numbers("15 сая төгрөг, 45,000₮, $180, 4 – 92 хоног")
    for ok in ("15,000,000₮", "45 мянган төгрөг", "45 000 төгрөг", "180 доллар", "92 хоног"):
        assert unsupported(ok, allowed) == [], ok
    for bad in ("20 сая төгрөг", "46,000₮", "90%", "5 хоног", "$8"):
        assert unsupported(bad, allowed), bad


def test_gate_blocks_only_the_bad_sentence_across_stream_pieces():
    gate = SentenceGate(evidence_numbers("80%"))
    out = "".join(gate.feed(x) for x in ["Мал мөргөвөл 8", "0% олгоно. Хүн мөрг", "өвөл 9", "5% олгоно. Баяр", "лалаа."]) + gate.flush()
    assert "80% олгоно." in out and "95" not in out and NOTICE in out and out.endswith("Баярлалаа.")
    assert gate.blocked == [95]


def test_gate_keeps_text_and_list_numbers_intact():
    text = "Алхам:\n1. Залгана.\n12. Илгээнэ.\n\n3 багцтай. Дуусав"
    gate = SentenceGate(set())
    assert "".join(gate.feed(c) for c in text) + gate.flush() == text


# --- chat flow with a fake model ----------------------------------------------
class FakeStream:
    def __init__(self, events, stop):
        self.events, self.stop = events, stop

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def __aiter__(self):
        for e in self.events:
            yield e

    async def get_final_message(self):
        return NS(stop_reason=self.stop, model="fake", usage=NS(input_tokens=1, cache_read_input_tokens=5, output_tokens=2))


class FakeClient:
    def __init__(self, texts, cite=None, stop="end_turn", error=None):
        self.calls, self.error = [], error
        events = [NS(type="content_block_delta", delta=NS(type="text_delta", text=t)) for t in texts]
        if cite is not None:
            events.append(NS(type="content_block_delta", delta=NS(type="citations_delta", citation=NS(document_index=cite))))
        self.beta = NS(messages=NS(stream=lambda **kw: self._stream(kw, events, stop)))

    def _stream(self, kw, events, stop):
        self.calls.append(kw)
        if self.error:
            raise self.error
        return FakeStream(events, stop)


def ask(service, question, session_id=None):
    async def run():
        return [e async for e in service.ask(session_id, question)]
    return asyncio.run(run())


def text_of(events):
    return "".join(e["text"] for e in events if e["type"] == "text")


def test_answer_streams_with_source_and_blocks_invented_price():
    client = FakeClient(["Гэнэтийн ослын даатгал 45,000₮. ", "Хямдралтай нь 33,000₮. ", "Баярлалаа."], cite=4)
    events = ask(ChatService(INDEX, client), "Гэнэтийн ослын даатгал ямар үнэтэй вэ?")
    assert "45,000₮" in text_of(events) and "33,000" not in text_of(events)
    done = events[-1]
    assert done["meta"]["blocked"] == [33000] and done["sources"][0]["url"].endswith("/products/5")


def test_follow_up_keeps_product_history_and_stable_cached_prefix():
    client = FakeClient(["За."])
    service = ChatService(INDEX, client)
    sid = ask(service, "Машины даатгалд мал мөргөвөл яах вэ?")[0]["session_id"]
    ask(service, "Хөдөө бол?", sid)
    first, second = (c["messages"] for c in client.calls)
    n = len(service.catalog)
    assert first[0]["content"][:n] == second[0]["content"][:n]
    assert [m["role"] for m in second] == ["user", "assistant", "user"]
    assert any("Автомашины" in b.get("title", "") for b in second[-1]["content"])
    assert sum("cache_control" in b for m in second for b in m["content"] if isinstance(b, dict)) == 1


def test_repeated_first_question_is_served_from_cache():
    client = FakeClient(["Сайн байна."])
    service = ChatService(INDEX, client)
    ask(service, "Танай хаяг?")
    assert ask(service, "танай хаяг")[-1]["meta"]["cached"] and len(client.calls) == 1


def test_refusal_and_api_error_give_a_readable_message():
    assert "7575-2000" in text_of(ask(ChatService(INDEX, FakeClient([], stop="refusal")), "x?"))
    err = anthropic.RateLimitError("slow", response=httpx.Response(429, request=httpx.Request("POST", "http://x")), body=None)
    service = ChatService(INDEX, FakeClient([], error=err))
    events = ask(service, "Сайн уу")
    assert events[-1]["type"] == "error" and not service.sessions[events[0]["session_id"]].turns


# --- http --------------------------------------------------------------------
def test_http_works_without_credentials(monkeypatch):
    monkeypatch.setattr(ChatService, "_make_client", staticmethod(lambda: None))
    from app.main import app
    with TestClient(app) as http:
        assert http.get("/api/health").json()["mode"] == "extract"
        assert "Мандал" in http.get("/").text
        body = http.post("/api/chat", json={"message": "Мөндөрт машин цохиулбал?"}).text
        assert "Мөндөр" in body and '"done"' in body
        assert http.post("/api/chat", json={"message": "   "}).status_code == 422
        assert http.post("/api/chat", json={"message": "a" * 2001}).status_code == 422
