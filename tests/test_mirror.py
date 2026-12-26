#!/usr/bin/env python3
"""Offline tests for the Whisper Notes mirror logic (no network, no gh)."""

import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import mirror  # noqa: E402

APPCAST = b"""<?xml version="1.0" standalone="yes"?>
<rss xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle" version="2.0">
  <channel>
    <title>WhisperNotes</title>
    <item>
      <title>1.7.2</title>
      <sparkle:version>394</sparkle:version>
      <sparkle:shortVersionString>1.7.2</sparkle:shortVersionString>
      <description sparkle:format="markdown"><![CDATA[# Whisper Notes 1.7.2

Grab it at https://dl.whispernotes.app/WhisperNotes-1.7.2.dmg now.
]]></description>
      <enclosure url="https://dl.whispernotes.app/WhisperNotes-1.7.2.dmg"
                 length="581146726" type="application/octet-stream"
                 sparkle:edSignature="8NmHwQteOWoyecojVEbJ9fuY6rZy8vn9bWVM+3v5Kcz9Mn/l+WcrWSpaImeglFrAtQfLBJYiuWh7+BiYbO/KCg=="/>
    </item>
    <item>
      <title>1.7.0</title>
      <sparkle:version>392</sparkle:version>
      <sparkle:shortVersionString>1.7.0</sparkle:shortVersionString>
      <enclosure url="https://dl.whispernotes.app/WhisperNotes-1.7.0.dmg"
                 length="580825543" type="application/octet-stream"/>
    </item>
  </channel>
</rss>
"""


class ParsingTests(unittest.TestCase):
    def test_parse_sorts_and_reads_fields(self):
        builds = {b.version: b for b in mirror.parse_builds(APPCAST)}
        self.assertEqual(set(builds), {"1.7.2", "1.7.0"})
        latest = builds["1.7.2"]
        self.assertEqual(latest.number, 394)
        self.assertEqual(latest.filename, "WhisperNotes-1.7.2.dmg")
        self.assertEqual(latest.tag, "whispernotes-00000394-v1.7.2")
        self.assertEqual(latest.title, "Whisper Notes 1.7.2 (394)")
        self.assertEqual(latest.length, 581146726)
        self.assertTrue(latest.ed_signature.endswith("KCg=="))

    def test_empty_feed_rejected(self):
        with self.assertRaises(ValueError):
            mirror.parse_builds(b"<rss><channel></channel></rss>")

    def test_foreign_host_entry_dropped(self):
        feed = APPCAST.replace(b"https://dl.whispernotes.app/WhisperNotes-1.7.0.dmg",
                               b"https://evil.example.com/WhisperNotes-1.7.0.dmg")
        versions = {b.version for b in mirror.parse_builds(feed)}
        self.assertEqual(versions, {"1.7.2"})


class UrlValidationTests(unittest.TestCase):
    def test_accepts_official_dmg(self):
        mirror.validate_download_url("https://dl.whispernotes.app/WhisperNotes-1.7.2.dmg")

    def test_rejects_bad_urls(self):
        for url in [
            "http://dl.whispernotes.app/WhisperNotes-1.7.2.dmg",      # not https
            "https://dl.whispernotes.app/WhisperNotes-1.7.2.zip",     # not a dmg
            "https://dl.whispernotes.app/evil/../WhisperNotes-1.dmg",  # path shape
            "https://cdn.whispernotes.app/WhisperNotes-1.7.2.dmg",    # wrong host
            "https://dl.whispernotes.app/WhisperNotes-1.7.2.dmg?x=1",  # query
            "https://user:pw@dl.whispernotes.app/WhisperNotes-1.7.2.dmg",
        ]:
            with self.assertRaises(ValueError, msg=url):
                mirror.validate_download_url(url)

    def test_appcast_url_validation(self):
        mirror.validate_appcast_url("https://dl.whispernotes.app/appcast.xml")
        with self.assertRaises(ValueError):
            mirror.validate_appcast_url("https://dl.whispernotes.app/feed.json")


class StructureTests(unittest.TestCase):
    def test_koly_trailer_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "good.dmg"
            good.write_bytes(b"\x00" * 600 + mirror.KOLY_MAGIC + b"\x00" * 508)
            mirror.verify_dmg_structure(good)  # last 512 bytes start with koly

            bad = Path(tmp) / "bad.dmg"
            bad.write_bytes(b"\x00" * 1024)
            with self.assertRaises(ValueError):
                mirror.verify_dmg_structure(bad)

            tiny = Path(tmp) / "tiny.dmg"
            tiny.write_bytes(b"koly")
            with self.assertRaises(ValueError):
                mirror.verify_dmg_structure(tiny)


class OrderingTests(unittest.TestCase):
    def test_order_timestamp_monotonic(self):
        self.assertEqual(mirror.order_timestamp(0), "1970-01-01T00:00:00Z")
        self.assertLess(mirror.order_timestamp(392), mirror.order_timestamp(394))
        with self.assertRaises(ValueError):
            mirror.order_timestamp(-1)

    def test_mirror_tag_regex(self):
        self.assertTrue(mirror.MIRROR_TAG.fullmatch("whispernotes-00000394-v1.7.2"))
        self.assertIsNone(mirror.MIRROR_TAG.fullmatch("whispernotes-394-v1.7.2"))


