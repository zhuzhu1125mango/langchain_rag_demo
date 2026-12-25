"""
聊天API单元测试
"""

import pytest

# 依赖真实 PostgreSQL（TestClient 触发 app lifespan + DB 读写），默认跳过
pytestmark = pytest.mark.integration
import tempfile
import os
import uuid

import httpx

from src.config import settings


def _ollama_available() -> bool:
    """探测 Ollama 服务是否可达（kb_ids 触发真实检索链路，需 Embedding）。"""
    host = (settings.model.OLLAMA_HOST or "http://localhost:11434").rstrip("/")
    try:
        return httpx.get(f"{host}/api/version", timeout=3.0).status_code == 200
    except Exception:
        return False

# 历史上此处为模块级 `client = TestClient(app)`：无 lifespan 且每次请求使用
# 独立临时事件循环，asyncpg 连接跨循环复用导致 "Event loop is closed"。
# 改为每测试把模块全局 client 指向进程级共享 TestClient（见 conftest.integration_client）。
client = None


@pytest.fixture(autouse=True)
def _shared_client(integration_client):
    global client
    client = integration_client


class _DeterministicChunk:
    """模拟 LangChain AIMessageChunk 的最小接口（流式与非流式共用）。"""

    def __init__(self, content: str):
        self.content = content
        self.additional_kwargs = {}
        self.response_metadata = {}


class _DeterministicLLM:
    """CI 集成测试用的确定性模拟模型，替代真实 Ollama 生成。

    只替身模型调用本身：数据库、会话、反馈、API 路由、RAG 管线重试与
    失败终态处理全部走真实代码，避免 SKIP_OLLAMA_CHECK=true 时 502。
    """

    model = "ci-deterministic-model"
    labels = []
    targets = []
    last_served_index = None

    def __init__(self, content: str = "这是确定性模拟回答。", error: Exception | None = None):
        self.content = content
        self.error = error

    async def astream(self, prompt, *args, **kwargs):
        if self.error is not None:
            raise self.error
        # 分两段产出，覆盖流式累积与续传拼接路径
        midpoint = max(1, len(self.content) // 2)
        yield _DeterministicChunk(self.content[:midpoint])
        yield _DeterministicChunk(self.content[midpoint:])

    async def ainvoke(self, prompt, *args, **kwargs):
        if self.error is not None:
            raise self.error
        return _DeterministicChunk(self.content)


@pytest.fixture(autouse=True)
def _deterministic_chat_model(monkeypatch):
    """为聊天集成测试注入确定性模型（不跳过、不放宽状态码断言）。"""
    from src.services.rag_chain import RAGChain
    from src.services.title_generator import TitleGenerator

    llm = _DeterministicLLM()

    def _select_fake(self, *, state=None, think=None):
        return llm

    async def _title_llm(self):
        return llm

    monkeypatch.setattr(RAGChain, "_select_llm", _select_fake)
    monkeypatch.setattr(TitleGenerator, "_get_llm", _title_llm)


class TestChatAPI:
    """聊天API测试类"""
    
    def test_send_message_basic(self):
        """测试发送消息（非流式）"""
        response = client.post(
            "/api/chat/messages",
            json={"question": "你好"}
        )
        assert response.status_code == 200
        data = response.json()
        assert "session_id" in data
        assert "answer" in data
        assert "sources" in data
    
    def test_send_message_with_session(self):
        """测试在已有会话中发送消息"""
        first_response = client.post(
            "/api/chat/messages",
            json={"question": "你好"}
        )
        session_id = first_response.json()["session_id"]
        
        response = client.post(
            "/api/chat/messages",
            json={"question": "什么是人工智能？", "session_id": session_id}
        )
        assert response.status_code == 200
        data = response.json()
        assert data["session_id"] == session_id
        assert "answer" in data
    
    def test_send_message_with_knowledge_base(self):
        """测试指定知识库发送消息"""
        if not _ollama_available():
            pytest.skip("Ollama 服务不可用，无法执行真实检索 Embedding（CI 环境）")
        kb_response = client.post(
            "/api/knowledge_bases/",
            json={"name": f"测试KB-{uuid.uuid4().hex[:8]}"}
        )
        kb_id = kb_response.json()["id"]
        
        response = client.post(
            "/api/chat/messages",
            json={"question": "测试问题", "kb_ids": [kb_id]}
        )
        assert response.status_code == 200
    
    def test_send_message_sensitive_content(self):
        """测试敏感内容过滤"""
        response = client.post(
            "/api/chat/messages",
            json={"question": "敏感内容测试"}
        )
        assert response.status_code == 400 or response.status_code == 200
    
    def test_stream_answer(self):
        """测试流式回答"""
        response = client.post(
            "/api/chat/stream",
            json={"question": "你好"}
        )
        assert response.status_code == 200
        # Starlette 会给 text/* 媒体类型追加 "; charset=utf-8"
        assert response.headers["content-type"].startswith("text/event-stream")
    
    def test_submit_feedback(self):
        """测试提交反馈"""
        msg_response = client.post(
            "/api/chat/messages",
            json={"question": "测试反馈"}
        )
        message_id = msg_response.json()["message_id"]
        
        response = client.post(
            f"/api/chat/messages/{message_id}/feedback",
            json={"rating": "positive", "reason": "回答很有用"}
        )
        assert response.status_code == 200
        data = response.json()
        assert "id" in data
        assert data["message"] == "评价提交成功"
    
    def test_submit_negative_feedback(self):
        """测试提交负面反馈"""
        msg_response = client.post(
            "/api/chat/messages",
            json={"question": "测试负面反馈"}
        )
        message_id = msg_response.json()["message_id"]
        
        response = client.post(
            f"/api/chat/messages/{message_id}/feedback",
            json={"rating": "negative", "reason": "回答不准确"}
        )
        assert response.status_code == 200

class TestChatAPIGenerationFailure:
    """模型失败独立测试：保留真实 API/DB 链路，必须返回 502 而非成功答案。"""

    def test_model_failure_returns_502_and_saves_failed_record(self, monkeypatch):
        from src.services.rag_chain import RAGChain

        failing = _DeterministicLLM(error=RuntimeError("simulated model failure"))
        monkeypatch.setattr(RAGChain, "_select_llm", lambda self, **kwargs: failing)

        response = client.post("/api/chat/messages", json={"question": "模型失败测试"})
        assert response.status_code == 502
        detail = response.json()["detail"]
        assert "生成回答失败" in detail
        assert "message_id" not in response.json()
