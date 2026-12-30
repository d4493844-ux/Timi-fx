//+------------------------------------------------------------------+
//|  TIMI_v27.mq5                                                    |
//|  Executes signals with hard risk limits and a full audit log.    |
//|                                                                  |
//|  WHAT THIS IS FOR                                                |
//|  Every price strategy measured on these symbols returns minus    |
//|  the spread. So this EA is not built to find an edge; it is      |
//|  built to execute a defined signal without blowing up, and to    |
//|  record enough that the result can be measured afterwards        |
//|  against that expectation.                                       |
//|                                                                  |
//|  It refuses rather than improvises: if the spread is wider than  |
//|  allowed, if the daily loss cap is hit, if even the minimum lot  |
//|  would lose too much of the balance, it does nothing and says    |
//|  why in the log.                                                 |
//|                                                                  |
//|  RUN IT ON A DEMO ACCOUNT FIRST, AND IN THE STRATEGY TESTER      |
//|  BEFORE THAT. It has not been compiled by its author.            |
//|                                                                  |
//|  THE FEED KEY IS NOT IN THIS FILE. This copy lives in a public     |
//|  repository, so InpFeedKey is empty here. Type the key into the    |
//|  Inputs tab once when you attach the EA; MT5 keeps it per chart.   |
//|                                                                  |
//|  v27: v26.01 renamed. Same build.                                    |
//|                                                                      |
//|  v26.01: the selective take profit sets the filling mode before it   |
//|  closes, as every other close here does, and no longer switches off  |
//|  with InpHalfwayLog - they are two features, not one.                |
//|                                                                      |
//|  v26: selective take profit. A Boom 500 SELL that reaches halfway    |
//|  to TP is closed there when its entry fill moved less than 0.011;    |
//|  every other trade runs to TP as before. A "seltp" line is logged.   |
//|                                                                      |
//|  v25: the halfway snapshot.                                          |
//|                                                                       |
//|  The first time a trade is halfway to its take profit, TIMI writes   |
//|  one "halfway" line to timi_trades.csv with everything it can see at  |
//|  that tick: minutes taken, signal confidence and size, spikes against |
//|  it since entry and the biggest one, seconds since the last spike,    |
//|  short against long tick volatility, the grind, the spread, the hour, |
//|  and the Guard's half-life and survival readings. Close lines now     |
//|  carry the position id, so each halfway line joins its result.        |
//|  On Dec 27-29 nothing that was logged separated the trades that went |
//|  on to take profit from the ones that turned, so the selective profit |
//|  take is set from these lines once there are enough of them.         |
//|  Nothing about entries, sizing, stops or the clock changed.          |
//|                                                                       |
//|  v24: small accounts trade again.                                     |
//|                                                                       |
//|  v22 and v23 sized every Boom trade on a 20 price unit spike and     |
//|  skipped the trade whenever 0.5% of equity bought less than the       |
//|  broker's minimum lot. On Boom 500 the minimum is 0.20 lots, so the   |
//|  minimum lot already loses about $4 on a 20 unit spike, and 0.5% of   |
//|  equity only reaches $4 at $800. Every account below that skipped     |
//|  every Boom signal with "sizing_skip ... below min".                  |
//|                                                                       |
//|  Now, when the risk % sizes below the minimum lot, the EA opens the   |
//|  minimum lot instead, as long as that lot's worst loss (sized on the  |
//|  same big spike) is no more than InpMinLotMaxLossPct of equity. Only  |
//|  a trade that fails that test is skipped, and the log says how much   |
//|  equity it would have needed. Accounts big enough for the normal      |
//|  sizing are not affected at all: their lots are worked out exactly    |
//|  as in v23.                                                           |
//|                                                                       |
//|  The margin guard also moved from half of free margin to              |
//|  InpMaxMarginPct of it, and it now writes a log line instead of       |
//|  refusing silently.                                                   |
//|                                                                       |
//|  v22: size for a BIG spike, not an average one.                      |
//|                                                                       |
//|  v20 sized on the median of the last 20 spikes. When recent spikes     |
//|  happened to be small the median fell, the lot grew, and the next big  |
//|  one cost far more than the plan: 4.27 lots met a 21.4 unit spike and  |
//|  lost $91 against a $31 plan.                                          |
//|                                                                       |
//|  Now the sizing distance is the 90th percentile of the last 20 spikes, |
//|  floored at 20 price units, so a quiet stretch cannot shrink it. The   |
//|  same $31 plan opens about 1.5 lots and that 21 unit spike costs about |
//|  $32. Wins shrink in the same proportion; losses stay near plan.       |
//|                                                                       |
//|  Everything is in PRICE UNITS, not MT5 points. On Boom 500, which has  |
//|  three digits, one price unit is 1000 points - so a figure that is     |
//|  right in one unit is a thousand times wrong in the other. Conversion  |
//|  is always from the symbol's own SYMBOL_POINT, never assumed, and      |
//|  never from _Point, which is the chart's symbol and not this one.      |
//|                                                                       |
//|  Carried over from v21: the feed_blocked and skip_same_symbol log      |
//|  lines. The stop still belongs to TIMI_Exit.                           |
//+------------------------------------------------------------------+
#property copyright "TIMI"
#property version   "27.00"
#property strict

#include <Trade\Trade.mqh>
#include <Trade\PositionInfo.mqh>
#include <Trade\SymbolInfo.mqh>

//--- risk
input group              "Risk"
input double InpRiskPct          = 0.5;    // risk per trade, % of equity
input double InpDailyLossPct     = 3.0;    // stop trading for the day after this loss, %
input double InpMaxTotalLossPct  = 15.0;   // stop the EA entirely after this loss, %
input int    InpMaxPositions     = 2;      // concurrent positions across all symbols
input int    InpMaxSpreadPoints  = 0;      // 0 = use the measured median, else hard cap

//--- trade
input group              "Trade"
input int    InpStopPoints       = 0;      // 0 = ATR-based, else fixed points
input double InpATRMultSL        = 1.5;
input double InpRewardRatio      = 1.5;    // take profit as a multiple of the stop
input int    InpATRPeriod        = 14;
input int    InpMagic            = 110011;
input int    InpSlippagePoints   = 20;

//--- signals
input group              "Signals"
input string InpSignalFile       = "timi_signals.csv";  // in MQL5/Files
input int    InpSignalMaxAgeSec  = 120;    // ignore anything older than this
input bool   InpDryRun           = false;  // log what it would do, place nothing

//--- logging
input group              "Feed"
input bool   InpUseWeb           = true;   // fetch signals over WebRequest, not from the CSV
input string InpFeedUrl          = "https://pedbupgjxlcumidwoktc.supabase.co/functions/v1/timi-analysis";
input string InpFeedKey          = "";     // TIMI_TRADE_KEY - type it in the Inputs tab, it is kept out of the public repo
input int    InpPollSeconds      = 30;     // how often to ask
input bool   InpUseSignalStops   = true;   // use the signal's sl_pct and tp_pct, not ATR

input group              "Lot sizing"
input bool   InpSpikeFloor       = true;   // size against a big spike, not the raw stop
input int    InpSpikePercentile  = 90;     // which percentile of recent spikes counts as "big"
input double InpBigSpikeUnits    = 20.0;   // floor for the big spike, in PRICE UNITS (not points)
input int    InpSpikeSample      = 20;     // how many recent spikes to measure
input double InpSpikeMultSize    = 5.0;    // a tick move above this x the median move counts as a spike
input int    InpSpikeLookHours   = 6;      // hours of tick history read to find spikes
input double InpMaxLotsSpike     = 2.5;    // hard lot cap on Boom and Crash, 0 = off
input double InpMaxLotsOther     = 0.0;    // hard lot cap on every other symbol, 0 = off

input group              "Small accounts"
input double InpMinLotMaxLossPct = 50.0;   // below the minimum lot, still open it if its worst loss is at most this % of equity, 0 = skip as in v23
input double InpMaxMarginPct     = 90.0;   // refuse only when one trade needs more than this % of free margin (v23 used 50)

input group              "Phase-1 clock (stops belong to TIMI_Exit)"
input bool   InpClock            = true;   // close a trade that outlives its phase-1 clock
input int    InpMaxMins          = 5;      // fallback clock when the feed sends none (feed normally sends 4.9)
input bool   InpRespectExitMgr   = true;   // stand down on a trade once TXM_A_<id> exists
input double InpClockKeepR       = 0.25;   // at the clock age, keep the trade if profit is at least this many R
input int    InpHardMaxMins      = 30;     // absolute backstop, closes whatever the profit, 0 = off

input group              "Logging"
input string InpLogFile          = "timi_trades.csv";
input bool   InpHalfwayLog       = true;   // write one "halfway" line the first time a trade is halfway to its take profit
input double InpHalfwayShare     = 0.5;    // what counts as halfway, share of the way to the take profit

