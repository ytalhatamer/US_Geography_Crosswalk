#!/bin/bash
# Stop the chat service (:8001), the model server (:8080) and the API (:8000), found by port.
# Asks politely first (TERM), forces (KILL) after 15 s. The chat service's own MCP server process
# is stopped by parent PID, so MCP servers started by other tools (e.g. Claude Code) are untouched.
set -uo pipefail

say() { echo "[stop_all] $*" >&2; }

stop_port() {  # name port
  local name=$1 port=$2 pids children
  pids=$(lsof -ti "tcp:$port" -sTCP:LISTEN 2>/dev/null)
  if [[ -z $pids ]]; then say "$name not running"; return; fi
  children=$(for p in $pids; do pgrep -P "$p"; done 2>/dev/null)
  kill $pids $children 2>/dev/null
  for _ in $(seq 1 15); do
    sleep 1
    alive=$(for p in $pids $children; do kill -0 "$p" 2>/dev/null && echo "$p"; done)
    [[ -z $alive ]] && { say "$name stopped"; return; }
  done
  say "$name still running after 15 s; forcing"
  kill -9 $alive 2>/dev/null
}

stop_port "chat service" 8001
stop_port "model server" 8080
stop_port "API" 8000

left=$(lsof -nP -iTCP:8000 -iTCP:8080 -iTCP:8001 -sTCP:LISTEN 2>/dev/null | tail -n +2)
if [[ -n $left ]]; then say "still listening:"; echo "$left" >&2; exit 1; fi
say "all stopped"
