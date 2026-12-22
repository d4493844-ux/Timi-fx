import { bucketOf, normCdf, welchWorse, benjaminiHochberg, review, shouldPromote,
         mean, DEFAULT_OPTS, type Cut, type Trade } from "./review.ts";

let pass = 0, fail = 0;
function ok(label: string, cond: boolean, extra = "") {
  if (cond) { pass++; } else { fail++; console.log(`  FAIL  ${label} ${extra}`); }
}
function near(label: string, got: number, want: number, tol: number) {
  ok(label, Math.abs(got - want) <= tol, `got ${got}, wanted ${want}+-${tol}`);
}

// ── buckets ────────────────────────────────────────────────────────
const c: Cut = { field: "x", cut_low: 100, cut_high: 300 };
ok("below low",      bucketOf(99,  c) === "low");
ok("at low cut",     bucketOf(100, c) === "mid");
ok("inside mid",     bucketOf(299, c) === "mid");
ok("at high cut",    bucketOf(300, c) === "high");
ok("above high",     bucketOf(1e6, c) === "high");
ok("null stays null",     bucketOf(null, c) === null);
ok("undefined null",      bucketOf(undefined, c) === null);
ok("non-numeric null",    bucketOf("abc", c) === null);

// ── normal cdf ─────────────────────────────────────────────────────
near("Phi(0)",     normCdf(0),     0.5,      1e-6);
near("Phi(1.96)",  normCdf(1.96),  0.975,    1e-4);
near("Phi(-1.96)", normCdf(-1.96), 0.025,    1e-4);
near("Phi(-2.58)", normCdf(-2.58), 0.00494,  1e-4);
near("Phi(3)",     normCdf(3),     0.99865,  1e-4);

// ── Welch, one sided ───────────────────────────────────────────────
{
  const same = Array.from({length: 60}, (_, i) => (i % 7) - 3);
  const r = welchWorse(same, same);
  near("identical samples give p=0.5", r.p, 0.5, 1e-9);
}
{
  const worse = Array.from({length: 60}, (_, i) => -2 + ((i % 5) - 2) * 0.1);
  const rest  = Array.from({length: 60}, (_, i) =>  0.5 + ((i % 5) - 2) * 0.1);
  const r = welchWorse(worse, rest);
  ok("a clearly worse bucket gets a tiny p", r.p < 1e-6, `p=${r.p}`);
}
{
  const better = Array.from({length: 60}, (_, i) =>  2 + ((i % 5) - 2) * 0.1);
  const rest   = Array.from({length: 60}, (_, i) => -1 + ((i % 5) - 2) * 0.1);
  const r = welchWorse(better, rest);
  ok("a BETTER bucket is not flagged (one sided)", r.p > 0.99, `p=${r.p}`);
}
ok("too few to test", welchWorse([1], [1,2,3]).p === 1);

// ── Benjamini-Hochberg ─────────────────────────────────────────────
ok("empty", benjaminiHochberg([], 0.1).length === 0);
ok("nothing survives", benjaminiHochberg([0.4, 0.6, 0.9], 0.1).length === 0);
{
  // m=4, q=0.1: thresholds .025 .05 .075 .1 -> p=.01 and p=.04 both survive
  // because the largest k meeting the rule is k=2 (p=.04 <= .05).
  const keep = benjaminiHochberg([0.01, 0.04, 0.5, 0.9], 0.1);
  ok("BH keeps the run up to the largest passing k", JSON.stringify(keep) === "[0,1]", JSON.stringify(keep));
}
{
  // A single very small p among many must still survive.
  const ps = [1e-8, ...Array.from({length: 38}, () => 0.8)];
  ok("one strong finding among 39", benjaminiHochberg(ps, 0.1).length === 1);
}

// ── the promotion gate ─────────────────────────────────────────────
const rep = (v: number, n: number) => Array.from({length: n}, () => v);
const jit = (v: number, n: number) => Array.from({length: n}, (_, i) => v + ((i % 5) - 2) * 0.05);
ok("not enough watched yet", shouldPromote(jit(-1, 29), 30, 0.1) === false);
ok("losing by more than cost promotes", shouldPromote(jit(-1, 30), 30, 0.1) === true);
ok("losing by LESS than cost does not", shouldPromote(jit(-0.05, 30), 30, 0.1) === false);
ok("winning does not promote", shouldPromote(jit(0.5, 30), 30, 0.1) === false);
ok("a loss just INSIDE the cost does not promote", shouldPromote(rep(-0.09, 30), 30, 0.1) === false);
ok("a certain loss well past the cost does promote", shouldPromote(rep(-0.5, 30), 30, 0.1) === true);
ok("a small loss that is pure noise does not promote",
   shouldPromote([...rep(-3, 4), ...rep(0.3, 26)], 30, 0.1) === false,
   "mean is below cost but the spread is far too wide to tell");

