"""24/7 Permanent Multi-Cloud Auto-Backup Engine for sestompe.

Supports zero-PC-storage automated archiving to:
  1. Telegram Private Channel / Group:
     - Standard HTTP Bot API (auto lossless FFmpeg split <= 47 MB/part)
     - Turbo MTProto via Telethon Bot Token (up to 1.95 GB/part, no phone login)
  2. Google Drive (v3 Resumable 8 MB Chunked Upload + 1-click OAuth2)
  3. S3-compatible Cloud Storage (Cloudflare R2, Backblaze B2, AWS S3 via boto3)

All temporary media downloads and merges live in a temporary directory that is
always purged in a `finally` block (0 MB retained on local/server disk).
"""
import asyncio
import collections
import gc
import hashlib
import json
import math
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import requests

try:
    import telethon
    from telethon import TelegramClient
    from telethon.errors import FileReferenceExpiredError
    from telethon.sessions import MemorySession
    from telethon.tl.types import DocumentAttributeVideo

    HAS_TELETHON = True
except Exception:
    class FileReferenceExpiredError(Exception):
        pass

    HAS_TELETHON = False

try:
    import boto3
    from boto3.s3.transfer import TransferConfig

    HAS_BOTO3 = True
except Exception:
    HAS_BOTO3 = False


DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
# Render Free mounts /tmp with a hard 2 GB volume cap; keep total /tmp usage strictly below it.
_DEFAULT_TMP_CAP_MB = 1650 if os.name != "nt" else 0
_TMP_CAP_BYTES = max(0, int(os.environ.get("SESTOMPE_TMP_CAP_MB", str(_DEFAULT_TMP_CAP_MB)) or 0)) * 1024 * 1024


def normalize_telegram_chat_candidates(raw_chat_id):
    """Build ordered Telegram chat_id candidates from raw ID, t.me link, or positive channel ID."""
    s = str(raw_chat_id or "").strip()
    if not s:
        return []

    m_priv = re.search(r"(?:https?://)?t\.me/c/(\d+)", s, re.I)
    if m_priv:
        return [f"-100{m_priv.group(1)}"]

    m_pub = re.search(r"(?:https?://)?t\.me/([A-Za-z0-9_]{4,})", s, re.I)
    if m_pub:
        uname = m_pub.group(1)
        if not uname.startswith("+"):
            return [f"@{uname}"]

    # Remove spaces inside pasted numeric IDs (e.g., "-100 1234 5678")
    compact = re.sub(r"\s+", "", s)
    cands = []
    if compact.startswith("-100") and compact[4:].isdigit():
        cands.append(compact)
    elif compact.startswith("-") and compact[1:].isdigit():
        digits = compact[1:]
        cands.append(compact)
        if len(digits) >= 9:
            cands.append(f"-100{digits}")
    elif compact.isdigit():
        cands.append(compact)
        if len(compact) >= 9:
            cands.append(f"-100{compact}")
            cands.append(f"-{compact}")
    else:
        cands.append(s)

    seen = []
    for c in cands:
        if c and c not in seen:
            seen.append(c)
    return seen


def _now_iso():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_iso(ts_str):
    if not ts_str:
        return None
    try:
        s = str(ts_str).strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return datetime.fromisoformat(s)
    except Exception:
        return None


def _fmt_dur(sec):
    sec = max(0, int(round(float(sec or 0))))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h > 0 else f"{m}:{s:02d}"


def _fmt_bytes(n):
    n = float(n or 0)
    if n <= 0:
        return "0 MB"
    mb = n / (1024 * 1024)
    if mb >= 1024:
        return f"{mb / 1024:.2f} GB"
    return f"{mb:.1f} MB"


def _mask_secret(val):
    if not val:
        return ""
    s = str(val)
    if len(s) <= 4:
        return "••••"
    return "••••" + s[-4:]


def _is_masked_or_empty(val):
    if val is None:
        return False
    s = str(val).strip()
    return s == "" or s.startswith("••••")


class _RetryAfterError(RuntimeError):
    def __init__(self, message, delay_sec):
        super().__init__(message)
        self.delay_sec = max(5, int(delay_sec))


