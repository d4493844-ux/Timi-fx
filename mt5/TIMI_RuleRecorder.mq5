//+------------------------------------------------------------------+
//|                                           TIMI_RuleRecorder.mq5  |
//|  Records Deriv's real trading rules for TIMI-FX:                 |
//|   - live spread and tick rate, summed per hour, per symbol       |
//|   - every spike or jump on Boom, Crash and Jump indices          |
//|   - every swap charge on any open position, with its time        |
//|   - every fill: price asked for, price got, spread at the fill   |
//|   - a daily copy of each symbol's specification (swap, lots)     |
//|   - raw ticks for Boom 500, one file per day                     |
//|   - v1.10: finds every Drift Switch, Volatility Switch and Flip  |
//|     symbol on the account by itself and saves all their ticks;   |
//|     one alert after 5 days of recording them                     |
//|  It places NO trades and changes nothing on the account.         |
//|  Files: File > Open Data Folder > MQL5 > Files > TIMI_Rules      |
//+------------------------------------------------------------------+
#property copyright "Mobtech Synergies"
#property version   "1.10"
#property description "TIMI rule recorder. Places no trades. Logs spread, spikes, swap, fills and specs."

//--- all values are baked in; nothing needs changing
input string InpSymbols      = "Boom 500 Index,Boom 1000 Index,Crash 500 Index,Crash 1000 Index,Volatility 75 Index,Volatility 100 Index,Jump 50 Index,EURUSD,GBPUSD,USDJPY,XAUUSD";
input string InpRawSymbols   = "Boom 500 Index";   // symbols whose every tick is saved
input double InpSpikeFactor  = 10.0;               // a move this many times the normal move counts as a spike
input int    InpTargetDays   = 14;                 // days of recording before READY
input int    InpTargetSpikes = 500;                // spikes per Boom/Crash/Jump symbol before READY

#define RR_FOLDER "TIMI_Rules"
#define RR_GV     "TIMI_RR_"
#define SW_DAYS   5.0      // days of switch-symbol ticks before SWITCH DATA READY

struct SymState
  {
   string            name;
   string            tag;
   int               kind;          // 0 none, 1 up spikes (Boom), -1 down spikes (Crash), 2 both ways (Jump)
   bool              raw;
   double            point;
   int               digits;
   long              last_msc;
   int               same_msc_seen;
   double            last_bid;
   bool              have_last;
   double            ema_abs;       // typical size of a normal (non-spike) move
   long              normal_n;
   long              ticks_since_spike;
   long              last_spike_msc;
   long              spikes_total;
   //--- current hour bucket
   datetime          hour;
   long              h_ticks;
   double            h_spread_sum;
   double            h_spread_min;
   double            h_spread_max;
   double            h_spread_pct_sum;
   long              h_normal_n;
   double            h_normal_sum;
   double            h_normal_abs_sum;
   long              h_up;
   long              h_down;
   long              h_spikes;
   double            h_spike_sum;
   //--- raw tick file
   int               raw_handle;
   datetime          raw_day;
   //--- v1.10
   bool              auto_added;    // found by name search, not from InpSymbols
   bool              raw_written;   // at least one raw tick saved
  };

SymState g_s[];
int      g_ns = 0;

ulong    g_posTicket[];
double   g_posSwap[];

ulong    g_pendDeal[];
int      g_pendTries[];

int      g_specDay  = 0;
datetime g_lastTimer = 0;
double   g_secs     = 0;
long     g_swapCount = 0;
long     g_fillCount = 0;
bool     g_readyShown = false;
int      g_autoCount  = 0;
datetime g_swStart    = 0;
bool     g_swReadyShown = false;

//+------------------------------------------------------------------+
string Trim(string s)
  {
   StringTrimLeft(s);
   StringTrimRight(s);
   return s;
  }

string MakeTag(string s)
  {
   StringReplace(s, " ", "_");
   StringReplace(s, ".", "_");
   StringReplace(s, "/", "_");
   return s;
  }

string TimeMs(long msc)
  {
   datetime t = (datetime)(msc / 1000);
   return TimeToString(t, TIME_DATE | TIME_SECONDS) + "." + StringFormat("%03d", (int)(msc % 1000));
  }

string DayName(datetime t)
  {
   MqlDateTime d;
   TimeToStruct(t, d);
   string n[7] = {"Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"};
   return n[d.day_of_week];
  }

datetime HourStart(datetime t) { return t - (t % 3600); }

string D(double v, int dg) { return DoubleToString(v, dg); }

