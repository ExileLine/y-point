import assert from "node:assert/strict";
import { chromium } from "playwright";
import { screenshotPath } from "./screenshot-paths.mjs";

const base = process.env.WEB_BASE_URL || "http://127.0.0.1:5173";
const browser = await chromium.launch({ headless: true, ...(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : { channel: "chrome" }) });
const now = "2026-12-01T09:30:00+08:00";
const agent = { id: 11, name: "订单集成助手", enabled: true, create_time: now };
const sharedAgent = { id: 7, name: "共享测试助手", enabled: true };
const rows = ["completed", "failed", "timed_out", "cancelled", "running"].map((state, index) => ({
  id: "order-run-" + index, agent_id: agent.id, session_id: "orders", model_id: 4, state, create_time: now,
}));
const paging = (items, total = items.length, page = 1) => ({ items, total, page, page_size: 20 });

try {
  for (const [width, role, theme] of [[1440, "admin", "light"], [1024, "admin", "dark"], [768, "user", "light"], [390, "admin", "dark"]]) {
    const page = await browser.newPage({ viewport: { width, height: 900 }, colorScheme: theme, reducedMotion: "reduce" });
    page.setDefaultTimeout(10000);
    const errors = [], requests = [], unexpected = [];
    let sharedStatus = 503;
    let metricsStatus = 503;
    let denied = false;
    await page.addInitScript(() => sessionStorage.setItem("yp.access_token", "fixture"));
    page.on("pageerror", error => errors.push(error.message));
    page.on("console", message => {
      if (message.type() === "warning" || message.type() === "error" && !message.text().startsWith("Failed to load resource:")) errors.push(message.text());
    });
    await page.route("**/api/v1/**", route => {
      const { pathname, searchParams } = new URL(route.request().url());
      const path = pathname.slice("/api/v1".length);
      const method = route.request().method();
      requests.push({ path, query: searchParams.toString(), method });
      const send = (data, status = 200) => route.fulfill({ status, json: { code: status, data, message: "测试响应" } });
      if (path === "/auth/me") return send({ id: 1, username: "developer", role });
      if (path === "/agents") return searchParams.get("page") === "2"
        ? send(paging([agent], 21, 2))
        : send(paging(Array.from({ length: 20 }, (_, i) => ({ ...agent, id: 35 - i, name: ["退款复核", "物流核查", "售后路由"][i] ?? "助手 " + i, create_time: i ? now : undefined })), 21));
      if (path === "/agents/shared") return sharedStatus === 200 ? send([sharedAgent]) : send(null, sharedStatus);
      if (path === "/agents/11/sessions") return send(paging([{ id: "orders", title: "订单回归" }]));
      if (path === "/agents/7/sessions") return send(paging(searchParams.get("archived") === "true" ? [{ id: "archive", title: "归档验证" }] : []));
      if (path === "/agents/11/sessions/orders/runs") return send(paging([...rows, rows[0]]));
      if (path === "/agents/11/sessions/orders/metrics") return metricsStatus === 200
        ? send({ run_count: 38, active_run_count: 1, total_tokens: 1984 }) : send(null, metricsStatus);
      if (path === "/agents/7/sessions/archive/runs") return denied ? send(null, 404) : send(paging([]));
      if (path === "/agents/7/sessions/archive/metrics") return denied ? send(null, 404) : send({ run_count: 0, active_run_count: 0, total_tokens: 0 });
      if (path === "/runs/platform" && role === "admin") return send({
        window_started_at: now, window_ended_at: "2026-12-01T09:45:00+08:00", through: 1796089500000,
        totals: { runs: 5, successes: 3, eligible: 4, reported_tokens: 724 }, items: [],
      });
      if (path === "/runs/order-run-0") return send(rows[0]);
      if (path === "/runs/order-run-0/ag-ui/snapshot") return send({ run: rows[0], events: [], next_after: 0, latest_sequence: 0, through: 0, has_more: false });
      if (path === "/runs/order-run-0/calls") return send([]);
      unexpected.push([method, path]);
      return send(null, 404);
    });
    try {
      await page.goto(base + "/overview");
      await page.getByRole("heading", { name: "我的工作区" }).waitFor();
      const agents = page.getByRole("region", { name: "Agent", exact: true });
      const runs = page.getByRole("region", { name: "会话运行" });
      const platform = page.getByRole("region", { name: "平台执行" });
      const scope = runs.getByRole("group", { name: "运行统计范围" });
      await agents.getByText("创建时间未记录").waitFor();
      await agents.getByText("21", { exact: true }).waitFor();
      await agents.getByText("共享 Agent 暂时无法加载").waitFor();
      const ownedReads = requests.filter(entry => entry.path === "/agents").length;
      assert.ok(ownedReads >= 1 && ownedReads <= 2, "one query owner for the first page, including React StrictMode");
      assert.equal(requests.some(entry => entry.path.includes("/sessions")), false);
      sharedStatus = 200;
      await agents.getByRole("button", { name: /^重\s*试$/ }).click();
      await agents.getByText("1", { exact: true }).waitFor();
      assert.equal(await agents.getByRole("listitem").count(), 5);
      if (role === "admin") {
        await platform.getByText("75%", { exact: true }).waitFor();
        const [agentBox, runsBox, platformBox] = await Promise.all([agents.boundingBox(), runs.boundingBox(), platform.boundingBox()]);
        assert.ok(agentBox && runsBox && platformBox);
        assert.ok(agentBox.height > runsBox.height, "the fixture must make Agent taller than session runs");
        const runGap = platformBox.y - (runsBox.y + runsBox.height);
        assert.ok(runGap > 0 && runGap <= 24, `platform should follow session runs, found ${runGap}px gap`);
        assert.equal(platformBox.x, runsBox.x);
        assert.equal(platformBox.width, runsBox.width);
        if (width >= 900) {
          assert.equal(runsBox.y, agentBox.y);
          assert.ok(runsBox.x > agentBox.x);
        } else {
          assert.equal(runsBox.x, agentBox.x);
          assert.ok(runsBox.y > agentBox.y + agentBox.height);
        }
        assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
        await page.screenshot({ path: screenshotPath(`overview-no-session-${width}-${theme}.png`), fullPage: true });
      }

      await scope.locator(".ant-pagination-next button").click();
      await page.waitForURL(url => url.searchParams.get("agentPage") === "2");
      await scope.getByRole("combobox", { name: "Agent", exact: true }).click();
      await page.locator(".ant-select-dropdown:not(.ant-select-dropdown-hidden)").getByText(agent.name, { exact: true }).click();
      await scope.getByRole("combobox", { name: "会话", exact: true }).click();
      await page.locator(".ant-select-dropdown:not(.ant-select-dropdown-hidden)").getByText("订单回归", { exact: true }).click();
      await runs.getByText("33.3%", { exact: true }).waitFor();
      await runs.getByText("1 / 3 次符合统计条件").waitFor();
      assert.equal(await runs.getByRole("list", { name: "此会话最近执行" }).getByRole("listitem").count(), 5);
      await runs.getByText("会话统计暂时无法加载").waitFor();
      const runReads = requests.filter(entry => entry.path.endsWith("/orders/runs")).length;
      assert.ok(runReads >= 1 && runReads <= 2);
      metricsStatus = 200;
      await runs.getByRole("button", { name: /^重\s*试$/ }).click();
      await runs.getByText("1,984", { exact: true }).waitFor();
      assert.equal(requests.filter(entry => entry.path.endsWith("/orders/runs")).length, runReads);
      assert.equal(requests.filter(entry => entry.path === "/agents" && entry.query.includes("page=1")).length, ownedReads);
      if (role === "admin") await platform.getByText("75%", { exact: true }).waitFor();
      else assert.equal(await platform.count(), 0);
      const platformReads = requests.filter(entry => entry.path === "/runs/platform").length;
      if (role === "admin") assert.ok(platformReads >= 1 && platformReads <= 2);
      else assert.equal(platformReads, 0);
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      await page.evaluate(() => {
        document.activeElement?.blur();
        window.scrollTo({ top: 0, behavior: "instant" });
      });
      await page.screenshot({ path: screenshotPath(`overview-${width}-${theme}.png`), fullPage: true });

      const savedSearch = new URL(page.url()).search;
      await runs.getByRole("link", { name: /order-run-0/ }).click();
      await page.getByRole("heading", { name: "Execution Trace" }).waitFor();
      await page.getByText("order-run-0", { exact: true }).waitFor();
      await page.goBack();
      await runs.getByText("1,984", { exact: true }).waitFor();
      assert.equal(new URL(page.url()).search, savedSearch);

      await scope.getByRole("combobox", { name: "Agent 范围" }).press("ArrowDown");
      await page.locator(".ant-select-dropdown:not(.ant-select-dropdown-hidden)").getByText("共享给我", { exact: true }).click();
      await scope.getByRole("combobox", { name: "Agent", exact: true }).click();
      await page.locator(".ant-select-dropdown:not(.ant-select-dropdown-hidden)").getByText(sharedAgent.name, { exact: true }).click();
      await scope.getByRole("tab", { name: "已归档" }).click();
      await scope.getByRole("combobox", { name: "会话", exact: true }).click();
      await page.locator(".ant-select-dropdown:not(.ant-select-dropdown-hidden)").getByText("归档验证", { exact: true }).click();
      await runs.getByText("此会话暂无运行记录").waitFor();
      await runs.getByText("暂无可计算样本").waitFor();
      assert.equal(await runs.getByText("0", { exact: true }).count(), 2);
      assert.equal(await runs.getByText("1,984", { exact: true }).count(), 0);
      denied = true;
      await page.reload();
      await runs.getByText("会话统计暂时无法加载").waitFor();
      await runs.getByText("最近执行暂时无法加载").waitFor();
      assert.equal(await runs.getByRole("list", { name: "此会话最近执行" }).getByRole("listitem").count(), 0);
      assert.deepEqual(unexpected, []);
      assert.deepEqual(errors, []);
      assert.ok(requests.every(entry => entry.method === "GET"));
      console.log(`${width}px ${role} ${theme} 概览通过。覆盖统计范围、独立重试、权限、Trace 回跳与归档会话。`);
    } finally {
      await page.close();
    }
  }
} finally {
  await browser.close();
}
