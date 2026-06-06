#!/usr/bin/env python3
"""
WiFi Sense
Signal-based motion detection for macOS.
Serves a live oscilloscope dashboard in your browser.

Usage: python3 wifisense.py
"""

import subprocess, time, json, sys, statistics, threading, webbrowser
from datetime import datetime
from collections import deque
from http.server import HTTPServer, BaseHTTPRequestHandler

# ── Config ───────────────────────────────────────────
POLL          = 1.5
WINDOW        = 60
MOTION_THRESH = 2.0
PRESENCE_DROP = 4
CALIB_N       = 20
PORT          = 8765
MAX_PTS       = 80
# ─────────────────────────────────────────────────────

data = {
    "rssi": [], "noise": [], "labels": [],
    "status": "CALIBRATING", "baseline": None,
    "std": 0, "snr": 0, "events": 0,
    "start": datetime.now().isoformat()
}
lock = threading.Lock()

# ── Dashboard HTML ────────────────────────────────────
HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>WiFi Sense</title>
<link href="https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@300;400;700&display=swap" rel="stylesheet">
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.0/chart.umd.min.js"></script>
<style>
:root {
  --bg:     #070709;
  --sur:    #0f0f12;
  --bor:    #1a1a20;
  --cyan:   #00e5ff;
  --red:    #ff3b3b;
  --yellow: #f5c400;
  --green:  #00e676;
  --dim:    #3a3a45;
  --text:   #d8d8e0;
  --mute:   #55556a;
}
* { box-sizing: border-box; margin: 0; padding: 0; }
body {
  background: var(--bg);
  color: var(--text);
  font-family: 'JetBrains Mono', monospace;
  min-height: 100vh;
  padding: 28px 32px;
}
header {
  display: flex;
  align-items: center;
  gap: 20px;
  margin-bottom: 28px;
  padding-bottom: 16px;
  border-bottom: 1px solid var(--bor);
}
.h-title { font-size: 12px; font-weight: 700; letter-spacing: .22em; color: var(--cyan); }
.h-sub   { font-size: 10px; letter-spacing: .14em; color: var(--mute); }
.h-time  { margin-left: auto; font-size: 10px; color: var(--mute); letter-spacing: .1em; }

.layout {
  display: grid;
  grid-template-columns: 1fr 260px;
  grid-template-rows: auto auto;
  gap: 12px;
}
.card {
  background: var(--sur);
  border: 1px solid var(--bor);
  padding: 20px;
}
.c-label {
  font-size: 9px;
  letter-spacing: .22em;
  text-transform: uppercase;
  color: var(--mute);
  margin-bottom: 14px;
}
.chart-wrap { height: 260px; position: relative; }

.sidebar { display: flex; flex-direction: column; gap: 12px; }

.status-card {
  background: var(--sur);
  border: 1px solid var(--bor);
  padding: 28px 20px;
  text-align: center;
}
.s-label { font-size: 9px; letter-spacing: .22em; color: var(--mute); margin-bottom: 14px; }
.s-value {
  font-size: 18px;
  font-weight: 700;
  letter-spacing: .12em;
  transition: color .4s;
}
.s-value.MOTION      { color: var(--red); }
.s-value.PRESENCE    { color: var(--yellow); }
.s-value.CLEAR       { color: var(--green); }
.s-value.CALIBRATING { color: var(--dim); }

.metrics {
  background: var(--sur);
  border: 1px solid var(--bor);
  padding: 20px;
  display: flex;
  flex-direction: column;
  gap: 18px;
  flex: 1;
}
.met { display: flex; flex-direction: column; gap: 3px; }
.met-l { font-size: 9px; letter-spacing: .18em; text-transform: uppercase; color: var(--mute); }
.met-v { font-size: 22px; font-weight: 700; }
.met-u { font-size: 10px; color: var(--mute); margin-left: 3px; font-weight: 300; }
.bar-track { height: 2px; background: var(--bor); margin-top: 6px; }
.bar-fill  { height: 100%; background: var(--cyan); transition: width .6s; }

.legend {
  display: flex;
  gap: 18px;
  margin-top: 10px;
}
.leg { display: flex; align-items: center; gap: 6px; font-size: 9px; color: var(--mute); letter-spacing: .1em; }
.leg-line { width: 16px; height: 2px; }
.lc { background: var(--cyan); }
.lr { background: var(--red); opacity: .6; }