void AppendLine(const string file, const string header, const string line)
  {
   string path = RR_FOLDER + "\\" + file;
   int h = FileOpen(path, FILE_READ | FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_SHARE_READ | FILE_SHARE_WRITE);
   if(h == INVALID_HANDLE)
     {
      Print("RuleRecorder: cannot open ", path, " error ", GetLastError());
      return;
     }
   if(FileSize(h) == 0)
      FileWriteString(h, header + "\r\n");
   FileSeek(h, 0, SEEK_END);
   FileWriteString(h, line + "\r\n");
   FileClose(h);
  }

double GVGet(const string name, double def)
  {
   if(GlobalVariableCheck(name))
      return GlobalVariableGet(name);
   return def;
  }

//+------------------------------------------------------------------+
void ResetHour(int i, datetime hs)
  {
   g_s[i].hour             = hs;
   g_s[i].h_ticks          = 0;
   g_s[i].h_spread_sum     = 0;
   g_s[i].h_spread_min     = DBL_MAX;
   g_s[i].h_spread_max     = 0;
   g_s[i].h_spread_pct_sum = 0;
   g_s[i].h_normal_n       = 0;
   g_s[i].h_normal_sum     = 0;
   g_s[i].h_normal_abs_sum = 0;
   g_s[i].h_up             = 0;
   g_s[i].h_down           = 0;
   g_s[i].h_spikes         = 0;
   g_s[i].h_spike_sum      = 0;
  }

void FlushHour(int i)
  {
   if(g_s[i].hour == 0)
      return;
   if(g_s[i].h_ticks > 0)
     {
      int dg = g_s[i].digits;
      double n    = (double)g_s[i].h_ticks;
      double nn   = (g_s[i].h_normal_n > 0) ? (double)g_s[i].h_normal_n : 1.0;
      double avgSpike = (g_s[i].h_spikes > 0) ? g_s[i].h_spike_sum / (double)g_s[i].h_spikes : 0.0;
      string line = g_s[i].name + "," +
                    TimeToString(g_s[i].hour, TIME_DATE | TIME_MINUTES) + "," +
                    DayName(g_s[i].hour) + "," +
                    IntegerToString(g_s[i].h_ticks) + "," +
                    D(g_s[i].h_spread_sum / n, 2) + "," +
                    D(g_s[i].h_spread_min, 2) + "," +
                    D(g_s[i].h_spread_max, 2) + "," +
                    D(g_s[i].h_spread_pct_sum / n, 5) + "," +
                    IntegerToString(g_s[i].h_normal_n) + "," +
                    D(g_s[i].h_normal_sum / nn, dg + 3) + "," +
                    D(g_s[i].h_normal_abs_sum / nn, dg + 3) + "," +
                    IntegerToString(g_s[i].h_up) + "," +
                    IntegerToString(g_s[i].h_down) + "," +
                    IntegerToString(g_s[i].h_spikes) + "," +
                    D(avgSpike, dg);
      AppendLine("spread_hours.csv",
                 "symbol,hour_start_server,weekday,ticks,spread_avg_points,spread_min_points,spread_max_points,spread_avg_pct,normal_moves,drift_per_tick,avg_abs_move,up_moves,down_moves,spikes,avg_spike_move",
                 line);
     }
   g_s[i].hour = 0;
  }

//+------------------------------------------------------------------+
void WriteRaw(int i, const MqlTick &tk)
  {
   datetime tt  = (datetime)(tk.time_msc / 1000);
   datetime day = tt - (tt % 86400);
   if(g_s[i].raw_handle == INVALID_HANDLE || day != g_s[i].raw_day)
     {
      if(g_s[i].raw_handle != INVALID_HANDLE)
         FileClose(g_s[i].raw_handle);
      g_s[i].raw_handle = INVALID_HANDLE;
      MqlDateTime d;
      TimeToStruct(day, d);
      string fn = RR_FOLDER + "\\ticks_" + g_s[i].tag + "_" + StringFormat("%04d%02d%02d", d.year, d.mon, d.day) + ".csv";
      int h = FileOpen(fn, FILE_READ | FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_SHARE_READ);
      if(h == INVALID_HANDLE)
        {
         Print("RuleRecorder: cannot open raw tick file ", fn, " error ", GetLastError());
         g_s[i].raw = false;
         return;
        }
      if(FileSize(h) == 0)
         FileWriteString(h, "time_msc,bid,ask,flags\r\n");
      FileSeek(h, 0, SEEK_END);
      g_s[i].raw_handle = h;
      g_s[i].raw_day    = day;
     }
   g_s[i].raw_written = true;
   FileWriteString(g_s[i].raw_handle,
                   IntegerToString(tk.time_msc) + "," + D(tk.bid, g_s[i].digits) + "," +
                   D(tk.ask, g_s[i].digits) + "," + IntegerToString((long)tk.flags) + "\r\n");
  }

