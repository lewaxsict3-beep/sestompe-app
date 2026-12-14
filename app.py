"""sestompe — Studio-grade streaming archive explorer, unified player & cloud auto-recorder.

Run locally:
    python app.py   ->   http://127.0.0.1:5000

Run in production (Docker / Render / Koyeb / HF Spaces):
    gunicorn --bind 0.0.0.0:7860 --workers 1 --threads 8 --timeout 120 app:app
"""
import base64
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, quote, urljoin, urlparse

import requests
from flask import (
    Flask,
    Response,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session as flask_session,
    stream_with_context,
    url_for,
)

from cloud_backup import BackupManager
from direct_recorder import DirectRecorderManager
from hf_state_sync import restore_state_on_boot, start_state_sync_daemon
from session import (
    ACCOUNT_FILE,
    SESSION_FILE,
    build_http_session,
    ensure_session,
    login_and_save_session,
)
from temp_email_register import (
    UA,
    get_providers_summary,
    get_www_action_ids,
    http_login_and_save_session,
    register,
)
from user_auth import (
    MEMBERSHIP_PLANS,
    SUPPORT_TELEGRAM_HANDLE,
    SUPPORT_TELEGRAM_URL,
    UserManager,
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("SESTOMPE_DATA_DIR") or BASE_DIR
os.makedirs(DATA_DIR, exist_ok=True)

if os.environ.get("SESTOMPE_NO_BG_WORKERS") != "1":
    restore_state_on_boot(DATA_DIR)


def _seed_data_dir():
    """Copy clean default seed files into DATA_DIR on fresh cloud volumes without overwriting existing data."""
    seed_dir = os.path.join(BASE_DIR, "seed")
    if not os.path.isdir(seed_dir):
        return
    for fname in ("tracked_creators.json", "direct_recorder_config.json"):
        src = os.path.join(seed_dir, fname)
        dst = os.path.join(DATA_DIR, fname)
        if os.path.exists(src) and not os.path.exists(dst):
            try:
                shutil.copy2(src, dst)
            except Exception:
                pass


_seed_data_dir()

app = Flask(
    __name__,
    template_folder=os.path.join(BASE_DIR, "templates"),
    static_folder=os.path.join(BASE_DIR, "static"),
)
app.secret_key = os.environ.get("SESTOMPE_SECRET") or secrets.token_hex(32)
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = bool(os.environ.get("RENDER")) or os.environ.get("SESTOMPE_SECURE_COOKIES") == "1"
app.permanent_session_lifetime = timedelta(days=30)
ADMIN_PASSWORD = os.environ.get("SESTOMPE_ADMIN_PASS")
USER_MANAGER = UserManager(DATA_DIR, ADMIN_PASSWORD)
ASSET_VERSION = str(int(time.time()))
APP_START_TS = time.time()

BASE_MY = "https://my.livestreamrecorder.com"
BASE_MEDIA = "https://media.livestreamrecorder.com"
BASE_FRAMES = "https://frames.livestreamrecorder.com"
STANDBY_POOL_FILE = os.path.join(DATA_DIR, "accounts_pool.json")
TRACKED_FILE = os.path.join(DATA_DIR, "tracked_creators.json")
STANDBY_POOL_TARGET = 2

MOMENT_SENS_MAP = {
    "loose": 0.48,
    "normal": 0.55,
    "strict": 0.62,
}

# Dynamic Next.js Server Action IDs (auto-discovered & self-healing on redeploy)
ACTION_LOCK = threading.Lock()
MY_ACTIONS = {
    "fetchRecordings": "60e4cd1e689ff6cf7476ba9cfbd39cbc21b2d34cae",
    "fetchProfileRecordings": "78204eda399827608cb518521f036f57e47bb3ec4c",
    "fetchLiveRecordings": "70f353e263b89f5e8aeac1a6924dc6fe116d8a458c",
    "fetchSearch": "7fe11e1ae27ea9696c1f11a9aa15d746a84851311c",
    "fetchSearchableCount": "0049af5fd0d243356ce204b1cbc4b50cf18f9d6085",
    "checkUser": "602002c8e8c9a9bf3868757a63a748481f6d41688b",
    "follow": "70257157cc808af357d38d7fd04fd7057dd1a94e5f",
    "followUser": "402d3950698e37b883e31722d57e9ea5db2a9ca7bc",
    "unfollow": "40e63449e5f3bb34daf0c505ca60b241bf01496669",
    "triggerLiveStatusCheck": "606d47e0cfe6c55f1f2a92667aefdf558e86d0b719",
    "analyzeRecording": "408ce2ccf00d05d917fb2cce3c5834ba79fda578f5",
    "updated_at": 0.0,
}

# Backwards-compatible aliases
ACTION_FETCH_EXPLORE = MY_ACTIONS["fetchRecordings"]
ACTION_FETCH_PROFILE = MY_ACTIONS["fetchProfileRecordings"]

FFMPEG_BIN = (
    shutil.which("ffmpeg")
    or r"C:\Users\gokde\AppData\Local\Microsoft\WinGet\Packages\Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe\ffmpeg-8.1.1-full_build\bin\ffmpeg.exe"
)

SESSION_LOCK = threading.Lock()
RESOLVE_LOCK = threading.Lock()
TRACKED_LOCK = threading.Lock()
_BOOT_LOCK = threading.Lock()
_BOOTED = False

HTTP_SESSION = None
PLAYLIST_CACHE = {}  # doc_id -> {"m3u8": str, "partUrls": list[str], "ts": float}
ACTIVITY_CACHE = {}  # doc_id -> list[dict]
PROFILE_META_CACHE = {}  # (type, username) -> {"data": dict, "ts": float}
FEED_CACHE_LOCK = threading.Lock()
FEED_CACHE = {}  # cache_key -> {"data": dict, "ts": float}
FEED_CACHE_TTL = 60


def _feed_cache_get(key, ttl=None):
    now = time.time()
    with FEED_CACHE_LOCK:
        entry = FEED_CACHE.get(key)
        if entry:
            max_age = entry.get("ttl", FEED_CACHE_TTL) if ttl is None else ttl
            if now - entry["ts"] < max_age:
                return entry["data"]
            FEED_CACHE.pop(key, None)
    return None


def _feed_cache_set(key, data, ttl=None):
    now = time.time()
    entry_ttl = FEED_CACHE_TTL if ttl is None else ttl
    with FEED_CACHE_LOCK:
        if len(FEED_CACHE) > 128:
            # Evict expired entries first, then oldest if still full
            expired = [k for k, v in FEED_CACHE.items() if now - v["ts"] >= v.get("ttl", FEED_CACHE_TTL)]
            for k in expired:
                FEED_CACHE.pop(k, None)
            if len(FEED_CACHE) > 128:
                oldest_k = min(FEED_CACHE, key=lambda k: FEED_CACHE[k]["ts"])
                FEED_CACHE.pop(oldest_k, None)
        FEED_CACHE[key] = {"data": data, "ts": now, "ttl": entry_ttl}

# Standby pre-warmed Temp-Mail account pool (up to STANDBY_POOL_TARGET ready at all times)
STANDBY_LOCK = threading.Lock()
STANDBY_COND = threading.Condition(STANDBY_LOCK)
STANDBY_QUEUE = []
STANDBY_WARMING = False


def _now_iso():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _load_persisted_standby():
    if not os.path.exists(STANDBY_POOL_FILE):
        return
    try:
        with open(STANDBY_POOL_FILE, encoding="utf-8") as f:
            raw = json.load(f)
        items = raw.get("standby", []) if isinstance(raw, dict) else []
        for it in items:
            if isinstance(it, dict) and it.get("email") and it.get("password") and it.get("_session_state"):
                STANDBY_QUEUE.append(it)
    except Exception:
        pass


def _save_persisted_standby():
    try:
        with open(STANDBY_POOL_FILE, "w", encoding="utf-8") as f:
            json.dump({"standby": STANDBY_QUEUE[:STANDBY_POOL_TARGET]}, f, indent=2)
    except Exception:
        pass


_load_persisted_standby()


def _load_tracked():
    with TRACKED_LOCK:
        if not os.path.exists(TRACKED_FILE):
            return []
        try:
            with open(TRACKED_FILE, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, list) else []
        except Exception:
            return []


def _save_tracked(items):
    with TRACKED_LOCK:
        try:
            with open(TRACKED_FILE, "w", encoding="utf-8") as f:
                json.dump(items, f, indent=2, ensure_ascii=False)
        except Exception:
            pass


def get_current_user():
    uid = flask_session.get("user_id")
    if uid:
        u = USER_MANAGER.get_user(uid)
        if u and u.get("status") == "approved":
            return u
    if flask_session.get("is_admin") is True:
        u = USER_MANAGER.get_user("admin")
        if u and u.get("status") == "approved":
            return u
    return None


def is_admin_authenticated():
    u = get_current_user()
    return bool(u and u.get("role") == "admin")


def _has_active_membership(user):
    if not user or user.get("status") != "approved":
        return False
    if user.get("role") == "admin":
        return True
    mem = user.get("membership") or {}
    return bool(user.get("isMember") or mem.get("active"))


def _membership_denied(action_label="Bu özelliği kullanmak", status_code=403):
    return jsonify({
        "ok": False,
        "error": (
            f"{action_label} için aktif üyelik paketi gerekir. "
            f"Şu an ön izleme modundasınız. Üyelik için {SUPPORT_TELEGRAM_HANDLE} adresine "
            "Telegram'dan yazabilir veya site içi destekten talep gönderebilirsiniz."
        ),
        "membershipRequired": True,
        "contact": {
            "telegram": SUPPORT_TELEGRAM_HANDLE,
            "url": SUPPORT_TELEGRAM_URL,
        },
        "plans": MEMBERSHIP_PLANS,
    }), status_code


def _can_record_for_user(user):
    if not _has_active_membership(user):
        return False
    if user.get("role") == "admin":
        return True
    return bool((user.get("permissions") or {}).get("canRecord", True))


def _active_member_ids_set():
    ids = set()
    try:
        for u in USER_MANAGER.list_users():
            if _has_active_membership(u):
                uid = str(u.get("id") or "")
                if uid:
                    ids.add(uid)
    except Exception:
        pass
    return ids


def _tracked_for_user(user):
    if not _has_active_membership(user):
        return []
    items = _load_tracked()
    is_adm = bool(user and user.get("role") == "admin")
    uid = str((user or {}).get("id") or "")
    out = []
    for raw in items:
        owners = [str(o) for o in (raw.get("ownerIds") or []) if o]
        if not owners:
            owners = ["admin"]
        if not is_adm and (not uid or uid not in owners):
            continue
        it = dict(raw)
        per_user = dict(raw.get("autoRecordByUser") or {})
        raw_auto = raw.get("autoRecord") is not False
        if is_adm:
            it["ownerIds"] = owners
            it["autoRecord"] = raw_auto
        else:
            # Strict per-user privacy: never expose other owners or global toggles
            it.pop("ownerIds", None)
            it.pop("autoRecordByUser", None)
            it.pop("accountEmail", None)
            it["autoRecord"] = per_user.get(uid, raw_auto) is not False
        out.append(it)
    return out


def _tracked_for_auto_recorder():
    items = _load_tracked()
    active_ids = _active_member_ids_set()
    out = []
    for raw in items:
        owners = [str(o) for o in (raw.get("ownerIds") or []) if o]
        if not owners:
            owners = ["admin"]
        active_owners = [o for o in owners if o in active_ids]
        if not active_owners:
            continue
        per_user = dict(raw.get("autoRecordByUser") or {})
        raw_auto = raw.get("autoRecord") is not False
        effective_auto = any(per_user.get(o, raw_auto) is not False for o in active_owners)
        it = dict(raw)
        it["ownerIds"] = owners
        it["autoRecord"] = effective_auto
        out.append(it)
    return out


def _user_owned_creator_keys(user):
    keys = set()
    for it in _tracked_for_user(user):
        p = str(it.get("platform") or "").strip().lower()
        u = str(it.get("username") or "").strip().lower().lstrip("@")
        if p and u:
            keys.add((p, u))
    return keys


def _user_owns_creator(user, platform, username):
    if not _has_active_membership(user):
        return False
    if user.get("role") == "admin":
        return True
    p = str(platform or "").strip().lower()
    u = str(username or "").strip().lower().lstrip("@")
    return bool(p and u and (p, u) in _user_owned_creator_keys(user))


def _recording_creator_key(rec_id):
    rid = str(rec_id or "").strip()
    if not rid:
        return None
    rid_clean = rid[len("direct_"):] if rid.startswith("direct_") else rid
    cand_ids = {rid, rid_clean, f"direct_{rid_clean}"}

    if "DIRECT_RECORDER" in globals():
        try:
            st = DIRECT_RECORDER.get_status() or {}
            for bucket in ("activeRecordings", "finishedRecordings"):
                for r in (st.get(bucket) or []):
                    r_cands = {
                        str(r.get("recordingId") or "").strip(),
                        str(r.get("documentId") or "").strip(),
                        str(r.get("id") or "").strip(),
                        str(r.get("dirName") or "").strip(),
                    }
                    r_cands.discard("")
                    if cand_ids & r_cands:
                        p = str(r.get("platform") or "").strip().lower()
                        u = str(r.get("username") or "").strip().lower().lstrip("@")
                        if p and u:
                            return (p, u)
        except Exception:
            pass

    if "BACKUP_MANAGER" in globals():
        try:
            with BACKUP_MANAGER._ledger_lock:
                for cid in cand_ids:
                    ent = BACKUP_MANAGER.ledger.get(cid)
                    if isinstance(ent, dict):
                        p = str(ent.get("platform") or "").strip().lower()
                        u = str(ent.get("username") or "").strip().lower().lstrip("@")
                        if p and u:
                            return (p, u)
        except Exception:
            pass

    parts = rid_clean.split("_", 1)
    if len(parts) == 2:
        plat = parts[0].strip().lower()
        tail = parts[1]
        m = re.match(r"^(.+?)_\d{8}_\d{6}_", tail)
        uname = (m.group(1) if m else tail.split("_", 1)[0]).strip().lower().lstrip("@")
        if plat and uname:
            return (plat, uname)
    return None


def _user_owns_recording(user, rec_id):
    if not _has_active_membership(user):
        return False
    if user.get("role") == "admin":
        return True
    key = _recording_creator_key(rec_id)
    if not key:
        return False
    return key in _user_owned_creator_keys(user)


def _notify_admin_telegram_message(user, text, plan_id=""):
    if "BACKUP_MANAGER" not in globals():
        return
    uname = (user or {}).get("username") or "?"
    dname = (user or {}).get("displayName") or uname
    plan_txt = f" [Paket: {plan_id}]" if plan_id else ""
    msg = f"Sestompe Destek Mesaji - {dname} (@{uname}){plan_txt}:\n{text}"

    def _send():
        try:
            BACKUP_MANAGER.send_telegram_notice(msg)
        except Exception:
            pass

    threading.Thread(target=_send, daemon=True).start()


def _get_active_email():
    if os.path.exists(ACCOUNT_FILE):
        try:
            with open(ACCOUNT_FILE, encoding="utf-8") as f:
                return json.load(f).get("email", "")
        except Exception:
            pass
    return ""


def get_session():
    global HTTP_SESSION
    with SESSION_LOCK:
        if HTTP_SESSION is None:
            HTTP_SESSION = build_http_session()
        return HTTP_SESSION


def reset_session():
    global HTTP_SESSION
    with SESSION_LOCK:
        HTTP_SESSION = build_http_session()
        return HTTP_SESSION


def ensure_app_booted():
    """Lazy one-time bootstrap for both local dev and WSGI/Gunicorn workers."""
    global _BOOTED
    if _BOOTED:
        return
    with _BOOT_LOCK:
        if _BOOTED:
            return
        no_bg = os.environ.get("SESTOMPE_NO_BG_WORKERS") == "1"
        if not no_bg:
            try:
                BACKUP_MANAGER.start()
                if BACKUP_MANAGER.get_enabled_destinations():
                    BACKUP_MANAGER.trigger_scan_now()
            except Exception as e:
                print(f"[sestompe] Yedekleyici baslangic uyarisi: {e}")
            try:
                DIRECT_RECORDER.start()
            except Exception as e:
                print(f"[sestompe] Kesin canli kayit baslangic uyarisi: {e}")
        try:
            ensure_session()
            if not no_bg:
                trigger_standby_warmup()
        except Exception as e:
            print(f"[sestompe] Baslangic uyarisi: {e}")
        _BOOTED = True


@app.before_request
def _before_request_boot():
    path = request.path or "/"
    if path.startswith("/static/") or path == "/health":
        return
    if path == "/" and not any(key in request.args for key in ("tab", "u")):
        return
    if path in ("/login", "/register", "/logout", "/admin", "/admin/logout", "/api/plans", "/api/backup/gdrive/callback"):
        return
    user = get_current_user()
    if user is None:
        if path.startswith("/api/"):
            return jsonify(ok=False, authRequired=True, error="Giriş gerekli"), 401
        next_target = request.full_path.rstrip("?") if request.query_string else path
        return redirect(url_for("login_page", next=next_target))
    if os.environ.get("SESTOMPE_NO_BG_WORKERS") != "1":
        ensure_app_booted()


def refresh_my_action_ids(force=False):
    """Auto-discover live Next.js Server Action hashes from my.livestreamrecorder.com JS chunks."""
    with ACTION_LOCK:
        if not force and (time.time() - MY_ACTIONS["updated_at"] < 20):
            return dict(MY_ACTIONS)
        s = get_session()
        scripts_by_path = {}
        all_scripts = []
        for path in ("/my/explore", "/my/tiktok/@gozdemeta", "/my/search", "/my/live", "/my/moments"):
            try:
                html = s.get(f"{BASE_MY}{path}", timeout=15).text
                found_sc = re.findall(r'src="(/_next/static/chunks/[^"]+\.js)"', html)
                scripts_by_path[path] = set(found_sc)
                for sc in found_sc:
                    if sc not in all_scripts:
                        all_scripts.append(sc)
            except Exception:
                continue

        def _scan_chunk(sc_path):
            found = {}
            try:
                js = s.get(f"{BASE_MY}{sc_path}", timeout=12).text
                for m in re.finditer(
                    r'createServerReference\)\("([0-9a-f]{40,44})",[^,]+,[^,]+,[^,]+,"([^"]+)"\)',
                    js,
                ):
                    found[m.group(2)] = m.group(1)
            except Exception:
                pass
            return sc_path, found

        tracked_keys = {k for k in MY_ACTIONS if k != "updated_at"}
        explore_chunks = scripts_by_path.get("/my/explore", set())
        if all_scripts:
            with ThreadPoolExecutor(max_workers=8) as ex:
                for sc_path, res in ex.map(_scan_chunk, all_scripts):
                    for fn_name, aid in res.items():
                        if fn_name == "fetchRecordings":
                            # /my/following shares the name fetchRecordings; only accept /my/explore's hash
                            if sc_path in explore_chunks:
                                MY_ACTIONS[fn_name] = aid
                        elif fn_name in tracked_keys:
                            MY_ACTIONS[fn_name] = aid
        MY_ACTIONS["updated_at"] = time.time()
        print(
            f"[sestompe] Action ID'ler guncellendi: explore={MY_ACTIONS['fetchRecordings'][:12]}... "
            f"profile={MY_ACTIONS['fetchProfileRecordings'][:12]}... "
            f"live={MY_ACTIONS['fetchLiveRecordings'][:12]}..."
        )
        return dict(MY_ACTIONS)


def _standby_worker():
    global STANDBY_WARMING
    try:
        while True:
            with STANDBY_COND:
                if len(STANDBY_QUEUE) >= STANDBY_POOL_TARGET:
                    STANDBY_WARMING = False
                    STANDBY_COND.notify_all()
                    return
                idx_num = len(STANDBY_QUEUE) + 1
            print(f"[sestompe] Arka planda yedek temp-mail hesabi hazirlaniyor ({idx_num}/{STANDBY_POOL_TARGET})...")
            acc = register(save_session=True, save_to_disk=False)
            with STANDBY_COND:
                STANDBY_QUEUE.append(acc)
                _save_persisted_standby()
                STANDBY_COND.notify_all()
            print(
                f"[sestompe] Yedek hesap hazir ({len(STANDBY_QUEUE)}/{STANDBY_POOL_TARGET}): "
                f"{acc['email']} [{acc.get('mail_provider', 'mail')}]"
            )
    except Exception as e:
        print(f"[sestompe] Yedek hesap uyarisi: {e}")
    finally:
        with STANDBY_COND:
            STANDBY_WARMING = False
            STANDBY_COND.notify_all()


def trigger_standby_warmup():
    """Keep STANDBY_POOL_TARGET pre-warmed accounts ready in memory & disk."""
    global STANDBY_WARMING
    with STANDBY_COND:
        if len(STANDBY_QUEUE) >= STANDBY_POOL_TARGET or STANDBY_WARMING:
            return
        STANDBY_WARMING = True
        t = threading.Thread(target=_standby_worker, daemon=True)
        t.start()


def switch_to_new_temp_account(preferred_provider=None):
    """Switch active account.json + session.json to a brand-new temp-mail account.
    Uses a pre-warmed standby account if ready (instant <0.02s), or creates one now.
    """
    acc = None
    if not preferred_provider:
        with STANDBY_COND:
            if STANDBY_QUEUE:
                acc = STANDBY_QUEUE.pop(0)
                _save_persisted_standby()
            elif STANDBY_WARMING:
                STANDBY_COND.wait(timeout=65)
                if STANDBY_QUEUE:
                    acc = STANDBY_QUEUE.pop(0)
                    _save_persisted_standby()

    if acc is None:
        acc = register(save_session=True, save_to_disk=False, preferred_provider=preferred_provider)

    acc_copy = dict(acc)
    session_state = acc_copy.pop("_session_state", None)
    with open(ACCOUNT_FILE, "w", encoding="utf-8") as f:
        json.dump(acc_copy, f, indent=2)
    if session_state:
        with open(SESSION_FILE, "w", encoding="utf-8") as f:
            json.dump(session_state, f, indent=2)
    else:
        login_and_save_session()

    reset_session()
    trigger_standby_warmup()
    return acc_copy


def encode_media_path(p):
    if not p:
        return "/"
    if not p.startswith("/"):
        p = "/" + p
    if not p.endswith("/"):
        p = p + "/"
    return "/".join(quote(seg, safe="") for seg in p.split("/"))


def build_image_url(doc_id, filename, source):
    if source and source.get("bucket") and source.get("path"):
        return f"{BASE_MEDIA}/{source['bucket']}{encode_media_path(source['path'])}{filename}"
    return f"{BASE_MY}/video/{doc_id}/{filename}"


def build_external_live_url(platform, username):
    plat = (platform or "tiktok").strip().lower()
    clean_u = (username or "").strip().lstrip("@")
    enc_u = quote(clean_u, safe="")
    mapping = {
        "tiktok": f"https://www.tiktok.com/@{enc_u}/live",
        "twitch": f"https://www.twitch.tv/{enc_u}",
        "kick": f"https://www.kick.com/{enc_u}",
        "youtube": f"https://www.youtube.com/@{enc_u}/live",
        "bigo": f"https://www.bigo.tv/{enc_u}",
        "pandalive": f"https://www.pandalive.co.kr/play/{enc_u}",
        "afreecatv": f"https://play.sooplive.co.kr/{enc_u}",
        "liveme": f"https://www.liveme.com/u/{enc_u}",
        "tango": f"https://tango.me/stream/{enc_u}",
        "chzzk": f"https://chzzk.naver.com/{enc_u}",
        "twitcast": f"https://twitcasting.tv/{enc_u}",
        "younow": f"https://www.younow.com/{enc_u}",
        "kwai": f"https://www.kwai.com/@{enc_u}",
        "nimotv": f"https://www.nimo.tv/live/{enc_u}",
        "vklive": f"https://live.vkvideo.ru/{enc_u}",
    }
    return mapping.get(plat, f"{BASE_MY}/my/{plat}/@{enc_u}")


def _decode_avatar_url(raw_val):
    """Decode base64 avatar URLs returned by checkUser or return plain HTTPS URLs as-is."""
    if not raw_val or not isinstance(raw_val, str):
        return ""
    val = raw_val.strip()
    if val.startswith("http://") or val.startswith("https://"):
        return val
    try:
        pad = "=" * (-len(val) % 4)
        decoded = base64.b64decode(val + pad).decode("utf-8", errors="ignore").strip()
        if decoded.startswith("http://") or decoded.startswith("https://"):
            return decoded
    except Exception:
        pass
    return ""


def normalize_recording(rec):
    if not isinstance(rec, dict) or "documentId" not in rec:
        return None
    doc_id = rec["documentId"]
    sources_raw = [s for s in (rec.get("sources") or []) if isinstance(s, dict)]
    has_done_source = any(s.get("state") == "done" for s in sources_raw)
    done_sources = [s for s in sources_raw if s.get("state") == "done"] or sources_raw
    is_live = any(s.get("state") in ("recording", "uploading", "live", "active") for s in sources_raw) or bool(rec.get("isRecording"))

    first_src = done_sources[0] if done_sources else None
    last_src = done_sources[-1] if done_sources else first_src

    parts = []
    calc_dur = 0.0
    calc_size = 0
    for idx, s in enumerate(done_sources, start=1):
        dur = float(s.get("duration") or 0)
        sz = int(s.get("sizeBytes") or 0)
        calc_dur += dur
        calc_size += sz
        part_img_name = "screenshot.jpg" if (s.get("state") != "done" and not has_done_source) else "preview.jpg"
        parts.append(
            {
                "part": idx,
                "documentId": s.get("documentId"),
                "duration": round(dur, 1),
                "width": s.get("width") or 0,
                "height": s.get("height") or 0,
                "sizeBytes": sz,
                "state": s.get("state") or "done",
                "bucket": s.get("bucket") or "",
                "path": s.get("path") or "",
                "previewUrl": build_image_url(doc_id, part_img_name, s),
                "posterUrl": build_image_url(doc_id, "screenshot.jpg", s),
            }
        )

    total_dur = float(rec.get("totalDuration") or 0)
    if calc_dur > total_dur:
        total_dur = round(calc_dur)

    total_size = int(rec.get("totalSizeBytes") or 0)
    if calc_size > total_size:
        total_size = calc_size

    follower = rec.get("follower") or {}
    avatar_obj = follower.get("avatar") or {}
    avatar_url = ""
    if isinstance(avatar_obj, dict):
        avatar_url = avatar_obj.get("url") or ""
        if not avatar_url and isinstance(avatar_obj.get("formats"), dict):
            avatar_url = (
                (avatar_obj["formats"].get("thumbnail") or {}).get("url")
                or (avatar_obj["formats"].get("small") or {}).get("url")
                or ""
            )
    elif isinstance(avatar_obj, str):
        avatar_url = _decode_avatar_url(avatar_obj)

    ftype = follower.get("type") or "tiktok"
    fuser = follower.get("username") or "unknown"

    if is_live and not has_done_source:
        preview_url = build_image_url(doc_id, "screenshot.jpg", last_src)
        poster_url = preview_url
    else:
        preview_url = build_image_url(doc_id, "preview.jpg", first_src)
        poster_url = build_image_url(doc_id, "screenshot.jpg", last_src)

    return {
        "id": rec.get("id"),
        "documentId": doc_id,
        "createdAt": rec.get("createdAt"),
        "totalDuration": round(total_dur),
        "viewsCount": rec.get("viewsCount") or 0,
        "downloadsCount": rec.get("downloadsCount") or 0,
        "totalSizeBytes": total_size,
        "previewUrl": preview_url,
        "posterUrl": poster_url,
        "partsCount": max(1, len(parts)) if done_sources else 0,
        "parts": parts,
        "isLive": is_live,
        "hasPlayableArchive": bool(has_done_source),
        "liveUrl": build_external_live_url(ftype, fuser),
        "width": (first_src or {}).get("width") or 0,
        "height": (first_src or {}).get("height") or 0,
        "follower": {
            "username": fuser,
            "nickname": (follower.get("nickname") or "").strip(),
            "countryCode": (follower.get("countryCode") or "").strip(),
            "type": ftype,
            "avatarUrl": avatar_url,
            "profileUrl": f"{BASE_MY}/my/{ftype}/@{fuser}",
        },
    }


def parse_action_response(text):
    """Parse Next.js Server Action RSC response lines (`1:{...}`, `2:[...]`, `1:14289`, etc.)."""
    first_dict = None
    first_list = None
    first_scalar = None
    priority_keys = ("data", "success", "ok", "error", "user", "isLive", "gate")

    for line in text.splitlines():
        stripped = line.strip()
        m_line = re.match(r"^[0-9a-f]+:(.+)$", stripped)
        if m_line and not stripped.startswith("0:"):
            payload_str = m_line.group(1).strip()
            if payload_str.startswith(("{", "[")):
                try:
                    obj = json.loads(payload_str)
                    if isinstance(obj, dict):
                        if any(k in obj for k in priority_keys):
                            return obj
                        if first_dict is None:
                            first_dict = obj
                    elif isinstance(obj, list) and first_list is None:
                        first_list = obj
                except Exception:
                    pass
            elif first_scalar is None and re.fullmatch(r"-?\d+(?:\.\d+)?|true|false", payload_str):
                try:
                    first_scalar = json.loads(payload_str)
                except Exception:
                    pass

    if first_dict is not None:
        return first_dict
    if first_list is not None:
        return first_list
    if first_scalar is not None:
        return first_scalar

    m = re.search(r'\{"data":\[.*\}', text, re.S)
    if m:
        try:
            return json.loads(m.group(0))
        except Exception:
            pass
    return None


def _post_my_action(path, action_name, payload, timeout=22):
    """Execute a Next.js Server Action on my.livestreamrecorder.com with session & ID auto-healing."""
    last_status = 0
    last_text = ""
    for attempt in range(2):
        s = get_session()
        aid = MY_ACTIONS.get(action_name, "")
        headers = {
            "Accept": "text/x-component",
            "Content-Type": "text/plain;charset=UTF-8",
            "Next-Action": aid,
            "Origin": BASE_MY,
            "Referer": f"{BASE_MY}{path}",
        }
        r = s.post(
            f"{BASE_MY}{path}",
            headers=headers,
            data=json.dumps(payload),
            timeout=timeout,
            allow_redirects=False,
        )
        r.encoding = "utf-8"
        last_status = r.status_code
        last_text = r.text
        if r.status_code in (301, 302, 303, 307, 308, 401, 403):
            login_and_save_session()
            reset_session()
            continue
        if r.status_code == 404 or r.headers.get("x-nextjs-action-not-found"):
            refresh_my_action_ids(force=(attempt > 0))
            continue
        if r.status_code == 200:
            parsed = parse_action_response(r.text)
            if parsed is not None:
                return parsed, r.status_code, r.text
            if attempt == 0:
                refresh_my_action_ids(force=False)
                continue
    return None, last_status, last_text


def extract_hydration_from_html(html):
    """Fallback parser that extracts recordings and follower metadata from Next.js SSR HTML."""
    chunks = re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)', html, re.S)
    full = ""
    for c in chunks:
        try:
            full += json.loads(f'"{c}"')
        except Exception:
            full += c

    recordings = []
    seen = set()
    dec = json.JSONDecoder()
    idx = 0
    while True:
        pos = full.find('{"createdAt":', idx)
        if pos == -1:
            break
        try:
            obj, end = dec.raw_decode(full, pos)
            if isinstance(obj, dict) and "documentId" in obj:
                did = obj["documentId"]
                if did not in seen and ("sources" in obj or "totalDuration" in obj):
                    seen.add(did)
                    norm = normalize_recording(obj)
                    if norm:
                        recordings.append(norm)
            idx = end
        except Exception:
            idx = pos + 1

    profile_info = None
    ppos = full.find('{"follower":{"id":')
    if ppos != -1:
        try:
            pobj, _ = dec.raw_decode(full, ppos)
            if isinstance(pobj, dict) and "follower" in pobj:
                f = pobj["follower"]
                av_obj = f.get("avatar") or {}
                av = av_obj.get("url") or ""
                if not av and isinstance(av_obj.get("formats"), dict):
                    av = (av_obj["formats"].get("thumbnail") or {}).get("url") or ""
                profile_info = {
                    "username": f.get("username"),
                    "nickname": f.get("nickname") or f.get("username"),
                    "type": f.get("type") or "tiktok",
                    "countryCode": f.get("countryCode") or "",
                    "recordingsCount": int(f.get("recordingsCount") or len(recordings)),
                    "viewsCount": int(f.get("viewsCount") or 0),
                    "lastRecordingAt": f.get("lastRecordingAt"),
                    "isRecording": bool(pobj.get("isRecording")),
                    "avatarUrl": av,
                }
        except Exception:
            pass

    return recordings, profile_info


