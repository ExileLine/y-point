import assert from "node:assert/strict";
import { chromium, firefox, webkit } from "playwright";
import { emptySessionApprovalPolicy } from "./ag-ui-fixtures.mjs";
import { screenshotPath } from "./screenshot-paths.mjs";

const base = process.env.WEB_BASE_URL || "http://127.0.0.1:5173";
const browserName = process.env.YP_VERIFY_BROWSER || "chrome";
const engines = { chrome: chromium, chromium, firefox, webkit };
const engine = engines[browserName];
assert.ok(Object.hasOwn(engines, browserName), `未知的浏览器 ${browserName}`);
const browser = await engine.launch({
  headless: true,
  ...(browserName === "chrome" && (process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : { channel: "chrome" })),
});
console.log(`浏览器 ${browserName} ${browser.version()}`);
const now = "2026-12-01T12:00:00";
const agent = { id: 11, name: "需求分析助手", enabled: true, default_model_id: 1, update_time: now };
const session = { id: "session-a", agent_id: agent.id, title: "发布前检查", archived: false, version: 1, update_time: now };
const thread = { id: "thread-a", title: "交付复盘", archived: false, version: 1, model_id: null };
const knowledge = { id: 3, name: "产品知识库", owner_id: 1, revision: 1, search_mode: "keyword", active_index_id: null };
const skill = { id: 7, name: "文档审阅", owner_id: 1, enabled: true, current_version: 0 };
const file = { path: "SKILL.md", bytes: 12, is_text: true, sha256: "fixture", package_file: true };
const draft = { revision: 1, files: [file], settings: { visibility: "private", enabled: true } };
const paging = (items = [], total = items.length, page = 1) => ({ items, total, page, page_size: 20 });
const sessionList = "/agents/11/sessions";
const sessionDetail = `${sessionList}/${session.id}`;
const privileged = /^\/(models(?!\/available)|providers|users|runs\/workers)(\/|$)/;

async function fixture(page, role, auth = { session: 0 }) {
  const errors = [];
  const unexpected = [];
  const calls = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("console", message => { if (message.type() === "warning") errors.push(message.text()); });
  await page.route("**/api/v1/**", async route => {
    const request = route.request();
    const { pathname, searchParams } = new URL(request.url());
    const path = pathname.slice("/api/v1".length);
    const method = request.method();
    const send = (data, status = 200, message = "成功") => route.fulfill({ status, json: { code: status, data, message } });
    calls.push({ method, path, search: searchParams.toString() });
    if (path === "/auth/login") {
      auth.session += 1;
      return send({ access_token: `fixture-access-${auth.session}`, session_id: `fixture-session-${auth.session}`, expires_in: 300 });
    }
    if (path === "/auth/browser/logout") {
      auth.session = 0;
      return send(null);
    }
    if (path === "/auth/me" || path === "/auth/browser/refresh") {
      if (!auth.session) return send(null, 401, "需要登录");
      if (path === "/auth/browser/refresh") {
        if (auth.refreshCollision) {
          auth.refreshCollision = false;
          return send(null, 409, "会话令牌刚刚轮换");
        }
        return send({ access_token: `fixture-access-${auth.session}`, session_id: `fixture-session-${auth.session}`, expires_in: 300 });
      }
      if (request.headers().authorization !== `Bearer fixture-access-${auth.session}`) return send(null, 401, "需要登录");
      return send({ id: 1, username: "developer", role });
    }
    if (path === "/agents") {
      const pageNumber = Number(searchParams.get("page"));
      const items = pageNumber === 2 ? [agent] : Array.from({ length: 20 }, (_, index) => ({ ...agent, id: index + 51, name: `项目助手 ${index + 1}` }));
      return send(paging(items, 21, pageNumber));
    }
    if (path === "/agents/11") return send(agent);
    if (path === "/agents/runtime-limits") return send({ upload_max_bytes: 10485760, context_max_bytes: 20971520, max_files: 5 });
    if (path === sessionList) return send(paging([session]));
    if (path === sessionDetail) return send(session);
    if (path === `${sessionDetail}/runs`) return send(paging());
    if (path === `${sessionDetail}/approval-policy`) return send(emptySessionApprovalPolicy);
    if (path === `${sessionDetail}/metrics`) return send({
      run_count: 0, active_run_count: 0, elapsed_ms: 0, total_tokens: null, missing_duration_runs: 0, calculated_at: now,
    });
    if (path === `/agents/11/ag-ui/threads/${session.id}`) return send({ threadId: session.id, version: 1, messages: [], messageDetails: {} });
    if (path === "/workspace/threads") return send(searchParams.get("keyset") === "true" ? { items: [thread], next_before: null } : [thread]);
    if (path === `/workspace/threads/${thread.id}/stream`) {
      const snapshot = {
        ...thread, turns: [], active_turn: null, continuable_turns: [], resumed_from: {}, uncovered: {},
        coordination: { 1: { state: "completed", message: "核对账务", mode: "collaborate", summary: {
          answer: "摘录生成失败，可查看各成员原答。", summary_status: "failed", rejected_excerpts: 0,
          sources: [{ run_id: "fixture-member", turn: 1, state: "completed", name: "销售台账", task: "查账" }], missing: [],
        } } },
        cursor: "1".repeat(64), before_turn: null, next_before: null, page_turns: [1],
      };
      return route.fulfill({ contentType: "text/event-stream", body: `event: workspace.snapshot\ndata: ${JSON.stringify(snapshot)}\n\n` });
    }
    if (path === "/knowledge-bases") return send(paging([knowledge]));
    if (path === "/knowledge-bases/3") return send(knowledge);
    if (path === "/skills") return send([skill]);
    if (path === "/skills/7/workspace") return send({ skill, draft, readonly: false, versions: [] });
    if (path === "/skills/7/files") return route.fulfill({ contentType: "text/plain", body: "# 文档审阅" });
    if (["/mcp-connections", "/mcp-connections/catalog", "/mcp-connections/stdio-profiles"].includes(path)) return send([]);
    if (path === "/tools/catalog") return send({ user_tools: [], builtin: [] });
    if (path === "/runs/platform") return send({
      totals: { runs: 0, successes: 0, eligible: 0, reported_tokens: null }, items: [],
      window_started_at: now, window_ended_at: now, page: 1, size: 20, total: 0, through: Date.parse(now),
    });
    if (path === "/workflows") return send({ items: [], next_before: null });
    if (path === "/workspace/agents") return send([]);
    if (path === "/runs/workers/status") return send({ queued_runs: 0, active_workers: 1, worker_available: true });
    if (path === "/users" || path === "/memories") return send(paging());
    if (path === "/memories/settings") return send({ allow_extraction: false, allow_use: false, revision: 1, generation: 1, extraction_agent_ids: null, cleared_at: null });
    if ([
      "/agents/shared", "/models/available", `${sessionDetail}/models`, "/workspace/models", "/knowledge-bases/3/documents",
      "/knowledge-bases/3/jobs", "/models", "/providers", "/providers/kinds",
    ].includes(path)) return send([]);
    unexpected.push(`${method} ${path}`);
    return send(null, 404, "未定义的测试接口");
  });
  return { errors, unexpected, calls };
}

