"""Image files (favicon, screenshot, og-image) that belong to Bundle entries.

Each image has a git-tracked source copy in 11tybundledb plus local copies in
11tybundle.dev that the pre-build sync adds but never prunes:

    favicon     11tybundledb/favicons/     -> 11tybundle.dev/_site/img/favicons/
    screenshot  11tybundledb/screenshots/  -> 11tybundle.dev/content/screenshots/  -> _site/screenshots/
    og-image    11tybundledb/og-images/    -> 11tybundle.dev/content/og-images/    -> _site/og-images/

Deleting an entry therefore has to remove every copy explicitly, but only for
images no other entry still references (308 favicons and a few screenshots are
shared between entries).

CLI:
    python -m services.entry_assets --scan
        Read-only: list image files that no entry references.
    python -m services.entry_assets --delete KIND:FILENAME [...]
        Delete every copy of the named images, refusing any still referenced.
"""

import argparse
import json
import os
from collections import Counter

from services import prebuild_sync

ELEVENTY_SITE_DIR = os.path.join(prebuild_sync.ELEVENTY_DIR, "_site")

# kind -> every directory holding a copy, source first.
DEFAULT_ASSET_DIRS = {
    "favicon": [
        prebuild_sync.FAVICON_SOURCE_DIR,
        prebuild_sync.FAVICON_DEST_DIR,
    ],
    "screenshot": [
        prebuild_sync.SCREENSHOT_SOURCE_DIR,
        prebuild_sync.SCREENSHOT_DEST_DIR,
        os.path.join(ELEVENTY_SITE_DIR, "screenshots"),
    ],
    "og-image": [
        prebuild_sync.OG_IMAGE_SOURCE_DIR,
        prebuild_sync.OG_IMAGE_DEST_DIR,
        os.path.join(ELEVENTY_SITE_DIR, "og-images"),
    ],
}

# kind -> field name (same in bundledb.json and showcase-data.json)
FIELDS = {"favicon": "favicon", "screenshot": "screenshotpath", "og-image": "ogImagePath"}


def _filename(asset_path):
    """Filename for an asset path, or None for empty values and icon refs (#icon-globe)."""
    if not asset_path or not isinstance(asset_path, str) or asset_path.startswith("#"):
        return None
    name = os.path.basename(asset_path)
    return name or None


def entry_refs(entry):
    """Set of (kind, filename) an entry references."""
    refs = set()
    for kind, field in FIELDS.items():
        name = _filename(entry.get(field))
        if name:
            refs.add((kind, name))
    return refs


def _ref_counts(entries):
    counts = Counter()
    for entry in entries:
        for ref in entry_refs(entry):
            counts[ref] += 1
    return counts


def _copies(kind, filename, dirs):
    return [p for p in (os.path.join(d, filename) for d in dirs[kind]) if os.path.isfile(p)]


def _load(path):
    with open(path) as f:
        return json.load(f)


def split_entries(bundledb, showcase, link, showcase_only=False):
    """Split entries into (doomed, remaining), mirroring editor_delete's matching.

    showcase_only: showcase entries whose link matches.
    Otherwise: the first bundledb entry whose Link matches, plus (for a site)
    showcase entries whose link matches it.
    """
    doomed, remaining = [], []
    if showcase_only:
        remaining.extend(bundledb)
        for e in showcase:
            (doomed if e.get("link") == link else remaining).append(e)
        return doomed, remaining

    index = next((i for i, e in enumerate(bundledb) if e.get("Link") == link), None)
    is_site = index is not None and bundledb[index].get("Type") == "site"
    for i, e in enumerate(bundledb):
        (doomed if i == index else remaining).append(e)
    for e in showcase:
        (doomed if is_site and e.get("link") == link else remaining).append(e)
    return doomed, remaining


def plan_asset_deletion(link, showcase_only, bundledb_path, showcase_path, dirs=None):
    """What deleting *link* would do to its image files. Read-only.

    Returns a list (sorted by kind, filename) of dicts:
      {"kind", "filename", "status", "paths", "shared_by"}
    status: "delete" (unreferenced elsewhere; paths lists existing copies),
            "shared" (shared_by other entries still reference it; kept),
            "none"   (unreferenced, but no copies exist on disk).
    """
    dirs = dirs or DEFAULT_ASSET_DIRS
    doomed, remaining = split_entries(_load(bundledb_path), _load(showcase_path), link, showcase_only)

    refs = set()
    for e in doomed:
        refs |= entry_refs(e)
    others = _ref_counts(remaining)

    plan = []
    for kind, filename in sorted(refs):
        if others[(kind, filename)]:
            plan.append({"kind": kind, "filename": filename, "status": "shared",
                         "paths": [], "shared_by": others[(kind, filename)]})
            continue
        paths = _copies(kind, filename, dirs)
        plan.append({"kind": kind, "filename": filename,
                     "status": "delete" if paths else "none",
                     "paths": paths, "shared_by": 0})
    return plan


