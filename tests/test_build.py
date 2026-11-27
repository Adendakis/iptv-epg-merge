"""Offline tests: no network and no Node needed."""
import gzip
import logging
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import build  # noqa: E402
import grab  # noqa: E402

PLAYLIST = (
    '﻿#EXTM3U x-tvg-url="old"\n'
    '#EXTINF:-1 tvg-id="DasErste.de@SD" tvg-logo="http://l/a.png?x=1&y=2" '
    'http-user-agent="A (KHTML, like) B",Das Erste <&>\n'
    "#EXTVLCOPT:http-user-agent=A\n"
    "http://s/1\n"
    '#EXTINF:-1 tvg-id="",No id\n'
    "http://s/2\n"
)


def stamp(hours, offset=0):
    moment = datetime.now(timezone.utc) + timedelta(hours=hours + offset)
    return moment.strftime("%Y%m%d%H%M%S ") + f"{offset:+03d}00"


def xmltv(channel, *programmes):
    body = "".join(
        f'<programme start="{stamp(a, 2)}" stop="{stamp(z, 2)}" channel="{channel}">'
        f"<title>{title} &amp; &lt;x&gt;</title><desc>{'d' * 900}</desc></programme>"
        for a, z, title in programmes)
    return f'<?xml version="1.0"?><tv><channel id="{channel}"/>{body}</tv>'


class TimeWindow(unittest.TestCase):
    def test_two_days_means_until_end_of_tomorrow(self):
        now = datetime(2026, 11, 26, 4, 0, tzinfo=timezone.utc)
        start, end = build.time_window(now, 6, 2)
        self.assertEqual(datetime.fromtimestamp(start, timezone.utc), now - timedelta(hours=6))
        self.assertEqual(datetime.fromtimestamp(end, timezone.utc),
                         datetime(2026, 11, 28, tzinfo=timezone.utc))

    def test_xmltv_time_offsets(self):
        self.assertEqual(build.parse_xmltv_time("20260101010000 +0100"),
                         build.parse_xmltv_time("20260101000000 +0000"))
        self.assertIsNone(build.parse_xmltv_time("garbage"))


class Matching(unittest.TestCase):
    def hits(self, tvg_id, epg_id, **kwargs):
        return [t for t, _ in build.Matcher([tvg_id], **kwargs).candidates(epg_id)]

    def test_names(self):
        self.assertEqual(self.hits("ProSieben.de@HD", "ProSieben.de"), ["ProSieben.de@HD"])
        self.assertEqual(self.hits("ATV.at@SD", "ATV.de"), [])
        self.assertEqual(self.hits("France24.fr@Arabic", "France.24.fr"), [])
        self.assertEqual(self.hits("ITV2.uk@Plus1", "ITV2.uk"), [])
        self.assertEqual(self.hits("TV3.se@DK", "TV3.dk"), ["TV3.se@DK"])

    def test_edition_is_not_matched_by_a_shorter_alias(self):
        aliases = {"CartoonitoCEE.uk": ["Cartoonito"]}
        self.assertEqual(self.hits("CartoonitoCEE.uk@SD", "Cartoonito.uk", aliases=aliases), [])

    def test_manual_map(self):
        self.assertEqual(self.hits("X.qa@A", "Y.net", channel_map={"X.qa@A": "Y.net"}), ["X.qa@A"])

    def test_schedule_key(self):
        key = build.schedule_key
        self.assertEqual(key("X.de@SD"), key("X.de@HD"))
        self.assertNotEqual(key("X.de@SD"), key("X.de@English"))
        self.assertNotEqual(key("TV3.se@DK"), key("TV3.dk@SD"))


class Playlist(unittest.TestCase):
    def test_only_the_header_changes(self):
        header, entries = build.parse_m3u(PLAYLIST)
        out = build.render_playlist(build.enrich_header(header, "https://h/guide.xml.gz"), entries)
        lines = out.splitlines()
        self.assertEqual(lines[0], '#EXTM3U x-tvg-url="https://h/guide.xml.gz" '
                                   'url-tvg="https://h/guide.xml.gz"')
        self.assertEqual(lines[1:], PLAYLIST.splitlines()[1:])


