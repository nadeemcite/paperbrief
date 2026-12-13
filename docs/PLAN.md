# Paperbrief: Build Plan (v4, login + library + 3 learning features)

Paperbrief turns a research-paper PDF into a small learning pack: **story-style explainer slides**, **flash cards**, and a **quiz bank of 100 interview-style MCQs**. Users log in and keep their own library of papers, with simple one-level collections. It is an open-source, public MIT repo with a CLI that anyone can run locally.

| Field | Value |
| :---- | :---- |
| Code | WKP-007 |
| Public number | #05 on devnadeem.com (Weekend Project, 13 Dec 2026) |
| Repo | github.com/nadeemcite/paperbrief (public, MIT) |
| Dev and hosting | Oracle Cloud ARM (aarch64), folder `/home/ubuntu/projects/paperbrief` |
| Coding agent | t3code on that instance, model Sonnet 5.5 |
| URL | https://paperbrief.devnadeem.com (hostname added by Nadeem) -> cloudflared tunnel -> `http://localhost:8400` |
| Database | DigitalOcean managed database (Postgres assumed, confirm in Phase 0), reached over an SSH tunnel |
| Plan version | v4 (Phase 0 decisions applied). Earlier plans: `PLAN.v1-cli.md`, `PLAN.v2.md`. Answers: `PHASE0_ANSWERS.md` |

### Amendments from Nadeem (13 Dec 2026, during Phase 0). These win where they differ from the text below.

1. **OAuth: reuse** the existing client. Secrets `google_oauth_client_id` and `google_oauth_client_secret` (project `nadeem-personal`, project number 597120914452). Do not create `paperbrief_*` OAuth secrets. Fixed URLs stay: origin `https://paperbrief.devnadeem.com`, redirect `https://paperbrief.devnadeem.com/auth/google/callback`. Nadeem whitelists them.
2. **Ollama key is in Secret Manager:** `ollama_api_key`, base URL `https://ollama.com/v1`. The deploy script reads it into `.env` as `PAPERBRIEF_API_KEY`, like the other secrets. Model tags were verified live in Phase 0 (see `docs/REQUIREMENTS.md`).
3. **Database credentials and SSH:** `digital_ocean_db_host`, `digital_ocean_db_port`, `digital_ocean_db_username`, `digital_ocean_db_password`, `digital-ocean-cred` are in Secret Manager. Only the database name `paperbrief` is new, and the database already exists. DB access stays SSH only, no IP added to trusted sources. The deploy script reads all secrets with `gcloud secrets versions access` into a chmod-600 `.env`, and the SSH key into a chmod-600 file outside the repo. Values are never printed, echoed, logged or committed.
4. **Model calls use the OpenAI SDK only** (the `openai` Python package, Chat Completions format, `client.models.list()` and `client.chat.completions.create()`). Never Ollama's native API, never the `ollama` Python client. Base URL, key and model per task all come from env, so any OpenAI-compatible provider can be swapped in. This also applies to model checks, evals and tests.
5. **UI quality is a requirement.** The UI must be very aesthetic and education-friendly, with smooth, well-judged animation that students will love: thoughtful typography and colour, micro-interactions, slide transitions, card flips, quiz feedback. Reduced-motion is supported. The design direction is in `docs/REQUIREMENTS.md` (section "Design direction") and is approved by Nadeem before Phase 1 UI work.

### Amendments from Nadeem (13 Dec 2026, Phase 1 brief). These win over everything above and below, including the Phase 0 amendments.

