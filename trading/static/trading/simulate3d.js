import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';

const payloadEl = document.getElementById('bot-trades-data');
const payload = payloadEl ? JSON.parse(payloadEl.textContent) : {};
const simConfig = payload.sim_config || null;
const paramRows = payload.param_rows || [];
const paramFields = payload.param_fields || [];
const simPage = document.body.dataset.simPage === '1';
const simSource = document.body.dataset.simSource === 'trades' ? 'trades' : 'backtest';
const returnUrl = document.body.dataset.returnUrl || payload.chart_url || '';
const queryParams = new URLSearchParams(window.location.search);
const startAtEnd = queryParams.get('at') === 'end';
const liveEnabled = queryParams.get('live') !== '0';
const liveMarket = (queryParams.get('market') || 'futures').toLowerCase();
const liveFeed = (queryParams.get('feed') || document.body.dataset.liveFeed || 'demo').toLowerCase();
let liveForceDemoHost = (liveFeed === 'demo' || liveFeed === 'testnet');
let liveSocket = null;
let liveTickTimeout = null;
let liveRefreshTimer = null;
let liveKey = '';
let liveLastPrice = null;
let liveSymbol = '';
let liveInterval = '';
let liveFailures = 0;

const $ = (id) => document.getElementById(id);
const overlay = $('sim-overlay');
const container = $('sim-canvas');
const loading = $('sim-loading');
const loadingText = $('sim-loading-text');
const playBtn = $('sim-play');
const speedSel = $('sim-speed');
const scrub = $('sim-scrub');
const progressEl = $('sim-progress');
const conditionEl = $('sim-condition');
const tooltip = $('sim-tooltip');
const aiModal = $('sim-ai-modal');
const aiStatusEl = $('sim-ai-status');
const aiReportEl = $('sim-ai-report');
const aiReanalysisEl = $('sim-ai-reanalysis');
const aiHistoryWrap = $('sim-ai-history-wrap');
const aiHistoryBody = $('sim-ai-history-body');
const aiNoteEl = $('sim-ai-note');
const aiFileEl = $('sim-ai-file');
const aiFileNameEl = $('sim-ai-file-name');
const aiFileClearBtn = $('sim-ai-file-clear');
const aiPersistEl = $('sim-ai-persist');
const aiPortfolioEl = $('sim-ai-portfolio');
const aiPreviewEl = $('sim-ai-preview');
const aiModelEl = $('sim-ai-model');
const aiLogWrap = $('sim-ai-log-wrap');
const aiLogEl = $('sim-ai-log');
const aiUndoBtn = $('sim-ai-undo');
const aiRerunBtn = $('sim-ai-rerun');
let aiBusy = false;
let aiLogText = '';
let aiPreviousParams = null;
let aiLastSuggestions = {};
let aiLastAdditions = {};
let aiLastRemovals = [];
let aiLastReport = null;
let aiBeforeSummary = null;
let aiOriginalBefore = null;
let aiRemovals = [];
let aiUserImage = '';
let aiUserImageName = '';

const METRIC_GUIDE = {
  mdd_calmar: {
    title: 'Max Drawdown · Calmar',
    definition: 'Max drawdown is the largest peak-to-trough decline in equity. Calmar here is net PnL divided by max drawdown for the sample (period Calmar; CAGR/MDD when annualised).',
    values: 'Max DD: <10% very good, 10–25% normal for crypto trend, 30–50% high pain, >50% survival risk.\nCalmar: <0.5 weak, 0.5–1 acceptable, 1–2 good, 2–3 strong, >3 exceptional/rare.',
    caution: 'Short samples can hide the real drawdown. Compare drawdown duration as well as depth, and size positions so the worst case is survivable.',
  },
  sortino_sharpe: {
    title: 'Sortino · Sharpe',
    definition: 'Sharpe = mean return / total volatility. Sortino = mean return / downside deviation, so only losing volatility is penalised. Values shown here use per-trade returns, not annualised figures.',
    values: 'Sharpe: <0.5 weak, 0.5–1 okay, 1–2 good, >2 excellent.\nSortino: <1 weak, 1–2 okay/good, 2–3 strong, >3 excellent. Sortino is usually 1.2–1.5× Sharpe for trend systems.',
    caution: 'These ratios are noisy with fewer than 30 trades. Annualised Sharpe/Sortino from 5m data can look artificially high; compare like-for-like and after costs.',
  },
  expectancy: {
    title: 'Expectancy · Payoff · Win rate',
    definition: 'Expectancy = (win rate × average win) − (loss rate × average loss): expected profit per trade. Payoff = average win / average loss. Win rate is only meaningful together with payoff.',
    values: 'Win rate: 35–55% typical for trend following, 40–60% for mean reversion; >65% often means small targets or overfitting.\nPayoff: 1.5–3.0 typical for trend; <1 needs a high win rate.\nExpectancy: positive after fees; 0.1–0.5R is good, >0.5R strong.',
    caution: 'A high win rate with poor payoff can still lose money. Always evaluate expectancy after spread, fees and slippage.',
  },
  pf_recovery: {
    title: 'Profit Factor · Recovery',
    definition: 'Profit factor = gross profit / gross loss. Recovery factor = net profit / max drawdown, i.e. how much profit the strategy made per unit of worst pain.',
    values: 'Profit factor: <1 losing, 1–1.3 marginal, 1.3–1.7 good, 1.7–2.5 strong, >2.5 excellent (but check sample size).\nRecovery: <0.5 poor, 0.5–1 okay, 1–2 good, 2–3 strong, >3 excellent.',
    caution: 'Both are sample-sensitive and can be inflated by one huge winner. Combine with trade count, drawdown and out-of-sample results.',
  },
  turnover: {
    title: 'Trades · Fees · Exposure',
    definition: 'Trade count is the sample size. Fees are estimated commission/slippage on entry + exit notional. Exposure is the share of the sample where a position was open.',
    values: 'Trades: <20 noisy, 30–100 reasonable, 100+ stronger statistical confidence.\nFees: ideally <10–20% of gross profit; >30% is a red flag.\nExposure: 10–50% is typical; high exposure means more market risk and correlation.',
    caution: 'An edge that disappears after costs is not an edge. More trades also mean more fee drag, especially on 5m crypto.',
  },
  oos: {
    title: 'OOS · Parameter Stability',
    definition: 'Out-of-sample (OOS) performance is measured on data not used for optimisation. Parameter stability means nearby parameter values still produce similar results rather than collapsing.',
    values: 'OOS degradation: <20–30% acceptable, >50% suggests overfitting. Walk-forward: >60–70% of windows profitable is healthy. Parameter sensitivity: ±10–20% changes should not destroy the edge.',
    caution: 'This dashboard does not compute OOS or walk-forward yet. Use AI Coach validation and a separate walk-forward run before trusting a parameter set.',
  },
};


let renderer = null;
let scene = null;
let camera = null;
let controls = null;
let clock = null;
let animationId = null;
let resizeObserver = null;
let lwcChart = null;
let lwcCandleSeries = null;
let lwcVwap5mSeries = null;
let lwcVwap1hSeries = null;
let lwcBandSeries = [];
let lwcMarkers = [];
let lwcBrickTimes = [];
let lwcProjTargetSeries = null;
let lwcProjStopLine = null;
let lwcProjGuardLine = null;
let lwcProjTargetLine = null;
let lwcPositionPrimitive = null;
let lwcHoverState = null;
let raycaster = null;
let pointer = null;
let tradeMeshes = [];
let tradeGroup = null;
let pivotMeshes = [];
let pivotGroup = null;
let channelGroup = null;
let markerByIndex = new Map();
let eventByIndex = new Map();
let playheadGroup = null;
let playheadLine = null;
let playheadDot = null;
let dataLen = 0;
let state = {
  index: 0,
  playing: false,
  speed: 10,
  follow: true,
  pauseOnTrade: true,
  windowSize: 250,
  lastHudIndex: -1,
  xAt: () => 0,
  yAt: () => 0,
  zAt: () => 0,
  sigmaAt: () => 0,
  times: [],
  close: [],
  degree: null,
  slope: null,
  priceMin: 0,
  priceMax: 0,
  midPrice: 0,
  yScale: 1,
  xSpan: 300,
  xStep: 1,
  fullYRange: 1,
  markerScale: 1,
  high: [],
  low: [],
  bandUpper: null,
  bandLower: null,
  lastHighlight: null,
  timeToIndex: new Map(),
  loggedEvents: new Set(),
  tradeCount: 0,
  tradeAt: [],
  pnlActual: null,
  pnlPeak: null,
  exitPnl: null,
  exitPnlNet: 0,
  tradeNotes: new Map(),
  targetUpper: null,
  targetLower: null,
  stopUpper1: null,
  stopLower1: null,
  intervalMs: 300000,
  projEnabled: true,
  projHorizonMin: 30,
  projCandles: 6,
  projLevels: null,
};

let projectionGroup = null;

function setText(id, value) {
  const el = $(id);
  if (el) el.textContent = value;
}

function setPlaying(playing) {
  state.playing = playing;
  if (playBtn) {
    playBtn.innerHTML = playing
      ? '<i class="fa-solid fa-pause"></i> Pause'
      : '<i class="fa-solid fa-play"></i> Play';
    playBtn.classList.toggle('bg-amber-600', playing);
    playBtn.classList.toggle('hover:bg-amber-500', playing);
    playBtn.classList.toggle('bg-emerald-600', !playing);
    playBtn.classList.toggle('hover:bg-emerald-500', !playing);
  }
}

function disposeScene() {
  if (animationId) {
    cancelAnimationFrame(animationId);
    animationId = null;
  }
  if (resizeObserver) {
    resizeObserver.disconnect();
    resizeObserver = null;
  }
  if (controls) {
    controls.dispose();
    controls = null;
  }
  if (scene) {
    scene.traverse((obj) => {
      if (obj.geometry) obj.geometry.dispose();
      if (obj.material) {
        const mats = Array.isArray(obj.material) ? obj.material : [obj.material];
        mats.forEach((m) => {
          Object.values(m).forEach((v) => {
            if (v && v.isTexture) v.dispose();
          });
          m.dispose();
        });
      }
    });
  }
  if (lwcChart) {
    try { lwcChart.remove(); } catch (_) {}
    lwcChart = null;
    lwcCandleSeries = null;
    lwcVwap5mSeries = null;
    lwcVwap1hSeries = null;
    lwcBandSeries = [];
    lwcMarkers = [];
    lwcBrickTimes = [];
    lwcProjTargetSeries = null;
    lwcProjStopLine = null;
    lwcProjGuardLine = null;
    lwcProjTargetLine = null;
    lwcPositionPrimitive = null;
    lwcHoverState = null;
  }
  if (renderer) {
    renderer.dispose();
    if (renderer.domElement && renderer.domElement.parentNode) {
      renderer.domElement.parentNode.removeChild(renderer.domElement);
    }
    renderer = null;
  }
  scene = null;
  camera = null;
  clock = null;
  tradeMeshes = [];
  tradeGroup = null;
  pivotMeshes = [];
  pivotGroup = null;
  channelGroup = null;
  markerByIndex = new Map();
  eventByIndex = new Map();
  playheadGroup = null;
  playheadLine = null;
  playheadDot = null;
  state.index = 0;
  state.playing = false;
  state.lastHudIndex = -1;
  state.lastHighlight = null;
  state.loggedEvents = new Set();
  state.tradeCount = 0;
  state.tradeAt = [];
  state.pnlActual = null;
  state.pnlPeak = null;
  state.exitPnl = null;
  state.exitPnlNet = 0;
  state.tradeNotes = new Map();
  state.targetUpper = null;
  state.targetLower = null;
  state.stopUpper1 = null;
  state.stopLower1 = null;
  state.projLevels = null;
  projectionGroup = null;
  setPlaying(false);
}

function getToken() {
  const input = overlay?.querySelector('input[name="csrfmiddlewaretoken"]');
  return input ? input.value : '';
}

function populateParams() {
  const host = $('sim-params');
  if (!host) return;
  if (host.querySelector('[data-param]')) return;
  if (!paramFields.length) {
    host.innerHTML = '<span class="text-[10px] font-mono text-gray-500">No parameters</span>';
    return;
  }
  host.innerHTML = paramFields.map((field) => {
    const key = escapeHtml(field.key);
    const label = escapeHtml(field.label);
    if (field.type === 'bool') {
      return `
        <label class="inline-flex items-center gap-1.5 px-2 py-1 rounded bg-[#0d1117] border border-gray-800 cursor-pointer">
          <input type="checkbox" data-param="${key}" ${field.value ? 'checked' : ''} class="accent-cyan-500">
          <span class="text-[10px] font-mono text-gray-200">${label}</span>
        </label>`;
    }
    if (field.type === 'select') {
      const options = (field.options || []).map((opt) => {
        const selected = String(opt.value) === String(field.value) ? 'selected' : '';
        return `<option value="${escapeHtml(opt.value)}" ${selected}>${escapeHtml(opt.label)}</option>`;
      }).join('');
      return `
        <div class="min-w-[86px] flex-1">
          <div class="text-[9px] uppercase tracking-wide text-gray-500 mb-0.5">${label}</div>
          <select data-param="${key}" class="form-input !py-1 !w-full text-[11px] font-mono">${options}</select>
        </div>`;
    }
    const step = field.step != null ? `step="${escapeHtml(field.step)}"` : '';
    const min = field.min != null ? `min="${escapeHtml(field.min)}"` : '';
    const placeholder = field.placeholder ? `placeholder="${escapeHtml(field.placeholder)}"` : '';
    return `
      <div class="min-w-[72px] flex-1">
        <div class="text-[9px] uppercase tracking-wide text-gray-500 mb-0.5">${label}</div>
        <input type="number" data-param="${key}" value="${escapeHtml(field.value ?? '')}" ${step} ${min} ${placeholder} class="form-input !py-1 !w-full text-[11px] font-mono">
      </div>`;
  }).join('');
}

function collectParams() {
  const out = {};
  document.querySelectorAll('#sim-params [data-param]').forEach((el) => {
    const key = el.dataset.param;
    if (el.type === 'checkbox') {
      out[key] = el.checked;
    } else if (el.tagName === 'SELECT') {
      const value = el.value;
      if (value === 'true') out[key] = true;
      else if (value === 'false') out[key] = false;
      else out[key] = value;
    } else if (el.value !== '') {
      out[key] = el.value;
    }
  });
  return out;
}

async function saveParamsToPortfolio() {
  const botId = payload.bot && payload.bot.id;
  const btn = $('sim-save-params');
  if (!botId) return;
  const origHtml = btn ? btn.innerHTML : '';
  if (btn) {
    btn.disabled = true;
    btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin mr-1"></i>Saving…';
  }
  try {
    const collected = collectParams();
    const body = {};
    if (collected.interval) {
      body.interval = String(collected.interval);
    }
    delete collected.qty;
    delete collected.interval;
    if (collected.fast_ema_period !== undefined) {
      body.fast_ema_period = Number(collected.fast_ema_period);
      delete collected.fast_ema_period;
    }
    if (collected.slow_ema_period !== undefined) {
      body.slow_ema_period = Number(collected.slow_ema_period);
      delete collected.slow_ema_period;
    }
    if (collected.vslow_ema_period !== undefined) {
      body.vslow_ema_period = Number(collected.vslow_ema_period);
      delete collected.vslow_ema_period;
    }
    const cleanParams = {};
    for (const [k, v] of Object.entries(collected)) {
      if (typeof v === 'boolean') cleanParams[k] = v;
      else if (v !== '' && v !== null && v !== undefined && !Number.isNaN(Number(v))) cleanParams[k] = Number(v);
      else cleanParams[k] = v;
    }
    body.strategy_params = cleanParams;
    const res = await fetch(`/api/bot/${botId}/update/`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getToken() },
      body: JSON.stringify(body),
    });
    const data = await res.json();
    if (!res.ok || !data.ok) throw new Error(data.error || `HTTP ${res.status}`);
    if (btn) {
      btn.innerHTML = '<i class="fa-solid fa-check mr-1"></i>Saved';
      setTimeout(() => { btn.innerHTML = origHtml; btn.disabled = false; }, 2000);
    }
  } catch (err) {
    if (btn) {
      btn.innerHTML = `<i class="fa-solid fa-triangle-exclamation mr-1"></i>${escapeHtml(err.message || 'Failed')}`;
      setTimeout(() => { btn.innerHTML = origHtml; btn.disabled = false; }, 3000);
    }
  }
}

function escapeHtml(value) {
  return String(value ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function fmtPrice(value) {
  return Number.isFinite(value)
    ? '$' + value.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })
    : '--';
}

function fmtTime(iso) {
  if (!iso) return '--';
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return '--';
  return dt.toLocaleString('en-IN', {
    timeZone: 'Asia/Kolkata',
    month: 'short', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false,
  }) + ' IST';
}

async function callBacktest() {
  const botId = payload.bot?.id;
  if (!botId) throw new Error('Bot id is missing from the page payload.');
  const endpoint = simSource === 'trades' ? 'trades-replay' : 'simulate';
  const reqParams = collectParams();
  const reqIv = queryParams.get('chart_interval');
  if (reqIv && !reqParams.interval) reqParams.interval = reqIv;
  const res = await fetch(`/api/bot/${botId}/${endpoint}/`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getToken() },
    body: JSON.stringify({ params: reqParams, remove_params: aiRemovals }),
  });
  const data = await res.json().catch(() => ({ ok: false, error: `Invalid response (HTTP ${res.status})` }));
  if (!data.ok) throw new Error(data.error || `Simulation failed (HTTP ${res.status})`);
  return data;
}

function bandArrays(chart) {
  const bands = chart.stddev_bands || null;
  if (bands && Array.isArray(bands.middle)) {
    return {
      middle: bands.middle,
      upper1: bands.upper,
      lower1: bands.lower,
      upper2: bands.uppertwo,
      lower2: bands.lowertwo,
      exitVwap: bands.exit_vwap,
      vwap1h: bands.vwap_1h,
    };
  }
  const fastStd = chart.fast_std || null;
  if (fastStd && Array.isArray(fastStd.u05) && Array.isArray(chart.fast_ema)) {
    return {
      middle: chart.fast_ema,
      upper1: fastStd.u05,
      lower1: fastStd.l05,
      upper2: fastStd.u10,
      lower2: fastStd.l10,
    };
  }
  if (Array.isArray(chart.vwap_upper) && Array.isArray(chart.fast_ema)) {
    return {
      middle: chart.fast_ema,
      upper1: chart.vwap_upper,
      lower1: chart.vslow_ema || chart.slow_ema,
      upper2: null,
      lower2: null,
    };
  }
  return { middle: null, upper1: null, lower1: null, upper2: null, lower2: null, exitVwap: null };
}

