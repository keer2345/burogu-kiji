"""站点配置的读写。

存储形态：`value` 一律是 **JSON 文本**（`json.dumps`），读取时 `json.loads`。
库里既有数据（`site_title` 等）本来就是 `"Kirameku"` 这种带引号的形态，
所以这是「保持既有约定」而不是新增约束。

为什么三个写入路径必须共用 `_encode`：原先 create/update 存裸字符串、
batch 存 JSON，同一个 key 会因写入路径不同而读回 str / int 两种类型，
公共站点那边拿到什么类型全看当初是谁写的 —— 这种漂移最难排查。
"""

import json
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.models import SiteConfig
from app.schemas import SiteConfigCreate, SiteConfigUpdate
from app.schemas.site_config import MAX_KEY_LEN


def _encode(value: Any) -> str:
    """把任意值编码成 JSON 文本。"""
    return json.dumps(value, ensure_ascii=False)


def _decode(raw: str) -> Any:
    """解码；兼容早期直接存的裸字符串（不是合法 JSON 时原样返回）。"""
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return raw


def _conflict(key: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT, detail=f"配置「{key}」已存在"
    )


def _not_found(key: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND, detail=f"配置「{key}」不存在"
    )


def _clean_key(key: str) -> str:
    key = key.strip()
    if not key:
        raise HTTPException(status_code=400, detail="配置键名不能为空")
    if len(key) > MAX_KEY_LEN:
        # 交给 schema 之前再兜一层：批量接口是裸 dict，不过 Pydantic
        raise HTTPException(
            status_code=400, detail=f"配置键名不能超过 {MAX_KEY_LEN} 个字符"
        )
    return key


def _get_row(session: Session, key: str) -> SiteConfig | None:
    return session.exec(select(SiteConfig).where(SiteConfig.key == key)).first()


def _serialize(row: SiteConfig) -> dict[str, Any]:
    """出参统一形状：value 必须是**解码后**的值。

    直接返回 ORM 行的话，`SiteConfigOut.value` 拿到的会是库里那串 JSON 文本
    （`"Kirameku"` 带引号），新建/更新接口的响应就会和列表接口不一致。
    """
    return {
        "id": row.id,
        "key": row.key,
        "value": _decode(row.value),
        "description": row.description or "",
        "updated_at": row.updated_at,
    }


def get_all_config(session: Session) -> dict[str, Any]:
    """全部配置的 key → 值字典（公开接口用，值已解码成真实类型）。"""
    rows = session.exec(select(SiteConfig)).all()
    return {row.key: _decode(row.value) for row in rows}


def get_all_config_list(session: Session) -> list[dict[str, Any]]:
    """后台列表：含 id / description / updated_at，value 解码后返回。

    返回解码值而不是库里那串 JSON 文本：否则管理页的「配置值」列会显示
    带引号的 `"Kirameku"`，编辑时又会被原样存回去，一次编辑多一层引号。
    """
    rows = session.exec(select(SiteConfig).order_by(SiteConfig.id)).all()
    return [_serialize(row) for row in rows]


def get_config(session: Session, key: str) -> Any:
    """按 key 取单个值（公开接口用，返回标量而不是对象）。"""
    row = _get_row(session, _clean_key(key))
    if row is None:
        raise _not_found(key)
    return _decode(row.value)


def create_config(session: Session, data: SiteConfigCreate) -> dict[str, Any]:
    key = _clean_key(data.key)
    if _get_row(session, key) is not None:
        raise _conflict(key)

    row = SiteConfig(
        key=key, value=_encode(data.value), description=data.description or ""
    )
    session.add(row)
    try:
        session.commit()
    except IntegrityError:
        # 两个请求同时通过上面的存在性检查时，唯一索引会在 commit 处报错；
        # 不接住的话前端看到的是 500，而它其实该是 409
        session.rollback()
        raise _conflict(key) from None
    session.refresh(row)
    return _serialize(row)


def update_config(session: Session, key: str, data: SiteConfigUpdate) -> dict[str, Any]:
    """更新单个配置。key 不存在时 404 —— 不再静默建项。

    原实现在 PUT 到不存在的 key 时会顺手 create，等于让「更新」和「新建」
    两个语义混在一个端点里：打错一个字母就把配置项建出来了，页面上还看不出来。
    """
    key = _clean_key(key)
    row = _get_row(session, key)
    if row is None:
        raise _not_found(key)

    # 只写请求体里真正出现的字段：SiteConfigUpdate.value 默认是 ""，
    # 若无条件赋值，只想改说明的调用会把值清空（和 description 原实现
    # 相反的同一个坑，只是方向不同）。
    if "value" in data.model_fields_set:
        row.value = _encode(data.value)
    if "description" in data.model_fields_set:
        row.description = data.description or ""
    session.add(row)
    session.commit()
    session.refresh(row)
    return _serialize(row)


def batch_update_config(session: Session, configs: dict[str, Any]) -> dict[str, Any]:
    """批量写配置（存在即更新、不存在则新建），返回写入后的全量字典。

    批量场景保留 upsert 语义：调用方一次提交多组配置，不要求先逐个建。
    """
    if not configs:
        return get_all_config(session)

    for raw_key, value in configs.items():
        key = _clean_key(raw_key)
        row = _get_row(session, key)
        if row is None:
            session.add(SiteConfig(key=key, value=_encode(value)))
        else:
            row.value = _encode(value)
            session.add(row)
    session.commit()
    return get_all_config(session)


def delete_config(session: Session, key: str) -> None:
    key = _clean_key(key)
    row = _get_row(session, key)
    if row is None:
        raise _not_found(key)
    session.delete(row)
    session.commit()
