// 検索のページ（4.4）。入力の順番は 接続先 → パスパターン → 変数。検索のページに戻ると、入力はそのまま残っています。

import * as api from '../api.js';
import { addButton, button, clear, debounce, h, iconButton, linkButton, menuButton, redrawKeeping, removeButton } from '../dom.js';
import { dateShort, num, size } from '../format.js';
import { confirmDialog } from '../parts/dialog.js';
import { openExport, openImport } from '../parts/exchange.js';
import { checkbox, setError, textInput } from '../parts/form.js';
import { openKnownFormats } from '../parts/known-formats.js';
import { openMenu } from '../parts/menu.js';
import { patternInput } from '../parts/pattern-input.js';
import { openAddTargetDialog } from '../parts/target-dialog.js';
import { toast, toastError } from '../parts/toast.js';
import { periodFromFound, variableRow } from '../parts/variables.js';
import { runTask } from '../task.js';
import { renderUrlsTab } from './search-urls.js';

const KEY = 'finfet.search.state';
const AZURE = 'core.windows.net';

/** 検索のページの入力（ページを移っても残します）。 */
let state = null;

function emptyState(tz) {
  return { name: '', targets: [], path_pattern: '', ignore_case: false, input_timezone: tz || 'local', variables: {}, shift: null };
}

function save() {
  try { sessionStorage.setItem(KEY, JSON.stringify(state)); } catch { /* 保存できなくても使えます */ }
}

function load(tz) {
  if (state) return state;
  try {
    const s = JSON.parse(sessionStorage.getItem(KEY) || 'null');
    if (s && Array.isArray(s.targets)) state = s;
  } catch { state = null; }
  if (!state) state = emptyState(tz);
  return state;
}

/** 検索条件（5.5.2）を、検索のページの入力にします。 */
async function fromCondition(cond, opt = {}) {
  const res = await api.post('/api/v1/targets/resolve', { targets: cond.targets || [] });
  state = {
    name: cond.name || '', targets: res.targets, path_pattern: cond.path_pattern || '', ignore_case: !!cond.ignore_case,
    input_timezone: cond.input_timezone || 'local', variables: cond.variables || {}, shift: opt.shift ? {} : null,
  };
  for (const v of Object.values(state.variables)) v.touched = true;
  save();
}

/** 検索条件（API に送る形）。 */
function toCondition() {
  const vars = {};
  for (const [k, v] of Object.entries(state.variables)) {
    const { touched, new_options: _n, ...rest } = v;
    vars[k] = rest;
  }
  return {
    name: state.name || undefined,
    targets: state.targets.map((t) => ({ storage_account: t.storage_account, endpoint_suffix: t.endpoint_suffix, container: t.container, auth_kind: t.auth_kind, tenant: t.tenant || null, credential_id: t.credential_id || null, account: t.account || null })),
    path_pattern: state.path_pattern, ignore_case: state.ignore_case, input_timezone: state.input_timezone, variables: vars,
  };
}

