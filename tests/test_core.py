import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.accounts import AccountError, Accounts
from app.chat import ChatService
from app.gemini import Gemini
from app.guard import NOTICE, SentenceGate, customer_numbers, digits, evidence_numbers, unsupported
from app.reader import aloud
from app.retrieval import Index, detect_products, fold
from evals.run_retrieval import evaluate

INDEX = Index()
ROOT = Path(__file__).resolve().parent.parent


# --- retrieval ---------------------------------------------------------------
@pytest.mark.parametrize("cyrillic,latin", [
    ("нөхөн", "nuhun"), ("нөхөн", "nohon"), ("төлбөр", "tulbur"), ("даатгал", "daatgal"), ("даатгал", "datgal"),
    ("хүүхэд", "huuhed"), ("хүүхэд", "hvvhed"), ("хүүхэд", "khuukhed"), ("машин", "mashin"), ("шенген", "shengen"),
])
def test_latin_typing_matches_cyrillic(cyrillic, latin):
    assert fold(cyrillic) == fold(latin)


def test_search_quality_does_not_regress():
    result = evaluate(INDEX)
    assert result["hit@9"] >= 0.9, result["misses"]


def test_savings_fund_is_found_only_when_asked_about():
    found = INDEX.gather("Мандал Хуримтлал гэж юу вэ", products=detect_products("Мандал Хуримтлал гэж юу вэ"))
    assert found[0].product == 201 and any("7575-9911" in c.text for c in found)
    asked = "hurimtlalaa yaj tsutslah ve"
    assert any("5–10 хоногийн" in c.text for c in INDEX.gather(asked, products=detect_products(asked)))
    for question in ("Даатгалаа яаж цуцлах вэ", "Компани хэзээ байгуулагдсан бэ", "Аппликейшн байгаа юу"):
        assert all(c.product != 201 for c in INDEX.gather(question, products=detect_products(question)))


def test_product_detection():
    assert detect_products("mashinii daatgal") == {1}
    assert 2 in detect_products("Япон явах гэж байна")
    assert detect_products("нөхөн төлбөр") == set()
    for p in INDEX.products + INDEX.business:
        assert p["id"] in detect_products(p["name"]), p["name"]


def test_tables_keep_place_package_and_missing_cover():
    text = "\n".join(c.text for c in INDEX.chunks)
    assert "Улаанбаатар хот: Биет зүйл мөргөх, шүргэх | 100%" in text
    assert "АЗИ: ✗ хамаарахгүй | ОЛОН УЛС: ✓ хамаарна" in text
    assert any("10,000" in x for x in INDEX.products[1]["limits"])
    assert "healthclaim@mandal.mn" in text and "ОСНААК" in text


def test_child_benefits_come_from_the_contract_pdf():
    # The product page shows one total for three benefits; only the PDF gives each amount.
    service = service_with(FakeGemini())
    sheet = next(t for t, s in zip(service.catalog, service.catalog_sources) if s["url"].endswith("fd0f7003-ecef-4272-8c41-7a6f0edfb8c9.pdf"))
    broken = next(x for x in sheet.split("\n") if "хугарсан" in x)
    assert "5 сая: 250,000₮" in broken and "5,000,000" not in broken
    assert "Даатгалын хураамж | 3 сая: 100,000₮" in sheet
    assert not any("бэртэх" in line and "5,000,000" in line for p in INDEX.products for line in p["coverage"])
    assert not any("бэртэх" in line and "5,000,000" in line for c in INDEX.chunks for line in c.text.split("\n"))


def test_reduced_payment_is_stated_on_every_case():
    line = next(x for c in INDEX.chunks for x in c.text.split("\n") if "камерын бичлэг байхгүй" in x)
    assert "50% хүртэл" in line and "ОЛГОНО" in line


def test_flight_delay_totals_are_in_the_evidence():
    terms = "\n".join(x for c in INDEX.chunks for x in c.text.split("\n") if "цагаас илүү хугацаагаар нислэг" in x)
    for hours, total in ((6, 45), (12, 90), (18, 135), (24, 180)):
        assert f"{hours} цагаас илүү бол нийт {total} ам.доллар хүртэл" in terms
    assert unsupported("Нийт 90 ам.доллар хүртэл.", evidence_numbers(terms)) == []


