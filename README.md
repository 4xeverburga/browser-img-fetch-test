# browser-img-fetch-test

How fast does a page fetch a batch of images over HTTP/1.1, HTTP/2 and HTTP/3,
on network conditions typical of Peru (no nearby CDN edge, so RTT ≥ 60 ms)?

![46 images loading over HTTP/1.1, HTTP/2 and HTTP/3 on the medium profile, sped up to 5 s](reports/media/medium_compare_5s.webp)

*Medium profile (120 ms RTT, 20 Mbit, 0.1% loss), one load per protocol, scaled to 5 s.
Each grey slot is one image, in request order.*

Headless Chrome fetches 46 synthetic images (2.9 MB, one 1.6 MB outlier) from a
Caddy server. Linux `tc` shapes the link between them, so TCP and QUIC see the
same RTT, bandwidth, jitter and loss. Every parameter is in [config.py](config.py);
design and decisions are in [PLAN.md](PLAN.md).

| Profile | RTT | Down / up | Loss |
|---|---|---|---|
| fast | 60 ms | 100 / 20 Mbit | 0% |
| medium | 120 ms | 20 / 5 Mbit | 0.1% |
| slow | 200 ms | 1.6 / 0.75 Mbit | 1% |

## Results

30 loads per combination, all valid ([data/runs/full-30reps/](data/runs/full-30reps/)).
Total load time, median (p10–p90):

| | HTTP/1.1 | HTTP/2 | HTTP/3 |
|---|---|---|---|
| fast | 0.97 s (0.94–1.18) | 0.76 s (0.76–0.77) | **0.63 s** (0.62–0.63) |
| medium | 2.73 s (2.34–3.84) | 2.19 s (2.12–3.91) | **1.94 s** (1.88–4.24) |
| slow | **26.4 s** (21.2–29.6) | 31.2 s (23.3–38.0) | 28.7 s (23.0–31.2) |

- **HTTP/3 is fastest when RTT dominates** (fast, medium): 35% faster than HTTP/1.1 on fast.
- **HTTP/3 halves small-image latency on every profile** (median for images under 20 KB: 0.28 vs 0.49 s on fast, 1.95 vs 3.61 s on slow).
- **When bandwidth and loss dominate** (slow), all three take 21–42 s. HTTP/1.1's six connections ride out loss best; HTTP/2's single TCP connection is slowest and least predictable.
- **Loss makes single loads unreliable**: one lost packet at the wrong moment can triple a medium-profile load.
- **No main-thread blocking** in any combination.

![Total load time per run](data/runs/full-30reps/charts/total_load_time.png)

## Run

```sh
uv sync
uv run python -m src.generate_assets && uv run python -m src.certs
docker compose up -d --build
docker compose exec runner python -m src.calibrate            # checks the links match config
docker compose exec runner python -m src.run_experiment       # results → data/runs/<timestamp>/
uv run python -m src.analyze                                  # summary.csv + charts
docker compose exec runner python -m reports.records.record   # animations → out/records/
```
