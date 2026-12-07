import { screenshotDirectory } from "./screenshot-paths.mjs";
import { openStudioSection } from "./studio-navigation.mjs";
import assert from "node:assert/strict";
import { chromium } from "playwright";

const screenshotDir = await screenshotDirectory(process.env.AGENT_SCREENSHOT_DIR);
const baseURL = process.env.WEB_BASE_URL || "http://127.0.0.1:5173";
const browser = await chromium.launch({
  headless: true,
  ...(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : { channel: "chrome" }),
});

const owned = {
  id: 11,
  name: "需求分析助手",
  description: "整理需求背景、约束和验收范围。",
  icon: "bot",
  system_prompt: "请梳理需求",
  prompt_version: 2,
  welcome_message: "请描述需求",
  default_model_id: 1,
  temperature: "1.00",
  max_output_tokens: 4096,
  thinking_mode: "auto",
  knowledge_mode: "auto",
  model_timeout_seconds: 120,
  tool_timeout_seconds: 120,
  max_model_calls: null,
  max_tool_calls: null,
  max_total_tokens: null,
  max_estimated_cost: null,
  enabled: true,
  version: 2,
  update_time: "2026-10-29T09:00:00",
};
const shared = {
  id: 21,
  name: "项目复盘助手",
  description: "帮助团队梳理项目结论。",
  icon: "bot",
  welcome_message: "请输入项目背景",
  enabled: true,
  owner_id: 7,
};
const toolOptions = Array.from({ length: 20 }, (_, index) => ({ id: 31 + index, owner_id: 1, name: `tool_${index}`, display_name: index === 0 ? "天气查询 Weather" : `批量工具 ${index}`, model_name: `user_tool_${31 + index}_tool_${index}`, description: index === 0 ? "查询实时天气" : "批量绑定验证", kind: "mcp", visibility: "private", enabled: true, current_version: 1, callability: { status: index % 2 ? "approval_required" : "direct", message: index % 2 ? "审批后可调用" : "可直接调用", reason: null, action: null, policy: null } }));
const blockedTool = { ...toolOptions[0], id: 91, name: "blocked_tool", display_name: "凭据已撤销工具", callability: { status: "blocked", reason: "credentials_revoked", message: "此工具版本的凭据已撤销", action: "替换凭据并重新发布工具", policy: null } };
const models = [{ id: 1, display_name: "主要模型", context_window: 8192 }];
const envelope = (data) => ({ code: 200, message: "操作成功", data });

