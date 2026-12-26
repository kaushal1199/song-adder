#!/usr/bin/env python3
"""songadd: get songs into your DJ music folder fast.

  songadd "kesariya"                  top YouTube Music song result -> library
  songadd "kesariya" "tum hi ho"      several at once
  songadd -p "dafli wale"             pick from the top 4 results
  songadd --yt "some mashup"          search regular YouTube (remixes, edits, mashups)
  songadd https://youtu.be/...        a YouTube / YT Music / Spotify track link
  songadd sync PLAYLIST_URL           download everything in a playlist you don't have yet
  songadd sync liked --browser chrome your YT Music liked songs (needs browser cookies)
  songadd reindex                     rescan the library (after adding files by hand)

djay Pro already watches the library folder, so a finished file shows up there
without importing; djay analyses it (BPM, key, waveform) when you load it on a deck.
"""
import argparse
import concurrent.futures as cf
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

HOME_BIN = Path.home() / ".local" / "bin"
YTDLP = shutil.which("yt-dlp") or str(HOME_BIN / "yt-dlp")
FFPROBE = shutil.which("ffprobe") or str(HOME_BIN / "ffprobe")
FFMPEG_DIR = str(Path(shutil.which("ffmpeg") or HOME_BIN / "ffmpeg").parent)
HERE = Path(__file__).resolve().parent


def library_path():
    """$SONGADD_LIBRARY, else "library" in config.json (written by install.sh), else a default."""
    cfg = HERE / "config.json"
    saved = json.loads(cfg.read_text()).get("library") if cfg.exists() else None
    return Path(os.environ.get("SONGADD_LIBRARY") or saved or "~/Music/Song Adder").expanduser()


LIBRARY = library_path()
INDEX_FILE = Path(os.environ.get("SONGADD_INDEX", HERE / "library_index.json"))
TMP_ROOT = HERE / ".tmp"  # same disk as the library, so the final move is instant
AUDIO_EXT = {".mp3", ".m4a", ".flac", ".wav", ".aiff", ".aif", ".ogg", ".opus"}
MOVE_LOCK = threading.Lock()  # two parallel downloads must not pick the same filename
YT_ID = re.compile(r"(?:v=|youtu\.be/|/shorts/)([A-Za-z0-9_-]{11})")

BASE_ARGS = [
    "--js-runtimes", "node", "--ffmpeg-location", FFMPEG_DIR,
    "--no-warnings",
]
AUDIO_ARGS = [
    "-x", "--audio-format", "mp3", "--audio-quality", "0",
    "--embed-thumbnail", "--convert-thumbnails", "jpg",
    # square-crop the cover so music-video thumbnails look like album art
    "--ppa", "ThumbnailsConvertor+ffmpeg_o:-vf crop=\"'if(gt(ih,iw),iw,ih)':'if(gt(iw,ih),ih,iw)'\"",
    "--add-metadata",
]


# ---------------------------------------------------------------- helpers

def say(msg):
    print(msg, flush=True)


def notify(title, text):
    esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')
    subprocess.run(["osascript", "-e", f'display notification "{esc(text)}" with title "{esc(title)}"'],
                   capture_output=True)


# words that make a different track for a DJ: "X (Remix)" is not "X"
VERSION = re.compile(r"\b(re-?mix|mix|edit|rework|flip|bootleg|mash-?up|vip|slowed|reverb|sped|nightcore|live|"
                     r"acoustic|unplugged|instrumental|karaoke|cover|version|lo-?fi|8d|extended|dub|reprise|"
                     r"club|radio)\b", re.I)


def versions(s):
    return frozenset(w.replace("-", "") for w in VERSION.findall((s or "").lower()))


def norm(s):
    """Loose title key: drops (Official Video), (From "..."), feat. and punctuation; keeps (Remix) and the like."""
    s = (s or "").lower()
    s = re.sub(r"\b(feat|ft|featuring)\b\.?[^-|()\[\]（）【】]*", " ", s)
    s = re.sub(r"[\(\[（【](.*?)[\)\]）】]", lambda m: f" {m.group(1)} " if VERSION.search(m.group(1)) else " ", s)
    s = re.sub(r"\b(official|music|lyrics?|lyrical|video|audio|visuali[sz]er|hd|4k)\b", " ", s)
    s = re.sub(r"[^\w]+|_", " ", s)
    return " ".join(s.split())