.snr-card {
  background: var(--sur);
  border: 1px solid var(--bor);
  padding: 20px;
}
.snr-row {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  margin-bottom: 10px;
}
.snr-val { font-size: 28px; font-weight: 700; color: var(--cyan); }
.snr-unit { font-size: 10px; color: var(--mute); }
.snr-track { height: 3px; background: var(--bor); }
.snr-fill  { height: 100%; background: var(--cyan); transition: width .6s; max-width: 100%; }
</style>
</head>
<body>

<header>
  <div class="h-title">WIFI SENSE</div>
  <div class="h-sub">RSSI + NOISE / LIVE</div>
  <div class="h-time" id="uptime">--</div>
</header>

<div class="layout">

  <!-- Chart -->
  <div class="card" style="grid-row: span 2;">
    <div class="c-label">Signal / Noise — dBm over time</div>
    <div class="chart-wrap">
      <canvas id="chart"></canvas>
    </div>
    <div class="legend" style="margin-top:14px;">
      <div class="leg"><div class="leg-line lc"></div>RSSI</div>
      <div class="leg"><div class="leg-line lr"></div>NOISE FLOOR</div>
    </div>
  </div>

  <!-- Status -->
  <div class="sidebar">
    <div class="status-card">
      <div class="s-label">Detection State</div>
      <div class="s-value CALIBRATING" id="status">CALIBRATING</div>
    </div>

    <!-- SNR -->
    <div class="snr-card">
      <div class="c-label">SNR</div>
      <div class="snr-row">
        <div class="snr-val" id="snr-val">--</div>
        <div class="snr-unit">dB</div>
      </div>
      <div class="snr-track"><div class="snr-fill" id="snr-bar" style="width:0%"></div></div>
    </div>

    <!-- Metrics -->
    <div class="metrics">
      <div class="met">
        <div class="met-l">RSSI</div>
        <div class="met-v" id="rssi-val">--<span class="met-u">dBm</span></div>
      </div>
      <div class="met">
        <div class="met-l">Noise Floor</div>
        <div class="met-v" id="noise-val">--<span class="met-u">dBm</span></div>
      </div>
      <div class="met">
        <div class="met-l">Std Dev</div>
        <div class="met-v" id="std-val">--</div>
        <div class="bar-track"><div class="bar-fill" id="std-bar" style="width:0%"></div></div>
      </div>
      <div class="met">
        <div class="met-l">Events</div>
        <div class="met-v" id="events-val">0</div>
      </div>
      <div class="met">
        <div class="met-l">Baseline</div>
        <div class="met-v" id="base-val">--<span class="met-u">dBm</span></div>
      </div>
    </div>
  </div>

</div>

<script>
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
        backgroundColor: 'rgba(0,229,255,0.04)',
        borderWidth: 1.5,
        pointRadius: 0,
        tension: 0.3,
        fill: true
      },
      {
        label: 'Noise',
        data: [],
        borderColor: 'rgba(255,59,59,0.5)',
        borderWidth: 1,
        pointRadius: 0,
        tension: 0.3,
        borderDash: [4, 4],
        fill: false
      }
    ]
  },
  options: {
    animation: false,
    responsive: true,
    maintainAspectRatio: false,
    interaction: { mode: 'index', intersect: false },
    plugins: {
      legend: { display: false },
      tooltip: {
        backgroundColor: '#0f0f12',
        borderColor: '#1a1a20',
        borderWidth: 1,
        titleColor: '#55556a',
        bodyColor: '#d8d8e0',
        titleFont: { family: 'JetBrains Mono', size: 9 },
        bodyFont:  { family: 'JetBrains Mono', size: 11 }
      }
    },
    scales: {
      x: {
        ticks: { color: '#3a3a45', font: { family: 'JetBrains Mono', size: 8 }, maxTicksLimit: 8 },
        grid:  { color: '#12121a' }
      },
      y: {
        ticks: { color: '#3a3a45', font: { family: 'JetBrains Mono', size: 9 },
                 callback: v => v + ' dBm' },
        grid:  { color: '#12121a' }
      }
    }
  }
});

let start = null;

function fmt(sec) {
  const h = Math.floor(sec/3600), m = Math.floor((sec%3600)/60), s = sec%60;
  return `${String(h).padStart(2,'0')}:${String(m).padStart(2,'0')}:${String(s).padStart(2,'0')}`;
}

