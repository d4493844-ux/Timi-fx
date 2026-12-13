import { useEffect, useState } from "react";
import useAnalysis from "../hooks/useAnalysis";
import { Screen, Card, Row, Stat, Badge, Select, Button, Empty, Note } from "./ui";
import { c, s, t, r } from "../lib/theme";

const SYMBOLS = ["BOOM500","BOOM1000","CRASH500","CRASH1000","JD25","JD50","JD75","JD100",
                 "R_10","R_25","R_50","R_75","R_100","stpRNG","frxXAUUSD","frxEURUSD","frxUSDJPY"];
const GRANS = [{v:60,l:"1m"},{v:300,l:"5m"},{v:900,l:"15m"},{v:3600,l:"1h"}];

// Everything below treats every field as possibly missing. The first version
// guarded the response object but not its contents, so one absent key took the
// whole page down behind the error boundary.
const txt  = (v, d = "—") => (v === undefined || v === null || v === "" ? d : String(v));
const up   = (v, d = "—") => (v === undefined || v === null || v === "" ? d : String(v).toUpperCase());
const num  = (v, p = 5) => (Number.isFinite(Number(v)) ? Number(v).toPrecision(p) : "—");
const fix  = (v, n = 2) => (Number.isFinite(Number(v)) ? Number(v).toFixed(n) : "—");
const pct  = (v) => (Number.isFinite(Number(v)) ? `${(Number(v) * 100).toFixed(0)}%` : "—");

