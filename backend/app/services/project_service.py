"""项目展示的增删改查。

两处和历史结构有关，写在这里免得每次都要重新推：

1. **`tech_stack` 在库里是 TEXT，存 JSON 字符串**。旧站的 `project` 表就是
   这么设计的，改成 JSONB 要迁移数据，而这个字段只在展示时读 —— 不值得。
   读写转换集中在本文件（`_decode_stack` / `_dump_stack`），别在别处把它
   当 list 用；
2. **slug 是公开地址的一部分**（`GET /api/projects/{slug}`），因此必须唯一
   且可预测：显式给出的 slug 走 `naming.clean_slug` 规范化 + 判重，冲突返回
   409，**不悄悄加 `-2` 后缀** —— 用户明确要这个地址，改了等于没保存成功。
   只靠数据库唯一索引兜底是不够的：那会抛 IntegrityError，前端只看到 500。
"""

import json
import logging
from datetime import datetime

from fastapi import HTTPException, status
from sqlmodel import Session, select

from app.models import Project
from app.schemas import ProjectCreate, ProjectUpdate
from app.services.naming import clean_name, clean_slug, ensure_unique

logger = logging.getLogger(__name__)

# 与 Project.name / Project.slug 的 max_length 对齐（naming 的默认上限是 50）
_NAME_MAX = 100
_SLUG_MAX = 100


def _not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="项目不存在")


def _get_or_404(session: Session, project_id: int) -> Project:
    project = session.get(Project, project_id)
    if project is None:
        raise _not_found()
    return project


def _decode_stack(raw: str | None) -> list[str]:
    """JSON 字符串 → 列表。**展示路径不该因为脏数据 500**。

    手工改库、早期版本写到一半都可能在 TEXT 列里留下非法 JSON；这种情况下
    退回空数组并把原值打进日志 —— 少显示几个标签，也好过整个项目页报错。
    """
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except ValueError:
        logger.warning("项目技术栈不是合法 JSON，已按空数组返回：%r", raw[:200])
        return []
    if not isinstance(value, list):
        logger.warning("项目技术栈不是数组，已按空数组返回：%r", raw[:200])
        return []
    return [str(item) for item in value]


def _dump_stack(items: list[str]) -> str:
    # ensure_ascii=False：库里存可读的中文（"微信小程序"），排障时直接能看懂
    return json.dumps(items, ensure_ascii=False)


def _to_dict(project: Project) -> dict:
    return {
        "id": project.id,
        "name": project.name,
        "slug": project.slug,
        "description": project.description,
        "long_description": project.long_description,
        "cover_image": project.cover_image,
        "tech_stack": _decode_stack(project.tech_stack),
        "link_github": project.link_github,
        "link_gitee": project.link_gitee,
        "link_live": project.link_live,
        "link_docs": project.link_docs,
        "status": project.status,
        "status_label": project.status_label,
        "is_featured": project.is_featured,
        "sort": project.sort,
        "created_at": project.created_at,
        "updated_at": project.updated_at,
    }


def get_projects(session: Session) -> list[dict]:
    """按 sort 升序，同序再按 id —— sort 默认全是 0，不加 id 会刷新就换位。"""
    rows = session.exec(select(Project).order_by(Project.sort, Project.id)).all()
    return [_to_dict(project) for project in rows]


def get_project_by_slug(session: Session, slug: str) -> dict:
    project = session.exec(select(Project).where(Project.slug == slug)).first()
    if project is None:
        raise _not_found()
    return _to_dict(project)


def create_project(session: Session, data: ProjectCreate) -> dict:
    name = clean_name(data.name, max_len=_NAME_MAX)
    slug = clean_slug(data.slug, max_len=_SLUG_MAX)
    # 项目的 name 不唯一，只查 slug
    ensure_unique(session, Project, slug=slug)

    payload = data.model_dump()
    payload["name"] = name
    payload["slug"] = slug
    payload["description"] = data.description.strip()
    payload["tech_stack"] = _dump_stack(data.tech_stack)

    project = Project(**payload)
    session.add(project)
    session.commit()
    session.refresh(project)
    return _to_dict(project)


def update_project(session: Session, project_id: int, data: ProjectUpdate) -> dict:
    project = _get_or_404(session, project_id)

    # exclude_none 挡掉显式传 null 的字段：Project 这些列是 NOT NULL，
    # 写 None 会变成 IntegrityError（500）。要清空就传 "" 或 []。
    changes = data.model_dump(exclude_unset=True, exclude_none=True)

    if "name" in changes:
        changes["name"] = clean_name(changes["name"], max_len=_NAME_MAX)
    if "slug" in changes:
        slug = clean_slug(changes["slug"], max_len=_SLUG_MAX)
        ensure_unique(session, Project, slug=slug, exclude_id=project_id)
        changes["slug"] = slug
    if "description" in changes:
        changes["description"] = changes["description"].strip()
    if "tech_stack" in changes:
        changes["tech_stack"] = _dump_stack(changes["tech_stack"])

    for key, value in changes.items():
        setattr(project, key, value)
    project.updated_at = datetime.now()

    session.add(project)
    session.commit()
    session.refresh(project)
    return _to_dict(project)


def delete_project(session: Session, project_id: int) -> None:
    project = _get_or_404(session, project_id)
    session.delete(project)
    session.commit()