def _call_explore_page(q_obj, page):
    parsed, _, _ = _post_my_action("/my/explore", "fetchRecordings", [q_obj, int(page)])
    if isinstance(parsed, dict) and "data" in parsed:
        raw_list = parsed.get("data") or []
        items = [x for x in (normalize_recording(r_it) for r_it in raw_list) if x]
        meta = (parsed.get("meta") or {}).get("pagination") or {}
        page_size = int(meta.get("pageSize") or 15)
        return items, len(raw_list) >= page_size
    return None, False


def fetch_explore_recordings(search=None, platform=None, sort="createdAt:desc", page=1, batch_pages=2):
    """Fetch 1 or multiple pages of Explore recordings in parallel without duplicates."""
    start_page = max(1, int(page))
    batch_pages = max(1, min(6, int(batch_pages)))
    q_obj = {
        "sort": sort or "createdAt:desc",
        "scope": None,
        "gender": None,
        "country": None,
        "language": None,
        "type": platform or None,
        "search": search or None,
        "dateRange": None,
        "duration": None,
        "origin": None,
    }

    pages_to_fetch = list(range(start_page, start_page + batch_pages))
    page_results = {}
    with ThreadPoolExecutor(max_workers=min(4, len(pages_to_fetch))) as ex:
        futs = {ex.submit(_call_explore_page, q_obj, p): p for p in pages_to_fetch}
        for fut in as_completed(futs):
            p = futs[fut]
            try:
                page_results[p] = fut.result()
            except Exception:
                page_results[p] = (None, False)

    first_items, _ = page_results.get(start_page, (None, False))
    if first_items is not None:
        combined = []
        seen = set()
        last_page_loaded = start_page
        has_more = False
        for p in pages_to_fetch:
            p_items, p_more = page_results.get(p, (None, False))
            if not p_items:
                has_more = False
                break
            last_page_loaded = p
            has_more = p_more
            for it in p_items:
                if it["documentId"] not in seen:
                    seen.add(it["documentId"])
                    combined.append(it)
            if not p_more:
                break
        return {
            "items": combined,
            "page": last_page_loaded,
            "nextPage": last_page_loaded + 1,
            "hasMore": has_more,
        }

    if start_page > 1:
        return {"items": [], "page": start_page, "nextPage": start_page, "hasMore": False}

    s = get_session()
    params = {}
    if search:
        params["search"] = search
    if platform:
        params["type"] = platform
    if sort and sort != "createdAt:desc":
        params["sort"] = sort
    r_html = s.get(f"{BASE_MY}/my/explore", params=params, timeout=25)
    r_html.raise_for_status()
    items, _ = extract_hydration_from_html(r_html.text)
    return {"items": items, "page": 1, "nextPage": 2, "hasMore": len(items) >= 15}


def _call_live_page(platform, page):
    parsed, _, _ = _post_my_action("/my/live", "fetchLiveRecordings", ["all", int(page), platform or None])
    if isinstance(parsed, dict) and "data" in parsed:
        raw_list = parsed.get("data") or []
        items = []
        for r_it in raw_list:
            norm = normalize_recording(r_it)
            if norm:
                norm["isLive"] = True
                items.append(norm)
        meta = (parsed.get("meta") or {}).get("pagination") or {}
        page_num = int(meta.get("page") or page)
        page_count = int(meta.get("pageCount") or 0)
        page_size = int(meta.get("pageSize") or 15)
        if page_count > 0:
            has_more = page_num < page_count
        else:
            has_more = len(raw_list) >= page_size
        return items, has_more
    return None, False


def fetch_live_recordings(platform=None, page=1, batch_pages=2):
    """Fetch currently live & recording streams from /my/live."""
    start_page = max(1, int(page))
    batch_pages = max(1, min(4, int(batch_pages)))
    pages_to_fetch = list(range(start_page, start_page + batch_pages))
    page_results = {}

    with ThreadPoolExecutor(max_workers=min(4, len(pages_to_fetch))) as ex:
        futs = {ex.submit(_call_live_page, platform, p): p for p in pages_to_fetch}
        for fut in as_completed(futs):
            p = futs[fut]
            try:
                page_results[p] = fut.result()
            except Exception:
                page_results[p] = (None, False)

    combined = []
    seen = set()
    last_page_loaded = start_page
    has_more = False
    for p in pages_to_fetch:
        p_items, p_more = page_results.get(p, (None, False))
        if not p_items:
            has_more = False
            break
        last_page_loaded = p
        has_more = p_more
        for it in p_items:
            if it["documentId"] not in seen:
                seen.add(it["documentId"])
                combined.append(it)
        if not p_more:
            break

    return {
        "items": combined,
        "page": last_page_loaded,
        "nextPage": last_page_loaded + 1,
        "hasMore": has_more,
    }


def _normalize_moment_segment(seg, is_quote=False):
    if not isinstance(seg, dict):
        return None
    raw_start = seg.get("start")
    raw_end = seg.get("end")
    global_start = seg.get("globalStart")
    part_start = float(raw_start or 0.0) if raw_start is not None else 0.0
    g_start = float(global_start) if global_start is not None else part_start

    if raw_end is not None:
        part_end = float(raw_end)
        delta = g_start - part_start
        g_end = max(g_start + 3.0, part_end + delta)
    else:
        g_end = g_start + 12.0

    frame_path = re.sub(r"^frames/", "", (seg.get("frame") or "").lstrip("/"))
    frame_url = f"{BASE_FRAMES}/{frame_path}" if frame_path else ""
    text = (seg.get("text") or "").strip()
    if is_quote and not text:
        return None
    return {
        "sourcePath": seg.get("source_path") or "",
        "partStart": round(part_start, 2),
        "globalStart": round(g_start, 2),
        "globalEnd": round(g_end, 2),
        "text": text,
        "score": round(float(seg.get("score") or 0.0), 3),
        "frameUrl": frame_url,
    }


TR_MOMENT_MAP = {
    "dans": "dancing",
    "dans ediyor": "dancing",
    "gülme": "laughing",
    "gulme": "laughing",
    "gülüyor": "laughing",
    "şarkı": "singing",
    "sarki": "singing",
    "şarkı söylüyor": "singing",
    "makyaj": "putting on makeup",
    "yemek": "cooking",
    "mutfak": "cooking",
    "oyun": "playing video games",
    "kedi": "cat",
    "köpek": "dog",
    "kopek": "dog",
    "evcil hayvan": "playing with a pet",
    "ağlama": "crying",
    "aglama": "crying",
    "müzik": "music",
    "muzik": "music",
    "spor": "working out",
    "egzersiz": "working out",
    "araba": "car",
    "sohbet": "talking",
    "telefon": "phone",
    "gece": "night",
    "kahve": "coffee",
    "yatak": "bed",
    "kamera": "camera",
    "öpücük": "kiss",
    "opucuk": "kiss",
    "kavga": "fight",
    "parti": "party",
    "koşu": "running",
    "kosu": "running",
}

MOMENTS_DISK_CACHE_FILE = os.path.join(DATA_DIR, "moments_cache.json")
MOMENTS_DISK_LOCK = threading.Lock()
MOMENTS_DISK_TTL = 21600  # 6 hours


def _translate_moment_query(raw_q):
    q = (raw_q or "").strip()
    mapped = TR_MOMENT_MAP.get(q.lower())
    return mapped or q


