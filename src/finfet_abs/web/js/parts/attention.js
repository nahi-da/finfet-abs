// ジョブの終了などを知らせる（v1.8.6。依頼 2026-11-29（8））: 通知音、Windows の通知（ブラウザの通知）、
// タスクバーのアイコンの点滅、タブのタイトルの印。
//
// - 通知音: 音のファイルは使わず、Web Audio で短い音を作ります（v1.8.7 から 6 種類から選べます）。ブラウザは、画面を一度も操作していないと音を鳴らせないため、
//   最初のクリック・キーの操作で音の準備をします
// - 複数のタブで開いていても、通知音・点滅は 1 回だけにします（お知らせの番号〈seq〉を localStorage とサーバーで確かめます）
// - タスクバーの点滅は、本ツールの画面がアクティブでない（ほかのウィンドウを使っている）ときだけです。
//   Windows の通知と通知音は、設定で「常に」か「アクティブでない場合のみ」を選べます（v1.8.7）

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

// 通知音の種類（v1.8.7。依頼 2026-11-29（9））。音のファイルは同梱せず、すべて Web Audio で作ります。
// 各音は [周波数, 開始の時刻（秒）] の並びと、音色（波形・倍音・長さ）で決めます。ok は完了の音、warn はエラーなどの音です。
// 倍音は [周波数の倍率, 大きさの倍率, 長さの倍率]
const SOUNDS = {
  chime: { label: 'チャイム', type: 'sine', dur: 0.32, gain: 0.25,
    ok: [[880, 0], [1318.5, 0.18]], warn: [[659.3, 0], [440, 0.18]] },
  bell: { label: 'ベル', type: 'sine', dur: 1.4, gain: 0.2, attack: 0.005, partials: [[1, 1, 1], [2.76, 0.35, 0.5], [5.4, 0.15, 0.3]],
    ok: [[1046.5, 0], [1568, 0.25]], warn: [[784, 0], [523.3, 0.3]] },
  marimba: { label: '木琴', type: 'sine', dur: 0.4, gain: 0.28, attack: 0.004, partials: [[1, 1, 1], [4, 0.25, 0.25]],
    ok: [[523.3, 0], [659.3, 0.1], [784, 0.2], [1046.5, 0.3]], warn: [[784, 0], [622.3, 0.14], [523.3, 0.28]] },
  harp: { label: 'ハープ', type: 'triangle', dur: 0.9, gain: 0.24, attack: 0.005, partials: [[1, 1, 1], [2, 0.3, 0.6]],
    ok: [[392, 0], [493.9, 0.07], [587.3, 0.14], [784, 0.21]], warn: [[587.3, 0], [466.2, 0.08], [392, 0.16], [293.7, 0.24]] },
  pop: { label: 'ポップ', type: 'sine', dur: 0.1, gain: 0.3, attack: 0.005,
    ok: [[600, 0, 1.8], [900, 0.12, 1.8]], warn: [[500, 0, 0.6], [500, 0.17, 0.6]] },
  digital: { label: '電子音', type: 'square', dur: 0.09, gain: 0.07, attack: 0.003, lowpass: 2600,
    ok: [[1760, 0], [1760, 0.13]], warn: [[880, 0], [880, 0.15], [880, 0.3]] },
};

/** 設定のページの選択肢（[値, 名前]）。 */
export const SOUND_TYPES = Object.entries(SOUNDS).map(([k, v]) => [k, v.label]);

/**
 * 通知音を鳴らします。
 * @param {'ok'|'warn'} level ok は完了の音、それ以外はエラーなどの音
 * @param {string} [type] 音の種類（SOUND_TYPES の値）。不明な値はチャイム
 */
export function chime(level = 'ok', type = 'chime') {
  const a = audio();
  if (!a) return false;
  if (a.state === 'suspended') a.resume().catch(() => {});
  const s = SOUNDS[type] || SOUNDS.chime;
  let out = a.destination;
  if (s.lowpass) {
    const f = a.createBiquadFilter();
    f.type = 'lowpass';
    f.frequency.value = s.lowpass;
    f.connect(a.destination);
    out = f;
  }
  const t0 = a.currentTime + 0.02;
  const attack = s.attack ?? 0.02;
  for (const [freq, at, sweep] of (level === 'ok' ? s.ok : s.warn)) {
    for (const [ratio, mul, durMul] of (s.partials || [[1, 1, 1]])) {
      const o = a.createOscillator();
      const g = a.createGain();
      const t = t0 + at;
      const dur = s.dur * durMul;
      o.type = s.type;
      o.frequency.setValueAtTime(freq * ratio, t);
      if (sweep) o.frequency.exponentialRampToValueAtTime(freq * ratio * sweep, t + dur);
      g.gain.setValueAtTime(0.0001, t);
      g.gain.exponentialRampToValueAtTime(Math.max(0.0002, s.gain * mul), t + attack);
      g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
      o.connect(g).connect(out);
      o.start(t);
      o.stop(t + dur + 0.05);
    }
  }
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
  // 通知音・Windows の通知は、設定で「常に」か「アクティブでない場合のみ」を選べます（v1.8.7）
  const soundNow = settings?.['ui.sound_when'] === 'away' ? away : true;
  const notifyNow = settings?.['ui.browser_notifications_when'] === 'always' ? true : away;
  if (d.attention) {
    if (settings?.['ui.sound'] !== false && soundNow && claim('finfet.attention.sound', seq)) chime(d.level === 'ok' ? 'ok' : 'warn', settings?.['ui.sound_type']);
    if (away) {
      mark();
      if (settings?.['ui.taskbar_flash'] !== false) api.post('/api/v1/ui/attention', { seq }).catch(() => {});
    }
  }
  if (notifyNow && settings?.['ui.browser_notifications'] && 'Notification' in window && Notification.permission === 'granted') {
    try {
      // tag が同じ通知は置き換わるため、複数のタブで開いていても 1 つになります
      const n = new Notification('FinFeT', { body: d.text, tag: seq ? `finfet-${seq}` : undefined });
      n.onclick = () => { window.focus(); if (d.url) open(d.url); n.close(); };
    } catch { /* 通知できない環境 */ }
  }
}
