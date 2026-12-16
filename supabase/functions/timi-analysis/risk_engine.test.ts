// Monte Carlo checks of the closed forms, not arithmetic restatements of them.
import * as re from "./risk_engine.ts";

let fails = 0, runs = 0;
function ok(name: string, cond: boolean, detail = "") {
  runs++;
  if (!cond) { fails++; console.log(`FAIL  ${name}  ${detail}`); }
}
function near(name: string, got: number, want: number, tol: number) {
  ok(name, Math.abs(got - want) <= tol, `got ${got.toFixed(4)} want ${want.toFixed(4)} +-${tol}`);
}

// ---- spikeProb against simulated Bernoulli ticks -------------------------------
function simSpike(n: number, mins: number, trials: number, seed: number): number {
  let x = seed >>> 0;
  const rnd = () => ((x = (x * 1664525 + 1013904223) >>> 0) / 4294967296);
  const ticks = Math.round(mins * 60);
  let hit = 0;
  for (let t = 0; t < trials; t++) {
    for (let k = 0; k < ticks; k++) if (rnd() < 1 / n) { hit++; break; }
  }
  return hit / trials;
}
for (const [n, mins] of [[500, 1], [500, 3], [500, 5], [1000, 5], [300, 2]] as const) {
  near(`spikeProb n=${n} ${mins}min`, re.spikeProb(n, mins), simSpike(n, mins, 40000, n * 7 + mins), 0.012);
}

// ---- the inverse really is the inverse -----------------------------------------
for (const n of [300, 500, 1000]) {
  for (const b of [0.1, 0.3, 0.5, 0.7]) {
    const t = re.minutesForSpikeBudget(n, b);
    near(`budget roundtrip n=${n} b=${b}`, re.spikeProb(n, t), b, 1e-9);
  }
}
ok("budget is monotone in n", re.minutesForSpikeBudget(1000, 0.3) > re.minutesForSpikeBudget(500, 0.3));
ok("budget is monotone in b", re.minutesForSpikeBudget(500, 0.7) > re.minutesForSpikeBudget(500, 0.3));

// ---- the asymmetry is the whole point ------------------------------------------
const boomSell = re.exitPlan("Boom 500 Index", -1, 3, 76);
const boomBuy  = re.exitPlan("Boom 500 Index", +1, 3, 76);
ok("boom sell is the exposed side", boomSell.exposed);
ok("boom buy is the protected side", !boomBuy.exposed);
ok("exposed side is clocked tighter than protected", boomSell.maxMins < boomBuy.maxMins,
   `${boomSell.maxMins} vs ${boomBuy.maxMins}`);
ok("exposed side does not trail", boomSell.trailR === 0);
ok("the exposed clock is longer than it was before this change",
   boomSell.maxMins > 2.9, `maxMins=${boomSell.maxMins}`);
ok("protected side trails", boomBuy.trailR > 0);
ok("exposed side reaches breakeven sooner", boomSell.beR < boomBuy.beR);
ok("exposed side is sized smaller", boomSell.riskMult < boomBuy.riskMult);

const crashBuy  = re.exitPlan("Crash 500 Index", +1, 3, 76);
const crashSell = re.exitPlan("Crash 500 Index", -1, 3, 76);
ok("crash buy is the exposed side", crashBuy.exposed);
ok("crash sell is the protected side", !crashSell.exposed);
ok("crash mirrors boom exactly", crashBuy.maxMins === boomSell.maxMins &&
   crashSell.maxMins === boomBuy.maxMins);

// ---- the exposed clock honours the budget --------------------------------------
near("exposed clock sits at the 30% budget",
     re.spikeProb(500, re.minutesForSpikeBudget(500, re.EXPOSED_SPIKE_BUDGET)),
     re.EXPOSED_SPIKE_BUDGET, 1e-9);
ok("the signal's own hold no longer shortens the exposed clock",
   re.exitPlan("Boom 500 Index", -1, 1, 76).maxMins > 1,
   `a 1-min signal still gets ${re.exitPlan("Boom 500 Index", -1, 1, 76).maxMins}min`);
ok("the exposed clock equals the spike budget regardless of hold",
   re.exitPlan("Boom 500 Index", -1, 1, 76).maxMins ===
   re.exitPlan("Boom 500 Index", -1, 60, 76).maxMins);
ok("the exposed clock now allows the cushion to be reached",
   boomSell.maxMins >= 4.5 && boomSell.maxMins <= 5.5, `maxMins=${boomSell.maxMins}`);
ok("protected side overrides a too-short clock", boomBuy.maxMins >= 10,
   `maxMins=${boomBuy.maxMins}`);
ok("boom 1000 is clocked looser than boom 500 on the exposed side",
   re.exitPlan("BOOM1000", -1, 60, 76).maxMins > re.exitPlan("BOOM500", -1, 60, 76).maxMins);

// ---- continuous series keep their own clock ------------------------------------
for (const s of ["frxEURUSD", "R_75", "stpRNG", "frxXAUUSD"]) {
  const p = re.exitPlan(s, -1, 17, 76);
  ok(`${s} keeps the signal clock`, p.maxMins === 17, `maxMins=${p.maxMins}`);
  ok(`${s} is not flagged exposed`, !p.exposed);
}
ok("jump is exposed on both sides",
   re.exitPlan("JD25", +1, 30, 76).exposed && re.exitPlan("JD25", -1, 30, 76).exposed);

// ---- sizing ---------------------------------------------------------------------
ok("confidence scales size, bounded", re.exitPlan("frxEURUSD", 1, 5, 200).riskMult <= 1.0 &&
   re.exitPlan("frxEURUSD", 1, 5, 0).riskMult >= 0.4);
ok("a weaker signal is sized smaller",
   re.exitPlan("frxEURUSD", 1, 5, 50).riskMult < re.exitPlan("frxEURUSD", 1, 5, 80).riskMult);
ok("confidence never widens the stop",
   re.exitPlan("frxEURUSD", 1, 5, 50).beR === re.exitPlan("frxEURUSD", 1, 5, 80).beR);

// ---- cost -----------------------------------------------------------------------
near("cost in R is two spreads over the stop", re.costInR(1.26, 11.647), 0.2164, 1e-3);
ok("a tighter stop costs proportionally more", re.costInR(1.26, 5) > re.costInR(1.26, 20));

// ---- the wire format v15 already parses -----------------------------------------
const line = re.feedLine({ id: "abc", symbol: "Boom 500 Index", action: "SELL",
                           sl_pct: 0.4, tp_pct: 0.7, optimal_hold_mins: 3, confidence: 76 });
const f = line.split("|");
ok("line has 13 fields", f.length === 13, `got ${f.length}`);
ok("first seven fields are unchanged for v15",
   f[0] === "abc" && f[1] === "Boom 500 Index" && f[2] === "SELL" &&
   f[3] === "0.4" && f[4] === "0.7" && f[5] === "3" && f[6] === "76", line);
ok("no field contains the delimiter", f.every((x) => !x.includes("|")));
ok("every appended field is non-empty", f.slice(7).every((x) => x.length > 0), line);

console.log(`\n${runs - fails}/${runs} checks passed`);
if (fails) throw new Error(`${fails} failed`);
