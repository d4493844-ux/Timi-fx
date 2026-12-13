// Shared primitives. Every screen can move onto these one at a time; nothing
// breaks while some still use their own styles.
import { c, s, t, r, shadow } from "../lib/theme";

export function Screen({ title, subtitle, right, children }) {
  return (
    <div style={{ minHeight:"100vh", background:c.bg, fontFamily:t.ui, color:c.text,
                  padding:`${s[5]}px ${s[4]}px ${s[7] + 44}px` }}>
      <header style={{ display:"flex", alignItems:"flex-start", justifyContent:"space-between",
                       gap:s[3], marginBottom:s[5] }}>
        <div>
          <h1 style={{ ...t.h1, margin:0, color:c.text }}>{title}</h1>
          {subtitle && <div style={{ ...t.small, color:c.faint, marginTop:s[1] }}>{subtitle}</div>}
        </div>
        {right}
      </header>
      {children}
    </div>
  );
}

export function Card({ title, action, children, tone }) {
  const edge = tone === "up" ? c.up : tone === "down" ? c.down : null;
  return (
    <section style={{ background:c.surface, borderRadius:r.lg, boxShadow:shadow.card,
                      border:`1px solid ${c.line}`, marginBottom:s[3], overflow:"hidden",
                      borderLeft: edge ? `2px solid ${edge}` : `1px solid ${c.line}` }}>
      {(title || action) && (
        <div style={{ display:"flex", alignItems:"center", justifyContent:"space-between",
                      padding:`${s[3]}px ${s[4]}px`, borderBottom:`1px solid ${c.line}` }}>
          <span style={{ ...t.label, color:c.muted }}>{title}</span>
          {action}
        </div>
      )}
      <div style={{ padding:`${s[3]}px ${s[4]}px ${s[4]}px` }}>{children}</div>
    </section>
  );
}

export function Row({ label, value, tone, mono = true }) {
  const col = tone === "up" ? c.up : tone === "down" ? c.down
            : tone === "warn" ? c.warn : tone === "muted" ? c.muted : c.text;
  return (
    <div style={{ display:"flex", alignItems:"baseline", justifyContent:"space-between",
                  gap:s[4], padding:`${s[2]}px 0` }}>
      <span style={{ ...t.small, color:c.faint }}>{label}</span>
      <span style={{ ...(mono ? t.num : t.body), fontFamily: mono ? t.mono : t.ui,
                     color:col, textAlign:"right" }}>{value}</span>
    </div>
  );
}

export function Stat({ label, value, sub, tone }) {
  const col = tone === "up" ? c.up : tone === "down" ? c.down : c.text;
  return (
    <div style={{ background:c.raised, borderRadius:r.md, padding:`${s[3]}px ${s[3]}px`,
                  border:`1px solid ${c.line}`, flex:"1 1 0", minWidth:0 }}>
      <div style={{ ...t.label, color:c.faint, marginBottom:s[1] }}>{label}</div>
      <div style={{ fontFamily:t.mono, fontSize:17, fontWeight:600, color:col,
                    fontVariantNumeric:"tabular-nums", whiteSpace:"nowrap",
                    overflow:"hidden", textOverflow:"ellipsis" }}>{value}</div>
      {sub && <div style={{ ...t.small, color:c.faint, marginTop:2 }}>{sub}</div>}
    </div>
  );
}

export function Badge({ children, tone }) {
  const map = { up:[c.up,c.upDim], down:[c.down,c.downDim], accent:[c.accent,c.accentDim] };
  const [fg,bg] = map[tone] || [c.muted,"rgba(143,166,191,0.10)"];
  return (
    <span style={{ ...t.label, color:fg, background:bg, borderRadius:r.pill,
                   padding:`3px ${s[2]}px`, whiteSpace:"nowrap" }}>{children}</span>
  );
}

export function Select({ value, onChange, options, flex }) {
  return (
    <select value={value} onChange={onChange}
      style={{ ...t.body, fontFamily:t.ui, background:c.raised, color:c.text,
               border:`1px solid ${c.lineStrong}`, borderRadius:r.sm,
               padding:`${s[2]}px ${s[3]}px`, flex: flex || "0 0 auto", outline:"none",
               appearance:"none", cursor:"pointer" }}>
      {options.map(o => <option key={o.v ?? o} value={o.v ?? o}>{o.l ?? o}</option>)}
    </select>
  );
}

export function Button({ children, onClick, disabled, kind = "primary" }) {
  const primary = kind === "primary";
  return (
    <button onClick={onClick} disabled={disabled}
      style={{ ...t.body, fontWeight:600, fontFamily:t.ui,
               background: disabled ? c.raised : primary ? c.accent : "transparent",
               color: disabled ? c.faint : primary ? "#04221E" : c.accent,
               border:`1px solid ${disabled ? c.line : primary ? c.accent : c.accentLine}`,
               borderRadius:r.sm, padding:`${s[2]}px ${s[4]}px`,
               cursor: disabled ? "default" : "pointer", transition:"all .15s", whiteSpace:"nowrap" }}>
      {children}
    </button>
  );
}

export function Empty({ children }) {
  return <div style={{ ...t.small, color:c.faint, textAlign:"center",
                       padding:`${s[6]}px 0` }}>{children}</div>;
}

export function Note({ children, tone }) {
  const col = tone === "down" ? c.down : c.faint;
  const bg  = tone === "down" ? c.downDim : "transparent";
  return (
    <div style={{ ...t.small, color:col, background:bg, borderRadius:r.sm,
                  padding: tone ? `${s[2]}px ${s[3]}px` : 0, marginTop:s[3], lineHeight:1.55 }}>
      {children}
    </div>
  );
}
