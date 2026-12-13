# Paperbrief: Phase 0 answers (Nadeem, 13 Dec 2026)

Recorded from Nadeem's reply. The checklist text is from PHASE0_CHECKLIST.md.

| # | Question | Answer | What it means for the plan |
|---|---|---|---|
| 1 | Web app: should users upload a paper PDF on the page? | Haan | Upload is in. Papers can be in any language. Content is generated in English, then translated to the user's target language with gemma4:31b. GLM may be strong on papers, but evals decide the best model per task. |
| 2 | Should the page offer sample papers? | Haan | 3 samples: "Attention Is All You Need", one medical-adjacent but general-audience paper, one human-psychology paper. The agent proposes openly licensed candidates for Nadeem to pick. |
| 3 | Should the CLI stay, with --dry-run and --resume? | Haan | Public repo, so anyone can run it locally, CLI only. |
| 4 | Should the Manim video be in v1? | Nahi, abhi rehne do | No Manim in v1. Later. |
| 5 | Is the subdomain paperbrief.devnadeem.com OK? | Haan | Nadeem added the hostname on the Cloudflare tunnel. |
| 6 | Should the page be public, with no password? | Nahi | Users log in and keep their own library of papers. |
| 7 | Should upload be limited? | Limit given | 2 new papers per user per day. |
| 8 | Is MIT OK as the licence? | Public repo | Public repo nadeemcite/paperbrief, MIT. |
| 9 | Outline and glossary on inkling-2-small:cloud? | Haan | Starting choice, still checked by evals. |
| 10 | Explainer, quiz, build note on glm-5.4? | Haan | Starting choice, still checked by evals. |
| 11 | Manim scene scripts on glm-5.4? | Manim abhi nahi, next kabhi | Not needed in v1. |
| 12 | Evals may try gemma4:31b-cloud and similar-cost models? | Haan | Yes. |
| 13 | Demo paper "Attention Is All You Need" OK? | Haan | Plus the other two samples. A new account gets all 3 samples in its library and can remove them. Library supports one-level collections (simple sets). Papers not in a collection are "Unsorted". |
| 14 | Should the /status page be public? | Naa | Each user has their own status page showing their jobs. Proposal: Nadeem's phase-progress view is an admin-only page behind his login. |
| 15 | Keep Three.js and voice-over out of v1? | Abhi simple explainers | Simple explainers only for now. |

## New product scope from Nadeem (v1, 3 features)

1. **Explainer slides:** HTML slides that feel like interactive simulators and tell the story like a teacher, with examples, using animated HTML/CSS/JS and GIF-like animations. Order: problem statement, background of the problem, how it was done before the paper and what went wrong, the paper's story (how the idea came, what research they did, what they found, how it solved the problem), then the full technique explained. Easy level, but not childish. It should read like a story.
2. **Flash cards** to remember the key concepts.
3. **Quiz bank:** 100 interview-style MCQs per paper, realistic interview difficulty, with options because it is for preparation. Each attempt shuffles and serves 10. Show the score at the end. No performance history for now.

## Database and secrets (see also Later answers)

- Database: DigitalOcean managed DB. All details are in a Google Cloud project's Secret Manager.
- How the credentials reach the server: decided. A deploy script on oracle-arm reads digital_ocean_db_host, digital_ocean_db_port, digital_ocean_db_username and digital_ocean_db_password from Secret Manager (project nadeem-personal, gcloud already authenticated) into a chmod-600 .env, never printed or committed. The SSH key for the tunnel comes from Secret Manager too. See Later answers: no trusted-sources change, database `paperbrief` already exists.

## Later answers (13 Dec 2026)

- **Login:** Google sign-in. Fixed paths: authorized JavaScript origin `https://paperbrief.devnadeem.com`, redirect URI `https://paperbrief.devnadeem.com/auth/google/callback` (app route `/auth/google/callback`). Nadeem is whitelisting these in Google Cloud. Which OAuth client (reuse a `google_oauth_*` secret set or a dedicated Paperbrief client) is recommended in Phase 0.
- **Database access:** do NOT add any IP to the DigitalOcean trusted sources. Access is over an SSH tunnel with the key from Secret Manager (project nadeem-personal, likely in `digital-ocean-cred`; names only, never print values). The DB host, port, username and password are in the `digital_ocean_db_*` secrets.
- **Database:** Nadeem created it. Name: **`paperbrief`**. No need to create a database. A dedicated user or schema is optional.
- **Admin page:** `/admin/status` behind Nadeem's Google login, admin email nadeem.sajjad.1991@gmail.com (default accepted).
- **Daily limit reset:** midnight Asia/Bangkok (default accepted).
- **Sample papers:** Phase 0 proposes openly licensed candidates, Nadeem picks.