//+------------------------------------------------------------------+
void ProcessTick(int i, const MqlTick &tk)
  {
   double bid = tk.bid;
   double ask = tk.ask;
   if(bid <= 0 || ask <= 0)
      return;

   datetime tt = (datetime)(tk.time_msc / 1000);
   datetime hs = HourStart(tt);
   if(g_s[i].hour != hs)
     {
      FlushHour(i);
      ResetHour(i, hs);
     }

   double spr = (ask - bid) / g_s[i].point;
   double mid = (ask + bid) / 2.0;
   g_s[i].h_ticks++;
   g_s[i].h_spread_sum += spr;
   if(spr < g_s[i].h_spread_min) g_s[i].h_spread_min = spr;
   if(spr > g_s[i].h_spread_max) g_s[i].h_spread_max = spr;
   if(mid > 0) g_s[i].h_spread_pct_sum += (ask - bid) / mid * 100.0;

   if(g_s[i].raw)
      WriteRaw(i, tk);

   if(!g_s[i].have_last)
     {
      g_s[i].last_bid  = bid;
      g_s[i].have_last = true;
      return;
     }

   double mv  = bid - g_s[i].last_bid;
   double amv = MathAbs(mv);
   g_s[i].last_bid = bid;
   if(mv == 0.0)
      return;                       // ask-only change: counted for spread, not as a move

   g_s[i].ticks_since_spike++;

   bool spike = false;
   if(g_s[i].kind != 0 && g_s[i].normal_n >= 200 && g_s[i].ema_abs > 0)
     {
      if(amv > InpSpikeFactor * g_s[i].ema_abs)
        {
         if(g_s[i].kind == 1 && mv > 0)  spike = true;
         if(g_s[i].kind == -1 && mv < 0) spike = true;
         if(g_s[i].kind == 2)            spike = true;
        }
     }

   if(spike)
     {
      double secs = (g_s[i].last_spike_msc > 0) ? (double)(tk.time_msc - g_s[i].last_spike_msc) / 1000.0 : -1.0;
      string line = g_s[i].name + "," + TimeMs(tk.time_msc) + "," + IntegerToString(tk.time_msc) + "," +
                    DayName(tt) + "," +
                    D(bid - mv, g_s[i].digits) + "," + D(bid, g_s[i].digits) + "," +
                    D(mv, g_s[i].digits) + "," + D(mv / g_s[i].point, 1) + "," +
                    D((bid - mv) != 0 ? mv / (bid - mv) * 100.0 : 0.0, 4) + "," +
                    D(g_s[i].ema_abs, g_s[i].digits + 3) + "," + D(amv / g_s[i].ema_abs, 1) + "," +
                    IntegerToString(g_s[i].ticks_since_spike) + "," + D(secs, 1) + "," + D(spr, 2);
      AppendLine("spikes.csv",
                 "symbol,time_server,time_msc,weekday,bid_before,bid_after,move,move_points,move_pct,normal_move_avg,size_vs_normal,ticks_since_last_spike,seconds_since_last_spike,spread_points",
                 line);
      g_s[i].spikes_total++;
      g_s[i].h_spikes++;
      g_s[i].h_spike_sum += mv;
      g_s[i].ticks_since_spike = 0;
      g_s[i].last_spike_msc    = tk.time_msc;
      GlobalVariableSet(RR_GV + "sp_" + g_s[i].tag, (double)g_s[i].spikes_total);
     }
   else
     {
      g_s[i].h_normal_n++;
      g_s[i].h_normal_sum     += mv;
      g_s[i].h_normal_abs_sum += amv;
      if(mv > 0) g_s[i].h_up++;
      else       g_s[i].h_down++;
      if(g_s[i].normal_n < 200)
         g_s[i].ema_abs = (g_s[i].ema_abs * (double)g_s[i].normal_n + amv) / (double)(g_s[i].normal_n + 1);
      else
         g_s[i].ema_abs = 0.995 * g_s[i].ema_abs + 0.005 * amv;
      g_s[i].normal_n++;
     }
  }

//+------------------------------------------------------------------+
void PullTicks(int i)
  {
   MqlTick t[];
   int got = CopyTicks(g_s[i].name, t, COPY_TICKS_ALL, (ulong)g_s[i].last_msc, 5000);
   if(got <= 0)
      return;
   int seenAtLast = 0;
   for(int k = 0; k < got; k++)
     {
      if(t[k].time_msc < g_s[i].last_msc)
         continue;
      if(t[k].time_msc == g_s[i].last_msc)
        {
         seenAtLast++;
         if(seenAtLast <= g_s[i].same_msc_seen)
            continue;
        }
      ProcessTick(i, t[k]);
     }
   long lastm = t[got - 1].time_msc;
   int cnt = 0;
   for(int k = got - 1; k >= 0 && t[k].time_msc == lastm; k--)
      cnt++;
   g_s[i].last_msc      = lastm;
   g_s[i].same_msc_seen = cnt;
  }

