import { useContext, useEffect, useRef, useState } from 'react';
import type { DemoStatus } from '../lib/api';
import { Decode, Emblem, Icon, Motion } from './Instrument';

export function DesktopAtmosphere({ paused }: { paused: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  const motion = useContext(Motion);
  useEffect(() => {
    if (!motion || paused) return;
    const el = ref.current!;
    let frame = 0;
    function move(e: PointerEvent) {
      if (frame || document.hidden) return;
      frame = requestAnimationFrame(() => {
        frame = 0;
        el.style.transform = 'translate3d(' + (e.clientX / innerWidth - .5) * 16 +
          'px,' + (e.clientY / innerHeight - .5) * 10 + 'px,0)';
      });
    }
    window.addEventListener('pointermove', move, { passive: true });
    return () => {
      window.removeEventListener('pointermove', move);
      cancelAnimationFrame(frame);
      el.style.transform = '';
    };
  }, [motion, paused]);
  return <div className="atmosphere" aria-hidden="true">
    <div className="imprint">NULLCS</div>
    <div className="portrait" ref={ref}><div /></div>
    <div className="fiducial"><i /><i /><i /><i /></div>
  </div>;
}

export function FileName({ value }: { value: string }) {
  const base = value.split(/[\\/]/).pop() || value;
  return <span className="filename" title={value} dir="ltr">
    <bdi>{base.slice(0, -4)}</bdi><span>{base.slice(-4)}</span>
  </span>;
}

export function Intake({ path, dragging, ready, picking, limit, disabled, pick, clear, analyze, action }: {
  path: string; dragging: boolean; ready: boolean; picking: boolean; limit: number;
  disabled: boolean; pick: () => void; clear: () => void; analyze: () => void; action: string;
}) {
  return <section className={'intake' + (dragging ? ' receiving' : '')} aria-label="Select a demo">
    <DesktopAtmosphere paused={disabled} />
    <div className="target">
      <i /><i /><i /><i />
      <div className="target-label">.DEM</div>
      <div className="target-size">≤ {Number((limit / 1024 ** 3).toFixed(2))} GiB</div>
      {path && !dragging ? <div className="chosen" key={path}>
        <Icon name="file" />
        <h1><FileName value={path} /></h1>
        <span className="location" title={path}><bdi dir="ltr">{path.slice(0, Math.max(path.lastIndexOf('/'), path.lastIndexOf('\\')) + 1)}</bdi></span>
        <div className="actions">
          <button className="primary" autoFocus={ready} disabled={!ready || disabled} onClick={analyze}>
            {ready ? action : 'Waiting for engine'}<Icon name="arrow" />
          </button>
          <button className="square" title="Remove demo" aria-label="Remove demo" onClick={clear} disabled={disabled}><Icon name="close" /></button>
        </div>
      </div> : <div className="drop-content">
        <svg className="inbox" viewBox="0 0 64 62" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true">
          <path d="M20 29h-7L5 44v12h54V44l-8-15h-7M5 44h17l4 5h12l4-5h17" />
          <path d="M32 4v32M21 25l11 11 11-11" />
        </svg>
        <h1 aria-live="polite"><Decode text={dragging ? 'Release to select' : 'Drop a CS2 demo'} duration={420} /></h1>
        <button className="primary" disabled={disabled || picking} onClick={pick}>
          <Icon name="folder" />{picking ? 'Opening…' : 'Browse files'}
        </button>
      </div>}
    </div>
  </section>;
}

function ElapsedTime({ started }: { started: number }) {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const id = window.setInterval(() => {
      if (!document.hidden) setSeconds(Math.floor((performance.now() - started) / 1000));
    }, 1000);
    return () => window.clearInterval(id);
  }, [started]);
  return <time role="timer" aria-label="Elapsed time">{String(Math.floor(seconds / 60)).padStart(2, '0')}:{String(seconds % 60).padStart(2, '0')}</time>;
}

const stages = ['Queued', 'Parsing', 'Feature processing', 'Temporal inference', 'Scoring', 'Results ready'];
export function Analysis({ path, status, started }: { path: string; status: DemoStatus | null; started: number }) {
  const steps = status?.steps ?? stages;
  const active = status?.stage_index ?? -1;
  const label = status?.state === 'done' ? 'Loading report' : status?.stage || 'Preparing demo';
  return <section className="analysis reveal" aria-label="Analysis progress">
    <div className="scope" aria-hidden="true">
      <svg viewBox="0 0 240 240">
        <g stroke="currentColor" fill="none">
          <circle cx="120" cy="120" r="104" strokeDasharray="1 5.807" strokeWidth="7" />
          <circle cx="120" cy="120" r="85" />
          <path d="M120 0v24m0 192v24M0 120h24m192 0h24" />
          <circle className="sweep" cx="120" cy="120" r="85" strokeDasharray="80 187.04" strokeWidth="2" />
        </g>
      </svg>
      <Emblem />
    </div>
    <h1 aria-live="polite" tabIndex={-1} autoFocus><Decode text={label} duration={340} stagger={16} /></h1>
    <div className="timing"><FileName value={path} /><ElapsedTime started={started} /></div>
    <ol>{steps.map((step, i) => <li key={step} aria-current={i === active ? 'step' : undefined}
      className={i < active ? 'complete' : i === active ? 'active' : ''}>{step}</li>)}</ol>
  </section>;
}