def artist_words(s):
    s = re.sub(r"\s*-\s*topic$", "", (s or "").lower()).replace("$", "s")
    return {w for w in re.split(r"[^\w]+", s) if len(w) > 1}


def artist_in_title(artists, title):
    t = f" {norm((title or '').replace('$', 's'))} "
    names = re.split(r",|&|\bx\b|\bfeat\b\.?|\bft\b\.?|\band\b", (artists or "").lower().replace("$", "s"))
    return any(len(n) >= 3 and f" {n} " in t for n in map(norm, names))


def title_variants(title):
    """'DIVINE - 3:59 AM | Prod. by X' should also match a file called '3_59 AM'.
    A piece only counts if it names the same version (remix, slowed...) as the whole title."""
    want = versions(title)
    parts = [p for p in re.split(r"\s+[-–—]\s+|\s*\|\s*|:\s+", title or "")
             if versions(p) == want and not re.match(r"\s*(prod|produced|dir|directed|label)\b", p, re.I)]
    return {v for v in [norm(title), *map(norm, parts)] if v}


def shared_title(a, b, artists):
    """Titles a and b (variant sets) share a real song title, not just an artist name."""
    return any(not set(v.split()) <= artists for v in a & b)


# ---------------------------------------------------------------- library index

def probe(path):
    try:
        r = subprocess.run([FFPROBE, "-v", "quiet", "-print_format", "json", "-show_format", str(path)],
                           capture_output=True, text=True, timeout=30)
        fmt = json.loads(r.stdout or "{}").get("format", {})
        tags = {k.lower(): v for k, v in fmt.get("tags", {}).items()}
    except Exception:
        fmt, tags = {}, {}
    m = YT_ID.search(tags.get("purl", "") + " " + tags.get("comment", ""))
    return {"id": m.group(1) if m else None, "title": tags.get("title", ""), "artist": tags.get("artist", ""),
            "dur": round(float(fmt.get("duration") or 0), 1), "br": int(fmt.get("bit_rate") or 0) // 1000}


def load_index(rescan=False):
    idx = {} if rescan or not INDEX_FILE.exists() else json.loads(INDEX_FILE.read_text())
    files = {str(p.relative_to(LIBRARY)): p for p in LIBRARY.rglob("*")
             if p.suffix.lower() in AUDIO_EXT and p.is_file()}
    idx = {k: v for k, v in idx.items() if k in files}
    stats = {k: p.stat() for k, p in files.items()}
    todo = [k for k in files if k not in idx or idx[k].get("mtime") != int(stats[k].st_mtime) or "dur" not in idx[k]]
    if todo:
        if len(todo) > 20:
            say(f"Indexing {len(todo)} files in your library (one-time, ~{max(5, len(todo) // 40)}s)...")
        with cf.ThreadPoolExecutor(8) as ex:
            for k, info in zip(todo, ex.map(lambda k: probe(files[k]), todo)):
                info["mtime"] = int(stats[k].st_mtime)
                idx[k] = info
    for k in files:
        idx[k]["ino"] = stats[k].st_ino
    if todo:
        save_index(idx)
    return idx


def save_index(idx):
    INDEX_FILE.write_text(json.dumps(dict(idx), ensure_ascii=False, indent=0))


def find_all(idx, vid, title, artist):
    """Every library file that is this song (same YouTube upload, or same title + artist)."""
    want_titles = title_variants(title)
    want_artists = artist_words(artist)
    out = [rel for rel, info in idx.items() if vid and info.get("id") == vid]
    for rel, info in idx.items():
        if rel in out:
            continue
        have = {norm(Path(rel).stem)} | title_variants(info.get("title", ""))
        have_artists = artist_words(info.get("artist", ""))
        if not shared_title(want_titles, have, want_artists | have_artists):
            continue
        # same title: count it as the same song unless both artists are known and share nothing.
        # Music videos often list the label's channel as artist, so the file's artist named in the
        # upload's title ('DIVINE - Kohinoor' on Mass Appeal India) counts too.
        if not want_artists or not have_artists or want_artists & have_artists \
                or artist_in_title(info.get("artist", ""), title):
            out.append(rel)
    return out


def find_existing(idx, vid, title, artist):
    """The library file that is already this song, or None."""
    found = find_all(idx, vid, title, artist)
    return found[0] if found else None


def find_duplicates(idx):
    """Groups of different files that hold the same song. Hard links (one file shown in
    several playlist folders) are one file, so they never count."""
    items = list(idx.items())
    parent = {}

    def root(x):
        while parent.get(x, x) != x:
            x = parent[x]
        return x

    by_ino = {}
    for rel, info in items:  # collapse hard links first
        by_ino.setdefault(info.get("ino") or rel, rel)
    reps = {rel: info for rel, info in items if by_ino[info.get("ino") or rel] == rel}
    for rel, info in reps.items():
        for other in find_all(reps, info.get("id"), info.get("title") or Path(rel).stem, info.get("artist", "")):
            if other != rel:
                parent[root(other)] = root(rel)
    groups = {}
    for rel in reps:
        groups.setdefault(root(rel), []).append(rel)
    out = []
    for files in groups.values():
        if len(files) < 2:
            continue
        files.sort(key=lambda r: keep_score(r, reps[r]), reverse=True)
        out.append([{"file": f, **{k: reps[f].get(k) for k in ("title", "artist", "dur", "br", "id")}} for f in files])
    return out


def keep_score(rel, info):
    """Which copy to keep: has its YouTube source, a clean name ('You'd' not 'You_d'), sits
    at the top of the library rather than in a stray folder, then the higher bitrate."""
    return (bool(info.get("id")), -rel.count("_"), -rel.count("/"), info.get("br") or 0)


def safe_folder(name):
    """Playlist title -> folder name: 'Top Rap Songs - Most Popular (2027)' -> 'Top Rap Songs'."""
    name = (name or "").strip()
    short = re.split(r"\s+[-–—|]\s+|\s*[\(\[|]", name)[0].strip()
    if len(short) >= 3:
        name = short
    name = re.sub(r"[/:\\]+", "-", name).strip(" .")
    return name[:60].strip() or "Playlist"


def link_into(idx, rel, folder_rel, artist=""):
    """Show an existing library file inside a playlist folder without copying it (hard link)."""
    src = LIBRARY / rel
    folder = LIBRARY / folder_rel
    folder.mkdir(parents=True, exist_ok=True)
    with MOVE_LOCK:
        for f in folder.iterdir():
            if f.is_file() and os.path.samefile(f, src):
                return str(f.relative_to(LIBRARY))
        dest = _free_name(folder, src.stem, src.suffix, artist)
        os.link(src, dest)
    info = dict(idx[rel])
    idx[str(dest.relative_to(LIBRARY))] = info
    return str(dest.relative_to(LIBRARY))


def clean_name(stem):
    """'EMIWAY - COMPANY (OFFICIAL MUSIC VIDEO) | Prod X' -> 'EMIWAY - COMPANY'; real titles are left alone."""
    noise = r"official|video|audio|lyric|visuali[sz]er|\bhd\b|4k|full song|prod\.?\b|out now"
    out = re.sub(r"\s*[\(\[]([^\)\]]*)[\)\]]", lambda m: "" if re.search(noise, m.group(1), re.I) else m.group(0), stem)
    out = re.sub(r"\s*\|.*$", "", out)  # '| Official Video | Label' tails
    out = re.sub(r"\s+", " ", out).strip(" -–")
    return out or stem


def _free_name(folder, stem, suffix, artist):
    dest = folder / f"{stem}{suffix}"
    if not dest.exists():
        return dest
    artist = (artist or "").split(",")[0].strip() or "2"
    base = f"{stem} - {artist}".replace("/", "_")
    dest, n = folder / f"{base}{suffix}", 2
    while dest.exists():
        dest, n = folder / f"{base} ({n}){suffix}", n + 1
    return dest


def same_title(idx, title, artist=""):
    """Library files whose title matches, whatever the artist: [(relpath, artist)]."""
    want = title_variants(title)
    mine = artist_words(artist)
    return [(rel, info.get("artist", "")) for rel, info in idx.items()
            if shared_title(want, {norm(Path(rel).stem)} | title_variants(info.get("title", "")),
                            mine | artist_words(info.get("artist", "")))]


def trash(idx, rels):
    """Move library files to the macOS Trash (Finder's Put Back works), then drop folders left empty."""
    paths = [LIBRARY / r for r in rels if (LIBRARY / r).exists()]
    if not paths:
        return 0
    script = 'tell application "Finder" to delete {' + ", ".join(
        'POSIX file "' + str(p).replace("\\", "\\\\").replace('"', '\\"') + '"' for p in paths) + "}"
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError("Finder couldn't move the files to the Trash: " + r.stderr.strip()[-200:])
    for p in paths:
        idx.pop(str(p.relative_to(LIBRARY)), None)
        d = p.parent
        while d != LIBRARY and LIBRARY in d.parents:
            junk = [f for f in d.iterdir() if f.name != ".DS_Store"]
            if junk:
                break
            for f in d.iterdir():
                f.unlink()
            d.rmdir()
            d = d.parent
    return len(paths)


# ---------------------------------------------------------------- lookup

def ytdlp_json(args, timeout=60):
    r = subprocess.run([YTDLP, *BASE_ARGS, "-J", *args], capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or "yt-dlp failed").strip().splitlines()[-1])
    return json.loads(r.stdout)


