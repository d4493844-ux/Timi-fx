//+------------------------------------------------------------------+
//| TIMI_ExitManager2.mq5                                              |
//| Family H exit for TIMI-FX (doc sections H3, H4, H7)               |
//|                                                                   |
//| Runs on one chart beside the TIMI EA. It leaves every trade alone |
//| until the trade's open profit reaches A (phase 1 stays with the   |
//| TIMI EA: entry, initial stop, decay exit, spike clock, size).     |
//| From A on (phase 2) it removes the take profit, locks the stop    |
//| into profit, trails the best price, and takes profit when the     |
//| move fades. Same rules for BUY and SELL.                          |
//|                                                                   |
//| For each trade in phase 2 it sets the terminal global variable    |
//| TXM_A_<position id> = 1, so the TIMI EA can skip its own clock,   |
//| decay close and take profit for that trade (see the report).      |
//|                                                                   |
//| v2.20 adds the signal life (half-life) calculator for Boom and    |
//| Crash trades on the exposed side (SELL Boom, BUY Crash). Every 5   |
//| seconds, before the hand-off, it works out the chance the trade    |
//| lives until it is safe - until the hand-off level, or until TIMI's |
//| clock ends - from three live measures: the grind, how often spikes |
//| come, and how big they are. Below 50% the signal is spent and the  |
//| trade is closed where it stands. Twin: research/analysis_checker/  |
//| signal_life.py, which also replays the rule on the trade log.      |
//|                                                                   |
//| v2.21, from the Dec 27-29 live logs:                              |
//|  - no path left: a SELL that cannot get back to break-even before |
//|    TIMI's clock, even with no more spikes, is closed now. It can   |
//|    only finish as a loss, and waiting only leaves it open to a     |
//|    second spike (the $27 and $24 losses on Dec 29 were both this). |
//|  - the grind is Deriv's fair grind (spike rate x average spike),   |
//|    not the last 10 minutes of ticks, which read near zero once and |
//|    closed a fresh trade.                                           |
//|  - Boom 500 buys are closed as soon as they open (you banned them; |
//|    the server ban is not live yet). Switch: InpBanBoom500Buy.      |
//|                                                                   |
//| v2.22: a trade no measured spike can reach is held, not closed.    |
//|  With the grind now exactly fair, pace is exactly zero when no     |
//|  spike exceeds the cushion, and that fell through to the pace test |
//|  and closed winning trades.                                        |
//+------------------------------------------------------------------+
#property copyright "Mobtech"
#property version   "2.22"
#property description "TIMI-FX exit: let winners run, close Boom/Crash trades whose signal life is spent"

#include <Trade\Trade.mqh>

#define CLS_BOOM   0
#define CLS_CRASH  1
#define CLS_JUMP   2
#define CLS_STEP   3
#define CLS_VOL    4
#define CLS_VSI    5
#define CLS_FX     6

#define RING       8192
#define MAXSPIKES  200

//--- Which positions
input group "Which positions to manage"
input long   InpMagic            = 110011;  // Magic number of TIMI trades (-1 = EVERY position, manual trades included)
input string InpSymbols          = "";      // Only these symbols, comma separated (empty = all)
input bool   InpDemoOnly         = true;    // Act only on a demo account (set false after the demo run)
input bool   InpDryRun           = false;   // Only log what it would do, change nothing
input int    InpTimerMs          = 250;     // How often it checks, in milliseconds

//--- Phase 2, all instruments
input group "Phase 2 start and trail (all instruments)"
input double InpActivateR        = 1.0;     // A: start phase 2 at this open profit, in R (non-spike symbols)
input double InpFallbackR_ATR    = 1.0;     // R when a trade has no usable stop, in ATR
input double InpExtraCostPoints  = 0;       // Cost added to the spread, in points
input bool   InpRemoveTP         = true;    // Remove the take profit in phase 2
input double InpTrailATR         = 3.0;     // d: trail distance, in ATR
input int    InpATRPeriod        = 14;      // ATR period
input ENUM_TIMEFRAMES InpSynthATRTF = PERIOD_M1; // ATR bars for synthetic indices
input ENUM_TIMEFRAMES InpFxATRTF    = PERIOD_M5; // ATR bars for forex and gold (use the signal's bar size)
input bool   InpAgeFromActivation = false; // Age limits count from phase-2 start, not from the open
input int    InpMinModifySec     = 1;       // Seconds between stop changes on one trade
input int    InpSlippagePoints   = 50;      // Allowed slippage on a market close, in points

//--- Boom and Crash
input group "Boom and Crash"
input bool   InpBCActivateOnGap  = true;    // Boom/Crash: take over at median spike + cost, not at 1R
input int    InpGapPercentile    = 90;      // C2: stage-2 cushion percentile (90 = past 9 spikes in 10)
input bool   InpBCKeepTP         = true;    // Boom/Crash: keep TIMI's take profit as the stage-2 target
input bool   InpBCTargetFromGap  = true;    // Boom/Crash exposed: pull the take profit in to the MEASURED average jump
input double InpBCTargetMult     = 1.0;     // ...times this (1.0 = one average jump of profit)
input int    InpBCPhase1MaxMin   = 5;       // Exposed side: close if stage 1 is not reached in this many minutes
input bool   InpBCPhase1Act      = false;   // ...act on it (false = log only, decide from the log first)
input double InpSpikeMult        = 5.0;     // A tick move above this x median tick move is a spike
input double InpGapFallbackATR   = 1.0;     // G when fewer than 10 spikes are measured, in ATR
input int    InpSeedHours        = 24;      // Hours of tick history read at start to measure spikes
input int    InpBCMaxMinShort    = 30;      // Phase-2 age limit, exposed side, sizes 300 to 600 (minutes)
input int    InpBCMaxMinLong     = 45;      // Phase-2 age limit, exposed side, sizes 900 and 1000 (minutes)
input int    InpBCMaxMinProt     = 60;      // Phase-2 age limit, protected side (minutes)
input bool   InpBCCloseOnSpike   = true;    // Close on a spike in the trade's favour
input bool   InpBCSpeedFade      = false;   // Speed-fade take profit (OFF: Deriv fixes the drift, so it cannot fade)
input double InpStallMin         = 3.0;     // Boom/Crash EXPOSED side only: close if best has not improved for this many minutes (0 = off)
input double InpStallMinOther    = 0.0;     // Every other symbol and the protected side (0 = off, their own fade tests apply)

//--- Speed fade
input group "Speed fade (Boom, Crash, Volatility, Jump, VSI)"
input int    InpFadeTicks        = 60;      // Window L, in ticks
input double InpFadeZ            = -1.0;    // Fade when drift z is below this
input int    InpFadePersist      = 20;      // ...for this many ticks in a row
input int    InpSigmaTicks       = 600;     // Ticks used to measure tick volatility

//--- Volatility, Step, VSI
input group "Volatility, Step and VSI indices"
input double InpStepER           = 0.2;     // Step: fade when efficiency ratio is below this
input int    InpStepERTicks      = 60;      // Step: efficiency ratio window, in ticks
input int    InpStepPersist      = 20;      // Step: ...for this many ticks in a row
input int    InpContMaxMin       = 45;      // Phase-2 age limit, Volatility, Step, VSI (set to 3x the signal's hold, minutes)
input int    InpVSIShortSec      = 60;      // VSI: short volatility window, seconds
input int    InpVSILongSec       = 900;     // VSI: long volatility window, seconds
input double InpVSIVolRatio      = 0.7;     // VSI: fade when short/long volatility is below this
input int    InpVSIPersistSec    = 60;      // VSI: ...for this many seconds

//--- Jump
input group "Jump indices"
input double InpJumpMult         = 5.0;     // A tick move above this x median tick move is a jump
input bool   InpJumpCloseOnJump  = true;    // Close on a jump in the trade's favour
input int    InpJumpMaxMin       = 30;      // Phase-2 age limit (minutes)
input int    InpJumpShortSec     = 60;      // Short volatility window, seconds
input int    InpJumpLongSec      = 600;     // Long volatility window, seconds
input double InpJumpVolRatio     = 0.7;     // Fade when short/long volatility is below this
input int    InpJumpPersistSec   = 30;      // ...for this many seconds after a jump

//--- Forex and gold
input group "Forex and gold"
input int    InpFxShortBars      = 5;       // Short volatility window, 1-minute bars
input int    InpFxLongBars       = 60;      // Long volatility window, 1-minute bars
input double InpFxVolRatio       = 0.6;     // Fade when short/long volatility is below this
input int    InpFxVolPersist     = 3;       // ...for this many bars in a row
input double InpFxER             = 0.2;     // Fade when the efficiency ratio is below this
input int    InpFxERBars         = 10;      // Efficiency ratio window, 1-minute bars
input int    InpFxERPersist      = 3;       // ...for this many bars in a row
input int    InpFxMaxMin         = 240;     // Phase-2 age limit (minutes)
input int    InpFxCloseHour      = -1;      // Close phase-2 trades at this server hour (-1 = off), e.g. before rollover
input int    InpFxCloseMinute    = 50;      // ...and this minute

