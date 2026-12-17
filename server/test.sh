#!/bin/bash
set -eu
trap 'echo "Failed at line $LINENO"' ERR
export WORKSPACE_USER=demo WORKSPACE_PASSWORD=$(openssl rand -hex 24) WORKSPACE_ALLOWED_HOSTS=school.example
python -u workspace.py serve >startup.log &
pid=$!
trap 'kill "$pid" || true' EXIT
base=http://127.0.0.1:8080
for i in {1..60}; do
  if curl -fs "$base/api/health"; then break; fi
  kill -0 "$pid" || { cat startup.log; exit 1; }
  sleep 1
done
cat startup.log
python -c 'import json; d=json.loads(open("startup.log").readline()); assert d["ok"] and d["bank"]["ok"] and d["search"]["ok"] and d["themes"]["ok"] and d["exams"]["ok"],d'
curl -fsS "$base/login" | grep -q '教学工作台'
test "$(curl -s -o /dev/null -w '%{http_code}' "$base/api/label/queue?scope=1")" = 401
headers=(-H 'Host: school.example' -H 'X-Forwarded-Proto: https')
curl -fsS "${headers[@]}" -H 'Origin: https://school.example' -H 'Content-Type: application/json' --data "{\"username\":\"demo\",\"password\":\"$WORKSPACE_PASSWORD\"}" -D auth.tmp "$base/api/login"
grep -qi 'secure' auth.tmp
cookie=$(sed -n 's/^Set-Cookie: \([^;]*\).*/\1/p' auth.tmp)
curl -fsS "${headers[@]}" -H "Cookie: $cookie" "$base/api/label/queue?scope=1" >/dev/null
curl -fsSL "${headers[@]}" -H "Cookie: $cookie" "$base/" -o page.tmp
grep -qi '<html' page.tmp
rm -f auth.tmp page.tmp
