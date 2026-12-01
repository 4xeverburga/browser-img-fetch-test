"""Apply or clear a network profile inside the runner container.

    uplink   eth0 egress : htb(rate=up)   -> netem(delay RTT/2, slot jitter)
    downlink eth0 ingress -> ifb0 egress : htb(rate=down) -> netem(delay RTT/2, slot jitter, loss)

Usage: python -m src.netem <profile>|clear|show
"""
import math
import subprocess
import sys

import config as C

DEV, IFB = "eth0", "ifb0"
MTU_BYTES = 1514


def sh(cmd: str, check: bool = True) -> str:
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"{cmd}\n{r.stderr}")
    return r.stdout


def clear() -> None:
    sh(f"tc qdisc del dev {DEV} root", check=False)
    sh(f"tc qdisc del dev {DEV} ingress", check=False)
    sh(f"ip link del {IFB}", check=False)


def offloads_off(dev: str) -> None:
    # tc must see MTU-sized packets, otherwise loss and rate apply per 64 KB chunk
    sh(f"ethtool -K {dev} tso off gso off gro off tx-udp-segmentation off", check=False)


def netem_args(n: C.Net, rate_mbit: float, loss: bool) -> str:
    one_way = n.rtt_ms / 2
    jitter = n.jitter_ms / 2  # per direction
    if C.JITTER_MODE == "ordered" and jitter > 0:
        # `slot` holds packets and releases them in bursts: delay only grows, order is kept.
        # Measured mean extra delay ≈ slot mean, so subtract it from the base delay.
        base = max(0.0, one_way - jitter)
        args = f"delay {base:.2f}ms slot distribution normal {jitter:.2f}ms {jitter * 0.75:.2f}ms"
    elif jitter > 0:
        args = f"delay {one_way:.2f}ms {jitter:.2f}ms"
    else:
        args = f"delay {one_way:.2f}ms"
    if n.reorder_pct > 0:
        args += f" reorder {n.reorder_pct}% 50%"
    if loss and n.loss_pct > 0:
        args += f" loss {n.loss_pct}%"
    # netem's queue holds packets in the delay line *and* the bottleneck buffer
    hold_ms = one_way + n.jitter_ms + C.QUEUE_MS
    limit = math.ceil(rate_mbit * 1e6 / 8 * hold_ms / 1000 / MTU_BYTES) + 16
    return f"{args} limit {limit}"


def shape(dev: str, rate_mbit: float, netem: str) -> None:
    sh(f"tc qdisc add dev {dev} root handle 1: htb default 10 r2q 1")
    sh(f"tc class add dev {dev} parent 1: classid 1:10 htb rate {rate_mbit}mbit ceil {rate_mbit}mbit quantum {MTU_BYTES}")
    sh(f"tc qdisc add dev {dev} parent 1:10 handle 10: netem {netem}")


def apply(name: str) -> C.Net:
    n = C.NETWORKS[name]
    if n.kind != "tc":
        raise NotImplementedError(f"profile kind {n.kind!r}")
    clear()
    offloads_off(DEV)
    shape(DEV, n.up_mbit, netem_args(n, n.up_mbit, loss=False))
    sh(f"ip link add {IFB} type ifb")
    sh(f"ip link set {IFB} up")
    offloads_off(IFB)
    sh(f"tc qdisc add dev {DEV} handle ffff: ingress")
    sh(f"tc filter add dev {DEV} parent ffff: matchall action mirred egress redirect dev {IFB}")
    shape(IFB, n.down_mbit, netem_args(n, n.down_mbit, loss=True))
    return n


def show() -> str:
    return sh(f"tc qdisc show dev {DEV}; tc qdisc show dev {IFB}", check=False)


if __name__ == "__main__":
    arg = sys.argv[1] if len(sys.argv) > 1 else "show"
    if arg == "clear":
        clear()
    elif arg != "show":
        apply(arg)
    print(show())