//--- Selective take profit: Boom 500 sells only
// Dec 20-29: of the Boom 500 sells that got halfway to TP, 41% of those whose entry
// fill moved less than 0.011 turned into a loss, against 20% of the rest. Set on
// Dec 20-26, it held on Dec 26-29 (caught 26 of 38 turners, cut 29 of 68 TP trades,
// about +$156 after the closing cost). Those trades are banked at halfway; the rest
// are left to run to TP.
input group              "Selective take profit"
input bool   InpSelTP            = true;   // bank a Boom 500 SELL at halfway when its entry fill moved less than the line
input double InpSelTPSlipU       = 0.011;  // the line: entry fill movement in price units (asked minus got on a sell)

//--- Condition log: the three things only this EA can know
input group              "Condition log"
input bool   InpCondLog          = true;   // report entry execution to trade_conditions
input string InpTimiVersion      = "v27";  // version label stamped on every row
input string InpSizingRule       = "p90_spike_floor20_cap2.5_minlot50"; // sizing rule in force

CTrade        trade;
CPositionInfo pos;
CSymbolInfo   sym;

datetime g_day        = 0;
double   g_dayStart   = 0;
double   g_runStart   = 0;
bool     g_halted     = false;
long     g_lastSignal = 0;
double   g_sigSL      = 0.0;   // stop as a fraction of entry, from the signal
double   g_sigTP      = 0.0;   // target as a fraction of entry, from the signal

// The exit plan carried by the signal currently being acted on. Set just before
// TryTrade, consumed by it, then cleared - same pattern as g_sigSL / g_sigTP.
double   g_sigBeR     = 0.0;
double   g_sigTrailR  = 0.0;
double   g_sigGapR    = 0.0;
double   g_sigMaxMin  = 0.0;
double   g_sigRiskM   = 1.0;
// Carried from the feed loop into TryTrade so the execution row can name the signal it
// came from. The exit manager logs the market at entry; these are the things only the
// EA that sent the order knows - which signal, and what it asked for against what it got.
string   g_sigId      = "";
double   g_sigConf    = 0.0;
long     g_sigRecvMsc = 0;     // when this signal line was read, for signal_to_fill_secs
string   g_sizeBy     = "normal";  // floor | cap | min_lot | normal, set by LotsFor
string   g_skipWhy    = "";        // why LotsFor returned 0, for the refuse line

// Per-position state, now one field: the phase-1 clock for each open trade. Entry, R,
// best price and stop state are all gone - TIMI_Exit owns those and keeping a
// second copy here is how the two would come to disagree.
ulong    g_stTicket[];
double   g_stMaxMin[];
double   g_stEntry[];      // needed to measure progress at the clock age
double   g_stRpts[];       // the ORIGINAL stop distance, so the gate is in R
double   g_stConf[];       // signal confidence at entry (-1 = not known, e.g. adopted)
double   g_stRiskM[];      // size the server authorised, 0 to 1
int      g_stHalf[];       // 1 once the halfway line is written
double   g_stSlip[];       // entry fill movement in price units, positive = filled worse (-999 = not known)

#define  STATE_FILE "timi_pos_state.csv"

//+------------------------------------------------------------------+
int OnInit()
  {
   trade.SetExpertMagicNumber(InpMagic);
   trade.SetDeviationInPoints(InpSlippagePoints);
   trade.SetAsyncMode(false);

   g_runStart = AccountInfoDouble(ACCOUNT_EQUITY);
   ResetDay();
   StateLoad();          // positions survive a terminal restart; their clocks must too

   if(!MQLInfoInteger(MQL_TESTER) && AccountInfoInteger(ACCOUNT_TRADE_MODE) == ACCOUNT_TRADE_MODE_REAL)
      Print("TIMI_v27: WARNING - this is a REAL account. Stop unless that is deliberate.");

   // Print every clock in play. If the writer ever stamps in the wrong one, this line is
   // where it shows up, instead of appearing as silent staleness.
   long srvOff = (long)TimeTradeServer() - (long)TimeGMT();
   LogLine("init,,,,,,,equity=" + DoubleToString(g_runStart, 2)
           + " server_offset_s=" + IntegerToString((int)srvOff));
   Print("TIMI_v27 ready. Equity ", g_runStart, ". Dry run: ", InpDryRun,
         ". Server clock is ", (srvOff >= 0 ? "+" : ""), srvOff / 3600.0,
         "h from GMT. Signal ages are measured against GMT.");
   if(MathAbs(srvOff) > 14 * 3600)
      Print("TIMI_v27: WARNING - server offset of ", srvOff / 3600.0,
            "h is not a real timezone. Check this machine's own clock.");
   if(InpUseWeb)
     {
      if(InpFeedKey == "")
         Print("TIMI_v27: WARNING - InpFeedKey is empty, the feed will answer 401. ",
               "Type the key in the Inputs tab.");
      EventSetTimer(InpPollSeconds < 5 ? 5 : InpPollSeconds);
      Print("TIMI_v27: polling ", InpFeedUrl, " every ",
            (InpPollSeconds < 5 ? 5 : InpPollSeconds), "s.");
     }
   return(INIT_SUCCEEDED);
  }

//+------------------------------------------------------------------+
//| Pull pending signals. One line each: id|symbol|side|sl|tp|hold|conf|
//| No JSON: the function hands back plain text precisely so that this |
//| parser cannot be the thing that breaks.                            |
//+------------------------------------------------------------------+
void OnTimer()
  {
   RollDay();
   // Also on the timer, so a symbol that stops ticking does not strand a position
   // whose clock has run out.
   if(InpClock) RunPhase1Clock();
   if(InpHalfwayLog || InpSelTP) RecordHalfway();
   if(g_halted || !InpUseWeb) return;
   if(!RiskOK()) { NoteFeedBlocked(); return; }

   string url = InpFeedUrl + "?action=signals";
   string hdr = "x-timi-key: " + InpFeedKey + "\r\n";
   char   post[], out[];
   string outHdr;
   ResetLastError();
   int code = WebRequest("GET", url, hdr, 10000, post, out, outHdr);
   if(code == -1)
     {
      int e = GetLastError();
      string why = (e == 4014)
         ? "URL NOT WHITELISTED - add " + InpFeedUrl
           + " under Tools, Options, Expert Advisors, Allow WebRequest for listed URL"
         : "WebRequest error " + IntegerToString(e);
      Print("TIMI_v27 FEED: ", why);
      LogLine("feed,,,,,,,webrequest_error_" + IntegerToString(e)
              + (e == 4014 ? "_URL_NOT_WHITELISTED" : ""));
      return;
     }
   if(code == 401)
     {
      Print("TIMI_v27 FEED: 401 unauthorized - InpFeedKey does not match the ",
            "TIMI_TRADE_KEY secret on the function. Key length here: ",
            StringLen(InpFeedKey));
      LogLine("feed,,,,,,,http_401_key_mismatch");
      return;
     }
   if(code != 200)
     {
      Print("TIMI_v27 FEED: HTTP ", code, " from ", InpFeedUrl);
      LogLine("feed,,,,,,,http_" + IntegerToString(code));
      return;
     }

   string body = CharArrayToString(out, 0, WHOLE_ARRAY, CP_UTF8);
   StringReplace(body, "\r", "");
   string rows[];
   int n = StringSplit(body, '\n', rows);

   // Print the poll result every time. A silent EA is indistinguishable from a dead one,
   // and that ambiguity cost an evening.
   int live = 0;
   for(int k = 0; k < n; k++) if(StringLen(rows[k]) >= 5) live++;
   if(live == 0)
      Print("TIMI_v27 FEED: ok, no pending signals");
   else
      Print("TIMI_v27 FEED: ", live, " signal(s) received");
   for(int i = 0; i < n; i++)
     {
      if(StringLen(rows[i]) < 5) continue;
      string f[];
      if(StringSplit(rows[i], '|', f) < 7) continue;

      string id   = f[0];
      string sym2 = f[1];
      string side = f[2];
      double slP  = StringToDouble(f[3]);
      double tpP  = StringToDouble(f[4]);

      // The exit plan, when the feed carries one. A seven-field line still works:
      // the fallbacks below are the compiled inputs, so an older feed is not a crash.
      int    nf   = ArraySize(f);
      // Read and logged so the feed stays readable from the Experts tab, but NOT acted
      // on: TIMI_Exit owns breakeven and trailing and has its own settings.
      double beR  = (nf > 7)  ? StringToDouble(f[7])  : 0.0;
      double trR  = (nf > 8)  ? StringToDouble(f[8])  : 0.0;
      double gpR  = (nf > 9)  ? StringToDouble(f[9])  : 0.0;
      double mxM  = (nf > 10) ? StringToDouble(f[10]) : (double)InpMaxMins;
      double rkM  = (nf > 11) ? StringToDouble(f[11]) : 1.0;
      string klass= (nf > 12) ? f[12] : "";
      // A size of zero is a DECISION, not a missing value: the server authorised the
      // forecast and declined it. Treating it as "invalid, use full size" would invert
      // the only safety-critical field on the line. Negative or oversized values are
      // the genuinely invalid cases and fall back to full size, capped.
      if(rkM == 0.0)
        {
         Print("TIMI_v27: ", sym2, " ", side, " skipped - server authorised size 0");
         char p0[], o0[]; string h0;
         WebRequest("POST", InpFeedUrl + "?action=consume&id=" + id, hdr, 10000, p0, o0, h0);
         continue;
        }
      if(rkM < 0.0 || rkM > 1.0) rkM = 1.0;         // never let the feed size UP

      if(HasPosition(sym2))
        {
         // Deliberately NOT consumed: if that position closes inside this signal's
         // window the signal can still be taken. It does expire if it does not, which
         // is why these show up as 'expired' server side rather than 'consumed'.
         Print("TIMI_v27: ", sym2, " ", side, " skipped, a position is already open");
         LogLine("skip_same_symbol," + sym2 + "," + side + ",,,,,id=" + id);
         continue;
        }
      Print("TIMI_v27: acting on ", sym2, " ", side,
            " sl_pct=", DoubleToString(slP, 5), " tp_pct=", DoubleToString(tpP, 5),
            " | be=", DoubleToString(beR, 2), "R trail=", DoubleToString(trR, 2),
            "R gap=", DoubleToString(gpR, 2), "R max=", DoubleToString(mxM, 1), "min size=",
            DoubleToString(rkM, 2), (klass == "" ? "" : " class=" + klass),
            InpDryRun ? "  [DRY RUN]" : "");
      g_sigSL = (InpUseSignalStops ? slP : 0.0);
      g_sigTP = (InpUseSignalStops ? tpP : 0.0);
      g_sigBeR = beR; g_sigTrailR = trR; g_sigGapR = gpR;
      g_sigMaxMin = mxM; g_sigRiskM = rkM;
      // Confidence is field 6 of the feed line and was never parsed into a local, so
      // it is read here with the same bounds guard the other optional fields use.
      g_sigId = id;
      g_sigConf = (nf > 6) ? StringToDouble(f[6]) : 0.0;
      g_sigRecvMsc = (long)GetMicrosecondCount() / 1000;
      TryTrade(sym2, side == "BUY" ? ORDER_TYPE_BUY : ORDER_TYPE_SELL);
      g_sigSL = 0.0; g_sigTP = 0.0;
      g_sigBeR = 0.0; g_sigTrailR = 0.0; g_sigGapR = 0.0;
      g_sigMaxMin = 0.0; g_sigRiskM = 1.0;
      g_sigId = ""; g_sigConf = 0.0; g_sigRecvMsc = 0;
      g_sizeBy = "normal";

      // Mark it done whether it traded or was refused, so a refused signal is not
      // retried every poll until it expires.
      char p2[], o2[];
      string h2;
      WebRequest("POST", InpFeedUrl + "?action=consume&id=" + id, hdr, 10000, p2, o2, h2);
     }
  }