//--- Signal life
input group "Signal life (half-life calculator), Boom and Crash exposed side"
input bool   InpLife             = true;    // Close a SELL Boom / BUY Crash once its signal life is spent
input bool   InpLifeAct          = true;    // ...act on it (false = log only)
input double InpLifeSurvivePct   = 50;      // Spent when its chance of reaching safety is below this %
input double InpLifeClock500Min  = 8.3;     // TIMI's phase-1 clock on a 500 index, minutes (scaled for 300/600/900/1000)
input int    InpLifeCheckSec     = 5;       // Seconds between readings
input int    InpLifeMinSpikes    = 20;      // Spikes that must be measured before it acts
input int    InpLifePaceTicks    = 600;     // Ticks used to measure the grind
input bool   InpLifeLogCSV       = true;    // Write readings to MQL5\Files\TIMI_SignalLife_log.csv
input double InpLifePathR        = 0.0;     // No path left when even its best case by the clock is below this many R (0 = break-even)
input bool   InpBanBoom500Buy    = true;    // Close any Boom 500 BUY as soon as it opens (costs the spread)

//--- Report fills back to the system
input group "Report fills to Supabase"
input bool   InpReport           = true;    // Send every closed trade back to the system
input string InpReportUrl         = "https://pedbupgjxlcumidwoktc.supabase.co/functions/v1/timi-analysis"; // Endpoint
input string InpReportKey         = "";     // x-timi-key - type it in the Inputs tab, it is kept out of the public repo
input int    InpReportRetries     = 5;      // Attempts per fill before giving up

//--- Log
input group "Log"
input bool   InpLogCSV           = true;    // Write every exit to MQL5\Files\TIMI_ExitManager_log.csv

//+------------------------------------------------------------------+
class CSym
  {
public:
   string            name;
   int               cls;
   int               spikeN;
   int               spikeDir;      // +1 Boom, -1 Crash, 0 none
   int               atrH;
   long              lastMsc;
   int               seenAtLast;
   double            px[RING];
   long              tm[RING];
   bool              spk[RING];
   int               head;
   int               count;
   double            medAbs;
   int               sinceMed;
   double            spikes[MAXSPIKES];
   long              spMs[MAXSPIKES]; // when each measured spike happened, for the spike rate
   int               nSpikes;
   int               spHead;
   double            gapG;          // C2 cushion: InpGapPercentile of measured spikes
   double            gapMed;        // C1 cushion: median measured spike
   double            gapMean;       // target: the average jump, which is what the drift
                                    // between two jumps is worth on a fair instrument
   bool              seeded;
                     CSym(void)
     {
      name = ""; cls = CLS_FX; spikeN = 0; spikeDir = 0; atrH = INVALID_HANDLE;
      lastMsc = 0; seenAtLast = 0; head = -1; count = 0; medAbs = 0; sinceMed = 0;
      nSpikes = 0; spHead = -1; gapG = 0; gapMed = 0; gapMean = 0; seeded = false;
     }
   int               Idx(int back) { return (head - back + RING * 4) % RING; }
  };

class CPos
  {
public:
   ulong             ticket;
   long              ident;
   string            sym;
   int               si;            // index into g_syms
   int               s;             // +1 BUY, -1 SELL
   double            entry;
   double            R;
   bool              exposed;       // SELL Boom, BUY Crash
   bool              prot;          // BUY Boom, SELL Crash
   bool              running;       // phase 2
   datetime          openTime;
   long              openMsc;       // open time in ms: ticks before it are ignored
   datetime          actTime;
   double            best;
   datetime          bestTime;      // when best last improved - the stall clock
   double            atrAct;
   double            k;             // vol-trail scale
   double            cost;
   double            gapG;          // C2 in price terms
   double            gapMed;        // C1 in price terms
   double            c1;            // activation level, price distance from entry
   double            c2;            // stage-2 level, price distance from entry
   bool              p1Warned;      // phase-1 cap already logged once
   double            slNow;         // current stop, refreshed every timer pass
   long              lifeNextMsc;   // next signal-life reading
   long              lifeLogMin;    // last minute of age written to the life log
   double            lifeSurv;      // last reading: chance of reaching safety, 0..1
   double            lifeHL;        // last reading: half-life in minutes
   bool              lifeWarned;    // spent already printed once (log-only mode)
   bool              tpSet;         // measured target already applied to this position
   double            lastStop;
   int               fadeCnt;
   int               erCnt;
   long              volFadeStart;
   bool              jumpArmed;
   int               fxVolCnt;
   int               fxERCnt;
   datetime          lastBar;
   datetime          lastModify;
   bool              closeReq;
   string            closeWhy;
   bool              closeSent;
   bool              seen;
   int               missing;
                     CPos(void)
     {
      ticket = 0; ident = 0; sym = ""; si = -1; s = 0; entry = 0; R = 0; exposed = false; prot = false;
      running = false; openTime = 0; openMsc = 0; actTime = 0; best = 0; atrAct = 0; k = 0; cost = 0; gapG = 0;
      gapMed = 0; c1 = 0; c2 = 0; p1Warned = false; tpSet = false;
      slNow = 0; lifeNextMsc = 0; lifeLogMin = -1; lifeSurv = -1; lifeHL = -1; lifeWarned = false;
      bestTime = 0; lastStop = 0; fadeCnt = 0; erCnt = 0; volFadeStart = 0; jumpArmed = false; fxVolCnt = 0;
      fxERCnt = 0; lastBar = 0; lastModify = 0; closeReq = false; closeWhy = ""; closeSent = false; seen = false; missing = 0;
     }
  };

CSym   *g_syms[];
CPos   *g_pos[];
CTrade  g_trade;

// Outbound queue for fill reports.
//
// OnTradeTransaction runs on the terminal's own thread and MQL5 warns against long
// operations there; a WebRequest is a blocking network call, so sending from inside it
// could stall order handling. The transaction handler only builds the payload and
// queues it, and OnTimer drains one per pass.
string  g_qBody[];
int     g_qTries[];
#define QUEUE_FILE "TIMI_ExitManager_queue.txt"
bool    g_act = true;       // false = log only
string  g_filter[];
string  g_lifeLine = "";    // latest signal-life reading, shown on the chart

//+------------------------------------------------------------------+
int OnInit()
  {
   g_act = !InpDryRun;
   if(InpDemoOnly && AccountInfoInteger(ACCOUNT_TRADE_MODE) != ACCOUNT_TRADE_MODE_DEMO)
     {
      g_act = false;
      Print("TIMI_ExitManager2: this is not a demo account and InpDemoOnly is true, so it will only log.");
     }
   if(StringLen(InpSymbols) > 0)
     {
      StringSplit(InpSymbols, ',', g_filter);
      for(int i = 0; i < ArraySize(g_filter); i++)
        {
         StringTrimLeft(g_filter[i]);
         StringTrimRight(g_filter[i]);
        }
     }
   g_trade.SetDeviationInPoints(InpSlippagePoints);
   QueueLoad();
   EventSetMillisecondTimer(MathMax(50, InpTimerMs));
   if(InpReport && InpReportKey == "")
      Print("TIMI_ExitManager2: WARNING - InpReportKey is empty, so fill reports will be refused. Type the key in the Inputs tab.");
   Print("TIMI_ExitManager2 started. Acting: ", (g_act ? "yes" : "no, log only"),
         ". Signal life: ", (InpLife ? (InpLifeAct ? "on" : "log only") : "off"),
         ". Boom 500 buy ban: ", (InpBanBoom500Buy ? "on" : "off"));
   return(INIT_SUCCEEDED);
  }

void OnDeinit(const int reason)
  {
   EventKillTimer();
   for(int i = 0; i < ArraySize(g_syms); i++)
     {
      if(g_syms[i].atrH != INVALID_HANDLE) IndicatorRelease(g_syms[i].atrH);
      delete g_syms[i];
     }
   for(int i = 0; i < ArraySize(g_pos); i++) delete g_pos[i];
   ArrayResize(g_syms, 0);
   ArrayResize(g_pos, 0);
   Comment("");
  }

void OnTick() { }

//+------------------------------------------------------------------+
//| Symbol classes                                                    |
//+------------------------------------------------------------------+
int ParseN(string u)
  {
   int n = 0; bool inNum = false;
   for(int i = 0; i < StringLen(u); i++)
     {
      ushort c = StringGetCharacter(u, i);
      if(c >= '0' && c <= '9') { n = n * 10 + (c - '0'); inNum = true; }
      else if(inNum) break;
     }
   return n;
  }

int Classify(string sym, int &spikeN, int &spikeDir)
  {
   string u = sym;
   StringToUpper(u);
   spikeN = 0; spikeDir = 0;
   if(StringFind(u, "BOOM") >= 0)  { spikeN = ParseN(u); spikeDir = 1;  return CLS_BOOM; }
   if(StringFind(u, "CRASH") >= 0) { spikeN = ParseN(u); spikeDir = -1; return CLS_CRASH; }
   if(StringFind(u, "JUMP") >= 0)  return CLS_JUMP;
   if(StringFind(u, "STEP") >= 0)  return CLS_STEP;
   if(StringFind(u, "SWITCH") >= 0 || StringFind(u, "VSI") >= 0 || StringFind(u, "DSI") >= 0 || StringFind(u, "DRIFT") >= 0) return CLS_VSI;
   if(StringFind(u, "VOLATILITY") >= 0 || StringFind(u, "(1S)") >= 0) return CLS_VOL;
   return CLS_FX;
  }

