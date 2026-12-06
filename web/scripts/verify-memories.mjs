import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { chromium } from "playwright";

const base = process.env.WEB_BASE_URL || "http://127.0.0.1:5173";
const browser = await chromium.launch({
  headless: true,
  ...(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : { channel: "chrome" }),
});
const root = "/api/v1/memories";
const memoryId = "58bee44d-e6ac-4e8e-bd54-97707232ef1a";

try {
  for (const [width, height] of [[1440, 900], [1280, 800], [768, 1024], [375, 812]]) {
    const page = await browser.newPage({ viewport: { width, height }, colorScheme: width <= 768 ? "dark" : "light", reducedMotion: "reduce" });
    let item;
    let history = [];
    let conflict = true;
    const pending = { id: "1d8ad6f6-86d1-459c-9e47-05594c724540", memory_text: "风险放在首段", expires_at: "2027-01-01T09:00:00" };
    const settings = { allow_extraction: false, extraction_agent_ids: null, allow_use: false, revision: 0, generation: 0, cleared_at: null };
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(() => sessionStorage.setItem("yp.access_token", "fixture"));
    await page.route("**/api/v1/**", async route => {
      const request = route.request();
      const url = new URL(request.url());
      const method = request.method();
      const send = (data, status = 200, message = "ok") => route.fulfill({ status, json: { code: status, data, message } });
      if (url.pathname === "/api/v1/auth/me") return send({ id: 1, username: "tester", role: "user" });
      if (url.pathname === "/api/v1/agents") return send({ items: [], total: 0 });
      if (url.pathname === "/api/v1/agents/shared") return send([{ id: 18, name: "共享周报助手", enabled: true }]);
      if (url.pathname === `${root}/settings`) {
        if (method === "PUT") {
          const { expected_revision, ...patch } = request.postDataJSON();
          assert.equal(expected_revision, settings.revision);
          Object.assign(settings, patch);
          settings.revision++;
        }
        return send(settings);
      }
      if (url.pathname === `${root}/export`) {
        return route.fulfill({
          headers: { "Content-Type": "application/json", "Content-Disposition": 'attachment; filename="personal-memories.json"' },
          body: JSON.stringify({ schema_version: 1, items: item ? [item] : [] }),
        });
      }
      if (url.pathname === root) {
        if (method === "POST") {
          const draft = request.postDataJSON();
          const scope = conflict ? { scope: "account", agent_id: null } : { scope: "agent", agent_id: 18 };
          assert.deepEqual(draft, { title: "周报格式", memory_text: "三段式", aliases: ["每周汇报版式"], ...scope });
          item = { ...draft, id: memoryId, version: 1, source: "manual", state: "active", agent_name: conflict ? null : "共享周报助手" };
          settings.revision++;
          return send(item, 201);
        }
        if (method === "DELETE") {
          assert.equal(Number(url.searchParams.get("expected_revision")), settings.revision);
          item = undefined;
          history = [];
          settings.revision++;
          return send(settings);
        }
        return send({ items: item ? [item] : [], total: item ? 1 : 0 });
      }
      if (url.pathname === `${root}/${memoryId}/versions`) return send({ items: history, total: history.length });
      if (url.pathname === `${root}/${memoryId}`) {
        if (method === "PUT") {
          const { expected_version, ...draft } = request.postDataJSON();
          assert.equal(draft.memory_text, "四段式");
          if (conflict) {
            assert.equal(expected_version, 1);
            conflict = false;
            history = [item];
            item = { ...item, version: 2, memory_text: "五段式" };
            settings.revision++;
            return send(null, 409, "记忆版本已更新");
          }
          assert.equal(expected_version, 2);
          history = [item, ...history];
          item = { ...item, ...draft, version: 3 };
          item = { ...item, pending_conflict: pending };
          settings.revision++;
        }
        if (method === "DELETE") {
          assert.equal(Number(url.searchParams.get("expected_version")), item.version);
          item = undefined;
          history = [];
          settings.revision++;
          return send(settings);
        }
        return send(item);
      }
      if (url.pathname === `${root}/${memoryId}/conflict` && method === "PUT") {
        assert.deepEqual(request.postDataJSON(), { expected_version: 3, conflict_id: pending.id, decision: width >= 1280 ? "accept" : "dismiss" });
        if (width >= 1280) {
          history = [item, ...history];
          item = { ...item, version: 4, memory_text: pending.memory_text };
        }
        item = { ...item, pending_conflict: null };
        settings.revision++;
        return send(item);
      }
      throw new Error(`Unexpected request ${method} ${url.pathname}`);
    });

    await page.goto(`${base}/memories`);
    await page.getByRole("heading", { name: "个人记忆" }).waitFor();
    await page.getByText("还没有个人记忆").waitFor();
    const usage = page.getByRole("switch", { name: "允许检索与注入" });
    await usage.click();
    await page.waitForFunction(() => document.querySelector('[aria-label="允许检索与注入"]')?.getAttribute("aria-checked") === "true");
    assert.equal(await page.getByRole("switch", { name: "允许从历史提炼" }).getAttribute("aria-checked"), "false");
    await page.getByRole("button", { name: "配置提炼来源" }).click();
    let sources = page.getByRole("dialog", { name: "配置提炼来源" });
    await sources.getByRole("combobox", { name: "提炼来源范围" }).press("ArrowDown");
    await page.getByText("仅所选 Agent", { exact: true }).click();
    await sources.locator(".memory-scope-picker .ant-select-selector").click();
    await page.getByText("共享周报助手", { exact: true }).click();
    await sources.getByRole("combobox", { name: "提炼来源 Agent" }).press("Escape");
    await sources.getByRole("button", { name: "保存范围" }).click();
    await page.getByText("提炼来源 · 已选 1 个 Agent").waitFor();
    assert.deepEqual(settings.extraction_agent_ids, [18]);
    assert.equal(settings.allow_extraction, false);
    await page.getByRole("switch", { name: "允许从历史提炼" }).click();
    sources = page.getByRole("dialog", { name: "配置提炼来源" });
    await sources.getByText("共享周报助手", { exact: true }).waitFor();
    await sources.getByRole("button", { name: "保存并开启" }).click();
    await page.waitForFunction(() => document.querySelector('[aria-label="允许从历史提炼"]')?.getAttribute("aria-checked") === "true");
    assert.deepEqual(settings.extraction_agent_ids, [18]);

    async function create(agentName) {
      await page.getByRole("button", { name: "新建记忆" }).click();
      await page.getByLabel("标题").fill("周报格式");
      await page.getByLabel("记忆内容").fill("三段式");
      const aliases = page.getByRole("combobox", { name: "检索别名" });
      await aliases.fill("每周汇报版式");
      await aliases.press("Enter");
      if (agentName) {
        const agentList = page.waitForResponse(response => response.url().endsWith("/api/v1/agents/shared") && response.ok());
        await page.getByRole("combobox", { name: "使用范围" }).press("ArrowDown");
        await page.getByText("指定 Agent", { exact: true }).click();
        await agentList;
        await page.getByRole("dialog", { name: "新建记忆" }).locator(".memory-scope-picker .ant-select-selector").click();
        await page.locator(".ant-select-dropdown:visible").getByText(agentName, { exact: true }).click({ timeout: 5000 });
      }
      await page.getByRole("button", { name: "保存记忆" }).click();
      await page.getByRole("dialog", { name: "记忆详情" }).getByText("三段式", { exact: true }).waitFor();
      if (agentName) await page.getByRole("dialog", { name: "记忆详情" }).getByText(agentName, { exact: true }).waitFor();
    }

    await create();
    await page.getByText("检索别名 每周汇报版式", { exact: true }).waitFor();
    await page.getByRole("button", { name: /^更\s*正$/ }).click();
    await page.getByLabel("记忆内容").fill("四段式");
    await page.getByRole("button", { name: "保存记忆" }).click();
    await page.getByText("记忆版本已更新", { exact: true }).waitFor();
    assert.equal(await page.getByLabel("记忆内容").inputValue(), "四段式");
    await page.getByRole("button", { name: "查看最新版本" }).click();
    await page.getByText("五段式", { exact: true }).waitFor();
    await page.getByRole("button", { name: "保留草稿并基于此版本编辑" }).click();
    await page.getByRole("button", { name: "保存记忆" }).click();
    await page.getByRole("dialog", { name: "记忆详情" }).getByText("四段式", { exact: true }).waitFor();
    await page.getByText("五段式", { exact: true }).waitFor();
    const detail = page.getByRole("dialog", { name: "记忆详情" });
    const suggestion = detail.getByRole("region", { name: "建议更新" });
    await suggestion.getByText(pending.memory_text).waitFor();
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await suggestion.getByRole("button", { name: width >= 1280 ? "采用新内容" : "保留当前记忆" }).click();
    await suggestion.waitFor({ state: "hidden" });
    await detail.getByRole("region", { name: "当前记忆" }).getByText(width >= 1280 ? pending.memory_text : "四段式", { exact: true }).waitFor();
    if (width >= 1280) await detail.getByRole("region", { name: "更正历史" }).getByText("四段式", { exact: true }).waitFor();
    await page.getByRole("button", { name: /^删\s*除$/ }).click();
    await page.getByRole("button", { name: "确认删除", exact: true }).click();
    await page.getByText("还没有个人记忆").waitFor();

    await create("共享周报助手");
    await page.getByRole("dialog", { name: "记忆详情" }).locator("button.ant-drawer-close").click();
    await page.getByRole("dialog", { name: "记忆详情" }).waitFor({ state: "hidden" });
    const downloaded = page.waitForEvent("download");
    await page.getByRole("button", { name: "导出记忆", exact: true }).click();
    const file = await downloaded;
    assert.equal(file.suggestedFilename(), "personal-memories.json");
    const exported = JSON.parse(await readFile(await file.path(), "utf8"));
    assert.deepEqual(exported.items.map(row => row.aliases), [["每周汇报版式"]]);
    await page.getByRole("button", { name: "彻底清除", exact: true }).click();
    await page.getByRole("button", { name: "确认清除", exact: true }).click();
    await page.getByText("还没有个人记忆").waitFor();
    assert.deepEqual(errors, []);
    console.log(`${width}px 个人记忆的开关、创建、指定 Agent、更正、提炼冲突处理、历史、删除与清除通过`);
    await page.close();
  }
} finally {
  await browser.close();
}