def _moments_disk_load_all():
    if not os.path.exists(MOMENTS_DISK_CACHE_FILE):
        return {}
    try:
        with open(MOMENTS_DISK_CACHE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _moments_disk_get(key_str):
    now = time.time()
    with MOMENTS_DISK_LOCK:
        store = _moments_disk_load_all()
        ent = store.get(key_str)
        if ent and (now - float(ent.get("ts") or 0) < MOMENTS_DISK_TTL):
            return ent
    return None


def _moments_disk_set(key_str, query_label, items, gate):
    now = time.time()
    with MOMENTS_DISK_LOCK:
        store = _moments_disk_load_all()
        store[key_str] = {
            "ts": now,
            "query": query_label,
            "items": items[:120],
            "gate": gate,
            "total": len(items),
        }
        # Trim oldest queries beyond 35 entries
        if len(store) > 35:
            ordered = sorted(store.items(), key=lambda kv: float((kv[1] or {}).get("ts") or 0), reverse=True)
            store = dict(ordered[:35])
        try:
            with open(MOMENTS_DISK_CACHE_FILE, "w", encoding="utf-8") as f:
                json.dump(store, f, ensure_ascii=False)
        except Exception:
            pass


def _moments_disk_recent_items(platform=None, limit=24):
    now = time.time()
    plat = (platform or "").strip().lower() or None
    out = []
    seen = set()
    cached_queries = []
    with MOMENTS_DISK_LOCK:
        store = _moments_disk_load_all()
    ordered = sorted(store.items(), key=lambda kv: float((kv[1] or {}).get("ts") or 0), reverse=True)
    for k_ent, ent in ordered:
        if not str(k_ent).startswith("v2|"):
            continue
        if not isinstance(ent, dict) or (now - float(ent.get("ts") or 0) >= MOMENTS_DISK_TTL):
            continue
        ql = (ent.get("query") or "").strip()
        if ql and ql not in cached_queries:
            cached_queries.append(ql)
        for it in (ent.get("items") or []):
            doc_id = it.get("documentId")
            if not doc_id or doc_id in seen:
                continue
            f_plat = ((it.get("follower") or {}).get("type") or "").lower()
            if plat and f_plat != plat:
                continue
            seen.add(doc_id)
            out.append(it)
            if len(out) >= limit:
                return out, cached_queries[:8]
    return out, cached_queries[:8]


def _direct_entry_to_card_item(d):
    rid = d.get("recordingId") or ""
    if not rid:
        return None
    plat = (d.get("platform") or "tiktok").lower()
    user = d.get("username") or "stream"
    return {
        "id": rid,
        "documentId": d.get("documentId") or f"direct_{rid}",
        "source": "direct",
        "directId": rid,
        "directVideoUrl": f"/api/direct/video/{rid}.mp4",
        "fullDownloadUrl": f"/api/direct/video/{rid}.mp4?download=1",
        "createdAt": d.get("createdAt") or "",
        "totalDuration": int(d.get("duration") or 0),
        "viewsCount": 0,
        "downloadsCount": 0,
        "totalSizeBytes": int(d.get("sizeBytes") or 0),
        "previewUrl": f"/api/direct/thumb/{rid}.jpg" if d.get("hasThumb") else (d.get("avatarUrl") or ""),
        "posterUrl": f"/api/direct/thumb/{rid}.jpg" if d.get("hasThumb") else (d.get("avatarUrl") or ""),
        "partsCount": 1,
        "parts": [],
        "isLive": False,
        "hasPlayableArchive": True,
        "liveUrl": build_external_live_url(plat, user),
        "width": int(d.get("width") or 0),
        "height": int(d.get("height") or 0),
        "moments": [],
        "quotes": [],
        "follower": {
            "username": user,
            "type": plat,
            "avatarUrl": d.get("avatarUrl") or "",
            "profileUrl": f"{BASE_MY}/my/{plat}/@{user}",
        },
    }


def fetch_moments_count(force=False):
    """Fetch total searchable broadcast count from /my/moments (10 min cache)."""
    cache_key = ("moments_count",)
    if not force:
        cached = _feed_cache_get(cache_key, ttl=600)
        if cached is not None:
            return cached

    parsed, _, _ = _post_my_action("/my/moments", "fetchSearchableCount", [], timeout=15)
    cnt = None
    if isinstance(parsed, (int, float)) and not isinstance(parsed, bool):
        cnt = int(parsed)
    elif isinstance(parsed, str) and parsed.strip().isdigit():
        cnt = int(parsed.strip())
    if cnt is not None and cnt > 0:
        _feed_cache_set(cache_key, cnt, ttl=600)
        return cnt
    return 0


def _moments_archive_fallback(clean_q, translated_q, platform, page_int, size_int, gate=None):
    """Unlimited fallback search across archive + finished local FFmpeg recordings (no quota exhaustion)."""
    combined = []
    seen = set()

    if "DIRECT_RECORDER" in globals():
        ql = clean_q.lower()
        tql = (translated_q or "").lower()
        for d in DIRECT_RECORDER.finished:
            u = (d.get("username") or "").lower()
            tit = (d.get("title") or "").lower()
            pl = (d.get("platform") or "").lower()
            if platform and pl != platform:
                continue
            if ql in u or ql in tit or (tql and (tql in u or tql in tit)):
                card = _direct_entry_to_card_item(d)
                if card and card["documentId"] not in seen:
                    seen.add(card["documentId"])
                    combined.append(card)

    exp = fetch_explore_recordings(
        search=clean_q,
        platform=platform or None,
        sort="createdAt:desc",
        page=page_int,
        batch_pages=2,
    )
    exp_items = exp.get("items") or []
    if not exp_items and translated_q and translated_q.lower() != clean_q.lower() and page_int == 1:
        exp = fetch_explore_recordings(
            search=translated_q,
            platform=platform or None,
            sort="createdAt:desc",
            page=1,
            batch_pages=2,
        )
        exp_items = exp.get("items") or []

    for it in exp_items:
        did = it.get("documentId")
        if did and did not in seen:
            seen.add(did)
            it.setdefault("moments", [])
            it.setdefault("quotes", [])
            combined.append(it)

    return {
        "items": combined[:size_int] if len(combined) > size_int and not exp.get("hasMore") else combined,
        "gate": gate or {"blocked": False},
        "total": len(combined),
        "page": page_int,
        "pageSize": size_int,
        "hasMore": bool(exp.get("hasMore")),
        "cached": False,
        "fallbackUnlimited": True,
        "translatedQuery": translated_q,
    }


def fetch_moments_search(
    query,
    kind="visual",
    platform=None,
    sort="relevance",
    min_dur=0,
    sens="normal",
    page=1,
    page_size=12,
    fresh=False,
    mode="auto",
):
    """Search scenes and dialogue inside indexed streams (/my/moments) with disk cache & accurate filter alignment."""
    clean_q = (query or "").strip()
    search_q = _translate_moment_query(clean_q)
    raw_kind = (kind or "visual").strip().lower()
    if raw_kind == "moments":
        raw_kind = "visual"
    elif raw_kind == "quotes":
        raw_kind = "speech"
    clean_kind = raw_kind if raw_kind in ("visual", "speech", "all") else "visual"
    clean_sort = sort if sort in ("relevance", "newest", "oldest") else "relevance"
    clean_plat = (platform or "").strip().lower()
    min_dur_int = max(0, int(min_dur or 0))
    page_int = max(1, int(page or 1))
    size_int = max(1, min(30, int(page_size or 12)))

    if sens in MOMENT_SENS_MAP:
        sens_score = MOMENT_SENS_MAP[sens]
    else:
        try:
            sens_score = round(min(0.95, max(0.25, float(sens))), 2)
        except Exception:
            sens_score = MOMENT_SENS_MAP["normal"]

    if not clean_q:
        return fetch_moments_feed(platform=clean_plat or None, page=page_int, page_size=size_int)

    if mode == "archive":
        return _moments_archive_fallback(clean_q, search_q, clean_plat or None, page_int, size_int)

    cache_key = (
        "moments_search_v2",
        search_q.lower(),
        clean_kind,
        clean_sort,
        min_dur_int,
        sens_score,
        clean_plat,
    )
    disk_key = "v2|" + "|".join(str(x) for x in cache_key[1:])

    raw_res = None if fresh else _feed_cache_get(cache_key, ttl=MOMENTS_DISK_TTL)
    from_cache = raw_res is not None
    if raw_res is None and not fresh:
        disk_ent = _moments_disk_get(disk_key)
        if disk_ent:
            raw_res = {
                "items": disk_ent.get("items") or [],
                "gate": disk_ent.get("gate") or {"blocked": False},
                "total": int(disk_ent.get("total") or len(disk_ent.get("items") or [])),
            }
            _feed_cache_set(cache_key, raw_res, ttl=MOMENTS_DISK_TTL)
            from_cache = True

    if raw_res is None:
        payload = [search_q, clean_kind, "en", clean_sort, min_dur_int, sens_score, clean_plat]
        parsed, status_code, _ = _post_my_action("/my/moments", "fetchSearch", payload, timeout=25)
        if not isinstance(parsed, dict):
            return _moments_archive_fallback(
                clean_q, search_q, clean_plat or None, page_int, size_int, gate={"blocked": False, "error": f"HTTP {status_code}"}
            )

        gate = parsed.get("gate") or {}
        raw_list = parsed.get("data") or []
        norm_items = []
        seen_ids = set()
        for rec in raw_list:
            norm = normalize_recording(rec)
            if not norm or norm["documentId"] in seen_ids:
                continue
            seen_ids.add(norm["documentId"])

            moments = [
                x for x in (_normalize_moment_segment(m, is_quote=False) for m in (rec.get("_moments") or [])) if x
            ]
            quotes = [
                x for x in (_normalize_moment_segment(q_it, is_quote=True) for q_it in (rec.get("_quotes") or [])) if x
            ]
            norm["moments"] = moments
            norm["quotes"] = quotes
            norm["momentTitle"] = (rec.get("_title") or "").strip()
            norm["momentDescription"] = (rec.get("_description") or "").strip()
            if moments and moments[0].get("frameUrl"):
                norm["momentThumbUrl"] = moments[0]["frameUrl"]
            norm_items.append(norm)

        if gate.get("blocked") and not norm_items:
            return {
                "items": [],
                "gate": gate,
                "total": 0,
                "page": page_int,
                "pageSize": size_int,
                "hasMore": False,
                "cached": False,
                "fallbackUnlimited": False,
                "translatedQuery": search_q,
                "originalMomentsUrl": f"{BASE_MY}/my/moments?q={quote(search_q)}",
            }

        raw_res = {
            "items": norm_items,
            "gate": gate,
            "total": len(norm_items),
        }
        if not gate.get("blocked"):
            _feed_cache_set(cache_key, raw_res, ttl=MOMENTS_DISK_TTL)
            _moments_disk_set(disk_key, search_q, norm_items, gate)

    all_items = raw_res.get("items") or []
    start_idx = (page_int - 1) * size_int
    page_items = all_items[start_idx : start_idx + size_int]
    return {
        "items": page_items,
        "gate": raw_res.get("gate") or {"blocked": False},
        "total": len(all_items),
        "page": page_int,
        "pageSize": size_int,
        "hasMore": (start_idx + size_int) < len(all_items),
        "cached": from_cache,
        "fallbackUnlimited": False,
        "translatedQuery": search_q,
        "originalMomentsUrl": f"{BASE_MY}/my/moments?q={quote(search_q)}",
    }


def fetch_moments_feed(platform=None, page=1, page_size=12):
    """Default curated/instant Moments feed so opening Anlar immediately shows playable videos."""
    plat = (platform or "").strip().lower() or None
    page_int = max(1, int(page or 1))
    size_int = max(1, min(30, int(page_size or 12)))

    combined = []
    seen = set()
    cached_queries = []

    if page_int == 1:
        cached_items, cached_queries = _moments_disk_recent_items(platform=plat, limit=12)
        for it in cached_items:
            did = it.get("documentId")
            if did and did not in seen:
                seen.add(did)
                combined.append(it)

        if "DIRECT_RECORDER" in globals():
            for d in DIRECT_RECORDER.finished[:8]:
                if plat and (d.get("platform") or "").lower() != plat:
                    continue
                card = _direct_entry_to_card_item(d)
                if card and card["documentId"] not in seen:
                    seen.add(card["documentId"])
                    combined.append(card)

    exp = fetch_explore_recordings(
        search=None,
        platform=plat,
        sort="createdAt:desc",
        page=page_int,
        batch_pages=1,
    )
    for it in (exp.get("items") or []):
        did = it.get("documentId")
        if did and did not in seen:
            seen.add(did)
            it.setdefault("moments", [])
            it.setdefault("quotes", [])
            combined.append(it)

    return {
        "items": combined[: size_int + 12] if page_int == 1 else combined,
        "gate": {"blocked": False},
        "total": len(combined),
        "page": page_int,
        "pageSize": size_int,
        "hasMore": bool(exp.get("hasMore")),
        "cached": False,
        "isCuratedFeed": True,
        "cachedQueries": cached_queries,
    }


def _call_profile_page(platform, clean_user, sort, page):
    encoded_user = f"%40{clean_user}"
    payload = [platform, encoded_user, {"sort": sort or "createdAt:desc"}, int(page)]
    parsed, _, _ = _post_my_action(f"/my/{platform}/@{clean_user}", "fetchProfileRecordings", payload)
    if isinstance(parsed, dict) and "data" in parsed:
        raw_list = parsed.get("data") or []
        items = [x for x in (normalize_recording(r_it) for r_it in raw_list) if x]
        meta = (parsed.get("meta") or {}).get("pagination") or {}
        page_size = int(meta.get("pageSize") or 15)
        return items, len(raw_list) >= page_size
    return None, False


def _fetch_profile_meta_html(platform, clean_user):
    """Fetch true profile stats (exact recordingsCount, country, avatar, live status) from profile HTML."""
    cache_key = (platform, clean_user.lower())
    cached = PROFILE_META_CACHE.get(cache_key)
    if cached and (time.time() - cached["ts"] < 300):
        return cached["data"], []
    try:
        s = get_session()
        r_html = s.get(f"{BASE_MY}/my/{platform}/@{clean_user}", timeout=18)
        if r_html.status_code == 200:
            html_items, p_info = extract_hydration_from_html(r_html.text)
            if p_info:
                PROFILE_META_CACHE[cache_key] = {"data": p_info, "ts": time.time()}
            return p_info, html_items
    except Exception:
        pass
    return None, []


def _normalize_direct_recording(it):
    rec_id = it["recordingId"]
    plat = (it.get("platform") or "tiktok").lower()
    user = it.get("username") or "stream"
    thumb_url = f"/api/direct/thumb/{rec_id}.jpg" if it.get("hasThumb") else (it.get("avatarUrl") or "")
    vid_url = f"/api/direct/video/{rec_id}.mp4"
    dl_url = f"/api/direct/video/{rec_id}.mp4?download=1"
    return {
        "id": rec_id,
        "documentId": it.get("documentId") or f"direct_{rec_id}",
        "source": "direct",
        "directId": rec_id,
        "directVideoUrl": vid_url,
        "fullDownloadUrl": dl_url,
        "createdAt": it.get("createdAt") or "",
        "totalDuration": int(it.get("duration") or 0),
        "viewsCount": 0,
        "downloadsCount": 0,
        "totalSizeBytes": int(it.get("sizeBytes") or 0),
        "previewUrl": thumb_url,
        "posterUrl": thumb_url,
        "partsCount": 1,
        "parts": [
            {
                "part": 1,
                "documentId": rec_id,
                "duration": int(it.get("duration") or 0),
                "width": int(it.get("width") or 0),
                "height": int(it.get("height") or 0),
                "sizeBytes": int(it.get("sizeBytes") or 0),
                "state": "done",
                "url": vid_url,
                "downloadUrl": dl_url,
                "previewUrl": thumb_url,
                "posterUrl": thumb_url,
            }
        ],
        "isLive": False,
        "hasPlayableArchive": True,
        "liveUrl": build_external_live_url(plat, user),
        "width": int(it.get("width") or 0),
        "height": int(it.get("height") or 0),
        "follower": {
            "username": user,
            "type": plat,
            "avatarUrl": it.get("avatarUrl") or thumb_url,
            "profileUrl": f"{BASE_MY}/my/{plat}/@{user}",
        },
    }


def fetch_profile_data(platform="tiktok", username="", sort="createdAt:desc", page=1, batch_pages=2, include_direct=False):
    """Fetch creator profile recordings in fast parallel page batches + true total recordingsCount."""
    clean_user = (username or "").strip().lstrip("@")
    if not clean_user:
        raise ValueError("Kullanici adi gerekli")
    start_page = max(1, int(page))
    batch_pages = max(1, min(8, int(batch_pages)))

    def _run_for_platform(plat):
        pages_to_fetch = list(range(start_page, start_page + batch_pages))
        page_results = {}
        meta_future = None

        with ThreadPoolExecutor(max_workers=min(8, len(pages_to_fetch) + 1)) as ex:
            if start_page == 1 or (plat, clean_user.lower()) not in PROFILE_META_CACHE:
                meta_future = ex.submit(_fetch_profile_meta_html, plat, clean_user)
            futs = {ex.submit(_call_profile_page, plat, clean_user, sort, p): p for p in pages_to_fetch}
            for fut in as_completed(futs):
                p = futs[fut]
                try:
                    page_results[p] = fut.result()
                except Exception:
                    page_results[p] = (None, False)
            p_info, html_fallback_items = meta_future.result() if meta_future else (
                (PROFILE_META_CACHE.get((plat, clean_user.lower())) or {}).get("data"),
                [],
            )

        combined = []
        seen = set()
        last_page_loaded = start_page
        has_more = False
        first_items, _ = page_results.get(start_page, (None, False))

        if first_items is not None:
            for p in pages_to_fetch:
                p_items, p_more = page_results.get(p, (None, False))
                if not p_items:
                    has_more = False
                    break
                last_page_loaded = p
                has_more = p_more
                for it in p_items:
                    if it["documentId"] not in seen:
                        seen.add(it["documentId"])
                        combined.append(it)
                if not p_more:
                    break
        elif start_page == 1 and html_fallback_items:
            combined = html_fallback_items
            has_more = len(combined) >= 15

        return combined, p_info, last_page_loaded, has_more

    items, profile_info, last_page, has_more = _run_for_platform(platform)

    if not items and start_page == 1:
        try:
            exp = fetch_explore_recordings(search=clean_user, page=1, batch_pages=1)
            for eit in exp.get("items") or []:
                f = eit.get("follower") or {}
                if (f.get("username") or "").lower() == clean_user.lower() and f.get("type") and f["type"] != platform:
                    platform = f["type"]
                    items, profile_info, last_page, has_more = _run_for_platform(platform)
                    break
        except Exception:
            pass

    direct_items = []
    direct_active = None
    if include_direct and start_page == 1 and "DIRECT_RECORDER" in globals():
        fin_list, act_item = DIRECT_RECORDER.list_recordings_for_creator(platform, clean_user)
        direct_active = act_item
        direct_items = [_normalize_direct_recording(x) for x in fin_list]
        if direct_items:
            seen_dids = {x["documentId"] for x in items}
            items = [d for d in direct_items if d["documentId"] not in seen_dids] + items

    if not profile_info and items:
        f = items[0].get("follower") or {}
        profile_info = {
            "username": f.get("username") or clean_user,
            "nickname": f.get("username") or clean_user,
            "type": f.get("type") or platform,
            "countryCode": "",
            "recordingsCount": len(items),
            "viewsCount": sum(x.get("viewsCount") or 0 for x in items),
            "lastRecordingAt": items[0].get("createdAt"),
            "isRecording": bool(direct_active) or any(x.get("isLive") for x in items),
            "avatarUrl": f.get("avatarUrl") or "",
        }
    elif not profile_info and start_page == 1 and "DIRECT_RECORDER" in globals():
        # Creator not indexed yet on livestreamrecorder.com -> still render real live/tracked profile!
        tracked_match = None
        if include_direct:
            tracked_match = next(
                (
                    t
                    for t in _load_tracked()
                    if (t.get("username") or "").lower() == clean_user.lower()
                    and (t.get("platform") or "").lower() == platform
                ),
                None,
            )
        live_probe = DIRECT_RECORDER.resolve_live_channel(platform, clean_user, use_cache=True)
        if tracked_match or live_probe.get("isLive") or live_probe.get("avatarUrl") or live_probe.get("roomId"):
            profile_info = {
                "username": clean_user,
                "nickname": live_probe.get("nickname") or (tracked_match or {}).get("nickname") or clean_user,
                "type": platform,
                "countryCode": (tracked_match or {}).get("countryCode") or "",
                "recordingsCount": len(items),
                "viewsCount": 0,
                "lastRecordingAt": direct_active.get("startedAt") if direct_active else None,
                "isRecording": bool(direct_active) or bool(live_probe.get("isLive")),
                "viewerCount": int(live_probe.get("viewerCount") or 0),
                "liveTitle": live_probe.get("title") or "",
                "avatarUrl": live_probe.get("avatarUrl") or (tracked_match or {}).get("avatarUrl") or "",
            }
    elif profile_info:
        if direct_active:
            profile_info["isRecording"] = True
        if direct_items:
            profile_info["recordingsCount"] = max(
                int(profile_info.get("recordingsCount") or 0) + len(direct_items),
                len(items),
            )

    total_expected = int((profile_info or {}).get("recordingsCount") or len(items) or 0)

    return {
        "profile": profile_info,
        "platform": platform,
        "totalCount": total_expected,
        "items": items,
        "directActive": direct_active,
        "page": last_page,
        "nextPage": last_page + 1,
        "hasMore": has_more,
    }


# ----------------------------------------------------------------------
# Zero-PC-Storage Cloud Auto-Recorder Logic
# ----------------------------------------------------------------------
def cloud_check_creator(username, platform):
    """Look up any streamer on remote servers via checkUser + profile metadata enrichment."""
    clean_user = (username or "").strip().lstrip("@")
    plat = (platform or "tiktok").strip().lower()
    if not clean_user:
        return {"ok": False, "found": False, "error": "Kullanici adi bos olamaz"}

    parsed, _, _ = _post_my_action("/my/search", "checkUser", [clean_user, plat], timeout=22)
    user_info = None
    found = False
    if isinstance(parsed, dict) and parsed.get("success") and isinstance(parsed.get("user"), dict):
        u = parsed["user"]
        found = True
        user_info = {
            "username": u.get("username") or clean_user,
            "type": (u.get("type") or plat).lower(),
            "nickname": u.get("nickname") or u.get("username") or clean_user,
            "avatarUrl": _decode_avatar_url(u.get("avatar") or ""),
            "uniqueId": u.get("uniqueId") or "",
            "countryCode": u.get("countryCode") or "",
            "recordingsCount": 0,
        }

    # Enrich with existing cloud archive count / avatar if profile already exists
    p_info, _ = _fetch_profile_meta_html(plat, clean_user)
    if p_info:
        if user_info is None:
            found = True
            user_info = {
                "username": p_info.get("username") or clean_user,
                "type": (p_info.get("type") or plat).lower(),
                "nickname": p_info.get("nickname") or p_info.get("username") or clean_user,
                "avatarUrl": p_info.get("avatarUrl") or "",
                "uniqueId": "",
                "countryCode": p_info.get("countryCode") or "",
                "recordingsCount": int(p_info.get("recordingsCount") or 0),
                "isRecording": bool(p_info.get("isRecording")),
            }
        else:
            user_info["recordingsCount"] = int(p_info.get("recordingsCount") or 0)
            if not user_info["avatarUrl"] and p_info.get("avatarUrl"):
                user_info["avatarUrl"] = p_info["avatarUrl"]
            if not user_info["countryCode"] and p_info.get("countryCode"):
                user_info["countryCode"] = p_info["countryCode"]

    return {"ok": True, "found": found, "user": user_info}


def _invoke_cloud_follow(clean_user, plat, unique_id=""):
    args = [clean_user, plat, unique_id] if unique_id else [clean_user, plat]
    parsed, _, _ = _post_my_action("/my/search", "follow", args, timeout=22)
    if isinstance(parsed, dict) and ("success" in parsed or "error" in parsed):
        return parsed
    parsed2, _, _ = _post_my_action(
        f"/my/{plat}/@{clean_user}",
        "followUser",
        [{"username": clean_user, "type": plat}],
        timeout=22,
    )
    return parsed2 if isinstance(parsed2, dict) else {"error": "Sunucu yanit vermedi"}


def cloud_track_creator(username, platform, unique_id="", nickname="", avatar_url="", owner_id="admin"):
    """Register a creator for 24/7 cloud auto-recording on remote servers (0 MB saved on local PC)."""
    clean_user = (username or "").strip().lstrip("@")
    plat = (platform or "tiktok").strip().lower()
    if not clean_user:
        raise ValueError("Kullanici adi gerekli")

    country_code = ""
    recs_count = 0
    if not unique_id or not avatar_url:
        chk = cloud_check_creator(clean_user, plat)
        if chk.get("user"):
            cu = chk["user"]
            unique_id = unique_id or cu.get("uniqueId") or ""
            nickname = nickname or cu.get("nickname") or clean_user
            avatar_url = avatar_url or cu.get("avatarUrl") or ""
            country_code = cu.get("countryCode") or ""
            recs_count = int(cu.get("recordingsCount") or 0)

    res = _invoke_cloud_follow(clean_user, plat, unique_id)
    if isinstance(res, dict) and res.get("error") == "MAX_3_FOLLOWERS":
        print(f"[sestompe] Hesap 3-yayinci takip limitine ulasti -> Yeni temp-mail hesabina geciliyor...")
        switch_to_new_temp_account()
        res = _invoke_cloud_follow(clean_user, plat, unique_id)

    is_success = bool(isinstance(res, dict) and res.get("success"))
    err_code = (res.get("error") if isinstance(res, dict) else "") or ""

    if is_success:
        cloud_status = "recording"
        status_msg = "Bulut sunucuda 7/24 oto-kayıt aktif (PC kapalıyken bile kaydeder)"
    else:
        cloud_status = "watchlist"
        if "FOLLOWER_BLOCKED" in err_code:
            status_msg = "Bu yayıncı bulut kayıt koruma listesinde (mevcut arşiv izlenebilir)"
        elif err_code:
            status_msg = f"Bulut izleme listesinde ({err_code})"
        else:
            status_msg = "İzleme listesine eklendi (bulut arşiv takip ediliyor)"

    # Best-effort live status check
    is_live = False
    try:
        live_res, _, _ = _post_my_action(
            f"/my/{plat}/@{clean_user}",
            "triggerLiveStatusCheck",
            [clean_user, plat],
            timeout=15,
        )
        if isinstance(live_res, dict) and live_res.get("ok"):
            is_live = bool(live_res.get("isLive"))
    except Exception:
        pass

    now_str = _now_iso()
    clean_owner = (owner_id or "admin").strip() or "admin"
    entry = {
        "username": clean_user,
        "platform": plat,
        "nickname": nickname or clean_user,
        "avatarUrl": avatar_url or "",
        "uniqueId": unique_id or "",
        "countryCode": country_code,
        "cloudStatus": cloud_status,
        "statusMessage": status_msg,
        "accountEmail": _get_active_email(),
        "isLive": is_live,
        "recordingsCount": recs_count,
        "addedAt": now_str,
        "lastCheckedAt": now_str,
        "ownerIds": [clean_owner],
        "autoRecordByUser": {clean_owner: True},
        "autoRecord": True,
    }

    tracked = _load_tracked()
    updated = False
    for i, item in enumerate(tracked):
        if (item.get("username") or "").lower() == clean_user.lower() and (item.get("platform") or "").lower() == plat:
            entry["addedAt"] = item.get("addedAt") or now_str
            owners = [str(o) for o in (item.get("ownerIds") or ["admin"]) if o]
            if clean_owner not in owners:
                owners.append(clean_owner)
            per_user = dict(item.get("autoRecordByUser") or {})
            for o in owners:
                if o not in per_user:
                    per_user[o] = item.get("autoRecord") is not False
            per_user[clean_owner] = True
            entry["ownerIds"] = owners
            entry["autoRecordByUser"] = per_user
            entry["autoRecord"] = True
            tracked[i] = entry
            updated = True
            break
    if not updated:
        tracked.insert(0, entry)
    _save_tracked(tracked)

    return {"ok": True, "cloudSuccess": is_success, "errorCode": err_code, "item": entry}


def _ensure_creator_ownership(user_id, platform, username, auto_record=False):
    clean_user = (username or "").strip().lstrip("@")
    plat = (platform or "tiktok").strip().lower()
    clean_owner = (user_id or "admin").strip() or "admin"
    if not clean_user:
        return
    tracked = _load_tracked()
    now_str = _now_iso()
    for i, item in enumerate(tracked):
        if (item.get("username") or "").lower() == clean_user.lower() and (item.get("platform") or "").lower() == plat:
            owners = [str(o) for o in (item.get("ownerIds") or ["admin"]) if o]
            if clean_owner in owners:
                return
            per_user = dict(item.get("autoRecordByUser") or {})
            for o in owners:
                if o not in per_user:
                    per_user[o] = item.get("autoRecord") is not False
            owners.append(clean_owner)
            per_user[clean_owner] = bool(auto_record)
            updated_it = dict(item)
            updated_it["ownerIds"] = owners
            updated_it["autoRecordByUser"] = per_user
            if auto_record:
                updated_it["autoRecord"] = True
            tracked[i] = updated_it
            _save_tracked(tracked)
            return

    tracked.insert(0, {
        "username": clean_user,
        "platform": plat,
        "nickname": clean_user,
        "avatarUrl": "",
        "uniqueId": "",
        "countryCode": "",
        "cloudStatus": "watchlist" if not auto_record else "recording",
        "statusMessage": "Manuel canlı kayıt sahibi",
        "accountEmail": _get_active_email(),
        "isLive": True,
        "recordingsCount": 0,
        "addedAt": now_str,
        "lastCheckedAt": now_str,
        "ownerIds": [clean_owner],
        "autoRecordByUser": {clean_owner: bool(auto_record)},
        "autoRecord": bool(auto_record),
    })
    _save_tracked(tracked)


def cloud_untrack_creator(username, platform, owner_id="admin", is_admin=True):
    clean_user = (username or "").strip().lstrip("@")
    plat = (platform or "tiktok").strip().lower()
    clean_owner = (owner_id or "admin").strip() or "admin"

    tracked = _load_tracked()
    new_list = []
    fully_removed = False
    found = False
    for it in tracked:
        match = (it.get("username") or "").lower() == clean_user.lower() and (it.get("platform") or "").lower() == plat
        if not match:
            new_list.append(it)
            continue
        found = True
        owners = [str(o) for o in (it.get("ownerIds") or ["admin"]) if o]
        if is_admin and clean_owner not in owners:
            fully_removed = True
            continue
        remaining = [o for o in owners if o != clean_owner]
        if remaining:
            updated_it = dict(it)
            updated_it["ownerIds"] = remaining
            per_user = dict(it.get("autoRecordByUser") or {})
            per_user.pop(clean_owner, None)
            updated_it["autoRecordByUser"] = per_user
            active_ids = _active_member_ids_set()
            updated_it["autoRecord"] = any(
                (o in active_ids) and (per_user.get(o, True) is not False)
                for o in remaining
            )
            new_list.append(updated_it)
        else:
            fully_removed = True

    _save_tracked(new_list)

    if fully_removed:
        if "DIRECT_RECORDER" in globals():
            try:
                DIRECT_RECORDER.stop_creator_recording(plat, clean_user)
            except Exception:
                pass
        try:
            _post_my_action(
                f"/my/{plat}/@{clean_user}",
                "unfollow",
                [{"username": clean_user, "type": plat}],
                timeout=15,
            )
        except Exception:
            pass

    return {"ok": True, "removed": found, "fullyRemoved": fully_removed}


def cloud_check_live(username, platform):
    clean_user = (username or "").strip().lstrip("@")
    plat = (platform or "tiktok").strip().lower()
    res, _, _ = _post_my_action(
        f"/my/{plat}/@{clean_user}",
        "triggerLiveStatusCheck",
        [clean_user, plat],
        timeout=18,
    )
    is_live = bool(isinstance(res, dict) and res.get("isLive"))
    err = res.get("error") if isinstance(res, dict) else None

    # Refresh latest cloud recording count cleanly
    PROFILE_META_CACHE.pop((plat, clean_user.lower()), None)
    p_info, _ = _fetch_profile_meta_html(plat, clean_user)
    recs_count = int((p_info or {}).get("recordingsCount") or 0)
    if p_info and p_info.get("isRecording"):
        is_live = True

    tracked = _load_tracked()
    changed = False
    for it in tracked:
        if (it.get("username") or "").lower() == clean_user.lower() and (it.get("platform") or "").lower() == plat:
            it["isLive"] = is_live
            it["lastCheckedAt"] = _now_iso()
            if recs_count:
                it["recordingsCount"] = recs_count
            if p_info and p_info.get("avatarUrl") and not it.get("avatarUrl"):
                it["avatarUrl"] = p_info["avatarUrl"]
            changed = True
            break
    if changed:
        _save_tracked(tracked)

    return {
        "ok": True,
        "isLive": is_live,
        "recordingsCount": recs_count,
        "error": err,
        "raw": res,
    }


class RecordingInProgressError(RuntimeError):
    """Raised when an active live broadcast does not yet have a finalized HLS playlist."""


def resolve_video_stream(doc_id):
    """Thread-safe video unlocker & unified HLS playlist resolver.
    Only called when the user clicks Play or Download (never on hover!).
    If the current account's free video quota is reached ('upgrade'), automatically switches to a fresh temp-mail account.
    """
    with RESOLVE_LOCK:
        now = time.time()
        cached = PLAYLIST_CACHE.get(doc_id)
        if cached and (now - cached["ts"] < 600):
            return cached

        s = get_session()
        req_headers = {
            "Origin": BASE_MY,
            "Referer": f"{BASE_MY}/my/explore",
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Dest": "empty",
        }

        r_acc = s.post(
            f"{BASE_MY}/api/video-access/{doc_id}",
            headers=req_headers,
            timeout=15,
        )
        acc_json = {}
        try:
            acc_json = r_acc.json()
        except Exception:
            pass

        if not acc_json.get("allowed"):
            print(
                f"[sestompe] Hesap izleme limiti doldu ({acc_json}) -> Yeni temp-mail hesabina geciliyor..."
            )
            switch_to_new_temp_account()
            s = get_session()
            r_acc = s.post(
                f"{BASE_MY}/api/video-access/{doc_id}",
                headers=req_headers,
                timeout=15,
            )
            try:
                acc_json = r_acc.json()
            except Exception:
                acc_json = {}

        if not acc_json.get("allowed"):
            raise RuntimeError(
                f"Video erisimi acilamadi ({acc_json.get('reason') or r_acc.status_code})."
            )

        r_m3u8 = s.get(
            f"{BASE_MY}/my/video/{doc_id}/playlist.m3u8",
            headers=req_headers,
            timeout=15,
        )
        if r_m3u8.status_code == 404:
            raise RecordingInProgressError(
                "Bu yayın şu an bulut sunucuda canlı olarak kaydediliyor. "
                "İlk bölüm tamamlandığında veya yayın bittiğinde burada otomatik oynatılabilir olacak."
            )
        r_m3u8.raise_for_status()
        m3u8_text = r_m3u8.text

        part_urls = []
        for u in re.findall(r'https://[^\s"\']+', m3u8_text):
            if u not in part_urls:
                part_urls.append(u)

        extinfs = [float(x) for x in re.findall(r"#EXTINF:([0-9.]+)", m3u8_text)]
        exact_duration = round(sum(extinfs), 1) if extinfs else 0

        result = {
            "documentId": doc_id,
            "m3u8": m3u8_text,
            "partUrls": part_urls,
            "exactDuration": exact_duration,
            "segmentsCount": len(extinfs),
            "ts": now,
        }
        PLAYLIST_CACHE[doc_id] = result
        return result


def fetch_video_activities(doc_id):
    if doc_id in ACTIVITY_CACHE:
        return ACTIVITY_CACHE[doc_id]
    ACTIVITY_CACHE[doc_id] = []
    return []


# ----------------------------------------------------------------------
# Multi-User Auth, Personal Favorites & Admin User Management Routes
# ----------------------------------------------------------------------
@app.route("/login", methods=["GET", "POST"])
def login_page():
    next_url = (request.values.get("next") or "/").strip()
    if not next_url.startswith("/") or next_url.startswith("//") or "\\" in next_url or not next_url.isprintable():
        next_url = "/"

    if request.method == "GET":
        if get_current_user() is not None:
            return redirect(next_url)
        return render_template("login.html", error=None, info=None, next_url=next_url, v=ASSET_VERSION)

    username = (request.form.get("username") or "").strip()
    password = request.form.get("password") or ""
    res = USER_MANAGER.authenticate(username, password)
    if not res.get("ok"):
        return render_template("login.html", error=res.get("error"), info=None, next_url=next_url, v=ASSET_VERSION), 401

    user = res["user"]
    flask_session.permanent = True
    flask_session["user_id"] = user["id"]
    flask_session["is_admin"] = bool(user["role"] == "admin")
    return redirect(next_url)


@app.route("/register", methods=["POST"])
def api_register_request():
    body = request.get_json(silent=True) or {}
    username = (body.get("username") or request.form.get("username") or "").strip()
    password = body.get("password") or request.form.get("password") or ""
    display_name = (body.get("displayName") or request.form.get("displayName") or "").strip()
    note = (body.get("note") or request.form.get("note") or "").strip()
    try:
        user = USER_MANAGER.register_request(username, password, display_name=display_name, note=note)
        flask_session.permanent = True
        flask_session["user_id"] = user["id"]
        flask_session["is_admin"] = bool(user.get("role") == "admin")
        return jsonify(
            ok=True,
            user=user,
            redirect="/",
            message="Hesabınız oluşturuldu! Ön izleme modunda giriş yapılıyor.",
        )
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 400


@app.route("/logout", methods=["GET", "POST"])
def logout_page():
    flask_session.pop("user_id", None)
    flask_session.pop("is_admin", None)
    return redirect(url_for("login_page"))


@app.route("/api/me", methods=["GET"])
def api_me():
    user = get_current_user()
    if not user:
        return jsonify(ok=False, authRequired=True, error="Giriş gerekli"), 401
    ud = USER_MANAGER.get_user_data(user["id"])
    return jsonify(
        ok=True,
        user=user,
        favoriteCreators=ud["favoriteCreators"],
        favoriteVideos=ud["favoriteVideos"],
        watchHistory=ud["watchHistory"],
        plans=MEMBERSHIP_PLANS,
        contact={
            "telegram": SUPPORT_TELEGRAM_HANDLE,
            "url": SUPPORT_TELEGRAM_URL,
        },
        unreadMessages=USER_MANAGER.unread_count_for_user(user["id"]),
    )


@app.route("/api/plans", methods=["GET"])
def api_plans():
    return jsonify(
        ok=True,
        plans=MEMBERSHIP_PLANS,
        contact={
            "telegram": SUPPORT_TELEGRAM_HANDLE,
            "url": SUPPORT_TELEGRAM_URL,
        },
    )


@app.route("/api/messages", methods=["GET", "POST"])
def api_user_messages():
    user = get_current_user()
    if not user:
        return jsonify(ok=False, authRequired=True, error="Giriş gerekli"), 401
    if request.method == "GET":
        msgs = USER_MANAGER.list_user_messages(user["id"], mark_read=True)
        return jsonify(
            ok=True,
            messages=msgs,
            contact={
                "telegram": SUPPORT_TELEGRAM_HANDLE,
                "url": SUPPORT_TELEGRAM_URL,
            },
        )
    body = request.get_json(silent=True) or {}
    text = (body.get("text") or "").strip()
    plan_id = (body.get("planId") or "").strip().lower()
    try:
        entry = USER_MANAGER.send_message(
            user["id"],
            text,
            sender="user",
            plan_id=plan_id,
            username=user.get("username") or "",
            display_name=user.get("displayName") or "",
        )
        _notify_admin_telegram_message(user, entry.get("text") or "", plan_id=entry.get("planId") or "")
        return jsonify(ok=True, message=entry)
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 400


@app.route("/api/favorites/creators/toggle", methods=["POST"])
def api_toggle_favorite_creator():
    user = get_current_user()
    if not user:
        return jsonify(ok=False, error="Giriş gerekli"), 401
    body = request.get_json(silent=True) or {}
    try:
        res = USER_MANAGER.toggle_favorite_creator(
            user["id"],
            platform=body.get("platform") or body.get("type") or "tiktok",
            username=body.get("username") or "",
            nickname=body.get("nickname") or "",
            avatar_url=body.get("avatarUrl") or "",
        )
        return jsonify(ok=True, **res)
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 400


@app.route("/api/favorites/videos/toggle", methods=["POST"])
def api_toggle_favorite_video():
    user = get_current_user()
    if not user:
        return jsonify(ok=False, error="Giriş gerekli"), 401
    body = request.get_json(silent=True) or {}
    rec = body.get("recording") if isinstance(body.get("recording"), dict) else body
    try:
        res = USER_MANAGER.toggle_favorite_video(user["id"], rec)
        return jsonify(ok=True, **res)
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 400


@app.route("/api/history/record", methods=["POST"])
def api_record_watch_history():
    user = get_current_user()
    if not user:
        return jsonify(ok=False, error="Giriş gerekli"), 401
    body = request.get_json(silent=True) or {}
    rec = body.get("recording") if isinstance(body.get("recording"), dict) else body
    hist = USER_MANAGER.record_watch_history(user["id"], rec)
    return jsonify(ok=True, items=hist)


@app.route("/api/history/clear", methods=["POST"])
def api_clear_user_list():
    user = get_current_user()
    if not user:
        return jsonify(ok=False, error="Giriş gerekli"), 401
    body = request.get_json(silent=True) or {}
    tab = (body.get("kind") or "favoriteVideos").strip()
    mapping = {
        "creators": "favoriteCreators",
        "favoriteCreators": "favoriteCreators",
        "favorites": "favoriteVideos",
        "favoriteVideos": "favoriteVideos",
        "history": "watchHistory",
        "watchHistory": "watchHistory",
    }
    kind = mapping.get(tab)
    if not kind:
        return jsonify(ok=False, error="Geçersiz liste türü"), 400
    items = USER_MANAGER.clear_user_list(user["id"], kind)
    return jsonify(ok=True, kind=kind, items=items)


@app.route("/api/admin/users", methods=["GET", "POST"])
def api_admin_users():
    if not is_admin_authenticated():
        return jsonify(ok=False, error="Bu işlem için yönetici yetkisi gerekir"), 403
    if request.method == "GET":
        tracked_counts = {}
        for it in _load_tracked():
            owners = [str(o) for o in (it.get("ownerIds") or ["admin"]) if o]
            for o in set(owners):
                tracked_counts[o] = tracked_counts.get(o, 0) + 1
        users = USER_MANAGER.list_users()
        for u in users:
            u["trackedCount"] = int(tracked_counts.get(str(u.get("id") or ""), 0))
        return jsonify(ok=True, users=users, plans=MEMBERSHIP_PLANS)
    body = request.get_json(silent=True) or {}
    try:
        u = USER_MANAGER.admin_create_user(
            username=body.get("username") or "",
            password=body.get("password") or "",
            display_name=body.get("displayName") or "",
            role=body.get("role") or "user",
            permissions=body.get("permissions"),
            note=body.get("note") or "",
            plan_id=(body.get("planId") or body.get("plan") or "free").strip().lower(),
            custom_days=body.get("customDays"),
        )
        return jsonify(ok=True, user=u)
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 400


@app.route("/api/admin/users/<uid>/update", methods=["POST"])
def api_admin_user_update(uid):
    if not is_admin_authenticated():
        return jsonify(ok=False, error="Bu işlem için yönetici yetkisi gerekir"), 403
    body = request.get_json(silent=True) or {}
    try:
        u = USER_MANAGER.update_user(
            uid,
            status=body.get("status"),
            role=body.get("role"),
            permissions=body.get("permissions"),
            display_name=body.get("displayName"),
            password=body.get("password"),
            note=body.get("note"),
            plan_id=body.get("planId") if body.get("planId") is not None else body.get("plan"),
            custom_days=body.get("customDays"),
        )
        return jsonify(ok=True, user=u)
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 400


@app.route("/api/admin/users/<uid>/membership", methods=["POST"])
def api_admin_user_membership(uid):
    if not is_admin_authenticated():
        return jsonify(ok=False, error="Bu işlem için yönetici yetkisi gerekir"), 403
    body = request.get_json(silent=True) or {}
    plan_id = (body.get("planId") or body.get("plan") or "free").strip().lower()
    custom_days = body.get("customDays")
    extend = body.get("extend", True) is not False
    try:
        u = USER_MANAGER.grant_membership(uid, plan_id, custom_days=custom_days, extend=extend)
        return jsonify(ok=True, user=u)
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 400


@app.route("/api/admin/messages", methods=["GET"])
def api_admin_messages():
    if not is_admin_authenticated():
        return jsonify(ok=False, error="Bu işlem için yönetici yetkisi gerekir"), 403
    return jsonify(ok=True, **USER_MANAGER.list_all_threads_for_admin())


@app.route("/api/admin/messages/<uid>/reply", methods=["POST"])
def api_admin_message_reply(uid):
    if not is_admin_authenticated():
        return jsonify(ok=False, error="Bu işlem için yönetici yetkisi gerekir"), 403
    body = request.get_json(silent=True) or {}
    grant_plan = (body.get("grantPlanId") or body.get("grantPlan") or body.get("planId") or body.get("plan") or "").strip().lower()
    raw_text = (body.get("text") or "").strip()
    custom_days = body.get("customDays")
    extend = body.get("extend", True) is not False
    try:
        granted_user = None
        if grant_plan:
            granted_user = USER_MANAGER.grant_membership(uid, grant_plan, custom_days=custom_days, extend=extend)
            if not raw_text:
                plan_obj = next((p for p in MEMBERSHIP_PLANS if p["id"] == grant_plan), None)
                plan_lbl = plan_obj["name"] if plan_obj else ("Sınırsız VIP" if grant_plan == "unlimited" else grant_plan)
                raw_text = f"Üyeliğiniz aktif edildi ({plan_lbl}). Artık tüm yayınları izleyebilir ve oto-kayıt kullanabilirsiniz!"
        USER_MANAGER.mark_thread_read_by_admin(uid)
        msg_entry = USER_MANAGER.send_message(
            uid,
            raw_text,
            sender="admin",
            plan_id=grant_plan,
            username="admin",
            display_name="Yönetici",
        )
        return jsonify(ok=True, message=msg_entry, user=granted_user)
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 400


@app.route("/api/admin/users/<uid>/delete", methods=["POST"])
def api_admin_user_delete(uid):
    if not is_admin_authenticated():
        return jsonify(ok=False, error="Bu işlem için yönetici yetkisi gerekir"), 403
    try:
        removed = USER_MANAGER.delete_user(uid)
        return jsonify(ok=True, removed=removed)
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 400


@app.route("/api/admin/lsr-login", methods=["POST"])
def api_admin_lsr_login():
    if not is_admin_authenticated():
        return jsonify(ok=False, error="Bu işlem için yönetici yetkisi gerekir"), 403
    body = request.get_json(silent=True) or {}
    email = (body.get("email") or "").strip()
    password = body.get("password") or ""
    if not email or not password:
        return jsonify(ok=False, error="E-posta ve şifre gereklidir"), 400
    try:
        http_login_and_save_session(email, password, SESSION_FILE)
        with open(ACCOUNT_FILE, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "email": email,
                    "password": password,
                    "username": email.split("@")[0],
                    "mail_provider": "custom-user",
                },
                f,
                indent=2,
            )
        reset_session()
        PLAYLIST_CACHE.clear()
        with FEED_CACHE_LOCK:
            FEED_CACHE.clear()
        return jsonify(ok=True, email=email)
    except Exception as e:
        return jsonify(ok=False, error=f"Hesap girişi başarısız: {e}"), 400


