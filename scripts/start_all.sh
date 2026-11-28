#!/bin/bash
# Start the crosswalk API (:8000), the local model server (:8080; mlx_lm.server via
# agent_service/model_server.py so tool calls stream as text) and the chat service (:8001),
# in that order, waiting for each to be healthy. Safe to re-run: healthy services are left alone.
# Logs: logs/api.log, logs/model.log, logs/chat.log. Stop everything with scripts/stop_all.sh.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p logs

MODEL="${CHAT_LLM_MODEL:-mlx-community/Qwen3.6-27B-4bit}"

say() { echo "[start_all] $*" >&2; }
ok() { curl -fsS -o /dev/null --max-time 3 "$1" 2>/dev/null; }

wait_for() {   # name url timeout_s [log]
  local name=$1 url=$2 timeout=$3 log=$4 waited=0
  until ok "$url"; do
    if (( waited >= timeout )); then say "$name did not become healthy in ${timeout}s; see $log"; exit 1; fi
    sleep 2; waited=$((waited + 2))
  done
  say "$name is up (${waited}s)"
}

start() {      # name url timeout log command...
  local name=$1 url=$2 timeout=$3 log=$4; shift 4
  if ok "$url"; then say "$name already running"; return; fi
  say "starting $name"
  nohup "$@" >"$log" 2>&1 &
  wait_for "$name" "$url" "$timeout" "$log"
}

[[ -x .venv/bin/uvicorn && -x .venv-llm/bin/uvicorn ]] || { say "missing .venv or .venv-llm (see README)"; exit 1; }

start "API" "http://127.0.0.1:8000/api/v1/geographies" 120 logs/api.log \
  .venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port 8000

start "model server" "http://127.0.0.1:8080/v1/models" 600 logs/model.log \
  .venv-llm/bin/python -m agent_service.model_server --model "$MODEL" --host 127.0.0.1 --port 8080 \
  --temp 0.2 --max-tokens 1024 --chat-template-args '{"enable_thinking": false}'

if [[ ! -f data/rag/index.duckdb ]]; then
  say "building the document index (first run)"
  .venv-llm/bin/python -m rag.build_index >>logs/chat.log 2>&1
fi

start "chat service" "http://127.0.0.1:8001/health" 60 logs/chat.log \
  .venv-llm/bin/uvicorn agent_service.app:app --host 127.0.0.1 --port 8001

# /health answers at once; "ready" comes after the warm-up (the model reads its instructions once).
waited=0
while :; do
  status=$(curl -fsS --max-time 5 http://127.0.0.1:8001/health | .venv-llm/bin/python -c 'import json,sys; print(json.load(sys.stdin)["status"])' 2>/dev/null || echo unknown)
  [[ $status == ready ]] && break
  if [[ $status == degraded ]] || (( waited >= 600 )); then
    say "chat service is $status; see logs/chat.log and http://127.0.0.1:8001/health"; exit 1
  fi
  sleep 3; waited=$((waited + 3))
done
say "chat service is ready (warm-up ${waited}s). Open http://127.0.0.1:8000/ and use the Ask tab."
