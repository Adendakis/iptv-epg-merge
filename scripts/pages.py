"""The two HTML pages of the published site: index.html (for users) and status.html.

Self-contained (no external scripts, fonts or trackers). Standard library only.
"""
from __future__ import annotations

from html import escape
from typing import Iterable

STYLE = """
:root{color-scheme:light dark}
body{font:16px/1.6 system-ui,sans-serif;margin:auto;padding:1rem}
body.landing{max-width:46rem}
body.status{max-width:70rem;font-size:15px}
h1{line-height:1.2;margin-bottom:.3rem}
h2{margin-top:2rem}
table{border-collapse:collapse;width:100%;margin-bottom:1.5rem}
td,th{border-bottom:1px solid #8884;padding:.25rem .5rem;text-align:left;overflow-wrap:anywhere}
input{font:inherit;padding:.4rem;width:100%;box-sizing:border-box;margin-bottom:.5rem}
code{overflow-wrap:anywhere}
.url{display:flex;flex-wrap:wrap;gap:.5rem;align-items:center;border:1px solid #8886;border-radius:.4rem;padding:.6rem .8rem}
.url code{flex:1 1 18rem;user-select:all}
button{font:inherit;padding:.2rem .8rem;cursor:pointer}
.stats{display:flex;flex-wrap:wrap;gap:1.5rem;padding:0;list-style:none}
.stats b{display:block;font-size:1.5rem}
.note{opacity:.75;font-size:.9rem}
"""

COPY_SCRIPT = """
for(const b of document.querySelectorAll("button[data-url]"))
  b.addEventListener("click",()=>navigator.clipboard.writeText(b.dataset.url)
    .then(()=>{b.textContent="Copied"},()=>{b.textContent="Select the link"}));
"""

FILTER_SCRIPT = """
const rows=[...document.getElementById("rows").rows];
document.getElementById("q").addEventListener("input",ev=>{
  const q=ev.target.value.toLowerCase();
  for(const r of rows) r.hidden=!r.textContent.toLowerCase().includes(q);
});
"""


def _document(title: str, body_class: str, body: str, script: str) -> str:
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(title)}</title>
<meta name="description" content="A daily TV guide (XMLTV) that matches the channel IDs of the public iptv-org playlist.">
<style>{STYLE}</style>
</head>
<body class="{body_class}">
{body}
<script>{script}</script>
</body>
</html>
"""


def _url_box(url: str) -> str:
    return (f'<div class="url"><code>{escape(url)}</code>'
            f'<button type="button" data-url="{escape(url)}">Copy</button></div>')


def render_landing(base_url: str, repo_url: str, built: str, covers_until: str,
                   with_guide: int, channels: int, programmes: int, guide_mb: float) -> str:
    """The page users land on. repo_url may be empty (local builds)."""
    repo = escape(repo_url)
    report = (f'<a href="{repo}/issues">open an issue</a>' if repo_url
              else "contact the person who publishes this page")
    links = ['<a href="status.html">Build status and channel list</a>']
    if repo_url:
        links += [f'<a href="{repo}">Source code</a>',
                  f'<a href="{repo}/blob/main/docs/TECHNICAL.md">Run your own copy</a>',
                  f'<a href="{repo}/issues">Report a problem</a>']

    guide = base_url + "/guide.xml.gz"
    header_line = f'#EXTM3U x-tvg-url="{guide}" url-tvg="{guide}"'

    body = f"""<h1>A TV guide for the iptv-org playlists</h1>
<p>The public <a href="https://github.com/iptv-org/iptv">iptv-org</a> playlists come without a TV
guide. This site publishes one that uses the same channel IDs, rebuilt once a day. It is free and
needs no account.</p>

<h2>The guide</h2>
{_url_box(guide)}
<p class="note">A gzip-compressed XMLTV file, {guide_mb:.1f} MB. It works next to any
<a href="https://github.com/iptv-org/iptv#playlists">iptv-org playlist</a>: all channels, one
country or one category.</p>

<h2>Add it to your playlist</h2>
<h3>In your player (recommended)</h3>
<ol>
<li>Add your iptv-org playlist as usual.</li>
<li>In the player's settings, find <b>EPG</b>, <b>XMLTV</b> or <b>TV guide</b>.</li>
<li>Paste the guide address and refresh. Let the player refresh it once a day.</li>
</ol>
<h3>Or write it into the M3U file</h3>
<p>Use this if your player has no guide setting but reads the address from the playlist. Download
the playlist, open it in a text editor and replace its first line, <code>#EXTM3U</code>, with this
line:</p>
{_url_box(header_line)}
<p>Leave all other lines as they are, save, and load the saved file in your player. Your copy does
not update itself, so repeat this when channels stop working.</p>

