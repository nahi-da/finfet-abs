// ジョブの終了などを知らせる（v1.8.6。依頼 2026-11-29（8））: 通知音、Windows の通知（ブラウザの通知）、
// タスクバーのアイコンの点滅、タブのタイトルの印。
//
// - 通知音: 音のファイルは使わず、Web Audio で短い音を作ります。ブラウザは、画面を一度も操作していないと音を鳴らせないため、
//   最初のクリック・キーの操作で音の準備をします
// - 複数のタブで開いていても、通知音・点滅は 1 回だけにします（お知らせの番号〈seq〉を localStorage とサーバーで確かめます）
// - Windows の通知とタスクバーの点滅は、本ツールの画面がアクティブでない（ほかのウィンドウを使っている）ときだけです

import * as api from '../api.js';

let ctx = null;
function audio() {
  if (!ctx) {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return null;
    try { ctx = new AC(); } catch { return null; }
  }
  return ctx;
}
const unlock = () => { const a = audio(); if (a && a.state === 'suspended') a.resume().catch(() => {}); };
for (const ev of ['pointerdown', 'keydown']) window.addEventListener(ev, unlock, { capture: true, passive: true });

/** 短い音を鳴らします。ok は上がる 2 音、warn・error は下がる 2 音。 */
export function chime(level = 'ok') {
  const a = audio();
  if (!a) return false;
  if (a.state === 'suspended') a.resume().catch(() => {});
  const notes = level === 'ok' ? [880, 1318.5] : [659.3, 440];
  const t0 = a.currentTime + 0.02;
  notes.forEach((f, i) => {
    const o = a.createOscillator();
    const g = a.createGain();
    o.type = 'sine';
    o.frequency.value = f;
    const t = t0 + i * 0.18;
    g.gain.setValueAtTime(0.0001, t);
    g.gain.exponentialRampToValueAtTime(0.25, t + 0.02);
    g.gain.exponentialRampToValueAtTime(0.0001, t + 0.32);
    o.connect(g).connect(a.destination);
    o.start(t);
    o.stop(t + 0.35);
  });
  return true;
}

/** この番号のお知らせを、このタブが最初に扱うか（ほかのタブで扱っていれば false）。 */
function claim(key, seq) {
  if (!seq) return true;
  try {
    const last = Number(localStorage.getItem(key) || 0);
    if (seq <= last) return false;
    localStorage.setItem(key, String(seq));
  } catch { /* 保存できない環境では、このタブで扱います */ }
  return true;
}

// タブのタイトルの印（画面に戻ると消えます）
let marked = false;
let baseTitle = document.title;
export function setTitle(text) {
  baseTitle = text;
  document.title = marked ? `● ${text}` : text;
}
function mark() {
  marked = true;
  document.title = `● ${baseTitle}`;
}
window.addEventListener('focus', () => {
  if (!marked) return;
  marked = false;
  document.title = baseTitle;
});

/**
 * 届いたお知らせ（notify）を、設定に合わせて知らせます。
 * @param {{level?: string, text: string, url?: string, attention?: boolean}} d
 * @param {{seq?: number}} ev
 * @param {Record<string, any>} settings
 * @param {(url: string) => void} open お知らせのページを開く関数
 */
export function announce(d, ev, settings, open) {
  const seq = ev?.seq || 0;
  const away = !document.hasFocus();
  if (d.attention) {
    if (settings?.['ui.sound'] !== false && claim('finfet.attention.sound', seq)) chime(d.level === 'ok' ? 'ok' : 'warn');
    if (away) {
      mark();
      if (settings?.['ui.taskbar_flash'] !== false) api.post('/api/v1/ui/attention', { seq }).catch(() => {});
    }
  }
  if (away && settings?.['ui.browser_notifications'] && 'Notification' in window && Notification.permission === 'granted') {
    try {
      // tag が同じ通知は置き換わるため、複数のタブで開いていても 1 つになります
      const n = new Notification('FinFeT', { body: d.text, tag: seq ? `finfet-${seq}` : undefined });
      n.onclick = () => { window.focus(); if (d.url) open(d.url); n.close(); };
    } catch { /* 通知できない環境 */ }
  }
}
