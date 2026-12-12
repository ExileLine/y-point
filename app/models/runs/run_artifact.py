# @Time    : 2026-12-10 15:57:00
# @Author  : yangyuexiong
# @File    : run_artifact.py

from typing import Any

from sqlalchemy import BigInteger, Index, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import ArtifactKind, ArtifactState, ArtifactStorageType
from app.models.base import CustomBaseModel


class RunArtifact(CustomBaseModel):
    """运行产物模型。"""

    __table_name__ = "run_artifact"
    __table_args__ = (
        Index("uq_yp_run_artifact_uid", "artifact_uid", unique=True),
        Index("idx_yp_run_artifact_session", "session_uid", "create_time"),
        Index("idx_yp_run_artifact_root", "root_run_uid", "run_uid"),
        {
            "comment": "运行产物表",
        },
    )

    artifact_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="产物业务唯一标识")
    session_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="所属会话 UID")
    root_run_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="所属根 Run UID")
    run_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="产出该产物的 Run UID")
    message_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="关联消息 UID")
    tool_invocation_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="关联工具调用 UID")
    name: Mapped[str] = mapped_column(String(255), nullable=False, comment="产物名称")
    kind: Mapped[str] = mapped_column(String(32), nullable=False, default=ArtifactKind.TEXT, comment="产物类型")
    mime_type: Mapped[str] = mapped_column(String(128), nullable=False, default="text/plain", comment="MIME 类型")
    storage_type: Mapped[str] = mapped_column(String(32), nullable=False, default=ArtifactStorageType.INLINE_DB, comment="存储介质")
    content_text: Mapped[str | None] = mapped_column(Text, nullable=True, comment="小文本产物内联内容")
    storage_uri: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="外部存储路径或对象存储 Key")
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, comment="产物字节大小")
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="内容 SHA-256 校验值")
    state: Mapped[str] = mapped_column(String(32), nullable=False, default=ArtifactState.READY, comment="产物状态")
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict, comment="产物扩展元信息")
