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

## Open points

- Takedown contact shows a visible placeholder until `PAPERBRIEF_CONTACT_EMAIL` is set.
- Google OAuth: origin and redirect URI whitelist and "In production" consent screen are unverified until the first real sign-in.
- Embedding model and dimension for RAG are decided in Phase 5 evals.
- `HEAD` requests return 405.
- No headless browser exists on this box, so the UI was checked through tests (structure, headers, CSP) and not visually.
