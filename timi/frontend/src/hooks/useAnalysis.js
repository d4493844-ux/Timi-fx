// Calls the timi-analysis Edge Function through the Supabase client, so the
// project URL and key are not duplicated here. No Deriv token reaches this
// file: the function holds it server-side and returns numbers only.
import { useCallback, useRef, useState } from "react";
import { supabase } from "../lib/supabase";

function readable(e) {
  const m = String(e?.message || e || "");
  if (/Failed to send|Failed to fetch|NetworkError/i.test(m))
    return "Could not reach timi-analysis. Deploy it from the Supabase dashboard, then try again.";
  if (/non-2xx|FunctionsHttpError/i.test(m))
    return "timi-analysis returned an error. Check its logs in the Supabase dashboard.";
  return m || "Unknown error";
}

export default function useAnalysis() {
  const [data, setData]       = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError]     = useState("");
  const seq = useRef(0);

  const run = useCallback(async (symbol, opts = {}) => {
    const { granularity = 60, horizon = 10, spread = 2 } = opts;
    const mine = ++seq.current;              // ignore replies from superseded calls
    setLoading(true); setError("");
    try {
      const { data: j, error: e } = await supabase.functions.invoke("timi-analysis", {
        body: { symbol, granularity, horizon, spread },
      });
      if (mine !== seq.current) return null;
      if (e) throw e;
      if (j?.error) throw new Error(j.error);
      if (!j || typeof j !== "object") throw new Error("empty response");
      setData(j);
      return j;
    } catch (err) {
      if (mine === seq.current) { setError(readable(err)); setData(null); }
      return null;
    } finally {
      if (mine === seq.current) setLoading(false);
    }
  }, []);

  return { data, loading, error, run };
}
