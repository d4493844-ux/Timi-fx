import { useEffect, useState } from "react";
import useAnalysis from "../hooks/useAnalysis";

const SYMBOLS = ["BOOM500","BOOM1000","CRASH500","CRASH1000","JD25","JD50","JD75","JD100",
                 "R_10","R_25","R_50","R_75","R_100","stpRNG","frxXAUUSD","frxEURUSD","frxUSDJPY"];
const GRANS = [ {v:60,l:"1m"}, {v:300,l:"5m"}, {v:900,l:"15m"}, {v:3600,l:"1h"} ];

const C = { bg:"#020810", card:"rgba(6,18,32,0.9)", line:"#0a2540",
            cyan:"#00d4ff", dim:"#3a6080", text:"#cfe6f5", good:"#22c55e", bad:"#ef4444", warn:"#f59e0b" };
const mono = { fontFamily:"'Share Tech Mono',monospace" };

function Row({ k, v, color }) {
  return (
    <div style={{ display:"flex", justifyContent:"space-between", gap:12, padding:"5px 0",
                  borderBottom:`1px solid ${C.line}` }}>
      <span style={{ ...mono, fontSize:11, color:C.dim, letterSpacing:1 }}>{k}</span>
      <span style={{ ...mono, fontSize:12, color: color || C.text, textAlign:"right" }}>{v}</span>
    </div>
  );
}

function Card({ title, children }) {
  return (
    <div style={{ background:C.card, border:`1px solid ${C.line}`, borderRadius:10,
                  padding:"12px 14px", marginBottom:12 }}>
      <div style={{ ...mono, fontSize:10, color:C.cyan, letterSpacing:2, marginBottom:8 }}>{title}</div>
      {children}
    </div>
  );
}