void OnDeinit(const int reason)
  {
   EventKillTimer();
   LogLine("deinit,,,,,,,reason=" + IntegerToString(reason));
  }

//+------------------------------------------------------------------+
void OnTick()
  {
   RollDay();

   // The clock runs FIRST and is not behind RiskOK(). RiskOK() returns false once
   // OpenCount() >= InpMaxPositions, so anything placed after it would go dead exactly
   // when positions are open - the only time the clock matters. It also runs while
   // halted: a halt must stop new entries, never abandon live ones.
   if(InpClock) RunPhase1Clock();
   if(InpHalfwayLog || InpSelTP) RecordHalfway();

   if(g_halted) return;
   if(!RiskOK()) { NoteFeedBlocked(); return; }
   if(!InpUseWeb) ReadSignals();   // the CSV remains as a fallback feed
  }

//+------------------------------------------------------------------+
//| Day boundary and the two loss caps                               |
//+------------------------------------------------------------------+
void ResetDay()
  {
   g_day      = DayStart(TimeCurrent());
   g_dayStart = AccountInfoDouble(ACCOUNT_EQUITY);
  }

datetime DayStart(datetime t)
  {
   MqlDateTime s; TimeToStruct(t, s);
   s.hour = 0; s.min = 0; s.sec = 0;
   return StructToTime(s);
  }

void RollDay()
  {
   if(DayStart(TimeCurrent()) != g_day)
     {
      LogLine("dayroll,,,,,,,from=" + DoubleToString(g_dayStart, 2));
      ResetDay();
     }
  }

// RiskOK() returning false means the feed is never polled, so a blocked EA produced no
// record at all and the signals looked like they had vanished. Written once a minute at
// most: the timer runs four times a second and this must not flood the log.
void NoteFeedBlocked()
  {
   static datetime last = 0;
   if(TimeCurrent() - last < 60) return;
   last = TimeCurrent();
   string why = g_halted ? "halted"
              : (OpenCount() >= InpMaxPositions
                 ? "position_cap_" + IntegerToString(OpenCount()) + "_of_" + IntegerToString(InpMaxPositions)
                 : "daily_loss_cap");
   LogLine("feed_blocked,,,,,,," + why);
  }

bool RiskOK()
  {
   double eq = AccountInfoDouble(ACCOUNT_EQUITY);

   if(g_runStart > 0 && (g_runStart - eq) / g_runStart * 100.0 >= InpMaxTotalLossPct)
     {
      Print("TIMI_v27 HALTED: total loss cap ", InpMaxTotalLossPct, "% reached.");
      LogLine("halt,,,,,,,total_loss_cap");
      g_halted = true;
      return false;
     }
   if(g_dayStart > 0 && (g_dayStart - eq) / g_dayStart * 100.0 >= InpDailyLossPct)
      return false;                       // resumes tomorrow, not halted
   if(OpenCount() >= InpMaxPositions)
      return false;
   return true;
  }

int OpenCount()
  {
   int n = 0;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
      if(pos.SelectByIndex(i) && pos.Magic() == InpMagic) n++;
   return n;
  }

bool HasPosition(string s)
  {
   for(int i = PositionsTotal() - 1; i >= 0; i--)
      if(pos.SelectByIndex(i) && pos.Magic() == InpMagic && pos.Symbol() == s) return true;
   return false;
  }

//+------------------------------------------------------------------+
//| Signals: symbol,side,ts   one per line, newest last              |
//+------------------------------------------------------------------+
void ReadSignals()
  {
   int h = FileOpen(InpSignalFile, FILE_READ | FILE_CSV | FILE_ANSI | FILE_SHARE_READ, ',');
   if(h == INVALID_HANDLE) return;        // no file yet is normal, not an error

   while(!FileIsEnding(h))
     {
      string s    = FileReadString(h);
      string side = FileReadString(h);
      long   ts   = (long)StringToInteger(FileReadString(h));
      if(StringLen(s) < 2) continue;
      if(s == "symbol" || s == "SYMBOL") continue;                       // header row
      if(ts <= g_lastSignal) continue;                                   // already handled

      // Age against GMT, never against TimeCurrent(). A Unix timestamp is UTC by
      // definition; TimeCurrent() is the BROKER'S clock, and Deriv's MT5 servers do not
      // run on UTC. Comparing the two subtracts one clock from another and reports the
      // timezone offset as the signal's age, so with a 120 second limit and a server
      // three hours ahead every signal is skipped as 10800 seconds stale. Nothing is
      // wrong with the signal in that case; it simply never runs.
      long age = (long)TimeGMT() - ts;
      if(age > InpSignalMaxAgeSec)
        {
         LogLine("skip," + s + "," + side + ",,,,,stale_" + IntegerToString((int)age) + "s");
         g_lastSignal = ts;
         continue;
        }
      // A timestamp well ahead of GMT means the writer's clock is wrong, or it stamped in
      // server time. Say so rather than trading on it.
      if(age < -InpSignalMaxAgeSec)
        {
         LogLine("skip," + s + "," + side + ",,,,,future_" + IntegerToString((int)(-age)) + "s_check_writer_clock");
         g_lastSignal = ts;
         continue;
        }
      g_lastSignal = ts;
      TryTrade(s, side == "BUY" || side == "buy" ? ORDER_TYPE_BUY : ORDER_TYPE_SELL);
     }
   FileClose(h);
  }