string ClsName(int c)
  {
   switch(c)
     {
      case CLS_BOOM:  return "Boom";
      case CLS_CRASH: return "Crash";
      case CLS_JUMP:  return "Jump";
      case CLS_STEP:  return "Step";
      case CLS_VOL:   return "Volatility";
      case CLS_VSI:   return "VSI/DSI";
     }
   return "Forex/gold";
  }

bool Wanted(string sym)
  {
   if(ArraySize(g_filter) == 0) return true;
   for(int i = 0; i < ArraySize(g_filter); i++)
      if(g_filter[i] == sym) return true;
   return false;
  }

//+------------------------------------------------------------------+
//| Tick store                                                        |
//+------------------------------------------------------------------+
double SpikeMult(CSym *S) { return (S.cls == CLS_JUMP ? InpJumpMult : InpSpikeMult); }

void UpdateMedian(CSym *S)
  {
   int n = MathMin(S.count - 1, InpSigmaTicks);
   if(n < 20) return;
   double a[];
   ArrayResize(a, n);
   for(int i = 0; i < n; i++) a[i] = MathAbs(S.px[S.Idx(i)] - S.px[S.Idx(i + 1)]);
   ArraySort(a);
   S.medAbs = a[n / 2];
  }

// Two cushions from one spike sample. C1 (median) is the point where the trade has
// made back a typical spike and the stop can come off risk; C2 (InpGapPercentile) is
// where it has made back nine spikes in ten and the trail can start. One input cannot
// give both, and the ladder needs both.
void UpdateGap(CSym *S)
  {
   if(S.spikeDir == 0 || S.nSpikes < 10) { S.gapG = 0; S.gapMed = 0; S.gapMean = 0; return; }
   double a[];
   ArrayResize(a, S.nSpikes);
   for(int i = 0; i < S.nSpikes; i++) a[i] = S.spikes[i];
   ArraySort(a);
   int p = MathMax(0, MathMin(100, InpGapPercentile));
   S.gapG   = a[(int)MathFloor(p / 100.0 * (S.nSpikes - 1))];
   S.gapMed = a[(int)MathFloor(0.50     * (S.nSpikes - 1))];
   double sum = 0;
   for(int i = 0; i < S.nSpikes; i++) sum += a[i];
   S.gapMean = sum / S.nSpikes;
  }

// returns the move of this tick (0 when the bid did not change); sets isSpike
double AddTick(CSym *S, double bid, long msc, bool &isSpike)
  {
   isSpike = false;
   double d = 0;
   if(S.count > 0)
     {
      d = bid - S.px[S.head];
      if(d == 0) return 0;
      if(S.medAbs > 0 && MathAbs(d) > SpikeMult(S) * S.medAbs)
        {
         isSpike = true;
         if(S.spikeDir != 0 && d * S.spikeDir > 0)
           {
            S.spHead = (S.spHead + 1) % MAXSPIKES;
            S.spikes[S.spHead] = MathAbs(d);
            S.spMs[S.spHead]   = msc;
            if(S.nSpikes < MAXSPIKES) S.nSpikes++;
           }
        }
     }
   S.head = (S.head + 1) % RING;
   S.px[S.head]  = bid;
   S.tm[S.head]  = msc;
   S.spk[S.head] = isSpike;
   if(S.count < RING) S.count++;
   S.sinceMed++;
   if(S.medAbs <= 0 || S.sinceMed >= 200)
     {
      UpdateMedian(S);
      UpdateGap(S);
      S.sinceMed = 0;
     }
   return d;
  }

// RMS of non-spike tick moves over the last n moves
double TickSigma(CSym *S, int n)
  {
   n = MathMin(n, S.count - 1);
   double s2 = 0; int m = 0;
   for(int i = 0; i < n; i++)
     {
      if(S.spk[S.Idx(i)]) continue;
      double d = S.px[S.Idx(i)] - S.px[S.Idx(i + 1)];
      s2 += d * d; m++;
     }
   if(m < 10) return 0;
   return MathSqrt(s2 / m);
  }

// sum of non-spike tick moves over the last L moves
// Spike ticks are excluded from the sum, so the count of moves actually added is
// returned too. Dividing by sqrt(L) when fewer than L moves were summed understates
// the z score and makes the fade fire less often than the setting says.
double DriftNoSpike(CSym *S, int L, int &used)
  {
   double sum = 0;
   used = 0;
   for(int i = 0; i < L; i++)
     {
      if(S.spk[S.Idx(i)]) continue;
      sum += S.px[S.Idx(i)] - S.px[S.Idx(i + 1)];
      used++;
     }
   return sum;
  }

double EffRatio(CSym *S, int L)
  {
   double path = 0;
   for(int i = 0; i < L; i++) path += MathAbs(S.px[S.Idx(i)] - S.px[S.Idx(i + 1)]);
   if(path <= 0) return 1;
   return MathAbs(S.px[S.Idx(0)] - S.px[S.Idx(L)]) / path;
  }

// realized volatility per second over the last sec seconds (all moves, jumps included)
double TimeVol(CSym *S, int sec)
  {
   if(S.count < 3) return 0;
   long now = S.tm[S.head];
   long from = now - (long)sec * 1000;
   if(S.tm[S.Idx(S.count - 1)] > from) return 0;   // not enough history yet
   double s2 = 0;
   for(int i = 0; i < S.count - 1; i++)
     {
      if(S.tm[S.Idx(i)] <= from) break;
      double d = S.px[S.Idx(i)] - S.px[S.Idx(i + 1)];
      s2 += d * d;
     }
   return MathSqrt(s2 / sec);
  }

double BarStd(string sym, int bars)
  {
   double c[];
   if(CopyClose(sym, PERIOD_M1, 1, bars + 1, c) != bars + 1) return 0;
   double s2 = 0;
   for(int i = 1; i <= bars; i++) { double d = c[i] - c[i - 1]; s2 += d * d; }
   return MathSqrt(s2 / bars);
  }

double BarER(string sym, int bars)
  {
   double c[];
   if(CopyClose(sym, PERIOD_M1, 1, bars + 1, c) != bars + 1) return 1;
   double path = 0;
   for(int i = 1; i <= bars; i++) path += MathAbs(c[i] - c[i - 1]);
   if(path <= 0) return 1;
   return MathAbs(c[bars] - c[0]) / path;
  }

double ATRNow(CSym *S)
  {
   if(S.atrH == INVALID_HANDLE)
     {
      ENUM_TIMEFRAMES tf = (S.cls == CLS_FX ? InpFxATRTF : InpSynthATRTF);
      S.atrH = iATR(S.name, tf, InpATRPeriod);
      if(S.atrH == INVALID_HANDLE) return 0;
     }
   double b[];
   if(CopyBuffer(S.atrH, 0, 1, 1, b) != 1) return 0;
   return b[0];
  }

int SymIndex(string sym)
  {
   for(int i = 0; i < ArraySize(g_syms); i++)
      if(g_syms[i].name == sym) return i;
   CSym *S = new CSym();
   S.name = sym;
   int n, dir;
   S.cls = Classify(sym, n, dir);
   S.spikeN = n; S.spikeDir = dir;
   SymbolSelect(sym, true);
   int k = ArraySize(g_syms);
   ArrayResize(g_syms, k + 1);
   g_syms[k] = S;
   Print("TIMI_ExitManager2: managing ", sym, " as ", ClsName(S.cls));
   return k;
  }

void Seed(CSym *S)
  {
   MqlTick t[];
   long from = ((long)TimeCurrent() - (long)InpSeedHours * 3600) * 1000;
   S.seeded = true;                                  // one attempt only; live ticks fill in after
   int n = CopyTicks(S.name, t, COPY_TICKS_INFO, (ulong)from, 300000);
   if(n <= 0) return;
   bool sp;
   for(int i = 0; i < n; i++) AddTick(S, t[i].bid, t[i].time_msc, sp);
   S.lastMsc = t[n - 1].time_msc;
   S.seenAtLast = 0;
   for(int i = n - 1; i >= 0 && t[i].time_msc == S.lastMsc; i--) S.seenAtLast++;
   UpdateMedian(S);
   UpdateGap(S);
   S.seeded = true;
  }


//+------------------------------------------------------------------+
//| Position state                                                    |
//+------------------------------------------------------------------+
string GV(string tag, long ident) { return "TXM_" + tag + "_" + IntegerToString(ident); }

void ClearGV(long ident)
  {
   string tags[] = {"R", "A", "L", "T", "ATR", "K", "B", "C", "G", "M", "C1", "C2", "BT", "HL", "LF"};
   for(int i = 0; i < ArraySize(tags); i++)
      if(GlobalVariableCheck(GV(tags[i], ident))) GlobalVariableDel(GV(tags[i], ident));
  }

int PosIndexByIdent(long ident)
  {
   for(int i = 0; i < ArraySize(g_pos); i++)
      if(g_pos[i].ident == ident) return i;
   return -1;
  }

bool UseVolTrail(int cls) { return (cls == CLS_JUMP || cls == CLS_VSI || cls == CLS_FX); }

double ShortVol(CPos *P, CSym *S)
  {
   if(S.cls == CLS_JUMP) return TimeVol(S, InpJumpShortSec);
   if(S.cls == CLS_VSI)  return TimeVol(S, InpVSIShortSec);
   if(S.cls == CLS_FX)   return BarStd(S.name, InpFxShortBars);
   return 0;
  }

