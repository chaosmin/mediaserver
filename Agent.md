# Agent.md

面向 AI Agent / 运维者的媒体栈指南。本文件描述 NAS 上的**真实部署状态**，动手前请先读完。

## 主机环境

| 项目 | 值 |
|---|---|
| 硬件 | Synology DS920+（Intel Celeron J4125，4 核，20 GB RAM） |
| 系统 | Synology DSM 7.4.x |
| 容器 | Container Manager（Docker Compose v2） |
| 登录 | `ssh minchao@192.168.71.39` |
| 配置仓库 | `/volume1/docker/mediaserver/`（本目录即 git 仓库） |
| 媒体库根 | `/volume4/Media/`（`movies` / `series` / `anime`） |
| 下载目录 | `/volume4/Download/` |

> **权限提醒**：SSH 用户 `minchao` 属于 `administrators`，但**没有 docker 权限**，`sudo` 也需要密码。因此不要指望从 SSH 直接 `docker ps`；排查请走服务自身的 HTTP API、配置文件与日志。

## 服务清单

| 服务 | 容器名 | 端口 | 作用 |
|---|---|---|---|
| Jellyfin | `jellyfin` | 8096 | 媒体服务器（Intel QSV 硬解硬转） |
| qBittorrent | `qbittorrent` | 8080 / 6881 | 下载器，WebUI 在 8080 |
| Radarr | `radarr` | 7878 | 电影自动化 |
| Sonarr | `sonarr` | 8989 | 剧集 / 动画自动化 |
| Jackett | `jackett` | 9117 | 索引器聚合 |
| FlareSolverr | `flaresolverr` | 8191 | 为 Jackett 绕过 Cloudflare |
| PeerBanHelper | `peerbanhelper` | 9898 | qBittorrent 对端过滤 |

## 网络

所有容器共用外部 bridge 网络 `nas-resource`，启动前必须已存在：

```bash
docker network create nas-resource
```

容器之间用 `container_name` 互访，例如 Sonarr 的下载客户端地址填 `http://qbittorrent:8080`。

## 代理架构

NAS 上运行 mihomo，`mixed-port` 监听 **7890**（同时支持 HTTP 与 SOCKS5）。

- 宿主机 / 局域网：`http://192.168.71.39:7890`
- 容器内：`http://172.18.0.1:7890`（docker bridge 网关）

Jellyfin、qBittorrent、FlareSolverr 通过 `HTTP_PROXY` / `HTTPS_PROXY` 环境变量走代理。

### qBittorrent 的代理必须分项配置

qBittorrent 5.x 的代理开关是分项的，**绝不能整块开启**：

| 配置项 | 值 | 说明 |
|---|---|---|
| `Proxy\Profiles\BitTorrent` | `false` | **必须关闭**。HTTP 代理无法承载 BT peer 连接与 DHT(UDP)，开启会导致 `firewalled`、DHT 节点归零、下载速度归零 |
| `Session\ProxyPeerConnections` | `false` | 同上，peer 连接必须直连 |
| `Proxy\Profiles\RSS` | `true` | 动漫花园（`share.dmhy.org`）等 RSS 需要代理，保持开启 |
| `Proxy\Profiles\Misc` | `true` | 搜索等杂项走代理 |

> **历史故障**：曾把 BT 与 peer 连接一并指向 HTTP 代理，导致 287 个种子全部停滞、状态长期 `firewalled`。修正为 BT 直连、RSS 走代理后恢复 `connected`，DHT 节点回到 250+。

## 端口

qBittorrent 的监听端口**必须**是 `6881`，与 compose 中 `6881:6881/tcp` 和 `6881:6881/udp` 的映射一致。

改 WebUI 里的监听端口而不改映射 → 入站不通 → 显示 `firewalled`。路由器侧目前靠 UPnP 自动映射；建议额外为 6881 做静态端口转发，比 UPnP 稳定。

## 用户与权限

- linuxserver.io 系列镜像：`PUID=1026` / `PGID=101` / `TZ=Asia/Shanghai`
- `johngong/qbittorrent` 镜像：用 `UID` / `GID`（**不是** PUID/PGID）

### docker 权限

`/var/run/docker.sock` 是 `root:root 660`，SSH 用户 `minchao` 默认无法操作 docker。已通过 `/etc/sudoers.d/10-docker-minchao` 授予定向免密权限：

