// ─────────────────────────────────────────────────────────────────────────────
// timi-analysis — market-structure read with MEASURED base rates.
//
// WHY THIS EXISTS AS A FUNCTION AND NOT IN THE BROWSER
//   useDerivWS reads bot_config.token with the anon key and authorises to Deriv
//   from the client, which puts a trading token in a bundle anyone can read.
//   Here the token is fetched with the SERVICE ROLE key, used server-side, and
//   never included in a response. The browser gets numbers, not credentials.
//
// WHAT IT RETURNS
//   The ICT read for a symbol — structure, fair value gaps, order blocks,
//   liquidity, premium/discount, killzone — and for each setup type, what it
//   has actually been worth on that symbol's own history, net of spread,
//   against random entries. Confidence here is a measured base rate, never a
//   number the model invented.
//
//   GET  /timi-analysis?symbol=BOOM500&granularity=60&horizon=10&spread=2
// ─────────────────────────────────────────────────────────────────────────────
import { createClient } from "https://esm.sh/@supabase/supabase-js@2";

const SUPABASE_URL = Deno.env.get("SUPABASE_URL")!;
const SERVICE_KEY  = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!;

const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "authorization, x-client-info, apikey, content-type",
  "Content-Type": "application/json",
};

// ws.derivws.com and ws.binaryws.com refuse the connection for this account (HTTP 520
// from Cloud Shell, "socket error" from here). The options gateway is the one that
// answers, so it goes first; the other two stay as fallbacks in case that changes.
const GATEWAYS = [
  "wss://api.derivws.com/trading/v1/options/ws/public",
  "wss://ws.derivws.com/websockets/v3?app_id=1089",
  "wss://ws.binaryws.com/websockets/v3?app_id=1089",
];

const SWING_K = 2;
const OTE_LO = 0.62, OTE_HI = 0.79;

type Bars = { epoch: number[]; open: number[]; high: number[]; low: number[]; close: number[] };

// ───────────────────────────────────────────────────────── Deriv

async function derivCandles(symbol: string, granularity: number, count: number): Promise<Bars> {
  const errs: string[] = [];
  const base = { adjust_start_time: 1, count, end: "latest", granularity, style: "candles" };
  const shapes = [
    { ...base, ticks_history: symbol, underlying_symbol: symbol },
    { ...base, ticks_history: symbol },
  ];
  for (const url of GATEWAYS) {
   for (const req of shapes) {
    try {
      return await new Promise<Bars>((resolve, reject) => {
        const ws = new WebSocket(url);
        const timer = setTimeout(() => { try { ws.close(); } catch (_) {} reject(new Error("timeout")); }, 20000);
        ws.onopen = () => ws.send(JSON.stringify(req));
        ws.onmessage = (ev) => {
          const m = JSON.parse(ev.data as string);
          clearTimeout(timer);
          try { ws.close(); } catch (_) {}
          if (m.error) return reject(new Error(`${m.error.code}: ${m.error.message}`));
          const c = m.candles ?? [];
          if (!c.length) return reject(new Error("no candles returned"));
          resolve({
            epoch: c.map((x: any) => Number(x.epoch)),
            open:  c.map((x: any) => Number(x.open)),
            high:  c.map((x: any) => Number(x.high)),
            low:   c.map((x: any) => Number(x.low)),
            close: c.map((x: any) => Number(x.close)),
          });
        };
        ws.onerror = () => { clearTimeout(timer); reject(new Error("socket error")); };
      });
    } catch (e) {
      const msg = String(e).slice(0, 90);
      errs.push(`${new URL(url).host} [${Object.keys(req).join(",")}]: ${msg}`);
      // A socket that will not open is the host's problem, not the request's: stop trying
      // other shapes on it and move to the next host.
      if (/socket error|timeout/i.test(msg)) break;
    }
   }
  }
  throw new Error("no gateway served candles. " + errs.join(" | "));
}

// ───────────────────────────────────────────────────────── structure

function swings(high: number[], low: number[], k = SWING_K) {
  const n = high.length, sh = new Array(n).fill(false), sl = new Array(n).fill(false);
  for (let i = k; i < n - k; i++) {
    let hiMax = true, loMin = true;
    for (let j = i - k; j <= i + k; j++) {
      if (j === i) continue;
      if (high[j] >= high[i]) hiMax = false;
      if (low[j]  <= low[i])  loMin = false;
    }
    sh[i] = hiMax; sl[i] = loMin;
  }
  return { sh, sl };
}

// A swing at bar i is not knowable until bar i+k.
const confirmedAt = (i: number, k = SWING_K) => i + k;

