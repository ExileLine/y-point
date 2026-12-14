# @Time    : 2026-12-10 16:00:00
# @Author  : yangyuexiong
# @File    : auth.py

from pydantic import BaseModel, Field


class LoginIn(BaseModel):
    """管理员登录请求契约。"""

    username: str = Field(min_length=1, max_length=128, description="登录用户名", examples=["admin"])
    password: str = Field(min_length=1, max_length=128, description="登录密码", examples=["admin123"])


class UserProfileOut(BaseModel):
    """当前登录用户信息响应契约。"""

    id: int = Field(description="用户主键 ID", examples=[1])
    username: str = Field(description="用户名", examples=["admin"])
    nickname: str | None = Field(default=None, description="昵称", examples=["系统管理员"])
    mail: str | None = Field(default=None, description="邮箱", examples=["admin@y-point.local"])
    is_admin: bool = Field(default=False, description="是否为平台超级管理员", examples=[True])


class ChangePasswordIn(BaseModel):
    """当前登录用户自助修改密码请求契约。"""

    current_password: str = Field(min_length=1, max_length=128, description="当前密码")
    new_password: str = Field(min_length=8, max_length=128, description="新密码（8~72 字节）")


class LoginOut(BaseModel):
    """登录成功响应契约。"""

    token: str = Field(description="访问令牌", examples=["tok_xxx"])
    user: UserProfileOut = Field(description="登录用户基本信息")


class ApiKeyCreateIn(BaseModel):
    """创建程序调用 API Key 请求契约。"""

    name: str = Field(min_length=1, max_length=128, description="密钥名称", examples=["CI 自动化调用"])
    scopes: list[str] = Field(default_factory=lambda: ["*"], description="授权作用域列表", examples=[["*"]])
    expires_in_days: int | None = Field(default=None, ge=1, le=3650, description="有效天数（留空表示不过期）", examples=[90])


class ApiKeyOut(BaseModel):
    """程序调用 API Key 列表项响应契约（不含明文与哈希）。"""

    key_uid: str = Field(description="API Key 业务唯一标识", examples=["key_xxx"])
    name: str = Field(description="密钥名称", examples=["CI 自动化调用"])
    key_prefix: str = Field(description="脱敏展示前缀", examples=["yp_sk_abc123..."])
    scopes: list[str] = Field(default_factory=list, description="授权作用域列表", examples=[["*"]])
    is_enabled: bool = Field(description="是否启用", examples=[True])
    expires_at: str | None = Field(default=None, description="过期时间")
    last_used_at: str | None = Field(default=None, description="最近调用时间")
    create_time: str | None = Field(default=None, description="创建时间")


class ApiKeyCreateOut(ApiKeyOut):
    """新建 API Key 响应契约（明文 api_key 仅在创建时返回一次）。"""

    api_key: str = Field(description="明文 API Key（请立即妥善保存，后续不再回显）", examples=["yp_sk_xxx"])
