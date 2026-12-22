import { condRow, COND_COLS } from "./cond_row.ts";

let pass = 0, fail = 0;
const ok = (l: string, c: boolean, e = "") => { c ? pass++ : (fail++, console.log(`  FAIL  ${l} ${e}`)); };

// The exact payloads the EA builds, pasted from its StringFormat calls.
const ENTRY = JSON.parse(`{"position_id":"900123","symbol":"Boom 500 Index","side":"SELL",
"lot":1.55,"stop_price":6492.100,"target_price":6470.000,"planned_risk_usd":33.14,
"is_demo":true,"timi_version":"v22","exitmgr_version":"4.00",
"sizing_rule":"p90_spike_floor20_cap2.5","ticks_since_spike":412,"secs_since_spike":398.0,
"last_spike_size":21.379,"spike_median_20":14.200,"spike_p90_20":28.000,
"spikes_last_30min":3,"grind_speed_ratio":1.1840,"dist_below_1h_high":18.400,
"spread_at_entry":0.350,"fill_price":6513.479,"losses_in_row_before":2,
"trades_last_hour":1,"other_open_positions":3,"hour_utc":1,"weekday":6,
"mins_to_swap":1380.0,"klass":"Boom"}`);

const CLOSE = JSON.parse(`{"position_id":"900123","mae_r":-1.0200,"mfe_r":0.3100,
"mae_min":12.40,"mfe_min":3.10,"mae_usd":-33.80,"mfe_usd":10.27,"spikes_during":2,
"first_spike_min":8.30,"exitmgr_took_over":false,"stop_moves":0,"close_reason":"phase-1 stop",
"stop_at_close":6492.100,"close_price":6534.858,"gap_past_stop":-42.758,"closed_by":"spike",
"result_usd":-91.00,"result_r":-1.3200,"swap":0.00,"commission":0.00,"minutes_open":14}`);

// ── routing ────────────────────────────────────────────────────────
{
  const r = condRow(ENTRY);
  ok("position_id kept", r.position_id === "900123");
  ok("price-unit figures untouched", r.last_spike_size === 21.379 && r.spike_p90_20 === 28);
  ok("klass is not a column, so it goes to extra",
     !("klass" in r) && (r.extra as any).klass === "Boom");
  ok("nothing else leaked into extra", Object.keys(r.extra as any).length === 1,
     JSON.stringify(r.extra));
  const unknown = Object.keys(r).filter(k => k !== "extra" && !COND_COLS.has(k));
  ok("every column written exists in the table", unknown.length === 0, unknown.join(","));
}
{
  const r = condRow(CLOSE);
  ok("the gap past the stop is signed and kept", r.gap_past_stop === -42.758);
  ok("close reason kept", r.close_reason === "phase-1 stop");
  ok("close payload needs no extra", !("extra" in r), JSON.stringify(r.extra));
}

// ── the sentinel ───────────────────────────────────────────────────
ok("no spike during the trade becomes null, not -1",
   condRow({ position_id: "1", first_spike_min: -1 }).first_spike_min === null);
ok("a real first-spike minute survives",
   condRow({ position_id: "1", first_spike_min: 8.3 }).first_spike_min === 8.3);
ok("no spike before entry becomes null",
   condRow({ position_id: "1", secs_since_spike: -1 }).secs_since_spike === null);
ok("minute zero is not treated as a sentinel",
   condRow({ position_id: "1", first_spike_min: 0 }).first_spike_min === 0);

// ── action and key never reach the table ───────────────────────────
{
  const r = condRow({ position_id: "1", action: "cond_entry", key: "secret", symbol: "X" });
  ok("action dropped", !("action" in r) && !(r.extra && "action" in (r.extra as any)));
  ok("key dropped (it must never be written anywhere)",
     !("key" in r) && !(r.extra && "key" in (r.extra as any)));
}

// ── entry then close merge into ONE row ────────────────────────────
// The table keys on position_id, so the upsert is what guarantees this; the check
// here is that the two payloads carry DISJOINT fields, so neither erases the other.
{
  const e = condRow(ENTRY), c = condRow(CLOSE);
  const overlap = Object.keys(e).filter(k => k !== "position_id" && k in c);
  ok("entry and close overlap only on position_id", overlap.length === 0, overlap.join(","));
  const merged = { ...e, ...c };
  ok("merged row has both halves",
     merged.spread_at_entry === 0.35 && merged.result_r === -1.32);
}

// ── the same close sent twice ──────────────────────────────────────
{
  const a = condRow(CLOSE), b = condRow(CLOSE);
  ok("a repeated close produces an identical row (so the upsert is a no-op)",
     JSON.stringify(a) === JSON.stringify(b));
  ok("...keyed on the same position_id", a.position_id === b.position_id);
}

// ── shadow ─────────────────────────────────────────────────────────
{
  const r = condRow({ shadow_key: "1766100000000_B", symbol: "Boom 500 Index", side: "BUY",
                      result_r: 0.8, extra: { ambiguous: true } });
  ok("shadow_key kept", r.shadow_key === "1766100000000_B");
  ok("the EA's own extra is merged, not nested",
     (r.extra as any).ambiguous === true && !("extra" in (r.extra as any)));
}

console.log(`\n${pass} passed, ${fail} failed`);
if (fail > 0) Deno.exit(1);
