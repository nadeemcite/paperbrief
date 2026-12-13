# Paperbrief: Requirements v4 (WKP-007)

Status: Phase 0 output, 13 Dec 2026. Source of truth for build order and gates is `PLAN.md`. Nadeem's answers are in `PHASE0_ANSWERS.md`. Where this file and `PLAN.md` differ, the "Amendments" block at the top of `PLAN.md` wins.

## 1. What Paperbrief is

A login-based web app with a CLI core. A user keeps a library of research papers (with one-level collections) and gets, per paper:

1. **Explainer slides:** a story-style, animated, interactive HTML slide player.
2. **Flash cards:** about 10 to 25 per paper.
3. **Quiz bank:** 100 interview-style MCQs per paper. Each attempt serves 10 shuffled questions and shows a score.

Public MIT repo `nadeemcite/paperbrief`. URL `https://paperbrief.devnadeem.com` through the existing cloudflared tunnel to `127.0.0.1:8400`. Repo creation and push happen only when Nadeem says so.

## 2. Scope (from `PHASE0_ANSWERS.md`)

- Upload a PDF in any language. Content is generated in English. The user can pick a target language, translated with `gemma4:31b`.
- 3 sample papers: "Attention Is All You Need" (licence issue, see `SAMPLE_CANDIDATES.md`), one medical-adjacent, one psychology. A new account gets all 3 and can remove them.
- Login required (Google sign-in). Per-user library, one-level collections, "Unsorted" for the rest.
- Limit: 2 new papers per user per day, reset at midnight `Asia/Bangkok`. Samples do not count.
- CLI stays: `make`, `--dry-run`, `--resume`, `check`, `serve`, `eval`. The CLI works without the database.
- No Manim, Three.js, voice-over, OCR, quiz history, shared libraries or nested collections in v1.
- No public status page. Per-user `/me/status`. Admin `/admin/status` behind Nadeem's Google login (admin email in `.env`, 404 for everyone else). `/healthz` returns `ok` and shows tunnel and DB state.

## 3. The three features (summary, details in `PLAN.md` section 6)

| Feature | Core rules |
|---|---|
| Slides | Story arc in order: problem, background, before this paper, the paper's story, the full technique. Structured JSON rendered by one shared player (templates: title, text + example, step-through animation, before/after, quote card). The model fills data, never writes HTML or JS. Every factual claim carries a verbatim quote with page number. Background slides are labelled "Background". Doubts go to an "Unsure" box. |
| Flash cards | 10 to 25 cards, flip on click/tap, next/previous, shuffle. Back has a short explanation, plus the supporting quote for paper claims. |
| Quiz bank | 100 valid MCQs (4 options, one correct, explanation, quote ids, difficulty tag, mostly medium/hard). Generated in batches of about 20 by section, deduplicated, topped up. If fewer than 100 pass, store and show the real count. 10 shuffled per attempt, score at the end, no history. |

Quote gate G1 to G12 and evals are in `PLAN.md` section 10. Failed quotes get one repair call, then the item is dropped (quiz, cards) or labelled (slides).

## 4. Model access: OpenAI SDK only (requirement)

- Every model call goes through the `openai` Python package, Chat Completions format (`client.models.list()`, `client.chat.completions.create()`), `base_url` from env. **Never** Ollama's native API, **never** the `ollama` package.
- Swappable provider: base URL, API key and the model per task are env settings (`PAPERBRIEF_BASE_URL`, `PAPERBRIEF_API_KEY`, `PAPERBRIEF_MODEL`, `PAPERBRIEF_MODEL_OUTLINE`, `_GLOSSARY`, `_SLIDES`, `_FLASHCARDS`, `_QUIZ`, `_TRANSLATE`).
- Model per task is chosen by evals. Starting defaults: `inkling-2-small` (outline, glossary), `glm-5.4` (slides, flash cards, quiz), `gemma4:31b` (translation).
- Tests use a fake client with the same interface. CI has no key.
- Reasoning models spend hidden tokens: in the Phase 0 check, a one-word reply used 41 (glm-5.4) and 52 (inkling-2-small) completion tokens. Always set generous `max_tokens` and handle empty `content` with a `length` finish reason.

### 4.1 Model tags verified in Phase 0 (live, through the OpenAI SDK)

