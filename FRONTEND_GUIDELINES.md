# Y-Point 前端设计规范

> 适用范围：`web/` 下的全部页面、组件与样式（React 18 + TypeScript + Ant Design 5 + Vite）。
> 基线：`main@d6defe8`（2026-12-05）。本文规则来自现有实现、[`frontend-redesign-plan.md`](frontend-redesign-plan.md) §7–§9、§15 和 `docs/web-*` 系列文档。
>
> **用法**
> - 新增和修改的代码都必须遵守“必须”条款；
> - 存量代码中与本文不一致的地方列在 §16。顺手改到时一并收敛，不要求为此单独大改；
> - 本文与 `docs/web-component-guidelines.md`、`docs/web-layout-spec.md`、`docs/web-design-brief.md` 冲突时，以本文为准。上述文档继续作为页面级说明保留。

---

## 0. 文档关系

| 文档 | 定位 | 状态 |
| --- | --- | --- |
| **本文** | 前端设计与编码的统一规范 | 现行 |
| [`web/src/styles/design-tokens.css`](web/src/styles/design-tokens.css) | Token 的唯一来源 | 现行 |
| [`web/src/ThemeProvider.tsx`](web/src/ThemeProvider.tsx) | Token → Ant Design 主题的唯一映射 | 现行 |
| [`docs/web-layout-spec.md`](docs/web-layout-spec.md)、[`docs/web-component-guidelines.md`](docs/web-component-guidelines.md)、[`docs/web-design-brief.md`](docs/web-design-brief.md) | 布局、组件、页面层级的专题说明 | 现行，细节服从本文 |
| `docs/web-agent-page.md` 等页面文档 | 单页面的功能与交互说明 | 现行 |
| [`docs/web-design-tokens.css`](docs/web-design-tokens.css) | 早期 Token 草稿，文件头写着“与源码同步”，但取值已与源码不一致（如主色 `#1769e8` 与 `#175dcd`） | **已过期，不得引用**，见 §16 |
| `y-point-web-reference-standards.md` | 早期参照 Octop 重建前端时的任务提示词 | 历史材料，不作为规范 |

---

## 1. 设计原则

1. **让用户始终看得到正在操作哪个对象、影响哪个范围。** 页头显示资源名、所属范围、版本和主操作；进入详情后能按原上下文返回。
2. **按任务决定密度。** 目录页和 Trace 提高行密度；对话区留足阅读宽度（正文列上限 `--yp-message-max-width` 760 px）。
3. **工作面平整。** 信息靠标题、留白和细分隔线分组。普通列表和面板不加阴影，只有菜单和浮层使用阴影。不做卡片套卡片。
4. **状态如实。** 状态由服务端返回的枚举决定，前端只负责展示。加载失败不能显示成“没有数据”，未知值显示为“未知”。
5. **品牌克制。** 蓝色只用于主操作、当前选择和键盘焦点；橙色只用于品牌标记或需要处理的警告。不使用装饰性图表或指标占位。
6. **前端限制不等于鉴权。** 隐藏或禁用按钮只是体验优化，权限、版本和配额一律以服务端校验为准。

---

## 2. 技术栈与目录

### 2.1 依赖

| 用途 | 选型 | 规则 |
| --- | --- | --- |
| UI 组件 | `antd` 5 | 表格、表单、分页、抽屉、弹窗、通知等一律用 Ant Design，不自造同类组件 |
| 图标 | `lucide-react` | 不引入其他图标库，也不使用 `@ant-design/icons` |
| 路由 | `react-router-dom` 7 | 页面统一在 `layout/app-routes.tsx` 中注册并懒加载 |
| Markdown | `react-markdown` + `remark-gfm` + `rehype-highlight` | 统一经 `components/MessageContent.tsx` 渲染 |
| 协议 | `@ag-ui/core`、`eventsource-parser` | 统一经 `ag-ui.ts` 处理，页面不直接解析 SSE |
| 浏览器回归 | `playwright` | 脚本放在 `web/scripts/verify-*.mjs` |

新增运行时依赖前，先确认现有依赖无法满足需求，并在 PR 中写明理由和打包体积变化（`npm run build` 的入口 JS 大小）。

