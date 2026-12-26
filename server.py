#!/usr/bin/env python3
"""Song Adder app: a local web UI over songadd.py, served on http://127.0.0.1:8765.

Start it with ./start.sh (or the "Song Adder" app), which also opens the window.
"""
import json
import queue
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import songadd as sa  # noqa: E402

from ytmusicapi import YTMusic  # noqa: E402

PORT = int(__import__("os").environ.get("SONGADD_PORT", 8765))
WORKERS = 3
UI = HERE / "ui"

ytm = YTMusic()
lock = threading.RLock()          # guards idx and jobs
idx = sa.load_index()
jobs = {}                         # id -> job dict
order = []                        # job ids, newest last
work_q = queue.Queue()


# ---------------------------------------------------------------- library status

def status_for(vid, title, artist, folder=None):
    """new / have / clash (and infolder for a playlist folder), with the matching library files."""
    with lock:
        for j in jobs.values():
            if j["vid"] == vid and j["state"] in ("queued", "downloading", "converting"):
                return {"status": "queued"}
        found = sa.find_all(idx, vid, title, artist)
        if folder and any(f.startswith(folder + "/") for f in found):
            return {"status": "infolder", "file": next(f for f in found if f.startswith(folder + "/"))}
        if found:
            return {"status": "have", "file": found[0], "fileArtist": idx[found[0]].get("artist", "")}
        clashes = sa.same_title(idx, title, artist)
    if clashes:
        return {"status": "clash", "clashes": [{"file": f, "artist": a} for f, a in clashes[:3]]}
    return {"status": "new"}


def thumb_for(vid):
    return f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg"


def ytm_item(r):
    thumbs = r.get("thumbnails") or []
    return {
        "id": r["videoId"],
        "title": r.get("title", ""),
        "artist": ", ".join(a["name"] for a in r.get("artists") or [] if a.get("name")),
        "album": (r.get("album") or {}).get("name", "") if r.get("album") else "",
        "duration": r.get("duration_seconds"),
        "thumb": thumbs[-1]["url"] if thumbs else thumb_for(r["videoId"]),
        "explicit": bool(r.get("isExplicit")),
    }


def search(q, source):
    q = q.strip()
    note = None
    if "spotify.com" in q:
        q = sa.spotify_query(q)
        note = f"Spotify link: searching YouTube Music for “{q}”"
    m = sa.YT_ID.search(q)
    if m and ("youtu" in q):
        info = sa.lookup(m.group(1))
        items = [{"id": info["id"], "title": info["title"], "artist": info["artist"], "album": "",
                  "duration": info["duration"], "thumb": thumb_for(info["id"]), "explicit": False}]
        note = "Link: this exact upload"
    elif "list=" in q:
        return {"items": [], "note": "That’s a playlist link. Open the Sync tab to check it for missing songs."}
    elif source == "yt":
        data = sa.ytdlp_json(["--flat-playlist", "--playlist-items", "1:8", f"ytsearch8:{q}"])
        items = [{"id": e["id"], "title": e.get("title", ""), "artist": sa.entry_artist(e), "album": "",
                  "duration": e.get("duration"), "thumb": thumb_for(e["id"]), "explicit": False}
                 for e in data.get("entries", []) if e and e.get("id")]
    else:
        items = [ytm_item(r) for r in ytm.search(q, filter="songs", limit=8) if r.get("videoId")][:8]
        if not items:
            items = [ytm_item(r) for r in ytm.search(q, filter="videos", limit=8) if r.get("videoId")][:8]
    seen, unique = set(), []
    for it in items:  # YouTube Music often lists the single and the album version of one song
        key = (sa.norm(it["title"]), sa.norm(it["artist"]))
        if key not in seen:
            seen.add(key)
            unique.append(it)
    for it in unique:
        it.update(status_for(it["id"], it["title"], it["artist"]))
    return {"items": unique, "note": note}


# ---------------------------------------------------------------- jobs

def public(j):
    return {k: v for k, v in j.items() if not k.startswith("_")}