Method: `openai` 3.68.0 in a throw-away virtualenv outside the repo. The key was read from Secret Manager (`ollama_api_key`) into a shell variable only, passed as `api_key`, never printed, never written to a file or doc. `base_url=https://ollama.com/v1`. Calls: `client.models.list()`, then one `client.chat.completions.create()` with `max_tokens=300`, `temperature=0`, prompt "Reply with the single word: pong".

| Model id (exact) | In `models.list()` | Live completion | Latency | Completion tokens | Notes |
|---|---|---|---|---|---|
| `glm-5.4` | yes | OK, `pong`, finish `stop` | 1.5 s | 41 | Reasoning model |
| `gemma4:31b` | yes | OK, `pong`, finish `stop` | 0.5 s | 2 | No reasoning field |
| `inkling-2-small` | yes | OK, `pong`, finish `stop` | 0.7 s | 52 | Reasoning model |

Errors: none. The list has 27 models, including `glm-5.2`, `glm-5.3`, `glm-5.3-flash` (candidates for evals). The unauthenticated list (earlier check) returned the same 27 ids. **All three tags are confirmed.** Quality, JSON validity and rate limits are not tested yet (that is Phase 2 and Phase 5 evals).

## 5. Auth (Google sign-in, OAuth client reused)

- Reuse the existing client: Secret Manager secrets `google_oauth_client_id` and `google_oauth_client_secret` (project `nadeem-personal`, project number 597120914452). Both exist (confirmed). The client id prefix matches that project number, so it is a client of the same project. No `paperbrief_*` OAuth secrets are created.
- Fixed URLs (do not change): authorized JavaScript origin `https://paperbrief.devnadeem.com`, redirect URI `https://paperbrief.devnadeem.com/auth/google/callback` (app route `/auth/google/callback`). **Nadeem whitelists them.**
- Not verifiable from here: whether the whitelist is done. Probing Google's authorize endpoint returned the same redirect (HTTP 302, no `redirect_uri_mismatch`) for the fixed callback and for a made-up control URI, so the probe says nothing. The first real sign-in in Phase 1 is the test.
- Two things for Nadeem to check in the Google Cloud console when whitelisting:
  1. The OAuth consent screen must be **In production**. If it is "Testing", only listed test users can sign in and the app is not open to other users.
  2. The consent screen (app name, logo) is shared by every app using this client.
- Routes: `/login`, `/auth/google/login`, `/auth/google/callback`, `/logout`. Authlib OIDC. Only verified emails. Signed, HTTP-only, secure, SameSite=Lax cookies. Redirect URI built from `PAPERBRIEF_PUBLIC_URL` and uvicorn proxy headers trusted from 127.0.0.1 only.
- Dev login only with `PAPERBRIEF_DEV_LOGIN=1`, off by default, tested.

## 6. Library, limits, status

- My Library: collections plus Unsorted. Create, rename, delete (papers go back to Unsorted), move, remove from library. Removing a sample removes only that user's link.
- Every query is scoped to the logged-in user (papers, jobs, collections by id).
- Daily limit counts when a new upload job is accepted. Re-opening or translating does not count. Failures caused by us do not count.
- Uploaded PDFs are deleted after extraction. Extracted text and generated content are kept. The upload page says so.
- Data model first draft: `PLAN.md` section 8 (`users`, `collections`, `papers`, `library_items`, `jobs`, `artifacts`, `daily_usage`). Prefer a `paperbrief` schema inside the `paperbrief` database.

> **Superseded in Phase 1 (Nadeem, 13 Dec 2026):** the SSH tunnel is dropped. The app connects directly over TLS with `sslmode=verify-full`, using `digital-ocean-cred` as the CA. Sections 7.4 and 7.5 and the tunnel items in the diagram and the open-items table are history. `/healthz` shows database state only. Papers are private per user, only the original PDF is deleted after extraction, and the content and a paper memory graph are kept privately (see `PLAN.md` Amendments 6 to 9).

## 7. Database access over SSH, secret flow and Phase 0 findings

### 7.1 Decisions (Nadeem)

