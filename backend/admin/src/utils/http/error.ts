import type { AxiosError } from "axios";

/**
 * 从失败响应里取出「能给人看」的那句话。
 *
 * 后端自 2026-12 起统一了一套信封（`backend/app/errors.py`），成功与失败同形：
 *
 * - 成功：`{ code: 0, message: "success", data: ... }`
 * - 失败：`{ code: <HTTP 状态码>, message: "<中文原因>", data: null | {...} }`
 *   其中 422 的 `data.errors` 是逐字段明细，`message` 已经是拼好的人话。
 *
 * 仍然兼容旧形状（`{ "detail": "..." }` / HTTP 状态码兜底 / 网络层错误），
 * 因为浏览器里可能还挂着旧 bundle，而部署先后顺序不受我们控制。
 * 不解析这些，页面上弹出来的就是 axios 自己的英文文案
 * （"Request failed with status code 429"）—— 用户既不知道发生了什么，
 * 也不知道该等一会儿还是该改输入。
 */

/** 常见状态码的兜底文案。只在响应体里没有任何可读信息时使用。 */
const STATUS_TEXT: Record<number, string> = {
  400: "请求参数有误",
  401: "登录状态已失效，请重新登录",
  403: "没有权限执行该操作",
  404: "请求的接口不存在",
  422: "提交的数据格式不正确",
  429: "请求过于频繁，请稍后再试"
};

function pickText(value: unknown): string | undefined {
  if (typeof value !== "string") return undefined;
  const text = value.trim();
  return text ? text : undefined;
}

/** FastAPI 422：把 `loc` 里的字段名和 `msg` 拼起来，比只给 msg 有用。 */
function pickValidationText(detail: unknown[]): string | undefined {
  const parts: string[] = [];
  for (const item of detail) {
    if (!item || typeof item !== "object") continue;
    const { loc, msg } = item as { loc?: unknown; msg?: unknown };
    const text = pickText(msg);
    if (!text) continue;
    // loc 形如 ["body", "rememberDays"]，去掉来源前缀只留字段路径
    const field = Array.isArray(loc)
      ? loc.filter(p => p !== "body" && p !== "query" && p !== "path").join(".")
      : "";
    parts.push(field ? `${field}: ${text}` : text);
    if (parts.length === 2) break; // 多了塞不进提示条，两项足够定位问题
  }
  return parts.length ? parts.join("；") : undefined;
}

/**
 * 解析后端错误文案；拿不到可读文案时返回空串（由调用方决定兜底话术）。
 *
 * 优先级：`message`（统一信封）> `detail`（字符串）> `detail`（422 数组）
 * > 状态码兜底 > 网络层。
 * `message` 排第一，是因为后端已经把错误包成 `{code, message, data}`；
 * `detail` 两条留着只为兼容还没更新的旧后端（浏览器里可能挂着旧 bundle）。
 */
export function resolveErrorMessage(error: unknown): string {
  // store 在业务码非 0 时直接 reject 后端给的 message 字符串，不走 axios
  if (typeof error === "string") return pickText(error) ?? "";

  const err = error as AxiosError | undefined;
  const data = err?.response?.data as unknown;

  // 2xx 的响应不该走到这里；万一被当成错误抛出来，别把 data.message("success")
  // 当错误文案弹出去
  if (err?.response && err.response.status < 400) return "";

  // 网关/反代在应用挂掉时常回纯文本或 HTML。只有中文纯文本值得原样透出
  // （那是我们自己后端的话术）；英文的 "Service Unavailable"、HTML 错误页
  // 交给状态码兜底，别把上游的原始噪声丢给用户。
  if (typeof data === "string") {
    const text = pickText(data);
    if (text && /[\u4e00-\u9fa5]/.test(text)) return text;
  }

  if (data && typeof data === "object") {
    const { detail, message } = data as { detail?: unknown; message?: unknown };
    const fromMessage = pickText(message);
    if (fromMessage) return fromMessage;
    const fromDetail = pickText(detail);
    if (fromDetail) return fromDetail;
    if (Array.isArray(detail)) {
      const fromArray = pickValidationText(detail);
      if (fromArray) return fromArray;
    }
  }

  if (err?.code === "ECONNABORTED" || err?.code === "ETIMEDOUT") {
    return "请求超时，请稍后重试";
  }
  // 没有任何 response：请求根本没发出去（断网、DNS、CORS 预检失败）
  if (!err?.response) {
    return err?.request ? "无法连接服务器，请检查网络后重试" : "";
  }

  const status = err.response.status;
  return (
    STATUS_TEXT[status] ?? (status >= 500 ? "服务器出错了，请稍后重试" : "")
  );
}

/**
 * 取最终要弹给用户的那句话：后端文案 → error.message → 调用方兜底。
 *
 * 页面里普遍写的是 `message(e?.message ?? "操作失败")`，而拦截器已经用
 * `resolveErrorMessage` 覆盖过 `error.message`，所以那条路本来就通了；
 * 这个函数是给「catch 到的未必是 Error」的场景用的 —— 例如 store 在
 * `code !== 0` 时 reject 的是后端 message 字符串。
 */
export function errorText(error: unknown, fallback: string): string {
  const resolved = resolveErrorMessage(error);
  if (resolved) return resolved;
  const text = pickText((error as { message?: unknown } | undefined)?.message);
  // axios 的英文样板文案（"Request failed with status code 500"）没有任何
  // 用户价值，宁可退回调用方的兜底话术
  if (text && !text.startsWith("Request failed with status code")) return text;
  return fallback;
}
