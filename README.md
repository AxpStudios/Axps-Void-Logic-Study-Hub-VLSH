# VLSH

**English** | [简体中文](./README.zh-CN.md)

**Axp's Void Logic Study Hub** — a self-hosted study forum with AI built in.

> Python stdlib + vanilla JavaScript · zero pip dependencies · no build step · no external database

[![License](https://img.shields.io/badge/license-AGPL--3.0-blue)](./LICENSE)
[![Python](https://img.shields.io/badge/python-3.9%2B-green)](https://www.python.org/)
[![Status](https://img.shields.io/badge/status-beta-orange)]()

---

## Table of Contents

- [Quick Start](#quick-start)
- [Features](#features)
- [How It Works](#how-it-works)
- [Tech Stack](#tech-stack)
- [Architecture](#architecture)
- [Data Model](#data-model)
- [Runtime](#runtime)
- [Security](#security)
- [Third-party login](#third-party-login)
- [Development Guide](#development-guide)
- [Testing](#testing)
- [Status](#status)
- [Known Limitations](#known-limitations)
- [License](#license)
- [Author](#author)
- [Credits](#credits)
- [API reference](API.md)

---

## Quick Start

**Requirements:** Python 3.9+. Works on Windows / Linux / macOS.

```bash
python .start.py
```

Or double-click `.启动论坛.bat` (Windows) / `.启动论坛.command` (macOS).

The server starts on **port 8921**:

- Forum: <http://127.0.0.1:8921/forum.html>
- First admin: see `admins.json` (git-ignored, create it before first run)

The launcher does not open a browser automatically; if port 8921 is taken it refuses to start instead of fighting for it.

### Per-platform entry points

| Platform | How |
|----------|-----|
| Windows | double-click `.启动论坛.bat` |
| Windows (PowerShell) | `.\.start.ps1` — coloured output |
| Linux / macOS | `./.start.sh` |
| macOS | double-click `.启动论坛.command` |
| Any | `python .start.py` |

Every entry point ends up calling the same `launch.py`. `launch.py` picks the interpreter per platform
(`.venv\Scripts\python.exe` → `.venv/bin/python` → the python on `PATH`).

### First-time configuration

AI settings live in `ai_config.json` **one level above the project folder** (never committed):

```bat
copy ai_config.example.json ..\ai_config.json
```

| Key | Meaning |
|-----|---------|
| `enabled` | Master switch for all AI features |
| `default_provider` | `glm` (free) or `deepseek` (sponsors only); Claude/GPT are selected in each user’s engine settings |
| `api_key` / `base_url` / `models` / `timeout` | Zhipu GLM |
| `ds_api_key` / `ds_base_url` / `ds_model` / `ds_timeout` | DeepSeek (`deepseek-flash`, native image input supported) |
| `claude_api_key` / `relay_api_key` / `ai_timeout` | Separate LMU keys for Claude and GPT/candidates (saved independently in Admin → AI settings, only masked hints returned). The former generic key is not treated as an LMU key. |
| Other previous candidates (no longer listed) | `kimi-k3`, `kimi-k2.5`, `glm-5.3`, `qwen3.8-max`, `minimax-m3`, `doubao-seed-2.1-pro`. AI Pro+ lists only the four current models below. |
| Current four-model set | Zhipu `glm-4.7-flash` (default free route), official DeepSeek `deepseek-flash` (V4.1-Flash, native vision), LMU `claude-sonnet-5-6` (Anthropic) and LMU `gpt-6.2-sol` (OpenAI). The retired `glm-4.5-flash` default migrates automatically without removing keys. A reasoning response that exhausts the allowance is exposed or explicitly reported only after completion in streaming mode, not mistaken for an already completed answer. |
| `claude_model` / `gpt_model` / `claude_base_url` / `gpt_base_url` | LMU `claude-sonnet-5-6` uses native `/v1/messages` (`x-api-key` + `anthropic-version: 2023-06-01`) and omits the unsupported `temperature` parameter; `gpt-6.2-sol` uses OpenAI-compatible `/v1/chat/completions`. Both premium routes have separate keys and stream text replies. GLM and DeepSeek keep separate endpoints; legacy default URLs migrate without sending premium credentials elsewhere. A failed premium route falls back to the free route only when configured and permitted. |
| `vision_provider` / `glm_vision_model` | Image vision route: `deepseek` (default, native DeepSeek vision) or `glm` with `glm_vision_model`, e.g. `glm-4.6v-flash` |
| `max_chars` | Max characters of post body sent to the AI |

API keys are **never** sent to the browser — the admin panel only sees a masked hint like `abcd****wxyz`.
DeepSeek thinking mode is switched off (`reasoning_effort: "none"`): reasoning tokens count toward the bill and study Q&A does not need them.

---

## Features

### Forum

| Feature | Detail |
|---------|--------|
| Posts / replies | Title, body, category, up to 6 tags, threaded replies |
| Categories | 24 across general / sciences / humanities |
| Search | Full-text over title/body/tags/author, filters + 3 sort modes; snippets cut around the match and each card reports where it hit (title / body ×N / inside a code block) |
| Images | 9 per post, 5 MB each; paste / drag-drop / pick. **Type detected from file header**, not the extension |
| Video | 1 per post, up to 80 MB, streamed upload with progress |
| Attachments | Up to 6, 25 MB each; text files are extracted and fed to the AI tools |
| Markdown | Hand-written renderer, **escape first then parse**; headings, lists, tables, quotes, links |
| LaTeX | Inline `$…$`, block `$$…$$` via locally vendored KaTeX |
| Diagrams | A mermaid code block in Markdown renders to an SVG flowchart |
| Syntax highlighting | Bundled highlight.js (36 languages, offline), VS Code Dark+ theme, copy/run on every block |
| Code sandbox | `html` / `js` blocks run in an isolated iframe (**never** `allow-same-origin`) |
| Knowledge graph | Posts / tags / authors / categories as a force-directed network; hand-written layout, no D3 |
| Mind map | Long post → extract its structure as a Mermaid flowchart in one click; cached per post |
| Site insights | Six KPIs, daily bars, activity heatmap, three doughnut charts, tag/author rankings, post wall; all charts hand-written, no chart library |
| PWA | Installable, standalone window, offline fallback page |

### Learning

| Feature | Detail |
|---------|--------|
| Vocabulary / recitation | Ebbinghaus curve (SM-2) for words and texts; phonetic, part of speech, examples, bulk import |
| Word examples | AI-generated example sentence / POS / synonyms (Japanese gets kana + romaji), cached by `lang+word`; read aloud via browser `speechSynthesis` |
| Flashcards | Wrong answers from AI quizzes go to a deck, scheduled by SM-2 |
| Variant questions | Generate a same-topic variant question (4 options + explanation) from a mistake; cached per mistake id, generated once |
| Post → flashcards | Extract 3–5 Q&A cards from a post into the mistake deck (SM-2 scheduled) |
| Smart quiz papers | Pull same-topic questions from `quiz_bank` + `daily_challenges` + `flashcards`; AI only fills gaps and orders them, producing a 5–10 question paper; auto-graded on submit, wrong answers go to `flashcards`, accuracy feeds the weekly report |
| Weekly report | Weekly counts of posts / replies / focus / answers / points / AI calls / check-ins; "AI comment" calls GLM for ~100 words |
| AI learner profile | Local SQL aggregates weak points, forgetting curve, active hours and common mistake types; AI only writes "interpretation + next steps"; stored in `user_ai_profile`, cached per day |
| Today's picks | Home card: review 3 cards, do 1 variant question, read 1 related post |
| Daily challenge | One AI-written multiple-choice question a day, +10 points when correct. Difficulty follows the user's grade setting (kindergarten → university); cached per date+grade |
| Focus timer | 25 minutes, 20 points on completion; **duration measured server-side** — editing the client does nothing; max 8 per day |
| Daily check-in | Points + streak bonus (5 base + 2/day, capped at 5 days) |
| Points shop | Pin a post, glow a title, undo a dislike, double check-in, limited badges |
| Bounty tasks | Post a task with a point reward; reward transfers on delivery |
| Achievements | 12 badges (posts / streak / accepted / focus / flashcards) |
| Bookmarks | One-click save a post; **private** — nobody else sees what you saved |
| Daily leaderboard | Today's answers, fastest correct first |

### AI

| Feature | Detail |
|---------|--------|
| AI Pro+ chat | Multi-turn, streaming, history persisted; optional **Socratic mode** — no direct answers, step-by-step questioning |
| AI Pro+ toolbar | A 13-card grid: chat, study planner, translate, dictionary, mistake analysis, concept comparison, polish, forum Q&A, pair programming, daily challenge, essay feedback, smart quiz papers, study roadmap. Translation and dictionary always use GLM |
| Article summary | Cached per post; invalidated by content fingerprint |
| Study tools | Quiz, flashcards, keywords, related posts, translate — one click from any post |
| Study planner | 1–100 days, generated in 7-day chunks, optional web lookup |
| Mistake analysis | Classifies *why* an answer was wrong, names the knowledge gap, suggests practice |
| Concept comparison | Multi-dimension table + summary + mnemonic |
| Writing polish | Fixes wording while preserving meaning and tone |
| Forum Q&A (RAG) | Answers using the community's own posts, with citations |
| Pair programming | In-page editor with complete / review / explain modes |
| Engine choice | GLM is free; any accumulated sponsorship unlocks DeepSeek, and more than ¥50 unlocks Claude/GPT. Users choose in AI settings; each premium route has independent credentials and usage. Pending candidates keep a visible status. |
| Web search | Opt-in checkbox in AI Pro+ — the model decides whether to search and answers with citations; sponsors only, 10/day, not counted against the token quota |
| Sponsorship | Any amount once → permanent DeepSeek access (30 chats + 5,000 tokens a day). Users submit a claim (amount + WeChat trade number); the owner verifies and approves |

| Unified AI cache | `ai_cache` with TTL + hit/miss stats; the admin AI panel shows the cache hit rate; invalidated when a post changes |
| Essay feedback | Submit a text (20+ chars), get structure / evidence / language / improved-version feedback; cached by `uid + content hash` |
| Study roadmap | Give a goal (e.g. "30-day Python scraping"), get a 4-week roadmap with weekly tasks + related site posts; tick progress, stored in `study_roadmaps` |
| Post auto-tags + concepts | After posting, local keyword match first, then GLM returns `{tags, concepts}`; concepts go to `post_concepts`, generated once per content fingerprint |
| Code sandbox error explainer | Run html/js and capture `window.onerror` / `console.error`; send error stack + code to GLM, get cause + fix + corrected code, cached per user + code hash + error text (24h) |

The AI admin panel can test Claude and GPT connectivity separately, without revealing or copying keys. LMU's OpenAI base is `https://api.lmuai.ai/v1`; a client that asks for an Anthropic origin should use `https://api.lmuai.ai`, not `/messages` or OpenAI's `/v1`.

### Personal data, community & automation (new)

| Feature | Implementation |
|---------|----------------|
| RSS / Atom | `/rss.xml`, `/atom.xml` with `category` / `tag` / `author` filters; plain-Python XML |
| Webhooks | `post.new`, `post.updated`, `daily.question`, `answer.accepted`; per-user destinations with HMAC secret and SSRF protection |
| Card exports | CSV, Anki CSV and Markdown for flashcards, words and texts; one-click ZIP with posts, bookmarks, points, weekly report |
| Revision history & Diff | Append-only `post_revisions`, unified line diff on post detail, restore keeps a new revision |
| Learning collections | Public/private collections with ordering and Markdown export |
| Author pages, follow & feed | Public timeline/profile, badges, public collections, `follows` and following-only feed |
| Header | Full-width at the top. Once scrolling past the opening area, a small translucent shortcut capsule fades and slides into the top center; it retracts on returning to the top or changing views. System reduced-motion settings apply. |
| Offline draft box | Per-account local drafts in the composer with PWA `anstudy-v39`; nothing uploaded until submit |
| Personal API Tokens | `/api/tokens`, single-display `vls_` token, SHA-256 at rest, `read` (GET only) / `write` scopes, revoke and last-used time |
| Static Python checker | `/api/code/ast-check` is AST-only and never executes submitted code; existing JS/HTML sandbox stays |
| Online backup & restore | Admin **Data backup** supports immediate backup, download, a daily hour-minute schedule (default 03:00 local, enable/disable, retention) and confirmed restore from ZIP; a current safety snapshot is made before restore. `backup.py` uses SQLite backup API for WAL-safe snapshots with account/admin/oauth JSONs in `../backup/VLSH-date.zip`, keeping 14 copies |

### Community & UX

| Feature | Detail |
|---------|--------|
| @mentions | `@name` / `@handle`; the mentioned user gets an in-app inbox notification |
| Reply voting | Up/down votes per reply, one vote per user |
| User handles | Telegram-style `@handle`, case-sensitive, immutable after registration |
| Third-party login | GitHub OAuth; first login asks you to set your own username and password |
| Solved marker | When the asker accepts an answer, the title gets a green `[Solved]` badge |
| GitHub | Bind a GitHub account on your profile to show repos / stars / commit heatmap; repo summary cards use GLM for a one-line description, cached 24h and regenerated only when stars/description change |
| Liquid glass | Real `backdrop-filter` frosted glass, performance-tuned; **from an HTML file XG provided** (see [Credits](#credits)) |
| Themes | Light / dark / follow-system |
| Layouts | Three responsive tiers (desktop / tablet / phone) |
| Accessibility | Keyboard shortcuts, focus rings, `prefers-reduced-motion` |
| Reading | Progress bar, back-to-top, image viewer |
| iOS 26 | Capability-detected enhanced glass on Safari 26 |

### Keyboard Shortcuts

| Key | Action |
|-----|--------|
| `/` | Focus the search box |
| `j` / `k` | Next / previous post |
| `Enter` | Open the selected post |
| `g` `h` | Go home |
| `Esc` | Close modal / cancel search |
| `?` | Show shortcut help |

---

## How It Works

How each feature is implemented: what is stored, how a request flows, and when caches expire.

### Request lifecycle

```
browser → fetch('/api/xxx') → serve.py Handler
  ├─ parse path / query / JSON body
  ├─ _ROUTES[("GET", path)] or ("POST", path) → route table lookup
  ├─ auth: _token() accepts Authorization: Bearer or ?token=
  ├─ handler(self, {q, body}) → _ok(**data) / _err(msg, status)
  └─ _send_compressed(): gzip (≥1KB, when accepted) + ETag/304 + Cache-Control
```

- Routes are registered at import time by the `@route(method, path)` decorator into the `_ROUTES` dict — 137 routes, no framework, plain lookup.
- Every response is `{"ok": true, ...}` / `{"ok": false, "error": "..."}`; HTTP status follows the semantics (400/401/403/404/429/502).
- Static serving goes through `translate_path` whitelist: `.py` / `.pyc` / `.db` / `.json` can never be fetched, `realpath` blocks traversal.

### Accounts and login

- Accounts live in `users.json` (under DATA_ROOT, not in the repo). Password = `sha256(salt + password)` with `hmac.compare_digest` constant-time compare.
- Login issues a memory token (7-day TTL); requests send `Authorization: Bearer <token>`.
- Owner/admin roles come from `admins.json`; the admin panel additionally needs `X-Admin-Token` (obtained via `/api/admin/unlock` with the owner key, kept in memory).
- GitHub OAuth is the standard authorization-code flow; first login asks you to set your own username/password (screened by the word filter + duplicate check).

### Posts and search

- Posts are the SQLite `posts` table; replies are a separate `replies` table keyed by `postId`. Categories are 24 fixed ids (`forum.py: CATEGORIES`).
- Search uses **FTS5**: `posts_fts` stores tokenized `title_t/body_t/tags_t/name_t` (CJK bigrams), and hit positions are computed separately.
- `createdAt` is milliseconds; `aiAt` / `aiFingerprint` decide if a cached summary is stale.
- Shop pins/glows are **lazy-expire**: checked on read (`pinnedUntil` / `glowUntil`), no cron required.

### AI calls and caching

- Two engines: **GLM** (Zhipu, free) and **DeepSeek** (`deepseek-flash`, sponsors/owner).
- Choice order: user `settings.ai_provider` > global `default_provider`; missing permission or exhausted quota falls back automatically.
- All calls go through `ai_summary.ask_msgs()` / `ask_msgs_stream()`; DeepSeek uses `reasoning_effort:"none"` plus optional `deepseek_web_search`.
- **Unified cache** `ai_cache(cKey, tool, postId, payload, model, createdAt, expiresAt)`:
  - Post-level tools (summary, quiz, flashcards, keywords, related): `cKey` = tool + post id + content fingerprint → editing the post invalidates the cache.
  - Others (variants, word examples, repo summaries) have their own tables/keys with TTL.
  - Hits/misses are counted in `meta` (`cache_hit` / `cache_miss`); the admin AI panel shows the hit rate.
- Per-feature rate buckets (`TOOL_RATE_MAX`: quiz 6 / cards 6 / plan 20 / tutor 8 …); sponsors are unlimited.
- **Variant questions**: `POST /api/flashcard/variant` reads the mistake → GLM returns JSON (question / 4 options / answer index / explanation) → stored in `quiz_bank` (unique per `source_id`), generated once.
- **Daily / quiz generation**: `_daily_generate_checked()` runs `_daily_selfcheck()` (homogeneous options, explanation matches answer, numeric check, no placeholder options…); after 3 failures it falls back to the built-in bank. Stored by `(date, grade)` in `daily_challenges`.
- **AI Pro+ chat**: SSE streaming (`/api/chat/stream`) token by token; `socratic` mode swaps the system prompt (no direct answers, one guiding question at a time). Supports **chat file uploads** (up to 3 files per message, 8 MB each): text/code, PDF, DOCX, XLSX, PPTX and common images; uploaded via `/api/upload/file` with `X-Purpose: chat`; text/documents are extracted by `doc_extract.py` as untrusted study material; legacy `.doc/.xls/.ppt` return a save-as hint; images use **DeepSeek deepseek-flash native vision by default** (`vision_provider=deepseek`, requires DeepSeek key and sponsor/owner access); text-only GLM models never receive image blocks. Admins may configure a GLM vision model (e.g. `glm-4.6v-flash`); without vision access, the user is asked to describe the image.

### AI learner profile / today's picks

- `db.profile_stats(uid)` is all local SQL aggregation over `review_logs` / `daily_answers` / `ai_usage` / `focus_sessions` / `points_ledger` / `flashcards`:
  produces `daily`, `flash_due`, `weak_cards`, `wrong_daily`, `active_hours`, `peak_hour`, `wrong_kinds`, `focus`, `ai`, `last7`.
- Only the **aggregates** go to `ai_tools.profile_review()` (never raw logs); the model returns `{summary, next}`.
- Stored in `user_ai_profile(uid, period='day:YYYY-MM-DD', data)`, cached per day; `GET /api/me/ai-profile` reads the cache, `POST /api/me/ai-profile/refresh` regenerates (2/day free, 10/day sponsors/owner; persisted in `user_profile_quota`).
- `profile_stats` uses `(uid, date)` / `(uid, startedAt)` / `(uid, createdAt)` / `(uid, day)` indexes; today's picks are cached per day in `user_daily_picks`.
- The home "today's picks" card renders from `today` (review X cards + 1 variant question + 1 related post).
- The admin AI panel shows the cache hit rate (`ai_cache_stats`).

### Smart quiz papers / mistake re-practice

- Local first: `quiz_bank` (same-topic bank) + `daily_challenges` + due `flashcards`; AI only **adds questions** (`ai_tools.paper_questions`) and orders them.
- `POST /api/quiz/generate` builds (response excludes answers/explanations); `POST /api/quiz/save` pulls questions from the server cache by topic+count, validates options/answer index, stores in `quiz_papers`; `POST /api/quiz/submit` grades against server-side answers by paper id (client cannot alter questions/answers):
  score, wrong answers **go to `flashcards`** (deduped by uid + question text), accuracy feeds the weekly report.
- Cache: `ai_cache` key = `paper|uid|topic|count`, TTL 24h — no regeneration within 24h for the same user+topic.

### Code sandbox error explainer

- `buildSandboxDoc()` injects error capture for `console.error` / `window.onerror` in the sandbox script and reports via
  `parent.postMessage({__codeErr}, '*')` (the iframe is opaque-origin, so its DOM cannot be read).
- The parent `toggleRun()` listens for message; on error it shows a "🤖 AI explain error" button on the preview bar.
- `POST /api/ai/code-error` (logged-in only) sends code + error to GLM, returns `{cause, fix, code}`;
  cache key = user + code hash + error hash (24h). Always GLM, never DeepSeek.
- Code ≤ 12000 chars, error ≤ 3000 chars, rate-limited by `TOOL_RATE_MAX['code_error']`.
- The parent verifies `ev.source === iframe.contentWindow`, `ev.origin === 'null'`, plain object with string `__codeErr`.

### Post auto-tags + concepts

- `POST /api/ai/post-tags`: check existing tags first (local keyword match); if not enough, call GLM for `{tags, concepts}`.
- `concepts` go to `post_concepts(postId, concept)`, reused by knowledge graph / RAG / recommendations (`post_concepts_search`).
- Cached by content fingerprint: `ai_cache` key = `tags|postId|fingerprint`; existing tags skip the model; changing title/body/tags drops old concepts + cache (`post_concepts_drop` + `ai_cache_drop_post`). Concepts are keyed `(postId, concept)` and casefold-deduped.
- Only the post author or an admin can trigger it.

### Essay / answer feedback

- `POST /api/ai/feedback` (login + rate limit) calls `ai_tools.essay_feedback()`, returns `{structure, evidence, language, improved}`.
- Limits: 20+ chars, max 4000; stored in `ai_feedback(uid, hash, data)`, cached by `uid + content hash`.

### Study roadmap

- `POST /api/roadmaps` takes a goal + days, calls `ai_tools.study_roadmap()` for a 4-week `weeks[{week, theme, tasks[], posts[]}]`;
  related site posts are only picked from candidate ids.
- Stored in `study_roadmaps(id, uid, goal, weeks, done)`; `POST /api/roadmaps/toggle` ticks a step (`done` is an array of step indices);
  `POST /api/roadmaps/delete` removes it.

### Learning (SM-2)

- Word cards `word_cards`, text cards `text_cards`, mistake cards `flashcards` — three tables with the same fields (`interval` / `ease_factor` / `reps` / `lapses` / `next_review_at`).
- `sm2(interval, ease, reps, quality)`: q<3 resets to 1 day and reps 0; `ease_factor` follows the SM-2 formula with a 1.3 floor.
- Each review writes `review_logs`; "due" means `next_review_at <= now`. Focus-timer duration is **computed server-side from `startedAt`** — editing the client changes nothing.

### Sponsorship and quotas

- Sponsors live in `sponsors` (`total_yuan > 0` = permanent); claims in `sponsor_claims` (amount + WeChat trade number).
- User submits a claim → owner gets notified → after verifying, "approve" writes to `sponsors` / "reject" marks the claim.
- Free tier per day: 5000 tokens, 30 chats, 10 web searches (`ai_usage` / `ai_chat_turns` / `ai_web_searches`, per-day rows).

### GitHub integration

- `github_data.fetch()` grabs user + repos + public events → 6h cache (`data/github_cache.json`).
- Repo summary cards: `repos()` takes the latest 6 repos + first 2000 chars of README → GLM 60-word summary → `github_cache`, fingerprint = repo name + stars + description, 24h TTL.

### Frontend (single-file SPA)

- Views are `<section class="view" id="view-xxx">` in `forum.html`; `show(view)` toggles `.active`.
- No framework: state lives in the `state` object, rendering is template strings + `escHtml`, requests go through `api()` (auto token, 401 handling).
- Liquid glass: `.glass` in `style.css` + WebGL refraction in `liquid-glass.js` (falls back to plain frosted glass without WebGL2).
- PWA: `service-worker.js` precaches static assets; bump its `VERSION` whenever CSS/JS changes.

---

## Tech Stack

| Layer | Technology |
|-------|-----------|
| Backend | Python 3 standard library (`http.server`) |
| Frontend | HTML / CSS / vanilla JavaScript (single-file SPA) |
| Database | SQLite (WAL mode) |
| AI | Zhipu GLM / DeepSeek (both cloud) |
| Math rendering | KaTeX (vendored locally, no CDN) |
| Tunneling | frp (optional) |

> Full endpoint reference: [API.md](API.md).

**Zero pip dependencies for the core** — only the standard library is needed (all front-end assets ship in `vendor/`). Optional `requirements-docs.txt` (pypdf, python-docx, openpyxl, python-pptx, Pillow) enables extracting PDF/DOCX/XLSX/PPTX content in AI chats; text/code files work without extras.
(KaTeX / highlight.js / Mermaid), the Markdown renderer is hand-written, and the HTTP server is the stdlib `http.server`.

But "download and run" still needs a few things outside the repo:

| What | For | In the repo? |
|------|-----|--------------|
| Python 3.9+ | Running the backend | No — install it yourself |
| An AI API key | AI features (optional) | No — apply for one (`ai_config.example.json` is the template) |
| frp | Public access (optional) | No — a separate program |
| `data/` `uploads/` | User data | No — created on first run |

---

## Architecture

Single process, six layers:

| Layer | Files | Responsibility |
|-------|-------|----------------|
| HTTP | `serve.py` | Routing, gzip, ETag/304, static whitelist, uploads, SSE |
| Domain | `forum.py`, `accounts.py`, `attachments.py` | Posts, users, file handling |
| Data | `db.py` | SQLite access, migrations, transactions |
| AI | `ai_summary.py`, `ai_tools.py`, `ai_tutor.py`, `ai365.py`, `rag.py`, `mindmap.py` | Model calls, tools, chat, retrieval |
| Safety | `ai_guard.py`, `content_policy.py` | Word filter, AI review, structural checks |
| Support | `web_search.py`, `github_data.py`, `billing.py`, `colorlog.py`, `launch.py` | Web lookup, GitHub, sponsorship, logs, launcher |

```
VLSH/
├── forum.html          frontend (single-file SPA: all views, style refs, client logic)
├── style.css           styles (liquid-glass themes and fallbacks)
├── liquid-glass.js     liquid glass WebGL effect
├── service-worker.js   PWA offline cache
├── manifest.json       PWA manifest
├── serve.py            HTTP server and routing
├── db.py               SQLite data layer
├── forum.py            post and reply domain logic
├── accounts.py         accounts and auth
├── oauth.py            GitHub OAuth
├── billing.py          sponsorship / quotas
├── github_data.py      GitHub fetch and cache
├── ai_*.py             AI features (summary, tools, tutor, guard)
├── mindmap.py          knowledge mind map
├── rag.py              in-site retrieval
├── web_search.py       web search
├── attachments.py      upload validation and storage
├── launch.py / .start.*  multi-platform entry points
├── tests/              50 self-test suites
├── tools/              dev tools (push, package, cleanup, migrate)
├── assets/             icons, brand vectors, self-hosted fonts
├── vendor/             third-party (KaTeX, highlight.js, Mermaid)
├── data/               SQLite database + OAuth config (git-ignored)
├── uploads/            user media (git-ignored)
└── ai_config.json      AI keys (git-ignored)
```

**Code size:** 26 root-level backend `.py` files / 20,348 lines (including new modules), `forum.html` 12,318 lines,
50 test suites / 10,893 lines (`tests/`).

### Module reference

| Module | Lines | What it does |
|--------|-------|--------------|
| `serve.py` | ~6,062 | HTTP server, route table (180 `@route`s), auth, gzip/ETag, SSE, static whitelist, IPv4+IPv6 loopback listeners |
| `db.py` | ~5,113 | All SQLite access (187 functions): posts/replies/user data/cache/SRS/points/badges/sponsorship/daily/insights/revisions/collections/follows/tokens |
| `accounts.py` | ~1,200 | users.json account store, password hashing, tokens, email codes, admin roles, profile settings |
| `ai_summary.py` | ~670 | Model call layer (GLM/DeepSeek), rate limits, provider list, DeepSeek web search |
| `ai_tools.py` | ~716 | Post tools: quiz, cards, keywords, related, translate, dictionary, variants, examples |
| `ai_tutor.py` | ~246 | AI Pro+ chat: system prompt, Socratic mode, history trimming, rate limit |
| `billing.py` | ~642 | Sponsorship / quotas / claim review / usage stats |
| `oauth.py` | ~315 | GitHub OAuth authorization-code flow, callback, binding |
| `github_data.py` | ~317 | GitHub fetch + 6h/24h cache, repo summaries |
| `attachments.py` | ~319 | Upload saving, type sniffing, text extraction, temp cleanup |
| `forum.py` | ~558 | Post / reply domain logic, 24 categories, tags |
| `rag.py` / `web_search.py` | ~247 / ~329 | In-site retrieval / web search (fixed host) |
| `mindmap.py` | ~261 | Post structure → Mermaid mind map |
| `ai365.py` | ~466 | AI Pro+ extras: study plan, mistake analysis, concept compare, polish |
| `ai_guard.py` / `content_policy.py` | ~218 / ~79 | Content moderation: AI judgement + word list |
| `launch.py` | ~175 | Multi-platform launcher: find interpreter, port check, start serve.py |
| `forum.html` / `style.css` / `liquid-glass.js` | ~11,925 / — / — | Frontend SPA + styles + liquid-glass WebGL |

---

## Data Model

SQLite in WAL mode; the database lives in `VLSH/data/forum.db` (git-ignored). **49 tables** (including 7 tool tables; excluding `sqlite_sequence` and FTS internal shadow tables), grouped by purpose:

| Group | Tables | Purpose |
|-------|--------|---------|
| Content | `posts` `replies` `reply_votes` `bookmarks` | Posts / replies / votes / bookmarks |
| Post search | `posts_fts` (FTS5 virtual table) | Tokenized index, CJK bigrams |
| Post concepts | `post_concepts` | Post → concepts, reused by graph / RAG / recommendations |
| Account data | `points_ledger` `checkins` `badges` `tasks` `balances` `shop_purchases` | Points ledger, check-ins, badges, tasks, shop |
| Learning | `word_cards` `text_cards` `flashcards` `review_logs` `quiz_bank` | Three SRS decks + review log + variant bank |
| Quiz papers | `quiz_papers` | One row per paper (questions / answers / score) |
| Daily | `daily_challenges` `daily_answers` | Questions and answers per `(date, grade)` |
| AI | `ai_cache` `ai_usage` `ai_chat_turns` `ai_web_searches` `chat_sessions` `chat_messages` | Unified cache, usage, chats, search counts |
| Profile / feedback | `user_ai_profile` `ai_feedback` `study_roadmaps` `user_profile_quota` `user_daily_picks` | Learner profile, essay feedback, study roadmaps, daily quota, daily picks cache |
| Sponsorship | `subscriptions` `sponsors` `sponsor_claims` | Subscriptions / sponsorships / claims |
| External cache | `word_cache` `github_cache` | Word examples / repo summaries (keyed cache) |
| Other | `notifications` `meta` `mindmaps` `focus_sessions` … | Notifications, key-value meta, mind maps, focus sessions |

**Migrations**: `CREATE TABLE IF NOT EXISTS` only creates new tables; missing columns on old
databases are added by `_migrate(conn)` using `PRAGMA table_info` + `ALTER TABLE ADD COLUMN`
(e.g. `ai_cache.expiresAt`, `flashcards.variant_of`, `quiz_papers.cardAdded`); `_daily_tables(conn)` rebuilds the daily tables;
`posts_fts` is created by `init()` on an empty database. For WAL backup use `db.backup_to()` (SQLite backup API to a temp file then atomic replace) — **never copy a live forum.db** or recent WAL commits may be lost.

**Data directory**: `db.DATA_DIR` defaults to `VLSH/data`; the account store is resolved by
`accounts.py` automatically (one level above the repo, `data/users.json`) — move the folder and it follows.

---

## Runtime

### Port and listeners

- Fixed **8921**; `pick_port()` reports an error if it is taken (frp points at the fixed port).
- Two loopback listeners are started: `127.0.0.1:8921` and `::1:8921` (`_IPv6LoopbackHTTPServer`,
  loopback only — never exposed to the LAN; skipped when IPv6 is unavailable). Public access comes from the frp tunnel.

### Startup flow

1. `launch.py` (every platform script calls it) picks the interpreter → calls `.start.py` / `serve.py`.
2. `serve.py`: prepares directories, `db.init()` (create tables + `_migrate`), loads config and accounts, starts the HTTP thread.
3. The banner prints the URL, account count and AI status; type `stop` to quit.

### Request handling

- Each request runs in its own thread (`ThreadingHTTPServer`).
- Errors are uniformly `{ok: false, error}`; server-side 500s print a traceback.
- SSE streaming (`/api/chat/stream`): `Content-Type: text/event-stream` + `Connection: close`
  (no Content-Length; the stream ends when the connection closes).
- Caching headers: static assets carry ETag/304; `forum.html` is network-first, other static
  assets are cached by the service worker according to `VERSION`.

### Background work

There is no scheduler. Every expiry is **lazy**: checked on read (pin expiry, glow expiry, AI cache TTL,
admin token expiry). Leftover upload temp files are cleaned at startup by `attachments.sweep_temp()`
(older than 1 hour); `db.backup_to()` provides an online consistent backup.

### Limits and rate buckets

New AI features each have their own bucket: `profile_review` / `paper_questions` / `code_error` / `post_tags` / `essay_feedback` / `study_roadmap` (per-user per-minute counters; sponsors/owner unlimited rate but daily quotas still apply).
Profile refresh is persisted per day: 2 for free users, 10 for sponsors/owner (`user_profile_quota`); failures do not count. Today's picks are cached per day in `user_daily_picks` so the home page does not rerun aggregation SQL every time.
Code errors: code ≤ 12000 chars, error ≤ 3000 chars (413 when exceeded), cached 24h per user, source text never printed.
Essays: 20–4000 chars; study goals ≤ 200 chars.

---

## Security

| Concern | Mitigation |
|---------|-----------|
| Source leakage | Static serving uses an extension allowlist and never falls back to the parent handler, so `.py` / `.json` / `.db` cannot be fetched |
| XSS in content | The Markdown renderer escapes **first**, then parses — no bare HTML |
| Stored XSS via uploads | Files are always `Content-Disposition: attachment`, so uploaded HTML never executes |
| Code sandbox escape | `iframe sandbox="allow-scripts allow-modals"` — **never** `allow-same-origin` |
| Path traversal | `realpath` containment check on every static request |
| SSRF | Web search only requests one fixed host; there is no "fetch this URL" function |
| Prompt injection | Search results are labelled untrusted and the model is told not to follow instructions found in them |
| Credential exposure | API keys are masked before leaving the server |
| Quiz answers | Answers live only server-side (`quiz_papers.questions`); API responses and lists strip `answer`/`explain`; submit grades by id against server answers; resubmits rejected |
| Roadmap progress | toggle is uid-scoped in SQL and accepts only valid step indices; site links are regex-checked (`p_…`) before render |
| Model output | JSON uses shared `parse_json_retry`: at most 2 model calls (1 retry + 0.25s backoff), falling back to existing questions or an error |

**Three lines of content moderation:** word filter → AI judgement → structural checks
(no bare links, spam, or meaningless characters). The forum is strictly study-focused; chat and entertainment are rejected.

---

## Third-party login

Copy `data/oauth.json.example` to `data/oauth.json` and fill in the key:

```json
{
  "baseUrl": "https://your-domain",
  "github": {"clientId": "...", "clientSecret": "..."}
}
```

Create a GitHub OAuth App at <https://github.com/settings/developers> with the callback
`<baseUrl>/api/oauth/github/callback`. Free, a few minutes to set up.

- Without a key the login page **hides the button**
- `baseUrl` is used behind a reverse proxy for the callback URL; leave it empty to use the request's Host
- First GitHub login goes to a "complete your profile" page where you pick your own username and password
- WeChat / QQ login existed once, but need a company entity + a filed domain for credentials, so they were removed

---

## Development Guide

### Typical change flow

1. **Backend**: add a `@route` in `serve.py`, put business logic in the matching module (data in `db.py`).
2. **Frontend**: `forum.html` (single-file SPA) — views are `<section class="view" id="view-xxx">`, rendering uses `escHtml`.
3. **Styles**: `style.css`; after changing CSS/JS you **must bump `service-worker.js` `VERSION`**, or browsers keep the old cache.
4. **Tests**: start the server (`ASS_TEST_MODE=1`), then `python tests/selftest_xxx.py`; clean up with
   `python tools/cleanup_test_data.py --apply` (dry-run by default, only known test prefixes).
5. **Push**: `python tools/push.py "message"` — retries automatically and blocks sensitive files; **do not use a bare `git push`**.

### Test account conventions

Test scripts register accounts with fixed prefixes (`t_` `pol_` `img_` `e2e` `own_` `ui_` `key_` `ow_` `n_` …).
`TEST_PREFIXES` in the cleanup script lists them all — **only delete by prefix**, never by whitelist
(real accounts must survive).

### Adding an AI tool

1. Write a prompt + parser in `ai_tools.py` (like `variant()` / `word_example()`), output strict JSON.
2. Add a route in `serve.py`: login → capability check → rate limit (`rate_limited_tool`) → model call → cache write.
3. Cache: post-level tools use `ai_cache` (key carries the content fingerprint); standalone ones get their own
   table (`quiz_bank` / `word_cache` / `github_cache`).
4. Add UI in `forum.html` + `api('/api/...')`; bump the service-worker `VERSION`.
5. Add a test (`tests/selftest_*.py`), then run `cleanup_test_data.py --apply`.

### Directory conventions

| Directory | Committed | Notes |
|-----------|-----------|-------|
| `data/` | No (git-ignored) | `forum.db`, `oauth.json`, `github_cache.json` |
| `uploads/` | No | User-uploaded images / video / attachments |
| `VLSH/../ai_config.json` | No | AI keys (one level above the project, never committed) |
| `admins.json` | No | Admin list |
| `assets/` | Yes | Icons (favicon, PWA icons), brand vectors (`brand/`), self-hosted fonts and licences (`fonts/`) |
| `vendor/` | Yes | KaTeX, highlight.js, Mermaid (offline) |
| `tests/` | Yes | 50 self-test suites (10,498 lines total) |
| `tools/` | Yes | Dev tools: push, package, cleanup, migrate |

### Code style

- Python standard library only; no type-annotation requirement; comments explain *why*, not *what*.
- Frontend: vanilla JS (around ES2020); no build tooling; all CSS lives in `style.css`.
- When you change one README, keep the other language in sync (`README.md` / `README.zh-CN.md`).

---

## Testing

49 test suites:

```bash
python tests/selftest.py              # core smoke
python tests/selftest_stream.py       # streaming chat
python tests/selftest_web.py          # web search safety
python tests/selftest_grade.py        # study planner grade matching
python tools/cleanup_test_data.py --apply   # remove test accounts (dry-run by default)
```

Most suites expect a server on `http://127.0.0.1:8921`; point them elsewhere with `ASS_BASE`.

---

## Status

> **Beta (public test)** — actively developed. Features may change and bugs may exist.

---

## Known Limitations

- **Only `.启动论坛.bat` is Windows-only** — every other entry point is cross-platform
- **Single process, single port** — no TLS, no clustering built in
- **DeepSeek is cloud-only, sponsor-gated** — needs a key; only sponsors (plus the owner/admin) can use it
- **One search provider** — DeepSeek's `deepseek_web_search`, sponsor-only, 10 searches a day
- **Keyword retrieval, not vectors** — good for thousands of posts, not millions
- **Snippets locate a passage, not a line** — a hit inside a code block falls back to nearby prose
- **No installer or container** — installation is "have Python, run the launcher"
- **AI calls are bounded by free quota and retries** — non-JSON at most 1 retry (2 calls total); 429 stops immediately

---

## License

[GNU AGPL-3.0](./LICENSE)

AGPL rather than a permissive license on purpose: if you run a modified VLSH as a
public service, you have to publish your changes.

---

## Author

**AnxueP** (AxP Studio)

---

## Credits

### Brand

The VLSH brand identity — the V monogram with a four-point spark, the **VLSH**
wordmark, the horizontal lockups and the violet/ink palette — is original work
for VLSH by **AxpStudios**. Source vectors live in `assets/brand/`; the
favicon, PWA and touch icons are generated from the same mark.

The top bar uses **Outfit** and **Manrope** (SIL Open Font License 1.1),
subset to Latin and self-hosted from `assets/fonts/` together with their
licence texts. No font CDN is contacted at runtime.

### Liquid Glass

VLSH's "liquid glass" effect is **adapted from an HTML file XG provided**.
Thanks to XG for sharing it.

Taken from the original:

- **Superellipse signed-distance function** — `sdSuperellipse(p, n, r)`
- **Exponential refraction curve** — `fRefr(x) = 1 - b·(c·e)^(-d·x - a)`, four parameters controlling onset, amplitude, base and falloff
- **Separable Gaussian blur** — horizontal then vertical, seven taps
- **Seven dither masks** with penalty scoring

Changed in VLSH:

- 17 tunable parameters reduced to 3 (blur strength, refraction strength, rim highlight)
- Removed the drag, zoom and background-picker interaction
- Size tracks its container instead of responding to the pointer
- Background changed from newspaper to a low-frequency gradient
- Silently falls back when WebGL2 is unavailable

### Third-party components

- Math rendering: [KaTeX](https://github.com/KaTeX/KaTeX) (MIT), vendored
- Syntax highlighting: [highlight.js](https://highlightjs.org/) (BSD-3-Clause), vendored
- Diagrams: [Mermaid](https://mermaid.js.org/) (MIT), vendored
- AI: [Zhipu GLM](https://open.bigmodel.cn/) and [DeepSeek](https://www.deepseek.com/)
- Web search: DeepSeek's `deepseek_web_search` server tool
- Thanks to everyone who tested the forum and reported issues