int AgeLimitMin(CPos *P, CSym *S)
  {
   switch(S.cls)
     {
      case CLS_BOOM:
      case CLS_CRASH:
         if(P.prot) return InpBCMaxMinProt;
         return (S.spikeN >= 900 ? InpBCMaxMinLong : InpBCMaxMinShort);
      case CLS_JUMP: return InpJumpMaxMin;
      case CLS_FX:   return InpFxMaxMin;
     }
   return InpContMaxMin;
  }

// R = initial stop distance; the position must be selected
void ComputeR(CPos *P, CSym *S)
  {
   if(GlobalVariableCheck(GV("R", P.ident)))
     {
      P.R = GlobalVariableGet(GV("R", P.ident));
      return;
     }
   double sl  = PositionGetDouble(POSITION_SL);
   double atr = ATRNow(S);
   double dist = (sl > 0 ? P.s * (P.entry - sl) : 0);   // positive when the stop is on the loss side
   if(dist > 0 && (atr <= 0 || dist > 0.2 * atr)) P.R = dist;
   else P.R = (atr > 0 ? InpFallbackR_ATR * atr : 0);
   if(P.R > 0) GlobalVariableSet(GV("R", P.ident), P.R);
  }

CPos *NewPos(ulong ticket, int si)
  {
   CSym *S = g_syms[si];
   CPos *P = new CPos();
   P.ticket   = ticket;
   P.ident    = PositionGetInteger(POSITION_IDENTIFIER);
   P.sym      = S.name;
   P.si       = si;
   P.s        = (PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY ? 1 : -1);
   P.entry    = PositionGetDouble(POSITION_PRICE_OPEN);
   P.openTime = (datetime)PositionGetInteger(POSITION_TIME);
   P.openMsc  = PositionGetInteger(POSITION_TIME_MSC);
   P.exposed  = (S.spikeDir != 0 && P.s == -S.spikeDir);
   P.prot     = (S.spikeDir != 0 && P.s == S.spikeDir);
   P.best     = P.entry;

   ComputeR(P, S);

   if(GlobalVariableCheck(GV("A", P.ident)))
     {
      P.running  = true;
      P.actTime  = (datetime)GlobalVariableGet(GV("T", P.ident));
      P.lastStop = GlobalVariableGet(GV("L", P.ident));
      P.atrAct   = GlobalVariableGet(GV("ATR", P.ident));
      P.k        = GlobalVariableGet(GV("K", P.ident));
      P.best     = GlobalVariableGet(GV("B", P.ident));
      // cost and gapG were not persisted before. Without them a recovered exposed
      // position computes lockDist = max(gapG, cost) = max(0, 0) and locks at entry,
      // which removes the gap floor - the one protection the exposed side has. The
      // stop cannot actually move backwards, because lastStop and curSL ratchet it,
      // so the exposure was the window between activation and the first successful
      // modify. Narrow, and the most expensive case there is.
      P.cost     = GlobalVariableGet(GV("C", P.ident));
      P.gapG     = GlobalVariableGet(GV("G", P.ident));
      P.gapMed   = GlobalVariableGet(GV("M",  P.ident));
      P.c1       = GlobalVariableGet(GV("C1", P.ident));
      P.c2       = GlobalVariableGet(GV("C2", P.ident));
      P.bestTime = (datetime)GlobalVariableGet(GV("BT", P.ident));
      if(P.exposed && P.gapG <= 0)
        {
         double a = ATRNow(S);
         if(a > 0) P.gapG = (S.gapG > 0 ? S.gapG : InpGapFallbackATR * a);
         PrintFormat("TIMI_ExitManager2: #%I64d recovered without a stored gap, re-measured G=%s",
                     P.ident, DoubleToString(P.gapG, 5));
        }
     }
   return P;
  }

void RequestClose(CPos *P, string why)
  {
   if(P.closeReq) return;
   P.closeReq = true;
   P.closeWhy = why;
  }

void Activate(CPos *P, CSym *S, const MqlTick &t, double cost)
  {
   P.running  = true;
   P.actTime  = (datetime)(t.time_msc / 1000);
   P.cost     = cost;
   P.atrAct   = ATRNow(S);
   if(P.atrAct <= 0) P.atrAct = P.R / MathMax(InpTrailATR, 0.0001);  // trail falls back to 1R
   P.k = 0;
   if(UseVolTrail(S.cls))
     {
      double sv = ShortVol(P, S);
      if(sv > 0) P.k = InpTrailATR * P.atrAct / sv;
     }
   P.bestTime = P.actTime;
   P.fadeCnt = 0; P.erCnt = 0; P.volFadeStart = 0; P.jumpArmed = (S.cls == CLS_VSI);
   P.fxVolCnt = 0; P.fxERCnt = 0; P.lastBar = 0;
   GlobalVariableSet(GV("A", P.ident), 1);
   GlobalVariableSet(GV("T", P.ident), (double)P.actTime);
   GlobalVariableSet(GV("ATR", P.ident), P.atrAct);
   GlobalVariableSet(GV("K", P.ident), P.k);
   GlobalVariableSet(GV("B", P.ident), P.best);
   GlobalVariableSet(GV("C", P.ident), P.cost);
   GlobalVariableSet(GV("G", P.ident), P.gapG);
   GlobalVariableSet(GV("M",  P.ident), P.gapMed);
   GlobalVariableSet(GV("C1", P.ident), P.c1);
   GlobalVariableSet(GV("C2", P.ident), P.c2);
   GlobalVariableSet(GV("BT", P.ident), (double)P.bestTime);
   PrintFormat("TIMI_ExitManager2: phase 2 on %s %s #%I64d, R=%s, C1=%s, C2=%s, ATR=%s%s",
               P.sym, (P.s > 0 ? "BUY" : "SELL"), P.ident,
               DoubleToString(P.R, 5), DoubleToString(P.c1, 5), DoubleToString(P.c2, 5),
               DoubleToString(P.atrAct, 5),
               (P.exposed ? ", exposed side" : (P.prot ? ", protected side" : "")));
  }

//+------------------------------------------------------------------+
//| Signal life (half-life calculator)                                |
//|                                                                   |
//| A SELL on Boom earns from the grind between spikes and dies when  |
//| one spike is bigger than the cushion left to its stop. Whether the |
//| signal is still alive is therefore one question: will this trade   |
//| live long enough to get safe? Safe means the hand-off level, where |
//| this EA locks the stop into profit, or the end of TIMI's clock,    |
//| where TIMI decides for itself - whichever comes first.             |
//|                                                                   |
//| Three live measures answer it, all from this symbol's own ticks:  |
//|  pace       grind in the trade's favour, minus the small spikes    |
//|             that knock it back without stopping it                 |
//|  spike rate spikes per second, over every spike measured           |
//|  spike size share of measured spikes bigger than the cushion       |
//| From those: time needed to get safe = distance / pace; deadly      |
//| spikes come at rate x share; the chance of living through the      |
//| window is exp(-rate x share x window). The half-life is the time   |
//| in which half of trades in this exact spot would be stopped.       |
//| Below 50% the trade is more likely to die than to get safe, so it  |
//| is closed where it stands. 50% is what "half" means, not a fitted  |
//| number. The average result of a trade is fixed by its entry on a   |
//| fair index; what this changes is how many losses run past the stop |
//| (see signal_life.py for the replay).                               |
//+------------------------------------------------------------------+
double SpikeRate(CSym *S)
  {
   if(S.nSpikes < 2 || S.count < 2) return 0;
   long first = S.spMs[0];
   for(int i = 1; i < S.nSpikes; i++) if(S.spMs[i] < first) first = S.spMs[i];
   long now = S.tm[S.head];
   double span = (double)(now - first) / 1000.0;
   if(span < 3600) return 0;                         // less than an hour measured: not yet
   return S.nSpikes / span;
  }

// grind in the trade's favour, price units per second, spikes left out
double GrindPace(CPos *P, CSym *S)
  {
   int L = MathMin(InpLifePaceTicks, S.count - 2);
   if(L < 60) return 0;
   int used = 0;
   double sum = DriftNoSpike(S, L, used);
   double span = (double)(S.tm[S.Idx(0)] - S.tm[S.Idx(L)]) / 1000.0;
   if(used < 30 || span <= 0) return 0;
   return P.s * sum / span;
  }

void LifeLog(CPos *P, double ageMin, double profR, double cushR, double needR,
             double pacePerMin, double ratePerMin, double hl, double surv, double windowMin, string action)
  {
   if(!InpLifeLogCSV) return;
   int h = FileOpen("TIMI_SignalLife_log.csv", FILE_READ | FILE_WRITE | FILE_CSV | FILE_ANSI | FILE_SHARE_READ, ',');
   if(h == INVALID_HANDLE) return;
   if(FileSize(h) == 0)
      FileWrite(h, "time", "symbol", "side", "position", "age_min", "profit_R", "cushion_R", "to_safe_R",
                "grind_per_min", "spikes_per_min", "half_life_min", "survive_pct", "window_min", "action");
   FileSeek(h, 0, SEEK_END);
   FileWrite(h, TimeToString(TimeCurrent(), TIME_DATE | TIME_SECONDS), P.sym, (P.s > 0 ? "BUY" : "SELL"),
             IntegerToString(P.ident), DoubleToString(ageMin, 2), DoubleToString(profR, 2), DoubleToString(cushR, 2),
             DoubleToString(needR, 2), DoubleToString(pacePerMin, 4), DoubleToString(ratePerMin, 4),
             DoubleToString(hl, 1), DoubleToString(surv * 100.0, 1), DoubleToString(windowMin, 2), action);
   FileClose(h);
  }

