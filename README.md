# mediaserver

Docker Compose stack for a self-hosted home media server running on a Synology DS920+ NAS.

## Stack

| Service | Port | Role |
|---|---|---|
| [Jellyfin](https://jellyfin.org) | 8096 | Media server (streaming + Intel QSV hardware transcoding) |
| [qBittorrent](https://www.qbittorrent.org) | 8080 / 6881 | Torrent client |
| [Radarr](https://radarr.video) | 7878 | Movie automation |
| [Sonarr](https://sonarr.tv) | 8989 | TV series & anime automation |
| [Jackett](https://github.com/Jackett/Jackett) | 9117 | Torrent indexer aggregator |
| [FlareSolverr](https://github.com/FlareSolverr/FlareSolverr) | 8191 | Cloudflare bypass proxy for Jackett |
| [ChinesesubFinder](https://github.com/allanpk716/ChineseSubFinder) | 19035 | Automatic Chinese subtitle downloader |
| [PeerBanHelper](https://github.com/Ghost-chu/PeerBanHelper) | 9898 | Peer filtering / ban for qBittorrent |

## Requirements

- Synology DSM 7.x with Container Manager installed
- Docker network `nas-resource` created beforehand:
  ```bash
  docker network create nas-resource
  ```
- Media volumes mounted at `/volume4/Media/` and `/volume4/Download/`

## Quick Start

```bash
git clone <repo-url>
cd mediaserver
docker compose up -d
```

## Directory Layout on NAS

```
/volume1/docker/mediaserver/   # config & app data (this repo)
/volume4/Media/
  movies/
  series/
  anime/
/volume4/Download/             # torrent download directory
```

## Hardware

Tested on Synology DS920+ (Intel Celeron J4125, 20 GB RAM). Jellyfin is configured for Intel Quick Sync Video (QSV) hardware transcoding via `/dev/dri`.

## License

[MIT](LICENSE)