def enqueue(item, force=False, folder=None):
    with lock:
        for j in jobs.values():
            if j["vid"] == item["id"] and j["state"] in ("queued", "downloading", "converting") \
                    and j.get("folder") == folder:
                return j
        j = {"id": uuid.uuid4().hex[:10], "vid": item["id"], "title": item.get("title", ""),
             "artist": item.get("artist", ""), "thumb": item.get("thumb") or thumb_for(item["id"]),
             "duration": item.get("duration"), "state": "queued", "progress": 0.0, "file": None,
             "error": None, "added": time.time(), "finished": None, "_force": force, "folder": folder}
        jobs[j["id"]] = j
        order.append(j["id"])
    work_q.put(j["id"])
    return j


def worker():
    while True:
        jid = work_q.get()
        j = jobs.get(jid)
        if not j or j["state"] != "queued":
            continue
        j["state"] = "downloading"
        j["started"] = time.time()

        def progress(stage, pct):
            j["state"] = stage
            j["progress"] = max(j["progress"], pct or 0.0)

        cand = {"id": j["vid"], "title": j["title"], "artist": j["artist"], "duration": j["duration"]}
        try:
            # the lock only covers the duplicate check + final move inside download(); downloads run in parallel
            status, name = sa.download(cand, LockedIndex(), force=j["_force"], on_progress=progress,
                                       folder=j.get("folder"))
            if status == "have" and j.get("folder"):  # already in the library: show it in the playlist folder too
                name = sa.link_into(LockedIndex(), name, j["folder"], j["artist"])
                with lock:
                    sa.save_index(idx)
                status = "linked"
            j.update(state={"have": "have", "linked": "linked"}.get(status, "done"), file=name, progress=100.0)
            if status == "added":
                with lock:
                    sa.save_index(idx)
                subprocess.run(["pbcopy"], input=Path(name).stem.encode())
                sa.notify("Ready in djay", Path(name).stem)
        except Exception as e:  # noqa: BLE001
            j.update(state="failed", error=str(e)[:300])
        j["finished"] = time.time()


class LockedIndex(dict):
    """A view of idx whose reads and writes take the shared lock."""
    def items(self):
        with lock:
            return list(idx.items())

    def __contains__(self, k):
        with lock:
            return k in idx

    def pop(self, k, *d):
        with lock:
            return idx.pop(k, *d)

    def __getitem__(self, k):
        with lock:
            return idx[k]

    def __setitem__(self, k, v):
        with lock:
            idx[k] = v


def recent(n=12):
    with lock:
        seen, entries = set(), []
        for rel, info in sorted(idx.items(), key=lambda kv: kv[1].get("mtime", 0), reverse=True):
            if info.get("ino") not in seen:
                seen.add(info.get("ino"))
                entries.append((rel, info))
            if len(entries) == n:
                break
    return [{"file": rel, "title": Path(rel).stem, "artist": info.get("artist", ""), "mtime": info.get("mtime")}
            for rel, info in entries]


# ---------------------------------------------------------------- sync

def cookie_args(browser):
    return ["--cookies-from-browser", browser] if browser else []


def playlist_check(url, browser=None, folder=None):
    url = url.strip()
    if url.lower() in ("liked", "lm"):
        url = "https://music.youtube.com/playlist?list=LM"
    if "list=LM" in url and not browser:
        raise RuntimeError("Liked songs are private and can’t be read from a link. Add them to a playlist "
                           "set to Unlisted and paste that link instead.")
    data = sa.ytdlp_json([*cookie_args(browser), "--flat-playlist", url], timeout=300)
    title = data.get("title") or "Playlist"
    if "list=LM" in url:
        title = "Liked songs"
    folder = folder or sa.safe_folder(title)
    items, seen = [], set()
    for e in data.get("entries", []):
        if not e or not e.get("id") or e["id"] in seen:
            continue
        seen.add(e["id"])
        it = {"id": e["id"], "title": e.get("title", ""), "artist": sa.entry_artist(e), "album": "",
              "duration": e.get("duration"), "thumb": thumb_for(e["id"]), "explicit": False}
        it.update(status_for(it["id"], it["title"], it["artist"], folder))
        items.append(it)
    return {"title": title, "url": url, "folder": folder, "items": items}


def playlist_sync(folder, download, link):
    """Link songs you already have into the folder right away; queue the rest for download into it."""
    folder = sa.safe_folder(folder)
    (sa.LIBRARY / folder).mkdir(parents=True, exist_ok=True)
    linked = 0
    for it in link:
        if it.get("file") and (sa.LIBRARY / it["file"]).exists():
            sa.link_into(LockedIndex(), it["file"], folder, it.get("artist", ""))
            linked += 1
    with lock:
        sa.save_index(idx)
    queued = [public(enqueue(it, folder=folder)) for it in download]
    return {"folder": folder, "linked": linked, "jobs": queued}


