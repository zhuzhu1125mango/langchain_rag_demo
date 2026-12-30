"""B1/B2c 试用启停脚本安全约束测试（仅调用 bash 与临时文件，不触碰 Docker、真实试用栈或真实进程）。"""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
STOP_SCRIPT = REPO / "scripts" / "stop-trial.sh"
START_SCRIPT = REPO / "scripts" / "start-trial.sh"


def _find_bash() -> str | None:
    """Windows 下优先 Git Bash（system32 的 bash 是 WSL，不能执行 Windows 路径脚本）。"""
    candidates: list[str] = []
    if os.name == "nt":
        for c in (r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files\Git\usr\bin\bash.exe"):
            if Path(c).exists():
                candidates.append(c)
    found = shutil.which("bash")
    if found and "system32" not in found.lower():
        candidates.append(found)
    return candidates[0] if candidates else None


bash = _find_bash()
pytestmark = pytest.mark.skipif(bash is None, reason="需要 bash 环境")


def _bash_root() -> str:
    """REPO 在 bash 里的路径写法：MSYS 下 C:/a/b → /c/a/b；POSIX 不变。"""
    p = REPO.as_posix()
    m = re.match(r"^([A-Za-z]):/(.*)$", p)
    return f"/{m.group(1).lower()}/{m.group(2)}" if m else p


ROOT_BASH = _bash_root()

ENV_OK = "TRIAL_BACKEND_PORT=8012\nTRIAL_FRONTEND_PORT=5210\nTRIAL_APP_INSTANCE_ID=trial-notes-test\n"

# 归属证据充分的后端命令行：uvicorn + src.main:app + 试用端口 8012 + 项目路径 + 启动标识
BACKEND_OK = (
    "C:/python.exe -m uvicorn src.main:app --host 127.0.0.1 --port 8012 "
    '--app-dir {ROOT}/backend --header "x-trial-instance-id: trial-notes-test" --log-level info'
)
# 归属证据充分的前端命令行：项目内 vite.js + 试用端口 5210 + --strictPort
FRONTEND_OK = (
    '"C:/node/node.exe" {ROOT}/frontend/node_modules/vite/bin/vite.js '
    "--host 127.0.0.1 --port 5210 --strictPort"
)


def _prelude(tmp_path: Path, *, env_text: str | None, mock_kill: bool = True) -> str:
    """source stop-trial.sh 的最小桩环境：GNU/Linux 分支 + 记录型 kill，不触碰任何真实进程。"""
    env_block = ""
    if env_text is not None:
        (tmp_path / ".env.trial").write_text(env_text, encoding="utf-8")
        env_block = 'ENV_FILE="$TMP_DIR/.env.trial"\n'
    kill_mock = 'kill() { echo "SENTINEL_KILL $1"; }\n' if mock_kill else ""
    return f"""
export PATH="/usr/bin:/bin:$PATH"
set -euo pipefail
source "{STOP_SCRIPT.as_posix()}"
TMP_DIR="{tmp_path.as_posix()}"
{env_block}
pid_is_alive() {{ return 0; }}
read_pid_cmdline() {{ cat "$TMP_DIR/cmdline.txt" 2>/dev/null || true; }}
taskkill() {{ echo "SENTINEL_TASKKILL"; }}
{kill_mock}uname() {{ printf 'Linux'; }}
"""


def _run_case(
    tmp_path: Path,
    cmdline: str | None,
    *,
    env_text: str | None = ENV_OK,
    role: str = "backend",
) -> str:
    (tmp_path / "cmdline.txt").write_text((cmdline or "").replace("{ROOT}", ROOT_BASH), encoding="utf-8")
    script = _prelude(tmp_path, env_text=env_text) + f"""
echo "9101" > "$TMP_DIR/case.pid"
stop_pid_file "$TMP_DIR/case.pid" "{role}"
"""
    proc = subprocess.run([bash, "-c", script], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert proc.stderr == "", proc.stderr
    return proc.stdout


def test_stop_script_kills_only_with_complete_trial_ownership_evidence(tmp_path):
    ok = _run_case(tmp_path, BACKEND_OK)
    assert "SENTINEL_KILL 9101" in ok and "停止 backend 进程 PID=9101" in ok, ok

    ok_fe = _run_case(tmp_path, FRONTEND_OK, role="frontend")
    assert "SENTINEL_KILL 9101" in ok_fe and "停止 frontend 进程 PID=9101" in ok_fe, ok_fe


def test_stop_script_skips_when_pid_reused_by_unrelated_process(tmp_path):
    # 1) 命令行为空（无法确认归属）
    out = _run_case(tmp_path, None)
    assert "跳过终止" in out and "SENTINEL_KILL" not in out, out

    # 2) 其它项目目录的 uvicorn 复用 PID：端口 8012、启动头都相同，但项目路径不是本仓库
    other_project = BACKEND_OK.replace("{ROOT}/backend", "/srv/other_project/backend")
    out = _run_case(tmp_path, other_project)
    assert "跳过终止" in out and "SENTINEL_KILL" not in out and "本项目试用目录" in out, out

    # 3) 同项目路径但端口不是试用端口（dev 8000 的旧进程）
    dev_port = BACKEND_OK.replace("--port 8012", "--port 8000")
    out = _run_case(tmp_path, dev_port)
    assert "跳过终止" in out and "SENTINEL_KILL" not in out and "--port 8012" in out, out

    # 4) 同项目路径同端口但缺少启动标识（旧版本启动脚本/旧进程）
    no_marker = (
        'C:/python.exe -m uvicorn src.main:app --host 127.0.0.1 --port 8012 --app-dir {ROOT}/backend --log-level info'
    )
    out = _run_case(tmp_path, no_marker)
    assert "跳过终止" in out and "SENTINEL_KILL" not in out and "x-trial-instance-id" in out, out

    # 5) 有启动标识但实例号不是当前 .env.trial 的实例号（其它试用实例/过期 pidfile）
    wrong_instance = BACKEND_OK.replace("trial-notes-test", "trial-notes-other")
    out = _run_case(tmp_path, wrong_instance)
    assert "跳过终止" in out and "SENTINEL_KILL" not in out and "x-trial-instance-id" in out, out

    # 6) 其它项目的 vite.js 复用 PID：同端口 5210 + --strictPort，但路径不在本仓库
    other_vite = "/usr/bin/node /srv/other_app/frontend/node_modules/vite/bin/vite.js --host 127.0.0.1 --port 5210 --strictPort"
    out = _run_case(tmp_path, other_vite, role="frontend")
    assert "跳过终止" in out and "SENTINEL_KILL" not in out and "本项目试用目录" in out, out

    # 7) 本项目 vite.js 但端口是 dev 5173
    dev_vite = FRONTEND_OK.replace("--port 5210", "--port 5173")
    out = _run_case(tmp_path, dev_vite, role="frontend")
    assert "跳过终止" in out and "SENTINEL_KILL" not in out and "--port 5210" in out, out

    # 8) 本项目 vite.js + 试用端口但缺 --strictPort（无法证明就是试用启动命令）
    no_strict = FRONTEND_OK.replace(" --strictPort", "")
    out = _run_case(tmp_path, no_strict, role="frontend")
    assert "跳过终止" in out and "SENTINEL_KILL" not in out and "--strictPort" in out, out

    # 9) 端口前缀混淆：--port 80120 不应命中 --port 8012
    long_port = BACKEND_OK.replace("--port 8012", "--port 80120")
    out = _run_case(tmp_path, long_port)
    assert "跳过终止" in out and "SENTINEL_KILL" not in out, out


def test_stop_script_skips_when_trial_identity_file_missing_or_incomplete(tmp_path):
    # .env.trial 不存在：无法知道试用端口/实例号 → 任何进程都不停止
    out = _run_case(tmp_path, BACKEND_OK, env_text=None)
    assert "跳过终止" in out and "SENTINEL_KILL" not in out and ".env.trial" in out, out

    # .env.trial 缺少实例号 → 同样不停止
    incomplete = "TRIAL_BACKEND_PORT=8012\nTRIAL_FRONTEND_PORT=5210\n"
    out = _run_case(tmp_path, BACKEND_OK, env_text=incomplete)
    assert "跳过终止" in out and "SENTINEL_KILL" not in out and ".env.trial" in out, out


def test_stop_script_kill_branch_actually_invokes_terminator_when_confirmed(tmp_path):
    # 只终止本测试自己启动的 sleep 30 子进程，绝不触碰机器上任何其他进程（也不是 MySQL/agent 等系统进程）
    (tmp_path / ".env.trial").write_text(ENV_OK, encoding="utf-8")
    (tmp_path / "cmdline.txt").write_text(
        BACKEND_OK.replace("{ROOT}", ROOT_BASH).replace('"', ""), encoding="utf-8"
    )
    script = _prelude(tmp_path, env_text=ENV_OK, mock_kill=False) + """
sleep 30 &
TARGET_PID=$!
echo "$TARGET_PID" > "$TMP_DIR/live.pid"
pid_is_alive() { kill -0 "$TARGET_PID" 2>/dev/null; }
stop_pid_file "$TMP_DIR/live.pid" backend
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


def test_start_script_embeds_ownership_markers_in_command_lines():
    """B2c：start-trial.sh 启动命令必须携带 stop-trial.sh 校验所依赖的归属证据。"""
    text = START_SCRIPT.read_text(encoding="utf-8")
    assert '--app-dir "$ROOT/backend"' in text
    assert '--header "x-trial-instance-id: $TRIAL_APP_INSTANCE_ID"' in text
    assert '"$ROOT/frontend/node_modules/vite/bin/vite.js"' in text
    assert '--port "$TRIAL_FRONTEND_PORT" --strictPort' in text
    # 文档统一推荐 bash scripts/... 写法（不依赖可执行位）
    guide = (REPO / "docs" / "guide" / "personal-notes-trial-7d.md").read_text(encoding="utf-8")
    assert "bash scripts/start-trial.sh" in guide and "bash scripts/stop-trial.sh" in guide