- DigitalOcean managed database, name `paperbrief`, already created. Only this database is touched.
- Access over an SSH tunnel. **No IP is added to DigitalOcean trusted sources.** (Nothing was changed in Phase 0.)
- Secrets live in Secret Manager project `nadeem-personal`. `scripts/deploy_env.sh` (built in Phase 1) reads them with `gcloud secrets versions access latest --secret=<name> --project=nadeem-personal` into a chmod-600 `.env`, and the SSH key into a chmod-600 file outside the repo (for example `~/.ssh/paperbrief_do`). It runs with `set +x`, never prints, echoes or logs values, never commits them, and keeps other keys already in `.env`.

### 7.2 Secret names the deploy script will read (names only)

| Secret name | Goes to | Exists |
|---|---|---|
| `digital_ocean_db_host` | `DB_HOST` (remote end of the tunnel) | yes |
| `digital_ocean_db_port` | `DB_PORT` (remote end) | yes |
| `digital_ocean_db_username` | `DB_USER` | yes |
| `digital_ocean_db_password` | `DB_PASSWORD` | yes |
| `digital-ocean-cred` | DB CA certificate (see 7.3), not an SSH key | yes |
| `google_oauth_client_id` | `GOOGLE_CLIENT_ID` | yes |
| `google_oauth_client_secret` | `GOOGLE_CLIENT_SECRET` | yes |
| `ollama_api_key` | `PAPERBRIEF_API_KEY` | yes |
| (SSH key, jump host, SSH user) | `DB_SSH_KEY_PATH`, `DB_SSH_HOST`, `DB_SSH_USER` | **not found** |

The database name `paperbrief` is a plain setting (`DB_NAME=paperbrief`), not a secret.

### 7.3 Findings (names and facts only, no values)

1. **`digital-ocean-cred` is not an SSH key.** It holds a single X.509 `CERTIFICATE` PEM block (about 1.5 KB, a self-signed "Project CA", valid 27 Mar 2026 to 24 Mar 2036). That matches the CA certificate DigitalOcean provides for a managed database. It is useful: the app can verify the DB server certificate with it (`sslmode=verify-ca`, or `require` as a minimum). It is public information, not a credential.
2. **No SSH private key, jump host or SSH user exists in Secret Manager.** There are 20 secrets in the project. The relevant ones are the eight in the table above. Names that were not opened: `9router_api_key`, `9router_base_url`, `CHESSARENA_*`, `ai-proxy-device-keys`, `aiven-secret`, `elevenlabs_api_key`, `my-gcp-credentials`, `openai_api_key`, `plainread_session_secret`, `resend_api_key`. None of the names suggests an SSH key for the DigitalOcean database. A file `~/.ssh/nadeem.ssh` exists on this box. Its purpose is unknown and it was not used or read.
3. **A DigitalOcean managed database does not offer SSH.** An SSH tunnel therefore needs a separate jump host (a droplet or bastion) that can reach the database, plus its user and key. None is identified.
4. **Engine: PostgreSQL.** The server on the stored host and port answered the Postgres `SSLRequest` handshake with `S` (TLS supported). Facts from the stored values, as yes/no checks: the host is a public `*.db.ondigitalocean.com` name (not `private-`), the port is DigitalOcean's usual `25060`, and the admin user is the default `doadmin`. **Version: unknown.** It needs a login, and Phase 0 did not log in (see 5).
5. **The database port is reachable from this box right now, without SSH.** A TCP connection from oracle-arm succeeded and the TLS handshake reply came back. That means DigitalOcean trusted sources are either off or already include this box. **I changed nothing and did not log in directly**, because Nadeem decided access is SSH only and a direct login would bypass that design. Worth a look in the DigitalOcean console: if trusted sources are empty, the database accepts connections from the whole internet.
6. The `doadmin` user is cluster-admin level, so the app must still only touch the `paperbrief` database, preferably in its own `paperbrief` schema, with `DB_NAME=paperbrief` fixed in config and a test that rejects any other name.

### 7.4 Tunnel design (proposed, `PLAN.md` section 4.1)

```
app / alembic  ->  127.0.0.1:<DB_TUNNEL_LOCAL_PORT>  ==ssh -L==>  jump host  ->  DB host:port (managed Postgres)
```

