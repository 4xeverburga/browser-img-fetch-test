"""Every adjustable parameter of the experiment lives here."""
from dataclasses import dataclass
from pathlib import Path

SEED = 42

# ---------- image set (defaults come from the recorded CMS trace) ----------
IMAGE_COUNT = 46
SIZE_MEDIAN_KB = 11            # body of the distribution: lognormal
SIZE_SIGMA = 1.3               # lognormal spread
SIZE_MIN_KB = 0.3
OUTLIER_FRACTION = 0.03        # 3% 
OUTLIER_SIZE_KB = (1000, 1800)
OUTLIER_TYPE = "jpeg"          # outliers are photos
TYPE_MIX = {"svg": 0.60, "jpeg": 0.23, "png": 0.06, "webp": 0.0, "ico": 0.01}
SHUFFLE_ORDER = True           # False: outliers are requested last
COMPRESSION = False            # gzip for svg on the cdn


# ---------- network profiles ----------
@dataclass(frozen=True)
class Net:
    rtt_ms: float              # mean round-trip time, split RTT/2 per direction
    down_mbit: float
    up_mbit: float
    loss_pct: float = 0.0      # applied on the downlink
    jitter_ms: float = 0.0     # mean extra delay from netem `slot` (keeps packets in order)
    reorder_pct: float = 0.0   # explicit reordering, off by default
    kind: str = "tc"           # "tc" | "trace" (mahimahi, later)


NETWORKS = {
    #             rtt_ms       down            up              loss          jitter
    # Peru: no nearby edge/CDN PoPs, so even fast connections see >= 60 ms RTT
    "fast":   Net(rtt_ms=60,  down_mbit=100, up_mbit=20,   loss_pct=0.0, jitter_ms=1),
    "medium": Net(rtt_ms=120, down_mbit=20,  up_mbit=5,    loss_pct=0.1, jitter_ms=8),
    "slow":   Net(rtt_ms=200, down_mbit=1.6, up_mbit=0.75, loss_pct=1.0, jitter_ms=30),
}
# "ordered": netem `slot` (measured: 0% reordering, stable spread under load)
# "netem_default": netem `delay X Y` (measured: ~77% of packets reordered; comparison only)
JITTER_MODE = "ordered"
QUEUE_MS = 100                 # buffer size, in ms of traffic at the link rate

# ---------- server ----------
SERVER = "caddy"               # "caddy" | "nginx". Must match `SERVER=` given to docker compose.
                               # nginx's QUIC caps h3 at ~half a clean 100 Mbit link (measured), so caddy is the default.
CDN_HOST = "cdn.test"
PROTOCOL_PORTS = {"h1": 8441, "h2": 8442, "h3": 8443}
EXPECTED_NEXT_HOP = {"h1": "http/1.1", "h2": "h2", "h3": "h3"}

# ---------- run ----------
PROTOCOLS = ["h1", "h2", "h3"]
REPETITIONS = 30
RUN_TIMEOUT_S = 120
RENDER_MODE = "decode"         # "fetch_only" | "decode"
COLD_CONNECTIONS = True
SMALL_IMAGE_KB = 20
CPU_THROTTLE = 1               # CDP CPU throttling; 4 approximates a mid-range phone
PAGE_PORT = 8000

# ---------- paths ----------
ROOT = Path(__file__).resolve().parent
OUT_DIR = ROOT / "out"         # gitignored, disposable: regenerate at any time
ASSETS_DIR = OUT_DIR / "assets"
CERTS_DIR = OUT_DIR / "certs"
MANIFEST = ASSETS_DIR / "manifest.json"
DATA_DIR = ROOT / "data"       # persisted results
RUNS_DIR = DATA_DIR / "runs"
CALIBRATION = DATA_DIR / "calibration.json"
