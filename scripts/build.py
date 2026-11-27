#!/usr/bin/env python3
"""Build an IPTV playlist plus one matching XMLTV guide for static hosting.

Outputs, under public/:
    playlist.m3u    source playlist with the guide URL in its #EXTM3U header
    guide.xml.gz    one XMLTV guide: only playlist channels, ids equal to tvg-id
    index.html      build status page

Guide data comes from two places:
  1. the iptv-org/epg grabber (--grabber DIR), which knows the playlist's ids;
  2. epgshare01 feeds as a fallback. Their ids differ ("Das.Erste.de" vs
     "DasErste.de@SD"), so those are matched on normalised name plus country.
Standard library only.
"""
from __future__ import annotations

import argparse
import gzip
import html
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable, NamedTuple
from xml.sax.saxutils import escape, quoteattr

import grab

log = logging.getLogger("build")

REPO_ROOT = Path(__file__).resolve().parent.parent
USER_AGENT = "iptv-epg-merge/1.0 (static EPG builder)"
LOCAL_BASE_URL = "http://localhost:8000"

DEFAULTS = {
    "m3u_url": "https://iptv-org.github.io/iptv/index.m3u",
    "pages_base_url": "",
    "guide_days": 2,
    "past_hours_keep": 2,
    "desc_max_chars": 300,
    "country_filter": [],
    "max_public_mb": 900,
    # grabber (used with --grabber)
    "grab_languages": ["en", "de", "fr", "ar"],
    "grab_skip_sites": [],
    "grab_rounds": 3,
    "grab_batch_size": 50,
    "grab_workers": 8,
    "grab_connections": 4,
    "grab_request_timeout_ms": 15000,
    "grab_batch_timeout_seconds": 600,
    "grab_budget_minutes": 120,
    # fallback feeds
    "epg_urls": [],
    "channels_db_url": "",
    "channel_map": {},
}


class BuildError(Exception):
    """Fatal problem: abort so the previously deployed site stays in place."""


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

def load_config(path: Path) -> dict:
    try:
        user = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise BuildError(f"cannot read config {path}: {exc}") from exc
    unknown = sorted(set(user) - set(DEFAULTS))
    if unknown:
        log.warning("ignoring unknown config keys: %s", ", ".join(unknown))
    return {**DEFAULTS, **user}


def resolve_base_url(cfg: dict) -> str:
    """PAGES_BASE_URL env > config > derived from GITHUB_REPOSITORY > localhost."""
    url = os.environ.get("PAGES_BASE_URL") or cfg["pages_base_url"]
    if not url and "/" in os.environ.get("GITHUB_REPOSITORY", ""):
        owner, repo = os.environ["GITHUB_REPOSITORY"].split("/", 1)
        host = f"{owner.lower()}.github.io"
        url = f"https://{host}" if repo.lower() == host else f"https://{host}/{repo}"
    if not url:
        log.warning("no Pages URL configured; using %s", LOCAL_BASE_URL)
        url = LOCAL_BASE_URL
    return url.rstrip("/")


def time_window(now: datetime, past_hours: float, guide_days: int) -> tuple[int, int]:
    """From a few hours ago to the end of the last guide day (UTC; 2 = today and tomorrow)."""
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return (int((now - timedelta(hours=past_hours)).timestamp()),
            int((midnight + timedelta(days=guide_days)).timestamp()))


# --------------------------------------------------------------------------
# Downloading
# --------------------------------------------------------------------------

def download(url: str, dest: Path, *, retries: int = 3, timeout: int = 60,
             max_seconds: int = 600) -> Path:
    """Stream url to dest, retrying transient failures with backoff."""
    for attempt in range(1, retries + 1):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            started = time.monotonic()
            received = 0
            with urllib.request.urlopen(request, timeout=timeout) as resp, dest.open("wb") as out:
                expected = resp.headers.get("Content-Length")
                while chunk := resp.read(1 << 20):
                    out.write(chunk)
                    received += len(chunk)
                    if time.monotonic() - started > max_seconds:
                        raise TimeoutError(f"exceeded {max_seconds}s")
            if expected and received != int(expected):
                raise OSError(f"truncated: got {received} of {expected} bytes")
            log.info("downloaded %s (%.1f MB)", url, received / 1e6)
            return dest
        except Exception as exc:  # network stack raises many unrelated types
            permanent = isinstance(exc, urllib.error.HTTPError) and exc.code in (401, 403, 404, 410)
            if permanent or attempt == retries:
                dest.unlink(missing_ok=True)
                raise
            delay = 5 * 2 ** (attempt - 1)
            log.warning("attempt %d/%d failed for %s: %s; retrying in %ds",
                        attempt, retries, url, exc, delay)
            time.sleep(delay)
    raise AssertionError("unreachable")


