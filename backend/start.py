"""本地/开发启动入口（带热重载）。

线上不要用它 —— 用 CLI 更直接，也能让进程管理器（systemd / supervisord）接管：

    granian --interface asgi --host 0.0.0.0 --port 8000 app.main:app

为什么换掉 uvicorn：granian 的 HTTP 层是 Rust（hyper），启停快、吞吐高，且
接口形态基本一致（ASGI）。代价是几处默认值不同，本地跑时要注意：

- **workers 必须是 1**。限流计数（`app/rate_limit.py` 的 `limiter`）与令牌
  吊销名单的进程内缓存都是「每个进程各一份」，多 worker 会让额度变成
  `limit × 进程数`、吊销名单彼此不可见。要多进程必须先改造成 Redis 存储。
- granian 默认**不开访问日志**，而 uvicorn 默认开。这里显式 `log_access=True`
  保持本地调试时的观感一致。
"""

from granian.constants import Interfaces
from granian.server import Server

PORT = 8000


def main():
    print(f"🚀 Burogu Kiji Backend starting on http://localhost:{PORT}")
    print(f"   Admin Panel: http://localhost:{PORT}/admin")
    print(f"   API Docs:    http://localhost:{PORT}/docs")
    print()

    # 自动打开浏览器
    # webbrowser.open(f"http://localhost:{PORT}/admin")

    Server(
        "app.main:app",
        address="0.0.0.0",
        port=PORT,
        interface=Interfaces.ASGI,
        workers=1,
        reload=True,
        log_access=True,
    ).serve()


if __name__ == "__main__":
    main()