function buildScene(data) {
  disposeScene();
  clearTradeLog();
  state.lastData = data;
  const chart = data.chart || {};
  const rawTimes = chart.timestamps || [];
  const rawOpen = chart.open || [];
  const rawHigh = chart.high || [];
  const rawLow = chart.low || [];
  const rawClose = chart.close || [];
  const rawDegree = Array.isArray(chart.degree_series) ? chart.degree_series : null;
  const rawSlope = Array.isArray(chart.slope_series) ? chart.slope_series : null;
  const rawBands = bandArrays(chart);
  const rawN = Math.min(rawTimes.length, rawOpen.length, rawHigh.length, rawLow.length, rawClose.length);
  if (rawN < 2) throw new Error('Not enough candles returned for the simulation.');

  const defaultMode = (String(chart.strategy || simConfig?.strategy || '').toLowerCase() === 'renko' || Number(chart.renko_brick_size) > 0) ? 'renko' : 'ha';
  const candleMode = state.candleMode || defaultMode;
  state.candleMode = candleMode;
  const isRenko = candleMode === 'renko';
  let times, open, high, low, close, degree, slope, bands, n;
  const timeToIndex = new Map();
  if (!isRenko) {
    const useRaw = candleMode === 'candle' && Array.isArray(chart.raw_open) && chart.raw_open.length >= rawN;
    times = rawTimes.slice(0, rawN);
    open = (useRaw ? chart.raw_open : rawOpen).slice(0, rawN);
    high = (useRaw ? chart.raw_high : rawHigh).slice(0, rawN);
    low = (useRaw ? chart.raw_low : rawLow).slice(0, rawN);
    close = (useRaw ? chart.raw_close : rawClose).slice(0, rawN);
    // Heikin-Ashi smoothing can paint the latest (still-forming) candle the
    // opposite colour to the real market, which looks alarming on the live
    // edge. In HA mode show the final candle with its raw OHLC so its colour
    // always matches actual price action.
    if (!useRaw && Array.isArray(chart.raw_open) && chart.raw_open.length >= rawN) {
      const last = rawN - 1;
      const ro = Number(chart.raw_open[last]);
      const rh = Number(chart.raw_high?.[last]);
      const rl = Number(chart.raw_low?.[last]);
      const rc = Number(chart.raw_close?.[last]);
      if ([ro, rh, rl, rc].every(Number.isFinite)) {
        open = open.slice();
        high = high.slice();
        low = low.slice();
        close = close.slice();
        open[last] = ro;
        high[last] = rh;
        low[last] = rl;
        close[last] = rc;
      }
    }
    degree = rawDegree;
    slope = rawSlope;
    bands = rawBands;
    n = rawN;
    for (let i = 0; i < n; i++) {
      timeToIndex.set(times[i], i);
      timeToIndex.set(new Date(times[i]).getTime(), i);
    }
    state.renkoPrev = null;
    state.renkoBrickSize = 0;
  } else {
  // Group candles into 15m buckets and build gap-free TradingView-style Renko bricks.
  const buckets = [];
  let curB = null;
  for (let i = 0; i < rawN; i++) {
    const ms = new Date(rawTimes[i]).getTime();
    const key = Number.isFinite(ms) ? Math.floor(ms / 900000) : i;
    const hi = Number(rawHigh[i]), lo = Number(rawLow[i]), cl = Number(rawClose[i]);
    if (!curB || curB.key !== key) {
      curB = { key, high: hi, low: lo, close: cl, lastIdx: i, rawIndices: [i] };
      buckets.push(curB);
    } else {
      if (Number.isFinite(hi)) curB.high = Math.max(curB.high, hi);
      if (Number.isFinite(lo)) curB.low = Math.min(curB.low, lo);
      if (Number.isFinite(cl)) curB.close = cl;
      curB.lastIdx = i;
      curB.rawIndices.push(i);
    }
  }
  const trs = [];
  for (let b = 1; b < buckets.length; b++) {
    const hi = buckets[b].high, lo = buckets[b].low, pc = buckets[b - 1].close;
    if (Number.isFinite(hi) && Number.isFinite(lo) && Number.isFinite(pc)) {
      trs.push(Math.max(hi - lo, Math.abs(hi - pc), Math.abs(lo - pc)));
    }
  }
  trs.sort((a, b) => a - b);
  const srvBrick = Number(chart.renko_brick_size);
  const brickSize = (Number.isFinite(srvBrick) && srvBrick > 0)
    ? srvBrick
    : (trs.length ? Math.max(1e-6, trs[Math.floor(trs.length / 2)] * 2.0) : Math.max(1e-6, Math.abs(Number(rawClose[rawN - 1]) - Number(rawClose[0])) * 0.02));

  times = [];
  open = [];
  high = [];
  low = [];
  close = [];
  degree = rawDegree ? [] : null;
  slope = rawSlope ? [] : null;
  bands = {
    middle: rawBands.middle ? [] : null,
    upper1: rawBands.upper1 ? [] : null,
    lower1: rawBands.lower1 ? [] : null,
    upper2: rawBands.upper2 ? [] : null,
    lower2: rawBands.lower2 ? [] : null,
    vwap1h: rawBands.vwap1h ? [] : null,
  };
  const pushBrick = (i, bOpen, bClose) => {
    times.push(rawTimes[i]);
    open.push(bOpen);
    close.push(bClose);
    high.push(Math.max(bOpen, bClose));
    low.push(Math.min(bOpen, bClose));
    if (degree) degree.push(rawDegree[i]);
    if (slope) slope.push(rawSlope[i]);
    if (bands.middle) bands.middle.push(rawBands.middle[i]);
    if (bands.upper1) bands.upper1.push(rawBands.upper1[i]);
    if (bands.lower1) bands.lower1.push(rawBands.lower1[i]);
    if (bands.upper2) bands.upper2.push(rawBands.upper2[i]);
    if (bands.lower2) bands.lower2.push(rawBands.lower2[i]);
    if (bands.vwap1h) bands.vwap1h.push(rawBands.vwap1h[i]);
  };

  const rInit = chart.renko_init;
  let bLow = rInit && Number.isFinite(Number(rInit.low)) ? Number(rInit.low) : buckets[0].close;
  let bHigh = rInit && Number.isFinite(Number(rInit.high)) ? Number(rInit.high) : (bLow + brickSize);
  let bDir = rInit && Number.isFinite(Number(rInit.dir)) ? Number(rInit.dir) : 1;
  pushBrick(buckets[0].lastIdx, bDir >= 0 ? bLow : bHigh, bDir >= 0 ? bHigh : bLow);
  for (const ri of buckets[0].rawIndices) {
    timeToIndex.set(rawTimes[ri], 0);
    timeToIndex.set(new Date(rawTimes[ri]).getTime(), 0);
  }

  for (let b = 1; b < buckets.length; b++) {
    const bk = buckets[b];
    const px = bk.close;
    const i = bk.lastIdx;
    if (Number.isFinite(px)) {
      if (bDir === 1) {
        if (px >= bHigh + brickSize) {
          const steps = Math.floor((px - bHigh) / brickSize);
          for (let s = 0; s < steps; s++) {
            const prevH = bHigh;
            bLow += brickSize;
            bHigh += brickSize;
            pushBrick(i, prevH, bHigh);
          }
        } else if (px <= bLow - brickSize) {
          const steps = Math.floor((bLow - px) / brickSize);
          bDir = -1;
          for (let s = 0; s < steps; s++) {
            bHigh = bLow;
            bLow = bHigh - brickSize;
            pushBrick(i, bHigh, bLow);
          }
        }
      } else {
        if (px <= bLow - brickSize) {
          const steps = Math.floor((bLow - px) / brickSize);
          for (let s = 0; s < steps; s++) {
            const prevL = bLow;
            bHigh -= brickSize;
            bLow -= brickSize;
            pushBrick(i, prevL, bLow);
          }
        } else if (px >= bHigh + brickSize) {
          const steps = Math.floor((px - bHigh) / brickSize);
          bDir = 1;
          for (let s = 0; s < steps; s++) {
            bLow = bHigh;
            bHigh = bLow + brickSize;
            pushBrick(i, bLow, bHigh);
          }
        }
      }
    }
    const bIdx = times.length - 1;
    for (const ri of bk.rawIndices) {
      timeToIndex.set(rawTimes[ri], bIdx);
      timeToIndex.set(new Date(rawTimes[ri]).getTime(), bIdx);
    }
  }
  n = times.length;
  state.renkoPrev = { brickLow: bLow, brickHigh: bHigh, brickDir: bDir };
  state.renkoBrickSize = brickSize;
  }

  let minP = Infinity;
  let maxP = -Infinity;
  for (let i = 0; i < n; i++) {
    if (Number.isFinite(low[i])) minP = Math.min(minP, low[i]);
    if (Number.isFinite(high[i])) maxP = Math.max(maxP, high[i]);
  }
  if (!Number.isFinite(minP) || !Number.isFinite(maxP) || maxP <= minP) {
    throw new Error('Candle price range is invalid.');
  }

  const midPrice = (minP + maxP) / 2;
  const xSpan = 300;
  const forwardFrac = 0.18;
  const xStep = (xSpan * (1 - forwardFrac)) / Math.max(1, n - 1);
  const aspect = Math.max(0.4, container.clientWidth / Math.max(1, container.clientHeight));
  const viewW = xSpan * 1.06;
  const viewH = viewW / aspect;
  const yScale = (viewH * 0.7) / (maxP - minP);
  const xAt = (i) => -xSpan / 2 + i * xStep;
  const yAt = (p) => (Number(p) - midPrice) * yScale;

  const sigmaAt = (i) => {
    const mid = bands.middle ? Number(bands.middle[i]) : NaN;
    const up = bands.upper1 ? Number(bands.upper1[i]) : NaN;
    if (!Number.isFinite(mid) || !Number.isFinite(up) || up === mid) return 0;
    return Math.max(-3, Math.min(3, (Number(close[i]) - mid) / (up - mid)));
  };
  const zAt = () => 0;

  state.times = times.slice(0, n);
  state.open = open.slice(0, n);
  state.high = high.slice(0, n);
  state.low = low.slice(0, n);
  state.close = close.slice(0, n);
  state.degree = degree ? degree.slice(0, n) : null;
  state.slope = slope ? slope.slice(0, n) : null;
  state.bandUpper = bands.upper2 ? bands.upper2.slice(0, n) : (bands.upper1 ? bands.upper1.slice(0, n) : null);
  state.bandLower = bands.lower2 ? bands.lower2.slice(0, n) : (bands.lower1 ? bands.lower1.slice(0, n) : null);
  state.targetUpper = bands.upper2 ? bands.upper2.slice(0, n) : null;
  state.targetLower = bands.lower2 ? bands.lower2.slice(0, n) : null;
  state.stopUpper1 = bands.upper1 ? bands.upper1.slice(0, n) : null;
  state.stopLower1 = bands.lower1 ? bands.lower1.slice(0, n) : null;
  state.intervalMs = (() => {
    const diffs = [];
    for (let k = 1; k < n; k++) {
      const d = new Date(times[k]).getTime() - new Date(times[k - 1]).getTime();
      if (Number.isFinite(d) && d > 0) diffs.push(d);
    }
    if (!diffs.length) return 300000;
    diffs.sort((a, b) => a - b);
    return diffs[Math.floor(diffs.length / 2)] || 300000;
  })();
  recomputeProjCandles();
  state.priceMin = minP;
  state.priceMax = maxP;
  state.midPrice = midPrice;
  state.yScale = yScale;
  state.xMin = -xSpan / 2;
  state.xMax = xSpan / 2;
  state.yMin = yAt(minP);
  state.yMax = yAt(maxP);
  state.xSpan = xSpan;
  state.xStep = xStep;
  state.fullYRange = Math.max(1e-9, state.yMax - state.yMin);
  state.xAt = xAt;
  state.yAt = yAt;
  state.zAt = zAt;
  state.sigmaAt = sigmaAt;
  state.timeToIndex = timeToIndex;
  state.lastHudIndex = -1;
  state.lastHighlight = null;
  dataLen = n;

  scene = new THREE.Scene();
  scene.background = new THREE.Color(0x05080c);

  camera = new THREE.OrthographicCamera(-viewW / 2, viewW / 2, viewH / 2, -viewH / 2, 0.1, 1000);
  camera.position.set(0, 0, 100);
  camera.lookAt(0, 0, 0);

  renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.setSize(container.clientWidth, container.clientHeight);
  renderer.setClearColor(0x05080c, 1);
  container.appendChild(renderer.domElement);
  renderer.domElement.addEventListener('pointermove', onPointerMove);
  renderer.domElement.addEventListener('pointerleave', onPointerLeave);

  controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.dampingFactor = 0.08;
  controls.enableRotate = false;
  controls.enablePan = true;
  controls.enableZoom = true;
  controls.screenSpacePanning = true;
  controls.zoomToCursor = true;
  controls.mouseButtons = { LEFT: THREE.MOUSE.PAN, MIDDLE: THREE.MOUSE.DOLLY, RIGHT: THREE.MOUSE.PAN };
  controls.touches = { ONE: THREE.TOUCH.PAN, TWO: THREE.TOUCH.DOLLY_PAN };
  controls.target.set(0, 0, 0);
  controls.addEventListener('change', () => { updateMarkerScales(); scheduleAxes(); });

  scene.add(new THREE.HemisphereLight(0x9bd7ff, 0x0a0f18, 1.15));
  const dir = new THREE.DirectionalLight(0xffffff, 1.35);
  dir.position.set(90, 140, 110);
  scene.add(dir);
  const fill = new THREE.PointLight(0x38bdf8, 1.1, 420);
  fill.position.set(-80, 40, 80);
  scene.add(fill);

  const gridPts = [];
  const gridStep = Math.max(1, Math.floor(n / 10));
  for (let i = 0; i < n; i += gridStep) {
    gridPts.push(new THREE.Vector3(xAt(i), state.yMin, -2));
    gridPts.push(new THREE.Vector3(xAt(i), state.yMax, -2));
  }
  for (let k = 0; k <= 5; k++) {
    const y = state.yMin + (state.yMax - state.yMin) * (k / 5);
    gridPts.push(new THREE.Vector3(-xSpan / 2, y, -2));
    gridPts.push(new THREE.Vector3(xSpan / 2, y, -2));
  }
  scene.add(new THREE.LineSegments(
    new THREE.BufferGeometry().setFromPoints(gridPts),
    new THREE.LineBasicMaterial({ color: 0x1f2937, transparent: true, opacity: 0.6 })
  ));

  const bodyW = Math.max(0.02, Math.min(0.45, xStep * 0.94));
  const wickW = Math.max(0.004, bodyW * 0.14);
  const bodyGeo = new THREE.BoxGeometry(bodyW, 1, bodyW);
  const wickGeo = new THREE.BoxGeometry(wickW, 1, wickW);
  const candleMat = new THREE.MeshStandardMaterial({ metalness: 0.12, roughness: 0.7 });
  const bodies = new THREE.InstancedMesh(bodyGeo, candleMat, n);
  const wicks = new THREE.InstancedMesh(wickGeo, candleMat, n);
  const dummy = new THREE.Object3D();
  const upColor = new THREE.Color(0x10b981);
  const downColor = new THREE.Color(0xf43f5e);
  const minBody = Math.max(0.015, (maxP - minP) * yScale * 0.0015);
  for (let i = 0; i < n; i++) {
    const o = Number(open[i]);
    const c = Number(close[i]);
    const color = c >= o ? upColor : downColor;
    const bodyH = Math.max(minBody, Math.abs(c - o) * yScale);
    dummy.position.set(xAt(i), yAt((o + c) / 2), 0);
    dummy.scale.set(1, bodyH, 1);
    dummy.rotation.set(0, 0, 0);
    dummy.updateMatrix();
    bodies.setMatrixAt(i, dummy.matrix);
    bodies.setColorAt(i, color);
  }
  state.renkoStep = (st, px) => {
    let { brickLow, brickHigh, brickDir } = st;
    if (!Number.isFinite(px)) return { brickLow, brickHigh, brickDir };
    if (brickDir === 1) {
      if (px >= brickHigh + brickSize) {
        const steps = Math.floor((px - brickHigh) / brickSize);
        brickLow += steps * brickSize;
        brickHigh += steps * brickSize;
      } else if (px <= brickLow - brickSize) {
        const steps = Math.floor((brickLow - px) / brickSize);
        brickHigh = brickLow;
        brickLow = brickHigh - steps * brickSize;
        brickDir = -1;
      }
    } else {
      if (px <= brickLow - brickSize) {
        const steps = Math.floor((brickLow - px) / brickSize);
        brickHigh -= steps * brickSize;
        brickLow -= steps * brickSize;
      } else if (px >= brickHigh + brickSize) {
        const steps = Math.floor((px - brickHigh) / brickSize);
        brickLow = brickHigh;
        brickHigh = brickLow + steps * brickSize;
        brickDir = 1;
      }
    }
    return { brickLow, brickHigh, brickDir };
  };
  bodies.instanceMatrix.needsUpdate = true;
  if (bodies.instanceColor) bodies.instanceColor.needsUpdate = true;
  wicks.visible = false;
  scene.add(wicks);
  scene.add(bodies);

  const pathColors = [];
  const pathPoints = [];
  for (let i = 0; i < n; i++) {
    pathPoints.push(new THREE.Vector3(xAt(i), yAt(close[i]), 2));
    const d = degree ? Number(degree[i]) : (Number(close[i]) >= Number(open[i]) ? 15 : -15);
    if (d >= 35) pathColors.push(new THREE.Color(0x10b981));
    else if (d <= -35) pathColors.push(new THREE.Color(0xf43f5e));
    else if (d > 8) pathColors.push(new THREE.Color(0x34d399));
    else if (d < -8) pathColors.push(new THREE.Color(0xfb7185));
    else pathColors.push(new THREE.Color(0x38bdf8));
  }
  const pathGeo = new THREE.BufferGeometry().setFromPoints(pathPoints);
  pathGeo.setAttribute('color', new THREE.Float32BufferAttribute(pathColors.flatMap((c) => [c.r, c.g, c.b]), 3));
  const pathLine = new THREE.Line(pathGeo, new THREE.LineBasicMaterial({ vertexColors: true, transparent: true, opacity: 0.98 }));
  pathLine.visible = false;
  scene.add(pathLine);

  const glowGeo = new THREE.BufferGeometry().setFromPoints(pathPoints);
  const glow = new THREE.Points(glowGeo, new THREE.PointsMaterial({
    color: 0x38bdf8, size: 1.15, sizeAttenuation: true, transparent: true, opacity: 0.25,
  }));
  glow.visible = false;
  scene.add(glow);

  state.liveCandlesMesh = bodies;
  state.liveWickMesh = wicks;
  state.liveMinBody = minBody;
  state.livePathGeo = pathGeo;
  state.liveGlowGeo = glowGeo;
  state.liveXAt = xAt;
  state.liveYScale = yScale;
  state.liveLastIdx = n - 1;
  channelGroup = new THREE.Group();
  scene.add(channelGroup);

  const addLine = (values, zOff, color, opacity = 0.8) => {
    if (!values || !values.length) return;
    const pts = [];
    for (let i = 0; i < n; i++) {
      const v = Number(values[i]);
      if (Number.isFinite(v)) pts.push(new THREE.Vector3(xAt(i), yAt(v), zOff));
    }
    if (pts.length < 2) return;
    const geo = new THREE.BufferGeometry().setFromPoints(pts);
    channelGroup.add(new THREE.Line(geo, new THREE.LineBasicMaterial({ color, transparent: true, opacity })));
  };

  const addThickLine = (values, zOff, color, opacity = 0.95, halfWidth = 0.06) => {
    if (!values || !values.length) return;
    const pts = [];
    for (let i = 0; i < n; i++) {
      const v = Number(values[i]);
      if (Number.isFinite(v)) pts.push([xAt(i), yAt(v)]);
    }
    if (pts.length < 2) return;
    const verts = [];
    for (let i = 0; i < pts.length; i++) {
      const [x, y] = pts[i];
      verts.push(x, y - halfWidth, zOff, x, y + halfWidth, zOff);
    }
    const indices = [];
    for (let i = 0; i < pts.length - 1; i++) {
      const a = i * 2, b = a + 1, c = a + 2, d = a + 3;
      indices.push(a, b, c, b, d, c);
    }
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.Float32BufferAttribute(verts, 3));
    geo.setIndex(indices);
    channelGroup.add(new THREE.Mesh(geo, new THREE.MeshBasicMaterial({
      color, transparent: true, opacity, side: THREE.DoubleSide,
    })));
  };

  addLine(bands.middle, 2, 0x38bdf8, 0.9);
  if (bands.vwap1h) addThickLine(bands.vwap1h, 2.3, 0xfde047, 0.95, 0.06);
  channelGroup.visible = !!$('sim-show-channel')?.checked;

  tradeGroup = new THREE.Group();
  scene.add(tradeGroup);
  tradeMeshes = [];
  markerByIndex = new Map();
  eventByIndex = new Map();

  const trades = data.recent_trades || [];
  state.tradeNotes = new Map(trades.map((t) => [String(t.id), t]));
  renderTradesTable(trades);
  const tradeById = new Map(trades.map((t) => [t.id, t]));
  const signals = data.recent_signals || [];
  const entrySignals = new Map();
  const exitSignals = new Map();
  for (const sig of signals) {
    const keyIso = sig.timestamp;
    if (sig.signal === 'BUY' || sig.signal === 'SELL') entrySignals.set(keyIso, sig);
    if (sig.signal === 'BUYCLOSE' || sig.signal === 'SELLCLOSE') exitSignals.set(keyIso, sig);
  }

  const idxOf = (iso) => {
    if (!iso) return null;
    if (timeToIndex.has(iso)) return timeToIndex.get(iso);
    const ms = new Date(iso).getTime();
    return timeToIndex.has(ms) ? timeToIndex.get(ms) : null;
  };

  const makeMarker = (kind, marker, trade) => {
    const idx = idxOf(kind === 'entry' ? marker.entry_time : marker.exit_time);
    if (idx == null) return;
    const isEntry = kind === 'entry';
    const isShort = String(trade?.side || marker.side || '').toUpperCase() === 'SHORT';
    const price = Number(isEntry ? marker.entry_price : marker.exit_price);
    if (!Number.isFinite(price)) return;
    let mesh;
    let above;
    if (isEntry) {
      above = isShort;
      mesh = new THREE.Mesh(
        new THREE.ConeGeometry(0.45, 0.95, 4),
        new THREE.MeshStandardMaterial({
          color: isShort ? 0xf97316 : 0x3b82f6,
          emissive: isShort ? 0x9a3412 : 0x1d4ed8,
          emissiveIntensity: 0.5,
          metalness: 0.15,
          roughness: 0.35,
        })
      );
      mesh.position.set(xAt(idx), yAt(price), 3);
      if (isShort) mesh.rotation.z = Math.PI;
    } else {
      const isLong = !isShort;
      above = isLong; // BUYCLOSE above, SELLCLOSE below
      mesh = new THREE.Mesh(
        new THREE.OctahedronGeometry(0.38, 0),
        new THREE.MeshStandardMaterial({
          color: isShort ? 0xf97316 : 0x38bdf8,
          emissive: isShort ? 0x9a3412 : 0x0284c7,
          emissiveIntensity: 0.5,
          metalness: 0.15,
          roughness: 0.35,
        })
      );
      mesh.position.set(xAt(idx), yAt(price), 3);
    }
    mesh.userData = { kind, marker, trade, idx, price, isEntry, above, baseScale: 1 };
    tradeGroup.add(mesh);
    tradeMeshes.push(mesh);
    if (!markerByIndex.has(idx)) markerByIndex.set(idx, mesh);

    const sig = isEntry ? entrySignals.get(marker.entry_time) : exitSignals.get(marker.exit_time);
    if (!eventByIndex.has(idx)) {
      eventByIndex.set(idx, { kind, marker, trade, signal: sig, idx });
    }
  };

  for (const marker of (chart.trade_markers || [])) {
    const trade = tradeById.get(marker.id) || marker;
    makeMarker('entry', marker, trade);
    if (marker.exit_time && marker.exit_price != null) makeMarker('exit', marker, trade);

    const entryIdx = idxOf(marker.entry_time);
    const exitIdx = idxOf(marker.exit_time);
    if (entryIdx != null && exitIdx != null && marker.exit_price != null) {
      const pnl = Number(trade?.pnl ?? 0);
      const pts = [
        new THREE.Vector3(xAt(entryIdx), yAt(marker.entry_price), 2.5),
        new THREE.Vector3(xAt(exitIdx), yAt(marker.exit_price), 2.5),
      ];
      const geo = new THREE.BufferGeometry().setFromPoints(pts);
      tradeGroup.add(new THREE.Line(geo, new THREE.LineBasicMaterial({
        color: pnl >= 0 ? 0x10b981 : 0xf43f5e, transparent: true, opacity: 0.5,
      })));
    }
  }
  tradeGroup.visible = !!$('sim-show-trades')?.checked;

  state.tradeAt = new Array(n).fill(null);
  const armSigma = Number(simConfig?.params?.profit_arm_sigma ?? 1.2);
  const givebackSigma = Number(simConfig?.params?.profit_giveback_sigma ?? 0.25);
  const renkoBrick = Number(state.renkoBrickSize) || 0;
  const renkoStopBricks = Number(simConfig?.params?.stop_loss_bricks ?? 2);
  const renkoArmBricks = Number(simConfig?.params?.profit_arm_bricks ?? 2.0);
  const renkoGivebackBricks = Number(simConfig?.params?.profit_giveback_bricks ?? 1.0);
  try {
  for (const marker of (chart.trade_markers || [])) {
    const entryIdx = idxOf(marker.entry_time);
    if (entryIdx == null) continue;
    const entryPrice = Number(marker.entry_price);
    if (!Number.isFinite(entryPrice)) continue;
    const trade = tradeById.get(marker.id) || marker;
    const isShort = String(marker.side || trade.side || '').toUpperCase() === 'SHORT';
    const qty = Number(trade.quantity ?? trade.qty ?? 1) || 1;
    const exitIdx = marker.exit_time && marker.exit_price != null ? idxOf(marker.exit_time) : null;
    const end = exitIdx != null ? Math.min(n - 1, exitIdx) : n - 1;
    const bandDev = Number(bands.upper1?.[entryIdx]) - Number(bands.middle?.[entryIdx]);
    const entryDev = Number.isFinite(bandDev) && bandDev > 0 ? bandDev : 0;
    let peak = entryPrice;
    let guard = null;
    let armed = false;
    let spanAtEnd = null;
    for (let k = entryIdx; k <= end; k++) {
      const px = Number(state.close[k]);
      const hiK = Number(state.high?.[k]);
      const loK = Number(state.low?.[k]);
      const midK = Number(bands.middle?.[k]);
      const devK = Number(bands.upper1?.[k]) - midK;
      const curDev = Number.isFinite(devK) && devK > 0 ? devK : entryDev;
      if (Number.isFinite(px)) {
        const nextPeak = isShort ? Math.min(peak, px) : Math.max(peak, px);
        peak = nextPeak;
        const armLvl = Number.isFinite(midK) && curDev > 0
          ? (isShort ? midK - armSigma * curDev : midK + armSigma * curDev)
          : (isShort ? entryPrice - armSigma * entryDev : entryPrice + armSigma * entryDev);
        const touchPx = isShort ? (Number.isFinite(loK) ? Math.min(loK, px) : px) : (Number.isFinite(hiK) ? Math.max(hiK, px) : px);
        if (armSigma > 0 && givebackSigma > 0 && (isShort ? touchPx <= armLvl : touchPx >= armLvl)) {
          armed = true;
        }
        if (armed && curDev > 0) {
          const candidate = isShort ? peak + givebackSigma * curDev : peak - givebackSigma * curDev;
          guard = guard == null ? candidate : (isShort ? Math.min(guard, candidate) : Math.max(guard, candidate));
        }
      }
      const peakPnl = isShort ? (entryPrice - peak) * qty : (peak - entryPrice) * qty;

      // Renko TP/SL: stop is ``stop_loss_bricks`` away from entry; the target
      // is the profit-lock arm level until armed, then the trailing lock level.
      let renkoStop = null, renkoTarget = null, renkoGuard = null;
      if (renkoBrick > 0) {
        if (Number.isFinite(renkoStopBricks) && renkoStopBricks > 0) {
          renkoStop = isShort ? entryPrice + renkoStopBricks * renkoBrick : entryPrice - renkoStopBricks * renkoBrick;
        }
        const fav = isShort ? entryPrice - peak : peak - entryPrice;
        const armedRenko = Number.isFinite(renkoArmBricks) && renkoArmBricks > 0 && fav >= renkoArmBricks * renkoBrick;
        if (armedRenko && Number.isFinite(renkoGivebackBricks) && renkoGivebackBricks > 0) {
          renkoGuard = isShort ? peak + renkoGivebackBricks * renkoBrick : peak - renkoGivebackBricks * renkoBrick;
          renkoTarget = renkoGuard;
        } else if (Number.isFinite(renkoArmBricks) && renkoArmBricks > 0) {
          renkoTarget = isShort ? entryPrice - renkoArmBricks * renkoBrick : entryPrice + renkoArmBricks * renkoBrick;
        }
      }

      const span = {
        id: marker.id,
        isShort,
        entryPrice,
        entryTime: marker.entry_time,
        entryIdx,
        exitIdx,
        qty,
        entryDev,
        peakPnl: Math.max(0, peakPnl),
        guard,
        renkoStop,
        renkoTarget,
        renkoGuard,
        stopPrice: (marker.stop_price != null && Number.isFinite(Number(marker.stop_price))) ? Number(marker.stop_price) : null,
        targetPrice: (marker.target_price != null && Number.isFinite(Number(marker.target_price))) ? Number(marker.target_price) : null,
      };
      state.tradeAt[k] = span;
      spanAtEnd = span;
    }
    trade._simSpan = spanAtEnd;
  }

  const realizedAt = new Float64Array(n);
  for (const marker of (chart.trade_markers || [])) {
    if (!marker.exit_time || marker.exit_price == null) continue;
    const exitIdx = idxOf(marker.exit_time);
    if (exitIdx == null) continue;
    const trade = tradeById.get(marker.id) || marker;
    const pnl = Number(trade.pnl);
    if (Number.isFinite(pnl)) realizedAt[exitIdx] += pnl;
  }
  const pnlActual = new Float64Array(n);
  const pnlPeak = new Float64Array(n);
  let cumPnl = 0;
  let peakPnl = -Infinity;
  for (let k = 0; k < n; k++) {
    cumPnl += realizedAt[k];
    let unrealized = 0;
    const ot = state.tradeAt[k];
    if (ot && ot.exitIdx !== k) {
      const px = Number(state.close[k]);
      if (Number.isFinite(px)) {
        unrealized = ot.isShort ? (ot.entryPrice - px) * ot.qty : (px - ot.entryPrice) * ot.qty;
      }
    }
    const actual = cumPnl + unrealized;
    pnlActual[k] = actual;
    peakPnl = Math.max(peakPnl, actual);
    pnlPeak[k] = peakPnl;
  }
  state.pnlActual = pnlActual;
  state.pnlPeak = pnlPeak;
  state.exitPnl = realizedAt;
  state.exitPnlNet = 0;
  for (let k = 0; k < n; k++) state.exitPnlNet += realizedAt[k];
  } catch (err) {
    state.tradeAt = [];
    state.pnlActual = null;
    state.pnlPeak = null;
    state.exitPnl = null;
    state.exitPnlNet = 0;
  }

  pivotGroup = null;
  pivotMeshes = [];

  projectionGroup = new THREE.Group();
  scene.add(projectionGroup);

  playheadGroup = new THREE.Group();
  playheadLine = new THREE.Line(
    new THREE.BufferGeometry().setFromPoints([
      new THREE.Vector3(0, yAt(minP) - 4, -1),
      new THREE.Vector3(0, yAt(maxP) + 4, -1),
    ]),
    new THREE.LineBasicMaterial({ color: 0x67e8f9, transparent: true, opacity: 0.22 })
  );
  playheadDot = new THREE.Mesh(
    new THREE.SphereGeometry(0.55, 14, 10),
    new THREE.MeshStandardMaterial({ color: 0x67e8f9, emissive: 0x0e7490, emissiveIntensity: 0.7, transparent: true, opacity: 0.75 })
  );
  playheadGroup.add(playheadLine, playheadDot);
  scene.add(playheadGroup);

  raycaster = new THREE.Raycaster();
  pointer = new THREE.Vector2();

  if (window.LightweightCharts && container) {
    if (renderer && renderer.domElement) renderer.domElement.style.display = 'none';
    const axHost = $('sim-axis');
    if (axHost) axHost.innerHTML = '';
    const LWC = window.LightweightCharts;
    lwcChart = LWC.createChart(container, {
      width: Math.max(1, container.clientWidth),
      height: Math.max(1, container.clientHeight),
      layout: { background: { color: '#090d14' }, textColor: '#9ca3af', fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace', fontSize: 11 },
      grid: { vertLines: { color: '#131722' }, horzLines: { color: '#161b26' } },
      crosshair: { mode: LWC.CrosshairMode ? LWC.CrosshairMode.Normal : 0 },
      rightPriceScale: { borderColor: '#1f2937', autoScale: true, scaleMargins: { top: 0.08, bottom: 0.08 } },
      localization: {
        timeFormatter: (time) => {
          const d = new Date(time * 1000);
          return d.toLocaleString('en-IN', {
            timeZone: 'Asia/Kolkata', day: '2-digit', month: 'short',
            hour: '2-digit', minute: '2-digit', hour12: false,
          }) + ' IST';
        },
      },
      timeScale: {
        borderColor: '#1f2937', timeVisible: true, secondsVisible: false, barSpacing: 9, minBarSpacing: 4, rightOffset: 10,
        tickMarkFormatter: (time) => {
          const d = new Date(time * 1000);
          return d.toLocaleTimeString('en-IN', {
            timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit', hour12: false,
          });
        },
      },
    });
    lwcBrickTimes = [];
    let lastSec = 0;
    const candleData = [];
    const vwap5mData = [];
    const vwap1hData = [];
    for (let i = 0; i < n; i++) {
      let sec = Math.floor(new Date(times[i]).getTime() / 1000);
      if (!Number.isFinite(sec)) sec = lastSec + 60;
      if (sec <= lastSec) sec = lastSec + 1;
      lastSec = sec;
      lwcBrickTimes.push(sec);
      candleData.push({ time: sec, open: Number(open[i]), high: Number(high[i]), low: Number(low[i]), close: Number(close[i]) });
      if (bands.middle && Number.isFinite(Number(bands.middle[i]))) {
        vwap5mData.push({ time: sec, value: Number(bands.middle[i]) });
      }
      if (bands.vwap1h && Number.isFinite(Number(bands.vwap1h[i]))) {
        vwap1hData.push({ time: sec, value: Number(bands.vwap1h[i]) });
      }
    }
    const prec = midPrice < 2 ? 4 : (midPrice < 200 ? 3 : 2);
    const minMove = Math.pow(10, -prec);
    lwcCandleSeries = lwcChart.addCandlestickSeries({
      upColor: '#00c853',
      downColor: '#f23645',
      borderVisible: true,
      borderUpColor: '#22c55e',
      borderDownColor: '#f23645',
      wickVisible: !isRenko,
      priceLineVisible: true,
      lastValueVisible: true,
      priceFormat: { type: 'price', precision: prec, minMove },
    });
    lwcCandleSeries.setData(candleData);
    lwcPositionPrimitive = createPositionZonePrimitive();
    try { lwcCandleSeries.attachPrimitive(lwcPositionPrimitive); } catch (_) { lwcPositionPrimitive = null; }

    const showChan = !!$('sim-show-channel')?.checked;
    lwcVwap5mSeries = lwcChart.addLineSeries({
      color: '#06b6d4',
      lineWidth: 1,
      priceLineVisible: false,
      lastValueVisible: false,
      visible: showChan,
    });
    lwcVwap5mSeries.setData(vwap5mData);

    lwcVwap1hSeries = lwcChart.addLineSeries({
      color: '#eab308',
      lineWidth: 2,
      priceLineVisible: false,
      lastValueVisible: true,
      visible: showChan,
    });
    lwcVwap1hSeries.setData(vwap1hData);

    if (String(chart.strategy) === 'multi_timeframe') {
      const emaDefs = [
        { arr: chart.fast_ema, color: '#38bdf8' },
        { arr: chart.slow_ema, color: '#f59e0b' },
        { arr: chart.vslow_ema, color: '#a78bfa' },
      ];
      for (const def of emaDefs) {
        if (!def.arr) continue;
        const d = [];
        for (let i = 0; i < n; i++) {
          const v = Number(def.arr[i]);
          if (Number.isFinite(v) && lwcBrickTimes[i] != null) d.push({ time: lwcBrickTimes[i], value: v });
        }
        if (!d.length) continue;
        const es = lwcChart.addLineSeries({ color: def.color, lineWidth: 1, priceLineVisible: false, lastValueVisible: false, visible: showChan });
        es.setData(d);
        lwcBandSeries.push(es);
      }
    }

    // Standard-deviation bands (±1σ / ±2σ) so the StdDev entries/exits are visible.
    lwcBandSeries = [];
    const bandSet = [
      { arr: bands.upper1, color: 'rgba(148,163,184,0.85)', style: 2 },
      { arr: bands.lower1, color: 'rgba(148,163,184,0.85)', style: 2 },
      { arr: bands.upper2, color: 'rgba(100,116,139,0.75)', style: 1 },
      { arr: bands.lower2, color: 'rgba(100,116,139,0.75)', style: 1 },
    ];
    for (const def of bandSet) {
      if (!def.arr) continue;
      const data = [];
      for (let i = 0; i < n; i++) {
        const val = Number(def.arr[i]);
        if (Number.isFinite(val) && lwcBrickTimes[i] != null) data.push({ time: lwcBrickTimes[i], value: val });
      }
      if (!data.length) continue;
      const s = lwcChart.addLineSeries({
        color: def.color,
        lineWidth: 1,
        lineStyle: def.style,
        priceLineVisible: false,
        lastValueVisible: false,
        visible: showChan,
      });
      s.setData(data);
      lwcBandSeries.push(s);
    }

    const rawMarkers = [];
    const hoverMarkers = [];
    for (const marker of (chart.trade_markers || [])) {
      const trade = tradeById.get(marker.id) || marker;
      const isShort = String(marker.side || '').toUpperCase() === 'SHORT';
      const eIdx = idxOf(marker.entry_time);
      if (eIdx != null && lwcBrickTimes[eIdx] != null) {
        rawMarkers.push({
          time: lwcBrickTimes[eIdx],
          position: isShort ? 'aboveBar' : 'belowBar',
          color: isShort ? '#f97316' : '#3b82f6',
          shape: isShort ? 'arrowDown' : 'arrowUp',
          text: '',
        });
        hoverMarkers.push({
          idx: eIdx,
          time: lwcBrickTimes[eIdx],
          kind: 'entry',
          position: isShort ? 'aboveBar' : 'belowBar',
          side: isShort ? 'SHORT' : 'LONG',
          trade,
          marker,
        });
      }
      if (marker.exit_time && marker.exit_price != null) {
        const xIdx = idxOf(marker.exit_time);
        if (xIdx != null && lwcBrickTimes[xIdx] != null) {
          rawMarkers.push({
            time: lwcBrickTimes[xIdx],
            position: isShort ? 'belowBar' : 'aboveBar',
            color: isShort ? '#fb923c' : '#38bdf8',
            shape: 'circle',
            text: '',
          });
          hoverMarkers.push({
            idx: xIdx,
            time: lwcBrickTimes[xIdx],
            kind: 'exit',
            position: isShort ? 'belowBar' : 'aboveBar',
            side: isShort ? 'SHORT' : 'LONG',
            trade,
            marker,
          });
        }
      }
    }
    rawMarkers.sort((a, b) => a.time - b.time);
    lwcMarkers = rawMarkers;
    lwcHoverState = { markers: hoverMarkers, high, low, n };
    lwcCandleSeries.setMarkers($('sim-show-trades')?.checked ? lwcMarkers : []);
    if (container) {
      container.removeEventListener('pointermove', onLwcPointerMove);
      container.addEventListener('pointermove', onLwcPointerMove);
      container.removeEventListener('pointerleave', onLwcPointerLeave);
      container.addEventListener('pointerleave', onLwcPointerLeave);
    }
  }

  resizeObserver = new ResizeObserver(() => {
    if (lwcChart && container) {
      lwcChart.applyOptions({ width: Math.max(1, container.clientWidth), height: Math.max(1, container.clientHeight) });
    }
    if (!renderer || !camera) return;
    renderer.setSize(Math.max(1, container.clientWidth), Math.max(1, container.clientHeight));
    if (state.windowSize === 'all') fitAll(); else applyWindow(Math.floor(state.index));
    scheduleAxes();
    try { drawPnlChart(Math.floor(state.index)); } catch (_) {}
    try { drawExitPnlChart(Math.floor(state.index)); } catch (_) {}
  });
  resizeObserver.observe(container);

  clock = new THREE.Clock();
  state.follow = !!$('sim-follow')?.checked;
  state.pauseOnTrade = !!$('sim-pause-trade')?.checked;
  const projToggle = $('sim-projection');
  if (projToggle) state.projEnabled = !!projToggle.checked;
  const projHorizonSel = $('sim-projection-horizon');
  if (projHorizonSel) state.projHorizonMin = parseInt(projHorizonSel.value, 10) || 30;
  recomputeProjCandles();
  state.speed = parseInt(speedSel?.value, 10) || 10;
  const winSel = $('sim-window');
  state.windowSize = winSel ? (winSel.value === 'all' ? 'all' : parseInt(winSel.value, 10)) : 250;
  state.index = 0;
  if (state.windowSize === 'all') fitAll(); else applyWindow(0);
  updateMarkerScales();
  updateAxes();
  setPlaying(false);
  updatePlayhead(0);
  updateHud(0);
  animate();

  const summary = data.summary || {};
  const rawQty = Number(data.sim_meta?.qty ?? summary.qty ?? simConfig?.qty ?? $('sim-p-qty')?.value ?? 1);
  const qtyText = Number.isFinite(rawQty) ? rawQty.toFixed(5).replace(/\.?0+$/, '') : '--';
  liveSymbol = String(chart.symbol || simConfig?.symbol || '').toLowerCase();
  liveInterval = String(chart.interval || simConfig?.interval || '').toLowerCase();
  setText('sim-title', `${chart.symbol || simConfig.symbol} · ${chart.interval || simConfig.interval}`);
  const renkoTf = String(simConfig?.params?.renko_timeframe || '3min');
  const vwapTf = String(simConfig?.params?.htf_vwap_timeframe || '15min');
  const modeLabel = candleMode === 'renko' ? `Renko (${renkoTf}) · ${vwapTf} VWAP` : (candleMode === 'candle' ? 'Candlestick (Raw)' : 'Heikin-Ashi');
  const _mtf = data.mtf_indicators;
  const _mtfTxt = _mtf ? ` · ${String(_mtf.mode || '').toUpperCase()} ADX ${_mtf.adx} RSI ${_mtf.rsi} HTF ${_mtf.htf_trend}` : '';
  setText('sim-subtitle', `${String(chart.strategy || simConfig.strategy).toUpperCase()} · ${modeLabel} · ${n} ${isRenko ? 'bricks' : 'candles'} · windowed replay · press Play to pause${_mtfTxt}`);
  document.querySelectorAll('.sim-candle-btn').forEach((btn) => {
    const active = btn.dataset.candle === candleMode;
    btn.classList.toggle('bg-cyan-600/30', active);
    btn.classList.toggle('text-cyan-200', active);
    btn.classList.toggle('font-bold', active);
  });
  setText('sim-summary', `Trades ${summary.total_trades ?? 0} · W/L ${summary.wins ?? 0}/${summary.losses ?? 0} · Win ${summary.win_rate ?? 0}% · Qty ${qtyText} · Net ${summary.net_pnl >= 0 ? '+' : ''}$${Number(summary.net_pnl ?? 0).toFixed(2)}`);
  renderStats(data);
  renderKpis(data);
  if (scrub) scrub.max = String(Math.max(0, n - 1));
}