```
minchao ALL=(root) NOPASSWD: /usr/local/bin/docker
```

调用时**必须用绝对路径**，写 `sudo docker ps` 会因 PATH 解析不到而要求密码：`sudo -n /usr/local/bin/docker ps`。

注意 docker 权限实际等价于 root（可 `--privileged` 挂载宿主根目录），属于受信任账号才可授予。

## 硬件转码

Jellyfin 通过 `/dev/dri` 加 `group_add: ["937"]`（DSM 的 render 组）使用 Intel QSV，J4125 支持 H.264 / HEVC 硬解。

转码时 `ffmpeg` 会吃满一个核心（`ps` 里可见 100% CPU），属正常现象，不要误判为故障。

## 镜像拉取与网络（重要）

`ghcr.io` 与 `lscr.io` 从本机直连极慢（实测 3–100 KB/s），而 NAS 上 docker daemon 的 `registry-mirrors` **只对 Docker Hub 生效**，对 ghcr.io 无效。

可用替代：**`ghcr.nju.edu.cn`**（南京大学镜像），实测 8–17 MB/s，且返回的 manifest digest 与官方一致，可确认为同一镜像。`ghcr.m.daocloud.io` 会因白名单拒绝拉取，不可用。

但 docker daemon 从该镜像拉取时，个别较大 blob 会反复 `Retrying` 卡住（HTTP/2 层不稳定，curl 无此问题）。可靠做法是绕开 daemon 的 registry 客户端，用 curl 取 blob 后手工组装并 `docker load`：

```bash
# 1) 取 amd64 manifest 与 config，列出各层 digest/size
# 2) 逐层 curl 下载 blob 并解压为 layer.tar
# 3) 生成 docker load 用的 manifest.json：
#    [{"Config":"<config_hex>.json","RepoTags":["<目标镜像名>"],"Layers":["L00/layer.tar",...]}]
# 4) tar -cf - manifest.json <config>.json */layer.tar | docker load
```

解压层后，`Config` 与 `Layers` 路径都用相对路径；layer 数量必须等于 config 中 `rootfs.diff_ids` 的数量，否则 load 会失败。

## 目录挂载

| 容器 | 宿主路径 | 容器路径 |
|---|---|---|
| radarr | `/volume4/Download` | `/Downloads` |
| | `/volume4/Media/movies` | `/movies` |
| sonarr | `/volume4/Download` | `/Downloads` |
| | `/volume4/Media/series` | `/data/series` |
| | `/volume4/Media/anime` | `/data/anime` |
| jellyfin | `/volume4/Media` | `/data` |
| jackett | `/volume4/Download` | `/Downloads` |

> **已知限制（硬链接）**：`/Downloads` 与媒体库在容器内是**不同的挂载点**，因此 Sonarr/Radarr 导入时只能**复制**文件，会额外占用一倍空间。若想启用硬链接，需要把 `/volume4` 作为单一挂载点挂进去（例如 `- /volume4:/volume4`），再统一使用同一前缀路径。

## 内存限制

| 服务 | mem_limit | mem_reservation |
|---|---|---|
| Radarr | 1024 MB | 256 MB |
| Sonarr | 1024 MB | 256 MB |
| Jackett | 512 MB | 128 MB |
| FlareSolverr | 1024 MB | 256 MB |
| PeerBanHelper | 1024 MB | 512 MB |
| qBittorrent | 无 | 无 |
| Jellyfin | 无（避免限制削峰影响转码） | — |

## 常用操作

所有命令在 `/volume1/docker/mediaserver/` 下执行（需 docker 权限，建议在 DSM 任务计划或 Container Manager 里跑）：

```bash
docker compose ps                             # 查看状态
docker compose up -d                          # 启动全部
docker compose restart sonarr                 # 重启单个服务
docker compose logs -f sonarr                 # 跟随日志
docker compose pull && docker compose up -d   # 拉取新镜像并重建
```

改完 `docker-compose.yml` **必须** `docker compose up -d` 才生效，`restart` 不会应用新的挂载或端口。

## 恶意种子防护

公共索引器会投递伪装成剧集的 `.exe` / `.scr`（常冒用 `CAKES`、`MeGusta`、`FLUX` 等发布组名义），实际是 1–2 GB 的 Windows 加载器。Sonarr/Radarr 在**抓取阶段看不到种子内的文件名**，只看标题、大小和索引器属性，所以拦截点必须放在下载器和导入阶段。

