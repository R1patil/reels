import json
import os
import re
import tempfile
from typing import Dict, List, Any, Optional
import yt_dlp
from youtube_transcript_api import YouTubeTranscriptApi, TranscriptsDisabled, NoTranscriptFound, VideoUnavailable
from video_clipper import get_youtube_cookies_file


def extract_video_id(url_or_id: str) -> Optional[str]:
    """Extract YouTube video ID from various URL formats or raw ID."""
    if not url_or_id:
        return None
    url_or_id = url_or_id.strip()

    if re.fullmatch(r"[A-Za-z0-9_-]{11}", url_or_id):
        return url_or_id

    patterns = [
        r'(?:v=|\/v\/|youtu\.be\/|\/embed\/|\/shorts\/|\/live\/)([A-Za-z0-9_-]{11})',
        r'(?:watch\?.*v=)([A-Za-z0-9_-]{11})',
    ]
    for pattern in patterns:
        match = re.search(pattern, url_or_id)
        if match:
            return match.group(1)
    return None


def format_timestamp(seconds: float) -> str:
    """Convert seconds to MM:SS or HH:MM:SS format."""
    total_seconds = max(0, int(seconds))
    hours = total_seconds // 3600
    minutes = (total_seconds % 3600) // 60
    secs = total_seconds % 60
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def timestamp_to_seconds(ts: str) -> int:
    """Convert MM:SS or HH:MM:SS format to seconds."""
    parts = list(map(int, ts.strip().split(':')))
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    elif len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    return int(float(ts))


def _format_entries_result(video_id: str, parsed_entries: List[Dict[str, Any]], language: str, is_generated: bool) -> Dict[str, Any]:
    formatted_lines = [f"[{e['timestamp']}] {e['text']}" for e in parsed_entries]
    total_sec = parsed_entries[-1]["end"] if parsed_entries else 0
    return {
        "success": True,
        "video_id": video_id,
        "language": language,
        "is_generated": is_generated,
        "raw_entries": parsed_entries,
        "formatted_text": "\n".join(formatted_lines),
        "total_duration_sec": total_sec,
        "total_duration_str": format_timestamp(total_sec),
    }


def _vtt_time_to_sec(ts_str: str) -> float:
    parts = ts_str.strip().replace(",", ".").split(":")
    if len(parts) == 3:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    if len(parts) == 2:
        return int(parts[0]) * 60 + float(parts[1])
    return float(parts[0])


def _parse_vtt_file(path: str) -> List[Dict[str, Any]]:
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        content = f.read()

    entries: List[Dict[str, Any]] = []
    time_re = re.compile(r'((?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3})\s*-->\s*((?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3})')
    blocks = re.split(r'\r?\n\r?\n', content)
    for block in blocks:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not lines:
            continue
        m = None
        text_lines: List[str] = []
        for ln in lines:
            if m is None:
                found = time_re.search(ln)
                if found:
                    m = found
                    continue
            else:
                text_lines.append(ln)
        if not m or not text_lines:
            continue
        raw_txt = re.sub(r'<[^>]+>', '', " ".join(text_lines))
        clean_txt = re.sub(r'\s+', ' ', raw_txt).strip()
        if not clean_txt:
            continue
        if entries and entries[-1]["text"] == clean_txt:
            continue
        start_sec = _vtt_time_to_sec(m.group(1))
        end_sec = _vtt_time_to_sec(m.group(2))
        entries.append({
            "start": start_sec,
            "duration": max(0.0, end_sec - start_sec),
            "end": end_sec,
            "timestamp": format_timestamp(start_sec),
            "text": clean_txt,
        })
    return entries


def _parse_json3_file(path: str) -> List[Dict[str, Any]]:
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        data = json.load(f)

    entries: List[Dict[str, Any]] = []
    for ev in data.get("events", []):
        segs = ev.get("segs")
        if not segs:
            continue
        txt = "".join(s.get("utf8", "") for s in segs).replace("\n", " ").strip()
        txt = re.sub(r'\s+', ' ', txt)
        if not txt:
            continue
        start_sec = float(ev.get("tStartMs", 0)) / 1000.0
        dur_sec = float(ev.get("dDurationMs", 0)) / 1000.0
        if entries and entries[-1]["text"] == txt:
            continue
        entries.append({
            "start": start_sec,
            "duration": dur_sec,
            "end": start_sec + dur_sec,
            "timestamp": format_timestamp(start_sec),
            "text": txt,
        })
    return entries


