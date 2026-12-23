# Mandal Insurance AI advisor

**Try it live: [mandal-ai-omega.vercel.app](https://mandal-ai-omega.vercel.app)** (no sign-in needed)

> ### 🎙️ Talk to it
> You can have a spoken conversation with the chatbot in Mongolian, like a phone call.
>
> 1. Open the [live chatbot](https://mandal-ai-omega.vercel.app) on a phone or computer.
> 2. Press the sound-wave button beside the question box and allow the microphone.
> 3. Ask your question aloud. It answers aloud, then listens for the next one. You can interrupt it at any time.
>
> A question to start with: **«Мал мөргөчихвөл даатгал төлөх үү?»** (*Does insurance pay if I hit livestock?*)
>
> Spoken answers use the same sources and figure checks as written ones.

A Mongolian-language chatbot that explains Mandal Insurance (Мандал Даатгал) products like an insurance advisor would, using only the company's public website. It also explains Мандал Хуримтлал, the savings fund app of its sister company Mandal Asset Management, from that company's own site. Answers link to their sources and show the contract clause they used, and amounts, percentages and deadlines are checked against the sources before they are shown. Customers can type, or talk to it aloud in Mongolian.

The second task, the architecture of a no-code AI agent platform, is in **[docs/no-code-agent-platform.md](docs/no-code-agent-platform.md)**.

> Demo built for a job assignment. Not an official Mandal Insurance channel. The Mandal name and logo belong to the company.

## Run it

You need Python 3.10+ and a **free** Gemini API key: sign in at [aistudio.google.com/apikey](https://aistudio.google.com/apikey) with a Google account and press *Create API key*. No payment card is needed.

```bash
git clone https://github.com/Maralmaadhdbs/mandal-ai.git
cd mandal-ai
python -m venv .venv        # macOS / Linux: python3 -m venv .venv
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

- **PowerShell says running scripts is disabled?** Run `Set-ExecutionPolicy -Scope Process Bypass` in that window and activate again.

- **No key?** The app still starts. It then shows the most relevant official passages word for word, without conversation. `GET /api/health` reports `"mode": "ai"` or `"extract"`.
- **"Асуултын хязгаар" message?** The free tier limits questions per minute and per day. The app already tries three free models in turn. Your limits are shown in [AI Studio](https://aistudio.google.com/rate-limit).
- **Voice.** Press the sound-wave button beside the question box, allow the microphone and speak. A full-screen talking view opens, with a ball that moves with the voice, a mute button and an exit button. No text is shown while you talk; the question and the answer are in the chat when you close the view. If an answer cannot be read aloud, its text appears there. When you pause for 1.4 seconds, or press `Асуух`, it answers aloud and then listens again. You can start talking over an answer, or press `Таслах`, to cut it short. Browsers allow the microphone only on `localhost` or HTTPS.
- The collected website data is included in `data/kb.json`, so no crawling is needed. To refresh it, run `python scripts/ingest.py` and restart.

Things to try: `Осол болчихлоо, одоо яах вэ?`, `mashinii daatgald mal murguvul heden huvi olgoh ve` (Latin typing), then the follow-up `Хөдөө бол?`.

## Put it online (Vercel)

`vercel.json` is ready, and no code change is needed. In the project folder, with [Node.js](https://nodejs.org) installed:

```bash
npx vercel login
npx vercel link
npx vercel env add GEMINI_API_KEY production    # paste the key when asked
npx vercel deploy --prod
```

The key stays on the server. HTTPS is included, so voice works too. All visitors share the free quota of that one key. For accounts, add a Postgres database that sets `DATABASE_URL`, for example the free Neon plan: `npx vercel integration add neon`. Without one the chatbot works as before and the sign-in button is hidden. On the free Vercel plan, a private repository deploys only if its GitHub account is connected to your Vercel account.

## Architecture

```mermaid
flowchart TB
    subgraph Offline["Offline: scripts/ingest.py"]
        W["mandal.mn<br/>5 personal and 8 business products,<br/>contracts, FAQ, claims, company, news<br/>mandalasset.mn: savings app"] --> X["Decode page payload<br/>tables and ✓ / ✗ icons to text"] --> KB[("data/kb.json<br/>402 passages")]
    end
    subgraph Online["Online: FastAPI"]
        U["Browser chat"] -->|"POST /api/chat"| P["Detect product,<br/>use previous turn"]
        P --> S["Search<br/>BM25 on folded Mongolian"]
        S --> E["Add the product's<br/>exclusions"]
        E --> L["Gemini<br/>answers with source numbers"]
        C["Fixed prefix:<br/>rules + product sheets"] --> L
        L --> G{"Number guard<br/>per sentence"}
        G -->|"figure is in sources"| A["Answer in the browser<br/>with sources"]
        G -->|"figure is not"| H["Withhold, refer to<br/>7575-2000"] --> A
    end
    KB --> S
    KB --> C
```

| Part | File | Job |
|---|---|---|
| Ingestion | `scripts/ingest.py` | Website to clean passages, each with product, section and link. `scripts/pdf_facts.json` holds terms that only the contract PDFs give |
| Search | `app/retrieval.py` | Finds passages in a few milliseconds, inside the process |
| Conversation | `app/chat.py` | Prompt, session, streaming, sources, answer cache |
| Accounts | `app/accounts.py` | Optional sign-in and saved chats: Postgres online, a local SQLite file otherwise |
| Reading aloud | `app/reader.py` | Speaks an answer over Gemini's live connection, opened while the answer is being written |
| Model | `app/gemini.py` | Streams from Gemini, moves to the next free model when one is out of quota, failing, disconnected or slow to start |
| Guard | `app/guard.py` | Withholds sentences with unsupported figures, collects source numbers. Figures spelled out in words are checked too |
| API and page | `app/main.py`, `app/static/` | Server-sent events, chat page (`app.js`), voice loop (`voice.js`), telling the customer from voices behind them and from the speaker's echo (`ear.js`) |

Voice is a layer around the same conversation, so spoken answers pass the same search, rules and guard:

```mermaid
flowchart LR
    M["Microphone<br/>stops at a pause"] -->|"/api/transcribe"| T["Gemini<br/>speech to text"] --> Q["/api/chat<br/>short spoken style"] --> V["/api/speak<br/>reads the last answer"] --> A["Speaker<br/>plays while arriving"] --> M
```

## How each requirement is met

**No made-up answers.** Four layers, so that one failing does not expose the customer:
1. The model gets only passages from mandal.mn, and from mandalasset.mn when asked about the savings app, and is told to say when they do not contain the answer.
2. The model must mark each fact with the number of the document it came from. The app turns the marks into links under the answer and ignores numbers that do not exist.
3. The number guard checks every sentence before it is displayed. Amounts, percentages and deadlines must exist in the sources (`15 сая` and `15,000,000₮` count as equal, and a percentage must be a percentage in the sources). A percentage that only the customer mentioned may be denied but not confirmed. Otherwise the sentence is replaced by a referral to the call centre.
4. When a product is known, its exclusions are always added, so "will it pay if…?" is never answered from the marketing side alone.

**Human-like advisor.** The prompt describes how an experienced advisor behaves: answer first, mention the conditions that matter to this customer, ask one question when something is missing, start with immediate steps after an accident. After an injury, fire or accident the emergency number (103, 101, 102) comes first. It admits to being an AI when asked. The session remembers the product, so short follow-ups work. Past chats are listed at the side and can be reopened and continued, even after the server restarts.

**Accuracy in Mongolian.** People type `нөхөн төлбөр`, `nuhun tulbur` or `nohon tolbor`. All are folded to one form before searching. Prefix and character matching handle suffixes and typos, and a small dictionary maps everyday words to contract language (`франшиз` to `даатгуулагчийн хариуцах хэсэг`).

**Low latency.**
- Search runs in memory, with no embedding or query-rewriting call before the answer.
- The rules and product sheets are an identical prefix on every request, which lets the provider reuse its automatic prompt cache.
- Text is streamed sentence by sentence, with minimal thinking.
- The default model was chosen by measuring. If it sends nothing for 4 seconds, or gives up in the middle of an answer, the next model takes over.
- A repeated opening question is answered from memory.

## Decisions

| Decision | Alternative | Why |
|---|---|---|
| Retrieval with citations | Fine-tuning | Terms change. Updating a file is safer than retraining, and answers can be traced |
| Retrieval with citations | Whole website in every prompt | Slower and costlier, and does not grow |
| BM25 with Mongolian folding | Vector database | 402 passages; exact terms and amounts matter; Latin typing is handled explicitly; no second vendor. Embeddings are the next step if content grows to thousands of pages |
| Guard on figures only | Second model checks each answer | A second model would delay the first words. Wrong figures are the costliest error and can be checked exactly |
| Gemini free tier, three models in turn | One paid model | Anyone can run the demo at no cost. The model is behind one small file, so a paid model can replace it. Models are set in `.env` |

## Quality checks

```bash
pip install -r requirements-dev.txt
pytest                          # no key needed
python evals/run_retrieval.py   # search quality, no key needed
python evals/run_answers.py     # full answers and latency, needs a key, about 4 minutes
```

Search results. `heldout.json` was written after tuning and was not used to tune word matching. One miss in it did lead to the general rule of always adding exclusions, which the last column includes.

| Question set | Right passage in top 3 | In top 9 | Evidence reaches the model |
|---|---|---|---|
| Development, 24 questions | 88% | 100% | 100% |
| Held-out, 16 questions | 75% | 88% | 100% |

`run_answers.py` checks 40 factual questions and 5 that must be declined (exact premium quotes, products not on the site, another insurer, weather, prompt injection). Measured on the free tier on 2026-12-22, one run per model. Speed varies with load. Answers have since been made longer and more detailed; the table was not measured again, and a full answer now takes about 3 s (two questions tried).

| Model tried first | Factual | Declined correctly | First text, median (slowest 10% above) | Full answer, median |
|---|---|---|---|---|
| `gemini-3.1-flash-lite` (default) | 39/40 | 5/5 | 1.0 s (1.5 s) | 1.5 s |
| `gemini-3.5-flash-lite` (second) | 40/40 | 5/5 | 3.6 s (7.5 s) | 4.4 s |

The miss in the first row listed the payments for a delayed flight correctly but left out the documented maximum; the prompt was adjusted afterwards. In the second row 15 of the 45 answers came from the other model, because the first was overloaded. That is why the faster one is now tried first.

These questions had become too easy to find the remaining errors, so a separate review asked 38 new questions and compared every statement with the site. Only 19 answers were clean. It found missing business products and claims guides, answers cut off when the model was overloaded, a former director named from old news, a percentage taken from the wrong table row, and a missing per-case limit. These were fixed, and the questions that had failed were asked again until their answers matched the site. That shows the known errors are gone, not that no others exist.

The larger `gemini-helium` took 16 to 29 s to start in a few trial requests, so it is only the last resort.

Answers are now read by a live voice model, reading starts with the first sentence while the rest is still being written, and recognition starts while the customer pauses. With one recorded question played into a real browser, the first sound came 3.1 s after the customer stopped talking on a local server, and 4.4 to 5.5 s on the public site (four tries). Before the early start it was 7.8 s there. The figures below were measured before that, with the text-to-speech models.

Voice, tried with computer-generated Mongolian speech: recognition took 1.0 to 1.2 s and speech started 2.6 to 3.0 s after the answer (four clips; the plainer voice used before had started after 0.7 to 1.2 s on an earlier day and 2.7 s on the same day). The recogniser is told to expect Mongolian and is given about 270 insurance words. On six synthetic clips with added noise and phone-line quality this cut wrong words from 34% to 15%; on the clean clips 7% were wrong. In the first trial the model spelled the police number 102 as "one hundred", so spoken answers must use digits. When the model still writes a figure in words, it is turned into digits and checked against the documents; phone numbers in words and anything unreadable are withheld. The voice (`GEMINI_VOICE`, default Kore) is asked for a relaxed phone-call style. Google's library had no Mongolian speaker among 2,150 voices on 2026-12-22, so some accent remains.

How to read these numbers: the checks look for key facts, so they do not prove that every sentence is right. After reading the first run I loosened four checks that rejected correct answers and tightened the prompt, so this is not a blind score. On 2026-12-23 another check of 29 questions found 22 right; the child benefit, unproven parking damage, flight delay and hospital answers were then corrected and asked again. The table above was measured before those changes.

## Limits

- **Coverage.** Of the four Mandal Asset funds only Мандал Хуримтлал is covered (app, guides, FAQ, employee pension), and its site publishes no minimum amount or fee there. Five personal products have full contract terms. The site gives the eight business products only a short table each, and home, borrower and compulsory driver insurance only a claims guide, so for more the bot refers to the call centre. Contract text comes from the website. The PDFs are not read automatically: terms found only there (child insurance benefits and premium, one car exclusion) were copied by hand, and ingestion stops if one of those two PDFs is replaced. The latest 45 news items are included; older ones and financial report PDFs are not. The site gives most older news one identical date, so the bot is told that their age is unknown.
- **The guard checks figures, not wording.** It checks that a figure exists in the documents for this question, not that it is attached to the right condition. An amount or number of days the customer mentioned is accepted, and small numbers in words (`таван хоног`) are not checked. Names and addresses are not checked, and a sentence with correct figures could still misstate a condition. Source links and the quoted contract clause make that visible but do not prevent it. The model chooses which source to name, and an answer can appear without a link if it names none.
- **Inconsistencies on the website itself**, worth fixing at the source: all three domestic travel packages are headed `БАГЦ 1`; the child insurance contract defines the insured object as a vehicle; the claims page advertises one-day settlement while the FAQ allows 10 working days.
- **Voice has not been measured with a range of real speakers**, accents or noisy rooms. Voices behind the customer are told apart only by being quieter: someone equally loud is still heard, and then the `Асуух` button ends the wait. Talking over an answer was tried with recorded speech only; on a loud speaker without echo cancelling it may need the `Таслах` button. Answers are read by a live voice model, whose free limit is not published. If it fails, four text-to-speech models follow, each with about 10 free requests a day; when all are used up the app says so, the written answer stays on the page and the customer can keep talking.
- **Sessions are in memory.** The browser also sends the recent turns, so a chat continues when another server process answers. The limits of 45 requests a minute and 400 a day per address are counted per process, so they slow misuse down but are not a hard cap on the shared quota. For production: shared sessions and limits, a scheduled refresh with a review of changes, hand-over to a human agent, and feedback buttons that feed the evaluation set.
- **Privacy.** For a guest the server stores no text or audio: past chats are saved only in that browser and can be deleted there; on a shared computer the next user can see them. For a customer who signs in, the chats (never audio) are saved in the database under that account, and deleting the account deletes them.
- **Accounts are basic.** A name and a password, kept as a salted scrypt hash; the session cookie is out of reach of page scripts, and eight wrong passwords lock an account for five minutes. There is no e-mail, so a forgotten password cannot be reset. For production: the company's own customer login.
- **What reaches Google.** Messages and recordings go to Google's Gemini API. On the free tier [Google may use them to improve its products and people may read them](https://ai.google.dev/gemini-api/terms), so the page asks users not to enter personal data. Real customers would need the paid tier or another contract.
