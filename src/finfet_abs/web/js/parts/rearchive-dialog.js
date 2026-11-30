// リハイドレートした Blob を Archive 層に戻すダイアログ（2026-11-30）。ジョブのページ（キュー・終了）と、ジョブの詳細から開きます。
// 複数のジョブを選んで、まとめて戻せます（同じ Blob は 1 回だけ戻します）。

import * as api from '../api.js';
import { button, h } from '../dom.js';
import { on } from '../events.js';
import { num, size } from '../format.js';
import { runTask } from '../task.js';
import { openDialog } from './dialog.js';
import { toast, toastError } from './toast.js';

const TIER_ORDER = ['Hot', 'Cool', 'Cold'];

function conditions() {
  return h('ul', { class: 'rearchive-conds' },
    h('li', { text: '対象は、検索した時点で Archive 層にあり、本ツールでリハイドレートの完了を確認した Blob だけです。' }),
    h('li', { text: 'ダウンロード待ちなど、本ツールのどれかのジョブで処理中の Blob は、対象にしません。' }),
    h('li', { text: '戻す前に Blob の情報を確かめ、取得の後に書き換えられた Blob・リハイドレート中の Blob は戻しません。' }));
}

/**
 * Archive 層に戻すダイアログを開きます。
 * @param {string[]} ids ジョブの ID
 * @returns {Promise<boolean>} 戻す処理を行ったか
 */
export async function openRearchive(ids) {
  let p;
  try {
    p = await api.post('/api/v1/jobs/actions/rearchive-preview', { ids });
  } catch (e) { toastError(e); return false; }
  return new Promise((resolve) => {
    let ran = false;
    const d = openDialog({ title: 'Archive 層に戻す', width: 640, onClose: () => resolve(ran) });
    if (!p.blobs) {
      d.setBody(h('p', { text: ids.length > 1 ? '選択したジョブに、Archive 層に戻せる Blob はありません。' : 'このジョブに、Archive 層に戻せる Blob はありません。' }), conditions());
      d.setFoot(h('span.push'), button('閉じる', () => d.close(), { primary: true }));
      return;
    }
    const tiers = TIER_ORDER.filter((t) => p.by_tier[t]).map((t) => `${t} ${num(p.by_tier[t])} 件`)
      .concat(Object.keys(p.by_tier).filter((t) => !TIER_ORDER.includes(t)).map((t) => `${t} ${num(p.by_tier[t])} 件`));
    const coolish = (p.by_tier.Cool || 0) + (p.by_tier.Cold || 0);
    d.setBody(
      h('p', { text: `${ids.length > 1 ? `選択したジョブ ${num(ids.length)} 件のうち ${num(p.jobs)} 件` : 'このジョブ'}に、Archive 層に戻せる Blob が ${num(p.blobs)} 件（${size(p.bytes)}）あります。` }),
      p.items > p.blobs ? h('p', { class: 'muted', text: `複数のジョブにある同じ Blob（${num(p.items - p.blobs)} 件分）は、1 回だけ戻します。` }) : null,
      h('p', { text: `いまの層（リハイドレートの後）: ${tiers.join('・')}` }),
      conditions(),
      h('div', { class: 'notice' },
        h('p', { text: '戻した Blob を再び取得するには、もう一度リハイドレートが必要です（数時間〜15 時間程度かかり、費用がかかります）。' }),
        coolish ? h('p', { text: 'Cool 層・Cold 層の Blob を、最低保存期間（Cool は 30 日・Cold は 90 日）より前に Archive 層に移すと、早期削除の料金がかかります。' }) : null,
        h('p', { text: 'Archive 層には 180 日の最低保存期間があります。' })),
    );
    const startBtn = button('Archive 層に戻す', () => start(), { primary: true });
    d.setFoot(h('span.push'), button('キャンセル', () => d.close()), startBtn);

    async function start() {
      startBtn.disabled = true;
      const prog = h('p', { 'aria-live': 'polite', text: `Archive 層に戻しています… 0 / ${num(p.blobs)} 件` });
      d.setBody(prog);
      d.setFoot(h('span.push'), button('閉じる', () => d.close()));
      let tid = null;
      const off = on('rearchive.progress', (e) => { if (!tid || e.id === tid) prog.textContent = `Archive 層に戻しています… ${num(e.done)} / ${num(e.total)} 件`; });
      try {
        const r = await runTask('POST', '/api/v1/jobs/actions/rearchive', { ids }, (id) => { tid = id; });
        ran = true;
        showResult(r);
      } catch (e) {
        prog.textContent = `Archive 層に戻せませんでした: ${e.message}`;
        toastError(e);
      } finally { off(); }
    }

    function showResult(r) {
      const parts = [`戻した ${num(r.done)} 件`];
      if (r.already) parts.push(`すでに Archive 層だった ${num(r.already)} 件`);
      if (r.skipped_count) parts.push(`戻さなかった ${num(r.skipped_count)} 件`);
      if (r.error_count) parts.push(`エラー ${num(r.error_count)} 件`);
      const rows = [...r.errors, ...r.skipped];
      d.setBody(
        h('p', { text: `${parts.join('・')}（対象 ${num(r.total)} 件）` }),
        rows.length ? h('div', { class: 'table-scroll' }, h('table', { class: 'simple-table' },
          h('thead', null, h('tr', null, h('th', { text: 'Blob' }), h('th', { text: 'ジョブ' }), h('th', { text: '理由' }))),
          h('tbody', null, rows.map((x) => h('tr', null, h('td', { text: `${x.storage_account}/${x.container}/${x.blob_name}` }),
            h('td', { text: x.job_name }), h('td', { text: x.reason })))))) : null,
        rows.length && rows.length < (r.skipped_count + r.error_count) ? h('p', { class: 'muted', text: `先頭の ${num(rows.length)} 件を表示しています。` }) : null,
        r.skipped_count || r.error_count ? h('p', { class: 'muted', text: '戻さなかった Blob・エラーの Blob は、あとで再び戻せます。' }) : null,
      );
      d.setFoot(h('span.push'), button('閉じる', () => d.close(), { primary: true }));
      toast(`Archive 層に戻しました（${parts.join('・')}）`);
    }
  });
}
