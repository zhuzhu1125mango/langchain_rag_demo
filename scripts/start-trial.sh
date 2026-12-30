#!/usr/bin/env bash
# =============================================================================
# P1-03 个人随笔 7 天试用：隔离环境一键启动（Git Bash / macOS / Linux）
#
#   bash scripts/start-trial.sh                 # 启动隔离基础设施 + 后端 8012 + 前端 5210
#   WITH_FRONTEND=0 bash scripts/start-trial.sh # 只启动基础设施与后端
#   TRIAL_PYTHON=/path/to/python bash scripts/start-trial.sh
#   （也可在已具备可执行位/直接执行环境的 shell 中使用 ./scripts/start-trial.sh）
#
# 隔离保证：
#   - 只操作 compose project rag-trial（容器 *-trial、卷 rag-trial-*）；
#   - 端口默认 5436 / 6381 / 9004 / 9005 / 19532 / 8012 / 5210，绝不指向
#     dev（5433/6379/8000/5173）或 prod（5434/6380/8001/4173）或实验端口；
#   - 配置与随机密钥写入 .env.trial（已被 .gitignore 忽略）；
#   - PID / 日志 / BM25 词表写入 .local/trial/（同样被 git 忽略）。
# =============================================================================
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" &>/dev/null && pwd)
ROOT=$(cd "$SCRIPT_DIR/.." &>/dev/null && pwd)
COMPOSE_FILE="$ROOT/docker-compose.trial.yml"
ENV_FILE="$ROOT/.env.trial"
STATE_DIR="$ROOT/.local/trial"
LOG_DIR="$STATE_DIR/logs"
mkdir -p "$LOG_DIR" "$STATE_DIR/bm25"

log()  { echo "[trial] $*"; }
fail() { echo "[trial][ERROR] $*" >&2; exit 1; }

find_python_bin() {
  if [ -n "${PYTHON_BIN:-}" ]; then echo "$PYTHON_BIN"; return; fi
  if command -v python >/dev/null 2>&1; then command -v python; return; fi
  command -v python3 || fail "找不到 python（用于生成 .env.trial 随机密钥）"
}

# 1. 生成未跟踪 .env.trial（随机十六进制密钥，避免特殊字符转义问题）
if [ ! -f "$ENV_FILE" ]; then
  PY_BOOT=$(find_python_bin)
  "$PY_BOOT" - "$ENV_FILE" <<'PYEOF'
import secrets, sys
path = sys.argv[1]
vals = {
    "TRIAL_POSTGRES_DB": "app_trial",
    "TRIAL_POSTGRES_USER": "trial_user",
    "TRIAL_POSTGRES_PASSWORD": secrets.token_hex(24),
    "TRIAL_REDIS_PASSWORD": secrets.token_hex(24),
    "TRIAL_MINIO_USER": "trial_minio",
    "TRIAL_MINIO_PASSWORD": secrets.token_hex(24),
    "TRIAL_SECRET_KEY": secrets.token_hex(32),
    "TRIAL_APP_INSTANCE_ID": "trial-notes-" + secrets.token_hex(4),
    "TRIAL_PG_PORT": "5436",
    "TRIAL_REDIS_PORT": "6381",
    "TRIAL_MINIO_PORT": "9004",
    "TRIAL_MINIO_CONSOLE_PORT": "9005",
    "TRIAL_MILVUS_PORT": "19532",
    "TRIAL_BACKEND_PORT": "8012",
    "TRIAL_FRONTEND_PORT": "5210",
}
with open(path, "w", encoding="utf-8", newline="\n") as f:
    for k, v in vals.items():
        f.write(f"{k}={v}\n")
PYEOF
  chmod 600 "$ENV_FILE" 2>/dev/null || true
  log "已生成随机密钥配置 $ENV_FILE（不提交 git）"
fi

set -a
# shellcheck disable=SC1090
source "$ENV_FILE"
set +a