//--- seed the "normal move" size from recent history so spikes are caught from the start
void SeedNormal(int i)
  {
   MqlTick t[];
   int got = CopyTicks(g_s[i].name, t, COPY_TICKS_ALL, 0, 3000);
   if(got < 500)
      return;
   double a[];
   ArrayResize(a, got);
   int m = 0;
   for(int k = 1; k < got; k++)
     {
      double mv = MathAbs(t[k].bid - t[k - 1].bid);
      if(mv > 0)
         a[m++] = mv;
     }
   if(m < 400)
      return;
   ArrayResize(a, m);
   ArraySort(a);
   int keep = (int)(m * 0.98);       // drop the biggest 2% (the spikes)
   double s = 0;
   for(int k = 0; k < keep; k++)
      s += a[k];
   g_s[i].ema_abs  = s / keep;
   g_s[i].normal_n = 200;
  }

//+------------------------------------------------------------------+
void WriteSpecs()
  {
   string header = "date_server,symbol,digits,point,contract_size,vol_min,vol_step,vol_max,spread_now_points,spread_floating,stops_level,"
                   "swap_mode,swap_long,swap_short,triple_swap_day,swap_sun,swap_mon,swap_tue,swap_wed,swap_thu,swap_fri,swap_sat,"
                   "tick_value,tick_size,margin_initial,trade_mode,bid,ask";
   for(int i = 0; i < g_ns; i++)
     {
      string s = g_s[i].name;
      int dg = g_s[i].digits;
      string line = TimeToString(TimeCurrent(), TIME_DATE | TIME_MINUTES) + "," + s + "," +
                    IntegerToString(dg) + "," + D(g_s[i].point, dg) + "," +
                    D(SymbolInfoDouble(s, SYMBOL_TRADE_CONTRACT_SIZE), 2) + "," +
                    D(SymbolInfoDouble(s, SYMBOL_VOLUME_MIN), 2) + "," +
                    D(SymbolInfoDouble(s, SYMBOL_VOLUME_STEP), 2) + "," +
                    D(SymbolInfoDouble(s, SYMBOL_VOLUME_MAX), 2) + "," +
                    IntegerToString(SymbolInfoInteger(s, SYMBOL_SPREAD)) + "," +
                    IntegerToString(SymbolInfoInteger(s, SYMBOL_SPREAD_FLOAT)) + "," +
                    IntegerToString(SymbolInfoInteger(s, SYMBOL_TRADE_STOPS_LEVEL)) + "," +
                    EnumToString((ENUM_SYMBOL_SWAP_MODE)SymbolInfoInteger(s, SYMBOL_SWAP_MODE)) + "," +
                    D(SymbolInfoDouble(s, SYMBOL_SWAP_LONG), 4) + "," +
                    D(SymbolInfoDouble(s, SYMBOL_SWAP_SHORT), 4) + "," +
                    EnumToString((ENUM_DAY_OF_WEEK)SymbolInfoInteger(s, SYMBOL_SWAP_ROLLOVER3DAYS)) + "," +
                    D(SymbolInfoDouble(s, SYMBOL_SWAP_SUNDAY), 2) + "," +
                    D(SymbolInfoDouble(s, SYMBOL_SWAP_MONDAY), 2) + "," +
                    D(SymbolInfoDouble(s, SYMBOL_SWAP_TUESDAY), 2) + "," +
                    D(SymbolInfoDouble(s, SYMBOL_SWAP_WEDNESDAY), 2) + "," +
                    D(SymbolInfoDouble(s, SYMBOL_SWAP_THURSDAY), 2) + "," +
                    D(SymbolInfoDouble(s, SYMBOL_SWAP_FRIDAY), 2) + "," +
                    D(SymbolInfoDouble(s, SYMBOL_SWAP_SATURDAY), 2) + "," +
                    D(SymbolInfoDouble(s, SYMBOL_TRADE_TICK_VALUE), 6) + "," +
                    D(SymbolInfoDouble(s, SYMBOL_TRADE_TICK_SIZE), dg) + "," +
                    D(SymbolInfoDouble(s, SYMBOL_MARGIN_INITIAL), 2) + "," +
                    EnumToString((ENUM_SYMBOL_TRADE_MODE)SymbolInfoInteger(s, SYMBOL_TRADE_MODE)) + "," +
                    D(SymbolInfoDouble(s, SYMBOL_BID), dg) + "," + D(SymbolInfoDouble(s, SYMBOL_ASK), dg);
      AppendLine("specs.csv", header, line);
     }
  }