//+------------------------------------------------------------------+
//| Place one trade, or refuse and say why                           |
//+------------------------------------------------------------------+
void TryTrade(string s, ENUM_ORDER_TYPE type)
  {
   if(HasPosition(s)) return;

   if(!sym.Name(s) || !sym.RefreshRates())
     { LogLine("refuse," + s + ",,,,,,no_quotes"); return; }
   if(!SymbolInfoInteger(s, SYMBOL_TRADE_MODE))
     { LogLine("refuse," + s + ",,,,,,trading_disabled"); return; }

   double point  = sym.Point();
   double spread = (sym.Ask() - sym.Bid()) / point;
   int    cap    = InpMaxSpreadPoints > 0 ? InpMaxSpreadPoints : 99999;
   if(spread > cap)
     { LogLine("refuse," + s + ",,,,,,spread_" + DoubleToString(spread, 0)); return; }

   double stopPts = StopPoints(s);
   if(stopPts <= 0)
     { LogLine("refuse," + s + ",,,,,,no_stop"); return; }

   int stopsLevel = (int)SymbolInfoInteger(s, SYMBOL_TRADE_STOPS_LEVEL);
   if(stopPts < stopsLevel + 1) stopPts = stopsLevel + 1;              // broker minimum

   g_skipWhy = "";
   double lots = LotsFor(s, stopPts);
   if(lots <= 0)
     {
      Print("TIMI_v27: ", s, " refused - ",
            (g_skipWhy == "" ? "lot sizing returned 0" : g_skipWhy));
      LogLine("refuse," + s + ",,,,,,"
              + (g_skipWhy == "" ? "lot_sizing_zero" : g_skipWhy));
      return;
     }

   double price = (type == ORDER_TYPE_BUY) ? sym.Ask() : sym.Bid();
   double sl    = (type == ORDER_TYPE_BUY) ? price - stopPts * point : price + stopPts * point;
   // Target from the signal when it carries one, else the reward ratio off the stop.
   double tpPts = (g_sigTP > 0.0 && price > 0) ? (price * g_sigTP) / point
                                               : stopPts * InpRewardRatio;
   double tp    = (type == ORDER_TYPE_BUY) ? price + tpPts * point
                                           : price - tpPts * point;
   int d = (int)SymbolInfoInteger(s, SYMBOL_DIGITS);
   sl = NormalizeDouble(sl, d);
   tp = NormalizeDouble(tp, d);

   string row = StringFormat("%s,%s,%.2f,%.*f,%.*f,%.*f,%.0f",
                             s, type == ORDER_TYPE_BUY ? "BUY" : "SELL",
                             lots, d, price, d, sl, d, tp, spread);

   if(InpDryRun) { LogLine("dryrun," + row + ",would_place"); return; }

   trade.SetTypeFillingBySymbol(s);
   bool ok = (type == ORDER_TYPE_BUY) ? trade.Buy(lots, s, 0.0, sl, tp, "TIMI_v27")
                                      : trade.Sell(lots, s, 0.0, sl, tp, "TIMI_v27");
   if(ok)
     {
      // Record only the phase-1 clock. R, entry and best price are TIMI_Exit's
      // business now; a second copy here is how the two would come to disagree.
      // Resolve the POSITION ticket, which is not reliably the order ticket that
      // ResultOrder() returns. Take the newest position on this symbol carrying our
      // magic; if that lookup fails the plan is not recorded and the trade simply
      // runs on its stop and target, which is the safe failure.
      ulong    tk = 0;
      long     ident = 0;
      datetime newest = 0;
      for(int q = PositionsTotal() - 1; q >= 0; q--)
         if(pos.SelectByIndex(q) && pos.Magic() == InpMagic && pos.Symbol() == s)
            if(pos.Time() >= newest)
              { newest = pos.Time(); tk = pos.Ticket(); ident = pos.Identifier(); }
      if(tk == 0) tk = trade.ResultOrder();
      if(ident == 0) ident = (long)tk;
      double gotPx = trade.ResultPrice();
      double slipU = (gotPx > 0 && price > 0)
                     ? (type == ORDER_TYPE_BUY ? gotPx - price : price - gotPx) : -999.0;
      StatePush(tk, g_sigMaxMin, price, stopPts, g_sigConf, g_sigRiskM, 0, slipU);
      StateSave();
      LogLine("open," + row + ",ticket=" + IntegerToString((long)tk)
              + " clock=" + DoubleToString(g_sigMaxMin, 1) + "min"
              + " size_by=" + g_sizeBy);

      // The execution half of the condition row. The price asked for against the price
      // given is the one measurement no other component can make: the exit manager sees
      // the fill but never what was requested, and the signal carries no price at all.
      // Fair handling gives slippage in both directions on normal fills; mostly bad
      // slippage outside spikes would be the thing worth knowing.
      ReportEntry(s, (type == ORDER_TYPE_BUY ? "BUY" : "SELL"), ident, price,
                  trade.ResultPrice(), lots);
     }
   else
      LogLine("fail," + row + ",ret=" + IntegerToString(trade.ResultRetcode()) +
              "_" + trade.ResultRetcodeDescription());
  }

//+------------------------------------------------------------------+
//| Entry execution reported to trade_conditions                      |
//|                                                                   |
//| Deliberately narrow: only the fields this EA alone knows. The exit |
//| manager writes the market snapshot for the same position_id and    |
//| the endpoint upserts, so the two halves land on one row and        |
//| neither can erase the other - they carry no fields in common       |
//| beyond position_id, symbol and side.                               |
//|                                                                   |
//| One attempt, no queue. A lost send costs the slippage fields on    |
//| one trade and nothing else, and the CSV line below always lands,   |
//| which is a far smaller thing than carrying a retry queue in the    |
//| EA that places the orders.                                         |
//+------------------------------------------------------------------+
string JEsc(string v)
  {
   string o = "";
   for(int i = 0; i < StringLen(v); i++)
     {
      ushort ch = StringGetCharacter(v, i);
      if(ch == '"' || ch == '\\') { o += "\\"; o += ShortToString(ch); }
      else if(ch < 32)              o += " ";
      else                          o += ShortToString(ch);
     }
   return o;
  }

void ReportEntry(string s, string side, long ident, double asked, double got, double lots)
  {
   if(!InpCondLog) return;
   double slipUnits = (got > 0 && asked > 0) ? (side == "BUY" ? got - asked : asked - got) : 0;
   double toFill = (g_sigRecvMsc > 0)
                   ? ((double)((long)GetMicrosecondCount() / 1000 - g_sigRecvMsc)) / 1000.0
                   : -1;

   // Slippage in PRICE UNITS, positive meaning the fill was worse than the price asked
   // for. Logged locally whatever happens to the send.
   LogLine("exec," + s + "," + side + ",,,,,id=" + IntegerToString(ident)
           + " asked=" + DoubleToString(asked, 5)
           + " got="   + DoubleToString(got, 5)
           + " slip_u=" + DoubleToString(slipUnits, 5)
           + " to_fill_s=" + DoubleToString(toFill, 2)
           + " size_by=" + g_sizeBy);

   if(StringLen(InpFeedKey) == 0 || StringLen(InpFeedUrl) == 0) return;

   string body = StringFormat(
      "{\"position_id\":\"%I64d\",\"symbol\":\"%s\",\"side\":\"%s\","
      "\"signal_id\":\"%s\",\"requested_price\":%s,\"fill_price\":%s,"
      "\"signal_to_fill_secs\":%s,\"confidence\":%s,"
      "\"size_decided_by\":\"%s\",\"lot\":%s,"
      "\"timi_version\":\"%s\",\"sizing_rule\":\"%s\"}",
      ident, JEsc(s), side, JEsc(g_sigId),
      DoubleToString(asked, 5), DoubleToString(got, 5),
      DoubleToString(toFill, 3), DoubleToString(g_sigConf, 2),
      g_sizeBy, DoubleToString(lots, 2),
      JEsc(InpTimiVersion), JEsc(InpSizingRule));

   char post[], res[];
   string resHdr;
   string hdr = "Content-Type: application/json\r\nx-timi-key: " + InpFeedKey + "\r\n";
   // StringToCharArray adds a terminating null ONLY when count is -1. With an explicit
   // count it does not, so nothing is trimmed off the end here - trimming a null that
   // was never added is what chopped the closing brace off the exit manager's payload
   // and made the endpoint answer 400 on every attempt.
   int blen = StringToCharArray(body, post, 0, StringLen(body), CP_UTF8);
   if(blen <= 0) return;
   if(ArraySize(post) > blen) ArrayResize(post, blen);
   ResetLastError();
   int code = WebRequest("POST", InpFeedUrl + "?action=cond_entry", hdr, 10000,
                         post, res, resHdr);
   if(code != 200)
     {
      string said = (ArraySize(res) > 0) ? CharArrayToString(res, 0, WHOLE_ARRAY, CP_UTF8) : "";
      StringReplace(said, "\n", " ");
      PrintFormat("TIMI_v27: entry report failed, http %d, error %d, server said: %s",
                  code, GetLastError(), (StringLen(said) > 0 ? said : "(empty)"));
      if(code == -1)
         Print("TIMI_v27: add ", InpFeedUrl,
               " under Tools > Options > Expert Advisors > Allow WebRequest.");
     }
  }

