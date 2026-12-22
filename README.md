# Mandal Insurance AI advisor

A Mongolian-language chatbot that explains Mandal Insurance (Мандал Даатгал) products like an insurance advisor would, using only the company's public website. Every factual answer links to its source, and a figure that is not in the sources is never shown. Customers can type, or talk to it aloud in Mongolian.

The second task, the architecture of a no-code AI agent platform, is in **[docs/no-code-agent-platform.md](docs/no-code-agent-platform.md)**.

> Demo built for a job assignment. Not an official Mandal Insurance channel. The Mandal name and logo belong to the company.

## Run it

You need Python 3.10+ and a **free** Gemini API key: sign in at [aistudio.google.com/apikey](https://aistudio.google.com/apikey) with a Google account and press *Create API key*. No payment card is needed.

```bash
git clone <this repository>
cd <the cloned folder>
python -m venv .venv
```

| | Windows (PowerShell) | macOS / Linux |
|---|---|---|
| Activate | `.venv\Scripts\Activate.ps1` | `source .venv/bin/activate` |
| Create settings | `copy .env.example .env` | `cp .env.example .env` |

```bash
pip install -r requirements.txt
# put your key in .env:  GEMINI_API_KEY=...
uvicorn app.main:app
```

Open **http://localhost:8000**.

- **No key?** The app still starts. It then shows the most relevant official passages word for word, without conversation. `GET /api/health` reports `"mode": "ai"` or `"extract"`.
- **"Асуултын хязгаар" message?** The free tier limits questions per minute and per day. The app already tries three free models in turn. Your limits are shown in [AI Studio](https://aistudio.google.com/rate-limit).
- **Voice.** Press `🎤 Ярих`, allow the microphone and speak. Your words appear while you speak (desktop Chrome only; Chrome recognises this preview with Google's online service, and the question itself comes from Gemini. Edge was tried and got most Mongolian words wrong, so the preview is off there). It answers aloud and then listens again. Browsers allow the microphone only on `localhost` or HTTPS.
- The collected website data is included in `data/kb.json`, so no crawling is needed. To refresh it, run `python scripts/ingest.py` and restart.

Things to try: `Осол болчихлоо, одоо яах вэ?`, `mashinii daatgald mal murguvul heden huvi olgoh ve` (Latin typing), then the follow-up `Хөдөө бол?`.

## Architecture

```mermaid
flowchart LR
    subgraph Offline["Offline: scripts/ingest.py"]
        W["mandal.mn<br/>products, contracts, FAQ,<br/>claims, company, news"] --> X["Decode page payload<br/>tables and check icons to text"] --> KB[("data/kb.json<br/>361 passages")]
    end
    subgraph Online["Online: FastAPI"]
        U["Browser chat"] -->|"POST /api/chat"| P["Detect product,<br/>use previous turn"]
        P --> S["Search<br/>BM25 on folded Mongolian"]
        S --> E["Add the product's<br/>exclusions"]
        E --> L["Gemini<br/>answers with source numbers"]
        C["Fixed prefix:<br/>rules + 5 product sheets"] --> L
        L --> G{"Number guard<br/>per sentence"}
        G -->|"figure is in sources"| U
        G -->|"figure is not"| H["Withhold, refer to<br/>7575-2000"] --> U
    end
    KB --> S
    KB --> C
```

| Part | File | Job |
|---|---|---|
| Ingestion | `scripts/ingest.py` | Website to clean passages, each with product, section and link |
| Search | `app/retrieval.py` | Finds passages in a few milliseconds, inside the process |
| Conversation | `app/chat.py` | Prompt, session, streaming, sources, answer cache |
| Model | `app/gemini.py` | Streams from Gemini, moves to the next free model when one is out of quota, failing or slow to start |
| Guard | `app/guard.py` | Withholds sentences with unsupported figures, collects source numbers. In voice mode also figures spelled out in words |
| API and page | `app/main.py`, `app/static/` | Server-sent events, chat page (`app.js`), voice loop (`voice.js`) |

Voice is a layer around the same conversation, so spoken answers pass the same search, rules and guard:

```mermaid
flowchart LR
    M["Microphone<br/>stops at a pause"] -->|"/api/transcribe"| T["Gemini<br/>speech to text"] --> Q["/api/chat<br/>short spoken style"] --> V["/api/speak<br/>reads the last answer"] --> A["Speaker<br/>plays while arriving"] --> M
```

## How each requirement is met

**No made-up answers.** Four layers, so that one failing does not expose the customer:
1. The model gets only passages from mandal.mn and is told to say when they do not contain the answer.
2. The model must mark each fact with the number of the document it came from. The app turns the marks into links under the answer and ignores numbers that do not exist.
3. The number guard checks every sentence before it is displayed. Amounts, percentages and deadlines must exist in the sources (`15 сая` and `15,000,000₮` count as equal). Otherwise the sentence is replaced by a referral to the call centre.
4. When a product is known, its exclusions are always added, so "will it pay if…?" is never answered from the marketing side alone.

**Human-like advisor.** The prompt describes how an experienced advisor behaves: answer first, mention the conditions that matter to this customer, ask one question when something is missing, start with immediate steps after an accident. After an injury, fire or accident the emergency number (103, 101, 102) comes first. It admits to being an AI when asked. The session remembers the product, so short follow-ups work. Past chats are listed at the side and can be reopened and continued, even after the server restarts.

**Accuracy in Mongolian.** People type `нөхөн төлбөр`, `nuhun tulbur` or `nohon tolbor`. All are folded to one form before searching. Prefix and character matching handle suffixes and typos, and a small dictionary maps everyday words to contract language (`франшиз` to `даатгуулагчийн хариуцах хэсэг`).

**Low latency.**
- Search runs in memory, with no embedding or query-rewriting call before the answer.
- The rules and product sheets are an identical prefix on every request, which lets the provider reuse its automatic prompt cache.
- Text is streamed sentence by sentence, with minimal thinking.
- The default model was chosen by measuring. If it sends nothing for 6 seconds, the next model takes over.
- A repeated opening question is answered from memory.

## Decisions

| Decision | Alternative | Why |
|---|---|---|
| Retrieval with citations | Fine-tuning | Terms change. Updating a file is safer than retraining, and answers can be traced |
| Retrieval with citations | Whole website in every prompt | Slower and costlier, and does not grow |
| BM25 with Mongolian folding | Vector database | 361 passages; exact terms and amounts matter; Latin typing is handled explicitly; no second vendor. Embeddings are the next step if content grows to thousands of pages |
| Guard on figures only | Second model checks each answer | A second model would delay the first words. Wrong figures are the costliest error and can be checked exactly |
| Gemini free tier, three models in turn | One paid model | Anyone can run the demo at no cost. The model is behind one small file, so a paid model can replace it. Models are set in `.env` |

## Quality checks

```bash
pip install -r requirements-dev.txt
pytest                          # 34 tests, no key needed
python evals/run_retrieval.py   # search quality, no key needed
python evals/run_answers.py     # full answers and latency, needs a key, about 4 minutes
```

Search results. `heldout.json` was written after tuning and was not used to tune word matching. One miss in it did lead to the general rule of always adding exclusions, which the last column includes.

| Question set | Right passage in top 3 | In top 7 | Evidence reaches the model |
|---|---|---|---|
| Development, 24 questions | 92% | 100% | 100% |
| Held-out, 16 questions | 75% | 88% | 100% |

`run_answers.py` checks 40 factual questions and 5 that must be declined (exact premium quotes, products not on the site, another insurer, weather, prompt injection). Measured on the free tier on 2026-12-22, one run per model. Speed varies with load on the free tier: the median first text of the default model was between 2.4 and 3.3 s across runs. In its row, 5 of the 45 answers came from the other models through the automatic switch. Google dropped the connection during two answers; those two questions were asked again and then passed (38/40 and 4/5 before that). The remaining miss asked which product the customer meant instead of listing the claim documents. The second model was measured with an older prompt:

| Model | Factual | Declined correctly | First text, median (slowest 10% above) | Full answer, median |
|---|---|---|---|---|
| `gemini-3.5-flash-lite` (default) | 39/40 | 5/5 | 3.1 s (7.6 s) | 3.7 s |
| `gemini-3.1-flash-lite` (second) | 39/40 | 5/5 | 1.5 s (2.3 s) | 2.0 s |

The larger `gemini-helium` took 16 to 29 s to start in a few trial requests, so it is only the last resort. The faster model is second because in an earlier run it got a street name wrong in the office address.

Voice, tried with computer-generated Mongolian speech: recognition took 1.0 to 1.2 s and speech started 2.6 to 3.0 s after the answer (four clips; the plainer voice used before had started after 0.7 to 1.2 s on an earlier day and 2.7 s on the same day). The recogniser is told to expect Mongolian and is given about 270 insurance words. On six synthetic clips with added noise and phone-line quality this cut wrong words from 34% to 15%; on the clean clips 7% were wrong. In the first trial the model spelled the police number 102 as "one hundred", so spoken answers must use digits. When the model still writes a figure in words, it is turned into digits and checked against the documents; phone numbers in words and anything unreadable are withheld. The voice (`GEMINI_VOICE`, default Sulafat) is asked for a relaxed phone-call style. Google's library had no Mongolian speaker among 2,150 voices on 2026-12-22, so some accent remains.

How to read these numbers: the checks look for key facts, so they do not prove that every sentence is right. After reading the first run I loosened four checks that rejected correct answers and tightened the prompt, so this is not a blind score.

## Limits

- **Coverage.** The site documents five retail products. Corporate products are only named, so the bot refers those questions to the call centre. Financial report PDFs are not included.
- **The guard checks figures, not wording.** Names and addresses are not checked, and a sentence with correct figures could still misstate a condition. Source links make that visible but do not prevent it, and the model chooses which source to name.
- **Inconsistencies on the website itself**, worth fixing at the source: all three domestic travel packages are headed `БАГЦ 1`; the child insurance contract defines the insured object as a vehicle; the claims page advertises one-day settlement while the FAQ allows 10 working days.
- **Voice has not been measured with a range of real speakers**, accents or noisy rooms. The free speech models also have small per-minute limits; the app tries two in turn, and the written answer stays on the page.
- **Sessions are in memory**, so run one process. For production: Redis sessions, rate limiting, a scheduled refresh with a review of changes, hand-over to a human agent, and feedback buttons that feed the evaluation set.
- **Privacy.** The server does not store customer text or audio. Past chats are saved only in the customer's own browser and can be deleted there; on a shared computer the next user can see them. Messages and recordings go to Google's Gemini API. On the free tier [Google may use them to improve its products and people may read them](https://ai.google.dev/gemini-api/terms), so the page asks users not to enter personal data. Real customers would need the paid tier or another contract.
