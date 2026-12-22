# Mandal Insurance AI advisor

A Mongolian-language chatbot that explains Mandal Insurance (Мандал Даатгал) products like an insurance advisor would, using only the company's public website. Every factual answer links to its source, and a figure that is not in the sources is never shown.

The second task, the architecture of a no-code AI agent platform, is in **[docs/no-code-agent-platform.md](docs/no-code-agent-platform.md)**.

> Demo built for a job assignment. Not an official Mandal Insurance channel.

## Run it

You need Python 3.10+ and an [Anthropic API key](https://platform.claude.com).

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
# put your key in .env:  ANTHROPIC_API_KEY=...
uvicorn app.main:app
```

Open **http://localhost:8000**.

- Instead of a key in `.env` you can sign in: `ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart` (then remove the empty `ANTHROPIC_API_KEY=` line from `.env`).
- **No key?** The app still starts. It then shows the most relevant official passages word for word, without conversation. `GET /api/health` reports `"mode": "ai"` or `"extract"`.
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
        E --> L["Claude<br/>answers with citations"]
        C["Cached prefix:<br/>rules + 5 product sheets"] --> L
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
| Conversation | `app/chat.py` | Prompt, session, streaming, citations, answer cache, errors |
| Number guard | `app/guard.py` | Withholds sentences containing unsupported figures |
| API and page | `app/main.py`, `app/static/index.html` | Server-sent events, one-file chat page |

## How each requirement is met

**No made-up answers.** Four layers, so that one failing does not expose the customer:
1. The model gets only passages from mandal.mn and is told to say when they do not contain the answer.
2. Claude's citations feature ties statements to a specific document. The page shows those links.
3. The number guard checks every sentence before it is displayed. Amounts, percentages and deadlines must exist in the sources (`15 сая` and `15,000,000₮` count as equal). Otherwise the sentence is replaced by a referral to the call centre.
4. When a product is known, its exclusions are always added, so "will it pay if…?" is never answered from the marketing side alone.

**Human-like advisor.** The prompt describes how an experienced advisor behaves: answer first, mention the conditions that matter to this customer, ask one question when something is missing, start with immediate steps after an accident. It admits to being an AI when asked. The session remembers the product, so short follow-ups work.

**Accuracy in Mongolian.** People type `нөхөн төлбөр`, `nuhun tulbur` or `nohon tolbor`. All are folded to one form before searching. Prefix and character matching handle suffixes and typos, and a small dictionary maps everyday words to contract language (`франшиз` to `даатгуулагчийн хариуцах хэсэг`).

**Low latency.**
- Search runs in memory, with no embedding or query-rewriting call before the answer.
- The rules and product sheets are an identical prefix on every request, so they come from the prompt cache. It is warmed at startup.
- Text is streamed sentence by sentence, at low reasoning effort.
- A repeated opening question is answered from memory.

## Decisions

| Decision | Alternative | Why |
|---|---|---|
| Retrieval with citations | Fine-tuning | Terms change. Updating a file is safer than retraining, and answers can be traced |
| Retrieval with citations | Whole website in every prompt | Slower and costlier, and does not grow |
| BM25 with Mongolian folding | Vector database | 361 passages; exact terms and amounts matter; Latin typing is handled explicitly; no second vendor. Embeddings are the next step if content grows to thousands of pages |
| Guard on figures only | Second model checks each answer | A second model would delay the first words. Wrong figures are the costliest error and can be checked exactly |
| `claude-opus-5-6`, low effort | Smaller model | Quality first. `MODEL` and `EFFORT` are settings, and the evaluation script compares models on the same questions |

## Quality checks

```bash
pip install -r requirements-dev.txt
pytest                          # 20 tests, no key needed
python evals/run_retrieval.py   # search quality, no key needed
python evals/run_answers.py     # full answers and latency, needs a key (paid calls)
```

Search results. `heldout.json` was written after tuning and was not used to tune word matching. One miss in it did lead to the general rule of always adding exclusions, which the last column includes.

| Question set | Right passage in top 3 | In top 7 | Evidence reaches the model |
|---|---|---|---|
| Development, 24 questions | 92% | 100% | 100% |
| Held-out, 16 questions | 75% | 88% | 100% |

`run_answers.py` checks 40 factual questions and 5 that must be declined (exact premium quotes, products not on the site, another insurer, weather, prompt injection). It reports time to first text, and lists answers that need a human look. The checks are keyword based, so read the listed answers as well as the score.

## Limits

- **Coverage.** The site documents five retail products. Corporate products are only named, so the bot refers those questions to the call centre. Financial report PDFs are not included.
- **The guard checks figures, not wording.** A sentence with correct figures could still misstate a condition. Citations make that visible but do not prevent it.
- **Inconsistencies on the website itself**, worth fixing at the source: all three domestic travel packages are headed `БАГЦ 1`; the child insurance contract defines the insured object as a vehicle; the claims page advertises one-day settlement while the FAQ allows 10 working days.
- **Sessions are in memory**, so run one process. For production: Redis sessions, rate limiting, a scheduled refresh with a review of changes, hand-over to a human agent, and feedback buttons that feed the evaluation set.
- **Privacy.** Customer text is not logged by the app. Messages are sent to the Anthropic API, where the default model requires 30-day retention, so the page should ask customers not to enter personal data before any public launch.
