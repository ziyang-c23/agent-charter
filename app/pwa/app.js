'use strict';
const $ = (s) => document.querySelector(s);
const notice = $('[role=status]'),
  form = $('form'),
  boss = $('#boss');
const tabs = ['总览', '额度', '待办'];
const icons = [
  'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
  'M4 20V10M12 20V4M20 20V7',
  'M4 18h16l-2-4V9a6 6 0 0 0-12 0v5z M10 21h4',
];
let snap,
  tab = 0,
  session = 0,
  pending = false;

function el(tag, cls, ...children) {
  const node = document.createElement(tag);
  node.className = cls;
  node.append(...children.flat().filter((c) => c != null && c !== false));
  return node;
}
const small = (text) => el('small', '', text);
const note = (text) => el('div', 'meta', text);
const row = (...content) =>
  el('div', 'row', ...content.map((c) => (c instanceof Node ? c : el('span', '', c))));
const line = (...content) => el('div', 'line', ...content);
const card = (...content) => el('section', '', ...content);
const heading = (text) => el('h2', '', text);
const tile = (name, value, tone = '') => el('div', 'tile', small(name), el('b', tone, value));
const tiles = (...items) => el('div', 'tiles', ...items);
const fold = (title, ...content) => el('details', '', el('summary', '', title), ...content);
const pill = (text, tone) => el('span', 'pill ' + tone, text);
const money = (n) => (Number.isFinite(n) ? '$' + n.toFixed(2) : '—');
const usagePct = n => Number.isFinite(n) ? +n.toFixed(1)+'%' : '—';
const pct = n => Number.isFinite(n) ? '已用 '+Math.round(n)+'%' : '缺测';
const used = w => w?.usedPct ?? null;
const compact = n => n == null ? '—' : n >= 1e6 ? Math.round(n/1e5)/10+'M' : n >= 1000 ? Math.round(n/1000)+'K' : String(n);
const color = (w,n) => n == null ? 'meta' : tone(w?.severity ?? 'muted');
const resetDate = w => w.countdownBase ?? w.resetAt;
const poolTitle = p => p.displayTitle ?? p.title;
const windowTitle = w => w.displayTitle ?? w.label;
const action = (title, handler) => Object.assign(el('button','live',title), { onclick:handler });
function meter(n, shade) {
  if (!Number.isFinite(n)) return el('div','missing');
  const bar = el('progress', shade);
  bar.max = 100;
  bar.value = n;
  bar.setAttribute('aria-label',pct(n));
  bar.setAttribute('aria-valuetext',pct(n));
  return bar;
}
function localTime(value) {
  if (value == null || value === '') return '—';
  const ms = Number(value);
  const date = new Date(Number.isFinite(ms) ? ms * (ms < 1e11 ? 1000 : 1) : value);
  return Number.isFinite(date.getTime()) ? date.toLocaleString() : value;
}
const epoch = t => typeof t === 'number' ? t * (t < 1e11 ? 1000 : 1) : Date.parse(t);
const aged = (t,maxAge=1800) => Date.now()-epoch(t) > maxAge*1000;
const pastDeadline = a => a.expiresAt != null ? Date.now() > epoch(a.expiresAt) : aged(a.updatedAt);
function freshness(t, stale = false) {
  const n = Math.max(0, Math.floor((Date.now()-epoch(t))/1000));
  const age = !Number.isFinite(n) ? '未知' : n < 60 ? '刚刚' : n < 3600 ? Math.floor(n/60)+'m 前' : Math.floor(n/3600)+'h 前';
  return age + (stale || aged(t) ? ' · 已过期' : '');
}
function interval(reset) {
  if (!reset) return '未提供重置时间';
  const seconds = (epoch(reset)-Date.now())/1000;
  if (seconds <= 0) return '即将重置';
  if (seconds < 60) return '<1m 后重置';
  const m = Math.floor(seconds/60);
  return (m < 60 ? m+'m' : m < 1440 ? Math.floor(m/60)+'h '+m%60+'m' :
    Math.floor(m/1440)+'d '+Math.floor(m/60)%24+'h') + ' 后重置';
}
const sample = s => s.quota.generatedAt ?? s.updated?.quota ?? s.generatedAt;
const stale = s => s.reused || ['stale','error'].includes(s.quota.status) || aged(sample(s),s.quota.presentation?.maxAgeSeconds);
const oldAccount = a => ['stale','error'].includes(a.freshness) || pastDeadline(a);
const ended = w => w.expired || (resetDate(w) && epoch(resetDate(w)) <= Date.now());
const valid = w => !ended(w) && (w.severity ?? w.tone) !== 'muted' && used(w) != null;
function current(pool) {
  if (oldAccount(pool)) return null;
  return pool.windows.find(w=>w.id === pool.bottleneckWindowId && valid(w)) ?? null;
}
function highest(s) {
  if (stale(s)) return null;
  const { bottleneck:b } = s.quota.presentation ?? {};
  const accounts = s.quota.presentation?.accounts ?? [];
  const a = accounts.find(x => x.id === b?.accountId);
  const p = a?.pools.find(x => x.id === b.poolId);
  if (b && a && !oldAccount(a) && !oldAccount(b) && !ended(b) && !(p && oldAccount(p))) return b;
  return null;
}
function hero(s) {
  const b = highest(s);
  const k = s.view.kpis;
  const p = s.quota.platform;
  const sub = p?.subscription;
  const summary = balance(s) == null ? p?.message ?? '暂无有效余额' :
    (sub ? '剩 '+money(sub.remainingUsd)+' / '+money(sub.totalUsd)+'（已用 '+usagePct(sub.usedPct)+'）' :
      '钱包剩 '+money(balance(s)))+' · 今日 '+money(p.todayRealCostUsd);
  const n = used(b);
  const shade = color(b,n);
  return card(row(small('订阅最紧 · '+(b ? b.displayTitle+' · '+b.windowTitle : '暂无有效窗口')),
    action(k.needsBossCount ? k.needsBossCount+' 项待拍板 ›' : '活跃工作线 '+(k.activeRunCount ?? '—'),()=>select(2))),
    row(el('b','big '+shade,b?.dualLabel ?? '缺测')), meter(n,shade),
    b && note(b.resetLabel ?? interval(resetDate(b))),
    row(el('b','','平台 API'),action('查看详情 ↗',()=>select(1))),note(summary));
}
const health = { ok:'正常', stale:'已过期', error:'采集失败', degraded:'部分可用', not_configured:'未配置' };
function stateTitle({ displayTitle, scope, source, state }) {
  if (displayTitle != null) return displayTitle;
  if (state === 'error') {
    if (scope === 'runtime' && source === 'daemons') return '守护运行异常';
    if (scope === 'runtime' && ['frp', 'remoteHosts'].includes(source)) return '连接异常';
    if (scope === 'quota' && source === 'channel') return '测活异常';
  }
  return health[state];
}
const tone = code => code === 'crit' ? 'bad' : code;
const warning = d => d.severity ? ['warn','crit'].includes(d.severity) : !['ok','not_configured'].includes(d.state);
const balance = (s) => {
  const p = s.quota.platform;
  return stale(s) || aged(p?.updatedAt) || p?.status !== 'ok' || p?.legacyBalance || p?.available === false || p?.status === 'not_configured' || p?.balanceUsd == null
    ? null : s.view.kpis.platformBalanceUsd;
};
const days = (k) => k.platformRunwayDays == null ? '预计天数 —' : '约 ' + k.platformRunwayDays.toFixed(1) + ' 天';
const empty = (text) => el('div','empty',note(text));

