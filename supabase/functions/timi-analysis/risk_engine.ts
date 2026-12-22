// Risk and exit parameters, computed per signal, server side.
//
// Why this lives here and not in the EA: every value below can change without a
// recompile and without a transfer to the VPS. The EA is a dumb executor; the rules
// are data. That is the whole design.
//
// What this does NOT claim. On a process with no drift, every exit rule has the same
// expected P&L before costs (Doob, optional stopping). Nothing here manufactures edge.
// What an exit rule changes is the SHAPE of the outcome distribution: where the losses
// sit, how fat the tail is, how long the losing runs get, and how much spread you pay
// per unit of risk. On Boom and Crash that shape is asymmetric by construction, and
// trading the exposed side with a stop that cannot survive the payout is the single
// way to lose money fast on an instrument that is unconditionally flat.

export type Klass =
  | "boom" | "crash"        // one-sided spikes: one direction is protected, one exposed
  | "jump"                  // spikes both ways
  | "vol"                   // volatility indices, continuous, symmetric
  | "step" | "range"        // bounded / stepping synthetics
  | "metal" | "forex"       // real markets
  | "other";

export interface Instrument {
  klass: Klass;
  spikeTicks: number | null;   // mean ticks between spikes, null when not a spike series
  ticksPerSec: number;
  protectedSide: number;       // +1 long is protected, -1 short is protected, 0 neither
}

// Accepts both the Deriv code ("BOOM500") and the MT5 display name ("Boom 500 Index").
export function classify(symbol: string): Instrument {
  const s = String(symbol || "").trim();
  const u = s.toUpperCase().replace(/[\s_]+/g, "");
  const num = (): number | null => {
    const m = u.match(/(?:BOOM|CRASH)(\d{3,4})/);
    return m ? Number(m[1]) : null;
  };
  // Boom spikes UP. A long is gapped into profit; a short is gapped through its stop.
  if (u.includes("BOOM"))
    return { klass: "boom", spikeTicks: num(), ticksPerSec: 1, protectedSide: +1 };
  // Crash is the mirror: spikes DOWN, so a short is protected.
  if (u.includes("CRASH"))
    return { klass: "crash", spikeTicks: num(), ticksPerSec: 1, protectedSide: -1 };
  if (/^JD\d+/.test(u) || u.includes("JUMP"))
    return { klass: "jump", spikeTicks: null, ticksPerSec: 1, protectedSide: 0 };
  if (/^R_?\d+/.test(u) || u.includes("VOLATILITY"))
    return { klass: "vol", spikeTicks: null, ticksPerSec: u.includes("1S") ? 1 : 0.5, protectedSide: 0 };
  if (u.includes("STPRNG") || u.includes("STEPINDEX"))
    return { klass: "step", spikeTicks: null, ticksPerSec: 0.5, protectedSide: 0 };
  if (/^RB\d+/.test(u) || u.includes("RANGEBREAK"))
    return { klass: "range", spikeTicks: null, ticksPerSec: 0.5, protectedSide: 0 };
  if (u.includes("XAU") || u.includes("XAG") || u.includes("GOLD") || u.includes("SILVER"))
    return { klass: "metal", spikeTicks: null, ticksPerSec: 1, protectedSide: 0 };
  if (/^FRX/.test(u) || /^[A-Z]{6}$/.test(u))
    return { klass: "forex", spikeTicks: null, ticksPerSec: 1, protectedSide: 0 };
  return { klass: "other", spikeTicks: null, ticksPerSec: 1, protectedSide: 0 };
}

// P(at least one spike) over `mins`, from the per-tick rate 1/n.
export function spikeProb(n: number, mins: number, ticksPerSec = 1): number {
  if (!(n > 0) || !(mins > 0)) return 0;
  const ticks = mins * 60 * ticksPerSec;
  return 1 - Math.pow(1 - 1 / n, ticks);
}

// The inverse: how long may a position stay open before spike risk reaches `budget`.
// This is the one number that matters most on the exposed side of Boom or Crash.
export function minutesForSpikeBudget(n: number, budget: number, ticksPerSec = 1): number {
  if (!(n > 0) || !(budget > 0) || budget >= 1) return Infinity;
  const per = Math.log(1 - 1 / n);
  if (per === 0) return Infinity;
  return Math.log(1 - budget) / (60 * ticksPerSec * per);
}

// Spread cost of one round trip, as a fraction of the risked amount.
export function costInR(spread: number, stopDistance: number): number {
  if (!(stopDistance > 0)) return Infinity;
  return (2 * spread) / stopDistance;
}

export interface ExitPlan {
  beR: number;         // move the stop to entry + costs once this many R favourable; 0 = never
  trailR: number;      // begin trailing at this many R favourable; 0 = never
  trailGapR: number;   // trail this far behind the best price, in R
  maxMins: number;     // hard close at this age regardless of price
  riskMult: number;    // scales the EA's risk-per-trade for this one signal
  klass: Klass;
  exposed: boolean;    // true when a spike would gap through this side's stop
  note: string;        // why, for the log; never parsed by the EA
}

// Budgets. The exposed side gets a small allowance because a spike there is a loss
// larger than the stop; the protected side gets a large one because a spike there IS
// the payout and a short clock guarantees you never collect it.
// 0.632 is one jump-interval exactly: 1 - (1 - 1/500)^500 = 1 - 1/e. For Boom 500 that
// is 8.3 minutes, and it is chosen for a reason rather than as a risk allowance.
//
// On a fairly priced instrument the drift collectable between two jumps is worth about
// one average jump. So one jump-interval is precisely the window in which a target set
// to one average jump can be reached - and the exit manager now sets exactly that
// target, from jumps it has measured itself.
//
// The history matters here. 2.9 minutes (0.30) was profitable but forced $7 wins against
// $34 losses, which needs an 83% win rate to break even. 4.9 minutes (0.45) was the worst
// of both: too long to avoid the jumps, too short to reach any target, and it lost 12
// trades out of 12. This value is longer than either, and it is only defensible BECAUSE
// the target moved. Clock and target have to change together or not at all.
export const EXPOSED_SPIKE_BUDGET = 0.632;
export const PROTECTED_SPIKE_BUDGET = 0.70;

