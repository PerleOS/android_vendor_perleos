#!/usr/bin/env python3
# SPDX-FileCopyrightText: The PerleOS Project
# SPDX-License-Identifier: Apache-2.0
"""Add a full A/B OTA package to a PerleOS update feed (LineageOS Updater format).

The feed is a JSON list; packages/apps/Updater reads, for each entry, datetime, type,
version and files[0] (filename, sha256, size, url, os_patch_level, os_sdk_level,
ota_property_files). It shows an entry only when datetime is later than the running
build's ro.build.date.utc, os_sdk_level is not lower than the running SDK level, and type
equals ro.lineage.releasetype (ignoring case).

The feed is published in https://github.com/PerleOS/updates (one <device>.json per device,
on the branch of the release line), which also documents the format and the rules.

Usage, from the top of the source tree:
  python3 -I vendor/perleos/tools/make-ota-feed.py --ota <ota.zip> --url <download URL> \
      --version <major.minor> [--device j706f] [--feed <existing feed.json>] [--keep 3] \
      [--out <feed.json>]

--version is ro.perleos.build.version of the build (PERLEOS_VERSION_MAJOR.MINOR in
vendor/perleos/config/common.mk).

Refuses packages signed with the AOSP test key (META-INF/com/android/otacert compared with
build/make/target/product/security/testkey.x509.pem of the source tree) unless
--allow-test-keys is given (local trials only), and refuses incremental, wipe, downgrade and
other-device packages.
--type is not read from the package: it must match ro.lineage.releasetype of the build.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import urllib.parse
import zipfile


def pem_body(data):
    return re.sub(rb"\s", b"", data)


def read_package(path):
    with zipfile.ZipFile(path) as z:
        text = z.read("META-INF/com/android/metadata").decode()
        try:
            otacert = z.read("META-INF/com/android/otacert")
        except KeyError:
            otacert = None
    meta = {}
    for line in text.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            meta[key] = value.strip()
    return meta, otacert


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    p = argparse.ArgumentParser(
        description="Add a full A/B OTA package to a PerleOS update feed.")
    p.add_argument("--ota", required=True, help="full OTA package (zip)")
    p.add_argument("--url", required=True, help="HTTPS download URL of that package")
    p.add_argument("--feed", help="existing feed to add the entry to")
    p.add_argument("--version", required=True,
                   help="ro.perleos.build.version of the build (<major>.<minor>)")
    p.add_argument("--type", default="unofficial", help="ro.lineage.releasetype, lower case")
    p.add_argument("--keep", type=int, default=3, help="newest entries to keep (default 3)")
    p.add_argument("--device", default="j706f", help="ro.lineage.device (default j706f)")
    p.add_argument("--tree", default=os.path.normpath(os.path.join(os.path.dirname(
                       os.path.abspath(__file__)), "..", "..", "..")),
                   help="top of the source tree, for the AOSP test key (default: from this "
                        "script's location)")
    p.add_argument("--out", help="output file (default: stdout)")
    p.add_argument("--allow-test-keys", action="store_true",
                   help="accept a test-key package (local trials only, never published)")
    a = p.parse_args()

    if a.keep < 1:
        sys.exit("error: --keep must be at least 1")
    for f in (a.feed, a.out):
        if f and os.path.basename(f) != a.device + ".json":
            sys.exit(f"error: {f} is not the feed of {a.device} ({a.device}.json)")
    if not re.fullmatch(r"\d+\.\d+", a.version):
        sys.exit(f"error: --version {a.version!r} is not <major>.<minor>")
    url = urllib.parse.urlsplit(a.url)
    if url.scheme != "https":
        sys.exit("error: the Updater only accepts HTTPS URLs")
    filename = os.path.basename(a.ota)
    if url.query or url.fragment or not url.path.endswith("/" + filename):
        sys.exit(f"error: the URL must end with the package name {filename}, "
                 "with no query or fragment")

    meta, otacert = read_package(a.ota)
    if meta.get("ota-type") != "AB":
        sys.exit(f"error: ota-type is {meta.get('ota-type')!r}, not AB")
    if "pre-build" in meta:
        sys.exit("error: incremental package; the feed lists full packages only")
    for key in ("ota-wipe", "ota-downgrade", "spl-downgrade"):
        if meta.get(key) == "yes":
            sys.exit(f"error: {key}=yes; the feed must not offer such a package")
    devices = re.split(r"[,|]", meta.get("pre-device", ""))
    if a.device not in devices:
        sys.exit(f"error: pre-device {meta.get('pre-device')!r} does not name {a.device}")
    if not a.allow_test_keys:
        testkey = os.path.join(a.tree, "build/make/target/product/security/testkey.x509.pem")
        if not os.path.isfile(testkey):
            sys.exit(f"error: {testkey} not found; pass --tree <top of the source tree>")
        with open(testkey, "rb") as f:
            test = pem_body(f.read())
        if otacert is None:
            sys.exit("error: no META-INF/com/android/otacert in the package")
        builds = meta.get("post-build", "").split("|")
        if pem_body(otacert) == test or any(b.endswith("/test-keys") for b in builds):
            sys.exit("error: test-key package; never publish one "
                     "(--allow-test-keys for local trials)")

    property_files = meta["ota-property-files"].split(",")
    names = {t.split(":")[0] for t in property_files}
    if (not all(re.fullmatch(r"[^:,]+:\d+:\d+", t) for t in property_files)
            or not {"payload.bin", "payload_metadata.bin"} <= names):
        sys.exit(f"error: unexpected ota-property-files {meta['ota-property-files']!r}")

    entry = {
        "datetime": int(meta["post-timestamp"]),
        "files": [
            {
                "filename": filename,
                "os_patch_level": meta["post-security-patch-level"],
                "os_sdk_level": int(meta["post-sdk-level"]),
                "ota_property_files": meta["ota-property-files"],
                "sha256": sha256(a.ota),
                "size": os.path.getsize(a.ota),
                "url": a.url,
            }
        ],
        "type": a.type,
        "version": a.version,
    }

    feed = []
    if a.feed:
        with open(a.feed) as f:
            feed = json.load(f)
        if not isinstance(feed, list):
            sys.exit("error: the existing feed is not a JSON list")
    for e in feed:
        old = e["files"][0]
        if old["filename"] == filename and (old["sha256"] != entry["files"][0]["sha256"]
                                            or e["datetime"] != entry["datetime"]):
            sys.exit(f"error: the feed already lists another package named {filename}; "
                     "give each build its own file name")
    feed = [e for e in feed if e["files"][0]["filename"] != filename]
    if any(e["datetime"] == entry["datetime"] for e in feed):
        sys.exit("error: another entry has the same datetime")
    feed.append(entry)
    feed.sort(key=lambda e: e["datetime"], reverse=True)
    kept, dropped = feed[: a.keep], feed[a.keep:]
    if entry not in kept:
        sys.exit(f"error: {filename} is older than the {a.keep} newest entries")
    for e in dropped:
        print(f"dropped: {e['files'][0]['filename']} (delete it from the host)", file=sys.stderr)
    feed = kept

    text = json.dumps(feed, indent=2) + "\n"
    if a.out:
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(a.out)), suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o644)
            os.replace(tmp, a.out)
        except BaseException:
            os.unlink(tmp)
            raise
    else:
        sys.stdout.write(text)


if __name__ == "__main__":
    main()
