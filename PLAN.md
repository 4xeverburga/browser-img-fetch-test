# Experiment plan: image fetching across HTTP protocols and network conditions

## Question

When a page fetches a batch of images from a separate image host, how do the
**HTTP protocol** (1.1, 2, 3) and the **network connection** (fast, medium, slow)
affect how quickly the images arrive, and how much browser main-thread time
they use?

Out of scope: JS, CSS, hydration, and connection coalescing. The page only
fetches images.

## Design

3 × 3 grid, with every cell repeated `REPETITIONS` times in shuffled order.

| | fast | medium | slow |
|---|---|---|---|
| **HTTP/1.1** | cell | cell | cell |
| **HTTP/2** | cell | cell | cell |
| **HTTP/3** | cell | cell | cell |

The image set is identical for every run: the same files, sizes and request
order, generated once from a fixed seed.

### Topology

```
┌──────────────────── docker network ────────────────────┐
│                                                         │
│  runner (Playwright + Chromium, NET_ADMIN)              │
│    ├─ serves the test page on localhost (unshaped)      │
│    ├─ eth0 egress  : uplink rate + RTT/2 + loss         │
│    ├─ ifb0 (ingress): downlink rate + RTT/2 + loss      │
│    └─ fetch() ──────────────► cdn.test                  │
│                                                         │
│  cdn (caddy)   :8441 h1 │ :8442 h2 │ :8443 h3 (QUIC)    │
└─────────────────────────────────────────────────────────┘
```

- **The page is local and unshaped**, so only the image requests cross the
  shaped link. The images are cross-origin (`cdn.test`), as with a real CMS or
  CDN.
- **All shaping happens in the runner container.** That puts the shaping in one
  place, so only one container needs `NET_ADMIN`, and the server stays a stock
  image. See "Network simulation" below.
- **Each protocol has its own port on one server**, so a cell switches protocol
  by switching port.
  - For h3, Chrome gets `--origin-to-force-quic-on=cdn.test:8443`, so it uses
    QUIC from the first request and doesn't need Alt-Svc discovery.
- **TLS uses a local CA generated once.** Chrome trusts it via
  `--ignore-certificate-errors-spki-list`, so no system install is needed.
- **Each run uses a fresh browser context**, so connections start cold. The
  TCP, TLS and QUIC handshake cost differs by protocol and counts toward the
  result.

### Server choice

| Server | h1/h2/h3 | Prioritization | Notes |
|---|---|---|---|
| **Caddy** (quic-go) | yes, built in | limited (Go stack) | **Default.** In calibration it reached 89 of 100 Mbit over h3, on par with h2. |
| nginx (official mainline image) | yes, h3 via `listen ... quic` | basic | Kept as the alternative. Measured: its QUIC stack capped h3 at ~43 of 100 Mbit while h1/h2 reached ~87, which would bias every h3 result. |
| H2O | yes | strongest (RFC 9218) | Used by Fastly. Good for studying prioritization later, but less common. |
| Python (hypercorn + aioquic) | yes | — | Rejected: server CPU would add noise to the timings. |

The server is a switch: `SERVER=caddy|nginx docker compose up -d --build`, and
`config.SERVER` must match. The runner checks the `Server` response header at
startup and refuses to run if they differ.

### Network simulation

| Option | Shapes QUIC/UDP? | Realism | Verdict |
|---|---|---|---|
| **Linux `tc` (htb + netem + ifb)** | yes | Fixed link: rate, delay, loss | **Default.** Kernel-level, the same for every protocol, and reproducible. |
| Mahimahi (`mm-link`, `mm-delay`, `mm-loss`) | yes | **Trace-driven** variable bandwidth (real cellular traces) | The best realism for a "slow mobile" profile. Planned as an optional `kind="trace"` profile. |
| Chrome DevTools / CDP throttling | **no** | Delay added per request, in the browser | Rejected: it doesn't model TCP/QUIC behaviour, so it can't compare protocols. |
| Toxiproxy | **no** (TCP only) | Proxy that ends TCP connections | Rejected: it breaks h3 and changes how TCP behaves. |
| Pumba / comcast | yes | Wrappers around netem | Not needed: calling `tc` directly is just as simple. |

How the tc setup is built:

- **htb sets bandwidth; netem sets delay and loss.** They are separate qdiscs.
  netem's own `rate` option interacts badly with large queues.
- **Downlink uses ifb.** An ifb device redirects incoming traffic so it can be
  shaped like outgoing traffic.
