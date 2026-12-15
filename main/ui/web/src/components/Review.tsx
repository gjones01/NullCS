import { useLayoutEffect, useRef, useState } from 'react';
import { bandLabels, type ReportPlayer } from '../lib/report-context';
import { bandFor, coverage, displayName, findings, limitation, rank, score, unscored, type Participant, type Result } from '../lib/match-report';
import { Decode, Icon, Panel } from './Instrument';
import { FileName } from './DesktopAtmosphere';
import { ReportCharts } from './ReportCharts';

type RowProps = { player?: ReportPlayer; person?: Participant; result: Result; open: boolean; toggle: () => void };

function Measure({ value, label }: { value?: number | null; label: string }) {
  return <span className="measure" role="cell" aria-label={label + ' ' + (score(value) === '—' ? 'unavailable' : score(value) + ' out of 100')}>
    <span>{score(value)}</span>
    <span className="gauge" aria-hidden="true">
      {value != null && Number.isFinite(value) && <span style={{ width: value * 100 + '%' }} />}
    </span>
  </span>;
}

function PlayerRow({ player, person, result, open, toggle }: RowProps) {
  const line = useRef<HTMLDivElement>(null);
  const account = player ?? person!;
  const band = player ? bandFor(result, player) : 'unavailable';
  const name = displayName(account);
  useLayoutEffect(() => {
    if (open) line.current?.scrollIntoView({ block: 'nearest' });
  }, [open]);
  return <div className={'record' + (open ? ' expanded' : '')} role="rowgroup" ref={line}>
    <div className="player-line" role="row" onClick={toggle}>
      <span role="cell" className="rank">{player ? rank(player.rank) : '—'}</span>
      <span role="cell" className="player-name">
        <button title={name} aria-expanded={open} onClick={e => { e.stopPropagation(); toggle(); }}>
          <bdi>{name}</bdi><Icon name={open ? 'minus' : 'plus'} />
        </button>
      </span>
      <Measure value={player?.review_score} label="Review" />
      <Measure value={player?.confidence} label="Evidence confidence" />
      <span role="cell" className={'signal band-' + band}>
        <i aria-hidden="true" />{player ? bandLabels[band] : 'Not scored'}
      </span>
    </div>
    {open && <div className="detail-row" role="row"><div role="cell" aria-colspan={5}>
      <strong><bdi>{name}</bdi></strong>
      <dl>
        <div><dt>SteamID</dt><dd>{account.steamid}</dd></div>
        {player ? <>
          <div><dt>Model score</dt><dd>{score(player.model_score)} / 100</dd></div>
          <div><dt>Calibrated estimate</dt><dd>{player.calibrated_probability == null ? 'Unavailable' : score(player.calibrated_probability) + '%'}</dd></div>
        </> : <div className="reason"><dt>Not scored</dt><dd>{person?.reason || 'No score recorded'}</dd></div>}
        {person?.valid_rt_kills != null && <div><dt>Timed kills</dt><dd>{person.valid_rt_kills}</dd></div>}
        {person?.encounter_rows != null && <div><dt>Encounter rows</dt><dd>{person.encounter_rows}</dd></div>}
      </dl>
    </div></div>}
  </div>;
}

function ScoreGuide({ result, methodology }: { result: Result; methodology: () => void }) {
  return <>
    <dl className="guide">
      <div><dt>Review / 100</dt><dd>Sets the review order. Includes evidence adjustments and calibration when available.</dd></div>
      <div><dt>Evidence / 100</dt><dd>Confidence based on usable evidence. A dash indicates a missing value.</dd></div>
      <div><dt>Signal</dt><dd>Uses the raw model score for the matching reference model. <span className="band-low">Low</span> below 20, <span className="band-elevated">elevated</span> from 20 to below 50, <span className="band-strong">strong</span> from 50 out of 100. Bands use unrounded values.</dd></div>
      <div><dt>Not scored</dt><dd>Excluded from ranking. Open the row for the recorded reason.</dd></div>
    </dl>
    <h3>Match notes</h3>
    {result.coverage?.note && <p>{result.coverage.note}</p>}
    {result.warnings.map((warning, i) => <p key={i}>{warning}</p>)}
    <details><summary>Analysis record</summary>
      <dl className="guide technical">
        <div><dt>Model</dt><dd>{result.model.name}</dd></div>
        <div><dt>SHA-256</dt><dd>{result.model.sha256 || 'Unavailable'}</dd></div>
        <div><dt>Calibration</dt><dd>{result.model.calibration_used ? 'Used' : 'Unavailable'}</dd></div>
        <div><dt>Parser</dt><dd>{result.parser_version || 'Unavailable'}</dd></div>
        <div><dt>Analysis ID</dt><dd>{result.job_id}</dd></div>
      </dl>
    </details>
    <button onClick={methodology}>Methodology on nullcs.app <Icon name="out" /></button>
  </>;
}

