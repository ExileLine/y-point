# -*- coding: utf-8 -*-
# @Time    : 2026-12-07 11:09:55
# @Author  : yangyuexiong
# @File    : dependencies.py

"""API 入口配置组装。"""

from collections.abc import AsyncIterator

from fastapi import Depends

from app.core.agent_runtime_settings import AgentRuntimeSettings, bind_agent_runtime_settings
from app.core.config import BaseConfig, get_config
from app.services.run_manager import RunDefaults


def deployment_config() -> BaseConfig:
    """取得应用启动环境的配置。"""
    return get_config()


async def agent_runtime_settings(config: BaseConfig = Depends(deployment_config)) -> AsyncIterator[None]:
    """在 FastAPI 校验请求体及处理历史快照前绑定本次请求的设置。"""
    with bind_agent_runtime_settings(AgentRuntimeSettings.capture(config)):
        yield


def run_defaults(config: BaseConfig = Depends(deployment_config)) -> RunDefaults:
    """在提交入口固定本次运行使用的默认设置。"""
    return RunDefaults.capture(config)