# ----------------------------------------------------------------------
# Admin Auth & Flask API Routes
# ----------------------------------------------------------------------


@app.route("/api/account", methods=["GET"])
def api_account():
    if not is_admin_authenticated():
        return jsonify(ok=False, error="Yetkisiz erisim"), 401
    acc = {}
    if os.path.exists(ACCOUNT_FILE):
        try:
            with open(ACCOUNT_FILE, encoding="utf-8") as f:
                acc = json.load(f)
        except Exception:
            pass
    has_jwt = False
    if os.path.exists(SESSION_FILE):
        try:
            with open(SESSION_FILE, encoding="utf-8") as f:
                st = json.load(f)
            has_jwt = any(c.get("name") == "strapi_jwt2" for c in st.get("cookies", []))
        except Exception:
            pass
    with STANDBY_LOCK:
        standby_list = [
            {
                "email": x.get("email", ""),
                "username": x.get("username", ""),
                "provider": x.get("mail_provider", ""),
            }
            for x in STANDBY_QUEUE
        ]
        standby_warming = STANDBY_WARMING

    return jsonify(
        email=acc.get("email", ""),
        username=acc.get("username", ""),
        password=acc.get("password", ""),
        mail_provider=acc.get("mail_provider", ""),
        mail_api=acc.get("mail_api", "https://api.mail.tm"),
        authenticated=has_jwt,
        standbyReady=len(standby_list) > 0,
        standbyCount=len(standby_list),
        standbyTarget=STANDBY_POOL_TARGET,
        standbyList=standby_list,
        standbyWarming=standby_warming,
        standbyEmail=standby_list[0]["email"] if standby_list else "",
        standbyUsername=standby_list[0]["username"] if standby_list else "",
        providers=get_providers_summary(),
        trackedCount=len(_load_tracked()),
        actions={
            "explore": MY_ACTIONS["fetchRecordings"],
            "profile": MY_ACTIONS["fetchProfileRecordings"],
            "live": MY_ACTIONS["fetchLiveRecordings"],
            "checkUser": MY_ACTIONS["checkUser"],
            "follow": MY_ACTIONS["follow"],
            "www": get_www_action_ids(force_refresh=False),
        },
        cacheCount=len(PLAYLIST_CACHE),
    )


