import * as b from "./bayes_size.ts";

let fails = 0, runs = 0;
const ok = (n: string, c: boolean, e = "") => { runs++; if (!c) { fails++; console.log(`FAIL ${n} ${e}`); } };
const near = (n: string, g: number, w: number, t: number) =>
  ok(n, Math.abs(g - w) <= t, `got ${g.toFixed(4)} want ${w.toFixed(4)} +-${t}`);

// deterministic normals
function mkRnd(seed: number) {
  let x = seed >>> 0;
  return () => ((x = (x * 1664525 + 1013904223) >>> 0) / 4294967296);
}
function gauss(rnd: () => number) {
  let u = 0, v = 0;
  while (u === 0) u = rnd();
  while (v === 0) v = rnd();
  return Math.sqrt(-2 * Math.log(u)) * Math.cos(2 * Math.PI * v);
}

// ---- normCdf against known values -------------------------------------------
for (const [z, want] of [[-3, 0.0013499], [-1.96, 0.0250], [-1, 0.1586553],
                         [0, 0.5], [1, 0.8413447], [1.645, 0.95], [2.5758, 0.995]] as const)
  near(`normCdf(${z})`, b.normCdf(z), want, 5e-4);

// ---- the posterior must sit between prior and sample, and tighten -----------
{
  const p0 = b.posterior(0.10, 0.05, [], 0.9);
  ok("no data returns the prior", p0.mean === 0.10 && p0.sd === 0.05 && p0.n === 0);
  const obs = Array.from({ length: 50 }, () => -0.20);
  const p1 = b.posterior(0.10, 0.05, obs, 0.9);
  ok("posterior lies between prior and sample", p1.mean < 0.10 && p1.mean > -0.20,
     `mean=${p1.mean.toFixed(4)}`);
  ok("posterior is tighter than the prior", p1.sd < 0.05, `sd=${p1.sd.toFixed(4)}`);
  const p2 = b.posterior(0.10, 0.05, Array.from({ length: 500 }, () => -0.20), 0.9);
  ok("more data pulls further toward the sample", p2.mean < p1.mean);
  ok("more data tightens further", p2.sd < p1.sd);
}

// ---- CALIBRATION: the honest test. Does "70%" mean 70%? ---------------------
// Draw mu from the prior, simulate n trades, ask P(mu > cost), then check that among
// cases the model called ~q, a fraction ~q really did have mu > cost.
{
  const PRIOR_M = 0.0, PRIOR_S = 0.25, SD = 1.0, COST = 0.0;
  const buckets = new Map<number, { hit: number; tot: number; psum: number }>();
  const rnd = mkRnd(12345);
  for (let trial = 0; trial < 60000; trial++) {
    const mu = PRIOR_M + PRIOR_S * gauss(rnd);
    const n = 1 + Math.floor(rnd() * 60);
    const obs = Array.from({ length: n }, () => mu + SD * gauss(rnd));
    const post = b.posterior(PRIOR_M, PRIOR_S, obs, SD);
    const p = b.pAbove(post, COST);
    const k = Math.min(9, Math.floor(p * 10));
    const e = buckets.get(k) ?? { hit: 0, tot: 0, psum: 0 };
    e.tot++; e.psum += p; if (mu > COST) e.hit++;
    buckets.set(k, e);
  }
  console.log("\n  calibration of P(expectancy > cost):");
  console.log("  stated   actual     n");
  let worst = 0;
  for (const k of [...buckets.keys()].sort((a, z) => a - z)) {
    const e = buckets.get(k)!;
    if (e.tot < 200) continue;
    const stated = e.psum / e.tot, actual = e.hit / e.tot;
    worst = Math.max(worst, Math.abs(stated - actual));
    console.log(`  ${(100*stated).toFixed(1).padStart(5)}%  ${(100*actual).toFixed(1).padStart(5)}%  ${String(e.tot).padStart(6)}`);
  }
  ok("posterior is calibrated within 4 points across every bucket", worst < 0.04,
     `worst deviation ${(100*worst).toFixed(1)} points`);
}

// ---- the cost threshold is the point of the whole thing ---------------------
{
  const obs = Array.from({ length: 80 }, () => 0.12);     // a real but small edge
  const free = b.authorise(0.0, 0.25, obs, 0.5, 0.0);     // threshold zero
  const paid = b.authorise(0.0, 0.25, obs, 0.5, 0.22);    // threshold = round trip
  ok("a small edge authorises against a zero threshold", free.size > 0, free.reason);
  ok("the same edge abstains once cost is the threshold", paid.size === 0, paid.reason);
  ok("p falls when the threshold rises", paid.p < free.p);
  console.log(`\n  +0.12R edge, 80 trades:`);
  console.log(`    vs zero  -> ${free.reason}`);
  console.log(`    vs 0.22R -> ${paid.reason}`);
}

// ---- abstain / ramp / cap behaviour -----------------------------------------
{
  const bad = b.authorise(0.0, 0.25, Array.from({ length: 60 }, () => -0.30), 0.5, 0.0);
  ok("a losing record abstains", bad.size === 0, bad.reason);
  const good = b.authorise(0.0, 0.25, Array.from({ length: 200 }, () => 0.60), 0.5, 0.22);
  ok("a strong record gets full size", good.size >= 0.99, good.reason);
  ok("size never exceeds the cap",
     b.authorise(0.0, 0.25, Array.from({ length: 200 }, () => 5.0), 0.5, 0.0, 0.6).size <= 0.6);
  // monotone in the evidence
  let prev = -1;
  for (const m of [-0.3, -0.1, 0.0, 0.1, 0.2, 0.4, 0.8]) {
    const a = b.authorise(0.0, 0.25, Array.from({ length: 60 }, () => m), 0.5, 0.0);
    ok("size is monotone in observed expectancy", a.size >= prev - 1e-12,
       `m=${m} size=${a.size.toFixed(3)} prev=${prev.toFixed(3)}`);
    prev = a.size;
  }
}

// ---- it must not authorise on the prior alone when the prior is honest ------
{
  const none = b.authorise(0.0, 0.25, [], 0.5, 0.22);
  ok("a zero-centred prior abstains before any evidence", none.size === 0, none.reason);
  const n5 = b.authorise(0.0, 0.25, Array.from({ length: 5 }, () => 0.9), 0.5, 0.22);
  ok("five good trades do not buy full size", n5.size < 0.5, n5.reason);
  const n30 = b.authorise(0.0, 0.25, Array.from({ length: 30 }, () => 0.9), 0.5, 0.22);
  ok("thirty good trades do", n30.size >= 0.99, n30.reason);
  ok("evidence cap is monotone and reaches 1 at N_FULL",
     b.evidenceCap(0) < b.evidenceCap(5) && b.evidenceCap(5) < b.evidenceCap(29) &&
     b.evidenceCap(29) >= 0.99 && b.evidenceCap(1000) === 1);
  ok("evidence cap is never zero, or evidence could never be gathered",
     b.evidenceCap(0) > 0, `cap0=${b.evidenceCap(0)}`);
  console.log(`\n  evidence cap: n=0 ${b.evidenceCap(0).toFixed(2)}x  n=5 ${b.evidenceCap(5).toFixed(2)}x  ` +
              `n=10 ${b.evidenceCap(10).toFixed(2)}x  n=30 ${b.evidenceCap(30).toFixed(2)}x`);
}

console.log(`\n${runs - fails}/${runs} checks passed`);
if (fails) throw new Error(`${fails} failed`);