class Cleanup(unittest.TestCase):
    def programme(self, start, stop, title="t"):
        return build.Programme(start, stop, "", title, "", "", "", "", "")

    def test_overlaps_are_cut_and_duplicates_dropped(self):
        result = build.tidy([self.programme(100, 200), self.programme(0, 150),
                             self.programme(100, 200)])
        self.assertEqual([(p.start, p.stop) for p in result], [(0, 100), (100, 200)])

    def listing(self, *titles, names=("a1",)):
        programmes = [self.programme(i, i + 1, t) for i, t in enumerate(titles)]
        return [p.title for p in build.real_listing(programmes, set(names))]

    def test_single_placeholders_are_dropped(self):
        self.assertEqual(self.listing("جدول البرامج غير متاح", "News", "Film"), ["News", "Film"])

    def test_mostly_placeholder_listing_is_rejected(self):
        uhd = "Aktuell keine UHD-Sendung im Programm"
        self.assertEqual(self.listing(uhd, uhd, "GZSZ"), [])

    def test_channel_name_filler_is_rejected(self):
        entry = build.Entry([], "A1TV.at@SD", "A1 TV (1080p) [Geo-blocked]", "", "")
        names = build.own_names(entry.tvg_id, entry)
        self.assertEqual(self.listing("A1 TV", names=names), [])
        self.assertEqual(self.listing("Programación A1 TV", names=names), [])
        self.assertEqual(self.listing("Mr Bean", names=names), ["Mr Bean"])

    def test_same_entry_in_every_slot_is_rejected(self):
        self.assertEqual(self.listing("Watania", "Watania", "Watania"), [])
        slots = [self.programme(0, 1)._replace(episode="1"), self.programme(1, 2)._replace(episode="2")]
        self.assertEqual(build.real_listing(slots, set()), [])
        episodes = [p._replace(desc=f"episode {p.start}") for p in slots]
        self.assertEqual(build.real_listing(episodes, set()), episodes)

    def test_variants_share_the_best_listing(self):
        rich = [self.programme(0, 1, "a"), self.programme(1, 2, "b")]
        poor = [self.programme(0, 1, "x")]
        ids = ["X.it@SD", "X.it@HD", "X.it@FHD", "X.it@English", "X.it@UHD"]
        result = build.unify_variants(
            {"X.it@SD": (1, "poor.com", poor), "X.it@HD": (1, "rich.com", rich)}, ids)
        self.assertEqual({t: s[1] for t, s in result.items()},
                         dict.fromkeys(ids[:3], "rich.com"))

    def test_uhd_is_its_own_channel(self):
        self.assertNotEqual(build.schedule_key("RTL.de@UHD"), build.schedule_key("RTL.de@HD"))
        self.assertEqual(build.Matcher(["RTL.de@SD"]).candidates("RTL.UHD.de"), [])


class NodeRunner(unittest.TestCase):
    def test_grab_starts_at_midnight_with_playlist_ids(self):
        seen = {}

        def fake_run(command, cwd, env, **kwargs):
            seen["date"] = env["CURR_DATE"]
            seen["channels"] = (cwd / "work" / "00000.channels.xml").read_text(encoding="utf-8")
            return mock.Mock(returncode=0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(grab.shutil, "which", return_value="node"), \
                mock.patch.object(grab.subprocess, "run", fake_run):
            run = grab.node_runner(Path(tmp), lambda p, w: {}, days=2, connections=1,
                                   request_timeout_ms=1, batch_timeout=60,
                                   deadline=time.monotonic() + 60)
            run("a.com", [("X.de@HD", grab.Candidate("a.com", "7", "de", "X", False))])
        self.assertTrue(seen["date"].endswith("T00:00:00Z"))
        self.assertIn('xmltv_id="X.de@HD"', seen["channels"])


class FindCandidates(unittest.TestCase):
    def test_exact_and_same_schedule_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp) / "sites" / "a.com"
            site.mkdir(parents=True)
            (site / "a.com.channels.xml").write_text(
                '<channels>'
                '<channel site="a.com" site_id="1" lang="de" xmltv_id="X.de@SD">X</channel>'
                '<channel site="a.com" site_id="2" lang="de" xmltv_id="Y.de@SD">Y</channel>'
                '<channel site="a.com" site_id="3" lang="de" xmltv_id="">none</channel>'
                '</channels>', encoding="utf-8")
            found = grab.find_candidates(Path(tmp), ["X.de@HD", "Y.de@SD", "Z.de@SD"],
                                         build.schedule_key)
        self.assertEqual(set(found), {"X.de@HD", "Y.de@SD"})
        self.assertFalse(found["X.de@HD"][0].exact)
        self.assertTrue(found["Y.de@SD"][0].exact)


class Collect(unittest.TestCase):
    def candidate(self, site, lang="de"):
        return grab.Candidate(site, "1", lang, "n", True)

    def run_collect(self, candidates, runner, **overrides):
        options = {"rounds": 3, "batch_size": 5, "workers": 2, "deadline": time.monotonic() + 60}
        return grab.collect(candidates, runner, lambda t: ["de"], **{**options, **overrides})

    def test_dead_site_is_dropped_and_channels_retried_elsewhere(self):
        candidates = {f"c{i:02}": [self.candidate("dead.com"), self.candidate("ok.com", "en")]
                      for i in range(12)}
        calls = []

        def runner(site, jobs):
            calls.append((site, len(jobs)))
            return ({} if site == "dead.com" else {t: ["p"] for t, _ in jobs}), ""

        guides, results = self.run_collect(candidates, runner)
        self.assertEqual(len(guides), 12)
        self.assertEqual([c for c in calls if c[0] == "dead.com"], [("dead.com", 5)])
        self.assertEqual({r.site: r.got for r in results}, {"ok.com": 12, "dead.com": 0})

    def test_preferred_language_wins(self):
        candidates = {"c": [self.candidate("en.com", "en"), self.candidate("de.com", "de")]}
        guides, _ = self.run_collect(candidates, lambda s, jobs: ({"c": ["p"]}, ""))
        self.assertEqual(guides["c"][0], "de.com")

    def test_nothing_runs_after_the_deadline(self):
        guides, results = self.run_collect({"c": [self.candidate("a.com")]},
                                           lambda s, j: self.fail("ran"), deadline=0)
        self.assertEqual((guides, results), ({}, []))