@app.route("/api/account/new", methods=["POST"])
@app.route("/api/account/relogin", methods=["POST"])
def api_account_switch_new():
    """Switch immediately to a standby temp-mail account (or create one from a chosen provider)."""
    if not is_admin_authenticated():
        return jsonify(ok=False, error="Yetkisiz erisim"), 401
    try:
        body = request.get_json(silent=True) or {}
        preferred = (body.get("provider") or request.args.get("provider") or "").strip() or None
        t0 = time.time()
        acc = switch_to_new_temp_account(preferred_provider=preferred)
        elapsed = round(time.time() - t0, 2)
        return jsonify(
            ok=True,
            email=acc["email"],
            username=acc["username"],
            mail_provider=acc.get("mail_provider", ""),
            mail_api=acc.get("mail_api", ""),
            elapsed=elapsed,
        )
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 500


@app.route("/api/admin/refresh-actions", methods=["POST"])
def api_admin_refresh_actions():
    if not is_admin_authenticated():
        return jsonify(ok=False, error="Yetkisiz erisim"), 401
    my_a = refresh_my_action_ids(force=True)
    www_a = get_www_action_ids(force_refresh=True)
    return jsonify(ok=True, myActions=my_a, wwwActions=www_a)


@app.route("/api/admin/clear-cache", methods=["POST"])
def api_admin_clear_cache():
    if not is_admin_authenticated():
        return jsonify(ok=False, error="Yetkisiz erisim"), 401
    PLAYLIST_CACHE.clear()
    ACTIVITY_CACHE.clear()
    PROFILE_META_CACHE.clear()
    with FEED_CACHE_LOCK:
        FEED_CACHE.clear()
    return jsonify(ok=True)


@app.route("/api/home", methods=["GET"])
def api_home():
    """Fast unified home endpoint combining currently live streams, trending feed, tracked list & vault summary."""
    platform = (request.args.get("type") or "").strip().lower()
    sort = (request.args.get("sort") or "createdAt:desc").strip()
    fresh = request.args.get("fresh") == "1"
    cache_key = ("home", platform or "", sort)

    payload = None if fresh else _feed_cache_get(cache_key)
    from_cache = payload is not None

    if payload is None:
        live_res = {"items": [], "hasMore": False}
        exp_res = None
        exp_err = None

        with ThreadPoolExecutor(max_workers=2) as ex:
            fut_live = ex.submit(fetch_live_recordings, platform=platform or None, page=1, batch_pages=1)
            fut_exp = ex.submit(
                fetch_explore_recordings,
                search=None,
                platform=platform or None,
                sort=sort,
                page=1,
                batch_pages=2,
            )
            try:
                live_res = fut_live.result() or {"items": [], "hasMore": False}
            except Exception:
                live_res = {"items": [], "hasMore": False}
            try:
                exp_res = fut_exp.result()
            except Exception as e:
                exp_err = e

        if exp_res is None and exp_err is not None:
            return jsonify(ok=False, error=str(exp_err), items=[], live=[]), 500

        exp_res = exp_res or {"items": [], "page": 1, "nextPage": 2, "hasMore": False}
        payload = {
            "live": live_res.get("items") or [],
            "liveHasMore": bool(live_res.get("hasMore")),
            "items": exp_res.get("items") or [],
            "page": exp_res.get("page") or 1,
            "nextPage": exp_res.get("nextPage") or 2,
            "hasMore": bool(exp_res.get("hasMore")),
        }
        _feed_cache_set(cache_key, payload)

    cur_user = get_current_user()
    st = BACKUP_MANAGER.get_status()
    if cur_user and cur_user.get("role") == "admin":
        led_count = int(st.get("ledgerCount") or 0)
        q_size = len(st.get("queue") or []) + (1 if st.get("activeJob") else 0)
    elif _has_active_membership(cur_user):
        owned_keys = _user_owned_creator_keys(cur_user)
        led_items = [
            x for x in (BACKUP_MANAGER.get_ledger_list() or [])
            if (
                str(x.get("platform") or "").strip().lower(),
                str(x.get("username") or "").strip().lower().lstrip("@"),
            ) in owned_keys
        ]
        led_count = len(led_items)
        q_size = 0
    else:
        led_count = 0
        q_size = 0

    backup_summary = {
        "enabled": bool(st["config"].get("enabled")),
        "ledgerCount": led_count,
        "queueSize": q_size,
        "enabledDestinations": st.get("enabledDestinations") or [],
    }

    return jsonify(
        ok=True,
        cached=from_cache,
        live=payload["live"],
        liveHasMore=payload["liveHasMore"],
        items=payload["items"],
        page=payload["page"],
        nextPage=payload["nextPage"],
        hasMore=payload["hasMore"],
        tracked=_tracked_for_user(cur_user),
        backupSummary=backup_summary,
    )


EXPLORE_FREE_PREVIEW_COUNT = 6
EXPLORE_FREE_PREVIEW_SECONDS = 30
EXPLORE_PREVIEW_LOCK = threading.Lock()
EXPLORE_PREVIEW_STATE = {"ids": [], "ts": 0.0, "grace": {}}
PREVIEW_BUILD_LOCKS = {}
PREVIEW_BUILD_LOCKS_GUARD = threading.Lock()
EXPLORE_PREWARM_LOCK = threading.Lock()
EXPLORE_PREWARM_RUNNING = False


def _is_preview_eligible_item(it):
    if not isinstance(it, dict):
        return False
    doc_id = str(it.get("documentId") or "").strip()
    if not doc_id or doc_id.startswith("direct_"):
        return False
    if it.get("isLive"):
        return False
    if not it.get("hasPlayableArchive", True):
        return False
    dur = it.get("totalDuration")
    if dur is not None:
        try:
            if float(dur) <= 0:
                return False
        except Exception:
            pass
    return True


def _get_explore_previews_dir():
    return os.path.join(
        os.path.dirname(DIRECT_RECORDER.recordings_dir) or tempfile.gettempdir(),
        "sestompe_previews",
    )


def _probe_video_codec(src_url):
    ffprobe_bin = shutil.which("ffprobe")
    if not ffprobe_bin and FFMPEG_BIN:
        cand = os.path.join(os.path.dirname(FFMPEG_BIN), "ffprobe" + (".exe" if os.name == "nt" else ""))
        if os.path.exists(cand):
            ffprobe_bin = cand
    if not ffprobe_bin:
        return ""
    cmd = [ffprobe_bin, "-v", "error"]
    if str(src_url).startswith(("http://", "https://")):
        cmd += ["-user_agent", UA]
    cmd += [
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=codec_name",
        "-of",
        "default=nw=1:nk=1",
        src_url,
    ]
    try:
        out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL, timeout=10, text=True)
        lines = [ln.strip().lower() for ln in (out or "").splitlines() if ln.strip()]
        return lines[0] if lines else ""
    except Exception:
        return ""


def _prune_explore_previews(previews_dir, max_files=18):
    try:
        entries = []
        for fn in os.listdir(previews_dir):
            if fn.endswith("_30s.mp4") and not fn.startswith("."):
                fp = os.path.join(previews_dir, fn)
                if os.path.isfile(fp):
                    entries.append((os.path.getmtime(fp), fp))
        entries.sort(reverse=True)
        for _, old_fp in entries[max_files:]:
            try:
                os.remove(old_fp)
            except Exception:
                pass
    except Exception:
        pass


def _ensure_explore_preview_file(safe_doc):
    if not FFMPEG_BIN or not os.path.exists(FFMPEG_BIN):
        raise RuntimeError("FFmpeg bulunamadi")

    previews_dir = _get_explore_previews_dir()
    os.makedirs(previews_dir, exist_ok=True)
    cache_path = os.path.join(previews_dir, f"{safe_doc}_30s.mp4")
    if os.path.exists(cache_path) and os.path.getsize(cache_path) > 1024:
        return cache_path

    with PREVIEW_BUILD_LOCKS_GUARD:
        build_lock = PREVIEW_BUILD_LOCKS.get(safe_doc)
        if build_lock is None:
            build_lock = threading.Lock()
            PREVIEW_BUILD_LOCKS[safe_doc] = build_lock

    with build_lock:
        if os.path.exists(cache_path) and os.path.getsize(cache_path) > 1024:
            return cache_path

        info = resolve_video_stream(safe_doc)
        urls = info.get("partUrls") or []
        if not urls:
            raise FileNotFoundError("Video kaynagi bulunamadi")
        src_url = urls[0]
        http_args = ["-user_agent", UA] if str(src_url).startswith(("http://", "https://")) else []
        vcodec = _probe_video_codec(src_url)
        tmp_path = os.path.join(previews_dir, f".{safe_doc}_{uuid.uuid4().hex[:6]}.mp4")

        built_ok = False
        try:
            if vcodec in ("h264", ""):
                copy_cmd = [
                    FFMPEG_BIN,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    *http_args,
                    "-i",
                    src_url,
                    "-t",
                    str(EXPLORE_FREE_PREVIEW_SECONDS),
                    "-map",
                    "0:v:0",
                    "-map",
                    "0:a:0?",
                    "-c:v",
                    "copy",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "96k",
                    "-movflags",
                    "+faststart",
                    tmp_path,
                ]
                try:
                    subprocess.run(copy_cmd, timeout=45, check=True)
                    if os.path.exists(tmp_path) and os.path.getsize(tmp_path) > 1024:
                        built_ok = True
                except Exception:
                    try:
                        if os.path.exists(tmp_path):
                            os.remove(tmp_path)
                    except Exception:
                        pass

            if not built_ok:
                trans_cmd = [
                    FFMPEG_BIN,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    *http_args,
                    "-i",
                    src_url,
                    "-t",
                    str(EXPLORE_FREE_PREVIEW_SECONDS),
                    "-map",
                    "0:v:0",
                    "-map",
                    "0:a:0?",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "ultrafast",
                    "-crf",
                    "27",
                    "-vf",
                    "scale='trunc(min(640,iw)/2)*2':-2",
                    "-pix_fmt",
                    "yuv420p",
                    "-threads",
                    "0",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "64k",
                    "-movflags",
                    "+faststart",
                    tmp_path,
                ]
                subprocess.run(trans_cmd, timeout=90, check=True)
                if not os.path.exists(tmp_path) or os.path.getsize(tmp_path) <= 1024:
                    raise RuntimeError("Ön izleme MP4 oluşturulamadı")

            os.replace(tmp_path, cache_path)
            _prune_explore_previews(previews_dir, max_files=18)
            return cache_path
        except Exception:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except Exception:
                pass
            raise


def _prewarm_explore_previews_async(doc_ids):
    global EXPLORE_PREWARM_RUNNING
    if os.environ.get("SESTOMPE_NO_BG_WORKERS") == "1":
        return
    if not FFMPEG_BIN or not os.path.exists(FFMPEG_BIN) or not doc_ids:
        return
    target_ids = [str(x).strip() for x in doc_ids if x][:EXPLORE_FREE_PREVIEW_COUNT]
    if not target_ids:
        return
    with EXPLORE_PREWARM_LOCK:
        if EXPLORE_PREWARM_RUNNING:
            return
        EXPLORE_PREWARM_RUNNING = True

    def _worker():
        global EXPLORE_PREWARM_RUNNING
        try:
            previews_dir = _get_explore_previews_dir()
            for did in target_ids:
                cp = os.path.join(previews_dir, f"{did}_30s.mp4")
                if os.path.exists(cp) and os.path.getsize(cp) > 1024:
                    continue
                try:
                    _ensure_explore_preview_file(did)
                except Exception:
                    pass
        finally:
            with EXPLORE_PREWARM_LOCK:
                EXPLORE_PREWARM_RUNNING = False

    threading.Thread(target=_worker, daemon=True, name="sestompe-preview-prewarm").start()


def _update_explore_preview_ids(items, force=False):
    picked = []
    all_eligible = set()
    for it in (items or []):
        if not _is_preview_eligible_item(it):
            continue
        did = str(it.get("documentId") or "").strip()
        all_eligible.add(did)
        if len(picked) < EXPLORE_FREE_PREVIEW_COUNT and did not in picked:
            picked.append(did)
    if not picked:
        return []

    now = time.time()
    result_ids = picked
    with EXPLORE_PREVIEW_LOCK:
        cur_ids = list(EXPLORE_PREVIEW_STATE.get("ids") or [])
        cur_ts = float(EXPLORE_PREVIEW_STATE.get("ts") or 0.0)
        grace = EXPLORE_PREVIEW_STATE.setdefault("grace", {})
        for gk in [k for k, v in list(grace.items()) if v <= now]:
            grace.pop(gk, None)

        if not force and cur_ids and (now - cur_ts < 900) and any(cid in all_eligible for cid in cur_ids):
            result_ids = cur_ids[:EXPLORE_FREE_PREVIEW_COUNT]
        else:
            for old_id in cur_ids:
                if old_id not in picked:
                    grace[old_id] = now + 1200
            EXPLORE_PREVIEW_STATE["ids"] = picked
            EXPLORE_PREVIEW_STATE["ts"] = now
            result_ids = picked

    _prewarm_explore_previews_async(result_ids)
    return result_ids


def _get_explore_free_preview_ids(force=False):
    now = time.time()
    with EXPLORE_PREVIEW_LOCK:
        cached_ids = list(EXPLORE_PREVIEW_STATE.get("ids") or [])
        ts = float(EXPLORE_PREVIEW_STATE.get("ts") or 0.0)
    if not force and cached_ids and (now - ts < 900):
        return cached_ids[:EXPLORE_FREE_PREVIEW_COUNT]
    try:
        exp = fetch_explore_recordings(
            search=None,
            platform=None,
            sort="createdAt:desc",
            page=1,
            batch_pages=1,
        )
        picked = _update_explore_preview_ids((exp or {}).get("items") or [], force=force)
        if picked:
            return picked[:EXPLORE_FREE_PREVIEW_COUNT]
    except Exception:
        pass
    return cached_ids[:EXPLORE_FREE_PREVIEW_COUNT]


def _is_allowed_explore_preview_id(doc_id):
    safe = str(doc_id or "").strip()
    if not safe:
        return False
    if safe in set(_get_explore_free_preview_ids()):
        return True
    now = time.time()
    with EXPLORE_PREVIEW_LOCK:
        grace = EXPLORE_PREVIEW_STATE.setdefault("grace", {})
        return float(grace.get(safe, 0.0)) > now


def _annotate_explore_free_previews(items, allowed_ids):
    allowed_set = set(allowed_ids or [])
    out = []
    for it in (items or []):
        if not isinstance(it, dict):
            continue
        cp = dict(it)
        did = str(cp.get("documentId") or "").strip()
        is_free = bool(did and did in allowed_set and _is_preview_eligible_item(cp))
        cp["freePreview"] = is_free
        cp["freePreviewSeconds"] = EXPLORE_FREE_PREVIEW_SECONDS if is_free else 0
        out.append(cp)
    return out


@app.route("/api/explore", methods=["GET"])
def api_explore():
    search = (request.args.get("search") or "").strip()
    platform = (request.args.get("type") or "").strip()
    sort = (request.args.get("sort") or "createdAt:desc").strip()
    page = int(request.args.get("page") or 1)
    batch = int(request.args.get("batch") or 2)
    fresh = request.args.get("fresh") == "1"
    use_cache = (page == 1 and not search and not fresh)
    cache_key = ("explore", platform, sort, batch)
    from_cache = False
    data = None
    if use_cache:
        cached = _feed_cache_get(cache_key)
        if cached is not None:
            data = dict(cached)
            from_cache = True
    try:
        if data is None:
            data = fetch_explore_recordings(
                search=search or None,
                platform=platform or None,
                sort=sort,
                page=page,
                batch_pages=batch,
            )
            if use_cache:
                _feed_cache_set(cache_key, data)
            data = dict(data)
        if page == 1 and not search and not platform and sort == "createdAt:desc":
            _update_explore_preview_ids(data.get("items") or [])
        allowed_ids = _get_explore_free_preview_ids()
        data["items"] = _annotate_explore_free_previews(data.get("items") or [], allowed_ids)
        return jsonify(
            ok=True,
            cached=from_cache,
            freePreviewIds=allowed_ids,
            freePreviewLimit=EXPLORE_FREE_PREVIEW_COUNT,
            freePreviewSeconds=EXPLORE_FREE_PREVIEW_SECONDS,
            **data,
        )
    except Exception as e:
        return jsonify(ok=False, error=str(e), items=[]), 500


@app.route("/api/explore/preview/<doc_id>.mp4", methods=["GET", "HEAD"])
def api_explore_preview(doc_id):
    """Serve a fast, server-trimmed 30-second MP4 sample strictly for the top 6 Explore archive videos."""
    user = get_current_user()
    safe_doc = os.path.basename(doc_id or "").strip()
    if safe_doc.lower().endswith(".mp4"):
        safe_doc = safe_doc[:-4]
    if not safe_doc or not re.fullmatch(r"[A-Za-z0-9_-]{3,80}", safe_doc) or safe_doc.startswith("direct_"):
        return jsonify(ok=False, error="Bu yayın ön izlemeye uygun değil"), 403

    if not _has_active_membership(user) and not _is_allowed_explore_preview_id(safe_doc):
        return _membership_denied("Bu yayını izlemek")

    try:
        cache_path = _ensure_explore_preview_file(safe_doc)
    except RecordingInProgressError as e:
        return jsonify(ok=False, recordingInProgress=True, error=str(e)), 409
    except FileNotFoundError as e:
        return Response(str(e), status=404)
    except Exception as e:
        err_msg = str(e)
        status_code = 500 if "FFmpeg bulunamadi" in err_msg else 502
        return jsonify(ok=False, error=f"Ön izleme hazırlanamadı: {err_msg}"), status_code

    resp = send_file(
        cache_path,
        mimetype="video/mp4",
        as_attachment=False,
        conditional=True,
    )
    resp.headers["Cache-Control"] = "private, max-age=600"
    resp.headers["X-Sestompe-Preview-Limit"] = str(EXPLORE_FREE_PREVIEW_SECONDS)
    return resp


@app.route("/api/moments/count", methods=["GET"])
def api_moments_count():
    fresh = request.args.get("fresh") == "1"
    try:
        cnt = fetch_moments_count(force=fresh)
        return jsonify(ok=True, count=cnt)
    except Exception as e:
        return jsonify(ok=False, count=0, error=str(e)), 500


@app.route("/api/moments", methods=["GET"])
def api_moments():
    q = (request.args.get("q") or request.args.get("search") or "").strip()
    if q and not _has_active_membership(get_current_user()):
        return _membership_denied("Anlar ve sahne araması yapmak")
    kind = (request.args.get("kind") or "visual").strip().lower()
    platform = (request.args.get("type") or request.args.get("platform") or "").strip().lower()
    sort = (request.args.get("sort") or "relevance").strip().lower()
    sens = (request.args.get("sens") or "normal").strip().lower()
    mode = (request.args.get("mode") or "auto").strip().lower()
    try:
        min_dur = int(request.args.get("minDur") or 0)
    except Exception:
        min_dur = 0
    try:
        page = int(request.args.get("page") or 1)
    except Exception:
        page = 1
    try:
        page_size = int(request.args.get("pageSize") or 12)
    except Exception:
        page_size = 12
    fresh = request.args.get("fresh") == "1"

    try:
        data = fetch_moments_search(
            query=q,
            kind=kind,
            platform=platform or None,
            sort=sort,
            min_dur=min_dur,
            sens=sens,
            page=page,
            page_size=page_size,
            fresh=fresh,
            mode=mode,
        )
        return jsonify(ok=True, **data)
    except Exception as e:
        return jsonify(ok=False, error=str(e), items=[], gate={"blocked": False}), 500


@app.route("/api/moments/feed", methods=["GET"])
def api_moments_feed():
    platform = (request.args.get("type") or request.args.get("platform") or "").strip().lower()
    try:
        page = int(request.args.get("page") or 1)
    except Exception:
        page = 1
    try:
        page_size = int(request.args.get("pageSize") or 12)
    except Exception:
        page_size = 12
    try:
        return jsonify(ok=True, **fetch_moments_feed(platform=platform or None, page=page, page_size=page_size))
    except Exception as e:
        return jsonify(ok=False, error=str(e), items=[], gate={"blocked": False}), 500


