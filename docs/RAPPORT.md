# Rapport Technique — Projet 2 : FleetCI (CI/CD pour une flotte Edge)

## 1. Architecture Edge–Cloud et Déploiement automatisé
- **Topologie** : 1 nœud Cloud (`vm-cloud`) hébergeant le contrôleur Canary/State Server (`:9000`), Prometheus (`:9090`) et Grafana (`:3000`) ; 3 nœuds Edge (`vm-edge-1` Canary `amd64`, `vm-edge-2` Fleet `amd64`, `vm-edge-3` Fleet `arm64`).
- **Pipeline CI (GitHub Actions)** : tests unitaires + budget temps `p99 < 10 ms` -> build multi-architecture (`linux/amd64`, `linux/arm64`) sur image `distroless` (~10 Mo) -> génération SBOM (`syft`) -> scan vulnérabilités et secrets (`trivy`) -> signature cryptographique (`cosign`).
- **CD & Réconciliation** : agents Pull sur les nœuds Edge interrogeant l'état désiré avec identité par nœud (`X-Node-ID` + `X-Node-Token`), vérifiant `cosign verify` avant exécution, et effectuant une bascule Blue/Green locale via Nginx (`8081` <-> `8082`).
- **Observabilité & Traçabilité** : métriques Prometheus (`/metrics` applicatif + `:9105` agent + cAdvisor + node_exporter), logs JSON structurés avec `X-Request-ID` côté application, et journal d'incidents horodaté (`fleetci-events.jsonl`).

## 2. Modèle de menace (STRIDE)
| Menace | Impact | Contre-mesure implémentée | Preuve / Vérification |
| :--- | :--- | :--- | :--- |
| Usurpation d'un nœud Edge (Spoofing) | Un nœud non autorisé ou `fleet` accède à l'état `canary` | Identité par nœud (`X-Node-ID`, `X-Node-Token`, liaison de groupe) sur le Control Plane | Rejet HTTP `401`/`403` + événement `node_auth_failed` / `node_group_forbidden` |
| Image registry compromise (Tampering) | Exécution de code malveillant sur la flotte | Signature `cosign` en CI + `cosign verify` obligatoire côté Edge | Compteur `fleetci_agent_signature_failures_total` |
| Secrets dans les layers (Disclosure) | Fuite de tokens d'API via le registry | Scan `trivy --scanners secret` bloquant + montage runtime `/etc/fleetci/secrets/api_key` | Zéro secret dans le `Dockerfile` |
| Escalade de privilèges (Elevation) | Compromission de l'hôte Edge | `USER 65532` (non-root), `--read-only`, `--cap-drop=ALL`, quotas CPU/RAM | Inspect Docker sur les nœuds Edge |
| Coupure / saturation WAN (DoS) | Flotte bloquée ou bande passante saturée | Images `distroless` (~10 Mo), boucle Pull de réconciliation, conservation cache `v1` | Reprise automatique `vm-edge-3` + rollback à 0 octet |

## 3. Protocole expérimental et Données brutes
- **Matériel** : 4 VMs VMware Ubuntu 24.04 LTS (`vm-cloud` 2 vCPU / 2 Go RAM ; `vm-edge-*` 1 vCPU / 1 Go RAM).
- **Contraintes réseau** : limitation WAN `5 Mbit/s`, délai `50 ms ± 10 ms`, perte `0.5%` via `tc netem`.
- **Charge** : `k6` (`10 VUs`, 3 minutes, export brut dans `results_raw.csv`).
- **Seuils SLO Canary** : `p99 <= 150 ms`, taux d'erreur `<= 2%`, mémoire `WSS <= 80 MiB`, fenêtre d'observation `45 s`.

## 4. Résultats chiffrés (Percentiles & Intervalles de confiance 95 % sur 3 exécutions)
| Indicateur | Régime nominal (`v1`) | Incident (`v2-bad` + Rollback) | Promotion (`v1.1` + Réconciliation) |
| :--- | :---: | :---: | :---: |
| `commit -> déploiement` | — | — | *(à compléter avec vos runs)* |
| `taux de succès` | — | Canary : — / Fleet : — | — |
| `indisponibilité / nœud` | — | — | — |
| `temps de rollback` | — | — | — |
| `octets téléchargés` | — | `0 octet` au rollback (cache local) | — |
| `p50 / p95 / p99` (IC 95%) | — | — | — |

## 5. Limites et Risques résiduels
1. **Émulation `arm64` via QEMU `binfmt_misc`** sur hôte VMware `amd64` : valide la résolution multi-arch du manifeste OCI mais introduit un surcoût CPU d'émulation absent sur matériel ARM natif (Raspberry Pi).
2. **Control Plane HTTP avec tokens par nœud mais sans chiffrement TLS/mTLS** dans cette configuration de labo : l'identité et l'autorisation de groupe sont vérifiées par jeton (`X-Node-ID` / `X-Node-Token`), mais le transport reste en HTTP clair (à encapsuler dans mTLS ou WireGuard en production).
3. **Politique de rétention d'images** : le cache Docker local conserve `v1` pour garantir un rollback à 0 octet, ce qui impose une purge périodique (`N-2`) sur les nœuds Edge à faible stockage.
