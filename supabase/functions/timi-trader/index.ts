import { createClient } from "https://esm.sh/@supabase/supabase-js@2";
import { authorise, type Authorisation } from "../_shared/bayes_size.ts";

const SUPABASE_URL = Deno.env.get("SUPABASE_URL")!;
const SUPABASE_KEY = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!;

const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "authorization, x-client-info, apikey, content-type",
  "Content-Type": "application/json",
};

// ─────────────────────────────────────────────
// ECONOMIC CALENDAR — News Guard
// ─────────────────────────────────────────────
const FOREX_PAIRS_CURRENCIES: Record<string, string[]> = {
  "frxEURUSD":["EUR","USD"],"frxGBPUSD":["GBP","USD"],
  "frxUSDJPY":["USD","JPY"],"frxAUDUSD":["AUD","USD"],
  "frxUSDCAD":["USD","CAD"],"frxUSDCHF":["USD","CHF"],
  "frxEURGBP":["EUR","GBP"],"frxEURJPY":["EUR","JPY"],
  "frxGBPJPY":["GBP","JPY"],"frxXAUUSD":["XAU","USD"],
  "frxXAGUSD":["XAG","USD"],"frxNZDUSD":["NZD","USD"],
};

let NEWS_CACHE: Array<{currency:string;impact:string;time:Date;title:string}> = [];
let NEWS_CACHE_TIME = 0;

async function checkNewsGuard(symbol: string): Promise<{blocked:boolean;reason:string}> {
  const pairs = FOREX_PAIRS_CURRENCIES[symbol];
  if (!pairs) return { blocked: false, reason: "" };

  try {
    // Refresh cache every 60 minutes
    if (Date.now() - NEWS_CACHE_TIME > 60 * 60 * 1000) {
      NEWS_CACHE_TIME = Date.now(); // mark as refreshed even if fetch fails
      try {
        const today = new Date().toISOString().split("T")[0];
        const controller = new AbortController();
        const fetchTimeout = setTimeout(() => controller.abort(), 5000); // 5s timeout
        const resp = await fetch(
          `https://economic-calendar.tradingview.com/events?from=${today}T00:00:00&to=${today}T23:59:59&countries=US,EU,GB,JP,AU,CA,CH`,
          { headers: { "User-Agent": "Mozilla/5.0" }, signal: controller.signal }
        ).catch(() => null);
        clearTimeout(fetchTimeout);
        if (resp && resp.ok) {
          const data = await resp.json().catch(() => ({}));
          NEWS_CACHE = [];
          for (const ev of (data.result || data || [])) {
            if ((ev.importance || 0) < 3) continue;
            NEWS_CACHE.push({
              currency: ev.currency || "",
              impact:   "HIGH",
              time:     new Date(ev.date || ev.datetime || 0),
              title:    ev.title || ev.name || "News",
            });
          }
          NEWS_CACHE_TIME = Date.now();
          console.log(`📅 Calendar: ${NEWS_CACHE.length} high-impact events`);
        }
      } catch(calErr) {
        console.log(`⚠️ Calendar skipped: ${calErr}`);
      }
    }

    const now = new Date();
    const win = 30 * 60 * 1000; // 30 min window
    for (const ev of NEWS_CACHE) {
      if (!pairs.includes(ev.currency)) continue;
      const diff = Math.abs(ev.time.getTime() - now.getTime());
      if (diff < win) {
        const mins = Math.round((ev.time.getTime() - now.getTime()) / 60000);
        const dir  = mins > 0 ? `in ${mins}min` : `${Math.abs(mins)}min ago`;
        return { blocked: true, reason: `news_guard:${ev.currency} "${ev.title}" ${dir}` };
      }
    }
  } catch(e) {
    // Fail open — don't block if calendar unavailable
  }
  return { blocked: false, reason: "" };
}

// ─────────────────────────────────────────────
// ML HELPERS
// ─────────────────────────────────────────────
function predictTree(node: any, f: number[]): number {
  if ('v' in node) return node.v;
  return f[node.f] <= node.t ? predictTree(node.l, f) : predictTree(node.r, f);
}
function sigmoid(x: number): number { return 1 / (1 + Math.exp(-x)); }

function mlPredict(model: any, featVals: number[]): { action: string; confidence: number; reason: string } {
  const mainSum  = model.main_trees.reduce((s: number, t: any) => s + predictTree(t, featVals), 0);
  const mlProb   = sigmoid(mainSum);
  const pred     = mlProb > 0.5 ? 1 : 0;
  const metaF    = [...featVals, mlProb];
  const metaSum  = model.meta_trees.reduce((s: number, t: any) => s + predictTree(t, metaF), 0);
  const metaConf = sigmoid(metaSum);
  if (metaConf < model.meta_threshold) return { action: "HOLD", confidence: 0, reason: `meta_blocked:${metaConf.toFixed(2)}` };
  const action     = pred === 1 ? "BUY" : "SELL";
  const confidence = Math.min(95, Math.round(metaConf * 100));
  return { action, confidence, reason: `ML:${mlProb.toFixed(2)} meta:${metaConf.toFixed(2)}` };
}

// ─────────────────────────────────────────────
// WALK-FORWARD MODEL VALIDATOR
// Checks if a newly trained model beats the current one
// on the last 50 candles before it is deployed live
// Called by timi-retrain before swapping ml_models table
// Returns: { approved: bool, newWR: number, oldWR: number }
// ─────────────────────────────────────────────
function walkForwardValidate(
  newModel: any,
  oldModel: any,
  recentFeatures: number[][],
  recentOutcomes: number[]  // 1 = win, 0 = loss (last 50 trades)
): { approved: boolean; newWR: number; oldWR: number; reason: string } {
  if (!recentFeatures || recentFeatures.length < 20) {
    return { approved: true, newWR: 0, oldWR: 0, reason: "insufficient_history_auto_approve" };
  }
  let newCorrect = 0, oldCorrect = 0;
  const n = Math.min(recentFeatures.length, recentOutcomes.length);
  for (let i = 0; i < n; i++) {
    const feat = recentFeatures[i];
    const actual = recentOutcomes[i];
    // New model prediction
    const newSum  = newModel.main_trees.reduce((s: number, t: any) => s + predictTree(t, feat), 0);
    const newPred = sigmoid(newSum) > 0.5 ? 1 : 0;
    if (newPred === actual) newCorrect++;
    // Old model prediction
    if (oldModel?.main_trees) {
      const oldSum  = oldModel.main_trees.reduce((s: number, t: any) => s + predictTree(t, feat), 0);
      const oldPred = sigmoid(oldSum) > 0.5 ? 1 : 0;
      if (oldPred === actual) oldCorrect++;
    } else {
      oldCorrect++; // no old model = auto approve
    }
  }
  const newWR = newCorrect / n;
  const oldWR = oldCorrect / n;
  // Only deploy if new model is at least as good as old (within 2% tolerance)
  const approved = newWR >= oldWR - 0.02;
  const reason   = approved
    ? `new_model_approved: ${(newWR*100).toFixed(1)}% vs old ${(oldWR*100).toFixed(1)}%`
    : `new_model_rejected: ${(newWR*100).toFixed(1)}% < old ${(oldWR*100).toFixed(1)}% - 2%`;
  console.log(`🔬 Walk-forward: ${reason}`);
  return { approved, newWR, oldWR, reason };
}

// ─────────────────────────────────────────────
// PSI DRIFT DETECTOR
// Compares live feature distributions vs training baseline
// If PSI > 0.25 for any feature → model is stale → force retrain
// PSI < 0.1 = stable, 0.1-0.25 = slight shift, > 0.25 = major drift
// ─────────────────────────────────────────────
function psiScore(trainDist: number[], liveDist: number[], bins = 10): number {
  const min = Math.min(...trainDist, ...liveDist);
  const max = Math.max(...trainDist, ...liveDist);
  if (max === min) return 0;
  const step = (max - min) / bins;
  let psi = 0;
  for (let i = 0; i < bins; i++) {
    const lo = min + i * step, hi = lo + step;
    const expPct = (trainDist.filter(v => v >= lo && v < hi).length / trainDist.length) || 0.001;
    const actPct = (liveDist.filter(v => v >= lo && v < hi).length / liveDist.length) || 0.001;
    psi += (actPct - expPct) * Math.log(actPct / expPct);
  }
  return Math.abs(psi);
}

async function checkFeatureDrift(supabase: any, liveFeatures: number[][]): Promise<{ drifted: boolean; worstFeature: number; worstPsi: number }> {
  try {
    const { data } = await supabase.from("feature_baselines").select("feature_index, baseline_values").limit(10);
    if (!data || data.length === 0) return { drifted: false, worstFeature: -1, worstPsi: 0 };
    let worstPsi = 0, worstFeature = -1;
    for (const row of data) {
      const liveVals = liveFeatures.map(f => f[row.feature_index]).filter(v => !isNaN(v));
      const psi = psiScore(row.baseline_values, liveVals);
      if (psi > worstPsi) { worstPsi = psi; worstFeature = row.feature_index; }
    }
    const drifted = worstPsi > 0.25;
    if (drifted) {
      console.log(`⚠️  Feature drift detected! Feature #${worstFeature} PSI=${worstPsi.toFixed(3)} > 0.25 — retrain recommended`);
      await supabase.from("bot_config").update({ needs_retrain: true, drift_psi: worstPsi }).eq("active", true);
    }
    return { drifted, worstFeature, worstPsi };
  } catch(e) {
    return { drifted: false, worstFeature: -1, worstPsi: 0 };
  }
}

// ─────────────────────────────────────────────
// INTER-SYMBOL CORRELATION ENGINE
// BOOM/CRASH are anti-correlated — when one gives BUY the other
// should give SELL. Agreement = noise, Disagreement = confirmation.
// VIX pairs (R_75/R_100) are positively correlated — agreement = stronger signal.
// ─────────────────────────────────────────────
const SYMBOL_CORRELATIONS: Record<string, { partner: string; type: "anti" | "positive" }[]> = {
  "BOOM1000":  [{ partner: "CRASH1000", type: "anti"     }, { partner: "BOOM500",   type: "positive" }],
  "BOOM500":   [{ partner: "CRASH500",  type: "anti"     }, { partner: "BOOM1000",  type: "positive" }],
  "CRASH1000": [{ partner: "BOOM1000",  type: "anti"     }, { partner: "CRASH500",  type: "positive" }],
  "CRASH500":  [{ partner: "BOOM500",   type: "anti"     }, { partner: "CRASH1000", type: "positive" }],
  "R_75":      [{ partner: "R_100",     type: "positive" }, { partner: "R_50",      type: "positive" }],
  "R_100":     [{ partner: "R_75",      type: "positive" }, { partner: "R_50",      type: "positive" }],
  "R_50":      [{ partner: "R_75",      type: "positive" }, { partner: "R_25",      type: "positive" }],
  "R_25":      [{ partner: "R_50",      type: "positive" }],
  "frxEURUSD": [{ partner: "frxGBPUSD", type: "positive" }, { partner: "frxUSDCHF", type: "anti" }],
  "frxGBPUSD": [{ partner: "frxEURUSD", type: "positive" }],
  "frxUSDJPY": [{ partner: "frxEURJPY", type: "positive" }, { partner: "frxGBPJPY", type: "positive" }],
};

// Checks all signals collected so far and applies a confidence boost/penalty
// based on whether correlated symbols agree or conflict
function applyCorrelationScoring(signals: any[]): any[] {
  if (signals.length < 2) return signals;

  // Build lookup: symbol → signal
  const sigMap: Record<string, any> = {};
  for (const s of signals) sigMap[s.symbol] = s;

  return signals.map(sig => {
    const rels = SYMBOL_CORRELATIONS[sig.symbol];
    if (!rels) return sig;

    let corrBoost = 0;
    const corrReasons: string[] = [];

    for (const rel of rels) {
      const partner = sigMap[rel.partner];
      if (!partner) continue;

      const agrees = sig.action === partner.action;

      if (rel.type === "anti") {
        // Anti-correlated: disagreement is the correct pattern
        // BOOM BUY + CRASH SELL = both correct → boost both
        // BOOM BUY + CRASH BUY = both same direction = noise → penalise
        if (!agrees) {
          corrBoost += 5;
          corrReasons.push(`✅ ${rel.partner} anti-confirms (${partner.action})`);
        } else {
          corrBoost -= 8;
          corrReasons.push(`⚠️ ${rel.partner} anti-conflict (both ${sig.action} — noise)`);
        }
      } else {
        // Positive-correlated: agreement = stronger signal
        if (agrees) {
          corrBoost += 4;
          corrReasons.push(`✅ ${rel.partner} confirms (${partner.action})`);
        } else {
          corrBoost -= 4;
          corrReasons.push(`⚠️ ${rel.partner} conflicts (${partner.action} vs ${sig.action})`);
        }
      }
    }

    if (corrBoost !== 0) {
      console.log(`🔗 ${sig.symbol} correlation: ${corrBoost > 0 ? "+" : ""}${corrBoost} — ${corrReasons.join(", ")}`);
    }

    return {
      ...sig,
      confidence:   Math.min(95, Math.max(40, sig.confidence + corrBoost)),
      corr_boost:   corrBoost,
      corr_reasons: corrReasons,
    };
  });
}

// StochRSI for R_75 mean reversion strategy
function calcStochRSI(closes: number[], period: number = 14): number {
  if (closes.length < period * 2) return 50;
  const rsiVals: number[] = [];
  for (let i = period; i < closes.length; i++) {
    rsiVals.push(calcRSI(closes.slice(0, i + 1)));
  }
  if (rsiVals.length < period) return 50;
  const recent = rsiVals.slice(-period);
  const minR   = Math.min(...recent), maxR = Math.max(...recent);
  if (maxR === minR) return 50;
  return ((rsiVals[rsiVals.length - 1] - minR) / (maxR - minR)) * 100;
}

function calcEMA(prices: number[], period: number): number {
  const k = 2 / (period + 1); let ema = prices[0];
  for (let i = 1; i < prices.length; i++) ema = prices[i] * k + ema * (1 - k);
  return ema;
}

function calcRSI(prices: number[], period = 14): number {
  if (prices.length < period + 1) return 50;
  let g = 0, l = 0;
  for (let i = prices.length - period; i < prices.length; i++) {
    const d = prices[i] - prices[i - 1];
    if (d > 0) g += d; else l -= d;
  }
  const avgG = g / period, avgL = l / period;
  if (avgG === 0 && avgL === 0) return 50;   // FLAT MARKET = neutral (was 0, a bug)
  if (avgL === 0) return 100;
  return 100 - 100 / (1 + avgG / avgL);
}



// ─────────────────────────────────────────────
// GARCH(1,1) — conditional volatility estimate
// ─────────────────────────────────────────────
function garchVolatility(returns: number[], omega=1e-6, alpha=0.1, beta=0.85): number[] {
  const n = returns.length;
  const variance = new Array(n).fill(0);
  const warmup = returns.slice(0, 20);
  variance[0] = warmup.reduce((a,b) => a + b*b, 0) / (warmup.length || 1);
  for (let i = 1; i < n; i++) {
    variance[i] = omega + alpha * returns[i-1]**2 + beta * variance[i-1];
  }
  return variance.map(v => Math.sqrt(Math.max(v, 1e-12)));
}

function garchFull(returns: number[], omega=1e-6, alpha=0.1, beta=0.85): {
  currentVol: number; forecastVol: number; volRegime: string;
  persistence: number; var95: number; stakeMult: number;
  slMult: number; isHighVol: boolean; isLowVol: boolean;
  volRatio: number; volTrend: string;
} {
  if (returns.length < 20) return {
    currentVol:0.003, forecastVol:0.003, volRegime:"normal",
    persistence:0.85, var95:0.005, stakeMult:1.0, slMult:1.0,
    isHighVol:false, isLowVol:false, volRatio:1.0, volTrend:"stable"
  };

  // GARCH variance series
  const n = returns.length;
  const variance = new Array(n).fill(0);
  const warmup = returns.slice(0, Math.min(20, n));
  variance[0] = warmup.reduce((a,b) => a + b*b, 0) / warmup.length;
  for (let i=1; i<n; i++)
    variance[i] = omega + alpha * returns[i-1]**2 + beta * variance[i-1];

  const currentVar = variance[n-1];
  const currentVol = Math.sqrt(Math.max(currentVar, 1e-12));

  // ── 1-step ahead GARCH forecast ─────────────────────────────
  // σ²_{t+1} = ω + α·ε²_t + β·σ²_t
  const forecastVar = omega + alpha * returns[n-1]**2 + beta * currentVar;
  const forecastVol = Math.sqrt(Math.max(forecastVar, 1e-12));

  // ── Persistence = α + β (how long shocks last) ───────────────
  // Close to 1 = vol shocks persist long time
  const persistence = alpha + beta;

  // ── Long-run variance = ω / (1 - α - β) ─────────────────────
  const longRunVar = (1 - persistence) > 0.001
    ? omega / (1 - persistence)
    : variance[0];
  const longRunVol = Math.sqrt(Math.max(longRunVar, 1e-12));

  // ── Volatility ratio: current vs long-run ────────────────────
  const volRatio = currentVol / (longRunVol + 1e-12);

  // ── Volatility regime ─────────────────────────────────────────
  const isHighVol = volRatio > 1.8;
  const isLowVol  = volRatio < 0.6;
  const volRegime = isHighVol ? "high" : isLowVol ? "low" : "normal";

  // ── Volatility trend (last 5 vs last 20 vols) ────────────────
  const recent5  = Math.sqrt(variance.slice(-5).reduce((a,b)=>a+b,0)/5);
  const recent20 = Math.sqrt(variance.slice(-20).reduce((a,b)=>a+b,0)/20);
  const volTrend = recent5 > recent20 * 1.2 ? "rising"
                 : recent5 < recent20 * 0.8 ? "falling"
                 : "stable";

  // ── 95% VaR = 1.645 × current vol ────────────────────────────
  const var95 = 1.645 * currentVol;

  // ── Stake multiplier: reduce in high vol, increase in low vol ─
  // target_vol = 0.003 (0.3% per candle baseline)
  const targetVol = 0.003;
  const stakeMult = Math.max(0.3, Math.min(2.0, targetVol / (currentVol + 1e-10)));

  // ── SL multiplier: wider SL in high vol, tighter in low vol ──
  const slMult = Math.max(0.5, Math.min(3.0, currentVol / (targetVol + 1e-10)));

  return {
    currentVol, forecastVol, volRegime, persistence,
    var95, stakeMult, slMult, isHighVol, isLowVol,
    volRatio, volTrend
  };
}

// ─────────────────────────────────────────────
// ORNSTEIN-UHLENBECK — mean reversion features
// ─────────────────────────────────────────────
function ouFeatures(prices: number[], window=100): {
  theta: number; zscore: number; revTime: number; meanDist: number;
  halfLife: number; mu: number; std: number; revSpeed: number;
  ouVelocity: number; rSquared: number; tpTarget: number;
  slDistance: number; contractMinutes: number;
} {
  const defResult = { theta:0, zscore:0, revTime:1, meanDist:0,
    halfLife:10, mu:0, std:0, revSpeed:0, ouVelocity:0,
    rSquared:0, tpTarget:0, slDistance:0, contractMinutes:5 };
  if (prices.length < 20) return defResult;

  const w   = Math.min(window, prices.length);
  const p   = prices.slice(-w);
  const mu  = p.reduce((a,b) => a+b, 0) / w;
  const std = Math.sqrt(p.reduce((a,b) => a + (b-mu)**2, 0) / w) + 1e-10;

  // ── OLS regression: dp = κ(mu - p)dt → estimate κ (reversion speed)
  const y     = p.slice(1).map((v,i) => v - p[i]);
  const x     = p.slice(0,-1).map(v => mu - v);
  const xMean = x.reduce((a,b) => a+b, 0) / x.length;
  const yMean = y.reduce((a,b) => a+b, 0) / y.length;
  const xxSum = x.reduce((a,b) => a + b*b, 0);
  const xySum = x.reduce((a,b,i) => a + b*y[i], 0);
  const kappa = xxSum > 1e-12 ? Math.max(0, Math.min(5, xySum/xxSum)) : 0;

  // ── R² of OU fit — how well does OU model explain the data?
  const yPred   = x.map(xi => kappa * xi);
  const ssRes   = yPred.reduce((s,yp,i) => s + (y[i]-yp)**2, 0);
  const ssTot   = y.reduce((s,yi) => s + (yi-yMean)**2, 0);
  const rSquared = ssTot > 1e-12 ? Math.max(0, 1 - ssRes/ssTot) : 0;

  // ── Half-life: time for deviation to decay by 50%
  // HL = ln(2) / κ (in candles)
  const halfLife = kappa > 0.001 ? Math.log(2) / kappa : 999;

  // ── Current state
  const last    = prices[prices.length - 1];
  const prev    = prices[prices.length - 2] || last;
  const zscore  = (last - mu) / std;

  // ── OU Velocity: rate of change of z-score (is it moving toward or away from mean?)
  const zPrev     = (prev - mu) / std;
  const ouVelocity = zscore - zPrev; // negative = moving toward mean (good for revert trade)

  // ── TP Target = mu (the mathematical equilibrium)
  // This is WHERE PRICE WILL RETURN — not a fixed ratio
  const tpTarget = mu;

  // ── SL Distance = 0.5σ beyond current deviation
  // If z=2.5, price is 2.5σ from mean, SL at 3.0σ
  const slDistance = std * (Math.abs(zscore) + 0.5);

  // ── Contract minutes = half-life rounded to nearest Deriv contract
  // Available: 1, 2, 3, 5, 10, 15 minutes
  const availContracts = [1, 2, 3, 5, 10, 15];
  const idealMins      = halfLife; // candles ≈ minutes on M1
  const contractMinutes = availContracts.reduce((best, c) =>
    Math.abs(c - idealMins) < Math.abs(best - idealMins) ? c : best
  , 5);

  return {
    theta:    kappa,
    zscore,
    revTime:  kappa > 0.01 ? Math.min(1, 1/(kappa*50)) : 1,
    meanDist: (last - mu) / (mu + 1e-10),
    halfLife:         Math.min(halfLife, 100),
    mu,
    std,
    revSpeed:         kappa,
    ouVelocity,
    rSquared,
    tpTarget,
    slDistance,
    contractMinutes,
  };
}

// ─────────────────────────────────────────────
// VWAP PROXY — range-weighted average price
// ─────────────────────────────────────────────
function vwapFeatures(candles1m: any[], window=20): { dist: number; direction: number } {
  const recent = candles1m.slice(-window);
  let sumTpVol = 0, sumVol = 0;
  for (const c of recent) {
    const h = parseFloat(c.high), l = parseFloat(c.low), cl = parseFloat(c.close);
    const tp  = (h + l + cl) / 3;
    const vol = (h - l) + 1e-10;
    sumTpVol += tp * vol;
    sumVol   += vol;
  }
  const vwap  = sumTpVol / sumVol;
  const price = parseFloat(candles1m[candles1m.length-1].close);
  const dist  = (price - vwap) / (vwap + 1e-10);
  return { dist, direction: dist > 0 ? 1 : dist < 0 ? -1 : 0 };
}

// ─────────────────────────────────────────────
// SESSION FEATURES — regime-aware time encoding
// ─────────────────────────────────────────────
function sessionFeatures(): { asian:number; london:number; ny:number; overlap:number; night:number; strength:number } {
  const h = new Date().getUTCHours();
  if (h >= 0  && h < 7)  return { asian:1, london:0, ny:0, overlap:0, night:0, strength:0.3 };
  if (h >= 7  && h < 12) return { asian:0, london:1, ny:0, overlap:0, night:0, strength:0.7 };
  if (h >= 12 && h < 16) return { asian:0, london:1, ny:1, overlap:1, night:0, strength:1.0 };
  if (h >= 16 && h < 21) return { asian:0, london:0, ny:1, overlap:0, night:0, strength:0.8 };
  return { asian:0, london:0, ny:0, overlap:0, night:1, strength:0.2 };
}


// ─────────────────────────────────────────────
// FRACTIONAL DIFFERENCING
// Preserves market memory (Bhatti research)
// ─────────────────────────────────────────────
function fractionalDiff(prices: number[], d: number, threshold = 1e-4): number[] {
  const w: number[] = [1.0];
  let k = 1;
  while (Math.abs(w[w.length-1]) > threshold) {
    w.push(-w[w.length-1] * (d - k + 1) / k);
    k++;
  }
  const wRev = w.reverse();
  const wLen = wRev.length;
  const fd   = new Array(prices.length).fill(0);
  for (let i = wLen - 1; i < prices.length; i++) {
    let val = 0;
    for (let j = 0; j < wLen; j++) val += wRev[j] * prices[i - wLen + 1 + j];
    fd[i] = val;
  }
  return fd;
}

// ─────────────────────────────────────────────
// HURST EXPONENT — R/S method
// H > 0.5 = trending, H < 0.5 = mean reverting
// ─────────────────────────────────────────────
function hurstRS(prices: number[]): number {
  if (prices.length < 20) return 0.5;
  const returns: number[] = [];
  for (let i = 1; i < prices.length; i++) {
    returns.push(Math.log((prices[i] + 1e-10) / (prices[i-1] + 1e-10)));
  }
  const scales = [8, 16, 32, 64, 128];
  const logScales: number[] = [], logRS: number[] = [];
  for (const scale of scales) {
    if (scale > returns.length / 2) continue;
    const nChunks = Math.floor(returns.length / scale);
    if (nChunks < 1) continue;
    const rsVals: number[] = [];
    for (let j = 0; j < nChunks; j++) {
      const chunk = returns.slice(j*scale, (j+1)*scale);
      const mean  = chunk.reduce((a,b)=>a+b,0)/chunk.length;
      const dev   = chunk.reduce((acc,v,i2) => { acc.push((acc[i2-1]||0)+(v-mean)); return acc; }, [] as number[]);
      const R = Math.max(...dev) - Math.min(...dev);
      const S = Math.sqrt(chunk.reduce((a,b)=>a+(b-mean)**2,0)/chunk.length) + 1e-10;
      rsVals.push(R/S);
    }
    if (rsVals.length > 0) {
      logScales.push(Math.log(scale));
      logRS.push(Math.log(rsVals.reduce((a,b)=>a+b,0)/rsVals.length + 1e-10));
    }
  }
  if (logScales.length < 2) return 0.5;
  const n = logScales.length;
  const sumX = logScales.reduce((a,b)=>a+b,0);
  const sumY = logRS.reduce((a,b)=>a+b,0);
  const sumXY = logScales.reduce((a,b,i)=>a+b*logRS[i],0);
  const sumX2 = logScales.reduce((a,b)=>a+b*b,0);
  let H = (n*sumXY - sumX*sumY) / (n*sumX2 - sumX*sumX);
  H = H - 0.058;  // BIAS CORRECTION: R/S overestimates H by ~0.058 on random data
  return Math.max(0.1, Math.min(0.9, H));
}

// ─────────────────────────────────────────────
// VISIBILITY GRAPH — fast approximation
// Returns: vg_hurst, vg_alpha, vg_hub_density
// ─────────────────────────────────────────────
function visibilityGraphFeatures(prices: number[]): { vgHurst: number; vgAlpha: number; vgHub: number } {
  const n = Math.min(prices.length, 30);
  const p = prices.slice(-n);
  const degrees = new Array(n).fill(0);
  for (let a = 0; a < n; a++) {
    for (let b = a+1; b < Math.min(a+10, n); b++) {
      let visible = true;
      for (let c = a+1; c < b; c++) {
        const interp = p[a] + (p[b]-p[a])*(c-a)/(b-a);
        if (p[c] >= interp) { visible = false; break; }
      }
      if (visible) { degrees[a]++; degrees[b]++; }
    }
  }
  const meanD = degrees.reduce((a,b)=>a+b,0)/n + 1e-10;
  const stdD  = Math.sqrt(degrees.reduce((a,b)=>a+(b-meanD)**2,0)/n) + 1e-10;
  const vgHurst = Math.max(0.1, Math.min(0.9, 0.5 + 0.3*Math.tanh((stdD/meanD-0.5)*2)));
  const hubCount = degrees.filter(d => d > meanD*2).length;
  const vgHub    = hubCount / n;
  const nonZero  = degrees.filter(d=>d>0).sort((a,b)=>b-a);
  let vgAlpha = 1.0;
  if (nonZero.length > 3) {
    const logK = nonZero.map((d,i)=>Math.log(d+1));
    const logR = nonZero.map((_,i)=>Math.log(i+1));
    const n2 = logK.length;
    const sx = logR.reduce((a,b)=>a+b,0), sy = logK.reduce((a,b)=>a+b,0);
    const sxy = logR.reduce((a,b,i)=>a+b*logK[i],0);
    const sx2 = logR.reduce((a,b)=>a+b*b,0);
    const denom = n2*sx2 - sx*sx;
    if (Math.abs(denom) > 1e-10) vgAlpha = Math.max(0.5, Math.min(4, -(n2*sxy-sx*sy)/denom));
  }
  return { vgHurst, vgAlpha, vgHub };
}

// ─────────────────────────────────────────────
// OGD ENSEMBLE REGIME DETECTION
// Combines HMM + Rule-based + Momentum detector
// Online reweighting after every trade outcome
// Paper: Guibert & Cuervo-Paloma 2025 → 51%→80%
// ─────────────────────────────────────────────
let OGD_WEIGHTS = { hmm: 0.5, rules: 0.3, momentum: 0.2 };
let OGD_LOSSES  = { hmm: 0, rules: 0, momentum: 0 };
const OGD_LR    = 0.1; // learning rate

function rulesRegime(features: number[]): string {
  // Rule-based regime detector (fast, no model needed)
  const rsi       = features[0]  || 50;
  const atr_pct   = features[3]  || 0.001;
  const mom10     = features[5]  || 0;
  const vg_hurst  = features[9]  || 0.5;
  const gc_kurt   = features[12] || 1.0;

  if (gc_kurt > 4.0 || atr_pct > 0.005) return "HighVolatility";
  if (Math.abs(mom10) > 0.002 && vg_hurst > 0.58) return "Uptrend";
  if (Math.abs(mom10) > 0.002 && vg_hurst < 0.42) return "Downtrend";
  return "Ranging";
}

function momentumRegime(candles: any[]): string {
  // Momentum-based regime detector
  if (candles.length < 20) return "Ranging";
  const closes  = candles.slice(-20).map((c:any) => parseFloat(c.close));
  const returns = closes.slice(1).map((c,i) => (c - closes[i]) / (closes[i] + 1e-10));
  const mean    = returns.reduce((a,b)=>a+b,0) / returns.length;
  const vol     = Math.sqrt(returns.reduce((a,b)=>a+(b-mean)**2,0)/returns.length);
  const recent  = returns.slice(-5).reduce((a,b)=>a+b,0) / 5;
  const sharpe  = vol > 0 ? recent / vol : 0;

  if (sharpe > 1.5)  return "Uptrend";
  if (sharpe < -1.5) return "Downtrend";
  if (vol < 0.0003)  return "Ranging";
  return "HighVolatility";
}

function ogdEnsembleRegime(
  hmmRegime: string, features: number[], candles: any[]
): { name: string; tradable: boolean; allowedAction: string; confidence: number } {
  // Get predictions from all 3 detectors
  const rulesR    = rulesRegime(features);
  const momentumR = momentumRegime(candles);

  // Vote with current weights
  const votes: Record<string, number> = {
    "Uptrend": 0, "Downtrend": 0, "Ranging": 0, "HighVolatility": 0
  };
  votes[hmmRegime]   = (votes[hmmRegime]   || 0) + OGD_WEIGHTS.hmm;
  votes[rulesR]      = (votes[rulesR]      || 0) + OGD_WEIGHTS.rules;
  votes[momentumR]   = (votes[momentumR]   || 0) + OGD_WEIGHTS.momentum;

  // Find winning regime
  const winner = Object.entries(votes).reduce((a,b) => b[1]>a[1] ? b : a)[0];
  const confidence = votes[winner];

  // Agreement bonus — all 3 agree = higher confidence
  const allAgree = hmmRegime === rulesR && rulesR === momentumR;
  const finalConf = allAgree ? Math.min(1, confidence * 1.3) : confidence;

  // Tradability rules
  const tradable     = winner !== "Ranging" || allAgree;
  const allowedAction =
    winner === "Uptrend"       ? "BUY"  :
    winner === "Downtrend"     ? "SELL" :
    winner === "HighVolatility" ? "ANY"  : "ANY";

  return { name: winner, tradable, allowedAction, confidence: finalConf };
}

async function ogdUpdateWeights(supabase: any): Promise<void> {
  // Load recent trade outcomes and update OGD weights
  try {
    const { data: trades } = await supabase
      .from("trades")
      .select("result,session")
      .eq("account_name","edge_function")
      .in("result",["win","loss","WIN","LOSS"])
      .order("created_at",{ascending:false})
      .limit(50);

    if (!trades || trades.length < 10) return;

    // Simple update: if recent win rate > 60% keep weights, else shift
    const wins = trades.filter((t:any) => ["win","WIN"].includes(t.result)).length;
    const wr   = wins / trades.length;

    if (wr < 0.50) {
      // Shift more weight to momentum (more reactive)
      OGD_WEIGHTS.hmm      = Math.max(0.2, OGD_WEIGHTS.hmm - OGD_LR * 0.5);
      OGD_WEIGHTS.momentum = Math.min(0.6, OGD_WEIGHTS.momentum + OGD_LR * 0.3);
      OGD_WEIGHTS.rules    = 1 - OGD_WEIGHTS.hmm - OGD_WEIGHTS.momentum;
    } else if (wr > 0.70) {
      // Shift more weight to HMM (more stable)
      OGD_WEIGHTS.hmm      = Math.min(0.7, OGD_WEIGHTS.hmm + OGD_LR * 0.3);
      OGD_WEIGHTS.momentum = Math.max(0.1, OGD_WEIGHTS.momentum - OGD_LR * 0.2);
      OGD_WEIGHTS.rules    = 1 - OGD_WEIGHTS.hmm - OGD_WEIGHTS.momentum;
    }
    console.log(`⚖️ OGD weights: HMM=${OGD_WEIGHTS.hmm.toFixed(2)} Rules=${OGD_WEIGHTS.rules.toFixed(2)} Mom=${OGD_WEIGHTS.momentum.toFixed(2)} WR=${(wr*100).toFixed(0)}%`);
  } catch(e) {
    console.log(`⚠️ OGD update failed: ${e}`);
  }
}

// ─────────────────────────────────────────────
// RETAIL EXHAUSTION TIMER
// ─────────────────────────────────────────────
const RETAIL_FLIP_TIMES: Record<string,number> = {
  "frxEURUSD":30,"frxGBPUSD":116,"frxAUDUSD":230,"frxUSDJPY":190,
  "frxUSDCAD":200,"frxUSDCHF":210,"frxXAUUSD":45,"frxXAGUSD":60,
  "cryBTCUSD":120,"cryETHUSD":100,
  "BOOM500":15,"BOOM1000":18,"CRASH500":15,"CRASH1000":18,
  "R_25":20,"R_50":22,"R_75":25,"R_100":28,
};

function retailExhaustionFeatures(closes: number[], symbol: string): { exhaustion: number; cyclePos: number } {
  const flipTime = RETAIL_FLIP_TIMES[symbol] || 60;
  const window = Math.min(closes.length, 200);
  const p = closes.slice(-window);
  const returns = p.slice(1).map((v,i)=>(v-p[i])/(p[i]+1e-10));

  // Find last direction reversal
  let lastReversal = 0;
  let prevDir = Math.sign(returns[0]);
  for (let i = 1; i < returns.length; i++) {
    const dir = Math.sign(returns[i]);
    if (dir !== 0 && dir !== prevDir) {
      lastReversal = returns.length - i;
      prevDir = dir;
    }
  }
  const exhaustion = Math.min(1, lastReversal / (flipTime + 1e-10));
  return { exhaustion, cyclePos: lastReversal / 300 };
}

// ─────────────────────────────────────────────
// FLOW TOXICITY
// Low = retail dominant = our edge highest
// ─────────────────────────────────────────────
function flowToxicityFeatures(closes: number[], highs: number[], lows: number[]): { toxicity: number; benign: number } {
  const n = Math.min(closes.length, 20);
  const c = closes.slice(-n), h = highs.slice(-n), l = lows.slice(-n);
  const returns = c.slice(1).map((v,i)=>Math.abs((v-c[i])/(c[i]+1e-10)));
  const netMove = Math.abs(c[n-1]-c[0])/(c[0]+1e-10);
  const totalMove = returns.reduce((a,b)=>a+b,0) + 1e-10;
  const efficiency = netMove / totalMove;
  const recentVol  = returns.slice(-5).reduce((a,b)=>a+b,0)/5 + 1e-10;
  const baseVol    = returns.reduce((a,b)=>a+b,0)/returns.length + 1e-10;
  const volSpike   = recentVol / baseVol;
  const hlRange    = h.map((hi,i)=>(hi-l[i])/(l[i]+1e-10));
  const bodies     = c.slice(1).map((v,i)=>Math.abs(v-c[i]));
  const bodyRatio  = (bodies.reduce((a,b)=>a+b,0)/bodies.length) / (hlRange.slice(1).reduce((a,b)=>a+b,0)/hlRange.slice(1).length + 1e-10);
  const toxicity   = Math.min(1, efficiency*0.4 + Math.max(0,volSpike-1)*0.3 + bodyRatio*0.3);
  return { toxicity, benign: 1-toxicity };
}

// ─────────────────────────────────────────────
// GRAM-CHARLIER DISTRIBUTION FEATURES
// ─────────────────────────────────────────────
function gramCharlierFeatures(closes: number[]): { skewness: number; kurtosis: number; gcWeight: number } {
  const n = Math.min(closes.length, 60);
  const returns = closes.slice(-n).slice(1).map((v,i,arr)=>(v-closes.slice(-n)[i])/(closes.slice(-n)[i]+1e-10));
  const m = returns.length;
  const mean = returns.reduce((a,b)=>a+b,0)/m;
  const variance = returns.reduce((a,b)=>a+(b-mean)**2,0)/m + 1e-10;
  const std = Math.sqrt(variance);
  const skewness = returns.reduce((a,b)=>a+((b-mean)/std)**3,0)/m;
  const kurtosis = returns.reduce((a,b)=>a+((b-mean)/std)**4,0)/m - 3;
  const gcWeight = Math.min(1, Math.abs(skewness)*0.3 + Math.abs(kurtosis)*0.1);
  return {
    skewness: Math.max(-3, Math.min(3, skewness)),
    kurtosis: Math.max(-2, Math.min(10, kurtosis)),
    gcWeight
  };
}

// ─────────────────────────────────────────────
// CONTRARIAN COMPOSITE SCORE
// ─────────────────────────────────────────────
function contrarianComposite(rsi: number, ouZscore: number, exhaustion: number,
  toxicity: number, hurst: number): number {
  let s = 0;
  if (rsi > 65 || rsi < 35) s += 0.20; else s += 0.05;
  s += Math.min(Math.abs(ouZscore)/3, 1) * 0.20;
  s += exhaustion * 0.20;
  s += (1-toxicity) * 0.20;
  if (hurst < 0.4) s += 0.20;
  else if (hurst < 0.5) s += 0.10;
  return Math.min(1, s);
}

// ─────────────────────────────────────────────
// KALMAN FILTER — adaptive price smoother
// ─────────────────────────────────────────────
function kalmanFilter(prices: number[], processNoise = 1e-5, measurementNoise = 1e-2): { filtered: number[]; velocity: number[] } {
  const n = prices.length;
  const filtered  = new Array(n).fill(0);
  const velocity  = new Array(n).fill(0);

  let x0 = prices[0], x1 = 0.0; // state: [price, velocity]
  let p00 = 1.0, p01 = 0.0, p10 = 0.0, p11 = 1.0; // covariance 2x2

  for (let i = 0; i < n; i++) {
    // Predict: x = F*x, P = F*P*F' + Q
    const px0 = x0 + x1;
    const px1 = x1;
    const pp00 = p00 + p10 + p01 + p11 + processNoise;
    const pp01 = p01 + p11;
    const pp10 = p10 + p11;
    const pp11 = p11 + processNoise;

    // Update: K = P*H'*(H*P*H'+R)^-1
    const S   = pp00 + measurementNoise;
    const k0  = pp00 / S;
    const k1  = pp10 / S;
    const inn = prices[i] - px0; // innovation

    x0 = px0 + k0 * inn;
    x1 = px1 + k1 * inn;
    p00 = pp00 - k0 * pp00;
    p01 = pp01 - k0 * pp01;
    p10 = pp10 - k1 * pp00;
    p11 = pp11 - k1 * pp01;

    filtered[i] = x0;
    velocity[i] = x1;
  }
  return { filtered, velocity };
}

function kalmanFull(prices: number[]): {
  filteredPrice: number; velocity: number; acceleration: number;
  uncertainty: number; innovation: number; innovationZscore: number;
  structuralBreak: boolean; trendStrength: number; dynamicSL: number;
  signalQuality: number;
} {
  if (prices.length < 10) return {
    filteredPrice: prices[prices.length-1]||0, velocity:0, acceleration:0,
    uncertainty:1, innovation:0, innovationZscore:0,
    structuralBreak:false, trendStrength:0, dynamicSL:0.003, signalQuality:0.5
  };

  const kf        = kalmanFilter(prices, 1e-5, 1e-2);
  const filtered  = kf.filtered;
  const velocities = kf.velocity;
  const last      = filtered[filtered.length-1];
  const vel       = velocities[velocities.length-1];
  const velPrev   = velocities[velocities.length-2] || vel;
  const acceleration = vel - velPrev;

  // Innovation sequence
  const innovations: number[] = [];
  for (let i=1; i<prices.length; i++)
    innovations.push(prices[i] - filtered[i-1]);
  const innMean = innovations.reduce((a,b)=>a+b,0)/innovations.length;
  const innStd  = Math.sqrt(innovations.reduce((a,b)=>a+(b-innMean)**2,0)/innovations.length)+1e-10;
  const lastInn = innovations[innovations.length-1];
  const innovationZscore = lastInn / innStd;

  // Structural break: last 3 innovations all large same direction
  const last3 = innovations.slice(-3);
  const structuralBreak = last3.every(x=>x>innStd) || last3.every(x=>x<-innStd);

  // Uncertainty and trend strength
  const uncertainty   = innStd / (Math.abs(last) + 1e-10);
  const trendStrength = Math.min(1, Math.abs(vel) / (uncertainty * Math.abs(last) + 1e-10));
  const dynamicSL     = Math.min(0.02, Math.max(0.001, 2 * uncertainty));
  const signalQuality = Math.max(0, Math.min(1,
    trendStrength * (1 - Math.min(1, Math.abs(innovationZscore)/3))
  ));

  return {
    filteredPrice: last, velocity: vel, acceleration,
    uncertainty, innovation: lastInn, innovationZscore,
    structuralBreak, trendStrength, dynamicSL, signalQuality,
  };
}

function buildFeatures(candles1m: any[], candles5m: any[]): number[] {
  const c = candles1m.map((x: any) => parseFloat(x.close));
  const h = candles1m.map((x: any) => parseFloat(x.high));
  const lo = candles1m.map((x: any) => parseFloat(x.low));
  const price = c[c.length - 1], prev = c[c.length - 2];
  const ema8 = calcEMA(c, 8), ema21 = calcEMA(c, 21), ema50 = calcEMA(c.slice(-60), 50);
  const rsi  = calcRSI(c);
  const ema12 = calcEMA(c, 12), ema26 = calcEMA(c, 26);
  const macd_hist = ema12 - ema26;
  const slice20 = c.slice(-20);
  const bbMid = slice20.reduce((a: number, b: number) => a + b, 0) / 20;
  const bbStd = Math.sqrt(slice20.reduce((a: number, b: number) => a + Math.pow(b - bbMid, 2), 0) / 20);
  const bbUpper = bbMid + 2 * bbStd, bbLower = bbMid - 2 * bbStd;
  const bb_pos = (price - bbLower) / (bbUpper - bbLower + 1e-10);
  const bb_width = (bbUpper - bbLower) / (bbMid + 1e-10);
  const atrSlice = candles1m.slice(-14);
  const trs = atrSlice.map((can: any, i: number) => {
    const high = parseFloat(can.high), low = parseFloat(can.low), close = parseFloat(can.close);
    const pc = i > 0 ? parseFloat(atrSlice[i-1].close) : close;
    return Math.max(high - low, Math.abs(high - pc), Math.abs(low - pc));
  });
  const atr = trs.reduce((a: number, b: number) => a + b, 0) / trs.length;
  const atr_pct = atr / (price + 1e-10);
  const ema_bull = (ema8 > ema21 && ema21 > ema50) ? 1 : 0;
  const ema_bear = (ema8 < ema21 && ema21 < ema50) ? 1 : 0;
  const candle_body = (price - prev) / (prev + 1e-10);
  const candle_dir  = candle_body > 0 ? 1 : -1;
  const high_low_range = (h[h.length-1] - lo[lo.length-1]) / (lo[lo.length-1] + 1e-10);
  const mom = (lag: number) => (price - c[c.length-1-lag]) / (c[c.length-1-lag] + 1e-10);
  let trend5m = 0;
  if (candles5m.length >= 50) {
    const c5 = candles5m.map((x: any) => parseFloat(x.close));
    const e20 = calcEMA(c5, 20), e50 = calcEMA(c5, 50), r5 = calcRSI(c5);
    trend5m = e20 > e50 && r5 > 50 ? 1 : e20 < e50 && r5 < 50 ? -1 : 0;
  }
  // ── 6 Kalman features ──
  const kf      = kalmanFilter(c);
  const kfPrice = kf.filtered[kf.filtered.length - 1];
  const kfVel   = kf.velocity[kf.velocity.length - 1];

  // 1. Price deviation from Kalman estimate
  const kalman_price_vs_raw  = (price - kfPrice) / (kfPrice + 1e-10);
  // 2. Kalman velocity (trend speed)
  const kalman_velocity      = kfVel / (kfPrice + 1e-10);
  // 3. Kalman trend direction
  const kalman_trend_dir     = kfVel > 0 ? 1 : kfVel < 0 ? -1 : 0;
  // 4. Kalman noise ratio — rolling std of residuals (last 20)
  const residuals = kf.filtered.slice(-20).map((kp, i) => (c[c.length - 20 + i] - kp) / (kp + 1e-10));
  const resMean   = residuals.reduce((a, b) => a + b, 0) / residuals.length;
  const kalman_noise_ratio   = Math.sqrt(residuals.reduce((a, b) => a + Math.pow(b - resMean, 2), 0) / residuals.length);
  // 5. Kalman-EMA agreement
  const ema8dir              = ema8 > ema21 ? 1 : -1;
  const kalman_ema_agreement = Math.sign(kfVel) === ema8dir ? 1 : 0;
  // 6. Kalman acceleration (change in velocity)
  const kfVelPrev            = kf.velocity[kf.velocity.length - 2] || 0;
  const kalman_acceleration  = (kfVel - kfVelPrev) / (Math.abs(kfPrice) + 1e-10);

  // ── GARCH (2 features) ──
  const closePrices = c;
  const returns = closePrices.map((v,i) => i===0 ? 0 : (v - closePrices[i-1])/(closePrices[i-1]+1e-10));
  const garchVols  = garchVolatility(returns);
  const garch_vol  = garchVols[garchVols.length-1];
  const realized_vs_garch = (atr_pct - garch_vol) / (garch_vol + 1e-10);

  // ── ORNSTEIN-UHLENBECK (4 features) ──
  const ou = ouFeatures(c);

  // ── VWAP (2 features) ──
  const vwap = vwapFeatures(candles1m);

  // ── SESSION (6 features) ──
  const sess = sessionFeatures();

  // ── NEW: 15 additional features ──
  const prices = c;

  // Fractional differencing (2)
  const fd03  = fractionalDiff(prices, 0.3);
  const fd04  = fractionalDiff(prices, 0.4);
  const fd_03 = fd03[fd03.length-1] / (price + 1e-10);
  const fd_04 = fd04[fd04.length-1] / (price + 1e-10);

  // dLTM score (1) — simplified rolling optimal d
  const dltm_score = Math.abs(fd_03 - fd_04) < 0.001 ? 0.3 : 0.4;

  // Hurst exponent R/S (1)
  const hurst_exponent = hurstRS(prices);

  // Visibility graph (3)
  const vg = visibilityGraphFeatures(prices);

  // Retail exhaustion (2)
  // symbol passed from outer scope via closure — use sess as proxy
  const re = retailExhaustionFeatures(prices, "");
  const retail_exhaustion = re.exhaustion;
  const retail_cycle_pos  = re.cyclePos;

  // Flow toxicity (2)
  const ft = flowToxicityFeatures(
    candles1m.map((x:any)=>parseFloat(x.close)),
    candles1m.map((x:any)=>parseFloat(x.high)),
    candles1m.map((x:any)=>parseFloat(x.low))
  );

  // Gram-Charlier (3)
  const gc = gramCharlierFeatures(prices);

  // Contrarian composite (1)
  const contrarian = contrarianComposite(rsi, ou.zscore, retail_exhaustion, ft.toxicity, hurst_exponent);

  // ── Tick Density + Volume Features (4) ──
  // Synthetics have no real volume but tick density encodes volatility regime
  // better than GARCH alone — how many ticks fired per candle
  const recentCandles20 = candles1m.slice(-20);
  const tickCounts = recentCandles20.map((c: any) => {
    // Deriv candles don't have explicit tick_count but we can proxy it:
    // wider candle range = more activity = more ticks
    const h2 = parseFloat(c.high), l2 = parseFloat(c.low), o2 = parseFloat(c.open), cl2 = parseFloat(c.close);
    const range2 = h2 - l2;
    const body2  = Math.abs(cl2 - o2);
    return range2 > 0 ? body2 / range2 : 0.5; // range_density per candle
  });

  // Tick velocity: avg candle range relative to price (activity proxy)
  const avgRange = recentCandles20.reduce((s: number, c: any) =>
    s + (parseFloat(c.high) - parseFloat(c.low)), 0) / recentCandles20.length;
  const tick_velocity = avgRange / (price + 1e-10);  // normalized

  // Bull ratio: proportion of up-close candles (order flow direction)
  const upCandles = recentCandles20.filter((c: any) => parseFloat(c.close) > parseFloat(c.open)).length;
  const tick_bull_ratio = upCandles / recentCandles20.length;  // 0-1, >0.6 = bullish flow

  // Range density: avg body/range (high = trending, low = indecisive)
  const range_density = tickCounts.reduce((a: number, b: number) => a + b, 0) / tickCounts.length;

  // Volume momentum: compare last 5 candle activity vs last 20
  const recent5Ranges = candles1m.slice(-5).map((c: any) => parseFloat(c.high) - parseFloat(c.low));
  const avgRange5 = recent5Ranges.reduce((a: number, b: number) => a + b, 0) / recent5Ranges.length;
  const vol_momentum = (avgRange5 - avgRange) / (avgRange + 1e-10);  // positive = accelerating

  return [
    // Base 21
    rsi, macd_hist, bb_pos, bb_width, ema_bull, ema_bear,
    (price - ema8) / (ema8 + 1e-10), (price - ema21) / (ema21 + 1e-10), (price - ema50) / (ema50 + 1e-10),
    atr_pct, candle_body, candle_dir, high_low_range,
    mom(1), mom(3), mom(5), mom(10),
    rsi < 35 ? 1 : 0, rsi > 65 ? 1 : 0, rsi >= 45 && rsi <= 55 ? 1 : 0,
    trend5m,
    // Kalman 6
    kalman_price_vs_raw, kalman_velocity, kalman_trend_dir,
    kalman_noise_ratio, kalman_ema_agreement, kalman_acceleration,
    // GARCH 2
    garch_vol, realized_vs_garch,
    // OU 4
    ou.theta, ou.zscore, ou.revTime, ou.meanDist,
    // VWAP 2
    vwap.dist, vwap.direction,
    // Session 6
    sess.asian, sess.london, sess.ny, sess.overlap, sess.night, sess.strength,
    // Fractional Diff 2
    fd_03, fd_04,
    // dLTM 1
    dltm_score,
    // Hurst 1
    hurst_exponent,
    // Visibility Graph 3
    vg.vgHurst, vg.vgAlpha, vg.vgHub,
    // Retail Exhaustion 2
    retail_exhaustion, retail_cycle_pos,
    // Flow Toxicity 2
    ft.toxicity, ft.benign,
    // Gram-Charlier 3
    gc.skewness, gc.kurtosis, gc.gcWeight,
    // Contrarian Composite 1
    contrarian,
    // Tick Density + Volume 4
    tick_velocity, tick_bull_ratio, range_density, vol_momentum
  ]; // total: 60 features
}


// ─────────────────────────────────────────────
// TRUE HMM — VITERBI DECODER
// Loads learned A, B, π matrices from Supabase
// Runs Viterbi to find current hidden market state
// States: 0=Uptrend 1=Downtrend 2=Ranging 3=HighVol
// ─────────────────────────────────────────────
let HMM_MODEL: any = null;
// Warm-instance cache for the gradient-boosted models. Edge Function globals survive
// while an instance stays warm, which is what makes this worth having at all.
let ML_CACHE: Record<string, any> = {};
let ML_CACHE_AT = 0;
const ML_CACHE_TTL_MS = 30 * 60 * 1000;

let SPECIALIST_MODELS: Record<string, any> = {};

async function loadSpecialistModels(supabase: any): Promise<void> {
  if (Object.keys(SPECIALIST_MODELS).length > 0) return;
  try {
    const { data } = await supabase
      .from("specialist_models")
      .select("symbol,model_json");
    if (data) {
      for (const row of data) {
        try {
          SPECIALIST_MODELS[row.symbol] = typeof row.model_json === "string"
            ? JSON.parse(row.model_json)
            : row.model_json;
        } catch(e) {}
      }
      console.log(`🧠 Specialist models loaded: ${Object.keys(SPECIALIST_MODELS).join(", ")}`);
    }
  } catch(e) {
    console.log(`⚠️ Specialist models load failed: ${e}`);
  }
}

function getSpecialistRegime(hurst: number, gcKurtosis: number): string {
  if (hurst > 0.58) return "trending";
  if (hurst < 0.42 || gcKurtosis > 3.0) return "volatile";
  return "ranging";
}

function mlPredictSpecialist(
  specialistData: any, regime: string, featVals: number[]
): { action: string; confidence: number; reason: string } | null {
  const specialists = specialistData?.specialists;
  if (!specialists || !specialists[regime]) return null;

  const spec = specialists[regime];
  if (!spec.main_trees || spec.main_trees.length === 0) return null;

  try {
    const mainSum  = spec.main_trees.reduce((s: number, t: any) => s + predictTree(t, featVals), 0);
    const mlProb   = sigmoid(mainSum);
    const pred     = mlProb > 0.5 ? 1 : 0;
    const metaF    = [...featVals, mlProb];
    const metaSum  = spec.meta_trees.reduce((s: number, t: any) => s + predictTree(t, metaF), 0);
    const metaConf = sigmoid(metaSum);
    const threshold = spec.meta_threshold || 0.55;
    if (metaConf < threshold) return { action: "HOLD", confidence: 0, reason: `spec_meta_blocked:${metaConf.toFixed(2)}` };
    const action     = pred === 1 ? "BUY" : "SELL";
    const confidence = Math.min(95, Math.round(metaConf * 100));
    return { action, confidence, reason: `specialist_${regime}:${mlProb.toFixed(2)}` };
  } catch(e) {
    return null;
  }
}

async function loadHMMModel(supabase: any): Promise<void> {
  if (HMM_MODEL) return; // already loaded
  try {
    const { data } = await supabase
      .from("hmm_models")
      .select("model_json")
      .eq("model_id", "shared_hmm_v1")
      .single();
    if (data?.model_json) {
      HMM_MODEL = typeof data.model_json === "string"
        ? JSON.parse(data.model_json)
        : data.model_json;
      console.log(`✅ HMM loaded: ${HMM_MODEL.n_states} states`);
    }
  } catch(e) {
    console.log(`⚠️ HMM load failed: ${e}`);
  }
}

function hmmViterbi(obs: number[]): {
  state: number; name: string; tradable: boolean; allowedAction: string;
  stateProbs: number[]; regimeConfidence: number; transitionRisk: number;
  expectedDuration: number; regimeMature: boolean; entropy: number;
} {
  const defResult = {
    state:2, name:"Ranging", tradable:false, allowedAction:"NONE",
    stateProbs:[], regimeConfidence:0, transitionRisk:0.5,
    expectedDuration:5, regimeMature:false, entropy:1.0
  };
  if (!HMM_MODEL || obs.length === 0) return defResult;

  const A  = HMM_MODEL.A  as number[][];
  const B  = HMM_MODEL.B  as number[][];
  const pi = HMM_MODEL.pi as number[];
  const N  = pi.length;
  const T  = obs.length;

  // ── 1. Log-space Viterbi (best path) ─────────────────────────
  const logDelta = Array.from({length:T}, ()=>new Array(N).fill(-Infinity));
  const psi      = Array.from({length:T}, ()=>new Array(N).fill(0));
  for (let i=0; i<N; i++)
    logDelta[0][i] = Math.log(pi[i]+1e-300) + Math.log(B[i][obs[0]]+1e-300);
  for (let t=1; t<T; t++) {
    for (let j=0; j<N; j++) {
      let maxVal=-Infinity, maxIdx=0;
      for (let i=0; i<N; i++) {
        const val = logDelta[t-1][i] + Math.log(A[i][j]+1e-300);
        if (val>maxVal) { maxVal=val; maxIdx=i; }
      }
      logDelta[t][j] = maxVal + Math.log(B[j][obs[t]]+1e-300);
      psi[t][j] = maxIdx;
    }
  }
  let lastState=0; let maxLogP=-Infinity;
  for (let i=0; i<N; i++)
    if (logDelta[T-1][i]>maxLogP) { maxLogP=logDelta[T-1][i]; lastState=i; }

  // ── 2. Forward algorithm (state probabilities) ───────────────
  // α_t(i) = P(o_1,...,o_t, q_t=i)
  const alpha = Array.from({length:T}, ()=>new Array(N).fill(0));
  for (let i=0; i<N; i++)
    alpha[0][i] = pi[i] * (B[i][obs[0]] || 1e-10);
  // Normalize each step to prevent underflow
  for (let t=1; t<T; t++) {
    let rowSum = 0;
    for (let j=0; j<N; j++) {
      let s = 0;
      for (let i=0; i<N; i++) s += alpha[t-1][i] * A[i][j];
      alpha[t][j] = s * (B[j][obs[t]] || 1e-10);
      rowSum += alpha[t][j];
    }
    if (rowSum > 0) for (let j=0; j<N; j++) alpha[t][j] /= rowSum;
  }
  // State probabilities at last timestep
  const rawProbs = alpha[T-1];
  const totalP   = rawProbs.reduce((a,b)=>a+b,0) || 1;
  const stateProbs = rawProbs.map(p=>p/totalP);

  // ── 3. Regime confidence = probability of best state ─────────
  const regimeConfidence = stateProbs[lastState];

  // ── 4. Shannon entropy of state distribution ─────────────────
  // Low entropy = model is certain about regime
  // High entropy = model is uncertain = risky to trade
  const entropy = -stateProbs.reduce((s,p)=>
    p>1e-10 ? s + p*Math.log(p) : s, 0) / Math.log(N);

  // ── 5. Transition risk from A matrix ─────────────────────────
  // How likely is current regime to transition AWAY in next step?
  const stayProb = A[lastState] ? A[lastState][lastState] : 0.5;
  const transitionRisk = 1 - stayProb;

  // ── 6. Expected duration = geometric mean from transition prob ─
  // E[duration] = 1 / (1 - P(stay)) in candles
  const expectedDuration = stayProb > 0.01
    ? Math.round(1 / (1-stayProb))
    : 999;

  // ── 7. Backtrack full path to count regime duration ───────────
  const path = new Array(T).fill(0);
  path[T-1] = lastState;
  for (let t=T-2; t>=0; t--) path[t] = psi[t+1][path[t+1]];
  // Count consecutive candles in current regime
  let regimeDuration = 0;
  for (let t=T-1; t>=0; t--) {
    if (path[t] === lastState) regimeDuration++;
    else break;
  }
  // Regime is "mature" if it has lasted longer than expected
  const regimeMature = regimeDuration > expectedDuration * 0.8;

  const names = HMM_MODEL.state_names || ["Uptrend","Downtrend","Ranging","HighVolatility"];
  const name  = names[lastState];
  const tradable = lastState !== 2 && lastState !== 3;
  const allowedAction = lastState===0?"BUY":lastState===1?"SELL":"NONE";

  return {
    state: lastState, name, tradable, allowedAction,
    stateProbs, regimeConfidence, transitionRisk,
    expectedDuration, regimeMature, entropy,
  };
}

function extractHMMObservations(candles1m: any[]): number[] {
  const closes = candles1m.map((c: any) => parseFloat(c.close));
  const highs  = candles1m.map((c: any) => parseFloat(c.high));
  const lows   = candles1m.map((c: any) => parseFloat(c.low));
  const n = closes.length;

  const returns: number[] = [];
  for (let i = 1; i < n; i++) {
    returns.push((closes[i] - closes[i-1]) / (closes[i-1] + 1e-10));
  }

  // Rolling volatility (20-period)
  const rollVol: number[] = [];
  for (let i = 0; i < returns.length; i++) {
    const w = returns.slice(Math.max(0, i-19), i+1).map(Math.abs);
    rollVol.push(w.reduce((a,b)=>a+b,0) / w.length);
  }

  const sortedVol = [...rollVol].sort((a,b)=>a-b);
  const volMed = sortedVol[Math.floor(sortedVol.length * 0.50)];
  const volHi  = sortedVol[Math.floor(sortedVol.length * 0.75)];

  // Direction consistency over 5 candles
  const obs: number[] = [];
  for (let i = 0; i < returns.length; i++) {
    const r = returns[i];
    const v = rollVol[i];
    const window = returns.slice(Math.max(0,i-4), i+1);
    const up = window.filter(x => x > 0).length / window.length;
    const c  = Math.max(up, 1-up);

    if (v < volMed) {
      obs.push(c >= 0.70 && r > 0 ? 1 : c >= 0.70 && r < 0 ? 2 : 0);
    } else if (v < volHi) {
      obs.push(r > 0 && c >= 0.60 ? 4 : r < 0 && c >= 0.60 ? 5 : 3);
    } else {
      obs.push(r > 0 ? 6 : 7);
    }
  }

  // Use last 60 observations for speed
  return obs.slice(-60);
}

// ─────────────────────────────────────────────
// HMM REGIME DETECTION
// Detects 4 hidden market states from candle data:
//   0 = Strong Uptrend   → allow BUY only
//   1 = Strong Downtrend → allow SELL only
//   2 = Ranging/Choppy   → SKIP (most losses happen here)
//   3 = High Volatility  → SKIP (unpredictable spikes)
// ─────────────────────────────────────────────
function detectMarketRegime(candles1m: any[]): { state: number; name: string; tradable: boolean; allowedAction: string } {
  const c  = candles1m.slice(-60).map((x: any) => parseFloat(x.close));
  const hi = candles1m.slice(-60).map((x: any) => parseFloat(x.high));
  const lo = candles1m.slice(-60).map((x: any) => parseFloat(x.low));

  // Observable features per candle
  const returns: number[]    = [];
  const hlRanges: number[]   = [];
  const absMoves: number[]   = [];

  for (let i = 1; i < c.length; i++) {
    const ret = (c[i] - c[i-1]) / (c[i-1] + 1e-10);
    returns.push(ret);
    hlRanges.push((hi[i] - lo[i]) / (lo[i] + 1e-10));
    absMoves.push(Math.abs(ret));
  }

  // Summary stats
  const n = returns.length;
  const meanReturn  = returns.reduce((a, b) => a + b, 0) / n;
  const meanAbsMove = absMoves.reduce((a, b) => a + b, 0) / n;
  const meanRange   = hlRanges.reduce((a, b) => a + b, 0) / n;
  const variance    = returns.reduce((a, b) => a + Math.pow(b - meanReturn, 2), 0) / n;
  const volatility  = Math.sqrt(variance);

  // Directional consistency — what % of candles go same way as overall trend
  const upCandles   = returns.filter(r => r > 0).length / n;
  const downCandles = returns.filter(r => r < 0).length / n;
  const consistency = Math.max(upCandles, downCandles); // 1.0 = perfectly consistent

  // EMA trend strength
  const ema8  = calcEMA(c, 8);
  const ema21 = calcEMA(c, 21);
  const ema50 = calcEMA(c.slice(-55), 50);
  const price = c[c.length - 1];
  const trendStrength = Math.abs(ema8 - ema50) / (ema50 + 1e-10);

  // Classify into 4 regime states using thresholds
  // High volatility — big erratic moves, skip
  if (meanAbsMove > 0.003 && volatility > 0.002) {
    return { state: 3, name: "HighVolatility", tradable: false, allowedAction: "NONE" };
  }

  // Ranging/Choppy — low directional consistency, tight range, skip
  if (consistency < 0.58 && trendStrength < 0.0005 && meanRange < 0.002) {
    return { state: 2, name: "Ranging", tradable: false, allowedAction: "NONE" };
  }

  // Strong Uptrend — price above all EMAs, consistent up moves
  if (ema8 > ema21 && ema21 > ema50 && price > ema8 && meanReturn > 0 && consistency >= 0.55) {
    return { state: 0, name: "Uptrend", tradable: true, allowedAction: "BUY" };
  }

  // Strong Downtrend — price below all EMAs, consistent down moves
  if (ema8 < ema21 && ema21 < ema50 && price < ema8 && meanReturn < 0 && consistency >= 0.55) {
    return { state: 1, name: "Downtrend", tradable: true, allowedAction: "SELL" };
  }

  // Weak trend — borderline, only allow if strong ML confidence (handled later)
  if (ema8 > ema21 && price > ema21) {
    return { state: 0, name: "WeakUptrend", tradable: true, allowedAction: "BUY" };
  }
  if (ema8 < ema21 && price < ema21) {
    return { state: 1, name: "WeakDowntrend", tradable: true, allowedAction: "SELL" };
  }

  // Default → ranging, skip
  return { state: 2, name: "Ranging", tradable: false, allowedAction: "NONE" };
}

// ─────────────────────────────────────────────
// AI BRAIN — LOSS PATTERN CHECKER
// Builds a fingerprint of current market conditions
// and checks if it matches any known losing pattern
// ─────────────────────────────────────────────
function buildMarketFingerprint(features: number[], symbol: string, action: string, regime: string, session: string): string {
  const rsi      = features[0];
  const ema_bull = features[4];
  const ema_bear = features[5];
  const bb_pos   = features[2];
  const trend5m  = features[20];

  const rsiZone  = rsi < 35 ? "oversold" : rsi > 65 ? "overbought" : "neutral";
  const emaStack = ema_bull ? "bull" : ema_bear ? "bear" : "mixed";
  const bbZone   = bb_pos > 0.8 ? "top" : bb_pos < 0.2 ? "bottom" : "mid";
  const t5m      = trend5m === 1 ? "up" : trend5m === -1 ? "down" : "flat";

  // Fingerprint is a readable key of market conditions
  return `${symbol}|${action}|${rsiZone}|${emaStack}|${bbZone}|${t5m}|${regime}|${session}`;
}

async function checkAIBrainPatterns(
  supabase: any,
  fingerprint: string,
  symbol: string,
  action: string
): Promise<{ blocked: boolean; reason: string; boost: number }> {
  try {
    // Check for matching loss patterns
    const { data: lossRules } = await supabase
      .from("learned_rules")
      .select("fingerprint, loss_count, win_count, rule_type, confidence")
      .eq("symbol", symbol)
      .eq("action", action)
      .gte("loss_count", 3); // Only block if seen 3+ losses in this pattern

    if (!lossRules || lossRules.length === 0) return { blocked: false, reason: "", boost: 0 };

    for (const rule of lossRules) {
      // Check partial fingerprint match (symbol+action+rsiZone+emaStack)
      const ruleParts = rule.fingerprint.split("|");
      const fpParts   = fingerprint.split("|");
      // Match on first 6 parts (symbol, action, rsiZone, emaStack, bbZone, trend5m)
      const matchScore = ruleParts.slice(0, 6).filter((p: string, i: number) => p === fpParts[i]).length;

      if (matchScore >= 5 && rule.loss_count >= 3) {
        const lossRate = rule.loss_count / (rule.loss_count + rule.win_count + 1);
        if (lossRate > 0.65) {
          return {
            blocked: true,
            reason: `ai_brain_blocked: pattern has ${rule.loss_count}L/${rule.win_count}W (${Math.round(lossRate*100)}% loss rate)`,
            boost: 0
          };
        }
      }

      // Check for win boost patterns
      if (rule.rule_type === "win" && matchScore >= 5) {
        const winRate = rule.win_count / (rule.loss_count + rule.win_count + 1);
        if (winRate > 0.70 && rule.win_count >= 3) {
          return { blocked: false, reason: "", boost: 5 }; // boost confidence by 5
        }
      }
    }
    return { blocked: false, reason: "", boost: 0 };
  } catch(e) {
    // If learned_rules table doesn't exist yet, don't block
    return { blocked: false, reason: "", boost: 0 };
  }
}

// ─────────────────────────────────────────────
// AI BRAIN — LEARN FROM COMPLETED TRADES
// Runs after every cycle — looks at recently
// completed trades and extracts win/loss patterns
// ─────────────────────────────────────────────
async function aiBrainLearn(supabase: any): Promise<void> {
  // Learn each closed trade EXACTLY ONCE.
  //
  // The previous version re-read every win and loss from the last 24 hours on every
  // cycle and incremented learned_rules again each time. The block threshold in
  // checkAIBrainPatterns is loss_count >= 3 with a loss rate above 0.65, so a single
  // real loss with no matching win in the window reached 3 losses in three cycles and
  // blocked its own pattern - a rule built from one trade. At a three-minute cycle that
  // is nine minutes from one loss to a standing block, and the count kept climbing for
  // 24 hours after.
  //
  // Each source row now carries learned_at. Rows are stamped BEFORE the counts are
  // applied: if the stamp succeeds and the count update then fails, one trade goes
  // unlearned, which costs almost nothing. The reverse order risks counting a trade
  // twice, which is the bug being fixed.
  try {
    type Learn = { fp: string; symbol: string; action: string; isWin: boolean };
    const batch: Learn[] = [];
    const stampTC: string[] = [];
    const stampTR: string[] = [];

    // ── MT5 trades, from the condition log ──────────────────────────
    // result_r is realised R measured against the position's own initial stop by the
    // exit manager, so a win is R above the round-trip cost rather than above zero.
    const { data: condRows } = await supabase
      .from("trade_conditions")
      .select("position_id, symbol, side, regime, brain_fingerprint, result_r, spread_at_entry")
      .is("learned_at", null)
      .not("closed_at", "is", null)
      .not("result_r", "is", null)
      .limit(200);

    for (const t of (condRows || [])) {
      const fp = t.brain_fingerprint && String(t.brain_fingerprint).length > 0
        ? String(t.brain_fingerprint)
        : `${t.symbol}|${t.side}|regime:${t.regime || "unknown"}`;
      batch.push({ fp, symbol: t.symbol, action: t.side, isWin: Number(t.result_r) > 0 });
      stampTC.push(String(t.position_id));
    }

    // ── Deriv API trades, from the trades table ─────────────────────
    const { data: recentTrades } = await supabase
      .from("trades")
      .select("id, symbol, type, result, confidence, rsi, macd_hist, ema_stack, bb_position, stoch, patterns, session")
      .in("result", ["win", "loss"])
      .is("learned_at", null)
      .order("created_at", { ascending: false })
      .limit(200);

    for (const trade of (recentTrades || [])) {
      stampTR.push(String(trade.id));
      if (!trade.rsi || !trade.session) continue;
      const rsiZone  = trade.rsi < 35 ? "oversold" : trade.rsi > 65 ? "overbought" : "neutral";
      const emaStack = trade.ema_stack === 1 ? "bull" : trade.ema_stack === -1 ? "bear" : "mixed";
      const bbZone   = trade.bb_position > 0.8 ? "top" : trade.bb_position < 0.2 ? "bottom" : "mid";
      const t5m      = trade.patterns?.includes("trend5m:1") ? "up" : trade.patterns?.includes("trend5m:-1") ? "down" : "flat";
      const regime   = trade.patterns?.match(/regime:(\w+)/)?.[1] || "unknown";
      batch.push({
        fp: `${trade.symbol}|${trade.type}|${rsiZone}|${emaStack}|${bbZone}|${t5m}|${regime}|${trade.session}`,
        symbol: trade.symbol, action: trade.type, isWin: trade.result === "win",
      });
    }

    if (batch.length === 0) return;

    // ── stamp first ─────────────────────────────────────────────────
    const stampedAt = new Date().toISOString();
    if (stampTC.length > 0)
      await supabase.from("trade_conditions").update({ learned_at: stampedAt }).in("position_id", stampTC);
    if (stampTR.length > 0)
      await supabase.from("trades").update({ learned_at: stampedAt }).in("id", stampTR);

    // ── then apply, one write per fingerprint ───────────────────────
    // Two trades of the same pattern in one batch must add 2, not 1, so the batch is
    // folded by fingerprint before anything is written.
    const agg = new Map<string, { symbol: string; action: string; w: number; l: number }>();
    for (const b of batch) {
      const cur = agg.get(b.fp) || { symbol: b.symbol, action: b.action, w: 0, l: 0 };
      if (b.isWin) cur.w++; else cur.l++;
      agg.set(b.fp, cur);
    }

    for (const [fp, a] of agg) {
      const { data: existing } = await supabase
        .from("learned_rules")
        .select("id, win_count, loss_count")
        .eq("fingerprint", fp)
        .maybeSingle();

      const w = (existing?.win_count  || 0) + a.w;
      const l = (existing?.loss_count || 0) + a.l;

      if (existing) {
        await supabase.from("learned_rules").update({
          win_count: w, loss_count: l,
          rule_type: l > w ? "loss" : "win",
          updated_at: stampedAt,
        }).eq("id", existing.id);
      } else {
        await supabase.from("learned_rules").insert({
          fingerprint: fp, symbol: a.symbol, action: a.action,
          win_count: w, loss_count: l,
          rule_type: l > w ? "loss" : "win",
          updated_at: stampedAt,
        });
      }
    }
    console.log(`AI Brain learned ${batch.length} trades once each (${agg.size} patterns touched)`);
  } catch(e) {
    console.log(`AI Brain learn error: ${e}`);
  }
}

// ─────────────────────────────────────────────
// INDICATOR CONFIRMATION (unchanged from before)
// ─────────────────────────────────────────────
function confirmWithIndicators(features: number[], action: string, confidence: number, symbol: string): { confirmed: boolean; reason: string } {
  const rsi      = features[0];
  const macd     = features[1];
  const bb_pos   = features[2];
  const ema_bull = features[4];
  const ema_bear = features[5];
  const trend5m  = features[20];

  const isBoom  = symbol.startsWith("BOOM");
  const isCrash = symbol.startsWith("CRASH");
  const isSpike = isBoom || isCrash;

  // High confidence ML signals — only block on truly extreme conditions
  // ML already processed all indicators internally at 41 features
  // Only intervene when market is in crisis/extreme territory
  const isHighConf = confidence >= 80;

  if (isSpike) {
    // BOOM/CRASH spike logic
    if (isBoom && action === "BUY") {
      if (rsi > 90)                                    return { confirmed: false, reason: "rsi_crisis_overbought:" + rsi.toFixed(0) };
      if (trend5m === -1 && confidence < 88)           return { confirmed: false, reason: "5m_bear_low_conf" };
    }
    if (isCrash && action === "SELL") {
      if (rsi < 10)                                    return { confirmed: false, reason: "rsi_crisis_oversold:" + rsi.toFixed(0) };
      if (trend5m === 1 && confidence < 88)            return { confirmed: false, reason: "5m_bull_low_conf" };
    }
    if (isBoom && action === "SELL") {
      if (rsi < 20 && !isHighConf)                     return { confirmed: false, reason: "rsi_oversold_boom_sell" };
      if (ema_bear === 0 && confidence < 82)           return { confirmed: false, reason: "no_ema_bear_boom_sell_low_conf" };
    }
    if (isCrash && action === "BUY") {
      if (rsi > 80 && !isHighConf)                     return { confirmed: false, reason: "rsi_overbought_crash_buy" };
      if (ema_bull === 0 && confidence < 82)           return { confirmed: false, reason: "no_ema_bull_crash_buy_low_conf" };
    }
    return { confirmed: true, reason: "" };
  }

  // Normal markets — relaxed thresholds, respect high confidence ML
  if (action === "BUY") {
    if (rsi > 90)                                      return { confirmed: false, reason: "rsi_crisis_overbought:" + rsi.toFixed(0) };
    if (rsi > 82 && !isHighConf)                       return { confirmed: false, reason: "rsi_overbought_low_conf:" + rsi.toFixed(0) };
    if (rsi < 15)                                      return { confirmed: false, reason: "rsi_crisis_oversold:" + rsi.toFixed(0) };
    if (macd < 0 && ema_bull === 0 && confidence < 80) return { confirmed: false, reason: "macd_bear+no_ema_bull_low_conf" };
    if (trend5m === -1 && confidence < 88)             return { confirmed: false, reason: "5m_bear_low_conf" };
    if (bb_pos > 0.98)                                 return { confirmed: false, reason: "bb_crisis_top" };
  } else if (action === "SELL") {
    if (rsi < 10)                                      return { confirmed: false, reason: "rsi_crisis_oversold:" + rsi.toFixed(0) };
    if (rsi < 18 && !isHighConf)                       return { confirmed: false, reason: "rsi_oversold_low_conf:" + rsi.toFixed(0) };
    if (rsi > 90)                                      return { confirmed: false, reason: "rsi_crisis_overbought:" + rsi.toFixed(0) };
    if (macd > 0 && ema_bear === 0 && confidence < 80) return { confirmed: false, reason: "macd_bull+no_ema_bear_low_conf" };
    if (trend5m === 1 && confidence < 88)              return { confirmed: false, reason: "5m_bull_low_conf" };
    if (bb_pos < 0.02)                                 return { confirmed: false, reason: "bb_crisis_bottom" };
  }
  return { confirmed: true, reason: "" };
}

// ─────────────────────────────────────────────
// FETCH CANDLES
// ─────────────────────────────────────────────
// Deriv gateways, the one that answers this account first. ws.derivws.com and
// ws.binaryws.com return 520 for it - verified directly, and the identical list fixed the
// same silent failure in timi-analysis. This mattered more than it looks: every fetcher
// below used to resolve [] on a dead socket, so the caller saw fewer than 60 candles,
// logged "insufficient candles" and moved on. Nine of nine symbols failed that way on
// every three-minute run with no error anywhere. The reason is now logged.
const DERIV_GATEWAYS = [
  "wss://api.derivws.com/trading/v1/options/ws/public",
  "wss://ws.derivws.com/websockets/v3?app_id=1089",
  "wss://ws.binaryws.com/websockets/v3?app_id=1089",
];

// One request across the gateways in order, trying the options-gateway shape
// (underlying_symbol) and then the v3 shape. Returns the first non-error message, or null.
async function derivWs(symbol: string, req: Record<string, unknown>,
                       timeoutMs = 20000): Promise<any | null> {
  const shapes = [{ ...req, ticks_history: symbol, underlying_symbol: symbol },
                  { ...req, ticks_history: symbol }];
  const errs: string[] = [];
  for (const url of DERIV_GATEWAYS) {
    for (const body of shapes) {
      const out: any = await new Promise((resolve) => {
        let ws: WebSocket;
        try { ws = new WebSocket(url); } catch (_) { resolve({ __err: "ctor" }); return; }
        const t = setTimeout(() => { try { ws.close(); } catch (_) {} resolve({ __err: "timeout" }); }, timeoutMs);
        ws.onopen = () => ws.send(JSON.stringify(body));
        ws.onmessage = (e: any) => {
          clearTimeout(t); try { ws.close(); } catch (_) {}
          try {
            const d = JSON.parse(e.data);
            resolve(d.error ? { __err: String(d.error.code || "api_error") } : d);
          } catch (_) { resolve({ __err: "bad_json" }); }
        };
        ws.onerror = () => { clearTimeout(t); try { ws.close(); } catch (_) {} resolve({ __err: "socket" }); };
      });
      if (!out.__err) return out;
      errs.push(`${new URL(url).host}:${out.__err}`);
      // A socket that will not open is the host's problem, not the request shape's.
      if (["socket", "timeout", "ctor"].includes(out.__err)) break;
    }
  }
  console.log(`❌ derivWs ${symbol} ${JSON.stringify(req)} failed: ${errs.join(" | ")}`);
  return null;
}

async function fetchCandles(symbol: string, granularity: number, count: number): Promise<any[]> {
  const d = await derivWs(symbol,
    { adjust_start_time: 1, count, end: "latest", granularity, style: "candles" }, 20000);
  return d?.candles ?? [];
}

// ─────────────────────────────────────────────
// FETCH TICKS — for BOOM/CRASH spike counting
// Returns last N raw ticks (price + time)
// Used to count ticks since last spike event
// ─────────────────────────────────────────────
async function fetchTicks(symbol: string, count: number = 500, end: string | number = "latest"): Promise<any[]> {
  const d = await derivWs(symbol,
    { adjust_start_time: 1, count, end, style: "ticks" }, 25000);
  return d?.history?.prices ?? [];
}

// Also fetch ticks WITH their epoch times — needed to walk windows backward.
async function fetchTicksWithTimes(symbol: string, count: number, end: string | number = "latest"): Promise<{prices:number[], times:number[]}> {
  const d = await derivWs(symbol,
    { adjust_start_time: 1, count, end, style: "ticks" }, 25000);
  return { prices: d?.history?.prices ?? [], times: d?.history?.times ?? [] };
}

// ─────────────────────────────────────────────
// POISSON INTER-SPIKE ARRIVAL TIME MODEL
// ═══════════════════════════════════════════════════════════
// BOOM/CRASH spikes follow a Poisson process with known λ.
// Time between spikes ~ Exponential(λ = 1/avgTicksBetweenSpikes)
//
// P(spike occurs within next n ticks | k ticks elapsed) =
//   1 - e^(-(n / avgTicks))   [memoryless Poisson property]
//
// But we combine with elapsed time for a MORE REFINED estimate:
//   If k ticks have passed without a spike, the conditional
//   probability that spike comes in next n ticks given k elapsed:
//   P = 1 - e^(-n/λ)  (memoryless — same as unconditional)
//
// However: if k >> λ (overdue), we apply an OVERDUES BOOST
// because empirically synthetic RNG tends to "catch up" to
// its defined average — not true randomness but pseudo-RNG.
// Overdue boost: multiply by (1 + min(overdueRatio, 2.0))
// ─────────────────────────────────────────────
const BOOM_CRASH_AVG_TICKS: Record<string, number> = {
  // Real measured values from 5000 tick analysis (June 2026)
  "BOOM500":    489,  "CRASH500":   670,
  "BOOM1000":   795,  "CRASH1000":  718,
  "BOOM300":    300,  "CRASH300":   300,
  "BOOM900":    900,  "CRASH900":   900,
  "BOOM600":    600,  "CRASH600":   600,
};

// ── Adaptive Lambda Cache ─────────────────────────────────────
// Updates spike rate from recent actual spike observations
const _adaptiveLambdaCache: Record<string, {
  avgGap: number; lastUpdated: number; spikeCount: number;
}> = {};

function getAdaptiveLambda(symbol: string, ticks: number[]): number {
  const baseGap = BOOM_CRASH_AVG_TICKS[symbol] || 600;
  const isBoom  = symbol.startsWith("BOOM");

  if (ticks.length < 200) return baseGap;

  // Find actual spikes in recent tick data
  const moves = ticks.slice(1).map((v,i) => v - ticks[i]);
  const avgMove = moves.reduce((s,m) => s+Math.abs(m), 0) / moves.length;
  const spikeThresh = avgMove * 50;

  const spikes: number[] = [];
  for (let i=0; i<moves.length; i++) {
    if (isBoom  && moves[i] > spikeThresh) spikes.push(i);
    if (!isBoom && moves[i] < -spikeThresh) spikes.push(i);
  }

  if (spikes.length < 2) return baseGap;

  // Calculate adaptive average gap from recent spikes
  const gaps = spikes.slice(1).map((s,i) => s - spikes[i]);
  const adaptiveGap = gaps.reduce((a,b) => a+b, 0) / gaps.length;

  // Weighted average: 70% adaptive, 30% historical base
  const blendedGap = adaptiveGap * 0.7 + baseGap * 0.3;

  // Cache it
  _adaptiveLambdaCache[symbol] = {
    avgGap: blendedGap,
    lastUpdated: Date.now(),
    spikeCount: spikes.length,
  };

  return Math.max(50, Math.min(2000, blendedGap));
}

// ── Hawkes Process intensity ───────────────────────────────────
// Self-exciting: each spike increases probability of next spike
// λ(t) = μ + α × Σ exp(-β(t-t_i)) for previous spike times
function hawkesIntensity(
  ticks: number[],
  symbol: string,
  mu=0.001, alpha=0.8, betaDecay=0.5
): number {
  const isBoom = symbol.startsWith("BOOM");
  const moves  = ticks.slice(1).map((v,i) => v - ticks[i]);
  const avgMove = moves.reduce((s,m) => s+Math.abs(m), 0) / moves.length;
  const spikeThresh = avgMove * 50;

  // Find spike times (as tick indices)
  const spikeTimes: number[] = [];
  for (let i=0; i<moves.length; i++) {
    if (isBoom  && moves[i] > spikeThresh) spikeTimes.push(i);
    if (!isBoom && moves[i] < -spikeThresh) spikeTimes.push(i);
  }

  if (spikeTimes.length === 0) return mu;

  // Current time = last tick index
  const T = ticks.length - 1;

  // Hawkes intensity at current time
  // λ(T) = μ + α × Σ exp(-β(T - t_i))
  const excitation = spikeTimes.reduce((sum, ti) =>
    sum + Math.exp(-betaDecay * (T - ti)), 0);

  return mu + alpha * excitation;
}

const SPIKE_LOOKBACK = 3000;   // was 600, which could not see one average gap

// The measured spike hazard, written by research/analysis_checker/boom_entry_exit.py.
// Until that script has run there is no row, and with no row the gates can only log -
// which is the right default, because the belief they encode is exactly what it measures.
type HazardRow = {
  symbol: string; age_bucket: string; p_spike_180: number | null;
  p_spike_498: number | null; n_gaps: number | null; cv: number | null;
  nbu_p: number | null; verdict: string | null;
  mean_spike: number | null; leftover_mean: number | null;
};
const HAZARD_CACHE: { at: number; rows: HazardRow[] } = { at: 0, rows: [] };
const HAZARD_TTL_MS = 30 * 60 * 1000;

async function loadHazard(sb: any): Promise<HazardRow[]> {
  if (Date.now() - HAZARD_CACHE.at < HAZARD_TTL_MS) return HAZARD_CACHE.rows;
  try {
    const { data } = await sb.from("spike_hazard").select("*");
    HAZARD_CACHE.rows = (data || []) as HazardRow[];
    HAZARD_CACHE.at = Date.now();
  } catch (_e) {
    HAZARD_CACHE.rows = [];
    HAZARD_CACHE.at = Date.now();
  }
  return HAZARD_CACHE.rows;
}

// The measured plan table, written by boom_entry_exit.py: win chance, average win,
// average loss and average minutes for each stop and target, in average spikes.
type PlanRow = {
  symbol: string; side: string; stop_spikes: number; target_spikes: number;
  win_chance: number | null; avg_win: number | null; avg_loss: number | null;
  avg_minutes: number | null;
};
const PLAN_CACHE: { at: number; rows: PlanRow[] } = { at: 0, rows: [] };

async function loadPlanTable(sb: any): Promise<PlanRow[]> {
  if (Date.now() - PLAN_CACHE.at < HAZARD_TTL_MS) return PLAN_CACHE.rows;
  try {
    const { data } = await sb.from("boom_plan_table").select("*");
    PLAN_CACHE.rows = (data || []) as PlanRow[];
    PLAN_CACHE.at = Date.now();
  } catch (_e) {
    PLAN_CACHE.rows = [];
    PLAN_CACHE.at = Date.now();
  }
  return PLAN_CACHE.rows;
}

// What this plan is really expected to return, after costs.
//
// winProb is computed as target / (target + stop), which is the formula for a price
// that walks without jumping. It treats every loss as the size of the stop. On Boom a
// spike carries PAST the stop by about one more whole spike, so a SELL that the formula
// calls a 62% winner only breaks even at 72%. Where the plan table has a measured row
// for this stop and target, the real numbers replace the formula.
function expectedAfterSpread(rows: PlanRow[], symbol: string, side: string,
                             stopSpikes: number, targetSpikes: number): {
  win_chance: number; avg_win: number; avg_loss: number; expected: number;
  source: string } | null {
  // boom_plan_table rows are in AVERAGE SPIKES and already AFTER the spread: the
  // research script charges the round trip inside each simulated trade. So nothing is
  // subtracted here - doing it again would count the spread twice. avg_loss is negative.
  const mine = rows.filter(r => symKey(r.symbol) === symKey(symbol) && r.side === side);
  if (mine.length === 0) return null;
  let best: PlanRow | null = null;
  let bestD = Infinity;
  for (const r of mine) {
    const d = Math.abs(r.stop_spikes - stopSpikes) + Math.abs(r.target_spikes - targetSpikes);
    if (d < bestD) { bestD = d; best = r; }
  }
  // A plan far outside the measured grid has no honest row to borrow from.
  if (!best || best.win_chance === null || bestD > 0.5) return null;
  const w = best.win_chance;
  const aw = best.avg_win ?? 0;
  const al = best.avg_loss ?? 0;
  return { win_chance: w, avg_win: aw, avg_loss: al,
           expected: w * aw + (1 - w) * al, source: "boom_plan_table" };
}

// "BOOM500", "Boom 500 Index" and "boom500" all name the same instrument. The research
// script and the scan use different names, so every table lookup compares through this.
function symKey(s: string): string {
  return String(s || "").toUpperCase().replace(/INDEX/g, "").replace(/[^A-Z0-9]/g, "");
}

function ageBucketName(ticksSinceSpike: number): string {
  if (ticksSinceSpike < 100) return "0-100";
  if (ticksSinceSpike < 250) return "100-250";
  if (ticksSinceSpike < 400) return "250-400";
  return "400-plus";
}

// The chance of a spike over this plan's hold, for this age, as measured. Returns null
// when the research has not run or did not find memory, and null means "do not gate".
function measuredSpikeChance(rows: HazardRow[], symbol: string,
                             ticksSinceSpike: number | null,
                             holdTicks: number): number | null {
  if (ticksSinceSpike === null) return null;
  const mine = rows.filter(r => symKey(r.symbol) === symKey(symbol));
  if (mine.length === 0) return null;
  if (!mine.some(r => r.verdict === "rising")) return null;
  const row = mine.find(r => r.age_bucket === ageBucketName(ticksSinceSpike));
  if (!row) return null;
  const v = holdTicks >= 340 ? row.p_spike_498 : row.p_spike_180;
  return typeof v === "number" && isFinite(v) ? v : null;
}

// Ticks since the last spike, or null when none was found in the window.
//
// Two changes. The window was 600 ticks against an average gap of 489, so about three
// scans in ten contained no spike at all - and the old version then returned
// ticks.length, which the gates read as "very overdue". Every one of those scans
// blocked a SELL and passed a BUY on the strength of not having looked far enough back.
// It now returns null, and null is NOT overdue; it is unknown.
//
// The threshold is the MEDIAN absolute move rather than the mean, times 5 rather than
// 8, which is the rule the exit manager already uses. The mean is dragged up by the
// very spikes being looked for, so a mean-based threshold rises after a big spike and
// misses the next smaller one.
function detectLastSpike(ticks: number[], isBoom: boolean): number | null {
  if (ticks.length < 20) return null;

  const win = ticks.slice(-SPIKE_LOOKBACK);
  const diffs = win.slice(1).map((t, i) => t - win[i]);
  if (diffs.length < 10) return null;

  const absSorted = diffs.map(Math.abs).sort((a, b) => a - b);
  const mid = absSorted.length >> 1;
  const median = absSorted.length % 2
    ? absSorted[mid]
    : 0.5 * (absSorted[mid - 1] + absSorted[mid]);
  if (!(median > 0)) return null;
  const spikeThreshold = median * 5;

  for (let i = diffs.length - 1; i >= 0; i--) {
    const isSpikeMove = isBoom ? diffs[i] > spikeThreshold : diffs[i] < -spikeThreshold;
    if (isSpikeMove) return diffs.length - i;
  }
  return null;                     // age unknown, which is not the same as overdue
}

function poissonSpikeProbability(
  symbol: string,
  ticksSinceLastSpike: number | null,
  lookAheadTicks: number = 50
): { probability: number; overdue: boolean; overdueRatio: number | null; verdict: string } {
  const avgTicks = BOOM_CRASH_AVG_TICKS[symbol] || 1000;

  // The memoryless chance, and nothing on top of it.
  //
  // The old version multiplied this by up to 3x when the spike looked overdue, on the
  // belief that the generator "catches up to its average". That belief has never been
  // tested on enough data to tell it from luck: the reading it came from was about 20
  // spike gaps, and 20 gaps from a clock with no memory at all land anywhere from 0.67
  // to 1.26 on the same measure. The boost is gone. When the research script settles
  // the question on 200+ gaps, the measured chance by age comes from spike_hazard,
  // where it can be read rather than assumed.
  const probability = 1 - Math.exp(-lookAheadTicks / avgTicks);

  const overdueRatio = ticksSinceLastSpike === null
    ? null
    : ticksSinceLastSpike / avgTicks;
  const overdue = overdueRatio !== null && overdueRatio > 0.85;

  // The 8% floor is kept for the log only. On BOOM500 the memoryless chance over 50
  // ticks is 9.7%, above the floor, so this gate could never block a Boom 500 signal -
  // it has been dead code acting as a safety rail.
  const minThreshold = 0.08;
  const verdict = ticksSinceLastSpike === null
    ? `spike_age=unknown (no spike within ${SPIKE_LOOKBACK} ticks) spike_prob=${(probability*100).toFixed(1)}%`
    : probability >= minThreshold
      ? `spike_prob=${(probability*100).toFixed(1)}% (ratio:${overdueRatio!.toFixed(2)}, no boost)`
      : `spike_prob=${(probability*100).toFixed(1)}% below ${minThreshold} (logged only, never blocks)`;

  return { probability, overdue, overdueRatio, verdict };
}

// ─────────────────────────────────────────────
// BOOM BUY BAN
// Decision of 2026-12-27: TIMI does not take BUY on a Boom index.
// A Boom spikes UP. So on a BUY the spike gaps the trade into profit and
// the grind between spikes bleeds it; on a SELL the grind earns and the
// spike gaps through the stop. Banning BUY therefore leaves only the
// exposed side. That is a deliberate choice, not a measured one.
// Flip it from bot_config without a redeploy:
//   update bot_config set boom_ban_buy = false where active = true;
// Defaults to BANNED when the column is absent or null, so the ban holds
// even before the column exists.
function boomBuyBanned(symbol: string, action: string, cfg: unknown): boolean {
  if (!String(symbol || "").toUpperCase().startsWith("BOOM")) return false;
  if (String(action || "").toUpperCase() !== "BUY") return false;
  const v = (cfg as Record<string, unknown> | null | undefined)?.boom_ban_buy;
  return (v === undefined || v === null) ? true : Boolean(v);
}

// ─────────────────────────────────────────────
// TOPOLOGICAL PRE-SPIKE PATTERN DETECTOR
// (Persistent Homology proxy — no external lib needed)
// ═══════════════════════════════════════════════════════════
// Before BOOM/CRASH spikes, price action shows a characteristic
// pattern called "pre-spike compression":
//   1. Price range narrows significantly (volatility contracts)
//   2. Directional momentum → zero (price going sideways)
//   3. Number of direction reversals spikes (choppy micro-oscillation)
//   4. THEN the spike fires
//
// This pattern is captured by the β₁ Betti number proxy:
// β₁ = number of "loops" = number of direction changes in window
// High β₁ + low range = compressed, ready to spike
//
// We also compute the "compression score" = how much range has
// narrowed relative to the longer-term average
// ─────────────────────────────────────────────
function topologicalPreSpikeScore(ticks: number[], window: number = 30): {
  compressionScore: number;  // 0-1, higher = more compressed
  bettiProxy: number;        // direction reversals (higher = more choppy)
  preSpikePattern: boolean;  // true = classic pre-spike setup detected
  details: string;
} {
  if (ticks.length < window * 2) {
    return { compressionScore: 0, bettiProxy: 0, preSpikePattern: false, details: "insufficient_ticks" };
  }

  const recent   = ticks.slice(-window);
  const baseline = ticks.slice(-window * 2, -window);

  // Range compression: recent range vs baseline range
  const recentRange   = Math.max(...recent)   - Math.min(...recent);
  const baselineRange = Math.max(...baseline) - Math.min(...baseline);
  const compressionScore = baselineRange > 0
    ? Math.max(0, 1 - recentRange / baselineRange)
    : 0;

  // Betti β₁ proxy: count direction reversals in recent window
  const diffs = recent.slice(1).map((t, i) => t - recent[i]);
  let reversals = 0;
  for (let i = 1; i < diffs.length; i++) {
    if ((diffs[i] > 0 && diffs[i-1] < 0) || (diffs[i] < 0 && diffs[i-1] > 0)) {
      reversals++;
    }
  }
  const bettiProxy = reversals / (window - 1); // normalize 0-1

  // Pre-spike pattern: compressed range + high choppiness + slowing momentum
  // This is the topological "loop" before the spike fires
  const netMove = Math.abs(recent[recent.length-1] - recent[0]);
  const momentumDecaying = netMove < recentRange * 0.3; // net move < 30% of range

  const preSpikePattern =
    compressionScore > 0.35 &&   // range compressed > 35%
    bettiProxy > 0.45 &&          // lots of direction changes (choppy)
    momentumDecaying;             // price going nowhere (coiling)

  const details = `compress=${(compressionScore*100).toFixed(0)}% betti=${bettiProxy.toFixed(2)} momentum_decay=${momentumDecaying}`;

  return { compressionScore, bettiProxy, preSpikePattern, details };
}

// ═══════════════════════════════════════════════════════════════
// ICT SMART MONEY CONCEPTS ENGINE
// Institutional-grade forex signal generation
// Based on: FVG, Order Blocks, Liquidity Sweeps, BOS/CHoCH
// ═══════════════════════════════════════════════════════════════

// ── Kill Zones: Only trade during high-liquidity sessions ──
// London Open: 07:00-09:00 UTC (most volatile, institutional entry)
// NY Open: 13:00-15:00 UTC (second major session)
// London Close: 15:00-17:00 UTC (liquidity grab before close)
function isKillZone(): { active: boolean; zone: string } {
  const h = new Date().getUTCHours();
  const m = new Date().getUTCMinutes();
  const t = h + m/60;
  if (t >= 8.0  && t < 12.0) return { active: true,  zone: "London_Open" };
  if (t >= 13.0 && t < 17.0) return { active: true,  zone: "NY_Open" };
  if (t >= 15.0 && t < 17.0) return { active: true,  zone: "London_Close" };
  return { active: false, zone: "Dead_Zone" };
}

// ── Fair Value Gap (FVG) Detection ──
// A bullish FVG: candle[i-2].high < candle[i].low (gap between wicks)
// Price leaving an inefficiency — market will return to fill it
// We enter when price RETURNS to the FVG zone (high probability)

// ── Judas Swing Detection ─────────────────────────────────────
// ICT: At session open price makes fake move to trap retail
// then reverses strongly in true direction
// Pattern: strong move in one direction in first 15min of session
// followed by reversal candle closing beyond 50% of fake move
function detectJudasSwing(candles: any[], sessionOpenIdx: number = 0): {
  detected: boolean; fakeDirection: string; trueDirection: string; sweepSize: number;
} {
  if (candles.length < 10) return { detected:false, fakeDirection:"", trueDirection:"", sweepSize:0 };
  const recent = candles.slice(-8);
  const opens  = recent.map((c: any) => parseFloat(c.open));
  const closes = recent.map((c: any) => parseFloat(c.close));
  const highs  = recent.map((c: any) => parseFloat(c.high));
  const lows   = recent.map((c: any) => parseFloat(c.low));
  // First 3 candles make strong move
  const firstMove = closes[2] - opens[0];
  const moveRange = Math.max(...highs.slice(0,4)) - Math.min(...lows.slice(0,4));
  if (moveRange === 0) return { detected:false, fakeDirection:"", trueDirection:"", sweepSize:0 };
  // Reversal in last 3 candles — more than 50% retracement
  const lastMove = closes[7] - closes[3];
  const isReversal = Math.abs(lastMove) > Math.abs(firstMove) * 0.6;
  const opposite   = (firstMove > 0 && lastMove < 0) || (firstMove < 0 && lastMove > 0);
  if (!isReversal || !opposite) return { detected:false, fakeDirection:"", trueDirection:"", sweepSize:0 };
  const fakeDir  = firstMove > 0 ? "BUY"  : "SELL";
  const trueDir  = lastMove  > 0 ? "BUY"  : "SELL";
  return { detected:true, fakeDirection:fakeDir, trueDirection:trueDir, sweepSize:Math.abs(firstMove) };
}

function detectFVG(candles: any[]): {
  bullish: Array<{top: number; bottom: number; index: number}>;
  bearish: Array<{top: number; bottom: number; index: number}>;
} {
  const bullishFVGs: Array<{top: number; bottom: number; index: number}> = [];
  const bearishFVGs: Array<{top: number; bottom: number; index: number}> = [];
  
  for (let i = 2; i < candles.length; i++) {
    const h0 = parseFloat(candles[i-2].high);
    const l0 = parseFloat(candles[i-2].low);
    const h2 = parseFloat(candles[i].high);
    const l2 = parseFloat(candles[i].low);
    
    // Bullish FVG: previous candle high < current candle low
    if (h0 < l2) {
      bullishFVGs.push({ bottom: h0, top: l2, index: i });
    }
    // Bearish FVG: previous candle low > current candle high
    if (l0 > h2) {
      bearishFVGs.push({ bottom: h2, top: l0, index: i });
    }
  }
  return { bullish: bullishFVGs.slice(-5), bearish: bearishFVGs.slice(-5) };
}

// ── Order Block Detection ──
// Bullish OB: Last bearish candle before a significant bullish move
// Bearish OB: Last bullish candle before a significant bearish move
// Price returning to OB = institutional re-entry = high probability
function detectOrderBlocks(candles: any[], atr: number): {
  bullish: Array<{high: number; low: number; index: number}>;
  bearish: Array<{high: number; low: number; index: number}>;
} {
  const bullishOBs: Array<{high: number; low: number; index: number}> = [];
  const bearishOBs: Array<{high: number; low: number; index: number}> = [];
  const threshold = atr * 1.5; // significant move = 1.5× ATR

  for (let i = 1; i < candles.length - 3; i++) {
    const c = candles[i];
    const open = parseFloat(c.open), close = parseFloat(c.close);
    const high = parseFloat(c.high), low = parseFloat(c.low);
    
    // Check if next 3 candles make a significant move
    const nextHigh = Math.max(...candles.slice(i+1, i+4).map((x: any) => parseFloat(x.high)));
    const nextLow  = Math.min(...candles.slice(i+1, i+4).map((x: any) => parseFloat(x.low)));
    
    // Bullish OB: bearish candle followed by significant bullish move
    if (close < open && nextHigh - high > threshold) {
      bullishOBs.push({ high, low, index: i });
    }
    // Bearish OB: bullish candle followed by significant bearish move
    if (close > open && low - nextLow > threshold) {
      bearishOBs.push({ high, low, index: i });
    }
  }
  return { bullish: bullishOBs.slice(-3), bearish: bearishOBs.slice(-3) };
}

// ── Liquidity Sweep Detection ──
// Price spikes through a previous high/low then immediately reverses
// This is institutions hunting retail stop losses before the real move
function detectLiquiditySweep(candles: any[], lookback: number = 20): {
  sweptHigh: boolean; sweptLow: boolean;
  prevHigh: number; prevLow: number;
  direction: string;
} {
  if (candles.length < lookback + 3) 
    return { sweptHigh: false, sweptLow: false, prevHigh: 0, prevLow: 0, direction: "none" };
  
  const recent   = candles.slice(-lookback-3, -3);
  const lastThree = candles.slice(-3);
  
  const prevHigh = Math.max(...recent.map((c: any) => parseFloat(c.high)));
  const prevLow  = Math.min(...recent.map((c: any) => parseFloat(c.low)));
  
  const currentHigh = Math.max(...lastThree.map((c: any) => parseFloat(c.high)));
  const currentLow  = Math.min(...lastThree.map((c: any) => parseFloat(c.low)));
  const currentClose = parseFloat(lastThree[lastThree.length-1].close);
  
  // Swept high: price went above prevHigh but closed back below it
  const sweptHigh = currentHigh > prevHigh && currentClose < prevHigh;
  // Swept low: price went below prevLow but closed back above it
  const sweptLow  = currentLow < prevLow && currentClose > prevLow;
  
  let direction = "none";
  if (sweptHigh) direction = "SELL"; // swept high = bearish reversal coming
  if (sweptLow)  direction = "BUY";  // swept low = bullish reversal coming
  
  return { sweptHigh, sweptLow, prevHigh, prevLow, direction };
}

// ── Break of Structure (BOS) + Change of Character (CHoCH) ──
// BOS: price breaks previous high (bullish) or low (bearish) = trend continuation
// CHoCH: after a downtrend, price breaks a recent high = trend reversal signal
function detectStructure(candles: any[]): {
  trend: string;        // "bullish" | "bearish" | "ranging"
  bos: boolean;         // break of structure confirmed
  choch: boolean;       // change of character (potential reversal)
  strength: number;     // 0-1 trend strength
} {
  if (candles.length < 30) 
    return { trend: "ranging", bos: false, choch: false, strength: 0 };
  
  const closes = candles.map((c: any) => parseFloat(c.close));
  const highs  = candles.map((c: any) => parseFloat(c.high));
  const lows   = candles.map((c: any) => parseFloat(c.low));
  
  // Find swing highs and lows (simplified: local max/min over 5 candles)
  const swingHighs: number[] = [];
  const swingLows:  number[] = [];
  
  for (let i = 5; i < candles.length - 5; i++) {
    const windowHighs = highs.slice(i-5, i+5);
    const windowLows  = lows.slice(i-5, i+5);
    if (highs[i] === Math.max(...windowHighs)) swingHighs.push(highs[i]);
    if (lows[i]  === Math.min(...windowLows))  swingLows.push(lows[i]);
  }
  
  if (swingHighs.length < 2 || swingLows.length < 2) 
    return { trend: "ranging", bos: false, choch: false, strength: 0.5 };
  
  const lastH = swingHighs[swingHighs.length-1];
  const prevH = swingHighs[swingHighs.length-2];
  const lastL = swingLows[swingLows.length-1];
  const prevL = swingLows[swingLows.length-2];
  
  const currentPrice = closes[closes.length-1];
  
  // BOS bullish: higher high + higher low
  const bosBullish = lastH > prevH && lastL > prevL;
  // BOS bearish: lower high + lower low
  const bosBearish = lastH < prevH && lastL < prevL;
  
  // CHoCH: was bearish (lower lows) but now broke above previous swing high
  const choch = bosBearish && currentPrice > prevH;
  
  const trend    = bosBullish ? "bullish" : bosBearish ? "bearish" : "ranging";
  const bos      = bosBullish || bosBearish;
  const strength = bos ? Math.abs(lastH - prevH) / (Math.abs(lastH - lastL) + 1e-10) : 0.5;
  
  return { trend, bos, choch, strength: Math.min(strength, 1) };
}

// ── MASTER ICT SIGNAL ENGINE ──
// Combines all 4 concepts for high-probability forex entries
// Only fires when multiple concepts align (confluence)
function ictForexSignal(candles1m: any[], candles5m: any[], symbol: string): {
  action: string; confidence: number; reason: string; atr: number;
} | null {
  if (candles1m.length < 50) return null;
  
  // Kill zone check — only trade during high liquidity periods
  const kz = isKillZone();
  if (!kz.active) return null;

  // Route to correct strategy based on pair type
  const fxStrategy = FOREX_STRATEGY[symbol] || "trend";
  const closes_fx  = candles1m.map((c: any) => parseFloat(c.close));
  const price_fx   = closes_fx[closes_fx.length - 1];

  // ── Mean Reversion path (Gold, Silver, JPY) ──────────────────
  if (fxStrategy === "revert") {
    const rsiThresh = FOREX_RSI_THRESH[symbol] || 30;
    const rsiFx = (() => {
      const n=14; if(closes_fx.length<n+1) return 50;
      const d=closes_fx.slice(-n-1).map((v,i,a)=>i?v-a[i-1]:0).slice(1);
      const g=d.reduce((s,v)=>s+Math.max(0,v),0)/n;
      const l=d.reduce((s,v)=>s+Math.max(0,-v),0)/n;
      return l>0?100-100/(1+g/l):50;
    })();
    // Confidence scales with how extreme RSI is
    const rsiConf = rsiFx < rsiThresh*0.7 || rsiFx > 100-rsiThresh*0.7 ? 88 : 80;
    if (rsiFx <= rsiThresh)        return { action:"BUY",  confidence:rsiConf, reason:`RSI_revert=${rsiFx.toFixed(1)}<${rsiThresh}`, atr:calcATR(candles1m,14) };
    if (rsiFx >= (100-rsiThresh))  return { action:"SELL", confidence:rsiConf, reason:`RSI_revert=${rsiFx.toFixed(1)}>${100-rsiThresh}`, atr:calcATR(candles1m,14) };
    return null;
  }

  // Judas Swing check — detect fake session open move
  const judas = detectJudasSwing(candles1m.slice(-20));
  if (judas.detected) {
    // Judas confirms the TRUE direction — use it
    console.log(`📍 Judas Swing: fake=${judas.fakeDirection} true=${judas.trueDirection} sweep=${judas.sweepSize.toFixed(5)}`);
  }
  
  const closes = candles1m.map((c: any) => parseFloat(c.close));
  const price  = closes[closes.length-1];
  const atr    = calcATR(candles1m, 14);
  const atrPct = atr / price;
  
  // Skip extreme volatility (news events)
  if (atrPct > 0.005) return null;
  
  // Get 5m structure for bias
  const structure5m = detectStructure(candles5m.length > 30 ? candles5m : candles1m.slice(-100));
  
  // Get ICT signals
  const fvgs      = detectFVG(candles1m.slice(-30));
  const obs       = detectOrderBlocks(candles1m.slice(-50), atr);
  const sweep     = detectLiquiditySweep(candles1m, 20);
  
  let bullScore = 0, bearScore = 0;
  const reasons: string[] = [];
  
  // ── Score 1: Market Structure ──
  if (structure5m.trend === "bullish" && structure5m.bos) {
    bullScore += 3; reasons.push("BOS_bullish");
  }
  if (structure5m.trend === "bearish" && structure5m.bos) {
    bearScore += 3; reasons.push("BOS_bearish");
  }
  if (structure5m.choch) {
    // CHoCH = potential reversal — trade opposite to previous trend
    if (structure5m.trend === "bearish") { bullScore += 2; reasons.push("CHoCH_bull"); }
    else { bearScore += 2; reasons.push("CHoCH_bear"); }
  }
  
  // ── Score 2: Liquidity Sweep ──
  if (sweep.sweptLow && sweep.direction === "BUY") {
    bullScore += 4; reasons.push(`LiqSweep_low@${sweep.prevLow.toFixed(5)}`);
  }
  if (sweep.sweptHigh && sweep.direction === "SELL") {
    bearScore += 4; reasons.push(`LiqSweep_high@${sweep.prevHigh.toFixed(5)}`);
  }
  
  // ── Score 3: Price in FVG zone ──
  for (const fvg of fvgs.bullish) {
    if (price >= fvg.bottom && price <= fvg.top) {
      bullScore += 3; reasons.push(`BullFVG@${fvg.bottom.toFixed(5)}`); break;
    }
  }
  for (const fvg of fvgs.bearish) {
    if (price >= fvg.bottom && price <= fvg.top) {
      bearScore += 3; reasons.push(`BearFVG@${fvg.top.toFixed(5)}`); break;
    }
  }
  
  // ── Score 4: Price at Order Block ──
  for (const ob of obs.bullish) {
    if (price >= ob.low && price <= ob.high + atr * 0.3) {
      bullScore += 3; reasons.push(`BullOB@${ob.low.toFixed(5)}`); break;
    }
  }
  for (const ob of obs.bearish) {
    if (price >= ob.low - atr * 0.3 && price <= ob.high) {
      bearScore += 3; reasons.push(`BearOB@${ob.high.toFixed(5)}`); break;
    }
  }
  
  // ── Score 5: Kill Zone bonus ──
  if (kz.zone === "London_Open") {
    bullScore += 1; bearScore += 1; // equal weight — most volatile
    reasons.push("London_Open_KZ");
  }
  
  // Require minimum confluence score of 6 to trade
  const maxScore = Math.max(bullScore, bearScore);
  if (maxScore < 6) return null;
  
  // Must clearly favor one direction
  if (Math.abs(bullScore - bearScore) < 3) return null;
  
  const action = bullScore > bearScore ? "BUY" : "SELL";
  
  // Confidence based on score (6=70%, 8=80%, 10+=92%)
  const confidence = Math.min(92, 60 + maxScore * 4);
  
  return {
    action,
    confidence,
    reason: `ICT[${kz.zone}]: ${reasons.join("+")}`,
    atr
  };
}

// ═══════════════════════════════════════════════════════════════
// ADVANCED MATHEMATICS ENGINE v2
// ═══════════════════════════════════════════════════════════════

// ── Order Flow Imbalance (OFI) ──
// Proxy from candle direction ratio (no tick data needed)
// OFI > 0.65 = strong buying pressure
// OFI < 0.35 = strong selling pressure
// Used as confirmation for ICT signals
function calcOFI(candles: any[], window: number = 20): number {
  const recent = candles.slice(-window);
  let upCandles = 0;
  for (const c of recent) {
    if (parseFloat(c.close) > parseFloat(c.open)) upCandles++;
  }
  return upCandles / window; // 0-1
}

// ── Rough Volatility Regime (Hurst Exponent) ──
// H < 0.45 = mean-reverting (rough) → use FVG/OB strategy
// H > 0.55 = trending (smooth)     → use BOS/momentum strategy
// H = 0.45-0.55 = random walk      → avoid trading
function calcHurstFast(closes: number[], window: number = 40): number {
  if (closes.length < window) return 0.5;
  const prices = closes.slice(-window);
  const returns = prices.slice(1).map((p, i) => Math.log(p / (prices[i] + 1e-10)));
  
  // R/S analysis (fast version with 2 scales)
  const scale1 = Math.floor(window / 4);
  const scale2 = Math.floor(window / 2);
  
  function rsAtScale(data: number[], s: number): number {
    const chunks = Math.floor(data.length / s);
    if (chunks < 1) return 1;
    let rsSum = 0;
    for (let i = 0; i < chunks; i++) {
      const chunk = data.slice(i * s, (i + 1) * s);
      const mean  = chunk.reduce((a, b) => a + b, 0) / chunk.length;
      const dev   = chunk.map((_, j) => chunk.slice(0, j + 1).reduce((a, b) => a + b, 0) - mean * (j + 1));
      const R     = Math.max(...dev) - Math.min(...dev);
      const S     = Math.sqrt(chunk.reduce((a, b) => a + Math.pow(b - mean, 2), 0) / chunk.length) + 1e-10;
      rsSum += R / S;
    }
    return rsSum / chunks;
  }
  
  const rs1 = rsAtScale(returns, scale1);
  const rs2 = rsAtScale(returns, scale2);
  if (rs1 <= 0 || rs2 <= 0) return 0.5;
  
  const H = Math.log(rs2 / rs1) / Math.log(scale2 / scale1);
  return Math.max(0.1, Math.min(0.9, H));
}

// ── Regime-Adaptive Strategy Selector ──
// Uses Hurst + HMM regime to choose the RIGHT strategy
// This is the key upgrade — one strategy doesn't fit all regimes
function getAdaptiveStrategy(hurst: number, hmm: string, ofi: number): {
  strategy: string;
  confidence_boost: number;
  description: string;
} {
  // Trending + smooth (H > 0.55) → follow the trend
  if (hurst > 0.55 && (hmm === "Uptrend" || hmm === "Downtrend")) {
    return {
      strategy: "trend_follow",
      confidence_boost: 8,
      description: `Trending regime H=${hurst.toFixed(2)} → momentum`
    };
  }
  // Rough + ranging (H < 0.45) → mean reversion
  if (hurst < 0.45 && hmm === "Ranging") {
    return {
      strategy: "mean_revert",
      confidence_boost: 6,
      description: `Rough regime H=${hurst.toFixed(2)} → mean reversion`
    };
  }
  // High volatility → reduce confidence
  if (hmm === "HighVolatility") {
    return {
      strategy: "reduce",
      confidence_boost: -10,
      description: `High vol regime → reduced confidence`
    };
  }
  // Random walk zone (H = 0.45-0.55) → skip
  if (hurst >= 0.45 && hurst <= 0.55 && hmm === "Ranging") {
    return {
      strategy: "skip",
      confidence_boost: -20,
      description: `Random walk H=${hurst.toFixed(2)} → skip`
    };
  }
  return { strategy: "normal", confidence_boost: 0, description: "Standard regime" };
}

function getTradingSession(): { active: boolean; name: string } {
  const h = new Date().getUTCHours();
  // London: 8am-5pm UTC (peak liquidity 8am-12pm)
  // New York: 1pm-9pm UTC
  // Overlap: 1pm-5pm UTC (highest liquidity — both sessions active)
  // Pre-London 7-8am: weak session, skip
  if (h >= 8  && h < 13) return { active: true,  name: "London" };
  if (h >= 13 && h < 17) return { active: true,  name: "LondonNY_Overlap" };
  if (h >= 17 && h < 21) return { active: true,  name: "NewYork" };
  return { active: false, name: "OffHours" };
}

// ─────────────────────────────────────────────
// PLACE TRADE
// ─────────────────────────────────────────────

// ════════════════════════════════════════════════════════════════
// NEW DERIV API (2025) — REST + OTP WebSocket flow
// Old { authorize: token } no longer works with pat_ tokens
// New flow: REST call with PAT → get OTP WS URL → connect directly
// ════════════════════════════════════════════════════════════════
const DERIV_API_BASE = "https://api.derivws.com";

// ════════════════════════════════════════════════════════════════════════
// TRAILING STOP MANAGER — for validated spike edges (BOOM/CRASH/frxXAUUSD)
// ════════════════════════════════════════════════════════════════════════
// These 3 edges were validated with a TRAILING exit (6/6 and 5/6 robust):
// let the winner run, ratchet the stop behind the best price. The engine
// can't move a stop continuously, but it CAN poll each cycle and send a
// fresh contract_update to tighten the stop. Called once per daily_run.
//
// Logic per open spike position:
//   • once price has moved +trailStart ATR in favor, set stop to
//     (best price − trailDist ATR), but only ever TIGHTEN, never loosen.
//   • BOOM positions are BUY (trail below), CRASH are SELL (trail above).
//
// Self-contained: own WS, own auth, mirrors placeTrade's connection pattern.
// Touches NOTHING in the trade-opening path — only manages already-open stops.
async function trailOpenPositions(token: string, atrBySymbol: Record<string, number>): Promise<any[]> {
  const TRAIL_SYMBOLS = ["BOOM1000","CRASH1000","frxXAUUSD"];
  const TRAIL_START = 1.5;   // start trailing after +1.5 ATR favorable
  const TRAIL_DIST  = 1.0;   // trail 1 ATR behind best price
  const updates: any[] = [];

  return new Promise((resolve) => {
    const ws = new WebSocket("wss://ws.derivws.com/websockets/v3?app_id=1089");
    const timeout = setTimeout(() => { try{ws.close();}catch(_){} resolve(updates); }, 25000);
    let openContracts: any[] = [];

    ws.onopen = () => ws.send(JSON.stringify({ authorize: token }));
    ws.onmessage = async (e: any) => {
      const d = JSON.parse(e.data);
      if (d.error) { clearTimeout(timeout); try{ws.close();}catch(_){} resolve(updates); return; }

      if (d.authorize) {
        // request all open positions
        ws.send(JSON.stringify({ portfolio: 1 }));
      }

      if (d.portfolio) {
        const contracts = (d.portfolio.contracts || []).filter((c: any) =>
          TRAIL_SYMBOLS.some(s => (c.symbol || "").includes(s) || (c.shortcode || "").includes(s))
        );
        if (contracts.length === 0) { clearTimeout(timeout); ws.close(); resolve(updates); return; }
        openContracts = contracts;
        // for each, fetch live details (current spot, entry)
        for (const c of contracts) {
          ws.send(JSON.stringify({ proposal_open_contract: 1, contract_id: c.contract_id }));
        }
      }

      if (d.proposal_open_contract) {
        const poc = d.proposal_open_contract;
        const sym = TRAIL_SYMBOLS.find(s => (poc.underlying || poc.symbol || "").includes(s)
                    || (poc.shortcode || "").includes(s));
        if (sym && poc.contract_id) {
          const isBuy   = poc.shortcode?.includes("MULTUP") || sym.startsWith("BOOM");
          const isSell  = poc.shortcode?.includes("MULTDOWN") || sym.startsWith("CRASH");
          const entry   = parseFloat(poc.entry_spot || poc.buy_price || "0");
          const spot    = parseFloat(poc.current_spot || "0");
          const atr     = atrBySymbol[sym] || (entry * 0.002);
          if (entry && spot && atr) {
            const favMove = isBuy ? (spot - entry) : (entry - spot);
            if (favMove >= TRAIL_START * atr) {
              // new stop = best (current) price trailed by TRAIL_DIST ATR
              const newStop = isBuy ? (spot - TRAIL_DIST * atr) : (spot + TRAIL_DIST * atr);
              // only tighten: for BUY a higher stop is tighter; for SELL a lower stop is tighter
              const cur = parseFloat(poc.limit_order?.stop_loss?.order_amount || "0");
              const tighten = isBuy ? (!cur || newStop > cur) : (!cur || newStop < cur);
              if (tighten) {
                ws.send(JSON.stringify({ contract_update: 1, contract_id: poc.contract_id,
                  limit_order: { stop_loss: parseFloat(newStop.toFixed(5)) } }));
                updates.push({ symbol: sym, contract_id: poc.contract_id, newStop: +newStop.toFixed(5), favMove: +favMove.toFixed(5) });
              }
            }
          }
        }
        // once we've processed as many POCs as contracts, finish shortly after
        if (updates.length >= 0 && openContracts.length > 0) {
          setTimeout(() => { try{ws.close();}catch(_){} clearTimeout(timeout); resolve(updates); }, 3000);
        }
      }
    };
    ws.onerror = () => { clearTimeout(timeout); resolve(updates); };
  });
}

const DERIV_APP_ID   = Deno.env.get("DERIV_APP_ID") || "33xokz5qd9oF7SmLaom7n";

// Cache account IDs per token (avoid repeated lookups)
const _derivAccountCache: Record<string, { real: string; demo: string; ts: number }> = {};

// Get account IDs (real + demo) for a PAT token
async function getDerivAccounts(token: string): Promise<{ real: string; demo: string } | null> {
  // Use cache if fresh (5 min)
  const cached = _derivAccountCache[token];
  if (cached && Date.now() - cached.ts < 300000) {
    return { real: cached.real, demo: cached.demo };
  }
  try {
    const resp = await fetch(`${DERIV_API_BASE}/trading/v1/options/accounts`, {
      method: "GET",
      headers: {
        "Authorization": `Bearer ${token}`,
        "Deriv-App-ID": DERIV_APP_ID,
        "Content-Type": "application/json",
      },
    });
    if (!resp.ok) {
      console.log(`❌ getDerivAccounts HTTP ${resp.status}`);
      return null;
    }
    const data = await resp.json();
    const accounts = data.data || [];
    let real = "", demo = "";
    for (const a of accounts) {
      if (a.account_type === "real" && !real) real = a.account_id;
      if (a.account_type === "demo" && !demo) demo = a.account_id;
    }
    _derivAccountCache[token] = { real, demo, ts: Date.now() };
    console.log(`✅ Deriv accounts: real=${real} demo=${demo}`);
    return { real, demo };
  } catch (e) {
    console.log(`❌ getDerivAccounts error: ${e}`);
    return null;
  }
}

// Get an authenticated WebSocket URL via OTP for a given account
async function getDerivWsUrl(token: string, accountId: string): Promise<string | null> {
  try {
    const resp = await fetch(
      `${DERIV_API_BASE}/trading/v1/options/accounts/${accountId}/otp`,
      {
        method: "POST",
        headers: {
          "Authorization": `Bearer ${token}`,
          "Deriv-App-ID": DERIV_APP_ID,
          "Content-Type": "application/json",
        },
      },
    );
    if (!resp.ok) {
      console.log(`❌ getDerivWsUrl HTTP ${resp.status} for ${accountId}`);
      return null;
    }
    const data = await resp.json();
    return data.data?.url || null;
  } catch (e) {
    console.log(`❌ getDerivWsUrl error: ${e}`);
    return null;
  }
}

// Resolve the authenticated WS URL for trading (real account by default)
// useDemo=true routes to demo account for testing
// Which Deriv account every trade and every reconciliation lookup runs against.
//
// One PAT covers both the real and the demo account - Deriv's /accounts endpoint returns
// them side by side with an account_type of "real" or "demo", so there is no separate demo
// token to swap in. The account is chosen in code, and it was chosen as "real" at every
// call site. This is now a single switch, and it fails SAFE: only the literal string
// "false" selects the real account. Unset, misspelt, empty - all of those route to demo,
// because the cost of this defaulting the wrong way is real money and the cost of the
// other direction is a demo trade.
function useDemoAccount(): boolean {
  return (Deno.env.get("TIMI_USE_DEMO") ?? "true").trim().toLowerCase() !== "false";
}

// The useDemo argument is deliberately ignored. Both call sites passed `false` outright,
// so honouring it would let a caller route live money past the switch above.
async function getTradingWsUrl(token: string, _useDemoIgnored: boolean = false): Promise<string | null> {
  const useDemo = useDemoAccount();
  const accts = await getDerivAccounts(token);
  if (!accts) return null;
  const acctId = useDemo ? accts.demo : accts.real;
  console.log(`🎯 Deriv account selected: ${useDemo ? "DEMO" : "REAL"} (${acctId})`);
  if (!acctId) {
    console.log(`❌ no ${useDemo ? "demo" : "real"} account on this token`);
    return null;
  }
  if (!acctId) {
    console.log(`❌ No ${useDemo ? "demo" : "real"} account found`);
    return null;
  }
  return await getDerivWsUrl(token, acctId);
}


async function placeTrade(token: string, symbol: string, action: string, stake: number, confidence: number = 65, dynMultiplier: number = 100, fptTpPct: number = 0, fptSlPct: number = 0, holdMins: number = 5) {
  // Authenticated WS URL via OTP. The account comes from useDemoAccount(), not from here.
  const wsUrl = await getTradingWsUrl(token, false);
  if (!wsUrl) {
    console.log(`❌ placeTrade: could not get authenticated WS URL`);
    return { error: "auth_failed: could not get OTP WebSocket URL" };
  }
  return new Promise((resolve) => {
    const ws = new WebSocket(wsUrl);
    const timeout = setTimeout(() => { ws.close(); resolve({ error: "timeout" }); }, 25000);
    let contractId: number | null = null;

    // New API: OTP URL is pre-authenticated — fire trade on open
    ws.onopen = () => {
        let contractType: string;
        if (symbol.startsWith("BOOM"))       contractType = "MULTUP";
        else if (symbol.startsWith("CRASH")) contractType = "MULTDOWN";
        else if (symbol.startsWith("R_"))    contractType = action === "BUY" ? "CALL" : "PUT";
        else if (symbol.startsWith("JD"))    contractType = action === "BUY" ? "MULTUP" : "MULTDOWN";
        else                                  contractType = action === "BUY" ? "MULTUP" : "MULTDOWN";

        const isMult   = contractType.startsWith("MULT");
        const adjStake = isMult ? Math.min(9, Math.max(1, stake)) : Math.max(0.35, stake);
        // ── FPT-optimized TP/SL ──
        // If FPT calculated optimal distances, use those
        // Otherwise fall back to confidence-based multipliers
        let takeProfit: number;
        let stopLoss: number;

        if (fptTpPct > 0 && fptSlPct > 0) {
          // FPT: TP = stake × multiplier × tpPct (price move needed × leverage)
          // e.g. stake=$1, mult=x200, tpPct=0.5% → TP = 1 × 200 × 0.005 = $1.00
          // R_75/VIX: wider TP, tighter SL for positive expectancy
          const isVIX = symbol.startsWith("R_") || symbol.startsWith("1HZ") || symbol.startsWith("JD");
          const tpMult = isVIX ? fptTpPct * 1.5 : fptTpPct;   // +50% TP for VIX
          const slMult = isVIX ? fptSlPct * 0.6 : fptSlPct;   // -40% SL for VIX
          takeProfit = parseFloat((adjStake * dynMultiplier * tpMult).toFixed(2));
          stopLoss   = parseFloat(Math.min(adjStake * dynMultiplier * slMult, adjStake * 0.5).toFixed(2));
          // Deriv MULT contract limits:
          // TP must be >= stake (can't TP for less than you risked)
          // SL must be <= stake (can't lose more than stake)
          // TP must be <= stake * multiplier * 0.95 (max profit)
          const minTP = adjStake;                          // at least 1x stake
          const maxTP = adjStake * dynMultiplier * 0.95;  // max 95% of full move
          const minSL = 0.50;                              // Deriv minimum $0.50
          const maxSL = adjStake * 0.90;                  // max 90% of stake

          takeProfit = Math.max(minTP, Math.min(maxTP, takeProfit));
          stopLoss   = Math.max(minSL, Math.min(maxSL, stopLoss));

          // Ensure TP > SL always (positive expectancy)
          if (takeProfit <= stopLoss) {
            takeProfit = stopLoss * 2;
          }
        } else {
          // Fallback: confidence-based multipliers
          const tpMult = confidence >= 85 ? 3.0
                       : confidence >= 75 ? 2.0
                       : 1.0;
          takeProfit = parseFloat((adjStake * tpMult).toFixed(2));
          stopLoss   = parseFloat((adjStake * 0.9).toFixed(2));
        }

        if (isMult) {
          ws.send(JSON.stringify({
            buy: 1, price: adjStake,
            parameters: { amount: adjStake, basis: "stake", contract_type: contractType, currency: "USD", underlying_symbol: symbol, multiplier: dynMultiplier }
          }));
          (ws as any)._tp = takeProfit;
          (ws as any)._sl = stopLoss;
          (ws as any)._adjStake = adjStake;
        } else {
          (ws as any)._adjStake = adjStake;
          ws.send(JSON.stringify({
            buy: 1, price: adjStake,
            parameters: { amount: adjStake, basis: "stake", contract_type: contractType, currency: "USD", duration: Math.max(1, Math.min(60, holdMins)), duration_unit: "m", underlying_symbol: symbol }
          }));
        }
    };

    ws.onmessage = async (e) => {
      const d = JSON.parse(e.data);

      if (d.buy && !contractId) {
        contractId = d.buy.contract_id;
        const tp = (ws as any)._tp;
        const sl = (ws as any)._sl;
        const adjStake = (ws as any)._adjStake;
        if (tp && sl) {
          ws.send(JSON.stringify({ contract_update: 1, contract_id: contractId, limit_order: { take_profit: tp, stop_loss: sl } }));
        } else {
          clearTimeout(timeout); ws.close(); resolve({ ...d.buy, stake_used: adjStake });
        }
      }

      if (d.contract_update) {
        clearTimeout(timeout); ws.close();
        // FIX: TP/SL set ≠ contract closed. Log as "open" not "win".
        // The reconciler will update to real win/loss when contract closes.
        resolve({
          contract_id:  contractId,
          stake_used:   (ws as any)._adjStake,
          take_profit:  (ws as any)._tp,
          stop_loss:    (ws as any)._sl,
          tp_sl_set:    true,
          status:       "open"  // NOT a win yet — still running
        });
      }

      if (d.error) {
        if (contractId) {
          clearTimeout(timeout); ws.close();
          resolve({ contract_id: contractId, stake_used: (ws as any)._adjStake, tp_sl_error: d.error.message });
        } else {
          clearTimeout(timeout); ws.close(); resolve({ error: d.error.message });
        }
      }
    };
    ws.onerror = () => { clearTimeout(timeout); resolve({ error: "ws error" }); };
  });
}

async function getConsecutiveLosses(supabase: any): Promise<number> {
  // FIX: match both lowercase (edge function) and uppercase (frontend) result values
  const { data } = await supabase.from("trades").select("result")
    .in("account_name", ["edge_function", "Primary", "primary"])
    .order("created_at", { ascending: false }).limit(8);
  if (!data) return 0;
  let count = 0;
  for (const t of data) {
    if (["loss", "LOSS"].includes(t.result)) count++;
    else if (["win", "WIN"].includes(t.result)) break;
    // skip 'open'/'expired' entries without breaking streak
  }
  return count;
}


// ─────────────────────────────────────────────
// MONTE CARLO RISK SIMULATION
// Simulates 5000 possible sequences of next 20 trades
// to find optimal stake that maximizes growth while
// keeping risk of ruin below 5%
// ─────────────────────────────────────────────
// ─────────────────────────────────────────────
// FAT-TAIL RANDOM SAMPLING
// Student's t-distribution (df=5)
// Captures real market crash probability
// Normal dist underestimates tail events by 10-100x
// Source: Gram-Charlier paper (Sakhare 2026)
// ─────────────────────────────────────────────
function sampleT(df: number): number {
  // Box-Muller for normal
  const u1 = Math.random(), u2 = Math.random();
  const normal = Math.sqrt(-2 * Math.log(u1 + 1e-10)) * Math.cos(2 * Math.PI * u2);
  // Chi-squared approximation for t-distribution
  // t = Z / sqrt(chi2/df) where chi2 = sum of df squared normals
  let chi2 = 0;
  for (let i = 0; i < df; i++) {
    const u3 = Math.random(), u4 = Math.random();
    const n = Math.sqrt(-2 * Math.log(u3 + 1e-10)) * Math.cos(2 * Math.PI * u4);
    chi2 += n * n;
  }
  return normal / Math.sqrt(chi2 / df);
}

function tDistWin(winRate: number, skewness: number, kurtosis: number): boolean {
  // Fat-tail win probability sampling
  // Accounts for: skewness (asymmetric returns)
  //               kurtosis (fat tails = more extreme outcomes)
  // df=5 gives ~3x more extreme events than normal
  const df = Math.max(3, 10 - kurtosis);  // higher kurtosis = fatter tails
  const t  = sampleT(df);
  // Shift threshold by skewness (positive skew = more wins)
  const threshold = skewness > 0
    ? winRate - skewness * 0.05   // positive skew → easier to win
    : winRate - skewness * 0.05;  // negative skew → harder to win
  // Convert t-statistic to probability via logistic
  const prob = 1 / (1 + Math.exp(-t * 0.5));
  return prob < threshold;
}

function monteCarloStake(
  balance: number,
  baseStakePct: number,
  winRate: number,
  avgWinPct: number,
  avgLossPct: number,
  minStake: number,
  maxStake: number,
  gcSkewness: number = 0,    // from Gram-Charlier features
  gcKurtosis: number = 1,    // from Gram-Charlier features
): { stake: number; riskOfRuin: number; expectedGrowth: number; recommendation: string } {
  const SIMULATIONS = 3000;  // reduced for speed (was 5000)
  const HORIZON     = 20;
  const RUIN_THRESH = 0.20;

  let testPct = baseStakePct / 100;

  let ruinCount   = 0;
  let totalGrowth = 0;

  // Tail risk multiplier — high kurtosis = more extreme losses possible
  const tailRisk = Math.max(1, 1 + (gcKurtosis - 1) * 0.1);

  for (let sim = 0; sim < SIMULATIONS; sim++) {
    let bal = balance;
    const ruinLevel = balance * (1 - RUIN_THRESH);
    let ruined = false;

    for (let t = 0; t < HORIZON; t++) {
      const stake = Math.max(minStake, Math.min(maxStake, bal * testPct));

      // Fat-tail win/loss sampling
      const win = tDistWin(winRate, gcSkewness, gcKurtosis);

      if (win) {
        // Wins can be larger than expected (positive kurtosis)
        const winMult = 1 + Math.max(0, sampleT(5) * 0.1 * gcKurtosis);
        bal += stake * avgWinPct * Math.min(3, winMult);
      } else {
        // Losses can be much larger in fat-tail markets
        const lossMult = tailRisk * (1 + Math.max(0, -sampleT(5) * 0.15));
        bal -= stake * avgLossPct * Math.min(4, lossMult);
      }

      if (bal <= ruinLevel) { ruined = true; break; }
    }

    if (ruined) ruinCount++;
    totalGrowth += (bal - balance) / balance;
  }

  const riskOfRuin    = ruinCount / SIMULATIONS;
  const expectedGrowth = totalGrowth / SIMULATIONS;

  let finalPct      = testPct;
  let recommendation = "normal";

  // More conservative thresholds with fat tails
  if (riskOfRuin > 0.10) {
    finalPct = testPct * 0.40;  // fat tails = cut more aggressively
    recommendation = "reduced_60pct_fat_tail";
  } else if (riskOfRuin > 0.05) {
    finalPct = testPct * 0.70;
    recommendation = "reduced_30pct";
  } else if (riskOfRuin > 0.02) {
    finalPct = testPct * 0.85;
    recommendation = "reduced_15pct";
  } else if (riskOfRuin < 0.01 && winRate > 0.65 && expectedGrowth > 0 && gcKurtosis < 2) {
    // Only boost if low kurtosis (not spiky market)
    finalPct = Math.min(testPct * 1.20, 0.04);
    recommendation = "boosted_20pct";
  }

  const finalStake = Math.max(
    minStake,
    Math.min(maxStake, parseFloat((balance * finalPct).toFixed(2)))
  );

  return { stake: finalStake, riskOfRuin, expectedGrowth, recommendation };
}

// Round-trip spread as a fraction of price, per instrument. Boom 500's figure is
// measured (1.26 points at ~6500); the rest are estimates. Only the ratio spread/stop
// matters, so an estimate wrong by a factor of two moves cost_r by the same factor.
const SPREAD_PCT: Record<string, number> = {
  BOOM500: 0.000194, BOOM1000: 0.000194, BOOM300N: 0.000194,
  CRASH500: 0.000194, CRASH1000: 0.000194, CRASH300N: 0.000194,
  frxEURUSD: 0.000010, frxUSDJPY: 0.000013, frxGBPUSD: 0.000015,
  frxXAUUSD: 0.000130,
};
const SPREAD_PCT_DEFAULT = 0.000200;

// The authorisation threshold: two spreads over the stop distance. Not zero - an
// expectancy above zero but below the round trip is a forecast that cannot be banked.
function costInR(derivSymbol: string, slPct: number): number {
  const sp = SPREAD_PCT[derivSymbol] ?? SPREAD_PCT_DEFAULT;
  if (!(slPct > 0)) return 0.25;                 // unknown stop: assume it is expensive
  return (2 * sp) / slPct;
}

// Trade authorisation for one symbol and ONE SIDE.
//
// Keyed per side on purpose: on a spike instrument the two sides are not mirror images
// - one is gapped into profit and the other gapped through its stop - so pooling them
// averages away the only thing that tells them apart. getRecentPerformance below pools
// everything, which is right for a global growth estimate and wrong for this.
//
// mt5_fills first, because result_r there is realised R measured by the exit manager
// against the position's own initial stop. trades.pnl/stake is only a proxy for R and
// covers the Deriv API path, not MT5, so it is the fallback.
async function authoriseSignal(
  supabase: any, derivSymbol: string, mt5Symbol: string, action: string, slPct: number,
): Promise<{ auth: Authorisation; costR: number; src: string } | null> {
  const costR = costInR(derivSymbol, slPct);
  try {
    const obs: number[] = [];
    let src = "none";
    const { data: fills } = await supabase
      .from("mt5_fills")
      .select("result_r")
      .eq("symbol", mt5Symbol)
      .eq("side", action.toUpperCase())
      .not("result_r", "is", null)
      .order("created_at", { ascending: false })
      .limit(200);
    for (const f of (fills || [])) {
      const r = Number(f.result_r);
      if (isFinite(r)) obs.push(r);
    }
    if (obs.length > 0) src = `mt5_fills(${obs.length})`;
    else {
      const { data } = await supabase
        .from("trades")
        .select("pnl, stake")
        .eq("symbol", derivSymbol)
        .eq("type", action)
        .in("result", ["win", "loss"])
        .order("created_at", { ascending: false })
        .limit(100);
      for (const t of (data || [])) {
        const stake = Number(t.stake), pnl = Number(t.pnl);
        if (isFinite(stake) && stake > 0 && isFinite(pnl)) obs.push(pnl / stake);
      }
      if (obs.length > 0) src = `trades(${obs.length})`;
    }
    // Prior centred at zero: nothing measured on this system has justified assuming a
    // setup works before its own trades say so. s0 = 0.25R is wide enough that ~30
    // trades dominate it and narrow enough that one lucky trade does not.
    const auth = authorise(0.0, 0.25, obs, 1.0, costR, 1.0);
    return { auth, costR, src };
  } catch (ex) {
    console.log(`⚠️  authorisation lookup failed (${derivSymbol} ${action}): ${ex}`);
    return null;
  }
}

// Get recent win rate and avg payout from trades table
async function getRecentPerformance(supabase: any): Promise<{ winRate: number; avgWinPct: number; avgLossPct: number; _tradeCount: number }> {
  try {
    const { data } = await supabase
      .from("trades")
      .select("result, stake, pnl")
      .eq("account_name", "edge_function")
      .in("result", ["win", "loss"])
      .order("created_at", { ascending: false })
      .limit(30);

    if (!data || data.length < 5) {
      // Not enough data — use conservative defaults
      return { winRate: 0.55, avgWinPct: 0.85, avgLossPct: 0.90, _tradeCount: data?.length || 0 };
    }

    const wins   = data.filter((t: any) => t.result === "win");
    const losses = data.filter((t: any) => t.result === "loss");
    const winRate = wins.length / data.length;

    // Calculate avg win/loss as % of stake
    const avgWinPct = wins.length > 0
      ? wins.reduce((a: number, t: any) => a + (t.pnl || 0.85 * t.stake) / (t.stake || 1), 0) / wins.length
      : 0.85;
    const avgLossPct = losses.length > 0
      ? losses.reduce((a: number, t: any) => a + Math.abs(t.pnl || 0.90 * t.stake) / (t.stake || 1), 0) / losses.length
      : 0.90;

    return {
      winRate:    Math.max(0.35, Math.min(0.95, winRate)),
      avgWinPct:  Math.max(0.50, Math.min(1.50, avgWinPct)),
      avgLossPct: Math.max(0.50, Math.min(1.00, avgLossPct)),
      _tradeCount: data.length,
    };
  } catch(e) {
    return { winRate: 0.55, avgWinPct: 0.85, avgLossPct: 0.90, _tradeCount: 0 };
  }
}


// ─────────────────────────────────────────────
// FIRST PASSAGE TIME — optimal TP/SL calculation
// Calculates mathematically optimal take profit
// distance where P(win) is maximized given current
// volatility and mean reversion characteristics
// ─────────────────────────────────────────────
function firstPassageTime(
  prices: number[],
  action: string,
  symbol: string,
  garchVol: number,
  ouZscore: number,
  confidence: number,
  holdMins: number = 5
): { tpPct: number; slPct: number; winProb: number; tpMultiplier: number } {

  // ── HOLD-ALIGNED TP REACHABILITY ──────────────────────────────
  // The bot's hold time predicts when the move dies. Observed: price
  // peaks at ~80-85% of the hold (2-2.5min on a 3min call, 8-9.5min on
  // a 10min call), then reverts. So TP must sit where price actually
  // reaches WITHIN the hold — not at open-ended volatility distance.
  // Expected travel scales with sqrt(time) (random-walk / first-passage).
  // tpPct = perMinuteVol * sqrt(holdMins) * REACH_FACTOR
  // REACH_FACTOR < 1 targets the peak zone so TP is hit before reversion.
  const REACH_FACTOR = 0.55;   // tunable: lower = nearer TP, hit more often
  const holdScale = Math.sqrt(Math.max(1, holdMins)) * REACH_FACTOR;

  // Known synthetic volatility per symbol (Deriv specification)
  const KNOWN_VOL: Record<string, number> = {
    "R_10": 0.001, "R_25": 0.0025, "R_50": 0.005,
    "R_75": 0.0075, "R_100": 0.01
  };

  // Use known vol for synthetics, GARCH for everything else
  const baseVol = KNOWN_VOL[symbol] || Math.max(garchVol, 0.001);

  // Session-adjusted volatility — but only where sessions exist.
  //
  // Deriv runs the synthetic indices from a random number generator at the same
  // settings around the clock. There is no London open on Boom 500. Raising the stop
  // and target 30% between 12:00 and 16:00 UTC and cutting them 30% at night moved
  // every plan on those symbols by the hour for no reason in the price, so the same
  // signal got a different plan depending on when it arrived.
  const _synthetic = /^(BOOM|CRASH|R_|1HZ|JD|stpRNG|RDBEAR|RDBULL)/i.test(symbol)
                     || /^(step|range)/i.test(symbol);
  const h = new Date().getUTCHours();
  const sessionMult = _synthetic ? 1.0
                    : (h >= 12 && h < 16) ? 1.3  // overlap — high vol
                    : (h >= 7  && h < 21) ? 1.0  // active session
                    : 0.7;                         // off hours — low vol
  const adjVol = baseVol * sessionMult;

  // OU mean reversion pull — if price is stretched, it will revert
  // Strong reversion (|zscore| > 2) = higher win prob for mean reversion trades
  const reversionPull = Math.min(Math.abs(ouZscore) * 0.001, 0.005);

  // First Passage Time probability formula:
  // P(hit TP before SL) = SL_dist / (TP_dist + SL_dist)
  // We want P(win) >= 0.60 minimum
  // Solve: SL / (TP + SL) >= 0.60
  // → SL >= 1.5 * TP
  // But we also want TP to be reachable given volatility

  // TP target: use OU mean (theta) if available and closer than vol-based target
  // OU says price WILL return to mu — so mu IS the TP
  // tpPct = |current_price - mu| / current_price
  const currentPrice = prices.length > 0 ? prices[prices.length-1] : 0;
  const ouData2      = prices.length > 20 ? ouFeatures(prices, Math.min(100, prices.length)) : null;
  const ouMuTarget   = ouData2 && ouData2.rSquared > 0.15 ? ouData2.mu : 0;
  const ouTPPct      = ouMuTarget > 0 && currentPrice > 0
    ? Math.abs(currentPrice - ouMuTarget) / currentPrice
    : 0;

  // Use OU-based TP if it gives better R:R than vol-based TP
  // Vol-based: tpPct = adjVol * 1.5
  // OU-based:  tpPct = distance to mean
  // Base TP = expected travel within the hold window (sqrt-time scaled).
  let tpPct = adjVol * holdScale;

  // If OU gives a nearer mean-reversion target inside the window, prefer
  // the closer one — a nearer TP is hit more reliably before reversion.
  if (ouTPPct > 0 && ouTPPct < tpPct) {
    tpPct = ouTPPct * 0.7 + tpPct * 0.3;
  }

  // Mean-reversion extreme — snap-back is fast, keep TP tight.
  if (Math.abs(ouZscore) > 1.5) {
    tpPct = Math.min(tpPct, reversionPull * 2);
  }

  // NOTE: confidence no longer WIDENS the TP. High-confidence signals
  // still have the same hold window, so a far TP just misses. Confidence
  // instead nudges the SL ratio (handled below), not the reach distance.

  // SL multiplier from diagnostic data:
  // BOOM/CRASH: SL=1.5×ATR (65-74% of losses were SL clips at 1×ATR)
  // Others: SL=1.0×ATR (standard 2:1 RR)
  const isBoomCrashSymbol = symbol.startsWith("BOOM") || symbol.startsWith("CRASH");
  const isVIXSymbol = symbol.startsWith("R_") || symbol.startsWith("1HZ") || symbol.startsWith("JD");

  // ── BOOM/CRASH DRIFT PROFILE (capped-loss SELL) ──────────────────
  // The drift strategy wins small & often; the danger is the spike.
  // So we CAP the loss with a TIGHT SL (smaller than TP), and we do NOT
  // inflate the TP — the TP stays near so the drift reaches it fast.
  // slMult 0.7 → SL = 0.7×TP, i.e. loss target SMALLER than win target.
  // This inverts the old 1.5 (which made losses bigger than wins).
  let slMult: number;
  let finalTpPct: number;
  if (isBoomCrashSymbol) {
    // TP is left UNCHANGED for both directions (user-confirmed: manageable
    // profit over chasing bigger wins that reverse before TP).
    finalTpPct = tpPct;
    // SELL = drift scalp → 0.7 SL works well live (consistently profitable).
    // BUY  = spike capture → loses frequently/small, wins occasionally big.
    //        Tighter SL (0.45) cuts the frequent small losses faster so the
    //        occasional wins net ahead. TP untouched. Tune 0.45 live if it
    //        stops out too often before the spike fires.
    // v-fix: SELL SL tightened hard to 0.25×TP — a mid-trade spike gaps the
    // stop, so the closer the stop sits, the less the gap costs. Tradeoff:
    // more frequent small stop-outs on normal drift wiggle, but the rare
    // spike loss is bounded much tighter (no more 5× wipeouts).
    // SELL SL loosened 0.25→0.6: the v9 EA hedge-lock now carries spike
    // protection, so the SL no longer needs to be brutally tight (which
    // over-stopped on normal drift wiggle). SL's job is now ordinary risk
    // control; the hedge handles the spike.
    slMult = (action === "BUY") ? 0.45 : 0.6;
  } else {
    slMult = isVIXSymbol ? 0.4 : 0.5;
    // Non-spike symbols keep the min 2:1 TP/SL protection.
    const rawTmp = Math.min(tpPct * slMult, 0.90);
    finalTpPct = tpPct < rawTmp * 2.0 ? rawTmp * 2.0 : tpPct;
  }
  const rawSlPct = Math.min(finalTpPct * slMult, 0.90);
  const slPct = rawSlPct;

  // Calculate actual win probability.
  //
  // For Boom and Crash this number is wrong and the server knows it: it assumes the
  // loss equals the stop, when a spike carries past the stop by about one more spike.
  // The honest figure comes from boom_plan_table in expectedAfterSpread() and is
  // attached to the signal as expected_result_after_spread; this stays as the fallback
  // for symbols with no measured row, and for everything that does not jump.
  const winProb = finalTpPct / (finalTpPct + slPct);

  // tpMultiplier = TP as fraction of stake (for contract_update)
  // stake * multiplier * tpPct = TP profit
  // → tpMultiplier = TP_profit / stake
  // We'll calculate actual $ amounts in placeTrade
  const tpMultiplier = tpPct * 100; // normalized

  return { tpPct: finalTpPct, slPct, winProb, tpMultiplier };
}

// ─────────────────────────────────────────────
// DYNAMIC MULTIPLIER SELECTION
// Selects optimal contract multiplier based on
// signal confidence, symbol type and market regime
// Higher multiplier = more profit per price move
// but also faster SL hit — only use when confident
// ─────────────────────────────────────────────
function selectMultiplier(
  symbol: string,
  confidence: number,
  hmmRegime: string,
  kalmanVelocity: number,
  garchVol: number
): number {
  // Available multipliers per symbol type (confirmed from Deriv API)
  const MULT_RANGES: Record<string, number[]> = {
    "BOOM":  [100, 150, 200],
    "CRASH": [100, 150, 200],
    "R_":    [50,  100, 200, 300, 500],
    "forex": [100, 200, 300, 500, 800],
    "cry":   [100, 200, 300, 500, 800],
  };

  // Determine symbol category
  const category = symbol.startsWith("BOOM")  ? "BOOM"
                 : symbol.startsWith("CRASH") ? "CRASH"
                 : symbol.startsWith("R_")    ? "R_"
                 : symbol.startsWith("cry")   ? "cry"
                 : "forex";

  const available = MULT_RANGES[category] || [100];
  const maxMult   = available[available.length - 1];

  // High volatility = risky to use high multiplier
  // SL gets hit faster with high vol + high multiplier
  const isHighVol = garchVol > 0.008;
  const isStrongTrend = hmmRegime === "Uptrend" || hmmRegime === "Downtrend";
  const isWeakTrend   = hmmRegime === "WeakUptrend" || hmmRegime === "WeakDowntrend";
  const strongKalman  = Math.abs(kalmanVelocity) > 0.0001;

  // Select multiplier tier based on conditions
  let selectedMult: number;

  if (confidence >= 88 && isStrongTrend && strongKalman && !isHighVol) {
    // Premium conditions — use highest available
    selectedMult = maxMult;
  } else if (confidence >= 82 && (isStrongTrend || strongKalman) && !isHighVol) {
    // Strong conditions — use 2nd highest
    selectedMult = available[available.length - 2] || maxMult;
  } else if (confidence >= 75 && !isHighVol) {
    // Good conditions — use middle tier
    const midIdx = Math.floor(available.length / 2);
    selectedMult = available[midIdx];
  } else if (confidence >= 65 && isWeakTrend) {
    // Moderate conditions — use 2nd lowest
    selectedMult = available[1] || available[0];
  } else {
    // Conservative — use lowest safe multiplier
    selectedMult = available[0];
  }

  console.log(`🎯 Multiplier selected: x${selectedMult} for ${symbol} (conf:${confidence}% regime:${hmmRegime} vol:${garchVol.toFixed(4)})`);
  return selectedMult;
}


// ─────────────────────────────────────────────
// TRUE BAYESIAN WIN PROBABILITY
// P(win|conditions) = P(conditions|win) × P(win)
//                     ─────────────────────────
//                          P(conditions)
// Prior: symbol trained win rate
// Likelihood: 7 market condition factors
// Posterior: updated belief after seeing conditions
// Runs in microseconds — pure math, no simulation
// ─────────────────────────────────────────────
function trueBayesianWinProb(
  candles1m: any[],
  action: string,
  symbol: string,
  features: number[],
  priorWinRate: number,
  hmmRegime: string,
  sessionStrength: number
): { winProb: number; recommendation: string; factors: Record<string, number> } {

  if (candles1m.length < 50) {
    return { winProb: priorWinRate, recommendation: "prior_only", factors: {} };
  }

  const closes = candles1m.map((c: any) => parseFloat(c.close));
  const n = closes.length;
  const returns: number[] = [];
  for (let i = 1; i < n; i++) {
    returns.push((closes[i] - closes[i-1]) / (closes[i-1] + 1e-10));
  }
  const rLen = returns.length;
  const meanReturn = returns.reduce((a,b) => a+b, 0) / rLen;
  const variance   = returns.reduce((a,b) => a+(b-meanReturn)**2, 0) / rLen;
  const sigma      = Math.sqrt(variance) + 1e-8;

  // Extract features
  const kalmanVel = features[23] || 0;
  const garchVol  = features[27] || 0.003;
  const ouZscore  = features[29] || 0;
  const rsi       = features[0]  || 50;
  const emaBull   = features[4]  || 0;
  const emaBear   = features[5]  || 0;

  // ── Adaptive prior: use symbol's actual historical win rate ──
  // Laplace smoothing: prior = (wins+1)/(total+2) avoids 0 or 1
  // This is loaded from perf object passed in from scan loop
  // ── Adaptive Bayesian prior per symbol ──────────────────────
  // Uses Laplace smoothing: prior = (wins+1)/(total+2)
  // This prevents 0 or 1 estimates with few trades
  // priorWinRate is already fetched from performance data per symbol
  // Beta distribution credible interval:
  // α = wins+1, β = losses+1 → mean = α/(α+β) = prior
  const wins_sym   = Math.max(0, (priorWinRate - 0.5) * 100 + 25);
  const losses_sym = Math.max(0, 50 - wins_sym);
  const alpha_beta = wins_sym + 1;
  const beta_beta  = losses_sym + 1;
  // Credible interval width — wide means uncertain, be conservative
  const credibleWidth = 1.96 * Math.sqrt(
    (alpha_beta * beta_beta) /
    ((alpha_beta + beta_beta)**2 * (alpha_beta + beta_beta + 1))
  );
  // If very uncertain (few trades) → use conservative prior
  const adaptivePrior = credibleWidth > 0.15
    ? Math.max(0.48, priorWinRate)  // uncertain → conservative
    : priorWinRate;                  // confident → use actual
  const prior = Math.max(0.35, Math.min(0.92, adaptivePrior));
  const priorLoss = 1 - prior;
  const factors: Record<string, number> = {};
  const isBoomCrash = symbol.startsWith("BOOM") || symbol.startsWith("CRASH");

  // Factor 1: Kalman velocity alignment
  const kalmanAligned = action === "BUY" ? kalmanVel > 0 : kalmanVel < 0;
  const kalmanStrength = Math.abs(kalmanVel) / (sigma + 1e-10);
  factors.kalman = kalmanAligned
    ? (1.0 + Math.min(kalmanStrength, 2.0) * 0.15)
    : (0.7 - Math.min(kalmanStrength, 1.0) * 0.10);

  // Factor 2: GARCH volatility
  const volRatio = garchVol / (sigma + 1e-10);
  factors.volatility = volRatio > 2.0 ? 0.75
                     : volRatio > 1.0 ? 0.90
                     : volRatio < 0.5 ? 1.15
                     : 1.0;

  // Factor 3: OU zscore
  const absZ = Math.abs(ouZscore);
  if (isBoomCrash) {
    factors.ouReversion = absZ > 1.5 ? 1.20 : absZ > 0.8 ? 1.05 : 0.90;
  } else {
    factors.ouReversion = absZ > 2.0 ? 0.75 : absZ > 1.0 ? 0.90 : 1.10;
  }

  // Factor 4: Session strength
  factors.session = 0.80 + (sessionStrength * 0.40);

  // Factor 5: HMM Regime
  factors.regime = (action === "BUY"  && hmmRegime.includes("Uptrend"))   ? 1.20
                 : (action === "SELL" && hmmRegime.includes("Downtrend"))  ? 1.20
                 : hmmRegime === "Ranging"                                  ? 0.85
                 : hmmRegime === "HighVolatility"                           ? 0.75
                 : 1.0;

  // Factor 6: EMA stack
  const emaAligned = (action === "BUY" && emaBull === 1) || (action === "SELL" && emaBear === 1);
  factors.emaStack = emaAligned ? 1.10 : 0.92;

  // Factor 7: RSI zone
  if (isBoomCrash) {
    factors.rsi = (action === "BUY"  && rsi < 40) ? 1.15
                : (action === "SELL" && rsi > 60) ? 1.15
                : 1.0;
  } else {
    factors.rsi = (rsi >= 40 && rsi <= 60) ? 1.10
                : (rsi >= 30 && rsi <= 70) ? 1.0
                : 0.85;
  }

  // HONESTY FIX (FLAW 11): the per-factor multipliers were hand-picked, never
  // validated. On random-walk instruments every true LR=1.0, so multiplying them
  // fabricated a fake 62-72% win prob. NEUTRALIZED: winProb now = measured prior only.
  const likelihoodRatio = 1.0; // was Object.values(factors).reduce((a,b)=>a*b,1.0)
  const priorOdds       = prior / (priorLoss + 1e-10);
  const posteriorOdds   = priorOdds * likelihoodRatio;
  const winProb         = Math.max(0.05, Math.min(0.95, posteriorOdds / (1 + posteriorOdds)));

  const recommendation = winProb >= 0.72 ? "strong_trade"
                       : winProb >= 0.62 ? "good_trade"
                       : winProb >= 0.55 ? "marginal_trade"
                       : "skip";

  console.log(`🎲 Bayes ${symbol} ${action}: prior=${(prior*100).toFixed(0)}% → posterior=${(winProb*100).toFixed(1)}% LR=${likelihoodRatio.toFixed(2)} rec:${recommendation}`);
  return { winProb, recommendation, factors };
}

// ─────────────────────────────────────────────
// FIX 5: TRADE RESULT UPDATER
// Checks open trades via Deriv API and updates
// win/loss results so AI Brain can learn
// ─────────────────────────────────────────────
async function updateOpenTradeResults(supabase: any, token: string): Promise<void> {
  try {
    const { data: openTrades } = await supabase
      .from("trades")
      .select("id, symbol, stake, created_at")
      .eq("result", "open")
      .eq("account_name", "edge_function")
      .order("created_at", { ascending: false })
      .limit(30);

    if (!openTrades || openTrades.length === 0) return;
    console.log(`🔄 Checking ${openTrades.length} open trades...`);

    // Fetch statement from Deriv
    const _wsUrlStmt = await getTradingWsUrl(token, false);
    const transactions: any[] = _wsUrlStmt ? await new Promise((resolve) => {
      const ws = new WebSocket(_wsUrlStmt);
      const timeout = setTimeout(() => { ws.close(); resolve([]); }, 20000);
      let allTx: any[] = [];
      let pending = 2;

      const done = () => {
        pending--;
        if (pending <= 0) {
          clearTimeout(timeout);
          ws.close();
          resolve(allTx);
        }
      };

      // New API: OTP URL pre-authenticated — send calls directly on open
      ws.onopen = () => {
        ws.send(JSON.stringify({ statement: 1, description: 1, limit: 200 }));
        ws.send(JSON.stringify({ profit_table: 1, description: 1, limit: 100, sort: "DESC" }));
      };
      ws.onmessage = (e: any) => {
        const d = JSON.parse(e.data);
        if (d.statement) {
          allTx = allTx.concat(d.statement.transactions || []);
          done();
        }
        if (d.profit_table) {
          allTx = allTx.concat(d.profit_table.transactions || []);
          done();
        }
        if (d.error) { done(); }
      };
      ws.onerror = () => { clearTimeout(timeout); resolve([]); };
    }) : [];

    console.log(`📊 Got ${transactions.length} transactions from Deriv`);

    let updated = 0;
    const twoHrsAgo = new Date(Date.now() - 2*60*60*1000).toISOString();

    for (const trade of openTrades) {
      const tradeTimeSec = new Date(trade.created_at).getTime() / 1000;

      // Find matching transaction — improved matching for MULT contracts
      // Priority: match by contract_id first (most reliable)
      // Fallback: match by timestamp + stake amount
      const match = transactions.find((t: any) => {
        // Direct contract_id match
        if (trade.contract_ref && t.contract_id) {
          return String(t.contract_id) === String(trade.contract_ref);
        }
        return false;
      }) || transactions.find((t: any) => {
        // Timestamp match within 15 minutes
        const pt = parseFloat(t.purchase_time || t.transaction_time || "0");
        return pt > 0 && Math.abs(pt - tradeTimeSec) < 900;
      }) || transactions.find((t: any) => {
        // Stake + time match within 30 minutes
        const pt = parseFloat(t.purchase_time || t.transaction_time || "0");
        const buyPrice = parseFloat(t.buy_price || t.amount || "0");
        return Math.abs(buyPrice - (trade.stake || 0)) < 0.5 && Math.abs(pt - tradeTimeSec) < 1800;
      });

      if (match) {
        // Only update if contract is actually CLOSED
        // MULT contracts: sell_price exists only after close
        // profit_table: pnl or profit field populated after close
        const isClosed = match.sell_price != null || match.pnl != null || match.profit != null;
        if (!isClosed) {
          console.log(`⏳ ${trade.symbol}: contract still open — skipping pnl update`);
          continue;
        }

        let pnl = 0;
        if (match.profit != null)      pnl = parseFloat(match.profit);
        else if (match.pnl != null)    pnl = parseFloat(match.pnl);
        else if (match.sell_price != null && match.buy_price != null)
          pnl = parseFloat(match.sell_price) - parseFloat(match.buy_price);

        // Sanity check — pnl of exactly 0 on a closed trade is suspicious
        // Could mean contract matched wrong — skip to avoid fake wins
        if (pnl === 0 && match.sell_price == null) {
          console.log(`⚠️  ${trade.symbol}: pnl=0 with no sell_price — likely wrong match, skipping`);
          continue;
        }

        const result = pnl > 0 ? "win" : "loss";
        await supabase.from("trades")
          .update({ result, pnl: parseFloat(pnl.toFixed(4)) })
          .eq("id", trade.id);
        console.log(`✅ ${trade.symbol}: ${result} pnl=$${pnl.toFixed(2)}`);
        updated++;
      } else if (trade.created_at < twoHrsAgo) {
        // Stale trade — mark expired
        await supabase.from("trades")
          .update({ result: "expired" })
          .eq("id", trade.id);
      }
    }
    console.log(`🔄 Updated ${updated}/${openTrades.length} trades`);

  } catch(e) {
    console.log(`⚠️ Trade result updater error: ${e}`);
  }
}


// ─────────────────────────────────────────────
// MAIN HANDLER
// ─────────────────────────────────────────────

// ═══════════════════════════════════════════════════════════════
// SIGNAL LONGEVITY ENGINE
// Based on Information Half-Life theory (quant finance)
// T_half = ln(0.5) / ln(phi) where phi = lag-1 autocorrelation
// When half-life < 2 candles → signal decaying → warn/exit
// ═══════════════════════════════════════════════════════════════

function calcSignalHalfLife(closes: number[]): {
  halfLife: number; phi: number; strength: string; exitWarning: boolean; snr: number;
} {
  if (closes.length < 10) return { halfLife: 5, phi: 0.5, strength: "unknown", exitWarning: false, snr: 0 };

  const returns = closes.slice(1).map((c: number, i: number) => c - closes[i]);
  const n    = returns.length;
  const mean = returns.reduce((a: number, b: number) => a + b, 0) / n;
  const dm   = returns.map((r: number) => r - mean);

  let num = 0, den = 0;
  for (let i = 1; i < dm.length; i++) { num += dm[i]*dm[i-1]; den += dm[i]*dm[i]; }

  const phi = den === 0 ? 0 : Math.max(-0.99, Math.min(0.99, num/den));
  const hl  = (phi <= 0 || phi >= 1) ? 1 : Math.abs(Math.log(0.5) / Math.log(Math.abs(phi)));

  // Signal-to-Noise Ratio: net directional move vs candle-level noise
  const netMove = Math.abs(closes[closes.length-1] - closes[0]);
  const atr     = returns.reduce((s: number, r: number) => s + Math.abs(r), 0) / returns.length;
  const snr     = atr > 0 ? netMove / (atr * Math.sqrt(closes.length)) : 0;

  // SNR-based classification (backtested: +19.3% WR improvement)
  let strength: string;
  let exitWarning: boolean;
  if (snr > 0.5 && phi > -0.3)        { strength = "strong"; exitWarning = false; }
  else if (snr > 0.2 || (hl > 2 && phi > 0.0)) { strength = "fading"; exitWarning = false; }
  else                                  { strength = "dead";   exitWarning = true;  }

  return { halfLife: parseFloat(Math.min(hl,20).toFixed(1)), phi: parseFloat(phi.toFixed(3)), strength, exitWarning, snr: parseFloat(snr.toFixed(3)) };
}

// ═══════════════════════════════════════════════════════════════
// NOISE vs REAL REVERSAL DETECTOR
// Hyperbolic decay model: alpha(t) = K/(1 + lambda*t)
// Real reversals follow hyperbolic curve
// Noise spikes are random deviations from curve
// ═══════════════════════════════════════════════════════════════
function detectNoiseVsReversal(closes: number[], signalAction: string): {
  isNoise: boolean;
  confidence: number;  // 0-100 that move is noise
  reason: string;
} {
  if (closes.length < 8) return { isNoise: false, confidence: 0, reason: "insufficient_data" };

  const recent   = closes.slice(-5);
  const baseline = closes.slice(-10, -5);

  const recentMean   = recent.reduce((a, b) => a + b, 0) / recent.length;
  const baselineMean = baseline.reduce((a, b) => a + b, 0) / baseline.length;

  // Measure deviation magnitude vs baseline volatility
  const baselineStd = Math.sqrt(
    baseline.reduce((s, v) => s + Math.pow(v - baselineMean, 2), 0) / baseline.length
  );

  const deviation = Math.abs(recentMean - baselineMean);
  const zScore    = baselineStd > 0 ? deviation / baselineStd : 0;

  // Check if price moved AGAINST signal direction in recent candles
  const priceMomentum = recent[recent.length - 1] - recent[0];
  const signalBull    = signalAction === "BUY";
  const movingAgainst = signalBull ? priceMomentum < 0 : priceMomentum > 0;

  if (!movingAgainst) {
    return { isNoise: false, confidence: 0, reason: "price_confirming_signal" };
  }

  // Small z-score against signal = noise (< 1.5 sigma)
  // Large z-score against signal = real reversal (> 2.5 sigma)
  if (zScore < 1.0) {
    return { isNoise: true, confidence: Math.round(80 - zScore * 20), reason: `noise_z=${zScore.toFixed(2)}_small_deviation` };
  } else if (zScore < 2.0) {
    return { isNoise: true, confidence: Math.round(50 - (zScore - 1.0) * 20), reason: `marginal_z=${zScore.toFixed(2)}` };
  } else {
    return { isNoise: false, confidence: Math.round((zScore - 2.0) * 30), reason: `real_reversal_z=${zScore.toFixed(2)}` };
  }
}



// ── Per-symbol optimal RSI thresholds (backtested June 2026) ──
const SYNTH_RSI_THRESHOLDS: Record<string,{buy:number,sell:number}> = {
  "R_100": { buy: 20, sell: 80 },
  "JD10":  { buy: 32, sell: 68 },
  "JD50":  { buy: 35, sell: 65 },
  "JD25":  { buy: 20, sell: 80 },
  "R_10":  { buy: 35, sell: 65 },
  "R_25":  { buy: 30, sell: 70 },
  "JD100": { buy: 28, sell: 72 },
  "R_75":  { buy: 32, sell: 68 },
  "JD75":  { buy: 25, sell: 75 },
  "R_50":  { buy: 20, sell: 80 },
};
const BELOW_BREAKEVEN = ["R_75","JD75","JD100","R_50"];


// ── Forex signal strategy per pair (backtested June 2026) ──
// TREND pairs: EMA crossover works (EUR, GBP)
// MEAN-REVERT pairs: RSI works (Gold, Silver, JPY)
const FOREX_STRATEGY: Record<string,string> = {
  "frxEURUSD": "trend",    // EMA 0.03% crossover — 80% WR backtested
  "frxGBPUSD": "trend",    // EMA 0.03% crossover — 64.6% WR backtested
  "frxEURGBP": "trend",    // EMA crossover
  "frxGBPJPY": "trend",    // EMA crossover
  "frxXAUUSD": "revert",   // RSI<30 mean reversion — 60% WR
  "frxXAGUSD": "revert",   // RSI<30 mean reversion — 59% WR
  "frxUSDJPY": "revert",   // RSI<30 mean reversion — 57% WR
  "frxAUDUSD": "revert",   // RSI mean reversion
  "frxUSDCAD": "revert",   // RSI mean reversion
  "frxUSDCHF": "revert",   // RSI mean reversion
};
const FOREX_RSI_THRESH: Record<string,number> = {
  "frxXAUUSD": 35,  // RSI<35 for Gold — 58.6% WR (more trades, still profitable)
  "frxXAGUSD": 35,  // RSI<35 for Silver — 59.9% WR
  "frxUSDJPY": 30,  // RSI<30 for JPY — 56% WR
  "frxAUDUSD": 30,
  "frxUSDCAD": 30,
  "frxUSDCHF": 30,
};


// ── High Impact News Filter ────────────────────────────────────
const CURRENCY_TO_PAIRS: Record<string,string[]> = {
  "USD": ["frxEURUSD","frxGBPUSD","frxUSDJPY","frxXAUUSD","frxXAGUSD","frxAUDUSD","frxUSDCAD","frxUSDCHF"],
  "EUR": ["frxEURUSD","frxEURGBP","frxEURJPY"],
  "GBP": ["frxGBPUSD","frxGBPJPY","frxEURGBP"],
  "JPY": ["frxUSDJPY","frxGBPJPY","frxEURJPY"],
  "XAU": ["frxXAUUSD"],
  "XAG": ["frxXAGUSD"],
  "AUD": ["frxAUDUSD","frxAUDJPY"],
  "CAD": ["frxUSDCAD"],
  "CHF": ["frxUSDCHF"],
  "NZD": ["frxNZDUSD"],
};

let _newsCache: { data: any[]; ts: number } | null = null;
const NEWS_CACHE_MS = 5 * 60 * 1000;

async function fetchHighImpactNews(): Promise<any[]> {
  if (_newsCache && Date.now() - _newsCache.ts < NEWS_CACHE_MS) {
    return _newsCache.data;
  }
  try {
    // Use same ForexFactory public feed as UI
    const res = await fetch(
      "https://nfs.faireconomy.media/ff_calendar_thisweek.json",
      { signal: AbortSignal.timeout(5000), headers:{ "User-Agent":"Mozilla/5.0" } }
    );
    if (!res.ok) return [];
    const raw = await res.json();
    const all = Array.isArray(raw) ? raw : [];
    // Only return high impact events with correct currency field
    const events = all
      .filter((e: any) => e.impact === "High")
      .map((e: any) => ({
        ...e,
        currency: e.country || e.currency || "USD",
        date: e.date || "",
      }));
    _newsCache = { data: events, ts: Date.now() };
    return events;
  } catch {
    return _newsCache?.data || [];
  }
}

async function getNewsImpact(symbol: string): Promise<{
  blocked: boolean; reduced: boolean; reason: string; minutesUntil: number;
}> {
  if (!symbol.startsWith("frx")) {
    return { blocked:false, reduced:false, reason:"", minutesUntil:999 };
  }
  const events = await fetchHighImpactNews();
  const now    = Date.now();
  for (const ev of events) {
    const cur   = ev.currency || ev.economy || "";
    const pairs = CURRENCY_TO_PAIRS[cur] || [];
    if (!pairs.includes(symbol)) continue;
    const evTime  = new Date(ev.date || ev.data).getTime();
    const diffMin = (evTime - now) / 60000;
    if (diffMin > -15 && diffMin < 15) {
      return { blocked:true, reduced:false,
        reason: `news_block: ${ev.title||ev.name} ${Math.abs(Math.round(diffMin))}min ${diffMin>0?"away":"ago"}`,
        minutesUntil: diffMin };
    }
    if (diffMin > -30 && diffMin < 30) {
      return { blocked:false, reduced:true,
        reason: `news_caution: ${ev.title||ev.name} ${Math.abs(Math.round(diffMin))}min ${diffMin>0?"away":"ago"}`,
        minutesUntil: diffMin };
    }
  }
  return { blocked:false, reduced:false, reason:"", minutesUntil:999 };
}


// ── Post-News Trading Signal ───────────────────────────────────
// When actual significantly beats/misses forecast → trade the move
// This turns high impact news from a blocker into an opportunity
async function getNewsTradingSignal(symbol: string): Promise<{
  hasSignal: boolean;
  action: string;
  confidence: number;
  reason: string;
} | null> {
  if (!symbol.startsWith("frx")) return null;

  const events = await fetchHighImpactNews();
  const now    = Date.now();

  for (const ev of events) {
    const cur   = ev.currency || ev.economy || "";
    const pairs = CURRENCY_TO_PAIRS[cur] || [];
    if (!pairs.includes(symbol)) continue;

    const evTime  = new Date(ev.date || ev.data).getTime();
    const diffMin = (evTime - now) / 60000;

    // Only trade 0-60 min AFTER the news released
    if (diffMin > 0 || diffMin < -60) continue;

    const actual   = parseFloat(ev.actual   || "");
    const forecast = parseFloat(ev.forecast || "");
    const previous = parseFloat(ev.previous || "");

    if (isNaN(actual) || isNaN(forecast)) continue;

    const diff    = actual - forecast;
    const base    = Math.abs(forecast) || Math.abs(previous) || 1;
    const diffPct = Math.abs(diff) / base * 100;

    // Only trade significant surprises (>10% deviation from forecast)
    if (diffPct < 10) continue;

    const beat = diff > 0;  // actual > forecast = currency strengthens
    const title = ev.title || ev.name || "News Event";

    // Determine direction based on currency vs symbol
    // e.g. USD beats → EURUSD goes DOWN (USD stronger)
    // e.g. EUR beats → EURUSD goes UP (EUR stronger)
    let action = "";
    const symbolBase  = symbol.replace("frx","").slice(0,3); // EUR in EURUSD
    const symbolQuote = symbol.replace("frx","").slice(3,6); // USD in EURUSD

    if (cur === symbolBase) {
      action = beat ? "BUY" : "SELL";   // Base currency stronger = pair goes up
    } else if (cur === symbolQuote) {
      action = beat ? "SELL" : "BUY";   // Quote currency stronger = pair goes down
    } else if (cur === "XAU") {
      // Gold: USD beat → Gold down, USD miss → Gold up
      action = beat ? "SELL" : "BUY";
    } else if (cur === "XAG") {
      action = beat ? "SELL" : "BUY";
    } else {
      continue;
    }

    // Confidence scales with surprise magnitude
    const conf = diffPct > 50 ? 90
               : diffPct > 30 ? 85
               : diffPct > 20 ? 80
               : 75;

    const minsAgo = Math.abs(Math.round(diffMin));
    return {
      hasSignal:  true,
      action,
      confidence: conf,
      reason: `news_trade: ${title} actual=${ev.actual} forecast=${ev.forecast} ${beat?"BEAT":"MISS"} ${diffPct.toFixed(0)}% ${minsAgo}min ago`
    };
  }
  return null;
}


// ── Enhanced OFI — Volume-weighted + Cumulative Delta ────────────
function calcOFIEnhanced(candles: any[], window=20): {
  basic: number;           // Original: bull candles / total
  volumeWeighted: number;  // Volume-weighted OFI
  cumulativeDelta: number; // Running sum of buy-sell pressure
  deltaVelocity: number;   // Rate of change of cumulative delta
  divergence: boolean;     // Price up but OFI down = weakness
  regime: string;          // "buying" | "selling" | "neutral"
} {
  if (candles.length < 5) return {
    basic:0.5, volumeWeighted:0.5, cumulativeDelta:0,
    deltaVelocity:0, divergence:false, regime:"neutral"
  };

  const recent = candles.slice(-Math.min(window, candles.length));

  // ── 1. Basic OFI (existing) ───────────────────────────────────
  const bullCount = recent.filter((c:any) => parseFloat(c.close) > parseFloat(c.open)).length;
  const basic = bullCount / recent.length;

  // ── 2. Volume-weighted OFI ────────────────────────────────────
  // Weight each candle by its range (proxy for volume on Deriv)
  // Bull candle: positive contribution weighted by range
  // Bear candle: negative contribution weighted by range
  let buyVolume = 0, sellVolume = 0;
  for (const c of recent) {
    const high  = parseFloat(c.high);
    const low   = parseFloat(c.low);
    const open  = parseFloat(c.open);
    const close = parseFloat(c.close);
    const range = (high - low) + 1e-10;
    // Candle body as fraction of range = conviction
    const body  = Math.abs(close - open);
    const weight = range; // range as volume proxy
    if (close > open) buyVolume  += weight;
    else              sellVolume += weight;
  }
  const totalVolume = buyVolume + sellVolume + 1e-10;
  const volumeWeighted = buyVolume / totalVolume;

  // ── 3. Cumulative Delta ───────────────────────────────────────
  // Sum of (buy_volume - sell_volume) over window
  // Positive = buying pressure building
  // Negative = selling pressure building
  let cumDelta = 0;
  const deltaHistory: number[] = [];
  for (const c of recent) {
    const high  = parseFloat(c.high);
    const low   = parseFloat(c.low);
    const open  = parseFloat(c.open);
    const close = parseFloat(c.close);
    const range = (high - low) + 1e-10;
    const delta = close > open ? range : -range;
    cumDelta += delta;
    deltaHistory.push(cumDelta);
  }
  // Normalize cumulative delta by average candle range
  const avgRange = recent.reduce((s:number,c:any)=>
    s+(parseFloat(c.high)-parseFloat(c.low)),0) / recent.length + 1e-10;
  const normalizedDelta = cumDelta / (avgRange * recent.length);

  // ── 4. Delta velocity (rate of change) ───────────────────────
  const deltaVelocity = deltaHistory.length >= 5
    ? (deltaHistory[deltaHistory.length-1] - deltaHistory[deltaHistory.length-5]) /
      (5 * avgRange + 1e-10)
    : 0;

  // ── 5. Divergence detection ───────────────────────────────────
  // Price making new high but OFI declining = bearish divergence
  const prices = recent.map((c:any) => parseFloat(c.close));
  const priceUp = prices[prices.length-1] > prices[0];
  const ofiUp   = volumeWeighted > 0.5;
  const divergence = (priceUp && !ofiUp) || (!priceUp && ofiUp);

  // ── 6. OFI Regime ─────────────────────────────────────────────
  const regime = normalizedDelta > 0.3 ? "buying"
               : normalizedDelta < -0.3 ? "selling"
               : "neutral";

  return {
    basic,
    volumeWeighted,
    cumulativeDelta: normalizedDelta,
    deltaVelocity,
    divergence,
    regime,
  };
}


// ── HMM Regime-Specific Signal Parameters ─────────────────────
// Backtested optimal thresholds per market regime
// Trending: RSI can stay extreme longer — use wider threshold
// Ranging:  RSI extremes are more reliable — use tighter threshold
// HighVol:  Most signals unreliable — use very tight threshold
const REGIME_SIGNAL_PARAMS: Record<string, {
  rsiMultiplier: number;  // multiply RSI threshold by this
  ouWeight: number;       // weight for OU z-score signal
  bbWeight: number;       // weight for Bollinger Band signal
  minConf: number;        // minimum confidence to trade this regime
  stakeMultiplier: number; // position size multiplier for regime
}> = {
  "Uptrend":      { rsiMultiplier:1.4, ouWeight:0.5, bbWeight:0.8, minConf:75, stakeMultiplier:1.2 },
  "Downtrend":    { rsiMultiplier:1.4, ouWeight:0.5, bbWeight:0.8, minConf:75, stakeMultiplier:1.2 },
  "Ranging":      { rsiMultiplier:0.8, ouWeight:1.5, bbWeight:1.3, minConf:78, stakeMultiplier:1.0 },
  "HighVolatility":{ rsiMultiplier:0.7, ouWeight:0.3, bbWeight:0.6, minConf:85, stakeMultiplier:0.6 },
  "WeakUptrend":  { rsiMultiplier:1.1, ouWeight:0.9, bbWeight:1.0, minConf:78, stakeMultiplier:0.9 },
  "WeakDowntrend":{ rsiMultiplier:1.1, ouWeight:0.9, bbWeight:1.0, minConf:78, stakeMultiplier:0.9 },
};


// ── Per-Symbol Strategy Map ───────────────────────────────────────
// Derived from 60-combination discovery engine (20 strategies × 3 holds)
// Each pair routes to the methodology that actually fits its market structure
const SYMBOL_STRATEGY_MAP: Record<string, {
  strategy: string;    // which signal generator to use
  holdMins: number;    // optimal contract duration in minutes
  rsiThresh: number;   // RSI extreme threshold (20 = very extreme)
  winRate: number;     // backtested win rate (reference only)
}> = {
  // BOOM/CRASH — drift structure between spikes (74-90% WR)
  "BOOM1000":  { strategy:"bb_fade",           holdMins:3,  rsiThresh:20, winRate:90.0 },
  "CRASH1000": { strategy:"burst_follow",      holdMins:3,  rsiThresh:20, winRate:85.7 },
  "CRASH500":  { strategy:"spike_drift_rsi",   holdMins:3,  rsiThresh:25, winRate:79.0 },
  "BOOM500":   { strategy:"burst_follow",      holdMins:3,  rsiThresh:25, winRate:74.3 },
  // Crypto — RSI extreme fade (64-73% WR)
  "cryBTCUSD": { strategy:"rsi_extreme_fade",  holdMins:10, rsiThresh:20, winRate:73.2 },
  "cryETHUSD": { strategy:"hybrid_bot",        holdMins:3,  rsiThresh:30, winRate:64.5 },
  // Forex majors — various (56-74% WR)
  "frxXAGUSD": { strategy:"ofi_div_fade",      holdMins:10, rsiThresh:35, winRate:74.1 },
  "frxXAUUSD": { strategy:"ofi_div_fade",      holdMins:10, rsiThresh:35, winRate:63.6 },
  "frxEURJPY": { strategy:"hybrid_bot",        holdMins:10, rsiThresh:20, winRate:68.1 },
  "frxAUDUSD": { strategy:"rsi_extreme_fade",  holdMins:10, rsiThresh:20, winRate:67.4 },
  "frxGBPJPY": { strategy:"rsi_extreme_fade",  holdMins:5,  rsiThresh:20, winRate:66.7 },
  "frxAUDJPY": { strategy:"rsi_extreme_fade",  holdMins:10, rsiThresh:20, winRate:65.7 },
  "frxNZDUSD": { strategy:"rsi_extreme_fade",  holdMins:5,  rsiThresh:20, winRate:64.1 },
  "frxUSDCAD": { strategy:"bb_breakout",       holdMins:10, rsiThresh:20, winRate:63.9 },
  "frxEURUSD": { strategy:"bb_fade",           holdMins:5,  rsiThresh:20, winRate:59.8 },
  "frxUSDCHF": { strategy:"hybrid_bot",        holdMins:5,  rsiThresh:20, winRate:58.5 },
  "frxEURGBP": { strategy:"rsi_extreme_fade",  holdMins:3,  rsiThresh:20, winRate:57.4 },
  "frxGBPUSD": { strategy:"kalman_reversal",   holdMins:5,  rsiThresh:20, winRate:56.9 },
  "frxUSDJPY": { strategy:"ou_momentum",       holdMins:10, rsiThresh:30, winRate:57.0 },
  // Synthetics (VIX/JD) — OFI and hybrid (57-69% WR)
  "R_100":     { strategy:"ofi_follow",        holdMins:10, rsiThresh:20, winRate:69.0 },
  "JD25":      { strategy:"ofi_div_fade",      holdMins:10, rsiThresh:20, winRate:68.3 },
  "R_10":      { strategy:"hybrid_bot",        holdMins:5,  rsiThresh:35, winRate:61.7 },
  "JD75":      { strategy:"kalman_reversal",   holdMins:5,  rsiThresh:25, winRate:61.8 },
  "JD10":      { strategy:"rsi_extreme_fade",  holdMins:10, rsiThresh:20, winRate:59.5 },
  "R_25":      { strategy:"ofi_div_fade",      holdMins:10, rsiThresh:30, winRate:62.5 },
  "R_50":      { strategy:"ofi_div_fade",      holdMins:10, rsiThresh:30, winRate:58.1 },
  "R_75":      { strategy:"garch_calm_revert", holdMins:3,  rsiThresh:35, winRate:57.9 },
  "JD50":      { strategy:"ofi_follow",        holdMins:5,  rsiThresh:35, winRate:57.1 },
  "JD100":     { strategy:"ofi_div_fade",      holdMins:10, rsiThresh:30, winRate:57.1 },
};

// ── Regime + MTF filter scope — every forex/gold pair listed, exempting
// BOOM/CRASH/JD/R_ synthetics and cry* crypto (those trade on different
// dynamics — spike structure / 24-7 flow — that ER/ADX/EMA-trend don't model).
const REGIME_FILTER_SYMBOLS = [
  "frxEURUSD","frxGBPUSD","frxUSDJPY","frxAUDUSD","frxNZDUSD",
  "frxUSDCAD","frxUSDCHF","frxEURGBP","frxEURJPY","frxGBPJPY",
  "frxAUDJPY","frxXAUUSD","frxXAGUSD",
];

// ── Regime filter helpers (used to gate bb_fade on EURUSD — see the
// Per-Symbol Strategy Override block below) ────────────────────────
// Kaufman Efficiency Ratio over the given closes: net directional move
// divided by total path length. Low ER = choppy/ranging, high ER = trending.
function kaufmanER(closes: number[], period: number = 20): number {
  if (closes.length < period + 1) return 1; // insufficient data — fail closed (treat as trending)
  const n = closes.length;
  const netChange = Math.abs(closes[n - 1] - closes[n - 1 - period]);
  let pathLength = 0;
  for (let i = n - period; i < n; i++) pathLength += Math.abs(closes[i] - closes[i - 1]);
  return pathLength > 0 ? netChange / pathLength : 0;
}
// Same DMI-ratio ADX proxy already used by the Fallback4S engine's
// isRanging/isTrending gate (adxP < 0.25 there == "ADX < 25" here — the
// existing convention is already a 0-1 fraction, not a 0-100 ADX score).
function adxProxy(closes: number[], period: number = 14): number {
  const n = Math.min(period, closes.length - 1);
  if (n <= 0) return 1; // insufficient data — fail closed (treat as trending)
  let dmP = 0, dmM = 0, trS = 0;
  for (let i = closes.length - n; i < closes.length; i++) {
    const d = closes[i] - closes[i - 1];
    if (d > 0) dmP += d; else dmM -= d;
    trS += Math.abs(d);
  }
  return trS > 0 ? Math.abs(dmP - dmM) / trS : 0;
}

// ── Capital gate — caps how many mt5_signals rows may be pending at once,
// scaled to the real account balance, so a small account doesn't get more
// simultaneous signals than it can actually fund. Shared by both engines
// (intraday scan + daily_run) since both write to the same table.
function maxConcurrentSignals(balance: number): number {
  if (balance < 10)  return 1;
  if (balance < 25)  return 2;
  if (balance < 50)  return 3;
  if (balance < 100) return 4;
  return 6;
}

// ── Multi-Timeframe Confluence (MTF) ────────────────────────────────
// EMA20 vs EMA50 on each of M15/M30/H1/H4, vote BULLISH/BEARISH/NEUTRAL
// per a volatility-adjusted neutral band, then require 3+ (of a possible
// 4) votes agreeing before a direction is declared — otherwise CONFLICTED.
// Cached per symbol per scan cycle by the caller (mtfCache).
const MTF_TIMEFRAMES = [
  { key: "M15", gran: 900,   bars: 80 },
  { key: "M30", gran: 1800,  bars: 80 },
  { key: "H1",  gran: 3600,  bars: 80 },
  { key: "H4",  gran: 14400, bars: 80 },
];
async function getMTFConfluence(symbol: string, cache: Record<string, any>): Promise<{
  direction: string; bullVotes: number; bearVotes: number;
  votes: Record<string, string>; agree4: boolean;
}> {
  if (cache[symbol]) return cache[symbol];
  const neutralBand = (symbol === "frxXAUUSD" || symbol === "frxXAGUSD") ? 0.0015 : 0.0005;
  const votes: Record<string, string> = {};
  let bullVotes = 0, bearVotes = 0;
  for (const tf of MTF_TIMEFRAMES) {
    try {
      const candles = await fetchCandles(symbol, tf.gran, tf.bars);
      const closes = candles.map((c: any) => parseFloat(c.close));
      if (closes.length < 51) { votes[tf.key] = "NEUTRAL"; bullVotes += 0.5; bearVotes += 0.5; continue; }
      const ema20 = calcEMA(closes, 20), ema50 = calcEMA(closes, 50);
      const diffPct = (ema20 - ema50) / (ema50 + 1e-10);
      if (diffPct > neutralBand) { votes[tf.key] = "BULLISH"; bullVotes += 1; }
      else if (diffPct < -neutralBand) { votes[tf.key] = "BEARISH"; bearVotes += 1; }
      else { votes[tf.key] = "NEUTRAL"; bullVotes += 0.5; bearVotes += 0.5; }
    } catch (e) {
      // fail toward CONFLICTED, not toward a false directional vote
      votes[tf.key] = "NEUTRAL"; bullVotes += 0.5; bearVotes += 0.5;
    }
  }
  const direction = bullVotes >= 3 ? "BULLISH" : bearVotes >= 3 ? "BEARISH" : "CONFLICTED";
  const vals = Object.values(votes);
  const agree4 = vals.every(v => v === "BULLISH") || vals.every(v => v === "BEARISH");
  const result = { direction, bullVotes, bearVotes, votes, agree4 };
  cache[symbol] = result;
  return result;
}

// ── Strategy Signal Generators ────────────────────────────────────
// Each function returns { action: "BUY"|"SELL"|null, conf: number, reason: string }
function getStrategySignal(
  strategy: string,
  candles1m: any[],
  features: number[],
  symbol: string,
): { action: string | null; conf: number; reason: string } {
  const closes = candles1m.map((c:any) => parseFloat(c.close));
  const price   = closes[closes.length-1];
  const rsiVal  = features[2] * 100;  // RSI from features[2]
  const thresh  = SYMBOL_STRATEGY_MAP[symbol]?.rsiThresh || 30;

  // ── OFI signals ──────────────────────────────────────────────
  const ofiData = calcOFIEnhanced(candles1m, 20);
  const bbu_bb = closes.slice(-20); const bbMid = bbu_bb.reduce((a:number,b:number)=>a+b,0)/20;
  const bbStd  = Math.sqrt(bbu_bb.reduce((s:number,v:number)=>s+(v-bbMid)**2,0)/20);
  const bbUpper = bbMid + 2*bbStd; const bbLower = bbMid - 2*bbStd;

  switch(strategy) {

    case "rsi_extreme_fade": {
      // RSI very extreme (<thresh or >100-thresh) + mean reversion
      if (rsiVal <= thresh) return { action:"BUY",  conf:78, reason:`rsi_extreme_fade RSI=${rsiVal.toFixed(1)}<=${thresh}` };
      if (rsiVal >= 100-thresh) return { action:"SELL", conf:78, reason:`rsi_extreme_fade RSI=${rsiVal.toFixed(1)}>=${100-thresh}` };
      return { action:null, conf:0, reason:"rsi_extreme_fade: RSI not extreme" };
    }

    case "ofi_follow": {
      // Volume-weighted OFI in clear direction + no divergence
      if (ofiData.divergence) return { action:null, conf:0, reason:"ofi_follow: divergence present" };
      if (ofiData.volumeWeighted > 0.68 && ofiData.cumulativeDelta > 0.3)
        return { action:"BUY",  conf:76, reason:`ofi_follow vwOFI=${ofiData.volumeWeighted.toFixed(2)} Δ=${ofiData.cumulativeDelta.toFixed(2)}` };
      if (ofiData.volumeWeighted < 0.32 && ofiData.cumulativeDelta < -0.3)
        return { action:"SELL", conf:76, reason:`ofi_follow vwOFI=${ofiData.volumeWeighted.toFixed(2)} Δ=${ofiData.cumulativeDelta.toFixed(2)}` };
      return { action:null, conf:0, reason:"ofi_follow: no clear flow direction" };
    }

    case "ofi_div_fade": {
      // Price moves one way, volume flow moves the other — fade the price
      if (!ofiData.divergence) return { action:null, conf:0, reason:"ofi_div_fade: no divergence" };
      const priceUp = price > closes[closes.length-20];
      if (priceUp && ofiData.volumeWeighted < 0.45)
        return { action:"SELL", conf:80, reason:`ofi_div_fade price↑ but flow↓ vwOFI=${ofiData.volumeWeighted.toFixed(2)}` };
      if (!priceUp && ofiData.volumeWeighted > 0.55)
        return { action:"BUY",  conf:80, reason:`ofi_div_fade price↓ but flow↑ vwOFI=${ofiData.volumeWeighted.toFixed(2)}` };
      return { action:null, conf:0, reason:"ofi_div_fade: divergence unclear" };
    }

    case "bb_fade": {
      // Price outside BB → snap back inside
      if (price > bbUpper) return { action:"SELL", conf:76, reason:`bb_fade price ${price.toFixed(4)} > upper ${bbUpper.toFixed(4)}` };
      if (price < bbLower) return { action:"BUY",  conf:76, reason:`bb_fade price ${price.toFixed(4)} < lower ${bbLower.toFixed(4)}` };
      return { action:null, conf:0, reason:"bb_fade: price inside bands" };
    }

    case "bb_breakout": {
      // Price closes outside BB → momentum continuation
      const prevPrice = closes[closes.length-2];
      if (prevPrice <= bbUpper && price > bbUpper)
        return { action:"BUY",  conf:75, reason:`bb_breakout close above upper=${bbUpper.toFixed(4)}` };
      if (prevPrice >= bbLower && price < bbLower)
        return { action:"SELL", conf:75, reason:`bb_breakout close below lower=${bbLower.toFixed(4)}` };
      return { action:null, conf:0, reason:"bb_breakout: no breakout" };
    }

    case "burst_follow": {
      // 3 consecutive same-direction candles → follow momentum
      const last3 = candles1m.slice(-3);
      const allBull = last3.every((c:any) => parseFloat(c.close) > parseFloat(c.open));
      const allBear = last3.every((c:any) => parseFloat(c.close) < parseFloat(c.open));
      if (allBull) return { action:"BUY",  conf:77, reason:"burst_follow 3 bull candles" };
      if (allBear) return { action:"SELL", conf:77, reason:"burst_follow 3 bear candles" };
      return { action:null, conf:0, reason:"burst_follow: no burst" };
    }

    case "spike_drift_rsi": {
      // BOOM drifts DOWN between spikes, CRASH drifts UP — with RSI gate.
      // CRITICAL FIX: the OLD code SELL'd Boom on RSI>25 alone (true ~95% of
      // the time) with NO check that price was actually drifting down. That
      // fired SELLs straight into Boom UP-runs and took large losses. Now we
      // CONFIRM the drift premise: only SELL Boom when price is genuinely
      // drifting down/flat, only BUY Crash when drifting up/flat. Selling
      // into a rising market is exactly the trade that must be refused.
      const isBoom = symbol.startsWith("BOOM");
      // STRICT anti-rising guard: refuse the SELL unless price is clearly
      // NOT rising on BOTH a short (3-bar) and medium (10-bar) view, AND the
      // most recent bar isn't green. "Obvious buy" moments (price climbing)
      // must never produce a SELL — that was the core loss.
      const _c = closes;
      const _last = _c[_c.length - 1];
      const _3ago = _c[_c.length - 4] || _last;
      const _10ago = _c[_c.length - 11] || _last;
      const _prev = _c[_c.length - 2] || _last;
      const _shortRising = _last > _3ago;
      const _medRising   = _last > _10ago;
      const _barGreen    = _last > _prev;
      // drift DOWN only if NOT rising on short or med, and last bar not green
      const _driftingDown = !_shortRising && !_medRising && !_barGreen;
      // drift UP (for Crash BUY) is the mirror
      const _shortFalling = _last < _3ago;
      const _medFalling   = _last < _10ago;
      const _barRed       = _last < _prev;
      const _driftingUp   = !_shortFalling && !_medFalling && !_barRed;
      if (isBoom && rsiVal > 25) {
        if (!_driftingDown)
          return { action:null, conf:0, reason:`spike_drift_rsi BOOM blocked — price rising (no down-drift), refuse SELL into strength` };
        return { action:"SELL", conf:78, reason:`spike_drift_rsi BOOM drift-down RSI=${rsiVal.toFixed(1)}` };
      }
      if (!isBoom && rsiVal < 75) {
        if (!_driftingUp)
          return { action:null, conf:0, reason:`spike_drift_rsi CRASH blocked — price falling (no up-drift), refuse BUY into weakness` };
        return { action:"BUY", conf:78, reason:`spike_drift_rsi CRASH drift-up RSI=${rsiVal.toFixed(1)}` };
      }
      return { action:null, conf:0, reason:"spike_drift_rsi: RSI gate blocked" };
    }

    case "kalman_reversal": {
      // Kalman velocity flip = momentum shift signal
      const kFull = kalmanFull(closes.slice(-50));
      const velFlip = (kFull.velocity > 0 && features[23] < 0) ||
                      (kFull.velocity < 0 && features[23] > 0);
      if (!velFlip) return { action:null, conf:0, reason:"kalman_reversal: no velocity flip" };
      if (kFull.velocity > 0) return { action:"BUY",  conf:76, reason:`kalman_reversal vel flip +${kFull.velocity.toFixed(5)}` };
      if (kFull.velocity < 0) return { action:"SELL", conf:76, reason:`kalman_reversal vel flip ${kFull.velocity.toFixed(5)}` };
      return { action:null, conf:0, reason:"kalman_reversal: no direction" };
    }

    case "ou_momentum": {
      // OU stretched + STILL moving away = momentum continuation (not reversion)
      const ouD = ouFeatures(closes, 100);
      if (ouD.zscore >= 1.5 && ouD.ouVelocity > 0)
        return { action:"BUY",  conf:75, reason:`ou_momentum z=${ouD.zscore.toFixed(2)} vel>0 trending` };
      if (ouD.zscore <= -1.5 && ouD.ouVelocity < 0)
        return { action:"SELL", conf:75, reason:`ou_momentum z=${ouD.zscore.toFixed(2)} vel<0 trending` };
      return { action:null, conf:0, reason:"ou_momentum: not stretched+trending" };
    }

    case "garch_calm_revert": {
      // Mean revert ONLY in low-volatility regime (GARCH gate)
      const returns = closes.slice(1).map((v:number,i:number) => (v-closes[i])/(closes[i]+1e-10));
      const gData = garchFull(returns.slice(-50));
      if (!gData.isLowVol) return { action:null, conf:0, reason:"garch_calm_revert: vol not low" };
      if (rsiVal <= thresh) return { action:"BUY",  conf:77, reason:`garch_calm_revert low vol RSI=${rsiVal.toFixed(1)}` };
      if (rsiVal >= 100-thresh) return { action:"SELL", conf:77, reason:`garch_calm_revert low vol RSI=${rsiVal.toFixed(1)}` };
      return { action:null, conf:0, reason:"garch_calm_revert: RSI not extreme enough" };
    }

    case "hybrid_bot":
    default: {
      // Original RSI + OU + BB combination (proven baseline)
      if (rsiVal > thresh && rsiVal < 100-thresh)
        return { action:null, conf:0, reason:"hybrid_bot: RSI not extreme" };
      const action = rsiVal <= thresh ? "BUY" : "SELL";
      let conf = 72;
      const ouD = ouFeatures(closes, 100);
      if (ouD.rSquared >= 0.10) {
        const ouAction = ouD.zscore > 0 ? "SELL" : "BUY";
        conf += ouAction === action ? 8 : -8;
      }
      if (action==="BUY" && price < bbLower) conf += 8;
      if (action==="SELL" && price > bbUpper) conf += 8;
      return { action, conf, reason:`hybrid_bot RSI=${rsiVal.toFixed(1)} ${action}` };
    }
  }
}

Deno.serve(async (req) => {
  if (req.method === "OPTIONS") return new Response("ok", { headers: CORS });
  try {
    return await handleRequest(req);
  } catch (err: any) {
    console.error("🔥 FATAL:", err?.message, err?.stack);
    return new Response(JSON.stringify({
      status: "error",
      error: err?.message || String(err),
      stack: (err?.stack || "").split("\n").slice(0,5),
    }), { headers: CORS, status: 200 });
  }
});

async function handleRequest(req: Request): Promise<Response> {

  // ── RESEARCH ENGINE — Dept 3: Regime Memory ─────────────────
  {
    const _u = new URL(req.url);
    if (_u.searchParams.get("action") === "engine_dept3") {
      const symsParam = _u.searchParams.get("symbol") || "R_75,R_100,JD75";
      const windows = Math.min(parseInt(_u.searchParams.get("windows") || "4"), 15);
      const blockSize = parseInt(_u.searchParams.get("block") || "100");
      const mode = _u.searchParams.get("mode") || "real";   // "selftest" | "real"
      const NT = parseInt(_u.searchParams.get("trials") || "15"); // null trials (lower=lighter)
      function gauss(){ let u=0,v=0; while(u===0)u=Math.random(); while(v===0)v=Math.random(); return Math.sqrt(-2*Math.log(u))*Math.cos(2*Math.PI*v); }
      function mean(a){ return a.reduce((x,y)=>x+y,0)/(a.length||1); }
      function std(a){ const m=mean(a); return Math.sqrt(a.reduce((x,y)=>x+(y-m)**2,0)/(a.length||1)); }
      function blockVols(prices){ const rets=[]; for(let i=1;i<prices.length;i++) rets.push(Math.log(prices[i]/prices[i-1])); const vols=[]; for(let i=0;i+blockSize<=rets.length;i+=blockSize){ vols.push(std(rets.slice(i,i+blockSize))); } return vols; }
      function labelStates(vols,k){ const sorted=[...vols].sort((a,b)=>a-b); const cuts=[]; for(let q=1;q<k;q++) cuts.push(sorted[Math.floor(sorted.length*q/k)]); return vols.map(v=>{ let s=0; for(const c of cuts){ if(v>c)s++; } return s; }); }
      function persistence(states,k){ const trans=Array.from({length:k},()=>new Array(k).fill(0)); for(let i=1;i<states.length;i++) trans[states[i-1]][states[i]]++; let diagSum=0, rowsUsed=0; for(let s=0;s<k;s++){ const row=trans[s].reduce((a,b)=>a+b,0); if(row>0){ diagSum+=trans[s][s]/row; rowsUsed++; } } return rowsUsed>0? diagSum/rowsUsed : 0; }
      function halfLife(states){ const n=states.length; if(n<3) return 0; const m=mean(states); let num=0,den=0; for(let i=0;i<n;i++) den+=(states[i]-m)**2; for(let i=1;i<n;i++) num+=(states[i]-m)*(states[i-1]-m); const rho = den>0? num/den : 0; if(rho<=0.001) return 0; if(rho>=0.999) return 999; return Math.log(0.5)/Math.log(rho); }
      function shuffle(arr){ const a=[...arr]; for(let i=a.length-1;i>0;i--){ const j=Math.floor(Math.random()*(i+1)); [a[i],a[j]]=[a[j],a[i]]; } return a; }
      function nullPersistence(vols,k,kind){ let v=vols; if(kind==="shuffle"){ v=shuffle(vols); } else if(kind==="bootstrap"){ v=vols.map(()=>vols[Math.floor(Math.random()*vols.length)]); } else if(kind==="gaussianRW"){ const px=[100]; for(let i=0;i<vols.length*blockSize+blockSize;i++) px.push(px[px.length-1]*Math.exp(0.0001*gauss())); v=blockVols(px); } else if(kind==="volMatchedRW"){ const px=[100]; const sv=shuffle(vols); for(const bv of sv){ for(let t=0;t<blockSize;t++) px.push(px[px.length-1]*Math.exp(bv*gauss())); } v=blockVols(px); } return persistence(labelStates(v,k), k); }
      function testSeries(vols,k,nullTrials){ const states=labelStates(vols,k); const realP=persistence(states,k); const hl=halfLife(states); const nulls=["shuffle","bootstrap","gaussianRW","volMatchedRW"]; const nullStats={}; for(const nk of nulls){ const samples=[]; for(let t=0;t<nullTrials;t++) samples.push(nullPersistence(vols,k,nk)); const nm=mean(samples), ns=std(samples); const z=ns>0?(realP-nm)/ns:0; nullStats[nk]={nullMean:+nm.toFixed(4), nullStd:+ns.toFixed(4), z:+z.toFixed(2)}; } const minZ=Math.min(...nulls.map(n=>nullStats[n].z)); return { k, realPersistence:+realP.toFixed(4), halfLife:+hl.toFixed(2), vsNulls:nullStats, minZ_acrossNulls:+minZ.toFixed(2) }; }
      function plantedSeries(){ const px=[100]; let hi=false; const pSwitch=1/15; const totalBlocks=400; for(let b=0;b<totalBlocks;b++){ if(Math.random()<pSwitch) hi=!hi; const bv = hi? 0.0020 : 0.0004; for(let t=0;t<blockSize;t++) px.push(px[px.length-1]*Math.exp(bv*gauss())); } return blockVols(px); }
      function noiseSeries(){ const px=[100]; const totalBlocks=400; for(let b=0;b<totalBlocks;b++) for(let t=0;t<blockSize;t++) px.push(px[px.length-1]*Math.exp(0.0008*gauss())); return blockVols(px); }
      if (mode === "selftest") {
        const plantedTest = testSeries(plantedSeries(), 2, NT);
        const noiseTest   = testSeries(noiseSeries(), 2, NT);
        // z-score is the VALIDATED primary metric (z=10+ on planted, ~0 on noise).
        // Half-life is reported as a secondary operational measure, not a hard gate.
        const plantedDetected = plantedTest.minZ_acrossNulls > 4;   // strong vs ALL nulls
        const noiseRejected   = noiseTest.minZ_acrossNulls < 3;     // indistinguishable from null
        const engineTrustworthy = plantedDetected && noiseRejected;
        return new Response(JSON.stringify({ engine:"Dept3_RegimeMemory", mode:"selftest", planted_regime:{detected:plantedDetected, ...plantedTest}, pure_noise:{correctly_rejected:noiseRejected, ...noiseTest}, ENGINE_TRUSTWORTHY:engineTrustworthy, note: engineTrustworthy?"Engine validated — run mode=real next.":"ENGINE FAILED — do not trust real-data results." }, null, 2), { headers: CORS });
      }
      async function pool(s){ let prices=[]; let end="latest"; for(let w=0;w<windows;w++){ const res=await fetchTicksWithTimes(s,5000,end); if(!res.prices||res.prices.length<200) break; prices=res.prices.concat(prices); if(res.times&&res.times.length) end=res.times[0]-1; else break; await new Promise(r=>setTimeout(r,250)); } return prices; }
      const syms=symsParam.split(",").map(s=>s.trim());
      const realResults={};
      for(const sym of syms){ const px=await pool(sym); if(px.length<5000){ realResults[sym]={error:`only ${px.length} ticks`}; continue; } const vols=blockVols(px); const split=Math.floor(vols.length*0.7); const perState={}; for(const k of [2,3,4]){ const full=testSeries(vols,k,NT); const trainV=vols.slice(0,split), testV=vols.slice(split); const sorted=[...trainV].sort((a,b)=>a-b); const cuts=[]; for(let q=1;q<k;q++) cuts.push(sorted[Math.floor(sorted.length*q/k)]); const testStates=testV.map(v=>{let s=0;for(const c of cuts){if(v>c)s++;}return s;}); const oosP=persistence(testStates,k); const oosHL=halfLife(testStates); perState["k"+k]={ ...full, oos_persistence:+oosP.toFixed(4), oos_halfLife:+oosHL.toFixed(2) }; } realResults[sym]={ blocks:vols.length, perState }; }
      return new Response(JSON.stringify({ engine:"Dept3_RegimeMemory", config:{ blockSize, windows }, mode:"real", real_data: realResults, reminder:"Validate with mode=selftest before trusting these." }, null, 2), { headers: CORS });
    }
  }

  // ── DRIFT + GEOMETRY EDGE ANALYZER ──────────────────────────
  // The ONLY proven edges on Deriv synthetics: (1) tiny directional
  // drift, (2) TP/SL geometry on a (near) random walk. This measures
  // per-instrument drift and simulates the expectancy of a long-biased
  // tight-TP strategy vs spread, to find which instruments + TP/SL
  // actually net POSITIVE. No prediction — pure structural harvest.
  {
    const _u = new URL(req.url);
    if (_u.searchParams.get("action") === "drift_edge") {
      const symsParam = _u.searchParams.get("symbol") || "R_10,R_25,R_50,R_75,R_100,JD10,JD25,JD50,JD75,JD100";
      const windows = Math.min(parseInt(_u.searchParams.get("windows") || "8"), 15);
      const syms = symsParam.split(",").map(s=>s.trim());
      const out:any={};

      async function pool(s:string):Promise<number[]>{
        let prices:number[]=[]; let end:string|number="latest";
        for(let w=0;w<windows;w++){
          const res=await fetchTicksWithTimes(s,5000,end);
          if(!res.prices||res.prices.length<200) break;
          prices=res.prices.concat(prices);
          if(res.times&&res.times.length) end=res.times[0]-1; else break;
          await new Promise(r=>setTimeout(r,250));
        }
        return prices;
      }

      for(const sym of syms){
        const px=await pool(sym);
        if(px.length<3000){ out[sym]={error:`only ${px.length} ticks`}; continue; }
        const N=px.length;
        // per-tick drift (log)
        const totalLogRet=Math.log(px[N-1]/px[0]);
        const driftPerTick=totalLogRet/N;
        // per-tick volatility
        const rets:number[]=[]; for(let i=1;i<N;i++) rets.push(Math.log(px[i]/px[i-1]));
        const rm=rets.reduce((a,b)=>a+b,0)/rets.length;
        const rsd=Math.sqrt(rets.reduce((a,b)=>a+(b-rm)**2,0)/rets.length);
        // drift-to-vol ratio (signal-to-noise) — the key number
        const snr=driftPerTick/(rsd||1e-12);

        // ── Monte-Carlo-free analytic-ish sim: walk the REAL series, simulate
        //    a LONG entry every K ticks with TP=tp×price, SL=sl×price, hold cap H.
        //    Count win/loss/expired and net (incl spread). Real data, real spikes. ──
        function simLong(tpPct:number, slPct:number, holdCap:number, spreadPct:number){
          let wins=0,losses=0,expired=0,net=0,trades=0;
          for(let i=0;i+holdCap<N;i+=50){ // new trade every 50 ticks
            const entry=px[i]; const tp=entry*(1+tpPct); const sl=entry*(1-slPct);
            let res=0;
            for(let j=i+1;j<=i+holdCap;j++){
              if(px[j]>=tp){ res=tpPct; wins++; break; }
              if(px[j]<=sl){ res=-slPct; losses++; break; }
            }
            if(res===0){ res=(px[i+holdCap]-entry)/entry; expired++; }
            net+=res-spreadPct; trades++;
          }
          return {trades,wins,losses,expired,winRate:trades?+(wins/trades).toFixed(3):0,netPerTrade:trades?+(net/trades).toFixed(6):0,totalNet:+net.toFixed(4)};
        }

        // typical Deriv spread ~ 0.01-0.05% on VIX; use 0.02% baseline
        const spread=0.0002;
        // test a few TP/SL geometries
        const tight = simLong(0.0015,0.0040,300,spread); // tight TP, wide SL (high win rate)
        const bal   = simLong(0.0030,0.0030,300,spread); // symmetric
        const wide  = simLong(0.0050,0.0020,300,spread); // wide TP tight SL

        out[sym]={
          ticks:N,
          driftPerTick:+driftPerTick.toExponential(3),
          volPerTick:+rsd.toExponential(3),
          drift_vol_SNR:+snr.toExponential(3),
          driftDir: driftPerTick>0?"UP":"DOWN",
          sim_tightTP_wideSL: tight,
          sim_symmetric: bal,
          sim_wideTP_tightSL: wide,
          best: [["tightTP_wideSL",tight.netPerTrade],["symmetric",bal.netPerTrade],["wideTP_tightSL",wide.netPerTrade]].sort((a:any,b:any)=>b[1]-a[1])[0],
        };
      }
      return new Response(JSON.stringify({analysis:"drift_geometry_edge", spreadAssumed:0.0002, results:out}, null, 2), {headers:CORS});
    }
  }

  // ── DRIFT + GEOMETRY EDGE ANALYZER ──────────────────────────
  // The ONLY proven edges on Deriv synthetics: (1) tiny directional
  // drift, (2) TP/SL geometry on a (near) random walk. This measures
  // per-instrument drift and simulates the expectancy of a long-biased
  // tight-TP strategy vs spread, to find which instruments + TP/SL
  // actually net POSITIVE. No prediction — pure structural harvest.
  {
    const _u = new URL(req.url);
    if (_u.searchParams.get("action") === "drift_edge") {
      const symsParam = _u.searchParams.get("symbol") || "R_10,R_25,R_50,R_75,R_100,JD10,JD25,JD50,JD75,JD100";
      const windows = Math.min(parseInt(_u.searchParams.get("windows") || "8"), 15);
      const syms = symsParam.split(",").map(s=>s.trim());
      const out:any={};

      async function pool(s:string):Promise<number[]>{
        let prices:number[]=[]; let end:string|number="latest";
        for(let w=0;w<windows;w++){
          const res=await fetchTicksWithTimes(s,5000,end);
          if(!res.prices||res.prices.length<200) break;
          prices=res.prices.concat(prices);
          if(res.times&&res.times.length) end=res.times[0]-1; else break;
          await new Promise(r=>setTimeout(r,250));
        }
        return prices;
      }

      for(const sym of syms){
        const px=await pool(sym);
        if(px.length<3000){ out[sym]={error:`only ${px.length} ticks`}; continue; }
        const N=px.length;
        // per-tick drift (log)
        const totalLogRet=Math.log(px[N-1]/px[0]);
        const driftPerTick=totalLogRet/N;
        // per-tick volatility
        const rets:number[]=[]; for(let i=1;i<N;i++) rets.push(Math.log(px[i]/px[i-1]));
        const rm=rets.reduce((a,b)=>a+b,0)/rets.length;
        const rsd=Math.sqrt(rets.reduce((a,b)=>a+(b-rm)**2,0)/rets.length);
        // drift-to-vol ratio (signal-to-noise) — the key number
        const snr=driftPerTick/(rsd||1e-12);

        // ── Monte-Carlo-free analytic-ish sim: walk the REAL series, simulate
        //    a LONG entry every K ticks with TP=tp×price, SL=sl×price, hold cap H.
        //    Count win/loss/expired and net (incl spread). Real data, real spikes. ──
        function simLong(tpPct:number, slPct:number, holdCap:number, spreadPct:number){
          let wins=0,losses=0,expired=0,net=0,trades=0;
          for(let i=0;i+holdCap<N;i+=50){ // new trade every 50 ticks
            const entry=px[i]; const tp=entry*(1+tpPct); const sl=entry*(1-slPct);
            let res=0;
            for(let j=i+1;j<=i+holdCap;j++){
              if(px[j]>=tp){ res=tpPct; wins++; break; }
              if(px[j]<=sl){ res=-slPct; losses++; break; }
            }
            if(res===0){ res=(px[i+holdCap]-entry)/entry; expired++; }
            net+=res-spreadPct; trades++;
          }
          return {trades,wins,losses,expired,winRate:trades?+(wins/trades).toFixed(3):0,netPerTrade:trades?+(net/trades).toFixed(6):0,totalNet:+net.toFixed(4)};
        }

        // typical Deriv spread ~ 0.01-0.05% on VIX; use 0.02% baseline
        const spread=0.0002;
        // test a few TP/SL geometries
        const tight = simLong(0.0015,0.0040,300,spread); // tight TP, wide SL (high win rate)
        const bal   = simLong(0.0030,0.0030,300,spread); // symmetric
        const wide  = simLong(0.0050,0.0020,300,spread); // wide TP tight SL

        out[sym]={
          ticks:N,
          driftPerTick:+driftPerTick.toExponential(3),
          volPerTick:+rsd.toExponential(3),
          drift_vol_SNR:+snr.toExponential(3),
          driftDir: driftPerTick>0?"UP":"DOWN",
          sim_tightTP_wideSL: tight,
          sim_symmetric: bal,
          sim_wideTP_tightSL: wide,
          best: [["tightTP_wideSL",tight.netPerTrade],["symmetric",bal.netPerTrade],["wideTP_tightSL",wide.netPerTrade]].sort((a:any,b:any)=>b[1]-a[1])[0],
        };
      }
      return new Response(JSON.stringify({analysis:"drift_geometry_edge", spreadAssumed:0.0002, results:out}, null, 2), {headers:CORS});
    }
  }

  // ── SPREAD-SURVIVAL SIM (the decisive test) ─────────────────
  // Take the subsampled mean-reversion signal that survived the bounce
  // test and SIMULATE actually trading it, deducting realistic EUR/USD
  // spread per round-trip. Reports net expectancy at several spreads.
  // If net <= 0 at realistic spread, the 60% hit rate is untradeable.
  {
    const _u = new URL(req.url);
    if (_u.searchParams.get("action") === "spread_sim") {
      const sym = _u.searchParams.get("symbol") || "frxEURUSD";
      const windows = Math.min(parseInt(_u.searchParams.get("windows") || "10"), 15);
      const stride = parseInt(_u.searchParams.get("stride") || "20");

      async function pool(s){ let prices=[]; let end="latest"; for(let w=0;w<windows;w++){ const res=await fetchTicksWithTimes(s,5000,end); if(!res.prices||res.prices.length<200) break; prices=res.prices.concat(prices); if(res.times&&res.times.length) end=res.times[0]-1; else break; await new Promise(r=>setTimeout(r,250)); } return prices; }

      const raw = await pool(sym);
      if(raw.length<5000) return new Response(JSON.stringify({error:`only ${raw.length} ticks`}),{headers:CORS});

      // subsample
      const px=[]; for(let i=0;i<raw.length;i+=stride) px.push(raw[i]);
      const rets=[]; for(let i=1;i<px.length;i++) rets.push(Math.log(px[i]/px[i-1]));
      const signs=rets.map(r=>r>0?1:0);

      // learn predictor on first 70%, trade on last 30% (OOS)
      const split=Math.floor(signs.length*0.7);
      const pc={}; const patt=i=>`${signs[i-1]}${signs[i-2]}${signs[i-3]}`;
      for(let i=3;i<split;i++){ const p=patt(i); (pc[p]||(pc[p]={up:0,tot:0})); pc[p].tot++; if(signs[i]===1)pc[p].up++; }

      // For each candidate spread (in PRICE fraction), simulate:
      // at each OOS step we predict next direction; if confident, "trade":
      //  gain = actual next return in predicted direction, MINUS spread cost.
      // EUR/USD ~1.08, 1 pip = 0.0001 → as fraction ≈ 0.0000926. We test
      // 0 (frictionless), 0.5pip, 1pip, 1.5pip, 2pip.
      const pip = 0.0001/1.08; // ~0.0000926 fraction
      const spreads = [0, 0.5*pip, 1*pip, 1.5*pip, 2*pip];
      const out = spreads.map(sp=>{
        let net=0,trades=0,wins=0;
        for(let i=Math.max(split,3);i<signs.length-1;i++){
          const c=pc[patt(i)]; if(!c||c.tot<10) continue;
          const conf=c.up/c.tot; const pred = conf>=0.5?1:0;
          // only trade when predictor has some edge (avoid coin-flips)
          if(Math.abs(conf-0.5)<0.05) continue;
          const actualRet=rets[i+1]; // the move we'd capture
          const dirGain = pred===1 ? actualRet : -actualRet; // long if pred up
          const pnl = dirGain - sp;   // pay spread per trade
          net+=pnl; trades++; if(dirGain>0)wins++;
        }
        return { spread_pips:+(sp/pip).toFixed(1), trades, winRate:trades?+(wins/trades).toFixed(3):0, netPerTrade:trades?+(net/trades).toExponential(3):0, totalNet:+net.toExponential(3) };
      });

      // realistic retail EUR/USD spread is ~1 pip. Find that row.
      const realistic = out.find(o=>o.spread_pips===1.0);
      const verdict = !realistic ? "n/a" :
        (realistic.netPerTrade>0 ? `POSITIVE at 1 pip (net/trade ${realistic.netPerTrade}) — INVESTIGATE further (rare!)`
                                 : `NEGATIVE at 1 pip realistic spread (net/trade ${realistic.netPerTrade}) — UNTRADEABLE, as expected`);

      return new Response(JSON.stringify({
        symbol:sym, stride, subsampled_points:px.length,
        note:"net/trade is in PRICE-FRACTION. Positive only matters at realistic spread (~1 pip).",
        by_spread: out,
        VERDICT: verdict,
      }, null, 2), { headers: CORS });
    }
  }

  // ── SYNTHETIC-SPECIFIC STRUCTURE TEST ────────────────────────
  // Tests Boom/Crash/Jump on THEIR OWN design terms:
  //  (1) cross-instrument spike co-movement (do BOOM500 & BOOM1000 spike together?)
  //  (2) drift-phase direction (is the slow grind between spikes predictable?)
  //  (3) post-spike behavior (is the move after a spike structured?)
  // All vs shuffled null + z-scores.
  {
    const _u = new URL(req.url);
    if (_u.searchParams.get("action") === "synth_test") {
      const symA = _u.searchParams.get("a") || "BOOM500";
      const symB = _u.searchParams.get("b") || "BOOM1000";
      const windows = Math.min(parseInt(_u.searchParams.get("windows") || "6"), 12);
      const trials = parseInt(_u.searchParams.get("trials") || "30");

      async function poolT(s:string){ let prices:number[]=[]; let times:number[]=[]; let end:any="latest";
        for(let w=0;w<windows;w++){ const res=await fetchTicksWithTimes(s,5000,end); if(!res.prices||res.prices.length<200) break;
          prices=res.prices.concat(prices); if(res.times) times=res.times.concat(times);
          if(res.times&&res.times.length) end=res.times[0]-1; else break; await new Promise(r=>setTimeout(r,250)); }
        return {prices,times};
      }

      const mean=(a:number[])=>a.reduce((x,y)=>x+y,0)/(a.length||1);
      const std=(a:number[])=>{const m=mean(a);return Math.sqrt(a.reduce((x,y)=>x+(y-m)**2,0)/(a.length||1));};
      function shuffle(a:number[]){const b=[...a];for(let i=b.length-1;i>0;i--){const j=Math.floor(Math.random()*(i+1));[b[i],b[j]]=[b[j],b[i]];}return b;}

      // spike detector: a return whose abs is > k * median-abs-return
      function spikeFlags(prices:number[], k=5):number[]{
        const rets:number[]=[]; for(let i=1;i<prices.length;i++) rets.push(prices[i]/prices[i-1]-1);
        const absr=rets.map(Math.abs).sort((a,b)=>a-b);
        const med=absr[Math.floor(absr.length/2)]||1e-9;
        return rets.map(r=>Math.abs(r) > k*med ? 1 : 0);
      }

      const A = await poolT(symA);
      const B = await poolT(symB);
      if(A.prices.length<3000 || B.prices.length<3000)
        return new Response(JSON.stringify({error:`insufficient ticks A=${A.prices.length} B=${B.prices.length}`}),{headers:CORS});

      // ---- TEST 1: cross-instrument spike co-movement ----
      // align by min length, count co-occurrences within a small window, z vs shuffled
      const fa=spikeFlags(A.prices), fb=spikeFlags(B.prices);
      const L=Math.min(fa.length,fb.length);
      const a=fa.slice(-L), b=fb.slice(-L);
      function coCount(x:number[],y:number[],win=3){ let c=0; for(let i=0;i<x.length;i++){ if(x[i]){ for(let j=Math.max(0,i-win);j<=Math.min(y.length-1,i+win);j++){ if(y[j]){c++;break;} } } } return c; }
      const realCo=coCount(a,b);
      const coNull:number[]=[]; for(let t=0;t<trials;t++) coNull.push(coCount(a,shuffle(b)));
      const coZ=std(coNull)>0?(realCo-mean(coNull))/std(coNull):0;

      // ---- TEST 2: drift-phase direction predictability ----
      // remove spikes, look at sign autocorrelation of the remaining (drift) returns
      function driftSignAutocorr(prices:number[]){
        const rets:number[]=[]; for(let i=1;i<prices.length;i++) rets.push(prices[i]/prices[i-1]-1);
        const fl=spikeFlags(prices);
        const drift = rets.filter((_,i)=>!fl[i]); // non-spike returns
        const signs = drift.map(r=>r>0?1:0);
        const m=mean(signs); let num=0,den=0;
        for(let i=0;i<signs.length;i++) den+=(signs[i]-m)**2;
        for(let i=1;i<signs.length;i++) num+=(signs[i]-m)*(signs[i-1]-m);
        const ac = den>0?num/den:0;
        // z vs shuffled signs
        const nl:number[]=[]; for(let t=0;t<trials;t++){ const sh=shuffle(signs); let n2=0; for(let i=1;i<sh.length;i++) n2+=(sh[i]-m)*(sh[i-1]-m); nl.push(den>0?n2/den:0); }
        const z=std(nl)>0?(ac-mean(nl))/std(nl):0;
        return {ac:+ac.toFixed(4), z:+z.toFixed(2), n:signs.length};
      }
      const driftA=driftSignAutocorr(A.prices);

      // ---- TEST 3: post-spike behavior ----
      // after a spike, is the next drift-return's sign biased? (mean sign vs 0.5, z)
      function postSpikeBias(prices:number[]){
        const rets:number[]=[]; for(let i=1;i<prices.length;i++) rets.push(prices[i]/prices[i-1]-1);
        const fl=spikeFlags(prices);
        const after:number[]=[];
        for(let i=0;i<fl.length-1;i++){ if(fl[i] && !fl[i+1]) after.push(rets[i+1]>0?1:0); }
        if(after.length<20) return {bias:0,z:0,n:after.length};
        const p=mean(after); // fraction up after spike
        // z vs 0.5 (binomial)
        const se=Math.sqrt(0.25/after.length);
        const z=se>0?(p-0.5)/se:0;
        return {bias:+p.toFixed(3), z:+z.toFixed(2), n:after.length};
      }
      const postA=postSpikeBias(A.prices);

      function verdict(z:number){ return Math.abs(z)<3?"no structure (|z|<3)":(z>0?"STRUCTURE z="+z.toFixed(1):"inverse z="+z.toFixed(1)); }

      return new Response(JSON.stringify({
        symbols:{a:symA,b:symB}, ticks:{a:A.prices.length,b:B.prices.length},
        test1_cross_spike_comovement:{ real_cooccur:realCo, null_mean:+mean(coNull).toFixed(1), z:+coZ.toFixed(2), verdict:verdict(coZ) },
        test2_drift_direction:{ ...driftA, verdict:verdict(driftA.z) },
        test3_post_spike_bias:{ ...postA, verdict:verdict(postA.z) },
        note:"Tests Boom/Crash/Jump on their own design: do paired instruments spike together, is the drift-phase directional, is post-spike move biased?",
      }, null, 2), { headers: CORS });
    }
  }

  // ── POST-SPIKE DRIFT-WINDOW STRATEGY SIM ────────────────────
  // Tests Samuel's idea: after a spike fires, spike-risk is LOWEST,
  // so ride the engineered drift (Boom=down, Crash=up) for a safe
  // window, then EXIT before the next spike can hit. Includes:
  //  (1) safe-window measurement: hazard of next spike vs ticks-since-spike
  //  (2) drift captured in window
  //  (3) full P&L sim WITH spread + actual spike-gap losses if caught
  {
    const _u = new URL(req.url);
    if (_u.searchParams.get("action") === "drift_window") {
      const sym = _u.searchParams.get("symbol") || "BOOM500";
      const windows = Math.min(parseInt(_u.searchParams.get("windows") || "8"), 12);
      const holdTicks = parseInt(_u.searchParams.get("hold") || "0"); // 0 = auto from hazard
      const spreadPips = parseFloat(_u.searchParams.get("spread") || "0"); // price-fraction override
      // Boom drifts DOWN (trade short), Crash drifts UP (trade long). Detect from name.
      const isBoom = sym.toUpperCase().includes("BOOM");
      const isCrash = sym.toUpperCase().includes("CRASH");
      const driftDir = isBoom ? -1 : isCrash ? +1 : 0; // -1 short, +1 long

      const skip = parseInt(_u.searchParams.get("skip") || "0");
      async function poolT(s:string){ let prices:number[]=[]; let end:any="latest";
        // replication: skip back `skip` windows first to land on a different sample
        for(let k=0;k<skip;k++){ const r0=await fetchTicksWithTimes(s,5000,end); if(r0.times&&r0.times.length) end=r0.times[0]-1; else break; await new Promise(r=>setTimeout(r,200)); }
        for(let w=0;w<windows;w++){ const res=await fetchTicksWithTimes(s,5000,end); if(!res.prices||res.prices.length<200) break;
          prices=res.prices.concat(prices); if(res.times&&res.times.length) end=res.times[0]-1; else break; await new Promise(r=>setTimeout(r,250)); }
        return prices;
      }
      const mean=(a:number[])=>a.reduce((x,y)=>x+y,0)/(a.length||1);

      const prices = await poolT(sym);
      if(prices.length<5000) return new Response(JSON.stringify({error:`only ${prices.length} ticks`}),{headers:CORS});

      // returns + spike detection (spike = |ret| > 5x median abs ret, in the drift-opposing direction)
      const rets:number[]=[]; for(let i=1;i<prices.length;i++) rets.push(prices[i]/prices[i-1]-1);
      const absSorted=rets.map(Math.abs).sort((a,b)=>a-b);
      const med=absSorted[Math.floor(absSorted.length/2)]||1e-9;
      const spikeThresh=5*med;
      // spike index = big move AGAINST the drift (Boom spike = big UP; Crash spike = big DOWN)
      const spikeIdx:number[]=[];
      for(let i=0;i<rets.length;i++){ if(Math.abs(rets[i])>spikeThresh && Math.sign(rets[i])===-driftDir) spikeIdx.push(i); }
      if(spikeIdx.length<10) return new Response(JSON.stringify({error:`only ${spikeIdx.length} spikes detected`}),{headers:CORS});

      // ---- (1) SAFE WINDOW: distribution of gaps between spikes ----
      const gaps:number[]=[]; for(let i=1;i<spikeIdx.length;i++) gaps.push(spikeIdx[i]-spikeIdx[i-1]);
      const gapsSorted=[...gaps].sort((a,b)=>a-b);
      const medGap=gapsSorted[Math.floor(gapsSorted.length/2)];
      const p10Gap=gapsSorted[Math.floor(gapsSorted.length*0.10)]; // 10% of gaps are shorter than this
      const p05Gap=gapsSorted[Math.floor(gapsSorted.length*0.05)];
      // a "safe" hold = something below p10 so we usually exit before next spike
      const autoHold = Math.max(5, Math.floor(p10Gap*0.5));
      const HOLD = holdTicks>0 ? holdTicks : autoHold;

      // ---- (2)+(3) STRATEGY SIM ----
      // After each spike, enter in driftDir at spikeIdx+1, hold HOLD ticks (or until next spike), exit.
      // P&L = driftDir * (exitPrice/entryPrice - 1) - spread. If a spike hits during hold, we eat the gap.
      const SPREAD = spreadPips>0 ? spreadPips : 2*med; // default ~2x median move as spread proxy
      let net=0, trades=0, wins=0, spikeHits=0, grossDrift=0;
      const spikeSet = new Set(spikeIdx);
      for(let s=0;s<spikeIdx.length-1;s++){
        const entryI = spikeIdx[s]+1;
        if(entryI>=prices.length-1) continue;
        const entryPrice = prices[entryI];
        let exitI = Math.min(entryI+HOLD, prices.length-1);
        let hitSpike=false; let gapPenalty=0;
        // BRUTAL: if a spike occurs within the hold, we get gapped THROUGH — eat the
        // full adverse spike move (no clean fill). exit at j+1 AND add the spike magnitude.
        for(let j=entryI; j<exitI; j++){ if(spikeSet.has(j)){ exitI=j+1; hitSpike=true; gapPenalty=Math.abs(rets[j]); break; } }
        const exitPrice = prices[exitI];
        const raw = driftDir*(exitPrice/entryPrice - 1);
        const pnl = raw - SPREAD - gapPenalty;
        net+=pnl; trades++; grossDrift+=raw; if(pnl>0)wins++; if(hitSpike)spikeHits++;
      }

      const netPerTrade = trades? net/trades : 0;
      const grossPerTrade = trades? grossDrift/trades : 0;
      const verdict = netPerTrade>0
        ? `POSITIVE net/trade ${netPerTrade.toExponential(3)} after spread — INVESTIGATE (rare!)`
        : `NEGATIVE net/trade ${netPerTrade.toExponential(3)} after spread — drift doesn't beat cost+spikes`;

      return new Response(JSON.stringify({
        symbol:sym, driftDir: driftDir<0?"SHORT (Boom drifts down)":driftDir>0?"LONG (Crash drifts up)":"none",
        ticks:prices.length, spikes_detected:spikeIdx.length,
        spike_gaps:{ median:medGap, p10:p10Gap, p05:p05Gap, note:"ticks between spikes; safe hold should be < p10" },
        hold_ticks_used:HOLD,
        spread_assumed:+SPREAD.toExponential(3),
        sim:{ trades, winRate:+(wins/trades).toFixed(3), spikeHitRate:+(spikeHits/trades).toFixed(3),
              gross_drift_per_trade:+grossPerTrade.toExponential(3),
              net_per_trade_after_spread:+netPerTrade.toExponential(3),
              total_net:+net.toExponential(3) },
        VERDICT: verdict,
        honest_note:"gross_drift is what you capture if NO spike hits and NO spread. net is reality. The spike-gap losses + spread are subtracted. If gross is positive but net negative, the drift is real but eaten by costs/spikes.",
      }, null, 2), { headers: CORS });
    }
  }

  // ── PAIRS COINTEGRATION / MEAN-REVERSION TEST (Route 3) ─────
  // The market-neutral edge: if two correlated instruments' SPREAD
  // mean-reverts, you trade the spread (long one, short other) with
  // NO directional bet. Tests: hedge ratio (OLS), residual half-life
  // (Ornstein-Uhlenbeck), z vs shuffled null, + a spread-trade sim
  // netting BOTH legs' costs.
  {
    const _u = new URL(req.url);
    if (_u.searchParams.get("action") === "pairs_test") {
      const symA = _u.searchParams.get("a") || "frxEURUSD";
      const symB = _u.searchParams.get("b") || "frxGBPUSD";
      const gran = parseInt(_u.searchParams.get("gran") || "3600");
      const count = Math.min(parseInt(_u.searchParams.get("count") || "5000"), 5000);
      const trials = parseInt(_u.searchParams.get("trials") || "30");
      const entryZ = parseFloat(_u.searchParams.get("entryz") || "2");
      const skip = parseInt(_u.searchParams.get("skip") || "0"); // windows to walk back for replication

      function fetchCandles(s:string, g:number, c:number, endEpoch:any="latest"):Promise<any[]>{
        return new Promise((resolve)=>{ const ws=new WebSocket("wss://ws.derivws.com/websockets/v3?app_id=1089");
          const to=setTimeout(()=>{ws.close();resolve([]);},25000);
          ws.onopen=()=>ws.send(JSON.stringify({ticks_history:s,style:"candles",granularity:g,count:c,end:endEpoch,adjust_start_time:1}));
          ws.onmessage=(e:any)=>{const d=JSON.parse(e.data); if(d.candles){clearTimeout(to);ws.close();resolve(d.candles);} if(d.error){clearTimeout(to);ws.close();resolve([]);}};
          ws.onerror=()=>{clearTimeout(to);resolve([]);}; });
      }
      const mean=(a:number[])=>a.reduce((x,y)=>x+y,0)/(a.length||1);
      const std=(a:number[])=>{const m=mean(a);return Math.sqrt(a.reduce((x,y)=>x+(y-m)**2,0)/(a.length||1));};
      function shuffle(a:number[]){const b=[...a];for(let i=b.length-1;i>0;i--){const j=Math.floor(Math.random()*(i+1));[b[i],b[j]]=[b[j],b[i]];}return b;}

      const endEpoch = skip>0 ? Math.floor(Date.now()/1000) - skip*count*gran : "latest";
      const [cA,cB] = await Promise.all([fetchCandles(symA,gran,count,endEpoch), fetchCandles(symB,gran,count,endEpoch)]);
      if(cA.length<200||cB.length<200) return new Response(JSON.stringify({error:`candles A=${cA.length} B=${cB.length}`}),{headers:CORS});

      // align by epoch
      const mapB=new Map<number,number>(); for(const c of cB) mapB.set(c.epoch, parseFloat(c.close));
      const pa:number[]=[], pb:number[]=[];
      for(const c of cA){ const b=mapB.get(c.epoch); if(b!==undefined){ pa.push(parseFloat(c.close)); pb.push(b); } }
      const n=pa.length;
      if(n<200) return new Response(JSON.stringify({error:`only ${n} aligned bars`}),{headers:CORS});

      // log prices for cointegration
      const la=pa.map(Math.log), lb=pb.map(Math.log);
      // OLS hedge ratio: la = alpha + beta*lb
      const mlb=mean(lb), mla=mean(la);
      let cov=0,varb=0; for(let i=0;i<n;i++){ cov+=(lb[i]-mlb)*(la[i]-mla); varb+=(lb[i]-mlb)**2; }
      const beta=varb>0?cov/varb:0; const alpha=mla-beta*mlb;
      // residual (spread)
      const resid:number[]=[]; for(let i=0;i<n;i++) resid.push(la[i]-(alpha+beta*lb[i]));

      // Ornstein-Uhlenbeck mean-reversion: resid[t]-resid[t-1] = -theta*resid[t-1] + e
      // half-life = ln(2)/theta
      const dr:number[]=[], lr:number[]=[];
      for(let i=1;i<n;i++){ dr.push(resid[i]-resid[i-1]); lr.push(resid[i-1]); }
      const mlr=mean(lr), mdr=mean(dr);
      let c2=0,v2=0; for(let i=0;i<lr.length;i++){ c2+=(lr[i]-mlr)*(dr[i]-mdr); v2+=(lr[i]-mlr)**2; }
      const theta = v2>0? -(c2/v2) : 0;
      const halfLife = theta>0? Math.log(2)/theta : 999;

      // mean-reversion strength = lag1 autocorr of resid; z vs shuffled
      function acf1(s:number[]){const m=mean(s);let num=0,den=0;for(let i=0;i<s.length;i++)den+=(s[i]-m)**2;for(let i=1;i<s.length;i++)num+=(s[i]-m)*(s[i-1]-m);return den>0?num/den:0;}
      const residAc1=acf1(resid);
      const nullAc:number[]=[]; for(let t=0;t<trials;t++) nullAc.push(acf1(shuffle(resid)));
      // for mean-reversion we expect residAc1 < shuffled (negative-ish), but the KEY signal is
      // stationarity: does resid stay bounded? Use variance ratio: var(resid)/var(randomwalk-resid)
      // Simpler robust signal: z of (mean-reversion speed theta) vs shuffled-residual thetas
      // PROPER cointegration read: residual persistence vs the inputs' own persistence.
      // If resid_acf1 ~ 1.0 the spread is a random walk (NOT cointegrated).
      // Cointegration requires resid to revert FASTER than its components.
      const acfA = acf1(la), acfB = acf1(lb);
      const residPersist = residAc1;                 // ~1 = random walk spread
      const reversionGap = Math.min(acfA,acfB) - residPersist; // >0 means resid reverts faster than inputs
      // half-life must be short to be tradeable
      const isCointegrated = residPersist < 0.97 && halfLife < 100 && reversionGap > 0.01;
      const thetaZ = reversionGap; // report the gap as the signal (kept name for response)

      // ---- SPREAD-TRADE SIM (market-neutral) ----
      // z-score the residual on a rolling basis; enter when |z|>entryZ, exit at z~0.
      // pnl per trade = convergence captured MINUS spread on BOTH legs.
      const win=50; // rolling window for z
      const SPREAD_A = 0.0001/Math.exp(mla); // ~1 pip frac on A
      const SPREAD_B = 0.0001/Math.exp(mlb);
      const legCost = SPREAD_A + SPREAD_B; // pay both legs round trip
      let net=0,trades=0,wins=0; let inPos=0, entryResid=0, entrySign=0, entryMu=0, heldFor=0;
      const maxHold = Math.min(200, Math.max(20, Math.round(halfLife*2)));
      const oosStart = Math.max(win, Math.floor(n*0.7)); // OOS = last 30%
      for(let i=oosStart;i<n;i++){
        const wres=resid.slice(i-win,i); const mu=mean(wres), sd=std(wres);
        if(sd<=0) continue; const z=(resid[i]-mu)/sd;
        if(inPos===0){
          if(z>entryZ){ inPos=1; entrySign=-1; entryResid=resid[i]; entryMu=mu; heldFor=0; }
          else if(z<-entryZ){ inPos=1; entrySign=1; entryResid=resid[i]; entryMu=mu; heldFor=0; }
        } else {
          heldFor++;
          const reverted = (entrySign===-1 && resid[i]<=mu) || (entrySign===1 && resid[i]>=mu);
          const timedOut = heldFor>=maxHold;
          if(reverted || timedOut){
            // SIGNED pnl: profit if spread moved in our favor, LOSS if against.
            // entrySign=+1 means we are LONG spread (bet resid rises): pnl = (resid_now - entry)
            // entrySign=-1 means SHORT spread (bet resid falls):       pnl = (entry - resid_now)
            const move = entrySign===1 ? (resid[i]-entryResid) : (entryResid-resid[i]);
            const pnl = move - legCost;   // can be negative
            net+=pnl; trades++; if(pnl>0)wins++; inPos=0;
          }
        }
      }
      const netPerTrade = trades? net/trades : 0;

      const verdict = (isCointegrated && netPerTrade>0)
        ? `COINTEGRATED + tradeable: resid_acf1=${residPersist.toFixed(4)}, halfLife=${halfLife.toFixed(1)} bars, net/trade ${netPerTrade.toExponential(3)} — REAL market-neutral edge, INVESTIGATE`
        : (isCointegrated ? `cointegrated (acf=${residPersist.toFixed(4)}, HL=${halfLife.toFixed(1)}) but net/trade ${netPerTrade.toExponential(3)} — spread eats it`
                    : `NOT cointegrated (resid_acf1=${residPersist.toFixed(4)} ~ random walk) — no market-neutral edge`);

      return new Response(JSON.stringify({
        pair:{a:symA,b:symB}, aligned_bars:n, granularity_sec:gran,
        hedge_ratio_beta:+beta.toFixed(4),
        mean_reversion:{ resid_acf1:+residAc1.toFixed(4), inputs_acf1:{a:+acfA.toFixed(4),b:+acfB.toFixed(4)}, reversion_gap:+reversionGap.toFixed(4), half_life_bars:+halfLife.toFixed(1), is_cointegrated:isCointegrated },
        spread_trade_sim:{ entryZ, trades, winRate:trades?+(wins/trades).toFixed(3):0, leg_cost:+legCost.toExponential(3), net_per_trade:+netPerTrade.toExponential(3), total_net:+net.toExponential(3) },
        VERDICT: verdict,
      }, null, 2), { headers: CORS });
    }
  }

  // ── VOLATILITY-STRATEGY VALIDATION (Layer 2 gate) ───────────
  // Before building ANY vol-based bot, validate the edge is profitable.
  // Three strategies, all OOS (last 30%), all spread-deducted:
  //  S1 breakout in high-vol hours | S2 momentum only-in-high-vol-hours
  //  S3 inverse-vol sizing (Sharpe check — cannot create +EV from 0-EV)
  {
    const _u = new URL(req.url);
    if (_u.searchParams.get("action") === "vol_strat") {
      const sym = _u.searchParams.get("symbol") || "frxEURUSD";
      const gran = parseInt(_u.searchParams.get("gran") || "3600");
      const count = Math.min(parseInt(_u.searchParams.get("count") || "5000"), 5000);
      const skip = parseInt(_u.searchParams.get("skip") || "0");
      const rangeN = parseInt(_u.searchParams.get("rangeN") || "10");
      const holdK = parseInt(_u.searchParams.get("holdK") || "5");

      function fetchCandles(s:string,g:number,c:number,end:any="latest"):Promise<any[]>{
        return new Promise((resolve)=>{ const ws=new WebSocket("wss://ws.derivws.com/websockets/v3?app_id=1089");
          const to=setTimeout(()=>{ws.close();resolve([]);},25000);
          ws.onopen=()=>ws.send(JSON.stringify({ticks_history:s,style:"candles",granularity:g,count:c,end,adjust_start_time:1}));
          ws.onmessage=(e:any)=>{const d=JSON.parse(e.data); if(d.candles){clearTimeout(to);ws.close();resolve(d.candles);} if(d.error){clearTimeout(to);ws.close();resolve([]);}};
          ws.onerror=()=>{clearTimeout(to);resolve([]);}; });
      }
      const mean=(a:number[])=>a.reduce((x,y)=>x+y,0)/(a.length||1);
      const std=(a:number[])=>{const m=mean(a);return Math.sqrt(a.reduce((x,y)=>x+(y-m)**2,0)/(a.length||1));};

      const endEpoch = skip>0 ? Math.floor(Date.now()/1000) - skip*count*gran : "latest";
      const candles = await fetchCandles(sym,gran,count,endEpoch);
      if(candles.length<300) return new Response(JSON.stringify({error:`only ${candles.length} candles`}),{headers:CORS});

      const close=candles.map((c:any)=>parseFloat(c.close));
      const high=candles.map((c:any)=>parseFloat(c.high));
      const low=candles.map((c:any)=>parseFloat(c.low));
      const epoch=candles.map((c:any)=>c.epoch);
      const N=close.length;
      const rets:number[]=[]; for(let i=1;i<N;i++) rets.push(Math.log(close[i]/close[i-1]));

      // realistic spread ~1 pip fraction (forex) / proportional for others
      const px0 = close[Math.floor(N/2)];
      const SPREAD = (sym.startsWith("fr")||sym.startsWith("cry")) ? 0.0001/px0 : 0.0002;

      // high-vol hours: compute mean |ret| per UTC hour, mark top-tercile hours
      const hourAbs:Record<number,number[]> = {};
      for(let i=0;i<rets.length;i++){ const h=new Date(epoch[i+1]*1000).getUTCHours(); (hourAbs[h]||(hourAbs[h]=[])).push(Math.abs(rets[i])); }
      const hourMean:Record<number,number> = {}; for(const h in hourAbs) hourMean[+h]=mean(hourAbs[h]);
      const hmVals=Object.values(hourMean).sort((a,b)=>a-b);
      const hiCut = hmVals[Math.floor(hmVals.length*0.66)] || 0;
      const isHiHour=(i:number)=> (hourMean[new Date(epoch[i+1]*1000).getUTCHours()]||0) >= hiCut;

      const oosStart=Math.floor(N*0.7);

      // ── S1: breakout in high-vol hours ──
      function s1(){
        let net=0,trades=0,wins=0; const pnls:number[]=[];
        for(let i=Math.max(rangeN,oosStart); i<N-holdK; i++){
          if(!isHiHour(i-1)) continue;
          const hh=Math.max(...high.slice(i-rangeN,i)), ll=Math.min(...low.slice(i-rangeN,i));
          let dir=0; if(close[i]>hh) dir=1; else if(close[i]<ll) dir=-1;
          if(dir===0) continue;
          const exit=Math.min(i+holdK,N-1);
          const raw=dir*(close[exit]/close[i]-1);
          const pnl=raw-SPREAD; net+=pnl; trades++; if(pnl>0)wins++; pnls.push(pnl);
        }
        const npt=trades?net/trades:0; const sh=pnls.length>1&&std(pnls)>0?mean(pnls)/std(pnls):0;
        return {trades,winRate:trades?+(wins/trades).toFixed(3):0,net_per_trade:+npt.toExponential(3),sharpe:+sh.toFixed(3)};
      }
      // ── S2: momentum (go with last bar) ONLY in high-vol hours ──
      function s2(){
        let net=0,trades=0,wins=0; const pnls:number[]=[];
        for(let i=Math.max(2,oosStart); i<N-holdK; i++){
          if(!isHiHour(i-1)) continue;
          const dir = rets[i-1]>0?1:-1;
          const exit=Math.min(i+holdK,N-1);
          const raw=dir*(close[exit]/close[i]-1);
          const pnl=raw-SPREAD; net+=pnl; trades++; if(pnl>0)wins++; pnls.push(pnl);
        }
        const npt=trades?net/trades:0; const sh=pnls.length>1&&std(pnls)>0?mean(pnls)/std(pnls):0;
        return {trades,winRate:trades?+(wins/trades).toFixed(3):0,net_per_trade:+npt.toExponential(3),sharpe:+sh.toFixed(3)};
      }
      // ── S3: inverse-vol sizing on a buy-and-hold-ish exposure (Sharpe check) ──
      // size_t = 1/recent_vol; "return" = size * next_ret. Measures risk-adjusted, not +EV.
      function s3(){
        const w=20; const sized:number[]=[]; const unsized:number[]=[];
        for(let i=Math.max(w,oosStart); i<rets.length; i++){
          const v=std(rets.slice(i-w,i))||1e-9; const size=Math.min(5, 0.0005/v); // cap leverage
          sized.push(size*rets[i]); unsized.push(rets[i]);
        }
        const shSized = std(sized)>0?mean(sized)/std(sized):0;
        const shUnsized = std(unsized)>0?mean(unsized)/std(unsized):0;
        return {bars:sized.length, sharpe_invvol:+shSized.toFixed(4), sharpe_flat:+shUnsized.toFixed(4),
                note:"inverse-vol sizing changes risk-adjusted return, NOT mean edge. mean stays ~0 if direction random."};
      }

      const r1=s1(), r2=s2(), r3=s3();
      const ranked=[{strat:"S1_breakout",...r1},{strat:"S2_momentum_hivol",...r2}]
        .sort((a:any,b:any)=> (b.net_per_trade||0)-(a.net_per_trade||0));

      return new Response(JSON.stringify({
        symbol:sym, granularity_sec:gran, candles:N, oos_bars:N-oosStart, spread_assumed:+SPREAD.toExponential(3),
        hi_vol_hour_cutoff:+hiCut.toExponential(3),
        S1_breakout_hivol:r1, S2_momentum_hivol:r2, S3_invvol_sizing:r3,
        RANKED_directional: ranked,
        honest_note:"S1/S2 must show + net_per_trade OOS across MULTIPLE windows (vary skip) to be real. One positive window = noise. S3 cannot create +EV; it only reshapes risk.",
      }, null, 2), { headers: CORS });
    }
  }

  // ── LIVE SIMULATION SNAPSHOT (forward-test, all instruments) ─
  {
    const _u = new URL(req.url);
    if (_u.searchParams.get("action") === "live_sim") {
      const symsParam = _u.searchParams.get("symbols") ||
        "R_75,R_100,BOOM500,BOOM1000,CRASH500,CRASH1000,JD50,JD100,frxEURUSD,frxGBPUSD,frxXAUUSD,frxXAGUSD,cryBTCUSD,cryETHUSD";
      const gran = parseInt(_u.searchParams.get("gran") || "3600");
      const count = Math.min(parseInt(_u.searchParams.get("count") || "1000"), 5000);
      const rangeN = parseInt(_u.searchParams.get("rangeN") || "10");
      const holdK = parseInt(_u.searchParams.get("holdK") || "5");
      const syms = symsParam.split(",").map((s)=>s.trim());

      function fetchCandles(s, g, c) {
        return new Promise((resolve)=>{ const ws=new WebSocket("wss://ws.derivws.com/websockets/v3?app_id=1089");
          const to=setTimeout(()=>{ws.close();resolve([]);},20000);
          ws.onopen=()=>ws.send(JSON.stringify({ticks_history:s,style:"candles",granularity:g,count:c,end:"latest",adjust_start_time:1}));
          ws.onmessage=(e)=>{const d=JSON.parse(e.data); if(d.candles){clearTimeout(to);ws.close();resolve(d.candles);} if(d.error){clearTimeout(to);ws.close();resolve([]);}};
          ws.onerror=()=>{clearTimeout(to);resolve([]);}; });
      }
      const mean=(a)=>a.reduce((x,y)=>x+y,0)/(a.length||1);
      const std=(a)=>{const m=mean(a);return Math.sqrt(a.reduce((x,y)=>x+(y-m)**2,0)/(a.length||1));};
      function shuffle(a){const b=[...a];for(let i=b.length-1;i>0;i--){const j=Math.floor(Math.random()*(i+1));[b[i],b[j]]=[b[j],b[i]];}return b;}
      function acf1(s){const m=mean(s);let nu=0,de=0;for(let i=0;i<s.length;i++)de+=(s[i]-m)**2;for(let i=1;i<s.length;i++)nu+=(s[i]-m)*(s[i-1]-m);return de>0?nu/de:0;}

      const nowEpoch = Math.floor(Date.now()/1000);
      const results = {};
      for (const sym of syms) {
        const candles = await fetchCandles(sym, gran, count);
        if(candles.length<rangeN+holdK+50){ results[sym]={error:`only ${candles.length} candles`}; continue; }
        const close=candles.map((c)=>parseFloat(c.close));
        const high=candles.map((c)=>parseFloat(c.high));
        const low=candles.map((c)=>parseFloat(c.low));
        const N=close.length;
        const rets=[]; for(let i=1;i<N;i++) rets.push(Math.log(close[i]/close[i-1]));
        const px0=close[N-1];
        const SPREAD=(sym.startsWith("fr")||sym.startsWith("cry"))?0.0001/px0:0.0002;

        const hh=Math.max(...high.slice(N-1-rangeN,N-1)), ll=Math.min(...low.slice(N-1-rangeN,N-1));
        let signal="FLAT"; if(close[N-1]>hh) signal="LONG"; else if(close[N-1]<ll) signal="SHORT";

        let net=0,trades=0,wins=0;
        for(let i=rangeN;i<N-holdK;i++){
          const h2=Math.max(...high.slice(i-rangeN,i)), l2=Math.min(...low.slice(i-rangeN,i));
          let dir=0; if(close[i]>h2)dir=1; else if(close[i]<l2)dir=-1;
          if(dir===0) continue;
          const exit=Math.min(i+holdK,N-1);
          const pnl=dir*(close[exit]/close[i]-1)-SPREAD;
          net+=pnl; trades++; if(pnl>0)wins++;
        }
        const dirZ=(()=>{const r=acf1(rets);const ns=[];for(let t=0;t<15;t++)ns.push(acf1(shuffle(rets)));const m=mean(ns),s=std(ns);return s>0?(r-m)/s:0;})();
        const volZ=(()=>{const ar=rets.map(Math.abs);const r=acf1(ar);const ns=[];for(let t=0;t<15;t++)ns.push(acf1(shuffle(ar)));const m=mean(ns),s=std(ns);return s>0?(r-m)/s:0;})();

        results[sym]={
          signal,
          last_price:+px0.toFixed(6),
          backtest_on_pulled:{ trades, winRate:trades?+(wins/trades).toFixed(3):0, net_per_trade:trades?+(net/trades).toExponential(3):0 },
          live_structure:{ dir_z:+dirZ.toFixed(2), vol_z:+volZ.toFixed(2) },
        };
        await new Promise((r)=>setTimeout(r,150));
      }

      return new Response(JSON.stringify({
        snapshot_epoch: nowEpoch,
        snapshot_utc: new Date(nowEpoch*1000).toISOString(),
        granularity_sec: gran, candles_per_symbol: count,
        strategy: `breakout(rangeN=${rangeN}, holdK=${holdK})`,
        results,
        note:"Run repeatedly. Each call is FRESH live data. signal = what the strategy says now.",
      }, null, 2), { headers: CORS });
    }
  }

  // ── TREND-FOLLOWING TEST (Time-Series Momentum) ─────────────
  {
    const _u = new URL(req.url);
    if (_u.searchParams.get("action") === "trend_test") {
      const sym = _u.searchParams.get("symbol") || "frxXAUUSD";
      const gran = parseInt(_u.searchParams.get("gran") || "86400");
      const count = Math.min(parseInt(_u.searchParams.get("count") || "5000"), 5000);
      const holdD = parseInt(_u.searchParams.get("hold") || "20");
      const costBps = parseFloat(_u.searchParams.get("cost") || "5");

      function fetchCandles(s,g,c){
        return new Promise((resolve)=>{ const ws=new WebSocket("wss://ws.derivws.com/websockets/v3?app_id=1089");
          const to=setTimeout(()=>{ws.close();resolve([]);},25000);
          ws.onopen=()=>ws.send(JSON.stringify({ticks_history:s,style:"candles",granularity:g,count:c,end:"latest",adjust_start_time:1}));
          ws.onmessage=(e)=>{const d=JSON.parse(e.data); if(d.candles){clearTimeout(to);ws.close();resolve(d.candles);} if(d.error){clearTimeout(to);ws.close();resolve([]);}};
          ws.onerror=()=>{clearTimeout(to);resolve([]);}; });
      }
      const mean=(a)=>a.reduce((x,y)=>x+y,0)/(a.length||1);
      const std=(a)=>{const m=mean(a);return Math.sqrt(a.reduce((x,y)=>x+(y-m)**2,0)/(a.length||1));};

      const candles = await fetchCandles(sym,gran,count);
      if(candles.length<300) return new Response(JSON.stringify({error:`only ${candles.length} daily candles`}),{headers:CORS});
      const close=candles.map((c)=>parseFloat(c.close));
      const epoch=candles.map((c)=>c.epoch);
      const N=close.length;
      const dailyRet=[]; for(let i=1;i<N;i++) dailyRet.push(close[i]/close[i-1]-1);
      const cost=costBps/10000;
      const histDays=((epoch[N-1]-epoch[0])/86400).toFixed(0);

      function realizedVol(i){ const w=dailyRet.slice(Math.max(0,i-20),i); return std(w)||1e-9; }
      const targetVol=0.01;

      function runTSM(lookback){
        const oosStart=Math.max(lookback+20, Math.floor(N*0.5));
        const pnls=[]; let wins=0, trades=0;
        for(let i=oosStart;i<N-holdD;i+=holdD){
          const pastRet = close[i]/close[i-lookback]-1;
          const dir = pastRet>0?1:-1;
          const size = Math.min(3, targetVol/realizedVol(i));
          const fwd = close[i+holdD]/close[i]-1;
          const gross = dir*fwd*size;
          const pnl = gross - cost*size;
          pnls.push(pnl); trades++; if(pnl>0)wins++;
        }
        if(trades<5) return {lookback_days:lookback, trades, note:"too few"};
        const m=mean(pnls), s=std(pnls);
        const sharpe = s>0? (m/s)*Math.sqrt(12) : 0;
        const sk = s>0? mean(pnls.map(x=>((x-m)/s)**3)) : 0;
        return { lookback_days:lookback, trades, winRate:+(wins/trades).toFixed(3),
                 mean_pnl:+m.toExponential(3), ann_sharpe:+sharpe.toFixed(2), skew:+sk.toFixed(2),
                 total_net:+pnls.reduce((a,b)=>a+b,0).toFixed(4) };
      }

      const lbs=[21,63,126,252].filter(l=>l<N*0.4);
      const byLookback=lbs.map(runTSM);
      const valid=byLookback.filter((r)=>r.ann_sharpe!==undefined);
      const avgSharpe = valid.length? +mean(valid.map((r)=>r.ann_sharpe)).toFixed(2) : 0;
      const consistent = valid.length>0 && valid.every((r)=>r.ann_sharpe>0);

      return new Response(JSON.stringify({
        symbol:sym, granularity:"daily", candles:N, history_days:histDays, hold_days:holdD, cost_bps:costBps,
        method:"Time-Series Momentum (Moskowitz/Ooi/Pedersen 2012), vol-scaled, OOS second-half",
        by_lookback: byLookback,
        avg_ann_sharpe: avgSharpe,
        all_lookbacks_positive: consistent,
        verdict: consistent && avgSharpe>0.3
          ? `TREND EDGE PRESENT: avg Sharpe ${avgSharpe}, positive across all horizons`
          : (avgSharpe>0 ? `weak/mixed: avg Sharpe ${avgSharpe}` : `no trend edge (avg Sharpe ${avgSharpe})`),
        note:"Real TSM Sharpe ~0.4, MODEST. Look for CONSISTENCY across lookbacks + instruments, not big numbers.",
      }, null, 2), { headers: CORS });
    }
  }

  // ── TIMI SIGNAL ENGINE (server-side brain, NO execution) ────
  {
    const _u = new URL(req.url);
    if (_u.searchParams.get("action") === "signal") {
      const sym = _u.searchParams.get("symbol") || "BTCUSDT";
      const limit = 400;
      const dataUrl = `https://data-api.binance.vision/api/v3/klines?symbol=${sym}&interval=1d&limit=${limit}`;
      let closes = [];
      let dates = [];
      try {
        const resp = await fetch(dataUrl);
        const raw = await resp.json();
        if (!Array.isArray(raw) || raw.length < 300) {
          return new Response(JSON.stringify({error:`insufficient data for ${sym}: ${Array.isArray(raw)?raw.length:0} bars`}), {headers:CORS});
        }
        closes = raw.map((b)=>parseFloat(b[4]));
        dates  = raw.map((b)=>new Date(b[0]).toISOString().slice(0,10));
      } catch(e) {
        return new Response(JSON.stringify({error:`fetch failed: ${e}`}), {headers:CORS});
      }
      const mean=(a)=>a.reduce((x,y)=>x+y,0)/(a.length||1);
      const std=(a)=>{const m=mean(a);return Math.sqrt(a.reduce((x,y)=>x+(y-m)**2,0)/(a.length||1));};
      const LOOKBACKS=[21,63,126,252], VOL_WINDOW=60, VOL_TARGET=0.40, SIZE_CAP=3.0;
      const n=closes.length, i=n-1;
      let up=0; const votes={};
      for(const lb of LOOKBACKS){
        const pr=closes[i]/closes[i-lb]-1;
        if(pr>0) up++;
        votes[`${lb}d`]={return_pct:+(pr*100).toFixed(1), vote: pr>0?"UP":"DOWN"};
      }
      let direction = up>2 ? "LONG" : (up<2 ? "SHORT" : "FLAT");
      const rets=[];
      for(let j=Math.max(1,n-VOL_WINDOW); j<n; j++) rets.push(Math.log(closes[j]/closes[j-1]));
      const annVol=std(rets)*Math.sqrt(365);
      const size=Math.min(SIZE_CAP, VOL_TARGET/Math.max(annVol,1e-4));
      return new Response(JSON.stringify({
        engine:"TIMI signal brain (no execution)",
        symbol:sym, date:dates[i], price:closes[i],
        SIGNAL:direction,
        size_multiple:+size.toFixed(2),
        bullish_lookbacks:`${up}/4`,
        votes,
        realized_vol_annual_pct:+(annVol*100).toFixed(1),
        interpretation: direction==="LONG"
          ? "Trend up — would hold long BTC (let winners run)."
          : direction==="SHORT"
          ? "Trend down — would go short/flat. This is where the edge lives (avoid the crash)."
          : "Mixed signal — would reduce/flat.",
        note:"SIGNAL ONLY. No trade placed. Feed to EA on VPS later for live trading.",
      }, null, 2), { headers: CORS });
    }
  }

  // ── MULTI-TIMEFRAME EDGE-MAP SWEEP ──────────────────────────
  // Fetches CANDLES (not ticks) at a given granularity → tests the
  // edge map (direction, volatility, timing) with null models + z.
  // Higher timeframes = more history, bigger moves vs spread.
  {
    const _u = new URL(req.url);
    if (_u.searchParams.get("action") === "edge_sweep") {
      const sym = _u.searchParams.get("symbol") || "frxEURUSD";
      const gran = parseInt(_u.searchParams.get("gran") || "3600"); // seconds; 3600=1h
      const count = Math.min(parseInt(_u.searchParams.get("count") || "5000"), 5000);
      const nullTrials = parseInt(_u.searchParams.get("trials") || "30");

      // ---- candle fetch ----
      function fetchCandles(s: string, granularity: number, cnt: number): Promise<any[]> {
        return new Promise((resolve) => {
          const ws = new WebSocket("wss://ws.derivws.com/websockets/v3?app_id=1089");
          const to = setTimeout(()=>{ws.close();resolve([]);}, 25000);
          ws.onopen = () => ws.send(JSON.stringify({ ticks_history:s, style:"candles", granularity, count:cnt, end:"latest", adjust_start_time:1 }));
          ws.onmessage = (e:any) => { const d=JSON.parse(e.data); if(d.candles){clearTimeout(to);ws.close();resolve(d.candles);} if(d.error){clearTimeout(to);ws.close();resolve([]);} };
          ws.onerror = () => { clearTimeout(to); resolve([]); };
        });
      }

      const candles = await fetchCandles(sym, gran, count);
      if (!candles || candles.length < 200) {
        return new Response(JSON.stringify({error:`only ${candles?.length||0} candles`, sym, gran}), {headers:CORS});
      }

      const close = candles.map((c:any)=>parseFloat(c.close));
      const high  = candles.map((c:any)=>parseFloat(c.high));
      const low   = candles.map((c:any)=>parseFloat(c.low));
      const epoch = candles.map((c:any)=>c.epoch);
      const N = close.length;
      const rets:number[]=[]; for(let i=1;i<N;i++) rets.push(Math.log(close[i]/close[i-1]));

      // ---- helpers ----
      const mean=(a:number[])=>a.reduce((x,y)=>x+y,0)/(a.length||1);
      const std=(a:number[])=>{const m=mean(a);return Math.sqrt(a.reduce((x,y)=>x+(y-m)**2,0)/(a.length||1));};
      function shuffle(a:number[]){const b=[...a];for(let i=b.length-1;i>0;i--){const j=Math.floor(Math.random()*(i+1));[b[i],b[j]]=[b[j],b[i]];}return b;}
      function acf(s:number[],lag:number){const m=mean(s);let num=0,den=0;for(let i=0;i<s.length;i++)den+=(s[i]-m)**2;for(let i=lag;i<s.length;i++)num+=(s[i]-m)*(s[i-lag]-m);return den>0?num/den:0;}

      // z-score of a real statistic vs its shuffled null distribution
      function zVsNull(realStat:number, statFn:(x:number[])=>number, series:number[]){
        const samp:number[]=[]; for(let t=0;t<nullTrials;t++) samp.push(statFn(shuffle(series)));
        const m=mean(samp), s=std(samp); return s>0?(realStat-m)/s:0;
      }

      // ---- A: DIRECTION ----
      const ac1 = acf(rets,1);
      const acZ = zVsNull(ac1, (x)=>acf(x,1), rets);
      const dirVerdict = Math.abs(acZ)<3 ? "no direction edge (z<3)"
                       : ac1>0 ? `TREND (ac=${ac1.toFixed(3)}, z=${acZ.toFixed(1)})`
                               : `MEAN-REVERT (ac=${ac1.toFixed(3)}, z=${acZ.toFixed(1)})`;

      // ---- B: VOLATILITY clustering ----
      const absr = rets.map(Math.abs);
      const volAc1 = acf(absr,1);
      const volZ = zVsNull(volAc1, (x)=>acf(x,1), absr);
      const volVerdict = volZ<3 ? "no vol-clustering (z<3)" : `VOL-CLUSTERING ac=${volAc1.toFixed(3)} z=${volZ.toFixed(1)} — real timing structure`;

      // ---- D: TIMING ----
      function groupDispersion(labels:number[], vals:number[], nGroups:number){
        const sum=new Array(nGroups).fill(0), cnt=new Array(nGroups).fill(0);
        for(let i=0;i<vals.length;i++){ const g=labels[i]%nGroups; sum[g]+=vals[i]; cnt[g]++; }
        const means=sum.map((s,i)=>cnt[i]>0?s/cnt[i]:0);
        return std(means);
      }
      const hours = rets.map((_,i)=> new Date(epoch[i+1]*1000).getUTCHours());
      const wdays = rets.map((_,i)=> new Date(epoch[i+1]*1000).getUTCDay());
      const hourDisp = groupDispersion(hours, absr, 24);
      const hourZ = (()=>{ const samp:number[]=[]; for(let t=0;t<nullTrials;t++){ samp.push(groupDispersion(shuffle(hours), absr, 24)); } const m=mean(samp),s=std(samp); return s>0?(hourDisp-m)/s:0; })();
      const wdayDisp = groupDispersion(wdays, absr, 7);
      const wdayZ = (()=>{ const samp:number[]=[]; for(let t=0;t<nullTrials;t++){ samp.push(groupDispersion(shuffle(wdays), absr, 7)); } const m=mean(samp),s=std(samp); return s>0?(wdayDisp-m)/s:0; })();
      const timingVerdict = (hourZ>3||wdayZ>3) ? `TIMING structure (hourZ=${hourZ.toFixed(1)}, wdayZ=${wdayZ.toFixed(1)})` : `no timing edge (hourZ=${hourZ.toFixed(1)}, wdayZ=${wdayZ.toFixed(1)})`;

      const span_days = N>1 ? ((epoch[N-1]-epoch[0])/86400).toFixed(1) : "0";
      const ranked = [
        {edge:"B_vol_clustering", z:+volZ.toFixed(2), verdict:volVerdict},
        {edge:"A_direction", z:+Math.abs(acZ).toFixed(2), verdict:dirVerdict},
        {edge:"D_timing_hour", z:+hourZ.toFixed(2), verdict:timingVerdict},
      ].sort((a,b)=>b.z-a.z);

      return new Response(JSON.stringify({
        symbol:sym, granularity_sec:gran, candles:N, history_days:span_days,
        A_direction:{ lag1_autocorr:+ac1.toFixed(4), z_vs_null:+acZ.toFixed(2), verdict:dirVerdict },
        B_volatility:{ vol_acf1:+volAc1.toFixed(4), z_vs_null:+volZ.toFixed(2), verdict:volVerdict },
        D_timing:{ hour_dispersion_z:+hourZ.toFixed(2), weekday_dispersion_z:+wdayZ.toFixed(2), verdict:timingVerdict },
        RANKED_BY_Z: ranked,
      }, null, 2), { headers: CORS });
    }
  }

  // ── BID-ASK BOUNCE KILLER TEST ──────────────────────────────
  // An 84% next-tick "edge" on forex is almost always bid-ask bounce:
  // ticks alternate bid/ask, creating mechanical negative autocorr that
  // a naive predictor exploits — but it's INSIDE the spread, untradeable.
  // Test: subsample every Nth tick (averages out the bounce). If the
  // accuracy collapses toward 50% as N grows, it was bounce (fake). If
  // it survives, it's real directional structure.
  {
    const _u = new URL(req.url);
    if (_u.searchParams.get("action") === "bounce_test") {
      const sym = _u.searchParams.get("symbol") || "frxEURUSD";
      const windows = Math.min(parseInt(_u.searchParams.get("windows") || "8"), 15);

      async function pool(s){ let prices=[]; let end="latest"; for(let w=0;w<windows;w++){ const res=await fetchTicksWithTimes(s,5000,end); if(!res.prices||res.prices.length<200) break; prices=res.prices.concat(prices); if(res.times&&res.times.length) end=res.times[0]-1; else break; await new Promise(r=>setTimeout(r,250)); } return prices; }

      const full = await pool(sym);
      if(full.length<5000) return new Response(JSON.stringify({error:`only ${full.length} ticks`}),{headers:CORS});

      // For a given stride, build the subsampled series, then run the same
      // last-3-sign predictor out-of-sample, report accuracy + lag1 autocorr.
      function evalStride(prices, stride){
        const px=[]; for(let i=0;i<prices.length;i+=stride) px.push(prices[i]);
        const rets=[]; for(let i=1;i<px.length;i++) rets.push(Math.log(px[i]/px[i-1]));
        const signs=rets.map(r=>r>0?1:0);
        // lag1 autocorr of returns
        const m=rets.reduce((a,b)=>a+b,0)/rets.length;
        let num=0,den=0; for(let i=0;i<rets.length;i++) den+=(rets[i]-m)**2; for(let i=1;i<rets.length;i++) num+=(rets[i]-m)*(rets[i-1]-m);
        const ac=den>0?num/den:0;
        // OOS last-3-sign predictor
        const split=Math.floor(signs.length*0.7);
        const pc={};
        const patt=i=>`${signs[i-1]}${signs[i-2]}${signs[i-3]}`;
        for(let i=3;i<split;i++){ const p=patt(i); (pc[p]||(pc[p]={up:0,tot:0})); pc[p].tot++; if(signs[i]===1)pc[p].up++; }
        let correct=0,total=0;
        for(let i=Math.max(split,3);i<signs.length;i++){ const c=pc[patt(i)]; if(!c||c.tot<10)continue; const pred=(c.up/c.tot)>=0.5?1:0; if(pred===signs[i])correct++; total++; }
        return { stride, n:px.length, lag1_autocorr:+ac.toFixed(4), oos_acc: total>0?+(correct/total).toFixed(4):0, test_cases:total };
      }

      const strides=[1,2,3,5,10,20,50];
      const results=strides.map(s=>evalStride(full,s));
      // verdict: does accuracy collapse toward 0.5 as stride grows?
      const acc1=results[0].oos_acc, accBig=results[results.length-1].oos_acc;
      const ac1=Math.abs(results[0].lag1_autocorr), acBig=Math.abs(results[results.length-1].lag1_autocorr);
      const collapsed = (acc1>0.6) && (Math.abs(accBig-0.5)<0.05);
      const verdict = collapsed
        ? `CONFIRMED BID-ASK BOUNCE: acc ${(acc1*100).toFixed(0)}%@stride1 → ${(accBig*100).toFixed(0)}%@stride${strides[strides.length-1]} (collapses to ~50% = artifact, UNTRADEABLE)`
        : (Math.abs(accBig-0.5)>0.05
            ? `SURVIVES subsampling: ${(accBig*100).toFixed(1)}% at stride ${strides[strides.length-1]} — investigate as possibly REAL`
            : `inconclusive`);

      return new Response(JSON.stringify({
        symbol:sym, ticks:full.length,
        note:"If oos_acc and |autocorr| fall toward 0.50 / 0 as stride increases, the tick-level edge was bid-ask bounce.",
        by_stride: results,
        VERDICT: verdict,
      }, null, 2), { headers: CORS });
    }
  }

  // ── PREDICTIVE-SIGNAL SWEEP (3 hypotheses, ranked) ──────────
  // H1 Volatility clustering: does |return| autocorrelate? (GARCH).
  //    Predicts WHEN volatility is high (timing/sizing), not direction.
  // H2 Next-move predictability: train a simple logistic-ish predictor
  //    on first 70% of ticks, TEST on held-out last 30%. Beating 50%
  //    out-of-sample = real directional structure. In-sample only = noise.
  // H3 Cross lead-lag: does symbol A's past move predict symbol B's next?
  {
    const _u = new URL(req.url);
    if (_u.searchParams.get("action") === "predict_test") {
      const sym = _u.searchParams.get("symbol") || "R_100";
      const partner = _u.searchParams.get("partner") || "R_75";
      const windows = Math.min(parseInt(_u.searchParams.get("windows") || "8"), 15);

      async function pool(s: string): Promise<number[]> {
        let prices:number[]=[]; let end:string|number="latest";
        for(let w=0;w<windows;w++){
          const res=await fetchTicksWithTimes(s,5000,end);
          if(!res.prices||res.prices.length<200) break;
          prices=res.prices.concat(prices);
          if(res.times&&res.times.length) end=res.times[0]-1; else break;
          await new Promise(r=>setTimeout(r,250));
        }
        return prices;
      }

      const px = await pool(sym);
      if (px.length<2000) return new Response(JSON.stringify({error:`only ${px.length} ticks`}),{headers:CORS});
      const rets:number[]=[]; for(let i=1;i<px.length;i++) rets.push(Math.log(px[i]/px[i-1]));
      const signs = rets.map(r=> r>0?1:0);

      // ── H1: volatility clustering — autocorr of |returns| at lags 1,5,10 ──
      const absr = rets.map(Math.abs);
      const am = absr.reduce((a,b)=>a+b,0)/absr.length;
      function acf(series:number[], lag:number){
        const m=series.reduce((a,b)=>a+b,0)/series.length;
        let num=0,den=0;
        for(let i=0;i<series.length;i++) den+=(series[i]-m)**2;
        for(let i=lag;i<series.length;i++) num+=(series[i]-m)*(series[i-lag]-m);
        return den>0? num/den : 0;
      }
      const volAcf1=acf(absr,1), volAcf5=acf(absr,5), volAcf10=acf(absr,10);
      const h1signal = volAcf1; // >0.05 = meaningful clustering
      const h1verdict = volAcf1>0.1 ? `STRONG vol-clustering (acf1=${volAcf1.toFixed(3)}) — timing edge EXISTS` :
                        volAcf1>0.04 ? `mild vol-clustering (acf1=${volAcf1.toFixed(3)})` :
                                       `no vol-clustering (acf1=${volAcf1.toFixed(3)})`;

      // ── H2: out-of-sample next-direction predictability ──
      // Features: last 5 sign bits + last 3 normalized returns. Predict next sign.
      // Train = first 70%, Test = last 30%. Compare test accuracy vs 50%.
      const split = Math.floor(rets.length*0.7);
      // simple frequency predictor: P(up | last3 signs pattern) learned on train
      const pattCount: Record<string,{up:number,tot:number}> = {};
      function patt(i:number){ return `${signs[i-1]}${signs[i-2]}${signs[i-3]}`; }
      for(let i=3;i<split;i++){ const p=patt(i); (pattCount[p] ||= {up:0,tot:0}); pattCount[p].tot++; if(signs[i]===1)pattCount[p].up++; }
      let correct=0,total=0;
      for(let i=split;i<signs.length;i++){
        if(i<3) continue;
        const p=patt(i); const c=pattCount[p];
        if(!c||c.tot<10) continue;
        const pred = (c.up/c.tot)>=0.5 ?1:0;
        if(pred===signs[i]) correct++;
        total++;
      }
      const oosAcc = total>0? correct/total : 0.5;
      const h2signal = Math.abs(oosAcc-0.5);
      const h2verdict = total<50 ? `inconclusive (only ${total} test cases)` :
                        oosAcc>0.53 ? `PREDICTIVE out-of-sample: ${(oosAcc*100).toFixed(1)}% (>50%!) — real edge` :
                        oosAcc<0.47 ? `inversely predictive ${(oosAcc*100).toFixed(1)}% — also exploitable` :
                                      `NO edge: ${(oosAcc*100).toFixed(1)}% ≈ 50% (random, as expected)`;

      // ── H3: cross lead-lag — does partner's past predict sym's next sign? ──
      const ppx = await pool(partner);
      let h3verdict="partner data insufficient"; let h3signal=0; let leadCorr=0;
      if(ppx.length>2000){
        const prets:number[]=[]; for(let i=1;i<ppx.length;i++) prets.push(Math.log(ppx[i]/ppx[i-1]));
        const L=Math.min(rets.length,prets.length);
        const a=rets.slice(-L), b=prets.slice(-L);
        // correlation of b[t-1] (partner past) with a[t] (sym now)
        const ma=a.reduce((x,y)=>x+y,0)/L, mb=b.reduce((x,y)=>x+y,0)/L;
        let num=0,da=0,db=0;
        for(let i=1;i<L;i++){ num+=(b[i-1]-mb)*(a[i]-ma); da+=(a[i]-ma)**2; db+=(b[i-1]-mb)**2; }
        leadCorr = (da>0&&db>0)? num/Math.sqrt(da*db) : 0;
        h3signal=Math.abs(leadCorr);
        h3verdict = Math.abs(leadCorr)>0.05 ? `LEAD-LAG signal: ${partner}→${sym} corr=${leadCorr.toFixed(3)} — exploitable` :
                                              `no lead-lag (corr=${leadCorr.toFixed(3)})`;
      }

      // rank
      const ranked = [
        {hypothesis:"H1_vol_clustering", signal:+h1signal.toFixed(4), verdict:h1verdict},
        {hypothesis:"H2_oos_direction",  signal:+h2signal.toFixed(4), verdict:h2verdict},
        {hypothesis:"H3_lead_lag",       signal:+h3signal.toFixed(4), verdict:h3verdict},
      ].sort((x,y)=>y.signal-x.signal);

      return new Response(JSON.stringify({
        symbol:sym, partner, ticks:px.length,
        H1_vol_clustering:{ acf_lag1:+volAcf1.toFixed(4), acf_lag5:+volAcf5.toFixed(4), acf_lag10:+volAcf10.toFixed(4), verdict:h1verdict },
        H2_oos_direction:{ test_cases:total, oos_accuracy:+oosAcc.toFixed(4), verdict:h2verdict },
        H3_lead_lag:{ partner_leads_corr:+leadCorr.toFixed(4), verdict:h3verdict },
        RANKED:ranked,
      }, null, 2), { headers:CORS });
    }
  }

  // ── PREDICTIVE-SIGNAL SWEEP (3 hypotheses, ranked) ──────────
  // H1 Volatility clustering: does |return| autocorrelate? (GARCH).
  //    Predicts WHEN volatility is high (timing/sizing), not direction.
  // H2 Next-move predictability: train a simple logistic-ish predictor
  //    on first 70% of ticks, TEST on held-out last 30%. Beating 50%
  //    out-of-sample = real directional structure. In-sample only = noise.
  // H3 Cross lead-lag: does symbol A's past move predict symbol B's next?
  {
    const _u = new URL(req.url);
    if (_u.searchParams.get("action") === "predict_test") {
      const sym = _u.searchParams.get("symbol") || "R_100";
      const partner = _u.searchParams.get("partner") || "R_75";
      const windows = Math.min(parseInt(_u.searchParams.get("windows") || "8"), 15);

      async function pool(s: string): Promise<number[]> {
        let prices:number[]=[]; let end:string|number="latest";
        for(let w=0;w<windows;w++){
          const res=await fetchTicksWithTimes(s,5000,end);
          if(!res.prices||res.prices.length<200) break;
          prices=res.prices.concat(prices);
          if(res.times&&res.times.length) end=res.times[0]-1; else break;
          await new Promise(r=>setTimeout(r,250));
        }
        return prices;
      }

      const px = await pool(sym);
      if (px.length<2000) return new Response(JSON.stringify({error:`only ${px.length} ticks`}),{headers:CORS});
      const rets:number[]=[]; for(let i=1;i<px.length;i++) rets.push(Math.log(px[i]/px[i-1]));
      const signs = rets.map(r=> r>0?1:0);

      // ── H1: volatility clustering — autocorr of |returns| at lags 1,5,10 ──
      const absr = rets.map(Math.abs);
      const am = absr.reduce((a,b)=>a+b,0)/absr.length;
      function acf(series:number[], lag:number){
        const m=series.reduce((a,b)=>a+b,0)/series.length;
        let num=0,den=0;
        for(let i=0;i<series.length;i++) den+=(series[i]-m)**2;
        for(let i=lag;i<series.length;i++) num+=(series[i]-m)*(series[i-lag]-m);
        return den>0? num/den : 0;
      }
      const volAcf1=acf(absr,1), volAcf5=acf(absr,5), volAcf10=acf(absr,10);
      const h1signal = volAcf1; // >0.05 = meaningful clustering
      const h1verdict = volAcf1>0.1 ? `STRONG vol-clustering (acf1=${volAcf1.toFixed(3)}) — timing edge EXISTS` :
                        volAcf1>0.04 ? `mild vol-clustering (acf1=${volAcf1.toFixed(3)})` :
                                       `no vol-clustering (acf1=${volAcf1.toFixed(3)})`;

      // ── H2: out-of-sample next-direction predictability ──
      // Features: last 5 sign bits + last 3 normalized returns. Predict next sign.
      // Train = first 70%, Test = last 30%. Compare test accuracy vs 50%.
      const split = Math.floor(rets.length*0.7);
      // simple frequency predictor: P(up | last3 signs pattern) learned on train
      const pattCount: Record<string,{up:number,tot:number}> = {};
      function patt(i:number){ return `${signs[i-1]}${signs[i-2]}${signs[i-3]}`; }
      for(let i=3;i<split;i++){ const p=patt(i); (pattCount[p] ||= {up:0,tot:0}); pattCount[p].tot++; if(signs[i]===1)pattCount[p].up++; }
      let correct=0,total=0;
      for(let i=split;i<signs.length;i++){
        if(i<3) continue;
        const p=patt(i); const c=pattCount[p];
        if(!c||c.tot<10) continue;
        const pred = (c.up/c.tot)>=0.5 ?1:0;
        if(pred===signs[i]) correct++;
        total++;
      }
      const oosAcc = total>0? correct/total : 0.5;
      const h2signal = Math.abs(oosAcc-0.5);
      const h2verdict = total<50 ? `inconclusive (only ${total} test cases)` :
                        oosAcc>0.53 ? `PREDICTIVE out-of-sample: ${(oosAcc*100).toFixed(1)}% (>50%!) — real edge` :
                        oosAcc<0.47 ? `inversely predictive ${(oosAcc*100).toFixed(1)}% — also exploitable` :
                                      `NO edge: ${(oosAcc*100).toFixed(1)}% ≈ 50% (random, as expected)`;

      // ── H3: cross lead-lag — does partner's past predict sym's next sign? ──
      const ppx = await pool(partner);
      let h3verdict="partner data insufficient"; let h3signal=0; let leadCorr=0;
      if(ppx.length>2000){
        const prets:number[]=[]; for(let i=1;i<ppx.length;i++) prets.push(Math.log(ppx[i]/ppx[i-1]));
        const L=Math.min(rets.length,prets.length);
        const a=rets.slice(-L), b=prets.slice(-L);
        // correlation of b[t-1] (partner past) with a[t] (sym now)
        const ma=a.reduce((x,y)=>x+y,0)/L, mb=b.reduce((x,y)=>x+y,0)/L;
        let num=0,da=0,db=0;
        for(let i=1;i<L;i++){ num+=(b[i-1]-mb)*(a[i]-ma); da+=(a[i]-ma)**2; db+=(b[i-1]-mb)**2; }
        leadCorr = (da>0&&db>0)? num/Math.sqrt(da*db) : 0;
        h3signal=Math.abs(leadCorr);
        h3verdict = Math.abs(leadCorr)>0.05 ? `LEAD-LAG signal: ${partner}→${sym} corr=${leadCorr.toFixed(3)} — exploitable` :
                                              `no lead-lag (corr=${leadCorr.toFixed(3)})`;
      }

      // rank
      const ranked = [
        {hypothesis:"H1_vol_clustering", signal:+h1signal.toFixed(4), verdict:h1verdict},
        {hypothesis:"H2_oos_direction",  signal:+h2signal.toFixed(4), verdict:h2verdict},
        {hypothesis:"H3_lead_lag",       signal:+h3signal.toFixed(4), verdict:h3verdict},
      ].sort((x,y)=>y.signal-x.signal);

      return new Response(JSON.stringify({
        symbol:sym, partner, ticks:px.length,
        H1_vol_clustering:{ acf_lag1:+volAcf1.toFixed(4), acf_lag5:+volAcf5.toFixed(4), acf_lag10:+volAcf10.toFixed(4), verdict:h1verdict },
        H2_oos_direction:{ test_cases:total, oos_accuracy:+oosAcc.toFixed(4), verdict:h2verdict },
        H3_lead_lag:{ partner_leads_corr:+leadCorr.toFixed(4), verdict:h3verdict },
        RANKED:ranked,
      }, null, 2), { headers:CORS });
    }
  }

  // ── HURST ESTIMATOR SELF-TEST (validate before trusting) ────
  // Runs the SAME R/S Hurst code on synthetic series with KNOWN H:
  //  - pure random walk increments → true H = 0.50
  //  - persistent (trend) → H > 0.5 ;  anti-persistent (revert) → H < 0.5
  // If the estimator returns ~0.50 for the random walk, it is unbiased
  // and the live 0.55 readings are real. If it returns 0.55 for random
  // data, the estimator is biased and "trending" was an artifact.
  {
    const _u = new URL(req.url);
    if (_u.searchParams.get("action") === "hurst_test") {
      // local copy of the SAME hurst fn used in the profiler
      function hurst(series: number[]): number {
        const lens = [16,32,64,128,256].filter(l=>l<series.length/2);
        if(lens.length<2) return 0.5;
        const xs:number[]=[], ys:number[]=[];
        for(const l of lens){
          let rsSum=0,cnt=0;
          for(let start=0; start+l<=series.length; start+=l){
            const chunk=series.slice(start,start+l);
            const m=chunk.reduce((a,b)=>a+b,0)/l;
            let cum=0,mn=0,mx=0;
            for(const v of chunk){cum+=v-m; if(cum<mn)mn=cum; if(cum>mx)mx=cum;}
            const R=mx-mn;
            const sd=Math.sqrt(chunk.reduce((a,b)=>a+(b-m)**2,0)/l);
            if(sd>0){rsSum+=R/sd;cnt++;}
          }
          if(cnt>0){xs.push(Math.log(l)); ys.push(Math.log(rsSum/cnt));}
        }
        const n=xs.length; const mx=xs.reduce((a,b)=>a+b,0)/n; const my=ys.reduce((a,b)=>a+b,0)/n;
        let sn=0,sd=0; for(let i=0;i<n;i++){sn+=(xs[i]-mx)*(ys[i]-my); sd+=(xs[i]-mx)**2;}
        return sd>0? sn/sd : 0.5;
      }
      // Gaussian via Box-Muller
      function gauss(){ let u=0,v=0; while(u===0)u=Math.random(); while(v===0)v=Math.random(); return Math.sqrt(-2*Math.log(u))*Math.cos(2*Math.PI*v); }
      const N = parseInt(_u.searchParams.get("n") || "20000");
      const trials = parseInt(_u.searchParams.get("trials") || "20");

      function meanH(generator: ()=>number[]): {mean:number,std:number} {
        const hs:number[]=[];
        for(let t=0;t<trials;t++){ hs.push(hurst(generator())); }
        const m=hs.reduce((a,b)=>a+b,0)/hs.length;
        const sd=Math.sqrt(hs.reduce((a,b)=>a+(b-m)**2,0)/hs.length);
        return {mean:+m.toFixed(4), std:+sd.toFixed(4)};
      }

      // 1) pure random walk increments (iid gaussian) → returns series; true H=0.5
      const randomWalk = () => { const r:number[]=[]; for(let i=0;i<N;i++) r.push(gauss()); return r; };
      // 2) persistent: AR(1) with phi>0 on increments → H>0.5
      const persistent = () => { const r:number[]=[]; let prev=0; for(let i=0;i<N;i++){ const e=0.6*prev+gauss(); r.push(e); prev=e; } return r; };
      // 3) anti-persistent: alternating sign tendency → H<0.5
      const reverting = () => { const r:number[]=[]; let prev=0; for(let i=0;i<N;i++){ const e=-0.6*prev+gauss(); r.push(e); prev=e; } return r; };

      const rw = meanH(randomWalk);
      const pe = meanH(persistent);
      const re = meanH(reverting);

      const biasNote = Math.abs(rw.mean-0.5) < 0.03
        ? `UNBIASED ✓ (random→${rw.mean}, expect 0.50). Live 0.55 readings are REAL mild persistence.`
        : `BIASED ⚠️ (random→${rw.mean}, should be 0.50). The estimator runs ${rw.mean>0.5?'HIGH':'LOW'}; subtract ~${(rw.mean-0.5).toFixed(3)} from live readings.`;

      return new Response(JSON.stringify({
        hurst_self_test: { N, trials },
        random_walk_trueH_0_50: rw,
        persistent_trueH_above_0_50: pe,
        reverting_trueH_below_0_50: re,
        verdict: biasNote,
        correction_offset: +(rw.mean-0.5).toFixed(4),
      }, null, 2), { headers: CORS });
    }
  }

  // ── INSTRUMENT FLAW-PROFILE (VIX + Jump tradability) ────────
  // Pools windows per symbol and computes the metrics that decide
  // tradability: jump/gap presence, realized vol, lag-1 autocorr
  // (trend vs revert), Hurst exponent, drift bias. Returns a
  // scorecard + which strategy type the DATA says fits.
  {
    const _u = new URL(req.url);
    if (_u.searchParams.get("action") === "profile") {
      const symsParam = _u.searchParams.get("symbol") || "R_10,R_25,R_50,R_75,R_100,JD10,JD25,JD50,JD75,JD100";
      const windows = Math.min(parseInt(_u.searchParams.get("windows") || "6"), 15);
      const syms = symsParam.split(",").map(s=>s.trim());
      const out: any = {};

      for (const sym of syms) {
        // pool prices across windows (walk backward)
        let prices: number[] = [];
        let end: string|number = "latest";
        for (let w=0; w<windows; w++) {
          const res = await fetchTicksWithTimes(sym, 5000, end);
          if (!res.prices || res.prices.length<200) break;
          // prepend older window before existing (we walk backward)
          prices = res.prices.concat(prices);
          if (res.times && res.times.length) end = res.times[0]-1; else break;
          await new Promise(r=>setTimeout(r,250));
        }
        if (prices.length < 500) { out[sym] = { error:`only ${prices.length} ticks` }; continue; }

        const N = prices.length;
        // log returns
        const rets: number[] = [];
        for (let i=1;i<N;i++) rets.push(Math.log(prices[i]/prices[i-1]));
        const moves: number[] = [];
        for (let i=1;i<N;i++) moves.push(prices[i]-prices[i-1]);

        // realized vol (std of log returns) + annualish scale-free measure
        const rmean = rets.reduce((a,b)=>a+b,0)/rets.length;
        const rvar = rets.reduce((a,b)=>a+(b-rmean)**2,0)/rets.length;
        const rvol = Math.sqrt(rvar);

        // jump/gap detection: moves > K × mean-abs-move (single-tick gaps)
        const avgAbs = moves.reduce((a,m)=>a+Math.abs(m),0)/moves.length;
        const jumpThresh = avgAbs * 15;
        let jumps = 0, maxJump = 0;
        for (const m of moves){ if(Math.abs(m)>jumpThresh){jumps++; if(Math.abs(m)>maxJump)maxJump=Math.abs(m);} }
        const jumpRate = jumps / moves.length;       // fraction of ticks that are jumps
        const jumpPer1k = +(jumpRate*1000).toFixed(2);

        // lag-1 autocorrelation of returns (trend vs revert)
        let num=0, den=0;
        for (let i=0;i<rets.length;i++) den += (rets[i]-rmean)**2;
        for (let i=1;i<rets.length;i++) num += (rets[i]-rmean)*(rets[i-1]-rmean);
        const autocorr = den>0 ? num/den : 0;

        // Hurst exponent via rescaled-range (simple R/S on chunks)
        function hurst(series: number[]): number {
          const lens = [16,32,64,128,256].filter(l=>l<series.length/2);
          if(lens.length<2) return 0.5;
          const xs:number[]=[], ys:number[]=[];
          for(const l of lens){
            let rsSum=0,cnt=0;
            for(let start=0; start+l<=series.length; start+=l){
              const chunk=series.slice(start,start+l);
              const m=chunk.reduce((a,b)=>a+b,0)/l;
              let cum=0,mn=0,mx=0;
              for(const v of chunk){cum+=v-m; if(cum<mn)mn=cum; if(cum>mx)mx=cum;}
              const R=mx-mn;
              const sd=Math.sqrt(chunk.reduce((a,b)=>a+(b-m)**2,0)/l);
              if(sd>0){rsSum+=R/sd;cnt++;}
            }
            if(cnt>0){xs.push(Math.log(l)); ys.push(Math.log(rsSum/cnt));}
          }
          // linear regression slope = Hurst
          const n=xs.length; const mx=xs.reduce((a,b)=>a+b,0)/n; const my=ys.reduce((a,b)=>a+b,0)/n;
          let sn=0,sd=0; for(let i=0;i<n;i++){sn+=(xs[i]-mx)*(ys[i]-my); sd+=(xs[i]-mx)**2;}
          return sd>0? sn/sd : 0.5;
        }
        const H = hurst(rets);

        // drift bias over the pooled window
        const drift = (prices[N-1]-prices[0])/prices[0];

        // verdicts
        const gapVerdict = jumpPer1k > 1.0 ? `GAPPY (${jumpPer1k}/1k ticks, max ${maxJump.toFixed(4)}) — gap risk` :
                           jumpPer1k > 0.2 ? `mild jumps (${jumpPer1k}/1k)` : `SMOOTH (${jumpPer1k}/1k) — stops work`;
        const structVerdict = H>0.55 ? `TRENDING (H=${H.toFixed(2)}) → momentum/follow` :
                              H<0.45 ? `MEAN-REVERT (H=${H.toFixed(2)}) → fade` :
                                       `RANDOM-WALK (H=${H.toFixed(2)}) → no path edge`;
        const acVerdict = autocorr>0.03 ? "momentum" : autocorr<-0.03 ? "reversion" : "none";

        out[sym] = {
          ticks:N, realizedVol:+rvol.toFixed(6), avgAbsMove:+avgAbs.toFixed(6),
          jumpsPer1k:jumpPer1k, maxJump:+maxJump.toFixed(5),
          lag1_autocorr:+autocorr.toFixed(4), hurst:+H.toFixed(3), drift:+drift.toFixed(5),
          gap_profile:gapVerdict, structure:structVerdict, autocorr_signal:acVerdict,
        };
      }
      return new Response(JSON.stringify({ profile:"vix_jump_tradability", results:out }, null, 2), { headers:CORS });
    }
  }

  // ── DEEP SPIKE RESEARCH (Levels 2-4) ────────────────────────
  // Walks Deriv history backward in time to POOL many 5000-tick
  // windows into one large spike dataset, then runs:
  //  L2: distribution fit (exp vs Weibull shape k = memoryless test)
  //  L3: empirical hazard curve h(t)
  //  L4: pre-spike microstructure signature test
  {
    const _u = new URL(req.url);
    if (_u.searchParams.get("action") === "research_deep") {
      const sym = _u.searchParams.get("symbol") || "BOOM500";
      const windows = Math.min(parseInt(_u.searchParams.get("windows") || "8"), 15);
      const spikeMult = parseFloat(_u.searchParams.get("mult") || "25");
      const isBoom = sym.startsWith("BOOM"), isCrash = sym.startsWith("CRASH");

      // Gather distinct windows walking `end` backward.
      let allPrices: number[] = [];
      const windowGaps: number[][] = [];   // gaps per window (don't cross window boundaries)
      const preSpikeWindows: number[][] = []; // tick-moves in the 20 ticks before each spike
      const randomWindows: number[][] = [];  // control: random 20-tick move windows
      let end: string | number = "latest";
      let totalTicks = 0, earliest = 0;

      for (let w=0; w<windows; w++) {
        const res = await fetchTicksWithTimes(sym, 5000, end);
        const px = res.prices, tm = res.times;
        if (!px || px.length < 200) break;
        totalTicks += px.length;
        // detect spikes in THIS window
        const moves: number[] = [];
        for (let i=1;i<px.length;i++) moves.push(px[i]-px[i-1]);
        const avgAbs = moves.reduce((a,m)=>a+Math.abs(m),0)/moves.length;
        const thresh = avgAbs * spikeMult;
        const sIdx: number[] = [];
        for (let i=0;i<moves.length;i++) {
          if (isBoom && moves[i]>thresh) sIdx.push(i);
          else if (isCrash && moves[i]<-thresh) sIdx.push(i);
          else if (!isBoom && !isCrash && Math.abs(moves[i])>thresh) sIdx.push(i);
        }
        // gaps within window
        const gaps: number[] = [];
        for (let i=1;i<sIdx.length;i++) gaps.push(sIdx[i]-sIdx[i-1]);
        if (gaps.length) windowGaps.push(gaps);
        // L4: capture 20-tick pre-spike move-windows + random controls
        for (const s of sIdx) {
          if (s >= 25) preSpikeWindows.push(moves.slice(s-20, s).map(Math.abs));
        }
        for (let r=0;r<sIdx.length;r++) {
          const rp = 25 + Math.floor(Math.random()*(moves.length-50));
          randomWindows.push(moves.slice(rp-20, rp).map(Math.abs));
        }
        // walk backward: next window ends just before this window's first tick
        if (tm && tm.length) { earliest = tm[0]; end = tm[0]-1; }
        else break;
        await new Promise(r=>setTimeout(r,300)); // be gentle to Deriv
      }

      // Pool gaps
      const pooled: number[] = [];
      for (const g of windowGaps) for (const v of g) pooled.push(v);
      if (pooled.length < 5) {
        return new Response(JSON.stringify({error:"insufficient pooled spikes", pooledSpikeGaps: pooled.length, totalTicks}, null, 2), {headers:CORS});
      }
      const n = pooled.length;
      const mean = pooled.reduce((a,b)=>a+b,0)/n;
      const variance = pooled.reduce((a,b)=>a+(b-mean)**2,0)/n;
      const std = Math.sqrt(variance);
      const cv = std/mean;

      // ── L2: Weibull shape k via method of moments (CV → k) ──
      // For Weibull, CV depends only on k: CV^2 = Γ(1+2/k)/Γ(1+1/k)^2 - 1.
      // Invert numerically by scanning k.
      function gamma(z:number):number{ // Lanczos
        const g=7,c=[0.99999999999980993,676.5203681218851,-1259.1392167224028,771.32342877765313,-176.61502916214059,12.507343278686905,-0.13857109526572012,9.9843695780195716e-6,1.5056327351493116e-7];
        if(z<0.5) return Math.PI/(Math.sin(Math.PI*z)*gamma(1-z));
        z-=1; let x=c[0]; for(let i=1;i<g+2;i++) x+=c[i]/(z+i);
        const t=z+g+0.5; return Math.sqrt(2*Math.PI)*Math.pow(t,z+0.5)*Math.exp(-t)*x;
      }
      function cvForK(k:number){ const a=gamma(1+2/k), b=gamma(1+1/k); return Math.sqrt(a/(b*b)-1); }
      let bestK=1, bestErr=1e9;
      for(let k=0.3;k<=4;k+=0.01){ const e=Math.abs(cvForK(k)-cv); if(e<bestErr){bestErr=e;bestK=k;} }
      const kVerdict = bestK>1.25 ? `k=${bestK.toFixed(2)} >1 → RISING hazard (overdue predicts ✓)` :
                       bestK<0.8  ? `k=${bestK.toFixed(2)} <1 → FALLING hazard (clustered)` :
                                    `k=${bestK.toFixed(2)} ≈1 → ~EXPONENTIAL (memoryless)`;

      // ── L3: empirical hazard curve over pooled (within-window) survival ──
      const binSize = Math.max(40, Math.round(mean/8));
      const nB = 12;
      const binSpk = new Array(nB).fill(0), binExp = new Array(nB).fill(0);
      for (const g of windowGaps) {
        // reconstruct survival: each gap contributes exposure then a spike at its end
        for (const gap of g) {
          for (let t=0;t<gap;t++){ const b=Math.min(nB-1,Math.floor(t/binSize)); binExp[b]++; }
          const b=Math.min(nB-1,Math.floor((gap-1)/binSize)); binSpk[b]++;
        }
      }
      const hazard = binSpk.map((s,b)=> binExp[b]>0 ? +(s/binExp[b]).toFixed(5):0);

      // ── L4: pre-spike vs random — mean abs-move in the 20 ticks prior ──
      function avgOfWindows(ws:number[][]){ if(!ws.length) return 0; let s=0,c=0; for(const w of ws) for(const v of w){s+=v;c++;} return c?s/c:0; }
      const preMean = avgOfWindows(preSpikeWindows);
      const rndMean = avgOfWindows(randomWindows);
      // also test compression: ratio of last-5 vs first-5 in pre-spike windows
      function compressionRatio(ws:number[][]){ if(!ws.length) return 0; let s=0,c=0; for(const w of ws){ if(w.length<20)continue; const first5=(w[0]+w[1]+w[2]+w[3]+w[4])/5; const last5=(w[15]+w[16]+w[17]+w[18]+w[19])/5; if(first5>0){s+=last5/first5;c++;} } return c?s/c:0; }
      const preCompression = compressionRatio(preSpikeWindows);
      const rndCompression = compressionRatio(randomWindows);
      const l4signal = Math.abs(preMean-rndMean)/(rndMean||1);
      const l4verdict = l4signal>0.25
        ? `POSSIBLE pre-spike signal (pre-move ${preMean.toFixed(5)} vs random ${rndMean.toFixed(5)}, ${(l4signal*100).toFixed(0)}% diff)`
        : `NO clear pre-spike signal (pre ${preMean.toFixed(5)} ≈ random ${rndMean.toFixed(5)}) — spikes look unpredictable from microstructure`;

      return new Response(JSON.stringify({
        symbol: sym, windowsPulled: windowGaps.length, totalTicks,
        pooledSpikeGaps: n,
        L2_distribution: { mean:+mean.toFixed(1), std:+std.toFixed(1), CV:+cv.toFixed(3), weibull_k:+bestK.toFixed(2), verdict:kVerdict },
        L3_hazard: { binSize, curve:hazard, note:"h(t)=P(spike in this bin | survived to it); rising=predictable" },
        L4_prespike: { preSpikeMeanMove:+preMean.toFixed(6), randomMeanMove:+rndMean.toFixed(6), preCompression:+preCompression.toFixed(3), randomCompression:+rndCompression.toFixed(3), verdict:l4verdict },
      }, null, 2), { headers: CORS });
    }
  }

  // ── SPIKE-INTERVAL RESEARCH endpoint ────────────────────────
  // Triggered by ?action=research&symbol=BOOM500 (or comma list).
  // Pulls raw ticks, detects spikes, measures inter-spike interval
  // distribution, computes Coefficient of Variation (CV) and the
  // empirical hazard curve. This tells us whether spike timing is
  // predictable (overdue works) or memoryless (overdue is futile).
  {
    const _u = new URL(req.url);
    if (_u.searchParams.get("action") === "research") {
      const symsParam = _u.searchParams.get("symbol") || "BOOM500,BOOM1000,CRASH500,CRASH1000,R_100";
      const nTicks = Math.min(parseInt(_u.searchParams.get("ticks") || "5000"), 100000);
      const spikeMult = parseFloat(_u.searchParams.get("mult") || "25");
      const syms = symsParam.split(",").map(s => s.trim());
      const results: any = {};
      for (const sym of syms) {
        const ticks = await fetchTicks(sym, nTicks);
        if (!ticks || ticks.length < 200) { results[sym] = { error: `only ${ticks?.length||0} ticks` }; continue; }
        const px = ticks.map((t:any) => typeof t === "number" ? t : parseFloat(t));
        const moves: number[] = [];
        for (let i=1;i<px.length;i++) moves.push(px[i]-px[i-1]);
        const avgAbs = moves.reduce((a,m)=>a+Math.abs(m),0)/moves.length;
        const isBoom = sym.startsWith("BOOM");
        const isCrash = sym.startsWith("CRASH");
        const thresh = avgAbs * spikeMult;
        // detect spike indices
        const spikeIdx: number[] = [];
        for (let i=0;i<moves.length;i++) {
          if (isBoom && moves[i] > thresh) spikeIdx.push(i);
          else if (isCrash && moves[i] < -thresh) spikeIdx.push(i);
          else if (!isBoom && !isCrash && Math.abs(moves[i]) > thresh) spikeIdx.push(i);
        }
        if (spikeIdx.length < 3) { results[sym] = { spikes: spikeIdx.length, note: "too few spikes — raise tick count or lower mult", avgAbsMove: avgAbs }; continue; }
        // inter-spike gaps
        const gaps: number[] = [];
        for (let i=1;i<spikeIdx.length;i++) gaps.push(spikeIdx[i]-spikeIdx[i-1]);
        const mean = gaps.reduce((a,b)=>a+b,0)/gaps.length;
        const variance = gaps.reduce((a,b)=>a+(b-mean)**2,0)/gaps.length;
        const std = Math.sqrt(variance);
        const cv = std/mean;
        // empirical hazard: P(spike within next 50 ticks | survived to bin)
        // bin elapsed-since-last-spike, measure spike rate per bin
        const binSize = Math.max(50, Math.round(mean/5));
        const nBins = 8;
        const binSpikes = new Array(nBins).fill(0);
        const binExposure = new Array(nBins).fill(0);
        // walk through, tracking ticks since last spike
        let since = 0; let sIptr = 0;
        const spikeSet = new Set(spikeIdx);
        for (let i=0;i<moves.length;i++) {
          const b = Math.min(nBins-1, Math.floor(since/binSize));
          binExposure[b]++;
          if (spikeSet.has(i)) { binSpikes[b]++; since = 0; }
          else since++;
        }
        const hazard = binSpikes.map((s,b)=> binExposure[b]>0 ? +(s/binExposure[b]).toFixed(5) : 0);
        // verdict
        let verdict: string;
        if (cv > 0.85 && cv < 1.15) verdict = "MEMORYLESS (Poisson) — overdue timing is USELESS; need microstructure detection";
        else if (cv <= 0.85 && cv > 0.5) verdict = "WEAKLY REGULAR — overdue gives SOME signal";
        else if (cv <= 0.5) verdict = "REGULAR (clock-like) — overdue STRONGLY predicts; timing works well";
        else verdict = "CLUSTERED (CV>1.15) — spikes cluster; Hawkes self-exciting model needed";
        // is hazard rising? (compare last 3 bins avg vs first 3)
        const firstH = (hazard[0]+hazard[1]+hazard[2])/3;
        const lastH  = (hazard[nBins-1]+hazard[nBins-2]+hazard[nBins-3])/3;
        const hazardTrend = lastH > firstH*1.3 ? "RISING (overdue→imminent ✓)" : lastH < firstH*0.7 ? "FALLING" : "FLAT (memoryless ✓)";
        results[sym] = {
          ticks: px.length, spikes: spikeIdx.length, avgAbsMove: +avgAbs.toFixed(6),
          spikeThreshold: +thresh.toFixed(6),
          gap_mean: +mean.toFixed(1), gap_std: +std.toFixed(1),
          CV: +cv.toFixed(3), gap_min: Math.min(...gaps), gap_max: Math.max(...gaps),
          hazard_curve: hazard, hazard_trend: hazardTrend, binSize,
          verdict,
        };
      }
      return new Response(JSON.stringify({ research: "spike_intervals", spikeMult, results }, null, 2), { headers: CORS });
    }
  }

  // ── News API proxy endpoint ─────────────────────────────────
  const url = new URL(req.url);
  // News proxy — triggered by ?action=news query param
  // Uses ForexFactory public JSON feed — no auth, completely free
  if (url.searchParams.get("action") === "news") {
    try {
      const week = url.searchParams.get("week") || "thisweek";
      // nfs.faireconomy.media hosts the official FF calendar JSON
      const ffUrl = `https://nfs.faireconomy.media/ff_calendar_${week}.json`;
      const res   = await fetch(ffUrl, {
        signal: AbortSignal.timeout(8000),
        headers: { "User-Agent": "Mozilla/5.0" }
      });
      const raw = await res.json();
      const events = Array.isArray(raw) ? raw : [];

      // Normalize country → currency
      const countryToCurrency: Record<string,string> = {
        "USD":"USD","EUR":"EUR","GBP":"GBP","JPY":"JPY",
        "AUD":"AUD","CAD":"CAD","CHF":"CHF","NZD":"NZD",
        "CNY":"CNY","CNH":"CNY"
      };

      const normalized = events.map((e: any) => ({
        title:    e.title || "Economic Event",
        currency: countryToCurrency[e.country] || e.country || "USD",
        impact:   e.impact === "High" ? "High"
                : e.impact === "Medium" ? "Medium"
                : e.impact === "Low" ? "Low" : "None",
        date:     e.date || "",
        actual:   e.actual   || "--",
        forecast: e.forecast || "--",
        previous: e.previous || "--",
      }));

      return new Response(JSON.stringify(normalized),
        { headers: { ...CORS, "Content-Type": "application/json" } });
    } catch(e) {
      console.error("News fetch error:", e);
      return new Response(JSON.stringify([]),
        { headers: { ...CORS, "Content-Type": "application/json" } });
    }
  }

  if (url.searchParams.get("action") === "book_signal") {
    const SYMS = ["BTCUSDT","DOGEUSDT","BCHUSDT","LINKUSDT","TRXUSDT"];
    const LB = [21,63,126,252], VOL_TARGET = 0.25, VOL_CAP = 2.0;
    const std = (a) => { if (a.length<2) return 0; const m=a.reduce((x,y)=>x+y,0)/a.length;
      return Math.sqrt(a.reduce((s,x)=>s+(x-m)*(x-m),0)/a.length); };
    async function bsCloses(sym){
      const r = await fetch(`https://data-api.binance.vision/api/v3/klines?symbol=${sym}&interval=1d&limit=300`);
      const j = await r.json(); return j.map((k)=>parseFloat(k[4]));
    }
    const legs = [];
    for (const sym of SYMS){
      try{
        const c = await bsCloses(sym);
        if (c.length < 253) { legs.push({sym, error:"insufficient history"}); continue; }
        const i = c.length-1;
        let v = 0; for (const lb of LB) if (i-lb>=0) v += c[i]>c[i-lb] ? 1 : -1;
        const dir = v===0 ? 0 : (v>0 ? 1 : -1);
        const rets = []; for (let k=i-29;k<=i;k++) rets.push(Math.log(c[k]/c[k-1]));
        const rv = std(rets)*Math.sqrt(365);
        const size = rv>0 ? Math.min(VOL_CAP, VOL_TARGET/rv) : 0;
        legs.push({sym, vote:v, direction:dir, dirStr: dir>0?"LONG":dir<0?"SHORT":"FLAT",
                   realizedVol:+rv.toFixed(3), sizeMult:+size.toFixed(2),
                   targetExposure:+(dir*size).toFixed(2)});
      }catch(e){ legs.push({sym, error:String(e)}); }
    }
    const valid = legs.filter((l)=>!l.error);
    const payload = {
      ts: new Date().toISOString(),
      strategy: "5coin_equalvol_trend_B",
      recipe: "4-lookback vote (21/63/126/252d), vol-target 0.25, cap 2x, ~monthly",
      note: "SIGNAL ONLY - no execution. Bear-tested config B. Equal weight across vol-targeted legs.",
      bookWeight: valid.length ? +(1/valid.length).toFixed(3) : 0,
      legs
    };
    try {
      const SB_URL = Deno.env.get("SUPABASE_URL");
      const SB_KEY = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY");
      if (SB_URL && SB_KEY){
        await fetch(`${SB_URL}/rest/v1/signal_log`, {
          method:"POST",
          headers:{ "Content-Type":"application/json", apikey:SB_KEY,
                    Authorization:`Bearer ${SB_KEY}`, Prefer:"return=minimal" },
          body: JSON.stringify({ created_at: payload.ts, strategy: payload.strategy, payload })
        });
      }
    } catch(_e){ }
    return new Response(JSON.stringify(payload, null, 2),
      { headers: { "Content-Type":"application/json" } });
  }

  if (url.searchParams.get("action") === "carry_signal") {
    const SWAPS = {AUDJPY:7.36, USDJPY:5.0, GBPJPY:5.0, CADJPY:2.36, NZDJPY:2.06};
    const VOL_TARGET = 0.10, VOL_CAP = 3.0;
    const std = (a) => { if (a.length<2) return 0; const m=a.reduce((x,y)=>x+y,0)/a.length;
      return Math.sqrt(a.reduce((s,x)=>s+(x-m)*(x-m),0)/a.length); };
    async function ecbCross(base){
      const r = await fetch(`https://api.twelvedata.com/time_series?symbol=${base}/JPY&interval=1day&outputsize=40&apikey=351f7f12f43c424ab5df6209abb71dc4`);
      const j = await r.json();
      if (!j.values) return null;
      return j.values.map((v)=>parseFloat(v.close)).reverse();
    }
    const legs = []; const basketRets = [];
    for (const base of ["AUD","USD","GBP","CAD","NZD"]){
      const sym = base+"JPY";
      try{
        const c = await ecbCross(base);
        if (!c || c.length < 31) { legs.push({sym, error:"insufficient data"}); continue; }
        const rets = []; for (let k=c.length-30;k<c.length;k++) rets.push(Math.log(c[k]/c[k-1]));
        legs.push({sym, swapLong:SWAPS[sym], price:+c[c.length-1].toFixed(3),
                   dailyCarry:+((SWAPS[sym]*0.01)/c[c.length-1]).toFixed(6)});
        basketRets.push(rets);
      }catch(e){ legs.push({sym, error:String(e)}); }
    }
    let sizeMult = 0;
    if (basketRets.length){
      const n = Math.min(...basketRets.map((r)=>r.length));
      const basket = []; for (let i=0;i<n;i++) basket.push(basketRets.reduce((s,r)=>s+r[i],0)/basketRets.length);
      const rv = std(basket)*Math.sqrt(252);
      sizeMult = rv>0 ? Math.min(VOL_CAP, VOL_TARGET/rv) : 0;
    }
    const payload = {
      ts: new Date().toISOString(),
      strategy: "jpy_carry_voltarget_v1",
      recipe: "long basket of 5 positive-swap JPY crosses, vol-target 0.10, cap 3x. NO kill-switch (whipsaws).",
      note: "SIGNAL ONLY - no execution. Always-long carry; harvest overnight swap. Yen-shock risk: size modestly.",
      basketSizeMult: +sizeMult.toFixed(2),
      direction: "LONG ALL",
      legs
    };
    try {
      const SB_URL = Deno.env.get("SUPABASE_URL"); const SB_KEY = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY");
      if (SB_URL && SB_KEY){
        await fetch(`${SB_URL}/rest/v1/signal_log`, { method:"POST",
          headers:{ "Content-Type":"application/json", apikey:SB_KEY, Authorization:`Bearer ${SB_KEY}`, Prefer:"return=minimal" },
          body: JSON.stringify({ created_at: payload.ts, strategy: payload.strategy, payload }) });
      }
    } catch(_e){ }
    return new Response(JSON.stringify(payload, null, 2), { headers: { "Content-Type":"application/json" } });
  }

  if (url.searchParams.get("action") === "daily_run") {
    const BASE_RISK_PCT = 1.5;
    const MAX_TOTAL_PCT = 5.0;
    const CRYPTO = { cryBTCUSD:"BTCUSDT", cryDOGEUSD:"DOGEUSDT", cryBCHUSD:"BCHUSDT", cryLINKUSD:"LINKUSDT", cryTRXUSD:"TRXUSDT" };
    const CARRY  = ["frxAUDJPY","frxUSDJPY","frxGBPJPY","frxCADJPY","frxNZDJPY"];
    const sb = createClient(SUPABASE_URL, SUPABASE_KEY);
    const { data: dcfg } = await sb.from("bot_config").select("*").eq("active", true).single();
    if (!dcfg || !dcfg.auto_trade) return new Response(JSON.stringify({ status:"disabled" }), { headers: CORS });
    const dtoken = dcfg.token;
    let dbal = dcfg.balance_cache || 10;

    // ── Auto-sync real balance from Deriv at the start of every daily_run —
    // mirrors the intraday engine's sync so the capital gate below (and the
    // budget/stake math throughout this handler) uses real current balance,
    // not a cache that may be stale by the time daily_run fires.
    try {
      const dAcctResp = await fetch(`${DERIV_API_BASE}/trading/v1/options/accounts`, {
        method: "GET",
        headers: {
          "Authorization": `Bearer ${dtoken}`,
          "Deriv-App-ID": DERIV_APP_ID,
          "Content-Type": "application/json",
        },
      });
      if (dAcctResp.ok) {
        const dAcctData = await dAcctResp.json();
        const dAccounts = dAcctData.data || [];
        // Size the capital gate on the account that will actually be traded. Reading the
        // real balance while placing demo trades sizes every stake against money that is
        // not at risk, and the reverse understates it.
        const _wantType = useDemoAccount() ? "demo" : "real";
        const dRealAcct = dAccounts.find((a: any) => a.account_type === _wantType);
        const dRealBalance = dRealAcct ? parseFloat(dRealAcct.balance) : 0;
        if (dRealBalance > 0 && Math.abs(dRealBalance - dbal) > 0.01) {
          dbal = dRealBalance;
          await sb.from("bot_config").update({ balance_cache: dRealBalance }).eq("active", true);
          console.log(`💰 daily_run balance synced: $${dRealBalance}`);
        }
      } else {
        console.log(`⚠️ daily_run balance sync HTTP ${dAcctResp.status}, using cache: $${dbal}`);
      }
    } catch (e) { console.log(`⚠️ daily_run balance sync failed, using cache: $${dbal}`); }
    const origin = "https://pedbupgjxlcumidwoktc.supabase.co/functions/v1/timi-trader";
    // Read from the environment, not written into a file that is in a public repo.
    const auth = Deno.env.get("SUPABASE_ANON_KEY") ?? "";
    async function getSignal(action){
      try {
        const r = await fetch(`${origin}?action=${action}`, { headers: { apikey: auth, Authorization: `Bearer ${auth}` } });
        return await r.json();
      } catch(e){ return { error:String(e) }; }
    }
    // ── PHASE 0 COST GATE (additive, fail-open) ──────────────────────────
    // Load per-symbol data-quality flags written by the Python phase0_writer.
    // The ONLY thing we gate on is data_ok === false (latest candles were
    // corrupt). If the table is empty/unreadable, costMap stays empty and the
    // engine trades exactly as before — fail-open by design.
    const costMap: Record<string, any> = {};
    try {
      const { data: costRows } = await sb.from("instrument_costs")
        .select("symbol, data_ok, breakeven_wr, notes");
      for (const r of (costRows || [])) costMap[r.symbol] = r;
      if (costRows && costRows.length) {
        console.log(`📋 Phase0 cost gate: loaded ${costRows.length} symbol flags`);
      }
    } catch(_e) {
      // fail-open — no gate if table missing
    }

    const book  = await getSignal("book_signal");
    const carry = await getSignal("carry_signal");

    // ════════════════════════════════════════════════════════════════════
    // VALIDATED EDGES (fixed-exit) — added after full backtest + significance
    // + multi-window robustness testing. Only edges that survived ALL of it.
    //   • frxEURJPY: trend signal, RR4 fixed exit, NO filter (6/6 robust)
    //   • frxEURUSD: trend signal, RR4 fixed exit, efficiency filter ≥0.02 (5/6)
    // Trend signal = EMA8>EMA21>EMA50 + RSI 50-70 (BUY) / mirror (SELL),
    // exactly as validated. Each gets a fixed RR4 TP / 1-ATR SL via fptTpPct.
    // ════════════════════════════════════════════════════════════════════
    const VALIDATED_FIXED = [
      { symbol:"frxEURJPY", effThreshold:0,    rr:4 },   // robust, no filter
      { symbol:"frxEURUSD", effThreshold:0.02, rr:4 },   // needs efficiency filter
      { symbol:"JD100",     effThreshold:0,    rr:8 },   // jump capture, RR8/hold24, skew 1.17, 6/6 robust
    ];

    function localEfficiency(closes: number[], lookback=40): number {
      if (closes.length < lookback) return 0;
      const seg = closes.slice(-lookback);
      let net = Math.abs(seg[seg.length-1] - seg[0]), path = 0;
      for (let k=1; k<seg.length; k++) path += Math.abs(seg[k]-seg[k-1]);
      return path>0 ? net/path : 0;
    }

    // BOOM/CRASH FORCED DIRECTION — validated edge structure:
    // BOOM indices spike UP → only ever BUY to catch the upward spike.
    // CRASH indices spike DOWN → only ever SELL to catch the downward spike.
    // Used by the trailing-spike edges (built next). Returns null = don't trade.
    function spikeDirection(symbol: string): string | null {
      if (symbol.startsWith("BOOM"))  return "BUY";
      if (symbol.startsWith("CRASH")) return "SELL";
      return null;
    }

    const validatedPlans: any[] = [];
    for (const edge of VALIDATED_FIXED) {
      try {
        // 30m candles (granularity 1800) — the timeframe these were validated on
        const candles = await fetchCandles(edge.symbol, 1800, 200);
        if (!candles || candles.length < 70) continue;
        const closes = candles.map((c:any)=>parseFloat(c.close));
        const ema8 = calcEMA(closes, 8), ema21 = calcEMA(closes, 21);
        const ema50 = calcEMA(closes.slice(-60), 50), rsi = calcRSI(closes);
        let action: string|null = null;
        if (ema8>ema21 && ema21>ema50 && rsi>50 && rsi<70) action = "BUY";
        if (ema8<ema21 && ema21<ema50 && rsi<50 && rsi>30) action = "SELL";
        if (!action) continue;
        // efficiency filter (EURUSD only; EURJPY threshold=0 passes all)
        if (edge.effThreshold > 0 && localEfficiency(closes) < edge.effThreshold) {
          console.log(`⏭️ ${edge.symbol}: efficiency below ${edge.effThreshold} — skip (chop regime)`);
          continue;
        }
        // RR4 fixed exit: TP needs price to move rr×ATR, SL at 1×ATR.
        // Compute ATR inline (self-contained — don't depend on external helper).
        const atrPeriod = 14;
        const recent = candles.slice(-atrPeriod);
        let trSum = 0;
        for (let k=0; k<recent.length; k++){
          const h = parseFloat(recent[k].high), lo = parseFloat(recent[k].low);
          const pc = k>0 ? parseFloat(recent[k-1].close) : parseFloat(recent[k].close);
          trSum += Math.max(h-lo, Math.abs(h-pc), Math.abs(lo-pc));
        }
        const atr = trSum / recent.length;
        const price = closes[closes.length-1];
        const tpPct = (atr * edge.rr) / price;   // fractional move for TP
        const slPct = (atr * 1.0)      / price;   // fractional move for SL
        validatedPlans.push({ symbol:edge.symbol, action, stake: dbal*(BASE_RISK_PCT/100)*0.15,
                              book:"validated_fixed", exposure:1, tpPct, slPct, price });
        console.log(`✅ validated edge ${edge.symbol} ${action} (eff-filtered, RR${edge.rr})`);
      } catch(e){ console.log(`validated edge ${edge.symbol} error: ${e}`); }
    }

    // ── VALIDATED SPIKE EDGES (trailing exit): BOOM1000, CRASH1000, frxXAUUSD ──
    // Open with an initial 1-ATR stop and a wide TP; trailOpenPositions() then
    // ratchets the stop each cycle. BOOM forced BUY, CRASH forced SELL.
    const SPIKE_EDGES = ["BOOM1000","CRASH1000","frxXAUUSD"];
    const spikeAtr: Record<string, number> = {};
    for (const sym of SPIKE_EDGES) {
      try {
        const gran = sym.startsWith("frx") ? 1800 : 60;   // XAUUSD 30m, BOOM/CRASH 1m
        const candles = await fetchCandles(sym, gran, 200);
        if (!candles || candles.length < 70) continue;
        const closes = candles.map((c:any)=>parseFloat(c.close));
        // direction: BOOM=BUY, CRASH=SELL forced; XAUUSD uses trend signal
        let action: string|null = spikeDirection(sym);
        if (!action) {
          const ema8=calcEMA(closes,8), ema21=calcEMA(closes,21), ema50=calcEMA(closes.slice(-60),50), rsi=calcRSI(closes);
          if (ema8>ema21 && ema21>ema50 && rsi>50 && rsi<70) action="BUY";
          else if (ema8<ema21 && ema21<ema50 && rsi<50 && rsi>30) action="SELL";
        }
        if (!action) continue;
        // ATR inline (self-contained)
        const ap=14, rc=candles.slice(-ap); let trS=0;
        for (let k=0;k<rc.length;k++){const h=parseFloat(rc[k].high),lo=parseFloat(rc[k].low);const pc=k>0?parseFloat(rc[k-1].close):parseFloat(rc[k].close);trS+=Math.max(h-lo,Math.abs(h-pc),Math.abs(lo-pc));}
        const atr=trS/rc.length;
        spikeAtr[sym]=atr;
        const price=closes[closes.length-1];
        // wide TP (trailing handles real exit), initial SL at 1 ATR
        const tpPct=(atr*8)/price;       // wide — trail will exit before this
        const slPct=(atr*1.0)/price;     // initial 1-ATR stop
        validatedPlans.push({ symbol:sym, action, stake: dbal*(BASE_RISK_PCT/100)*0.15,
                              book:"validated_spike", exposure:1, tpPct, slPct, price });
        console.log(`✅ spike edge ${sym} ${action} (trailing, initial 1-ATR stop)`);
      } catch(e){ console.log(`spike edge ${sym} error: ${e}`); }
    }

    const cryptoBudget = dbal * (BASE_RISK_PCT/100);
    const carryBudget  = dbal * (BASE_RISK_PCT/100);
    const maxTotal     = dbal * (MAX_TOTAL_PCT/100);
    let deployed = 0;
    const plans = [];
    if (book && book.legs){
      const wt = book.bookWeight || 0.2;
      for (const leg of book.legs){
        const derivSym = Object.keys(CRYPTO).find((k)=>CRYPTO[k]===leg.sym);
        if (!derivSym || leg.error) continue;
        const exp = leg.targetExposure || 0;
        const action = exp>0 ? "BUY" : exp<0 ? "SELL" : "FLAT";
        let stake = cryptoBudget * wt * Math.abs(exp);
        plans.push({ symbol:derivSym, action, stake, book:"crypto", exposure:exp });
      }
    }
    if (carry && carry.legs){
      const wt = 0.2, mult = carry.basketSizeMult || 0;
      for (const leg of carry.legs){
        if (leg.error || !CARRY.includes(leg.sym)) continue;
        let stake = carryBudget * wt * Math.min(1, mult/3);
        plans.push({ symbol:leg.sym, action:"BUY", stake, book:"carry", exposure:1, price: leg.price });
      }
    }
    // merge validated-edge plans with the existing book/carry plans
    for (const vp of validatedPlans) plans.push(vp);

    // Priority order when the capital gate can't fund every leg this cycle:
    // validated_spike > validated_fixed > crypto > carry. (No per-leg
    // confidence score exists in daily_run's plans to sort by — every leg
    // here uses the same fixed confidence=75 — so book-type is the only
    // meaningful ranking signal available within this engine.)
    const BOOK_PRIORITY: Record<string, number> = { validated_spike: 0, validated_fixed: 1, crypto: 2, carry: 3 };
    plans.sort((a, b) => (BOOK_PRIORITY[a.book] ?? 9) - (BOOK_PRIORITY[b.book] ?? 9));

    // Deriv → MT5 symbol mapping for daily_run's books (crypto/carry/validated).
    const DAILY_TO_MT5: Record<string,string> = {
      "frxEURUSD":"EURUSD","frxEURJPY":"EURJPY","frxXAUUSD":"XAUUSD",
      "frxAUDJPY":"AUDJPY","frxUSDJPY":"USDJPY","frxGBPJPY":"GBPJPY",
      "frxCADJPY":"CADJPY","frxNZDJPY":"NZDJPY",
      "cryBTCUSD":"BTCUSD","cryDOGEUSD":"DOGEUSD","cryBCHUSD":"BCHUSD",
      "cryLINKUSD":"LINKUSD","cryTRXUSD":"TRXUSD",
      "BOOM1000":"Boom 1000 Index","CRASH1000":"Crash 1000 Index","JD100":"Jump 100 Index",
    };
    // Capital gate — status='pending' and not yet expired, matching the feed.
    let _dailyPendingTotal = 0;
    try {
      // Same fix as the intraday engine: expires_at, not a fixed age window.
      const _dailyNowIso = new Date().toISOString();
      const { data: _dailyPendingRows } = await sb.from("mt5_signals")
        .select("symbol, created_at").eq("status", "pending").gt("expires_at", _dailyNowIso);
      _dailyPendingTotal = (_dailyPendingRows || []).length;
      try {
        await sb.from("mt5_signals").update({ status: "expired" })
          .eq("status", "pending").lte("expires_at", _dailyNowIso);
      } catch (ex) { console.log(`⚠️  daily_run expired-signal sweep failed: ${ex}`); }
    } catch (ex) { console.log(`⚠️  daily_run MT5 pending-count lookup failed: ${ex}`); }
    // Dedup — status-AGNOSTIC and time-windowed (was a plain Set keyed only
    // on status='pending' with no age check at all). The MT5 EA can flip a
    // row's status away from "pending" long before its 1440-minute
    // optimal_hold_mins has actually elapsed by wall-clock time; a
    // status='pending' filter would then blind this guard to a signal
    // that's still within its cooldown — which is exactly what let XAUUSD
    // re-fire every ~12 minutes instead of once per day.
    const _dailyPendingBySymbol: Record<string, string> = {};
    try {
      const _dailyDedupCutoff = new Date(Date.now() - 24 * 60 * 60 * 1000).toISOString();
      const { data: _dailyRecentRows } = await sb.from("mt5_signals")
        .select("symbol, created_at").gte("created_at", _dailyDedupCutoff);
      for (const r of (_dailyRecentRows || [])) {
        if (!_dailyPendingBySymbol[r.symbol] || r.created_at > _dailyPendingBySymbol[r.symbol]) {
          _dailyPendingBySymbol[r.symbol] = r.created_at;
        }
      }
    } catch (ex) { console.log(`⚠️  daily_run MT5 dedup lookup failed: ${ex}`); }
    // Capital gate — same balance just refreshed above.
    const _dailyMaxConcurrent = maxConcurrentSignals(dbal);

    const dtgToken = dcfg.telegram_token; const dtgChatId = dcfg.telegram_chat_id;
    const dtgChannelId = dcfg.telegram_channel_id;
    const dtgDestinations = dtgChatId ? [dtgChatId, ...(dtgChannelId ? [dtgChannelId] : [])] : [];
    const sendDailyTg = async (text: string) => {
      for (const dest of dtgDestinations) {
        try {
          await fetch(`https://api.telegram.org/bot${dtgToken}/sendMessage`, {
            method:"POST", headers:{"Content-Type":"application/json"},
            body: JSON.stringify({chat_id: dest, text})
          });
        } catch (ex) { console.log(`⚠️  daily_run Telegram send failed (${dest}): ${ex}`); }
      }
    };

    const results = [];
    for (const p of plans){
      // ── Phase 0 cost gate: skip only if latest data was CORRUPT ──
      // fail-open: unknown symbol (not in costMap) trades normally.
      const cost = costMap[p.symbol];
      if (cost && cost.data_ok === false) {
        console.log(`🚫 ${p.symbol}: skipped — Phase0 data_ok=false (${cost.notes || "corrupt data"})`);
        results.push({ ...p, executed:false, reason:"phase0_data_bad" });
        continue;
      }
      if (p.action === "FLAT") { results.push({ ...p, executed:false, reason:"flat" }); continue; }
      if (deployed + p.stake > maxTotal) { results.push({ ...p, executed:false, reason:"max_total_cap" }); continue; }
      const stakeClamped = Math.min(9, Math.max(1, p.stake));
      // ── MT5 routing FIRST — independent of Deriv execution. The EA must
      // get the signal even when Deriv placeTrade fails (e.g. insufficient
      // balance); MT5 delivery no longer depends on Deriv succeeding.
      const tpP = p.tpPct || 0;
      const slP = p.slPct || 0;
      const holdMins = 1440;
      let mt5Result = "mt5_not_attempted";
      let mt5Sym: string | undefined = DAILY_TO_MT5[p.symbol];
      if (!mt5Sym) {
        mt5Result = "mt5_skipped_unmapped";
      } else if (_dailyPendingTotal >= _dailyMaxConcurrent) {
        mt5Result = "capital_gate_blocked";
        console.log(`💰 capital_gate_blocked — ${_dailyPendingTotal} signals already pending, max=${_dailyMaxConcurrent} for balance=$${dbal.toFixed(2)}`);
      } else if (_dailyPendingBySymbol[mt5Sym] &&
                 (Date.now() - new Date(_dailyPendingBySymbol[mt5Sym]).getTime()) / 60000 < holdMins) {
        mt5Result = "mt5_skipped_duplicate";
        const _ageMins = (Date.now() - new Date(_dailyPendingBySymbol[mt5Sym]).getTime()) / 60000;
        console.log(`⏭️  daily_run MT5 signal skipped — ${mt5Sym} signal is ${_ageMins.toFixed(1)}min old (< ${holdMins}min hold window)`);
      } else if (boomBuyBanned(mt5Sym, p.action, dcfg)) {
        mt5Result = "boom_buy_banned";
        console.log(`\u26d4 daily_run MT5 signal skipped - ${mt5Sym} BUY is banned on Boom (bot_config.boom_ban_buy)`);
      } else {
        const expiresAt = new Date(Date.now() + holdMins * 60 * 1000).toISOString();
        try {
          const { error: mt5Err } = await sb.from("mt5_signals").insert({
            symbol: mt5Sym, action: p.action, confidence: 75, status: "pending",
            sl_pct: slP, tp_pct: tpP, optimal_hold_mins: holdMins, expires_at: expiresAt,
          });
          if (mt5Err) {
            mt5Result = "mt5_write_error";
            console.log(`⚠️  daily_run MT5 signal write error (${mt5Sym}): ${mt5Err.message}`);
          } else {
            mt5Result = "mt5_queued";
            _dailyPendingBySymbol[mt5Sym] = new Date().toISOString();
            _dailyPendingTotal += 1;
            console.log(`📡 daily_run MT5 signal (${p.book}): ${mt5Sym} ${p.action} hold:${holdMins}min`);
          }
        } catch (ex) {
          mt5Result = "mt5_exception";
          console.log(`⚠️  daily_run MT5 signal exception (${mt5Sym}): ${ex}`);
        }
      }

      // Telegram — fires whenever a signal was actually generated, whether
      // it reached mt5_signals or was capital-gate-blocked. Capital gate
      // blocks the DB write, never the alert — channel members still see
      // every signal and can trade it manually even when the EA can't.
      if ((mt5Result === "mt5_queued" || mt5Result === "capital_gate_blocked") &&
          dtgToken && dtgDestinations.length) {
        try {
          // Entry price: validated_fixed/validated_spike/carry already
          // carry `price`; crypto legs don't (book_signal returns no
          // price), so fetch one small candle set as a fail-open fallback.
          let entryPrice = typeof p.price === "number" ? p.price : 0;
          if (!entryPrice) {
            const priceCandles = await fetchCandles(p.symbol, 60, 2);
            entryPrice = priceCandles.length ? parseFloat(priceCandles[priceCandles.length - 1].close) : 0;
          }
          // sl_pct=0 (crypto/carry legs carry no tpPct/slPct) → skip the SL/TP lines.
          let tpSlBlock = "";
          if (slP > 0 && tpP > 0 && entryPrice > 0) {
            const slPrice = p.action === "BUY" ? entryPrice - slP * entryPrice : entryPrice + slP * entryPrice;
            const tpPrice = p.action === "BUY" ? entryPrice + tpP * entryPrice : entryPrice - tpP * entryPrice;
            const rrRatio = (tpP / slP).toFixed(1);
            tpSlBlock = `\nSL: ${slPrice.toFixed(5)} | -${(slP * 100).toFixed(2)}%` +
              `\nTP: ${tpPrice.toFixed(5)} | +${(tpP * 100).toFixed(2)}%` +
              `\nRR: 1:${rrRatio}`;
          }
          const entryLine = entryPrice > 0 ? `\nEntry: ${entryPrice.toFixed(5)}` : "";
          const text = mt5Result === "mt5_queued"
            ? `📊 TIMI DAILY SIGNAL\nSymbol: ${p.symbol}\nAction: ${p.action}\nConfidence: 75%${entryLine}${tpSlBlock}\nHold: ${holdMins}min\nBook: ${p.book}`
            : `📊 TIMI SIGNAL (Monitor Only)\nSymbol: ${p.symbol}\nAction: ${p.action}\nConfidence: 75%${entryLine}${tpSlBlock}\nHold: ${holdMins}min\n⚠️ Capital gate active — signal not sent to EA\n   (${_dailyPendingTotal} pending / max ${_dailyMaxConcurrent})`;
          await sendDailyTg(text);
          console.log(`📱 daily_run Telegram sent to ${dtgDestinations.length} destination(s): ${mt5Sym} ${p.action} (${mt5Result})`);
        } catch (e) { console.log(`daily_run Telegram error (${mt5Sym}): ${e}`); }
      }

      // ── Deriv execution — SEPARATE and optional (fail-open). Whatever
      // happens here no longer affects whether MT5/Telegram already fired. ──
      let ok = false;
      let r: any = null;
      try {
        r = await placeTrade(dtoken, p.symbol, p.action, stakeClamped, 65, 100, tpP, slP, holdMins);
        ok = !!(r && !r.error);
        if (ok) deployed += stakeClamped;
      } catch (e) {
        r = { error: String(e) };
      }

      results.push({ ...p, stakeClamped:+stakeClamped.toFixed(2), executed:ok, result: ok ? "placed" : (r && r.error), mt5_result: mt5Result });
    }

    // ── TRAILING STOP RATCHET ──
    // After placing new trades, tighten stops on any OPEN spike positions
    // (BOOM/CRASH/XAUUSD) that have moved favorably. This is what makes the
    // trailing-exit edges work: each cycle ratchets the stop behind best price.
    let trailUpdates: any[] = [];
    try {
      trailUpdates = await trailOpenPositions(dtoken, spikeAtr);
      if (trailUpdates.length) console.log(`🔧 trailed ${trailUpdates.length} spike stop(s):`, JSON.stringify(trailUpdates));
    } catch(e){ console.log(`trailing error: ${e}`); }

    const payload = { ts:new Date().toISOString(), runner:"daily_validated_10", balance:dbal,
                      cryptoBudget:+cryptoBudget.toFixed(2), carryBudget:+carryBudget.toFixed(2),
                      maxTotal:+maxTotal.toFixed(2), deployed:+deployed.toFixed(2), results,
                      trailUpdates };
    try { await sb.from("signal_log").insert({ created_at: payload.ts, strategy:"daily_validated_10", payload }); } catch(_e){}
    return new Response(JSON.stringify(payload, null, 2), { headers: { ...CORS, "Content-Type":"application/json" } });
  }

  const supabase  = createClient(SUPABASE_URL, SUPABASE_KEY);
  const { data: cfg } = await supabase.from("bot_config").select("*").eq("active", true).single();
  if (!cfg || !cfg.auto_trade) return new Response(JSON.stringify({ status: "disabled" }), { headers: CORS });

  const token   = cfg.token;
  const riskPct = cfg.risk_pct || 2;

  // ── Auto-sync real balance from Deriv every cycle ──
  // NEW API: balance comes directly from the accounts REST endpoint
  let balance = cfg.balance_cache || 10;
  try {
    const acctResp = await fetch(`${DERIV_API_BASE}/trading/v1/options/accounts`, {
      method: "GET",
      headers: {
        "Authorization": `Bearer ${token}`,
        "Deriv-App-ID": DERIV_APP_ID,
        "Content-Type": "application/json",
      },
    });
    if (acctResp.ok) {
      const acctData = await acctResp.json();
      const accounts = acctData.data || [];
      // The balance of the account actually being traded, not always the real one.
      const _wantType2 = useDemoAccount() ? "demo" : "real";
      const realAcct = accounts.find((a: any) => a.account_type === _wantType2);
      const realBalance = realAcct ? parseFloat(realAcct.balance) : 0;
      if (realBalance > 0 && Math.abs(realBalance - balance) > 0.01) {
        balance = realBalance;
        await supabase.from("bot_config")
          .update({ balance_cache: realBalance })
          .eq("active", true);
        console.log(`💰 Balance synced: $${realBalance}`);
      }
    } else {
      console.log(`⚠️ Balance sync HTTP ${acctResp.status}, using cache: $${balance}`);
    }
  } catch(e) {
    console.log(`⚠️ Balance sync failed, using cache: $${balance}`);
  }

  // ── MONTE CARLO DYNAMIC STAKE ──
  // Get recent performance stats
  const perf = await getRecentPerformance(supabase);
  // FIX 4: If not enough real trade data, skip Monte Carlo adjustment
  // Using Monte Carlo with no data gives wrong results
  const hasEnoughData = (perf as any)._tradeCount >= 10;
  const isMult = (cfg.symbols || []).some((s: string) => s.startsWith("BOOM") || s.startsWith("CRASH"));
  const minStk = isMult ? 1.00 : 0.35;
  const maxStk = isMult ? 9.00 : balance * 0.05; // max 5% of balance for CALL/PUT

  // Only use Monte Carlo if enough real trade data exists
  let mc: any;
  let stake: number;
  if (hasEnoughData) {
    // NOTE: Stake is sized once per cycle, BEFORE the per-symbol loop, so no
    // single symbol's Gram-Charlier features exist yet. Use neutral tail
    // params (skew=0, kurtosis=1 → normal-ish). Per-symbol GC refinement of
    // stake, if desired, must happen inside the symbol loop where `features`
    // is in scope — not here. (Previously referenced an out-of-scope `features`
    // const declared later in this function, which is a TDZ crash waiting to
    // happen the moment this branch became reachable.)
    mc = monteCarloStake(
        balance, riskPct, perf.winRate, perf.avgWinPct, perf.avgLossPct, minStk, maxStk,
        0,   // gc_skewness — neutral at cycle level
        1    // gc_kurtosis — neutral at cycle level
      );
    stake = mc.stake;
    console.log(`💰 Monte Carlo stake: $${stake} (${mc.recommendation} ror:${(mc.riskOfRuin*100).toFixed(1)}%)`);
  } else {
    // Not enough data — use flat risk_pct directly
    stake = Math.max(minStk, Math.min(maxStk, parseFloat(((balance * riskPct) / 100).toFixed(2))));
    mc = { stake, riskOfRuin: 0, expectedGrowth: 0, recommendation: "insufficient_data", base_stake: stake, final_stake: stake };
    console.log(`💰 Flat stake: $${stake} (Monte Carlo needs 10+ trades)`);
  }
  const baseStake = Math.max(minStk, parseFloat(((balance * riskPct) / 100).toFixed(2)));
  console.log(`💰 Base stake: $${baseStake} → Monte Carlo adjusted: $${stake} (ror:${(mc.riskOfRuin*100).toFixed(1)}% growth:${(mc.expectedGrowth*100).toFixed(1)}% rec:${mc.recommendation} winRate:${(perf.winRate*100).toFixed(0)}%)`);
  const minConf = cfg.min_confidence || 65;

  // Circuit breaker — 3 consecutive losses → pause
  // BUT: if a high-confidence signal appears (85%+) → allow it through
  // This prevents the bot from missing genuinely good setups during pause
  // Circuit breaker: check R_75 specific consecutive losses
  const r75Losses = await supabase.from("trades")
    .select("result").eq("symbol","R_75").eq("account_name","edge_function")
    .order("created_at",{ascending:false}).limit(5);
  const r75ConsecLoss = (r75Losses.data||[]).every((t:any) => t.result === "loss");
  const r75Recent = r75Losses.data && r75Losses.data.length > 0 &&
    (Date.now() - new Date(r75Losses.data[0].created_at || Date.now()).getTime()) < 60*60*1000;
  if (r75ConsecLoss && (r75Losses.data||[]).length >= 5 && r75Recent) {
    console.log("🛑 R_75 circuit breaker: 5 recent consecutive losses — pausing R_75 for this cycle");
    cfg.symbols = (cfg.symbols||[]).filter((s:string) => s !== "R_75");
  }
  const consec = await getConsecutiveLosses(supabase);
  // FIX: Circuit breaker at 5 losses not 3 — 3 was too sensitive
  // Also reduced confidence boost from 85% to 75% — 85% almost never fires
  if (consec >= 5) {
    console.log(`⚠️ Circuit breaker active (${consec} losses) — raising confidence threshold`);
    cfg.min_confidence = Math.max(cfg.min_confidence || 65, 75); // require 75%+ during losing streak
  } else if (consec >= 3) {
    console.log(`⚠️ Losing streak (${consec} losses) — slight confidence boost`);
    cfg.min_confidence = Math.max(cfg.min_confidence || 65, 70);
  }

  // Load TRUE HMM model from Supabase
  await loadHMMModel(supabase);

  // AI Brain learns from recent completed trades every cycle
  await aiBrainLearn(supabase);

  // Fix 5: Update open trade results so AI Brain has real win/loss data
  await updateOpenTradeResults(supabase, token);

  // Load ML models.
  //
  // This used to be an unfiltered, uncached `select("symbol, model_json, win_rate")`
  // on every intraday cycle. The cron runs this engine every 3 minutes, so that is
  // 480 full downloads a day of every serialised tree model in the table, including
  // models for symbols this cycle is not scanning. On a 5 GB monthly egress budget
  // that single line was the budget.
  //
  // Two changes: ask only for the symbols actually being scanned, and keep a warm
  // cache so a reused instance does not refetch. The TTL is there because
  // timi-retrain rewrites these rows on its own schedule and a cycle running on a
  // half-hour-old model is fine; a cycle that costs 300 MB a day is not.
  // cfg.symbols is the list this cycle will actually scan. Downstream, ML_MODELS is
  // intersected with it anyway ("INTERSECTION only" below), so filtering here changes
  // nothing about which symbols trade - only how much is pulled over the wire.
  const _mlWant: string[] = Array.from(new Set(
    ((cfg.symbols as any[]) || []).map((x: any) => String(x)).filter((x: string) => x.length > 0)));
  const _mlNow = Date.now();
  if (_mlNow - ML_CACHE_AT > ML_CACHE_TTL_MS) { ML_CACHE = {}; ML_CACHE_AT = _mlNow; }
  const _mlMissing = _mlWant.filter((x) => !(x in ML_CACHE));
  let mlRows: any[] = [];
  if (_mlMissing.length > 0) {
    const q = await supabase.from("ml_models")
      .select("symbol, model_json, win_rate").in("symbol", _mlMissing);
    mlRows = q.data || [];
    console.log(`🧠 ml_models fetched ${mlRows.length} of ${_mlWant.length} ` +
                `(${_mlWant.length - _mlMissing.length} served from cache)`);
  } else if (_mlWant.length > 0) {
    console.log(`🧠 ml_models all ${_mlWant.length} served from cache, no egress`);
  }
  const ML_MODELS: Record<string, any> = {};
  for (const k of Object.keys(ML_CACHE)) if (_mlWant.includes(k)) ML_MODELS[k] = ML_CACHE[k];
  for (const row of mlRows) {
    try {
      const mj = typeof row.model_json === "string" ? JSON.parse(row.model_json) : row.model_json;
      if (mj?.main_trees && mj?.meta_trees) {
        ML_MODELS[row.symbol] = mj;
        ML_CACHE[row.symbol]  = mj;
        console.log(`✅ ${row.symbol}: ${mj.main_trees.length} main + ${mj.meta_trees.length} meta trees`);
      }
    } catch(e) { console.log(`❌ ${row.symbol}: parse error ${e}`); }
  }
  console.log(`🧠 ML models: ${Object.keys(ML_MODELS).join(", ")}`);

  const mlSymbols  = Object.keys(ML_MODELS);
  // ── Gold & Symbol Protection ─────────────────────────────────
  // Gold protection: skip if last 2 same-direction AND within last 30 minutes
  // (prevents revenge trading but allows recovery after time passes)
  try {
    const { data: xauR } = await supabase.from("trades")
      .select("type,result,created_at").eq("symbol","frxXAUUSD").eq("account_name","edge_function")
      .in("result",["win","loss"]).order("created_at",{ascending:false}).limit(3);
    if (xauR && xauR.length >= 2) {
      const sameDir   = xauR[0].type === xauR[1].type;
      const bothLoss  = xauR[0].result==="loss" && xauR[1].result==="loss";
      const recentEnough = (Date.now() - new Date(xauR[0].created_at).getTime()) < 30*60*1000;
      if (sameDir && bothLoss && recentEnough) {
        console.log(`⚠️ XAU: 2 recent consecutive ${xauR[0].type} losses — skipping this cycle`);
        cfg.symbols = (cfg.symbols||[]).filter((s:string) => s !== "frxXAUUSD");
      }
    }
  } catch(_e) {}

  // NOTE: Per-symbol hard block removed — was emptying symbol list and killing bot
  // Consecutive losses handled by confidence threshold + Bayesian filter instead

  const cfgSymbols = cfg.symbols || ["BOOM500", "CRASH500", "frxUSDJPY"];
  // INTERSECTION only — must be in BOTH ml_models AND bot_config.symbols
  // This means user controls exactly which symbols trade via Settings
  const allSymbols = cfgSymbols.filter(s => mlSymbols.includes(s));
  // Fallback: if no intersection found, use cfg symbols anyway (no ML, uses fallback strategy)
  const finalSymbols = allSymbols.length > 0 ? allSymbols : cfgSymbols;
  console.log(`📡 Scanning (ML+config intersection): ${finalSymbols.join(", ")}`);
  // Rename for rest of function
  const allSymbolsList = finalSymbols;

  // ── Per-symbol cooldown map (15 min after any loss) ──────────────────
  // Prevents re-entering same symbol immediately after a loss
  // FIX: Reduced cooldown from 15min to 5min — was blocking too aggressively
  const { data: recentLosses } = await supabase
    .from("trades")
    .select("symbol, created_at")
    .in("result", ["loss", "LOSS"])
    .gte("created_at", new Date(Date.now() - 30 * 60 * 1000).toISOString())
    .order("created_at", { ascending: false });

  const cooldownSymbols = new Set<string>();
  const getCooldown = (sym: string) => {
    if (sym.startsWith("R_") || sym.startsWith("JD") || sym.startsWith("1HZ")) return 30;
    if (sym.startsWith("BOOM") || sym.startsWith("CRASH")) return 15;
    return 20;
  };
  for (const loss of (recentLosses || [])) {
    const cd = getCooldown(loss.symbol) * 60 * 1000;
    if (Date.now() - new Date(loss.created_at).getTime() < cd) {
      cooldownSymbols.add(loss.symbol);
    }
  }
  if (cooldownSymbols.size > 0) {
    console.log(`⏱️  Cooldown active for: ${[...cooldownSymbols].join(", ")}`);
  }

  // ── Daily hard loss limit ───────────────────────────────────────────
  // If today's total PnL < -dailyLossLimitPct% of balance → halt trading
  const dailyLossLimitPct = cfg.daily_loss_limit_pct || 5; // default 5%
  const { data: todayTrades } = await supabase
    .from("trades")
    .select("pnl")
    .in("result", ["win", "loss", "WIN", "LOSS"])
    .gte("created_at", new Date(new Date().setUTCHours(0,0,0,0)).toISOString());

  const todayPnl = (todayTrades || []).reduce((s: number, t: any) => s + (parseFloat(t.pnl) || 0), 0);
  const dailyLossLimit = -(balance * dailyLossLimitPct / 100);
  if (todayPnl <= dailyLossLimit) {
    console.log(`🛑 Daily loss limit hit: $${todayPnl.toFixed(2)} <= $${dailyLossLimit.toFixed(2)} (${dailyLossLimitPct}% of $${balance})`);
    return new Response(JSON.stringify({
      status: "daily_loss_limit",
      today_pnl: todayPnl,
      limit: dailyLossLimit,
      message: `Trading halted — daily loss limit of ${dailyLossLimitPct}% reached`,
    }), { headers: CORS });
  }

  const signals: any[]  = [];
  const scanLog: string[] = [];
  const session = getTradingSession();
  const mtfCache: Record<string, any> = {}; // MTF confluence, computed once per symbol per cycle

  for (const symbol of allSymbolsList) {
    try {
      // ── Duplicate guard ──
      const _dup = await supabase.from("trades").select("id")
        .eq("symbol", symbol)
        .gte("created_at", new Date(Date.now()-5*60*1000).toISOString())
        .limit(1);
      if (_dup.data && _dup.data.length > 0) {
        scanLog.push(`${symbol}: duplicate_blocked`); continue;
      }

      // ── Cooldown check — skip if lost on this symbol in last 15 min ──
      if (cooldownSymbols.has(symbol)) {
        scanLog.push(`${symbol}: cooldown_active (15min after loss)`);
        console.log(`⏱️  ${symbol}: skipped — in cooldown`);
        continue;
      }

      // ── STEP 1: Session check (forex only) ──
      const isSynthetic = symbol.startsWith("R_") || symbol.startsWith("BOOM") ||
                          symbol.startsWith("CRASH") || symbol.startsWith("JD") ||
                          symbol.startsWith("1HZ") || symbol.startsWith("STPX");
      // Crypto trades 24/7 but only during active sessions for best signals
      const isCrypto    = symbol.startsWith("cry");
      if (!isSynthetic && !isCrypto && !session.active) {
        scanLog.push(`${symbol}: off-hours`); continue;
      }
      // Crypto: skip deep off-hours (midnight-6am UTC) — low volume, bad signals
      if (isCrypto) {
        const h = new Date().getUTCHours();
        if (h >= 0 && h < 6) { scanLog.push(`${symbol}: crypto off-hours`); continue; }
      }

      // Fetch candles
      const [c1m, c5m] = await Promise.all([fetchCandles(symbol, 60, 200), fetchCandles(symbol, 300, 100)]);
      if (c1m.length < 60) {
        // Distinguish "the feed gave us nothing" from "this symbol is genuinely thin".
        scanLog.push(`${symbol}: ${c1m.length === 0 ? "no candles from any gateway" : `only ${c1m.length} candles`}`);
        continue;
      }

      // ── STEP 2: HMM + OGD Ensemble Regime Detection ──
      // TRUE HMM Viterbi → then OGD ensemble combines with rules + momentum
      const hmmObs     = extractHMMObservations(c1m);
      const hmmResult  = (HMM_MODEL && hmmObs.length > 0)
        ? hmmViterbi(hmmObs)
        : detectMarketRegime(c1m);

      // Build features early for OGD (need for rules-based detector)
      const featuresEarly = buildFeatures(c1m, c5m);

      // OGD Ensemble: combines HMM + rules + momentum with learned weights
      const ogdResult = ogdEnsembleRegime(hmmResult.name, featuresEarly, c1m);

      // Use OGD ensemble result as final regime
      const regime = {
        state:         hmmResult.state,
        name:          ogdResult.name,
        tradable:      ogdResult.tradable,
        allowedAction: ogdResult.allowedAction,
        // ── New HMM fields from upgraded Viterbi ──
        regimeConfidence: hmmResult.regimeConfidence || 0.5,
        transitionRisk:   hmmResult.transitionRisk   || 0.5,
        expectedDuration: hmmResult.expectedDuration || 5,
        regimeMature:     hmmResult.regimeMature     || false,
        entropy:          hmmResult.entropy          || 1.0,
        stateProbs:       hmmResult.stateProbs       || [],
      };

      // ── HMM Full Exploitation ──────────────────────────────────
      // Apply entropy/confidence/transition adjustments to signal confidence
      // (will be applied after signal is generated below)
      const hmmMeta = {
        entropy:      regime.entropy,
        transRisk:    regime.transitionRisk,
        mature:       regime.regimeMature,
        confidence:   regime.regimeConfidence,
        expectedDur:  regime.expectedDuration,
      };

      // Log ensemble decision
      if (ogdResult.name !== hmmResult.name) {
        console.log(`⚖️ ${symbol}: HMM=${hmmResult.name} → OGD=${ogdResult.name} (conf=${ogdResult.confidence.toFixed(2)})`);
      }
      console.log(`🔬 HMM meta: entropy=${hmmMeta.entropy.toFixed(2)} transRisk=${hmmMeta.transRisk.toFixed(2)} mature=${hmmMeta.mature} regimeConf=${(hmmMeta.confidence*100).toFixed(0)}%`);

      const isSpikeSym = symbol.startsWith("BOOM") || symbol.startsWith("CRASH");

      // ── RSI sanity filter for BOOM/CRASH ────────────────────────────
      // CRASH SELL requires RSI to not be at extremes in wrong direction
      // RSI=99 means pure uptrend — CRASH won't spike down in this condition
      // BOOM BUY requires RSI not to be in extreme downtrend
      if (isSpikeSym) {
        const c1mRsi = c1m.map((x: any) => parseFloat(x.close));
        const currentRsi = calcRSI(c1mRsi);
        const isCrash = symbol.startsWith("CRASH");
        const isBoom  = symbol.startsWith("BOOM");

        // CRASH: block if RSI > 72 (too overbought = uptrend too strong for crash spike)
        // CRASH: RSI block removed — Poisson process gates timing, not RSI
        if (isCrash && currentRsi > 90) {
          scanLog.push(`${symbol}: rsi_block_crash RSI=${currentRsi.toFixed(1)} — extreme only`);
          continue;
        }
        // BOOM: RSI block removed — Poisson process gates timing, not RSI
        // BOOM spikes happen regardless of trend direction
        if (isBoom && currentRsi < 10) {
          scanLog.push(`${symbol}: rsi_block_boom RSI=${currentRsi.toFixed(1)} — extreme only`);
          continue;
        }
        console.log(`📈 ${symbol} RSI=${currentRsi.toFixed(1)} — passed RSI filter`);
      }

      // ── PHASE 1+2: Poisson + Topological gate for BOOM/CRASH ──────────
      // Novel mathematics: only enter when spike probability is elevated
      // AND pre-spike compression pattern is detected
      if (isSpikeSym) {
        try {
          const isBoom   = symbol.startsWith("BOOM");
          // The spike age needs SPIKE_LOOKBACK ticks (600 could not see one average gap
          // three scans in ten). Everything else below was tuned on 600 ticks and keeps
          // exactly that view, so its behaviour does not change.
          const longTicks = await fetchTicks(symbol, SPIKE_LOOKBACK);
          const rawTicks  = longTicks.slice(-600);
          if (longTicks.length) (globalThis as any)[`${symbol}_last_price`] = Number(longTicks[longTicks.length - 1]);

          if (rawTicks.length >= 50) {
            // PHASE 1: Poisson Inter-Spike Arrival Time
            const ticksSinceSpike = detectLastSpike(longTicks, isBoom);
            const poissonResult   = poissonSpikeProbability(symbol, ticksSinceSpike, 50);

            console.log(`📊 ${symbol} Poisson: ${poissonResult.verdict} | ticks_since_spike=${ticksSinceSpike}`);

            // Logged only. Without the overdue boost the 50-tick chance is fixed per index:
            // 9.7% on Boom 500 but 7.2% on Crash 500, 6.7% on Crash 1000 and 6.1% on
            // Boom 1000. A blocking 8% floor would shut those three out for good.
            if (poissonResult.probability < 0.08) {
              scanLog.push(`${symbol}: poisson_low_LOGONLY — ${poissonResult.verdict}`);
            }

            // PHASE 2: Topological pre-spike pattern
            const topoResult = topologicalPreSpikeScore(rawTicks, 30);
            console.log(`🔺 ${symbol} Topo: ${topoResult.details} pattern=${topoResult.preSpikePattern}`);

            // Both must agree for strongest signal
            // If Poisson says overdue AND topo says compressed → high conviction
            // If only one agrees → lower confidence (still trade but note it)
            const highConviction = poissonResult.overdue && topoResult.preSpikePattern;
            // FIX: Only block if Poisson probability is very low < 6%
            // Don't require BOTH overdue AND compressed — that's too strict
            // Either condition alone is sufficient to allow the trade
            const lowConviction = poissonResult.probability < 0.06;

            if (lowConviction) {
              scanLog.push(`${symbol}: poisson_too_low_LOGONLY — prob=${(poissonResult.probability*100).toFixed(1)}% < 6%`);
            }

            // Attach spike metadata to signal for confidence adjustment
            (globalThis as any)[`${symbol}_spike_meta`] = {
              ticksSinceSpike,
              poissonProb:      poissonResult.probability,
              overdueRatio:     poissonResult.overdueRatio,
              compressionScore: topoResult.compressionScore,
              bettiProxy:       topoResult.bettiProxy,
              highConviction,
              confidenceBoost:  highConviction ? 8 : 0,
            };

            scanLog.push(`${symbol}: spike_gate_passed prob=${(poissonResult.probability*100).toFixed(1)}% compress=${(topoResult.compressionScore*100).toFixed(0)}%`);

            // ── Hawkes Process: self-exciting spike intensity ──────
            // Each recent spike increases probability of another soon
            // λ(t) = μ + α × Σ exp(-β(t-t_i)) for previous spikes
            const hawkesLambda  = hawkesIntensity(rawTicks, symbol);
            const baseLambda    = 0.001;
            const excitation    = hawkesLambda / (baseLambda + 1e-10);

            // Also get adaptive lambda from recent spike history
            const adaptiveAvgGap = getAdaptiveLambda(symbol, rawTicks);
            const baseAvgGap     = BOOM_CRASH_AVG_TICKS[symbol] || 600;
            const lambdaShift    = adaptiveAvgGap / (baseAvgGap + 1e-10);

            if (excitation > 2.0) {
              // Spike cluster forming — boost confidence
              scanLog.push(`${symbol}: HAWKES_excited excitation=${excitation.toFixed(1)}x → spike cluster forming`);
              (globalThis as any)[`${symbol}_spike_meta`].confidenceBoost += 8;
            } else if (excitation > 1.3) {
              scanLog.push(`${symbol}: HAWKES_elevated excitation=${excitation.toFixed(1)}x`);
              (globalThis as any)[`${symbol}_spike_meta`].confidenceBoost += 4;
            }

            // Adaptive lambda: if spikes happening faster than historical → more opportunity
            if (lambdaShift < 0.8) {
              scanLog.push(`${symbol}: ADAPTIVE_LAMBDA faster spikes gap=${adaptiveAvgGap.toFixed(0)} vs base=${baseAvgGap}`);
              (globalThis as any)[`${symbol}_spike_meta`].confidenceBoost += 5;
            } else if (lambdaShift > 1.3) {
              scanLog.push(`${symbol}: ADAPTIVE_LAMBDA slower spikes gap=${adaptiveAvgGap.toFixed(0)} vs base=${baseAvgGap}`);
              (globalThis as any)[`${symbol}_spike_meta`].confidenceBoost -= 3;
            }

          } else {
            console.log(`⚠️  ${symbol}: insufficient ticks for Poisson/Topo (${rawTicks.length})`);
          }
        } catch(spikeErr) {
          console.log(`⚠️  ${symbol}: spike gate error: ${spikeErr}`);
          // fail open — proceed without gate if tick fetch fails
        }
      }

      // BOOM/CRASH trade in ALL regimes — spikes happen even in ranging markets
      // VIX (R_) also trades in ranging — oscillation is predictable
      // HMM only blocks forex/crypto in ranging/high-vol conditions
      const isVIX = symbol.startsWith("R_") || symbol.startsWith("1HZ");
      const bypassHMM = isSpikeSym || isVIX;

      if (!regime.tradable && !bypassHMM) {
        scanLog.push(`${symbol}: HMM→${regime.name} (skipping — unfavorable regime)`);
        console.log(`🚫 ${symbol}: HMM blocked — ${regime.name}`);
        continue;
      }
      if (!regime.tradable && bypassHMM) {
        scanLog.push(`${symbol}: HMM→${regime.name} bypassed (spike/VIX trades all regimes)`);
      }
      if (!regime.tradable && isSpikeSym) {
        console.log(`⚡ ${symbol}: HMM→${regime.name} but BOOM/CRASH allowed in all regimes`);
      } else {
        console.log(`✅ ${symbol}: HMM→${regime.name} (allowed:${regime.allowedAction})`);
      }

      // ── News Guard — skip forex during high-impact events ──
      const newsCheck = await checkNewsGuard(symbol);
      if (newsCheck.blocked) {
        scanLog.push(`${symbol}: ${newsCheck.reason}`);
        continue;
      }

      let sig: any;
      const features = featuresEarly; // reuse features computed for OGD

      if (ML_MODELS[symbol]) {
        // ── STEP 3: ML Prediction — Specialist Routing ──
        const specData   = SPECIALIST_MODELS[symbol];
        const hurst_val  = features[44] || 0.5;
        const kurt_val   = features[52] || 1.0;
        const specRegime = hurst_val > 0.58 ? "trending" : (hurst_val < 0.42 || kurt_val > 3.0) ? "volatile" : "ranging";

        if (specData) {
          const specResult = mlPredictSpecialist(specData, specRegime, features);
          if (specResult && specResult.action !== "HOLD") {
            sig = specResult;
            scanLog.push(`${symbol}: specialist_${specRegime}→${sig.action} ${sig.confidence}%`);
          } else {
            sig = mlPredict(ML_MODELS[symbol], features);
            if (specResult?.action === "HOLD") {
              scanLog.push(`${symbol}: spec_blocked, general→${sig.action}`);
            }
          }
        } else {
          sig = mlPredict(ML_MODELS[symbol], features);
        }

        if (sig.action === "HOLD") {
          scanLog.push(`${symbol}: ML→HOLD (${sig.reason})`); continue;
        }

        // ── SPIKE-CAPTURE TIMING GATE (Boom BUY / Crash SELL) ──────────
        // The spike-direction trade only pays if the spike is DUE. Entering
        // mid-cycle (the dead zone) is the source of late-entry losses.
        // Boom spike = UP  → BUY  is the capture trade → needs overdue.
        // Crash spike = DOWN → SELL is the capture trade → needs overdue.
        // The DRIFT trade (Boom SELL / Crash BUY) rides between spikes and
        // does NOT need this gate — it keeps the loose entry.
        {
          const _sm = (globalThis as any)[`${symbol}_spike_meta`];
          // ── entry gates, now measurement-driven ────────────────────────
          // Mode comes from bot_config.boom_entry_gate_mode and defaults to "log".
          // In "log" mode nothing here refuses a signal; it records what it would have
          // done. The gates below encode the belief that the spike clock has memory,
          // and until boom_entry_exit.py settles that on 200+ gaps, throwing away about
          // half the SELL signals on the strength of ~20 gaps is the larger risk.
          const _gateMode = String((cfg as any)?.boom_entry_gate_mode || "log");
          const _enforce  = _gateMode === "enforce";
          const _hazRows  = await loadHazard(supabase);
          const _ageTicks: number | null =
            (_sm && typeof _sm.ticksSinceSpike === "number") ? _sm.ticksSinceSpike
            : (_sm && typeof _sm.overdueRatio === "number")
              ? Math.round(_sm.overdueRatio * (BOOM_CRASH_AVG_TICKS[symbol] || 1000))
              : null;
          const _holdTicks = Math.round((sig.optimalHoldMins || 5) * 60);
          const _measured  = measuredSpikeChance(_hazRows, symbol, _ageTicks, _holdTicks);

          if (_measured !== null) {
            // Memory was confirmed: gate on the measured chance for this age, not on a
            // fixed ratio. A drift SELL is refused when a spike is too likely over its
            // hold; a capture BUY is refused when it is not likely enough.
            const _isDriftM =
              (symbol.startsWith("BOOM")  && sig.action === "SELL") ||
              (symbol.startsWith("CRASH") && sig.action === "BUY");
            const _sellMax = Number((cfg as any)?.boom_sell_spike_max ?? 0.45);
            const _buyMin  = Number((cfg as any)?.boom_buy_spike_min ?? 0.55);
            if (_isDriftM && _measured > _sellMax) {
              scanLog.push(`${symbol}: measured_spike_block${_enforce ? "" : "_LOGONLY"} — ${sig.action}, p(spike over hold)=${(_measured*100).toFixed(0)}% > ${(_sellMax*100).toFixed(0)}%`);
              if (_enforce) continue;
            } else if (!_isDriftM && _measured < _buyMin) {
              scanLog.push(`${symbol}: measured_capture_block${_enforce ? "" : "_LOGONLY"} — ${sig.action}, p(spike over hold)=${(_measured*100).toFixed(0)}% < ${(_buyMin*100).toFixed(0)}%`);
              if (_enforce) continue;
            }
          } else if (_sm && _ageTicks === null) {
            // No spike inside the lookback. Age is UNKNOWN, and unknown is not overdue:
            // the old code reported the window length here and every such scan blocked
            // a SELL and passed a BUY for no reason in the price.
            scanLog.push(`${symbol}: spike_age_unknown — no spike within ${SPIKE_LOOKBACK} ticks, no gate applied`);
          }

          if (_sm && typeof _sm.overdueRatio === "number" && _measured === null) {
            const _isCapture =
              (symbol.startsWith("BOOM")  && sig.action === "BUY") ||
              (symbol.startsWith("CRASH") && sig.action === "SELL");
            // BUY (Boom) / SELL (Crash) fires if EITHER:
            //  (a) spike reasonably due: overdueRatio >= 0.55 (loosened from
            //      0.85 — was starving us of BUYs), OR
            //  (b) a strong pre-spike pattern is already forming
            //      (compressionScore high) — catch the burst regardless of
            //      timing, so big up-moves aren't missed.
            const _GATE = 0.55;
            const _overdueEnough = _sm.overdueRatio >= _GATE;
            const _burstForming  = (_sm.compressionScore || 0) > 0.30;
            if (_isCapture && !_overdueEnough && !_burstForming) {
              scanLog.push(`${symbol}: spike_capture_blocked${_enforce ? "" : "_LOGONLY"} — ${sig.action} (ratio ${_sm.overdueRatio.toFixed(2)}<${_GATE}, compress ${((_sm.compressionScore||0)*100).toFixed(0)}%) — not due, no burst`);
              if (_enforce) continue;
            }

            // ── SELL DANGER-GATE (Lever 1, measured) ───────────────────────
            // Research (5000-tick × 2 windows, BOOM500): inter-spike CV≈0.62
            // (NOT memoryless) and hazard RISES with elapsed ticks. So a fresh
            // DRIFT trade (Boom SELL / Crash BUY) entered late in the cycle is
            // entering right as a spike becomes likely — that spike gaps the
            // stop. Refuse the drift entry when overdueRatio >= DANGER (0.70),
            // i.e. past ~70% of the mean gap, in the rising-hazard zone.
            // (We can't hedge from the server, but we can avoid entering here.)
            const _isDrift =
              (symbol.startsWith("BOOM")  && sig.action === "SELL") ||
              (symbol.startsWith("CRASH") && sig.action === "BUY");
            const _DANGER = 0.70;
            if (_isDrift && _sm.overdueRatio >= _DANGER) {
              scanLog.push(`${symbol}: drift_danger_block${_enforce ? "" : "_LOGONLY"} — ${sig.action}, overdueRatio ${_sm.overdueRatio.toFixed(2)} >= ${_DANGER} (belief untested; set boom_entry_gate_mode=enforce to act on it)`);
              if (_enforce) continue;
            }
            if (_isCapture) {
              const _why = _overdueEnough ? `overdue ${_sm.overdueRatio.toFixed(2)}` : `burst compress ${((_sm.compressionScore||0)*100).toFixed(0)}%`;
              scanLog.push(`${symbol}: spike_capture_OK — ${sig.action} (${_why})`);
            }
          }
        }

        // ── STEP 4: HMM direction alignment ──
        // Only allow signal if it matches HMM regime direction
        // Exception: weak trends allow both directions if confidence is very high
        if (regime.allowedAction !== "NONE" && regime.allowedAction !== "ANY" &&
           regime.name !== "WeakUptrend" && regime.name !== "WeakDowntrend") {
          if (sig.action !== regime.allowedAction) {
            scanLog.push(`${symbol}: HMM_direction_blocked — regime says ${regime.allowedAction} but ML says ${sig.action}`);
            continue;
          }
        }

        // ── STEP 5: Indicator confirmation ──
        const { confirmed, reason } = confirmWithIndicators(features, sig.action, sig.confidence, symbol);
        if (!confirmed) {
          scanLog.push(`${symbol}: indicator_rejected:${reason}`); continue;
        }

        // ── Pre-calculate FPT for Bayesian (inline, no extra fetch) ──
        const fpt_inline = firstPassageTime(
          [], sig.action, symbol,
          features[27] || 0.003,  // garch_vol
          features[29] || 0,      // ou_zscore
          sig.confidence,
          sig.optimalHoldMins || 5   // hold-aligned TP reachability
        );

        // ── STEP 6: TRUE Bayesian Win Probability ──
        // P(win|conditions) = P(conditions|win) × P(win) / P(conditions)
        // Uses trained win rate as prior, updates with 7 likelihood factors
        // Runs in microseconds — pure math, no simulation
        // Use actual trained win rate as Bayesian prior
        const mlWinRate = mlRows?.find((r: any) => r.symbol === symbol)?.win_rate || 0.65;
        const bayesian = trueBayesianWinProb(
          c1m, sig.action, symbol, features,
          mlWinRate, regime.name,
          features[40] || 0.5  // session_strength (last feature)
        );
        // FIX: Lowered Bayesian threshold 0.55→0.52
        // 0.55 was blocking too many valid signals — 0.52 still above break-even
        if (bayesian.winProb < 0.52) {
          scanLog.push(`${symbol}: bayes_skip P(win)=${(bayesian.winProb*100).toFixed(1)}% prior→posterior (${bayesian.recommendation})`);
          continue;
        }
        // Boost confidence for strong Bayesian signal
        const bayesianBoost = bayesian.winProb >= 0.72 ? 4
                            : bayesian.winProb >= 0.62 ? 2
                            : 0;

        // ── STEP 7: AI Brain — check loss patterns ──
        const fingerprint = buildMarketFingerprint(features, symbol, sig.action, regime.name, session.name);
        const brainCheck  = await checkAIBrainPatterns(supabase, fingerprint, symbol, sig.action);
        if (brainCheck.blocked) {
          scanLog.push(`${symbol}: ${brainCheck.reason}`);
          console.log(`🧠 AI Brain blocked ${symbol}: ${brainCheck.reason}`);
          continue;
        }

        // Apply win pattern boost
        const finalConf = Math.min(95, sig.confidence + brainCheck.boost);
        const bayesianFinalConf = Math.min(95, finalConf + bayesianBoost + brainCheck.boost);
        sig = { ...sig, confidence: bayesianFinalConf, regime: regime.name, fingerprint, features,
          bayesian_win_prob: bayesian.winProb,
          bayesian_rec: bayesian.recommendation,
          bayesian_factors: bayesian.factors };

        // ── Boom/Crash direction: NO forced flip. ───────────────────────
        // Both drift (Boom SELL / Crash BUY) and spike-capture (Boom BUY /
        // Crash SELL) are valid. Direction comes from the strategy/ML; risk
        // is handled by capped SL + the spike-capture timing gate above.

        // ── OFI + Rough Volatility + Regime Adaptive ──────────────────
        const closes4ofi = c1m.map((x: any) => parseFloat(x.close));
        const ofi         = calcOFI(c1m, 20);
        const hurst       = calcHurstFast(closes4ofi, 40);
        const adaptStrat  = getAdaptiveStrategy(hurst, regime.name, ofi);

        // Apply regime-based confidence adjustment
        sig.confidence = Math.max(10, Math.min(95, sig.confidence + adaptStrat.confidence_boost));

        // ── Per-Symbol Strategy Override ──────────────────────────────
        // Use data-driven strategy map instead of generic one-size-fits-all
        // Each symbol routes to the methodology proven to fit its market structure
        const symStrategy = SYMBOL_STRATEGY_MAP[symbol];
        if (symStrategy) {
          const stratSig = getStrategySignal(symStrategy.strategy, c1m, features, symbol);
          if (stratSig.action) {
            // Strategy map has a signal — use it to validate or override ML
            if (stratSig.action === sig.action) {
              // ML and strategy agree — strong confluence boost
              sig.confidence = Math.min(95, sig.confidence + 12);
              scanLog.push(`${symbol}: STRATEGY_CONFIRM ${symStrategy.strategy} agrees with ML conf+=12`);
            } else {
              // ML and strategy disagree — strategy wins (it's data-driven per pair)
              const prevAction = sig.action;
              sig.action = stratSig.action;
              sig.confidence = Math.max(55, stratSig.conf);
              scanLog.push(`${symbol}: STRATEGY_OVERRIDE ${symStrategy.strategy} overrides ML (${prevAction}→${stratSig.action}) conf=${stratSig.conf}`);
            }
            scanLog.push(`${symbol}: ${stratSig.reason}`);
          } else {
            // Strategy has no signal — penalize confidence (wrong conditions)
            sig.confidence = Math.max(10, sig.confidence - 15);
            scanLog.push(`${symbol}: STRATEGY_NOSIGNAL ${symStrategy.strategy}: ${stratSig.reason} conf-=15`);
          }
          // Apply optimal hold duration from strategy map
          sig.optimalHoldMins = symStrategy.holdMins;
        }

        // ── OU Z-Score Override for VIX/JD ──────────────────────────
        // When z-score > 2.0 → price is 2σ above mean → statistically MUST revert
        // This is a 95% probability event by Gaussian distribution
        const isMeanRev  = symbol.startsWith("R_") || symbol.startsWith("JD") || symbol.startsWith("1HZ");
        if (isMeanRev) {
          const ouData     = ouFeatures(closes4ofi, 100);
          const ouZ        = ouData.zscore;
          const ouMu       = ouData.mu;
          const ouStd      = ouData.std;
          const ouHL       = ouData.halfLife;
          const ouVel      = ouData.ouVelocity;
          const ouR2       = ouData.rSquared;
          const ouTP       = ouData.tpTarget;
          const ouContract = ouData.contractMinutes;

          // ── R² gate: if OU model doesn't fit, check regime ──
          if (ouR2 < 0.15) {
            // Low R² means one of two things:
            // 1. True random walk → skip (Hurst ~0.5)
            // 2. Trending market → OU doesn't apply but trend does (Hurst > 0.55)
            const hurstNow = ((): number => {
              const c = closes4ofi.slice(-40);
              if (c.length < 20) return 0.5;
              const n = c.length; const hm = c.reduce((a:number,b:number)=>a+b,0)/n;
              const dev = c.map((x:number)=>x-hm);
              const cum = dev.map((_:number,i:number)=>dev.slice(0,i+1).reduce((a:number,b:number)=>a+b,0));
              const R = Math.max(...cum)-Math.min(...cum);
              const S = Math.sqrt(c.reduce((a:number,b:number)=>a+(b-hm)**2,0)/n)+1e-10;
              return R>0 ? Math.log(R/S)/Math.log(n) : 0.5;
            })();

            if (hurstNow > 0.58) {
              // Trending market — OU doesn't apply, but note the trend direction
              scanLog.push(`${symbol}: OU_trending_market R²=${ouR2.toFixed(2)} H=${hurstNow.toFixed(2)} — routing to trend mode`);
              // Don't adjust confidence here — let EMA/ML handle it
            } else if (hurstNow < 0.42) {
              // Mean-reverting but OU doesn't fit well — still use z-score weakly
              scanLog.push(`${symbol}: OU_weak_revert R²=${ouR2.toFixed(2)} H=${hurstNow.toFixed(2)} z=${ouZ.toFixed(2)} — weak signal`);
              if (Math.abs(ouZ) >= 2.5) {
                const ouAction = ouZ > 0 ? "SELL" : "BUY";
                if (ouAction === sig.action) {
                  sig.confidence = Math.min(95, sig.confidence + 5);
                  scanLog.push(`${symbol}: OU_extreme_override z=${ouZ.toFixed(2)} conf+=5`);
                }
              }
            } else {
              // True random walk — skip OU entirely
              scanLog.push(`${symbol}: OU_random_walk R²=${ouR2.toFixed(2)} H=${hurstNow.toFixed(2)} — no OU edge`);
            }
          } else {
            // ── Direction signal from z-score ──
            const ouAction = ouZ > 0 ? "SELL" : "BUY"; // above mean=SELL, below=BUY

            // ── Velocity check: is price MOVING TOWARD mean? ──
            const movingToMean = (ouZ > 0 && ouVel < 0) || (ouZ < 0 && ouVel > 0);

            if (Math.abs(ouZ) >= 2.0) {
              if (ouAction !== sig.action) {
                scanLog.push(`${symbol}: OU_override z=${ouZ.toFixed(2)} R²=${ouR2.toFixed(2)} forcing ${ouAction} HL=${ouHL.toFixed(1)}min`);
                sig.action = ouAction;
                sig.confidence = Math.min(95, sig.confidence + 12);
              } else {
                const velBonus = movingToMean ? 8 : 3;
                sig.confidence = Math.min(95, sig.confidence + velBonus);
                scanLog.push(`${symbol}: OU_confirmed z=${ouZ.toFixed(2)} vel=${ouVel.toFixed(4)} movingToMean=${movingToMean} conf+=${velBonus}`);
              }
              // Store OU TP target and contract duration on signal
              sig.ouTPTarget      = ouTP;
              sig.ouContractMins  = ouContract;
              sig.ouHalfLife      = ouHL;
              scanLog.push(`${symbol}: OU_targets TP=${ouTP.toFixed(5)} contract=${ouContract}min HL=${ouHL.toFixed(1)}`);

            } else if (Math.abs(ouZ) >= 1.5) {
              if (ouAction === sig.action) {
                const velBonus = movingToMean ? 6 : 3;
                sig.confidence = Math.min(95, sig.confidence + velBonus);
                scanLog.push(`${symbol}: OU_boost z=${ouZ.toFixed(2)} vel=${ouVel.toFixed(4)} conf+=${velBonus}`);
              } else {
                sig.confidence = Math.max(10, sig.confidence - 5);
                scanLog.push(`${symbol}: OU_conflict z=${ouZ.toFixed(2)} conf-=5`);
              }
            } else {
              scanLog.push(`${symbol}: OU_neutral z=${ouZ.toFixed(2)} R²=${ouR2.toFixed(2)}`);
            }

            // ── Half-life gate: if HL > 30 candles, reversion too slow for 5min contract ──
            if (ouHL > 30) {
              sig.confidence = Math.max(10, sig.confidence - 10);
              scanLog.push(`${symbol}: OU_slow_revert HL=${ouHL.toFixed(1)} conf-=10`);
            }

            // ── Stake multiplier from z-score magnitude (Kelly-inspired) ──
            // Larger deviation = stronger edge = larger position
            sig.ouStakeMult = Math.min(2.5, 1.0 + Math.max(0, Math.abs(ouZ) - 1.5) * 0.5);
          }
        }

        // ── Bollinger Band confirmation for VIX/JD ───────────────────
        if (isMeanRev) {
          const bb20 = closes4ofi.slice(-20);
          const bbMid  = bb20.reduce((a: number, b: number) => a+b, 0) / 20;
          const bbStd  = Math.sqrt(bb20.reduce((s: number, v: number) => s + Math.pow(v-bbMid, 2), 0) / 20);
          const bbUpper = bbMid + 2*bbStd;
          const bbLower = bbMid - 2*bbStd;
          const price   = closes4ofi[closes4ofi.length-1];
          const belowLower = price < bbLower;
          const aboveUpper = price > bbUpper;
          if ((sig.action === "BUY" && belowLower) || (sig.action === "SELL" && aboveUpper)) {
            sig.confidence = Math.min(95, sig.confidence + 8);
            scanLog.push(`${symbol}: BB_extreme_confirmed conf+=8`);
          } else if ((sig.action === "BUY" && aboveUpper) || (sig.action === "SELL" && belowLower)) {
            sig.confidence = Math.max(10, sig.confidence - 10);
            scanLog.push(`${symbol}: BB_conflict conf-=10`);
          }
        }

        // ── Enhanced OFI ─────────────────────────────────────────────
        const ofiEnhanced = calcOFIEnhanced(c1m, 20);
        // Wire enhanced OFI into signal confidence
        if (ofiEnhanced.divergence) {
          sig.confidence = Math.max(10, sig.confidence - 12);
          scanLog.push(`${symbol}: OFI_divergence price≠flow conf-=12`);
        }
        if (ofiEnhanced.regime === "buying" && sig.action === "BUY") {
          sig.confidence = Math.min(95, sig.confidence + 8);
          scanLog.push(`${symbol}: OFI_cumDelta_bullish Δ=${ofiEnhanced.cumulativeDelta.toFixed(2)} conf+=8`);
        } else if (ofiEnhanced.regime === "selling" && sig.action === "SELL") {
          sig.confidence = Math.min(95, sig.confidence + 8);
          scanLog.push(`${symbol}: OFI_cumDelta_bearish Δ=${ofiEnhanced.cumulativeDelta.toFixed(2)} conf+=8`);
        } else if (
          (ofiEnhanced.regime === "selling" && sig.action === "BUY") ||
          (ofiEnhanced.regime === "buying"  && sig.action === "SELL")
        ) {
          sig.confidence = Math.max(10, sig.confidence - 10);
          scanLog.push(`${symbol}: OFI_regime_conflict ${ofiEnhanced.regime} vs ${sig.action} conf-=10`);
        }
        // Volume-weighted OFI replaces basic OFI in signal scoring
        const vwOFI = ofiEnhanced.volumeWeighted;
        if ((sig.action==="BUY" && vwOFI>0.65) || (sig.action==="SELL" && vwOFI<0.35)) {
          sig.confidence = Math.min(95, sig.confidence + 6);
          scanLog.push(`${symbol}: OFI_volweighted=${vwOFI.toFixed(2)} conf+=6`);
        }

        // ── GARCH Full Exploitation ──────────────────────────────────
        const garchReturns = closes4ofi.slice(1).map((v:number,i:number) =>
          (v - closes4ofi[i]) / (closes4ofi[i] + 1e-10));
        const garch = garchFull(garchReturns);

        // Volatility regime adjustments
        if (garch.isHighVol) {
          sig.confidence = Math.max(10, sig.confidence - 15);
          scanLog.push(`${symbol}: GARCH_high_vol ratio=${garch.volRatio.toFixed(2)} trend=${garch.volTrend} conf-=15`);
        } else if (garch.isLowVol) {
          sig.confidence = Math.min(95, sig.confidence + 8);
          scanLog.push(`${symbol}: GARCH_low_vol ratio=${garch.volRatio.toFixed(2)} conf+=8 — ideal entry conditions`);
        }
        // Rising volatility warning
        if (garch.volTrend === "rising") {
          sig.confidence = Math.max(10, sig.confidence - 8);
          scanLog.push(`${symbol}: GARCH_vol_rising forecast=${(garch.forecastVol*100).toFixed(3)}% conf-=8`);
        } else if (garch.volTrend === "falling") {
          sig.confidence = Math.min(95, sig.confidence + 5);
          scanLog.push(`${symbol}: GARCH_vol_falling — calming market conf+=5`);
        }
        // Store GARCH stake/SL multipliers on signal
        sig.garchStakeMult = garch.stakeMult;
        sig.garchSLMult    = garch.slMult;

        // ── KALMAN Full Exploitation ──────────────────────────────────
        const kalman = kalmanFull(closes4ofi);

        // Structural break detection
        if (kalman.structuralBreak) {
          sig.confidence = Math.max(10, sig.confidence - 20);
          scanLog.push(`${symbol}: KALMAN_structural_break innZ=${kalman.innovationZscore.toFixed(2)} conf-=20`);
        }
        // Signal quality from Kalman
        if (kalman.signalQuality > 0.7) {
          sig.confidence = Math.min(95, sig.confidence + 8);
          scanLog.push(`${symbol}: KALMAN_high_quality=${kalman.signalQuality.toFixed(2)} vel=${kalman.velocity.toFixed(5)} conf+=8`);
        } else if (kalman.signalQuality < 0.25) {
          sig.confidence = Math.max(10, sig.confidence - 8);
          scanLog.push(`${symbol}: KALMAN_low_quality=${kalman.signalQuality.toFixed(2)} conf-=8`);
        }
        // Velocity alignment check
        const kalmanDirMatch = (sig.action==="BUY" && kalman.velocity > 0) ||
                               (sig.action==="SELL" && kalman.velocity < 0);
        if (!kalmanDirMatch && Math.abs(kalman.velocity) > 0.0001) {
          sig.confidence = Math.max(10, sig.confidence - 10);
          scanLog.push(`${symbol}: KALMAN_vel_conflict vel=${kalman.velocity.toFixed(5)} conf-=10`);
        } else if (kalmanDirMatch && kalman.trendStrength > 0.5) {
          sig.confidence = Math.min(95, sig.confidence + 6);
          scanLog.push(`${symbol}: KALMAN_vel_confirmed strength=${kalman.trendStrength.toFixed(2)} conf+=6`);
        }
        // Acceleration check — decelerating trend = exhaustion
        if (kalmanDirMatch && kalman.acceleration !== 0) {
          const decelerating = (sig.action==="BUY"  && kalman.acceleration < 0) ||
                               (sig.action==="SELL" && kalman.acceleration > 0);
          if (decelerating && Math.abs(kalman.acceleration) > Math.abs(kalman.velocity)*0.3) {
            sig.confidence = Math.max(10, sig.confidence - 8);
            scanLog.push(`${symbol}: KALMAN_deceleration acc=${kalman.acceleration.toFixed(6)} — trend exhausting conf-=8`);
          }
        }
        // Store Kalman dynamic SL
        sig.kalmanDynamicSL = kalman.dynamicSL;

        // ── Signal Longevity ─────────────────────────────────────────
        const longevity  = calcSignalHalfLife(closes4ofi);
        const noiseChk   = detectNoiseVsReversal(closes4ofi, sig.action);
        if (isMeanRev) {
          if (longevity.exitWarning && !noiseChk.isNoise) {
            sig.confidence = Math.max(10, sig.confidence - 15);
            scanLog.push(`${symbol}: signal_dead HL=${longevity.halfLife} conf-=15`);
          } else if (longevity.strength === "fading") {
            sig.confidence = Math.max(10, sig.confidence - 5);
            scanLog.push(`${symbol}: signal_fading HL=${longevity.halfLife} conf-=5`);
          } else if (longevity.strength === "strong") {
            sig.confidence = Math.min(95, sig.confidence + 5);
            scanLog.push(`${symbol}: signal_strong HL=${longevity.halfLife} conf+=5`);
          }
        } else {
          if (longevity.exitWarning && !noiseChk.isNoise) {
            scanLog.push(`${symbol}: signal_dead HL=${longevity.halfLife} — skip`);
            continue;
          }
          if (longevity.strength === "fading") {
            sig.confidence = Math.max(10, sig.confidence - 8);
            scanLog.push(`${symbol}: signal_fading HL=${longevity.halfLife} conf-=8`);
          } else if (longevity.strength === "strong") {
            sig.confidence = Math.min(95, sig.confidence + 5);
            scanLog.push(`${symbol}: signal_strong HL=${longevity.halfLife} conf+=5`);
          }
        }
        if (noiseChk.isNoise && noiseChk.confidence > 60) {
          scanLog.push(`${symbol}: noise_${noiseChk.reason} — holding direction`);
        }
        
        // Block trades in random walk regime (no edge)
        if (adaptStrat.strategy === "skip") {
          scanLog.push(`${symbol}: regime_skip — ${adaptStrat.description}`);
          continue;
        }

        // OFI confirmation — signal must align with order flow
        const ofiBull = ofi > 0.60 && sig.action === "BUY";
        const ofiBear = ofi < 0.40 && sig.action === "SELL";
        const ofiNeutral = ofi >= 0.40 && ofi <= 0.60;
        
        if (!ofiNeutral && !ofiBull && !ofiBear) {
          // OFI conflicts with signal — reduce confidence significantly
          sig.confidence = Math.max(10, sig.confidence - 15);
          scanLog.push(`${symbol}: OFI_conflict ofi=${ofi.toFixed(2)} signal=${sig.action}`);
        } else if (ofiBull || ofiBear) {
          // OFI confirms signal — boost confidence
          sig.confidence = Math.min(95, sig.confidence + 5);
          scanLog.push(`${symbol}: OFI_confirmed ofi=${ofi.toFixed(2)}`);
        }

        console.log(`📊 ${symbol}: H=${hurst.toFixed(2)} OFI=${ofi.toFixed(2)} regime=${adaptStrat.strategy} conf=${sig.confidence}%`);

        // Apply Poisson/Topo confidence boost for BOOM/CRASH
        const spikeMeta = (globalThis as any)[`${symbol}_spike_meta`];
        if (spikeMeta && isSpikeSym) {
          sig.confidence = Math.min(95, sig.confidence + spikeMeta.confidenceBoost);
          sig.poisson_prob     = spikeMeta.poissonProb;
          sig.topo_compress    = spikeMeta.compressionScore;
          sig.betti_proxy      = spikeMeta.bettiProxy;
          sig.high_conviction  = spikeMeta.highConviction;
          sig.ticks_since_spike = spikeMeta.ticksSinceSpike;
          if (spikeMeta.highConviction) {
            console.log(`⚡ ${symbol}: HIGH CONVICTION — Poisson overdue + Topo compressed`);
          }
        }

        // ── Bayesian Sequential Update ────────────────────────────────
        // IMPORTANT: Logic differs by strategy type
        // TREND signals: confirming candles = good (momentum continuation)
        // MEAN REVERSION: opposing candles = NORMAL (we are fading the move)
        //   For mean reversion, we look for a REVERSAL CANDLE after the trend
        //   i.e. last candle should be in signal direction (first reversal sign)
        const isForexTrend = symbol.startsWith("frx") &&
          !["frxXAUUSD","frxXAGUSD","frxUSDJPY"].includes(symbol);

        if (isForexTrend) {
          // Trend strategy: need consecutive confirming candles
          const lastCandles = c1m.slice(-4);
          const direction   = sig.action === "BUY" ? 1 : -1;
          let confirmCount = 0;
          for (let ci = lastCandles.length-1; ci >= 0; ci--) {
            const candleDir = parseFloat(lastCandles[ci].close) >
                              parseFloat(lastCandles[ci].open) ? 1 : -1;
            if (candleDir === direction) confirmCount++;
            else break;
          }
          if (confirmCount >= 3) {
            sig.confidence = Math.min(95, sig.confidence + 10);
            scanLog.push(`${symbol}: SEQ_BAYES_TREND ${confirmCount} confirming conf+=10`);
          } else if (confirmCount >= 2) {
            sig.confidence = Math.min(95, sig.confidence + 5);
            scanLog.push(`${symbol}: SEQ_BAYES_TREND ${confirmCount} confirming conf+=5`);
          } else if (confirmCount === 0) {
            sig.confidence = Math.max(10, sig.confidence - 8);
            scanLog.push(`${symbol}: SEQ_BAYES_TREND no momentum conf-=8`);
          }
        } else if (isMeanRev || ["frxXAUUSD","frxXAGUSD","frxUSDJPY"].includes(symbol)) {
          // Mean reversion strategy: look for FIRST reversal candle
          // The last candle should be moving toward our direction (reversal sign)
          const lastCandles = c1m.slice(-3);
          const direction   = sig.action === "BUY" ? 1 : -1;
          const lastCandleDir = parseFloat(lastCandles[lastCandles.length-1].close) >
                                parseFloat(lastCandles[lastCandles.length-1].open) ? 1 : -1;
          const prevCandleDir = parseFloat(lastCandles[lastCandles.length-2].close) >
                                parseFloat(lastCandles[lastCandles.length-2].open) ? 1 : -1;

          if (lastCandleDir === direction && prevCandleDir !== direction) {
            // Perfect: just reversed — first green candle after red streak (BUY) or vice versa
            sig.confidence = Math.min(95, sig.confidence + 12);
            scanLog.push(`${symbol}: SEQ_BAYES_REVERT reversal_candle confirmed conf+=12`);
          } else if (lastCandleDir === direction) {
            // Good: last candle in signal direction
            sig.confidence = Math.min(95, sig.confidence + 5);
            scanLog.push(`${symbol}: SEQ_BAYES_REVERT signal_dir_candle conf+=5`);
          }
          // No penalty for opposing candles in mean reversion — that's expected
        }

        // ── Apply HMM meta adjustments to signal confidence ─────────
        if (hmmMeta.entropy > 0.85) {
          sig.confidence = Math.max(10, sig.confidence - 15);
          scanLog.push(`${symbol}: HMM_entropy_penalty entropy=${hmmMeta.entropy.toFixed(2)} conf-=15`);
        } else if (hmmMeta.entropy < 0.40) {
          sig.confidence = Math.min(95, sig.confidence + 8);
          scanLog.push(`${symbol}: HMM_entropy_bonus entropy=${hmmMeta.entropy.toFixed(2)} conf+=8`);
        }
        if (hmmMeta.transRisk > 0.40 && !isSpikeSym) {
          sig.confidence = Math.max(10, sig.confidence - 12);
          scanLog.push(`${symbol}: HMM_transRisk_penalty=${hmmMeta.transRisk.toFixed(2)} conf-=12`);
        } else if (hmmMeta.transRisk < 0.15) {
          sig.confidence = Math.min(95, sig.confidence + 6);
          scanLog.push(`${symbol}: HMM_stable_bonus transRisk=${hmmMeta.transRisk.toFixed(2)} conf+=6`);
        }
        if (hmmMeta.mature && !isSpikeSym) {
          sig.confidence = Math.max(10, sig.confidence - 10);
          scanLog.push(`${symbol}: HMM_mature_penalty expDur=${hmmMeta.expectedDur} conf-=10`);
        }
        if (hmmMeta.confidence > 0.80) {
          sig.confidence = Math.min(95, sig.confidence + 5);
          scanLog.push(`${symbol}: HMM_conf_bonus=${(hmmMeta.confidence*100).toFixed(0)}% conf+=5`);
        } else if (hmmMeta.confidence < 0.45) {
          sig.confidence = Math.max(10, sig.confidence - 8);
          scanLog.push(`${symbol}: HMM_conf_penalty=${(hmmMeta.confidence*100).toFixed(0)}% conf-=8`);
        }

        // ── Per-symbol RSI threshold check for synthetics ──────────
        const isMeanRevert = symbol.startsWith("R_") || symbol.startsWith("JD") || symbol.startsWith("1HZ");
        if (isMeanRevert) {
          const rsiThresh = SYNTH_RSI_THRESHOLDS[symbol];
          if (rsiThresh) {
            const rsiNow = features[2] * 100;

            // ── Regime-specific RSI adjustment ─────────────────
            // Each regime changes how we interpret RSI extremes:
            // Trending:    RSI stays extreme longer → widen threshold
            // Ranging:     RSI extremes very reliable → tighten
            // HighVol:     RSI unreliable → widen + penalize conf
            const regimeP    = REGIME_SIGNAL_PARAMS[regime.name] || REGIME_SIGNAL_PARAMS["Ranging"];
            const regimeMult = regimeP.rsiMultiplier;

            // Adjusted thresholds
            const adjBuy  = Math.round(rsiThresh.buy  * regimeMult);
            const adjSell = Math.round(100 - (100 - rsiThresh.sell) * regimeMult);

            const rsiOK = (sig.action === "BUY"  && rsiNow <= adjBuy) ||
                          (sig.action === "SELL" && rsiNow >= adjSell);

            if (!rsiOK) {
              sig.confidence = Math.max(10, sig.confidence - 25);
              scanLog.push(`${symbol}: rsi_thresh_miss RSI=${rsiNow.toFixed(1)} need<=${adjBuy}/>${adjSell} (${regime.name}×${regimeMult}) conf-=25`);
            } else {
              sig.confidence = Math.min(95, sig.confidence + 8);
              scanLog.push(`${symbol}: rsi_thresh_ok RSI=${rsiNow.toFixed(1)} adj=${adjBuy}/${adjSell} regime=${regime.name} conf+=8`);
            }

            // Regime minimum confidence gate
            if (sig.confidence < regimeP.minConf) {
              scanLog.push(`${symbol}: regime_conf_gate ${regime.name} min=${regimeP.minConf} current=${sig.confidence}`);
            }

            // Store regime stake multiplier for position sizing
            sig.regimeStakeMult = regimeP.stakeMultiplier;

            if (BELOW_BREAKEVEN.includes(symbol)) {
              sig.confidence = Math.max(10, sig.confidence - 8);
            }
          }
        }

        // ── Signal Persistence Check ─────────────────────────────
        // Require last 2 candles to confirm direction before trading
        // Prevents flip-flopping on single-candle reversals
        const recentCloses = c1m.slice(-4).map((c: any) => parseFloat(c.close));
        const recentBull = recentCloses[2] > recentCloses[1] && recentCloses[3] > recentCloses[2];
        const recentBear = recentCloses[2] < recentCloses[1] && recentCloses[3] < recentCloses[2];
        const signalConfirmed = (sig.action === "BUY" && recentBull) || (sig.action === "SELL" && recentBear);
        const signalNeutral   = !recentBull && !recentBear; // choppy — allow with reduced confidence

        if (!signalConfirmed && !signalNeutral) {
          // Last 2 candles contradict signal — reduce confidence significantly
          sig.confidence = Math.max(10, sig.confidence - 20);
          scanLog.push(`${symbol}: persistence_conflict — candles contradict ${sig.action}, conf-=20`);
        } else if (signalConfirmed) {
          // Candles confirm signal — boost confidence
          sig.confidence = Math.min(95, sig.confidence + 5);
          scanLog.push(`${symbol}: persistence_confirmed — 2 candles agree ${sig.action}`);
        }

        // Jump indices: require strong main model agreement (not just meta)
        if (symbol.startsWith("JD")) {
          const mainProb = Array.isArray(features) && features.length > 0 ? 0 : 0;
          // Block if main model < 0.45 (weak directional conviction)
          if (sig.reason.includes("ML:0.") && parseFloat(sig.reason.split("ML:")[1]) < 0.45) {
            scanLog.push(`${symbol}: JD_weak_main_model — skipping`);
            continue;
          }
        }

        const logLine = `${symbol}: ML→${sig.action} conf:${finalConf} HMM:${regime.name} (${sig.reason})`;
        scanLog.push(logLine);
        console.log(logLine);

      } else {
        // ── Fallback: 4-Strategy Adaptive Engine (non-ML symbols) ──
        const fc   = c1m.map((x: any) => parseFloat(x.close));
        const fc5  = c5m.map((x: any) => parseFloat(x.close));
        const fp   = fc[fc.length - 1];
        const fatr = (() => {
          const sl = c1m.slice(-14);
          const trs = sl.map((can: any, i: number) => {
            const pc = i > 0 ? parseFloat(sl[i-1].close) : parseFloat(can.close);
            return Math.max(parseFloat(can.high)-parseFloat(can.low),
              Math.abs(parseFloat(can.high)-pc), Math.abs(parseFloat(can.low)-pc));
          });
          return trs.reduce((a: number, b: number) => a+b, 0) / trs.length;
        })();

        // ── Detect market type (ranging vs trending) ──
        const fn = Math.min(14, fc.length - 1);
        let dmP = 0, dmM = 0, trS = 0;
        for (let i = fc.length - fn; i < fc.length; i++) {
          const d = fc[i] - fc[i-1];
          if (d > 0) dmP += d; else dmM -= d;
          trS += Math.abs(d);
        }
        const adxP   = trS > 0 ? Math.abs(dmP - dmM) / trS : 0;
        const fema21 = calcEMA(fc, 21), fema50 = calcEMA(fc.slice(-60), 50);
        const emaSpread = Math.abs(fema21 - fema50) / (fema50 + 1e-10);
        const isRanging  = adxP < 0.25 && emaSpread < 0.0015;
        const isTrending = adxP > 0.40 || emaSpread > 0.003;

        const frsi  = calcRSI(fc);
        const fema8 = calcEMA(fc, 8);
        const fprev = fc[fc.length - 2];

        // ── Strategy A: Mean Reversion (ranging) ──
        const fmean = fc.slice(-20).reduce((a: number, b: number) => a+b, 0) / 20;
        const fstd  = Math.sqrt(fc.slice(-20).reduce((a: number, b: number) =>
          a + Math.pow(b-fmean, 2), 0) / 20) + 1e-10;
        const fz    = (fp - fmean) / fstd;

        // ── Strategy B: Pullback (trending) ──
        let trend5m = 0;
        if (fc5.length >= 30) {
          const e20 = calcEMA(fc5, 20), e50b = calcEMA(fc5, 50), r5 = calcRSI(fc5);
          trend5m = e20 > e50b && r5 > 52 ? 1 : e20 < e50b && r5 < 48 ? -1 : 0;
        }
        const nearEMA21 = Math.abs(fp - fema21) < fatr * 0.5;

        // ── Strategy C: Breakout ──
        const recent10h = Math.max(...c1m.slice(-11, -1).map((x: any) => parseFloat(x.high)));
        const recent10l = Math.min(...c1m.slice(-11, -1).map((x: any) => parseFloat(x.low)));
        const range10   = recent10h - recent10l;
        const curRange  = parseFloat(c1m[c1m.length-1].high) - parseFloat(c1m[c1m.length-1].low);
        const isBreakout = range10 < fatr * 2.5 && curRange > fatr * 1.2;

        // Pick strategy based on market type
        if (isRanging && fz < -1.5 && frsi < 40) {
          sig = { action: "BUY",  confidence: Math.min(82, 60 + Math.round(Math.abs(fz)*8)),
            reason: `fb_mean_rev_buy z=${fz.toFixed(2)}` };
        } else if (isRanging && fz > 1.5 && frsi > 60) {
          sig = { action: "SELL", confidence: Math.min(82, 60 + Math.round(Math.abs(fz)*8)),
            reason: `fb_mean_rev_sell z=${fz.toFixed(2)}` };
        } else if (isTrending && trend5m === 1 && fema8 > fema21 && nearEMA21 && fp > fprev && frsi >= 40 && frsi <= 60) {
          sig = { action: "BUY",  confidence: 72, reason: "fb_pullback_bull" };
        } else if (isTrending && trend5m === -1 && fema8 < fema21 && nearEMA21 && fp < fprev && frsi >= 40 && frsi <= 60) {
          sig = { action: "SELL", confidence: 72, reason: "fb_pullback_bear" };
        } else if (isBreakout && fp > recent10h && frsi > 50 && frsi < 75) {
          sig = { action: "BUY",  confidence: 70, reason: "fb_breakout_bull" };
        } else if (isBreakout && fp < recent10l && frsi < 50 && frsi > 25) {
          sig = { action: "SELL", confidence: 70, reason: "fb_breakout_bear" };
        } else {
          scanLog.push(`${symbol}: no-fallback-setup (ranging:${isRanging} trend:${isTrending} z:${fz.toFixed(2)})`);
          continue;
        }

        if (frsi > 80 || frsi < 20) { scanLog.push(`${symbol}: fb_rsi_extreme`); continue; }

        // ── ICT Strategy for forex — replaces weak EMA fallback ──
        const forexSymbols = ["frxEURUSD","frxGBPUSD","frxUSDJPY","frxGBPJPY",
          "frxAUDUSD","frxXAUUSD","frxXAGUSD","frxEURGBP","frxEURJPY"];
        const cryptoSymbols = ["cryBTCUSD","cryETHUSD"];

        if (forexSymbols.includes(symbol)) {
          // ── News check before forex signal ──────────────────
          const newsChk  = await getNewsImpact(symbol);
          const newsTrade = await getNewsTradingSignal(symbol);

          // Post-news trade: Send to MT5 ONLY (not Deriv CALL/PUT)
          // EA picks it up normally — no EA changes needed
          if (newsTrade && newsTrade.hasSignal) {
            scanLog.push(`${symbol}: ${newsTrade.reason} — sending to MT5`);
            const mt5Symbol = symbol.replace("frx","");
            if (boomBuyBanned(mt5Symbol, newsTrade.action, cfg)) {
              scanLog.push(`${mt5Symbol}: boom_buy_banned — news BUY not sent to MT5`);
              continue;
            }
            try {
              await supabase.from("mt5_signals").insert({
                symbol:     mt5Symbol,
                action:     newsTrade.action,
                confidence: newsTrade.confidence,
                status:     "pending",
                created_at: new Date().toISOString(),
              });
              console.log(`📰 News signal → MT5: ${mt5Symbol} ${newsTrade.action} ${newsTrade.confidence}%`);
            } catch(e) {
              console.error("Failed to write news signal to mt5_signals:", e);
            }
          }

          // Hard block: high impact event within 15 min
          if (newsChk.blocked) {
            scanLog.push(`${symbol}: ${newsChk.reason}`);
            continue;
          }

          // Soft caution: reduce confidence within 30 min
          if (newsChk.reduced) {
            scanLog.push(`${symbol}: ${newsChk.reason} conf-=20`);
          }

          // Use ICT Smart Money engine for forex
          const ictSig = ictForexSignal(c1m, c5m, symbol);
          if (!ictSig) {
            scanLog.push(`${symbol}: ICT_no_setup (no confluence)`);
            continue;
          }
          sig = ictSig;
          sig.optimalHoldMins = SYMBOL_STRATEGY_MAP[symbol]?.holdMins;

          // Apply news caution penalty
          if (newsChk.reduced) {
            sig = { ...sig, confidence: Math.max(10, sig.confidence - 20) };
          }

          // Enhance ICT signal with OFI + Hurst
          const ictCloses  = c1m.map((x: any) => parseFloat(x.close));
          const ictOFI     = calcOFI(c1m, 20);
          const ictHurst   = calcHurstFast(ictCloses, 40);
          const ictAdapt   = getAdaptiveStrategy(ictHurst, regime.name, ictOFI);

          sig.confidence = Math.max(10, Math.min(95, sig.confidence + ictAdapt.confidence_boost));

          // OFI must not strongly conflict with ICT signal
          const ictOfiBull = ictOFI > 0.60 && sig.action === "BUY";
          const ictOfiBear = ictOFI < 0.40 && sig.action === "SELL";
          const ictOfiNeutral = ictOFI >= 0.40 && ictOFI <= 0.60;

          if (!ictOfiNeutral && !ictOfiBull && !ictOfiBear) {
            sig.confidence = Math.max(10, sig.confidence - 12);
          } else if (ictOfiBull || ictOfiBear) {
            sig.confidence = Math.min(95, sig.confidence + 6);
          }

          if (ictAdapt.strategy === "skip") {
            scanLog.push(`${symbol}: ICT_regime_skip — ${ictAdapt.description}`);
            continue;
          }

          scanLog.push(`${symbol}: ICT→${sig.action} conf:${sig.confidence}% H=${ictHurst.toFixed(2)} OFI=${ictOFI.toFixed(2)} ${sig.reason}`);
        } else if (cryptoSymbols.includes(symbol) || ["R_50","R_25","R_100"].includes(symbol)) {
          scanLog.push(`${symbol}: ML_required (use ML models only)`);
          continue;
        } else if (symbol.startsWith("JD") || symbol === "R_10") {
          // Jump indices and R_10 — ML path already handled above, skip ICT
          scanLog.push(`${symbol}: ML_only_no_ICT`);
          continue;
        }

        // ── BOOM/CRASH fallback also needs Poisson/Topo gate ──
        if (isSpikeSym) {
          const spikeMeta2 = (globalThis as any)[`${symbol}_spike_meta`];
          if (!spikeMeta2) {
            // Gate not run yet (ML path skipped) — run it now
            try {
              const isBoom2   = symbol.startsWith("BOOM");
              const longTicks2 = await fetchTicks(symbol, SPIKE_LOOKBACK);
              const rawTicks2  = longTicks2.slice(-400);
              if (longTicks2.length) (globalThis as any)[`${symbol}_last_price`] = Number(longTicks2[longTicks2.length - 1]);
              if (rawTicks2.length >= 50) {
                const tss2     = detectLastSpike(longTicks2, isBoom2);
                const pois2    = poissonSpikeProbability(symbol, tss2, 50);
                const topo2    = topologicalPreSpikeScore(rawTicks2, 30);
                // The 8% floor only logs (see the main gate). "Not overdue and no squeeze"
                // is the overdue belief again, so it follows boom_entry_gate_mode.
                const _enf2    = String((cfg as any)?.boom_entry_gate_mode || "log") === "enforce";
                const lowConv2 = !pois2.overdue && !topo2.preSpikePattern;
                if (pois2.probability < 0.08) {
                  scanLog.push(`${symbol}: fallback_poisson_low_LOGONLY prob=${(pois2.probability*100).toFixed(1)}%`);
                }
                if (lowConv2) {
                  scanLog.push(`${symbol}: fallback_not_due${_enf2 ? "" : "_LOGONLY"} prob=${(pois2.probability*100).toFixed(1)}%`);
                  if (_enf2) continue;
                }
                console.log(`📊 ${symbol} fallback Poisson: ${pois2.verdict}`);
              }
            } catch(e2) { /* fail open */ }
          }
        }

        // ── Boom/Crash direction: NO forced flip (see note above). ──────

        // Fallback also respects HMM
        if (regime.allowedAction !== "NONE" && regime.allowedAction !== "ANY" &&
            sig.action !== regime.allowedAction) {
          scanLog.push(`${symbol}: fallback HMM_direction_blocked`); continue;
        }
        scanLog.push(`${symbol}: Fallback4S→${sig.action} ${sig.confidence}% (${sig.reason}) HMM:${regime.name}`);
      }

      // Safety net: any path that didn't explicitly set optimalHoldMins
      // (e.g. Fallback4S for symbols outside the ICT forex list) still gets
      // its real per-symbol edge duration instead of silently defaulting to 5.
      if (sig && sig.optimalHoldMins === undefined) {
        sig.optimalHoldMins = SYMBOL_STRATEGY_MAP[symbol]?.holdMins;
      }

      // ── Regime + MTF confluence filter — applies uniformly regardless of
      // which branch (ML / ICT / Fallback4S) produced `sig`, unlike the
      // old EURUSD-only check that only ran inside the ML branch.
      // Step 1: regime filter (ER < 0.35 AND ADX < 0.25 — ranging market)
      // Step 2: MTF confluence (bullish_votes >= 3 OR bearish_votes >= 3)
      // Step 3: signal direction must match MTF direction
      // All three must pass for forex/gold symbols; synthetics/crypto skip
      // straight through untouched.
      let auditRow: any = null;
      if (sig && sig.action !== "HOLD" && sig.confidence >= minConf) {
        let passesFilters = true;
        let blockReason: string | null = null;
        let erVal: number | null = null, adxVal: number | null = null;
        let mtf: { direction: string; bullVotes: number; bearVotes: number; votes: Record<string,string>; agree4: boolean } | null = null;

        if (REGIME_FILTER_SYMBOLS.includes(symbol)) {
          // Step 1 — regime filter
          const c5mCloses = c5m.map((x: any) => parseFloat(x.close));
          erVal = kaufmanER(c5mCloses, 20);
          adxVal = adxProxy(c5mCloses, 14);
          if (erVal >= 0.35 || adxVal >= 0.25) {
            passesFilters = false;
            blockReason = `regime_filter_blocked — ER=${erVal.toFixed(2)} ADX=${(adxVal * 100).toFixed(1)} trending market`;
          }

          // Steps 2/3 — MTF confluence + direction match (only if regime passed)
          if (passesFilters) {
            mtf = await getMTFConfluence(symbol, mtfCache);
            const votesStr = `M15=${mtf.votes.M15} M30=${mtf.votes.M30} H1=${mtf.votes.H1} H4=${mtf.votes.H4}`;
            if (mtf.direction === "CONFLICTED") {
              passesFilters = false;
              blockReason = `mtf_conflict_blocked — bull=${mtf.bullVotes} bear=${mtf.bearVotes} ${votesStr}`;
            } else if (mtf.direction === "BULLISH" && sig.action === "SELL") {
              passesFilters = false;
              blockReason = `mtf_bias_blocked — MTF=BULLISH signal=SELL ${votesStr}`;
            } else if (mtf.direction === "BEARISH" && sig.action === "BUY") {
              passesFilters = false;
              blockReason = `mtf_bias_blocked — MTF=BEARISH signal=BUY ${votesStr}`;
            } else if (mtf.agree4) {
              // All 4 timeframes agree, no neutrals — confidence boost
              sig.confidence = Math.min(95, sig.confidence + 5);
            }
          }

          if (blockReason) {
            scanLog.push(`${symbol}: ${blockReason}`);
            console.log(`🚫 ${symbol}: ${blockReason}`);
          }
        }

        if (passesFilters) {
          signals.push({ symbol, ...sig, is_ml: !!ML_MODELS[symbol] });
        }

        // ── Signal audit — every evaluation that reached this point, fired
        // or blocked, for later permutation-test / Deflated Sharpe / walk-
        // forward validation. Fail-open: never let an audit failure block
        // a real signal (this insert happens after the push above).
        auditRow = {
          symbol,
          action: passesFilters ? sig.action : "blocked",
          confidence: Math.round(sig.confidence),
          fired: passesFilters,
          block_reason: passesFilters ? null : blockReason,
          er_value: erVal, adx_value: adxVal,
          m15_vote: mtf?.votes?.M15 ?? null, m30_vote: mtf?.votes?.M30 ?? null,
          h1_vote: mtf?.votes?.H1 ?? null, h4_vote: mtf?.votes?.H4 ?? null,
          confluence_score: mtf ? (mtf.direction === "BEARISH" ? mtf.bearVotes : mtf.bullVotes) : null,
          mtf_direction: mtf?.direction ?? null,
        };
      } else if (sig) {
        // Below min-confidence or HOLD — recorded as a non-fired evaluation.
        // (Earlier `continue` exits elsewhere in the ML/ICT/Fallback4S
        // branches — HMM blocks, Poisson gates, "no setup", etc. — are NOT
        // instrumented here; that would touch dozens of unrelated sites for
        // decisions that never produced a candidate signal in the first
        // place, a materially larger change than validating the regime/MTF
        // filters this table exists for.)
        auditRow = {
          symbol,
          action: sig.action === "HOLD" ? "HOLD" : "blocked",
          confidence: Math.round(sig.confidence),
          fired: false,
          block_reason: sig.action === "HOLD" ? "hold" : "below_min_confidence",
          er_value: null, adx_value: null,
          m15_vote: null, m30_vote: null, h1_vote: null, h4_vote: null,
          confluence_score: null, mtf_direction: null,
        };
      }

      if (auditRow) {
        try {
          await supabase.from("signal_audit").insert(auditRow);
        } catch (auditErr) {
          console.log(`⚠️  signal_audit insert failed (${symbol}): ${auditErr}`);
        }
      }

    } catch (err) {
      console.error(`${symbol} error:`, err);
      scanLog.push(`${symbol}: error - ${err}`);
    }
  }

  // ── PSI Drift Detection — collect all features from this scan ──
  const allScannedFeatures: number[][] = signals.map(s => s.features || []).filter(f => f.length > 0);
  let driftResult = { drifted: false, worstFeature: -1, worstPsi: 0 };
  if (allScannedFeatures.length >= 3) {
    driftResult = await checkFeatureDrift(supabase, allScannedFeatures);
  }

  if (signals.length === 0) {
    return new Response(JSON.stringify({
      status: "no_signal",
      scanned: allSymbolsList.length,
      ml_models_used: Object.keys(ML_MODELS),
      scan_log: scanLog,
    }), { headers: CORS });
  }

  // ── Apply inter-symbol correlation scoring ──
  // Boosts signals confirmed by correlated symbols, penalises conflicting ones
  const correlatedSignals = applyCorrelationScoring(signals);

  // Pick best signal — confidence is primary; is_ml only breaks exact ties
  correlatedSignals.sort((a, b) => {
    if (b.confidence !== a.confidence) return b.confidence - a.confidence;
    return (b.is_ml ? 1 : 0) - (a.is_ml ? 1 : 0);
  });
  const best = correlatedSignals[0];

  // ── Boom/Crash: SELL drift is allowed again (it was profitable). ──
  // The spike risk is controlled by a TIGHT capped SL on these symbols
  // (see firstPassageTime Boom/Crash branch) rather than by blocking SELL.
  // We only log the direction; we do NOT flip it.
  if (best.symbol.startsWith("BOOM") || best.symbol.startsWith("CRASH")) {
    console.log(`📊 ${best.symbol} ${best.action} — spike-capped SL active`);
  }

  console.log(`🎯 Best: ${best.symbol} ${best.action} ${best.confidence}% HMM:${best.regime || "n/a"} (ML:${best.is_ml})`);

  // FPT computed here (early) so MT5 signal can carry hold-aligned SL/TP.
  // Pure function — only needs best + features, all available now.
  const bestFeats = best.features || new Array(41).fill(0);
  const fpt = firstPassageTime(
    [], best.action, best.symbol,
    bestFeats[27] || 0.003,  // garch_vol
    bestFeats[29] || 0,      // ou_zscore
    best.confidence,
    best.optimalHoldMins || 5   // hold-aligned TP reachability
  );

  // ════════════════════════════════════════════════════════════════
  // MT5-PRIMARY: write MT5 signal + Telegram FIRST, before Deriv logic
  // MT5 is the primary execution target. The signal must reach MT5 and
  // Telegram regardless of Deriv balance, Kelly sizing, or trade success.
  // ════════════════════════════════════════════════════════════════
  {
    // Deriv → MT5 symbol mapping (full 29-pair coverage)
    const DERIV_TO_MT5_PRIMARY: Record<string,string> = {
      "frxEURUSD":"EURUSD","frxGBPUSD":"GBPUSD","frxUSDJPY":"USDJPY","frxAUDUSD":"AUDUSD",
      "frxUSDCAD":"USDCAD","frxUSDCHF":"USDCHF","frxEURGBP":"EURGBP","frxEURJPY":"EURJPY",
      "frxGBPJPY":"GBPJPY","frxNZDUSD":"NZDUSD","frxAUDJPY":"AUDJPY",
      "frxXAUUSD":"XAUUSD","frxXAGUSD":"XAGUSD","cryBTCUSD":"BTCUSD","cryETHUSD":"ETHUSD",
      "BOOM1000":"Boom 1000 Index","BOOM500":"Boom 500 Index",
      "CRASH1000":"Crash 1000 Index","CRASH500":"Crash 500 Index",
      "R_10":"Volatility 10 Index","R_25":"Volatility 25 Index","R_50":"Volatility 50 Index",
      "R_75":"Volatility 75 Index","R_100":"Volatility 100 Index",
      "JD10":"Jump 10 Index","JD25":"Jump 25 Index","JD50":"Jump 50 Index",
      "JD75":"Jump 75 Index","JD100":"Jump 100 Index",
    };
    // Market-hours guard — forex only. Crypto (cry*) trades 24/7 and
    // Deriv synthetics (BOOM/CRASH/JD/R_*) trade 24/7, so neither is gated
    // here; only "frx"-prefixed symbols close on the forex weekend.
    const utcDay  = new Date().getUTCDay();
    const utcHour = new Date().getUTCHours();
    const isWeekend    = utcDay === 0 || utcDay === 6;
    const isFridayClose = utcDay === 5 && utcHour >= 21;
    const _fxClosed = isWeekend || isFridayClose;

    // Dedup / rate-limit guard: daily_run's validated book writes its own
    // legs to mt5_signals independently of this intraday loop. Since both
    // engines can now target the same table in the same cycle, skip any
    // symbol that already has a pending row created within its own
    // holdMins window — this both prevents conflicting signals (e.g.
    // intraday SELL vs daily_run BUY) on the same instrument AND stops
    // stale pending rows piling up when the EA is offline: once a pending
    // row ages past its hold window, the symbol is free to signal again.
    let _pendingBySymbol: Record<string, string> = {};
    let _pendingTotal = 0;
    try {
      // Capital gate — count exactly what the EA can still act on, which is what
      // the feed serves: status='pending' AND not yet expired. The old 120-minute
      // age window was wrong in both directions: a 5-minute signal held a slot for
      // two hours after it had already expired (this is what jammed the gate at
      // 6/6), and a signal with a longer hold stopped being counted while it was
      // still live. expires_at is the row's own answer to "is this still actionable",
      // so use it and let the gate agree with the feed.
      const _nowIsoGate = new Date().toISOString();
      const { data: _pendingRows } = await supabase.from("mt5_signals")
        .select("symbol, created_at").eq("status", "pending").gt("expires_at", _nowIsoGate);
      _pendingTotal = (_pendingRows || []).length;
      // Retire what the feed will never serve again, so the table says what is true.
      try {
        await supabase.from("mt5_signals").update({ status: "expired" })
          .eq("status", "pending").lte("expires_at", _nowIsoGate);
      } catch (ex) { console.log(`⚠️  expired-signal sweep failed: ${ex}`); }
    } catch (ex) { console.log(`⚠️  MT5 pending-count lookup failed: ${ex}`); }
    try {
      // Dedup — deliberately status-AGNOSTIC. The MT5 EA (outside this repo)
      // can flip a row's status away from "pending" well before its
      // optimal_hold_mins has actually elapsed by wall-clock time; a
      // status='pending' filter here would then blind this guard to a
      // signal that's still within its cooldown, letting the same symbol
      // re-fire every cycle instead of once per hold window.
      const _dedupCutoff = new Date(Date.now() - 24 * 60 * 60 * 1000).toISOString();
      const { data: _recentRows } = await supabase.from("mt5_signals")
        .select("symbol, created_at").gte("created_at", _dedupCutoff);
      for (const r of (_recentRows || [])) {
        // keep the most recent created_at per symbol
        if (!_pendingBySymbol[r.symbol] || r.created_at > _pendingBySymbol[r.symbol]) {
          _pendingBySymbol[r.symbol] = r.created_at;
        }
      }
    } catch (ex) { console.log(`⚠️  MT5 dedup lookup failed: ${ex}`); }
    // Capital gate — same live balance already synced at the top of this
    // handler (real Deriv balance, refreshed every cycle, not stale cache).
    const _maxConcurrent = maxConcurrentSignals(balance);

    // Telegram destinations resolved once, used per-candidate below so an
    // alert only ever fires for a signal that actually clears the dedup
    // guard and gets written — never for a symbol that was duplicate_blocked.
    const tgToken = cfg.telegram_token; const tgChatId = cfg.telegram_chat_id;
    const tgChannelId = cfg.telegram_channel_id;
    const tgDestinations = tgChatId ? [tgChatId, ...(tgChannelId ? [tgChannelId] : [])] : [];
    const sendTg = async (text: string) => {
      for (const dest of tgDestinations) {
        try {
          await fetch(`https://api.telegram.org/bot${tgToken}/sendMessage`, {
            method:"POST", headers:{"Content-Type":"application/json"},
            body: JSON.stringify({chat_id: dest, text})
          });
        } catch (ex) { console.log(`⚠️  Telegram send failed (${dest}): ${ex}`); }
      }
    };

    // TP/SL detail block shared by both the "queued" and "monitor only"
    // alerts — current price isn't already on a candidate (features are
    // normalized indicators, not raw price), so fetch one small candle set
    // just for the alert. Fails open: empty string if fetch/math comes up empty.
    const _buildTpSlBlock = async (symbol: string, action: string, slPct: number, tpPct: number): Promise<string> => {
      try {
        const _priceCandles = await fetchCandles(symbol, 60, 2);
        const _entryPrice = _priceCandles.length
          ? parseFloat(_priceCandles[_priceCandles.length - 1].close)
          : 0;
        if (_entryPrice > 0 && slPct > 0 && tpPct > 0) {
          const _slPrice = action === "BUY" ? _entryPrice - slPct * _entryPrice : _entryPrice + slPct * _entryPrice;
          const _tpPrice = action === "BUY" ? _entryPrice + tpPct * _entryPrice : _entryPrice - tpPct * _entryPrice;
          const _rrRatio = (tpPct / slPct).toFixed(1);
          return `\nEntry: ${_entryPrice.toFixed(5)}` +
            `\nSL: ${_slPrice.toFixed(5)} | -${(slPct * 100).toFixed(2)}%` +
            `\nTP: ${_tpPrice.toFixed(5)} | +${(tpPct * 100).toFixed(2)}%` +
            `\nRR: 1:${_rrRatio}`;
        }
      } catch (ex) { console.log(`⚠️  Telegram TP/SL detail fetch failed (${symbol}): ${ex}`); }
      return "";
    };

    // Intraday engine: write EVERY qualifying signal (already passed
    // minConf when pushed into `signals[]`), not just the single `best`.
    // One insert per qualifying symbol per cycle.
    for (const _cand of correlatedSignals) {
      const _mt5Sym = DERIV_TO_MT5_PRIMARY[_cand.symbol];
      if (!_mt5Sym) continue;
      // Forex-only weekend/Friday-close gate — crypto and synthetics are
      // intentionally excluded (24/7 markets).
      if (_cand.symbol.startsWith("frx") && _fxClosed) {
        console.log(`🕒 MT5 signal skipped — ${_cand.symbol} forex market closed (weekend/Friday-close)`);
        continue;
      }
      // Real per-symbol edge duration — SYMBOL_STRATEGY_MAP first (source of
      // truth), optimalHoldMins as a pre-resolved fallback, 5 as last resort.
      const _holdMins = SYMBOL_STRATEGY_MAP[_cand.symbol]?.holdMins || _cand.optimalHoldMins || 5;
      const _lastCreated = _pendingBySymbol[_mt5Sym];
      if (_lastCreated) {
        const _ageMins = (Date.now() - new Date(_lastCreated).getTime()) / 60000;
        if (_ageMins < _holdMins) {
          console.log(`⏭️  MT5 signal skipped — ${_mt5Sym} pending signal is ${_ageMins.toFixed(1)}min old (< ${_holdMins}min hold window) — duplicate_blocked, no Telegram`);
          continue;
        }
      }
      const _candFpt = _cand === best ? fpt : firstPassageTime(
        [], _cand.action, _cand.symbol,
        (_cand.features && _cand.features[27]) || 0.003,  // garch_vol
        (_cand.features && _cand.features[29]) || 0,      // ou_zscore
        _cand.confidence,
        _holdMins   // hold-aligned TP reachability
      );

      // ── Capital gate — blocks the mt5_signals WRITE only. Telegram still
      // fires (Monitor Only format) so channel members see every signal and
      // can trade manually even when the EA can't be funded for it.
      if (_pendingTotal >= _maxConcurrent) {
        console.log(`💰 capital_gate_blocked — ${_pendingTotal} signals already pending, max=${_maxConcurrent} for balance=$${balance.toFixed(2)}`);
        scanLog.push(`${_cand.symbol}: capital_gate_blocked — ${_pendingTotal} signals already pending, max=${_maxConcurrent} for balance=$${balance.toFixed(2)}`);
        if (tgToken && tgDestinations.length) {
          const tpSlBlock = await _buildTpSlBlock(_cand.symbol, _cand.action, _candFpt.slPct, _candFpt.tpPct);
          await sendTg(`📊 TIMI SIGNAL (Monitor Only)\nSymbol: ${_cand.symbol}\nAction: ${_cand.action}\nConfidence: ${_cand.confidence}%${tpSlBlock}\nHold: ${_holdMins}min\n⚠️ Capital gate active — signal not sent to EA\n   (${_pendingTotal} pending / max ${_maxConcurrent})`);
          console.log(`📱 Telegram (Monitor Only) sent to ${tgDestinations.length} destination(s): ${_mt5Sym} ${_cand.action}`);
        }
        continue;
      }

      const _nowIso = new Date().toISOString();
      const _expiresAt = new Date(Date.now() + _holdMins * 60 * 1000).toISOString();
      try {
        // Authorise before writing. Forecasting and authorisation are separate
        // questions: the engine above decided WHAT, this decides WHETHER and HOW BIG,
        // and it answers against cost rather than against zero.
        const _authz = await authoriseSignal(supabase, _cand.symbol, _mt5Sym,
                                             _cand.action, _candFpt.slPct);
        // OBSERVE-ONLY until there are fills to learn from. With an empty history the
        // posterior sits on the prior and abstains - which would stop the system
        // trading because nothing has been measured, not because something has. Turn
        // bot_config.authorise_enforce on once mt5_fills holds ~30 trades per side.
        const _authEnforce = cfg.authorise_enforce === true;
        if (boomBuyBanned(_mt5Sym, _cand.action, cfg)) {
          scanLog.push(`${_cand.symbol}: boom_buy_banned — BUY is banned on Boom, signal not sent to the EA`);
          console.log(`\u26d4 ${_mt5Sym} BUY banned on Boom (bot_config.boom_ban_buy) - not sent to EA`);
          continue;
        }
        if (_authz) {
          console.log(`⚖️  ${_mt5Sym} ${_cand.action}: ${_authz.auth.reason} ` +
                      `[${_authz.src}] (cost ${_authz.costR.toFixed(3)}R, posterior ` +
                      `${_authz.auth.post.mean >= 0 ? "+" : ""}${_authz.auth.post.mean.toFixed(3)}` +
                      `±${_authz.auth.post.sd.toFixed(3)}R)` +
                      (_authEnforce ? "" : " [observe only]"));
          scanLog.push(`${_cand.symbol}: ${_authz.auth.reason}` +
                       (_authEnforce ? "" : " [observe only]"));
        }
        if (_authEnforce && _authz && _authz.auth.size <= 0) {
          await supabase.from("mt5_signals").insert({
            symbol: _mt5Sym, action: _cand.action, confidence: _cand.confidence,
            status: "unauthorized",
            sl_pct: _candFpt.slPct, tp_pct: _candFpt.tpPct, optimal_hold_mins: _holdMins,
            expires_at: _expiresAt, risk_mult: 0, p_edge: _authz.auth.p,
          });
          console.log(`🚫 ${_mt5Sym} ${_cand.action} not authorised — not sent to EA`);
          continue;
        }
        // ── B5: the plan's real expected result, and the SELL target floor ──────
        // Everything here is in AVERAGE SPIKES, which is what boom_plan_table is keyed
        // on, and the stop and target arrive as percentages of price, so they are
        // converted once using the measured mean spike.
        let _tpPctOut = _candFpt.tpPct;
        let _expectedAfter: number | null = null;
        let _planNote = "";
        if (/^(BOOM|CRASH)/i.test(_cand.symbol)) {
          const _hz = await loadHazard(supabase);
          const _pl = await loadPlanTable(supabase);
          const _hzRow = _hz.find(r => symKey(r.symbol) === symKey(_mt5Sym));
          const _mean = Number(_hzRow?.mean_spike || (cfg as any)?.boom_mean_spike_units || 0);
          // The last price the spike gate saw; if that gate did not run this cycle, the
          // last 1-minute close. Without a price nothing below can be converted, and the
          // whole check used to skip silently because nothing ever set this value.
          let _px = Number((globalThis as any)[`${_cand.symbol}_last_price`] || 0);
          if (!(_px > 0)) {
            try {
              const _pc = await fetchCandles(_cand.symbol, 60, 2);
              if (_pc && _pc.length) _px = parseFloat(_pc[_pc.length - 1].close);
            } catch (_e) { /* no price: the check is skipped and logged below */ }
          }
          if (!(_px > 0)) scanLog.push(`${_cand.symbol}: plan_check_skipped — no price`);
          if (_mean > 0 && _px > 0) {
            const _stopSpikes = (_candFpt.slPct * _px) / _mean;
            const _tgtSpikes  = (_candFpt.tpPct * _px) / _mean;
            const _exp = expectedAfterSpread(_pl, _mt5Sym, _cand.action,
                                             _stopSpikes, _tgtSpikes);
            if (_exp) {
              _expectedAfter = _exp.expected;
              _planNote = ` measured win ${(_exp.win_chance * 100).toFixed(0)}% ` +
                          `exp ${_exp.expected >= 0 ? "+" : ""}${_exp.expected.toFixed(3)} spikes`;
            }
            // A SELL target below stop + leftover + spread loses more than it wins by
            // construction, whatever the win rate looks like. The floor is logged until
            // boom_sell_target_floor is set to enforce.
            const _leftover = Number(_hzRow?.leftover_mean
                                     || (cfg as any)?.boom_leftover_units || _mean);
            const _floorPct = ((_candFpt.slPct * _px) + _leftover
                               + Number((cfg as any)?.boom_spread_units ?? 1.26)) / _px;
            const _isDriftSell = (/^BOOM/i.test(_cand.symbol) && _cand.action === "SELL")
                              || (/^CRASH/i.test(_cand.symbol) && _cand.action === "BUY");
            if (_isDriftSell && _candFpt.tpPct < _floorPct) {
              const _mode = String((cfg as any)?.boom_sell_target_floor || "log");
              scanLog.push(`${_cand.symbol}: sell_target_below_floor${_mode === "enforce" ? "" : "_LOGONLY"} — ` +
                           `tp ${(_candFpt.tpPct * 100).toFixed(3)}% < floor ${(_floorPct * 100).toFixed(3)}% ` +
                           `(stop + leftover ${_leftover.toFixed(1)}u + spread)`);
              if (_mode === "enforce") _tpPctOut = _floorPct;
            }
          }
        }
        if (_planNote) console.log(`📐 ${_mt5Sym} ${_cand.action}:${_planNote}`);

        const _sigRow: Record<string, unknown> = {
          symbol: _mt5Sym, action: _cand.action, confidence: _cand.confidence, status: "pending",
          sl_pct: _candFpt.slPct, tp_pct: _tpPctOut, optimal_hold_mins: _holdMins,
          expires_at: _expiresAt,
          expected_result_after_spread: _expectedAfter,
          // Served to the EA as a size only when enforcing; otherwise a 0.18x evidence
          // cap on an empty history would shrink every trade for no measured reason.
          risk_mult: (_authEnforce && _authz) ? _authz.auth.size : null,
          p_edge:    _authz ? _authz.auth.p : null,
        };
        let { error: _e } = await supabase.from("mt5_signals").insert(_sigRow);
        // If the column has not been added yet, the signal must still reach the EA. A
        // missing log field is never a reason to stop trading.
        if (_e && /expected_result_after_spread/.test(_e.message || "")) {
          console.log(`⚠️  mt5_signals has no expected_result_after_spread column yet - writing the signal without it`);
          delete _sigRow.expected_result_after_spread;
          ({ error: _e } = await supabase.from("mt5_signals").insert(_sigRow));
        }
        if (_e) console.log(`⚠️  MT5 signal write error (${_mt5Sym}): ${_e.message}`);
        else {
          _pendingBySymbol[_mt5Sym] = _nowIso;
          _pendingTotal += 1;
          console.log(`📡 MT5 signal (PRIMARY): ${_mt5Sym} ${_cand.action} conf:${_cand.confidence}% hold:${_holdMins}min`);

          // Telegram fires here — only after the dedup guard passed AND the
          // mt5_signals write actually succeeded.
          if (tgToken && tgDestinations.length) {
            try {
              const tpSlBlock = await _buildTpSlBlock(_cand.symbol, _cand.action, _candFpt.slPct, _candFpt.tpPct);
              await sendTg(`🤖 TIMI SIGNAL\nSymbol: ${_cand.symbol}\nAction: ${_cand.action}\nConfidence: ${_cand.confidence}%${tpSlBlock}\nHold: ${_holdMins}min`);
              await sendTg(`SIGNAL:${_cand.symbol}:${_cand.action}:${_cand.confidence}`);
              console.log(`📱 Telegram sent to ${tgDestinations.length} destination(s): ${_mt5Sym} ${_cand.action} conf:${_cand.confidence}%`);
            } catch (e) { console.log(`Telegram error (${_mt5Sym}): ${e}`); }
          }
        }
      } catch(ex) { console.log(`⚠️  MT5 signal exception (${_mt5Sym}): ${ex}`); }
    }
  }

  // (FPT moved up — see top of signal-found block)

  const isJumpIdx = best.symbol.startsWith("JD");
  const dynMult = isJumpIdx ? 10 : selectMultiplier(
    best.symbol,
    best.confidence,
    best.regime || "WeakUptrend",
    bestFeats[23] || 0,
    bestFeats[27] || 0.003
  );

  // ── KELLY CRITERION stake sizing ─────────────────────────────
  // f* = (p*b - q) / b  where p=winProb, b=payout, q=1-p
  // Use fractional Kelly (25%) to reduce variance
  const kellyP    = Math.max(0.40, Math.min(0.95, fpt.winProb));
  const kellyB    = 0.92; // Deriv payout ratio
  const kellyQ    = 1 - kellyP;
  const kellyFull = (kellyP * kellyB - kellyQ) / kellyB;
  const kellyFrac = kellyFull * 0.25; // 25% Kelly = fractional Kelly

  // OU stake multiplier (larger position when more stretched)
  const ouMult = best.ouStakeMult || 1.0;

  // Balance-based Kelly stake
  const balanceNow = balance;  // FIX: getBalance() removed in Deriv migration; reuse balance from bot_config/account sync (line ~3750)
  const kellyStake = kellyFrac > 0
    ? Math.max(cfg.minStake || 1, Math.min(
        cfg.maxStake || 50,
        balanceNow * kellyFrac * ouMult
      ))
    : 0; // Kelly says skip (negative fraction = don't trade)

  // If Kelly says don't trade, respect it
  if (kellyFull <= 0) {
    console.log(`🚫 Kelly skip: ${best.symbol} f*=${kellyFull.toFixed(3)} winProb=${(kellyP*100).toFixed(1)}%`);
    return new Response(JSON.stringify({
      status: "kelly_skip",
      symbol: best.symbol,
      kelly_fraction: kellyFull,
      win_prob: kellyP,
      scan_log: scanLog,
    }), { headers: CORS });
  }

  // ── Combine all stake multipliers ───────────────────────────
  // Kelly base × OU stretch × Regime × GARCH (all capped at 2.5x)
  const regimeMult2  = best.regimeStakeMult || 1.0;
  const garchMult2   = best.garchStakeMult  || 1.0;
  const combinedMult = Math.min(2.5, ouMult * regimeMult2 * garchMult2);

  // Final stake = Kelly × combined multiplier, capped at Monte Carlo safe stake
  const kellyWithMults = kellyFrac > 0
    ? Math.max(cfg.minStake || 1, Math.min(cfg.maxStake || 50,
        balanceNow * kellyFrac * combinedMult))
    : 0;
  const finalStakeToUse = Math.min(kellyWithMults, stake);

  console.log(`💰 Kelly: f*=${kellyFull.toFixed(3)} frac=${kellyFrac.toFixed(3)} OU×${ouMult.toFixed(2)} regime×${regimeMult2.toFixed(2)} garch×${garchMult2.toFixed(2)} combined×${combinedMult.toFixed(2)} → $${finalStakeToUse.toFixed(2)}`);

  console.log(`📐 FPT: tpPct=${(fpt.tpPct*100).toFixed(3)}% slPct=${(fpt.slPct*100).toFixed(3)}% winProb=${(fpt.winProb*100).toFixed(1)}% mult:x${dynMult}`);
  const result: any = await placeTrade(token, best.symbol, best.action, finalStakeToUse, best.confidence, dynMult, fpt.tpPct, fpt.slPct, best.optimalHoldMins || 5);
  const success = result && !result.error;

  // Log trade with extra fields for AI Brain to learn from
  const features = buildFeatures(
    await fetchCandles(best.symbol, 60, 200),
    await fetchCandles(best.symbol, 300, 100)
  );

  await supabase.from("trades").insert({
    symbol:       best.symbol,
    type:         best.action,
    stake,
    result:       success ? "open" : "error",
    confidence:   best.confidence,
    account_name: "edge_function",
    session:      session.name,
    rsi:          Array.isArray(features) ? features[0] : null,
    macd_hist:    Array.isArray(features) ? features[1] : null,
    bb_position:  Array.isArray(features) ? features[2] : null,
    ema_stack:    Array.isArray(features) ? (features[4] ? 1 : features[5] ? -1 : 0) : null,
    patterns:     `regime:${best.regime || "unknown"}|trend5m:${Array.isArray(features) ? features[20] : 0}`,
  });

  if (success) {
    await supabase.from("bot_config").update({ balance_cache: balance - stake }).eq("active", true);

    // ── BINANCE SIGNAL ROUTING ──
    // Only route if:
    // 1. Symbol has a Binance equivalent
    // 2. That equivalent is in user's Binance selected symbols
    // 3. Binance is enabled
    // 4. Confidence >= 75% (higher bar for cross-platform)
    const derivToBinance: Record<string,string> = {
      "cryBTCUSD": "BTCUSDT",
      "cryETHUSD": "ETHUSDT",
    };
    const binanceSym = derivToBinance[best.symbol];

    if (binanceSym && best.confidence >= 75) {
      try {
        const { data: bCfg } = await supabase
          .from("bot_config")
          .select("binance_enabled,binance_symbols")
          .eq("active", true).single();

        // Respect user's Binance symbol selection
        const binanceEnabled  = bCfg?.binance_enabled === true;
        const binanceSymbols  = bCfg?.binance_symbols || [];
        const symbolSelected  = binanceSymbols.includes(binanceSym);

        if (binanceEnabled && symbolSelected) {
          const binanceUrl = `${Deno.env.get("SUPABASE_URL")}/functions/v1/timi-binance`;
          const binanceResp = await fetch(binanceUrl, {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              "Authorization": `Bearer ${Deno.env.get("SUPABASE_ANON_KEY") || ""}`,
            },
            body: JSON.stringify({
              symbol:     best.symbol,
              action:     best.action,
              confidence: best.confidence,
            })
          });
          const binanceResult = await binanceResp.json().catch(() => ({}));
          if (binanceResult.status === "trade_placed") {
            console.log(`🟡 Binance routed: ${binanceSym} ${best.action} $${binanceResult.stake}`);
          } else {
            console.log(`⚠️ Binance skip: ${binanceResult.status} — ${binanceResult.message||""}`);
          }
        } else if (!binanceEnabled) {
          console.log(`⚠️ Binance routing skipped — Binance disabled in settings`);
        } else if (!symbolSelected) {
          console.log(`⚠️ Binance routing skipped — ${binanceSym} not selected in Binance symbols`);
        }
      } catch(binErr) {
        console.log(`⚠️ Binance routing error: ${binErr}`);
      }
    }
  }


  return new Response(JSON.stringify({
    status:          success ? "trade_placed" : "trade_failed",
    signal:          best,
    stake,
    monte_carlo:     { base_stake: baseStake, final_stake: stake, risk_of_ruin: mc.riskOfRuin, expected_growth: mc.expectedGrowth, recommendation: mc.recommendation, win_rate_used: perf.winRate },
    trade:           result,
    ml_models_used:  allSymbolsList,
    signals_found:   signals.length,
    scan_log:        scanLog,
    hmm_regimes:     scanLog.filter(l => l.includes("HMM")),
  }), { headers: CORS });
}