6. **Database: direct TLS, no SSH tunnel.** `sslmode=verify-full` with `digital-ocean-cred` (the DB CA certificate) as root cert. Sections 4.1, 8 (diagram), 15 and 16 that mention an SSH tunnel are superseded. `/healthz` reports database state (`ok` or `database unreachable`), not tunnel state. The app refuses any Postgres database other than `paperbrief`.
7. **Papers are private per user (changes section 8).** The line "papers: shared by hash so the same PDF is processed once" is replaced: a user paper has `owner_user_id` and is visible only through that owner's library. Only the sample papers (CC0 / CC BY, `owner_user_id` NULL, `is_sample`) are shared. No public share links, no search of user uploads.
8. **Only the original PDF is deleted after extraction; the content is kept, private to the owner.** Kept per paper: extracted text with page and section structure, chunks, figure and table captions, metadata, and a paper memory graph (concepts, definitions, relations, links to source quote spans). Schema (Phase 1): `paper_pages`, `paper_sections`, `paper_chunks`, `paper_captions`, `chunk_embeddings` (portable JSON column plus a pgvector `embedding_vec` column, no fixed dimension and no index until the embedding model is chosen), `quote_spans`, `concepts`, `concept_relations`, `concept_quote_links`, `relation_quote_links`, `notes`. Phase 2's pipeline populates it. Deleting a paper or an account cascades to all of it.
9. **Consent and sources.** A mandatory confirmation (owner / open access / legitimately obtained) is recorded in `upload_confirmations` (statement version and sha256) before any `paper_sources` row (kind upload, arxiv or doi, status pending). Phase 1 ships the rule, the record and the link-add form. The fetch and the file upload come in Phase 2. `/terms` and `/privacy` ship in Phase 1.

This file is written for the AI coding agent. Follow it phase by phase. Keep decisions unless clearly broken, and log changes in `NOTES.md`. **Stop after each phase for review.** No separate dev or uat environments. Nadeem checks progress on the one URL.

**Time note:** this scope is bigger than one day. It is planned as 5 phases, not as a single-day build. Finish phases in order, and use the cut-first list (section 20) rather than rushing.

---

## 1. Scope from Nadeem's Phase 0 answers

- Upload a PDF in **any language**. All content is generated in **English**. The user can pick a target language, and the content is translated with `gemma4:31b`.
- **3 sample papers:** "Attention Is All You Need", one medical-adjacent but general-audience paper, one human-psychology paper. Candidates are proposed in Phase 0, must be openly licensed, and Nadeem picks.
- **CLI stays** for local, CLI-only use, with `--dry-run` and `--resume`.
- **No Manim in v1.** No Three.js, no voice-over. Simple explainers only.
- **Login required.** Each user has a library. One-level collections (simple sets). Papers in no collection are **Unsorted**. A new account gets the 3 sample papers and can remove them.
- **Limit:** 2 new papers per user per day. Sample papers do not count.
- Models: `inkling-2-small` for outline and glossary-type work, `glm-5.4` for main content, as starting choices. **Evals decide** the best model per task. Evals may try `gemma4:31b` and other models in the same cost range.
- **No public global status page.** Each user has their own status page with their jobs' progress. Nadeem's phase-progress view: proposed as an **admin-only page behind his login** (confirm).
- The 3 features are in section 6.

### Non-goals (v1)
- No Manim or video, no Three.js, no voice.
- No quiz performance history.
- No sharing of libraries between users, no nested collections.
- No OCR. Scanned PDFs are rejected with a clear message.
- No storing of the original uploaded PDF longer than needed (section 9).

---

## 2. Environment (known facts)

- Host: Oracle ARM aarch64. Docker images must be arm64 or multi-arch.
- Folder: `/home/ubuntu/projects/paperbrief`.
- Installed: git 2.43, Python 3.12.3, ffmpeg 6.1.1, Docker 29.10.1, gcloud SDK 590. `psql` is not installed (use a Python Postgres driver, or install a client only if needed and allowed).
- gcloud is authenticated on the box, project `nadeem-personal`.
- Secret Manager secrets: `digital_ocean_db_host`, `digital_ocean_db_port`, `digital_ocean_db_username`, `digital_ocean_db_password` (plus `digital-ocean-cred`, which likely holds the SSH key; check names only). `google_oauth_*` secrets exist (Phase 0 recommends reuse or a dedicated Paperbrief client, see 5.1).
- **DB access is over SSH only.** Nadeem decided: do NOT add oracle-arm's IP to the DigitalOcean trusted sources. The SSH private key is also in Secret Manager (likely inside `digital-ocean-cred`; Phase 0 confirms the secret names, never prints values). The database `paperbrief` already exists (Nadeem created it).
- Tunnel: cloudflared runs on the box, remotely managed. Hostname paperbrief.devnadeem.com maps to `http://localhost:8400`. The agent does not edit tunnel config.
- Bind the app to `127.0.0.1:8400` only.

