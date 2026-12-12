"""Prepare a fresh, private subscription provider before each collection."""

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
POOL = Path("/run/crawl-laptops-mihomo")
TYPES = {"ss", "ssr", "trojan", "vmess", "vless", "hysteria", "hysteria2", "tuic", "anytls"}


def select_nodes(nodes):
    distinct = {}
    for node in nodes:
        if (node.get("type") not in TYPES or not node.get("server") or not node.get("name")
                or node.get("dialer-proxy")):
            continue
        distinct.setdefault((node["server"], str(node.get("port"))), node)
    ordered = sorted(distinct.values(), key=lambda n: hashlib.sha256(str(n["name"]).encode()).digest())
    if len(ordered) < 2:
        raise ValueError("not enough distinct subscription nodes")
    return [dict(n, name=f"route{i}") for i, n in enumerate(ordered[:48], 1)]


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
            nodes = select_nodes(parse_nodes(urls, excluded))
        (POOL / "provider.yaml").write_text(json.dumps({"proxies": nodes}, ensure_ascii=False))
        (POOL / "config.yaml").write_text(json.dumps(config()))
    except Exception as error:
        raise SystemExit("subscription preparation failed: " + type(error).__name__) from None
    print("private subscription routes", len(nodes))


if __name__ == "__main__":
    main()
