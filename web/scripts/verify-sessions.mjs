import { emptySessionApprovalPolicy, agUiFrames, agUiSse, agUiSnapshot, agUiData, agUiPost } from "./ag-ui-fixtures.mjs";
import { screenshotPath } from "./screenshot-paths.mjs";
import assert from "node:assert/strict";
import { chromium } from "playwright";

const baseURL = process.env.WEB_BASE_URL || "http://127.0.0.1:5173";
const browser = await chromium.launch({ headless: true, ...(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : { channel: "chrome" }) });
const envelope = (data) => ({ code: 200, message: "操作成功", data });
const now = "2026-10-30T10:00:00";

function fixture(page, shared = false, options = {}) {
  const calls = [];
  const agent = { id: 11, name: "需求分析助手", description: "需求分析", welcome_message: "请描述需求", enabled: true, default_model_id: 1, system_prompt: "仅所有者可见" };
  let sessions = [{ id: "session-a", agent_id: 11, thread_id: "thread-a", title: "需求讨论", archived: false, version: 1, create_time: now, update_time: now }];
  if (options.secondSession) sessions.push({ id: "session-b", agent_id: 11, thread_id: "thread-b", title: "第二个会话", archived: false, version: 1, create_time: now, update_time: now });
  if (options.many) sessions = [...sessions, ...Array.from({ length: 21 }, (_, index) => ({ id: `session-extra-${index}`, agent_id: 11, thread_id: `thread-extra-${index}`, title: `历史会话 ${index + 1}`, archived: Boolean(options.archiveMany), version: 1, create_time: now, update_time: now }))];
  let messages = [{ id: 1, run_id: "run-old", role: "user", content: "已有问题", create_time: now, attachments: [], artifacts: [] }, { id: 2, run_id: "run-old", role: "assistant", content: "已有回答", create_time: now, attachments: [], artifacts: [] }];
  if (options.longHistory) messages.push(...Array.from({ length: 36 }, (_, index) => ({
    id: index + 3, run_id: `run-history-${Math.floor(index / 2)}`, role: index % 2 ? "assistant" : "user",
    content: `历史消息 ${index + 1}\n\n${"需求评审记录。".repeat(12)}`, create_time: now, attachments: [], artifacts: [],
  })));
  let run = null;
  let runReads = 0;
  let submitAttempts = 0;
  let streamReads = 0;
  page.addInitScript(() => {
    sessionStorage.setItem("yp.access_token", "fixture-access");
    sessionStorage.setItem("yp.refresh_token", "fixture-refresh");
  });
  page.route("**/api/v1/**", async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    const method = route.request().method();
    const body = route.request().postData() ? JSON.parse(route.request().postData()) : null;
    calls.push({ path, method, body, search: url.search });
    let data = null;
    let status = 200;
    if (/\/sessions\/[^/]+\/approval-policy$/.test(path)) return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ code: 200, data: emptySessionApprovalPolicy }) });
    if (path === "/api/v1/agents/runtime-limits") data = { upload_max_bytes: 10485760, context_max_bytes: 20971520, max_files: 5 };
    else if (/\/sessions\/[^/]+\/metrics$/.test(path)) data = { run_count: 0, active_run_count: 0, elapsed_ms: 0, total_tokens: 0, missing_duration_runs: 0, calculated_at: new Date().toISOString() };
    else if (/\/sessions\/[^/]+\/models$/.test(path)) data = [];
    else if (path.startsWith("/api/v1/runs/") && path.endsWith("/calls")) data = [];
    else if (path === "/api/v1/auth/me") data = { id: 1, username: "tester", nickname: "测试用户", role: "user" };
    else if (path === "/api/v1/agents") data = { items: [agent], total: 1, page: 1, page_size: 20 };
    else if (path === "/api/v1/agents/shared") data = [{ id: 21, name: "共享的项目助手", owner_id: 4, enabled: false }];
    else if (path === "/api/v1/artifacts") data = [];
    else if (path === "/api/v1/agents/11" && method === "GET") {
      if (shared) status = 404;
      else data = agent;
    } else if (path === "/api/v1/agents/shared/11") data = { id: 11, name: agent.name, description: agent.description, welcome_message: agent.welcome_message, owner_id: 2, enabled: true };
    else if (path === "/api/v1/agents/11/sessions" && method === "GET") {
      const archived = url.searchParams.get("archived") === "true";
      const search = url.searchParams.get("search") || "";
      const visible = sessions.filter((item) => item.archived === archived && item.title.includes(search));
      const pageNumber = Number(url.searchParams.get("page") || 1);
      data = { items: visible.slice((pageNumber - 1) * 20, pageNumber * 20), total: visible.length, page: pageNumber, page_size: 20 };
    } else if (path === "/api/v1/agents/11/sessions" && method === "POST") {
      data = { id: `session-${sessions.length + 1}`, agent_id: 11, thread_id: `thread-${sessions.length + 1}`, title: body.title, archived: false, version: 1, create_time: now, update_time: now };
      sessions = [data, ...sessions];
      status = 201;
    } else if (/^\/api\/v1\/agents\/11\/sessions\/[^/]+$/.test(path)) {
      const id = path.split("/").at(-1);
      const item = sessions.find((entry) => entry.id === id);
      if (!item) status = 404;
      else if (method === "GET") data = item;
      else if (method === "PUT") {
        if (body.expected_version !== item.version) status = 409;
        else { Object.assign(item, body, { version: item.version + 1 }); delete item.expected_version; data = item; }
      } else if (method === "DELETE") {
        sessions = sessions.filter((entry) => entry.id !== id);
        data = {};
      }
    } else if (path.includes("/ag-ui/threads/")) {
      const threadMessages = path.endsWith("/session-b") ? [] : messages;
      data = threadMessages.filter((item) => item.id > Number(url.searchParams.get("after") || 0)).slice(0, Number(url.searchParams.get("limit") || 100));
    } else if (path.endsWith("/runs") && method === "GET") {
      const items = run && path.endsWith(`/${run.session_id}/runs`) ? [run] : [];
      data = { items, total: items.length, page: 1, page_size: 20 };
    }
    else if (path.endsWith("/ag-ui") && method === "POST") {
      submitAttempts += 1;
      if (options.failFirstSubmit && submitAttempts === 1) return route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ code: 503, message: "暂时不可用" }) });
      if (options.modelSwitchConflict) return route.fulfill({ status: 409, contentType: "application/json", body: JSON.stringify({ code: 10005, message: "会话模型已变化，请刷新后重试", data: { reason: "session_model_changed" } }) });
      const submitted = new Date().toISOString();
      run = { id: "run-new", agent_id: 11, session_id: body.threadId, state: "queued", failure_code: null, create_time: submitted, update_time: submitted };
      const item = sessions.find((entry) => entry.id === run.session_id);
      if (item) item.version += 1;
      messages = [...messages, { id: messages.at(-1).id + 1, run_id: run.id, role: "user", content: body.messages.at(-1).content, create_time: now, attachments: [], artifacts: [] }];
      return agUiPost(route, run, agUiFrames(run, [
        { event_type: 'state', state: 'queued' },
        { event_type: 'text_delta', content: '正在生成的内容' },
      ]));
    } else if (path === "/api/v1/runs/run-new/stream-ticket" && method === "POST") {
      data = { expires_in: 300 };
    } else if (path === "/api/v1/runs/run-new/ag-ui/snapshot" && method === "GET") {
      const after = Number(url.searchParams.get("after") || 0);
      const events = [
        { sequence: 1, event_type: "state", state: "queued", content: null },
        ...(options.reconnect && streamReads > 0 ? [{ sequence: 2, event_type: "text_delta", state: "running", content: "正在生成的内容" }, { sequence: 3, event_type: "text_delta", state: "running", content: "，续接成功" }] : []),
      ];
      data = agUiSnapshot(run, agUiFrames(run, events), after);
    } else if (path === "/api/v1/runs/run-new/stream" && method === "GET") {
      streamReads += 1;
      if (options.reconnect && streamReads > 1) return route.fulfill({ status: 200, contentType: "text/event-stream", body: "" });
      if (options.pollCompletesBeforeStream) await new Promise((resolve) => setTimeout(resolve, 1400));
      return route.fulfill({ status: 200, contentType: "text/event-stream", body: agUiSse(run.id, agUiFrames(run, [
        { event_type: 'state', state: 'queued' },
        { event_type: 'text_delta', content: '正在生成的内容' },
      ]), Number(url.searchParams.get('after') || 0)) });
    } else if (path === "/api/v1/runs/run-new" && method === "GET") {
      runReads += 1;
      if ((runReads >= 2 || options.pollCompletesBeforeStream) && !options.holdCompletion) {
        run = { ...run, state: "completed" };
        if (!options.pollCompletesBeforeStream && !messages.some(item => item.run_id === run.id && item.role === "assistant")) {
          messages = [...messages, { id: messages.at(-1).id + 1, run_id: run.id, role: "assistant", content: "这是最终回答", create_time: now, attachments: [], artifacts: [] }];
        }
      }
      data = run;
    } else if (path.endsWith('/ag-ui/snapshot')) {
      const runId = path.split('/')[4], saved = messages.find(item => item.run_id === runId && item.role === 'assistant');
      const historical = { id: runId, session_id: 'session-a', state: 'completed', create_time: now };
      data = agUiSnapshot(historical, agUiFrames(historical, [], { answer: saved?.content || '' }));
    } else if (path === "/api/v1/runs/run-new/cancel") {
      run = { ...run, state: "cancel_requested" };
      data = run;
    }
    await route.fulfill({ status: data === null ? status === 200 ? 404 : status : status, contentType: "application/json", body: JSON.stringify(data === null ? { code: status, message: "不存在" } : status === 201 ? { code: 201, message: "创建成功", data: agUiData(path, data) } : envelope(agUiData(path, data))) });
  });
  return { calls, getSessions: () => sessions };
}

