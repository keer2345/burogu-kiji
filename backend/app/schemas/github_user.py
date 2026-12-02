"""GitHub 读者身份的公共出参。

单独一个模块而不是在 comment / chatter 里各写一份：三个模块（评论、留言、
说说）都要返回同样形状的 `github_user` 对象，写三遍迟早有一份忘了加字段。
`avatar` / `bio` 保留 `| None` 是因为旧库这两列允许 NULL，输出侧会兜成空串，
但读取侧不能假设一定有值。
"""

from pydantic import BaseModel


class GitHubUserOut(BaseModel):
    id: int
    login: str
    avatar: str = ""
    bio: str = ""