@app.route("/api/live", methods=["GET"])
def api_live():
    platform = (request.args.get("type") or "").strip()
    page = int(request.args.get("page") or 1)
    batch = int(request.args.get("batch") or 2)
    fresh = request.args.get("fresh") == "1"
    use_cache = (page == 1 and not fresh)
    cache_key = ("live", platform, batch)
    if use_cache:
        cached = _feed_cache_get(cache_key)
        if cached is not None:
            return jsonify(ok=True, cached=True, **cached)
    try:
        data = fetch_live_recordings(
            platform=platform or None,
            page=page,
            batch_pages=batch,
        )
        if use_cache:
            _feed_cache_set(cache_key, data)
        return jsonify(ok=True, cached=False, **data)
    except Exception as e:
        return jsonify(ok=False, error=str(e), items=[]), 500


@app.route("/api/profile", methods=["GET"])
def api_profile():
    platform = (request.args.get("type") or "tiktok").strip().lower()
    username = (request.args.get("username") or "").strip().lstrip("@")
    sort = (request.args.get("sort") or "createdAt:desc").strip()
    page = int(request.args.get("page") or 1)
    batch = int(request.args.get("batch") or 2)
    if not username:
        return jsonify(ok=False, error="Kullanici adi gerekli", items=[]), 400
    try:
        cur_user = get_current_user()
        own_creator = bool(
            cur_user
            and _has_active_membership(cur_user)
            and _user_owns_creator(cur_user, platform, username)
        )
        data = fetch_profile_data(
            platform=platform,
            username=username,
            sort=sort,
            page=page,
            batch_pages=batch,
            include_direct=own_creator,
        )
        data["isTrackedByMe"] = own_creator
        return jsonify(ok=True, **data)
    except Exception as e:
        return jsonify(ok=False, error=str(e), items=[]), 500


# ----------------------------------------------------------------------
# Cloud Auto-Recorder API Endpoints
# ----------------------------------------------------------------------
@app.route("/api/cloud/tracked", methods=["GET"])
def api_cloud_tracked():
    return jsonify(ok=True, items=_tracked_for_user(get_current_user()))


@app.route("/api/cloud/check", methods=["POST"])
def api_cloud_check():
    user = get_current_user()
    if not _has_active_membership(user):
        return _membership_denied("Yayıncı canlı kontrolü yapmak")
    body = request.get_json(silent=True) or {}
    username = (body.get("username") or "").strip().lstrip("@")
    platform = (body.get("type") or body.get("platform") or "tiktok").strip().lower()
    if not username:
        return jsonify(ok=False, error="Kullanici adi gerekli"), 400
    try:
        return jsonify(cloud_check_creator(username, platform))
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 500


@app.route("/api/cloud/track", methods=["POST"])
def api_cloud_track():
    user = get_current_user()
    if not _has_active_membership(user):
        return _membership_denied("Oto-kayıt ve yayıncı takibi")
    if not _can_record_for_user(user):
        return jsonify(ok=False, error="Kayıt yetkiniz bulunmuyor"), 403
    body = request.get_json(silent=True) or {}
    username = (body.get("username") or "").strip().lstrip("@")
    platform = (body.get("type") or body.get("platform") or "tiktok").strip().lower()
    if not username:
        return jsonify(ok=False, error="Kullanici adi gerekli"), 400
    try:
        res = cloud_track_creator(
            username=username,
            platform=platform,
            unique_id=(body.get("uniqueId") or "").strip(),
            nickname=(body.get("nickname") or "").strip(),
            avatar_url=(body.get("avatarUrl") or "").strip(),
            owner_id=user["id"],
        )
        direct_rec = None
        auto_rec_enabled = (res.get("item") or {}).get("autoRecord") is not False
        if "DIRECT_RECORDER" in globals() and auto_rec_enabled:
            try:
                dr = DIRECT_RECORDER.ensure_recording_if_live(platform, username)
                if isinstance(dr, dict) and dr.get("ok") and dr.get("recording"):
                    direct_rec = dr.get("recording")
            except Exception:
                pass
            DIRECT_RECORDER.scan_now()
        if user.get("role") != "admin" and isinstance(res.get("item"), dict):
            clean_item = dict(res["item"])
            clean_item.pop("ownerIds", None)
            clean_item.pop("autoRecordByUser", None)
            clean_item.pop("accountEmail", None)
            clean_item["autoRecord"] = True
            res["item"] = clean_item
        res["directRecording"] = direct_rec
        return jsonify(res)
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 500


@app.route("/api/cloud/untrack", methods=["POST"])
def api_cloud_untrack():
    user = get_current_user()
    if not _has_active_membership(user):
        return _membership_denied("Oto-kayıt listesini düzenlemek")
    if not _can_record_for_user(user):
        return jsonify(ok=False, error="Kayıt yetkiniz bulunmuyor"), 403
    body = request.get_json(silent=True) or {}
    username = (body.get("username") or "").strip().lstrip("@")
    platform = (body.get("type") or body.get("platform") or "tiktok").strip().lower()
    if not username:
        return jsonify(ok=False, error="Kullanici adi gerekli"), 400
    try:
        return jsonify(
            cloud_untrack_creator(
                username,
                platform,
                owner_id=user["id"],
                is_admin=(user["role"] == "admin"),
            )
        )
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 500


@app.route("/api/cloud/toggle-record", methods=["POST"])
def api_cloud_toggle_record():
    user = get_current_user()
    if not _has_active_membership(user):
        return _membership_denied("Oto-kayıt ayarını değiştirmek")
    if not _can_record_for_user(user):
        return jsonify(ok=False, error="Kayıt yetkiniz bulunmuyor"), 403
    body = request.get_json(silent=True) or {}
    username = (body.get("username") or "").strip().lstrip("@")
    platform = (body.get("type") or body.get("platform") or "tiktok").strip().lower()
    if not username:
        return jsonify(ok=False, error="Kullanici adi gerekli"), 400
    auto_record = bool(body.get("autoRecord"))
    stop_active = body.get("stopActive", True) is not False

    tracked = _load_tracked()
    found_item = None
    is_adm = user.get("role") == "admin"
    uid = str(user["id"])
    agg_auto = auto_record
    for it in tracked:
        if (it.get("username") or "").lower() == username.lower() and (it.get("platform") or "").lower() == platform:
            owners = [str(o) for o in (it.get("ownerIds") or ["admin"]) if o]
            if not is_adm and uid not in owners:
                return jsonify(ok=False, error="Bu yayıncı ayarını değiştirme yetkiniz yok"), 403
            per_user = dict(it.get("autoRecordByUser") or {})
            for o in owners:
                if o not in per_user:
                    per_user[o] = it.get("autoRecord") is not False
            per_user[uid] = auto_record
            it["ownerIds"] = owners
            it["autoRecordByUser"] = per_user
            active_ids = _active_member_ids_set()
            agg_auto = auto_record if is_adm else any(
                (o in active_ids) and (per_user.get(o, True) is not False)
                for o in owners
            )
            it["autoRecord"] = agg_auto
            it["statusMessage"] = (
                "Bulut sunucuda 7/24 oto-kayıt aktif (PC kapalıyken bile kaydeder)"
                if agg_auto
                else "Otomatik kayıt kullanıcı tarafından duraklatıldı"
            )
            found_item = it
            break

    if not found_item:
        return jsonify(ok=False, error="Yayıncı takip listesinde bulunamadı"), 404

    _save_tracked(tracked)

    stopped_active = False
    direct_rec = None
    if "DIRECT_RECORDER" in globals():
        if not agg_auto and stop_active:
            try:
                st_res = DIRECT_RECORDER.stop_creator_recording(platform, username)
                stopped_active = bool(st_res.get("stopped"))
            except Exception:
                pass
        elif agg_auto:
            try:
                dr = DIRECT_RECORDER.ensure_recording_if_live(platform, username)
                if isinstance(dr, dict) and dr.get("ok") and dr.get("recording"):
                    direct_rec = dr.get("recording")
            except Exception:
                pass

    resp_item = dict(found_item)
    if not is_adm:
        resp_item.pop("ownerIds", None)
        resp_item.pop("autoRecordByUser", None)
        resp_item.pop("accountEmail", None)
        resp_item["autoRecord"] = auto_record

    return jsonify(
        ok=True,
        autoRecord=auto_record,
        stoppedActive=stopped_active,
        directRecording=direct_rec,
        item=resp_item,
    )


@app.route("/api/cloud/check-live", methods=["POST"])
def api_cloud_check_live():
    user = get_current_user()
    if not _has_active_membership(user):
        return _membership_denied("Canlı yayın kontrolü yapmak")
    body = request.get_json(silent=True) or {}
    username = (body.get("username") or "").strip().lstrip("@")
    platform = (body.get("type") or body.get("platform") or "tiktok").strip().lower()
    if not username:
        return jsonify(ok=False, error="Kullanici adi gerekli"), 400
    try:
        return jsonify(cloud_check_live(username, platform))
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 500


# ----------------------------------------------------------------------
# Permanent Multi-Cloud Auto-Backup Engine & API Routes
# ----------------------------------------------------------------------
BACKUP_MANAGER = BackupManager(
    data_dir=DATA_DIR,
    ffmpeg_bin=FFMPEG_BIN,
    resolve_stream_fn=resolve_video_stream,
    fetch_profile_fn=fetch_profile_data,
    load_tracked_fn=_tracked_for_auto_recorder,
    check_live_fn=cloud_check_live,
    user_agent=UA,
)


def _on_direct_recording_finished(entry, mp4_path, thumb_path):
    """Automatically forward finished local FFmpeg recordings to configured cloud vaults (Telegram/Drive/S3)."""
    if not BACKUP_MANAGER.get_enabled_destinations():
        return
    dr = globals().get("DIRECT_RECORDER")
    if dr is not None:
        del_after = bool(dr.config.get("delete_local_after_vault")) or dr.is_low_disk(min_free_mb=160)
    else:
        try:
            low_d = shutil.disk_usage(DATA_DIR).free < 160 * 1024 * 1024
        except Exception:
            low_d = False
        del_after = low_d
    BACKUP_MANAGER.enqueue_local_file(
        mp4_path,
        entry,
        thumb_path=thumb_path,
        delete_after_upload=del_after,
    )


def _on_direct_recording_started(rec):
    """Notify Telegram immediately when cloud live recording begins."""
    try:
        uname = rec.get("username") or "stream"
        plat = (rec.get("platform") or "tiktok").upper()
        qual = rec.get("quality") or "LIVE"
        BACKUP_MANAGER.send_telegram_notice(
            f"🔴 <b>CANLI KAYIT BAŞLADI ({plat})</b>\n"
            f"Yayıncı: <b>@{uname}</b> · Kalite: <code>{qual}</code>\n"
            f"Parçalar anlık olarak kaydedilip otomatik yedeklenecek."
        )
    except Exception:
        pass


def _lookup_tiktok_uid(username):
    """Resolve TikTok numeric user ID without touching www.tiktok.com WAF."""
    try:
        res = cloud_check_creator(username, "tiktok")
        return str((res.get("user") or {}).get("uniqueId") or "").strip()
    except Exception:
        return ""


DIRECT_RECORDER = DirectRecorderManager(
    data_dir=DATA_DIR,
    ffmpeg_bin=FFMPEG_BIN,
    load_tracked_fn=_tracked_for_auto_recorder,
    build_live_url_fn=build_external_live_url,
    on_recording_finished=_on_direct_recording_finished,
    on_recording_started=_on_direct_recording_started,
    has_cloud_targets_fn=lambda: bool(BACKUP_MANAGER.get_enabled_destinations()),
    is_backed_up_fn=BACKUP_MANAGER.is_fully_backed_up,
    lookup_tiktok_uid_fn=_lookup_tiktok_uid,
    user_agent=UA,
)

BACKUP_MANAGER.attach_direct_recorder(
    resolve_local_file_fn=DIRECT_RECORDER.resolve_local_file,
    list_local_recordings_fn=DIRECT_RECORDER.list_local_recordings_for_backup,
    on_upload_complete_fn=lambda _doc_id: DIRECT_RECORDER.prune_disk_if_needed(),
)

LIVE_PROXY_CACHE_LOCK = threading.Lock()
LIVE_PROXY_CACHE = {}


def _external_base_url():
    proto = (request.headers.get("X-Forwarded-Proto") or request.scheme or "http").split(",")[0].strip()
    host = (request.headers.get("X-Forwarded-Host") or request.host or "127.0.0.1:5000").split(",")[0].strip()
    host_l = host.lower()
    if not host_l.startswith("127.0.0.1") and not host_l.startswith("localhost"):
        proto = "https"
    return f"{proto}://{host}"


def _other_active_owners_exist(rec_id, exclude_uid):
    key = _recording_creator_key(rec_id)
    if not key:
        return False
    plat, uname = key
    active_ids = _active_member_ids_set()
    for it in _load_tracked():
        p = str(it.get("platform") or "").strip().lower()
        u = str(it.get("username") or "").strip().lower().lstrip("@")
        if (p, u) != (plat, uname):
            continue
        owners = [str(o) for o in (it.get("ownerIds") or ["admin"]) if o]
        for o in owners:
            if o != str(exclude_uid) and o in active_ids:
                return True
    return False


@app.route("/health", methods=["GET"])
def api_health():
    if not is_admin_authenticated():
        return jsonify(ok=True, status="alive"), 200, {"Cache-Control": "no-store"}
    st = BACKUP_MANAGER.get_status()
    dr = DIRECT_RECORDER.get_status()
    try:
        data_free_mb = int(shutil.disk_usage(DATA_DIR).free / (1024 * 1024))
    except Exception:
        data_free_mb = 0
    return jsonify(
        ok=True,
        status="alive",
        ts=_now_iso(),
        uptimeSec=int(time.time() - APP_START_TS),
        backupEnabled=st["config"]["enabled"],
        enabledDestinations=st["enabledDestinations"],
        activeJob=st["activeJob"],
        queueSize=len(st["queue"]),
        ledgerCount=st["ledgerCount"],
        trackedCount=len(_load_tracked()),
        activeDirectRecordings=len(dr["activeRecordings"]),
        directRecordingsCount=len(dr["finishedRecordings"]),
        recordingsDir=DIRECT_RECORDER.recordings_dir,
        liveFreeMB=int(DIRECT_RECORDER.get_free_disk_bytes() / (1024 * 1024)),
        dataFreeMB=data_free_mb,
    )


# ----------------------------------------------------------------------
# Direct Guaranteed Live Watcher, HLS Proxy & FFmpeg Recorder Routes
# ----------------------------------------------------------------------
@app.route("/api/direct/status", methods=["GET"])
def api_direct_status():
    user = get_current_user()
    if not _has_active_membership(user):
        return jsonify(
            ok=True,
            membershipRequired=True,
            activeRecordings=[],
            finishedRecordings=[],
            trackedLiveMap={},
            logs=[],
            config={},
            recordingsDir="",
        )
    st = DIRECT_RECORDER.get_status()
    is_adm = bool(user and user.get("role") == "admin")
    if not is_adm:
        owned = _user_owned_creator_keys(user)
        st["activeRecordings"] = [
            r for r in (st.get("activeRecordings") or [])
            if (str(r.get("platform") or "").strip().lower(), str(r.get("username") or "").strip().lower().lstrip("@")) in owned
        ]
        st["finishedRecordings"] = [
            it for it in (st.get("finishedRecordings") or [])
            if (str(it.get("platform") or "").strip().lower(), str(it.get("username") or "").strip().lower().lstrip("@")) in owned
        ]
        live_map = st.get("trackedLiveMap") or {}
        st["trackedLiveMap"] = {
            k: v for k, v in live_map.items()
            if ":" in str(k)
            and (
                str(k).split(":", 1)[0].strip().lower(),
                str(k).split(":", 1)[1].strip().lower().lstrip("@"),
            ) in owned
        }
        st["logs"] = []
        st["config"] = {}
        st["recordingsDir"] = ""

    fin = st.get("finishedRecordings") or []
    for it in fin:
        doc_id = it.get("documentId") or f"direct_{it.get('recordingId') or ''}"
        has_cloud = BACKUP_MANAGER.can_stream_from_telegram(doc_id)
        it["hasCloudStream"] = bool(has_cloud)
        it["playable"] = bool(it.get("hasLocalFile") or has_cloud)
    return jsonify(st)


@app.route("/api/direct/config", methods=["POST"])
def api_direct_config():
    if not is_admin_authenticated():
        return jsonify(ok=False, error="Bu işlem için yönetici yetkisi gerekir"), 403
    body = request.get_json(silent=True) or {}
    try:
        cfg = DIRECT_RECORDER.update_config(body)
        return jsonify(ok=True, config=cfg)
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 400


@app.route("/api/direct/scan-now", methods=["POST"])
def api_direct_scan_now():
    user = get_current_user()
    if not _has_active_membership(user):
        return _membership_denied("Otomatik kayıt taraması başlatmak")
    if not _can_record_for_user(user):
        return jsonify(ok=False, error="Kayıt yetkiniz bulunmuyor"), 403
    return jsonify(DIRECT_RECORDER.scan_now())


@app.route("/api/direct/start", methods=["POST"])
def api_direct_start():
    user = get_current_user()
    if not _has_active_membership(user):
        return _membership_denied("Canlı yayın kaydı başlatmak")
    if not _can_record_for_user(user):
        return jsonify(ok=False, error="Kayıt yetkiniz bulunmuyor"), 403
    body = request.get_json(silent=True) or {}
    username = (body.get("username") or "").strip().lstrip("@")
    platform = (body.get("type") or body.get("platform") or "tiktok").strip().lower()
    if not username:
        return jsonify(ok=False, error="Kullanıcı adı gerekli"), 400
    try:
        if user.get("role") != "admin":
            _ensure_creator_ownership(user["id"], platform, username, auto_record=False)
        res = DIRECT_RECORDER.start_recording(platform, username)
        return jsonify(res), (200 if res.get("ok") else 400)
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 500


@app.route("/api/direct/stop", methods=["POST"])
def api_direct_stop():
    user = get_current_user()
    if not _has_active_membership(user):
        return _membership_denied("Kaydı durdurmak")
    if not _can_record_for_user(user):
        return jsonify(ok=False, error="Kayıt yetkiniz bulunmuyor"), 403
    body = request.get_json(silent=True) or {}
    rec_id = (body.get("recordingId") or "").strip()
    if not rec_id:
        return jsonify(ok=False, error="recordingId gerekli"), 400
    if user.get("role") != "admin":
        if not _user_owns_recording(user, rec_id):
            return jsonify(ok=False, error="Bu kayda erişim yetkiniz yok"), 403
        if _other_active_owners_exist(rec_id, user["id"]):
            return jsonify(ok=False, error="Bu yayıncıyı başka bir kullanıcı da takip ettiği için ortak canlı kayıt durdurulamaz"), 403
    res = DIRECT_RECORDER.stop_recording(rec_id)
    return jsonify(res), (200 if res.get("ok") else 404)


@app.route("/api/direct/delete", methods=["POST"])
def api_direct_delete():
    user = get_current_user()
    if not _has_active_membership(user):
        return _membership_denied("Kaydı silmek")
    if not _can_record_for_user(user):
        return jsonify(ok=False, error="Kayıt yetkiniz bulunmuyor"), 403
    body = request.get_json(silent=True) or {}
    rec_id = (body.get("recordingId") or "").strip()
    if not rec_id:
        return jsonify(ok=False, error="recordingId gerekli"), 400
    if user.get("role") != "admin":
        if not _user_owns_recording(user, rec_id):
            return jsonify(ok=False, error="Bu kayda erişim yetkiniz yok"), 403
        if _other_active_owners_exist(rec_id, user["id"]):
            return jsonify(ok=False, error="Bu yayıncıyı başka bir kullanıcı da takip ettiği için ortak kayıt silinemez"), 403
    return jsonify(DIRECT_RECORDER.delete_recording(rec_id))


@app.route("/api/direct/backup", methods=["POST"])
def api_direct_backup():
    user = get_current_user()
    if not _has_active_membership(user):
        return _membership_denied("Buluta yedekleme yapmak")
    if not _can_record_for_user(user):
        return jsonify(ok=False, error="Kayıt yetkiniz bulunmuyor"), 403
    body = request.get_json(silent=True) or {}
    rec_id = (body.get("recordingId") or "").strip()
    if not rec_id:
        return jsonify(ok=False, error="recordingId gerekli"), 400
    if user.get("role") != "admin" and not _user_owns_recording(user, rec_id):
        return jsonify(ok=False, error="Bu kayda erişim yetkiniz yok"), 403
    entry = DIRECT_RECORDER.get_finished_entry(rec_id)
    mp4_path = DIRECT_RECORDER.get_recording_mp4(rec_id)
    if not entry or not mp4_path:
        return jsonify(ok=False, error="Kayıt dosyası bulunamadı"), 404
    thumb_path = DIRECT_RECORDER.get_recording_thumb(rec_id)
    res = BACKUP_MANAGER.enqueue_local_file(
        mp4_path,
        entry,
        thumb_path=thumb_path,
        delete_after_upload=bool(body.get("deleteAfterUpload")),
    )
    return jsonify(res), (200 if res.get("ok") else 400)


@app.route("/api/direct/backup-all", methods=["POST"])
def api_direct_backup_all():
    user = get_current_user()
    if not _has_active_membership(user):
        return _membership_denied("Toplu yedekleme yapmak")
    if not _can_record_for_user(user):
        return jsonify(ok=False, error="Kayıt yetkiniz bulunmuyor"), 403
    if not BACKUP_MANAGER.get_enabled_destinations():
        return jsonify(ok=False, error="Önce en az 1 yedekleme hedefini (Telegram / Google Drive / S3) aktif edin."), 400
    queued = 0
    skipped = 0
    is_adm = user.get("role") == "admin"
    owned = set() if is_adm else _user_owned_creator_keys(user)
    del_after = bool(DIRECT_RECORDER.config.get("delete_local_after_vault"))
    for entry in list(DIRECT_RECORDER.finished):
        if not is_adm:
            key = (str(entry.get("platform") or "").strip().lower(), str(entry.get("username") or "").strip().lower().lstrip("@"))
            if key not in owned:
                continue
        rec_id = entry.get("recordingId")
        if not rec_id:
            continue
        mp4_path = DIRECT_RECORDER.get_recording_mp4(rec_id)
        if not mp4_path:
            skipped += 1
            continue
        thumb_path = DIRECT_RECORDER.get_recording_thumb(rec_id)
        res = BACKUP_MANAGER.enqueue_local_file(
            mp4_path,
            entry,
            thumb_path=thumb_path,
            delete_after_upload=del_after,
        )
        if res.get("queued"):
            queued += 1
        else:
            skipped += 1
    return jsonify(ok=True, queuedCount=queued, skippedCount=skipped)


