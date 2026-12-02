"""统一的错误响应信封。

成功响应一直是 `{"code": 0, "message": "success", "data": ...}`（各端点的
pydantic 模型），但错误以前走 FastAPI 默认的 `{"detail": ...}` —— 同一套接口
两种形状，前端每个页面都得猜；猜不到就只能弹 axios 自己的英文原文
（"Request failed with status code 429"），后端给的中文原因白写了。

这里把三处错误来源收口到同一个信封：

1. `HTTPException` —— 鉴权 401、参数 400、限流 429、OSS 失败 502/503 都走它；
2. `RequestValidationError` —— FastAPI 的 422，它的 `detail` 是数组而不是字符串；
3. 未捕获异常 —— 默认响应是纯文本 "Internal Server Error"，前端连 JSON 都解析不了。

约定：

- 成功 `code: 0`，失败 `code` 取 HTTP 状态码。前端既有的 `code === 0` 判断不变。
- **HTTP 状态码本身不动**（429 依旧是 429）：代理、监控、浏览器缓存、测试脚本
  都按状态码判断，改状态码才是真破坏兼容。
- `headers` 原样带出 —— 429 的 `Retry-After` 必须保留，否则前端无法提示
  「等几秒再试」，只能让用户瞎点。
- 响应体里的 `message` 一定是能直接展示给用户的句子；机器可读的细节放 `data`
  （例如 422 的逐字段错误），前端不解析也不会出错。
"""

import json
import logging
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)

# 各状态码的兜底文案。只在异常本身没有给出可读 detail 时使用 ——
# 前端 `utils/http/error.ts` 里有一份同义的兜底表，两边都留一份是刻意的：
# 前端拿不到 body 时（网关换掉正文）仍要能提示，后端也不该依赖前端补文案。
DEFAULT_MESSAGES: dict[int, str] = {
    400: "请求参数有误",
    401: "登录状态已失效，请重新登录",
    403: "没有权限执行该操作",
    404: "请求的接口不存在",
    405: "请求方法不被允许",
    409: "数据冲突，请刷新后重试",
    413: "上传内容过大",
    415: "不支持的内容类型",
    422: "提交的数据格式不正确",
    429: "请求过于频繁，请稍后再试",
    500: "服务器出错了，请稍后重试",
    502: "上游服务异常，请稍后重试",
    503: "服务暂时不可用，请稍后重试",
}

# pydantic 的校验错误 msg 是英文（"Field required"），直接甩给用户很难读。
# 只翻译最常见的几类，没收录的 type 退回 pydantic 原文 —— 宁可看到英文，
# 也不要因为漏译把一个具体原因变成含糊的「格式不正确」。
FIELD_TYPE_TEXT: dict[str, str] = {
    "missing": "缺少必填项",
    "extra_forbidden": "不支持的字段",
    "string_type": "应为字符串",
    "string_too_short": "太短",
    "string_too_long": "太长",
    "int_type": "应为整数",
    "int_parsing": "应为整数",
    "float_type": "应为数字",
    "float_parsing": "应为数字",
    "bool_type": "应为布尔值",
    "bool_parsing": "应为布尔值",
    "list_type": "应为列表",
    "dict_type": "应为对象",
    # 容器类（list / str 以外）的长度越界走这两个 type
    "too_short": "条数过少",
    "too_long": "条数过多",
    "literal_error": "取值不在允许范围内",
    "enum": "取值不在允许范围内",
    "json_invalid": "不是合法的 JSON",
    # Query(ge=..., le=...) 越界：ctx 里带 ge/le，能拼出具体边界
    "less_than_equal": "超出允许范围",
    "greater_than_equal": "低于允许范围",
}

# 长度类错误的 ctx 里带着具体阈值，可以拼出「最多 2000 个字符」这种
# 能直接改的提示；没有 ctx 时才退回上面的笼统文案。
_LENGTH_HINTS = {
    "string_too_long": ("max_length", "最多 {n} 个字符"),
    "string_too_short": ("min_length", "至少 {n} 个字符"),
    "too_long": ("max_length", "最多 {n} 项"),
    "too_short": ("min_length", "至少 {n} 项"),
    "less_than_equal": ("le", "不能大于 {n}"),
    "greater_than_equal": ("ge", "不能小于 {n}"),
}


def _field_message(err_type: str, ctx: Any, raw: str) -> str:
    """单条校验错误 → 中文文案。阈值可得时给出具体数字。"""
    hint = _LENGTH_HINTS.get(err_type)
    if hint and isinstance(ctx, dict):
        key, template = hint
        limit = ctx.get(key)
        # ge/le 的边界可能是 float（Query(le=1.5)），别因为类型判断漏掉
        if isinstance(limit, (int, float)) and not isinstance(limit, bool):
            n = int(limit) if float(limit).is_integer() else limit
            return template.format(n=n)
    return FIELD_TYPE_TEXT.get(err_type, raw)


