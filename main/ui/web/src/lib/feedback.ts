import { useCallback, useEffect, useRef, useState } from 'react';

// Start and end frequency, length in seconds, optional second harmonic.
const cues = {
  boot: [260, 520, .18, 780],
  drag: [320, 430, .08],
  accept: [510, 760, .13, 1020],
  press: [420, 210, .045],
  start: [185, 370, .17, 555],
  stage: [590, 530, .07],
  ready: [390, 585, .24, 780],
  saved: [800, 1200, .11, 600],
  error: [240, 155, .15],
} as const;
type Cue = keyof typeof cues;

export function usePreference(key: string, initial: boolean) {
  const [value, setValue] = useState(() => {
    try { return (localStorage.getItem('nullcs.' + key) ?? String(initial)) === 'true'; }
    catch { return initial; }
  });
  const change = (next: boolean) => {
    setValue(next);
    try { localStorage.setItem('nullcs.' + key, String(next)); } catch { /* Session only. */ }
  };
  return [value, change] as const;
}

export function useReducedMotion() {
  const [reduced, setReduced] = useState(() => matchMedia('(prefers-reduced-motion: reduce)').matches);
  useEffect(() => {
    const preference = matchMedia('(prefers-reduced-motion: reduce)');
    const sync = () => setReduced(preference.matches);
    preference.addEventListener('change', sync);
    return () => preference.removeEventListener('change', sync);
  }, []);
  return reduced;
}

class Mixer {
  private context = new AudioContext();
  private master = this.context.createGain();
  private noise = this.context.createBuffer(1, Math.ceil(this.context.sampleRate * .024), this.context.sampleRate);
  private active?: GainNode;
  private last = -1;
  private pending = 0;
  constructor() {
    this.master.gain.value = .12;
    this.master.connect(this.context.destination);
    const grain = this.noise.getChannelData(0);
    for (let i = 0; i < grain.length; i++) grain[i] = (Math.random() * 2 - 1) * (1 - i / grain.length);
  }
  close() { void this.context.close().catch(() => {}); }
  play(cue: Cue) {
    const ctx = this.context;
    // Never enqueue a backlog while WebView is waiting for a user gesture.
    if (ctx.state !== 'running') {
      const token = ++this.pending;
      const at = performance.now();
      void ctx.resume().then(() => {
        if (ctx.state === 'running' && token === this.pending && performance.now() - at < 200) this.play(cue);
      }).catch(() => {});
      return;
    }
    const t = ctx.currentTime;
    if ((cue === 'press' || cue === 'drag' || cue === 'stage') && t - this.last < .09) return;
    this.last = t;
    this.active?.gain.cancelScheduledValues(t);
    this.active?.gain.setTargetAtTime(0, t, .004);
    const [start, end, duration, upper] = cues[cue];
    const voice = this.active = ctx.createGain();
    voice.connect(this.master);
    voice.gain.setValueAtTime(0, t);
    voice.gain.linearRampToValueAtTime(cue === 'stage' ? .10 : .22, t + .006);
    voice.gain.exponentialRampToValueAtTime(.0001, t + duration);
    const click = ctx.createBufferSource(), filter = ctx.createBiquadFilter();
    filter.type = 'bandpass';
    filter.frequency.value = start * 5;
    click.buffer = this.noise;
    click.connect(filter).connect(voice);
    click.start(t);
    const body = ctx.createOscillator();
    body.frequency.setValueAtTime(start, t);
    body.frequency.exponentialRampToValueAtTime(end, t + duration * .48);
    body.connect(voice);
    body.onended = () => voice.disconnect();
    body.start(t);
    body.stop(t + duration);
    if (upper) {
      const overtone = ctx.createOscillator();
      overtone.frequency.value = upper;
      overtone.connect(voice);
      overtone.start(t + .026);
      overtone.stop(t + duration);
    }
  }
}

export function useFeedback() {
  const [sound, save] = usePreference('sound', true);
  const enabled = useRef(sound);
  const mixer = useRef<Mixer>();
  const play = useCallback((cue: Cue) => {
    if (!enabled.current || document.hidden || typeof AudioContext === 'undefined') return;
    try { (mixer.current ??= new Mixer()).play(cue); } catch { /* Audio is optional. */ }
  }, []);
  function toggle() {
    enabled.current = !enabled.current;
    save(enabled.current);
    if (enabled.current) play('boot');
    else { mixer.current?.close(); mixer.current = undefined; }
  }
  useEffect(() => {
    const boot = requestAnimationFrame(() => play('boot'));
    return () => { cancelAnimationFrame(boot); mixer.current?.close(); mixer.current = undefined; };
  }, [play]);
  return { sound, toggle, play };
}