async function withFixture(page, role) {
  await page.addInitScript(() => {
    sessionStorage.setItem("yp.access_token", "fixture-access");
    sessionStorage.setItem("yp.refresh_token", "fixture-refresh");
  });
  let current = { ...owned };
  let created;
  let rejectVersion = false;
  const requests = [];
  let lastUpdate = null;
  let report;
  let lastCreate = null;
  let lastGrant = null;
  let lastDelete = null;
  let shares = [{ user_id: 7, username: "teammate" }];
  await page.route("**/api/v1/**", (route) => {
    const { pathname } = new URL(route.request().url());
    const method = route.request().method();
    requests.push(`${method} ${pathname}`);
    if (pathname === "/api/v1/agents/11/prompts/versions/2") return route.fulfill({ json: envelope({
      version: 2, digest: "abcdef0123456789", saved_at: "2026-12-01T10:00:00", editor_id: 1, content: owned.system_prompt, diff: "-旧指令\n+请梳理需求"
    }) });
    if (pathname === "/api/v1/agents/11/prompts/evaluations") {
      if (method === "POST") {
        assert.deepEqual(route.request().postDataJSON(), { base: 1, candidate: 2, samples: [{ question: "请整理需求", expected_contains: null }] });
        report = { id: "example", base: 1, candidate: 2, revision: 1, saved_at: "2026-12-01T10:00:01", model_name: "主要模型", model_id: 1,
          temperature: "1.00", thinking_mode: "auto", max_output_tokens: 512, suite: "custom-input-v1",
          samples: [{ label: "样本 1", question: "请整理需求", expected: "人工判读",
            answers: [1, 2].map(version => ({ version, answer: "本次未查到。", elapsed_ms: 50, total_tokens: 20, automatic_pass: null, error: null })) }] };
        return route.fulfill({ status: 201, json: envelope(report) });
      }
      return route.fulfill({ json: envelope({ items: report ? [report] : [], has_more: false }) });
    }
    if (pathname === "/api/v1/agents/11/prompts/evaluations/example/review") {
      assert.deepEqual(route.request().postDataJSON(), { sample: 0, version: 2, expected_revision: 1, passed: true });
      report.samples[0].answers[1].manual_pass = true;
      report.revision++;
      return route.fulfill({ json: envelope(report) });
    }
    if (pathname === "/api/v1/mcp-connections/catalog") return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(envelope([])) });
    if (method === "POST" && pathname === "/api/v1/agents") {
      lastCreate = JSON.parse(route.request().postData() || "{}");
      created = { ...owned, ...lastCreate, id: 12, version: 1 };
      return route.fulfill({ status: 201, json: { code: 201, message: "创建成功", data: created } });
    }
    if (method === "PUT" && pathname === "/api/v1/agents/11") {
      lastUpdate = JSON.parse(route.request().postData() || "{}");
      if (rejectVersion) {
        rejectVersion = false;
        current = { ...current, name: "服务器名称", knowledge_base_ids: [91], version: current.version + 1 };
        return route.fulfill({ status: 409, json: { code: 409, message: "智能体配置版本已变化" } });
      }
      assert.equal(lastUpdate.expected_version, current.version);
      const { expected_version, ...changes } = lastUpdate;
      current = { ...current, ...changes, version: expected_version + 1 };
      return route.fulfill({ json: envelope(current) });
    }
    if (pathname === "/api/v1/agents/11/shares" && method === "GET") return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(envelope(shares)) });
    if (pathname === "/api/v1/agents/share-targets" && method === "GET") return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(envelope([{ user_id: 8, username: "new-teammate" }])) });
    if (pathname === "/api/v1/agents/11/shares" && method === "POST") {
      lastGrant = JSON.parse(route.request().postData() || "{}");
      shares = [...shares, { user_id: lastGrant.user_id, username: "new-teammate" }];
      return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(envelope(shares.at(-1))) });
    }
    if (pathname === "/api/v1/agents/11/shares/7" && method === "DELETE") {
      shares = shares.filter((item) => item.user_id !== 7);
      return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(envelope(null)) });
    }
    if (pathname === "/api/v1/agents/11" && method === "DELETE") {
      lastDelete = pathname;
      return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(envelope(null)) });
    }
    if (pathname === "/api/v1/tools/catalog") return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(envelope({ builtin: [], user_tools: [...toolOptions, blockedTool] })) });
    if (pathname === "/api/v1/skills") return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(envelope([])) });
    if (pathname === "/api/v1/agents/runtime-limits") return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(envelope({ default_max_output_tokens: 4096, max_output_tokens: 1000000, default_model_timeout_seconds: null, max_model_timeout_seconds: 3600, default_tool_timeout_seconds: 120, max_tool_timeout_seconds: 3600, recursion_limit: 9999, mcp_call_timeout_seconds: 120, knowledge_search_timeout_seconds: 120, script_execution_timeout_seconds: 120 })) });
    if (/^\/api\/v1\/agents\/\d+\/sessions$/.test(pathname) || pathname === "/api/v1/knowledge-bases") {
      return route.fulfill({ json: envelope({ items: [], total: 0, page: 1, page_size: 20 }) });
    }
    const data = pathname === "/api/v1/auth/me" ? { id: 1, username: "tester", nickname: "测试用户", role }
      : pathname === "/api/v1/agents" ? { items: [current], total: 1, page: 1, page_size: 20 }
      : pathname === "/api/v1/agents/shared" ? [shared]
      : pathname === "/api/v1/models/available" ? models
      : pathname === "/api/v1/agents/11" ? current
      : pathname === "/api/v1/agents/12" ? created
      : pathname === "/api/v1/agents/shared/21" ? shared : null;
    return route.fulfill({ status: data === null ? 404 : 200, contentType: "application/json", body: JSON.stringify(envelope(data)) });
  });
  return { getUpdate: () => lastUpdate, getCreate: () => lastCreate, getGrant: () => lastGrant, getDelete: () => lastDelete, conflictNext: () => { rejectVersion = true; }, requests };
}

