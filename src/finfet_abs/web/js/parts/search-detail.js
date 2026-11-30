// 検索の詳細のダイアログ（2026-11-30）。検索の終了のポップアップの [詳細] と、検索結果のページの [検索の詳細] から開きます。
// 概要（状態・時刻・一致の件数と大きさ・アクセス層ごと）、一致しなかった・打ち切った場合の手がかり、条件、接続先ごとの結果を示し、
// [詳細をコピー] で問い合わせ用の文をコピーできます（秘密情報は含めません）。

import * as api from '../api.js';
import { button, copyText, h, navButton } from '../dom.js';
import { dateFull, duration, num, size } from '../format.js';
import { openDialog } from './dialog.js';
import { toast, toastError } from './toast.js';

const STATUS = { running: '実行中', completed: '完了', cancelled: '中止', failed: '検索の失敗' };
const TARGET_STATUS = { waiting: '待機中', listing: '取得中', running: '取得中', done: '完了', completed: '完了', error: 'エラー', skipped: 'スキップ', cancelled: '中止' };
const TIER_ORDER = ['Hot', 'Cool', 'Cold', 'Archive', ''];

/** 一致しなかった・打ち切った・エラーがあった場合の手がかり。 */
export function searchHints(info) {
  const out = [];
  const targets = info.targets || [];
  const listed = targets.reduce((a, t) => a + (t.listed || 0), 0);
  const cond = info.condition || {};
  if (info.status === 'completed' && !info.matched_count) {
    if (!listed) {
      out.push('一覧の範囲（パスパターンの先頭の、値が決まる部分から求めた prefix）に、Blob がありませんでした。コンテナー名と、パスパターンの先頭の文字（フォルダー名など）が正しいかを確かめてください。');
    } else {
      out.push(`一覧した ${num(listed)} 件の Blob のうち、パスパターンに一致するものはありませんでした。`);
      const vars = Object.values(cond.variables || {});
      if (vars.some((v) => v.type === 'datetime')) out.push('日時の変数の期間に、Blob がある日時が含まれているかを確かめてください（変数の欄の「Blob が存在する期間」の帯で確かめられます）。');
      if (vars.some((v) => v.type === 'choice' || (v.value && v.value.mode === 'one_of'))) out.push('選択肢・「次のうちいずれか」の値が、実際の Blob 名と同じ書き方かを確かめてください。');
      if (!cond.ignore_case) out.push('大文字と小文字を区別して照合しています。区別しない場合は、検索のページの「大文字と小文字を区別しない」をオンにしてください。');
      out.push('検索のページの [パスパターンを自動生成] で、実際の Blob 名からパスパターンを作ることもできます。');
    }
  }
  if (info.truncated) out.push(`一致した Blob が上限（設定の「検索」の「検索結果の上限」${info.max_results ? `: ${num(info.max_results)} 件` : ''}）に達したため、残りの Blob は調べていません。条件を絞り込んでください。`);
  for (const t of targets) {
    if (t.status === 'error' && t.error) out.push(`${t.storage_account}/${t.container}: ${t.error.message || ''}${t.error.code ? `（${t.error.code}）` : ''}`);
    else if (t.error && t.error.note) out.push(`${t.storage_account}/${t.container}: ${t.error.note}`);
  }
  return out;
}

/** 問い合わせ用の文（秘密情報は含めません）。 */
function detailText(info) {
  const cond = info.condition || {};
  const lines = [
    `FinFeT ${window.__finfetVersion || ''}`.trim(),
    `検索: ${info.id}`,
    `状態: ${STATUS[info.status] || info.status}${info.truncated ? '（上限で打ち切り）' : ''}`,
    `開始: ${info.started_at || ''}　終了: ${info.ended_at || ''}　所要: ${info.elapsed_ms != null ? duration(info.elapsed_ms) : ''}`,
    `一致: ${num(info.matched_count || 0)} 件・${size(info.matched_bytes || 0)}`,
    `パスパターン: ${cond.path_pattern || ''}`,
    `変数: ${info.variables_summary || 'なし'}`,
    `大文字と小文字: ${cond.ignore_case ? '区別しない' : '区別する'}`,
    '接続先:',
    ...(info.targets || []).map((t) => `  ${t.storage_account}/${t.container}　${TARGET_STATUS[t.status] || t.status}　一覧 ${num(t.listed || 0)} 件・一致 ${num(t.matched || 0)} 件・要求 ${num(t.requests || 0)} 回${t.elapsed_ms != null ? `・${duration(t.elapsed_ms)}` : ''}${t.error ? `　${t.error.code || ''} ${t.error.message || t.error.note || ''}` : ''}`),
  ];
  return lines.join('\n');
}

