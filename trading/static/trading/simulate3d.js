import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';

const payloadEl = document.getElementById('bot-trades-data');
const payload = payloadEl ? JSON.parse(payloadEl.textContent) : {};
const simConfig = payload.sim_config || null;
const paramRows = payload.param_rows || [];
const paramFields = payload.param_fields || [];
const simPage = document.body.dataset.simPage === '1';
const returnUrl = document.body.dataset.returnUrl || payload.chart_url || '';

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

let renderer = null;
let scene = null;
let camera = null;
let controls = null;
let clock = null;
let animationId = null;
let resizeObserver = null;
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
};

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
  const res = await fetch(`/api/bot/${botId}/simulate/`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getToken() },
    body: JSON.stringify({ params: collectParams(), remove_params: aiRemovals }),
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
  const chart = data.chart || {};
  const times = chart.timestamps || [];
  const open = chart.open || [];
  const high = chart.high || [];
  const low = chart.low || [];
  const close = chart.close || [];
  const degree = Array.isArray(chart.degree_series) ? chart.degree_series : null;
  const slope = Array.isArray(chart.slope_series) ? chart.slope_series : null;
  const bands = bandArrays(chart);
  const n = Math.min(times.length, open.length, high.length, low.length, close.length);
  if (n < 2) throw new Error('Not enough candles returned for the simulation.');

  const timeToIndex = new Map();
  for (let i = 0; i < n; i++) {
    timeToIndex.set(times[i], i);
    timeToIndex.set(new Date(times[i]).getTime(), i);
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
  const xStep = xSpan / Math.max(1, n - 1);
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

  const bodyW = Math.max(0.025, Math.min(0.22, xStep * 0.72));
  const candleGeo = new THREE.BoxGeometry(bodyW, 1, bodyW);
  const candleMat = new THREE.MeshStandardMaterial({ metalness: 0.15, roughness: 0.72 });
  const candles = new THREE.InstancedMesh(candleGeo, candleMat, n);
  const dummy = new THREE.Object3D();
  const upColor = new THREE.Color(0x10b981);
  const downColor = new THREE.Color(0xf43f5e);
  for (let i = 0; i < n; i++) {
    const h = Math.max(0.08, (Number(high[i]) - Number(low[i])) * yScale);
    const mid = (Number(high[i]) + Number(low[i])) / 2;
    dummy.position.set(xAt(i), yAt(mid), 0);
    dummy.scale.set(1, h, 1);
    dummy.rotation.set(0, 0, 0);
    dummy.updateMatrix();
    candles.setMatrixAt(i, dummy.matrix);
    candles.setColorAt(i, Number(close[i]) >= Number(open[i]) ? upColor : downColor);
  }
  candles.instanceMatrix.needsUpdate = true;
  if (candles.instanceColor) candles.instanceColor.needsUpdate = true;
  scene.add(candles);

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
  scene.add(pathLine);

  const glowGeo = new THREE.BufferGeometry().setFromPoints(pathPoints);
  const glow = new THREE.Points(glowGeo, new THREE.PointsMaterial({
    color: 0x38bdf8, size: 1.15, sizeAttenuation: true, transparent: true, opacity: 0.25,
  }));
  scene.add(glow);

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

  addLine(bands.middle, 2, 0xfacc15, 0.9);
  addLine(bands.upper1, 2, 0xf59e0b, 0.55);
  addLine(bands.lower1, 2, 0xec4899, 0.55);
  addLine(bands.upper2, 2, 0x10b981, 0.4);
  addLine(bands.lower2, 2, 0xf43f5e, 0.4);
  if (bands.exitVwap) addLine(bands.exitVwap, 2, 0xa855f7, 0.7);
  channelGroup.visible = !!$('sim-show-channel')?.checked;

  tradeGroup = new THREE.Group();
  scene.add(tradeGroup);
  tradeMeshes = [];
  markerByIndex = new Map();
  eventByIndex = new Map();

  const trades = data.recent_trades || [];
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
      const size = 1.0;
      above = isShort;
      mesh = new THREE.Mesh(
        new THREE.ConeGeometry(size, size * 2.2, 10),
        new THREE.MeshStandardMaterial({ color: isShort ? 0xf43f5e : 0x10b981, emissive: isShort ? 0x4c0519 : 0x052e16, emissiveIntensity: 0.55, metalness: 0.2, roughness: 0.4 })
      );
      mesh.position.set(xAt(idx), yAt(price) + (above ? 1.1 : -1.1), 3);
      if (isShort) mesh.rotation.z = Math.PI;
    } else {
      const isLong = !isShort;
      above = isLong; // BUYCLOSE above, SELLCLOSE below
      mesh = new THREE.Mesh(
        new THREE.SphereGeometry(0.62, 16, 12),
        new THREE.MeshStandardMaterial({
          color: isLong ? 0x3b82f6 : 0xf43f5e,
          emissive: isLong ? 0x1e3a8a : 0x4c0519,
          emissiveIntensity: 0.6, metalness: 0.25, roughness: 0.4,
        })
      );
      mesh.position.set(xAt(idx), yAt(price) + (above ? 0.75 : -0.75), 3);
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
  const armSigma = Number(simConfig?.params?.profit_arm_sigma ?? 1.0);
  const givebackSigma = Number(simConfig?.params?.profit_giveback_sigma ?? 0.5);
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
    let spanAtEnd = null;
    for (let k = entryIdx; k <= end; k++) {
      const px = Number(state.close[k]);
      if (Number.isFinite(px)) {
        const nextPeak = isShort ? Math.min(peak, px) : Math.max(peak, px);
        peak = nextPeak;
        const gainSigma = entryDev > 0 ? (isShort ? (entryPrice - peak) : (peak - entryPrice)) / entryDev : 0;
        if (armSigma > 0 && givebackSigma > 0 && gainSigma >= armSigma) {
          const candidate = isShort ? peak + givebackSigma * entryDev : peak - givebackSigma * entryDev;
          guard = guard == null ? candidate : (isShort ? Math.min(guard, candidate) : Math.max(guard, candidate));
        }
      }
      const peakPnl = isShort ? (entryPrice - peak) * qty : (peak - entryPrice) * qty;
      const span = {
        id: marker.id,
        isShort,
        entryPrice,
        entryTime: marker.entry_time,
        entryIdx,
        exitIdx,
        qty,
        peakPnl: Math.max(0, peakPnl),
        guard,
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
  } catch (err) {
    state.tradeAt = [];
    state.pnlActual = null;
    state.pnlPeak = null;
  }

  pivotGroup = new THREE.Group();
  scene.add(pivotGroup);
  pivotMeshes = [];
  for (const p of (chart.pivots || [])) {
    const idx = idxOf(p.timestamp);
    if (idx == null) continue;
    const price = Number(p.price);
    if (!Number.isFinite(price)) continue;
    const isHigh = String(p.kind).toLowerCase() === 'high';
    const above = isHigh;
    const size = 0.9;
    const mesh = new THREE.Mesh(
      new THREE.ConeGeometry(size * 0.62, size * 1.7, 4),
      new THREE.MeshStandardMaterial({
        color: 0xffffff,
        emissive: 0x9ca3af,
        emissiveIntensity: 0.55,
        metalness: 0.1,
        roughness: 0.45,
      })
    );
    mesh.rotation.y = Math.PI / 4;
    if (isHigh) mesh.rotation.z = Math.PI;
    mesh.position.set(xAt(idx), yAt(price) + (above ? 1.2 : -1.2), 3.5);
    mesh.userData = { price, above, kind: p.kind };
    pivotGroup.add(mesh);
    pivotMeshes.push(mesh);
  }

  playheadGroup = new THREE.Group();
  playheadLine = new THREE.Line(
    new THREE.BufferGeometry().setFromPoints([
      new THREE.Vector3(0, yAt(minP) - 4, 4),
      new THREE.Vector3(0, yAt(maxP) + 4, 4),
    ]),
    new THREE.LineBasicMaterial({ color: 0x67e8f9, transparent: true, opacity: 0.85 })
  );
  playheadDot = new THREE.Mesh(
    new THREE.SphereGeometry(1.0, 16, 12),
    new THREE.MeshStandardMaterial({ color: 0x67e8f9, emissive: 0x0e7490, emissiveIntensity: 0.9 })
  );
  playheadGroup.add(playheadLine, playheadDot);
  scene.add(playheadGroup);

  raycaster = new THREE.Raycaster();
  pointer = new THREE.Vector2();

  resizeObserver = new ResizeObserver(() => {
    if (!renderer || !camera) return;
    renderer.setSize(Math.max(1, container.clientWidth), Math.max(1, container.clientHeight));
    if (state.windowSize === 'all') fitAll(); else applyWindow(Math.floor(state.index));
    scheduleAxes();
    try { drawPnlChart(Math.floor(state.index)); } catch (_) {}
  });
  resizeObserver.observe(container);

  clock = new THREE.Clock();
  state.follow = !!$('sim-follow')?.checked;
  state.pauseOnTrade = !!$('sim-pause-trade')?.checked;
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
  setText('sim-title', `${chart.symbol || simConfig.symbol} · ${chart.interval || simConfig.interval}`);
  setText('sim-subtitle', `${String(chart.strategy || simConfig.strategy).toUpperCase()} · Heikin-Ashi · ${n} candles · windowed replay · press Play to pause`);
  setText('sim-summary', `Trades ${summary.total_trades ?? 0} · Win ${summary.win_rate ?? 0}% · Net ${summary.net_pnl >= 0 ? '+' : ''}$${Number(summary.net_pnl ?? 0).toFixed(2)}`);
  if (scrub) scrub.max = String(Math.max(0, n - 1));
}

function zoomBy(factor) {
  if (!camera) return;
  camera.zoom = Math.max(1, Math.min(40, camera.zoom * factor));
  camera.updateProjectionMatrix();
  updateMarkerScales();
  if (controls) controls.update();
  scheduleAxes();
}

function updateMarkerScales() {
  const z = camera ? Math.max(0.001, camera.zoom) : 1;
  const base = (state.markerScale || 1) / z;
  for (const mesh of tradeMeshes) {
    const ud = mesh.userData || {};
    if (ud.price != null && state.yAt) {
      const gap = (ud.isEntry ? 1.1 : 0.75) * base;
      mesh.position.y = state.yAt(ud.price) + (ud.above ? gap : -gap);
    }
    mesh.scale.setScalar((mesh === state.lastHighlight ? 1.35 : 1) * base);
  }
  for (const mesh of pivotMeshes) {
    const ud = mesh.userData || {};
    if (ud.price != null && state.yAt) {
      const gap = 1.2 * base;
      mesh.position.y = state.yAt(ud.price) + (ud.above ? gap : -gap);
    }
    mesh.scale.setScalar(base);
  }
}

function clearTradeLog() {
  state.loggedEvents = new Set();
  state.tradeCount = 0;
  setText('sim-trade-count', '0');
  const host = $('sim-trade-log');
  if (host) host.innerHTML = '<div class="text-gray-300">Trades will appear here as the playhead reaches entries and exits.</div>';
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
  const cssW = Math.max(120, canvas.parentElement ? canvas.parentElement.clientWidth : 320);
  const cssH = 80;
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
    if (idx >= dataLen) idx = dataLen - 1;
    if (idx === lastIdx) continue;
    lastIdx = idx;
    const px = ((x - viewL) / (viewR - viewL)) * w;
    const tx = Math.max(40, Math.min(w - 90, px));
    parts.push(`<div class="absolute -translate-x-1/2 text-[9px] text-gray-500 font-mono bg-[#05080c]/70 px-1 rounded" style="left:${tx}px;bottom:18px">${fmtAxisTime(state.times[idx])}</div>`);
  }
  for (let k = 0; k <= 5; k++) {
    const y = viewB + (viewT - viewB) * (k / 5);
    const price = state.midPrice + y / state.yScale;
    const py = ((viewT - y) / (viewT - viewB)) * h;
    const ty = Math.max(10, Math.min(h - 10, py));
    parts.push(`<div class="absolute -translate-y-1/2 text-[9px] text-gray-500 font-mono bg-[#05080c]/70 px-1 rounded" style="top:${ty}px;right:2px">${fmtAxisPrice(price)}</div>`);
  }
  host.innerHTML = parts.join('');
}

