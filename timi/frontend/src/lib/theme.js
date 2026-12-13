// TIMI design tokens.
//
// One scale for space, one for type, one for colour. Components import from
// here instead of inlining hex and pixel values, so a change lands everywhere
// at once and the twelve screens stop drifting apart.
//
// The look: layered dark surfaces rather than outlined boxes, depth from
// elevation and not from borders, one accent used sparingly so it still means
// something, and mono reserved for numbers where column alignment matters.

export const c = {
  // surfaces, lightest on top
  bg:        "#060B14",
  surface:   "#0B1422",
  raised:    "#101C2E",
  hover:     "#15253B",
  line:      "rgba(140,180,220,0.10)",
  lineStrong:"rgba(140,180,220,0.20)",

  // text
  text:      "#E6EEF8",
  muted:     "#8FA6BF",
  faint:     "#5A7391",

  // one accent
  accent:    "#2DD4BF",
  accentDim: "rgba(45,212,191,0.12)",
  accentLine:"rgba(45,212,191,0.35)",

  // state, desaturated so a screen of numbers is not a christmas tree
  up:        "#4ADE80",
  down:      "#F87171",
  warn:      "#FBBF24",
  upDim:     "rgba(74,222,128,0.12)",
  downDim:   "rgba(248,113,113,0.12)",
};

export const s = { 0:0, 1:4, 2:8, 3:12, 4:16, 5:24, 6:32, 7:48 };

export const t = {
  ui:    "'Inter','SF Pro Text',-apple-system,BlinkMacSystemFont,'Segoe UI',system-ui,sans-serif",
  mono:  "'JetBrains Mono','SF Mono','Share Tech Mono',ui-monospace,monospace",
  h1:    { fontSize:22, fontWeight:650, letterSpacing:"-0.02em", lineHeight:1.2 },
  h2:    { fontSize:15, fontWeight:600, letterSpacing:"-0.01em", lineHeight:1.3 },
  label: { fontSize:10, fontWeight:600, letterSpacing:"0.09em", textTransform:"uppercase" },
  body:  { fontSize:13, fontWeight:450, lineHeight:1.5 },
  small: { fontSize:11, fontWeight:450, lineHeight:1.45 },
  num:   { fontSize:13, fontWeight:500, fontVariantNumeric:"tabular-nums" },
};

export const r = { sm:8, md:12, lg:16, pill:999 };

export const shadow = {
  card: "0 1px 2px rgba(0,0,0,0.4), 0 8px 24px -12px rgba(0,0,0,0.6)",
  pop:  "0 4px 12px rgba(0,0,0,0.5), 0 24px 48px -16px rgba(0,0,0,0.7)",
};
