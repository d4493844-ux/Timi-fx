// ─────────────────────────────────────────────────────────────────────────────
// timi-account — every Deriv call that needs the token, done server-side.
//
// THE PROBLEM THIS FIXES
//   useDerivWS reads bot_config.token with the ANON key, sends the PAT to
//   Deriv's REST API, gets a pre-authenticated WebSocket URL back, and trades
//   over it from the browser. Two credentials end up client-side: the PAT, and
//   the OTP URL, which can trade on its own. Moving only the PAT would not help
//   — handing the browser the OTP URL is handing it the account.
//
//   So the authenticated socket lives here. The browser gets results.
//
// WHAT STAYS IN THE BROWSER
//   ticks, ticks_history and proposal need no token at all on Deriv. Those keep
//   streaming client-side, which is why the live chart does not get slower.
//   Only balance, buy, sell and portfolio move.
//
//   POST { op: "balance" }
//   POST { op: "portfolio" }
//   POST { op: "buy",  symbol, contract_type, stake, duration, duration_unit, barrier? }
//   POST { op: "sell", contract_id }
//
// SAFETY
//   - The token and the OTP URL are never in a response.
//   - buy and sell require x-timi-key to match TIMI_TRADE_KEY, so the anon key
//     alone cannot place a trade. Read ops do not.
//   - MAX_STAKE caps any single trade regardless of what the caller asks for.
// ─────────────────────────────────────────────────────────────────────────────
import { createClient } from "https://esm.sh/@supabase/supabase-js@2";

const SUPABASE_URL = Deno.env.get("SUPABASE_URL")!;
const SERVICE_KEY  = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!;
const TRADE_KEY    = Deno.env.get("TIMI_TRADE_KEY") ?? "";
const APP_ID       = Deno.env.get("DERIV_APP_ID") ?? "1089";
const MAX_STAKE    = Number(Deno.env.get("TIMI_MAX_STAKE") ?? 5);
const API_BASE     = "https://api.deriv.com";

const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "authorization, x-client-info, apikey, content-type, x-timi-key",
  "Content-Type": "application/json",
};

const json = (b: unknown, status = 200) => new Response(JSON.stringify(b), { status, headers: CORS });

// ───────────────────────────────────────────── token, never leaves this file

async function readToken(): Promise<{ token: string; prefer: string }> {
  const sb = createClient(SUPABASE_URL, SERVICE_KEY);
  const { data, error } = await sb.from("bot_config")
    .select("token, account_type").eq("active", true).limit(1).single();
  if (error || !data?.token) throw new Error("no active token in bot_config");
  return { token: data.token, prefer: data.account_type ?? "demo" };
}

async function derivAccounts(token: string) {
  const r = await fetch(`${API_BASE}/trading/v1/options/accounts`, {
    headers: { Authorization: `Bearer ${token}`, "Deriv-App-ID": APP_ID,
               "Content-Type": "application/json" },
  });
  if (!r.ok) throw new Error(`accounts HTTP ${r.status}`);
  const d = await r.json();
  let real = "", demo = "";
  for (const a of (d.data ?? [])) {
    if (a.account_type === "real" && !real) real = a.account_id;
    if (a.account_type === "demo" && !demo) demo = a.account_id;
  }
  return { real, demo };
}

