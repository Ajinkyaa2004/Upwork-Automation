#!/usr/bin/env bash
# Read-only health check of the Upwork agent on the server. Changes nothing.
cd "$(dirname "$0")"
[ -f deploy.env ] && source deploy.env
HOST="${DEPLOY_HOST:?Set DEPLOY_HOST in deploy.env}"
KEY="${DEPLOY_KEY:-$HOME/.ssh/id_ed25519}"
DEST="${DEPLOY_DEST:-/opt/upwork-agent}"

ssh -i "$KEY" -o IdentitiesOnly=yes -o ConnectTimeout=15 "$HOST" "DEST=$DEST bash -s" <<'EOF' 2>&1 | sed -E 's#/bot[0-9]+:[A-Za-z0-9_-]+#/bot<hidden>#g; s#(gsk_|Bearer )[A-Za-z0-9._-]+#\1<hidden>#g'
cd "$DEST" || { echo "!! $DEST missing on server"; exit 1; }
echo "===== 1. CONTAINER"
docker compose ps --format '{{.Name}}  {{.Status}}' 2>&1
echo "===== 2. SETTINGS"
grep -E '^(POLL_INTERVAL_SECONDS|GROQ_MODEL)=' .env
grep -qE '^UPWORK_TENANT_ID=.+' .env && echo "UPWORK_TENANT_ID=<set>" || echo "UPWORK_TENANT_ID=<empty>"
echo "===== 3. ERRORS IN LAST 3 DAYS (latest 15)"
docker compose logs --since 72h 2>&1 | grep -iE 'error|failed|conflict|traceback|exception' | tail -15
echo "===== 4. POLLING ACTIVITY"
echo "poll cycles in last hour: $(docker compose logs --since 1h 2>&1 | grep -c 'Polling Upwork rooms')"
docker compose logs --since 72h 2>&1 | grep -E 'Found new unread|Created draft|notification sent' | tail -10
echo "===== 5. DRAFTS IN DATABASE"
docker exec -i upwork-agent python - <<'PY'
from src.db import SessionLocal, Draft
db = SessionLocal()
for s in ["pending", "sent", "rejected", "failed"]:
    print(f"{s:9}", db.query(Draft).filter(Draft.status == s).count())
for d in db.query(Draft).order_by(Draft.id.desc()).limit(5):
    print(f"  #{d.id} {d.created_at:%Y-%m-%d %H:%M} {d.status:8} room={(d.room_name or d.room_id or '')[:25]}")
PY
echo "===== 6. LIVE UPWORK CHECK (what the agent sees right now)"
docker exec -i upwork-agent python - <<'PY'
from src.upwork_client import upwork
try:
    print("company:", upwork.get_company_selector())
except Exception as e:
    print("company selector FAILED:", str(e)[:400])
try:
    edges = upwork.list_rooms(limit=15).get("roomList", {}).get("edges", [])
    print("rooms returned:", len(edges))
    for e in edges:
        n = e["node"]
        print(f"  unread={n.get('numUnread')}  last_visit={n.get('lastVisitedDateTime')}  name={(n.get('roomName') or n.get('topic') or '')[:30]}")
    if edges:
        rid = edges[0]["node"]["id"]
        st = upwork.get_room_stories(rid, limit=3).get("roomStories", {}).get("edges", [])
        print("stories in first room:", len(st))
        for s in st:
            x = s["node"]; u = x.get("user") or {}
            print(f"  {x.get('createdDateTime')}  from={u.get('name')}  has_text={bool(x.get('message'))}")
except Exception as e:
    print("ROOM LIST FAILED:", str(e)[:600])
PY
echo "===== DONE"
EOF
