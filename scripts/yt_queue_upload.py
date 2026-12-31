#!/usr/bin/env python3
"""
GitHub Actions YouTube Data API v3 uploader for sina45001-stack/business-videos.
Pure Python stdlib — zero extra dependencies, ZERO hardcoded secrets.

Required environment variables (passed via GitHub Actions Secrets):
  - YOUTUBE_CLIENT_ID
  - YOUTUBE_CLIENT_SECRET
  - YOUTUBE_REFRESH_TOKEN

Supports two modes:
  1. Queue folder: queue/<slug>/{video.mp4, thumbnail.jpg, metadata.json}
  2. Existing manifest.json entry key (e.g. 11-indian-wedding-economy-yt)
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG_PATH = ROOT / "uploaded_log.json"
MANIFEST_PATH = ROOT / "manifest.json"
QUEUE_DIR = ROOT / "queue"

TOKEN_URL = "https://oauth2.googleapis.com/token"
UPLOAD_INIT_URL = "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status"
THUMB_URL_TMPL = "https://www.googleapis.com/upload/youtube/v3/thumbnails/set?videoId={video_id}&uploadType=media"


def load_log() -> dict:
    if LOG_PATH.exists():
        return json.loads(LOG_PATH.read_text(encoding="utf-8"))
    return {}


def save_log(log: dict):
    LOG_PATH.write_text(json.dumps(log, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def get_access_token(client_id: str, client_secret: str, refresh_token: str) -> str:
    data = urllib.parse.urlencode({
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh_token,
        "grant_type": "refresh_token",
    }).encode("utf-8")
    req = urllib.request.Request(TOKEN_URL, data=data, method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))["access_token"]
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"OAuth token refresh failed (HTTP {e.code}): {body[:400]}") from e


def upload_video_resumable(access_token: str, mp4_path: Path, body_meta: dict) -> dict:
    size = mp4_path.stat().st_size
    init_req = urllib.request.Request(
        UPLOAD_INIT_URL,
        data=json.dumps(body_meta).encode("utf-8"),
        method="POST",
    )
    init_req.add_header("Authorization", f"Bearer {access_token}")
    init_req.add_header("Content-Type", "application/json; charset=UTF-8")
    init_req.add_header("X-Upload-Content-Length", str(size))
    init_req.add_header("X-Upload-Content-Type", "video/mp4")
    try:
        with urllib.request.urlopen(init_req, timeout=60) as resp:
            upload_url = resp.headers.get("Location")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Upload init failed (HTTP {e.code}): {body[:500]}") from e
    if not upload_url:
        raise RuntimeError("Missing resumable upload Location header from YouTube.")

    print(f"Uploading {mp4_path.name} ({size / (1024 * 1024):.2f} MB)...", flush=True)
    with mp4_path.open("rb") as fh:
        mp4_bytes = fh.read()
    put_req = urllib.request.Request(upload_url, data=mp4_bytes, method="PUT")
    put_req.add_header("Authorization", f"Bearer {access_token}")
    put_req.add_header("Content-Type", "video/mp4")
    put_req.add_header("Content-Length", str(size))
    try:
        with urllib.request.urlopen(put_req, timeout=600) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Video PUT failed (HTTP {e.code}): {body[:500]}") from e


def upload_thumbnail(access_token: str, video_id: str, thumb_path: Path):
    thumb_bytes = thumb_path.read_bytes()
    url = THUMB_URL_TMPL.format(video_id=video_id)
    req = urllib.request.Request(url, data=thumb_bytes, method="POST")
    req.add_header("Authorization", f"Bearer {access_token}")
    req.add_header("Content-Type", "image/jpeg")
    req.add_header("Content-Length", str(len(thumb_bytes)))
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            _ = resp.read()
        print(f"Thumbnail uploaded: {thumb_path.name}", flush=True)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        print(f"Warning: thumbnail upload failed (HTTP {e.code}): {body[:300]}", flush=True)


def resolve_job(target: str, log: dict):
    # 1. Check queue/<target>
    if target == "next_pending":
        if QUEUE_DIR.is_dir():
            for d in sorted(QUEUE_DIR.iterdir()):
                if d.is_dir() and (d / "metadata.json").exists() and d.name not in log:
                    return load_queue_job(d)
        if MANIFEST_PATH.exists():
            for item in json.loads(MANIFEST_PATH.read_text(encoding="utf-8")):
                if item["key"] not in log:
                    return load_manifest_job(item)
        return None

    qdir = QUEUE_DIR / target
    if qdir.is_dir() and (qdir / "metadata.json").exists():
        return load_queue_job(qdir)

    if MANIFEST_PATH.exists():
        for item in json.loads(MANIFEST_PATH.read_text(encoding="utf-8")):
            if item["key"] == target:
                return load_manifest_job(item)

    raise FileNotFoundError(f"Video target not found in queue/ or manifest.json: {target}")


def load_queue_job(qdir: Path) -> dict:
    meta = json.loads((qdir / "metadata.json").read_text(encoding="utf-8"))
    mp4 = qdir / meta.get("video_file", "video.mp4")
    thumb = qdir / meta.get("thumbnail_file", "thumbnail.jpg")
    return {
        "key": qdir.name,
        "mp4": mp4,
        "thumb": thumb if thumb.exists() else None,
        "title": meta["title"],
        "description": meta["description"],
        "tags": meta.get("tags", ["indian business", "business hindi"]),
        "category_id": str(meta.get("category_id", "27")),
        "language": meta.get("language", "hi"),
        "contains_synthetic_media": bool(meta.get("contains_synthetic_media", True)),
        "default_privacy": meta.get("privacy_status", "private"),
    }


def load_manifest_job(item: dict) -> dict:
    mp4 = ROOT / item["src"]
    thumb = ROOT / item["thumb"]
    desc = (
        f"{item['title']}\n\n"
        "Trending Indian business case study & unit economics explained in simple Hindi/Hinglish.\n\n"
        "Subscribe to Biz Decoded Hindi for daily verified business breakdowns!\n\n"
        "#IndianBusiness #BusinessHindi #BizDecodedHindi"
    )
    return {
        "key": item["key"],
        "mp4": mp4,
        "thumb": thumb if thumb.exists() else None,
        "title": item["title"],
        "description": desc,
        "tags": [
            "indian business",
            "business case study hindi",
            "unit economics",
            "biz decoded hindi",
            "startup india",
            "finance hindi",
        ],
        "category_id": "27",
        "language": "hi",
        "contains_synthetic_media": True,
        "default_privacy": "private",
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--target", default="next_pending", help="queue/<slug>, manifest key, or next_pending")
    p.add_argument("--privacy", default="private", choices=["private", "unlisted", "public"])
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()

    log = load_log()
    job = resolve_job(args.target.strip(), log)
    if job is None:
        print("No pending videos left to upload.")
        return

    if job["key"] in log and not args.dry_run:
        print(f"SKIP: '{job['key']}' already uploaded -> {log[job['key']]['url']}")
        return

    if not job["mp4"].exists():
        raise FileNotFoundError(f"MP4 file missing: {job['mp4']}")

    body_meta = {
        "snippet": {
            "title": job["title"][:100],
            "description": job["description"][:4950],
            "tags": job["tags"][:15],
            "categoryId": job["category_id"],
            "defaultLanguage": job["language"],
            "defaultAudioLanguage": job["language"],
        },
        "status": {
            "privacyStatus": args.privacy or job["default_privacy"],
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": job["contains_synthetic_media"],
        },
    }

    if args.dry_run:
        print(json.dumps({
            "key": job["key"],
            "mp4": str(job["mp4"]),
            "size_mb": round(job["mp4"].stat().st_size / (1024 * 1024), 2),
            "thumbnail": str(job["thumb"]) if job["thumb"] else None,
            "metadata": body_meta,
        }, indent=2, ensure_ascii=False))
        return

    cid = os.environ.get("YOUTUBE_CLIENT_ID", "").strip()
    csec = os.environ.get("YOUTUBE_CLIENT_SECRET", "").strip()
    rtok = os.environ.get("YOUTUBE_REFRESH_TOKEN", "").strip()
    missing = [k for k, v in [
        ("YOUTUBE_CLIENT_ID", cid),
        ("YOUTUBE_CLIENT_SECRET", csec),
        ("YOUTUBE_REFRESH_TOKEN", rtok),
    ] if not v]
    if missing:
        print(f"ERROR: Missing GitHub Secrets: {', '.join(missing)}", file=sys.stderr)
        sys.exit(2)

    token = get_access_token(cid, csec, rtok)
    res = upload_video_resumable(token, job["mp4"], body_meta)
    vid = res["id"]
    url = f"https://youtu.be/{vid}"
    print(f"SUCCESS ({args.privacy}): {url}", flush=True)

    if job["thumb"]:
        upload_thumbnail(token, vid, job["thumb"])

    log[job["key"]] = {
        "video_id": vid,
        "url": url,
        "title": job["title"],
        "privacy": args.privacy,
        "uploaded_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    save_log(log)


if __name__ == "__main__":
    main()
