# Y-Point 全局布局规范

[文档总览](README.md) · [组件约定](web-component-guidelines.md)

## 页面骨架

桌面端从 768 px 起使用左侧主导航和右侧工作区。侧栏宽 208 px，折叠后宽 56 px，顶部栏高 48 px。手机在顶部栏打开最大 280 px 的左侧导航抽屉。尺寸由 `web/src/styles/design-tokens.css` 维护。

| 导航位置 | 页面 |
| --- | --- |
| 工作区 | 概览、Agent、Workflow、Playground、工作区对话 |
| 资源 | 知识库、Tool、MCP 连接、Skill |
| 观测 | 执行历史。管理员额外显示运行监控，并可在执行历史中切换到平台执行。 |
| 管理 | 模型与供应商、用户。此组供管理员使用。 |
| 账户菜单 | 个人记忆、个人设置、外观、退出登录 |

首页和品牌入口指向 `/agents`。桌面面包屑标明分区与页面；详情页可按路由状态恢复目录筛选或 Playground 入口。导航由 `web/src/layout/app-routes.tsx` 定义，资源授权由 API 校验。

## 标识与主题

品牌图标和字标使用 `web/public/brand-icon.png`、`web/public/brand-wordmark.png`。外观支持浅色、深色和跟随系统，偏好保存在浏览器。 `web/src/ThemeProvider.tsx` 将语义化设计变量映射到 Ant Design token 与组件主题，并处理窄屏控件尺寸及系统减少动画偏好。

## 页面统一样式

- 普通资源页使用标题、主操作、筛选与目录。内容最大宽度和移动端边距由主题变量控制。
- Agent 详情使用抽屉，完整配置进入独立 Studio。Playground 复用 Agent 会话工作台，并保留返回调试目录的上下文。
- 对话使用独立滚动的消息区与会话列表，窄屏可在两者之间切换。Execution Trace 在宽屏并排显示事件树、时间线和详情，紧凑布局从时间线打开详情抽屉。
- 可通过键盘跳转到主内容。焦点样式、触摸目标、加载、错误、空态和禁用状态遵循组件约定。