### 2.2 目录与命名

```
web/src/
├── App.tsx / main.tsx / ThemeProvider.tsx   入口、登录态、主题
├── layout/            AppShell、路由表（app-routes.tsx）、页面位置与返回
├── components/        跨页面复用的组件（消息、Run 检查、资源页骨架等）
├── hooks/             通用 Hook（useResourceQuery、useDirectoryParams、useMediaMatch）
├── agents/ knowledge/ runs/ workflows/   按领域拆分的页面子模块
├── styles/            design-tokens.css、app.css 和各页面样式
├── api.ts             HTTP 封装与核心接口
└── *-api.ts           按领域拆分的接口（knowledge-api.ts、memory-api.ts 等）
```

| 对象 | 命名 | 示例 |
| --- | --- | --- |
| 页面、组件文件 | PascalCase `.tsx`，与默认导出同名 | `AgentStudio.tsx`、`RunStatus.tsx` |
| Hook | `useXxx.ts` | `useResourceQuery.ts` |
| 工具与数据模块 | kebab-case `.ts` | `run-view.ts`、`chat-format.ts` |
| 接口模块 | `<领域>-api.ts` | `workflow-api.ts` |
| 样式文件 | kebab-case `.css`，与页面或组件对应 | `agent-studio.css` |
| CSS 类名 | kebab-case，以所属模块作前缀 | `.studio-editor`、`.trace-status`、`.resource-card` |

- 一个领域的页面超过一个文件时，放进对应的领域目录（参照 `agents/`、`runs/`）。
- 只被一个页面使用的组件放在该页面的领域目录；被两个以上页面使用时再提到 `components/`。

---

## 3. 设计 Token

### 3.1 来源与映射

- 所有颜色、字号、间距、圆角、阴影、尺寸、层级、动效都定义在 `styles/design-tokens.css`，变量统一以 `--yp-` 开头。
- 浅色写在 `:root`，深色写在 `:root[data-theme="dark"]`。**新增颜色 Token 时必须同时给出深色值。**
- `ThemeProvider.tsx` 在运行时读取 CSS 变量，映射成 Ant Design 的全局 token 和组件 token。Ant Design 组件的外观只能通过这里调整，不在页面 CSS 中覆盖组件的颜色和尺寸。
- 主题偏好有三种：跟随系统、浅色、深色，保存在 `localStorage` 的 `yp.theme` 中。

### 3.2 颜色

| 类别 | Token | 用途 |
| --- | --- | --- |
| 品牌 | `brand` / `brand-hover` / `brand-soft` / `on-brand` / `accent` | 主操作、链接、选中底色；`accent`（橙）只用于品牌标记 |
| 表面 | `page` / `surface` / `surface-muted` / `overlay` | 画布、工作面、次级面（表头、悬停）、Tooltip 底色 |
| 文字 | `text` / `text-secondary` / `text-muted` | 正文、帮助文字、元数据和占位 |
| 边框 | `border` / `border-subtle` / `control-border` | 面板边框、分隔线、输入框边框 |
| 焦点 | `focus` | 键盘焦点轮廓 |
| 状态 | `success` / `warning` / `error` / `info`，各带 `-bg`、`-border`、`-text` | 状态标签、提示条。文字、浅底、边框分别取值，保证对比度 |
| 中性标签 | `tag-bg` / `tag-border` / `tag-text` | 默认 Tag |
| 模型能力 | `capability-<能力>`，各带 `-bg`、`-border` | 只用于模型能力标签，不得挪作状态色 |
| 代码 | `code-bg` / `code-inline` / `code-text` / `code-keyword` / `code-function` / `code-string` / `code-number` | 代码块与语法高亮 |
| 对话 | `chat-user-bg` / `chat-user-border` | 用户消息气泡 |

**规则**
- 必须按语义取 Token，不能按“看起来颜色接近”取。例如警告文字用 `--yp-color-warning-text`，不用 `--yp-color-accent`。
- 状态不能只靠颜色表达，必须同时有文字或图标。
- 正文对比度至少 4.5∶1，关键控件和焦点轮廓至少 3∶1。新增或调整颜色后，要在浅色和深色下都核对。

