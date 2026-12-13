# Notes (decisions, how to run, how to deploy)

Source of truth: `docs/PLAN.md` (v4 plus Amendments). Phase answers: `docs/PHASE0_ANSWERS.md`. Requirements and design direction: `docs/REQUIREMENTS.md`.

## Decisions log

| Date | Decision | Why |
|---|---|---|
| 13 Dec 2026 | DB over direct TLS, `sslmode=verify-full`, CA from Secret Manager `digital-ocean-cred`. No SSH tunnel, no trusted-sources change. | Nadeem's Phase 1 brief. |
| 13 Dec 2026 | Papers are private per user. Only the 3 licensed samples are shared rows. | Legal safeguard 1. Changes PLAN section 8 ("shared by hash"). |
| 13 Dec 2026 | Delete only the original PDF after extraction. Keep extracted content and a paper memory graph, private to the owner. | Nadeem's correction to safeguard 2. Schema built now, populated in Phase 2. |
| 13 Dec 2026 | Consent statement is versioned and sha256-hashed, stored in `upload_confirmations` before any `paper_sources` row. | Legal safeguard 3. |
| 13 Dec 2026 | pgvector installed in the `paperbrief` DB. `chunk_embeddings.embedding_vec` has no fixed dimension and no index yet. | Embedding model is not chosen. Add the index in the RAG phase. |
| 13 Dec 2026 | CSP forbids inline script and style. No `style=` attributes or inline handlers in templates. | Security. A test enforces it. |
| 13 Dec 2026 | `/styleguide` is public (design tokens only, no user data). | Judge the design on the URL. |
| 13 Dec 2026 | Removing a paper from a library deletes the link row (and the paper if the user owns it). No soft-delete. | Simpler privacy story. |

## Run

```bash
uv sync                                  # creates .venv
scripts/deploy_env.sh                    # reads Secret Manager into .env (chmod 600), never prints values
.venv/bin/paperbrief migrate             # alembic upgrade head
.venv/bin/paperbrief serve               # 127.0.0.1:8400
.venv/bin/pytest -q && .venv/bin/ruff check .
```

Tests use SQLite and never touch the live database.

## Deploy

`scripts/install_service.sh` installs `deploy/paperbrief.service` as a systemd user service (linger enabled, `Restart=always`) and restarts it. Cloudflared already maps `paperbrief.devnadeem.com` to `http://localhost:8400`. The tunnel, firewall and gcloud auth are never changed by this project.

## Status pages

