#!/usr/bin/env bash
# Shows the latest drafts next to the client message each one answers.
cd "$(dirname "$0")"
[ -f deploy.env ] && source deploy.env
ssh -i "${DEPLOY_KEY:-$HOME/.ssh/id_ed25519}" -o IdentitiesOnly=yes "${DEPLOY_HOST:?Set DEPLOY_HOST in deploy.env}" \
  'docker exec -i upwork-agent python -' <<'PY'
from src.db import SessionLocal, Draft
db = SessionLocal()
for d in db.query(Draft).order_by(Draft.id.desc()).limit(6):
    print("=" * 70)
    print(f"#{d.id} [{d.status}] {d.room_name or d.room_id}")
    print("THEM :", (d.client_message or "")[:300].replace("\n", " "))
    print("DRAFT:", d.draft_text)
PY
