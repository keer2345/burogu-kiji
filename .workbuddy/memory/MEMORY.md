# 项目长期约定（burogu-kiji）

FastAPI（`backend/`）+ vue-pure-admin（`backend/admin/`）。后端由 FastAPI 直接托管
`backend/admin/dist` 到 `/admin`，因此**源码改动不会自动反映到线上页面**。

## 一、改了 `backend/admin` 就必须重建 dist（硬性要求）

只要本轮任务修改了 `backend/admin/` 下的任何前端源码（`.ts` / `.vue` / `locales` /
构建配置等），**任务收尾前必须执行以下命令重新构建产物**，不能只提交源码：

```bash
cd backend/admin && pnpm build && cd -
```

- 判断标准是「有没有动前端源码」，与改动大小无关；纯后端改动、纯文档改动不用构建。
- 忘记构建的表现：浏览器里仍是旧 bundle —— 代码明明改了却看不到效果，很容易
  误判成缓存或 bug（之前就为此排查过一整轮）。
- 新构建完成后，`app/admin_static.py` 会给 `/admin/index.html` 发 `no-cache`、
  给 `/admin/static/**` 发 `immutable`，浏览器正常刷新即可拿到新代码（历史缓存
  需硬刷一次 `Ctrl+Shift+R`）。

### 构建命令的环境注意

- `pnpm` 在 nvm 的 node 下，命令前需 `export PATH="$HOME/.local/bin:$PATH"`。
- `pnpm build` 第一步是 `rimraf dist`。若被沙箱的批量删除守卫误报拦截
  （一次性删除文件数超阈值），退化为 `pnpm exec vite build`（跳过 rimraf）；
  只要输出里出现 `✓ N modules transformed` 即说明模块图正常。
- 不要用 `--outDir` 指向工作区外或新建目录，会被沙箱权限拦，且会留下残留产物。

## 二、Redis 键命名（硬性要求）

**所有写入 Redis 的键一律以 `burogu:` 开头**，后面接「业务名:标识」，例如验证码
`burogu:captcha:<captcha_id>`。

- 统一入口：`app/cache.py` 的 `KEY_PREFIX = "burogu:"` 与 `redis_key(*parts)`
  —— `redis_key("captcha", cid)` → `burogu:captcha:<cid>`。**不要自己手写
  f-string 拼键名**，前缀要改时只改一处。
- 理由：本机/共享实例上常有别的应用共用 db0，加前缀才能安全地
  `KEYS burogu:*` 查看与清理，也不会误删别人的键。
- 验证码的 `captcha_id` 用 `uuid.uuid4().hex`（32 位、无连字符、全十六进制），
  放进 URL / 日志 / Redis 键都不需转义，也没有大小写歧义。

## 三、提交与验证习惯

- 提交信息用中文 conventional commit（`feat`/`fix`/`style`/`docs` + scope），
  正文说明「为什么」而不只是「改了什么」，并附验证方式。
- 后端提交前跑 `uv run ruff check app && uv run ruff format --check app`。
- 前端提交前跑 `pnpm exec eslint <改动文件> --max-warnings 0`
  与 `pnpm exec vue-tsc --noEmit --skipLibCheck`（仓库有 18 处既有类型报错，
  只看本次改动文件是否为 0）。

## 四、推送约定（硬性要求）

**只推送 `main` 分支**，`dev` 等本地分支不上传。

- 远程：`origin` → `https://github.com/keer2345/burogu-kiji.git`
  （地址已配好，不要改成 `burogu-kiji-`，那个带尾连字符的名字是以前的笔误）。
- 推送命令统一用 `git push`，不加 `--all` / `--mirror` / `--tags`；
  要推别的分支必须单独显式指定并先跟用户确认。
- 首次绑定上游用 `git push -u origin main`，之后 `git push` 即可。
