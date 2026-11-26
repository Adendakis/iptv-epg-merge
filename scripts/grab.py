"""Collect guide data with the iptv-org/epg grabber (https://github.com/iptv-org/epg).

The grabber is a separate Node project that scrapes TV listing sites. This module
picks a site for every playlist channel, runs the grabber in batches and retries
the channels that came back empty on another site.
"""
from __future__ import annotations

import itertools
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import xml.etree.ElementTree as ET
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Hashable, Iterable

log = logging.getLogger("build")

# Listing language to prefer for a channel, by its country code.
COUNTRY_LANGUAGES = {
    **dict.fromkeys(("de", "at", "ch"), "de"),
    **dict.fromkeys(("fr",), "fr"),
    **dict.fromkeys(("es", "mx", "ar", "co", "cl", "do", "pe", "ec", "uy", "ve"), "es"),
    **dict.fromkeys(("it",), "it"),
    **dict.fromkeys(("pt", "br"), "pt"),
    **dict.fromkeys(("uk", "us", "ie", "au", "ca", "nz", "in"), "en"),
    **dict.fromkeys(("ae", "bh", "dz", "eg", "iq", "jo", "kw", "lb", "ly", "ma", "om",
                     "ps", "qa", "sa", "sd", "sy", "tn", "ye"), "ar"),
    "nl": "nl", "pl": "pl", "ro": "ro", "tr": "tr", "ru": "ru", "ua": "uk", "gr": "el",
    "hu": "hu", "cz": "cs", "se": "sv", "no": "no", "dk": "da", "kr": "ko", "jp": "ja",
    "cn": "zh", "id": "id", "vn": "vi", "ir": "fa",
}


@dataclass(frozen=True)
class Candidate:
    """One site that lists a channel."""
    site: str
    site_id: str
    lang: str
    name: str
    exact: bool  # the site's xmltv_id is identical to the playlist tvg-id


@dataclass
class SiteResult:
    site: str
    asked: int = 0
    got: int = 0
    error: str = ""


Jobs = list[tuple[str, Candidate]]                      # (tvg_id, where to get it)
BatchRunner = Callable[[str, Jobs], tuple[dict, str]]   # -> ({tvg_id: programmes}, error)


def find_candidates(grabber_dir: Path, tvg_ids: Iterable[str],
                    key_of: Callable[[str], Hashable],
                    skip_sites: Iterable[str] = ()) -> dict[str, list[Candidate]]:
    """Read every sites/*/*.channels.xml and index the entries for our tvg-ids.

    key_of maps an id to its "same schedule" identity, so that X@HD can use the
    entry for X@SD while X@Arabic cannot.
    """
    by_key: dict[Hashable, list[str]] = {}
    for tvg_id in tvg_ids:
        by_key.setdefault(key_of(tvg_id), []).append(tvg_id)
    skip = set(skip_sites)
    found: dict[str, dict[Candidate, None]] = {}
    for path in sorted(grabber_dir.glob("sites/*/*.channels.xml")):
        try:
            root = ET.parse(path).getroot()
        except ET.ParseError as exc:
            log.warning("unreadable channel list %s: %s", path.name, exc)
            continue
        for elem in root.iter("channel"):
            xmltv_id, site, site_id = (elem.get(k) or "" for k in ("xmltv_id", "site", "site_id"))
            if not (xmltv_id and site and site_id) or site in skip:
                continue
            for tvg_id in by_key.get(key_of(xmltv_id), ()):
                candidate = Candidate(site, site_id, elem.get("lang") or "",
                                      elem.text or tvg_id, xmltv_id == tvg_id)
                found.setdefault(tvg_id, {})[candidate] = None
    return {tvg_id: list(candidates) for tvg_id, candidates in found.items()}


