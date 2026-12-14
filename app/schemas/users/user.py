# @Time    : 2026-12-14 12:00:00
# @Author  : yangyuexiong
# @File    : user.py

from pydantic import BaseModel, Field

from app.core.enums import LoginType


class UserCreateIn(BaseModel):
    """平台管理员新增团队成员账号请求契约。"""

    username: str = Field(
        min_length=2,
        max_length=64,
        pattern=r"^[A-Za-z0-9_.-]+$",
        description="登录用户名（仅限字母、数字及 _.-）",
        examples=["alice"],
    )
    password: str = Field(min_length=8, max_length=128, description="初始密码（8~72 字节）")
    nickname: str | None = Field(default=None, max_length=128, description="显示昵称", examples=["Alice"])
    mail: str | None = Field(default=None, max_length=256, description="邮箱", examples=["alice@example.com"])
    phone: str | None = Field(default=None, max_length=64, description="手机号")
    department: str | None = Field(default=None, max_length=64, description="部门")
    position: str | None = Field(default=None, max_length=64, description="职位")
    login_type: LoginType = Field(default=LoginType.many, description="登录并发策略（single 单端互踢 / many 多端登录）")
    remark: str | None = Field(default=None, max_length=255, description="备注")


class UserUpdateIn(BaseModel):
    """平台管理员编辑成员资料与启停状态请求契约。"""

    nickname: str | None = Field(default=None, max_length=128, description="显示昵称")
    mail: str | None = Field(default=None, max_length=256, description="邮箱")
    phone: str | None = Field(default=None, max_length=64, description="手机号")
    department: str | None = Field(default=None, max_length=64, description="部门")
    position: str | None = Field(default=None, max_length=64, description="职位")
    login_type: LoginType | None = Field(default=None, description="登录并发策略")
    is_enabled: bool | None = Field(default=None, description="是否启用该账号")
    remark: str | None = Field(default=None, max_length=255, description="备注")


class UserResetPasswordIn(BaseModel):
    """平台管理员重置成员密码请求契约。"""

    new_password: str = Field(min_length=8, max_length=128, description="新密码（8~72 字节）")


class UserOut(BaseModel):
    """用户管理列表项响应契约（绝不含密码字段）。"""

    id: int = Field(description="用户主键 ID")
    username: str = Field(description="登录用户名")
    nickname: str | None = Field(default=None, description="显示昵称")
    mail: str | None = Field(default=None, description="邮箱")
    phone: str | None = Field(default=None, description="手机号")
    department: str | None = Field(default=None, description="部门")
    position: str | None = Field(default=None, description="职位")
    login_type: str = Field(description="登录并发策略")
    is_enabled: bool = Field(description="账号是否启用")
    status: int = Field(description="通用状态值（1=正常，0=禁用）")
    is_admin: bool = Field(description="是否为平台超级管理员")
    remark: str | None = Field(default=None, description="备注")
    create_time: str | None = Field(default=None, description="创建时间")
    update_time: str | None = Field(default=None, description="更新时间")