# 2. 端口隔离硬校验：拒绝任何指向 dev/prod 默认数据端口的覆盖
for bad_pair in "TRIAL_PG_PORT:5433" "TRIAL_PG_PORT:5434" "TRIAL_REDIS_PORT:6379" "TRIAL_REDIS_PORT:6380" \
                "TRIAL_MILVUS_PORT:19530" "TRIAL_MILVUS_PORT:19531" "TRIAL_BACKEND_PORT:8000" "TRIAL_BACKEND_PORT:8001"; do
  var="${bad_pair%%:*}"; bad="${bad_pair##*:}"
  if [ "${!var}" = "$bad" ]; then
    fail "$var=${!var} 指向 dev/prod 端口 $bad，拒绝启动（试用必须使用独立端口）"
  fi
done

export PATH="$ROOT/.local/toolchains/node24:$PATH"
if [ -d "$ROOT/.local/toolchains/pnpm10/node_modules/.bin" ]; then
  export PATH="$ROOT/.local/toolchains/pnpm10/node_modules/.bin:$PATH"
fi

# 3. 启动 rag-trial 基础设施并等待健康
docker compose -p rag-trial -f "$COMPOSE_FILE" --env-file "$ENV_FILE" up -d

infra_healthy() {
  local name="$1" status
  status=$(docker inspect --format '{{.State.Health.Status}}' "$name" 2>/dev/null || echo "missing")
  [ "$status" = "healthy" ]
}

log "等待隔离容器健康（postgres/redis/minio/etcd/milvus，Milvus 首次初始化约 30~60s）..."
deadline=$(( $(date +%s) + ${TRIAL_INFRA_TIMEOUT:-240} ))
while true; do
  all_ok=1
  for c in postgres-trial redis-trial minio-trial etcd-trial milvus-trial; do
    infra_healthy "$c" || all_ok=0
  done
  [ "$all_ok" = "1" ] && break
  if [ "$(date +%s)" -gt "$deadline" ]; then
    docker ps --filter "name=trial" --format '{{.Names}} {{.Status}}' >&2
    fail "隔离基础设施在超时时间内未全部 healthy，请查看 docker logs <容器名>"
  fi
  sleep 3
done
log "5 个隔离容器全部 healthy（project=rag-trial）"

# 4. 启动后端（独立 host 进程，只连 rag-trial 的回环端口）
PY_BIN="${TRIAL_PYTHON:-}"
if [ -z "$PY_BIN" ]; then
  if [ -f "$ROOT/backend/.venv/Scripts/python.exe" ]; then PY_BIN="$ROOT/backend/.venv/Scripts/python.exe"
  elif [ -f "$ROOT/backend/.venv/bin/python" ]; then PY_BIN="$ROOT/backend/.venv/bin/python"
  else fail "未找到 backend/.venv，请设置 TRIAL_PYTHON=/path/to/python 后重试"
  fi
fi
[ -f "$PY_BIN" ] || [ -x "$PY_BIN" ] || fail "TRIAL_PYTHON 不可执行: $PY_BIN"

# 端口冲突预检（若本实例已健康运行则提示先 stop）
if curl -fsS "http://127.0.0.1:$TRIAL_BACKEND_PORT/health" >/dev/null 2>&1; then
  fail "端口 $TRIAL_BACKEND_PORT 已有服务响应，请先执行 bash scripts/stop-trial.sh"
fi

