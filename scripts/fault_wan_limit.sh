#!/usr/bin/env bash
set -euo pipefail

# Usage: sudo ./fault_wan_limit.sh ens33 5mbit 50ms
# Reset: sudo tc qdisc del dev ens33 root
IFACE=${1:-ens33}
RATE=${2:-5mbit}
DELAY=${3:-50ms}

sudo tc qdisc del dev "$IFACE" root 2>/dev/null || true
sudo tc qdisc add dev "$IFACE" root handle 1: tbf rate "$RATE" burst 32kbit latency 400ms
sudo tc qdisc add dev "$IFACE" parent 1:1 handle 10: netem delay "$DELAY" 10ms loss 0.5%
echo "WAN constraint applied on $IFACE: rate=$RATE delay=$DELAY"
