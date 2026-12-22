# @Time    : 2026-12-18 15:48:00
# @Author  : yangyuexiong
# @File    : share.py

from pydantic import BaseModel, Field, field_validator


class SessionShareCreateIn(BaseModel):
    """创建会话只读分享链接入参。"""

    title: str | None = Field(default=None, max_length=255, description="自定义对外展示标题（留空沿用会话标题）")
    expires_in_days: int | None = Field(
        default=7,
        ge=1,
        le=365,
        description="有效天数（1-365；传 null 表示永久有效）",
    )
    lock_to_current_messages: bool = Field(
        default=True,
        description="是否仅分享截至当前时刻的消息（默认开启，避免后续对话内容泄露）",
    )
    include_reasoning: bool = Field(default=False, description="是否公开展示助手思考过程")
    include_tools: bool = Field(default=False, description="是否公开展示脱敏后的工具调用摘要")
    include_attachments: bool = Field(default=False, description="是否公开展示用户上传的图片与文档附件（默认关闭保护隐私）")

    @field_validator("title")
    @classmethod
    def _clean_title(cls, v: str | None) -> str | None:
        if v is None:
            return None
        s = v.strip()
        return s or None
