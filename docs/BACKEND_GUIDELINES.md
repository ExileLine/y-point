# Y-Point-x 后端编码规范

> 适用范围：服务端 Python 代码，包括 `app/`、`migrations/`、`tests/`、`scripts/` 等目录（基于 Python 3.11+、FastAPI、SQLAlchemy 2.0、Pydantic v2 及 Ruff）。
> 前端规范见 [FRONTEND_GUIDELINES.md](FRONTEND_GUIDELINES.md)。

## 目录

1. [项目结构与领域划分](#1-项目结构与领域划分)
2. [命名与类型注解（PEP 8 & PEP 484）](#2-命名与类型注解pep-8--pep-484)
3. [导入规范与文件头](#3-导入规范与文件头)
4. [配置参数](#4-配置参数)
5. [数据模型与迁移](#5-数据模型与迁移)
6. [Schema 与接口契约](#6-schema-与接口契约)
7. [路由与服务层边界](#7-路由与服务层边界)
8. [业务枚举](#8-业务枚举)
9. [异常、日志与异步编程](#9-异常日志与异步编程)
10. [文档字符串与注释（PEP 257）](#10-文档字符串与注释pep-257)
11. [代码排版与自动化检查](#11-代码排版与自动化检查)
12. [测试规范](#12-测试规范)

---

## 1. 项目结构与领域划分

### 1.1 整体分层架构

采用“**路由层（API） → 服务层（Service） → 模型层（Model）**”三层架构，严禁跨层逆向调用（如 Service 层直接依赖 FastAPI 的 `Request` 对象，或 Model 层调用 Service 层）：

```text
app/
├── api/            # 路由层：参数解析、依赖注入、权限校验、响应封装
├── core/           # 核心基础设施：配置(config)、枚举(enums)、异常、安全、日志
├── models/         # ORM 模型层：按业务领域分子目录
├── schemas/        # Pydantic 契约层：按业务领域分子目录
├── services/       # 业务逻辑层：事务控制、复杂查询、第三方交互
├── scheduler/      # 定时任务
└── workflows/      # 独立工作流（如 LangGraph）
```

### 1.2 核心业务领域命名

新增模型、Schema、枚举及服务模块时，优先归入以下标准领域目录（统一使用小写复数或约定俗成名称）：

- `agents`（智能体配置与目录）
- `sessions`（会话与上下文）
- `runs`（运行实例、执行记录、模型调用与审批）
- `tools`（工具定义与调用）
- `knowledge`（知识库与文档）
- `skills`（技能工作区）
- `system`（系统管理、用户、权限与审计）

---

## 2. 命名与类型注解（PEP 8 & PEP 484）

### 2.1 命名规范（PEP 8）

| 代码元素 | 命名风格 | 示例 | 说明 |
| :--- | :--- | :--- | :--- |
| 模块 / 包 | `snake_case`（全小写+下划线） | `agent_run.py` | 简短、语义明确 |
| 类 / 异常 / 枚举 | `CapWords`（大驼峰） | `AgentSession`, `CustomException` | 异常类建议以 `Error` 或 `Exception` 结尾 |
| 函数 / 方法 / 变量 | `snake_case` | `get_active_session()`, `run_id` | 动词开头命名函数，名词命名变量 |
| 常量 | `UPPER_SNAKE_CASE`（全大写） | `RUNTIME_RECURSION_LIMIT` | 模块级配置或固定阈值 |
| 私有属性 / 方法 | `_leading_underscore`（单下划线前缀） | `_build_query()` | 仅限模块或类内部使用 |
| Schema 契约后缀 | `In` / `Out` / `Update` / `Query` | `SessionRunCreateIn`, `RunOut` | 明确区分输入、输出与查询参数 |

### 2.2 静态类型注解（PEP 484 / PEP 604）

- **强制类型标注**：所有公共函数、方法签名（参数与返回值）及类属性必须编写完整类型注解；无返回值显式标注 `-> None`。
- **现代类型语法（PEP 604 & PEP 585）**：统一使用内置泛型与联合运算符，禁止再从 `typing` 导入 `List`、`Dict`、`Tuple`、`Set`、`Optional`、`Union`：

```python
# 推荐（Python 3.10+ 标准）
def fetch_items(ids: list[int], tag: str | None = None) -> dict[str, Any]:
    ...


# 禁止（旧版写法）
from typing import Dict, List, Optional


def fetch_items(ids: List[int], tag: Optional[str] = None) -> Dict[str, Any]:
    ...
```

---

## 3. 导入规范与文件头

### 3.1 文件头

Python 3 默认源码编码为 UTF-8（PEP 3120），无需再写 `# -*- coding: utf-8 -*-`。新建文件时统一使用精简头信息（多人协作时 `@Author` 填写实际创建者，或由 Git 历史追踪）：

```python
# @Time    : YYYY-MM-DD HH:MM:SS
# @Author  : <创建者>
# @File    : 文件名.py
```

### 3.2 导入顺序与规范（PEP 8 / isort）

- **分组顺序**：严格分为三组，组间空一行，组内按字母序排列（由 Ruff 自动维护）：
  1. Python 标准库（`import os`, `from pathlib import Path`）
  2. 第三方库（`from fastapi import Depends`, `from sqlalchemy import String`）
  3. 本项目内模块（`from app.core.enums import RunState`）
- **绝对导入优先**：项目内一律使用以 `app.` 开头的绝对导入，禁止使用多层级相对导入（如 `from ...models import X`）。
- **延迟导入**：应用内导入默认写在文件头。确需在函数内或条件分支中导入 `app` 模块以打破循环依赖时，在上一行写 `# 延迟导入：原因`。
- **私有符号隔离**：禁止从其他模块导入以下划线开头的名称；需要跨模块复用时改为公开名称（在本模块内使用 `as _别名` 重命名不受限）。以上规则由 `scripts/check_app_imports.py` 在 CI 中检查。

---

## 4. 配置参数

**配置参数按前缀分组顺序追加。**

- 在 `app/core/config.py` 的 `BaseConfig` 新增配置参数时，沿用已有配置顺序：相同前缀的参数集中写在对应配置组内，并在该组末尾依次追加。
- 新增前缀的配置组接在配置声明区末尾、校验器（`field_validator`）与属性方法（`@property`）之前。
- 不得随意插入类开头、打散既有分组或搬动无关配置；保留人工已整理的配置顺序。
- 敏感配置（密钥、数据库密码、第三方 Token）不得硬编码默认值，必须通过环境变量注入。

---

## 5. 数据模型与迁移

### 5.1 表与字段注释

每张新表和每个新增字段都写中文 `comment`；沿用 `CustomBaseModel` 风格，并在 Alembic 迁移中同步表和字段注释。

### 5.2 模型定义统一布局

- 持久化业务模型继承 `CustomBaseModel`。
- 类文档字符串（如有）之后，依次紧邻声明 `__table_name__` 和 `__table_args__`。
- `__table_name__` 必须显式填写不带统一 `yp_` 前缀的表名后缀，由基类添加前缀，不依赖类名推导。
- `__table_args__` 统一使用多行元组：索引、唯一约束等放在前面，包含中文表注释的配置字典放在最后并保留尾逗号；仅有表注释时也使用单元素元组。
- 必要的 `__enable_auto_id__`、`__enable_audit_columns__` 等模型开关放在表配置之后、字段之前，并分别用空行分隔。
- 表配置块（及开关）结束后空一行再定义字段，字段使用 SQLAlchemy 2.0 风格的 `Mapped[...] = mapped_column(...)`。
- 格式整理保留既有索引、约束和字段语义，不因示例使用 `Index` 而替换已有 `UniqueConstraint`。

模型定义示例：

```python
class Admin(CustomBaseModel):
    """系统管理员模型。"""

    __table_name__ = "admin"
    __table_args__ = (
        Index("uq_yp_admin_username", "username", unique=True),
        Index("uq_yp_admin_mail", "mail", unique=True),
        {
            "comment": "用户表",
        },
    )

    username: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="用户名")
    # 其余字段按同样格式定义。
```

### 5.3 关联关系与数据库约束

- 一对多、多对多的关联只保存关联 ID 或关联表记录，**不设置数据库级外键约束（ForeignKey）**；业务层负责关联存在性、权限与级联清理校验。
- 高频查询条件（如 `user_id`、`session_id`、`status`、`created_at`）必须建立合理索引，避免全表扫描。

### 5.4 ORM 模型目录与 Alembic 迁移

- `app/models/` 顶层保留 `__init__.py` 和 `base.py`。业务模型放入 `app/models/<领域>/<模型文件>.py`（领域名见第 1.2 节）。定时任务和独立工作流分别放在 `scheduler` 和 `workflows`。
- 按表记录的业务状态确定归属（如 `AgentSession` 属于 `sessions`，`AgentRun` 属于 `runs`）。调用方从定义模型的文件导入：`from app.models.runs.agent_run import AgentRun`。
- 新增 ORM 模型时，必须在 `app/models/__init__.py` 显式导入并更新 `__all__`，确保 Alembic 执行 `import app.models` 时能自动探测元数据。领域包的 `__init__.py` 保持轻量。
- 移动模型文件时同步更新历史迁移里的 Python 导入，保留迁移执行逻辑。每次生成迁移脚本后，必须人工审查 `upgrade()` 与 `downgrade()` 逻辑，并用 `alembic upgrade head` 和 `alembic check` 核对。

---

## 6. Schema 与接口契约

- 每个 Schema 字段都用 `Field` 提供中文 `description` 和与字段类型、约束一致的 `examples`，供 OpenAPI 文档展示。
- 严格校验边界：字符串字段按需指定 `min_length` / `max_length`，数值字段指定 `ge` / `le`，避免无限制大文本或非法数值穿透到数据库。
- `model_config` 仅在需要额外校验或对象转换（如 `ConfigDict(from_attributes=True)`）时配置。
- 业务请求和响应放入 `app/schemas/<领域>/<契约文件>.py`，按 API 契约的业务归属命名。例如 `SessionRunCreateIn` 由会话接口接收，放在 `sessions/agent_session.py`，`RunOut` 放在 `runs/run.py`。
- 顶层保留 `__init__.py`、通用字段和分页契约 `common.py` 与 `pagination.py`，以及 Agent 与供应商共用的 `runtime_limits.py`。调用方直接从契约定义文件导入。
- 移动 Schema 时对比生成的 OpenAPI，包括组件名、字段和 `$ref`。`scripts/check_app_imports.py` 在 CI 检查模型和 Schema 的顶层文件布局。

| 示例 | 调整前 | 调整后 |
| :--- | :--- | :--- |
| 查找 Run 持久化定义 | `app/models/agent_run.py` | `app/models/runs/agent_run.py`，可在同目录找到 Run 事件、消息和审批模型 |
| 查找会话创建 Run 的请求结构 | `app/schemas/agent_session.py` | `app/schemas/sessions/agent_session.py`，和会话创建、分支及消息响应契约一起维护 |

---

## 7. 路由与服务层边界

- 每个新路由写中文 `summary`、明确指定 `response_model`（如适用）和中文函数文档字符串。
- 成功响应统一使用 `api_response`，业务异常统一抛出 `CustomException`，保持 HTTP 状态码和业务码语义一致。
- 路由优先使用 `GET`、`POST`、`PUT`、`DELETE`；仅在明确的业务场景需要 `PATCH` 等其他方法时使用，并在文档字符串中说明原因。
- **职责严格隔离**：路由层只做参数转换、依赖注入和响应封装；复杂查询与事务控制放在 `app/services/<领域>/` 下（如 `agents/agent_catalog.py`）。**路由函数中严禁直接调用 `commit`、`rollback`、`refresh` 或 `flush`。**

---

## 8. 业务枚举

**有限业务取值必须使用统一枚举。**

- 跨模块复用的类型、状态、角色、可见性、能力、策略等，在 `app/core/enums/<领域>.py` 中定义，字符串值继承 `enum.StrEnum`（Python 3.11+ 标准）。
- 按枚举描述的业务对象确定归属，优先复用现有领域文件（如 `RunState` 放在 `run.py`）。独立领域需要新增文件时，沿用小写下划线命名。
- 调用方统一从 `app.core.enums` 导入，例如 `from app.core.enums import RunState`。新增公开枚举时，在 `app/core/enums/__init__.py` 从所属领域文件显式导入，并同步更新 `__all__`。
- Schema 类型与默认值、服务分支、授权判断、状态转换及 ORM 默认值引用枚举成员，禁止新增 `kind == "mcp"`、`visibility == "public"` 等散落的魔法字符串（Magic String）。
- 新增取值先修改枚举及对应验证/分支，再补兼容性验证。
- 不同业务领域即使值相同（如 Run 和 ToolInvocation 的 `running`）也分别建模，避免耦合。
- 数据库继续保存既有字符串，JSON 对外值保持兼容，不为枚举抽取修改历史迁移。
- 第三方协议键、任意用户内容、错误说明及文档示例不机械替换成业务枚举。

---

## 9. 异常、日志与异步编程

### 9.1 异常处理规范

- **禁止裸捕获**：严禁使用裸 `except:` 或宽泛的 `except Exception: pass` 吞掉异常。捕获具体异常类型，若需兜底捕获必须记录完整堆栈。
- **异常链保留**：重新抛出自定义异常时，使用 `raise CustomException(...) from exc` 保留原始根因（PEP 3134）。
- **外部调用超时与重试**：调用 LLM API、第三方 HTTP 服务或向量库时，必须显式设置连接与读取超时（`timeout`），禁止无限期挂起。

### 9.2 结构化日志规范

- 禁止在业务代码中遗留 `print()` 调试语句，统一使用项目封装的 `logger`。
- 日志级别语义清晰：`DEBUG`（开发细节）、`INFO`（关键业务节点，如任务启动/完成）、`WARNING`（可恢复异常或降级）、`ERROR`（业务失败或未预期异常）。
- **日志脱敏**：严禁在日志中打印用户明文密码、API Key、Token 及敏感个人隐私数据；关键链路日志需携带 `request_id`、`session_id` 或 `run_id` 便于追踪。

### 9.3 异步编程红线（Asyncio）

- **严禁在 `async def` 协程中执行同步阻塞操作**：如同步 `requests.get()`、`time.sleep()`、大文件同步读写或 CPU 密集型计算。必须使用 `httpx.AsyncClient`、`asyncio.sleep()`、异步文件库，或通过 `asyncio.to_thread()` 卸载到线程池。

---

## 10. 文档字符串与注释（PEP 257）

- **模块与类**：每个公开模块和类都应有简洁的中文文档字符串说明职责。
- **函数与方法**：每个新定义的函数（含异步函数、方法、迁移和测试函数）写中文文档字符串。单行简短说明用 `"""一句话说明用途。"""`；复杂函数使用 Google 风格补全 `Args`、`Returns` 与 `Raises`：

```python
async def create_agent_run(session_id: str, payload: SessionRunCreateIn) -> RunOut:
    """为指定会话创建新的执行实例。

    Args:
        session_id: 目标会话唯一标识。
        payload: 运行创建请求参数。

    Returns:
        创建完成后的运行实例响应对象。

    Raises:
        CustomException: 当会话不存在或当前状态不允许创建新运行时抛出。
    """
```

- **注释原则**：注释应解释 **“为什么这么做（Why）”** 而非复述代码表面在 **“做什么（What）”**。优先使用中文；仅在专业术语、协议字段、工具指令（如 `# noqa`、`# type: ignore`）时使用英文。

---

## 11. 代码排版与自动化检查

### 11.1 单行长度

- Python 代码以 **160 字符**为单行上限：能在一行写完的函数签名或表达式不拆行。
- 超过上限时按参数、调用或结构边界换行，保持一致的缩进与清晰的括号层级，避免反斜杠 `\` 续行。
- 项目 `pyproject.toml` 中的 Ruff `line-length = 160` 与本规范保持一致。

### 11.2 换行后同层参数或元素必须逐项独占一行

- **适用结构**：函数/异步函数定义、函数或方法调用、类的继承/关键字参数，以及列表、元组、集合、字典、分组导入等。
- **基本规则**：只要括号内已经换行，就必须在左括号后换行，将该层每个完整参数、元素或键值项分别放在独立行，右括号独占一行；不得将多个同层项目挤在同一行。
- **嵌套结构分别判断**：内部能在 160 字符内单行写完时可保持单行；内部发生换行时也必须逐项展开。
- **推导式**：列表/集合/字典推导式等单个表达式按其语法结构换行，不将其子句误当成多个参数。
- **尾逗号**：多行结构在语法允许时**必须保留尾逗号**（Magic Trailing Comma），确保格式化器保持多行展开且减少后续 Git Diff 冲突。
- **单行结构**：仍可保留多个参数或元素；非空字典遵循 [11.3](#113-非空字典字面量必须换行) 的强制多行规则。

换行排版示例：

```python
# 单行在 160 字符以内时可保留。
def func(a: int, b: int, c: int) -> None:
    """示例：单行签名无须拆分。"""
    return


# 发生换行后，每个完整参数独占一行，且末尾保留逗号。
RUNTIME_RECURSION_LIMIT: int = Field(
    default=9999,
    ge=1,
    description="每次运行或恢复的 LangGraph 最大图步数，非时间限制",
    examples=[9999],
)

func(
    1,
    2,
    3,
)

list1 = [
    1,
    2,
    3,
]
```

### 11.3 非空字典字面量必须换行

- 左花括号后换行，每个键值项独占一行，末尾保留逗号，右花括号独占一行；空字典仍可写为 `{}`。
- 这条规则优先于“能在一行写完的表达式不拆行”。

### 11.4 `return` 中的函数调用

- 按完整参数换行：能在一行写完时写成 `return f1(v1=1, v2=2)`。
- 需要换行时，左括号后换行、每个参数独占一行、右括号独占一行；不能把多个参数挤在同一行，也不将本可单行写完的调用拆行。
- 参数值自身需要换行时，保持其内部结构的独立缩进。

字典与返回调用排版示例：

```python
d = {
    "a": 1,
    "b": 2,
}


def a() -> int:
    """返回简短调用的结果。"""
    return f1(v1=1, v2=2)


def b() -> int:
    """返回需要换行的调用结果。"""
    return f1(
        v1=long_value_1,
        v2=long_value_2,
    )
```

### 11.5 `pyproject.toml` 推荐配套配置

为减少人工对齐负担，建议在 `pyproject.toml` 中配置 Ruff 自动执行上述绝大部分规则：

```toml
[tool.ruff]
line-length = 160
target-version = "py311"

[tool.ruff.lint]
select = [
    "E",     # pycodestyle errors
    "W",     # pycodestyle warnings
    "F",     # pyflakes
    "I",     # isort (导入排序)
    "UP",    # pyupgrade (自动升级为 PEP 604/585 现代语法)
    "B",     # flake8-bugbear (常见潜在 Bug 检查)
    "ASYNC", # flake8-async (异步阻塞反模式检查)
]

[tool.ruff.format]
quote-style = "double"
indent-style = "space"
skip-magic-trailing-comma = false  # 尊重尾逗号，保持多行展开
```

---

## 12. 测试规范

- **目录镜像**：`tests/` 目录结构与 `app/` 保持镜像对应（如 `tests/services/runs/test_agent_run.py`），测试文件统一以 `test_` 开头。
- **异步测试**：统一使用 `pytest` 及 `pytest-asyncio`，异步测试函数明确编写中文文档字符串说明测试场景。
- **外部依赖隔离**：单元测试中涉及外部大模型调用、第三方 API、消息队列时，必须使用 `unittest.mock` 或 `pytest-mock` 进行 Mock，保证测试可离线、快速、幂等执行。
- **提交前自检**：提交代码前本地需通过 `ruff check .`、`ruff format --check .`、`python scripts/check_app_imports.py` 及 `pytest`。