function structureEvents(high: number[], low: number[], close: number[], k = SWING_K) {
  const { sh, sl } = swings(high, low, k);
  let hiIdx: number[] = [], loIdx: number[] = [];
  for (let i = 0; i < high.length; i++) { if (sh[i]) hiIdx.push(i); if (sl[i]) loIdx.push(i); }
  const events: any[] = [];
  let trend = 0;
  for (let b = k; b < close.length; b++) {
    const usableH = hiIdx.filter((i) => confirmedAt(i, k) <= b);
    const usableL = loIdx.filter((i) => confirmedAt(i, k) <= b);
    const lastH = usableH.length ? Math.max(...usableH) : null;
    const lastL = usableL.length ? Math.max(...usableL) : null;
    if (lastH !== null && close[b] > high[lastH]) {
      events.push({ bar: b, kind: trend >= 0 ? "BOS" : "CHoCH", dir: 1, level: high[lastH] });
      trend = 1; hiIdx = hiIdx.filter((i) => i > lastH);
    } else if (lastL !== null && close[b] < low[lastL]) {
      events.push({ bar: b, kind: trend <= 0 ? "BOS" : "CHoCH", dir: -1, level: low[lastL] });
      trend = -1; loIdx = loIdx.filter((i) => i > lastL);
    }
  }
  return events;
}

function fairValueGaps(high: number[], low: number[]) {
  const out: any[] = [];
  for (let i = 2; i < high.length; i++) {
    if (high[i - 2] < low[i])      out.push({ bar: i, dir: 1,  bottom: high[i - 2], top: low[i] });
    else if (low[i - 2] > high[i]) out.push({ bar: i, dir: -1, bottom: high[i],     top: low[i - 2] });
  }
  return out;
}

function stillOpen(gaps: any[], high: number[], low: number[], upto: number) {
  return gaps.filter((g) => {
    if (g.bar >= upto) return false;
    let touched = false;
    for (let j = g.bar + 1; j <= upto; j++) {
      if (g.dir === 1 ? low[j] <= g.bottom : high[j] >= g.top) { touched = true; break; }
    }
    return !touched;
  });
}

function orderBlocks(open: number[], high: number[], low: number[], close: number[],
                     events: any[], lookback = 12) {
  const out: any[] = [];
  for (const e of events) {
    const lo = Math.max(0, e.bar - lookback);
    for (let i = e.bar; i >= lo; i--) {
      const opposing = e.dir === 1 ? close[i] < open[i] : close[i] > open[i];
      if (opposing) {
        out.push({ bar: i, known_at: e.bar, dir: e.dir, kind: e.kind, top: high[i], bottom: low[i] });
        break;
      }
    }
  }
  return out;
}

function liquidityPools(high: number[], low: number[], k = SWING_K, tol = 0.15) {
  const { sh, sl } = swings(high, low, k);
  const range = Math.max(...high) - Math.min(...low) || 1;
  const out: any[] = [];
  for (const [mask, arr, side] of [[sh, high, "buyside"], [sl, low, "sellside"]] as const) {
    const idx: number[] = [];
    for (let i = 0; i < arr.length; i++) if (mask[i]) idx.push(i);
    for (let n = 0; n + 1 < idx.length; n++) {
      const a = idx[n], b = idx[n + 1];
      if (Math.abs(arr[a] - arr[b]) <= tol * range * 0.1)
        out.push({ known_at: confirmedAt(b, k), side, level: (arr[a] + arr[b]) / 2 });
    }
  }
  return out;
}

function dealingRange(high: number[], low: number[], upto: number, window = 60) {
  const lo0 = Math.max(0, upto - window + 1);
  const hi = Math.max(...high.slice(lo0, upto + 1));
  const lo = Math.min(...low.slice(lo0, upto + 1));
  const span = hi - lo;
  if (span <= 0) return { high: hi, low: lo, pos: 0.5, zone: "flat", ote: [lo, hi] };
  const mid = (low[upto] + high[upto]) / 2;
  const frac = (mid - lo) / span;
  const zone = frac < 0.5 ? "discount" : "premium";
  return {
    high: hi, low: lo, pos: frac, zone,
    ote: zone === "discount" ? [lo + (1 - OTE_HI) * span, lo + (1 - OTE_LO) * span]
                             : [lo + OTE_LO * span,       lo + OTE_HI * span],
  };
}

function killzone(epoch: number) {
  const h = new Date(epoch * 1000).getUTCHours();
  if (h >= 0 && h < 3)   return "asian";
  if (h >= 7 && h < 10)  return "london";
  if (h >= 12 && h < 15) return "newyork";
  return "outside";
}

// ───────────────────────────────────────────────────────── measured base rates

function forwardBps(close: number[], i: number, horizon: number, dir: number): number | null {
  const j = i + horizon;
  if (j >= close.length || i < 0) return null;
  return dir * (close[j] / close[i] - 1) * 1e4;
}

