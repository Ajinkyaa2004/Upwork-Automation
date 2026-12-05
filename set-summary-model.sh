#!/usr/bin/env bash
# Picks a Groq model for dashboard summaries that is NOT the drafts' model,
# so summaries never use up the drafts' daily quota. Saves it to .env.
set -euo pipefail
cd "$(dirname "$0")"
KEY=$(grep -E '^GROQ_API_KEY=' .env | cut -d= -f2- | tr -d '"\r')
DRAFT=$(grep -E '^GROQ_MODEL=' .env | cut -d= -f2- | tr -d '"\r' || true); DRAFT=${DRAFT:-openai/gpt-oss-120b}
MODELS=$(curl -fsS https://api.groq.com/openai/v1/models -H "Authorization: Bearer $KEY" \
  | python3 -c 'import sys,json; print("\n".join(sorted(m["id"] for m in json.load(sys.stdin)["data"])))')
echo "Models on this Groq account:"; echo "$MODELS" | sed 's/^/  /'
PICK=""
for m in llama-3.3-70b-versatile openai/gpt-oss-20b qwen/qwen3-32b meta-llama/llama-4-maverick-17b-128e-instruct \
         meta-llama/llama-4-scout-17b-16e-instruct llama-3.1-8b-instant; do
  [ "$m" != "$DRAFT" ] && grep -qx "$m" <<<"$MODELS" && { PICK=$m; break; }
done
[ -n "$PICK" ] || { echo "No suitable summary model found; paste the list above to Claude."; exit 1; }
if grep -qE '^SUMMARY_MODEL=' .env; then sed -i '' -E "s|^SUMMARY_MODEL=.*|SUMMARY_MODEL=$PICK|" .env
else printf '\nSUMMARY_MODEL=%s\n' "$PICK" >> .env; fi
echo "Dashboard summaries will use: $PICK (drafts keep $DRAFT)"
