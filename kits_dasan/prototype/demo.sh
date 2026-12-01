#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

PORT="${PORT:-8000}"
DEVICES="${DEVICES:-50}"
DURATION="${DURATION:-45}"
BOOTLOOP="${BOOTLOOP:-0.05}"
AUTO="${AUTO:-0}"
export DASAN_TIME_SCALE="${DASAN_TIME_SCALE:-20}"
export DASAN_DB_PATH="${DASAN_DB_PATH:-demo.db}"

PY=".venv/bin/python"
URL="http://127.0.0.1:${PORT}"
SERVER_PID=""
SERVER_LOG="$(mktemp -t dasan_demo_server)"

bold() { printf '\033[1m%s\033[0m\n' "$*"; }
info() { printf '\033[36m▸\033[0m %s\n' "$*"; }
fail() { printf '\033[31m✗ %s\033[0m\n' "$*" >&2; exit 1; }

cleanup() {
  if [[ -n "$SERVER_PID" ]] && kill -0 "$SERVER_PID" 2>/dev/null; then
    kill "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
    info "Đã tắt server."
  fi
  rm -f "$SERVER_LOG"
}
trap cleanup EXIT INT TERM

pause() {
  if [[ "$AUTO" != "1" ]]; then
    read -r -p "$1" _ || true
  fi
}

if [[ ! -x "$PY" ]]; then
  info "Chưa có môi trường Python, đang cài lần đầu (cần internet, ~1 phút)..."
  python3 -m venv .venv
  .venv/bin/pip install -q -r requirements.txt
fi

if lsof -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
  fail "Cổng $PORT đang bị chiếm. Tắt chương trình đó hoặc chạy: PORT=8001 ./demo.sh"
fi

bold "DASAN Firmware Rollout · Demo Device Agent"
info "$DEVICES thiết bị · chạy ${DURATION}s · tua nhanh ×${DASAN_TIME_SCALE} (≈ $(( DURATION * ${DASAN_TIME_SCALE%.*} / 60 )) phút thật)"

info "Tạo dữ liệu mẫu..."
"$PY" -m device_agent.seed --devices "$DEVICES" --open-all-waves >/dev/null

info "Khởi động server tại $URL ..."
"$PY" -m uvicorn device_agent.main:app --host 127.0.0.1 --port "$PORT" --log-level warning \
  >"$SERVER_LOG" 2>&1 &
SERVER_PID=$!

for _ in $(seq 1 40); do
  if curl -s -o /dev/null --max-time 1 "$URL/api/dashboard/state"; then break; fi
  kill -0 "$SERVER_PID" 2>/dev/null || { cat "$SERVER_LOG" >&2; fail "Server không khởi động được."; }
  sleep 0.25
done
curl -s -o /dev/null --max-time 1 "$URL/api/dashboard/state" || fail "Server không phản hồi."

info "Dashboard: $URL/dashboard   ·   Swagger: $URL/docs"
if [[ "$AUTO" != "1" ]]; then
  if command -v open >/dev/null 2>&1; then open "$URL/dashboard"
  elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$URL/dashboard" >/dev/null 2>&1
  fi
fi

echo
pause "Nhấn Enter để $DEVICES thiết bị bắt đầu check-in... "

"$PY" -m simulator.device_sim --base-url "$URL" --devices "$DEVICES" --duration "$DURATION" \
  --bootloop "$BOOTLOOP"

echo
pause "Dashboard vẫn đang mở. Nhấn Enter để tắt server và kết thúc demo... "