//+------------------------------------------------------------------+
double StopPoints(string s)
  {
   // The signal's own stop wins when it carries one. timi-trader works sl_pct out from
   // the setup that produced the signal; replacing it with a generic ATR multiple throws
   // that away and sends a different trade than the one the trader decided on.
   if(g_sigSL > 0.0)
     {
      double px = SymbolInfoDouble(s, SYMBOL_BID);
      double pt = SymbolInfoDouble(s, SYMBOL_POINT);
      if(px > 0 && pt > 0) return (px * g_sigSL) / pt;
     }
   if(InpStopPoints > 0) return (double)InpStopPoints;
   int h = iATR(s, PERIOD_CURRENT, InpATRPeriod);
   if(h == INVALID_HANDLE) return 0;
   double buf[];
   if(CopyBuffer(h, 0, 0, 1, buf) < 1) { IndicatorRelease(h); return 0; }
   double atr = buf[0];
   IndicatorRelease(h);
   if(atr <= 0) return 0;
   return atr * InpATRMultSL / SymbolInfoDouble(s, SYMBOL_POINT);
  }

//+------------------------------------------------------------------+
//| Spike measurement, in PRICE UNITS                                  |
//|                                                                   |
//| Everything here is price units - whole price moves, the kind you   |
//| read off the chart. 6397.015 to 6418.394 is 21.379 price units.    |
//| MT5 points are a different unit entirely: Boom 500 has three       |
//| digits, so one price unit is 1000 points there. The conversion is  |
//| always from this symbol's own SYMBOL_POINT. Never _Point, which is |
//| the CHART's symbol, and the exit manager may be on another chart.  |
//|                                                                   |
//| Only moves in the instrument's own spike direction count: on Boom  |
//| the up jumps are what blow through a short's stop, and the         |
//| downward grind is not a spike however fast it runs.                |
//+------------------------------------------------------------------+
int SpikeDirOf(string s)
  {
   string u = s;
   StringToUpper(u);
   if(StringFind(u, "BOOM")  >= 0) return +1;
   if(StringFind(u, "CRASH") >= 0) return -1;
   return 0;
  }

struct SpikeStats
  {
   double med;        // median spike, price units
   double pct;        // InpSpikePercentile of the sample, price units
   double big;        // what sizing actually uses, price units
   int    n;          // spikes found
   bool   measured;   // true only when the full sample was found
  };

// One measurement per symbol per TTL: a burst of signals must not re-read ticks each time.
string   g_spSym[];
double   g_spMed[];
double   g_spPct[];
int      g_spN[];
datetime g_spAt[];
#define  SPIKE_TTL_SEC 600

void MeasureSpikes(string s, SpikeStats &o)
  {
   o.med = 0; o.pct = 0; o.n = 0; o.measured = false;
   o.big = InpBigSpikeUnits;                    // the floor, until something beats it

   if(SpikeDirOf(s) == 0) { o.big = 0; return; }   // not a spike instrument: no floor

   for(int i = 0; i < ArraySize(g_spSym); i++)
      if(g_spSym[i] == s && TimeCurrent() - g_spAt[i] < SPIKE_TTL_SEC)
        {
         o.med = g_spMed[i]; o.pct = g_spPct[i]; o.n = g_spN[i];
         o.measured = (o.n >= InpSpikeSample);
         // The floor is a FLOOR, never a ceiling: a quiet stretch cannot shrink the
         // sizing distance below it, and a violent one is allowed to raise it.
         o.big = o.measured ? MathMax(o.pct, InpBigSpikeUnits) : InpBigSpikeUnits;
         return;
        }

   double point = SymbolInfoDouble(s, SYMBOL_POINT);
   MqlTick t[];
   long from = ((long)TimeGMT() - (long)InpSpikeLookHours * 3600) * 1000;
   int n = (point > 0) ? CopyTicks(s, t, COPY_TICKS_INFO, (ulong)from, 100000) : 0;
   int dir = SpikeDirOf(s);

   if(n > 200)
     {
      double mv[];
      ArrayResize(mv, n);
      int m = 0;
      for(int i = 1; i < n; i++)
        {
         double d = t[i].bid - t[i-1].bid;
         if(d != 0) mv[m++] = d;
        }
      if(m > 100)
        {
         double ab[];
         ArrayResize(ab, m);
         for(int i = 0; i < m; i++) ab[i] = MathAbs(mv[i]);
         ArraySort(ab);
         double medAbs = ab[m / 2];
         if(medAbs > 0)
           {
            double sp[];
            ArrayResize(sp, InpSpikeSample);
            int ns = 0;
            for(int i = m - 1; i >= 0 && ns < InpSpikeSample; i--)
               if(MathAbs(mv[i]) > InpSpikeMultSize * medAbs && mv[i] * dir > 0)
                  sp[ns++] = MathAbs(mv[i]);        // already in price units
            if(ns > 0)
              {
               ArrayResize(sp, ns);
               ArraySort(sp);
               int pc = MathMax(0, MathMin(100, InpSpikePercentile));
               o.med = sp[ns / 2];
               o.pct = sp[(int)MathFloor(pc / 100.0 * (ns - 1))];
               o.n   = ns;
               o.measured = (ns >= InpSpikeSample);
              }
           }
        }
     }

   o.big = o.measured ? MathMax(o.pct, InpBigSpikeUnits) : InpBigSpikeUnits;

   int k = ArraySize(g_spSym);
   for(int i = 0; i < k; i++)
      if(g_spSym[i] == s)
        { g_spMed[i] = o.med; g_spPct[i] = o.pct; g_spN[i] = o.n; g_spAt[i] = TimeCurrent(); return; }
   ArrayResize(g_spSym, k+1); ArrayResize(g_spMed, k+1);
   ArrayResize(g_spPct, k+1); ArrayResize(g_spN, k+1); ArrayResize(g_spAt, k+1);
   g_spSym[k] = s; g_spMed[k] = o.med; g_spPct[k] = o.pct;
   g_spN[k] = o.n;   g_spAt[k] = TimeCurrent();
  }

double LotCapFor(string s)
  {
   return (SpikeDirOf(s) != 0) ? InpMaxLotsSpike : InpMaxLotsOther;
  }