//+------------------------------------------------------------------+
//| Swap: watch every open position (TIMI's included) for swap changes|
//+------------------------------------------------------------------+
void CheckSwaps()
  {
   int total = PositionsTotal();
   ulong  nt[];
   double ns[];
   ArrayResize(nt, total);
   ArrayResize(ns, total);
   int m = 0;
   for(int p = 0; p < total; p++)
     {
      ulong tk = PositionGetTicket(p);
      if(tk == 0)
         continue;
      double sw = PositionGetDouble(POSITION_SWAP);
      int idx = -1;
      for(int q = 0; q < ArraySize(g_posTicket); q++)
         if(g_posTicket[q] == tk) { idx = q; break; }
      if(idx >= 0 && MathAbs(sw - g_posSwap[idx]) > 1e-9)
        {
         string sym = PositionGetString(POSITION_SYMBOL);
         long ptype = PositionGetInteger(POSITION_TYPE);
         datetime now = TimeCurrent();
         string line = TimeToString(now, TIME_DATE | TIME_SECONDS) + "," + DayName(now) + "," +
                       IntegerToString((long)tk) + "," + sym + "," + (ptype == POSITION_TYPE_BUY ? "buy" : "sell") + "," +
                       D(PositionGetDouble(POSITION_VOLUME), 2) + "," +
                       D(g_posSwap[idx], 2) + "," + D(sw, 2) + "," + D(sw - g_posSwap[idx], 2) + "," +
                       TimeToString((datetime)PositionGetInteger(POSITION_TIME), TIME_DATE | TIME_SECONDS) + "," +
                       IntegerToString(PositionGetInteger(POSITION_MAGIC));
         AppendLine("swaps.csv",
                    "time_server,weekday,position,symbol,side,volume,swap_before,swap_after,swap_charged,opened_server,magic",
                    line);
         g_swapCount++;
         GlobalVariableSet(RR_GV + "swaps", (double)g_swapCount);
        }
      nt[m] = tk;
      ns[m] = sw;
      m++;
     }
   ArrayResize(nt, m);
   ArrayResize(ns, m);
   ArrayResize(g_posTicket, m);
   ArrayResize(g_posSwap, m);
   for(int k = 0; k < m; k++)
     {
      g_posTicket[k] = nt[k];
      g_posSwap[k]   = ns[k];
     }
  }

//+------------------------------------------------------------------+
//| Fills: queued here, written on the timer once history is ready   |
//+------------------------------------------------------------------+
void OnTradeTransaction(const MqlTradeTransaction &trans, const MqlTradeRequest &request, const MqlTradeResult &result)
  {
   if(trans.type != TRADE_TRANSACTION_DEAL_ADD || trans.deal == 0)
      return;
   int n = ArraySize(g_pendDeal);
   ArrayResize(g_pendDeal, n + 1);
   ArrayResize(g_pendTries, n + 1);
   g_pendDeal[n]  = trans.deal;
   g_pendTries[n] = 0;
  }