<h2>Today's build</h2>
<ul class="stats">
<li><b>{with_guide:,}</b>channels with a guide</li>
<li><b>{channels:,}</b>channels in the iptv-org index</li>
<li><b>{programmes:,}</b>programmes</li>
</ul>
<p class="note">Built {escape(built)}. Listings reach until {escape(covers_until)}.</p>

<h2>What to expect</h2>
<ul>
<li><b>Many channels have no guide.</b> Only those with a listing that could be matched are covered.</li>
<li>The guide covers today and tomorrow.</li>
<li>Listings that only repeat the same entry in every slot are left out.</li>
<li>Listings are collected automatically and can be wrong, late or missing.</li>
<li>Some streams are offline, region-locked or do not play in every player. That is outside this
project's control.</li>
</ul>

<h2>Built on</h2>
<ul>
<li><a href="https://github.com/iptv-org/iptv">iptv-org/iptv</a>: the playlist</li>
<li><a href="https://github.com/iptv-org/epg">iptv-org/epg</a>: collects listings from public TV
guide websites</li>
<li><a href="https://github.com/iptv-org/database">iptv-org/database</a>: alternative channel names</li>
<li><a href="https://epgshare01.online/">EPGShare01</a>: additional guide data</li>
</ul>
<p class="note">This is an independent project. It is not affiliated with or endorsed by any of the
above, by GitHub, or by any broadcaster or listing website.</p>

<h2>Legal notice</h2>
<ul>
<li>No video is hosted, streamed or re-transmitted here, and the guide contains no stream links.
The build also writes a copy of the public iptv-org index with only its header changed; its links
lead to servers run by others.</li>
<li>This project does not check who holds the rights to a stream. A link being listed does not mean
you may watch it. Following the law where you live, and the terms of each provider, is your
responsibility.</li>
<li>Programme titles, descriptions, channel names and logos belong to their respective owners.</li>
<li>Everything is provided as is, without warranty. It may change or stop at any time.</li>
<li>Rights holder and want something removed? Please {report}, naming the channel. To remove a
stream at its source, contact iptv-org and the host of the stream as well.</li>
<li>This page sets no cookies and loads no trackers. It is hosted on GitHub Pages, so GitHub
receives your IP address, as does any stream server you connect to.</li>
</ul>
<p>{" · ".join(links)}</p>"""
    return _document("TV guide for the iptv-org playlists", "landing", body, COPY_SCRIPT)


def _table(headings: Iterable[str], rows: Iterable[Iterable[object]], body_id: str = "") -> str:
    head = "".join(f"<th>{escape(h)}</th>" for h in headings)
    body = "\n".join(
        "<tr>" + "".join(f"<td>{escape(str(cell))}</td>" for cell in row) + "</tr>" for row in rows)
    ident = f' id="{body_id}"' if body_id else ""
    return f"<table><thead><tr>{head}</tr></thead><tbody{ident}>\n{body}\n</tbody></table>"


def render_status(built: str, stats: dict, sites: list, feeds: list, channel_rows: list[tuple]) -> str:
    """Build details: sites asked, fallback feeds and each channel's source."""
    summary = "".join(f"<li>{escape(k)}: <b>{escape(str(v))}</b></li>" for k, v in stats.items())
    site_table = _table(("Site", "Asked", "Got data", "Last error"),
                        [(s.site, s.asked, s.got, s.error) for s in sites])
    feed_table = _table(("Fallback feed", "Status", "Candidates", "Error"),
                        [(f.name, "ok" if f.ok else "FAILED", f.channels, f.error) for f in feeds])
    channel_table = _table(("Channel", "tvg-id", "Source", "Programmes"), channel_rows, "rows")
    body = f"""<p><a href="./">Back to the start page</a></p>
<h1>Build status</h1>
<p>Built {escape(built)}</p>
<ul>{summary}</ul>
<h2>Grabber sites</h2>
{site_table}
<h2>Fallback feeds</h2>
{feed_table}
<h2>Channels with guide data</h2>
<input id="q" type="search" placeholder="Filter channels" aria-label="Filter channels">
{channel_table}"""
    return _document("Build status", "status", body, FILTER_SCRIPT)
