#!/usr/bin/env bash
# macOS Finder 双击：只关闭 VLSH 的 8921 服务。
set -u
PORT="${VLSH_PORT:-8921}"
case "$PORT" in
  ''|*[!0-9]*) echo '端口必须是数字。'; read -r -p '按回车关闭窗口…' _; exit 2 ;;
esac
if ! command -v python3 >/dev/null 2>&1; then
  echo '未找到 python3，无法检查 8921 的监听进程。'; read -r -p '按回车关闭窗口…' _; exit 1
fi
python3 - "$PORT" <<'PY'
import errno
import os
import signal
import subprocess
import sys
import time

port = int(sys.argv[1])

def owners():
    result = set()
    # macOS lsof, and Linux lsof. Omitted -i argument applies to only port.
    for args in (
        ['lsof', '-nP', '-iTCP:%d' % port, '-sTCP:LISTEN', '-Fp'],
        ['ss', '-ltpnH', 'sport = :%d' % port],
    ):
        try:
            text = subprocess.check_output(args, text=True, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.CalledProcessError):
            continue
        for line in text.splitlines():
            if args[0] == 'lsof':
                if line.startswith('p'):
                    result.add(line[1:])
            else:
                # iproute2/listening socket, pid=NNN; sshd/sshd example is parser-safe.
                import re
                result.update(re.findall(r'\bpid=(\d+)\b', line))
        return result
    try:
        text = subprocess.check_output(['fuser', '-n', 'tcp', str(port)], text=True, stderr=subprocess.DEVNULL)
        return set(text.split())
    except (OSError, subprocess.CalledProcessError):
        raise SystemExit('缺少 lsof、ss 或 fuser，无法检查端口。')

def port_busy():
    try:
        out = subprocess.check_output(['lsof', '-nP', '-iTCP:%d' % port, '-sTCP:LISTEN', '-t'], text=True, stderr=subprocess.DEVNULL)
        if out.strip():
            return True
    except (OSError, subprocess.CalledProcessError):
        pass
    return False

pids = owners()
if not pids:
    print('[VLSH] 端口 %d 当前没有监听进程。' % port)
    raise SystemExit(0)
for raw in sorted(pids):
    if not raw.isdigit():
        continue
    pid = int(raw)
    try:
        cmd = subprocess.check_output(['ps', '-p', str(pid), '-o', 'command='], text=True)
    except (OSError, subprocess.CalledProcessError):
        continue
    if not ('VLSH' in cmd and ('serve.py' in cmd or 'launch.py' in cmd)):
        print('[VLSH] PID %d 不是 VLSH 服务，跳过。' % pid)
        continue
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError as error:
        if error.errno != errno.ESRCH:
            print('无法结束 PID %d：%s' % (pid, error))
            continue
    time.sleep(0.2)
    if port_busy():
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
if port_busy():
    print('[VLSH] 端口 %d 仍有监听，请检查进程权限或其他程序。' % port)
    raise SystemExit(1)
print('[VLSH] 端口 %d 已释放；若 frpc 还在运行，未停止它。' % port)
PY
code=$?
if [ "$code" -ne 0 ]; then read -r -p '按回车关闭窗口…' _; fi
exit "$code"
