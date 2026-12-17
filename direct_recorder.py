"""24/7 Direct Live Stream Watcher, FFmpeg HLS Capture & MP4 Finalizer for sestompe.

Independently checks live streams directly on TikTok, Twitch, Kick, YouTube, Bigo Live,
Chzzk, AfreecaTV, TwitCast, etc. without waiting for external archives:
  - Instant live detection & healthy playable HLS stream probing
  - Guaranteed FFmpeg live HLS capture with real-time progress metrics (elapsed time, MB written, bitrate, live frames)
  - Crash recovery + lossless MP4 remux (`-bsf:a aac_adtstoasc -movflags +faststart`)
  - Optional automatic handoff to BackupManager (Telegram / Google Drive / S3) on completion
"""
import collections
import ctypes
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from urllib.parse import quote

import requests

# IMPORTANT: Always import yt_dlp BEFORE streamlink so yt_dlp's urllib3 wrapper
# never wraps streamlink's Urllib3UtilUrlPercentReOverride and breaks urllib3 URL parsing.
try:
    import yt_dlp

    HAS_YTDLP = True
except Exception:
    HAS_YTDLP = False

try:
    import streamlink

    HAS_STREAMLINK = True
except Exception:
    HAS_STREAMLINK = False


DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
TIKTOK_REFERER = "https://www.tiktok.com/"
_REC_ID_RE = re.compile(r"^([a-z0-9]+)_(.+)_(\d{8})_(\d{6})_([0-9a-f]{4,8})$")


def _now_iso():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_rec_id(rec_id):
    """Extract (platform, username, started_iso, start_ts) from a recording directory name."""
    s = str(rec_id or "").strip()
    m = _REC_ID_RE.match(s)
    if m:
        plat, user, ymd, hms, _hex = m.groups()
        try:
            dt = datetime.strptime(f"{ymd}_{hms}", "%Y%m%d_%H%M%S").replace(tzinfo=timezone.utc)
            return plat.lower(), user, dt.isoformat().replace("+00:00", "Z"), dt.timestamp()
        except Exception:
            return plat.lower(), user, None, 0.0
    parts = s.split("_")
    plat = parts[0].lower() if len(parts) >= 2 else "tiktok"
    if len(parts) >= 5:
        user = "_".join(parts[1:-3])
    elif len(parts) >= 4:
        user = "_".join(parts[1:-2])
    elif len(parts) >= 2:
        user = parts[1]
    else:
        user = "stream"
    return plat, user, None, 0.0


def _win_no_window_flags():
    if os.name != "nt":
        return 0
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))


def _win_detached_flags():
    if os.name != "nt":
        return 0
    return (
        int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
        | int(getattr(subprocess, "DETACHED_PROCESS", 0x00000008))
        | int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200))
    )


def _is_pid_alive(pid):
    try:
        ip = int(pid or 0)
    except Exception:
        return False
    if ip <= 0:
        return False
    if os.name == "nt":
        try:
            kernel32 = ctypes.windll.kernel32
            h = kernel32.OpenProcess(0x1000, False, ip)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return False
            try:
                exit_code = ctypes.c_ulong(0)
                ok = kernel32.GetExitCodeProcess(h, ctypes.byref(exit_code))
                return bool(ok and exit_code.value == 259)  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(h)
        except Exception:
            return False
    try:
        os.kill(ip, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return False


def _list_running_ffmpeg_processes():
    """Return list of (pid, cmdline) for currently alive ffmpeg processes."""
    out = []
    if os.name == "nt":
        try:
            p = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "Get-CimInstance Win32_Process -Filter \"Name='ffmpeg.exe'\" | ForEach-Object { \"$($_.ProcessId)|$($_.CommandLine)\" }",
                ],
                capture_output=True,
                text=True,
                timeout=8,
                creationflags=_win_no_window_flags(),
            )
            for line in (p.stdout or "").splitlines():
                line = line.strip()
                if "|" not in line:
                    continue
                pid_s, cmdline = line.split("|", 1)
                try:
                    out.append((int(pid_s.strip()), cmdline))
                except Exception:
                    pass
        except Exception:
            pass
        return out

    try:
        for name in os.listdir("/proc"):
            if not name.isdigit():
                continue
            try:
                with open(f"/proc/{name}/cmdline", "rb") as f:
                    raw = f.read().replace(b"\x00", b" ").decode("utf-8", errors="ignore")
                if "ffmpeg" in raw.lower():
                    out.append((int(name), raw))
            except Exception:
                pass
    except Exception:
        pass
    return out


def _terminate_pid(pid, proc=None):
    """Stop an owned Popen or adopted detached FFmpeg process cleanly."""
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=4)
            return
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=3)
                return
            except Exception:
                pass

    try:
        ip = int(pid or 0)
    except Exception:
        ip = 0
    if ip <= 0 or not _is_pid_alive(ip):
        return

    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(ip), "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_win_no_window_flags(),
                timeout=8,
            )
        except Exception:
            pass
    else:
        try:
            os.kill(ip, signal.SIGTERM)
            for _ in range(15):
                if not _is_pid_alive(ip):
                    return
                time.sleep(0.2)
            os.kill(ip, signal.SIGKILL)
        except Exception:
            pass


def _fmt_bytes(n):
    n = float(n or 0)
    if n <= 0:
        return "0 MB"
    mb = n / (1024 * 1024)
    if mb >= 1024:
        return f"{mb / 1024:.2f} GB"
    return f"{mb:.1f} MB"


