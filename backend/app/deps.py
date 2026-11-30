"""公共依赖 — 统一从这里导入 SessionDep / get_session / get_current_user"""

from typing import Annotated

from fastapi import Depends
from sqlmodel import Session

from app.database import get_session

# 数据库会话依赖。
# 用 Annotated 而不是 `session: Session = Depends(get_session)`：
# 1. 依赖声明在类型注解里而非参数默认值，不会触发 ruff B008
#    （"Do not perform function call in argument defaults"）；
# 2. 是 FastAPI 0.95+ 官方推荐写法，可复用，类型检查器也能正确识别。
# 用 PEP 695 的 `type` 语句声明别名（Python 3.12+）：IDE 能识别为类型别名，
# 不会误报 "Variable not allowed in type expression"，也满足 ruff UP040。
type SessionDep = Annotated[Session, Depends(get_session)]

__all__ = ["SessionDep", "get_session"]