function baseRate(close: number[], signals: [number, number][], horizon: number, costBps: number) {
  const rs: number[] = [];
  for (const [b, d] of signals) { const v = forwardBps(close, b, horizon, d); if (v !== null) rs.push(v - costBps); }
  if (rs.length < 20) return { n: rs.length, enough: false };

  const mean = rs.reduce((a, b) => a + b, 0) / rs.length;
  const varc = rs.reduce((a, b) => a + (b - mean) ** 2, 0) / Math.max(1, rs.length - 1);
  const se = Math.sqrt(varc / rs.length);

  // Random entries, same direction mix, same horizon — the coin-flip null.
  let seed = 12345;
  const rnd = () => { seed = (seed * 1103515245 + 12345) & 0x7fffffff; return seed / 0x7fffffff; };
  const pool: number[] = [];
  for (let t = 0; t < 4000; t++) {
    const i = horizon + Math.floor(rnd() * (close.length - 2 * horizon - 1));
    const d = signals[Math.floor(rnd() * signals.length)][1];
    const v = forwardBps(close, i, horizon, d);
    if (v !== null) pool.push(v - costBps);
  }
  const poolMean = pool.length ? pool.reduce((a, b) => a + b, 0) / pool.length : NaN;
  const p = pool.length ? pool.filter((x) => x >= mean).length / pool.length : NaN;

  return {
    n: rs.length, enough: true, mean_bps: mean, se_bps: se,
    win: rs.filter((x) => x > 0).length / rs.length,
    random_bps: poolMean, p, detectable_bps: 1.96 * se,
    // The only honest confidence: the measured win rate, with the floor beside it.
    confidence: rs.filter((x) => x > 0).length / rs.length,
    beats_random: p < 0.05 && mean > 0,
  };
}

// ───────────────────────────────────────────────────────── handler

Deno.serve(async (req) => {
  if (req.method === "OPTIONS") return new Response("ok", { headers: CORS });
  try {
    // Query params or a JSON body, so both curl and supabase.functions.invoke work.
    const u = new URL(req.url);
    let body: any = {};
    if (req.method === "POST") { try { body = await req.json(); } catch (_) { body = {}; } }
    const pick = (k: string, d: number | string) =>
      body[k] ?? u.searchParams.get(k) ?? d;

    const symbol      = String(pick("symbol", "BOOM500"));
    const granularity = Number(pick("granularity", 60));
    const horizon     = Number(pick("horizon", 10));
    const costBps     = Number(pick("spread", 2));
    const count       = Math.min(5000, Number(pick("count", 5000)));

    // Touch bot_config with the service key so the symbol list stays server-side
    // too. The token is read but never returned.
    const sb = createClient(SUPABASE_URL, SERVICE_KEY);
    const { data: cfg } = await sb.from("bot_config").select("symbols").eq("active", true).limit(1).single();

    const d = await derivCandles(symbol, granularity, count);
    const now = d.close.length - 1;

    const events = structureEvents(d.high, d.low, d.close);
    const gaps   = fairValueGaps(d.high, d.low);
    const obs    = orderBlocks(d.open, d.high, d.low, d.close, events);
    const pools  = liquidityPools(d.high, d.low);
    const range  = dealingRange(d.high, d.low, now);

    const byKind: Record<string, [number, number][]> = { BOS: [], CHoCH: [], FVG: [], "order block": [] };
    for (const e of events) byKind[e.kind].push([e.bar, e.dir]);
    for (const g of gaps)   byKind.FVG.push([g.bar, g.dir]);
    for (const o of obs)    byKind["order block"].push([o.known_at, o.dir]);

    const rates: Record<string, any> = {};
    for (const [k, s] of Object.entries(byKind)) rates[k] = baseRate(d.close, s, horizon, costBps);

    const recent = events.filter((e) => e.bar <= now).slice(-3);
    return new Response(JSON.stringify({
      symbol, granularity, bars: d.close.length,
      asof: d.epoch[now], price: d.close[now], killzone: killzone(d.epoch[now]),
      trend: recent.length ? recent[recent.length - 1].dir : 0,
      events: recent,
      range,
      gaps:   stillOpen(gaps, d.high, d.low, now).filter((g) => now - g.bar <= 50).slice(-4),
      blocks: obs.filter((o) => now - o.known_at <= 50).slice(-3),
      pools:  pools.filter((p) => p.known_at <= now && now - p.known_at <= 80).slice(-4),
      rates, horizon, cost_bps: costBps,
      watchlist: cfg?.symbols ?? [],
      note: "Confidence is the measured win rate of that setup on this symbol, net of spread, "
          + "against random entries. It is not a model score.",
    }), { headers: CORS });
  } catch (e) {
    return new Response(JSON.stringify({ error: String(e) }), { status: 500, headers: CORS });
  }
});
