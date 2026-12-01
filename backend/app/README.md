## 脚本

1. 设置 _admin_ 密码（现有密码是别人的 bcrypt）：

```bash

cd backend
uv run python -m scripts.seed_admin          # 交互式输入，密码不进 shell 历史
```

脚本是幂等的：账号存在就重置密码并确保 is_admin=True，可反复跑。想先在 CI 里用也可以 SEED_ADMIN_PASSWORD=xxx uv run python -m scripts.seed_admin。

换掉 `SECRET_KEY`, 结果写进 `backend/.env` 的 `SECRET_KEY`

```shell
openssl rand -hex 32
```
