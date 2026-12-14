"""Survey (and list) the owner's work documents for a bulk import into Recall (macOS helper).

Walks the given folders, skipping code/tooling trees (node_modules, virtualenvs, .git, build
output, app bundles, Recall itself), and groups what Recall can ingest by sub-folder:
documents (pdf/docx/pptx/xlsx/csv/txt/md), images (OCR), and audio/video (transcription).

    python macos/scan_folders.py ~/Desktop/Проекти ~/Desktop/GPTCode            # summary
    python macos/scan_folders.py --list docs ~/Desktop/Проекти > files.txt      # one path per line
"""
from __future__ import annotations

import argparse
import os
import sys
from collections import defaultdict

DOCS = {"pdf", "docx", "pptx", "xlsx", "csv", "txt", "md", "markdown"}
LEGACY = {"doc", "xls", "ppt", "rtf", "pages", "numbers", "key"}  # not parsed by Recall as-is
IMAGES = {"png", "jpg", "jpeg", "tif", "tiff", "bmp", "webp", "heic"}
MEDIA = {"mp3", "m4a", "wav", "ogg", "opus", "flac", "aac", "mp4", "mov", "mkv", "webm", "avi"}

SKIP_DIRS = {
    "node_modules", ".git", ".svn", ".hg", ".venv", "venv", "env", ".env", "__pycache__",
    "site-packages", "dist-packages", "build", "dist", ".next", ".nuxt", ".cache", ".idea",
    ".vscode", "DerivedData", "Pods", "Carthage", ".build", "target", "vendor", "bower_components",
    ".pytest_cache", ".mypy_cache", ".tox", "coverage", "htmlcov", "Library", ".Trash",
    "models", "checkpoints", "wheels", "include", "lib", "Lib", "share", "locale", "locales",
}
SKIP_SUFFIXES = (".app", ".framework", ".bundle", ".xcodeproj", ".xcworkspace", ".photoslibrary",
                 ".egg-info", ".dist-info", ".lproj")
RECALL = os.path.realpath(os.path.expanduser("~/Recall"))
MIN_BYTES = {"docs": 200, "images": 30_000, "media": 200_000}
MAX_BYTES = 200 * 1024 * 1024


def kind_of(name: str):
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext in DOCS:
        return "docs"
    if ext in IMAGES:
        return "images"
    if ext in MEDIA:
        return "media"
    if ext in LEGACY:
        return "legacy"
    return None


def walk(root: str):
    for cur, dirs, names in os.walk(root, followlinks=False):
        real = os.path.realpath(cur)
        if real == RECALL or real.startswith(RECALL + os.sep):
            dirs[:] = []
            continue
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS
                   and not d.endswith(SKIP_SUFFIXES)
                   and not os.path.islink(os.path.join(cur, d))]
        for n in names:
            if n.startswith((".", "~$")):
                continue
            k = kind_of(n)
            if not k:
                continue
            p = os.path.join(cur, n)
            try:
                st = os.stat(p)
            except OSError:
                continue
            if st.st_size < MIN_BYTES.get(k, 0) or st.st_size > MAX_BYTES:
                continue
            yield k, p, st.st_size


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("folders", nargs="+")
    ap.add_argument("--list", choices=["docs", "images", "media", "legacy"])
    ap.add_argument("--depth", type=int, default=1, help="group depth below each folder")
    a = ap.parse_args()
    groups = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    for folder in a.folders:
        folder = os.path.expanduser(folder)
        for k, p, size in walk(folder):
            if a.list:
                if k == a.list:
                    print(p)
                continue
            rel = os.path.relpath(p, folder).split(os.sep)
            key = os.path.join(os.path.basename(folder), *rel[:a.depth]) if len(rel) > a.depth \
                else os.path.basename(folder) + " (loose files)"
            groups[key][k][0] += 1
            groups[key][k][1] += size
    if a.list:
        return 0
    tot = defaultdict(lambda: [0, 0])
    for key in sorted(groups):
        g = groups[key]
        parts = []
        for k in ("docs", "images", "media", "legacy"):
            if g[k][0]:
                parts.append(f"{k}={g[k][0]} ({g[k][1] / 1e6:.0f} MB)")
                tot[k][0] += g[k][0]
                tot[k][1] += g[k][1]
        print(f"{key[:70]:<70} " + "  ".join(parts))
    print("TOTAL", "  ".join(f"{k}={v[0]} ({v[1] / 1e9:.1f} GB)" for k, v in tot.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
