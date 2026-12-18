const { chromium } = require(process.env.PW_MODULE || 'playwright');
const fs = require('node:fs');
const assert = require('node:assert/strict');
const [port, password, state] = JSON.parse(fs.readFileSync(0, 'utf8'));
const dir = process.env.SHOTS || require('node:path').join(process.env.HOME, 'tmp', 'work-switch-shots');
fs.mkdirSync(dir, { recursive: true });
(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM, headless: true });
  try {
    const page = await browser.newPage({
      viewport: { width: 390, height: 844 },
      isMobile: true,
      hasTouch: true,
    });
    const errors = [];
    let requests = 0;
    page.on('console', (m) => {
      if (m.type() === 'error') errors.push(m.text());
    });
    page.on('pageerror', (e) => errors.push(e.message));
    page.on('request', (r) => {
      if (r.url().endsWith('/snapshot')) requests++;
    });
    await page.goto('http://127.0.0.1:' + port + '/');
    await page.fill('input', password);
    await page.click('form button');
    await page.waitForSelector('article section');
    assert.equal(requests, 1);
    assert.equal(await page.locator('nav button').count(), 3);
    if (state !== 'empty') {
      for (const expected of ['施工中·活体忙碌', '待跨族 L3', '双审 PASS·待合入', '停滞·无活体', '阻塞/驳回'])
        assert.equal(await page.getByText(expected, { exact: true }).count(), 1);
    }
    for (const colorScheme of ['light', 'dark']) {
      await page.emulateMedia({colorScheme});
      for (const [i, name] of ['overview', 'quota', 'alerts'].entries()) {
        await page.locator('nav button').nth(i).click();
        const text = await page.locator('article').textContent();
        assert.doesNotMatch(text, /username|user_id|Bearer |sk-[A-Za-z0-9]{12}|nulls|—s|NaN|undefined/);
        if (state !== 'rich') assert(!text.includes('$0'));
        if (state === 'empty') assert.equal(await page.locator('#stamp .warn').count(), 0);
        if (name === 'quota' && state !== 'empty') {
          assert.equal(await page.locator('section').filter({hasText:'Antigravity'}).count(), 1);
          assert.equal(await page.locator('details.nested:not([open])').count(), state === 'rich' ? 0 : 1);
          assert.match(text,/已用 47% · 剩 53%/);
          assert.equal(await page.locator('article .big').count(), 0);
          assert.equal(await page.locator('article progress').first().evaluate(bar=>bar.value), 59);
          const agy = page.locator('section').filter({hasText:'Antigravity'});
          const labels = await agy.locator('.win .row span:first-child').allTextContents();
          assert.deepEqual(labels,['Weekly','5h','Weekly','5h']);
          for (const phrase of ['已用 47%', '已用 9%', 'Claude / GPT','未提供重置时间','Claude 本地参考','27 条消息','2.6M'])
            assert(text.includes(phrase));
          assert(await page.locator('progress.good').count());
          if (state === 'unsynced') {
            assert.equal(await page.locator('#stamp .warn').count(), 0);
            assert.equal(await page.locator('.bars').count(), 0);
            assert(!text.includes('渠道测活'));
            assert(text.includes('Claude / GPT · 已用 0%（未提供重置时间）'));
            assert.equal(await page.locator('section').filter({hasText:'OpenAI'}).locator('.win').count(),1);
          }
        }
        if (name === 'quota' && state === 'rich') {
          assert(await page.locator('progress.warn').count());
          assert(await page.locator('progress.bad').count());
          assert(text.includes('即将重置'));
          assert(await page.locator('.missing').count());
          assert.equal(await page.locator('.bars span').count(), 24);
          for (const tone of ['good','live']) assert(await page.locator('.bars .' + tone).count());
          assert.match(text,/验真漂移/);
          for (const label of ['月度订阅','累计已用','$96.00','不限额','0.8×','平台额度 USD','钱包 +$25.00']) {
            assert(text.includes(label), label);
          }
        }
        if (name === 'alerts' && state === 'rich') {
          assert(text.includes('已用 99%') && text.includes('已用 82%'));
        }
        if (name === 'alerts' && state !== 'empty') {
          const titles = await page.locator('.issue-title').allTextContents();
          assert.equal(titles.length, 4);
          assert.equal(new Set(titles).size, titles.length);
        }
        const path = dir + '/' + [state, colorScheme, name].join('-');
        await page.screenshot({ path: path + '.png' });
        await page.locator('nav').evaluate(nav => nav.style.position='static');
        await page.screenshot({ path: path + '-full.png', fullPage:true });
        await page.locator('nav').evaluate(nav => nav.style.removeProperty('position'));
        for (const expanded of [true, false]) {
          const width = await page.evaluate((open) => {
            document.querySelectorAll('details').forEach((d) => (d.open = open));
            return document.documentElement.scrollWidth;
          }, expanded);
          assert.equal(width, 390);
        }
        console.log(state, colorScheme, name, '390px');
      }
    }
    assert.equal(requests, 1);
    if (state === 'rich') {
      const fixture = require('../../../tests/fixtures/status-v1.json');
      const result = await page.evaluate(data => {
        const labels = data.diagnostics.map(stateTitle);
        const b = highest(data);
        const account = data.quota.presentation.accounts[0];
        const windows = account.pools[0].windows;
        windows[0].limitLabel = '限制示例';
        account.pools[0].displayTitle = '池示例';
        data.diagnostics[0].displayTitle = '诊断示例';
        const diagnostic = stateTitle(data.diagnostics[0]);
        const cards = spend(data).filter(Boolean);
        const text = cards.map(c => c.textContent).join(' ');
        const legacy = {scope:'runtime', source:'frp', state:'error'};
        return {labels, text, diagnostic, old:stateTitle(legacy), shade:color(b,used(b)), reset:epoch(resetDate(b)),
          dormant:cards.some(c => c.querySelector('details.nested'))};
      }, fixture);
      assert.deepEqual(result.labels, ['采集失败','测活异常','守护运行异常','连接异常']);
      assert.equal(result.shade, 'bad');
      assert.equal(result.old, '连接异常');
      assert.equal(result.reset, 4070912400000);
      assert(result.dormant);
      assert.equal(result.diagnostic,'诊断示例');
      for (const label of ['池示例','限制示例','已用 90% · 剩 10%']) assert(result.text.includes(label));
      const fallback = await page.evaluate(data => {
        const p = data.quota.platform = {status:'ok', available:true, balanceUsd:12, walletBalanceUsd:12,
          usedTotalUsd:8, chartReady:false, real24hCostUsd:null, keyBreakdown:[]};
        data.view.kpis.platformBalanceUsd = p.balanceUsd;
        const page = spend(data).filter(Boolean);
        return [page.some(c=>c.querySelector('.bars')),page.map(c=>c.textContent).join(' ')];
      }, fixture);
      assert.equal(fallback[0], false);
      assert.match(fallback[1], /钱包剩余.*\$12\.00.*累计已用.*\$8\.00.*采集中/);
      console.log('Shared status contract passed');
    }
    await page.click('#logout');
    await page.waitForSelector('form');
    assert.equal(await page.locator('article').textContent(), '');
    await page.waitForFunction(async () => (await caches.keys()).length > 0);
    const urls = await page.evaluate(async () => {
      await navigator.serviceWorker.ready;
      const lists = await Promise.all(
        (await caches.keys()).map(async (k) => (await (await caches.open(k)).keys()).map((r) => r.url)),
      );
      return lists.flat();
    });
    assert(urls.length > 0 && urls.every((url) => !url.includes('/api/')));
    assert.deepEqual(errors, []);
    console.log('No errors');
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
