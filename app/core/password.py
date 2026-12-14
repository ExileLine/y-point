# -*- coding: utf-8 -*-
# @Time    : 2026-12-10 11:51:49
# @Author  : yangyuexiong
# @File    : password.py

import asyncio

import bcrypt


_BCRYPT_MAX_BYTES = 72


def hash_password(password: str) -> str:
    """为明文密码生成随机盐并返回 bcrypt 密码哈希（超出 bcrypt 72 字节上限直接拒绝）。"""
    raw = password.encode("utf-8")
    if len(raw) > _BCRYPT_MAX_BYTES:
        raise ValueError("密码 UTF-8 编码长度不能超过 72 字节")
    salt = bcrypt.gensalt()
    hashed = bcrypt.hashpw(raw, salt)
    return hashed.decode("utf-8")


def verify_password(password: str, hashed: str) -> bool:
    """验证明文密码是否与已存储的 bcrypt 哈希匹配（安全拦截 >72B 密码避免 500 崩溃）。"""
    if not hashed:
        return False
    raw = password.encode("utf-8")
    if len(raw) > _BCRYPT_MAX_BYTES:
        return False
    try:
        return bcrypt.checkpw(raw, hashed.encode("utf-8"))
    except ValueError:
        return False


async def async_hash_password(password: str) -> str:
    """在工作线程中计算 bcrypt 密码哈希，避免阻塞事件循环。"""
    return await asyncio.to_thread(hash_password, password)


async def async_verify_password(password: str, hashed: str) -> bool:
    """在工作线程中校验明文密码与 bcrypt 哈希，避免阻塞事件循环。"""
    return await asyncio.to_thread(verify_password, password, hashed)


if __name__ == "__main__":
    raw_password = "password123"
    hashed_password = hash_password(raw_password)
    print(f"Hashed Password: {hashed_password}")

    is_valid = verify_password(raw_password, hashed_password)
    print(f"Password is valid: {is_valid}")

    is_valid = verify_password("wrongpassword", hashed_password)
    print(f"Password is valid: {is_valid}")