def test_claim_guide_of_another_product_is_left_out():
    question = "Солонгост хэвтэн эмчлүүлбэл нэг удаад дээд тал нь хэдийг төлөх вэ, би өөрөө хэдийг гаргах вэ?"
    for products in ({2}, {1}):
        assert not any(c.kind == "claims" and c.product == 103 for c in INDEX.gather(question, products=products, k=9))
    staff = "Ажилтны эрүүл мэндийн даатгалтай, хэвтэн эмчлүүлэхийн өмнө яах вэ?"
    assert any("24 - 48" in c.text for c in INDEX.gather(staff, products=detect_products(staff), k=9))
    # "Хөдөө бол?" names domestic travel, but after a car question the car guide must stay available.
    assert any(c.kind == "claims" and c.product == 1 for c in INDEX.gather(
        "Хөдөө осол гарвал зураг авах уу?", context="Машинаа мөргүүлчихлээ, яах вэ?", products={3}, related={1}, k=9))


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


def test_source_markers_are_collected_and_hidden():
    gate = SentenceGate(evidence_numbers("80%"))
    pieces = ["Мал мөргөвөл 80% [", "3]. Хүнд ч мөн 80%. [4][5", "] Утас бий [2, 6].\nДуусав 95% [9]."]
    out = "".join(gate.feed(p) for p in pieces) + gate.flush()
    assert "[" not in out and "80%. Хүнд ч мөн 80%. Утас бий.\n" in out
    assert gate.cited == [3, 4, 5, 2, 6]  # the withheld sentence does not count as sourced


@pytest.mark.parametrize("words, figure", [
    ("найман арван хувь", "80 хувь"), ("наян хувь", "80 хувь"), ("хорин хувийг", "20 хувийг"), ("зуун хувь", "100 хувь"),
    ("арван таван сая төгрөг", "15 сая төгрөг"), ("гурван зуун мянган төгрөг", "300,000 төгрөг"),
    ("зуун наян ам.доллар", "180 ам.доллар"), ("ерэн хоёр хоног", "92 хоног"), ("нэг удаагийн", "нэг удаагийн"),
    ("15 сая", "15 сая"), ("500 мянган", "500 мянган"), ("ер нь", "ер нь"), ("ная далан", "ная далан"), ("хоёр хорин", "хоёр хорин"),
    ("нэг зуу дугаарт залгаарай", "нэг зуу дугаарт залгаарай"),
])
def test_spelled_out_figures_become_digits(words, figure):
    assert digits(words) == figure


def test_spoken_figure_in_words_is_checked_not_refused():
    gate = SentenceGate(evidence_numbers("80%, 20%"), spelled=False)
    assert gate.feed("Найман арван хувь олгоно [1]. ") + gate.flush() == "80 хувь олгоно. "
    gate = SentenceGate(evidence_numbers("80%, 20%"), spelled=False)
    assert NOTICE in gate.feed("Ерэн хувь олгоно [1]. ") + gate.flush() and gate.blocked == [90]


def test_spoken_answers_may_not_spell_out_figures():
    text = "Цагдаагийн нэг зуу дугаарт залга. Нийт 5 сая төгрөг. Ерөнхийдөө 2 багц бий."
    allowed = evidence_numbers("5 сая төгрөг, 2 багц")
    strict, normal = SentenceGate(allowed, spelled=False), SentenceGate(allowed)
    out = strict.feed(text) + strict.flush()
    assert "зуу" not in out and "5 сая" in out and "2 багц" in out and strict.blocked == ["зуу"]
    assert "нэг зуу" in normal.feed(text) + normal.flush()


@pytest.mark.parametrize("sentence", [
    "5 ажлын өдөр", "5-10 хоног", "5 days", "5 working days", "5 percent", "7 million tugriks", "USD 7", "7 USD",
    "102% олгоно", "15% олгоно", "Ерэн таван хувийг олгоно",
])
def test_unsupported_figures_do_not_slip_through(sentence):
    gate = SentenceGate(evidence_numbers("80%, 15 сая төгрөг, 10 хоног, цагдаа 102"))
    assert gate.feed(sentence) + gate.flush() == NOTICE + " "


