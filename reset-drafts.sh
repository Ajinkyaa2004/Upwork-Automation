#!/usr/bin/env bash
# Deletes drafts that haven't been sent (pending / inserted) so the agent
# writes them again. Sent and rejected drafts are kept.
cd "$(dirname "$0")"
[ -f deploy.env ] && source deploy.env
ssh -i "${DEPLOY_KEY:-$HOME/.ssh/id_ed25519}" -o IdentitiesOnly=yes "${DEPLOY_HOST:?Set DEPLOY_HOST in deploy.env}" \
  'docker exec -i upwork-agent python -' <<'PY'
from src.db import SessionLocal, Draft
db = SessionLocal()
n = db.query(Draft).filter(Draft.status.in_(["pending", "inserted"])).delete(synchronize_session=False)
db.commit()
print(f"{n} old drafts cleared; new ones are written on the next check (about 30 seconds).")
PY
