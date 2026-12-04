#!/usr/bin/env python3 -I
"""Download Debian bookworm arm64 runtime deps for Chromium into a local prefix."""
import gzip
import io
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

MIRROR = "http://deb.debian.org/debian"
ROOT = Path("/workspace/.screen-verify/chromium-libs")
DEB_DIR = Path("/workspace/.screen-verify/debs")
ROOT.mkdir(parents=True, exist_ok=True)
DEB_DIR.mkdir(parents=True, exist_ok=True)

WANTED = [
    "libnspr4", "libnss3",
    "libatk1.0-0", "libatk-bridge2.0-0", "libatspi2.0-0",
    "libxcomposite1", "libxdamage1", "libxfixes3", "libxrandr2",
    "libxkbcommon0", "libgbm1", "libdrm2",
    "libx11-6", "libx11-xcb1", "libxcb1", "libxext6", "libxrender1", "libxi6",
    "libasound2", "libdbus-1-3", "libexpat1",
    "libglib2.0-0", "libffi8", "libpcre2-8-0",
    "libcairo2", "libpango-1.0-0", "libpangocairo-1.0-0",
    "libfontconfig1", "libfreetype6", "libpng16-16",
    "libcups2", "libsqlite3-0", "libzstd1", "libwayland-client0",
    "libxcb-render0", "libxcb-shm0", "libxcb-randr0", "libxcb-xfixes0",
    "libxcb-sync1", "libxcb-present0", "libxcb-dri3-0", "libxcb-glx0",
    "libxshmfence1", "libpixman-1-0", "libthai0", "libharfbuzz0b",
    "libdatrie1", "libgraphite2-3", "libbrotli1", "libwoff1",
]

def fetch_index():
    url = f"{MIRROR}/dists/bookworm/main/binary-arm64/Packages.gz"
    print("fetching", url)
    data = urllib.request.urlopen(url, timeout=60).read()
    text = gzip.decompress(data).decode("utf-8")
    pkgs = {}
    for stanza in text.split("\n\n"):
        fields = {}
        for line in stanza.splitlines():
            if line.startswith(" ") or ":" not in line:
                continue
            key, _, value = line.partition(":")
            fields[key] = value.strip()
        name = fields.get("Package")
        if name and name not in pkgs:
            pkgs[name] = fields.get("Filename")
    return pkgs

def main():
    pkgs = fetch_index()
    missing = [p for p in WANTED if p not in pkgs]
    if missing:
        print("WARN not in main index:", missing)
    for name in WANTED:
        filename = pkgs.get(name)
        if not filename:
            continue
        deb_name = os.path.basename(filename)
        deb_path = DEB_DIR / deb_name
        if not deb_path.exists():
            url = f"{MIRROR}/{filename}"
            print("download", name, deb_name)
            urllib.request.urlretrieve(url, deb_path)
        subprocess.run(["dpkg-deb", "-x", str(deb_path), str(ROOT)], check=True)
    print("extracted to", ROOT)

if __name__ == "__main__":
    main()