已配置三层，各自覆盖不同缺口：

| 层 | 位置 | 作用 | 局限 |
|---|---|---|---|
| 1 | qBittorrent `Excluded file names` | 命中扩展名的文件标记为「不下载」，**不落盘、不耗带宽** | 只对**新添加**的种子生效；若种子里只有可执行文件，会 0 字节瞬间"完成"，在队列里留下卡死项 |
| 2 | Sonarr/Radarr 每个索引器的 `Fail Downloads` | 导入被拒时自动失败 + 拉黑 + 从客户端删除 | 只对 Sonarr **能看见的文件**生效；被第 1 层拦掉后没有文件，它不会触发 |
| 3 | 自定义格式 `Executable Release`（-10000 分） | 发布标题里带可执行扩展名的，抓取前直接拒绝 | 标题通常不含扩展名，只覆盖一部分 |

第 1 层存于 `qBittorrent.conf` 的 `Session\ExcludedFileNames`（每行一个通配符，匹配**不区分大小写**），当前覆盖 21 种扩展名的大小写共 42 条规则，含 `exe/scr/pif/bat/cmd/com/msi/vbs/vbe/js/jse/wsf/wsh/hta/lnk/ps1/cpl/pac/url/reg/dll`。用 API 设置：

```bash
curl -s -b <cookie> http://127.0.0.1:8080/api/v2/app/setPreferences \
  --data-urlencode 'json={"excluded_file_names_enabled":true,"excluded_file_names":"*.exe\n*.scr\n..."}'
```

第 2 层在 API 里是索引器的 `failDownloads` 字段，**数值枚举**：`0` = Executables，`1` = Potentially Dangerous，两项都要勾就是 `[0, 1]`。默认是 `[]`（都关）。注意字符串值会被拒绝（`The requested operation requires an element of type 'Number'`）。

第 3 层正则：`\.(exe|scr|com|bat|cmd|lnk|msi|pif|vbs|js|ps1|hta)$`。

### 副作用：0 字节的卡死队列项

第 1 层拦掉全部文件后，Torrent 会立即"完成"但磁盘上没有内容，Sonarr 每 90 秒报一次：

```
Import failed, path does not exist or is not accessible by Sonarr: /Downloads/sonarr/xxx.exe
```

这种项不会被 `Fail Downloads` 处理（它需要看到文件）。处置方式：在队列里勾选 **Remove from client + Blocklist** 手动清掉。出现频率取决于索引器质量。

> 任何按名字的防护都拦不住**把可执行文件改名成 `.mkv`** 的情况（魔数仍是 `4d5a`）。要查这类，只能按内容扫描：`xxd -l 2 -p <file>` 看是否为 `4d5a`（Windows PE）或 `7f454c46`（Linux ELF）。

## 排查要点

- **健康检查**：
  - `GET http://127.0.0.1:7878/api/v3/health`（Radarr）
  - `GET http://127.0.0.1:8989/api/v3/health`（Sonarr）
  - 需带 `X-Api-Key` 头，返回 `[]` 即无告警。
- **API Key 位置**：
  - Radarr / Sonarr：`<service>/config/config.xml` 里的 `<ApiKey>`
  - Jackett：`jackett/config/Jackett/ServerConfig.json` 里的 `APIKey`
  - qBittorrent：`qBittorrent/qBittorrent/config/qBittorrent.conf`（`WebUI\Username`、`Password_PBKDF2`），且 `AuthSubnetWhitelist` 已放行 `192.168.71.0/24` 与 `172.18.0.0/16`。
- **qBittorrent API 版本陷阱**：5.x 起暂停/恢复端点由 `torrents/pause|resume` 改为 `torrents/stop|start`，用旧名字会返回 404「端点不存在」。
- **恶意种子**：详见上文「恶意种子防护」。判据是文件魔数——Windows PE 为 `4d5a`（`MZ`），真实视频应为 `1a45dfa3`（Matroska）。
- **1337x 已移除**：该站点在本网络不可达（直连超时，走代理返回 403，Cloudflare 拦截出口 IP），任何 FlareSolverr 版本都无法解决。其索引器配置已从 Jackett 移除，备份在 `jackett/config/Jackett/disabled-indexers/1337x.json.disabled-<时间戳>`。Jackett 没有「停用」开关，配置文件的**存在即代表启用**，所以恢复方式就是把这个文件拷回 `jackett/config/Jackett/Indexers/1337x.json` 再重启容器。
- **导入积压**：`importPending` 不一定是坏事，也可能是「非升级」（现有画质更好）。这类应在 blocklist 时把 `skipRedownload=true`，否则会无限循环抓取。
- **队列状态口径**：Sonarr 队列里的 `paused` 来自下载客户端上报；若 qBittorrent 显示在下载而 Sonarr 仍显示 `paused`，等一个轮询周期（约 1 分钟）再看。

