import assert from "node:assert/strict";
import { chromium } from "playwright";
import { screenshotPath } from "./screenshot-paths.mjs";

const browser = await chromium.launch({ headless: true, ...(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : { channel: "chrome" }) });
const base = process.env.WEB_BASE_URL || "http://127.0.0.1:5173";
const image = `sha256:${"a".repeat(64)}`;
let checks = 0;
try {
  for (const width of [1280, 375]) {
    for (const [language, pinned] of [["python", true], ["bash", true], ["python", false], ["bash", false]]) {
      const context = await browser.newContext({ viewport: { width, height: 900 }, reducedMotion: "reduce" });
      await context.addInitScript(() => {
        sessionStorage.setItem("yp.access_token", "fixture-token");
        sessionStorage.setItem("yp.refresh_token", "fixture-refresh");
      });
      const page = await context.newPage();
      page.setDefaultTimeout(10_000);
      const failures = [], unexpected = [], requests = [];
      page.on("pageerror", error => failures.push(error.message));
      let tool = {
        id: 1, owner_id: 1, name: "sandbox_check", display_name: "沙箱检查", model_name: "sandbox_check",
        description: "验证固定镜像与新版本准备。", kind: "script", visibility: "private", enabled: true,
        current_version: 2, verified: true, input_schema: { type: "object" }, script_language: language,
        source_code: language === "python" ? "print('{}')" : "echo '{}'", requirements: [],
        environment: { state: "not_required", image: pinned ? image : null, failure_code: null, message: null, locked_requirements: [] },
      };
      await page.route("**/api/v1/**", async route => {
        const request = route.request(), path = new URL(request.url()).pathname, method = request.method();
        const send = data => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ code: 200, message: "操作成功", data }) });
        if (path === "/api/v1/auth/me") return send({ id: 1, username: "fixture", role: "admin" });
        if (path === "/api/v1/tools/catalog") return send({ builtin: [], user_tools: [tool] });
        if (path === "/api/v1/tools/1" && method === "GET") return send(tool);
        if (path === "/api/v1/tools/1/environment/retry" && method === "POST") {
          requests.push(request.postDataJSON());
          tool = { ...tool, current_version: 3, verified: false, enabled: false, environment: { ...tool.environment, image: null } };
          return send(tool);
        }
        unexpected.push(`${method} ${path}`);
        return route.fulfill({ status: 404, contentType: "application/json", body: JSON.stringify({ code: 404, message: "未定义的测试接口" }) });
      });
      await page.goto(`${base}/tools`);
      await page.getByRole("button", { name: "编辑", exact: true }).click();
      if (pinned) await page.getByText(`运行镜像：${image}`, { exact: true }).waitFor();
      else await page.getByText("历史版本尚未固定镜像，请创建新版本", { exact: false }).waitFor();
      const languageInput = page.getByRole("combobox", { name: "脚本语言", exact: true });
      await page.locator(".ant-select").filter({ has: languageInput }).getByText(language === "python" ? "Python" : "Bash", { exact: true }).waitFor(); checks++;
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true); checks++;
      const drawer = page.locator(".ant-drawer-content");
      assert.equal(await drawer.evaluate(element => element.scrollWidth <= element.clientWidth), true); checks++;
      await page.getByRole("button", { name: "重新准备环境", exact: true }).scrollIntoViewIfNeeded();
      await page.screenshot({ path: screenshotPath(`sandbox-image-${pinned ? "bound" : "legacy"}-${language}-${width}.png`), fullPage: true, animations: "disabled" });
      await page.getByRole("button", { name: "重新准备环境", exact: true }).click();
      await page.getByText("重新准备会创建私有、停用的新版本，使用当前配置的镜像并重新试运行。", { exact: true }).waitFor();
      await page.getByRole("button", { name: "创建新版本", exact: true }).click();
      await page.getByText("已创建新版本，请重新试运行固定运行镜像", { exact: true }).waitFor();
      assert.deepEqual(requests, [{ expected_version: 2 }]); checks++;
      assert.equal(await page.getByText(`运行镜像：${image}`, { exact: true }).count(), 0); checks++;
      assert.equal(await page.getByRole("button", { name: "试运行", exact: true }).isEnabled(), true); checks++;
      assert.equal(await page.getByRole("switch", { name: "启用 Tool", exact: true }).isEnabled(), false); checks++;
      assert.deepEqual(unexpected, []); assert.deepEqual(failures, []); checks += 2;
      await page.screenshot({ path: screenshotPath(`sandbox-image-new-${pinned ? "bound" : "legacy"}-${language}-${width}.png`), fullPage: true, animations: "disabled" });
      await context.close();
      console.log(`${language} ${width}px ${pinned ? "已固定" : "历史未固定"}：固定镜像展示、新版本准备与停用待验证通过`);
    }
  }
} finally {
  await browser.close();
}
console.log(`沙箱镜像页面回归通过：${checks} 项断言；使用拦截响应，不访问业务数据库或执行脚本。`);