# loc 里这些是「值从哪来」的来源标记，不是字段名，展示时要剥掉
_LOC_PREFIXES = {"body", "query", "path", "header", "cookie"}


def error_body(
    code: int,
    message: str | None = None,
    data: Any = None,
) -> dict[str, Any]:
    """拼一个错误信封。`message` 为空时按状态码取默认文案。"""
    return {
        "code": code,
        "message": message or default_message(code),
        "data": data,
    }


def error_response(
    status_code: int,
    message: str | None = None,
    *,
    data: Any = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """错误响应的唯一出口：HTTP 状态码与响应体分开传，避免只改了一半。"""
    return JSONResponse(
        status_code=status_code,
        content=error_body(status_code, message, data),
        headers=headers,
    )


def default_message(status_code: int) -> str:
    """状态码 → 中文兜底文案。未收录的状态码退成「请求失败（N）」。

    刻意不用 `HTTPStatus(code).phrase`：那是英文（418 会得到 "I'm a Teapot"），
    漏到中文界面上比一句笼统的中文更糟。
    """
    return DEFAULT_MESSAGES.get(status_code) or f"请求失败（{status_code}）"


def _is_http_phrase(status_code: int, text: str) -> bool:
    """`raise HTTPException(401)` 不带 detail 时，detail 是 "Unauthorized"。

    这种标准短语是框架填的、不是人写的，直接展示等于把英文漏给用户，
    所以要认出来当「没写 detail」处理。
    """
    try:
        return text.strip().lower() == HTTPStatus(status_code).phrase.lower()
    except ValueError:
        return False


def _detail_text(status_code: int, detail: Any) -> str | None:
    """把 `HTTPException.detail` 归一成可展示的一句话；归一不了返回 None。"""
    if isinstance(detail, str):
        text = detail.strip()
        if text and not _is_http_phrase(status_code, text):
            return text
        return None
    if isinstance(detail, dict):
        # 少数地方会传结构化 detail，优先取其中的 message
        message = detail.get("message")
        if isinstance(message, str) and message.strip():
            return message.strip()
        return json.dumps(detail, ensure_ascii=False)
    if detail is None:
        return None
    return json.dumps(detail, ensure_ascii=False)


def _validation_items(exc: RequestValidationError) -> list[dict[str, Any]]:
    """把 pydantic 的错误数组整理成 `[{field, message, type}]`。"""
    items: list[dict[str, Any]] = []
    for err in exc.errors():
        loc = [str(part) for part in err.get("loc", ())]
        field = ".".join(part for part in loc if part not in _LOC_PREFIXES) or "请求体"
        err_type = str(err.get("type", ""))
        raw = str(err.get("msg", "")).strip() or "格式不正确"
        items.append(
            {
                "field": field,
                "message": _field_message(err_type, err.get("ctx"), raw),
                "type": err_type,
            }
        )
    return items


async def http_exception_handler(
    request: Request, exc: StarletteHTTPException
) -> JSONResponse:
    """接管所有 `HTTPException`（含 Starlette 的 404/405）。"""
    return error_response(
        exc.status_code,
        _detail_text(exc.status_code, exc.detail),
        headers=getattr(exc, "headers", None),
    )


async def validation_exception_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    """422：`message` 拼成人话，`data` 带上逐字段明细供排查。"""
    items = _validation_items(exc)
    if items:
        shown = "；".join(f"{item['field']} {item['message']}" for item in items[:3])
        extra = f" 等 {len(items)} 处" if len(items) > 3 else ""
        message = f"{DEFAULT_MESSAGES[422]}：{shown}{extra}"
    else:
        message = DEFAULT_MESSAGES[422]
    return error_response(422, message, data={"errors": items})


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """兜底 500：日志留完整堆栈，响应体只给一句话，不泄漏内部细节。"""
    logger.exception("未处理的异常：%s %s", request.method, request.url.path)
    return error_response(500)


def install_error_handlers(app: FastAPI) -> None:
    """在 `main.py` 里注册一次即可。"""
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    # Exception 这一条必须最后注册：Starlette 用它替换默认的纯文本 500
    app.add_exception_handler(Exception, unhandled_exception_handler)


__all__ = [
    "DEFAULT_MESSAGES",
    "default_message",
    "error_body",
    "error_response",
    "install_error_handlers",
]