- A systemd **user** unit `paperbrief-db-tunnel.service`: `ssh -N -L 127.0.0.1:<local>:<DB host>:<DB port> <user>@<jump host>` with `ExitOnForwardFailure=yes`, `ServerAliveInterval=30`, `ServerAliveCountMax=3`, `Restart=always`, `RestartSec=5`, `IdentitiesOnly=yes`, `StrictHostKeyChecking=yes` with a pinned `known_hosts` entry, recorded once after Nadeem confirms the fingerprint.
- Connection settings point the app at `127.0.0.1:<local>` with `DB_SSLMODE=require` (or `verify-ca` with the CA from `digital-ocean-cred`; with a tunnel the hostname will not match, so `verify-ca` and not `verify-full`).
- App service (systemd user unit or docker compose) is ordered `After=` and `Wants=` the tunnel. With docker compose the container reaches the host's tunnel through `host.docker.internal` (mapped to the host gateway), or the tunnel runs as its own container.
- `/healthz` and `/admin/status` report tunnel and DB state in plain words ("tunnel down", "database unreachable", "ok"). They never show host names, ports or credentials.
- Phase 1 tests: tunnel down gives a clear error, the env script never prints secrets, migrations run up.

### 7.5 What Nadeem needs to give for Phase 1 (blocker)

One of:

- **A.** The jump host (droplet/bastion) address, SSH user and a private key placed in Secret Manager (suggested secret names: `digital_ocean_ssh_host`, `digital_ocean_ssh_user`, `digital_ocean_ssh_key`), plus confirmation of the host key fingerprint. This keeps the "SSH only, no trusted sources change" decision.
- **B.** A decision to connect directly to the managed database with TLS (`sslmode=verify-ca` using `digital-ocean-cred`), since the port is already reachable. That drops the tunnel and changes the SSH-only decision, so it needs Nadeem's explicit yes. Not assumed.

Until then Phase 1 can build everything except the live DB connection (using SQLite in tests).

## 8. Design direction (for Nadeem's approval)

Goal: a learning app students enjoy opening. Calm, warm, confident. Motion that explains and rewards, never decorates for its own sake. Everything below is implementable with plain CSS and small vanilla JS (no animation framework), so it stays fast on a phone.

### 8.1 Palette

Warm paper in light mode, deep ink-violet in dark mode. One strong primary, one warm secondary, semantic colours for quiz feedback. Contrast ratios were computed (WCAG 2.x), all text pairs pass AA (4.5:1) and most pass AAA.

| Token | Light | Dark | Use |
|---|---|---|---|
| `--bg` | `#FBF7EF` (paper) | `#14131F` | Page background |
| `--surface` | `#FFFFFF` | `#1D1C2D` | Cards, slides |
| `--ink` | `#1E2233` (14.8:1 on bg) | `#ECEAF6` (15.5:1) | Body text |
| `--muted` | `#5B6075` (5.8:1) | `#A5A3BD` (7.5:1) | Secondary text |
| `--primary` | `#4338CA` (7.4:1 text, 7.9:1 under white text) | `#A5A0FF` (7.9:1) | Buttons, links, progress |
| `--accent` | `#F59E0B` amber | `#FBBF24` | Highlights, quote sweep, streak-style rewards (decoration only, never text on light) |
| `--success` | `#0F766E` (5.1:1) | `#5EEAD4` (12.4:1) | Correct answer |
| `--error` | `#B42318` (6.2:1) | `#FDA29B` (9.5:1) | Wrong answer (soft, not alarming) |
| `--warn-text` | `#92400E` (6.6:1) | `#FCD34D` | "Unsure" box, "Background" label |

Rules: follow `prefers-color-scheme` with a manual toggle. Never use colour alone (correct/wrong also have an icon and text). Each of the 5 story-arc parts gets a tint from one hue family so the learner always knows where they are in the story.

### 8.2 Typography

Self-hosted variable fonts under the SIL OFL (no third-party font CDN, no tracking, works offline): **Fraunces** for headings and slide titles (warm, bookish, friendly), **Inter** for UI and body, **JetBrains Mono** for formulas, code and quote page references. Fallback stacks: `Georgia` / `system-ui` / `ui-monospace`.

- Fluid scale with `clamp()`: body 17 to 19 px, line height 1.6, slide title up to 56 px on desktop, 34 px on phones.
- Reading measure 60 to 70 characters. Slide text is short, one idea per slide.
- Quotes (verbatim from the paper) use a distinct style: left rule in `--accent`, Fraunces italic, mono page tag "p. 4". Generated text and paper text never look the same, so grounding is visible.

