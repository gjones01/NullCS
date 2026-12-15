import { createContext, useContext, useLayoutEffect, useRef, type ReactNode } from 'react';

export const Motion = createContext(true);
const alphabet = '0123456789ABCDEF/+:ZXV';
// Keep the real text in flow. A short, bounded animation paints only the clipped overlay.
export function Decode({ text, duration = 480, stagger = 28, glyphs = alphabet, reverse = false }: {
  text: string; duration?: number; stagger?: number; glyphs?: string; reverse?: boolean;
}) {
  const layer = useRef<HTMLSpanElement>(null);
  const motion = useContext(Motion);
  useLayoutEffect(() => {
    const host = layer.current!;
    if (!motion || document.hidden || !glyphs || duration <= 0) return;
    const slots = Array.from(host.children) as HTMLElement[];
    const delay = Math.min(stagger, duration * .74 / Math.max(1, slots.length - 1));
    const start = performance.now();
    let frame = 0, tick = -1;
    function update(now: number) {
      const elapsed = now - start;
      if (elapsed >= duration || document.hidden) { host.removeAttribute('data-playing'); return; }
      const next = Math.floor(elapsed / 48);
      if (next !== tick) {
        tick = next;
        slots.forEach((slot, i) => {
          if (!text[i]?.trim()) return;
          const order = reverse ? i : slots.length - 1 - i;
          if (elapsed >= duration - order * delay) slot.removeAttribute('data-symbol');
          else slot.dataset.symbol = glyphs[Math.floor(Math.random() * glyphs.length)];
        });
      }
      frame = requestAnimationFrame(update);
    }
    host.dataset.playing = '';
    update(start);
    return () => { cancelAnimationFrame(frame); host.removeAttribute('data-playing'); };
  }, [text, motion, glyphs, duration, stagger, reverse]);
  return <span className="decode"><span className="sr">{text}</span>
    <span aria-hidden="true" ref={layer}>{Array.from(text, (c, i) => <span key={i}>{c}</span>)}</span>
  </span>;
}

export function Emblem() {
  return <svg viewBox="0 0 28 28" fill="none" stroke="currentColor" aria-hidden="true">
    <path d="M14 2 24.4 8v12L14 26 3.6 20V8Z M14 8l5.2 3v6L14 20l-5.2-3v-6Z M14 2v6m10.4 0-5.2 3m5.2 9-5.2-3M14 26v-6M3.6 20l5.2-3M3.6 8l5.2 3" />
  </svg>;
}

const icons = {
  close: 'M5 5l14 14M19 5 5 19',
  settings: 'M3 7h4m4 0h10M3 17h10m4 0h4M7 4h4v6H7zM13 14h4v6h-4z',
  speaker: 'M3 9h4l5-4v14l-5-4H3zM16 9q3 3 0 6M19 6q6 6 0 12',
  muted: 'M3 9h4l5-4v14l-5-4H3zM16 10l5 5m0-5-5 5',
  folder: 'M2 6V4h7l2 2h10v13H2zM2 9h19',
  arrow: 'M3 12h17m-7-7 7 7-7 7',
  back: 'M21 12H4m7-7-7 7 7 7',
  out: 'M5 19 19 5M6 5h13v13',
  save: 'M12 2v13m-5-5 5 5 5-5M3 15v5h18v-5',
  lock: 'M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3M12 14v3',
  file: 'M5 2h9l5 5v15H5zM14 2v6h5M8 13h8M8 17h5',
  plus: 'M5 12h14M12 5v14',
  minus: 'M5 12h14',
  down: 'M5 9l7 7 7-7',
  info: 'M12 16v-5m0-2V7m9 5a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z',
  done: 'M3 12l6 6L21 6',
};
export function Icon({ name }: { name: keyof typeof icons }) {
  return <svg className="icon" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.6"><path d={icons[name]} /></svg>;
}

export function Panel({ title, close, children, wide = false, locked = false }: {
  title: string; close: () => void; children: ReactNode; wide?: boolean; locked?: boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    const dialog = ref.current!;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  return <dialog ref={ref} className={wide ? 'wide' : ''} aria-labelledby="panel-title"
    onCancel={e => { e.preventDefault(); if (!locked) close(); }}
    onClick={e => { if (e.target === ref.current && !locked) close(); }}>
    <div className="sheet">
      <header><h2 id="panel-title">{title}</h2>
        <button className="square" aria-label="Close" disabled={locked} onClick={close}><Icon name="close" /></button>
      </header>
      <div className="contents">{children}</div>
    </div>
  </dialog>;
}
