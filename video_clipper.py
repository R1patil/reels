import os
import re
import shutil
import subprocess
import tempfile
import av
import yt_dlp
from typing import Dict, Any, Optional, Tuple, List

CACHE_DIR = "downloads_cache"
OUTPUT_DIR = "output_reels"


def timestamp_to_seconds(ts: str) -> float:
    """Convert MM:SS or HH:MM:SS format to float seconds."""
    if not ts:
        return 0.0
    parts = list(map(float, ts.strip().split(':')))
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    elif len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    return float(ts)


def extract_vid(url_or_id: str) -> str:
    match = re.search(r'(?:v=|\/v\/|youtu\.be\/|\/embed\/|\/shorts\/|\/live\/)([A-Za-z0-9_-]{11})', url_or_id)
    if match:
        return match.group(1)
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", url_or_id.strip()):
        return url_or_id.strip()
    return "source_video"


def get_youtube_cookies_file(custom_cookie_path: Optional[str] = None) -> Optional[str]:
    """Resolves a YouTube cookies.txt path from user upload, Streamlit secrets, or env."""
    if custom_cookie_path and os.path.exists(custom_cookie_path) and os.path.getsize(custom_cookie_path) > 0:
        return custom_cookie_path

    cookies_text = os.environ.get("YOUTUBE_COOKIES", "")
    if not cookies_text:
        try:
            import streamlit as st
            if hasattr(st, "secrets"):
                cookies_text = st.secrets.get("YOUTUBE_COOKIES", "")
        except Exception:
            pass

    if cookies_text and cookies_text.strip():
        os.makedirs(CACHE_DIR, exist_ok=True)
        cookie_file = os.path.join(CACHE_DIR, "yt_cookies.txt")
        with open(cookie_file, "w", encoding="utf-8") as f:
            f.write(cookies_text.strip() + "\n")
        return cookie_file

    return None


def _find_cached_file(prefixes: List[str], exts: List[str], min_bytes: int) -> Optional[str]:
    for prefix in prefixes:
        for ext in exts:
            cand = os.path.join(CACHE_DIR, f"{prefix}.{ext}")
            if os.path.exists(cand) and os.path.getsize(cand) > min_bytes:
                return cand
    return None


def _build_ydl_opts(outtmpl: str, fmt: str, player_clients: List[str], cookie_file: Optional[str]) -> Dict[str, Any]:
    opts: Dict[str, Any] = {
        "format": fmt,
        "outtmpl": outtmpl,
        "quiet": True,
        "no_warnings": True,
        "nocheckcertificate": True,
        "retries": 3,
        "fragment_retries": 3,
        "socket_timeout": 20,
        "http_headers": {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            )
        },
    }
    if player_clients:
        opts["extractor_args"] = {"youtube": {"player_client": player_clients}}
    if cookie_file:
        opts["cookiefile"] = cookie_file
    return opts


