#!/usr/bin/env bash
# 只停止占用本机端口 8921 的 VLSH Python 服务；重复执行不会报错。
set -u
PORT="${VLSH_PORT:-8921}"
case "$PORT" in
  ''|*[!0-9]*) echo "端口必须是数字。" >&2; exit 2 ;;
esac

if command -v lsof >/dev/null 2>&1; then
  pids="$(lsof -nP -iTCP:"$PORT" -sTCP:LISTEN -t 2>/dev/null | sort -u)"
elif command -v ss >/dev/null 2>&1; then
  pids="$(ss -ltpnH "sport = :$PORT" 2>/dev/null | sed -n 's/.*pid=\([0-9][0-9]*\).*/\1/p' | sort -u)"
elif command -v fuser >/dev/null 2>&1 && pids="$(fuser -n tcp "$PORT" 2>/dev/null)"; then
  pids="$(printf '%s\n' "$pids" | tr -s '[:space:]' '\n' | grep '^[0-9][0-9]*$' | sort -u)"
else
  echo "缺少 lsof、ss 或 fuser，无法安全确定端口 $PORT 的进程。" >&2
  exit 1
fi

if [ -z "$pids" ]; then
  echo "[VLSH] 端口 $PORT 当前没有监听进程。"
  exit 0
fi

# 不按名称批量杀进程；逐个检查端口所属进程，排除其他服务及无关 Python。
failed=0
for pid in $pids; do
  if [ -r "/proc/$pid/cmdline" ]; then
    cmd="$(tr '\000' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true)"
  else
    cmd="$(ps -p "$pid" -o command= 2>/dev/null || true)"
  fi
  case "$cmd" in
    *VLSH*serve.py*|*VLSH*launch.py*) ;;
    *) echo "[VLSH] 端口 $PORT 的 PID $pid 不是 VLSH 服务，跳过。" >&2; continue ;;
  esac
  if kill -TERM "$pid" 2>/dev/null; then
    attempts=0
    while kill -0 "$pid" 2>/dev/null && [ "$attempts" -lt 15 ]; do
      sleep 0.2
      attempts=$((attempts + 1))
    done
    if kill -0 "$pid" 2>/dev/null; then
      kill -KILL "$pid" 2>/dev/null || failed=1
    fi
  else
    # 若进程刚好已经退出，下面的实际端口检查仍会成功。
    if [ -e "/proc/$pid" ]; then failed=1; fi
  fi
done

if command -v lsof >/dev/null 2>&1; then
  if lsof -nP -iTCP:"$PORT" -sTCP:LISTEN -t >/dev/null 2>&1; then
    echo "[VLSH] 端口 $PORT 仍有监听，请检查进程权限或其他程序。" >&2
    exit 1
  fi
elif command -v ss >/dev/null 2>&1; then
  if [ -n "$(ss -ltnH "sport = :$PORT" 2>/dev/null)" ]; then
    echo "[VLSH] 端口 $PORT 仍有监听，请检查进程权限或其他程序。" >&2
    exit 1
  fi
fi
if [ "$failed" -ne 0 ]; then exit 1; fi
echo "[VLSH] 端口 $PORT 已释放；若 frpc 还在运行，未停止它。"
exit 0