//+------------------------------------------------------------------+
//| Position size from risk, then clamped to what the symbol allows.  |
//|                                                                   |
//| When the risk % buys less than the broker's minimum lot, the       |
//| minimum lot is opened instead - but only if its worst loss, sized  |
//| on the same big spike, is at most InpMinLotMaxLossPct of equity.   |
//| Returns 0, with the reason in g_skipWhy, only when even the        |
//| minimum lot would lose too much of the balance, or the margin      |
//| does not fit.                                                      |
//+------------------------------------------------------------------+
double LotsFor(string s, double stopPts)
  {
   double eq   = AccountInfoDouble(ACCOUNT_EQUITY);
   // The signal may cut size, never raise it - clamped to <= 1.0 where it is parsed.
   // Confidence and spike exposure scale the STAKE, not the stop: a wider stop on a
   // weaker signal risks the same money over a longer distance, which is not less risk.
   double risk = eq * InpRiskPct / 100.0 * (g_sigRiskM > 0.0 ? g_sigRiskM : 1.0);

   double tickVal = SymbolInfoDouble(s, SYMBOL_TRADE_TICK_VALUE);
   double tickSz  = SymbolInfoDouble(s, SYMBOL_TRADE_TICK_SIZE);
   double point   = SymbolInfoDouble(s, SYMBOL_POINT);
   if(tickVal <= 0 || tickSz <= 0 || point <= 0)
     { g_skipWhy = "no_tick_value"; return 0; }

   // Everything from here is in PRICE UNITS. stopPts arrives in MT5 points, so it is
   // converted once, here, and never mixed with the spike figures again.
   double stopUnits = stopPts * point;

   // RULE 1 - size on a BIG spike. A spike does not walk down to the stop, it jumps
   // past it, so the distance that decides the loss is the big spike, not the stop,
   // however close the stop sits. The stop itself is NOT moved: TIMI's placement stands
   // and only the lot changes.
   SpikeStats sp;
   if(InpSpikeFloor) MeasureSpikes(s, sp);
   else { sp.med = 0; sp.pct = 0; sp.big = 0; sp.n = 0; sp.measured = false; }

   double sizeUnits = stopUnits;
   bool   floorBound = false;
   if(sp.big > 0 && sp.big > sizeUnits) { sizeUnits = sp.big; floorBound = true; }

   // Money per price unit per 1.00 lot, from the symbol rather than a hardcoded figure.
   double perUnit = tickVal / tickSz;
   double lossPerLot = sizeUnits * perUnit;                  // currency lost per 1.00 lot
   if(lossPerLot <= 0) { g_skipWhy = "no_loss_per_lot"; return 0; }

   double rawLots = risk / lossPerLot;
   double lots    = rawLots;

   // RULE 2 - hard cap, whatever the arithmetic says.
   double cap = LotCapFor(s);
   bool   capBound = (cap > 0 && lots > cap);
   if(capBound) lots = cap;

   // Which rule actually decided the size. The cap wins the label when it binds,
   // because it is the last constraint applied and the one that set the final lot.
   g_sizeBy = capBound ? "cap" : (floorBound ? "floor" : "normal");

   // RULE 3 - broker limits.
   double minL = SymbolInfoDouble(s, SYMBOL_VOLUME_MIN);
   double maxL = SymbolInfoDouble(s, SYMBOL_VOLUME_MAX);
   double step = SymbolInfoDouble(s, SYMBOL_VOLUME_STEP);
   if(step <= 0) step = 0.01;

   lots = MathFloor(lots / step) * step;
   lots = NormalizeDouble(lots, 2);
   if(lots > maxL) lots = MathFloor(maxL / step) * step;

   // All distances in price units, so the log can be read against the chart directly.
   LogLine("sizing," + s + ",,,,,,stop_u=" + DoubleToString(stopUnits, 3)
           + " med_u=" + DoubleToString(sp.med, 3)
           + " p" + IntegerToString(InpSpikePercentile) + "_u=" + DoubleToString(sp.pct, 3)
           + " big_u=" + DoubleToString(sp.big, 3)
           + (sp.big <= 0 ? "(n/a)"
              : (sp.measured ? ("(measured n=" + IntegerToString(sp.n) + ")")
                             : ("(floor, only n=" + IntegerToString(sp.n) + ")")))
           + " size_u=" + DoubleToString(sizeUnits, 3)
           + " per_unit=" + DoubleToString(perUnit, 4)
           + " risk=" + DoubleToString(risk, 2)
           + " loss_per_lot=" + DoubleToString(lossPerLot, 2)
           + " raw_lots=" + DoubleToString(rawLots, 2)
           + " cap=" + DoubleToString(cap, 2)
           + " lots=" + DoubleToString(lots, 2));

   // RULE 4 - small accounts. v23 skipped here whenever the risk % bought less than the
   // minimum lot, which on Boom 500 (0.20 lots, 20 unit spike, about $4 per trade at the
   // minimum) meant nothing traded below about $800 of equity. Now the minimum lot is
   // opened instead, unless its worst loss is more than InpMinLotMaxLossPct of equity.
   // The worst loss is sized on the same big spike as the normal path, not on the stop,
   // because on Boom the spike decides the loss.
   if(lots < minL)
     {
      double minLoss = minL * lossPerLot;                    // worst loss at the minimum lot
      double allowed = eq * InpMinLotMaxLossPct / 100.0;
      double needEq  = (InpMinLotMaxLossPct > 0) ? minLoss / (InpMinLotMaxLossPct / 100.0) : 0.0;

      if(InpMinLotMaxLossPct <= 0 || minLoss > allowed)
        {
         LogLine("sizing_skip," + s + ",,,,,,lots=" + DoubleToString(lots, 2)
                 + " below min=" + DoubleToString(minL, 2)
                 + " min_lot_loss=" + DoubleToString(minLoss, 2)
                 + " allowed=" + DoubleToString(allowed, 2)
                 + (needEq > 0 ? " needs_equity=" + DoubleToString(needEq, 2) : " min_lot_rule_off"));
         g_skipWhy = "min_lot_loss_" + DoubleToString(minLoss, 2)
                   + "_over_" + DoubleToString(InpMinLotMaxLossPct, 0) + "pct_of_equity";
         return 0;
        }
      if(cap > 0 && minL > cap)
        {
         LogLine("sizing_skip," + s + ",,,,,,min=" + DoubleToString(minL, 2)
                 + " above lot cap=" + DoubleToString(cap, 2));
         g_skipWhy = "min_lot_above_cap_" + DoubleToString(cap, 2);
         return 0;
        }

      lots = minL;
      g_sizeBy = "min_lot";
      LogLine("sizing_minlot," + s + ",,,,,,lots=" + DoubleToString(lots, 2)
              + " min_lot_loss=" + DoubleToString(minLoss, 2)
              + " (" + DoubleToString(eq > 0 ? minLoss / eq * 100.0 : 0.0, 1) + "% of equity)"
              + " allowed=" + DoubleToString(allowed, 2));
     }

   double margin = 0;
   if(OrderCalcMargin(ORDER_TYPE_BUY, s, lots, SymbolInfoDouble(s, SYMBOL_ASK), margin))
     {
      double freeM  = AccountInfoDouble(ACCOUNT_MARGIN_FREE);
      double maxPct = MathMax(1.0, MathMin(100.0, InpMaxMarginPct));
      if(margin > freeM * maxPct / 100.0)
        {
         LogLine("margin_skip," + s + ",,,,,,lots=" + DoubleToString(lots, 2)
                 + " margin=" + DoubleToString(margin, 2)
                 + " free=" + DoubleToString(freeM, 2)
                 + " limit_pct=" + DoubleToString(maxPct, 0));
         g_skipWhy = "margin_" + DoubleToString(margin, 2) + "_over_"
                   + DoubleToString(maxPct, 0) + "pct_of_free_" + DoubleToString(freeM, 2);
         return 0;
        }
     }

   return lots;
  }

//+------------------------------------------------------------------+
//| Phase-1 clock state                                               |
//+------------------------------------------------------------------+
int StateIdx(ulong tk)
  {
   for(int i = 0; i < ArraySize(g_stTicket); i++)
      if(g_stTicket[i] == tk) return i;
   return -1;
  }

void StatePush(ulong tk, double maxMin, double entry, double rpts,
               double conf = -1.0, double riskM = -1.0, int half = 0, double slip = -999.0)
  {
   if(tk == 0) return;
   if(StateIdx(tk) >= 0) return;
   int n = ArraySize(g_stTicket);
   ArrayResize(g_stTicket, n + 1); ArrayResize(g_stMaxMin, n + 1);
   ArrayResize(g_stEntry,  n + 1); ArrayResize(g_stRpts,   n + 1);
   ArrayResize(g_stConf,   n + 1); ArrayResize(g_stRiskM,  n + 1); ArrayResize(g_stHalf, n + 1);
   ArrayResize(g_stSlip,   n + 1);
   g_stTicket[n] = tk;  g_stMaxMin[n] = maxMin;
   g_stEntry[n]  = entry; g_stRpts[n] = rpts;
   g_stConf[n] = conf; g_stRiskM[n] = riskM; g_stHalf[n] = half; g_stSlip[n] = slip;
  }

void StateRemoveAt(int i)
  {
   int n = ArraySize(g_stTicket);
   if(i < 0 || i >= n) return;
   for(int k = i; k < n - 1; k++)
     {
      g_stTicket[k] = g_stTicket[k+1]; g_stMaxMin[k] = g_stMaxMin[k+1];
      g_stEntry[k]  = g_stEntry[k+1];  g_stRpts[k]   = g_stRpts[k+1];
      g_stConf[k]   = g_stConf[k+1];   g_stRiskM[k]  = g_stRiskM[k+1]; g_stHalf[k] = g_stHalf[k+1];
      g_stSlip[k]   = g_stSlip[k+1];
     }
   ArrayResize(g_stTicket, n-1); ArrayResize(g_stMaxMin, n-1);
   ArrayResize(g_stEntry,  n-1); ArrayResize(g_stRpts,   n-1);
   ArrayResize(g_stConf,   n-1); ArrayResize(g_stRiskM,  n-1); ArrayResize(g_stHalf, n-1);
   ArrayResize(g_stSlip,   n-1);
  }

void StateSync()
  {
   for(int i = ArraySize(g_stTicket) - 1; i >= 0; i--)
      if(!PositionSelectByTicket(g_stTicket[i])) StateRemoveAt(i);
  }

void StateSave()
  {
   int h = FileOpen(STATE_FILE, FILE_WRITE|FILE_TXT|FILE_ANSI);
   if(h == INVALID_HANDLE) return;
   for(int i = 0; i < ArraySize(g_stTicket); i++)
      FileWriteString(h, StringFormat("%I64u,%.2f,%.10f,%.2f,%.2f,%.2f,%d,%.5f\n",
                       g_stTicket[i], g_stMaxMin[i], g_stEntry[i], g_stRpts[i],
                       g_stConf[i], g_stRiskM[i], g_stHalf[i], g_stSlip[i]));
   FileClose(h);
  }