try {
  const directory = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  await withFixture(directory, "admin");
  const agents = Array.from({ length: 42 }, (_, index) => ({
    ...owned, id: index + 100, name: index === 21 ? "okc" : `Agent ${index + 1}`,
  }));
  agents[35].name = "监理";
  const queries = [];
  await directory.route(url => url.pathname === "/api/v1/agents", route => {
    const params = new URL(route.request().url()).searchParams;
    const page = Number(params.get("page") ?? 1);
    const pageSize = Number(params.get("page_size") ?? 20);
    const query = (params.get("q") ?? "").toLowerCase();
    queries.push(query);
    const matches = agents.filter(agent => agent.name.toLowerCase().includes(query));
    return route.fulfill({ json: envelope({
      items: matches.slice((page - 1) * pageSize, page * pageSize),
      total: matches.length, page, page_size: pageSize,
    }) });
  });
  await directory.goto(`${baseURL}/agents?page=3`);
  await directory.getByText("共 42 个", { exact: true }).waitFor();
  const search = directory.getByRole("textbox", { name: "搜索 Agent" });
  await search.fill("okc");
  await directory.getByText("共 1 个", { exact: true }).waitFor({ timeout: 3000 });
  await directory.locator(".agent-card").getByText("okc", { exact: true }).waitFor();
  assert.equal(new URL(directory.url()).searchParams.has("page"), false);
  assert.equal(await directory.locator(".resource-pagination").count(), 0);
  await directory.getByText("表格", { exact: true }).click();
  await directory.locator(".agent-table").getByText("okc", { exact: true }).waitFor();
  assert.equal(await directory.locator(".agent-count").textContent(), "共 1 个");
  assert.equal(await directory.locator(".resource-pagination").count(), 0);
  await search.clear();
  await directory.getByText("共 42 个", { exact: true }).waitFor();
  await directory.locator('.resource-pagination [title="3"]').waitFor();
  await directory.locator('.resource-pagination [title="3"]').click();
  await directory.locator(".agent-table").getByText("Agent 42", { exact: true }).waitFor();
  const beforeComposition = directory.url();
  const requestsBeforeComposition = queries.length;
  const keyboard = await directory.context().newCDPSession(directory);
  await search.focus();
  await keyboard.send("Input.imeSetComposition", { text: "jian", selectionStart: 4, selectionEnd: 4 });
  assert.equal(await search.inputValue(), "jian");
  assert.equal(directory.url(), beforeComposition, "Composition must leave the current search and page intact");
  await keyboard.send("Input.imeSetComposition", { text: "监理", selectionStart: 2, selectionEnd: 2 });
  assert.equal(await search.inputValue(), "监理");
  assert.equal(directory.url(), beforeComposition);
  assert.equal(queries.length, requestsBeforeComposition);
  await keyboard.send("Input.insertText", { text: "监理" });
  await directory.locator(".agent-table").getByText("监理", { exact: true }).waitFor();
  assert.equal(new URL(directory.url()).searchParams.get("q"), "监理");
  assert.equal(new URL(directory.url()).searchParams.has("page"), false);
  assert.deepEqual(queries.slice(requestsBeforeComposition), ["监理"]);
  console.log("directory: pagination, view switching and IME composition passed");
  await directory.close();

  for (const [name, width, height] of [["desktop", 1280, 800], ["mobile", 375, 812]]) {
    const page = await browser.newPage({ viewport: { width, height }, deviceScaleFactor: 1 });
    const errors = [];
    const consoleErrors = [];
    page.on("console", (message) => {
      if (message.type() === "error" && !message.text().startsWith("Failed to load resource:")) consoleErrors.push(message.text());
    });
    page.on("pageerror", (error) => errors.push(error.message));
    const { getUpdate, getCreate, getGrant, getDelete, conflictNext, requests } = await withFixture(page, "admin");
    await page.addInitScript(theme => localStorage.setItem("yp.theme", theme), name === "desktop" ? "light" : "dark");
    await page.goto(`${baseURL}/agents?q=需求`, { waitUntil: "networkidle" });
    await page.locator(".agent-card").getByText("需求分析助手", { exact: true }).waitFor();
    assert.equal(await page.locator(".agent-table").count(), 0);
    await page.screenshot({ path: `${screenshotDir}/web-agent-${name}.png`, fullPage: true });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
    await page.getByText("表格", { exact: true }).click();
    await page.waitForURL(url => url.searchParams.get("view") === "table" && url.searchParams.get("q") === "需求");
    await page.locator(".agent-table").waitFor();
    assert.equal(await page.locator(".agent-table").evaluate(table => table.scrollWidth <= table.clientWidth), true);

    await page.getByRole("tab", { name: /共享给我/ }).click();
    await page.getByText("项目复盘助手").waitFor();
    await page.getByRole("button", { name: "查看详情" }).click();
    await page.getByText("用户 #7").last().waitFor();
    assert.equal(await page.getByText("请梳理需求").count(), 0);
    await page.getByRole("button", { name: "关闭" }).click();

    await page.getByRole("tab", { name: /我的 Agent/ }).click();
    await page.getByRole("button", { name: "查看详情" }).click();
    await page.getByText("请梳理需求").waitFor();
    await page.getByText("teammate", { exact: true }).waitFor();
    await page.getByRole("button", { name: "版本历史与评测 · v2" }).click();
    const prompts = page.getByRole("dialog", { name: "系统指令版本与评测" });
    await prompts.getByText("-旧指令", { exact: false }).waitFor();
    assert(await prompts.getByRole("button", { name: "运行对比评测" }).isDisabled());
    await prompts.getByLabel("样本 1 输入").fill("请整理需求");
    await prompts.getByRole("button", { name: "运行对比评测" }).click();
    await prompts.getByRole("button", { name: "判为通过", exact: true }).last().click();
    await prompts.getByText("人工通过", { exact: true }).waitFor();
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
    await prompts.getByRole("button", { name: "关闭" }).click();
    await page.waitForTimeout(350);
    await page.screenshot({ path: `${screenshotDir}/web-agent-detail-${name}.png`, fullPage: true });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
    if (name === "desktop") {
      await page.getByRole("combobox", { name: "搜索用户名" }).fill("new");
      await page.getByText("new-teammate").last().click();
      await page.getByRole("button", { name: "授权", exact: true }).click();
      await page.locator(".agent-shares .ant-list-item").getByText("new-teammate", { exact: true }).waitFor();
      assert.deepEqual(getGrant(), { user_id: 8 });
      await page.getByRole("button", { name: "撤销授权 teammate" }).click();
      await page.locator(".ant-popconfirm .ant-btn-primary").click();
      await page.locator(".agent-shares .ant-list-item").getByText("teammate", { exact: true }).waitFor({ state: "hidden" });
    }
    await page.getByRole("button", { name: "编辑" }).last().click();
    await page.waitForURL("**/agents/11/studio");
    await page.getByRole("textbox", { name: "名称" }).waitFor();
    await page.locator(".ant-message-notice").first().waitFor({ state: "hidden" });
    await page.screenshot({ path: `${screenshotDir}/web-agent-editor-${name}.png`, fullPage: true });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
    if (name === "desktop") {
      const sections = page.getByRole("navigation", { name: "配置章节" });
      await sections.getByRole("button", { name: "Skills", exact: true }).locator("svg.lucide-book-open").waitFor();
      await sections.getByRole("button", { name: "知识库", exact: true }).locator("svg.lucide-library-big").waitFor();
      await openStudioSection(page, "系统指令");
      await page.getByText("版本历史与评测", { exact: true }).click();
      await page.getByText("-旧指令", { exact: false }).waitFor();
      await page.screenshot({ path: `${screenshotDir}/web-agent-studio-prompt.png`, fullPage: true });
    }
    await openStudioSection(page, "Tools");
    const toolSelect = page.locator(".ant-form-item").filter({ has: page.locator("#tool_ids") }).locator(".ant-select");
    await toolSelect.click();
    await toolSelect.locator("input").fill(blockedTool.display_name);
    const blockedOption = page.locator(".ant-select-dropdown:visible .ant-select-item-option").filter({ hasText: blockedTool.display_name });
    await blockedOption.waitFor();
    assert.match(await blockedOption.getAttribute("class") || "", /ant-select-item-option-disabled/, "当前阻断工具不可选择");
    await blockedOption.getByText(blockedTool.callability.message, { exact: false }).waitFor();
    for (const tool of toolOptions) {
      await toolSelect.locator("input").fill(tool.display_name);
      await page.locator(".ant-select-dropdown:visible .ant-select-item-option-content").getByText(`${tool.display_name} · 当前发布 v${tool.current_version} · ${tool.callability.message} · ${tool.description}`, { exact: true }).click();
    }
    await toolSelect.locator("input").press("Escape");
    await openStudioSection(page, "基本信息");
    await page.getByRole("textbox", { name: "名称" }).fill("需求分析助手新版");
    await openStudioSection(page, "知识库");
    await page.waitForURL("**/agents/11/studio?section=knowledge");
    await page.goBack();
    assert.equal(await page.getByRole("textbox", { name: "名称" }).inputValue(), "需求分析助手新版");
    await page.goForward();
    assert.equal(await page.getByRole("heading", { name: "知识库", exact: true })
      .evaluate(heading => heading === document.activeElement), true, "切换章节后立即聚焦标题");
    await page.getByRole("combobox", { name: "知识回答模式" }).press("ArrowDown");
    await page.getByText("仅知识库 · 引用资料原文", { exact: true }).click();
    await page.locator(".ant-form-item").filter({ has: page.locator("#knowledge_mode") }).screenshot({ path: `${screenshotDir}/web-agent-knowledge-mode-${name}.png` });
    await openStudioSection(page, "运行设置");
    await page.getByRole("spinbutton", { name: "单次模型超时（秒）", exact: true }).fill("");
    await page.getByRole("button", { name: /保\s*存/ }).click();
    await page.getByRole("heading", { name: "需求分析助手新版", level: 1 }).waitFor();
    assert.equal(getUpdate()?.expected_version, 2);
    assert.equal(getUpdate()?.name, "需求分析助手新版");
    assert.equal(getUpdate()?.knowledge_mode, "knowledge_only");
    assert.deepEqual(getUpdate()?.tool_ids, toolOptions.map(tool => tool.id));
    assert.equal(getUpdate()?.model_timeout_seconds, null);
    assert.equal(Object.keys(getUpdate()).length, 5);
    await page.reload();
    await page.getByRole("heading", { name: "运行设置", exact: true }).waitFor();
    assert.equal(await page.getByRole("spinbutton", { name: "单次模型超时（秒）", exact: true }).inputValue(), "");

    if (name === "desktop") {
      await openStudioSection(page, "基本信息");
      await page.getByRole("textbox", { name: "名称" }).fill("保留草稿名称");
      conflictNext();
      await page.getByRole("button", { name: /^保\s*存$/ }).click();
      await page.getByText("已保存配置更新至 v4，草稿已保留").waitFor();
      assert.equal(await page.getByRole("textbox", { name: "名称" }).inputValue(), "保留草稿名称");
      await page.getByRole("button", { name: "核对版本" }).click();
      const conflict = page.getByRole("dialog", { name: "核对已保存版本 v4" });
      await conflict.getByText("服务器名称", { exact: true }).waitFor();
      await conflict.getByText("保留草稿名称", { exact: true }).waitFor();
      await conflict.getByRole("radio", { name: "保留草稿值" }).check();
      await conflict.getByRole("button", { name: "合并到草稿" }).click();
      await openStudioSection(page, "知识库");
      await page.getByText(/知识库 #91 · 当前不可访问/).first().waitFor();
      await page.getByRole("button", { name: "调试会话" }).click();
      await page.getByRole("button", { name: "保存后调试" }).click();
      await page.waitForURL("**/agents/11/sessions");
      assert.deepEqual(getUpdate(), { expected_version: 4, name: "保留草稿名称" });
      const breadcrumb = page.getByRole("navigation", { name: "当前位置" });
      assert.equal(await breadcrumb.getByRole("link", { name: "Playground", exact: true }).getAttribute("href"), "/playground");
      await page.goBack();
      await page.waitForURL("**/agents/11/studio?section=knowledge");
      await page.getByRole("navigation", { name: "当前位置" }).getByRole("link", { name: "Agent" }).click();
      await page.waitForURL("**/agents?view=table");

      await page.getByRole("button", { name: "新建 Agent" }).click();
      await page.waitForURL("**/agents/new");
      await page.getByRole("textbox", { name: "名称" }).fill("新建助手");
      await page.getByRole("button", { name: /^保\s*存$/ }).click();
      await page.getByRole("heading", { name: "模型", exact: true }).waitFor();
      await page.waitForURL("**/agents/new?section=model");
      await page.getByText("请选择模型", { exact: true }).waitFor();
      assert.equal(await page.getByRole("combobox", { name: "默认模型" }).evaluate(input => input === document.activeElement), true);
      await page.getByRole("combobox", { name: "默认模型" }).click();
      await page.locator(".ant-select-dropdown:visible").getByText("主要模型").click();
      assert.equal(await page.getByRole("spinbutton", { name: "最大输出 Token" }).inputValue(), "");
      await openStudioSection(page, "运行设置");
      await page.getByRole("spinbutton", { name: "模型调用上限" }).fill("4");
      assert.equal(await page.getByRole("spinbutton", { name: "单次模型超时（秒）", exact: true }).inputValue(), "");
      await page.getByRole("button", { name: /^保\s*存$/ }).click();
      await page.waitForURL("**/agents/12/studio?section=runtime");
      await page.getByRole("heading", { name: "新建助手", level: 1 }).waitFor();
      assert.equal(getCreate()?.name, "新建助手");
      assert.equal(getCreate()?.knowledge_mode, "auto");
      assert.equal(getCreate()?.default_model_id, 1);
      assert.equal(getCreate()?.max_output_tokens, null);
      assert.equal(getCreate()?.model_timeout_seconds, null);
      assert.equal(getCreate()?.max_model_calls, 4);

      await openStudioSection(page, "基本信息");
      await page.getByRole("textbox", { name: "名称" }).fill("离开测试");
      await page.getByRole("button", { name: "返回 Agent 目录" }).click();
      await page.getByRole("button", { name: "继续编辑" }).click();
      assert.equal(await page.getByRole("textbox", { name: "名称" }).inputValue(), "离开测试");
      await page.getByRole("button", { name: "返回 Agent 目录" }).click();
      await page.getByRole("button", { name: "放弃修改" }).click();
      await page.waitForURL("**/agents?view=table");
      await page.getByRole("button", { name: "查看详情" }).first().click();
      const detail = page.getByRole("dialog", { name: "Agent 详情" });
      await detail.getByRole("button", { name: /^停\s*用$/ }).click();
      await page.getByRole("button", { name: "确认停用" }).click();
      await detail.getByRole("button", { name: /^启\s*用$/ }).waitFor();
      assert.deepEqual(getUpdate(), { expected_version: 5, enabled: false });
      await detail.getByRole("button", { name: "删除 Agent" }).click();
      await page.getByRole("button", { name: /^删\s*除$/ }).click();
      await detail.waitFor({ state: "hidden" });
      assert.equal(getDelete(), "/api/v1/agents/11");
    } else {
      await page.getByRole("button", { name: "返回 Agent 目录" }).click();
      await page.waitForURL("**/agents?view=table");
    }

    if (name === "desktop") await page.getByRole("columnheader", { name: "默认模型" }).waitFor();
    await page.getByText("卡片", { exact: true }).click();
    await page.locator(".agent-card").first().waitFor();
    assert.equal(new URL(page.url()).searchParams.has("view"), false);

    const requestCount = requests.length;
    await page.goto(`${baseURL}/agents/21/studio`);
    await page.getByText("无法打开 Agent Studio").waitFor();
    assert.deepEqual([...new Set(requests.slice(requestCount).filter(request => !request.includes("/auth/")))], ["GET /api/v1/agents/21"]);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
    assert.deepEqual(errors, []);
    assert.deepEqual(consoleErrors, []);
    console.log(`${name}: list, shared privacy, detail, edit, table and width passed`);
    await page.close();
  }

  for (const [width, height, theme] of [[1440, 900, "dark"], [1280, 720, "light"], [768, 1024, "light"], [390, 664, "dark"]]) {
    const layout = await browser.newPage({ viewport: { width, height }, reducedMotion: "reduce" });
    const { getUpdate } = await withFixture(layout, "user");
    await layout.addInitScript(value => localStorage.setItem("yp.theme", value), theme);
    await layout.goto(`${baseURL}/agents/11/studio`);
    await openStudioSection(layout, "基本信息");
    await layout.getByRole("textbox", { name: "负责台账" }).fill(" 销售台账 ");
    await layout.getByRole("button", { name: /^保\s*存$/ }).click();
    await layout.getByRole("status").filter({ hasText: /^已保存$/ }).waitFor();
    assert.equal(getUpdate().workspace_ledger, "销售台账");
    await layout.reload();
    assert.equal(await layout.getByRole("textbox", { name: "负责台账" }).inputValue(), "销售台账");
    assert.equal(await layout.evaluate(() => document.documentElement.scrollWidth), width);
    await openStudioSection(layout, "运行设置");
    assert.equal(await layout.evaluate(() => document.documentElement.scrollWidth), width);
    assert.equal(await layout.getByRole("complementary", { name: "当前草稿摘要" }).isVisible(), width >= 1260);
    await layout.getByRole("spinbutton", { name: "每轮估算成本上限" }).fill("0.02");
    await layout.getByRole("button", { name: /^保\s*存$/ }).click();
    await layout.getByRole("status").filter({ hasText: /^已保存$/ }).waitFor();
    await layout.locator(".ant-message-notice").first().waitFor({ state: "hidden" });
    await layout.evaluate(() => window.scrollTo(0, 0));
    await layout.screenshot({ path: `${screenshotDir}/web-agent-studio-runtime-${width}x${height}-${theme}.png`, fullPage: true });
    await layout.close();
  }
  console.log("studio: ledger and runtime save passed at four additional viewports");

  const page = await browser.newPage({ viewport: { width: 375, height: 812 } });
  await withFixture(page, "user");
  await page.goto(`${baseURL}/agents`, { waitUntil: "networkidle" });
  await page.getByText("需求分析助手").first().waitFor();
  await page.getByRole("button", { name: "新建 Agent" }).click();
  await openStudioSection(page, "模型");
  await page.getByRole("combobox", { name: "默认模型" }).click();
  await page.locator(".ant-select-dropdown:visible").getByText("主要模型").waitFor();
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "返回 Agent 目录" }).click();
  await page.getByRole("button", { name: "编辑" }).click();
  await openStudioSection(page, "模型");
  assert.equal(await page.getByRole("combobox", { name: "默认模型" }).isVisible(), true);
  console.log("user: create model selection and own edit available");
  await page.close();

  const loginPage = await browser.newPage({ viewport: { width: 375, height: 812 } });
  await loginPage.goto(`${baseURL}/agents`, { waitUntil: "networkidle" });
  await loginPage.getByRole("heading", { name: "登录" }).waitFor();
  assert.equal(await loginPage.evaluate(() => document.documentElement.scrollWidth), 375);
  console.log("login: unauthenticated route and width passed");
  await loginPage.close();

  const expiredPage = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  await withFixture(expiredPage, "admin");
  await expiredPage.goto(`${baseURL}/agents`, { waitUntil: "networkidle" });
  await expiredPage.getByText("需求分析助手").first().waitFor();
  await expiredPage.route("**/api/v1/agents**", (route) => route.fulfill({
    status: 401,
    contentType: "application/json",
    body: JSON.stringify({ code: 401, message: "未授权或令牌已失效" }),
  }));
  await expiredPage.route("**/api/v1/auth/browser/refresh", (route) => route.fulfill({
    status: 401,
    contentType: "application/json",
    body: JSON.stringify({ code: 401, message: "未授权或令牌已失效" }),
  }));
  await expiredPage.getByRole("button", { name: "刷新列表" }).click();
  await expiredPage.getByRole("heading", { name: "登录" }).waitFor();
  console.log("auth: expired session returns to login");
  await expiredPage.close();
} finally {
  await browser.close();
}