### 3.3 字体与字号

| Token | 值 | 用途 |
| --- | --- | --- |
| `--yp-font-family` | Inter + 系统中文字体回退 | 全局正文，不引入新的网络字体 |
| `--yp-font-mono` | 系统等宽字体 | 代码、ID、diff |
| `--yp-font-size-xs` | 12 px | 元数据、导航分组标题 |
| `--yp-font-size-sm` | 13 px | 面包屑、紧凑表格辅助文字 |
| `--yp-font-size-md` | 14 px | 桌面正文（Ant Design `fontSize`） |
| `--yp-font-size-lg` | 16 px | 区块标题；手机正文（ThemeProvider 在 < 768 px 时切换） |
| `--yp-font-size-page-title` | 22 px | 页标题 `h1` |
| `--yp-font-size-message-h1` | 24 px | 消息正文中的一级标题 |
| `--yp-line-height-tight` / `--yp-line-height-body` | 1.3 / 1.6 | 标题 / 正文 |

ID、时间、Token 数和金额使用等宽字体或 `font-variant-numeric: tabular-nums`，便于纵向对齐。

### 3.4 间距、圆角、阴影

- **间距**按 4 px 步进：`--yp-space-1`（4）、`-2`（8）、`-3`（12）、`-4`（16）、`-5`（20）、`-6`（24）、`-8`（32）、`-10`（40）。不使用表外数值。
- **圆角**：`--yp-radius-sm`（4，小标记）、`-md`（6，按钮、输入框）、`-lg`（8，面板、卡片）、`-message`（16，消息气泡）、`-pill`（胶囊）。
- **阴影**只有两档：`--yp-shadow-popover`（浮层、菜单、跳转链接）和 `--yp-shadow-card`（深色主题下为 none）。普通面板和列表不加阴影。
- **边框宽度**用 `--yp-border-width`，焦点轮廓宽度用 `--yp-focus-width`。

### 3.5 尺寸、层级、动效

| 类别 | Token（节选） | 规则 |
| --- | --- | --- |
| 布局尺寸 | `nav-width` 208、`nav-collapsed-width` 56、`mobile-nav-width` 280、`header-height` 48、`content-max-width` 1440、`detail-width` 480、`editor-width` 720、`message-max-width` 760、`chat-rail-width` 264 | 布局宽度必须来自 Token |
| 控件 | `control-height` 36、`touch-target` 44 | 桌面控件高 36 px；手机交互目标至少 44×44 px（ThemeProvider 已在手机上把 `controlHeight` 切到 44） |
| 层级 | `z-header` 10、`z-popup` 1000、`z-skip-link` 2000、`z-chat-jump` 1 | 不写裸 `z-index` 数字。Select、Tooltip 等浮层交给 Ant Design 管理 |
| 动效 | `motion-fast` 120 ms、`motion-normal` 180 ms、`motion-cursor` 1000 ms | 系统开启“减少动态效果”时，ThemeProvider 关闭 Ant Design 动画；自定义动画也要在 `@media (prefers-reduced-motion: reduce)` 中关闭 |

### 3.6 新增 Token 的规则

1. 先在现有 Token 里找语义相符的，确实没有再新增；
2. 命名用 `--yp-<类别>-<语义>`，按语义命名，不按数值或颜色命名（写 `--yp-color-warning-text`，不写 `--yp-orange-700`）；
3. 颜色类必须同时补深色值；
4. 需要影响 Ant Design 组件时，同步在 `ThemeProvider.tsx` 中映射；
5. 只服务单个组件的固定尺寸，也应定义 Token（参照 `--yp-agent-card-min-width`），或者由布局约束（`minmax`、`min()`）计算得出。

---

## 4. 布局与响应式

### 4.1 全局骨架