function zoomBy(factor) {
  if (lwcChart) {
    const ts = lwcChart.timeScale();
    const rng = ts.getVisibleLogicalRange();
    if (rng) {
      const span = Math.max(10, (rng.to - rng.from) / Math.max(0.2, factor));
      ts.setVisibleLogicalRange({ from: rng.to - span, to: rng.to });
    }
    return;
  }
  if (!camera) return;
  camera.zoom = Math.max(1, Math.min(40, camera.zoom * factor));
  camera.updateProjectionMatrix();
  updateMarkerScales();
  if (controls) controls.update();
  scheduleAxes();
}

function updateMarkerScales() {
  const z = camera ? Math.max(0.001, camera.zoom) : 1;
  const pxW = container ? Math.max(1, container.clientWidth) : 1000;
  const pxH = container ? Math.max(1, container.clientHeight) : 500;
  const worldW = camera ? Math.abs(camera.right - camera.left) / z : 100;
  const worldH = camera ? Math.abs(camera.top - camera.bottom) / z : 50;
  const unitX = worldW / pxW;
  const unitY = worldH / pxH;
  const pxSize = 13;
  for (const mesh of tradeMeshes) {
    const ud = mesh.userData || {};
    const mult = mesh === state.lastHighlight ? 1.35 : 1;
    const sx = pxSize * unitX * mult;
    const sy = pxSize * unitY * mult;
    if (ud.price != null && state.yAt) {
      const gapPx = ud.isEntry ? 11 : 21;
      const gap = gapPx * unitY;
      mesh.position.y = state.yAt(ud.price) + (ud.above ? gap : -gap);
    }
    mesh.scale.set(sx, sy, sx);
  }
  for (const mesh of pivotMeshes) {
    const ud = mesh.userData || {};
    const sx = 9 * unitX;
    const sy = 9 * unitY;
    if (ud.price != null && state.yAt) {
      const gap = 11 * unitY;
      mesh.position.y = state.yAt(ud.price) + (ud.above ? gap : -gap);
    }
    mesh.scale.set(sx, sy, sx);
  }
  if (playheadDot) {
    playheadDot.scale.set(6 * unitX, 6 * unitY, 6 * unitX);
  }
}

