"""访客记录接口。

权限划分：

- **公开**（博客前台调用）：`POST /record` 记一次访问、`GET /location`
  取当前访客归属地。这两个接口本身就是给匿名访客用的。
- **管理端**（必须带管理员令牌）：列表、总数、删除、清空。
  这些接口会返回 IP 与精确到区县的位置 —— 不加鉴权等于把全站访客的
  个人信息和「一键清库」的能力公开在互联网上。

响应沿用 `{code, data}` / `{code, count}`：管理端 `src/api/visitor.ts`
已按这个形状解析，改成裸数组会让现有页面全白。
"""

from fastapi import APIRouter, BackgroundTasks, Query, Request, status

from app.deps import CurrentUser, SessionDep
from app.rate_limit import get_client_ip, rate_limit
from app.services import visitor_service

router = APIRouter(prefix="/api/visitors", tags=["访客记录"])


@router.get(
    "",
    summary="最近访客（管理端）",
    description="含 IP 与归属地，仅管理员可见。",
    responses={401: {"description": "请先登录"}},
)
def list_recent_visitors(
    session: SessionDep,
    _: CurrentUser,
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
):
    visitors = visitor_service.get_recent_visitors(session, page, size)
    return {"code": 0, "data": visitors}


@router.get(
    "/count",
    summary="访客总数（管理端）",
    responses={401: {"description": "请先登录"}},
)
def visitor_count(session: SessionDep, _: CurrentUser):
    return {"code": 0, "count": visitor_service.get_visitor_count(session)}


@router.get(
    "/location",
    summary="当前访客归属地（公开）",
    description="按调用方 IP 查询；内网地址返回空对象。不会落库。",
)
def get_visitor_location(request: Request):
    # 只认 TCP 对端地址；只有部署在可信反代后面且显式打开
    # RATE_LIMIT_TRUST_PROXY 时才读 X-Forwarded-For（该头可伪造）。
    geo = visitor_service.lookup_geo(get_client_ip(request))
    return {"code": 0, "data": geo}


@router.post(
    "/record",
    status_code=status.HTTP_201_CREATED,
    summary="记录一次访问（公开）",
    description=(
        "先落库立即返回，IP 归属地由后台任务补全 —— "
        "第三方查询接口最长要 8 秒，不能挂在首屏请求上。"
    ),
)
# 每次调用都算数（成功即清零等于没限流），所以 reset_on_success=False。
# 前台每加载一页调一次，60 次/分钟对正常访客足够宽松，
# 但挡住了「脚本刷库」这条把磁盘和第三方 API 配额一起打爆的路径。
@rate_limit(per_ip=60, ip_window=60, reset_on_success=False)
def record_visitor(
    request: Request,
    session: SessionDep,
    background: BackgroundTasks,
):
    ip = get_client_ip(request)
    path = request.headers.get("x-path", "")
    user_agent = request.headers.get("user-agent", "")

    visitor = visitor_service.record_visit(session, ip, path, user_agent)
    if visitor.id is not None:
        background.add_task(visitor_service.enrich_visitor, visitor.id)
    return {"code": 0, "message": "ok"}


@router.delete(
    "/{visitor_id}",
    summary="删除单条访客记录（管理端）",
    responses={401: {"description": "请先登录"}, 404: {"description": "记录不存在"}},
)
def delete_visitor(visitor_id: int, session: SessionDep, _: CurrentUser):
    visitor_service.delete_visitor(session, visitor_id)
    return {"code": 0, "message": "ok"}


@router.delete(
    "",
    summary="清空访客记录（管理端）",
    responses={401: {"description": "请先登录"}},
)
def clear_visitors(session: SessionDep, _: CurrentUser):
    visitor_service.clear_visitors(session)
    return {"code": 0, "message": "ok"}
