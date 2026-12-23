import os, re, shutil, subprocess, tempfile, threading, time, uuid, zipfile
from urllib.parse import urlparse
from flask import Flask, jsonify, request, send_file
from yt_dlp import YoutubeDL

app = Flask(__name__)
JOBS = {}
MAX_VIDEOS = int(os.getenv("MAX_VIDEOS", "300"))
MAX_ACTIVE = 3
HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
FORMAT = "bv*[vcodec!=none]+ba/b[vcodec!=none]" if HAS_FFMPEG else "b[vcodec!=none]"
SITES = ("tiktok.com", "instagram.com", "youtube.com", "youtu.be", "facebook.com", "fb.watch",
         "x.com", "twitter.com", "pinterest.com", "pin.it", "reddit.com", "vimeo.com",
         "snapchat.com", "dailymotion.com", "twitch.tv", "threads.net")
EXT = (".mp4", ".mov", ".m4v", ".webm", ".mkv", ".mp3", ".m4a")

def sort_for(q):
    cap = f"res:{q}" if q in ("1080", "720", "480") else "res"  # "res" = jitna bada mile (4K tak)
    return [cap, "vcodec:h264", "acodec:aac", "br"] if HAS_FFMPEG else ["vcodec:h264", cap, "br"]

def ok_url(u):
    """Sirf allowed sites (server ka galat istemal rokne ke liye)."""
    p = urlparse(u)
    host = (p.hostname or "").lower()
    return p.scheme == "https" and any(host == d or host.endswith("." + d) for d in SITES)

def parse(text):
    out = []
    for item in re.findall(r"https://\S+|tiktokuser:[\w-]+|@[\w.]{2,24}", text):
        if item.startswith("@"):
            item = "https://www.tiktok.com/" + item
        elif not item.startswith("tiktokuser:") and not ok_url(item):
            return []
        out.append(item)
    return list(dict.fromkeys(out))[:MAX_VIDEOS]

def friendly(e):
    m = re.sub(r"\x1b\[[0-9;]*m", "", str(e))
    if "secondary user ID" in m:
        return "TikTok ne is profile ki list nahi di. Video links alag-alag paste karein."
    if "Sign in" in m or "login" in m.lower():
        return "Is link ke liye login ya bot-check chahiye, server se nahi ho paya."
    return m[:200]

def item(e, url):
    th = e.get("thumbnail") or next((t["url"] for t in reversed(e.get("thumbnails") or []) if t.get("url")), None)
    return {"url": url, "title": (e.get("title") or e.get("description") or "Video")[:120],
            "thumb": th, "dur": e.get("duration")}

def flatten(info, link):
    if info.get("entries") is None:
        yield item(info, link)
        return
    for e in info["entries"]:
        if not e:
            continue
        if e.get("entries") is not None:
            yield from flatten(e, None)
        else:
            u = next((x for x in (e.get("url"), e.get("webpage_url")) if x and ok_url(x)), None)
            if u:
                yield item(e, u)

def fix_for_iphone(path):
    """H.265 video par hvc1 tag lagata hai, bina quality ghataye."""
    if not HAS_FFMPEG:
        return
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=codec_name", "-of", "csv=p=0", path], capture_output=True, text=True)
    if probe.stdout.strip() == "hevc":
        tmp = path + ".tmp.mp4"
        done = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", path,
                               "-c", "copy", "-tag:v", "hvc1", tmp])
        if done.returncode == 0:
            os.replace(tmp, path)
        elif os.path.exists(tmp):
            os.remove(tmp)

def run(job, videos, q, audio):
    d = job["dir"]
    opts = {"outtmpl": os.path.join(d, "%(uploader|user)s_%(title).60s_%(id)s.%(ext)s"),
            "restrictfilenames": True, "merge_output_format": "mp4/mkv", "quiet": True,
            "retries": 3, "sleep_interval": 1 if len(videos) > 1 else 0}
    if audio:
        opts["format"] = "ba/b"
        if HAS_FFMPEG:
            opts["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "0"}]
    else:
        opts.update(format=FORMAT, format_sort=sort_for(q))
    z = zipfile.ZipFile(os.path.join(d, "videos.zip"), "w", zipfile.ZIP_STORED) if len(videos) > 1 else None
    try:
        for url in videos:
            try:
                with YoutubeDL(opts) as y:
                    y.download([url])
                for name in os.listdir(d):
                    if name.endswith(EXT):
                        full = os.path.join(d, name)
                        fix_for_iphone(full)
                        if z:
                            z.write(full, name)  # seedha ZIP mein, taaki jagah bache
                            os.remove(full)
                        else:
                            job["file"] = full
                job["done"] += 1
            except Exception as e:
                app.logger.warning("skip %s: %s", url, e)
                job["failed"] += 1
                job["error"] = friendly(e)
    finally:
        if z:
            z.close()
            job["file"] = z.filename
    if job["done"] and job["file"]:
        job.update(state="ready", error="", time=time.time())
    else:
        job.update(state="error", error=job["error"] or "Download nahi hua.", time=time.time())

def cleanup():
    for key, job in list(JOBS.items()):
        if job["state"] in ("ready", "error") and time.time() - job["time"] > 3600:
            shutil.rmtree(job["dir"], ignore_errors=True)
            JOBS.pop(key, None)

@app.get("/")
def home():
    return send_file("index.html")

@app.post("/api/list")
def list_videos():
    links = parse((request.get_json(silent=True) or {}).get("text", ""))
    if not links:
        return jsonify(error="Sahi link daalein (YouTube, Instagram, TikTok, Facebook...)."), 400
    seen, items = set(), []
    try:
        for link in links:
            with YoutubeDL({"extract_flat": True, "quiet": True, "playlistend": MAX_VIDEOS}) as y:
                for it in flatten(y.extract_info(link, download=False), link):
                    if it["url"] not in seen:
                        seen.add(it["url"])
                        items.append(it)
    except Exception as e:
        return jsonify(error=friendly(e)), 502
    if not items:
        return jsonify(error="Koi public video nahi mila."), 404
    return jsonify(items=items[:MAX_VIDEOS])

@app.post("/api/start")
def start():
    cleanup()
    data = request.get_json(silent=True) or {}
    urls = list(dict.fromkeys(data.get("urls") or []))[:MAX_VIDEOS]
    if not urls or not all(isinstance(u, str) and ok_url(u) for u in urls):
        return jsonify(error="Sahi video links nahi mile."), 400
    if sum(j["state"] == "downloading" for j in JOBS.values()) >= MAX_ACTIVE:
        return jsonify(error="Server busy hai, thodi der baad try karein."), 429
    q = data.get("q") if data.get("q") in ("1080", "720", "480") else "best"
    key = uuid.uuid4().hex
    JOBS[key] = dict(state="downloading", total=len(urls), done=0, failed=0, error="", file=None,
                     dir=tempfile.mkdtemp(), time=time.time())
    threading.Thread(target=run, args=(JOBS[key], urls, q, bool(data.get("audio"))), daemon=True).start()
    return jsonify(id=key)

@app.get("/api/status/<key>")
def status(key):
    job = JOBS.get(key)
    if not job:
        return jsonify(error="Download expire ho gaya. Dobara shuru karein."), 404
    return jsonify({k: job[k] for k in ("state", "total", "done", "failed", "error")})

@app.get("/api/file/<key>")
def file(key):
    job = JOBS.get(key)
    if not job or job["state"] != "ready":
        return "File taiyaar nahi hai", 404
    return send_file(job["file"], as_attachment=True, download_name=os.path.basename(job["file"]))

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "5000")))
