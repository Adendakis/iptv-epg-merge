# Technical documentation

For what the project does and how to add the guide to a playlist, see the [README](../README.md).

The build writes two data files: `guide.xml.gz`, and `playlist.m3u`, a copy of the source playlist with the guide address in its header. This repository advertises only the guide.

## Overview

```mermaid
flowchart LR
    M[iptv-org playlist] --> B[scripts/build.py]
    G[iptv-org/epg grabber<br/>scripts/grab.py] --> B
    F[EPGShare01 feeds<br/>fallback] --> B
    B --> P[public/: playlist.m3u, guide.xml.gz,<br/>index.html, status.html]
    P --> H[GitHub Pages]
```

The Python code uses the standard library only. The one third-party program is the [`iptv-org/epg`](https://github.com/iptv-org/epg) grabber (Node), which is checked out when needed and never copied into this repository. There is no server or database.

## Repository layout

| Path | Contents |
|---|---|
| `scripts/build.py` | Playlist, fallback feeds, matching, filtering, guide output |
| `scripts/grab.py` | Chooses a listing site per channel and runs the grabber in batches |
| `scripts/pages.py` | The start page and the status page |
| `config.json` | All settings |
| `tests/test_build.py` | Offline tests |
| `.github/workflows/daily-build.yml` | Daily build and deployment |

## Installation

Requirements:

- Python 3.11 or newer (the workflow uses 3.12). No packages to install.
- For the full build: Git and Node.js (the workflow uses 24).

```sh
git clone https://github.com/Adendakis/iptv-epg-merge.git
cd iptv-epg-merge

# only for the full build
git clone --depth 1 https://github.com/iptv-org/epg.git grabber
cd grabber
npm ci
cd ..
```

## Usage

```sh
python -m unittest discover -s tests        # offline tests
python scripts/build.py                     # quick build: fallback feeds only
python scripts/build.py --grabber grabber   # full build
python -m http.server 8000 --directory public
```

The quick build covers far fewer channels and takes a few minutes at most. The full build has taken 9 to 17 minutes.

| Option | Default | Meaning |
|---|---|---|
| `--config FILE` | `config.json` | Settings file |
| `--output DIR` | `public` | Output folder. A non-empty folder that is not a previous build is never deleted |
| `--grabber DIR` | none | Checkout of `iptv-org/epg` with `npm ci` done |

The guide URL written into the playlist header comes from the first of these that is set: the `PAGES_BASE_URL` environment variable, `pages_base_url` in the config, the `GITHUB_REPOSITORY` variable (set by GitHub Actions), `http://localhost:8000`.

## Configuration

| Key | Default | Meaning |
|---|---|---|
| `m3u_url` | iptv-org index | Source playlist |
| `pages_base_url` | empty | Public base URL; normally derived |
| `guide_days` | `2` | Days covered, counted from today (UTC) |
| `past_hours_keep` | `2` | Hours of past programmes kept |
| `desc_max_chars` | `300` | Length limit for descriptions; `0` drops them |
| `country_filter` | `[]` | Keep only these `tvg-id` country codes or `group-title` values, e.g. `["de", "fr", "uk"]` |
| `max_public_mb` | `900` | Abort if the output is larger |
| `grab_languages` | `en, de, fr, ar` | Preferred listing languages after the channel's own |
| `grab_skip_sites` | `[]` | Listing sites never to use |
| `grab_rounds` | `3` | Attempts per channel, each on a different site |
| `grab_batch_size` | `50` | Channels per grabber process |
| `grab_workers` | `8` | Sites processed in parallel |
| `grab_connections` | `4` | Concurrent requests per grabber process |
| `grab_request_timeout_ms` | `15000` | Per request |
| `grab_batch_timeout_seconds` | `600` | Per batch |
| `grab_budget_minutes` | `120` | Time limit for all grabbing |
| `epg_urls` | see `config.json` | Fallback XMLTV feeds |
| `channels_db_url` | iptv-org `channels.json` | Alternative names; empty disables |
| `channel_map` | Al Jazeera entries | Manual mapping: `tvg-id` to fallback feed ID |

`country_filter` shortens the playlist as well as the guide.

## How guide data is chosen

**Sources, in order of priority:** manual `channel_map`, then the grabber, then name matching in the fallback feeds.

**Grabber.** It already knows the playlist's IDs. Each channel gets one listing site, preferring the channel's language, then an exact ID, then the site that carries most channels. A site whose first batch returns nothing is skipped. Channels without data are retried on another site.

**Fallback matching.** The feeds use their own IDs, so they are matched on the normalised channel name plus country, then on alternative names, then on pan-Arab `.ae` entries. Language, time-shift and regional editions must match too. This can pick the wrong station; the status page shows the source of every channel.

**Variants.** `X@SD` and `X@HD` share one listing. UHD, 4K and other-language variants are separate channels.

**Filtering.** A rejected listing counts as no data, so another source can fill the channel.

- Single "no information" entries are dropped.
- A listing is rejected if more than half of it is such entries.
- A listing with two or more slots that all have the same title, sub-title and description is rejected.
- A listing whose only title is the channel's name is rejected.
- A non-UHD channel's listing that says there is no UHD programme is rejected.

**Output.** Programmes from `past_hours_keep` before the build until the end of the last guide day, in UTC. Overlaps are cut at the next start. Each channel's `id` equals its `tvg-id`.

## Failure behaviour

- Downloads are retried; a broken fallback feed is skipped.
- If only the grabber fails, fallback data is published and the workflow shows a warning.
- The build fails, leaving the previous deployment online, if the playlist cannot be downloaded, no channel gets a programme, the grabber cannot start, or the output is too large.

## Run your own copy

Your own copy lets you limit the countries, which makes the files much smaller.

1. Fork the repository.
2. **Settings → Pages → Source:** choose **GitHub Actions**.
3. Open the **Actions** tab and enable workflows. Forks start with scheduled workflows switched off, so check that **Daily EPG build** is enabled.
4. Optionally edit `config.json`.
5. Run **Daily EPG build** with **Run workflow**.

Your files appear at `https://<user>.github.io/<repository>/`. The links on your start page point to your fork. The README links still point to the original; change them if you publish yours.

Things to know:

- The schedule is 04:17 UTC. GitHub does not guarantee when scheduled runs start.
- GitHub switches off scheduled workflows in public repositories after 60 days without activity.
- GitHub Pages [limits](https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits) a site to 1 GB and has a soft bandwidth limit of 100 GB per month. With all countries, one download of the guide is about 10 MB.
- Third-party code (the grabber and its npm packages) runs in a job with read-only permissions. Only the deploy job can publish. Keep it that way.
- The grabber is deliberately not pinned to a version, because its site scrapers change often.

## Troubleshooting

| Symptom | Check |
|---|---|
| A channel has no guide | Is it in the status page's channel list? If not, no source had a usable listing |
| Wrong listing for a channel | Source column on the status page; then use `channel_map` or `grab_skip_sites` |
| A site keeps failing | "Last error" on the status page; add it to `grab_skip_sites` to save time |
| Build takes too long | Lower `grab_rounds` or `grab_budget_minutes`, or set `country_filter` |
| Player shows no guide | Does it support gzip XMLTV? Does the playlist's `tvg-id` match the guide's channel ID? |

## License

[MIT](../LICENSE), for the code only.
