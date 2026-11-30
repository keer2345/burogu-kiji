"""公共依赖 — 统一从这里导入 get_session / get_current_user"""

# todo

from app.database import get_session

__all__ = ["get_session"]
