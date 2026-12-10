#!/usr/bin/env python3
"""
arr_maintainer.py — 维护 Sonarr / Radarr / qBittorrent 之间的下载生命周期。

两件事：

1. 清理卡死的队列项
   qBittorrent 的「Excluded file names」拦掉全部文件后，torrent 会 0 字节瞬间
   "完成"，在 Sonarr/Radarr 队列里留下永远无法导入的项，每 90 秒刷一条
   "path does not exist" 错误。这里识别并移除它们（blocklist，让 *arr 重新找
   正常发布）。

2. 导入完成且做种达标后，删除 torrent 及其本地文件
   只处理「Sonarr/Radarr 历史里有 downloadFolderImported 记录」且「qBittorrent
   里已下完」且「做种目标达成」的 torrent，避免误删还在下载或未导入的内容。

用法：
    arr_maintainer.py --dry-run      # 只打印将要执行的动作
    arr_maintainer.py                # 实际执行

环境变量（均有默认值）：
    SONARR_URL / RADARR_URL / QBIT_URL / SONARR_KEY / RADARR_KEY
    SEED_RATIO        做种比率目标，默认 1.0
    SEED_TIME_HOURS   做种时长目标（小时），0 表示不作要求
    MIN_STUCK_MINUTES 卡死判定的最小停留时长，默认 10
    HISTORY_DAYS      回看导入历史的天数，默认 30
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

SONARR_URL = os.environ.get("SONARR_URL", "http://127.0.0.1:8989")
RADARR_URL = os.environ.get("RADARR_URL", "http://127.0.0.1:7878")
QBIT_URL = os.environ.get("QBIT_URL", "http://127.0.0.1:8080")

SONARR_KEY = os.environ.get("SONARR_KEY") or ""
RADARR_KEY = os.environ.get("RADARR_KEY") or ""

# 默认按 NAS 宿主机的实际路径读取，容器里可用 SONARR_CONFIG/RADARR_CONFIG 覆盖
CONFIG_ROOT = os.environ.get("CONFIG_ROOT", "/volume1/docker/mediaserver")
SONARR_CONFIG = os.environ.get("SONARR_CONFIG", f"{CONFIG_ROOT}/sonarr/config/config.xml")
RADARR_CONFIG = os.environ.get("RADARR_CONFIG", f"{CONFIG_ROOT}/radarr/config/config.xml")

SEED_RATIO = float(os.environ.get("SEED_RATIO", "1.0"))
SEED_TIME_HOURS = float(os.environ.get("SEED_TIME_HOURS", "0"))
MIN_STUCK_MINUTES = int(os.environ.get("MIN_STUCK_MINUTES", "10"))
MAX_DELETE_PER_RUN = int(os.environ.get("MAX_DELETE_PER_RUN", "20"))
HISTORY_DAYS = int(os.environ.get("HISTORY_DAYS", "30"))

DRY_RUN = False


def log(msg):
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def read_api_key(config_path, env_value):
    """优先用环境变量，其次从 *arr 的 config.xml 读取。"""
    if env_value:
        return env_value
    try:
        root = ET.parse(config_path).getroot()
        key = root.findtext("ApiKey")
        if key and key.strip():
            return key.strip()
    except Exception as e:
        log(f"读取 {config_path} 失败: {e}")
    return ""


def http(url, method="GET", headers=None, body=None, timeout=30):
    req = urllib.request.Request(url, method=method, data=body)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:
        return None, str(e).encode()


def arr_get(base, key, path):
    code, data = http(f"{base}/api/v3{path}", headers={"X-Api-Key": key})
    if code != 200:
        log(f"  ! GET {base}{path} -> {code}")
        return None
    try:
        return json.loads(data)
    except Exception:
        return None


def arr_delete_queue(base, key, record_id, blocklist=True, redownload=True):
    q = f"removeFromClient=true&blocklist={'true' if blocklist else 'false'}" \
        f"&skipRedownload={'false' if redownload else 'true'}"
    code, _ = http(f"{base}/api/v3/queue/{record_id}?{q}", method="DELETE",
                   headers={"X-Api-Key": key})
    return code


def qbit_torrents():
    code, data = http(f"{QBIT_URL}/api/v2/torrents/info", timeout=60)
    if code != 200:
        log(f"  ! qBittorrent /torrents/info -> {code}")
        return []
    try:
        return json.loads(data)
    except Exception:
        return []


def qbit_delete(hashes, delete_files=True):
    body = urllib.parse.urlencode({
        "hashes": "|".join(hashes),
        "deleteFiles": "true" if delete_files else "false",
    }).encode()
    code, data = http(f"{QBIT_URL}/api/v2/torrents/delete", method="POST", body=body,
                      headers={"Content-Type": "application/x-www-form-urlencoded"})
    return code, data


# ---------------------------------------------------------------- 任务 1：卡死队列

def cleanup_stuck(base, key, label):
    queue = arr_get(base, key, "/queue?page=1&pageSize=250")
    if not queue:
        return 0
    records = queue.get("records") or []
    now = time.time()
    removed = 0

    for r in records:
        state = r.get("trackedDownloadState") or ""
        if state not in ("importPending", "importBlocked", "importFailed"):
            continue

        msgs = " ".join(
            str(m) for sm in (r.get("statusMessages") or []) for m in (sm.get("messages") or [])
        ).lower()
        size = r.get("size") or 0

        # 判据：全部文件被排除导致 size=0，或明确报路径不存在
        is_zero = size == 0
        is_missing = "path does not exist" in msgs or "not accessible" in msgs
        if not (is_zero or is_missing):
            continue

        # 停留时长保护，避免和正在导入冲突
        added = r.get("added") or ""
        age_min = 0
        try:
            t = time.mktime(time.strptime(added[:19], "%Y-%m-%dT%H:%M:%S"))
            age_min = (now - t) / 60.0
        except Exception:
            pass
        if age_min < MIN_STUCK_MINUTES:
            continue

        title = (r.get("title") or "")[:60]
        reason = "size=0" if is_zero else "path missing"
        if DRY_RUN:
            log(f"  [{label}] 将移除卡死项 id={r.get('id')} ({reason}, {age_min:.0f}min): {title}")
            removed += 1
            continue

        code = arr_delete_queue(base, key, r.get("id"))
        if code in (200, 202, 204):
            log(f"  [{label}] 已移除卡死项 id={r.get('id')} ({reason}): {title}")
            removed += 1
        else:
            log(f"  [{label}] 移除失败 id={r.get('id')} http={code}: {title}")

    return removed


# ------------------------------------------------- 任务 2：导入且做种达标后删除

def imported_hashes(base, key, label):
    """回看最近 HISTORY_DAYS 天的 downloadFolderImported 记录，返回 hash 集合。"""
    cutoff = time.time() - HISTORY_DAYS * 86400
    hashes = {}
    for page in range(1, 9):
        d = arr_get(base, key,
                    f"/history?page={page}&pageSize=250&sortKey=date&sortDirection=descending")
        if not d:
            break
        recs = d.get("records") or []
        if not recs:
            break
        stop = False
        for r in recs:
            if r.get("eventType") != "downloadFolderImported":
                continue
            try:
                t = time.mktime(time.strptime((r.get("date") or "")[:19], "%Y-%m-%dT%H:%M:%S"))
            except Exception:
                continue
            if t < cutoff:
                stop = True
                break
            did = (r.get("downloadId") or "").strip().upper()
            if len(did) == 40:  # 只接受完整的 torrent infohash
                hashes[did] = r.get("sourceTitle") or ""
        if stop:
            break
    return hashes


def seeding_done(t):
    """判断 torrent 是否已完成做种目标。"""
    if (t.get("progress") or 0) < 1.0:
        return False
    ratio = t.get("ratio") or 0.0
    seed_secs = t.get("seeding_time") or 0
    if ratio >= SEED_RATIO:
        return True
    if SEED_TIME_HOURS > 0 and seed_secs >= SEED_TIME_HOURS * 3600:
        return True
    return False


def main():
    global DRY_RUN
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只打印，不执行")
    ap.add_argument("--only", choices=["stuck", "seed"], help="只跑其中一项")
    args = ap.parse_args()
    DRY_RUN = args.dry_run

    sonarr_key = read_api_key(SONARR_CONFIG, SONARR_KEY)
    radarr_key = read_api_key(RADARR_CONFIG, RADARR_KEY)

    goal = "ratio>=%s" % SEED_RATIO
    if SEED_TIME_HOURS > 0:
        goal += " 或 time>=%sh" % SEED_TIME_HOURS
    log("开始 (dry_run=%s, 做种目标 %s)" % (DRY_RUN, goal))

    # ---- 任务 1
    if args.only in (None, "stuck"):
        n = 0
        if sonarr_key:
            n += cleanup_stuck(SONARR_URL, sonarr_key, "Sonarr")
        if radarr_key:
            n += cleanup_stuck(RADARR_URL, radarr_key, "Radarr")
        log(f"任务1 卡死队列项: 处理 {n} 条")

    # ---- 任务 2
    if args.only in (None, "seed"):
        imported = {}
        if sonarr_key:
            imported.update(imported_hashes(SONARR_URL, sonarr_key, "Sonarr"))
        if radarr_key:
            imported.update(imported_hashes(RADARR_URL, radarr_key, "Radarr"))
        log(f"任务2 近期已导入的 hash 数: {len(imported)}")

        torrents = qbit_torrents()
        log(f"qBittorrent torrent 总数: {len(torrents)}")

        victims = []
        for t in torrents:
            h = (t.get("hash") or "").upper()
            if h not in imported:
                continue
            if not seeding_done(t):
                continue
            victims.append(t)

        if len(victims) > MAX_DELETE_PER_RUN:
            log(f"任务2 命中 {len(victims)} 个，按每轮上限只处理 {MAX_DELETE_PER_RUN} 个")
            victims = victims[:MAX_DELETE_PER_RUN]

        if not victims:
            log("任务2 无需删除的 torrent")
        elif DRY_RUN:
            log(f"任务2 将删除 {len(victims)} 个 torrent（含文件）：")
            for t in victims[:15]:
                log(f"    ratio={t.get('ratio'):.2f} seed={int((t.get('seeding_time') or 0)/3600)}h "
                    f"{(t.get('name') or '')[:60]}")
            if len(victims) > 15:
                log(f"    ... 另有 {len(victims) - 15} 个")
        else:
            hashes = [t["hash"] for t in victims]
            freed = sum(t.get("size") or 0 for t in victims)
            code, data = qbit_delete(hashes, delete_files=True)
            if code in (200, 204):
                log(f"任务2 已删除 {len(hashes)} 个 torrent 及其文件，释放 {freed/1024**3:.1f} GB")
            else:
                log(f"任务2 删除失败 http={code} body={data[:200]!r}")

    log("完成")
    return 0


if __name__ == "__main__":
    sys.exit(main())