try {
  for (const width of [1280, 375]) {
    const page = await browser.newPage({ viewport: { width, height: 850 } });
    const { calls } = fixture(page, false, { holdCompletion: true });
    await page.goto(`${baseURL}/agents/11/sessions/session-a`, { waitUntil: "networkidle" });
    const input = page.getByRole("textbox", { name: "消息内容" });
    const submissions = () => calls.filter(call => call.method === "POST" && call.path.endsWith("/ag-ui"));
    await input.fill("   ");
    await input.press("Enter");
    assert.equal(submissions().length, 0);
    await input.fill("第一行");
    await input.press("Shift+Enter");
    await page.keyboard.insertText("第");
    assert.equal(await input.inputValue(), "第一行\n第");
    assert.equal(submissions().length, 0);
    await input.evaluate(element => {
      element.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", isComposing: true, bubbles: true }));
      element.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", keyCode: 229, bubbles: true }));
      element.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", repeat: true, bubbles: true }));
    });
    assert.equal(submissions().length, 0);
    await input.fill("第一行\n第二行");
    // Two events in the same tick must create only one request.
    await input.evaluate(element => {
      element.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
      element.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    });
    await page.getByText("正在生成的内容", { exact: false }).waitFor();
    assert.equal(submissions().length, 1);
    assert.equal(submissions()[0].body.messages.at(-1).content, "第一行\n第二行");
    console.log(`${width}: Enter sends once, Shift+Enter newline, IME/empty/repeat guards passed`);
    await page.close();
  }
  for (const [width, height, theme] of [[1440, 900, "light"], [768, 1024, "light"], [390, 664, "dark"]]) {
    const page = await browser.newPage({ viewport: { width, height }, reducedMotion: "reduce" });
    const errors = [], consoleErrors = [];
    page.on("pageerror", error => errors.push(error.message));
    page.on("console", message => {
      if (message.type() === "error" && !message.text().startsWith("Failed to load resource:")) consoleErrors.push(message.text());
    });
    await page.addInitScript(mode => localStorage.setItem("yp.theme", mode), theme);
    const { calls } = fixture(page, false, { holdCompletion: true, secondSession: true });
    await page.goto(`${baseURL}/playground`);
    await page.getByRole("heading", { name: "Playground" }).waitFor();
    await page.getByRole("tab", { name: "共享给我" }).click();
    await page.getByRole("link", { name: /共享的项目助手/ }).getByText("已停用").waitFor();
    await page.getByRole("tab", { name: "我的 Agent" }).click();
    const filter = page.getByRole("textbox", { name: "筛选 Agent" });
    await filter.fill("需求");
    await page.getByRole("link", { name: /需求分析助手/ }).waitFor();
    await page.locator(".playground-directory .ant-tabs-ink-bar").evaluate(bar =>
      Promise.allSettled(bar.getAnimations().map(animation => animation.finished)));
    await page.screenshot({ path: screenshotPath(`playground-picker-${width}.png`), animations: "disabled" });
    await page.getByRole("link", { name: /需求分析助手/ }).click();
    await page.locator(".sessions-list-open").getByText("需求讨论", { exact: true }).click();
    await page.waitForURL("**/agents/11/sessions/session-a");
    const playgroundCrumb = page.getByRole("navigation", { name: "当前位置" }).getByRole("link", { name: "Playground" });
    await playgroundCrumb.click();
    assert.equal(await filter.inputValue(), "需求");
    await page.getByRole("link", { name: /需求分析助手/ }).click();
    await page.locator(".sessions-list-open").getByText("需求讨论", { exact: true }).click();
    const input = page.getByRole("textbox", { name: "消息内容" });
    const toggle = page.getByRole("button", { name: "本轮执行" });
    const panel = page.getByRole(width >= 1180 ? "complementary" : "dialog", { name: "本轮执行" });
    await input.fill("暂存的调试问题");
    await toggle.click();
    await panel.getByText("发送消息后，这里会显示本轮执行。").waitFor();
    await panel.getByRole("button", { name: width >= 1180 ? "关闭本轮执行" : "Close" }).click();
    assert.equal(await input.inputValue(), "暂存的调试问题");
    assert.equal(calls.some(call => call.path.includes("/runs/run-old/ag-ui/snapshot")), false);
    await page.getByRole("button", { name: "发送", exact: true }).click();
    await page.getByText("正在生成的内容").waitFor();
    await toggle.click();
    await panel.getByText("run-new", { exact: true }).waitFor();
    if (width >= 1180) {
      const rail = await page.locator(".sessions-rail").boundingBox();
      const conversation = await page.getByRole("region", { name: "当前会话" }).boundingBox();
      const inspector = await panel.boundingBox();
      assert.ok(rail.x < conversation.x && conversation.x < inspector.x, "宽屏按会话、消息、执行面板的顺序并排显示");
      assert.equal(inspector.y, conversation.y);
      assert.equal(inspector.height, conversation.height);
      assert.equal(inspector.width, 316);
    }
    assert.equal(calls.filter(call => call.path.endsWith("/agents/11/ag-ui") && call.method === "POST").length, 1);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
    assert.deepEqual(errors, []);
    assert.deepEqual(consoleErrors, []);
    await page.screenshot({ path: screenshotPath(`playground-inspector-${width}.png`), animations: "disabled" });
    await panel.getByRole("button", { name: width >= 1180 ? "关闭本轮执行" : "Close" }).click();
    if (width < 768) await page.getByRole("button", { name: "返回会话列表" }).click();
    await page.locator(".sessions-list-open").getByText("第二个会话", { exact: true }).click();
    await page.waitForURL("**/agents/11/sessions/session-b");
    await input.waitFor();
    assert.equal(await input.inputValue(), "");
    await toggle.click();
    await panel.getByText("发送消息后，这里会显示本轮执行。").waitFor();
    await page.close();
  }
  console.log("Playground: Agent picking, draft preservation and run inspector passed on desktop, tablet and mobile");

  for (const width of [1280, 390]) {
    const page = await browser.newPage({ viewport: { width, height: 664 }, reducedMotion: "reduce" });
    fixture(page, false, { secondSession: true, longHistory: true });
    let denied = false;
    let failHistory = false;
    await page.route("**/api/v1/agents/11/sessions/session-a", route => denied
      ? route.fulfill({ status: 403, json: { code: 403, message: "会话授权已撤销" } })
      : route.fallback());
    await page.route("**/api/v1/agents/11/ag-ui/threads/session-a**", route => failHistory
      ? route.fulfill({ status: 503, json: { code: 503, message: "暂时无法读取历史" } })
      : route.fallback());
    await page.goto(`${baseURL}/playground`);
    await page.getByRole("link", { name: /需求分析助手/ }).click();
    await page.locator(".sessions-list-open", { hasText: "需求讨论" }).click();
    const input = page.getByRole("textbox", { name: "消息内容" });
    const history = page.locator(".sessions-history");
    const sessionRow = title => page.locator(".sessions-list-open", { hasText: title });
    async function switchTo(title, waitForDetail = true) {
      if (width < 768 && await input.isVisible()) await page.getByRole("button", { name: "返回会话列表" }).click();
      await sessionRow(title).click();
      await page.waitForURL(`**/agents/11/sessions/${title === "需求讨论" ? "session-a" : "session-b"}`);
      if (waitForDetail) await page.locator(".sessions-current-title").getByText(title, { exact: true }).waitFor();
    }
    async function checkRestored(draft, position) {
      await page.getByText(/历史消息 36/).waitFor();
      assert.equal(await input.inputValue(), draft);
      await page.waitForFunction(expected => Math.abs(document.querySelector(".sessions-history").scrollTop - expected) < 2, position);
    }
    await page.getByText(/历史消息 36/).waitFor();
    await input.fill("会话 A 的未发送内容");
    const position = await history.evaluate(element => {
      element.scrollTop = Math.floor((element.scrollHeight - element.clientHeight) / 2);
      return element.scrollTop;
    });
    await page.getByRole("button", { name: "回到最新消息" }).waitFor();
    await switchTo("第二个会话");
    await input.waitFor();
    assert.equal(await input.inputValue(), "");
    await input.fill("会话 B 的草稿");
    await switchTo("需求讨论");
    await checkRestored("会话 A 的未发送内容", position);
    await page.getByRole("navigation", { name: "当前位置" }).getByRole("link", { name: "Playground" }).click();
    await page.getByRole("link", { name: /需求分析助手/ }).click();
    await page.setViewportSize({ width, height: 620 });
    failHistory = true;
    await sessionRow("需求讨论").click();
    const historyError = page.getByRole("alert").filter({ hasText: "暂时无法读取历史" });
    await historyError.waitFor();
    assert.equal(await input.inputValue(), "会话 A 的未发送内容");
    failHistory = false;
    await history.locator(".sessions-alert", { hasText: "暂时无法读取历史" }).getByRole("button", { name: /重\s*试/ }).click();
    await checkRestored("会话 A 的未发送内容", position);
    await page.screenshot({ path: screenshotPath(`session-reading-position-${width}.png`), animations: "disabled" });
    await page.getByRole("button", { name: "发送", exact: true }).click();
    await page.getByText("这是最终回答").waitFor();
    await switchTo("第二个会话");
    await input.waitFor();
    assert.equal(await input.inputValue(), "会话 B 的草稿");
    await switchTo("需求讨论");
    await input.waitFor();
    assert.equal(await input.inputValue(), "");
    await input.fill("撤权后应清除");
    await switchTo("第二个会话");
    denied = true;
    await switchTo("需求讨论", false);
    await page.getByText("会话授权已撤销", { exact: true }).waitFor();
    assert.equal(await input.count(), 0);
    denied = false;
    await page.getByRole("button", { name: "返回列表", exact: true }).click();
    await switchTo("第二个会话");
    await input.waitFor();
    await switchTo("需求讨论");
    await input.waitFor();
    assert.equal(await input.inputValue(), "");
    if (width >= 768) {
      await page.route("**/api/v1/auth/browser/logout", route => route.fulfill({ json: envelope(null) }));
      await page.route("**/api/v1/auth/login", route => route.fulfill({ json: envelope({ access_token: "fixture-signed-in" }) }));
      await input.fill("刚退出的账号的草稿");
      await page.getByRole("button", { name: "账户：测试用户" }).click();
      await page.getByRole("menuitem", { name: "退出登录", exact: true }).click();
      await page.getByRole("textbox", { name: "用户名或邮箱" }).fill("tester");
      await page.getByLabel("密码", { exact: true }).fill("fixture-password");
      await page.getByRole("button", { name: /^登\s*录$/ }).click();
      await input.waitFor();
      assert.equal(await input.inputValue(), "");
    }
    await page.close();
  }
  console.log("session view: restores drafts and reading position after navigation and a history retry, clears after send, denial and logout");
  const racePage = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  const raceFixture = fixture(racePage, false, { pollCompletesBeforeStream: true });
  await racePage.goto(`${baseURL}/agents/11/sessions/session-a`, { waitUntil: "networkidle" });
  await racePage.getByRole("textbox", { name: "消息内容" }).fill("流式竞态");
  await racePage.getByRole("button", { name: "发送" }).click();
  await racePage.getByText("正在生成的内容").waitFor({ timeout: 5000 });
  assert.ok(raceFixture.calls.some((call) => call.path === "/api/v1/agents/11/ag-ui" && call.method === "POST"));
  assert.equal(raceFixture.calls.filter((call) => call.path === "/api/v1/runs/run-new" && call.method === "GET").length, 1);
  console.log("race: SSE preview survives early status completion");
  await racePage.close();

  for (const [name, width, height] of [["desktop", 1280, 800], ["mobile", 375, 812]]) {
    const streamingPage = await browser.newPage({ viewport: { width, height } });
    const streamingFixture = fixture(streamingPage, false, { holdCompletion: true });
    await streamingPage.goto(`${baseURL}/agents/11/sessions/session-a`, { waitUntil: "networkidle" });
    await streamingPage.getByRole("textbox", { name: "消息内容" }).fill("请逐步回答");
    await streamingPage.getByRole("button", { name: "发送" }).click();
    await streamingPage.getByText("正在生成的内容").waitFor({ timeout: 5000 });
    assert.ok(streamingFixture.calls.some((call) => call.path === "/api/v1/agents/11/ag-ui" && call.method === "POST"));
    assert.equal(await streamingPage.evaluate(() => document.documentElement.scrollWidth), width);
    await streamingPage.screenshot({ path: screenshotPath(`y-point-streaming-${name}.png`), fullPage: true });
    console.log(`${name}: partial answer visible before run completion`);
    await streamingPage.close();
  }

  const reconnectPage = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  const reconnectFixture = fixture(reconnectPage, false, { holdCompletion: true, reconnect: true });
  await reconnectPage.goto(`${baseURL}/agents/11/sessions/session-a`, { waitUntil: "networkidle" });
  await reconnectPage.getByRole("textbox", { name: "消息内容" }).fill("断线后继续");
  await reconnectPage.getByRole("button", { name: "发送" }).click();
  await reconnectPage.getByText("正在生成的内容，续接成功").waitFor({ timeout: 7000 });
  assert.equal(await reconnectPage.locator(".sessions-messages").last().getByText("正在生成的内容，续接成功").count(), 1);
  assert.ok(reconnectFixture.calls.some((call) => call.path === "/api/v1/runs/run-new/ag-ui/snapshot" && call.search.includes("after=4")));
  console.log("stream: snapshot reconnect resumes without duplicate text");
  await reconnectPage.close();

  for (const [name, width, height] of [["desktop", 1280, 800], ["mobile", 375, 812]]) {
    const page = await browser.newPage({ viewport: { width, height }, deviceScaleFactor: 1 });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    const { calls } = fixture(page);
    await page.goto(`${baseURL}/agents/11/sessions`, { waitUntil: "networkidle" });
    await page.locator(".sessions-list-open", { hasText: "需求讨论" }).waitFor();
    await page.screenshot({ path: screenshotPath(`web-sessions-list-${name}.png`), fullPage: true });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
    await page.locator(".sessions-list-open", { hasText: "需求讨论" }).click();
    await page.getByText("已有回答").waitFor();
    await page.screenshot({ path: screenshotPath(`web-sessions-chat-${name}.png`), fullPage: true });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
    await page.getByRole("textbox", { name: "消息内容" }).fill("新的问题");
    await page.getByRole("button", { name: "发送" }).click();
    await page.getByText("这是最终回答").waitFor({ timeout: 10000 });
    const submitted = calls.find((call) => call.method === "POST" && call.path.endsWith("/ag-ui"));
    assert.equal(submitted.body.messages.at(-1).content, "新的问题");
    assert.equal(submitted.body.forwardedProps.artifact_ids.length, 0);
    assert.ok(submitted.body.runId);
    assert.equal(calls.filter((call) => call.method === "POST" && call.path.endsWith("/ag-ui")).length, 1);
    if (name === "desktop") {
      await page.getByRole("button", { name: "当前会话操作" }).click();
      await page.getByText("重命名", { exact: true }).click();
      await page.getByRole("textbox", { name: "新标题" }).fill("需求评审");
      await page.locator(".ant-modal:visible .ant-modal-footer .ant-btn-primary").click();
      await page.getByText("需求评审").first().waitFor();
      await page.locator(".ant-modal:visible").waitFor({ state: "hidden" });
      assert.equal(calls.find((call) => call.method === "PUT" && call.body?.title === "需求评审")?.body.expected_version, 2);
      await page.getByRole("button", { name: "当前会话操作" }).click();
      await page.getByText("归档", { exact: true }).click();
      await page.locator(".sessions-current-title .ant-tag").getByText("已归档").waitFor();
      await page.getByRole("menuitem", { name: "归档", exact: true }).waitFor({ state: "hidden" });
      assert.equal(await page.getByRole("textbox", { name: "消息内容" }).isDisabled(), true);
      await page.getByRole("button", { name: "当前会话操作" }).click();
      await page.getByText("恢复", { exact: true }).click();
      await page.locator(".sessions-current-title .ant-tag").getByText("已归档").waitFor({ state: "hidden" });
      await page.getByRole("menuitem", { name: "恢复", exact: true }).waitFor({ state: "hidden" });
      await page.getByRole("button", { name: "当前会话操作" }).click();
      await page.getByText("删除", { exact: true }).click();
      await page.locator(".ant-modal:visible .ant-modal-footer .ant-btn-primary").click();
      await page.getByText("选择或新建会话").waitFor();
    } else {
      await page.getByRole("button", { name: "返回会话列表" }).click();
      await page.getByRole("button", { name: "新建会话" }).click();
      await page.getByRole("textbox", { name: "会话标题" }).fill("第二个会话");
      await page.locator(".ant-modal:visible .ant-modal-footer .ant-btn-primary").click();
      await page.locator(".sessions-current-title").getByText("第二个会话").waitFor();
      assert.equal(calls.find((call) => call.method === "POST" && call.path === "/api/v1/agents/11/sessions")?.body.title, "第二个会话");
    }
    assert.deepEqual(errors, []);
    console.log(`${name}: session list, messages, send and management passed`);
    await page.close();
  }

  const page = await browser.newPage({ viewport: { width: 375, height: 812 } });
  fixture(page, true);
  await page.goto(`${baseURL}/agents/11/sessions`, { waitUntil: "networkidle" });
  await page.locator(".sessions-list-open", { hasText: "需求讨论" }).waitFor();
  assert.equal(await page.getByText("仅所有者可见").count(), 0);
  console.log("shared: recipient session access without system prompt passed");
  await page.close();

  const retryPage = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  const retryFixture = fixture(retryPage, false, { failFirstSubmit: true });
  await retryPage.goto(`${baseURL}/agents/11/sessions/session-a`, { waitUntil: "networkidle" });
  await retryPage.getByRole("textbox", { name: "消息内容" }).fill("保留提交键");
  await retryPage.getByRole("button", { name: "发送" }).click();
  await retryPage.getByRole("button", { name: "重试提交" }).click();
  await retryPage.getByText("这是最终回答").waitFor({ timeout: 10000 });
  const attempts = retryFixture.calls.filter((call) => call.method === "POST" && call.path.endsWith("/ag-ui"));
  assert.equal(attempts.length, 2);
  assert.deepEqual(attempts[0].body, attempts[1].body);
  console.log("retry: identical request key and payload passed");
  await retryPage.close();

  const conflictPage = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  fixture(conflictPage, false, { modelSwitchConflict: true });
  await conflictPage.goto(`${baseURL}/agents/11/sessions/session-a`, { waitUntil: "networkidle" });
  await conflictPage.getByRole("textbox", { name: "消息内容" }).fill("使用新模型继续");
  await conflictPage.getByRole("button", { name: "发送" }).click();
  await conflictPage.getByText("会话模型已变化，请刷新后重试；已保留输入，请确认会话最新状态后重新发送", { exact: true }).waitFor();
  assert.equal(await conflictPage.getByRole("textbox", { name: "消息内容" }).inputValue(), "使用新模型继续");
  assert.equal(await conflictPage.getByRole("dialog").count(), 0);
  assert.equal(await conflictPage.getByRole("button", { name: "重试提交" }).count(), 0);
  console.log("model selection conflict: refresh and preserve draft passed");
  await conflictPage.close();

  const switchPage = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  fixture(switchPage, false, { secondSession: true });
  let sessionReads = 0;
  let releaseRefresh;
  let refreshStarted;
  const refreshGate = new Promise((resolve) => { releaseRefresh = resolve; });
  const refreshSeen = new Promise((resolve) => { refreshStarted = resolve; });
  await switchPage.route("**/api/v1/agents/11/sessions/session-a", async (route) => {
    if (route.request().method() === "GET" && ++sessionReads === 2) {
      refreshStarted();
      await refreshGate;
    }
    await route.fallback();
  });
  await switchPage.goto(`${baseURL}/agents/11/sessions/session-a`, { waitUntil: "networkidle" });
  await switchPage.getByRole("button", { name: "刷新会话" }).click();
  await refreshSeen;
  await switchPage.locator(".sessions-list-open", { hasText: "第二个会话" }).click();
  await switchPage.locator(".sessions-current-title", { hasText: "第二个会话" }).waitFor();
  const delayedResponse = switchPage.waitForResponse((response) => response.url().endsWith("/agents/11/sessions/session-a"));
  releaseRefresh();
  await delayedResponse;
  await switchPage.waitForTimeout(50);
  assert.equal(await switchPage.locator(".sessions-current-name strong").innerText(), "第二个会话");
  console.log("switch: stale session refresh ignored");
  await switchPage.close();

  const pagingPage = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  const pagingFixture = fixture(pagingPage, false, { many: true });
  await pagingPage.goto(`${baseURL}/agents/11/sessions`, { waitUntil: "networkidle" });
  const secondPage = pagingPage.waitForResponse(response => {
    const url = new URL(response.url());
    return url.pathname === "/api/v1/agents/11/sessions" && url.searchParams.get("page") === "2";
  });
  await pagingPage.locator(".ant-pagination-item-2").click();
  await pagingPage.waitForURL(`${baseURL}/agents/11/sessions?page=2`);
  await secondPage;
  await pagingPage.locator(".sessions-list-open", { hasText: "历史会话 21" }).waitFor();
  assert.ok(pagingFixture.calls.some((call) => call.path === "/api/v1/agents/11/sessions" && call.search.includes("page=2")));
  const searchResponse = pagingPage.waitForResponse((response) => {
    const url = new URL(response.url());
    return url.pathname === "/api/v1/agents/11/sessions" && url.searchParams.get("search") === "需求";
  });
  await pagingPage.getByPlaceholder("搜索标题").fill("需求");
  await searchResponse;
  assert.equal(new URL(pagingPage.url()).searchParams.has("page"), false);
  await pagingPage.locator(".sessions-list-open", { hasText: "需求讨论" }).waitFor();
  assert.ok(pagingFixture.calls.some((call) => call.path === "/api/v1/agents/11/sessions" && call.search.includes("search=%E9%9C%80%E6%B1%82")));
  console.log("directory: server pagination and search passed");
  await pagingPage.close();

  const mobile = await browser.newPage({ viewport: { width: 375, height: 812 }, reducedMotion: "reduce" });
  const mobileFixture = fixture(mobile, false, { many: true, archiveMany: true });
  const directory = `${baseURL}/agents/11/sessions`;
  const row = mobile.locator(".sessions-list-open", { hasText: "历史会话 21" });
  const archivedPage = url => url.pathname === "/agents/11/sessions" && url.searchParams.get("archive") === "1"
    && url.searchParams.get("q") === "历史会话" && url.searchParams.get("page") === "2";
  await mobile.goto(directory);
  await mobile.getByRole("tab", { name: "已归档" }).click();
  await mobile.locator(".sessions-list-open", { hasText: "历史会话 1" }).first().waitFor();
  await mobile.getByRole("textbox", { name: "搜索会话" }).fill("历史会话");
  await mobile.waitForResponse(response => new URL(response.url()).searchParams.get("search") === "历史会话");
  await mobile.locator(".ant-pagination-item-2").click();
  await mobile.waitForURL(archivedPage);
  await row.waitFor();
  await mobile.goBack();
  await mobile.waitForURL(url => url.searchParams.get("q") === "历史会话" && !url.searchParams.has("page"));
  await mobile.locator(".sessions-list-open", { hasText: "历史会话 1" }).first().waitFor();
  await mobile.goForward(); await mobile.waitForURL(archivedPage); await row.waitFor();
  await row.click();
  await mobile.locator(".sessions-current-title .ant-tag").getByText("已归档").waitFor();
  await mobile.reload();
  await mobile.getByRole("button", { name: "返回会话列表", exact: true }).click();
  await mobile.waitForURL(archivedPage); await row.waitFor();
  assert.equal(await mobile.getByRole("textbox", { name: "搜索会话" }).inputValue(), "历史会话");
  assert.equal(await mobile.evaluate(() => document.documentElement.scrollWidth), 375);
  await mobile.screenshot({ path: screenshotPath("web-sessions-archived-page-mobile.png"), animations: "disabled" });
  assert.ok(mobileFixture.calls.some(call => {
    const query = new URLSearchParams(call.search);
    return call.path === "/api/v1/agents/11/sessions" && query.get("archived") === "true" && query.get("page") === "2" && query.get("search") === "历史会话";
  }));
  await mobile.goto(`${directory}/session-extra-20`);
  await mobile.waitForURL(url => url.searchParams.get("archive") === "1");
  await mobile.getByRole("button", { name: "返回会话列表", exact: true }).click();
  await mobile.waitForURL(`${directory}?archive=1`);
  await mobile.goto(`${directory}?archive=1&q=${encodeURIComponent("历史会话")}&page=99`);
  await mobile.waitForURL(archivedPage); await row.waitFor();
  console.log("directory: archived deep links, reload, history and mobile return passed");
  await mobile.close();
} finally {
  await browser.close();
}
