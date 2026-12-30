from .document import router as document_router
from .document import ws_router as document_ws_router
from .chat import router as chat_router
from .session import router as session_router
from .category import router as category_router
from .tag import router as tag_router
from .feedback import router as feedback_router
from .learning import router as learning_router
from .experiment import router as experiment_router
from .knowledge_base import router as knowledge_base_router
from .wiki import router as wiki_router
from .config import router as config_router
from .notification import router as notification_router
from .badcase import router as badcase_router
from .evaluation import router as evaluation_router
from .auth import router as auth_router
from .trace import router as trace_router
from .audit import router as audit_router
from .admin_models import router as admin_models_router
from .model_catalog import router as model_catalog_router
from .project_assistant import router as project_assistant_router
from .personal_notes import router as personal_notes_router
from .personal_memory import router as personal_memory_router
from .personal_memory_confirm import router as personal_memory_confirm_router
from .personal_attachments import router as personal_attachments_router
from .personal_writings import router as personal_writings_router

__all__ = [
    "document_router",
    "document_ws_router",
    "chat_router",
    "session_router",
    "category_router",
    "tag_router",
    "feedback_router",
    "learning_router",
    "experiment_router",
    "knowledge_base_router",
    "wiki_router",
    "config_router",
    "notification_router",
    "badcase_router",
    "evaluation_router",
    "auth_router",
    "trace_router",
    "audit_router",
    "admin_models_router",
    "model_catalog_router",
    "project_assistant_router",
    "personal_notes_router",
    "personal_memory_router",
    "personal_memory_confirm_router",
    "personal_attachments_router",
    "personal_writings_router",
]