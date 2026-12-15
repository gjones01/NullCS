import { useCallback, useEffect, useRef, useState } from 'react';
import { invoke } from '@tauri-apps/api/core';
import { getVersion } from '@tauri-apps/api/app';
import { getCurrentWebview } from '@tauri-apps/api/webview';
import { isDesktopShell, startDesktopService, pickDesktopDemoFile, openExternalUrl } from './desktopBridge';
import { setApiAccessToken, setApiBaseUrl, getApiAccessToken, getApiBaseUrl } from './runtimeConfig';
import { getHealth, getStatus, queueLocalDemoPath, type DemoStatus } from './lib/api';
import { matchReport, type Result } from './lib/match-report';
import { useFeedback, usePreference, useReducedMotion } from './lib/feedback';
import { Decode, Emblem, Icon, Motion, Panel } from './components/Instrument';
import { Intake, Analysis } from './components/DesktopAtmosphere';
import { Review } from './components/Review';
import sansLicense from './assets/ibm-plex-sans-LICENSE.txt?raw';
import spaceLicense from './assets/space-grotesk-LICENSE.txt?raw';
import './desktop.css';

type Update = { configured: boolean; version: string | null; notes: string | null };
const message = (error: unknown) => error instanceof Error ? error.message : String(error);
const about = 'https://www.nullcs.app/about';