def collect(candidates: dict[str, list[Candidate]], run_batch: BatchRunner,
            languages_for: Callable[[str], list[str]], *, rounds: int, batch_size: int,
            workers: int, deadline: float) -> tuple[dict[str, tuple[str, list]], list[SiteResult]]:
    """Return {tvg_id: (site, programmes)} and per-site statistics.

    Sites run in parallel, but each site only ever gets one batch at a time. A
    site whose first batch returns nothing is treated as down or blocking us.
    """
    guides: dict[str, tuple[str, list]] = {}
    results: dict[str, SiteResult] = {}
    dead: set[str] = set()
    tried: dict[str, set[str]] = {tvg_id: set() for tvg_id in candidates}
    lock = threading.Lock()
    # Concentrate channels on the sites that carry many of them.
    coverage = Counter(site for options in candidates.values() for site in {c.site for c in options})

    def best_option(tvg_id: str) -> Candidate | None:
        languages = languages_for(tvg_id)
        usable = [c for c in candidates[tvg_id] if c.site not in dead and c.site not in tried[tvg_id]]
        return min(usable, default=None, key=lambda c: (
            languages.index(c.lang) if c.lang in languages else len(languages),
            not c.exact, -coverage[c.site], c.site, c.site_id))

    def run_site(item: tuple[str, Jobs]) -> None:
        site, jobs = item
        for offset in range(0, len(jobs), batch_size):
            if time.monotonic() >= deadline:
                return
            batch = jobs[offset:offset + batch_size]
            programmes, error = run_batch(site, batch)
            with lock:
                result = results.setdefault(site, SiteResult(site))
                result.asked += len(batch)
                result.error = error or result.error
                for tvg_id, _ in batch:
                    tried[tvg_id].add(site)
                    if programmes.get(tvg_id):
                        guides[tvg_id] = (site, programmes[tvg_id])
                        result.got += 1
                log.info("grab %s: %d/%d channels%s", site, result.got, result.asked,
                         f" ({error})" if error else "")
                if offset == 0 and not programmes and len(batch) >= 5:
                    dead.add(site)
                    return

    for number in range(1, rounds + 1):
        plan: dict[str, Jobs] = {}
        for tvg_id in sorted(candidates):
            if tvg_id not in guides and (option := best_option(tvg_id)):
                plan.setdefault(option.site, []).append((tvg_id, option))
        if not plan or time.monotonic() >= deadline:
            break
        log.info("grab round %d: %d channels on %d sites",
                 number, sum(map(len, plan.values())), len(plan))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(run_site, sorted(plan.items(), key=lambda kv: -len(kv[1]))))
        log.info("grab round %d done: %d channels with data so far", number, len(guides))
    if time.monotonic() >= deadline:
        log.warning("grab time budget used up; remaining channels are left to the fallback feeds")
    return guides, sorted(results.values(), key=lambda r: (-r.got, r.site))


def node_runner(grabber_dir: Path, parse: Callable[[Path, set[str]], dict], *, days: int,
                connections: int, request_timeout_ms: int, batch_timeout: int,
                deadline: float) -> BatchRunner:
    """Build the function that runs one batch through the real grabber."""
    node = shutil.which("node")
    if not node:
        raise FileNotFoundError("node is not installed")
    workdir = grabber_dir / "work"
    shutil.rmtree(workdir, ignore_errors=True)
    workdir.mkdir()
    numbers = itertools.count()
    # The grabber's first "day" defaults to the current time, and site parsers that keep
    # programmes starting within a day then drop whatever is on air. Start at midnight UTC.
    midnight = datetime.now(timezone.utc).strftime("%Y-%m-%dT00:00:00Z")
    environment = {**os.environ, "CURR_DATE": midnight}

    def run(site: str, jobs: Jobs) -> tuple[dict, str]:
        stem = f"{next(numbers):05d}"
        root = ET.Element("channels")
        for tvg_id, c in jobs:
            # xmltv_id becomes the channel id in the output: use the playlist's tvg-id.
            ET.SubElement(root, "channel", site=c.site, site_id=c.site_id, lang=c.lang,
                          xmltv_id=tvg_id).text = c.name
        ET.ElementTree(root).write(workdir / f"{stem}.channels.xml",
                                   encoding="utf-8", xml_declaration=True)
        output = workdir / f"{stem}.xml"
        command = [node, "-r", "@swc-node/register", "scripts/commands/epg/grab.ts",
                   f"--channels=work/{stem}.channels.xml", f"--output=work/{stem}.xml",
                   f"--days={days}", f"--maxConnections={connections}",
                   f"--timeout={request_timeout_ms}"]
        error = ""
        try:
            done = subprocess.run(
                command, cwd=grabber_dir, env=environment, capture_output=True,
                encoding="utf-8", errors="replace",
                timeout=max(30.0, min(batch_timeout, deadline - time.monotonic())))
            messages = re.findall(r"ERR: ([^\n]{1,100})", done.stdout + done.stderr)
            if messages:
                error = Counter(messages).most_common(1)[0][0].strip()
            elif done.returncode:
                error = f"grabber exit code {done.returncode}"
        except subprocess.TimeoutExpired:
            error = "batch timed out"
        programmes: dict = {}
        if output.exists():
            try:
                programmes = parse(output, {tvg_id for tvg_id, _ in jobs})
            except (ET.ParseError, ValueError, OSError) as exc:
                error = f"unreadable output: {exc}"
            output.unlink()
        return programmes, error

    return run