def test_every_source_passage_passes_its_own_check():
    for c in INDEX.chunks:
        assert unsupported(digits(c.text), evidence_numbers(c.text)) == [], c.title


def test_percentage_from_the_customer_may_be_denied_but_not_confirmed():
    allowed = evidence_numbers("80%") | customer_numbers("95% олгодог гэсэн үнэн үү?")
    assert unsupported("Тийм ээ, 95% олгоно.", allowed) == [95]
    assert unsupported("Үгүй, 95% биш, 80% олгодог.", allowed) == []


# --- chat flow against a fake Gemini server ------------------------------------
class FakeGemini:
    """Speaks the real wire format, so request building and stream parsing are both exercised."""

    def __init__(self, texts=(), stop="STOP", status=None):
        self.texts, self.stop, self.status, self.calls = texts, stop, status or {}, []

    def __call__(self, request):
        model = request.url.path.split("/")[-1].split(":")[0]
        self.calls.append((model, json.loads(request.content)))
        if model in self.status:
            return httpx.Response(self.status[model], json={"error": {"message": "x"}})
        chunks = [{"candidates": [{"content": {"role": "model", "parts": [{"text": t}]}}]} for t in self.texts]
        chunks.append({"candidates": [{"finishReason": self.stop}], "usageMetadata": {"promptTokenCount": 9}})
        return httpx.Response(200, text="".join(f"data: {json.dumps(c)}\r\n\r\n" for c in chunks))


def service_with(fake):
    return ChatService(INDEX, Gemini("k", ["one", "two"], transport=httpx.MockTransport(fake)))


def ask(service, question, session_id=None, voice=False):
    async def run():
        return [e async for e in service.ask(session_id, question, voice)]
    return asyncio.run(run())


def text_of(events):
    return "".join(e["text"] for e in events if e["type"] == "text")


def test_answer_streams_with_source_and_blocks_invented_price():
    fake = FakeGemini(["Гэнэтийн ослын даатгал 45,000₮ [5]. ", "Хямдралтай нь 33,000₮ [5]. ", "Баярлалаа."])
    events = ask(service_with(fake), "Гэнэтийн ослын даатгал ямар үнэтэй вэ?")
    assert "45,000₮." in text_of(events) and "33,000" not in text_of(events)
    done = events[-1]
    assert done["meta"]["blocked"] == [33000] and [s["url"][-11:] for s in done["sources"]] == ["/products/5"]


def test_cited_contract_clause_is_sent_with_its_link():
    service = service_with(FakeGemini())
    question = "Зогсоолд машин шүргүүлсэн, камерын бичлэг байхгүй бол төлөх үү?"
    chunks = service.index.gather(question, products={1}, k=9)
    n = len(service.catalog) + 1 + next(i for i, c in enumerate(chunks) if "камерын бичлэг байхгүй" in c.text)
    service = service_with(FakeGemini([f"Тийм, 50% хүртэл [{n}]."]))
    source = ask(service, question)[-1]["sources"][0]
    assert "камерын бичлэг байхгүй" in source["passages"][0] and source["url"].endswith(".pdf")
    assert "[Хохирлын 50% хүртэл" in source["passages"][0]  # our own addition is not passed off as contract text
    assert "Mark every fact" in json.dumps(service.model and service.build_contents(service.session(None)[1], question, chunks))


def test_follow_up_keeps_product_history_and_stable_prefix():
    fake = FakeGemini(["За."])
    service = service_with(fake)
    sid = ask(service, "Машины даатгалд мал мөргөвөл яах вэ?")[0]["session_id"]
    ask(service, "Хөдөө бол?", sid)
    first, second = (body for _, body in fake.calls)
    assert first["systemInstruction"] == second["systemInstruction"]
    assert [c["role"] for c in second["contents"]] == ["user", "model", "user"]
    assert "Автомашины" in second["contents"][-1]["parts"][0]["text"]


def test_repeated_first_question_is_served_from_cache():
    fake = FakeGemini(["Сайн байна."])
    service = service_with(fake)
    ask(service, "Танай хаяг?")
    assert ask(service, "танай хаяг")[-1]["meta"]["cached"] and len(fake.calls) == 1


def test_next_model_answers_when_quota_is_used_up():
    fake = FakeGemini(["За."], status={"one": 429})
    assert ask(service_with(fake), "Сайн уу")[-1]["meta"]["model"] == "two"


