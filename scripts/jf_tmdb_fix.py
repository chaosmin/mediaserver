#!/usr/bin/env python3
"""Give Jellyfin series a TMDB id so MetaShark can fetch per-episode metadata.

MetaShark only takes episode titles/plots from TMDB. A series matched via Douban
alone has no Tmdb provider id, so its episodes stay blank. This script:

  1. writes <tmdbid> + <uniqueid type="tmdb"> into tvshow.nfo (backup: tvshow.nfo.bak-tmdb)
  2. moves episode NFOs aside (*.nfo.bak) so the refresh is not a no-op
  3. FullRefresh (replaceAllMetadata=true) of the series; tvshow.nfo still wins for the series itself

Runs as root on the NAS next to jf_cn_refresh.py (reuses its API helpers).
Input: JSON file {"<host series dir>": <tmdb id>, ...} (built from Sonarr).

  python3 jf_tmdb_fix.py map.json [--dry-run] [--delay 5]
"""
import argparse
import glob
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from jf_cn_refresh import JELLYFIN_DB, api, load_api_key  # noqa: E402

PATH_MAP = ("/data", "/volume4/Media")  # container prefix, host prefix


def patch_tvshow_nfo(series_dir, tmdb_id, dry):
    nfo = os.path.join(series_dir, "tvshow.nfo")
    if not os.path.exists(nfo):
        return "no tvshow.nfo"
    s = open(nfo, encoding="utf-8-sig").read()
    if re.search(r"<tmdbid>\d+</tmdbid>", s):
        return "already has tmdbid"
    tags = (f"  <tmdbid>{tmdb_id}</tmdbid>\n"
            f'  <uniqueid type="tmdb">{tmdb_id}</uniqueid>\n')
    s = s.replace("</tvshow>", tags + "</tvshow>", 1)
    if not dry:
        bak = nfo + ".bak-tmdb"
        if not os.path.exists(bak):
            os.rename(nfo, bak)
        with open(nfo, "w", encoding="utf-8") as f:
            f.write(s)
    return "patched"


def move_episode_nfos(series_dir, dry):
    n = 0
    for nfo in glob.glob(os.path.join(glob.escape(series_dir), "*", "*.nfo")):
        if os.path.basename(nfo) == "season.nfo":
            continue
        n += 1
        if not dry:
            os.replace(nfo, nfo + ".bak")
    return n


def series_ids_by_path(key):
    items = api("/Items", key, {"recursive": "true", "includeItemTypes": "Series",
                                "fields": "Path", "enableImages": "false",
                                "enableUserData": "false", "limit": 100000})["Items"]
    return {i["Path"].rstrip("/"): i["Id"] for i in items if i.get("Path")}


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("mapfile")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--delay", type=float, default=5.0, help="seconds between refreshes")
    a = p.parse_args()

    mapping = json.load(open(a.mapfile, encoding="utf-8"))
    key = load_api_key(JELLYFIN_DB)
    ids = series_ids_by_path(key)

    for host_dir, tmdb_id in mapping.items():
        host_dir = host_dir.rstrip("/")
        cdir = PATH_MAP[0] + host_dir[len(PATH_MAP[1]):]
        item_id = ids.get(cdir)
        name = os.path.basename(host_dir)
        if not item_id:
            print(f"SKIP {name}: not found in Jellyfin ({cdir})")
            continue
        st = patch_tvshow_nfo(host_dir, tmdb_id, a.dry_run)
        n = move_episode_nfos(host_dir, a.dry_run)
        print(f"{'DRY ' if a.dry_run else ''}{name}: tmdb={tmdb_id} nfo={st} episode_nfos={n}")
        if not a.dry_run:
            api(f"/Items/{item_id}/Refresh", key, {
                "metadataRefreshMode": "FullRefresh",
                "imageRefreshMode": "Default",
                "replaceAllMetadata": "true",
                "replaceAllImages": "false",
                "regenerateTrickplay": "false",
            }, method="POST")
            time.sleep(a.delay)


if __name__ == "__main__":
    main()
