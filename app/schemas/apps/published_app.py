# @Time    : 2026-12-23 14:40:00
# @Author  : yangyuexiong
# @File    : published_app.py

import re
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

AppCategory = Literal["data_analysis", "doc_audit", "engineering", "operations", "general"]
AppVisibility = Literal["private", "workspace", "public"]
AppTargetType = Literal["agent", "team", "skill"]
AppFieldType = Literal["text", "textarea", "number", "select", "multi_select", "switch"]

_CODE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}$")
_FIELD_KEY_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]{0,47}$")


def _normalize_extensions(exts: list[str] | None) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in exts or []:
        item = str(raw or "").strip().lower()
        if not item:
            continue
        if not item.startswith("."):
            item = f".{item}"
        if re.match(r"^\.[a-z0-9]{1,12}$", item) and item not in seen:
            seen.add(item)
            cleaned.append(item)
    return cleaned


class AppFormFieldSchema(BaseModel):
    """业务轻应用单个结构化表单字段定义。"""

    key: str = Field(min_length=1, max_length=48, description="参数英文键名（用于 {{key}} 模板替换）")
    label: str = Field(min_length=1, max_length=80, description="界面展示的中文标签")
    field_type: AppFieldType = Field(default="text", description="表单控件类型")
    required: bool = Field(default=False, description="是否必填")
    placeholder: str = Field(default="", max_length=200, description="输入占位提示")
    help_text: str = Field(default="", max_length=240, description="字段下方填写说明")
    default_value: Any = Field(default=None, description="默认值")
    options: list[str] = Field(default_factory=list, description="下拉单选/多选候选列表")
    min_value: float | None = Field(default=None, description="数字下限（仅 number 生效）")
    max_value: float | None = Field(default=None, description="数字上限（仅 number 生效）")

    @field_validator("key")
    @classmethod
    def _validate_key(cls, v: str) -> str:
        clean = v.strip()
        if not _FIELD_KEY_RE.match(clean):
            raise ValueError("字段 key 需以英文字母开头，仅允许字母、数字与下划线（1-48 位）")
        return clean

    @field_validator("options")
    @classmethod
    def _clean_options(cls, v: list[str]) -> list[str]:
        return list(dict.fromkeys([str(x).strip() for x in (v or []) if str(x).strip()]))


def _validate_unique_form_keys(fields: list[AppFormFieldSchema] | None) -> list[AppFormFieldSchema] | None:
    if fields is None:
        return None
    seen: set[str] = set()
    for item in fields:
        if item.key in seen:
            raise ValueError(f"表单字段 key 重复：{item.key}")
        seen.add(item.key)
    return fields


class PublishedAppCreateIn(BaseModel):
    """创建并发布业务轻应用请求契约。"""

    code: str | None = Field(default=None, max_length=64, description="访问短码（留空自动生成）")
    name: str = Field(min_length=1, max_length=128, description="轻应用名称")
    description: str = Field(default="", max_length=512, description="一句话业务简介")
    category: AppCategory = Field(default="general", description="业务分类")
    icon: str = Field(default="Rocket", max_length=64, description="图标名称")
    visibility: AppVisibility = Field(default="workspace", description="可见范围（private / workspace / public）")
    is_enabled: bool = Field(default=True, description="是否立即上线启用")
    target_type: AppTargetType = Field(default="agent", description="封装底层目标类型（agent / team / skill）")
    agent_uid: str | None = Field(default=None, max_length=64, description="绑定主 Agent UID")
    team_uid: str | None = Field(default=None, max_length=64, description="绑定智能体团队 UID")
    skill_uids: list[str] = Field(default_factory=list, description="固定挂载的技能 UID 列表")
    kb_uids: list[str] = Field(default_factory=list, description="固定挂载的知识库 UID 列表")
    model_uid: str | None = Field(default=None, max_length=64, description="可选覆盖执行模型 UID")
    enable_web_search: bool = Field(default=False, description="是否允许联网搜索")
    enable_code_interpreter: bool = Field(default=True, description="是否允许内置 Python 代码解释器")
    form_schema: list[AppFormFieldSchema] = Field(default_factory=list, description="结构化表单字段定义")
    allow_file_upload: bool = Field(default=True, description="是否允许上传业务文件")
    require_file_upload: bool = Field(default=False, description="是否强制要求上传文件")
    upload_hint: str = Field(default="", max_length=255, description="文件上传提示文案")
    allowed_extensions: list[str] = Field(default_factory=list, description="允许上传的文件后缀白名单")
    prompt_template: str = Field(default="", max_length=16000, description="后台指令渲染模板（支持 {{key}}）")
    submit_button_text: str = Field(default="开始执行", min_length=1, max_length=64, description="提交按钮文案")
    show_execution_steps: bool = Field(default=True, description="是否向业务用户展示执行步骤与工具动态")

    @field_validator("code")
    @classmethod
    def _validate_code(cls, v: str | None) -> str | None:
        if v is None or not v.strip():
            return None
        clean = v.strip().lower()
        if not _CODE_RE.match(clean):
            raise ValueError("应用短码 code 仅允许小写字母、数字、连字符或下划线（2-63 位，以字母或数字开头）")
        return clean

    @field_validator("allowed_extensions")
    @classmethod
    def _clean_exts(cls, v: list[str]) -> list[str]:
        return _normalize_extensions(v)

    @model_validator(mode="after")
    def _check_fields(self) -> "PublishedAppCreateIn":
        _validate_unique_form_keys(self.form_schema)
        if not self.allow_file_upload and self.require_file_upload:
            self.require_file_upload = False
        return self


