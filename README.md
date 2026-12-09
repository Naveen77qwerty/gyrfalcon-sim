# gyrfalcon-sim

A Falcon-*style* reliable transport built as a discrete-event simulator, with a dashboard that
shows the inside of a transfer: which packet was lost, which timer noticed, what it cost, and
what the congestion controller decided next.

**This is not the Falcon paper's code and does not reproduce its numbers.** It is a teaching
implementation of the same *shape* of design — a mechanism datapath that never chooses a policy,
and a separate engine that sends it events and hands back parameters. Where it simplifies the
paper, `docs/feature-matrix.md` says so and says why.

<img src="results/shots/side-by-side.png" alt="Dashboard replaying a Go-Back-N run and a Falcon-style run side by side" width="760">

## Quickstart

```bash
# Setup
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# Run tests
make test          # 109 tests

# Generate experiment plots
make plots         # saves to results/

# Run all demo scenarios
make demos         # generates logs in results/demo/

# Launch replay dashboard (offline logs)
make dashboard     # open http://localhost:8000/ to replay logs from results/demo/

# Or launch interactive live mode (real-time simulation & chaos sliders)
make live          # open http://localhost:8811/ and toggle "Live Mode"
```

Load any `.jsonl` file from `results/demo/` or `results/` into the replay dashboard, or use `make live` to control parameters live.

## What this does

A discrete-event simulator of a Falcon-style reliable transport: it models an impaired network
(delay, loss, reordering, bandwidth, path failures) and compares Go-Back-N, Selective Repeat and
Falcon-style over it.

- **Mechanism vs policy split**: `pdl/` and `tl/` never hardcode congestion control, timeouts or
  scheduling — every decision arrives from `fae/` through an injected `Policy`.
- **Deterministic & observable**: same seed, byte-identical JSONL logs; every state change
  emits a schema event (`docs/event-schema.md`) that the dashboard replays.
- **Workloads**: bulk transfer, remote disk, incast and multipath, with congestion-controller
  swap (Swift-style vs AIMD) that never touches mechanism code.
- **Tested**: `make test` covers metrics semantics, the event schema, the mechanism/policy split
  and dashboard replay.

## The one idea worth stealing

The datapath cannot make decisions. `pdl/` and `tl/` implement mechanisms — send, buffer,
acknowledge, retransmit, reserve, backpressure — and every value they would normally hardcode
(rack timeout, tlp threshold, cwnd, path assignment, scheduling rule) arrives from a `Policy`
object that only `fae/` ever writes.

```mermaid
flowchart LR
  subgraph app["applications"]
    INC[incast] & DISK[remote disk] & BULK[bulk transfer]
  end
  subgraph mech["mechanism -- never decides"]
    ULP["ulp/<br/>op mapping"] --> TL["tl/<br/>transactions, resources,<br/>backpressure"]
    TL --> PDL["pdl/<br/>PSN, Rx bitmap,<br/>RACK / TLP"]
    PDL --> NET["net/<br/>delay, loss,<br/>reorder, kill"]
  end
  subgraph policy["policy -- all decisions"]
    FAE["fae/<br/>event in, parameters out"]
  end
  BUS[("event bus<br/>JSONL")]
  app --> ULP
  NET --> BUS
  PDL -. "fae_event" .-> BUS
  BUS -. "fae_resp" .-> FAE
  FAE -. "Policy" .-> PDL
  FAE -. "Policy" .-> TL
  BUS --> DASH[dashboard]
```

Neither mechanism module assigns a policy constant, names a congestion controller, or writes to
a `Policy`. All three come back empty:

```bash
grep -rnP '^\s*(fcwnd|ncwnd|rack_rto|tlp_idle)\s*=\s*[0-9]' --include='*.py' gyrfalcon/pdl gyrfalcon/tl
grep -rnP 'SwiftCc|AimdCc' --include='*.py' gyrfalcon/pdl gyrfalcon/tl
grep -rnP '[Pp]olicy\w*\.\w+\s*=(?!=)' --include='*.py' gyrfalcon/pdl gyrfalcon/tl
```

`tests/test_fae.py::test_pdl_holds_no_congestion_policy` asserts exactly this, so it stays true.

Swap the congestion controller by naming it at construction. `pdl/` does not change:

```bash
make cc-swap     # or: python experiments/cc_swap.py
```

```
same scenario, same seeds, same pdl/, path slowed 2x at t=0.0002:
  swift  mean fcwnd   8.64   goodput   141.8 Mbps   delivered 235.2/400
  aimd   mean fcwnd   7.32   goodput   459.1 Mbps   delivered 400.0/400
```

