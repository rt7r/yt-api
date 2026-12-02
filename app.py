import os
import gc
import secrets
import urllib.parse
import subprocess
import json
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask
import yt_dlp

app = FastAPI()

API_SECRET = "my_secret_key_2026"
DL_DIR = "/app/downloads"
COOKIE_PATH = "/app/yt_cookies.txt"
os.makedirs(DL_DIR, exist_ok=True)


def _cleanup_files(paths: list[str]) -> None:
    for p in paths:
        if p and os.path.exists(p):
            try:
                os.remove(p)
            except Exception:
                pass
    gc.collect()


def _get_dims(file_path: str) -> tuple[int, int, int]:
    try:
        cmd = [
            "ffprobe", "-v", "error",
            "-select_streams", "v:0",
            "-show_entries", "stream=width,height,duration",
            "-of", "json", file_path
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=10)
        streams = json.loads(res.stdout).get("streams", [])
        if streams:
            return (
                int(streams[0].get("width") or 0),
                int(streams[0].get("height") or 0),
                int(float(streams[0].get("duration") or 0)),
            )
    except Exception:
        pass
    return 0, 0, 0


@app.get("/")
def health():
    return {"status": "running"}


@app.get("/download")
def download_media(
    video_id: str = Query(..., min_length=11, max_length=11),
    mode: str = Query("audio"),
    quality: str = Query(""),
    key: str = Query(...),
):
    if key != API_SECRET:
        raise HTTPException(status_code=403, detail="Invalid API key")

    url = f"https://www.youtube.com/watch?v={video_id}"
    uid = secrets.token_hex(4)
    is_audio = (mode == "audio")
    has_cookies = os.path.exists(COOKIE_PATH) and os.path.getsize(COOKIE_PATH) > 50
    attempts = [True, False] if has_cookies else [False]

    info = None
    file_path = None
    last_err = ""

    for use_cookies in attempts:
        clients = ["tv", "web_embedded", "mweb_embedded"] if use_cookies else ["android_vr", "web_embedded", "mweb_embedded", "tv"]
        opts = {
            "quiet": True,
            "no_warnings": True,
            "geo_bypass": True,
            "nocheckcertificate": True,
            "noplaylist": True,
            "cachedir": False,
            "concurrent_fragment_downloads": 2,
            "outtmpl": os.path.join(DL_DIR, f"{video_id}_{uid}.%(ext)s"),
            "remote_components": ["ejs:github"],
            "js_runtimes": {"deno": {"path": "/usr/local/bin/deno"}},
            "extractor_args": {"youtube": {"player_client": clients}},
        }
        if use_cookies:
            opts["cookiefile"] = COOKIE_PATH

        if is_audio:
            opts["format"] = "bestaudio[ext=m4a]/bestaudio/best"
            opts["format_sort"] = ["ext:m4a", "abr", "+size"]
        else:
            target_res = int(quality) if quality.isdigit() else 720
            max_dim = int(target_res * 16 / 9)
            opts["format"] = (
                f"bestvideo[width<={max_dim}][height<={max_dim}]+bestaudio/"
                f"bestvideo[height<={target_res}]+bestaudio/"
                f"best[width<={max_dim}][height<={max_dim}]/"
                f"best[height<={target_res}]/best"
            )
            opts["format_sort"] = [f"res:{target_res}", "ext:mp4:m4a"]
            opts["merge_output_format"] = "mp4"

        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
                file_path = ydl.prepare_filename(info)
                break
        except Exception as e:
            last_err = str(e)
            for f in os.listdir(DL_DIR):
                if f.startswith(f"{video_id}_{uid}"):
                    _cleanup_files([os.path.join(DL_DIR, f)])

    if not info or not file_path:
        raise HTTPException(status_code=500, detail=last_err or "Download failed")

    if not os.path.exists(file_path):
        base = os.path.splitext(os.path.basename(file_path))[0]
        for f in os.listdir(DL_DIR):
            if f.startswith(base) and not f.endswith(".part"):
                file_path = os.path.join(DL_DIR, f)
                break

    if not os.path.exists(file_path) or os.path.getsize(file_path) <= 1024:
        raise HTTPException(status_code=500, detail="Empty file")

    title = info.get("title") or "بدون عنوان"
    performer = info.get("channel") or info.get("uploader") or ""
    duration = int(info.get("duration") or 0)
    width = int(info.get("width") or 0)
    height = int(info.get("height") or 0)

    if not is_audio:
        pw, ph, pdur = _get_dims(file_path)
        if pw and ph:
            width, height = pw, ph
        if pdur and not duration:
            duration = pdur

    headers = {
        "X-Title": urllib.parse.quote(str(title)),
        "X-Performer": urllib.parse.quote(str(performer)),
        "X-Duration": str(duration),
        "X-Width": str(width),
        "X-Height": str(height),
    }

    media_type = "audio/mp4" if is_audio else "video/mp4"
    dl_name = f"{video_id}.m4a" if is_audio else f"{video_id}.mp4"

    return FileResponse(
        path=file_path,
        media_type=media_type,
        filename=dl_name,
        headers=headers,
        background=BackgroundTask(_cleanup_files, [file_path]),
    )