### 8.3 Layout and shape

8 px spacing grid. Radius 16 px on cards, 12 px on buttons, 999 px on chips. Soft layered shadows, no hard borders. Touch targets at least 44 px. Max content width 1100 px, slides keep a 16:10 stage that scales to the viewport, with swipe on phones.

### 8.4 Motion principles

1. **Purposeful:** motion shows cause and order (what changed, what to look at next). If it explains nothing, cut it.
2. **Fast in, gentle out:** 120 ms micro-feedback, 200 to 240 ms UI transitions, 320 to 480 ms for slide and card moves. Nothing over 600 ms except an explicit demo animation the learner starts.
3. **Natural easing:** entering `cubic-bezier(0.2, 0.8, 0.2, 1)`, leaving `cubic-bezier(0.4, 0, 1, 1)`, a light overshoot only for rewards and card flips.
4. **Cheap properties only:** animate `transform` and `opacity` (Web Animations API or CSS). No layout-thrashing animation, 60 fps target on a mid phone. Animations pause when off-screen or the tab is hidden.
5. **Stagger and continuity:** lists and bullets enter 40 to 60 ms apart. Shared elements (progress bar, title) persist across slides instead of re-appearing.
6. **Learner in control:** nothing auto-advances. Step-through animations have play, step and replay. Loops (GIF-like) are subtle and stop after a few cycles.
7. **Restraint with rewards:** a small confetti-free celebration (score ring count-up, soft glow). No sounds in v1.

### 8.5 Feature micro-interactions

| Area | Behaviour |
|---|---|
| Slides | Horizontal slide with a light parallax between title and body layers. Text blocks fade and rise in stagger. Progress bar fills smoothly and morphs between the 5 arc sections. Step-through demos (for example attention weights across a short sentence) highlight tokens and animate bars, one step per tap or arrow key. Quote cards reveal with an accent highlighter sweep. "Before vs after" slides use a draggable divider. Keyboard arrows, swipe and tap zones. |
| Flash cards | 3D flip around the Y axis (about 480 ms, slight overshoot), card lifts and shadow deepens on hover and press. Next/previous slides the stack. Shuffle fans the cards and re-stacks (shuffle animation is on the cut-first list). Swipe left/right on phones. Space or Enter flips. |
| Quiz | Option press feedback (scale 0.98 and ripple). Correct answer: success tint, check mark draws itself, soft pulse. Wrong answer: gentle two-step horizontal nudge (4 px), the correct option is revealed, the explanation slides down with its quote. Progress dots fill as you go. End screen: score ring counts up, then the per-question review. Keys 1 to 4 pick an answer. |
| Library | Cards lift on hover. Moving a paper to a collection animates it to the target (FLIP technique). Skeleton shimmer while loading. Empty states with a small illustration. |
| Job status | Stage stepper (extract, outline, slides, cards, quiz) with an animated active step and plain-language messages. |
| App chrome | Page transitions are a short cross-fade. Buttons have 120 ms press states. Focus rings are clear and animated. |

### 8.6 Reduced motion and accessibility

- `@media (prefers-reduced-motion: reduce)`: slide and page transitions become a 100 ms cross-fade or an instant swap, card flip becomes a cross-fade, no parallax, no stagger, no looping animations, step-through demos advance one state at a time without tweening, and score count-up becomes the final number. Same content, same controls.
- A visible in-app "Reduce motion" toggle (saved locally) so students on shared devices can set it.
- Keyboard-complete (Tab, arrows, Space, Enter, 1 to 4, Esc). Visible focus. Correct ARIA roles (slides as a region with live position "Slide 3 of 14", cards as buttons with `aria-pressed`, quiz answers as a radio group, feedback announced through `aria-live="polite"`).
- Colour is never the only signal. Minimum text contrast AA, achieved above.
- All animation is CSS/JS we write. Model text is always escaped (gate G9).

### 8.7 How Nadeem approves it

Phase 1 ships a public `/styleguide` page (it shows only design tokens, no user data) showing the palette in both modes, the type scale, sample slide, a flip card, quiz feedback states and the reduced-motion switch, so the direction is judged on the URL and not on paper. Nadeem can change any token before Phase 3 builds the slide player. The design direction itself needs his yes or edits **before Phase 1 UI work**.