export default function Analysis() {
  const { data, loading, error, run } = useAnalysis();
  const [symbol, setSymbol] = useState("BOOM500");
  const [gran, setGran]     = useState(60);
  const [spread, setSpread] = useState(2);

  useEffect(() => { run(symbol, { granularity: gran, spread }); /* eslint-disable-next-line */ }, [symbol, gran]);

  const d = data;
  const trendWord = d?.trend > 0 ? "bullish" : d?.trend < 0 ? "bearish" : "none";
  const trendCol  = d?.trend > 0 ? C.good : d?.trend < 0 ? C.bad : C.dim;
  const num = (x, n = 5) => (x === undefined || x === null ? "—" : Number(x).toPrecision(n));

  return (
    <div style={{ padding:"14px 14px 90px", minHeight:"100vh", background:C.bg }}>
      <div style={{ ...mono, fontSize:13, color:C.cyan, letterSpacing:3, marginBottom:4 }}>ANALYSIS</div>
      <div style={{ ...mono, fontSize:9, color:C.dim, marginBottom:14 }}>
        MARKET STRUCTURE · MEASURED BASE RATES
      </div>

      <div style={{ display:"flex", gap:8, flexWrap:"wrap", marginBottom:12 }}>
        <select value={symbol} onChange={e => setSymbol(e.target.value)}
          style={{ ...mono, fontSize:11, background:C.card, color:C.cyan, border:`1px solid ${C.line}`,
                   borderRadius:6, padding:"7px 9px", flex:"1 1 130px" }}>
          {SYMBOLS.map(s => <option key={s} value={s}>{s}</option>)}
        </select>
        <select value={gran} onChange={e => setGran(Number(e.target.value))}
          style={{ ...mono, fontSize:11, background:C.card, color:C.cyan, border:`1px solid ${C.line}`,
                   borderRadius:6, padding:"7px 9px" }}>
          {GRANS.map(g => <option key={g.v} value={g.v}>{g.l}</option>)}
        </select>
        <input type="number" step="0.1" min="0" value={spread}
          onChange={e => setSpread(Number(e.target.value))}
          onBlur={() => run(symbol, { granularity: gran, spread })}
          title="round-trip spread in bps, charged against every base rate"
          style={{ ...mono, fontSize:11, background:C.card, color:C.text, border:`1px solid ${C.line}`,
                   borderRadius:6, padding:"7px 9px", width:66 }} />
        <button onClick={() => run(symbol, { granularity: gran, spread })} disabled={loading}
          style={{ ...mono, fontSize:11, background: loading ? C.line : C.cyan,
                   color: loading ? C.dim : "#001018", border:"none", borderRadius:6,
                   padding:"7px 14px", cursor: loading ? "default" : "pointer", letterSpacing:1 }}>
          {loading ? "READING…" : "READ"}
        </button>
      </div>

      {error && (
        <div style={{ ...mono, fontSize:11, color:C.bad, background:"rgba(239,68,68,0.08)",
                      border:`1px solid ${C.bad}`, borderRadius:8, padding:"10px 12px", marginBottom:12 }}>
          {error}
        </div>
      )}

      {d && (
        <>
          <Card title={`${d.symbol} · ${num(d.price)} · ${d.killzone.toUpperCase()} KILLZONE`}>
            <Row k="STRUCTURE" v={trendWord} color={trendCol} />
            {d.events?.length > 0 && (
              <Row k="LAST EVENT"
                   v={`${d.events[d.events.length-1].kind} @ ${num(d.events[d.events.length-1].level)}`}
                   color={d.events[d.events.length-1].dir > 0 ? C.good : C.bad} />
            )}
            <Row k="RANGE" v={`${num(d.range.low)} – ${num(d.range.high)}`} />
            <Row k="POSITION" v={`${(d.range.pos*100).toFixed(0)}% · ${d.range.zone}`}
                 color={d.range.zone === "discount" ? C.good : C.warn} />
            <Row k="OTE" v={`${num(d.range.ote[0])} – ${num(d.range.ote[1])}`} />
            <Row k="BARS" v={d.bars} />
          </Card>

          <Card title="OPEN FAIR VALUE GAPS">
            {d.gaps?.length ? d.gaps.map((g,i) => (
              <Row key={i} k={`${g.dir>0?"BULLISH":"BEARISH"}`}
                   v={`${num(g.bottom)} – ${num(g.top)}`} color={g.dir>0?C.good:C.bad} />
            )) : <div style={{...mono,fontSize:11,color:C.dim}}>none unfilled in the last 50 bars</div>}
          </Card>

          {d.blocks?.length > 0 && (
            <Card title="ORDER BLOCKS">
              {d.blocks.map((b,i) => (
                <Row key={i} k={`${b.dir>0?"BULLISH":"BEARISH"} · ${b.kind}`}
                     v={`${num(b.bottom)} – ${num(b.top)}`} color={b.dir>0?C.good:C.bad} />
              ))}
            </Card>
          )}

          {d.pools?.length > 0 && (
            <Card title="LIQUIDITY">
              {d.pools.map((p,i) => <Row key={i} k={p.side.toUpperCase()} v={num(p.level)} />)}
            </Card>
          )}

          <Card title={`WHAT THESE HAVE BEEN WORTH · ${d.horizon} BARS · NET OF ${d.cost_bps} BPS`}>
            <div style={{ display:"grid", gridTemplateColumns:"1.3fr .6fr .8fr .7fr .8fr .6fr",
                          gap:4, ...mono, fontSize:9, color:C.dim, letterSpacing:1,
                          paddingBottom:6, borderBottom:`1px solid ${C.line}` }}>
              <span>SETUP</span><span style={{textAlign:"right"}}>N</span>
              <span style={{textAlign:"right"}}>MEAN</span><span style={{textAlign:"right"}}>WIN</span>
              <span style={{textAlign:"right"}}>RANDOM</span><span style={{textAlign:"right"}}>P</span>
            </div>
            {Object.entries(d.rates).map(([name, v]) => (
              <div key={name} style={{ display:"grid",
                    gridTemplateColumns:"1.3fr .6fr .8fr .7fr .8fr .6fr", gap:4,
                    ...mono, fontSize:11, padding:"6px 0", borderBottom:`1px solid ${C.line}`,
                    color: v.beats_random ? C.good : C.text }}>
                <span>{name}</span>
                <span style={{textAlign:"right", color:C.dim}}>{v.n}</span>
                {v.enough ? (
                  <>
                    <span style={{textAlign:"right", color: v.mean_bps>0?C.good:C.bad}}>
                      {v.mean_bps>0?"+":""}{v.mean_bps.toFixed(2)}
                    </span>
                    <span style={{textAlign:"right"}}>{(v.win*100).toFixed(0)}%</span>
                    <span style={{textAlign:"right", color:C.dim}}>{v.random_bps.toFixed(2)}</span>
                    <span style={{textAlign:"right", color: v.p<0.05?C.good:C.dim}}>{v.p.toFixed(3)}</span>
                  </>
                ) : (
                  <span style={{ gridColumn:"span 4", textAlign:"right", color:C.dim }}>too few to measure</span>
                )}
              </div>
            ))}
            <div style={{ ...mono, fontSize:10, color:C.dim, marginTop:10, lineHeight:1.5 }}>
              {Object.values(d.rates).some(v => v.beats_random)
                ? "A setup beat random entries here. One symbol and one horizon is not a finding — re-run on another symbol and another stretch before acting on it."
                : "None of these beat random entries after the spread. Use the read as a description of where price is, not as a reason to take the trade."}
            </div>
            <div style={{ ...mono, fontSize:9, color:C.dim, marginTop:8, opacity:0.75 }}>{d.note}</div>
          </Card>
        </>
      )}

      {!d && !loading && !error && (
        <div style={{ ...mono, fontSize:11, color:C.dim, textAlign:"center", padding:"40px 0" }}>
          pick a symbol and press READ
        </div>
      )}
    </div>
  );
}