export APP_ENV=dev
export IN_DOCKER=false
export APP_INSTANCE_ID="$TRIAL_APP_INSTANCE_ID"
export SEMANTIC_CACHE_ENABLED=false
export SECRET_KEY="$TRIAL_SECRET_KEY"
export AUTH_ALLOW_REGISTRATION=true
export POSTGRES_HOST=127.0.0.1
export POSTGRES_PORT="$TRIAL_PG_PORT"
export POSTGRES_DB="$TRIAL_POSTGRES_DB"
export POSTGRES_USER="$TRIAL_POSTGRES_USER"
export POSTGRES_PASSWORD="$TRIAL_POSTGRES_PASSWORD"
export REDIS_HOST=127.0.0.1
export REDIS_PORT="$TRIAL_REDIS_PORT"
export REDIS_PASSWORD="$TRIAL_REDIS_PASSWORD"
export REDIS_DB=0
export MILVUS_HOST=127.0.0.1
export MILVUS_PORT="$TRIAL_MILVUS_PORT"
export MINIO_ENDPOINT="127.0.0.1:$TRIAL_MINIO_PORT"
export MINIO_SECURE=false
export MINIO_ACCESS_KEY="$TRIAL_MINIO_USER"
export MINIO_SECRET_KEY="$TRIAL_MINIO_PASSWORD"
export MINIO_BUCKET_NAME=trial-bucket
export OLLAMA_HOST="http://127.0.0.1:11434"
export OLLAMA_MODEL_NAME=qwen3:4b
export FAST_LLM_MODEL_NAME=qwen2.5:3b-instruct
export EMBEDDING_MODEL_NAME=bge-m3:latest
export SKIP_OLLAMA_CHECK=true
export MILVUS_BM25_VOCAB_DIR="$STATE_DIR/bm25"
export PYTHONIOENCODING=utf-8
if [ -d "$ROOT/backend/data/nltk_data" ]; then export NLTK_DATA="$ROOT/backend/data/nltk_data"; fi
if [ -d "$ROOT/backend/data/model_cache/huggingface" ]; then
  export HF_HOME="$ROOT/backend/data/model_cache/huggingface"
  export HF_HUB_OFFLINE=1
  export TRANSFORMERS_OFFLINE=1
fi
export PYTHONPATH="$ROOT/backend"

log "启动隔离后端 uvicorn（127.0.0.1:$TRIAL_BACKEND_PORT，APP_INSTANCE_ID=$TRIAL_APP_INSTANCE_ID，缓存关闭）"
(
  cd "$ROOT/backend"
  # --app-dir 把项目路径写入命令行；--header 注入启动标识，二者供 stop-trial.sh 做归属证据校验（B2c）
  exec "$PY_BIN" -m uvicorn src.main:app --host 127.0.0.1 --port "$TRIAL_BACKEND_PORT" \
    --app-dir "$ROOT/backend" --header "x-trial-instance-id: $TRIAL_APP_INSTANCE_ID" --log-level info
) >> "$LOG_DIR/backend.log" 2>&1 &
BACKEND_PID=$!
# Windows MSYS/Git Bash 下 $! 是 MSYS 伪 PID，须转成真实 Windows PID 供 stop-trial.sh taskkill 精确停止
case "$(uname -s)" in
  MINGW*|MSYS*|CYGWIN*)
    for _ in $(seq 1 20); do
      WP=$(cat "/proc/$BACKEND_PID/winpid" 2>/dev/null | tr -dc '0-9' || true)
      [ -n "$WP" ] && { BACKEND_PID="$WP"; break; }
      sleep 0.2
    done
    ;;
esac
echo "$BACKEND_PID" > "$STATE_DIR/backend.pid"

# 结构化 JSON 健康核验：同时要求 status=healthy、app_instance_id 精确匹配、semantic_cache_enabled === false
verify_trial_health_json() {
  local payload="$1"
  "$PY_BIN" -c '
import json, sys
try:
    d = json.loads(sys.argv[1])
except Exception:
    sys.exit(2)
ok = (
    isinstance(d, dict)
    and d.get("status") == "healthy"
    and isinstance(d.get("app_instance_id"), str)
    and d.get("app_instance_id") == sys.argv[2]
    and d.get("semantic_cache_enabled") is False
)
sys.exit(0 if ok else 1)
' "$payload" "$TRIAL_APP_INSTANCE_ID" >/dev/null 2>&1
}