function clearTradeLog() {
  state.loggedEvents = new Set();
  state.tradeCount = 0;
  setText('sim-trade-count', '0');
  const host = $('sim-trade-log');
  if (host) host.innerHTML = '<div class="text-gray-300">Trades will appear here as the playhead reaches entries and exits.</div>';
}

function renderTradesTable(trades) {
  const body = $('sim-trades-body');
  if (!body) return;
  const rows = (trades || []).slice().sort((a, b) => String(b.entry_time || '').localeCompare(String(a.entry_time || '')));
  let wins = 0;
  let losses = 0;
  for (const t of rows) {
    if (t.status === 'CLOSED' && t.pnl !== null && t.pnl !== undefined && Number.isFinite(Number(t.pnl))) {
      if (Number(t.pnl) > 0) wins += 1;
      else losses += 1;
    }
  }
  const total = wins + losses;
  const ratio = losses > 0 ? (wins / losses).toFixed(2) : (wins > 0 ? '∞' : '0.00');
  setText('sim-trades-count', String(rows.length));
  setText('sim-trades-wl', `${wins}W / ${losses}L · ${ratio}`);
  setText('sim-trades-winrate', `${total > 0 ? (wins / total * 100).toFixed(1) : '0.0'}%`);
  body.innerHTML = rows.length ? rows.map((t) => {
    const pnl = t.pnl;
    const hasPnl = pnl !== null && pnl !== undefined && Number.isFinite(Number(pnl));
    const pnlCls = hasPnl && Number(pnl) >= 0 ? 'text-emerald-400' : 'text-rose-400';
    const status = t.status || (t.exit_time ? 'CLOSED' : 'OPEN');
    const statusCls = status === 'OPEN' ? 'text-blue-300' : (hasPnl && Number(pnl) > 0 ? 'text-emerald-300' : 'text-rose-300');
    const sideCls = String(t.side || '').toUpperCase() === 'SHORT' ? 'text-rose-300' : 'text-emerald-300';
    const notes = String(t.notes || '');
    const grade = t.grade ? String(t.grade) : '';
    const gradeCls = grade === 'A' ? 'text-emerald-300' : grade === 'B' ? 'text-lime-300' : grade === 'C' ? 'text-amber-300' : grade === 'D' ? 'text-rose-300' : 'text-gray-500';
    return `<tr class="hover:bg-gray-800/40">
      <td class="py-1 px-2 whitespace-nowrap"><button type="button" onclick="simJumpToTs('${escapeHtml(t.entry_time || '')}')" class="text-cyan-300 hover:underline" title="Jump to entry">#${escapeHtml(t.id ?? '')}</button></td>
      <td class="py-1 px-2 ${sideCls} whitespace-nowrap">${escapeHtml(t.side || '')}</td>
      <td class="py-1 px-2 ${statusCls} whitespace-nowrap">${escapeHtml(status)}</td>
      <td class="py-1 px-2 text-gray-300 whitespace-nowrap"><button type="button" onclick="simJumpToTs('${escapeHtml(t.entry_time || '')}')" class="hover:text-cyan-300" title="Jump to entry">${escapeHtml(fmtTime(t.entry_time))}</button></td>
      <td class="py-1 px-2 text-right text-white whitespace-nowrap">${escapeHtml(fmtPrice(t.entry_price))}</td>
      <td class="py-1 px-2 text-right text-gray-400 whitespace-nowrap">${escapeHtml(Number(t.quantity || 0).toFixed(5))}</td>
      <td class="py-1 px-2 text-gray-400 whitespace-nowrap">${t.exit_time ? `<button type="button" onclick="simJumpToTs('${escapeHtml(t.exit_time)}')" class="hover:text-cyan-300" title="Jump to exit">${escapeHtml(fmtTime(t.exit_time))}</button>` : '--'}</td>
      <td class="py-1 px-2 text-right text-gray-300 whitespace-nowrap">${escapeHtml(t.exit_price !== null && t.exit_price !== undefined ? fmtPrice(t.exit_price) : '--')}</td>
      <td class="py-1 px-2 text-right ${pnlCls} whitespace-nowrap">${hasPnl ? `${Number(pnl) >= 0 ? '+' : '-'}$${Math.abs(Number(pnl)).toFixed(2)}` : '--'}</td>
      <td class="py-1 px-2 text-center font-bold ${gradeCls}">${escapeHtml(grade || '--')}</td>
      <td class="py-1 px-2 text-center">
        <button type="button" data-trade-note="${escapeHtml(t.id ?? '')}" class="px-1.5 py-0.5 rounded bg-gray-800 hover:bg-gray-700 text-cyan-300 border border-gray-700 ${notes ? '' : 'opacity-40'}" title="${escapeHtml(notes || 'No notes recorded')}">
          <i class="fa-solid fa-note-sticky"></i>
        </button>
      </td>
    </tr>`;
  }).join('') : '<tr><td colspan="11" class="py-4 text-center text-gray-500">No trades recorded.</td></tr>';
}

window.simJumpToTs = function (iso) {
  try {
    if (!iso) return;
    const i = idxOf(iso);
    if (i == null) return;
    const s = document.getElementById('sim-scrub');
    if (s) { s.max = String(Math.max(0, dataLen - 1)); s.value = String(i); s.dispatchEvent(new Event('input')); }
    state.index = i;
    setPlaying(false);
    updatePlayhead(i);
    updateHud(i);
  } catch (e) {}
};

function renderStats(data) {
  const grid = $('sim-stats-grid');
  const detail = $('sim-stats-detail');
  if (!grid) return;
  const summary = data.summary || {};
  const trades = data.recent_trades || [];
  const closed = trades.filter((t) => t.status === 'CLOSED' && t.pnl !== null && t.pnl !== undefined && Number.isFinite(Number(t.pnl)));
  const pnls = closed.map((t) => Number(t.pnl));
  const wins = pnls.filter((p) => p > 0);
  const losses = pnls.filter((p) => p <= 0);
  const grossWin = wins.reduce((a, b) => a + b, 0);
  const grossLoss = Math.abs(losses.reduce((a, b) => a + b, 0));
  const n = closed.length;
  const net = Number(summary.net_pnl ?? pnls.reduce((a, b) => a + b, 0));
  const mdd = Math.abs(Number(summary.max_drawdown ?? 0));
  const winRate = n ? wins.length / n : 0;
  const avgWin = wins.length ? grossWin / wins.length : 0;
  const avgLoss = losses.length ? grossLoss / losses.length : 0;
  const payoff = avgLoss > 0 ? avgWin / avgLoss : (avgWin > 0 ? Infinity : 0);
  const expectancy = winRate * avgWin - (1 - winRate) * avgLoss;
  const profitFactor = grossLoss > 0 ? grossWin / grossLoss : (grossWin > 0 ? Infinity : 0);
  const recovery = mdd > 0 ? net / mdd : (net > 0 ? Infinity : 0);
  const calmar = recovery;
  const returns = closed.map((t) => {
    if (t.pnl_pct !== null && t.pnl_pct !== undefined && Number.isFinite(Number(t.pnl_pct))) return Number(t.pnl_pct) / 100;
    const ep = Number(t.entry_price || 0);
    const q = Number(t.quantity || 0);
    return ep > 0 && q > 0 ? Number(t.pnl || 0) / (ep * q) : 0;
  });
  const mean = returns.length ? returns.reduce((a, b) => a + b, 0) / returns.length : 0;
  const variance = returns.length > 1 ? returns.reduce((a, b) => a + (b - mean) ** 2, 0) / (returns.length - 1) : 0;
  const std = Math.sqrt(variance);
  const downsideVar = returns.length ? returns.reduce((a, b) => a + Math.min(0, b) ** 2, 0) / returns.length : 0;
  const downsideStd = Math.sqrt(downsideVar);
  const sharpe = std > 0 ? mean / std : 0;
  const sortino = downsideStd > 0 ? mean / downsideStd : (mean > 0 ? Infinity : 0);
  const feePct = Number(data?.sim_meta?.fee_pct ?? simConfig?.fee_pct ?? 0);
  let fees = 0;
  for (const t of closed) {
    const ep = Number(t.entry_price || 0);
    const xp = Number(t.exit_price || 0);
    const q = Number(t.quantity || 0);
    fees += (ep * q + xp * q) * feePct / 100;
  }
  const times = state.times || [];
  const t0 = times.length ? new Date(times[0]).getTime() : 0;
  const t1 = times.length ? new Date(times[times.length - 1]).getTime() : 0;
  const span = Math.max(1, t1 - t0);
  let exposureMs = 0;
  let heldMs = 0;
  let holdCount = 0;
  for (const t of trades) {
    const en = t.entry_time ? new Date(t.entry_time).getTime() : NaN;
    if (!Number.isFinite(en)) continue;
    const exRaw = t.exit_time ? new Date(t.exit_time).getTime() : t1;
    const ex = Number.isFinite(exRaw) ? exRaw : t1;
    const a = Math.max(en, t0);
    const b = Math.min(ex, t1);
    if (b > a) exposureMs += b - a;
    heldMs += Math.max(0, ex - en);
    holdCount += 1;
  }
  const exposure = Math.max(0, Math.min(100, exposureMs / span * 100));
  const avgHold = holdCount ? heldMs / holdCount : 0;

  const money = (v) => (Number(v) < 0 ? '-' : '') + '$' + Math.abs(Number(v || 0)).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const ratio = (v) => (Number.isFinite(v) ? Number(v).toFixed(2) : (v > 0 ? '∞' : '—'));
  const pct = (v) => `${(Number(v || 0) * 100).toFixed(1)}%`;
  const dur = (ms) => (ms >= 3600000 ? `${(ms / 3600000).toFixed(1)}h` : `${Math.round(ms / 60000)}m`);

  // Only the risk-adjusted ratios that aren't already in the KPI strip.
  const tiles = [
    { key: 'mdd_calmar', label: 'Calmar', value: ratio(calmar) },
    { key: 'sortino_sharpe', label: 'Sharpe', value: ratio(sharpe) },
    { key: 'sortino_sharpe', label: 'Sortino', value: ratio(sortino) },
  ];
  grid.innerHTML = tiles.map((tile) => `
    <div class="relative px-3 py-1.5 min-w-0">
      <button type="button" data-metric="${escapeHtml(tile.key)}" class="absolute top-1 right-1.5 text-gray-600 hover:text-cyan-300" title="Explain this metric">
        <i class="fa-solid fa-circle-info text-[8px]"></i>
      </button>
      <div class="pr-4 text-[9px] uppercase tracking-wide text-gray-500 truncate" title="${escapeHtml(tile.label)}">${escapeHtml(tile.label)}</div>
      <div class="pr-4 text-sm font-mono font-semibold text-gray-100 truncate" title="${escapeHtml(tile.value)}">${escapeHtml(tile.value)}</div>
    </div>`).join('');

  if (detail) {
    const rows = [
      ['Net PnL', money(net)],
      ['Max drawdown', money(-mdd)],
      ['Max DD period', (summary.max_drawdown_start && summary.max_drawdown_end)
        ? `${fmtTime(summary.max_drawdown_start)} → ${fmtTime(summary.max_drawdown_end)}`
        : '—'],
      ['Calmar* / Recovery', `${ratio(calmar)} / ${ratio(recovery)}`],
      ['Sharpe (per trade)', ratio(sharpe)],
      ['Sortino (per trade)', ratio(sortino)],
      ['Win rate', pct(winRate)],
      ['Avg win / Avg loss', `${money(avgWin)} / ${money(-avgLoss)}`],
      ['Payoff ratio', ratio(payoff)],
      ['Expectancy', money(expectancy)],
      ['Profit factor', ratio(profitFactor)],
      ['Closed trades', String(n)],
      ['Avg hold', dur(avgHold)],
      ['Exposure', `${exposure.toFixed(1)}%`],
      ['Fees paid', money(fees)],
      ['OOS / param stability', 'Not tracked — use AI validation / walk-forward'],
    ];
    detail.innerHTML = `
      <div class="uppercase tracking-wider text-gray-500 mb-1">Details</div>
      <div class="space-y-0.5">
        ${rows.map(([k, v]) => `<div class="flex justify-between gap-2"><span class="text-gray-500">${escapeHtml(k)}</span><span class="text-gray-200 text-right">${escapeHtml(v)}</span></div>`).join('')}
      </div>
      <div class="mt-1.5 text-[9px] text-gray-600 leading-snug">*Calmar here is net PnL / max drawdown for this sample. Sharpe/Sortino use per-trade returns, not annualised.</div>`;
  }
}

function renderKpis(data) {
  const summary = data.summary || {};
  const trades = data.recent_trades || [];
  const closed = trades.filter((t) => t.status === 'CLOSED' && t.pnl !== null && t.pnl !== undefined && Number.isFinite(Number(t.pnl)));
  const pnls = closed.map((t) => Number(t.pnl));
  const wins = pnls.filter((p) => p > 0).length;
  const losses = pnls.filter((p) => p <= 0).length;
  const grossWin = pnls.filter((p) => p > 0).reduce((a, b) => a + b, 0);
  const grossLoss = Math.abs(pnls.filter((p) => p <= 0).reduce((a, b) => a + b, 0));
  const n = closed.length;
  const net = Number(summary.net_pnl ?? pnls.reduce((a, b) => a + b, 0));
  const mdd = Math.abs(Number(summary.max_drawdown ?? 0));
  const winRate = summary.win_rate !== undefined ? Number(summary.win_rate) : (n ? wins / n * 100 : 0);
  const pf = grossLoss > 0 ? grossWin / grossLoss : (grossWin > 0 ? Infinity : 0);
  const avg = n ? net / n : 0;
  const initial = Number((payload && payload.bot && payload.bot.initial_capital) || 0);
  const netPct = initial > 0 ? net / initial * 100 : null;
  const money = (v) => (Number(v) < 0 ? '-' : '') + '$' + Math.abs(Number(v || 0)).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const ratio = (v) => (Number.isFinite(v) ? Number(v).toFixed(2) : (v > 0 ? '∞' : '—'));

  const netCard = $('sim-kpi-net-card');
  if (netCard) {
    netCard.className = `rounded-xl border px-2.5 py-1.5 flex items-center gap-2 min-w-0 ${net >= 0 ? 'border-emerald-500/30 bg-emerald-500/10' : 'border-rose-500/30 bg-rose-500/10'}`;
  }
  const netIcon = $('sim-kpi-net-icon');
  if (netIcon) {
    netIcon.className = `w-7 h-7 shrink-0 rounded-full flex items-center justify-center ${net >= 0 ? 'bg-emerald-500/15 text-emerald-300' : 'bg-rose-500/15 text-rose-300'}`;
  }
  const netEl = $('sim-kpi-net');
  if (netEl) {
    netEl.textContent = money(net);
    netEl.className = `text-sm font-bold font-mono truncate ${net >= 0 ? 'text-emerald-300' : 'text-rose-300'}`;
  }
  const netPctEl = $('sim-kpi-net-pct');
  if (netPctEl) {
    netPctEl.textContent = netPct === null ? '—' : `${netPct >= 0 ? '+' : ''}${netPct.toFixed(2)}% of capital`;
    netPctEl.className = `text-[9px] font-mono truncate ${net >= 0 ? 'text-emerald-400/80' : 'text-rose-300/70'}`;
  }
  setText('sim-kpi-winrate', `${winRate.toFixed(1)}%`);
  setText('sim-kpi-wl', `${wins}W / ${losses}L`);
  setText('sim-kpi-pf', ratio(pf));
  const ddPeriod = summary.max_drawdown_start && summary.max_drawdown_end
    ? `${fmtTime(summary.max_drawdown_start)} → ${fmtTime(summary.max_drawdown_end)}`
    : '';
  const ddEl = $('sim-kpi-dd');
  if (ddEl) ddEl.title = ddPeriod ? `Max drawdown period: ${ddPeriod}` : '';
  const ddPctEl = $('sim-kpi-dd-pct');
  if (ddPctEl) ddPctEl.title = ddEl?.title || '';
  setText('sim-kpi-dd', money(-mdd));
  setText('sim-kpi-dd-pct', initial > 0 ? `${(mdd / initial * 100).toFixed(2)}% of capital` : '—');
  const avgEl = $('sim-kpi-avg');
  if (avgEl) {
    avgEl.textContent = money(avg);
    avgEl.className = `text-sm font-bold font-mono truncate ${avg >= 0 ? 'text-emerald-300' : 'text-rose-300'}`;
  }
  setText('sim-kpi-trades', String(summary.total_trades ?? n));
}

function openMetricGuide(key) {
  const guide = METRIC_GUIDE[String(key || '')];
  const modal = $('sim-metric-modal');
  if (!guide || !modal) return;
  setText('sim-metric-title', guide.title);
  setText('sim-metric-def', guide.definition);
  setText('sim-metric-values', guide.values);
  setText('sim-metric-caution', guide.caution);
  modal.style.display = 'flex';
}

function closeMetricGuide() {
  const modal = $('sim-metric-modal');
  if (modal) modal.style.display = 'none';
}

function openTradeNote(tradeId) {
  const modal = $('sim-note-modal');
  if (!modal) return;
  const trade = state.tradeNotes ? state.tradeNotes.get(String(tradeId)) : null;
  const body = $('sim-note-body');
  const meta = $('sim-note-meta');
  setText('sim-note-trade-id', trade ? `#${trade.id} · ${trade.side || ''}` : '');
  if (meta && trade) {
    const bits = [];
    if (trade.status) bits.push(trade.status);
    if (trade.entry_time) bits.push(`entry ${fmtTime(trade.entry_time)}`);
    if (trade.exit_time) bits.push(`exit ${fmtTime(trade.exit_time)}`);
    if (trade.pnl !== null && trade.pnl !== undefined) bits.push(`PnL ${Number(trade.pnl) >= 0 ? '+' : '-'}$${Math.abs(Number(trade.pnl)).toFixed(2)}`);
    meta.textContent = bits.join(' · ');
  } else if (meta) {
    meta.textContent = '';
  }
  if (body) body.textContent = String(trade?.notes || 'No notes recorded for this trade.');
  modal.style.display = 'flex';
}

function closeTradeNote() {
  const modal = $('sim-note-modal');
  if (modal) modal.style.display = 'none';
}

function actionLabel(ev) {
  const sig = String(ev?.signal?.signal || '').toUpperCase();
  if (sig === 'BUY' || sig === 'SELL' || sig === 'BUYCLOSE' || sig === 'SELLCLOSE') return sig;
  const isShort = String(ev?.trade?.side || ev?.marker?.side || '').toUpperCase() === 'SHORT';
  return ev?.kind === 'entry' ? (isShort ? 'SELL' : 'BUY') : (isShort ? 'SELLCLOSE' : 'BUYCLOSE');
}

function actionClass(label) {
  if (label === 'BUY') return 'text-emerald-300';
  if (label === 'BUYCLOSE') return 'text-blue-300';
  return 'text-rose-300';
}

function appendTradeLog(ev) {
  if (!ev || !ev.trade) return;
  const key = `${ev.kind}:${ev.trade.id}:${ev.idx}`;
  if (state.loggedEvents.has(key)) return;
  state.loggedEvents.add(key);
  const host = $('sim-trade-log');
  if (!host) return;
  if (state.tradeCount === 0) host.innerHTML = '';

  const trade = ev.trade;
  const isEntry = ev.kind === 'entry';
  const price = Number(isEntry ? trade.entry_price : trade.exit_price);
  const iso = isEntry ? trade.entry_time : trade.exit_time;
  const pnl = Number(trade.pnl);
  const hasPnl = !isEntry && trade.pnl !== null && trade.pnl !== undefined && Number.isFinite(pnl);
  const pnlTxt = hasPnl ? `${pnl >= 0 ? '+' : '-'}$${Math.abs(pnl).toFixed(2)}` : '';
  const outcome = hasPnl ? (pnl >= 0 ? 'PROFIT' : 'LOSS') : '';
  const outcomeCls = hasPnl ? (pnl >= 0 ? 'text-emerald-400' : 'text-rose-400') : 'text-gray-400';
  const label = actionLabel(ev);
  const msg = ev.signal?.message || trade.notes || '';
  const span = trade._simSpan;
  const peak = span ? Number(span.peakPnl) : NaN;
  let peakNote = '';
  if (hasPnl && Number.isFinite(peak) && peak > 0) {
    const giveback = peak - pnl;
    peakNote = `Peak +$${peak.toFixed(2)}${giveback > 0.01 ? ` · gave back $${giveback.toFixed(2)}` : ' · full move captured'}`;
  }

  const row = document.createElement('div');
  row.className = 'border-b border-gray-800/60 pb-1';
  row.innerHTML = `
    <div class="flex items-center justify-between gap-3">
      <div class="min-w-0">
        <span class="font-bold text-white">#${escapeHtml(trade.id ?? '')}</span>
        <span class="${actionClass(label)} font-bold">${escapeHtml(label)}</span>
        <span class="text-white">@ ${fmtPrice(price)}</span>
      </div>
      <div class="shrink-0 text-right">
        ${hasPnl ? `<span class="${outcomeCls} font-bold">${pnlTxt} ${outcome}</span>` : '<span class="text-gray-300">OPEN</span>'}
        <div class="text-[10px] text-gray-300">${fmtTime(iso)}</div>
      </div>
    </div>
    ${peakNote ? `<div class="text-[10px] text-amber-300">${peakNote}</div>` : ''}
    ${msg ? `<div class="text-[10px] text-gray-200 truncate" title="${escapeHtml(msg)}">${escapeHtml(msg)}</div>` : ''}`;
  if (host.firstChild) host.insertBefore(row, host.firstChild);
  else host.appendChild(row);
  state.tradeCount += 1;
  setText('sim-trade-count', String(state.tradeCount));
  while (host.children.length > 200) host.removeChild(host.lastChild);
  host.scrollTop = 0;
}