@pytest.mark.parametrize("status,expected,calls", [(429, "хязгаар", 2), (503, "саатал", 2), (403, "түлхүүр", 1), (400, "саатал", 1)])
def test_errors_are_readable_and_do_not_enter_history(status, expected, calls):
    fake = FakeGemini(status={"one": status, "two": status})
    service = service_with(fake)
    events = ask(service, "Сайн уу")
    assert events[-1]["type"] == "error" and expected in events[-1]["text"] and len(fake.calls) == calls
    assert not service.sessions[events[0]["session_id"]].turns


def test_older_voices_read_aloud_when_the_first_two_are_out_of_quota():
    """Each voice model allows only 10 free requests a day; the older ones reject a speaking style."""
    calls = []

    def google(request):
        body = json.loads(request.content)
        styled = "annotations" in body["input"][0]["content"][0]
        calls.append((body["model"], styled))
        if "3.8" in body["model"]:
            return httpx.Response(429, json={})
        if styled:
            return httpx.Response(400, json={})
        sound = {"delta": {"type": "audio", "data": "AAEC"}}
        return httpx.Response(200, text=f"data: {json.dumps(sound)}\n\n")

    async def run():
        return b"".join([part async for part in Gemini("k", ["one"], transport=httpx.MockTransport(google)).speak("Сайн.")])
    assert asyncio.run(run()) == b"\x00\x01\x02"
    assert calls == [("gemini-3.8-flash-tts", True), ("gemini-3.8-flash-lite-tts", True), ("gemini-3.1-flash-tts-preview", False)]


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")
def test_customer_can_cut_in_but_the_speaker_cannot():
    """While an answer is read aloud, its own echo must not count as the customer talking."""
    script = """
      const { Interruption } = require("./app/static/ear.js");
      const run = voice => { const cut = Interruption(0.1); for (let t = 0; t < 20000; t += 40) {
        const out = t < 800 ? 0.05 : 0.05 + 0.1 * Math.abs(Math.sin(t / 700));
        if (cut.hear(out * 0.4 + (t > 9000 ? voice : 0), out, t)) return t; } return 0; };
      console.log(JSON.stringify([run(0), run(0.02), run(0.25)]));"""
    done = subprocess.run(["node", "-e", script], capture_output=True, text=True, cwd=ROOT, check=True, timeout=30)
    echo, behind, customer = json.loads(done.stdout)
    assert echo == 0 and behind == 0 and 9000 < customer < 9800


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")
def test_people_behind_the_customer_do_not_keep_the_microphone_open():
    """Three seconds of the customer, then only quieter voices; the wait must end and those voices be turned down."""
    script = """
      const { Ear, onlySpeaker } = require("./app/static/ear.js"), ear = Ear(0);
      let t = 0;
      for (; t < 30000 && !(ear.spoken > 250 && t - ear.last > 1400);) { t += 40; ear.hear(t < 1000 ? 0.002 : t < 4000 ? (t % 400 < 80 ? 0.04 : 0.1) : 0.02, t); }
      const x = Float32Array.from({ length: 80000 }, (_, i) => (i < 48000 ? 0.1 : 0.02) * Math.sin(i / 5)), y = onlySpeaker(x, 16000);
      console.log(JSON.stringify([t, Math.max(...y.slice(0, 48000)) > 0.09, Math.max(...y.slice(60000)) < 0.002]));"""
    done = subprocess.run(["node", "-e", script], capture_output=True, text=True, cwd=ROOT, check=True, timeout=30)
    ended, kept, hushed = json.loads(done.stdout)
    assert 5000 < ended < 5700 and kept and hushed


@pytest.mark.parametrize("marks", ["[3][8]", "[3], [8]", "[3, 8]", "[3] , [8]"])
def test_several_source_marks_leave_no_comma_behind(marks):
    gate = SentenceGate(set())
    assert gate.feed(f"Осолд хамаарна {marks}. Утас, хаяг бий.") + gate.flush() == "Осолд хамаарна. Утас, хаяг бий."
    assert gate.cited == [3, 8]