- 桌面（≥ 768 px）：左侧主导航（展开 208 px、折叠 56 px）+ 顶部栏（48 px，含面包屑和账户菜单）+ 内容区（最大 1440 px，桌面内边距 32 px）。
- 手机（< 768 px）：顶部栏按钮打开左侧导航抽屉（最大 280 px），内容区内边距 12 px。
- 导航分组固定为：工作区、资源、观测、管理（仅管理员）、账户菜单。新增页面必须放进现有分组，并在 `layout/app-routes.tsx` 注册路由、标题和父级；面包屑和导航高亮都由这份路由表生成。
- 页面组件统一用 `React.lazy` 懒加载。

### 4.2 页面类型

| 类型 | 结构 | 示例 |
| --- | --- | --- |
| 资源目录 | `PageHeader`（标题 + 用途说明 + 主操作）→ 工具栏（搜索、筛选、结果数、刷新）→ `ResourceCollection` | Tool、Skill、知识库、Agent 目录 |
| 独立编辑页 | 章节导航 + 单一表单 + 配置摘要，保存状态和版本常驻可见 | Agent Studio、Workflow 编辑器 |
| 对话工作台 | 会话列表 + 独立滚动的消息区 + 输入区，可按需打开运行检查栏 | Playground、Agent 会话、工作区对话 |
| 检查页 | 事件树 / 时间线 + 详情，选中项在各栏之间同步 | Execution Trace |

### 4.3 断点

| 断点 | 行为 |
| --- | --- |
| < 768 px | 手机：导航进抽屉，一屏只显示目录、工作面、检查器中的一个；宽表格改为卡片或摘要行 |
| 768–1279 px | 检查器按需用抽屉打开，空间紧张时折叠目录 |
| ≥ 1280 px | 按可用宽度开放三栏 |

- 新代码只使用 768 和 1280 这两个全局断点。CSS 写 `@media (max-width: 767px)`，JS 用 `useMediaMatch("(max-width: 767px)")`，与 ThemeProvider 保持一致。
- 某个组件确实需要额外断点（例如 Studio 三栏在更窄时收起）时，必须在 CSS 旁注释原因。
- 任何宽度下页面都不能出现整页横向滚动。长表格、代码块只在自身容器内滚动。

### 4.4 抽屉、弹窗与独立页

| 场景 | 选择 |
| --- | --- |
| 跨页面、可分享的视图 | 路由 |
| 同一资源的子视图 | `Tabs` |
| 卡片 / 表格等即时显示模式 | `Segmented` |
| 复杂编辑（多章节、需要版本冲突处理） | 独立路由页 |
| 短编辑、详情、窄屏检查器 | `Drawer`，宽度写 `min(100vw, <Token 值>)` |
| 确认、短任务 | `Modal` 或 `Popconfirm` |

---

## 5. 组件使用约定

### 5.1 Ant Design 组件

| 场景 | 组件与规则 |
| --- | --- |
| 资源列表 | `Table` + `Pagination`。桌面显示表格，手机显示卡片；两种视图共用同一份筛选和操作配置。超过 20 条才分页 |
| 表单 | `Form` + `Form.Item` 校验，规则与服务端字段上限一致。提交失败后定位到第一个错误；跨章节的错误要能跳转 |
| 选择器 | `Select`。已选但已不可用的旧值要保留并标明原因，不能静默清空 |
| 按钮 | 每个任务区只有一个主按钮（`type="primary"`）。提交中用按钮的 `loading`，禁用时用 Tooltip 说明原因 |
| 反馈 | 通过 `App.useApp()` 取得 `message`、`modal`、`notification`，**不使用静态 `message.xxx()`、`Modal.confirm()`**，否则深色主题不生效 |
| 状态标签 | `Tag`，颜色只用 `success` / `processing` / `warning` / `error` / `default` 五种语义值 |
| 空状态 | `Empty`（目录页用 `ResourceEmpty`） |
| 加载 | 首次加载用 `Skeleton`，局部操作用按钮 `loading` 或 `Spin` |
| 错误 | 可恢复的错误用 `Alert` + 重试按钮；整页失败用 `Result` |
| 提示 | 纯图标按钮配 `Tooltip`，同时提供 `aria-label` |

不自造表格、分页、表单校验、开关、抽屉、确认框或通知的外观。

### 5.2 项目内复用组件

新页面先复用下列组件，没有合适的再新建：