// ── power: a planted real effect must be FOUND ─────────────────────
// A review that finds nothing would sail through the coin-flip test below and be
// worthless, so the real effect is checked first.
const CUTS: Cut[] = [
  { field: "ticks_since_spike",  cut_low: 100,  cut_high: 300 },
  { field: "spread_at_entry",    cut_low: 0.30, cut_high: 0.60 },
  { field: "confidence",         cut_low: 70,   cut_high: 80 },
  { field: "hour_utc",           cut_low: 8,    cut_high: 16 },
  { field: "grind_speed_ratio",  cut_low: 0.7,  cut_high: 1.3 },
  { field: "losses_in_row_before", cut_low: 1,  cut_high: 3 },
  { field: "spikes_last_30min",  cut_low: 2,    cut_high: 5 },
  { field: "dist_below_1h_high", cut_low: 10,   cut_high: 25 },
  { field: "mins_to_swap",       cut_low: 60,   cut_high: 240 },
  { field: "last_spike_size",    cut_low: 15,   cut_high: 30 },
  { field: "spike_p90_20",       cut_low: 20,   cut_high: 35 },
  { field: "secs_since_spike",   cut_low: 60,   cut_high: 240 },
  { field: "trades_last_hour",   cut_low: 1,    cut_high: 3 },
];

// A small deterministic generator, so the figures below are reproducible.
let seed = 12345;
function rnd(): number { seed = (seed * 1103515245 + 12345) & 0x7fffffff; return seed / 0x7fffffff; }
function gauss(): number {
  let u = 0, v = 0;
  while (u === 0) u = rnd();
  while (v === 0) v = rnd();
  return Math.sqrt(-2 * Math.log(u)) * Math.cos(2 * Math.PI * v);
}

function makeTrades(n: number, plant: boolean): Trade[] {
  const out: Trade[] = [];
  for (let i = 0; i < n; i++) {
    const t: Trade = {
      symbol: "Boom 500 Index", side: rnd() < 0.5 ? "BUY" : "SELL",
      result_r: gauss(), spread_at_entry: 0.1 + rnd() * 0.8,
    };
    for (const cu of CUTS) {
      if (cu.field === "spread_at_entry") continue;
      t[cu.field] = cu.cut_low * 0.3 + rnd() * (cu.cut_high * 2.2);
    }
    // The planted effect: when there have been many ticks since the last spike,
    // the trade loses about 1R more than usual.
    if (plant && Number(t["ticks_since_spike"]) >= 300) t.result_r = (t.result_r as number) - 1.0;
    out.push(t);
  }
  return out;
}

{
  seed = 777;
  const tr = makeTrades(900, true);
  const sh = makeTrades(600, false);
  const { findings, checked } = review(tr, sh, CUTS, DEFAULT_OPTS);
  const hit = findings.find(f => f.field === "ticks_since_spike" && f.bucket === "high");
  ok("the planted effect is found", hit !== undefined,
     `checked ${checked}, found ${findings.map(f => f.field + ":" + f.bucket).join(", ")}`);
  if (hit) {
    ok("...labelled signal, since shadow trades do not lose there", hit.kind === "signal", `kind=${hit.kind}`);
    ok("...and the in-bucket mean really is worse", hit.mean_in < hit.mean_out - 0.5);
  }
}

// ── the test the spec asks for: coin-flip trades promote nothing ────
{
  let runsWithAnyFinding = 0, runsWithPromotion = 0, totalFindings = 0;
  const RUNS = 200;
  for (let r = 0; r < RUNS; r++) {
    seed = 100000 + r * 7919;
    const tr = makeTrades(1000, false);         // pure coin flips, no effect anywhere
    const sh = makeTrades(600, false);
    const { findings } = review(tr, sh, CUTS, DEFAULT_OPTS);
    if (findings.length > 0) runsWithAnyFinding++;
    totalFindings += findings.length;
    // Promotion needs the NEXT 30 trades to keep losing by more than the spread.
    for (const f of findings) {
      seed = 500000 + r * 31 + f.field.length;
      const nxt = makeTrades(30, false).map(t => Number(t.result_r));
      if (shouldPromote(nxt, 30, 0.1)) runsWithPromotion++;
    }
  }
  console.log(`\n  coin-flip runs: ${RUNS}`);
  console.log(`  runs producing any WATCH rule: ${runsWithAnyFinding} (${(100*runsWithAnyFinding/RUNS).toFixed(1)}%)`);
  console.log(`  watch rules per run, average:  ${(totalFindings/RUNS).toFixed(3)}`);
  console.log(`  runs producing a BLOCK:        ${runsWithPromotion} (${(100*runsWithPromotion/RUNS).toFixed(1)}%)`);
  ok("coin-flip data promotes no block on almost every run", runsWithPromotion <= RUNS * 0.02,
     `${runsWithPromotion} of ${RUNS}`);
  ok("and raises few watch rules", totalFindings / RUNS < 0.5, `${(totalFindings/RUNS).toFixed(3)} per run`);
}

// ── the minimum-trades floor is respected ──────────────────────────
{
  seed = 42;
  const tr = makeTrades(40, true);              // too few for any bucket to reach 30
  const { findings, checked } = review(tr, [], CUTS, DEFAULT_OPTS);
  ok("nothing is examined below the 30-trade floor", checked === 0 && findings.length === 0,
     `checked ${checked}`);
}

console.log(`\n${pass} passed, ${fail} failed`);
if (fail > 0) Deno.exit(1);
