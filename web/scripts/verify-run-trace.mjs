import assert from "node:assert/strict";
import { chromium } from "playwright";
import { agUiData, agUiSse, emptySessionApprovalPolicy } from "./ag-ui-fixtures.mjs";
import { screenshotPath } from "./screenshot-paths.mjs";

const base = process.env.WEB_BASE_URL || "http://127.0.0.1:5173";
const browser = await chromium.launch({ headless: true, ...(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : { channel: "chrome" }) });
const now = "2026-12-01T09:30:00+08:00";
const started = Date.parse(now);
const ended = "2026-12-01T09:30:05+08:00";
const session = { id: "design-session", agent_id: 11, title: "订单集成调试", archived: false, model_id: 4, version: 1, create_time: now, update_time: ended };
const agent = { id: 11, name: "订单集成助手", enabled: true };
const terminal = { id: "trace-order-validation", agent_id: 11, session_id: session.id, model_id: 4, state: "completed", failure_code: null,
  create_time: now, update_time: ended, event_seq: 13, model_call_count: 2, tool_call_count: 2, reported_total_tokens: 1984,
  diagnostics: { phase: "terminal", phase_started_at: ended, observed_at: ended, reason_code: null, queue_wait_ms: 1000 } };
const ordinary = { ...terminal, id: "model-direct", agent_id: null, session_id: null, diagnostics: undefined, model_call_count: 1 };
const approval = { ...terminal, id: "pending-check", state: "waiting_for_approval", diagnostics: undefined };
const call = { call_id: "order-check", kind: "mcp", name: "validate_order", status: "succeeded", started_at: "2026-12-01T09:30:01+08:00",
  finished_at: "2026-12-01T09:30:04+08:00", elapsed_ms: 3000, sequence: 4 };
const failed = { call_id: "policy-check", kind: "knowledge", name: "退款规则检索", status: "failed", started_at: "2026-12-01T09:30:04+08:00",
  finished_at: ended, elapsed_ms: 1000, failure_code: "tool_error", failure_reason: "知识库暂时不可用。", sequence: 8 };

function frames(run) {
  const basic = [
    { type: "RUN_STARTED", threadId: run.session_id ?? "workspace-thread", runId: "attempt-first", timestamp: started },
    { type: "ACTIVITY_SNAPSHOT", messageId: "business", activityType: "y-point.run", content: { version: 1, state: "running" }, timestamp: started + 1000 },
    { type: "REASONING_MESSAGE_START", messageId: "private-reasoning", role: "reasoning", timestamp: started + 1000 },
    { type: "REASONING_MESSAGE_CONTENT", messageId: "private-reasoning", delta: "fixture-private-reasoning", timestamp: started + 1000 },
    { type: "TOOL_CALL_START", toolCallId: call.call_id, toolCallName: call.name, timestamp: started + 1000 },
    { type: "TOOL_CALL_ARGS", toolCallId: call.call_id, delta: '{"displayOnly":true,"arguments":"redacted"}', timestamp: started + 1000 },
    { type: "TOOL_CALL_END", toolCallId: call.call_id, timestamp: started + 1000 },
    { type: "ACTIVITY_SNAPSHOT", messageId: "order-check", activityType: "y-point.call", timestamp: started + 4000, content: {
      version: 1, toolCallId: call.call_id, name: call.name, kind: call.kind, status: call.status, startedAt: started + 1000, finishedAt: started + 4000,
    } },
    { type: "RUN_FINISHED", threadId: run.session_id ?? "workspace-thread", runId: "attempt-first", timestamp: started + 4000,
      outcome: { type: "interrupt", interrupts: [{ id: "approval-1", reason: "tool_approval", message: "工具调用需要你的确认" }] } },
  ];
  if (run.state === "completed") basic.push(
    { type: "RUN_STARTED", threadId: run.session_id ?? "workspace-thread", runId: "attempt-resumed", timestamp: started + 4000 },
    { type: "ACTIVITY_SNAPSHOT", messageId: "business", activityType: "y-point.run", content: { version: 1, state: "completed" }, timestamp: started + 5000 },
    { type: "RUN_FINISHED", threadId: run.session_id ?? "workspace-thread", runId: "attempt-resumed", timestamp: started + 5000, outcome: { type: "success" } },
  );
  return basic.map((event, index) => ({ sequence: index + 1, event }));
}
const runMessages = [{ role: "user", content: "核对订单并记录结果", attachments: [], artifacts: [], create_time: now },
  { role: "assistant", content: "订单金额与账单一致。", attachments: [], artifacts: [], create_time: ended }];