class NotesTests(unittest.TestCase):
    def test_release_notes_strip_source_links_and_include_facts(self):
        build = mirror.parse_builds(APPCAST)[0]
        build = next(b for b in mirror.parse_builds(APPCAST) if b.version == "1.7.2")
        notes = mirror.release_notes(build, "deadbeef")
        self.assertIn("SHA-256: `deadbeef`", notes)
        self.assertIn("build `394`", notes)
        self.assertIn("### Changelog", notes)
        self.assertNotIn("https://dl.whispernotes.app/WhisperNotes-1.7.2.dmg", notes)
        self.assertIn("[source link omitted]", notes)


FEED_WITH_169 = b"""<?xml version="1.0" standalone="yes"?>
<rss xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle" version="2.0">
  <channel>
    <title>WhisperNotes</title>
    <item>
      <title>1.7.2</title>
      <sparkle:version>394</sparkle:version>
      <sparkle:shortVersionString>1.7.2</sparkle:shortVersionString>
      <enclosure url="https://dl.whispernotes.app/WhisperNotes-1.7.2.dmg"
                 length="581146726" type="application/octet-stream"/>
    </item>
    <item>
      <title>1.6.9</title>
      <sparkle:version>391</sparkle:version>
      <sparkle:shortVersionString>1.6.9</sparkle:shortVersionString>
      <enclosure url="https://dl.whispernotes.app/WhisperNotes-1.6.9.dmg"
                 length="577945330" type="application/octet-stream"/>
    </item>
  </channel>
</rss>
"""


class ArchiveBuildTests(unittest.TestCase):
    def test_archive_builds_are_well_formed(self):
        builds = mirror.archive_builds()
        self.assertEqual({b.version for b in builds}, set(mirror.ARCHIVE_BUILDS))
        for build in builds:
            mirror.validate_download_url(build.url)
            self.assertEqual(build.length, 0)
            self.assertEqual(build.ed_signature, "")
            number, sha = mirror.ARCHIVE_BUILDS[build.version]
            self.assertEqual(build.number, number)
            self.assertEqual(build.expected_sha256, sha)
            self.assertRegex(sha, r"^[0-9a-f]{64}$")
            self.assertTrue(mirror.MIRROR_TAG.fullmatch(build.tag))

    def test_planned_builds_merges_archives_without_duplicates(self):
        parsed = mirror.parse_builds(FEED_WITH_169)
        saved = mirror.fetch_appcast
        mirror.fetch_appcast = lambda: list(parsed)
        try:
            ordered, latest_tag = mirror.planned_builds(backfill=True)
        finally:
            mirror.fetch_appcast = saved
        by_version = {b.version: b for b in ordered}
        self.assertEqual(len(by_version), len(ordered))
        # 1.6.9 is still listed by the feed, so the appcast entry wins and the
        # archive pin is not duplicated for it.
        self.assertEqual([b.number for b in ordered],
                         sorted((b.number for b in ordered), reverse=True))
        self.assertEqual(by_version["1.6.9"].expected_sha256, "")
        self.assertEqual(by_version["1.6.9"].length, 577945330)
        for version in ("1.6.3", "1.6.5", "1.6.6", "1.6.7", "1.6.8"):
            self.assertEqual(by_version[version].expected_sha256,
                             mirror.ARCHIVE_BUILDS[version][1])
        self.assertEqual(latest_tag, "whispernotes-00000394-v1.7.2")

    def test_non_backfill_publishes_only_latest(self):
        parsed = mirror.parse_builds(APPCAST)
        saved = mirror.fetch_appcast
        mirror.fetch_appcast = lambda: list(parsed)
        try:
            ordered, latest_tag = mirror.planned_builds(backfill=False)
        finally:
            mirror.fetch_appcast = saved
        self.assertEqual([b.tag for b in ordered], [latest_tag])

    def test_check_expected_sha(self):
        build = mirror.Build(version="1.6.9", number=391,
                             url="https://dl.whispernotes.app/WhisperNotes-1.6.9.dmg",
                             length=0, expected_sha256="ABCDEF")
        mirror.check_expected_sha(build, "abcdef")  # case-insensitive match
        unpinned = mirror.Build(version="1.7.2", number=394,
                                url="https://dl.whispernotes.app/WhisperNotes-1.7.2.dmg",
                                length=0)
        mirror.check_expected_sha(unpinned, "anything")  # no pin, no check
        with self.assertRaises(ValueError):
            mirror.check_expected_sha(build, "123456")


class EdSignatureTests(unittest.TestCase):
    def test_disabled_without_key(self):
        saved = mirror.ED_PUBLIC_KEY
        mirror.ED_PUBLIC_KEY = ""
        try:
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "x.dmg"
                path.write_bytes(b"irrelevant")
                mirror.verify_ed_signature(path, "")  # no-op when disabled
        finally:
            mirror.ED_PUBLIC_KEY = saved


if __name__ == "__main__":
    unittest.main()
