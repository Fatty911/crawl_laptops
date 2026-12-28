"""Prepare a fresh, private subscription provider before each collection."""

from collections import Counter
import contextlib
import hashlib
import json
import os
from pathlib import Path

from scripts.setup_proxy_runtime import parse_nodes, parse_proxy_secret

MIXED_PORT = 27890
CONTROLLER = "127.0.0.1:29090"
UNIT = "crawl-laptops-mihomo.service"
PROVIDER = "crawler-nodes"
WINDOW = Path("/var/lib/crawl-laptops/pool-window.json")
POOL_SIZE = 48
POOL = Path("/run/crawl-laptops-mihomo")
TYPES = {"ss", "ssr", "trojan", "vmess", "vless", "hysteria", "hysteria2", "tuic", "anytls"}


def select_nodes(nodes, window=0):
    """Rotate over distinct endpoints, retaining the original first selection."""
    if type(window) is not int or window < 0:
        raise ValueError("invalid pool window")
    distinct = {}
    for node in nodes:
        if (node.get("type") not in TYPES or not node.get("server") or not node.get("name")
                or node.get("dialer-proxy")):
            continue
        distinct.setdefault((node["server"], str(node.get("port"))), node)
    ordered = sorted(distinct.values(), key=lambda n: hashlib.sha256(str(n["name"]).encode()).digest())
    if len(ordered) < 2:
        raise ValueError("not enough distinct subscription nodes")
    groups = (len(ordered) + POOL_SIZE - 1) // POOL_SIZE
    if window >= groups and groups > 1:
        # A second pass with the same partitions can strand one healthy
        # endpoint in each group. Cluster by transport on the next pass.
        counts = Counter(node["type"] for node in ordered)
        ordered.sort(key=lambda node: (-counts[node["type"]], node["type"]))
    start = (window % groups) * POOL_SIZE
    selected = ordered[start:start + POOL_SIZE]
    if len(selected) == 1:
        # A single leftover endpoint cannot satisfy the two-live-route rule.
        selected += ordered[:POOL_SIZE - 1]
    return [dict(n, name=f"route{i}") for i, n in enumerate(selected, 1)]


def config():
    return {
        "mixed-port": MIXED_PORT, "allow-lan": False, "bind-address": "127.0.0.1",
        "external-controller": CONTROLLER, "mode": "rule", "log-level": "silent",
        "rules": ["MATCH,CRAWL"],
        "proxy-groups": [{"name": "CRAWL", "type": "load-balance", "strategy": "round-robin",
                          "empty-fallback": "REJECT", "use": [PROVIDER]}],
        "proxy-providers": {PROVIDER: {
            "type": "file", "path": "./provider.yaml",
            "health-check": {"enable": True, "url": "https://www.gstatic.com/generate_204",
                             "interval": 300, "timeout": 5000, "lazy": False}}},
    }


def main():
    # The subscription parser normally prints diagnostics for interactive use.
    # Do not log addresses, node names or parse errors containing upstream input.
    try:
        raw = (Path(os.environ["CREDENTIALS_DIRECTORY"]) / "subscriptions").read_text()
        with open(os.devnull, "w") as sink, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            urls, excluded = parse_proxy_secret(raw)
            if not urls or not all(u.startswith("https://") for u in urls):
                raise ValueError("missing secure subscription")
            window = json.loads(WINDOW.read_bytes()) if WINDOW.exists() else 0
            nodes = select_nodes(parse_nodes(urls, excluded), window)
        (POOL / "provider.yaml").write_text(json.dumps({"proxies": nodes}, ensure_ascii=False))
        (POOL / "config.yaml").write_text(json.dumps(config()))
    except Exception as error:
        raise SystemExit("subscription preparation failed: " + type(error).__name__) from None
    print("private subscription routes", len(nodes), "window", window)


if __name__ == "__main__":
    main()
