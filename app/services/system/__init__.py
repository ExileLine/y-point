# @Time    : 2026-12-10 17:05:00
# @Author  : yangyuexiong
# @File    : __init__.py

from app.services.system.seed_service import ensure_default_coordinator_agent, seed_dev_defaults

__all__ = ["ensure_default_coordinator_agent", "seed_dev_defaults"]