/**
 * 検索の詳細のダイアログを開きます。
 * @param {string} sid 検索の ID
 * @param {{showOpen?: boolean}} [opt] showOpen: [検索結果を開く] を表示する（検索結果のページの外から開く場合）
 */
export async function openSearchDetail(sid, opt = {}) {
  let info;
  try {
    info = await api.get(`/api/v1/searches/${encodeURIComponent(sid)}`);
  } catch (e) {
    toastError(e);
    return;
  }
  const cond = info.condition || {};
  const targets = info.targets || [];
  const listed = targets.reduce((a, t) => a + (t.listed || 0), 0);
  const requests = targets.reduce((a, t) => a + (t.requests || 0), 0);
  const tiers = Object.entries(info.tier_counts || {}).sort((a, b) => TIER_ORDER.indexOf(a[0]) - TIER_ORDER.indexOf(b[0]));

  const kv = (pairs) => h('dl', { class: 'kv' }, ...pairs.filter(Boolean).flatMap(([k, v]) => [h('dt', { class: 'muted', text: k }), h('dd', null, v)]));
  const summary = kv([
    ['状態', `${STATUS[info.status] || info.status}${info.truncated ? '（上限で打ち切り）' : ''}`],
    ['日時', `${dateFull(info.started_at)} 〜 ${info.ended_at ? dateFull(info.ended_at) : ''}${info.elapsed_ms != null ? `（${duration(info.elapsed_ms)}）` : ''}`],
    ['一致', `${num(info.matched_count || 0)} 件・${size(info.matched_bytes || 0)}`],
    tiers.length ? ['アクセス層', tiers.map(([t, v]) => `${t || '層なし'} ${num(v[0])} 件・${size(v[1])}`).join('、')] : null,
    ['一覧した Blob', `${num(listed)} 件（要求 ${num(requests)} 回）`],
  ]);
  const hints = searchHints(info);
  const hintSec = hints.length ? h('div', { class: 'part status-warn search-hints' }, h('strong', { text: info.matched_count ? '確認してください' : '一致しなかった場合の確認' }),
    h('ul', null, ...hints.map((x) => h('li', { text: x })))) : null;
  const condSec = kv([
    ['接続先', info.targets_summary || ''],
    ['パスパターン', h('span', { class: 'mono', text: cond.path_pattern || '' })],
    ['変数', info.variables_summary || 'なし（または値の指定なし）'],
    ['大文字と小文字', cond.ignore_case ? '区別しない' : '区別する'],
  ]);
  const table = h('table', { class: 'simple-table' },
    h('thead', null, h('tr', null, ...['接続先', '状態', '一覧', '一致', '要求', '所要'].map((x, i) => h('th', { text: x, class: i >= 2 ? 'num' : undefined })))),
    h('tbody', null, ...targets.map((t) => h('tr', null,
      h('td', { class: 'mono', text: `${t.storage_account}/${t.container}` }),
      h('td', { text: TARGET_STATUS[t.status] || t.status }),
      h('td', { class: 'num', text: num(t.listed || 0) }),
      h('td', { class: 'num', text: num(t.matched || 0) }),
      h('td', { class: 'num', text: num(t.requests || 0) }),
      h('td', { class: 'num', text: t.elapsed_ms != null ? duration(t.elapsed_ms) : '' })))));

  const d = openDialog({
    title: '検索の詳細',
    width: 760,
    body: [summary, hintSec, h('h3', { text: '条件' }), condSec, h('h3', { text: '接続先ごとの結果' }), h('div', { class: 'table-scroll' }, table)],
  });
  d.setFoot(button('詳細をコピー', async () => { if (await copyText(detailText(info))) toast('詳細をコピーしました'); }), h('span.push'),
    opt.showOpen ? navButton('検索結果を開く', `/searches/${sid}`, { onclick: () => d.close(true) }) : null,
    button('閉じる', () => d.close(true), { primary: !opt.showOpen }));
}
