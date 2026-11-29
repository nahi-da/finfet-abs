// DOM の補助。値は必ず textContent で表示し、innerHTML に値を入れません（2.5 の S6）。

/**
 * 要素を作ります。
 * @param {string} tag タグ名（"div.cls#id" の形も可）
 * @param {Object|null} attrs 属性。on〜 はイベント、class・text・dataset・style は特別扱い
 * @param {...any} children 子（文字列は文字のノード。null・false は無視）
 * @returns {HTMLElement}
 */
export function h(tag, attrs, ...children) {
  let name = tag;
  let id = null;
  const classes = [];
  const m = tag.match(/^([a-z0-9-]+)((?:[.#][\w-]+)*)$/i);
  if (m) {
    name = m[1];
    for (const part of (m[2] || '').match(/[.#][\w-]+/g) || []) {
      if (part[0] === '.') classes.push(part.slice(1));
      else id = part.slice(1);
    }
  }
  const el = document.createElement(name);
  if (id) el.id = id;
  if (classes.length) el.className = classes.join(' ');
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === undefined || v === false) continue;
      if (k === 'class') el.className = [el.className, v].filter(Boolean).join(' ');
      else if (k === 'text') el.textContent = String(v);
      else if (k === 'dataset') Object.assign(el.dataset, v);
      // CSP によりインラインの style 属性は使えないため、CSSOM で設定します
      else if (k === 'style') Object.assign(el.style, v);
      else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2).toLowerCase(), v);
      else if (k === 'value' && 'value' in el) el.value = v;
      else if (k === 'checked' || k === 'disabled' || k === 'selected' || k === 'hidden' || k === 'indeterminate') el[k] = Boolean(v);
      else if (v === true) el.setAttribute(k, '');
      else el.setAttribute(k, String(v));
    }
  }
  append(el, children);
  return el;
}

/**
 * 子を追加します。
 * @param {HTMLElement} el
 * @param {any[]} children
 */
export function append(el, children) {
  for (const c of children.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    el.appendChild(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

/** 子をすべて取り除きます。 */
export function clear(el) {
  while (el.firstChild) el.removeChild(el.firstChild);
  return el;
}

const FOCUSABLE = 'button, input, select, textarea, a[href], [tabindex]';

/** 描き直しの前後で同じ部品を探すための印（種類・名前・同じ印の何番目か）。 */
function focusKeys(root) {
  const seen = new Map();
  return [...root.querySelectorAll(FOCUSABLE)].map((e) => {
    const name = e.getAttribute('aria-label') || e.closest('label')?.textContent || e.textContent || e.getAttribute('placeholder') || '';
    const base = `${e.tagName}|${e.type || ''}|${name.trim().slice(0, 80)}`;
    const n = seen.get(base) || 0;
    seen.set(base, n + 1);
    return [e, `${base}|${n}`];
  });
}

/**
 * 欄の中身を描き直します。フォーカスのあった部品は、描き直した後の同じ部品に戻し（入力欄の選択の範囲も）、
 * ページのスクロールの位置も保ちます（Issue #60: フォーカスのある部品を取り除くと、ブラウザーがページを
 * 上のほうへスクロールすることがあったため）。
 * @param {Element} root
 * @param {() => void} draw
 */
let redrawing = 0;

/** redrawKeeping で描き直している最中か（部品を取り除いたときの blur を、操作と区別するため）。 */
export function isRedrawing() { return redrawing > 0; }

// IME で変換している入力欄（v1.8.5。依頼 2026-11-29（7）: 変数の表示名の欄などで、変換が勝手に確定される）。
// 変換中に欄を描き直すと、欄が入れ替わって変換が確定されるため、その欄を含む部分の描き直しは、変換が終わるまで待ちます
let composing = null;
const pendingDraws = new Map();
document.addEventListener('compositionstart', (e) => { composing = e.target; }, true);
document.addEventListener('compositionend', () => {
  composing = null;
  // 変換の確定の input の出来事を処理してから描き直します
  setTimeout(() => {
    if (composing) return;
    const list = [...pendingDraws];
    pendingDraws.clear();
    for (const [root, draw] of list) if (root.isConnected) redrawKeeping(root, draw);
  }, 0);
}, true);

/** IME の変換を確定するためのキーの操作か（変換中の Enter で、値の追加や保存をしないため。v1.8.5）。 */
export function isImeKey(e) { return e.isComposing || e.keyCode === 229; }

/** IME で変換している最中か（el を指定すると、その中の欄で変換しているか）。 */
export function isComposing(el) { return !!composing && composing.isConnected && (!el || el.contains(composing)); }

export function redrawKeeping(root, draw) {
  if (isComposing(root)) { pendingDraws.set(root, draw); return; }
  pendingDraws.delete(root);
  const x = window.scrollX;
  const y = window.scrollY;
  // 枠の中でスクロールする部分（v1.8.1: 検索のページの変数の欄など）の位置も保ちます。
  // 描き直すと中身が一時的に短くなり、位置が先頭に戻るため
  const boxes = [];
  for (let p = root; p && p !== document.body && p !== document.documentElement; p = p.parentElement) {
    if (p.scrollTop || p.scrollLeft) boxes.push([p, p.scrollTop, p.scrollLeft]);
  }
  for (const e of root.querySelectorAll('[data-keep-scroll]')) boxes.push([e, e.scrollTop, e.scrollLeft]);
  const a = document.activeElement;
  let key = null;
  let sel = null;
  if (a && a !== document.body && root.contains(a)) {
    key = focusKeys(root).find(([e]) => e === a)?.[1] || null;
    try { if (typeof a.selectionStart === 'number') sel = [a.selectionStart, a.selectionEnd, a.selectionDirection]; } catch { sel = null; }
  }
  redrawing++;
  try { draw(); } finally { redrawing--; }
  if (key) {
    const el = focusKeys(root).find(([, k]) => k === key)?.[0];
    if (el) {
      el.focus({ preventScroll: true });
      if (sel) { try { el.setSelectionRange(...sel); } catch { /* 選択の範囲がない種類の入力欄 */ } }
    }
  }
  for (const [e, top, left] of boxes) {
    if (e.isConnected && (e.scrollTop !== top || e.scrollLeft !== left)) { e.scrollTop = top; e.scrollLeft = left; }
  }
  if (window.scrollX !== x || window.scrollY !== y) window.scrollTo(x, y);
}

/** 子を入れ替えます。 */
export function replace(el, ...children) {
  clear(el);
  return append(el, children);
}

/**
 * アイコン（web/icons の SVG）。
 * @param {string} name
 * @param {{size?: number}} [opt]
 */
export function icon(name, opt = {}) {
  return h('span', { class: `icon icon-${name}${opt.size === 20 ? ' i20' : ''}`, 'aria-hidden': 'true' });
}

/**
 * アイコンだけのボタン（aria-label とホバーの名前を付けます）。
 * @param {string} name アイコンの名前
 * @param {string} label 名前
 * @param {(e: Event) => void} onClick
 */
export function iconButton(name, label, onClick, attrs = {}) {
  return h('button', { type: 'button', class: 'icon-btn', 'aria-label': label, title: label, onclick: onClick, ...attrs }, icon(name));
}

/**
 * 補助の操作の小さいボタン（v1.5.0 で文字のリンクの形をやめ、v1.5.2 で目的ごとに見た目を分けました。依頼者の意見）。
 * attrs.kind: 'add'（追加。+ と破線の枠）、'remove'（削除・除外。赤）、'menu'（メニューを開く。▾）
 */
export function linkButton(text, onClick, attrs = {}) {
  const { kind, ...rest } = attrs;
  const lead = kind === 'add' ? icon('plus') : null;
  const tail = kind === 'menu' ? icon('caret') : null;
  return h('button', { type: 'button', class: kind ? `link-btn lb-${kind}` : 'link-btn', onclick: onClick, ...rest }, lead, text, tail);
}

/** 追加のボタン。 */
export const addButton = (text, onClick, attrs = {}) => linkButton(text, onClick, { ...attrs, kind: 'add' });
/** 削除・除外のボタン。 */
export const removeButton = (text, onClick, attrs = {}) => linkButton(text, onClick, { ...attrs, kind: 'remove' });
/** メニューを開くボタン。 */
export const menuButton = (text, onClick, attrs = {}) => linkButton(text, onClick, { ...attrs, kind: 'menu' });

/**
 * ほかのページへ移るボタン（見た目はボタン、要素はリンク。→ を付けます。v1.5.2）。
 * @param {string} text
 * @param {string} href
 */
export function navButton(text, href, attrs = {}) {
  const { large, ...rest } = attrs;
  return h('a', { href, class: large ? 'btn go' : 'link-btn go', ...rest }, text, icon('arrow'));
}

/** 枠線のボタン（primary: 塗りつぶし）。 */
export function button(text, onClick, opt = {}) {
  const cls = ['btn'];
  if (opt.primary) cls.push('primary');
  if (opt.danger) cls.push('danger');
  if (opt.caution) cls.push('caution'); // 中止など、取り消しにくい操作（赤い枠。v1.5.2）
  if (opt.small) cls.push('small');
  return h('button', { type: 'button', class: cls.join(' '), onclick: onClick, disabled: opt.disabled, title: opt.title }, text);
}

/** 文字列をクリップボードにコピーします。 */
export async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const ta = h('textarea', { style: { position: 'fixed', left: '-9999px' } });
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try { ok = document.execCommand('copy'); } catch { ok = false; }
    ta.remove();
    return ok;
  }
}

/** 入力が止まってから呼ぶ関数を作ります。 */
export function debounce(fn, ms) {
  let t = null;
  const f = (...args) => {
    clearTimeout(t);
    t = setTimeout(() => fn(...args), ms);
  };
  f.cancel = () => clearTimeout(t);
  return f;
}