async function tick() {
  try {
    const d = await fetch('/data').then(r => r.json());
    if (!start) start = new Date(d.start);

    // Chart
    chart.data.labels   = d.labels;
    chart.data.datasets[0].data = d.rssi;
    chart.data.datasets[1].data = d.noise;
    chart.update('none');

    // Status
    const s = document.getElementById('status');
    s.textContent = d.status;
    s.className = 's-value ' + d.status;

    // Metrics
    const rssi  = d.rssi.at(-1) ?? '--';
    const noise = d.noise.at(-1) ?? '--';
    const snr   = (rssi !== '--' && noise !== '--') ? rssi - noise : '--';

    document.getElementById('rssi-val').innerHTML  = rssi  + '<span class="met-u">dBm</span>';
    document.getElementById('noise-val').innerHTML = noise + '<span class="met-u">dBm</span>';
    document.getElementById('std-val').textContent = d.std;
    document.getElementById('events-val').textContent = d.events;
    document.getElementById('base-val').innerHTML  = (d.baseline ?? '--') + '<span class="met-u">dBm</span>';

    document.getElementById('snr-val').textContent = snr;
    document.getElementById('snr-bar').style.width = snr !== '--' ? Math.min(100, snr * 2) + '%' : '0%';

    const stdPct = Math.min(100, (d.std / 5) * 100);
    document.getElementById('std-bar').style.width = stdPct + '%';

    // Uptime
    const elapsed = Math.floor((Date.now() - start) / 1000);
    document.getElementById('uptime').textContent = fmt(elapsed);

  } catch(e) {}
}

tick();
setInterval(tick, 1500);
</script>
</body>
</html>"""

# ── Signal Reader ─────────────────────────────────────
def get_signal():
    try:
        r = subprocess.run(
            ["system_profiler", "SPAirPortDataType"],
            capture_output=True, text=True, timeout=10
        )
        for line in r.stdout.split('\n'):
            if 'Signal / Noise' in line:
                parts = line.strip().replace(' dBm', '').split(':')[1].strip().split('/')
                return int(parts[0].strip()), int(parts[1].strip())
    except Exception:
        pass
    return None, None

# ── Classifier ───────────────────────────────────────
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

# ── Sensing Loop ──────────────────────────────────────
def sense():
    window   = deque(maxlen=WINDOW)
    calib    = []
    baseline = None
    last     = ""

    while True:
        rssi, noise = get_signal()
        if rssi is None:
            time.sleep(POLL)
            continue

        window.append(rssi)

        if len(calib) < CALIB_N:
            calib.append(rssi)
            if len(calib) == CALIB_N:
                baseline = statistics.mean(calib)

        status = classify(window, baseline)
        std    = round(statistics.stdev(window), 2) if len(window) > 1 else 0
        snr    = rssi - noise
        label  = datetime.now().strftime("%H:%M:%S")

        with lock:
            data["rssi"].append(rssi)
            data["noise"].append(noise)
            data["labels"].append(label)
            for key in ("rssi", "noise", "labels"):
                if len(data[key]) > MAX_PTS:
                    data[key].pop(0)
            data["status"]   = status
            data["baseline"] = round(baseline, 1) if baseline else None
            data["std"]      = std
            data["snr"]      = snr
            if status != last and status in ("MOTION", "PRESENCE"):
                data["events"] += 1

        last = status
        time.sleep(POLL)

# ── HTTP Server ───────────────────────────────────────
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def do_GET(self):
        if self.path == '/data':
            with lock:
                body = json.dumps(data).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(200)
            self.send_header('Content-Type', 'text/html')
            self.end_headers()
            self.wfile.write(HTML.encode())

# ── Main ──────────────────────────────────────────────
def main():
    print("\n  WiFi Sense — starting")

    rssi, noise = get_signal()
    if rssi is None:
        print("  No signal. Connect to WiFi and try again.")
        sys.exit(1)

    print(f"  Signal: {rssi} dBm  Noise: {noise} dBm")
    print(f"  Dashboard -> http://localhost:{PORT}")
    print("  Ctrl+C to stop\n")

    threading.Thread(target=sense, daemon=True).start()

    time.sleep(1)
    webbrowser.open(f"http://localhost:{PORT}")

    try:
        HTTPServer(('localhost', PORT), Handler).serve_forever()
    except KeyboardInterrupt:
        print(f"\n  Done. Events detected: {data['events']}\n")

if __name__ == "__main__":
    main()