export async function render(ctx) {
  const { root } = ctx;
  const settings = (await api.get('/api/v1/settings')).values;
  load(settings['search.input_timezone']);
  const urlsTab = ctx.path === '/search/urls';

  // 呼び出し（検索履歴・検索結果・ジョブ・保存した認証情報）
  const q = ctx.query;
  try {
    if (q.get('history')) {
      const hist = await api.get(`/api/v1/history/${encodeURIComponent(q.get('history'))}`);
      await fromCondition(hist.condition, { shift: true });
      ctx.navigate('/search', { replace: true });
      return;
    }
    if (q.get('search')) {
      const s = await api.get(`/api/v1/searches/${encodeURIComponent(q.get('search'))}`);
      await fromCondition(s.condition, { shift: false });
      ctx.navigate('/search', { replace: true });
      return;
    }
    if (q.get('from-job')) {
      const j = await api.get(`/api/v1/jobs/${encodeURIComponent(q.get('from-job'))}`);
      if (j.condition) await fromCondition(j.condition, { shift: false });
      ctx.navigate('/search', { replace: true });
      return;
    }
    if (q.get('credential')) {
      const creds = (await api.get('/api/v1/credentials')).items;
      const c = creds.find((x) => x.id === q.get('credential'));
      if (c) {
        const res = await api.post('/api/v1/targets/describe', { targets: [{ storage_account: c.storage_account, endpoint_suffix: c.endpoint_suffix, container: c.scope_container || '', auth_kind: c.auth_kind, credential_id: c.id }] });
        state.targets.push(...res.targets);
        save();
      }
      ctx.navigate('/search', { replace: true });
      return;
    }
  } catch (e) {
    toastError(e);
  }

  const head = h('div', { class: 'page-head search-head' }, h('h1', { text: '検索' }),
    h('div', { class: 'actions' },
      linkButton('新しい条件', async () => {
        if (state.path_pattern || state.targets.length) {
          const ok = await confirmDialog({ title: '入力内容を消去しますか', body: '接続先・パスパターン・変数の入力内容を消去し、新しい条件にします。', okText: '消去' });
          if (!ok) return;
        }
        state = emptyState(settings['search.input_timezone']);
        save();
        ctx.navigate('/search', { replace: true });
      }),
      menuButton('最近の検索', (e) => recentMenu(e.currentTarget)),
      linkButton('ファイルから読み込む', async () => {
        const r = await openImport({ allowLoad: true });
        if (r && r.condition) {
          await fromCondition(r.condition);
          ctx.navigate('/search', { replace: true });
        }
      }),
      linkButton('ファイルに保存', () => openExport({ condition: toCondition() }, 1))));
  const tabs = h('nav', { class: 'tabs', 'aria-label': '検索の方法' },
    h('a', { href: '/search', 'aria-current': urlsTab ? null : 'page', text: 'パスパターンで検索' }),
    h('a', { href: '/search/urls', 'aria-current': urlsTab ? 'page' : null, text: 'URL で指定' }));
  // 検索の方法のタブは、見出しの行に置きます（v1.8.1。依頼者の依頼: 変数の欄の領域を広げる）
  head.insertBefore(tabs, head.querySelector('.actions'));
  root.append(head);

  async function recentMenu(anchor) {
    const res = await api.get('/api/v1/searches');
    const items = res.items.slice(0, 10).map((s) => ({
      text: `${dateShort(s.started_at)}　${s.targets_summary}　${s.path_pattern.slice(0, 50)}${s.path_pattern.length > 50 ? '…' : ''}　${num(s.matched_count)} 件`,
      href: `/searches/${s.id}`,
    }));
    openMenu(anchor, items.length ? items : [h('div', { class: 'menu-text', text: '最近の検索はありません。' })], { align: 'right' });
  }

  if (urlsTab) {
    await renderUrlsTab(ctx);
    return;
  }

  // 広い画面では、ページを画面の高さに収め、変数の欄だけをスクロールします（v1.8.1。依頼者の依頼 2026-11-29（2））。
  // 高さの足りない画面とスマートフォンでは、これまでどおりページ全体をスクロールします（pages.css の .search-fit）
  root.classList.add('search-fit');
  ctx.onLeave(() => root.classList.remove('search-fit'));

  // ---------------------------------------------------------------- 接続先
  const targetsSec = h('section', { class: 'part targets-sec' });
  const patternSec = h('section', { class: 'part' });
  // 変数の欄: 見出しの行（スクロールしない）と、変数の一覧（スクロールする枠）。
  // 枠は描き直しても作り直さず、中身だけを入れ替えます（スクロールの位置を保つため。dom.js の redrawKeeping）
  const varsHead = h('div', { class: 'vars-head' });
  const varsScroll = h('div', { class: 'vars-scroll', 'data-keep-scroll': '' });
  const varsSec = h('section', { class: 'part vars-sec' }, varsHead, varsScroll);
  const searchBtn = button('検索', () => startSearch(), { primary: true });
  // 一覧の保持（v1.6.0）: 保持した一覧を使う場合に、取得した時刻と [最新の情報に更新] を示します
  const listingLine = h('span', { class: 'line muted listing-line' });
  let held = null;
  let refreshNext = false;
  const bottom = h('div', { class: 'sticky-bottom search-actions' }, listingLine, h('span', { class: 'push' }), searchBtn);
  // 広い画面では 2 列（左: 接続先・パスパターン、右: 変数）にします（v1.5.0。依頼者の意見: 大きい画面で余白が多い）
  root.append(h('div', { class: 'search-cols' }, h('div', { class: 'search-col' }, targetsSec, patternSec), h('div', { class: 'search-col vars-col' }, varsSec)), bottom);
  let analysis = null;
  // 変数の値の指定の誤り（v1.8.5。依頼 2026-11-29（7）: パスパターンの下ではなく、その変数の欄に表示します）
  let varIssue = null;
  const containerSuggestions = new Map();
  const testResults = new WeakMap(); // 接続先 → [テスト] の結果

  function drawTargets() {
    redrawKeeping(targetsSec, drawTargetsNow);
  }

  function drawTargetsNow() {
    clear(targetsSec);
    // [接続先を追加] は見出しの行に置きます（v1.8.1。変数の欄の領域を広げるため。以前は一覧の下）
    const addBtn = addButton('接続先を追加', async () => {
      const added = await openAddTargetDialog({ initialContainer: state.pendingContainer || '' });
      if (added && added.length) {
        for (const t of added) {
          if (!state.targets.some((x) => x.storage_account === t.storage_account && x.endpoint_suffix === t.endpoint_suffix && x.container === t.container)) state.targets.push(t);
        }
        state.pendingContainer = '';
        save();
        drawTargets();
        analyze();
      }
    });
    targetsSec.append(h('div', { class: 'sec-head' }, h('h2', { text: '接続先' }), h('div', { class: 'sec-tools' }, addBtn)));
    if (state.targets.length) {
      const grid = h('div', { class: 'targets', role: 'table' },
        h('div', { class: 'targets-head', role: 'row' }, ...['ストレージアカウント', 'コンテナー', '認証', '', ''].map((t) => h('div', { role: 'columnheader', text: t }))));
      state.targets.forEach((t, i) => grid.append(...targetRow(t, i)));
      targetsSec.append(grid);
    } else {
      targetsSec.append(h('p', { class: 'muted', text: '検索するコンテナーを、[接続先を追加] で追加します。' }));
    }
  }

  function targetRow(t, i) {
    const accountCell = h('div', { role: 'cell' }, t.storage_account, t.endpoint_suffix !== AZURE ? h('span', { class: 'muted', text: ` ${t.endpoint_suffix}` }) : null);
    let contCell;
    const fixed = t.scope_container || (t.auth_kind === 'sas' && t.credential_id && t.scope_container);
    if (fixed) {
      contCell = h('div', { role: 'cell', class: 'mono', text: t.container });
    } else {
      const listId = `cont-${i}`;
      const inp = textInput(t.container, { width: 'w-mid', mono: true, 'aria-label': `${t.storage_account} のコンテナー`, list: listId });
      inp.dataset.targetIndex = String(i);
      inp.addEventListener('input', () => { t.container = inp.value.trim(); testResults.delete(t); save(); analyzeSoon(); });
      inp.addEventListener('focus', () => loadContainerSuggestions(t, listId));
      contCell = h('div', { role: 'cell' }, inp, h('datalist', { id: listId }));
    }
    const authLink = authControl(t, i);
    // テストの結果は、接続先の欄を描き直しても表示を保ちます
    const shown = testResults.get(t);
    const result = h('span', { class: `${shown ? shown.cls : 'muted'} ellipsis target-test`, text: shown ? shown.text : '', title: shown ? shown.text : null });
    const setResult = (text, cls) => { testResults.set(t, { text, cls }); if (ctx.isCurrent()) drawTargets(); };
    const testLink = linkButton('テスト', async () => {
      setResult('確認しています…', 'muted');
      try {
        const r = await runTask('POST', '/api/v1/targets/test', { target: { ...t } });
        setResult(r.message, r.ok ? 'ok' : 'danger');
      } catch (e) {
        setResult(e.message, 'danger');
      }
    });
    const rm = iconButton('close', '接続先を削除', () => { state.targets.splice(i, 1); save(); drawTargets(); analyze(); });
    const cells = [accountCell, contCell, h('div', { role: 'cell' }, authLink), h('div', { role: 'cell', class: 'line' }, testLink, result), h('div', { role: 'cell' }, rm)];
    const out = [h('div', { class: 'targets-row', role: 'row' }, ...cells)];
    const extra = [];
    for (const w of t.warnings || []) extra.push(h('div', { class: 'warn', text: w }));
    const fs = (analysis?.formats || []).find((f) => f.container === t.container);
    if (fs && !state.path_pattern) {
      extra.push(h('div', { class: 'line' }, h('span', { text: `${fs.name}の形式です。` }), linkButton('パスパターンを入力', () => fromKnown(fs.id, t.container))));
    }
    if (extra.length) out.push(h('div', { class: 'targets-note' }, ...extra));
    return out;
  }

  /**
   * 認証の表示（v1.8.1。依頼者の依頼 2026-11-29（2）: 見た目を改善する）。
   * サインイン中のアカウントから追加した接続先（Entra ID・アクセスキー）は、スライドスイッチで切り替えます。
   * そのほかの認証（SAS・接続文字列・保存したアクセスキー）は、名前のボタンで認証方式の選択を開きます。
   */
  function authControl(t, i) {
    if (!t.auth_kind || t.resolved === false) {
      const b = h('button', { type: 'button', class: 'link-btn warn', title: '認証方式を選択', onclick: () => chooseAuth(i) }, h('span', { class: 'icon icon-warn' }), '認証を選択');
      b.dataset.authIndex = String(i);
      return b;
    }
    if (t.auth_kind === 'entra_user' || t.auth_kind === 'entra_key') {
      const isKey = t.auth_kind === 'entra_key';
      const to = (kind) => { if (kind !== t.auth_kind) switchAuth(i, kind); };
      const who = t.account ? t.account.split('@')[0] : '';
      const sw = h('button', {
        type: 'button', role: 'switch', class: 'auth-switch', 'aria-checked': String(isKey),
        'aria-label': `${t.storage_account} の認証にアクセスキーを使う`,
        title: isKey ? 'アクセスキーで接続します（サインイン中のアカウントで、アクセスキーを取得します）' : 'Entra ID（サインイン中のユーザーアカウント）で接続します',
        onclick: () => to(isKey ? 'entra_user' : 'entra_key'),
      }, h('span', { class: 'auth-knob', 'aria-hidden': 'true' }));
      sw.dataset.authIndex = String(i);
      return h('div', { class: 'auth-ctl' },
        h('span', { class: `auth-opt${isKey ? '' : ' on'}`, 'aria-hidden': 'true', text: 'Entra ID', onclick: () => to('entra_user') }),
        sw,
        h('span', { class: `auth-opt${isKey ? ' on' : ''}`, 'aria-hidden': 'true', text: 'アクセスキー', onclick: () => to('entra_key') }),
        who ? h('span', { class: 'muted auth-who', text: who, title: t.account }) : null,
        iconButton('more', '認証の操作', (e) => openMenu(e.currentTarget, [{ text: '認証方式を選び直す', onClick: () => chooseAuth(i) }])));
    }
    const b = h('button', { type: 'button', class: 'link-btn auth-name', title: t.auth_detail || '認証方式を選び直す', onclick: () => chooseAuth(i) },
      `${t.auth_label || t.auth_kind}${t.account ? `（${t.account.split('@')[0]}）` : ''}`);
    b.dataset.authIndex = String(i);
    return b;
  }

  /** Entra ID とアクセスキーを切り替えます（同じアカウント・同じコンテナーで、接続先を作り直します）。 */
  async function switchAuth(i, kind) {
    const t = state.targets[i];
    try {
      const res = await api.post('/api/v1/targets/add', {
        storage_account: t.storage_account, endpoint_suffix: t.endpoint_suffix, auth: { kind, account: t.account || null }, containers: [t.container || ''],
      });
      const n = res.targets[0];
      if (state.targets[i] !== t) return;
      state.targets[i] = { ...n, container: n.scope_container || t.container };
      save();
      drawTargets();
      analyze();
    } catch (e) {
      toastError(e);
      drawTargets();
    }
  }

  async function loadContainerSuggestions(t, listId) {
    const key = `${t.storage_account}|${t.endpoint_suffix}|${t.auth_kind}|${t.credential_id || ''}`;
    const dl = document.getElementById(listId);
    if (!dl) return;
    let names = containerSuggestions.get(key);
    if (!names) {
      try {
        const r = await runTask('POST', '/api/v1/suggest/containers', t);
        names = [...new Set([...r.recent, ...r.containers])];
        containerSuggestions.set(key, names);
      } catch { names = []; }
    }
    clear(dl);
    for (const n of names.slice(0, 500)) dl.append(h('option', { value: n }));
  }

  async function chooseAuth(i) {
    const t = state.targets[i];
    const res = await openAddTargetDialog({ row: { storage_account: t.storage_account, endpoint_suffix: t.endpoint_suffix, container: t.container } });
    if (res && res.length) {
      state.targets[i] = { ...res[0], container: res[0].scope_container || t.container };
      save();
      drawTargets();
    }
  }

  async function fromNames() {
    const m = await import('../parts/infer-dialog.js');
    const r = await m.openInferDialog({ targets: state.targets });
    if (!r) return;
    state.path_pattern = r.path_pattern;
    // 自動生成で作った変数（選択肢と、日時の変数の Blob がある期間）を入れます
    for (const [k, v] of Object.entries(r.variables || {})) {
      if (v.type === 'datetime') {
        const def = { type: 'datetime', value: { mode: 'any' }, path_timezone: 'utc', touched: true };
        if (k === 'dt' && r.found) {
          def.found = r.found;
          if (r.found.complete) {
            // すべての Blob から分かった期間は、そのまま期間の初期値にします
            const p = periodFromFound(r.found, 'utc', state.input_timezone);
            def.value = { mode: 'period', start: p.start, end: p.end };
          }
        }
        state.variables[k] = def;
      } else {
        state.variables[k] = { ...v, touched: true, ...(r.complete ? {} : { from_sample: true }) };
      }
    }
    save();
    pi.value = state.path_pattern;
    analyze();
  }

  async function fromKnown(formatId, container) {
    let inputs = {};
    if (formatId && container) {
      try { inputs = (await api.post('/api/v1/known-formats/suggest-inputs', { id: formatId, container })).inputs; } catch { inputs = {}; }
    }
    // 入力の補完に使う接続先（v1.8.2）: 形式の提案のあった接続先、なければ最初の接続先
    const ts = toCondition().targets;
    const target = (container && ts.find((t) => t.container === container)) || ts.find((t) => t.container) || ts[0] || null;
    const b = await openKnownFormats({ formatId, inputs, target });
    if (!b) return;
    state.path_pattern = b.path_pattern;
    for (const [k, v] of Object.entries(b.variables)) state.variables[k] = { ...v, touched: true };
    if (b.container) {
      const wide = state.targets.find((t) => !t.scope_container && !t.container);
      if (wide) wide.container = b.container;
      else if (container === undefined) state.pendingContainer = b.container;
    }
    save();
    pi.value = state.path_pattern;
    drawTargets();
    analyze();
  }

  // ---------------------------------------------------------------- パスパターン
  const pi = patternInput({
    value: state.path_pattern,
    label: 'パスパターン',
    placeholder: 'y={{dt=YYYY}}/m={{dt=MM}}/d={{dt=DD}}/[^/]+\\.json',
    onInput: (v) => { state.path_pattern = v; save(); analyzeSoon(); },
    suggestions: () => Object.entries(state.variables).map(([n, v]) => ({ name: n, label: v.label })),
  });
  const patternErr = h('div', { class: 'field-error', hidden: true, role: 'alert' });
  const hint = h('div', { class: 'line', hidden: true });
  const prefixLine = h('span', { class: 'muted prefix-line' });
  const icWarn = h('span', { class: 'warn', text: '一覧の取得範囲を絞り込めないため、Blob の件数が多い場合は時間がかかります', hidden: !state.ignore_case });
  const ic = checkbox('大文字・小文字を区別しない', state.ignore_case, (on) => { state.ignore_case = on; icWarn.hidden = !on; save(); analyze(); });
  // パスパターンを作るボタンは見出しの行に、大文字・小文字の区別と一覧の取得の範囲は入力欄の下の 1 行に置きます
  // （v1.8.1。変数の欄の領域を広げるため。以前は、ボタンとチェックボックスの行と、範囲の行の 2 行）
  patternSec.append(
    h('div', { class: 'sec-head' }, h('h2', { text: 'パスパターン' }),
      h('div', { class: 'sec-tools' }, linkButton('既知の形式から作成', () => fromKnown(null)), linkButton('パスパターンを自動生成', () => fromNames()), menuButton('履歴から', (e) => historyMenu(e.currentTarget)))),
    pi.el, patternErr, hint,
    h('div', { class: 'line pattern-opts' }, ic, icWarn, prefixLine));

  async function historyMenu(anchor) {
    const res = await api.get('/api/v1/history?menu=1');
    const items = res.items.map((it) => ({
      text: `${it.pinned ? '［ピン留め］' : ''}${it.path_pattern.slice(0, 60)}${it.path_pattern.length > 60 ? '…' : ''}　${it.targets_summary}`,
      onClick: async () => { await fromCondition(it.condition, { shift: true }); ctx.navigate('/search', { replace: true }); },
    }));
    openMenu(anchor, items.length ? items : [h('div', { class: 'menu-text', text: '検索履歴はありません。' })]);
  }

  // ---------------------------------------------------------------- 変数
  const choiceFilters = new Map(); // 選択肢の変数の絞り込みの文字（行を描き直しても保つ）
  const drafts = new Map(); // 値の入力欄の、まだ値に加えていない文字（「変数の名前|欄」→ 文字。行を描き直しても保つ。Issue #61）
  /** 削除した変数の、絞り込みの文字と入力中の文字を捨てます。 */
  const forgetVar = (n) => {
    choiceFilters.delete(n);
    for (const k of [...drafts.keys()]) if (k.startsWith(`${n}|`)) drafts.delete(k);
  };
  // 日時の入力欄（期間の開始・終了）で入力している間は、変数の欄を描き直しません。
  // Chrome は日付・時刻の部品を 1 つ変えるたびに change を出すため、描き直すとフォーカスが外れ、
  // 続けて打った数字が失われていました（「15」と打つと「1」だけ入る）。値はそのつど状態に入れ、
  // 描き直しは日時の入力欄からフォーカスが離れたときにまとめて行います。
  // フォーカスの有無は focusin・focusout で追います（日付の部品を打ち終えたときの change では、
  // document.activeElement が一時的に body を返すことがあるため）。
  let varsPending = false;
  let dtInput = null;
  let pointerInVars = false;
  const dtFocused = () => !!(dtInput && dtInput.isConnected && varsSec.contains(dtInput));
  varsSec.addEventListener('focusin', (e) => {
    dtInput = e.target.classList && e.target.classList.contains('dt-input') ? e.target : null;
  });
  // 描き直しを待っていたら、日時の入力欄から離れたときに描き直します。フォーカスのあった部品は、
  // 描き直した後も同じ部品に戻します（drawVars の redrawKeeping）
  const flushVars = () => {
    if (!varsPending || dtFocused() || pointerInVars || !ctx.isCurrent()) return;
    drawVars();
  };
  // 変数の欄でマウスのボタンを押している間も、描き直しを待ちます（押している間に描き直すと、
  // ボタンが作り直されて押したことにならないため。打った後の解析は 300 ミリ秒後に描き直します）
  varsSec.addEventListener('pointerdown', (e) => {
    // プルダウン（select）は除きます。押すとブラウザーの一覧が開き、一覧の上で離した pointerup はページに届かないため、
    // 押している状態のまま残り、次にどこかをクリックするまで描き直されませんでした（依頼 2026-11-29（3）の 1:
    // 「任意」・「次のうちいずれか」などを変えても、クリックしないと画面に反映されない）
    if (e.target.closest && e.target.closest('select')) return;
    pointerInVars = true;
    const done = () => {
      window.removeEventListener('pointerup', done, true);
      window.removeEventListener('pointercancel', done, true);
      setTimeout(() => { pointerInVars = false; flushVars(); }, 0);
    };
    window.addEventListener('pointerup', done, true);
    window.addEventListener('pointercancel', done, true);
  }, true);
  // プルダウンで値を選んだときは、押している状態を解いてから（変更の処理より先に）描き直せるようにします
  varsSec.addEventListener('change', (e) => {
    if (e.target.tagName === 'SELECT') pointerInVars = false;
  }, true);
  varsSec.addEventListener('focusout', (e) => {
    if (e.target === dtInput) dtInput = null;
    setTimeout(flushVars, 0);
  });
  const rows = new Map(); // 変数の名前 → 行（入力中に表示だけを差し替えるため）
  let varCount = null;
  const varCountText = () => (held && held.held ? `一致する Blob: ${num(held.count)} 件（${size(held.bytes)}。保持している一覧から算出）` : '');
  function drawVars() {
    if (dtFocused() || pointerInVars) {
      varsPending = true;
      // 入力欄は作り直さず、検索する期間の表示・期間の帯・一致する Blob の件数だけを最新にします（v1.7.2。
      // 以前は、日時の入力欄から離れる（ほかの場所をクリックする）まで、表示が変わりませんでした）
      for (const [n, row] of rows) row.refreshInfo?.((analysis?.datetimes || []).find((x) => x.name === n) || null);
      if (varCount) { varCount.textContent = varCountText(); varCount.hidden = !varCount.textContent; }
      return;
    }
    varsPending = false;
    // 描き直しても、フォーカスのあった部品とスクロールの位置を保ちます（Issue #60）
    redrawKeeping(varsSec, drawVarsNow);
  }

  function drawVarsNow() {
    clear(varsHead);
    clear(varsScroll);
    const headRow = h('div', { class: 'line' }, h('h2', { text: '変数' }));
    if (analysis?.merge) {
      headRow.append(h('span', { class: 'merge-hint' }, `${analysis.merge.names.join('・')} を 1 つの日時の変数にまとめられます。`,
        linkButton('まとめる', () => {
          state.path_pattern = analysis.merge.pattern;
          for (const n of analysis.merge.names) delete state.variables[n];
          pi.value = state.path_pattern;
          save();
          analyze();
        })));
    }
    varCount = h('span', { class: 'muted var-count', text: varCountText() });
    varCount.hidden = !varCount.textContent;
    headRow.append(varCount);
    rows.clear();
    varsHead.append(headRow);
    const names = Object.keys(state.variables);
    const inPattern = new Set((analysis?.variables || []).filter((v) => v.in_pattern).map((v) => v.name));
    // まとめて削除・クリア（v1.8.0。依頼者の依頼: 変数の削除がわかりにくい。一括で削除したい）
    const unused = analysis ? names.filter((n) => !inPattern.has(n)) : [];
    const actions = h('span', { class: 'vars-actions' });
    if (unused.length) {
      actions.append(removeButton(`使われていない変数をすべて削除（${unused.length}）`, () => {
        for (const n of unused) { delete state.variables[n]; forgetVar(n); }
        save();
        drawVars();
        toast(`パスパターンに含まれていない変数を ${unused.length} 個削除しました。`);
      }, { title: unused.map((n) => (state.variables[n]?.label ? `${state.variables[n].label}（${n}）` : n)).join('、') }));
    }
    if (names.length || state.path_pattern) {
      actions.append(removeButton('パスパターンと変数をクリア', async () => {
        const ok = await confirmDialog({ title: 'パスパターンと変数をクリアしますか', body: 'パスパターンと、すべての変数（値の指定・表示名を含む）を消去します。接続先はそのまま残ります。', okText: 'クリア' });
        if (!ok) return;
        state.path_pattern = '';
        state.variables = {};
        choiceFilters.clear();
        drafts.clear();
        pi.value = '';
        save();
        analyze();
      }));
    }
    if (actions.childNodes.length) headRow.append(actions);
    if (!names.length) {
      varsScroll.append(h('p', { class: 'muted', text: 'パスパターンに {{名前}} と記述すると、変数を指定できます。' }));
      return;
    }
    const formatsOf = (n) => [...state.path_pattern.matchAll(new RegExp(`\\{\\{${n}=([^{}]*)\\}\\}`, 'g'))].map((m) => m[1]);
    for (const n of names) {
      const def = state.variables[n];
      const row = variableRow({
        error: varIssue && varIssue.name === n ? varIssue.message.replace(`変数「${n}」: `, '') : null,
        name: n, def, inPattern: analysis ? inPattern.has(n) : true, formats: formatsOf(n), inputTimezone: state.input_timezone,
        dtInfo: (analysis?.datetimes || []).find((x) => x.name === n) || null,
        onChange: () => { save(); drawVars(); analyzeSoon(); },
        onQuietChange: () => { save(); analyzeSoon(); },
        choiceFilter: { get: () => choiceFilters.get(n) || '', set: (f) => choiceFilters.set(n, f) },
        drafts: { get: (k) => drafts.get(`${n}|${k}`) || '', set: (k, x) => drafts.set(`${n}|${k}`, x) },
        onInputTimezone: (tz) => { state.input_timezone = tz; save(); drawVars(); analyze(); },
        onRemove: () => { delete state.variables[n]; forgetVar(n); save(); drawVars(); },
        // [Azure から候補を取得]: 結果（values・complete・method）を返します。onStart には処理の ID を渡します（進み具合と中止）
        fetchCandidates: state.targets.length ? (onStart) => runTask('POST', '/api/v1/suggest/values', {
          target: toCondition().targets[0], name: n, path_pattern: state.path_pattern, variables: toCondition().variables,
          ignore_case: state.ignore_case, input_timezone: state.input_timezone,
        }, onStart) : null,
        shiftHint: state.shift && def.type === 'datetime' && def.value?.mode === 'period' ? () => shiftToToday(def) : null,
        scanAll: state.targets.length ? () => scanAll(n) : null,
      });
      rows.set(n, row);
      varsScroll.append(row);
    }
  }

  // [すべての Blob を確認]（v1.6.0）: クイックスキャンで作った選択肢・期間を、すべての Blob から求め直します
  async function scanAll(n) {
    const def = state.variables[n];
    const r = await runTask('POST', '/api/v1/pattern/scan', { target: toCondition().targets[0], path_pattern: state.path_pattern, names: [n],
      variables: toCondition().variables, ignore_case: state.ignore_case, input_timezone: state.input_timezone });
    if (def.type === 'datetime') {
      const f = r.found[n];
      if (f) {
        const old = def.found ? periodFromFound(def.found, def.path_timezone || 'utc', state.input_timezone) : null;
        const v = def.value || {};
        def.found = f;
        const p = periodFromFound(f, def.path_timezone || 'utc', state.input_timezone);
        // 期間が、前の「Blob が存在する期間」のままなら、新しい期間に合わせます
        if (v.mode === 'any' || (v.mode === 'period' && old && v.start === old.start && v.end === old.end)) def.value = { ...v, mode: 'period', start: p.start, end: p.end };
      } else {
        def.found = null;
      }
      toast('すべての Blob を確認しました。Blob が存在する期間を更新しました。');
    } else {
      const v = def.value;
      const vals = r.choices[n] || [];
      const all = v.selected.length === v.options.length;
      const added = vals.filter((x) => !v.options.includes(x));
      v.options = [...v.options, ...added];
      // すべて選択していたなら、新しい値も選択します。そうでなければ選択せず、「新規」の印を付けます
      if (all) v.selected = [...v.selected, ...added];
      else def.new_options = [...new Set([...(def.new_options || []), ...added])];
      delete def.from_sample;
      toast(added.length ? `すべての Blob を確認しました。新しい値が ${num(added.length)} 個見つかりました${all ? '（選択済み）' : '（未選択）'}。` : 'すべての Blob を確認しました。新しい値はありません。');
    }
    if (def.type === 'datetime' && def.found) def.found.complete = true;
    def.touched = true;
    save();
    drawVars();
    analyze();
  }

  // 保持した一覧の状態と、件数の見込み（Azure への要求はしません）
  async function checkListing() {
    const c = toCondition();
    if (!c.targets.length || !state.path_pattern || c.targets.some((t) => !t.container)) { held = null; drawListing(); return; }
    try { held = await api.post('/api/v1/listing/status', { condition: c }); } catch { held = null; }
    if (!ctx.isCurrent()) return;
    drawListing();
    drawVars();
  }
  const checkListingSoon = debounce(checkListing, 500);

  function drawListing() {
    clear(listingLine);
    if (refreshNext) {
      listingLine.append(h('span', { text: '検索の開始時に、Blob の一覧を Azure から取得し直します。' }),
        linkButton('取り消す', () => { refreshNext = false; drawListing(); }));
      return;
    }
    if (!held || !held.held) return;
    const min = Math.max(0, Math.floor((Date.now() - Date.parse(held.fetched_at)) / 60000));
    listingLine.append(h('span', { text: min < 1 ? '1 分以内に取得した Blob の一覧を使用します。' : `${num(min)} 分前に取得した Blob の一覧を使用します。` }),
      linkButton('最新の情報に更新', () => { refreshNext = true; drawListing(); }));
  }

  function shiftToToday(def) {
    const v = def.value;
    const parse = (s) => {
      const m = String(s || '').match(/^(\d{4})[-/]?(\d{1,2})?[-/]?(\d{1,2})?(.*)$/);
      return m ? new Date(Number(m[1]), (Number(m[2]) || 1) - 1, Number(m[3]) || 1) : null;
    };
    const end = parse(v.end);
    const start = parse(v.start);
    if (!end || !start) return;
    const today = new Date();
    today.setHours(0, 0, 0, 0);
    const days = Math.round((today - end) / 86400000);
    const shift = (s) => {
      const m = String(s).match(/^(\d{4})[-/]?(\d{1,2})[-/]?(\d{1,2})(.*)$/);
      if (!m) return s;
      const d = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]) + days);
      const p = (x) => String(x).padStart(2, '0');
      return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}${m[4]}`;
    };
    v.start = shift(v.start);
    v.end = shift(v.end);
    // 追加の期間（v1.5.0）も、同じ日数だけ動かします
    for (const p of Array.isArray(v.more) ? v.more : []) { p.start = shift(p.start); p.end = shift(p.end); }
    def.touched = true;
    save();
    drawVars();
    analyze();
  }

  // ---------------------------------------------------------------- 解析（通信なし）
  async function analyze() {
    const containers = state.targets.map((t) => t.container).filter(Boolean);
    let res;
    try {
      res = await api.post('/api/v1/pattern/analyze', { path_pattern: state.path_pattern, containers, variables: toCondition().variables, ignore_case: state.ignore_case, input_timezone: state.input_timezone });
    } catch {
      return;
    }
    if (!ctx.isCurrent()) return;
    analysis = res;
    // 変数の一覧を更新します（値を入力していない、パスパターンにない変数は削除します）
    for (const v of res.variables) {
      if (v.new && !state.variables[v.name]) state.variables[v.name] = { ...v.definition };
      if (!v.in_pattern && state.variables[v.name] && !state.variables[v.name].touched) delete state.variables[v.name];
      if (v.in_pattern && state.variables[v.name] && v.definition.type === 'datetime' && state.variables[v.name].type !== 'datetime') state.variables[v.name] = { ...v.definition };
    }
    save();
    const iss = res.issues[0];
    showIssue(iss);
    pi.setError(iss && iss.pos ? iss.pos - 1 : null);
    clear(hint);
    hint.hidden = true;
    if (res.literal_hint) {
      hint.hidden = false;
      hint.append(h('span', { text: '記号を含む文字列です。' }), linkButton('記号を文字として扱う', () => { state.path_pattern = res.literal_hint; pi.value = state.path_pattern; save(); analyze(); }));
    }
    if (res.url_hint) {
      hint.hidden = false;
      const u = res.url_hint;
      hint.append(h('span', { text: 'Blob の URL です。' }), linkButton('ストレージアカウント・コンテナー・パスに分けて入力', async () => {
        if (u.has_sas) {
          toast('URL に SAS が含まれています。接続先の追加画面の「SAS URL」から追加してください。');
        }
        state.path_pattern = (u.path || '').replace(/[.^$*+?()[\]\\|{}]/g, '\\$&');
        if (!state.targets.some((t) => t.storage_account === u.storage_account && t.container === u.container)) {
          state.targets.push({ storage_account: u.storage_account, endpoint_suffix: u.endpoint_suffix, container: u.container, auth_kind: null, resolved: false, warnings: [] });
        }
        pi.value = state.path_pattern;
        save();
        drawTargets();
        analyze();
      }));
    }
    if (!state.path_pattern) prefixLine.textContent = '';
    else if (iss) prefixLine.textContent = '';
    else if (!res.prefixes.length || (res.prefixes.length === 1 && !res.prefixes[0])) prefixLine.textContent = '一覧の取得の範囲: コンテナー全体';
    else {
      const shown = res.prefixes.length === 1 ? res.prefixes[0] : commonPrefix(res.prefixes);
      prefixLine.textContent = `一覧の取得の範囲: ${shown} で始まる Blob${res.prefixes.length > 1 ? `（${res.prefixes.length} 種類）` : ''}`;
    }
    // 大文字・小文字を区別しない部分（既知の形式の resourceId= の後など）や、値が決まらない階層（任意の変数など）は、
    // 検索のときに Azure の階層の名前を確かめて、さらに絞り込みます（v1.8.3）
    if (prefixLine.textContent && res.walk_narrow) prefixLine.textContent += '（検索のときに、Azure の階層の名前を確かめて、さらに絞り込みます）';
    drawVars();
    drawTargets();
    checkListingSoon();
  }
  const analyzeSoon = debounce(analyze, 300);

  /** 誤りを表示します。変数の値の指定の誤り（位置がなく、変数の名前がある）は、その変数の欄に表示します。 */
  function showIssue(iss) {
    varIssue = iss && !iss.pos && iss.name && state.variables[iss.name] ? iss : null;
    const top = iss && !varIssue ? iss : null;
    patternErr.hidden = !top;
    patternErr.textContent = top ? (top.pos ? `${top.pos} 文字目: ${top.message}` : top.message) : '';
  }

  function commonPrefix(list) {
    let p = list[0] || '';
    for (const s of list) while (!s.startsWith(p)) p = p.slice(0, -1);
    return p;
  }

  // ---------------------------------------------------------------- 検索
  async function startSearch() {
    // 値の入力欄に入力したまま（Enter を押さずに）検索した場合も、その値を使います（Issue #61）
    for (const row of [...rows.values()]) row.commitDrafts?.();
    if (!state.targets.length) {
      toast('接続先を追加してください。', { error: true });
      return;
    }
    const noAuth = state.targets.findIndex((t) => !t.auth_kind || t.resolved === false);
    if (noAuth >= 0) {
      const el = targetsSec.querySelector(`[data-auth-index="${noAuth}"]`);
      el.scrollIntoView({ block: 'center' });
      el.focus();
      toast('認証方式を選択してください。', { error: true });
      return;
    }
    const noCont = state.targets.findIndex((t) => !t.container);
    if (noCont >= 0) {
      const el = targetsSec.querySelector(`[data-target-index="${noCont}"]`);
      if (el) { setError(el, 'コンテナー名を入力してください。'); el.focus(); }
      return;
    }
    try {
      const r = await api.post('/api/v1/searches', { condition: toCondition(), refresh: refreshNext });
      refreshNext = false;
      ctx.navigate(`/searches/${r.search_id}`);
    } catch (e) {
      if (e.data && e.data.issues) {
        const iss = e.data.issues[0];
        showIssue(iss);
        drawVars();
        const err = varIssue && rows.get(varIssue.name)?.querySelector('.var-error');
        if (err) err.scrollIntoView({ block: 'nearest' });
        else pi.focus();
      } else if (e.data && e.data.target_index !== undefined) {
        toastError(e);
      } else {
        toastError(e);
      }
    }
  }
  const onKey = (e) => {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && !document.querySelector('dialog[open]')) {
      e.preventDefault();
      startSearch();
    }
  };
  document.addEventListener('keydown', onKey);
  ctx.onLeave(() => document.removeEventListener('keydown', onKey));

  drawTargets();
  drawVars();
  analyze();
}
