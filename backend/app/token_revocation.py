"""令牌吊销名单 —— 让无状态 JWT 也能做到「退出即失效」。

JWT 的前提是自证有效：签名对、没过期，服务端就认。副作用是**令牌签出去就
收不回来** —— 登出、刷新轮换之后，旧令牌在自身 exp 之前照样能调通接口。

主流做法有两种：
1. 白名单（会话状态存 Redis，每次请求查一次，可控性最好但要引入外部依赖）；
2. 黑名单（只记被吊销的 jti，未命中就走无状态快路径）。

这里选 2，并且**用文件持久化**而不是上 Redis：本项目是单机 + 单库的规模，
吊销名单通常只有几条到几百条。选文件而不是纯内存内存字典，是因为后者
进程一重启，所有登出过的令牌立刻「复活」，那等于没做吊销。

代价：鉴权时多一次 stat + 一次 dict 查找（相对后面必做的数据库查询可忽略），
写入时多一次读-改-写（只发生在登出/轮换这类低频操作）。

并发与多进程：
- 进程内用 threading.Lock 串行化读-改-写；
- 跨进程用 fcntl.flock 锁住同目录的 .lock 文件（POSIX；Windows 上退化为
  仅进程内锁，单进程 uvicorn 部署下够用）；
- 写入走「临时文件 + os.replace」，读到的永远是完整 JSON，
  进程被 kill 也不会留下半截文件；
- 读取侧按 mtime 缓存失效：另一个 worker 刚写进去的记录，本进程下一次
  请求就能看到，不需要重启。
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
from collections.abc import Iterable
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

try:  # POSIX 才有；Windows 上退化为仅进程内串行
    import fcntl
except ImportError:  # pragma: no cover - 只用来看家护院
    fcntl = None  # type: ignore[assignment]

from app.config import TOKEN_REVOCATION_FILE

logger = logging.getLogger(__name__)

# 文件格式版本。将来改结构（例如改存「用户维度的 cutoff」）时，
# 加载阶段据此决定是迁移还是丢弃重建。
SCHEMA_VERSION = 1

# 令牌过期后再多留一天才清理。正常情况下一过期就该删，多留一点是为了
# 避开「本轮请求刚好跨过 exp 边界」这类噪声，体积代价可以忽略。
_PRUNE_GRACE_SECONDS = 24 * 60 * 60

# (jti, 过期时间, 主体, 原因)
RevocationEntry = tuple[str, "float | datetime | None", str, str]


class FileRevocationStore:
    """把被吊销的 jti 落到一个 JSON 文件里。

    文件结构：
        {
          "version": 1,
          "revoked": {
            "<jti>": {"sub": "admin", "exp": 1790000000, "reason": "logout",
                       "revoked_at": 1789900000}
          }
        }
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock_path = path.with_name(path.name + ".lock")
        self._lock = threading.Lock()
        self._entries: dict[str, dict[str, Any]] = {}
        self._mtime_ns: int | None = None

    # ------------------------------------------------------------------ 读

    @property
    def path(self) -> Path:
        return self._path

    def is_revoked(self, jti: str | None) -> bool:
        """jti 是否已被吊销。空 jti 视为「无从判断」，返回 False。"""
        if not jti:
            return False
        self._refresh_if_changed()
        return jti in self._entries

    def count(self) -> int:
        """当前名单条数（含尚未到期的记录），用于启动日志与排查。"""
        self._refresh_if_changed()
        return len(self._entries)

    # ------------------------------------------------------------------ 写

    def revoke(
        self,
        jti: str,
        expires_at: float | datetime | None,
        *,
        subject: str = "",
        reason: str = "logout",
    ) -> None:
        self.revoke_many([(jti, expires_at, subject, reason)])

    def revoke_many(self, entries: Iterable[RevocationEntry]) -> int:
        """批量吊销，返回**新增**的条数（已在名单中的不算）。

        一次登出通常要同时作废 access 与 refresh 两枚令牌，合并成一次
        读-改-写，避免两次全量重写文件、也避免中途失败造成只吊销一半。
        返回值只计新增，所以重复登出会得到 0 —— 调用方据此判断是否真的
        吊销掉了什么。
        """
        prepared = [
            (jti, self._to_epoch(exp), subject, reason)
            for jti, exp, subject, reason in entries
            if jti
        ]
        if not prepared:
            return 0

        now = time.time()
        with self._lock, self._file_lock():
            data = self._read_file()
            revoked: dict[str, Any] = data["revoked"]
            added = 0
            for jti, exp, subject, reason in prepared:
                if jti not in revoked:
                    added += 1
                revoked[jti] = {
                    "sub": subject,
                    "exp": exp,
                    "reason": reason,
                    "revoked_at": int(now),
                }
            before = len(revoked)
            self._prune(revoked, now)
            # 没有新增、也没清掉过期记录时不必重写文件
            if added or len(revoked) != before:
                self._write_file(data)
            # 用本次结果更新缓存；文件没变时 mtime 也不变，缓存直接复用
            self._entries = revoked
            self._mtime_ns = self._stat_mtime()
        return added

    def purge(self) -> int:
        """手动清理已过期条目，返回删除条数。启动时调用一次。"""
        with self._lock, self._file_lock():
            data = self._read_file()
            revoked: dict[str, Any] = data["revoked"]
            before = len(revoked)
            self._prune(revoked, time.time())
            removed = before - len(revoked)
            if removed:
                self._write_file(data)
                logger.info("令牌吊销名单清理了 %d 条已过期记录", removed)
            self._entries = revoked
            self._mtime_ns = self._stat_mtime()
        return removed

    # -------------------------------------------------------------- 内部实现

    @staticmethod
    def _to_epoch(expires_at: float | datetime | None) -> float | None:
        """把 exp 统一成 epoch 秒。拿不到 exp 时返回 None（永不过期）。"""
        if expires_at is None:
            return None
        if isinstance(expires_at, datetime):
            moment = expires_at
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=UTC)
            return moment.timestamp()
        return float(expires_at)

    @staticmethod
    def _prune(revoked: dict[str, Any], now: float) -> None:
        """删掉早已过期的吊销记录 —— 令牌本身都失效了，记着没有意义。"""
        expired = [
            jti
            for jti, entry in revoked.items()
            if isinstance(entry.get("exp"), (int, float))
            and entry["exp"] + _PRUNE_GRACE_SECONDS < now
        ]
        for jti in expired:
            del revoked[jti]

    def _stat_mtime(self) -> int | None:
        try:
            return self._path.stat().st_mtime_ns
        except FileNotFoundError:
            return None

    def _refresh_if_changed(self) -> None:
        """按 mtime 判断是否需要重新读盘（别的 worker 可能刚写过）。"""
        mtime = self._stat_mtime()
        if mtime == self._mtime_ns:
            return
        self._entries = self._read_file()["revoked"]
        self._mtime_ns = mtime

    def _read_file(self) -> dict[str, Any]:
        """读取名单。文件不存在/损坏都返回空名单，绝不让鉴权因此 500。"""
        try:
            raw = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return self._empty()
        except OSError as exc:
            # 权限、磁盘故障等：作为「黑名单」失效是安全的降级方向 ——
            # 但必须留痕，否则吊销会静默失效。
            logger.error(
                "读取令牌吊销名单失败（%s），本次按空名单处理：%s", exc, self._path
            )
            return self._empty()

        if not raw.strip():
            return self._empty()

        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            # 损坏的文件会让每一条记录都被丢掉，等于所有吊销失效。
            # 先改名留证据，再以空名单继续，避免坏了之后每次请求都报错。
            self._quarantine()
            return self._empty()

        if not isinstance(data, dict) or data.get("version") != SCHEMA_VERSION:
            logger.error(
                "令牌吊销名单版本不兼容（期望 %s，实际 %r），已按空名单处理：%s",
                SCHEMA_VERSION,
                data.get("version") if isinstance(data, dict) else type(data).__name__,
                self._path,
            )
            self._quarantine()
            return self._empty()

        revoked = data.get("revoked")
        if not isinstance(revoked, dict):
            return self._empty()
        return {"version": SCHEMA_VERSION, "revoked": revoked}

    @staticmethod
    def _empty() -> dict[str, Any]:
        return {"version": SCHEMA_VERSION, "revoked": {}}

    def _quarantine(self) -> None:
        """把损坏文件改名保留，方便事后排查到底丢了什么。"""
        target = self._path.with_name(f"{self._path.name}.corrupt-{int(time.time())}")
        try:
            os.replace(self._path, target)
            logger.error("令牌吊销名单损坏，已另存为 %s", target)
        except OSError as exc:
            logger.error("令牌吊销名单损坏且无法另存（%s）：%s", exc, self._path)

    def _write_file(self, data: dict[str, Any]) -> None:
        """原子写：临时文件 + fsync + os.replace。"""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        handle, tmp_name = tempfile.mkstemp(
            dir=self._path.parent, prefix=self._path.name + ".", suffix=".tmp"
        )
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as fp:
                json.dump(data, fp, ensure_ascii=False, indent=2, sort_keys=True)
                fp.write("\n")
                fp.flush()
                os.fsync(fp.fileno())
            os.replace(tmp_name, self._path)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise

    @contextmanager
    def _file_lock(self):
        """跨进程互斥锁。锁文件与数据文件放一起，随数据目录一起迁移。"""
        self._lock_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self._lock_path, "a+", encoding="utf-8") as handle:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                if fcntl is not None:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


# 进程内单例：整个应用共用一份缓存，避免每个请求都重新解析 JSON。
revocation_store = FileRevocationStore(TOKEN_REVOCATION_FILE)


def is_token_revoked(jti: str | None) -> bool:
    return revocation_store.is_revoked(jti)


def revoke_tokens(entries: Iterable[RevocationEntry]) -> int:
    return revocation_store.revoke_many(entries)


__all__ = [
    "FileRevocationStore",
    "RevocationEntry",
    "is_token_revoked",
    "revocation_store",
    "revoke_tokens",
]