def test_slow_model_is_replaced_before_any_text():
    fake = FakeGemini(["За."])

    async def handler(request):
        if "/one:" in request.url.path:
            await asyncio.sleep(5)
        return fake(request)
    service = ChatService(INDEX, Gemini("k", ["one", "two"], transport=httpx.MockTransport(handler), slow_start=0.05))
    events = ask(service, "Сайн уу")
    assert text_of(events) == "За." and events[-1]["meta"]["model"] == "two"


def test_slow_first_model_gets_a_second_chance_when_the_others_fail():
    calls = []

    async def answer(request):
        calls.append(request.url.path)
        if len(calls) == 1:
            await asyncio.sleep(1)
        if len(calls) == 2:
            return httpx.Response(503, text="overloaded")
        data = {"candidates": [{"content": {"parts": [{"text": "За."}]}, "finishReason": "STOP"}]}
        return httpx.Response(200, text=f"data: {json.dumps(data)}\n\n")

    async def run():
        model = Gemini("k", ["a", "b"], transport=httpx.MockTransport(answer), slow_start=0.05)
        return "".join([p.text async for p in model.stream("", [])])

    assert asyncio.run(run()) == "За."
    assert [c.split("/")[-1].split(":")[0] for c in calls] == ["a", "b", "a"]


def test_answer_cut_off_midway_drops_the_half_sentence():
    events = ask(service_with(FakeGemini(["Хураамжийг хувааж төлнө. ", "Харин та 80"], stop=None)), "Сайн уу")
    assert "төлнө." in text_of(events) and "Харин" not in text_of(events) and "дутуу" in text_of(events)


def test_connection_lost_before_the_first_sentence_is_retried():
    fake = FakeGemini(["Харин та"], stop=None)
    events = ask(service_with(fake), "Сайн уу")
    assert len(fake.calls) == 3 and "дутуу" in text_of(events)


@pytest.mark.parametrize("damage", ["refused", "broken line"])
def test_lost_connection_moves_to_the_next_model(damage):
    fake = FakeGemini(["За."])

    def handler(request):
        if "/one:" not in request.url.path:
            return fake(request)
        if damage == "refused":
            raise httpx.RemoteProtocolError("x")
        return httpx.Response(200, text="data: {half\n\n")
    events = ask(service_with(handler), "Сайн уу")
    assert text_of(events) == "За." and events[-1]["meta"]["model"] == "two"


def test_connection_lost_midway_keeps_the_finished_sentence():
    async def body():
        part = {"candidates": [{"content": {"parts": [{"text": "Хувааж төлнө. Харин"}]}}]}
        yield f"data: {json.dumps(part)}\n\n".encode()
        raise httpx.ReadError("x")
    events = ask(service_with(lambda request: httpx.Response(200, content=body())), "Сайн уу")
    assert "төлнө." in text_of(events) and "Харин" not in text_of(events) and "дутуу" in text_of(events)
    assert events[-1]["type"] == "done"


@pytest.mark.parametrize("prefix", ["data: ", ""])
def test_model_that_gives_up_midway_is_replaced_and_the_answer_starts_over(prefix):
    fake = FakeGemini(["Бүтэн хариулт."])

    def handler(request):
        if "/one:" not in request.url.path:
            return fake(request)
        part = {"candidates": [{"content": {"parts": [{"text": "Эхний хэсэг. Харин"}]}}]}
        error = {"error": {"code": 503, "message": "overloaded"}}
        return httpx.Response(200, text=f"data: {json.dumps(part)}\n\n{prefix}{json.dumps(error)}\n\n")
    service = service_with(handler)
    events = ask(service, "Сайн уу")
    kinds = [e["type"] for e in events]
    assert "".join(e.get("text", "") for e in events[kinds.index("reset"):]) == "Бүтэн хариулт."
    assert service.sessions[events[0]["session_id"]].turns[0].answer == "Бүтэн хариулт."


def test_no_connection_at_all_is_reported_as_such():
    def handler(request):
        raise httpx.ConnectError("x")
    events = ask(service_with(handler), "Сайн уу")
    assert events[-1]["type"] == "error" and "Интернэт" in events[-1]["text"]


