import test from 'node:test';
import assert from 'node:assert/strict';
import reference from '../src/lib/score-reference.json' with { type: 'json' };
import { bandFor, coverage, findings, matchReport, nameColumn, score } from '../src/lib/match-report.ts';

const player = {
  rank: 1, name: '非常长的名字重复非常长的名字', steamid: '76561198000000001',
  model_score: .199999, review_score: .55, confidence: null, calibrated_probability: null,
};
const match = {
  schema_version: 'nullcs.desktop.v1', filename: 'match.dem', map_name: 'de_inferno',
  job_id: 'TEST_report', parser_version: null, warnings: ['Test warning'],
  model: { sha256: reference.model_sha256, name: 'test', calibration_used: false },
  players: [player], coverage: {
    counts: { detected: 2, scored: 1 },
    participants: [
      { name: player.name, steamid: player.steamid, status: 'scored' },
      { name: '76561198000000002', steamid: '76561198000000002', status: 'excluded', reason: 'Insufficient evidence' },
    ],
  },
};

test('summary uses the matching model and unrounded raw score only', () => {
  assert.equal(bandFor(match, player), 'low');
  assert.equal(findings(match), 'No elevated signals among scored players');
  assert.equal(findings({ ...match, players: [] }), 'No players scored');
  assert.equal(findings({ ...match, model: { sha256: null } }), 'Signal bands unavailable');
  assert.equal(findings({ ...match, players: [{ ...player, model_score: .5 }] }), '1 player with elevated or strong signals');
  assert.equal(coverage({ ...match, coverage: null }), '1');
  assert.match(matchReport({ ...match, coverage: null }), /total unknown/);
});

test('simple export preserves coverage, privacy, rank, units and missing values', () => {
  const text = matchReport(match);
  assert.match(text, /1\/2 players scored/);
  assert.match(text, /01 +非常.*… +55\.0 +— +Low/);
  assert.match(text, /Unnamed player +— +— +Not scored/);
  assert.doesNotMatch(text, /7656119|Test warning|calibrated_probability/);
  assert.equal(score(0), '0.0');
  assert.equal(score(null), '—');
  assert.equal(score(NaN), '—');
  assert.equal(score(.9999), '100.0');
});

test('names preserve graphemes and cannot add rows or reverse trailing columns', () => {
  assert.equal(nameColumn('a\u0301波', 3), 'a\u0301波');
  assert.equal(nameColumn('a\u0301👩‍💻xyz', 4), 'a\u0301👩‍💻…');
  assert.equal(nameColumn('王子', 3), '王…');
  const text = matchReport({ ...match, players: [{ ...player, name: 'A\tB\r\nC\u202eD' }] });
  assert.match(text, /A B  C D/);
  assert.doesNotMatch(text, /\u202e/);
});

test('technical export retains the complete original API record at full precision', () => {
  const text = matchReport(match, true);
  assert.deepEqual(JSON.parse(text.slice(text.indexOf('{\r\n'))), match);
  assert.doesNotMatch(text, /(?<!\r)\n/);
});