function overview(s) {
  const { kpis:k, runs = [], runtimeSummary:r = {} } = s.view;
  const { bots = [], recentDecisions = [] } = s.ledger;
  const groups = new Map();
  for (const bot of bots) {
    if (!groups.has(bot.workspace)) groups.set(bot.workspace, []);
    groups.get(bot.workspace).push(bot);
  }
  const runtime = s.runtime;
  const services = [...(runtime.daemons ?? []), ...(runtime.frp?.items ?? []), ...(runtime.remoteHosts ?? [])];
  return [
    hero(s),
    heading('活跃工作线 · ' + (k.activeRunCount ?? '—')),
    !runs.length && card(empty('暂无活跃工作线')),
    ...runs.map((work) => card(
      row(pill(work.stateLabel,tone(work.tone)),small(work.workspace + ' · ' + work.id)),
      fold(el('div','item-title',work.title),
        work.cpuPct != null && note('CPU '+work.cpuPct+'%'),
        work.missingGates?.length > 0 && note('门禁缺项 · '+work.missingGates.join(' / ')),
        ...(work.warnings ?? []).map(note)),
      note('负责 ' + work.assignee + ' · 审验 ' + (work.reviewer || '—')),
    )),
    heading('Bot 矩阵'),
    ...Array.from(groups, ([name,items]) => {
      const drift = items.filter(b=>b.drift?.length).length;
      const details = fold(name+' · '+items.length+' 成员 · '+(drift ? '▲ '+drift+' 漂移' : '全部正常'),
        ...items.map(b=>line(row(b.orcaBot || b.id,small([b.engine,b.model].join(' · ')),
          b.drift?.length ? pill('▲ 漂移','bad') : small('在手 '+b.activeCount)))));
      details.open = !!drift || items.some(b=>b.activeCount);
      return card(details);
    }),
    !bots.length && note('暂无成员'),
    card(fold('本机 · 内存 ' + usagePct(r.memoryPct) + ' · 负载 ' + (r.load1m ?? '—'),
      note('活跃进程 ' + (r.activeAgents ?? '—') + ' / ' + (r.totalAgents ?? '—')),
      ...services.map((x) => row(x.name || x.label,small(x.status))))),
    card(fold('近期决策 · ' + recentDecisions.length,...recentDecisions.map((x) =>
      line(x.title,note(x.date + ' · ' + x.repo),note(x.summary))))),
  ];
}

