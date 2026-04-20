# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Host Environment

- **Hardware**: Synology DS920+ NAS, Intel Celeron J4125 (4-core), 20 GB RAM (upgraded)
- **DSM**: Synology DSM 7.x
- **Container Manager**: Docker Compose v2 (via Synology Container Manager)
- **Config root on NAS**: `/volume1/docker/mediaserver/`
- **Media library root**: `/volume4/Media/` (subdirs: `movies`, `series`, `anime`)
- **Download root**: `/volume4/Download/`

## Docker Compose Operations

All commands run from the repository root where `docker-compose.yml` lives.

```bash
# Start all services
docker compose up -d

# Stop all services
docker compose down

# Restart a single service
docker compose restart <service>

# Pull latest images and recreate containers
docker compose pull && docker compose up -d

# View logs for a service
docker compose logs -f <service>
```

## Network

All containers share the external Docker bridge network `nas-resource`. This network must exist before starting the stack:

```bash
docker network create nas-resource
```

Containers communicate with each other by their `container_name` as hostname (e.g., `http://qbittorrent:8080` from within Sonarr/Radarr).

## Service Map

| Service | Port | Purpose |
|---|---|---|
| Jellyfin | 8096 | Media server with hardware transcoding |
| qBittorrent | 8080 / 6881 | Torrent client |
| Radarr | 7878 | Movie automation |
| Sonarr | 8989 | TV series & anime automation |
| Jackett | 9117 | Torrent indexer aggregator |
| FlareSolverr | 8191 | Cloudflare CAPTCHA bypass proxy for Jackett |
| ChinesesubFinder | 19035 | Automatic Chinese subtitle downloader |
| PeerBanHelper | 9898 | Peer filtering / ban helper for qBittorrent |

## Key Configuration Details

### User / Permissions

All linuxserver.io-based containers run as `PUID=1026` / `PGID=101` / `TZ=Asia/Shanghai`. The `johngong/qbittorrent` image uses `UID`/`GID` instead of `PUID`/`PGID`. Follow the same convention for new services.

### Hardware Transcoding (Jellyfin)

Jellyfin is granted access to Intel Quick Sync Video (QSV) via:

```yaml
devices:
  - /dev/dri:/dev/dri
group_add:
  - 937   # render group for Intel GPU on DSM
```

The J4125 supports H.264/HEVC hardware decode. Enable QSV in Jellyfin → Dashboard → Playback → Transcoding. No `mem_limit` is set on Jellyfin to avoid throttling transcoding workloads.

### FlareSolverr ↔ Jackett Integration

FlareSolverr bypasses Cloudflare-protected tracker sites. In Jackett, set the FlareSolverr URL to `http://flaresolverr:8191`. FlareSolverr itself routes outbound traffic through the proxy at `PROXY_URL=http://192.168.71.190:7890`.

### qBittorrent Tracker Auto-Update

The `johngong/qbittorrent` image auto-updates trackers from the ngosang trackerlist (`QB_TRACKERS_UPDATE_AUTO=true`). Downloads land in `/volume4/Download/` with chown applied on startup.

### PeerBanHelper

Uses `stop_grace_period: 30s` to flush ban lists cleanly before shutdown. Integrates with qBittorrent via the internal `nas-resource` network.

## Memory Limits Reference

| Service | mem_limit | mem_reservation |
|---|---|---|
| qBittorrent | 4096 MB | 512 MB |
| PeerBanHelper | 1024 MB | 512 MB |
| ChinesesubFinder | 1024 MB | 256 MB |
| FlareSolverr | 1024 MB | 256 MB |
| Radarr | 1024 MB | 256 MB |
| Sonarr | 1024 MB | 256 MB |
| Jackett | 512 MB | 128 MB |
| Jellyfin | *(no limit)* | — |

## Adding a New Service

1. Add a block to `docker-compose.yml` following the existing pattern.
2. Use `PUID=1026` / `PGID=101` / `TZ=Asia/Shanghai` for linuxserver.io images.
3. Mount config under `/volume1/docker/mediaserver/<service>/`.
4. Set `restart: unless-stopped`.
5. The `nas-resource` network is the Compose-file default — no explicit `networks:` key needed per service.