| 组件 | 位置 | 用途 |
| --- | --- | --- |
| `PageHeader`、`ResourceCollection`、`ResourceCard`、`ResourceEmpty`、`EnabledStatus` | `components/ResourcePage.tsx` | 资源目录页的标题、表格 / 卡片切换、分页、错误与重试 |
| `RunStatus` | `runs/RunStatus.tsx` | Run 状态标签（统一的状态到颜色映射） |
| `MessageContent`、`StreamingMessage`、`MessageActions` | `components/` | 安全的 Markdown 渲染、流式呈现、消息操作 |
| `ConversationInput`、`ChatAttachments`、`MessageFiles` | `components/` | 输入区（含输入法组合提交）、附件、文件下载 |
| `RunActivity`、`RunCalls`、`RunInspector`、`RunMetrics`、`RunApproval` | `components/` | 运行过程、调用明细、检查栏、用量、审批 |
| `ArtifactPreview`、`ToolResultPreview` | `components/` | 产物与工具结果预览 |
| `ModelSelector` | `components/ModelSelector.tsx` | 模型选择（受控值、禁用原因、缺失旧值） |
| `copyText`、`createClientId` | `browser-compat.ts` | 兼容内网 HTTP 环境的复制和 UUID 生成 |

---

## 6. 状态与反馈

每个读取数据的区域都必须能区分以下状态，并给出对应反馈：

| 状态 | 表现 |
| --- | --- |
| 首次加载 | `Skeleton`，带 `role="status"` 和 `aria-label` |
| 后台刷新 | 保留已有内容，不卸载列表，不盖骨架屏；`aria-busy` 标记加载中 |
| 无资源 | `Empty` + 可执行的入口（例如“新建 Agent”） |
| 筛选无结果 | 与“无资源”区分开，提供“清除筛选” |
| 加载失败 | `Alert` + 重试。已有数据时继续显示，并标明“上次同步于 HH:mm:ss”。**不得把网络错误显示成空列表** |
| 权限失效（401/403） | 先清除已显示的敏感内容，再提示。`useResourceQuery` 已内置这一行为 |
| 版本冲突 | 面板内显示冲突说明，保留用户的输入，提供核对和重新提交的路径 |
| 操作成功 | `message.success`；保存成功后同步更新页面上的对象版本 |
| 危险操作 | 删除、清空、撤销共享前二次确认，确认文案写明影响范围 |

**对话区的额外规则**
- 流式输出与终态切换时，不得清空已经显示的回复；
- 滚动跟随取决于用户是否停在底部，用户向上阅读时保留阅读位置；
- 运行过程（阶段、工具调用）与最终消息分开展示，只展示服务端公开的过程，不展示内部思维链。

---

## 7. 状态标签的语义

- 不同的业务概念用不同的标签，不互相推断：Agent 启停（`EnabledStatus`）、Run 状态（`RunStatus`）、工具可调用性（`ToolCallability`）、脚本验证状态（“待试运行”）、权限，各自独立表达。例如不能因为 `enabled=true` 就显示“已验证”。
- 状态到颜色的映射统一如下，新增状态时沿用：

| 语义 | Tag 颜色 | 示例 |
| --- | --- | --- |
| 成功 / 已完成 / 已启用 | `success` | `completed` |
| 进行中 / 排队 | `processing` | `running`、`queued` |
| 需要处理 | `warning` | `waiting_for_approval` |
| 失败 / 超时 | `error` | `failed`、`timed_out` |
| 已取消 / 已停用 / 未知 | `default` | `cancelled` |

- 服务端返回了前端不认识的状态值时，显示原始值并用 `default` 颜色，不要猜测含义。

---

## 8. 图标与品牌

- 图标统一用 `lucide-react`。尺寸只用以下几档：

| 尺寸 | 用途 |
| --- | --- |
| 14 | 行内元数据、标签内图标 |
| 16 | 默认：按钮、表格操作、密集列表 |
| 18 | 导航菜单、顶部栏 |
| 20 及以上 | 只用于空状态、头像等大面积展示 |

