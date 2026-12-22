// timi-review: the daily loss review.
//
// Runs once a day. Reads the condition log and the shadow trades, looks for buckets
// where losses pile up, and turns a survivor into a WATCH rule - never straight into a
// block. A watch rule must keep losing on the next 30 trades, by more than the
// round-trip cost and by more than chance, before it blocks anything. Blocks lapse
// after 30 days unless the review finds them again, so a rule fitted to a version of
// the instrument or of TIMI that no longer exists does not outlive it.
import { createClient } from "https://esm.sh/@supabase/supabase-js@2";
import { review, bucketOf, shouldPromote, mean, DEFAULT_OPTS,
         type Cut, type Trade } from "./review.ts";

const SUPABASE_URL = Deno.env.get("SUPABASE_URL") ?? "";
const SERVICE_KEY  = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY") ?? "";
const TEXT = { "Content-Type": "text/plain; charset=utf-8" };

const WATCH_N      = 30;       // trades a watch rule must see before it can promote
const EXPIRE_DAYS  = 30;
const LOOKBACK_DAY = 90;
const DEFAULT_COST_R = 0.10;   // used when a bucket's own trades carry no spread

Deno.serve(async (req) => {
  const sb = createClient(SUPABASE_URL, SERVICE_KEY);
  const u  = new URL(req.url);
  const dry = u.searchParams.get("dry") === "1";
  const since = new Date(Date.now() - LOOKBACK_DAY * 864e5).toISOString();
  const nowIso = new Date().toISOString();

  try {
    // ── inputs ─────────────────────────────────────────────────────
    const { data: cutRows } = await sb.from("review_buckets")
      .select("field, cut_low, cut_high");
    const cuts: Cut[] = (cutRows ?? []) as Cut[];
    if (cuts.length === 0)
      return new Response("ERR review_buckets is empty\n", { status: 500, headers: TEXT });

    const { data: trades } = await sb.from("trade_conditions")
      .select("*").not("closed_at", "is", null).not("result_r", "is", null)
      .gte("closed_at", since).order("closed_at", { ascending: true }).limit(20000);
    const { data: shadows } = await sb.from("shadow_trades")
      .select("*").not("result_r", "is", null)
      .gte("closed_at", since).limit(20000);

    const T = (trades ?? []) as Trade[];
    const S = (shadows ?? []) as Trade[];

    // ── 1. find candidate buckets ──────────────────────────────────
    const { findings, checked } = review(T, S, cuts, DEFAULT_OPTS);

    // ── 2. existing rules: count their watch window, promote or drop ─
    const { data: ruleRows } = await sb.from("review_rules")
      .select("*").in("state", ["watch", "block"]);
    const rules = ruleRows ?? [];

    let promoted = 0, dropped = 0, confirmed = 0, expired = 0, newWatch = 0;
    const notes: string[] = [];

    for (const r of rules) {
      const cu = cuts.find(c => c.field === r.field);
      if (!cu) continue;
      // Only trades that closed AFTER the rule was created count towards its watch
      // window. The trades that produced the rule cannot also be its confirmation.
      const after = T.filter(t =>
        t.symbol === r.symbol && String(t.side).toUpperCase() === r.side &&
        bucketOf(t[r.field], cu) === r.bucket &&
        String(t.closed_at) > String(r.created_at));
      const rs = after.map(t => Number(t.result_r));

      if (r.state === "watch") {
        const costR = mean(after.map(t => {
          const sp = Number(t.spread_at_entry), st = Math.abs(Number(t.stop_price) - Number(t.fill_price));
          return (isFinite(sp) && isFinite(st) && st > 0) ? sp / st : DEFAULT_COST_R;
        }).filter(isFinite)) || DEFAULT_COST_R;

        if (rs.length >= WATCH_N) {
          if (shouldPromote(rs, WATCH_N, costR)) {
            if (!dry) await sb.from("review_rules").update({
              state: "block", promoted_at: nowIso, confirmed_at: nowIso,
              expires_at: new Date(Date.now() + EXPIRE_DAYS * 864e5).toISOString(),
              watch_n: rs.length, watch_sum_r: rs.reduce((s, x) => s + x, 0),
            }).eq("id", r.id);
            promoted++;
            notes.push(`BLOCK ${r.symbol} ${r.side} ${r.field}=${r.bucket} (${rs.length} watched, mean ${mean(rs).toFixed(2)}R)`);
          } else {
            if (!dry) await sb.from("review_rules").update({
              state: "dropped", watch_n: rs.length, watch_sum_r: rs.reduce((s, x) => s + x, 0),
            }).eq("id", r.id);
            dropped++;
          }
        } else if (!dry) {
          // "would have blocked" only: the count is recorded, nothing is refused yet.
          await sb.from("review_rules").update({
            watch_n: rs.length, watch_sum_r: rs.reduce((s, x) => s + x, 0),
          }).eq("id", r.id);
        }
        continue;
      }

      // r.state === "block": re-found today, or past its expiry
      const stillFound = findings.some(f =>
        f.symbol === r.symbol && f.side === r.side && f.field === r.field && f.bucket === r.bucket);
      if (stillFound) {
        if (!dry) await sb.from("review_rules").update({
          confirmed_at: nowIso,
          expires_at: new Date(Date.now() + EXPIRE_DAYS * 864e5).toISOString(),
        }).eq("id", r.id);
        confirmed++;
      } else if (r.expires_at && String(r.expires_at) < nowIso) {
        if (!dry) await sb.from("review_rules").update({ state: "dropped" }).eq("id", r.id);
        expired++;
        notes.push(`expired ${r.symbol} ${r.side} ${r.field}=${r.bucket}`);
      }
    }

    // ── 3. new findings become watch rules ─────────────────────────
    for (const f of findings) {
      const have = rules.find(r => r.symbol === f.symbol && r.side === f.side &&
                                   r.field === f.field && r.bucket === f.bucket);
      if (have) continue;
      if (!dry) await sb.from("review_rules").insert({
        symbol: f.symbol, side: f.side, field: f.field, bucket: f.bucket,
        state: "watch", kind: f.kind, n_at_discovery: f.n_in,
        mean_r_at_discovery: f.mean_in, p_value: f.p, created_at: nowIso,
      });
      newWatch++;
      notes.push(`watch ${f.symbol} ${f.side} ${f.field}=${f.bucket} ` +
                 `(${f.n_in} trades, ${f.mean_in.toFixed(2)}R vs ${f.mean_out.toFixed(2)}R, ` +
                 `p=${f.p.toExponential(1)}, ${f.kind ?? "unlabelled"})`);
    }

    // ── 4. the counterparty checks ─────────────────────────────────
    // Spike rate while holding each side against spike rate while flat. A generator
    // that takes no notice of your positions gives the same rate in all three. Shadow
    // trades are the flat measurement: no real trade can provide it.
    const rate = (rows: Trade[]) => {
      const v = rows.map(t => {
        const m = Number(t.minutes_open), s = Number(t.spikes_during);
        return (isFinite(m) && m > 0 && isFinite(s)) ? s / m : NaN;
      }).filter(isFinite);
      return v.length >= 10 ? mean(v) : null;
    };
    const fmt = (x: number | null) => x === null ? "n/a" : x.toFixed(4);
    const sellRate = rate(T.filter(t => String(t.side).toUpperCase() === "SELL"));
    const buyRate  = rate(T.filter(t => String(t.side).toUpperCase() === "BUY"));
    const flatRate = rate(S);

    // Stop-side slippage: how often the fill was worse than the stop that stood, and by
    // how much. Entry-side slippage needs the requested price, which only the EA that
    // sent the order knows; it stays null until that is reported.
    const stops = T.filter(t => String(t.close_reason ?? "").includes("stop") &&
                                isFinite(Number(t.gap_past_stop)));
    const bad  = stops.filter(t => Number(t.gap_past_stop) > 0).length;
    const good = stops.filter(t => Number(t.gap_past_stop) < 0).length;
    const gapMean = stops.length > 0 ? mean(stops.map(t => Number(t.gap_past_stop))) : null;
    const entrySlip = T.filter(t => isFinite(Number(t.requested_price)) &&
                                    isFinite(Number(t.fill_price))).length;

    const summary =
      `reviewed ${T.length} trades and ${S.length} shadow trades, ${checked} buckets checked; ` +
      `${newWatch} new watch, ${promoted} promoted, ${dropped} dropped, ` +
      `${confirmed} confirmed, ${expired} expired. ` +
      `spikes/min holding SELL ${fmt(sellRate)}, BUY ${fmt(buyRate)}, flat ${fmt(flatRate)}. ` +
      `stop fills worse than the stop ${bad}, better ${good}` +
      (gapMean === null ? "" : `, mean gap ${gapMean.toFixed(3)} price units`) +
      (entrySlip === 0 ? "; entry slippage not reported by the EA" : `; entry slippage on ${entrySlip} trades`);

    if (!dry) await sb.from("review_log").insert({
      ran_at: nowIso, trades_reviewed: T.length, new_watch: newWatch,
      promoted, confirmed, expired, summary,
      detail: { checked, dropped, notes, findings,
                spikes_per_min: { sell: sellRate, buy: buyRate, flat: flatRate },
                stop_slippage: { worse: bad, better: good, mean_gap: gapMean } },
    });

    return new Response(summary + "\n" + notes.map(n => "  " + n).join("\n") + "\n",
                        { status: 200, headers: TEXT });
  } catch (e) {
    return new Response(`ERR ${e}\n`, { status: 500, headers: TEXT });
  }
});
