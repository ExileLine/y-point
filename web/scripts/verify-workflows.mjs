import assert from "node:assert/strict";
import { chromium } from "playwright";

const baseURL = process.env.WEB_BASE_URL || "http://127.0.0.1:5173";
const browser = await chromium.launch({
  headless: true,
  ...(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : { channel: "chrome" }),
});
const draft = {
  id: 1,
  name: "月末对账",
  version: 1,
  step_count: 2,
  updated_at: "2026-12-05T10:00:00",
  steps: [{ agent_id: 1, task: "核对销售台账" }, { agent_id: 2, task: "核对总账" }],
  delivery_contract: "reconciliation",
};
const warning = "发布版本最多可能使用 25 次模型调用，当前每轮上限为 24 次。额度用尽时会保留已完成的步骤。";
const envelope = (data) => ({ code: 200, message: "操作成功", data });

try {
  for (const [width, height] of [[1440, 900], [1280, 800], [768, 1024], [375, 812]]) {
    const context = await browser.newContext({ viewport: { width, height }, reducedMotion: "reduce" });
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(() => {
      sessionStorage.setItem("yp.access_token", "fixture-access");
      sessionStorage.setItem("yp.refresh_token", "fixture-refresh");
    });
    let record = { ...draft, published: null, published_version: null, budget_warning: null };
    let publishRequests = 0;
    await page.route("**/api/v1/**", route => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/api/v1/auth/me") {
        return route.fulfill({ json: envelope({ id: 1, username: "tester", nickname: "测试用户", role: "admin" }) });
      }
      if (pathname === "/api/v1/workspace/agents") {
        return route.fulfill({ json: envelope([{ id: 1, name: "销售台账" }, { id: 2, name: "总账" }]) });
      }
      if (pathname === "/api/v1/workflows/1") return route.fulfill({ json: envelope(record) });
      if (pathname === "/api/v1/workflows/1/publish") {
        assert.equal(route.request().method(), "POST");
        assert.deepEqual(route.request().postDataJSON(), { expected_version: 1 });
        publishRequests++;
        record = { ...record, published: draft, published_version: 1, budget_warning: warning };
        return route.fulfill({ json: envelope(record) });
      }
      return route.fulfill({ status: 404, json: { code: 404, message: "未定义的测试接口" } });
    });

    await page.goto(`${baseURL}/workflows/1`);
    const release = page.getByRole("complementary", { name: "发布与运行" });
    const run = release.getByRole("button", { name: "运行发布版" });
    const publish = release.getByRole("button", { name: "发布草稿" });
    const alert = release.getByText(warning, { exact: true });
    await release.getByText("尚未发布").waitFor();
    assert.equal(await run.isDisabled(), true);
    assert.equal(await alert.count(), 0);
    await publish.press("Enter");
    await alert.waitFor();
    assert.equal(await publish.isDisabled(), true);
    assert.equal(await run.isEnabled(), true);
    await page.reload();
    await alert.waitFor();
    assert.equal(publishRequests, 1);

    for (const colorScheme of ["light", "dark"]) {
      await page.emulateMedia({ colorScheme });
      await page.waitForFunction(mode => getComputedStyle(document.documentElement).colorScheme === mode, colorScheme);
      assert.equal(await alert.isVisible(), true);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
      await run.press("Enter");
      const dialog = page.getByRole("dialog", { name: "运行 月末对账 · v1" });
      await dialog.getByLabel("本次执行输入").waitFor();
      await dialog.getByRole("button", { name: /取\s*消/ }).click();
      await dialog.waitFor({ state: "hidden" });
      await page.waitForFunction(() => document.activeElement?.textContent?.trim() === "运行发布版");
    }
    assert.deepEqual(errors, []);
    await context.close();
    console.log(`Workflow warning passed at ${width}×${height} in both themes`);
  }
} finally {
  await browser.close();
}