- 图标颜色继承文字颜色（`currentColor`），不单独设色。
- 纯图标按钮必须有 `aria-label`；含义不直观的配 `Tooltip`。
- 品牌资源只用 `web/public/brand-icon.png` 和 `brand-wordmark.png`。深色主题下字标通过滤镜反色（`app.css` 已处理），不另做一套图片。
- 不使用其他产品的图标、配色或文案。

---

## 9. 文案与格式

- **语言**：界面文案用简体中文。领域名词保留英文：Agent、Run、Run ID、Token、MCP、Skill、Tool、Workflow、Playground、Studio、Execution Trace。中英文之间加空格（“新建 Agent”）。
- **语气**：直接说明结果和下一步。错误提示写“发生了什么 + 怎么办”，例如“依赖存储容量不足，请联系维护者清理未引用资源或扩容”；不写“操作失败”这类无信息的提示。
- **按钮**：用动词开头（“保存”“发布”“重试”），危险操作写明对象（“删除知识库”）。
- **占位入口**：不放“功能待接入”之类的假按钮。功能没做完，就不显示入口。
- **时间**：统一用 `zh-CN` 区域设置，24 小时制。列表中显示“月-日 时:分”，详情中显示完整日期时间，同时用 `<time dateTime="ISO 字符串">` 标注机器可读值。
- **数字**：Token、调用次数等用 `Intl.NumberFormat` 加千分位；金额写明币种；估算值和上游报告值要标明区分；缺失值显示“未知”，不显示 0。
- **Ant Design 内置文案**：`ConfigProvider` 需要设置 `locale={zhCN}`，否则分页、空状态、日期选择器等会显示英文（当前缺失，见 §16）。

---

## 10. 无障碍

- 每页提供“跳到主内容”链接（`app.css` 的 `.skip-link`，已实现）。
- 所有可交互元素都可用键盘操作，焦点轮廓为 `--yp-focus-width` 宽的 `--yp-color-focus`，不得用 `outline: none` 去掉而不提供替代样式。
- `Modal`、`Drawer` 打开时焦点进入弹层，按 Esc 或取消后焦点回到触发按钮。
- 纯图标按钮、无可见文字的输入框必须有 `aria-label`；表单控件要与 `label` 关联。
- 加载区域用 `role="status"`，后台刷新用 `aria-busy`，需要即时播报的提示用 `aria-live="polite"`。
- 触控目标至少 44×44 px。
- 遵守系统的“减少动态效果”设置。

---

## 11. 样式编写

### 11.1 组织方式

- 全局样式只有 `design-tokens.css` 和 `app.css` 两个，在 `main.tsx` 中引入。其他样式按页面或组件拆分到 `styles/<模块>.css`，由使用它的组件文件引入（例如 `ResourcePage.tsx` 引入 `resources.css`）。
- 类名以模块作前缀（`.studio-`、`.trace-`、`.kb-`、`.resource-`），避免不同页面之间互相污染。

### 11.2 必须遵守

1. **不写魔法值。** 组件 CSS 中的颜色、字号、间距、圆角、阴影、z-index、动效时长都必须引用 `--yp-*` 变量。`1px` 边框写 `var(--yp-border-width)`。
2. **不写十六进制或 rgb 颜色。** 唯一的例外是“展示外部文档原貌”的场景，例如 PDF 页面和 HTML 预览的白底，必须在该行写注释说明。
3. **不写内联 `style`。** 例外：运行时计算出的值（例如 PDF 高亮框坐标、虚拟列表偏移），且必须是动态值。静态样式一律写进 CSS 类。
4. **不覆盖 Ant Design 组件的外观。** 颜色、尺寸改动走 `ThemeProvider.tsx` 的组件 token。确实需要写 `.ant-*` 选择器时，必须限定在模块类名之下（如 `.navigation-menu .ant-menu-item`），并注释原因。
5. **少用 `!important`。** 只在覆盖 Ant Design 内联样式、且无组件 token 可用时使用，并注释原因。
6. **布局用 Flex / Grid**，配合 `min-width: 0` 防止长文本撑破容器；长 ID、URL 用 `overflow-wrap: anywhere`。
7. **视口高度用 `dvh`**（参照 `.app-layout`），避免手机浏览器地址栏导致的高度跳动。