def delete_asset_files(plan):
    """Delete the paths of every "delete" item in *plan*. Never raises.

    Returns {"deleted": [paths], "errors": [{"path", "error"}]}.
    """
    deleted, errors = [], []
    for item in plan:
        if item.get("status") != "delete":
            continue
        for path in item["paths"]:
            try:
                os.remove(path)
                deleted.append(path)
            except FileNotFoundError:
                pass
            except OSError as e:
                errors.append({"path": path, "error": str(e)})
    return {"deleted": deleted, "errors": errors}


def find_orphans(bundledb_path, showcase_path, dirs=None):
    """Image files no entry references. Read-only.

    Returns {kind: {filename: [paths]}} for every file in any of the kind's
    directories whose filename no entry (skipped ones included) references.
    """
    dirs = dirs or DEFAULT_ASSET_DIRS
    referenced = set(_ref_counts(_load(bundledb_path) + _load(showcase_path)))
    orphans = {}
    for kind, kind_dirs in dirs.items():
        found = {}
        for d in kind_dirs:
            if not os.path.isdir(d):
                continue
            for name in os.listdir(d):
                path = os.path.join(d, name)
                if name.startswith(".") or not os.path.isfile(path):
                    continue
                if (kind, name) not in referenced:
                    found.setdefault(name, []).append(path)
        orphans[kind] = dict(sorted(found.items()))
    return orphans


def delete_unreferenced(refs, bundledb_path, showcase_path, dirs=None):
    """Delete every copy of each (kind, filename) in *refs* that no entry references.

    Returns {"deleted": [paths], "errors": [...], "refused": [(kind, filename, count)]}.
    """
    dirs = dirs or DEFAULT_ASSET_DIRS
    counts = _ref_counts(_load(bundledb_path) + _load(showcase_path))
    plan, refused = [], []
    for kind, filename in refs:
        if counts[(kind, filename)]:
            refused.append((kind, filename, counts[(kind, filename)]))
            continue
        plan.append({"kind": kind, "filename": filename, "status": "delete",
                     "paths": _copies(kind, filename, dirs)})
    result = delete_asset_files(plan)
    result["refused"] = refused
    return result


def short_path(path):
    """Path relative to the 11tybundle folder (e.g. 11tybundledb/favicons/x.png)."""
    return path.replace(os.path.dirname(prebuild_sync.BUNDLEDB_DIR) + os.sep, "")


def main():
    parser = argparse.ArgumentParser(description="Bundle entry image files")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--scan", action="store_true",
                      help="List image files no entry references (read-only)")
    mode.add_argument("--delete", nargs="+", metavar="KIND:FILENAME",
                      help="Delete every copy of these unreferenced images "
                           "(kinds: favicon, screenshot, og-image)")
    parser.add_argument("--bundledb", default=os.path.join(prebuild_sync.BUNDLEDB_DIR, "bundledb.json"))
    parser.add_argument("--showcase", default=os.path.join(prebuild_sync.BUNDLEDB_DIR, "showcase-data.json"))
    args = parser.parse_args()

    if args.scan:
        orphans = find_orphans(args.bundledb, args.showcase)
        total_files = total_copies = 0
        for kind, files in orphans.items():
            copies = sum(len(p) for p in files.values())
            total_files += len(files)
            total_copies += copies
            print(f"\n{kind}: {len(files)} unreferenced ({copies} copies)")
            for name, paths in files.items():
                print(f"  {name}")
                for p in paths:
                    print(f"      {short_path(p)}")
        print(f"\nTotal: {total_files} unreferenced images, {total_copies} copies. Nothing was deleted.")
        return

    refs = []
    for item in args.delete:
        kind, _, filename = item.partition(":")
        if kind not in FIELDS or not filename:
            parser.error(f"bad KIND:FILENAME: {item}")
        refs.append((kind, filename))
    result = delete_unreferenced(refs, args.bundledb, args.showcase)
    for p in result["deleted"]:
        print(f"deleted  {short_path(p)}")
    for kind, filename, n in result["refused"]:
        print(f"REFUSED  {kind}:{filename} (still referenced by {n} entr{'y' if n == 1 else 'ies'})")
    for e in result["errors"]:
        print(f"ERROR    {short_path(e['path'])}: {e['error']}")
    print(f"{len(result['deleted'])} files deleted.")


if __name__ == "__main__":
    main()
