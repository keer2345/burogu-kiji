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
