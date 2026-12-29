"""B1 试用启停脚本安全约束测试（仅调用 bash 与临时文件，不触碰 Docker 或真实进程）。"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
STOP_SCRIPT = REPO / "scripts" / "stop-trial.sh"
START_SCRIPT = REPO / "scripts" / "start-trial.sh"

bash = __import__("shutil").which("bash")
pytestmark = pytest.mark.skipif(bash is None, reason="需要 bash 环境")


def test_stop_script_skips_kill_when_pid_ownership_unconfirmed(tmp_path):
    script = f"""
export PATH="/usr/bin:/bin:$PATH"
set -euo pipefail
source "{STOP_SCRIPT.as_posix()}"
TMP_DIR="{tmp_path.as_posix()}"
pid_is_alive() {{ return 0; }}
taskkill() {{ echo "SENTINEL_TASKKILL"; }}
kill() {{ echo "SENTINEL_KILL $1"; }}
uname() {{ printf 'Linux'; }}

# 1) 命令行为空（无法确认归属）→ 必须跳过终止
echo "4242" > "$TMP_DIR/a.pid"
read_pid_cmdline() {{ printf ''; }}
stop_pid_file "$TMP_DIR/a.pid" "uvicorn"

# 2) 命令行属于其他进程 → 必须跳过终止
echo "4243" > "$TMP_DIR/b.pid"
read_pid_cmdline() {{ printf 'C:/other/unrelated-program.exe --foo'; }}
stop_pid_file "$TMP_DIR/b.pid" "uvicorn"

# 3) 命令行确认是本试用 uvicorn → 允许走终止分支（mock 记录）
echo "4244" > "$TMP_DIR/c.pid"
read_pid_cmdline() {{ printf 'python.exe -m uvicorn src.main:app --port 8012'; }}
stop_pid_file "$TMP_DIR/c.pid" "uvicorn"
"""
    proc = subprocess.run([bash, "-c", script], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    out = proc.stdout
    assert out.count("跳过终止") == 2
    assert "SENTINEL_KILL 4242" not in out and "SENTINEL_KILL 4243" not in out
    assert "SENTINEL_KILL 4244" in out  # 仅命令行确认归属的 4244 被终止
    assert "停止 uvicorn 进程 PID=4244" in out


def test_stop_script_kill_branch_actually_invokes_terminator_when_confirmed(tmp_path):
    # 只终止本测试自己启动的 sleep 30 子进程，绝不触碰机器上任何其他进程
    script = f"""
export PATH="/usr/bin:/bin:$PATH"
set -euo pipefail
source "{STOP_SCRIPT.as_posix()}"
TMP_DIR="{tmp_path.as_posix()}"
sleep 30 &
TARGET_PID=$!
echo "$TARGET_PID" > "$TMP_DIR/live.pid"
pid_is_alive() {{ kill -0 "$TARGET_PID" 2>/dev/null; }}
read_pid_cmdline() {{ printf 'python -m uvicorn src.main:app'; }}
uname() {{ printf 'Linux'; }}
stop_pid_file "$TMP_DIR/live.pid" "uvicorn"
if kill -0 "$TARGET_PID" 2>/dev/null; then
  echo "STILL_ALIVE"
  kill -9 "$TARGET_PID" 2>/dev/null || true
  exit 1
else
  echo "TERMINATED_OWN_SLEEP_OK"
fi
[ ! -f "$TMP_DIR/live.pid" ] || exit 2
"""
    proc = subprocess.run([bash, "-c", script], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "TERMINATED_OWN_SLEEP_OK" in proc.stdout


def test_start_trial_health_json_requires_both_instance_and_cache_false():
    text = START_SCRIPT.read_text(encoding="utf-8")
    start_idx = text.index("verify_trial_health_json() {")
    end_idx = text.index("\n}\n", start_idx) + 3
    func_block = text[start_idx:end_idx]

    good = {"status": "healthy", "app_instance_id": "trial-notes-abc", "semantic_cache_enabled": False}
    bad_payloads = [
        {**good, "app_instance_id": "trial-notes-other"},
        {**good, "app_instance_id": None},
        {k: v for k, v in good.items() if k != "app_instance_id"},
        {**good, "semantic_cache_enabled": True},
        {**good, "semantic_cache_enabled": "false"},
        {k: v for k, v in good.items() if k != "semantic_cache_enabled"},
        {**good, "status": "degraded"},
    ]
    snippet = f'export PATH="/usr/bin:/bin:$PATH"; PY_BIN="{sys.executable}"; TRIAL_APP_INSTANCE_ID="trial-notes-abc"; {func_block}\nverify_trial_health_json "$1"'
    ok_run = subprocess.run([bash, "-c", snippet, "bash", json.dumps(good)], capture_output=True, text=True, timeout=30)
    assert ok_run.returncode == 0, ok_run.stderr
    for bad in bad_payloads:
        bad_run = subprocess.run([bash, "-c", snippet, "bash", json.dumps(bad)], capture_output=True, text=True, timeout=30)
        assert bad_run.returncode != 0, f"坏 health 不应放行: {bad}"
