# WiFi Sense

**Repurposing the radio already in your laptop as a passive motion detector — no extra hardware, no permissions beyond what macOS exposes to any app.**

Every WiFi adapter continuously measures signal quality as part of normal operation. The Received Signal Strength Indicator (RSSI) and the noise floor are available via macOS's `system_profiler` command without root access. This project asks a simple but underexplored question: does human movement in a room leave a measurable signature in these values, and can that signature be distinguished from baseline noise reliably enough to be useful?

---

## Finding

Yes — and more robustly than expected. When a person moves within approximately 5 metres of a WiFi-connected Mac, the multipath interference pattern of the 2.4/5 GHz signal changes, causing RSSI fluctuations with a characteristic **standard deviation spike** of 2–5 dBm above the ambient baseline. This signature is:

- **Directional-independent:** movement in any direction around the access point produces detectable fluctuation
- **Persistent:** walking, sitting down, and standing up all generate distinguishable events
- **Self-calibrating:** the system establishes a personal baseline in the first 20 readings (~30 seconds) and classifies against it, making it robust to different environments and access points

The second finding is subtler: **presence without motion** is also detectable. When a person sits still, their body continues to absorb and reflect radio energy, pulling the mean RSSI 3–5 dBm below the empty-room baseline. The `PRESENCE` state catches this slow drift, allowing the system to distinguish an empty room from an occupied-but-still one.

---

## Detection States

```
CALIBRATING  →  gathering 20-reading baseline
     ↓
CLEAR        →  room empty, signal stable
     ↓  ↑
PRESENCE     →  mean RSSI dropped below baseline (body absorbing signal)
     ↓  ↑
MOTION       →  std deviation spiked (multipath disruption from movement)
```

| State | Trigger | Typical RSSI behaviour |
|-------|---------|------------------------|
| `CALIBRATING` | First 30 s | Baseline being established |
| `CLEAR` | std < 2.0 dBm, mean near baseline | Flat, stable signal |
| `PRESENCE` | mean drops > 4 dBm from baseline | Slow negative offset |
| `MOTION` | std > 2.0 dBm | High-frequency fluctuation |

---

## Live Dashboard

```bash
python3 wifisense.py
# Opens http://localhost:8765 automatically
```

The dashboard shows a live time-series chart of RSSI and noise floor, a large detection state indicator, and three derived metrics:

- **SNR** — signal-to-noise ratio in dB, updated every 1.5 s
- **Std Dev** — the motion sensitivity metric with a normalised bar
- **Events** — cumulative count of motion/presence transitions since start

No installation beyond Python is required on macOS — `system_profiler` is a standard system binary.

---

## Architecture

```
system_profiler SPAirPortDataType   (every 1.5 s, background thread)
        │
        ▼
  Signal parser ──→  RSSI, noise floor
        │
        ▼
  Rolling window  (last 60 readings)
        │
        ├─ Calibration phase: mean of first 20 → baseline
        │
        └─ Classification:
              stdev(recent 10) > MOTION_THRESH   → MOTION
              mean(recent 10) < baseline - DROP  → PRESENCE
              else                               → CLEAR
        │
        ▼
  HTTP server (localhost:8765)  →  browser dashboard (Chart.js)
```

---

## AR Variant

`wifisense_ar.py` is an experimental version that:
- Decouples sensing (2 s interval) from HTTP polling (300 ms) for a smoother overlay
- Uses a CoreWLAN Objective-C bridge compiled at runtime for direct framework access instead of parsing `system_profiler` text output — lower latency and more reliable parsing
- Exposes an endpoint designed for an AR overlay layer

```bash
python3 wifisense_ar.py
# Opens http://localhost:8768
```

---

## Requirements

- macOS (uses `system_profiler SPAirPortDataType`)
- Python 3.9+, no third-party packages
- Active WiFi connection to any access point

---

## Limitations

- **RSSI only:** this uses the single aggregate RSSI reported by the OS, not per-subcarrier CSI. Motion detection works but precise localisation or pose estimation requires CSI hardware (see [RuView](https://github.com/sidhantbas/ruview) for that)
- **One AP:** detects relative to a single access point; multi-AP fusion would improve coverage
- **macOS only:** the `system_profiler` interface is Apple-specific; a Linux port would use `iw dev` or similar

---

## Stack

- **Python 3** — standard library only (subprocess, statistics, threading, http.server)
- **JetBrains Mono + Chart.js** — dashboard UI (loaded from CDN)
- **CoreWLAN** (AR variant) — Objective-C framework via `subprocess` bridge