class DirectRecorderManager:
    """Thread-safe 24/7 direct live resolver, FFmpeg HLS capture manager & background scanner."""

    def __init__(
        self,
        data_dir,
        ffmpeg_bin,
        load_tracked_fn,
        build_live_url_fn,
        on_recording_finished=None,
        on_recording_started=None,
        has_cloud_targets_fn=None,
        is_backed_up_fn=None,
        lookup_tiktok_uid_fn=None,
        user_agent=DEFAULT_UA,
    ):
        self.data_dir = os.path.abspath(data_dir)
        os.makedirs(self.data_dir, exist_ok=True)
        self.legacy_recordings_dir = os.path.join(self.data_dir, "recordings")
        self.thumbs_dir = os.path.join(self.data_dir, "thumbs")
        os.makedirs(self.thumbs_dir, exist_ok=True)

        env_live = (os.environ.get("SESTOMPE_LIVE_DIR") or "").strip()
        if env_live:
            self.recordings_dir = os.path.abspath(env_live)
        elif os.name != "nt":
            try:
                tmp_free = shutil.disk_usage("/tmp").free
                data_free = shutil.disk_usage(self.data_dir).free
                if tmp_free > 1500 * 1024 * 1024 and tmp_free > data_free * 2:
                    self.recordings_dir = "/tmp/sestompe_live"
                else:
                    self.recordings_dir = self.legacy_recordings_dir
            except Exception:
                self.recordings_dir = self.legacy_recordings_dir
        else:
            self.recordings_dir = self.legacy_recordings_dir
        os.makedirs(self.recordings_dir, exist_ok=True)

        self.config_file = os.path.join(self.data_dir, "direct_recorder_config.json")
        self.index_file = os.path.join(self.data_dir, "direct_recordings.json")
        self.uid_cache_file = os.path.join(self.data_dir, "tiktok_uid_cache.json")

        self.ffmpeg_bin = ffmpeg_bin or ""
        self.ffprobe_bin = self._locate_ffprobe(self.ffmpeg_bin)
        self.load_tracked_fn = load_tracked_fn
        self.build_live_url_fn = build_live_url_fn
        self.on_recording_finished = on_recording_finished
        self.on_recording_started = on_recording_started
        self.has_cloud_targets_fn = has_cloud_targets_fn
        self.is_backed_up_fn = is_backed_up_fn
        self.lookup_tiktok_uid_fn = lookup_tiktok_uid_fn
        self.user_agent = DEFAULT_UA if "Chrome/156" in str(user_agent or "") else (user_agent or DEFAULT_UA)

        self._cfg_lock = threading.Lock()
        self._active_lock = threading.Lock()
        self._index_lock = threading.Lock()
        self._live_map_lock = threading.Lock()
        self._resolve_lock = threading.Lock()
        self._uid_lock = threading.Lock()
        self._adopt_lock = threading.Lock()

        self.logs = collections.deque(maxlen=150)
        self.active = {}  # rec_id -> dict (with _proc, _stop_event, _dir, ...)
        self.tracked_live_map = {}  # (plat, user_lower) -> dict
        self._resolve_cache = {}  # (plat, user_lower) -> {"ts": float, "data": dict}
        self._uid_cache = self._load_uid_cache()

        self._started = False
        self._start_lock = threading.Lock()
        self._scan_event = threading.Event()
        self._last_scan_at = 0.0

        self.config = self._load_config()
        self.finished = self._load_index()
        self._adopt_or_recover_dirs()

    @staticmethod
    def _locate_ffprobe(ffmpeg_bin):
        if ffmpeg_bin:
            cand = os.path.join(os.path.dirname(ffmpeg_bin), "ffprobe.exe" if os.name == "nt" else "ffprobe")
            if os.path.exists(cand):
                return cand
        return shutil.which("ffprobe") or ""

    def log(self, level, msg):
        entry = {"ts": _now_iso(), "level": level, "msg": str(msg)}
        self.logs.appendleft(entry)
        print(f"[sestompe-rec:{level}] {msg}")

    # ------------------------------------------------------------------
    # Config, Index & TikTok UID Cache Persistence
    # ------------------------------------------------------------------
    def _load_uid_cache(self):
        if not os.path.exists(self.uid_cache_file):
            return {}
        try:
            with open(self.uid_cache_file, encoding="utf-8") as f:
                data = json.load(f)
            return {str(k).lower(): str(v) for k, v in data.items() if str(v).isdigit()} if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_uid_cache(self):
        try:
            with open(self.uid_cache_file, "w", encoding="utf-8") as f:
                json.dump(self._uid_cache, f, indent=2, ensure_ascii=False)
        except Exception:
            pass

    def _default_config(self):
        try:
            max_c = max(0, int(os.environ.get("DIRECT_MAX_CONCURRENT", "0") or 0))
        except Exception:
            max_c = 0
        try:
            roll_mb = max(0, int(os.environ.get("DIRECT_ROLL_MB", "1800") or 1800))
        except Exception:
            roll_mb = 1800
        try:
            roll_min = max(0, int(os.environ.get("DIRECT_ROLL_MINUTES", "0") or 0))
        except Exception:
            roll_min = 0
        try:
            max_disk = max(0, int(os.environ.get("DIRECT_MAX_DISK_MB", "4096") or 4096))
        except Exception:
            max_disk = 4096
        return {
            "auto_record_enabled": os.environ.get("DIRECT_AUTO_RECORD", "true").lower() in ("1", "true", "yes"),
            "scan_interval_sec": max(6, int(os.environ.get("DIRECT_SCAN_SECONDS", "8") or 8)),
            "delete_local_after_vault": os.environ.get("DIRECT_DELETE_AFTER_VAULT", "false").lower() in ("1", "true", "yes"),
            "max_concurrent": max_c,
            "roll_chunk_mb": roll_mb,
            "roll_chunk_minutes": roll_min,
            "max_disk_mb": max_disk,
        }

    def _load_config(self):
        cfg = self._default_config()
        if os.path.exists(self.config_file):
            try:
                with open(self.config_file, encoding="utf-8") as f:
                    saved = json.load(f)
                if isinstance(saved, dict):
                    for k in cfg:
                        if k not in saved:
                            continue
                        if k == "max_concurrent" and "DIRECT_MAX_CONCURRENT" in os.environ:
                            continue
                        if k == "delete_local_after_vault" and "DIRECT_DELETE_AFTER_VAULT" in os.environ:
                            continue
                        if k == "roll_chunk_mb" and "DIRECT_ROLL_MB" in os.environ:
                            continue
                        if k == "roll_chunk_minutes" and "DIRECT_ROLL_MINUTES" in os.environ:
                            continue
                        if k == "max_disk_mb" and "DIRECT_MAX_DISK_MB" in os.environ:
                            continue
                        if k == "scan_interval_sec" and "DIRECT_SCAN_SECONDS" in os.environ:
                            continue
                        cfg[k] = saved[k]
            except Exception:
                pass
        return cfg

    def _save_config(self):
        with open(self.config_file, "w", encoding="utf-8") as f:
            json.dump(self.config, f, indent=2, ensure_ascii=False)

    def update_config(self, partial):
        if not isinstance(partial, dict):
            return dict(self.config)
        with self._cfg_lock:
            if "auto_record_enabled" in partial:
                self.config["auto_record_enabled"] = bool(partial["auto_record_enabled"])
            if "scan_interval_sec" in partial:
                self.config["scan_interval_sec"] = max(6, min(600, int(partial["scan_interval_sec"] or 8)))
            if "delete_local_after_vault" in partial:
                self.config["delete_local_after_vault"] = bool(partial["delete_local_after_vault"])
            if "max_concurrent" in partial:
                try:
                    self.config["max_concurrent"] = max(0, min(50, int(partial["max_concurrent"])))
                except Exception:
                    self.config["max_concurrent"] = 0
            for num_k, hi in (("roll_chunk_mb", 4096), ("roll_chunk_minutes", 240), ("max_disk_mb", 100000)):
                if num_k in partial:
                    try:
                        self.config[num_k] = max(0, min(hi, int(partial[num_k])))
                    except Exception:
                        pass
            self._save_config()
        self._scan_event.set()
        return dict(self.config)

    def _load_index(self):
        if not os.path.exists(self.index_file):
            return []
        try:
            with open(self.index_file, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _save_index(self):
        with open(self.index_file, "w", encoding="utf-8") as f:
            json.dump(self.finished, f, indent=2, ensure_ascii=False)

    # ------------------------------------------------------------------
    # Crash Recovery & MP4 Finalization Helpers
    # ------------------------------------------------------------------
    def _probe_media(self, path, fallback_dur=0.0):
        dur = float(fallback_dur or 0.0)
        w = 0
        h = 0
        if self.ffprobe_bin and os.path.exists(self.ffprobe_bin) and os.path.exists(path):
            try:
                raw = subprocess.check_output(
                    [
                        self.ffprobe_bin,
                        "-v",
                        "error",
                        "-show_entries",
                        "format=duration:stream=width,height",
                        "-of",
                        "json",
                        path,
                    ],
                    stderr=subprocess.DEVNULL,
                    timeout=20,
                    creationflags=_win_no_window_flags(),
                ).decode("utf-8", errors="ignore")
                info = json.loads(raw or "{}")
                fmt_dur = float((info.get("format") or {}).get("duration") or 0)
                if fmt_dur > 0:
                    dur = fmt_dur
                for st in info.get("streams") or []:
                    if int(st.get("width") or 0) > 0 and int(st.get("height") or 0) > 0:
                        w = int(st["width"])
                        h = int(st["height"])
                        break
            except Exception:
                pass
        return round(dur, 1), w, h

    def _finalize_hls_to_mp4(self, rec_dir, mp4_path):
        m3u8_path = os.path.join(rec_dir, "live.m3u8")
        ts_files = sorted(
            os.path.join(rec_dir, fn)
            for fn in os.listdir(rec_dir)
            if fn.endswith(".ts") and os.path.getsize(os.path.join(rec_dir, fn)) > 0
        )
        if not ts_files:
            return False
        if not self.ffmpeg_bin or not os.path.exists(self.ffmpeg_bin):
            return False

        if os.path.exists(m3u8_path):
            try:
                with open(m3u8_path, encoding="utf-8", errors="ignore") as f:
                    txt = f.read()
                if "#EXT-X-ENDLIST" not in txt:
                    with open(m3u8_path, "a", encoding="utf-8") as f:
                        f.write("\n#EXT-X-ENDLIST\n")
            except Exception:
                pass

            cmd = [
                self.ffmpeg_bin,
                "-hide_banner",
                "-loglevel",
                "error",
                "-threads",
                "1",
                "-y",
                "-allowed_extensions",
                "ALL",
                "-i",
                m3u8_path,
                "-c",
                "copy",
                "-bsf:a",
                "aac_adtstoasc",
                "-movflags",
                "+faststart",
                mp4_path,
            ]
            p = subprocess.run(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=600,
                creationflags=_win_no_window_flags(),
            )
            if p.returncode == 0 and os.path.exists(mp4_path) and os.path.getsize(mp4_path) > 1024:
                return True

        # Fallback: direct concat of .ts files (manifest in OS /tmp so zero /data write overhead)
        concat_txt = os.path.join(tempfile.gettempdir(), f"sestompe_concat_{uuid.uuid4().hex[:8]}.txt")
        try:
            with open(concat_txt, "w", encoding="utf-8") as f:
                f.write("ffconcat version 1.0\n")
                for tf in ts_files:
                    safe_p = tf.replace("\\", "/").replace("'", "'\\''")
                    f.write(f"file '{safe_p}'\n")
            cmd2 = [
                self.ffmpeg_bin,
                "-hide_banner",
                "-loglevel",
                "error",
                "-threads",
                "1",
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                concat_txt,
                "-c",
                "copy",
                "-bsf:a",
                "aac_adtstoasc",
                "-movflags",
                "+faststart",
                mp4_path,
            ]
            p2 = subprocess.run(
                cmd2,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=600,
                creationflags=_win_no_window_flags(),
            )
            return p2.returncode == 0 and os.path.exists(mp4_path) and os.path.getsize(mp4_path) > 1024
        finally:
            try:
                if os.path.exists(concat_txt):
                    os.remove(concat_txt)
            except Exception:
                pass

    def _extract_thumb_from_media(self, src_path, dst_jpg):
        if not self.ffmpeg_bin or not os.path.exists(self.ffmpeg_bin) or not os.path.exists(src_path):
            return False
        try:
            p = subprocess.run(
                [
                    self.ffmpeg_bin,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-threads",
                    "1",
                    "-y",
                    "-i",
                    src_path,
                    "-frames:v",
                    "1",
                    "-q:v",
                    "5",
                    dst_jpg,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
                creationflags=_win_no_window_flags(),
            )
            return p.returncode == 0 and os.path.exists(dst_jpg) and os.path.getsize(dst_jpg) > 512
        except Exception:
            return False

    def _concat_ts_to_mp4(self, ts_paths, mp4_path):
        ts_valid = [p for p in ts_paths if os.path.exists(p) and os.path.getsize(p) > 0]
        if not ts_valid or not self.ffmpeg_bin or not os.path.exists(self.ffmpeg_bin):
            return False
        concat_txt = os.path.join(tempfile.gettempdir(), f"sestompe_concat_{uuid.uuid4().hex[:8]}.txt")
        try:
            with open(concat_txt, "w", encoding="utf-8") as f:
                f.write("ffconcat version 1.0\n")
                for tf in ts_valid:
                    safe_p = tf.replace("\\", "/").replace("'", "'\\''")
                    f.write(f"file '{safe_p}'\n")
            cmd = [
                self.ffmpeg_bin,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                concat_txt,
                "-c",
                "copy",
                "-bsf:a",
                "aac_adtstoasc",
                "-movflags",
                "+faststart",
                mp4_path,
            ]
            p = subprocess.run(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=600,
                creationflags=_win_no_window_flags(),
            )
            return p.returncode == 0 and os.path.exists(mp4_path) and os.path.getsize(mp4_path) > 1024
        finally:
            try:
                if os.path.exists(concat_txt):
                    os.remove(concat_txt)
            except Exception:
                pass

    def _write_lock_file(self, rec):
        lock_path = rec.get("_lock_path") or os.path.join(rec["dir"], ".recording.lock")
        payload = {
            "recordingId": rec.get("recordingId") or "",
            "ffmpeg_pid": int(rec.get("pid") or 0),
            "app_pid": os.getpid(),
            "platform": rec.get("platform") or "tiktok",
            "username": rec.get("username") or "",
            "nickname": rec.get("nickname") or "",
            "title": rec.get("title") or "",
            "avatarUrl": rec.get("avatarUrl") or "",
            "viewerCount": int(rec.get("viewerCount") or 0),
            "quality": rec.get("quality") or "live",
            "startedAt": rec.get("startedAt") or _now_iso(),
            "startTs": float(rec.get("startTs") or time.time()),
            "partIdx": int(rec.get("_part_idx") or 0),
            "totalFlushedBytes": int(rec.get("_total_flushed_bytes") or 0),
            "lastRollTs": float(rec.get("_last_roll_ts") or time.time()),
            "ts": time.time(),
        }
        tmp_path = lock_path + ".tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as lf:
                json.dump(payload, lf, ensure_ascii=False)
            os.replace(tmp_path, lock_path)
        except Exception:
            try:
                with open(lock_path, "w", encoding="utf-8") as lf:
                    json.dump(payload, lf, ensure_ascii=False)
            except Exception:
                pass

    def _adopt_or_recover_dirs(self):
        """Adopt still-running detached FFmpeg recordings or finalize finished/orphaned dirs into MP4."""
        if not os.path.exists(self.recordings_dir):
            return
        if not self._adopt_lock.acquire(blocking=False):
            return
        try:
            self.prune_disk_if_needed()
            with self._index_lock:
                known_ids = {x.get("recordingId") for x in self.finished}
                max_part_map = {}
                for x in self.finished:
                    prid = x.get("parentRecordingId")
                    if prid:
                        max_part_map[prid] = max(max_part_map.get(prid, 0), int(x.get("partIndex") or 0))
            with self._active_lock:
                active_ids = set(self.active.keys())

            cand_dirs = [
                (name, os.path.join(self.recordings_dir, name))
                for name in os.listdir(self.recordings_dir)
                if not name.startswith((".", "_"))
                and name not in active_ids
                and os.path.isdir(os.path.join(self.recordings_dir, name))
            ]
            if not cand_dirs:
                return

            now = time.time()
            ffmpeg_procs = None
            tracked_meta = {}
            try:
                for it in (self.load_tracked_fn() or []):
                    kp = (it.get("platform") or "tiktok").strip().lower()
                    ku = (it.get("username") or "").strip().lstrip("@").lower()
                    if ku:
                        tracked_meta[(kp, ku)] = it
            except Exception:
                pass

            for rec_id, full_p in cand_dirs:
                lock_path = os.path.join(full_p, ".recording.lock")
                lock_data = {}
                if os.path.exists(lock_path):
                    try:
                        with open(lock_path, encoding="utf-8", errors="ignore") as lf:
                            parsed = json.load(lf)
                        if isinstance(parsed, dict):
                            lock_data = parsed
                    except Exception:
                        pass

                ts_files = []
                total_bytes = 0
                oldest_ts_mtime = 0.0
                newest_media_mtime = 0.0
                try:
                    for fn in os.listdir(full_p):
                        if not fn.endswith((".ts", ".m3u8")):
                            continue
                        fp = os.path.join(full_p, fn)
                        try:
                            st = os.stat(fp)
                        except Exception:
                            continue
                        if st.st_mtime > newest_media_mtime:
                            newest_media_mtime = st.st_mtime
                        if fn.endswith(".ts"):
                            ts_files.append(fn)
                            total_bytes += st.st_size
                            if oldest_ts_mtime == 0.0 or st.st_mtime < oldest_ts_mtime:
                                oldest_ts_mtime = st.st_mtime
                except Exception:
                    pass
                ts_files.sort()

                p_plat, p_user, p_started_iso, p_start_ts = _parse_rec_id(rec_id)
                plat = (lock_data.get("platform") or p_plat or "tiktok").strip().lower()
                user = (lock_data.get("username") or p_user or "stream").strip().lstrip("@")

                ffmpeg_pid = 0
                cand_pid = 0
                try:
                    cand_pid = int(lock_data.get("ffmpeg_pid") or 0)
                except Exception:
                    cand_pid = 0
                if cand_pid > 0 and _is_pid_alive(cand_pid):
                    ffmpeg_pid = cand_pid
                else:
                    if ffmpeg_procs is None:
                        ffmpeg_procs = _list_running_ffmpeg_processes()
                    for fp_pid, fp_cmd in ffmpeg_procs:
                        if rec_id in fp_cmd and _is_pid_alive(fp_pid):
                            ffmpeg_pid = fp_pid
                            break

                # IMPORTANT: use ONLY media mtimes (.ts/.m3u8) so writing .recording.lock never spoofs activity!
                is_still_active = bool(ffmpeg_pid) or (newest_media_mtime > 0 and (now - newest_media_mtime) < 35)

                if rec_id in known_ids:
                    if not is_still_active:
                        shutil.rmtree(full_p, ignore_errors=True)
                    continue

                if is_still_active:
                    if int(lock_data.get("app_pid") or 0) == os.getpid() and (now - float(lock_data.get("ts") or 0)) < 10:
                        continue
                    with self._active_lock:
                        dup = self._is_creator_recording_unlocked(plat, user.lower())
                        if dup or rec_id in self.active:
                            continue

                    start_ts = float(lock_data.get("startTs") or 0) or p_start_ts or oldest_ts_mtime or now
                    started_at = (
                        lock_data.get("startedAt")
                        or p_started_iso
                        or datetime.fromtimestamp(start_ts, timezone.utc).isoformat().replace("+00:00", "Z")
                    )
                    tmeta = tracked_meta.get((plat, user.lower())) or {}
                    elapsed = max(0, int(now - start_ts))
                    flushed_b = int(lock_data.get("totalFlushedBytes") or 0)
                    init_part = max(int(lock_data.get("partIdx") or 0), max_part_map.get(rec_id, 0))
                    rec = {
                        "recordingId": rec_id,
                        "platform": plat,
                        "username": user,
                        "nickname": lock_data.get("nickname") or tmeta.get("nickname") or user,
                        "title": lock_data.get("title") or "",
                        "avatarUrl": lock_data.get("avatarUrl") or tmeta.get("avatarUrl") or "",
                        "viewerCount": int(lock_data.get("viewerCount") or 0),
                        "quality": lock_data.get("quality") or "live",
                        "startedAt": started_at,
                        "startTs": start_ts,
                        "elapsedSec": elapsed,
                        "bytesWritten": flushed_b + total_bytes,
                        "segmentsCount": len(ts_files),
                        "bitrateKbps": int(((flushed_b + total_bytes) * 8 / 1000) / max(1, elapsed)) if elapsed > 0 else 0,
                        "dir": full_p,
                        "pid": ffmpeg_pid,
                        "adopted": True,
                        "_lock_path": lock_path,
                        "_log_path": os.path.join(full_p, "ffmpeg.log"),
                        "_proc": None,
                        "_stop_event": threading.Event(),
                        "_last_thumb_ts": 0.0,
                        "_flushed_segs": set(),
                        "_part_idx": init_part,
                        "_last_roll_ts": float(lock_data.get("lastRollTs") or start_ts),
                        "_total_flushed_bytes": flushed_b,
                    }
                    self._write_lock_file(rec)
                    with self._active_lock:
                        if rec_id in self.active or self._is_creator_recording_unlocked(plat, user.lower()):
                            continue
                        self.active[rec_id] = rec
                    self.log(
                        "info",
                        f"Devam eden canlı kayıt devralındı (kesintisiz sürüyor): @{user} ({plat.upper()}) · {elapsed}s · {_fmt_bytes(total_bytes)} · PID={ffmpeg_pid or 'dosya'}",
                    )
                    threading.Thread(target=self._monitor_recording, args=(rec_id,), daemon=True).start()
                    continue

                # Inactive/finished orphaned dir -> finalize into MP4 safely (chunked in-place if big/low-disk)
                if not ts_files:
                    shutil.rmtree(full_p, ignore_errors=True)
                    continue

                start_ts = float(lock_data.get("startTs") or 0) or p_start_ts or oldest_ts_mtime or now
                started_at = lock_data.get("startedAt") or p_started_iso or _now_iso()
                tmeta = tracked_meta.get((plat, user.lower())) or {}
                free_b = self.get_free_disk_bytes()
                use_chunked = (total_bytes > 35 * 1024 * 1024) or (free_b < total_bytes + 60 * 1024 * 1024)

                if use_chunked:
                    pseudo_rec = {
                        "recordingId": rec_id,
                        "platform": plat,
                        "username": user,
                        "nickname": lock_data.get("nickname") or tmeta.get("nickname") or user,
                        "title": lock_data.get("title") or "Kurtarılan Canlı Kayıt",
                        "avatarUrl": lock_data.get("avatarUrl") or tmeta.get("avatarUrl") or "",
                        "viewerCount": int(lock_data.get("viewerCount") or 0),
                        "quality": lock_data.get("quality") or "live",
                        "startedAt": started_at,
                        "startTs": start_ts,
                        "dir": full_p,
                        "pid": 0,
                        "_lock_path": lock_path,
                        "_flushed_segs": set(),
                        "_part_idx": max(int(lock_data.get("partIdx") or 0), max_part_map.get(rec_id, 0)),
                        "_last_roll_ts": now,
                        "_total_flushed_bytes": int(lock_data.get("totalFlushedBytes") or 0),
                    }
                    batch_limit = 35 * 1024 * 1024
                    cur_batch = []
                    cur_batch_b = 0
                    batches = []
                    for fn in ts_files:
                        fp = os.path.join(full_p, fn)
                        try:
                            fsz = os.path.getsize(fp)
                        except Exception:
                            fsz = 0
                        if fsz <= 0:
                            continue
                        cur_batch.append(fn)
                        cur_batch_b += fsz
                        if cur_batch_b >= batch_limit:
                            batches.append(cur_batch)
                            cur_batch = []
                            cur_batch_b = 0
                    if cur_batch:
                        batches.append(cur_batch)

                    for b_names in batches:
                        self.prune_disk_if_needed()
                        if self.get_free_disk_bytes() < 45 * 1024 * 1024:
                            for _ in range(4):
                                time.sleep(5)
                                self.prune_disk_if_needed()
                                if self.get_free_disk_bytes() >= 45 * 1024 * 1024:
                                    break
                        try:
                            ok_chunk = self._flush_rolling_chunk(pseudo_rec, b_names, full_p)
                            if not ok_chunk:
                                break
                        except Exception as ce:
                            self.log("warn", f"Bölüm kurtarma uyarısı ({rec_id}): {ce}")
                            break

                    leftover_ts = [fn for fn in os.listdir(full_p) if fn.endswith(".ts") and os.path.getsize(os.path.join(full_p, fn)) > 0] if os.path.exists(full_p) else []
                    if not leftover_ts:
                        shutil.rmtree(full_p, ignore_errors=True)
                    continue

                mp4_path = os.path.join(self.recordings_dir, f"{rec_id}.mp4")
                ok_cleanup = False
                try:
                    if self._finalize_hls_to_mp4(full_p, mp4_path):
                        fallback_dur = max(1.0, newest_media_mtime - start_ts) if newest_media_mtime > start_ts else 0.0

                        thumb_src = os.path.join(full_p, "thumb.jpg")
                        thumb_dst = os.path.join(self.recordings_dir, f"{rec_id}.jpg")
                        if os.path.exists(thumb_src) and os.path.getsize(thumb_src) > 512:
                            shutil.copy2(thumb_src, thumb_dst)
                        else:
                            self._extract_thumb_from_media(mp4_path, thumb_dst)

                        dur, w, h = self._probe_media(mp4_path, fallback_dur=fallback_dur)
                        sz = os.path.getsize(mp4_path)
                        entry = {
                            "recordingId": rec_id,
                            "documentId": f"direct_{rec_id}",
                            "platform": plat,
                            "username": user,
                            "nickname": lock_data.get("nickname") or tmeta.get("nickname") or user,
                            "avatarUrl": lock_data.get("avatarUrl") or tmeta.get("avatarUrl") or "",
                            "title": lock_data.get("title") or "Kurtarılan Canlı Kayıt",
                            "createdAt": started_at,
                            "finishedAt": _now_iso(),
                            "duration": int(round(dur)),
                            "sizeBytes": sz,
                            "width": w,
                            "height": h,
                            "fileName": os.path.basename(mp4_path),
                            "hasThumb": os.path.exists(thumb_dst),
                        }
                        with self._index_lock:
                            if not any(x.get("recordingId") == rec_id for x in self.finished):
                                self.finished.insert(0, entry)
                                self._save_index()
                        self.log(
                            "info",
                            f"Tamamlanan canlı kayıt kurtarıldı: @{user} ({plat.upper()}) · {int(round(dur))}s · {_fmt_bytes(sz)}",
                        )
                        if self.on_recording_finished:
                            try:
                                self.on_recording_finished(entry, mp4_path, thumb_dst if os.path.exists(thumb_dst) else None)
                            except Exception as cb_err:
                                self.log("warn", f"Oto-yedekleme devri uyarısı: {cb_err}")
                        self.prune_disk_if_needed()
                        ok_cleanup = True
                    else:
                        self.log("warn", f"Klasör MP4'e dönüştürülemedi (ham parçalar korundu): {rec_id}")
                except Exception as e:
                    self.log("warn", f"Kayıt kurtarma hatası ({rec_id}): {e}")
                finally:
                    if ok_cleanup:
                        shutil.rmtree(full_p, ignore_errors=True)
        finally:
            self._adopt_lock.release()

    # ------------------------------------------------------------------
    # Multi-Platform Direct Live Resolver
    # ------------------------------------------------------------------
    def _probe_stream_url(self, url, expected_kind="hls"):
        try:
            with requests.get(
                url,
                headers={"User-Agent": DEFAULT_UA, "Referer": TIKTOK_REFERER},
                stream=True,
                timeout=(4, 5),
            ) as r:
                if r.status_code != 200:
                    return False
                ct = (r.headers.get("Content-Type") or "").lower()
                if "text/html" in ct:
                    return False
                first_chunk = next(r.iter_content(4096), b"")
                if not first_chunk:
                    return False
                if expected_kind == "hls":
                    return b"#EXTM3U" in first_chunk
                if expected_kind == "flv":
                    return first_chunk.startswith(b"FLV") or (
                        len(first_chunk) > 64 and b"<html" not in first_chunk.lower()
                    )
                return len(first_chunk) > 20
        except Exception:
            return False

    def _resolve_tiktok_uid(self, clean_user):
        ul = clean_user.lower()
        with self._uid_lock:
            cached = self._uid_cache.get(ul)
            if cached and str(cached).isdigit():
                return str(cached)

        try:
            for item in (self.load_tracked_fn() or []):
                if (item.get("platform") or "").lower() == "tiktok" and (item.get("username") or "").lower() == ul:
                    uid = str(item.get("uniqueId") or "").strip()
                    if uid.isdigit():
                        with self._uid_lock:
                            self._uid_cache[ul] = uid
                            self._save_uid_cache()
                        return uid
        except Exception:
            pass

        if self.lookup_tiktok_uid_fn:
            try:
                uid = str(self.lookup_tiktok_uid_fn(clean_user) or "").strip()
                if uid.isdigit():
                    with self._uid_lock:
                        self._uid_cache[ul] = uid
                        self._save_uid_cache()
                    return uid
            except Exception:
                pass
        return ""

    @staticmethod
    def _extract_tiktok_stream_candidates(su):
        hls_cands = []
        flv_cands = []
        if not isinstance(su, dict):
            return hls_cands, flv_cands

        sdk_raw = ((su.get("live_core_sdk_data") or {}).get("pull_data") or {}).get("stream_data") or ""
        if sdk_raw:
            try:
                sd = json.loads(sdk_raw).get("data") or {}
                for q in ("origin", "uhd", "hd", "sd", "ld"):
                    main = (sd.get(q) or {}).get("main") or {}
                    if main.get("hls"):
                        hls_cands.append((q.upper(), main["hls"]))
                    if main.get("flv"):
                        flv_cands.append((q.upper(), main["flv"]))
            except Exception:
                pass

        for qk, qu in (su.get("hls_pull_url_map") or {}).items():
            if qu:
                hls_cands.append((str(qk).upper(), qu))
        if su.get("hls_pull_url"):
            hls_cands.append(("DEFAULT", su["hls_pull_url"]))

        for qk, qu in (su.get("flv_pull_url") or {}).items():
            if qu:
                flv_cands.append((str(qk).upper(), qu))
        return hls_cands, flv_cands

    def _resolve_tiktok_live(self, clean_user):
        out = {
            "isLive": False,
            "platform": "tiktok",
            "username": clean_user,
            "roomId": "",
            "title": "",
            "nickname": clean_user,
            "avatarUrl": "",
            "coverUrl": "",
            "viewerCount": 0,
            "hlsUrl": "",
            "streamUrl": "",
            "streamKind": "",
            "quality": "",
            "error": None,
        }
        hls_cands = []
        flv_cands = []
        resolved_status_known = False

        # Primary Path (Zero www.tiktok.com WAF): webcast info_by_user via numeric UID
        uid = self._resolve_tiktok_uid(clean_user)
        if uid:
            for host in ("https://webcast.tiktok.com", "https://webcast16-normal-c-useast1a.tiktokv.com"):
                try:
                    rw = requests.get(
                        f"{host}/webcast/room/info_by_user/",
                        params={"aid": "1988", "user_id": uid},
                        headers={"User-Agent": DEFAULT_UA},
                        timeout=10,
                    )
                    if rw.status_code != 200:
                        continue
                    jw = rw.json()
                    sc = jw.get("status_code")
                    if sc == 30003:
                        # Authoritative: user room finished / offline
                        return out
                    if sc == 0:
                        d = jw.get("data") or {}
                        resolved_status_known = True
                        if d.get("status") != 2:
                            return out
                        out["isLive"] = True
                        out["roomId"] = str(d.get("id_str") or d.get("id") or "").strip()
                        out["title"] = d.get("title") or ""
                        out["viewerCount"] = int(d.get("user_count") or 0)
                        owner = d.get("owner") or {}
                        out["nickname"] = owner.get("nickname") or out["nickname"]
                        av_list = (
                            (owner.get("avatar_large") or {}).get("url_list")
                            or (owner.get("avatar_medium") or {}).get("url_list")
                            or []
                        )
                        if av_list:
                            out["avatarUrl"] = av_list[0]
                        cov_list = ((d.get("cover") or d.get("room_cover") or {}).get("url_list") or [])
                        if cov_list:
                            out["coverUrl"] = cov_list[0]
                        hls_cands, flv_cands = self._extract_tiktok_stream_candidates(d.get("stream_url") or {})
                        break
                except Exception:
                    continue

        # Secondary Fallback: only if primary webcast endpoint did not resolve status
        if not resolved_status_known and not out["isLive"]:
            try:
                r = requests.get(
                    "https://www.tiktok.com/api-live/user/room/",
                    params={"aid": "1988", "sourceType": "54", "uniqueId": clean_user},
                    headers={
                        "User-Agent": DEFAULT_UA,
                        "Referer": f"https://www.tiktok.com/@{clean_user}/live",
                    },
                    timeout=10,
                )
                if r.status_code == 403:
                    out["error"] = "TikTok API erişimi geçici kısıtlı (HTTP 403)"
                elif r.status_code == 200:
                    j = r.json()
                    data = j.get("data") or {}
                    user_obj = data.get("user") or {}
                    lr = data.get("liveRoom") or {}

                    out["nickname"] = user_obj.get("nickname") or out["nickname"]
                    out["avatarUrl"] = user_obj.get("avatarLarger") or user_obj.get("avatarMedium") or out["avatarUrl"]
                    room_id = str(lr.get("roomId") or user_obj.get("roomId") or "").strip()
                    status = lr.get("status")
                    out["roomId"] = room_id
                    out["title"] = lr.get("title") or out["title"]
                    out["coverUrl"] = lr.get("coverUrl") or lr.get("squareCoverImg") or out["coverUrl"]
                    out["viewerCount"] = int((lr.get("liveRoomStats") or {}).get("userCount") or 0)

                    if status == 2 and room_id:
                        out["isLive"] = True
                        r2 = requests.get(
                            "https://webcast.tiktok.com/webcast/room/info/",
                            params={"aid": "1988", "room_id": room_id},
                            headers={"User-Agent": DEFAULT_UA},
                            timeout=10,
                        )
                        j2 = r2.json() if r2.status_code == 200 else {}
                        d2 = j2.get("data") or {}
                        if d2.get("title") and not out["title"]:
                            out["title"] = d2["title"]
                        hls_cands, flv_cands = self._extract_tiktok_stream_candidates(d2.get("stream_url") or {})
            except Exception as e:
                if not out["error"]:
                    out["error"] = str(e)

        if not out["isLive"]:
            return out

        # Pick first healthy HLS URL (works both in browser player AND FFmpeg)
        seen_u = set()
        for qlabel, u in hls_cands:
            if not u or u in seen_u:
                continue
            seen_u.add(u)
            if self._probe_stream_url(u, expected_kind="hls"):
                out["hlsUrl"] = u
                out["streamUrl"] = u
                out["streamKind"] = "hls"
                out["quality"] = qlabel
                return out

        # Critical fallback (e.g. tt03 CDNs where HLS returns 403 but FLV returns 200 OK):
        # Leave hlsUrl empty so callers never try to proxy a dead 403 HLS manifest!
        for qlabel, u in flv_cands:
            if not u or u in seen_u:
                continue
            seen_u.add(u)
            if self._probe_stream_url(u, expected_kind="flv"):
                out["hlsUrl"] = ""
                out["streamUrl"] = u
                out["streamKind"] = "flv"
                out["quality"] = qlabel
                return out

        # Last resort if all probes timed out
        if flv_cands:
            out["hlsUrl"] = ""
            out["streamUrl"] = flv_cands[0][1]
            out["streamKind"] = "flv"
            out["quality"] = flv_cands[0][0]
        elif hls_cands:
            out["hlsUrl"] = hls_cands[0][1]
            out["streamUrl"] = hls_cands[0][1]
            out["streamKind"] = "hls"
            out["quality"] = hls_cands[0][0]
        return out

    def _resolve_generic_live(self, plat, clean_user):
        live_url = self.build_live_url_fn(plat, clean_user)
        out = {
            "isLive": False,
            "platform": plat,
            "username": clean_user,
            "roomId": "",
            "title": "",
            "nickname": clean_user,
            "avatarUrl": "",
            "coverUrl": "",
            "viewerCount": 0,
            "hlsUrl": "",
            "streamUrl": "",
            "streamKind": "",
            "quality": "",
            "error": None,
        }

        if HAS_STREAMLINK and plat != "youtube":
            try:
                sl = streamlink.Streamlink()
                sl.set_option("http-headers", f"User-Agent={self.user_agent}")
                streams = sl.streams(live_url)
                if streams:
                    pref = None
                    for k in ("best", "1080p60", "1080p", "720p60", "720p", "480p", "worst"):
                        if k in streams:
                            pref = (k, streams[k])
                            break
                    if not pref:
                        first_k = next(iter(streams))
                        pref = (first_k, streams[first_k])
                    s_url = getattr(pref[1], "url", "") or ""
                    if s_url:
                        out["isLive"] = True
                        out["streamUrl"] = s_url
                        out["hlsUrl"] = s_url if ".m3u8" in s_url else ""
                        out["streamKind"] = "hls" if ".m3u8" in s_url else "stream"
                        out["quality"] = pref[0]
            except Exception as e:
                out["error"] = str(e)

        if HAS_YTDLP and (not out["isLive"] or not out["title"]):
            try:
                opts = {"quiet": True, "no_warnings": True, "skip_download": True, "socket_timeout": 12}
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(live_url, download=False)
                if isinstance(info, dict) and (info.get("is_live") or info.get("url")):
                    is_live_flag = info.get("is_live")
                    if is_live_flag is False and plat == "youtube":
                        pass
                    else:
                        out["isLive"] = True
                        out["title"] = out["title"] or info.get("title") or ""
                        out["nickname"] = info.get("uploader") or out["nickname"]
                        out["coverUrl"] = info.get("thumbnail") or out["coverUrl"]
                        out["viewerCount"] = int(info.get("concurrent_view_count") or out["viewerCount"] or 0)
                        if not out["streamUrl"]:
                            best_u = info.get("manifest_url") or info.get("url") or ""
                            if not best_u and isinstance(info.get("formats"), list):
                                fmts = [f for f in info["formats"] if f.get("url")]
                                if fmts:
                                    best_u = fmts[-1]["url"]
                            if best_u:
                                out["streamUrl"] = best_u
                                out["hlsUrl"] = best_u if ".m3u8" in best_u else ""
                                out["streamKind"] = "hls" if ".m3u8" in best_u else "stream"
            except Exception as e:
                if not out["error"]:
                    out["error"] = str(e)

        return out

    def resolve_live_channel(self, platform, username, use_cache=True):
        plat = (platform or "tiktok").strip().lower()
        clean_user = (username or "").strip().lstrip("@")
        if not clean_user:
            return {"isLive": False, "platform": plat, "username": "", "error": "Kullanıcı adı gerekli"}

        key = (plat, clean_user.lower())
        if use_cache:
            with self._resolve_lock:
                c = self._resolve_cache.get(key)
                if c and (time.time() - c["ts"] < 15):
                    return dict(c["data"])

        if plat == "tiktok":
            res = self._resolve_tiktok_live(clean_user)
        else:
            res = self._resolve_generic_live(plat, clean_user)

        with self._resolve_lock:
            self._resolve_cache[key] = {"ts": time.time(), "data": dict(res)}
        return res

    # ------------------------------------------------------------------
    # FFmpeg Live Capture Start / Monitor / Stop
    # ------------------------------------------------------------------
    def _is_creator_recording_unlocked(self, plat, user_lower):
        for r in self.active.values():
            if r["platform"] == plat and r["username"].lower() == user_lower:
                return r
        return None

    def _drain_stderr(self, rec):
        proc = rec.get("_proc")
        tail = rec.get("_stderr_tail")
        if not proc or not proc.stderr or tail is None:
            return
        try:
            for raw_line in iter(proc.stderr.readline, b""):
                if not raw_line:
                    break
                txt = raw_line.decode("utf-8", errors="ignore").strip()
                if txt:
                    tail.append(txt)
        except Exception:
            pass
        finally:
            try:
                proc.stderr.close()
            except Exception:
                pass

    def _spawn_ffmpeg(self, plat, stream_url, rec_dir, log_path, start_number=0):
        m3u8_out = os.path.join(rec_dir, "live.m3u8")
        cmd = [
            self.ffmpeg_bin,
            "-hide_banner",
            "-loglevel",
            "warning",
            "-threads",
            "1",
            "-y",
            "-user_agent",
            DEFAULT_UA,
            "-rw_timeout",
            "15000000",
            "-reconnect",
            "1",
            "-reconnect_streamed",
            "1",
            "-reconnect_delay_max",
            "5",
        ]
        if plat == "tiktok":
            cmd += ["-headers", f"Referer: {TIKTOK_REFERER}\r\n"]
        cmd += [
            "-i",
            stream_url,
            "-c",
            "copy",
            "-f",
            "hls",
            "-hls_time",
            "4",
            "-hls_list_size",
            "0",
            "-start_number",
            str(max(0, int(start_number))),
            "-hls_flags",
            "append_list+independent_segments+omit_endlist",
            "-hls_segment_filename",
            os.path.join(rec_dir, "seg_%05d.ts"),
            m3u8_out,
        ]
        popen_kwargs = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = _win_detached_flags()
        else:
            popen_kwargs["start_new_session"] = True
        log_fh = open(log_path, "ab")
        try:
            return subprocess.Popen(cmd, stderr=log_fh, **popen_kwargs)
        finally:
            try:
                log_fh.close()
            except Exception:
                pass

    def start_recording(self, platform, username, live_info=None):
        if not self.ffmpeg_bin or not os.path.exists(self.ffmpeg_bin):
            return {"ok": False, "error": "Canlı kayıt için FFmpeg kurulu değil."}

        plat = (platform or "tiktok").strip().lower()
        clean_user = (username or "").strip().lstrip("@")
        if not clean_user:
            return {"ok": False, "error": "Kullanıcı adı boş olamaz."}

        with self._active_lock:
            existing = self._is_creator_recording_unlocked(plat, clean_user.lower())
            if existing:
                return {"ok": True, "alreadyRecording": True, "recording": self._serialize_active(existing)}

        info = live_info or self.resolve_live_channel(plat, clean_user, use_cache=False)
        if not info.get("isLive"):
            if info.get("error"):
                return {
                    "ok": False,
                    "isLive": False,
                    "error": f"@{clean_user} ({plat.upper()}) canlı durumu kontrol edilemedi: {info['error']}",
                }
            return {
                "ok": False,
                "isLive": False,
                "error": f"@{clean_user} ({plat.upper()}) şu an canlı yayında değil.",
            }
        if not info.get("streamUrl"):
            return {
                "ok": False,
                "isLive": True,
                "error": f"@{clean_user} ({plat.upper()}) canlı yayında ancak akış URL'si alınamadı.",
            }

        ts_tag = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        rec_id = f"{plat}_{clean_user}_{ts_tag}_{uuid.uuid4().hex[:6]}"
        rec_dir = os.path.join(self.recordings_dir, rec_id)
        os.makedirs(rec_dir, exist_ok=True)
        lock_path = os.path.join(rec_dir, ".recording.lock")
        log_path = os.path.join(rec_dir, "ffmpeg.log")
        started_at = _now_iso()
        start_ts = time.time()

        # Save initial cover/avatar as thumb.jpg so thumbnail is never empty on second 0
        init_thumb = info.get("coverUrl") or info.get("avatarUrl") or ""
        if init_thumb.startswith("http"):
            try:
                rt = requests.get(init_thumb, headers={"User-Agent": DEFAULT_UA}, timeout=8)
                if rt.status_code == 200 and len(rt.content) > 512:
                    with open(os.path.join(rec_dir, "thumb.jpg"), "wb") as tf:
                        tf.write(rt.content)
            except Exception:
                pass

        proc = self._spawn_ffmpeg(plat, info["streamUrl"], rec_dir, log_path, start_number=0)

        rec = {
            "recordingId": rec_id,
            "platform": plat,
            "username": clean_user,
            "nickname": info.get("nickname") or clean_user,
            "title": info.get("title") or "",
            "avatarUrl": info.get("avatarUrl") or "",
            "viewerCount": int(info.get("viewerCount") or 0),
            "quality": info.get("quality") or info.get("streamKind") or "live",
            "streamUrl": info.get("streamUrl") or "",
            "startedAt": started_at,
            "startTs": start_ts,
            "elapsedSec": 0,
            "bytesWritten": 0,
            "segmentsCount": 0,
            "bitrateKbps": 0,
            "dir": rec_dir,
            "pid": proc.pid,
            "adopted": False,
            "_lock_path": lock_path,
            "_log_path": log_path,
            "_proc": proc,
            "_stop_event": threading.Event(),
            "_last_thumb_ts": 0.0,
            "_flushed_segs": set(),
            "_part_idx": 0,
            "_last_roll_ts": start_ts,
            "_total_flushed_bytes": 0,
        }

        self._write_lock_file(rec)
        with self._active_lock:
            existing = self._is_creator_recording_unlocked(plat, clean_user.lower())
            if existing:
                _terminate_pid(proc.pid, proc)
                shutil.rmtree(rec_dir, ignore_errors=True)
                return {"ok": True, "alreadyRecording": True, "recording": self._serialize_active(existing)}
            self.active[rec_id] = rec

        self.log("info", f"Canlı kayıt BAŞLADI (bağımsız FFmpeg PID={proc.pid}): @{clean_user} ({plat.upper()}) · [{rec['quality']}] · ID={rec_id}")
        if self.on_recording_started:
            try:
                self.on_recording_started(rec)
            except Exception:
                pass
        t = threading.Thread(target=self._monitor_recording, args=(rec_id,), daemon=True)
        t.start()

        return {"ok": True, "recording": self._serialize_active(rec)}

    def _serialize_active(self, r):
        now = time.time()
        elapsed = max(0, int(now - r["startTs"]))
        b = int(r.get("bytesWritten") or 0)
        kbps = int((b * 8 / 1000) / max(1, elapsed)) if elapsed > 0 else 0
        return {
            "recordingId": r["recordingId"],
            "platform": r["platform"],
            "username": r["username"],
            "nickname": r.get("nickname") or r["username"],
            "title": r.get("title") or "",
            "avatarUrl": r.get("avatarUrl") or "",
            "viewerCount": int(r.get("viewerCount") or 0),
            "quality": r.get("quality") or "live",
            "startedAt": r["startedAt"],
            "elapsedSec": elapsed,
            "bytesWritten": b,
            "segmentsCount": int(r.get("segmentsCount") or 0),
            "bitrateKbps": kbps,
            "hlsUrl": f"/api/direct/hls/{r['recordingId']}/live.m3u8",
            "thumbUrl": f"/api/direct/thumb/{r['recordingId']}.jpg",
        }

    def _read_log_tail(self, log_path):
        if not log_path or not os.path.exists(log_path):
            return ""
        try:
            with open(log_path, encoding="utf-8", errors="ignore") as f:
                lines = [ln.strip() for ln in f.read().splitlines() if ln.strip()]
            return " | ".join(lines[-2:])
        except Exception:
            return ""

    def get_free_disk_bytes(self):
        try:
            return int(shutil.disk_usage(self.recordings_dir).free)
        except Exception:
            return 10 ** 12

    def is_low_disk(self, min_free_mb=160):
        return self.get_free_disk_bytes() < int(min_free_mb) * 1024 * 1024

    def get_recordings_disk_bytes(self):
        total = 0
        if not os.path.exists(self.recordings_dir):
            return 0
        for root, _dirs, files in os.walk(self.recordings_dir):
            for fn in files:
                try:
                    total += os.path.getsize(os.path.join(root, fn))
                except Exception:
                    pass
        return total

    def prune_disk_if_needed(self, min_free_mb=140):
        """Remove oldest local MP4 files ONLY when backed up cleanly to cloud vaults and disk exceeds max_disk_mb or free space is low."""
        max_mb = int(self.config.get("max_disk_mb") or 0)
        if not self.is_backed_up_fn:
            return
        max_bytes = max_mb * 1024 * 1024 if max_mb > 0 else 10 ** 15
        min_free_bytes = int(min_free_mb) * 1024 * 1024
        cur_bytes = self.get_recordings_disk_bytes()
        free_bytes = self.get_free_disk_bytes()
        if cur_bytes <= max_bytes and free_bytes >= min_free_bytes:
            return

        target_bytes = int(max_bytes * 0.72) if max_mb > 0 else cur_bytes
        with self._index_lock:
            snapshot = list(reversed(self.finished))

        for search_dir in {self.recordings_dir, self.legacy_recordings_dir}:
            if not os.path.exists(search_dir):
                continue
            for entry in snapshot:
                if cur_bytes <= target_bytes and free_bytes >= min_free_bytes and search_dir == self.recordings_dir:
                    break
                rid = entry.get("recordingId") or ""
                doc_id = entry.get("documentId") or f"direct_{rid}"
                mp4_p = os.path.join(search_dir, f"{rid}.mp4")
                if not os.path.exists(mp4_p):
                    continue
                try:
                    if not self.is_backed_up_fn(doc_id):
                        continue
                    sz = os.path.getsize(mp4_p)
                    os.remove(mp4_p)
                    cur_bytes = max(0, cur_bytes - sz)
                    free_bytes = self.get_free_disk_bytes()
                    self.log("info", f"Bulut yedekli eski MP4 yer açmak için diskten temizlendi ({_fmt_bytes(sz)}): {rid}")
                except Exception:
                    pass

    def _flush_rolling_chunk(self, rec, seg_names, rec_dir):
        """Convert accumulated completed .ts segments into a playable MP4 part and push straight to cloud."""
        if not seg_names:
            return False
        ts_paths = [os.path.join(rec_dir, fn) for fn in seg_names]
        raw_bytes = sum(os.path.getsize(p) for p in ts_paths if os.path.exists(p))
        if raw_bytes <= 1024:
            return False

        part_idx = int(rec.get("_part_idx") or 0) + 1
        rec_id = rec["recordingId"]
        part_id = f"{rec_id}_p{part_idx:03d}"
        mp4_path = os.path.join(self.recordings_dir, f"{part_id}.mp4")
        tmp_mp4 = os.path.join(tempfile.gettempdir(), f"sestompe_{part_id}_{uuid.uuid4().hex[:6]}.mp4")

        # Remux into OS /tmp first so /data volume never needs 2x free space before deleting flushed .ts files
        if not self._concat_ts_to_mp4(ts_paths, tmp_mp4):
            try:
                if os.path.exists(tmp_mp4):
                    os.remove(tmp_mp4)
            except Exception:
                pass
            return False

        rec["_part_idx"] = part_idx
        rec.setdefault("_flushed_segs", set()).update(seg_names)
        rec["_total_flushed_bytes"] = int(rec.get("_total_flushed_bytes") or 0) + raw_bytes
        rec["_last_roll_ts"] = time.time()
        self._write_lock_file(rec)

        thumb_dst = os.path.join(self.thumbs_dir, f"{part_id}.jpg")
        thumb_src = os.path.join(rec_dir, "thumb.jpg")
        if not self._extract_thumb_from_media(tmp_mp4, thumb_dst):
            if os.path.exists(thumb_src) and os.path.getsize(thumb_src) > 512:
                try:
                    shutil.copy2(thumb_src, thumb_dst)
                except Exception:
                    pass

        dur, w, h = self._probe_media(tmp_mp4, fallback_dur=len(seg_names) * 4.0)
        sz = os.path.getsize(tmp_mp4)

        # Free .ts bytes BEFORE moving MP4 onto /data volume
        for p in ts_paths:
            try:
                if os.path.exists(p):
                    os.remove(p)
            except Exception:
                pass
        self.prune_disk_if_needed()

        upload_src = mp4_path
        try:
            shutil.move(tmp_mp4, mp4_path)
        except Exception:
            upload_src = tmp_mp4

        now_iso = _now_iso()
        base_title = (rec.get("title") or "").strip() or "Canlı Kayıt"
        entry = {
            "recordingId": part_id,
            "documentId": f"direct_{part_id}",
            "parentRecordingId": rec_id,
            "partIndex": part_idx,
            "platform": rec["platform"],
            "username": rec["username"],
            "nickname": rec.get("nickname") or rec["username"],
            "avatarUrl": rec.get("avatarUrl") or "",
            "title": f"{base_title} · Bölüm {part_idx}",
            "createdAt": now_iso,
            "finishedAt": now_iso,
            "duration": int(round(dur)),
            "sizeBytes": sz,
            "width": w,
            "height": h,
            "fileName": os.path.basename(mp4_path),
            "hasThumb": os.path.exists(thumb_dst),
        }
        with self._index_lock:
            if not any(x.get("recordingId") == part_id for x in self.finished):
                self.finished.insert(0, entry)
                self._save_index()

        self.log(
            "info",
            f"Canlı bölüm hazır ve buluta aktarılıyor: @{rec['username']} Bölüm {part_idx} · {int(round(dur))}s · {_fmt_bytes(sz)}",
        )

        if self.on_recording_finished:
            try:
                self.on_recording_finished(entry, upload_src, thumb_dst if os.path.exists(thumb_dst) else None)
            except Exception as cb_err:
                self.log("warn", f"Bölüm bulut aktarım uyarısı: {cb_err}")

        self.prune_disk_if_needed()
        return True

    def _monitor_recording(self, rec_id):
        with self._active_lock:
            rec = self.active.get(rec_id)
        if not rec:
            return

        proc = rec.get("_proc")
        pid = int(rec.get("pid") or 0)
        rec_dir = rec["dir"]
        last_lock_touch = time.time()
        ok_cleanup = False
        flushed_set = rec.setdefault("_flushed_segs", set())
        if "_last_roll_ts" not in rec:
            rec["_last_roll_ts"] = float(rec.get("startTs") or time.time())
        if "_total_flushed_bytes" not in rec:
            rec["_total_flushed_bytes"] = 0
        if "_part_idx" not in rec:
            rec["_part_idx"] = 0

        def _is_still_running():
            if proc is not None:
                return proc.poll() is None
            if pid > 0:
                return _is_pid_alive(pid)
            newest_mt = 0.0
            try:
                for fn in os.listdir(rec_dir):
                    if fn.endswith((".ts", ".m3u8")):
                        mt = os.path.getmtime(os.path.join(rec_dir, fn))
                        if mt > newest_mt:
                            newest_mt = mt
            except Exception:
                pass
            return newest_mt > 0 and (time.time() - newest_mt) < 35

        reconnects = 0
        try:
            while True:
                while _is_still_running() and not rec["_stop_event"].is_set():
                    try:
                        segs = sorted(
                            fn
                            for fn in os.listdir(rec_dir)
                            if fn.endswith(".ts")
                            and fn not in flushed_set
                            and os.path.getsize(os.path.join(rec_dir, fn)) > 0
                        )
                        cur_b = sum(os.path.getsize(os.path.join(rec_dir, fn)) for fn in segs)
                        rec["bytesWritten"] = int(rec.get("_total_flushed_bytes") or 0) + cur_b
                        rec["segmentsCount"] = int(rec.get("_part_idx") or 0) * 100 + len(segs)
                        rec["elapsedSec"] = max(0, int(time.time() - rec["startTs"]))

                        if time.time() - last_lock_touch > 20:
                            self._write_lock_file(rec)
                            last_lock_touch = time.time()

                        # Update live video frame thumbnail periodically using second-to-last completed segment
                        if len(segs) >= 2 and (time.time() - rec["_last_thumb_ts"] > 22):
                            seg_pick = os.path.join(rec_dir, segs[-2])
                            thumb_dst = os.path.join(rec_dir, "thumb.jpg")
                            if self._extract_thumb_from_media(seg_pick, thumb_dst):
                                rec["_last_thumb_ts"] = time.time()

                        # Only split mid-stream at large ceiling (default 1.8 GB for Telegram) or emergency low free space
                        roll_mb = int(self.config.get("roll_chunk_mb") or 0)
                        roll_min = int(self.config.get("roll_chunk_minutes") or 0)
                        cloud_active = bool(self.has_cloud_targets_fn and self.has_cloud_targets_fn())
                        emerg_low = self.get_free_disk_bytes() < 350 * 1024 * 1024
                        if emerg_low:
                            self.prune_disk_if_needed(min_free_mb=350)
                        ready_segs = segs[:-4] if len(segs) > 5 else []
                        if len(ready_segs) >= 3:
                            ready_bytes = sum(os.path.getsize(os.path.join(rec_dir, fn)) for fn in ready_segs)
                            since_roll = time.time() - float(rec.get("_last_roll_ts") or rec["startTs"])
                            should_roll_size = (roll_mb > 0 and ready_bytes >= roll_mb * 1024 * 1024) or (
                                emerg_low and ready_bytes >= 25 * 1024 * 1024
                            )
                            should_roll_time = (
                                cloud_active
                                and roll_min > 0
                                and since_roll >= roll_min * 60
                                and ready_bytes >= 10 * 1024 * 1024
                            )
                            if should_roll_size or should_roll_time:
                                self._flush_rolling_chunk(rec, ready_segs, rec_dir)
                    except Exception:
                        pass
                    rec["_stop_event"].wait(timeout=2.0)

                if rec["_stop_event"].is_set():
                    break

                # Seamless Mid-Stream Auto-Reconnect: keep entire broadcast in ONE recording!
                if reconnects >= 40 or not self.ffmpeg_bin or not os.path.exists(self.ffmpeg_bin):
                    break

                reconnected_info = None
                for wait_sec in (2.0, 4.0, 6.0, 10.0):
                    if rec["_stop_event"].wait(timeout=wait_sec):
                        break
                    probe = self.resolve_live_channel(rec["platform"], rec["username"], use_cache=False)
                    if probe.get("isLive") and probe.get("streamUrl"):
                        reconnected_info = probe
                        break

                if not reconnected_info or rec["_stop_event"].is_set():
                    break

                max_idx = -1
                try:
                    for fn in os.listdir(rec_dir):
                        m_seg = re.match(r"^seg_(\d+)\.ts$", fn)
                        if m_seg:
                            max_idx = max(max_idx, int(m_seg.group(1)))
                except Exception:
                    pass

                log_path = rec.get("_log_path") or os.path.join(rec_dir, "ffmpeg.log")
                proc = self._spawn_ffmpeg(
                    rec["platform"],
                    reconnected_info["streamUrl"],
                    rec_dir,
                    log_path,
                    start_number=max_idx + 1,
                )
                pid = proc.pid
                rec["_proc"] = proc
                rec["pid"] = pid
                rec["streamUrl"] = reconnected_info["streamUrl"]
                rec["adopted"] = False
                reconnects += 1
                self._write_lock_file(rec)
                self.log(
                    "info",
                    f"Canlı akış kesintisiz yeniden bağlandı (aynı kayıt sürüyor · #{reconnects}): @{rec['username']} (PID={pid})",
                )

            # Stop FFmpeg cleanly only if explicit stop was requested
            if rec["_stop_event"].is_set() and _is_still_running():
                _terminate_pid(pid, proc)
                for _ in range(15):
                    if not _is_still_running():
                        break
                    time.sleep(0.2)

            rem_segs = (
                sorted(
                    fn
                    for fn in os.listdir(rec_dir)
                    if fn.endswith(".ts") and fn not in flushed_set and os.path.getsize(os.path.join(rec_dir, fn)) > 0
                )
                if os.path.exists(rec_dir)
                else []
            )

            if int(rec.get("_part_idx") or 0) > 0:
                if rem_segs:
                    ok_cleanup = self._flush_rolling_chunk(rec, rem_segs, rec_dir)
                else:
                    ok_cleanup = True
                self.log("info", f"Parçalı canlı kayıt tamamlandı: @{rec['username']} ({rec['_part_idx']} bölüm)")
            else:
                # Finalize segments into single lossless +faststart MP4
                mp4_path = os.path.join(self.recordings_dir, f"{rec_id}.mp4")
                ok_mp4 = self._finalize_hls_to_mp4(rec_dir, mp4_path)
                if ok_mp4 and os.path.exists(mp4_path):
                    sz = os.path.getsize(mp4_path)
                    elapsed_fb = max(1.0, time.time() - rec["startTs"])
                    dur, w, h = self._probe_media(mp4_path, fallback_dur=elapsed_fb)

                    thumb_src = os.path.join(rec_dir, "thumb.jpg")
                    thumb_dst = os.path.join(self.thumbs_dir, f"{rec_id}.jpg")
                    if not self._extract_thumb_from_media(mp4_path, thumb_dst):
                        if os.path.exists(thumb_src) and os.path.getsize(thumb_src) > 512:
                            shutil.copy2(thumb_src, thumb_dst)

                    entry = {
                        "recordingId": rec_id,
                        "documentId": f"direct_{rec_id}",
                        "platform": rec["platform"],
                        "username": rec["username"],
                        "nickname": rec.get("nickname") or rec["username"],
                        "avatarUrl": rec.get("avatarUrl") or "",
                        "title": rec.get("title") or "",
                        "createdAt": rec["startedAt"],
                        "finishedAt": _now_iso(),
                        "duration": int(round(dur)),
                        "sizeBytes": sz,
                        "width": w,
                        "height": h,
                        "fileName": os.path.basename(mp4_path),
                        "hasThumb": os.path.exists(thumb_dst),
                    }
                    with self._index_lock:
                        if not any(x.get("recordingId") == rec_id for x in self.finished):
                            self.finished.insert(0, entry)
                            self._save_index()
                    self.log(
                        "info",
                        f"Canlı kayıt TAMAMLANDI: @{rec['username']} ({rec['platform'].upper()}) · {int(round(dur))}s · {_fmt_bytes(sz)}",
                    )
                    ok_cleanup = True

                    if self.on_recording_finished:
                        try:
                            self.on_recording_finished(entry, mp4_path, thumb_dst if os.path.exists(thumb_dst) else None)
                        except Exception as cb_err:
                            self.log("warn", f"Oto-yedekleme devri uyarısı: {cb_err}")
                    self.prune_disk_if_needed()
                else:
                    if not rem_segs:
                        ok_cleanup = True
                    err_tail = self._read_log_tail(rec.get("_log_path"))
                    suffix = f" ({err_tail})" if err_tail else ""
                    self.log("warn", f"Kayıt MP4'e dönüştürülemedi / veri üretmedi: @{rec['username']} ({rec_id}){suffix}")
        except Exception as e:
            self.log("error", f"Kayıt izleme hatası ({rec_id}): {e}")
        finally:
            with self._active_lock:
                self.active.pop(rec_id, None)
            if ok_cleanup:
                shutil.rmtree(rec_dir, ignore_errors=True)

    def stop_recording(self, rec_id):
        with self._active_lock:
            rec = self.active.get(rec_id)
        if not rec:
            return {"ok": False, "error": "Aktif kayıt bulunamadı."}
        rec["_stop_event"].set()
        _terminate_pid(rec.get("pid"), rec.get("_proc"))
        # Wait briefly (up to 10s) so UI sees the finalized MP4 fast
        for _ in range(40):
            with self._active_lock:
                if rec_id not in self.active:
                    break
            time.sleep(0.25)
        self.log("info", f"Kayıt durduruldu: {rec_id}")
        return {"ok": True, "stopped": True}

    def stop_creator_recording(self, platform, username):
        plat = (platform or "tiktok").strip().lower()
        clean_user = (username or "").strip().lstrip("@").lower()
        if not clean_user:
            return {"ok": False, "stopped": False, "recordingId": ""}
        target_id = ""
        with self._active_lock:
            existing = self._is_creator_recording_unlocked(plat, clean_user)
            if existing:
                target_id = existing.get("recordingId") or ""
        if not target_id:
            return {"ok": True, "stopped": False, "recordingId": ""}
        res = self.stop_recording(target_id)
        return {"ok": bool(res.get("ok")), "stopped": bool(res.get("stopped")), "recordingId": target_id}

    def delete_recording(self, rec_id):
        with self._index_lock:
            before = len(self.finished)
            self.finished = [x for x in self.finished if x.get("recordingId") != rec_id]
            removed = len(self.finished) != before
            if removed:
                self._save_index()
        safe_id = os.path.basename(rec_id)
        for root_d in {self.recordings_dir, self.legacy_recordings_dir, self.thumbs_dir}:
            for ext in (".mp4", ".jpg"):
                fp = os.path.join(root_d, f"{safe_id}{ext}")
                if os.path.exists(fp):
                    try:
                        os.remove(fp)
                    except Exception:
                        pass
        return {"ok": True, "removed": removed}

    def get_finished_entry(self, rec_id):
        with self._index_lock:
            for it in self.finished:
                if it.get("recordingId") == rec_id:
                    return dict(it)
        return None

    def get_recording_mp4(self, rec_id):
        safe_id = os.path.basename(rec_id)
        for root_d in (self.recordings_dir, self.legacy_recordings_dir):
            p = os.path.join(root_d, f"{safe_id}.mp4")
            if os.path.exists(p):
                return p
        return None

    def resolve_local_file(self, doc_id):
        rid = str(doc_id or "").strip()
        if rid.startswith("direct_"):
            rid = rid[len("direct_"):]
        if not rid:
            return None, None
        mp4 = self.get_recording_mp4(rid)
        if not mp4:
            return None, None
        return mp4, self.get_recording_thumb(rid)

    def list_local_recordings_for_backup(self):
        out = []
        with self._index_lock:
            snap = list(self.finished)
        for it in snap:
            rid = it.get("recordingId") or ""
            mp4 = self.get_recording_mp4(rid)
            if mp4:
                out.append((mp4, dict(it), self.get_recording_thumb(rid)))
        return out

    def get_recording_thumb(self, rec_id):
        safe_id = os.path.basename(rec_id)
        for root_d in (self.recordings_dir, self.legacy_recordings_dir):
            active_t = os.path.join(root_d, safe_id, "thumb.jpg")
            if os.path.exists(active_t):
                return active_t
        for root_d in (self.thumbs_dir, self.recordings_dir, self.legacy_recordings_dir):
            fin_t = os.path.join(root_d, f"{safe_id}.jpg")
            if os.path.exists(fin_t):
                return fin_t
        return None

    def get_active_hls_file(self, rec_id, filename):
        safe_id = os.path.basename(rec_id)
        safe_fn = os.path.basename(filename)
        if not safe_fn.endswith((".m3u8", ".ts")):
            return None
        for root_d in (self.recordings_dir, self.legacy_recordings_dir):
            p = os.path.join(root_d, safe_id, safe_fn)
            if os.path.exists(p):
                return p
        return None

    def build_safe_live_m3u8(self, rec_id):
        """Return a zero-404 HLS playlist referencing ONLY non-empty .ts files that currently exist on disk."""
        safe_id = os.path.basename(rec_id)
        rec_dir = None
        for root_d in (self.recordings_dir, self.legacy_recordings_dir):
            cand = os.path.join(root_d, safe_id)
            if os.path.isdir(cand):
                rec_dir = cand
                break
        if not rec_dir:
            return None

        valid_segs = {}
        try:
            for fn in os.listdir(rec_dir):
                if fn.endswith(".ts"):
                    fp = os.path.join(rec_dir, fn)
                    try:
                        if os.path.getsize(fp) > 0:
                            valid_segs[fn] = fp
                    except Exception:
                        pass
        except Exception:
            pass

        if not valid_segs:
            return None

        sorted_segs = sorted(valid_segs.keys())
        m3u8_path = os.path.join(rec_dir, "live.m3u8")
        seg_entries = []
        target_dur = 6

        if os.path.exists(m3u8_path):
            try:
                with open(m3u8_path, encoding="utf-8", errors="ignore") as f:
                    lines = [ln.strip() for ln in f.read().splitlines() if ln.strip()]
                last_extinf = None
                pending_disc = False
                for ln in lines:
                    if ln.startswith("#EXT-X-TARGETDURATION:"):
                        try:
                            target_dur = max(2, int(float(ln.split(":", 1)[1])))
                        except Exception:
                            pass
                    elif ln == "#EXT-X-DISCONTINUITY":
                        pending_disc = True
                    elif ln.startswith("#EXTINF:"):
                        last_extinf = ln
                    elif not ln.startswith("#"):
                        bn = os.path.basename(ln)
                        if bn in valid_segs:
                            seg_entries.append((last_extinf or "#EXTINF:4.000000,", bn, pending_disc))
                            pending_disc = False
                        last_extinf = None
            except Exception:
                seg_entries = []

        if not seg_entries:
            seg_entries = [("#EXTINF:4.000000,", fn, False) for fn in sorted_segs]

        first_name = seg_entries[0][1]
        m_seq = re.search(r"(\d+)\.ts$", first_name)
        seq_num = int(m_seq.group(1)) if m_seq else 0

        out_lines = [
            "#EXTM3U",
            "#EXT-X-VERSION:3",
            f"#EXT-X-TARGETDURATION:{target_dur}",
            f"#EXT-X-MEDIA-SEQUENCE:{seq_num}",
        ]
        for idx, (inf, seg_fn, has_disc) in enumerate(seg_entries):
            if has_disc and idx > 0:
                out_lines.append("#EXT-X-DISCONTINUITY")
            out_lines.append(inf)
            out_lines.append(seg_fn)
        return "\n".join(out_lines) + "\n"

    def list_recordings_for_creator(self, platform, username):
        plat = (platform or "").strip().lower()
        ul = (username or "").strip().lstrip("@").lower()
        with self._index_lock:
            items = [
                dict(x)
                for x in self.finished
                if (x.get("platform") or "").lower() == plat and (x.get("username") or "").lower() == ul
            ]
        active_item = None
        with self._active_lock:
            act = self._is_creator_recording_unlocked(plat, ul)
            if act:
                active_item = self._serialize_active(act)
        return items, active_item

    # ------------------------------------------------------------------
    # Background Auto-Scanner Loop
    # ------------------------------------------------------------------
    def start(self):
        with self._start_lock:
            if self._started:
                return
            self._started = True
        t = threading.Thread(target=self._scanner_loop, daemon=True, name="sestompe-direct-scanner")
        t.start()
        self.log("info", "Kesin Canlı Kayıt motoru (FFmpeg 7/24) başlatıldı.")

    def ensure_recording_if_live(self, platform, username):
        """Immediately probe a creator and start FFmpeg capture if currently live."""
        plat = (platform or "tiktok").strip().lower()
        clean_user = (username or "").strip().lstrip("@")
        if not clean_user:
            return {"ok": False, "isLive": False}

        with self._active_lock:
            existing = self._is_creator_recording_unlocked(plat, clean_user.lower())
            if existing:
                return {"ok": True, "alreadyRecording": True, "recording": self._serialize_active(existing)}

        res = self.resolve_live_channel(plat, clean_user, use_cache=False)
        key = (plat, clean_user.lower())
        with self._live_map_lock:
            self.tracked_live_map[key] = {
                "isLive": bool(res.get("isLive")),
                "viewerCount": int(res.get("viewerCount") or 0),
                "title": res.get("title") or "",
                "nickname": res.get("nickname") or clean_user,
                "avatarUrl": res.get("avatarUrl") or "",
                "checkedAt": _now_iso(),
                "recordingId": "",
            }

        if not res.get("isLive") or not res.get("streamUrl"):
            return {"ok": False, "isLive": bool(res.get("isLive")), "error": res.get("error")}

        with self._active_lock:
            act_count = len(self.active)
        max_conc = int(self.config.get("max_concurrent") or 0)
        if max_conc > 0 and act_count >= max_conc:
            return {"ok": False, "isLive": True, "error": "Eşzamanlı kayıt limiti dolu"}

        started = self.start_recording(plat, clean_user, live_info=res)
        if started.get("ok") and started.get("recording"):
            with self._live_map_lock:
                self.tracked_live_map[key]["recordingId"] = started["recording"].get("recordingId") or ""
        return started

    def scan_now(self):
        self.start()
        t = threading.Thread(target=self._run_scan_once, kwargs={"force_start": True}, daemon=True)
        t.start()
        return {"ok": True, "message": "Tüm takip edilen yayıncılar canlı kontrol ediliyor..."}

    def _scanner_loop(self):
        time.sleep(2)
        while True:
            try:
                self._run_scan_once(force_start=False)
            except Exception as e:
                self.log("error", f"Canlı tarama hatası: {e}")
            interval = max(6, int(self.config.get("scan_interval_sec") or 8))
            self._scan_event.wait(timeout=interval)
            self._scan_event.clear()

    def _run_scan_once(self, force_start=False):
        self._adopt_or_recover_dirs()
        tracked = self.load_tracked_fn() or []
        self._last_scan_at = time.time()
        if not tracked:
            return

        targets = []
        auto_enabled_map = {}
        seen_targets = set()
        for it in tracked:
            plat = (it.get("platform") or "tiktok").strip().lower()
            user = (it.get("username") or "").strip().lstrip("@")
            if not user:
                continue
            key = (plat, user.lower())
            auto_enabled_map[key] = it.get("autoRecord") is not False
            if key not in seen_targets:
                seen_targets.add(key)
                targets.append((plat, user))

        if not targets:
            return

        def _probe(pair):
            plat, user = pair
            return pair, self.resolve_live_channel(plat, user, use_cache=False)

        results = {}
        with ThreadPoolExecutor(max_workers=min(8, len(targets))) as ex:
            futs = [ex.submit(_probe, pair) for pair in targets]
            for fut in as_completed(futs):
                try:
                    pair, res = fut.result()
                    results[pair] = res
                except Exception:
                    pass

        auto_on = bool(self.config.get("auto_record_enabled", True)) or force_start
        max_conc = int(self.config.get("max_concurrent") or 0)

        for (plat, user), res in results.items():
            key = (plat, user.lower())
            with self._active_lock:
                act = self._is_creator_recording_unlocked(plat, user.lower())
                act_count = len(self.active)
            rec_id = act["recordingId"] if act else ""

            with self._live_map_lock:
                self.tracked_live_map[key] = {
                    "isLive": bool(res.get("isLive")),
                    "viewerCount": int(res.get("viewerCount") or 0),
                    "title": res.get("title") or "",
                    "nickname": res.get("nickname") or user,
                    "avatarUrl": res.get("avatarUrl") or "",
                    "checkedAt": _now_iso(),
                    "recordingId": rec_id,
                }

            creator_auto_on = auto_enabled_map.get(key, True) or force_start
            can_start = (max_conc <= 0) or (act_count < max_conc)
            if auto_on and creator_auto_on and res.get("isLive") and res.get("streamUrl") and not act and can_start:
                started = self.start_recording(plat, user, live_info=res)
                if started.get("ok") and started.get("recording"):
                    with self._live_map_lock:
                        self.tracked_live_map[key]["recordingId"] = started["recording"].get("recordingId") or ""

    def get_status(self):
        with self._active_lock:
            active_list = [self._serialize_active(r) for r in self.active.values()]
        with self._index_lock:
            finished_list = [
                {
                    **it,
                    "hasLocalFile": bool(self.get_recording_mp4(it["recordingId"])),
                    "videoUrl": f"/api/direct/video/{it['recordingId']}.mp4",
                    "downloadUrl": f"/api/direct/video/{it['recordingId']}.mp4?download=1",
                    "thumbUrl": f"/api/direct/thumb/{it['recordingId']}.jpg" if it.get("hasThumb") else "",
                }
                for it in self.finished
            ]
        with self._live_map_lock:
            live_map = {f"{k[0]}:{k[1]}": v for k, v in self.tracked_live_map.items()}

        return {
            "ok": True,
            "recordingsDir": self.recordings_dir,
            "config": dict(self.config),
            "ffmpegAvailable": bool(self.ffmpeg_bin and os.path.exists(self.ffmpeg_bin)),
            "streamlinkAvailable": HAS_STREAMLINK,
            "ytdlpAvailable": HAS_YTDLP,
            "lastScanAt": datetime.fromtimestamp(self._last_scan_at, timezone.utc).isoformat().replace("+00:00", "Z")
            if self._last_scan_at > 0
            else None,
            "activeRecordings": active_list,
            "finishedRecordings": finished_list,
            "trackedLiveMap": live_map,
            "logs": list(self.logs)[:60],
        }
