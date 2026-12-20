'use strict';

// Keys live in the browser only. sessionStorage is the default (cleared when the
// tab closes); "remember" also writes localStorage so embedded previews that
// open a fresh session do not ask for the key on every reload.
const KEY_STORAGE = { gateway: 'facet_key', admin: 'facet_admin_key' };

// 免费模型识别：全系统唯一一处前端口径定义，与后端 model_tier /
// probe.FREE_ID_RE 同值。OpenRouter 只有 :free/-free 后缀算免费，
// openrouter/auto 等不带后缀的是付费路由；渠道编辑器「只选免费」与
// 向导免费档的候选过滤都复用此函数，避免各写一套。
const FREE_ID_RE = /(:free|-free)$/i;
function isFreeModelId(m) { return FREE_ID_RE.test(String(m || '')); }

function readStoredKey(kind) {
  try {
    return sessionStorage.getItem(KEY_STORAGE[kind])
      || localStorage.getItem(KEY_STORAGE[kind]) || '';
  } catch (_) { return ''; }
}

function storeKey(kind, value, remember) {
  try {
    if (value) sessionStorage.setItem(KEY_STORAGE[kind], value);
    else sessionStorage.removeItem(KEY_STORAGE[kind]);
    if (remember && value) localStorage.setItem(KEY_STORAGE[kind], value);
    else localStorage.removeItem(KEY_STORAGE[kind]);
  } catch (_) { /* private mode */ }
}

const PAGE_TITLES = {
  dashboard: '仪表板', free: '免费模型',
  channels: '渠道配置', routes: '路由链', models: '模型接入',
  subscriptions: '套餐订阅', vendors: '厂家管理',
  access: '接入信息',
  apikeys: 'API Keys', adminkey: '管理密钥',
  status: '运行状态', maintenance: '自维护', usage: '用量报表', compare: '模型对比', requests: '请求日志',
  members: '成员用量',
  messages: '消息',
  quickstart: '快速开始',
  integration: '接入文档',
};

const state = {
  config: null,
  snapshot: null,
  tab: 'dashboard',
  channelFilter: '',
  // 渠道页状态下拉：'' 全部 / ok 可用 / unconfigured 未配置 / off 已停用。
  channelStatusFilter: '',
  keysFilter: '',
  vendorFilter: '',
  key: readStoredKey('gateway'),
  adminKey: readStoredKey('admin'),
  requests: null,
  editing: -1,
  subs: null,
  editingSub: -1,
  providers: null,
  usage: null,
  usageFilter: '',
  usageRange: 30,
  usageDay: null,
  memberRange: 30,
  notify: null,
  report: null,
  maintenance: null,
  freeFilter: 'all',
  freeKind: '',
  freeQuery: '',
  freeSort: 'status', // 'status' 可用优先 | 'ability' 能力分优先
  maintlog: null,
  freealignLogs: null,
  backups: null,
  dashUsage: null,
  channelUsage: null,
  // 请求日志：channel 由后端跨归档筛选，其余条件在已取回的窗口内过滤。
  // requestsLimit 是「加载更多」逐级抬高的取回条数（上限 500，与后端一致）。
  requestFilter: { status: '', query: '', range: 'all', channel: '' },
  requestsLimit: 200,
  // 关键表格的列排序状态：null 表示后端默认顺序，点击表头后为 { key, dir }。
  sort: { usageModels: null, members: null, compare: null },
};

const $ = (id) => document.getElementById(id);
const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (c) => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
}[c]));
// 大数字自动换单位：≥1e9 显示 B、≥1e6 显示 M，小数尾零去掉（1,125,149,609 → 1.13B）。
// 精确值交给调用方放进 title 提示，卡片显示紧凑值。
const fmtBig = (n) => {
  const abs = Math.abs(Number(n) || 0);
  if (abs >= 1e9) return ((n / 1e9).toFixed(2).replace(/\.?0+$/, '')) + 'B';
  if (abs >= 1e6) return ((n / 1e6).toFixed(2).replace(/\.?0+$/, '')) + 'M';
  return n.toLocaleString();
};

// Compact number for vendor quota cells: 1234567.5 -> "1,234,567.5".
const fmtNum = (v) => (v === null || v === undefined || isNaN(Number(v)))
  ? '—' : Number(v).toLocaleString('en-US', { maximumFractionDigits: 2 });

// Compact token counts for chart labels: 40298224 -> "40.3M", 411208 -> "411K".
const fmtTok = (v) => {
  const n = Number(v);
  if (!isFinite(n)) return '—';
  if (n >= 1e9) return `${parseFloat((n / 1e9).toFixed(2))}B`;
  if (n >= 1e6) return `${parseFloat((n / 1e6).toFixed(2))}M`;
  if (n >= 1e3) return `${parseFloat((n / 1e3).toFixed(1))}K`;
  return `${n}`;
};

// Embedded/IDE webviews have no native dialogs (calling one throws
// "prompt() is not supported."). Use an in-page overlay instead, and never
// reuse #modal so an open channel/subscription editor keeps its unsaved draft.
function askText({ title, message, value = '', password = false, remember = false,
  withInput = true, confirmText = '确定' }) {
  return new Promise((resolve) => {
    const wrap = document.createElement('div');
    wrap.className = 'modal-backdrop ask-backdrop';
    wrap.innerHTML = `<div class="modal ask-modal" role="dialog" aria-modal="true">
      <div class="modal-head"><h2>${esc(title)}</h2></div>
      <p class="hint ask-message">${esc(message)}</p>
      ${withInput ? `<input class="ask-input" type="${password ? 'password' : 'text'}" value="${esc(value)}" autocomplete="off" spellcheck="false">` : ''}
      ${remember ? '<label class="check ask-remember"><input type="checkbox"> 在本机记住（下次打开免填）</label>' : ''}
      <div class="modal-foot">
        <button type="button" class="btn ghost" data-ask="cancel">取消</button>
        <button type="button" class="btn primary" data-ask="ok">${esc(confirmText)}</button>
      </div>
    </div>`;
    document.body.appendChild(wrap);
    const input = wrap.querySelector('.ask-input');
    const rememberBox = wrap.querySelector('.ask-remember input');
    let settled = false;
    const finish = (ok) => {
      if (settled) return;
      settled = true;
      document.removeEventListener('keydown', onKey, true);
      wrap.remove();
      resolve(ok ? {
        value: input ? input.value.trim() : '',
        remember: !!(rememberBox && rememberBox.checked),
      } : null);
    };
    const onKey = (e) => {
      if (e.key === 'Escape') {
        e.preventDefault(); e.stopPropagation(); finish(false);
      } else if (e.key === 'Enter' && input && e.target === input) {
        e.preventDefault(); e.stopPropagation(); finish(true);
      }
    };
    // Capture phase: stop the page-wide Escape handler from closing an open editor.
    document.addEventListener('keydown', onKey, true);
    wrap.querySelector('[data-ask="cancel"]').onclick = () => finish(false);
    wrap.querySelector('[data-ask="ok"]').onclick = () => finish(true);
    if (input) { input.focus(); input.select(); }
    else wrap.querySelector('[data-ask="ok"]').focus();
  });
}

async function askConfirm(title, message) {
  return (await askText({ title, message, withInput: false, confirmText: '确认' })) !== null;
}

// 高危且不可重建的操作（删除渠道/链、恢复备份、导入迁移包）要求输入名称或
// 口令才能确认：确认按钮在输入与 expected 完全一致前保持禁用，
// 误点「确认」的代价从一次手滑升级为一次有意识的输入。
function askConfirmTyped({ title, message, expected, confirmText = '确认' }) {
  return new Promise((resolve) => {
    const wrap = document.createElement('div');
    wrap.className = 'modal-backdrop ask-backdrop';
    wrap.innerHTML = `<div class="modal ask-modal" role="dialog" aria-modal="true">
      <div class="modal-head"><h2>${esc(title)}</h2></div>
      <p class="hint ask-message">${esc(message)}</p>
      <p class="hint">请输入 <strong>${esc(expected)}</strong> 以确认：</p>
      <input class="ask-input" type="text" autocomplete="off" spellcheck="false" placeholder="${esc(expected)}">
      <div class="modal-foot">
        <button type="button" class="btn ghost" data-ask="cancel">取消</button>
        <button type="button" class="btn primary" data-ask="ok" disabled>${esc(confirmText)}</button>
      </div>
    </div>`;
    document.body.appendChild(wrap);
    const input = wrap.querySelector('.ask-input');
    const okBtn = wrap.querySelector('[data-ask="ok"]');
    let settled = false;
    const finish = (ok) => {
      if (settled) return;
      settled = true;
      document.removeEventListener('keydown', onKey, true);
      wrap.remove();
      resolve(ok);
    };
    const onKey = (e) => {
      if (e.key === 'Escape') {
        e.preventDefault(); e.stopPropagation(); finish(false);
      } else if (e.key === 'Enter' && e.target === input) {
        e.preventDefault(); e.stopPropagation();
        if (!okBtn.disabled) finish(true);
      }
    };
    // Capture phase: stop the page-wide Escape handler from closing an open editor.
    document.addEventListener('keydown', onKey, true);
    wrap.querySelector('[data-ask="cancel"]').onclick = () => finish(false);
    okBtn.onclick = () => finish(true);
    input.addEventListener('input', () => {
      okBtn.disabled = input.value.trim() !== expected;
    });
    input.focus();
  });
}

// Concurrent 401s during boot must share one dialog instead of stacking overlays.
const authPrompts = { api: null, gateway: null };

function promptForAuth(isApi) {
  const kind = isApi ? 'api' : 'gateway';
  if (!authPrompts[kind]) {
    authPrompts[kind] = askText({
      title: isApi ? '需要管理密钥' : '需要 API Key',
      message: isApi
        ? '管理接口返回 401。请填入 listen.admin_key（管理密码）。'
        : '网关接口返回 401。填写 listen.api_key（API Key），也可在「API Keys」页复制或生成。',
      password: true,
      remember: true,
    }).finally(() => { authPrompts[kind] = null; });
  }
  return authPrompts[kind];
}

async function api(path, opts = {}) {
  const headers = {};
  if (state.key) headers.Authorization = 'Bearer ' + state.key;
  if (path.startsWith('/api/') && state.adminKey) headers['X-Admin-Key'] = state.adminKey;
  let body;
  if (opts.body !== undefined) {
    headers['Content-Type'] = 'application/json';
    body = JSON.stringify(opts.body);
  }
  const res = await fetch(path, { method: opts.method || 'GET', headers, body });
  if (res.status === 401 && !opts.retried) {
    const isApi = path.startsWith('/api/');
    const answer = await promptForAuth(isApi);
    if (answer && answer.value) {
      if (isApi) {
        state.adminKey = answer.value;
        storeKey('admin', state.adminKey, answer.remember);
      } else {
        state.key = answer.value;
        storeKey('gateway', state.key, answer.remember);
      }
      return api(path, { ...opts, retried: true });
    }
    const authErr = new Error(isApi
      ? '未授权：请从左侧菜单打开「管理密钥」页填入 admin_key 后重试'
      : '未授权：请从左侧菜单打开「API Keys」页填入 api_key 后重试');
    authErr.status = 401;
    throw authErr;
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error((data.error && data.error.message) || ('HTTP ' + res.status));
    err.status = res.status;
    throw err;
  }
  return data;
}

function toast(message, kind = 'ok') {
  const el = document.createElement('div');
  el.className = 'toast ' + kind;
  el.textContent = message;
  $('toasts').appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

const DRAFT_SUBS = 'facet_draft_subs';
const saveTimers = { config: null, subs: null };

// CSV export shared by the usage-report and member-usage tables. A UTF-8
// BOM makes Excel open the file as UTF-8, so Chinese headers stay readable.
function csvField(value) {
  const s = String(value ?? '');
  return /[",\r\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
}

function downloadCsv(filename, header, rows) {
  const csv = '\ufeff' + [header, ...rows]
    .map((row) => row.map(csvField).join(',')).join('\r\n');
  const blob = new Blob([csv], { type: 'text/csv;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url; a.download = filename; a.click();
  URL.revokeObjectURL(url);
}

function todayStamp() {
  return new Date().toISOString().slice(0, 10).replace(/-/g, '');
}

function dropDraft(key) {
  try { localStorage.removeItem(key); } catch (_) { /* ignore */ }
}
function readDraft(key) {
  try { return JSON.parse(localStorage.getItem(key) || 'null'); } catch (_) { return null; }
}

// Shared by every copy button on the page. navigator.clipboard only exists
// in secure contexts (https / localhost); plain-http LAN access (the
// non-loopback scenario the console itself warns about) falls back to a
// hidden textarea + execCommand so copying still works.
function copyText(value) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(value).then(
      () => toast('已复制到剪贴板'),
      () => copyViaExecCommand(value),
    );
  } else {
    copyViaExecCommand(value);
  }
}

// Fallback for non-secure contexts: select into a hidden textarea, then
// remove it so no DOM garbage is left behind.
function copyViaExecCommand(value) {
  const ta = document.createElement('textarea');
  ta.value = value;
  document.body.appendChild(ta);
  ta.select();
  try { document.execCommand('copy'); toast('已复制到剪贴板'); }
  catch (_) { toast('复制失败，请手动选中复制', 'warn'); }
  ta.remove();
}

// The channel config persists on its own after every edit; there is no
// separate "save and apply" step. Debounced so typing in the model-policy
// box does not POST per keystroke. (Subscription edits commit immediately
// on confirm; they do not go through this scheduler.)
function scheduleSave(kind) {
  clearTimeout(saveTimers[kind]);
  saveTimers[kind] = setTimeout(() => {
    saveTimers[kind] = null;
    saveConfig();
  }, 600);
}

function markDirty() {
  scheduleSave('config');
}

function normalizeConfig() {
  const c = state.config;
  c.channels = c.channels || [];
  c.routes = c.routes || [];
  c.listen = c.listen || {};
  c.defaults = c.defaults || {};
  c.models = c.models || {};
  c.models.branded = c.models.branded || {};
  // 与后端 ModelPolicy 默认值保持一致：缺省 false = 未映射的显式模型名
  // 直接拒绝，绝不悄悄换成别的模型。只有用户显式开启才做内部调度。
  if (c.models.fallback_unknown === undefined) c.models.fallback_unknown = false;
  c.models.fallback_route = c.models.fallback_route || 'default';
  const it = c.models.intent || {};
  c.models.intent = {
    mode: ['off', 'shadow', 'on'].includes(it.mode) ? it.mode : 'off',
    classifier: it.classifier || '',
    timeout: it.timeout === undefined ? 4 : it.timeout,
    min_confidence: it.min_confidence === undefined ? 0.6 : it.min_confidence,
    cache_minutes: it.cache_minutes === undefined ? 10 : it.cache_minutes,
    session_hours: it.session_hours === undefined ? 24 : it.session_hours,
    short_chars: it.short_chars === undefined ? 120 : it.short_chars,
    daily_global_budget: it.daily_global_budget || 0,
    daily_member_budget: it.daily_member_budget || 0,
    prompt: it.prompt || '',
    rules: Array.isArray(it.rules) ? it.rules : [],
  };
}

async function loadConfig() {
  state.config = await api('/api/config');
  normalizeConfig();
  renderAll();
}

// Pay-as-you-go vendors (OpenRouter, DeepSeek) report account usage to the
// same key the channel already uses. Loaded on demand by the channel page;
// the backend caches snapshots with a TTL, so re-entering the page is cheap.
async function loadChannelUsage() {
  const res = await api('/api/channels/usage');
  state.channelUsage = (res && res.usage) || {};
  renderChannels();
}

// 首次进入页面时表格是空的：先放一行"加载中"，避免接口慢或失败时被
// "还没有数据"的空态误导。已有内容的表格（切筛选、后台轮询）不重绘，
// 防止每次刷新都闪一下。
function markLoading(elId, colspan) {
  const el = $(elId);
  if (!el || el.children.length) return;
  if (el.tagName === 'TBODY') {
    el.innerHTML = `<tr><td colspan="${colspan}" class="sub-note loading-note">加载中…</td></tr>`;
  } else {
    el.innerHTML = '<p class="sub-note loading-note">加载中…</p>';
  }
}

// 加载失败的三态：错误写进对应的表格行/容器里，不再只 toast 一闪而过把
// 表格留在"加载中"。retryFn 是重新加载的函数，错误行末尾附「重试」按钮；
// 表格列数从 thead 自动推导，无需逐表维护 colspan。
function markLoadError(elId, err, retryFn) {
  const el = $(elId);
  if (!el) return;
  const isRow = el.tagName === 'TBODY';
  const cols = isRow && el.closest('table')
    ? el.closest('table').querySelectorAll('thead th').length : 0;
  const msg = esc((err && err.message) || String(err || '未知错误'));
  const retryBtn = retryFn
    ? '<button type="button" class="btn small ghost" data-retry-load>重试</button>' : '';
  const render = (loading) => {
    const body = loading
      ? '加载中…'
      : `加载失败：${msg}${retryBtn}`;
    el.innerHTML = isRow
      ? `<tr><td colspan="${cols || 1}" class="sub-note ${loading ? 'loading-note' : 'load-error'}">${body}</td></tr>`
      : `<p class="sub-note ${loading ? 'loading-note' : 'load-error'}">${body}</p>`;
  };
  render(false);
  if (!retryFn) return;
  const btn = el.querySelector('[data-retry-load]');
  if (btn) btn.onclick = () => {
    btn.disabled = true;
    render(true);
    retryFn().catch((e2) => markLoadError(elId, e2, retryFn));
  };
}

// 关键表格的列排序：cmpBy 生成比较器（null 值无论升降序都排最后，避免
// "暂无跑分" 的模型插到分数序列中间）；makeSortable 给带 data-sort-key 的
// 表头绑点击（首次点降序、再点切升序、点其他列回降序）；markSorted 渲染后
// 同步 aria-sort（行重建不影响静态表头），读屏器与箭头样式都靠它。
function cmpBy(sort, value) {
  return (a, b) => {
    const va = value(a); const vb = value(b);
    if (va == null) return 1;
    if (vb == null) return -1;
    const d = va < vb ? -1 : va > vb ? 1 : 0;
    return sort.dir === 'asc' ? d : -d;
  };
}

// 筛选输入防抖：渠道/用量/对比等大列表每次按键全量重渲染，连续输入会
// 卡；停顿 150ms 才渲染一次。「清除筛选」与 Escape 也走同一 input 事件。
function debounce(fn, ms = 150) {
  let timer = null;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
}

// 页面选择状态记忆：月份/范围/日志筛选存 sessionStorage（标签页关闭即
// 清），刷新后恢复，不必每次重选。键名以 facet_ 前缀避免与其他应用冲突。
function rememberSelection(key, value) {
  try {
    if (value === '' || value === null || value === undefined) sessionStorage.removeItem(key);
    else sessionStorage.setItem(key, JSON.stringify(value));
  } catch (_) { /* private mode */ }
}
function recallSelection(key, fallback) {
  try {
    const v = JSON.parse(sessionStorage.getItem(key));
    return (v === null || v === undefined) ? fallback : v;
  } catch (_) { return fallback; }
}

function makeSortable(thCells, getSort, onSort) {
  thCells.forEach((th) => {
    const key = th.dataset.sortKey;
    if (!key) return;
    th.classList.add('sortable');
    // 键盘可达：aria-sort 之外，th 本身要能被 Tab 聚焦、用 Enter/Space 排序，
    // 否则读屏/键盘用户点不到任何列头。
    th.tabIndex = 0;
    th.setAttribute('title', '点击或回车排序');
    const trigger = () => {
      const cur = getSort();
      const dir = (cur && cur.key === key && cur.dir === 'desc') ? 'asc' : 'desc';
      onSort(key, dir);
    };
    th.addEventListener('click', trigger);
    th.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault(); trigger();
      }
    });
  });
}

function markSorted(table, sort) {
  if (!table) return;
  table.querySelectorAll('thead th[data-sort-key]').forEach((th) => {
    if (sort && th.dataset.sortKey === sort.key) {
      th.setAttribute('aria-sort', sort.dir === 'desc' ? 'descending' : 'ascending');
    } else {
      th.removeAttribute('aria-sort');
    }
  });
}

// ---- 连接状态诚实化 ----
// 徽章必须说实话：5s 轮询失败不能继续挂着「已连接」。连续 2 次失败才
// 切换到「已断开」（单次网络抖动不惊扰），恢复后 toast 告知并撤掉横幅。
let connFails = 0;
let connDown = false;
const CONN_FAIL_THRESHOLD = 2;

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function markConn(ok) {
  if (ok) {
    const recovered = connDown;
    connFails = 0;
    connDown = false;
    const badge = $('conn-badge');
    badge.textContent = '已连接';
    badge.className = 'badge ok';
    if (recovered) {
      toast('已重新连接', 'ok');
      $('conn-banner').hidden = true;
    }
    return;
  }
  connFails += 1;
  if (connDown || connFails < CONN_FAIL_THRESHOLD) return;
  connDown = true;
  const badge = $('conn-badge');
  badge.textContent = '已断开 · 自动重试中';
  badge.className = 'badge bad';
  $('conn-banner').hidden = false;
}

// ---- 轮询重绘不打扰 ----
// 用户正开着弹窗、选择表格文本或在面板输入框里操作时，5s 轮询的整表
// innerHTML 重建会毁掉选区和焦点。守卫命中就跳过本轮渲染（数据已进
// state，下一轮不忙时自动补上）；手动刷新与筛选变化不走守卫。
function pollRenderBlocked(root) {
  if (document.querySelector('.modal-backdrop')) return true;
  const sel = window.getSelection();
  if (sel && sel.rangeCount && !sel.isCollapsed && root.contains(sel.anchorNode)) return true;
  const act = document.activeElement;
  return !!(act && act !== document.body && root.contains(act));
}

async function loadState() {
  state.snapshot = await api('/api/state');
  renderSummary();
  renderStatus();
  renderChannels();
  renderExactModels();
  renderBrandList();
  renderScores();
  markConn(true);
  $('footer-config').textContent = state.snapshot.config_path
    ? '配置文件：' + state.snapshot.config_path : '';
  renderBanner();
}

function rateText(rate) {
  if (!rate) return '未设置';
  const parts = ['rpm', 'rpd', 'tpm', 'tpd'].filter((k) => rate[k]).map((k) => k + '=' + rate[k]);
  return parts.length ? parts.join(' · ') : '未设置';
}

function keyText(key) {
  if (!key) return '未设置';
  if (String(key).startsWith('env:')) return esc(key);
  return '已保存（不显示）';
}

// Short key thumbnail for compact UIs (dashboard): enough prefix/suffix to
// recognise the key, never the whole value — copy hands over the full one.
function maskKey(key) {
  const s = String(key || '');
  if (!s) return '';
  return s.length <= 14 ? s.slice(0, 2) + '…' + s.slice(-2)
    : s.slice(0, 8) + '…' + s.slice(-4);
}

// Fixed-length mask for displayed keys: hides the length along with the
// value. Revealing is always an explicit click, never a default.
function maskedText() { return '••••••••••••'; }

// Secret input: masked (type=password) by default; the adjacent button is
// the only way to reveal it. `attrs` carries the id/name/data-* the form
// reads, so callers keep their existing selectors.
function secretInputHTML(attrs, value, placeholder) {
  return `<div class="secret-wrap">
    <input ${attrs} type="password" value="${esc(value || '')}" placeholder="${esc(placeholder || '')}" autocomplete="off" spellcheck="false">
    <button type="button" class="btn small ghost secret-toggle" aria-label="显示或隐藏密钥">显示</button>
  </div>`;
}

function serializeModels(models) {
  return Object.entries(models || {}).map(([k, v]) => k + '=' + v).join('\n');
}

function parseModels(text) {
  const out = {};
  text.split('\n').forEach((line) => {
    const s = line.trim();
    if (!s) return;
    const i = s.indexOf('=');
    if (i > 0) out[s.slice(0, i).trim()] = s.slice(i + 1).trim();
    else out[s] = s;
  });
  return out;
}

function tierBadge(tier) {
  if (tier === 'free') return '<span class="tag free">免费</span>';
  if (tier === 'paid') return '<span class="tag paid">收费</span>';
  return '';
}

// Tier resolution for a model on a channel: a manual per-model marking wins
// ("tiers" map), then the channel default (explicit field or inferred from
// subscriptions in the snapshot); falls back to the raw config before loading.
function tierFor(name, fallback, model) {
  const snap = (state.snapshot?.channels || []).find((x) => x.name === name);
  if (model) {
    if (snap?.tiers?.[model]) return snap.tiers[model];
    const cfg = (state.config?.channels || []).find((x) => x.name === name);
    if (cfg?.tiers?.[model]) return cfg.tiers[model];
  }
  return snap ? snap.tier : (fallback || '');
}

// Channel badge summarising its per-model markings: mixed when the manual
// markings disagree, otherwise the marked tier, otherwise the channel default.
function channelTierBadge(name, fallback) {
  const cfg = (state.config?.channels || []).find((x) => x.name === name);
  const snap = (state.snapshot?.channels || []).find((x) => x.name === name);
  const marks = Object.values(cfg?.tiers || {}).length
    ? Object.values(cfg.tiers) : Object.values(snap?.tiers || {});
  if (marks.length) {
    const free = marks.includes('free');
    const paid = marks.includes('paid');
    if (free && paid) return '<span class="tag mixed">混合</span>';
    return tierBadge(free ? 'free' : 'paid');
  }
  return tierBadge(tierFor(name, fallback));
}

function catalogSummary(name) {
  const snap = (state.snapshot?.channels || []).find((c) => c.name === name);
  const cat = snap && snap.catalog;
  if (!cat || !cat.fetched_at) return '未拉取';
  const when = new Date(cat.fetched_at * 1000).toLocaleString();
  const changes = cat.changes || {};
  const diff = (changes.added?.length || changes.removed?.length)
    ? `（较上次 新增 ${changes.added?.length || 0} / 移除 ${changes.removed?.length || 0}）` : '';
  return `${cat.count} 个模型 · 检查于 ${when}${diff}`;
}

// Billing-priority badge fed by the router's billing_ranks snapshot: the
// order an EXPLICIT model name drains candidates in — monthly plans
// (soonest expiry first, fuller plan first on a same-day tie), then free
// tiers, then pay-as-you-go. Internal aliases (facet-auto/facet-free) do
// not consult this order.
function billingBadge(c) {
  const b = (state.snapshot?.channels || []).find((x) => x.name === c.name)?.billing;
  if (!b) return '';
  const tip = '显式模型请求的计费优先级：包月（快到期优先）→ 免费档 → 按量';
  if (b.group === 0) {
    let extra = '';
    let quotaTip = '暂无可用余量数据';
    const hasRemaining = b.remaining !== null && b.remaining !== undefined
      && b.remaining !== '' && Number.isFinite(Number(b.remaining));
    if (hasRemaining) {
      const pct = Math.max(0, Math.min(100, Number(b.remaining) * 100));
      const labels = { monthly: '月', weekly: '周', daily: '日',
        session: '会话', five_hour: '5小时' };
      const windowLabel = labels[b.window] || '';
      extra = ` · ${windowLabel}剩 ${pct.toFixed(1)}%`;
      quotaTip = `${windowLabel || '当前'}窗口剩余 ${pct.toFixed(1)}%`
        + '；与「套餐订阅」使用同一余量窗口，不按到期日折算';
    }
    return `<span class="tag plan" title="${esc(tip + '；' + quotaTip)}；同日到期时剩余额度多者优先">包月${b.expiry ? '·' + esc(b.expiry) : ''}${extra}</span>`;
  }
  if (b.group === 1) return `<span class="tag plan" title="${tip}">包月·未登记到期</span>`;
  if (b.group === 2) return `<span class="tag free" title="${tip}">免费档</span>`;
  return `<span class="tag off" title="${tip}">按量</span>`;
}

// Per-(channel, model) stability score: served +1, non-quota failure -5.
// Quota exhaustion only cools and never scores, so this badge is stability.
function scoreBadge(score, channel, wire) {
  if (!score) return '';
  const cls = score > 0 ? 'score-pos' : 'score-neg';
  const reset = (channel && wire)
    ? `<button class="score-x" type="button" data-score-channel="${esc(channel)}" data-score-wire="${esc(wire)}" title="重置该渠道×模型的稳定性分" aria-label="重置分数">×</button>`
    : '';
  return `<span class="tag ${cls}" title="稳定性分：成功 +1，失败 -5">${score > 0 ? '+' : ''}${score}${reset}</span>`;
}

// The auto-model picker: `models.auto` is the concrete upstream model this
// channel serves whenever the router schedules internally (branded ids and
// unmatched names). Switching it here is the manual override the user asked
// for: a model that performs badly gets swapped without editing the mapping.
function autoModelOptions(c) {
  const models = c.models || {};
  const current = String(models.auto || '');
  const seen = new Set();
  const opts = [];
  Object.entries(models).forEach(([k, v]) => {
    if (!v || v === '*' || seen.has(v)) return;
    seen.add(v);
    const label = k === 'auto' ? `${v}（auto）` : (k === v ? v : `${v}（${k}）`);
    opts.push(`<option value="${esc(v)}" ${v === current ? 'selected' : ''}>${esc(label)}</option>`);
  });
  if (current && !seen.has(current)) {
    opts.unshift(`<option value="${esc(current)}" selected>${esc(current)}（当前）</option>`);
  }
  if (!opts.length) opts.push('<option value="">未配置模型</option>');
  return opts.join('');
}

function channelCard(c, i) {
  const entries = Object.entries(c.models || {});
  // Runtime status (cooling/blocked) lives in the state snapshot, not the config.
  const st = (state.snapshot?.channels || []).find((x) => x.name === c.name);
  const cooling = !!(st && st.cooling);
  // Vendor-reported usage for pay-as-you-go keys (OpenRouter spend, DeepSeek
  // balance); null until the channel page's usage fetch lands.
  const vuHtml = vendorUsageHtml(state.channelUsage?.[c.name]);
  const bit = ([k, v]) => {
    const badge = tierBadge(tierFor(c.name, c.tier, k));
    return `${esc(k)} → ${esc(v)}${badge}${scoreBadge(st?.scores?.[v], c.name, v)}`;
  };
  // Long mappings (aggregators can hold hundreds of models) collapse to the
  // first few plus an expander so the row cannot stretch the page.
  const SHOW = 8;
  const modelBits = entries.length > SHOW
    ? `${entries.slice(0, SHOW).map(bit).join(' · ')} <button type="button" class="btn small ghost" data-action="toggle-models" data-total="${entries.length}">… 共 ${entries.length} 个</button><span class="models-more" hidden>${entries.slice(SHOW).map(bit).join(' · ')}</span>`
    : entries.map(bit).join(' · ');
  const ptag = providerTag(c);
  // 停用的渠道整卡泛黄，与冷却卡同一警示色系——列表里扫一眼就知道谁不在服务。
  const disabled = c.enabled === false;
  return `<article class="card row-card${cooling ? ' cooling' : ''}${disabled ? ' ch-disabled' : ''}">
    <div class="row-head">
      <h3 class="ch-name ${c.enabled === false ? 'off' : esc(c.tier === 'free' ? 'free' : c.tier === 'paid' ? 'paid' : '')}">${esc(c.name)}</h3>
      <span class="pill ${esc(c.protocol)}">${esc(c.protocol)}</span>
      ${channelTierBadge(c.name, c.tier)}${billingBadge(c)}${ptag ? `<small class="provider-tag">${esc(ptag)}</small>` : ''}
      <span class="switch ${c.enabled === false ? 'off' : ''}">${c.enabled === false ? '已停用' : '启用'}</span>
      ${cooling ? `<span class="tag cooling">冷却中 · 剩 ${Math.max(1, Math.ceil((st.cooling_seconds || 0) / 60))} 分钟</span>`
        : (c.enabled !== false && st && st.configured === false ? '<span class="tag warn" title="该渠道还没有可用的密钥/凭据，被调度到时会失败；在「编辑」里填好 Key 后此标记消失">未配置</span>' : '')}
      ${(Object.entries(st?.model_cooldowns || {}).filter(([, s]) => s > 0).map(([w, s]) =>
        `<span class="tag cooling" title="该模型处于 not-found/按模型额度冷却中，auto/facet 请求会跳过它；点「解除冷却」可立即恢复">模型冷却 ${esc(w)} · 剩 ${fmtDur(s)}</span>`).join(''))}
      <span class="row-actions">
        <button class="btn small" data-action="edit" data-index="${i}">编辑</button>
        <button class="btn small ghost" data-action="duplicate" data-name="${esc(c.name)}">复制</button>
        <button class="btn small ghost" data-action="catalog" data-index="${i}" data-name="${esc(c.name)}">拉取模型</button>
        <button class="btn small ghost" data-action="test" data-index="${i}">测试</button>
        <button class="btn small ghost" data-action="toggle" data-index="${i}">${c.enabled === false ? '启用' : '停用'}</button>
        <button class="btn small ghost" data-action="reset" data-name="${esc(c.name)}">解除冷却</button>
        <button class="btn small danger" data-action="delete" data-index="${i}">删除</button>
      </span>
    </div>
    <dl>
      <div><dt>端点</dt><dd>${esc(c.base_url)}</dd></div>
      <div><dt>优先级</dt><dd>${esc(c.priority ?? 100)}</dd></div>
      <div><dt>额度冷却</dt><dd>${esc(c.cooldown_minutes ?? 300)} 分钟</dd></div>
      <div><dt>额度计量</dt><dd>${c.per_model_quota ? '按模型（只冻结该模型）' : '按渠道'}</dd></div>
      ${c.free_quota?.amount != null ? `<div><dt>代金券面额</dt><dd>${c.free_quota.currency === 'USD' ? '$' : '¥'}${Number(c.free_quota.amount).toFixed(2)}${c.free_quota.expires ? ' · 至 ' + esc(String(c.free_quota.expires).slice(0, 10)) : ''}</dd></div>` : ''}
      <div><dt>本地限流</dt><dd>${esc(rateText(c.rate))}</dd></div>
      <div><dt>密钥</dt><dd>${keyText(c.api_key)}</dd></div>
      <div><dt>账号 / 业务线</dt><dd>${c.account ? esc(accountLabel(c.account)) : '—'}${c.business_line ? ' · ' + esc(c.business_line) : ''}</dd></div>
      ${vuHtml ? `<div><dt>厂家用量</dt><dd class="wrap">${vuHtml}</dd></div>` : ''}
      <div><dt>模型目录</dt><dd class="wrap">${esc(catalogSummary(c.name))}</dd></div>
    </dl>
    <dl class="models-line"><div><dt>默认模型</dt><dd>
      <select class="auto-model" data-auto-model data-index="${i}" aria-label="切换该渠道的默认（auto）模型">
        ${autoModelOptions(c)}
      </select>
      <small class="hint">切换后自动保存，约 1 秒内生效，auto / facet 请求都走这里</small>
    </dd></div></dl>
    <dl class="models-line"><div><dt>模型映射</dt><dd class="wrap">${modelBits || '未配置'}</dd></div></dl>
  </article>`;
}

function channelHaystack(c) {
  return [c.name, c.protocol, c.base_url, c.tier || '', providerTag(c),
    ...Object.entries(c.models || {}).flat()].join(' ').toLowerCase();
}

// 配置体检只报告真正需要处理的密钥问题。同一模型由多个渠道声明是
// 多供应商冗余：按链序首选、失败自动切换，属于可用性优势，不应逐模型
// 当成配置错误刷屏。热备摘要单独渲染为中性提示。
function renderConfigHealth() {
  const el = $('config-health');
  if (!el || !state.config) return;
  const issues = [];
  const snap = {};
  for (const c of (state.snapshot && state.snapshot.channels) || []) snap[c.name] = c;
  for (const c of state.config.channels || []) {
    const s = snap[c.name];
    if (String(c.api_key || '').startsWith('env:') && s && s.configured === false) {
      issues.push(`渠道 ${c.name}：密钥是 ${c.api_key} 引用，但网关进程没有读到该变量`
        + `——请求会不带密钥发出；请设置该环境变量（需重启网关）或改填明文密钥`);
    }
    if (s && s.placeholder_key) {
      issues.push(`渠道 ${c.name}：密钥是占位符 ***（常见于把导出的脱敏配置直接当配置文件用），`
        + `会原样发给上游并被拒绝；请改填明文密钥或 env:VAR 引用`);
    }
  }
  // 「知道了」关闭后 sessionStorage 记住当时的问题数；同类数量不再打扰，
  // 但新问题（数量增加）会重新弹出——清除 ≠ 永久静音。
  let dismissed = 0;
  try { dismissed = parseInt(sessionStorage.getItem('health_dismissed') || '0', 10) || 0; } catch (_) { /* private mode */ }
  el.hidden = !issues.length || issues.length <= dismissed;
  if (el.hidden) return;
  el.innerHTML = `<span class="banner-title">配置体检发现 ${issues.length} 个问题</span>`
    + `<span class="banner-items">${issues.map((t) => `<span class="banner-item">${esc(t)}</span>`).join('')}</span>`
    + `<button type="button" class="btn small ghost banner-close" data-dismiss-health title="本次会话不再显示；出现新问题时会再次提醒">知道了</button>`;
}

function renderRedundancyHealth() {
  const el = $('redundancy-health');
  if (!el || !state.config) return;
  const byName = {};
  for (const c of state.config.channels || []) byName[c.name] = c;
  let models = 0;
  let entries = 0;
  for (const r of state.config.routes || []) {
    const owners = {};
    for (const n of r.channels || []) {
      const c = byName[n];
      if (!c || c.enabled === false) continue;
      for (const m of Object.keys(c.models || {})) {
        if (m === 'auto' || m === '*') continue;
        (owners[m] = owners[m] || []).push(n);
      }
    }
    for (const names of Object.values(owners)) {
      if (names.length >= 2) {
        models += 1;
        entries += names.length;
      }
    }
  }
  let dismissed = false;
  try { dismissed = sessionStorage.getItem('redundancy_dismissed') === '1'; } catch (_) { /* private mode */ }
  el.hidden = !models || dismissed;
  if (el.hidden) return;
  el.innerHTML = `<span class="banner-title">多渠道热备已启用</span>`
    + `<span class="banner-items">有 ${models} 个「链 × 模型」组合具备多渠道热备（共 ${entries} 个渠道声明）。`
    + `网关按链顺序选择首选渠道，失败或冷却时自动由后续渠道接管；同优先级渠道还会轮转。`
    + `这是冗余优势，不是配置冲突。</span>`
    + `<button type="button" class="btn small ghost banner-close" data-dismiss-redundancy title="本次会话不再显示">知道了</button>`;
}

function renderChannels() {
  renderConfigHealth();
  renderRedundancyHealth();
  const list = $('channel-list');
  const kw = (state.channelFilter || '').trim().toLowerCase();
  const status = state.channelStatusFilter || '';
  // 状态分档与行内标记同口径：可用 = 启用且密钥就绪（冷却中仍算可用，
  // 冷却只是暂缓）；未配置 = 启用但缺密钥；停用 = 手动关掉。快照未就绪时
  // configured 未知，宁可归入可用也不误伤。
  const byStatus = ([c]) => {
    if (!status) return true;
    const st = (state.snapshot?.channels || []).find((x) => x.name === c.name);
    if (status === 'off') return c.enabled === false;
    if (c.enabled === false) return false;
    if (status === 'unconfigured') return !!st && st.configured === false;
    return !st || st.configured !== false; // ok
  };
  // Enabled channels first, then the config order (priority; the backend
  // sort stays untouched because it also drives $free expansion and retry
  // order). Array.prototype.sort is stable, so ties keep their order.
  const shown = state.config.channels
    .map((c, i) => [c, i])
    .filter(([c]) => !kw || channelHaystack(c).includes(kw))
    .filter(byStatus)
    .sort((a, b) => (a[0].enabled === false ? 1 : 0) - (b[0].enabled === false ? 1 : 0));
  list.innerHTML = shown.length
    ? shown.map(([c, i]) => channelCard(c, i)).join('')
    : `<div class="card"><p class="hint">${(kw || status)
        ? `没有匹配条件的渠道 <button type="button" class="btn small ghost" data-clear-filter="channel-filter">清除筛选</button>`
        : '还没有渠道，点击「新增渠道」开始。'}</p></div>`;
}

function routeCard(r, ri) {
  const nodes = r.channels || [];
  // 检测链内重复渠道（下拉已防新增，但历史遗留/导入的脏数据仍可能存在）。
  const dupCounts = {};
  nodes.forEach((n) => { dupCounts[n] = (dupCounts[n] || 0) + 1; });
  const dupes = Object.entries(dupCounts).filter(([, c]) => c > 1);
  const options = state.config.channels.filter((c) => c.protocol === r.protocol && !nodes.includes(c.name));
  // "$free" expands server-side to every enabled free channel speaking this
  // protocol (and follows the channel table as it changes). Offer it in the
  // picker whenever such channels exist and the chain has no macro yet.
  const hasFree = state.config.channels.some((c) => c.protocol === r.protocol
    && c.tier === 'free' && c.enabled !== false);
  const macroOpt = (hasFree && !nodes.includes('$free'))
    ? '<option value="$free">$free · 所有免费渠道（自动跟随）</option>' : '';
  // 排序模式三态：'' 继承全局 defaults.lb_strategy，'order'/'weighted' 强制覆盖。
  const lbCur = r.lb || '';
  const eff = effectiveLb(r);
  return `<article class="card route-card">
    <div class="card-top">
      <div><span class="pill ${esc(r.protocol)}">${esc(r.protocol)}</span><h3>${esc(r.name)}</h3></div>
      <div class="route-head-actions">
        <button class="btn small" data-action="set-strategy" data-index="${ri}">策略</button>
        <button class="btn small danger" data-action="delete-route" data-index="${ri}">删除链</button>
      </div>
    </div>
    ${dupes.length ? `<div class="route-warn"><span>链内有重复渠道：${dupes.map(([n, c]) => `${esc(n)} ×${c}`).join('，')}</span><button class="btn small" data-action="dedupe-route" data-index="${ri}">去重（保留首次出现）</button></div>` : ''}
    <ol class="chain">
      ${nodes.length ? nodes.map((n, ci) => `<li>
        <span class="order">${ci + 1}</span><span>${n === '$free' ? '<span class="tag mixed">$free</span> 所有免费渠道' : esc(n)}</span>
        <span class="chain-actions">
          <button class="icon" data-action="move-up" data-index="${ri}" data-pos="${ci}" ${ci === 0 ? 'disabled' : ''}>上移</button>
          <button class="icon" data-action="move-down" data-index="${ri}" data-pos="${ci}" ${ci === nodes.length - 1 ? 'disabled' : ''}>下移</button>
          <button class="icon" data-action="remove-node" data-index="${ri}" data-pos="${ci}">移除</button>
        </span></li>`).join('') : '<li class="empty">链内暂无渠道</li>'}
    </ol>
    <div class="add-node">
      <select id="add-select-${ri}" aria-label="选择渠道">
        ${macroOpt}
        ${options.length ? options.map((c) => `<option value="${esc(c.name)}">${esc(c.name)}</option>`).join('') : (macroOpt ? '' : '<option value="">无同协议可用渠道</option>')}
      </select>
      <button class="btn small" data-action="add-node" data-index="${ri}">添加渠道</button>
    </div>
    <p class="hint chain-preview">实际请求顺序：${esc(strategyPreviewText(r, nodes))}${eff === 'weighted' ? '（候选按效果优先重排）' : ''}</p>
    <div class="lb-row">
      <span class="lb-label">排序模式</span>
      <button class="btn small ${lbCur === '' ? 'primary' : 'ghost'}" data-action="set-lb" data-index="${ri}" data-lb="">继承全局${lbCur === '' ? `（实际：${eff === 'weighted' ? '按效果优先' : '按链顺序'}）` : ''}</button>
      <button class="btn small ${lbCur === 'order' ? 'primary' : 'ghost'}" data-action="set-lb" data-index="${ri}" data-lb="order">按链顺序</button>
      <button class="btn small ${lbCur === 'weighted' ? 'primary' : 'ghost'}" data-action="set-lb" data-index="${ri}" data-lb="weighted">按效果优先</button>
    </div>
  </article>`;
}

function renderRoutes() {
  $('route-list').innerHTML = state.config.routes.length
    ? state.config.routes.map(routeCard).join('')
    : '<div class="card"><p class="hint">还没有路由链。</p></div>';
  renderRouteGlobal();
}

// ---- 单链策略 ----------------------------------------------------------
// 每条路由链独立设置策略：只用免费 / 免费优先+付费兜底 / 固定渠道 / 保持
// 自定义。策略本质是一键重排「这一条链」的 channels——不碰其它链，也不
// 批量改写。全局只有付费预算上限一处（对所有链生效），放在顶部全局设置。
const BILLING_LABELS = { free: '免费', plan: '套餐', payg: '按量' };

function enabledChannelsOf(protocol, tier) {
  return (state.config.channels || []).filter((c) => c.protocol === protocol
    && c.enabled !== false && (tier === 'paid' ? c.tier !== 'free' : c.tier === 'free'));
}

// 把链的 channels 解析成人话（卡片预览 + 策略弹窗预览共用）。
function strategyPreviewText(route, channels) {
  const list = channels || route.channels || [];
  const parts = list.map((name) => {
    if (name === '$free') {
      const free = enabledChannelsOf(route.protocol, 'free');
      return free.length
        ? `免费（${free.length} 家：${free.slice(0, 3).map((c) => c.name).join('、')}${free.length > 3 ? ' 等' : ''}）`
        : '免费宏（当前没有可用免费渠道！）';
    }
    const c = (state.config.channels || []).find((x) => x.name === name);
    if (!c) return `${name}（缺失）`;
    return c.tier === 'free' ? `${name}（免费）` : `${name}（可能产生费用）`;
  });
  return parts.join(' → ') || '（空链）';
}

// 某策略下这条链会变成什么 channels；返回 null 表示该策略无法套用。
function computeStrategyChannels(route, kind) {
  const free = enabledChannelsOf(route.protocol, 'free');
  const paid = enabledChannelsOf(route.protocol, 'paid');
  if (kind === 'free-only') {
    return free.length ? ['$free'] : null;
  }
  if (kind === 'free-first') {
    if (free.length) return ['$free', ...paid.map((c) => c.name)];
    return paid.length ? paid.map((c) => c.name) : null;
  }
  if (kind === 'fixed') {
    let changed = false;
    const out = [];
    (route.channels || []).forEach((name) => {
      if (name === '$free') { changed = true; out.push(...free.map((c) => c.name)); }
      else out.push(name);
    });
    return changed ? out : null;
  }
  return null; // custom: 保持当前列表不变
}

// 打开单链策略弹窗：选策略 → 实时预览 → 确认后只改这一条链。
function openStrategyModal(ri) {
  const route = state.config.routes[ri];
  if (!route) return;
  const paid = enabledChannelsOf(route.protocol, 'paid');
  const opts = [
    ['custom', '保持自定义', '不自动管理，渠道列表完全按你手动排的顺序'],
    ['free-only', '只用免费', '只走免费渠道（$free 宏自动跟随），免费全挂则请求失败，不产生费用'],
    ['free-first', '免费优先 + 付费兜底', '免费不可用时才交给付费渠道，可能产生真实费用'],
    ['fixed', '固定渠道', '把链里的 $free 展开成当前免费渠道名单，之后新增免费渠道不再自动加入'],
  ];
  // 默认选中：当前链恰好匹配哪种就高亮哪种，否则 custom（保守，不掩盖手动编辑）。
  const cur = route.channels || [];
  const freeCh = enabledChannelsOf(route.protocol, 'free');
  let selected = 'custom';
  if (cur.length === 1 && cur[0] === '$free' && freeCh.length) selected = 'free-only';
  else if (cur[0] === '$free'
    && cur.slice(1).length === paid.length
    && cur.slice(1).every((n) => paid.some((c) => c.name === n))) selected = 'free-first';
  const previewFor = (kind) => {
    if (kind === 'custom') return strategyPreviewText(route, cur);
    const next = computeStrategyChannels(route, kind);
    return next ? strategyPreviewText(route, next) : '（该策略无法套用：没有匹配的可用渠道）';
  };
  const html = `<form id="strategy-form">
    <div class="strategy-options">
      ${opts.map(([k, label, desc]) => `
        <label class="strategy-opt">
          <input type="radio" name="skind" value="${k}" ${k === selected ? 'checked' : ''}>
          <span class="strategy-label">${esc(label)}</span>
          <span class="strategy-desc">${esc(desc)}</span>
        </label>`).join('')}
    </div>
    <div class="field"><label>应用后实际请求顺序</label>
      <p class="hint strategy-preview" id="strategy-preview">${esc(previewFor(selected))}</p></div>
    <div class="modal-foot">
      <button type="button" class="btn ghost" id="strategy-cancel">取消</button>
      <button type="submit" class="btn primary">应用到此链</button>
    </div>
  </form>`;
  openModal(`修改「${route.name}」链策略`, html);
  const form = $('strategy-form');
  const preview = $('strategy-preview');
  form.querySelectorAll('input[name="skind"]').forEach((radio) => {
    radio.addEventListener('change', () => { preview.textContent = previewFor(radio.value); });
  });
  $('strategy-cancel').onclick = () => closeModal();
  form.onsubmit = async (e) => {
    e.preventDefault();
    const kind = form.querySelector('input[name="skind"]:checked').value;
    if (kind === 'custom') { closeModal(); return; }
    const next = computeStrategyChannels(route, kind);
    if (!next) { toast('该策略无法套用：没有匹配的可用渠道', 'bad'); return; }
    if (kind === 'free-first') {
      const paidList = paid.map((c) => c.name);
      if (!(await askConfirm('启用付费兜底？',
        '免费渠道全部不可用时，请求会按顺序交给付费渠道（'
        + (paidList.join('、') || '当前无付费渠道') + '），可能产生真实费用。'))) return;
    }
    route.channels = next;
    closeModal(true);
    markDirty();
    renderRoutes();
    toast(`「${route.name}」链已切换为「${opts.find((o) => o[0] === kind)[1]}」`);
  };
}

function effectiveLb(route) {
  // '' 继承全局；老配置没有 lb_strategy 字段时兜底 order。
  const own = (route.lb || '').trim().toLowerCase();
  if (own === 'order' || own === 'weighted') return own;
  const glob = ((state.config.defaults && state.config.defaults.lb_strategy) || 'order').trim().toLowerCase();
  return glob === 'weighted' ? 'weighted' : 'order';
}

function renderRouteGlobal() {
  const budget = $('paid-budget');
  if (budget && document.activeElement !== budget) {
    budget.value = (state.config.defaults && state.config.defaults.paid_budget_tokens) || 0;
  }
  const lb = $('lb-strategy');
  if (lb && document.activeElement !== lb) {
    lb.value = effectiveLb({ lb: '' });
  }
  // effort 档位转发总开关（defaults.forward_reasoning_effort，默认关）。
  const fre = $('forward-re');
  if (fre && document.activeElement !== fre) {
    fre.value = (state.config.defaults && state.config.defaults.forward_reasoning_effort) ? 'on' : 'off';
  }
}

// 可用渠道 = 启用且配了真实 Key、不在冷却/停用——只有这样的渠道现在就
// 能接住请求。未配 Key 的模板渠道、冷却中的渠道都不算可用。
function usableChannels(list) {
  return (list || []).filter((c) => c.enabled && c.configured && !c.cooling && !c.blocked);
}

function renderSummary() {
  const s = state.snapshot;
  if (!s) return;
  // 运行状态页的 KPI 永远统计全量渠道：渠道筛选只影响渠道页列表，
  // 这里若跟着筛选会出现「渠道总数 2/8」与下方全量表格自相矛盾。
  const cooling = s.channels.filter((c) => c.cooling).length;
  const usable = usableChannels(s.channels).length;
  const requests = s.channels.reduce((n, c) => n + c.total_requests, 0);
  const tokens = s.channels.reduce((n, c) => n + c.total_tokens, 0);
  const listen = s.listen ? `${s.listen.host}:${s.listen.port}` : '—';
  const items = [
    ['渠道总数', s.channels.length, ''],
    ['<span title="启用且已配 Key、未冷却未停用；未配 Key 的模板渠道不算">可用渠道</span>', usable, usable ? 'ok' : ''],
    ['冷却中', cooling, cooling ? 'warn' : ''],
    ['累计请求', requests.toLocaleString(), ''],
    ['累计 Tokens<span title="精确 ' + tokens.toLocaleString() + '">', fmtBig(tokens), ''],
    ['监听地址', listen, ''],
  ];
  $('summary').innerHTML = items.map(([label, value, cls]) =>
    `<div class="metric"><div class="label">${label}</div><div class="value ${cls}">${esc(value)}</div></div>`).join('');
}

function renderStatus() {
  const s = state.snapshot;
  if (!s) return;
  const catalogText = s.catalog_refresh_hours
    ? `模型目录每 ${s.catalog_refresh_hours} 小时自动检查` : '模型目录自动检查已停用';
  $('status-meta').textContent = `粘性会话 ${s.sticky_sessions} · ${catalogText} · 每 5 秒自动刷新 · 更新于 ${new Date().toLocaleTimeString()}`;
  $('status-body').innerHTML = s.channels.map((c) => {
    const kind = !c.enabled ? 'bad' : (c.blocked ? 'bad' : (c.cooling ? 'warn' : (!c.configured ? 'muted' : 'ok')));
    const label = !c.enabled ? '已停用' : (c.blocked ? '已停用' : (c.cooling ? '冷却中' : (!c.configured ? '未配置' : '可用')));
    const reason = c.blocked ? c.blocked_reason : c.reason;
    const q = c.quota || {};
    const quotaText = q.known
      ? (q.ratio !== null && q.ratio !== undefined
          ? `额度 ${Math.round(q.ratio * 100)}%`
          : `余量 ${q.requests_remaining ?? q.tokens_remaining ?? '—'}`)
      : '';
    const quotaLow = q.exhausted || (q.ratio !== null && q.ratio !== undefined && q.ratio <= 0.15);
    const total = Math.max(c.cooldown_minutes * 60, c.cooling_seconds, 1);
    const pct = Math.min(100, (c.cooling_seconds / total) * 100);
    const modelCds = Object.entries(c.model_cooldowns || {}).filter(([, secs]) => secs > 0)
      .map(([wire, secs]) => `<span class="sub-note">模型 ${esc(wire)} 剩 ${fmtDur(secs)}</span>`).join('<br>');
    const remain = (c.cooling
      ? `${Math.ceil(c.cooling_seconds / 60)} 分钟<div class="bar"><span style="width:${pct}%"></span></div>` : '—')
      + (modelCds ? `<br>${modelCds}` : '');
    const embCatalog = s.embedding_catalog || {};
    const embModels = embCatalog[c.name] || [];
    const embBadge = embModels.length
      ? `<span class="tag mixed" title="采集到的 embedding 模型：${esc(embModels.join(', '))}">向量采集 ×${embModels.length}</span>` : '';
    return `<tr>
      <td><span class="dot ${kind}"></span><strong>${esc(c.name)}</strong> ${channelTierBadge(c.name, c.tier)}${embBadge}<br><span class="pill ${esc(c.protocol)}">${esc(c.protocol)}</span></td>
      <td>${label}${reason ? '<br><small>' + esc(reason) + '</small>' : ''}${quotaText ? `<br><span class="sub-note ${quotaLow ? 'quota-low' : ''}">${esc(quotaText)}</span>` : ''}</td>
      <td>${remain}</td>
      <td>${Number(c.total_requests).toLocaleString()} / ${Number(c.served_requests).toLocaleString()} / ${Number(c.failed_requests).toLocaleString()}</td>
      <td>${c.total_tokens.toLocaleString()}</td>
      <td>${Number(c.handoffs || 0).toLocaleString()}</td>
      <td><span class="err" title="${esc(c.last_error)}">${esc(c.last_error) || '—'}</span></td>
      <td><button class="btn small ghost" data-action="reset" data-name="${esc(c.name)}">解除冷却</button></td>
    </tr>`;
  }).join('') + (() => {
    const binds = Object.entries(s.embedding_bindings || {});
    if (!binds.length) return '';
    return `<tr><td colspan="8"><strong>Embedding 绑定</strong><br>${binds.map(([model, b]) =>
      `<span class="sub-note">${esc(model)} → ${esc(b.channel || '')} / ${esc(b.wire || '')} @ ${esc(b.base_url || '')}`
      + `${b.since ? '（自 ' + new Date(b.since * 1000).toLocaleString() + '）' : ''}</span> `
      + `<button class="btn small ghost" data-action="rebind-embedding" data-model="${esc(model)}">重绑</button>`).join('<br>')}`
      + `<br><small>embeddings 换模型或服务商会让旧向量不可比；重绑后需要重建向量库。</small></td></tr>`;
  })();
}

function todayISO() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

function addMonthsISO(iso, months, fromToday) {
  const base = (fromToday || !iso) ? todayISO() : iso;
  const [y, m, d] = base.split('-').map(Number);
  const first = new Date(y, m - 1 + months, 1);
  const lastDay = new Date(first.getFullYear(), first.getMonth() + 1, 0).getDate();
  return `${first.getFullYear()}-${String(first.getMonth() + 1).padStart(2, '0')}-${String(Math.min(d, lastDay)).padStart(2, '0')}`;
}

async function loadSubscriptions() {
  markLoading('sub-body', 12);
  state.subs = await api('/api/subscriptions');
  renderSubscriptions();
}

// Vendor registry for the channel editor: load once, tolerate absence so
// a console served by an older backend still works.
async function loadProviders() {
  markLoading('vendor-list');
  try {
    state.providers = (await api('/api/providers')).providers || [];
  } catch (_) {
    state.providers = [];
  }
}

function renderBanner() {
  const summary = state.snapshot && state.snapshot.subscriptions;
  const el = $('renewal-banner');
  const alerts = (summary && summary.alerts) || [];
  const quotaAlerts = (summary && summary.quota_alerts) || [];
  if (!alerts.length && !quotaAlerts.length) {
    el.innerHTML = '';
    return;
  }
  const critical = alerts.some((a) => a.status === 'expired');
  const items = alerts.map((a) => {
    const days = a.status === 'expired' ? `已过期 ${Math.abs(a.days_left)} 天` : `剩 ${a.days_left} 天`;
    const account = a.account_id || a.account || '—';
    return `<span class="banner-item">${esc(a.vendor)} / ${esc(account)} / ${esc(a.plan)} · <span class="days">${days}</span> <button type="button" class="banner-mute" data-mute-sub="${esc(a.id)}" title="不再提醒这条订阅；不影响过期阻断和渠道启停">停用提醒</button></span>`;
  }).join('') + quotaAlerts.map((a) =>
    `<span class="banner-item">${esc(a.vendor)} / ${esc(a.account_id || a.account || '—')} / ${esc(a.plan)} · <span class="days">额度仅剩 ${esc(a.quota_remaining)} ${esc(a.quota_unit)}</span> <button type="button" class="banner-mute" data-mute-sub="${esc(a.id)}" title="不再提醒这条订阅；不影响过期阻断和渠道启停">停用提醒</button></span>`).join('');
  el.innerHTML = `<div class="banner ${critical ? 'critical' : ''}">
    <span class="banner-title">${critical ? '有套餐已过期' : '套餐与额度提醒'}</span>
    <span class="banner-items">${items}</span>
    <button class="btn small" id="banner-view">查看订阅</button>
  </div>`;
  $('banner-view').onclick = () => switchPage('subscriptions');
  el.querySelectorAll('button[data-mute-sub]').forEach((btn) => {
    btn.onclick = () => setSubReminderMuted(btn.dataset.muteSub, true, btn);
  });
}

// First start: the seed config ships without a management password, so the
// console (loopback) is reachable but must not be usable until the operator
// sets one. Non-dismissable overlay; on success the setup wizard opens.
async function forceSetupAdminKey() {
  const listen = (state.snapshot && state.snapshot.listen) || {};
  if (listen.admin_key_set !== false) return;

  const wrap = document.createElement('div');
  wrap.className = 'modal-backdrop ask-backdrop';
  wrap.style.zIndex = '3000';
  wrap.innerHTML = `<div class="modal ask-modal" role="dialog" aria-modal="true">
    <div class="modal-head"><h2>设置管理密码</h2></div>
    <p class="hint ask-message">首次使用请先设置管理密码（至少 4 个字符），用于保护控制台配置。设置完成后才能进入控制台。</p>
    <input class="ask-input" type="password" id="first-admin-key" placeholder="管理密码" autocomplete="new-password">
    <input class="ask-input" type="password" id="first-admin-key2" placeholder="再输入一次" autocomplete="new-password">
    <p class="hint" id="first-admin-key-err"></p>
    <div class="modal-foot">
      <button type="button" class="btn primary" id="first-admin-key-save">设置并进入</button>
    </div>
  </div>`;
  document.body.appendChild(wrap);
  wrap.querySelector('#first-admin-key').focus();

  await new Promise((resolve) => {
    const errEl = wrap.querySelector('#first-admin-key-err');
    const btn = wrap.querySelector('#first-admin-key-save');
    const submit = async () => {
      const key = wrap.querySelector('#first-admin-key').value.trim();
      const again = wrap.querySelector('#first-admin-key2').value.trim();
      if (key.length < 4) { errEl.textContent = '管理密码至少 4 个字符'; return; }
      if (key !== again) { errEl.textContent = '两次输入的密码不一致'; return; }
      btn.disabled = true;
      btn.textContent = '正在保存…';
      try {
        const data = await api('/api/admin/key', { method: 'POST', body: { key, old_key: '' } });
        state.adminKey = data.admin_key;
        storeKey('admin', state.adminKey, true);
        wrap.remove();
        resolve();
      } catch (err) {
        errEl.textContent = err.message;
        btn.disabled = false;
        btn.textContent = '设置并进入';
      }
    };
    btn.onclick = submit;
    // Enter in either input submits. No cancel/Escape: the console stays
    // locked until a password exists.
    wrap.querySelectorAll('input').forEach((input) => {
      input.onkeydown = (e) => { if (e.key === 'Enter') submit(); };
    });
  });

  toast('管理密码已设置');
  await loadState().catch(() => {});
  // 首次设置密码后直接进入新手配置向导。浏览器此前完成过向导通常不再打扰，
  // 但重装/换目录后服务端配置仍是「未完成」——以服务端状态为准照样打开，
  // 否则浏览器旧标记会把首装向导永久压住。
  let done = false;
  try { done = localStorage.getItem('setup_done') === 'true'; } catch (_) { /* private mode */ }
  if (done) {
    try {
      const wizardState = await api('/api/setup/wizard');
      done = !!(wizardState && wizardState.wizard_done === true);
    } catch (_) { /* 查询失败按浏览器标记处理 */ }
  }
  if (!done) renderWizard('welcome').catch(() => {});
}

// The sidebar selection is mirrored in the URL hash ("#/vendors"), so a
// reload or a bookmark reopens the page that was open instead of falling back
// to the dashboard.
function pageFromHash() {
  const name = (location.hash || '').replace(/^#\/?/, '');
  return PAGE_TITLES[name] ? name : '';
}

function switchPage(name) {
  if (!PAGE_TITLES[name]) name = 'dashboard';
  state.tab = name;
  const hash = '#/' + name;
  if (location.hash !== hash) history.replaceState(null, '', hash);
  document.querySelectorAll('.menu-item').forEach((t) =>
    t.classList.toggle('active', t.dataset.tab === name));
  // 菜单很长或窗口较矮时侧栏自身滚动，切页后把当前菜单项滚回可视范围，
  // 否则用户看不到高亮落在哪一项上。
  const activeItem = document.querySelector('.menu-item.active');
  if (activeItem) activeItem.scrollIntoView({ block: 'nearest' });
  document.querySelectorAll('.panel').forEach((p) =>
    p.classList.toggle('active', p.id === 'panel-' + name));
  $('page-title').textContent = PAGE_TITLES[name] || name;
  // 浏览器标签标题跟随当前页：多标签/历史记录可区分看的是哪一页。
  document.title = `${PAGE_TITLES[name] || 'Facet'} · Facet`;
  // Each page loads its own data on entry, so opening the console stays cheap.
  // 表格页的加载失败写进对应表格（markLoadError，可重试）；无表格的页面
  // 仍用 toast。后台轮询仍保持静默。
  if (name === 'dashboard') loadDashboard({ force: true }).catch((e) => toast(e.message, 'bad'));
  if (name === 'free') loadFreeModels().catch((e) => markLoadError('free-body', e, () => loadFreeModels()));
  if (name === 'channels') loadChannelUsage().catch((e) => toast(e.message, 'bad'));
  if (name === 'models') {
    renderModels();
    loadState().catch((e) => toast(e.message, 'bad'));
    refreshModelInsights().catch(() => {});
  }
  if (name === 'status') loadState().catch((e) => toast(e.message, 'bad'));
  if (name === 'maintenance') {
    loadMaintenance().catch((e) => toast(e.message, 'bad'));
    loadMaintLogs().catch((e) => markLoadError('maintlog-body', e, () => loadMaintLogs()));
    loadFreeAlignLogs().catch((e) => markLoadError('freealign-body', e, () => loadFreeAlignLogs()));
    loadBackups().catch((e) => markLoadError('backup-body', e, () => loadBackups()));
  }
  if (name === 'usage') {
    loadUsage().catch((e) => markLoadError('usage-models-body', e, () => loadUsage()));
    loadReport($('report-month').value)
      .catch((e) => markLoadError('report-body', e, () => loadReport($('report-month').value)));
  }
  if (name === 'compare') loadCompare().catch((e) => markLoadError('compare-body', e, () => loadCompare()));
  if (name === 'requests') loadRequests().catch((e) => markLoadError('requests-body', e, () => loadRequests()));
  if (name === 'messages') loadMessages().catch((e) => toast(e.message, 'bad'));
  if (name === 'members') {
    loadMembers().catch((e) => markLoadError('member-usage-body', e, () => loadMembers()));
    loadMemberCost($('member-cost-month').value)
      .catch((e) => markLoadError('member-cost-body', e, () => loadMemberCost($('member-cost-month').value)));
  }
  if (name === 'quickstart') {
    const open = $('btn-open-wizard');
    if (open) open.onclick = () => renderWizard('welcome').catch(() => {});
    renderWizard('welcome').catch(() => {});
  }
  if (name === 'access') loadAccessPage().catch((e) => toast(e.message, 'bad'));
  if (name === 'apikeys') loadApiKeys().catch((e) => markLoadError('api-keys-body', e, () => loadApiKeys()));
  if (name === 'subscriptions') {
    loadNotifications().catch((e) => markLoadError('notify-history', e, () => loadNotifications()));
    loadReport($('report-month').value)
      .catch((e) => markLoadError('report-body', e, () => loadReport($('report-month').value)));
    loadSubscriptions().catch((e) => markLoadError('sub-body', e, () => loadSubscriptions()));
  }
  if (name === 'vendors') {
    loadProviders().then(renderVendors).catch((e) => toast(e.message, 'bad'));
  }
  if (name === 'integration') loadIntegrationDoc().catch((e) => toast(e.message, 'bad'));
}

// Integration guide: render docs/agent-integration.md inline (same Markdown
// renderer as the api-key manual) so downstream agents can read it in-browser.
async function loadIntegrationDoc() {
  const body = $('integration-body');
  if (!body || body.dataset.loaded === 'yes') return;
  const res = await api('/api/guide?doc=integration');
  if (!res || !res.available) {
    body.innerHTML = '<p class="hint">接入文档不可用：docs/agent-integration.md 未随镜像打包。</p>';
    return;
  }
  body.innerHTML = renderMarkdown(res.markdown);
  body.dataset.loaded = 'yes';
}

// Access page: one place that answers "how do I point a client at this
// gateway" — base URLs, auth keys, model names and runnable examples. Pure
// frontend aggregation over /api/keys + /api/state + the console origin, so
// a downstream user never has to hunt through separate pages.
let accessState = { keys: null };

async function loadAccessPage() {
  if (!state.config) await loadConfig();
  accessState.keys = await api('/api/keys').catch(() => null);
  if (!state.snapshot) {
    state.snapshot = await api('/api/state').catch(() => null);
  }
  renderAccessPage();
}

// Loopback listen addresses: anything else means the gateway answers on a
// LAN/public interface, where plain HTTP exposes keys and conversations.
const loopbackHosts = new Set(['127.0.0.1', '::1', '[::1]', 'localhost']);

function renderAccessSecurity() {
  const note = $('access-security-note');
  if (!note) return;
  const listen = (state.snapshot || {}).listen || {};
  const host = String(listen.host || '').trim();
  const exposed = !!host && !loopbackHosts.has(host);
  note.hidden = !exposed;
  if (exposed) {
    const hostEl = $('access-security-host');
    if (hostEl) hostEl.textContent = `${host}:${listen.port || ''}`;
  }
}

function renderAccessPage() {
  const origin = location.origin;
  const keys = accessState.keys || {};
  const master = keys.master || '';
  const enabled = keys ? keys.master_enabled !== false : true;
  const memberKeys = keys.keys || [];
  const memberOn = memberKeys.filter((k) => k.enabled !== false).length;

  const rows = [
    ['OpenAI 兼容（chat / responses / embeddings…）', 'openai', origin + '/v1'],
    ['Anthropic 兼容（messages）', 'anthropic', origin + '（根路径）'],
    ['模型清单', 'GET · openai', origin + '/v1/models'],
    ['健康与运行状态', 'GET', origin + '/health'],
  ];
  $('access-endpoints').innerHTML = rows.map(([use, proto, url]) => {
    const copyVal = url.endsWith('（根路径）') ? origin : url;
    return `<tr><td>${esc(use)}</td><td><span class="tag">${esc(proto)}</span></td>` +
      `<td><code>${esc(url)}</code></td>` +
      `<td><button class="btn small ghost" data-access-copy="${esc(copyVal)}">复制</button></td></tr>`;
  }).join('');

  const statusTag = !master
    ? '<span class="tag off">未设置（网关不校验密钥）</span>'
    : (enabled ? '<span class="tag active">已启用</span>' : '<span class="tag warn">已暂停</span>');
  $('access-keys').innerHTML = [
    dashRow('主密钥', `<code>${master ? esc(master.slice(0, 6)) + '…' : '—'}</code> ${statusTag}`),
    dashRow('成员 Key', `${memberKeys.length} 个（启用 ${memberOn}）· 可单独限速限配额`),
  ].join('');
  $('access-auth').value =
    'Authorization: Bearer <API Key>\n' +
    'x-api-key: <API Key>          # Anthropic 客户端常用，网关同样接受';
  const masterBtn = $('btn-access-copy-master');
  masterBtn.disabled = !master;
  masterBtn.onclick = () => { if (master) copyText(master); else toast('当前没有配置主密钥', 'warn'); };

  // 模型名清单（brand-list）与工具配置生成器都在这一页：进入时一并刷新，
  // 调用方一站式拿到地址 / 密钥 / 模型名 / 可复制配置。
  renderBrandList();
  fillAccessModels();
  renderAccessSnippet();

  fillAccessExampleModels();
  renderAccessExample();
  renderAccessSecurity();
}

function fillAccessExampleModels() {
  const sel = $('access-example-model');
  if (!sel) return;
  const names = Object.keys(((state.config || {}).models || {}).branded || {});
  const prev = sel.value;
  sel.innerHTML = (names.length ? names : ['facet-auto'])
    .map((n) => `<option value="${esc(n)}">${esc(n)}</option>`).join('');
  if (names.includes(prev)) sel.value = prev;
}

function renderAccessExample() {
  const box = $('access-example');
  if (!box) return;
  box.value = buildAccessExample(
    $('access-example-protocol').value,
    $('access-example-lang').value,
    $('access-example-model').value || 'facet-auto');
}

function buildAccessExample(protocol, lang, model) {
  const origin = location.origin;
  const base = origin + '/v1';
  if (lang === 'python') {
    if (protocol === 'anthropic') {
      return [
        '# pip install anthropic',
        'from anthropic import Anthropic',
        '',
        'client = Anthropic(',
        '    base_url="' + origin + '",        # 根路径，SDK 自动拼 /v1/messages',
        '    api_key="<API Key>",              # 或环境变量 ANTHROPIC_API_KEY',
        ')',
        'resp = client.messages.create(',
        '    model="' + model + '",',
        '    max_tokens=256,',
        '    messages=[{"role": "user", "content": "你好"}],',
        ')',
        'print(resp.content[0].text)',
      ].join('\n');
    }
    return [
      '# pip install openai',
      'from openai import OpenAI',
      '',
      'client = OpenAI(',
      '    base_url="' + base + '",',
      '    api_key="<API Key>",              # 或环境变量 OPENAI_API_KEY',
      ')',
      'resp = client.chat.completions.create(',
      '    model="' + model + '",',
      '    messages=[{"role": "user", "content": "你好"}],',
      ')',
      'print(resp.choices[0].message.content)',
    ].join('\n');
  }
  if (protocol === 'anthropic') {
    return [
      'curl ' + base + '/messages \\',
      '  -H "x-api-key: <API Key>" \\',
      '  -H "anthropic-version: 2023-06-01" \\',
      '  -H "Content-Type: application/json" \\',
      "  -d '{",
      '    "model": "' + model + '",',
      '    "max_tokens": 256,',
      '    "messages": [{"role": "user", "content": "你好"}]',
      "  }'",
    ].join('\n');
  }
  return [
    'curl ' + base + '/chat/completions \\',
    '  -H "Authorization: Bearer <API Key>" \\',
    '  -H "Content-Type: application/json" \\',
    "  -d '{",
    '    "model": "' + model + '",',
    '    "messages": [{"role": "user", "content": "你好"}],',
    '    "stream": false',
    "  }'",
  ].join('\n');
}

function buildAccessSummary() {
  const branded = Object.keys(((state.config || {}).models || {}).branded || {});
  const exact = ((state.snapshot || {}).model_states) || [];
  const keys = accessState.keys || {};
  return [
    'Facet 网关接入摘要',
    '──────────────────────',
    'OpenAI 协议 Base URL：' + location.origin + '/v1',
    '  路径：/v1/chat/completions、/v1/responses、/v1/models、/v1/embeddings、/v1/rerank、/v1/audio/*',
    'Anthropic 协议 Base URL：' + location.origin + '（SDK 拼 /v1/messages）',
    '鉴权：Authorization: Bearer <API Key>（或 x-api-key: <API Key>）',
    '密钥：主密钥' + (keys.master ? '已配置，在控制台「API Keys」页复制' : '未设置（网关不校验）')
      + '；给每个下游单独发成员 Key 更安全',
    '模型名：' + (branded.length ? branded.join('、') : '默认内部调度名 facet-auto / facet-cheap / facet-free / facet-agent'),
    '        精确匹配名 ' + exact.length + ' 个；全部可用名：GET ' + location.origin + '/v1/models',
    '工具整段配置：控制台 → 模型接入 → 接入配置生成',
    '协议细节与错误码：控制台 → 接入文档（docs/agent-integration.md）',
  ].join('\n');
}

// Deep links rendered inside HTML strings (e.g. the fallback hint's jump to
// the request log) resolve here.
document.addEventListener('click', (e) => {
  const link = e.target.closest('[data-goto-tab]');
  if (!link) return;
  // 落点预填：带 data-goto-channel 的跳转把渠道名带进渠道页筛选框，
  // 「用量异常 → 去改配置」一步到位。
  if (link.dataset.gotoChannel !== undefined) {
    state.channelFilter = link.dataset.gotoChannel;
    if ($('channel-filter')) $('channel-filter').value = link.dataset.gotoChannel;
  }
  switchPage(link.dataset.gotoTab);
});

// Click-away for the channel editor's test-model dropdown.
document.addEventListener('click', (e) => {
  const drop = $('editor-test-model-drop');
  if (drop && !drop.hidden && !e.target.closest('.tm-wrap')) drop.hidden = true;
});

// Secret inputs anywhere (account editor, channel editor, wizard): toggle
// masked/revealed. Switching the type fires no input event, so a dirty
// guard never mistakes a reveal for an edit.
document.addEventListener('click', (e) => {
  const btn = e.target.closest('.secret-toggle');
  if (!btn) return;
  const input = btn.parentElement.querySelector('input');
  const show = input.type === 'password';
  input.type = show ? 'text' : 'password';
  btn.textContent = show ? '隐藏' : '显示';
});

// Dashboard: the landing page. Pure frontend aggregation over existing
// endpoints — /api/state carries channels, the subscription summary and the
// maintenance digest; /api/usage/7, /api/maintenance and /api/backups top up
// the trend chart, free-quota alignment and backup counts. No backend logic.
async function loadDashboard(opts = {}) {
  const [snap, usage, maint, backups, dsh, subsData, keys] = await Promise.all([
    api('/api/state'),
    api('/api/usage/7').catch(() => null),
    api('/api/maintenance').catch(() => null),
    api('/api/backups').catch(() => null),
    api('/api/integrations/dsh').catch(() => null),
    // Per-account plan windows live on /api/subscriptions; the vendor calls
    // behind it are TTL-cached server-side, so polling this is cheap.
    api('/api/subscriptions').catch(() => null),
    // The dashboard auth row shows a masked master key plus a copy button,
    // so it needs the same payload the access page uses.
    api('/api/keys').catch(() => null),
  ]);
  state.snapshot = snap;
  if (usage) state.dashUsage = usage;
  if (maint) state.maintenance = maint;
  if (backups) state.backups = backups;
  if (dsh) state.dshInfo = dsh;
  if (subsData) {
    state.subs = subsData;
    renderSubscriptions();
  }
  if (keys) accessState.keys = keys;
  // 轮询路径守卫：用户忙（弹窗/选区/输入焦点）时跳过重绘，下轮补刷。
  // 入口与手动刷新传 { force: true }，始终重绘。
  if (!opts.force && pollRenderBlocked($('panel-dashboard'))) return;
  renderDashboard();
}

function dashRow(label, html) {
  return `<div class="dash-kv-row"><span class="k">${label}</span><span class="v">${html}</span></div>`;
}

// —— DSH 卡片：已安装时显示状态行；安装中只显示一条进度 ——
const DSH_STAGE_TEXT = {
  download: '下载 node 运行环境',
  extract: '解压 node',
  npm: '安装 dsh 客户端',
};

// 安装进度块：阶段文案 + 百分比条 + 一句提示。百分比按阶段估算（下载 0-60%、
// 解压 60-75%、npm 75-99%），不谎报精确值；阶段内用不定长动画表示在推进。
function dshInstallBlock(prog) {
  const failed = prog.stage === 'error';
  const ranges = { download: [0, 60], extract: [60, 75], npm: [75, 99] };
  const [lo, hi] = ranges[prog.stage] || [0, 0];
  const pct = failed ? 100 : hi;
  const label = failed ? '安装失败' : (DSH_STAGE_TEXT[prog.stage] || prog.stage);
  const hint = failed
    ? (prog.error || '未知错误') + '　点「重试安装 DSH」再试一次'
    : (prog.stage === 'npm'
      ? '正在下载 dsh 依赖包（npmmirror 镜像），首次安装约 3~5 分钟'
      : prog.detail || '正在下载，约 36 MB；可关闭本页，完成后回来即可');
  return `<div class="dsh-progress${failed ? ' failed' : ''}">`
    + `<div class="dsh-progress-label"><span>${esc(label)}</span>`
    + `<span class="pct">${failed ? '' : pct + '%'}</span></div>`
    + `<div class="dsh-progress-bar"><i style="width:${pct}%"></i></div>`
    + `<div class="dsh-progress-hint">${esc(hint)}</div></div>`;
}

// 已安装（或尚未开始安装）时的状态行。旧数据提示只在真的存在旧目录时出现。
function dshStatusRows(dsh) {
  const rows = [dashRow('客户端', dsh.installed
    ? `已安装${dsh.version ? ' · v' + esc(dsh.version) : ''}`
    : '<span class="days-left expired">未安装 · 点「安装 DSH」一键下载（约 40 MB）</span>')];
  rows.push(dashRow('配置档案', `${esc(dsh.profile || '')}`
    + (dsh.profile_exists ? '' : ' <span class="days-left expired">缺失 · 启动时自动创建</span>')));
  rows.push(dashRow('指向网关', dsh.base_url
    ? esc(dsh.base_url)
      + (dsh.stale_base_url
        ? ' <span class="days-left expired">旧地址 · 点「启动 DSH」自动改写</span>'
        : '')
    : (dsh.profile_exists ? '未写入网关地址' : '启动时自动指向本网关')));
  rows.push(dashRow('运行状态', dsh.running
    ? `运行中 · pid ${dsh.pid}`
    : (dsh.installed ? '未运行 · 点「启动 DSH」开始' : '未运行')));
  if (dsh.url) {
    rows.push(dashRow('界面地址',
      `<a href="${esc(dshUrl(dsh.url))}" target="_blank" rel="noopener">打开</a>`));
  }
  // 未安装的「提示」很长且与按钮重复，只在已安装时才展示 note。
  if (dsh.legacy_home) {
    rows.push(dashRow('旧数据',
      `${esc(dsh.legacy_home)} 有历史会话；当前数据目录为 ${esc(dsh.home)}`));
  }
  if (dsh.note && dsh.installed) rows.push(dashRow('提示', esc(dsh.note)));
  return rows.join('');
}

// Dashboard access card: the auth row shows a masked master key with a
// one-click copy (the full value never enters the DOM), the model row lists
// branded names with a "more" expander once the list outgrows a few chips.
let dashModelsExpanded = false;

function renderDashAccess(s) {
  const brandedNames = Object.keys(((state.config || {}).models || {}).branded || {});
  const exactCount = (s.model_states || []).length;
  const keysLoaded = accessState.keys !== null;
  const keysPayload = keysLoaded ? accessState.keys : {};
  const master = keysPayload.master || '';
  // 主密钥是网关校验开关：它为空时无密钥请求一律放行，成员 Key 存在也改变
  // 不了这一点。所以「鉴权」行只看主密钥，避免成员 Key 存在却显示已设置。
  let auth;
  if (!keysLoaded) auth = '—';
  else if (master && keysPayload.master_enabled !== false) {
    auth = `<code>Bearer ${esc(maskKey(master))}</code> `
      + '<button class="btn small ghost" data-copy-master>复制</button>';
  } else if (master) {
    auth = '主密钥已暂停（网关不校验密钥）';
  } else {
    auth = '未设置（网关不校验密钥）';
  }

  let models;
  if (!brandedNames.length) {
    models = `${exactCount} 个精确名 · 内部调度始终可用`;
  } else if (dashModelsExpanded) {
    models = brandedNames.map((n) => `<code>${esc(n)}</code>`).join(' ')
      + ` <span class="sub-note">· ${exactCount} 个精确名</span> `
      + '<button class="btn small ghost" data-dash-models-toggle>收起</button>';
  } else {
    const shown = brandedNames.slice(0, 3);
    const rest = brandedNames.length - shown.length;
    models = shown.map((n) => `<code>${esc(n)}</code>`).join(' ');
    models += rest > 0
      ? ` <button class="btn small ghost" data-dash-models-toggle>更多 ${rest} 个</button>`
      : ` <span class="sub-note">· ${exactCount} 个精确名</span>`;
  }

  $('dash-access').innerHTML = [
    dashRow('接入地址', `<code>${esc(location.origin)}/v1</code>`),
    dashRow('鉴权', auth),
    dashRow('模型名', models),
  ].join('');
}

$('dash-access').addEventListener('click', (e) => {
  if (e.target.closest('[data-copy-master]')) {
    const master = (accessState.keys || {}).master;
    if (master) copyText(master);
    else toast('当前没有配置主密钥', 'warn');
    return;
  }
  if (e.target.closest('[data-dash-models-toggle]')) {
    dashModelsExpanded = !dashModelsExpanded;
    renderDashAccess(state.snapshot || {});
  }
});

function renderDashboard() {
  const s = state.snapshot;
  if (!s) return;
  const channels = s.channels || [];
  const cooling = channels.filter((c) => c.cooling).length;
  const blocked = channels.filter((c) => c.blocked).length;
  const ok = usableChannels(channels).length;
  // 分桶口径与渠道页一致（可用/未配置/冷却中/已停用）：停用 = 手动关闭
  // （enabled=false），封锁 = 监视/DSH 自动熔断（blocked），两者分开报。
  const disabled = channels.filter((c) => c.enabled === false).length;
  const unconfigured = channels.filter((c) => c.enabled && !c.configured
    && !c.cooling && !c.blocked).length;
  const requests = channels.reduce((n, c) => n + c.total_requests, 0);
  const tokens = channels.reduce((n, c) => n + c.total_tokens, 0);
  const handoffs = channels.reduce((n, c) => n + c.handoffs, 0);
  let unstable = 0;
  channels.forEach((c) => Object.values(c.scores || {}).forEach((v) => { if (v < 0) unstable += 1; }));
  const subs = s.subscriptions || {};
  const counts = subs.counts || {};
  const cost = Object.entries(subs.monthly_cost || {})
    .map(([code, amount]) => `${amount} ${code}`).join(' / ') || '—';
  const quotaAlerts = (subs.quota_alerts || []).length;
  const free = (state.maintenance && state.maintenance.free_models) || {};
  const freeSummary = free.summary || {};
  const freeUsable = Math.max(0, (freeSummary.routable || 0) - (freeSummary.quota_warning || 0));

  const kpis = [
    ['<span title="启用且已配 Key、未冷却未停用；未配 Key 的模板渠道不算">可用渠道</span>',
      channels.length ? `${ok} / ${channels.length}` : '0', ok ? 'ok' : ''],
    ['可用免费模型', `${freeUsable} / ${freeSummary.models || 0}`,
      freeUsable ? 'ok' : (freeSummary.models ? 'warn' : '')],
    ['冷却中', cooling, cooling ? 'warn' : ''],
    ['累计请求', requests.toLocaleString(), ''],
    ['累计 Tokens<span title="精确 ' + tokens.toLocaleString() + '">', fmtBig(tokens), ''],
    ['月度成本', cost, ''],
    ['即将到期', counts.expiring ?? 0, counts.expiring ? 'warn' : ''],
  ];
  $('dash-summary').innerHTML = kpis.map(([label, value, cls]) =>
    `<div class="metric"><div class="label">${label}</div><div class="value ${cls}">${esc(value)}</div></div>`).join('');

  // 免费模型速览：直接回答「现在能用哪些免费模型」。
  const freeWarn = freeSummary.quota_warning || 0;
  const freeDead = freeSummary.quota_exhausted || 0;
  $('dash-free').innerHTML = [
    dashRow('现在能用', `<span class="days-left ${freeUsable ? 'active' : 'expired'}">`
      + `${freeUsable} 个模型</span>`),
    dashRow('额度紧张', freeWarn
      ? `<span class="days-left expiring">${freeWarn} 个（≥80%）</span>` : '0 个'),
    dashRow('额度用完', freeDead
      ? `<span class="days-left expired">${freeDead} 个（已停止路由）</span>` : '0 个'),
    dashRow('厂家额度', freeSummary.quota_unsynced
      ? `<span class="days-left expiring">${freeSummary.quota_unsynced} 个渠道未同步</span>` : '已同步'),
  ].join('');

  // 接入信息速览：下游接入三要素（地址 / 鉴权 / 模型名）的实时摘要。
  renderDashAccess(s);

  // 运行健康（稳定）：failover 面板。
  $('dash-health').innerHTML = [
    dashRow('渠道状态', `${ok} 可用 · ${cooling} 冷却 · ${disabled} 停用`
      + (blocked ? ` · ${blocked} 封锁` : '')
      + (unconfigured ? ` · ${unconfigured} 未配置` : '')),
    dashRow('累计交接', `${handoffs} 次`),
    dashRow('不稳定模型', unstable
      ? `<span class="days-left expired">${unstable} 个（负分）</span>` : '0 个'),
  ].join('');

  // 订阅与成本（省钱）：资源面板。
  const upcoming = (subs.upcoming || []).slice(0, 3);
  $('dash-subs').innerHTML = [
    dashRow('订阅状态',
      `${counts.active ?? 0} 生效 · ${counts.expiring ?? 0} 即将到期 · ${counts.expired ?? 0} 已过期`),
    dashRow('月度等效成本', esc(cost)),
    dashRow('低额度告警', quotaAlerts
      ? `<span class="days-left expired">${quotaAlerts} 条</span>` : '0 条'),
  ].join('')
    + (upcoming.length ? upcoming.map((r) => dashRow(
        `${esc(r.vendor)}${r.account_id ? ' / ' + esc(r.account_id) : ''}`,
        `${esc(r.plan)} · 剩 ${r.days_left} 天`)).join('') : '');

  // 自维护（省心）：自主面板。
  const maint = s.maintenance || {};
  const last = maint.last;
  const rows = [
    dashRow('维护调度', maint.hours ? `每 ${maint.hours} 小时` : '未启用'),
    dashRow('上次维护', last
      ? `${new Date(last.finished_at * 1000).toLocaleString()} · ${esc(MAINT_TRIGGER[last.trigger] || last.trigger || '')}`
      : '还没有运行记录'),
  ];
  if (last) {
    rows.push(dashRow('维护结果',
      `应用 ${last.applied} · 待采纳 ${last.suggestions} · 告警 ${last.alerts}`
      + (last.llm_error ? ` · <span class="days-left expired" title="${esc(last.llm_error)}">AI 分析未完成</span>` : '')));
  }
  const align = state.maintenance?.free_align;
  const alignLast = (align?.reports || [])[0];
  const alignAt = alignLast ? (alignLast.ts || alignLast.finished_at) : null;
  rows.push(dashRow('免费额度对齐',
    (align && align.enabled ? `每 ${align.hours} 小时` : '未启用')
    + (alignAt && alignLast.finished_at ? ` · 上次 ${new Date(alignAt * 1000).toLocaleString()}`
        : alignAt ? ` · 上次 ${esc(alignAt)}` : '')));
  rows.push(dashRow('配置备份', `${(state.backups?.backups || []).length} 份`));
  $('dash-selfcare').innerHTML = rows.join('');

  // DSH 验证：外部客户端是否装在这台宿主机、profile 指向哪、界面能否打开。
  const dsh = state.dshInfo;
  const installProg = dsh && dsh.install_progress;
  // 安装中（含失败待重试）只显示进度块；失败态也走这个分支，让错误原因
  // 就地展示，而不是混在状态行里。
  const installing = !!(dsh && !dsh.installed && installProg
    && installProg.stage !== 'idle' && installProg.stage !== 'done');
  if (!dsh) {
    $('dash-dsh').innerHTML = dashRow('客户端', '无法读取 DSH 状态');
  } else if (installing) {
    // 安装中只显示进度：这时「配置档案/指向网关/运行状态」都还没意义。
    $('dash-dsh').innerHTML = dshInstallBlock(installProg);
  } else {
    $('dash-dsh').innerHTML = dshStatusRows(dsh);
  }
  // Keep the anchor on the console's hostname (see dshUrl); the click itself is
  // handled by the popup below, but Ctrl/middle clicks use this href.
  $('btn-dsh-open').href = (dsh && dsh.running && dsh.url) ? dshUrl(dsh.url) : '#';
  // 未安装时主按钮变「安装 DSH」；装好后按钮文案在 index.html 静态默认，
  // 这里只按状态切文案与行为。
  const startBtn = $('btn-dsh-start');
  if (dsh && !dsh.installed) {
    const prog = dsh.install_progress;
    const busy = prog && !prog.done && prog.stage !== 'idle' && prog.stage !== 'error';
    startBtn.textContent = busy ? '安装中…' : (prog && prog.stage === 'error' ? '重试安装 DSH' : '安装 DSH');
    startBtn.disabled = !!busy;
  } else if (startBtn.dataset.mode === 'install') {
    startBtn.textContent = '启动 DSH';
    startBtn.disabled = false;
  }
  startBtn.dataset.mode = (dsh && !dsh.installed) ? 'install' : 'start';

  // 订阅用量：账号、档位、状态、厂家额度窗口与到期，登录即见每个订阅还剩多少。
  const records = (state.subs && state.subs.subscriptions) || [];
  const subLabels = { active: '生效中', expiring: '即将到期', expired: '已过期', unknown: '未填到期日' };
  $('dash-subusage').innerHTML = records.length ? records.map((r) => {
    const days = r.days_left === null || r.days_left === undefined ? '—'
      : r.days_left < 0 ? `逾期 ${-r.days_left} 天` : `剩 ${r.days_left} 天`;
    return `<tr>
      <td><strong>${esc(r.plan)}</strong><br><span class="sub-note">${esc([r.vendor && r.vendor !== r.plan ? r.vendor : '',
        r.account_id || r.account || '未填账号'].filter(Boolean).join(' · '))}</span></td>
      <td>${esc(r.tier) || '—'}</td>
      <td><span class="tag ${esc(r.status)}">${esc(subLabels[r.status] || r.status)}</span></td>
      <td class="${r.low_quota ? 'quota-low' : 'sub-note'}">${planQuotaCell(r)}</td>
      <td>${esc(r.expires_at) || '—'}<br><span class="days-left ${esc(r.status)}">${days}</span></td>
    </tr>`;
  }).join('') : '<tr><td colspan="5" class="sub-note">还没有订阅记录，去「套餐订阅」新增后即可在这里看到账号与用量。</td></tr>';

  // 近 7 天用量趋势：与用量报表页同一套 bars/sparkline。
  const usage = state.dashUsage;
  const el = $('dash-trend');
  if (!usage || !usage.days || !usage.days.length) {
    el.innerHTML = '<div class="chart-empty">暂无用量数据，产生请求后会自动按天累计。</div>';
    return;
  }
  const req = usage.days.map((d) => d.requests);
  const tok = usage.days.map((d) => d.tokens);
  const dashLabels = usage.days.map((d) => d.date);
  el.innerHTML = `<div class="chart-grid">
    <div class="chart-block"><h4>每日请求数（合计 ${req.reduce((a, b) => a + b, 0).toLocaleString()}）</h4>${bars(req, '#5b9dff', { labels: dashLabels, ariaLabel: '每日请求数柱状图' })}</div>
    <div class="chart-block"><h4>每日 Tokens（合计 ${tok.reduce((a, b) => a + b, 0).toLocaleString()}）</h4>${sparkline(tok, '#8a6cff', { labels: dashLabels, ariaLabel: '每日 Tokens 折线图' })}</div>
  </div>`;
}

$('btn-refresh-dashboard').onclick = () => loadDashboard({ force: true }).catch((e) => toast(e.message, 'bad'));

// DSH is a separate Node client: start its web profile, then hand the tokenised
// URL to the browser. "启动" keeps the tab closed; "打开界面" opens it.
async function startDshRequest() {
  const result = await api('/api/integrations/dsh/web', { method: 'POST', body: {} });
  state.dshInfo = result;
  renderDashboard();
  return result;
}

async function startDshOnly() {
  const btn = $('btn-dsh-start');
  btn.disabled = true;
  try {
    let result = await startDshRequest();
    // 后端发现 Facet 自有目录缺少 node/dsh 时会先下载安装，并返回
    // installing；这里轮询进度，装完自动发起启动，无需用户再点一次。
    if (result.installing) {
      toast('未找到 DSH 运行环境，开始下载安装（约 40 MB）', 'ok');
      watchDshInstall();  // 卡片切进度条，实时刷新
      const installed = await waitForDshInstall();
      if (installed) result = await startDshRequest();
      else return;
    }
    if (result.url) toast('DSH 已启动，点「打开 DSH 界面」进入', 'ok');
    else if (result.ok === false) toast(result.error || 'DSH 启动失败，请查看运行状态提示', 'bad');
    else toast('DSH 已启动，但还没有拿到访问地址，请刷新后再试', 'warn');
  } catch (e) {
    toast(e.message, 'bad');
    loadDashboard().catch(() => {});
  } finally {
    btn.disabled = false;
  }
}

// 轮询按需安装进度；done 返回 true，error 提示后返回 false。
async function waitForDshInstall() {
  while (true) {
    await new Promise((r) => setTimeout(r, 2000));
    const prog = await api('/api/integrations/dsh/install');
    if (prog.stage === 'done') {
      toast('DSH 运行环境安装完成，现在可以「启动 DSH」了', 'ok');
      return true;
    }
    if (prog.stage === 'error') {
      toast(prog.error || '安装失败，点「重试安装 DSH」再试', 'bad');
      return false;
    }
    // 兜底：进度接口偶发返回旧值时，用真实安装状态判定——CLI 已就位就
    // 当作完成，不让前端卡在「安装中」。
    try {
      const st = await api('/api/integrations/dsh');
      if (st && st.installed) {
        toast('DSH 运行环境安装完成，现在可以「启动 DSH」了', 'ok');
        return true;
      }
    } catch (e) { /* 下一轮再判定 */ }
  }
}

// 按需安装 node + @deepseek-ai/dsh：POST 触发后台安装，随后轮询进度直到
// done/error。安装完成刷一次仪表板，客户端行自动翻成「已安装」。
// 安装期间定时刷新仪表板，让进度条与阶段文案跟着走；装完/出错自动停。
// 用户点「安装 DSH」到一半关掉页面也没关系——安装在后端线程里跑，
// 重新打开控制台会按 install_progress 继续显示。
let dshInstallTicker = null;
function watchDshInstall() {
  if (dshInstallTicker) return;
  dshInstallTicker = setInterval(async () => {
    try {
      const prog = await api('/api/integrations/dsh/install');
      // 兜底：进度接口还在报进行中但客户端其实已就位（旧状态残留），
      // 一并收尾，避免永久转圈。
      const st = await api('/api/integrations/dsh').catch(() => null);
      state.dshInfo = { ...(st || state.dshInfo || {}), install_progress: prog };
      if (prog.stage === 'done' || prog.stage === 'error' || (st && st.installed)) {
        clearInterval(dshInstallTicker);
        dshInstallTicker = null;
        renderDashboard();
        await loadDashboard({ force: true });
        return;
      }
      renderDashboard();
    } catch (e) { /* 下一轮再试 */ }
  }, 2000);
}

async function installDsh() {
  const btn = $('btn-dsh-start');
  btn.disabled = true;
  try {
    await api('/api/integrations/dsh/install', { method: 'POST' });
    toast('开始安装 DSH 运行环境（node + dsh，约 40 MB）', 'ok');
    watchDshInstall();          // 进度条实时刷新（阶段 + 百分比）
    await waitForDshInstall();  // 在后台等结束，好弹完成/失败提示
    loadDashboard({ force: true }).catch(() => {});
  } catch (e) {
    toast(e.message, 'bad');
    loadDashboard({ force: true }).catch(() => {});
  } finally {
    btn.disabled = false;
  }
}

// Open DSH in its own popup window; the window is claimed synchronously inside
// the click so the navigation keeps the user gesture.
const DSH_WIN = 'facet-dsh';

// dsh always prints 127.0.0.1:3080 while the console may be served from
// localhost:8010. Those are different sites, and DSH's session cookie is
// SameSite=Strict: Chrome/Edge do store it on the token URL but then refuse to
// send it on the redirect that follows the cross-site navigation, so `GET /`
// answers 401 — plain text on a white background, which reads as a blank page.
// Same-site (localhost:8010 -> localhost:3080) keeps the cookie flowing, so
// keep DSH on the console's loopback alias. Only the loopback aliases are
// interchangeable in practice, and dsh listens on loopback only.
const LOOPBACK_HOSTS = ['localhost', '127.0.0.1', '[::1]'];

function dshUrl(url) {
  if (!url) return '';
  try {
    const u = new URL(url);
    const here = window.location.hostname;
    if (LOOPBACK_HOSTS.includes(u.hostname) && LOOPBACK_HOSTS.includes(here)) {
      u.hostname = here;
    }
    return u.href;
  } catch (e) { return url; }
}

function dshPopup(url) {
  const width = 1280;
  const height = 900;
  const left = Math.max(0, Math.round(window.screenX + (window.outerWidth - width) / 2));
  const top = Math.max(0, Math.round(window.screenY + (window.outerHeight - height) / 2));
  try {
    const win = window.open(url, DSH_WIN,
      `popup=yes,width=${width},height=${height},left=${left},top=${top}`);
    if (win) win.focus();
    return win;
  } catch (e) { return null; }
}

$('btn-dsh-start').onclick = () => ($('btn-dsh-start').dataset.mode === 'install' ? installDsh() : startDshOnly());
// Modified clicks (Ctrl/Shift/Cmd/middle) fall through to the anchor's own href.
$('btn-dsh-open').onclick = async (ev) => {
  if (ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.altKey) return;
  ev.preventDefault();
  const dsh = state.dshInfo;
  if (dsh && dsh.running && dsh.url) {
    if (!dshPopup(dshUrl(dsh.url))) toast('浏览器拦截了弹窗，请允许本站弹窗后重试', 'warn');
    return;
  }
  // Cold start: no URL yet, so the window can only be opened after dsh reports
  // one — the first click starts it, the second opens it.
  await startDshOnly();
};

// Vendor usage snapshot rendering, shared by the subscriptions table (plan
// rows) and the channel cards (pay-as-you-go keys). Vendor-reported windows
// (Volcengine plans, OpenCode Go) replace the hand-typed remainder when
// available; the local number stays in the editor and the banner logic, it
// just loses the display slot.
function vendorWindowUsage(w) {
  const quota = Number(w.quota);
  // Number(null) and Number('') are both 0; only treat used as present when
  // the raw value is non-empty, otherwise a valid percent would be overridden
  // by a bogus "used 0 / quota N".
  const hasUsed = w.used !== null && w.used !== undefined && w.used !== '';
  const used = hasUsed ? Number(w.used) : NaN;
  const hasAbsolute = Number.isFinite(quota) && quota > 0
    && Number.isFinite(used);
  let usedPct = (w.percent === null || w.percent === undefined || w.percent === '')
    ? NaN : Number(w.percent);
  if (hasAbsolute) usedPct = used * 100 / quota;
  return { quota, used, hasAbsolute, usedPct };
}

function vendorUsageHtml(vp, planRow = false) {
  if (!vp) return '';
  if (vp.error && !vp.windows) {
    return `<span class="sub-note">厂家余量获取失败：${esc(vp.error)}${vp.stale ? '（显示上次快照）' : ''}</span>`;
  }
  if (Array.isArray(vp.windows) && vp.windows.length) {
    const levels = { session: '会话', weekly: '周', monthly: '月',
      five_hour: '5小时', daily: '日', budget: '消费限额' };
    // Pre-formatted lines win: pay-as-you-go vendors (OpenRouter) express
    // budgets the generic math below cannot.
    const texts = vp.windows.filter((w) => w.text);
    if (texts.length) return texts.map((w) => esc(w.text)).join(' · ');
    // Subscription plan rows use "remaining %" consistently across Coding,
    // Agent/AFP and OpenCode. Pay-as-you-go channel cards keep their absolute
    // usage. Older Agent snapshots may lack percent, so derive it from
    // used/quota; the exact values remain available in the tooltip.
    const win = vp.windows
      .map((w) => {
        const { quota, used, hasAbsolute, usedPct } = vendorWindowUsage(w);
        if (!Number.isFinite(usedPct)) return '';
        const label = levels[w.level] || esc(w.level);
        if (!planRow && hasAbsolute) {
          return `${label} 已用 ${fmtNum(used)} / ${fmtNum(quota)}`;
        }
        const remaining = Math.max(0, Math.min(100, 100 - usedPct));
        // OpenCode Go reports ISO reset stamps; surfacing the monthly one
        // answers "when does the quota come back" at a glance.
        const reset = (vp.provider === 'opencode'
          && w.level === 'monthly' && w.reset_ts)
          ? `（${new Date(w.reset_ts * 1000).toLocaleDateString('zh-CN', { month: '2-digit', day: '2-digit' })} 重置）`
          : '';
        const bad = w.status && w.status !== 'ok' ? `（${esc(w.status)}）` : '';
        const absolute = hasAbsolute
          ? ` title="已用 ${fmtNum(used)} / ${fmtNum(quota)}"` : '';
        return `<span${absolute}>${label} 剩 ${remaining.toFixed(1)}%</span>${reset}${bad}`;
      })
      .filter(Boolean)
      .join(' · ');
    const meta = [vp.plan
        ? `${esc(vp.plan)}${vp.plan_type ? ` ${esc(vp.plan_type)}` : ''}` : '',
      vp.end_time ? `到期 ${esc(vp.end_time.slice(0, 10))}` : '']
      .filter(Boolean).join(' · ');
    // win is built from escaped labels/statuses and numeric values only;
    // do not escape the whole string or tooltip <span> tags become visible.
    return `${win}${meta ? `<br><span class="sub-note">${meta}</span>` : ''}`;
  }
  if (vp.windows && !vp.windows.length) {
    // Structured money ledger (voucher channels): 可用/现金/代金券 split
    // columns instead of one flattened summary line (design §8).
    if (vp.balance && typeof vp.balance === 'object') {
      const b = vp.balance;
      const sym = b.currency === 'USD' ? '$' : '¥';
      const money = (v) => (v == null ? '—' : `${sym}${Number(v).toFixed(2)}`);
      const bits = [`可用 ${money(b.available)}`];
      if (b.cash != null) bits.push(`现金 ${money(b.cash)}`);
      if (b.voucher != null) bits.push(`代金券 ${money(b.voucher)}`);
      return `${esc(bits.join(' · '))}`
        + (b.at ? `<br><span class="sub-note">余额快照 ${esc(b.at)}</span>` : '');
    }
    // Pay-as-you-go balances (DeepSeek) carry no windows, only a summary.
    if (vp.summary) return esc(vp.summary);
    return '<span class="sub-note">厂家无用量窗口（可能未订阅）</span>';
  }
  return '';
}

function planQuotaCell(r) {
  const quota = (r.quota_remaining === null || r.quota_remaining === undefined)
    ? '—'
    : `${r.quota_remaining} ${r.quota_unit || ''}${r.quota_ratio !== null && r.quota_ratio !== undefined ? ` · ${Math.round(r.quota_ratio * 100)}%` : ''}`;
  const vp = r.vendor_plan;
  const html = vp ? vendorUsageHtml(vp, true) : '';
  return html || esc(quota);
}

function renderSubscriptions() {
  if (!state.subs) return;
  const records = state.subs.subscriptions || [];
  const summary = state.subs.summary || {};
  const counts = summary.counts || {};
  const cost = Object.entries(summary.monthly_cost || {})
    .map(([code, amount]) => `${amount} ${code}`).join(' / ') || '—';
  const metrics = [
    ['订阅总数', summary.total ?? 0, ''],
    ['生效中', counts.active ?? 0, 'ok'],
    ['即将到期', counts.expiring ?? 0, counts.expiring ? 'warn' : ''],
    ['已过期', counts.expired ?? 0, counts.expired ? 'warn' : ''],
    ['已静音提醒', summary.muted ?? 0, ''],
    ['每月等效成本', cost, ''],
  ];
  $('sub-summary').innerHTML = metrics.map(([label, value, cls]) =>
    `<div class="metric"><div class="label">${label}</div><div class="value ${cls}">${esc(value)}</div></div>`).join('');

  const labels = { active: '生效中', expiring: '即将到期', expired: '已过期', unknown: '未填到期日' };
  const cycles = { monthly: '月付', quarterly: '季付', yearly: '年付', one_time: '一次性', custom: '自定义' };
  $('sub-body').innerHTML = records.length ? records.map((r) => {
    const days = r.days_left === null ? '—'
      : r.days_left < 0 ? `逾期 ${-r.days_left} 天` : `${r.days_left} 天`;
    return `<tr>
      <td><strong>${esc(r.plan)}</strong><br><span class="sub-note">${esc([r.vendor && r.vendor !== r.plan ? r.vendor : '',
        r.account_id || r.account || '未填账号'].filter(Boolean).join(' · '))}</span></td>
      <td>${esc(r.tier) || '未填档位'}</td>
      <td>${esc(r.price)} ${esc(r.currency)}</td>
      <td>${esc(cycles[r.billing_cycle] || r.billing_cycle)}</td>
      <td>${esc(r.started_at) || '—'}</td>
      <td>${esc(r.expires_at) || '—'}</td>
      <td class="days-left ${esc(r.status)}">${days}</td>
      <td><span class="tag ${esc(r.status)}">${labels[r.status] || r.status}</span>${r.reminder_muted ? '<br><span class="tag muted" title="到期/额度提醒已静音；过期阻断与渠道启停不受影响">提醒已停用</span>' : ''}</td>
      <td>${r.auto_renew ? '是' : '否'}</td>
      <td class="${r.low_quota ? 'quota-low' : 'sub-note'}">${planQuotaCell(r)}</td>
      <td class="sub-note">${esc((r.channel_names || r.channels || []).join(', ')) || '—'}</td>
      <td>
        <button class="btn small" data-action="renew" data-id="${esc(r.id)}">续费</button>
        <button class="btn small ghost" data-action="mute-sub" data-id="${esc(r.id)}" data-muted="${r.reminder_muted ? '1' : '0'}">${r.reminder_muted ? '开启提醒' : '停用提醒'}</button>
        <button class="btn small ghost" data-action="edit-sub" data-id="${esc(r.id)}">编辑</button>
        <button class="btn small danger" data-action="delete-sub" data-id="${esc(r.id)}">删除</button>
      </td>
    </tr>`;
  }).join('') : '<tr><td colspan="12" class="sub-note">还没有订阅记录，点击「新增订阅」选择关联渠道、录入套餐与到期时间。</td></tr>';
}

function channelPicker(selected) {
  const saved = (Array.isArray(selected) ? selected : []).map((n) => String(n));
  const available = state.config?.channels || [];
  // Channel ids are the stable link; older rows still carry the channel name.
  const refOf = (c) => String(c.id || c.name);
  const refs = [...new Set([...available.map(refOf), ...saved])];
  if (!refs.length) {
    return `<div class="field wide"><label>关联渠道（勾选，可多选）</label>
      <div class="channel-picker empty">还没有可选渠道。请先在「渠道配置」新增渠道并点「保存」，再回来勾选。</div></div>`;
  }
  const items = refs.map((ref) => {
    const c = available.find((x) => refOf(x) === ref);
    const name = c ? String(c.name) : ref;
    const detail = c ? `${c.protocol} · ${c.base_url}` : '渠道不存在（保存时保留原值）';
    return `<label class="pick ${c ? '' : 'missing'}">
      <input type="checkbox" name="channels" value="${esc(ref)}" ${saved.includes(ref) ? 'checked' : ''}>
      <span><strong>${esc(name)}</strong><small>${esc(detail)}</small></span>
    </label>`;
  }).join('');
  return `<div class="field wide"><label>关联渠道（勾选，可多选）</label>
    <div class="channel-picker">${items}</div>
    <small class="pick-note">按渠道 ID 关联，渠道改名不影响；勾选后自动带出套餐名称与档位，仍可手动修改</small></div>`;
}

function pickedChannels(f) {
  return Array.from(f.querySelectorAll('input[name="channels"]:checked'), (n) => n.value);
}

// --- Account helpers ------------------------------------------------------
// Accounts are optional: a channel with no account is its own implicit account.
// They group one vendor's AK/SK so several business lines share a single pair.
const BUSINESS_LINES = [['', '未指定'], ['coding', 'coding'], ['agent', 'agent'],
  ['payg', '按量付费']];

const accountsFor = (provider) => (state.config?.accounts || [])
  .filter((a) => a && (!provider || a.provider === provider));

const accountLabel = (id) => {
  const a = (state.config?.accounts || []).find((x) => x && x.id === id);
  return a ? `${a.label || a.id}（${a.id}）` : id;
};

function accountOptions(provider, current) {
  const items = accountsFor(provider);
  const opts = [`<option value="" ${current ? '' : 'selected'}>不绑定账号（渠道自带凭据）</option>`];
  items.forEach((a) => {
    opts.push(`<option value="${esc(a.id)}" ${a.id === current ? 'selected' : ''}>${esc(a.label || a.id)}（${esc(a.id)}）</option>`);
  });
  if (current && !items.some((a) => a.id === current)) {
    opts.push(`<option value="${esc(current)}" selected>${esc(current)}（账号不存在）</option>`);
  }
  return opts.join('');
}

function businessLineOptions(current) {
  const cur = String(current || '');
  return BUSINESS_LINES.map(([v, l]) =>
    `<option value="${v}" ${cur === v ? 'selected' : ''}>${l}</option>`).join('');
}

function selectField(label, name, optionsHtml, hint) {
  return `<div class="field"><label for="f-${name}">${label}</label>
    <select id="f-${name}" name="${name}">${optionsHtml}</select>
    ${hint ? `<small class="hint">${esc(hint)}</small>` : ''}</div>`;
}

const VENDOR_RULES = [
  [/volces|volcengine|火山/i, '火山引擎'],
  [/deepseek/i, 'DeepSeek'],
  [/dashscope|aliyun|qwen|通义|阿里/i, '阿里云百炼'],
  [/qianfan|baidu|文心|百度/i, '百度千帆'],
  [/bigmodel|zhipuai|智谱|glm/i, '智谱'],
  [/moonshot|kimi/i, 'Moonshot'],
  [/siliconflow|硅基/i, '硅基流动'],
  [/hunyuan|tencent|腾讯/i, '腾讯云'],
  [/anthropic|claude/i, 'Anthropic'],
  [/openai/i, 'OpenAI'],
];

function inferVendor(c) {
  const text = `${c.name || ''} ${c.base_url || ''}`;
  for (const [pattern, vendor] of VENDOR_RULES) {
    if (pattern.test(text)) return vendor;
  }
  try {
    return new URL(c.base_url).hostname.split('.')[0];
  } catch (_) {
    return String(c.name || '');
  }
}

function inferPlan(c) {
  const name = String(c.name || '');
  const vendor = inferVendor(c);
  const rest = name.includes(vendor)
    ? name.replace(vendor, '').replace(/^[-_\s/]+/, '').trim() : name;
  return rest || name;
}

function autofillFromChannels(f) {
  const refs = pickedChannels(f);
  if (!refs.length) return;
  const c = (state.config?.channels || []).find((x) => String(x.id || x.name) === refs[0]);
  if (!c) return;
  const fill = (field, value) => {
    const el = f.elements.namedItem(field);
    if (!el || !value) return;
    if (el.value.trim() && el.dataset.autofill !== '1') return;
    el.value = value;
    el.dataset.autofill = '1';
  };
  fill('plan', c.plan || inferPlan(c));
  if (c.tier) fill('tier', c.tier);
}

function openSubEditor(index) {
  state.editingSub = index;
  const r = index >= 0 ? state.subs.subscriptions[index] : {
    account: '', account_id: '', business_line: '', plan: '', tier: '',
    price: '', currency: 'CNY',
    billing_cycle: 'monthly', started_at: todayISO(), expires_at: '',
    auto_renew: false, remind_days: 7, channels: [], note: '',
    quota_limit: '', quota_used: '', quota_unit: '', quota_updated_at: '',
    models_url: '', models: [],
  };
  const modelsText = Array.isArray(r.models) ? r.models.join('\n') : String(r.models || '');
  const currencies = ['CNY', 'USD', 'EUR', 'HKD'].map((c) =>
    `<option value="${c}" ${r.currency === c ? 'selected' : ''}>${c}</option>`).join('');
  const cycles = [['monthly', '月付'], ['quarterly', '季付'], ['yearly', '年付'],
    ['one_time', '一次性'], ['custom', '自定义']].map(([v, l]) =>
    `<option value="${v}" ${r.billing_cycle === v ? 'selected' : ''}>${l}</option>`).join('');
  openModal(index >= 0 ? '编辑订阅' : '新增订阅', `
    <form id="sub-form">
      <div class="form-grid">
        ${channelPicker(r.channels)}
        ${field('套餐名称 *', 'plan', r.plan, { placeholder: 'agentplan', hint: '这次订阅或套餐的名称；厂家由关联渠道的 provider 决定' })}
        ${field('账号备注', 'account', r.account || '', { placeholder: '账号 A（自由文本）' })}
        ${selectField('绑定账号', 'account_id',
          accountOptions('', r.account_id || ''), '选择已建档账号后，余量按账号聚合；未建档就只填左侧备注')}
        ${selectField('业务线', 'business_line',
          businessLineOptions(r.business_line || ''), 'coding / agent / payg：同账号多条业务线分别记账')}
        ${field('档位', 'tier', r.tier, { placeholder: 'Pro / 基础版' })}
        ${field('价格 *', 'price', r.price, { type: 'number' })}
        <div class="field"><label for="f-currency">币种</label><select id="f-currency" name="currency">${currencies}</select></div>
        <div class="field"><label for="f-billing_cycle">计费周期</label><select id="f-billing_cycle" name="billing_cycle">${cycles}</select></div>
        ${field('提前提醒（天）', 'remind_days', r.remind_days ?? 7, { type: 'number' })}
        ${field('开始日期', 'started_at', r.started_at, { type: 'date' })}
        ${field('到期日期', 'expires_at', r.expires_at, { type: 'date' })}
        <div class="field"><label class="check"><input type="checkbox" name="auto_renew" ${r.auto_renew ? 'checked' : ''}> 已开启自动续费</label></div>
        <div class="field"><label class="check"><input type="checkbox" name="reminder_muted" ${r.reminder_muted ? 'checked' : ''}> 停用到期/额度提醒</label><small class="hint">只静音提醒；过期渠道阻断和渠道启停不变</small></div>
        ${field('本周期总额度', 'quota_limit', r.quota_limit ?? '', { type: 'number' })}
        ${field('已用额度', 'quota_used', r.quota_used ?? '', { type: 'number' })}
        <div class="field"><label for="f-quota_unit">额度单位</label><select id="f-quota_unit" name="quota_unit">
          ${[['', '未指定'], ['requests', '次请求'], ['tokens', 'tokens'], ['hours', '小时']]
            .map(([v, l]) => `<option value="${v}" ${(r.quota_unit || '') === v ? 'selected' : ''}>${l}</option>`).join('')}
        </select></div>
        ${field('备注', 'note', r.note, { wide: true, textarea: true })}
        ${field('套餐文档 URL', 'models_url', r.models_url || '', { wide: true, placeholder: 'https://…', hint: '填写官方说明页，自动维护会抓取并更新下方清单' })}
        ${field('套餐内模型', 'models', modelsText, { wide: true, textarea: true, rows: 6, hint: '每行一个，自动维护会定期更新' })}
      </div>
      <div class="test-row">
        <span class="test-hint">测试勾选的渠道是否可用（会各发一次最小请求）</span>
        <button type="button" class="btn ghost" id="sub-test">测试关联渠道</button>
      </div>
      <div id="test-result" class="test-result" hidden></div>
      <div class="modal-foot">
        <button type="button" class="btn ghost" id="sub-cancel">取消</button>
        <button type="submit" class="btn primary">保存</button>
      </div>
    </form>`);
  $('sub-cancel').onclick = () => closeModal();
  $('sub-test').onclick = testSubscriptionEditor;
  const f = $('sub-form');
  f.querySelectorAll('input[name="channels"]').forEach((box) => {
    box.addEventListener('change', () => autofillFromChannels(f));
  });
  ['plan', 'tier'].forEach((n) => {
    const el = f.elements.namedItem(n);
    if (el) el.addEventListener('input', () => { el.dataset.autofill = ''; });
  });
  autofillFromChannels(f);
  // 保存期间禁用提交按钮：接口稍慢时双击「保存」会写出两条重复订阅。
  f.onsubmit = async (e) => {
    e.preventDefault();
    const submitBtn = e.target.querySelector('button[type="submit"]');
    if (submitBtn) submitBtn.disabled = true;
    try { await saveSubEditor(); } finally { if (submitBtn) submitBtn.disabled = false; }
  };
}

async function saveSubEditor() {
  const f = $('sub-form');
  const val = (n) => (f.elements.namedItem(n)?.value ?? '').trim();
  let record;
  try {
    record = {
      ...(state.editingSub >= 0 ? { id: state.subs.subscriptions[state.editingSub].id } : {}),
      account: val('account'), account_id: val('account_id'),
      business_line: val('business_line'), plan: val('plan'), tier: val('tier'),
      price: Number(val('price') || 0), currency: val('currency'),
      billing_cycle: val('billing_cycle'), started_at: val('started_at'),
      expires_at: val('expires_at'), remind_days: Number(val('remind_days') || 7),
      auto_renew: f.elements.namedItem('auto_renew').checked,
      reminder_muted: f.elements.namedItem('reminder_muted').checked,
      channels: pickedChannels(f),
      quota_limit: val('quota_limit') === '' ? null : Number(val('quota_limit')),
      quota_used: val('quota_used') === '' ? null : Number(val('quota_used')),
      quota_unit: val('quota_unit'),
      quota_updated_at: state.editingSub >= 0
        ? (state.subs.subscriptions[state.editingSub].quota_updated_at || '') : '',
      models_url: val('models_url'),
      models: f.elements.namedItem('models')?.value ?? '',
      note: val('note'),
    };
    if (!record.plan) throw new Error('套餐名称不能为空');
  } catch (err) {
    toast(err.message, 'bad');
    return;
  }
  const list = state.subs.subscriptions.slice();
  if (state.editingSub >= 0) list[state.editingSub] = record;
  else list.push(record);
  // Confirm = commit: the modal POSTs immediately; on failure it stays open
  // so nothing can silently live in page memory only.
  try {
    state.subs = await api('/api/subscriptions', {
      method: 'POST', body: { subscriptions: list },
    });
  } catch (err) {
    toast('订阅未保存：' + err.message, 'bad');
    return;
  }
  closeModal();
  renderSubscriptions();
  await loadState();
  toast('订阅已保存');
}

function openRenewModal(id) {
  const r = state.subs.subscriptions.find((x) => x.id === id);
  if (!r) return;
  const months = { monthly: 1, quarterly: 3, yearly: 12 }[r.billing_cycle] || 1;
  const suggested = addMonthsISO(r.expires_at, months, !r.expires_at || r.expires_at < todayISO());
  openModal('续费 · ' + (r.vendor && r.vendor !== r.plan ? r.vendor + ' / ' : '') + r.plan, `
    <form id="renew-form">
      <div class="form-grid">
        ${field('新开始日期', 'started_at', todayISO(), { type: 'date' })}
        ${field('新到期日期', 'expires_at', suggested, { type: 'date' })}
        ${field('新价格', 'price', r.price, { type: 'number' })}
        ${field('档位', 'tier', r.tier)}
      </div>
      <p class="hint">当前到期：${esc(r.expires_at || '未填')} · 原价格 ${esc(r.price)} ${esc(r.currency)} / ${esc(r.billing_cycle)}。确认后会写回订阅文件并清除提醒。</p>
      <div class="modal-foot">
        <button type="button" class="btn ghost" id="renew-cancel">取消</button>
        <button type="submit" class="btn primary">确认续费</button>
      </div>
    </form>`);
  $('renew-cancel').onclick = () => closeModal();
  $('renew-form').onsubmit = async (e) => {
    e.preventDefault();
    // 续费请求进行中禁用确认按钮，防止双击重复续费。
    const submitBtn = e.target.querySelector('button[type="submit"]');
    if (submitBtn) submitBtn.disabled = true;
    const f = $('renew-form');
    const val = (n) => (f.elements.namedItem(n)?.value ?? '').trim();
    try {
      await api('/api/subscriptions/' + encodeURIComponent(id) + '/renew', {
        method: 'POST',
        body: {
          started_at: val('started_at'), expires_at: val('expires_at'),
          price: Number(val('price') || 0), tier: val('tier'),
        },
      });
      closeModal();
      await loadSubscriptions();
      await loadState();
      toast('已续费，到期日已更新');
    } catch (err) { toast(err.message, 'bad'); }
    finally { if (submitBtn) submitBtn.disabled = false; }
  };
}

async function setSubReminderMuted(id, muted, btn) {
  if (btn) btn.disabled = true;
  try {
    await api('/api/subscriptions/' + encodeURIComponent(id) + '/reminder', {
      method: 'POST', body: { muted },
    });
    if (state.subs) await loadSubscriptions();
    await loadState();
    toast(muted
      ? '已停用这条订阅的到期/额度提醒；过期阻断和渠道启停未改变'
      : '已恢复这条订阅的到期/额度提醒');
  } catch (err) {
    toast('更新提醒设置失败：' + err.message, 'bad');
    if (btn) btn.disabled = false;
  }
}

async function deleteSub(id) {
  const record = state.subs.subscriptions.find((x) => x.id === id);
  if (!record || !(await askConfirm('删除订阅', `删除订阅「${record.plan}」？`))) return;
  // Confirm = commit: the row is removed server-side immediately.
  try {
    state.subs = await api('/api/subscriptions', {
      method: 'POST',
      body: { subscriptions: state.subs.subscriptions.filter((x) => x.id !== id) },
    });
  } catch (err) {
    toast('删除失败：' + err.message, 'bad');
    return;
  }
  renderSubscriptions();
  await loadState();
  toast('订阅已删除');
}

// ---------------------------------------------------------- vendor registry
const VENDOR_FETCH_LABEL = { docs: '文档提取', api: '接口拉取', manual: '手动' };
const VENDOR_MODE_KEYS = ['coding', 'coding_enterprise', 'agent', 'agent_enterprise', 'token_plan_enterprise', 'payg'];
const VENDOR_TIER_LABEL = { free: '免费', paid: '收费' };

function vendorFetchMethod(mode) {
  if (mode.docs_url) return 'docs';
  if (mode.models_url) return 'api';
  return 'manual';
}

function vendorHaystack(p) {
  const parts = [p.id, p.name, p.origin === 'overlay' ? '自定义' : '内置'];
  for (const [key, mode] of Object.entries(p.modes || {})) {
    parts.push(key, mode.label || '', mode.protocol || '', mode.base_url || '', mode.tier || '',
      ...(mode.models || []));
  }
  return parts.join(' ').toLowerCase();
}

function renderVendors() {
  const el = $('vendor-list');
  if (!el) return;
  const vendors = state.providers || [];
  if (!vendors.length) {
    el.innerHTML = '<p class="sub-note">注册表为空。点「新增厂家」添加，或检查 providers 配置。</p>';
    return;
  }
  const kw = (state.vendorFilter || '').trim().toLowerCase();
  const shown = kw ? vendors.filter((p) => vendorHaystack(p).includes(kw)) : vendors;
  if (!shown.length) {
    el.innerHTML = `<div class="card"><p class="hint">没有匹配「${esc(kw)}」的厂家 <button type="button" class="btn small ghost" data-clear-filter="vendor-filter">清除筛选</button></p></div>`;
    return;
  }
  el.innerHTML = shown.map((p) => {
    const modes = Object.entries(p.modes || {}).map(([key, mode]) => {
      const method = vendorFetchMethod(mode);
      const models = (mode.models || []).map((m) => `<code>${esc(m)}</code>`).join(' ');
      const listHtml = models
        ? `<button type="button" class="btn small ghost" data-action="toggle-vendor-models" data-total="${mode.models.length}">… 共 ${mode.models.length} 个</button>
           <div class="models-more" hidden>${models}</div>`
        : '<span class="sub-note">无模型清单</span>';
      return `<div class="vendor-mode">
        <div class="vendor-mode-head">
          <span class="tag active">${esc(mode.label || key)}</span>
          <span class="sub-note"><code>${esc(key)}</code></span>
          <span class="sub-note">${esc(mode.protocol)}</span>
          <span class="tag unknown">${esc(VENDOR_TIER_LABEL[mode.tier] || (mode.tier ? mode.tier : '档位未标'))}</span>
          <span class="tag ${method === 'manual' ? 'unknown' : 'active'}">${VENDOR_FETCH_LABEL[method]}</span>
        </div>
        <div class="vendor-mode-body">
          <span class="sub-note">${esc(mode.base_url)}</span>
          ${listHtml}
        </div>
      </div>`;
    }).join('');
    return `<div class="card vendor-card">
      <div class="vendor-head">
        <div class="vendor-title">
          <h3>${esc(p.name || p.id)}</h3>
          <span class="sub-note"><code>${esc(p.id)}</code></span>
          <span class="tag ${p.origin === 'overlay' ? 'warn' : 'unknown'}">${p.origin === 'overlay' ? '自定义' : '内置'}</span>
        </div>
        <div class="vendor-actions">
          <button type="button" class="btn small ghost" data-action="edit-vendor" data-id="${esc(p.id)}">编辑</button>
          <button type="button" class="btn small ghost" data-action="maintain-vendor" data-id="${esc(p.id)}">立即维护</button>
          ${p.origin === 'overlay'
            ? `<button type="button" class="btn small ghost" data-action="restore-vendor" data-id="${esc(p.id)}">恢复内置</button>` : ''}
        </div>
      </div>
      ${vendorAccountsHtml(p.id)}
      ${modes || '<p class="sub-note">该厂家没有配置模式。</p>'}
    </div>`;
  }).join('');
}

// --- Account management (vendor page) -------------------------------------
// One vendor's management-plane AK/SK shared by several channels. Optional:
// a vendor with a single key can keep using the vendor-level credential slot.
function ensureAccounts() {
  if (!Array.isArray(state.config.accounts)) state.config.accounts = [];
  return state.config.accounts;
}

function providerCredEnvs(providerId) {
  const p = (state.providers || []).find((x) => x.id === providerId);
  const seen = new Map();
  Object.values((p && p.modes) || {}).forEach((m) => {
    (m.credential_envs || []).forEach((e) => {
      if (e && e.env && !seen.has(e.env)) seen.set(e.env, e);
    });
  });
  return Array.from(seen.values());
}

function vendorAccountsHtml(providerId) {
  const rows = accountsFor(providerId).map((a) => {
    const credCount = Object.keys(a.credentials || {}).length;
    return `<div class="vendor-account">
      <span class="acc-main"><strong>${esc(a.label || a.id)}</strong> <code>${esc(a.id)}</code>
        <span class="tag ${credCount ? 'active' : 'unknown'}">${credCount ? '凭据已配' : '无凭据'}</span>
        ${a.note ? `<small class="sub-note">${esc(a.note)}</small>` : ''}</span>
      <span class="chain-actions">
        <button type="button" class="icon" data-action="edit-account" data-id="${esc(a.id)}" data-provider="${esc(providerId)}">编辑</button>
        <button type="button" class="icon" data-action="delete-account" data-id="${esc(a.id)}" data-provider="${esc(providerId)}">删除</button>
      </span>
    </div>`;
  }).join('');
  return `<div class="vendor-accounts">
    <div class="vendor-accounts-head"><strong>账号档案</strong>
      <button type="button" class="btn small ghost" data-action="add-account" data-provider="${esc(providerId)}">+ 新增账号</button>
    </div>
    ${rows || '<p class="sub-note">未建档。同一 AK/SK 的多条业务线可共用一个账号；单 Key 厂家可跳过。</p>'}
  </div>`;
}

function openAccountEditor(providerId, accountId) {
  const p = (state.providers || []).find((x) => x.id === providerId)
    || { id: providerId, name: providerId };
  const existing = (state.config.accounts || []).find((a) => a && a.id === accountId) || null;
  const credInputs = providerCredEnvs(providerId).map((e) => {
    const prev = (existing && existing.credentials && existing.credentials[e.env]) || '';
    const masked = prev === '***';
    return `<div class="field"><label for="f-acc-${esc(e.env)}">${esc(e.label || e.env)}</label>
      ${secretInputHTML(`id="f-acc-${esc(e.env)}" data-acc-env="${esc(e.env)}"`,
        masked ? '' : prev, masked ? '已配置，留空保持不变' : e.env)}</div>`;
  }).join('');
  openModal(existing ? `编辑账号 · ${p.name || providerId}` : `新增账号 · ${p.name || providerId}`, `
    <form id="account-form"><div class="form-grid">
      ${field('账号 id', 'acc-id', existing ? existing.id : '', {
        placeholder: 'volc-main',
        hint: existing ? '账号 id 不可修改' : '字母开头，可含数字 / 下划线 / 横线，≤64 字符' })}
      ${field('显示名', 'acc-label', existing ? (existing.label || '') : (p.name || ''), {
        placeholder: '火山主账号' })}
      ${field('备注', 'acc-note', existing ? (existing.note || '') : '', {
        wide: true, placeholder: '可选' })}
      ${credInputs
        ? `<div class="field wide"><label>管理面凭据（AK/SK）</label>
            <div class="form-grid">${credInputs}</div>
            <small class="hint">只用于余量 / 套餐查询，不是数据面 API Key；保存后回显 ***。</small></div>`
        : '<p class="sub-note wide">该厂家不需要管理面凭据。</p>'}
    </div>
    <div class="test-row">
      <button type="button" class="btn ghost" data-account="test" ${credInputs ? '' : 'hidden'}>测试凭据</button>
      <small class="hint">用上方填写的 AK/SK 调一次厂家余额接口，验证是否有效；不保存、不计用量</small>
    </div>
    <div id="account-test-result" class="test-result" hidden></div>
    <div class="modal-foot">
      <button type="button" class="btn ghost" data-account="cancel">取消</button>
      <button type="button" class="btn primary" data-account="save">保存账号</button>
    </div></form>`);
  const f = $('account-form');
  if (existing) f.elements.namedItem('acc-id').disabled = true;
  $('modal').querySelector('[data-account="cancel"]').onclick = () => closeModal();
  f.querySelector('[data-account="test"]').onclick = () => testAccountCreds(providerId, existing);
  armDirtyGuard('account-form');
  $('modal').querySelector('[data-account="save"]').onclick = () => saveAccount(providerId, existing);
}

// Verify the typed management-plane AK/SK against the vendor's wallet
// endpoint. Untouched fields fall back to the stored value so an existing
// account can be re-checked without retyping; the backend answers with
// supported=False for vendors that have no such endpoint.
async function testAccountCreds(providerId, existing) {
  const f = $('account-form');
  const btn = f.querySelector('[data-account="test"]');
  const out = $('account-test-result');
  const prevCreds = (existing && existing.credentials) || {};
  const credentials = {};
  f.querySelectorAll('[data-acc-env]').forEach((inp) => {
    credentials[inp.dataset.accEnv] = inp.value.trim() || prevCreds[inp.dataset.accEnv] || '';
  });
  btn.disabled = true;
  out.hidden = false;
  out.textContent = '正在校验管理面凭据…';
  try {
    const r = await api('/api/accounts/test', {
      method: 'POST', body: { provider: providerId, credentials },
    });
    const ok = !!r.ok;
    out.innerHTML = `<div class="test-head ${ok ? 'ok' : 'bad'}">${ok ? '✓ 凭据有效' : '✗ 校验未通过'}</div>`
      + `<div class="test-detail">${esc(r.message || '')}</div>`;
  } catch (err) {
    out.innerHTML = `<div class="test-head bad">✗ 校验失败</div><div class="test-detail">${esc(err.message)}</div>`;
  } finally {
    btn.disabled = false;
  }
}

function saveAccount(providerId, existing) {
  const f = $('account-form');
  const v = (n) => String(f.elements.namedItem(n)?.value ?? '').trim();
  clearFieldErrors(f);
  const id = existing ? existing.id : v('acc-id');
  const idField = f.elements.namedItem('acc-id');
  if (!id) return failField(idField, '账号 id 不能为空');
  if (!/^[A-Za-z][A-Za-z0-9_-]{0,63}$/.test(id)) {
    return failField(idField, '账号 id 需字母开头，仅含字母 / 数字 / 下划线 / 横线，≤64 字符');
  }
  const accounts = ensureAccounts();
  if (!existing && accounts.some((a) => a && a.id === id)) {
    return failField(idField, `账号 ${id} 已存在`);
  }
  const envs = providerCredEnvs(providerId);
  const prevCreds = (existing && existing.credentials) || {};
  const creds = {};
  f.querySelectorAll('[data-acc-env]').forEach((inp) => {
    const env = inp.dataset.accEnv;
    const value = inp.value.trim();
    if (value) creds[env] = value;
    else if (prevCreds[env]) creds[env] = prevCreds[env];
  });
  if (!Object.keys(creds).length && envs.length) {
    return failField(f.querySelector('[data-acc-env]'), '至少填写一项管理面凭据（AK/SK）');
  }
  const entry = { id, provider: providerId, label: v('acc-label') || id };
  // Vendors without a management plane keep whatever credentials they had
  // (free-form escape hatch) instead of silently dropping them on edit.
  const finalCreds = envs.length ? creds : { ...prevCreds, ...creds };
  if (Object.keys(finalCreds).length) entry.credentials = finalCreds;
  const note = v('acc-note');
  if (note) entry.note = note;
  if (existing) Object.assign(existing, entry);
  else accounts.push(entry);
  markDirty();
  closeModal(true);
  renderVendors();
  renderChannels();
  toast(`账号 ${id} 已${existing ? '更新' : '新增'}`);
}

async function deleteAccount(accountId) {
  const refs = [];
  (state.config.channels || []).forEach((c) => {
    if (c && c.account === accountId) refs.push(`渠道「${c.name}」`);
  });
  ((state.subs && state.subs.subscriptions) || []).forEach((s) => {
    if (s && s.account_id === accountId) refs.push(`订阅「${s.plan || s.id}」`);
  });
  const msg = refs.length
    ? `以下对象正在引用该账号：${refs.join('、')}。删除后它们回退到渠道自带凭据，确认删除？`
    : '确认删除该账号？';
  if (!await askConfirm('删除账号', msg)) return;
  state.config.accounts = (state.config.accounts || []).filter((a) => a && a.id !== accountId);
  markDirty();
  renderVendors();
  renderChannels();
  toast(`账号 ${accountId} 已删除`);
}

async function maintainVendor(id) {
  try {
    const report = await api('/api/providers/maintain', {
      method: 'POST', body: id ? { id } : {},
    });
    const applied = (report.applied || []).length;
    const suggestions = (report.suggestions || []).length;
    const alerts = report.alerts || [];
    const mode = report.extraction === 'llm' ? 'LLM 提取' : '规则提取';
    let summary = applied ? `自动清理 ${applied} 项` : '无自动变更';
    if (suggestions) summary += `，${suggestions} 个新增候选待审核`;
    if (alerts.length) summary += `，警报 ${alerts.length} 条`;
    toast(`维护完成（${mode}）：` + summary, alerts.length ? 'warn' : 'ok');
    if (report.extraction !== 'llm') {
      toast('没有可用的 LLM 维护模型（未配置 maintenance_model 且队列空/探测失败），'
        + '本次为规则提取；可点「测试维护模型」探测免费模型', 'warn');
    }
    alerts.forEach((a) => toast(a.message, 'warn'));
    if (suggestions) toast('新增模型不会自动写入；请到「自维护」页逐项审核采纳', 'warn');
    await loadProviders();
    renderVendors();
  } catch (err) { toast(err.message, 'bad'); }
}

async function restoreVendor(id) {
  const p = (state.providers || []).find((x) => x.id === id);
  if (!(await askConfirm('恢复内置', `删除厂家「${p?.name || id}」的覆盖条目，恢复为内置注册表？`))) return;
  try {
    await api('/api/providers/' + encodeURIComponent(id), { method: 'DELETE' });
    await loadProviders();
    renderVendors();
    toast(`已恢复厂家 ${id} 为内置定义`);
  } catch (err) { toast(err.message, 'bad'); }
}

function vendorModeFieldset(index, modeKey, mode) {
  const m = mode || { label: '', protocol: 'openai', base_url: '', tier: '',
    docs_url: '', models_url: '', models: [] };
  const method = vendorFetchMethod(m);
  const opt = (v, cur, text) => `<option value="${v}" ${v === cur ? 'selected' : ''}>${text}</option>`;
  return `<fieldset class="vendor-mode-fieldset" data-index="${index}">
    <legend>模式 ${index + 1}
      <button type="button" class="btn small ghost" data-remove-mode="${index}">删除该模式</button>
    </legend>
    <div class="form-grid">
      <div class="field"><label for="f-mode-key-${index}">模式 key</label>
        <select id="f-mode-key-${index}" name="mode-key">
          ${VENDOR_MODE_KEYS.map((k) => opt(k, modeKey, k)).join('')}
        </select></div>
      ${field('显示名', `mode-label-${index}`, m.label, { placeholder: '如 coding 月度套餐' })}
      <div class="field"><label for="f-mode-protocol-${index}">协议</label>
        <select id="f-mode-protocol-${index}" name="mode-protocol">
          ${opt('openai', m.protocol, 'openai')}${opt('anthropic', m.protocol, 'anthropic')}
        </select></div>
      ${field('base_url', `mode-base-${index}`, m.base_url, { wide: true, placeholder: 'https://api.example.com/v1' })}
      <div class="field"><label for="f-mode-tier-${index}">档位</label>
        <select id="f-mode-tier-${index}" name="mode-tier">
          ${opt('', m.tier || '', '自动推断（按订阅）')}${opt('free', m.tier, '免费')}${opt('paid', m.tier, '收费')}
        </select></div>
      <div class="field"><label for="f-mode-method-${index}">获取方式</label>
        <select id="f-mode-method-${index}" name="mode-method">
          ${FETCH_METHOD_CHOICES.map(([v, text]) => opt(v, method, text)).join('')}
        </select></div>
      ${field('文档 URL（文档提取用）', `mode-docs-${index}`, m.docs_url || '', { wide: true, placeholder: 'https://docs.example.com/pricing' })}
      ${field('模型接口 URL（接口拉取用）', `mode-models-${index}`, m.models_url || '', { wide: true, placeholder: 'https://api.example.com/v1/models', hint: '同厂家已配置渠道时自动附带其 API Key；百炼类分页接口会自动翻页' })}
      ${field('模型清单（每行一个；新增候选需审核采纳，可信下架与污染清理除外）', `mode-model-list-${index}`, (m.models || []).join('\n'), { wide: true, textarea: true, rows: 4 })}
    </div>
  </fieldset>`;
}

const FETCH_METHOD_CHOICES = [
  ['docs', '文档提取（docs_url）'],
  ['api', '接口拉取（models_url）'],
  ['manual', '手动维护'],
];

function openVendorEditor(id) {
  const existing = id ? (state.providers || []).find((x) => x.id === id) : null;
  const draft = existing ? JSON.parse(JSON.stringify(existing)) : {
    id: '', name: '',
    modes: { payg: { label: '', protocol: 'openai', base_url: '', tier: '',
      docs_url: '', models_url: '', models: [] } },
  };
  const entries = Object.entries(draft.modes || {});
  openModal(existing ? '编辑厂家 · ' + (existing.name || id) : '新增厂家', `
    <form id="vendor-form">
      <div class="form-grid">
        ${field('厂家 id（小写字母、数字、连字符）', 'vendor-id', draft.id,
          { placeholder: 'zhipu', hint: '保存后不可修改' })}
        ${field('名称', 'vendor-name', draft.name, { placeholder: '智谱' })}
      </div>
      <div id="vendor-mode-list">${entries.map(([k, m], i) =>
        vendorModeFieldset(i, k, m)).join('')}</div>
      <div class="vendor-mode-foot">
        <button type="button" class="btn ghost" id="vendor-add-mode">+ 添加模式</button>
        <small class="hint">模式 key 限定 coding / agent / payg，每个厂家每种模式最多一个。</small>
      </div>
      <div class="modal-foot">
        <button type="button" class="btn ghost" id="vendor-cancel">取消</button>
        <button type="submit" class="btn primary">保存厂家</button>
      </div>
    </form>`);
  $('vendor-cancel').onclick = () => closeModal();
  armDirtyGuard('vendor-form');
  if (existing) $('f-vendor-id').disabled = true;  // id is immutable once saved

  const list = $('vendor-mode-list');
  const bindRemoveButtons = () => {
    list.querySelectorAll('button[data-remove-mode]').forEach((b) => {
      b.onclick = () => b.closest('.vendor-mode-fieldset').remove();
    });
  };
  $('vendor-add-mode').onclick = () => {
    const count = list.querySelectorAll('.vendor-mode-fieldset').length;
    if (count >= VENDOR_MODE_KEYS.length) return toast('每个厂家最多 ' + VENDOR_MODE_KEYS.length + ' 个模式', 'warn');
    list.insertAdjacentHTML('beforeend', vendorModeFieldset(count, 'coding', null));
    bindRemoveButtons();
  };
  bindRemoveButtons();

  $('vendor-form').onsubmit = async (e) => {
    e.preventDefault();
    clearFieldErrors($('vendor-form'));
    const vendorId = (existing ? existing.id : $('f-vendor-id').value.trim()).toLowerCase();
    const name = $('f-vendor-name').value.trim();
    if (!vendorId) return failField($('f-vendor-id'), '厂家 id 必填');
    if (!/^[a-z0-9-]+$/.test(vendorId)) return failField($('f-vendor-id'), '厂家 id 只能包含小写字母、数字和连字符');
    if (!name) return failField($('f-vendor-name'), '厂家名称必填');
    const modes = {};
    let bad = null;
    let badField = null;
    list.querySelectorAll('.vendor-mode-fieldset').forEach((fs) => {
      if (bad) return;
      const idx = fs.dataset.index;
      const q = (suffix) => (fs.querySelector(`[name="${suffix}-${idx}"]`)?.value ?? '').trim();
      const key = fs.querySelector('[name="mode-key"]').value;
      if (modes[key]) { bad = `模式 key 重复：${key}`; badField = fs.querySelector('[name="mode-key"]'); return; }
      const label = q('mode-label');
      const base = q('mode-base');
      if (!label) { bad = `模式 ${key} 的显示名必填`; badField = fs.querySelector(`[name="mode-label-${idx}"]`); return; }
      if (!base) { bad = `模式 ${key} 的 base_url 必填`; badField = fs.querySelector(`[name="mode-base-${idx}"]`); return; }
      const method = fs.querySelector('[name="mode-method"]').value;
      let docsUrl = q('mode-docs');
      let modelsUrl = q('mode-models');
      if (method === 'docs' && !docsUrl) { bad = `模式 ${key} 选择了文档提取但未填文档 URL`; badField = fs.querySelector(`[name="mode-docs-${idx}"]`); return; }
      if (method === 'api' && !modelsUrl) { bad = `模式 ${key} 选择了接口拉取但未填模型接口 URL`; badField = fs.querySelector(`[name="mode-models-${idx}"]`); return; }
      if (method === 'manual' && (docsUrl || modelsUrl)) {
        bad = `模式 ${key} 选择了手动维护但仍填了 URL，请改选获取方式或清空 URL`;
        badField = fs.querySelector('[name="mode-method"]');
        return;
      }
      if (method === 'manual') { docsUrl = ''; modelsUrl = ''; }
      modes[key] = {
        label,
        protocol: fs.querySelector('[name="mode-protocol"]').value,
        base_url: base,
        tier: fs.querySelector('[name="mode-tier"]').value,
        docs_url: docsUrl,
        models_url: modelsUrl,
        models: q('mode-model-list').split('\n').map((s) => s.trim()).filter(Boolean),
      };
    });
    if (bad) return failField(badField, bad);
    if (!Object.keys(modes).length) return toast('厂家至少需要配置一个模式', 'bad');
    // 校验全程同步执行（双击不可能在此窗口内重入），保存期间禁用提交按钮即可。
    const submitBtn = e.target.querySelector('button[type="submit"]');
    if (submitBtn) submitBtn.disabled = true;
    try {
      const result = await api('/api/providers', {
        method: 'POST', body: { id: vendorId, name, modes },
      });
      closeModal(true);
      await loadProviders();
      renderVendors();
      toast(`已保存厂家 ${result.provider?.name || vendorId}`);
    } catch (err) { toast(err.message, 'bad'); }
    finally { if (submitBtn) submitBtn.disabled = false; }
  };
}

// bars/sparkline 接受 { labels, ariaLabel }：labels 与 values 对齐，作为每个
// 数据点 SVG <title> 的悬停提示（「日期：数值」）；ariaLabel 描述整张图，
// 配合 role="img" 让读屏器能读出图表含义。
function bars(values, color, { labels = [], ariaLabel = '' } = {}) {
  const max = Math.max(...values, 1);
  const w = 560, h = 100, pad = 6;
  const width = (w - pad * 2) / Math.max(values.length, 1);
  return `<svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" role="img" aria-label="${esc(ariaLabel)}">
    <line x1="0" y1="${h - pad}" x2="${w}" y2="${h - pad}" stroke="rgba(255,255,255,.1)" />
    ${values.map((v, i) => {
      const barHeight = (v / max) * (h - pad * 2);
      const tip = labels[i] ? `<title>${esc(labels[i])}：${fmtNum(v)}</title>` : '';
      return `<rect x="${(pad + i * width + 1).toFixed(1)}" y="${(h - pad - barHeight).toFixed(1)}" width="${Math.max(width - 2, 1).toFixed(1)}" height="${barHeight.toFixed(1)}" rx="2" fill="${color}" opacity="0.75">${tip}</rect>`;
    }).join('')}
  </svg>`;
}

function sparkline(values, color, { labels = [], ariaLabel = '' } = {}) {
  const max = Math.max(...values, 1);
  const w = 560, h = 100, pad = 6;
  const step = values.length > 1 ? (w - pad * 2) / (values.length - 1) : 0;
  const points = values.map((v, i) =>
    `${(pad + i * step).toFixed(1)},${(h - pad - (v / max) * (h - pad * 2)).toFixed(1)}`).join(' ');
  const area = points
    ? `M ${pad},${h - pad} L ${points.replace(/ /g, ' L ')} L ${(pad + (values.length - 1) * step).toFixed(1)},${h - pad} Z`
    : '';
  // 折线本身没有可悬停的子元素：每个数据点铺一个透明圆点承接 <title>。
  const dots = values.map((v, i) => labels[i]
    ? `<circle cx="${(pad + i * step).toFixed(1)}" cy="${(h - pad - (v / max) * (h - pad * 2)).toFixed(1)}" r="4" fill="transparent" pointer-events="all"><title>${esc(labels[i])}：${fmtNum(v)}</title></circle>`
    : '').join('');
  return `<svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" role="img" aria-label="${esc(ariaLabel)}">
    <line x1="0" y1="${h - pad}" x2="${w}" y2="${h - pad}" stroke="rgba(255,255,255,.1)" />
    ${area ? `<path d="${area}" fill="${color}" opacity="0.12" />` : ''}
    ${points ? `<polyline points="${points}" fill="none" stroke="${color}" stroke-width="2" stroke-linejoin="round" />` : ''}
    ${dots}
  </svg>`;
}

async function loadUsage(range, day) {
  if (range) state.usageRange = range;
  if (day !== undefined) state.usageDay = day || null;
  markLoading('usage-models-body', 7);
  const dayQuery = state.usageDay
    ? '?day=' + encodeURIComponent(state.usageDay) : '';
  state.usage = await api('/api/usage/' + state.usageRange + dayQuery);
  document.querySelectorAll('.range-switch .btn').forEach((b) =>
    b.classList.toggle('active', Number(b.dataset.range) === state.usageRange));
  renderUsage();
}

// 按天筛选：选某一天后，趋势、渠道分布、缓存命中与模型用量都只统计该日；
// 传空清除筛选，恢复近 N 天范围。
function setUsageDay(day) {
  state.usageDay = day || null;
  const input = $('usage-day');
  if (input) input.value = day || '';
  rememberSelection('facet_usage_day', state.usageDay);
  loadUsage().catch((e) => toast(e.message, 'bad'));
}

function renderUsage() {
  const usage = state.usage;
  const el = $('chart-body');
  if (!usage || !usage.days || !usage.days.length) {
    el.innerHTML = '<div class="chart-empty">暂无用量数据，产生请求后会自动按天累计。</div>';
    return;
  }
  const requests = usage.days.map((d) => d.requests);
  const tokens = usage.days.map((d) => d.tokens);
  const usageLabels = usage.days.map((d) => d.date);
  const totalRequests = requests.reduce((a, b) => a + b, 0);
  const totalTokens = tokens.reduce((a, b) => a + b, 0);
  const distribution = (usage.channels || []).slice(0, 6);
  const largest = Math.max(...distribution.map((c) => c.requests), 1);
  const cacheRows = (usage.channels || []).filter((c) => c.input_tokens);
  const scopeLabel = usage.day ? `${usage.day} 当日` : `近 ${usage.range} 天`;
  const dayBanner = usage.day
    ? `<div class="sub-note" style="margin-bottom:10px">已按天筛选：<strong>${esc(usage.day)}</strong>（趋势、渠道分布、缓存命中与下方模型用量均只统计该日）
        <button type="button" class="btn small ghost" id="btn-clear-usage-day">清除筛选</button></div>`
    : '';
  el.innerHTML = `${dayBanner}
    <div class="chart-grid">
      <div class="chart-block"><h4>每日请求数（合计 ${totalRequests.toLocaleString()}）</h4>${bars(requests, '#5b9dff', { labels: usageLabels, ariaLabel: '每日请求数柱状图' })}</div>
      <div class="chart-block"><h4>每日 Tokens（合计 ${totalTokens.toLocaleString()}）</h4>${sparkline(tokens, '#8a6cff', { labels: usageLabels, ariaLabel: '每日 Tokens 折线图' })}</div>
    </div>
    <div class="chart-block" style="margin-top:14px">
      <h4>渠道用量分布（${scopeLabel}）</h4>
      ${distribution.length ? distribution.map((c) => `<div class="dist-row" data-goto-tab="channels" data-goto-channel="${esc(c.name)}" title="点按跳到渠道页查看「${esc(c.name)}」">
        <span>${esc(c.name)}</span>
        <div class="dist-bar"><span style="width:${(c.requests / largest * 100).toFixed(1)}%"></span></div>
        <span class="dist-value">${Number(c.requests).toLocaleString()} 次</span>
      </div>`).join('') : '<div class="chart-empty">暂无渠道用量</div>'}
    </div>
    <div class="chart-block" style="margin-top:14px">
      <h4>渠道缓存命中率（缓存输入 / 总输入，${scopeLabel}）</h4>
      ${cacheRows.length ? cacheRows.slice(0, 6).map((c) => {
        const rate = (c.cached_tokens / c.input_tokens * 100).toFixed(1);
        return `<div class="dist-row cache">
          <span>${esc(c.name)}</span>
          <div class="dist-bar"><span style="width:${rate}%"></span></div>
          <span class="dist-value">${rate}%（${fmtTok(c.cached_tokens)} / ${fmtTok(c.input_tokens)} tok）</span>
        </div>`;
      }).join('') : '<div class="chart-empty">上游未上报缓存字段（prompt_tokens_details.cached_tokens / cache_read_input_tokens），暂无数据</div>'}
    </div>
    <p class="hint">${esc(usage.note || '')}</p>`;
  const clearDay = $('btn-clear-usage-day');
  if (clearDay) clearDay.onclick = () => setUsageDay('');
  renderUsageModels(usage);
}

// Every (channel, model) pair seen in the usage window, free and paid alike.
// Tier comes from the backend: a manual per-model marking wins over the
// channel default, so a free channel can still host a paid model.
function renderUsageModels(usage) {
  const body = $('usage-models-body');
  const rows = (usage && usage.models) || [];
  const note = $('usage-models-note');
  if (!rows.length) {
    body.innerHTML = '<tr><td colspan="7" class="sub-note">暂无模型调用记录，产生请求后自动累计。</td></tr>';
    if (note) note.textContent = '按「渠道 × 模型」统计全部模型，含免费与收费';
    return;
  }
  const free = rows.filter((r) => r.tier === 'free').length;
  const paid = rows.filter((r) => r.tier === 'paid').length;
  if (note) {
    note.textContent = (usage.day ? `${usage.day} 当日` : `近 ${usage.range} 天`)
      + `共 ${rows.length} 个「渠道 × 模型」组合`
      + `（免费 ${free} · 收费 ${paid}`
      + (rows.length - free - paid > 0 ? ` · 未标注 ${rows.length - free - paid}` : '') + '）';
  }
  const query = (state.usageFilter || '').trim().toLowerCase();
  const filtered = query
    ? rows.filter((r) => (r.model + ' ' + r.channel).toLowerCase().includes(query))
    : rows;
  if (!filtered.length) {
    body.innerHTML = '<tr><td colspan="7" class="sub-note">没有匹配的模型。'
      + ' <button type="button" class="btn small ghost" data-clear-filter="usage-model-search">清除筛选</button></td></tr>';
    return;
  }
  let sorted = filtered;
  const sort = state.sort.usageModels;
  if (sort) {
    const ex = {
      requests: (r) => Number(r.requests || 0),
      tokens: (r) => Number(r.tokens || 0),
      last_used: (r) => (r.last_used || null),
    }[sort.key];
    if (ex) sorted = [...filtered].sort(cmpBy(sort, ex));
  }
  markSorted(body.closest('table'), sort);
  body.innerHTML = sorted.map((r) => {
    const cacheRate = r.input_tokens
      ? `${(r.cached_tokens / r.input_tokens * 100).toFixed(1)}%`
        + ` <span class="sub-note">(${Number(r.cached_tokens).toLocaleString()} / ${Number(r.input_tokens).toLocaleString()})</span>`
      : '<span class="sub-note">上游未上报</span>';
    const last = r.last_used
      ? new Date(r.last_used * 1000).toLocaleString() : '—';
    return `<tr>
      <td><code>${esc(r.model)}</code></td>
      <td>${r.channel ? `<a href="javascript:void(0)" data-goto-tab="channels" data-goto-channel="${esc(r.channel)}">${esc(r.channel)}</a>` : ''}</td>
      <td>${tierBadge(r.tier) || '<span class="sub-note">未标注</span>'}</td>
      <td class="num">${Number(r.requests).toLocaleString()} / ${Number(r.failed).toLocaleString()}</td>
      <td class="num">${Number(r.tokens || 0).toLocaleString()}</td>
      <td>${cacheRate}</td>
      <td>${last}</td>
    </tr>`;
  }).join('');
}

async function loadNotifications() {
  markLoading('notify-history');
  state.notify = await api('/api/notifications');
  renderNotifications();
}

// ---------------------------------------------------------------- members
// Per-member usage only; the keys themselves live on the "API Keys" page.

async function loadMembers(range) {
  if (range) state.memberRange = range;
  markLoading('member-usage-body', 6);
  const usage = await api('/api/usage/users/' + state.memberRange);
  state.memberUsage = usage;
  document.querySelectorAll('[data-member-range]').forEach((b) =>
    b.classList.toggle('active', Number(b.dataset.memberRange) === state.memberRange));
  const note = $('member-usage-note');
  if (note) note.textContent = `按成员 key 归属统计最近 ${state.memberRange} 天用量；不带 key 的调用记入「所有人」`;
  renderMemberUsage(usage);
}

// Monthly cost sharing: each linked subscription's fee is split across
// members by their share of the channel's usage (see build_member_costs).
async function loadMemberCost(month) {
  const q = month ? '/' + encodeURIComponent(month) : '';
  markLoading('member-cost-body', 5);
  renderMemberCost(await api('/api/report/members' + q));
}

function costText(cost) {
  return Object.entries(cost || {})
    .map(([code, amount]) => `${code} ${Number(amount).toFixed(2)}`).join(' / ');
}

function renderMemberCost(data) {
  if (!data) return;
  const totals = data.currency_totals || {};
  const allocated = data.allocated || {};
  const unallocated = data.unallocated || {};
  $('member-cost-note').textContent = `${data.month} · ${data.active_days} 天有用量 · ${data.note}`;
  const unlinkedHint = (data.unlinked || []).length
    ? `（${data.unlinked.length} 个订阅未关联渠道）` : '';
  $('member-cost-summary').innerHTML = [
    ['订阅月费合计', costText(totals) || '—'],
    ['已分摊到成员', costText(allocated) || '—'],
    ['未分摊' + unlinkedHint, costText(unallocated) || '—'],
    ['有用量成员', (data.users || []).length],
  ].map(([label, value]) =>
    `<div class="metric"><div class="label">${esc(String(label))}</div><div class="value">${esc(String(value))}</div></div>`).join('');
  const body = $('member-cost-body');
  const rows = data.users || [];
  if (!rows.length) {
    body.innerHTML = '<tr><td colspan="5" class="sub-note">本月还没有按成员的用量记录。成员开始用各自的 key 调用后这里会自动出分摊。</td></tr>';
    return;
  }
  body.innerHTML = rows.map((r) => {
    const detail = (r.channels || []).map((c) => {
      const fee = costText(c.cost);
      return fee ? `${esc(c.name)} · ${fee}` : `${esc(c.name)} · 未关联订阅`;
    }).join('<br>') || '<span class="sub-note">—</span>';
    return `<tr>
      <td>${esc(r.name || '匿名')}</td>
      <td>${Number(r.requests || 0).toLocaleString()}</td>
      <td>${Number(r.tokens || 0).toLocaleString()}</td>
      <td><strong>${costText(r.cost) || '—'}</strong></td>
      <td class="sub-note">${detail}</td>
    </tr>`;
  }).join('');
}

async function loadApiKeys() {
  markLoading('api-keys-body', 6);
  state.keysPayload = await api('/api/keys');
  renderApiKeys(state.keysPayload);
}

// Per-member caps: label + field pairs shared by the summary and the dialog.
const LIMIT_FIELDS = [
  ['rpm', '每分钟请求上限 (rpm)'],
  ['daily_requests', '每日请求数上限'],
  ['daily_tokens', '每日 token 上限'],
  ['monthly_requests', '每月请求数上限'],
  ['monthly_tokens', '每月 token 上限'],
];

function quotaSummary(limits) {
  if (!limits) return '未设限';
  const parts = [];
  if (limits.rpm) parts.push(limits.rpm + ' rpm');
  if (limits.daily_requests) parts.push(fmtNum(limits.daily_requests) + ' 次/日');
  if (limits.daily_tokens) parts.push(fmtTok(limits.daily_tokens) + ' tok/日');
  if (limits.monthly_requests) parts.push(fmtNum(limits.monthly_requests) + ' 次/月');
  if (limits.monthly_tokens) parts.push(fmtTok(limits.monthly_tokens) + ' tok/月');
  return parts.length ? parts.join(' · ') : '未设限';
}

// Today's caps with used/limit; month/rpm caps ride along as a suffix since
// the console only tracks "today" per member.
function quotaProgress(row) {
  const limits = row.limits || {};
  const used = row.today || {};
  const parts = [];
  if (limits.daily_requests) {
    parts.push(`${fmtNum(used.requests || 0)} / ${fmtNum(limits.daily_requests)} 次`);
  }
  if (limits.daily_tokens) {
    parts.push(`${fmtTok(used.tokens || 0)} / ${fmtTok(limits.daily_tokens)} tok`);
  }
  const extras = [];
  if (limits.monthly_requests) extras.push(fmtNum(limits.monthly_requests) + ' 次/月');
  if (limits.monthly_tokens) extras.push(fmtTok(limits.monthly_tokens) + ' tok/月');
  if (limits.rpm) extras.push(limits.rpm + ' rpm');
  if (!parts.length && !extras.length) return '未设限';
  if (!parts.length) parts.push('今日不限');
  return parts.join(' · ') + (extras.length ? `（${extras.join(' · ')}）` : '');
}

function channelMix(channels) {
  const entries = Object.entries(channels || {});
  if (!entries.length) return '—';
  entries.sort((a, b) => (b[1].requests || 0) - (a[1].requests || 0));
  const top = entries.slice(0, 3).map(([name]) => esc(name));
  const rest = entries.length - top.length;
  return top.join('、') + (rest > 0 ? ` +${rest}` : '');
}

// Five numeric inputs; empty/0 clears a cap. Mirrors askText's overlay so
// embedded webviews (no native dialogs) keep working.
function editQuota(record) {
  if (!record) return;
  const limits = record.limits || {};
  const wrap = document.createElement('div');
  wrap.className = 'modal-backdrop ask-backdrop';
  wrap.innerHTML = `<div class="modal ask-modal" role="dialog" aria-modal="true">
    <div class="modal-head"><h2>成员配额 — ${esc(record.name)}</h2></div>
    <p class="hint ask-message">留空或填 0 表示不限制；保存后立即生效，只影响推理调用。</p>
    ${LIMIT_FIELDS.map(([field, label]) => `<div class="field">
      <label>${esc(label)}</label>
      <input type="number" min="0" step="1" data-limit="${field}" value="${limits[field] || ''}">
    </div>`).join('')}
    <div class="modal-foot">
      <button type="button" class="btn ghost" data-ask="cancel">取消</button>
      <button type="button" class="btn primary" data-ask="ok">保存</button>
    </div>
  </div>`;
  document.body.appendChild(wrap);
  const close = () => {
    document.removeEventListener('keydown', onKey, true);
    wrap.remove();
  };
  const onKey = (e) => {
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); }
  };
  document.addEventListener('keydown', onKey, true);
  wrap.querySelector('[data-ask="cancel"]').onclick = close;
  wrap.querySelector('[data-ask="ok"]').onclick = async () => {
    const limits = {};
    wrap.querySelectorAll('[data-limit]').forEach((input) => {
      const value = Number(input.value || 0);
      if (value > 0) limits[input.dataset.limit] = value;
    });
    try {
      await api('/api/keys/limits', { method: 'POST', body: { key: record.key, limits } });
      close();
      toast('配额已保存');
      loadApiKeys().catch(() => {});
    } catch (e) { toast(e.message, 'bad'); }
  };
  const first = wrap.querySelector('[data-limit]');
  if (first) first.focus();
}

// Rotate one member key in place: a fresh secret replaces the old one while
// the name, quota block and enabled state stay untouched. The new value is
// shown exactly once — the store never displays it again.
async function rotateKey(oldKey) {
  const ok = await askConfirm('轮换成员 Key',
    '为这个 Key 签发新密钥？旧密钥立即失效，名字与配额保留；使用旧密钥的工具需要更新为新值。');
  if (!ok) return;
  try {
    const fresh = await api('/api/keys/rotate', { method: 'POST', body: { key: oldKey } });
    loadApiKeys().catch(() => {});
    await askText({
      title: '新 Key 已生效',
      message: `「${fresh.name}」的新密钥只显示这一次，请立即复制并更新到使用它的工具：`,
      value: fresh.key,
      confirmText: '我已保存',
    });
  } catch (e) { toast(e.message, 'bad'); }
}

function renderApiKeys(payload) {
  const master = (payload && payload.master) || '';
  const enabled = payload ? payload.master_enabled !== false : true;
  const masterEl = $('master-key-value');
  // Masked until the user clicks 显示; copying never needs the reveal.
  masterEl.textContent = master
    ? (state.masterRevealed ? master : maskedText())
    : '未设置（当前网关不校验主密钥）';
  masterEl.dataset.copy = master;
  masterEl.dataset.enabled = enabled && master ? '1' : '0';
  masterEl.onclick = () => { if (master) copyText(master); };
  const revealMaster = $('btn-reveal-master');
  revealMaster.hidden = !master;
  revealMaster.textContent = state.masterRevealed ? '隐藏' : '显示';
  revealMaster.onclick = () => {
    state.masterRevealed = !state.masterRevealed;
    renderApiKeys(payload);
  };

  const statusEl = $('master-key-status');
  const toggleEl = $('btn-toggle-master');
  if (!master) {
    statusEl.textContent = '未设置';
    statusEl.className = 'tag unknown';
    toggleEl.textContent = '暂停主密钥';
    toggleEl.disabled = true;
  } else if (enabled) {
    statusEl.textContent = '启用';
    statusEl.className = 'tag active';
    toggleEl.textContent = '暂停主密钥';
    toggleEl.disabled = false;
  } else {
    statusEl.textContent = '已暂停';
    statusEl.className = 'tag unknown';
    toggleEl.textContent = '启用主密钥';
    toggleEl.disabled = false;
  }

  const rows = (payload && payload.keys) || [];
  // Revealed keys survive a re-render (pause/enable reloads the list); a
  // fresh page load always starts masked again.
  if (!(state.keysRevealed instanceof Set)) state.keysRevealed = new Set();
  const kw = (state.keysFilter || '').trim().toLowerCase();
  const shown = rows.filter((r) => !kw
    || `${r.name || ''} ${r.key || ''}`.toLowerCase().includes(kw));
  const body = $('api-keys-body');
  if (!rows.length) {
    body.innerHTML = '<tr><td colspan="6" class="sub-note">还没有 API Key。点右上角「生成新 Key」即可签发。</td></tr>';
    return;
  }
  if (!shown.length) {
    body.innerHTML = `<tr><td colspan="6" class="sub-note">没有匹配「${esc(kw)}」的 Key <button type="button" class="btn small ghost" data-clear-filter="keys-search">清除筛选</button></td></tr>`;
    return;
  }
  body.innerHTML = shown.map((r) => {
    const when = r.created ? new Date(r.created * 1000).toLocaleString() : '—';
    const active = r.enabled !== false;
    const revealed = state.keysRevealed.has(r.key);
    return `<tr>
      <td>${esc(r.name)}</td>
      <td><code data-copy="${esc(r.key)}" title="点击复制">${esc(revealed ? r.key : maskedText())}</code></td>
      <td>${active ? '<span class="tag active">启用</span>' : '<span class="tag unknown">已暂停</span>'}</td>
      <td>${esc(quotaSummary(r.limits))}</td>
      <td>${when}</td>
      <td><button class="btn small ghost" data-reveal="${esc(r.key)}" title="显示或隐藏">${revealed ? '隐藏' : '显示'}</button>
        ${active
        ? `<button class="btn small ghost" data-pause="${esc(r.key)}">暂停</button>`
        : `<button class="btn small" data-enable="${esc(r.key)}">启用</button>`}
        <button class="btn small ghost" data-rotate="${esc(r.key)}">轮换</button>
        <button class="btn small ghost" data-quota="${esc(r.key)}">配额</button>
        <button class="btn small ghost" data-delete="${esc(r.key)}">删除</button></td>
    </tr>`;
  }).join('');
  body.querySelectorAll('[data-copy]').forEach((el) => {
    el.onclick = () => copyText(el.dataset.copy);
  });
  body.querySelectorAll('[data-reveal]').forEach((button) => {
    button.onclick = () => {
      const k = button.dataset.reveal;
      if (state.keysRevealed.has(k)) state.keysRevealed.delete(k);
      else state.keysRevealed.add(k);
      renderApiKeys(payload);
    };
  });
  body.querySelectorAll('[data-rotate]').forEach((button) => {
    button.onclick = () => rotateKey(button.dataset.rotate);
  });
  body.querySelectorAll('[data-quota]').forEach((button) => {
    button.onclick = () => editQuota(rows.find((r) => r.key === button.dataset.quota));
  });
  const bindAction = (selector, datasetKey, path, doneText, confirmText) => {
    body.querySelectorAll(selector).forEach((button) => {
      button.onclick = async () => {
        if (confirmText && !(await askConfirm('确认操作', confirmText))) return;
        try {
          await api(path, { method: 'POST', body: { key: button.dataset[datasetKey] } });
          toast(doneText);
          loadApiKeys().catch(() => {});
        } catch (e) { toast(e.message, 'bad'); }
      };
    });
  };
  bindAction('[data-pause]', 'pause', '/api/keys/pause', '已暂停', '暂停后该 Key 立即失效，可随时重新启用，确定？');
  bindAction('[data-enable]', 'enable', '/api/keys/enable', '已启用');
  bindAction('[data-delete]', 'delete', '/api/keys/delete', '已删除', '删除后不可恢复，确定删除这个 Key？');
}

function renderMemberUsage(usage) {
  const body = $('member-usage-body');
  const rows = (usage && usage.users) || [];
  if (!rows.length) {
    body.innerHTML = '<tr><td colspan="6" class="sub-note">暂无按人统计。成员开始用各自的 key 调用后自动累计。</td></tr>';
    return;
  }
  let sorted = rows;
  const sort = state.sort.members;
  if (sort) {
    const ex = {
      requests: (r) => Number(r.requests || 0),
      tokens: (r) => Number(r.tokens || 0),
    }[sort.key];
    if (ex) sorted = [...rows].sort(cmpBy(sort, ex));
  }
  markSorted(body.closest('table'), sort);
  body.innerHTML = sorted.map((r) => {
    const rate = r.requests ? ((r.requests - r.failed) / r.requests * 100).toFixed(1) + '%' : '—';
    const spike = r.spike
      ? '<span class="tag warn" title="今日请求数达到 10 次以上且为此前日均的 3 倍">突增</span>'
      : '';
    const paused = r.enabled === false ? '<span class="tag unknown">已暂停</span>' : '';
    return `<tr>
      <td>${esc(r.name || '匿名')} ${spike} ${paused}</td>
      <td class="num">${Number(r.requests).toLocaleString()} / ${Number(r.failed).toLocaleString()}</td>
      <td class="num">${Number(r.tokens || 0).toLocaleString()}</td>
      <td>${rate}</td>
      <td>${esc(quotaProgress(r))}</td>
      <td>${channelMix(r.channels)}</td>
    </tr>`;
  }).join('');
}

// CSV mirrors of the two tables above. Export respects the on-screen
// filters (model search box) so what the user sees is what lands in the file.
function exportUsageModels() {
  const rows = (state.usage && state.usage.models) || [];
  if (!rows.length) { toast('暂无模型用量数据可导出', 'warn'); return; }
  const query = (state.usageFilter || '').trim().toLowerCase();
  const filtered = query
    ? rows.filter((r) => (r.model + ' ' + r.channel).toLowerCase().includes(query))
    : rows;
  if (!filtered.length) { toast('没有匹配当前筛选的模型', 'warn'); return; }
  const header = ['模型', '渠道', '类型', '请求数', '失败数', 'Tokens',
    '缓存命中输入', '总输入', '缓存命中率', '最近调用'];
  const body = filtered.map((r) => [
    r.model, r.channel,
    r.tier === 'free' ? '免费' : r.tier === 'paid' ? '收费' : '未标注',
    r.requests, r.failed, r.tokens || 0,
    r.input_tokens ? r.cached_tokens : '',
    r.input_tokens || '',
    r.input_tokens ? (r.cached_tokens / r.input_tokens * 100).toFixed(1) + '%' : '',
    r.last_used ? new Date(r.last_used * 1000).toLocaleString() : '',
  ]);
  downloadCsv(`facet-model-usage-${todayStamp()}.csv`, header, body);
  toast(`已导出 ${filtered.length} 行模型用量`);
}

function exportMemberUsage() {
  const rows = (state.memberUsage && state.memberUsage.users) || [];
  if (!rows.length) { toast('暂无成员用量数据可导出', 'warn'); return; }
  const header = ['成员', '请求数', '失败数', 'Tokens', '成功率', '今日请求', '主要渠道'];
  const body = rows.map((r) => [
    r.name || '匿名', r.requests, r.failed, r.tokens || 0,
    r.requests ? ((r.requests - r.failed) / r.requests * 100).toFixed(1) + '%' : '',
    (r.today && r.today.requests) || 0,
    Object.entries(r.channels || {}).sort((a, b) => b[1].requests - a[1].requests)
      .slice(0, 3).map(([name, ch]) => `${name}(${ch.requests})`).join(' / '),
  ]);
  downloadCsv(`facet-member-usage-${todayStamp()}.csv`, header, body);
  toast(`已导出 ${rows.length} 行成员用量`);
}

// 请求日志导出：导出当前已取回（上限 500 条）且按筛选条件过滤后的记录。
function exportRequests() {
  const entries = (state.requests && state.requests.entries) || [];
  if (!entries.length) { toast('暂无请求记录可导出', 'warn'); return; }
  const filtered = filterRequestEntries(entries);
  if (!filtered.length) { toast('当前筛选条件下没有可导出的记录', 'warn'); return; }
  const header = ['时间', '模型', '调度模式', 'API 形态', '调度原因', '渠道', '线上模型',
    '计费形态', '结果', 'HTTP 状态', '尝试次数', '耗时(ms)', 'Tokens', '缓存 Tokens', '输入 Tokens'];
  const body = filtered.map((e) => {
    const at = logTime(e.ts);
    return [
      at.date ? `${at.date} ${at.time}` : at.time,
      e.model || '', e.mode || '', e.api || '', reasonText(e.reason),
      e.channel || '', e.wire_model || '',
      BILLING_LABELS[e.billing] || e.billing || '',
      REQUEST_STATUS_LABELS[e.status] || e.status || '',
      e.http_status ?? '', e.attempt ?? 0, e.ms ?? 0, e.tokens ?? 0,
      e.cached_tokens ?? '', e.input_tokens ?? '',
    ];
  });
  downloadCsv(`facet-requests-${todayStamp()}.csv`, header, body);
  toast(`已导出 ${filtered.length} 条请求记录`);
}

function renderNotifications() {
  const data = state.notify;
  if (!data) return;
  const settings = data.settings || {};
  $('set-block').checked = settings.block_expired_channels !== false;
  $('set-notify').checked = !!settings.notify_enabled;
  $('set-webhook').value = settings.webhook_url || '';
  $('set-interval').value = settings.interval_minutes || 60;
  const tag = $('notify-state');
  tag.textContent = data.enabled ? '已启用' : '未启用';
  tag.className = 'tag ' + (data.enabled ? 'active' : 'unknown');
  const history = data.history || [];
  let text = history.length
    ? '最近推送：<br>' + history.slice(0, 5).map((item) =>
      `${esc(item.at)} · ${esc(item.title)} · ${item.ok ? '成功' : '失败 ' + esc(item.error)}`).join('<br>')
    : (data.last_error ? '上次错误：' + esc(data.last_error) : '尚无推送记录');
  if (data.pending && data.pending.length) text += `<br>当前待提醒 ${data.pending.length} 条`;
  $('notify-history').innerHTML = text;
}

function currentSettings() {
  return {
    block_expired_channels: $('set-block').checked,
    notify_enabled: $('set-notify').checked,
    webhook_url: $('set-webhook').value.trim(),
    interval_minutes: Number($('set-interval').value || 60),
  };
}

async function saveSettings(withTest, submitBtn) {
  if (submitBtn) submitBtn.disabled = true;
  try {
    await api('/api/notifications', {
      method: 'POST', body: { settings: currentSettings(), test: !!withTest },
    });
    await loadNotifications();
    await loadState();
    await loadSubscriptions();
    toast(withTest ? '设置已保存，测试消息已发送' : '设置已保存');
  } catch (err) { toast(err.message, 'bad'); }
  finally { if (submitBtn) submitBtn.disabled = false; }
}

async function checkNotifications() {
  try {
    const result = await api('/api/notifications/check', { method: 'POST' });
    await loadNotifications();
    toast(`检查完成，新推送 ${result.sent || 0} 条`);
  } catch (err) { toast(err.message, 'bad'); }
}

// ---- 消息页：中心服务同步消息中心（设计 3.7.1） ----

const MESSAGE_KINDS = {
  vendor_new: '新厂家渠道',
  channel_update: '渠道更新',
  preset_modified: '预置模板已改动',
  offline: '厂家下线',
  update: '新版本可用',
  notice: '通知',
  channel_new: '新增付费形态',
  free_policy_changed: '免费政策变化',
};

async function loadMessages() {
  const data = await api('/api/messages');
  state.messages = data;
  renderMessages();
  renderMessagesSettings(data);
}

function msgTime(iso) {
  // 消息时间戳：优先发布时间（中心下发），退回本地落库时间；显示为本地时间
  if (!iso) return '';
  const d = new Date(iso);
  if (isNaN(d.getTime())) return String(iso).slice(0, 19).replace('T', ' ');
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} `
    + `${p(d.getHours())}:${p(d.getMinutes())}`;
}

function renderMessages() {
  const box = $('messages-list');
  if (!box) return;
  const data = state.messages;
  if (!data) { box.innerHTML = '<p class="hint">加载中…</p>'; return; }
  if (data.enabled === false) {
    box.innerHTML = '<p class="hint">中心客户端未启用（网关以无配置文件方式运行）。</p>';
    return;
  }
  const items = data.items || [];
  const sync = data.status || {};
  const unread = items.filter((i) => i.unread).length;
  $('messages-sync').innerHTML = `
    <div class="kv"><span>同步状态</span><b>${
      sync.ok === null || sync.ok === undefined ? '尚未同步'
        : (sync.ok ? '正常' : '失败')}</b></div>
    <div class="kv"><span>上次同步</span><b>${
      sync.last_sync_at ? esc(sync.last_sync_at) : '—'}</b></div>
    <div class="kv"><span>上次错误</span><b>${
      sync.error ? esc(sync.error) : '无'}</b></div>
    <div class="kv"><span>归档消息</span><b>${data.archive_count || 0} 条</b></div>`;
  if (!items.length) {
    box.innerHTML = '<p class="hint">暂无消息：一切正常，或新消息还没同步到（每 6 小时一次，可用「立即同步」手动触发）。</p>';
  } else {
    box.innerHTML = items.map((item) => `
      <div class="msg-item ${item.unread ? 'unread' : ''}">
        <div class="msg-head">
          <b>${esc(MESSAGE_KINDS[item.kind] || item.kind)}</b>
          <span class="msg-time" title="发布时间">${msgTime(item.published_at || item.created_at)}</span>
          <span class="tag ${item.unread ? 'active' : ''}">${item.unread ? '未读' : '已读'}</span>
          ${item.withdrawn ? '<span class="tag withdrawn" title="' + esc(item.withdrawn_reason || '') + '">已撤回</span>' : ''}
        </div>
        <div class="msg-body">${esc(item.summary || '')}</div>
        ${item.actionable ? `<div class="msg-actions">
          ${item.kind === 'vendor_new' ? '<button class="btn small" data-msg-action="apply" data-msg-id="' + esc(item.id) + '">添加渠道</button>' : ''}
          ${item.kind === 'preset_modified' ? '<button class="btn small" data-msg-action="apply" data-msg-id="' + esc(item.id) + '">采用新模板</button>' : ''}
          ${item.kind === 'channel_update' ? '<button class="btn small" data-msg-action="goto-channels" data-msg-id="' + esc(item.id) + '">查看渠道</button>' : ''}
          ${item.kind === 'channel_new' || item.kind === 'free_policy_changed' ? '<button class="btn small" data-msg-action="goto-channels" data-msg-id="' + esc(item.id) + '">查看渠道</button>' : ''}
          ${item.kind === 'offline' ? '<button class="btn small" data-msg-action="apply" data-msg-id="' + esc(item.id) + '">标记已读</button>' : ''}
          ${item.kind === 'update' ? (item.deploy_kind === 'windows'
            ? '<button class="btn small" data-msg-action="download" data-msg-id="' + esc(item.id) + '">下载安装包</button>'
            : '<button class="btn small" data-msg-action="open-release" data-msg-id="' + esc(item.id) + '" data-url="' + esc((item.action && item.action.url) || '') + '">查看发布页</button>') : ''}
          <button class="btn small ghost" data-msg-action="dismiss" data-msg-id="' + esc(item.id) + '">忽略</button>
        </div>` : ''}
      </div>`).join('');
    if (!box.dataset.bound) {
      box.dataset.bound = 'yes';
      box.addEventListener('click', async (event) => {
        const btn = event.target.closest('[data-msg-action]');
        if (!btn) return;
        const id = btn.dataset.msgId;
        const action = btn.dataset.msgAction;
        if (action === 'goto-channels') { switchPage('channels'); return; }
        try {
          if (action === 'apply') {
            await api('/api/messages/apply', { method: 'POST', body: { id } });
            toast('已处理');
          } else if (action === 'download') {
            const result = await api('/api/center/installer');
            if (!result.verified) {
              toast(result.error || '安装包未通过签名校验，拒绝下载', 'bad');
            } else {
              window.open(result.url, '_blank');
              toast('签名已验，开始下载');
            }
          } else if (action === 'open-release') {
            const url = btn.dataset.url;
            if (url) window.open(url, '_blank');
            else toast('发布页地址未知', 'bad');
          } else if (action === 'dismiss') {
            await api('/api/messages/dismiss', { method: 'POST', body: { id } });
            toast('已忽略');
          }
          await loadMessages();
        } catch (err) { toast(err.message, 'bad'); }
      });
    }
  }
  const badge = $('messages-badge');
  if (badge) { badge.hidden = unread === 0; badge.textContent = unread; }
}

function renderMessagesSettings(data) {
  const box = $('messages-settings');
  if (!box) return;
  const settings = (data && data.settings) || {};
  const boolFields = [
    ['enabled', '启用中心同步（默认开启）'],
    ['sync_registry', '同步注册表（新厂家/额度/下线）'],
    ['push_intel', '接收情报推送'],
    ['check_updates', '检查新版本'],
    ['report_anonymous', '上报匿名统计（版本/渠道数/模型数）'],
    ['report_actions', '上报使用行动计数'],
    ['report_diagnostics', '上报诊断信息'],
    ['notice_ack', '已阅读隐私声明'],
  ];
  box.innerHTML = `
    <div class="kv"><span>中心地址</span><input id="center-url" class="filter-input"
      value="${esc(settings.url || '')}" placeholder="https://api.aifacet.cn"></div>
    <div class="kv"><span>签名公钥（高级，一般留空用内置）</span><input id="center-key" class="filter-input"
      value="${esc(settings.public_key || '')}" placeholder="留空使用内置公钥"></div>
    <div class="center-toggle-group">
      ${boolFields.map(([key, label]) => `
        <label class="check center-toggle" title="${esc(label)}">
          <input type="checkbox" data-center-setting="${key}" ${settings[key] ? 'checked' : ''}>${esc(label)}
        </label>`).join('')}
    </div>
    <div class="actions" style="margin-top:10px">
      <button class="btn small" id="btn-save-center-settings">保存设置</button>
    </div>`;
  const save = $('btn-save-center-settings');
  if (save && !save.dataset.bound) {
    save.dataset.bound = 'yes';
    save.addEventListener('click', async () => {
      const body = { url: $('center-url').value.trim(), public_key: $('center-key').value.trim() };
      for (const input of box.querySelectorAll('[data-center-setting]')) {
        body[input.dataset.centerSetting] = input.checked;
      }
      try {
        const result = await api('/api/center/settings', { method: 'POST', body });
        if (result.errors && result.errors.length) {
          toast('部分选项无效，已回退默认：' + result.errors.join('；'), 'bad');
        } else {
          toast('中心设置已保存');
        }
        await loadMessages();
      } catch (err) { toast(err.message, 'bad'); }
    });
  }
}

// ---- 模型接入：名字落点可视化、链内展开、最近请求联动 ----

const FREE_CHANNEL_MACRO = '$free';
const REQUEST_LABELS = {
  ok: '成功', upstream_error: '上游错误', network_error: '网络错误',
  no_candidate: '无可用渠道', rejected: '模型被拒绝', local: '本地估算',
  cooldown: '额度冷却',
};

// Machine-readable reason codes written by the relay/failover loop; shown in
// the 请求日志 reason column. Unknown values fall through to the raw code.
const REASON_LABELS = {
  bad_request: '请求格式被上游拒绝',
  relay_error: '转发响应时出错',
  transient_internal: '内部错误',
  transient_network: '网络异常',
  daily_quota_reset: '日额度用尽，等待重置',
  http_404_not_found: '模型不存在（404）',
  local_token_estimate: '本地令牌估算',
  'upstream-quota-exhausted': '上游额度已用尽',
  'quota-preempted': '上游额度用尽，预占切换',
};
const reasonText = (r) => REASON_LABELS[r] || r || '';

function requestTag(status) {
  const cls = status === 'ok' || status === 'local' ? 'active'
    : (status === 'upstream_error' || status === 'network_error' || status === 'rejected')
      ? 'expired' : 'unknown';
  return `<span class="tag ${cls}">${esc(REQUEST_LABELS[status] || status || '—')}</span>`;
}

// Cooldown countdown for display: 95 -> "1分35秒".
function fmtDur(seconds) {
  const s = Math.max(1, Math.round(seconds));
  if (s < 60) return s + '秒';
  const m = Math.floor(s / 60);
  if (m < 60) return m + '分' + (s % 60 ? (s % 60) + '秒' : '');
  const h = Math.floor(m / 60);
  return h + '小时' + (m % 60 ? (m % 60) + '分' : '');
}

// Mirror of the server-side "$free" route macro: every enabled tier="free"
// channel speaking the route's protocol joins the chain unless named already.
// The console cannot re-derive tier from subscriptions, so the channel's raw
// config tier is the closest available approximation.
function expandedChain(route) {
  const raw = (route && route.channels) || [];
  const listed = raw.filter((x) => x && x !== FREE_CHANNEL_MACRO);
  const out = listed.map((name) => ({ name, viaMacro: false }));
  if (!raw.includes(FREE_CHANNEL_MACRO)) return out;
  (state.config.channels || []).forEach((c) => {
    if (c.protocol !== route.protocol) return;
    if (c.tier !== 'free' || c.enabled === false) return;
    if (listed.includes(c.name)) return;
    out.push({ name: c.name, viaMacro: true });
  });
  return out;
}

function channelEntry(name) {
  return (state.config.channels || []).find((c) => c.name === name);
}

function channelSnap(name) {
  return (state.snapshot?.channels || []).find((c) => c.name === name);
}

// The channel's auto target lives inside the models mapping — /api/config
// exposes no top-level `auto` field, so reading ch.auto always yields
// undefined and made every chain look like it had no ready landing spot.
function channelAuto(ch) {
  return (ch && (ch.models || {}).auto) || '';
}

function modelStateOf(exposed) {
  return (state.snapshot?.model_states || []).find((m) => m.model === exposed);
}

// Health of one (channel, wire model) pair. Cooldowns are tracked per wire
// model (ChannelState.model_cooldown_until), channel cooling above that.
function pairStatus(ch, snap, wire) {
  if (ch.enabled === false) return { cls: 'off', text: '已停用' };
  if (snap && snap.cooling) return { cls: 'warn', text: '渠道冷却 ' + fmtDur(snap.cooling_seconds || 0) };
  const cd = snap && snap.model_cooldowns ? snap.model_cooldowns[wire] : 0;
  if (cd > 0) return { cls: 'warn', text: '模型冷却 ' + fmtDur(cd) };
  return { cls: 'active', text: '可用' };
}

function pairReady(ch, snap, wire) {
  return !!ch && ch.enabled !== false && !!wire
    && !(snap && (snap.cooling || (snap.model_cooldowns && snap.model_cooldowns[wire] > 0)));
}

// Where the next request for this brand lands right now: first ready channel
// in the chain, dispatched to its auto model.
function currentLanding(route) {
  if (!route) return { cls: 'off', text: '链不存在' };
  const nodes = expandedChain(route);
  if (!nodes.length) return { cls: 'off', text: '链为空' };
  for (const node of nodes) {
    const ch = channelEntry(node.name);
    const snap = channelSnap(node.name);
    const auto = channelAuto(ch);
    if (pairReady(ch, snap, auto)) {
      return { cls: 'active', text: node.name + ' · ' + auto };
    }
  }
  return { cls: 'warn', text: '链内暂无可用落点' };
}

// Expandable detail under a brand row: one node per chain channel, listing
// its auto mapping and every explicit model pair with live health.
function chainDetail(route) {
  const nodes = expandedChain(route);
  if (!nodes.length) {
    return '<div class="chain-node"><div class="chain-node-head">链为空</div></div>';
  }
  return nodes.map((node, i) => {
    const ch = channelEntry(node.name);
    const snap = channelSnap(node.name);
    const dead = !ch || ch.enabled === false;
    const pairs = [];
    const auto = channelAuto(ch);
    if (auto) {
      const st = pairStatus(ch, snap, auto);
      pairs.push(`<li><span class="tag mixed">auto</span><code>${esc(auto)}</code><span class="tag ${st.cls}">${esc(st.text)}</span></li>`);
    }
    Object.entries((ch && ch.models) || {}).forEach(([exposed, wire]) => {
      if (exposed === 'auto' || exposed === '*') return;
      const st = pairStatus(ch, snap, wire);
      const ms = modelStateOf(exposed);
      const label = ms ? `<span class="tag ${STATUS_CLASS[ms.status] || ''}">${esc(ms.label)}</span>` : '';
      pairs.push(`<li><code>${esc(exposed)}</code><span class="sub-note">→</span><code>${esc(wire)}</code>${label}<span class="tag ${st.cls}">${esc(st.text)}</span></li>`);
    });
    const head = `<div class="chain-node-head"><span class="order">${i + 1}</span><strong>${esc(node.name)}</strong>`
      + (node.viaMacro ? '<span class="tag mixed">$free</span>' : '')
      + (ch ? `<span class="sub-note">${esc(ch.protocol || '')}</span>` : '<span class="tag off">未定义</span>')
      + (dead ? '<span class="tag off">已停用</span>' : '')
      + (snap && snap.cooling ? `<span class="tag warn">渠道冷却 ${esc(fmtDur(snap.cooling_seconds || 0))}</span>` : '')
      + '</div>';
    const body = pairs.length ? pairs.join('') : '<li class="sub-note">该渠道没有声明任何模型映射</li>';
    return `<div class="chain-node">${head}<ul class="chain-models">${body}</ul></div>`;
  }).join('');
}

// Expanded panels survive re-renders (typing in the policy box or a state
// refresh re-renders rows); keyed by brand name, not row index.
function brandPanelState(name) {
  if (!state.brandPanels) state.brandPanels = {};
  return state.brandPanels[name] || (state.brandPanels[name] = { chain: false, recent: false });
}

function brandRouteOf(name) {
  const chain = ((state.config.models || {}).branded || {})[name];
  return (state.config.routes || []).find((r) => r.name === chain) || null;
}

function brandRecentHtml(name) {
  const entries = (state.recentEntries || []).filter((e) => e.model === name).slice(0, 8);
  if (!entries.length) {
    return '<ul class="recent-requests"><li class="sub-note">最近 200 条请求里没有这个模型名的调用</li></ul>';
  }
  return '<ul class="recent-requests">' + entries.map((e) => {
    const at = logTime(e.ts);
    const dest = e.channel
      ? esc(e.channel) + (e.wire_model ? ' <span class="sub-note">·</span> ' + esc(e.wire_model) : '')
      : '—';
    const cached = Number(e.cached_tokens || 0);
    const cacheNote = cached ? ` · 缓存 ${fmtTok(cached)}` : '';
    return `<li><span class="sub-note">${esc(at.date)} ${esc(at.time)}</span>${requestTag(e.status)}`
      + `<span>${dest}</span><span class="sub-note">${esc(e.mode || '')} · ${esc(e.tokens ?? 0)} tok${cacheNote} · ${esc(e.ms ?? 0)} ms</span></li>`;
  }).join('') + '</ul>';
}

function renderBrandList() {
  if (!state.config) return;
  const branded = (state.config.models && state.config.models.branded) || {};
  const names = Object.keys(branded);
  $('brand-list').innerHTML = names.length ? names.map((name) => {
    const st = brandPanelState(name);
    const route = brandRouteOf(name);
    // embeddings 不走路由链：链为空是设计而非故障，落点由采集目录决定。
    const landing = (branded[name] === 'embedding' && route && !expandedChain(route).length)
      ? { cls: 'active', text: '采集驱动' }
      : currentLanding(route);
    const embCatalog = state.snapshot?.embedding_catalog || {};
    const embCount = Object.keys(embCatalog).length;
    const embTag = branded[name] === 'embedding'
      ? `<span class="tag mixed" title="embeddings 后端不按路由链选渠道，按各渠道采集到的模型目录自动发现（显式 models 映射优先），漂移守卫保证向量空间不静默切换">向量采集 ${embCount} 渠道</span>`
      : '';
    const chainBody = st.chain ? chainDetail(route) : '';
    const recentBody = st.recent ? brandRecentHtml(name) : '';
    return `<div class="model-row brand-block">
      <div class="brand-head">
        <code>${esc(name)}</code>
        <span class="sub-note">→ ${esc(branded[name])} 链 · 内部调度</span>
        ${route ? `<span class="tag ${landing.cls}" title="按当前健康度推断的下一个落点">${esc(landing.text)}</span>`
          : '<span class="tag off">链不存在</span>'}
        ${embTag}
        <span class="brand-actions">
          <button class="btn small ghost" data-copy="${esc(name)}">复制</button>
          <button class="btn small ghost" data-chain-toggle="${esc(name)}">${st.chain ? '收起链内' : '链内模型'}</button>
          <button class="btn small ghost" data-recent-toggle="${esc(name)}">${st.recent ? '收起日志' : '最近请求'}</button>
        </span>
      </div>
      <div class="brand-panel chain" ${st.chain ? '' : 'hidden'}>${chainBody}</div>
      <div class="brand-panel recent" ${st.recent ? '' : 'hidden'}>${recentBody}</div>
    </div>`;
  }).join('') : '<div class="chart-empty">还没有自有模型名</div>';
}

function toggleChain(button) {
  const name = button.dataset.chainToggle;
  const st = brandPanelState(name);
  st.chain = !st.chain;
  const row = button.closest('.model-row');
  const panel = row && row.querySelector('.brand-panel.chain');
  if (!panel) return;
  if (st.chain) panel.innerHTML = chainDetail(brandRouteOf(name));
  panel.hidden = !st.chain;
  button.textContent = st.chain ? '收起链内' : '链内模型';
}

async function toggleRecent(button) {
  const name = button.dataset.recentToggle;
  const st = brandPanelState(name);
  st.recent = !st.recent;
  const row = button.closest('.model-row');
  const panel = row && row.querySelector('.brand-panel.recent');
  if (!panel) return;
  button.textContent = st.recent ? '收起日志' : '最近请求';
  if (!st.recent) { panel.hidden = true; return; }
  panel.hidden = false;
  if (!state.recentEntries) {
    panel.innerHTML = '<ul class="recent-requests"><li class="sub-note">加载中…</li></ul>';
    try {
      state.recentEntries = (await api('/api/requests/200')).entries || [];
    } catch (err) {
      panel.innerHTML = `<ul class="recent-requests"><li class="sub-note">加载失败：${esc(err.message)}</li></ul>`;
      return;
    }
  }
  panel.innerHTML = brandRecentHtml(name);
}

// Longer audit tail for the models page: powers both the per-brand "最近请求"
// panels and the fallback hint below the policy editor.
async function refreshModelInsights() {
  const data = await api('/api/requests/200');
  state.recentEntries = data.entries || [];
  renderBrandList();
  renderFallbackHint();
}

function renderFallbackHint() {
  const box = $('fallback-hint');
  if (!box) return;
  const fallbacks = (state.recentEntries || []).filter((e) => e.mode === 'fallback');
  if (!fallbacks.length) { box.hidden = true; box.innerHTML = ''; return; }
  const names = [...new Set(fallbacks.map((e) => e.model).filter(Boolean))];
  box.hidden = false;
  box.innerHTML = `最近 ${fallbacks.length} 次请求是未知模型名走了兜底调度（${esc(names.slice(0, 6).join('、'))}${names.length > 6 ? ' 等' : ''}）。如果是固定使用的名字，建议在上面固化为自有模型名；明细见 `
    + '<button class="btn small ghost" data-goto-tab="requests">请求日志</button>。';
}

const STATUS_CLASS = { free_ok: 'free', free_exhausted: 'warn', paid_only: 'paid', available: 'mixed', no_channel: 'off' };

function renderExactModels() {
  const filter = state.modelStatusFilter || 'all';
  const rows = (state.snapshot?.model_states || [])
    .filter((row) => filter === 'all' || row.status === filter)
    .map((row) => {
      const tag = `<span class="tag ${STATUS_CLASS[row.status] || ''}">${esc(row.label)}</span>`;
      const detail = row.channels.map((ch) => {
        const flag = ch.enabled === false ? '（已停用）' : (ch.cooling ? '（冷却中）' : '');
        return `${esc(ch.name)}${flag}${scoreBadge(ch.score)}`;
      }).join('、');
      return `<div class="model-row"><code>${esc(row.model)}</code>${tag}<span class="sub-note">${detail || '无可用渠道'}</span></div>`;
    });
  $('exact-models').innerHTML = rows.length
    ? rows.join('') : '<div class="chart-empty">还没有显式模型映射，任意名字都会内部调度</div>';
}

// Ready-to-paste per-tool snippets. The gateway base URL is the console's
// origin; the key is never echoed, so "<API Key>" stays a placeholder.
const ACCESS_TOOLS = {
  'claude-code': (model, base) => [
    '# Claude Code（settings.json 的 env 段，或系统环境变量）',
    'ANTHROPIC_BASE_URL=' + base,
    'ANTHROPIC_AUTH_TOKEN=<API Key>',
    'ANTHROPIC_MODEL=' + model,
    'ANTHROPIC_SMALL_FAST_MODEL=' + model,
  ].join('\n'),
  'codex': (model, base) => [
    '# ~/.codex/config.toml',
    'model = "' + model + '"',
    'model_provider = "facet"',
    '',
    '[model_providers.facet]',
    'name = "Facet"',
    'base_url = "' + base + '/v1"',
    'wire_api = "chat"',
    'env_key = "PLANROUTER_API_KEY"',
    '',
    '# 另在环境变量中设置：',
    '# export PLANROUTER_API_KEY=<API Key>',
  ].join('\n'),
  'cline': (model, base) => [
    'Cline / VS Code 插件设置（API Provider 选 OpenAI Compatible）：',
    'Base URL: ' + base + '/v1',
    'API Key:  <API Key>',
    'Model ID: ' + model,
  ].join('\n'),
  'dsh': (model, base) => [
    '# ~/.dsh/profiles/<profile>/cordis.patch.yml（顶层 YAML 数组）',
    '- id: agent-default-model',
    '  config:',
    '    provider: facet',
    '    model: ' + model,
    '- id: llm-pi-ai',
    '  config:',
    '    providers:',
    '      facet:',
    '        apiKeyEnv: ROUTER_API_KEY',
    '        api: openai-completions',
    '        baseURL: ' + base + '/v1',
    '        compat:',
    '          supportsDeveloperRole: false',
    '          maxTokensField: max_tokens',
    '        models:',
    '          - id: ' + model,
    '',
    '# 另在环境变量中设置 ROUTER_API_KEY=<API Key>',
    '# 建 profile：dsh --profile facet-web --from-default-profile web',
  ].join('\n'),
  'trae': (model, base) => [
    'Trae（设置 → AI/LLM → 添加提供方，类型选 OpenAI/Custom Model）：',
    'API Base: ' + base + '/v1',
    'API Key:  <API Key>',
    '模型名:   ' + model,
    '',
    '# 注意：Agent 模式依赖 tool calling，免费上游模型可能报 400，',
    '# 此时换支持函数调用的模型或走付费渠道。',
  ].join('\n'),
  'opencode': (model, base) => [
    '// opencode.json（项目根目录，或 ~/.config/opencode/opencode.json）',
    JSON.stringify({
      '$schema': 'https://opencode.ai/config.json',
      'providers': {
        'facet': {
          'name': 'Facet',
          'env': ['ROUTER_API_KEY'],
          'package': '@opencode/ai/providers/openai-compatible',
          'settings': { 'baseURL': base + '/v1' },
          'models': { [model]: { 'name': model } },
        },
      },
    }, null, 2),
    '// 另设置环境变量 ROUTER_API_KEY=<API Key>，会话内 /models 选择模型',
  ].join('\n'),
  'codebuddy': (model, base) => [
    '// ~/.codebuddy/models.json（用户级）或项目根 .codebuddy/models.json（项目级）',
    JSON.stringify({
      'models': [{
        'id': model,
        'name': model + ' (Facet)',
        'vendor': 'Custom',
        'url': base + '/v1',
        'apiKey': '<API Key>',
        'supportsToolCall': true,
      }],
      'availableModels': [model],
    }, null, 2),
    '// 启动：codebuddy --model ' + model + '，或会话内 /model 切换',
  ].join('\n'),
  'openai': (model, base) => [
    'base_url = "' + base + '/v1"',
    'api_key  = "<API Key>"',
    'model    = "' + model + '"',
  ].join('\n'),
  'anthropic': (model, base) => [
    'base_url = "' + base + '"   # Anthropic 协议用根路径（/v1/messages）',
    'api_key  = "<API Key>"      # x-api-key 请求头',
    'model    = "' + model + '"',
  ].join('\n'),
};

function renderAccessSnippet() {
  const box = $('access-snippet');
  if (!box) return;
  const tool = $('access-tool').value;
  const model = $('access-model').value || 'auto';
  const build = ACCESS_TOOLS[tool] || ACCESS_TOOLS.openai;
  box.value = build(model, location.origin);
}

function fillAccessModels() {
  const sel = $('access-model');
  if (!sel) return;
  const names = Object.keys(((state.config.models || {}).branded) || {});
  const prev = sel.value;
  sel.innerHTML = (names.length ? names : ['auto'])
    .map((n) => `<option value="${esc(n)}">${esc(n)}</option>`).join('');
  if (names.includes(prev)) sel.value = prev;
}

function renderModels() {
  const p = state.config.models || {};
  $('set-branded').value = Object.entries(p.branded || {})
    .map(([name, hint]) => name + '=' + hint).join('\n');
  $('set-fallback').checked = p.fallback_unknown === true;
  $('set-fallback-route').value = p.fallback_route || 'default';
  renderIntentConfig();
  renderPolicyErrors([]);
  renderExactModels();
  loadIntentStats().catch(() => {});
}

function renderIntentRules() {
  const box = $('intent-rules');
  if (!box) return;
  const rules = state.config.models.intent.rules || [];
  const routeNames = [...new Set((state.config.routes || []).map((r) => r.name))];
  box.innerHTML = rules.map((rule, i) => `<div class="intent-rule-row" data-index="${i}">
    <input class="intent-name" data-field="name" value="${esc(rule.name || '')}" placeholder="例如：编写或修复测试" aria-label="意图描述">
    <select class="intent-route" data-field="route" aria-label="目标路由链">
      ${routeNames.map((name) => `<option value="${esc(name)}" ${rule.route === name ? 'selected' : ''}>${esc(name)}</option>`).join('')}
    </select>
    <input class="intent-min" data-field="min_tokens" type="number" min="0" value="${Number(rule.min_tokens) || 0}" title="最小输入 token（0=不限）" aria-label="最小 token">
    <span class="sub-note">~</span>
    <input class="intent-max" data-field="max_tokens" type="number" min="0" value="${Number(rule.max_tokens) || 0}" title="最大输入 token（0=不限）" aria-label="最大 token">
    <button class="btn small ghost intent-remove" type="button" data-index="${i}" aria-label="删除意图">删除</button>
  </div>`).join('');
}

function renderIntentConfig() {
  const it = state.config.models.intent;
  $('intent-mode').value = it.mode;
  $('intent-classifier').value = it.classifier;
  $('intent-timeout').value = it.timeout;
  $('intent-confidence').value = it.min_confidence;
  $('intent-global-budget').value = it.daily_global_budget;
  $('intent-member-budget').value = it.daily_member_budget;
  $('intent-short-chars').value = it.short_chars;
  $('intent-cache-minutes').value = it.cache_minutes;
  $('intent-prompt').value = it.prompt;
  renderIntentRules();
}

function readIntentConfig(errors) {
  const num = (id, label, min, max, integer = false) => {
    const raw = $(id).value.trim();
    const value = raw === '' ? 0 : Number(raw);
    if (!Number.isFinite(value) || value < min || value > max || (integer && !Number.isInteger(value))) {
      errors.push(`${label}必须是 ${min}~${max} 之间的${integer ? '整数' : '数字'}`);
    }
    return value;
  };
  const rules = [];
  document.querySelectorAll('#intent-rules .intent-rule-row').forEach((row, i) => {
    const name = row.querySelector('[data-field="name"]').value.trim();
    const route = row.querySelector('[data-field="route"]').value;
    const minTokens = Number(row.querySelector('[data-field="min_tokens"]').value) || 0;
    const maxTokens = Number(row.querySelector('[data-field="max_tokens"]').value) || 0;
    if (!name) errors.push(`意图规则第 ${i + 1} 行描述不能为空`);
    if (!route) errors.push(`意图规则第 ${i + 1} 行必须选择路由链`);
    if (minTokens < 0 || maxTokens < 0 || (maxTokens && maxTokens < minTokens)) {
      errors.push(`意图规则第 ${i + 1} 行 token 区间不合法`);
    }
    rules.push({ name, route, min_tokens: minTokens, max_tokens: maxTokens });
  });
  const mode = $('intent-mode').value;
  const classifier = $('intent-classifier').value.trim();
  if (mode !== 'off' && !classifier) errors.push('启用 shadow/on 前必须填写分类器模型名');
  return {
    mode, classifier,
    timeout: num('intent-timeout', '分类超时', 1, 15),
    min_confidence: num('intent-confidence', '最低置信度', 0, 1),
    cache_minutes: num('intent-cache-minutes', '缓存分钟', 0, 1440, true),
    session_hours: state.config.models.intent.session_hours,
    short_chars: num('intent-short-chars', '短追问字数', 0, 4000, true),
    daily_global_budget: num('intent-global-budget', '全局日预算', 0, 1000000, true),
    daily_member_budget: num('intent-member-budget', '成员日预算', 0, 1000000, true),
    prompt: $('intent-prompt').value.trim(),
    rules,
  };
}

async function loadIntentStats() {
  const box = $('intent-stats');
  if (!box || !$('panel-models') || !$('panel-models').classList.contains('active')) return;
  const s = await api('/api/intent/stats');
  const statuses = Object.entries(s.statuses || {})
    .map(([key, value]) => `${esc(key)} ${value}`).join(' · ') || '暂无分类';
  box.innerHTML = `<span>今日分类调用 <b>${Number(s.today_calls) || 0}</b>${s.global_budget ? ` / ${s.global_budget}` : ''}</span>
    <span>总评估 <b>${Number(s.total) || 0}</b></span>
    <span>复用 <b>${Number(s.reused) || 0}</b></span>
    <span>p50 <b>${Number(s.p50_ms) || 0}ms</b></span>
    <span>p95 <b>${Number(s.p95_ms) || 0}ms</b></span>
    <span>熔断 <b>${s.circuit_open ? '是' : '否'}</b></span>
    <div class="intent-status-line">${statuses}</div>`;
}

function renderPolicyErrors(errors) {
  const box = $('policy-errors');
  if (!box) return;
  if (!errors.length) { box.hidden = true; box.innerHTML = ''; return; }
  box.hidden = false;
  box.innerHTML = errors.map((e) => `<div>${esc(e)}</div>`).join('');
}

// Strict "name=route" parsing for the policy box: unlike the old free-form
// parser, a line without "=" is an error, not a silent "default" mapping.
function parseBrandedLines(text, errors) {
  const out = {};
  text.split('\n').forEach((line, idx) => {
    const s = line.trim();
    if (!s) return;
    const i = s.indexOf('=');
    const name = i > 0 ? s.slice(0, i).trim() : '';
    const chain = i > 0 ? s.slice(i + 1).trim() : '';
    if (!name || !chain) {
      errors.push(`第 ${idx + 1} 行「${s}」格式应为：模型名=路由链名`);
      return;
    }
    if (out[name] && out[name] !== chain) {
      errors.push(`模型名「${name}」重复定义（${out[name]} / ${chain}）`);
    }
    out[name] = chain;
  });
  return out;
}

function syncModelPolicy() {
  const errors = [];
  const branded = parseBrandedLines($('set-branded').value, errors);
  const routeNames = new Set((state.config.routes || []).map((r) => r.name));
  Object.entries(branded).forEach(([name, chain]) => {
    if (!routeNames.has(chain)) {
      errors.push(`模型名「${name}」指向的链「${chain}」不存在（现有：${[...routeNames].join('、') || '无'}）`);
    }
  });
  const fallbackOn = $('set-fallback').checked;
  const fallbackRoute = $('set-fallback-route').value.trim() || 'default';
  if (fallbackOn && !routeNames.has(fallbackRoute)) {
    errors.push(`未知名字默认走的链「${fallbackRoute}」不存在（现有：${[...routeNames].join('、') || '无'}）`);
  }
  const intent = readIntentConfig(errors);
  intent.rules.forEach((rule, i) => {
    if (!routeNames.has(rule.route)) {
      errors.push(`意图规则第 ${i + 1} 条指向的链「${rule.route}」不存在`);
    }
  });
  renderPolicyErrors(errors);
  if (errors.length) { renderBrandList(); return; }
  state.config.models = {
    branded, fallback_unknown: fallbackOn, fallback_route: fallbackRoute, intent,
  };
  markDirty();
  renderBrandList();
}

$('set-branded').addEventListener('input', syncModelPolicy);
$('model-status-filter').addEventListener('click', (e) => {
  const button = e.target.closest('button[data-status]');
  if (!button) return;
  state.modelStatusFilter = button.dataset.status;
  $('model-status-filter').querySelectorAll('button')
    .forEach((b) => b.classList.toggle('active', b === button));
  renderExactModels();
});
$('set-fallback-route').addEventListener('input', syncModelPolicy);
$('set-fallback').addEventListener('change', syncModelPolicy);
['intent-mode', 'intent-classifier', 'intent-timeout', 'intent-confidence',
  'intent-global-budget', 'intent-member-budget', 'intent-short-chars',
  'intent-cache-minutes', 'intent-prompt'].forEach((id) => {
  $(id).addEventListener('input', syncModelPolicy);
  $(id).addEventListener('change', syncModelPolicy);
});
$('intent-rules').addEventListener('input', (e) => {
  if (e.target.matches('input, select')) syncModelPolicy();
});
$('intent-rules').addEventListener('change', (e) => {
  if (e.target.matches('select')) syncModelPolicy();
});
$('intent-rules').addEventListener('click', (e) => {
  const button = e.target.closest('.intent-remove');
  if (!button) return;
  // 直接删除当前 DOM 行，再统一从所有行读取；避免存在未通过校验的新行时
  // state 尚未更新，按旧数组下标删错行。
  button.closest('.intent-rule-row')?.remove();
  syncModelPolicy();
});
$('btn-intent-add-rule').addEventListener('click', () => {
  syncModelPolicy();
  state.config.models.intent.rules.push({
    name: '', route: 'default', min_tokens: 0, max_tokens: 0,
  });
  renderIntentRules();
  syncModelPolicy();
});
$('access-tool').addEventListener('change', renderAccessSnippet);
$('access-model').addEventListener('change', renderAccessSnippet);

// 接入信息页（一处拿全：地址 / 密钥 / 模型名 / 示例）。
$('btn-refresh-access').addEventListener('click', () => loadAccessPage().catch((e) => toast(e.message, 'bad')));
$('btn-copy-access-all').addEventListener('click', async () => {
  await loadAccessPage().catch(() => {});
  copyText(buildAccessSummary());
});
$('access-example-protocol').addEventListener('change', renderAccessExample);
$('access-example-lang').addEventListener('change', renderAccessExample);
$('access-example-model').addEventListener('change', renderAccessExample);
$('btn-copy-access-example').addEventListener('click', () => copyText($('access-example').value));
$('access-endpoints').addEventListener('click', (e) => {
  const btn = e.target.closest('button[data-access-copy]');
  if (btn) copyText(btn.dataset.accessCopy);
});
$('btn-copy-access').addEventListener('click', () => copyText($('access-snippet').value));
$('brand-list').addEventListener('click', (e) => {
  const chain = e.target.closest('button[data-chain-toggle]');
  if (chain) { toggleChain(chain); return; }
  const recent = e.target.closest('button[data-recent-toggle]');
  if (recent) { toggleRecent(recent); return; }
  const button = e.target.closest('button[data-copy]');
  if (button) copyText(button.dataset.copy);
});

// opts.silent：后台轮询路径——跳过首载「加载中」，且用户忙（弹窗/选区/
// 焦点在表格里）时跳过本轮重绘，下一轮自动补上。手动刷新、筛选变化、
// 切页入口不传 silent，始终渲染。
async function loadRequests(opts = {}) {
  if (!opts.silent) markLoading('requests-body', 9);
  const channel = state.requestFilter.channel;
  const qs = channel ? `?channel=${encodeURIComponent(channel)}` : '';
  state.requests = await api(`/api/requests/${state.requestsLimit}${qs}`);
  if (opts.silent && pollRenderBlocked($('requests-body'))) return;
  renderRequests();
  refreshModelInsights().catch(() => {});
}

// The audit log stores UTC ("2026-11-10T04:39:54Z"). Show it in the browser's
// local timezone; keep the date on a second line only when it is not today.
function logTime(ts) {
  const d = new Date(ts);
  if (!ts || Number.isNaN(d.getTime())) return { time: '—', date: '' };
  const now = new Date();
  const sameDay = d.getFullYear() === now.getFullYear()
    && d.getMonth() === now.getMonth() && d.getDate() === now.getDate();
  return {
    time: d.toLocaleTimeString('zh-CN', { hour12: false }),
    date: sameDay ? '' : `${d.getMonth() + 1}-${d.getDate()}`,
  };
}

// 渠道下拉跟随取回的记录重建；当前筛选值即使本轮没有记录也保留，
// 让用户改筛选时不被静默重置。
function renderChannelFilter(entries) {
  const sel = $('requests-channel-filter');
  const current = state.requestFilter.channel;
  const names = [...new Set(entries.map((e) => e.channel).filter(Boolean))].sort();
  if (current && !names.includes(current)) names.unshift(current);
  sel.innerHTML = '<option value="">全部渠道</option>'
    + names.map((n) => `<option value="${esc(n)}"${n === current ? ' selected' : ''}>${esc(n)}</option>`).join('');
}

// 请求结果的人话标签：表格与 CSV 导出共用。
const REQUEST_STATUS_LABELS = {
  ok: '成功', upstream_error: '上游错误', network_error: '网络错误',
  no_candidate: '无可用渠道', rejected: '模型被拒绝', local: '本地估算',
  cooldown: '额度冷却',
};

// 请求日志的窗口内筛选（status/range/query；channel 已由后端跨归档筛选）。
// 渲染与 CSV 导出共用同一套条件。
function filterRequestEntries(entries) {
  const f = state.requestFilter;
  return entries.filter((e) => {
    if (f.status && e.status !== f.status) return false;
    if (f.range !== 'all') {
      const ts = new Date(e.ts).getTime();
      if (!isFinite(ts)) return false;
      const spans = { '1h': 3600e3, '24h': 24 * 3600e3, '7d': 7 * 24 * 3600e3 };
      if (Date.now() - ts > (spans[f.range] || 0)) return false;
    }
    if (f.query) {
      const hay = `${e.model || ''} ${e.channel || ''} ${e.wire_model || ''} ${e.route || ''}`.toLowerCase();
      if (!hay.includes(f.query.toLowerCase())) return false;
    }
    return true;
  });
}

function renderRequests() {
  const data = state.requests;
  const tbody = $('requests-body');
  renderChannelFilter((data && data.entries) || []);
  if (!data || !data.entries || !data.entries.length) {
    tbody.innerHTML = '<tr><td colspan="9" class="sub-note">还没有请求记录，发起一次调用后会显示每次转发的结果。</td></tr>';
    $('requests-note').textContent = (data && data.note) || '请求审计未启用';
    return;
  }
  const f = state.requestFilter;
  const entries = filterRequestEntries(data.entries);
  if (!entries.length) {
    tbody.innerHTML = '<tr><td colspan="9" class="sub-note">没有符合筛选条件的请求。'
      + ' <button type="button" class="btn small ghost" data-clear-filter="requests-query">清除筛选</button></td></tr>';
    $('requests-note').textContent = `${data.note} · 共 ${data.entries.length} 条，筛选后 0 条 · ${(data.size / 1024).toFixed(1)} KB`;
    return;
  }
  $('requests-note').textContent = `${data.note} · 共 ${data.entries.length} 条，筛选后 ${entries.length} 条 · ${(data.size / 1024).toFixed(1)} KB · 点击行查看详情`;
  const labels = REQUEST_STATUS_LABELS;
  tbody.innerHTML = entries.map((e, i) => {
    const cls = e.status === 'ok' || e.status === 'local' ? 'active'
      : (e.status === 'upstream_error' || e.status === 'network_error' || e.status === 'rejected') ? 'expired' : 'unknown';
    const at = logTime(e.ts);
    return `<tr data-rid="${esc(e.rid || '')}" data-idx="${i}" style="cursor:pointer" title="点击查看详情与排障建议">
      <td>${esc(at.time)}${at.date ? `<br><span class="sub-note">${esc(at.date)}</span>` : ''}</td>
      <td><code>${esc(e.model || '—')}</code></td>
      <td>${esc(e.mode || '—')}<br><span class="sub-note">${esc(e.api || '')} ${esc(reasonText(e.reason))}</span></td>
      <td>${esc(e.channel || '—')}${e.billing && BILLING_LABELS[e.billing] ? ` <span class="tag">${BILLING_LABELS[e.billing]}</span>` : ''}<br><span class="sub-note">${esc(e.wire_model || '')}</span></td>
      <td><span class="tag ${cls}">${esc(labels[e.status] || e.status || '—')}</span><br><span class="sub-note">${esc(e.http_status ?? '')}</span></td>
      <td>${esc(e.attempt ?? 0)}</td>
      <td>${esc(e.ms ?? 0)} ms</td>
      <td>${esc(e.tokens ?? 0)}</td>
      <td>${cacheCell(e)}</td>
    </tr>`;
  }).join('');
}

// Prompt-cache hits per request. Upstream reports differ (OpenAI
// prompt_tokens_details.cached_tokens, Anthropic cache_read_input_tokens,
// DeepSeek prompt_cache_hit_tokens) but the audit already stores the
// normalized pair; entries from before this field existed show "—".
function cacheCell(e) {
  const cached = Number(e.cached_tokens || 0);
  const input = Number(e.input_tokens || 0);
  if (!cached && !input) return '<span class="sub-note">—</span>';
  if (!input) return '<span class="sub-note">未上报输入</span>';
  const rate = (cached / input * 100).toFixed(1);
  return `${rate}%<br><span class="sub-note">${Number(cached).toLocaleString()} / ${Number(input).toLocaleString()} tok</span>`;
}

// Human-readable cooldown length for the diagnosis block: 7200 -> "2 小时".
function fmtCooldown(seconds) {
  const s = Number(seconds) || 0;
  if (s >= 3600) return `${parseFloat((s / 3600).toFixed(1))} 小时`;
  if (s >= 60) return `${Math.round(s / 60)} 分钟`;
  return `${Math.round(s)} 秒`;
}

// Translate one audit entry (routing metadata only) into a diagnosis the
// operator can act on. The audit does not store upstream error text, so the
// mapping keys off status / reason marker / HTTP status observed by the relay.
function translateRequest(e) {
  const http = Number(e.http_status || 0);
  const reason = String(e.reason || '');
  const cd = Number(e.cooldown_seconds || 0);
  if (e.status === 'ok') {
    return { title: '请求成功', detail: '渠道按预期返回了响应。', fixes: [] };
  }
  if (e.status === 'local') {
    return { title: '本地估算', detail: '这次调用没有经过上游，由网关本地完成。', fixes: [] };
  }
  if (e.status === 'rejected') {
    return { title: '模型名未映射', detail: '请求的模型不在任何渠道的映射里，且未知模型的内部调度被关闭。把模型加进渠道映射，或改用 facet-auto 等内置模型名。', fixes: [{ label: '去模型接入', tab: 'models' }] };
  }
  if (e.status === 'no_candidate') {
    return { title: '无可用渠道', detail: '该路由下没有可用候选：渠道可能被停用、正在冷却，或免费额度已耗尽（防止悄悄转成付费）。', fixes: [{ label: '查看渠道', tab: 'channels' }, { label: '查看路由链', tab: 'routes' }, { label: '查看免费模型', tab: 'free' }] };
  }
  if (e.status === 'cooldown') {
    return { title: '渠道冷却中', detail: `渠道因为额度或故障正在冷却（约 ${fmtCooldown(cd)}），冷却结束自动恢复。`, fixes: [{ label: '查看运行状态', tab: 'status' }] };
  }
  if (e.status === 'network_error' && !http) {
    return { title: '连不上上游', detail: '网关无法建立到上游的连接：检查渠道端点地址、出站代理与本机网络，国内直连不通的上游可配置渠道代理。', fixes: [{ label: '检查渠道配置', tab: 'channels' }] };
  }
  // upstream_error and everything else, split by the observed HTTP status.
  if (http === 401 || http === 403) {
    return { title: '密钥无效或无权限', detail: `上游返回 ${http}：渠道密钥可能填错、过期，或没有调用该模型的权限。`, fixes: [{ label: '更新渠道密钥', tab: 'channels' }] };
  }
  if (http === 404) {
    return { title: '模型不存在', detail: '上游返回 404：渠道映射的上游模型名可能已下线或拼写有误。', fixes: [{ label: '检查模型映射', tab: 'channels' }] };
  }
  if (reason === 'account_disabled') {
    return { title: '渠道已停用（余额不足）', detail: '上游反馈账户余额不足或欠费：这种情况不会自动恢复，网关已把该渠道停用并写入配置（重启后仍生效）。充值后在「渠道配置」页重新启用。', fixes: [{ label: '查看渠道', tab: 'channels' }] };
  }
  if (http === 429 || http === 529) {
    return { title: '限速或额度耗尽', detail: `上游返回 ${http}` + (cd ? `，渠道已冷却约 ${fmtCooldown(cd)} 后自动恢复` : '') + '。免费额度耗尽不会自动转付费。', fixes: [{ label: '查看免费模型', tab: 'free' }, { label: '查看渠道', tab: 'channels' }] };
  }
  if (http >= 500) {
    return { title: '上游服务错误', detail: `上游返回 ${http}：厂家服务端临时故障，网关已自动重试并切换到下一渠道。`, fixes: [{ label: '查看渠道状态', tab: 'channels' }] };
  }
  if (reason === 'relay_error') {
    return { title: '网关转发处理出错', detail: '上游已响应，但网关在转换响应时出错。升级渠道协议设置或反馈此问题。', fixes: [{ label: '检查渠道配置', tab: 'channels' }] };
  }
  if (reason === 'bad_request') {
    return { title: '请求格式被拒', detail: '请求体在协议转换时被判定非法（如 max_tokens 类型错误），网关直接返回 400，不消耗渠道。', fixes: [] };
  }
  if (reason.startsWith('transient_http_')) {
    return { title: '上游暂时性错误', detail: `上游返回 ${reason.replace('transient_http_', '')}：短暂故障，网关已短暂冷却该渠道并自动切换。`, fixes: [{ label: '查看渠道状态', tab: 'channels' }] };
  }
  return { title: `上游错误${http ? `（HTTP ${http}）` : ''}`, detail: reason ? `上游拒绝了这次请求，原因标记：${reason}。` : '上游拒绝了这次请求。', fixes: [{ label: '查看渠道状态', tab: 'channels' }] };
}

// One logical request = every audit entry sharing its rid (all attempts).
// Legacy entries written before rid existed fall back to the single row.
function openRequestDetail(rid, idx) {
  const all = (state.requests && state.requests.entries) || [];
  let attempts = rid ? all.filter((e) => e.rid === rid) : [];
  if (!attempts.length) attempts = [all[Number(idx)]].filter(Boolean);
  if (!attempts.length) return;
  attempts = attempts.slice().sort((a, b) => (a.attempt ?? 0) - (b.attempt ?? 0));
  const last = attempts[attempts.length - 1];
  const at = logTime(last.ts);
  const labels = REQUEST_STATUS_LABELS;
  // 审计里的布尔标记此前只入库不展示；明细里补出来，排障时一眼
  // 看出这次尝试是流式、被粘性会话固定渠道、带图像或模型名未验证。
  const flagLabels = { stream: '流式', sticky: '粘性', vision: '含图像', model_unverified: '模型未验证' };
  const flagTags = (e) => Object.entries(flagLabels)
    .filter(([k]) => e[k])
    .map(([, label]) => ` <span class="tag">${label}</span>`)
    .join('');
  const timeline = attempts.map((e) => {
    const t = logTime(e.ts);
    const cls = e.status === 'ok' || e.status === 'local' ? 'active'
      : (e.status === 'upstream_error' || e.status === 'network_error' || e.status === 'rejected') ? 'expired' : 'unknown';
    return `<li>
      <div><strong>第 ${(Number(e.attempt ?? 0)) + 1} 次</strong> · ${esc(t.time)}${t.date ? ` <span class="sub-note">${esc(t.date)}</span>` : ''}</div>
      <div class="sub-note">${esc(e.channel || '—')}${e.billing && BILLING_LABELS[e.billing] ? `（${BILLING_LABELS[e.billing]}）` : ''} · ${esc(e.wire_model || '')} · <span class="tag ${cls}">${esc(labels[e.status] || e.status || '—')}</span>${flagTags(e)}${e.http_status ? ` HTTP ${esc(e.http_status)}` : ''} · ${esc(e.ms ?? 0)} ms${e.cooldown_seconds ? ` · 冷却 ${fmtCooldown(e.cooldown_seconds)}` : ''}</div>
    </li>`;
  }).join('');
  const diag = translateRequest(last);
  const fixes = diag.fixes.length ? `<div class="actions" style="margin-top:10px">${
    diag.fixes.map((fx) => `<button class="btn small" data-detail-goto="${fx.tab}">${esc(fx.label)}</button>`).join('')
  }</div>` : '';
  const tokens = attempts.reduce((sum, e) => sum + (Number(e.tokens) || 0), 0);
  openModal('请求详情' + (rid ? ` · ${esc(rid)}` : ''), `
    <p class="hint">模型 <code>${esc(last.model || '—')}</code> · 路由 ${esc(last.route || '—')} · ${esc(last.mode || '—')} · ${esc(at.time)}${at.date ? ` ${esc(at.date)}` : ''} · 共 ${attempts.length} 次尝试 · 合计 ${tokens.toLocaleString()} tokens</p>
    <h3>尝试时间线</h3>
    <ol class="req-timeline">${timeline}</ol>
    <h3>诊断</h3>
    <p><strong>${esc(diag.title)}</strong></p>
    <p class="hint">${esc(diag.detail)}</p>
    ${fixes}
  `);
  document.querySelectorAll('[data-detail-goto]').forEach((btn) => {
    btn.onclick = () => { closeModal(); switchPage(btn.dataset.detailGoto); };
  });
}

// Download the sanitized troubleshooting bundle produced by the backend
// (masked config + channel states + recent audit entries) as a JSON file.
async function exportDiagnostics() {
  try {
    const payload = await api('/api/diagnostics');
    const stamp = new Date().toISOString().slice(0, 16).replace(/[-:T]/g, '');
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `facet-diagnostics-${stamp}.json`;
    a.click();
    URL.revokeObjectURL(url);
    toast('诊断包已导出（密钥已掩码，可安全外发）');
  } catch (err) {
    toast(err.message, 'bad');
  }
}

$('btn-refresh-requests').onclick = () => loadRequests().catch((e) => toast(e.message, 'bad'));
// 消息页：手动同步 / 全部已读 / 刷新。
$('btn-sync-now').onclick = async (event) => {
  const btn = event.currentTarget;
  btn.disabled = true;
  try {
    const result = await api('/api/center/sync', { method: 'POST' });
    toast(result.ok ? '同步完成' : '同步失败：' + (result.errors || []).join('；'), result.ok ? 'ok' : 'bad');
    await loadMessages();
  } catch (err) { toast(err.message, 'bad'); }
  finally { btn.disabled = false; }
};
$('btn-messages-read').onclick = async () => {
  try {
    const result = await api('/api/messages/read', { method: 'POST' });
    toast(`已归档 ${result.read} 条消息`);
    await loadMessages();
  } catch (err) { toast(err.message, 'bad'); }
};
$('btn-refresh-messages').onclick = () => loadMessages().catch((e) => toast(e.message, 'bad'));
$('btn-export-diagnostics').onclick = exportDiagnostics;
$('btn-export-requests').onclick = exportRequests;
$('requests-status-filter').addEventListener('change', (e) => {
  state.requestFilter.status = e.target.value;
  rememberSelection('facet_requests_filter', state.requestFilter);
  renderRequests();
});
// 渠道筛选交给后端（audit 归档里的历史也能回溯），所以这里重新拉取。
$('requests-channel-filter').addEventListener('change', (e) => {
  state.requestFilter.channel = e.target.value;
  rememberSelection('facet_requests_filter', state.requestFilter);
  loadRequests().catch((err) => toast(err.message, 'bad'));
});
// 「加载更多」抬高取回窗口（200 → 400 → 500，与后端上限一致）。
$('btn-more-requests').onclick = () => {
  state.requestsLimit = Math.min(state.requestsLimit + 200, 500);
  $('btn-more-requests').disabled = state.requestsLimit >= 500;
  loadRequests().catch((err) => toast(err.message, 'bad'));
};
$('requests-range-filter').addEventListener('change', (e) => {
  state.requestFilter.range = e.target.value;
  rememberSelection('facet_requests_filter', state.requestFilter);
  renderRequests();
});
const applyRequestQuery = debounce((value) => {
  state.requestFilter.query = value.trim();
  rememberSelection('facet_requests_filter', state.requestFilter);
  renderRequests();
});
$('requests-query').addEventListener('input', (e) => applyRequestQuery(e.target.value));
// 刷新后恢复上次的页面选择（rememberSelection 写、这里读）：报表/成本
// 月份、用量与成员范围、请求日志筛选。渠道下拉选项每次取回后重建，
// 恢复的 state.requestFilter.channel 会在首次 renderChannelFilter 里
// 自动带上 selected。本块在脚本加载即执行，早于 boot 的首次加载。
$('report-month').value = recallSelection('facet_report_month', $('report-month').value);
$('member-cost-month').value = recallSelection('facet_member_cost_month', $('member-cost-month').value);
state.usageRange = recallSelection('facet_usage_range', state.usageRange);
state.usageDay = recallSelection('facet_usage_day', state.usageDay);
$('usage-day').value = state.usageDay || '';
// 按天筛选不能选未来日期：max 按本地时区取今天（toISOString 是 UTC，会差一天）
$('usage-day').max = new Date(Date.now() - new Date().getTimezoneOffset() * 60000)
  .toISOString().slice(0, 10);
state.memberRange = recallSelection('facet_member_range', state.memberRange);
state.requestFilter = { ...state.requestFilter, ...recallSelection('facet_requests_filter', {}) };
$('requests-status-filter').value = state.requestFilter.status || '';
$('requests-range-filter').value = state.requestFilter.range || 'all';
$('requests-query').value = state.requestFilter.query || '';
// 自动刷新开关：关掉后 5s 轮询不再拉取请求日志（适合正在细看/复制时）。
// localStorage 记忆，重新打开立即拉一轮。
const REQUESTS_AUTOREFRESH_KEY = 'facet_requests_autorefresh';
const requestsAutoRefresh = () => $('requests-autorefresh').checked;
$('requests-autorefresh').checked = localStorage.getItem(REQUESTS_AUTOREFRESH_KEY) !== 'off';
$('requests-autorefresh').addEventListener('change', (e) => {
  localStorage.setItem(REQUESTS_AUTOREFRESH_KEY, e.target.checked ? 'on' : 'off');
  if (e.target.checked) loadRequests().catch((err) => toast(err.message, 'bad'));
});
// Click a row to open that request's attempt timeline (delegated: the tbody
// is rebuilt on every render/filter).
$('requests-body').addEventListener('click', (e) => {
  const tr = e.target.closest('tr[data-rid], tr[data-idx]');
  if (!tr) return;
  openRequestDetail(tr.dataset.rid, tr.dataset.idx);
});

async function loadMaintenance() {
  state.maintenance = await api('/api/maintenance');
  renderMaintenance();
  await loadTasks().catch((e) => markLoadError('tasks-body', e, () => loadTasks()));
  await loadRecommendations().catch((e) => markLoadError('recommend-body', e, () => loadRecommendations()));
  await loadChanges().catch((e) => markLoadError('changes-body', e, () => loadChanges()));
}

async function loadTasks() {
  markLoading('tasks-body', 6);
  state.tasks = await api('/api/tasks');
  renderTasks();
}

async function loadRecommendations() {
  markLoading('recommend-body', 8);
  state.recommendations = await api('/api/recommend?purpose=agent&limit=20');
  renderRecommendations();
}

function renderRecommendations() {
  const body = $('recommend-body');
  const note = $('recommend-note');
  const data = state.recommendations;
  if (!data) return;
  const items = data.items || [];
  if (!items.length) {
    body.innerHTML = '<tr><td colspan="8" class="sub-note">暂无推荐模型：请先拉取一次渠道模型目录（自维护 → 立即运行）。</td></tr>';
    note.textContent = '';
    return;
  }
  // Top row: the alias itself — this is what users copy into their tools.
  const aliasRow = `<tr style="background:#f0f7ff">
      <td><code>facet-agent</code><br><span class="sub-note">推荐工具里填这个</span></td>
      <td>所有符合条件的渠道</td>
      <td><span class="tag free">免费优先</span></td>
      <td><span class="tag active">支持</span></td>
      <td>按榜排序</td>
      <td>—</td>
      <td>—</td>
      <td><button class="btn small primary" data-copy-model="facet-agent">复制 facet-agent</button></td>
    </tr>`;
  body.innerHTML = aliasRow + items.map((it) => {
    const unknown = it.matched === false;
    const toolText = it.tool_call === true
      ? '<span class="tag active">支持</span>'
      : '<span class="tag unknown">未知</span>';
    const ctx = it.context_window ? `${Number(it.context_window).toLocaleString()} tok` : '—';
    const score = typeof it.score === 'number' ? it.score : 0;
    const agentScore = (typeof it.agent_score === 'number')
      ? `<span class="tag active">${it.agent_score}</span>`
      : '<span class="sub-note">—</span>';
    return `<tr${unknown ? ' class="row-unknown"' : ''}>
      <td><code>${esc(it.wire_model)}</code>${unknown ? '<br><span class="sub-note">能力未知（registry 未收录）</span>' : ''}</td>
      <td>${esc(it.channel || '—')}</td>
      <td>${tierBadge(it.tier) || '<span class="sub-note">—</span>'}</td>
      <td>${toolText}</td>
      <td>${agentScore}</td>
      <td>${esc(ctx)}</td>
      <td><span class="tag ${score >= 0 ? 'active' : 'expired'}">${score}</span></td>
      <td><button class="btn small ghost" data-copy-model="${esc(it.wire_model)}">复制模型名</button></td>
    </tr>`;
  }).join('');
  const cov = data.coverage || {};
  note.textContent = `目录覆盖 ${cov.matched ?? 0}/${cov.total ?? items.length} 个已映射模型`
    + (data.unknown_capability ? ` · ${data.unknown_capability} 个模型能力未知（registry 未收录，排在「支持工具调用」之后）` : '')
    + ` · 已剔除不支持工具调用、冷却/失效的模型，免费优先，同档内按 Agent 榜分（内置榜单均分，0-100）与稳定性排序`;
}

$('recommend-body').addEventListener('click', async (e) => {
  const btn = e.target.closest('[data-copy-model]');
  if (!btn) return;
  const name = btn.getAttribute('data-copy-model');
  try {
    await navigator.clipboard.writeText(name);
    toast(`已复制：${name}`);
  } catch (_) {
    // Fallback for non-secure contexts: select into a hidden textarea.
    const ta = document.createElement('textarea');
    ta.value = name;
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand('copy'); toast(`已复制：${name}`); }
    catch (_2) { toast(`复制失败，请手动复制：${name}`, 'bad'); }
    ta.remove();
  }
});

const TASK_STATES = {
  running: ['运行中', 'unknown'],
  idle: ['等待中', 'active'],
  ok: ['正常', 'active'],
  warn: ['需注意', 'expiring'],
  disabled: ['已关闭', 'expired'],
};

function renderTasks() {
  const body = $('tasks-body');
  const tasks = (state.tasks && state.tasks.tasks) || [];
  if (!tasks.length) {
    body.innerHTML = '<tr><td colspan="6" class="sub-note">没有后台任务</td></tr>';
    return;
  }
  body.innerHTML = tasks.map((t) => {
    const [stateText, cls] = TASK_STATES[t.state] || ['—', 'unknown'];
    const cycle = t.enabled ? (t.cycle || `每 ${t.hours} 小时`) : '未启用';
    const when = (ts) => (ts ? new Date(ts * 1000).toLocaleString() : '—');
    const result = t.last_error
      ? `<span class="tag expired">失败</span> ${esc(t.last_error)}`
      : esc(t.last_summary || '—');
    return `<tr>
      <td><strong>${esc(t.label)}</strong><br><span class="sub-note">${esc(t.description || '')}</span></td>
      <td><span class="tag ${cls}">${stateText}</span></td>
      <td>${esc(cycle)}</td>
      <td>${esc(when(t.last_run_at))}</td>
      <td>${esc(when(t.next_run_at))}</td>
      <td>${result}</td>
    </tr>`;
  }).join('');
}

const MAINT_TRIGGER = { manual: '手动运行', scheduled: '定时运行', first_run: '启动后首次运行', provider_manual: '厂家清单刷新' };

// ------------------------------------------------------------ source watch
const CHANGE_KINDS = {
  new_model: ['新增模型', 'active'],
  removed_model: ['模型下架', 'expired'],
  doc_updated: ['文档更新', 'unknown'],
  catalog_changed: ['目录变化', 'expiring'],
};

const CHANGE_ORIGINS = { provider: '厂家套餐', channel: '渠道目录', subscription: '套餐文档' };

async function loadChanges() {
  markLoading('changes-body');
  state.changes = await api('/api/changes');
  renderChanges();
}

function renderChanges() {
  const body = $('changes-body');
  const note = $('changes-note');
  const data = state.changes;
  if (!data || !body) return;
  const summary = data.summary || {};
  const unread = data.unread || 0;
  const kindLabel = (k) => CHANGE_KINDS[k] || [k, 'unknown'];
  const events = data.events || [];
  const mutedMap = data.muted || {};
  const modelsChip = (list, cls) => (list || []).slice(0, 8).map((m) =>
    `<span class="tag ${cls}" style="font-family:monospace">${esc(m)}</span>`).join(' ')
    + ((list || []).length > 8 ? `<span class="sub-note">…共 ${list.length} 个</span>` : '');
  body.innerHTML = events.length ? events.map((ev) => {
    const [kindText, kindCls] = kindLabel(ev.kind);
    const detail = ev.detail || {};
    const when = ev.ts ? esc(new Date(ev.ts.replace('Z', '+00:00')).toLocaleString()) : '—';
    const chips = (detail.added || []).length ? `<div>${modelsChip(detail.added, 'active')}</div>` : '';
    const chips2 = (detail.removed || []).length ? `<div>${modelsChip(detail.removed, 'expired')}</div>` : '';
    const excerpt = ev.evidence && ev.evidence.excerpt
      ? `<details><summary class="sub-note">页面摘录</summary><p class="sub-note" style="word-break:break-all">${esc(ev.evidence.excerpt)}</p></details>` : '';
    const readBtn = ev.status === 'unread'
      ? `<button class="btn small ghost" data-change-read="${esc(ev.id)}">标为已读</button>` : '';
    const srcKey = ev.source && ev.source.key ? ev.source.key : '';
    const isMuted = !!mutedMap[srcKey];
    const mutedTag = isMuted ? '<span class="tag unknown">已静默</span>' : '';
    const muteBtn = srcKey ? `<button class="btn small ghost" data-change-mute="${esc(srcKey)}"
      data-change-muted="${isMuted ? '1' : ''}">${isMuted ? '恢复上报' : '静默此源'}</button>` : '';
    const targets = ev.targets || [];
    const mapUI = ev.kind === 'new_model' && targets.length
      ? `<span class="sub-note">映射到</span><select data-change-target="${esc(ev.id)}">${
        targets.map((name) => `<option value="${esc(name)}">${esc(name)}</option>`).join('')
      }</select><button class="btn small" data-change-map="${esc(ev.id)}">写入渠道</button>` : '';
    return `<div class="maint-item" style="align-items:flex-start;flex-wrap:wrap;gap:6px">
      <span class="tag ${kindCls}">${kindText}</span>
      <span style="flex:1;min-width:200px">
        <strong>${esc(ev.source && ev.source.label || '—')}</strong>
        ${mutedTag}
        <span class="sub-note">${CHANGE_ORIGINS[ev.source && ev.source.origin] || ''} · ${when}</span>
        ${chips}${chips2}${excerpt}
      </span>
      ${mapUI}${muteBtn}${readBtn}
    </div>`;
  }).join('') : '<p class="sub-note">暂无变更事件。首次扫描只建立基线，之后的模型集变化才会记为事件。</p>';
  const errSources = (data.sources || []).filter((s) => s.ok === false);
  const errText = errSources.length
    ? ` · ${errSources.length} 个信息源抓取失败（${errSources.slice(0, 3).map((s) => esc(s.label)).join('、')}${errSources.length > 3 ? '…' : ''}）` : '';
  const mutedCount = summary.muted || Object.keys(mutedMap).length;
  const notify = data.notify || {};
  note.textContent = `监视 ${summary.total || 0} 个信息源`
    + ` · 事件 ${events.length} 条 · 未读 ${unread} 条${errText}`
    + (mutedCount ? ` · 静默 ${mutedCount} 个源` : '')
    + (notify.ok ? ' · 变更通知已接入' : ' · 变更通知未配置');
  note.title = notify.ok ? '' : (notify.hint || '');
}

$('changes-body').addEventListener('click', async (e) => {
  const read = e.target.closest('button[data-change-read]');
  if (read) {
    read.disabled = true;
    try {
      await api('/api/changes/read', { method: 'POST', body: { ids: [read.dataset.changeRead] } });
      await loadChanges();
    } catch (err) {
      toast(err.message, 'bad');
      read.disabled = false;
    }
    return;
  }
  const mute = e.target.closest('button[data-change-mute]');
  if (mute) {
    mute.disabled = true;
    try {
      await api('/api/changes/mute', { method: 'POST', body: {
        keys: [mute.dataset.changeMute], muted: mute.dataset.changeMuted !== '1' } });
      await loadChanges();
    } catch (err) {
      toast(err.message, 'bad');
      mute.disabled = false;
    }
    return;
  }
  const map = e.target.closest('button[data-change-map]');
  if (!map) return;
  const select = map.closest('.maint-item') &&
    map.closest('.maint-item').querySelector(`select[data-change-target="${map.dataset.changeMap}"]`);
  map.disabled = true;
  try {
    const result = await api('/api/changes/map', { method: 'POST', body: {
      id: map.dataset.changeMap, channel: select ? select.value : '' } });
    toast(`已写入渠道 ${result.channel}：${(result.models || []).join('、')}`);
    await loadChanges();
  } catch (err) {
    toast(err.message, 'bad');
    map.disabled = false;
  }
});

function maintItem(tag, cls, html) {
  return `<div class="maint-item"><span class="tag ${cls}">${tag}</span><span>${html}</span></div>`;
}

function renderNotifyBanner(notify) {
  // Alerts that cannot leave the box look exactly like a healthy system, so
  // the self-maintenance page says it out loud instead of staying silent.
  const el = $('maintenance-notify-banner');
  if (!el) return;
  if (!notify || notify.ok) {
    el.innerHTML = '';
    return;
  }
  el.innerHTML = `<div class="banner critical">
    <span class="banner-title">运行告警无法外发</span>
    <div class="banner-items">${esc(notify.hint || '未配置通知通道，告警只留在本地记录。')}</div>
    <button class="btn small" id="banner-goto-notify">去配置</button>
  </div>`;
  const btn = $('banner-goto-notify');
  if (btn) btn.onclick = () => switchPage('subscriptions');
}

function renderMaintenance() {
  const data = state.maintenance;
  if (!data) return;
  renderNotifyBanner(data.notify);
  const queue = data.llm_queue || [];
  const queueText = queue.length
    ? `自动队列 ${queue.length} 个（${queue.slice(0, 3).map(esc).join('、')}${queue.length > 3 ? '…' : ''}）`
    : '自动（队列为空，将探测免费模型）';
  const llm = data.llm_model
    ? esc(data.llm_model) + (data.llm_available ? '' : '（暂无可用渠道承担）')
    : queueText;
  const verify = data.free_verify || {};
  $('maintenance-note').textContent = `调度：${data.enabled ? `每 ${data.hours} 小时` : '未启用'}`
    + ` · 免费模型体检：${verify.enabled ? `每 ${verify.hours} 小时` : '未启用'}`
    + ` · LLM 分析：${llm} · 由 defaults.maintenance_model 控制（留空自动探测）`;
  // Probe detail: the status payload carries every candidate's quiz outcome
  // (model, pass, extraction hits, error) — render it instead of only the
  // summary toast so users can see what was tested and why it failed.
  const probeResults = data.llm_queue_results || [];
  const probeHtml = [];
  if (probeResults.length) {
    const verifiedAt = data.llm_queue_verified_at
      ? ` · 探测于 ${new Date(data.llm_queue_verified_at * 1000).toLocaleString()}` : '';
    probeHtml.push('<p class="sub-note">维护模型探测明细 — 考题：从样例文档'
      + `提取模型清单，须与标准答案完全一致，通过者进入维护队列${verifiedAt}</p>`
      + probeResults.map((r) => maintItem(r.ok ? '通过' : '未通过', r.ok ? 'active' : 'expired',
        `<code>${esc(r.model)}</code> · ${r.channel ? `渠道 <strong>${esc(r.channel)}</strong>` : '网关路由'}`
        + ` · 提取命中 ${r.hit}/${r.expected}`
        + (r.ok ? '' : ` · ${esc(r.error || '答案不符')}`))).join(''));
  }
  const deadModels = data.dead_models || [];
  if (deadModels.length) {
    probeHtml.push(`<p class="sub-note">已验证失效的免费模型 — 路由会跳过这些映射，`
      + `标签 ${data.dead_ttl_hours || 6} 小时后自动失效，可点「全量校验免费模型」复验</p>`
      + deadModels.map((r) => maintItem('失效', 'expired',
        `<code>${esc(r.model)}</code> · 渠道 <strong>${esc(r.channel)}</strong>`
        + ` · ${esc(r.reason || '调用失败')}`
        + (r.marked_at ? ` · 标记于 ${new Date(r.marked_at * 1000).toLocaleString()}` : ''))).join(''));
  }
  $('maintenance-probe').innerHTML = probeHtml.join('');
  const reports = data.reports || [];
  const body = $('maintenance-body');
  if (!reports.length) {
    body.innerHTML = '<p class="sub-note">还没有运维报告。点「立即运行」会拉取各渠道模型目录，'
      + '把目录确证的变更（下架模型清理、auto 重指）自动应用到配置（先备份），'
      + '新模型与限流建议留给你一键采纳，密钥失效只报告。</p>';
    return;
  }
  body.innerHTML = reports.map((r) => {
    const rows = maintReportRows(r, true);
    return `<div class="maint-report">${maintReportHead(r)}`
      + (rows.length ? rows.join('') : '<p class="sub-note">本次运行未发现需要处理的变更。</p>')
      + '</div>';
  }).join('');
}

function maintReportHead(r) {
  const when = r.finished_at ? new Date(r.finished_at * 1000).toLocaleString()
    : (r.ts || '');
  return `<div class="maint-head"><strong>${esc(when)}</strong>`
    + `<span class="sub-note">${esc(MAINT_TRIGGER[r.trigger] || r.trigger || '')}`
    + ` · ${esc(r.channels_total ?? 0)} 个渠道</span></div>`;
}

function maintReportRows(r, withApply) {
  const tierTag = (name) => channelTierBadge(name);
  const rows = [];
  (r.applied || []).forEach((a) => {
    const detail = a.action === 'repoint_auto'
      ? `auto：<code>${esc(a.from)}</code> → <code>${esc(a.to)}</code>`
      : (a.models || []).map((m) => `<code>${esc(m)}</code>`).join(' ');
    rows.push(maintItem('自动应用', 'active',
      `<strong>${esc(a.channel)}</strong> ${tierTag(a.channel)} ${esc(a.reason || '')}：${detail}`));
  });
  (r.suggestions || []).forEach((s) => {
    const adoptable = ['add_model', 'add_provider_models', 'add_plan_models'].includes(s.kind)
      && (s.models || []).length;
    const btn = withApply && adoptable
      ? ` <button class="btn small" data-apply-suggestion="${esc(JSON.stringify(s))}">审核采纳</button>` : '';
    const ignore = withApply
      ? ` <button class="btn small ghost" data-ignore="${esc(JSON.stringify(s))}">忽略</button>` : '';
    rows.push(maintItem(s.source === 'llm' ? 'AI 建议' : '待审核', 'unknown',
      `${s.channel ? `<strong>${esc(s.channel)}</strong>${tierTag(s.channel)} ` : ''}${esc(s.message)}${btn}${ignore}`));
  });
  (r.alerts || []).forEach((a) => {
    rows.push(maintItem('注意', 'expired',
      `${a.channel ? `<strong>${esc(a.channel)}</strong>${tierTag(a.channel)} ` : ''}${esc(a.message)}`));
  });
  (r.llm_notes || []).forEach((n) => {
    rows.push(maintItem('AI', 'active', `<span class="sub-note">${esc(n)}</span>`));
  });
  if (r.llm_error) {
    // The message itself says what went wrong (failed candidates vs. no
    // candidate at all), so it renders verbatim instead of behind a
    // misleading "分析失败" prefix.
    rows.push(maintItem('AI', 'expired', esc(r.llm_error)));
  }
  return rows;
}

$('btn-refresh-maintenance').onclick = () => loadMaintenance().catch((e) => toast(e.message, 'bad'));

$('btn-refresh-tasks').onclick = () => loadTasks()
  .then(() => toast('定时任务状态已刷新', 'good'))
  .catch((e) => toast(e.message, 'bad'));

$('btn-refresh-recommend').onclick = () => loadRecommendations()
  .then(() => toast('模型推荐已刷新', 'good'))
  .catch((e) => toast(e.message, 'bad'));

$('btn-verify-free').onclick = async (e) => {
  const b = e.target;
  const label = b.textContent;
  b.disabled = true;
  b.textContent = '校验中…';
  try {
    const r = await api('/api/maintenance/verify-free', { method: 'POST' });
    if (r.skipped) {
      toast('免费模型校验：已有体检在运行，本次已跳过', 'warn');
    } else {
      toast(`免费模型校验：检查 ${r.checked} 个，可用 ${r.alive}，失效 ${r.dead}，`
        + `无法判定 ${r.inconclusive}`, r.dead ? 'warn' : 'ok');
    }
    await loadMaintenance();
  } catch (err) {
    toast(err.message, 'bad');
  } finally {
    b.disabled = false;
    b.textContent = label;
  }
};

$('btn-test-maintenance-models').onclick = async (e) => {
  const b = e.target;
  const label = b.textContent;
  b.disabled = true;
  b.textContent = '探测中…';
  try {
    const r = await api('/api/maintenance/test-models', { method: 'POST' });
    const passed = (r.queue || []).length;
    const failed = (r.results || []).filter((x) => !x.ok);
    let msg = `维护模型探测完成：候选 ${r.candidates} 个，通过 ${passed} 个`;
    if (passed) msg += `：${(r.queue || []).join('、')}`;
    if (failed.length) msg += `；未通过示例：${failed[0].model}（${failed[0].error || '答案不符'}）`;
    toast(msg, passed ? 'ok' : 'warn');
    await loadMaintenance();
  } catch (err) {
    toast(err.message, 'bad');
  } finally {
    b.disabled = false;
    b.textContent = label;
  }
};

// ---- 免费模型页 -----------------------------------------------------------
// One flat table over every free channel: the previous per-channel cards hid
// quota and rate limits inside maintenance noise. Rows are sorted by "can I use
// it right now", so the answer to "哪些免费模型现在能用" is the first screen.
const FREE_STATUS = {
  ok: ['可用', 'active'], warn: ['额度紧张', 'warn'],
  quizfail: ['测验未通过', 'warn'],
  exhausted: ['额度用完', 'expired'], cooling: ['冷却中', 'expiring'],
  nokey: ['未配密钥', 'unknown'], dead: ['已失效', 'expired'],
  disabled: ['已停用', 'off'], catalog: ['仅目录未映射', 'unknown'],
  other: ['不可用', 'unknown'],
};
const FREE_RANK = { ok: 0, warn: 1, quizfail: 2, exhausted: 3, cooling: 4,
  nokey: 5, dead: 6, disabled: 7, catalog: 8, other: 9 };
const FREE_PERIOD = { total: '总计', month: '每月', day: '每日' };
const FREE_RESET = {
  total: '额度用完不重置',
  month: '每月 1 日重置',
  day: '次日 0 点重置',
};

// PPT 四类免费口径（mode_meta.FREE_KINDS）。分类由后端注册表显式声明
// （providers.json 的 free_kind 字段，经 /api/maintenance 的 channels
// 行下发），前端只消费 ch.free_kind 分组展示，不再自行推断。
const FREE_KIND_LABELS = {
  forever: '长期免费', daily: '每日循环', one_time: '一次性赠送',
  voucher: '注册代金券', none: '未分类',
};
const FREE_KIND_CLS = {
  forever: 'active', daily: 'expiring', one_time: 'unknown',
  voucher: 'warn', none: 'unknown',
};
const FREE_KIND_ORDER = ['forever', 'daily', 'one_time', 'voucher', 'none'];

function kindTip(kind) {
  return {
    forever: '厂家长期免费提供的模型，无总量上限（可能有限速）',
    daily: '额度每日重置，用完等次日（部分厂家需每日签到领取）',
    one_time: '注册赠送的一次性额度，用完或到期即止',
    voucher: '注册发放的现金代金券，按用量扣减余额',
    none: '注册表未标注免费口径',
  }[kind] || '';
}

function freeModelState(m, ch) {
  const q = m.quota || null;
  const quizFailed = !!(m.test && m.test.ok === false);
  if (m.routable) {
    // Still routable (a quiz miss is not proof the model is gone), but the
    // user just watched it fail — the status column must not say 可用.
    if (quizFailed) return 'quizfail';
    return q && q.warning ? 'warn' : 'ok';
  }
  if (q && q.exhausted) return 'exhausted';
  if (!ch.enabled) return 'disabled';
  if (ch.cooling) return 'cooling';
  if (!ch.has_key) return 'nokey';
  if (m.dead) return 'dead';
  if (quizFailed) return 'quizfail';
  if (m.source === 'catalog') return 'catalog';
  return 'other';
}

function freeRateCaps(limits) {
  if (!limits) return '';
  const bits = [];
  if (limits.rpm) bits.push(`${limits.rpm} RPM`);
  if (limits.rpd) bits.push(`${limits.rpd} 次/天`);
  if (limits.tpm) bits.push(`${Number(limits.tpm).toLocaleString()} tok/分`);
  if (limits.tpd) bits.push(`${Number(limits.tpd).toLocaleString()} tok/天`);
  return bits.join(' · ');
}

function freeRows(free) {
  const rows = [];
  (free.channels || []).forEach((ch) => {
    (ch.models || []).forEach((m) => {
      rows.push({ ch, m, status: freeModelState(m, ch), ability: m.ability,
        kind: ch.free_kind || 'none' });
    });
  });
  // 能力分：null（未评测）排到有分的后面，用 -1 兜底。
  const ab = (r) => (r.ability == null ? -1 : Number(r.ability));
  const byStatusThenName = (a, b) =>
    a.ch.name.localeCompare(b.ch.name) || a.m.model.localeCompare(b.m.model);
  if (state.freeSort === 'ability') {
    // 能力优先：有分的按分降序在前，无分的在后仍按可用状态排。
    return rows.sort((a, b) => (ab(b) - ab(a))
      || FREE_RANK[a.status] - FREE_RANK[b.status] || byStatusThenName(a, b));
  }
  // 默认：可用优先，同一状态内能力高的排前面——「哪些免费模型现在能用且最强」。
  return rows.sort((a, b) => FREE_RANK[a.status] - FREE_RANK[b.status]
    || (ab(b) - ab(a)) || byStatusThenName(a, b));
}

function freeQuotaCell(q) {
  if (!q) return '<span class="sub-note">未设本地额度硬门禁<br>以厂家额度 / 限流为准</span>';
  const ratio = Math.min(1, Math.max(0, Number(q.ratio || 0)));
  const tone = q.exhausted ? 'bad' : q.warning ? 'warn' : '';
  const hasVendor = q.vendor_remaining != null || q.vendor_total != null;
  const lines = [];
  // Money ledger first (voucher channels): 面额与厂家余额分列展示，token 行
  // 只在 token 语义下出现（design §8 钱/token 分离）。
  if (q.balance_money && typeof q.balance_money === 'object') {
    const b = q.balance_money;
    const sym = b.currency === 'USD' ? '$' : '¥';
    const money = (v) => (v == null ? '—' : `${sym}${Number(v).toFixed(2)}`);
    const bits = [`可用 ${money(b.available)}`];
    if (b.cash != null) bits.push(`现金 ${money(b.cash)}`);
    if (b.voucher != null) bits.push(`代金券 ${money(b.voucher)}`);
    lines.push(`<span class="sub-note">厂家余额</span> ${esc(bits.join(' · '))}`
      + (b.at ? ` · ${esc(b.at)}` : ''));
  } else if (q.grant_money) {
    const g = q.grant_money;
    lines.push(`<span class="sub-note">代金券</span> `
      + `面额 ${g.currency === 'USD' ? '$' : '¥'}${Number(g.amount).toFixed(2)}`);
  }
  if (hasVendor) {
    const total = q.vendor_total == null ? null : Number(q.vendor_total);
    const remain = q.vendor_remaining == null ? null : Number(q.vendor_remaining);
    const used = q.vendor_consumed != null ? Number(q.vendor_consumed)
      : (total != null && remain != null ? total - remain : null);
    lines.push(`<span class="sub-note">厂家侧</span> `
      + `${used == null ? '?' : used.toLocaleString()} / `
      + `${total == null ? '?' : total.toLocaleString()} tok`
      + (remain == null ? '' : ` · 剩 ${remain.toLocaleString()}`));
  }
  const local = [];
  if (q.limit_tokens != null) {
    local.push(`${Number(q.used_tokens || 0).toLocaleString()} / `
      + `${Number(q.limit_tokens || 0).toLocaleString()} tok`
      + (q.remaining_tokens == null ? ''
        : ` · 剩 ${Number(q.remaining_tokens).toLocaleString()}`));
  }
  if (q.limit_requests != null) {
    local.push(`${Number(q.used_requests || 0).toLocaleString()} / `
      + `${Number(q.limit_requests).toLocaleString()} 次`
      + (q.remaining_requests == null ? ''
        : ` · 剩 ${Number(q.remaining_requests).toLocaleString()}`));
  }
  if (local.length) {
    lines.push(`<span class="sub-note">网关本地</span> ${local.join('；')}`);
  }
  const period = FREE_PERIOD[q.period] || q.period || '';
  const reset = FREE_RESET[q.period] || '';
  const badge = q.expired ? '<span class="tag expired">已过期</span>'
    : q.exhausted ? '<span class="tag expired">已用完</span>'
    : q.warning ? '<span class="tag expiring">临近上限</span>' : '';
  const source = hasVendor
    ? `厂家额度${q.vendor_at ? ` · 对齐 ${esc(q.vendor_at)}` : ' · 已对齐'}`
    : `网关本地计数 · ${q.source === 'model' ? '每模型额度包'
      : q.source === 'provider_baseline' ? '注册表基线' : '渠道配置'}`;
  const periodNote = local.length
    ? `${esc(period)}${reset ? ` · ${reset}` : ''} · ` : '';
  const expires = q.expires ? ` · 有效期至 ${esc(q.expires)}` : '';
  return `<div class="free-quota"><div>${lines.join('<br>')}</div>`
    + `<div class="bar"><i class="${tone}" style="width:${(ratio * 100).toFixed(1)}%"></i></div>`
    + `<div class="sub-note">${periodNote}${source}${expires} ${badge}</div></div>`;
}

function freeRateCell(ch) {
  const vendor = freeRateCaps(ch.free_limits);
  const own = freeRateCaps(ch.rate);
  const note = (ch.free_limits || {}).note
    || (ch.one_time_quota ? '一次性额度包，用完为止' : '');
  const doc = ch.docs_url
    ? ` <a class="provider-link" href="${esc(ch.docs_url)}" target="_blank" rel="noopener">文档</a>` : '';
  return `<div title="${esc(note)}"><span class="sub-note">厂家</span> `
    + (vendor ? esc(vendor) : '<span class="sub-note">未收录</span>') + `</div>`
    + `<div class="sub-note">网关 ${own ? esc(own) : '未配置限流'}${doc}</div>`
    + (note ? `<div class="sub-note free-rate-note">${esc(note)}</div>` : '');
}

function renderFreePage(free) {
  const rows = freeRows(free);
  const summary = free.summary || {};
  const count = (keys) => rows.filter((r) => keys.includes(r.status)).length;
  const ok = count(['ok']);
  const warn = count(['warn']);
  const quizfail = count(['quizfail']);
  const exhausted = count(['exhausted']);
  const other = rows.length - ok - warn - quizfail - exhausted;

  const metrics = [
    ['免费模型', rows.length, ''],
    ['现在能用', ok, ok ? 'ok' : 'warn'],
    ['额度紧张', warn, warn ? 'warn' : ''],
    ['测验未通过', quizfail, quizfail ? 'warn' : ''],
    ['额度用完', exhausted, exhausted ? 'bad' : ''],
    ['其他不可用', other, ''],
    ['厂家额度未同步', summary.quota_unsynced || 0, summary.quota_unsynced ? 'warn' : ''],
  ];
  $('free-summary').innerHTML = metrics.map(([label, value, cls]) =>
    `<div class="metric"><div class="label">${label}</div><div class="value ${cls}">${esc(value)}</div></div>`).join('');
  $('btn-retest-failed').hidden = !quizfail;
  $('btn-retest-failed').textContent = `重测未通过（${quizfail}）`;

  const unsynced = (free.channels || []).filter((ch) => ch.quota_sync);
  $('free-alerts').innerHTML = unsynced.map((ch) =>
    `<div class="banner"><span class="banner-title">${esc(ch.name)} 额度未同步</span>`
    + `<span class="banner-items">${esc(ch.quota_sync)}</span>`
    + '<button class="btn small banner-align">对齐</button></div>').join('');

  const filters = [
    ['all', '全部', rows.length],
    ['ok', '可用', ok],
    ['warn', '额度紧张', warn],
    ['quizfail', '测验未通过', quizfail],
    ['exhausted', '额度用完', exhausted],
    ['other', '其他不可用', other],
  ];
  // 免费口径四类（PPT）：长期免费 / 每日循环 / 一次性赠送 / 注册代金券。
  const kindCount = {};
  rows.forEach((r) => { kindCount[r.kind] = (kindCount[r.kind] || 0) + 1; });
  const kindBtns = FREE_KIND_ORDER.filter((k) => kindCount[k]).map((k) =>
    `<button class="btn small ${state.freeKind === k ? 'active' : ''}"`
    + ` data-free-kind="${k}" title="${esc(kindTip(k))}">`
    + `${FREE_KIND_LABELS[k]} ${kindCount[k]}</button>`).join('');
  $('free-filters').innerHTML = filters.map(([key, label, n]) =>
    `<button class="btn small ${state.freeFilter === key ? 'active' : ''}" data-free-filter="${key}">`
    + `${label} ${n}</button>`).join('')
    + `<span class="free-sort"><span class="sub-note">类别</span>`
    + `<button class="btn small ${state.freeKind === '' ? 'active' : ''}" data-free-kind="">全部</button>`
    + kindBtns + '</span>'
    + `<span class="free-sort"><span class="sub-note">排序</span>`
    + `<button class="btn small ${state.freeSort === 'status' ? 'active' : ''}" data-free-sort="status">可用优先</button>`
    + `<button class="btn small ${state.freeSort === 'ability' ? 'active' : ''}" data-free-sort="ability">能力优先</button></span>`;

  const q = (state.freeQuery || '').trim().toLowerCase();
  const visible = rows.filter((r) => {
    if (state.freeFilter === 'ok' && r.status !== 'ok') return false;
    if (state.freeFilter === 'warn' && r.status !== 'warn') return false;
    if (state.freeFilter === 'quizfail' && r.status !== 'quizfail') return false;
    if (state.freeFilter === 'exhausted' && r.status !== 'exhausted') return false;
    if (state.freeFilter === 'other' && (r.status === 'ok' || r.status === 'warn'
      || r.status === 'quizfail' || r.status === 'exhausted')) return false;
    if (state.freeKind && r.kind !== state.freeKind) return false;
    if (!q) return true;
    return (r.m.model + ' ' + r.ch.name + ' ' + (r.ch.provider_name || '') + ' '
      + (r.ch.provider || '')).toLowerCase().includes(q);
  });

  const box = $('free-body');
  if (!rows.length) {
    box.innerHTML = '<tr><td colspan="8" class="sub-note">还没有免费渠道。到「渠道配置」把渠道的套餐设为「免费」，'
      + '它的模型就会出现在这里。</td></tr>';
    return;
  }
  if (!visible.length) {
    box.innerHTML = '<tr><td colspan="8" class="sub-note">没有符合筛选条件的模型。'
      + ' <button type="button" class="btn small ghost" data-clear-filter="free-filter">清除筛选</button></td></tr>';
    return;
  }

  box.innerHTML = visible.map(({ ch, m, status, kind }) => {
    const [label, cls] = FREE_STATUS[status] || FREE_STATUS.other;
    const use = m.usage || {};
    const useText = use.requests
      ? `${Number(use.requests).toLocaleString()} 次 · ${Number(use.tokens || 0).toLocaleString()} tok`
        + (use.cached_tokens && use.input_tokens
          ? ` · 缓存 ${(use.cached_tokens / use.input_tokens * 100).toFixed(1)}%` : '')
      : '<span class="sub-note">未调用</span>';
    const reason = status === 'ok' ? '' : `<div class="sub-note">${esc(m.skip_reason || '')}</div>`;
    const testNote = status === 'quizfail' && m.test
      ? `<div class="sub-note">最近测验 `
        + `${new Date((m.test.tested_at || 0) * 1000).toLocaleString()}：`
        + `${esc(m.test.error || '未通过')}（仍可路由，测验失败不等于模型失效）</div>`
      : '';
    // 能力分：来自公开评测（SWE/Tau2/BrowseComp 等 Agent 榜单），null 表示未收录。
    const ab = m.ability;
    const abCell = ab == null
      ? '<span class="sub-note" title="暂无公开评测数据，以实际调用表现为准">未评测</span>'
      : `<span class="ability-score" title="Agent 能力综合分（公开评测，越高越强）">${Number(ab).toFixed(1)}</span>`;
    return '<tr>'
      + `<td><code>${esc(m.model)}</code> <button class="btn small ghost free-copy" `
      + `title="复制模型名" data-model="${esc(m.model)}">复制</button>`
      + (m.in_queue ? ' <span class="tag active">队列中</span>' : '') + '</td>'
      + `<td>${abCell}</td>`
      + `<td><strong>${esc(ch.provider_name || ch.provider)}</strong>`
      + ` <span class="tag ${FREE_KIND_CLS[kind] || 'unknown'}" title="${esc(kindTip(kind))}">`
      + `${esc(FREE_KIND_LABELS[kind] || kind)}</span>`
      + `<div class="sub-note">${esc(ch.name)}${ch.mode ? ` · ${esc(ch.mode)}` : ''}</div></td>`
      + `<td><span class="tag ${cls}">${label}</span>${reason}${testNote}</td>`
      + `<td>${freeQuotaCell(m.quota)}</td>`
      + `<td>${freeRateCell(ch)}</td>`
      + `<td>${useText}</td>`
      + `<td><button class="btn small ghost free-test" data-channel="${esc(ch.name)}" `
      + `data-model="${esc(m.model)}">测试</button></td>`
      + '</tr>';
  }).join('');
}

async function loadFreeModels() {
  const data = await api('/api/maintenance');
  state.maintenance = data;
  renderFreePage((data && data.free_models) || {});
}

$('btn-refresh-free-models').onclick = () => loadFreeModels().catch((e) => toast(e.message, 'bad'));

// One click re-quizzes every model the page shows as 测验未通过, instead of
// tapping the per-row 测试 button dozens of times. Channels run in parallel,
// models within a channel serially — the free keys answer one request at a
// time, so parallel calls would 429 and look like another failure.
$('btn-retest-failed').onclick = async (e) => {
  const b = e.target;
  const label = b.textContent;
  b.disabled = true;
  b.textContent = '重测中…（免费键逐个发问，可能要几分钟）';
  try {
    const r = await api('/api/maintenance/retest-failed', { method: 'POST' });
    const failed = (r.results || []).filter((x) => !x.ok);
    let msg = `重测完成：${r.retested} 个，通过 ${r.passed}，仍失败 ${r.failed}`;
    if (r.passed) msg += `；通过：${(r.results || []).filter((x) => x.ok).map((x) => x.model).join('、')}`;
    if (failed.length) msg += `；未通过示例：${failed[0].model}（${failed[0].error || '答案不符'}）`;
    toast(msg, r.failed ? 'warn' : 'ok');
    await loadFreeModels();
  } catch (err) {
    toast(err.message, 'bad');
  } finally {
    b.disabled = false;
    b.textContent = label;
  }
};

$('free-filters').addEventListener('click', (e) => {
  const sort = e.target.closest('[data-free-sort]');
  if (sort) {
    state.freeSort = sort.dataset.freeSort;
    renderFreePage((state.maintenance && state.maintenance.free_models) || {});
    return;
  }
  const kindBtn = e.target.closest('[data-free-kind]');
  if (kindBtn) {
    state.freeKind = kindBtn.dataset.freeKind;
    renderFreePage((state.maintenance && state.maintenance.free_models) || {});
    return;
  }
  const b = e.target.closest('[data-free-filter]');
  if (!b) return;
  state.freeFilter = b.dataset.freeFilter;
  renderFreePage((state.maintenance && state.maintenance.free_models) || {});
});

$('free-filter').addEventListener('input', debounce((e) => {
  state.freeQuery = e.target.value;
  renderFreePage((state.maintenance && state.maintenance.free_models) || {});
}));

$('free-alerts').addEventListener('click', (e) => {
  if (!e.target.closest('.banner-align')) return;
  $('btn-free-align').click();
});

$('btn-free-align').onclick = async (e) => {
  const b = e.target;
  b.disabled = true;
  b.textContent = '对齐中…';
  try {
    const r = await api('/api/freealign/run', { method: 'POST' });
    if (r.busy) {
      toast(r.message || '上一次自维护仍在运行，本次对齐已跳过', 'warn');
      return;
    }
    const changed = Object.keys(r.patch || {}).length;
    const alerts = (r.alerts || []).length;
    toast(`额度对齐完成：${changed} 个渠道映射更新${alerts ? ` · ${alerts} 条告警` : ''}`,
      alerts ? 'warn' : 'ok');
    await loadFreeModels();
  } catch (err) {
    toast(err.message, 'bad');
  } finally {
    b.disabled = false;
    b.textContent = '立即对齐厂家额度';
  }
};

$('free-body').addEventListener('click', async (e) => {
  const copy = e.target.closest('.free-copy');
  if (copy) {
    try {
      await navigator.clipboard.writeText(copy.dataset.model);
      toast(`已复制 ${copy.dataset.model}`, 'ok');
    } catch (_) {
      toast('复制失败，请手动选中模型名', 'warn');
    }
    return;
  }
  const b = e.target.closest('.free-test');
  if (!b) return;
  b.disabled = true;
  b.textContent = '测试中…';
  try {
    const r = await api('/api/maintenance/test-model', {
      method: 'POST',
      body: { channel: b.dataset.channel, model: b.dataset.model },
    });
    toast(r.ok ? `通过：${r.model} 提取命中 ${r.hit}/${r.expected}，已进入维护队列`
      : `未通过：${r.model} · ${r.error || '答案不符'}`, r.ok ? 'ok' : 'warn');
    await loadFreeModels();
  } catch (err) {
    toast(err.message, 'bad');
    b.disabled = false;
    b.textContent = '测试';
  }
});

$('btn-dash-free').onclick = () => switchPage('free');

$('btn-refresh-changes').onclick = () => loadChanges().catch((e) => toast(e.message, 'bad'));

$('btn-changes-readall').onclick = async (e) => {
  const b = e.target;
  b.disabled = true;
  try {
    await api('/api/changes/read', { method: 'POST', body: { all: true } });
    toast('全部变更已标为已读');
    await loadChanges();
  } catch (err) {
    toast(err.message, 'bad');
  } finally {
    b.disabled = false;
  }
};

$('btn-run-watch').onclick = async (e) => {
  const b = e.target;
  const label = b.textContent;
  b.disabled = true;
  b.textContent = '扫描中…';
  try {
    const r = await api('/api/changes/run', { method: 'POST' });
    if (r.busy) {
      toast('上一次监视扫描仍在运行，本次已跳过', 'warn');
    } else {
      toast(`扫描完成：${r.summary || '监视完成'}`, r.error_sources ? 'warn' : 'ok');
    }
    await loadChanges();
  } catch (err) {
    toast(err.message, 'bad');
  } finally {
    b.disabled = false;
    b.textContent = label;
  }
};

$('btn-run-maintenance').onclick = async (e) => {
  const b = e.target;
  const label = b.textContent;
  b.disabled = true;
  b.textContent = '运行中…';
  try {
    const r = await api('/api/maintenance/run', { method: 'POST' });
    await loadMaintenance();
    toast(r.busy ? (r.message || '上一次自维护仍在运行，本次已跳过') : '运维分析完成',
      r.busy ? 'warn' : 'ok');
  } catch (err) {
    toast(err.message, 'bad');
  } finally {
    b.disabled = false;
    b.textContent = label;
  }
};

$('btn-refresh-benchmarks').onclick = async (e) => {
  const b = e.target;
  const label = b.textContent;
  b.disabled = true;
  b.textContent = '刷新中…';
  try {
    const r = await api('/api/maintenance/refresh-benchmarks', { method: 'POST' });
    const matched = Object.keys(r.matched || {}).length;
    const ok = matched > 0 || (!r.busy && !(r.errors && r.errors.length));
    const tone = r.busy ? 'warn' : (ok ? 'ok' : 'bad');
    toast(r.summary || '能力分已刷新', tone);
    await loadTasks();
    await loadRecommendations().catch(() => {});
  } catch (err) {
    toast(err.message, 'bad');
  } finally {
    b.disabled = false;
    b.textContent = label;
  }
};

$('maintenance-body').addEventListener('click', async (e) => {
  const ign = e.target.closest('button[data-ignore]');
  if (ign) {
    ign.disabled = true;
    try {
      await api('/api/maintenance/ignore',
        { method: 'POST', body: JSON.parse(ign.dataset.ignore) });
      toast('已忽略该建议，后续运行不再显示');
      await loadMaintenance();
    } catch (err) {
      toast(err.message, 'bad');
      ign.disabled = false;
    }
    return;
  }
  const b = e.target.closest('button[data-apply-suggestion], button[data-apply]');
  if (!b) return;
  b.disabled = true;
  try {
    // data-apply is the legacy channel-only payload; new suggestions carry
    // their full registry/subscription target in data-apply-suggestion.
    const suggestion = b.dataset.applySuggestion
      ? JSON.parse(b.dataset.applySuggestion)
      : { kind: 'add_model', channel: b.dataset.channel,
          models: JSON.parse(b.dataset.apply) };
    const r = await api('/api/maintenance/apply',
      { method: 'POST', body: suggestion });
    if (r.kind === 'add_provider_models') {
      toast(`已将 ${r.added.length} 个模型加入 ${r.provider_id} / ${r.mode}`);
      await loadProviders();
      renderVendors();
    } else if (r.kind === 'add_plan_models') {
      toast(`已将 ${r.added.length} 个模型加入套餐订阅`);
      await loadSubscriptions();
    } else {
      toast(`已为渠道 ${r.channel} 添加 ${r.models.length} 个模型映射`);
      await loadConfig();
      await loadState();
    }
    await loadMaintenance();
  } catch (err) {
    toast(err.message, 'bad');
    b.disabled = false;
  }
});

// ------------------------------------------------------------ self-maintenance
// The 自维护 page surfaces the automation the backend already runs: scores,
// free-quota alignment history and config backups, all previously headless.

// Channel x wire stability score table, straight from the state snapshot.
// scoreBadge() embeds a per-row × reset; delegation lives in bindEvents.
function renderScores() {
  const el = $('score-body');
  if (!el) return;
  const rows = [];
  (state.snapshot?.channels || []).forEach((c) => {
    Object.entries(c.scores || {}).forEach(([wire, score]) => {
      rows.push(`<div class="model-row">
        <code>${esc(c.name)}</code>
        <code>${esc(wire)}</code>
        ${scoreBadge(score, c.name, wire)}
        <span class="sub-note">${score > 0 ? '稳定' : '不稳定'} · ${score <= -3 ? '已沉底，衰减回升后归位' : '按链顺序参与调度'}</span>
      </div>`);
    });
  });
  el.innerHTML = rows.length ? rows.join('')
    : '<div class="chart-empty">还没有稳定性评分记录。服务成功 +1、非额度类失败 −5，产生请求后按渠道×模型自动累计并按半衰期衰减。</div>';
}

$('btn-reset-all-scores').onclick = async () => {
  if (!(await askConfirm('重置全部评分',
    '确认清空所有渠道×模型的稳定性评分？分数会随后续请求重新积累。'))) return;
  try {
    const r = await api('/api/score/reset', { method: 'POST', body: {} });
    toast(`已重置 ${r.removed} 条评分`);
    await loadState();
  } catch (err) { toast(err.message, 'bad'); }
};

async function loadFreeAlignLogs() {
  markLoading('freealign-body');
  state.freealignLogs = await api('/api/freealign/logs');
  renderFreeAlignLogs();
}

function renderFreeAlignLogs() {
  const data = state.freealignLogs;
  if (!data) return;
  const align = state.maintenance?.free_align;
  $('freealign-note').textContent =
    `调度：${align && align.enabled ? `每 ${align.hours} 小时` : '未启用（defaults.free_align_hours 为 0）'}`
    + ` · 历史来源：${data.source === 'file' ? 'freealign.jsonl' : '本次进程内存'}`
    + (data.has_more ? ' · 更早记录未加载' : '');
  const logs = data.logs || [];
  const box = $('freealign-body');
  if (!logs.length) {
    box.innerHTML = '<p class="sub-note">还没有对齐记录。点「立即对齐免费额度」手动触发一次，'
      + '或等定时任务运行后这里会留档每一次结果。</p>';
    return;
  }
  box.innerHTML = logs.map((r) => {
    const when = r.ts || (r.finished_at
      ? new Date(r.finished_at * 1000).toLocaleString() : '');
    const aligned = (r.aligned || []).map((a) =>
      `<strong>${esc(a.channel)}</strong>：${(a.models || []).length} 个免费模型${a.changed ? '（映射已更新）' : '（无变化）'}`);
    const head = `<div class="maint-report"><div class="maint-head"><strong>${esc(when)}</strong>`
      + `<span class="sub-note">${esc(MAINT_TRIGGER[r.trigger] || r.trigger || '')}</span></div>`;
    const rows = [];
    if (aligned.length) {
      rows.push(maintItem('对齐', 'active', aligned.join('；')));
    } else {
      rows.push(maintItem('对齐', 'unknown', '本次没有带免费额度工具的免费渠道'));
    }
    (r.alerts || []).forEach((a) => {
      rows.push(maintItem('注意', 'expired',
        `${a.channel ? `<strong>${esc(a.channel)}</strong> ` : ''}${esc(a.message)}`));
    });
    return head + rows.join('') + '</div>';
  }).join('');
}

$('btn-run-freealign').onclick = async (e) => {
  const b = e.target;
  const label = b.textContent;
  b.disabled = true;
  b.textContent = '对齐中…';
  try {
    const r = await api('/api/freealign/run', { method: 'POST' });
    if (r.busy) {
      toast(r.message || '上一次自维护仍在运行，本次对齐已跳过', 'warn');
      return;
    }
    const changed = Object.keys(r.patch || {}).length;
    toast(changed
      ? `免费额度对齐完成：${changed} 个渠道映射已更新（原配置已备份）`
      : '免费额度对齐完成：没有需要更新的映射');
    await loadMaintenance();
    await loadFreeAlignLogs();
  } catch (err) {
    toast(err.message, 'bad');
  } finally {
    b.disabled = false;
    b.textContent = label;
  }
};

$('btn-refresh-freealign').onclick = () => Promise.all([loadMaintenance(), loadFreeAlignLogs()])
  .catch((e) => toast(e.message, 'bad'));

async function loadBackups() {
  markLoading('backup-body');
  state.backups = await api('/api/backups');
  renderBackups();
}

const BACKUP_TAGS = {
  maintenance: '自动运维', freealign: '免费额度对齐',
  suggestion: '建议采纳', restore: '恢复前快照',
};

function renderBackups() {
  const data = state.backups;
  if (!data) return;
  const box = $('backup-body');
  const backups = data.backups || [];
  box.innerHTML = backups.length ? backups.map((b) => `
    <div class="model-row">
      <code>${esc(b.file)}</code>
      <span class="tag unknown">${esc(BACKUP_TAGS[b.tag] || b.tag)}</span>
      <span class="sub-note">${new Date(b.mtime * 1000).toLocaleString()} · ${(b.size / 1024).toFixed(1)} KB</span>
      <button class="btn small ghost" data-restore-tag="${esc(b.tag)}">恢复</button>
    </div>`).join('')
    : '<p class="sub-note">还没有备份文件。自动运维或免费额度对齐改写配置前会自动生成。</p>';
}

$('backup-body').addEventListener('click', async (e) => {
  const b = e.target.closest('button[data-restore-tag]');
  if (!b) return;
  const tag = b.dataset.restoreTag;
  const ok = await askConfirmTyped({ title: '恢复备份',
    message: `用备份「${tag}」覆盖当前配置？当前配置会先存为「恢复前快照」，随时可再换回来。`,
    expected: '恢复' });
  if (!ok) return;
  b.disabled = true;
  try {
    await api('/api/backups/restore', { method: 'POST', body: { tag } });
    toast(`已恢复备份「${tag}」`);
    await loadConfig();
    await loadState();
    await loadBackups();
  } catch (err) {
    toast(err.message, 'bad');
    b.disabled = false;
  }
});

// ---- whole-machine migration: one zip with config + member keys +
// subscriptions + usage. The bundle carries plaintext secrets, so both
// directions warn; import always keeps the local management password.
async function exportMigration() {
  try {
    const payload = await api('/api/migration/export');
    const bin = atob(payload.data);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    const blob = new Blob([bytes], { type: 'application/zip' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = payload.filename || 'facet-migration.zip';
    a.click();
    URL.revokeObjectURL(url);
    toast(`迁移包已导出（含 ${(payload.contents || []).length} 个文件）。${payload.note || ''}`, 'warn');
  } catch (err) {
    toast(err.message, 'bad');
  }
}

async function importMigration(file) {
  const dataUrl = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(new Error('读取文件失败'));
    reader.readAsDataURL(file);
  });
  const data = dataUrl.split(',', 2)[1] || '';
  const ok = await askConfirmTyped({ title: '导入迁移包',
    message: '将用迁移包覆盖本机的配置、成员密钥、订阅账号与用量数据（覆盖前自动备份为 *.migration.bak）。'
      + '本机的管理密码保持不变；改动立即生效，无需重启。',
    expected: '导入' });
  if (!ok) return;
  try {
    const result = await api('/api/migration/import', { method: 'POST', body: { data } });
    (result.warnings || []).forEach((w) => toast(w, 'warn'));
    toast(`迁移完成：${(result.imported || []).join('、') || '无变更'}`);
    await loadConfig();
    await loadState();
    await loadMaintenance().catch(() => {});
  } catch (err) {
    toast(err.message, 'bad');
  }
}

$('btn-migration-export').onclick = exportMigration;
$('btn-migration-import').onclick = () => $('migration-file').click();
$('migration-file').addEventListener('change', async (e) => {
  const file = e.target.files && e.target.files[0];
  e.target.value = '';
  if (file) await importMigration(file).catch((err) => toast(err.message, 'bad'));
});

// Task-based user manual (docs/user-guide.md) in an overlay, reachable from
// every page via the header button. Served through the whitelisted
// /api/guide?doc=user-guide route, so nothing outside docs/ can be read.
$('btn-user-guide').onclick = async () => {
  try {
    const res = await api('/api/guide?doc=user-guide');
    openModal('用户手册', res && res.available
      ? `<div class="guide-body">${renderMarkdown(res.markdown)}</div>`
      : '<p class="hint">用户手册不可用：docs/user-guide.md 未随安装打包。</p>');
  } catch (err) {
    toast(err.message, 'bad');
  }
};

async function loadMaintLogs() {
  markLoading('maintlog-body');
  state.maintlog = await api('/api/maintenance/logs');
  renderMaintLogs();
}

const MAINT_LOG_CHIPS = [
  ['applied', '应用', 'active'], ['suggestions', '建议', 'unknown'],
  ['alerts', '注意', 'expired'], ['llm_notes', 'AI 备注', 'active'],
];

function renderMaintLogs() {
  const data = state.maintlog;
  if (!data) return;
  const logs = data.logs || [];
  const body = $('maintlog-body');
  if (!logs.length) {
    $('maintlog-note').textContent = '';
    body.innerHTML = '<p class="sub-note">还没有维护日志。每次「自动运维」运行（定时或手动）'
      + '完成后都会在这里留档。</p>';
    return;
  }
  $('maintlog-note').textContent = `显示最近 ${logs.length} 次运行`
    + (data.has_more ? ' · 更早的记录未加载' : '');
  body.innerHTML = logs.map((r) => {
    const chips = MAINT_LOG_CHIPS
      .map(([k, label, cls]) => (r[k] || []).length
        ? `<span class="tag ${cls}">${label} ${(r[k] || []).length}</span>` : '')
      .join('');
    const rows = maintReportRows(r, false);
    return `<details class="maint-log"><summary>${maintReportHead(r)}`
      + `<span class="maint-chips">${chips}</span></summary>`
      + '<div class="maint-log-body">'
      + (rows.length ? rows.join('') : '<p class="sub-note">本次运行未发现需要处理的变更。</p>')
      + '</div></details>';
  }).join('');
}

$('btn-refresh-maintlog').onclick = () =>
  loadMaintLogs().catch((e) => toast(e.message, 'bad'));

$('btn-quickstart').onclick = () => switchPage('quickstart');

$('btn-api-key-create').onclick = async () => {
  const answer = await askText({
    title: '生成新 API Key',
    message: '给这个 Key 起个名字（工具名或成员名），方便之后暂停或删除。',
    confirmText: '生成',
  });
  if (!answer || !answer.value.trim()) return;
  try {
    await api('/api/keys', { method: 'POST', body: { name: answer.value.trim() } });
    await loadApiKeys();
    toast('已生成新 Key，点击表格中的 Key 即可复制');
  } catch (e) {
    toast(e.message, 'bad');
  }
};

$('btn-copy-master').onclick = () => {
  const value = $('master-key-value').dataset.copy || '';
  if (value) copyText(value); else toast('当前没有配置主密钥', 'warn');
};

$('btn-toggle-master').onclick = async () => {
  const pass = $('master-admin-pass').value.trim();
  if (!pass) { toast('请先填写管理密码', 'bad'); return; }
  const enabled = $('master-key-value').dataset.enabled === '1';
  if (enabled && !(await askConfirm('暂停主密钥',
    '暂停后，用主密钥发起的调用会立即返回 401；已签发的成员 API Key 不受影响。确定暂停？'))) return;
  try {
    const res = await api('/api/master-key', {
      method: 'POST', body: { action: enabled ? 'pause' : 'enable', admin_key: pass },
    });
    // Keyless console leaving keyless mode: the server seeds an admin_key so
    // the management API does not lock out — take it over in this browser.
    if (res.admin_key) { state.adminKey = res.admin_key; storeKey('admin', res.admin_key, true); }
    $('master-admin-pass').value = '';
    toast(enabled ? '主密钥已暂停' : '主密钥已启用');
    await loadApiKeys();
  } catch (e) {
    toast(e.message, 'bad');
  }
};

$('btn-rotate-master').onclick = async () => {
  const pass = $('master-admin-pass').value.trim();
  const newKey = $('master-new-key').value.trim();
  if (!pass) { toast('请先填写管理密码', 'bad'); return; }
  if (newKey && newKey.length < 8) { toast('新主密钥至少 8 个字符', 'bad'); return; }
  if (!(await askConfirm('更换主密钥', newKey
    ? '旧主密钥将立即失效，仍在用旧密钥的工具需要改用新密钥。确定更换？'
    : '留空将随机生成一个新主密钥，旧主密钥立即失效。确定更换？'))) return;
  const oldMaster = $('master-key-value').dataset.copy || '';
  try {
    const res = await api('/api/master-key', {
      method: 'POST', body: { action: 'rotate', key: newKey, admin_key: pass },
    });
    // Only follow the rotation when this browser itself signs in with the
    // master key; a member key keeps its own identity and attribution.
    if (!state.key || state.key === oldMaster) {
      state.key = res.api_key;
      storeKey('gateway', state.key, true);
    }
    // Keyless console leaving keyless mode: the server seeds an admin_key so
    // the management API does not lock out — take it over in this browser.
    if (res.admin_key) { state.adminKey = res.admin_key; storeKey('admin', res.admin_key, true); }
    $('master-admin-pass').value = '';
    $('master-new-key').value = '';
    toast('主密钥已更换');
    await loadApiKeys();
  } catch (e) {
    toast(e.message, 'bad');
  }
};

$('btn-admin-key-save').onclick = async () => {
  const oldKey = $('admin-old-key').value.trim();
  const newKey = $('admin-new-key').value.trim();
  const again = $('admin-new-key2').value.trim();
  if (!oldKey) { toast('请填写当前管理密钥', 'bad'); return; }
  if (!newKey) { toast('请填写新管理密钥', 'bad'); return; }
  if (newKey !== again) { toast('两次输入的新密钥不一致', 'bad'); return; }
  try {
    const res = await api('/api/admin/key', {
      method: 'POST', body: { key: newKey, old_key: oldKey },
    });
    state.adminKey = res.admin_key;
    storeKey('admin', res.admin_key, true);
    ['admin-old-key', 'admin-new-key', 'admin-new-key2'].forEach((id) => { $(id).value = ''; });
    toast('管理密钥已更新，本浏览器已自动切换');
    loadState().catch(() => {});
  } catch (e) {
    toast(e.message, 'bad');
  }
};

async function loadReport(month) {
  markLoading('report-body', 6);
  state.report = await api(month ? `/api/report/${encodeURIComponent(month)}` : '/api/report');
  renderReport();
}

function renderReport() {
  const r = state.report;
  if (!r) return;
  const cost = Object.entries(r.currency_totals || {})
    .map(([code, amount]) => `${amount} ${code}`).join(' / ') || '—';
  $('report-note').textContent = `${r.month} · ${r.active_days} 天有用量 · ${r.note}`;
  $('report-metrics').innerHTML = [
    ['月等效成本', cost, ''],
    ['请求 / 成功 / 失败', `${Number(r.total.requests).toLocaleString()} / ${Number(r.total.success).toLocaleString()} / ${Number(r.total.failed).toLocaleString()}`, ''],
    ['Tokens', r.total.tokens.toLocaleString(), ''],
    ['渠道数', r.channels.length, ''],
  ].map(([label, value, cls]) =>
    `<div class="metric"><div class="label">${esc(label)}</div><div class="value ${cls}">${esc(value)}</div></div>`).join('');
  $('report-body').innerHTML = r.subscriptions.length
    ? r.subscriptions.map((s) => `<tr>
        <td><strong>${esc(s.vendor)}</strong><br><span class="sub-note">${esc(s.account) || '—'}</span></td>
        <td>${esc(s.plan)}<br><span class="sub-note">${esc(s.tier) || '未填档位'}</span></td>
        <td>${esc(s.monthly_equivalent?.amount ?? '—')} ${esc(s.currency)}</td>
        <td>${Number(s.usage.requests).toLocaleString()} / ${Number(s.usage.failed).toLocaleString()}</td>
        <td>${s.usage.tokens.toLocaleString()}</td>
        <td class="${s.quota_ratio !== null && s.quota_ratio !== undefined && s.quota_ratio <= 0.15 ? 'quota-low' : 'sub-note'}">${s.quota_remaining === null || s.quota_remaining === undefined ? '—' : esc(s.quota_remaining + ' ' + (s.quota_unit || ''))}</td>
      </tr>`).join('')
    : '<tr><td colspan="6" class="sub-note">还没有订阅记录</td></tr>';
  $('report-channels').innerHTML = '渠道用量：' + (r.channels.map((c) =>
    `<a href="javascript:void(0)" data-goto-tab="channels" data-goto-channel="${esc(c.name)}">${esc(c.name)} ${Number(c.requests).toLocaleString()} 次 / ${esc(c.tokens)} tokens${c.linked ? '' : '（未关联订阅）'}</a>`).join(' · ') || '暂无');
}

$('btn-load-report').onclick = () => loadReport($('report-month').value).catch((e) => toast(e.message, 'bad'));
$('report-month').onchange = () => {
  rememberSelection('facet_report_month', $('report-month').value);
  loadReport($('report-month').value).catch((e) => toast(e.message, 'bad'));
};

function renderAll() {
  renderChannels();
  renderRoutes();
  renderSummary();
  renderStatus();
  renderSubscriptions();
  renderVendors();
  renderBanner();
  renderUsage();
  renderNotifications();
  renderModels();
  renderRequests();
  renderReport();
  renderScores();
}

let modalReturnFocus = null;

// 编辑弹窗防误丢：打开时快照表单，关闭时内容变了先确认。快照按 DOM 顺序
// 取全部输入，天然覆盖渠道编辑器的动态行与目录复选框。只有编辑器
// （armDirtyGuard）有守卫；其他弹窗经 openModal 清守卫后不受影响。
let modalDirtyGuard = null;

function formSnapshot(form) {
  return JSON.stringify(Array.from(form.querySelectorAll('input, select, textarea'))
    .map((el) => (el.type === 'checkbox' ? el.checked : el.value)));
}

function armDirtyGuard(formId) {
  const form = $(formId);
  modalDirtyGuard = form ? formSnapshot(form) : null;
}

function openModal(title, html) {
  modalDirtyGuard = null;
  $('modal-title').textContent = title;
  $('modal-body').innerHTML = html;
  $('modal').hidden = false;
  modalReturnFocus = document.activeElement;
  const target = $('modal').querySelector('.modal input, .modal select, .modal textarea')
    || $('modal').querySelector('.modal button');
  if (target) target.focus();
}

function closeModal(force = false) {
  if (!force && modalDirtyGuard) {
    const form = $('modal').querySelector('form');
    if (form && formSnapshot(form) !== modalDirtyGuard) {
      askConfirm('有未保存的修改', '关闭后将丢失这些修改，确定要放弃吗？').then((ok) => {
        if (ok) closeModal(true);
      });
      return;
    }
  }
  modalDirtyGuard = null;
  $('modal').hidden = true;
  closeGuideOverlay();
  if (modalReturnFocus && modalReturnFocus.focus) modalReturnFocus.focus();
  modalReturnFocus = null;
}

const field = (label, name, value, opts = {}) => `
  <div class="field ${opts.wide ? 'wide' : ''}">
    <label for="f-${name}">${label}</label>
    ${opts.textarea
      ? `<textarea id="f-${name}" name="${name}" rows="${opts.rows || 4}">${esc(value)}</textarea>`
      : `<input id="f-${name}" name="${name}" type="${opts.type || 'text'}" value="${esc(value)}" ${opts.type === 'number' ? 'min="0"' : ''} placeholder="${esc(opts.placeholder || '')}">`}
    ${opts.hint ? `<small class="hint">${esc(opts.hint)}</small>` : ''}
  </div>`;

function draftChannelFromEditor() {
  const f = $('editor-form');
  const val = (n) => (f.elements.namedItem(n)?.value ?? '').trim();
  const rate = {};
  ['rpm', 'rpd', 'tpm', 'tpd'].forEach((k) => { if (val(k)) rate[k] = Number(val(k)); });
  // Typed vendor-management credentials (IAM AK/SK) travel with the draft so
  // a catalog pull uses them immediately, before the channel is saved.
  const provider = val('provider');
  const creds = {};
  if (provider) {
    f.querySelectorAll('#vendor-credentials [data-cred-env]').forEach((inp) => {
      const v = inp.value.trim();
      if (v) creds[inp.dataset.credEnv] = v;
    });
  }
  return {
    name: val('name'), protocol: val('protocol'), base_url: val('base_url'),
    api_key: val('api_key') || '***',
    priority: Number(val('priority') || 100),
    cooldown_minutes: Number(val('cooldown_minutes') || 300),
    rate, models: parseModels(val('models')),
    enabled: f.elements.namedItem('enabled').checked,
    provider,
    mode: val('mode'),
    // tier/account 参与拉取路径选择（免费额度清单、账号凭据），必须随草稿带上
    ...(val('tier') ? { tier: val('tier') } : {}),
    ...(val('account') ? { account: val('account') } : {}),
    ...(val('business_line') ? { business_line: val('business_line') } : {}),
    ...(Object.keys(creds).length ? { credentials: { [provider]: creds } } : {}),
    ...(val('upstream_path') ? { upstream_path: val('upstream_path') } : {}),
    ...(val('proxy') ? { proxy: val('proxy') } : {}),
  };
}

function showTestResult(results, note) {
  const box = $('test-result');
  if (!box) return;
  box.hidden = false;
  if (!results) {
    box.className = 'test-result';
    box.textContent = note || '';
    return;
  }
  box.innerHTML = results.map((r) => {
    const ok = !!r.ok;
    const head = [r.name || '渠道', r.http_status ? 'HTTP ' + r.http_status : '',
      r.latency_ms != null ? r.latency_ms + 'ms' : '', r.model ? '模型 ' + r.model : '']
      .filter(Boolean).join(' · ');
    const detail = ok
      ? (r.reply ? '回复：' + r.reply : '上游返回成功')
      : ((r.error || '未知错误') + (r.hint ? ' — ' + r.hint : ''));
    const meta = [r.url && 'URL ' + r.url,
      r.auth && (r.auth === 'none' ? '未携带密钥' : '已携带密钥（' + r.auth + '）')]
      .filter(Boolean).join(' · ');
    const keyNote = r.key && r.key.note
      ? `<div class="test-key">密钥解析：${esc(r.key.note)}</div>` : '';
    const debug = r.debug
      ? `<details class="test-debug"><summary>查看请求 / 响应明细</summary><pre>${esc(JSON.stringify({ key: r.key, ...r.debug }, null, 2))}</pre></details>`
      : '';
    return `<div class="test-line"><div class="test-head ${ok ? 'ok' : 'bad'}">${ok ? '✓' : '✗'} ${esc(head)}</div><div class="test-detail">${esc(detail)}</div>${meta ? `<div class="test-meta">${esc(meta)}</div>` : ''}${keyNote}${debug}</div>`;
  }).join('') + (note ? `<div class="test-note">${esc(note)}</div>` : '');
  box.className = 'test-result';
}

async function runProbe(button, channels, model) {
  const label = button.textContent;
  button.disabled = true;
  button.textContent = '测试中…';
  showTestResult(null, '正在发起最小请求，请稍候…');
  try {
    const body = { channels };
    if (model) body.model = model;
    const data = await api('/api/test/channels', { method: 'POST', body });
    showTestResult(data.results || [], data.note);
    toast(data.ok ? '测试通过' : '测试未通过，查看详情', data.ok ? 'ok' : 'bad');
  } catch (err) {
    const hint = /未授权|401/.test(err.message)
      ? '请从左侧菜单打开「管理密钥」页填入 listen.admin_key（管理密码）后重试'
      : '';
    showTestResult([{ ok: false, name: '请求失败', error: err.message, hint }], null);
    toast(err.message, 'bad');
  } finally {
    button.disabled = false;
    button.textContent = label;
  }
}

function testChannelEditor() {
  const model = ($('editor-test-model')?.value || '').trim();
  return runProbe($('editor-test'), [draftChannelFromEditor()], model);
}

// Row-level probe: tests the saved channel (bare name resolves server-side)
// with its persisted test model; a passing probe clears a live cooldown.
async function testChannelRow(button, i) {
  const c = state.config.channels[i];
  if (!c) return;
  const label = button.textContent;
  button.disabled = true;
  button.textContent = '测试中…';
  try {
    const body = { channels: [c.name] };
    if (c.test_model) body.model = c.test_model;
    const data = await api('/api/test/channels', { method: 'POST', body });
    const r = (data.results || [])[0] || {};
    if (!r.ok) throw new Error(r.error || '测试未通过');
    const st = (state.snapshot?.channels || []).find((x) => x.name === c.name);
    let extra = '';
    if (st && (st.cooling || (st.cooling_seconds || 0) > 0)) {
      await api('/api/channels/' + encodeURIComponent(c.name) + '/reset', { method: 'POST' });
      extra = '，已解除冷却';
      await loadState();
    }
    const bits = [r.model ? '模型 ' + r.model : '',
      r.latency_ms != null ? r.latency_ms + 'ms' : ''].filter(Boolean);
    toast(`${c.name} 测试通过${bits.length ? '（' + bits.join(' · ') + '）' : ''}${extra}`, 'ok');
  } catch (err) {
    toast(`${c.name} 测试失败：${err.message}`, 'bad');
  } finally {
    button.disabled = false;
    button.textContent = label;
  }
}

async function fetchChannelModels() {
  const button = $('editor-fetch-models');
  const list = $('catalog-list');
  if (!button || !list) return;
  const label = button.textContent;
  button.disabled = true;
  button.textContent = '拉取中…';
  list.hidden = true;
  list.innerHTML = '';
  try {
    const result = await api('/api/probe/models',
      { method: 'POST', body: { channel: draftChannelFromEditor() } });
    if (!result.ok) {
      throw new Error((result.error || '拉取失败') + (result.hint ? ' — ' + result.hint : ''));
    }
    renderCatalogList(result.models || []);
    const where = result.source === 'registry' ? '（厂家套餐清单）'
      : result.source === 'ark-quota' ? '（协作奖励免费额度清单）'
      : result.source === 'free-quota' ? '（免费额度清单）' : '';
    toast(`拉取成功：${result.count} 个模型${where}`);
    if (result.hint && !(result.models || []).length) {
      // quota-driven pulls legitimately return an empty list (quota used up);
      // the vendor's own reason beats the generic "empty list" note below.
      list.hidden = false;
      list.innerHTML = `<div class="hint">${esc(result.hint)}</div>`;
    }
  } catch (err) {
    list.hidden = false;
    list.innerHTML = `<div class="hint">${esc(err.message)}</div>`;
    toast(err.message, 'bad');
  } finally {
    button.disabled = false;
    button.textContent = label;
  }
}

function renderCatalogList(models) {
  const list = $('catalog-list');
  if (!list) return;
  if (!models.length) {
    list.hidden = false;
    list.innerHTML = '<div class="hint">上游返回了空清单，请确认该密钥有模型权限</div>';
    return;
  }
  // No manual one-by-one picking: pre-check what is already mapped, take
  // everything on small catalogs (plan bridges), and on big aggregators
  // default to the free ids. The filter and bulk buttons cover the rest.
  // When a linked subscription lists plan models, those win: pre-check the
  // plan intersection instead of the ≤30 / :free heuristic, and tag hits.
  const current = parseModels($('editor-form').elements.namedItem('models').value);
  const mapped = new Set(Object.keys(current).filter((k) => k !== 'auto' && k !== '*'));
  const channelName = ($('editor-form').elements.namedItem('name')?.value || '').trim();
  // Subscriptions link channels by id; accept the name too for legacy rows.
  const channelId = String((state.config?.channels || [])
    .find((c) => String(c.name) === channelName)?.id || '');
  const channelRefs = new Set([channelName, channelId].filter(Boolean));
  const planModels = new Set();
  (state.subs?.subscriptions || []).forEach((rec) => {
    if ((rec.channels || []).some((r) => channelRefs.has(String(r))) ||
        (rec.channel_names || []).includes(channelName)) {
      (Array.isArray(rec.models) ? rec.models : []).forEach((m) => planModels.add(String(m)));
    }
  });
  // Registry models for the channel's vendor + billing mode count as plan
  // models too: same 套餐 tag, same pre-check behaviour.
  const regMode = registryMode(
    $('editor-form').elements.namedItem('provider')?.value || '',
    $('editor-form').elements.namedItem('mode')?.value || '');
  (regMode?.models || []).forEach((m) => planModels.add(String(m)));
  const inPlan = planModels.size > 0;
  const precheck = (m) => inPlan
    ? (mapped.has(m) || planModels.has(m))
    : (mapped.has(m) || models.length <= 30 || isFreeModelId(m));
  list.hidden = false;
  list.innerHTML = `
    <div class="test-row" style="margin-top:8px">
      <input id="catalog-filter" type="text" placeholder="输入关键字筛选，如 free / qwen" autocomplete="off">
      <button type="button" class="btn small" data-cat="all">全选</button>
      <button type="button" class="btn small" data-cat="none">全不选</button>
      <button type="button" class="btn small" data-cat="free">只选免费</button>
      ${inPlan ? '<button type="button" class="btn small" data-cat="plan">只选套餐内</button>' : ''}
      <button type="button" class="btn small ghost" id="catalog-probe"
        title="对勾选的模型逐个发一次 ping（单模型 10 秒超时），不可用的自动取消勾选">试通勾选</button>
    </div>
    <div id="catalog-items">${models.map((m) =>
      `<label class="pick"><input type="checkbox" value="${esc(m)}" ${precheck(m) ? 'checked' : ''}><span><strong>${esc(m)}</strong>${planModels.has(m) ? ' <span class="tag plan">套餐</span>' : ''}</span></label>`
    ).join('')}</div>
    <p class="hint" id="catalog-empty" hidden>没有匹配的模型 <button type="button" class="btn small ghost" data-clear-filter="catalog-filter">清除筛选</button></p>
    <div class="test-row"><button type="button" class="btn small" id="catalog-apply">把勾选写入模型映射</button><span class="hint" id="catalog-count"></span></div>`;
  const boxes = () => Array.from(list.querySelectorAll('#catalog-items input[type="checkbox"]'));
  const visible = () => boxes().filter((b) => b.parentElement.style.display !== 'none');
  const count = () => {
    $('catalog-count').textContent =
      `已勾选 ${boxes().filter((b) => b.checked).length} / ${models.length} 个`;
  };
  $('catalog-filter').addEventListener('input', debounce(() => {
    const kw = $('catalog-filter').value.trim().toLowerCase();
    let shown = 0;
    boxes().forEach((b) => {
      const hit = (!kw || b.value.toLowerCase().includes(kw));
      b.parentElement.style.display = hit ? '' : 'none';
      if (hit) shown++;
    });
    const empty = $('catalog-empty');
    if (empty) empty.hidden = shown > 0;
  }));
  list.querySelectorAll('[data-cat]').forEach((b) => {
    b.onclick = () => {
      if (b.dataset.cat === 'none') boxes().forEach((x) => { x.checked = false; });
      else if (b.dataset.cat === 'free') visible().forEach((x) => { x.checked = isFreeModelId(x.value); });
      else if (b.dataset.cat === 'plan') visible().forEach((x) => { x.checked = planModels.has(x.value); });
      else visible().forEach((x) => { x.checked = true; });
      count();
    };
  });
  count();
  $('catalog-apply').onclick = applyCatalogSelection;
  $('catalog-probe').onclick = probeCheckedCatalog;
}

// 试通勾选的目录模型（复用向导自动选型的轮询语义）：每批发 8 个草稿
// （服务端一次上限，4 路并发），单模型 10 秒超时；结果按序号对齐回填。
// 失败项自动取消勾选并标 ✗，之后「把勾选写入模型映射」就只写可用的。
async function probeCheckedCatalog() {
  const list = $('catalog-list');
  const boxes = () => Array.from(
    list.querySelectorAll('#catalog-items input[type="checkbox"]'));
  const refreshCount = () => {
    $('catalog-count').textContent =
      `已勾选 ${boxes().filter((b) => b.checked).length} / ${boxes().length} 个`;
  };
  const btn = $('catalog-probe');
  if (!btn || btn.disabled) return;
  const targets = boxes().filter((b) => b.checked).map((b) => b.value);
  if (!targets.length) { toast('先勾选要测试的模型', 'bad'); return; }
  const draft = draftChannelFromEditor();
  if (!draft.name) {
    toast('先填渠道名称再试通（已保存的渠道按名字找回密钥）', 'bad');
    return;
  }
  btn.disabled = true;
  const label = btn.textContent;
  const results = new Map();
  const CHUNK = 8;
  try {
    for (let i = 0; i < targets.length; i += CHUNK) {
      const chunk = targets.slice(i, i + CHUNK);
      $('catalog-count').textContent =
        `试通中 ${Math.min(i + CHUNK, targets.length)} / ${targets.length}…`;
      const r = await api('/api/test/channels', {
        method: 'POST',
        body: { timeout: 10, channels: chunk.map((m) => ({
          ...draft, models: { auto: m },
        })) },
      });
      if (!r.results || r.results.length !== chunk.length) {
        throw new Error(r.error || '试通请求返回异常');
      }
      r.results.forEach((res, j) => results.set(chunk[j], res));
    }
  } catch (err) {
    toast(err.message, 'bad');
    return;
  } finally {
    btn.disabled = false;
    btn.textContent = label;
  }
  let okCount = 0;
  boxes().forEach((b) => {
    const res = results.get(b.value);
    if (!res) return;
    const span = b.parentElement.querySelector('span');
    span.querySelectorAll('.tag.probe-ok, .tag.probe-bad').forEach((t) => t.remove());
    if (res.ok) {
      okCount += 1;
      span.insertAdjacentHTML('beforeend', ' <span class="tag probe-ok">可用</span>');
    } else {
      b.checked = false;
      const why = String(res.error || '失败').replace(/\s+/g, ' ').slice(0, 140);
      span.insertAdjacentHTML('beforeend',
        ` <span class="tag probe-bad" title="${esc(why)}">不可用</span>`);
    }
  });
  refreshCount();
  const bad = results.size - okCount;
  toast(`试通完成：可用 ${okCount}，不可用 ${bad}${bad ? '（已取消勾选）' : ''}`,
    bad ? 'warn' : 'ok');
}

function applyCatalogSelection() {
  const f = $('editor-form');
  const modelsField = f.elements.namedItem('models');
  const current = parseModels(modelsField.value);
  // 空值行（如历史遗留的「auto=」）不保留：保存校验也不放行，留着只会卡提交。
  const keep = Object.entries(current).filter(([k, v]) =>
    k === '*' || (!!v && (k === 'auto' || k !== v)));
  const boxes = Array.from(
    $('catalog-list').querySelectorAll('#catalog-items input[type="checkbox"]'));
  const picked = boxes.filter((b) => b.checked).map((b) => b.value);
  const merged = Object.fromEntries(keep);
  picked.forEach((m) => { merged[m] = m; });
  // auto 没有落点时指向第一个勾选的模型，优先试通打勾的——与向导自动
  // 选型同一口径：auto 请求有实测可用的上游，而不是空着卡保存。
  if (!merged.auto && picked.length) {
    const okSet = new Set(boxes
      .filter((b) => b.checked && b.parentElement.querySelector('.tag.probe-ok'))
      .map((b) => b.value));
    merged.auto = picked.find((m) => okSet.has(m)) || picked[0];
  }
  modelsField.value = serializeModels(merged);
  renderModelTierRows();
  toast(`已写入 ${picked.length} 个模型${merged.auto ? `，auto → ${merged.auto}` : ''}，记得保存渠道`);
}

function testSubscriptionEditor() {
  const f = $('sub-form');
  const refs = pickedChannels(f);
  if (!refs.length) return toast('请先勾选关联渠道', 'bad');
  const drafts = refs.map((ref) =>
    (state.config?.channels || []).find((c) => String(c.id || c.name) === ref) || ref);
  return runProbe($('sub-test'), drafts, '');
}

// Per-model tier marks, kept in sync with the models textarea. auto/* are
// scheduling directives rather than real models and never get a mark.
function renderModelTierRows() {
  const box = $('model-tier-rows');
  if (!box) return;
  const prev = Object.fromEntries(
    Array.from(box.querySelectorAll('select')).map((s) => [s.dataset.model, s.value]));
  const saved = state.editing >= 0
    ? (state.config.channels[state.editing].tiers || {}) : {};
  const names = [];
  const seen = new Set();
  ($('f-models').value || '').split('\n').forEach((line) => {
    const s = line.trim();
    const i = s.indexOf('=');
    if (i < 1) return;
    const k = s.slice(0, i).trim();
    if (!k || k === 'auto' || k === '*' || seen.has(k)) return;
    seen.add(k);
    names.push(k);
  });
  if (!names.length) {
    refreshTestModelList(names);
    box.innerHTML = '<small class="hint">模型映射中还没有可标注的模型。</small>';
    return;
  }
  refreshTestModelList(names);
  box.innerHTML = names.map((m) => {
    const cur = prev[m] ?? saved[m] ?? '';
    return `<div class="tier-row"><code>${esc(m)}</code>
      <select data-model="${esc(m)}">
        <option value="" ${!cur ? 'selected' : ''}>跟随默认</option>
        <option value="free" ${cur === 'free' ? 'selected' : ''}>免费</option>
        <option value="paid" ${cur === 'paid' ? 'selected' : ''}>收费</option>
      </select></div>`;
  }).join('');
}

// One-time per-model allowance packs (中国电信 style): every row is
// model -> {tokens, expires}. Options follow the models textarea like the tier
// rows; a saved pack whose model left the mapping keeps its row (the stale
// name stays selectable) so it is visible and removable instead of silently
// dropped on the next save.
function modelQuotaOptions(current) {
  const names = [];
  const seen = new Set();
  ($('f-models').value || '').split('\n').forEach((line) => {
    const s = line.trim();
    const i = s.indexOf('=');
    if (i < 1) return;
    [s.slice(0, i).trim(), s.slice(i + 1).trim()].forEach((n) => {
      if (!n || n === '*' || n === 'auto' || seen.has(n)) return;
      seen.add(n);
      names.push(n);
    });
  });
  if (current && !seen.has(current)) names.unshift(current);
  return names.map((n) =>
    `<option value="${esc(n)}" ${n === current ? 'selected' : ''}>${esc(n)}</option>`).join('');
}

// Live consumption of a registered pack, read from the maintenance snapshot —
// the same numbers the free-models page shows. Empty when the snapshot has not
// been loaded yet or the model carries no local limit: the row then just shows
// its editable fields.
function modelQuotaUsageHTML(channelName, model) {
  const chans = ((state.maintenance || {}).free_models || {}).channels || [];
  const ch = chans.find((c) => c.name === channelName);
  const entry = ch && (ch.models || []).find((m) => m.model === model);
  const q = entry && entry.quota;
  if (!q || q.limit_tokens == null) return '';
  const bits = [`已用 ${Number(q.used_tokens || 0).toLocaleString()} / `
    + `${Number(q.limit_tokens).toLocaleString()} tok`];
  if (q.remaining_tokens != null) {
    bits.push(`剩 ${Number(q.remaining_tokens).toLocaleString()}`);
  }
  if (q.expired) bits.push('<span class="tag expired">已过期</span>');
  else if (q.exhausted) bits.push('<span class="tag expired">已用完</span>');
  else if (q.warning) bits.push('<span class="tag expiring">临近上限</span>');
  return `<div class="sub-note mq-usage">${bits.join(' · ')}</div>`;
}

function modelQuotaRowHTML(model, pack, channelName = '') {
  const q = pack || {};
  return `<div class="mq-wrap"><div class="mq-row">
    <select data-mq-model>${modelQuotaOptions(model || '')}</select>
    <input type="number" min="1" step="1" data-mq-tokens placeholder="面额 tokens"
      value="${esc(q.tokens ?? '')}">
    <input type="date" data-mq-expires value="${esc(String(q.expires || '').slice(0, 10))}"
      title="到期日（含当天），留空表示长期有效">
    <button type="button" class="btn ghost" data-mq-remove title="移除">✕</button>
  </div>${modelQuotaUsageHTML(channelName, model || '')}</div>`;
}

function renderModelQuotaRows(initial, channelName = '') {
  const box = $('model-quota-rows');
  if (!box) return;
  if (initial) {
    box.innerHTML = Object.entries(initial)
      .map(([model, pack]) => modelQuotaRowHTML(model, pack, channelName)).join('');
  } else {
    // Models textarea changed: refresh options in place so typed amounts
    // and dates survive.
    box.querySelectorAll('.mq-row').forEach((row) => {
      const sel = row.querySelector('[data-mq-model]');
      sel.innerHTML = modelQuotaOptions(sel.value);
    });
  }
  if (!box.querySelector('.mq-row')) {
    box.innerHTML = '<small class="hint">还没有登记额度包；点下方按钮添加。</small>';
  }
}

// Test-model dropdown: the native <datalist> filters its suggestions by the
// typed value, so with a value present the ▼ arrow looked dead. A custom
// panel always lists every mapped name and only highlights the typed value
// (exact row + matched substring), so switching models never needs a clear.
let testModelNames = [];

function refreshTestModelList(names) {
  testModelNames = names;
  const drop = $('editor-test-model-drop');
  if (drop && !drop.hidden) renderTestModelDrop($('editor-test-model').value);
}

function renderTestModelDrop(value) {
  const drop = $('editor-test-model-drop');
  if (!drop) return;
  const q = (value || '').trim().toLowerCase();
  drop.innerHTML = testModelNames.length
    ? testModelNames.map((m) => {
      const hit = q ? m.toLowerCase().indexOf(q) : -1;
      const exact = q && m.toLowerCase() === q;
      const label = hit >= 0
        ? `${esc(m.slice(0, hit))}<mark>${esc(m.slice(hit, hit + q.length))}</mark>${esc(m.slice(hit + q.length))}`
        : esc(m);
      return `<div class="tm-item${exact ? ' hl' : ''}" data-model="${esc(m)}">${label}</div>`;
    }).join('')
    : '<div class="tm-empty">模型映射中还没有模型</div>';
  const hl = drop.querySelector('.tm-item.hl');
  if (hl) hl.scrollIntoView({ block: 'nearest' });
}

function toggleTestModelDrop(force) {
  const drop = $('editor-test-model-drop');
  if (!drop) return;
  const show = force === undefined ? drop.hidden : force;
  if (show) renderTestModelDrop($('editor-test-model')?.value || '');
  drop.hidden = !show;
}

function providerOptions(selected) {
  return ['<option value="">请选择厂家</option>']
    .concat((state.providers || []).map((p) =>
      `<option value="${esc(p.id)}" ${p.id === selected ? 'selected' : ''}>${esc(p.name || p.id)}</option>`))
    .join('');
}

function providerModeOptions(pid, selected) {
  const p = (state.providers || []).find((x) => x.id === pid);
  return ['<option value="">自定义</option>']
    .concat(Object.entries(p?.modes || {}).map(([key, mode]) =>
      `<option value="${esc(key)}" ${key === selected ? 'selected' : ''}>${esc(mode.label || key)}</option>`))
    .join('');
}

// Registry lookup for a provider id + mode key; null when custom/unknown.
function registryMode(pid, modeKey) {
  const p = (state.providers || []).find((x) => x.id === pid);
  if (!p || !modeKey) return null;
  return p.modes?.[modeKey] || null;
}

// 「厂家 · 模式label」 text for the channel card; '' when unlinked.
function providerTag(c) {
  if (!c.provider) return '';
  const p = (state.providers || []).find((x) => x.id === c.provider);
  const name = p ? (p.name || p.id) : c.provider;
  const label = p && c.mode ? (p.modes?.[c.mode]?.label || '') : '';
  return label ? `${name} · ${label}` : name;
}

// Registry links for the channel editor: 获取 Key / 使用文档 of the selected
// vendor+mode; when no concrete mode is picked fall back to the vendor's first
// mode that has any link. Null when custom/unknown.
function providerLinks(pid, modeKey) {
  const p = (state.providers || []).find((x) => x.id === pid);
  if (!p) return null;
  const mode = modeKey ? p.modes?.[modeKey] : null;
  const src = (mode && (mode.keys_url || mode.docs_url))
    ? mode
    : Object.values(p.modes || {}).find((m) => m.keys_url || m.docs_url);
  if (!src) return null;
  return { keys_url: src.keys_url || '', docs_url: src.docs_url || '' };
}

function renderProviderLinks() {
  const box = $('provider-links');
  if (!box) return;
  const f = $('editor-form');
  const pid = f?.elements.namedItem('provider')?.value || '';
  if (!pid) {
    box.innerHTML = '<small class="hint">选择厂家后，这里会显示注册 / 获取 Key 与使用文档按钮</small>';
    return;
  }
  const links = providerLinks(pid, f?.elements.namedItem('mode')?.value || '');
  const parts = [];
  if (links?.keys_url) {
    parts.push(`<a class="btn small ghost provider-link" href="${esc(links.keys_url)}" target="_blank" rel="noreferrer">注册 / 获取 Key ↗</a>`);
  }
  // 使用文档 opens the bundled manual section for this vendor in an overlay;
  // it intentionally does not jump to the vendor's own docs site.
  parts.push(`<button type="button" class="btn small ghost provider-link" data-guide="${esc(pid)}">使用文档</button>`);
  box.innerHTML = parts.join(' ');
  const btn = box.querySelector('[data-guide]');
  if (btn) btn.onclick = () => showGuideOverlay(btn.dataset.guide);
}

// Vendor management credentials (registry `credential_envs`, e.g. Volcengine
// IAM AK/SK for the free-quota CLI). Channel = account: the values belong to
// the edited channel's own `creds`, so a second vendor account is simply a
// second channel carrying its own pair; the vendor-level config.credentials
// slot stays as the fallback for channels without their own and is NOT
// echoed into these inputs. Round-trip is masked: saved plaintext reaches
// the browser as "***" and an empty input keeps the stored value.
// Registry `credential_help` (steps / permissions / note): the AK/SK
// acquisition walkthrough for vendors whose management keys are genuinely
// hard to obtain (Volcengine IAM + ArkFullAccess, Bailian RAM + workspace
// membership). Rendered as an expandable block so the user gets the exact
// console path right where they type the keys.
function vendorCredHelp(help) {
  if (!help || !Array.isArray(help.steps) || !help.steps.length) return '';
  const items = help.steps.map((s) => `<li>${esc(s)}</li>`).join('');
  const perm = help.permissions
    ? `<p class="cred-help-perm"><strong>权限要求：</strong>${esc(help.permissions)}</p>` : '';
  const note = help.note ? `<p class="cred-help-note">${esc(help.note)}</p>` : '';
  return `<details class="cred-help"><summary>不会获取 AK/SK？点开看详细步骤与权限要求</summary>`
    + `<ol>${items}</ol>${perm}${note}</details>`;
}

function renderVendorCredentials() {
  const box = $('vendor-credentials');
  if (!box) return;
  const f = $('editor-form');
  const pid = f?.elements.namedItem('provider')?.value || '';
  const modeKey = f?.elements.namedItem('mode')?.value || '';
  const mode = registryMode(pid, modeKey) || {};
  const envs = mode.credential_envs || [];
  if (!envs.length) {
    box.hidden = true;
    box.innerHTML = '';
    return;
  }
  const saved = (state.editing >= 0
    ? state.config.channels[state.editing]?.creds : null) || {};
  box.hidden = false;
  box.innerHTML = envs.map((e) => {
    const cur = saved[e.env] || '';
    const shown = cur === '***' ? '' : cur;
    const ph = cur === '***' ? '已配置，留空保持不变' : (cur ? `当前引用 ${cur}` : '未配置（留空则回退厂家级配置）');
    return `<label>${esc(e.label || e.env)}（${esc(e.env)}）</label>
      ${secretInputHTML(`data-cred-env="${esc(e.env)}"`, shown, ph)}`;
  }).join('')
    + '<small class="hint">本渠道自己的管理面凭据（渠道即账号：同一厂家的第二个账号就建第二条渠道各填各的），仅用于余量与免费额度查询（火山引擎填 IAM AK/SK，阿里云百炼填 RAM 用户的 AccessKey ID/Secret，都不是数据面 Key）；提交后回显为 ***，留空保持已配值；渠道未填时查询回退到厂家级配置。</small>'
    + vendorCredHelp(mode.credential_help);
}

// --- Vendor free-tier rate presets ----------------------------------------
// Some vendors gate their free tier behind account state the user controls
// (OpenRouter: topping up $10 lifts the daily :free cap 50 -> 1000). Registry
// presets render as buttons above the rate inputs so the user picks the tier
// they actually paid for instead of hand-typing numbers from vendor docs.
function renderRatePresets() {
  const wrap = $('rate-presets');
  if (!wrap) return;
  const f = $('editor-form');
  const mode = registryMode(f.elements.namedItem('provider').value,
    f.elements.namedItem('mode').value);
  const presets = (mode && mode.free_limit_presets) || [];
  if (!presets.length) {
    wrap.hidden = true;
    wrap.innerHTML = '';
    return;
  }
  wrap.hidden = false;
  wrap.innerHTML = '<label>厂家免费档位（点击按档位填入下方限流）</label>'
    + '<div class="channel-picker">'
    + presets.map((p, i) =>
      `<button type="button" class="btn ghost small" data-preset="${i}">${esc(p.label)}</button>`).join('')
    + '</div>'
    + `<small class="hint">${esc(presets.map((p) => `${p.label}：${p.note || '无说明'}`).join('；'))}</small>`;
  wrap.querySelectorAll('[data-preset]').forEach((btn) => {
    btn.onclick = () => {
      const preset = presets[Number(btn.dataset.preset)] || {};
      const rate = preset.rate || {};
      ['rpm', 'rpd', 'tpm', 'tpd'].forEach((k) => {
        f.elements.namedItem(k).value = rate[k] ?? '';
      });
      const hint = wrap.querySelector('small.hint');
      if (hint && preset.note) hint.textContent = `${preset.label}：${preset.note}`;
    };
  });
}

// Selecting a vendor + mode auto-fills base_url / protocol / tier and keeps
// the pair in the draft; the vendor itself is mandatory (a channel without a
// vendor is rejected on save), so the registry entry buttons in the key field
// label row always resolve to a real vendor.
function applyProviderPreset() {
  const f = $('editor-form');
  if (!f) return;
  const pid = f.elements.namedItem('provider').value;
  const modeKey = f.elements.namedItem('mode').value;
  const mode = registryMode(pid, modeKey);
  if (!mode) return;
  if (mode.protocol === 'openai' || mode.protocol === 'anthropic') {
    f.elements.namedItem('protocol').value = mode.protocol;
  }
  if (mode.base_url) f.elements.namedItem('base_url').value = mode.base_url;
  if (mode.tier) {
    const tierSel = f.elements.namedItem('tier');
    if (tierSel) tierSel.value = mode.tier;
  }
}

// --- Bundled usage manual (docs/api-key-guide.md) --------------------------
// The channel editor's 使用文档 renders our own guide section in an overlay
// instead of jumping to the vendor's docs site; a small link to the official
// docs stays available inside the overlay.

// Heading text in the guide that documents each builtin vendor; vendors not
// listed here fall back to the whole manual. Values must match the guide's
// ### headings exactly (extractGuideSection compares verbatim).
const GUIDE_SECTIONS = {
  volcengine: '4.1 火山引擎方舟',
  zhipu: '4.2 智谱 GLM',
  bailian: '4.3 阿里云百炼',
  modelscope: '4.4 魔搭 ModelScope',
  xiaomi: '4.5 小米 MiMo',
  moonshot: '4.6 Kimi（月之暗面）',
  deepseek: '4.7 DeepSeek',
  hunyuan: '4.8 腾讯混元',
  minimax: '4.9 MiniMax',
  qianfan: '4.10 百度千帆',
  siliconflow: '4.11 硅基流动 SiliconFlow',
  teleai: '4.12 中国电信·天翼AI开放平台（teleAI）',
  'ctyun-tokenhub': '4.13 中国电信·天翼云星辰TokenHub',
  nvidia: '3.1 NVIDIA NIM——免费层',
  openrouter: '3.2 OpenRouter——免费池',
  anthropic: '5.1 Anthropic 直连',
  openai: '5.2 OpenAI 直连',
  xai: '5.3 xAI Grok',
  zai: '5.4 Z.AI（智谱海外）',
  opencode: '6.1 OpenCode',
  commandcode: '6.2 Command Code',
  llm7: '6.3 LLM7',
};

let guidePayload = null;    // cached /api/guide response
let guideCurrentPid = '';
let guideFullMode = false;  // true while the overlay shows the whole manual

async function loadGuide() {
  if (!guidePayload) guidePayload = await api('/api/guide');
  return guidePayload;
}

// GitHub-style anchor slug so the guide's internal links (目录 / 总览表)
// scroll inside the overlay instead of navigating away.
function mdSlug(text) {
  return String(text).toLowerCase()
    .replace(/[^\p{L}\p{N}\s-]/gu, '').trim().replace(/\s+/g, '-');
}

// Content of one guide section: from the exact heading to the next heading of
// the same or higher level. Falls back to the whole manual when not found.
function extractGuideSection(markdown, heading) {
  if (!heading) return markdown;
  const lines = String(markdown).split('\n');
  const start = lines.findIndex((l) => {
    const m = l.match(/^(#{1,6})\s+(.*?)\s*$/);
    return m && m[2] === heading;
  });
  if (start < 0) return markdown;
  const level = lines[start].match(/^#+/)[0].length;
  let end = lines.length;
  for (let i = start + 1; i < lines.length; i++) {
    const m = lines[i].match(/^(#{1,6})\s+/);
    if (m && m[1].length <= level) { end = i; break; }
  }
  return lines.slice(start, end).join('\n');
}

// Inline markdown for already-block-split text. Input is HTML-escaped first,
// so guide content can never inject markup into the console.
function mdInline(text) {
  let s = esc(text);
  s = s.replace(/`([^`]+)`/g, '<code>$1</code>');
  s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/!\[([^\]]*)\]\(([^)\s]+)\)/g, (m, alt, src) => {
    const href = /^https?:/.test(src) ? src : '/api/guide/img/' + src.replace(/^\.\//, '');
    return `<img data-src="${href}" alt="${alt}">`;
  });
  s = s.replace(/\[([^\]]+)\]\(#([^)\s]+)\)/g, '<a href="#$2" class="guide-anchor">$1</a>');
  s = s.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noreferrer">$1</a>');
  return s;
}

function mdTable(rows) {
  const cells = (row) => row.trim().replace(/^\|/, '').replace(/\|$/, '')
    .split('|').map((c) => c.trim());
  const head = cells(rows[0]);
  const body = rows.slice(2).map(cells);
  return `<div class="md-table"><table><thead><tr>${
    head.map((c) => `<th>${mdInline(c)}</th>`).join('')
  }</tr></thead><tbody>${
    body.map((r) => `<tr>${r.map((c) => `<td>${mdInline(c)}</td>`).join('')}</tr>`).join('')
  }</tbody></table></div>`;
}

// Minimal block renderer for the guide: headings, tables, fenced code, lists
// (with indented continuations such as screenshots), quotes, hr, paragraphs.
function renderMarkdown(text) {
  const lines = String(text).split('\n');
  const out = [];
  const isListItem = (l) => /^\s*([-*]|\d+[.)])\s+/.test(l);
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (/^```/.test(line)) {
      const buf = [];
      i += 1;
      while (i < lines.length && !/^```/.test(lines[i])) { buf.push(lines[i]); i += 1; }
      i += 1;
      out.push(`<pre><code>${esc(buf.join('\n'))}</code></pre>`);
      continue;
    }
    const head = line.match(/^(#{1,6})\s+(.*?)\s*$/);
    if (head) {
      const lvl = head[1].length;
      out.push(`<h${lvl} id="${esc(mdSlug(head[2]))}">${mdInline(head[2])}</h${lvl}>`);
      i += 1;
      continue;
    }
    if (/^\s*\|.*\|\s*$/.test(line) && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i + 1] || '')) {
      const rows = [];
      while (i < lines.length && /^\s*\|/.test(lines[i])) { rows.push(lines[i]); i += 1; }
      out.push(mdTable(rows));
      continue;
    }
    if (isListItem(line)) {
      const ordered = /^\s*\d/.test(line);
      const items = [];
      while (i < lines.length) {
        const l = lines[i];
        if (isListItem(l)) {
          items.push(mdInline(l.replace(/^\s*([-*]|\d+[.)])\s+/, '')));
          i += 1;
        } else if (items.length && /^\s{2,}\S/.test(l)) {
          items[items.length - 1] += '<br>' + mdInline(l.trim());
          i += 1;
        } else if (items.length && !l.trim()) {
          // Loose list: a blank line stays inside the list when the next
          // non-blank line is another item or an indented continuation
          // (e.g. a screenshot line), so numbering does not restart.
          let j = i + 1;
          while (j < lines.length && !lines[j].trim()) j += 1;
          if (j < lines.length && (isListItem(lines[j]) || /^\s{2,}\S/.test(lines[j]))) { i = j; continue; }
          break;
        } else break;
      }
      const tag = ordered ? 'ol' : 'ul';
      out.push(`<${tag}>${items.map((t) => `<li>${t}</li>`).join('')}</${tag}>`);
      continue;
    }
    if (/^\s*>\s?/.test(line)) {
      const buf = [];
      while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
        buf.push(lines[i].replace(/^\s*>\s?/, ''));
        i += 1;
      }
      out.push(`<blockquote>${buf.map(mdInline).join('<br>')}</blockquote>`);
      continue;
    }
    if (/^\s*(-{3,}|\*{3,})\s*$/.test(line)) { out.push('<hr>'); i += 1; continue; }
    if (!line.trim()) { i += 1; continue; }
    const para = [line];
    i += 1;
    while (i < lines.length && lines[i].trim() && !isListItem(lines[i])
      && !/^(#{1,6}\s|```|\s*>|\s*\|)/.test(lines[i])) {
      para.push(lines[i]);
      i += 1;
    }
    out.push(`<p>${para.map(mdInline).join('<br>')}</p>`);
  }
  return out.join('\n');
}

// <img data-src> points at the admin-gated /api/guide/img route, so a plain
// src would 401; fetch with the admin key and swap in a blob URL instead.
// Images hydrate in place — removing and re-appending them would yank every
// screenshot out of its step and pile them up at the end of the guide.
async function hydrateGuideImages() {
  const body = $('guide-body');
  for (const img of Array.from(body.querySelectorAll('img[data-src]'))) {
    const src = img.getAttribute('data-src');
    const alt = img.alt || '';
    try {
      if (!state.adminKey) throw new Error('no admin key');
      const res = await fetch(src, { headers: { 'X-Admin-Key': state.adminKey } });
      if (!res.ok) throw new Error(String(res.status));
      img.src = URL.createObjectURL(await res.blob());
      img.removeAttribute('data-src');
    } catch {
      const note = document.createElement('em');
      note.className = 'hint';
      note.textContent = `截图待补：${alt || src}`;
      img.replaceWith(note);
    }
  }
}

function renderGuideBody() {
  const md = guidePayload?.markdown || '';
  const section = guideFullMode
    ? md
    : extractGuideSection(md, GUIDE_SECTIONS[guideCurrentPid] || '');
  const body = $('guide-body');
  body.innerHTML = renderMarkdown(section);
  body.scrollTop = 0;
  hydrateGuideImages();
}

function closeGuideOverlay() {
  const wrap = $('guide-backdrop');
  if (wrap) wrap.hidden = true;
  document.body.classList.remove('guide-open');
}

// Capture phase: with the channel editor open underneath, the page-wide
// Escape handler must not close the editor while the guide overlay is up.
function guideEscape(e) {
  if (e.key === 'Escape' && !$('guide-backdrop')?.hidden) {
    e.preventDefault();
    e.stopPropagation();
    closeGuideOverlay();
  }
}

async function showGuideOverlay(pid) {
  guideCurrentPid = pid;
  guideFullMode = false;
  const vendor = (state.providers || []).find((p) => p.id === pid);
  let wrap = $('guide-backdrop');
  if (!wrap) {
    wrap = document.createElement('div');
    wrap.id = 'guide-backdrop';
    wrap.className = 'modal-backdrop guide-backdrop';
    wrap.innerHTML = `<div class="modal guide-modal" role="dialog" aria-modal="true">
      <div class="modal-head">
        <h2 id="guide-title"></h2>
        <div class="guide-head-actions">
          <button type="button" class="btn small ghost" id="guide-toggle">全文</button>
          <a class="btn small ghost" id="guide-official" target="_blank" rel="noreferrer" hidden>官方文档 ↗</a>
          <button type="button" class="btn small ghost" id="guide-close">关闭</button>
        </div>
      </div>
      <div class="guide-body" id="guide-body"></div>
    </div>`;
    document.body.appendChild(wrap);
    $('guide-close').onclick = closeGuideOverlay;
    wrap.addEventListener('click', (e) => { if (e.target === wrap) closeGuideOverlay(); });
    $('guide-toggle').onclick = () => {
      if (!guidePayload?.available) return;
      guideFullMode = !guideFullMode;
      $('guide-toggle').textContent = guideFullMode ? '返回' : '全文';
      renderGuideBody();
    };
    $('guide-body').addEventListener('click', (e) => {
      const a = e.target.closest('a.guide-anchor');
      if (!a) return;
      e.preventDefault();
      const target = $('guide-body').querySelector(
        `[id="${CSS.escape(a.getAttribute('href').slice(1))}"]`);
      if (target) target.scrollIntoView({ block: 'start' });
    });
    document.addEventListener('keydown', guideEscape, true);
  }
  $('guide-title').textContent = vendor ? (vendor.name || pid) : pid;
  const docs = providerLinks(pid, '');
  if (docs?.docs_url) {
    $('guide-official').href = docs.docs_url;
    $('guide-official').hidden = false;
  } else {
    $('guide-official').hidden = true;
  }
  $('guide-toggle').textContent = '全文';
  wrap.hidden = false;
  document.body.classList.add('guide-open');
  $('guide-body').innerHTML = '<p class="hint">正在加载使用手册…</p>';
  try {
    const guide = await loadGuide();
    if (!guide.available) {
      $('guide-toggle').hidden = true;
      $('guide-body').innerHTML = '<p class="hint">本地使用手册不可用（docs/api-key-guide.md 不在运行环境中），可点右上角查看厂家官方文档。</p>';
      return;
    }
    $('guide-toggle').hidden = false;
    renderGuideBody();
  } catch (err) {
    $('guide-body').innerHTML = `<p class="hint">手册加载失败：${esc(err.message)}</p>`;
  }
}

function openChannelEditor(index, prefill) {
  state.editing = index;
  let c = index >= 0 ? state.config.channels[index] : {
    name: '', protocol: 'openai', base_url: '', api_key: '', models: { auto: '' },
    priority: 100, cooldown_minutes: 300, enabled: true, rate: {}, tier: '', tiers: {},
    // 快速添加的「高级设置」带着已填内容转过来。
    ...(prefill || {}),
  };
  // 注册表联动纠偏：注册表修正 base_url 不会回填已保存的渠道，存量渠道可能
  // 存着「计费模式=A + 另一模式 B 的 base_url」这种互相矛盾的值（编辑器只按
  // 存储值预填，不切模式就永远不会联动）。打开编辑器时若 base_url 与同厂家
  // 其他模式的 base_url 完全一致，视为跨模式遗留值，按当前计费模式纠正并
  // 提示；与所有模式都不同的视为用户自定义端点，保持不动。
  if (index >= 0 && c.provider && c.mode) {
    const p = (state.providers || []).find((x) => x.id === c.provider);
    const mode = p?.modes?.[c.mode];
    if (p && mode?.base_url && c.base_url && c.base_url !== mode.base_url) {
      const stale = Object.entries(p.modes || {}).some(([key, m]) =>
        key !== c.mode && m.base_url && m.base_url === c.base_url);
      if (stale) {
        const oldUrl = c.base_url;
        c = { ...c, base_url: mode.base_url };
        toast(`已按计费模式把 base_url 从 ${oldUrl} 纠正为 ${mode.base_url}，保存后生效`, 'ok');
      }
    }
  }
  const rate = c.rate || {};
  openModal(index >= 0 ? '编辑渠道' : '新增渠道', `
    <form id="editor-form">
      <div class="form-grid">
        ${field('渠道名称', 'name', c.name, { placeholder: 'my-coding-plan' })}
        <div class="field"><label for="f-provider">厂家</label>
          <select id="f-provider" name="provider">${providerOptions(c.provider || '')}</select></div>
        <div class="field"><label for="f-mode">计费模式</label>
          <select id="f-mode" name="mode">${providerModeOptions(c.provider || '', c.mode || '')}</select></div>
        ${selectField('所属账号（可选）', 'account',
          accountOptions(c.provider || '', c.account || ''),
          '绑定后管理面 AK/SK 取自账号；同一账号可挂多条业务线渠道')}
        ${selectField('业务线', 'business_line',
          businessLineOptions(c.business_line || c.mode || ''),
          '默认跟随计费模式；订阅余量按账号 + 业务线聚合')}
        <div class="field"><label for="f-protocol">协议</label>
          <select id="f-protocol" name="protocol">
            <option value="openai" ${c.protocol === 'openai' ? 'selected' : ''}>openai</option>
            <option value="anthropic" ${c.protocol === 'anthropic' ? 'selected' : ''}>anthropic</option>
          </select></div>
        <div class="field"><label for="f-tier">默认计费（未单独标注的模型）</label>
          <select id="f-tier" name="tier">
            <option value="" ${!c.tier ? 'selected' : ''}>自动推断（按订阅）</option>
            <option value="free" ${c.tier === 'free' ? 'selected' : ''}>免费</option>
            <option value="paid" ${c.tier === 'paid' ? 'selected' : ''}>收费</option>
          </select></div>
        ${field('上游 base_url', 'base_url', c.base_url, { wide: true, placeholder: 'http://127.0.0.1:8080' })}
        ${field('上游路径（留空自动选择）', 'upstream_path', c.upstream_path || '', { wide: true, placeholder: 'base_url 已含 /v3 时留空即可；需要覆盖时填 /chat/completions' })}
        ${field('出站代理（可选）', 'proxy', c.proxy || '', { wide: true, placeholder: '留空直连；国外上游填 http://127.0.0.1:7890，支持 env:HTTP_PROXY' })}
        <div class="field wide">
          <div class="label-row">
            <label for="f-api_key">密钥（直接粘贴明文 API Key）</label>
            <span id="provider-links"></span>
          </div>
          ${secretInputHTML('id="f-api_key" name="api_key"', c.api_key || '',
            '直接粘贴 API Key；需要引用环境变量时才写 env:ARK_API_KEY')}
        </div>
        <div class="field wide" id="vendor-credentials" hidden></div>
        ${field('优先级（小者靠前）', 'priority', c.priority ?? 100, { type: 'number' })}
        ${field('额度冷却（分钟）', 'cooldown_minutes', c.cooldown_minutes ?? 300, { type: 'number' })}
        <div class="field wide" id="rate-presets" hidden></div>
        ${field('RPM', 'rpm', rate.rpm ?? '', { type: 'number' })}
        ${field('RPD', 'rpd', rate.rpd ?? '', { type: 'number' })}
        ${field('TPM', 'tpm', rate.tpm ?? '', { type: 'number' })}
        ${field('TPD', 'tpd', rate.tpd ?? '', { type: 'number' })}
        ${field('模型映射（每行 exposed=wire，*=* 表示透传）', 'models', serializeModels(c.models), { wide: true, textarea: true })}
        <div class="field wide"><label>模型计费标注（免费 / 收费，可随时手动切换）</label>
          <div id="model-tier-rows" class="channel-picker"></div>
          <small class="hint">同一渠道可以既有免费额度模型也有收费模型（如百炼免费额度转收费）；未标注的模型跟随上面的默认计费，auto 与 * 不需要标注。</small>
        </div>
        <div class="field wide"><label>一次性额度包（每模型，可选）</label>
          <div id="model-quota-rows" class="channel-picker"></div>
          <button type="button" class="btn ghost" id="add-model-quota">+ 添加模型额度包</button>
          <small class="hint">每个模型独立登记面额（tokens）与到期日：用完或到期只停该模型，不冻结整个渠道；仅对标注为「免费」的模型生效。<br>
            账本只统计经本网关的调用（控制台试玩、其他客户端直连的消耗看不到），账面剩余会偏高，面额建议登记略小一点。</small></div>
        <div class="field wide"><label>代金券面额（钱额度，可选）</label>
          <div class="fq-row">
            <input name="fq_amount" type="number" step="0.01" min="0" placeholder="面额，如 10" value="${c.free_quota?.amount ?? ''}" style="max-width:9rem">
            <select name="fq_currency" aria-label="币种">
              <option value="CNY" ${(c.free_quota?.currency || 'CNY') === 'CNY' ? 'selected' : ''}>CNY ¥</option>
              <option value="USD" ${c.free_quota?.currency === 'USD' ? 'selected' : ''}>USD $</option>
            </select>
            <input name="fq_expires" type="date" value="${esc((c.free_quota?.expires || '').slice(0, 10))}" aria-label="到期日">
          </div>
          <small class="hint">代金券类渠道（Kimi / 小米 / Anthropic 直连）登记现金面额与到期日：到期后该渠道的免费模型停止路由；厂家有余额 API 的（Kimi）以查询到的真实余额为准，无 API 的（小米、Anthropic）以此登记为台账面额。</small></div>
        <div class="field wide catalog-row">
          <button type="button" class="btn ghost" id="editor-fetch-models">从上游拉取模型清单</button>
          <small class="hint">免费渠道按免费额度拉取，其余渠道按密钥请求上游 /models：火山引擎（按量付费）配置 IAM AK/SK 后，先从方舟管理面拉有免费额度的模型族名，再结合 /models 归并出可直接调用的版本名；百炼（免费）配置 AccessKey 后执行 bl usage free，只保留仍有免费额度且未过期的 Text 模型</small>
        </div>
        <div id="catalog-list" class="channel-picker" hidden></div>
        <div class="field wide"><label class="check"><input type="checkbox" name="enabled" ${c.enabled === false ? '' : 'checked'}> 启用该渠道</label></div>
        <div class="field wide"><label class="check"><input type="checkbox" name="per_model_quota" ${c.per_model_quota ? 'checked' : ''}> 额度按模型计量（某个模型额度用完只冻结该模型，不冻结整个渠道；余额/欠费错误仍冻结渠道）</label></div>
        <div class="field wide"><label>effort 档位转发（reasoning_effort）
          <select name="reasoning_effort">
            <option value="">自动（跟随 defaults.forward_reasoning_effort 开关 + 模型 registry 判定）</option>
            <option value="true" ${c.reasoning_effort === true ? 'selected' : ''}>强制注入（上游确定接受该参数）</option>
            <option value="false" ${c.reasoning_effort === false ? 'selected' : ''}>关闭（上游拒收未知参数时用）</option>
          </select></label>
          <small class="hint">把 Claude Code 的 effort / Codex 的 reasoning.effort 档位映射为上游 reasoning_effort 参数（xhigh/max 降档为 high）。仅在跨协议转发到 openai 渠道时注入；默认自动，由 defaults 开关与模型是否支持思考共同决定。</small></div>
      </div>
      <div class="test-row">
        <div class="tm-wrap">
          <input id="editor-test-model" placeholder="测试模型（点 ▾ 选映射中的模型或手动填写，留空自动选择）" value="${esc(c.test_model || '')}">
          <button type="button" class="tm-toggle" id="editor-test-model-btn" tabindex="-1" title="展开模型列表">▾</button>
          <div id="editor-test-model-drop" class="tm-drop" hidden></div>
        </div>
        <button type="button" class="btn ghost" id="editor-test">测试连接</button>
      </div>
      <div id="test-result" class="test-result" hidden></div>
      <div class="modal-foot">
        <button type="button" class="btn ghost" id="editor-cancel">取消</button>
        <button type="submit" class="btn primary">保存</button>
      </div>
    </form>`);
  $('editor-cancel').onclick = () => closeModal();
  $('editor-test').onclick = testChannelEditor;
  const tmInput = $('editor-test-model');
  $('editor-test-model-btn').onclick = () => toggleTestModelDrop();
  tmInput.oninput = () => {
    if (!$('editor-test-model-drop').hidden) renderTestModelDrop(tmInput.value);
  };
  // mousedown on the panel keeps input focus (no blur), so the click below fires.
  $('editor-test-model-drop').onmousedown = (e) => e.preventDefault();
  $('editor-test-model-drop').onclick = (e) => {
    const item = e.target.closest('.tm-item');
    if (!item) return;
    tmInput.value = item.dataset.model;
    toggleTestModelDrop(false);
  };
  $('editor-fetch-models').onclick = fetchChannelModels;
  $('editor-form').onsubmit = (e) => { e.preventDefault(); saveChannelEditor(); };
  $('f-models').addEventListener('input', () => {
    renderModelTierRows();
    renderModelQuotaRows();
  });
  $('add-model-quota').onclick = () => {
    const box = $('model-quota-rows');
    if (!box.querySelector('.mq-row')) box.innerHTML = '';
    box.insertAdjacentHTML('beforeend', modelQuotaRowHTML('', {}));
    const rows = box.querySelectorAll('.mq-row');
    const last = rows[rows.length - 1];
    const sel = last && last.querySelector('[data-mq-model]');
    if (sel) sel.focus();
  };
  $('model-quota-rows').addEventListener('click', (e) => {
    const btn = e.target.closest('[data-mq-remove]');
    if (!btn) return;
    btn.closest('.mq-wrap, .mq-row').remove();
    if (!$('model-quota-rows').querySelector('.mq-row')) renderModelQuotaRows();
  });
  const fProvider = $('f-provider');
  const fMode = $('f-mode');
  fProvider.onchange = () => {
    fMode.innerHTML = providerModeOptions(fProvider.value, '');
    $('f-account').innerHTML = accountOptions(fProvider.value, '');
    applyProviderPreset();
    renderProviderLinks();
    renderVendorCredentials();
    renderRatePresets();
  };
  fMode.onchange = () => {
    // Business line follows the billing mode until the user overrides it.
    const bl = $('f-business_line');
    if (bl && !bl.value && BUSINESS_LINES.some(([v]) => v === fMode.value)) bl.value = fMode.value;
    applyProviderPreset(); renderProviderLinks(); renderVendorCredentials(); renderRatePresets();
  };
  renderModelTierRows();
  renderModelQuotaRows(c.model_quota || null, c.name);
  renderProviderLinks();
  renderVendorCredentials();
  renderRatePresets();
  // 脏检查快照必须在动态行（模型计费 / 额度包 / 厂家凭据）渲染完之后拍：
  // 否则刚打开就点取消也会被判成「有未保存的修改」。
  armDirtyGuard('editor-form');
}

// ---- 快速添加：任意 OpenAI 兼容端点，三个必填项（地址 / 密钥 / 模型名）----
// 不必落在内置厂家注册表里：渠道 provider/mode 留空即自定义渠道；名称可填，
// 留空则从域名推导。其余字段取与完整编辑器相同的默认值。要配代理、限速、
// 模型计费标注等，点「高级设置」带着已填内容转去完整编辑器。
function quickBaseUrl(raw) {
  const url = (raw || '').trim().replace(/\/+$/, '');
  // 用户常把完整接口地址贴进来：去掉结尾的 /chat/completions，转发时网关自己补。
  return url.replace(/\/chat\/completions$/i, '');
}

function quickNameFromUrl(baseUrl) {
  let host = '';
  let port = '';
  try {
    const u = new URL(baseUrl);
    host = u.hostname;
    if (u.port && !['80', '443'].includes(u.port)) port = '-' + u.port;
  } catch (_) { /* 地址非法时保存入口会拦，这里只管取名 */ }
  const base = (host.replace(/^(api|www)\./, '').replace(/[^a-z0-9]+/gi, '-') + port)
    .replace(/^-+|-+$/g, '').toLowerCase() || 'custom';
  const taken = new Set((state.config.channels || []).map((c) => c.name));
  if (!taken.has(base)) return base;
  let n = 2;
  while (taken.has(`${base}-${n}`)) n++;
  return `${base}-${n}`;
}

function openQuickAdd() {
  openModal('快速添加渠道', `
    <form id="quick-form">
      <div class="form-grid">
        <div class="field wide">
          <label for="f-base_url">接口地址（base_url）</label>
          <input id="f-base_url" name="base_url" type="text" value="" placeholder="https://api.example.com/v1" spellcheck="false">
          <small class="hint">填到版本号即可（如 /v1），网关自己补 /chat/completions；贴完整接口地址也行。</small>
        </div>
        <div class="field wide">
          <label for="f-api_key">API Key</label>
          ${secretInputHTML('id="f-api_key" name="api_key"', '', '本地无鉴权端点（Ollama / LM Studio 等）可留空')}
        </div>
        ${field('模型名', 'models', '', { wide: true, textarea: true, rows: 4,
          hint: '每行一个，按原名对外提供；写 别名=上游模型名 可改别名；单独一行 * 表示透传任意模型名' })}
        ${field('渠道名称（留空自动取域名）', 'name', '', { placeholder: '自动生成' })}
        <div class="field"><label for="f-tier">计费</label>
          <select id="f-tier" name="tier">
            <option value="">自动推断（按订阅）</option>
            <option value="free">免费（进免费池）</option>
            <option value="paid">收费</option>
          </select></div>
      </div>
      <div class="test-row">
        <button type="button" class="btn ghost" id="quick-fetch-models">从上游拉取模型</button>
        <button type="button" class="btn ghost" id="quick-test">测试连接</button>
        <button type="button" class="btn ghost" id="quick-advanced">高级设置</button>
      </div>
      <div id="quick-model-list" class="channel-picker" hidden></div>
      <div id="test-result" class="test-result" hidden></div>
      <div class="modal-foot">
        <button type="button" class="btn ghost" id="quick-cancel">取消</button>
        <button type="submit" class="btn primary">添加</button>
      </div>
    </form>`);
  const f = $('quick-form');
  const modelsBox = f.elements.namedItem('models');
  // 名称框留空就用域名推导的那个：把它实时放进 placeholder，用户看得到会用什么名。
  const nameBox = f.elements.namedItem('name');
  const syncName = () => {
    const auto = quickNameFromUrl(quickBaseUrl(f.elements.namedItem('base_url').value));
    nameBox.placeholder = auto === 'custom' ? '留空自动生成' : '留空则为 ' + auto;
  };
  syncName();
  f.elements.namedItem('base_url').addEventListener('input', syncName);
  $('quick-cancel').onclick = () => closeModal();
  armDirtyGuard('quick-form');
  $('quick-test').onclick = () => {
    const first = Object.values(quickDraft().models).find((m) => m !== '*') || '';
    return runProbe($('quick-test'), [quickDraft()], first);
  };
  $('quick-fetch-models').onclick = quickFetchModels;
  $('quick-model-list').onclick = (e) => {
    const chip = e.target.closest('[data-quick-model]');
    if (!chip) return;
    const lines = modelsBox.value.split('\n').map((s) => s.trim()).filter(Boolean);
    if (!lines.includes(chip.dataset.quickModel)) lines.push(chip.dataset.quickModel);
    modelsBox.value = lines.join('\n');
  };
  $('quick-advanced').onclick = () => {
    const draft = quickDraft();
    closeModal(true);
    openChannelEditor(-1, draft);
  };
  f.onsubmit = (e) => { e.preventDefault(); saveQuickAdd(); };
}

function quickDraft() {
  const f = $('quick-form');
  const val = (n) => (f.elements.namedItem(n)?.value ?? '').trim();
  const baseUrl = quickBaseUrl(val('base_url'));
  const models = parseModels(val('models'));
  // 测试连接 / 后续体检默认打第一个具体模型（* 透传没有可打的名字）。
  const first = Object.values(models).find((m) => m !== '*');
  return {
    name: val('name') || quickNameFromUrl(baseUrl),
    protocol: 'openai',
    base_url: baseUrl,
    api_key: val('api_key'),
    priority: 100,
    cooldown_minutes: 300,
    rate: {},
    models,
    enabled: true,
    tier: val('tier'),
    tiers: {},
    ...(first ? { test_model: first } : {}),
  };
}

async function quickFetchModels() {
  const button = $('quick-fetch-models');
  const list = $('quick-model-list');
  const draft = quickDraft();
  if (!/^https?:\/\//i.test(draft.base_url)) {
    return failField($('f-base_url'), '先填接口地址再拉取模型');
  }
  const label = button.textContent;
  button.disabled = true;
  button.textContent = '拉取中…';
  try {
    const result = await api('/api/probe/models', { method: 'POST', body: { channel: draft } });
    if (!result.ok) {
      throw new Error((result.error || '拉取失败') + (result.hint ? ' — ' + result.hint : ''));
    }
    const models = result.models || [];
    list.hidden = false;
    list.innerHTML = models.length
      ? '<div class="hint">点模型名加入：</div>' + models.map((m) =>
        `<button type="button" class="btn small" data-quick-model="${esc(m)}">${esc(m)}</button>`).join('')
      : '<div class="hint">上游返回了空清单，请确认该密钥有模型权限</div>';
    toast(`拉取成功：${models.length} 个模型`);
  } catch (err) {
    toast(err.message, 'bad');
  } finally {
    button.disabled = false;
    button.textContent = label;
  }
}

function saveQuickAdd() {
  const f = $('quick-form');
  clearFieldErrors(f);
  try {
    const channel = quickDraft();
    if (!/^https?:\/\//i.test(channel.base_url)) {
      throw new FieldError(f.elements.namedItem('base_url'), '接口地址必须以 http:// 或 https:// 开头');
    }
    if (state.config.channels.some((c) => c.name === channel.name)) {
      throw new FieldError(f.elements.namedItem('name'), '渠道名称与已有渠道重复：' + channel.name);
    }
    if (!Object.keys(channel.models).length) {
      throw new FieldError(f.elements.namedItem('models'), '至少填一个模型名');
    }
    const emptyModel = Object.entries(channel.models).find(([, v]) => !v);
    if (emptyModel) {
      throw new FieldError(f.elements.namedItem('models'),
        `模型「${emptyModel[0]}=」缺少上游模型名：等号后面要填模型 id`);
    }
    state.config.channels.push(channel);
    appendChannelToRoutes(channel);
    closeModal(true);
    markDirty();
    renderAll();
  } catch (err) {
    toast(err.message, 'bad');
    if (err.fieldEl) showFieldError(err.fieldEl, err.message);
  }
}

// ---- 校验错误内联定位 ----
// 表单校验失败不再只弹 toast（转瞬即逝也不知道改哪个框）：在出错的
// .field 容器（额度包行则定位到该行）上加 .invalid、注入 .field-error
// 文案并聚焦出错字段。提交入口先 clearFieldErrors 清掉上一轮错误。
function clearFieldErrors(form) {
  form.querySelectorAll('.invalid').forEach((el) => el.classList.remove('invalid'));
  form.querySelectorAll('.field-error').forEach((el) => el.remove());
}

function showFieldError(fieldEl, msg) {
  const host = fieldEl.closest('.field') || fieldEl.closest('.mq-row');
  if (!host) { toast(msg, 'bad'); return; }
  host.classList.add('invalid');
  let note = host.querySelector('.field-error');
  if (!note) {
    note = document.createElement('p');
    note.className = 'field-error';
    host.appendChild(note);
  }
  note.textContent = msg;
  fieldEl.focus();
}

// toast 之外同时把错误钉在字段旁边（提交入口型校验共用）。
function failField(fieldEl, msg) {
  toast(msg, 'bad');
  showFieldError(fieldEl, msg);
}

// 校验保持 throw→catch(toast) 流程；FieldError 额外携带出错字段做内联定位。
class FieldError extends Error {
  constructor(fieldEl, msg) {
    super(msg);
    this.fieldEl = fieldEl;
  }
}

// 手动新建的渠道也要落链：渠道不在任何路由链里就永远不会被排程到——
// 控制台测得再通也用不上（与向导 wizardRouteAppend 同口径：anthropic 进
// anthropic:default；openai 进 default 尾部，tier=free 的免费层渠道同时
// 进 cheap / free 链，与渠道页「免费池」口径一致）。
function appendChannelToRoutes(channel) {
  const routes = state.config.routes || (state.config.routes = []);
  const ensure = (protocol, name) => {
    let route = routes.find((r) => r.protocol === protocol && r.name === name);
    if (!route) {
      route = { name, protocol, channels: [] };
      routes.push(route);
    }
    route.channels = route.channels || [];
    return route;
  };
  const targets = channel.protocol === 'anthropic'
    ? [['anthropic', 'default']]
    : [['openai', 'default'],
       ...(channel.tier === 'free' ? [['openai', 'cheap'], ['openai', 'free']] : [])];
  targets.forEach(([protocol, name]) => {
    const route = ensure(protocol, name);
    if (!route.channels.includes(channel.name)) route.channels.push(channel.name);
  });
}

function saveChannelEditor() {
  const f = $('editor-form');
  const val = (n) => (f.elements.namedItem(n)?.value ?? '').trim();
  clearFieldErrors(f);
  try {
    const name = val('name');
    const models = parseModels(val('models'));
    if (!name) throw new FieldError(f.elements.namedItem('name'), '渠道名称不能为空');
    if (!Object.keys(models).length) throw new FieldError(f.elements.namedItem('models'), '至少配置一条模型映射');
    // 「auto=」这类空值行会生成空映射，auto 请求会解析出空上游模型名，
    // 渠道测得再通也用不了——保存时就拦下来。
    const emptyModel = Object.entries(models).find(([, v]) => !v);
    if (emptyModel) {
      throw new FieldError(f.elements.namedItem('models'),
        `模型映射「${emptyModel[0]}=」缺少上游模型名：等号后面要填模型 id`);
    }
    const clash = state.config.channels.some(
      (c, i) => c.name === name && i !== state.editing);
    if (clash) throw new FieldError(f.elements.namedItem('name'), '渠道名称与已有渠道重复：' + name);
    const rate = {};
    ['rpm', 'rpd', 'tpm', 'tpd'].forEach((k) => { if (val(k)) rate[k] = Number(val(k)); });
    const tiers = {};
    $('model-tier-rows').querySelectorAll('select').forEach((s) => {
      if (s.value) tiers[s.dataset.model] = s.value;
    });
    // One-time packs: model -> {tokens, period:'total', expires?}. Errors name
    // the offending model so a half-filled row cannot silently vanish.
    const packs = {};
    $('model-quota-rows').querySelectorAll('.mq-row').forEach((row) => {
      const model = (row.querySelector('[data-mq-model]').value || '').trim();
      const rawTokens = (row.querySelector('[data-mq-tokens]').value || '').trim();
      const expires = (row.querySelector('[data-mq-expires]').value || '').trim();
      if (!model) throw new FieldError(row.querySelector('[data-mq-model]'), '额度包缺少模型：请选择模型或移除该行');
      if (!rawTokens) throw new FieldError(row.querySelector('[data-mq-tokens]'), `额度包 ${model} 缺少面额（tokens）`);
      const tokens = Math.round(Number(rawTokens));
      if (!(tokens > 0)) throw new FieldError(row.querySelector('[data-mq-tokens]'), `额度包 ${model} 的面额必须是正整数`);
      if (packs[model]) throw new FieldError(row.querySelector('[data-mq-model]'), `额度包重复登记了模型：${model}`);
      packs[model] = { tokens, period: 'total', ...(expires ? { expires } : {}) };
    });
    const provider = val('provider');
    // 厂家可留空：provider 与 mode 都为空即自定义渠道（快速添加落地的
    // 就是这种）；一旦选了厂家，模式必须真实存在（服务端同样校验）。
    if (provider && !val('mode')) {
      throw new FieldError(f.elements.namedItem('mode'), '已选厂家就要选计费模式；不想绑厂家把厂家改回「请选择厂家」');
    }
    // Channel-bound management credentials (channel = account): typed values
    // land on the channel's own creds; untouched fields round-trip the stored
    // masked/env value ("***" or env:REF) so the backend inherits instead of
    // clearing — typing only one of AK/SK must not lose the other.
    const credInputs = f.querySelectorAll('[data-cred-env]');
    const prevCreds = (state.editing >= 0
      ? state.config.channels[state.editing]?.creds : null) || {};
    const ownCreds = {};
    credInputs.forEach((inp) => {
      const env = inp.dataset.credEnv;
      const v = inp.value.trim();
      if (v) ownCreds[env] = v;
      else if (prevCreds[env]) ownCreds[env] = prevCreds[env];
    });
    const channel = {
      name,
      protocol: val('protocol'),
      base_url: val('base_url'),
      api_key: val('api_key') || '***',
      priority: Number(val('priority') || 100),
      cooldown_minutes: Number(val('cooldown_minutes') || 300),
      rate,
      models,
      enabled: f.elements.namedItem('enabled').checked,
      tier: val('tier'),
      tiers,
      ...(Object.keys(packs).length ? { model_quota: packs } : {}),
      // 代金券面额登记（钱额度）：填了金额才写 free_quota；清空金额时仅当
      // 之前登记过面额才显式置 null（否则不动手写的 tokens 语义 free_quota）。
      ...(val('fq_amount')
        ? { free_quota: { amount: Number(val('fq_amount')),
            currency: val('fq_currency') || 'CNY',
            ...(val('fq_expires') ? { expires: val('fq_expires') } : {}) } }
        : ((state.editing >= 0
            && state.config.channels[state.editing]?.free_quota?.amount != null)
          ? { free_quota: null } : {})),
      provider,
      mode: provider ? val('mode') : '',
      account: val('account'),
      business_line: val('business_line'),
      ...(f.elements.namedItem('per_model_quota').checked ? { per_model_quota: true } : {}),
      // 三态 select：空串=自动（不写字段，交给 defaults+registry 判定），
      // true/false 显式写入；服务端 merge_secrets 会继承旧值防白名单洗掉。
      ...(val('reasoning_effort') !== ''
        ? { reasoning_effort: val('reasoning_effort') === 'true' } : {}),
      ...(Object.keys(ownCreds).length ? { creds: ownCreds } : {}),
      ...(val('editor-test-model') ? { test_model: val('editor-test-model') } : {}),
      ...(val('upstream_path') ? { upstream_path: val('upstream_path') } : {}),
      ...(val('proxy') ? { proxy: val('proxy') } : {}),
    };
    if (state.editing >= 0) {
      const oldName = state.config.channels[state.editing].name;
      state.config.channels[state.editing] = channel;
      if (oldName !== name) {
        state.config.routes.forEach((r) => {
          r.channels = (r.channels || []).map((n) => n === oldName ? name : n);
        });
      }
    } else {
      state.config.channels.push(channel);
      appendChannelToRoutes(channel);
    }
    closeModal(true);
    markDirty();
    renderAll();
  } catch (err) {
    toast(err.message, 'bad');
    if (err.fieldEl) showFieldError(err.fieldEl, err.message);
  }
}

function openRouteModal() {
  openModal('新增路由链', `
    <form id="route-form">
      <div class="form-grid">
        ${field('链名称（请求头 X-Route 使用）', 'rname', '', { placeholder: 'cheap' })}
        <div class="field"><label for="r-protocol">协议</label>
          <select id="r-protocol" name="rprotocol">
            <option value="openai">openai</option><option value="anthropic">anthropic</option>
          </select></div>
        <div class="field wide"><label for="r-channel">首个渠道</label>
          <select id="r-channel" name="rchannel">
            <option value="$free">$free · 所有免费渠道</option>
            ${state.config.channels.map((c) => `<option value="${esc(c.name)}" data-proto="${esc(c.protocol)}">${esc(c.name)} (${esc(c.protocol)})</option>`).join('')}
          </select></div>
      </div>
      <div class="modal-foot">
        <button type="button" class="btn ghost" id="route-cancel">取消</button>
        <button type="submit" class="btn primary">保存</button>
      </div>
    </form>`);
  $('route-cancel').onclick = () => closeModal();
  armDirtyGuard('route-form');
  $('route-form').onsubmit = (e) => {
    e.preventDefault();
    const f = $('route-form');
    clearFieldErrors(f);
    const name = f.elements.namedItem('rname').value.trim();
    const protocol = f.elements.namedItem('rprotocol').value;
    const channel = f.elements.namedItem('rchannel').value;
    const picked = state.config.channels.find((c) => c.name === channel);
    if (!name) return failField(f.elements.namedItem('rname'), '链名称不能为空');
    // "$free" is a macro, not a concrete channel: the server expands it to
    // every enabled free channel speaking this protocol at load time.
    if (channel !== '$free' && (!picked || picked.protocol !== protocol)) {
      return failField(f.elements.namedItem('rchannel'), '渠道协议与链协议不一致');
    }
    if (state.config.routes.some((r) => r.name === name && r.protocol === protocol)) {
      return failField(f.elements.namedItem('rname'), '同名同协议的链已存在');
    }
    state.config.routes.push({ name, protocol, channels: [channel] });
    closeModal(true);
    markDirty();
    renderAll();
  };
}

function removeFromRoutes(name) {
  state.config.routes.forEach((r) => { r.channels = (r.channels || []).filter((n) => n !== name); });
}

async function resetCooldown(name) {
  try {
    await api('/api/channels/' + encodeURIComponent(name) + '/reset', { method: 'POST' });
    await loadState();
    toast('已解除冷却：' + name);
  } catch (err) { toast(err.message, 'bad'); }
}

async function rebindEmbedding(model) {
  try {
    await api('/api/embeddings/rebind', { method: 'POST', body: { model } });
    await loadState();
    toast('已解除 embedding 绑定：' + model + '，下次请求会重新绑定（记得重建向量库）');
  } catch (err) { toast(err.message, 'bad'); }
}

async function saveConfig() {
  // 409 版本冲突：页面打开期间配置被其他操作改过（另一个标签页保存、
  // 运行时自动停用渠道、订阅同步等）。这些改动会连续发生，所以不是重试
  // 一次就够——最多尝试 3 次，每次重新拉取最新版本号再按当前页面内容提交。
  for (let attempt = 0; attempt < 3; attempt++) {
    try {
      const result = await api('/api/config', { method: 'POST', body: state.config });
      await loadConfig();
      await loadState();
      toast(`已保存并热加载：${result.channels} 个渠道，${result.routes.length} 条链` +
        (attempt ? '（配置曾被其他操作更新，已按当前页面内容覆盖）' : ''), attempt ? 'warn' : 'ok');
      return true;
    } catch (err) {
      if (attempt < 2 && /version mismatch/i.test(err.message)) {
        const fresh = await api('/api/config');
        if (fresh && fresh._version) state.config._version = fresh._version;
        await new Promise((r) => setTimeout(r, 500));
        continue;
      }
      toast('配置未保存：' + err.message + '（改动仍在页面中，保持页面会再次自动保存）', 'bad');
      return false;
    }
  }
  toast('配置未保存：多次版本冲突（配置正被其他操作连续修改），请稍后再试', 'bad');
  return false;
}

function bindEvents() {
  document.querySelectorAll('.menu-item').forEach((item) => {
    item.onclick = () => switchPage(item.dataset.tab);
  });
  // Back/forward or a hand-edited hash navigates like a menu click.
  window.addEventListener('hashchange', () => {
    const name = pageFromHash();
    if (name && name !== state.tab) switchPage(name);
  });
  // 关键表格列排序：表头是静态结构，进控制台时绑定一次；点击只改 state
  // 后按缓存数据重排重绘，不发网络请求。
  makeSortable(document.querySelectorAll('#panel-usage thead th'),
    () => state.sort.usageModels,
    (key, dir) => { state.sort.usageModels = { key, dir }; renderUsageModels(state.usage); });
  makeSortable(document.querySelectorAll('#panel-members thead th'),
    () => state.sort.members,
    (key, dir) => { state.sort.members = { key, dir }; renderMemberUsage(state.memberUsage); });
  makeSortable(document.querySelectorAll('#panel-compare thead th'),
    () => state.sort.compare,
    (key, dir) => { state.sort.compare = { key, dir }; renderCompare(); });

  $('btn-add-channel').onclick = () => openChannelEditor(-1);
  $('btn-quick-add').onclick = openQuickAdd;
  const applyChannelFilter = debounce((value) => {
    state.channelFilter = value;
    renderChannels();
  });
  $('channel-filter').addEventListener('input', (e) => applyChannelFilter(e.target.value));
  $('channel-status-filter').addEventListener('change', (e) => {
    state.channelStatusFilter = e.target.value;
    renderChannels();
  });
  // 体检横幅「知道了」：横幅内容每次重渲染都会重建，事件挂在容器上委托。
  const healthBanner = $('config-health');
  healthBanner.addEventListener('click', (e) => {
    if (!e.target.closest('[data-dismiss-health]')) return;
    try {
      const count = healthBanner.querySelectorAll('.banner-item').length;
      sessionStorage.setItem('health_dismissed', String(count));
    } catch (_) { /* private mode：关掉本次渲染即可 */ }
    healthBanner.hidden = true;
  });
  const redundancyBanner = $('redundancy-health');
  redundancyBanner.addEventListener('click', (e) => {
    if (!e.target.closest('[data-dismiss-redundancy]')) return;
    try { sessionStorage.setItem('redundancy_dismissed', '1'); } catch (_) { /* private mode */ }
    redundancyBanner.hidden = true;
  });
  const applyKeysFilter = debounce((value) => {
    state.keysFilter = value;
    renderApiKeys(state.keysPayload);
  });
  $('keys-search').addEventListener('input', (e) => applyKeysFilter(e.target.value));
  const applyVendorFilter = debounce((value) => {
    state.vendorFilter = value;
    renderVendors();
  });
  $('vendor-filter').addEventListener('input', (e) => applyVendorFilter(e.target.value));
  $('btn-add-route').onclick = openRouteModal;
  $('paid-budget').addEventListener('change', (e) => {
    state.config.defaults = state.config.defaults || {};
    state.config.defaults.paid_budget_tokens = Math.max(0, Number(e.target.value) || 0);
    markDirty();
  });
  $('lb-strategy').addEventListener('change', (e) => {
    state.config.defaults = state.config.defaults || {};
    const v = e.target.value === 'weighted' ? 'weighted' : 'order';
    state.config.defaults.lb_strategy = v;
    markDirty();
    renderRoutes(); // 继承全局的链卡片要刷新「实际：」标注
  });
  $('forward-re').addEventListener('change', (e) => {
    state.config.defaults = state.config.defaults || {};
    // 关闭时删掉字段本身，配置文件保持干净（与默认值等价）。
    if (e.target.value === 'on') {
      state.config.defaults.forward_reasoning_effort = true;
    } else {
      delete state.config.defaults.forward_reasoning_effort;
    }
    markDirty();
  });
  $('btn-refresh').onclick = () => loadState().catch((e) => toast(e.message, 'bad'));
  $('btn-reload').onclick = async () => {
    try {
      await api('/api/reload', { method: 'POST' });
      await loadConfig(); await loadState();
      toast('已从磁盘重载');
    } catch (err) { toast(err.message, 'bad'); }
  };
  $('btn-export').onclick = () => {
    const blob = new Blob([JSON.stringify(state.config, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url; a.download = 'router.json'; a.click();
    URL.revokeObjectURL(url);
    toast('已导出（不含密钥明文）', 'warn');
  };
  $('modal-close').onclick = () => closeModal();
  // 筛选空态自救：无结果行里的「清除筛选」一键还原输入并回到搜索框；
  // 搜索框内按 Escape 先清关键词（拦住关窗/关编辑器），为空时放行，
  // 第二次 Esc 才关闭弹窗。本监听必须注册在下方弹窗 Escape 处理之前。
  const FILTER_INPUT_IDS = ['channel-filter', 'vendor-filter', 'free-filter',
    'requests-query', 'usage-model-search', 'compare-search', 'catalog-filter', 'keys-search'];
  document.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-clear-filter]');
    if (!btn) return;
    const input = $(btn.dataset.clearFilter);
    if (!input) return;
    input.value = '';
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.focus();
  });
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape' || !FILTER_INPUT_IDS.includes(e.target.id)) return;
    if (!e.target.value) return;
    e.preventDefault();
    e.stopImmediatePropagation();
    e.target.value = '';
    e.target.dispatchEvent(new Event('input', { bubbles: true }));
  });

  // 全局快捷键：非输入场景按 / 聚焦当前页的筛选框。焦点已在输入框/
  // 可编辑区、编辑器弹窗或问答框打开时不抢，避免打断打字与表单；
  // 带修饰键（Ctrl/Win/Alt）的组合留给浏览器与输入法。
  const PAGE_FILTER_IDS = { channels: 'channel-filter', free: 'free-filter',
    vendors: 'vendor-filter', usage: 'usage-model-search', requests: 'requests-query',
    compare: 'compare-search', models: 'catalog-filter', apikeys: 'keys-search' };
  document.addEventListener('keydown', (e) => {
    if (e.key !== '/' || e.ctrlKey || e.metaKey || e.altKey) return;
    const t = e.target;
    const typing = t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA'
      || t.tagName === 'SELECT' || t.isContentEditable);
    if (typing || !$('modal').hidden || document.querySelector('.ask-backdrop')) return;
    const input = $(PAGE_FILTER_IDS[state.tab] || '');
    if (!input) return;
    e.preventDefault();
    input.focus();
  });

  // Truly modal: clicking the backdrop or the page behind does nothing and
  // Tab cycles inside the dialog, so a stray click cannot discard a draft.
  // Only the close button, a save/cancel action or Escape dismisses it.
  const focusable = (box) => Array.from(box.querySelectorAll(
    'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
  )).filter((el) => el.offsetParent !== null);
  document.addEventListener('keydown', (e) => {
    if ($('modal').hidden) return;
    if (e.key === 'Escape') {
      const drop = $('editor-test-model-drop');
      if (drop && !drop.hidden) { drop.hidden = true; return; }
      e.preventDefault(); closeModal(); return;
    }
    if (e.key !== 'Tab') return;
    const box = $('modal').querySelector('.modal');
    const list = focusable(box);
    if (!list.length) return;
    if (!box.contains(document.activeElement)) { e.preventDefault(); list[0].focus(); return; }
    const firstEl = list[0], lastEl = list[list.length - 1];
    if (e.shiftKey && document.activeElement === firstEl) { e.preventDefault(); lastEl.focus(); }
    else if (!e.shiftKey && document.activeElement === lastEl) { e.preventDefault(); firstEl.focus(); }
  });

  $('channel-list').addEventListener('change', (e) => {
    const sel = e.target.closest('select[data-auto-model]');
    if (!sel) return;
    const i = Number(sel.dataset.index);
    const c = state.config.channels[i];
    if (!c || !sel.value) return;
    c.models = { ...(c.models || {}), auto: sel.value };
    markDirty();
    renderChannels();
    toast(`「${c.name}」默认模型已切换为 ${sel.value}`);
  });

  $('channel-list').addEventListener('click', async (e) => {
    const resetBtn = e.target.closest('[data-score-channel]');
    if (resetBtn) {
      await api('/api/score/reset', {
        method: 'POST',
        body: { channel: resetBtn.dataset.scoreChannel, wire: resetBtn.dataset.scoreWire },
      });
      await loadState();
      return;
    }
    const b = e.target.closest('button[data-action]');
    if (!b) return;
    const i = Number(b.dataset.index);
    const action = b.dataset.action;
    if (action === 'toggle-models') {
      const more = b.parentElement.querySelector('.models-more');
      if (more) {
        const open = !more.hidden;
        more.hidden = open;
        b.textContent = open ? `… 共 ${b.dataset.total} 个` : '收起';
      }
      return;
    }
    if (action === 'edit') openChannelEditor(i);
    if (action === 'duplicate') {
      try {
        const r = await api('/api/channels/duplicate',
          { method: 'POST', body: { name: b.dataset.name } });
        toast(`已复制为「${r.name}」：密钥与映射一并复制，改好名称/Key 后记得加入路由链`);
        await loadState();
      } catch (err) { toast(err.message, 'bad'); }
    }
    if (action === 'catalog') {
      const name = b.dataset.name;
      const label = b.textContent;
      b.disabled = true; b.textContent = '拉取中…';
      try {
        const r = await api('/api/probe/models',
          { method: 'POST', body: { channel: { name } } });
        if (!r.ok) throw new Error((r.error || '拉取失败') + (r.hint ? ' — ' + r.hint : ''));
        const ch = r.changes || {};
        const diff = (ch.added?.length || ch.removed?.length)
          ? `（新增 ${ch.added?.length || 0} / 移除 ${ch.removed?.length || 0}）` : '';
        toast(`已拉取 ${r.count} 个模型${diff}`);
        await loadState();
      } catch (err) {
        toast(err.message, 'bad');
        b.disabled = false; b.textContent = label;
      }
    }
    if (action === 'toggle') {
      state.config.channels[i].enabled = state.config.channels[i].enabled === false;
      markDirty(); renderChannels();
    }
    if (action === 'delete') {
      const name = state.config.channels[i].name;
      if (!(await askConfirmTyped({ title: '删除渠道',
        message: `删除渠道「${name}」？它也会从所有路由链中移除。`,
        expected: name }))) return;
      state.config.channels.splice(i, 1);
      removeFromRoutes(name);
      markDirty(); renderAll();
    }
    if (action === 'test') testChannelRow(b, i);
    if (action === 'reset') resetCooldown(b.dataset.name);
  });

  document.body.addEventListener('click', (e) => {
    const b = e.target.closest('button[data-action="rebind-embedding"]');
    if (b && !confirm('解除绑定后，下次 embeddings 请求会绑定到新的模型/服务商。旧向量将不可比，需要重建向量库。继续？')) return;
    if (b) rebindEmbedding(b.dataset.model);
  });

  $('route-list').addEventListener('click', async (e) => {
    const b = e.target.closest('button[data-action]');
    if (!b) return;
    const ri = Number(b.dataset.index);
    const pos = Number(b.dataset.pos);
    const route = state.config.routes[ri];
    const action = b.dataset.action;
    if (action === 'set-strategy') { openStrategyModal(ri); return; }
    if (action === 'set-lb') {
      route.lb = b.dataset.lb || '';
      markDirty();
      renderRoutes();
      return;
    }
    if (action === 'delete-route') {
      if (!(await askConfirmTyped({ title: '删除链',
        message: `删除链「${route.name}」？`, expected: route.name }))) return;
      state.config.routes.splice(ri, 1);
    } else if (action === 'move-up' && pos > 0) {
      [route.channels[pos - 1], route.channels[pos]] = [route.channels[pos], route.channels[pos - 1]];
    } else if (action === 'move-down' && pos < route.channels.length - 1) {
      [route.channels[pos + 1], route.channels[pos]] = [route.channels[pos], route.channels[pos + 1]];
    } else if (action === 'remove-node') {
      route.channels.splice(pos, 1);
    } else if (action === 'dedupe-route') {
      const seen = new Set();
      const before = route.channels.length;
      route.channels = route.channels.filter((n) => {
        if (seen.has(n)) return false;
        seen.add(n);
        return true;
      });
      if (route.channels.length < before) toast('已去除重复渠道，保留首次出现的位置');
    } else if (action === 'add-node') {
      const value = $('add-select-' + ri).value;
      if (!value) return toast('请先选择渠道', 'bad');
      // 下拉已排除链内已有渠道，这里再兜底一层：任何来源都不允许同链重复。
      if (route.channels.includes(value)) return toast(`「${value}」已在链中，无需重复添加`, 'bad');
      const picked = state.config.channels.find((c) => c.name === value);
      if (!picked || picked.protocol !== route.protocol) return toast('渠道协议与链协议不一致', 'bad');
      route.channels.push(value);
    }
    markDirty();
    renderRoutes();
  });

  $('status-body').addEventListener('click', (e) => {
    const b = e.target.closest('button[data-action="reset"]');
    if (b) resetCooldown(b.dataset.name);
  });

  // Stability-score resets on the 自维护 page share the badge contract with
  // the channel list (data-score-channel/-wire).
  $('score-body').addEventListener('click', async (e) => {
    const b = e.target.closest('[data-score-channel]');
    if (!b) return;
    try {
      await api('/api/score/reset', {
        method: 'POST',
        body: { channel: b.dataset.scoreChannel, wire: b.dataset.scoreWire },
      });
      await loadState();
      toast('已重置该评分');
    } catch (err) { toast(err.message, 'bad'); }
  });

  $('btn-refresh-usage').onclick = () => loadUsage().catch((e) => toast(e.message, 'bad'));
  $('usage-day').onchange = (e) => setUsageDay(e.target.value);

  $('usage-model-search').oninput = debounce((e) => {
    state.usageFilter = e.target.value;
    if (state.usage) renderUsageModels(state.usage);
  });
  $('btn-export-usage-models').onclick = exportUsageModels;
  $('btn-export-members').onclick = exportMemberUsage;

  document.querySelectorAll('.range-switch .btn[data-range]').forEach((button) => {
    button.onclick = () => {
      rememberSelection('facet_usage_range', Number(button.dataset.range));
      // 切 7/30 天范围即退出按天筛选，回到近 N 天汇总
      if (state.usageDay) {
        state.usageDay = null;
        $('usage-day').value = '';
        rememberSelection('facet_usage_day', null);
      }
      loadUsage(Number(button.dataset.range)).catch((e) => toast(e.message, 'bad'));
    };
  });

  // Member keys page: the shared .range-switch selector above also catches
  // these buttons, so this later binding wins for them.
  document.querySelectorAll('[data-member-range]').forEach((button) => {
    button.onclick = () => {
      rememberSelection('facet_member_range', Number(button.dataset.memberRange));
      loadMembers(Number(button.dataset.memberRange)).catch((e) => toast(e.message, 'bad'));
    };
  });

  $('btn-member-cost').onclick = () => loadMemberCost($('member-cost-month').value).catch((e) => toast(e.message, 'bad'));
  $('member-cost-month').onchange = () => {
    rememberSelection('facet_member_cost_month', $('member-cost-month').value);
    loadMemberCost($('member-cost-month').value).catch((e) => toast(e.message, 'bad'));
  };

  $('btn-save-settings').onclick = (e) => saveSettings(false, e.currentTarget);
  $('btn-test-notify').onclick = (e) => saveSettings(true, e.currentTarget);
  $('btn-check-notify').onclick = checkNotifications;

  $('btn-add-sub').onclick = () => openSubEditor(-1);
  $('btn-export-subs').onclick = () => {
    const blob = new Blob([JSON.stringify({ subscriptions: state.subs.subscriptions }, null, 2)],
      { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url; a.download = 'subscriptions.json'; a.click();
    URL.revokeObjectURL(url);
    toast('订阅已导出');
  };
  $('sub-body').addEventListener('click', (e) => {
    const b = e.target.closest('button[data-action]');
    if (!b) return;
    const id = b.dataset.id;
    if (b.dataset.action === 'renew') openRenewModal(id);
    if (b.dataset.action === 'mute-sub') {
      setSubReminderMuted(id, b.dataset.muted !== '1', b);
    }
    if (b.dataset.action === 'delete-sub') deleteSub(id);
    if (b.dataset.action === 'edit-sub') {
      const index = state.subs.subscriptions.findIndex((x) => x.id === id);
      if (index >= 0) openSubEditor(index);
    }
  });

  $('btn-add-provider').onclick = () => openVendorEditor(null);
  $('btn-maintain-providers').onclick = () => maintainVendor(null);
  $('vendor-list').addEventListener('click', (e) => {
    const toggle = e.target.closest('button[data-action="toggle-vendor-models"]');
    if (toggle) {
      const more = toggle.parentElement.querySelector('.models-more');
      if (more) {
        const open = !more.hidden;
        more.hidden = open;
        toggle.textContent = open ? `… 共 ${toggle.dataset.total} 个` : '收起';
      }
      return;
    }
    const b = e.target.closest('button[data-action]');
    if (!b) return;
    const id = b.dataset.id;
    if (b.dataset.action === 'edit-vendor') openVendorEditor(id);
    if (b.dataset.action === 'maintain-vendor') maintainVendor(id);
    if (b.dataset.action === 'restore-vendor') restoreVendor(id);
    if (b.dataset.action === 'add-account') openAccountEditor(b.dataset.provider, '');
    if (b.dataset.action === 'edit-account') openAccountEditor(b.dataset.provider, id);
    if (b.dataset.action === 'delete-account') deleteAccount(id);
  });
}

async function restoreDrafts() {
  const subs = readDraft(DRAFT_SUBS);
  if (subs) {
    // Subscriptions now commit on confirm; a leftover draft means an old
    // page never managed to POST. Offer it once, then clear it either way.
    if (await askConfirm('恢复草稿', '检测到上次未保存的订阅修改，是否恢复并重新保存？')) {
      state.subs = state.subs || { subscriptions: [] };
      state.subs.subscriptions = subs;
      renderSubscriptions();
      try {
        state.subs = await api('/api/subscriptions', {
          method: 'POST', body: { subscriptions: subs },
        });
        renderSubscriptions();
        toast('订阅已保存');
      } catch (err) { toast('订阅未保存：' + err.message, 'bad'); }
    }
    dropDraft(DRAFT_SUBS);
  }
}

// ── 模型对比（benchmark）───────────────────────────────────────────────────
// Static data from GET /api/models/compare. Every number is traceable to a
// source_url; scores are only ranked/colored inside the same comparable group
// (bench + setting + harness) and only when that group has >= 3 samples.
const compareState = { data: null, openId: '', bound: false };

const COMPARE_CAT_ORDER = ['Agent', '代码', '推理', '知识工作', '长文', '安全', '多模态', '其他'];
const COMPARE_SOURCE_LABEL = { vendor: '厂商', independent: '独立', aggregator: '聚合' };
const COMPARE_BENCH_SHORT = {
  terminal_bench_4: 'TB4', terminal_bench_3: 'TB3',
  terminal_bench_2_1: 'TB2.1', terminal_bench_2_0: 'TB2.0',
  terminal_bench_science: 'TB-Sci',
  swe_bench_verified: 'SWE-V', swe_bench_pro: 'SWE-Pro', deepswe: 'DeepSWE',
  frontier_swe: 'FrontierSWE', swe_sweep: 'SWE-sweep', swe_fficiency: 'SWE-fficiency',
  agents_last_exam: 'ALE', agents_last_exam_v1_1: 'ALE 1.1',
  aa_index: 'AA Index', aa_coding_index: 'AA Coding', osworld_2: 'OSWorld2',
  osworld_2_1: 'OSWorld2.1', vals_index: 'Vals', vals_index_v2_2: 'Vals v2.2',
  vals_finance_agent_v2: 'Vals Finance', gdpval_aa: 'GDPval-AA', gdpval: 'GDPval',
  hle: 'HLE', gpqa_diamond: 'GPQA-D', graphwalks: 'GraphWalks',
  cyber_gym: 'CyberGym', cybergym: 'CyberGym', exploitgym: 'ExploitGym',
  exploitbench: 'ExploitBench', sec_bench_pro: 'SEC-Pro', cwe_bench: 'CWE',
  automation_bench: 'Automation', posttrain_bench: 'PostTrain',
  vending_bench_2: 'Vending2', blueprint_bench_2: 'Blueprint2',
  chartography: 'Chartography', riemann_bench: 'Riemann', labbench2: 'LabBench2',
  lvbench: 'LVBench', kimi_code_bench: 'Kimi-Code', bench_cad: 'BenchCAD',
  officeqa_pro_v2: 'OfficeQA-Pro', mcp_atlas: 'MCP-Atlas', toolathlon: 'Toolathlon',
  nl2repo: 'NL2Repo', dsbench_fullstack: 'DS-FullStack', dsbench_hard: 'DS-Hard',
  kernelbench_hard: 'KernelBench', vibe_code_bench: 'VibeCode',
  frontier_code: 'FrontierCode', cursor_bench: 'CursorBench', browsecomp: 'BrowseComp',
};

function compareFmtScore(s) {
  const v = s.value;
  switch (s.unit) {
    case 'pct': return `${fmtNum(v)}%`;
    case 'score100': return `${fmtNum(v)} 分`;
    case 'score01': return `${v}`;
    case 'elo': return `${fmtNum(v)} Elo`;
    case 'usd': return `$${fmtNum(v)}`;
    case 'f1': return `F1 ${fmtNum(v)}`;
    case 'count': return `${fmtNum(v)} 项`;
    default: return `${fmtNum(v)}`;
  }
}

function compareSettingLabel(setting) {
  return (!setting || setting === 'unspecified') ? '未标注' : setting;
}

function compareGroups(models) {
  const groups = new Map();
  models.forEach((m) => m.scores.forEach((s) => {
    const key = `${s.bench}|${s.setting}|${s.harness}`;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(Number(s.value));
  }));
  return groups;
}

// Percentile class inside one comparable group; empty when the group is too
// small (design §6: no percentile coloring below 3 samples).
function comparePctClass(groups, s) {
  if (s.source_type === 'aggregator') return 'agg';
  const group = groups.get(`${s.bench}|${s.setting}|${s.harness}`);
  if (!group || group.length < 3) return '';
  const sorted = [...group].sort((a, b) => a - b);
  const idx = sorted.indexOf(Number(s.value));
  if (idx < 0) return '';
  const p = sorted.length > 1 ? idx / (sorted.length - 1) : 1;
  return p >= 0.67 ? 'p-hi' : (p >= 0.33 ? 'p-mid' : 'p-lo');
}

function compareBenchLabel(s) {
  return COMPARE_BENCH_SHORT[s.bench] || s.bench_name || s.bench;
}

async function loadCompare(force) {
  if (force || !compareState.data) {
    markLoading('compare-body', 6);
    compareState.data = await api('/api/models/compare');
  }
  bindCompareControls();
  renderCompare();
}

function bindCompareControls() {
  if (compareState.bound) return;
  compareState.bound = true;
  $('btn-compare-refresh').onclick = () => loadCompare(true).catch((e) => toast(e.message, 'bad'));
  const rerender = () => renderCompare();
  $('compare-vendor').addEventListener('change', rerender);
  $('compare-tier').addEventListener('change', rerender);
  $('compare-only-scores').addEventListener('change', rerender);
  $('compare-search').addEventListener('input', debounce(rerender));
  $('btn-compare-close').onclick = () => {
    compareState.openId = '';
    $('compare-detail-card').style.display = 'none';
  };
  $('compare-body').addEventListener('click', (e) => {
    const btn = e.target.closest('[data-compare-open]');
    if (!btn) return;
    compareState.openId = btn.dataset.compareOpen;
    renderCompareDetail();
  });
}

function renderCompare() {
  const data = compareState.data;
  if (!data) return;
  const totals = data.totals || {};
  const covered = (data.models || []).filter((m) => m.score_count > 0).length;
  $('compare-metrics').innerHTML = [
    ['覆盖模型', `${totals.models || 0}`],
    ['有跑分', `${covered}`],
    ['分数条目', `${totals.scores || 0}`],
    ['榜单词典', `${totals.benches || 0}`],
  ].map(([k, v]) => `<div class="metric"><div class="label">${esc(k)}</div><div class="value">${esc(v)}</div></div>`).join('');

  const vendorSel = $('compare-vendor');
  if (vendorSel.options.length <= 1) {
    (data.groups || []).forEach((g) => {
      const opt = document.createElement('option');
      opt.value = g.vendor;
      opt.textContent = g.display || g.vendor;
      vendorSel.appendChild(opt);
    });
  }

  const vendor = vendorSel.value;
  const tier = $('compare-tier').value;
  const query = ($('compare-search').value || '').trim().toLowerCase();
  const onlyScores = $('compare-only-scores').checked;

  const rows = [];
  (data.groups || []).forEach((g) => {
    if (vendor && g.vendor !== vendor) return;
    (g.models || []).forEach((m) => {
      if (tier && m.tier !== tier) return;
      if (onlyScores && !m.score_count) return;
      if (query) {
        const hay = `${m.label} ${m.id} ${m.vendor} ${m.vendor_display}`.toLowerCase();
        if (!hay.includes(query)) return;
      }
      rows.push(m);
    });
  });

  $('compare-note').textContent = `共 ${rows.length} 个模型；色阶只在同口径组（榜单 + 设定 + harness，且样本 ≥ 3）内计算，聚合站数据不参与着色`;

  if (!rows.length) {
    $('compare-body').innerHTML = '<tr><td colspan="6" class="hint">没有匹配的模型'
      + ' <button type="button" class="btn small ghost" data-clear-filter="compare-search">清除筛选</button></td></tr>';
  } else {
    let sorted = rows;
    const sort = state.sort.compare;
    if (sort) {
      const ex = {
        score: (m) => (m.score_count && m.scores && m.scores.length
          ? Math.max(...m.scores.map((s) => Number(s.value) || -Infinity))
          : null),
        channels: (m) => (m.channel_count || null),
      }[sort.key];
      if (ex) sorted = [...rows].sort(cmpBy(sort, ex));
    }
    markSorted($('compare-body').closest('table'), sort);
    const groups = compareGroups(data.models || []);
    $('compare-body').innerHTML = sorted.map((m) => {
      let scoreHtml = '<span class="hint">暂无公开跑分</span>';
      if (m.score_count) {
        const picked = [...m.scores]
          .sort((a, b) => {
            const ca = COMPARE_CAT_ORDER.indexOf(a.bench_category);
            const cb = COMPARE_CAT_ORDER.indexOf(b.bench_category);
            const da = ca < 0 ? 99 : ca;
            const db = cb < 0 ? 99 : cb;
            if (da !== db) return da - db;
            return Number(b.value) - Number(a.value);
          })
          .slice(0, 5);
        scoreHtml = picked.map((s) => {
          const cls = ['score-pill', comparePctClass(groups, s)].filter(Boolean).join(' ');
          const title = `${s.bench_name}｜${compareSettingLabel(s.setting)}｜harness ${s.harness}｜${COMPARE_SOURCE_LABEL[s.source_type] || s.source_type}｜${s.date}`;
          const settingTag = (s.setting && s.setting !== 'unspecified')
            ? `<em>${esc(s.setting)}</em>` : '';
          return `<span class="${cls}" title="${esc(title)}">` +
            `<b>${esc(compareBenchLabel(s))}</b>${esc(compareFmtScore(s))}${settingTag}</span>`;
        }).join('');
        if (m.score_count > picked.length) {
          scoreHtml += `<span class="score-more">+${m.score_count - picked.length}</span>`;
        }
      }
      const channelTitle = (m.channels || []).slice(0, 12).map((c) => c.channel).join('\n');
      const channelHtml = m.channel_count
        ? `<span title="${esc(channelTitle)}">${m.channel_count} 个</span>`
        : '<span class="hint">—</span>';
      return `<tr>
        <td><strong>${esc(m.label)}</strong><br><span class="hint">${esc(m.id)}${m.release_date ? ' · ' + esc(m.release_date) : ''}</span></td>
        <td>${esc(m.vendor_display || m.vendor)}</td>
        <td>${esc(m.tier)}</td>
        <td class="compare-scores">${scoreHtml}</td>
        <td>${channelHtml}</td>
        <td><button class="btn small ghost" data-compare-open="${esc(m.id)}">查看</button></td>
      </tr>`;
    }).join('');
  }
  if (compareState.openId) renderCompareDetail();
}

function renderCompareDetail() {
  const data = compareState.data || {};
  const model = (data.models || []).find((m) => m.id === compareState.openId);
  const card = $('compare-detail-card');
  if (!model) { card.style.display = 'none'; return; }
  card.style.display = '';
  $('compare-detail-title').textContent = `${model.label} 的全部跑分`;
  $('compare-detail-sub').textContent = [
    model.id,
    model.vendor_display || model.vendor,
    model.tier,
    model.release_date ? `发布 ${model.release_date}` : '',
    `${model.channel_count} 个渠道可调用`,
  ].filter(Boolean).join(' · ');

  const groups = compareGroups(data.models || []);
  const blocks = [];
  if (model.notes) blocks.push(`<p class="sub-note" style="margin:0 0 12px">${esc(model.notes)}</p>`);

  if (!model.score_count) {
    blocks.push('<p class="hint">暂无公开跑分（不展示推测值）</p>');
  } else {
    const cats = {};
    model.scores.forEach((s) => {
      const cat = s.bench_category || '其他';
      (cats[cat] = cats[cat] || []).push(s);
    });
    Object.keys(cats)
      .sort((a, b) => {
        const ia = COMPARE_CAT_ORDER.indexOf(a); const ib = COMPARE_CAT_ORDER.indexOf(b);
        return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib);
      })
      .forEach((cat) => {
        const rows = cats[cat].map((s) => {
          const badge = COMPARE_SOURCE_LABEL[s.source_type] || s.source_type;
          const link = s.source_url
            ? `<a href="${esc(s.source_url)}" target="_blank" rel="noopener">${esc(s.source_name || s.source_url)}</a>`
            : esc(s.source_name || '');
          return `<tr>
            <td>${esc(s.bench_name)}${s.note ? `<br><span class="hint">${esc(s.note)}</span>` : ''}</td>
            <td><span class="score-pill ${comparePctClass(groups, s)}">${esc(compareFmtScore(s))}</span></td>
            <td>${esc(compareSettingLabel(s.setting))}</td>
            <td>${esc(s.harness)}</td>
            <td><span class="source-badge ${esc(s.source_type)}">${esc(badge)}</span></td>
            <td>${esc(s.date)}</td>
            <td>${link}</td>
          </tr>`;
        }).join('');
        blocks.push(`<h4 class="compare-cat">${esc(cat)}</h4>
          <div class="table-wrap"><table class="status-table compare-detail-table">
            <thead><tr><th>榜单</th><th>分数</th><th>设定</th><th>harness</th><th>来源</th><th>日期</th><th>出处</th></tr></thead>
            <tbody>${rows}</tbody>
          </table></div>`);
      });
  }
  if (model.channels && model.channels.length) {
    blocks.push(`<div class="compare-channels"><h4 class="compare-cat">可调用渠道</h4>${
      model.channels.map((c) => `<span class="tag">${esc(c.channel)}</span>`).join(' ')
    }</div>`);
  }
  $('compare-detail-body').innerHTML = blocks.join('');
}

// 首连失败指数退避重试（2s→4s→8s→16s 封顶），不再留下一张死页面。
// 封顶后保持 16s 慢速重试，徽章始终如实显示失败状态。
const BOOT_RETRY_DELAYS = [2000, 4000, 8000, 16000];

async function boot() {
  bindEvents();
  let bootFailures = 0;
  let authFailed = false;
  for (;;) {
    try {
      await loadConfig();
      await restoreDrafts();
      await loadState();
      break;
    } catch (err) {
      if (err.status === 401) {
        // 密钥错误/未填不是掉线：不重试——重试会反复弹密钥输入框。
        // 徽章如实显示失败，后续初始载荷仍会各自弹出密钥框等用户补填。
        toast(err.message, 'bad');
        $('conn-badge').textContent = '连接失败';
        $('conn-badge').className = 'badge bad';
        authFailed = true;
        break;
      }
      bootFailures += 1;
      if (bootFailures === 1) toast(err.message, 'bad');
      if (bootFailures === BOOT_RETRY_DELAYS.length) toast('网关仍不可达，控制台将继续自动重试', 'bad');
      $('conn-badge').textContent = '连接失败 · 自动重试中';
      $('conn-badge').className = 'badge bad';
      await sleep(BOOT_RETRY_DELAYS[Math.min(bootFailures - 1, BOOT_RETRY_DELAYS.length - 1)]);
    }
  }
  if (!authFailed) {
    // 首启（seed 未设管理密码）：弹出不可关闭的「设置管理密码」，设置成功后
    // 自动进入新手配置向导。不等它完成——控制台先在背后渲染。
    forceSetupAdminKey().catch((err) => toast(err.message, 'bad'));
    // Paint the shell first: switchPage makes the dashboard fetch its own
    // data on entry, so the console renders immediately and the rest of the
    // boot payload lands in parallel behind it — a cold vendor snapshot
    // (subscriptions/report) never delays first paint by seconds.
    switchPage(pageFromHash() || 'dashboard');
    // 向导断点续传：上次会话向导进行到一半（sessionStorage 仍有步骤记录）且
    // 尚未完成时，重新打开控制台自动回到中断的那一步。管理密码未设置时先走
    // 上面的强制设密码流程，避免两层弹窗叠加；手动打开（快速开始）仍回第 1 步。
    const listen = (state.snapshot && state.snapshot.listen) || {};
    if (listen.admin_key_set !== false) {
      let wizardDone = false;
      try { wizardDone = localStorage.getItem('setup_done') === 'true'; } catch (_) { /* private mode */ }
      const stepId = recallWizardStep();
      if (!wizardDone && stepId) renderWizard(stepId).catch(() => {});
    }
  }
  const rest = await Promise.allSettled([
    loadSubscriptions(),
    loadProviders(),
    loadUsage(),
    loadNotifications(),
    loadRequests(),
    loadMaintenance().catch(() => {}),
    (async () => {
      $('report-month').value = todayISO().slice(0, 7);
      await loadReport();
    })(),
  ]);
  for (const r of rest) {
    if (r.status === 'rejected') {
      toast(r.reason.message, 'bad');
      markConn(false);
      break;
    }
  }
  setInterval(() => {
    // Live pages poll on their own cadence; other pages stay static.
    // 成败两路都喂给 markConn：断连时徽章说实话，恢复时提示。
    // 轮询走 silent + 守卫路径：用户忙时不重绘，自动刷新可关。
    if (state.tab === 'dashboard') loadDashboard().then(() => markConn(true), () => markConn(false));
    if (state.tab === 'status') loadState().then(() => markConn(true), () => markConn(false));
    if (state.tab === 'requests' && requestsAutoRefresh()) loadRequests({ silent: true }).then(() => markConn(true), () => markConn(false));
  }, 5000);
}

boot();
