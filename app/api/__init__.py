# -*- coding: utf-8 -*-
# @Time    : 2026-12-10 11:51:49
# @Author  : yangyuexiong
# @File    : __init__.py

from fastapi import APIRouter

from app.api.v1 import api_router as api_v1_router

api = APIRouter(
    prefix="/api",
    responses={
        404: {
            "description": "资源不存在",
        },
    },
)
api.include_router(api_v1_router)
