#!/bin/bash
#
# LangChain RAG Demo - Stop Production Environment
#
# Usage:
#   ./scripts/stop-prod.sh           # Stop services
#   ./scripts/stop-prod.sh --clean   # Stop and remove volumes
#

set -e

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" &>/dev/null && pwd)
COMPOSE_FILE="$SCRIPT_DIR/../docker-compose.yml"
ENV_FILE="$SCRIPT_DIR/../.env.prod"

# Determine docker compose command
if docker compose version &> /dev/null; then
    DOCKER_COMPOSE_CMD="docker compose"
elif command -v docker-compose &> /dev/null; then
    DOCKER_COMPOSE_CMD="docker-compose"
else
    echo "Error: Docker Compose not found"
    exit 1
fi

# Color support
if [[ -t 1 ]] && [[ -z "${NO_COLOR:-}" ]]; then
    RED='\033[0;31m'
    GREEN='\033[0;32m'
    YELLOW='\033[0;33m'
    CYAN='\033[0;36m'
    BOLD='\033[1m'
    NC='\033[0m'
else
    RED=''
    GREEN=''
    YELLOW=''
    CYAN=''
    BOLD=''
    NC=''
fi

echo ""
echo -e "${BOLD}========================================${NC}"
echo -e "${BOLD}  停止生产环境${NC}"
echo -e "${BOLD}========================================${NC}"
echo ""
echo -e "${RED}⚠ 警告: 这是生产环境${NC}"
echo ""

if [[ "${1:-}" == "--clean" ]]; then
    echo -e "${RED}严重警告: 将删除所有生产数据！${NC}"
    echo "这包括数据库、向量存储、对象存储中的所有数据！"
    echo ""
    read -p "输入 'DELETE' 确认删除所有数据: " -r response
    if [[ "$response" != "DELETE" ]]; then
        echo "已取消"
        exit 0
    fi
    echo ""
    echo "停止服务并删除数据卷..."
    $DOCKER_COMPOSE_CMD -f "$COMPOSE_FILE" --env-file "$ENV_FILE" down -v
    echo ""
    echo -e "${GREEN}✓ 生产环境已停止，数据卷已删除${NC}"
else
    echo "停止服务..."
    $DOCKER_COMPOSE_CMD -f "$COMPOSE_FILE" --env-file "$ENV_FILE" down
    echo ""
    echo -e "${GREEN}✓ 生产环境已停止${NC}"
    echo ""
    echo "提示: 使用 './scripts/stop-prod.sh --clean' 可同时删除数据卷（危险操作）"
    echo ""
    echo -e "${YELLOW}⚠ 注意: 容器已移除，'docker system df' 现在会把所有数据卷显示为「100% 可回收」。${NC}"
    echo -e "${YELLOW}  这是统计口径的假象——没有容器引用 ≠ 数据可删，卷本身完好无损。${NC}"
    echo -e "${YELLOW}  请勿执行: docker system prune -a --volumes${NC}"
    echo -e "${YELLOW}  该命令会删除 postgres / milvus / minio 的全部数据卷，不可恢复。${NC}"
    echo -e "${YELLOW}  要回收磁盘请用 ./scripts/compact-docker-disk.ps1（只压缩 vhdx，不动数据）。${NC}"
fi

echo ""