bool WriteFill(ulong deal, bool lastTry)
  {
   if(!HistoryDealSelect(deal))
      return false;
   long dtype = HistoryDealGetInteger(deal, DEAL_TYPE);
   if(dtype != DEAL_TYPE_BUY && dtype != DEAL_TYPE_SELL)
      return true;                                   // balance or other deal: nothing to log
   string sym    = HistoryDealGetString(deal, DEAL_SYMBOL);
   long   entry  = HistoryDealGetInteger(deal, DEAL_ENTRY);
   long   reason = HistoryDealGetInteger(deal, DEAL_REASON);
   long   dmsc   = HistoryDealGetInteger(deal, DEAL_TIME_MSC);
   double price  = HistoryDealGetDouble(deal, DEAL_PRICE);
   double vol    = HistoryDealGetDouble(deal, DEAL_VOLUME);
   double comm   = HistoryDealGetDouble(deal, DEAL_COMMISSION);
   double fee    = HistoryDealGetDouble(deal, DEAL_FEE);
   double swp    = HistoryDealGetDouble(deal, DEAL_SWAP);
   double prof   = HistoryDealGetDouble(deal, DEAL_PROFIT);
   double dsl    = HistoryDealGetDouble(deal, DEAL_SL);
   double dtp    = HistoryDealGetDouble(deal, DEAL_TP);
   ulong  order  = (ulong)HistoryDealGetInteger(deal, DEAL_ORDER);
   ulong  posid  = (ulong)HistoryDealGetInteger(deal, DEAL_POSITION_ID);
   long   magic  = HistoryDealGetInteger(deal, DEAL_MAGIC);

   double req = 0;
   bool haveOrder = (order > 0 && HistoryOrderSelect(order));
   if(!haveOrder && !lastTry)
      return false;                                  // order not in history yet; try next second
   if(haveOrder)
      req = HistoryOrderGetDouble(order, ORDER_PRICE_OPEN);

   double point = SymbolInfoDouble(sym, SYMBOL_POINT);
   int    dg    = (int)SymbolInfoInteger(sym, SYMBOL_DIGITS);
   if(point <= 0) point = 0.00001;

   //--- quote at the moment of the fill
   double qb = 0, qa = 0;
   MqlTick qt[];
   long fromq = dmsc - 5000;
   if(fromq < 0) fromq = 0;
   int got = CopyTicksRange(sym, qt, COPY_TICKS_ALL, (ulong)fromq, (ulong)dmsc);
   if(got > 0) { qb = qt[got - 1].bid; qa = qt[got - 1].ask; }

   //--- the price the trade should have filled at
   double expected = 0;
   string from = "";
   if(reason == DEAL_REASON_SL && dsl > 0)      { expected = dsl; from = "stop_loss"; }
   else if(reason == DEAL_REASON_TP && dtp > 0) { expected = dtp; from = "take_profit"; }
   else if(req > 0)                             { expected = req; from = "order_price"; }
   else if(qb > 0)                              { expected = (dtype == DEAL_TYPE_BUY) ? qa : qb; from = "quote"; }

   double slip = 0;                                  // positive = worse for the trader
   if(expected > 0)
      slip = (dtype == DEAL_TYPE_BUY) ? (price - expected) / point : (expected - price) / point;

   string ent = "in";
   if(entry == DEAL_ENTRY_OUT)    ent = "out";
   if(entry == DEAL_ENTRY_INOUT)  ent = "reverse";
   if(entry == DEAL_ENTRY_OUT_BY) ent = "close_by";

   string line = TimeMs(dmsc) + "," + IntegerToString(dmsc) + "," + sym + "," +
                 IntegerToString((long)deal) + "," + IntegerToString((long)order) + "," + IntegerToString((long)posid) + "," +
                 IntegerToString(magic) + "," + (dtype == DEAL_TYPE_BUY ? "buy" : "sell") + "," + ent + "," +
                 EnumToString((ENUM_DEAL_REASON)reason) + "," + D(vol, 2) + "," +
                 D(price, dg) + "," + D(expected, dg) + "," + from + "," + D(slip, 1) + "," +
                 D(qb, dg) + "," + D(qa, dg) + "," + D((qa > 0 && qb > 0) ? (qa - qb) / point : 0.0, 1) + "," +
                 D(comm, 2) + "," + D(fee, 2) + "," + D(swp, 2) + "," + D(prof, 2);
   AppendLine("fills.csv",
              "time_server,time_msc,symbol,deal,order,position,magic,side,entry,reason,volume,price,expected_price,expected_from,slip_points_worse,bid_at_fill,ask_at_fill,spread_points_at_fill,commission,fee,swap,profit",
              line);
   g_fillCount++;
   GlobalVariableSet(RR_GV + "fills", (double)g_fillCount);
   return true;
  }

void ProcessPendingFills()
  {
   int n = ArraySize(g_pendDeal);
   if(n == 0)
      return;
   HistorySelect(TimeCurrent() - 7 * 86400, TimeCurrent() + 3600);
   ulong  keepD[];
   int    keepT[];
   int    m = 0;
   ArrayResize(keepD, n);
   ArrayResize(keepT, n);
   for(int k = 0; k < n; k++)
     {
      g_pendTries[k]++;
      bool lastTry = (g_pendTries[k] >= 30);
      bool done = WriteFill(g_pendDeal[k], lastTry);
      if(!done && !lastTry)
        {
         keepD[m] = g_pendDeal[k];
         keepT[m] = g_pendTries[k];
         m++;
        }
     }
   ArrayResize(g_pendDeal, m);
   ArrayResize(g_pendTries, m);
   for(int k = 0; k < m; k++)
     {
      g_pendDeal[k]  = keepD[k];
      g_pendTries[k] = keepT[k];
     }
  }