async function fixture(page, role = "user") {
  const requests = [], unexpected = [], errors = [];
  let revoked = false;
  let live = approval;
  const streamReads = [];
  await page.addInitScript(() => sessionStorage.setItem("yp.access_token", "fixture"));
  page.on("pageerror", error => errors.push(error.message));
  page.on("console", message => {
    if (message.type() === "warning" || message.type() === "error" && !message.text().startsWith("Failed to load resource:")) errors.push(message.text());
  });
  await page.route("**/api/v1/**", async route => {
    const { pathname, searchParams } = new URL(route.request().url());
    const path = pathname.slice("/api/v1".length);
    requests.push({ path, search: searchParams.toString(), method: route.request().method() });
    const send = (data, status = 200) => route.fulfill({ status, json: { code: status, data, message: status === 200 ? "成功" : "运行不存在" } });
    const paging = (items, total = items.length, page = 1) => ({ items, total, page, page_size: 20 });
    if (path === "/auth/me") return send({ id: 1, username: "qa", nickname: "验证账号", role });
    if (path === "/agents") return send(paging([agent]));
    if (path === "/agents/shared") return send([]);
    if (path === "/agents/11") return send(agent);
    if (path === "/agents/runtime-limits") return send({ upload_max_bytes: 10485760, context_max_bytes: 20971520, max_files: 5 });
    if (path === "/agents/11/sessions") return send(paging([session]));
    if (path === "/agents/11/sessions/" + session.id) return send(session);
    if (path === "/agents/11/ag-ui/threads/" + session.id) return send(agUiData(path, [
      ...runMessages.map((message, index) => ({ ...message, run_id: terminal.id, id: index + 1, run_state: "completed" })),
      ...Array.from({ length: 18 }, (_, index) => ({
        ...runMessages[index % 2], id: index + 3, run_id: `later-${Math.floor(index / 2)}`,
        content: `后续对话 ${index + 1}\n\n${"继续核对订单。".repeat(10)}`, run_state: "completed",
      })),
    ]));
    if (path.endsWith("/approval-policy")) return send(emptySessionApprovalPolicy);
    if (path.endsWith("/metrics")) return send({ run_count: 21, active_run_count: 0, elapsed_ms: 5000, total_tokens: 1984, missing_duration_runs: 0, calculated_at: ended });
    if (path.endsWith("/sessions/" + session.id + "/runs")) {
      const page = Number(searchParams.get("page"));
      const rows = page > 2 ? [] : page === 2 ? [terminal] : Array.from({ length: 20 }, (_, i) => ({ ...terminal, id: "first-page-run-" + i }));
      return send(paging(rows, 21, page));
    }
    if (path.endsWith("/sessions/" + session.id + "/models")) return send([]);
    if (path === "/workspace/threads") {
      const items = [{ id: "workspace-thread", title: "订单复核工作区" }];
      return send(searchParams.get("keyset") === "true" ? { items, next_before: null } : items);
    }
    if (path === "/workspace/models" || path === "/artifacts") return send([]);
    const workspacePath = "/workspace/threads/workspace-thread";
    if (path === workspacePath || path === workspacePath + "/stream") {
      const snapshot = {
        id: "workspace-thread", title: "订单复核工作区", turns: [
          { run_id: ordinary.id, name: "模型直答", title: "订单摘要", turn: 4, agent_id: null, session_id: null, state: "completed" },
          { run_id: terminal.id, name: agent.name, title: "校对账单", turn: 4, agent_id: 11, session_id: session.id, state: "completed" },
        ], model_id: null, version: 4, archived: false, coordination: {}, resumed_from: {}, active_turn: null, continuable_turns: [],
        round_numbers: { 4: 2 },
        cursor: "4".repeat(64), before_turn: Number(searchParams.get("before_turn")) || null, page_turns: [4],
        next_before: searchParams.has("before_turn") ? null : 4,
      };
      if (path === workspacePath) return send(snapshot);
      return route.fulfill({ contentType: "text/event-stream", body: `event: workspace.snapshot\ndata: ${JSON.stringify(snapshot)}\n\n` });
    }
    const [, id, suffix] = /^\/runs\/([^/]+)(.*)$/.exec(path) ?? [];
    const run = id === terminal.id ? terminal : id === ordinary.id ? ordinary : id === approval.id ? live : null;
    if (id && (!run || revoked)) return send(null, 404);
    if (run && !suffix) return send(run);
    if (suffix === "/model-calls") {
      const next = searchParams.get("after") === "4";
      return send({ model_call_count: 2, next_after: next ? null : 4, items: next
        ? [{ sequence: 7, model_id: 4, started_at: now, status: "failed", upstream_status_code: 503, operation: "summary", first_data_ms: null }]
        : [{ sequence: 4, model_id: 4, started_at: now, finished_at: ended, status: "succeeded",
          elapsed_ms: 1250, first_data_ms: 180, input_tokens: 70, output_tokens: null, total_tokens: null, operation: "chat" }] });
    }
    if (suffix === "/calls") return send(id === ordinary.id ? [] : [call, failed]);
    if (suffix === "/messages") return send(runMessages);
    if (suffix === "/knowledge-retrievals") return send([]);
    if (suffix === "/approval") return send({ id: "approval-1", run_id: id, state: run.state === "waiting_for_approval" ? "pending" : "approved",
      actions: [{ name: "validate_order", arguments_hash: "masked-digest", preview: { operation: "校验订单" } }], expires_at: null, decided_at: ended });
    if (suffix === "/ag-ui/snapshot") {
      const all = id === ordinary.id ? [] : frames(run);
      const after = Number(searchParams.get("after"));
      const page = all.slice(after, after + 4);
      return send({ run, events: page, has_more: after + page.length < all.length, through: 13, resources_complete: true,
        next_after: after + page.length, latest_sequence: all.length });
    }
    if (suffix === "/stream-ticket") return send({ expires_in: 300 });
    if (suffix === "/stream") {
      streamReads.push(performance.now());
      const after = Number(searchParams.get("after"));
      return route.fulfill({ contentType: "text/event-stream", body: agUiSse(id, frames(run), after) });
    }
    unexpected.push(path);
    return send(null, 404);
  });
  return { requests, unexpected, errors, revoke: () => { revoked = true; },
    complete: () => { live = { ...terminal, id: approval.id }; }, streamReads };
}