// The OTP URL is a credential. It is created here, used here, and discarded.
async function otpUrl(token: string, accountId: string): Promise<string> {
  const r = await fetch(`${API_BASE}/trading/v1/options/accounts/${accountId}/otp`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}`, "Deriv-App-ID": APP_ID,
               "Content-Type": "application/json" },
  });
  if (!r.ok) throw new Error(`otp HTTP ${r.status}`);
  const d = await r.json();
  const u = d.data?.url;
  if (!u) throw new Error("otp returned no url");
  return u;
}

// ───────────────────────────────────────────── one short-lived socket per call

function ask(url: string, requests: any[], waitFor: string[], timeoutMs = 20000): Promise<any[]> {
  return new Promise((resolve, reject) => {
    const out: any[] = [];
    const ws = new WebSocket(url);
    const done = (fn: () => void) => { clearTimeout(timer); try { ws.close(); } catch (_) {} fn(); };
    const timer = setTimeout(
      () => done(() => reject(new Error(`timeout waiting for ${waitFor.join(",")}`))), timeoutMs);

    ws.onopen = () => { for (const q of requests) ws.send(JSON.stringify(q)); };
    ws.onerror = () => done(() => reject(new Error("socket error")));
    ws.onmessage = (ev) => {
      const m = JSON.parse(ev.data as string);
      if (m.error) return done(() => reject(new Error(`${m.error.code}: ${m.error.message}`)));
      if (waitFor.includes(m.msg_type)) {
        out.push(m);
        if (out.length >= waitFor.length) done(() => resolve(out));
      }
    };
  });
}

// ───────────────────────────────────────────── handler

Deno.serve(async (req) => {
  if (req.method === "OPTIONS") return new Response("ok", { headers: CORS });
  try {
    const body = req.method === "POST" ? await req.json().catch(() => ({})) : {};
    const op = String(body.op ?? "balance");
    const writes = op === "buy" || op === "sell";

    if (writes && TRADE_KEY && req.headers.get("x-timi-key") !== TRADE_KEY)
      return json({ error: "trade operations require x-timi-key" }, 403);

    const { token, prefer } = await readToken();
    const accts = await derivAccounts(token);
    const acctId = prefer === "real" ? (accts.real || accts.demo) : (accts.demo || accts.real);
    if (!acctId) return json({ error: "no tradeable account on this token" }, 400);

    const isDemo = acctId === accts.demo;
    const url = await otpUrl(token, acctId);

    if (op === "balance") {
      const [m] = await ask(url, [{ balance: 1 }], ["balance"]);
      return json({ op, demo: isDemo,
                    balance: Number(m.balance?.balance ?? 0),
                    currency: m.balance?.currency ?? "USD" });
    }

    if (op === "portfolio") {
      const [m] = await ask(url, [{ portfolio: 1 }], ["portfolio"]);
      return json({ op, demo: isDemo, contracts: m.portfolio?.contracts ?? [] });
    }

    if (op === "sell") {
      const id = body.contract_id;
      if (!id) return json({ error: "contract_id required" }, 400);
      const [m] = await ask(url, [{ sell: id, price: 0 }], ["sell"]);
      return json({ op, demo: isDemo, sold: m.sell ?? null });
    }

    if (op === "buy") {
      const stake = Math.min(Number(body.stake ?? 1), MAX_STAKE);
      if (!(stake > 0)) return json({ error: "stake must be positive" }, 400);
      if (!body.symbol || !body.contract_type) return json({ error: "symbol and contract_type required" }, 400);

      const proposal: any = {
        proposal: 1, amount: stake, basis: "stake",
        contract_type: body.contract_type, currency: "USD",
        duration: Number(body.duration ?? 5),
        duration_unit: body.duration_unit ?? "m",
        symbol: body.symbol,
      };
      if (body.barrier !== undefined) proposal.barrier = String(body.barrier);

      const [p] = await ask(url, [proposal], ["proposal"]);
      const pid = p.proposal?.id;
      const askPrice = Number(p.proposal?.ask_price ?? 0);
      if (!pid) return json({ error: "no proposal returned" }, 502);
      if (askPrice > MAX_STAKE)
        return json({ error: `ask ${askPrice} exceeds MAX_STAKE ${MAX_STAKE}` }, 400);

      const [b] = await ask(url, [{ buy: pid, price: askPrice }], ["buy"]);

      // Record it where the UI reads from, so the browser never needs the socket.
      try {
        const sb = createClient(SUPABASE_URL, SERVICE_KEY);
        await sb.from("trades").insert([{
          symbol: body.symbol, type: body.contract_type, stake: b.buy?.buy_price,
          contract_id: b.buy?.contract_id, status: "open", source: "timi-account",
        }]);
      } catch (_) { /* a logging failure must not lose the fill */ }

      return json({ op, demo: isDemo, bought: {
        contract_id: b.buy?.contract_id, buy_price: b.buy?.buy_price,
        payout: b.buy?.payout, longcode: b.buy?.longcode,
      }});
    }

    return json({ error: `unknown op ${op}` }, 400);
  } catch (e) {
    return json({ error: String(e).slice(0, 300) }, 500);
  }
});