void StateLoad()
  {
   ArrayResize(g_stTicket, 0); ArrayResize(g_stMaxMin, 0);
   ArrayResize(g_stEntry,  0); ArrayResize(g_stRpts,   0);
   ArrayResize(g_stConf,   0); ArrayResize(g_stRiskM,  0); ArrayResize(g_stHalf, 0);
   ArrayResize(g_stSlip,   0);
   if(!FileIsExist(STATE_FILE)) return;
   int h = FileOpen(STATE_FILE, FILE_READ|FILE_TXT|FILE_ANSI);
   if(h == INVALID_HANDLE) return;
   int loaded = 0;
   while(!FileIsEnding(h))
     {
      string line = FileReadString(h);
      if(StringLen(line) < 3) continue;
      string f[];
      int nf = StringSplit(line, ',', f);
      if(nf < 2) continue;
      ulong tk = (ulong)StringToInteger(f[0]);
      if(!PositionSelectByTicket(tk)) continue;      // closed while we were off
      // A v18 state file has only two fields. Fall back to the position's own figures
      // rather than dropping the row, or a restart would orphan every open trade.
      double e0 = (nf > 2) ? StringToDouble(f[2]) : PositionGetDouble(POSITION_PRICE_OPEN);
      double r0 = (nf > 3) ? StringToDouble(f[3]) : 0.0;
      double c0 = (nf > 4) ? StringToDouble(f[4]) : -1.0;   // v24 files have 4 fields
      double m0 = (nf > 5) ? StringToDouble(f[5]) : -1.0;
      int    h0 = (nf > 6) ? (int)StringToInteger(f[6]) : 0;
      double s0 = (nf > 7) ? StringToDouble(f[7]) : -999.0;   // v25 files have 7 fields
      StatePush(tk, StringToDouble(f[1]), e0, r0, c0, m0, h0, s0);
      loaded++;
     }
   FileClose(h);
   if(loaded > 0) Print("TIMI_v27: recovered phase-1 clocks for ", loaded, " open position(s).");
  }

//+------------------------------------------------------------------+
//| Phase 1: the clock, and nothing else.                             |
//|                                                                   |
//| No stop is touched here. On the exposed side of Boom and Crash the |
//| stop does not bound the loss - a spike gaps straight through it -  |
//| so until TIMI_Exit has locked a stop into profit, the clock |
//| is the only thing that bounds it. Once TIMI_Exit sets                |
//| TXM_A_<position id> the lock exists and this stands down.          |
//+------------------------------------------------------------------+
bool ExitManagerHasIt(long ident)
  {
   if(!InpRespectExitMgr) return false;
   return GlobalVariableCheck("TXM_A_" + IntegerToString(ident));
  }

void RunPhase1Clock()
  {
   StateSync();
   bool dirty = false;

   for(int i = PositionsTotal() - 1; i >= 0; i--)
     {
      if(!pos.SelectByIndex(i)) continue;
      if(pos.Magic() != InpMagic) continue;

      ulong tk = pos.Ticket();
      // TIMI_Exit keys its variables on POSITION_IDENTIFIER, not on the ticket.
      // They are usually the same on a hedging account but not guaranteed to be, and a
      // mismatch here would mean this EA never stands down.
      long ident = pos.Identifier();
      bool isBuy = (pos.PositionType() == POSITION_TYPE_BUY);
      if(ExitManagerHasIt(ident)) continue;          // phase 2: the lock has it

      int idx = StateIdx(tk);
      if(idx < 0)
        {
         // Adopted: restarted without the state file, or opened by hand on our magic.
         // No clock is invented for it - closing a trade on a guessed deadline is worse
         // than leaving it to its stop, its target and TIMI_Exit.
         double pt0 = SymbolInfoDouble(pos.Symbol(), SYMBOL_POINT);
         double r0  = (pos.StopLoss() > 0 && pt0 > 0)
                      ? MathAbs(pos.PriceOpen() - pos.StopLoss()) / pt0 : 0.0;
         StatePush(tk, InpMaxMins > 0 ? (double)InpMaxMins : 0.0, pos.PriceOpen(), r0);
         idx = StateIdx(tk);
         if(idx < 0) continue;
         dirty = true;
         LogLine("adopt," + pos.Symbol() + ",,,,,,ticket=" + IntegerToString((long)tk)
                 + " clock=" + DoubleToString(g_stMaxMin[idx], 1) + "min");
        }

      double ageMin = (double)(TimeCurrent() - pos.Time()) / 60.0;

      // The backstop. Bounds everything, profit or not, so a trade can never be left
      // open indefinitely because it keeps clearing the progress test.
      bool hard = (InpHardMaxMins > 0 && ageMin >= (double)InpHardMaxMins);

      if(!hard)
        {
         if(!InpClock || g_stMaxMin[idx] <= 0.0) continue;
         if(ageMin < g_stMaxMin[idx]) continue;

         // At the clock age, ask whether the trade is working rather than just how old
         // it is. A position already in profit is closer to the exit manager's hand-off
         // AND has a cushion against a spike; closing it is throwing away the only
         // trades that can pay for the losers. One that is flat or down has neither.
         if(InpClockKeepR > 0.0 && g_stRpts[idx] > 0.0)
           {
            double pt = SymbolInfoDouble(pos.Symbol(), SYMBOL_POINT);
            if(pt > 0 && sym.Name(pos.Symbol()) && sym.RefreshRates())
              {
               double mark = isBuy ? sym.Bid() : sym.Ask();
               double favR = (isBuy ? (mark - g_stEntry[idx]) : (g_stEntry[idx] - mark))
                             / (g_stRpts[idx] * pt);
               if(favR >= InpClockKeepR)
                 {
                  static datetime lastKeepLog = 0;
                  if(TimeCurrent() - lastKeepLog > 60)
                    {
                     lastKeepLog = TimeCurrent();
                     LogLine("clock_keep," + pos.Symbol() + ",,,,,,ticket="
                             + IntegerToString((long)tk) + " age=" + DoubleToString(ageMin, 2)
                             + "min favR=" + DoubleToString(favR, 2)
                             + " >= " + DoubleToString(InpClockKeepR, 2) + ", left to run");
                    }
                  continue;                        // working: leave it to the exit manager
                 }
              }
           }
        }

      if(InpDryRun)
        {
         LogLine("dryrun_timeexit," + pos.Symbol() + ",,,,,,age=" + DoubleToString(ageMin, 2));
         continue;
        }

      trade.SetTypeFillingBySymbol(pos.Symbol());
      bool c = trade.PositionClose(tk, InpSlippagePoints);
      LogLine((c ? (hard ? "hardexit," : "timeexit,") : "timeexit_fail,")
              + pos.Symbol() + ",,,,,,ticket="
              + IntegerToString((long)tk) + " age=" + DoubleToString(ageMin, 2)
              + "min clock=" + DoubleToString(g_stMaxMin[idx], 1)
              + "min pnl=" + DoubleToString(pos.Profit(), 2)
              + (c ? "" : " ret=" + IntegerToString(trade.ResultRetcode())));
      if(c) { StateRemoveAt(idx); dirty = true; }
     }

   if(dirty) StateSave();
  }

//+------------------------------------------------------------------+
//| v25: the halfway snapshot                                         |
//|                                                                   |
//| Read straight from the ticks since the trade opened, so the line  |
//| describes the exact tick where the trade first reached halfway,   |
//| even when the check itself runs a little later. One line per      |
//| trade; the flag is kept in the state file so a restart does not   |
//| write it twice. From v26 it also banks a Boom 500 SELL there when |
//| its entry fill moved less than InpSelTPSlipU (selective TP).      |
//+------------------------------------------------------------------+
long g_hwNextMsc = 0;