// One reading for one phase-1 trade on the exposed side. Returns true when it asked for
// a close. px is the price the trade would close at, safe the hand-off level in price.
bool LifeCheck(CPos *P, CSym *S, const MqlTick &t, double px, double safe)
  {
   if(!InpLife || P.R <= 0) return false;
   long now = t.time_msc;
   if(now < P.lifeNextMsc) return false;
   P.lifeNextMsc = now + (long)MathMax(1, InpLifeCheckSec) * 1000;
   if(S.nSpikes < InpLifeMinSpikes) return false;
   double lam = SpikeRate(S);
   if(lam <= 0) return false;
   // Deriv sets the grind so the index is fair: spike rate x average spike. The last
   // 10 minutes of ticks are logged beside it, but they are too noisy to act on.
   double meanJ = 0;
   for(int i = 0; i < S.nSpikes; i++) meanJ += S.spikes[i];
   meanJ /= S.nSpikes;
   double drift    = lam * meanJ;
   double measured = GrindPace(P, S);

   double prof    = P.s * (px - P.entry);
   double cushion = (P.slNow > 0 ? P.s * (px - P.slNow) : P.R + prof);
   double ageS    = (P.openMsc > 0 ? (double)(now - P.openMsc) / 1000.0 : (double)(TimeCurrent() - P.openTime));
   double clockS  = InpLifeClock500Min * 60.0 * (S.spikeN > 0 ? S.spikeN / 500.0 : 1.0);

   // the measured spike sizes against this trade's cushion
   int big = 0; double small = 0;
   for(int i = 0; i < S.nSpikes; i++)
     {
      if(S.spikes[i] > cushion) big++;
      else small += S.spikes[i];
     }
   double pbig = (double)big / S.nSpikes;
   small /= S.nSpikes;
   double pace = drift - lam * small;               // what the trade really gains per second
   double rate = lam * pbig;                        // spikes per second that would stop it
   double hl   = (rate > 0 ? MathLog(2.0) / rate / 60.0 : 9999.0);
   double need = safe - prof;
   double window = 0, surv = 1;
   // No path left: even with no more spikes, it cannot be back at break-even by the
   // clock, where TIMI closes it. It can only finish as a loss, so every second until
   // then is spike exposure that cannot end in a win.
   double leftS  = clockS - ageS;
   bool   noPath = (leftS > 0 && prof + drift * leftS < InpLifePathR * P.R && prof < safe);
   if(noPath)            surv = 0;
   else if(cushion <= 0) surv = 0;
   // Nothing measured can reach the stop, so the trade cannot be spiked out. pace is
   // exactly zero here (the fair grind net of every spike, and none of them is deadly),
   // which would otherwise fall through to "pace <= 0" and close a winning trade. With
   // 20 measured spikes a SELL sitting just short of the hand-off hit this 59% of the
   // time; at 200 spikes, 0.5%. It is safety, not exhaustion: hold it.
   else if(rate <= 0)    surv = 1;
   else if(need <= 0) surv = 1;
   else if(pace <= 0) surv = 0;
   else
     {
      double tNeed = need / pace;
      double left  = clockS - ageS;
      window = (left > 0 ? MathMin(tNeed, left) : tNeed);
      surv   = MathExp(-rate * window);
     }
   P.lifeSurv = surv;
   P.lifeHL   = hl;
   GlobalVariableSet(GV("HL", P.ident), hl);
   GlobalVariableSet(GV("LF", P.ident), surv * 100.0);
   g_lifeLine = StringFormat("%s #%I64d  %.0f%% chance to reach safety, half-life %.1f min",
                             P.sym, P.ident, surv * 100.0, hl);

   bool isSpent = (surv * 100.0 < InpLifeSurvivePct);
   double ageMin = ageS / 60.0;
   long   ageWhole = (long)MathFloor(ageMin);
   string action = (isSpent ? (noPath ? "no path" : "spent") : "watch");
   if(isSpent) action += (InpLifeAct && g_act ? ", close" : ", log only");
   // one line a minute while it watches, one line when it is first found spent
   if((isSpent && !P.lifeWarned) || ageWhole != P.lifeLogMin)
     {
      P.lifeLogMin = ageWhole;
      LifeLog(P, ageMin, prof / P.R, cushion / P.R, need / P.R, measured * 60.0, lam * 60.0, hl, surv, window / 60.0, action);
     }
   if(!isSpent) return false;
   if(InpLifeAct)
     {
      PrintFormat("TIMI_ExitManager2: %s #%I64d signal spent at %.1f min: %.0f%% chance to reach safety, half-life %.1f min, profit %.2f R",
                  P.sym, P.ident, ageMin, surv * 100.0, hl, prof / P.R);
      P.lifeWarned = true;
      RequestClose(P, noPath ? "signal spent: no path left" : "signal half-life spent");
      return true;
     }
   if(!P.lifeWarned)
     {
      P.lifeWarned = true;
      PrintFormat("TIMI_ExitManager2: %s #%I64d signal spent at %.1f min (log only): %.0f%% chance to reach safety",
                  P.sym, P.ident, ageMin, surv * 100.0);
     }
   return false;
  }


// one new tick for one position
void OnPosTick(CPos *P, CSym *S, const MqlTick &t, double move, bool isSpike)
  {
   if(P.closeReq || P.R <= 0) return;
   // Ticks from before the trade opened are not part of its history. The tick reader
   // resumes from the last tick it read, which can be from a much earlier trade, and on
   // a SELL opened after a spike the pre-spike prices looked like several R of profit:
   // phase 2 started at once, the stop was locked past the real price, and the trade was
   // closed in its first minute for the spread.
   if(P.openMsc > 0 && t.time_msc < P.openMsc) return;
   double px = (P.s > 0 ? t.bid : t.ask);           // price the trade would close at
   bool   improved = (P.s > 0 ? px > P.best : px < P.best);
   if(improved) { P.best = px; P.bestTime = (datetime)(t.time_msc / 1000); }
   // A spike is an event, not a fade. It knocks the price back and the grind needs time
   // to rebuild, so the stall window restarts rather than counting that as stagnation.
   if(isSpike) P.bestTime = (datetime)(t.time_msc / 1000);

   // Boom 500 buys are banned. Until the server stops sending them, close any that
   // opens at once: the spread is about $1, against about $11 a buy lost Dec 11-29.
   if(InpBanBoom500Buy && S.cls == CLS_BOOM && S.spikeN == 500 && P.s > 0 && !P.running)
     {
      RequestClose(P, "Boom 500 buy ban");
      return;
     }

   if(!P.running)
     {
      double point = SymbolInfoDouble(S.name, SYMBOL_POINT);
      double cost  = (t.ask - t.bid) + InpExtraCostPoints * point;
      double A     = InpActivateR * P.R;
      bool   spike = (S.cls == CLS_BOOM || S.cls == CLS_CRASH);

      if(spike)
        {
         double fb = InpGapFallbackATR * ATRNow(S);
         P.gapG   = (S.gapG   > 0 ? S.gapG   : fb);
         P.gapMed = (S.gapMed > 0 ? S.gapMed : fb);
         P.c1 = P.gapMed + cost;                     // stage 1: one typical spike back
         P.c2 = P.gapG   + cost;                     // stage 2: nine spikes in ten
         // Taking the MAX with 1R was the bug. With a stop near 1R and TIMI's clock
         // closing the trade first, max(1R, gap+cost) sat beyond anything the trade
         // ever reached, so phase 2 never started and every winner died on the clock
         // at a few dollars. The cushion is what makes a stop safe here, not 1R, so
         // the cushion is what the hand-off waits for.
         if(InpBCActivateOnGap) A = P.c1;
         else                   A = MathMax(A, P.c2);
        }
      else if(P.exposed)
        {
         P.gapG = (S.gapG > 0 ? S.gapG : InpGapFallbackATR * ATRNow(S));
         A = MathMax(A, P.gapG + cost);
        }

      // Exposed side with no cushion yet: every further minute is unprotected spike
      // exposure with nothing to show for it. Logged first so the decision to act comes
      // from the record rather than from an assumption about how fast the grind runs.
      if(spike && P.exposed && InpBCPhase1MaxMin > 0 &&
         (TimeCurrent() - P.openTime) / 60 >= InpBCPhase1MaxMin)
        {
         if(InpBCPhase1Act) { RequestClose(P, "phase-1 cap"); return; }
         if(!P.p1Warned)
           {
            P.p1Warned = true;
            PrintFormat("TIMI_ExitManager2: %s #%I64d past the %d-minute phase-1 cap with %s of %s to C1 (log only)",
                        P.sym, P.ident, InpBCPhase1MaxMin,
                        DoubleToString(P.s * (px - P.entry), 5), DoubleToString(A, 5));
           }
        }

      if(P.s * (px - P.entry) >= A) Activate(P, S, t, cost);
      else
        {
         // Not safe yet: is the signal still alive enough to get there?
         if(spike && P.exposed) LifeCheck(P, S, t, px, A);
         return;                                     // the rest of phase 1 belongs to the TIMI EA
        }
     }

   // favourable spike or jump: take it
   if(isSpike && move * P.s > 0)
     {
      if((S.cls == CLS_BOOM || S.cls == CLS_CRASH) && P.prot && InpBCCloseOnSpike) { RequestClose(P, "favourable spike"); return; }
      if(S.cls == CLS_JUMP && InpJumpCloseOnJump) { RequestClose(P, "favourable jump"); return; }
     }
   if(isSpike && S.cls == CLS_JUMP && move * P.s < 0) { P.jumpArmed = true; P.volFadeStart = 0; }

   // speed fade
   bool useZ = (S.cls == CLS_VOL || S.cls == CLS_JUMP || S.cls == CLS_VSI ||
                ((S.cls == CLS_BOOM || S.cls == CLS_CRASH) && InpBCSpeedFade));
   if(useZ && S.count > InpFadeTicks + 1)
     {
      double sig = TickSigma(S, InpSigmaTicks);
      if(sig > 0)
        {
         int used = 0;
         double drift = DriftNoSpike(S, InpFadeTicks, used);
         if(used >= 10)
           {
            double z = P.s * drift / (sig * MathSqrt((double)used));
            if(z < InpFadeZ) P.fadeCnt++; else P.fadeCnt = 0;
            if(P.fadeCnt >= InpFadePersist) { RequestClose(P, "speed fade"); return; }
           }
        }
     }

   // Step: efficiency ratio
   if(S.cls == CLS_STEP && S.count > InpStepERTicks + 1)
     {
      if(EffRatio(S, InpStepERTicks) < InpStepER) P.erCnt++; else P.erCnt = 0;
      if(P.erCnt >= InpStepPersist) { RequestClose(P, "efficiency fade"); return; }
     }

   // Jump (after a jump) and VSI: volatility fade
   if((S.cls == CLS_JUMP && P.jumpArmed) || S.cls == CLS_VSI)
     {
      int sw = (S.cls == CLS_JUMP ? InpJumpShortSec : InpVSIShortSec);
      int lw = (S.cls == CLS_JUMP ? InpJumpLongSec  : InpVSILongSec);
      double thr = (S.cls == CLS_JUMP ? InpJumpVolRatio : InpVSIVolRatio);
      int persist = (S.cls == CLS_JUMP ? InpJumpPersistSec : InpVSIPersistSec);
      double vs = TimeVol(S, sw), vl = TimeVol(S, lw);
      if(vs > 0 && vl > 0 && vs / vl < thr)
        {
         if(P.volFadeStart == 0) P.volFadeStart = t.time_msc;
         if(t.time_msc - P.volFadeStart >= (long)persist * 1000) { RequestClose(P, "volatility fade"); return; }
        }
      else P.volFadeStart = 0;
     }
  }