---

## 12. TypeScript 与数据

### 12.1 类型

- `tsconfig` 已开启 `strict`、`noUnusedLocals`、`noUnusedParameters`，提交前必须通过 `npm run typecheck`。
- 接口返回类型在 `api.ts` 或对应的 `*-api.ts` 中定义，并与后端 Schema 字段同名（snake_case），不在页面里重新声明同一结构。
- 不用 `any`。来源不确定的数据先声明为 `unknown`，校验后再使用。
- 有限的取值用字符串字面量联合类型（例如 `type ThemePreference = "system" | "light" | "dark"`）。

### 12.2 请求

- 所有 HTTP 请求都必须经过 `api.ts` 的 `request()`（它统一处理鉴权头、401 刷新、会话失效和错误转换）。页面中不直接调用 `fetch`。
- 错误统一为 `ApiError`（含 `status`、`code`、`data`）。页面根据 `status` 和 `code` 区分权限失效、版本冲突和普通错误。
- 目录类读取使用 `useResourceQuery`：它会保留上次成功的结果、丢弃迟到的响应，并在 401/403 时清除数据。
- 自己写异步逻辑时，必须处理组件卸载和重复请求的竞态（参照 `useResourceQuery` 的序号写法，或使用 `AbortController`）。
- 提交类操作要防止重复提交：按钮 `loading` 加幂等键（`createClientId()` 生成的 `request_id`）。

### 12.3 状态放在哪里

| 状态 | 位置 |
| --- | --- |
| 可分享、可复现的选择：页签、筛选、页码、Studio 章节、Trace 选中节点 | URL 查询参数，用 `useDirectoryParams` 读写 |
| 返回上下文（从 Trace 回到原会话等） | 路由 `state`，参照 `layout/page-location.ts` |
| 草稿、滚动位置 | 内存，按会话隔离（参照 `layout/session-view-state.tsx`，`Sessions.tsx` 以 `agentId/sessionId` 为键）；切换账号后不得复用上一个账号的内容 |
| 仅本机的偏好（主题等） | `localStorage`，键名以 `yp.` 开头，读写都包在 `try/catch` 中 |

- 消息内容、上传文件、口令、指令草稿**不得**写进 URL。
- 访问令牌只保存在内存中，不写入任何浏览器存储。
- 不引入全局状态库。跨组件共享用 Context，或者把状态提升到共同的父组件。

---

## 13. 安全

- Markdown 统一经 `MessageContent` 渲染，**不启用原始 HTML**。HTML 源码按文本展示；HTML 产物预览放在 `sandbox=""` 的 iframe 中（参照 `ArtifactPreview.tsx:33`），不得放宽 sandbox 权限。
- 不使用 `dangerouslySetInnerHTML`。
- 文件下载每次都走授权接口，不缓存或拼接下载地址。
- 外部链接加 `rel="noopener noreferrer"`。
- 错误信息只展示服务端返回的脱敏文案，不在界面上展示请求头、令牌或原始堆栈。

---

## 14. 代码风格

- 沿用目标文件已有的风格，不把格式调整和功能改动混在同一个 PR。
- 组件用函数组件和 Hooks。页面默认导出，复用组件用具名导出。
- 注释用中文，说明“为什么这样做”，不复述代码。导出的 Hook 和工具函数写 `/** */` 说明（参照 `useResourceQuery`、`browser-compat.ts`）。
- 前端没有 ESLint 和 Prettier 配置，风格靠评审把关。不要在 PR 中引入格式化工具，以免产生大面积格式化改动。

---

## 15. 验证与验收

### 15.1 必跑命令（在 `web/` 下）

```bash
npm run typecheck
npm run build                      # 同时检查入口 JS 体积有没有明显上涨
npm run verify:<相关脚本>          # 见 package.json，例如改了导航就跑 verify:navigation
```

### 15.2 浏览器检查

每个改动过的页面，都要在真实浏览器中按下表检查：

