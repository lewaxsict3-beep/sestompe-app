"""Automatic persistent state synchronization via a private Hugging Face Dataset.

Free Hugging Face Spaces have an ephemeral local filesystem across rebuilds/restarts.
When HF_TOKEN and HF_STATE_REPO (e.g. 'username/sestompe-state') are set, this module:
  1. Restores all JSON state files (users, tracked creators, ledger, recordings index,
     per-user isolated data, configs, thumbnails) into DATA_DIR on startup BEFORE
     UserManager / BackupManager / DirectRecorderManager initialize.
  2. Watches DATA_DIR in a lightweight background thread and atomically commits only
     changed state files (SHA-256 diff) to the private HF Dataset repo.
  3. Flushes pending changes on shutdown (atexit).

When HF_TOKEN or HF_STATE_REPO is unset, every function is a safe zero-overhead no-op.
"""
import atexit
import hashlib
import os
import shutil
import tempfile
import threading
import time

TOP_STATE_FILES = (
    "users.json",
    "tracked_creators.json",
    "backup_config.json",
    "backup_ledger.json",
    "direct_recorder_config.json",
    "direct_recordings.json",
    "tiktok_uid_cache.json",
    "account.json",
    "accounts_pool.json",
    "session.json",
)
STATE_SUBDIRS = ("user_data", "thumbs")
MAX_SYNC_FILE_BYTES = 5 * 1024 * 1024  # 5 MB per state file guard

_SYNC_LOCK = threading.Lock()
_LAST_HASHES: dict[str, str] = {}
_DAEMON_STARTED = False


def _get_hf_config():
    token = (os.environ.get("HF_TOKEN") or "").strip()
    repo_id = (os.environ.get("HF_STATE_REPO") or "").strip()
    return token, repo_id


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _collect_state_files(data_dir: str) -> dict[str, str]:
    """Return mapping of repo-relative path -> local absolute path for small state files."""
    found: dict[str, str] = {}
    for fname in TOP_STATE_FILES:
        full = os.path.join(data_dir, fname)
        if os.path.isfile(full):
            try:
                if 0 < os.path.getsize(full) <= MAX_SYNC_FILE_BYTES:
                    found[fname] = full
            except OSError:
                pass

    # Persist Telethon MTProto bot .session files so restarts never re-trigger FloodWait
    try:
        for fname in os.listdir(data_dir):
            if fname.endswith(".session") and not fname.endswith(("-journal", ".tmp")):
                full = os.path.join(data_dir, fname)
                if os.path.isfile(full) and 0 < os.path.getsize(full) <= MAX_SYNC_FILE_BYTES:
                    found[fname] = full
    except OSError:
        pass

    for sub in STATE_SUBDIRS:
        sub_dir = os.path.join(data_dir, sub)
        if not os.path.isdir(sub_dir):
            continue
        for root, _dirs, files in os.walk(sub_dir):
            for fname in files:
                if fname.endswith((".tmp", ".lock", ".part", ".mp4", ".ts")):
                    continue
                full = os.path.join(root, fname)
                try:
                    if 0 < os.path.getsize(full) <= MAX_SYNC_FILE_BYTES:
                        rel = os.path.relpath(full, data_dir).replace("\\", "/")
                        found[rel] = full
                except OSError:
                    pass
    return found


