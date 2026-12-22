// Turning an EA payload into a table row.
//
// Kept separate from the endpoint so it can be tested against the exact JSON the EA
// sends. A field the table has gets its own column; anything else is folded into
// extra, so a new field in the EA needs no schema change.
export const COND_COLS: ReadonlySet<string> = new Set([
  "position_id","signal_id","symbol","side","lot","stop_price","target_price",
  "planned_risk_usd","is_demo","timi_version","exitmgr_version","sizing_rule",
  "ticks_since_spike","secs_since_spike","last_spike_size","spike_median_20",
  "spike_p90_20","spikes_last_30min","grind_speed_ratio","dist_below_1h_high",
  "spread_at_entry","requested_price","fill_price","signal_to_fill_secs",
  "confidence","regime","brain_fingerprint","losses_in_row_before",
  "trades_last_hour","other_open_positions","size_decided_by",
  "hour_utc","weekday","mins_to_swap",
  "mae_r","mae_usd","mae_min","mfe_r","mfe_usd","mfe_min",
  "spikes_during","first_spike_min","exitmgr_took_over","stop_moves",
  "close_reason","stop_at_close","close_price","gap_past_stop","closed_by",
  "result_usd","result_r","swap","commission","minutes_open",
  "shadow_key","closed_at",
]);

export function condRow(body: Record<string, unknown>): Record<string, unknown> {
  const row: Record<string, unknown> = {};
  const extra: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(body)) {
    if (k === "action" || k === "key") continue;
    if (k === "extra" && v && typeof v === "object") Object.assign(extra, v);
    else if (COND_COLS.has(k)) row[k] = v;
    else extra[k] = v;
  }
  // -1 is the EA's "no spike happened", which is not a duration. Stored as null so an
  // average over the column is not dragged down by a sentinel that means "none".
  if (row.first_spike_min === -1) row.first_spike_min = null;
  if (row.secs_since_spike === -1) row.secs_since_spike = null;
  if (Object.keys(extra).length > 0) row.extra = extra;
  return row;
}
