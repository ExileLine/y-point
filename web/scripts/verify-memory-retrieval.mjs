import assert from "node:assert/strict";
import { chromium } from "playwright";
import { agUiData, agUiFrames, agUiSnapshot, emptySessionApprovalPolicy } from "./ag-ui-fixtures.mjs";

const base = process.env.WEB_BASE_URL || "http://127.0.0.1:5173";
const browser = await chromium.launch({ headless: true, ...(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : { channel: "chrome" }) });
const at = "2026-12-01T13:45:00+08:00";
const envelope = (route, data, status = 200) => route.fulfill({ status, json: { code: status, message: "测试响应", data } });

try {
  for (const width of [1280, 375]) {
    const page = await browser.newPage({ viewport: { width, height: 900 }, reducedMotion: "reduce" });
    await page.addInitScript(() => sessionStorage.setItem("yp.access_token", "fixture"));
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    const session = { id: "memory-test", agent_id: 11, title: "记忆检索会话", model_id: 4, archived: false, version: 1, create_time: at, update_time: at };
    const run = { id: "run-memory", session_id: session.id, agent_id: 11, model_id: 4, state: "completed", create_time: at, update_time: at };
    const automatic = width === 375;
    const calls = automatic ? [] : ["hit", "no-match"].map(id => ({ call_id: id, kind: "memory", name: "个人记忆检索", status: "succeeded", elapsed_ms: 50, started_at: at }));
    const events = automatic ? [{ event_type: "memory_auto_injected" }] : [];
    let evidence = [
      { sequence: 4, call_id: "hit", mode: automatic ? "automatic" : "search", status: "hit", references: [{ id: "memory-1", title: "周报签名", source: automatic ? "extracted" : "manual", scope: "agent", version: 1 }] },
      ...(automatic ? [] : [{ sequence: 8, call_id: "no-match", status: "no_match", references: [] }]),
    ];
    let responseStatus = 200;
    let reads = 0;
    await page.route("**/api/v1/**", route => {
      const { pathname: path, searchParams } = new URL(route.request().url());
      if (path.endsWith("/auth/me")) return envelope(route, { id: 1, username: "tester", role: "user" });
      if (path === "/api/v1/agents/11") return envelope(route, { id: 11, name: "记忆助手", enabled: true, default_model_id: 4 });
      if (path.endsWith("/approval-policy")) return envelope(route, emptySessionApprovalPolicy);
      if (path.endsWith("/runtime-limits")) return envelope(route, { max_files: 5 });
      if (path.endsWith("/sessions")) return envelope(route, { items: [session], total: 1, page: 1, page_size: 20 });
      if (path.endsWith("/sessions/memory-test")) return envelope(route, session);
      if (path.endsWith("/memory-test/runs")) return envelope(route, { items: [run], total: 1, page: 1, page_size: 20 });
      if (path.endsWith("/metrics")) return envelope(route, { run_count: 1, active_run_count: 0, elapsed_ms: 500,
        total_tokens: null, missing_duration_runs: 0, calculated_at: at });
      if (path.endsWith("/ag-ui/threads/memory-test")) return envelope(route, agUiData(path, [
        { id: 1, run_id: run.id, role: "user", content: "请查一下我的周报签名", create_time: at, attachments: [], artifacts: [] },
        { id: 2, run_id: run.id, role: "assistant", content: "检索完毕。", create_time: at, attachments: [], artifacts: [] },
      ]));
      if (path.endsWith("/ag-ui/snapshot")) return envelope(route, agUiSnapshot(run, agUiFrames(run, events, { calls }), Number(searchParams.get("after") || 0)));
      if (path.endsWith("/memory-retrievals")) {
        reads++;
        assert.equal(searchParams.get("after"), "0");
        return envelope(route, responseStatus === 200 ? evidence : null, responseStatus);
      }
      return envelope(route, []);
    });

    await page.goto(`${base}/agents/11/sessions/memory-test`);
    const toggle = page.getByRole("button", { name: /处理过程/ });
    await toggle.waitFor({ timeout: 6000 }).catch(async error => {
      console.error({ errors, body: await page.locator("body").innerText() });
      throw error;
    });
    assert.equal(reads, 0, "收起时不读取私有引用");
    await toggle.press("Enter");
    const hitLabel = automatic ? "自动注入 · 已向模型提供" : "已向模型提供";
    await page.getByText(hitLabel, { exact: true }).waitFor();
    await page.getByText("周报签名 · v1", { exact: true }).waitFor();
    if (automatic) await page.getByText("从历史提炼", { exact: true }).waitFor();
    else await page.getByText("没有找到相关记忆", { exact: true }).waitFor();
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));

    const initial = evidence;
    evidence = [{ ...evidence[0], status: "unavailable", references: [] }, ...evidence.slice(1)];
    await page.evaluate(() => window.dispatchEvent(new Event("focus")));
    await page.getByText(automatic ? "自动注入 · 记忆或引用当前不可用" : "记忆或引用当前不可用", { exact: true }).waitFor();
    assert.equal(await page.getByText("周报签名 · v1", { exact: true }).count(), 0);

    responseStatus = 500;
    await page.evaluate(() => window.dispatchEvent(new Event("focus")));
    await page.getByText("个人记忆检索记录暂时无法读取").waitFor();
    responseStatus = 200;
    evidence = initial;
    await page.getByRole("button", { name: "重试读取个人记忆检索记录", exact: true }).click();
    await page.getByText(hitLabel, { exact: true }).waitFor();
    assert.deepEqual(errors, []);
    await page.close();
    console.log(`${width}px 记忆检索命中、无命中、旧引用隐藏及错误恢复通过`);
  }
} finally {
  await browser.close();
}
