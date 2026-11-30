# -*- coding: utf-8 -*-
# @Time    : 2026-11-30 10:35:09
# @Author  : yangyuexiong
# @File    : sandbox_images.py

"""预览沙箱镜像引用，显式传入 --apply 才删除未引用的历史标签。"""

import argparse
import json
from pathlib import Path

from ypoint_cli import deployment
from ypoint_cli.deploy import ROOT, prune_sandbox_images, run


def main(argv: list[str] | None = None, *, root: Path = ROOT) -> None:
    """复用已有部署配置，不初始化、不构建或重启服务。"""
    parser = argparse.ArgumentParser(prog="yp sandbox-images", description=__doc__)
    parser.add_argument("--environment", choices=("local", "staging", "production"), default="local", help="已有部署环境，默认 local")
    parser.add_argument("--directory", type=Path, help="已有私有部署目录，默认 .deployment/<environment>")
    parser.add_argument("--apply", action="store_true", help="核对所有引用后删除未引用标签；默认仅预览")
    args = parser.parse_args(argv)
    directory = (args.directory or root / ".deployment" / args.environment).expanduser().resolve()
    if not (directory / "compose.env").is_file():
        parser.error("部署配置不存在，请先完成部署；镜像预览不会创建配置")
    compose = deployment.compose_command(args.environment, directory, sandbox=True, root=root)
    config = json.loads(run([*compose, "config", "--format", "json"], capture=True, root=root))
    image = config["services"]["api"]["environment"]["SCRIPT_SANDBOX_IMAGE"]
    prune_sandbox_images(image, compose=compose, dry_run=not args.apply, root=root)
