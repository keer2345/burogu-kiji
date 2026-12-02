## 快速开始

### 1. 后端

```bash
cd backend

uv sync

# 配置环境变量
cp .env.example .env
# 编辑 .env，填入数据库、密钥、OSS 等配置

# 初始化数据库
psql -U postgres -d your_db -f init_db.sql

# 打包管理后台
cd admin && pnpm install && pnpm build && cd ..

# 启动（granian，带热重载）
uv run start.py

# 生产环境不要用 start.py（它开着 reload），直接用 CLI：
# uv run granian --interface asgi --host 0.0.0.0 --port 8000 --workers 1 app.main:app
```

API 文档：`http://localhost:8000/docs`
管理后台：`http://localhost:8000/admin`

### 2. 接口约定

所有 `/api/**` 接口（`/api/health` 探针除外）用同一套 JSON 信封，成功与失败同形：

```jsonc
// 成功
{ "code": 0, "message": "success", "data": { /* 各接口自己的负载 */ } }

// 失败（HTTP 状态码本身不变，仍是 401 / 422 / 429 …）
{ "code": 429, "message": "请求过于频繁，请稍后再试", "data": null }
```

- `code`：成功固定为 `0`，失败取 HTTP 状态码。
- `message`：能直接展示给用户的中文句子。前端读这一个字段即可。
- `data`：成功时是业务负载；失败时通常是 `null`，422 会带 `{"errors": [...]}`
  的逐字段明细（`field` / `message` / `type`）。
- 限流的 429 会带 `Retry-After`（秒）。

实现在 `backend/app/errors.py`，由 `install_error_handlers()` 统一接管
`HTTPException`、422 校验错误与未捕获异常；前端解析在
`backend/admin/src/utils/http/error.ts`。