const overflow = page => page.evaluate(() => document.documentElement.scrollWidth > innerWidth);

try {
  for (const [width, height, theme] of [
    [1440, 900, "light"], [1280, 800, "light"], [768, 1024, "light"], [375, 812, "light"], [390, 664, "dark"],
  ]) {
    const page = await browser.newPage({ viewport: { width, height }, reducedMotion: "reduce" });
    await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
    await page.addInitScript(mode => localStorage.setItem("yp.theme", mode), theme);
    const f = await fixture(page);
    await page.goto(base + "/history?agent=11&session=" + session.id + "&page=2");
    await page.getByRole("heading", { name: "执行历史" }).waitFor();
    const row = page.getByRole("link", { name: /trace-order-validation/ });
    await row.waitFor();
    assert.equal(await overflow(page), false);
    await page.screenshot({ path: screenshotPath("execution-history-" + width + ".png"), animations: "disabled" });
    await row.click();
    const timeline = page.getByRole("region", { name: "事件时间线" });
    const mcp = timeline.getByRole("button", { name: /validate_order/ });
    await mcp.waitFor();
    await mcp.click();
    const details = width < 900 ? page.getByRole("dialog", { name: "事件详情" }) : page.getByRole("complementary", { name: "事件详情" });
    await details.getByText("已脱敏", { exact: true }).waitFor();
    await page.waitForURL("**/runs/trace-order-validation?node=call-order-check");
    const copyTarget = width < 900 ? details : page;
    await copyTarget.getByRole("button", { name: "复制追踪链接" }).click();
    await page.waitForFunction(async () => await navigator.clipboard.readText() === location.href);
    if (width >= 1230) {
      assert.equal(await page.getByRole("navigation", { name: "事件树" }).getByRole("button", { name: "validate_order" }).getAttribute("aria-pressed"), "true");
      assert.ok((await details.boundingBox()).x > (await timeline.boundingBox()).x);
    }
    assert.equal(await mcp.getAttribute("aria-pressed"), "true");
    assert.equal(await overflow(page), false);
    await page.screenshot({ path: screenshotPath("execution-trace-" + width + ".png"), animations: "disabled" });
    await page.goBack();
    await page.waitForURL("**/runs/trace-order-validation");
    if (width < 900) await details.waitFor({ state: "hidden" });
    await page.goForward();
    await details.getByText("已脱敏", { exact: true }).waitFor();
    await page.reload();
    await details.getByText("已脱敏", { exact: true }).waitFor();
    const close = async () => {
      if (width >= 900) return;
      await page.keyboard.press("Escape");
      await details.waitFor({ state: "hidden" });
    };
    await close();
    await timeline.getByRole("button", { name: /退款规则检索/ }).click();
    await details.getByText("查看失败原因").click();
    await details.getByText("知识库暂时不可用。").waitFor();
    await close();
    await timeline.getByRole("button", { name: /等待工具审批/ }).click();
    await details.getByText("masked-digest", { exact: true }).waitFor();
    await close();
    const tree = width >= 1230 ? page.getByRole("navigation", { name: "事件树" }) : timeline;
    assert.equal(f.requests.some(row => row.path.endsWith("/messages")), false);
    await tree.getByRole("button", { name: "输入、输出与产物" }).click();
    await details.getByText("订单金额与账单一致。").waitFor();
    assert.equal(await page.getByText("fixture-private-reasoning").count(), 0);
    await close();
    await page.reload();
    await mcp.waitFor();
    assert.ok(f.requests.some(row => row.path.endsWith("/ag-ui/snapshot") && row.search.includes("through=13")));
    assert.equal(f.requests.filter(row => row.method !== "GET").length, 0);
    assert.deepEqual(f.errors, []);
    assert.deepEqual(f.unexpected, []);
    await page.getByRole("navigation", { name: "当前位置" }).getByRole("link", { name: "执行历史", exact: true }).click();
    await page.waitForURL(url => url.pathname === "/history" && url.searchParams.get("page") === "2");
    await row.waitFor();
    await page.goto(base + "/history?agent=11&session=" + session.id + "&page=999");
    await page.waitForURL(url => url.pathname === "/history" && url.searchParams.get("page") === "2");
    await row.waitFor();
    assert.ok(f.requests.some(request => request.path.endsWith("/runs") && new URLSearchParams(request.search).get("page") === "999"));
    if (width < 900) {
      const copied = await page.evaluate(() => navigator.clipboard.readText());
      await page.goto(copied);
      await details.getByText("已脱敏", { exact: true }).waitFor();
      await close();
      await page.waitForURL("**/runs/trace-order-validation");
    }
    const detail = `/agents/11/sessions/${session.id}`;
    await page.goto(`${base}${detail}?q=${encodeURIComponent("订单")}#main-content`);
    const latestReply = page.getByText("订单金额与账单一致。", { exact: true });
    await latestReply.waitFor();
    const input = page.getByRole("textbox", { name: "消息内容" });
    await input.fill("从追踪返回要保留的草稿");
    await page.locator(".sessions-history").evaluate(history => { history.scrollTop = history.scrollHeight / 2; });
    await page.getByRole("button", { name: "回到最新消息" }).waitFor();
    // Activate the earlier run's link without moving the saved reading position first.
    await page.locator(`[data-trace-run="${terminal.id}"]`).getByRole("link", { name: "查看执行追踪" }).evaluate(link => link.click());
    await mcp.waitFor();
    await page.getByRole("link", { name: "返回会话", exact: true }).click();
    await page.waitForURL(url => url.pathname === detail && url.searchParams.get("q") === "订单" && url.searchParams.get("run") === terminal.id);
    await latestReply.waitFor();
    assert.equal(await input.inputValue(), "从追踪返回要保留的草稿");
    await latestReply.evaluate(reply => {
      const history = reply.closest(".sessions-history");
      const viewport = history.getBoundingClientRect();
      const bounds = reply.getBoundingClientRect();
      if (bounds.bottom <= viewport.top || bounds.top >= viewport.bottom) throw new Error("返回后未滚动到 Trace 对应回复");
    });
    await page.getByRole("navigation", { name: "当前位置" }).getByRole("link", { name: agent.name, exact: true }).click();
    await page.waitForURL(url => url.pathname === "/agents/11/sessions" && url.searchParams.get("q") === "订单" && !url.searchParams.has("run"));
    assert.deepEqual(f.errors, []);
    assert.deepEqual(f.unexpected, []);
    await page.close();
  }

  const admin = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const adminFixture = await fixture(admin, "admin");
  await admin.goto(base + "/runs/" + terminal.id + "?node=unknown-event");
  await admin.getByText("链接中的事件暂不可用").waitFor();
  await admin.getByRole("button", { name: "模型调用", exact: true }).click();
  assert.equal(adminFixture.requests.some(row => row.path === "/models/4/calls"), false);
  await admin.getByRole("button", { name: "查看模型调用记录" }).click();
  await admin.getByText("输入 70 / 输出 — / 总计 —").waitFor();
  await admin.locator('dt:has-text("首份数据") + dd', { hasText: "180 毫秒" }).waitFor();
  await admin.getByRole("button", { name: "下一页", exact: true }).click();
  await admin.getByText("503", { exact: true }).waitFor();
  await admin.locator('dt:has-text("首份数据") + dd', { hasText: "未记录" }).waitFor();
  await admin.getByRole("button", { name: "上一页", exact: true }).click();
  await admin.getByText("输入 70 / 输出 — / 总计 —").waitFor();
  assert.equal(adminFixture.requests.some(row => row.path === "/models/4/calls"), false);
  adminFixture.revoke();
  await admin.getByRole("button", { name: "刷新", exact: true }).click();
  await admin.getByText("运行记录不存在或不可访问").waitFor();
  assert.equal(await admin.getByRole("region", { name: "运行标识" }).count(), 0);
  await admin.goto(base + "/runs/" + terminal.id + "?node=io");
  await admin.getByText("运行记录不存在或不可访问").waitFor();
  assert.equal(adminFixture.requests.some(row => row.path.endsWith("/messages")), false);
  assert.deepEqual(adminFixture.errors, []);
  await admin.close();

  const workspace = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const workspaceFixture = await fixture(workspace);
  await workspace.goto(base + "/history?thread=workspace-thread");
  await workspace.getByText("第 2 轮 · 模型直答", { exact: true }).waitFor();
  await workspace.getByRole("link", { name: /model-direct/ }).click();
  await workspace.getByText("普通模型对话", { exact: true }).waitFor();
  await workspace.getByText("无独立会话", { exact: true }).waitFor();
  const relation = workspace.getByRole("region", { name: "工作区轮次" });
  await relation.getByText("订单复核工作区 · 第 2 轮", { exact: true }).waitFor();
  await relation.getByRole("link", { name: agent.name }).waitFor();
  await workspace.getByRole("button", { name: "运行摘要", exact: true }).click();
  await workspace.waitForURL(url => url.searchParams.get("node") === "run" && url.searchParams.get("thread") === "workspace-thread" && url.searchParams.get("turn") === "4");
  await relation.getByRole("link", { name: "返回工作区轮次" }).click();
  await workspace.waitForURL("**/chat/workspace-thread?turn=4&run=model-direct");
  await workspace.locator("#workspace-run-model-direct").getByRole("link", { name: "查看执行追踪" }).waitFor();
  assert.ok(workspaceFixture.requests.some(row => row.path === "/workspace/threads/workspace-thread/stream" && row.search.includes("before_turn=5")));
  await workspace.close();

  const live = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const liveFixture = await fixture(live);
  const initialStream = live.waitForRequest(request => new URL(request.url()).pathname.endsWith("/pending-check/stream"));
  await live.goto(base + "/runs/" + approval.id);
  await live.getByRole("region", { name: "运行标识" }).getByText("等待审批", { exact: true }).waitFor();
  await initialStream;
  while (liveFixture.streamReads.length < 3) {
    await live.waitForRequest(request => new URL(request.url()).pathname.endsWith("/pending-check/stream"));
  }
  const [first, second, third] = liveFixture.streamReads;
  assert.ok(second - first >= 700, "first reconnection observes its jitter floor");
  assert.ok(third - second >= 1450, "repeated drops increase the delay");
  console.log(`Run stream retried after ${Math.round(second - first)} ms and ${Math.round(third - second)} ms`);
  liveFixture.complete();
  await live.getByRole("region", { name: "运行标识" }).getByText("已完成", { exact: true }).waitFor();
  await live.getByRole("region", { name: "事件时间线" }).getByRole("button", { name: /协议尝试结束/ }).waitFor();
  assert.equal(liveFixture.requests.some(row => row.method === "POST" && !row.path.endsWith("/stream-ticket")), false);
  assert.deepEqual(liveFixture.errors, []);
  await live.close();
  console.log("执行历史与 Trace 浏览器验收通过。覆盖五种视口、分页与回跳、事件链接复制及恢复、脱敏、审批恢复、首份数据、模型权限、工作区关联及撤权。");
} finally {
  await browser.close();
}