def duplicates():
    with lock:
        snap = dict(idx)
    return sa.find_duplicates(snap)


# ---------------------------------------------------------------- http

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(u.query)
        try:
            if u.path == "/api/state":
                with lock:
                    js = [public(jobs[i]) for i in reversed(order)][:40]
                    count = len({v.get("ino") or k for k, v in idx.items()})
                return self.send_json({"library": sa.LIBRARY.name, "count": count, "jobs": js, "recent": recent()})
            if u.path == "/api/search":
                return self.send_json(search(qs.get("q", [""])[0], qs.get("source", ["ytm"])[0]))
            if u.path == "/api/ping":
                return self.send_json({"ok": True})
            return self.static(u.path)
        except Exception as e:  # noqa: BLE001
            return self.send_json({"error": str(e)[:300]}, 500)

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        if self.headers.get("Origin") not in (None, f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"):
            return self.send_json({"error": "forbidden"}, 403)  # only this app's own page may act
        try:
            b = self.body()
            if u.path == "/api/add":
                return self.send_json(public(enqueue(b["item"], force=bool(b.get("force")))))
            if u.path == "/api/status":
                return self.send_json({"items": [dict(id=it["id"], **status_for(it["id"], it["title"], it["artist"],
                                                                                b.get("folder")))
                                                 for it in b["items"]]})
            if u.path == "/api/add-many":
                return self.send_json({"jobs": [public(enqueue(it)) for it in b["items"]]})
            if u.path == "/api/retry":
                old = jobs[b["id"]]
                return self.send_json(public(enqueue({"id": old["vid"], "title": old["title"],
                                                      "artist": old["artist"], "thumb": old["thumb"],
                                                      "duration": old["duration"]}, force=old["_force"])))
            if u.path == "/api/clear":
                with lock:
                    keep = [i for i in order if jobs[i]["state"] in ("queued", "downloading", "converting")]
                    for i in order:
                        if i not in keep:
                            jobs.pop(i, None)
                    order[:] = keep
                return self.send_json({"ok": True})
            if u.path == "/api/reveal":
                path = (sa.LIBRARY / b["file"]).resolve()
                if sa.LIBRARY.resolve() in path.parents and path.exists():
                    subprocess.run(["open", "-R", str(path)])
                return self.send_json({"ok": True})
            if u.path == "/api/copy":
                subprocess.run(["pbcopy"], input=str(b.get("text", "")).encode())
                return self.send_json({"ok": True})
            if u.path == "/api/sync/check":
                return self.send_json(playlist_check(b.get("url", ""), None, b.get("folder")))
            if u.path == "/api/playlist/sync":
                return self.send_json(playlist_sync(b["folder"], b.get("download", []), b.get("link", [])))
            if u.path == "/api/duplicates":
                return self.send_json({"groups": duplicates()})
            if u.path == "/api/duplicates/trash":
                with lock:
                    known = set(idx)
                files = [f for f in b.get("files", []) if f in known]
                n = sa.trash(LockedIndex(), files)
                with lock:
                    sa.save_index(idx)
                return self.send_json({"trashed": n})
            if u.path == "/api/reindex":
                fresh = sa.load_index(rescan=True)
                with lock:
                    idx.clear()
                    idx.update(fresh)
                return self.send_json({"count": len(idx)})
            return self.send_json({"error": "not found"}, 404)
        except Exception as e:  # noqa: BLE001
            return self.send_json({"error": re.sub(r"\s+", " ", str(e))[:300]}, 500)

    def static(self, path):
        name = "index.html" if path in ("/", "") else path.lstrip("/")
        f = (UI / name).resolve()
        if UI.resolve() not in f.parents or not f.is_file():
            return self.send_json({"error": "not found"}, 404)
        ctype = {".html": "text/html", ".css": "text/css", ".js": "text/javascript",
                 ".svg": "image/svg+xml", ".png": "image/png"}.get(f.suffix, "application/octet-stream")
        data = f.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def main():
    for _ in range(WORKERS):
        threading.Thread(target=worker, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"Song Adder on http://127.0.0.1:{PORT}  ·  library: {sa.LIBRARY}  ({len(idx)} files)", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