// once per timer pass for a running position: forex bar checks, age, then the stop
void Manage(CPos *P, CSym *S)
  {
   if(!P.running || P.closeReq) return;
   MqlTick t;
   if(!SymbolInfoTick(S.name, t)) return;

   if(S.cls == CLS_FX)
     {
      datetime bt = iTime(S.name, PERIOD_M1, 0);
      if(bt != P.lastBar && bt > P.actTime)
        {
         P.lastBar = bt;
         double vs = BarStd(S.name, InpFxShortBars), vl = BarStd(S.name, InpFxLongBars);
         if(vs > 0 && vl > 0 && vs / vl < InpFxVolRatio) P.fxVolCnt++; else P.fxVolCnt = 0;
         if(BarER(S.name, InpFxERBars) < InpFxER) P.fxERCnt++; else P.fxERCnt = 0;
         if(P.fxVolCnt >= InpFxVolPersist) { RequestClose(P, "volatility fade"); return; }
         if(P.fxERCnt  >= InpFxERPersist)  { RequestClose(P, "efficiency fade"); return; }
        }
      if(InpFxCloseHour >= 0)
        {
         MqlDateTime dt;
         TimeToStruct(TimeCurrent(), dt);
         if(dt.hour * 60 + dt.min >= InpFxCloseHour * 60 + InpFxCloseMinute) { RequestClose(P, "session close"); return; }
        }
     }

   // The inputs are labelled "Phase-2 age limit" but this counted from the open, so a
   // trade that took four minutes to reach +1R got four minutes less phase 2 than the
   // setting said. Both readings are defensible - counting from the open also bounds
   // total exposure - so it is a switch rather than a silent change.
   datetime ageFrom = (InpAgeFromActivation && P.actTime > 0 ? P.actTime : P.openTime);
   if((TimeCurrent() - ageFrom) / 60 >= AgeLimitMin(P, S)) { RequestClose(P, "age limit"); return; }

   // Stall: the move has stopped making new ground in the trade's favour.
   //
   // The fade test that still works when the drift is a fixed model parameter. The
   // speed-fade z score asks whether the drift has weakened, which on Boom and Crash it
   // never does, so it only ever fired on noise. Asking whether the best price is still
   // improving assumes nothing about the drift: while the grind is running, best
   // improves almost every tick, so a quiet stretch means the move has stopped.
   //
   // EXPOSED side of Boom and Crash only, and the reason is the whole asymmetry. There
   // the grind IS the profit engine, so best going quiet means the engine stopped. On
   // the protected side the payoff is the spike and the grind runs AGAINST the trade
   // while it waits, so best improves only on spikes - roughly every 8 minutes - and a
   // 3-minute stall would close every one of them just before the thing that pays it.
   // Forex and the continuous synthetics are excluded too: a 3-minute pause there is
   // ordinary, and they have their own volatility and efficiency fade tests, which are
   // meaningful because a real market's drift genuinely can weaken.
   bool   bcExposed = ((S.cls == CLS_BOOM || S.cls == CLS_CRASH) && P.exposed);
   double stallMin  = bcExposed ? InpStallMin : InpStallMinOther;
   if(stallMin > 0 && P.bestTime > 0 &&
      (double)(TimeCurrent() - P.bestTime) / 60.0 >= stallMin)
     {
      RequestClose(P, "stall");
      return;
     }

   if(TimeCurrent() - P.lastModify < InpMinModifySec) return;
   if(!PositionSelectByTicket(P.ticket)) return;

   double point = SymbolInfoDouble(S.name, SYMBOL_POINT);
   double tick  = SymbolInfoDouble(S.name, SYMBOL_TRADE_TICK_SIZE);
   if(tick <= 0) tick = point;
   int    digits = (int)SymbolInfoInteger(S.name, SYMBOL_DIGITS);
   double curSL = PositionGetDouble(POSITION_SL);
   double curTP = PositionGetDouble(POSITION_TP);

   bool   spike2 = (S.cls == CLS_BOOM || S.cls == CLS_CRASH);
   double openR  = P.s * ((P.s > 0 ? t.bid : t.ask) - P.entry);   // open profit in price

   // Stage 1 locks at entry plus costs, not at entry plus a whole spike. Locking a full
   // spike's worth of profit when the hand-off happens at exactly that level leaves the
   // stop a hair under the price, so ordinary noise closes the trade the moment it is
   // taken over - a scratch instead of a runner. Breakeven is the floor; the cushion is
   // what makes breakeven survivable.
   double lockDist = P.cost;
   if(P.exposed && !spike2) lockDist = MathMax(P.gapG, P.cost);
   double lock = P.entry + P.s * lockDist;

   double gap = InpTrailATR * P.atrAct;
   if(UseVolTrail(S.cls) && P.k > 0)
     {
      double sv = ShortVol(P, S);
      if(sv > 0) gap = P.k * sv;
     }
   double trail = P.best - P.s * gap;

   // Stage 2 only once the trade has nine spikes in ten of cushion. Before that the
   // trail would ratchet the stop up behind a position that cannot yet survive a spike,
   // converting a runner into a small win for no gain in safety.
   bool stage2 = (!spike2) || (P.c2 <= 0) || (openR >= P.c2);
   double stop = stage2 ? (P.s > 0 ? MathMax(lock, trail) : MathMin(lock, trail)) : lock;
   if(curSL > 0)      stop = (P.s > 0 ? MathMax(stop, curSL) : MathMin(stop, curSL));
   if(P.lastStop > 0) stop = (P.s > 0 ? MathMax(stop, P.lastStop) : MathMin(stop, P.lastStop));

   // price already at or through the stop: close now
   if((P.s > 0 && t.bid <= stop) || (P.s < 0 && t.ask >= stop)) { RequestClose(P, "trail or lock stop"); return; }

   // broker distance limits
   long lvl = (long)MathMax((double)SymbolInfoInteger(S.name, SYMBOL_TRADE_STOPS_LEVEL), (double)SymbolInfoInteger(S.name, SYMBOL_TRADE_FREEZE_LEVEL));
   double minDist = (lvl + 1) * point;
   if(P.s > 0) stop = MathMin(stop, t.bid - minDist);
   else        stop = MathMax(stop, t.ask + minDist);
   if(P.s > 0) stop = MathFloor(stop / tick) * tick;
   else        stop = MathCeil(stop / tick) * tick;
   stop = NormalizeDouble(stop, digits);

   // On Boom and Crash the take profit IS the stage-2 target, so removing it throws away
   // the only exit that pays the full move. Other classes keep the old behaviour.
   bool keepTP = (spike2 && InpBCKeepTP);
   bool removeTP = (InpRemoveTP && !keepTP);

   bool better = (curSL <= 0) || (P.s > 0 ? stop > curSL + tick / 2 : stop < curSL - tick / 2);
   bool tpOff  = (removeTP && curTP > 0);
   double newSL = (better ? stop : curSL);
   double newTP = (removeTP ? 0 : curTP);
   if(!better && !tpOff) return;

   P.lastModify = TimeCurrent();
   if(!g_act)
     {
      PrintFormat("TIMI_ExitManager (log only): would set %s #%I64d stop %s, TP %s",
                  P.sym, P.ident, DoubleToString(newSL, digits), DoubleToString(newTP, digits));
      if(better) P.lastStop = newSL;
      return;
     }
   if(g_trade.PositionModify(P.ticket, newSL, newTP))
     {
      if(better) P.lastStop = newSL;
      GlobalVariableSet(GV("L", P.ident), P.lastStop);
      GlobalVariableSet(GV("B", P.ident), P.best);
     }
   else
      PrintFormat("TIMI_ExitManager2: stop change on #%I64d failed, retcode %d", P.ident, g_trade.ResultRetcode());
  }

