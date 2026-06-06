#!/usr/bin/env python3
"""
WiFi Sense — AR Edition
Decoupled sensing + HTTP threads. Browser polls at 300ms for smooth AR overlay.
"""

import subprocess, time, json, sys, statistics, threading, webbrowser
from datetime import datetime
from collections import deque
from http.server import HTTPServer, BaseHTTPRequestHandler

SENSE_INTERVAL = 2.0
WINDOW         = 60
MOTION_THRESH  = 2.0
PRESENCE_DROP  = 4
CALIB_N        = 20
PORT           = 8765
MAX_PTS        = 120

cache = {
    "rssi": [], "noise": [], "labels": [], "motion_indices": [],
    "status": "CALIBRATING", "baseline": None,
    "std": 0.0, "snr": 0, "events": 0,
    "start": datetime.now().isoformat()
}
cache_lock = threading.Lock()

# ── Signal reading ────────────────────────────────────────────────────────────

def _try_corewlan():
    """Return (rssi, noise) via CoreWLAN objc bridge, or (None, None)."""
    try:
        import objc
        ns = {}
        objc.loadBundle(
            "CoreWLAN",
            bundle_path="/System/Library/Frameworks/CoreWLAN.framework",
            module_globals=ns
        )
        CWInterface = ns.get("CWInterface")
        if CWInterface is None:
            return None, None
        iface = CWInterface.interface()
        rssi  = iface.rssiValue()
        noise = iface.noiseMeasurement()
        if rssi is not None and noise is not None:
            return int(rssi), int(noise)
    except Exception:
        pass
    return None, None


def _try_system_profiler():
    """Return (rssi, noise) via system_profiler, or (None, None)."""
    try:
        r = subprocess.run(
            ["system_profiler", "SPAirPortDataType"],
            capture_output=True, text=True, timeout=15
        )
        for line in r.stdout.split("\n"):
            if "Signal / Noise" in line:
                parts = line.strip().replace(" dBm", "").split(":")[1].strip().split("/")
                return int(parts[0].strip()), int(parts[1].strip())
    except Exception:
        pass
    return None, None


def read_signal():
    """Try CoreWLAN first; fall back to system_profiler."""
    rssi, noise = _try_corewlan()
    if rssi is not None:
        return rssi, noise
    return _try_system_profiler()


# ── Classification ────────────────────────────────────────────────────────────

def classify(window, baseline):
    if len(window) < 8:
        return "CALIBRATING"
    recent = list(window)[-10:]
    std    = statistics.stdev(recent)
    mean   = statistics.mean(recent)
    if std > MOTION_THRESH:
        return "MOTION"
    if baseline and (baseline - mean) > PRESENCE_DROP:
        return "PRESENCE"
    return "CLEAR"


# ── Sensing thread ────────────────────────────────────────────────────────────

def sense_loop():
    window   = deque(maxlen=WINDOW)
    calib    = []
    baseline = None
    last_st  = ""

    while True:
        t0 = time.time()
        rssi, noise = read_signal()

        if rssi is None:
            time.sleep(SENSE_INTERVAL)
            continue

        window.append(rssi)

        if len(calib) < CALIB_N:
            calib.append(rssi)
            if len(calib) == CALIB_N:
                baseline = statistics.mean(calib)

        status = classify(window, baseline)
        std    = round(statistics.stdev(window), 2) if len(window) > 1 else 0.0
        snr    = rssi - noise
        ts     = datetime.now().strftime("%H:%M:%S")

        with cache_lock:
            cache["rssi"].append(rssi)
            cache["noise"].append(noise)
            cache["labels"].append(ts)

            for key in ("rssi", "noise", "labels"):
                if len(cache[key]) > MAX_PTS:
                    cache[key].pop(0)

            # Adjust motion_indices to stay in bounds after trimming
            idx = len(cache["rssi"]) - 1
            if status == "MOTION" and (not cache["motion_indices"] or cache["motion_indices"][-1] != idx):
                cache["motion_indices"].append(idx)
            # Drop stale indices that fell off the front
            cache["motion_indices"] = [i for i in cache["motion_indices"] if i >= 0]

            cache["status"]   = status
            cache["baseline"] = round(baseline, 1) if baseline else None
            cache["std"]      = std
            cache["snr"]      = snr

            if status != last_st and status in ("MOTION", "PRESENCE"):
                cache["events"] += 1

        last_st = status

        elapsed = time.time() - t0
        sleep   = max(0.0, SENSE_INTERVAL - elapsed)
        time.sleep(sleep)


