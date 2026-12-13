// Calls the timi-analysis Edge Function through the Supabase client, so the
// project URL and key are not duplicated here. No Deriv token ever reaches
// this file - the function holds it server-side and returns numbers only.
import { useCallback, useRef, useState } from "react";
import { supabase } from "../lib/supabase";

export default function useAnalysis() {
  const [data, setData]       = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError]     = useState("");
  const seq = useRef(0);

  const run = useCallback(async (symbol, opts = {}) => {
    const { granularity = 60, horizon = 10, spread = 2 } = opts;
    const mine = ++seq.current;                 // drop replies from superseded calls
    setLoading(true); setError("");
    try {
      const { data: j, error: e } = await supabase.functions.invoke("timi-analysis", {
        body: { symbol, granularity, horizon, spread },
      });
      if (mine !== seq.current) return null;
      if (e) throw e;
      if (j?.error) throw new Error(j.error);
      setData(j);
      return j;
    } catch (err) {
      if (mine === seq.current) setError(String(err?.message || err));
      return null;
    } finally {
      if (mine === seq.current) setLoading(false);
    }
  }, []);

  return { data, loading, error, run };
}