class PublishedAppUpdateIn(BaseModel):
    """编辑业务轻应用配置请求契约。"""

    code: str | None = Field(default=None, max_length=64, description="访问短码")
    name: str | None = Field(default=None, min_length=1, max_length=128, description="轻应用名称")
    description: str | None = Field(default=None, max_length=512, description="业务简介")
    category: AppCategory | None = Field(default=None, description="业务分类")
    icon: str | None = Field(default=None, max_length=64, description="图标名称")
    visibility: AppVisibility | None = Field(default=None, description="可见范围")
    is_enabled: bool | None = Field(default=None, description="是否启用上线")
    target_type: AppTargetType | None = Field(default=None, description="封装底层目标类型")
    agent_uid: str | None = Field(default=None, max_length=64, description="绑定主 Agent UID")
    team_uid: str | None = Field(default=None, max_length=64, description="绑定智能体团队 UID")
    skill_uids: list[str] | None = Field(default=None, description="固定挂载技能 UID 列表")
    kb_uids: list[str] | None = Field(default=None, description="固定挂载知识库 UID 列表")
    model_uid: str | None = Field(default=None, max_length=64, description="覆盖执行模型 UID")
    enable_web_search: bool | None = Field(default=None, description="是否允许联网搜索")
    enable_code_interpreter: bool | None = Field(default=None, description="是否允许代码解释器")
    form_schema: list[AppFormFieldSchema] | None = Field(default=None, description="结构化表单字段定义")
    allow_file_upload: bool | None = Field(default=None, description="是否允许上传文件")
    require_file_upload: bool | None = Field(default=None, description="是否强制上传文件")
    upload_hint: str | None = Field(default=None, max_length=255, description="文件上传提示文案")
    allowed_extensions: list[str] | None = Field(default=None, description="允许上传的文件后缀白名单")
    prompt_template: str | None = Field(default=None, max_length=16000, description="后台指令渲染模板")
    submit_button_text: str | None = Field(default=None, min_length=1, max_length=64, description="提交按钮文案")
    show_execution_steps: bool | None = Field(default=None, description="是否展示执行步骤")

    @field_validator("code")
    @classmethod
    def _validate_code(cls, v: str | None) -> str | None:
        if v is None:
            return None
        clean = v.strip().lower()
        if not clean or not _CODE_RE.match(clean):
            raise ValueError("应用短码 code 仅允许小写字母、数字、连字符或下划线（2-63 位，以字母或数字开头）")
        return clean

    @field_validator("allowed_extensions")
    @classmethod
    def _clean_exts(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        return _normalize_extensions(v)

    @model_validator(mode="after")
    def _check_fields(self) -> "PublishedAppUpdateIn":
        _validate_unique_form_keys(self.form_schema)
        return self


class PublishedAppRunIn(BaseModel):
    """在轻应用运行台提交表单任务或恢复人机交互中断请求契约。"""

    inputs: dict[str, Any] = Field(default_factory=dict, description="用户填写的结构化表单参数键值对")
    extra_note: str | None = Field(default=None, max_length=8000, description="可选补充说明")
    attachment_uids: list[str] = Field(default_factory=list, description="本次上传的业务文件附件 UID 列表")
    session_uid: str | None = Field(default=None, max_length=64, description="中断恢复或同会话追问时传入已有会话 UID")
    run_id: str | None = Field(default=None, max_length=64, description="中断恢复时传入待恢复 Run UID")
    resume: list[dict[str, Any]] | None = Field(default=None, description="标准 AG-UI 中断恢复载荷（审批 / ask_user）")
    idempotency_key: str | None = Field(default=None, max_length=128, description="防重复提交幂等键")
