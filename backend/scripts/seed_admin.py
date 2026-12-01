"""创建 / 重置管理员账号（幂等，可反复执行）。

在 `backend/` 目录下运行：

    # 交互式输入密码（推荐，密码不进 shell 历史）
    uv run python -m scripts.seed_admin

    # 指定用户名与昵称
    uv run python -m scripts.seed_admin --username admin --nickname 站长

    # 从环境变量读密码（适合 CI / 容器启动脚本）
    SEED_ADMIN_PASSWORD='******' uv run python -m scripts.seed_admin

    # 只看会发生什么，不写库
    uv run python -m scripts.seed_admin --dry-run

    # 只把已有账号提升为管理员，不改它的密码
    uv run python -m scripts.seed_admin --keep-password

密码优先级：--password > 环境变量 SEED_ADMIN_PASSWORD > 终端交互输入。
注意 `--password` 会留在 shell 历史 / 进程列表里，只建议在 CI 中使用。
"""

import argparse
import getpass
import os
import sys
from datetime import datetime
from pathlib import Path

# 兼容 `python scripts/seed_admin.py` 直接执行：此时 sys.path[0] 是 scripts/，
# 找不到 app 包，需要把 backend/ 补进去。
_BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from sqlmodel import Session, select  # noqa: E402

from app.database import engine, init_db  # noqa: E402
from app.models import User  # noqa: E402
from app.security import hash_password  # noqa: E402

MIN_PASSWORD_LENGTH = 8
DEFAULT_USERNAME = "admin"
DEFAULT_NICKNAME = "管理员"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.seed_admin",
        description="创建或重置管理员账号（已存在则重置密码并确保 is_admin=True）",
    )
    parser.add_argument("-u", "--username", default=DEFAULT_USERNAME, help="用户名")
    parser.add_argument("-n", "--nickname", default=DEFAULT_NICKNAME, help="昵称")
    parser.add_argument(
        "--password",
        help="密码明文（不推荐：会留在 shell 历史里，优先用环境变量或交互输入）",
    )
    parser.add_argument(
        "--keep-password",
        action="store_true",
        help="账号已存在时只提升为管理员，不重置密码",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="只打印将要执行的操作，不写数据库"
    )
    return parser.parse_args(argv)


def resolve_password(args: argparse.Namespace) -> str:
    if args.password:
        return args.password

    from_env = os.getenv("SEED_ADMIN_PASSWORD")
    if from_env:
        return from_env

    if not sys.stdin.isatty():
        raise SystemExit(
            "未提供密码：请用 --password、设置环境变量 SEED_ADMIN_PASSWORD，"
            "或在终端里交互输入。"
        )

    password = getpass.getpass("请输入管理员密码：")
    confirm = getpass.getpass("请再次输入以确认：")
    if password != confirm:
        raise SystemExit("两次输入的密码不一致，已取消。")
    return password


def validate_password(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise SystemExit(f"密码太短，至少需要 {MIN_PASSWORD_LENGTH} 位。")


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    username = args.username.strip()
    if not username:
        raise SystemExit("用户名不能为空。")

    password = resolve_password(args)
    validate_password(password)

    if args.password:
        print("⚠️  通过 --password 传参，密码可能已留在 shell 历史中。")

    # 确保表结构存在（create_all 幂等，不会动已有表）
    init_db()

    with Session(engine) as session:
        user = session.exec(select(User).where(User.username == username)).first()
        is_new = user is None

        if is_new:
            user = User(
                username=username,
                hashed_password=hash_password(password),
                nickname=args.nickname,
                is_admin=True,
            )
            action = "创建"
        else:
            if not args.keep_password:
                user.hashed_password = hash_password(password)
            if args.nickname:
                user.nickname = args.nickname
            user.is_admin = True
            user.updated_at = datetime.now()
            action = "更新"

        if args.dry_run:
            print(f"[dry-run] 将{action}管理员账号 {username}，未写入数据库。")
            return 0

        session.add(user)
        session.commit()
        session.refresh(user)
        user_id = user.id

    print(f"✅ 已{action}管理员账号：{username}（id={user_id}，is_admin=True）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
