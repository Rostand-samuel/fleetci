# FleetCI — CI/CD pour une flotte Edge (Projet 2)

Chaîne CI/CD multi-architecture (`amd64` / `arm64`), déploiement Canary automatisé avec rollback sur violation de SLO (`p99`, erreurs, mémoire) et réconciliation des nœuds Edge après déconnexion.

## Arborescence
- `app/` : Microservice Go (`distroless` ~10 Mo) avec `/process`, `/healthz`, `/metrics` et tests unitaires + budget temps `p99`.
- `.github/workflows/ci.yml` : Tests -> Buildx `amd64/arm64` -> SBOM (`syft`) -> Scan vulnérabilités/secrets (`trivy`) -> Signature (`cosign`).
- `deploy/edge-agent/` : Agent Pull de réconciliation, vérification `cosign`, montage secret externe et bascule Nginx zéro-downtime.
- `deploy/controller/` : Control Plane d'état désiré + orchestrateur Canary / Rollback Prometheus.
- `infra/ansible/` : Déploiement complet depuis des VMs Ubuntu vierges.
- `observability/` : Dashboard Grafana (6 indicateurs Slide 7).
- `scripts/` : Charge `k6`, perturbations `tc netem` / `iptables`, et analyse statistique.

## Guide de redéploiement rapide (VMware ou IP fournies en démo live)

### 1. Préparer les clés Cosign (une seule fois)
```bash
cosign generate-key-pair
mv cosign.pub infra/ansible/files/cosign.pub
# Ajouter cosign.key -> GitHub Secret COSIGN_PRIVATE_KEY (+ COSIGN_PASSWORD)
```

### 2. Configurer les IP cibles
Éditez `infra/ansible/inventory.ini` avec les IP de vos 4 VMs (`vm-cloud`, `vm-edge-1`, `vm-edge-2`, `vm-edge-3`) et vérifiez le nom de l'interface réseau (`ens33` sous VMware ou `eth0`).

### 3. Déployer toute l'infrastructure depuis zéro
```bash
ansible-playbook -i infra/ansible/inventory.ini infra/ansible/site.yml
```
- Grafana : `http://<IP_CLOUD>:3000` (`admin` / `admin`) -> importer `observability/grafana-fleetci-dashboard.json`.
- Prometheus : `http://<IP_CLOUD>:9090`.

### 4. Scénario de démonstration en 5 étapes
```bash
# Terminal 1 : lancer la charge continue k6 (penser à adapter les IP dans scripts/load_k6.js)
k6 run --out csv=results_raw.csv scripts/load_k6.js

# Terminal 2 (sur vm-cloud) :
# 01 Déployer v1 stable sur toute la flotte
python3 /opt/fleetci/controller/controller.py rollout \
  --version v1.0.0 --image ghcr.io/<USER>/<REPO>/edge-app@sha256:<DIGEST_V1>

# Couper vm-edge-3 pour tester le mode déconnecté (lancé sur vm-edge-3)
sudo bash scripts/fault_disconnect_node.sh cut <IP_CLOUD>

# 02-04 Introduire v2-bad -> Détection p99 -> Arrêt rollout & Rollback auto
python3 /opt/fleetci/controller/controller.py rollout \
  --version v2.0.0-bad --image ghcr.io/<USER>/<REPO>/edge-app@sha256:<DIGEST_V2> \
  --fault-mode latency --observe 45 --p99-max 0.15

# 05 Réconciliation : promouvoir v1.1.0 puis reconnecter vm-edge-3
python3 /opt/fleetci/controller/controller.py rollout \
  --version v1.1.0 --image ghcr.io/<USER>/<REPO>/edge-app@sha256:<DIGEST_V1_1>
# Sur vm-edge-3 :
sudo bash scripts/fault_disconnect_node.sh restore <IP_CLOUD>
```

### 5. Analyser les mesures brutes
```bash
python3 scripts/analyze_results.py results_raw.csv /var/log/fleetci-events.jsonl
```
