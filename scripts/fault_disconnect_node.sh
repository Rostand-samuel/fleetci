#!/usr/bin/env bash
set -euo pipefail

# Run on an Edge node (e.g., vm-edge-3) to cut/restore connectivity to vm-cloud
ACTION=${1:-cut} # cut | restore
CLOUD_IP=${2:-192.168.56.10}

if [ "$ACTION" = "cut" ]; then
  sudo iptables -C OUTPUT -d "$CLOUD_IP" -j DROP 2>/dev/null || sudo iptables -I OUTPUT 1 -d "$CLOUD_IP" -j DROP
  sudo iptables -C INPUT  -s "$CLOUD_IP" -j DROP 2>/dev/null || sudo iptables -I INPUT 1 -s "$CLOUD_IP" -j DROP
  echo "Node DISCONNECTED from control plane ($CLOUD_IP)"
elif [ "$ACTION" = "restore" ]; then
  while sudo iptables -C OUTPUT -d "$CLOUD_IP" -j DROP 2>/dev/null; do
    sudo iptables -D OUTPUT -d "$CLOUD_IP" -j DROP
  done
  while sudo iptables -C INPUT -s "$CLOUD_IP" -j DROP 2>/dev/null; do
    sudo iptables -D INPUT -s "$CLOUD_IP" -j DROP
  done
  echo "Node RECONNECTED -> agent will reconcile automatically"
else
  echo "Usage: $0 {cut|restore} [CLOUD_IP]" >&2
  exit 1
fi
