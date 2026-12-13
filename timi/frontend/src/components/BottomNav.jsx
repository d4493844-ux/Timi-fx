import { c, s, t, r } from "../lib/theme";

const tabs = [
  { id:"dashboard", label:"Dash" },
  { id:"trades",    label:"Trades" },
  { id:"signals",   label:"Signals" },
  { id:"analysis",  label:"Analysis" },
  { id:"news",      label:"News" },
  { id:"ai",        label:"AI" },
  { id:"remote",    label:"Remote" },
  { id:"growth",    label:"Growth" },
  { id:"settings",  label:"Settings" },
];

export default function BottomNav({ page, setPage }) {
  return (
    <nav style={{ position:"fixed", bottom:0, left:0, right:0, zIndex:100,
                  background:"rgba(11,20,34,0.88)", backdropFilter:"blur(16px)",
                  borderTop:`1px solid ${c.line}`, display:"flex",
                  overflowX:"auto", scrollbarWidth:"none",
                  paddingBottom:"env(safe-area-inset-bottom,0px)" }}>
      {tabs.map(tab => {
        const on = page === tab.id;
        return (
          <button key={tab.id} onClick={() => setPage(tab.id)}
            style={{ flex:"1 0 auto", minWidth:72, padding:`${s[3]}px ${s[2]}px`,
                     background:"none", border:"none", cursor:"pointer",
                     position:"relative", transition:"color .15s",
                     fontFamily:t.ui, fontSize:11,
                     fontWeight: on ? 650 : 500,
                     color: on ? c.accent : c.faint }}>
            {tab.label}
            <span style={{ position:"absolute", left:"50%", transform:"translateX(-50%)",
                           bottom:6, width: on ? 16 : 0, height:2, borderRadius:r.pill,
                           background:c.accent, transition:"width .18s" }} />
          </button>
        );
      })}
    </nav>
  );
}
