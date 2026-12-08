# -*- coding: utf-8 -*-
# @Time    : 2026-11-06 11:08:28
# @Author  : yangyuexiong
# @File    : skill_packages.py

"""Skill 文件工作区、草稿校验发布、整包往返和包内脚本试运行。"""

from pathlib import PurePosixPath
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import api_response
from app.core.security import get_current_admin
from app.db.session import get_db_session
from app.services.skills import skill_workspace
from app.models.identity.admin import Admin
from app.schemas.skills.skill_package import (
    SkillDraftPublishIn, SkillPackageCreateIn, SkillDraftStartIn, SkillDraftUpdateIn, SkillDraftRevisionIn, SkillScriptTestIn,
)
from app.services.skills.skill_packages import (
    export_skill_version,
)
from app.services.skills.skill_publish import publish_skill_draft

router = APIRouter(prefix="/skills", tags=["skill-packages"])


@router.post("/packages", summary="创建 Skill 文件工作区")
async def create_package(body: SkillPackageCreateIn, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """使用标准入口文件创建 Skill，可在校验通过后直接关联。"""
    return api_response(http_code=201, code=201, datetime_format=False, data=await skill_workspace.create_package(body, actor, db))


@router.post("/packages/import", summary="导入标准 Skill ZIP")
async def import_package(
    file: UploadFile = File(description="最多 32 MiB 的单个 Skill ZIP"),
    publish_when_ready: bool = Form(default=False, description="校验通过后保存为可关联版本"),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """导入包含一个根目录的标准包；同名对象明确冲突，不覆盖已有草稿。"""
    data = await skill_workspace.import_package(file, actor, db, publish_when_ready=publish_when_ready)
    return api_response(http_code=201, code=201, datetime_format=False, data=data)


@router.get("/{skill_id}/workspace", summary="读取 Skill 文件工作区及发布版本目录")
async def workspace(skill_id: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """所有者可读取草稿与历史；其他用户只能查看公开启用的当前包。"""
    return api_response(datetime_format=False, data=await skill_workspace.workspace(skill_id, actor, db))


@router.post("/{skill_id}/draft", summary="从已发布版本创建或恢复 Skill 草稿")
async def start_draft(skill_id: int, body: SkillDraftStartIn, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """普通打开复用草稿；显式恢复历史必须携带当前草稿修订号。"""
    return api_response(datetime_format=False, data=await skill_workspace.start_draft(skill_id, body, actor, db))


@router.put("/{skill_id}/draft", summary="保存 Skill 文本设置、重命名或删除草稿文件")
async def save_draft(skill_id: int, body: SkillDraftUpdateIn, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """只修改工作区，以修订号保护整批编辑，不改变已发布版本。"""
    return api_response(datetime_format=False, data=await skill_workspace.save_draft(skill_id, body, actor, db))


@router.post("/{skill_id}/draft/files", summary="批量上传 Skill 草稿文件或目录资源")
async def upload_files(
    skill_id: int,
    expected_revision: int = Form(ge=1, description="预期草稿修订号"),
    paths: str = Form(default="[]", description="按上传顺序提供的逻辑路径 JSON 数组，空时使用文件名"),
    files: list[UploadFile] = File(description="同批文件，总请求最多 33 MiB"),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """先限制实际文件读取，再一次性替换草稿并保留失败前的完整内容。"""
    return api_response(datetime_format=False, data=await skill_workspace.upload_files(skill_id, expected_revision, paths, files, actor, db))


@router.post("/{skill_id}/draft/import", summary="将完整 Skill ZIP 原子替换到现有草稿")
async def replace_package(
    skill_id: int,
    expected_revision: int = Form(ge=1, description="预期草稿修订号"),
    file: UploadFile = File(description="完整 Skill ZIP"),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """先校验单根 ZIP 再替换草稿，已发布内容不受影响。"""
    return api_response(datetime_format=False, data=await skill_workspace.replace_package(skill_id, expected_revision, file, actor, db))


@router.get("/{skill_id}/files", summary="预览或下载指定草稿或发布版本的逻辑文件")
async def get_file(
    skill_id: int,
    path: str = Query(max_length=255, description="包内逻辑路径"),
    version: int | None = Query(default=None, ge=1, description="发布版本；不填读取所有者草稿"),
    download: bool = Query(default=False, description="是否使用附件下载方式"),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """授权逻辑路径后读取固定正文，不暴露本地目录或对象存储键。"""
    raw, path, is_text, media_type = await skill_workspace.read_package_file(skill_id, path, version, actor, db)
    disposition = "attachment" if download or not is_text else "inline"
    headers = {
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
        "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(PurePosixPath(path).name)}",
    }
    return Response(raw, media_type="text/plain" if is_text else media_type, headers=headers)


@router.post("/{skill_id}/draft/validate", summary="校验完整 Skill 草稿并定位发布阻断")
async def check_draft(skill_id: int, body: SkillDraftRevisionIn, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """校验结构、资源引用、模板及脚本验证状态，不修改已发布内容。"""
    return api_response(datetime_format=False, data=await skill_workspace.check_draft(skill_id, body, actor, db))


@router.post("/{skill_id}/draft/publish", summary="原子发布经过校验的完整 Skill 文件包")
async def publish_draft(skill_id: int, body: SkillDraftPublishIn, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """发布与预期修订号匹配的 Skill 草稿。"""
    data = await publish_skill_draft(db, skill_id, actor.id, body.expected_revision, return_readiness=body.return_readiness)
    status = 200 if data.get("readiness") and not data["readiness"]["valid"] else 201
    return api_response(http_code=status, code=status, data=data, datetime_format=False)


@router.get("/{skill_id}/versions/{version}/export", summary="导出包含二进制资源的完整 Skill 发布版本")
async def export_package(skill_id: int, version: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """按固定清单输出单根 ZIP，不包含凭据或服务器执行缓存。"""
    content, filename = await export_skill_version(db, skill_id, actor.id, version)
    return Response(
        content,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


@router.post("/{skill_id}/draft/scripts/prepare", summary="准备当前 Skill 草稿脚本的固定依赖环境")
async def prepare_script(skill_id: int, body: SkillScriptTestIn, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """把包内脚本接入已有 worker 依赖准备队列，不执行用户代码。"""
    return api_response(datetime_format=False, data=await skill_workspace.prepare_script(skill_id, body, actor, db))


@router.post("/{skill_id}/draft/scripts/test", status_code=202, summary="提交固定 Skill 草稿的沙箱试运行")
async def test_script(skill_id: int, body: SkillScriptTestIn, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """把草稿修订、完整包摘要和固定脚本提交给 Worker。"""
    return api_response(http_code=202, code=202, message='试运行已提交', data=await skill_workspace.queue_script_test(skill_id, body, actor, db))


@router.get("/{skill_id}/files/preview", summary="预览 Skill 草稿或发布版本的文档资源")
async def preview_file(
    skill_id: int,
    path: str = Query(max_length=255, description="包内逻辑文件路径"),
    version: int | None = Query(default=None, ge=1, description="发布版本，不填读取本人草稿"),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """复用同一文件授权和完整性检查，以隔离内容预览呈现模板和参考文档。"""
    result = api_response(data=await skill_workspace.preview_file(skill_id, path, version, actor, db), is_pop=False)
    result.headers["Cache-Control"] = "no-store"
    result.headers["X-Content-Type-Options"] = "nosniff"
    return result
