#!/usr/bin/env bash
# One-time setup of the team dashboard on its own web address.
# Needs in .env: DASHBOARD_INBOXES and at least one login (set-dashboard-password.sh).
set -euo pipefail
cd "$(dirname "$0")"
[ -f deploy.env ] && source deploy.env
DOMAIN="${1:-${DASHBOARD_DOMAIN:-upwork.insightfusionanalytics.com}}"
HOST="${DEPLOY_HOST:?Set DEPLOY_HOST in deploy.env}"
KEY="${DEPLOY_KEY:-$HOME/.ssh/id_ed25519}"
SSH=(ssh -i "$KEY" -o IdentitiesOnly=yes "$HOST")

echo "== 1/4 Settings"
grep -qE '^DASHBOARD_INBOXES=.+' .env || { echo "   DASHBOARD_INBOXES missing in .env"; exit 1; }
grep -qE '^DASHBOARD_USERS=.+' .env || { echo "   No logins yet: run 'bash set-dashboard-password.sh <name>' first"; exit 1; }
set_env() { if grep -qE "^$1=" .env; then sed -i '' -E "s|^$1=.*|$1=$2|" .env; else echo "$1=$2" >> .env; fi; }
set_env DASHBOARD_HOST "$DOMAIN"
grep -qE '^SESSION_SECRET=.+' .env || set_env SESSION_SECRET "$(python3 -c 'import secrets;print(secrets.token_urlsafe(48))')"
PORT=$(grep -E '^AGENT_HOST_PORT=' .env | cut -d= -f2-)
[ -n "$PORT" ] || { echo "   AGENT_HOST_PORT missing: run go-live.sh first"; exit 1; }
echo "   dashboard: https://$DOMAIN  (server port $PORT)"

echo "== 2/4 Deploying code"
bash deploy.sh >/tmp/upwork-dashboard-deploy.log 2>&1 || { tail -30 /tmp/upwork-dashboard-deploy.log; echo "Deploy failed."; exit 1; }
tail -4 /tmp/upwork-dashboard-deploy.log

echo "== 3/4 Web address and HTTPS"
"${SSH[@]}" "DOMAIN=$DOMAIN PORT=$PORT bash -s" <<'REMOTE'
set -e
IP=$(getent hosts "$DOMAIN" | awk '{print $1}' | head -1)
MYIP=$(curl -fsS --max-time 5 https://api.ipify.org 2>/dev/null || true)
echo "   $DOMAIN -> ${IP:-not found}"
[ -n "$IP" ] || { echo "   DNS record not visible yet. Wait a few minutes and re-run."; exit 1; }
[ -z "$MYIP" ] || [ "$IP" = "$MYIP" ] || { echo "   $DOMAIN points to $IP, but this server is $MYIP. Fix the DNS record."; exit 1; }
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
        proxy_set_header X-Forwarded-For \$remote_addr;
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
  sudo systemctl reload nginx && echo "   nginx site added"
fi
if ! sudo test -d "/etc/letsencrypt/live/$DOMAIN"; then
  sudo certbot --nginx -d "$DOMAIN" --non-interactive --agree-tos --register-unsafely-without-email --redirect 2>&1 | tail -3
fi
for i in 1 2 3 4 5 6 7 8 9 10; do
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "https://$DOMAIN/login" || true)
  [ "$code" = 200 ] && break; sleep 3
done
[ "$code" = 200 ] && echo "   https://$DOMAIN is live" || echo "   !! https://$DOMAIN/login returned $code"
REMOTE

echo "== 4/4 Done"
echo "Open https://$DOMAIN and sign in. The first sync takes a few minutes;"
echo "AI summaries fill in gradually (about 12 conversations every 5 minutes)."