export function exitPlan(
  symbol: string,
  side: number,                 // +1 buy, -1 sell
  holdMins: number,
  confidence: number,
): ExitPlan {
  const inst = classify(symbol);
  const sgn = side >= 0 ? +1 : -1;
  const hold = holdMins > 0 ? holdMins : 5;

  // Confidence scales size, never the stop. A wider stop on a weak signal risks the
  // same money over a longer distance; a smaller stake risks less money. Only the
  // second is actually less risk.
  const riskMult = Math.max(0.4, Math.min(1.0, confidence / 80));

  if ((inst.klass === "boom" || inst.klass === "crash") && inst.spikeTicks) {
    const exposed = inst.protectedSide !== 0 && sgn !== inst.protectedSide;
    const n = inst.spikeTicks;
    if (exposed) {
      // Selling Boom (or buying Crash) collects the grind and is short the spike. The
      // stop does not bound the loss here, so the clock has to.
      // The budget binds, not optimal_hold_mins. On a spike instrument the signal's own
      // horizon is arbitrary - it was 3 minutes - while the clock here has a specific
      // job: give the measured target exactly one jump-interval to be reached. Letting
      // a 3-minute estimate shorten that would put us back to $7 wins.
      const cap = minutesForSpikeBudget(n, EXPOSED_SPIKE_BUDGET, inst.ticksPerSec);
      const maxMins = Math.max(1, Math.floor(cap * 10) / 10);
      return {
        beR: 0.5, trailR: 0, trailGapR: 0, maxMins,
        riskMult: riskMult * 0.6, klass: inst.klass, exposed: true,
        note: `exposed side: a spike gaps through this stop. ${(100 * EXPOSED_SPIKE_BUDGET).toFixed(0)}% ` +
              `spike budget allows ${cap.toFixed(1)}min; breakeven early, no trail, size cut 40%.`,
      };
    }
    // Buying Boom (or selling Crash) pays nothing until a spike arrives, and the grind
    // runs against you while you wait. A 3-minute clock here is a guaranteed small loss.
    const need = minutesForSpikeBudget(n, PROTECTED_SPIKE_BUDGET, inst.ticksPerSec);
    const maxMins = Math.max(hold, Math.ceil(need));
    return {
      beR: 1.0, trailR: 1.0, trailGapR: 1.0, maxMins,
      riskMult, klass: inst.klass, exposed: false,
      note: `protected side: a spike gaps into profit. ${(100 * PROTECTED_SPIKE_BUDGET).toFixed(0)}% ` +
            `spike chance needs ${need.toFixed(1)}min; trail from 1R to hold the spike.`,
    };
  }

  if (inst.klass === "jump") {
    // Spikes both ways: neither side is protected, so cap the clock on both.
    return {
      beR: 0.5, trailR: 1.5, trailGapR: 1.0, maxMins: Math.max(1, Math.min(hold, 5)),
      riskMult: riskMult * 0.6, klass: inst.klass, exposed: true,
      note: "jump series spikes in both directions; neither side is protected.",
    };
  }

  // Continuous series and real markets: no gap structure, so the signal's own clock
  // stands and the stop means what it says.
  return {
    beR: 1.0, trailR: 1.5, trailGapR: 1.0, maxMins: hold,
    riskMult, klass: inst.klass, exposed: false,
    note: "continuous series: the stop bounds the loss, so the signal's clock stands.",
  };
}

// The seven fields v15 already reads, then the exit plan. v15 does
// StringSplit(...) < 7 and ignores anything past index 6, so appending is safe.
export function feedLine(r: {
  id: string; symbol: string; action: string;
  sl_pct?: number; tp_pct?: number; optimal_hold_mins?: number; confidence?: number;
  risk_mult?: number | string | null;
}): string {
  const side = String(r.action).toUpperCase() === "BUY" ? +1 : -1;
  const hold = Number(r.optimal_hold_mins ?? 0);
  const conf = Number(r.confidence ?? 0);
  const p = exitPlan(r.symbol, side, hold, conf);

  // A stored risk_mult is the Bayesian authorisation from timi-trader, computed per
  // symbol AND side against the round-trip cost. It REPLACES the heuristic rather than
  // stacking with it: the posterior is formed from realised R, which already contains
  // every gapped stop the exposed side has suffered, so applying the exposed-side cut
  // on top would charge that risk twice. The exposed-side CLOCK still applies -
  // max_mins bounds a loss the stop cannot, a different question from how big the edge
  // is.
  //
  // Number(null) is 0 and Number(undefined) is NaN, so a plain conversion turns "no
  // value stored" into "size zero" - which, with the EA treating zero as a decision to
  // abstain, would silently stop the system trading. Check for absence before
  // converting.
  const raw = r.risk_mult;
  const stored = (raw === null || raw === undefined || raw === "") ? NaN : Number(raw);
  const rm = (isFinite(stored) && stored >= 0 && stored <= 1) ? stored : p.riskMult;

  return [
    r.id, r.symbol, String(r.action).toUpperCase(),
    Number(r.sl_pct ?? 0), Number(r.tp_pct ?? 0), hold, conf,
    p.beR, p.trailR, p.trailGapR, p.maxMins, rm.toFixed(3), p.klass,
  ].join("|");
}
