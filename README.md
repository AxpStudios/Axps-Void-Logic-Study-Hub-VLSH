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
- [Tech Stack](#tech-stack)
- [Architecture](#architecture)
- [Security](#security)
- [Third-party login](#third-party-login)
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
| `default_provider` | `glm` (free) or `deepseek` (sponsors only) |
| `api_key` / `base_url` / `models` / `timeout` | Zhipu GLM |
| `ds_api_key` / `ds_base_url` / `ds_model` / `ds_timeout` | DeepSeek (`deepseek-flash`) |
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
| Weekly report | Weekly counts of posts / replies / focus / answers / points / AI calls / check-ins; "AI comment" calls GLM for ~100 words |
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
| AI Pro+ toolbar | A 10-card grid: chat, study planner, translate, dictionary, mistake analysis, concept comparison, polish, forum Q&A, pair programming, daily challenge. Translation and dictionary always use GLM |
| Article summary | Cached per post; invalidated by content fingerprint |
| Study tools | Quiz, flashcards, keywords, related posts, translate — one click from any post |
| Study planner | 1–100 days, generated in 7-day chunks, optional web lookup |
| Mistake analysis | Classifies *why* an answer was wrong, names the knowledge gap, suggests practice |
| Concept comparison | Multi-dimension table + summary + mnemonic |
| Writing polish | Fixes wording while preserving meaning and tone |
| Forum Q&A (RAG) | Answers using the community's own posts, with citations |
| Pair programming | In-page editor with complete / review / explain modes |
| Engine choice | Per-user switch between GLM (free) and DeepSeek (sponsors / owner); auto-fallback when one is down |
| Web search | Opt-in checkbox in AI Pro+ — the model decides whether to search and answers with citations; sponsors only, 10/day, not counted against the token quota |
| Sponsorship | Any amount once → permanent DeepSeek access (30 chats + 5,000 tokens a day). Users submit a claim (amount + WeChat trade number); the owner verifies and approves |
| Unified AI cache | `ai_cache` with TTL + hit/miss stats; the admin AI panel shows the cache hit rate; invalidated when a post changes |

### Community & UX

| Feature | Detail |
|---------|--------|
| @mentions | `@name` / `@handle`; the mentioned user gets an in-app inbox notification |
| Reply voting | Up/down votes per reply, one vote per user |
| User handles | Telegram-style `@handle`, case-sensitive, immutable after registration |
| Third-party login | GitHub OAuth; first login asks you to set your own username and password |
| Solved marker | When the asker accepts an answer, the title gets a green `[Solved]` badge |
| GitHub | Bind a GitHub account on your profile to show repos / stars / commit heatmap; repo summary cards use GLM for a one-line description, cached 24h and regenerated only when stars/description change |
| Liquid glass | Real `backdrop-filter` frosted glass, performance-tuned; **from a small script XG sent** (see [Credits](#credits)) |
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

**Zero pip dependencies** — nothing to `pip install`. All front-end assets ship in `vendor/`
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
├── tests/              45 self-test suites
├── tools/              dev tools (push, package, cleanup, migrate)
├── assets/             icons
├── vendor/             third-party (KaTeX, highlight.js, Mermaid)
├── data/               SQLite database + OAuth config (git-ignored)
├── uploads/            user media (git-ignored)
└── ai_config.json      AI keys (git-ignored)
```

**Code size:** 19 backend files / 16,436 lines, `forum.html` 11,345 lines,
45 test suites / 10,147 lines.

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

## Testing

45 test suites, 2,243 assertions:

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

### Liquid Glass

VLSH's "liquid glass" effect is **adapted from a small script XG sent to the
author directly** — not from the Void-Craft-Launcher (VCL) project. Thanks to XG
for sharing it.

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