function poolView(pool, old) {
  old ||= oldAccount(pool);
  const main = old ? null : current(pool);
  const dormant = !old && pool.dormant;
  const windows = pool.windows.map(w => {
    const n = old || !valid(w) ? null : used(w);
    const primary = main === w;
    const shade = color(w,n);
    return el('div',primary ? 'win primary' : 'win',
      row(windowTitle(w),primary && !dormant ? pill(w.limitLabel ?? '当前限制',shade) : null,
        el('b',shade,n == null ? pct(null) : w.dualLabel ?? '缺测')),
      meter(n,shade),small(ended(w) ? '即将重置' : w.resetLabel ?? interval(resetDate(w))));
  });
  if (dormant) {
    const d = fold(pool.dormantLabel ?? poolTitle(pool)+' · 已用 0%（未提供重置时间）',...windows);
    d.className = 'nested';
    return d;
  }
  return line(pool.id !== 'codex-main' && row(el('b','',poolTitle(pool)),old ? small('已过期') : null),...windows);
}

function platformCard(s,p,bars) {
  if (balance(s) == null) return el('div','nested meta','平台 API · '+(p.message ??
    (p.status === 'not_configured' ? '请在 Mac「额度」页连接' : '暂无有效余额')));
  const plan = p.subscription;
  const period = {monthly:'月度订阅',weekly:'每周订阅',daily:'每日订阅',yearly:'年度订阅'};
  const keys = (p.keyBreakdown ?? []).filter(k=>!k.hidden).map(k=>{
    const checks = k.checksSummary;
    return line(row(el('b','',k.name),small(k.maskedSuffix),
      pill(k.statusLabel ?? '未知', k.status === 1 ? 'good':'meta')),
      note([k.group,k.groupRatio != null ? k.groupRatio+'×' : null,k.isCoding && 'Coding',
        checks?.total ? '测活 '+checks.ok+'/'+checks.total : '未测'].filter(Boolean).join(' · ')),
      row('已用 '+money(k.usedUsd), k.unlimited ? '不限额' : '剩 '+money(k.remainingUsd)));
  });
  const summary = plan ? [
    row(el('b','',plan.planTitle),pill(period[plan.resetPeriod] ?? '订阅','live')),
    row('已用 '+money(plan.usedUsd)+' / '+money(plan.totalUsd),usagePct(plan.usedPct)),
    meter(plan.usedPct,'live'),
    row(el('b','','剩 '+money(plan.remainingUsd)), plan.nextResetAt &&
      small(new Date(epoch(plan.nextResetAt)).toLocaleDateString('zh-CN',{month:'long',day:'numeric'})+'重置')),
    p.walletBalanceUsd > 0 && note('钱包 +'+money(p.walletBalanceUsd))
  ] : [row('钱包剩余',money(balance(s)))];
  return card(row(el('h3','','平台 API'),small(p.accountLabel),small(freshness(p.updatedAt))),
    ...summary, row('累计已用',money(p.usedTotalUsd)),note(p.quotaUnitLabel),
    p.real24hCostUsd == null ? note('消费采集中 · 本地观测不足 1 小时') :
      tiles(tile('今日',money(p.todayRealCostUsd)),tile('近 24h', money(p.real24hCostUsd)),
        tile('日均估算', money(p.hourlyBurnRateUsd == null ? null : p.hourlyBurnRateUsd*24))),
    s.view.kpis.platformRunwayDays != null && note('预计可用 '+days(s.view.kpis)),
    p.chartReady && bars,p.chartReady && note('24h 前 → 现在 · '+(p.costSource === 'local_history' ? '本地差分' : '逐小时统计')),
    ...keys.slice(0,4),keys.length > 4 && fold('其余 '+(keys.length-4)+' 个密钥',...keys.slice(4)));
}