## 9. Workflow diagram

```mermaid
flowchart LR
  U[User browser] --> CF[cloudflared tunnel]
  CF --> WEB[FastAPI app<br/>127.0.0.1:8400]
  WEB --> AUTH[Google sign-in<br/>/auth/google/callback]
  AUTH --> LIB[My Library<br/>collections + Unsorted]
  LIB --> UP[Upload PDF or open sample]
  UP --> LIM{Under 2 new<br/>papers today?}
  LIM -->|no| STOP[Show limit message]
  LIM -->|yes| Q[Job queue in DB]
  CLI[CLI: make, --dry-run, --resume] --> PIPE
  Q --> PIPE[Pipeline]
  PDF[(paper PDF)] --> EX[Extract text, detect language,<br/>translate text to English if needed]
  EX --> PIPE
  PIPE --> OUT[Outline + glossary<br/>inkling-2-small]
  OUT --> DRY{--dry-run?}
  DRY -->|yes| OMD[outline only]
  DRY -->|no| SL[Explainer slides]
  OUT --> FC[Flash cards]
  OUT --> QB[Quiz bank 100]
  SL --> GATE[Quote gate]
  FC --> GATE
  QB --> GATE
  GATE --> TR{Target language<br/>not English?}
  TR -->|yes| T[Translate<br/>gemma4:31b]
  TR -->|no| SAVE
  T --> SAVE[(DigitalOcean DB paperbrief<br/>via SSH tunnel)]
  SAVE --> VIEW[Slides, flash cards, quiz,<br/>user status page]
  SM[Secret Manager nadeem-personal<br/>db secrets, google_oauth_*, ollama_api_key] -->|deploy_env.sh| ENV[.env chmod 600 + SSH key file outside repo]
  ENV --> TUN[SSH tunnel service]
  TUN --> SAVE
  ENV --> WEB
  PIPE <-->|OpenAI SDK, Chat Completions| M{{OpenAI-compatible endpoint<br/>default https://ollama.com/v1}}
```

## 10. Phases and acceptance

Phases 1 to 5, tests, commit messages and the 10 acceptance criteria are as in `PLAN.md` sections 12 and 13. Each phase: full tests and ruff green (earlier phases included), redeploy on 127.0.0.1:8400 with restart, update status pages, AI audit of the diff against the plan, one commit, stop for review.

Additions from the amendments:
- Phase 1 adds: `/styleguide`, a test that no module imports the `ollama` package or calls Ollama-native paths, and a test that `DB_NAME` must be `paperbrief`.
- Phase 2 adds: model client wrapper (OpenAI SDK only) with fake client for tests.
- Phases 3 and 4 add: reduced-motion checks (CSS contains a reduced-motion block for each animated component, tested by a simple static check) and keyboard navigation tests.

## 11. Open items and blockers (end of Phase 0)

| # | Item | Owner | Needed by |
|---|---|---|---|
| 1 | ~~Blocker~~ **Closed in Phase 1** (direct TLS, no tunnel). SSH jump host, SSH user and private key are not in Secret Manager (`digital-ocean-cred` is a CA certificate). Choose option A or B in 7.5. | Nadeem | Phase 1 (DB connection) |
| 2 | Pick the medical-adjacent and psychology samples from `SAMPLE_CANDIDATES.md` (recommended A1 and B1). | Nadeem | Before Phase 1 ends |
| 3 | "Attention Is All You Need" is under arXiv's non-exclusive distribution licence, not an open licence. Choose option 1, 2 or 3 in `SAMPLE_CANDIDATES.md`. | Nadeem | Before Phase 1 ends |
| 4 | Whitelist the origin and redirect URI on the reused OAuth client. Check the consent screen is In production. | Nadeem | Phase 1 sign-in test |
| 5 | Approve or edit the design direction (section 8). | Nadeem | Before Phase 1 UI work |
| 6 | The database port is reachable from this box without SSH. Check DigitalOcean trusted sources (no change was made by me). | Nadeem | Anytime |
| 7 | Database version is unknown until a first login (Phase 1). | Phase 1 | Phase 1 |