- **RTT is split RTT/2 per direction.** Loss is applied to the downlink only.
- **Jitter keeps packets in order.** Real jitter comes from FIFO queues: delay
  varies, but packets stay in order (real paths reorder well under 1%).
  - netem's default jitter samples each packet's delay independently.
    Measured: **77% of packets reordered**. TCP (h1/h2) reads that as loss and
    is penalised far more than QUIC, which would bias the comparison.
  - `JITTER_MODE = "ordered"` uses netem `slot` (made to emulate bursty
    Wi-Fi/LTE links): packets are held and released in bursts, so delay only
    grows and order is kept. Measured: 0% reordering, and the same delay
    spread idle and under load. (`delay X Y rate R` also kept order, but its
    spread collapsed under load.)
  - Reordering is a separate, explicit knob (`reorder_pct`, default 0).
- **NIC offloads are off on both containers** (TSO/GSO/GRO). Otherwise Docker's
  virtual NICs pass 64 KB chunks and netem drops or delays a whole chunk as one
  packet.
- **Queue size is set from the bandwidth-delay product.** `QUEUE_MS` sets how
  many milliseconds of traffic the buffer holds, which avoids accidental
  bufferbloat.

### Test page (`src/runner/page/`)

The page does the following:

1. Reads the image manifest (a list of URLs and expected sizes).
2. Records `t0`, then calls `fetch()` on every image in manifest order, all
   started together. This mirrors the current CMS loader.
3. For each image, reads the body, turns it into a blob, sets an `<img>` `src`
   from that blob, and awaits `img.decode()`. Set `RENDER_MODE` to `fetch_only`
   to skip the decode step.
4. Collects data while it runs:
   - Resource Timing entries; the cdn sends `Timing-Allow-Origin: *`
   - `longtask` PerformanceObserver entries
   - a requestAnimationFrame gap probe, to catch main-thread jank
5. Sets `window.__done = {...}` when every image has settled, or when
   `RUN_TIMEOUT_S` elapses.

### Metrics

Each run writes one row per request and one summary row.

| Metric | Definition | Why it matters |
|---|---|---|
| **Total load time** | t0 → last image finished | Primary result |
| p50 / p95 per-image latency | `responseEnd - startTime` | Spread of image arrival times |
| Small-image latency | p50 latency of images under `SMALL_IMAGE_KB` | Head-of-line blocking: do small images get stuck behind outliers? |
| Queue time | `requestStart - startTime` | HTTP/1.1 limit of 6 connections, and stream limits |
| Time to 50% / 90% of images | | How the page fills in over time |
| Effective throughput | total bytes / total load time, compared with link rate | How much of the link is used |
| Main-thread cost | longtask total, max rAF gap | Answers "does it block the CPU?" |
| Protocol check | `nextHopProtocol` | **The run is invalid if this doesn't match the cell** (catches silent QUIC→h2 fallback) |

## `config.py` (repo root; everything adjustable lives here)

The current values are in the file itself. Sketch:

```python
from dataclasses import dataclass

SEED = 42

# ---------- image set (defaults come from the recorded CMS trace) ----------
IMAGE_COUNT       = 93
SIZE_MEDIAN_KB    = 11            # body of the distribution: lognormal
SIZE_SIGMA        = 1.3           # lognormal spread
OUTLIER_FRACTION  = 0.03          # ~3 of 93
OUTLIER_SIZE_KB   = (1000, 1800)
TYPE_MIX          = {"svg": 0.60, "jpeg": 0.23, "png": 0.06, "webp": 0.0, "ico": 0.01}
SHUFFLE_ORDER     = True          # if False, outliers come last
COMPRESSION       = False         # gzip for svg on the cdn

# ---------- network profiles ----------
@dataclass(frozen=True)
class Net:
    rtt_ms: float        # round-trip time, split RTT/2 per direction
    down_mbit: float
    up_mbit: float
    loss_pct: float = 0.0
    jitter_ms: float = 0.0     # delay spread (std dev), applied order-preserving
    reorder_pct: float = 0.0   # explicit reordering, off by default
    kind: str = "tc"           # "tc" | "trace" (mahimahi, later)

NETWORKS = {
    #             rtt_ms       down            up              loss          jitter
    "fast":   Net(rtt_ms=10,  down_mbit=100, up_mbit=20,   loss_pct=0.0, jitter_ms=1),
    "medium": Net(rtt_ms=60,  down_mbit=20,  up_mbit=5,    loss_pct=0.1, jitter_ms=8),
    "slow":   Net(rtt_ms=150, down_mbit=1.6, up_mbit=0.75, loss_pct=1.0, jitter_ms=30),
}
JITTER_MODE       = "ordered"     # "ordered" (realistic) | "netem_default" (reorders; for comparison only)
QUEUE_MS          = 100           # buffer size, in ms of traffic at the link rate

# ---------- run ----------
SERVER            = "nginx"       # "nginx" | "caddy"
PROTOCOLS         = ["h1", "h2", "h3"]
REPETITIONS       = 15
RUN_TIMEOUT_S     = 120
RENDER_MODE       = "decode"      # "fetch_only" | "decode"
COLD_CONNECTIONS  = True
SMALL_IMAGE_KB    = 20
CPU_THROTTLE      = 1             # CDP CPU throttling; 4 approximates a mid-range phone

OUT_DIR           = "out"         # gitignored: generated assets, certs, raw runs
```

