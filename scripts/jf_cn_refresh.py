#!/usr/bin/env python3
"""
jf_cn_refresh.py

Find Jellyfin movies/series whose metadata is still English (or Japanese),
preview them, and after confirmation back up their local NFO files and ask
Jellyfin to re-scrape them (MetaShark is the only enabled fetcher).

Why the NFO backup: the libraries have LocalMetadataReaderOrder=Nfo, so a
local NFO always wins over the remote fetcher. Moving it aside is what
actually lets MetaShark write Chinese metadata back.

Usage (run on the NAS as root):
    python3 jf_cn_refresh.py                       # preview + confirm + run
    python3 jf_cn_refresh.py --dry-run             # preview only
    python3 jf_cn_refresh.py --library 电视剧 动漫   # limit to libraries
    python3 jf_cn_refresh.py --restore             # undo: put .bak NFOs back
"""

import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

JELLYFIN_URL = "http://127.0.0.1:8096"
JELLYFIN_DB = "/volume1/docker/mediaserver/jellyfin/config/data/jellyfin.db"
# Jellyfin sees the media under /data; on the NAS host it lives here.
DEFAULT_PATH_MAP = "/data:/volume4/Media"

CJK = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")        # Han ideographs
# kana, minus U+30FB "\u30fb" which Chinese titles also use as a separator
KANA = re.compile(r"[\u3040-\u30fa\u30fc-\u30ff]")
# titles that are only digits/punctuation have nothing to translate (2046, 1917)
NON_TRANSLATABLE = re.compile(r"^[\W\d_]+$")


# --------------------------------------------------------------------------- #
# Jellyfin API
# --------------------------------------------------------------------------- #

def load_api_key(db_path):
    """Read an API key straight out of Jellyfin's DB so none is passed on the CLI."""
    if os.environ.get("JELLYFIN_API_KEY"):
        return os.environ["JELLYFIN_API_KEY"]
    if not os.path.exists(db_path):
        sys.exit(f"jellyfin db not found: {db_path}  (use JELLYFIN_API_KEY=... instead)")
    tmp = os.path.join(tempfile.gettempdir(), "jf_apikey.db")
    shutil.copy(db_path, tmp)
    try:
        conn = sqlite3.connect(tmp)
        row = conn.execute("select AccessToken from ApiKeys limit 1").fetchone()
        conn.close()
    finally:
        os.unlink(tmp)
    if not row:
        sys.exit("no API key in Jellyfin. Create one: Dashboard > API Keys, "
                 "or export JELLYFIN_API_KEY=...")
    return row[0]


def api(path, key, params=None, method="GET"):
    url = f"{JELLYFIN_URL}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, method=method)
    req.add_header("Authorization", f'MediaBrowser Token="{key}"')
    req.add_header("Accept", "application/json")
    with urllib.request.urlopen(req, timeout=60) as resp:
        body = resp.read()
    return json.loads(body) if body else None


def get_libraries(key):
    return api("/Library/VirtualFolders", key)


def get_items(key, parent_id):
    return api("/Items", key, {
        "parentId": parent_id,
        "recursive": "true",
        "includeItemTypes": "Movie,Series",
        "fields": "Path,OriginalTitle",
        "enableImages": "false",
        "enableUserData": "false",
        "limit": 100000,
    })["Items"]


def refresh_item(key, item_id):
    api(f"/Items/{item_id}/Refresh", key, {
        "metadataRefreshMode": "FullRefresh",
        "imageRefreshMode": "FullRefresh",
        "replaceAllMetadata": "true",
        "replaceAllImages": "false",
        "regenerateTrickplay": "false",
    }, method="POST")


# --------------------------------------------------------------------------- #
# Detection + NFO handling
# --------------------------------------------------------------------------- #

def needs_chinese(name, include_numeric=False):
    """True when the title has no Han characters, or is Japanese (kana present)."""
    if not name:
        return False
    if not include_numeric and NON_TRANSLATABLE.match(name):
        return False
    return not CJK.search(name) or bool(KANA.search(name))


def to_host_path(path, path_map):
    if not path:
        return None
    src, dst = path_map
    return dst + path[len(src):] if path.startswith(src) else path


def nfo_files(host_path, item_type, deep):
    """Local NFO files Jellyfin would read back for this item."""
    if not host_path or not os.path.exists(host_path):
        return []
    if item_type == "Movie":
        folder = host_path if os.path.isdir(host_path) else os.path.dirname(host_path)
        found = [os.path.join(folder, "movie.nfo")]
        if os.path.isfile(host_path):
            found.append(os.path.splitext(host_path)[0] + ".nfo")
        return [f for f in found if os.path.isfile(f)]

    # Series
    found = [os.path.join(host_path, "tvshow.nfo")]
    if deep:
        for root, _dirs, files in os.walk(host_path):
            found += [os.path.join(root, f) for f in files if f.endswith(".nfo")]
    return sorted({f for f in found if os.path.isfile(f)})