## Updates during Phase 0 (13 Dec 2026)

- **OAuth: reuse.** Secrets `google_oauth_client_id` and `google_oauth_client_secret` in project `nadeem-personal` (project number 597120914452). No `paperbrief_*` OAuth secrets. Fixed URLs unchanged: origin `https://paperbrief.devnadeem.com`, redirect `https://paperbrief.devnadeem.com/auth/google/callback`. Nadeem whitelists them.
- **Ollama key:** secret `ollama_api_key`, base URL `https://ollama.com/v1`. Because it is available, model tags are verified live in Phase 0 (key kept in a shell variable only, never printed or stored).
- **Database and SSH:** `digital_ocean_db_host`, `digital_ocean_db_port`, `digital_ocean_db_username`, `digital_ocean_db_password` and `digital-ocean-cred` are already in Secret Manager. Only the DB name `paperbrief` is new, and the database exists. The deploy script (`scripts/deploy_env.sh`, Phase 1) reads all of these with `gcloud secrets versions access` into a chmod-600 `.env`, and the SSH key into a chmod-600 file outside the repo. No IP is added to DigitalOcean trusted sources. SSH only.
- **Model API format:** use ONLY the OpenAI SDK and the OpenAI Chat Completions format for every model call (`client.models.list()`, `client.chat.completions.create()`). Never Ollama's native API or the `ollama` Python client. Base URL, key and model per task come from env, so any OpenAI-compatible provider can be swapped in. Applies to verification, evals and tests too.
- **UI quality:** the UI must be very aesthetic and education-friendly, with really nice smooth animations students will love: thoughtful typography, colour, micro-interactions, slide transitions, card flips, quiz feedback. A design direction (palette, type, motion principles, reduced-motion support) is in `docs/REQUIREMENTS.md` for Nadeem's approval.

## Still open

- The 2 sample papers besides "Attention Is All You Need" (Nadeem picks from `docs/SAMPLE_CANDIDATES.md`), and the licence question on "Attention Is All You Need" itself.
- The SSH jump host, user and key, if they are not in Secret Manager. Phase 0 found no SSH key, host or user there (see `docs/REQUIREMENTS.md`), so this is a blocker for Phase 1.
- Approval of the design direction.

## Phase 1 decisions (Nadeem, 13 Dec 2026)

- **Database:** connect directly over TLS, `sslmode=verify-full`, with the Secret Manager entry `digital-ocean-cred` (the DB CA certificate) as the root cert. **No SSH tunnel.** The SSH blocker is closed. DB name `paperbrief`.
- **Sample papers for new accounts:** Kaptchuk, "Placebos without deception" (CC0); Kross, "Facebook use predicts declines in subjective well-being" (CC BY); and, instead of "Attention Is All You Need", an openly licensed (CC BY or CC0), well-known AI/ML paper. The agent picks one, verifies its licence on the source page, and proposes it for Nadeem.
- **Legal safeguards in v1:**
  1. Everything is private per user. No public share links, no search of user uploads.
  2. **Delete only the original PDF file after text extraction.** The extracted content is kept, private to the owning user (correction by Nadeem): full text with page and section structure, chunks, figure and table captions, metadata, and a "paper memory graph" (concepts, definitions, relations, links to source quote spans). The schema is designed in Phase 1 so chat with paper, notes, deeper study and RAG (pgvector if available on DigitalOcean) can build on it. Populating the graph is Phase 2's pipeline.
  3. Mandatory checkbox before any upload or link-add: the user confirms they own the paper, it is open access, or they obtained it legitimately. The confirmation rule and the record design are built in Phase 1. The live upload form comes with ingest in Phase 2.
  4. `/terms` and `/privacy` pages: users are responsible for what they upload, the PDF file is deleted while extracted content is kept privately for the owner, takedown contact, account removal for repeat infringers. A placeholder is shown only if Nadeem has not given a contact (open question).
  5. Besides upload, a paper can be added by an arXiv or DOI open-access link. Design and data model in Phase 1, the fetch itself in Phase 2.
- **Deployment:** app on 127.0.0.1:8400 with a restart policy so `https://paperbrief.devnadeem.com` is live.