function spend(s) {
  const {platform:p = {}, presentation = {}, channels = {}} = s.quota;
  const checks = channels.modelSwitchChecks ?? [];
  const bars = el('div','bars');
  const series = p.hourlySeries24h ?? [];
  const peak = Math.max(0.001,...series.map((h) => h.costUsd ?? 0));
  for (const h of series) {
    const n = h.costUsd;
    const bar = el('span',n == null ? 'meta' : n === 0 ? 'good' : 'live');
    bar.style.height = n == null ? '2px' : n === 0 ? '4px' : Math.max(6, n / peak * 100) + '%';
    bar.title = localTime(h.hour) + ' · ' + (n == null ? '未采样' : money(n));
    bar.setAttribute('aria-label',bar.title);
    bars.append(bar);
  }
  return [
    row(small('订阅额度 · '+freshness(sample(s),stale(s))),action('刷新额度 ↻',()=>load(true))),
    ...(presentation.accounts ?? []).map(a=>{
      const old = stale(s) || oldAccount(a);
      return card(row(el('h3','',a.displayTitle ?? a.displayName),a.planLabel ? pill(a.planLabel,'meta') : null,
        el('small',old?'warn':'',freshness(a.updatedAt,old))),note(a.accountLabel),
        ...a.pools.map(pool=>poolView(pool,old)));
    }),
    platformCard(s,p,bars),
    !!checks.length && card(fold('渠道测活 · '+checks.reduce((n,c)=>n+c.okModels,0)+'/'+checks.reduce((n,c)=>n+c.totalModels,0)+' 可用'+
        (checks.some(c=>c.driftDetected)?' · ▲ 验真漂移':''),...checks.map(c=>row(c.name,small(c.okModels+'/'+c.totalModels))))),
    ...(presentation.telemetry ?? []).map(t=>{
      const count = t.messages24h == null ? t.requests24h+' 次请求' : t.messages24h+' 条消息';
      const usage = [t.inputTokens24h,t.outputTokens24h,t.cacheReadTokens24h,t.cacheCreationTokens24h];
      const total = usage.reduce((a,n)=>a+(n??0),0);
      return card(fold('Claude 本地参考 · 24h '+count+' · '+compact(total)+' tokens',
        note('本地对话统计，非独立额度。经平台中转的用量已计入平台消费。'),
        note(usage.map((n,i)=>['输入','输出','缓存读','缓存写'][i]+' '+compact(n)).join(' · ')),
        ...t.topModels.map(m=>row(m.id,small(m.messages)))));
    }),
  ];
}

function alerts(s) {
  const k = s.view.kpis;
  const issues = s.view.issues.flatMap(issue => {
    if (!issue.id?.startsWith('quota:low_quota:')) return [issue];
    if (stale(s)) return [];
    for (const a of s.quota.presentation?.accounts ?? []) {
      if (oldAccount(a)) continue;
      const p = a.pools.find(x=>'quota:low_quota:'+a.id+x.id === issue.id);
      if (!p) continue;
      const w = current(p);
      if (w && p.severity && p.bottleneckWindowId === w.id) return [issue];
    }
    return [];
  });
  const { needsBoss = [], schedules = [] } = s.ledger;
  return [
    tiles(tile('待拍板',k.needsBossCount ?? '—',needsBoss.length?'warn':'good'),tile('需处理',issues.length || '全部清空',issues.length?'bad':'good')),
    heading('待拍板 · ' + (k.needsBossCount ?? '—')),
    ...needsBoss.map((x) => card(row(pill('#'+x.number,'live'),small(x.bot)),el('b','',x.title))),
    !needsBoss.length && note('暂无待拍板事项'),
    heading('需处理 · ' + issues.length),
    ...issues.map((x) => card(el('b','issue-title ' + tone(x.tone),x.title),note(x.detail))),
    !issues.length && note('暂无需处理事项'),
    card(fold('全机合规 R1–R10 · '+(k.auditStatus ?? '—'),...Object.entries(s.ledger.healthSummary?.byRule ?? {}).map(([id,r])=>row(id,r.status,r.count)))),
    card(fold('数据源与接入状态 · ' + s.diagnostics.length,...s.diagnostics.map((d) =>
      line(row(d.title,small(stateTitle(d))),note((d.statusKind ?? d.state)==='not_configured'?'未接入 · 按需启用':d.reason+' · '+d.actionHint))))),
    card(fold('全仓心跳 · 正常 '+(k.healthySchedules??'—')+'/'+(k.totalSchedules??'—'),...schedules.map((x) => line(row(x.workspace + ' · ' + x.id,small(x.health)),note(x.lastNote))))),
  ];
}