## 维护脚本

`scripts/` 下是 Jellyfin 中文元数据的辅助脚本，需在 NAS 上以 root 运行：

| 脚本 | 作用 |
|---|---|
| `jf_cn_refresh.py` | 找出元数据仍是英文/日文的条目，备份本地 NFO 后让 Jellyfin 用 MetaShark 重新刮削中文元数据 |
| `jf_tmdb_fix.py` | 给 Jellyfin 剧集补写 TMDB id，让 MetaShark 能抓到分集标题与简介 |
| `arr_maintainer.py` | 下载生命周期维护：清理卡死队列项 + 导入且做种达标后删除 torrent 及文件 |
| `arr_maintainer.sh` | 上面脚本的 DSM 任务入口，带日志轮转，日志写入 `arr_maintainer.log` |

### arr_maintainer 的两个任务

**任务 1 — 清理卡死队列项。** qBittorrent 的排除规则拦掉全部文件后，torrent 会 0 字节瞬间"完成"，在 *arr 队列里留下永远无法导入的项。脚本按「`size == 0` 或报 `path does not exist`」识别，且要求停留超过 `MIN_STUCK_MINUTES`（默认 10 分钟），然后移除并 blocklist，让 *arr 重新搜索正常发布。

**任务 2 — 删除已导入且做种达标的 torrent。** 只处理同时满足三个条件的：

1. Sonarr/Radarr 历史里有 `downloadFolderImported` 记录（即确实导入成功）
2. qBittorrent 里 `progress >= 1.0`（已下完）
3. 做种目标达成：`ratio >= SEED_RATIO`（默认 1.0），或 `seeding_time >= SEED_TIME_HOURS`

满足后调用 qBittorrent 删除 torrent 并 **deleteFiles=true** 连同本地文件一起删。因为导入用的是复制（下载目录与媒体库是不同挂载点），删除下载副本不影响媒体库。

`MAX_DELETE_PER_RUN`（默认 20）限制每轮最多删多少个，避免脚本出错时一次性清空。支持 `--dry-run` 预览、`--only stuck|seed` 只跑其中一项。

API key 自动从 `sonarr/config/config.xml`、`radarr/config/config.xml` 读取，无需在任务里写死。qBittorrent 走宿主机回环，已在 `AuthSubnetWhitelist` 内，无需认证。

### 调度：DSM 任务计划

DSM 上没有 `crontab` 二进制，`/etc/crontab` 也是 root 独占，所以用 DSM 自带的「任务计划」：

控制面板 → 任务计划 → 新增 → 计划的任务 → 用户定义的脚本

- 用户账号：`root`
- 计划：每天，重复间隔 30 分钟
- 脚本：

```sh
sh /volume1/docker/mediaserver/scripts/arr_maintainer.sh
```

### *arr 原生兜底

即使这个定时任务没跑，Sonarr/Radarr 自己也会做同样的删除：下载客户端的 `removeCompletedDownloads` 已开启，索引器的做种目标 `seedCriteria.seedRatio = 1`。两者不冲突，原生机制只处理仍在队列里的下载，脚本额外覆盖历史遗留。

两者都依赖 Jellyfin API，因媒体库设置了 `LocalMetadataReaderOrder=Nfo`，本地 NFO 会压过远程刮削器——脚本通过把 NFO 移开来让新元数据生效。

## 新增服务约定

1. 在 `docker-compose.yml` 追加 service，遵循现有缩进与键顺序风格。
2. linuxserver.io 镜像用 `PUID=1026` / `PGID=101` / `TZ=Asia/Shanghai`。
3. 配置挂到 `/volume1/docker/mediaserver/<service>/`。
4. 设 `restart: unless-stopped`。
5. 网络默认走 `nas-resource`，无需在 service 内重复声明 `networks`。
