"""相册 / 照片的业务逻辑。

三条约定，都是「不这么做会留下难查的数据问题」：

1. **`photo_count` 是缓存列**：增删照片后按实际行数重算，不做 +1/-1 累加。
   累加在并发或中途异常时会永久漂移，而漂移的计数器没人会去核对；
2. **删相册必须先把照片删干净**：Postgres 的外键会直接拦住「先删父行」
   （变成 500），而 SQLite 默认不校验外键，漏删只会留下永远查不到的孤儿行；
3. **排序值相同的行按 id 兜底**：`sort` 默认全是 0，只按它排序时数据库返回的
   顺序不稳定，刷新一次列表就可能换位。
"""

from datetime import datetime

from fastapi import HTTPException, status
from sqlalchemy import delete
from sqlmodel import Session, func, select

from app.models import Album, Photo
from app.schemas import AlbumCreate, AlbumUpdate, PhotoCreate


def _album_not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="相册不存在")


def _photo_not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="照片不存在")


def _get_album_or_404(
    session: Session, album_id: int, *, for_update: bool = False
) -> Album:
    album = session.get(Album, album_id, with_for_update=for_update)
    if album is None:
        raise _album_not_found()
    return album


def _sync_photo_count(session: Session, album: Album) -> None:
    """把缓存计数刷成真实行数。**必须在 flush 之后调用**。

    flush 之前新增/删除的行还在 session 里没进事务，`count` 查出来是旧值
    （刚加完照片计数仍然是 0，前端要刷新两次才对）。
    """
    album.photo_count = session.exec(
        select(func.count(Photo.id)).where(Photo.album_id == album.id)
    ).one()
    album.updated_at = datetime.now()


def get_albums(session: Session) -> list[Album]:
    return list(session.exec(select(Album).order_by(Album.sort, Album.id)).all())


def get_album_by_id(session: Session, album_id: int) -> Album:
    return _get_album_or_404(session, album_id)


def create_album(session: Session, data: AlbumCreate) -> Album:
    album = Album(**data.model_dump())
    session.add(album)
    session.commit()
    session.refresh(album)
    return album


def update_album(session: Session, album_id: int, data: AlbumUpdate) -> Album:
    album = _get_album_or_404(session, album_id)
    # exclude_unset：只改请求里出现过的字段。exclude_none 再挡一层 ——
    # 显式传 "title": null 会绕过 schema 的 min_length，落到库里是 NOT NULL
    # 违反，变成 500。想清空描述传 "" 即可，语义也清楚。
    changes = data.model_dump(exclude_unset=True, exclude_none=True)
    for key, value in changes.items():
        setattr(album, key, value)
    if changes:
        album.updated_at = datetime.now()
    session.add(album)
    session.commit()
    session.refresh(album)
    return album


def delete_album(session: Session, album_id: int) -> None:
    album = _get_album_or_404(session, album_id)
    # 先删子行再删父行：外键约束下顺序反了会 IntegrityError。
    # 一条 DELETE 语句比逐行 delete 少 N 次往返，也不必先把照片加载进内存。
    session.execute(delete(Photo).where(Photo.album_id == album.id))
    session.delete(album)
    session.commit()


def get_photos(session: Session, album_id: int) -> list[Photo]:
    # 相册不存在时返回 404 而不是空数组：空数组和「相册里真的没照片」
    # 长得一模一样，前端无法区分是删掉了还是加载失败。
    _get_album_or_404(session, album_id)
    return list(
        session.exec(
            select(Photo)
            .where(Photo.album_id == album_id)
            .order_by(Photo.sort, Photo.id)
        ).all()
    )


def add_photo(session: Session, data: PhotoCreate) -> Photo:
    # 先确认相册存在：否则 Postgres 抛外键冲突（500），
    # SQLite 则默默写进一条永远读不到的孤儿照片。
    #
    # for_update 锁住相册行：两个并发请求各自 INSERT 后再 count，都只看到
    # 「自己这一条 + 已提交的旧行」，会双双写回 1，实际却有 2 条。锁一下
    # 就让同一相册的增删串行执行，计数不会来回跳（SQLite 忽略该子句）。
    album = _get_album_or_404(session, data.album_id, for_update=True)
    photo = Photo(**data.model_dump())
    session.add(photo)
    session.flush()  # 拿到自增 id，并让计数查询看到这条新行
    _sync_photo_count(session, album)
    session.commit()
    session.refresh(photo)
    return photo


def delete_photo(session: Session, photo_id: int) -> None:
    photo = session.get(Photo, photo_id)
    if photo is None:
        raise _photo_not_found()
    # 先锁相册行再删（理由见 add_photo）；这里不用 _get_album_or_404：
    # 万一相册行已被删掉（SQLite 不校验外键时的孤儿照片），
    # 报「相册不存在」会让人以为删错了对象，直接删掉照片才是对的。
    album = session.get(Album, photo.album_id, with_for_update=True)
    session.delete(photo)
    session.flush()
    if album is not None:
        _sync_photo_count(session, album)
    session.commit()
