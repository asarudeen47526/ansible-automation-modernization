#!/usr/bin/env bash
# Control the aapconv web UI on Linux / WSL.
#
#   ./aapconvctl.sh install    first-time setup: .venv + dependencies + doctor
#   ./aapconvctl.sh start      start in the background
#   ./aapconvctl.sh stop       stop
#   ./aapconvctl.sh restart    stop, then start
#   ./aapconvctl.sh status     running? which version?
#   ./aapconvctl.sh logs       follow the server log (Ctrl+C to leave)
#   ./aapconvctl.sh update     git pull, reinstall if dependencies changed, restart
#
# Settings (environment variables):
#   AAPCONV_HOST (127.0.0.1)  AAPCONV_PORT (8080)  AAPCONV_DATA_DIR (~/.aapconv)
#   AAPCONV_PYTHON (python3.12) used by 'install' when uv is not available
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV="$ROOT/.venv"
BIN="$VENV/bin/aapconv"
HOST="${AAPCONV_HOST:-127.0.0.1}"
PORT="${AAPCONV_PORT:-8080}"
DATA="${AAPCONV_DATA_DIR:-$HOME/.aapconv}"
PIDFILE="$DATA/server.pid"
LOG="$DATA/server.log"
EXTRAS='.[web,ansible,dev]'
URL="http://$HOST:$PORT"

say() { printf '%s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

pid_of() {  # the PID from the pid file, if that process is still an aapconv server
  [[ -f "$PIDFILE" ]] || return 1
  local pid; pid="$(cat "$PIDFILE" 2>/dev/null || true)"
  [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null && grep -qa "aapconv" "/proc/$pid/cmdline" 2>/dev/null && echo "$pid"
}

strays() { pgrep -f "aapconv serve" 2>/dev/null || true; }  # servers started by hand (nohup ...)

health() {
  if command -v curl >/dev/null; then curl -fsS --max-time 2 "$URL/api/health" 2>/dev/null
  else "$VENV/bin/python" -c "import urllib.request,sys;sys.stdout.write(urllib.request.urlopen('$URL/api/health',timeout=2).read().decode())" 2>/dev/null
  fi
}

cmd_install() {
  cd "$ROOT"
  if command -v uv >/dev/null; then
    [[ -x "$VENV/bin/python" ]] || uv venv --python 3.12 "$VENV"
    VIRTUAL_ENV="$VENV" uv pip install -e "$EXTRAS"
  else
    local py="${AAPCONV_PYTHON:-python3.12}"
    command -v "$py" >/dev/null || die "$py not found (install uv, or set AAPCONV_PYTHON)"
    [[ -x "$VENV/bin/python" ]] || "$py" -m venv "$VENV"
    "$VENV/bin/pip" install -q --upgrade pip
    "$VENV/bin/pip" install -e "$EXTRAS"
  fi
  "$BIN" doctor || true
  say "Installed. Start with: $0 start"
}

cmd_start() {
  [[ -x "$BIN" ]] || die "not installed yet; run: $0 install"
  if pid="$(pid_of)"; then say "Already running (pid $pid) -> $URL"; return 0; fi
  local s; s="$(strays)"
  [[ -z "$s" ]] || die "another aapconv server is running (pid $(echo $s)); run: $0 stop"
  mkdir -p "$DATA"
  say "--- start $(date '+%F %T') ---" >>"$LOG"
  cd "$ROOT"
  nohup setsid "$BIN" serve --host "$HOST" --port "$PORT" >>"$LOG" 2>&1 < /dev/null &
  echo $! >"$PIDFILE"
  for _ in $(seq 1 30); do
    if h="$(health)"; then say "Started (pid $(cat "$PIDFILE")) -> $URL"; say "$h"; return 0; fi
    kill -0 "$(cat "$PIDFILE")" 2>/dev/null || break
    sleep 1
  done
  say "Server did not come up. Last log lines ($LOG):"; tail -n 20 "$LOG"
  rm -f "$PIDFILE"; exit 1
}

cmd_stop() {
  local pids; pids="$( { pid_of || true; strays; } | sort -u | tr '\n' ' ')"
  if [[ -z "${pids// }" ]]; then rm -f "$PIDFILE"; say "Not running."; return 0; fi
  kill $pids 2>/dev/null || true
  for _ in $(seq 1 10); do
    local alive=""; for p in $pids; do kill -0 "$p" 2>/dev/null && alive="$alive $p"; done
    [[ -z "$alive" ]] && { rm -f "$PIDFILE"; say "Stopped (pid $pids)."; return 0; }
    sleep 1
  done
  kill -9 $pids 2>/dev/null || true
  rm -f "$PIDFILE"; say "Stopped (forced, pid $pids)."
}

cmd_status() {
  if pid="$(pid_of)"; then
    say "Running (pid $pid) -> $URL"
    health && echo || say "(not answering on $URL yet)"
  elif s="$(strays)" && [[ -n "$s" ]]; then
    say "Running outside this script (pid $(echo $s)). Use '$0 restart' to manage it."
  else
    say "Stopped."; return 3
  fi
}

cmd_logs() { mkdir -p "$DATA"; touch "$LOG"; tail -n 100 -f "$LOG"; }

cmd_update() {
  cd "$ROOT"
  local before; before="$(git rev-parse HEAD)"
  git pull --ff-only
  if [[ "$before" == "$(git rev-parse HEAD)" ]]; then say "Already up to date."
  elif ! git diff --quiet "$before" HEAD -- pyproject.toml requirements.txt; then
    say "Dependencies changed; reinstalling."; cmd_install
  else
    say "Code updated: $(git log --oneline "$before"..HEAD | wc -l) new commit(s)."
  fi
  cmd_stop; cmd_start
}

case "${1:-}" in
  install) cmd_install ;;
  start) cmd_start ;;
  stop) cmd_stop ;;
  restart) cmd_stop; cmd_start ;;
  status) cmd_status ;;
  logs) cmd_logs ;;
  update) cmd_update ;;
  *) sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