void RecordHalfway()
  {
   long nowMs = (long)GetMicrosecondCount() / 1000;
   if(nowMs < g_hwNextMsc) return;
   g_hwNextMsc = nowMs + 5000;                       // at most every 5 seconds
   bool dirty = false;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
     {
      if(!pos.SelectByIndex(i)) continue;
      if(pos.Magic() != InpMagic) continue;
      ulong tk = pos.Ticket();
      int idx = StateIdx(tk);
      if(idx < 0 || g_stHalf[idx] != 0) continue;
      string s    = pos.Symbol();
      bool  isBuy = (pos.PositionType() == POSITION_TYPE_BUY);
      double open = pos.PriceOpen();
      double tp   = pos.TakeProfit();
      double point = SymbolInfoDouble(s, SYMBOL_POINT);
      if(tp <= 0 || point <= 0) continue;
      double tpDist = MathAbs(tp - open);
      double R = (g_stRpts[idx] > 0 ? g_stRpts[idx] * point : MathAbs(open - pos.StopLoss()));
      if(tpDist <= 0 || R <= 0) continue;
      int dirT = (isBuy ? 1 : -1);

      long openMs = (long)pos.Time() * 1000;
      if(PositionSelectByTicket(tk)) openMs = PositionGetInteger(POSITION_TIME_MSC);

      MqlTick t[];
      int n = CopyTicks(s, t, COPY_TICKS_INFO, (ulong)(openMs - 600000), 200000);
      if(n < 20) continue;
      int k0 = 0;
      while(k0 < n && t[k0].time_msc < openMs) k0++;
      int hit = -1;
      double prHit = 0;
      for(int k = k0; k < n; k++)
        {
         double m = isBuy ? t[k].bid : t[k].ask;
         double pr = dirT * (m - open);
         if(pr >= InpHalfwayShare * tpDist) { hit = k; prHit = pr; break; }
        }
      if(hit < 0) continue;

      // tick moves from 10 minutes before the open up to the crossing
      double ab[];
      int nm = 0;
      ArrayResize(ab, hit);
      for(int k = 1; k <= hit; k++) { double d = t[k].bid - t[k-1].bid; if(d != 0) ab[nm++] = MathAbs(d); }
      if(nm < 20) continue;
      ArrayResize(ab, nm);
      ArraySort(ab);
      double medAbs = ab[nm / 2];
      double spk = InpSpikeMultSize * medAbs;

      int advN = 0; double advMax = 0; long lastSpike = 0;
      double s60 = 0, s600 = 0; int n60 = 0, n600 = 0; double grind = 0;
      long hitMs = t[hit].time_msc;
      for(int k = 1; k <= hit; k++)
        {
         double d = t[k].bid - t[k-1].bid;
         if(d == 0) continue;
         bool isSpk = (MathAbs(d) > spk);
         if(isSpk) lastSpike = t[k].time_msc;
         if(isSpk && t[k].time_msc >= openMs && d * dirT < 0) { advN++; advMax = MathMax(advMax, MathAbs(d)); }
         if(!isSpk && hitMs - t[k].time_msc <= 600000) { s600 += d * d; n600++; grind += dirT * d; }
         if(!isSpk && hitMs - t[k].time_msc <= 60000)  { s60  += d * d; n60++; }
        }
      double volRatio = (n60 > 5 && n600 > 50 && s600 > 0) ? MathSqrt((s60 / n60) / (s600 / n600)) : -1;
      double grindMin = grind / 10.0;                // price units per minute over the last 10 minutes
      double ageMin = (double)(hitMs - openMs) / 60000.0;
      double sinceSpk = (lastSpike > 0 ? (double)(hitMs - lastSpike) / 1000.0 : -1);
      double spreadPts = (t[hit].ask - t[hit].bid) / point;
      MqlDateTime dt;
      TimeToStruct((datetime)(hitMs / 1000), dt);
      long ident = pos.Identifier();
      if(PositionSelectByTicket(tk)) ident = PositionGetInteger(POSITION_IDENTIFIER);
      string hlKey = "TXM_HL_" + IntegerToString(ident), lfKey = "TXM_LF_" + IntegerToString(ident);
      double hl = GlobalVariableCheck(hlKey) ? GlobalVariableGet(hlKey) : -1;
      double lf = GlobalVariableCheck(lfKey) ? GlobalVariableGet(lfKey) : -1;

      if(InpHalfwayLog)
      LogLine("halfway," + s + "," + (isBuy ? "BUY" : "SELL") + ",,,,,"
              + "ticket=" + IntegerToString((long)tk)
              + " position=" + IntegerToString(ident)
              + " age_min=" + DoubleToString(ageMin, 2)
              + " profit_r=" + DoubleToString(prHit / R, 2)
              + " tp_r=" + DoubleToString(tpDist / R, 2)
              + " conf=" + DoubleToString(g_stConf[idx], 2)
              + " risk_m=" + DoubleToString(g_stRiskM[idx], 2)
              + " adv_spikes=" + IntegerToString(advN)
              + " adv_spike_max_u=" + DoubleToString(advMax, 3)
              + " secs_since_spike=" + DoubleToString(sinceSpk, 0)
              + " vol_60_600=" + DoubleToString(volRatio, 2)
              + " grind_u_min=" + DoubleToString(grindMin, 4)
              + " spread_pts=" + DoubleToString(spreadPts, 0)
              + " hour=" + IntegerToString(dt.hour)
              + " clock_min=" + DoubleToString(g_stMaxMin[idx], 1)
              + " guard_hl_min=" + DoubleToString(hl, 1)
              + " guard_life_pct=" + DoubleToString(lf, 1)
              + " entry_slip_u=" + DoubleToString(g_stSlip[idx], 5));
      g_stHalf[idx] = 1;
      dirty = true;

      // Selective take profit. Only a Boom 500 SELL, only when its entry fill is known
      // and moved less than the line, and only while it is still in profit now.
      // Everything else is left to run to its take profit exactly as before.
      if(InpSelTP && !isBuy && StringFind(s, "Boom 500") >= 0
         && g_stSlip[idx] > -900 && g_stSlip[idx] < InpSelTPSlipU)
        {
         double askNow = SymbolInfoDouble(s, SYMBOL_ASK);
         double prNow  = open - askNow;
         if(prNow > 0)
           {
            // Every other close in this file sets the filling mode first. Without it
            // the close carries whatever mode the last order set, which on another
            // symbol is rejected as an unsupported filling mode.
            trade.SetTypeFillingBySymbol(s);
            if(trade.PositionClose(tk, InpSlippagePoints))
               LogLine("seltp," + s + ",SELL,,,,,ticket=" + IntegerToString((long)tk)
                       + " position=" + IntegerToString(ident)
                       + " entry_slip_u=" + DoubleToString(g_stSlip[idx], 5)
                       + " profit_r=" + DoubleToString(prNow / R, 2)
                       + " tp_r=" + DoubleToString(tpDist / R, 2));
            else
               LogLine("seltp_fail," + s + ",SELL,,,,,ticket=" + IntegerToString((long)tk)
                       + " ret=" + IntegerToString(trade.ResultRetcode()));
           }
         else
            LogLine("seltp_skip," + s + ",SELL,,,,,ticket=" + IntegerToString((long)tk)
                    + " reason=no_profit_now profit_r=" + DoubleToString(prNow / R, 2));
        }
     }
   if(dirty) StateSave();
  }

//+------------------------------------------------------------------+
//| One CSV line per event. This is what makes the run measurable.    |
//+------------------------------------------------------------------+
void LogLine(string body)
  {
   int h = FileOpen(InpLogFile, FILE_READ | FILE_WRITE | FILE_CSV | FILE_ANSI | FILE_SHARE_READ, ',');
   if(h == INVALID_HANDLE) return;
   if(FileSize(h) == 0)
      FileWrite(h, "time", "event", "symbol", "side", "lots", "price", "sl", "tp", "spread", "note");
   FileSeek(h, 0, SEEK_END);
   FileWrite(h, TimeToString(TimeCurrent(), TIME_DATE | TIME_SECONDS) + "," + body +
                ",eq=" + DoubleToString(AccountInfoDouble(ACCOUNT_EQUITY), 2));
   FileClose(h);
  }

//+------------------------------------------------------------------+
//| Closed trades go to the log too, so bps per trade is computable.  |
//+------------------------------------------------------------------+
void OnTradeTransaction(const MqlTradeTransaction &t, const MqlTradeRequest &r, const MqlTradeResult &res)
  {
   if(t.type != TRADE_TRANSACTION_DEAL_ADD) return;
   if(!HistoryDealSelect(t.deal)) return;
   if(HistoryDealGetInteger(t.deal, DEAL_MAGIC) != InpMagic) return;
   if(HistoryDealGetInteger(t.deal, DEAL_ENTRY) != DEAL_ENTRY_OUT) return;

   double profit = HistoryDealGetDouble(t.deal, DEAL_PROFIT)
                 + HistoryDealGetDouble(t.deal, DEAL_SWAP)
                 + HistoryDealGetDouble(t.deal, DEAL_COMMISSION);
   LogLine("close," + HistoryDealGetString(t.deal, DEAL_SYMBOL) + ",,," +
           DoubleToString(HistoryDealGetDouble(t.deal, DEAL_PRICE), 5) + ",,,," +
           "pnl=" + DoubleToString(profit, 2)
           + " position=" + IntegerToString(HistoryDealGetInteger(t.deal, DEAL_POSITION_ID)));
  }
//+------------------------------------------------------------------+