def backup(nfo):
    dest = nfo + ".bak"
    if os.path.exists(dest):
        os.unlink(dest)
    os.rename(nfo, dest)


def restore_all(roots):
    n = 0
    for root_dir in roots:
        for root, _dirs, files in os.walk(root_dir):
            for f in files:
                if f.endswith(".nfo.bak"):
                    src = os.path.join(root, f)
                    os.rename(src, src[:-4])
                    n += 1
    print(f"restored {n} NFO files")


# --------------------------------------------------------------------------- #

def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--library", nargs="*", default=None,
                   help="library names to scan (default: all)")
    p.add_argument("--dry-run", action="store_true", help="preview only, change nothing")
    p.add_argument("--yes", action="store_true", help="skip the confirmation prompt")
    p.add_argument("--deep", action="store_true",
                   help="for series, also move aside season/episode NFOs")
    p.add_argument("--keep-nfo", action="store_true",
                   help="do NOT move NFOs aside (refresh will likely be a no-op)")
    p.add_argument("--delay", type=float, default=3.0,
                   help="seconds between refresh calls, Douban rate-limits (default 3)")
    p.add_argument("--limit", type=int, default=0, help="only process the first N items")
    p.add_argument("--include-numeric", action="store_true",
                   help="also refresh digits-only titles like 2046 / 1917")
    p.add_argument("--path-map", default=DEFAULT_PATH_MAP,
                   help=f"container:host path prefix (default {DEFAULT_PATH_MAP})")
    p.add_argument("--restore", nargs="*", metavar="DIR",
                   help="undo: rename every *.nfo.bak back to *.nfo under DIR")
    args = p.parse_args()

    if args.restore is not None:
        restore_all(args.restore or ["/volume4/Media"])
        return

    src, dst = args.path_map.split(":")
    path_map = (src.rstrip("/"), dst.rstrip("/"))

    key = load_api_key(JELLYFIN_DB)
    libs = get_libraries(key)
    if args.library:
        libs = [l for l in libs if l["Name"] in args.library]
        if not libs:
            sys.exit(f"no library matched {args.library}")

    targets = []
    for lib in libs:
        items = get_items(key, lib["ItemId"])
        hits = [i for i in items if needs_chinese(i.get("Name"), args.include_numeric)]
        print(f"{lib['Name']:<10} {len(items):>5} items, {len(hits):>4} still English/Japanese")
        for i in hits:
            host = to_host_path(i.get("Path"), path_map)
            targets.append({
                "id": i["Id"],
                "name": i.get("Name"),
                "original": i.get("OriginalTitle") or "",
                "type": i["Type"],
                "library": lib["Name"],
                "host_path": host,
                "nfos": [] if args.keep_nfo else nfo_files(host, i["Type"], args.deep),
            })

    if args.limit:
        targets = targets[:args.limit]

    if not targets:
        print("\nnothing to do - every title already has Chinese metadata")
        return

    print(f"\n{'='*100}\nPREVIEW - {len(targets)} items to re-scrape with MetaShark\n{'='*100}")
    print(f"{'#':>4}  {'LIB':<8} {'TYPE':<6} {'NAME':<45} {'NFO':>4}  PATH")
    for n, t in enumerate(targets, 1):
        name = t["name"] if len(t["name"]) <= 44 else t["name"][:41] + "..."
        print(f"{n:>4}  {t['library']:<8} {t['type']:<6} {name:<45} {len(t['nfos']):>4}  {t['host_path']}")

    total_nfo = sum(len(t["nfos"]) for t in targets)
    print(f"\n{len(targets)} items | {total_nfo} NFO files will be renamed to *.nfo.bak "
          f"(reversible: --restore)")
    print(f"estimated time: ~{len(targets) * args.delay / 60:.1f} min at {args.delay}s/item")

    if args.dry_run:
        print("\n--dry-run: nothing changed")
        return
    if not args.yes:
        if input("\nproceed? type 'yes': ").strip().lower() != "yes":
            print("aborted")
            return

    ok = failed = moved = 0
    for n, t in enumerate(targets, 1):
        try:
            for nfo in t["nfos"]:
                backup(nfo)
                moved += 1
            refresh_item(key, t["id"])
            ok += 1
            print(f"[{n}/{len(targets)}] refresh queued: {t['name']}")
        except (urllib.error.URLError, OSError) as e:
            failed += 1
            print(f"[{n}/{len(targets)}] FAILED {t['name']}: {e}", file=sys.stderr)
        time.sleep(args.delay)

    print(f"\nqueued {ok} refreshes, {failed} failed, {moved} NFOs backed up")
    print("watch progress: Jellyfin Dashboard > Scheduled Tasks / Activity")
    print("undo NFO moves: python3 jf_cn_refresh.py --restore")


if __name__ == "__main__":
    main()
