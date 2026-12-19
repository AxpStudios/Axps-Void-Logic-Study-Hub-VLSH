# VLSH

**English** | [简体中文](./README.zh-CN.md)

A self-hosted study forum with AI built in.

Built with **Python stdlib + vanilla JavaScript**. No framework, no build step, no external database.

Currently in **Beta**.

---

## Layout

```
VLSH/
├── forum.html              frontend (single-file SPA)
├── manifest.json           PWA manifest
├── service-worker.js       PWA offline cache
├── launch.py               launcher (every platform script calls it)
├── .启动论坛.bat             Windows double-click
├── .start.sh / .start.ps1  CLI launchers (bash / PowerShell)
├── .启动论坛.command         macOS double-click
├── .start.py               cross-platform self-check + launch
├── serve.py                HTTP server (routes, SSE, static files)
├── db.py                   SQLite data layer
├── accounts.py             accounts (JSON storage)
├── oauth.py                OAuth login (GitHub)
├── forum.py                posts / replies
├── ai_*.py                 AI features (summary, quiz, tutor, guard)
├── attachments.py          attachment parsing
├── web_search.py / rag.py  web search / in-site retrieval
├── colorlog.py             coloured terminal output
├── content_policy.py       content policy
├── tests/                  45 self-test suites, 2,243 assertions
├── tools/                  dev tools (push, package, cleanup, migrate)
├── assets/                 icons
└── vendor/                 third-party (KaTeX, highlight.js, Mermaid)
```

Running the tests (server must be up first):

```bash
python tests/selftest.py            # smoke
python tests/selftest_markdown.py   # one suite
```

## Table of Contents