# ── HTTP handler ──────────────────────────────────────────────────────────────

HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>WiFi Sense AR</title>
<link href="https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@300;400;700&display=swap" rel="stylesheet">
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.0/chart.umd.min.js"></script>
<style>
* { margin:0; padding:0; box-sizing:border-box; }

:root {
  --cyan:   #00e5ff;
  --red:    #ff3b3b;
  --yellow: #f5c400;
  --green:  #00e676;
  --dim:    rgba(255,255,255,0.15);
  --glass:  rgba(6,6,10,0.72);
}

body {
  background:#000;
  font-family:'JetBrains Mono',monospace;
  overflow:hidden;
  width:100vw; height:100vh;
}

#cam {
  position:fixed; inset:0;
  width:100%; height:100%;
  object-fit:cover; opacity:0.88;
}

#scan {
  position:fixed; inset:0;
  background:repeating-linear-gradient(
    to bottom,
    transparent 0px, transparent 3px,
    rgba(0,0,0,0.08) 3px, rgba(0,0,0,0.08) 4px
  );
  pointer-events:none; z-index:2;
  transition: opacity .2s;
}

#vig {
  position:fixed; inset:0;
  background:radial-gradient(ellipse at center, transparent 50%, rgba(0,0,0,0.7) 100%);
  pointer-events:none; z-index:3;
}

/* Motion flash overlay */
#motion-flash {
  position:fixed; inset:0;
  background:rgba(255,59,59,0);
  pointer-events:none; z-index:4;
  transition: background 0.15s;
}

.hud { position:fixed; z-index:10; color:var(--cyan); }

/* Corner brackets */
.corner {
  position:fixed; width:40px; height:40px;
  z-index:10; opacity:0.6;
  transition: opacity .2s, filter .2s;
}
.corner svg { width:100%; height:100%; }
.tl { top:20px;    left:20px;  }
.tr { top:20px;    right:20px; transform:scaleX(-1); }
.bl { bottom:20px; left:20px;  transform:scaleY(-1); }
.br { bottom:20px; right:20px; transform:scale(-1,-1); }

.corner-motion {
  opacity:1 !important;
  filter: drop-shadow(0 0 6px #ff3b3b);
}

/* Top bar */
#topbar {
  top:20px; left:50%; transform:translateX(-50%);
  background:var(--glass);
  border:1px solid rgba(0,229,255,0.2);
  padding:6px 24px;
  display:flex; gap:32px; align-items:center;
  backdrop-filter:blur(8px);
}
.tb-item { display:flex; flex-direction:column; align-items:center; gap:2px; }
.tb-label { font-size:8px; letter-spacing:.2em; color:rgba(0,229,255,0.5); }
.tb-val   { font-size:14px; font-weight:700; }

/* Status ring */
#status-wrap {
  top:50%; left:50%;
  transform:translate(-50%,-50%);
  text-align:center; pointer-events:none;
}
#status-ring {
  width:180px; height:180px; border-radius:50%;
  border:1px solid rgba(0,229,255,0.15);
  display:flex; flex-direction:column;
  align-items:center; justify-content:center;
  margin:0 auto; position:relative;
  transition:border-color .4s, box-shadow .4s;
}
#status-ring::before {
  content:''; position:absolute; inset:8px;
  border-radius:50%;
  border:1px solid rgba(0,229,255,0.08);
}
.ring-label { font-size:9px; letter-spacing:.22em; color:rgba(255,255,255,0.35); margin-bottom:8px; }
#status-text { font-size:16px; font-weight:700; letter-spacing:.1em; transition:color .3s; }
#status-snr  { font-size:11px; margin-top:6px; color:rgba(255,255,255,0.35); letter-spacing:.1em; }