| 维度 | 要求 |
| --- | --- |
| 视口 | 1440×900、1280×800、768×1024、375×812；对话类页面加测 390×664 短屏 |
| 主题 | 浅色、深色各检查一次 |
| 状态 | 首次加载、正常、空、筛选无结果、错误、禁用 |
| 交互 | 键盘操作、焦点顺序、弹层打开和关闭后的焦点位置 |
| 布局 | 无整页横向滚动，长内容只在自身容器内滚动 |
| 控制台 | 没有未捕获的异常 |

- 浏览器回归脚本用 Playwright 拦截接口（`page.route`），适合复现失败、竞态和少见的协议状态。新增页面或新增交互路径时，补充或新增对应的 `verify:*` 脚本，并在 `package.json` 注册。
- 拦截接口的回归只证明前端契约。真实账号、模型、工具的联调要单独验证，并分开记录。

### 15.3 PR 自检清单

- [ ] 没有新增魔法值、十六进制颜色、静态内联样式
- [ ] 新增的颜色 Token 有深色值，涉及 Ant Design 的已在 ThemeProvider 映射
- [ ] 加载、空、筛选无结果、错误、权限失效、冲突都有反馈
- [ ] 反馈通过 `App.useApp()` 调用
- [ ] 纯图标按钮有 `aria-label`
- [ ] 375 px 宽无横向溢出，深色主题下正常
- [ ] 请求经过 `request()`，处理了竞态
- [ ] 敏感内容没有进入 URL 或浏览器存储
- [ ] 跑过 `typecheck`、`build` 和相关的 `verify:*` 脚本

---

## 16. 存量偏差（待收敛）

以下是 `d6defe8` 时代码与本文不一致的地方。顺手改到时一并修正；涉及多个文件的，可以作为独立 PR 处理。

| 项目 | 现状 | 规范 | 关联 |
| --- | --- | --- | --- |
| Ant Design 中文语言包 | `ThemeProvider.tsx:154` 的 `ConfigProvider` 没有设置 `locale` | 设置 `locale={zhCN}` | 优化清单 FE-01 |
| 过期的 Token 草稿 | `docs/web-design-tokens.css` 声称与源码同步，但主色、画布色等取值已不同 | 删除该文件，或改为指向 `web/src/styles/design-tokens.css` | — |
| 硬编码颜色 | `knowledge.css:65,67`（PDF 页白底、高亮框颜色）、`artifact-preview.css:7`（HTML 预览白底） | 白底属于“外部文档原貌”的例外，补注释即可；PDF 高亮色改为新增的 Token（需要深色值） | §11.2 |
| 硬编码像素值 | 页面 CSS 中有约 350 处裸 `px`，多数是 `1px` 边框，也有 `agent-studio.css:45,53,89` 的栏宽和偏移量 | `1px` 改为 `var(--yp-border-width)`；栏宽、偏移改为 Token | §11.2 |
| 内联 `style` | 34 处，集中在 `McpConnections.tsx`（如 `style={{ width: "100%" }}`） | 改为 CSS 类或组件属性（如 `Select` 的 `className`、`Space` 的 `className`） | §11.2 |
| 断点分散 | CSS 中除 768 外还有 1260、1230、1040、900、800、650、600、580、575 等宽度；`(max-width: 767px)` 与 `(width < 768px)` 两种写法混用 | 收敛到 768 / 1280；组件级断点补注释；写法统一为 `(max-width: 767px)` | §4.3 |
| 图标尺寸分散 | 共用了 13、14、15、16、17、18、19、20、27、32 十种尺寸 | 收敛到 14 / 16 / 18 / 20+ | §8 |
| 时间格式不统一 | 同时存在无参数的 `toLocaleString()` 和带 `zh-CN` 参数的写法 | 抽一个共用的时间格式函数，统一 `zh-CN`、24 小时制 | §9 |
| 跨标签页登录 | 一个标签页登录会让其他标签页退回登录页（`api.ts:148,232`） | 区分登录和退出广播 | 优化清单 FE-02 |
| EventSource 重连 | 重连没有指数退避 | 指数退避加随机抖动 | 优化清单 FE-03 |
| 文件头 | 92 个源文件中只有 2 个带作者 / 时间文件头 | 前端不要求文件头，新文件不必添加 | §14 |
