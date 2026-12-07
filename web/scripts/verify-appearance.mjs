import assert from "node:assert/strict";
import { chromium } from "playwright";
import { screenshotPath } from "./screenshot-paths.mjs";

const base = process.env.WEB_BASE_URL || "http://127.0.0.1:5173";
const browser = await chromium.launch({ headless: true, ...(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : { channel: "chrome" }) });
const user = { id: 1, username: "developer", role: "admin" };
const skill = { id: 1, owner_id: 1, name: "文档整理", description: "从参考资料整理项目文档。", category: "知识", visibility: "private", enabled: true, current_version: 2 };
const tokens = { access_token: "appearance-token", session_id: "appearance-session", expires_in: 60 };

async function checkTheme(page, mode) {
  await page.waitForFunction(expected => document.documentElement.dataset.theme === expected, mode);
  const background = await page.locator("body").evaluate(node => getComputedStyle(node).backgroundColor);
  assert.equal(background, mode === "dark" ? "rgb(21, 23, 27)" : "rgb(247, 248, 250)");
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
}

async function checkButtonContrast(button) {
  const contrast = await button.evaluate(node => {
    function luminance(color) {
      const channels = color.match(/\d+/g).slice(0, 3).map(value => Number(value) / 255).map(value =>
        value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4);
      return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2];
    }
    const style = getComputedStyle(node);
    const [low, high] = [luminance(style.color), luminance(style.backgroundColor)].sort((a, b) => a - b);
    return (high + 0.05) / (low + 0.05);
  });
  assert.ok(contrast >= 4.5, `Primary button contrast ${contrast}`);
}