/* Panels */
#left-panel, #right-panel {
  top:50%; transform:translateY(-50%);
  background:var(--glass);
  border:1px solid rgba(0,229,255,0.12);
  padding:18px 16px; min-width:140px;
  backdrop-filter:blur(8px);
  display:flex; flex-direction:column; gap:16px;
}
#left-panel  { left:24px; }
#right-panel { right:24px; }

.panel-row { display:flex; flex-direction:column; gap:3px; }
.pr-label { font-size:8px; letter-spacing:.2em; color:rgba(0,229,255,0.4); }
.pr-val   { font-size:18px; font-weight:700; color:#fff; }
.pr-unit  { font-size:9px; color:rgba(255,255,255,0.3); margin-left:2px; font-weight:300; }
.pr-bar   { height:2px; background:rgba(255,255,255,0.08); margin-top:4px; }
.pr-fill  { height:100%; background:var(--cyan); transition:width .6s; }

/* Bottom chart + waterfall */
#bottom-chart {
  bottom:24px; left:50%; transform:translateX(-50%);
  width:min(700px,90vw);
  background:var(--glass);
  border:1px solid rgba(0,229,255,0.12);
  padding:14px 18px;
  backdrop-filter:blur(8px);
}
.bc-label { font-size:8px; letter-spacing:.2em; color:rgba(0,229,255,0.4); margin-bottom:6px; }
#chart    { height:70px; }

#waterfall-wrap { margin-top:8px; }
.wf-label { font-size:8px; letter-spacing:.2em; color:rgba(0,229,255,0.25); margin-bottom:4px; }
#waterfall { width:100%; height:28px; display:block; image-rendering:pixelated; }

/* State colours */
.MOTION      { color:var(--red) !important; }
.PRESENCE    { color:var(--yellow) !important; }
.CLEAR       { color:var(--green) !important; }
.CALIBRATING { color:rgba(255,255,255,0.3) !important; }

.ring-MOTION   { border-color:rgba(255,59,59,0.5) !important; box-shadow:0 0 40px rgba(255,59,59,0.15); }
.ring-PRESENCE { border-color:rgba(245,196,0,0.5) !important; box-shadow:0 0 40px rgba(245,196,0,0.1); }
.ring-CLEAR    { border-color:rgba(0,230,118,0.3) !important; box-shadow:0 0 40px rgba(0,230,118,0.05); }

@keyframes pulse { 0%,100%{opacity:1} 50%{opacity:.3} }
.pulsing { animation:pulse .7s infinite; }

@keyframes cornerFlash { 0%,100%{opacity:1} 50%{opacity:.2} }
.corner-flash { animation:cornerFlash .5s infinite; }

#cam-off {
  position:fixed; inset:0;
  display:flex; align-items:center; justify-content:center;
  color:rgba(255,255,255,0.2); font-size:12px;
  letter-spacing:.2em; background:#060608; z-index:1;
}
</style>
</head>
<body>

<div id="cam-off">CAMERA OFFLINE</div>
<video id="cam" autoplay muted playsinline></video>
<div id="scan"></div>
<div id="vig"></div>
<div id="motion-flash"></div>

<!-- Corner brackets -->
<div class="corner tl"><svg viewBox="0 0 40 40" fill="none" stroke="#00e5ff" stroke-width="1.5" opacity=".7"><path d="M2 20 L2 2 L20 2"/></svg></div>
<div class="corner tr"><svg viewBox="0 0 40 40" fill="none" stroke="#00e5ff" stroke-width="1.5" opacity=".7"><path d="M2 20 L2 2 L20 2"/></svg></div>
<div class="corner bl"><svg viewBox="0 0 40 40" fill="none" stroke="#00e5ff" stroke-width="1.5" opacity=".7"><path d="M2 20 L2 2 L20 2"/></svg></div>
<div class="corner br"><svg viewBox="0 0 40 40" fill="none" stroke="#00e5ff" stroke-width="1.5" opacity=".7"><path d="M2 20 L2 2 L20 2"/></svg></div>