class EndToEnd(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        patcher = mock.patch.object(build.time, "sleep")  # skip retry backoff
        patcher.start()
        self.addCleanup(patcher.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        (self.tmp / "p.m3u").write_text(PLAYLIST, encoding="utf-8")
        good = xmltv("Das.Erste.de", (-30, -29, "expired"), (-1, 1, "now"), (100, 101, "too far"))
        (self.tmp / "good.xml.gz").write_bytes(gzip.compress(good.encode()))
        (self.tmp / "malformed.xml.gz").write_bytes(gzip.compress(good[: len(good) // 2].encode()))
        (self.tmp / "truncated.xml.gz").write_bytes(gzip.compress(good.encode())[:60])
        (self.tmp / "html.xml.gz").write_bytes(b"<html>rate limited</html>")
        self.out = self.tmp / "public"

    def config(self, *feeds, **extra):
        return {**build.DEFAULTS, "m3u_url": (self.tmp / "p.m3u").as_uri(),
                "pages_base_url": "https://u.github.io/r/",
                "epg_urls": [(self.tmp / f).as_uri() for f in feeds], **extra}

    def test_bad_feeds_are_skipped(self):
        stats = build.build(self.config("malformed.xml.gz", "truncated.xml.gz", "html.xml.gz",
                                        "missing.xml.gz", "good.xml.gz"), self.out)
        self.assertEqual(stats["Channels with guide data"], 1)
        self.assertEqual(sorted(f.name for f in self.out.iterdir()),
                         ["guide.xml.gz", "index.html", "playlist.m3u", "status.html"])
        guide = ET.fromstring(gzip.decompress((self.out / "guide.xml.gz").read_bytes()))
        self.assertEqual(guide.find("channel").get("id"), "DasErste.de@SD")
        programmes = guide.findall("programme")
        self.assertEqual([p.findtext("title") for p in programmes], ["now & <x>"])
        self.assertEqual(programmes[0].get("channel"), "DasErste.de@SD")
        self.assertLessEqual(len(programmes[0].findtext("desc")), 300)
        start_page = (self.out / "index.html").read_text(encoding="utf-8")
        self.assertIn("https://u.github.io/r/guide.xml.gz", start_page)
        self.assertNotIn("playlist.m3u", start_page)  # only the guide is advertised

    def test_failures_keep_the_previous_output(self):
        build.build(self.config("good.xml.gz"), self.out)
        before = (self.out / "guide.xml.gz").read_bytes()
        for config in (self.config("html.xml.gz"),
                       self.config("good.xml.gz", m3u_url=(self.tmp / "no.m3u").as_uri()),
                       self.config("good.xml.gz", country_filter=["zz"])):
            with self.assertRaises(build.BuildError):
                build.build(config, self.out)
            self.assertEqual((self.out / "guide.xml.gz").read_bytes(), before)

    def test_unrelated_folder_is_not_deleted(self):
        self.out.mkdir()
        (self.out / "keep.txt").write_text("x")
        with self.assertRaises(build.BuildError):
            build.build(self.config("good.xml.gz"), self.out)
        self.assertTrue((self.out / "keep.txt").exists())

    def test_uhd_notice_rejects_the_listing_of_a_normal_channel(self):
        shows = ((-1, 1, "Film"), (1, 2, "Show"), (2, 3, "Aktuell keine UHD-Sendung im Programm"))
        (self.tmp / "uhd.xml.gz").write_bytes(gzip.compress(xmltv("Das.Erste.de", *shows).encode()))
        with self.assertRaises(build.BuildError):  # the only listing, so nothing is left
            build.build(self.config("uhd.xml.gz"), self.out)

    def test_grabber_data_beats_the_fallback_feed(self):
        now = int(time.time())
        programme = build.Programme(now, now + 60, "de", "from grabber", "", "", "", "", "")
        grabbed = {"DasErste.de@SD": ("a.com", [programme])}
        with mock.patch.object(build, "run_grabber", return_value=(grabbed, [], 1)):
            stats = build.build(self.config("good.xml.gz"), self.out, self.tmp)
        self.assertEqual((stats["From grabber"], stats["From fallback feeds"]), (1, 0))
        self.assertIn(b"from grabber", gzip.decompress((self.out / "guide.xml.gz").read_bytes()))

    def test_base_url_from_repository_name(self):
        with mock.patch.dict(build.os.environ, {"GITHUB_REPOSITORY": "Foo/Bar"}, clear=True):
            self.assertEqual(build.resolve_base_url(build.DEFAULTS), "https://foo.github.io/Bar")


if __name__ == "__main__":
    unittest.main()
