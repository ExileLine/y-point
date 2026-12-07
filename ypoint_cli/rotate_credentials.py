# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 19:12:03
# @Author  : yangyuexiong
# @File    : rotate_credentials.py

"""核对或重加密业务凭据，保留已发布的工具与连接版本。"""

import asyncio
import json
import os
from pathlib import Path

from cryptography.fernet import InvalidToken
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import BaseConfig, get_config
from app.core.custom_exception import CustomException
from app.models.mcp.mcp_connection import McpConnection, McpOAuthGrant
from app.models.models.provider_connection import ProviderConnection
from app.models.runs.run_mcp_resource import RunMcpSessionLease
from app.models.tools.tool import UserToolVersion
from app.services.mcp.mcp_policy import mcp_definition_fingerprint
from app.services.mcp.mcp_sessions import _cipher as cleanup_cipher
from app.services.models.provider_credentials import credential_ciphers


async def rotate_credentials(settings: BaseConfig, *, apply: bool = False) -> dict[str, int]:
    """按主键分批读取，原子更新密文和绑定其摘要的有效只读确认。"""
    primary, keyring = credential_ciphers(settings)
    cleanup = cleanup_cipher(settings.SECRET_KEY.encode())
    replacements: dict[str, str] = {}
    models = (
        (ProviderConnection, ("encrypted_credentials",)),
        (McpConnection, ("encrypted_credentials",)),
        (UserToolVersion, ("encrypted_credentials",)),
        (McpOAuthGrant, ("pending", "token")),
        (RunMcpSessionLease, ("encrypted_payload",)),
    )

    def rotate_token(value: str) -> str:
        """同一份历史密文在快照及连接中使用相同的替换值。"""
        if value not in replacements:
            encoded = value.encode()
            try:
                primary.decrypt(encoded)
                replacements[value] = value
            except InvalidToken:
                replacements[value] = keyring.rotate(encoded).decode()
        return replacements[value]

    def rotate_receipt(value: str) -> str:
        """重加密回收凭单内的凭据，沿用独立签名密钥保护凭单。"""
        payload = json.loads(cleanup.decrypt(value.encode()))
        if isinstance(payload["url"], str) or not payload["credentials"]:
            return value
        credentials = rotate_token(payload["credentials"])
        if credentials == payload["credentials"]:
            return value
        payload["credentials"] = credentials
        return cleanup.encrypt(json.dumps(payload).encode()).decode()

    counts = {}
    engine = create_async_engine(settings.database_url, hide_parameters=True)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with sessions.begin() as db:
            for model, fields in models:
                changed = 0
                last_id = None
                while True:
                    query = select(model).order_by(model.id).limit(200)
                    if last_id is not None:
                        query = query.where(model.id > last_id)
                    rows = (await db.scalars(query.with_for_update() if apply else query)).all()
                    if not rows:
                        break
                    for row in rows:
                        for field in fields:
                            previous = getattr(row, field)
                            if previous is None:
                                continue
                            try:
                                rotated = rotate_receipt(previous) if model is RunMcpSessionLease else rotate_token(previous)
                            except (InvalidToken, ValueError, KeyError, TypeError, AttributeError):
                                raise RuntimeError(f"{model.__table_name__}.{field} 记录 {row.id} 无法验证，请检查密钥及密文") from None
                            if rotated != previous:
                                changed += 1
                                if apply:
                                    if isinstance(row, UserToolVersion):
                                        _update_read_confirmation(row, rotated)
                                    setattr(row, field, rotated)
                    last_id = rows[-1].id
                    await db.flush()
                counts[model.__table_name__] = changed
    except SQLAlchemyError:
        raise RuntimeError("数据库凭据轮换失败，事务已回滚") from None
    finally:
        await engine.dispose()
    return counts


def _update_read_confirmation(row: UserToolVersion, rotated: str) -> None:
    """仅更新可以核对到旧执行定义的只读确认摘要。"""
    if not row.read_confirmation:
        return
    fields = {
        "input_schema": row.input_schema,
        "mcp_annotations": row.mcp_annotations,
        "mcp_config": row.mcp_config,
        "mcp_url": row.mcp_url,
        "mcp_tool_name": row.mcp_tool_name,
        "encrypted_credentials": row.encrypted_credentials,
    }
    if row.read_confirmation.get("definition_hash") == mcp_definition_fingerprint(fields):
        fields["encrypted_credentials"] = rotated
        row.read_confirmation = dict(row.read_confirmation, definition_hash=mcp_definition_fingerprint(fields))


def main(*, root: Path, apply: bool = False) -> None:
    """按当前环境核对密文版本，显式指定 --apply 时写入。"""
    os.chdir(root)
    try:
        counts = asyncio.run(rotate_credentials(get_config(), apply=apply))
    except CustomException as exc:
        raise RuntimeError(exc.detail) from None
    label = "已轮换" if apply else "待轮换"
    for table, count in counts.items():
        print(f"{table}: {label} {count} 个字段")