<!-- Top bar -->
<div class="hud" id="topbar">
  <div class="tb-item"><div class="tb-label">RSSI</div><div class="tb-val" id="tb-rssi">--</div></div>
  <div class="tb-item"><div class="tb-label">NOISE</div><div class="tb-val" id="tb-noise">--</div></div>
  <div class="tb-item"><div class="tb-label">SNR</div><div class="tb-val" id="tb-snr">--</div></div>
  <div class="tb-item"><div class="tb-label">UPTIME</div><div class="tb-val" id="tb-time">00:00</div></div>
</div>

<!-- Center status ring -->
<div class="hud" id="status-wrap">
  <div id="status-ring">
    <div class="ring-label">DETECTION</div>
    <div id="status-text" class="CALIBRATING">CALIBRATING</div>
    <div id="status-snr">SNR -- dB</div>
  </div>
</div>

<!-- Left panel -->
<div class="hud" id="left-panel">
  <div class="panel-row">
    <div class="pr-label">STD DEV</div>
    <div class="pr-val" id="lp-std">--</div>
    <div class="pr-bar"><div class="pr-fill" id="lp-std-bar" style="width:0%"></div></div>
  </div>
  <div class="panel-row">
    <div class="pr-label">BASELINE</div>
    <div class="pr-val" id="lp-base">--<span class="pr-unit">dBm</span></div>
  </div>
  <div class="panel-row">
    <div class="pr-label">EVENTS</div>
    <div class="pr-val" id="lp-events">0</div>
  </div>
</div>

<!-- Right panel -->
<div class="hud" id="right-panel">
  <div class="panel-row">
    <div class="pr-label">SIGNAL</div>
    <div class="pr-val" id="rp-rssi">--<span class="pr-unit">dBm</span></div>
    <div class="pr-bar"><div class="pr-fill" id="rp-rssi-bar" style="width:0%"></div></div>
  </div>
  <div class="panel-row">
    <div class="pr-label">NOISE FLOOR</div>
    <div class="pr-val" id="rp-noise">--<span class="pr-unit">dBm</span></div>
  </div>
  <div class="panel-row">
    <div class="pr-label">SENSITIVITY</div>
    <div class="pr-val" style="font-size:14px;">2.0<span class="pr-unit">sigma</span></div>
  </div>
</div>

<!-- Bottom waveform + waterfall -->
<div class="hud" id="bottom-chart">
  <div class="bc-label">RSSI WAVEFORM / NOISE FLOOR</div>
  <canvas id="chart"></canvas>
  <div id="waterfall-wrap">
    <div class="wf-label">SIGNAL INTENSITY WATERFALL</div>
    <canvas id="waterfall"></canvas>
  </div>
</div>

<script>
// ── Camera ─────────────────────────────────────────────────────────────
const video  = document.getElementById('cam');
const camOff = document.getElementById('cam-off');
navigator.mediaDevices.getUserMedia({ video:true, audio:false })
  .then(s => { video.srcObject = s; camOff.style.display = 'none'; })
  .catch(() => { camOff.textContent = 'CAMERA UNAVAILABLE — HUD ACTIVE'; });