AIMD wins that race, and the result is reported rather than tuned around. With a constant
propagation delay and no queueing fabric there is nothing for delay-based control to exploit,
so its gentler back-off costs it throughput. The point being demonstrated is that the swap
changes behaviour at all — on an *unimpaired* path both controllers only ever grow their
window and come out identical, which is why the scenario slows the path.

## What the numbers look like

From `make plots`, over five seeds with 95% confidence intervals. Simulator figures on a
simplified topology; useful for showing a *trend*, not for comparison with anything published.
The tables below quote the demo runs — `make demo-a` (seed 21) and `make demo-b` (seed 13) —
whose logs sit in `results/demo/` and can be replayed yourself.

At 1% loss, 200 packets (`results/loss_sweep.png`):

| transport    | retransmits | goodput   |
| ------------ | ----------- | --------- |
| Go-Back-N    | 64          | 1499 Mbps |
| Falcon-style | 3           | 3424 Mbps |

At 40% reordering (`results/reorder_sweep.png`) — the case the design is actually about:

| transport        | retransmits | spurious | goodput   |
| ---------------- | ----------- | -------- | --------- |
| Go-Back-N        | 1710        | 0        | 58.7 Mbps |
| Selective Repeat | 719         | 153      | 1090 Mbps |
| Falcon-style     | 74          | 0        | 1599 Mbps |

GBN shows zero *spurious* retransmissions only because it retransmits everything on any
reordering, which is worse: its retransmit count is 23× Falcon-style's while delivering the
same bytes. "Spurious" only means something next to how much you retransmit overall.

## Demo scenarios

Each is one command, seeded, and writes a replayable event log to `results/demo/`.

| command         | what it shows                                                               |
| --------------- | --------------------------------------------------------------------------- |
| `make demo-a` | 1% loss, GBN vs Falcon-style, side by side                                  |
| `make demo-b` | 40% reordering; SR's spurious retransmits vs Falcon-style's zero            |
| `make demo-c` | kill a path mid-transfer; the flow reroutes and the transfer still finishes |
| `make demo-d` | 50 senders on one bottleneck; per-sender delivery spread                    |

## How to run & showcase

### Run demos (generate seeded replay logs)

```bash
make demo-a  # 1% loss: GBN vs Falcon-style (side-by-side)
make demo-b  # 40% reordering: spurious retransmissions comparison
make demo-c  # Path kill mid-transfer with flow rerouting
make demo-d  # 50-sender incast with backpressure/fairness
make demos   # All demos at once
```

Logs are saved to `results/demo/*.jsonl`. Each run is deterministic.

### Visualize with the Replay Dashboard

```bash
make dashboard  # Serves on http://localhost:8000/
```

1. Open **http://localhost:8000/** in your browser.
2. Click **"Choose Files"** and select one or more `.jsonl` files from `results/demo/` (e.g. `b_reorder_sr.jsonl` and `b_reorder_falcon.jsonl`).
3. Set the layout dropdown to **"Side by side"** to compare two runs with identical seeds.
4. Scrub the timeline slider or hit **Play** to inspect the packet ladder, 128-bit ACK bitmap, connection/flow metrics, resource pools, and FAE parameter evolution.
5. Press `Ctrl+C` in the terminal when finished.

### Interactive Live Mode (Real-Time WebSocket Simulation)

```bash
make live  # Serves on http://127.0.0.1:8811/ (customizable via LIVE_PORT=<port>)
```

1. Open **http://127.0.0.1:8811/** in your browser.
2. Tick the **"Live Mode"** toggle in the header. The status indicator will turn green (`live`) and reveal the live chaos controls.
3. **Inject network chaos in real time**:
   - Drag the **Loss** slider to drop packets and watch RACK recover in-flight holes.
   - Drag the **Slow** slider to increase link delay and observe the FAE throttle `fcwnd` downwards.
   - Click **Kill Path** to drop a forward path mid-run; observe the FAE rebalance surviving flows with zero packet stalling.
   - Switch the **Transport** dropdown between `falcon`, `gbn`, and `sr` to watch the simulator reconfigure live.
4. Press `Ctrl+C` in the terminal when finished. *(If port 8811 is occupied, run `LIVE_PORT=8812 make live` or free the port with `fuser -k 8811/tcp`)*.

### Run experiments & generate plots

```bash
make plots  # Runs all sweeps: loss, reorder, incast, remote_disk, multipath, scheduler, cc_swap, host_congestion
ls results/*.png
```

### Swap congestion controllers (mechanism unchanged)

```bash
make cc-swap  # Compares Swift-style delay CC vs AIMD on the same scenario without modifying pdl/
```

### Run tests & full validation suite

```bash
make test        # Run all 109 pytest tests
make test-fast   # Skip slower tests
make live-check  # Headless browser smoke test of live WebSocket streaming
make check       # Full validation: test + demos + headless Chrome render check + live check
```

