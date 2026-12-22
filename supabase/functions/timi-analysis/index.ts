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
import { condRow } from "./cond_row.ts";
import { createClient } from "https://esm.sh/@supabase/supabase-js@2";
import { feedLine } from "./risk_engine.ts";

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
const TEXT = { ...CORS, "Content-Type": "text/plain; charset=utf-8" };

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

const HOUR_FMT: Record<string, Intl.DateTimeFormat> = {};

function hourIn(epoch: number, tz: string): number {
  HOUR_FMT[tz] ||= new Intl.DateTimeFormat("en-US",
    { timeZone: tz, hour: "2-digit", hour12: false });
  return parseInt(HOUR_FMT[tz].format(new Date(epoch * 1000)), 10) % 24;
}

// Killzones are named in the LOCAL clock of the exchange that owns them, so they have to
// be computed in that zone. Fixed UTC hours are right in winter and an hour out all
// summer, which silently mislabels every session for several months of the year.
function killzone(epoch: number) {
  const ny = hourIn(epoch, "America/New_York");
  const ld = hourIn(epoch, "Europe/London");
  if (ny >= 20)             return "asian";     // Tokyo morning, named in New York time
  if (ld >= 7 && ld < 10)   return "london";
  if (ny >= 7 && ny < 10)   return "newyork";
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


// ───────────────────────────────────────────── the read, top down
//
// What a trader works out by eye, computed instead. Three things make this sharper than
// the eye rather than merely faster:
//
//   1. Every distance is in ATR, never in price, so "near" means the same thing on gold
//      as on a volatility index.
//   2. The yardstick is the hour's OWN typical range, so a big move is big FOR THIS HOUR.
//      A 1.5x candle at 03:00 is a rarer event than the same candle at 13:30 and should
//      not read the same.
//   3. Higher frames are read first and the traded frame is read against them, so a setup
//      that fights the frame above it gets labelled instead of looking clean alone.

const ALLOWED_GRAN = [60, 120, 180, 300, 600, 900, 1800, 3600, 7200, 14400, 86400];

function higherTF(g: number): number | null {
  const want = g * 5;                       // 4-6x is the usual separation between frames
  const up = ALLOWED_GRAN.filter((x) => x > g);
  if (!up.length) return null;
  return up.reduce((a, b) => (Math.abs(b - want) < Math.abs(a - want) ? b : a));
}

// Where this bar's range sits in the distribution for its OWN hour, as a percentile. This
// is what turns "the range is 12 points" into "this hour is running hotter than usual".
function rangePercentile(epoch: number[], tr: number[], now: number): number | null {
  const h = new Date(epoch[now] * 1000).getUTCHours();
  const same: number[] = [];
  for (let i = 0; i < now; i++)
    if (new Date(epoch[i] * 1000).getUTCHours() === h) same.push(tr[i]);
  if (same.length < 20) return null;
  const x = tr[now];
  return same.filter((v) => v <= x).length / same.length;
}

function describeTF(b: Bars, granularity: number, spreadPx: number) {
  const n = b.close.length - 1;
  const ev = structureEvents(b.high, b.low, b.close);
  const last = ev.length ? ev[ev.length - 1] : null;
  const atr = seasonalATR(b.epoch, b.high, b.low, b.close)[n];
  return {
    granularity, bars: b.close.length, price: b.close[n],
    trend: last ? last.dir : 0,
    structure: last ? last.kind : null,
    structure_age: last ? n - last.bar : null,
    range: dealingRange(b.high, b.low, n),
    atr, bar_spreads: spreadPx > 0 ? atr / spreadPx : null,
    hour_percentile: rangePercentile(b.epoch, trueRange(b.high, b.low, b.close), n),
  };
}

// Every level worth marking up, measured in ATR from here and sorted by how close it is.
function nearbyLevels(b: Bars, now: number, atr: number, pools: any[], range: any,
                      gaps: any[]) {
  const px = b.close[now];
  const out: any[] = [];
  const add = (name: string, price: number, extra: any = {}) => {
    if (!isFinite(price) || !(atr > 0)) return;
    out.push({ name, price, above: price > px,
               dist_atr: Math.abs(price - px) / atr, ...extra });
  };
  add("range high", range.high);
  add("range low", range.low);

  // The previous day's extremes, which is what most desks actually mark up.
  const dayOf = (e: number) => Math.floor(e / 86400);
  const today = dayOf(b.epoch[now]);
  let ph = -Infinity, pl = Infinity, seen = false;
  for (let i = now; i >= 0; i--) {
    const dd = dayOf(b.epoch[i]);
    if (dd === today - 1) { seen = true; ph = Math.max(ph, b.high[i]); pl = Math.min(pl, b.low[i]); }
    else if (dd < today - 1) break;
  }
  if (seen) { add("prior day high", ph); add("prior day low", pl); }

  // Round numbers matter for a measured reason: stop orders cluster just beyond them and
  // take-profit orders sit at them, so they are where moves stall and where they cascade.
  const step = roundStep(px);
  add("round number above", nearestRound(px, 1, step));
  add("round number below", nearestRound(px, -1, step));

  for (const p of pools.filter((p: any) => p.known_at <= now).slice(-8))
    add(`${p.side} liquidity`, p.level);
  for (const g of stillOpen(gaps, b.high, b.low, now).slice(-5))
    add(`gap ${g.dir > 0 ? "support" : "resistance"}`, (g.top + g.bottom) / 2,
        { span_atr: (g.top - g.bottom) / atr });

  return out.sort((a, b2) => a.dist_atr - b2.dist_atr).slice(0, 12);
}

function readAlignment(frames: any[]) {
  const dirs = frames.map((f) => f.trend).filter((t) => t !== 0);
  const names = frames.map((f) =>
    `${f.granularity}s ${f.trend > 0 ? "up" : f.trend < 0 ? "down" : "flat"}`).join(", ");
  if (dirs.length < 2)
    return { score: 0, agree: false, text: `Not enough structure to compare frames (${names}).` };
  const up = dirs.filter((t) => t > 0).length, dn = dirs.length - up;
  const score = (up - dn) / dirs.length;
  if (up === dirs.length)
    return { score, agree: true, text: `Every frame up (${names}). Longs run with the frames above.` };
  if (dn === dirs.length)
    return { score, agree: true, text: `Every frame down (${names}). Shorts run with the frames above.` };
  return { score, agree: false,
           text: `Frames disagree (${names}). A setup taken here fights the frame above it.` };
}

// The price that breaks the read. This is not a stop: it is the point at which the
// structure that justified the bias stops existing.
function invalidationLevel(b: Bars, now: number, dir: number) {
  if (!dir) return null;
  const { sh, sl } = swings(b.high, b.low);
  const look = Math.max(0, now - 120);
  for (let i = now; i >= look; i--) {
    if (dir > 0 && sl[i])
      return { price: b.low[i], bars_ago: now - i,
               note: "A close below this and the up-structure is gone." };
    if (dir < 0 && sh[i])
      return { price: b.high[i], bars_ago: now - i,
               note: "A close above this and the down-structure is gone." };
  }
  return null;
}

// Which killzone, and how long until it changes. Time is a real input here, because most
// of these setups are only ever claimed to work inside a session window.
function sessionClock(epoch: number) {
  const kz = killzone(epoch);
  let mins: number | null = null;
  for (let m = 5; m <= 24 * 60; m += 5)
    if (killzone(epoch + m * 60) !== kz) { mins = m; break; }
  return { killzone: kz, minutes_until_change: mins,
           next: mins === null ? null : killzone(epoch + mins * 60),
           london_hour: hourIn(epoch, "Europe/London"),
           newyork_hour: hourIn(epoch, "America/New_York"),
           tokyo_hour: hourIn(epoch, "Asia/Tokyo") };
}

// ───────────────────────────────────────────── the actual trade plan
//
// Everything above describes the chart. This turns the current setup into entry, stop,
// targets and a time limit, then runs that SAME plan over the symbol's history to say how
// often it has worked. The placement rules follow Osler on where orders actually sit:
//
//   STOP    beyond the protected level plus a buffer, and past any round number, because
//           that is where the stop cluster sits and where cascades start.
//   TARGET  slightly IN FRONT of the opposing level, because take-profit orders cluster
//           at round numbers and absorb the move before it gets there.
//
// A plan is worth taking only when its measured hit rate clears its own breakeven rate,
// which is (1 + cost) / (1 + R) and is printed beside it.

function trueRange(h: number[], l: number[], c: number[]): number[] {
  const tr = new Array(h.length);
  for (let i = 0; i < h.length; i++) {
    const p = i > 0 ? c[i - 1] : c[0];
    tr[i] = Math.max(h[i] - l[i], Math.abs(h[i] - p), Math.abs(l[i] - p));
  }
  return tr;
}

// Typical range for each bar's own hour, from PAST days only.
function seasonalATR(epoch: number[], h: number[], l: number[], c: number[], look = 20): number[] {
  const tr = trueRange(h, l, c);
  const out: number[] = new Array(tr.length).fill(NaN);
  const byHour: Record<number, number[]> = {};
  for (let i = 0; i < tr.length; i++) {
    const hh = new Date(epoch[i] * 1000).getUTCHours();
    (byHour[hh] ||= []).push(i);
  }
  for (const idx of Object.values(byHour)) {
    for (let k = 1; k < idx.length; k++) {
      const from = Math.max(0, k - look);
      let sum = 0;
      for (let j = from; j < k; j++) sum += tr[idx[j]];
      out[idx[k]] = sum / (k - from);
    }
  }
  let run = 0;                                  // causal fallback, never a global median
  for (let i = 0; i < tr.length; i++) {
    const past = i > 0 ? run / i : tr[0];
    if (!(out[i] > 0) || !isFinite(out[i])) out[i] = past > 0 ? past : tr[0];
    run += tr[i];
  }
  return out;
}

function roundStep(price: number): number {
  if (price > 3000) return 10;
  if (price > 300)  return 1;
  if (price > 20)   return 0.5;
  return 0.005;
}

function nearestRound(price: number, dir: number, step: number): number {
  return dir > 0 ? Math.ceil(price / step) * step : Math.floor(price / step) * step;
}

function buildPlan(d: Bars, now: number, side: number, atr: number, spread: number,
                   pools: any[], setup: string) {
  if (!(atr > 0)) return null;
  const entry = d.close[now];
  const step  = roundStep(entry);

  const look = Math.max(0, now - 10);
  const ext  = side > 0 ? Math.min(...d.low.slice(look, now + 1))
                        : Math.max(...d.high.slice(look, now + 1));
  let stop = ext - side * 0.2 * atr;
  const rn = nearestRound(stop, -side, step);
  if (Math.abs(rn - stop) < 0.2 * atr) stop = rn - side * 0.2 * atr;   // clear the cluster

  const minStop = Math.max(1.0 * atr, 10 * spread);
  const floorBound = 10 * spread > 1.0 * atr;   // cost, not structure, is setting the stop
  if (Math.abs(entry - stop) < minStop) stop = entry - side * minStop;
  const risk = Math.abs(entry - stop);
  if (!(risk > 0)) return null;

  const ahead = pools.map((p) => p.level)
    .filter((lv) => (side > 0 ? lv > entry + 0.5 * atr : lv < entry - 0.5 * atr))
    .sort((a, b) => (side > 0 ? a - b : b - a));
  let t1 = ahead.length ? ahead[0] - side * 0.1 * atr : entry + side * 2 * risk;
  if (Math.abs(t1 - entry) < risk) t1 = entry + side * 1.5 * risk;
  // A second target exists only if it is actually BEYOND the first. When the 1.5R floor
  // pushes t1 past the next pool there is no second target, and printing one that sits
  // behind t1 is nonsense.
  const t2c = ahead.length > 1 ? ahead[1] - side * 0.1 * atr : null;
  const t2 = t2c !== null && side * (t2c - t1) > 0.2 * atr ? t2c : null;

  const R = Math.abs(t1 - entry) / risk;
  const costR = spread / risk;
  // Distance travelled on a driftless path goes as the SQUARE ROOT of time, so the bars
  // needed to reach k ATR go as k^2. A fixed 24-bar clock on an 11-ATR target ends most
  // trades on the clock, and then the clock is the strategy rather than the setup.
  const reach = Math.abs(t1 - entry) / atr;
  const timeBars = Math.min(240, Math.max(12, Math.round(reach * reach)));
  const notes: string[] = [];
  if (floorBound)
    notes.push(`Stop is ${(risk / atr).toFixed(1)} ATR because the 10-spread floor binds, not because of structure: one bar's range is only ${(atr / spread).toFixed(1)} spreads. This granularity is too fine for the spread.`);
  if (Math.abs(t1 - entry) < 5 * spread)
    notes.push("First target is under 5 spreads away: cost eats most of the move.");
  if (risk < 1.5 * atr)
    notes.push("Stop under 1.5 ATR, where overshoot makes the breakeven rate optimistic.");
  return { side, entry, stop, t1, t2, timeBars, R, breakeven: (1 + costR) / (1 + R),
           stopATR: risk / atr, riskPrice: risk, bar_spreads: atr / spread, setup, notes };
}

// The same plan over history. An ambiguous bar counts as a stop.
// ONE TRADE AT A TIME per setup. A trigger that fires while the previous trade from the
// same setup is still open is not an independent observation: an FVG detector fires on
// almost every bar of a trend, so counting each as a trade understates the standard error
// by the square root of the overlap and inflates every t in the report. Measured on random
// walks with these very detectors: 1320 FVG triggers are 159 independent trades, 169 BOS
// triggers are 103. The same rule has to apply to the random baseline or the comparison
// breaks, which is why the dedupe lives in here rather than at the call sites.
// Fill order inside one bar is a GUESS, and the guess decides the answer. Rulyfi ran
// 48.8 million stop/target pairs on hourly crypto: switching the assumption from
// target-first to stop-first turned 82.5% of profitable configurations unprofitable.
// Carver's scalper went from Sharpe +8 to -9 on the same ambiguity, and to -120 once
// stops filled at the next price rather than at the stop.
//
//   stop_first   - pessimistic. What this simulator always did.
//   target_first - optimistic. The difference between the two is the size of the guess.
//   stop_gap     - the stop fills at the NEXT bar's open, not at the stop price. This
//                  is not pessimism, it is what actually happens when a Boom spike
//                  gaps through a short's stop, and it is the only mode that measures
//                  the gap instead of assuming it away.
type FillMode = "stop_first" | "target_first" | "stop_gap";

function simulatePlan(d: Bars, signals: [number, number][], stopD: number, t1D: number,
                      timeBars: number, spread: number, atr: number[],
                      mode: FillMode = "stop_first") {
  const rs: number[] = [];
  let stops = 0, targets = 0, times = 0, overlapped = 0;
  let ambiguous = 0;                 // bars where BOTH barriers were inside the range
  const gaps: number[] = [];         // slippage past the stop, in R, when it gapped
  const ordered = [...signals].sort((a, b) => a[0] - b[0]);
  let freeAt = -1;
  for (const [i, side] of ordered) {
    const e = i + 1;
    if (e >= d.close.length) continue;
    if (e < freeAt) { overlapped++; continue; }
    const a = atr[i];
    if (!(a > 0)) continue;
    const mid = d.open[e], fill = mid + side * spread / 2;
    const stop = mid - side * stopD * a, t1 = mid + side * t1D * a;
    const risk = stopD * a;
    const last = Math.min(d.close.length - 1, e + timeBars);
    let exit = last, r = 0, why = "time";
    for (let j = e; j <= last; j++) {
      const hitS = side > 0 ? d.low[j] <= stop : d.high[j] >= stop;
      const hitT = side > 0 ? d.high[j] >= t1  : d.low[j]  <= t1;
      if (hitS && hitT) ambiguous++;
      // Which one is tried first is the whole question. Under target_first a bar that
      // touched both is booked as a win; under the other two it is booked as a loss.
      const stopWins = (mode !== "target_first") || !hitT;
      if (hitS && stopWins) {
        let px = stop;
        if (mode === "stop_gap") {
          // Fill at the next bar's open. On a spike that is far past the stop, which is
          // exactly the number position sizing on the exposed side needs.
          const nx = j + 1 < d.open.length ? d.open[j + 1] : d.close[j];
          if (side > 0 ? nx < stop : nx > stop) {
            gaps.push(Math.abs(nx - stop) / risk);
            px = nx;
          }
        }
        r = side * (px - side * spread / 2 - fill) / risk; exit = j; why = "stop"; break;
      }
      if (hitT) { r = side * (t1 - side * spread / 2 - fill) / risk; exit = j; why = "target"; break; }
    }
    if (why === "time") r = side * (d.close[last] - side * spread / 2 - fill) / risk;
    if (why === "stop") stops++; else if (why === "target") targets++; else times++;
    rs.push(r);
    freeAt = exit + 1;
  }
  const gapMean = gaps.length ? gaps.reduce((a, b) => a + b, 0) / gaps.length : null;
  const gapMax  = gaps.length ? Math.max(...gaps) : null;
  const base = { n: rs.length, triggers: ordered.length, overlapped, ambiguous,
                 mode, gapped: gaps.length, gapMeanR: gapMean, gapMaxR: gapMax };
  if (rs.length < 10) return { ...base, enough: false };
  const mean = rs.reduce((a, b) => a + b, 0) / rs.length;
  const varc = rs.reduce((a, b) => a + (b - mean) ** 2, 0) / Math.max(1, rs.length - 1);
  return { ...base, enough: true, avgR: mean, seR: Math.sqrt(varc / rs.length),
           win: rs.filter((x) => x > 0).length / rs.length, stops, targets, times };
}

// A rate from 12 trades is not 58%. Pull it toward the coin-flip rate in proportion to how
// few cases there are: a beta prior worth 30 observations.
function shrink(win: number, n: number, baseline: number, prior = 30) {
  return (win * n + baseline * prior) / (n + prior);
}

// Grade on how far the setup beats the SAME plan entered at random, never on absolute
// expectancy. A time stop caps a loss below the stop distance while a winner still pays the
// full R, so a driftless path shows positive expectancy out of nothing. The random column
// carries that identical artifact, which makes the DIFFERENCE between them the only honest
// number - and that difference has to clear its own detection floor to mean anything.
// One z serves both the printed floor and the grade, so they can never disagree. They did:
// the floor was 1.96 standard errors and the grade needed 2.0, which made t=1.97 read as
// clearing the floor while still scoring a C.
const SINGLE_TEST_Z = 1.96;

function gradePlan(edgeR: number | null, edgeT: number | null, n: number,
                   absoluteR: number | null): string {
  if (edgeR === null || edgeT === null) return "C";
  // Beating random is not enough if the plan still loses money. Random entries lose on a
  // driftless instrument, so a setup that loses slightly less than random can clear the
  // edge test while costing you every month. That is not a grade, it is a smaller loss.
  if (absoluteR === null || absoluteR <= 0) return "C";
  if (edgeR > 0 && edgeT >= SINGLE_TEST_Z && n >= 100) return "A";
  if (edgeR > 0 && edgeT >= SINGLE_TEST_Z && n >= 50)  return "B";
  return "C";
}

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
    // Name a setup to measure it whether or not it is live right now, with plan geometry
    // fixed by rule rather than by today's pools. That is what makes a comparison ACROSS
    // symbols apples to apples: same stop, same reward ratio, same clock everywhere.
    const forceSetup  = String(pick("setup", "")).trim();

    // ── signal delivery for the EA ─────────────────────────────────────────────────
    // timi-trader writes signals into mt5_signals; the EA could not see them because
    // nothing joined the two. These two actions are that join, and they run server-side
    // with the service key so the EA needs no anon key and mt5_signals needs no RLS
    // opening. Plain text out, because MQL5 has no JSON parser worth the risk.
    const action = String(pick("action", "")).trim();
    if (action === "signals" || action === "consume" || action === "fill" ||
        action === "cond_entry" || action === "cond_close" || action === "shadow") {
      const key = req.headers.get("x-timi-key") ?? String(pick("key", ""));
      const want = Deno.env.get("TIMI_TRADE_KEY") ?? "";
      if (!want || key !== want)
        return new Response("ERR unauthorized\n", { status: 401, headers: TEXT });

      const sbx = createClient(SUPABASE_URL, SERVICE_KEY);

      // ── fills reported back by TIMI_ExitManager ─────────────────────────────────
      // Until this existed nothing the EA did ever returned to the system: fills lived
      // in a CSV on the VPS, so no component could learn from live results and the
      // expectancy posterior had no trades to update on. result_r is the number that
      // matters - realised R per trade, which is what authorisation is a belief about.
      if (action === "fill") {
        const posId = String(pick("position_id", "")).trim();
        if (!posId) return new Response("ERR missing position_id\n",
                                        { status: 400, headers: TEXT });
        const num = (k: string) => {
          const v = pick(k, "");
          const n = Number(v);
          return (v === "" || !isFinite(n)) ? null : n;
        };
        const row = {
          position_id:  posId,
          symbol:       String(pick("symbol", "")).trim(),
          side:         String(pick("side", "")).trim().toUpperCase(),
          klass:        String(pick("klass", "")).trim() || null,
          phase2:       String(pick("phase2", "")).trim() === "1",
          reason:       String(pick("reason", "")).trim() || null,
          entry_price:  num("entry"),
          exit_price:   num("exit_price"),
          r_price:      num("r_price"),
          result_r:     num("result_r"),
          best_r:       num("best_r"),
          profit:       num("profit"),
          minutes_open: num("minutes_open"),
        };
        if (!row.symbol || (row.side !== "BUY" && row.side !== "SELL"))
          return new Response("ERR symbol and side required\n",
                              { status: 400, headers: TEXT });
        // Idempotent on position_id: the EA retries a failed send, and one position
        // closing twice in the table would double-count in the posterior.
        const { error } = await sbx.from("mt5_fills")
          .upsert(row, { onConflict: "position_id" });
        return new Response(error ? `ERR ${error.message}\n` : "OK\n",
                            { status: error ? 500 : 200, headers: TEXT });
      }

      // ── condition log: the data set the loss review runs on ─────────────────────
      // Three actions, one row. cond_entry opens the row when the trade opens and
      // cond_close completes it, both upserting on position_id so a retried send
      // updates the row instead of adding a second one. shadow writes a virtual trade,
      // which is the chance baseline every real result is measured against.
      //
      // Fields the table has get their own column; anything else is folded into extra,
      // so a new field in the EA needs no schema change. The EA sends price units, not
      // MT5 points, and nothing here rescales - a silent unit conversion is how a
      // figure ends up out by a factor of a thousand.
      if (action === "cond_entry" || action === "cond_close" || action === "shadow") {
        const row = condRow(body as Record<string, unknown>);
        const extra = (row.extra ?? {}) as Record<string, unknown>;

        if (action === "shadow") {
          if (!row.shadow_key)
            return new Response("ERR missing shadow_key\n", { status: 400, headers: TEXT });
          row.closed_at = new Date().toISOString();
          delete row.position_id;
          const { error } = await sbx.from("shadow_trades")
            .upsert(row, { onConflict: "shadow_key" });
          return new Response(error ? `ERR ${error.message}\n` : "OK\n",
                              { status: error ? 500 : 200, headers: TEXT });
        }

        if (!row.position_id)
          return new Response("ERR missing position_id\n", { status: 400, headers: TEXT });
        row.position_id = String(row.position_id);
        if (action === "cond_close") row.closed_at = new Date().toISOString();
        if (action === "cond_entry" && (!row.symbol || (row.side !== "BUY" && row.side !== "SELL")))
          return new Response("ERR symbol and side required\n", { status: 400, headers: TEXT });

        // cond_close can land before cond_entry if the entry send was still queued, so
        // the close must not fail on the missing not-null columns. Upsert fills them in
        // from the close payload where it has them, and cond_entry completes the row
        // when it arrives - it never overwrites the close, because the two carry
        // disjoint fields.
        if (action === "cond_close" && !row.symbol) {
          const { data: ex } = await sbx.from("trade_conditions")
            .select("symbol").eq("position_id", row.position_id).maybeSingle();
          if (!ex) {
            row.symbol = "unknown";
            row.side   = "BUY";
            (row.extra as Record<string, unknown> ?? (row.extra = {}));
            (row.extra as Record<string, unknown>).close_before_entry = true;
          }
        }

        const { error } = await sbx.from("trade_conditions")
          .upsert(row, { onConflict: "position_id" });
        return new Response(error ? `ERR ${error.message}\n` : "OK\n",
                            { status: error ? 500 : 200, headers: TEXT });
      }

      if (action === "consume") {
        const id = String(pick("id", "")).trim();
        if (!id) return new Response("ERR missing id\n", { status: 400, headers: TEXT });
        const { error } = await sbx.from("mt5_signals")
          .update({ status: "consumed" }).eq("id", id);
        return new Response(error ? `ERR ${error.message}\n` : "OK\n",
                            { status: error ? 500 : 200, headers: TEXT });
      }

      // Pending, unexpired, oldest first. expires_at is ISO UTC, so no clock ambiguity.
      const nowIso = new Date().toISOString();
      const { data, error } = await sbx.from("mt5_signals")
        .select("id,symbol,action,sl_pct,tp_pct,optimal_hold_mins,expires_at,confidence,risk_mult")
        .eq("status", "pending").gt("expires_at", nowIso)
        .order("created_at", { ascending: true }).limit(10);
      if (error) return new Response(`ERR ${error.message}\n`, { status: 500, headers: TEXT });

      // id|symbol|side|sl_pct|tp_pct|hold_mins|confidence then the exit plan:
      // be_r|trail_r|trail_gap_r|max_mins|risk_mult|class
      // v15 does StringSplit(...) < 7 and ignores anything past index 6, so the live
      // EA keeps working unchanged while a newer one reads the exit fields.
      const lines = (data ?? []).map((r: any) => feedLine(r));
      return new Response(lines.length ? lines.join("\n") + "\n" : "",
                          { status: 200, headers: TEXT });
    }

    // Touch bot_config with the service key so the symbol list stays server-side
    // too. The token is read but never returned.
    const sb = createClient(SUPABASE_URL, SERVICE_KEY);
    const { data: cfg } = await sb.from("bot_config").select("symbols").eq("active", true).limit(1).single();

    // Top down, and all three at once. A read that ignores the frame above it is how a
    // clean-looking setup turns out to have been fighting the only trend that mattered.
    // Higher frames need far fewer bars than the traded one, so this costs little.
    const htfG = higherTF(granularity);
    const [baseR, htfR, dayR] = await Promise.allSettled([
      derivCandles(symbol, granularity, count),
      htfG ? derivCandles(symbol, htfG, 500) : Promise.reject(new Error("no higher frame")),
      granularity < 86400 ? derivCandles(symbol, 86400, 300)
                          : Promise.reject(new Error("already daily")),
    ]);
    if (baseR.status !== "fulfilled") throw baseR.reason;
    const d = baseR.value;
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

    // ── the plan ───────────────────────────────────────────────────────────────────
    // Only built when there is a live setup to build it from. No setup, no plan: the
    // honest output is "nothing to trade here", not a plan invented to fill the space.
    const atrArr = seasonalATR(d.epoch, d.high, d.low, d.close);
    const atrNow = atrArr[now];
    const spreadPx = d.close[now] * costBps / 1e4;
    const livePools = pools.filter((p) => p.known_at <= now);

    // ── family test ────────────────────────────────────────────────────────────────
    // One named setup, identical geometry, pooled over both directions. Deriv's volatility
    // indices are one generator at different vol scalings, so a setup that works on one of
    // them and not its siblings has no mechanism behind it. This is how that gets checked.
    let family: any = null;
    if (forceSetup) {
      const sig = (byKind[forceSetup] ?? []) as [number, number][];
      const stopU = Math.max(1.0, 10 * spreadPx / atrNow);   // stop, in ATR
      const tgtU  = 1.5 * stopU;                             // target, in ATR
      const tb    = Math.min(240, Math.max(12, Math.round(tgtU * tgtU)));
      const hist  = simulatePlan(d, sig, stopU, tgtU, tb, spreadPx, atrArr);

      // Random entries with the SAME long/short mix, so direction cannot explain a gap.
      const longShare = sig.length ? sig.filter(([, dr]) => dr > 0).length / sig.length : 0.5;
      let seed = 11;
      const rnd = () => { seed = (seed * 1103515245 + 12345) & 0x7fffffff; return seed / 0x7fffffff; };
      const picks: [number, number][] = [];
      for (let t = 0; t < 1500; t++)
        picks.push([Math.floor(rnd() * (d.close.length - tb - 3)) + 2, rnd() < longShare ? 1 : -1]);
      const nullRun = simulatePlan(d, picks, stopU, tgtU, tb, spreadPx, atrArr);

      const both   = hist.enough && nullRun.enough;
      const seEdge = both ? Math.sqrt(hist.seR ** 2 + nullRun.seR ** 2) : null;
      const edgeR  = both ? hist.avgR - nullRun.avgR : null;
      family = {
        setup: forceSetup, stop_atr: stopU, target_atr: tgtU, time_bars: tb,
        long_share: longShare, measured: hist, random: nullRun,
        edge_R: edgeR, floor_R: seEdge ? 1.96 * seEdge : null,
        edge_t: edgeR !== null && seEdge ? edgeR / seEdge : null,
      };
    }

    let planOut: any = null;
    const freshEvent = events.filter((e) => now - e.bar <= 5).pop();
    const freshGap   = stillOpen(gaps, d.high, d.low, now).filter((g) => now - g.bar <= 5).pop();
    const trigger = freshEvent ? { side: freshEvent.dir, setup: freshEvent.kind }
                  : freshGap   ? { side: freshGap.dir,   setup: "FVG" } : null;

    if (trigger) {
      const pl = buildPlan(d, now, trigger.side, atrNow, spreadPx, livePools, trigger.setup);
      if (pl) {
        // Measure THIS plan, not a generic horizon: same stop, same reward ratio, same clock.
        const sig = byKind[trigger.setup] ?? [];
        const same = sig.filter(([, dir]) => dir === trigger.side);
        const hist = simulatePlan(d, same, pl.stopATR, pl.stopATR * pl.R,
                                  pl.timeBars, spreadPx, atrArr, "stop_first");
        // The same plan under the other two fill assumptions. These are not extra tests
        // of a hypothesis - they are the same test with the arbitrary part varied, so
        // they cost nothing against the multiple-testing budget. What they buy is
        // knowing how much of the result is the assumption rather than the setup.
        const histOpt = simulatePlan(d, same, pl.stopATR, pl.stopATR * pl.R,
                                     pl.timeBars, spreadPx, atrArr, "target_first");
        const histGap = simulatePlan(d, same, pl.stopATR, pl.stopATR * pl.R,
                                     pl.timeBars, spreadPx, atrArr, "stop_gap");
        // And the same plan entered at random, which is the comparison that matters.
        let seed = 7;
        const rnd = () => { seed = (seed * 1103515245 + 12345) & 0x7fffffff; return seed / 0x7fffffff; };
        const picks: [number, number][] = [];
        for (let t = 0; t < 800; t++)
          picks.push([Math.floor(rnd() * (d.close.length - pl.timeBars - 3)) + 2, trigger.side]);
        const nullRun = simulatePlan(d, picks, pl.stopATR, pl.stopATR * pl.R,
                                     pl.timeBars, spreadPx, atrArr, "stop_first");
        // The gap run needs its own baseline: random entries gap through their stops too,
        // and on a spike instrument they gap by a similar amount, so the comparison has
        // to be gap-against-gap or the setup is charged for the instrument's structure.
        const nullGap = simulatePlan(d, picks, pl.stopATR, pl.stopATR * pl.R,
                                     pl.timeBars, spreadPx, atrArr, "stop_gap");

        const base = nullRun.enough ? nullRun.win : pl.breakeven;
        const p = hist.enough ? shrink(hist.win, hist.n, base) : base;
        const ev = p * pl.R - (1 - p) - spreadPx / pl.riskPrice;

        // The setup against the same plan entered at random, with the floor beneath it.
        const both = hist.enough && nullRun.enough;
        const seEdge = both ? Math.sqrt(hist.seR ** 2 + nullRun.seR ** 2) : null;
        const edgeR  = both ? hist.avgR - nullRun.avgR : null;
        const edgeT  = edgeR !== null && seEdge ? edgeR / seEdge : null;
        const floorR = seEdge ? SINGLE_TEST_Z * seEdge : null;
        const absR   = hist.enough ? hist.avgR : null;   // after cost, the money number

        // Fill-assumption sensitivity. A plan that is only profitable under one reading
        // of an ambiguous bar is not a plan, it is an artefact of the reading.
        const fillSpread = (hist.enough && histOpt.enough)
          ? histOpt.avgR - hist.avgR : null;
        const edgeGap = (histGap.enough && nullGap.enough)
          ? histGap.avgR - nullGap.avgR : null;
        const survivesFill = (hist.enough && histOpt.enough && histGap.enough &&
                              nullRun.enough && nullGap.enough)
          ? ((hist.avgR  - nullRun.avgR) > 0 &&
             (histOpt.avgR - nullRun.avgR) > 0 &&
             (edgeGap !== null && edgeGap > 0))
          : null;

        planOut = {
          ...pl,
          measured: hist, random: nullRun,
          hit_rate: p, raw_hit_rate: hist.enough ? hist.win : null,
          expected_R: ev,                    // carries the time-stop artifact; not an edge
          random_R: nullRun.enough ? nullRun.avgR : null,
          edge_R: edgeR, edge_t: edgeT, floor_R: floorR,
          absolute_R: absR,
          // Fill-order diagnostics. ambiguous counts bars where stop and target were
          // both inside the range; gap_* measure how far past the stop price the next
          // bar actually opened, which is the spike slippage, in R.
          fill_ambiguous: hist.enough ? hist.ambiguous : null,
          fill_spread_R: fillSpread,
          gap_R: histGap.enough ? histGap.avgR : null,
          gap_edge_R: edgeGap,
          gapped_trades: histGap.gapped,
          gap_mean_R: histGap.gapMeanR,
          gap_max_R: histGap.gapMaxR,
          survives_fill_assumption: survivesFill,
          grade: survivesFill === false
            ? "C"
            : gradePlan(edgeR, edgeT, hist.enough ? hist.n : 0, absR),
          verdict: !hist.enough
            ? `Only ${hist.n} independent cases of this setup (${hist.overlapped} more overlapped an open trade and were skipped). Too few to judge the plan.`
            : !both
              ? "No random baseline, so the expectancy cannot be read."
              : edgeR! <= 0
                ? `Does ${(-edgeR!).toFixed(3)}R WORSE than random entries on the same plan. Skip.`
                : edgeT! < SINGLE_TEST_Z
                  ? `Beats random by ${edgeR!.toFixed(3)}R, under the ${floorR!.toFixed(3)}R floor. The barriers are doing the work, not the setup.`
                  : absR! <= 0
                    ? `Beats random by ${edgeR!.toFixed(3)}R but still LOSES ${(-absR!).toFixed(3)}R per trade after cost. Random loses more; that is not an edge you can bank.`
                    : `Beats random by ${edgeR!.toFixed(3)}R against a ${floorR!.toFixed(3)}R floor, and makes ${absR!.toFixed(3)}R per trade after cost. One declared test on bars it has never seen before any money.`,
        };
        // Trades that mostly end on the clock are not being measured, they are being
        // truncated, and truncation is what makes a driftless path look profitable.
        if (hist.enough && hist.times / hist.n > 0.4)
          planOut.notes.push(`${Math.round(100 * hist.times / hist.n)}% of past cases ended on the clock, not at a barrier. Expected value is inflated by the clock; read the edge over random instead.`);
      }
    }

    const recent = events.filter((e) => e.bar <= now).slice(-3);
    // ── the read ───────────────────────────────────────────────────────────────────
    const frames: any[] = [];
    if (dayR.status === "fulfilled") frames.push(describeTF(dayR.value, 86400, spreadPx));
    if (htfR.status === "fulfilled" && htfG) frames.push(describeTF(htfR.value, htfG, spreadPx));
    frames.push(describeTF(d, granularity, spreadPx));

    const traded = frames[frames.length - 1];
    const read = {
      frames,
      alignment: readAlignment(frames),
      levels: nearbyLevels(d, now, atrNow, pools, range, gaps),
      invalidation: invalidationLevel(d, now, traded.trend),
      session: sessionClock(d.epoch[now]),
      volatility: {
        atr: atrNow, spread_px: spreadPx,
        bar_spreads: spreadPx > 0 ? atrNow / spreadPx : null,
        hour_percentile: traded.hour_percentile,
        note: spreadPx > 0 && atrNow / spreadPx < 10
          ? "One bar's range is under 10 spreads, so cost and not structure will set any stop here. Use a coarser timeframe."
          : null,
      },
    };

    return new Response(JSON.stringify({
      symbol, granularity, bars: d.close.length,
      asof: d.epoch[now], price: d.close[now], killzone: killzone(d.epoch[now]),
      trend: recent.length ? recent[recent.length - 1].dir : 0,
      events: recent,
      range,
      gaps:   stillOpen(gaps, d.high, d.low, now).filter((g) => now - g.bar <= 50).slice(-4),
      blocks: obs.filter((o) => now - o.known_at <= 50).slice(-3),
      pools:  pools.filter((p) => p.known_at <= now && now - p.known_at <= 80).slice(-4),
      read, rates, horizon, cost_bps: costBps, plan: planOut, family,
      atr: atrNow, spread_px: spreadPx,
      bar_spreads: atrNow > 0 && spreadPx > 0 ? atrNow / spreadPx : null,
      // So a null plan is not a dead end: say when the last setup was, and how stale it is.
      last_setup: events.length
        ? { kind: events[events.length - 1].kind, dir: events[events.length - 1].dir,
            age_bars: now - events[events.length - 1].bar }
        : null,
      watchlist: cfg?.symbols ?? [],
      note: "Confidence is the measured win rate of that setup on this symbol, net of spread, "
          + "against random entries. It is not a model score.",
    }), { headers: CORS });
  } catch (e) {
    return new Response(JSON.stringify({ error: String(e) }), { status: 500, headers: CORS });
  }
});