def restore_state_on_boot(data_dir: str) -> bool:
    """Restore persisted state from HF private dataset into data_dir before managers boot."""
    token, repo_id = _get_hf_config()
    if not token or not repo_id:
        return False
    try:
        from huggingface_hub import HfApi, snapshot_download

        api = HfApi(token=token)
        try:
            api.create_repo(repo_id=repo_id, repo_type="dataset", private=True, exist_ok=True)
        except Exception as e:
            print(f"[hf-state] create_repo uyarisi ({repo_id}): {e}", flush=True)

        with tempfile.TemporaryDirectory(prefix="sestompe_hf_restore_") as td:
            snapshot_download(
                repo_id=repo_id,
                repo_type="dataset",
                token=token,
                local_dir=td,
            )
            restored = 0
            for root, _dirs, files in os.walk(td):
                rel_root = os.path.relpath(root, td)
                if rel_root.startswith(".git") or rel_root.startswith(".cache"):
                    continue
                for fname in files:
                    if fname in (".gitattributes", "README.md"):
                        continue
                    src = os.path.join(root, fname)
                    rel = fname if rel_root == "." else os.path.join(rel_root, fname)
                    dst = os.path.join(data_dir, rel)
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    shutil.copy2(src, dst)
                    restored += 1

        # Seed initial hashes so we don't immediately re-upload what we just downloaded
        with _SYNC_LOCK:
            for rel, full in _collect_state_files(data_dir).items():
                try:
                    _LAST_HASHES[rel] = _sha256_file(full)
                except OSError:
                    pass

        print(f"[hf-state] Kalici durum geri yuklendi: {restored} dosya ({repo_id})", flush=True)
        return True
    except Exception as e:
        print(f"[hf-state] Baslangic geri yukleme atlandi: {e}", flush=True)
        return False


def sync_state_once(data_dir: str, reason: str = "periodic") -> int:
    """Upload only modified state files in one atomic commit. Returns count of uploaded files."""
    token, repo_id = _get_hf_config()
    if not token or not repo_id:
        return 0
    with _SYNC_LOCK:
        try:
            from huggingface_hub import CommitOperationAdd, HfApi

            current = _collect_state_files(data_dir)
            changed: list[tuple[str, str, str]] = []
            for rel, full in current.items():
                try:
                    digest = _sha256_file(full)
                except OSError:
                    continue
                if _LAST_HASHES.get(rel) != digest:
                    changed.append((rel, full, digest))

            if not changed:
                return 0

            # Copy snapshots to a temp staging dir so concurrent app writes cannot corrupt upload
            with tempfile.TemporaryDirectory(prefix="sestompe_hf_push_") as td:
                ops = []
                for rel, full, _digest in changed:
                    staged = os.path.join(td, rel.replace("/", os.sep))
                    os.makedirs(os.path.dirname(staged), exist_ok=True)
                    try:
                        shutil.copy2(full, staged)
                        ops.append(CommitOperationAdd(path_in_repo=rel, path_or_fileobj=staged))
                    except OSError:
                        pass

                if not ops:
                    return 0

                api = HfApi(token=token)
                api.create_commit(
                    repo_id=repo_id,
                    repo_type="dataset",
                    operations=ops,
                    commit_message=f"sestompe state sync ({reason}, {len(ops)} files)",
                )

            for rel, _full, digest in changed:
                _LAST_HASHES[rel] = digest

            print(f"[hf-state] Durum yedeklendi ({reason}): {len(ops)} degisen dosya -> {repo_id}", flush=True)
            return len(ops)
        except Exception as e:
            print(f"[hf-state] Yedekleme hatasi ({reason}): {e}", flush=True)
            return 0


def start_state_sync_daemon(data_dir: str, interval_sec: int = 60) -> None:
    """Start background state sync daemon if HF_TOKEN & HF_STATE_REPO are configured."""
    global _DAEMON_STARTED
    token, repo_id = _get_hf_config()
    if not token or not repo_id or _DAEMON_STARTED:
        return
    _DAEMON_STARTED = True
    interval = max(30, int(os.environ.get("HF_STATE_SYNC_SECONDS") or interval_sec))

    def _loop():
        while True:
            time.sleep(interval)
            sync_state_once(data_dir, reason="periodic")

    t = threading.Thread(target=_loop, daemon=True, name="sestompe-hf-state-sync")
    t.start()
    atexit.register(lambda: sync_state_once(data_dir, reason="shutdown"))
    print(f"[hf-state] Otomatik kalici durum senkronu aktif (her {interval}sn -> {repo_id})", flush=True)