def entry_artist(e):
    a = e.get("artists") or e.get("artist") or e.get("uploader") or e.get("channel") or ""
    return ", ".join(a) if isinstance(a, list) else a


def lookup(vid):
    info = ytdlp_json(["--no-playlist", f"https://music.youtube.com/watch?v={vid}"])
    return {"id": info["id"], "title": info.get("track") or info.get("title", ""),
            "artist": entry_artist(info), "duration": info.get("duration")}


def search(query, n=1, youtube=False, full=False):
    """Top search hits. Flat (fast, ~2s) unless full=True, which adds artist + duration."""
    if youtube:
        url = f"ytsearch{n}:{query}"
    else:
        url = "https://music.youtube.com/search?q=" + urllib.request.quote(query) + "#songs"
    flat = [] if full else ["--flat-playlist"]
    data = ytdlp_json([*flat, "--playlist-items", f"1:{n}", url], timeout=120)
    hits = [e for e in data.get("entries", []) if e and e.get("id")]
    if not hits and not youtube:
        return search(query, n, youtube=True, full=full)
    return [{"id": e["id"], "title": e.get("track") or e.get("title", ""), "artist": entry_artist(e),
             "duration": e.get("duration")} for e in hits]


def spotify_query(url):
    """Spotify track link -> 'Song Artist' text to search YouTube Music with."""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    html = urllib.request.urlopen(req, timeout=15).read().decode("utf-8", "replace")
    m = re.search(r"<title>(.*?)</title>", html, re.S)
    t = (m.group(1) if m else "").replace("| Spotify", "")
    t = re.sub(r"\s*-\s*song( and lyrics)? by\s*", " ", t, flags=re.I)
    t = re.sub(r"&amp;", "&", t).strip()
    if not t:
        raise RuntimeError("couldn't read that Spotify link")
    return t