function fmtAxisTime(iso) {
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return '';
  return dt.toLocaleString('en-IN', {
    timeZone: 'Asia/Kolkata', month: 'short', day: '2-digit',
    hour: '2-digit', minute: '2-digit', hour12: false,
  });
}

function fmtAxisPrice(p) {
  if (!Number.isFinite(p)) return '';
  const digits = Math.abs(p) >= 1000 ? 0 : 2;
  return '$' + p.toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

function fmtPnlTick(v) {
  const abs = Math.abs(v);
  const sign = v < 0 ? '-' : '+';
  if (abs >= 1000000) return `${sign}$${(abs / 1000000).toFixed(1)}M`;
  if (abs >= 1000) return `${sign}$${(abs / 1000).toFixed(1)}k`;
  return `${sign}$${abs.toFixed(1)}`;
}

function drawPnlChart(index) {
  const canvas = $('sim-pnl-chart');
  if (!canvas || !state.pnlActual || !state.pnlPeak) return;
  canvas.style.width = '100%';
  const cssW = Math.max(120, canvas.clientWidth || (canvas.parentElement ? canvas.parentElement.clientWidth : 320));
  const cssH = 64;
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  const targetW = Math.round(cssW * dpr);
  const targetH = Math.round(cssH * dpr);
  if (canvas.width !== targetW || canvas.height !== targetH) {
    canvas.width = targetW;
    canvas.height = targetH;
  }
  canvas.style.width = `${cssW}px`;
  canvas.style.height = `${cssH}px`;
  const ctx = canvas.getContext('2d');
  if (!ctx) return;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, cssW, cssH);

  const actual = state.pnlActual;
  const peak = state.pnlPeak;
  const n = actual.length;
  if (n < 1) return;
  const pi = Math.max(0, Math.min(n - 1, Math.floor(index)));
  const left = 8;
  const right = 8;
  const top = 8;
  const bottom = 8;
  const plotW = Math.max(1, cssW - left - right);
  const plotH = Math.max(1, cssH - top - bottom);

  let yMin = 0;
  let yMax = 0;
  for (let k = 0; k < n; k++) {
    if (actual[k] < yMin) yMin = actual[k];
    if (actual[k] > yMax) yMax = actual[k];
    if (peak[k] < yMin) yMin = peak[k];
    if (peak[k] > yMax) yMax = peak[k];
  }
  if (yMax - yMin < 1e-9) yMax = yMin + 1;
  const pad = (yMax - yMin) * 0.08;
  yMin -= pad;
  yMax += pad;

  const xOf = (k) => left + (k / Math.max(1, n - 1)) * plotW;
  const yOf = (v) => top + ((yMax - v) / (yMax - yMin)) * plotH;

  ctx.strokeStyle = '#30363d';
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(left, yOf(0));
  ctx.lineTo(left + plotW, yOf(0));
  ctx.stroke();

  const step = Math.max(1, Math.ceil((pi + 1) / Math.max(1, plotW)));
  const points = [];
  for (let k = 0; k <= pi; k += step) points.push(k);
  if (points[points.length - 1] !== pi) points.push(pi);

  if (points.length > 1) {
    ctx.beginPath();
    points.forEach((k, i) => {
      const x = xOf(k);
      const y = yOf(peak[k]);
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    for (let j = points.length - 1; j >= 0; j--) {
      const k = points[j];
      ctx.lineTo(xOf(k), yOf(actual[k]));
    }
    ctx.closePath();
    ctx.fillStyle = 'rgba(245,158,11,0.10)';
    ctx.fill();
  }

  ctx.beginPath();
  points.forEach((k, i) => {
    const x = xOf(k);
    const y = yOf(peak[k]);
    if (i === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  ctx.strokeStyle = '#fbbf24';
  ctx.lineWidth = 1.25;
  if (ctx.setLineDash) ctx.setLineDash([3, 3]);
  ctx.stroke();
  if (ctx.setLineDash) ctx.setLineDash([]);

  ctx.beginPath();
  points.forEach((k, i) => {
    const x = xOf(k);
    const y = yOf(actual[k]);
    if (i === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  ctx.strokeStyle = '#34d399';
  ctx.lineWidth = 1.5;
  ctx.stroke();

  const px = xOf(pi);
  const py = yOf(actual[pi]);
  ctx.strokeStyle = 'rgba(103,232,249,0.65)';
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(px, top);
  ctx.lineTo(px, top + plotH);
  ctx.stroke();
  ctx.fillStyle = '#67e8f9';
  ctx.beginPath();
  ctx.arc(px, py, 2.5, 0, Math.PI * 2);
  ctx.fill();

  ctx.font = '9px ui-monospace, SFMono-Regular, monospace';
  ctx.textAlign = 'right';
  ctx.fillStyle = '#fbbf24';
  ctx.fillText(`Peak ${fmtPnlTick(peak[pi])}`, cssW - right, top + 8);
  ctx.fillStyle = '#34d399';
  ctx.fillText(`Actual ${fmtPnlTick(actual[pi])}`, cssW - right, top + 20);
}

function drawExitPnlChart(index) {
  const canvas = $('sim-exit-pnl-chart');
  if (!canvas || !state.exitPnl) return;
  canvas.style.width = '100%';
  const cssW = Math.max(120, canvas.clientWidth || (canvas.parentElement ? canvas.parentElement.clientWidth : 320));
  const cssH = 72;
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  const targetW = Math.round(cssW * dpr);
  const targetH = Math.round(cssH * dpr);
  if (canvas.width !== targetW || canvas.height !== targetH) {
    canvas.width = targetW;
    canvas.height = targetH;
  }
  canvas.style.width = `${cssW}px`;
  canvas.style.height = `${cssH}px`;
  const ctx = canvas.getContext('2d');
  if (!ctx) return;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, cssW, cssH);

  const vals = state.exitPnl;
  const n = vals.length;
  if (n < 1) return;
  const left = 8;
  const right = 8;
  const top = 8;
  const bottom = 16;
  const plotW = Math.max(1, cssW - left - right);
  const plotH = Math.max(1, cssH - top - bottom);
  let yMin = 0;
  let yMax = 0;
  for (let k = 0; k < n; k++) {
    const v = Number(vals[k]);
    if (!Number.isFinite(v)) continue;
    if (v < yMin) yMin = v;
    if (v > yMax) yMax = v;
  }
  if (yMax - yMin < 1e-9) { yMax = 1; yMin = -1; }
  const pad = (yMax - yMin) * 0.12;
  yMin -= pad;
  yMax += pad;
  const xOf = (k) => left + (k / Math.max(1, n - 1)) * plotW;
  const yOf = (v) => top + ((yMax - v) / (yMax - yMin)) * plotH;
  const zeroY = yOf(0);

  ctx.strokeStyle = '#30363d';
  ctx.lineWidth = 1;
  if (ctx.setLineDash) ctx.setLineDash([4, 4]);
  ctx.beginPath();
  ctx.moveTo(left, zeroY);
  ctx.lineTo(left + plotW, zeroY);
  ctx.stroke();
  if (ctx.setLineDash) ctx.setLineDash([]);

  const barW = Math.max(2, Math.min(12, plotW / 140));
  for (let k = 0; k < n; k++) {
    const v = Number(vals[k]);
    if (!Number.isFinite(v) || Math.abs(v) < 1e-9) continue;
    const x = xOf(k);
    const yA = yOf(Math.max(0, v));
    const yB = yOf(Math.min(0, v));
    ctx.fillStyle = v >= 0 ? 'rgba(16,185,129,0.85)' : 'rgba(244,63,94,0.85)';
    ctx.fillRect(x - barW / 2, Math.min(yA, yB), barW, Math.max(1, Math.abs(yB - yA)));
  }

  const pi = Math.max(0, Math.min(n - 1, Math.floor(Number(index) || 0)));
  ctx.strokeStyle = 'rgba(103,232,249,0.55)';
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(xOf(pi), top);
  ctx.lineTo(xOf(pi), top + plotH);
  ctx.stroke();

  ctx.font = '9px ui-monospace, SFMono-Regular, monospace';
  ctx.fillStyle = '#8b949e';
  ctx.textAlign = 'center';
  const ticks = Math.min(6, Math.max(2, Math.floor(plotW / 120)));
  const seen = new Set();
  for (let t = 0; t < ticks; t++) {
    const k = Math.round((t / Math.max(1, ticks - 1)) * (n - 1));
    if (seen.has(k)) continue;
    seen.add(k);
    const iso = state.times[k];
    const dt = iso ? new Date(iso) : null;
    if (!dt || Number.isNaN(dt.getTime())) continue;
    const label = dt.toLocaleTimeString('en-IN', { timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit', hour12: false });
    ctx.fillText(label, Math.max(26, Math.min(cssW - 26, xOf(k))), cssH - 4);
  }

  ctx.textAlign = 'right';
  ctx.fillStyle = state.exitPnlNet >= 0 ? '#34d399' : '#f43f5e';
  ctx.fillText(`Net ${fmtPnlTick(state.exitPnlNet)}`, cssW - right, top + 8);
  setText('sim-exit-pnl-net', `Net ${fmtPnlTick(state.exitPnlNet)}`);
}

let axesRaf = null;
function scheduleAxes() {
  if (axesRaf) return;
  axesRaf = requestAnimationFrame(() => { axesRaf = null; updateAxes(); });
}

function updateAxes() {
  const host = $('sim-axis');
  if (!host || !camera || !container || dataLen < 1) return;
  const w = Math.max(1, container.clientWidth);
  const h = Math.max(1, container.clientHeight);
  const zoom = camera.zoom || 1;
  const halfW = (camera.right - camera.left) / (2 * zoom);
  const halfH = (camera.top - camera.bottom) / (2 * zoom);
  const viewL = camera.position.x - halfW;
  const viewR = camera.position.x + halfW;
  const viewB = camera.position.y - halfH;
  const viewT = camera.position.y + halfH;
  const parts = [];
  let lastIdx = -1;
  for (let k = 0; k <= 4; k++) {
    const x = viewL + (viewR - viewL) * (k / 4);
    let idx = Math.round((x - state.xMin) / state.xStep);
    if (idx < 0) idx = 0;
    if (idx === lastIdx) continue;
    lastIdx = idx;
    let timeIso = state.times[Math.min(idx, dataLen - 1)];
    if (idx > dataLen - 1) {
      const extra = Math.min(idx, dataLen - 1 + 120);
      const base = new Date(state.times[dataLen - 1]).getTime();
      timeIso = new Date(base + (extra - (dataLen - 1)) * (state.intervalMs || 300000)).toISOString();
    }
    const px = ((x - viewL) / (viewR - viewL)) * w;
    const tx = Math.max(40, Math.min(w - 90, px));
    parts.push(`<div class="absolute -translate-x-1/2 text-[9px] text-gray-500 font-mono bg-[#05080c]/70 px-1 rounded" style="left:${tx}px;bottom:18px">${fmtAxisTime(timeIso)}</div>`);
  }
  for (let k = 0; k <= 5; k++) {
    const y = viewB + (viewT - viewB) * (k / 5);
    const price = state.midPrice + y / state.yScale;
    const py = ((viewT - y) / (viewT - viewB)) * h;
    const ty = Math.max(10, Math.min(h - 10, py));
    parts.push(`<div class="absolute -translate-y-1/2 text-[9px] text-gray-500 font-mono bg-[#05080c]/70 px-1 rounded" style="top:${ty}px;right:2px">${fmtAxisPrice(price)}</div>`);
  }
  if (state.projLevels) {
    const levels = [
      ['SL', state.projLevels.stop, '#f87171'],
      ['TP', state.projLevels.target, '#34d399'],
    ];
    for (const [label, raw, color] of levels) {
      const price = Number(raw);
      if (!Number.isFinite(price)) continue;
      const y = state.yAt(price);
      if (y < viewB || y > viewT) continue;
      const py = ((viewT - y) / (viewT - viewB)) * h;
      const ty = Math.max(10, Math.min(h - 10, py));
      parts.push(`<div class="absolute -translate-y-1/2 text-[9px] font-mono font-bold bg-[#05080c]/85 px-1 rounded border" style="top:${ty}px;right:58px;color:${color};border-color:${color}66">${label} ${fmtAxisPrice(price)}</div>`);
    }
  }
  host.innerHTML = parts.join('');
}

function recomputeProjCandles() {
  const mins = Math.max(1, Number(state.projHorizonMin) || 30);
  const interval = Math.max(1000, Number(state.intervalMs) || 300000);
  state.projCandles = Math.max(1, Math.round((mins * 60000) / interval));
}

function stopSigma() {
  const field = document.querySelector('#sim-params [data-param="stop_loss_sigma"]');
  const raw = field && field.value !== '' ? field.value : simConfig?.params?.stop_loss_sigma;
  const value = Number(raw);
  return Number.isFinite(value) && value > 0 ? value : 0;
}

function projectionFor(index) {
  if (!state.projEnabled) return null;
  const i = Math.max(0, Math.min(dataLen - 1, Math.floor(index)));
  const ot = state.tradeAt && state.tradeAt[i] ? state.tradeAt[i] : null;
  if (!ot) return null;
  if (ot.exitIdx != null && i >= ot.exitIdx) return null;
  if (Number(state.renkoBrickSize) > 0) {
    return {
      idx: i,
      ot,
      stop: ot.renkoStop ?? null,
      bandStop: null,
      target: ot.renkoTarget ?? null,
      guard: ot.renkoGuard ?? null,
      horizonIdx: i + state.projCandles,
    };
  }
  const entryDev = Number(ot.entryDev) || 0;
  const sigma = stopSigma();
  let stop = (ot.stopPrice != null && Number.isFinite(Number(ot.stopPrice))) ? Number(ot.stopPrice) : null;
  if (stop == null && sigma > 0 && entryDev > 0) {
    stop = ot.isShort ? ot.entryPrice + sigma * entryDev : ot.entryPrice - sigma * entryDev;
  }
  const bandStopArr = ot.isShort ? state.stopUpper1 : state.stopLower1;
  const bandStopVal = bandStopArr ? Number(bandStopArr[i]) : NaN;
  const bandStop = Number.isFinite(bandStopVal) ? bandStopVal : null;
  const targetArr = ot.isShort ? state.targetLower : state.targetUpper;
  const targetVal = targetArr ? Number(targetArr[i]) : NaN;
  let target = (ot.targetPrice != null && Number.isFinite(Number(ot.targetPrice))) ? Number(ot.targetPrice) : (Number.isFinite(targetVal) ? targetVal : null);
  const guard = ot.guard != null && Number.isFinite(Number(ot.guard)) ? Number(ot.guard) : null;
  return { idx: i, ot, stop, bandStop, target, guard, horizonIdx: i + state.projCandles };
}

function clearProjection() {
  if (!projectionGroup) return;
  while (projectionGroup.children.length) {
    const child = projectionGroup.children[projectionGroup.children.length - 1];
    projectionGroup.remove(child);
    if (child.geometry) child.geometry.dispose();
    if (child.material) {
      const mats = Array.isArray(child.material) ? child.material : [child.material];
      mats.forEach((m) => m.dispose());
    }
  }
  state.projLevels = null;
}

function addProjectionLine(points, color, opacity, dashed) {
  if (!projectionGroup || points.length < 2) return;
  const geo = new THREE.BufferGeometry().setFromPoints(points);
  const material = dashed
    ? new THREE.LineDashedMaterial({ color, transparent: true, opacity, dashSize: 0.9, gapSize: 0.6 })
    : new THREE.LineBasicMaterial({ color, transparent: true, opacity });
  const line = new THREE.Line(geo, material);
  if (dashed) line.computeLineDistances();
  projectionGroup.add(line);
}

function createPositionZonePrimitive() {
  const zone = { levels: null, series: null, chart: null, requestUpdate: null };
  const renderer = {
    draw(target) {
      const levels = zone.levels;
      const series = zone.series;
      const chart = zone.chart;
      if (!levels || !series || !chart) return;
      const entryY = series.priceToCoordinate(levels.entry);
      const x0 = chart.timeScale().timeToCoordinate(levels.entryTime);
      if (entryY == null || x0 == null) return;
      const stopY = levels.stop != null ? series.priceToCoordinate(levels.stop) : null;
      const targetY = levels.target != null ? series.priceToCoordinate(levels.target) : null;
      target.useBitmapCoordinateSpace((scope) => {
        const ctx = scope.context;
        const xStart = x0 * scope.horizontalPixelRatio;
        const xEnd = scope.bitmapSize.width;
        if (!Number.isFinite(xStart) || xEnd <= xStart) return;
        const entry = entryY * scope.verticalPixelRatio;
        const fill = (y1, y2, color) => {
          if (y1 == null || y2 == null) return;
          const top = Math.min(y1, y2) * scope.verticalPixelRatio;
          const bottom = Math.max(y1, y2) * scope.verticalPixelRatio;
          ctx.fillStyle = color;
          ctx.fillRect(xStart, top, xEnd - xStart, bottom - top);
        };
        fill(entry, stopY, 'rgba(248, 113, 113, 0.16)');
        fill(entry, targetY, 'rgba(52, 211, 153, 0.14)');
        ctx.strokeStyle = 'rgba(148, 163, 184, 0.55)';
        ctx.lineWidth = Math.max(1, scope.horizontalPixelRatio);
        ctx.setLineDash([4 * scope.horizontalPixelRatio, 3 * scope.horizontalPixelRatio]);
        ctx.beginPath();
        ctx.moveTo(xStart, 0);
        ctx.lineTo(xStart, scope.bitmapSize.height);
        ctx.stroke();
        ctx.setLineDash([]);
      });
    },
  };
  const view = {
    zOrder: () => 'bottom',
    renderer: () => renderer,
  };
  const views = [view];
  const primitive = {
    attached(param) {
      zone.series = param.series;
      zone.chart = param.chart;
      zone.requestUpdate = param.requestUpdate;
    },
    detached() {
      zone.series = null;
      zone.chart = null;
      zone.requestUpdate = null;
    },
    paneViews: () => views,
    updateAllViews() {},
    setLevels(levels) {
      zone.levels = levels;
      if (zone.requestUpdate) zone.requestUpdate();
    },
  };
  return primitive;
}

function clearLwcProjection() {
  if (lwcPositionPrimitive) lwcPositionPrimitive.setLevels(null);
  if (lwcProjTargetSeries && lwcChart) {
    try { lwcProjTargetSeries.setData([]); } catch (_) {}
  }
  if (lwcCandleSeries) {
    if (lwcProjStopLine) { try { lwcCandleSeries.removePriceLine(lwcProjStopLine); } catch (_) {} }
    if (lwcProjGuardLine) { try { lwcCandleSeries.removePriceLine(lwcProjGuardLine); } catch (_) {} }
    if (lwcProjTargetLine) { try { lwcCandleSeries.removePriceLine(lwcProjTargetLine); } catch (_) {} }
  }
  lwcProjStopLine = null;
  lwcProjGuardLine = null;
  lwcProjTargetLine = null;
}

function updateLwcProjection(proj) {
  clearLwcProjection();
  if (!proj || !lwcChart || !lwcCandleSeries) return;
  const LWC = window.LightweightCharts || {};
  const dashed = LWC.LineStyle ? LWC.LineStyle.Dashed : 2;
  if (proj.stop != null && Number.isFinite(Number(proj.stop))) {
    lwcProjStopLine = lwcCandleSeries.createPriceLine({
      price: Number(proj.stop), color: '#f87171', lineWidth: 1, lineStyle: dashed,
      axisLabelVisible: true, title: 'SL',
    });
  }
  if (proj.guard != null && Number.isFinite(Number(proj.guard))) {
    lwcProjGuardLine = lwcCandleSeries.createPriceLine({
      price: Number(proj.guard), color: '#fbbf24', lineWidth: 1, lineStyle: dashed,
      axisLabelVisible: true, title: 'Trail',
    });
  }
  if (lwcPositionPrimitive && proj.ot) {
    const entryTime = proj.ot.entryIdx != null ? lwcBrickTimes[proj.ot.entryIdx] : null;
    if (entryTime != null) {
      lwcPositionPrimitive.setLevels({
        entryTime,
        entry: Number(proj.ot.entryPrice),
        stop: proj.stop != null && Number.isFinite(Number(proj.stop)) ? Number(proj.stop) : null,
        target: proj.target != null && Number.isFinite(Number(proj.target)) ? Number(proj.target) : null,
      });
    }
  }
  if (proj.target == null || !Number.isFinite(Number(proj.target))) return;
  const targetArr = proj.ot.isShort ? state.targetLower : state.targetUpper;
  const lastData = Math.max(0, dataLen - 1);
  const lastSec = lwcBrickTimes[lastData];
  let stepSec = 60;
  if (lwcBrickTimes.length >= 2) {
    const a = lwcBrickTimes[lwcBrickTimes.length - 1];
    const b = lwcBrickTimes[lwcBrickTimes.length - 2];
    if (a > b) stepSec = a - b;
  }
  if (targetArr && Number(state.renkoBrickSize) <= 0 && Number.isFinite(lastSec)) {
    const data = [];
    for (let k = proj.idx; k <= proj.horizonIdx; k++) {
      const clamped = Math.min(lastData, k);
      const val = Number(targetArr[clamped]);
      const sec = k <= lastData ? lwcBrickTimes[k] : lastSec + (k - lastData) * stepSec;
      if (!Number.isFinite(val) || !Number.isFinite(sec)) continue;
      data.push({ time: sec, value: val });
    }
    if (data.length >= 1) {
      if (data.length === 1) data.push({ time: data[0].time + stepSec, value: data[0].value });
      if (!lwcProjTargetSeries) {
        lwcProjTargetSeries = lwcChart.addLineSeries({
          color: '#34d399', lineWidth: 1, lineStyle: dashed,
          priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false,
        });
      }
      lwcProjTargetSeries.setData(data);
    }
  } else {
    lwcProjTargetLine = lwcCandleSeries.createPriceLine({
      price: Number(proj.target), color: '#34d399', lineWidth: 1, lineStyle: dashed,
      axisLabelVisible: true, title: 'TP',
    });
  }
}

function updateProjection(index) {
  if (!projectionGroup) return;
  clearProjection();
  const proj = projectionFor(index);
  if (!proj) { clearLwcProjection(); scheduleAxes(); return; }
  const x0 = state.xAt(proj.idx);
  const x1 = state.xAt(proj.horizonIdx);
  const z = 4.2;
  if (proj.stop != null) {
    addProjectionLine([
      new THREE.Vector3(x0, state.yAt(proj.stop), z),
      new THREE.Vector3(x1, state.yAt(proj.stop), z),
    ], 0xf87171, 0.9, true);
  }
  const targetArr = proj.ot.isShort ? state.targetLower : state.targetUpper;
  if (proj.target != null) {
    if (targetArr && Number(state.renkoBrickSize) <= 0) {
      const pts = [];
      const lastData = dataLen - 1;
      for (let k = proj.idx; k <= proj.horizonIdx; k++) {
        const val = Number(targetArr[Math.min(lastData, k)]);
        if (!Number.isFinite(val)) continue;
        pts.push(new THREE.Vector3(state.xAt(k), state.yAt(val), z));
      }
      if (pts.length === 1) pts.push(pts[0].clone());
      addProjectionLine(pts, 0x34d399, 0.85, true);
    } else {
      addProjectionLine([
        new THREE.Vector3(x0, state.yAt(proj.target), z),
        new THREE.Vector3(x1, state.yAt(proj.target), z),
      ], 0x34d399, 0.85, true);
    }
  }
  const future = [];
  for (let k = proj.idx; k <= Math.min(dataLen - 1, proj.horizonIdx); k++) {
    const px = Number(state.close[k]);
    if (Number.isFinite(px)) future.push(new THREE.Vector3(state.xAt(k), state.yAt(px), 3.6));
  }
  addProjectionLine(future, 0x93c5fd, 0.35, false);
  addProjectionLine([
    new THREE.Vector3(x1, state.yMin, 3.5),
    new THREE.Vector3(x1, state.yMax, 3.5),
  ], 0x64748b, 0.4, true);
  state.projLevels = { stop: proj.stop, bandStop: proj.bandStop, target: proj.target, guard: proj.guard };
  updateLwcProjection(proj);
  scheduleAxes();
}

function applyWindow(index) {
  if (lwcChart && dataLen >= 2) {
    if (state.windowSize === 'all') { fitAll(); return; }
    const count = Math.min(dataLen, Math.max(20, Number(state.windowSize) || 110));
    const anchor = Math.floor(count * 0.82);
    let left = index - anchor;
    let right = left + count - 1;
    if (left < 0) { left = 0; right = Math.min(dataLen - 1, count - 1); }
    if (right > dataLen - 1) { right = dataLen - 1; left = Math.max(0, right - count + 1); }
    const rightGap = Math.max(12, Math.round(count * 0.14));
    lwcChart.timeScale().setVisibleLogicalRange({ from: left, to: right + rightGap });
    return;
  }
  if (!camera || !controls || dataLen < 2) return;
  if (state.windowSize === 'all') { fitAll(); return; }
  const count = Math.min(dataLen, Math.max(20, Number(state.windowSize) || 250));
  const anchor = Math.floor(count * 0.85);
  let left = index - anchor;
  let right = left + count - 1;
  if (left < 0) {
    left = 0;
    right = Math.min(dataLen - 1, count - 1);
  }
  if (right > dataLen - 1) {
    right = dataLen - 1;
    left = Math.max(0, right - count + 1);
  }
  let lo = Infinity;
  let hi = -Infinity;
  for (let i = left; i <= right; i++) {
    if (Number.isFinite(state.low[i])) lo = Math.min(lo, state.low[i]);
    if (Number.isFinite(state.high[i])) hi = Math.max(hi, state.high[i]);
  }
  if (!Number.isFinite(lo) || !Number.isFinite(hi) || hi <= lo) { fitAll(); return; }
  const priceSpan = Math.max(hi - lo, Math.abs((hi + lo) / 2) * 0.001, 1e-9);
  const margin = priceSpan * 1.0;
  const limitLo = lo - margin;
  const limitHi = hi + margin;
  for (let i = left; i <= right; i++) {
    const bl = state.bandLower ? Number(state.bandLower[i]) : NaN;
    const bu = state.bandUpper ? Number(state.bandUpper[i]) : NaN;
    if (Number.isFinite(bl) && bl >= limitLo && bl <= limitHi) lo = Math.min(lo, bl);
    if (Number.isFinite(bu) && bu >= limitLo && bu <= limitHi) hi = Math.max(hi, bu);
  }
  const proj = projectionFor(index);
  if (proj) {
    const projLimitLo = lo - priceSpan * 2.5;
    const projLimitHi = hi + priceSpan * 2.5;
    for (const level of [proj.stop, proj.target, proj.guard]) {
      const v = Number(level);
      if (Number.isFinite(v) && v >= projLimitLo && v <= projLimitHi) { lo = Math.min(lo, v); hi = Math.max(hi, v); }
    }
  }
  const yPad = (hi - lo) * 0.08;
  let yLo = state.yAt(lo - yPad);
  let yHi = state.yAt(hi + yPad);
  let xL = state.xAt(left) - state.xStep * 0.5;
  let xR = state.xAt(right) + state.xStep * 0.5;
  if (state.projEnabled && proj) {
    xR = Math.max(xR, state.xAt(index + state.projCandles) + state.xStep);
  }
  xR += (xR - xL) * 0.20;
  const aspect = Math.max(0.35, container.clientWidth / Math.max(1, container.clientHeight));
  const aspectRange = (xR - xL) / aspect;
  const priceCap = Math.max(priceSpan * 3, Math.abs((hi + lo) / 2) * 0.002);
  const minYRange = Math.min(aspectRange, priceCap * state.yScale);
  if (yHi - yLo < minYRange) {
    const cy = (yHi + yLo) / 2;
    yLo = cy - minYRange / 2;
    yHi = cy + minYRange / 2;
  }
  const cx = (xL + xR) / 2;
  const cy = (yHi + yLo) / 2;
  camera.left = -(xR - xL) / 2;
  camera.right = (xR - xL) / 2;
  camera.top = (yHi - yLo) / 2;
  camera.bottom = -(yHi - yLo) / 2;
  camera.position.set(cx, cy, 100);
  camera.updateProjectionMatrix();
  controls.target.set(cx, cy, 0);
  controls.update();
  state.markerScale = Math.max(0.02, Math.min(1.5, (yHi - yLo) / state.fullYRange));
  updateMarkerScales();
  scheduleAxes();
}

function fitAll() {
  if (lwcChart) {
    lwcChart.timeScale().fitContent();
    return;
  }
  if (!camera || !controls) return;
  const w = Math.max(1, container.clientWidth);
  const h = Math.max(1, container.clientHeight);
  const aspect = Math.max(0.35, w / h);
  const projFit = projectionFor(state.index);
  const projRight = (state.projEnabled && projFit) ? state.xAt(state.index + state.projCandles) + state.xStep : state.xMax;
  const xMaxView = Math.max(state.xMax, projRight);
  const bw = Math.max(1, xMaxView - state.xMin);
  const bh = Math.max(1, state.yMax - state.yMin);
  let viewW = bw * 1.06;
  let viewH = viewW / aspect;
  if (viewH < bh * 1.16) {
    viewH = bh * 1.16;
    viewW = viewH * aspect;
  }
  const cx = (state.xMin + xMaxView) / 2;
  const cy = (state.yMin + state.yMax) / 2;
  camera.left = -viewW / 2;
  camera.right = viewW / 2;
  camera.top = viewH / 2;
  camera.bottom = -viewH / 2;
  camera.position.set(cx, cy, 100);
  camera.zoom = 1;
  camera.updateProjectionMatrix();
  controls.target.set(cx, cy, 0);
  controls.update();
  state.markerScale = 1;
  updateMarkerScales();
  scheduleAxes();
}

function updatePlayhead(index) {
  if (!playheadGroup || dataLen < 1) return;
  const i = Math.max(0, Math.min(dataLen - 1, Math.floor(index)));
  playheadGroup.position.x = state.xAt(i);
  if (playheadDot) {
    playheadDot.position.set(0, state.yAt(state.close[i]), 4);
    const z = camera ? Math.max(0.001, camera.zoom) : 1;
    const dotRadius = Math.max(0.015, state.xStep * 0.65);
    playheadDot.scale.setScalar(dotRadius / z);
  }
  if (scrub) scrub.value = String(i);
  if (progressEl) progressEl.textContent = `${Math.round((i / Math.max(1, dataLen - 1)) * 100)}%`;
}

function updateHud(index) {
  const i = Math.max(0, Math.min(dataLen - 1, Math.floor(index)));
  const time = state.times[i];
  const price = Number(state.close[i]);
  const sigma = state.sigmaAt(i);
  const degree = state.degree ? Number(state.degree[i]) : null;
  const slope = state.slope ? state.slope[i] : (sigma > 0 ? 'positive' : 'negative');

  setText('sim-live-time', fmtTime(time));
  setText('sim-live-price', fmtPrice(price));
  setText('sim-live-sigma', `${sigma >= 0 ? '+' : ''}${sigma.toFixed(2)}σ`);
  setText('sim-live-slope', slope ? String(slope) : '--');
  setText('sim-live-degree', degree != null && Number.isFinite(degree) ? `${degree >= 0 ? '+' : ''}${degree.toFixed(1)}°` : '--');

  const ot = state.tradeAt && state.tradeAt[i] ? state.tradeAt[i] : null;
  updateProjection(i);
  const proj = projectionFor(i);
  const actionEl = $('sim-open-action');
  const pnlEl = $('sim-open-pnl');
  const peakEl = $('sim-open-peak');
  const guardEl = $('sim-open-guard');
  if (ot) {
    const pnl = ot.isShort ? (ot.entryPrice - price) * ot.qty : (price - ot.entryPrice) * ot.qty;
    const peak = Number(ot.peakPnl || 0);
    setText('sim-open-action', ot.isShort ? 'SELL' : 'BUY');
    setText('sim-open-price', fmtPrice(ot.entryPrice));
    setText('sim-open-time', fmtTime(ot.entryTime));
    setText('sim-open-pnl', `${pnl >= 0 ? '+' : '-'}$${Math.abs(pnl).toFixed(2)}`);
    setText('sim-open-peak', `${peak >= 0 ? '+' : '-'}$${Math.abs(peak).toFixed(2)}`);
    const guardVal = proj && proj.guard != null ? proj.guard : ot.guard;
    setText('sim-open-guard', guardVal != null ? fmtPrice(guardVal) : '--');
    setText('sim-open-stop', proj && proj.stop != null ? fmtPrice(proj.stop) : '--');
    setText('sim-open-target', proj && proj.target != null ? fmtPrice(proj.target) : '--');
    if (actionEl) actionEl.className = `text-right font-bold ${ot.isShort ? 'text-rose-300' : 'text-emerald-300'}`;
    if (pnlEl) pnlEl.className = `text-right ${pnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}`;
    if (peakEl) peakEl.className = `text-right ${peak - pnl > 0.01 ? 'text-amber-300' : 'text-gray-200'}`;
    if (guardEl) guardEl.className = `text-right ${guardVal != null ? 'text-amber-300' : 'text-gray-200'}`;
  } else {
    setText('sim-open-action', '--');
    setText('sim-open-price', '--');
    setText('sim-open-time', '--');
    setText('sim-open-pnl', '--');
    setText('sim-open-peak', '--');
    setText('sim-open-guard', '--');
    setText('sim-open-stop', '--');
    setText('sim-open-target', '--');
    if (actionEl) actionEl.className = 'text-right text-white';
    if (pnlEl) pnlEl.className = 'text-right text-gray-200';
    if (peakEl) peakEl.className = 'text-right text-gray-200';
    if (guardEl) guardEl.className = 'text-right text-gray-200';
  }
  try { drawPnlChart(i); } catch (_) {}
  try { drawExitPnlChart(i); } catch (_) {}

  const zoomScale = camera ? Math.max(0.001, camera.zoom) : 1;
  const markerBase = (state.markerScale || 1) / zoomScale;
  if (state.lastHighlight) {
    state.lastHighlight.scale.setScalar(markerBase);
    state.lastHighlight = null;
  }
  const marker = markerByIndex.get(i);
  if (marker) {
    marker.scale.setScalar(1.35 * markerBase);
    state.lastHighlight = marker;
  }

  const ev = eventByIndex.get(i);
  if (ev) {
    const trade = ev.trade || ev.marker;
    const label = actionLabel(ev);
    const pnl = ev.kind === 'exit' ? trade?.pnl : null;
    const pnlTxt = pnl === null || pnl === undefined ? '' : ` · PnL ${Number(pnl) >= 0 ? '+' : ''}$${Number(pnl).toFixed(2)}`;
    const msg = ev.signal?.message || trade?.notes || 'No condition message recorded.';
    if (conditionEl) {
      conditionEl.innerHTML = `<span class="text-white font-bold">#${escapeHtml(trade?.id ?? ev.marker?.id ?? '')} ${escapeHtml(label)}</span>${escapeHtml(pnlTxt)}<br><span class="text-gray-200">${escapeHtml(msg)}</span>`;
    }
  } else if (conditionEl) {
    let zone = 'inside the channel';
    if (sigma >= 1) zone = 'above +1σ';
    else if (sigma <= -1) zone = 'below -1σ';
    const degTxt = degree != null && Number.isFinite(degree) ? `, slope ${slope} ${degree >= 0 ? '+' : ''}${degree.toFixed(1)}°` : '';
    conditionEl.innerHTML = `<span class="text-gray-200">No entry/exit on this candle. Price is ${escapeHtml(zone)} (${sigma >= 0 ? '+' : ''}${sigma.toFixed(2)}σ)${escapeHtml(degTxt)}.</span>`;
  }
}

function animate() {
  animationId = requestAnimationFrame(animate);
  const delta = clock ? Math.min(0.12, clock.getDelta()) : 0;
  if (state.playing && dataLen > 1) {
    state.index += delta * state.speed;
    if (state.index >= dataLen - 1) {
      state.index = dataLen - 1;
      setPlaying(false);
    }
  }
  let i = Math.max(0, Math.min(dataLen - 1, Math.floor(state.index)));
  if (state.playing && state.pauseOnTrade && state.lastHudIndex >= 0 && i > state.lastHudIndex) {
    for (let k = state.lastHudIndex + 1; k <= i; k++) {
      if (eventByIndex.has(k)) {
        i = k;
        state.index = k;
        setPlaying(false);
        break;
      }
    }
  }
  if (i !== state.lastHudIndex) {
    if (state.lastHudIndex >= 0 && i > state.lastHudIndex) {
      for (let k = state.lastHudIndex + 1; k <= i; k++) {
        const ev = eventByIndex.get(k);
        if (ev) appendTradeLog(ev);
      }
    } else {
      const ev = eventByIndex.get(i);
      if (ev) appendTradeLog(ev);
    }
    state.lastHudIndex = i;
    updatePlayhead(i);
    updateHud(i);
    if (state.follow && state.windowSize !== 'all') applyWindow(i);
  }
  if (controls) controls.update();
  if (renderer && scene && camera) renderer.render(scene, camera);
}

function fmtHoverDuration(ms) {
  const mins = Math.max(0, Math.round(ms / 60000));
  const days = Math.floor(mins / 1440);
  const hours = Math.floor((mins % 1440) / 60);
  const minutes = mins % 60;
  if (days) return `${days}d ${hours}h`;
  if (hours) return `${hours}h ${minutes}m`;
  return `${minutes}m`;
}

function onLwcPointerMove(evt) {
  if (!lwcChart || !lwcCandleSeries || !lwcHoverState || !tooltip) return;
  if (!$('sim-show-trades')?.checked) {
    tooltip.classList.add('hidden');
    return;
  }
  const { markers, high, low, n } = lwcHoverState;
  if (!markers.length) return;
  const rect = container.getBoundingClientRect();
  const mx = evt.clientX - rect.left;
  const my = evt.clientY - rect.top;
  let best = null;
  let bestDist = Infinity;
  for (const m of markers) {
    if (m.idx < 0 || m.idx >= n) continue;
    const x = lwcChart.timeScale().timeToCoordinate(m.time);
    if (x == null) continue;
    const hiY = lwcCandleSeries.priceToCoordinate(Number(high[m.idx]));
    const loY = lwcCandleSeries.priceToCoordinate(Number(low[m.idx]));
    const anchor = m.position === 'aboveBar' ? hiY : loY;
    if (anchor == null) continue;
    const y = m.position === 'aboveBar' ? anchor - 12 : anchor + 12;
    const dx = Math.abs(mx - x);
    const dy = Math.abs(my - y);
    if (dx <= 16 && dy <= 18) {
      const dist = dx + dy;
      if (dist < bestDist) {
        best = m;
        bestDist = dist;
      }
    }
  }
  if (!best) {
    tooltip.classList.add('hidden');
    return;
  }
  showLwcMarkerTooltip(best, evt);
}

function showLwcMarkerTooltip(m, evt) {
  const trade = m.trade || {};
  const marker = m.marker || {};
  const id = trade.id ?? marker.id ?? '';
  const side = m.side || String(trade.side || '').toUpperCase() || 'LONG';
  const action = m.kind === 'entry'
    ? (side === 'SHORT' ? 'SELL' : 'BUY')
    : (side === 'SHORT' ? 'SELLCLOSE' : 'BUYCLOSE');
  const entry = Number(trade.entry_price ?? marker.entry_price);
  const exit = trade.exit_price ?? marker.exit_price;
  const pnl = trade.pnl;
  const entryTime = trade.entry_time || marker.entry_time;
  const exitTime = trade.exit_time || marker.exit_time;
  const start = entryTime ? new Date(entryTime) : null;
  const end = exitTime ? new Date(exitTime) : (start ? new Date() : null);
  const duration = start && end && !Number.isNaN(start.getTime()) && !Number.isNaN(end.getTime())
    ? fmtHoverDuration(end.getTime() - start.getTime())
    : '--';
  const pnlTxt = pnl == null ? '--' : `${Number(pnl) >= 0 ? '+' : '-'}$${Math.abs(Number(pnl)).toFixed(2)}`;
  const pnlCls = pnl == null ? 'text-gray-300' : (Number(pnl) >= 0 ? 'text-emerald-400' : 'text-rose-400');
  const actionCls = action.startsWith('SELL') ? 'text-rose-300' : 'text-emerald-300';
  tooltip.innerHTML = `
    <div class="font-bold text-white">#${escapeHtml(id)} <span class="${actionCls}">${escapeHtml(action)}</span></div>
    <div class="mt-1 grid grid-cols-2 gap-x-3 gap-y-0.5">
      <span class="text-gray-500">Entry</span><span class="text-gray-200 text-right">${Number.isFinite(entry) ? fmtPrice(entry) : '--'}</span>
      <span class="text-gray-500">Exit</span><span class="text-gray-200 text-right">${exit != null && Number.isFinite(Number(exit)) ? fmtPrice(Number(exit)) : '--'}</span>
      <span class="text-gray-500">Duration</span><span class="text-gray-200 text-right">${escapeHtml(duration)}</span>
      <span class="text-gray-500">P&amp;L</span><span class="${pnlCls} font-bold text-right">${pnlTxt}</span>
    </div>`;
  tooltip.classList.remove('hidden');
  const hostRect = container.getBoundingClientRect();
  let left = evt.clientX - hostRect.left + 14;
  let top = evt.clientY - hostRect.top + 14;
  const tw = tooltip.offsetWidth;
  const th = tooltip.offsetHeight;
  if (left + tw > hostRect.width - 6) left = evt.clientX - hostRect.left - tw - 14;
  if (top + th > hostRect.height - 6) top = evt.clientY - hostRect.top - th - 14;
  tooltip.style.left = Math.max(6, left) + 'px';
  tooltip.style.top = Math.max(6, top) + 'px';
}

function onLwcPointerLeave() {
  if (tooltip) tooltip.classList.add('hidden');
}

function onPointerMove(evt) {
  if (!renderer || !camera || !tradeMeshes.length || !tooltip) return;
  const rect = renderer.domElement.getBoundingClientRect();
  pointer.x = ((evt.clientX - rect.left) / rect.width) * 2 - 1;
  pointer.y = -((evt.clientY - rect.top) / rect.height) * 2 + 1;
  raycaster.setFromCamera(pointer, camera);
  const hits = raycaster.intersectObjects(tradeMeshes, false);
  if (!hits.length) {
    tooltip.classList.add('hidden');
    return;
  }
  const mesh = hits[0].object;
  const ud = mesh.userData || {};
  const trade = ud.trade || ud.marker || {};
  const signal = eventByIndex.get(ud.idx)?.signal;
  const label = actionLabel({ kind: ud.kind, trade: ud.trade, marker: ud.marker, signal });
  const msg = signal?.message || trade.notes || 'No condition message.';
  tooltip.innerHTML = `
    <div class="font-bold text-white">#${escapeHtml(trade.id ?? '')} <span class="${actionClass(label)}">${escapeHtml(label)}</span></div>
    <div class="mt-1 text-gray-300">Entry ${fmtPrice(Number(trade.entry_price))}</div>
    <div class="text-gray-300">Exit ${trade.exit_price != null ? fmtPrice(Number(trade.exit_price)) : '-'}</div>
    <div class="text-gray-300">PnL ${trade.pnl != null ? `${Number(trade.pnl) >= 0 ? '+' : ''}$${Number(trade.pnl).toFixed(2)}` : '-'}</div>
    <div class="mt-1.5 pt-1.5 border-t border-gray-800 text-gray-400 whitespace-normal break-words">${escapeHtml(msg)}</div>`;
  tooltip.classList.remove('hidden');
  const hostRect = container.getBoundingClientRect();
  let left = evt.clientX - hostRect.left + 14;
  let top = evt.clientY - hostRect.top + 14;
  const tw = tooltip.offsetWidth;
  const th = tooltip.offsetHeight;
  if (left + tw > hostRect.width - 6) left = evt.clientX - hostRect.left - tw - 14;
  if (top + th > hostRect.height - 6) top = evt.clientY - hostRect.top - th - 14;
  tooltip.style.left = Math.max(6, left) + 'px';
  tooltip.style.top = Math.max(6, top) + 'px';
}

function onPointerLeave() {
  if (tooltip) tooltip.classList.add('hidden');
}

async function openSimulation() {
  if (!overlay) return;
  overlay.classList.remove('hidden');
  if (loading) loading.classList.remove('hidden');
  if (loadingText) loadingText.textContent = 'Calling strategy backtest…';
  if (tooltip) tooltip.classList.add('hidden');
  populateParams();
  try {
    const data = await callBacktest();
    buildScene(data);
    const meta = data.sim_meta || {};
    const qtyField = document.querySelector('#sim-params [data-param="qty"]');
    if (qtyField && !qtyField.value && meta.qty) qtyField.value = String(Number(meta.qty));
    const intervalField = document.querySelector('#sim-params [data-param="interval"]');
    if (intervalField && meta.interval) intervalField.value = meta.interval;
    if (loading) loading.classList.add('hidden');
    if (startAtEnd && dataLen > 1) {
      state.index = dataLen - 1;
      state.lastHudIndex = dataLen - 1;
      updatePlayhead(dataLen - 1);
      updateHud(dataLen - 1);
      if (state.windowSize === 'all') fitAll(); else applyWindow(dataLen - 1);
      setPlaying(false);
    } else {
      setPlaying(true);
    }
    connectLiveStream();
    if (liveLastPrice != null) applyLivePrice(liveLastPrice);
    return data;
  } catch (err) {
    if (loadingText) loadingText.textContent = `Simulation error: ${err.message || err}`;
    if (conditionEl) conditionEl.textContent = String(err.message || err);
    return null;
  }
}

function closeSimulation() {
  setPlaying(false);
  if (simPage) {
    if (returnUrl) window.location.href = returnUrl;
    else window.close();
    return;
  }
  if (overlay) overlay.classList.add('hidden');
  disposeScene();
}

function liveStreamUrl(symbol, interval) {
  const sym = String(symbol || '').toLowerCase();
  if (liveMarket === 'spot') {
    return `wss://stream.binance.com:9443/ws/${sym}@kline_${interval}`;
  }
  const host = liveForceDemoHost ? 'wss://fstream.binancefuture.com' : 'wss://fstream.binance.com';
  return `${host}/ws/${sym}@kline_${interval}`;
}

function applyLivePrice(price, kline = null) {
  if (!Number.isFinite(price)) return;
  const prevPrice = liveLastPrice;
  liveLastPrice = price;
  const formatted = fmtPrice(price);
  setText('sim-live-price', formatted);
  setText('sim-ws-price', formatted);
  const wsPriceEl = $('sim-ws-price');
  if (wsPriceEl && prevPrice !== null && prevPrice !== price) {
    wsPriceEl.className = `font-bold ${price > prevPrice ? 'text-emerald-400' : 'text-rose-400'}`;
  }

  if (kline && dataLen > 0 && state.liveCandlesMesh && state.liveLastIdx != null) {
    const idx = state.liveLastIdx;
    const rawO = Number(kline.o);
    const rawH = Number(kline.h);
    const rawL = Number(kline.l);
    const isHeikin = !String($('sim-subtitle')?.textContent || '').toLowerCase().includes('raw');
    let o = rawO;
    let c = price;
    if (isHeikin && idx > 0 && state.open && state.close) {
      o = (Number(state.open[idx - 1]) + Number(state.close[idx - 1])) / 2;
      c = (rawO + rawH + rawL + price) / 4;
    }
    const h = Math.max(rawH, o, c);
    const l = Math.min(rawL, o, c);
    if (state.open) state.open[idx] = o;
    if (state.high) state.high[idx] = h;
    if (state.low) state.low[idx] = l;
    if (state.close) state.close[idx] = c;
    if (state.yAt && state.liveXAt && state.liveYScale) {
      const rSt = (state.renkoStep && state.renkoPrev)
        ? state.renkoStep(state.renkoPrev, c)
        : { brickLow: o, brickHigh: c, brickDir: c >= o ? 1 : -1 };
      if (lwcCandleSeries && lwcBrickTimes[idx] != null) {
        const bO = rSt.brickDir >= 0 ? rSt.brickLow : rSt.brickHigh;
        const bC = rSt.brickDir >= 0 ? rSt.brickHigh : rSt.brickLow;
        try {
          lwcCandleSeries.update({
            time: lwcBrickTimes[idx],
            open: bO,
            high: Math.max(bO, bC),
            low: Math.min(bO, bC),
            close: bC,
          });
        } catch (_) {}
      }
      const color = new THREE.Color(rSt.brickDir >= 0 ? 0x10b981 : 0xf43f5e);
      const minBody = Number(state.liveMinBody) || 0.015;
      const bodyH = Math.max(minBody, Math.abs(rSt.brickHigh - rSt.brickLow) * state.liveYScale);
      const dummy = new THREE.Object3D();
      dummy.position.set(state.liveXAt(idx), state.yAt((rSt.brickLow + rSt.brickHigh) / 2), 0);
      dummy.scale.set(1, bodyH, 1);
      dummy.updateMatrix();
      state.liveCandlesMesh.setMatrixAt(idx, dummy.matrix);
      state.liveCandlesMesh.setColorAt(idx, color);
      state.liveCandlesMesh.instanceMatrix.needsUpdate = true;
      if (state.liveCandlesMesh.instanceColor) state.liveCandlesMesh.instanceColor.needsUpdate = true;

      const yClose = state.yAt(c);
      for (const geo of [state.livePathGeo, state.liveGlowGeo]) {
        const pos = geo && geo.attributes && geo.attributes.position;
        if (pos) {
          pos.setY(idx, yClose);
          pos.needsUpdate = true;
        }
      }
    }
    if (Math.floor(state.index) >= idx) {
      updateHud(idx);
      setText('sim-live-price', formatted);
    }
  }

  if (!playheadDot || dataLen < 1) return;
  if (Math.floor(state.index) >= dataLen - 1) {
    playheadDot.position.y = state.yAt(price);
  }
}

async function refreshLiveData() {
  try {
    const keepIndex = state.windowSize === 'all' ? null : Math.floor(state.index);
    const data = await callBacktest();
    buildScene(data);
    const target = startAtEnd ? dataLen - 1 : Math.min(dataLen - 1, keepIndex == null ? dataLen - 1 : keepIndex);
    state.index = target;
    state.lastHudIndex = target;
    updatePlayhead(target);
    updateHud(target);
    if (state.windowSize === 'all') fitAll(); else applyWindow(target);
    if (liveLastPrice != null) applyLivePrice(liveLastPrice);
    connectLiveStream();
  } catch (_) {}
}

function connectLiveStream() {
  if (!liveEnabled) return;
  const symbol = liveSymbol || String(payload.bot?.symbol || simConfig?.symbol || '').toLowerCase();
  const interval = liveInterval || String(payload.bot?.interval || simConfig?.interval || '').toLowerCase();
  if (!symbol || !interval) return;
  const key = `${liveMarket}:${symbol}:${interval}`;
  if (key === liveKey && liveSocket && (liveSocket.readyState === WebSocket.OPEN || liveSocket.readyState === WebSocket.CONNECTING)) return;
  liveKey = key;
  try { if (liveSocket) liveSocket.close(); } catch (_) {}
  let ws;
  try { ws = new WebSocket(liveStreamUrl(symbol, interval)); } catch (_) { return; }
  liveSocket = ws;
  ws.onopen = () => {
    liveFailures = 0;
    clearTimeout(liveTickTimeout);
    liveTickTimeout = setTimeout(() => {
      if (!liveForceDemoHost && liveMarket !== 'spot') {
        liveForceDemoHost = true;
        try { ws.close(); } catch (_) {}
      }
    }, 5000);
    const dot = $('sim-ws-dot');
    if (dot) dot.className = 'w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse';
  };
  ws.onmessage = (ev) => {
    clearTimeout(liveTickTimeout);
    let msg;
    try { msg = JSON.parse(ev.data); } catch (_) { return; }
    const k = msg && msg.k;
    if (!k) return;
    applyLivePrice(Number(k.c), k);
    if (k.x) {
      clearTimeout(liveRefreshTimer);
      liveRefreshTimer = setTimeout(refreshLiveData, 1000);
    }
  };
  ws.onclose = () => {
    clearTimeout(liveTickTimeout);
    const dot = $('sim-ws-dot');
    if (dot) dot.className = 'w-1.5 h-1.5 rounded-full bg-amber-400';
    if (!liveEnabled) return;
    liveSocket = null;
    liveFailures += 1;
    const delay = Math.min(60000, 3000 * Math.pow(2, Math.min(liveFailures, 4)));
    setTimeout(connectLiveStream, delay);
  };
  ws.onerror = () => { try { ws.close(); } catch (_) {} };
}

function resetView() {
  state.windowSize = 'all';
  const sel = $('sim-window');
  if (sel) sel.value = 'all';
  fitAll();
}

function showAiModal() {
  if (aiModal) aiModal.style.display = 'flex';
}

function hideAiModal() {
  if (aiModal) aiModal.style.display = 'none';
}

function openAiCoach() {
  showAiModal();
  if (aiReportEl) {
    aiReportEl.classList.add('hidden');
    aiReportEl.innerHTML = '';
  }
  if (aiReanalysisEl) {
    aiReanalysisEl.classList.add('hidden');
    aiReanalysisEl.innerHTML = '';
  }
  if (aiLogWrap) aiLogWrap.classList.add('hidden');
  if (aiUndoBtn) aiUndoBtn.classList.add('hidden');
  if (aiRerunBtn) aiRerunBtn.classList.add('hidden');
  if (aiModelEl) aiModelEl.textContent = '';
  if (aiStatusEl) aiStatusEl.innerHTML = 'Add feedback or upload a screenshot, then click <span class="text-purple-300 font-bold">Run AI analysis</span>.';
}

function setAiUserImage(dataUrl, name) {
  aiUserImage = dataUrl || '';
  aiUserImageName = name || '';
  if (aiFileNameEl) aiFileNameEl.textContent = aiUserImage ? (name || 'image') : '';
  if (aiFileClearBtn) aiFileClearBtn.classList.toggle('hidden', !aiUserImage);
  if (aiPreviewEl) {
    if (aiUserImage) {
      aiPreviewEl.src = aiUserImage;
      aiPreviewEl.classList.remove('hidden');
    } else {
      aiPreviewEl.removeAttribute('src');
      aiPreviewEl.classList.add('hidden');
    }
  }
}

function clearAiUpload() {
  if (aiFileEl) aiFileEl.value = '';
  setAiUserImage('', '');
}

async function fileToDataUrl(file) {
  return new Promise((resolve) => {
    const reader = new FileReader();
    reader.onerror = () => resolve('');
    reader.onload = () => {
      const img = new Image();
      img.onerror = () => resolve(String(reader.result || ''));
      img.onload = () => {
        try {
          const scale = Math.min(1, 1200 / Math.max(1, img.width));
          const canvas = document.createElement('canvas');
          canvas.width = Math.max(1, Math.round(img.width * scale));
          canvas.height = Math.max(1, Math.round(img.height * scale));
          const ctx = canvas.getContext('2d');
          if (!ctx) {
            resolve(String(reader.result || ''));
            return;
          }
          ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
          resolve(canvas.toDataURL('image/jpeg', 0.85));
        } catch (_) {
          resolve(String(reader.result || ''));
        }
      };
      img.src = String(reader.result || '');
    };
    reader.readAsDataURL(file);
  });
}

function aiSavedSuffix(data) {
  const bits = [];
  if (data && data.saved) bits.push('saved to portfolio bot');
  if (data && data.portfolio_updated) bits.push(`${data.portfolio_updated} portfolio symbol${data.portfolio_updated === 1 ? '' : 's'} updated`);
  return bits.length ? ` · ${bits.join(' · ')}` : '';
}

function setAiStatus(html) {
  if (!aiStatusEl) return;
  aiStatusEl.innerHTML = html;
  aiStatusEl.classList.remove('hidden');
}

function nextFrame() {
  return new Promise((resolve) => {
    requestAnimationFrame(() => requestAnimationFrame(() => resolve()));
  });
}

function captureCanvas(canvas, maxWidth = 1100) {
  if (!canvas) return '';
  try {
    const w = canvas.width;
    const h = canvas.height;
    if (!w || !h) return '';
    const scale = Math.min(1, maxWidth / w);
    const off = document.createElement('canvas');
    off.width = Math.max(1, Math.round(w * scale));
    off.height = Math.max(1, Math.round(h * scale));
    const ctx = off.getContext('2d');
    if (!ctx) return '';
    ctx.drawImage(canvas, 0, 0, off.width, off.height);
    return off.toDataURL('image/jpeg', 0.82);
  } catch (_) {
    return '';
  }
}

async function captureAnalysisImages() {
  let chartImage = '';
  let pnlImage = '';
  const prevWindowSize = state.windowSize;
  const prevWindowValue = $('sim-window') ? $('sim-window').value : null;
  try {
    if (renderer && renderer.domElement) {
      resetView();
      await nextFrame();
      chartImage = captureCanvas(renderer.domElement, 1100);
      state.windowSize = prevWindowSize;
      const sel = $('sim-window');
      if (sel && prevWindowValue != null) sel.value = prevWindowValue;
      if (state.windowSize === 'all') fitAll();
      else applyWindow(Math.floor(state.index));
    }
  } catch (_) {}
  try {
    drawPnlChart(Math.max(0, dataLen - 1));
    await nextFrame();
    pnlImage = captureCanvas($('sim-pnl-chart'), 1100);
    drawPnlChart(Math.floor(state.index));
  } catch (_) {}
  return { chart_image: chartImage, pnl_image: pnlImage };
}

function applyParamValues(values) {
  if (!values) return 0;
  let applied = 0;
  for (const [key, raw] of Object.entries(values)) {
    const el = document.querySelector(`#sim-params [data-param="${key}"]`);
    if (!el) continue;
    let next;
    let current;
    if (el.type === 'checkbox') {
      next = !!raw;
      current = el.checked;
      if (next !== current) applied += 1;
      el.checked = next;
    } else {
      next = String(raw);
      current = String(el.value);
      if (next !== current) applied += 1;
      el.value = next;
    }
  }
  return applied;
}

function aiValueText(value) {
  if (typeof value === 'boolean') return value ? 'On' : 'Off';
  if (typeof value === 'number') return Number.isInteger(value) ? String(value) : String(value);
  return String(value);
}

function buildAiReportSection(report, suggestions, beforeSummary, afterSummary, appliedCount, validation, additions, removals) {
  const mistakes = Array.isArray(report?.mistakes) ? report.mistakes.filter(Boolean) : [];
  const changes = Object.entries(suggestions || {});
  const adds = Object.entries(additions || {});
  const removes = Array.isArray(removals) ? removals.filter(Boolean) : [];
  const money = (v) => `$${Number(v || 0).toFixed(2)}`;
  const before = beforeSummary || {};
  const after = afterSummary || {};
  return `
    ${report?.diagnosis ? `<div>
      <div class="text-[10px] uppercase tracking-wider text-gray-500 mb-1">Diagnosis</div>
      <div class="text-gray-200 whitespace-pre-wrap">${escapeHtml(report.diagnosis)}</div>
    </div>` : ''}
    ${report?.exit_analysis ? `<div>
      <div class="text-[10px] uppercase tracking-wider text-gray-500 mb-1">Where trades were left</div>
      <div class="text-gray-300 whitespace-pre-wrap">${escapeHtml(report.exit_analysis)}</div>
    </div>` : ''}
    ${mistakes.length ? `<div>
      <div class="text-[10px] uppercase tracking-wider text-gray-500 mb-1">Mistakes found</div>
      <ul class="list-disc list-inside space-y-1 text-gray-300">${mistakes.map((m) => `<li>${escapeHtml(m)}</li>`).join('')}</ul>
    </div>` : ''}
    <div>
      <div class="text-[10px] uppercase tracking-wider text-gray-500 mb-1">
        AI parameter changes
        ${appliedCount ? `<span class="text-emerald-400 normal-case">· ${appliedCount} applied &amp; re-simulated</span>` : ''}
      </div>
      ${changes.length
        ? `<div class="grid grid-cols-1 sm:grid-cols-2 gap-1.5 font-mono text-[11px] text-emerald-300">${changes.map(([key, value]) => `<div class="flex justify-between gap-2 rounded bg-[#05080c] border border-gray-800 px-2 py-1"><span class="text-gray-400">${escapeHtml(key)}</span><span>${escapeHtml(aiValueText(value))}</span></div>`).join('')}</div>`
        : `<div class="text-gray-500 text-xs">${validation && validation.tested ? 'AI suggestions were backtested and rejected because they did not improve this sample.' : 'No parameter changes suggested.'}</div>`}
      ${adds.length ? `<div class="mt-2 text-[10px] font-mono text-cyan-300">Added: ${adds.map(([k, v]) => `${escapeHtml(k)}=${escapeHtml(aiValueText(v))}`).join(', ')}</div>` : ''}
      ${removes.length ? `<div class="mt-1 text-[10px] font-mono text-rose-300">Removed: ${removes.map((k) => escapeHtml(k)).join(', ')}</div>` : ''}
      ${validation && validation.tested ? `<div class="mt-1.5 text-[10px] font-mono text-gray-500">Validated ${validation.tested} candidate${validation.tested === 1 ? '' : 's'} on this sample · ${validation.improved ? 'an improving combination was found' : 'no improving combination found'}.</div>` : ''}
    </div>
    ${report?.expected_effect ? `<div>
      <div class="text-[10px] uppercase tracking-wider text-gray-500 mb-1">Expected effect</div>
      <div class="text-gray-300 whitespace-pre-wrap">${escapeHtml(report.expected_effect)}</div>
    </div>` : ''}
    ${afterSummary ? `<div class="rounded-lg border border-gray-800 bg-[#05080c] p-3 text-[11px] font-mono space-y-1">
      <div class="text-[10px] uppercase tracking-wider text-gray-500 mb-1">Performance improvement</div>
      <div class="flex justify-between gap-3"><span class="text-gray-500">Trades</span><span class="text-gray-200">${before.total_trades ?? '-'} → ${after.total_trades ?? '-'}</span></div>
      <div class="flex justify-between gap-3"><span class="text-gray-500">Win rate</span><span class="text-gray-200">${before.win_rate ?? '-'}% → ${after.win_rate ?? '-'}%</span></div>
      <div class="flex justify-between gap-3"><span class="text-gray-500">Net PnL</span><span class="${Number(after.net_pnl || 0) >= Number(before.net_pnl || 0) ? 'text-emerald-400' : 'text-rose-400'}">${money(before.net_pnl)} → ${money(after.net_pnl)}</span></div>
      <div class="flex justify-between gap-3"><span class="text-gray-500">Max drawdown</span><span class="text-gray-200">${money(before.max_drawdown)} → ${money(after.max_drawdown)}</span></div>
    </div>` : ''}
  `;
}

function renderAiReport(report, suggestions, beforeSummary, afterSummary, appliedCount, validation, additions, removals) {
  if (!aiReportEl) return;
  aiReportEl.innerHTML = buildAiReportSection(report, suggestions, beforeSummary, afterSummary, appliedCount, validation, additions, removals);
  aiReportEl.classList.remove('hidden');
  if (aiReanalysisEl) aiReanalysisEl.classList.add('hidden');
}

function renderAiReanalysis(report, suggestions, beforeSummary, afterSummary, validation, additions, removals) {
  if (!aiReanalysisEl) return;
  aiReanalysisEl.innerHTML = `
    <div class="text-xs font-bold text-purple-300 flex items-center gap-2">
      <i class="fa-solid fa-arrows-rotate"></i> Re-analysis after AI changes
    </div>
    ${buildAiReportSection(report, suggestions, beforeSummary, afterSummary, 0, validation, additions, removals)}
  `;
  aiReanalysisEl.classList.remove('hidden');
}

async function loadAiHistory() {
  if (!aiHistoryWrap || !aiHistoryBody) return;
  aiHistoryWrap.classList.remove('hidden');
  aiHistoryBody.innerHTML = '<div class="p-3 text-[11px] text-gray-400">Loading…</div>';
  try {
    const botId = payload.bot?.id;
    if (!botId) throw new Error('Bot id is missing.');
    const res = await fetch(`/api/bot/${botId}/simulate/ai/history/`);
    const data = await res.json().catch(() => ({ ok: false, error: `Invalid response (HTTP ${res.status})` }));
    if (!data.ok || !Array.isArray(data.history)) throw new Error(data.error || 'Could not load history.');
    if (!data.history.length) {
      aiHistoryBody.innerHTML = '<div class="p-3 text-[11px] text-gray-500">No AI analyses stored yet.</div>';
      return;
    }
    const rows = data.history.map((h) => {
      const before = h.before_summary || {};
      const after = h.after_summary || {};
      const changes = Object.entries(h.suggestions || {});
      const adds = Object.entries(h.additions || {}).filter(([k]) => !(h.suggestions && k in h.suggestions));
      const rems = h.removals || [];
      const changeTxt = [
        ...changes.map(([k, v]) => `${k}=${typeof v === 'boolean' ? (v ? 'on' : 'off') : v}`),
        ...adds.map(([k, v]) => `+${k}=${v}`),
        ...rems.map((k) => `-${k}`),
      ].join(', ') || '—';
      const when = h.created_at
        ? new Date(h.created_at).toLocaleString('en-IN', { timeZone: 'Asia/Kolkata', month: 'short', day: '2-digit', hour: '2-digit', minute: '2-digit' })
        : '-';
      const netB = Number(before.net_pnl || 0);
      const netA = Number(after.net_pnl || 0);
      const cls = netA >= netB ? 'text-emerald-400' : 'text-rose-400';
      return `<tr class="border-b border-gray-800/60 align-top">
        <td class="px-2 py-1.5 text-[10px] text-gray-400 whitespace-nowrap">${escapeHtml(when)}</td>
        <td class="px-2 py-1.5 text-[10px] font-mono text-gray-300 max-w-[220px] break-words" title="${escapeHtml(JSON.stringify(h.params || {}))}">${escapeHtml(changeTxt)}</td>
        <td class="px-2 py-1.5 text-[10px] font-mono text-gray-300 whitespace-nowrap">${before.total_trades ?? '-'} · ${before.win_rate ?? '-'}% · $${netB.toFixed(2)}</td>
        <td class="px-2 py-1.5 text-[10px] font-mono ${cls} whitespace-nowrap">${after.total_trades ?? '-'} · ${after.win_rate ?? '-'}% · $${netA.toFixed(2)}</td>
        <td class="px-2 py-1.5 text-[10px] ${h.improved ? 'text-emerald-400' : 'text-gray-500'} whitespace-nowrap">${h.improved ? 'improved' : 'no change'}${h.validated_tested ? ` · ${h.validated_tested} tested` : ''}</td>
        <td class="px-2 py-1.5 text-[10px] text-gray-300 max-w-[320px] whitespace-normal" title="${escapeHtml((h.diagnosis || '') + '\n\n' + (h.exit_analysis || ''))}">${escapeHtml((h.diagnosis || '').slice(0, 180))}${h.exit_analysis ? `<div class="text-gray-500 mt-0.5">${escapeHtml(h.exit_analysis.slice(0, 140))}</div>` : ''}</td>
      </tr>`;
    }).join('');
    aiHistoryBody.innerHTML = `<table class="w-full text-left">
      <thead class="bg-[#161b22] text-gray-400 text-[10px] uppercase tracking-wider">
        <tr>
          <th class="px-2 py-1.5">When</th>
          <th class="px-2 py-1.5">AI changes</th>
          <th class="px-2 py-1.5">Before</th>
          <th class="px-2 py-1.5">After</th>
          <th class="px-2 py-1.5">Result</th>
          <th class="px-2 py-1.5">Diagnosis</th>
        </tr>
      </thead>
      <tbody>${rows}</tbody>
    </table>`;
  } catch (err) {
    aiHistoryBody.innerHTML = `<div class="p-3 text-[11px] text-rose-400">${escapeHtml(err.message || String(err))}</div>`;
  }
}

function downloadAiLog() {
  if (!aiLogText) return;
  const blob = new Blob([aiLogText], { type: 'text/plain;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = `simulation-log-${payload.bot?.symbol || 'bot'}-${Date.now()}.txt`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function requestAiAnalysis(params, images) {
  const botId = payload.bot?.id;
  if (!botId) throw new Error('Bot id is missing from the page payload.');
  const res = await fetch(`/api/bot/${botId}/simulate/ai/`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getToken() },
    body: JSON.stringify({
      params,
      remove_params: aiRemovals,
      source: simSource,
      chart_image: images.chart_image,
      pnl_image: images.pnl_image,
      user_image: aiUserImage,
      user_note: aiNoteEl ? aiNoteEl.value.trim() : '',
      persist: aiPersistEl ? aiPersistEl.checked : true,
      apply_to_portfolio: aiPortfolioEl ? aiPortfolioEl.checked : false,
    }),
  });
  const data = await res.json().catch(() => ({ ok: false, error: `Invalid response (HTTP ${res.status})` }));
  if (data.log) {
    aiLogText = data.log;
    if (aiLogEl) aiLogEl.textContent = data.log;
    if (aiLogWrap) aiLogWrap.classList.remove('hidden');
  }
  return data;
}

async function reanalyzeAfterChanges(originalBefore) {
  try {
    setAiStatus('<i class="fa-solid fa-circle-notch fa-spin mr-1"></i> Re-analysing the new simulation and comparing performance…');
    const images = await captureAnalysisImages();
    const params = collectParams();
    const data = await requestAiAnalysis(params, images);
    if (!data.ok) {
      if (aiReanalysisEl) {
        aiReanalysisEl.innerHTML = `<div class="text-xs font-bold text-rose-400">Re-analysis failed</div><div class="text-[11px] text-gray-300 mt-1">${escapeHtml(data.error || 'Unknown error')}</div>`;
        aiReanalysisEl.classList.remove('hidden');
      }
      setAiStatus(`<span class="text-amber-300">Re-analysis failed.</span> <span class="text-gray-300">${escapeHtml(data.error || 'Unknown error')}</span>`);
      return null;
    }
    const report = data.report || {};
    const suggestions = data.suggestions || {};
    const additions = data.additions || {};
    const removals = data.removals || [];
    aiLastReport = report;
    aiLastSuggestions = suggestions;
    aiLastAdditions = additions;
    aiLastRemovals = Array.from(new Set([...aiRemovals, ...removals]));
    if (aiModelEl) aiModelEl.textContent = report.model ? `· ${report.model}` : '';
    const current = data.before_summary || null;
    const potential = data.validation && data.validation.improved ? data.validation.after_summary : null;
    renderAiReanalysis(report, suggestions, current, potential, data.validation, additions, removals);
    const hasMore = (suggestions && Object.keys(suggestions).length) || (removals && removals.length) || (additions && Object.keys(additions).length);
    if (aiRerunBtn) aiRerunBtn.classList.toggle('hidden', !hasMore);
    if (hasMore) {
      setAiStatus(`<span class="text-emerald-400">Re-analysis complete.</span> <span class="text-gray-300">Further improvements were found — review them below or apply again.${aiSavedSuffix(data)}</span>`);
    } else {
      setAiStatus(`<span class="text-emerald-400">Re-analysis complete.</span> <span class="text-gray-300">No further improvements found on this sample.${aiSavedSuffix(data)}</span>`);
    }
    return data;
  } catch (err) {
    setAiStatus(`<span class="text-rose-400">Re-analysis failed:</span> <span class="text-gray-300">${escapeHtml(err.message || String(err))}</span>`);
    return null;
  }
}

async function runAiCoach() {
  if (aiBusy) return;
  aiBusy = true;
  const aiBtn = $('sim-ai');
  const aiRunBtn = $('sim-ai-run');
  if (aiBtn) {
    aiBtn.disabled = true;
    aiBtn.innerHTML = '<i class="fa-solid fa-circle-notch fa-spin"></i> Analyzing…';
  }
  if (aiRunBtn) aiRunBtn.disabled = true;
  showAiModal();
  if (aiReportEl) {
    aiReportEl.classList.add('hidden');
    aiReportEl.innerHTML = '';
  }
  if (aiReanalysisEl) {
    aiReanalysisEl.classList.add('hidden');
    aiReanalysisEl.innerHTML = '';
  }
  if (aiLogWrap) aiLogWrap.classList.add('hidden');
  if (aiUndoBtn) aiUndoBtn.classList.add('hidden');
  if (aiRerunBtn) aiRerunBtn.classList.add('hidden');
  if (aiModelEl) aiModelEl.textContent = '';
  aiRemovals = [];
  setAiStatus('<i class="fa-solid fa-circle-notch fa-spin mr-1"></i> Capturing chart and building the complete simulation log…');
  try {
    const images = await captureAnalysisImages();
    setAiStatus('<i class="fa-solid fa-circle-notch fa-spin mr-1"></i> AI is reviewing the trade log, charts and exit quality…');
    const params = collectParams();
    aiPreviousParams = { ...params };
    const data = await requestAiAnalysis(params, images);
    if (!data.ok) {
      setAiStatus(`<span class="text-rose-400">AI analysis failed:</span> <span class="text-gray-300">${escapeHtml(data.error || 'Unknown error')}</span>`);
      return;
    }
    const report = data.report || {};
    aiLastReport = report;
    aiBeforeSummary = data.before_summary || null;
    aiOriginalBefore = aiBeforeSummary;
    if (aiModelEl) aiModelEl.textContent = report.model ? `· ${report.model}` : '';
    const suggestions = data.suggestions || {};
    const additions = data.additions || {};
    const removals = data.removals || [];
    const validation = data.validation || null;
    aiLastSuggestions = suggestions;
    aiLastAdditions = additions;
    aiLastRemovals = removals;
    let applied = 0;
    let afterSummary = null;
    const hasChanges = Object.keys(suggestions).length || Object.keys(additions).length || removals.length;
    if (hasChanges) {
      applied = applyParamValues(suggestions) + applyParamValues(additions);
      aiRemovals = Array.from(new Set([...aiRemovals, ...removals]));
      setAiStatus('<i class="fa-solid fa-circle-notch fa-spin mr-1"></i> Applying AI settings and re-simulating…');
      const afterData = await openSimulation();
      afterSummary = afterData?.summary || validation?.after_summary || null;
      if (aiUndoBtn) aiUndoBtn.classList.remove('hidden');
      renderAiReport(report, suggestions, data.before_summary, afterSummary, applied, validation, additions, removals);
      await reanalyzeAfterChanges(aiOriginalBefore);
    } else if (validation && validation.tested) {
      setAiStatus('<span class="text-amber-300">AI analysis complete.</span> <span class="text-gray-300">Suggestions were backtested but did not improve this sample, so no changes were applied.</span>');
      renderAiReport(report, suggestions, data.before_summary, null, 0, validation, additions, removals);
    } else {
      setAiStatus('<span class="text-amber-300">AI analysis complete.</span> <span class="text-gray-300">No parameter changes were suggested.</span>');
      renderAiReport(report, suggestions, data.before_summary, null, 0, validation, additions, removals);
    }
  } catch (err) {
    setAiStatus(`<span class="text-rose-400">AI request failed:</span> <span class="text-gray-300">${escapeHtml(err.message || String(err))}</span>`);
  } finally {
    aiBusy = false;
    if (aiBtn) {
      aiBtn.disabled = false;
      aiBtn.innerHTML = '<i class="fa-solid fa-wand-magic-sparkles"></i> AI Coach';
    }
    if (aiRunBtn) aiRunBtn.disabled = false;
  }
}

async function undoAiChanges() {
  if (!aiPreviousParams) return;
  aiRemovals = [];
  applyParamValues(aiPreviousParams);
  aiLastSuggestions = {};
  aiLastAdditions = {};
  aiLastRemovals = [];
  aiLastReport = null;
  setAiStatus('<i class="fa-solid fa-circle-notch fa-spin mr-1"></i> Restoring the previous settings and re-simulating…');
  const data = await openSimulation();
  if (aiUndoBtn) aiUndoBtn.classList.add('hidden');
  if (aiRerunBtn) aiRerunBtn.classList.add('hidden');
  if (aiReportEl) aiReportEl.classList.add('hidden');
  if (aiReanalysisEl) aiReanalysisEl.classList.add('hidden');
  setAiStatus(`<span class="text-amber-300">AI changes reverted.</span> <span class="text-gray-300">Back to the original settings${data?.summary ? ` · Net $${Number(data.summary.net_pnl || 0).toFixed(2)}` : ''}.</span>`);
}

async function reapplyAiChanges() {
  const suggestions = aiLastSuggestions || {};
  const additions = aiLastAdditions || {};
  const removals = aiLastRemovals || [];
  const hasChanges = Object.keys(suggestions).length || Object.keys(additions).length || removals.length;
  if (!hasChanges) return;
  const applied = applyParamValues(suggestions) + applyParamValues(additions);
  aiRemovals = Array.from(new Set([...aiRemovals, ...removals]));
  if (aiUndoBtn) aiUndoBtn.classList.remove('hidden');
  if (aiRerunBtn) aiRerunBtn.classList.add('hidden');
  setAiStatus('<i class="fa-solid fa-circle-notch fa-spin mr-1"></i> Applying further AI changes and re-simulating…');
  const data = await openSimulation();
  await reanalyzeAfterChanges(aiOriginalBefore || aiBeforeSummary);
}

function bindControls() {
  $('simulate-btn')?.addEventListener('click', openSimulation);
  $('sim-run')?.addEventListener('click', openSimulation);
  $('sim-panel-toggle')?.addEventListener('click', () => {
    const panel = $('sim-controls-panel');
    if (!panel) return;
    const nowHidden = panel.classList.toggle('hidden');
    $('sim-panel-toggle')?.classList.toggle('bg-gray-700', !nowHidden);
  });
  $('sim-panel-close')?.addEventListener('click', () => {
    $('sim-controls-panel')?.classList.add('hidden');
    $('sim-panel-toggle')?.classList.remove('bg-gray-700');
  });
  $('sim-save-params')?.addEventListener('click', saveParamsToPortfolio);
  for (const [toggleId, bodyId, chevronId] of [
    ['sim-live-toggle', 'sim-live-body', 'sim-live-chevron'],
    ['sim-open-toggle', 'sim-open-body', 'sim-open-chevron'],
    ['sim-condition-toggle', 'sim-condition-body', 'sim-condition-chevron'],
    ['sim-legend-toggle', 'sim-legend-body', 'sim-legend-chevron'],
    ['sim-stats-toggle', 'sim-stats-detail', 'sim-stats-chevron'],
    ['sim-stats-main-toggle', 'sim-stats-body', 'sim-stats-main-chevron'],
    ['sim-controls-toggle', 'sim-controls-wrap', 'sim-controls-chevron'],
  ]) {
    $(toggleId)?.addEventListener('click', () => {
      const body = $(bodyId);
      if (!body) return;
      const hidden = body.classList.toggle('hidden');
      const btn = $(toggleId);
      if (btn) btn.setAttribute('aria-expanded', hidden ? 'false' : 'true');
      const chev = $(chevronId);
      if (chev) chev.className = `fa-solid ${hidden ? 'fa-chevron-right' : 'fa-chevron-down'} text-[8px]`;
    });
  }
  $('sim-params-toggle')?.addEventListener('click', () => {
    const wrap = $('sim-params-wrap');
    if (!wrap) return;
    const hidden = wrap.classList.toggle('hidden');
    const btn = $('sim-params-toggle');
    if (btn) btn.setAttribute('aria-expanded', hidden ? 'false' : 'true');
    const chev = $('sim-params-chevron');
    if (chev) chev.className = `fa-solid ${hidden ? 'fa-chevron-right' : 'fa-chevron-down'} text-[8px]`;
  });
  $('sim-close')?.addEventListener('click', closeSimulation);
  $('sim-reset-view')?.addEventListener('click', resetView);
  $('sim-zoom-in')?.addEventListener('click', () => zoomBy(1.3));
  $('sim-zoom-out')?.addEventListener('click', () => zoomBy(1 / 1.3));
  $('sim-log-clear')?.addEventListener('click', clearTradeLog);
  $('sim-trades-body')?.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-trade-note]');
    if (btn) openTradeNote(btn.dataset.tradeNote);
  });
  $('sim-stats-grid')?.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-metric]');
    if (btn) openMetricGuide(btn.dataset.metric);
  });
  $('sim-metric-close')?.addEventListener('click', closeMetricGuide);
  $('sim-metric-modal')?.addEventListener('click', (e) => { if (e.target === $('sim-metric-modal')) closeMetricGuide(); });
  $('sim-note-close')?.addEventListener('click', closeTradeNote);
  $('sim-note-modal')?.addEventListener('click', (e) => { if (e.target === $('sim-note-modal')) closeTradeNote(); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') { closeTradeNote(); closeMetricGuide(); } });
  $('sim-ai')?.addEventListener('click', openAiCoach);
  $('sim-ai-run')?.addEventListener('click', runAiCoach);
  aiFileEl?.addEventListener('change', async () => {
    const file = aiFileEl.files && aiFileEl.files[0];
    if (!file) {
      clearAiUpload();
      return;
    }
    const data = await fileToDataUrl(file);
    setAiUserImage(data, file.name);
  });
  aiFileClearBtn?.addEventListener('click', clearAiUpload);
  document.addEventListener('paste', async (e) => {
    if (!aiModal || aiModal.style.display !== 'flex') return;
    const items = e.clipboardData && e.clipboardData.items;
    if (!items || !items.length) return;
    for (const item of items) {
      if (!item.type || !item.type.startsWith('image/')) continue;
      const file = item.getAsFile();
      if (!file) continue;
      e.preventDefault();
      const data = await fileToDataUrl(file);
      setAiUserImage(data, 'Pasted image');
      return;
    }
  });
  $('sim-ai-close')?.addEventListener('click', hideAiModal);
  $('sim-ai-done')?.addEventListener('click', hideAiModal);
  $('sim-ai-download')?.addEventListener('click', downloadAiLog);
  $('sim-ai-undo')?.addEventListener('click', undoAiChanges);
  $('sim-ai-rerun')?.addEventListener('click', reapplyAiChanges);
  $('sim-ai-history')?.addEventListener('click', loadAiHistory);
  $('sim-ai-history-refresh')?.addEventListener('click', loadAiHistory);
  playBtn?.addEventListener('click', () => {
    if (dataLen < 2) return;
    if (state.index >= dataLen - 1) {
      state.index = 0;
      state.lastHudIndex = -1;
      clearTradeLog();
      updatePlayhead(0);
      updateHud(0);
    }
    setPlaying(!state.playing);
  });
  speedSel?.addEventListener('change', () => { state.speed = parseInt(speedSel.value, 10) || 10; });
  scrub?.addEventListener('input', () => {
    setPlaying(false);
    state.index = parseInt(scrub.value, 10) || 0;
    state.lastHudIndex = -1;
  });
  $('sim-show-channel')?.addEventListener('change', (e) => {
    if (channelGroup) channelGroup.visible = e.target.checked;
    lwcVwap5mSeries?.applyOptions({ visible: e.target.checked });
    lwcVwap1hSeries?.applyOptions({ visible: e.target.checked });
    lwcBandSeries.forEach((s) => s.applyOptions({ visible: e.target.checked }));
  });
  $('sim-show-trades')?.addEventListener('change', (e) => {
    if (tradeGroup) tradeGroup.visible = e.target.checked;
    lwcCandleSeries?.setMarkers(e.target.checked ? lwcMarkers : []);
    if (!e.target.checked && tooltip) tooltip.classList.add('hidden');
    const tBtn = $('sim-toggle-trades-btn');
    if (tBtn) {
      tBtn.classList.toggle('opacity-45', !e.target.checked);
    }
  });
  $('sim-toggle-trades-btn')?.addEventListener('click', () => {
    const chk = $('sim-show-trades');
    if (!chk) return;
    chk.checked = !chk.checked;
    chk.dispatchEvent(new Event('change'));
  });
  document.querySelectorAll('.sim-candle-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      const nextMode = btn.dataset.candle;
      if (!nextMode || nextMode === state.candleMode || !state.lastData) return;
      state.candleMode = nextMode;
      buildScene(state.lastData);
      const viewCount = Math.min(dataLen, Math.max(30, Number(state.windowSize) || 110));
      const rightGap = Math.max(12, Math.round(viewCount * 0.14));
      if (lwcChart && dataLen >= 2) {
        lwcChart.timeScale().setVisibleLogicalRange({
          from: Math.max(0, dataLen - viewCount),
          to: dataLen - 1 + rightGap,
        });
      }
      updatePlayhead(dataLen - 1);
      updateHud(dataLen - 1);
    });
  });
  $('sim-follow')?.addEventListener('change', (e) => {
    state.follow = e.target.checked;
    if (state.follow && state.windowSize !== 'all') applyWindow(Math.floor(state.index));
  });
  $('sim-pause-trade')?.addEventListener('change', (e) => { state.pauseOnTrade = e.target.checked; });
  $('sim-projection')?.addEventListener('change', (e) => {
    state.projEnabled = e.target.checked;
    recomputeProjCandles();
    if (!state.projEnabled) clearProjection();
    updateProjection(Math.floor(state.index));
    if (state.windowSize === 'all') fitAll(); else applyWindow(Math.floor(state.index));
  });
  $('sim-projection-horizon')?.addEventListener('change', (e) => {
    state.projHorizonMin = parseInt(e.target.value, 10) || 30;
    recomputeProjCandles();
    updateProjection(Math.floor(state.index));
    if (state.windowSize === 'all') fitAll(); else applyWindow(Math.floor(state.index));
  });
  $('sim-window')?.addEventListener('change', (e) => {
    state.windowSize = e.target.value === 'all' ? 'all' : parseInt(e.target.value, 10);
    if (state.windowSize === 'all') fitAll(); else applyWindow(Math.floor(state.index));
  });
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    if (aiModal && aiModal.style.display === 'flex') {
      hideAiModal();
      return;
    }
    if (overlay && !overlay.classList.contains('hidden')) closeSimulation();
  });
}

bindControls();

if (simPage) openSimulation();
