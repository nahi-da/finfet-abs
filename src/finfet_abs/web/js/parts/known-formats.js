// 既知の形式から作成（4.4.5）。

import * as api from '../api.js';
import { button, clear, debounce, h, linkButton } from '../dom.js';
import { on } from '../events.js';
import { runTask } from '../task.js';
import { openDialog } from './dialog.js';
import { formGrid, row, select, setError, textInput } from './form.js';

/**
 * ダイアログを開きます。
 * @param {{inputs?: Object, formatId?: string, target?: Object}} [opt] 初期値（コンテナー名からの提案）。
 *   target を渡すと、サブスクリプション ID・リソースグループなどの入力を、そのコンテナーの階層の名前から取得して補完します（v1.8.2）
 * @returns {Promise<Object|null>} 作った検索の部品（container, path_pattern, variables）
 */
export function openKnownFormats(opt = {}) {
  return new Promise(async (resolve) => {
    let result = null;
    const list = h('div', { class: 'kf-list' });
    const right = h('div', { class: 'kf-right' });
    const filter = textInput('', { width: 'w-full', placeholder: '絞り込み', 'aria-label': '形式の絞り込み' });
    let discoverTask = null;
    let offDiscover = () => {};
    const stopDiscover = () => {
      if (discoverTask) api.post(`/api/v1/suggest/values/${discoverTask}/cancel`).catch(() => {});
      discoverTask = null;
      offDiscover();
    };
    const d = openDialog({ title: '既知の形式から作成', width: 960, body: h('div', { class: 'kf' }, h('div', null, filter, list), right), onClose: () => { stopDiscover(); resolve(result); } });
    const { formats } = await api.get('/api/v1/known-formats');
    let current = null;
    const inputs = {};

    const drawList = () => {
      clear(list);
      const words = filter.value.toLowerCase().split(/\s+/).filter(Boolean);
      let group = null;
      for (const f of formats) {
        if (!words.every((w) => `${f.group} ${f.name} ${f.description}`.toLowerCase().includes(w))) continue;
        if (f.group !== group) {
          group = f.group;
          list.append(h('div', { class: 'kf-group', text: group }));
        }
        list.append(h('button', {
          type: 'button', class: `kf-item${current && current.id === f.id ? ' selected' : ''}`,
          onclick: () => choose(f),
        }, f.name, f.verified ? null : h('span', { class: 'muted', text: '（未確認）' })));
      }
    };
    filter.addEventListener('input', drawList);

    const preview = h('dl', { class: 'kv kf-preview' });
    const notes = h('div', { class: 'muted kf-notes' });
    const err = h('div');

    const build = async () => {
      if (!current) return null;
      const vals = Object.fromEntries(Object.entries(inputs).map(([k, el]) => [k, el.value.trim()]));
      try {
        setError(err, null);
        const b = await api.post(`/api/v1/known-formats/${current.id}/build`, { inputs: vals });
        // 作れたら、欄の誤りの表示を消します（補完で入力した欄に、前の誤りが残らないように）
        for (const el of Object.values(inputs)) setError(el, null);
        clear(preview);
        preview.append(h('dt', { text: 'コンテナー' }), h('dd', { class: 'mono', text: b.container || '（接続先の行で指定）' }),
          h('dt', { text: 'パスパターン' }), h('dd', { class: 'mono', text: b.path_pattern }));
        return b;
      } catch (e) {
        if (e.data && e.data.field && inputs[e.data.field]) setError(inputs[e.data.field], e.message);
        else setError(err, e.message);
        return null;
      }
    };
    const rebuild = debounce(build, 300);

    // ---- 入力の値を Azure から取得して補完します（v1.8.2。依頼者の依頼 2026-11-29（3）: 診断ログのサブスクリプション・
    // リソースグループの名前は、自動で取得できるはず）。値が 1 つなら入力し、複数なら候補（入力欄の一覧）にします
    const hints = {};
    const touched = new Set(); // 画面で選び直した選択の入力
    const discoverLine = h('div', { class: 'line muted kf-discover', 'aria-live': 'polite' });
    async function discover() {
      stopDiscover();
      const f = current;
      if (!f || !opt.target || !opt.target.storage_account) return;
      const names = f.inputs.filter((i) => i.kind !== 'select' && !i.container_only).map((i) => i.name);
      if (!names.length) return;
      // 入力済みの欄（前回に取得して入力した値を含む）は取得し直さないため、その欄の表示は残します
      for (const n of names) if (hints[n] && inputs[n] && !inputs[n].value.trim()) hints[n].textContent = '';
      // 選択の入力は、選び直していなければ、判定し直します
      for (const i of f.inputs) if (i.kind === 'select' && hints[i.name] && !touched.has(i.name)) hints[i.name].textContent = '';
      const vals = Object.fromEntries(Object.entries(inputs).map(([k, el]) => [k, el.value.trim()]));
      const label = (n) => (f.inputs.find((i) => i.name === n) || {}).label || n;
      clear(discoverLine);
      discoverLine.append(h('span', { class: 'spinner', 'aria-hidden': 'true' }), h('span', { class: 'kf-discover-text', text: 'Azure から入力の候補を取得しています…' }),
        linkButton('中止', () => { stopDiscover(); clear(discoverLine); }));
      const text = discoverLine.querySelector('.kf-discover-text');
      offDiscover = on('suggest.progress', (p) => {
        if (!p || p.phase !== 'discover' || (discoverTask && p.id !== discoverTask)) return;
        text.textContent = p.total ? `Azure から入力の候補を取得しています（${label(p.name)}。${p.index} / ${p.total}）…`
          : `Azure の階層から「${label(p.name)}」を判定しています…`;
      });
      try {
        // 画面で選び直した選択（リソースの種類など）は、そのまま使います。選び直していなければ、Azure にある階層から判定します
        const r = await runTask('POST', `/api/v1/known-formats/${f.id}/discover`, { target: opt.target, inputs: vals, fixed: [...touched] }, (id) => { discoverTask = id; });
        if (current !== f) return;
        offDiscover();
        discoverTask = null;
        clear(discoverLine);
        let filled = 0;
        let offered = 0;
        // コンテナー名から分かった入力（ログのカテゴリなど）
        for (const [n, v] of Object.entries(r.from_container || {})) {
          const el = inputs[n];
          if (el && !el.value.trim()) { el.value = v; filled++; }
        }
        // 選択の入力（リソースの種類など。v1.8.4）
        for (const [n, sel] of Object.entries(r.selects || {})) {
          const el = inputs[n];
          if (!el || touched.has(n)) continue;
          const def = f.inputs.find((i) => i.name === n) || {};
          const name = (id) => ((def.options || []).find((o) => o.id === id) || {}).label || id;
          if (el.value !== sel.chosen) { el.value = sel.chosen; filled++; }
          if (hints[n]) {
            hints[n].textContent = sel.matches.length > 1
              ? `Azure にある種類: ${sel.matches.map(name).join('、')}（いまは「${name(sel.chosen)}」）`
              : 'Azure の階層から判定しました';
          }
        }
        for (const [n, res] of Object.entries(r.inputs || {})) {
          const el = inputs[n];
          if (!el) continue;
          const listId = `kf-auto-${n}`;
          let dl = document.getElementById(listId);
          if (!dl) { dl = h('datalist', { id: listId }); right.append(dl); }
          clear(dl);
          for (const v of res.values) dl.append(h('option', { value: v }));
          if (!el.getAttribute('list')) el.setAttribute('list', listId);
          if (res.values.length === 1 && !el.value.trim()) {
            el.value = res.values[0];
            filled++;
            if (hints[n]) hints[n].textContent = 'Azure から取得しました';
          } else if (res.values.length > 1) {
            offered++;
            if (hints[n]) hints[n].textContent = `${res.values.length.toLocaleString('en-US')} 件の候補${res.complete ? '' : '（一部）'}。空欄のままなら、すべてが対象です`;
          }
        }
        if (filled) build();
        discoverLine.append(h('span', { text: filled || offered ? `コンテナー「${r.container}」の Blob の名前から、入力を補完しました。` : `コンテナー「${r.container || '（未指定）'}」から、入力の候補は見つかりませんでした。` }),
          linkButton('再取得', () => discover()));
      } catch (e) {
        offDiscover();
        discoverTask = null;
        clear(discoverLine);
        if (e.code !== 'CANCELLED') discoverLine.append(h('span', { text: `入力の候補を取得できませんでした（${e.message.replace(/。$/, '')}）。` }), linkButton('再取得', () => discover()));
      }
    }

    function choose(f) {
      current = f;
      drawList();
      clear(right);
      for (const k of Object.keys(inputs)) delete inputs[k];
      touched.clear();
      const rows = [];
      for (const i of f.inputs) {
        let el;
        const init = (opt.formatId === f.id && opt.inputs && opt.inputs[i.name]) || '';
        if (i.kind === 'select') {
          // 選択（リソースの種類など）を変えると、パスパターンが変わるため、入力の候補を取得し直します
          // 画面で選び直したら、Azure からの判定では変えません。前の種類で Azure から取得して入力した値は、消して取得し直します
          el = select(i.options.map((o) => [o.id, o.label]), init || i.default || '', {
            'aria-label': i.label,
            onchange: () => {
              touched.add(i.name);
              if (hints[i.name]) hints[i.name].textContent = '';
              for (const [n, hEl] of Object.entries(hints)) {
                if (hEl.textContent === 'Azure から取得しました' && inputs[n] && inputs[n].tagName !== 'SELECT') { inputs[n].value = ''; hEl.textContent = ''; }
              }
              rebuild();
              discover();
            },
          });
        } else {
          el = textInput(init, { width: 'w-mid', 'aria-label': i.label, oninput: () => { if (hints[i.name] && hints[i.name].textContent === 'Azure から取得しました') hints[i.name].textContent = ''; rebuild(); }, list: i.suggest ? `kf-${i.name}` : null });
          if (i.suggest) right.append(h('datalist', { id: `kf-${i.name}` }, i.suggest.map((x) => h('option', { value: x }))));
        }
        inputs[i.name] = el;
        let control = el;
        if (!i.container_only) {
          hints[i.name] = h('span', { class: 'muted kf-hint' });
          control = h('div', { class: 'kf-field' }, el, hints[i.name]);
        }
        rows.push(...row(i.label, control, { optional: !i.required && i.kind !== 'select' }));
      }
      clear(notes);
      for (const n of f.notes || []) notes.append(h('p', { text: n }));
      if (!f.verified) notes.append(h('p', { text: 'この形式は、公式のドキュメントで確認されていません。' }));
      right.append(h('h2', { text: f.name }), formGrid(...rows), discoverLine, preview, notes, err);
      build();
      clear(discoverLine);
      discover();
    }

    d.setFoot(h('span.push'), button('キャンセル', () => d.close(true)), button('フォームに入力', async () => {
      const b = await build();
      if (!b) return;
      result = b;
      d.close(true);
    }, { primary: true }));
    drawList();
    const first = formats.find((f) => f.id === opt.formatId) || formats[0];
    if (first) choose(first);
    void linkButton;
  });
}
