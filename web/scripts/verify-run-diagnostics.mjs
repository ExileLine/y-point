import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { chromium } from "playwright";
import { agUiData, agUiSnapshot, emptySessionApprovalPolicy } from "./ag-ui-fixtures.mjs";

const base = process.env.WEB_BASE_URL || "http://127.0.0.1:5173";
const browser = await chromium.launch({ headless: true, ...(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : { channel: "chrome" }) });
const at = "2026-12-01T09:30:00+08:00";
const envelope = (route, data, status = 200) => route.fulfill({
  status, json: { code: status, message: status === 200 ? "操作成功" : "测试接口暂不可用", data },
});
const noOverflow = page => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);

try {
  for (const width of [1280, 375]) {
    const page = await browser.newPage({ viewport: { width, height: 900 }, reducedMotion: "reduce" });
    await page.addInitScript(() => sessionStorage.setItem("yp.access_token", "fixture"));
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    const session = { id: "diagnostics", agent_id: 11, title: "运行诊断会话", model_id: 4, archived: false, version: 1, create_time: at, update_time: at };
    let run = { id: "run-it01", session_id: session.id, agent_id: 11, model_id: 4, state: "queued", failure_code: null,
      create_time: at, update_time: at, event_seq: 1 };
    let detail = { ...run, diagnostics: { phase: "queued", reason_code: "queue_deadline_reached", queue_wait_ms: 18000,
      phase_started_at: at, observed_at: "2026-12-01T09:30:18+08:00" } };
    let detailStatus = 200;
    let detailRequests = 0;
    let hold;
    let release;
    let detailEntered;
    const nextRead = () => {
      hold = new Promise(resolve => { release = resolve; });
      return new Promise(resolve => { detailEntered = resolve; });
    };
    let worker = { worker_available: false, active_workers: 0, latest_heartbeat_at: null,
      queued_runs: 1, oldest_queued_seconds: 60, expired_running_runs: 0, window_started_at: "2026-12-01T09:15:00+08:00",
      window_ended_at: at, run_failure_rate: 0.25, run_sample_count: 4, avg_tool_duration_ms: 2500, tool_sample_count: 1 };
    let workerResponse = 200;
    let workerReads = 0;
    let role = "admin";
    await page.route("**/api/v1/**", async route => {
      const url = new URL(route.request().url());
      const path = url.pathname;
      if (path.endsWith("/approval-policy")) return envelope(route, emptySessionApprovalPolicy);
      if (path.endsWith("/auth/me")) return envelope(route, { id: 1, username: "diagnostics", role });
      if (path === "/api/v1/agents/11") return envelope(route, { id: 11, name: "诊断助手", enabled: true });
      if (path === "/api/v1/agents") return envelope(route, { items: [], total: 0, page: 1, page_size: 20 });
      if (path.endsWith("/sessions")) return envelope(route, { items: [session], total: 1, page: 1, page_size: 20 });
      if (path.endsWith("/sessions/diagnostics")) return envelope(route, session);
      if (path.endsWith("/diagnostics/runs")) return envelope(route, { items: [run], total: 1, page: 1, page_size: 20 });
      if (path.endsWith("/ag-ui/threads/diagnostics")) return envelope(route, agUiData(path, []));
      if (path.endsWith("/models") || path.endsWith("/knowledge-retrievals")) return envelope(route, []);
      if (path.endsWith("/runtime-limits")) return envelope(route, { max_files: 5 });
      if (path.endsWith("/metrics")) return envelope(route, { run_count: 1, active_run_count: 1, elapsed_ms: 0,
        total_tokens: null, missing_duration_runs: 0, calculated_at: at });
      if (path.endsWith("/ag-ui/snapshot")) return envelope(route, agUiSnapshot(run, []));
      if (path.endsWith("/stream-ticket")) return envelope(route, { expires_in: 300 });
      if (path.endsWith("/stream")) return route.fulfill({ contentType: "text/event-stream", body: ": reconnect\n\n" });
      if (path.endsWith("/cancel")) {
        run = { ...run, state: "cancel_requested", event_seq: 3 };
        return envelope(route, run);
      }
      if (path.endsWith("/run-it01")) {
        detailRequests++;
        const snapshot = detail;
        const code = detailStatus;
        if (hold) {
          const gate = hold;
          hold = undefined;
          detailEntered();
          await gate;
        }
        return envelope(route, snapshot, code).catch(() => undefined);
      }
      if (path.endsWith("/workers/status")) {
        workerReads++;
        return envelope(route, worker, workerResponse);
      }
      return envelope(route, []);
    });
    await page.goto(`${base}/agents/11/sessions/diagnostics`);
    await page.getByText("已等待 18 秒").waitFor({ timeout: 5000 }).catch(async error => {
      console.error({ detailRequests, errors, body: await page.locator("body").innerText() });
      throw error;
    });
    await page.getByText("已到排队截止时间，等待系统处理").waitFor();
    await page.evaluate(() => {
      let hidden = true;
      Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });
      window.showDiagnosticsTab = () => { hidden = false; document.dispatchEvent(new Event("visibilitychange")); };
      document.dispatchEvent(new Event("visibilitychange"));
    });
    const beforeHidden = detailRequests;
    run = { ...run, state: "running", event_seq: 2 };
    detail = { ...run, diagnostics: { ...detail.diagnostics, phase: "waiting_for_model", reason_code: null, queue_wait_ms: 3000 } };
    await page.waitForTimeout(5100);
    assert.equal(detailRequests, beforeHidden);
    await page.evaluate(() => window.showDiagnosticsTab());
    await page.getByText("等待模型响应", { exact: true }).waitFor();
    assert.ok(await noOverflow(page));

    const reading = nextRead();
    await reading;
    const beforeCancel = detailRequests;
    await page.getByRole("button", { name: "取消", exact: true }).click();
    await page.getByText("正在取消", { exact: true }).waitFor();
    await page.waitForTimeout(1200);
    assert.equal(detailRequests, beforeCancel);
    detail = { ...run, diagnostics: { ...detail.diagnostics, phase: "cancelling", reason_code: "lease_expired" } };
    release();
    await page.getByText("执行租约已过期，等待系统处理", { exact: true }).waitFor();
    detailStatus = 500;
    await page.getByText("运行诊断暂未更新").waitFor();
    detailStatus = 404;
    await page.getByRole("button", { name: "重试诊断" }).click();
    await page.getByText("会话不可访问，请返回列表刷新").waitFor();
    assert.equal(await page.locator(".sessions-run-status").count(), 0);

    await page.goto(`${base}/run-monitor`);
    await page.getByText("有运行正在排队，但无可用执行器").waitFor();
    await page.getByText("最老排队已达到 60 秒").waitFor();
    await page.getByText("25%", { exact: true }).waitFor();
    assert.ok(await noOverflow(page));
    const exported = page.waitForEvent("download");
    await page.getByRole("button", { name: "导出 JSON" }).click();
    const download = await exported;
    assert.deepEqual(JSON.parse(await readFile(await download.path(), "utf8")), worker);
    worker = { ...worker, worker_available: true, active_workers: 1, oldest_queued_seconds: 59, run_failure_rate: null,
      run_sample_count: 0, avg_tool_duration_ms: null, tool_sample_count: 0 };
    await page.getByRole("button", { name: "刷新", exact: true }).click();
    await page.getByText("窗口内暂无样本", { exact: false }).waitFor();
    assert.equal(await page.getByText("最老排队已达到 60 秒").count(), 0);
    assert.equal(await page.getByText("有运行正在排队，但无可用执行器").count(), 0);
    workerResponse = 500;
    await page.getByRole("button", { name: "刷新", exact: true }).click();
    await page.getByText("数据未更新，显示上次结果").waitFor();
    workerResponse = 403;
    await page.getByRole("button", { name: "重试", exact: true }).click();
    await page.getByText("需要管理员权限才能查看运行监控").waitFor();
    assert.equal(await page.locator(".run-monitor .ant-skeleton").count(), 0, "撤权后结束加载");
    assert.equal(await page.getByRole("button", { name: "导出 JSON" }).isDisabled(), true);
    assert.equal(await page.getByText("窗口内暂无样本", { exact: false }).count(), 0);
    const beforeForbidden = workerReads;
    role = "user";
    await page.goto(`${base}/run-monitor`);
    await page.waitForURL("**/agents");
    assert.equal(workerReads, beforeForbidden);
    assert.deepEqual(errors, []);
    await page.close();
    console.log(`${width}px 诊断暂停与恢复、单请求竞态、撤权、告警触发与解除、空窗口及导出通过`);
  }
} finally {
  await browser.close();
}
