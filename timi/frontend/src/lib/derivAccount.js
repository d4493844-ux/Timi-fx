// Authenticated Deriv operations, via the timi-account Edge Function.
//
// Nothing in this file holds a credential. balance, buy, sell and portfolio go
// to the server, which owns the token and the pre-authenticated socket. Ticks,
// candles and proposals need no token on Deriv and stay in useDerivWS.
import { supabase } from "./supabase";

async function call(body) {
  const { data, error } = await supabase.functions.invoke("timi-account", {
    body,
    headers: body.op === "buy" || body.op === "sell"
      ? { "x-timi-key": process.env.REACT_APP_TIMI_TRADE_KEY || "" }
      : undefined,
  });
  if (error) throw new Error(error.message || String(error));
  if (data?.error) throw new Error(data.error);
  return data;
}

export const getBalance   = ()   => call({ op: "balance" });
export const getPortfolio = ()   => call({ op: "portfolio" });
export const sellContract = (id) => call({ op: "sell", contract_id: id });

export const buyContract = ({ symbol, contract_type, stake, duration = 5,
                              duration_unit = "m", barrier }) =>
  call({ op: "buy", symbol, contract_type, stake, duration, duration_unit, barrier });

// True when the function is reachable and a token is configured. Used to decide
// whether to show the secure path or fall back.
export async function accountReady() {
  try { const r = await getBalance(); return { ok: true, demo: r.demo, balance: r.balance }; }
  catch (e) { return { ok: false, error: String(e.message || e) }; }
}
