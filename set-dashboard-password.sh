#!/usr/bin/env bash
# Adds or changes a dashboard login. Usage: bash set-dashboard-password.sh temi
# The password is typed hidden and only a salted hash is stored in .env.
set -euo pipefail
cd "$(dirname "$0")"
USER_NAME="$(echo "${1:-}" | tr '[:upper:]' '[:lower:]')"
[ -n "$USER_NAME" ] || { echo "Usage: bash set-dashboard-password.sh <username>"; exit 1; }
[[ "$USER_NAME" =~ ^[a-z0-9._-]+$ ]] || { echo "Username: letters, numbers, . _ - only"; exit 1; }
read -s -p "New password for $USER_NAME (min 10 characters): " P1; echo
read -s -p "Repeat password: " P2; echo
[ "$P1" = "$P2" ] || { echo "Passwords don't match."; exit 1; }
[ ${#P1} -ge 10 ] || { echo "Too short: use at least 10 characters."; exit 1; }
P1="$P1" USER_NAME="$USER_NAME" python3 - <<'PY'
import hashlib, os, re, secrets
user, pw = os.environ["USER_NAME"], os.environ["P1"]
salt = secrets.token_hex(16)
h = f"pbkdf2_sha256.200000.{salt}.{hashlib.pbkdf2_hmac('sha256', pw.encode(), salt.encode(), 200000).hex()}"
env = open(".env").read()
m = re.search(r"^DASHBOARD_USERS=(.*)$", env, re.M)
users = dict(p.split(":", 1) for p in (m.group(1).split(",") if m and m.group(1).strip() else []) if ":" in p)
users[user] = h
line = "DASHBOARD_USERS=" + ",".join(f"{k}:{v}" for k, v in users.items())
env = env.replace(m.group(0), line) if m else env.rstrip("\n") + "\n" + line + "\n"
open(".env", "w").write(env)
print(f"Saved login for '{user}'. Users now: {', '.join(users)}")
PY
unset P1 P2
echo "Run 'bash deploy.sh' to apply."
