#!/usr/bin/env python3
"""Mirror official, unmodified Whisper Notes for macOS builds to GitHub Releases.

The only source of truth is the official Sparkle appcast at
``https://dl.whispernotes.app/appcast.xml``. Every DMG is downloaded straight
from ``dl.whispernotes.app``, checked against the size and (optionally) the
Ed25519 signature the appcast publishes, and uploaded verbatim alongside a
SHA-256 checksum file. Nothing in this repository modifies the application.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

APPCAST = os.environ.get("WN_APPCAST", "https://dl.whispernotes.app/appcast.xml")
# Optional base64 Ed25519 public key (Sparkle SUPublicEDKey). When set, every
# DMG must carry a valid appcast edSignature or the build is rejected.
ED_PUBLIC_KEY = os.environ.get("WN_ED_PUBLIC_KEY", "").strip()

SOURCE_HOST = "dl.whispernotes.app"
SPARKLE = "{http://www.andymatuschak.org/xml-namespaces/sparkle}"
USER_AGENT = "whispernotes-release-mirror/1.0"
MAX_DMG_BYTES = 2_000_000_000

VERSION_RE = re.compile(r"[0-9]+(?:\.[0-9]+){1,3}")
DMG_PATH_RE = re.compile(r"/WhisperNotes-[0-9]+(?:\.[0-9]+){1,3}\.dmg\Z")
MIRROR_TAG = re.compile(r"whispernotes-([0-9]{8})-v[0-9.]+\Z")
ED_DER_PREFIX = bytes.fromhex("302a300506032b6570032100")  # Ed25519 SPKI header
KOLY_MAGIC = b"koly"  # trailer of every UDIF (.dmg) disk image

ORDER_EPOCH = date(1970, 1, 1)
ORDER_LIMIT = date(2099, 12, 31)

# Versions the current appcast no longer lists but dl.whispernotes.app still
# serves by explicit filename. Each SHA-256 was verified locally against the
# Apple-notarized Developer ID build (Identifier com.mazzystar.WhisperMemo,
# "Developer ID Application: SmashMelon LLC (H4N8Z7K4S4)", Gatekeeper
# source=Notarized Developer ID) before being pinned here. The mirror downloads
# from the official source and refuses to publish unless the bytes match.
ARCHIVE_BUILDS: dict[str, tuple[int, str]] = {
    "1.6.3": (379, "37825f73dc1012ca6a0747d573bd54970e22ef88a481885516b53f46c96fb971"),
    "1.6.5": (387, "3ab5c848217057c03ddec2dd0ac3a653ad374637256ff73eb384174c92ff7d64"),
    "1.6.6": (388, "84c5605adfbb3c325543378a4dd324cc748472332e2f19a9dfb85c894ca6fd04"),
    "1.6.7": (389, "34144ee68309a63dd4ac59414122526baa6d856361760351a8207ca8b2a576d0"),
    "1.6.8": (390, "8c1ec3a46166e7c5e93982401e12fe81fa969fbe22a808bf638a6c30f4b4d181"),
    "1.6.9": (391, "a0ba65e35cd3ebed711a2f948165282ec875ff16e543538a152c121dfd4745fd"),
}


@dataclass(frozen=True)
class Build:
    version: str
    number: int
    url: str
    length: int
    ed_signature: str = ""
    changelog: str = ""
    expected_sha256: str = ""

    @property
    def tag(self) -> str:
        return f"whispernotes-{self.number:08d}-v{self.version}"

    @property
    def filename(self) -> str:
        return Path(urllib.parse.urlparse(self.url).path).name

    @property
    def title(self) -> str:
        return f"Whisper Notes {self.version} ({self.number})"


def validate_download_url(url: str) -> None:
    parsed = urllib.parse.urlparse(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname != SOURCE_HOST
        or parsed.port is not None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or not DMG_PATH_RE.fullmatch(parsed.path)
    ):
        raise ValueError("Unexpected official download URL")


def validate_appcast_url(url: str) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != SOURCE_HOST or not parsed.path.endswith(".xml"):
        raise ValueError("Invalid appcast URL")


def parse_builds(data: bytes) -> list[Build]:
    root = ET.fromstring(data)
    builds: dict[str, Build] = {}
    for item in root.findall("./channel/item"):
        enclosure = item.find("enclosure")
        if enclosure is None:
            continue
        url = enclosure.get("url", "")
        number = (
            enclosure.get(f"{SPARKLE}version")
            or item.findtext(f"{SPARKLE}version")
            or ""
        ).strip()
        version = (
            enclosure.get(f"{SPARKLE}shortVersionString")
            or item.findtext(f"{SPARKLE}shortVersionString")
            or (item.findtext("title") or "").strip()
        )
        if not url or not number.isdecimal() or not VERSION_RE.fullmatch(version):
            continue
        try:
            validate_download_url(url)
        except ValueError:
            continue
        length = enclosure.get("length", "")
        description = item.find("description")
        build = Build(
            version=version,
            number=int(number),
            url=url,
            length=int(length) if length.isdecimal() else 0,
            ed_signature=enclosure.get(f"{SPARKLE}edSignature", ""),
            changelog=(description.text or "").strip() if description is not None else "",
        )
        # Keep the first (newest) entry when the feed repeats a build number.
        builds.setdefault(build.tag, build)
    if not builds:
        raise ValueError("No valid builds found in the appcast")
    return list(builds.values())


def fetch_appcast() -> list[Build]:
    validate_appcast_url(APPCAST)
    request = urllib.request.Request(APPCAST, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:
        return parse_builds(response.read())


def verify_ed_signature(path: Path, signature_b64: str) -> None:
    if not ED_PUBLIC_KEY:
        return
    try:
        key = base64.b64decode(ED_PUBLIC_KEY, validate=True)
    except ValueError as exc:  # binascii.Error subclasses ValueError
        raise ValueError("Invalid WN_ED_PUBLIC_KEY") from exc
    if len(key) != 32:
        raise ValueError("Invalid WN_ED_PUBLIC_KEY length")
    if not signature_b64:
        raise ValueError("Appcast entry has no edSignature to verify")
    try:
        signature = base64.b64decode(signature_b64, validate=True)
    except ValueError as exc:  # binascii.Error subclasses ValueError
        raise ValueError("Invalid edSignature encoding") from exc
    with tempfile.TemporaryDirectory(prefix="wn-verify-") as temporary:
        workspace = Path(temporary)
        pem = workspace / "key.pem"
        der = ED_DER_PREFIX + key
        pem.write_text(
            "-----BEGIN PUBLIC KEY-----\n"
            + "\n".join(re.findall(".{1,64}", base64.b64encode(der).decode()))
            + "\n-----END PUBLIC KEY-----\n",
            encoding="ascii",
        )
        sigfile = workspace / "sig.bin"
        sigfile.write_bytes(signature)
        result = subprocess.run(
            ["openssl", "pkeyutl", "-verify", "-pubin", "-inkey", str(pem),
             "-rawin", "-in", str(path), "-sigfile", str(sigfile)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )
    if result.returncode != 0:
        raise ValueError("Ed25519 signature verification failed")


def check_expected_sha(build: Build, digest_hex: str) -> None:
    if build.expected_sha256 and digest_hex.lower() != build.expected_sha256.lower():
        raise ValueError(f"SHA-256 mismatch for {build.filename}")


def download(build: Build, destination: Path) -> str:
    validate_download_url(build.url)
    request = urllib.request.Request(build.url, headers={"User-Agent": USER_AGENT})
    digest = hashlib.sha256()
    size = 0
    with urllib.request.urlopen(request, timeout=120) as response, destination.open("wb") as output:
        validate_download_url(response.geturl())
        while chunk := response.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_DMG_BYTES:
                raise ValueError(f"DMG exceeds {MAX_DMG_BYTES} bytes")
            output.write(chunk)
            digest.update(chunk)
    digest_hex = digest.hexdigest()
    if build.length and size != build.length:
        raise ValueError(f"Size mismatch: appcast says {build.length}, downloaded {size}")
    check_expected_sha(build, digest_hex)
    verify_dmg_structure(destination)
    # Pinned archive builds carry no appcast edSignature; their SHA-256 pin is
    # the integrity guarantee, so the optional EdDSA check does not apply.
    if build.ed_signature or not build.expected_sha256:
        verify_ed_signature(destination, build.ed_signature)
    return digest_hex


def verify_dmg_structure(path: Path) -> None:
    if path.stat().st_size < 512:
        raise ValueError("File is too small to be a DMG")
    with path.open("rb") as handle:
        handle.seek(-512, os.SEEK_END)
        if handle.read(4) != KOLY_MAGIC:
            raise ValueError("Missing UDIF koly trailer; not a valid DMG")


def gh_json(endpoint: str, *args: str) -> dict:
    return json.loads(subprocess.check_output(["gh", "api", endpoint, *args], text=True))


def list_releases(repo: str) -> list[dict]:
    releases: list[dict] = []
    page = 1
    while True:
        batch = json.loads(subprocess.check_output(
            ["gh", "api", f"repos/{repo}/releases?per_page=100&page={page}"], text=True))
        releases.extend(batch)
        if len(batch) < 100:
            return releases
        page += 1


def order_timestamp(number: int) -> str:
    # GitHub orders same-day releases by title, so give each build its own day.
    if not 0 <= number <= (ORDER_LIMIT - ORDER_EPOCH).days:
        raise ValueError("Build is outside GitHub's release ordering date range")
    return f"{ORDER_EPOCH + timedelta(days=number)}T00:00:00Z"


def release_commit(repo: str, ref: str) -> dict:
    return gh_json(f"repos/{repo}/commits/{ref}", "--jq",
                   "{sha, tree: .commit.tree.sha}")


def create_order_anchor(repo: str, number: int, parent: dict) -> str:
    stamp = order_timestamp(number)
    result = gh_json(
        f"repos/{repo}/git/commits", "-X", "POST",
        "-f", f"message=release order anchor: build {number}",
        "-f", f"tree={parent['tree']}", "-f", f"parents[]={parent['sha']}",
        "-f", "author[name]=whispernotes-release-sort",
        "-f", "author[email]=noreply@users.noreply.github.com",
        "-f", f"author[date]={stamp}",
        "-f", "committer[name]=whispernotes-release-sort",
        "-f", "committer[email]=noreply@users.noreply.github.com",
        "-f", f"committer[date]={stamp}",
    )
    return result["sha"]


def uploaded_assets(release: dict) -> set[str]:
    return {a.get("name", "") for a in release.get("assets", []) if a.get("state") == "uploaded"}


def release_is_complete(release: dict, build: Build) -> bool:
    return not release.get("draft") and {build.filename, "SHA256SUMS.txt"}.issubset(uploaded_assets(release))


def release_notes(build: Build, checksum: str) -> str:
    lines = [
        "Official, unmodified Whisper Notes for macOS disk image, mirrored from "
        f"`{SOURCE_HOST}`.",
        "",
        f"- Version: `{build.version}` (build `{build.number}`)",
        "- Requirements: Apple Silicon (arm64), macOS 14.0 or later",
        f"- SHA-256: `{checksum}`",
    ]
    if build.length:
        lines.append(f"- Size: `{build.length}` bytes")
    if build.ed_signature:
        lines.append(f"- Sparkle EdDSA signature: `{build.ed_signature}`")
    lines.append("")
    lines.append("Verify the download:")
    lines.append("")
    lines.append("```sh")
    lines.append("shasum -a 256 -c --ignore-missing SHA256SUMS.txt")
    lines.append("```")
    if build.changelog:
        body = build.changelog
        body = re.sub(rf"\]\(https?://{re.escape(SOURCE_HOST)}/[^)]*\)", "]", body)
        body = re.sub(rf"https?://{re.escape(SOURCE_HOST)}/\S+", "[source link omitted]", body)
        lines += ["", "<!-- changelog:start -->", "### Changelog", "", body, "<!-- changelog:end -->"]
    return "\n".join(lines) + "\n"


def publish(repo: str, build: Build, latest_tag: str) -> None:
    with tempfile.TemporaryDirectory(prefix="whispernotes-release-") as temporary:
        directory = Path(temporary)
        asset = directory / build.filename
        checksum = download(build, asset)
        checksums = directory / "SHA256SUMS.txt"
        checksums.write_text(f"{checksum}  {asset.name}\n", encoding="utf-8")
        notes = directory / "RELEASE_NOTES.md"
        notes.write_text(release_notes(build, checksum), encoding="utf-8")
        anchor = create_order_anchor(repo, build.number, release_commit(repo, "HEAD"))
        subprocess.run(
            ["gh", "release", "create", build.tag,
             "--repo", repo, "--target", anchor,
             "--title", build.title, "--notes-file", str(notes),
             "--latest" if build.tag == latest_tag else "--latest=false",
             str(asset), str(checksums)],
            check=True,
        )


def archive_builds() -> list[Build]:
    """Builds that dropped out of the appcast but are still served by filename.

    Each carries the SHA-256 pinned in ``ARCHIVE_BUILDS``; ``length`` stays 0
    because the appcast no longer publishes it, so the hash pin is the only
    byte-level guarantee besides the koly/structure check.
    """
    builds = []
    for version, (number, sha256) in sorted(ARCHIVE_BUILDS.items()):
        builds.append(Build(
            version=version,
            number=number,
            url=f"https://{SOURCE_HOST}/WhisperNotes-{version}.dmg",
            length=0,
            expected_sha256=sha256,
        ))
    return builds


def planned_builds(backfill: bool) -> tuple[list[Build], str]:
    builds = fetch_appcast()
    listed = {build.version for build in builds}
    builds += [build for build in archive_builds() if build.version not in listed]
    latest = max(builds, key=lambda build: build.number)
    candidates = builds if backfill else [latest]
    ordered = sorted(candidates, key=lambda build: -build.number)
    return ordered, latest.tag


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backfill", action="store_true",
                        help="Mirror every version in the appcast, not only the newest")
    parser.add_argument("--max-per-run", type=int, default=8)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.max_per_run <= 128:
        parser.error("--max-per-run must be between 1 and 128")
    repo = os.environ.get("GITHUB_REPOSITORY", "LOVECHEN/whispernotes-release")

    try:
        candidates, latest_tag = planned_builds(args.backfill)
    except Exception as exc:
        print(f"Discovery failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    mirrored = {} if args.dry_run else {r["tag_name"]: r for r in list_releases(repo)}
    pending = [b for b in candidates
               if b.tag not in mirrored or not release_is_complete(mirrored[b.tag], b)]
    print(f"Discovered {len(candidates)} builds; {len(pending)} not mirrored", flush=True)

    if args.dry_run:
        for build in pending[:args.max_per_run]:
            print(build.tag)
        return 0

    published = 0
    failures = 0
    for build in pending:
        if published >= args.max_per_run:
            break
        if build.tag in mirrored:
            print(f"Skipping incomplete existing release {build.tag}; delete it to re-mirror",
                  file=sys.stderr, flush=True)
            continue
        try:
            publish(repo, build, latest_tag)
            published += 1
            print(f"Published {build.tag} ({published}/{args.max_per_run})", flush=True)
        except urllib.error.HTTPError as exc:
            failures += 1
            print(f"Failed {build.tag}: HTTP {exc.code}", file=sys.stderr, flush=True)
        except Exception as exc:
            failures += 1
            print(f"Failed {build.tag}: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)

    print(f"Published {published}; remaining {len(pending) - published}; failures {failures}", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