function render() {
  const count = snap.view.kpis.needsBossCount;
  boss.hidden = !count;
  boss.textContent = count ? count + ' 待拍板' : '';
  const first = snap.diagnostics.find(warning);
  const date = tab === 1 ? sample(snap) : snap.generatedAt;
  const stamp = date ? '更新于 ' + new Date(date).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'}) : '等待首次更新';
  $('#stamp').replaceChildren(first ? el('small',tone(first.severity ?? 'warn'),first.title + ' · ' + stateTitle(first)) : small(stamp),refresh);
  const opened = new Map(
    [...$('article').querySelectorAll('details')].map(x=>[x.firstChild.textContent,x.open]),
  );
  $('article').replaceChildren(...[overview, spend, alerts][tab](snap).filter(Boolean));
  for (const d of document.querySelectorAll('details')) d.open = opened.get(d.firstChild.textContent) ?? d.open;
  [...$('nav').children].forEach((b, i) => b.setAttribute('aria-current', i === tab));
}
function select(i) {
  tab = i;
  render();
  scrollTo(0, 0);
}
tabs.forEach((title, i) => {
  const b = el('button', '');
  b.innerHTML = '<svg viewBox="0 0 24 24" width="21" height="21"><path d="' + icons[i] + '"/></svg>';
  b.append(title);
  b.onclick = () => select(i);
  $('nav').append(b);
});
boss.onclick = () => select(2);
const refresh = el('button', '', '刷新 ↻');
refresh.onclick = () => load(true);
function clearView() {
  session++;
  sessionStorage.removeItem('ws');
  snap = null;
  tab = 0;
  $('main').hidden = $('#logout').hidden = boss.hidden = true;
  $('article').replaceChildren();
  boss.textContent = $('#stamp').textContent = '';
  notice.replaceChildren();
  form.reset();
  form.hidden = false;
}
async function load(force = false) {
  if (pending) {
    if (force) notice.textContent = '正在刷新，请稍后重试';
    return;
  }
  pending = true;
  refresh.textContent = '刷新中…';
  if (!snap) notice.replaceChildren(el('div','skeleton','正在同步工作台状态…'));
  const id = session;
  try {
    if (force) {
      const result = await fetch('/api/v1/refresh', { method: 'POST' });
      if (result.status === 429) {
        notice.textContent = '正在刷新，请稍后重试';
        return;
      }
      if (!result.ok && result.status !== 401) throw Error();
    }
    const res = await fetch('/api/v1/snapshot', { cache: 'no-store' });
    if (id !== session) return;
    if (res.status === 401) {
      clearView();
      return;
    }
    if (!res.ok) throw Error();
    const data = await res.json();
    if (id !== session) return;
    if (data.schemaVersion !== 'charter.status.v1') throw Error();
    snap = data;
    render();
    form.hidden = true;
    $('main').hidden = $('#logout').hidden = false;
    notice.textContent = '';
    if (force)
      setTimeout(() => {
        if (id === session) load();
      }, 3000);
  } catch {
    if (id === session) {
      if (snap) { snap.reused = true; render(); }
      notice.replaceChildren('连接不可用 ', action('重新采集',()=>load()));
    }
  } finally {
    pending = false;
    refresh.textContent = "刷新 ↻";
  }
}
form.onsubmit = async (e) => {
  e.preventDefault();
  try {
    const res = await fetch('/api/login', {
      method: 'POST',
      headers: { Authorization: 'Bearer ' + $('input').value },
    });
    if (res.ok) {
      sessionStorage.setItem('ws', '1');
      form.reset();
      await load();
    } else notice.textContent = res.status === 429 ? '请在一分钟后重试' : '口令无效';
  } catch {
    notice.textContent = '登录失败，请检查连接';
  }
};
$('#logout').onclick = async () => {
  clearView();
  try {
    if (!(await fetch('/api/logout', { method: 'POST' })).ok) throw Error();
    notice.textContent = '';
  } catch {
    notice.textContent = '页面已清空，连接恢复后请清除站点 Cookie';
  }
};
if ('serviceWorker' in navigator)
  navigator.serviceWorker.register('/sw.js').catch(() => {
    notice.textContent = '离线页面不可用';
  });
setInterval(() => {
  if (snap && !document.hidden) load();
}, 30000);
if (sessionStorage.getItem('ws')) load();
else clearView();