// ── Waveform chart ──────────────────────────────────────────────────────
const ctx = document.getElementById('chart').getContext('2d');
const chart = new Chart(ctx, {
  type: 'line',
  data: {
    labels: [],
    datasets: [
      {
        label: 'RSSI',
        data: [],
        borderColor: '#00e5ff',
        backgroundColor: 'rgba(0,229,255,0.06)',
        borderWidth: 1.5,
        pointRadius: 0,
        tension: 0.4,
        fill: true,
        order: 2
      },
      {
        label: 'Noise',
        data: [],
        borderColor: 'rgba(255,59,59,0.45)',
        borderWidth: 1,
        pointRadius: 0,
        tension: 0.4,
        borderDash: [3,3],
        fill: false,
        order: 3
      }
    ]
  },
  options: {
    animation: false,
    responsive: true,
    maintainAspectRatio: false,
    plugins: {
      legend: { display: false },
      tooltip: { enabled: false },
      annotation: {}
    },
    scales: {
      x: { display: false },
      y: {
        ticks: {
          color: 'rgba(0,229,255,0.3)',
          font: { family:'JetBrains Mono', size:8 },
          callback: v => v+'dBm',
          maxTicksLimit: 4
        },
        grid: { color: 'rgba(255,255,255,0.04)' }
      }
    }
  }
});

// ── Waterfall canvas ────────────────────────────────────────────────────
const wfCanvas  = document.getElementById('waterfall');
const wfCtx     = wfCanvas.getContext('2d');
const WF_ROWS   = 28;   // pixel height
let   wfBuffer  = [];   // array of rssi values (one per data point)

function rssiToColor(rssi) {
  // Map -90 (weak) to -30 (strong) → dark to cyan
  const t = Math.max(0, Math.min(1, (rssi + 90) / 60));
  const r = Math.round(0   * (1-t) + 0   * t);
  const g = Math.round(20  * (1-t) + 229 * t);
  const b = Math.round(40  * (1-t) + 255 * t);
  return `rgb(${r},${g},${b})`;
}

function drawWaterfall(rssiArr) {
  const n = rssiArr.length;
  if (n === 0) return;

  wfCanvas.width  = wfCanvas.offsetWidth  || 640;
  wfCanvas.height = WF_ROWS;

  const colW = wfCanvas.width / n;

  for (let i = 0; i < n; i++) {
    wfCtx.fillStyle = rssiToColor(rssiArr[i]);
    wfCtx.fillRect(Math.floor(i * colW), 0, Math.ceil(colW), WF_ROWS);
  }
}

// ── Motion marker helpers ───────────────────────────────────────────────
function drawMotionMarkers(motionIndices, dataLen) {
  // Remove existing marker datasets (index >= 2, type scatter)
  chart.data.datasets = chart.data.datasets.filter(ds => ds._isMotionMarker !== true);

  // Chart y-range: approximate from data
  const allY = chart.data.datasets[0].data;
  const minY = allY.length ? Math.min(...allY) - 2 : -90;
  const maxY = allY.length ? Math.max(...allY) + 2 : -30;

  motionIndices.forEach(idx => {
    if (idx < 0 || idx >= dataLen) return;
    // Vertical line as a two-point line dataset
    const ds = {
      label: '',
      data: [
        { x: idx, y: minY },
        { x: idx, y: maxY }
      ],
      borderColor: 'rgba(255,59,59,0.7)',
      borderWidth: 1.5,
      pointRadius: 0,
      tension: 0,
      fill: false,
      parsing: false,
      _isMotionMarker: true,
      order: 1
    };
    chart.data.datasets.push(ds);
  });
}

// ── State ───────────────────────────────────────────────────────────────
let startTime  = null;
let prevStatus = '';
let motionFlashTimer = null;

function fmt(s) {
  const m = Math.floor(s/60), sc = s % 60;
  return String(m).padStart(2,'0') + ':' + String(sc).padStart(2,'0');
}

function applyMotionFX(isMotion) {
  const flash   = document.getElementById('motion-flash');
  const scan    = document.getElementById('scan');
  const corners = document.querySelectorAll('.corner');

  if (isMotion) {
    flash.style.background = 'rgba(255,59,59,0.07)';
    scan.style.opacity = '1.0';
    corners.forEach(c => { c.classList.add('corner-motion', 'corner-flash'); });
  } else {
    flash.style.background = 'rgba(255,59,59,0)';
    scan.style.opacity = '1.0';
    corners.forEach(c => { c.classList.remove('corner-motion', 'corner-flash'); });
  }
}