---

## 3. Tech stack

- Python 3.12, `pyproject.toml`, `src/` layout.
- Web: FastAPI, uvicorn, Jinja2 templates, plain CSS/JS for slide animations (no heavy front-end framework).
- DB: Postgres via SQLAlchemy + `psycopg` (v3), migrations with Alembic. Tests use SQLite or a throwaway Postgres container on arm64.
- PDF: `pdfplumber` (MIT). `langdetect` or similar for language detection.
- Model client: the `openai` package with `base_url`, Chat Completions format only. No `ollama` package, no Ollama native endpoints.
- Auth: Authlib for Google OIDC (if chosen). Sessions as signed, HTTP-only, secure cookies.
- CLI: typer, rich. Tests: pytest, ruff.

---

## 4. Configuration and secrets

Only `.env.example` is committed. `.env` is gitignored (chmod 600).

| Variable | Meaning |
|---|---|
| `PAPERBRIEF_BASE_URL` | Default `https://ollama.com/v1` |
| `PAPERBRIEF_API_KEY` | Ollama cloud key (fallback name `OLLAMA_API_KEY`). Written by the deploy script from Secret Manager secret `ollama_api_key`. Any OpenAI-compatible provider can be used by changing this, the base URL and the model names |
| `PAPERBRIEF_MODEL` | Default model, `glm-5.4` |
| `PAPERBRIEF_MODEL_OUTLINE`, `_GLOSSARY`, `_SLIDES`, `_FLASHCARDS`, `_QUIZ`, `_TRANSLATE` | Model per task. Defaults: inkling-2-small for outline/glossary, glm-5.4 for slides/flashcards/quiz, gemma4:31b for translation, until evals say otherwise |
| `DATABASE_URL` or `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_SSLMODE=require` | Postgres connection (host and port point at the local end of the SSH tunnel at runtime) |
| `PAPERBRIEF_SECRET_KEY` | Session signing key |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | Google sign-in client, written by the deploy script |
| `PAPERBRIEF_ADMIN_EMAILS` | Comma list of admin accounts for the admin page |
| `PAPERBRIEF_DAILY_LIMIT` | Default `2` |
| `PAPERBRIEF_DAY_TZ` | Time zone for the daily reset, `Asia/Bangkok` (decided: resets at midnight Bangkok time) |
| `PAPERBRIEF_PUBLIC_URL` | `https://paperbrief.devnadeem.com` |
| `DB_SSH_HOST`, `DB_SSH_USER`, `DB_SSH_KEY_PATH`, `DB_TUNNEL_LOCAL_PORT` | SSH tunnel settings for the database (names to confirm in Phase 0; the key file lives outside the repo) |

### 4.1 DB access: SSH tunnel, credentials from Secret Manager (decided)

The database is reached through an SSH tunnel. No IP is added to the DigitalOcean trusted sources.