void DoClose(CPos *P)
  {
   if(!P.closeReq || P.closeSent) return;
   if(!g_act)
     {
      PrintFormat("TIMI_ExitManager (log only): would close %s #%I64d (%s)", P.sym, P.ident, P.closeWhy);
      P.closeSent = true;
      return;
     }
   if(g_trade.PositionClose(P.ticket, InpSlippagePoints))
     {
      P.closeSent = true;
      PrintFormat("TIMI_ExitManager2: closed %s #%I64d (%s)", P.sym, P.ident, P.closeWhy);
     }
   else
     {
      PrintFormat("TIMI_ExitManager2: close of #%I64d failed, retcode %d, will retry", P.ident, g_trade.ResultRetcode());
      P.closeReq = true;
     }
  }

//+------------------------------------------------------------------+
//| Measured take profit                                              |
//|                                                                   |
//| TIMI sets the target from the signal, around $80 at Samuel's size. |
//| Boom's drift delivers roughly one average jump between two jumps,  |
//| so a target further out than that is one the instrument cannot     |
//| reach before a jump arrives - which leaves only two endings: close |
//| early for a few dollars, or hold and get jumped. That is the trap. |
//|                                                                   |
//| So on the EXPOSED side the target is pulled in to the average jump |
//| this EA has actually measured on this symbol. No estimate from     |
//| anyone: the number comes from the ticks.                           |
//|                                                                   |
//| It only ever pulls the target CLOSER, never further out, and it is |
//| left alone on the protected side, where the jump is the payout and |
//| the target should stay far away.                                   |
//+------------------------------------------------------------------+
void SetMeasuredTarget(CPos *P, CSym *S)
  {
   if(!InpBCTargetFromGap || P.tpSet) return;
   if(S.cls != CLS_BOOM && S.cls != CLS_CRASH) return;
   if(!P.exposed) return;                      // the protected side wants a far target
   if(S.gapMean <= 0 || S.nSpikes < 10) return;   // not enough measured jumps yet
   if(!PositionSelectByTicket(P.ticket)) return;

   MqlTick t;
   if(!SymbolInfoTick(S.name, t)) return;
   double point = SymbolInfoDouble(S.name, SYMBOL_POINT);
   double tick  = SymbolInfoDouble(S.name, SYMBOL_TRADE_TICK_SIZE);
   if(tick <= 0) tick = point;
   int    digits = (int)SymbolInfoInteger(S.name, SYMBOL_DIGITS);
   double cost   = (t.ask - t.bid) + InpExtraCostPoints * point;
   double curTP  = PositionGetDouble(POSITION_TP);
   double curSL  = PositionGetDouble(POSITION_SL);

   double dist = MathMax(InpBCTargetMult, 0.1) * S.gapMean + cost;
   double want = P.entry + P.s * dist;

   // Closer only. If TIMI's target is already nearer than the measured one, leave it.
   if(curTP > 0 && (P.s > 0 ? want >= curTP : want <= curTP)) { P.tpSet = true; return; }

   long   lvl   = (long)MathMax((double)SymbolInfoInteger(S.name, SYMBOL_TRADE_STOPS_LEVEL),
                                (double)SymbolInfoInteger(S.name, SYMBOL_TRADE_FREEZE_LEVEL));
   double minD  = (lvl + 1) * point;
   if(P.s > 0 && want < t.ask + minD) return;     // too close to set yet, try next pass
   if(P.s < 0 && want > t.bid - minD) return;
   want = NormalizeDouble(want, digits);

   if(!g_act)
     {
      P.tpSet = true;
      PrintFormat("TIMI_ExitManager2 (log only): would pull %s #%I64d target from %s to %s (avg jump %s over %d measured)",
                  P.sym, P.ident, DoubleToString(curTP, digits), DoubleToString(want, digits),
                  DoubleToString(S.gapMean, 5), S.nSpikes);
      return;
     }
   if(g_trade.PositionModify(P.ticket, curSL, want))
     {
      P.tpSet = true;
      PrintFormat("TIMI_ExitManager2: %s #%I64d target %s -> %s, one average jump of %s measured over %d jumps",
                  P.sym, P.ident, DoubleToString(curTP, digits), DoubleToString(want, digits),
                  DoubleToString(S.gapMean, 5), S.nSpikes);
     }
   else
      PrintFormat("TIMI_ExitManager2: target change on #%I64d failed, retcode %d",
                  P.ident, g_trade.ResultRetcode());
  }

//+------------------------------------------------------------------+
//| Fill reporting                                                    |
//+------------------------------------------------------------------+
string JEsc(string v)
  {
   string o = "";
   for(int i = 0; i < StringLen(v); i++)
     {
      ushort c = StringGetCharacter(v, i);
      if(c == '"' || c == '\\') { o += "\\"; o += ShortToString(c); }
      else if(c < 32)              o += " ";
      else                         o += ShortToString(c);
     }
   return o;
  }

void QueuePush(string body)
  {
   int n = ArraySize(g_qBody);
   ArrayResize(g_qBody, n + 1);
   ArrayResize(g_qTries, n + 1);
   g_qBody[n]  = body;
   g_qTries[n] = 0;
  }

void QueueRemoveAt(int i)
  {
   int n = ArraySize(g_qBody);
   if(i < 0 || i >= n) return;
   for(int k = i; k < n - 1; k++) { g_qBody[k] = g_qBody[k+1]; g_qTries[k] = g_qTries[k+1]; }
   ArrayResize(g_qBody, n - 1);
   ArrayResize(g_qTries, n - 1);
  }

void QueueSave()
  {
   int h = FileOpen(QUEUE_FILE, FILE_WRITE|FILE_TXT|FILE_ANSI);
   if(h == INVALID_HANDLE) return;
   for(int i = 0; i < ArraySize(g_qBody); i++) FileWriteString(h, g_qBody[i] + "\n");
   FileClose(h);
  }

void QueueLoad()
  {
   if(!FileIsExist(QUEUE_FILE)) return;
   int h = FileOpen(QUEUE_FILE, FILE_READ|FILE_TXT|FILE_ANSI);
   if(h == INVALID_HANDLE) return;
   int n = 0;
   while(!FileIsEnding(h))
     {
      string line = FileReadString(h);
      if(StringLen(line) > 10) { QueuePush(line); n++; }
     }
   FileClose(h);
   if(n > 0) Print("TIMI_ExitManager2: ", n, " unsent fill report(s) recovered.");
  }

// One send per timer pass. A fill that cannot be delivered is not lost: the CSV log
// still has it, and the queue survives a restart.
void QueueDrain()
  {
   if(!InpReport || ArraySize(g_qBody) == 0) return;
   if(StringLen(InpReportKey) == 0)
     {
      static bool warned = false;
      if(!warned) { Print("TIMI_ExitManager2: InpReportKey is empty, fill reports are queued but not sent."); warned = true; }
      return;
     }
   char post[], res[];
   string hdr = "Content-Type: application/json\r\nx-timi-key: " + InpReportKey + "\r\n";
   string resHdr;
   // StringToCharArray appends a terminating null ONLY when count is -1. With an
   // explicit count it does not, so the old ArrayResize(-1) here was stripping a null
   // that was never added - it chopped the closing brace off the JSON, the endpoint
   // parsed an empty object, found no position_id and answered 400 on every attempt.
   int blen = StringToCharArray(g_qBody[0], post, 0, StringLen(g_qBody[0]), CP_UTF8);
   if(blen <= 0) { QueueRemoveAt(0); QueueSave(); return; }
   if(ArraySize(post) > blen) ArrayResize(post, blen);
   ResetLastError();
   int code = WebRequest("POST", InpReportUrl + "?action=fill", hdr, 15000, post, res, resHdr);
   if(code == 200)
     {
      QueueRemoveAt(0);
      QueueSave();
      return;
     }
   g_qTries[0]++;
   // Print what the server actually said. "http 400" on its own says nothing about which
   // field it objected to, which is the difference between a five-minute fix and an hour.
   string said = (ArraySize(res) > 0) ? CharArrayToString(res, 0, WHOLE_ARRAY, CP_UTF8) : "";
   StringReplace(said, "\n", " ");
   PrintFormat("TIMI_ExitManager2: fill report failed, http %d, error %d, attempt %d of %d, server said: %s",
               code, GetLastError(), g_qTries[0], InpReportRetries,
               (StringLen(said) > 0 ? said : "(empty)"));
   if(g_qTries[0] == 1)
      PrintFormat("TIMI_ExitManager2: payload was %s", g_qBody[0]);
   if(code == -1)
      Print("TIMI_ExitManager2: add ", InpReportUrl,
            " under Tools > Options > Expert Advisors > Allow WebRequest.");
   if(g_qTries[0] >= InpReportRetries)
     {
      Print("TIMI_ExitManager2: giving up on one fill report; it remains in the CSV log.");
      QueueRemoveAt(0);
     }
   QueueSave();
  }

