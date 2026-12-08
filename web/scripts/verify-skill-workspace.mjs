import { screenshotPath } from "./screenshot-paths.mjs";
import assert from 'node:assert/strict';
import { chromium } from 'playwright';
const base = process.env.WEB_BASE_URL || 'http://127.0.0.1:5173';
const browser = await chromium.launch({ headless: true, ...(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : { channel: 'chrome' }) });
let checks = 0;
let activePage;
try {
  for (const width of [1280, 390]) {
    const context = await browser.newContext({ viewport: { width, height: 1000 }, reducedMotion: 'reduce' });
    await context.addInitScript(() => { if (window === window.top) sessionStorage.setItem('yp.access_token', 'fixture'); });
    const page = await context.newPage(); activePage = page; const errors = [], unexpected = [], saves = [];
    page.on('pageerror', error => errors.push(error.message));
    const texts = { 'SKILL.md': '---\nname: review-package\ndescription: 审查合同并生成报告\n---\n\n# 审查步骤\n\n读取 [准则](references/policy.md)，调用 scripts/check.py，再按 assets/templates/report.docx 生成报告。', 'references/policy.md': '原始审查准则', 'scripts/check.py': 'import json\nprint(json.dumps(True))', 'y-point.yaml': 'scripts:\n  scripts/check.py:\n    input_schema:\n      type: object\n      properties: {}\n' };
    const longFile = '这是一个用于验证图标与长文件名单行对齐的参考文档.md';
    texts[`references/${longFile}`] = '长文件名布局验证';
    texts['assets/schemas/report.json'] = JSON.stringify({ type: 'object', properties: { title: { type: 'string' } } });
    const binaries = new Set(['assets/templates/report.docx']);
    const uploads = [];
    let revision = 1, published = 1, conflict = true, verified = false;
    const entry = path => ({ path, bytes: 90, sha256: `${path}:${texts[path] || 'docx'}`, is_text: path in texts, media_type: path in texts ? 'text/plain' : 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', package_file: true });
    const files = () => [...Object.keys(texts), ...binaries].map(entry);
    const settings = { category: '审查', visibility: 'private', enabled: true };
    const draft = () => ({ revision, base_version: published, content_hash: 'fixed-hash', files: files(), settings });
    const skill = () => ({ id: 7, name: 'review-package', description: '审查合同并生成报告', owner_id: 1, category: '审查', visibility: 'private', enabled: true, current_version: published });
    const readiness = () => ({ revision, content_hash: 'fixed-hash', valid: true, errors: [], warnings: [], config: { templates: texts['y-point.yaml'].startsWith('{') ? JSON.parse(texts['y-point.yaml']).templates || {} : {}, scripts: { 'scripts/check.py': { input_schema: { type: 'object', properties: {} } } }, required_tools: [] }, scripts: [{ path: 'scripts/check.py', verified, environment: { state: 'not_required' } }] });
    const agent = { id: 12, name: '合同审查 Agent', skill_ids: [], version: 2 };
    const agentCatalog = [
      { id: 13, name: '归档 Agent', skill_ids: [] },
      ...Array.from({ length: 20 }, (_, index) => ({ id: 20 + index, name: `合同录入 Agent ${index + 1}`, skill_ids: [] })),
      { id: 14, name: '合同审查归档 Agent', skill_ids: [7] },
      agent,
    ];
    const versions = [{ version: 1, content_hash: 'original-hash', create_time: '2026-11-06T11:00:00', manifest: files() }];
    await page.route('**/api/v1/**', async route => {
      const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method();
      const send = (data, status = 200, message = '操作成功') => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify({ code: status < 400 ? status : 10005, message, data }) });
      if (path.endsWith('/auth/me')) return send({ id: 1, username: 'tester', role: 'admin' });
      if (path === '/api/v1/skills') return send([skill()]);
      if (path === '/api/v1/agents') {
        const query = url.searchParams.get('q') || '';
        const page = Number(url.searchParams.get('page'));
        const pageSize = Number(url.searchParams.get('page_size'));
        const matches = agentCatalog.filter(item => item.name.includes(query));
        return send({ items: matches.slice((page - 1) * pageSize, page * pageSize), total: matches.length, page, page_size: pageSize });
      }
      if (path === '/api/v1/agents/12') {
        if (method === 'PUT') {
          assert.deepEqual(request.postDataJSON(), { attach_skill_id: 7, expected_version: agent.version });
          agent.skill_ids = [7];
        }
        return send(agent);
      }
      if (path.endsWith('/workspace')) return send({ skill: skill(), draft: draft(), readonly: false, versions });
      if (path.endsWith('/files/preview')) return send({ artifact_id: 'template', filename: 'report.docx', media_type: 'docx', kind: 'html', content: '<h1>报告模板 {{ title }}</h1>', sheets: [], notice: '正文和表格内容预览', truncated: false });
      if (path.endsWith('/files') && method === 'GET') {
        const file = url.searchParams.get('path');
        if (url.searchParams.get('download')) return route.fulfill({ contentType: 'application/octet-stream', headers: { 'Content-Disposition': 'attachment; filename="report.docx"' }, body: 'fixture-docx' });
        return route.fulfill({ contentType: 'text/plain', body: texts[file] ?? '' });
      }
      if (path.endsWith('/draft') && method === 'PUT') {
        const body = request.postDataJSON(); saves.push(body);
        if (conflict) return send(null, 409, '草稿已变化，请刷新后比较修改');
        assert.equal(body.expected_revision, revision);
        Object.assign(texts, body.files); (body.delete_paths || []).forEach(file => delete texts[file]);
        for (const [old, target] of Object.entries(body.renames || {})) { texts[target] = texts[old]; delete texts[old]; }
        revision++; return send(draft());
      }
      if (path.endsWith('/draft') && method === 'POST') { revision++; return send(draft()); }
      if (path.endsWith('/draft/files')) {
        const form = await new Response(request.postDataBuffer(), { headers: { 'content-type': request.headers()['content-type'] } }).formData();
        assert.equal(Number(form.get('expected_revision')), revision);
        const paths = JSON.parse(form.get('paths')); uploads.push(paths); paths.forEach(path => binaries.add(path)); revision++; return send(draft());
      }
      if (path.endsWith('/draft/validate')) return send(readiness());
      if (path.endsWith('/scripts/prepare')) return send({ path: 'scripts/check.py', verified, environment: { state: 'not_required' } });
      if (path.endsWith('/scripts/test')) return send({ job_id: 'script-check-job', state: 'queued' }, 202);
      if (path.endsWith('/tools/script-tests/script-check-job')) {
        verified = true; return send({ path: 'scripts/check.py', state: 'completed', verified, result: '{"valid":true}' });
      }
      if (path.endsWith('/draft/publish')) { published++; revision++; versions.unshift({ version: published, content_hash: 'fixed-hash', create_time: '2026-11-06T11:30:00', manifest: files() }); return send({ ...skill(), readiness: readiness() }, 201); }
      if (path.endsWith('/export')) return route.fulfill({ contentType: 'application/zip', headers: { 'Content-Disposition': 'attachment; filename="skill.zip"' }, body: 'fixture-zip' });
      unexpected.push(`${method} ${path}`); return send(null, 404, 'unexpected');
    });
    async function section(label) {
      if (width >= 768) { await page.getByRole('tab', { name: label, exact: true }).click(); return; }
      const input = page.getByRole('combobox', { name: 'Skill 工作区栏目', exact: true });
      await page.locator('.ant-select').filter({ has: input }).click();
      await page.locator('.ant-select-dropdown:visible').getByText(label, { exact: true }).click();
    }
    await page.goto(`${base}/skills`);
    await page.getByRole('button', { name: '工作区', exact: true }).click();
    const exportZip = page.getByRole('button', { name: '导出 ZIP', exact: true });
    const category = page.getByRole('textbox', { name: 'Skill 分组', exact: true });
    const visibility = page.locator('.ant-select').filter({
      has: page.getByRole('combobox', { name: 'Skill 可见性', exact: true }),
    });
    const enabledLabel = page.getByText('启用 Skill', { exact: true });
    const enabledSwitch = page.getByRole('switch', { name: '启用 Skill', exact: true });
    await category.waitFor();
    const [exportBox, categoryBox, visibilityBox, enabledLabelBox, enabledSwitchBox] =
      await Promise.all([exportZip, category, visibility, enabledLabel, enabledSwitch].map(control => control.boundingBox()));
    assert.ok(categoryBox.y > exportBox.y + exportBox.height, '分组输入框位于导出按钮下方'); checks++;
    assert.ok(categoryBox.width <= 260 && visibilityBox.width <= 140, '分组和可见性控件限制宽度'); checks++;
    assert.ok(enabledSwitchBox.x - enabledLabelBox.x - enabledLabelBox.width >= 8, '启用文字与开关之间留有间距'); checks++;
    await page.screenshot({ path: screenshotPath(`y-point-skill-overview-${width}.png`), animations: 'disabled' });
    await page.getByRole('button', { name: '添加到 Agent', exact: true }).click();
    const attachDialog = page.getByRole('dialog', { name: '添加到 Agent' });
    const agentPicker = attachDialog.getByRole('combobox', { name: '搜索并选择 Agent', exact: true });
    const agentDropdown = page.locator('.ant-select-dropdown:visible');
    await agentPicker.waitFor();
    assert.equal(await attachDialog.getByRole('button', { name: /^(上一页|下一页)$/ }).count(), 0); checks++;
    const dialogBox = await attachDialog.boundingBox();
    assert.ok(dialogBox.x >= 0 && dialogBox.x + dialogBox.width <= width, '添加弹窗位于视口内'); checks++;
    if (width >= 768) { assert.equal(dialogBox.width, 720, '桌面添加弹窗加宽'); checks++; }
    assert.equal(await attachDialog.locator('input').count(), 1, '使用同一个输入框搜索和选择 Agent'); checks++;
    await agentPicker.click();
    await agentDropdown.getByText('归档 Agent', { exact: true }).waitFor(); checks++;
    await agentPicker.fill('不存在的 Agent');
    await agentDropdown.getByText('未找到 Agent', { exact: true }).waitFor(); checks++;
    await agentPicker.fill('合同');
    await agentDropdown.getByText('合同录入 Agent 1', { exact: true }).waitFor();
    assert.equal(await agentDropdown.getByText('归档 Agent', { exact: true }).count(), 0); checks++;
    const nextAgents = page.waitForResponse(response => {
      const url = new URL(response.url());
      return url.pathname === '/api/v1/agents' && url.searchParams.get('q') === '合同' && url.searchParams.get('page') === '2';
    });
    const agentList = agentDropdown.locator('.rc-virtual-list-holder');
    await agentList.hover();
    await page.mouse.wheel(0, 2400);
    assert.equal((await nextAgents).ok(), true); checks++;
    await agentList.evaluate(list => { list.scrollTop = list.scrollHeight; });
    assert.equal(await agentPicker.inputValue(), '合同');
    await agentDropdown.locator('.ant-select-item-option-disabled').getByText('合同审查归档 Agent（已添加）', { exact: true }).waitFor(); checks++;
    await agentList.evaluate(list => { list.scrollTop = 0; });
    await agentDropdown.getByText('合同录入 Agent 1', { exact: true }).waitFor(); checks++;
    await agentPicker.fill('审查');
    await agentDropdown.getByText('合同审查 Agent', { exact: true }).click();
    await page.screenshot({ path: screenshotPath(`y-point-skill-attach-${width}.png`), animations: 'disabled' });
    await attachDialog.getByRole('button', { name: /^添\s*加$/ }).click();
    await page.getByText('已添加到 合同审查 Agent', { exact: true }).waitFor(); checks++;
    assert.equal(await page.getByText('脚本试运行', { exact: true }).count(), 0); checks++;
    await section('文件');
    await page.getByRole('textbox', { name: '编辑 SKILL.md', exact: true }).waitFor();
    assert.ok((await page.getByRole('textbox', { name: '编辑 SKILL.md', exact: true }).inputValue()).includes('审查步骤')); checks++;
    const pathFailures = [];
    for (const directory of ['', 'references', 'scripts', 'assets/templates', 'assets/schemas', 'assets/examples']) {
      const target = page.getByRole('combobox', { name: '上传目标目录', exact: true });
      await page.locator('.ant-select').filter({ has: target }).click();
      await page.locator('.ant-select-dropdown:visible').getByText(directory ? `${directory}/` : '根目录', { exact: true }).click();
      await page.getByRole('button', { name: '新建文件', exact: true }).click();
      const expected = directory ? `${directory}/new.md` : 'new.md';
      const actual = await page.getByRole('textbox', { name: '新文件路径', exact: true }).inputValue();
      if (actual !== expected) pathFailures.push({ directory, expected, actual });
      await page.getByRole('button', { name: /^(取\s*消|Cancel)$/ }).click(); checks++;
      await page.getByRole('dialog').waitFor({ state: 'hidden' });
    }
    const treeLayout = await page.locator('.skill-file-tree .ant-tree-node-content-wrapper').evaluateAll(nodes => nodes.flatMap(node => {
      const icon = node.querySelector('.ant-tree-iconEle'), title = node.querySelector('.ant-tree-title');
      if (!icon || !title) return [];
      const a = icon.getBoundingClientRect(), b = title.getBoundingClientRect();
      return Math.abs((a.top + a.bottom - b.top - b.bottom) / 2) > 3 ? [{ title: title.textContent, iconTop: a.top, titleTop: b.top }] : [];
    }));
    assert.deepEqual({ pathFailures, treeLayout }, { pathFailures: [], treeLayout: [] }, '新建路径跟随所选目录，文件树图标和名称保持同行'); checks++;
    const initialTarget = page.getByRole('combobox', { name: '上传目标目录', exact: true });
    await page.locator('.ant-select').filter({ has: initialTarget }).click();
    await page.locator('.ant-select-dropdown:visible').getByText('references/', { exact: true }).click();
    await page.getByRole('textbox', { name: '编辑 SKILL.md', exact: true }).fill('保留未保存正文');
    await page.getByText('有未保存修改', { exact: true }).waitFor();
    await page.getByRole('button', { name: '保存并使用', exact: true }).click();
    await page.getByText('草稿已变化，请刷新后比较修改', { exact: true }).waitFor();
    assert.equal(saves[0]?.expected_revision, 1);
    assert.deepEqual(saves[0]?.files, { 'SKILL.md': '保留未保存正文' });
    assert.equal(await page.getByRole('textbox', { name: '编辑 SKILL.md', exact: true }).inputValue(), '保留未保存正文'); checks++;
    conflict = false;
    await page.getByRole('button', { name: '保存并使用', exact: true }).click();
    await page.getByText('可使用 · v2', { exact: true }).waitFor();
    assert.deepEqual(saves[1].files, { 'SKILL.md': '保留未保存正文' }); checks++;
    await page.getByRole('button', { name: '新建文件', exact: true }).click();
    await page.getByRole('textbox', { name: '新文件路径', exact: true }).fill('references/new.md');
    await page.getByRole('button', { name: '保存到草稿', exact: true }).click();
    await page.getByRole('textbox', { name: '编辑 references/new.md', exact: true }).waitFor();
    await page.getByRole('textbox', { name: '编辑 references/new.md', exact: true }).fill('# 新参考资料\n\n- 校验事实\n- 生成报告');
    await page.locator('.ant-segmented').getByText('预览', { exact: true }).click();
    await page.getByRole('heading', { name: '新参考资料', exact: true }).waitFor(); checks++;
    await page.getByRole('button', { name: '保存并使用', exact: true }).click();
    await page.getByText('可使用 · v3', { exact: true }).waitFor();
    const target = page.getByRole('combobox', { name: '上传目标目录', exact: true });
    await page.locator('.ant-select').filter({ has: target }).click();
    await page.locator('.ant-select-dropdown:visible').getByText('assets/templates/', { exact: true }).click();
    await page.locator('input[type=file]').first().setInputFiles(['summary.docx', 'detail.docx'].map(name => ({ name, mimeType: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', buffer: Buffer.from('fixture-docx') })));
    await page.getByText('2 个文件已保存到草稿', { exact: true }).waitFor();
    assert.deepEqual(uploads[0], ['assets/templates/summary.docx', 'assets/templates/detail.docx']); checks++;
    await section('产物模板');
    const schemaSelect = page.getByRole('combobox', { name: 'assets/templates/summary.docx 字段文件', exact: true });
    await page.locator('.ant-select').filter({ has: schemaSelect }).click();
    await page.locator('.ant-select-dropdown:visible .ant-select-item-option-content').filter({ hasText: /^report\.json$/ }).click();
    await page.getByRole('button', { name: '保存并使用', exact: true }).click();
    await page.getByText('可使用 · v4', { exact: true }).waitFor();
    assert.equal(JSON.parse(saves.at(-1).files['y-point.yaml']).templates['assets/templates/summary.docx'], 'assets/schemas/report.json'); checks++;
    await section('文件');
    await page.getByTitle('assets/templates/report.docx', { exact: true }).click();
    const frame = page.frameLocator('iframe[title="文档内容预览"]');
    await frame.getByRole('heading', { name: '报告模板 {{ title }}', exact: true }).waitFor(); checks++;
    const download = page.waitForEvent('download'); await page.getByRole('button', { name: '下载当前文件', exact: true }).click(); assert.equal((await download).suggestedFilename(), 'report.docx'); checks++;
    await page.screenshot({ path: screenshotPath(`y-point-skill-workspace-${width}.png`), fullPage: true, animations: 'disabled' });
    await page.getByRole('button', { name: '高级设置', exact: true }).click();
    await section('脚本试运行');
    await page.getByText('待登记', { exact: true }).waitFor();
    await page.getByRole('button', { name: '试运行脚本', exact: true }).click();
    await page.getByText('已登记', { exact: true }).waitFor(); checks++;
    await section('版本历史');
    await page.getByText('v4', { exact: true }).waitFor();
    await page.getByRole('button', { name: '比较正文', exact: true }).first().click();
    await page.getByRole('heading', { name: '当前草稿正文', exact: true }).waitFor(); checks++;
    const comparison = page.getByRole('dialog', { name: /正文比较/ });
    await comparison.getByRole('button', { name: /^(关\s*闭|Close)$/ }).click();
    await comparison.waitFor({ state: 'hidden' });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false, `移动端宽度 ${width} 无页面横向溢出`); checks++;
    assert.deepEqual(errors, []); assert.deepEqual(unexpected, []); checks += 2;
    console.log(`width ${width}: passed`); await context.close();
  }
  console.log(`Skill 工作区 ${checks} 项浏览器断言通过（桌面和移动端，受控 API）`);
} catch (failure) { if (activePage) { await activePage.screenshot({ path: screenshotPath('y-point-skill-failure.png'), fullPage: true }); console.error(await activePage.locator('body').innerText()); } throw failure; } finally { await browser.close(); }
