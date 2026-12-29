#!/usr/bin/env bash
# =============================================================================
# P1-03 个人随笔试用环境停止脚本
#
#   bash scripts/stop-trial.sh                    # 停止后端/前端进程与 rag-trial 容器，保留数据卷
#   bash scripts/stop-trial.sh --reset-volumes    # 额外删除 rag-trial 专属数据卷（仅用于合成验收后重置）
#
# 安全约束（B2c review-ea42911 加强）：
#   - 只停止 .local/trial/*.pid 记录的进程，且必须同时满足全部归属证据才终止：
#       后端：命令行含 uvicorn + src.main:app + --port <TRIAL_BACKEND_PORT>
#             + 本项目路径 + 启动标识 x-trial-instance-id: <TRIAL_APP_INSTANCE_ID>
#       前端：命令行含 vite.js + --port <TRIAL_FRONTEND_PORT> + --strictPort + 本项目路径
#     （端口、实例号来自 .env.trial；路径须含当前仓库根目录）
#   - 命令行读不到、.env.trial 缺失、端口或路径不符、启动标识不符 → 一律跳过终止并打印 WARN
#     （防止 PID 复用误杀其它项目的 uvicorn / vite 进程）。
#   - 只对 compose project rag-trial 执行 down，绝不触碰 rag-dev / rag-prod / 实验容器。
# =============================================================================
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" &>/dev/null && pwd)
ROOT=$(cd "$SCRIPT_DIR/.." &>/dev/null && pwd)
STATE_DIR="$ROOT/.local/trial"
COMPOSE_FILE="$ROOT/docker-compose.trial.yml"
ENV_FILE="$ROOT/.env.trial"

read_pid_cmdline() {
  local pid="$1" cmdline="" ps_bin="powershell"
  ps_bin="${ps_bin}.exe"
  case "$(uname -s)" in
    MINGW*|MSYS*|CYGWIN*)
      # pidfile 在 Windows 记录原生 Windows PID，优先用 Win32_Process 读取其真实命令行
      if command -v "$ps_bin" >/dev/null 2>&1; then
        cmdline=$("$ps_bin" -NoProfile -Command "(Get-CimInstance Win32_Process -Filter \"ProcessId=$pid\").CommandLine" 2>/dev/null | tr -d '\r\n' || true)
      fi
      ;;
  esac
  if [ -z "$cmdline" ]; then
    cmdline=$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true)
  fi
  if [ -z "$cmdline" ]; then
    cmdline=$(ps -p "$pid" -o args= 2>/dev/null || true)
  fi
  printf '%s' "$cmdline"
}

pid_is_alive() {
  local pid="$1"
  case "$(uname -s)" in
    MINGW*|MSYS*|CYGWIN*)
      tasklist //FI "PID eq $pid" 2>/dev/null | grep -Eq "[[:space:]]${pid}[[:space:]]" && return 0
      return 1
      ;;
  esac
  kill -0 "$pid" 2>/dev/null
}

# 从 .env.trial 读取单个键值（只读、不 source，避免执行外部内容）
_env_value() {
  local key="$1"
  [ -f "$ENV_FILE" ] || return 0
  grep -E "^${key}=" "$ENV_FILE" 2>/dev/null | tail -n 1 | cut -d= -f2- | tr -d '\r"' || true
}

# 加载试用归属标识：后端端口 / 前端端口 / 启动实例号。任一缺失返回非零（归属不清 → 不停止）
load_trial_identity() {
  TRIAL_BACKEND_PORT=$(_env_value TRIAL_BACKEND_PORT)
  TRIAL_FRONTEND_PORT=$(_env_value TRIAL_FRONTEND_PORT)
  TRIAL_APP_INSTANCE_ID=$(_env_value TRIAL_APP_INSTANCE_ID)
  [ -n "$TRIAL_BACKEND_PORT" ] && [ -n "$TRIAL_FRONTEND_PORT" ] && [ -n "$TRIAL_APP_INSTANCE_ID" ]
}

# 命令行包含子串（统一 \ → /；Windows 下大小写不敏感）
cmdline_contains() {
  local haystack needle
  haystack=$(printf '%s' "$1" | tr '\\' '/')
  needle=$(printf '%s' "$2" | tr '\\' '/')
  case "$(uname -s)" in
    MINGW*|MSYS*|CYGWIN*)
      haystack=$(printf '%s' "$haystack" | tr '[:upper:]' '[:lower:]')
      needle=$(printf '%s' "$needle" | tr '[:upper:]' '[:lower:]')
      ;;
  esac
  case "$haystack" in
    *"$needle"*) return 0 ;;
  esac
  return 1
}

# 端口参数独立成词匹配：--port 8012 不能命中 --port 80120
cmdline_has_port() {
  local cmdline="$1" port="$2"
  cmdline_contains "$cmdline" "--port ${port} " && return 0
  case "$cmdline" in
    *"--port ${port}") return 0 ;;
  esac
  return 1
}

