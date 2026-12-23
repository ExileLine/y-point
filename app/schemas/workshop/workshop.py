# @Time    : 2026-12-23 09:42:00
# @Author  : yangyuexiong
# @File    : workshop.py

from typing import Literal

from pydantic import BaseModel, Field

WorkshopDocType = Literal["book", "whitepaper", "handbook", "batch_report"]
WorkshopSectionState = Literal["pending", "running", "completed", "failed", "skipped"]


class WorkshopSectionItemIn(BaseModel):
    """长文工坊章节小节输入契约（新建或保存大纲时使用）。"""

    section_uid: str | None = Field(default=None, max_length=64, description="已有小节 UID（保留正文与状态）")
    chapter_index: int = Field(default=1, ge=1, le=200, description="所属章序号（从 1 开始）")
    chapter_title: str = Field(min_length=1, max_length=255, description="所属章标题")
    section_index: int | None = Field(default=None, ge=1, le=2000, description="全局小节序号（留空按数组顺序自动编号）")
    title: str = Field(min_length=1, max_length=255, description="小节标题")
    outline_points: list[str] = Field(default_factory=list, description="本节提纲要点列表")
    target_words: int = Field(default=3000, ge=300, le=30000, description="本节目标字数")


class WorkshopProjectCreateIn(BaseModel):
    """创建长文工坊工程请求契约。"""

    title: str = Field(min_length=1, max_length=255, description="书名或长文档标题")
    topic_prompt: str = Field(min_length=1, max_length=20000, description="创作需求、受众定位与覆盖范围描述")
    doc_type: WorkshopDocType = Field(default="book", description="文档类型：book / whitepaper / handbook / batch_report")
    style_guide: str = Field(default="", max_length=8000, description="统一文风、出版格式与写作约束")
    glossary: dict[str, str] = Field(default_factory=dict, description="全局核心术语表（术语 -> 统一定义）")
    target_total_words: int = Field(default=30000, ge=1500, le=1000000, description="全稿目标总字数（1,500 ~ 1,000,000）")
    agent_uid: str | None = Field(default=None, max_length=64, description="可选：主笔 Agent UID")
    model_uid: str | None = Field(default=None, max_length=64, description="可选：指定执行模型 UID")
    kb_uids: list[str] = Field(default_factory=list, description="可选：关联参考知识库 UID 列表")
    enable_web_search: bool = Field(default=False, description="是否开启每节撰写前联网补充检索")
    sections: list[WorkshopSectionItemIn] | None = Field(default=None, description="可选：直接附带的初始章节大纲")
    auto_generate_outline: bool = Field(default=False, description="创建后是否立即后台自动规划大纲")
    auto_start: bool = Field(default=False, description="大纲就绪后是否自动启动逐节撰写流水线")


class WorkshopProjectUpdateIn(BaseModel):
    """更新长文工坊工程配置、术语表及章节大纲请求契约。"""

    title: str | None = Field(default=None, min_length=1, max_length=255, description="书名或长文档标题")
    topic_prompt: str | None = Field(default=None, min_length=1, max_length=20000, description="创作需求描述")
    doc_type: WorkshopDocType | None = Field(default=None, description="文档类型")
    style_guide: str | None = Field(default=None, max_length=8000, description="统一文风与写作规范")
    glossary: dict[str, str] | None = Field(default=None, description="全局术语表")
    target_total_words: int | None = Field(default=None, ge=1500, le=1000000, description="目标总字数")
    agent_uid: str | None = Field(default=None, max_length=64, description="主笔 Agent UID")
    model_uid: str | None = Field(default=None, max_length=64, description="指定模型 UID")
    kb_uids: list[str] | None = Field(default=None, description="关联知识库 UID 列表")
    enable_web_search: bool | None = Field(default=None, description="是否开启联网补充检索")
    sections: list[WorkshopSectionItemIn] | None = Field(default=None, description="批量替换/重排章节大纲")


class WorkshopOutlineGenerateIn(BaseModel):
    """AI 规划大纲与术语表请求契约。"""

    chapter_count: int | None = Field(default=None, ge=1, le=60, description="可选：指定章数（留空按目标总字数自动计算）")
    sections_per_chapter: int | None = Field(default=None, ge=1, le=12, description="可选：指定每章小节数")
    auto_start: bool = Field(default=False, description="大纲生成后是否自动启动逐节撰写")
    run_in_background: bool = Field(default=False, description="是否异步在后台生成大纲")


class WorkshopSectionUpdateIn(BaseModel):
    """单节提纲或正文手动修订请求契约。"""

    chapter_index: int | None = Field(default=None, ge=1, le=200, description="章序号")
    chapter_title: str | None = Field(default=None, min_length=1, max_length=255, description="章标题")
    title: str | None = Field(default=None, min_length=1, max_length=255, description="小节标题")
    outline_points: list[str] | None = Field(default=None, description="本节提纲要点")
    target_words: int | None = Field(default=None, ge=300, le=30000, description="目标字数")
    state: WorkshopSectionState | None = Field(default=None, description="可选显式状态（如 skipped / pending）")
    content_markdown: str | None = Field(default=None, description="手动修订的小节正文 Markdown")