@app.route("/api/direct/hls/<rec_id>/<path:filename>", methods=["GET"])
def api_direct_hls(rec_id, filename):
    user = get_current_user()
    if not _has_active_membership(user):
        return _membership_denied("Canlı kayıt akışını izlemek")
    if user.get("role") != "admin" and not _user_owns_recording(user, rec_id):
        return Response("Bu kayda erişim yetkiniz yok", status=403)
    if filename == "live.m3u8":
        body = DIRECT_RECORDER.build_safe_live_m3u8(rec_id)
        if not body:
            return Response("Canlı oynatma listesi henüz hazır değil", status=404)
        resp = Response(body, status=200, mimetype="application/vnd.apple.mpegurl")
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        return resp
    fp = DIRECT_RECORDER.get_active_hls_file(rec_id, filename)
    if not fp:
        return Response("Segment bulunamadi", status=404)
    resp = send_file(fp, mimetype="video/mp2t")
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Cache-Control"] = "max-age=60"
    return resp


@app.route("/api/direct/thumb/<rec_id>.jpg", methods=["GET"])
def api_direct_thumb(rec_id):
    user = get_current_user()
    if not _has_active_membership(user):
        return _membership_denied("Kayıt önizlemesini görüntülemek")
    if user.get("role") != "admin" and not _user_owns_recording(user, rec_id):
        return Response("Bu kayda erişim yetkiniz yok", status=403)
    fp = DIRECT_RECORDER.get_recording_thumb(rec_id)
    if not fp:
        return Response("Yok", status=404)
    resp = send_file(fp, mimetype="image/jpeg")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/api/direct/video/<rec_id>.mp4", methods=["GET", "HEAD"])
def api_direct_video(rec_id):
    user = get_current_user()
    if not _has_active_membership(user):
        return _membership_denied("Kayıtları izlemek ve indirmek")
    safe_id = os.path.basename(rec_id or "").strip()
    if user.get("role") != "admin" and not _user_owns_recording(user, safe_id):
        return Response("Bu kayda erişim yetkiniz yok", status=403)
    dl = request.args.get("download") == "1"
    fp = DIRECT_RECORDER.get_recording_mp4(safe_id)
    if fp:
        return send_file(
            fp,
            mimetype="video/mp4",
            as_attachment=dl,
            download_name=os.path.basename(fp),
            conditional=True,
        )

    doc_id = safe_id if safe_id.startswith("direct_") else f"direct_{safe_id}"
    if BACKUP_MANAGER.can_stream_from_telegram(doc_id):
        meta = BACKUP_MANAGER.get_telegram_stream_meta(doc_id)
        if meta:
            if int(meta.get("parts") or 1) > 1:
                dest_mp4 = os.path.join(DIRECT_RECORDER.recordings_dir, f"{safe_id}.mp4")
                restored = BACKUP_MANAGER.restore_multipart_telegram_video(doc_id, dest_mp4)
                if restored and os.path.exists(restored):
                    return send_file(
                        restored,
                        mimetype="video/mp4",
                        as_attachment=dl,
                        download_name=os.path.basename(restored),
                        conditional=True,
                    )
            else:
                total = int(meta.get("size") or 0)
                if total > 0:
                    start = 0
                    end = total - 1
                    status_code = 200
                    rng_hdr = (request.headers.get("Range") or "").strip()
                    if rng_hdr:
                        m_rng = re.match(r"^bytes=(\d*)-(\d*)$", rng_hdr, re.I)
                        if m_rng:
                            s_str, e_str = m_rng.group(1), m_rng.group(2)
                            if not s_str and not e_str:
                                return Response("", status=416, headers={"Content-Range": f"bytes */{total}"})
                            if not s_str:
                                suf = int(e_str)
                                if suf <= 0:
                                    return Response("", status=416, headers={"Content-Range": f"bytes */{total}"})
                                start = max(0, total - suf)
                                end = total - 1
                            elif not e_str:
                                start = int(s_str)
                                end = total - 1
                            else:
                                start = int(s_str)
                                end = min(int(e_str), total - 1)
                            if start < 0 or start >= total or start > end:
                                return Response("", status=416, headers={"Content-Range": f"bytes */{total}"})
                            status_code = 206

                    headers = {
                        "Accept-Ranges": "bytes",
                        "Content-Type": meta.get("mime") or "video/mp4",
                        "Content-Length": str(end - start + 1),
                        "Cache-Control": "private, max-age=300",
                    }
                    if status_code == 206:
                        headers["Content-Range"] = f"bytes {start}-{end}/{total}"
                    if dl:
                        headers["Content-Disposition"] = f'attachment; filename="{safe_id}.mp4"'
                    if request.method == "HEAD":
                        return Response((), status=status_code, headers=headers, direct_passthrough=True)
                    return Response(
                        BACKUP_MANAGER.iter_telegram_range(doc_id, start, end),
                        status=status_code,
                        headers=headers,
                        direct_passthrough=True,
                    )

    with BACKUP_MANAGER._ledger_lock:
        led_ent = BACKUP_MANAGER.ledger.get(doc_id) or {}
    g_link = ((led_ent.get("destinations") or {}).get("gdrive") or {}).get("webViewLink")
    if g_link and str(g_link).startswith("http"):
        return redirect(g_link)

    return Response("Video bulunamadi", status=404)


@app.route("/api/direct/live-check", methods=["GET"])
def api_direct_live_check():
    cur_user = get_current_user()
    if not _has_active_membership(cur_user):
        return _membership_denied("Canlı yayını izlemek")
    plat = (request.args.get("type") or request.args.get("platform") or "tiktok").strip().lower()
    user = (request.args.get("username") or "").strip().lstrip("@")
    fresh = request.args.get("fresh") == "1"
    if not user:
        return jsonify(ok=False, error="Kullanıcı adı gerekli"), 400

    active_rec = None
    if cur_user.get("role") == "admin" or _user_owns_creator(cur_user, plat, user):
        _, active_rec = DIRECT_RECORDER.list_recordings_for_creator(plat, user)
    if active_rec and int(active_rec.get("segmentsCount") or 0) >= 1:
        return jsonify(
            ok=True,
            isLive=True,
            alreadyRecording=True,
            recordingId=active_rec["recordingId"],
            platform=plat,
            username=user,
            nickname=active_rec.get("nickname") or user,
            title=active_rec.get("title") or "",
            viewerCount=int(active_rec.get("viewerCount") or 0),
            avatarUrl=active_rec.get("avatarUrl") or "",
            coverUrl=active_rec.get("thumbUrl") or "",
            quality=active_rec.get("quality") or "live",
            streamKind="hls",
            canDirectPlay=True,
            proxyHlsUrl=active_rec.get("hlsUrl") or "",
            directStreamUrl=f"/api/direct/live-stream?type={quote(plat)}&username={quote(user)}&h264=1",
            hlsUrl=active_rec.get("hlsUrl") or "",
            liveUrl=build_external_live_url(plat, user),
            error=None,
        )

    info = DIRECT_RECORDER.resolve_live_channel(plat, user, use_cache=not fresh)
    hls_url = info.get("hlsUrl") or ""
    stream_url = info.get("streamUrl") or ""
    can_direct_play = False
    proxy_hls = ""
    direct_stream_url = ""

    if info.get("isLive") and hls_url:
        with LIVE_PROXY_CACHE_LOCK:
            LIVE_PROXY_CACHE[(plat, user.lower())] = {"hlsUrl": hls_url, "streamUrl": stream_url or hls_url, "ts": time.time()}
        can_direct_play = True
        proxy_hls = f"/api/direct/live-m3u8?type={quote(plat)}&username={quote(user)}"
    elif info.get("isLive") and stream_url and FFMPEG_BIN and os.path.exists(FFMPEG_BIN):
        with LIVE_PROXY_CACHE_LOCK:
            LIVE_PROXY_CACHE[(plat, user.lower())] = {"hlsUrl": "", "streamUrl": stream_url, "ts": time.time()}
        can_direct_play = True
        direct_stream_url = f"/api/direct/live-stream?type={quote(plat)}&username={quote(user)}&h264=1"
    elif active_rec:
        can_direct_play = True
        proxy_hls = active_rec.get("hlsUrl") or ""

    return jsonify(
        ok=True,
        isLive=bool(info.get("isLive") or active_rec),
        alreadyRecording=bool(active_rec),
        recordingId=(active_rec or {}).get("recordingId") or "",
        platform=plat,
        username=user,
        nickname=info.get("nickname") or (active_rec or {}).get("nickname") or user,
        title=info.get("title") or (active_rec or {}).get("title") or "",
        viewerCount=int(info.get("viewerCount") or (active_rec or {}).get("viewerCount") or 0),
        avatarUrl=info.get("avatarUrl") or (active_rec or {}).get("avatarUrl") or "",
        coverUrl=info.get("coverUrl") or "",
        quality=info.get("quality") or (active_rec or {}).get("quality") or "",
        streamKind=info.get("streamKind") or "",
        canDirectPlay=can_direct_play,
        proxyHlsUrl=proxy_hls,
        directStreamUrl=direct_stream_url,
        hlsUrl=hls_url,
        liveUrl=build_external_live_url(plat, user),
        error=info.get("error"),
    )


def _rewrite_m3u8(body_text, base_url):
    lines = []
    for raw_line in body_text.splitlines():
        line = raw_line.strip()
        if not line:
            lines.append(raw_line)
            continue
        if line.startswith("#"):
            # Rewrite EXT-X-MAP / EXT-X-KEY URI="..." attributes to go through /api/direct/live-seg
            def _sub_uri(m):
                abs_u = urljoin(base_url, m.group(1))
                return f'URI="/api/direct/live-seg?u={quote(abs_u, safe="")}"'

            lines.append(re.sub(r'URI="([^"]+)"', _sub_uri, raw_line))
            continue

        abs_u = urljoin(base_url, line)
        lower_path = abs_u.split("?", 1)[0].lower()
        if lower_path.endswith(".m3u8") or "m3u8" in lower_path:
            lines.append(f"/api/direct/live-m3u8?u={quote(abs_u, safe='')}")
        else:
            lines.append(f"/api/direct/live-seg?u={quote(abs_u, safe='')}")
    return "\n".join(lines) + "\n"


@app.route("/api/direct/live-m3u8", methods=["GET"])
def api_direct_live_m3u8():
    if not _has_active_membership(get_current_user()):
        return _membership_denied("Canlı yayını izlemek")
    u = (request.args.get("u") or "").strip()
    if not u:
        plat = (request.args.get("type") or "tiktok").strip().lower()
        user = (request.args.get("username") or "").strip().lstrip("@")
        if not user:
            return Response("Eksik parametre", status=400)
        with LIVE_PROXY_CACHE_LOCK:
            cached = LIVE_PROXY_CACHE.get((plat, user.lower()))
            if cached and (time.time() - cached["ts"] < 45):
                u = cached.get("hlsUrl") or ""
        if not u:
            info = DIRECT_RECORDER.resolve_live_channel(plat, user, use_cache=True)
            u = info.get("hlsUrl") or ""
            if u:
                with LIVE_PROXY_CACHE_LOCK:
                    LIVE_PROXY_CACHE[(plat, user.lower())] = {"hlsUrl": u, "streamUrl": info.get("streamUrl") or u, "ts": time.time()}

    if not u.startswith("https://"):
        return Response("Canlı akış URL'si bulunamadı", status=404)

    try:
        r = requests.get(
            u,
            headers={"User-Agent": DIRECT_RECORDER.user_agent, "Referer": "https://www.tiktok.com/"},
            timeout=12,
        )
        if r.status_code != 200 or "#EXTM3U" not in r.text:
            return Response("Akış manifesti alınamadı", status=502)
        rewritten = _rewrite_m3u8(r.text, r.url or u)
        resp = Response(rewritten, content_type="application/vnd.apple.mpegurl")
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Cache-Control"] = "no-cache"
        return resp
    except Exception as e:
        return Response(str(e), status=502)


@app.route("/api/direct/live-seg", methods=["GET"])
def api_direct_live_seg():
    if not _has_active_membership(get_current_user()):
        return _membership_denied("Canlı yayını izlemek")
    u = (request.args.get("u") or "").strip()
    if not u.startswith("https://"):
        return Response("Gecersiz URL", status=400)
    try:
        r = requests.get(
            u,
            headers={"User-Agent": DIRECT_RECORDER.user_agent, "Referer": "https://www.tiktok.com/"},
            stream=True,
            timeout=15,
        )
        resp = Response(
            stream_with_context(r.iter_content(256 * 1024)),
            status=r.status_code,
            content_type=r.headers.get("Content-Type", "video/mp2t"),
        )
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Cache-Control"] = "no-store"
        return resp
    except Exception as e:
        return Response(str(e), status=502)


@app.route("/api/direct/live-stream", methods=["GET"])
def api_direct_live_stream():
    """Losslessly remux live FLV/raw streams into fragmented MP4 for instant in-browser live playback."""
    if not _has_active_membership(get_current_user()):
        return _membership_denied("Canlı yayını izlemek")
    if not FFMPEG_BIN or not os.path.exists(FFMPEG_BIN):
        return Response("FFmpeg bulunamadi", status=500)

    plat = (request.args.get("type") or "tiktok").strip().lower()
    user = (request.args.get("username") or "").strip().lstrip("@")
    if not user:
        return Response("Kullanici adi gerekli", status=400)

    src_url = ""
    if "DIRECT_RECORDER" in globals():
        try:
            with DIRECT_RECORDER._active_lock:
                act_match = DIRECT_RECORDER._is_creator_recording_unlocked(plat, user.lower())
                if act_match:
                    src_url = act_match.get("streamUrl") or ""
        except Exception:
            pass

    if not src_url:
        with LIVE_PROXY_CACHE_LOCK:
            cached = LIVE_PROXY_CACHE.get((plat, user.lower()))
            if cached and (time.time() - cached["ts"] < 45):
                src_url = cached.get("streamUrl") or cached.get("hlsUrl") or ""

    if not src_url:
        info = DIRECT_RECORDER.resolve_live_channel(plat, user, use_cache=False)
        if info.get("isLive"):
            src_url = info.get("streamUrl") or info.get("hlsUrl") or ""
            if src_url:
                with LIVE_PROXY_CACHE_LOCK:
                    LIVE_PROXY_CACHE[(plat, user.lower())] = {
                        "hlsUrl": info.get("hlsUrl") or "",
                        "streamUrl": src_url,
                        "ts": time.time(),
                    }

    if not src_url.startswith("http"):
        return Response("Canlı akış URL'si bulunamadı", status=404)

    cmd = [
        FFMPEG_BIN,
        "-hide_banner",
        "-loglevel",
        "error",
        "-user_agent",
        DIRECT_RECORDER.user_agent,
        "-reconnect",
        "1",
        "-reconnect_streamed",
        "1",
        "-reconnect_delay_max",
        "5",
        "-rw_timeout",
        "15000000",
    ]
    if plat == "tiktok":
        cmd += ["-headers", "Referer: https://www.tiktok.com/\r\n"]
    want_h264 = request.args.get("h264") == "1"
    cmd += ["-i", src_url]
    if want_h264:
        cmd += [
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-tune",
            "zerolatency",
            "-crf",
            "25",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
        ]
    else:
        cmd += ["-c", "copy"]
    cmd += [
        "-movflags",
        "frag_keyframe+empty_moov+default_base_moof",
        "-f",
        "mp4",
        "pipe:1",
    ]

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=64 * 1024,
    )

    def generate():
        try:
            while True:
                chunk = proc.stdout.read(64 * 1024)
                if not chunk:
                    break
                yield chunk
        finally:
            try:
                proc.kill()
            except Exception:
                pass

    return Response(
        generate(),
        content_type="video/mp4",
        headers={
            "Cache-Control": "no-store",
            "Access-Control-Allow-Origin": "*",
        },
    )


def _job_belongs_to_keys(job, owned_keys):
    if not isinstance(job, dict) or not owned_keys:
        return False
    for obj in (job, job.get("recording")):
        if isinstance(obj, dict):
            p = str(obj.get("platform") or obj.get("type") or "").strip().lower()
            u = str(obj.get("username") or "").strip().lower().lstrip("@")
            if p and u and (p, u) in owned_keys:
                return True
    return False


@app.route("/api/backup/status", methods=["GET"])
def api_backup_status():
    st = BACKUP_MANAGER.get_status()
    if is_admin_authenticated():
        return jsonify(st)
    u = get_current_user()
    is_member = _has_active_membership(u)
    can_view = bool(u and is_member and (u.get("permissions") or {}).get("canViewVault"))
    safe_cfg = {
        "enabled": bool((st.get("config") or {}).get("enabled")),
        "auto_backfill_existing": bool((st.get("config") or {}).get("auto_backfill_existing")),
    }
    if not is_member or not can_view:
        return jsonify(
            ok=True,
            restricted=True,
            membershipRequired=(not is_member),
            config=safe_cfg,
            enabledDestinations=st.get("enabledDestinations") or [],
            activeJob=None,
            queue=[],
            recentJobs=[],
            ledgerCount=0,
            ledgerSummary={},
            logs=[],
            lastScanAt=st.get("lastScanAt"),
            nextScanInSec=0,
        )

    owned_keys = _user_owned_creator_keys(u)
    owned_ledger = [
        x for x in (BACKUP_MANAGER.get_ledger_list() or [])
        if (
            str(x.get("platform") or "").strip().lower(),
            str(x.get("username") or "").strip().lower().lstrip("@"),
        ) in owned_keys
    ]
    owned_doc_ids = {str(x.get("documentId") or "").strip() for x in owned_ledger if x.get("documentId")}
    owned_summary = {
        k: v for k, v in (st.get("ledgerSummary") or {}).items()
        if k in owned_doc_ids
    }
    owned_count = sum(
        1 for x in owned_ledger
        if any(isinstance(dv, dict) and dv.get("ok") for dv in (x.get("destinations") or {}).values())
    )
    aj = st.get("activeJob")
    return jsonify(
        ok=True,
        restricted=False,
        config=safe_cfg,
        enabledDestinations=st.get("enabledDestinations") or [],
        activeJob=aj if _job_belongs_to_keys(aj, owned_keys) else None,
        queue=[j for j in (st.get("queue") or []) if _job_belongs_to_keys(j, owned_keys)],
        recentJobs=[j for j in (st.get("recentJobs") or []) if _job_belongs_to_keys(j, owned_keys)],
        ledgerCount=owned_count,
        ledgerSummary=owned_summary,
        logs=[],
        lastScanAt=st.get("lastScanAt"),
        nextScanInSec=st.get("nextScanInSec") or 0,
    )


@app.route("/api/backup/ledger", methods=["GET"])
def api_backup_ledger():
    u = get_current_user()
    if is_admin_authenticated():
        return jsonify(ok=True, items=BACKUP_MANAGER.get_ledger_list())
    if not _has_active_membership(u):
        return _membership_denied("Kalıcı arşivi görüntülemek")
    if not (u and (u.get("permissions") or {}).get("canViewVault")):
        return jsonify(ok=False, error="Arşiv geçmişini görüntüleme yetkiniz yok", items=[]), 403
    owned_keys = _user_owned_creator_keys(u)
    items = [
        x for x in (BACKUP_MANAGER.get_ledger_list() or [])
        if (
            str(x.get("platform") or "").strip().lower(),
            str(x.get("username") or "").strip().lower().lstrip("@"),
        ) in owned_keys
    ]
    return jsonify(ok=True, items=items)


@app.route("/api/backup/config", methods=["POST"])
def api_backup_config():
    if not is_admin_authenticated():
        return jsonify(ok=False, error="Bu işlem için yönetici yetkisi gerekir"), 403
    body = request.get_json(silent=True) or {}
    try:
        cfg = BACKUP_MANAGER.update_config(body)
        return jsonify(ok=True, config=cfg, enabledDestinations=BACKUP_MANAGER.get_enabled_destinations())
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 400


@app.route("/api/backup/scan-now", methods=["POST"])
def api_backup_scan_now():
    if not is_admin_authenticated():
        return jsonify(ok=False, error="Bu işlem için yönetici yetkisi gerekir"), 403
    return jsonify(BACKUP_MANAGER.trigger_scan_now())


@app.route("/api/backup/enqueue", methods=["POST"])
def api_backup_enqueue():
    user = get_current_user()
    if not _has_active_membership(user):
        return _membership_denied("Buluta yedekleme yapmak")
    if not _can_record_for_user(user):
        return jsonify(ok=False, error="Bu işlem için kayıt yetkisi gerekir"), 403
    body = request.get_json(silent=True) or {}
    rec = body.get("recording")
    if not isinstance(rec, dict):
        doc_id = (body.get("documentId") or "").strip()
        if not doc_id:
            return jsonify(ok=False, error="documentId veya recording objesi gerekli"), 400
        rec = {
            "documentId": doc_id,
            "username": (body.get("username") or "stream").strip().lstrip("@"),
            "platform": (body.get("platform") or body.get("type") or "tiktok").strip().lower(),
            "createdAt": body.get("createdAt") or "",
            "totalDuration": body.get("totalDuration") or 0,
            "width": body.get("width") or 0,
            "height": body.get("height") or 0,
            "totalSizeBytes": body.get("totalSizeBytes") or 0,
            "previewUrl": body.get("previewUrl") or "",
            "posterUrl": body.get("posterUrl") or "",
        }
    target_doc_id = str(rec.get("documentId") or "").strip()
    if target_doc_id.startswith("direct_") and user.get("role") != "admin":
        if not _user_owns_recording(user, target_doc_id):
            return jsonify(ok=False, error="Bu kayda erişim yetkiniz yok"), 403
    res = BACKUP_MANAGER.enqueue_recording(
        rec,
        force=bool(body.get("force")),
        target_destinations=body.get("destinations"),
    )
    return jsonify(res), (200 if res.get("ok") else 400)


