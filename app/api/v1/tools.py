# @Time    : 2026-12-10 16:18:00
# @Author  : yangyuexiong
# @File    : tools.py

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import ToolExecutionType
from app.core.permissions import is_platform_admin, require_platform_admin
from app.core.response import api_response
from app.core.security import check_admin_existence
from app.db.session import get_db_session
from app.models.admin import Admin
from app.runtime.harness import sandbox_governance
from app.runtime.harness.code_interpreter_toolset import get_code_interpreter_status
from app.runtime.harness.script_executor import execute_script_tool
from app.runtime.harness.web_toolset import get_web_capabilities_status
from app.schemas.tools.tool import (
    McpServerCreateIn,
    McpServerUpdateIn,
    SandboxWarmupIn,
    ToolCreateIn,
    ToolTestRunIn,
    ToolUpdateIn,
)
from app.services.tools import tool_service

router = APIRouter(tags=["工具与 MCP"])


@router.get("/tools", summary="分页查询工具定义列表")
async def get_tools(
    q: str | None = Query(default=None, description="按名称、编码或说明搜索"),
    page: int = Query(default=1, ge=1, description="页码（从 1 开始）"),
    page_size: int = Query(default=20, ge=1, le=100, description="每页条数"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """分页返回平台内置及自定义工具列表。"""
    return api_response(data=await tool_service.list_tools(db, q=q, page=page, page_size=page_size, actor=admin))


@router.get("/tools/web-status", summary="查询内置联网搜索与网页抓取能力状态")
async def get_web_tools_status(
    _admin: Admin = Depends(check_admin_existence),
):
    """返回服务端内置联网搜索与网页抓取开关及引擎路由状态（不含任何密钥）。"""
    return api_response(data=get_web_capabilities_status())


@router.get("/tools/code-interpreter-status", summary="查询内置 Python 代码解释器能力状态")
async def get_code_interpreter_tools_status(
    _admin: Admin = Depends(check_admin_existence),
):
    """返回服务端内置 Python 代码解释器开关、沙箱模式与当前可用数据分析库清单。"""
    return api_response(data=get_code_interpreter_status())


@router.post("/tools", summary="新增自定义工具")
async def create_tool(
    payload: ToolCreateIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """注册新的自定义工具定义。"""
    return api_response(http_code=201, code=201, data=await tool_service.create_tool(db, payload, admin.id, actor=admin))


@router.put("/tools/{tool_uid}", summary="更新工具定义")
async def update_tool(
    tool_uid: str,
    payload: ToolUpdateIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """更新指定工具配置。"""
    return api_response(data=await tool_service.update_tool(db, tool_uid, payload, actor=admin))


@router.delete("/tools/{tool_uid}", summary="删除自定义工具")
async def delete_tool(
    tool_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """逻辑删除非内置自定义工具。"""
    await tool_service.delete_tool(db, tool_uid, actor=admin)
    return api_response(code=204)


@router.get("/tools/sandbox/status", summary="获取沙箱治理状态与运行指标")
async def get_sandbox_status(
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """返回当前沙箱引擎、实时并发、镜像白名单、OpenSandbox 探活状态与近 24 小时执行统计。"""
    scope_owner = None if is_platform_admin(admin) else admin.id
    return api_response(data=await sandbox_governance.get_sandbox_governance_status(db, owner_id=scope_owner))


@router.post("/tools/sandbox/warmup", summary="预热 OpenSandbox 容器镜像")
async def warmup_sandbox(
    payload: SandboxWarmupIn,
    admin: Admin = Depends(check_admin_existence),
):
    """对白名单内的 OpenSandbox 镜像执行探活预热，提前拉取镜像并降低首次调用冷启动延迟。"""
    require_platform_admin(admin, action_desc="预热全局 OpenSandbox 容器镜像")
    target_image = sandbox_governance.validate_sandbox_image(payload.image)
    res = await execute_script_tool(
        execution_type=ToolExecutionType.PYTHON_SCRIPT,
        script_content="import platform; print(f'python {platform.python_version()} ready')",
        arguments={},
        timeout_seconds=60,
        sandbox_mode="opensandbox",
        sandbox_image=target_image,
        owner_id=admin.id,
        source_type="warmup",
        target_name=target_image,
        bypass_quota=True,
    )
    return api_response(
        data={
            "ok": res.ok,
            "image": target_image,
            "sandbox_mode": res.sandbox_mode,
            "duration_ms": res.duration_ms,
            "stdout": res.stdout,
            "stderr": res.stderr,
            "error_message": res.error_message,
        },
        message="镜像预热完成" if res.ok else (res.error_message or "镜像预热失败"),
    )


@router.get("/tools/sandbox/audits", summary="分页查询沙箱执行与拦截审计日志")
async def get_sandbox_audits(
    state: str | None = Query(default=None, description="按状态筛选（ok / failed / timed_out / rejected）"),
    source_type: str | None = Query(default=None, description="按来源筛选（custom_tool / skill_script / tool_test / warmup）"),
    q: str | None = Query(default=None, description="按工具/技能/镜像/拦截原因搜索"),
    page: int = Query(default=1, ge=1, description="页码"),
    page_size: int = Query(default=20, ge=1, le=100, description="每页条数"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """分页返回脚本沙箱执行与治理拦截持久化审计日志。"""
    scope_owner = None if is_platform_admin(admin) else admin.id
    return api_response(
        data=await sandbox_governance.list_sandbox_audits(
            db,
            state=state,
            source_type=source_type,
            q=q,
            page=page,
            page_size=page_size,
            owner_id=scope_owner,
        )
    )


@router.post("/tools/{tool_uid}/test", summary="在线试运行自定义工具")
async def test_tool(
    tool_uid: str,
    payload: ToolTestRunIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """在线试运行自定义 Python/Shell 脚本工具或 HTTP Webhook 工具，返回退出码、耗时与输出。"""
    return api_response(data=await tool_service.test_custom_tool(db, tool_uid, payload, owner_id=admin.id, actor=admin))


@router.get("/mcp-servers", summary="分页查询 MCP Server 列表")
async def get_mcp_servers(
    q: str | None = Query(default=None, description="按名称、编码或说明搜索"),
    page: int = Query(default=1, ge=1, description="页码（从 1 开始）"),
    page_size: int = Query(default=20, ge=1, le=100, description="每页条数"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """分页返回未删除的 MCP Server 配置。"""
    return api_response(data=await tool_service.list_mcp_servers(db, q=q, page=page, page_size=page_size, actor=admin))


@router.post("/mcp-servers", summary="注册 MCP Server")
async def create_mcp_server(
    payload: McpServerCreateIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """注册外部 MCP Server 并加密保存鉴权凭据。"""
    return api_response(http_code=201, code=201, data=await tool_service.create_mcp_server(db, payload, admin.id, actor=admin))


@router.put("/mcp-servers/{mcp_uid}", summary="更新 MCP Server")
async def update_mcp_server(
    mcp_uid: str,
    payload: McpServerUpdateIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """更新指定 MCP Server 配置。"""
    return api_response(data=await tool_service.update_mcp_server(db, mcp_uid, payload, actor=admin))


@router.delete("/mcp-servers/{mcp_uid}", summary="删除 MCP Server")
async def delete_mcp_server(
    mcp_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """逻辑删除指定 MCP Server。"""
    await tool_service.delete_mcp_server(db, mcp_uid, actor=admin)
    return api_response(code=204)


@router.post("/mcp-servers/{mcp_uid}/test", summary="测试 MCP Server 连通性并同步工具")
async def test_mcp_server(
    mcp_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """通过真实 MCP 协议探测健康状态、拉取工具目录快照并落库。"""
    return api_response(data=await tool_service.test_mcp_server(db, mcp_uid, actor=admin))


@router.post("/mcp-servers/{mcp_uid}/sync-tools", summary="同步 MCP Server 工具目录")
async def sync_mcp_server_tools(
    mcp_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """通过真实 MCP 协议连接服务端并同步工具列表到 cached_tools_json。"""
    return api_response(data=await tool_service.test_mcp_server(db, mcp_uid, actor=admin))
