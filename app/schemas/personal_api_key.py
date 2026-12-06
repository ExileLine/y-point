# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 16:55:55
# @Author  : yangyuexiong
# @File    : personal_api_key.py

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class PersonalApiKeyCreate(BaseModel):
    """描述个人 API Key 的用途和有效期。"""

    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)] = Field(description="用途名称", examples=["南枢测试"])
    expires_in_days: int = Field(default=90, ge=1, le=365, description="有效天数", examples=[90])


class PersonalApiKeyOut(BaseModel):
    """列出可公开给所有者的 Key 元数据。"""

    model_config = ConfigDict(from_attributes=True)

    id: str = Field(description="用于吊销的凭据 ID", examples=["a19bc4e6-9e65-480c-8d2c-9283f24eabd0"])
    name: str = Field(description="用途名称", examples=["南枢测试"])
    create_time: datetime = Field(description="签发时间", examples=["2026-12-06T16:00:00"])
    expires_at: datetime = Field(description="有效期截止时间", examples=["2027-03-06T16:00:00"])
    revoked_at: datetime | None = Field(description="吊销时间，尚未吊销时为空", examples=[None])


class PersonalApiKeyIssued(PersonalApiKeyOut):
    """签发时一次性返回密钥。"""

    key: str = Field(description="仅在签发响应中提供的 Bearer 密钥", examples=["ypk_<key>"])


class PersonalApiKeyPage(BaseModel):
    """保存个人 Key 的分页数据。"""

    items: list[PersonalApiKeyOut] = Field(description="本页 Key 元数据", examples=[[]])
    has_more: bool = Field(description="是否还有下一页", examples=[False])


class PersonalApiKeyIssuedResponse(BaseModel):
    """签发接口的成功响应。"""

    code: int = Field(description="业务状态码", examples=[201])
    message: str = Field(description="业务状态说明", examples=["创建成功"])
    data: PersonalApiKeyIssued = Field(description="本次签发的 Key")


class PersonalApiKeyListResponse(BaseModel):
    """列表接口的成功响应。"""

    code: int = Field(description="业务状态码", examples=[200])
    message: str = Field(description="业务状态说明", examples=["操作成功"])
    data: PersonalApiKeyPage = Field(description="本页 Key 元数据和分页状态")