# --------------------------------------------------------------------------
# M3U
# --------------------------------------------------------------------------

TVG_ID_RE = re.compile(r'(?<![\w-])tvg-id="([^"]*)"')
ATTR_RE = re.compile(r'([\w-]+)="([^"]*)"')
# Everything up to the first comma that is not inside a quoted attribute.
EXTINF_SPLIT_RE = re.compile(r'^((?:[^",]|"[^"]*")*),(.*)$')


@dataclass
class Entry:
    lines: list[str]          # #EXTINF, any #EXTVLCOPT etc., then the stream URL
    tvg_id: str
    name: str
    logo: str
    group: str


def parse_m3u(text: str) -> tuple[str, list[Entry]]:
    """Return (header line, entries). Every line of an entry is preserved."""
    header = "#EXTM3U"
    entries: list[Entry] = []
    block: list[str] = []
    for line in text.lstrip("﻿").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#EXTM3U"):
            header = stripped
        elif stripped.startswith("#EXTINF"):
            block = [stripped]  # drops a preceding entry that never got a URL
        elif block:
            block.append(stripped)
            if not stripped.startswith("#"):
                entries.append(_make_entry(block))
                block = []
    return header, entries


def _make_entry(lines: list[str]) -> Entry:
    info = lines[0]
    attrs = dict(ATTR_RE.findall(info))
    split = EXTINF_SPLIT_RE.match(info)
    name = (split.group(2) if split else info.rsplit(",", 1)[-1]).strip()
    match = TVG_ID_RE.search(info)
    return Entry(lines=lines, tvg_id=match.group(1).strip() if match else "", name=name,
                 logo=attrs.get("tvg-logo", ""), group=attrs.get("group-title", ""))


def filter_by_country(entries: list[Entry], wanted: Iterable[str]) -> list[Entry]:
    """Keep entries whose tvg-id country code or group-title is listed."""
    wanted = {w.strip().casefold() for w in wanted if w.strip()}
    if not wanted:
        return entries
    kept = []
    for entry in entries:
        cc = split_tvg_id(entry.tvg_id)[1]
        groups = {g.strip().casefold() for g in entry.group.split(";")}
        if cc in wanted or groups & wanted:
            kept.append(entry)
    return kept


def enrich_header(header: str, guide_url: str) -> str:
    """Point the header at our guide (both spellings), keeping other attributes."""
    rest = re.sub(r'\s+(?:x-tvg-url|url-tvg)="[^"]*"', "", header[len("#EXTM3U"):]).rstrip()
    return f'#EXTM3U x-tvg-url="{guide_url}" url-tvg="{guide_url}"{rest}'


def render_playlist(header: str, entries: list[Entry]) -> str:
    return "\n".join([header, *(line for entry in entries for line in entry.lines)]) + "\n"


# --------------------------------------------------------------------------
# Channel identity and name matching
# --------------------------------------------------------------------------

TIER_MANUAL, TIER_EXACT, TIER_NAME, TIER_ALIAS, TIER_REGIONAL = range(5)
TIER_LABELS = ("manual", "exact", "name", "alias", "regional")

# Guides filed under one country code that cover a whole region: epgshare01 AE1
# tags pan-Arab channels ".ae" whatever their home country is.
REGIONAL_GUIDES = {
    "ae": ("bh", "dj", "dz", "eg", "iq", "jo", "km", "kw", "lb", "ly", "ma",
           "mr", "om", "ps", "qa", "sa", "sd", "so", "sy", "tn", "ye"),
}

