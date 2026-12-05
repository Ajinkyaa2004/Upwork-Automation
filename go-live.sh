#!/usr/bin/env bash
# One-time setup for the chat-box draft version:
#   1. adds the new settings to .env (random access key)
#   2. deploys the code (deploy.sh)
#   3. adds an nginx site + HTTPS certificate for the public address
#   4. writes Anmol's login link and extension settings to extension-setup.txt
# Safe to re-run. Touches only this agent's files and its own nginx site.
set -euo pipefail
cd "$(dirname "$0")"
[ -f deploy.env ] && source deploy.env
DOMAIN="${AGENT_DOMAIN:-upwork-agent.insightfusionanalytics.com}"
HOST="${DEPLOY_HOST:?Set DEPLOY_HOST in deploy.env}"
KEY="${DEPLOY_KEY:-$HOME/.ssh/id_ed25519}"
SSH=(ssh -i "$KEY" -o IdentitiesOnly=yes "$HOST")

echo "== 1/4 Settings"
add_env() { grep -qE "^$1=" .env || { echo "$1=$2" >> .env; echo "   added $1"; }; }
add_env PUBLIC_BASE_URL "https://$DOMAIN"
add_env AGENT_API_KEY "$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
add_env DRAFT_DELIVERY extension
API_KEY=$(grep -E '^AGENT_API_KEY=' .env | cut -d= -f2-)

# Pick a port on the server that nothing else uses (keeps the current one if
# it is ours or free).
CUR_PORT=$(grep -E '^AGENT_HOST_PORT=' .env | cut -d= -f2- || true)
PORT=$("${SSH[@]}" "CUR=${CUR_PORT:-none} bash -s" <<'REMOTE'
used=$(ss -tlnH | awk '{print $4}' | sed -E 's/.*:([0-9]+)$/\1/' | sort -u)
mine=$(docker port upwork-agent 8000/tcp 2>/dev/null | sed -E 's/.*:([0-9]+)$/\1/' | head -1)
if [ "$CUR" != none ] && { [ "$CUR" = "$mine" ] || ! grep -qx "$CUR" <<<"$used"; }; then echo "$CUR"; exit; fi
for p in $(seq 8020 8099); do grep -qx "$p" <<<"$used" || { echo "$p"; exit; }; done
REMOTE
)
[ -n "$PORT" ] || { echo "No free port found on the server."; exit 1; }
if grep -qE '^AGENT_HOST_PORT=' .env; then
  sed -i '' -E "s/^AGENT_HOST_PORT=.*/AGENT_HOST_PORT=$PORT/" .env
else
  echo "AGENT_HOST_PORT=$PORT" >> .env
fi
echo "   server port: $PORT"

echo "== 2/4 Deploying code"
bash deploy.sh >/tmp/upwork-agent-deploy.log 2>&1 || { tail -30 /tmp/upwork-agent-deploy.log; echo "Deploy failed."; exit 1; }
tail -6 /tmp/upwork-agent-deploy.log

echo "== 3/4 Web address and HTTPS for $DOMAIN"
"${SSH[@]}" "DOMAIN=$DOMAIN PORT=$PORT bash -s" <<'REMOTE'
set -e
IP=$(getent hosts "$DOMAIN" | awk '{print $1}' | head -1)
echo "   $DOMAIN -> ${IP:-not found}"
MYIP=$(curl -fsS --max-time 5 https://api.ipify.org 2>/dev/null || true)
[ -n "$IP" ] || { echo "   DNS record not visible yet. Wait a few minutes and re-run."; exit 1; }
[ -z "$MYIP" ] || [ "$IP" = "$MYIP" ] || { echo "   $DOMAIN points to $IP, but this server is $MYIP. Fix the DNS record and re-run."; exit 1; }
SITE=/etc/nginx/sites-available/$DOMAIN
if ! sudo test -f "$SITE"; then
  sudo tee "$SITE" >/dev/null <<NGINX
server {
    listen 80;
    listen [::]:80;
    server_name $DOMAIN;
    location / {
        proxy_pass http://127.0.0.1:$PORT;
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 60s;
        client_max_body_size 64k;
    }
}
NGINX
  sudo ln -sf "$SITE" /etc/nginx/sites-enabled/
  if ! sudo nginx -t 2>/tmp/nginx-test.log; then
    cat /tmp/nginx-test.log; sudo rm -f "/etc/nginx/sites-enabled/$DOMAIN" "$SITE"
    echo "   nginx rejected the config; removed it, nothing else changed."; exit 1
  fi
  sudo systemctl reload nginx
  echo "   nginx site added"
elif ! sudo grep -q "127.0.0.1:$PORT;" "$SITE"; then
  sudo sed -i -E "s#127\.0\.0\.1:[0-9]+;#127.0.0.1:$PORT;#" "$SITE"
  sudo nginx -t && sudo systemctl reload nginx && echo "   nginx site updated to port $PORT"
fi
if ! sudo test -d "/etc/letsencrypt/live/$DOMAIN"; then
  sudo certbot --nginx -d "$DOMAIN" --non-interactive --agree-tos --register-unsafely-without-email --redirect 2>&1 | tail -4
fi
for i in 1 2 3 4 5 6 7 8 9 10; do
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "https://$DOMAIN/health" || true)
  [ "$code" = 200 ] && break
  sleep 3
done
if [ "$code" = 200 ]; then
  echo "   https://$DOMAIN is live"
else
  echo "   !! https://$DOMAIN/health returned $code. Details:"
  echo "   local port $PORT -> $(curl -s -o /dev/null -w '%{http_code}' --max-time 5 http://127.0.0.1:$PORT/health || true)"
  cd /opt/upwork-agent && docker compose ps --format '   {{.Name}} {{.Status}} {{.Ports}}'
  docker compose logs --tail 15 2>&1 | sed -E 's#/bot[0-9]+:[A-Za-z0-9_-]+#/bot<hidden>#g'
  sudo grep -n "server_name\|proxy_pass\|listen" "/etc/nginx/sites-available/$DOMAIN"
fi
REMOTE

echo "== 4/4 Setup details for Anmol"
cat > extension-setup.txt <<TXT
UPWORK DRAFT ASSISTANT: SETUP FOR ANMOL (keep private)

Step 1. Link Upwork (once). Open this link while logged in to Upwork, click Allow:
https://$DOMAIN/upwork/login?key=$API_KEY

Step 2. Install the Chrome extension:
  a. Open chrome://extensions and turn on "Developer mode" (top right)
  b. Click "Load unpacked" and choose the "extension" folder
  c. Click the extension icon and enter:
       Server address: https://$DOMAIN
       Access key:     $API_KEY
  d. Click "Save and test": it should say "Connected. Upwork account linked."

Step 3. Open any client chat on Upwork in Chrome: the draft appears in the reply box.
TXT
chmod 600 extension-setup.txt
echo "   Written to extension-setup.txt (contains the access key: do not paste it in chats)."
echo
echo "Done."