## Repository layout

```
.
├── PLAN.md
├── config.py                  # every parameter
├── pyproject.toml, uv.lock    # uv, Python 3.13; the runner image installs from the lock
├── docker-compose.yml
├── .gitignore                 # out/, .venv/
├── src/                       # run from the root as: python -m src.<name>
│   ├── generate_assets.py     # seeded: real JPEG/PNG/WebP via Pillow, padded SVG → out/assets + manifest.json
│   ├── certs.py               # local CA + cdn.test cert → out/certs, prints the SPKI hash
│   ├── netem.py               # applies/clears a profile in the runner (htb + netem + ifb)
│   ├── calibrate.py           # checks RTT/rate per profile and protocol
│   ├── run_experiment.py      # main loop: shuffle cells → shape → fresh context → collect → jsonl
│   ├── analyze.py             # data/runs/* → summary.csv + charts
│   ├── cdn/
│   │   ├── caddy/{Dockerfile,Caddyfile}
│   │   └── nginx/{Dockerfile,nginx.conf}
│   └── runner/
│       ├── Dockerfile         # playwright/python image + iproute2
│       └── page/{index.html,loader.js}
├── out/                       # gitignored, regenerated at any time
│   └── assets/  certs/
├── data/                      # persisted results
│   ├── calibration.json
│   ├── runs/<timestamp>/{runs.jsonl, config.json, manifest.json, summary.csv, per_run.csv, charts/*.png}
│   └── traces/                # original Chrome recordings (gitignored)
└── reports/                   # committed: the write-up, plus selected charts copied from data/
```

## Steps

1. **Skeleton.** Create `src/`, `config.py` and `.gitignore`. Write
   `generate_assets.py` and check that the generated size histogram matches the
   config.
2. **Server.** Run Caddy (and nginx as an alternative) with three protocol ports. Check each one with
   `curl --http1.1`, `--http2` and `--http3`.
3. **Shaping.** Write `netem.py` and `calibrate.py`. Checks per profile:
   - `ping` RTT within ±10%
   - link capacity within ±10%: UDP sent at 1.3× the rate, received rate
     measured. UDP is used because TCP can't fill a lossy link (at 1% loss and
     150 ms, the Mathis limit is ~1 Mbit on a 1.6 Mbit link). That is a real
     effect, not a shaping error.
   - loss within 3 binomial standard errors, measured with small UDP datagrams
     so the slow link sends enough packets
   - reordering under 0.1%
   - reported only: TCP throughput, and a browser download per protocol
4. **Page and runner.** Do one manual run per protocol and check that
   `nextHopProtocol` is right (`http/1.1`, `h2`, `h3`).
5. **Smoke test.** Run all 9 cells with 2 repetitions each to check the
   pipeline end to end.
6. **Full run.** 9 cells × 15 repetitions, shuffled, taking about 40 minutes.
7. **Analysis:**
   - heatmap of median total load time per cell, with the IQR
   - latency CDF per protocol, one panel per network
   - small-image latency compared with outlier presence
   - main-thread cost per cell

   Medians compare cells using bootstrapped 95% CIs. Charts go to `data/runs/<name>/charts/`,
   and the ones chosen for the write-up are copied to `reports/`.

## Hypotheses to check

- **H1:** HTTP/1.1 loses on high RTT. With 93 requests split over 6
  connections, queue time grows with RTT.
- **H2:** HTTP/2 wins or ties on clean links. Under loss, one TCP connection
  suffers head-of-line blocking that affects every stream.
- **H3:** HTTP/3 wins on the slow, lossy profile. QUIC loss recovery works per
  stream, and the handshake is one round trip shorter. It may lose slightly on
  fast links because QUIC runs in userspace and costs more CPU.
- **H4:** Outliers delay the small images under every protocol on the slow
  profile, because bandwidth is the limit. Protocol choice cannot fix this.
- **H5:** Main-thread cost is about the same across protocols. Decoding work
  depends on the bytes, not on the transport.

## Known limitations

- **The server is not your production CDN.** nginx and Caddy handle h2/h3
  prioritization differently from Imperva or CloudFront, so the protocol
  ranking may not carry over exactly. Running the same grid on a second server
  (`SERVER="caddy"`) shows how much the server matters.
- **A fixed-rate link is idealised.** tc keeps the bandwidth constant; real
  mobile bandwidth varies. Mahimahi trace profiles are the planned fix.
- **The host kernel is WSL2.** Absolute timings may differ from native Linux.
  Comparisons between cells are still valid.

## Possible later extensions

These are not in the first version:

- a concurrency cap on fetches (for example 6 or 12 at a time), as a strategy
  dimension
- `fetchpriority` or `loading="lazy"` variants
- warm-connection runs
- Mahimahi trace-driven profiles
