// 実行中の処理（上部のバー。2026-12-02）: 検索・ダウンロード・リハイドレートの完了の確認の進み具合を 1 行で出し、
// クリックで処理ごとの一覧を開きます。サーバーの今の状態（セッションの activity・GET /api/v1/activity・イベント activity）から出します。

import { h, navButton } from '../dom.js';
import { num, size, speed } from '../format.js';
import { openMenu } from './menu.js';

let current = null;
let list = null; // 開いている一覧（開いている間は、届いた状態で書き換えます）

/** 処理ごとの行（ダウンロード → 検索 → 完了の確認の順）。 */
function entries(a) {
  const out = [];
  const many = a.downloads.length > 1;
  for (const d of a.downloads) {
    const sp = many ? '' : `・${speed(a.speed)}`;
    out.push({
      short: many ? null : `ダウンロード中（${num(d.done)} / ${num(d.total)} 件${sp}）`,
      title: `ダウンロード: ${d.name}`,
      detail: `${num(d.done)} / ${num(d.total)} 件・${size(d.bytes_done)} / ${size(d.bytes_total)}${sp}`,
      url: d.url,
    });
  }
  if (many) out[0].short = `ダウンロード中（ジョブ ${a.downloads.length} 個・${speed(a.speed)}）`;
  for (const s of a.searches) {
    out.push({
      short: `検索中（一致 ${num(s.matched)} 件・一覧 ${num(s.listed)} 件）`,
      title: `検索: ${s.name}`,
      detail: `一致 ${num(s.matched)} 件・一覧した Blob ${num(s.listed)} 件`,
      url: s.url,
    });
  }
  const c = a.checking;
  if (c) {
    const text = c.jobs
      ? `リハイドレートの完了を確認中（${num(c.done)} / ${num(c.total)} 件）`
      : `リハイドレートの完了の確認の順番待ち（ジョブ ${num(c.waiting)} 個）`;
    out.push({
      short: text,
      title: `リハイドレートの完了の確認${c.reason === 'startup' ? '（起動時の確認）' : ''}`,
      detail: c.jobs ? `ジョブ ${num(c.jobs)} 個・${num(c.done)} / ${num(c.total)} 件${c.waiting ? `・順番待ち ${num(c.waiting)} 個` : ''}`
        : `順番待ちのジョブ ${num(c.waiting)} 個`,
      url: '/jobs',
    });
  }
  return out;
}

/** 上部のバーに出す 1 行（先頭の処理と「ほか n 件」）。 */
export function activitySummary(a) {
  if (!a) return '';
  const es = entries(a);
  if (!es.length) return '';
  // 複数のダウンロードは 1 行にまとめます（先頭の行だけが short を持ちます）
  const shown = es.filter((e) => e.short);
  const rest = shown.length - 1;
  return `${shown[0].short}${rest > 0 ? ` ほか ${rest} 件` : ''}`;
}

function drawList(opening = false) {
  if (!list || (!opening && !list.isConnected)) { list = null; return; }
  list.replaceChildren(...(current ? entries(current) : []).map((e) => h('div', { class: 'menu-item-text activity-item' },
    h('div', {}, e.title),
    h('div', { class: 'muted activity-detail' }, h('span', {}, e.detail), navButton('開く', e.url)))));
  if (!list.children.length) list.appendChild(h('div', { class: 'menu-text', text: '実行中の処理はありません。' }));
}

/** 状態を表示に反映します（null なら隠します）。 */
export function drawActivity(a) {
  current = a || null;
  const btn = document.getElementById('activity-btn');
  if (btn) {
    const text = activitySummary(current);
    btn.hidden = !text;
    btn.querySelector('.activity-text').textContent = text;
    const n = current ? entries(current).filter((e) => e.short).length : 0;
    btn.querySelector('.activity-n').textContent = n > 1 ? String(n) : '';
    btn.title = text ? `${text}。クリックで処理ごとの進み具合を開きます` : '';
    btn.setAttribute('aria-label', text || '実行中の処理');
  }
  drawList();
}

/** 処理ごとの一覧を開きます。 */
export function showActivity(anchor) {
  list = h('div', { class: 'activity-list', role: 'status' });
  drawList(true);
  openMenu(anchor, [list]);
}
