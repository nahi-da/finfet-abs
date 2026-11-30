// ジョブの作成のダイアログ（4.4.7）と、保存するパスの重複の確認のダイアログ（4.4.8）。

import * as api from '../api.js';
import { button, clear, debounce, h, linkButton } from '../dom.js';
import { dateShort, num, size } from '../format.js';
import { openDialog } from './dialog.js';
import { pickFolder } from './folder.js';
import { checkbox, checkInput, focusFirstError, formGrid, radios, radioValue, row, select, setError, showRow, textInput } from './form.js';
import { toast } from './toast.js';
import { VirtualTable } from './table.js';
import { pathBlocks } from './path-blocks.js';

const TIER_ORDER = ['Archive', 'rehydrating', 'Hot', 'Cool', 'Cold', ''];
/** このジョブの Blob どうしで保存するパスが重なるときの解決の方法（4.4.8） */
const DUP_LABELS = { suggest: '提案したパスに変更', number: '重なる Blob に番号を付ける', skip: '重なる Blob の 2 件目以降を取得しない' };

/** 画面の呼び出し元の指定を、API の source にします。 */
function toSource(opt) {
  if (opt.source === 'search') return { kind: 'search', search_id: opt.searchId, only_visible: opt.filter || null };
  if (opt.source === 'urls') return { kind: 'urls', token: opt.token, auth: opt.auth || {} };
  return { kind: 'job', job_id: opt.jobId, item_ids: opt.itemIds || null };
}

function tierLabel(t) {
  return t === 'rehydrating' ? 'リハイドレート中' : (t || '層なし');
}

/**
 * ジョブの作成のダイアログを開きます。
 * @param {{source: 'search'|'urls'|'job', searchId?: string, filter?: Object, token?: string, auth?: Object,
 *          jobId?: string, itemIds?: number[], title?: string, initial?: Object, submit?: (body: Object) => Promise<string>}} opt
 * @returns {Promise<string|null>} 作ったジョブの ID
 */
