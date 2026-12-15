import reference from './score-reference.json' with { type: 'json' };
import { signalBand, type ReportPlayer } from './report-context.ts';

export type Participant = {
  steamid: string;
  name: string;
  status: string;
  reason: string | null;
  valid_rt_kills?: number;
  encounter_rows?: number;
};
export type Result = {
  schema_version: string;
  job_id: string;
  filename: string;
  map_name: string;
  players: ReportPlayer[];
  coverage?: {
    participants: Participant[];
    counts: { detected: number; scored: number };
    note?: string;
  } | null;
  warnings: string[];
  model: { name: string; sha256: string | null; calibration_used: boolean };
  parser_version: string | null;
};

export const score = (n?: number | null) => n == null || !Number.isFinite(n) ? '—' : (100 * n).toFixed(1);
export const rank = (n: number) => String(n).padStart(2, '0');
export const bandFor = (r: Result, p: ReportPlayer) => signalBand(p.model_score, r.model.sha256 === reference.model_sha256);
export const unscored = (r: Result) => r.coverage?.participants.filter(p => p.status !== 'scored') ?? [];
export const coverage = (r: Result) => r.coverage ? r.coverage.counts.scored + '/' + r.coverage.counts.detected : String(r.players.length);
export const limitation = 'Scores guide human review. They cannot establish cheating.';

export function findings(r: Result) {
  if (!r.players.length) return 'No players scored';
  const bands = r.players.map(p => bandFor(r, p));
  const count = bands.filter(b => b === 'strong' || b === 'elevated').length;
  if (count) return count + (count === 1 ? ' player' : ' players') + ' with elevated or strong signals';
  return bands.includes('unavailable') ? 'Signal bands unavailable' :
    r.coverage && r.coverage.counts.detected > r.players.length ? 'No elevated signals among scored players' : 'No elevated signals';
}

// Prevent demo metadata from breaking the row structure or reversing other fields.
export const clean = (value: string) => value.replace(/[\u0000-\u001f\u007f-\u009f\u2028-\u202e\u2066-\u2069]/g, ' ').trim();
export function displayName(p: Pick<Participant, 'name' | 'steamid'>) {
  const name = clean(p.name || '').replace(/7656119\d{10}/g, '').trim();
  return !name || name === p.steamid ? 'Unnamed player' : name;
}

// Monospace cell widths are approximate for emoji and depend on the reader's font.
const segmenter = typeof Intl.Segmenter === 'function' ? new Intl.Segmenter(undefined, { granularity: 'grapheme' }) : null;
const wide = /^[\u1100-\u115f\u2329\u232a\u2e80-\ua4cf\uac00-\ud7a3\uf900-\ufaff\ufe10-\ufe6f\uff01-\uff60\uffe0-\uffe6\u{20000}-\u{3fffd}]|\p{Emoji_Presentation}|\ufe0f/u;
export function nameColumn(name: string, width = 24) {
  const letters = segmenter ? Array.from(segmenter.segment(name), s => s.segment) : Array.from(name);
  const sizes = letters.map(g => wide.test(g) ? 2 : /^\p{Mark}/u.test(g) ? 0 : 1);
  let cells = sizes.reduce<number>((a, b) => a + b, 0);
  if (cells <= width) return name + ' '.repeat(width - cells);
  while (cells >= width) {
    cells -= sizes.pop()!;
    letters.pop();
  }
  return letters.join('') + '…' + ' '.repeat(width - cells - 1);
}

export function matchReport(r: Result, detailed = false) {
  const lines = [
    'NULLCS / MATCH REPORT',
    clean(r.map_name) + '   /   ' + coverage(r) + ' players scored' + (r.coverage ? '' : ' (total unknown)'),
    '', 'RANK  PLAYER                  REVIEW  EVIDENCE  SIGNAL',
  ];
  for (const p of r.players) {
    const band = bandFor(r, p);
    lines.push(rank(p.rank) + '    ' + nameColumn(displayName(p)) +
      score(p.review_score).padStart(6) + score(p.confidence).padStart(10) + '  ' +
      ({ strong: 'Strong', low: 'Low', elevated: 'Elevated', unavailable: 'Unavailable' })[band]);
  }
  for (const p of unscored(r)) {
    lines.push('—     ' + nameColumn(displayName(p)) + '     —         —  Not scored');
  }
  lines.push('', findings(r) + '.', 'Review and evidence are out of 100. Signal uses the raw model score.',
    limitation, '', 'nullcs.app' + (r.model.sha256 ? '   /   Model ' + r.model.sha256.slice(0, 12) : ''));
  if (detailed) {
    // The original response preserves full precision and any extra provenance or coverage fields.
    lines.push('', 'TECHNICAL RECORD', 'Scores and confidence use a 0–1 scale in this record.',
      'Rank follows review score. Calibration applies only when available.', '', JSON.stringify(r, null, 2));
  }
  return lines.join('\n').replace(/\r?\n/g, '\r\n') + '\r\n';
}