def download_source_streams(
    video_url_or_id: str,
    custom_cookie_path: Optional[str] = None
) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """
    Downloads or locates cached 720p/HD video and audio streams.
    Tries multiple YouTube player clients and progressive fallback for cloud reliability.
    Returns (video_file_path, audio_file_path, error_message).
    """
    if os.path.exists(video_url_or_id):
        return video_url_or_id, None, None

    os.makedirs(CACHE_DIR, exist_ok=True)
    vid = extract_vid(video_url_or_id)
    v_prefixes = [f"{vid}_720p", f"{vid}_hd", f"{vid}_combined", vid]
    v_exts = ["mp4", "mkv", "webm"]
    a_prefixes = [f"{vid}_audio", vid]
    a_exts = ["m4a", "webm", "opus", "mp4"]

    actual_v = _find_cached_file(v_prefixes, v_exts, 50000)
    actual_a = _find_cached_file(a_prefixes, a_exts, 10000)

    if actual_v and (actual_a or f"{vid}_combined" in actual_v):
        return actual_v, actual_a, None

    full_url = video_url_or_id if video_url_or_id.startswith("http") else f"https://www.youtube.com/watch?v={vid}"
    cookie_file = get_youtube_cookies_file(custom_cookie_path)

    client_strategies = [
        ["tv", "android_vr"],
        ["ios", "mweb"],
        ["web_safari", "web"],
        [],
    ]

    last_error = ""
    v_tmpl = os.path.join(CACHE_DIR, f"{vid}_hd.%(ext)s")
    a_tmpl = os.path.join(CACHE_DIR, f"{vid}_audio.%(ext)s")
    c_tmpl = os.path.join(CACHE_DIR, f"{vid}_combined.%(ext)s")

    v_fmt = "136/232/bestvideo[height<=720][ext=mp4]/bestvideo[height<=720]/bestvideo[height<=1080]"
    a_fmt = "140/bestaudio[ext=m4a]/bestaudio"
    c_fmt = "22/18/best[height<=720][ext=mp4]/best[ext=mp4]/best"

    for clients in client_strategies:
        try:
            if not actual_v:
                with yt_dlp.YoutubeDL(_build_ydl_opts(v_tmpl, v_fmt, clients, cookie_file)) as ydl_v:
                    ydl_v.download([full_url])
                actual_v = _find_cached_file(v_prefixes, v_exts, 50000)

            if actual_v and not actual_a:
                try:
                    with yt_dlp.YoutubeDL(_build_ydl_opts(a_tmpl, a_fmt, clients, cookie_file)) as ydl_a:
                        ydl_a.download([full_url])
                    actual_a = _find_cached_file(a_prefixes, a_exts, 10000)
                except Exception as audio_err:
                    last_error = str(audio_err)

            if actual_v and actual_a:
                return actual_v, actual_a, None
        except Exception as e:
            last_error = str(e)

        # Fallback to single combined stream (video + audio in one file)
        if not actual_v or not actual_a:
            try:
                with yt_dlp.YoutubeDL(_build_ydl_opts(c_tmpl, c_fmt, clients, cookie_file)) as ydl_c:
                    ydl_c.download([full_url])
                comb = _find_cached_file([f"{vid}_combined"], v_exts, 50000)
                if comb:
                    return comb, None, None
            except Exception as comb_err:
                last_error = str(comb_err)

    if actual_v:
        return actual_v, actual_a, None
    return None, None, last_error or "Unknown yt-dlp download failure"


def _trim_with_ffmpeg_cli(v_path: str, a_path: Optional[str], output_path: str, start_sec: float, end_sec: float) -> bool:
    """Fast, low-RAM clip encoding using ffmpeg CLI when available (e.g., Streamlit Cloud Linux)."""
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        return False

    duration = max(1.0, end_sec - start_sec)
    cmd = [ffmpeg_bin, "-y", "-ss", f"{start_sec:.2f}", "-i", v_path]
    if a_path and os.path.exists(a_path):
        cmd.extend(["-ss", f"{start_sec:.2f}", "-i", a_path, "-map", "0:v:0", "-map", "1:a:0?"])
    cmd.extend([
        "-t", f"{duration:.2f}",
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-crf", "22",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-movflags", "+faststart",
        output_path,
    ])

    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        return res.returncode == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 1000
    except Exception:
        return False


