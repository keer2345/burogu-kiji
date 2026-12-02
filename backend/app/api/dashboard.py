"""仪表盘数据接口。

只有管理员能看：统计口径包含草稿数、评论数、留言数、访客量与访客趋势，
既是内部运营数据，也间接暴露「站里有多少待审内容」。
"""

from datetime import datetime, time, timedelta

from fastapi import APIRouter
from sqlmodel import col, func, select

from app.deps import CurrentUser, SessionDep
from app.models import Category, Comment, Message, Post, Tag, Visitor

router = APIRouter(prefix="/api/dashboard", tags=["仪表盘"])

# 趋势图天数（含今天）
TREND_DAYS = 30


@router.get(
    "/stats",
    summary="仪表盘统计",
    description="总数、近 30 天文章/访客趋势、分类与浏览器分布。需要管理员令牌。",
    responses={401: {"description": "请先登录"}},
)
def get_dashboard_stats(session: SessionDep, _: CurrentUser):
    now = datetime.now()
    today = now.date()
    # 从 29 天前 00:00 起算 → 覆盖 [today-29, today]，正好 30 天。
    # 旧写法用 now-30d 作起点、再循环 30 次，末位落在「昨天」，
    # 今天的数据永远进不了图。
    start_day = today - timedelta(days=TREND_DAYS - 1)
    start_at = datetime.combine(start_day, time.min)

    # ── 总数统计 ──
    post_count = session.exec(
        select(func.count()).select_from(Post).where(Post.status == "published")
    ).one()
    draft_count = session.exec(
        select(func.count()).select_from(Post).where(Post.status == "draft")
    ).one()
    category_count = session.exec(select(func.count()).select_from(Category)).one()
    tag_count = session.exec(select(func.count()).select_from(Tag)).one()
    comment_count = session.exec(select(func.count()).select_from(Comment)).one()
    message_count = session.exec(select(func.count()).select_from(Message)).one()
    visitor_count = session.exec(select(func.count()).select_from(Visitor)).one()

    # ── 文章发布趋势 ──
    post_rows = session.exec(
        select(
            func.date(Post.published_at).label("date"),
            func.count().label("count"),
        )
        .where(col(Post.published_at) >= start_at)
        .where(Post.status == "published")
        .group_by(func.date(Post.published_at))
        .order_by(func.date(Post.published_at))
    ).all()

    # ── 访客趋势 ──
    visitor_rows = session.exec(
        select(
            func.date(Visitor.created_at).label("date"),
            func.count().label("count"),
        )
        .where(col(Visitor.created_at) >= start_at)
        .group_by(func.date(Visitor.created_at))
        .order_by(func.date(Visitor.created_at))
    ).all()

    # ── 分类分布 ──
    categories = session.exec(
        select(Category.name, Category.post_count).where(Category.post_count > 0)
    ).all()

    # ── 浏览器分布 ──
    browser_rows = session.exec(
        select(
            Visitor.browser,
            func.count().label("count"),
        )
        .group_by(Visitor.browser)
        .order_by(func.count().desc())
    ).all()

    def fill_trend(rows) -> list[dict]:
        """把 SQL 的分组结果补齐成连续的 30 天（缺失日期填 0）。"""
        # func.date() 在 Postgres 返回 date、在 SQLite 返回字符串，
        # 统一 str() 之后再比对
        row_map = {str(row[0]): row[1] for row in rows if row[0] is not None}
        return [
            {
                "date": (start_day + timedelta(days=i)).isoformat(),
                "count": row_map.get((start_day + timedelta(days=i)).isoformat(), 0),
            }
            for i in range(TREND_DAYS)
        ]

    return {
        "counts": {
            "posts": post_count,
            "drafts": draft_count,
            "categories": category_count,
            "tags": tag_count,
            "comments": comment_count,
            "messages": message_count,
            "visitors": visitor_count,
        },
        "post_trend": fill_trend(post_rows),
        "visitor_trend": fill_trend(visitor_rows),
        "category_distribution": [{"name": r[0], "value": r[1]} for r in categories],
        "browser_distribution": [
            {"name": r[0] or "未知", "value": r[1]} for r in browser_rows
        ],
    }