@app.route("/api/backup/backfill", methods=["POST"])
def api_backup_backfill():
    user = get_current_user()
    if not _has_active_membership(user):
        return _membership_denied("Toplu bulut yedekleme yapmak")
    if not _can_record_for_user(user):
        return jsonify(ok=False, error="Bu işlem için kayıt yetkisi gerekir"), 403
    body = request.get_json(silent=True) or {}
    username = (body.get("username") or "").strip().lstrip("@")
    platform = (body.get("type") or body.get("platform") or "tiktok").strip().lower()
    max_pages = int(body.get("maxPages") or 15)
    if not username:
        return jsonify(ok=False, error="Kullanici adi gerekli"), 400
    try:
        res = BACKUP_MANAGER.enqueue_creator_backfill(platform, username, max_pages=max_pages)
        return jsonify(res), (200 if res.get("ok") else 400)
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 500


@app.route("/api/backup/cancel", methods=["POST"])
def api_backup_cancel():
    if not is_admin_authenticated():
        return jsonify(ok=False, error="Bu işlem için yönetici yetkisi gerekir"), 403
    body = request.get_json(silent=True) or {}
    job_id = (body.get("jobId") or "").strip()
    if not job_id:
        return jsonify(ok=False, error="jobId gerekli"), 400
    return jsonify(BACKUP_MANAGER.cancel_job(job_id))


@app.route("/api/backup/ledger/delete", methods=["POST"])
def api_backup_ledger_delete():
    if not is_admin_authenticated():
        return jsonify(ok=False, error="Bu işlem için yönetici yetkisi gerekir"), 403
    body = request.get_json(silent=True) or {}
    doc_id = (body.get("documentId") or "").strip()
    if not doc_id:
        return jsonify(ok=False, error="documentId gerekli"), 400
    return jsonify(BACKUP_MANAGER.delete_ledger_entry(doc_id))


@app.route("/api/backup/ledger/cleanup-errors", methods=["POST"])
def api_backup_ledger_cleanup_errors():
    if not is_admin_authenticated():
        return jsonify(ok=False, error="Bu işlem için yönetici yetkisi gerekir"), 403
    return jsonify(BACKUP_MANAGER.cleanup_failed_ledger())


@app.route("/api/backup/test/telegram", methods=["POST"])
def api_backup_test_telegram():
    if not is_admin_authenticated():
        return jsonify(ok=False, error="Bu işlem için yönetici yetkisi gerekir"), 403
    try:
        return jsonify(BACKUP_MANAGER.test_telegram())
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 500


@app.route("/api/backup/telegram/detect-chat", methods=["POST"])
def api_backup_telegram_detect_chat():
    if not is_admin_authenticated():
        return jsonify(ok=False, error="Bu işlem için yönetici yetkisi gerekir"), 403
    body = request.get_json(silent=True) or {}
    try:
        res = BACKUP_MANAGER.detect_telegram_chats(body.get("bot_token"))
        return jsonify(res), (200 if res.get("ok") else 400)
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 500


@app.route("/api/backup/test/gdrive", methods=["POST"])
def api_backup_test_gdrive():
    if not is_admin_authenticated():
        return jsonify(ok=False, error="Bu işlem için yönetici yetkisi gerekir"), 403
    try:
        return jsonify(BACKUP_MANAGER.test_gdrive())
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 500


@app.route("/api/backup/test/s3", methods=["POST"])
def api_backup_test_s3():
    if not is_admin_authenticated():
        return jsonify(ok=False, error="Bu işlem için yönetici yetkisi gerekir"), 403
    try:
        return jsonify(BACKUP_MANAGER.test_s3())
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 500


@app.route("/api/backup/gdrive/auth-url", methods=["GET"])
def api_backup_gdrive_auth_url():
    if not is_admin_authenticated():
        return jsonify(ok=False, error="Bu işlem için yönetici yetkisi gerekir"), 403
    try:
        redirect_uri = (request.args.get("redirect_uri") or "").strip() or f"{_external_base_url()}/api/backup/gdrive/callback"
        url = BACKUP_MANAGER.build_gdrive_auth_url(redirect_uri)
        return jsonify(ok=True, authUrl=url, redirectUri=redirect_uri)
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 400


@app.route("/api/backup/gdrive/exchange-code", methods=["POST"])
def api_backup_gdrive_exchange_code():
    if not is_admin_authenticated():
        return jsonify(ok=False, error="Bu işlem için yönetici yetkisi gerekir"), 403
    body = request.get_json(silent=True) or {}
    raw = str(body.get("code_or_url") or body.get("code") or "").strip()
    explicit_redir = str(body.get("redirect_uri") or "").strip()
    if not raw:
        return jsonify(ok=False, error="Authorization code veya Google yönlendirme URL'si yapıştırın."), 400

    code = raw
    inferred_redir = explicit_redir
    if raw.startswith("http://") or raw.startswith("https://") or "code=" in raw:
        parsed = urlparse(raw if "://" in raw else f"https://dummy/?{raw.lstrip('?')}")
        qs = parse_qs(parsed.query)
        if qs.get("error"):
            return jsonify(ok=False, error=f"Google OAuth hatası: {qs['error'][0]}"), 400
        if qs.get("code"):
            code = qs["code"][0].strip()
        if not inferred_redir and parsed.scheme in ("http", "https") and parsed.netloc:
            inferred_redir = f"{parsed.scheme}://{parsed.netloc}{parsed.path or '/api/backup/gdrive/callback'}"

    redirect_uri = inferred_redir or f"{_external_base_url()}/api/backup/gdrive/callback"
    try:
        BACKUP_MANAGER.exchange_gdrive_code(code, redirect_uri)
        BACKUP_MANAGER.trigger_scan_now()
        return jsonify(ok=True, redirectUri=redirect_uri)
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 400


@app.route("/api/backup/gdrive/callback", methods=["GET"])
def api_backup_gdrive_callback():
    err = request.args.get("error")
    if err:
        return redirect(f"/?tab=vault&gdrive_err={quote(err)}")
    code = request.args.get("code") or ""
    if not code:
        return redirect("/?tab=vault&gdrive_err=no_code")
    try:
        redirect_uri = f"{_external_base_url()}/api/backup/gdrive/callback"
        BACKUP_MANAGER.exchange_gdrive_code(code, redirect_uri)
        return redirect("/?tab=vault&gdrive=connected")
    except Exception as e:
        return redirect(f"/?tab=vault&gdrive_err={quote(str(e))}")


@app.route("/api/video/<doc_id>", methods=["GET"])
def api_video(doc_id):
    user = get_current_user()
    if not _has_active_membership(user):
        return _membership_denied("Yayınları izlemek ve indirmek")
    if str(doc_id).startswith("direct_") and user.get("role") != "admin" and not _user_owns_recording(user, doc_id):
        return jsonify(ok=False, error="Bu kayda erişim yetkiniz yok"), 403
    try:
        info = resolve_video_stream(doc_id)
        parts = []
        for idx, u in enumerate(info["partUrls"], start=1):
            parts.append(
                {
                    "part": idx,
                    "url": u,
                    "transcodeUrl": f"/api/transcode?u={quote(u, safe='')}",
                    "downloadUrl": f"/api/download?u={quote(u, safe='')}&name=sestompe_{doc_id}_part{idx}.mp4",
                }
            )
        return jsonify(
            ok=True,
            documentId=doc_id,
            hlsUrl=f"/api/playlist/{doc_id}.m3u8",
            fullDownloadUrl=f"/api/download-full/{doc_id}",
            fullTranscodeUrl=f"/api/transcode-full/{doc_id}",
            exactDuration=info["exactDuration"],
            segmentsCount=info["segmentsCount"],
            parts=parts,
        )
    except RecordingInProgressError as e:
        return jsonify(ok=False, recordingInProgress=True, error=str(e)), 200
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 500


@app.route("/api/activity/<doc_id>", methods=["GET"])
def api_activity(doc_id):
    user = get_current_user()
    if not _has_active_membership(user):
        return _membership_denied("Yayın detaylarını görüntülemek")
    if str(doc_id).startswith("direct_") and user.get("role") != "admin" and not _user_owns_recording(user, doc_id):
        return jsonify(ok=False, error="Bu kayda erişim yetkiniz yok"), 403
    return jsonify(ok=True, activities=fetch_video_activities(doc_id))


@app.route("/api/playlist/<doc_id>.m3u8", methods=["GET"])
def api_playlist(doc_id):
    user = get_current_user()
    if not _has_active_membership(user):
        return _membership_denied("Yayın akışını oynatmak")
    if str(doc_id).startswith("direct_") and user.get("role") != "admin" and not _user_owns_recording(user, doc_id):
        return Response("Bu kayda erişim yetkiniz yok", status=403)
    try:
        info = resolve_video_stream(doc_id)
        resp = Response(info["m3u8"], content_type="application/vnd.apple.mpegurl")
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Cache-Control"] = "no-cache"
        return resp
    except RecordingInProgressError as e:
        return Response(str(e), status=409, content_type="text/plain; charset=utf-8")
    except Exception as e:
        return Response(str(e), status=500)


@app.route("/api/download", methods=["GET"])
def api_download():
    if not _has_active_membership(get_current_user()):
        return _membership_denied("Video indirmek")
    u = request.args.get("u", "")
    name = re.sub(r"[^a-zA-Z0-9._-]", "_", request.args.get("name", "sestompe.mp4"))
    if not u.startswith("https://"):
        return "Gecersiz URL", 400
    req_headers = {"User-Agent": UA}
    if "Range" in request.headers:
        req_headers["Range"] = request.headers["Range"]
    r = requests.get(u, headers=req_headers, stream=True, timeout=60)
    out_headers = {
        "Content-Type": r.headers.get("Content-Type", "video/mp4"),
        "Content-Disposition": f'attachment; filename="{name}"',
    }
    for h in ("Content-Length", "Content-Range", "Accept-Ranges"):
        if h in r.headers:
            out_headers[h] = r.headers[h]
    return Response(
        stream_with_context(r.iter_content(256 * 1024)),
        status=r.status_code,
        headers=out_headers,
    )


@app.route("/api/download-full/<doc_id>", methods=["GET"])
def api_download_full(doc_id):
    """Download the ENTIRE recording as a single MP4 file (merges all parts losslessly with FFmpeg if multi-part)."""
    user = get_current_user()
    if not _has_active_membership(user):
        return _membership_denied("Tam video indirmek")
    if str(doc_id).startswith("direct_") and user.get("role") != "admin" and not _user_owns_recording(user, doc_id):
        return Response("Bu kayda erişim yetkiniz yok", status=403)
    try:
        info = resolve_video_stream(doc_id)
    except RecordingInProgressError as e:
        return Response(str(e), status=409, content_type="text/plain; charset=utf-8")
    urls = info["partUrls"]
    if not urls:
        return "Video kaynagi bulunamadi", 404

    user_prefix = re.sub(r"[^a-zA-Z0-9_-]", "", request.args.get("user") or "stream")
    filename = f"sestompe_{user_prefix}_{doc_id}_full.mp4"

    if len(urls) == 1 or not FFMPEG_BIN or not os.path.exists(FFMPEG_BIN):
        u = urls[0]
        req_headers = {"User-Agent": UA}
        if "Range" in request.headers:
            req_headers["Range"] = request.headers["Range"]
        r = requests.get(u, headers=req_headers, stream=True, timeout=60)
        if r.status_code in (401, 403, 404, 410):
            r.close()
            PLAYLIST_CACHE.pop(doc_id, None)
            try:
                info = resolve_video_stream(doc_id)
                if info.get("partUrls"):
                    r = requests.get(info["partUrls"][0], headers=req_headers, stream=True, timeout=60)
            except Exception:
                pass
        out_headers = {
            "Content-Type": "video/mp4",
            "Content-Disposition": f'attachment; filename="{filename}"',
        }
        for h in ("Content-Length", "Content-Range", "Accept-Ranges"):
            if h in r.headers:
                out_headers[h] = r.headers[h]
        return Response(
            stream_with_context(r.iter_content(256 * 1024)),
            status=r.status_code,
            headers=out_headers,
        )

    fd, concat_path = tempfile.mkstemp(suffix=".txt", text=True)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("ffconcat version 1.0\n")
        for u in urls:
            f.write(f"file '{u}'\n")

    cmd = [
        FFMPEG_BIN,
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "concat",
        "-safe",
        "0",
        "-protocol_whitelist",
        "file,http,https,tcp,tls,crypto",
        "-i",
        concat_path,
        "-c",
        "copy",
        "-movflags",
        "frag_keyframe+empty_moov+default_base_moof",
        "-f",
        "mp4",
        "pipe:1",
    ]

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=256 * 1024,
    )

    def generate():
        try:
            while True:
                chunk = proc.stdout.read(256 * 1024)
                if not chunk:
                    break
                yield chunk
        finally:
            try:
                proc.kill()
            except Exception:
                pass
            try:
                os.remove(concat_path)
            except Exception:
                pass

    return Response(
        generate(),
        content_type="video/mp4",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@app.route("/api/transcode-full/<doc_id>", methods=["GET"])
def api_transcode_full(doc_id):
    """On-the-fly FFmpeg HEVC -> H.264 stream converter across ALL parts of a recording."""
    user = get_current_user()
    if not _has_active_membership(user):
        return _membership_denied("Yayın akışını izlemek")
    if str(doc_id).startswith("direct_") and user.get("role") != "admin" and not _user_owns_recording(user, doc_id):
        return Response("Bu kayda erişim yetkiniz yok", status=403)
    if not FFMPEG_BIN or not os.path.exists(FFMPEG_BIN):
        return "FFmpeg bulunamadi", 500
    try:
        info = resolve_video_stream(doc_id)
    except RecordingInProgressError as e:
        return Response(str(e), status=409, content_type="text/plain; charset=utf-8")
    urls = info["partUrls"]
    if not urls:
        return "Video bulunamadi", 404

    fd, concat_path = tempfile.mkstemp(suffix=".txt", text=True)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("ffconcat version 1.0\n")
        for u in urls:
            f.write(f"file '{u}'\n")

    cmd = [
        FFMPEG_BIN,
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "concat",
        "-safe",
        "0",
        "-protocol_whitelist",
        "file,http,https,tcp,tls,crypto",
        "-i",
        concat_path,
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-tune",
        "zerolatency",
        "-crf",
        "24",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-movflags",
        "frag_keyframe+empty_moov+default_base_moof",
        "-f",
        "mp4",
        "pipe:1",
    ]

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=64 * 1024,
    )

    def generate():
        try:
            while True:
                chunk = proc.stdout.read(64 * 1024)
                if not chunk:
                    break
                yield chunk
        finally:
            try:
                proc.kill()
            except Exception:
                pass
            try:
                os.remove(concat_path)
            except Exception:
                pass

    return Response(
        generate(),
        content_type="video/mp4",
        headers={"Cache-Control": "no-store", "Access-Control-Allow-Origin": "*"},
    )


@app.route("/api/clip-download/<doc_id>", methods=["GET"])
def api_clip_download(doc_id):
    """Losslessly cut and stream a highlighted scene/moment clip as MP4 using FFmpeg."""
    user = get_current_user()
    if not _has_active_membership(user):
        return _membership_denied("Klip kesmek ve indirmek")
    if str(doc_id).startswith("direct_") and user.get("role") != "admin" and not _user_owns_recording(user, doc_id):
        return Response("Bu kayda erişim yetkiniz yok", status=403)
    if not FFMPEG_BIN or not os.path.exists(FFMPEG_BIN):
        return "FFmpeg bulunamadi", 500
    try:
        start_sec = max(0.0, float(request.args.get("start") or 0.0))
    except Exception:
        start_sec = 0.0
    try:
        end_raw = request.args.get("end")
        end_sec = float(end_raw) if end_raw is not None else (start_sec + 15.0)
    except Exception:
        end_sec = start_sec + 15.0

    clip_dur = min(180.0, max(3.0, end_sec - start_sec))

    try:
        info = resolve_video_stream(doc_id)
    except RecordingInProgressError as e:
        return Response(str(e), status=409, content_type="text/plain; charset=utf-8")
    urls = info.get("partUrls") or []
    if not urls:
        return "Video kaynagi bulunamadi", 404

    user_prefix = re.sub(r"[^a-zA-Z0-9_-]", "", request.args.get("user") or "stream")
    filename = f"sestompe_{user_prefix}_{doc_id}_clip_{int(start_sec)}s_{int(start_sec + clip_dur)}s.mp4"

    concat_path = None
    if len(urls) == 1:
        cmd = [
            FFMPEG_BIN,
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{start_sec:.2f}",
            "-i",
            urls[0],
            "-t",
            f"{clip_dur:.2f}",
            "-c",
            "copy",
            "-movflags",
            "frag_keyframe+empty_moov+default_base_moof",
            "-f",
            "mp4",
            "pipe:1",
        ]
    else:
        fd, concat_path = tempfile.mkstemp(suffix=".txt", text=True)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("ffconcat version 1.0\n")
            for u in urls:
                f.write(f"file '{u}'\n")
        cmd = [
            FFMPEG_BIN,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-protocol_whitelist",
            "file,http,https,tcp,tls,crypto",
            "-i",
            concat_path,
            "-ss",
            f"{start_sec:.2f}",
            "-t",
            f"{clip_dur:.2f}",
            "-c",
            "copy",
            "-movflags",
            "frag_keyframe+empty_moov+default_base_moof",
            "-f",
            "mp4",
            "pipe:1",
        ]

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=128 * 1024,
    )

    def generate():
        try:
            while True:
                chunk = proc.stdout.read(128 * 1024)
                if not chunk:
                    break
                yield chunk
        finally:
            try:
                proc.kill()
            except Exception:
                pass
            if concat_path:
                try:
                    os.remove(concat_path)
                except Exception:
                    pass

    return Response(
        generate(),
        content_type="video/mp4",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@app.route("/api/transcode", methods=["GET"])
def api_transcode():
    """On-the-fly FFmpeg HEVC -> H.264 stream converter for a single part URL."""
    if not _has_active_membership(get_current_user()):
        return _membership_denied("Yayın akışını izlemek")
    u = request.args.get("u", "")
    start = float(request.args.get("ss") or 0)
    if not u.startswith("https://"):
        return "Gecersiz URL", 400
    if not FFMPEG_BIN or not os.path.exists(FFMPEG_BIN):
        return "FFmpeg bulunamadi", 500

    cmd = [FFMPEG_BIN, "-hide_banner", "-loglevel", "error"]
    if start > 0:
        cmd += ["-ss", str(start)]
    cmd += [
        "-i",
        u,
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-tune",
        "zerolatency",
        "-crf",
        "24",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-movflags",
        "frag_keyframe+empty_moov+default_base_moof",
        "-f",
        "mp4",
        "pipe:1",
    ]

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=64 * 1024,
    )

    def generate():
        try:
            while True:
                chunk = proc.stdout.read(64 * 1024)
                if not chunk:
                    break
                yield chunk
        finally:
            try:
                proc.kill()
            except Exception:
                pass

    return Response(
        generate(),
        content_type="video/mp4",
        headers={"Cache-Control": "no-store", "Access-Control-Allow-Origin": "*"},
    )


# ----------------------------------------------------------------------
# Page Routes (Templates)
# ----------------------------------------------------------------------
@app.route("/")
def index():
    if get_current_user() is None:
        return render_template("welcome.html", plans=MEMBERSHIP_PLANS, contact=SUPPORT_TELEGRAM_URL, v=ASSET_VERSION)
    return render_template("index.html", v=ASSET_VERSION)


@app.route("/admin", methods=["GET", "POST"])
def admin_page():
    error = None
    if request.method == "POST":
        pwd = request.form.get("password") or ""
        if USER_MANAGER.verify_admin_password(pwd):
            flask_session.permanent = True
            flask_session["is_admin"] = True
            flask_session["user_id"] = "admin"
            return redirect(url_for("admin_page"))
        error = "Hatalı admin şifresi!"
    if not is_admin_authenticated():
        return render_template("admin_login.html", error=error, v=ASSET_VERSION)
    return render_template("admin.html", v=ASSET_VERSION)


@app.route("/admin/logout")
def admin_logout():
    flask_session.pop("is_admin", None)
    if flask_session.get("user_id") == "admin":
        flask_session.pop("user_id", None)
    return redirect(url_for("admin_page"))


def _startup_prewarm_explore_previews():
    time.sleep(4)
    try:
        picked = _get_explore_free_preview_ids(force=True)
        if picked:
            _prewarm_explore_previews_async(picked)
    except Exception:
        pass


if os.environ.get("SESTOMPE_NO_BG_WORKERS") != "1":
    start_state_sync_daemon(DATA_DIR)
    threading.Thread(target=ensure_app_booted, daemon=True, name="sestompe-auto-boot").start()
    threading.Thread(target=_startup_prewarm_explore_previews, daemon=True, name="sestompe-preview-boot").start()


if __name__ == "__main__":
    logfile = os.environ.get("SESTOMPE_LOG_FILE") or ""
    if "--logfile" in sys.argv:
        try:
            idx = sys.argv.index("--logfile")
            if idx + 1 < len(sys.argv):
                logfile = sys.argv[idx + 1]
        except Exception:
            pass
    if logfile:
        os.makedirs(os.path.dirname(os.path.abspath(logfile)), exist_ok=True)
        _log_fh = open(logfile, "a", encoding="utf-8", buffering=1)
        sys.stdout = _log_fh
        sys.stderr = _log_fh

    port = int(os.environ.get("PORT", "5000"))
    host = os.environ.get("HOST", "0.0.0.0" if "PORT" in os.environ else "127.0.0.1")
    if os.environ.get("SESTOMPE_NO_BG_WORKERS") != "1":
        ensure_app_booted()
    print(f"sestompe calisiyor: http://{host}:{port}", flush=True)
    app.run(host=host, port=port, debug=False, threaded=True, use_reloader=False)