# Picture-quality tags that do not change the schedule. UHD and 4K are not among
# them: such channels often broadcast their own programme.
QUALITY_TOKENS = {"hd", "sd", "fhd", "720p", "1080p"}
# Words naming a regional edition, which has its own schedule.
EDITION_RE = re.compile(r"CEE|MENA|EMEA|Africa|Asia(?!n)|Europe|LatinAmerica|MiddleEast|Nordic|Adria|Balkan")
CAMEL_RE = re.compile(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
# @feed values that mean "the normal national feed" for a given country.
HOME_FEEDS = {
    "at": {"austria", "dach"}, "br": {"brazil"}, "ch": {"switzerland", "schweiz", "dach"},
    "de": {"germany", "german", "dach"}, "es": {"spain", "spanish"}, "fr": {"france", "french"},
    "in": {"india"}, "it": {"italy"}, "pl": {"poland", "polska"}, "ro": {"romania"},
    "uk": {"gb"}, "us": {"usa", "unitedstates"},
}


def name_key(name: str) -> str:
    """Comparable form of a channel name: no case, accents, punctuation or quality tags."""
    text = CAMEL_RE.sub(" ", name)
    text = re.sub(r"\[[^\]]*\]", " ", text)
    text = unicodedata.normalize("NFKD", text)
    text = re.sub(r"[̀-ͯ]", "", text).casefold()
    text = text.replace("&", " and ").replace("+", " plus ")
    cleaned = "".join(c if c.isalnum() or unicodedata.category(c)[0] == "M" else " " for c in text)
    return "".join(t for t in cleaned.split() if t not in QUALITY_TOKENS)


def split_tvg_id(tvg_id: str) -> tuple[str, str, str]:
    """'France24.fr@Arabic' -> ('France24', 'fr', 'Arabic').

    The returned variant is empty when the @feed does not change the schedule
    (quality tags, home-country names). A two-letter feed such as @DK selects
    that country's edition instead.
    """
    base, _, variant = tvg_id.partition("@")
    match = re.match(r"^(.*)\.([a-z]{2})$", base, re.I)
    name, cc = (match.group(1), match.group(2).lower()) if match else (base, "")
    variant = re.sub(r"(?:FHD|(?<!U)HD|SD|720p|1080p)$", "", variant)
    folded = variant.casefold()
    if folded == cc or folded in ("east", "main") or folded in HOME_FEEDS.get(cc, ()):
        variant = ""
    elif len(variant) == 2 and variant.isalpha() and variant.isupper():
        cc = "uk" if variant == "GB" else folded
        variant = ""
    return name, cc, variant


def schedule_key(tvg_id: str) -> tuple[str, str, str]:
    """Ids with the same key broadcast the same schedule (X@SD and X@HD)."""
    _, cc, variant = split_tvg_id(tvg_id)
    return tvg_id.partition("@")[0].casefold(), cc, variant.casefold()


def split_epg_id(epg_id: str) -> tuple[str, str]:
    """'Paramount.Network.HD.us2' -> ('Paramount.Network.HD', 'us')."""
    match = re.match(r"^(.*)\.([a-z]{2})(?:\d+|_locals\d*)?$", epg_id, re.I)
    return (match.group(1), match.group(2).lower()) if match else (epg_id, "")


class Matcher:
    """Decides which fallback-feed channel ids could belong to which tvg-ids."""

    def __init__(self, tvg_ids: Iterable[str], aliases: dict[str, list[str]] | None = None,
                 channel_map: dict[str, str] | None = None):
        aliases = aliases or {}
        self._manual: dict[str, list[str]] = {}
        self._exact: dict[str, list[str]] = {}
        self._named: dict[tuple[str, str], dict[str, int]] = {}
        self._cache: dict[str, list[tuple[str, int]]] = {}
        manual_targets = channel_map or {}
        for tvg_id in tvg_ids:
            if tvg_id in manual_targets:
                # A manual mapping overrides all automatic matching.
                self._manual.setdefault(manual_targets[tvg_id], []).append(tvg_id)
                continue
            self._exact.setdefault(tvg_id.casefold(), []).append(tvg_id)
            name, cc, variant = split_tvg_id(tvg_id)
            if not cc:
                continue
            self._add_name(name, variant, cc, tvg_id, TIER_NAME)
            editions = [m.casefold() for m in EDITION_RE.findall(name)]
            for alias in aliases.get(tvg_id.partition("@")[0], []):
                # An alias that drops "CEE", "Africa", ... would pick up the main edition's schedule.
                if all(edition in name_key(alias) for edition in editions):
                    self._add_name(alias, variant, cc, tvg_id, TIER_ALIAS)

    def _add_name(self, name: str, variant: str, cc: str, tvg_id: str, tier: int) -> None:
        key = name_key(f"{name} {variant}")
        if not key or (variant and key == name_key(name)):
            return
        bucket = self._named.setdefault((key, cc), {})
        bucket[tvg_id] = min(tier, bucket.get(tvg_id, tier))

    def candidates(self, epg_id: str) -> list[tuple[str, int]]:
        """(tvg_id, tier) pairs that this EPG channel could serve."""
        cached = self._cache.get(epg_id)
        if cached is None:
            found: dict[str, int] = {t: TIER_MANUAL for t in self._manual.get(epg_id, [])}
            for tvg_id in self._exact.get(epg_id.casefold(), []):
                found.setdefault(tvg_id, TIER_EXACT)
            name, cc = split_epg_id(epg_id)
            if cc and (key := name_key(name)):
                for tvg_id, tier in self._named.get((key, cc), {}).items():
                    found.setdefault(tvg_id, tier)
                for region_cc in REGIONAL_GUIDES.get(cc, ()):
                    for tvg_id in self._named.get((key, region_cc), {}):
                        found.setdefault(tvg_id, TIER_REGIONAL)
            cached = self._cache[epg_id] = list(found.items())
        return cached


def load_aliases(url: str, workdir: Path) -> dict[str, list[str]]:
    """channel id -> [name, *alt_names] from the iptv-org database (optional)."""
    if not url:
        return {}
    try:
        path = download(url, workdir / "channels.json")
        data = json.loads(path.read_text(encoding="utf-8"))
        return {c["id"]: [c.get("name") or "", *(c.get("alt_names") or [])] for c in data}
    except Exception as exc:  # optional data: any failure only costs some matches
        log.warning("channel database unavailable, matching on ids only: %s", exc)
        return {}


# --------------------------------------------------------------------------
# XMLTV input
# --------------------------------------------------------------------------

class Programme(NamedTuple):
    start: int   # UTC epoch seconds
    stop: int
    lang: str
    title: str
    sub_title: str
    desc: str
    category: str
    episode: str
    episode_system: str


XMLTV_TIME_RE = re.compile(r"^\s*(\d{12}(?:\d{2})?)\s*(?:([+-])(\d{2}):?(\d{2}))?")
# Titles that only say there is no listing.
PLACEHOLDER_RE = re.compile(
    r"unknown|no data|no information( available)?|to be announced|tv guide is not available|"
    r"no programme available now\..*|programa a determinar|(aktuell )?keine uhd-sendung.*|"
    r"جدول البرامج غير متاح", re.IGNORECASE)
# Only a UHD channel's listing says this; on any other channel the listing is the wrong one.
UHD_NOTICE_RE = re.compile(r"(aktuell )?keine uhd-sendung.*", re.IGNORECASE)
UHD_ID_RE = re.compile(r"UHD|4K", re.IGNORECASE)
# "Programación X TV" on channel "X TV" says no more than the channel name.
FILLER_PREFIX_RE = re.compile(r"^(programación|programação|programming)\s+", re.IGNORECASE)


def parse_xmltv_time(value: str | None) -> int | None:
    """'20261126004800 +0100' -> UTC epoch seconds; None if unparseable."""
    match = XMLTV_TIME_RE.match(value or "")
    if not match:
        return None
    digits, sign, hours, minutes = match.groups()
    try:
        moment = datetime(int(digits[:4]), int(digits[4:6]), int(digits[6:8]), int(digits[8:10]),
                          int(digits[10:12]), int(digits[12:14] or 0), tzinfo=timezone.utc)
    except ValueError:
        return None
    offset = 0
    if sign:
        offset = (int(hours) * 3600 + int(minutes) * 60) * (1 if sign == "+" else -1)
    return int(moment.timestamp()) - offset


def format_xmltv_time(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y%m%d%H%M%S +0000")


def _text(elem: ET.Element, tag: str, limit: int = 0) -> str:
    text = (elem.findtext(tag) or "").replace("\\n", " ")  # feeds contain literal "\n"
    text = " ".join(text.split())
    if limit and len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def parse_xmltv(path: Path, wants: Callable[[str], object], window: tuple[int, int],
                desc_max: int) -> dict[str, list[Programme]]:
    """Stream an XMLTV file (gzipped or plain): in-window programmes of wanted channels.

    Raises on corrupt input so a half-read file is discarded as a whole.
    """
    earliest, latest = window
    found: dict[str, list[Programme]] = {}
    with path.open("rb") as probe:
        gzipped = probe.read(2) == b"\x1f\x8b"
    with (gzip.open(path, "rb") if gzipped else path.open("rb")) as stream:
        context = ET.iterparse(stream, events=("start", "end"))
        _, root = next(context)
        if root.tag != "tv":
            raise ValueError(f"not an XMLTV document (root <{root.tag}>)")
        for event, elem in context:
            if event != "end" or elem.tag not in ("channel", "programme"):
                continue
            if elem.tag == "programme":
                channel = elem.get("channel", "")
                if wants(channel):
                    start = parse_xmltv_time(elem.get("start"))
                    stop = parse_xmltv_time(elem.get("stop"))
                    if (start is not None and stop is not None and stop > start
                            and stop > earliest and start < latest):
                        found.setdefault(channel, []).append(_read_programme(elem, start, stop, desc_max))
            root.clear()  # release processed elements to keep memory flat
    return found


def _read_programme(elem: ET.Element, start: int, stop: int, desc_max: int) -> Programme:
    title = elem.find("title")
    episode = elem.find("episode-num")
    return Programme(
        start=start,
        stop=stop,
        lang=sys.intern(title.get("lang", "") if title is not None else ""),
        title=_text(elem, "title") or "Unknown",
        sub_title=_text(elem, "sub-title", desc_max),
        desc=_text(elem, "desc", desc_max) if desc_max else "",
        category=sys.intern(_text(elem, "category")),
        episode=_text(elem, "episode-num"),
        episode_system=sys.intern(episode.get("system", "") if episode is not None else ""),
    )


def own_names(tvg_id: str, entry: Entry) -> set[str]:
    """Keys under which a programme title is just the channel naming itself."""
    shown = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", entry.name)  # drops "(1080p)", "[Geo-blocked]"
    return {name_key(shown), name_key(split_tvg_id(tvg_id)[0])} - {""}


def real_listing(programmes: list[Programme], names: set[str]) -> list[Programme]:
    """The programmes that carry information; empty if the listing is only filler.

    A listing that is mostly "no programme" text is rejected as a whole: it is
    usually the wrong channel, and rejecting it lets another source fill the
    channel. So is a listing whose every slot reads the same (title, sub-title
    and description; episode numbers are often just timestamps), and one whose
    only title is the channel's name.
    """
    real = [p for p in programmes if not PLACEHOLDER_RE.fullmatch(p.title)]
    if len(real) * 2 < len(programmes):
        return []
    if len({p.start for p in real}) > 1 and len({(p.title, p.sub_title, p.desc) for p in real}) == 1:
        return []
    titles = {p.title for p in real}
    if len(titles) == 1 and name_key(FILLER_PREFIX_RE.sub("", titles.pop())) in names:
        return []
    return real


def unify_variants(chosen: dict[str, tuple[int, str, list[Programme]]],
                   tvg_ids: Iterable[str]) -> dict[str, tuple[int, str, list[Programme]]]:
    """Give ids with the same schedule_key (X@SD, X@HD) one shared listing.

    chosen maps tvg_id -> (priority, source label, programmes). The lowest
    priority wins, then the listing with the most different titles.
    """
    best: dict[tuple, tuple[tuple, tuple]] = {}
    for tvg_id, source in chosen.items():
        priority, _, items = source
        rank = (priority, -len({p.title for p in items}), -len(items), tvg_id)
        key = schedule_key(tvg_id)
        if key not in best or rank < best[key][0]:
            best[key] = (rank, source)
    return {t: best[key][1] for t in tvg_ids if (key := schedule_key(t)) in best}


def tidy(programmes: list[Programme]) -> list[Programme]:
    """Sort by start, drop duplicate start times and cut overlaps at the next start."""
    unique: dict[int, Programme] = {}
    for item in sorted(programmes, key=lambda p: (p.start, p.stop)):
        unique.setdefault(item.start, item)
    ordered = list(unique.values())
    for i in range(len(ordered) - 1):
        if ordered[i].stop > ordered[i + 1].start:
            ordered[i] = ordered[i]._replace(stop=ordered[i + 1].start)
    return ordered


# --------------------------------------------------------------------------
# Guide sources
# --------------------------------------------------------------------------

def run_grabber(cfg: dict, grabber_dir: Path, tvg_ids: Iterable[str], window: tuple[int, int],
                listing: Callable[[str, list[Programme]], list[Programme]],
                ) -> tuple[dict, list[grab.SiteResult], int]:
    """({tvg_id: (site, programmes)}, per-site results, channels the grabber knows)."""
    if not (grabber_dir / "scripts" / "commands" / "epg" / "grab.ts").is_file():
        raise BuildError(f"{grabber_dir} is not a checkout of iptv-org/epg")
    candidates = grab.find_candidates(grabber_dir, tvg_ids, schedule_key, cfg["grab_skip_sites"])
    log.info("grabber lists %d of the playlist's channels", len(candidates))
    deadline = time.monotonic() + cfg["grab_budget_minutes"] * 60

    def parse(path: Path, wanted: set[str]) -> dict:
        found = parse_xmltv(path, wanted.__contains__, window, cfg["desc_max_chars"])
        # Filler-only listings count as "no data", so the channel is retried elsewhere.
        return {t: real for t, items in found.items() if (real := listing(t, items))}

    def languages_for(tvg_id: str) -> list[str]:
        own = grab.COUNTRY_LANGUAGES.get(split_tvg_id(tvg_id)[1])
        return [*([own] if own else []), *cfg["grab_languages"]]

    try:
        runner = grab.node_runner(
            grabber_dir, parse, days=cfg["guide_days"], connections=cfg["grab_connections"],
            request_timeout_ms=cfg["grab_request_timeout_ms"],
            batch_timeout=cfg["grab_batch_timeout_seconds"], deadline=deadline)
    except OSError as exc:
        raise BuildError(f"cannot start the grabber: {exc}") from exc
    guides, sites = grab.collect(
        candidates, runner, languages_for, rounds=cfg["grab_rounds"],
        batch_size=cfg["grab_batch_size"], workers=cfg["grab_workers"], deadline=deadline)
    return guides, sites, len(candidates)


@dataclass
class FeedResult:
    name: str
    url: str
    ok: bool = False
    channels: int = 0
    error: str = ""


def collect_feeds(urls: list[str], matcher: Matcher, window: tuple[int, int], desc_max: int,
                  workdir: Path) -> tuple[dict[str, list[Programme]], list[FeedResult]]:
    """Merge all fallback feeds. A failing feed is logged and skipped."""
    merged: dict[str, list[Programme]] = {}
    results = []
    for number, url in enumerate(urls):
        result = FeedResult(name=url.rsplit("/", 1)[-1], url=url)
        results.append(result)
        path = workdir / f"feed{number}.xml.gz"
        try:
            download(url, path)
            found = parse_xmltv(path, matcher.candidates, window, desc_max)
        except (OSError, EOFError, zlib.error, ET.ParseError, ValueError, StopIteration,
                urllib.error.URLError, TimeoutError) as exc:
            result.error = f"{type(exc).__name__}: {exc}"
            log.error("skipping feed %s: %s", result.name, result.error)
            continue
        finally:
            path.unlink(missing_ok=True)
        result.ok, result.channels = True, len(found)
        log.info("%s: %d candidate channels with programmes", result.name, len(found))
        for epg_id, programmes in found.items():
            # The same id can appear in several feeds: keep the fuller one, never both.
            if len(programmes) > len(merged.get(epg_id, ())):
                merged[epg_id] = programmes
    return merged, results


def select_sources(matcher: Matcher, programmes: dict[str, list[Programme]],
                   listing: Callable[[str, list[Programme]], list[Programme]],
                   ) -> dict[str, tuple[str, int, list[Programme]]]:
    """tvg_id -> (epg_id, tier, programmes): best tier first, then the most programmes."""
    best: dict[str, tuple[tuple, list[Programme]]] = {}
    for epg_id, items in programmes.items():
        for tvg_id, tier in matcher.candidates(epg_id):
            real = listing(tvg_id, items)
            if not real:
                continue
            rank = (tier, -len(real), epg_id)
            if tvg_id not in best or rank < best[tvg_id][0]:
                best[tvg_id] = (rank, real)
    return {tvg_id: (rank[2], rank[0], real) for tvg_id, (rank, real) in best.items()}


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

XML_ILLEGAL_RE = re.compile(r"[^\t\n\r\x20-퟿-�\U00010000-\U0010ffff]")


def _clean(text: str) -> str:
    return XML_ILLEGAL_RE.sub("", text)


def channel_xml(tvg_id: str, entry: Entry) -> str:
    icon = f"<icon src={quoteattr(_clean(entry.logo))}/>" if entry.logo else ""
    return (f"<channel id={quoteattr(_clean(tvg_id))}>"
            f"<display-name>{escape(_clean(entry.name or tvg_id))}</display-name>{icon}</channel>\n")


def programme_xml(tvg_id: str, p: Programme) -> str:
    lang = f" lang={quoteattr(p.lang)}" if p.lang else ""
    parts = [f'<programme start="{format_xmltv_time(p.start)}" stop="{format_xmltv_time(p.stop)}" '
             f"channel={quoteattr(_clean(tvg_id))}>",
             f"<title{lang}>{escape(p.title)}</title>"]
    if p.sub_title:
        parts.append(f"<sub-title{lang}>{escape(p.sub_title)}</sub-title>")
    if p.desc:
        parts.append(f"<desc{lang}>{escape(p.desc)}</desc>")
    if p.category:
        parts.append(f"<category{lang}>{escape(p.category)}</category>")
    if p.episode:
        system = f" system={quoteattr(p.episode_system)}" if p.episode_system else ""
        parts.append(f"<episode-num{system}>{escape(p.episode)}</episode-num>")
    parts.append("</programme>\n")
    return "".join(parts)


def write_guide(path: Path, channels: list[tuple[str, Entry, list[Programme]]]) -> None:
    with path.open("wb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as out:
        out.write(b'<?xml version="1.0" encoding="UTF-8"?>\n<tv generator-info-name="iptv-epg-merge">\n')
        for tvg_id, entry, _ in channels:  # XMLTV requires all channels before programmes
            out.write(channel_xml(tvg_id, entry).encode())
        for tvg_id, _, programmes in channels:
            for p in programmes:
                out.write(programme_xml(tvg_id, p).encode())
        out.write(b"</tv>\n")


def _table(headings: Iterable[str], rows: Iterable[Iterable[object]], body_id: str = "") -> str:
    head = "".join(f"<th>{html.escape(h)}</th>" for h in headings)
    body = "\n".join(
        "<tr>" + "".join(f"<td>{html.escape(str(cell))}</td>" for cell in row) + "</tr>" for row in rows)
    ident = f' id="{body_id}"' if body_id else ""
    return f"<table><thead><tr>{head}</tr></thead><tbody{ident}>\n{body}\n</tbody></table>"


def render_index(base_url: str, built: str, stats: dict, sites: list[grab.SiteResult],
                 feeds: list[FeedResult], channel_rows: list[tuple]) -> str:
    e = html.escape
    summary = "".join(f"<li>{e(k)}: <b>{e(str(v))}</b></li>" for k, v in stats.items())
    site_table = _table(("Site", "Asked", "Got data", "Last error"),
                        [(s.site, s.asked, s.got, s.error) for s in sites])
    feed_table = _table(("Fallback feed", "Status", "Candidates", "Error"),
                        [(f.name, "ok" if f.ok else "FAILED", f.channels, f.error) for f in feeds])
    channel_table = _table(("Channel", "tvg-id", "Source", "Programmes"), channel_rows, "rows")
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>IPTV EPG build status</title>
<style>
:root{{color-scheme:light dark}}
body{{font:15px/1.5 system-ui,sans-serif;max-width:70rem;margin:auto;padding:1rem}}
table{{border-collapse:collapse;width:100%;margin-bottom:1.5rem}}
td,th{{border-bottom:1px solid #8884;padding:.25rem .5rem;text-align:left;overflow-wrap:anywhere}}
input{{font:inherit;padding:.4rem;width:100%;box-sizing:border-box;margin-bottom:.5rem}}
code{{overflow-wrap:anywhere}}
</style>
</head>
<body>
<h1>IPTV EPG build status</h1>
<p>Built {e(built)}</p>
<p>Playlist: <a href="playlist.m3u"><code>{e(base_url)}/playlist.m3u</code></a><br>
Guide: <a href="guide.xml.gz"><code>{e(base_url)}/guide.xml.gz</code></a></p>
<ul>{summary}</ul>
<h2>Grabber sites</h2>
{site_table}
<h2>Fallback feeds</h2>
{feed_table}
<h2>Channels with guide data</h2>
<input id="q" type="search" placeholder="Filter channels" aria-label="Filter channels">
{channel_table}
<script>
const rows=[...document.getElementById("rows").rows];
document.getElementById("q").addEventListener("input",ev=>{{
  const q=ev.target.value.toLowerCase();
  for(const r of rows) r.hidden=!r.textContent.toLowerCase().includes(q);
}});
</script>
</body>
</html>
"""


def directory_size(path: Path) -> int:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def publish(staging: Path, output: Path) -> None:
    """Swap the finished build into place, refusing to delete unrelated folders."""
    if output.exists():
        if any(output.iterdir()) and not (output / "playlist.m3u").is_file():
            raise BuildError(f"{output} is not empty and is not a previous build; not deleting it")
        shutil.rmtree(output)
    staging.rename(output)


# --------------------------------------------------------------------------
# Build
# --------------------------------------------------------------------------

def build(cfg: dict, output: Path, grabber_dir: Path | None = None) -> dict:
    if not grabber_dir and not cfg["epg_urls"]:
        raise BuildError("no guide source: pass --grabber or configure epg_urls")
    base_url = resolve_base_url(cfg)
    now = datetime.now(timezone.utc)
    window = time_window(now, cfg["past_hours_keep"], cfg["guide_days"])
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    staging = output.with_name(output.name + ".tmp")

    with tempfile.TemporaryDirectory(prefix="epg-build-") as tmp:
        workdir = Path(tmp)
        try:
            playlist_path = download(cfg["m3u_url"], workdir / "source.m3u")
        except Exception as exc:
            raise BuildError(f"cannot download playlist: {exc}") from exc
        header, entries = parse_m3u(playlist_path.read_text(encoding="utf-8", errors="replace"))
        entries = filter_by_country(entries, cfg["country_filter"])
        if not entries:
            raise BuildError("playlist has no entries (after country_filter)")

        by_id: dict[str, Entry] = {}
        for entry in entries:
            if entry.tvg_id:
                by_id.setdefault(entry.tvg_id, entry)
        log.info("playlist: %d entries, %d unique tvg-ids", len(entries), len(by_id))

        def listing(tvg_id: str, items: list[Programme]) -> list[Programme]:
            # An UHD listing with enough real shows would otherwise pass as the normal channel's.
            if not UHD_ID_RE.search(tvg_id) and any(UHD_NOTICE_RE.fullmatch(p.title) for p in items):
                return []
            return real_listing(items, own_names(tvg_id, by_id[tvg_id]))

        # 1. grabber
        grabbed: dict = {}
        sites: list[grab.SiteResult] = []
        listed = 0
        if grabber_dir:
            grabbed, sites, listed = run_grabber(
                cfg, grabber_dir.resolve(), by_id, window, listing)
            if not grabbed:
                log.error("the grabber returned no data at all")
                if os.environ.get("GITHUB_ACTIONS"):
                    print("::warning::grabber returned no data; guide uses fallback feeds only")

        # 2. fallback feeds, only for channels still missing (and manual mappings)
        programmes: dict[str, list[Programme]] = {}
        feeds: list[FeedResult] = []
        remaining = [t for t in by_id if t not in grabbed or t in cfg["channel_map"]]
        matcher = Matcher(remaining, {}, cfg["channel_map"])
        if cfg["epg_urls"]:
            matcher = Matcher(remaining, load_aliases(cfg["channels_db_url"], workdir),
                              cfg["channel_map"])
            programmes, feeds = collect_feeds(
                cfg["epg_urls"], matcher, window, cfg["desc_max_chars"], workdir)

    # Priority: manual mapping (0), grabber (1), automatic name matching (2 + tier).
    chosen: dict[str, tuple[int, str, list[Programme]]] = {
        tvg_id: (1, site, items) for tvg_id, (site, items) in grabbed.items()}
    for tvg_id, (epg_id, tier, items) in select_sources(matcher, programmes, listing).items():
        if tier == TIER_MANUAL or tvg_id not in chosen:
            priority = 0 if tier == TIER_MANUAL else 2 + tier
            chosen[tvg_id] = (priority, f"epgshare01 {epg_id} ({TIER_LABELS[tier]})", items)
    chosen = unify_variants(chosen, by_id)

    channels = []
    for tvg_id in sorted(chosen):
        # Cutting overlaps can end a programme before the window starts: filter again.
        items = [p for p in tidy(chosen[tvg_id][2]) if p.stop > window[0]]
        if items:
            channels.append((tvg_id, by_id[tvg_id], items))
    if not channels:
        raise BuildError("no playlist channel got any programme from any source")
    from_feeds = sum(chosen[tvg_id][0] != 1 for tvg_id, _, _ in channels)

    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    write_guide(staging / "guide.xml.gz", channels)
    (staging / "playlist.m3u").write_text(
        render_playlist(enrich_header(header, f"{base_url}/guide.xml.gz"), entries),
        encoding="utf-8", newline="\n")

    stats = {
        "Playlist entries": len(entries),
        "Unique tvg-ids": len(by_id),
        "Channels with guide data": len(channels),
        "From grabber": len(channels) - from_feeds,
        "From fallback feeds": from_feeds,
        "Listed by grabber": listed,
        "Programmes": sum(len(items) for _, _, items in channels),
        "Guide covers until": datetime.fromtimestamp(window[1], timezone.utc).strftime(
            "%Y-%m-%d %H:%M UTC"),
    }
    rows = sorted(((entry.name, tvg_id, chosen[tvg_id][1], len(items))
                   for tvg_id, entry, items in channels), key=lambda r: r[0].casefold())
    (staging / "index.html").write_text(
        render_index(base_url, now.strftime("%Y-%m-%d %H:%M UTC"), stats, sites, feeds, rows),
        encoding="utf-8", newline="\n")

    size_mb = directory_size(staging) / 1e6
    if size_mb > cfg["max_public_mb"]:
        shutil.rmtree(staging)
        raise BuildError(f"output is {size_mb:.0f} MB, over max_public_mb={cfg['max_public_mb']}")
    publish(staging, output)

    stats["Guide size (MB, compressed)"] = round((output / "guide.xml.gz").stat().st_size / 1e6, 1)
    stats["Output size (MB)"] = round(size_mb, 1)
    for key, value in stats.items():
        log.info("%s: %s", key, value)
    return stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, default=REPO_ROOT / "config.json")
    parser.add_argument("--output", type=Path, default=REPO_ROOT / "public")
    parser.add_argument("--grabber", type=Path,
                        help="checkout of iptv-org/epg with 'npm ci' done; without it only "
                             "the fallback feeds are used")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")  # Windows consoles
    logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                        format="%(asctime)s %(levelname)s %(message)s")
    try:
        build(load_config(args.config), args.output, args.grabber)
    except BuildError as exc:
        log.error("build failed: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