def test_session_keeps_only_recent_turns_and_a_failed_answer_is_not_read_aloud():
    service = service_with(FakeGemini(["За."]))
    sid = ask(service, "нэг")[0]["session_id"]
    for i in range(12):
        ask(service, f"асуулт {i}", sid)
    assert len(service.sessions[sid].turns) == 8

    failing = service_with(FakeGemini(status={"one": 503, "two": 503}))

    async def run():
        return [e async for e in failing.ask(None, "Сайн уу", history=[("x", "Өөр текст")])]
    assert not any("speech" in e for e in asyncio.run(run()))


def test_empty_answer_moves_to_the_next_model():
    fake = FakeGemini([], stop=None)
    events = ask(service_with(fake), "Сайн уу")
    assert events[-1]["type"] == "error" and len(fake.calls) == 2


def test_blocked_answer_gives_a_referral():
    assert "7575-2000" in text_of(ask(service_with(FakeGemini(stop="SAFETY")), "x?"))


def test_reopened_chat_continues_but_its_figures_are_not_evidence():
    fake = FakeGemini(["Хямдралтай 33,000₮ байсан. ", "За."])
    service = service_with(fake)

    async def run():
        past = [("Гэнэтийн ослын даатгал ямар үнэтэй вэ?", "33,000₮.")]
        return [e async for e in service.ask("forgotten", "Дахиад хэлээч", history=past)]
    events = asyncio.run(run())
    sent = fake.calls[0][1]["contents"]
    assert [c["role"] for c in sent] == ["user", "model", "user"] and "Гэнэтийн ослын" in sent[-1]["parts"][0]["text"]
    assert events[-1]["meta"]["blocked"] == [33000] and events[0]["session_id"] != "forgotten"


def test_spoken_answer_starts_before_it_is_complete_and_nothing_is_lost_or_repeated():
    first, second = "Мал мөргөсөн бол таны автомашины даатгалд хамаарна аа.", "Зургийг нь аваарай. Дараа нь залгаарай."
    events = ask(service_with(FakeGemini([first + " ", "Зургийг нь ", "аваарай. Дараа нь залгаарай."])), "Мал мөргөлөө", voice=True)
    kinds = [e["type"] for e in events]
    assert kinds.index("speech") < kinds.index("done") and kinds.count("speech") == 1
    assert [events[kinds.index("speech")]["speech"]["text"], events[-1]["rest"]["text"]] == [first, second]
    assert events[-1]["speech"]["text"] == f"{first} {second}"
    short = ask(service_with(FakeGemini(["За."])), "Баярлалаа", voice=True)
    assert "speech" not in [e["type"] for e in short] and short[-1]["rest"]["text"] == "За."


def test_voice_question_asks_for_a_spoken_answer_and_is_cached_apart():
    fake = FakeGemini(["За **сайн**."])
    service = service_with(fake)

    async def run(voice):
        return [e async for e in service.ask(None, "Танай хаяг?", voice)]
    asyncio.run(run(False))
    events = asyncio.run(run(True))
    assert len(fake.calls) == 2 and "read aloud" in json.dumps(fake.calls[1][1])
    assert "read aloud" not in json.dumps(fake.calls[0][1])
    speech = events[-1]["speech"]
    assert speech["text"] == "За  сайн ." and speech["signature"] == service.sign("За  сайн .") != service.sign("Өөр")


# --- http --------------------------------------------------------------------
def test_http_works_without_credentials(monkeypatch):
    from app.main import app
    monkeypatch.setenv("GEMINI_API_KEY", "")
    with TestClient(app) as http:
        assert http.get("/api/health").json()["mode"] == "extract"
        assert "Мандал" in http.get("/").text
        body = http.post("/api/chat", json={"message": "Мөндөрт машин цохиулбал?"}).text
        assert "Мөндөр" in body and '"done"' in body
        assert http.post("/api/chat", json={"message": "   "}).status_code == 422
        assert http.post("/api/chat", json={"message": "a" * 2001}).status_code == 422
        assert "aaaa" not in http.post("/api/chat", json={"message": "a" * 2001}).text
        assert http.post("/api/chat", content=b" " * 1_000_001).status_code == 413
        half_emoji = http.post("/api/chat", content=b'{"message": "\\ud83d hi"}', headers={"Content-Type": "application/json"})
        assert half_emoji.status_code == 422
        accident = http.post("/api/chat", json={"message": "Осол болчихлоо, одоо яах вэ?"}).text
        sources = json.loads(accident.strip().split("\n\n")[-1][5:])["sources"]
        assert len({s["url"] for s in sources}) == len(sources) and not any("news" in s["url"] for s in sources)


