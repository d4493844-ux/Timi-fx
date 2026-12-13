# Moving the twelve components off the browser-side token

## What actually had to change

The twelve components do not each need rewriting. They receive their data as
props spread from one hook:

    <PageComponent {...derivData} {...ai} />

`useDerivWS` returns 26 keys and every component reads from those. So the
architecture fix is one hook, not twelve components.

And the fix inside that hook is narrower still. On Deriv:

| call            | needs the token? | where it should run |
|-----------------|------------------|---------------------|
| `ticks`         | no               | browser (unchanged) |
| `ticks_history` | no               | browser (unchanged) |
| `proposal`      | no               | browser (unchanged) |
| `balance`       | **yes**          | server               |
| `buy`           | **yes**          | server               |
| `sell`          | **yes**          | server               |
| `portfolio`     | **yes**          | server               |

The live chart does not get slower, because the thing making it live never
needed a credential.

## Why moving only the PAT is not enough

`connectAccount` sends the PAT to Deriv's REST API and receives a
**pre-authenticated WebSocket URL**. That URL can trade on its own. Handing the
browser the OTP URL instead of the PAT is handing it the account with extra
steps. So the authenticated socket is created, used and discarded inside
`timi-account`, and the browser only ever receives results.

## Wiring it in, reversibly

Three call sites in `useDerivWS.js` change. Each keeps the old path behind a
flag so a bad night is one edit away from the old behaviour.

At the top of the hook, after the other imports:

```js
import { getBalance, buyContract, sellContract, getPortfolio } from "../lib/derivAccount";
const SECURE_ACCOUNT = true;   // false restores the old browser-side socket
```

**1. Balance.** In `connectAccount`, replace the authenticated subscribe:

```js
// was: ws.send(JSON.stringify({ balance: 1, subscribe: 1 }));
if (SECURE_ACCOUNT) {
  const poll = async () => {
    try { const r = await getBalance(); setBalance(r.balance); } catch (e) { /* keep last */ }
  };
  poll();
  const id = setInterval(poll, 15000);
  balancePollers.current[account.id] = id;
} else {
  ws.send(JSON.stringify({ balance: 1, subscribe: 1 }));
}
```

Add `const balancePollers = useRef({});` beside the other refs, and clear the
interval wherever the socket is closed.

**2. Buy.** At line ~1017, where the proposal reply triggers the purchase:

```js
if (SECURE_ACCOUNT) {
  buyContract({ symbol: d.echo_req?.symbol, contract_type: d.echo_req?.contract_type,
                stake: d.proposal.ask_price, duration: risk.duration, duration_unit: "m" })
    .then(r => { /* r.bought.contract_id */ })
    .catch(e => setTimiStatus("Trade refused: " + e.message));
} else {
  ws.send(JSON.stringify({ buy: d.proposal.id, price: d.proposal.ask_price }));
}
```

**3. Sell.** At lines 552 and 557:

```js
if (SECURE_ACCOUNT) sellContract(contractId).catch(e => console.error("sell", e));
else Object.keys(wsConnections.current).forEach(id => sendTo(id, { sell: contractId, price: 0 }));
```

## Before this is safe for real money

- `TIMI_TRADE_KEY` set as a function secret, and the same value in
  `REACT_APP_TIMI_TRADE_KEY`. Without it the anon key alone can place trades.
- `TIMI_MAX_STAKE` set. It caps every trade server-side whatever the caller asks.
- RLS on `bot_config` so the anon role cannot read `token` at all. Until that is
  done the old exposure is still live even with the new path in use.

```sql
alter table bot_config enable row level security;
-- no policy for anon = anon reads nothing; the service role bypasses RLS.
```

Do that last check with the site open: if the UI still works after RLS is on,
nothing in the browser was relying on reading the token.
