import assert from "node:assert/strict";
import { chromium, firefox, webkit } from "playwright";

const baseURL = process.env.WEB_BASE_URL || "http://127.0.0.1:5173";
const browserName = process.env.YP_VERIFY_BROWSER || "chrome";
const engines = { chrome: chromium, chromium, firefox, webkit };
const engine = engines[browserName];
assert.ok(Object.hasOwn(engines, browserName), `未知的浏览器 ${browserName}`);
const browser = await engine.launch({
  headless: true,
  ...(browserName === "chrome" && (process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : { channel: "chrome" })),
});
console.log(`浏览器 ${browserName} ${browser.version()}`);
const cursor = { updated_at: "2026-12-05T10:00:00.123456", id: "3968f1a3-2918-4816-a480-0ac857ac87cb" };
const envelope = (data) => ({ code: 200, message: "操作成功", data });
const thread = (id, title) => ({ id, title, archived: false, model_id: null, version: 1 });
const answer = "📊 第一段是背景。\n退款金额已按财务台账核实。\n最后一段。";
const quote = "退款金额已按财务台账核实。";
const quoteStart = Array.from(answer.slice(0, answer.indexOf(quote))).length;
const memberRun = "00000000-0000-0000-0000-000000000024";
const memberSession = "00000000-0000-0000-0000-000000000011";
const reasons = [
  ["continuation", "续跑"], ["consult_all", "同题征询"], ["exact_mention", "点名命中"],
  ["model_fallback", "普通模型回复"], ["agent_catalog", "目录查询"],
];

