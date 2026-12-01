import assert from 'node:assert/strict';
import { chromium } from 'playwright';
import { agUiData, agUiFrames, agUiSnapshot } from './ag-ui-fixtures.mjs';

const base = process.env.WEB_BASE_URL || 'http://127.0.0.1:5173';
const browser = await chromium.launch({ headless: true, ...(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : { channel: 'chrome' }) });
try {
  for (const width of [1280, 375]) {
    const page = await browser.newPage({ viewport: { width, height: 920 } });
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.addInitScript(() => sessionStorage.setItem('yp.access_token', 'fixture'));
    const now = new Date().toISOString();
    const source = { id: 'source', agent_id: 11, model_id: 4, title: '项目方案', version: 3, archived: false, create_time: now, update_time: now };
    const rows = ['共同预算', '六万元', '后续方案', '自研'].map((content, index) => ({
      id: index + 1, role: index % 2 ? 'assistant' : 'user', content, run_id: index < 2 ? 'first' : 'later',
      create_time: now, attachments: [], artifacts: [], run_state: 'completed',
    }));
    const attempts = [];
    let branch;
    await page.route('**/api/v1/**', async route => {
      const path = new URL(route.request().url()).pathname;
      const send = data => route.fulfill({ json: { code: 200, data: agUiData(path, data) } });
      if (path.endsWith('/auth/me')) return send({ id: 1, username: 'tester', role: 'user' });
      if (path.endsWith('/agents/11')) return send({ id: 11, name: '项目助手', enabled: true, default_model_id: 4 });
      if (path.endsWith('/runtime-limits')) return send({ upload_max_bytes: 10485760, context_max_bytes: 10485760, max_files: 5 });
      if (path.endsWith('/sessions')) return send({ items: branch ? [branch, source] : [source], total: branch ? 2 : 1, page: 1, page_size: 20 });
      if (path.endsWith('/sessions/source')) return send(source);
      if (branch && path.endsWith('/sessions/' + branch.id)) return send(branch);
      if (path.endsWith('/approval-policy')) return send({ mode: 'ask', version: 1, tools: [] });
      if (path.endsWith('/models') || path.endsWith('/knowledge-retrievals') || path.endsWith('/memory-retrievals')) return send([]);
      if (path.endsWith('/metrics')) return send({ run_count: 0, active_run_count: 0, elapsed_ms: 0, total_tokens: null, missing_duration_runs: 0, calculated_at: now });
      if (path.endsWith('/runs')) return send({ items: [], total: 0 });
      if (path.endsWith('/ag-ui/threads/source')) return send(rows);
      if (path.endsWith('/source/runs/first/branches')) {
        assert.equal(route.request().method(), 'POST');
        attempts.push(route.request().postDataJSON().branch_id);
        branch = { ...source, id: attempts[0], source_session_id: source.id, source_run_id: 'first', title: '项目方案 · 分支' };
        if (attempts.length === 1) return route.abort('failed');
        assert.equal(attempts[1], attempts[0]);
        return send(branch);
      }
      if (branch && path.endsWith('/ag-ui/threads/' + branch.id)) {
        return send({ threadId: branch.id, version: 1, inheritedMessageCount: 2,
          messages: rows.slice(0, 2).map(({ id, role, content }) => ({ id: String(id), role, content })), messageDetails: {} });
      }
      if (path.endsWith('/ag-ui/snapshot')) {
        const run = { id: path.split('/').at(-3), state: 'completed' };
        return send(agUiSnapshot(run, agUiFrames(run)));
      }
      throw new Error('未处理的页面请求 ' + path);
    });
    await page.goto(base + '/agents/11/sessions/source');
    const action = page.getByRole('button', { name: '从此轮新建分支' }).first();
    await action.waitFor();
    assert.equal((await action.innerText()).trim(), '从此轮新建分支');
    await action.click();
    await page.locator('.ant-message-error').waitFor();
    await action.click();
    await page.getByRole('button', { name: '来源会话' }).waitFor();
    await page.getByText('六万元', { exact: true }).waitFor();
    assert.equal(await page.getByText('自研', { exact: true }).count(), 0);
    assert.equal(await page.getByRole('button', { name: '从此轮新建分支' }).count(), 0);
    assert.equal(await page.getByText('继承自分支起点').count(), 2);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
    await page.getByRole('button', { name: '来源会话' }).click();
    await page.getByText('自研', { exact: true }).waitFor();
    assert.deepEqual(errors, []);
    await page.close();
    console.log(width + 'px 分支操作、创建重试、历史边界与来源导航通过');
  }
} finally {
  await browser.close();
}