def test_one_visitor_cannot_use_up_the_quota(monkeypatch):
    from app import main
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setattr(main, "PER_MINUTE", 3)
    main.recent.clear()
    with TestClient(main.app) as http:
        codes = [http.post("/api/chat", json={"message": "Сайн уу"}).status_code for _ in range(4)]
        assert codes == [200, 200, 200, 429] and http.get("/api/health").status_code == 200
        main.recent.clear()
        monkeypatch.setattr(main, "PER_MINUTE", 99)
        monkeypatch.setattr(main, "PER_DAY", 2)
        replies = [http.post("/api/chat", json={"message": "Сайн уу"}) for _ in range(3)]
        assert [r.status_code for r in replies] == [200, 200, 429] and "Өнөөдрийн" in replies[2].text
        assert http.get("/openapi.json").status_code == http.get("/docs").status_code == 404
        assert http.get("/").headers["x-frame-options"] == "DENY"
    main.recent.clear()


def test_http_voice(monkeypatch):
    from app.main import app
    monkeypatch.setenv("GEMINI_API_KEY", "")

    def google(request):
        if "transcribe" in request.url.path:
            hints = json.loads(request.content)["generationConfig"]["audioTranscriptionConfig"]
            assert hints["languageCodes"] == ["mn-MN"] and "франшиз" in hints["customVocabulary"]
            part = {"text": " Сайн уу "}
        elif request.url.path.endswith("/interactions"):
            body = json.loads(request.content)
            said = body["input"][0]["content"][0]
            assert said["text"] == "Сайн." and said["annotations"][0]["style"]  # the style is never part of the text
            if "lite" not in body["model"]:
                return httpx.Response(429, json={})
            sound = {"event_type": "step.delta", "delta": {"type": "audio", "data": "AAEC"}}
            return httpx.Response(200, text=f'data: {{"event_type": "x"}}\n\ndata: {json.dumps(sound)}\n\ndata: [DONE]\n\n')
        else:
            part = {"text": "Сайн."}
        chunk = {"candidates": [{"content": {"parts": [part]}, "finishReason": "STOP"}]}
        return httpx.Response(200, text=f"data: {json.dumps(chunk)}\n\n")

    with TestClient(app) as http:
        assert http.post("/api/transcribe", content=b"RIFFxx").status_code == 503
        app.state.chat = service_with(google)
        assert http.get("/api/health").json()["voice"] and "listen" in http.get("/static/voice.js").text
        assert http.post("/api/transcribe", content=b"RIFFxx").json() == {"text": "Сайн уу"}
        assert http.post("/api/transcribe", content=b"<html>").status_code == 415
        assert http.post("/api/transcribe", content=b"RIFF" + b"0" * 2_000_001).status_code == 413
        assert http.post("/api/speak", json={"text": "Өөр", "signature": "x"}).status_code == 403
        reply = http.post("/api/chat", json={"message": "Сайн уу", "voice": True}).text
        speech = json.loads(reply.strip().split("\n\n")[-1][5:])["speech"]
        assert http.post("/api/speak", json=speech).content == b"\x00\x01\x02"


@pytest.mark.parametrize("written,said", [
    ("3,000,000 төгрөг", "гурван сая төгрөг"), ("1,500,000₮", "нэг сая таван зуун мянган төгрөг"), ("45000 төгрөг", "дөчин таван мянган төгрөг"),
    ("110 сая, 0 төгрөг", "зуун арван сая, 0 төгрөг"), ("5-10 хувь", "5-10 хувь"),
    ("7575-2000", "далан тав далан тав, хорь тэг тэг"), ("80%", "наян хувь"), ("25 хувийг", "хорин таван хувийг"), ("100%", "зуун хувь"),
    ("0.5%", "0.5 хувь"), ("8800-1905", "наян найм тэг тэг, арван ес тэг тав"), ("210 ам.доллар, 2026 онд 1,234 хүн", "210 ам.доллар, 2026 онд 1,234 хүн"),
])
def test_large_amounts_are_read_the_way_people_say_them(written, said):
    assert aloud(written) == said