//+------------------------------------------------------------------+
//| Progress on the chart, in status.txt, and one alert when READY   |
//+------------------------------------------------------------------+
void UpdateStatus()
  {
   double days = g_secs / 86400.0;
   bool ready = (days >= InpTargetDays);
   string txt = "TIMI Rule Recorder: recording. It places no trades.\n";
   txt += "Days recorded: " + D(days, 1) + " of " + IntegerToString(InpTargetDays) + "\n";
   for(int i = 0; i < g_ns; i++)
     {
      if(g_s[i].kind == 0 || g_s[i].auto_added)
         continue;
      txt += g_s[i].name + " spikes: " + IntegerToString(g_s[i].spikes_total) + " of " + IntegerToString(InpTargetSpikes) + "\n";
      if(g_s[i].spikes_total < InpTargetSpikes)
         ready = false;
     }
   txt += "Swap charges logged: " + IntegerToString(g_swapCount) + "\n";
   txt += "Fills logged: " + IntegerToString(g_fillCount) + "\n";
   //--- v1.10 switch symbols
   double swDays = (g_swStart > 0) ? (double)(TimeCurrent() - g_swStart) / 86400.0 : 0.0;
   bool allTicks = (g_autoCount > 0);
   for(int i = 0; i < g_ns; i++)
      if(g_s[i].auto_added && !g_s[i].raw_written)
         allTicks = false;
   bool swReady = (swDays >= SW_DAYS && allTicks);
   txt += "Switch symbols: " + IntegerToString(g_autoCount) + " found, day " + D(MathMin(swDays, SW_DAYS), 1) + " of 5\n";
   if(swReady)
      txt += "SWITCH DATA READY: send the TIMI_Rules folder to Claude.\n";
   if(ready)
      txt += "READY: send the TIMI_Rules folder to Claude.\n";
   else
      txt += "Not ready yet. Keep MT5 running.\n";
   Comment(txt);

   int h = FileOpen(RR_FOLDER + "\\status.txt", FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_SHARE_READ);
   if(h != INVALID_HANDLE)
     {
      FileWriteString(h, txt);
      FileClose(h);
     }

   if(swReady && !g_swReadyShown)
     {
      g_swReadyShown = true;
      GlobalVariableSet(RR_GV + "sw_ready", 1.0);
      Alert("TIMI Rule Recorder: SWITCH DATA READY. Send the TIMI_Rules folder to Claude.");
     }

   if(ready && !g_readyShown)
     {
      g_readyShown = true;
      GlobalVariableSet(RR_GV + "ready", 1.0);
      Alert("TIMI Rule Recorder is READY. Send the TIMI_Rules folder to Claude.");
     }
  }

//+------------------------------------------------------------------+
//| v1.10: symbol helpers                                            |
//+------------------------------------------------------------------+
bool IsFlip(string name)
  {
   string s = name;
   StringToLower(s);
   return (StringFind(s, "flip") >= 0);
  }

bool IsSwitchFamily(string name)
  {
   string s = name;
   StringToLower(s);
   if(StringFind(s, "drift switch") >= 0)      return true;
   if(StringFind(s, "volatility switch") >= 0) return true;
   if(StringFind(s, "vol switch") >= 0)        return true;
   if(StringFind(s, "flip") >= 0)              return true;
   if(StringFind(s, "dsi") == 0)               return true;   // short names such as DSI10
   if(StringFind(s, "vsi") == 0)               return true;   // short names such as VSI Low
   return false;
  }

int FindSym(string name)
  {
   for(int i = 0; i < g_ns; i++)
      if(g_s[i].name == name)
         return i;
   return -1;
  }

bool AddSymbol(string name, bool raw, bool autoAdded)
  {
   if(name == "" || FindSym(name) >= 0)
      return false;
   if(!SymbolSelect(name, true))
     {
      Print("RuleRecorder: symbol not found on this account, skipped: ", name);
      return false;
     }
   int k = g_ns;
   ArrayResize(g_s, k + 1);
   g_s[k].name   = name;
   g_s[k].tag    = MakeTag(name);
   g_s[k].kind   = 0;
   if(StringFind(name, "Boom") >= 0)  g_s[k].kind = 1;
   if(StringFind(name, "Crash") >= 0) g_s[k].kind = -1;
   if(StringFind(name, "Jump") >= 0)  g_s[k].kind = 2;
   if(IsFlip(name))                   g_s[k].kind = 2;   // Flip spikes go both ways
   g_s[k].auto_added  = autoAdded;
   g_s[k].raw_written = false;
   g_s[k].raw = raw;
   g_s[k].point  = SymbolInfoDouble(name, SYMBOL_POINT);
   if(g_s[k].point <= 0) g_s[k].point = 0.00001;
   g_s[k].digits = (int)SymbolInfoInteger(name, SYMBOL_DIGITS);
   MqlTick last;
   if(SymbolInfoTick(name, last) && last.time_msc > 0)
      g_s[k].last_msc = last.time_msc;
   else
      g_s[k].last_msc = (long)TimeCurrent() * 1000;
   g_s[k].same_msc_seen     = 1000000;   // skip everything at the start moment
   g_s[k].last_bid          = 0;
   g_s[k].have_last         = false;
   g_s[k].ema_abs           = 0;
   g_s[k].normal_n          = 0;
   g_s[k].ticks_since_spike = 0;
   g_s[k].last_spike_msc    = 0;
   g_s[k].spikes_total      = (long)GVGet(RR_GV + "sp_" + g_s[k].tag, 0);
   g_s[k].hour              = 0;
   g_s[k].raw_handle        = INVALID_HANDLE;
   g_s[k].raw_day           = 0;
   ResetHour(k, 0);
   if(g_s[k].kind != 0)
      SeedNormal(k);
   g_ns++;
   return true;
  }

