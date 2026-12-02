# 登录

## 验证码

登录页面的验证码做限流，放在 Nginx 后面必须开 `RATE_LIMIT_TRUST_PROXY=true`，否则 `get_client_ip` 只认 TCP 对端地址，所有访客会共用反向代理那一个 IP 的 `5` 次额度 —— 表现是「别人刷了，正常用户也被 `429`」。