# 命令行包含当前仓库根目录（项目路径证据；兼容 MSYS 的 /c/... 与 Windows 的 C:/... 两种写法）
cmdline_has_project_path() {
  local cmdline="$1" root_norm
  root_norm=$(printf '%s' "$ROOT" | tr '\\' '/')
  cmdline_contains "$cmdline" "${root_norm}/" && return 0
  if command -v cygpath >/dev/null 2>&1; then
    local m u
    m=$(cygpath -m "$ROOT" 2>/dev/null | tr '\\' '/' || true)
    u=$(cygpath -u "$ROOT" 2>/dev/null | tr '\\' '/' || true)
    [ -n "$m" ] && cmdline_contains "$cmdline" "${m}/" && return 0
    [ -n "$u" ] && cmdline_contains "$cmdline" "${u}/" && return 0
  fi
  return 1
}

# 校验命令行归属证据。返回 0 = 证据充分属于本试用栈；返回 1 时在 stdout 输出缺失原因
verify_pid_ownership() {
  local role="$1" cmdline="$2"
  case "$role" in
    backend)
      cmdline_contains "$cmdline" "uvicorn" || { printf '命令行不含 uvicorn'; return 1; }
      cmdline_contains "$cmdline" "src.main:app" || { printf '命令行不含 src.main:app'; return 1; }
      cmdline_has_port "$cmdline" "$TRIAL_BACKEND_PORT" || { printf '命令行不含试用端口 --port %s' "$TRIAL_BACKEND_PORT"; return 1; }
      cmdline_contains "$cmdline" "x-trial-instance-id: ${TRIAL_APP_INSTANCE_ID}" || { printf '命令行不含试用启动标识 x-trial-instance-id: %s' "$TRIAL_APP_INSTANCE_ID"; return 1; }
      ;;
    frontend)
      cmdline_contains "$cmdline" "vite.js" || { printf '命令行不含 vite.js'; return 1; }
      cmdline_has_port "$cmdline" "$TRIAL_FRONTEND_PORT" || { printf '命令行不含试用前端端口 --port %s' "$TRIAL_FRONTEND_PORT"; return 1; }
      cmdline_contains "$cmdline" "--strictPort" || { printf '命令行不含 --strictPort'; return 1; }
      ;;
    *)
      printf '未知试用进程角色：%s' "$role"
      return 1
      ;;
  esac
  cmdline_has_project_path "$cmdline" || { printf '命令行不含本项目试用目录 %s' "$ROOT"; return 1; }
  return 0
}

stop_pid_file() {
  local file="$1" role="$2"
  [ -f "$file" ] || return 0
  local pid cmdline reason
  pid=$(cat "$file" 2>/dev/null | tr -dc '0-9' || true)
  if [ -z "$pid" ]; then rm -f "$file"; return 0; fi
  if pid_is_alive "$pid"; then
    cmdline=$(read_pid_cmdline "$pid" || true)
    if [ -z "$cmdline" ]; then
      echo "[trial][WARN] PID $pid 命令行无法确认归属，跳过终止（不杀任何未确认进程）"
    elif ! load_trial_identity; then
      echo "[trial][WARN] PID $pid 缺少 .env.trial 试用归属标识（端口/实例号），无法确认属于 rag-trial，跳过终止"
    elif ! reason=$(verify_pid_ownership "$role" "$cmdline"); then
      echo "[trial][WARN] PID $pid 归属证据不足（$reason），跳过终止（防止 PID 复用误杀）: $cmdline"
    else
      echo "[trial] 停止 $role 进程 PID=$pid"
      case "$(uname -s)" in
        MINGW*|MSYS*|CYGWIN*)
          if ! taskkill //PID "$pid" //T //F >/dev/null 2>&1; then
            echo "[trial][WARN] taskkill 终止 PID=$pid 返回非零（可能已退出）"
          fi
          ;;
        *) kill "$pid" 2>/dev/null || true; sleep 1; kill -9 "$pid" 2>/dev/null || true ;;
      esac
    fi
  fi
  rm -f "$file"
}

main() {
  stop_pid_file "$STATE_DIR/frontend.pid" frontend
  stop_pid_file "$STATE_DIR/backend.pid" backend

  if [ -f "$ENV_FILE" ]; then
    if [ "${1:-}" = "--reset-volumes" ]; then
      echo "[trial] 停止 rag-trial 容器并删除 rag-trial 专属卷（不影响 rag-dev/rag-prod）"
      docker compose -p rag-trial -f "$COMPOSE_FILE" --env-file "$ENV_FILE" down -v
    else
      echo "[trial] 停止 rag-trial 容器（保留 rag-trial 数据卷）"
      docker compose -p rag-trial -f "$COMPOSE_FILE" --env-file "$ENV_FILE" down
    fi
  else
    echo "[trial] 未找到 $ENV_FILE，跳过 compose down"
  fi
  echo "[trial] 完成。"
}

if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
  main "$@"
fi