`scripts/deploy_env.sh` on oracle-arm:
1. Reads the DB secrets with `gcloud secrets versions access latest --secret=<name> --project=nadeem-personal`: `digital_ocean_db_host`, `digital_ocean_db_port`, `digital_ocean_db_username`, `digital_ocean_db_password`, and the SSH key secret (name to be confirmed in Phase 0, likely inside `digital-ocean-cred`). It also reads `ollama_api_key` (-> `PAPERBRIEF_API_KEY`) and `google_oauth_client_id` / `google_oauth_client_secret` (-> `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET`).
2. Writes DB values into `.env` (chmod 600) and the SSH key into a chmod-600 file outside the repo (for example ``/.ssh/paperbrief_do`, never in the project folder), keeping other keys already in `.env` (such as the Ollama key) untouched.
3. Never prints secret values, never echoes them, never logs them. Uses `set +x`.
4. Also pulls the Google OAuth client values the same way (section 5.1).

Tunnel: the app (and migrations) connect to `127.0.0.1:<local port>`, forwarded over SSH to the DigitalOcean DB host and port. Phase 0 decides how to find the SSH jump target (names only, no values printed): it may be a droplet or bastion that can reach the managed DB privately, or the DB host itself if it allows SSH. If the jump target or SSH user is not in the secrets, report it as a blocker and ask Nadeem.
- Run the tunnel as a supervised service (a systemd user unit, or an autossh-style unit) with auto-restart, `ServerAliveInterval` keepalives, and strict host key checking (record the host key once, after Nadeem confirms it).
- With docker compose, the app container reaches the tunnel on the host (host network or `host.docker.internal` mapping), or the tunnel runs as its own container.
- DB sslmode stays `require` even through the tunnel if the managed DB demands it.
- The app shows a clear error on `/healthz` and the admin page when the tunnel or DB is down.

Fallback, only if gcloud access stops working: Nadeem places the values in `.env` himself.

### 4.2 Database isolation
- Nadeem created the database on DigitalOcean himself. Its name is **`paperbrief`**. Use it (`DB_NAME=paperbrief`). Do not create another database.
- A dedicated user or schema inside it is optional. Prefer a `paperbrief` schema if the shared credentials also reach other databases, so the tables live in one clear place. Do not create DB users unless Nadeem asks.
- The username and password come from the `digital_ocean_db_*` secrets. If those credentials are admin-level on the whole cluster, the app must still only touch the `paperbrief` database.
- Never drop or alter tables outside the Paperbrief database or schema.

Rules: keys and passwords are never printed, logged, committed, or shown on any page. Pages may show model names only.

---

## 5. Auth, library and status

### 5.1 Auth: Google sign-in (decided)
- **Google sign-in** (OIDC with Authlib). Nadeem chose it, and no email magic link in v1.
- **Exact URLs (fixed, do not change):** authorized JavaScript origin `https://paperbrief.devnadeem.com`. Redirect URI `https://paperbrief.devnadeem.com/auth/google/callback`. The app route is `/auth/google/callback`. Nadeem whitelists these in Google Cloud.
- **Decided (Nadeem, during Phase 0): reuse the existing `google_oauth_client_id` / `google_oauth_client_secret` client.** The text below is the original Phase 0 question and is kept for history.
- OAuth client: Phase 0 recommends one of (a) reuse the existing `google_oauth_*` client, only if it is the client Nadeem whitelisted these URLs on, or (b) a dedicated Paperbrief client. Nadeem is whitelisting the URLs now, so Phase 0 reads the secret **names** and reports which client they belong to without printing values. The client id and secret go into `.env` through the deploy script (`GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`).
- Sessions: signed, HTTP-only, secure, SameSite=Lax cookies. Only a verified email from Google is accepted. Keep `/login`, `/auth/google/login`, `/auth/google/callback`, `/logout`.
- Behind the Cloudflare tunnel the app must build the redirect URI as `https://`, so run uvicorn with proxy headers trusted from localhost only (`--proxy-headers`, `--forwarded-allow-ips=127.0.0.1`) or set the public base URL in config (`PAPERBRIEF_PUBLIC_URL=https://paperbrief.devnadeem.com`).
- Keep auth behind one small interface, so another login method can be added later.
- Tests use a fake OIDC provider. A dev-only login (`PAPERBRIEF_DEV_LOGIN=1`) may exist for local tests, must be off in the deployed app, and a test asserts it is off by default.
- Admin: `PAPERBRIEF_ADMIN_EMAILS=nadeem.sajjad.1991@gmail.com` (an email is not a secret, but keep it in `.env` and not hard-coded).

### 5.2 Library
- Pages: My Library (collections as simple sets, plus Unsorted), collection view, paper view.
- Actions: create, rename, delete a collection (papers go back to Unsorted), move a paper into or out of a collection, remove a paper from the library.
- New account: the 3 sample papers are added to Unsorted. Removing them removes only that user's copy link.
- Every query is scoped to the logged-in user. A user can never open another user's paper, job or collection by id.

### 5.3 Status
- `/me/status`: the user's own jobs with stage progress, errors in plain words, and today's remaining paper count.
- `/admin/status` (admin only, decided: behind Nadeem's Google login): current phase, phase checklist, test and eval results, commit hash, app uptime, queue length, key set yes/no. Returns 404 for non-admins.
- `/healthz`: `ok`.

---

## 6. The 3 features

### 6.1 Explainer slides (A)
HTML slides that feel like interactive simulators and tell a story like a teacher, with examples. Animations are HTML/CSS/JS and GIF-like loops. No Manim.

Story arc, in order:
1. **Problem statement:** what problem exists, in plain words.
2. **Background:** why the problem matters, with a simple example.
3. **Before this paper:** how people did it before, and what went wrong.
4. **The paper's story:** how the idea came, what research they did, what they found, how it solved the problem.
5. **The full technique:** step by step, with a small interactive or animated example (for example step through attention weights on a short sentence).

Level: easy, not childish, reads like a story. Controls: next/previous, keyboard arrows, progress bar, works on a phone.

Grounding: every factual claim about the paper carries a short quote copied word for word from the paper, with a page number. Background and "before" slides may use general knowledge, but must be labelled "Background" and any unsure point goes to the "Unsure" box.

Output: slides as structured JSON, rendered by one shared slide player (templates for title, text + example, step-through animation, comparison "before vs after", quote card). The model fills templates and data, it does **not** write JavaScript or HTML. This keeps output safe and animations consistent.

### 6.2 Flash cards (B)
- About 10 to 25 cards per paper: key concepts, terms, and "why" questions.
- Flip on click or tap, next/previous, shuffle. Front: term or question. Back: short explanation, plus the supporting quote when it is a claim about the paper.

### 6.0 UI and motion (applies to all features)
Very aesthetic and education-friendly. Smooth animation students will love: slide transitions, card flips, quiz feedback, micro-interactions. Motion is CSS/JS written by us in the shared player and templates, never by the model. `prefers-reduced-motion` is respected, with the same content shown without movement. Palette, type and motion rules are in `docs/REQUIREMENTS.md`, "Design direction".

### 6.3 Quiz bank (C)
- **100 MCQs per paper**, interview-style, realistic interview difficulty, 4 options, one correct, short explanation.
- Each attempt shuffles the bank and serves **10**. Score shown at the end, with correct answers and explanations.
- No performance history stored.
- Each question stores its supporting quote ids, and a difficulty tag (easy/medium/hard) with most questions medium or hard.
- Generating 100 good questions: generate in batches (for example 5 batches of about 20, each focused on different sections), drop duplicates and invalid items, and top up until 100 valid ones. If fewer than 100 valid questions can be made, store what passed and show the real count.

---

## 7. Workflow diagram (draw first)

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
  T --> SAVE[(DigitalOcean DB<br/>via SSH tunnel)]
  SAVE --> VIEW[Slides, flash cards, quiz,<br/>user status page]
  SM[Secret Manager<br/>nadeem-personal] -->|deploy script| ENV[.env chmod 600 + SSH key file]
  ENV --> TUN[SSH tunnel service]
  TUN --> SAVE
  ENV --> WEB
  M{{Ollama cloud<br/>https://ollama.com/v1}} <--> PIPE
```

---

## 8. Data model (first draft)

- `users`: id, provider, provider_sub, email, display name, target language, created_at.
- `collections`: id, user_id, name. One level only.
- `papers`: id, owner_user_id (NULL for the shared samples), sha256 of PDF, title, source language, extracted English text, page markers, is_sample, pdf_deleted_at. Private per owner (Amendment 7). The PDF itself is never stored (Amendment 8). Full schema in `src/paperbrief/models.py`.
- `library_items`: user_id, paper_id, collection_id (nullable = Unsorted), added_at, removed flag.
- `jobs`: id, user_id, paper_id, status, stage, error, created_at, counts toward daily limit.
- `artifacts`: paper_id, kind (outline, slides, flashcards, quiz), language, JSON content, model names, gate result.
- `daily_usage`: user_id, day, count.

Generated content is shared per paper and language. A user's library only links to papers.

---

## 9. Pipeline

1. **Validate:** real PDF, size limit (default 20 MB), page limit (default 60).
2. **Extract:** text per page with markers, sections. Reject scanned PDFs (no OCR).
3. **Language:** detect the paper language. If not English, translate the extracted text to English with `gemma4:31b` in chunks, keeping page markers. Quotes are then checked against the **English text used for generation**. For non-English papers, show quotes as translated passages and label them "translated from <language>", because they are not word for word from the original. (Decision to confirm with Nadeem only if he objects.)
4. **Outline** (and glossary-type work) with the outline model.
5. `--dry-run` stops here.
6. **Generate** slides, flash cards, quiz bank. Each can run as its own job stage, so one failure does not lose the others.
7. **Quote gate** (section 10).
8. **Translate** artifacts to the user's target language on demand, cached per paper and language. Quotes stay in English with the translation shown under them, so grounding is kept.
9. **Save** artifacts and mark job done.

Daily limit: count a new upload when the job is accepted. Re-opening or translating an existing paper does not count. Failed jobs caused by our error do not count. Day boundary uses `PAPERBRIEF_DAY_TZ`.

Uploads: delete the uploaded PDF after extraction, keep extracted text and generated content. Say this on the upload page.

Resume: stages are saved. `--resume` in the CLI skips finished papers in a folder. Web jobs continue from the last finished stage after a restart.

---

## 10. Quote gate and evals

| # | Check | Pass rule | Type |
|---|---|---|---|
| G1 | Quotes verbatim | Every kept quote appears word for word in the English generation text (normalised) | hard |
| G2 | Slide claims grounded | Every factual slide claim about the paper cites a valid quote | hard |
| G3 | Quiz grounded | Every kept MCQ cites a valid quote, has 4 options and one correct answer | hard |
| G4 | Quiz size | 100 valid MCQs, or the real count shown | warning below 100 |
| G5 | Duplicates | No near-duplicate MCQs or cards | warning |
| G6 | Flash cards | 10 to 25 cards, each with a back | hard |
| G7 | Story arc | Slides cover the 5 arc parts in order | hard |
| G8 | Difficulty | At least 60% of MCQs tagged medium or hard, checked by a judge model in evals | warning |
| G9 | HTML safe | Model text escaped, no model-written scripts | hard |
| G10 | Secrets | No key or DB password in outputs, logs, pages | hard |
| G11 | Dry run | Outline only, at most one model call | hard |
| G12 | Translation | Translated artifacts keep the same structure and counts as English | hard |

Failed quotes: one repair call, then drop. Items left without support are dropped (quiz, cards) or labelled (slides).

**Evals:** on the 3 sample papers, compare `inkling-2-small`, `glm-5.4`, `gemma4:31b` and maybe one or two similar-cost models, per task (outline, slides, flash cards, quiz, translation). Record gate pass, quote pass rate, JSON validity, judge scores for story quality and interview difficulty, time and tokens. Save `evals/results.md`, show a summary on the admin status page, and set the model per task from results. Log choices in `NOTES.md`.

---

## 11. CLI

```bash
paperbrief make paper.pdf -o out/              # slides, flash cards, quiz bank as HTML + JSON
paperbrief make paper.pdf --dry-run            # outline only
paperbrief make papers/ --resume               # folder, skip finished papers
paperbrief make paper.pdf --lang hi            # translate output to Hindi
paperbrief check out/<slug>/                   # rerun the gate
paperbrief serve                               # web app
paperbrief eval --models inkling-2-small,glm-5.4,gemma4:31b
```

The CLI works without the database and writes files to disk. It reads model settings from `.env`.

---

## 12. Phases

Every build phase ends with: full test suite green (including earlier phases), ruff clean, app redeployed on 8400 with restart, status updated, an **AI audit**, **Nadeem's check on the URL**, **one commit**, then stop.

### Phase 0. Prerequisites (docs, no building)
- Save `PLAN.md` and `PHASE0_ANSWERS.md` verbatim into `docs/`. Write `docs/REQUIREMENTS.md` for v4: scope from `PHASE0_ANSWERS.md`, 3 features, auth, library, limits, DB access over SSH, secret flow, mermaid diagram.
- **DB over SSH:** list the Secret Manager secret **names** that hold the SSH key and any jump host and user (names only, never values). Say which engine and version the DB is if it can be learned without printing secrets. Propose the tunnel design (section 4.1). Do not add any IP to trusted sources. The database `paperbrief` exists. In Phase 0 you may open the tunnel and run a read-only check (engine and version, that the `paperbrief` database is reachable) only if it can be done without printing secrets; otherwise leave the connection test to Phase 1.
- **OAuth:** read the `google_oauth_*` secret names, recommend reuse of the existing client or a dedicated Paperbrief client, using the fixed redirect URI `https://paperbrief.devnadeem.com/auth/google/callback` and origin `https://paperbrief.devnadeem.com`.
- Check Ollama model tags against `https://ollama.com/v1/models` (the list needs no key). Mark live completions as unverified until the key is set.
- Propose 2 to 3 openly licensed candidates each for the medical-adjacent general-audience paper and the human-psychology paper, with licence and link, in `docs/SAMPLE_CANDIDATES.md`.
- Commit docs only (git init with the nadeemcite identity, no GitHub repo, no push). Stop and report: DB approach, model tags, candidates, OAuth recommendation, blockers.
- **Commit:** `Phase 0: requirements v4, DB over SSH, OAuth and sample candidates`

### Phase 1. Auth, library, DB, status
- App skeleton, deploy env script, SSH tunnel service, DB connection through the tunnel, migrations, data model (in the `paperbrief` database).
- Google sign-in on the exact paths in 5.1, sessions, logout. Admin by `PAPERBRIEF_ADMIN_EMAILS`.
- Library with collections and Unsorted, sample papers for new accounts (the 3 picked by Nadeem), remove and move.
- User status page, admin status page, `/healthz` (shows tunnel and DB state). Run with docker compose or a systemd user service with restart.
- **Outcome:** Nadeem signs in with Google on the URL, sees his library with the 3 samples, makes a collection, moves and removes papers, sees both status pages.
- **Tests:** user isolation, collection rules, new-account samples, admin-only access (404 for others), OAuth redirect URI is exactly the fixed one, dev login off by default, env script never prints secrets, tunnel down gives a clear error, migrations up.
- **Commit:** `Phase 1: Google login, library, database and status pages`

### Phase 2. PDF ingest, job queue, daily limit, pipeline core
- Upload (any language), validation, extraction, language detection, English translation of non-English text, outline, `--dry-run`, CLI `make` and `--resume`.
- DB-backed job queue and worker, progress on the user status page, 2 papers per user per day.
- Quote gate module and `paperbrief check`.
- **Outcome:** a user uploads a paper, sees job progress, the outline is stored, the third upload in a day is refused with a clear message.
- **Tests:** validation, scanned PDF, language detection, daily limit and day boundary, queue restart resume, user isolation on jobs, gate basics. Phase 1 tests still pass.
- **Commit:** `Phase 2: upload, job queue, daily limit and pipeline core`

### Phase 3. Explainer slides (DONE)
- Slide JSON schema, story arc generation, template slide player with animations, quote cards, background labels, Unsure box, grounding checks.
- **Outcome:** a paper in the library opens story-style animated slides on the URL, on desktop and phone.
- **Tests:** arc order, template rendering, escaping, grounding, player navigation. Earlier tests pass.
- **Commit:** `Phase 3: explainer slides`

### Phase 4. Flash cards, quiz bank, translation
- Flash cards with flip and shuffle. Quiz bank of 100 with batch generation, dedupe, top-up, attempts of 10 shuffled, score at end. Translation of all three features to a target language with gemma4:31b, cached.
- **Outcome:** from a paper page, Nadeem can use slides, flash cards and a 10-question quiz, and switch language.
- **Tests:** card counts, quiz validity and dedupe, 10 served and shuffled, score, translation structure, earlier tests pass.
- **Commit:** `Phase 4: flash cards, quiz bank and translation`

### Phase 5. Evals, Docker, CI, docs and report
- Evals across models and tasks, model-per-task choice.
- `Dockerfile` (arm64 or multi-arch), `docker-compose.yml` with `restart: unless-stopped`, `127.0.0.1:8400:8400`, `.env` at runtime only, `.dockerignore` excludes `.env`.
- GitHub Actions CI: ruff, pytest with fake model and SQLite or Postgres service, Docker build. No secrets in CI.
- README, `REPORT.md` (built features, gate and eval results, model choices, limits, cuts, later ideas such as Manim and quiz history).
- **Outcome:** URL up and restarting, CI green, eval summary on admin status, report done.
- **Commit:** `Phase 5: evals, Docker, CI, README and report`

Creating or pushing the public repo is done only when Nadeem says so.

---

## 13. Acceptance criteria

1. A user logs in on https://paperbrief.devnadeem.com and sees their own library.
2. New accounts get the 3 sample papers and can remove them. Collections are one level, others are Unsorted.
3. A user can upload a PDF in any language and get slides, flash cards and a quiz bank in English, and in a chosen target language.
4. Only 2 new papers per user per day.
5. Slides follow the story arc, are animated, and factual claims carry verbatim quotes.
6. Quiz bank has up to 100 interview-style MCQs, each attempt serves 10 shuffled, score at end, no history stored.
7. Users see only their own papers, jobs and status.
8. CLI works locally with `--dry-run` and `--resume`, without the database.
9. No secrets in git, logs, outputs or pages.
10. App restarts on its own. Docker arm64 image builds, CI green, `REPORT.md` exists.

---

## 14. Git rules
- One commit per phase, plain messages.
- Never `--no-verify`. Never force-push. Never touch hooks.
- Never commit `.env`, keys, passwords, private host names or IPs.

---

## 15. Notes for the coding agent
- Keep functions small and typed.
- Model calls: OpenAI SDK, Chat Completions format only. Never Ollama's native API or the `ollama` package.
- Reasoning models (glm-5.4, inkling-2-small) spend tokens on hidden reasoning even for a one-word reply (41 and 52 completion tokens for "pong"), so set generous `max_tokens`.
- The model fills JSON templates. It never writes HTML or JS that runs in the browser.
- If the model breaks a rule, fix the prompt or checks, not by loosening the gate.
- Do not change tunnel, firewall, gcloud auth or other databases. Report blockers.
- Stop after each phase.

---

## 16. Decisions and what is still open

Decided (Nadeem, 13 Dec 2026):
- Login: Google sign-in. Callback `/auth/google/callback`, origin and redirect on `https://paperbrief.devnadeem.com`.
- DB access: direct TLS (`verify-full`, CA from `digital-ocean-cred`), no SSH tunnel (Amendment 6). No IP added to trusted sources.
- Admin page: `/admin/status` behind Nadeem's Google login, admin email `nadeem.sajjad.1991@gmail.com`.
- Daily limit: 2 new papers per user, resets at midnight Asia/Bangkok.
- Database: DigitalOcean database named `paperbrief`, already created by Nadeem.

Decided later the same day (see Amendments at the top): reuse the existing Google OAuth client, Ollama key comes from Secret Manager (`ollama_api_key`), OpenAI SDK only for model calls, UI quality requirement.

Still open:
1. The 2 sample papers (medical-adjacent and psychology), picked by Nadeem from `docs/SAMPLE_CANDIDATES.md`. Needed before Phase 1 ends. Also the "Attention Is All You Need" licence question in that file.
2. SSH jump host and user (and the SSH key itself): Phase 0 found none of these in Secret Manager, see `docs/REQUIREMENTS.md`. Needed in Phase 1.
3. Approval of the design direction in `docs/REQUIREMENTS.md`. Needed before Phase 1 UI work.

---

## 20. Cut first if time runs short
1. Slide animation variety: keep 2 or 3 animation templates.
2. Translation caching polish.
3. Quiz difficulty judge in evals.
4. Extra eval models beyond the three named.
5. Collection rename UI details.
6. Flash card shuffle animation.

Never cut: login and user isolation, DB over verified TLS (no trusted-sources change), daily limit, quote gate, `--dry-run`, `--resume`, escaping, the 3 features in basic form, status pages, restart policy, Docker, CI, `REPORT.md`.