export default function DesktopApp() {
  const [engine, setEngine] = useState<'Starting engine' | 'Engine ready' | 'Engine unavailable' | 'Desktop preview'>('Starting engine');
  const ready = engine === 'Engine ready';
  const [version, setVersion] = useState('');
  const [limit, setLimit] = useState(1024 ** 3);
  const [picking, setPicking] = useState(false);
  const [saving, setSaving] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [path, setPath] = useState('');
  const [job, setJob] = useState('');
  const [status, setStatus] = useState<DemoStatus | null>(null);
  const [result, setResult] = useState<Result | null>(null);
  const [settings, setSettings] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [update, setUpdate] = useState<Update | null>(null);
  const [updateMessage, setUpdateMessage] = useState('');
  const [updating, setUpdating] = useState(false);
  const [checking, setChecking] = useState(false);
  const [animate, setAnimate] = usePreference('motion', true);
  const reduced = useReducedMotion();
  const motion = animate && !reduced;
  const { sound, play, toggle } = useFeedback();
  const starting = useRef<Promise<void> | null>(null);
  const busyRef = useRef(false);
  const startTime = useRef(0);
  const lastStage = useRef(-1);
  const active = useRef({ picking, saving, updating });
  active.current = { picking, saving, updating };
  const blocked = picking || saving || updating;

  const fail = useCallback((reason: string) => {
    setError(reason);
    play('error');
  }, [play]);

  function boot() {
    if (starting.current) return starting.current;
    starting.current = (async () => {
      setError('');
      setEngine('Starting engine');
      if (!isDesktopShell()) { setEngine('Desktop preview'); return; }
      const service = await startDesktopService();
      if (!service?.healthy) throw new Error(service?.error || 'Couldn’t start the local engine. Retry or reinstall the client.');
      setApiBaseUrl(service.api_base_url);
      setApiAccessToken(service.api_key);
      const health = await getHealth();
      setLimit(health.max_upload_bytes || 1024 ** 3);
      setEngine('Engine ready');
    })().catch(e => {
      setEngine('Engine unavailable');
      fail(message(e));
    }).finally(() => { starting.current = null; });
    return starting.current;
  }

  async function checkUpdate() {
    if (!isDesktopShell() || active.current.updating) return;
    setChecking(true);
    setUpdateMessage('Checking for updates…');
    try {
      const next = await invoke<Update>('desktop_check_update');
      setUpdate(next);
      setUpdateMessage(!next.configured ? 'Automatic updates are off in this build. Installers are available on GitHub.' :
        next.version ? 'Version ' + next.version + ' is available.' : 'You have the latest release.');
    } catch { setUpdateMessage('Update check unavailable. Try again when online.'); }
    finally { setChecking(false); }
  }
  async function install() {
    if (busyRef.current || blocked || checking) return;
    setUpdating(true);
    setUpdateMessage('Verifying download. NullCS will close to install.');
    try { await invoke('desktop_install_update'); }
    catch {
      setUpdateMessage('Update failed. Check again to retry.');
      setUpdating(false);
      void boot();
    }
  }

  useEffect(() => {
    void boot();
    if (isDesktopShell()) void getVersion().then(setVersion).catch(() => {});
    void checkUpdate();
    const timer = window.setInterval(() => {
      if (!document.hidden && !busyRef.current) void checkUpdate();
    }, 6 * 60 * 60 * 1000);
    return () => window.clearInterval(timer);
  }, []);

  const reset = useCallback((file = '') => {
    setPath(file);
    setResult(null);
    setError('');
    setStatus(null);
    setJob('');
    setDragging(false);
  }, []);
  const choose = useCallback((value: string) => {
    if (busyRef.current) return;
    if (!value.toLowerCase().endsWith('.dem')) { fail('Choose a Counter-Strike 2 .dem file.'); return; }
    reset(value);
    play('accept');
  }, [fail, reset, play]);

  useEffect(() => {
    if (!isDesktopShell()) return;
    let disposed = false, hovering = false;
    let unlisten: (() => void) | undefined;
    function end() { hovering = false; setDragging(false); }
    window.addEventListener('blur', end);
    void getCurrentWebview().onDragDropEvent(({ payload }) => {
      if (disposed) return;
      if (busyRef.current || active.current.updating || active.current.saving ||
        active.current.picking || document.querySelector('dialog[open]')) {
        if (hovering) end();
        return;
      }
      if (payload.type === 'leave') end();
      else if (payload.type === 'drop') {
        end();
        if (payload.paths.length !== 1) { fail('Drop one demo at a time.'); return; }
        choose(payload.paths[0]);
      } else if (!hovering) {
        play('drag');
        hovering = true;
        setDragging(true);
      }
    }).then(stop => { if (disposed) stop(); else unlisten = stop; })
      .catch(() => { if (!disposed) fail('Drag and drop unavailable. Use Browse files.'); });
    return () => { disposed = true; unlisten?.(); window.removeEventListener('blur', end); };
  }, [choose, fail, play]);

  async function pickDemo() {
    if (blocked || busyRef.current) return;
    setPicking(true);
    try {
      const selected = await pickDesktopDemoFile();
      if (selected) choose(selected);
    } catch (e) { fail(message(e)); }
    finally { setPicking(false); }
  }

  function working(value: boolean) { busyRef.current = value; setBusy(value); }

  async function analyze() {
    if (!ready || busyRef.current || blocked || !path) return;
    play('start');
    startTime.current = performance.now();
    lastStage.current = -1;
    reset(path);
    working(true);
    try { const queued = await queueLocalDemoPath(path); setJob(queued.demo_id); }
    catch (e) { fail(message(e)); working(false); }
  }

  useEffect(() => {
    if (!job || !busy) return;
    let disposed = false, failures = 0, timer: number;
    let completed = status?.demo_id === job && status.state === 'done';
    async function poll() {
      try {
        if (!completed) {
          const next = await getStatus(job);
          if (disposed) return;
          failures = 0;
          setStatus(prev => prev?.state === next.state && prev.stage === next.stage &&
            prev.stage_index === next.stage_index ? prev : next);
          if (next.state === 'error') {
            fail(next.error || 'Analysis stopped. Check the demo or try a different file.');
            working(false);
            return;
          }
          completed = next.state === 'done';
          const index = next.stage_index ?? -1;
          if (index > lastStage.current) {
            if (!completed && lastStage.current > 0) play('stage');
            lastStage.current = index;
          }
        }
        if (completed) {
          const response = await fetch(getApiBaseUrl() + '/desktop/demo/' + encodeURIComponent(job) + '/result', {
            headers: { 'X-NULLCS-KEY': getApiAccessToken() }, signal: AbortSignal.timeout(30000),
          });
          if (!response.ok) throw new Error('Couldn’t load the saved report.');
          const data = await response.json() as Result;
          if (disposed) return;
          setResult(data);
          working(false);
          play('ready');
          return;
        }
      } catch (e) {
        if (disposed) return;
        // Retry reads only. A status or report failure must never resubmit the demo.
        if (++failures >= 3) {
          fail(completed ? 'Analysis finished, but the report could not be loaded.' : message(e));
          working(false);
          if (!completed && message(e).includes('unavailable')) setEngine('Engine unavailable');
          return;
        }
      }
      timer = window.setTimeout(poll, document.hidden ? 3000 : failures ? 1500 : 700);
    }
    void poll();
    return () => { disposed = true; clearTimeout(timer); };
  }, [job, busy, fail, play]);

  async function save(detailed: boolean) {
    if (!result || blocked) return false;
    setSaving(true);
    try {
      const saved = await invoke<boolean>('desktop_save_report', { report: matchReport(result, detailed) });
      if (saved) play('saved');
      return saved;
    } finally { setSaving(false); }
  }
  async function methodology() {
    if (!await openExternalUrl(about)) fail('Open ' + about + ' in a browser for methodology.');
  }
  // A disconnected read leaves the existing job intact, even after dismissing the error.
  const retryRead = Boolean(job) && status?.state !== 'error' && !result && !busy;
  function resume() {
    if (busyRef.current || blocked || !ready) return;
    setError('');
    working(true);
  }
  return <Motion.Provider value={motion}>
    <div className="desktop" data-motion={motion} onClickCapture={e => {
      if ((e.target as Element).closest('button:not(:disabled):not([data-sound])')) play('press');
    }}>
      <header className="bar">
        <div className="brand"><Emblem /><Decode text="NULLCS" duration={680} stagger={78} /></div>
        <div className="controls">
          {update?.version && <button className="quiet" onClick={() => setSettings(true)}>Update available</button>}
          <button className="square" data-sound aria-label="Sound" title={sound ? 'Mute sound' : 'Enable sound'} aria-pressed={sound} onClick={toggle}>
            <Icon name={sound ? 'speaker' : 'muted'} />
          </button>
          <button className="square" aria-label="Settings" title="Settings" onClick={() => setSettings(true)}><Icon name="settings" /></button>
        </div>
      </header>
      <main>
        {result ? <Review result={result} reset={() => reset()} save={save} saving={saving} methodology={methodology} /> :
          busy ? <Analysis path={path} status={status} started={startTime.current} /> :
          <Intake path={path} ready={ready} picking={picking} limit={limit} dragging={dragging} disabled={blocked || !isDesktopShell()}
            action={retryRead ? (status?.state === 'done' ? 'Reload report' : 'Retry status') : 'Analyze demo'}
            analyze={retryRead ? resume : analyze} pick={pickDemo} clear={() => reset()} />}
        {result && dragging && <div className="drop-over">Drop to select another demo</div>}
        {error && <div role="alert" className="failure" key={error}>
          <Icon name="info" /><span>{error}</span>
          <button className="square" aria-label="Dismiss" onClick={() => setError('')}><Icon name="close" /></button>
        </div>}
      </main>
      <footer className="status">
        <span role="status" className={ready ? 'ready' : ''}><i />{engine}</span>
        {engine === 'Engine unavailable' && <button onClick={boot}>Retry engine</button>}
        <span><Icon name="lock" />Local processing</span>
        {version && <span>v{version}</span>}
      </footer>
      {settings && <Panel title="Settings" close={() => setSettings(false)} locked={updating}>
        <div className="pref">Interface sound<button role="switch" data-sound aria-label="Interface sound" aria-checked={sound} onClick={toggle}>{sound ? 'On' : 'Off'}</button></div>
        <div className="pref">Motion<button role="switch" aria-label="Motion" disabled={reduced} aria-checked={motion} onClick={() => setAnimate(!animate)}>
          {reduced ? 'Reduced by system' : motion ? 'On' : 'Off'}</button></div>
        <h3>NullCS {version}</h3>
        <p>{updateMessage}</p>
        {update?.version && <p>{update.notes}</p>}
        <div className="actions">
          <button disabled={checking || updating || !isDesktopShell()} onClick={checkUpdate}>Check for updates</button>
          {update?.version && <button className="primary" disabled={busy || updating || checking} onClick={install}>
            {updating ? 'Updating…' : busy ? 'Analysis in progress' : 'Update and restart'}</button>}
        </div>
        <details><summary>Font licenses</summary><pre>{spaceLicense + '\n' + sansLicense}</pre></details>
      </Panel>}
    </div>
  </Motion.Provider>;
}
