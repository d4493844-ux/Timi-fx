//+------------------------------------------------------------------+
//| TIMI_IBS_US100.mq5                                               |
//| The one idea that passed all three gates of the edge_gate test.  |
//|                                                                  |
//| What it does, in plain words:                                    |
//|  - Watches US Tech 100 during the New York cash session          |
//|    (09:30 to 16:00 New York time).                               |
//|  - At 15:55 New York it works out where today's price sits in    |
//|    today's range: IBS = (price - low) / (high - low).            |
//|  - If price is in the bottom 20% of the day's range (IBS < 0.2)  |
//|    it buys. It never sells short.                                |
//|  - It sells at 15:55 New York the next trading day, and buys     |
//|    again straight away if that day also closed near its low.     |
//|  - A far-away safety stop (8% below entry) is there only for a   |
//|    crash; the tested rule had no stop.                           |
//|                                                                  |
//| Values are baked in from the test. Only the risk can be changed. |
//| Attach it to the US Tech 100 chart (any timeframe).              |
//| Deriv MT5 server time is GMT; New York time is worked out here,  |
//| including the US summer-time change.                             |
//+------------------------------------------------------------------+
#property copyright "TIMI-FX"
#property version   "1.00"

#include <Trade/Trade.mqh>

input double RiskPercent = 0.5;   // account % moved by one typical day (1.6% move in US Tech 100)

// ---- baked values (from the edge_gate test, do not change without re-testing)
const double IBS_LEVEL        = 0.20;    // buy when the day closed in its bottom 20%
const double TYPICAL_MOVE_PCT = 1.6;     // typical one-day move of a trade, % of price
const double SAFETY_STOP_PCT  = 8.0;     // crash-only stop, % below entry
const double MAX_SPREAD_PTS   = 4.0;     // skip the entry if the spread is wider than 4 index points
const int    SERVER_UTC_OFFSET_HOURS = 0; // Deriv MT5 server runs on GMT
const long   MAGIC            = 26122601;
const int    SESSION_OPEN_MIN = 9 * 60 + 30;   // 09:30 New York
const int    DECIDE_MIN       = 15 * 60 + 55;  // 15:55 New York
const int    DECIDE_END_MIN   = 15 * 60 + 59;  // decide between 15:55 and 15:59

CTrade trade;
int    lastDecisionDay = -1;   // New York day-of-year of the last decision, so we act once a day

//--- US daylight saving: 2nd Sunday of March 02:00 to 1st Sunday of November 02:00 (local)
int NthSunday(int year, int month, int n)
{
   MqlDateTime d; d.year = year; d.mon = month; d.day = 1; d.hour = 0; d.min = 0; d.sec = 0;
   datetime t = StructToTime(d);
   TimeToStruct(t, d);
   int first = (7 - d.day_of_week) % 7 + 1;      // day of month of the first Sunday
   return first + 7 * (n - 1);
}

bool IsUsDst(datetime utc)
{
   MqlDateTime u; TimeToStruct(utc, u);
   int y = u.year;
   MqlDateTime s; s.year = y; s.mon = 3;  s.day = NthSunday(y, 3, 2);  s.hour = 7; s.min = 0; s.sec = 0; // 02:00 EST = 07:00 UTC
   MqlDateTime e; e.year = y; e.mon = 11; e.day = NthSunday(y, 11, 1); e.hour = 6; e.min = 0; e.sec = 0; // 02:00 EDT = 06:00 UTC
   datetime ds = StructToTime(s), de = StructToTime(e);
   return (utc >= ds && utc < de);
}

datetime NowUtc()   { return TimeCurrent() - SERVER_UTC_OFFSET_HOURS * 3600; }
datetime ToNy(datetime utc) { return utc - (IsUsDst(utc) ? 4 : 5) * 3600; }
datetime NyToServer(datetime ny)
{
   // try both offsets and keep the one that maps back correctly
   datetime u = ny + 5 * 3600;
   if(IsUsDst(u)) u = ny + 4 * 3600;
   return u + SERVER_UTC_OFFSET_HOURS * 3600;
}

int MinuteOfDay(datetime t) { MqlDateTime d; TimeToStruct(t, d); return d.hour * 60 + d.min; }
int DayOfYear(datetime t)   { MqlDateTime d; TimeToStruct(t, d); return d.year * 1000 + d.day_of_year; }