export function Review({ result, reset, save, saving, methodology }: {
  result: Result; reset: () => void; save: (detailed: boolean) => Promise<boolean>;
  saving: boolean; methodology: () => void;
}) {
  const [selected, setSelected] = useState('');
  const [panel, setPanel] = useState<'guide' | 'compare' | 'export' | null>(null);
  const [failed, setFailed] = useState(false);
  const [saved, setSaved] = useState(false);
  const participants = new Map(result.coverage?.participants.map(p => [p.steamid, p]));
  const rows = [...result.players.map(player => ({ player, person: participants.get(player.steamid) })),
    ...unscored(result).map(person => ({ player: undefined, person }))];
  function toggle(id: string) { setSelected(prev => prev === id ? '' : id); }
  async function exportFile(detailed: boolean) {
    setFailed(false);
    setSaved(false);
    try {
      if (await save(detailed)) { setSaved(true); setPanel(null); }
    } catch { setFailed(true); }
  }
  return <section className="review reveal" aria-label="Match results">
    <header>
      <div className="match">
        <h1 tabIndex={-1} autoFocus><Decode text={result.map_name} duration={380} /></h1>
        <FileName value={result.filename} />
      </div>
      <div className="actions">
        <button disabled={saving} onClick={reset}><Icon name="back" />New demo</button>
        <button className="primary" disabled={saving} onClick={() => { setFailed(false); setPanel('export'); }}><Icon name="save" />Export report</button>
      </div>
    </header>
    <div className="synopsis">
      <strong aria-live="polite">{findings(result)}</strong>
      <span>{coverage(result)} players scored{!result.coverage && ' · Total unknown'}</span>
      <button className="quiet" onClick={() => setPanel('guide')}><Icon name="info" />Score guide</button>
    </div>
    <div className="roster" role="table" aria-label="Review order">
      <div role="row" className="columns">
        <span role="columnheader">Rank</span><span role="columnheader">Player</span>
        <span role="columnheader">Review <small>/ 100</small></span>
        <span role="columnheader" title="Evidence confidence">Evidence <small>/ 100</small></span>
        <span role="columnheader">Signal</span>
      </div>
      <div role="presentation" className="scroll">
        {rows.map(({ player, person }, i) => {
          const id = String(i);
          return <PlayerRow key={id} result={result} open={selected === id} toggle={() => toggle(id)} player={player} person={person} />;
        })}
      </div>
    </div>
    <div className="review-footer">
      <span>{limitation}</span>
      {saved && <span className="saved" role="status"><Icon name="done" />Report saved</span>}
      {result.players.length > 0 && <button className="quiet" onClick={() => setPanel('compare')}>Compare scores<Icon name="plus" /></button>}
    </div>
    {panel === 'guide' && <Panel title="Score guide" close={() => setPanel(null)}><ScoreGuide result={result} methodology={methodology} /></Panel>}
    {panel === 'compare' && <Panel title="Score comparison" wide close={() => setPanel(null)}>
      <ReportCharts players={result.players} modelHash={result.model.sha256} />
    </Panel>}
    {panel === 'export' && <Panel title="Export report" close={() => setPanel(null)} locked={saving}>
      <button className="format" disabled={saving} onClick={() => void exportFile(false)}>
        <Icon name="file" /><span>Simple report <small>Ranked summary without SteamIDs</small></span><Icon name="save" />
      </button>
      <button className="format" disabled={saving} onClick={() => void exportFile(true)}>
        <Icon name="file" /><span>Detailed report <small>Full scores, SteamIDs and model record</small></span><Icon name="save" />
      </button>
      <p>Plain text · UTF-8 · .txt</p>
      {failed && <p role="alert">Couldn’t save the report. Try a different location.</p>}
    </Panel>}
  </section>;
}
