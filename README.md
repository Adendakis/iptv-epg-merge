# iptv-epg-merge

**A free TV guide for the public [iptv-org](https://github.com/iptv-org/iptv) playlists, rebuilt every day.**

The iptv-org playlists have thousands of channels but no guide, and most guide files use different channel IDs, so your player cannot connect the two. This project builds a guide that uses the playlists' own IDs.

**[Open the start page](https://adendakis.github.io/iptv-epg-merge/)** · [Build status and channel list](https://adendakis.github.io/iptv-epg-merge/status.html)

## The guide

```
https://adendakis.github.io/iptv-epg-merge/guide.xml.gz
```

It is a gzip-compressed XMLTV file. It works next to any [iptv-org playlist](https://github.com/iptv-org/iptv#playlists): all channels, one country or one category.

## Add it to your playlist

### Option 1: in your player (recommended)

1. Add your iptv-org playlist as usual, for example `https://iptv-org.github.io/iptv/countries/de.m3u`.
2. In the player's settings, find **EPG**, **XMLTV** or **TV guide**.
3. Paste the guide address and refresh. Let the player refresh it once a day.

Your playlist stays up to date by itself.

### Option 2: write it into the M3U file

Use this if your player has no guide setting but reads the address from the playlist. Download the playlist, open it in a text editor and replace its first line, `#EXTM3U`, with:

```
#EXTM3U x-tvg-url="https://adendakis.github.io/iptv-epg-merge/guide.xml.gz" url-tvg="https://adendakis.github.io/iptv-epg-merge/guide.xml.gz"
```

Leave all other lines as they are, save, and load the saved file in your player. Your copy does not update itself, so repeat this when channels stop working.

The same steps as commands. Replace `countries/de.m3u` with the playlist you want.

Windows (PowerShell):

```powershell
$guide = "https://adendakis.github.io/iptv-epg-merge/guide.xml.gz"
Invoke-WebRequest https://iptv-org.github.io/iptv/countries/de.m3u -OutFile tv.m3u
$file = (Resolve-Path tv.m3u).Path
$lines = [IO.File]::ReadAllLines($file)
$lines[0] = "#EXTM3U x-tvg-url=`"$guide`" url-tvg=`"$guide`""
[IO.File]::WriteAllLines($file, $lines)
```

macOS and Linux:

```sh
guide=https://adendakis.github.io/iptv-epg-merge/guide.xml.gz
curl -sSfL https://iptv-org.github.io/iptv/countries/de.m3u |
  sed "1s|.*|#EXTM3U x-tvg-url=\"$guide\" url-tvg=\"$guide\"|" > tv.m3u
```

## What you get

- **Matching IDs.** The guide's channel IDs are the playlists' `tvg-id` values.
- **Only what you need.** iptv-org channels only, today and tomorrow, in one file.
- **Less filler.** "No information" entries and listings that repeat one entry in every slot are left out.
- **Nothing to install.** No account, no app, no cost.

## What to expect

- **Only about one channel in three has a guide.**
- Listings are collected automatically and can be wrong, late or missing.
- Some streams are offline, region-locked or need settings your player does not support.

## How it works

Once a day a GitHub Actions job reads the iptv-org playlist, collects listings for its channels, writes the guide and publishes it on GitHub Pages. See the **[technical documentation](docs/TECHNICAL.md)** to install it, change it or run your own copy.

## Built on

| Project | Used for |
|---|---|
| [iptv-org/iptv](https://github.com/iptv-org/iptv) | The playlist |
| [iptv-org/epg](https://github.com/iptv-org/epg) | Collecting listings from public TV guide websites |
| [iptv-org/database](https://github.com/iptv-org/database) | Alternative channel names |
| [EPGShare01](https://epgshare01.online/) | Additional guide data |

This is an independent project. It is not affiliated with or endorsed by any of them, by GitHub, or by any broadcaster or listing website.

## Legal notice

- No video is hosted, streamed or re-transmitted by this project, and the guide contains no stream links. The build also writes a copy of the public iptv-org index with only its header changed; its links lead to servers run by others.
- This project does not check who holds the rights to a stream. A link being listed does not mean you may watch it. Following the law where you live, and the terms of each provider, is your responsibility.
- Programme titles, descriptions, channel names and logos belong to their respective owners.
- Everything is provided as is, without warranty. It may change or stop at any time.
- **Rights holders:** to have something removed, [open an issue](https://github.com/Adendakis/iptv-epg-merge/issues) naming the channel. To remove a stream at its source, contact iptv-org and the host of the stream as well.

## Problems and ideas

[Open an issue](https://github.com/Adendakis/iptv-epg-merge/issues). For a wrong or missing listing, include the channel's `tvg-id` and the source shown for it on the status page.

## License

The code is under the [MIT License](LICENSE). The licence does not cover the programme listings, channel names, logos or playlist, which belong to their owners or sources.
