// 画面のログ（2026-11-30）。画面の中で起きたことを、本ツールのアプリのログ（カテゴリ ui）に送ります。
// ボタンを押しても要求が送られない場合（入力の誤り・押せない状態など）も、原因をログで追えるようにするためです。
//   - debug: 画面の操作（ボタン・リンク・タブ・チェックボックス）、ダイアログの開閉、ページの移動。ログのレベルが DEBUG のときだけ送ります
//   - info: 入力の誤りの表示
//   - warn: 画面に表示したエラー
//   - error: 画面のプログラムのエラー（JavaScript の例外）
// 入力欄の値は送りません（秘密情報を含むことがあるため）。ボタンの名前・欄の名前・表示した文だけを送ります。

import * as api from './api.js';

let debugOn = false;
let queue = [];
let timer = null;
const MAX_QUEUE = 200;

/** ログのレベル（設定の log.level か log.console_level のどちらかが DEBUG なら、操作も送ります）。 */
export function setUiLogLevel(settings) {
  debugOn = !!settings && (settings['log.level'] === 'DEBUG' || (settings['log.console'] && settings['log.console_level'] === 'DEBUG'));
}

/** DEBUG の記録を送る状態か。 */
export function uiDebugEnabled() { return debugOn; }

/**
 * 画面のログを送ります（まとめて 1 秒後に送ります。エラーはすぐに送ります）。
 * @param {'debug'|'info'|'warn'|'error'} level
 * @param {string} message
 */
export function uiLog(level, message) {
  if (level === 'debug' && !debugOn) return;
  if (queue.length >= MAX_QUEUE) return;
  queue.push({ level, message: String(message).slice(0, 500), page: location.pathname });
  if (level === 'error') flush();
  else if (!timer) timer = setTimeout(flush, 1000);
}

async function flush() {
  if (timer) { clearTimeout(timer); timer = null; }
  if (!queue.length) return;
  const entries = queue.splice(0, 50);
  try {
    await api.post('/api/v1/client-log', { entries }, { keepalive: true });
  } catch { /* 送れなくても画面の動作は続けます */ }
  if (queue.length && !timer) timer = setTimeout(flush, 1000);
}

/** 要素の呼び名（ボタンの文字・aria-label・title）。 */
export function describeEl(el) {
  const text = (el.getAttribute('aria-label') || el.textContent || el.getAttribute('title') || el.value || '').replace(/\s+/g, ' ').trim();
  return text.slice(0, 60) || el.tagName.toLowerCase();
}

/** 要素がある場所（ダイアログの名前）。 */
function where(el) {
  const dlg = el.closest('dialog');
  const t = dlg && dlg.querySelector('h2');
  return t ? `ダイアログ「${t.textContent.trim().slice(0, 40)}」` : '';
}

/** 画面の操作・エラーの記録を始めます（起動時に 1 回）。 */
export function startUiLog() {
  // 操作（押せない状態のボタンは click が届かないため、pointerdown で記録します）
  document.addEventListener('click', (e) => {
    if (!debugOn) return;
    const el = e.target.closest('button, a[href], [role=tab], [role=option], summary');
    if (el) {
      uiLog('debug', `操作: [${describeEl(el)}]${where(el) ? ` ${where(el)}` : ''}`);
      return;
    }
    const inp = e.target.closest('input[type=checkbox], input[type=radio]');
    if (inp) {
      const label = inp.closest('label');
      uiLog('debug', `操作: ${inp.type === 'radio' ? '選択' : 'チェック'}「${label ? describeEl(label) : describeEl(inp)}」→ ${inp.checked ? 'オン' : 'オフ'}${where(inp) ? ` ${where(inp)}` : ''}`);
    }
  }, true);
  document.addEventListener('pointerdown', (e) => {
    const el = e.target.closest('button:disabled');
    if (!el) return;
    const why = el.title ? `（理由: ${el.title}）` : '';
    // 押せない状態のボタンを押したことは、利用者が「反応しない」と感じる場面なので、INFO で記録します
    uiLog('info', `押せない状態のボタンが押されました: [${describeEl(el)}]${why}${where(el) ? ` ${where(el)}` : ''}`);
  }, true);
  window.addEventListener('error', (e) => {
    uiLog('error', `画面のエラー: ${e.message || 'エラー'}${e.filename ? `（${e.filename.replace(location.origin, '')}:${e.lineno}:${e.colno}）` : ''}`);
  });
  window.addEventListener('unhandledrejection', (e) => {
    const r = e.reason;
    // API のエラー（ApiError）は、サーバーで記録済みです
    if (r instanceof api.ApiError) return;
    uiLog('error', `画面のエラー（処理されなかった例外）: ${(r && (r.stack || r.message)) || String(r)}`.slice(0, 500));
  });
  window.addEventListener('pagehide', () => { flush(); });
}
