import assert from 'node:assert/strict';
import { chromium } from 'playwright';
import { screenshotPath } from './screenshot-paths.mjs';

const base = process.env.WEB_BASE_URL || 'http://127.0.0.1:5173';
const browser = await chromium.launch({ headless: true, ...(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : { channel: 'chrome' }) });
let checks = 0;
try {
  for (const [layout, width] of [['desktop', 1280], ['mobile', 375]]) {
    const context = await browser.newContext({ viewport: { width, height: 1000 }, colorScheme: layout === 'mobile' ? 'dark' : 'light', reducedMotion: 'reduce' });
    await context.addInitScript(() => sessionStorage.setItem('yp.access_token', 'fixture-token'));
    const page = await context.newPage();
    const connections = [], tools = [], saved = [], errors = [], unexpected = [];
    let conflict = false, toolConflict = false, catalogFailure = false, catalogRequests = 0;
    let remoteFunctions = ['lookup'];
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/api/v1/**', async route => {
      const req = route.request(), path = new URL(req.url()).pathname, method = req.method();
      const send = (data, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify({ code: status, message: status === 200 ? '操作成功' : data, data: status === 200 ? data : null }) });
      if (path === '/api/v1/auth/me') return send({ id: 1, username: 'mcp-tester', role: 'admin' });
      if (path === '/api/v1/tools/catalog') {
        catalogRequests++;
        return catalogFailure ? send('工具目录暂不可用', 503) : send({ builtin: [], user_tools: tools });
      }
      if (path === '/api/v1/mcp-connections/catalog') return send([]);
      if (path === '/api/v1/mcp-connections/stdio-profiles') return send([{ name: 'local_docs', env_keys: ['API_KEY'] }]);
      if (path === '/api/v1/mcp-connections' && method === 'GET') return send(connections);
      const output = (body, previous) => ({ id: previous?.id || connections.length + 1, name: body.name, transport: body.transport,
        version: (previous?.version || 0) + 1, enabled: body.enabled, share_credentials: body.share_credentials,
        stateful: body.stateful ?? previous?.stateful ?? true,
        has_credentials: Boolean(body.bearer_token || Object.keys(body.env || {}).length || previous?.has_credentials),
        url: body.url || null, stdio_profile: body.stdio_profile || null, args: body.args || [], credentials_revoked_through: 0 });
      if (path === '/api/v1/mcp-connections' && method === 'POST') {
        const body = req.postDataJSON(); saved.push({ method, body });
        const item = output(body); connections.push(item); return send(item);
      }
      const match = /^\/api\/v1\/mcp-connections\/(\d+)(\/discover)?$/.exec(path);
      if (match) {
        const id = Number(match[1]), index = connections.findIndex(item => item.id === id);
        if (index < 0) return send('连接不存在', 404);
        if (match[2]) return send((id === 1 ? remoteFunctions : ['lookup']).map(name => ({ name, description: '查询资料', input_schema: { type: 'object' } })));
        if (method === 'PUT') {
          const body = req.postDataJSON(); saved.push({ method, body });
          if (conflict) { conflict = false; return send('MCP 连接版本已变化，请刷新后重试', 409); }
          assert.equal(body.expected_version, connections[index].version); checks++;
          connections[index] = output(body, connections[index]); return send(connections[index]);
        }
        if (method === 'DELETE') { connections.splice(index, 1); return send(null); }
      }
      if (path === '/api/v1/tools' && method === 'POST') {
        const body = req.postDataJSON(); saved.push({ method, body });
        if (toolConflict) { toolConflict = false; return send('同名 Tool 已存在', 409); }
        const id = tools.length + 1;
        const tool = { ...body, id, name: `tool_fixture_${id}`, model_name: `user_tool_${id}_tool_fixture_${id}`, owner_id: 1, current_version: 1, enabled: true, verified: true };
        tools.push(tool); return send(tool);
      }
      const toolMatch = /^\/api\/v1\/tools\/(\d+)$/.exec(path);
      if (toolMatch) {
        const tool = tools.find(item => item.id === Number(toolMatch[1]));
        if (!tool) return send('Tool 不存在', 404);
        if (method === 'GET') return send(tool);
        if (method === 'PUT') {
          const body = req.postDataJSON(); saved.push({ method, body });
          assert.equal(body.expected_version, tool.current_version); checks++;
          Object.assign(tool, body, { current_version: tool.current_version + 1 });
          return send(tool);
        }
      }
      unexpected.push(`${method} ${path}`); return send('unexpected fixture request', 404);
    });
    await page.goto(`${base}/tools`);
    await page.getByRole('button', { name: '新建脚本工具', exact: true }).click();
    const scriptDraft = page.getByRole('dialog', { name: '新建脚本工具', exact: true });
    await scriptDraft.getByRole('combobox', { name: '脚本语言', exact: true }).waitFor(); checks++;
    assert.equal(await scriptDraft.getByRole('combobox', { name: 'Tool MCP 连接' }).count(), 0); checks++;
    await scriptDraft.getByRole('button', { name: '关闭', exact: true }).click();
    await page.getByRole('tab', { name: 'MCP 连接', exact: true }).click();
    await page.waitForURL('**/mcp-connections');
    await page.getByRole('heading', { name: 'MCP 连接', exact: true }).waitFor();
    assert.equal(await page.getByRole('button', { name: '新建脚本工具', exact: true }).count(), 0); checks++;
    const manager = page.getByRole('region', { name: 'MCP 连接管理', exact: true });
    await manager.getByText('尚未配置 MCP 连接', { exact: true }).waitFor(); checks++;
    await manager.getByRole('button', { name: '新建 MCP 连接', exact: true }).click();
    const editor = () => page.getByRole('dialog', { name: /^(新建|编辑) MCP 连接$/ });
    await editor().getByLabel('连接名称', { exact: true }).click();
    const frontmost = await editor().getByLabel('连接名称', { exact: true }).evaluate(element => {
      const rect = element.getBoundingClientRect();
      return document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2) === element;
    });
    assert.equal(frontmost, true, '连接编辑输入框必须位于最上层且能点击'); checks++;
    await editor().getByLabel('连接名称', { exact: true }).fill('共享资料服务');
    await editor().getByLabel('连接 MCP 地址', { exact: true }).fill('http://mcp.example.com:8080/mcp');
    await editor().getByLabel('连接 Bearer 凭据', { exact: true }).fill('fixture-private-token');
    await editor().getByRole('button', { name: '保存连接', exact: true }).click();
    await editor().waitFor({ state: 'hidden' });
    assert.equal(saved.at(-1).body.bearer_token, 'fixture-private-token'); checks++;
    assert.equal(saved.at(-1).body.url, 'http://mcp.example.com:8080/mcp'); checks++;
    assert.equal(saved.at(-1).body.stateful, true); checks++;
    assert.equal(tools.length, 0, '保存连接不会把连接误当作函数加入目录'); checks++;
    assert.equal(await manager.getByText('fixture-private-token', { exact: true }).count(), 0); checks++;
    await manager.getByRole('button', { name: '测试连接并发现工具', exact: true }).click();
    await manager.getByText('已发现 1 个远端函数', { exact: true }).waitFor(); checks++;
    await page.getByRole('tab', { name: '工具列表', exact: true }).click();
    await page.getByRole('tab', { name: 'MCP 连接', exact: true }).click();
    await manager.getByRole('button', { name: '编辑连接', exact: true }).click();
    await editor().getByLabel('连接名称', { exact: true }).click();
    assert.equal(await editor().getByLabel('连接 Bearer 凭据', { exact: true }).inputValue(), ''); checks++;
    await editor().getByRole('switch', { name: '保留服务端会话状态' }).click();
    await editor().getByRole('switch', { name: '共享 MCP 连接凭据', exact: true }).click();
    conflict = true;
    await editor().getByRole('button', { name: '保存连接', exact: true }).click();
    await editor().getByText('MCP 连接版本已变化，请刷新后重试', { exact: true }).waitFor(); checks++;
    assert.equal(await editor().getByLabel('连接名称', { exact: true }).inputValue(), '共享资料服务'); checks++;
    await editor().getByRole('button', { name: '保存连接', exact: true }).click();
    await editor().waitFor({ state: 'hidden' });
    assert.equal(saved.at(-1).body.bearer_token, undefined); checks++;
    assert.equal(saved.at(-1).body.share_credentials, true); checks++;
    assert.equal(saved.at(-1).body.stateful, false); checks++;
    await manager.getByRole('button', { name: '编辑连接', exact: true }).click();
    assert.equal(await editor().getByRole('switch', { name: '保留服务端会话状态' }).getAttribute('aria-checked'), 'false'); checks++;
    await editor().getByRole('button', { name: '关闭', exact: true }).click();
    await manager.getByRole('button', { name: '新建 MCP 连接', exact: true }).click();
    await editor().getByLabel('连接名称', { exact: true }).fill('本地资料服务');
    await editor().locator('.ant-select').filter({ has: page.getByRole('combobox', { name: 'MCP 传输方式', exact: true }) }).click();
    await page.locator('.ant-select-dropdown:visible .ant-select-item-option-content').filter({ hasText: 'stdio（受控容器）' }).click();
    await editor().locator('.ant-select').filter({ has: page.getByRole('combobox', { name: 'stdio 启动配置', exact: true }) }).click();
    await page.locator('.ant-select-dropdown:visible .ant-select-item-option-content').filter({ hasText: 'local_docs' }).click();
    await editor().getByLabel('stdio 追加参数', { exact: true }).fill('["--read-only"]');
    await editor().getByLabel('stdio 凭据环境变量', { exact: true }).fill('{"API_KEY":"fixture-env-key"}');
    await editor().getByRole('button', { name: '保存连接', exact: true }).click();
    await editor().waitFor({ state: 'hidden' });
    assert.equal(saved.at(-1).body.transport, 'stdio'); checks++;
    assert.equal(saved.at(-1).body.stateful, undefined); checks++;
    assert.deepEqual(saved.at(-1).body.env, { API_KEY: 'fixture-env-key' }); checks++;
    assert.equal(saved.at(-1).body.command, undefined); checks++;
    assert.equal(saved.at(-1).body.image, undefined); checks++;
    await manager.getByRole('button', { name: '编辑连接', exact: true }).nth(1).click();
    assert.equal(await editor().getByLabel('stdio 凭据环境变量', { exact: true }).inputValue(), '{}'); checks++;
    await editor().getByText(/环境变量加密保存，不回显/).waitFor(); checks++;
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true); checks++;
    await page.waitForFunction(() => !document.querySelector(".ant-message-notice"));
    await page.screenshot({ path: screenshotPath(`y-point-mcp-stdio-${layout}.png`), animations: 'disabled' });
    await editor().getByRole('button', { name: '关闭', exact: true }).click();
    const local = manager.getByRole('article', { name: '本地资料服务', exact: true });
    await page.reload();
    await local.getByText('stdio', { exact: true }).waitFor();
    assert.equal(await manager.getByRole('article').count(), 2); checks++;
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true); checks++;
    await page.screenshot({ path: screenshotPath(`mcp-connections-${layout}.png`), animations: 'disabled' });
    await local.getByRole('button', { name: '测试连接并发现工具', exact: true }).click();
    await local.getByRole('button', { name: '发布为工具', exact: true }).click();
    const toolEditor = page.getByRole('dialog', { name: '发布 MCP 工具', exact: true });
    await toolEditor.getByText('MCP 连接：本地资料服务，远端函数：lookup', { exact: true }).waitFor(); checks++;
    await toolEditor.getByLabel('显示名称', { exact: true }).fill('本地资料查询 Local Lookup');
    await toolEditor.getByLabel('用途', { exact: true }).fill('读取本地资料');
    await toolEditor.getByRole('button', { name: '确认发布', exact: true }).click();
    await toolEditor.waitFor({ state: 'hidden' });
    assert.equal(saved.at(-1).body.mcp_connection_id, 2); checks++;
    assert.equal(saved.at(-1).body.mcp_url, undefined); checks++;
    assert.equal(saved.at(-1).body.mcp_bearer_token, undefined); checks++;
    assert.equal(tools.length, 1); checks++;
    await local.getByText('已发布', { exact: true }).waitFor(); checks++;
    assert.equal(await local.getByRole('button', { name: '发布为工具', exact: true }).count(), 0); checks++;
    const remote = manager.getByRole('article', { name: '共享资料服务', exact: true });
    await remote.getByRole('button', { name: '测试连接并发现工具', exact: true }).click();
    catalogFailure = true;
    await manager.getByRole('button', { name: '刷新连接', exact: true }).click();
    await remote.getByText('无法核对工具发布状态：工具目录暂不可用', { exact: true }).waitFor(); checks++;
    assert.equal(await remote.getByRole('button', { name: '发布为工具', exact: true }).isDisabled(), true); checks++;
    catalogFailure = false;
    await remote.getByRole('button', { name: '重试目录', exact: true }).click();
    await remote.getByText('无法核对工具发布状态：工具目录暂不可用', { exact: true }).waitFor({ state: 'hidden' }); checks++;
    await page.waitForFunction(() => !document.querySelector('.ant-message-notice'));
    await page.screenshot({ path: `/tmp/yp-mcp-discovered-${layout}.png`, animations: 'disabled' });
    await remote.getByRole('button', { name: '发布为工具', exact: true }).click();
    const imported = page.getByRole('dialog', { name: '发布 MCP 工具', exact: true });
    assert.equal(await imported.getByLabel('显示名称', { exact: true }).inputValue(), 'lookup'); checks++;
    assert.equal(await imported.getByLabel('用途', { exact: true }).inputValue(), '查询资料'); checks++;
    await imported.getByText('MCP 连接：共享资料服务，远端函数：lookup', { exact: true }).waitFor(); checks++;
    assert.equal(tools.length, 1, '选择远端函数后应先确认 Tool 信息再保存'); checks++;
    toolConflict = true;
    await imported.getByRole('button', { name: '确认发布', exact: true }).click();
    await imported.getByText('同名 Tool 已存在', { exact: true }).waitFor(); checks++;
    assert.equal(await imported.getByLabel('显示名称', { exact: true }).inputValue(), 'lookup'); checks++;
    await imported.getByLabel('显示名称', { exact: true }).fill('远端天气 Weather');
    const previousCatalogRequests = catalogRequests;
    await imported.getByRole('button', { name: '确认发布', exact: true }).click();
    await imported.waitFor({ state: 'hidden' });
    await remote.getByText('远端天气 Weather · v1', { exact: true }).waitFor(); checks++;
    assert.equal(await remote.getByRole('button', { name: '发布为工具', exact: true }).count(), 0); checks++;
    assert.equal(tools.length, 2); checks++;
    assert.equal(saved.at(-1).body.mcp_connection_id, 1); checks++;
    assert.equal(saved.at(-1).body.mcp_tool_name, 'lookup'); checks++;
    assert.equal(saved.at(-1).body.display_name, '远端天气 Weather'); checks++;
    assert.equal(saved.at(-1).body.name, undefined, '前端只提交显示名称，由系统生成内部标识'); checks++;
    const stableModelName = tools[1].model_name;
    await remote.getByRole('button', { name: '查看工具', exact: true }).click();
    const editing = page.getByRole('dialog', { name: '编辑 Tool', exact: true });
    assert.equal(await editing.getByLabel('显示名称', { exact: true }).inputValue(), '远端天气 Weather'); checks++;
    assert.equal(await editing.getByLabel('显示名称', { exact: true }).isEnabled(), true); checks++;
    await editing.getByText(stableModelName, { exact: true }).waitFor(); checks++;
    await editing.getByLabel('显示名称', { exact: true }).fill('天气预报 新版 V2');
    await page.waitForFunction(() => !document.querySelector('.ant-message-notice'));
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true); checks++;
    await page.screenshot({ path: `/tmp/yp-tool-display-name-${layout}.png`, animations: 'disabled' });
    await editing.getByRole('button', { name: /保\s*存/ }).click();
    await editing.waitFor({ state: 'hidden' });
    await remote.getByText('天气预报 新版 V2 · v2', { exact: true }).waitFor(); checks++;
    await page.getByRole('tab', { name: '工具列表', exact: true }).click();
    await page.locator('.tools-page').getByText('天气预报 新版 V2', { exact: true }).waitFor(); checks++;
    assert.equal(tools[1].model_name, stableModelName); checks++;
    assert.equal(saved.at(-1).body.display_name, '天气预报 新版 V2'); checks++;
    assert.equal(saved.at(-1).body.name, undefined); checks++;
    assert.equal(saved.at(-1).body.mcp_tool_name, 'lookup'); checks++;

    remoteFunctions = ['lookup', 'search'];
    await page.getByRole('tab', { name: 'MCP 连接', exact: true }).click();
    await manager.getByRole('button', { name: '刷新连接', exact: true }).click();
    await remote.getByRole('button', { name: '测试连接并发现工具', exact: true }).click();
    await remote.getByRole('button', { name: '查看工具', exact: true }).waitFor(); checks++;
    await remote.getByRole('button', { name: '发布为工具', exact: true }).click();
    await imported.getByText('MCP 连接：共享资料服务，远端函数：search', { exact: true }).waitFor(); checks++;
    // 模拟另一个窗口在当前发布草稿打开期间已发布此函数。
    const previousSaves = saved.length;
    tools.push({ ...tools[1], id: 4, name: 'search', model_name: 'user_tool_4_search', display_name: '已有资料检索', mcp_tool_name: 'search' });
    await imported.getByRole('button', { name: '确认发布', exact: true }).click();
    await imported.getByText('远端函数已发布为「已有资料检索」，请关闭表单并查看已有工具。', { exact: true }).waitFor(); checks++;
    assert.equal(saved.length, previousSaves, '确认发布应先核对已发布工具'); checks++;
    await imported.getByRole('button', { name: '关闭', exact: true }).click();
    await remote.getByText('已有资料检索 · v2', { exact: true }).waitFor(); checks++;
    assert.equal(await remote.getByRole('button', { name: '发布为工具', exact: true }).count(), 0); checks++;

    assert.equal(catalogRequests > previousCatalogRequests, true, 'Tool 保存成功后必须刷新工具目录'); checks++;
    assert.deepEqual(errors, []); checks++;
    assert.deepEqual(unexpected, []); checks++;
    await context.close();
    console.log(`${layout}: 工具与连接页签、HTTP/stdio、发布与重复提示、查看已发布工具及目录刷新通过`);
  }
  console.log(`MCP 连接浏览器回归通过：${checks} 项断言；使用受控接口响应。`);
} finally { await browser.close(); }