class BackupManager:
    """Thread-safe 24/7 scanner, queue worker, and multi-cloud uploader."""

    def __init__(
        self,
        data_dir,
        ffmpeg_bin,
        resolve_stream_fn,
        fetch_profile_fn,
        load_tracked_fn,
        check_live_fn=None,
        user_agent=DEFAULT_UA,
    ):
        self.data_dir = os.path.abspath(data_dir)
        os.makedirs(self.data_dir, exist_ok=True)
        self.config_file = os.path.join(self.data_dir, "backup_config.json")
        self.ledger_file = os.path.join(self.data_dir, "backup_ledger.json")

        self.ffmpeg_bin = ffmpeg_bin
        self.ffprobe_bin = self._locate_ffprobe(ffmpeg_bin)
        self.resolve_stream_fn = resolve_stream_fn
        self.fetch_profile_fn = fetch_profile_fn
        self.load_tracked_fn = load_tracked_fn
        self.check_live_fn = check_live_fn
        self.user_agent = user_agent
        self.resolve_local_file_fn = None
        self.list_local_recordings_fn = None
        self.on_upload_complete_fn = None

        self._cfg_lock = threading.Lock()
        self._ledger_lock = threading.Lock()
        self._queue_lock = threading.Lock()
        self._queue_cond = threading.Condition(self._queue_lock)
        self._gdrive_folder_lock = threading.Lock()
        self._gdrive_folder_cache = {}  # (parent_id, folder_name) -> folder_id
        self._mtproto_lock = threading.Lock()
        self._mtproto_cooldown_until = 0.0
        self._tg_loop = None
        self._tg_thread = None
        self._tg_loop_lock = threading.Lock()
        self._tg_async_lock = None
        self._tg_client = None
        self._tg_client_key = None
        self._tg_media_cache = {}
        self._tg_media_cache_lock = threading.Lock()
        self._tg_restore_locks = {}
        self._tg_restore_locks_guard = threading.Lock()

        self.logs = collections.deque(maxlen=150)
        self.queue = []
        self.active_job = None
        self.recent_jobs = collections.deque(maxlen=40)

        self._started = False
        self._start_lock = threading.Lock()
        self._scan_event = threading.Event()
        self._last_scan_at = 0.0
        self._last_cap_warn_at = 0.0
        self._last_live_state = {}  # (platform, username) -> bool

        self.config = self._load_config()
        self.ledger = self._load_ledger()
        self._seed_monthly_usage_from_ledger()

    def attach_direct_recorder(self, resolve_local_file_fn, list_local_recordings_fn, on_upload_complete_fn=None):
        """Attach local DirectRecorder resolvers so direct_* recordings upload from local MP4 without remote Strapi errors."""
        self.resolve_local_file_fn = resolve_local_file_fn
        self.list_local_recordings_fn = list_local_recordings_fn
        self.on_upload_complete_fn = on_upload_complete_fn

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
        print(f"[sestompe-vault:{level}] {msg}")

    # ------------------------------------------------------------------
    # Config & Ledger Persistence
    # ------------------------------------------------------------------
    def _default_config(self):
        tg_tok = os.environ.get("TG_BOT_TOKEN", "").strip()
        tg_chat = os.environ.get("TG_CHAT_ID", "").strip()
        gd_cid = os.environ.get("GDRIVE_CLIENT_ID", "").strip()
        gd_sec = os.environ.get("GDRIVE_CLIENT_SECRET", "").strip()
        gd_ref = os.environ.get("GDRIVE_REFRESH_TOKEN", "").strip()
        s3_bkt = os.environ.get("S3_BUCKET", "").strip()
        s3_ak = os.environ.get("S3_ACCESS_KEY", "").strip()
        s3_sk = os.environ.get("S3_SECRET_KEY", "").strip()

        return {
            "enabled": os.environ.get("AUTO_BACKUP_ENABLED", "").lower() in ("1", "true", "yes"),
            "scan_interval_minutes": int(os.environ.get("BACKUP_SCAN_MINUTES", "3") or 3),
            "auto_backfill_existing": os.environ.get("BACKUP_AUTO_BACKFILL", "true").lower() in ("1", "true", "yes"),
            "backfill_hours": max(1, min(168, int(os.environ.get("BACKUP_BACKFILL_HOURS", "12") or 12))),
            "max_new_per_scan": max(1, min(50, int(os.environ.get("BACKUP_MAX_NEW_PER_SCAN", "3") or 3))),
            "monthly_bandwidth_cap_gb": max(0, min(5000, int(os.environ.get("BACKUP_MONTHLY_CAP_GB", "80") or 80))),
            "monthly_usage": {},
            "min_duration_sec": max(0, int(os.environ.get("BACKUP_MIN_DURATION", "5") or 5)),
            "only_finished": True,
            "telegram": {
                "enabled": bool(tg_tok and tg_chat),
                "bot_token": tg_tok,
                "chat_id": tg_chat,
                "api_id": os.environ.get("TG_API_ID", "").strip(),
                "api_hash": os.environ.get("TG_API_HASH", "").strip(),
                "send_notifications": True,
            },
            "gdrive": {
                "enabled": bool(gd_cid and gd_sec and gd_ref),
                "client_id": gd_cid,
                "client_secret": gd_sec,
                "refresh_token": gd_ref,
                "folder_id": os.environ.get("GDRIVE_FOLDER_ID", "").strip(),
            },
            "s3": {
                "enabled": bool(s3_bkt and s3_ak and s3_sk),
                "endpoint_url": os.environ.get("S3_ENDPOINT_URL", "").strip(),
                "bucket": s3_bkt,
                "access_key": s3_ak,
                "secret_key": s3_sk,
                "region": os.environ.get("S3_REGION", "auto").strip() or "auto",
                "public_base_url": os.environ.get("S3_PUBLIC_BASE_URL", "").strip(),
            },
        }

    def _load_config(self):
        cfg = self._default_config()
        if os.path.exists(self.config_file):
            try:
                with open(self.config_file, encoding="utf-8") as f:
                    saved = json.load(f)
                if isinstance(saved, dict):
                    for k in (
                        "scan_interval_minutes",
                        "auto_backfill_existing",
                        "backfill_hours",
                        "max_new_per_scan",
                        "monthly_bandwidth_cap_gb",
                        "min_duration_sec",
                        "only_finished",
                    ):
                        if k in saved:
                            cfg[k] = saved[k]
                    if isinstance(saved.get("monthly_usage"), dict):
                        cleaned_usage = {}
                        for mk, mv in saved["monthly_usage"].items():
                            if re.fullmatch(r"\d{4}-\d{2}", str(mk)):
                                try:
                                    cleaned_usage[str(mk)] = max(0, int(mv))
                                except Exception:
                                    pass
                        cfg["monthly_usage"] = cleaned_usage
                    if "enabled" in saved:
                        # Keep env-enabled backup active if saved file was created before any destination existed
                        if saved["enabled"] or not cfg["enabled"]:
                            cfg["enabled"] = bool(saved["enabled"])
                    for sect in ("telegram", "gdrive", "s3"):
                        sub = saved.get(sect)
                        if not isinstance(sub, dict):
                            continue
                        for sk, sv in sub.items():
                            if sk not in cfg[sect]:
                                continue
                            if isinstance(cfg[sect][sk], bool):
                                if sv or not cfg[sect][sk]:
                                    cfg[sect][sk] = bool(sv)
                            elif sv not in (None, ""):
                                cfg[sect][sk] = sv
            except Exception:
                pass
        return cfg

    def _save_config(self):
        with open(self.config_file, "w", encoding="utf-8") as f:
            json.dump(self.config, f, indent=2, ensure_ascii=False)

    def get_public_config(self):
        with self._cfg_lock:
            c = self.config
            tg = c["telegram"]
            gd = c["gdrive"]
            s3 = c["s3"]
            return {
                "enabled": bool(c.get("enabled")),
                "scan_interval_minutes": int(c.get("scan_interval_minutes") or 5),
                "auto_backfill_existing": bool(c.get("auto_backfill_existing")),
                "backfill_hours": max(1, int(c.get("backfill_hours") or 12)),
                "max_new_per_scan": max(1, int(c.get("max_new_per_scan") or 3)),
                "monthly_bandwidth_cap_gb": max(0, int(c.get("monthly_bandwidth_cap_gb") if c.get("monthly_bandwidth_cap_gb") is not None else 80)),
                "min_duration_sec": int(c.get("min_duration_sec") or 0),
                "only_finished": bool(c.get("only_finished", True)),
                "telethonAvailable": HAS_TELETHON,
                "boto3Available": HAS_BOTO3,
                "telegram": {
                    "enabled": bool(tg.get("enabled")),
                    "bot_token": _mask_secret(tg.get("bot_token", "")),
                    "hasBotToken": bool(tg.get("bot_token")),
                    "chat_id": tg.get("chat_id", ""),
                    "api_id": tg.get("api_id", ""),
                    "api_hash": _mask_secret(tg.get("api_hash", "")),
                    "hasApiHash": bool(tg.get("api_hash")),
                    "send_notifications": bool(tg.get("send_notifications", True)),
                },
                "gdrive": {
                    "enabled": bool(gd.get("enabled")),
                    "client_id": gd.get("client_id", ""),
                    "client_secret": _mask_secret(gd.get("client_secret", "")),
                    "hasClientSecret": bool(gd.get("client_secret")),
                    "refresh_token": _mask_secret(gd.get("refresh_token", "")),
                    "hasRefreshToken": bool(gd.get("refresh_token")),
                    "folder_id": gd.get("folder_id", ""),
                },
                "s3": {
                    "enabled": bool(s3.get("enabled")),
                    "endpoint_url": s3.get("endpoint_url", ""),
                    "bucket": s3.get("bucket", ""),
                    "access_key": s3.get("access_key", ""),
                    "secret_key": _mask_secret(s3.get("secret_key", "")),
                    "hasSecretKey": bool(s3.get("secret_key")),
                    "region": s3.get("region", "auto"),
                    "public_base_url": s3.get("public_base_url", ""),
                },
            }

    def update_config(self, patch):
        if not isinstance(patch, dict):
            return self.get_public_config()

        secret_fields = {
            "telegram": {"bot_token", "api_hash"},
            "gdrive": {"client_secret", "refresh_token"},
            "s3": {"secret_key"},
        }

        with self._cfg_lock:
            if "enabled" in patch:
                self.config["enabled"] = bool(patch["enabled"])
            if "scan_interval_minutes" in patch:
                self.config["scan_interval_minutes"] = max(1, min(120, int(patch["scan_interval_minutes"] or 5)))
            if "auto_backfill_existing" in patch:
                self.config["auto_backfill_existing"] = bool(patch["auto_backfill_existing"])
            if "backfill_hours" in patch:
                self.config["backfill_hours"] = max(1, min(168, int(patch["backfill_hours"] or 12)))
            if "max_new_per_scan" in patch:
                self.config["max_new_per_scan"] = max(1, min(50, int(patch["max_new_per_scan"] or 3)))
            if "monthly_bandwidth_cap_gb" in patch:
                self.config["monthly_bandwidth_cap_gb"] = max(0, min(5000, int(patch["monthly_bandwidth_cap_gb"] if patch["monthly_bandwidth_cap_gb"] is not None else 80)))
            if "min_duration_sec" in patch:
                self.config["min_duration_sec"] = max(0, int(patch["min_duration_sec"] or 0))
            if "only_finished" in patch:
                self.config["only_finished"] = bool(patch["only_finished"])

            for sect in ("telegram", "gdrive", "s3"):
                sub = patch.get(sect)
                if not isinstance(sub, dict):
                    continue
                for k, v in sub.items():
                    if k not in self.config[sect]:
                        continue
                    if k in secret_fields[sect]:
                        if v is None or v == "__CLEAR__":
                            self.config[sect][k] = ""
                        elif not _is_masked_or_empty(v):
                            self.config[sect][k] = str(v).strip()
                    elif isinstance(self.config[sect][k], bool):
                        self.config[sect][k] = bool(v)
                    else:
                        self.config[sect][k] = str(v).strip() if v is not None else ""

            self._gdrive_folder_cache.clear()
            self._save_config()

        self.start()
        if self.config.get("enabled"):
            self._scan_event.set()
        return self.get_public_config()

    def _load_ledger(self):
        if not os.path.exists(self.ledger_file):
            return {}
        try:
            with open(self.ledger_file, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_ledger(self):
        with open(self.ledger_file, "w", encoding="utf-8") as f:
            json.dump(self.ledger, f, indent=2, ensure_ascii=False)

    @staticmethod
    def _month_key():
        return datetime.now(timezone.utc).strftime("%Y-%m")

    def _seed_monthly_usage_from_ledger(self):
        """Ensure current month bandwidth counter includes already-recorded ledger uploads."""
        mk = self._month_key()
        with self._cfg_lock:
            usage = self.config.setdefault("monthly_usage", {})
            if mk in usage:
                return
        total = 0
        with self._ledger_lock:
            for entry in self.ledger.values():
                if not isinstance(entry, dict):
                    continue
                dests = entry.get("destinations") or {}
                ok_dests = sum(1 for v in dests.values() if isinstance(v, dict) and v.get("ok"))
                if ok_dests <= 0:
                    continue
                ts = str(entry.get("updatedAt") or "")
                if ts.startswith(mk):
                    total += max(0, int(entry.get("sizeBytes") or 0)) * ok_dests
        with self._cfg_lock:
            usage = self.config.setdefault("monthly_usage", {})
            if mk not in usage:
                usage[mk] = total
                try:
                    self._save_config()
                except Exception:
                    pass

    def _get_monthly_uploaded_bytes(self):
        mk = self._month_key()
        with self._cfg_lock:
            usage = self.config.get("monthly_usage") or {}
            return max(0, int(usage.get(mk) or 0))

    def _add_monthly_uploaded_bytes(self, n_bytes):
        n = max(0, int(n_bytes or 0))
        if n <= 0:
            return
        mk = self._month_key()
        with self._cfg_lock:
            usage = self.config.setdefault("monthly_usage", {})
            # Retain only the last 3 months in config
            for old_k in sorted(list(usage.keys()))[:-3]:
                if old_k != mk:
                    usage.pop(old_k, None)
            usage[mk] = max(0, int(usage.get(mk) or 0)) + n
            try:
                self._save_config()
            except Exception:
                pass

    def _is_monthly_cap_reached(self):
        with self._cfg_lock:
            cap_gb = int(self.config.get("monthly_bandwidth_cap_gb") or 0)
        if cap_gb <= 0:
            return False
        return self._get_monthly_uploaded_bytes() >= cap_gb * 1024 * 1024 * 1024

    @staticmethod
    def _tmp_used_bytes():
        tmp_root = tempfile.gettempdir()
        total = 0
        try:
            for root, _dirs, files in os.walk(tmp_root):
                for fn in files:
                    try:
                        total += os.path.getsize(os.path.join(root, fn))
                    except OSError:
                        pass
        except Exception:
            pass
        return total

    @staticmethod
    def _cleanup_stale_tmp_dirs(exclude_dir=None):
        tmp_root = tempfile.gettempdir()
        excl = os.path.abspath(exclude_dir) if exclude_dir else None
        try:
            for fn in os.listdir(tmp_root):
                if not fn.startswith("sestompe_") or fn in ("sestompe_live", "sestompe_previews"):
                    continue
                full = os.path.join(tmp_root, fn)
                if excl and os.path.abspath(full) == excl:
                    continue
                if os.path.isdir(full):
                    shutil.rmtree(full, ignore_errors=True)
                elif fn.startswith("sestompe_concat_") and fn.endswith(".txt"):
                    try:
                        os.remove(full)
                    except OSError:
                        pass
        except Exception:
            pass

    def get_enabled_destinations(self):
        with self._cfg_lock:
            c = self.config
            dests = []
            tg = c["telegram"]
            if tg.get("enabled") and tg.get("bot_token") and tg.get("chat_id"):
                dests.append("telegram")
            gd = c["gdrive"]
            if gd.get("enabled") and gd.get("client_id") and gd.get("client_secret") and gd.get("refresh_token"):
                dests.append("gdrive")
            s3 = c["s3"]
            if s3.get("enabled") and s3.get("bucket") and s3.get("access_key") and s3.get("secret_key"):
                dests.append("s3")
            return dests

    # ------------------------------------------------------------------
    # Lifecycle & Enqueueing
    # ------------------------------------------------------------------
    def start(self):
        with self._start_lock:
            if self._started:
                return
            self._started = True
            self._cleanup_stale_tmp_dirs()
            t_work = threading.Thread(target=self._worker_loop, daemon=True, name="sestompe-backup-worker")
            t_scan = threading.Thread(target=self._scanner_loop, daemon=True, name="sestompe-backup-scanner")
            t_work.start()
            t_scan.start()

    def trigger_scan_now(self):
        self.start()
        dests = self.get_enabled_destinations()
        if not dests:
            return {"ok": False, "error": "En az 1 bulut hedefi (Telegram, Google Drive veya S3) aktif edilmeli."}
        threading.Thread(
            target=self._run_scan_once,
            kwargs={"respect_auto_flag": False},
            daemon=True,
        ).start()
        return {"ok": True, "message": "Tarama başlatıldı."}

    def get_status(self):
        with self._queue_lock:
            active = dict(self.active_job) if self.active_job else None
            q_copy = [dict(x) for x in self.queue]
            recent = list(self.recent_jobs)

        with self._ledger_lock:
            ledger_count = sum(
                1
                for v in self.ledger.values()
                if any(isinstance(dv, dict) and dv.get("ok") for dv in (v.get("destinations") or {}).values())
            )
            ledger_summary = {
                doc_id: (entry.get("destinations") or {})
                for doc_id, entry in self.ledger.items()
            }

        cfg = self.get_public_config()
        interval_sec = int(cfg["scan_interval_minutes"]) * 60
        next_in = 0
        if cfg["enabled"] and self._last_scan_at > 0:
            next_in = max(0, int((self._last_scan_at + interval_sec) - time.time()))
        used_bytes = self._get_monthly_uploaded_bytes()

        return {
            "ok": True,
            "config": cfg,
            "enabledDestinations": self.get_enabled_destinations(),
            "activeJob": active,
            "queue": q_copy,
            "recentJobs": recent,
            "ledgerCount": ledger_count,
            "ledgerSummary": ledger_summary,
            "monthlyUploadedBytes": used_bytes,
            "monthlyUploadedGB": round(used_bytes / (1024 ** 3), 2),
            "monthlyCapGB": int(cfg.get("monthly_bandwidth_cap_gb") or 0),
            "logs": list(self.logs)[:60],
            "lastScanAt": datetime.fromtimestamp(self._last_scan_at, timezone.utc).isoformat().replace("+00:00", "Z")
            if self._last_scan_at
            else None,
            "nextScanInSec": next_in,
        }

    def get_ledger_list(self):
        with self._ledger_lock:
            items = list(self.ledger.values())
        items.sort(key=lambda x: x.get("updatedAt") or x.get("createdAt") or "", reverse=True)
        return items

    def delete_ledger_entry(self, doc_id):
        with self._ledger_lock:
            existed = doc_id in self.ledger
            self.ledger.pop(doc_id, None)
            if existed:
                self._save_ledger()
        return {"ok": True, "removed": existed}

    def cleanup_failed_ledger(self):
        removed = 0
        with self._ledger_lock:
            to_remove = []
            for doc_id, entry in self.ledger.items():
                dests = (entry or {}).get("destinations") or {}
                if dests and not any(isinstance(v, dict) and v.get("ok") for v in dests.values()):
                    to_remove.append(doc_id)
            for doc_id in to_remove:
                self.ledger.pop(doc_id, None)
                removed += 1
            if removed > 0:
                self._save_ledger()
        if removed > 0:
            self.log("info", f"Hatalı yedekleme geçmişi temizlendi ({removed} kayıt).")
        return {"ok": True, "removed": removed}

    def _missing_destinations_for(self, doc_id, candidate_dests, force=False):
        if force:
            return list(candidate_dests)
        with self._ledger_lock:
            entry = self.ledger.get(doc_id) or {}
            dest_map = entry.get("destinations") or {}
        return [d for d in candidate_dests if not (dest_map.get(d) or {}).get("ok")]

    def is_fully_backed_up(self, doc_id):
        dests = self.get_enabled_destinations()
        if not dests or not doc_id:
            return False
        return len(self._missing_destinations_for(doc_id, dests, force=False)) == 0

    def enqueue_recording(self, rec_dict, force=False, target_destinations=None):
        self.start()
        if not isinstance(rec_dict, dict) or not rec_dict.get("documentId"):
            return {"ok": False, "queued": False, "error": "Geçersiz kayıt bilgisi"}

        doc_id = str(rec_dict["documentId"]).strip()
        is_direct = doc_id.startswith("direct_") or (rec_dict.get("source") == "direct")
        if is_direct:
            mp4_path, thumb_path = (None, None)
            if self.resolve_local_file_fn:
                try:
                    mp4_path, thumb_path = self.resolve_local_file_fn(doc_id)
                except Exception:
                    mp4_path, thumb_path = (None, None)
            if mp4_path and os.path.exists(mp4_path):
                return self.enqueue_local_file(mp4_path, rec_dict, thumb_path=thumb_path, delete_after_upload=False)
            return {"ok": True, "queued": False, "reason": "local_file_missing"}
        dests = target_destinations or self.get_enabled_destinations()
        if not dests:
            return {
                "ok": False,
                "queued": False,
                "error": "Hiçbir yedekleme hedefi aktif değil. Önce Telegram, Google Drive veya S3 ayarlarını açın.",
            }

        missing = self._missing_destinations_for(doc_id, dests, force=force)
        if not missing:
            return {"ok": True, "queued": False, "reason": "already_backed_up"}

        f = rec_dict.get("follower") or {}
        username = (rec_dict.get("username") or f.get("username") or "unknown").strip().lstrip("@")
        platform = (rec_dict.get("platform") or f.get("type") or "tiktok").strip().lower()

        with self._queue_cond:
            if self.active_job and self.active_job.get("documentId") == doc_id:
                return {"ok": True, "queued": False, "reason": "already_running"}
            if any(q.get("documentId") == doc_id for q in self.queue):
                return {"ok": True, "queued": False, "reason": "already_queued"}

            job = {
                "jobId": uuid.uuid4().hex[:10],
                "documentId": doc_id,
                "username": username,
                "platform": platform,
                "createdAt": rec_dict.get("createdAt") or "",
                "duration": float(rec_dict.get("totalDuration") or 0),
                "width": int(rec_dict.get("width") or 0),
                "height": int(rec_dict.get("height") or 0),
                "totalSizeBytes": int(rec_dict.get("totalSizeBytes") or 0),
                "previewUrl": rec_dict.get("previewUrl") or "",
                "posterUrl": rec_dict.get("posterUrl") or "",
                "destinations": missing,
                "stage": "queued",
                "percent": 0,
                "detail": "Kuyrukta bekliyor",
                "queuedAt": _now_iso(),
                "cancelRequested": False,
            }
            self.queue.append(job)
            self._queue_cond.notify_all()

        self.log("info", f"Kuyruğa eklendi: @{username} ({platform}) · {doc_id} -> {', '.join(missing)}")
        return {"ok": True, "queued": True, "jobId": job["jobId"], "destinations": missing}

    def enqueue_local_file(self, local_mp4_path, metadata, thumb_path=None, delete_after_upload=False, priority=True):
        """Queue an already-captured local MP4 file directly for permanent Telegram/GDrive/S3 upload."""
        self.start()
        if not local_mp4_path or not os.path.exists(local_mp4_path):
            return {"ok": False, "queued": False, "error": "Yerel video dosyası bulunamadı."}

        doc_id = (metadata.get("documentId") or "").strip()
        if not doc_id:
            return {"ok": False, "queued": False, "error": "documentId eksik"}

        dests = self.get_enabled_destinations()
        if not dests:
            return {
                "ok": False,
                "queued": False,
                "error": "Önce en az 1 yedekleme hedefini (Telegram / Google Drive / S3) aktif edin.",
            }

        missing = self._missing_destinations_for(doc_id, dests, force=False)
        if not missing:
            return {"ok": True, "queued": False, "reason": "already_backed_up"}

        f_obj = metadata.get("follower") if isinstance(metadata.get("follower"), dict) else {}
        username = (metadata.get("username") or f_obj.get("username") or "stream").strip().lstrip("@")
        platform = (metadata.get("platform") or f_obj.get("type") or "tiktok").strip().lower()

        with self._queue_cond:
            if self.active_job and self.active_job.get("documentId") == doc_id:
                return {"ok": True, "queued": False, "reason": "already_running"}
            if any(q.get("documentId") == doc_id for q in self.queue):
                return {"ok": True, "queued": False, "reason": "already_queued"}

            job = {
                "jobId": uuid.uuid4().hex[:10],
                "documentId": doc_id,
                "username": username,
                "platform": platform,
                "createdAt": metadata.get("createdAt") or "",
                "duration": float(metadata.get("duration") or metadata.get("totalDuration") or 0),
                "width": int(metadata.get("width") or 0),
                "height": int(metadata.get("height") or 0),
                "totalSizeBytes": int(metadata.get("sizeBytes") or os.path.getsize(local_mp4_path)),
                "previewUrl": "",
                "posterUrl": "",
                "localFilePath": local_mp4_path,
                "localThumbPath": thumb_path or "",
                "deleteLocalAfterUpload": bool(delete_after_upload),
                "destinations": missing,
                "stage": "queued",
                "percent": 0,
                "detail": "Kesin kayıt buluta aktarım kuyruğunda",
                "queuedAt": _now_iso(),
                "cancelRequested": False,
            }
            if priority:
                self.queue.insert(0, job)
            else:
                self.queue.append(job)
            self._queue_cond.notify_all()

        self.log("info", f"Kesin kayıt bulut kuyruğuna eklendi: @{username} ({platform}) · {doc_id} -> {', '.join(missing)}")
        return {"ok": True, "queued": True, "jobId": job["jobId"], "destinations": missing}

    def enqueue_creator_backfill(self, platform, username, max_pages=15):
        self.start()
        dests = self.get_enabled_destinations()
        if not dests:
            return {"ok": False, "error": "Önce en az 1 yedekleme hedefini (Telegram / Google Drive / S3) aktif edin."}

        clean_user = (username or "").strip().lstrip("@")
        plat = (platform or "tiktok").strip().lower()
        min_dur = int(self.config.get("min_duration_sec") or 0)

        queued_count = 0
        skipped_count = 0
        page = 1
        waves = 0
        while waves < max_pages:
            waves += 1
            res = self.fetch_profile_fn(platform=plat, username=clean_user, sort="createdAt:desc", page=page, batch_pages=3)
            items = res.get("items") or []
            if not items:
                break
            for it in items:
                if it.get("isLive"):
                    skipped_count += 1
                    continue
                if float(it.get("totalDuration") or 0) < min_dur:
                    skipped_count += 1
                    continue
                enq = self.enqueue_recording(it, force=False, target_destinations=dests)
                if enq.get("queued"):
                    queued_count += 1
                else:
                    skipped_count += 1
            if not res.get("hasMore"):
                break
            page = res.get("nextPage") or (page + 3)

        self.log("info", f"Toplu arşiv taraması (@{clean_user}): {queued_count} yeni video kuyruğa eklendi, {skipped_count} atlandı.")
        return {"ok": True, "queuedCount": queued_count, "skippedCount": skipped_count}

    def cancel_job(self, job_id):
        with self._queue_lock:
            for idx, q in enumerate(self.queue):
                if q["jobId"] == job_id:
                    self.queue.pop(idx)
                    return {"ok": True, "cancelled": True}
            if self.active_job and self.active_job["jobId"] == job_id:
                self.active_job["cancelRequested"] = True
                self.active_job["detail"] = "İptal ediliyor..."
                return {"ok": True, "cancelling": True}
        return {"ok": False, "error": "İş bulunamadı"}

    # ------------------------------------------------------------------
    # Scanner & Worker Loops
    # ------------------------------------------------------------------
    def _scanner_loop(self):
        time.sleep(8)
        if self.config.get("enabled"):
            try:
                self._run_scan_once(respect_auto_flag=True)
            except Exception as e:
                self.log("error", f"Başlangıç tarama hatası: {e}")
        while True:
            interval = max(60, int(self.config.get("scan_interval_minutes") or 3) * 60)
            self._scan_event.wait(timeout=interval)
            self._scan_event.clear()
            if not self.config.get("enabled"):
                continue
            try:
                self._run_scan_once(respect_auto_flag=True)
            except Exception as e:
                self.log("error", f"Tarama döngüsü hatası: {e}")

    def _run_scan_once(self, respect_auto_flag=True):
        if respect_auto_flag and not self.config.get("enabled"):
            return
        dests = self.get_enabled_destinations()
        if not dests:
            return

        self._last_scan_at = time.time()
        tracked = self.load_tracked_fn() or []
        if not tracked:
            return

        auto_backfill = bool(self.config.get("auto_backfill_existing"))
        min_dur = int(self.config.get("min_duration_sec") or 0)
        backfill_hours = max(1, int(self.config.get("backfill_hours") or 12))
        max_new_per_scan = max(1, int(self.config.get("max_new_per_scan") or 3))
        cutoff_dt = datetime.now(timezone.utc) - timedelta(hours=backfill_hours)
        new_queued = 0
        scanned_creators = 0

        # Always enqueue any completed local/cloud FFmpeg recordings missing any destination with priority
        if self.list_local_recordings_fn:
            try:
                for mp4_path, entry, thumb_path in (self.list_local_recordings_fn() or []):
                    enq = self.enqueue_local_file(mp4_path, entry, thumb_path=thumb_path, delete_after_upload=False, priority=True)
                    if enq.get("queued"):
                        new_queued += 1
            except Exception as e:
                self.log("warn", f"Yerel kayıt yedek tarama uyarısı: {e}")

        if auto_backfill:
            if respect_auto_flag and self._is_monthly_cap_reached():
                now_ts = time.time()
                if (now_ts - self._last_cap_warn_at) > 3600:
                    self._last_cap_warn_at = now_ts
                    used_gb = self._get_monthly_uploaded_bytes() / (1024 ** 3)
                    cap_gb = int(self.config.get("monthly_bandwidth_cap_gb") or 0)
                    self.log(
                        "warn",
                        f"Aylık kota koruma limiti doldu ({used_gb:.2f} GB / {cap_gb} GB). Kota taşmasını önlemek için otomatik arşiv taraması duraklatıldı.",
                    )
            else:
                candidates = []
                for creator in tracked:
                    if creator.get("autoRecord") is False:
                        continue
                    username = (creator.get("username") or "").strip().lstrip("@")
                    plat = (creator.get("platform") or "tiktok").strip().lower()
                    if not username:
                        continue
                    scanned_creators += 1
                    try:
                        res = self.fetch_profile_fn(platform=plat, username=username, sort="createdAt:desc", page=1, batch_pages=1)
                        items = res.get("items") or []
                        for it in items:
                            if self.config.get("only_finished", True) and it.get("isLive"):
                                continue
                            if float(it.get("totalDuration") or 0) < min_dur:
                                continue
                            cdt = _parse_iso(it.get("createdAt"))
                            if cdt and cdt < cutoff_dt:
                                continue
                            did = str(it.get("documentId") or "").strip()
                            if not did or not self._missing_destinations_for(did, dests, force=False):
                                continue
                            candidates.append(it)
                    except Exception as e:
                        self.log("warn", f"Yayıncı tarama uyarısı (@{username}): {e}")

                candidates.sort(key=lambda x: str(x.get("createdAt") or ""), reverse=True)
                queued_cloud = 0
                for it in candidates:
                    if queued_cloud >= max_new_per_scan:
                        break
                    enq = self.enqueue_recording(it, force=False, target_destinations=dests)
                    if enq.get("queued"):
                        queued_cloud += 1
                        new_queued += 1

        if new_queued > 0:
            self.log("info", f"Otomatik tarama tamamlandı ({scanned_creators} yayıncı): {new_queued} yeni yayın yedekleme kuyruğuna alındı.")
        elif not respect_auto_flag or not self.logs:
            mode_note = f"Bulut arşiv oto-tarama aktif ({backfill_hours}sa)" if auto_backfill else "Bulut arşiv oto-tarama kapalı"
            self.log("info", f"Tarama tamamlandı ({scanned_creators}/{len(tracked)} yayıncı · {mode_note}): yeni yayın bulunamadı.")

    def send_telegram_notice(self, html_text):
        with self._cfg_lock:
            tg = dict(self.config["telegram"])
        if not (tg.get("enabled") and tg.get("send_notifications", True) and tg.get("bot_token") and tg.get("chat_id")):
            return
        chat_cands = normalize_telegram_chat_candidates(tg.get("chat_id"))
        chat_id = chat_cands[0] if chat_cands else str(tg["chat_id"]).strip()
        try:
            requests.post(
                f"https://api.telegram.org/bot{tg['bot_token']}/sendMessage",
                json={"chat_id": chat_id, "text": html_text, "parse_mode": "HTML"},
                timeout=10,
            )
        except Exception:
            pass

    def _maybe_send_live_alert(self, username, platform):
        msg = (
            f"🔴 <b>CANLI YAYIN BAŞLADI</b>\n"
            f"Yayıncı: <b>@{username}</b> ({platform.upper()})\n"
            f"8 sn tarama ile otomatik FFmpeg canlı kaydı ve bulut aktarımı devrede."
        )
        self.send_telegram_notice(msg)

    def _requeue_retry(self, job):
        try:
            doc_id = job["documentId"]
            dests = self.get_enabled_destinations()
            if not dests or job.get("cancelRequested"):
                return
            missing = self._missing_destinations_for(doc_id, dests, force=False)
            if not missing:
                return
            with self._queue_cond:
                if (self.active_job and self.active_job.get("documentId") == doc_id) or any(
                    q.get("documentId") == doc_id for q in self.queue
                ):
                    return
                retry_job = dict(job)
                retry_job["destinations"] = missing
                retry_job["stage"] = "queued"
                retry_job["percent"] = 0
                retry_job["detail"] = f"Tekrar deneniyor (Deneme {int(job.get('attempts') or 1) + 1}/3)..."
                self.queue.append(retry_job)
                self._queue_cond.notify_all()
        except Exception:
            pass

    def _worker_loop(self):
        while True:
            with self._queue_cond:
                while not self.queue:
                    self._queue_cond.wait(timeout=5)
                job = self.queue.pop(0)
                job["startedAt"] = _now_iso()
                self.active_job = job

            try:
                self._process_job(job)
            except _RetryAfterError as re_err:
                job["stage"] = "waiting"
                job["detail"] = str(re_err)
                self.log(
                    "warn",
                    f"Yedekleme hız limiti beklemesinde ({re_err.delay_sec}sn sonra otomatik denenecek): @{job['username']} {job['documentId']}",
                )
                attempts = int(job.get("attempts") or 0)
                if not job.get("cancelRequested") and attempts < 6:
                    job["attempts"] = attempts + 1
                    threading.Timer(re_err.delay_sec, self._requeue_retry, args=(dict(job),)).start()
            except Exception as e:
                err_s = str(e)
                job["stage"] = "error"
                job["detail"] = err_s
                self.log("error", f"Yedekleme hatası (@{job['username']} {job['documentId']}): {err_s}")
                attempts = int(job.get("attempts") or 0) + 1
                job["attempts"] = attempts
                el = err_s.lower()
                is_large = (job.get("actualSizeBytes") or job.get("totalSizeBytes") or 0) > 200 * 1024 * 1024
                max_attempts = 2 if is_large else 3
                is_perm = any(
                    k in el
                    for k in (
                        "iptal",
                        "geçersiz",
                        "not found",
                        "not-found",
                        "403",
                        "404",
                        "410",
                        "/tmp",
                        "limitini",
                        "chat not found",
                        "yerel video dosyası bulunamadı",
                    )
                )
                if not is_perm and attempts < max_attempts and not job.get("cancelRequested"):
                    delay_s = 15 if attempts == 1 else 45
                    self.log("warn", f"Yedekleme {delay_s}sn sonra tekrar denenecek ({attempts}/{max_attempts}): @{job['username']} {job['documentId']}")
                    threading.Timer(delay_s, self._requeue_retry, args=(dict(job),)).start()
            finally:
                job["finishedAt"] = _now_iso()
                with self._queue_lock:
                    self.recent_jobs.appendleft(dict(job))
                    self.active_job = None

    def _update_job(self, job, stage=None, percent=None, detail=None):
        if stage is not None:
            job["stage"] = stage
        if percent is not None:
            job["percent"] = max(0, min(100, int(percent)))
        if detail is not None:
            job["detail"] = detail

    def _check_cancelled(self, job):
        if job.get("cancelRequested"):
            raise RuntimeError("Kullanıcı tarafından iptal edildi")

    # ------------------------------------------------------------------
    # Media Download, Lossless Merge & Split (Zero Temp Leak)
    # ------------------------------------------------------------------
    def _download_file(self, url, dst_path, job=None, base_pct=0, span_pct=100, label="İndiriliyor"):
        with requests.get(url, headers={"User-Agent": self.user_agent}, stream=True, timeout=(15, 180)) as r:
            r.raise_for_status()
            total = int(r.headers.get("Content-Length") or 0)
            if _TMP_CAP_BYTES > 0 and total > 0:
                used = self._tmp_used_bytes()
                hard_ceil = _TMP_CAP_BYTES + 140 * 1024 * 1024
                if (used + total) > hard_ceil:
                    raise RuntimeError(
                        f"Video boyutu ({_fmt_bytes(total)}) sunucu /tmp limitini aşıyor (kullanılan: {_fmt_bytes(used)})"
                    )
            done = 0
            last_tmp_chk = 0
            with open(dst_path, "wb") as f:
                for chunk in r.iter_content(chunk_size=512 * 1024):
                    if job:
                        self._check_cancelled(job)
                    if not chunk:
                        continue
                    f.write(chunk)
                    done += len(chunk)
                    if _TMP_CAP_BYTES > 0 and (done - last_tmp_chk) >= 16 * 1024 * 1024:
                        last_tmp_chk = done
                        used = self._tmp_used_bytes()
                        if used > (_TMP_CAP_BYTES + 140 * 1024 * 1024):
                            raise RuntimeError(
                                f"İndirme sırasında sunucu /tmp kotası koruma sınırına ulaştı ({_fmt_bytes(used)})"
                            )
                    if job and total > 0:
                        pct = base_pct + (done / total) * span_pct
                        self._update_job(job, percent=pct, detail=f"{label}: {_fmt_bytes(done)} / {_fmt_bytes(total)}")

    def _probe_duration(self, path, fallback=0.0):
        if self.ffprobe_bin and os.path.exists(self.ffprobe_bin):
            try:
                out = subprocess.check_output(
                    [
                        self.ffprobe_bin,
                        "-v",
                        "error",
                        "-show_entries",
                        "format=duration",
                        "-of",
                        "default=noprint_wrappers=1:nokey=1",
                        path,
                    ],
                    stderr=subprocess.DEVNULL,
                    timeout=20,
                ).decode("utf-8", errors="ignore").strip()
                val = float(out)
                if val > 0:
                    return val
            except Exception:
                pass
        return float(fallback or 0.0)

    def _bisect_if_oversized(self, seg_path, max_bytes, tmp_dir, depth=0):
        sz = os.path.getsize(seg_path)
        if sz <= max_bytes or depth >= 4:
            return [seg_path]

        dur = self._probe_duration(seg_path, 0)
        if dur <= 2.0 or not self.ffmpeg_bin or not os.path.exists(self.ffmpeg_bin):
            return [seg_path]

        half = dur / 2.0
        base = os.path.splitext(os.path.basename(seg_path))[0]
        p1 = os.path.join(tmp_dir, f"{base}_a{depth}.mp4")
        p2 = os.path.join(tmp_dir, f"{base}_b{depth}.mp4")

        for cmd_args in (
            ["-threads", "1", "-ss", "0", "-t", f"{half:.3f}", "-i", seg_path, "-c", "copy", "-reset_timestamps", "1", "-movflags", "+faststart", p1],
            ["-threads", "1", "-ss", f"{half:.3f}", "-i", seg_path, "-c", "copy", "-reset_timestamps", "1", "-movflags", "+faststart", p2],
        ):
            subprocess.run([self.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y"] + cmd_args, check=True)

        out = []
        for sub in (p1, p2):
            if os.path.exists(sub) and os.path.getsize(sub) > 0:
                out.extend(self._bisect_if_oversized(sub, max_bytes, tmp_dir, depth + 1))
        return out

    def _split_mp4_lossless(self, full_path, tmp_dir, max_bytes, duration_sec=0.0):
        """Losslessly segment an MP4 so every part strictly stays under max_bytes."""
        total_bytes = os.path.getsize(full_path)
        if total_bytes <= max_bytes:
            return [full_path]

        if not self.ffmpeg_bin or not os.path.exists(self.ffmpeg_bin):
            raise RuntimeError("Dosya bölme için FFmpeg bulunamadı")

        if _TMP_CAP_BYTES > 0:
            used_now = self._tmp_used_bytes()
            if (used_now + total_bytes) > (_TMP_CAP_BYTES + 180 * 1024 * 1024):
                raise RuntimeError(
                    f"Parça bölme işlemi /tmp limitini aşıyor ({_fmt_bytes(used_now)} + {_fmt_bytes(total_bytes)})"
                )

        dur = self._probe_duration(full_path, duration_sec)
        if dur <= 0:
            dur = max(60.0, total_bytes / (400 * 1024))

        target_bytes = int(max_bytes * 0.85)
        est_parts = max(2, math.ceil(total_bytes / target_bytes))
        seg_time = max(8, int(dur / est_parts))

        seg_pattern = os.path.join(tmp_dir, "tg_part_%03d.mp4")
        subprocess.run(
            [
                self.ffmpeg_bin,
                "-hide_banner",
                "-loglevel",
                "error",
                "-threads",
                "1",
                "-y",
                "-i",
                full_path,
                "-c",
                "copy",
                "-map",
                "0",
                "-f",
                "segment",
                "-segment_time",
                str(seg_time),
                "-reset_timestamps",
                "1",
                "-movflags",
                "+faststart",
                seg_pattern,
            ],
            check=True,
        )

        raw_parts = sorted(
            os.path.join(tmp_dir, fn)
            for fn in os.listdir(tmp_dir)
            if fn.startswith("tg_part_") and fn.endswith(".mp4")
        )
        if not raw_parts:
            raise RuntimeError("FFmpeg segmentleme çıktı üretmedi")

        safe_parts = []
        for sp in raw_parts:
            safe_parts.extend(self._bisect_if_oversized(sp, max_bytes, tmp_dir, depth=0))
        return safe_parts

    def _concat_parts_lossless(self, part_files, dst_mp4, tmp_dir):
        if len(part_files) == 1:
            os.replace(part_files[0], dst_mp4)
            return
        if not self.ffmpeg_bin or not os.path.exists(self.ffmpeg_bin):
            raise RuntimeError("Çoklu parçayı birleştirmek için FFmpeg bulunamadı")
        concat_txt = os.path.join(tmp_dir, f"concat_{uuid.uuid4().hex[:6]}.txt")
        with open(concat_txt, "w", encoding="utf-8") as cf:
            cf.write("ffconcat version 1.0\n")
            for pf in part_files:
                safe_p = pf.replace("\\", "/").replace("'", "'\\''")
                cf.write(f"file '{safe_p}'\n")
        try:
            subprocess.run(
                [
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
                    "-movflags",
                    "+faststart",
                    dst_mp4,
                ],
                check=True,
            )
        finally:
            try:
                if os.path.exists(concat_txt):
                    os.remove(concat_txt)
            except Exception:
                pass
        for pf in list(part_files):
            if os.path.abspath(pf) != os.path.abspath(dst_mp4) and os.path.exists(pf):
                try:
                    os.remove(pf)
                except Exception:
                    pass

    def _process_multipart_telegram_batches(self, job, urls, tmp_dir):
        """Stream multi-part archives to Telegram in <=520 MB batches so /tmp never nears Render's 2 GB cap."""
        doc_id = job["documentId"]
        username = job["username"]
        plat = job["platform"]

        thumb_path = None
        thumb_url = job.get("posterUrl") or job.get("previewUrl")
        if thumb_url and str(thumb_url).startswith("http"):
            try:
                tp = os.path.join(tmp_dir, "thumb.jpg")
                rt = requests.get(thumb_url, headers={"User-Agent": self.user_agent}, timeout=12)
                if rt.status_code == 200 and len(rt.content) > 512:
                    with open(tp, "wb") as tf:
                        tf.write(rt.content)
                    thumb_path = tp
            except Exception:
                pass

        batch_parts = []
        batch_bytes = 0
        batch_num = 0
        total_uploaded_bytes = 0
        all_msg_ids = []
        last_mode = "mtproto-2gb"
        n_urls = len(urls)
        max_batch_bytes = 520 * 1024 * 1024

        def _flush_batch():
            nonlocal batch_num, batch_bytes, total_uploaded_bytes, last_mode
            if not batch_parts:
                return
            batch_num += 1
            batch_file = os.path.join(tmp_dir, f"batch_{batch_num:03d}.mp4")
            try:
                if len(batch_parts) == 1:
                    os.replace(batch_parts[0], batch_file)
                    batch_parts.clear()
                else:
                    self._update_job(job, stage="merging", detail=f"Bölüm {batch_num} birleştiriliyor...")
                    self._concat_parts_lossless(batch_parts, batch_file, tmp_dir)
                    batch_parts.clear()

                b_size = os.path.getsize(batch_file) if os.path.exists(batch_file) else 0
                if b_size <= 0:
                    return
                total_uploaded_bytes += b_size
                b_job = dict(job)
                b_job["duration"] = self._probe_duration(batch_file, 0)
                base_p = min(92, 48 + int((batch_num - 1) * 8))
                res = self._upload_telegram(b_job, batch_file, thumb_path, tmp_dir, base_p, 10)
                last_mode = res.get("mode") or last_mode
                for mid in res.get("messageIds") or []:
                    all_msg_ids.append(mid)
                self._add_monthly_uploaded_bytes(b_size)
            finally:
                batch_bytes = 0
                for pf in list(batch_parts):
                    try:
                        if os.path.exists(pf):
                            os.remove(pf)
                    except Exception:
                        pass
                batch_parts.clear()
                try:
                    if os.path.exists(batch_file):
                        os.remove(batch_file)
                except Exception:
                    pass

        for idx, u in enumerate(urls):
            self._check_cancelled(job)
            pf = os.path.join(tmp_dir, f"src_part_{idx:03d}.mp4")
            per_span = 45.0 / max(1, n_urls)
            self._update_job(job, stage="downloading", detail=f"Parça {idx + 1}/{n_urls} indiriliyor...")
            self._download_file(
                u,
                pf,
                job=job,
                base_pct=5 + idx * per_span,
                span_pct=per_span,
                label=f"Parça {idx + 1}/{n_urls}",
            )
            batch_parts.append(pf)
            batch_bytes += os.path.getsize(pf) if os.path.exists(pf) else 0

            near_tmp_cap = _TMP_CAP_BYTES > 0 and self._tmp_used_bytes() >= 950 * 1024 * 1024
            if batch_bytes >= max_batch_bytes or near_tmp_cap or idx == (n_urls - 1):
                _flush_batch()

        if not all_msg_ids:
            raise RuntimeError("Telegram parça yüklemesi çıktı üretmedi")

        job["actualSizeBytes"] = total_uploaded_bytes
        final_res = {
            "ok": True,
            "mode": last_mode,
            "parts": len(all_msg_ids),
            "messageIds": all_msg_ids,
            "at": _now_iso(),
        }
        self._record_ledger_result(job, "telegram", final_res)
        self._update_job(job, stage="done", percent=100, detail=f"Kalıcı yedeklendi (telegram · {len(all_msg_ids)} parça)")
        self.log("info", f"Yedekleme tamamlandı: @{username} ({plat}) · {_fmt_bytes(total_uploaded_bytes)} ({len(all_msg_ids)} parça) -> telegram")
        if self.on_upload_complete_fn:
            try:
                self.on_upload_complete_fn(doc_id)
            except Exception:
                pass

    def _process_job(self, job):
        doc_id = job["documentId"]
        username = job["username"]
        plat = job["platform"]

        tmp_dir = tempfile.mkdtemp(prefix=f"sestompe_{doc_id}_")
        self._cleanup_stale_tmp_dirs(exclude_dir=tmp_dir)
        local_src = job.get("localFilePath") or ""
        if (not local_src or not os.path.exists(local_src)) and doc_id.startswith("direct_") and self.resolve_local_file_fn:
            try:
                resolved_mp4, resolved_th = self.resolve_local_file_fn(doc_id)
                if resolved_mp4 and os.path.exists(resolved_mp4):
                    local_src = resolved_mp4
                    job["localFilePath"] = resolved_mp4
                    if resolved_th and not job.get("localThumbPath"):
                        job["localThumbPath"] = resolved_th
            except Exception:
                pass
        is_local_mode = bool(local_src and os.path.exists(local_src))
        if not is_local_mode and doc_id.startswith("direct_"):
            self._update_job(job, stage="skipped", percent=100, detail="Yerel MP4 artık diskte değil (atlandı)")
            return
        try:
            dests = list(job.get("destinations") or [])
            if is_local_mode:
                full_path = local_src
                exact_dur = float(job.get("duration") or 0)
                if exact_dur <= 0:
                    exact_dur = self._probe_duration(full_path, 0)
                job["duration"] = exact_dur
                self._update_job(job, stage="uploading", percent=45, detail="Yerel kesin kayıt buluta yükleniyor...")
            else:
                self._update_job(job, stage="resolving", percent=2, detail="Akış bağlantıları çözülüyor...")
                info = self.resolve_stream_fn(doc_id)
                urls = info.get("partUrls") or []
                if not urls:
                    raise RuntimeError("Video akış URL'si alınamadı")

                exact_dur = float(info.get("exactDuration") or job.get("duration") or 0)
                job["duration"] = exact_dur

                est_bytes = int(job.get("totalSizeBytes") or 0)
                if dests == ["telegram"] and len(urls) > 1 and (len(urls) >= 3 or est_bytes > 520 * 1024 * 1024 or est_bytes == 0):
                    self._process_multipart_telegram_batches(job, urls, tmp_dir)
                    return

                full_path = os.path.join(tmp_dir, f"sestompe_{username}_{doc_id}.mp4")
                self._update_job(job, stage="downloading", percent=5, detail=f"İndiriliyor ({len(urls)} parça)...")

                if len(urls) == 1:
                    self._download_file(urls[0], full_path, job=job, base_pct=5, span_pct=40, label="Video indiriliyor")
                else:
                    part_files = []
                    per_span = 35.0 / len(urls)
                    for idx, u in enumerate(urls):
                        self._check_cancelled(job)
                        pf = os.path.join(tmp_dir, f"src_part_{idx:03d}.mp4")
                        self._download_file(
                            u,
                            pf,
                            job=job,
                            base_pct=5 + idx * per_span,
                            span_pct=per_span,
                            label=f"Parça {idx + 1}/{len(urls)}",
                        )
                        part_files.append(pf)

                    self._check_cancelled(job)
                    self._update_job(job, stage="merging", percent=42, detail="Parçalar kayıpsız birleştiriliyor...")
                    self._concat_parts_lossless(part_files, full_path, tmp_dir)

            if not os.path.exists(full_path) or os.path.getsize(full_path) == 0:
                raise RuntimeError("Video dosyası boş")

            file_size = os.path.getsize(full_path)
            job["actualSizeBytes"] = file_size

            # Best-effort thumbnail for Telegram preview (local thumb or remote URL)
            thumb_path = None
            local_thumb = job.get("localThumbPath") or ""
            thumb_url = job.get("posterUrl") or job.get("previewUrl")
            if local_thumb and os.path.exists(local_thumb) and os.path.getsize(local_thumb) > 512:
                thumb_path = local_thumb
            elif thumb_url and str(thumb_url).startswith("http"):
                try:
                    tp = os.path.join(tmp_dir, "thumb.jpg")
                    rt = requests.get(thumb_url, headers={"User-Agent": self.user_agent}, timeout=12)
                    if rt.status_code == 200 and len(rt.content) > 512:
                        with open(tp, "wb") as tf:
                            tf.write(rt.content)
                        thumb_path = tp
                except Exception:
                    pass

            # Upload to each target destination
            dest_results = {}
            per_dest_span = 50.0 / max(1, len(dests))
            retry_after_sec = 0

            for d_idx, dest in enumerate(dests):
                self._check_cancelled(job)
                base_p = 48 + d_idx * per_dest_span
                try:
                    if dest == "telegram":
                        res = self._upload_telegram(job, full_path, thumb_path, tmp_dir, base_p, per_dest_span)
                    elif dest == "gdrive":
                        res = self._upload_gdrive(job, full_path, base_p, per_dest_span)
                    elif dest == "s3":
                        res = self._upload_s3(job, full_path, base_p, per_dest_span)
                    else:
                        res = {"ok": False, "error": f"Bilinmeyen hedef: {dest}"}
                except Exception as de:
                    if isinstance(de, _RetryAfterError):
                        retry_after_sec = max(retry_after_sec, de.delay_sec)
                        res = {"ok": False, "error": str(de), "at": _now_iso()}
                        self.log("warn", f"{dest} hız limiti bekliyor (@{username} {doc_id}): {de}")
                    else:
                        res = {"ok": False, "error": str(de), "at": _now_iso()}
                        self.log("error", f"{dest} yükleme hatası (@{username} {doc_id}): {de}")

                if isinstance(res, dict) and res.get("ok"):
                    self._add_monthly_uploaded_bytes(file_size)
                dest_results[dest] = res
                self._record_ledger_result(job, dest, res)

            ok_count = sum(1 for v in dest_results.values() if v.get("ok"))
            if ok_count == len(dests):
                self._update_job(job, stage="done", percent=100, detail=f"Kalıcı yedeklendi ({', '.join(dests)})")
                self.log("info", f"Yedekleme tamamlandı: @{username} ({plat}) · {_fmt_bytes(file_size)} -> {', '.join(dests)}")
                if is_local_mode and job.get("deleteLocalAfterUpload"):
                    try:
                        os.remove(local_src)
                        self.log("info", f"Bulut yüklemesi sonrası yerel kopya silindi (0 MB): {os.path.basename(local_src)}")
                    except Exception:
                        pass
                if self.on_upload_complete_fn:
                    try:
                        self.on_upload_complete_fn(doc_id)
                    except Exception:
                        pass
            elif ok_count > 0:
                self._update_job(job, stage="partial", percent=100, detail="Kısmi yedekleme tamamlandı")
            else:
                first_err = next((v.get("error") for v in dest_results.values() if v.get("error")), "Yükleme başarısız")
                if retry_after_sec > 0:
                    raise _RetryAfterError(first_err, retry_after_sec)
                raise RuntimeError(first_err)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            gc.collect()

    def _record_ledger_result(self, job, dest, res):
        doc_id = job["documentId"]
        with self._ledger_lock:
            entry = self.ledger.get(doc_id) or {
                "documentId": doc_id,
                "username": job["username"],
                "platform": job["platform"],
                "createdAt": job.get("createdAt") or "",
                "duration": job.get("duration") or 0,
                "sizeBytes": job.get("actualSizeBytes") or job.get("totalSizeBytes") or 0,
                "destinations": {},
            }
            entry["sizeBytes"] = job.get("actualSizeBytes") or entry.get("sizeBytes") or 0
            entry["duration"] = job.get("duration") or entry.get("duration") or 0
            entry["updatedAt"] = _now_iso()
            entry["destinations"][dest] = res
            self.ledger[doc_id] = entry
            self._save_ledger()

    # ------------------------------------------------------------------
    # Destination 1: Telegram (MTProto 2 GB or Bot API 47 MB Auto-Split)
    # ------------------------------------------------------------------
    def _build_caption(self, job, file_size, part_idx=None, total_parts=1):
        date_str = (job.get("createdAt") or "-")[:16].replace("T", " ")
        part_line = f" | Bölüm {part_idx}/{total_parts}" if total_parts > 1 else ""
        return (
            f"@{job['username']} · {job['platform'].upper()}{part_line}\n"
            f"Tarih: {date_str}\n"
            f"Süre: {_fmt_dur(job.get('duration'))} · Boyut: {_fmt_bytes(file_size)}\n"
            f"ID: {job['documentId']}"
        )

    def _mtproto_session_path(self, bot_token, api_id):
        sig = hashlib.sha256(f"{api_id}:{bot_token}".encode("utf-8")).hexdigest()[:12]
        return os.path.join(self.data_dir, f"telethon_bot_{sig}")

    @staticmethod
    def _extract_floodwait_seconds(err):
        sec = getattr(err, "seconds", None)
        if isinstance(sec, (int, float)) and sec > 0:
            return int(math.ceil(sec))
        m = re.search(r"wait of (\d+) seconds", str(err or ""), re.I)
        if m:
            return int(m.group(1))
        return 0

    def _upload_telegram_bot_api(self, job, bot_token, chat_id_raw, full_path, thumb_path, tmp_dir, base_pct, span_pct):
        # Clean up any prior split temp files before Bot API chunking (<= 47 MB)
        for fn in os.listdir(tmp_dir):
            if fn.startswith("tg_part_") and fn.endswith(".mp4"):
                cand = os.path.join(tmp_dir, fn)
                if os.path.abspath(cand) != os.path.abspath(full_path):
                    try:
                        os.remove(cand)
                    except Exception:
                        pass

        # Standard Bot API: max 50 MB -> split safely at 47 MB
        self._update_job(job, stage="uploading_telegram", percent=base_pct, detail="Telegram (Bot API) hazırlanıyor...")
        max_part = 47 * 1024 * 1024
        parts = self._split_mp4_lossless(full_path, tmp_dir, max_part, job.get("duration") or 0)
        msg_ids = []
        n = len(parts)
        for idx, part_path in enumerate(parts, start=1):
            self._check_cancelled(job)
            p_pct = base_pct + ((idx - 1) / n) * span_pct
            self._update_job(job, stage="uploading_telegram", percent=p_pct, detail=f"Telegram yükleniyor ({idx}/{n})...")
            caption = self._build_caption(job, os.path.getsize(part_path), idx, n)
            p_dur = int(round(self._probe_duration(part_path, (job.get("duration") or 0) / n)))

            for retry in range(4):
                files_payload = {"video": (os.path.basename(part_path), open(part_path, "rb"), "video/mp4")}
                thumb_fh = None
                if thumb_path and os.path.exists(thumb_path):
                    thumb_fh = open(thumb_path, "rb")
                    files_payload["thumbnail"] = ("thumb.jpg", thumb_fh, "image/jpeg")
                try:
                    data = {
                        "chat_id": chat_id_raw,
                        "caption": caption,
                        "supports_streaming": "true",
                    }
                    if p_dur > 0:
                        data["duration"] = str(p_dur)
                    if job.get("width") and job.get("height"):
                        data["width"] = str(job["width"])
                        data["height"] = str(job["height"])

                    r = requests.post(
                        f"https://api.telegram.org/bot{bot_token}/sendVideo",
                        data=data,
                        files=files_payload,
                        timeout=(20, 300),
                    )
                finally:
                    files_payload["video"][1].close()
                    if thumb_fh:
                        thumb_fh.close()

                if r.status_code == 429:
                    wait_s = int((r.json().get("parameters") or {}).get("retry_after") or 5) + 1
                    time.sleep(min(wait_s, 30))
                    continue
                rj = r.json()
                if not r.ok or not rj.get("ok"):
                    raise RuntimeError(f"Telegram Bot API hatası: {rj.get('description') or r.status_code}")
                msg_ids.append(rj["result"]["message_id"])
                break

            # Purge split chunk immediately so TB-scale videos never pile up disk usage
            if os.path.abspath(part_path) != os.path.abspath(full_path) and os.path.exists(part_path):
                try:
                    os.remove(part_path)
                except Exception:
                    pass

        return {
            "ok": True,
            "mode": "bot-api-split" if n > 1 else "bot-api",
            "parts": n,
            "messageIds": msg_ids,
            "at": _now_iso(),
        }

    def _upload_telegram(self, job, full_path, thumb_path, tmp_dir, base_pct, span_pct):
        with self._cfg_lock:
            tg = dict(self.config["telegram"])
        bot_token = tg.get("bot_token", "")
        chat_id_raw = str(tg.get("chat_id", "")).strip()
        cands = normalize_telegram_chat_candidates(chat_id_raw)
        if cands:
            chat_id_raw = cands[0]
        api_id = str(tg.get("api_id", "")).strip()
        api_hash = str(tg.get("api_hash", "")).strip()

        if not bot_token or not chat_id_raw:
            raise RuntimeError("Telegram Bot Token ve Chat ID gerekli")

        use_mtproto = bool(HAS_TELETHON and api_id.isdigit() and api_hash)
        file_size = os.path.getsize(full_path)
        BOT_API_SINGLE_LIMIT = 47 * 1024 * 1024

        if file_size <= BOT_API_SINGLE_LIMIT or not use_mtproto:
            return self._upload_telegram_bot_api(
                job, bot_token, chat_id_raw, full_path, thumb_path, tmp_dir, base_pct, span_pct
            )

        if time.time() < self._mtproto_cooldown_until:
            rem = int(math.ceil(self._mtproto_cooldown_until - time.time()))
            if rem <= 2400:
                raise _RetryAfterError(
                    f"Telegram 2GB oturum bekleme süresi aktif ({rem}sn sonra tek parça yüklenecek)",
                    delay_sec=rem + 5,
                )
            self.log(
                "warn",
                f"Telegram 2GB bekleme süresi uzun ({rem}sn); Bot API 47 MB parça yoluna geçiliyor.",
            )
            return self._upload_telegram_bot_api(
                job, bot_token, chat_id_raw, full_path, thumb_path, tmp_dir, base_pct, span_pct
            )

        self._update_job(job, stage="uploading_telegram", percent=base_pct, detail="Telegram (2 GB Turbo) hazırlanıyor...")
        max_part = 1950 * 1024 * 1024
        parts = self._split_mp4_lossless(full_path, tmp_dir, max_part, job.get("duration") or 0)
        try:
            return self._upload_telegram_mtproto(
                job, tg, parts, thumb_path, file_size, base_pct, span_pct, full_path=full_path
            )
        except Exception as mt_err:
            if "iptal" in str(mt_err).lower() or job.get("cancelRequested"):
                raise
            fw_sec = self._extract_floodwait_seconds(mt_err)
            if fw_sec > 0:
                self._mtproto_cooldown_until = time.time() + fw_sec + 5
                if fw_sec <= 2400:
                    raise _RetryAfterError(
                        f"Telegram 2GB oturum hız limiti ({fw_sec}sn); süre dolunca tek parça yüklenecek",
                        delay_sec=fw_sec + 5,
                    )
            self.log("warn", f"Telegram MTProto hatası ({mt_err}); Bot API yedek yoluna geçiliyor...")
            return self._upload_telegram_bot_api(
                job, bot_token, chat_id_raw, full_path, thumb_path, tmp_dir, base_pct, span_pct
            )

    def _ensure_tg_loop(self):
        if not HAS_TELETHON:
            raise RuntimeError("Telethon kurulu değil.")
        with self._tg_loop_lock:
            if self._tg_loop is not None and self._tg_thread is not None and self._tg_thread.is_alive():
                return self._tg_loop
            ready = threading.Event()
            holder = {}

            def _loop_runner():
                lp = asyncio.new_event_loop()
                asyncio.set_event_loop(lp)
                holder["loop"] = lp
                holder["lock"] = asyncio.Lock()
                ready.set()
                lp.run_forever()

            t = threading.Thread(target=_loop_runner, daemon=True, name="sestompe-telethon-loop")
            t.start()
            ready.wait()
            self._tg_loop = holder["loop"]
            self._tg_async_lock = holder["lock"]
            self._tg_thread = t
            return self._tg_loop

    def _run_tg_coro(self, coro, timeout=None):
        lp = self._ensure_tg_loop()
        fut = asyncio.run_coroutine_threadsafe(coro, lp)
        return fut.result(timeout=timeout)

    async def _get_tg_client_async(self, tg_cfg):
        bot_token = str(tg_cfg.get("bot_token") or "").strip()
        api_id = int(tg_cfg["api_id"])
        api_hash = str(tg_cfg.get("api_hash") or "").strip()
        session_path = self._mtproto_session_path(bot_token, api_id)
        key = (session_path, api_id, api_hash, bot_token)

        async with self._tg_async_lock:
            if self._tg_client is not None and self._tg_client_key != key:
                try:
                    await self._tg_client.disconnect()
                except Exception:
                    pass
                self._tg_client = None
                self._tg_client_key = None

            if self._tg_client is None:
                client = TelegramClient(session_path, api_id, api_hash)
                await client.connect()
                if not await client.is_user_authorized():
                    await client.start(bot_token=bot_token)
                self._tg_client = client
                self._tg_client_key = key
            else:
                if not self._tg_client.is_connected():
                    await self._tg_client.connect()
                if not await self._tg_client.is_user_authorized():
                    await self._tg_client.start(bot_token=bot_token)
            return self._tg_client

    async def _resolve_tg_entity_async(self, client, raw_chat_id):
        raw_cands = normalize_telegram_chat_candidates(raw_chat_id)
        chat_raw = raw_cands[0] if raw_cands else str(raw_chat_id or "").strip()
        target = int(chat_raw) if re.match(r"^-?\d+$", chat_raw) else chat_raw
        try:
            entity = await client.get_input_entity(target)
        except Exception:
            entity = await client.get_entity(target)
        return chat_raw, entity

    def _get_telegram_ledger_record(self, doc_id):
        if not doc_id:
            return None, []
        with self._ledger_lock:
            entry = self.ledger.get(doc_id)
            if not entry and not str(doc_id).startswith("direct_"):
                entry = self.ledger.get(f"direct_{doc_id}")
        tg_dest = ((entry or {}).get("destinations") or {}).get("telegram")
        if not isinstance(tg_dest, dict):
            return None, []
        msg_ids = []
        for x in tg_dest.get("messageIds") or []:
            try:
                xi = int(x)
                if xi > 0:
                    msg_ids.append(xi)
            except Exception:
                pass
        return tg_dest, msg_ids

    def can_stream_from_telegram(self, doc_id):
        if not HAS_TELETHON:
            return False
        with self._cfg_lock:
            tg = dict(self.config.get("telegram") or {})
        if not (
            tg.get("bot_token")
            and tg.get("chat_id")
            and str(tg.get("api_id", "")).isdigit()
            and tg.get("api_hash")
        ):
            return False
        tg_dest, msg_ids = self._get_telegram_ledger_record(doc_id)
        return bool(tg_dest and tg_dest.get("ok") and msg_ids)

    async def _fetch_tg_meta_async(self, tg_cfg, msg_id, force_refresh=False):
        raw_cands = normalize_telegram_chat_candidates(tg_cfg.get("chat_id"))
        chat_hint = raw_cands[0] if raw_cands else str(tg_cfg.get("chat_id") or "").strip()
        cache_key = (chat_hint, int(msg_id))
        now = time.time()
        if not force_refresh:
            with self._tg_media_cache_lock:
                cached = self._tg_media_cache.get(cache_key)
                if cached and (now - float(cached.get("ts") or 0) < 1500):
                    return dict(cached)

        client = await self._get_tg_client_async(tg_cfg)
        chat_raw, entity = await self._resolve_tg_entity_async(client, tg_cfg.get("chat_id"))
        msg = await client.get_messages(entity, ids=int(msg_id))
        if isinstance(msg, list):
            msg = msg[0] if msg else None
        if not msg or not (getattr(msg, "media", None) or getattr(msg, "document", None)):
            return None

        media = getattr(msg, "document", None) or getattr(msg, "media", None) or msg
        file_obj = getattr(msg, "file", None)
        size = int(getattr(file_obj, "size", 0) or 0)
        mime = getattr(file_obj, "mime_type", None) or "video/mp4"
        if size <= 0:
            doc_obj = getattr(msg, "document", None)
            size = int(getattr(doc_obj, "size", 0) or 0)
            if getattr(doc_obj, "mime_type", None):
                mime = doc_obj.mime_type
        if size <= 0:
            return None

        meta = {
            "msg_id": int(msg_id),
            "media": media,
            "size": size,
            "mime": mime,
            "chat_raw": chat_raw,
            "ts": now,
        }
        with self._tg_media_cache_lock:
            self._tg_media_cache[(chat_hint, int(msg_id))] = meta
            self._tg_media_cache[(chat_raw, int(msg_id))] = meta
            if len(self._tg_media_cache) > 250:
                oldest = sorted(self._tg_media_cache.items(), key=lambda kv: kv[1].get("ts", 0))[:60]
                for ok_key, _ in oldest:
                    self._tg_media_cache.pop(ok_key, None)
        return dict(meta)

    def get_telegram_stream_meta(self, doc_id, force_refresh=False):
        if not self.can_stream_from_telegram(doc_id):
            return None
        _, msg_ids = self._get_telegram_ledger_record(doc_id)
        if not msg_ids:
            return None
        if len(msg_ids) > 1:
            return {"parts": len(msg_ids), "msg_ids": msg_ids, "size": 0, "mime": "video/mp4"}
        with self._cfg_lock:
            tg = dict(self.config.get("telegram") or {})
        try:
            meta = self._run_tg_coro(self._fetch_tg_meta_async(tg, msg_ids[0], force_refresh=force_refresh), timeout=25)
        except Exception as e:
            self.log("warn", f"Telegram akış metadatası alınamadı ({doc_id}): {e}")
            return None
        if not meta:
            return None
        meta["parts"] = 1
        meta["msg_ids"] = msg_ids
        return meta

    def iter_telegram_range(self, doc_id, start, end):
        """Yield exact byte range [start..end] from Telegram via shared Telethon client without buffering file to RAM/disk."""
        _, msg_ids = self._get_telegram_ledger_record(doc_id)
        if not msg_ids:
            return iter(())
        msg_id = int(msg_ids[0])
        with self._cfg_lock:
            tg = dict(self.config.get("telegram") or {})

        q = queue.Queue(maxsize=6)
        cancel_evt = threading.Event()
        sentinel = object()
        lp = self._ensure_tg_loop()

        async def _push(obj):
            while not cancel_evt.is_set():
                try:
                    q.put_nowait(obj)
                    return True
                except queue.Full:
                    await asyncio.sleep(0.03)
            return False

        async def _produce():
            sent_any = 0
            try:
                for attempt in range(2):
                    if cancel_evt.is_set():
                        break
                    meta = await self._fetch_tg_meta_async(tg, msg_id, force_refresh=(attempt > 0))
                    if not meta:
                        raise RuntimeError("Telegram medya mesajı bulunamadı")
                    client = await self._get_tg_client_async(tg)
                    remaining = max(0, int(end) - int(start) + 1)
                    if remaining <= 0:
                        break
                    req_sz = 64 * 1024 if remaining <= 128 * 1024 else (256 * 1024 if remaining <= 512 * 1024 else 512 * 1024)
                    dl = client.iter_download(
                        meta["media"],
                        offset=int(start),
                        request_size=req_sz,
                        file_size=meta["size"],
                    )
                    try:
                        async for chunk in dl:
                            if cancel_evt.is_set() or remaining <= 0:
                                break
                            b = bytes(chunk)
                            if len(b) > remaining:
                                b = b[:remaining]
                            if not b:
                                continue
                            sent_any += len(b)
                            remaining -= len(b)
                            ok_pushed = await _push(b)
                            if not ok_pushed or remaining <= 0:
                                break
                        break
                    except FileReferenceExpiredError:
                        if sent_any == 0 and attempt == 0:
                            continue
                        raise
                    finally:
                        try:
                            await dl.close()
                        except Exception:
                            pass
            except Exception as exc:
                await _push(("__err__", str(exc)))
            finally:
                try:
                    q.put_nowait(sentinel)
                except queue.Full:
                    pass

        asyncio.run_coroutine_threadsafe(_produce(), lp)

        def _gen():
            try:
                while True:
                    try:
                        item = q.get(timeout=45)
                    except queue.Empty:
                        break
                    if item is sentinel:
                        break
                    if isinstance(item, tuple) and len(item) == 2 and item[0] == "__err__":
                        self.log("warn", f"Telegram akış hatası ({doc_id}): {item[1]}")
                        break
                    yield item
            finally:
                cancel_evt.set()
                while True:
                    try:
                        q.get_nowait()
                    except queue.Empty:
                        break

        return _gen()

    def restore_multipart_telegram_video(self, doc_id, dest_mp4_path):
        """Download multi-part Telegram backup parts, merge losslessly into dest_mp4_path, and clean up temp files."""
        if not self.can_stream_from_telegram(doc_id):
            return None
        _, msg_ids = self._get_telegram_ledger_record(doc_id)
        if not msg_ids:
            return None

        with self._tg_restore_locks_guard:
            r_lock = self._tg_restore_locks.setdefault(doc_id, threading.Lock())

        with r_lock:
            if os.path.exists(dest_mp4_path) and os.path.getsize(dest_mp4_path) > 1024:
                return dest_mp4_path
            parent_dir = os.path.dirname(os.path.abspath(dest_mp4_path))
            os.makedirs(parent_dir, exist_ok=True)
            tmp_dir = tempfile.mkdtemp(prefix="tg_restore_", dir=parent_dir)
            with self._cfg_lock:
                tg = dict(self.config.get("telegram") or {})

            async def _dl_parts():
                client = await self._get_tg_client_async(tg)
                _, entity = await self._resolve_tg_entity_async(client, tg.get("chat_id"))
                out_files = []
                for idx, mid in enumerate(msg_ids, start=1):
                    msg = await client.get_messages(entity, ids=int(mid))
                    if isinstance(msg, list):
                        msg = msg[0] if msg else None
                    if not msg:
                        raise RuntimeError(f"Telegram parça mesajı bulunamadı: {mid}")
                    part_p = os.path.join(tmp_dir, f"part_{idx:03d}.mp4")
                    await client.download_media(msg, file=part_p)
                    if not os.path.exists(part_p) or os.path.getsize(part_p) <= 0:
                        raise RuntimeError(f"Telegram parça indirilemedi: {mid}")
                    out_files.append(part_p)
                return out_files

            try:
                part_files = self._run_tg_coro(_dl_parts(), timeout=600)
                if len(part_files) == 1:
                    os.replace(part_files[0], dest_mp4_path)
                    return dest_mp4_path
                if not self.ffmpeg_bin or not os.path.exists(self.ffmpeg_bin):
                    raise RuntimeError("Çok parçalı video birleştirmek için FFmpeg bulunamadı")
                list_path = os.path.join(tmp_dir, "list.txt")
                with open(list_path, "w", encoding="utf-8") as lf:
                    for p in part_files:
                        safe_p = p.replace("'", "'\\''")
                        lf.write(f"file '{safe_p}'\n")
                tmp_merged = os.path.join(tmp_dir, "merged.mp4")
                proc = subprocess.run(
                    [
                        self.ffmpeg_bin,
                        "-y",
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-f",
                        "concat",
                        "-safe",
                        "0",
                        "-i",
                        list_path,
                        "-c",
                        "copy",
                        "-movflags",
                        "+faststart",
                        tmp_merged,
                    ],
                    capture_output=True,
                    timeout=300,
                )
                if proc.returncode != 0 or not os.path.exists(tmp_merged) or os.path.getsize(tmp_merged) <= 0:
                    err_txt = (proc.stderr or b"").decode("utf-8", errors="ignore").strip()
                    raise RuntimeError(f"FFmpeg birleştirme hatası: {err_txt}")
                os.replace(tmp_merged, dest_mp4_path)
                return dest_mp4_path
            except Exception as e:
                self.log("warn", f"Telegram çok parçalı geri yükleme hatası ({doc_id}): {e}")
                return None
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)

    def _upload_telegram_mtproto(self, job, tg, parts, thumb_path, total_size, base_pct, span_pct, full_path=""):
        async def _run():
            client = await self._get_tg_client_async(tg)
            _, entity = await self._resolve_tg_entity_async(client, tg.get("chat_id"))
            msg_ids = []
            n = len(parts)
            for idx, part_path in enumerate(parts, start=1):
                self._check_cancelled(job)
                p_size = os.path.getsize(part_path)
                p_dur = int(round(self._probe_duration(part_path, (job.get("duration") or 0) / n)))
                caption = self._build_caption(job, p_size, idx, n)
                attrs = [
                    DocumentAttributeVideo(
                        duration=max(1, p_dur),
                        w=int(job.get("width") or 720),
                        h=int(job.get("height") or 1280),
                        supports_streaming=True,
                    )
                ]

                def _prog(sent, tot):
                    self._check_cancelled(job)
                    frac = (sent / tot) if tot else 0.0
                    overall = base_pct + (((idx - 1) + frac) / n) * span_pct
                    self._update_job(
                        job,
                        stage="uploading_telegram",
                        percent=overall,
                        detail=f"Telegram 2GB ({idx}/{n}): {_fmt_bytes(sent)} / {_fmt_bytes(tot)}",
                    )

                sent_msg = None
                for attempt in range(4):
                    try:
                        sent_msg = await client.send_file(
                            entity,
                            part_path,
                            caption=caption,
                            thumb=thumb_path if (thumb_path and os.path.exists(thumb_path)) else None,
                            supports_streaming=True,
                            attributes=attrs,
                            part_size_kb=512,
                            progress_callback=_prog,
                        )
                        break
                    except Exception as send_err:
                        fw_sec = getattr(send_err, "seconds", None)
                        if fw_sec and attempt < 3:
                            await asyncio.sleep(min(int(fw_sec) + 1, 60))
                            continue
                        raise

                msg_ids.append(getattr(sent_msg, "id", 0))
                if full_path and os.path.abspath(part_path) != os.path.abspath(full_path) and os.path.exists(part_path):
                    try:
                        os.remove(part_path)
                    except Exception:
                        pass
            return msg_ids

        msg_ids = self._run_tg_coro(_run())

        return {
            "ok": True,
            "mode": "mtproto-2gb",
            "parts": len(parts),
            "messageIds": msg_ids,
            "at": _now_iso(),
        }

    # ------------------------------------------------------------------
    # Destination 2: Google Drive (v3 Resumable 8 MB Chunked Upload + OAuth)
    # ------------------------------------------------------------------
    def _gdrive_get_access_token(self, gd_cfg=None):
        with self._cfg_lock:
            gd = dict(gd_cfg or self.config["gdrive"])
        if not (gd.get("client_id") and gd.get("client_secret") and gd.get("refresh_token")):
            raise RuntimeError("Google Drive Client ID, Client Secret ve Refresh Token gerekli")

        r = requests.post(
            "https://oauth2.googleapis.com/token",
            data={
                "client_id": gd["client_id"],
                "client_secret": gd["client_secret"],
                "refresh_token": gd["refresh_token"],
                "grant_type": "refresh_token",
            },
            timeout=20,
        )
        rj = r.json()
        if not r.ok or "access_token" not in rj:
            raise RuntimeError(f"Google token yenileme hatası: {rj.get('error_description') or rj.get('error') or r.status_code}")
        return rj["access_token"]

    def _gdrive_ensure_folder(self, token, name, parent_id=None):
        key = (parent_id or "root", name)
        with self._gdrive_folder_lock:
            if key in self._gdrive_folder_cache:
                return self._gdrive_folder_cache[key]

        safe_name = name.replace("'", "\\'")
        q_parts = [
            "mimeType = 'application/vnd.google-apps.folder'",
            f"name = '{safe_name}'",
            "trashed = false",
        ]
        if parent_id:
            q_parts.append(f"'{parent_id}' in parents")
        else:
            q_parts.append("'root' in parents")

        headers = {"Authorization": f"Bearer {token}"}
        r = requests.get(
            "https://www.googleapis.com/drive/v3/files",
            headers=headers,
            params={"q": " and ".join(q_parts), "fields": "files(id,name)", "pageSize": 5},
            timeout=15,
        )
        r.raise_for_status()
        files = r.json().get("files") or []
        if files:
            fid = files[0]["id"]
        else:
            meta = {"name": name, "mimeType": "application/vnd.google-apps.folder"}
            if parent_id:
                meta["parents"] = [parent_id]
            rc = requests.post(
                "https://www.googleapis.com/drive/v3/files",
                headers={**headers, "Content-Type": "application/json"},
                json=meta,
                params={"fields": "id"},
                timeout=15,
            )
            rc.raise_for_status()
            fid = rc.json()["id"]

        with self._gdrive_folder_lock:
            self._gdrive_folder_cache[key] = fid
        return fid

    def _upload_gdrive(self, job, full_path, base_pct, span_pct):
        with self._cfg_lock:
            gd = dict(self.config["gdrive"])
        token = self._gdrive_get_access_token(gd)

        self._update_job(job, stage="uploading_gdrive", percent=base_pct, detail="Google Drive klasörü hazırlanıyor...")
        base_folder = gd.get("folder_id") or None
        root_id = self._gdrive_ensure_folder(token, "sestompe", base_folder)
        plat_id = self._gdrive_ensure_folder(token, job["platform"], root_id)
        user_id = self._gdrive_ensure_folder(token, f"@{job['username']}", plat_id)

        date_tag = (job.get("createdAt") or _now_iso())[:10]
        filename = f"{job['username']}_{date_tag}_{job['documentId']}.mp4"
        total_size = os.path.getsize(full_path)

        init_r = requests.post(
            "https://www.googleapis.com/upload/drive/v3/files",
            params={"uploadType": "resumable", "fields": "id,webViewLink"},
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json; charset=UTF-8",
                "X-Upload-Content-Type": "video/mp4",
                "X-Upload-Content-Length": str(total_size),
            },
            json={"name": filename, "parents": [user_id], "mimeType": "video/mp4"},
            timeout=20,
        )
        init_r.raise_for_status()
        upload_uri = init_r.headers["Location"]

        chunk_size = 8 * 1024 * 1024  # 8 MB (strictly multiple of 256 KB)
        sent = 0
        file_resp = None
        with open(full_path, "rb") as fh:
            while sent < total_size:
                self._check_cancelled(job)
                buf = fh.read(chunk_size)
                if not buf:
                    break
                end = sent + len(buf) - 1
                headers = {
                    "Content-Length": str(len(buf)),
                    "Content-Range": f"bytes {sent}-{end}/{total_size}",
                }
                for attempt in range(3):
                    pr = requests.put(upload_uri, headers=headers, data=buf, timeout=180)
                    if pr.status_code in (200, 201):
                        file_resp = pr.json()
                        break
                    if pr.status_code == 308:
                        break
                    if pr.status_code >= 500 and attempt < 2:
                        time.sleep(2 ** attempt)
                        continue
                    raise RuntimeError(f"Google Drive yükleme hatası ({pr.status_code}): {pr.text[:200]}")

                sent += len(buf)
                pct = base_pct + (sent / total_size) * span_pct
                self._update_job(
                    job,
                    stage="uploading_gdrive",
                    percent=pct,
                    detail=f"Google Drive: {_fmt_bytes(sent)} / {_fmt_bytes(total_size)}",
                )

        if not file_resp:
            raise RuntimeError("Google Drive dosya ID'si dönmedi")

        return {
            "ok": True,
            "fileId": file_resp.get("id", ""),
            "webViewLink": file_resp.get("webViewLink", f"https://drive.google.com/file/d/{file_resp.get('id', '')}/view"),
            "folderPath": f"sestompe/{job['platform']}/@{job['username']}",
            "at": _now_iso(),
        }

    def build_gdrive_auth_url(self, redirect_uri):
        with self._cfg_lock:
            cid = self.config["gdrive"].get("client_id", "")
        if not cid:
            raise RuntimeError("Önce Google Cloud OAuth Client ID kaydedin")
        params = {
            "client_id": cid,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": "https://www.googleapis.com/auth/drive.file",
            "access_type": "offline",
            "prompt": "consent",
        }
        return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params)

    def exchange_gdrive_code(self, code, redirect_uri):
        with self._cfg_lock:
            gd = dict(self.config["gdrive"])
        if not (gd.get("client_id") and gd.get("client_secret")):
            raise RuntimeError("Google Client ID ve Client Secret eksik")

        r = requests.post(
            "https://oauth2.googleapis.com/token",
            data={
                "code": code,
                "client_id": gd["client_id"],
                "client_secret": gd["client_secret"],
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
            timeout=20,
        )
        rj = r.json()
        refresh_tok = rj.get("refresh_token") or gd.get("refresh_token") or ""
        if not r.ok or not refresh_tok:
            raise RuntimeError(rj.get("error_description") or rj.get("error") or "Refresh token alınamadı (izin ekranında onayladığınızdan emin olun)")

        with self._cfg_lock:
            self.config["gdrive"]["refresh_token"] = refresh_tok
            self.config["gdrive"]["enabled"] = True
            self._save_config()
        self.log("info", "Google Drive OAuth bağlantısı tamamlandı!")
        return True

    # ------------------------------------------------------------------
    # Destination 3: S3 / Cloudflare R2 / Backblaze B2
    # ------------------------------------------------------------------
    def _make_s3_client(self, s3_cfg):
        if not HAS_BOTO3:
            raise RuntimeError("boto3 kurulu değil (pip install boto3)")
        kwargs = {
            "aws_access_key_id": s3_cfg["access_key"],
            "aws_secret_access_key": s3_cfg["secret_key"],
            "region_name": s3_cfg.get("region") or "auto",
        }
        if s3_cfg.get("endpoint_url"):
            kwargs["endpoint_url"] = s3_cfg["endpoint_url"]
        return boto3.client("s3", **kwargs)

    def _upload_s3(self, job, full_path, base_pct, span_pct):
        with self._cfg_lock:
            s3_cfg = dict(self.config["s3"])
        client = self._make_s3_client(s3_cfg)
        bucket = s3_cfg["bucket"]
        date_tag = (job.get("createdAt") or _now_iso())[:10]
        key = f"sestompe/{job['platform']}/{job['username']}/{job['username']}_{date_tag}_{job['documentId']}.mp4"
        total_size = os.path.getsize(full_path)
        transferred = [0]

        def _cb(bytes_amount):
            self._check_cancelled(job)
            transferred[0] += bytes_amount
            pct = base_pct + (transferred[0] / total_size) * span_pct
            self._update_job(
                job,
                stage="uploading_s3",
                percent=pct,
                detail=f"S3/R2: {_fmt_bytes(transferred[0])} / {_fmt_bytes(total_size)}",
            )

        t_cfg = TransferConfig(multipart_threshold=16 * 1024 * 1024, multipart_chunksize=16 * 1024 * 1024)
        client.upload_file(
            full_path,
            bucket,
            key,
            ExtraArgs={"ContentType": "video/mp4"},
            Config=t_cfg,
            Callback=_cb,
        )

        pub_base = (s3_cfg.get("public_base_url") or "").rstrip("/")
        url = f"{pub_base}/{key}" if pub_base else ""
        return {"ok": True, "bucket": bucket, "key": key, "url": url, "at": _now_iso()}

    # ------------------------------------------------------------------
    # Destination Connection Tests & Telegram Auto-Detection
    # ------------------------------------------------------------------
    def detect_telegram_chats(self, bot_token=None):
        """Inspect Telegram getUpdates to auto-discover chat IDs the user recently messaged or added the bot to."""
        with self._cfg_lock:
            saved_tok = self.config["telegram"].get("bot_token", "")
        tok = (saved_tok if _is_masked_or_empty(bot_token) else str(bot_token or "").strip()) or saved_tok
        if not tok:
            return {"ok": False, "error": "Önce Telegram Bot Token girin."}

        try:
            r_me = requests.get(f"https://api.telegram.org/bot{tok}/getMe", timeout=12).json()
        except Exception as e:
            return {"ok": False, "error": f"Telegram API bağlantı hatası: {e}"}
        if not r_me.get("ok"):
            return {"ok": False, "error": f"Bot Token geçersiz: {r_me.get('description')}"}

        bot_user = (r_me.get("result") or {}).get("username") or "bot"
        bot_start_url = f"https://t.me/{bot_user}?start=sestompe"

        try:
            r_upd = requests.get(
                f"https://api.telegram.org/bot{tok}/getUpdates",
                params={
                    "limit": 50,
                    "allowed_updates": json.dumps(["message", "channel_post", "my_chat_member", "chat_member"]),
                },
                timeout=12,
            ).json()
        except Exception as e:
            return {"ok": False, "bot": f"@{bot_user}", "botStartUrl": bot_start_url, "error": f"getUpdates hatası: {e}", "chats": []}

        chats = []
        seen_ids = set()
        for upd in reversed(r_upd.get("result") or []):
            for key in ("my_chat_member", "channel_post", "edited_channel_post", "message", "edited_message", "chat_member"):
                obj = upd.get(key)
                if not isinstance(obj, dict):
                    continue
                chat = obj.get("chat")
                if not isinstance(chat, dict) or chat.get("id") is None:
                    continue
                cid = str(chat["id"])
                if cid in seen_ids:
                    continue
                seen_ids.add(cid)
                title = (
                    chat.get("title")
                    or " ".join(x for x in (chat.get("first_name"), chat.get("last_name")) if x)
                    or chat.get("username")
                    or cid
                )
                chats.append({
                    "id": cid,
                    "title": str(title).strip(),
                    "username": chat.get("username") or "",
                    "type": chat.get("type") or "",
                })

        return {
            "ok": True,
            "bot": f"@{bot_user}",
            "botStartUrl": bot_start_url,
            "chats": chats,
        }

    def test_telegram(self):
        with self._cfg_lock:
            tg = dict(self.config["telegram"])
        bot_token = tg.get("bot_token", "")
        if not bot_token:
            return {"ok": False, "error": "Önce Bot Token girilmelidir"}

        r_me = requests.get(f"https://api.telegram.org/bot{bot_token}/getMe", timeout=12).json()
        if not r_me.get("ok"):
            return {"ok": False, "error": f"Bot Token geçersiz: {r_me.get('description')}"}
        bot_user = (r_me.get("result") or {}).get("username", "bot")
        bot_start_url = f"https://t.me/{bot_user}?start=sestompe"

        cands = normalize_telegram_chat_candidates(tg.get("chat_id"))
        if not cands:
            det = self.detect_telegram_chats(bot_token)
            det_chats = det.get("chats") or []
            if det_chats:
                cands = [det_chats[0]["id"]]
            else:
                return {
                    "ok": False,
                    "botStartUrl": bot_start_url,
                    "detectedChats": [],
                    "error": (
                        f"Chat ID bulunamadı. @{bot_user} botuna /start yazın veya kanalınıza Yönetici olarak ekleyip "
                        f"kanal içinde bir mesaj atın; ardından 'Chat ID Otomatik Bul'a tıklayın."
                    ),
                }

        working_id = None
        last_desc = "chat not found"
        for cand in cands:
            r_send = requests.post(
                f"https://api.telegram.org/bot{bot_token}/sendMessage",
                json={
                    "chat_id": cand,
                    "text": "sestompe Kalıcı Arşiv bağlantı testi başarılı. Yayınlar buraya otomatik yedeklenecek.",
                },
                timeout=12,
            ).json()
            if r_send.get("ok"):
                working_id = str(((r_send.get("result") or {}).get("chat") or {}).get("id") or cand)
                break
            last_desc = r_send.get("description") or last_desc

        if not working_id:
            det = self.detect_telegram_chats(bot_token)
            det_chats = det.get("chats") or []
            hint = (
                "Algılanan sohbetlerden birini aşağıdan seçebilirsiniz."
                if det_chats
                else f"Çözüm: Telegram'da @{bot_user} botuna /start yazın veya kanalınıza Yönetici yapıp 'Chat ID Otomatik Bul'a basın."
            )
            return {
                "ok": False,
                "botStartUrl": bot_start_url,
                "detectedChats": det_chats,
                "error": f"Chat ID'ye mesaj atılamadı ({last_desc}). {hint}",
            }

        if working_id != str(tg.get("chat_id") or "").strip():
            with self._cfg_lock:
                self.config["telegram"]["chat_id"] = working_id
                self._save_config()

        mode_label = "Bot API (47 MB Oto-Bölme · Sınırsız Toplam Boyut)"
        if HAS_TELETHON and str(tg.get("api_id", "")).isdigit() and tg.get("api_hash"):
            if time.time() < self._mtproto_cooldown_until:
                rem = int(math.ceil(self._mtproto_cooldown_until - time.time()))
                return {
                    "ok": True,
                    "bot": f"@{bot_user}",
                    "mode": f"Bot API Aktif (MTProto 2GB bekleme: {rem}sn)",
                    "resolvedChatId": working_id,
                }

            async def _check_mt():
                cl = await self._get_tg_client_async(tg)
                await cl.get_me()

            try:
                self._run_tg_coro(_check_mt(), timeout=20)
                mode_label = "MTProto Turbo (2 GB Parça · Sınırsız Toplam Boyut)"
            except Exception as mte:
                fw_sec = self._extract_floodwait_seconds(mte)
                if fw_sec > 0:
                    self._mtproto_cooldown_until = time.time() + fw_sec + 5
                    return {
                        "ok": True,
                        "bot": f"@{bot_user}",
                        "mode": f"Bot API Aktif (MTProto 2GB {fw_sec}sn sonra açılacak)",
                        "resolvedChatId": working_id,
                    }
                return {"ok": False, "error": f"Bot API OK ancak Telethon API ID/Hash hatası: {mte}"}

        return {"ok": True, "bot": f"@{bot_user}", "mode": mode_label, "resolvedChatId": working_id}

    def test_gdrive(self):
        token = self._gdrive_get_access_token()
        r = requests.get(
            "https://www.googleapis.com/drive/v3/about",
            headers={"Authorization": f"Bearer {token}"},
            params={"fields": "user(emailAddress),storageQuota(limit,usage)"},
            timeout=15,
        )
        rj = r.json()
        if not r.ok:
            return {"ok": False, "error": str(rj)}
        email = (rj.get("user") or {}).get("emailAddress", "")
        q = rj.get("storageQuota") or {}
        usage = int(q.get("usage") or 0)
        limit = int(q.get("limit") or 0)
        return {
            "ok": True,
            "email": email,
            "used": _fmt_bytes(usage),
            "limit": _fmt_bytes(limit) if limit else "Sınırsız",
        }

    def test_s3(self):
        with self._cfg_lock:
            s3_cfg = dict(self.config["s3"])
        if not (s3_cfg.get("bucket") and s3_cfg.get("access_key") and s3_cfg.get("secret_key")):
            return {"ok": False, "error": "Bucket, Access Key ve Secret Key girilmelidir"}
        cl = self._make_s3_client(s3_cfg)
        cl.head_bucket(Bucket=s3_cfg["bucket"])
        return {"ok": True, "bucket": s3_cfg["bucket"]}