async function login(page, path) {
  await page.goto(`${base}${path}`);
  await page.getByLabel("用户名或邮箱").fill("developer");
  await page.getByLabel("密码", { exact: true }).fill("fixture-password");
  await page.getByRole("button", { name: /^登\s*录$/ }).click();
}

function current(page) {
  return page.getByRole("navigation", { name: "当前位置" }).locator('[aria-current="page"]');
}

async function checkLocation(page, path, title) {
  await page.waitForURL(url => `${url.pathname}${url.search}` === path);
  await current(page).filter({ hasText: title }).waitFor();
  assert.equal(await current(page).textContent(), title);
  await page.getByRole("main").locator(":scope > :not(.page-loading)").first().waitFor();
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
}

try {
  const links = [
    ["/overview", "概览"], ["/agents", "Agent"], [sessionList, agent.name], [sessionDetail, session.title],
    ["/workflows", "Workflow"], ["/workflows/new", "新建 Workflow"],
    ["/playground", "Playground"], ["/history", "执行历史"], ["/history?view=platform", "执行历史"], ["/chat", "工作区对话"], [`/chat/${thread.id}`, thread.title], ["/tools", "Tool"], ["/mcp-connections", "MCP 连接"], ["/skills", "Skill"], ["/skills/7", skill.name],
    ["/knowledge-bases", "知识库"], ["/knowledge-bases/3", knowledge.name], ["/models", "模型与供应商"],
    ["/run-monitor", "运行监控"], ["/users", "用户"], ["/memories", "个人记忆"], ["/settings", "个人设置"],
  ];
  for (const [path, title] of links) {
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, reducedMotion: "reduce" });
    const page = await context.newPage();
    const { errors, unexpected } = await fixture(page, "admin");
    try {
      await login(page, path);
      await checkLocation(page, path, title);
      await page.reload();
      await checkLocation(page, path, title);
      assert.deepEqual(errors, [], path);
      assert.deepEqual(unexpected, [], path);
    } finally { await context.close(); }
  }

  const context = await browser.newContext({ viewport: { width: 1440, height: 760 }, reducedMotion: "reduce" });
  const page = await context.newPage();
  const { errors, unexpected, calls } = await fixture(page, "user");
  await login(page, "/models");
  await checkLocation(page, "/agents", "Agent");
  for (const path of ["/users", "/run-monitor", "/unknown", "/"]) {
    await page.goto(`${base}${path}`);
    await checkLocation(page, "/agents", "Agent");
  }
  const nav = page.getByRole("navigation", { name: "主导航" });
  assert.equal(await nav.getByRole("menuitem").count(), 10);
  await nav.getByRole("link", { name: "Playground", exact: true }).click();
  await checkLocation(page, "/playground", "Playground");
  await page.goto(`${base}/agents`);
  await checkLocation(page, "/agents", "Agent");
  assert.equal(calls.filter(({ path }) => privileged.test(path)).length, 0);
  await page.keyboard.press("Tab");
  await page.getByRole("link", { name: "跳转到主内容" }).press("Enter");
  assert.equal(await page.evaluate(() => document.activeElement.id), "main-content");
  assert.equal(new URL(page.url()).hash, "");
  assert.equal(await page.evaluate(() => window.scrollY), 0);

  await page.setViewportSize({ width: 1024, height: 760 });
  const expand = page.getByRole("button", { name: "展开导航", exact: true });
  await expand.waitFor();
  assert.equal(Math.round((await page.locator(".app-sider").boundingBox()).width), 56);
  await page.screenshot({ path: screenshotPath("m4-navigation-compact.png") });
  await expand.press("Enter");
  await page.getByRole("button", { name: "收起导航", exact: true }).waitFor();
  await page.waitForFunction(() => document.querySelector(".app-sider")?.offsetWidth === 208);
  await page.setViewportSize({ width: 1440, height: 760 });
  await page.waitForFunction(() => document.documentElement.scrollHeight > innerHeight);
  await page.evaluate(() => window.scrollTo(0, 500));
  assert.equal((await page.locator(".app-header").boundingBox()).y, 0);
  assert.equal((await page.locator(".app-sider").boundingBox()).y, 0);

  const filtered = `/agents?${new URLSearchParams({ page: "2", q: "需求分析", view: "table" })}`;
  await page.goto(`${base}${filtered}`);
  await page.getByRole("button", { name: "会话", exact: true }).click();
  await checkLocation(page, sessionList, agent.name);
  await page.locator(".sessions-list-open").getByText(session.title, { exact: true }).click();
  await checkLocation(page, sessionDetail, session.title);
  assert.equal(await nav.getByRole("link", { name: "Agent", exact: true }).getAttribute("aria-current"), "location");
  await page.screenshot({ path: screenshotPath("m4-session-navigation-desktop.png") });
  await page.getByRole("navigation", { name: "当前位置" }).getByRole("link", { name: agent.name }).click();
  await checkLocation(page, sessionList, agent.name);
  await page.getByRole("navigation", { name: "当前位置" }).getByRole("link", { name: "Agent" }).click();
  await checkLocation(page, filtered, "Agent");
  await page.getByRole("table").getByText(agent.name, { exact: true }).waitFor();
  assert.equal(await page.getByRole("textbox", { name: "搜索 Agent" }).inputValue(), "需求分析");
  await page.goBack();
  await checkLocation(page, sessionList, agent.name);
  await page.goForward();
  await checkLocation(page, filtered, "Agent");

  await page.goto(`${base}/playground`);
  await page.getByRole("link", { name: /项目助手 1 / }).waitFor();
  assert.equal(await page.locator(".playground-directory .ant-pagination-next").getAttribute("title"), "下一页");
  await page.locator(".playground-directory .ant-pagination-item-2").click();
  await page.getByRole("link", { name: new RegExp(agent.name) }).waitFor();
  await page.getByRole("textbox", { name: "筛选 Agent" }).fill("需求分析");
  await page.waitForURL(url => url.pathname === "/playground" && url.searchParams.get("page") === "2" && url.searchParams.get("q") === "需求分析");
  const playground = new URL(page.url()).pathname + new URL(page.url()).search;
  await page.reload();
  const agentLink = page.getByRole("region", { name: "选择 Agent" }).getByRole("link", { name: new RegExp(agent.name) });
  await agentLink.waitFor();
  assert.equal(await page.getByRole("textbox", { name: "筛选 Agent" }).inputValue(), "需求分析");
  await agentLink.click();
  await checkLocation(page, sessionList, agent.name);
  await page.getByRole("textbox", { name: "搜索会话" }).fill("发布");
  await page.waitForURL(url => url.pathname === sessionList && url.searchParams.get("q") === "发布");
  await page.waitForFunction(() => document.querySelector('.sessions-list-open')?.textContent?.includes('发布前检查'));
  assert.equal(await nav.getByRole("link", { name: "Playground", exact: true }).getAttribute("aria-current"), "location");
  await page.getByRole("navigation", { name: "当前位置" }).getByRole("link", { name: "Playground", exact: true }).click();
  await checkLocation(page, playground, "Playground");
  await page.screenshot({ path: screenshotPath("playground-agent-page-return.png") });

  await page.goto(`${base}/skills/7`);
  await checkLocation(page, "/skills/7", skill.name);
  const editor = page.getByRole("textbox", { name: "编辑 SKILL.md", exact: true });
  await editor.fill("需要保留的草稿");
  await page.getByRole("navigation", { name: "当前位置" }).getByRole("link", { name: "Skill" }).click();
  await page.getByRole("button", { name: "继续编辑" }).click();
  assert.equal(await editor.inputValue(), "需要保留的草稿");
  await page.getByRole("navigation", { name: "当前位置" }).getByRole("link", { name: "Skill" }).click();
  await page.getByRole("button", { name: "放弃修改" }).click();
  await checkLocation(page, "/skills", "Skill");

  await page.setViewportSize({ width: 375, height: 720 });
  await page.emulateMedia({ colorScheme: "dark" });
  const toggle = page.getByRole("button", { name: "打开导航", exact: true });
  await toggle.press("Enter");
  const drawer = page.getByRole("dialog");
  await drawer.waitFor();
  await page.screenshot({ path: screenshotPath(`m4-navigation-${browserName}-mobile-dark.png`) });
  await page.keyboard.press("Escape");
  await drawer.waitFor({ state: "hidden" });
  assert.equal(await toggle.evaluate(node => node === document.activeElement), true);
  await toggle.press("Enter");
  await drawer.getByRole("menuitem", { name: "工作区对话" }).press("Enter");
  await drawer.waitFor({ state: "hidden" });
  await checkLocation(page, "/chat", "工作区对话");
  const account = page.getByRole("button", { name: /账户/ });
  await account.press("Enter");
  await page.getByRole("menuitem", { name: "个人记忆" }).click();
  await checkLocation(page, "/memories", "个人记忆");
  assert.deepEqual(errors, []);
  assert.deepEqual(unexpected, []);
  await context.close();

  for (const [width, height, colorScheme] of [[1440, 900, "light"], [1280, 800, "dark"], [768, 1024, "light"], [375, 812, "dark"], [390, 664, "light"]]) {
    const multi = await browser.newContext({ viewport: { width, height }, colorScheme });
    try {
      const first = await multi.newPage();
      const second = await multi.newPage();
      const auth = { session: 0 };
      const firstLog = await fixture(first, "user", auth);
      const secondLog = await fixture(second, "user", auth);
      const workspace = `/chat/${thread.id}`;
      await first.goto(`${base}${workspace}`);
      await first.getByLabel("用户名或邮箱").waitFor();
      await login(second, workspace);
      await checkLocation(first, workspace, thread.title);
      const summary = first.getByRole("region", { name: "本轮汇总" });
      await summary.getByText("成员摘录未生成", { exact: true }).waitFor();
      await summary.getByRole("button", { name: /销售台账/ }).waitFor();
      const composer = first.getByRole("textbox", { name: "任务内容" });
      await composer.fill("需要保留的工作区草稿");
      const refreshed = first.waitForResponse(response => response.url().endsWith("/auth/browser/refresh") && response.ok());
      // 模拟另一标签页完成同账号登录并替换共享 Cookie。
      auth.session += 1;
      auth.refreshCollision = true;
      await second.evaluate(() => {
        const channel = new BroadcastChannel("yp:auth");
        channel.postMessage("login");
        channel.close();
      });
      await refreshed;
      assert.equal(auth.refreshCollision, false);
      await checkLocation(first, workspace, thread.title);
      assert.equal(await composer.inputValue(), "需要保留的工作区草稿");
      await second.getByRole("button", { name: /账户/ }).click();
      await second.getByRole("menuitem", { name: "退出登录" }).click();
      await first.getByLabel("用户名或邮箱").waitFor();
      assert.deepEqual(firstLog.errors, []);
      assert.deepEqual(secondLog.errors, []);
    } finally { await multi.close(); }
  }
  console.log(`导航浏览器验收通过。覆盖 ${links.length} 条路由、管理员路由守卫、目录恢复、键盘和移动导航。`);
} finally {
  await browser.close();
}
