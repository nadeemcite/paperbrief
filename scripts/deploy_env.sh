#!/usr/bin/env bash
# Pull Paperbrief secrets from Google Secret Manager into a chmod-600 .env.
#
# - Reads: digital_ocean_db_host/port/username/password, digital-ocean-cred (DB CA cert),
#          google_oauth_client_id, google_oauth_client_secret, ollama_api_key.
# - Never prints, echoes or logs a secret value (only secret NAMES and OK/FAILED).
# - Keeps every other key already in .env untouched (for example keys set by hand).
# - Writes the DB CA certificate to a chmod-600 file OUTSIDE the repo.
#
# Overrides (used by tests): GCLOUD_BIN, GCP_PROJECT, PAPERBRIEF_ENV_FILE, PAPERBRIEF_CA_PATH.
set +x
set -u
set -o pipefail
umask 077

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(dirname "$HERE")"
GCLOUD_BIN="${GCLOUD_BIN:-gcloud}"
GCP_PROJECT="${GCP_PROJECT:-nadeem-personal}"
ENV_FILE="${PAPERBRIEF_ENV_FILE:-$REPO/.env}"
CA_PATH="${PAPERBRIEF_CA_PATH:-$HOME/.config/paperbrief/do-ca.crt}"

fail() { echo "deploy_env: $*" >&2; exit 1; }

# fetch <secret-name> <ENV_VAR_TO_SET>: value goes into a shell variable only.
fetch() {
  local name="$1" var="$2" val
  if ! val="$("$GCLOUD_BIN" secrets versions access latest --secret="$name" \
        --project="$GCP_PROJECT" 2>/dev/null)"; then
    fail "could not read secret '$name' (is gcloud authenticated for project $GCP_PROJECT?)"
  fi
  [ -n "$val" ] || fail "secret '$name' is empty"
  printf -v "$var" '%s' "$val"
  echo "deploy_env: read secret $name: ok"
}

fetch digital_ocean_db_host     S_DB_HOST
fetch digital_ocean_db_port     S_DB_PORT
fetch digital_ocean_db_username S_DB_USER
fetch digital_ocean_db_password S_DB_PASSWORD
fetch digital-ocean-cred        S_DB_CA
fetch google_oauth_client_id    S_GOOGLE_ID
fetch google_oauth_client_secret S_GOOGLE_SECRET
fetch ollama_api_key            S_OLLAMA_KEY

# The CA secret must be a certificate, never anything else.
case "$S_DB_CA" in
  "-----BEGIN CERTIFICATE-----"*) ;;
  *) fail "secret 'digital-ocean-cred' is not a PEM certificate" ;;
esac

# CA certificate -> chmod-600 file outside the repo.
mkdir -p "$(dirname "$CA_PATH")"
chmod 700 "$(dirname "$CA_PATH")" 2>/dev/null || true
printf '%s\n' "$S_DB_CA" > "$CA_PATH"
chmod 600 "$CA_PATH"
echo "deploy_env: wrote CA certificate file (mode 600, outside the repo)"

# Merge into .env with Python: values come from the environment, never from argv.
export S_DB_HOST S_DB_PORT S_DB_USER S_DB_PASSWORD S_GOOGLE_ID S_GOOGLE_SECRET S_OLLAMA_KEY
export PB_ENV_FILE="$ENV_FILE" PB_CA_PATH="$CA_PATH"
python3 -I - <<'PY' || fail "could not write $ENV_FILE"
import os, secrets, stat, sys
from pathlib import Path

path = Path(os.environ["PB_ENV_FILE"])
managed = {
    "DB_HOST": os.environ["S_DB_HOST"],
    "DB_PORT": os.environ["S_DB_PORT"],
    "DB_NAME": "paperbrief",
    "DB_USER": os.environ["S_DB_USER"],
    "DB_PASSWORD": os.environ["S_DB_PASSWORD"],
    "DB_SSLMODE": "verify-full",
    "DB_SSLROOTCERT": os.environ["PB_CA_PATH"],
    "GOOGLE_CLIENT_ID": os.environ["S_GOOGLE_ID"],
    "GOOGLE_CLIENT_SECRET": os.environ["S_GOOGLE_SECRET"],
    "PAPERBRIEF_API_KEY": os.environ["S_OLLAMA_KEY"],
}
# Defaults, written only when the key is not already present.
defaults = {
    "PAPERBRIEF_PUBLIC_URL": "https://paperbrief.devnadeem.com",
    "PAPERBRIEF_ADMIN_EMAILS": "nadeem.sajjad.1991@gmail.com",
    "PAPERBRIEF_BASE_URL": "https://ollama.com/v1",
    "PAPERBRIEF_DAILY_LIMIT": "2",
    "PAPERBRIEF_DAY_TZ": "Asia/Bangkok",
    "PAPERBRIEF_MODEL": "glm-5.4",
    "PAPERBRIEF_MODEL_OUTLINE": "inkling-2-small",
    "PAPERBRIEF_MODEL_GLOSSARY": "inkling-2-small",
    "PAPERBRIEF_MODEL_SLIDES": "glm-5.4",
    "PAPERBRIEF_MODEL_FLASHCARDS": "glm-5.4",
    "PAPERBRIEF_MODEL_QUIZ": "glm-5.4",
    "PAPERBRIEF_MODEL_TRANSLATE": "gemma4:31b",
}

def quote(v: str) -> str:
    if "\n" in v or "\r" in v or "'" in v:
        raise SystemExit("a secret contains a character that cannot be stored in .env")
    return "'" + v + "'"

lines = path.read_text().splitlines() if path.exists() else []
present = {}
kept = []
for line in lines:
    key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else None
    if key in managed:
        continue  # replaced below
    if key:
        present[key] = True
    kept.append(line)

out = kept[:]
if "PAPERBRIEF_SECRET_KEY" not in present:
    out.append("PAPERBRIEF_SECRET_KEY=" + quote(secrets.token_hex(32)))
for k, v in defaults.items():
    if k not in present:
        out.append(f"{k}={quote(v)}")
for k, v in managed.items():
    out.append(f"{k}={quote(v)}")

path.parent.mkdir(parents=True, exist_ok=True)
tmp = path.with_name(path.name + ".tmp")
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as fh:
    fh.write("\n".join(out) + "\n")
os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)
os.replace(tmp, path)
print("deploy_env: wrote .env (mode 600), %d managed keys" % len(managed))
PY
chmod 600 "$ENV_FILE"
echo "deploy_env: done"
