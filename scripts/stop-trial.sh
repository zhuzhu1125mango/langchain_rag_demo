#!/usr/bin/env bash
# =============================================================================
# P1-03 个人随笔试用环境停止脚本
#
#   ./scripts/stop-trial.sh                    # 停止后端/前端进程与 rag-trial 容器，保留数据卷
#   ./scripts/stop-trial.sh --reset-volumes    # 额外删除 rag-trial 专属数据卷（仅用于合成验收后重置）
#
# 安全约束：只停止 .local/trial/*.pid 记录的本试用进程（并核对命令行含 uvicorn/vite），
#           只对 compose project rag-trial 执行 down，绝不触碰 rag-dev / rag-prod / 实验容器。
# =============================================================================
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" &>/dev/null && pwd)
ROOT=$(cd "$SCRIPT_DIR/.." &>/dev/null && pwd)
STATE_DIR="$ROOT/.local/trial"
COMPOSE_FILE="$ROOT/docker-compose.trial.yml"
ENV_FILE="$ROOT/.env.trial"

stop_pid_file() {
  local file="$1" expect="$2"
  [ -f "$file" ] || return 0
  local pid cmdline
  pid=$(cat "$file" 2>/dev/null | tr -dc '0-9' || true)
  if [ -z "$pid" ]; then rm -f "$file"; return 0; fi
  if kill -0 "$pid" 2>/dev/null; then
    cmdline=$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true)
    if [ -n "$cmdline" ] && ! printf '%s' "$cmdline" | grep -q "$expect"; then
      echo "[trial][WARN] PID $pid 命令行不含 $expect，跳过终止（防止 PID 复用误杀）: $cmdline"
    else
      echo "[trial] 停止 $expect 进程 PID=$pid"
      case "$(uname -s)" in
        MINGW*|MSYS*|CYGWIN*) taskkill //PID "$pid" //T //F >/dev/null 2>&1 || true ;;
        *) kill "$pid" 2>/dev/null || true; sleep 1; kill -9 "$pid" 2>/dev/null || true ;;
      esac
    fi
  fi
  rm -f "$file"
}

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