### UDP backend (stretch, Linux + tc)

```bash
make netem-demo  # Shows usage for tc netem (requires root)
# See gyrfalcon/udp_demo.py and gyrfalcon/net/udp_path.py for example usage
```

The receive thread only queues datagrams; packet callbacks run on the thread that steps the
simulator, so real-socket input cannot mutate protocol state from the socket thread. Send and
callback failures are logged with the affected packet instead of being silently discarded, and a
failing callback does not stop later packets from being delivered.

## Results

Every figure is produced by `make plots` and committed next to the code that produced it, so
the tables above and the plots below come from the same logs.

**Goodput vs drop rate** — what loss costs each transport

![Goodput vs loss](results/loss_sweep.png)

**Goodput vs reordering** — the case the design is actually about

![Goodput vs reordering](results/reorder_sweep.png)

**Wasted (spurious) retransmissions vs reordering**

![Spurious retransmissions vs reordering](results/reorder_spurious.png)

**How unevenly a shared bottleneck is shared** (incast delivery spread)

![Incast fairness](results/incast_fairness.png)

**The worst-served sender in an incast**

![Incast min sender](results/incast_min_sender.png)

**Whether a lossy path corrupts a block read** (remote disk completion)

![Remote disk completion](results/remote_disk_completion.png)

**What a path failure costs** (multipath recovery)

![Multipath recovery](results/multipath_recovery.png)

**Largest-open-window vs round-robin scheduling**

![Scheduler policy](results/scheduler_policy.png)

**Swift-style vs AIMD, same `pdl/`** (CC swap window)

![CC swap window](results/cc_swap_window.png)

**`ncwnd` falling and recovering as the receiver slows**

![Host congestion](results/host_congestion.png)

## How this is checked

Every number in this repo is derived from an event log, and every log is replayable. Same seed,
same log, byte for byte.

- `tests/test_metrics.py` — a delivery is an *accepted* arrival, not any arrival; a
  retransmission is spurious only if the PSN was delivered before the retransmission was sent.
- `tests/test_event_schema.py` — validates real logs from all six scenario entry points against
  `docs/event-schema.md`, so an event emitted anywhere the table never mentioned fails loudly.
- `tests/test_fae.py` — asserts `pdl/` never writes to a `Policy` and never names a CC algorithm.
- `tests/test_dashboard.py` — replays every demo log through `dashboard/app.js` in headless
  Chrome and asserts each panel populates. `node --check` only proves the file parses.
- `tests/test_tl.py`, `tests/test_apps.py` — resource pools drain to zero, remote-disk blocks read
  back byte-identical at every loss rate.

`docs/feature-matrix.md` also lists the measurement traps above, because each one produced a
wrong number before it was caught.

## What this is not

- Not Google's Falcon, and not affiliated with it. It implements ideas from the paper, not its code.
- Not hardware. No NICs, DMA, interrupts, queues, or on-chip cache. Paths are independent links
  with no shared queueing fabric, so congestion is modelled by policy, not by a bottleneck forming.
- Not numerically comparable to the paper. Different topology, different constants, simplified CC.
- Not a performance measurement. Goodput figures come from a discrete-event model with an
  artificial clock; they show behaviour and trends, not achievable link rates.
- No handshake from the paper, because the paper does not specify one. `SETUP → ESTABLISHED → TEARDOWN` is our own design and is labelled as such.

## Layout

```
gyrfalcon/
  core/     simulator, event bus, logical clock, RNG   (no protocol knowledge)
  net/      impaired path model: delay, loss, reorder, kill, slow
  pdl/      PSN, Rx bitmap, RACK, TLP                 (mechanism only)
  tl/       transactions, resource pools, backpressure (mechanism only)
  ulp/      RDMA / NVMe op mapping
  fae/      congestion control, timeouts, path choice  (all policy)
  baselines/ Go-Back-N, Selective Repeat
  apps/     incast, remote disk
  harness.py  scenario runners shared by tests and experiments
dashboard/  static HTML/CSS/JS replay app, no build step
experiments/ sweeps; each writes a plot to results/
scripts/    demo log generators and the headless render check
docs/       event schema, feature matrix, plan
```

## Requirements

Python 3.11+. `matplotlib` for plots. Node and a Chrome/Chromium binary are optional and only
used by the dashboard render check, which skips cleanly without them.

## Paper

*Falcon: A Reliable, Low Latency Hardware Transport* (SIGCOMM 2025): https://doi.org/10.1145/3718958.3754353

The PDF is not committed to this repo. Download it to `docs/falcon-paper.pdf` (gitignored)
locally if you want to cite sections; `docs/PLAN.md` and `docs/feature-matrix.md` refer to that
path.

## License

MIT — see [LICENSE](LICENSE).
