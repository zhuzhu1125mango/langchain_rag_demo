#!/usr/bin/env bash
# =============================================================================
# P1-03 个人随笔试用环境停止脚本
#
#   ./scripts/stop-trial.sh                    # 停止后端/前端进程与 rag-trial 容器，保留数据卷
#   ./scripts/stop-trial.sh --reset-volumes    # 额外删除 rag-trial 专属数据卷（仅用于合成验收后重置）
#
# 安全约束：只停止 .local/trial/*.pid 记录的本试用进程；PID 命令行必须可读取且含对应标识
#           （uvicorn / vite.js），命令行读不到或不含标识时一律跳过终止（防 PID 复用误杀）。
#           只对 compose project rag-trial 执行 down，绝不触碰 rag-dev / rag-prod / 实验容器。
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

stop_pid_file() {
  local file="$1" expect="$2"
  [ -f "$file" ] || return 0
  local pid cmdline
  pid=$(cat "$file" 2>/dev/null | tr -dc '0-9' || true)
  if [ -z "$pid" ]; then rm -f "$file"; return 0; fi
  if pid_is_alive "$pid"; then
    cmdline=$(read_pid_cmdline "$pid" || true)
    if [ -z "$cmdline" ]; then
      echo "[trial][WARN] PID $pid 命令行无法确认归属，跳过终止（不杀任何未确认进程）"
    elif ! printf '%s' "$cmdline" | grep -q "$expect"; then
      echo "[trial][WARN] PID $pid 命令行不含 $expect，跳过终止（防止 PID 复用误杀）: $cmdline"
    else
      echo "[trial] 停止 $expect 进程 PID=$pid"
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
  stop_pid_file "$STATE_DIR/frontend.pid" "vite.js"
  stop_pid_file "$STATE_DIR/backend.pid" "uvicorn"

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
