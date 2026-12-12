# -*- coding: utf-8 -*-
# @Time    : 2026-12-10 11:51:49
# @Author  : yangyuexiong
# @File    : health.py

from fastapi import APIRouter

from app.core.response import api_response

router = APIRouter(tags=["health"])


@router.get("/health", summary="检查 API 存活状态")
def health_check():
    """返回 API 进程的基础存活状态。"""
    return api_response(
        data={
            "status": "ok",
        },
    )