export default function Analysis() {
  const { data, loading, error, run } = useAnalysis();
  const [symbol, setSymbol] = useState("BOOM500");
  const [gran, setGran]     = useState(60);
  const [spread, setSpread] = useState(2);

  useEffect(() => { run(symbol, { granularity: gran, spread }); /* eslint-disable-next-line */ },
            [symbol, gran]);

  const d      = data || null;
  const range  = d?.range || {};
  const rates  = d?.rates || {};
  const events = Array.isArray(d?.events) ? d.events : [];
  const gaps   = Array.isArray(d?.gaps)   ? d.gaps   : [];
  const blocks = Array.isArray(d?.blocks) ? d.blocks : [];
  const pools  = Array.isArray(d?.pools)  ? d.pools  : [];
  const last   = events.length ? events[events.length - 1] : null;

  const trendWord = d?.trend > 0 ? "Bullish" : d?.trend < 0 ? "Bearish" : "Neutral";
  const trendTone = d?.trend > 0 ? "up" : d?.trend < 0 ? "down" : undefined;
  const anyEdge   = Object.values(rates).some(v => v?.beats_random);

  return (
    <Screen
      title="Analysis"
      subtitle="Market structure, priced against what it has actually been worth"
      right={d?.killzone ? <Badge tone="accent">{up(d.killzone)} SESSION</Badge> : null}
    >
      <div style={{ display:"flex", gap:s[2], flexWrap:"wrap", marginBottom:s[4] }}>
        <Select value={symbol} onChange={e => setSymbol(e.target.value)}
                options={SYMBOLS} flex="1 1 150px" />
        <Select value={gran} onChange={e => setGran(Number(e.target.value))} options={GRANS} />
        <input type="number" step="0.1" min="0" value={spread}
          onChange={e => setSpread(Number(e.target.value))}
          onBlur={() => run(symbol, { granularity: gran, spread })}
          title="round-trip spread in bps, charged against every base rate"
          style={{ ...t.body, fontFamily:t.mono, background:c.raised, color:c.text,
                   border:`1px solid ${c.lineStrong}`, borderRadius:r.sm,
                   padding:`${s[2]}px ${s[3]}px`, width:62, outline:"none" }} />
        <Button onClick={() => run(symbol, { granularity: gran, spread })} disabled={loading}>
          {loading ? "Reading" : "Read"}
        </Button>
      </div>

      {error && (
        <Card>
          <Note tone="down">
            <strong>{error}</strong>
            <div style={{ marginTop:s[2], color:c.faint }}>
              If this says the function was not found, deploy <code>timi-analysis</code> from the
              Supabase dashboard first.
            </div>
          </Note>
        </Card>
      )}

      {d && d.read && (
        <Card title="The read">
          <Note tone={d.read.alignment?.agree ? "up" : "warn"}>
            {txt(d.read.alignment?.text)}
          </Note>
          {Array.isArray(d.read.frames) && d.read.frames.map((f) => (
            <Row key={f.granularity}
                 label={f.granularity >= 86400 ? "daily"
                        : f.granularity >= 3600 ? `${Math.round(f.granularity / 3600)}h`
                        : `${Math.round(f.granularity / 60)}m`}
                 value={`${f.trend > 0 ? "up" : f.trend < 0 ? "down" : "flat"}`
                        + (f.structure ? ` · ${txt(f.structure)} ${txt(f.structure_age)} bars ago` : "")
                        + (f.range?.zone ? ` · ${txt(f.range.zone)}` : "")}
                 tone={f.trend > 0 ? "up" : f.trend < 0 ? "down" : "muted"} />
          ))}
          <Row label="Session"
               value={`${up(d.read.session?.killzone)}`
                      + (d.read.session?.minutes_until_change
                         ? ` · ${txt(d.read.session.minutes_until_change)}m to ${txt(d.read.session.next)}`
                         : "")}
               tone={d.read.session?.killzone === "outside" ? "muted" : "accent"} />
          <Row label="This hour's range"
               value={d.read.volatility?.hour_percentile != null
                 ? `${pct(d.read.volatility.hour_percentile)} of normal for this hour`
                 : "—"}
               tone={d.read.volatility?.hour_percentile > 0.8 ? "warn" : "muted"} />
          <Row label="One bar"
               value={d.read.volatility?.bar_spreads != null
                 ? `${fix(d.read.volatility.bar_spreads, 1)} spreads`
                 : "—"}
               tone={d.read.volatility?.bar_spreads < 10 ? "down" : "muted"} />
          {d.read.invalidation && (
            <Row label="Read breaks at" value={num(d.read.invalidation.price)} tone="down" />
          )}
          {d.read.volatility?.note && <Note tone="down">{d.read.volatility.note}</Note>}
          {Array.isArray(d.read.levels) && d.read.levels.length > 0 && (
            <div style={{ marginTop: s[3] }}>
              <div style={{ ...t.small, color: c.muted, marginBottom: s[1] }}>
                LEVELS, NEAREST FIRST
              </div>
              {d.read.levels.slice(0, 8).map((lv, i) => (
                <Row key={i}
                     label={`${lv.above ? "above" : "below"} · ${txt(lv.name)}`}
                     value={`${num(lv.price)}   ${fix(lv.dist_atr, 1)} ATR`}
                     tone={lv.dist_atr < 0.5 ? "warn" : "muted"} />
              ))}
            </div>
          )}
        </Card>
      )}

      {d && d.plan && (
        <Card title={`Plan · ${txt(d.plan.setup)} ${d.plan.side > 0 ? "long" : "short"}`}
              tone={d.plan.grade === "C" ? "down" : "up"}>
          <div style={{ display:"flex", gap:s[2], marginBottom:s[3] }}>
            <Stat label="Entry"  value={num(d.plan.entry)} sub="at market" />
            <Stat label="Stop"   value={num(d.plan.stop)}  tone="down"
                  sub={`${fix(d.plan.stopATR, 1)} ATR`} />
            <Stat label="Target" value={num(d.plan.t1)}    tone="up"
                  sub={`${fix(d.plan.R, 2)} : 1`} />
          </div>
          {d.plan.t2 && <Row label="Second target" value={num(d.plan.t2)} tone="up" />}
          <Row label="Time stop" value={`${txt(d.plan.timeBars)} bars`} tone="muted" />
          <div style={{ marginTop: s[3] }}>
            <div style={{ ...t.small, color: c.muted, marginBottom: s[1] }}>
              EVIDENCE · RESEARCH ONLY, NOT A GATE ON THE PLAN
            </div>
          </div>
          <Row label="Needs to win" value={pct(d.plan.breakeven)} tone="warn" />
          <Row label="Has won"
               value={d.plan.measured?.enough
                 ? `${pct(d.plan.hit_rate)} (${txt(d.plan.measured.n)} cases)`
                 : `too few cases (${txt(d.plan.measured?.n, "0")})`}
               tone={d.plan.measured?.enough && d.plan.hit_rate > d.plan.breakeven ? "up" : "down"} />
          <Row label="Same plan, random entries"
               value={d.plan.random?.enough
                 ? `${pct(d.plan.random.win)} · ${fix(d.plan.random.avgR, 3)} R`
                 : "—"} tone="muted" />
          <Row label="Edge over random"
               value={d.plan.edge_R != null ? `${fix(d.plan.edge_R, 3)} R` : "—"}
               tone={d.plan.edge_R > 0 ? "up" : "down"} />
          <Row label="Actually makes, after cost"
               value={d.plan.absolute_R != null ? `${fix(d.plan.absolute_R, 3)} R per trade` : "—"}
               tone={d.plan.absolute_R > 0 ? "up" : "down"} />
          <Row label="Overlapping triggers skipped"
               value={d.plan.measured?.overlapped != null
                 ? `${txt(d.plan.measured.overlapped)} of ${txt(d.plan.measured.triggers)}`
                 : "—"} tone="muted" />
          <Row label="Smallest visible edge"
               value={d.plan.floor_R != null ? `${fix(d.plan.floor_R, 3)} R` : "—"}
               tone="warn" />
          <div style={{ display:"flex", alignItems:"center", gap:s[2], marginTop:s[3] }}>
            <Badge tone={d.plan.grade === "A" ? "up" : d.plan.grade === "B" ? "accent" : undefined}>
              GRADE {txt(d.plan.grade)}
            </Badge>
            <span style={{ ...t.small, color:c.muted }}>{txt(d.plan.verdict)}</span>
          </div>
          {Array.isArray(d.plan.notes) && d.plan.notes.map((n, i) => (
            <Note key={i} tone="down">{n}</Note>
          ))}
        </Card>
      )}

      {d && !d.plan && (
        <Card title="Plan">
          <Empty>
            {d.last_setup
              ? `No live setup. The last was ${txt(d.last_setup.kind)} ${d.last_setup.dir > 0 ? "long" : "short"}, ${txt(d.last_setup.age_bars)} bars ago.`
              : "No structure events in this window. Nothing to trade here right now."}
          </Empty>
          {d.bar_spreads != null && (
            <Row label="One bar's range" value={`${fix(d.bar_spreads, 1)} spreads`}
                 tone={d.bar_spreads < 10 ? "down" : "muted"} />
          )}
        </Card>
      )}

      {d && (
        <>
          <div style={{ display:"flex", gap:s[2], marginBottom:s[3] }}>
            <Stat label="Price" value={num(d.price)} sub={txt(d.symbol)} />
            <Stat label="Structure" value={trendWord} tone={trendTone}
                  sub={last ? `${txt(last.kind)} @ ${num(last.level, 4)}` : "no break yet"} />
            <Stat label="Zone" value={txt(range.zone, "—")}
                  tone={range.zone === "discount" ? "up" : range.zone === "premium" ? "down" : undefined}
                  sub={Number.isFinite(range.pos) ? `${(range.pos * 100).toFixed(0)}% of range` : null} />
          </div>

          <Card title="Dealing range">
            <Row label="High" value={num(range.high)} />
            <Row label="Low"  value={num(range.low)} />
            <Row label="Optimal entry"
                 value={Array.isArray(range.ote) ? `${num(range.ote[0])} – ${num(range.ote[1])}` : "—"}
                 tone="muted" />
            <Row label="Bars read" value={txt(d.bars)} tone="muted" />
          </Card>

          <Card title="Open fair value gaps">
            {gaps.length ? gaps.map((g, i) => (
              <Row key={i} label={g.dir > 0 ? "Bullish gap" : "Bearish gap"}
                   value={`${num(g.bottom)} – ${num(g.top)}`} tone={g.dir > 0 ? "up" : "down"} />
            )) : <Empty>None unfilled in the last 50 bars</Empty>}
          </Card>

          {blocks.length > 0 && (
            <Card title="Order blocks">
              {blocks.map((b, i) => (
                <Row key={i} label={`${b.dir > 0 ? "Bullish" : "Bearish"} · ${txt(b.kind)}`}
                     value={`${num(b.bottom)} – ${num(b.top)}`} tone={b.dir > 0 ? "up" : "down"} />
              ))}
            </Card>
          )}

          {pools.length > 0 && (
            <Card title="Liquidity">
              {pools.map((p, i) => (
                <Row key={i} label={txt(p.side, "pool")} value={num(p.level)} tone="muted" />
              ))}
            </Card>
          )}

          <Card title={`Measured · ${txt(d.horizon, "?")} bars forward · net of ${txt(d.cost_bps, "?")} bps`}
                tone={anyEdge ? "up" : undefined}>
            <div style={{ display:"grid", gridTemplateColumns:"1.4fr .5fr .8fr .6fr .8fr .6fr",
                          gap:s[2], ...t.label, color:c.faint,
                          paddingBottom:s[2], borderBottom:`1px solid ${c.line}` }}>
              <span>Setup</span>
              <span style={{textAlign:"right"}}>N</span>
              <span style={{textAlign:"right"}}>Mean</span>
              <span style={{textAlign:"right"}}>Win</span>
              <span style={{textAlign:"right"}}>Random</span>
              <span style={{textAlign:"right"}}>p</span>
            </div>

            {Object.keys(rates).length === 0 && <Empty>No setups returned</Empty>}

            {Object.entries(rates).map(([name, v]) => (
              <div key={name} style={{ display:"grid",
                   gridTemplateColumns:"1.4fr .5fr .8fr .6fr .8fr .6fr", gap:s[2],
                   padding:`${s[2]}px 0`, borderBottom:`1px solid ${c.line}`,
                   fontFamily:t.mono, ...t.num,
                   color: v?.beats_random ? c.up : c.text }}>
                <span style={{ fontFamily:t.ui, ...t.small, color:c.text }}>{name}</span>
                <span style={{textAlign:"right", color:c.faint}}>{txt(v?.n, "0")}</span>
                {v?.enough ? (
                  <>
                    <span style={{textAlign:"right",
                                  color: Number(v.mean_bps) > 0 ? c.up : c.down}}>
                      {Number(v.mean_bps) > 0 ? "+" : ""}{fix(v.mean_bps)}
                    </span>
                    <span style={{textAlign:"right"}}>{pct(v.win)}</span>
                    <span style={{textAlign:"right", color:c.faint}}>{fix(v.random_bps)}</span>
                    <span style={{textAlign:"right",
                                  color: Number(v.p) < 0.05 ? c.up : c.faint}}>{fix(v.p, 3)}</span>
                  </>
                ) : (
                  <span style={{ gridColumn:"span 4", textAlign:"right", ...t.small, color:c.faint }}>
                    too few to measure
                  </span>
                )}
              </div>
            ))}

            <Note>
              {anyEdge
                ? "A setup beat random entries here. One symbol and one horizon is not a finding — re-run on another symbol and another stretch before acting on it."
                : "None of these beat random entries after the spread. Use the read as a description of where price is, not as a reason to take the trade."}
            </Note>
            {d.note && <Note>{d.note}</Note>}
          </Card>
        </>
      )}

      {!d && !loading && !error && <Empty>Pick a symbol and press Read</Empty>}
    </Screen>
  );
}