// ── Main poll ───────────────────────────────────────────────────────────
async function tick() {
  try {
    const d = await fetch('/data').then(r => r.json());
    if (!startTime) startTime = new Date(d.start);

    const rssi  = d.rssi.at(-1) ?? null;
    const noise = d.noise.at(-1) ?? null;
    const snr   = (rssi !== null && noise !== null) ? rssi - noise : null;
    const st    = d.status;

    // Use numeric x-indices for the chart so marker positions work
    const indices = d.rssi.map((_, i) => i);
    chart.data.labels            = indices;
    chart.data.datasets[0].data  = d.rssi.map((v, i) => ({ x: i, y: v }));
    chart.data.datasets[1].data  = d.noise.map((v, i) => ({ x: i, y: v }));
    chart.options.parsing        = false;
    chart.options.scales.x.type  = 'linear';

    drawMotionMarkers(d.motion_indices || [], d.rssi.length);
    chart.update('none');

    drawWaterfall(d.rssi);

    // Top bar
    document.getElementById('tb-rssi').textContent  = rssi  !== null ? rssi+'dBm'  : '--';
    document.getElementById('tb-noise').textContent = noise !== null ? noise+'dBm' : '--';
    document.getElementById('tb-snr').textContent   = snr   !== null ? snr+'dB'   : '--';
    const el = Math.floor((Date.now() - startTime) / 1000);
    document.getElementById('tb-time').textContent  = fmt(el);

    // Status ring
    const stEl   = document.getElementById('status-text');
    const ringEl = document.getElementById('status-ring');
    stEl.textContent = st;
    stEl.className   = st;
    ringEl.className = 'ring-' + st;
    stEl.classList.toggle('pulsing', st === 'MOTION');
    document.getElementById('status-snr').textContent = snr !== null ? 'SNR '+snr+' dB' : 'SNR -- dB';

    // Left panel
    document.getElementById('lp-std').textContent    = d.std;
    document.getElementById('lp-base').innerHTML     = (d.baseline ?? '--')+'<span class="pr-unit">dBm</span>';
    document.getElementById('lp-events').textContent = d.events;
    document.getElementById('lp-std-bar').style.width = Math.min(100, (d.std / 5) * 100) + '%';

    // Right panel
    document.getElementById('rp-rssi').innerHTML  = (rssi ?? '--')+'<span class="pr-unit">dBm</span>';
    document.getElementById('rp-noise').innerHTML = (noise ?? '--')+'<span class="pr-unit">dBm</span>';
    const sigPct = rssi !== null ? Math.max(0, Math.min(100, (rssi + 90) * 100 / 60)) : 0;
    document.getElementById('rp-rssi-bar').style.width = sigPct + '%';

    // Motion FX
    applyMotionFX(st === 'MOTION');
    prevStatus = st;

  } catch(e) {}
}

tick();
setInterval(tick, 300);
</script>
</body>
</html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/data":
            with cache_lock:
                body = json.dumps(cache).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(HTML.encode())


def main():
    print("\n  WiFi Sense AR — starting")
    print("  Probing signal source...")

    rssi, noise = read_signal()
    if rssi is None:
        print("  No WiFi signal found. Connect to a network and retry.")
        sys.exit(1)

    print(f"  Signal: {rssi} dBm  Noise: {noise} dBm")
    print(f"  Dashboard -> http://localhost:{PORT}")
    print("  Allow camera access when prompted in browser.")
    print("  Ctrl+C to stop\n")

    t = threading.Thread(target=sense_loop, daemon=True)
    t.start()

    webbrowser.open(f"http://localhost:{PORT}")

    try:
        HTTPServer(("localhost", PORT), Handler).serve_forever()
    except KeyboardInterrupt:
        with cache_lock:
            ev = cache["events"]
        print(f"\n  Done. Motion/presence events detected: {ev}\n")


if __name__ == "__main__":
    main()