def resolve(item, args):
    """Turn a query or link into one {id,title,artist} candidate."""
    if "spotify.com" in item:
        item = spotify_query(item)
        say(f"  Spotify -> searching for: {item}")
    m = YT_ID.search(item)
    if m:
        return lookup(m.group(1))
    hits = search(item, 4 if args.pick else 1, youtube=args.yt, full=args.pick)
    if not hits:
        raise RuntimeError("no results")
    if not args.pick:
        return hits[0]
    for i, h in enumerate(hits, 1):
        say(f"  {i}. {h['title']} — {h['artist']}  [{fmt_dur(h['duration'])}]")
    choice = input("  Pick 1-4 (Enter = 1): ").strip() or "1"
    return hits[int(choice) - 1]


def fmt_dur(d):
    return f"{int(d) // 60}:{int(d) % 60:02d}" if d else "?"


# ---------------------------------------------------------------- download

def download(cand, idx, force=False, on_progress=None, folder=None):
    """Download one song into the library. Returns (status, relpath)."""
    existing = None if force else find_existing(idx, cand["id"], cand["title"], cand["artist"])
    if existing and not cand["artist"] and idx[existing].get("id") != cand["id"]:
        # only the title matched and we don't know this result's artist yet: check before skipping
        cand.update(lookup(cand["id"]))
        existing = find_existing(idx, cand["id"], cand["title"], cand["artist"])
    if existing:
        return "have", existing

    TMP_ROOT.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(dir=TMP_ROOT))
    try:
        p = subprocess.Popen(
            [YTDLP, *BASE_ARGS, *AUDIO_ARGS, "--no-playlist", "--newline",
             "--progress-template", "download:PCT %(progress._percent_str)s",
             "-o", str(work / "%(track,title)s.%(ext)s"),
             f"https://music.youtube.com/watch?v={cand['id']}"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        errors = []
        for line in p.stdout:
            line = line.strip()
            if line.startswith("PCT "):
                if on_progress:
                    try:
                        on_progress("downloading", float(line[4:].strip().rstrip("%")))
                    except ValueError:
                        pass
            elif line.startswith(("[ExtractAudio]", "[EmbedThumbnail]", "[Metadata]")):
                if on_progress:
                    on_progress("converting", 100.0)
            elif line.startswith("ERROR"):
                errors.append(line.replace("ERROR: ", "", 1))
        p.wait(timeout=600)
        files = [f for f in work.iterdir() if f.suffix == ".mp3"]
        if p.returncode != 0 or not files:
            raise RuntimeError(errors[-1] if errors else "download failed")
        src = files[0]
        with MOVE_LOCK:
            return _place(src, cand, idx, folder)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _place(src, cand, idx, folder=None):
    """Move a finished file into the library (or a playlist folder in it) under a free name, and index it."""
    target = LIBRARY / folder if folder else LIBRARY
    target.mkdir(parents=True, exist_ok=True)
    dest = _free_name(target, clean_name(src.stem), src.suffix, cand.get("artist"))
    shutil.move(str(src), str(dest))  # only finished files ever land in the library
    info = probe(dest)
    st = dest.stat()
    info["mtime"], info["ino"] = int(st.st_mtime), st.st_ino
    rel = str(dest.relative_to(LIBRARY))
    idx[rel] = info
    return "added", rel


# ---------------------------------------------------------------- commands

def cmd_add(args):
    if args.browser:
        BASE_ARGS.extend(["--cookies-from-browser", args.browser])
    idx = load_index()
    added = []
    for item in args.items:
        t0 = time.time()
        say(f"▶ {item}")
        try:
            cand = resolve(item, args)
            if cand["artist"]:
                say(f"  found: {cand['title']} — {cand['artist']}  [{fmt_dur(cand['duration'])}]")
            else:
                say(f"  found: {cand['title']}")
            status, name = download(cand, idx, force=args.force)
        except Exception as e:  # keep going with the rest
            say(f"  ✗ {e}")
            continue
        if status == "have":
            say(f"  ✓ already in your library: {name}   (use --force to download anyway)")
            added.append(Path(name).stem)
        else:
            artist = idx.get(name, {}).get("artist", "")
            say(f"  ✓ added in {time.time() - t0:.0f}s: {name}" + (f"  ({artist})" if artist else ""))
            added.append(Path(name).stem)
            notify("Song ready in djay", Path(name).stem)
    save_index(idx)
    if added:
        # the last title goes on the clipboard: in djay press ⌘F, ⌘V to find it
        subprocess.run(["pbcopy"], input=added[-1].encode())
        say(f"\nCopied “{added[-1]}” — in djay: ⌘F then ⌘V to find it.")


def cmd_sync(args):
    url = args.url
    if url.lower() in ("liked", "likes", "lm"):
        url = "https://music.youtube.com/playlist?list=LM"
    cookie = ["--cookies-from-browser", args.browser] if args.browser else []
    BASE_ARGS.extend(cookie)  # downloads need the login too
    if "list=LM" in url and not cookie:
        sys.exit("Liked songs are private: add --browser chrome (or brave / safari) "
                 "with a browser where you're signed in to YouTube Music.")
    say("Reading playlist...")
    data = ytdlp_json(["--flat-playlist", url], timeout=300)
    entries = [e for e in data.get("entries", []) if e.get("id")]
    idx = load_index()
    todo = []
    for e in entries:
        cand = {"id": e["id"], "title": e.get("title", ""), "artist": entry_artist(e),
                "duration": e.get("duration")}
        if not find_existing(idx, cand["id"], cand["title"], cand["artist"]):
            todo.append(cand)
    say(f"{data.get('title') or 'Playlist'}: {len(entries)} songs, {len(entries) - len(todo)} already in library, "
        f"{len(todo)} new.")
    for c in todo:
        say(f"  + {c['title']} — {c['artist']}")
    if not todo or args.dry_run:
        return
    if not args.yes and input(f"Download {len(todo)} songs into '{LIBRARY.name}'? [y/N] ").strip().lower() != "y":
        return

    log = HERE / "sync_failures.txt"
    done = fails = 0
    def one(c):
        try:
            return c, download(c, idx)[0], None
        except Exception as e:
            return c, "fail", str(e)
    with cf.ThreadPoolExecutor(args.jobs) as ex:
        for c, status, err in ex.map(one, todo):
            if status == "fail":
                fails += 1
                say(f"  ✗ {c['title']}: {err}")
                with log.open("a") as f:
                    f.write(f"{c['id']}\t{c['title']}\t{c['artist']}\t{err}\n")
            else:
                done += 1
                say(f"  ✓ [{done + fails}/{len(todo)}] {c['title']}")
            if (done + fails) % 10 == 0:
                save_index(idx)
    save_index(idx)
    say(f"\nDone: {done} added, {fails} failed" + (f" (see {log.name})" if fails else "") + ".")
    notify("Playlist sync finished", f"{done} songs added to {LIBRARY.name}")


def main():
    if not LIBRARY.is_dir():
        sys.exit(f"Library folder not found: {LIBRARY}")
    argv = sys.argv[1:]
    if argv and argv[0] == "sync":
        p = argparse.ArgumentParser(prog="songadd sync")
        p.add_argument("url", help="playlist URL, or 'liked' for YT Music liked songs")
        p.add_argument("--browser", help="read cookies from this browser (chrome, brave, safari, firefox)")
        p.add_argument("--dry-run", action="store_true", help="only list what's missing")
        p.add_argument("-y", "--yes", action="store_true", help="don't ask before downloading")
        p.add_argument("-j", "--jobs", type=int, default=3, help="parallel downloads (default 3)")
        cmd_sync(p.parse_args(argv[1:]))
    elif argv and argv[0] == "reindex":
        say(f"{len(load_index(rescan=True))} files indexed.")
    else:
        p = argparse.ArgumentParser(prog="songadd", description=__doc__,
                                    formatter_class=argparse.RawDescriptionHelpFormatter)
        p.add_argument("items", nargs="+", help="song name(s) or link(s)")
        p.add_argument("-p", "--pick", action="store_true", help="choose from the top 4 results")
        p.add_argument("--yt", action="store_true", help="search regular YouTube instead of YouTube Music")
        p.add_argument("-f", "--force", action="store_true", help="download even if it looks like a duplicate")
        p.add_argument("--browser", help="use this browser's YouTube login (if YouTube asks to confirm you're not a bot)")
        cmd_add(p.parse_args(argv))


if __name__ == "__main__":
    main()