# --- accounts ------------------------------------------------------------------
@pytest.fixture
def people(tmp_path, monkeypatch):
    from app import main
    main.recent.clear(), main.joined.clear()
    monkeypatch.setattr(main, "PER_MINUTE", 1000)
    with TestClient(main.app) as first, TestClient(main.app) as second:
        main.app.state.accounts = Accounts(file=tmp_path / "a.db")
        yield first, second


def saved(n=1, at=1.0):
    return {"id": f"chat{n:04}", "title": "Машин", "at": at, "session": None, "owner": "x", "turns": [{"q": "Асуулт", "a": "Хариулт", "sources": [], "done": True}]}


def test_each_person_sees_only_their_own_chats(people):
    bat, dorj = people
    assert bat.get("/api/me").json() == {"available": True, "name": None, "chats": []}
    assert bat.put("/api/chats", json=saved()).status_code == 401
    assert bat.post("/api/register", json={"name": "Бат", "password": "nuuts-ug-1"}).json() == {"name": "Бат"}
    assert dorj.post("/api/register", json={"name": "Дорж", "password": "nuuts-ug-2"}).status_code == 200
    assert bat.put("/api/chats", json=saved()).status_code == 200
    assert [c["title"] for c in bat.get("/api/me").json()["chats"]] == ["Машин"] and dorj.get("/api/me").json()["chats"] == []
    dorj.delete("/api/chats/chat0001")  # someone else's chat stays, also when its id is known
    dorj.put("/api/chats", json={**saved(), "title": "Миний"})
    assert bat.get("/api/me").json()["chats"][0]["title"] == "Машин"
    bat.post("/api/logout", json={})
    assert bat.get("/api/me").json()["name"] is None
    assert bat.post("/api/login", json={"name": " бат ", "password": "nuuts-ug-1"}).json() == {"name": "Бат"}
    assert len(bat.get("/api/me").json()["chats"]) == 1
    assert bat.post("/api/erase", json={"name": "Бат", "password": "buruu-ug"}).status_code == 400
    assert bat.post("/api/erase", json={"name": "Бат", "password": "nuuts-ug-1"}).status_code == 200
    assert bat.post("/api/login", json={"name": "Бат", "password": "nuuts-ug-1"}).status_code == 400
    assert dorj.get("/api/me").json()["name"] == "Дорж"


def test_login_cookie_and_stored_secrets(people):
    from app import main
    reply = people[0].post("/api/register", json={"name": "Бат", "password": "nuuts-ug-1"})
    cookie = reply.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    kept = str(main.app.state.accounts.run("SELECT * FROM users")) + str(main.app.state.accounts.run("SELECT * FROM logins"))
    assert "nuuts-ug-1" not in kept and people[0].cookies["mandal_login"] not in kept


def test_accounts_refuse_bad_names_repeats_and_guessing(people):
    bat = people[0]
    new = lambda name, password: bat.post("/api/register", json={"name": name, "password": password}).status_code  # noqa: E731
    assert [new("Бат", "short"), new("<b>", "nuuts-ug-1"), new("Батболд", "батболд"), new("Бат", "nuuts-ug-1"), new("БАТ", "nuuts-ug-9")] == [400, 400, 400, 200, 400]
    for _ in range(8):
        assert bat.post("/api/login", json={"name": "Бат", "password": "x"}).status_code == 400
    assert "5 минут" in bat.post("/api/login", json={"name": "Бат", "password": "nuuts-ug-1"}).json()["error"]
    assert bat.put("/api/chats", json={**saved(), "title": "x" * 400_000}).status_code == 413
    assert bat.put("/api/chats", json={**saved(), "id": "../x"}).status_code == 422


def test_only_the_newest_chats_are_kept(tmp_path):
    store = Accounts(file=tmp_path / "a.db")
    name, token = store.register("Бат", "nuuts-ug-1")
    user = store.who(token)[0]
    for n in range(55):
        store.save(user, saved(n, at=n))
    assert [c["id"] for c in store.chats(user)][::49] == ["chat0054", "chat0005"] and store.run("SELECT COUNT(*) FROM chats") == [(50,)]
    with pytest.raises(AccountError):
        store.login("Хэнч биш", "nuuts-ug-1")