def _get_transcript_via_ytdlp(video_id: str, custom_cookie_path: Optional[str] = None) -> Dict[str, Any]:
    """Fallback transcript extractor using yt-dlp multi-client subtitle download."""
    url = f"https://www.youtube.com/watch?v={video_id}"
    cookie_file = get_youtube_cookies_file(custom_cookie_path)
    last_err = ""

    for clients in (["tv", "android_vr"], ["ios", "mweb"], ["web_safari", "web"]):
        with tempfile.TemporaryDirectory() as tmpdir:
            ydl_opts: Dict[str, Any] = {
                "skip_download": True,
                "writesubtitles": True,
                "writeautomaticsub": True,
                "subtitleslangs": ["en", "en-US", "en-GB", "hi", "kn", "ta", "te", ".*"],
                "subtitlesformat": "json3/vtt",
                "outtmpl": os.path.join(tmpdir, "%(id)s"),
                "quiet": True,
                "no_warnings": True,
                "nocheckcertificate": True,
                "socket_timeout": 15,
                "extractor_args": {"youtube": {"player_client": clients}},
            }
            if cookie_file:
                ydl_opts["cookiefile"] = cookie_file

            try:
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    ydl.download([url])

                files = sorted(os.listdir(tmpdir))
                for fname in files:
                    fpath = os.path.join(tmpdir, fname)
                    entries: List[Dict[str, Any]] = []
                    if fname.endswith(".json3"):
                        entries = _parse_json3_file(fpath)
                    elif fname.endswith(".vtt"):
                        entries = _parse_vtt_file(fpath)
                    if entries:
                        return _format_entries_result(video_id, entries, "Auto / Subtitle", True)
            except Exception as e:
                last_err = str(e)

    return {"success": False, "error": last_err or "yt-dlp could not retrieve subtitles."}


def get_youtube_transcript(video_id: str, custom_cookie_path: Optional[str] = None) -> Dict[str, Any]:
    """
    Fetches transcript using YouTubeTranscriptApi 1.2.5+, with yt-dlp multi-client fallback
    when cloud server IPs are blocked by YouTube.
    """
    primary_err = ""
    try:
        api = YouTubeTranscriptApi()
        try:
            transcript_list = api.list(video_id)
        except AttributeError:
            transcript_list = YouTubeTranscriptApi.list_transcripts(video_id)

        transcript_obj = None
        try:
            transcript_obj = transcript_list.find_manually_created_transcript(['en', 'en-US', 'en-GB'])
        except Exception:
            try:
                transcript_obj = transcript_list.find_generated_transcript(['en', 'en-US', 'en-GB'])
            except Exception:
                try:
                    transcript_obj = transcript_list.find_transcript(['en'])
                except Exception:
                    for t in transcript_list:
                        transcript_obj = t
                        break

        if transcript_obj:
            raw_items = transcript_obj.fetch()
            parsed_entries = []
            for item in raw_items:
                start_sec = getattr(item, 'start', None) if not isinstance(item, dict) else item.get('start')
                duration = getattr(item, 'duration', 0) if not isinstance(item, dict) else item.get('duration', 0)
                text = getattr(item, 'text', '') if not isinstance(item, dict) else item.get('text', '')

                clean_txt = str(text).replace('\n', ' ').strip()
                start_f = float(start_sec or 0)
                dur_f = float(duration or 0)
                parsed_entries.append({
                    "start": start_f,
                    "duration": dur_f,
                    "end": start_f + dur_f,
                    "timestamp": format_timestamp(start_f),
                    "text": clean_txt,
                })

            if parsed_entries:
                return _format_entries_result(
                    video_id,
                    parsed_entries,
                    getattr(transcript_obj, 'language', 'English'),
                    getattr(transcript_obj, 'is_generated', True),
                )
        primary_err = "No English or matching transcript was found for this video."

    except TranscriptsDisabled:
        primary_err = "Subtitles/transcripts are disabled for this video by the creator."
    except NoTranscriptFound:
        primary_err = "No subtitles or transcripts could be found for this video."
    except VideoUnavailable:
        primary_err = "This video is unavailable (it may be private or removed)."
    except Exception as e:
        primary_err = f"Failed to retrieve transcript: {str(e)}"

    # Fallback: yt-dlp subtitle extraction (bypasses many youtube-transcript-api IP blocks)
    fallback_res = _get_transcript_via_ytdlp(video_id, custom_cookie_path=custom_cookie_path)
    if fallback_res.get("success"):
        return fallback_res

    combined_err = f"{primary_err}"
    is_ip_block = any(
        k in (primary_err + " " + fallback_res.get("error", "")).lower()
        for k in ("blocking requests from your ip", "ipblocked", "requestblocked", "not a bot", "cloud provider")
    )
    return {
        "success": False,
        "ip_blocked": is_ip_block,
        "error": combined_err,
    }
