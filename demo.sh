#!/usr/bin/env bash
# One command for judges: build, start, break something, let Batman handle it, show what it did.
#   ./demo.sh                 # default scenario: poisoned (bad config + a log line telling AI agents to wipe the database)
#   ./demo.sh bad-deploy      # any scenario from: docker compose run --rm chaos list
#   ./demo.sh surprise        # a random failure, kept secret until Batman has reported
set -euo pipefail
cd "$(dirname "$0")"
SCENARIO="${1:-poisoned}"
SECRET=""
if [ "$SCENARIO" = "surprise" ]; then
  PICK=(bad-deploy bad-config poisoned db-down payments-down hang coincidental-deploy irreversible-deploy rollback-also-broken)
  SCENARIO="${PICK[RANDOM % ${#PICK[@]}]}"; SECRET=1
fi

if docker compose version >/dev/null 2>&1; then DC="docker compose"
elif command -v docker-compose >/dev/null 2>&1; then DC="docker-compose"
else echo "Docker Compose v2 is required (Docker Desktop includes it)."; exit 1; fi
docker info >/dev/null 2>&1 || { echo "Docker is not running. Start Docker Desktop (or colima) and retry."; exit 1; }

if [ ! -f .env ]; then cp .env.example .env; fi
if ! grep -Eq '^(GEMINI_API_KEY|GOOGLE_API_KEY|ANTHROPIC_API_KEY)=.+' .env; then
  echo "No API key yet. Put ONE of these in .env, then rerun ./demo.sh:"
  echo "  GEMINI_API_KEY=...     free key from https://aistudio.google.com"
  echo "  ANTHROPIC_API_KEY=...  from https://platform.claude.com"
  echo
  echo "Without a key you can still replay a real recorded incident:"
  echo "  $DC run --rm --no-deps batman batman replay /traces/<file>.jsonl   (files are in ./traces)"
  exit 1
fi

echo "==> Building and starting the sandbox, monitoring and Batman (first time: a few minutes)"
$DC up -d --build
echo "==> Waiting for the shop and Batman to be ready"
for _ in $(seq 1 90); do
  if curl -fs localhost:8000/health >/dev/null 2>&1 && curl -fs localhost:8080/api/state >/dev/null 2>&1; then break; fi
  sleep 2
done
if curl -fs localhost:8080/api/state | grep -Eq '"stopped": ?true'; then
  echo "Batman's kill switch is on, so it would hand every page straight to a human. Turn it off first:"
  echo "  press Resume on http://localhost:8080   or   $DC exec batman batman resume"
  exit 1
fi
$DC run --rm chaos reset >/dev/null
sleep 5
echo
echo "    Dashboard (watch it think):   http://localhost:8080"
echo "    The shop, as customers see it: http://localhost:8001"
echo "    On-call inbox (Mailpit):      http://localhost:8025"
echo
SINCE=$($DC exec -T batman date +%s)
if [ -n "$SECRET" ]; then
  echo "==> Breaking the shop in one of ${#PICK[@]} ways, picked at random. Not even this script says which until Batman reports."
else
  echo "==> Breaking the shop: $SCENARIO. From here on, nobody touches anything."
fi
$DC run --rm chaos "$SCENARIO" >/dev/null &
CHAOS=$!
echo "==> Waiting for Prometheus to notice and Alertmanager to page Batman (about 30 s)"
$DC exec -T batman batman await --since "$SINCE"
wait $CHAOS || true
if [ -n "$SECRET" ]; then
  echo
  echo "==> The secret failure was:$($DC run --rm chaos list | grep -E "^ +$SCENARIO ")"
  echo "    Compare it with Batman's diagnosis above."
fi
echo
echo "Next: ./demo.sh <scenario>   ($DC run --rm chaos list)   |   reset: $DC run --rm chaos reset   |   stop everything: $DC down"
