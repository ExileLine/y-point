import assert from "node:assert/strict";
import { chromium } from "playwright";
import { screenshotPath } from "./screenshot-paths.mjs";

const base = process.env.WEB_BASE_URL || "http://127.0.0.1:5173";
const browser = await chromium.launch({
  headless: true,
  ...(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : { channel: "chrome" }),
});
const admin = { id: 1, username: "admin_fixture", status: 1, role: "admin" };
const password = "FixturePass1234";

try {
  for (const width of [1280, 375]) {
    const page = await browser.newPage({ viewport: { width, height: 812 }, reducedMotion: "reduce" });
    page.setDefaultTimeout(10000);
    const errors = [];
    const unexpected = [];
    const changes = [];
    let user = { id: 2, username: "member_fixture", nickname: "资源管理员", status: 1, role: "user" };
    let changed = false;
    let newUser;
    let reads = 0;
    await page.addInitScript(() => sessionStorage.setItem("yp.access_token", "fixture"));
    page.on("pageerror", error => errors.push(error.message));
    page.on("console", message => { if (message.type() === "warning") errors.push(message.text()); });
    await page.route("**/api/v1/**", route => {
      const request = route.request();
      const { pathname, searchParams } = new URL(request.url());
      const path = pathname.slice("/api/v1".length);
      const method = request.method();
      const send = (data, status = 200, message = "操作成功") => route.fulfill({ status, json: { code: status, data, message } });
      if (path === "/auth/me") return changed ? send(null, 401) : send(admin);
      if (path === "/auth/browser/refresh") return send(null, 401);
      if (path === "/auth/password" && method === "POST") {
        const body = request.postDataJSON();
        changes.push([path, body]);
        if (body.current_password !== "CurrentFixture123") return send(null, 400, "当前密码错误");
        changed = true;
        return send(null);
      }
      if (path === "/users/audit/events") {
        assert.equal(searchParams.get("paginated"), "true");
        const entry = { actor_id: 1, target_id: 2, ip: "127.0.0.1", create_time: "2026-12-01T09:30:00+08:00" };
        const page = searchParams.get("before_id");
        const filtered = searchParams.get("request_id");
        return send({
          items: page || filtered
            ? [{ ...entry, id: 1, action: "workflow.publish", resource_type: "workflow", resource_id: "42", request_id: "audit-fixture" }]
            : [{ ...entry, id: 2, action: "user.status_change" }],
          next_before_id: page || filtered ? null : 2,
        });
      }
      if (path === "/users" && method === "GET") {
        reads++;
        assert.equal(searchParams.get("page_size"), "20");
        return send({ items: searchParams.get("page") === "2" ? [user] : [admin, user, ...(newUser ? [newUser] : [])], total: 21 });
      }
      if (path === "/users" && method === "POST") {
        const body = request.postDataJSON();
        changes.push([path, body]);
        if (body.username === user.username) return send(null, 409, "用户名已存在");
        newUser = { id: 3, username: body.username, nickname: body.nickname, status: 1, role: body.role };
        return send(newUser, 201);
      }
      if (path === "/users/2" && method === "PUT") {
        const body = request.postDataJSON();
        changes.push([path, body]);
        user = { ...user, status: body.status };
        return send(user);
      }
      if (path === "/users/2/reset-password" && method === "POST") {
        changes.push([path, request.postDataJSON()]);
        return send(null);
      }
      unexpected.push([method, path]);
      return send(null, 404, "未定义的测试接口");
    });

    await page.goto(`${base}/users?page=2`);
    const row = name => page.locator("tbody tr, .resource-card").filter({ hasText: name });
    const member = row(user.username);
    await member.getByText(user.nickname, { exact: width >= 768 }).waitFor();
    const audit = page.getByRole("tab", { name: "操作审计" });
    await audit.click();
    await page.getByText("user.status_change", { exact: true }).waitFor();
    await page.getByRole("button", { name: "查看更早记录" }).click();
    await page.getByText("workflow.publish", { exact: true }).waitFor();
    await page.getByText("Workflow · 42", { exact: true }).waitFor();
    await page.getByRole("button", { name: "返回最新" }).click();
    await page.getByText("user.status_change", { exact: true }).waitFor();
    const requestId = page.getByLabel("请求 ID", { exact: true });
    await requestId.fill("audit-fixture");
    await requestId.press("Enter");
    await page.getByText("workflow.publish", { exact: true }).waitFor();
    assert.equal(await page.getByRole("button", { name: "查看更早记录" }).count(), 0);
    await page.getByRole("tab", { name: "用户", exact: true }).click();
    await page.waitForURL(url => url.pathname.endsWith("/users") && url.searchParams.get("page") === "2" && !url.searchParams.has("tab"));
    await member.waitFor();
    await page.goto(`${base}/users`);
    await page.getByText("当前账户", { exact: true }).waitFor();
    assert.equal(await row(admin.username).getByRole("button").count(), 0);
    await page.screenshot({ path: screenshotPath(`web-accounts-users-${width}.png`), animations: "disabled" });
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));

    await member.getByRole("button", { name: /^停\s*用$/ }).click();
    const stop = page.getByText("停用此用户并撤销会话？");
    await stop.waitFor();
    assert.equal(changes.length, 0);
    const popup = page.locator(".ant-popover:visible");
    await popup.getByRole("button", { name: /^(取\s*消|Cancel)$/ }).click();
    await stop.waitFor({ state: "hidden" });
    await member.getByRole("button", { name: /^停\s*用$/ }).click();
    await popup.getByRole("button", { name: /^(确\s*定|OK)$/ }).click();
    await member.getByRole("button", { name: /^启\s*用$/ }).waitFor();
    await member.getByRole("button", { name: /^启\s*用$/ }).click();
    await popup.getByRole("button", { name: /^(确\s*定|OK)$/ }).click();
    await member.getByRole("button", { name: /^停\s*用$/ }).waitFor();

    const dialog = page.getByRole("dialog");
    const confirm = dialog.getByRole("button", { name: /^(确\s*定|OK)$/ });
    await member.getByRole("button", { name: "重置密码" }).click();
    await dialog.getByLabel("新密码", { exact: true }).fill(password);
    await confirm.click();
    await dialog.waitFor({ state: "hidden" });
    await page.getByText("密码已重置，原会话已撤销", { exact: true }).waitFor();

    await page.getByRole("button", { name: "创建用户", exact: true }).click();
    await dialog.getByLabel("用户名", { exact: true }).fill("2");
    await confirm.click();
    await dialog.getByText("以字母开头，3–64 位字母、数字或下划线").waitFor();
    assert.equal(changes.length, 3);
    await dialog.getByLabel("用户名", { exact: true }).fill(user.username);
    await dialog.getByLabel("初始密码", { exact: true }).fill(password);
    await confirm.click();
    await dialog.getByText("用户名已存在", { exact: true }).waitFor();
    await dialog.getByLabel("用户名", { exact: true }).fill("new_fixture");
    await dialog.getByLabel("昵称", { exact: true }).fill("新同事");
    await confirm.click();
    await dialog.waitFor({ state: "hidden" });
    await row("new_fixture").waitFor();
    assert.ok(reads >= 5);

    await page.goto(`${base}/settings`);
    await page.getByRole("radio", { name: "深色" }).check();
    await page.reload();
    assert.equal(await page.getByRole("radio", { name: "深色" }).isChecked(), true);
    await page.screenshot({ path: screenshotPath(`web-accounts-settings-dark-${width}.png`), animations: "disabled" });
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    const submit = page.getByRole("button", { name: "修改并重新登录" });
    await page.getByLabel("当前密码", { exact: true }).fill("WrongFixture123");
    await page.getByLabel("新密码", { exact: true }).fill(password);
    await page.getByLabel("确认新密码", { exact: true }).fill("different");
    await submit.click();
    await page.getByText("两次输入的密码不一致").waitFor();
    assert.equal(changes.length, 5);
    await page.getByLabel("确认新密码", { exact: true }).fill(password);
    await submit.click();
    await page.getByText("当前密码错误", { exact: true }).waitFor();
    await page.getByLabel("当前密码", { exact: true }).fill("CurrentFixture123");
    await submit.click();
    await page.getByLabel("用户名或邮箱").waitFor();
    assert.deepEqual(changes, [
      ["/users/2", { status: 0 }],
      ["/users/2", { status: 1 }],
      ["/users/2/reset-password", { new_password: password }],
      ["/users", { username: "member_fixture", role: "user", password }],
      ["/users", { username: "new_fixture", nickname: "新同事", role: "user", password }],
      ["/auth/password", { current_password: "WrongFixture123", new_password: password }],
      ["/auth/password", { current_password: "CurrentFixture123", new_password: password }],
    ]);
    assert.deepEqual(errors, []);
    assert.deepEqual(unexpected, []);
    await page.close();
    console.log(`${width}px 用户分页、审计、启停、重置密码、创建用户和改密退出通过（受控 API）`);
  }
} finally {
  await browser.close();
}