- [Tech Stack](#tech-stack)
- [Features](#features)
- [Architecture](#architecture)
- [Quick Start](#quick-start)
- [Configuration](#configuration)
- [Security](#security)
- [Third-party login](#third-party-login)
- [Testing](#testing)
- [API reference](API.md)
- [Status](#status)
- [Known Limitations](#known-limitations)
- [License](#license)
- [Author](#author)
- [Credits](#credits)

---

## Tech Stack

| Layer | Technology |
|-------|-----------|
| Backend | Python 3 standard library (`http.server`) |
| Frontend | HTML / CSS / vanilla JavaScript (single-file SPA) |
| Database | SQLite (WAL mode) |
| AI | Zhipu GLM (cloud) or DeepSeek (cloud) |
| Math rendering | KaTeX (vendored locally, no CDN) |
| Reverse proxy | frp (optional, for public access) |

**Zero pip dependencies** — nothing to `pip install`. The front-end assets all ship in the repo: KaTeX, highlight.js and Mermaid live under `vendor/` with no CDN, the Markdown renderer is hand-written, and the HTTP server is the standard library's `http.server`.

That is not the same as "download and run", though. Outside the repo you still need:

| What | For | In the repo? |
|------|-----|--------------|
| Python 3.9+ | Running the backend | No — install it yourself |
| An AI API key | AI features (optional) | No — apply for one. `ai_config.example.json` is the template |
| frp | Public access (optional) | No — a separate program you configure yourself |
| `data/` `uploads/` | User data | No — created on first run |

---

## Features

### Forum

| Feature | Detail |
|---------|--------|
| Posts & replies | Title, body, category, up to 6 tags, threaded replies |
| Categories | 24 across general, sciences and humanities |
| Search | Full-text over title, body, tags and author, plus category/tag/author filters and 3 sort modes. Snippets are cut around the match, not from the top of the post, and each card reports where it hit (title / body ×N / inside a code block) |
| Images | Up to 9 per post, 5 MB each. Paste, drag-drop, or pick. Type detected from file header |
| Video | One per post, up to 80 MB, streamed upload with real progress |
| Attachments | Up to 6 files, 25 MB each. Text files are extracted and fed to the AI tools |
| Markdown | Headings, bold, lists, tables, quotes, links — hand-written renderer, XSS-safe by escaping first |
| LaTeX | Inline `$…$` and block `$$…$$` via locally vendored KaTeX |
| Installable (PWA) | Add to home screen, standalone window, offline fallback page |
| Diagrams | Write a ```mermaid block, rendered to an SVG flowchart / sequence diagram |
| Vocabulary / recitation | Ebbinghaus curve (SM-2) for words and texts, bulk import, phonetic + examples |
| Flashcard SRS | Sent wrong answers from AI quizzes to a deck, scheduled by SM-2 |
| Achievements | 12 badges (posts / streak / accepted / focus / flashcards) |
| Points shop | Pin a post, glow a title, undo a dislike, double check-in, limited badges |
| Full-text search | SQLite FTS5 with CJK bigram tokenising, hits highlighted |
| Search snippets | Snippets are cut around the match with a leading ellipsis, not from the top of the post. Each card states where it hit: **title** / **body xN** / **inside a code block · open to view** |
| Syntax highlighting | Bundled highlight.js 11 (36 languages, offline), dark theme with VS Code Dark+ colors, copy / run on every block |
| Code sandbox | `html` / `js` blocks get a **Run** button that renders in an isolated iframe |
| Knowledge graph | Posts, tags, authors and categories as a force-directed network. Hand-written layout, no D3 |
| Mind map | Long post? Pull its structure out as a Mermaid flowchart in one click. Cached per post |

### AI

| Feature | Detail |
|---------|--------|
| AI Pro+ chat | Multi-turn, streaming (tokens appear as they arrive), history persisted |
| Article summary | Cached per post, invalidated by content fingerprint |
| Study tools | Quiz, flashcards, keywords, related posts, translate — one click from any post |
| AI Pro+ toolbar | A card grid of 10 tools: chat, study planner, translate, dictionary, mistake analysis, concept comparison, polish, forum Q&A, pair programming, daily challenge. Translation and dictionary always use GLM |
| Study planner | 1–100 days, generated in 7-day chunks, optional web search |
| Mistake analysis | Classifies *why* an answer was wrong, names the knowledge gap, suggests practice |
| Concept comparison | Multi-dimension table with summary and mnemonic |
| Writing polish | Fixes wording while preserving meaning and tone |
| Forum Q&A (RAG) | Answers using your own community's posts, with citations |
| Engine choice | Per-user switch between GLM (free) and DeepSeek (for sponsors / the owner); auto-fallback if one is down |
| Pair programming | In-page editor with three modes: **complete** (keep writing), **review** (find logic errors and leaks), **explain** |
| Daily challenge | One AI-written multiple-choice question a day, +10 points when correct. Difficulty follows the user's grade setting (kindergarten → university); cached per date and grade |
| Web search | Opt-in checkbox in AI Pro+ — the model decides whether to search and answers with citations. Sponsor-only, 10 a day, doesn't count against the token quota |
| Sponsorship | Sponsor any amount once → permanent DeepSeek access (30 chats + 5,000 tokens a day). Users submit a payment claim (amount + WeChat trade number); the owner verifies it against WeChat and approves. The owner/admin is unlimited |

### Community

| Feature | Detail |
|---------|--------|
| @mentions | Type `@name` or `@handle`; the mentioned user gets an in-app inbox notification |
| Reply voting | Up/down votes per reply, one vote per user, switchable |
| Daily check-in | Points with streak bonus (5 base + 2/day, capped at 5 days) |
| Bounty points | Post a task with a point reward; reward transfers on delivery |
| User handles | Telegram-style `@handle`, case-sensitive, immutable after registration |
| Solved marker | Post as a question; when the asker accepts an answer, the title gets a green [Solved] badge — easy to find later |
| Focus timer | Pomodoro: 25 minutes, 20 points on completion. **Duration is measured server-side** — editing the client does nothing; capped at 8 per day |
| Bookmarks | One-click save any post to a personal collection; revisit it from your profile. **Private** — nobody else sees what you saved |
| GitHub | Bind a GitHub account on your profile to show repos, stars and a commit heatmap. Cached 6h so it does not burn the API quota |
| Daily leaderboard | Everyone who answered today, fastest correct answer first |

### UX

| Feature | Detail |
|---------|--------|
| Liquid glass | Frosted glass with real `backdrop-filter`, tuned for performance |
| Themes | Light / dark / follow-system |
| Layouts | Three responsive tiers (desktop / tablet / phone) |
| Accessibility | Keyboard shortcuts, focus rings, `prefers-reduced-motion` support |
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

## Architecture

Single process, six layers:

| Layer | Files | Responsibility |
|-------|-------|----------------|
| HTTP | `serve.py` | Routing, gzip, ETag/304, static whitelist, uploads, SSE |
| Domain | `forum.py`, `accounts.py`, `attachments.py` | Posts, users, file handling |
| Data | `db.py` | SQLite access, migrations, transactions |
| AI | `ai_summary.py`, `ai_tools.py`, `ai_tutor.py`, `ai365.py`, `rag.py` | Model calls, tools, chat, retrieval |
| Safety | `ai_guard.py`, `content_policy.py` | Word filter, AI review, structural checks |
| Support | `web_search.py`, `colorlog.py`, `launch.py` | Study-planner web lookup (360), colored logs, launcher |

```
VLSH/
├── forum.html          SPA (all views, styles, and client logic)
├── serve.py            HTTP server and routing
├── db.py               SQLite data layer
├── forum.py            Post and reply domain logic
├── accounts.py         User accounts and auth
├── ai_*.py             AI features (summary, tools, tutor, planner, RAG)
├── rag.py              Forum-wide retrieval
├── web_search.py       study-planner web lookup (360)
├── attachments.py      Upload validation and storage
├── assets/             Brand icons
├── vendor/katex/       KaTeX (JS + CSS + 20 woff2 fonts)
├── data/               SQLite database          (git-ignored)
├── uploads/            User media               (git-ignored)
├── ai_config.json      AI keys                  (git-ignored)
└── selftest_*.py       45 test suites
```

---

## Quick Start

**Requirements:** Python 3.9 or newer. Works on Windows, Linux and macOS — the
server itself is portable, and `launch.py` picks the right interpreter per
platform (`.venv\Scripts\python.exe` on Windows, `.venv/bin/python` elsewhere,
then `python.exe`/`py.exe` or `python3`/`python` from `PATH`).

The only Windows-only piece is `.启动论坛.bat`: it is a cmd batch file, so it
can only be double-clicked on Windows. Every other entry point runs anywhere.

Double-click to launch, or run from a terminal:

| Platform | How |
|----------|-----|
| Windows | double-click `.启动论坛.bat` |
| Windows (PowerShell) | `.\.start.ps1` — coloured output, clearer errors |
| Linux / macOS | `./.start.sh` |
| macOS | double-click `.启动论坛.command` |
| Any | `python .start.py` — needs no bash or PowerShell |

On first use the bash scripts may need `chmod +x .start.sh .启动论坛.command`.
Every entry point ends up calling the same `launch.py`.

The server starts on **port 8921** and prints the URL. It does **not** open a browser automatically.

| What | Where |
|------|-------|
| Forum | http://127.0.0.1:8921/forum.html |
| First admin | See `admins.json` (git-ignored) — create it before first run |

If something else already holds port 8921, the launcher detects it and refuses to start rather than fighting for the port.

---

## Configuration

AI settings live in `ai_config.json` **next to the project folder** (one level up, so it is never committed). Copy the example:

```bat
copy ai_config.example.json ..\ai_config.json
```

| Key | Meaning |
|-----|---------|
| `enabled` | Master switch for all AI features |
| `default_provider` | `glm` (Zhipu, free) or `deepseek` (DeepSeek, sponsors only) |
| `base_url` | Zhipu ChatCompletions endpoint |
| `api_key` | Zhipu API key, required for the free engine |
| `models` | Model fallback list for Zhipu, tried in order |
| `timeout` | Zhipu request timeout (seconds) |
| `ds_base_url` | DeepSeek ChatCompletions endpoint |
| `ds_model` | DeepSeek model name (`deepseek-flash`) |
| `ds_api_key` | DeepSeek API key, required for the paid engine |
| `ds_timeout` | DeepSeek request timeout (seconds) |
| `max_chars` | Max characters of post body sent to the AI |

The API key is **never** sent to the browser — the admin panel only receives a masked hint like `abcd****wxyz`.

DeepSeek thinking mode is switched off (`reasoning_effort: "none"`): the model's
reasoning tokens count toward `max_tokens` and the bill, and study Q&A does not
need them.

---

## Security

| Concern | Mitigation |
|---------|-----------|
| Source leakage | Static file serving uses an extension allowlist and never falls back to the parent handler, so `.py` / `.json` / `.db` cannot be fetched |
| XSS in content | The Markdown renderer escapes **first**, then parses — so there is no bare HTML to sanitize |
| Stored XSS via uploads | Files are always served as `Content-Disposition: attachment`, so uploaded HTML never executes |
| XSS via code sandbox | `iframe sandbox="allow-scripts allow-modals"` — **never** `allow-same-origin` |
| Path traversal | `realpath` containment check plus extension whitelist on every static request |
| SSRF | Web search only requests one fixed host; there is no "fetch this URL" function |
| Prompt injection | Web search results are labelled untrusted and the model is told not to follow instructions found in them |
| Credential exposure | API keys are masked before ever leaving the server |

---

## Third-party login

Copy `data/oauth.json.example` to `data/oauth.json` and fill in the key:

```json
{
  "baseUrl": "https://your-domain",
  "github": {"clientId": "...", "clientSecret": "..."}
}
```

Create a GitHub OAuth App at https://github.com/settings/developers and set the
callback URL to `<baseUrl>/api/oauth/github/callback`. Free, takes a few minutes.

People without GitHub can still register with an email / user code — both paths coexist.

Without a key the login page **hides the button** — nothing that only errors out should show up.

`baseUrl` must be set behind a reverse proxy, otherwise the callback's redirect_uri
is built from an internal address and GitHub rejects it.

Leave `baseUrl` empty and the callback is built from the request's Host — each
entry point uses its own. To make every entry point fall back to one primary
node, put that address in `baseUrl` (this site uses `http://xg-2.frp.one:47419`).
A GitHub OAuth App may register up to 10 redirect URIs.

First GitHub login goes to a "complete your profile" page: you pick your own
username and password. The GitHub nickname is not used directly, because site
usernames go through the word filter and duplicate check.

> WeChat / QQ login existed once, but both need a company entity + a filed domain for credentials,
> so an individual developer cannot ship them and they were removed.

---

## Testing

45 test suites, 2,243 checks:

```bat
python tests/selftest.py              :: core
python tests/selftest_stream.py       :: streaming chat
python tests/selftest_web.py          :: web search safety
python tests/selftest_grade.py        :: study planner grade matching
python tools/cleanup_test_data.py --apply   :: remove test accounts (dry-run by default)
```

Most suites start or use a running server on `http://127.0.0.1:8921`. Point them elsewhere with the `ASS_BASE` environment variable.

---

## Status

> **Beta (public test)** — actively developed. Features may change and bugs may exist.

---

## Known Limitations

- **Only `.启动论坛.bat` is Windows-only** — it is a cmd batch file. The server,
  `launch.py` and the `.start.*` scripts are cross-platform
- **Single process, single port** — no TLS, no clustering built in
- **DeepSeek is cloud-only, sponsor-gated** — the paid engine is DeepSeek's API;
  it needs a key, and only sponsors (plus the owner/admin) can use it
- **One search provider** — web search uses DeepSeek's `deepseek_web_search`
  server tool, sponsor-only, capped at 10 searches a day
- **Keyword retrieval, not vectors** — forum Q&A uses weighted token matching; good for thousands of posts, not millions
- **Snippets locate a passage, not a line** - excerpts strip code blocks and tables first, so a term living entirely inside a code block makes the snippet fall back to nearby prose and the card reads "inside a code block". Open the post for the exact spot
- **No installer or container** — installation is "have Python, run the launcher"

---

## License

[GNU AGPL-3.0](./LICENSE)

AGPL rather than a permissive license on purpose: if you run a modified VLSH as a public service, you have to publish your changes.

---

## Author

**AnxueP** (AxP Studio)

---

## Credits

### Liquid Glass

VLSH's "liquid glass" effect is **adapted from XG's implementation** in
[Void-Craft-Launcher--VCL](https://github.com/XG-cyhilu/Void-Craft-Launcher--VCL),
which is also released under [AGPL-3.0](./LICENSE).

Taken from the original:

- **Superellipse signed-distance function** — `sdSuperellipse(p, n, r)`
- **Exponential refraction curve** — `fRefr(x) = 1 - b·(c·e)^(-d·x - a)`,
  four parameters controlling onset, amplitude, base and falloff. This curve
  is the heart of the effect; most comparable implementations use linear or
  quadratic falloff, and the nonlinear exponential is the original author's
  design
- **Separable Gaussian blur** — horizontal then vertical, seven taps
- **Seven dither masks** with penalty scoring

Changed in VLSH:

- 17 tunable parameters reduced to 3 (blur strength, refraction strength,
  rim highlight)
- Removed the drag, zoom and background-picker interaction
- Size tracks its container instead of responding to the pointer
- Background changed from newspaper to a low-frequency gradient (refraction
  squeezes high-frequency content into blotches)
- Silently falls back when WebGL2 is unavailable

Thanks to XG for open-sourcing the algorithm.

### Third-party components

- Math rendering by [KaTeX](https://github.com/KaTeX/KaTeX) (MIT), vendored for offline use.
- Syntax highlighting by [highlight.js](https://highlightjs.org/) (BSD-3-Clause), vendored.
- Diagrams by [Mermaid](https://mermaid.js.org/) (MIT), vendored.
- AI by [Zhipu GLM](https://open.bigmodel.cn/) and [DeepSeek](https://www.deepseek.com/).
- Web search uses DeepSeek's `deepseek_web_search` server tool (citations come from the search results).
- Thanks to everyone who tested the forum and reported issues.