//+------------------------------------------------------------------+
void OnTimer()
  {
   //--- 1. positions
   for(int i = 0; i < ArraySize(g_pos); i++) g_pos[i].seen = false;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
     {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0) continue;
      string sym = PositionGetString(POSITION_SYMBOL);
      if(InpMagic >= 0 && PositionGetInteger(POSITION_MAGIC) != InpMagic) continue;
      if(!Wanted(sym)) continue;
      long ident = PositionGetInteger(POSITION_IDENTIFIER);
      int pi = PosIndexByIdent(ident);
      if(pi < 0)
        {
         int si = SymIndex(sym);
         if(!g_syms[si].seeded) Seed(g_syms[si]);
         CPos *P = NewPos(ticket, si);
         pi = ArraySize(g_pos);
         ArrayResize(g_pos, pi + 1);
         g_pos[pi] = P;
        }
      g_pos[pi].ticket = ticket;
      g_pos[pi].seen = true;
      g_pos[pi].slNow = PositionGetDouble(POSITION_SL);
      g_pos[pi].missing = 0;
      if(g_pos[pi].R <= 0) ComputeR(g_pos[pi], g_syms[g_pos[pi].si]);
     }
   for(int i = ArraySize(g_pos) - 1; i >= 0; i--)
     {
      if(g_pos[i].seen) continue;
      if(++g_pos[i].missing < 8) continue;      // keep a closed trade a moment so its exit gets logged
      ClearGV(g_pos[i].ident);
      delete g_pos[i];
      for(int j = i; j < ArraySize(g_pos) - 1; j++) g_pos[j] = g_pos[j + 1];
      ArrayResize(g_pos, ArraySize(g_pos) - 1);
     }

   //--- 2. new ticks, per symbol that has a managed position
   for(int si = 0; si < ArraySize(g_syms); si++)
     {
      CSym *S = g_syms[si];
      bool has = false;
      for(int i = 0; i < ArraySize(g_pos); i++) if(g_pos[i].si == si && g_pos[i].seen) { has = true; break; }
      if(!has) continue;
      if(!S.seeded) Seed(S);

      MqlTick t[];
      long from = (S.lastMsc > 0 ? S.lastMsc : ((long)TimeCurrent() - 60) * 1000);
      int n = CopyTicks(S.name, t, COPY_TICKS_INFO, (ulong)from, 20000);
      if(n <= 0) continue;
      int skipSame = (S.lastMsc > 0 ? S.seenAtLast : 0);
      for(int k = 0; k < n; k++)
        {
         if(t[k].time_msc < S.lastMsc) continue;
         if(t[k].time_msc == S.lastMsc && skipSame > 0) { skipSame--; continue; }
         if(t[k].time_msc == S.lastMsc) S.seenAtLast++;
         else { S.lastMsc = t[k].time_msc; S.seenAtLast = 1; }
         bool sp;
         double mv = AddTick(S, t[k].bid, t[k].time_msc, sp);
         // A tick where only the ask moved returns mv == 0, but a SELL closes at the
         // ask, so skipping it leaves a short's best price stale and delays its trail.
         // Spike and fade statistics are bid-based and unaffected either way.
         bool askOnly = false;
         for(int q = 0; q < ArraySize(g_pos); q++)
            if(g_pos[q].si == si && g_pos[q].seen && g_pos[q].s < 0) { askOnly = true; break; }
         if(mv == 0 && S.count > 1 && !askOnly) continue;
         for(int i = 0; i < ArraySize(g_pos); i++)
            if(g_pos[i].si == si && g_pos[i].seen) OnPosTick(g_pos[i], S, t[k], mv, sp);
        }
     }

   //--- 3. stops, age limits, closes
   int running = 0;
   for(int i = 0; i < ArraySize(g_pos); i++)
     {
      CPos *P = g_pos[i];
      if(!P.seen) continue;
      CSym *S = g_syms[P.si];
      SetMeasuredTarget(P, S);     // phase 1 too: this is where the trade spends its life
      Manage(P, S);
      DoClose(P);
      if(P.running) running++;
     }
   //--- 4. one queued fill report
   QueueDrain();

   Comment("TIMI_ExitManager2  ", (g_act ? "acting" : "log only"),
           "\nTrades watched: ", ArraySize(g_pos), "   in phase 2: ", running,
           "\nFill reports queued: ", ArraySize(g_qBody),
           "\nSignal life: ", (StringLen(g_lifeLine) > 0 ? g_lifeLine : "no Boom/Crash trade before hand-off"));
  }

//+------------------------------------------------------------------+
//| Log every exit of a watched trade                                 |
//+------------------------------------------------------------------+
void OnTradeTransaction(const MqlTradeTransaction &trans, const MqlTradeRequest &req, const MqlTradeResult &res)
  {
   // The CSV and the fill report are separate outputs: turning the log off must not
   // silently turn the feedback loop off with it.
   if(trans.type != TRADE_TRANSACTION_DEAL_ADD) return;
   if(!InpLogCSV && !InpReport) return;
   if(!HistoryDealSelect(trans.deal)) return;
   long entryType = HistoryDealGetInteger(trans.deal, DEAL_ENTRY);
   if(entryType != DEAL_ENTRY_OUT && entryType != DEAL_ENTRY_OUT_BY) return;
   long ident = HistoryDealGetInteger(trans.deal, DEAL_POSITION_ID);
   int pi = PosIndexByIdent(ident);
   if(pi < 0) return;
   CPos *P = g_pos[pi];

   long reason = HistoryDealGetInteger(trans.deal, DEAL_REASON);
   string why;
   if(P.closeSent) why = P.closeWhy;
   else if(reason == DEAL_REASON_SL) why = (P.running ? "trail or lock stop" : "phase-1 stop");
   else if(reason == DEAL_REASON_TP) why = "take profit";
   else if(reason == DEAL_REASON_SO) why = "stop out";
   else if(reason == DEAL_REASON_EXPERT) why = (P.running ? "closed by TIMI EA in phase 2" : "closed by TIMI EA");
   else why = "closed by hand";

   double price  = HistoryDealGetDouble(trans.deal, DEAL_PRICE);
   double profit = HistoryDealGetDouble(trans.deal, DEAL_PROFIT) + HistoryDealGetDouble(trans.deal, DEAL_SWAP)
                   + HistoryDealGetDouble(trans.deal, DEAL_COMMISSION);
   double r = (P.R > 0 ? P.s * (price - P.entry) / P.R : 0);
   double bestR = (P.R > 0 ? P.s * (P.best - P.entry) / P.R : 0);

   long mins = (long)((TimeCurrent() - P.openTime) / 60);

   if(InpLogCSV)
     {
      int h = FileOpen("TIMI_ExitManager_log.csv", FILE_READ | FILE_WRITE | FILE_CSV | FILE_ANSI | FILE_SHARE_READ, ',');
      if(h != INVALID_HANDLE)
        {
         if(FileSize(h) == 0)
            FileWrite(h, "time", "symbol", "side", "position", "class", "phase2", "reason", "entry", "exit", "R", "result_R", "best_R", "profit", "minutes_open");
         FileSeek(h, 0, SEEK_END);
         FileWrite(h, TimeToString(TimeCurrent(), TIME_DATE | TIME_SECONDS), P.sym, (P.s > 0 ? "BUY" : "SELL"), IntegerToString(ident),
                   ClsName(g_syms[P.si].cls), (P.running ? "yes" : "no"), why,
                   DoubleToString(P.entry, 5), DoubleToString(price, 5), DoubleToString(P.R, 5),
                   DoubleToString(r, 2), DoubleToString(bestR, 2), DoubleToString(profit, 2),
                   IntegerToString(mins));
         FileClose(h);
        }
     }

   // Queue the same facts for the system. result_r is the one the expectancy posterior
   // updates on: realised R measured against this position's own initial stop, which is
   // what an edge is a belief about. Sent per symbol and side, because on Boom and
   // Crash the two sides are not the same trade.
   if(InpReport)
     {
      string body = StringFormat(
         "{\"position_id\":\"%I64d\",\"symbol\":\"%s\",\"side\":\"%s\",\"klass\":\"%s\","
         "\"phase2\":\"%s\",\"reason\":\"%s\",\"entry\":%s,\"exit_price\":%s,"
         "\"r_price\":%s,\"result_r\":%s,\"best_r\":%s,\"profit\":%s,\"minutes_open\":%I64d}",
         ident, JEsc(P.sym), (P.s > 0 ? "BUY" : "SELL"), JEsc(ClsName(g_syms[P.si].cls)),
         (P.running ? "1" : "0"), JEsc(why),
         DoubleToString(P.entry, 5), DoubleToString(price, 5), DoubleToString(P.R, 5),
         DoubleToString(r, 4), DoubleToString(bestR, 4), DoubleToString(profit, 2), mins);
      QueuePush(body);
      QueueSave();
     }
  }
//+------------------------------------------------------------------+