function applyWindow(index) {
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
    if (state.bandLower && Number.isFinite(state.bandLower[i])) lo = Math.min(lo, state.bandLower[i]);
    if (state.bandUpper && Number.isFinite(state.bandUpper[i])) hi = Math.max(hi, state.bandUpper[i]);
  }
  if (!Number.isFinite(lo) || !Number.isFinite(hi) || hi <= lo) { fitAll(); return; }
  const yPad = (hi - lo) * 0.08;
  let yLo = state.yAt(lo - yPad);
  let yHi = state.yAt(hi + yPad);
  let xL = state.xAt(left) - state.xStep * 0.5;
  let xR = state.xAt(right) + state.xStep * 0.5;
  const aspect = Math.max(0.35, container.clientWidth / Math.max(1, container.clientHeight));
  const minYRange = (xR - xL) / aspect;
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
  if (!camera || !controls) return;
  const w = Math.max(1, container.clientWidth);
  const h = Math.max(1, container.clientHeight);
  const aspect = Math.max(0.35, w / h);
  const bw = Math.max(1, state.xMax - state.xMin);
  const bh = Math.max(1, state.yMax - state.yMin);
  let viewW = bw * 1.06;
  let viewH = viewW / aspect;
  if (viewH < bh * 1.16) {
    viewH = bh * 1.16;
    viewW = viewH * aspect;
  }
  const cx = (state.xMin + state.xMax) / 2;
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
    playheadDot.scale.setScalar((state.markerScale || 1) / z);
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
    setText('sim-open-guard', ot.guard != null ? fmtPrice(ot.guard) : '--');
    if (actionEl) actionEl.className = `text-right font-bold ${ot.isShort ? 'text-rose-300' : 'text-emerald-300'}`;
    if (pnlEl) pnlEl.className = `text-right ${pnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}`;
    if (peakEl) peakEl.className = `text-right ${peak - pnl > 0.01 ? 'text-amber-300' : 'text-gray-200'}`;
    if (guardEl) guardEl.className = `text-right ${ot.guard != null ? 'text-amber-300' : 'text-gray-200'}`;
  } else {
    setText('sim-open-action', '--');
    setText('sim-open-price', '--');
    setText('sim-open-time', '--');
    setText('sim-open-pnl', '--');
    setText('sim-open-peak', '--');
    setText('sim-open-guard', '--');
    if (actionEl) actionEl.className = 'text-right text-white';
    if (pnlEl) pnlEl.className = 'text-right text-gray-200';
    if (peakEl) peakEl.className = 'text-right text-gray-200';
    if (guardEl) guardEl.className = 'text-right text-gray-200';
  }
  try { drawPnlChart(i); } catch (_) {}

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
    setPlaying(true);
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
  $('sim-close')?.addEventListener('click', closeSimulation);
  $('sim-reset-view')?.addEventListener('click', resetView);
  $('sim-zoom-in')?.addEventListener('click', () => zoomBy(1.3));
  $('sim-zoom-out')?.addEventListener('click', () => zoomBy(1 / 1.3));
  $('sim-log-clear')?.addEventListener('click', clearTradeLog);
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
  $('sim-show-channel')?.addEventListener('change', (e) => { if (channelGroup) channelGroup.visible = e.target.checked; });
  $('sim-show-trades')?.addEventListener('change', (e) => { if (tradeGroup) tradeGroup.visible = e.target.checked; });
  $('sim-follow')?.addEventListener('change', (e) => {
    state.follow = e.target.checked;
    if (state.follow && state.windowSize !== 'all') applyWindow(Math.floor(state.index));
  });
  $('sim-pause-trade')?.addEventListener('change', (e) => { state.pauseOnTrade = e.target.checked; });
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