export async function openCreateJobDialog(opt) {
  const source = toSource(opt);
  const [pv, st] = await Promise.all([api.post('/api/v1/jobs/preview', { source }), api.get('/api/v1/settings')]);
  const s = st.values;
  const init = {
    method: s['fetch.method'], target_tier: s['rehydrate.target_tier'], priority: s['rehydrate.priority'],
    directory: s['fetch.directory'], job_folder: s['fetch.job_folder'], path_structure: s['fetch.path_structure'],
    path_template: s['fetch.path_template'], conflict: s['fetch.conflict'], set_mtime: s['fetch.set_mtime'],
    verify_md5: s['fetch.verify_md5'], extract: s['fetch.extract_archives'], ...(opt.initial || {}),
  };
  if (pv.url_mode && init.path_structure === 'template' && /\{\{(?!@)/.test(init.path_template || '')) init.path_template = '';

  return new Promise((resolve) => {
    let result = null;
    let dupChoice = null; // 'suggest' / 'number' / 'skip'
    let lastCheck = null;
    let checking = false; // 保存するパスを確認している間（確認の結果が出るまで追加できません）

    // ---------------------------------------------------------------- 対象
    const tiers = Object.entries(pv.tiers).sort((a, b) => TIER_ORDER.indexOf(a[0]) - TIER_ORDER.indexOf(b[0]));
    const tierText = tiers.map(([t, v]) => `${tierLabel(t)} ${num(v.count)} 件・${size(v.bytes)}`).join('、');
    const freeEl = h('span', { class: 'muted', text: pv.free_bytes != null ? `保存先の空き ${size(pv.free_bytes)}` : '' });
    const target = h('div', { class: 'line' }, h('span', { text: `${num(pv.count)} 件・${size(pv.bytes)}（${tierText}）` }), h('span.push'), freeEl);
    const nameIn = textInput(init.name || pv.default_name, { width: 'w-full', 'aria-label': 'ジョブ名', maxlength: 200 });

    // ---------------------------------------------------------------- 取得の設定
    const methodR = radios('job-method', [['rehydrate_download', 'リハイドレートしてダウンロード'], ['rehydrate_only', 'リハイドレートのみ'], ['download_only', 'ダウンロードのみ']], init.method, () => update());
    const tierSel = select([['Hot', 'Hot'], ['Cool', 'Cool'], ['Cold', 'Cold']], init.target_tier, { 'aria-label': '復元先の層' });
    const prioSel = select([['Standard', '標準'], ['High', '高']], init.priority, { 'aria-label': '優先度', onchange: () => update() });
    const dirIn = textInput(init.directory, { width: 'w-long', 'aria-label': '保存先', oninput: () => recheck() });
    const dirBtn = button('選択', async () => {
      const r = await pickFolder({ title: '保存先を選択', initial: dirIn.value });
      if (r) { dirIn.value = r.path; freeEl.textContent = `保存先の空き ${size(r.free_bytes)}`; recheck(); }
    });
    const folderChk = checkbox('ジョブのフォルダーを作成する', init.job_folder, () => recheck());
    const structSel = select([['preserve', '階層を保つ'], ['flatten', '階層を名前にする'], ['name_only', 'ファイル名のみ'], ['template', '指定する']], init.path_structure, { 'aria-label': 'パス構造', onchange: () => { update(); recheck(); } });
    const conflictSel = select([['number', '番号を付ける'], ['skip', 'スキップ'], ['overwrite', '上書き']], init.conflict, { 'aria-label': '保存先にある同名のファイル', title: '保存先のフォルダーに、同じ名前のファイルがすでにある場合の扱いです。このジョブの Blob どうしで保存するパスが重なる場合は、別に解決します' });
    const tmplIn = textInput(init.path_template, { width: 'w-full', mono: true, 'aria-label': '保存するパス', list: 'job-tmpl-list', oninput: () => recheck() });
    const tmplList = h('datalist', { id: 'job-tmpl-list' });
    const examples = h('div', { class: 'field-note mono' });
    const dupLine = h('div', { class: 'line status-warn', hidden: true });
    const existLine = h('div', { class: 'field-note', hidden: true });
    const mtimeChk = checkbox('最終更新日時をファイルに設定する', init.set_mtime);
    const md5Chk = checkbox('MD5 を照合する', init.verify_md5);
    const extractChk = checkbox('ダウンロードの後に圧縮ファイルを展開する（zip・tar・gz・bz2・xz）', !!init.extract);

    const fetchRows = row('取得の方法', methodR);
    const tierRows = row('復元先の層', h('div', { class: 'line' }, tierSel, h('span', { class: 'labeled' }, h('span', { text: '優先度' }), prioSel)));
    const dirRows = row('保存先', h('div', null, h('div', { class: 'line grow-first' }, dirIn, dirBtn),
      h('div', { class: 'line' }, folderChk, h('span', { class: 'labeled' }, h('span', { text: 'パス構造' }), structSel), h('span', { class: 'labeled' }, h('span', { text: '保存先にある同名のファイル' }), conflictSel))));
    const blocks = pathBlocks({ input: tmplIn, variables: pv.variable_info || {}, urlMode: pv.url_mode });
    const tmplRows = row('保存するパス', h('div', { class: 'tmpl-field' }, blocks, tmplIn, tmplList, examples));
    const checkRows = row('', h('div', null, dupLine, existLine, h('div', { class: 'line' }, mtimeChk, md5Chk), h('div', { class: 'line' }, extractChk)));
    const sasRows = row('認証', h('div', { class: 'status-warn' }, (pv.sas_warnings || []).map((w) => h('div', {
      text: `${w.storage_account} の SAS は ${dateShort(w.expires_at)} に期限が切れます。` + (w.before_rehydrate ? 'リハイドレートの完了前に有効期限が切れる可能性があります。' : ''),
    }))));
    showRow(sasRows, (pv.sas_warnings || []).length > 0);

    // ---------------------------------------------------------------- リハイドレートの注意
    const earlyText = pv.early_delete_count ? `Archive 層に移動してから 180 日未満の Blob が ${num(pv.early_delete_count)} 件あるため、早期削除の料金が発生します。` : '';
    const noteText = h('p');
    const confirmChk = checkbox('上の内容を確認しました', false, () => update());
    const rehydSec = h('div', { class: 'part rehydrate-note' }, noteText, confirmChk);

    const startChk = checkbox('追加したらすぐに開始する', s['queue.start_immediately']);
    const err = h('div', { class: 'field-error', role: 'alert', hidden: true });
    const addBtn = button(opt.submitText || 'キューに追加', () => submit(), { primary: true });
    // 追加できない理由（問題が残っている間はボタンを押せなくし、理由をボタンの横に示します）
    const blockedNote = h('span', { class: 'foot-reason', role: 'status', hidden: true });

    const d = openDialog({
      title: opt.title || 'ジョブを作成',
      width: 960,
      body: [formGrid(...row('対象', target), ...row('ジョブ名', nameIn), ...fetchRows, ...tierRows, ...dirRows, ...tmplRows, ...checkRows, ...sasRows), rehydSec, err],
      onClose: () => resolve(result),
    });
    d.setFoot(startChk, h('span.push'), blockedNote, button('キャンセル', () => d.close(true)), addBtn);

    const options = () => ({
      method: radioValue(methodR), target_tier: tierSel.value, priority: prioSel.value, directory: dirIn.value.trim(),
      job_folder: checkInput(folderChk).checked, path_structure: structSel.value, path_template: tmplIn.value,
      conflict: conflictSel.value, set_mtime: checkInput(mtimeChk).checked, verify_md5: checkInput(md5Chk).checked,
      extract: checkInput(extractChk).checked,
    });

    function needsRehydrate() {
      return pv.archive_count > 0 && radioValue(methodR) !== 'download_only';
    }

    function update() {
      const m = radioValue(methodR);
      showRow(tierRows, m !== 'download_only');
      showRow(tmplRows, structSel.value === 'template');
      rehydSec.hidden = !needsRehydrate();
      const tier = tierSel.value;
      noteText.textContent = `リハイドレートは取り消せません。料金は要求した時点で発生します。復元した Blob には ${tier} 層の料金がかかり、Archive 層には自動で戻りません。`
        + (prioSel.value === 'High' ? '優先度「高」は料金が高くなります。' : '優先度「標準」では、完了まで最大で 15 時間程度かかります。') + earlyText;
      refreshAdd();
    }

    /** 追加できない理由（なければ null）。 */
    function blockedReason() {
      if (!dirIn.value.trim()) return '保存先を指定してください。';
      if (checking || !lastCheck) return '保存するパスを確認しています…';
      if (lastCheck.failed) return '保存するパスを確認できませんでした。入力を変えると、もう一度確認します。';
      if (!lastCheck.ok) return '保存するパスの誤りを直してください。';
      if (lastCheck.duplicates && !dupChoice) return '保存するパスが重なる Blob の扱いを選んでください。';
      if (needsRehydrate() && !checkInput(confirmChk).checked) return 'リハイドレートの内容を確認してください。';
      return null;
    }

    function refreshAdd() {
      const why = blockedReason();
      addBtn.disabled = !!why;
      addBtn.title = why || '';
      blockedNote.hidden = !why;
      blockedNote.textContent = why || '';
    }
    tierSel.addEventListener('change', update);

    // ---------------------------------------------------------------- 保存するパスの検査（3.3.15）
    // 「番号を付ける」「2 件目以降を取得しない」の選択は、入力を変えても残します（重なりがあれば、その選択で解決します）。
    // 「提案したパスに変更」は、変えた後のパスで重なりが出れば、選び直してもらいます
    const recheckLater = debounce(() => runCheck(), 300);
    function recheck() {
      checking = true;
      refreshAdd();
      recheckLater();
    }
    let checkSeq = 0;
    async function runCheck() {
      const seq = ++checkSeq;
      let r;
      try {
        r = await api.post('/api/v1/jobs/path-check', { source, options: options() });
      } catch (e) {
        if (seq !== checkSeq) return;
        checking = false;
        const dirErr = !!(e.data && e.data.field === 'directory');
        lastCheck = { ok: dirErr, issues: [], examples: [], duplicates: null, failed: !dirErr };
        setError(dirIn, dirErr ? e.message : null);
        if (!dirErr) { err.hidden = false; err.textContent = e.message; }
        refreshAdd();
        return;
      }
      if (seq !== checkSeq) return; // 後から始めた確認の結果を使います
      checking = false;
      lastCheck = r;
      if (err.textContent && !err.hidden) err.hidden = true;
      if (dupChoice === 'suggest' && r.duplicates) dupChoice = null;
      setError(tmplIn, null);
      clear(examples);
      if (!r.ok) {
        if (structSel.value === 'template') setError(tmplIn, r.issues.map((i) => i.message).join(' '));
      } else if (structSel.value === 'template') {
        for (const e of r.examples) examples.append(h('div', { text: `例: …/${e.blob.split('/').slice(-3).join('/')} → ${e.path}` }));
      }
      drawDup();
      existLine.hidden = !r.existing;
      existLine.textContent = r.existing ? `保存先に同じ名前のファイルが ${num(r.existing)} 件あります（保存先にある同名のファイル: ${conflictSel.selectedOptions[0].text}）` : '';
      refreshAdd();
    }
    conflictSel.addEventListener('change', () => recheck());

    function drawDup() {
      clear(dupLine);
      const dup = lastCheck && lastCheck.duplicates;
      const shown = dup || dupChoice === 'suggest';
      dupLine.hidden = !shown;
      if (!shown) return;
      if (!dup) {
        dupLine.className = 'line';
        dupLine.append(h('span', { text: '重複は解決しました（提案したパスに変更）' }));
        return;
      }
      const head = `このジョブの Blob どうしで、保存するパスが重複する Blob が ${num(dup.blobs)} 件（${num(dup.places)} か所）あります`;
      if (dupChoice && dupChoice !== 'suggest') {
        dupLine.className = 'line';
        dupLine.append(h('span', { text: `${head}。重複は解決しました（${DUP_LABELS[dupChoice]}）` }), linkButton('変更', () => openDup()));
        return;
      }
      dupLine.className = 'line status-warn';
      dupLine.append(h('span', { text: `${head}。扱いを選んでください` }), linkButton('確認して選ぶ', () => openDup()));
    }

    async function openDup() {
      const choice = await openDuplicateDialog({ source, options: options(), check: lastCheck });
      if (!choice) return;
      if (choice.action === 'edit') { tmplIn.focus(); return; }
      if (choice.action === 'suggest') {
        structSel.value = 'template';
        tmplIn.value = lastCheck.suggestion; tmplIn.dispatchEvent(new Event('input'));
        update();
        await recheckNow();
        dupChoice = lastCheck && lastCheck.duplicates ? null : 'suggest';
      } else {
        dupChoice = choice.action;
      }
      drawDup();
      refreshAdd();
    }

    async function recheckNow() {
      checkSeq++;
      checking = false;
      lastCheck = await api.post('/api/v1/jobs/path-check', { source, options: options() });
    }

    // ---------------------------------------------------------------- 追加
    async function submit() {
      err.hidden = true;
      setError(dirIn, null);
      if (blockedReason()) { refreshAdd(); return; } // ボタンは押せない状態です（念のため）
      const body = {
        source, options: options(), name: nameIn.value.trim(), start: checkInput(startChk).checked,
        dup_resolution: dupChoice === 'suggest' ? null : dupChoice, confirm_rehydrate: checkInput(confirmChk).checked,
      };
      addBtn.disabled = true;
      try {
        const id = opt.submit ? await opt.submit(body) : (await api.post('/api/v1/jobs', body)).id;
        result = id;
        d.close(true);
        toast(opt.doneText || 'ジョブをキューに追加しました。', { href: `/jobs/${id}`, linkText: 'ジョブを開く' });
      } catch (e) {
        addBtn.disabled = false;
        if (e.code === 'PATH_DUPLICATE') {
          await recheckNow(); drawDup(); refreshAdd(); dupLine.scrollIntoView({ block: 'center' });
          err.hidden = false; err.textContent = e.message; return;
        }
        if (e.code === 'PATH_INVALID') { setError(tmplIn, e.message); tmplIn.focus(); return; }
        if (e.data && e.data.field === 'directory') { setError(dirIn, e.message); dirIn.focus(); return; }
        err.hidden = false;
        err.textContent = e.message;
        focusFirstError(d.body);
      }
    }

    for (const v of pv.recent_templates || []) tmplList.append(h('option', { value: v }));
    update();
    recheck();
    nameIn.focus();
  });
}

/**
 * 保存するパスの重複の確認のダイアログ（4.4.8）。
 * @returns {Promise<{action: 'suggest'|'number'|'skip'|'edit'}|null>}
 */
export function openDuplicateDialog({ source, options, check }) {
  return new Promise((resolve) => {
    let result = null;
    const dup = check.duplicates;
    const table = new VirtualTable({
      columns: [
        { key: 'path', label: '保存するパス', width: 320, render: (r) => h('span', { class: 'mono ellipsis', title: r.first ? r.path : '', text: r.first ? r.path : '' }) },
        { key: 'blob', label: 'Blob', width: 480, flex: true, render: (r) => h('span', { class: 'ellipsis', title: r.blob, text: r.blob }) },
      ],
      rowClass: (r) => (r.first ? 'group-first' : ''),
      fetch: async (offset, limit) => {
        // 組ごとに Blob を並べます（組の数ではなく行の数でページを分けるため、まとめて取得します）
        if (!table.rowsCache) {
          const res = await api.post(`/api/v1/jobs/path-check/groups${api.qs({ offset: 0, limit: 1000 })}`, { source, options });
          const rows = [];
          for (const g of res.items) {
            g.blobs.forEach((b, i) => rows.push({ id: `${g.path}|${i}`, first: i === 0, path: g.path, blob: `${b.storage_account} / ${b.container}   ${b.blob_name}` }));
          }
          table.rowsCache = rows;
        }
        return { total: table.rowsCache.length, items: table.rowsCache.slice(offset, offset + limit) };
      },
      rowId: (r) => r.id,
      minHeight: 240,
      bottomReserve: 320,
    });
    const opts = [];
    if (check.suggestion) opts.push(['suggest', '提案したパスに変更']);
    opts.push(['number', DUP_LABELS.number], ['skip', DUP_LABELS.skip]);
    const choice = radios('dup-choice', opts, opts[0][0], () => {});
    const notes = h('div', { class: 'kv' },
      check.suggestion ? [h('span', { class: 'muted', text: '提案' }), h('span', { class: 'mono', text: `${check.suggestion}   例: ${(check.suggestion_examples || []).join('、')}` })] : null,
      h('span', { class: 'muted', text: '番号' }), h('span', { class: 'mono', text: `例: ${(check.number_examples || []).join('、')}` }),
      h('span', { class: 'muted', text: '取得しない' }), h('span', { text: `${num(dup.skip_count)} 件は取得しません` }));
    const d = openDialog({
      title: '保存するパスの重複',
      width: 960,
      body: [h('p', { text: `このジョブの ${num(dup.blobs)} 件の Blob が、${num(dup.places)} か所の同じパスに保存されます。解決の方法を選ぶまで、ジョブを作成できません。` }),
        h('p', { class: 'muted', text: '「保存先にある同名のファイル」の設定は、保存先にすでにあるファイルとの重なりの扱いです。このジョブの Blob どうしの重なりには使われないため、ここで選びます。' }),
        table.el,
        h('h3', { text: '解決の方法' }), choice, notes],
      onClose: () => { table.destroy(); resolve(result); },
    });
    d.setFoot(h('span.push'), button('パスを手動で修正', () => { result = { action: 'edit' }; d.close(true); }),
      button('決定', () => { result = { action: radioValue(choice) }; d.close(true); }, { primary: true }));
    table.reload();
  });
}