def trim_and_encode_hd(v_path: str, a_path: Optional[str], output_path: str, start_sec: float, end_sec: float) -> bool:
    """Encodes sharp HD clip using ffmpeg CLI first, falling back to native PyAV."""
    if _trim_with_ffmpeg_cli(v_path, a_path, output_path, start_sec, end_sec):
        return True

    v_in = None
    a_in = None
    out_c = None
    try:
        v_in = av.open(v_path)
        audio_source = a_path if (a_path and os.path.exists(a_path)) else v_path
        a_in = av.open(audio_source)

        out_c = av.open(output_path, "w")
        video_in = v_in.streams.video[0]
        audio_in = a_in.streams.audio[0] if a_in.streams.audio else None

        fps = video_in.average_rate or video_in.guessed_rate or 30
        video_out = out_c.add_stream("libx264", rate=fps)
        video_out.width = video_in.codec_context.width
        video_out.height = video_in.codec_context.height
        video_out.pix_fmt = "yuv420p"
        video_out.options = {"preset": "ultrafast", "crf": "21"}

        audio_out = None
        if audio_in:
            audio_out = out_c.add_stream("aac", rate=audio_in.rate or 44100)
            audio_out.codec_context.sample_rate = audio_in.rate or 44100

        # 1. Process Video
        v_tb = video_in.time_base
        v_in.seek(max(0, int(start_sec / v_tb)), any_frame=False, backward=True, stream=video_in)
        first_v_pts = None
        for frame in v_in.decode(video_in):
            if frame.pts is None:
                continue
            sec = float(frame.pts * v_tb)
            if sec < start_sec:
                continue
            if sec > end_sec:
                break
            if first_v_pts is None:
                first_v_pts = frame.pts
            frame.pts = max(0, frame.pts - first_v_pts)
            for packet in video_out.encode(frame):
                out_c.mux(packet)

        for packet in video_out.encode():
            out_c.mux(packet)

        # 2. Process Audio
        if audio_in and audio_out:
            a_tb = audio_in.time_base
            a_in.seek(max(0, int(start_sec / a_tb)), any_frame=False, backward=True, stream=audio_in)
            first_a_pts = None
            for frame in a_in.decode(audio_in):
                if frame.pts is None:
                    continue
                sec = float(frame.pts * a_tb)
                if sec < start_sec:
                    continue
                if sec > end_sec:
                    break
                if first_a_pts is None:
                    first_a_pts = frame.pts
                frame.pts = max(0, frame.pts - first_a_pts)
                for packet in audio_out.encode(frame):
                    out_c.mux(packet)

            for packet in audio_out.encode():
                out_c.mux(packet)

        out_c.close()
        out_c = None
        return os.path.exists(output_path) and os.path.getsize(output_path) > 1000
    except Exception as e:
        print("HD Trim error:", e)
        return False
    finally:
        for handle in (out_c, v_in, a_in):
            if handle is not None:
                try:
                    handle.close()
                except Exception:
                    pass


def _format_download_error(raw_err: Optional[str]) -> str:
    err_lower = (raw_err or "").lower()
    if "sign in to confirm" in err_lower or "not a bot" in err_lower or "cookies" in err_lower:
        return (
            "YouTube blocked this cloud server IP with a bot check. "
            "Fix: Upload a YouTube `cookies.txt` file in the sidebar (or set `YOUTUBE_COOKIES` in Streamlit Secrets), "
            "OR upload your `.mp4` source video in the Clipping Options to cut HD reels immediately."
        )
    if "403" in err_lower or "forbidden" in err_lower:
        return (
            f"YouTube returned HTTP 403 Forbidden for the cloud server ({raw_err}). "
            "Try uploading a YouTube `cookies.txt` or source `.mp4` video in the sidebar."
        )
    return f"Could not download HD video streams. Details: {raw_err or 'Check the URL or internet connection.'}"


def cut_clip_with_ytdlp(
    video_url_or_id: str,
    start_time: str,
    end_time: str,
    output_filename: str,
    custom_cookie_path: Optional[str] = None,
    local_source_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Downloads HD source (or uses uploaded MP4) and trims reel clip with high resolution."""
    try:
        os.makedirs(OUTPUT_DIR, exist_ok=True)
        clean_name = re.sub(r'[^a-zA-Z0-9_\-\.]', '_', output_filename)
        if not clean_name.endswith('.mp4'):
            clean_name += '.mp4'
        out_path = os.path.join(OUTPUT_DIR, clean_name)

        start_sec = timestamp_to_seconds(start_time)
        end_sec = timestamp_to_seconds(end_time)
        if end_sec <= start_sec:
            end_sec = start_sec + 30.0

        # 1. Resolve source video (uploaded MP4 or YouTube download)
        if local_source_path and os.path.exists(local_source_path):
            v_file, a_file, dl_err = local_source_path, None, None
        else:
            v_file, a_file, dl_err = download_source_streams(video_url_or_id, custom_cookie_path=custom_cookie_path)

        if not v_file or not os.path.exists(v_file):
            return {
                "success": False,
                "error": _format_download_error(dl_err),
            }

        # 2. Trim and encode in HD
        ok = trim_and_encode_hd(v_file, a_file, out_path, start_sec, end_sec)
        if ok and os.path.exists(out_path):
            return {
                "success": True,
                "file_path": out_path,
                "message": f"Successfully clipped HD reel to {out_path}",
            }
        return {
            "success": False,
            "error": "Downloaded stream successfully, but failed to encode the HD video segment.",
        }
    except Exception as e:
        return {
            "success": False,
            "error": f"Clipping error: {str(e)}",
        }