try {
  for (const [size, width, height] of [["desktop", 1440, 900], ["compact-desktop", 1280, 800], ["tablet", 768, 1024], ["mobile", 375, 812]]) {
    const context = await browser.newContext({ viewport: { width, height }, colorScheme: "light", reducedMotion: "reduce" });
    const page = await context.newPage();
    const exceptions = [];
    const warnings = [];
    const unexpected = [];
    const loginInputs = [];
    let skillStatus = 200;
    let signedIn = false;
    let createRequests = 0;
    page.on("pageerror", err => exceptions.push(err.message));
    page.on("console", entry => { if (entry.type() === "warning") warnings.push(entry.text()); });

    await page.route("**/api/v1/**", route => {
      const request = route.request();
      const { pathname } = new URL(request.url());
      const method = request.method();
      const reply = (status, data, message = "ok") => route.fulfill({ status, json: { code: status, data, message } });
      if (pathname === "/api/v1/auth/me" && method === "GET") return signedIn ? reply(200, user) : reply(401, null, "请先登录");
      if (pathname === "/api/v1/auth/browser/refresh" && method === "POST") return signedIn ? reply(200, tokens) : reply(401, null, "请先登录");
      if (pathname === "/api/v1/auth/login" && method === "POST") {
        loginInputs.push(request.postDataJSON());
        if (loginInputs.length === 1) return reply(401, null, "用户名或密码错误");
        signedIn = true;
        return reply(200, tokens);
      }
      if (pathname === "/api/v1/auth/browser/logout" && method === "POST") return reply(503, null, "退出服务暂时不可用");
      if (pathname === "/api/v1/skills" && method === "GET") {
        if (skillStatus === 403) return reply(403, null, "Skill 访问权限已变化");
        if (skillStatus === 503) return reply(503, null, "Skill 服务暂时不可用");
        return reply(200, [skill]);
      }
      if (pathname === "/api/v1/skills/packages" && method === "POST") {
        createRequests++;
        return reply(409, null, "Skill 名称已存在");
      }
      unexpected.push(`${method} ${pathname}`);
      return reply(404, null, "未定义的测试接口");
    });

    await page.goto(`${base}/skills`);
    const loginButton = page.getByRole("button", { name: /^登\s*录$/ });
    await loginButton.waitFor();
    for (const mode of ["light", "dark"]) {
      await page.emulateMedia({ colorScheme: mode });
      await checkTheme(page, mode);
      const expectedSurface = mode === "dark" ? "rgb(28, 31, 36)" : "rgb(255, 255, 255)";
      const expectedPrimary = mode === "dark" ? "rgb(147, 183, 255)" : "rgb(23, 93, 205)";
      const identifier = page.getByLabel("用户名或邮箱");
      assert.equal(await identifier.evaluate(node => getComputedStyle(node).backgroundColor), expectedSurface);
      assert.equal(await loginButton.evaluate(node => getComputedStyle(node).backgroundColor), expectedPrimary);
      await checkButtonContrast(loginButton);
      await page.screenshot({ path: screenshotPath(`m3-login-${size}-${mode}.png`) });
    }
    await page.keyboard.press("Tab");
    assert.equal(await page.getByRole("link", { name: "跳转到主内容" }).evaluate(node => node === document.activeElement), true);
    await page.keyboard.press("Enter");
    assert.equal(await page.getByRole("heading", { name: "登录" }).evaluate(node => node === document.activeElement), true);
    assert.equal(new URL(page.url()).hash, "");
    await page.keyboard.press("Tab");
    assert.equal(await page.getByLabel("用户名或邮箱").evaluate(node => node === document.activeElement), true);
    await loginButton.click();
    await page.getByText("请输入用户名或邮箱", { exact: true }).waitFor();
    await page.waitForFunction(() => document.activeElement?.getAttribute("autocomplete") === "username");
    assert.equal(loginInputs.length, 0);
    await page.getByLabel("用户名或邮箱").fill("developer");
    const password = page.getByLabel("密码", { exact: true });
    await password.fill("appearance-fixture");
    await page.keyboard.press("Tab");
    assert.equal(await page.getByRole("button", { name: "显示密码" }).evaluate(node => node === document.activeElement), true);
    await page.keyboard.press("Space");
    assert.equal(await password.getAttribute("type"), "text");
    await page.keyboard.press("Space");
    assert.equal(await password.getAttribute("type"), "password");
    await loginButton.click();
    await page.getByText("用户名或密码错误", { exact: true }).waitFor();
    await loginButton.click();
    await page.getByText(skill.name, { exact: true }).waitFor();
    assert.equal(new URL(page.url()).pathname, "/skills");
    assert.deepEqual(loginInputs, Array.from({ length: 2 }, () => ({ identifier: "developer", password: "appearance-fixture" })));

    await checkTheme(page, "dark");
    const account = page.getByRole("button", { name: /账户/ });
    await account.click();
    await page.getByRole("menuitem", { name: "浅色", exact: true }).click();
    await checkTheme(page, "light");
    await page.reload();
    await page.getByText(skill.name, { exact: true }).waitFor();
    await checkTheme(page, "light");
    await page.screenshot({ path: screenshotPath(`m3-skills-${size}-light.png`) });

    await page.goto(`${base}/settings`);
    await page.getByRole("heading", { name: "个人设置" }).waitFor();
    await page.getByRole("radio", { name: "跟随系统" }).check();
    await checkTheme(page, "dark");
    await page.emulateMedia({ colorScheme: "light" });
    await checkTheme(page, "light");
    await page.getByRole("radio", { name: "深色" }).check();
    await checkTheme(page, "dark");
    await page.goto(`${base}/skills`);
    await page.getByText(skill.name, { exact: true }).waitFor();
    await checkTheme(page, "dark");
    await page.screenshot({ path: screenshotPath(`m3-skills-${size}-dark.png`) });

    await account.click();
    await page.getByRole("menuitem", { name: "退出登录" }).click();
    const notice = page.getByText("退出服务暂时不可用", { exact: true });
    await notice.waitFor();
    assert.equal(await notice.locator("xpath=ancestor::div[contains(@class, 'ant-message-notice-content')]").evaluate(node =>
      getComputedStyle(node).backgroundColor), "rgb(28, 31, 36)");
    await notice.waitFor({ state: "hidden" });

    if (size === "mobile") {
      const toggle = page.getByRole("button", { name: "打开导航" });
      await toggle.press("Enter");
      await page.locator(".ant-drawer-open").waitFor();
      await page.screenshot({ path: screenshotPath("m3-navigation-mobile-dark.png") });
      await page.keyboard.press("Escape");
      await page.locator(".ant-drawer-open").waitFor({ state: "hidden" });
    }
    const create = page.getByRole("button", { name: "新建 Skill", exact: true });
    await checkButtonContrast(create);
    await create.press("Enter");
    const dialog = page.getByRole("dialog", { name: "新建 Skill 工作区" });
    await dialog.waitFor();
    const dialogBackground = await dialog.locator(".ant-modal-content").evaluate(node => getComputedStyle(node).backgroundColor);
    assert.equal(dialogBackground, "rgb(28, 31, 36)");
    await dialog.getByRole("button", { name: "创建草稿" }).click();
    await dialog.getByText(/请填写小写字母/).waitFor();
    assert.equal(createRequests, 0);
    await dialog.getByLabel("Skill 名称").fill("document-review");
    await dialog.getByLabel("Skill 适用场景").fill("审批前检查文档");
    await dialog.getByRole("button", { name: "创建草稿" }).click();
    await dialog.getByText("Skill 名称已存在", { exact: true }).waitFor();
    assert.equal(await dialog.getByLabel("Skill 名称").inputValue(), "document-review");
    assert.equal(createRequests, 1);
    await page.screenshot({ path: screenshotPath(`m3-create-${size}-dark.png`) });
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "hidden" });
    assert.equal(await create.evaluate(node => node === document.activeElement), true);

    const refresh = page.getByRole("button", { name: "刷新", exact: true });
    skillStatus = 503;
    await refresh.click();
    await page.getByText("Skill 服务暂时不可用", { exact: true }).waitFor();
    assert.ok(await page.getByText(skill.name, { exact: true }).isVisible());
    assert.ok(await page.getByText(/上次同步于/).isVisible());
    skillStatus = 403;
    await page.getByRole("button", { name: /重\s*试/ }).click();
    await page.getByText("Skill 访问权限已变化", { exact: true }).waitFor();
    assert.equal(await page.getByText(skill.name, { exact: true }).count(), 0);
    assert.deepEqual(exceptions, []);
    assert.deepEqual(warnings, []);
    assert.deepEqual(unexpected, []);
    await context.close();
    console.log(`${size}: 双主题、登录、弹层、错误恢复与权限撤销通过`);
  }
} finally {
  await browser.close();
}