try {
  for (const [index, [width, height]] of [[1440, 900], [1280, 800], [768, 1024], [390, 664], [375, 812]].entries()) {
    const context = await browser.newContext({ viewport: { width, height }, reducedMotion: "reduce" });
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(() => {
      sessionStorage.setItem("yp.access_token", "fixture-access");
      sessionStorage.setItem("yp.refresh_token", "fixture-refresh");
    });
    let failNext = true;
    let pageRequests = 0;
    let revoked = false;
    const submissions = [];
    const retiredSubmissions = [];
    await page.route("**/api/v1/**", route => {
      const { pathname, searchParams } = new URL(route.request().url());
      if (pathname === "/api/v1/auth/me") {
        return route.fulfill({ json: envelope({ id: 1, username: "tester", nickname: "测试用户", role: "admin" }) });
      }
      if (pathname === "/api/v1/workspace/models") return route.fulfill({ json: envelope([]) });
      if (pathname === "/api/v1/workspace/agents") return route.fulfill({ json: envelope([{ id: 11, name: "验收成员" }]) });
      if (pathname.endsWith("/ag-ui/capabilities")) return route.fulfill({ json: { custom: { yPoint: { capabilitySelection: true } } } });
      if (pathname.endsWith("/mcp-connections/catalog")) return route.fulfill({ json: envelope([]) });
      if (pathname.endsWith("/skills")) return route.fulfill({ json: envelope([{ id: 12, name: "acceptance" }]) });
      if (pathname === "/api/v1/agents/11") return route.fulfill({ json: envelope({ id: 11, name: "验收成员" }) });
      if (pathname.endsWith(`/sessions/${memberSession}`)) return route.fulfill({ json: envelope({ ...thread(memberSession, "原始任务"), agent_id: 11 }) });
      if (pathname.endsWith(`/sessions/${memberSession}/runs`)) return route.fulfill({ json: envelope({ items: [] }) });
      if (pathname.endsWith(`/sessions/${memberSession}/models`)) return route.fulfill({ json: envelope([]) });
      if (pathname.endsWith(`/ag-ui/threads/${memberSession}`)) return route.fulfill({ json: envelope({
        messages: [{ id: "answer", role: "assistant", content: answer }],
        messageDetails: { answer: { id: 1, run_id: memberRun, create_time: "2026-12-07T08:00:00", attachments: [], artifacts: [] } },
      }) });
      if (/^\/api\/v1\/workspace\/threads\/[^/]+\/ag-ui$/.test(pathname)) {
        retiredSubmissions.push(pathname);
        return route.fulfill({ status: 404 });
      }
      if (pathname === `/api/v1/workspace/threads/${cursor.id}/dispatch`) {
        const input = route.request().postDataJSON();
        submissions.push(input);
        if (submissions.length === 1) {
          return route.fulfill({ status: 503, json: { code: 503, message: "提交暂不可用" } });
        }
        return route.fulfill({ json: envelope({ focus_turn: 26, notice: "已定位当前轮次，可查看最新进度。" }) });
      }
      if (pathname === `/api/v1/workspace/threads/${cursor.id}/stream`) {
        const before = Number(searchParams.get("before_turn")) || null;
        const turn = before ? 24 : 26;
        const reasonType = before ? (index === 0 ? "manual_selection" : "semantic_match") : reasons[index][0];
        const source = { run_id: memberRun, turn: 24, name: "验收成员", task: "复核退款", state: "completed" };
        const summary = {
          answer: revoked ? "" : `复核结果\n\n### 成员交付摘录\n\n[1]\n\n> ${quote}`,
          sources: revoked ? [] : [source], missing: [],
          excerpt_refs: revoked ? [] : [{ source_id: memberRun, start: quoteStart, end: quoteStart + Array.from(quote).length }],
        };
        const snapshot = {
          ...thread(cursor.id, "最新对话"), version: 27,
          turns: before && !revoked ? [{ ...source, agent_id: 11, session_id: memberSession, title: "原始任务" }] : [],
          active_turn: 26, continuable_turns: [], uncovered: {},
          next_before: before ? null : 26, before_turn: before, cursor: (revoked ? "a" : String(turn)).repeat(revoked ? 64 : 32), page_turns: [turn],
          resumed_from: before ? {} : { 26: 24 }, round_numbers: before ? { 24: 20 } : { 24: 20, 26: 21 },
          routing: { [turn]: { reason_type: reasonType, reason: "依据本轮派发记录" } },
          coordination: { [turn]: { state: "completed", message: before ? "原始任务" : "继续原任务", mode: "auto", summary: before ? null : summary } },
        };
        const last = route.request().headers()["last-event-id"];
        if (last === snapshot.cursor) return route.fulfill({ contentType: "text/event-stream", body: ": heartbeat\n\n" });
        return route.fulfill({
          contentType: "text/event-stream",
          body: `id: ${snapshot.cursor}\nevent: workspace.snapshot\ndata: ${JSON.stringify(snapshot)}\n\n`,
        });
      }
      if (pathname !== "/api/v1/workspace/threads") {
        return route.fulfill({ status: 404, json: { code: 404, message: "未定义的测试接口" } });
      }
      assert.equal(searchParams.get("keyset"), "true");
      assert.equal(searchParams.has("offset"), false);
      if (searchParams.get("archived") === "true") {
        assert.equal(searchParams.has("before_id"), false);
        return route.fulfill({ json: envelope({ items: [], next_before: null }) });
      }
      if (searchParams.has("before_id")) {
        assert.equal(searchParams.get("before_id"), cursor.id);
        assert.equal(searchParams.get("before_updated_at"), cursor.updated_at);
        pageRequests++;
        if (failNext) {
          failNext = false;
          return route.fulfill({ status: 503, json: { code: 503, message: "目录暂不可用" } });
        }
        return route.fulfill({ json: envelope({ items: [thread("old", "早期对话")], next_before: null }) });
      }
      return route.fulfill({ json: envelope({ items: [thread(cursor.id, "最新对话")], next_before: cursor }) });
    });

    await page.goto(`${baseURL}/chat`);
    const directory = page.getByRole("complementary", { name: "主对话列表" });
    const latest = directory.getByRole("link", { name: "最新对话" });
    const earlier = directory.getByRole("link", { name: "早期对话" });
    const next = directory.getByRole("button", { name: "下一页" });
    const previous = directory.getByRole("button", { name: "上一页" });
    await latest.waitFor();
    assert.equal(await previous.isDisabled(), true);
    await next.press("Enter");
    await directory.getByText("目录暂不可用").waitFor();
    await directory.getByRole("button", { name: /重\s*试/ }).click();
    await earlier.waitFor();
    assert.equal(await next.isDisabled(), true);
    assert.equal(pageRequests, 2);
    await previous.press("Enter");
    await latest.waitFor();
    for (const colorScheme of ["light", "dark"]) {
      await page.emulateMedia({ colorScheme });
      await page.waitForFunction(mode => document.documentElement.dataset.theme === mode, colorScheme);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
      assert.equal(await latest.isVisible(), true);
    }
    await directory.getByRole("tab", { name: "已归档" }).click();
    await directory.getByText("暂无已归档的对话").waitFor();
    await directory.getByRole("tab", { name: "进行中" }).click();
    await latest.waitFor();
    await latest.click();
    const currentRound = page.getByRole("article", { name: "第 21 轮", exact: true });
    await currentRound.getByText(/接续第 20 轮/).waitFor();
    await currentRound.getByText(reasons[index][1], { exact: true }).waitFor();
    await currentRound.locator("blockquote").getByRole("button", { name: "定位验收成员的摘录" }).press("Enter");
    const originalRound = page.getByRole("article", { name: "第 20 轮", exact: true });
    await originalRound.getByText(index === 0 ? "用户指定" : "职责匹配", { exact: true }).waitFor();
    const highlighted = originalRound.locator("mark");
    await highlighted.waitFor();
    assert.equal(await highlighted.textContent(), quote);
    assert.equal(await highlighted.evaluate(node => document.activeElement === node), true);
    revoked = true;
    await highlighted.waitFor({ state: "detached" });
    await page.getByRole("combobox", { name: "Agent 协同模式" }).press("ArrowDown");
    await page.getByText("指定 Agent", { exact: true }).click();
    await page.getByRole("combobox", { name: "指定 Agent" }).click();
    await page.getByText("验收成员 · #11", { exact: true }).click();
    await page.getByRole("button", { name: "本轮能力", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "本轮能力" });
    await dialog.getByRole("checkbox", { name: "指定本轮 Skill" }).check();
    await dialog.getByRole("combobox", { name: "本轮 Skill" }).click();
    await page.getByText("acceptance", { exact: true }).click();
    await dialog.getByRole("button", { name: "应用到本轮" }).click();
    const input = page.getByRole("textbox", { name: "任务内容" });
    await input.fill("Please go on!");
    await input.press("Enter");
    await page.getByText("提交暂不可用").waitFor();
    assert.equal(await input.inputValue(), "Please go on!");
    await page.getByRole("button", { name: "重试提交" }).click();
    await page.getByText("已定位当前轮次，可查看最新进度。").waitFor();
    assert.equal(await input.inputValue(), "");
    assert.deepEqual(retiredSubmissions, [], "工作区发送和重试应使用派发接口");
    assert.equal(submissions.length, 2);
    assert.deepEqual(submissions[0], submissions[1]);
    assert.equal(submissions[0].mode, "manual");
    assert.equal(submissions[0].agent_id, 11);
    assert.deepEqual(submissions[0].skill_ids, [12]);
    assert.equal(submissions[0].mcp_connection_ids, undefined);
    assert.equal(submissions[0].message, "Please go on!");
    assert.match(submissions[0].request_id, /^[a-f0-9-]{36}$/);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
    assert.deepEqual(errors, []);
    await context.close();
    console.log(`Workspace routing reasons, excerpt navigation, revocation and dispatch retry passed at ${width}×${height} in both themes`);
  }
} finally {
  await browser.close();
}
