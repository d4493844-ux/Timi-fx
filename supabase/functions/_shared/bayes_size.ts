// Trade authorisation, separated from forecasting.
//
// The signal generator forecasts. This decides whether the forecast is worth acting on
// and at what size. They are different questions and the second one is where the money
// is: a forecast can be real and still unmonetisable, which is what Shabanov's 0DTE
// paper found (AUC 0.61 on a locked sample, and the bid-ask ate the whole premium) and
// what our own Boom markout found from the other side.
//
// The decisive detail: the authorisation threshold is the COST, not zero. An expectancy
// posterior centred above zero but below the round trip is a forecast you cannot bank.
// P(expectancy > cost) is what "monetizable" means written as arithmetic.
//
// Method: normal-normal conjugate update on per-trade expectancy, in R.
//   prior   mu ~ N(m0, s0^2)      - m0 from the backtest, s0 its standard error
//   data    x_i ~ N(mu, sd^2)     - closed trades for THIS symbol and side
//   post    precision = 1/s0^2 + n/sd^2
//
// Keyed per symbol AND side on purpose. Boom's two sides are not mirror images - one is
// gapped into profit by a spike and the other is gapped through its stop - so pooling
// them averages away the only thing that distinguishes them.

export interface Posterior {
  mean: number;      // posterior mean expectancy, in R per trade
  sd: number;        // posterior sd, carrying both prior and sample uncertainty
  n: number;         // closed trades that informed it
  obsMean: number | null;
  obsSd: number | null;
}

// Abramowitz & Stegun 26.2.17. Max abs error 7.5e-8, which is far inside what any
// sizing decision can notice.
export function normCdf(z: number): number {
  if (!isFinite(z)) return z > 0 ? 1 : 0;
  const s = z < 0 ? -1 : 1;
  const x = Math.abs(z) / Math.SQRT2;
  const t = 1 / (1 + 0.3275911 * x);
  const y = 1 - (((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t
                  - 0.284496736) * t + 0.254829592) * t * Math.exp(-x * x);
  return 0.5 * (1 + s * y);
}

export function posterior(
  priorMean: number,
  priorSe: number,
  obs: number[],
  fallbackSd: number,
): Posterior {
  const clean = obs.filter((x) => isFinite(x));
  const n = clean.length;
  const s0 = Math.max(1e-9, priorSe);
  if (n === 0)
    return { mean: priorMean, sd: s0, n: 0, obsMean: null, obsSd: null };

  const xbar = clean.reduce((a, b) => a + b, 0) / n;
  let sd = fallbackSd;
  if (n >= 8) {
    const v = clean.reduce((a, b) => a + (b - xbar) ** 2, 0) / (n - 1);
    if (v > 0) sd = Math.sqrt(v);
  }
  sd = Math.max(1e-9, sd);

  // Estimating sd from the same small sample understates uncertainty. Widening the
  // likelihood by sqrt(1 + 1/n) restores it; the calibration test is what decides
  // whether this is enough, not the algebra.
  const sdEff = sd * Math.sqrt(1 + 1 / n);
  const prec = 1 / (s0 * s0) + n / (sdEff * sdEff);
  const mean = (priorMean / (s0 * s0) + (n * xbar) / (sdEff * sdEff)) / prec;
  return { mean, sd: Math.sqrt(1 / prec), n, obsMean: xbar, obsSd: sd };
}

// P(true expectancy exceeds `threshold`). Pass the round-trip cost, not zero.
export function pAbove(post: Posterior, threshold: number): number {
  if (!(post.sd > 0)) return post.mean > threshold ? 1 : 0;
  return 1 - normCdf((threshold - post.mean) / post.sd);
}

export interface Authorisation {
  size: number;        // multiplier on the configured risk per trade, 0 = abstain
  p: number;           // P(expectancy > cost)
  post: Posterior;
  reason: string;
}

export const ABSTAIN_BELOW = 0.60;   // Robot Wealth's cut: below this, size to zero
export const FULL_AT = 0.90;         // full size only once the evidence is strong
export const N_FULL = 30;            // trades before the evidence cap stops binding

// Confidence in the mean is not the same thing as having enough evidence. Five trades
// can put the posterior comfortably above cost and still be five trades - the same
// mistake as reading five wins out of six as an edge when a coin flip does that 11% of
// the time. This caps size by sample count, independently of the probability, so a
// fresh setup trades small while it earns the right to scale. It never reaches zero,
// because evidence cannot be gathered without trading.
export function evidenceCap(n: number): number {
  return Math.min(1, Math.sqrt((Math.max(0, n) + 1) / N_FULL));
}

// Size ramps linearly between the abstain floor and FULL_AT, so a signal does not jump
// from nothing to everything on one trade crossing a threshold.
export function authorise(
  priorMean: number, priorSe: number, obs: number[], fallbackSd: number,
  cost: number, cap = 1.0,
): Authorisation {
  const post = posterior(priorMean, priorSe, obs, fallbackSd);
  const p = pAbove(post, cost);
  if (p < ABSTAIN_BELOW)
    return { size: 0, p, post,
             reason: `abstain: P(edge > ${cost.toFixed(3)}R) = ${(100 * p).toFixed(0)}% ` +
                     `below the ${(100 * ABSTAIN_BELOW).toFixed(0)}% floor` +
                     (post.n ? ` after ${post.n} closed trades` : ` on the prior alone`) };
  const ramp = Math.min(1, (p - ABSTAIN_BELOW) / (FULL_AT - ABSTAIN_BELOW));
  const ev = evidenceCap(post.n);
  const size = Math.max(0, Math.min(cap, cap * ramp * ev));
  return { size, p, post,
           reason: `P(edge > ${cost.toFixed(3)}R) = ${(100 * p).toFixed(0)}%` +
                   (post.n ? ` after ${post.n} closed trades` : ` on the prior alone`) +
                   (ev < 1 ? `, evidence cap ${ev.toFixed(2)}x` : "") +
                   `, size ${size.toFixed(2)}x` };
}