log "等待后端 /health（最长 ${TRIAL_BACKEND_TIMEOUT:-300}s）..."
b_deadline=$(( $(date +%s) + ${TRIAL_BACKEND_TIMEOUT:-300} ))
backend_ok=0
while [ "$(date +%s)" -le "$b_deadline" ]; do
  if health_json=$(curl -fsS "http://127.0.0.1:$TRIAL_BACKEND_PORT/health" 2>/dev/null); then
    if verify_trial_health_json "$health_json"; then
      backend_ok=1
      break
    fi
  fi
  sleep 3
done
if [ "$backend_ok" != "1" ]; then
  tail -n 50 "$LOG_DIR/backend.log" >&2 || true
  fail "后端启动失败、app_instance_id 不符或 semantic_cache_enabled 未证明关闭，日志见 $LOG_DIR/backend.log（可执行 bash scripts/stop-trial.sh 清理）"
fi
log "后端健康检查通过（JSON 核验）：app_instance_id=$TRIAL_APP_INSTANCE_ID 匹配且 semantic_cache_enabled=false"

# 5. 启动前端 Vite（可选，默认开启）
if [ "${WITH_FRONTEND:-1}" = "1" ]; then
  [ -f "$ROOT/frontend/node_modules/vite/bin/vite.js" ] || fail "缺少 frontend/node_modules，请先在 frontend 执行 pnpm install（或 WITH_FRONTEND=0）"
  NODE_BIN=$(command -v node || true)
  [ -n "$NODE_BIN" ] || fail "找不到 node（需要 Node 24）"
  if curl -fsS "http://127.0.0.1:$TRIAL_FRONTEND_PORT/" >/dev/null 2>&1; then
    fail "前端端口 $TRIAL_FRONTEND_PORT 已被占用，请先执行 bash scripts/stop-trial.sh"
  fi
  (
    cd "$ROOT/frontend"
    export BACKEND_PROXY_TARGET="http://127.0.0.1:$TRIAL_BACKEND_PORT"
    # 绝对路径（含项目目录）+ 试用端口写入命令行，供 stop-trial.sh 做归属证据校验（B2c）
    exec "$NODE_BIN" "$ROOT/frontend/node_modules/vite/bin/vite.js" --host 127.0.0.1 --port "$TRIAL_FRONTEND_PORT" --strictPort
  ) >> "$LOG_DIR/frontend.log" 2>&1 &
  FRONTEND_PID=$!
case "$(uname -s)" in
  MINGW*|MSYS*|CYGWIN*)
    for _ in $(seq 1 20); do
      WP=$(cat "/proc/$FRONTEND_PID/winpid" 2>/dev/null | tr -dc '0-9' || true)
      [ -n "$WP" ] && { FRONTEND_PID="$WP"; break; }
      sleep 0.2
    done
    ;;
esac
echo "$FRONTEND_PID" > "$STATE_DIR/frontend.pid"
  sleep 4
  if ! curl -fsS "http://127.0.0.1:$TRIAL_FRONTEND_PORT/" >/dev/null 2>&1; then
    tail -n 30 "$LOG_DIR/frontend.log" >&2 || true
    fail "前端启动失败，日志见 $LOG_DIR/frontend.log"
  fi
  log "前端已启动：http://127.0.0.1:$TRIAL_FRONTEND_PORT/personal/notes"
fi

cat <<EOF

============================================================
P1-03 个人随笔隔离试用环境已就绪
  入口页面 : http://127.0.0.1:${TRIAL_FRONTEND_PORT}/personal/notes （WITH_FRONTEND=0 时仅后端）
  后端健康 : http://127.0.0.1:${TRIAL_BACKEND_PORT}/health
  实例标识 : ${TRIAL_APP_INSTANCE_ID}（非 dev / 非实验实例）
  数据归属 : rag-trial-postgres-data（与 dev/prod/实验库完全分离）
  语义缓存 : SEMANTIC_CACHE_ENABLED=false
  停止方式 : bash scripts/stop-trial.sh   （保留数据卷，7 天试用续用）
  七天模板 : docs/guide/personal-notes-trial-7d.md
============================================================
EOF