//--- today's 09:30-15:55 New York high, low and last price from M5 bars
bool TodayRange(datetime nyNow, double &hi, double &lo, double &last)
{
   MqlDateTime d; TimeToStruct(nyNow, d);
   d.hour = 9; d.min = 30; d.sec = 0;
   datetime nyOpen = StructToTime(d);
   datetime srvOpen = NyToServer(nyOpen);
   datetime srvNow  = TimeCurrent();
   MqlRates r[];
   int n = CopyRates(_Symbol, PERIOD_M5, srvOpen, srvNow, r);
   if(n < 60) return false;          // need most of the session (78 bars on a full day)
   hi = -DBL_MAX; lo = DBL_MAX;
   for(int i = 0; i < n; i++)
   {
      if(r[i].time < srvOpen) continue;
      hi = MathMax(hi, r[i].high);
      lo = MathMin(lo, r[i].low);
   }
   last = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   hi = MathMax(hi, last); lo = MathMin(lo, last);
   return (hi > lo);
}

bool HavePosition(datetime &openTime)
{
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong tk = PositionGetTicket(i);
      if(tk == 0) continue;
      if(PositionGetString(POSITION_SYMBOL) == _Symbol && PositionGetInteger(POSITION_MAGIC) == MAGIC)
      {
         openTime = (datetime)PositionGetInteger(POSITION_TIME);
         return true;
      }
   }
   return false;
}

void CloseMine()
{
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong tk = PositionGetTicket(i);
      if(tk == 0) continue;
      if(PositionGetString(POSITION_SYMBOL) == _Symbol && PositionGetInteger(POSITION_MAGIC) == MAGIC)
         trade.PositionClose(tk);
   }
}

double LotsForRisk(double price)
{
   double eq   = AccountInfoDouble(ACCOUNT_EQUITY);
   double tv   = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_VALUE);
   double ts   = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
   double step = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP);
   double vmin = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN);
   double vmax = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MAX);
   if(tv <= 0 || ts <= 0 || step <= 0) return 0;
   double moneyPerPricePerLot = tv / ts;                    // account money per 1.0 price move per lot
   double typicalMove = price * TYPICAL_MOVE_PCT / 100.0;    // index points
   double lots = (eq * RiskPercent / 100.0) / (typicalMove * moneyPerPricePerLot);
   lots = MathFloor(lots / step) * step;
   if(lots < vmin) return 0;                                 // account too small for this risk
   return MathMin(lots, vmax);
}

int OnInit()
{
   trade.SetExpertMagicNumber(MAGIC);
   trade.SetDeviationInPoints(50);
   PrintFormat("TIMI_IBS_US100 started on %s, risk %.2f%% per typical day", _Symbol, RiskPercent);
   return INIT_SUCCEEDED;
}

void OnTick()
{
   datetime ny = ToNy(NowUtc());
   int m = MinuteOfDay(ny);
   if(m < DECIDE_MIN || m > DECIDE_END_MIN) return;
   int today = DayOfYear(ny);
   if(today == lastDecisionDay) return;

   // 1) close yesterday's position (any position opened on an earlier New York day)
   datetime ot;
   if(HavePosition(ot) && DayOfYear(ToNy(ot - SERVER_UTC_OFFSET_HOURS * 3600)) != today)
      CloseMine();

   // 2) decide today's entry
   double hi, lo, last;
   if(!TodayRange(ny, hi, lo, last)) { lastDecisionDay = today; Print("IBS: not enough bars today, no decision"); return; }
   double ibs = (last - lo) / (hi - lo);
   double ask = SymbolInfoDouble(_Symbol, SYMBOL_ASK), bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   lastDecisionDay = today;
   PrintFormat("IBS %.3f (high %.2f low %.2f price %.2f)", ibs, hi, lo, last);
   if(ibs >= IBS_LEVEL) return;
   if(HavePosition(ot)) return;
   if(ask - bid > MAX_SPREAD_PTS) { PrintFormat("IBS buy skipped: spread %.2f too wide", ask - bid); return; }
   double lots = LotsForRisk(ask);
   if(lots <= 0) { Print("IBS buy skipped: lot size below the minimum for this risk"); return; }
   double sl = NormalizeDouble(ask * (1.0 - SAFETY_STOP_PCT / 100.0), _Digits);
   if(!trade.Buy(lots, _Symbol, ask, sl, 0, "TIMI IBS"))
      PrintFormat("IBS buy failed: %d", GetLastError());
}
//+------------------------------------------------------------------+
