# Home Operations

<div align="center">

<img src="https://i.imgur.com/gdvBkNE.png" align="center" width="144px" height="144px"/>

### HomeOps repo managed by k8s :wheel_of_dharma:

_... automated via [Flux](https://github.com/fluxcd/flux2), [Renovate](https://github.com/renovatebot/renovate) and [GitHub Actions](https://github.com/features/actions)_ :robot:

</div>

<div align="center">

[![Discord](https://img.shields.io/discord/673534664354430999?style=for-the-badge&label&logo=discord&logoColor=white&color=blue)](https://discord.com/invite/home-operations)&nbsp;&nbsp;
[![Talos](https://img.shields.io/endpoint?url=https%3A%2F%2Fkromgo.juno.moe%2Fbadges%2Ftalos_version%3Fformat%3Dshields&style=for-the-badge&logo=talos&logoColor=white&color=blue&label=%20)](https://www.siderolabs.com/talos-linux)&nbsp;&nbsp;
[![Kubernetes](https://img.shields.io/endpoint?url=https%3A%2F%2Fkromgo.juno.moe%2Fbadges%2Fkubernetes_version%3Fformat%3Dshields&style=for-the-badge&logo=kubernetes&logoColor=white&color=blue&label=%20)](https://kubernetes.io)&nbsp;&nbsp;
[![Flux](https://img.shields.io/endpoint?url=https%3A%2F%2Fkromgo.juno.moe%2Fbadges%2Fflux_version%3Fformat%3Dshields&style=for-the-badge&logo=flux&logoColor=white&color=blue&label=%20)](https://fluxcd.io)&nbsp;&nbsp;
[![Renovate](https://img.shields.io/github/actions/workflow/status/axeII/home-ops/renovate.yaml?branch=main&label=&logo=renovatebot&style=for-the-badge&color=blue)](https://github.com/axeII/home-ops/actions/workflows/renovate.yaml)

</div>

<div align="center">

[![Home-Internet](https://img.shields.io/endpoint?url=https%3A%2F%2Fhealthchecks.io%2Fb%2F2%2Fd7bbc17d-0348-4fbf-9db6-946c4b7d5bf0.shields&style=for-the-badge&logo=ubiquiti&logoColor=white&label=Home%20Internet)](https://github.com/axeII/home-ops/blob/main/README.md#-hardware)&nbsp;&nbsp;
[![pre-commit](https://img.shields.io/badge/pre--commit-enabled-brightgreen?logo=pre-commit&logoColor=white&style=for-the-badge)](https://github.com/pre-commit/pre-commit)&nbsp;&nbsp;
[![Alertmanager](https://img.shields.io/badge/Alertmanager-on-brightgreen?style=for-the-badge&logo=prometheus&logoColor=white)](https://grafana.com/products/cloud/)

</div>

<div align="center">

[![Age-Days](https://img.shields.io/endpoint?url=https%3A%2F%2Fkromgo.juno.moe%2Fbadges%2Fcluster_age_days%3Fformat%3Dshields&style=flat-square&label=Age)](https://github.com/home-operations/kromgo)&nbsp;&nbsp;
[![Uptime-Days](https://img.shields.io/endpoint?url=https%3A%2F%2Fkromgo.juno.moe%2Fbadges%2Fcluster_uptime_days%3Fformat%3Dshields&style=flat-square&label=Uptime)](https://github.com/home-operations/kromgo)&nbsp;&nbsp;
[![Node-Count](https://img.shields.io/endpoint?url=https%3A%2F%2Fkromgo.juno.moe%2Fbadges%2Fcluster_node_count%3Fformat%3Dshields&style=flat-square&label=Nodes)](https://github.com/home-operations/kromgo)&nbsp;&nbsp;
[![Pod-Count](https://img.shields.io/endpoint?url=https%3A%2F%2Fkromgo.juno.moe%2Fbadges%2Fcluster_pod_count%3Fformat%3Dshields&style=flat-square&label=Pods)](https://github.com/home-operations/kromgo)&nbsp;&nbsp;
[![CPU-Usage](https://img.shields.io/endpoint?url=https%3A%2F%2Fkromgo.juno.moe%2Fbadges%2Fcluster_cpu_usage%3Fformat%3Dshields&style=flat-square&label=CPU)](https://github.com/home-operations/kromgo)&nbsp;&nbsp;
[![Memory-Usage](https://img.shields.io/endpoint?url=https%3A%2F%2Fkromgo.juno.moe%2Fbadges%2Fcluster_memory_usage%3Fformat%3Dshields&style=flat-square&label=Memory)](https://github.com/home-operations/kromgo)

</div>

---

## 🤔 What is this?

A Kubernetes homelab running real services - fully managed as code, automated as possible, and open source to show everyone how to break k8s 😆.

In this repository every deployment, every network policy, and every secret lives here. Some are SOPS encrypted, others use 1password connection. Renovate opens PRs, konflate reviews them, CI validates them, and the auto-merge pipeline deploys them to the cluster via flux.

> _Side note_: Most pull requests are automated, but cilium, rook, or flux updates are very critical. Those are always manul and that way it help me to maintain cluster with more ease and I don't have to randomly jump in to fix my cluster from a disaster.

This repository has three types of PR automation. This way I try to safely automate as possible the upgrade process:
- automated
- minor updates spread over the week, at most three a day, so when something breaks I know which update did it
- critical which can be merged only by me.

It is also a reference for anyone curious about running Kubernetes at home. Whether you want to borrow a single app configuration or bootstrap your own cluster from scratch, everything you need is here.

## ⛵ Kubernetes Cluster at a glance

My setup is a three [Talos Linux](https://www.siderolabs.com/talos-linux) control-plane nodes - a minimal, immutable, API-driven Kubernetes distribution - running on Proxmox with [Rook-Ceph](https://rook.io) for distributed storage.

| Area | What's running |
| --- | --- |
| **Networking** | [Cilium](https://cilium.io) - eBPF-based CNI, kube-proxy replacement · [Gateway API](https://gateway-api.sigs.k8s.io/) - dual gateways with cert-manager TLS · [cloudflared](https://github.com/cloudflare/cloudflared) - tunnel ingress · [external-dns](https://github.com/kubernetes-sigs/external-dns) - DNS sync |
| **Storage** | [Rook-Ceph](https://rook.io) - distributed block storage · [csi-driver-nfs](https://github.com/kubernetes-csi/csi-driver-nfs) - NFS media shares · [VolSync](https://github.com/backube/volsync) + [Kopia](https://kopia.io) - PVC backup and replication |
| **Secrets** | [SOPS](https://github.com/getsops/sops) + Age - encrypted secrets in Git · [external-secrets](https://github.com/external-secrets/external-secrets) + 1Password Connect · [cert-manager](https://cert-manager.io/) - Let's Encrypt TLS |
| **GitOps** | [Flux CD](https://fluxcd.io) - GitOps operator · [Renovate](https://github.com/renovatebot/renovate) - automated updates · [Reloader](https://github.com/stakater/Reloader) - pod restart on config change · [KEDA](https://keda.sh/) - event-driven autoscaling |
| **Observability** | [Alloy](https://grafana.com/oss/alloy-opentelemetry-collector/) - ships metrics and logs to [Prometheus](https://prometheus.io) + [Loki](https://grafana.com/oss/loki/) · [Grafana](https://grafana.com/) - dashboards · [Gatus](https://gatus.io/) - health checks · [Kromgo](https://github.com/home-operations/kromgo) - badges |
| **Utilities** | [Spegel](https://github.com/spegel-org/spegel) - P2P image mirroring · [Metrics Server](https://github.com/kubernetes-sigs/metrics-server) · [Intel GPU Plugin](https://github.com/intel/intel-device-plugins-for-kubernetes) - hardware transcoding · [Dragonfly](https://www.dragonflydb.io/) - Redis-compatible cache |

### 💾 Hardware

All Kubernetes nodes are Talos Linux machines. Two are baremetal and one is a VM running on Proxmox.

| Device                         | OS Disk   | Data Disk | RAM  | Details                                   |
| ------------------------------ | --------- | --------- | ---- | ----------------------------------------- |
| **Proxmox VE**                 | NVMe      | NVMe      | 64GB | Main hypervisor                           |
| k8s-0 (VM)                     | 250GB     | 250GB     | 32GB | Talos control-plane, Intel ARC GPU        |
| k8s-1                     | eMMC 30GB | 250GB     | 32GB | Talos control-plane                       |
| k8s-2                    | 1TB SSD   | 250GB     | 32GB | Talos control-plane, e1000e driver        |
| TrueNAS SCALE (VM)             | SSD 20GB  | 40TB ZFS  | 64GB | NFS/SMB storage - 4x10TB HDD RAIDZ2       |
| Unifi UDM Pro                  | SSD 14GB  | HDD 1TB   | 4GB  | Router and security gateway               |
| Unifi Switch 16 PoE            | N/A       | N/A       | N/A  | PoE+ switch                               |
| Offsite VM                     | 60GB      | 8TB       | 8GB  | Offsite backup target                     |

## 🔧 How it stays automated

Every dependency update follows the same fully-automated path from Renovate to the cluster - no human toil for routine changes.

```mermaid
flowchart LR
    RV[Renovate<br/>opens PRs] --> CI{CI<br/>flate, yayamlls,<br/>container scan}
    RV --> KL[Konflate<br/>renders cluster diff<br/>flags cautions]
    CI --> AM[Auto-Merge<br/>one PR per run,<br/>oldest first]
    KL --> AM
    AM -->|policy passed| MG[Merge PR]
    MG --> FX[Flux<br/>applies to cluster]
    MG -->|push to main<br/>starts next run| AM
```

**Auto-merge policy** - which Renovate PRs merge without a human, by the files they change:

| Area | Patch / digest | Minor | Major |
| --- | --- | --- | --- |
| Cluster (`kubernetes/**`), konflate must call the diff routine | 2 days | 3 days, max 3 a day | Manual |
| VM docker compose (`vm/**`) | 2 days | 3 days, max 3 a day | Manual |
| Workstation and CI tools (`mise.toml` only) | 1 day | 1 day | Manual |
| GitHub Actions (`.github/**` only) | 2 days | 2 days | 2 days (action pins only) |
| Cilium, Flux, Dragonfly | 2 days | Manual | Manual |
| Talos, Rook-Ceph, Minecraft version | Manual | Manual | Manual |

- **Quiet window**: all of Sunday (Talos upgrade window) and 23:00–02:00 Europe/Paris (backups).
- **One at a time**: each run merges one PR after `main` has been still for 10 minutes, so Flux reconciles each change on its own.
- **Konflate** renders the full cluster diff for each PR. A cluster PR merges only when the diff changes nothing but image tags and chart versions.
- Anything left for a human gets the `needs-review` label. Full rules: [docs/auto-merge.md](docs/auto-merge.md).

## 📂 Repo layout

```sh
📁 kubernetes      # Cluster defined as code
├─📁 flux          # Flux configuration - meta repos, cluster kustomization
├─📁 apps          # Applications grouped by namespace
└─📁 components    # Reusable Kustomize components (common labels, volsync, keda)

📁 talos           # Talos Linux node configuration, patches, and secrets
📁 scripts         # Bootstrap, backup, and validation helpers
📁 bootstrap       # Core-operator Helmfile for initial cluster bootstrapping
```

## 📱 Applications

### Media

| App | Description |
| --- | ----------- |
| [Jellyfin](https://jellyfin.org) | Media server and streaming |
| [Sonarr](https://sonarr.tv) | TV show collection manager |
| [Radarr](https://radarr.video) | Movie collection manager |
| [Prowlarr](https://prowlarr.com) | Torrent/usenet indexer manager |
| [Sabnzbd](https://sabnzbd.org) | Usenet downloader |
| [Recyclarr](https://recyclarr.dev) | Syncs TRaSH Guides profiles |
| [FlareSolverr](https://github.com/FlareSolverr/FlareSolverr) | Cloudflare anti-bot bypass |
| [Seerr](https://github.com/seerr-team/seerr) | Media request management |
| [Komga](https://komga.org) | Comic/manga/ebook library |
| [Kapowarr](https://github.com/Casvt/Kapowarr) | Comic book collection manager |
| [Suwayomi](https://github.com/Suwayomi/Suwayomi-Server) | Manga and manhwa downloader feeding Komga |
| [Bazarr](https://www.bazarr.media) | Subtitle downloader for Sonarr and Radarr |

### Home & Productivity

| App | Description |
| --- | ----------- |
| [Home Assistant](https://www.home-assistant.io) | Home automation platform |
| [Glance](https://github.com/glanceapp/glance) | Personal dashboard |
| [Karakeep](https://github.com/karakeep-app/karakeep) | Bookmark manager |
| [Paperless-ngx](https://github.com/paperless-ngx/paperless-ngx) | Document management with OCR |
| [Docmost](https://docmost.com) | Collaborative wiki and notes |
| [AFFiNE](https://affine.pro) | Knowledge base workspace |
| [Atuin](https://atuin.sh) | Shell history sync server |

### Infrastructure & Networking

| App | Description |
| --- | ----------- |
| [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/) | Secure external ingress |
| [Echo Server](https://hub.docker.com/r/mendhak/http-https-echo) | Ingress/connectivity testing |
| [Proxmox](https://www.proxmox.com/en/) | Reverse proxy to hypervisor |
| [TrueNAS](https://www.truenas.com) | Reverse proxy to storage |
| [Minecraft](https://www.minecraft.net/) | Game server |

## 🚀 Self-host your own

This repo is a living reference - borrow what you like, ignore what you don't. Here is how to go from zero to your own cluster.

### Prerequisites

- **A domain** with DNS managed by a provider external-dns supports (Cloudflare, Route53, etc.).
- **A secrets backend** - this repo uses 1Password Connect + external-secrets, but anything with an external-secrets provider works.
- **An Age key** for SOPS-encrypted secrets (`age-keygen`).
- **Workstation tooling**: install [mise](https://mise.jdx.dev), then run `mise install`. `mise.toml` pins every tool the repo needs (`talosctl`, `flux`, `just`, `helmfile`, `topf`, `sops`, `kubectl`, `flate`, `yayamlls`, and others) and CI installs from the same file.
- **Git workflow**: plain git with one worktree per change. `just worktree <branch>` creates `../home-ops-<branch>` from `origin/main` and, inside [herdr](https://herdr.dev), opens it as its own workspace with Claude Code already running. Worktrees read `kubeconfig`, `age.key` and `talosconfig` from the main checkout, so those files live in one place.
- **Nodes**: at least one Talos-capable machine (bare metal, Proxmox VM, or any hypervisor). Three control-plane nodes are recommended.

### What to swap when forking

This repo is opinionated and personal. These are the hardcoded values you will need to change:

| Find | Replace with |
| --- | --- |
| `juno.moe` (Cloudflare zone) | Your domain |
| `EU` (WAF country filter) | Your country |
| `192.168.69.x` (node IPs) | Your subnet |
| 1Password Connect references | Your secret backend |
| Proxmox / TrueNAS backends | Your hypervisor and NAS |
| `external.juno.moe` (tunnel hostname) | Your tunnel endpoint |
| `kromgo.juno.moe`, `konflate.juno.moe` | Your monitoring hosts |

### Bootstrap path

Once you have edited `talos/topf.yaml` and `talos/patches/` to match your hardware, follow these steps:

```sh
just bootstrap-age-key    # Generate SOPS Age key (age.key)
just bootstrap-talos      # Apply Talos config, bootstrap cluster, fetch kubeconfig
just bootstrap-apps       # Deploy core operators (Cilium, cert-manager, Flux) via Helmfile
```

At this point Flux takes over and reconciles everything under `kubernetes/` into the cluster.

### Reference material

- [onedr0p/cluster-template](https://github.com/onedr0p/cluster-template) - a friendlier fork target and step-by-step guide.
- [kubesearch.dev](https://kubesearch.dev) - search homelab Kubernetes configs for app-level examples.
- [k8s-at-home](https://k8s-at-home.com) - community hub for running Kubernetes at home.

## 💬 Community

This project is part of the [home operations](https://discord.com/invite/home-operations) community (previously k8s-at-home). Join us on Discord for discussion, help, and inspiration.

Feel free to check out my blog at [axell.dev](https://axell.dev) - also [open source](https://github.com/axeII/axell.dev) - which includes a [hardware walkthrough](https://axell.dev/favorite/my-home-lab/) covering what worked and what didn't.

## 🔏 License

See [LICENCE](./LICENCE).