- `/healthz`: `ok` or `database unreachable`, no hosts or credentials.
- `/me/status`: per user (papers, today's usage, limit).
- `/admin/status`: only for the admin email in `PAPERBRIEF_ADMIN_EMAILS`, 404 for everyone else. Shows phase progress from `var/status.json`.
- Refresh phase progress: `scripts/update_status.sh <finished phase>` (runs pytest and ruff, records the commit; `var/` is git-ignored).

## Phase 2: upload, job queue and pipeline core

- Add a paper by PDF upload (ownership tick-box required) or by arXiv/DOI link (open access only, no Unpaywall, no user email sent anywhere). Links go through `SafeHttp`: https on 443 only, every resolved address must be public, connect to the checked IP, manual redirects, size and time caps.
- Pipeline stages: fetch (links), extract, language, translate (non-English to English with `PAPERBRIEF_MODEL_TRANSLATE`), chunk, outline, memory (concepts, definitions, relations, quote spans). The original PDF is deleted as soon as extraction is saved; text, chunks, captions, metadata and the memory graph stay, private to the owner, and cascade on delete.
- Quote gate (G1): a quote counts only if it appears verbatim in the source (letters and digits, Unicode-normalised, 25 to 700 characters). One repair call, then the quote is dropped. A concept without a verified quote is dropped. Quotes from translated papers carry a "translated" label.
- Queue: a `jobs` table claimed with `FOR UPDATE SKIP LOCKED` (user jobs before sample jobs). Stages are checkpointed in `stages_done`, so a restart resumes where it stopped; running jobs are requeued at start-up (3 attempts).
- Daily limit: 2 new papers per user per Asia/Bangkok day, counted when the upload is accepted. Duplicates, refused uploads and samples cost nothing; a failed job returns the allowance once.
- Worker: runs inside the web process when `PAPERBRIEF_RUN_WORKER=1` (set in `deploy/paperbrief.service`). Uploads wait in `var/uploads` (`PAPERBRIEF_UPLOAD_DIR`) only until extraction finishes.
- Progress: `/me/status` shows a progress bar and plain-language steps, updated by polling `/me/jobs.json` (no inline script or style, because of the CSP).
- `max_tokens` defaults to 16000 (`PAPERBRIEF_MAX_TOKENS`) so reasoning models have room to think.
- Embedding vector column has no fixed dimension and no index until Phase 5 picks the model.

CLI:

```bash
paperbrief make paper.pdf -o out/            # whole pipeline, resumes an unfinished folder
paperbrief make paper.pdf -o out/ --dry-run  # extract, language, outline only (at most 1 model call)
paperbrief make paper.pdf -o out/ --resume
paperbrief check out/                        # quote gate, secret scan, dry-run rules
paperbrief worker                            # run the queue on its own
paperbrief process-samples                   # queue and run the 3 samples
```

Known limits: a hostile PDF is bounded by page and size caps only (no per-page time limit); captions are not translated; a dry run on a non-English paper outlines the original text.

## Phase 3: explainer slides

- `slides` is the seventh pipeline stage (after `memory`). The model returns JSON only, one call per story part (glm-5.4, `max_tokens` x2 = 32000). Jinja renders every slide on the server, so all paper-derived text is escaped. No JSON or HTML from the model is ever put in a script tag.
- Deck shape: title, then problem, background, before, story, technique (in that order, enforced by code), then a recap. Kinds: text, steps (animated flow with optional highlighted example words), compare (draggable before/after), quote card (highlighter sweep), title, recap. Demos are labelled "Illustration".
- Grounding: a claim points at a memory quote by number or carries a new quote that must pass the verbatim gate (G1) with at most one repair call. Quotes that fail are not kept; the claim goes to the slide's "Unsure" box. Slides of general knowledge are labelled "Background". A slide with no verified quote is marked ungrounded and says so. The grounding report is stored as the artifact's `gate_result` and shown on the recap. `paperbrief check` also re-checks slide quotes.
- Player (`static/js/slides.js`): arrows, PageUp/PageDown, Space, Home/End, swipe, buttons, `#sN` deep links, five-part progress strip, ARIA live announcements. It only toggles classes and data attributes and sets CSS variables through the CSSOM, so the CSP stays strict. Without JavaScript all slides are listed on one page. Demos pause when reduced motion is on.
- Resume: a slides failure after `memory` is done requeues the job and runs only the slides (3 attempts). After that the paper stays ready (never marked failed, no refund) and the owner can press "Make the slides" on the paper page. `Worker.enqueue_missing_slides()` runs at start-up and from `process-samples` and queues a slides-only job for every ready paper without slides (gives up after 2 failed jobs, unless the owner asks).
- `/me/status` shows the new step "Make the story slides" for the signed-in person's own jobs only. Slides are visible only through the owner's library link (404 for anyone else).
- Takedown email: `TAKEDOWN_EMAIL` (default `paperbrief@devnadeem.com`), defined once in `config.py`, shown on /terms and /privacy.

- Slide-player layout bug (fixed): the landing hero's `.slide { position: absolute }` rule also matched the player's `<section class="slide">`, so decks piled on top of each other. The hero rules now live under `.stack`. Also fixed in the same pass: grid min-content stretching the page on phones, the page jumping when `history.replaceState` met a matching `id`, a fade-out flash of the whole pile on first paint, the bar's Next button never disabling on the last slide, and the stage not fitting the window. Static URLs now carry `?v=<version>-<hash of the static files>` so a CDN or browser never keeps an old stylesheet after a deploy.
- Rule that came out of it: UI work is checked in a real browser (`tests/test_slides_browser.py`, and screenshots) and not only through HTML/CSS string tests.

## Open points

- Google OAuth: origin and redirect URI whitelist and "In production" consent screen are unverified until the first real sign-in.
- Embedding model and dimension for RAG are decided in Phase 5 evals.
- `HEAD` requests return 405.
- Browser tests need Playwright and Chromium (`uv pip install -e '.[browser]'`, then `.venv/bin/playwright install chromium`); `tests/test_slides_browser.py` skips itself without them. Chromium for arm64 works on this box.
