# Y-Point 后端编码规范

> 适用范围：服务端 Python 代码，包括 `app/`、`migrations/`、`tests/`、`scripts/` 等目录。
> 前端规范见 [FRONTEND_GUIDELINES.md](FRONTEND_GUIDELINES.md)。

## 目录

1. [文件头](#1-文件头)
2. [配置参数](#2-配置参数)
3. [数据模型与迁移](#3-数据模型与迁移)
4. [Schema](#4-schema)
5. [路由](#5-路由)
6. [业务枚举](#6-业务枚举)
7. [文档字符串与注释](#7-文档字符串与注释)
8. [代码排版](#8-代码排版)
9. [服务模块组织](#9-服务模块组织)

---

## 1. 文件头

每个新建的 Python 文件开头依次写 UTF-8 编码声明、创建时的实时本地时间、作者 `yangyuexiong` 和文件名：

```python
# -*- coding: utf-8 -*-
# @Time    : YYYY-MM-DD HH:MM:SS
# @Author  : yangyuexiong
# @File    : 文件名.py
```

---

## 2. 配置参数

**配置参数按前缀分组顺序追加。**

- 在 `app/core/config.py` 的 `BaseConfig` 新增配置参数时，沿用已有配置顺序：相同前缀的参数集中写在对应配置组内，并在该组末尾依次追加。
- 新增前缀的配置组接在配置声明区末尾、校验器与属性方法之前。
- 不得随意插入类开头、打散既有分组或搬动无关配置；保留人工已整理的配置顺序。

---

## 3. 数据模型与迁移

### 3.1 表与字段注释

每张新表和每个新增字段都写中文 `comment`；沿用 `CustomBaseModel` 风格，并在 Alembic 迁移中同步表和字段注释。

### 3.2 模型定义统一布局

- 持久化业务模型继承 `CustomBaseModel`。
- 类文档字符串（如有）之后，依次紧邻声明 `__table_name__` 和 `__table_args__`。
- `__table_name__` 必须显式填写不带统一 `yp_` 前缀的表名后缀，由基类添加前缀，不依赖类名推导。
- `__table_args__` 统一使用多行元组：索引、唯一约束等放在前面，包含中文表注释的配置字典放在最后并保留尾逗号；仅有表注释时也使用单元素元组。
- 表配置块结束后空一行再定义字段，字段使用 `Mapped[...] = mapped_column(...)`。
- 必要的 `__enable_auto_id__`、`__enable_audit_columns__` 等模型开关放在表配置之后、字段之前，并分别用空行分隔。
- 格式整理保留既有索引、约束和字段语义，不因示例使用 `Index` 而替换已有 `UniqueConstraint`。

模型定义示例：

```python
class Admin(CustomBaseModel):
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

### 3.3 关联关系

一对多、多对多的关联只保存关联 ID 或关联表记录，不设置数据库外键约束；业务层负责关联存在性、权限与清理校验。

### 3.4 ORM 模型目录

- `app/models/` 顶层保留 `__init__.py` 和 `base.py`。业务模型放入 `app/models/<领域>/<模型文件>.py`，优先沿用第 9 节中的领域名称。定时任务和独立工作流分别放在 `scheduler` 和 `workflows`。
- 按表记录的业务状态确定归属。比如 `AgentSession` 属于 `sessions`，`AgentRun` 和 `ModelCallRecord` 属于 `runs`。调用方从定义模型的文件导入，如 `from app.models.runs.agent_run import AgentRun`。
- 新增 ORM 模型时，在 `app/models/__init__.py` 显式导入并更新 `__all__`，确保 Alembic 和应用数据库入口执行 `import app.models` 时能够注册模型。领域包的 `__init__.py` 保持轻量。
- 移动模型文件时同步更新历史迁移里的 Python 导入，保留迁移执行逻辑。用 `alembic upgrade head` 和 `alembic check` 核对迁移与 ORM 元数据。

---

## 4. Schema

- 每个 Schema 字段都用 `Field` 提供中文 `description` 和与字段类型、约束一致的 `examples`，供 OpenAPI 文档展示。
- `model_config` 仅在需要额外校验或对象转换等行为时配置。
- 业务请求和响应放入 `app/schemas/<领域>/<契约文件>.py`，按 API 契约的业务归属命名。例如 `SessionRunCreateIn` 由会话接口接收，放在 `sessions/agent_session.py`，`RunOut` 放在 `runs/run.py`。
- 顶层保留 `__init__.py`、通用字段和分页契约 `common.py` 与 `pagination.py`，以及 Agent 与供应商共用的 `runtime_limits.py`。调用方直接从契约定义文件导入。
- 移动 Schema 时对比生成的 OpenAPI，包括组件名、字段和 `$ref`。`scripts/check_app_imports.py` 在 CI 检查模型和 Schema 的顶层文件布局。

| 示例 | 调整前 | 调整后 |
| --- | --- | --- |
| 查找 Run 持久化定义 | `app/models/agent_run.py` | `app/models/runs/agent_run.py`，可在同目录找到 Run 事件、消息和审批模型 |
| 查找会话创建 Run 的请求结构 | `app/schemas/agent_session.py` | `app/schemas/sessions/agent_session.py`，和会话创建、分支及消息响应契约一起维护 |

---

## 5. 路由

- 每个新路由写中文 `summary` 和中文函数文档字符串。
- 成功响应使用 `api_response`，业务异常使用 `CustomException`，并保持 HTTP 状态和业务码语义一致。
- 路由优先使用 `GET`、`POST`、`PUT`、`DELETE`；只有明确的业务场景需要其他 HTTP 方法时才使用，并记录原因。
- 路由只做参数转换、依赖注入和响应，查询与事务放在 `app/services` 下所属领域的模块中（如 `agents/agent_catalog.py`、`knowledge/knowledge_management.py`、`skills/skill_workspace.py`），路由中不直接 `commit`、`rollback`、`refresh` 或 `flush`。

---

## 6. 业务枚举

**有限业务取值必须使用统一枚举。**

- 跨模块复用的类型、状态、角色、可见性、能力、策略等，在 `app/core/enums/<领域>.py` 中定义，字符串值使用 `StrEnum`。
- 按枚举描述的业务对象确定归属，优先复用现有领域文件。例如 `RunState` 放在 `run.py`，`ToolInvocationState` 放在 `tool.py`，`SessionApprovalMode` 放在 `session.py`。独立领域需要新增文件时，沿用现有的小写下划线命名。
- 调用方统一从 `app.core.enums` 导入，例如 `from app.core.enums import RunState`。新增公开枚举时，在 `app/core/enums/__init__.py` 从所属领域文件显式导入，并同步更新 `__all__`。
- Schema 类型与默认值、服务分支、授权判断、状态转换及 ORM 默认值引用枚举成员，禁止新增 `kind == "mcp"`、`visibility == "public"` 等散落的业务字符串。
- 新增取值先修改枚举及对应验证/分支，再补兼容性验证。
- 不同业务领域即使值相同（如 Run 和 ToolInvocation 的 `running`）也分别建模。
- 数据库继续保存既有字符串，JSON 对外值保持兼容，不为枚举抽取改历史迁移。
- 第三方协议键、任意用户内容、错误说明及文档示例不机械替换成业务枚举。

---

## 7. 文档字符串与注释

- 每个新定义的函数（含异步函数、方法、迁移和测试函数）写中文文档字符串，说明用途，并按需说明参数和返回值。
- 代码中使用注释时优先使用中文；仅在术语、协议、工具要求等特殊情况下使用其他语言。
- 应用内导入默认写在文件头。确需在函数内或条件分支中导入 `app` 模块以打破循环依赖时，在上一行写 `# 延迟导入：原因`。
- 不从其他模块导入以下划线开头的名称；需要跨模块复用时改为公开名称。导入公开名称后用 `as _别名` 在本模块内重命名不受限。以上两条由 `scripts/check_app_imports.py` 在 CI 中检查。

---

## 8. 代码排版

### 8.1 单行长度

- Python 代码以 160 字符为单行上限：能在一行写完的函数签名或表达式不拆行。
- 超过上限时按参数、调用或结构边界换行，保持一致的缩进与清晰的括号层级，避免悬挂式续行。
- 项目 `pyproject.toml` 中的 Ruff `line-length` 与本规范保持一致。

### 8.2 换行后同层参数或元素必须逐项独占一行

- **适用结构**：函数/异步函数定义、函数或方法调用、类的继承/关键字参数，以及列表、元组、集合、字典、分组导入等。
- **基本规则**：只要括号内已经换行，就必须在左括号后换行，将该层每个完整参数、元素或键值项分别放在独立行，右括号独占一行；不得将多个同层项目挤在同一行。
- **嵌套结构分别判断**：内部能在 160 字符内单行写完时可保持单行；内部发生换行时也必须逐项展开。
- **推导式**：列表/集合/字典推导式等单个表达式按其语法结构换行，不将其子句误当成多个参数。
- **尾逗号**：多行结构在语法允许时保留尾逗号，避免格式化器重新合并。
- **单行结构**：仍可保留多个参数或元素；非空字典遵循 [8.3](#83-非空字典字面量必须换行) 的强制多行规则。

换行排版示例：

```python
# 单行在 160 字符以内时可保留。
def func(a, b, c):
    """示例：单行签名无须拆分。"""
    return


# 发生换行后，每个完整参数独占一行。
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

dict1 = {
    "a": 1,
    "b": 2,
}
```

### 8.3 非空字典字面量必须换行

- 左花括号后换行，每个键值项独占一行，右花括号独占一行；空字典仍可写为 `{}`。
- 这条规则优先于“能在一行写完的表达式不拆行”。

### 8.4 `return` 中的函数调用

- 按完整参数换行：能在一行写完时写成 `return f1(v1=1, v2=2)`。
- 需要换行时，左括号后换行、每个参数独占一行、右括号独占一行；不能把多个参数挤在同一行，也不将本可单行写完的调用拆行。
- 参数值自身需要换行时，保持其内部结构的独立缩进。

字典与返回调用排版示例：

```python
d = {
    "a": 1,
    "b": 2,
}

def a():
    """返回简短调用的结果。"""
    return f1(v1=1, v2=2)

def b():
    """返回需要换行的调用结果。"""
    return f1(
        v1=long_value_1,
        v2=long_value_2,
    )
```

---

## 9. 服务模块组织

- `app/services/` 顶层只保留 `__init__.py` 和领域子包。新增服务文件按其负责的业务状态、规则或协议放入现有子包。新领域有独立、可描述的职责时，使用小写下划线命名创建子包，并在下表登记职责。
- 每个领域子包通过 `__init__.py` 声明用途。将实现放在具体文件中，调用方直接从所属子包导入公开符号，例如 `from app.services.runs.run_manager import create_run`。领域包的 `__init__.py` 保持轻量，避免导入或初始化其他领域的实现。
- 跨领域操作调用负责该业务规则的模块。例如，会话提交由 `sessions` 处理，创建 Run 交给 `runs`，附件读取交给 `artifacts`。导入保持 `.importlinter` 定义的 API、服务和基础层方向，并遵守第 7 节的私有符号和延迟导入约定。
- 移动文件时同步检查 API、Worker、CLI、历史迁移、脚本、测试补丁目标和子进程模块入口。运行 `python scripts/check_app_imports.py` 与受影响路径的回归测试。CI 会检查 `app/services/` 顶层的 Python 文件布局。

| 领域子包 | 职责 |
| --- | --- |
| `ag_ui` | AG-UI 协议的提交、历史和事件投影 |
| `agents` | 智能体目录、版本、访问和资源绑定 |
| `artifacts` | 产物、消息附件、预览、文本提取和存储 |
| `identity` | 账户、认证和审计 |
| `knowledge` | 知识库、文档解析、索引、检索和引用 |
| `mcp` | MCP 连接、认证、协议会话和工具发现 |
| `memory` | 个人记忆的提炼、向量任务和检索 |
| `models` | 模型与供应商目录、能力探测、客户端适配和请求重试 |
| `runs` | Run 生命周期、执行调度、模型调用、事件和运行时检查点 |
| `sessions` | 对话会话、消息提交、分支和会话级审批 |
| `skills` | Skill 工作区、版本发布、资源和运行时挂载 |
| `tools` | 工具注册、调用、脚本沙箱、试运行和执行资源 |
| `workspace` | 工作区对话、路由、派发、轮次协调和额度 |