//+------------------------------------------------------------------+
int OnInit()
  {
   FolderCreate(RR_FOLDER);
   string parts[];
   int n = StringSplit(InpSymbols, ',', parts);
   string rawp[];
   int nr = StringSplit(InpRawSymbols, ',', rawp);

   g_ns = 0;
   ArrayResize(g_s, 0);
   for(int i = 0; i < n; i++)
     {
      string name = Trim(parts[i]);
      bool raw = false;
      for(int r = 0; r < nr; r++)
         if(Trim(rawp[r]) == name)
            raw = true;
      AddSymbol(name, raw, false);
     }

   //--- v1.10: find Drift Switch, Volatility Switch and Flip symbols by name, save all their ticks
   g_autoCount = 0;
   int total = SymbolsTotal(false);
   for(int j = 0; j < total; j++)
     {
      string sn = SymbolName(j, false);
      if(!IsSwitchFamily(sn))
         continue;
      int have = FindSym(sn);
      if(have >= 0)
        {
         g_s[have].raw        = true;   // already listed: still save its ticks
         g_s[have].auto_added = true;
         g_autoCount++;
         Print("RuleRecorder: auto-added ", sn, " (already listed, ticks now saved)");
         continue;
        }
      if(AddSymbol(sn, true, true))
        {
         g_autoCount++;
         Print("RuleRecorder: auto-added ", sn);
        }
     }
   if(g_autoCount == 0)
      Print("RuleRecorder: no Drift Switch, Volatility Switch or Flip symbols on this account");

   //--- separate 5-day clock for the switch symbols, kept across restarts
   if(GlobalVariableCheck(RR_GV + "sw_start"))
      g_swStart = (datetime)GlobalVariableGet(RR_GV + "sw_start");
   else
     {
      g_swStart = TimeCurrent();
      GlobalVariableSet(RR_GV + "sw_start", (double)g_swStart);
     }
   g_swReadyShown = (GVGet(RR_GV + "sw_ready", 0) > 0.5);

   g_secs       = GVGet(RR_GV + "secs", 0);
   g_swapCount  = (long)GVGet(RR_GV + "swaps", 0);
   g_fillCount  = (long)GVGet(RR_GV + "fills", 0);
   g_readyShown = (GVGet(RR_GV + "ready", 0) > 0.5);
   g_lastTimer  = TimeLocal();

   //--- remember swaps already on open positions, so only new charges are logged
   ArrayResize(g_posTicket, 0);
   ArrayResize(g_posSwap, 0);
   CheckSwaps();

   WriteSpecs();
   MqlDateTime d;
   TimeToStruct(TimeCurrent(), d);
   g_specDay = d.year * 10000 + d.mon * 100 + d.day;

   EventSetTimer(1);
   Print("RuleRecorder: started on ", g_ns, " symbols. Files in MQL5\\Files\\", RR_FOLDER);
   UpdateStatus();
   return(INIT_SUCCEEDED);
  }

void OnDeinit(const int reason)
  {
   EventKillTimer();
   for(int i = 0; i < g_ns; i++)
     {
      FlushHour(i);
      if(g_s[i].raw_handle != INVALID_HANDLE)
         FileClose(g_s[i].raw_handle);
      g_s[i].raw_handle = INVALID_HANDLE;
     }
   GlobalVariableSet(RR_GV + "secs", g_secs);
   Comment("");
  }

void OnTimer()
  {
   //--- count recording time (a gap longer than 10 s, like MT5 being closed, is not counted)
   datetime nowL = TimeLocal();
   double step = (double)(nowL - g_lastTimer);
   if(step > 0 && step <= 10)
      g_secs += step;
   g_lastTimer = nowL;

   for(int i = 0; i < g_ns; i++)
      PullTicks(i);

   CheckSwaps();
   ProcessPendingFills();

   datetime now = TimeCurrent();
   for(int i = 0; i < g_ns; i++)
      if(g_s[i].hour != 0 && now >= g_s[i].hour + 3660)   // a minute of grace for late ticks
         FlushHour(i);

   for(int i = 0; i < g_ns; i++)
      if(g_s[i].raw_handle != INVALID_HANDLE)
         FileFlush(g_s[i].raw_handle);

   MqlDateTime d;
   TimeToStruct(now, d);
   int dayKey = d.year * 10000 + d.mon * 100 + d.day;
   if(dayKey != g_specDay)
     {
      g_specDay = dayKey;
      WriteSpecs();
     }

   static int beat = 0;
   beat++;
   if(beat % 10 == 0)
     {
      GlobalVariableSet(RR_GV + "secs", g_secs);
      UpdateStatus();
     }
  }

void OnTick() { }
//+------------------------------------------------------------------+
