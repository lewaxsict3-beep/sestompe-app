"""Thread-safe multi-user authentication, tiered VIP memberships & in-site messaging."""
import json
import os
import re
import threading
import uuid
from datetime import datetime, timedelta, timezone

from werkzeug.security import check_password_hash, generate_password_hash

SUPPORT_TELEGRAM_HANDLE = "@esrabgaaa"
SUPPORT_TELEGRAM_URL = "https://t.me/esrabgaaa"

MEMBERSHIP_PLANS = [
    {
        "id": "1d",
        "name": "1 Günlük Geçiş",
        "days": 1,
        "price": 200,
        "currency": "TL",
        "priceLabel": "200 ₺",
        "periodLabel": "24 Saat",
        "badge": "",
        "features": [
            "Tüm canlı yayınları ve arşiv videolarını sınırsız izleme",
            "7/24 bulut oto-kayıt ve sadece size özel gizli takip listesi",
            "Anlar (Sahne Arama) ve sınırsız MP4 / klip indirme",
        ],
    },
    {
        "id": "1m",
        "name": "1 Aylık Üyelik",
        "days": 30,
        "price": 700,
        "currency": "TL",
        "priceLabel": "700 ₺",
        "periodLabel": "30 Gün",
        "badge": "",
        "features": [
            "30 gün boyunca tüm canlı yayınlar ve arşiv kayıtları",
            "Kişiye özel gizli 7/24 bulut oto-kayıt & Telegram arşivi",
            "Anlar (Sahne Arama) ve sınırsız MP4 indirme",
        ],
    },
    {
        "id": "3m",
        "name": "3 Aylık VIP",
        "days": 90,
        "price": 900,
        "currency": "TL",
        "priceLabel": "900 ₺",
        "periodLabel": "90 Gün",
        "badge": "Popüler",
        "features": [
            "3 ay kesintisiz canlı yayın izleme + DVR baştan oynatma",
            "Yalnızca size ait gizli 7/24 sunucu oto-kayıt listesi",
            "Anlar araması, sınırsız MP4 ve anlık klip indirme",
        ],
    },
    {
        "id": "1y",
        "name": "1 Yıllık Pro",
        "days": 365,
        "price": 2000,
        "currency": "TL",
        "priceLabel": "2.000 ₺",
        "periodLabel": "365 Gün",
        "badge": "En Avantajlı",
        "features": [
            "Tam 1 yıl limitsiz yayın izleme, arşiv ve canlı kayıtlar",
            "Kişiye özel 7/24 otomatik bulut kayıt sistemi",
            "En düşük aylık maliyet + öncelikli destek (@esrabgaaa)",
        ],
    },
]

_PLAN_BY_ID = {p["id"]: p for p in MEMBERSHIP_PLANS}


def _now_iso():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_iso_dt(raw):
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _compute_membership(u):
    if not isinstance(u, dict):
        return {
            "plan": "free",
            "planName": "Ön İzleme (Üyelik Yok)",
            "active": False,
            "expired": False,
            "unlimited": False,
            "expiresAt": None,
            "remainingSeconds": 0,
            "remainingText": "Üyelik Yok",
        }
    role = "admin" if u.get("role") == "admin" else "user"
    if role == "admin":
        return {
            "plan": "admin",
            "planName": "Yönetici (Sınırsız)",
            "active": True,
            "expired": False,
            "unlimited": True,
            "expiresAt": None,
            "remainingSeconds": None,
            "remainingText": "Sınırsız",
        }
    plan = str(u.get("membershipPlan") or "free").strip().lower()
    if plan == "unlimited":
        return {
            "plan": "unlimited",
            "planName": "Sınırsız VIP",
            "active": True,
            "expired": False,
            "unlimited": True,
            "expiresAt": None,
            "remainingSeconds": None,
            "remainingText": "Sınırsız",
        }
    raw_exp = u.get("membershipExpiresAt")
    exp_dt = _parse_iso_dt(raw_exp)
    if exp_dt is not None:
        now = datetime.now(timezone.utc)
        if exp_dt > now:
            rem_sec = int((exp_dt - now).total_seconds())
            days = rem_sec // 86400
            hours = (rem_sec % 86400) // 3600
            mins = (rem_sec % 3600) // 60
            if days >= 1:
                rem_txt = f"{days} gün {hours} saat"
            elif hours >= 1:
                rem_txt = f"{hours} saat {mins} dk"
            else:
                rem_txt = f"{max(1, mins)} dk"
            plan_info = _PLAN_BY_ID.get(plan)
            return {
                "plan": plan if plan in _PLAN_BY_ID else "custom",
                "planName": plan_info["name"] if plan_info else "Özel VIP Üyelik",
                "active": True,
                "expired": False,
                "unlimited": False,
                "expiresAt": exp_dt.isoformat().replace("+00:00", "Z"),
                "remainingSeconds": rem_sec,
                "remainingText": rem_txt,
            }
        return {
            "plan": "free",
            "planName": "Süresi Doldu",
            "active": False,
            "expired": True,
            "unlimited": False,
            "expiresAt": raw_exp,
            "remainingSeconds": 0,
            "remainingText": "Süresi Doldu",
        }
    return {
        "plan": "free",
        "planName": "Ön İzleme (Üyelik Yok)",
        "active": False,
        "expired": False,
        "unlimited": False,
        "expiresAt": None,
        "remainingSeconds": 0,
        "remainingText": "Üyelik Yok",
    }


def _normalize_permissions(perms, role="user"):
    if role == "admin":
        return {"canRecord": True, "canDownload": True, "canViewVault": True}
    src = perms if isinstance(perms, dict) else {}
    return {
        "canRecord": bool(src.get("canRecord", True)),
        "canDownload": bool(src.get("canDownload", True)),
        "canViewVault": bool(src.get("canViewVault", False)),
    }


def _public_user(u):
    if not isinstance(u, dict):
        return None
    role = "admin" if u.get("role") == "admin" else "user"
    mem = _compute_membership(u)
    return {
        "id": u.get("id") or "",
        "username": u.get("username") or "",
        "displayName": u.get("displayName") or u.get("username") or "",
        "role": role,
        "status": u.get("status") or "approved",
        "permissions": _normalize_permissions(u.get("permissions"), role),
        "membership": mem,
        "isMember": bool(mem.get("active")),
        "note": u.get("note") or "",
        "createdAt": u.get("createdAt") or "",
        "lastLoginAt": u.get("lastLoginAt") or "",
    }


def _atomic_write_json(path, payload):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


class UserManager:
    """Manages open preview registration, VIP membership plans, private user workspaces & messages."""

    def __init__(self, data_dir, admin_password=None):
        self.data_dir = os.path.abspath(data_dir)
        os.makedirs(self.data_dir, exist_ok=True)
        self.users_file = os.path.join(self.data_dir, "users.json")
        self.messages_file = os.path.join(self.data_dir, "user_messages.json")
        self.user_data_dir = os.path.join(self.data_dir, "user_data")
        os.makedirs(self.user_data_dir, exist_ok=True)
        self._admin_password = str(admin_password or "")
        if self._admin_password == "sestompe123":  # Retired public default
            self._admin_password = ""
        self._lock = threading.RLock()
        self.ensure_default_admin()

    def _load_users_raw(self):
        if not os.path.exists(self.users_file):
            return []
        try:
            with open(self.users_file, encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict) and isinstance(raw.get("users"), list):
                return raw["users"]
            if isinstance(raw, list):
                return raw
        except Exception:
            pass
        return []

    def _save_users_raw(self, users):
        _atomic_write_json(self.users_file, {"users": users})

    def ensure_default_admin(self):
        with self._lock:
            users = self._load_users_raw()
            for u in users:
                if (u.get("username") or "").lower() == "admin":
                    changed = False
                    if u.get("role") != "admin":
                        u["role"] = "admin"
                        changed = True
                    if u.get("status") != "approved":
                        u["status"] = "approved"
                        changed = True
                    if u.get("membershipPlan") != "unlimited":
                        u["membershipPlan"] = "unlimited"
                        changed = True
                    # Retire the old public password even on restored volumes.
                    existing = u.get("passwordHash")
                    if existing and check_password_hash(existing, "sestompe123"):
                        u["passwordHash"] = ""
                        changed = True
                    if changed:
                        self._save_users_raw(users)
                    return _public_user(u)
            admin_entry = {
                "id": "admin",
                "username": "admin",
                "displayName": "Yönetici",
                "passwordHash": "",  # This account uses SESTOMPE_ADMIN_PASS.
                "role": "admin",
                "status": "approved",
                "membershipPlan": "unlimited",
                "membershipExpiresAt": None,
                "permissions": _normalize_permissions({}, "admin"),
                "note": "Ana yönetici hesabı",
                "createdAt": _now_iso(),
                "lastLoginAt": "",
            }
            users.insert(0, admin_entry)
            self._save_users_raw(users)
            return _public_user(admin_entry)

    def verify_admin_password(self, pwd):
        if not pwd:
            return False
        if pwd == self._admin_password:
            return True
        with self._lock:
            users = self._load_users_raw()
            for u in users:
                if (u.get("username") or "").lower() == "admin" and u.get("passwordHash"):
                    return bool(check_password_hash(u["passwordHash"], pwd))
        return False

    def authenticate(self, username, password):
        uname = (username or "").strip().lstrip("@").lower()
        pwd = str(password or "")
        if not uname or not pwd:
            return {"ok": False, "code": "invalid", "error": "Kullanıcı adı ve şifre gereklidir."}

        with self._lock:
            users = self._load_users_raw()
            target = next((u for u in users if (u.get("username") or "").lower() == uname), None)
            if not target:
                return {"ok": False, "code": "invalid", "error": "Kullanıcı adı veya şifre hatalı."}

            valid_pwd = False
            if target.get("passwordHash") and check_password_hash(target["passwordHash"], pwd):
                valid_pwd = True
            elif target.get("id") == "admin" and pwd == self._admin_password:
                valid_pwd = True

            if not valid_pwd:
                return {"ok": False, "code": "invalid", "error": "Kullanıcı adı veya şifre hatalı."}

            status = target.get("status") or "approved"
            if status == "suspended":
                return {
                    "ok": False,
                    "code": "suspended",
                    "error": f"Hesabınız askıya alınmıştır. Destek için {SUPPORT_TELEGRAM_HANDLE} ile iletişime geçin.",
                }
            # Open registration: migrate legacy pending accounts to approved (free preview mode until VIP granted)
            if status != "approved":
                target["status"] = "approved"
                target.setdefault("membershipPlan", "free")
                target.setdefault("membershipExpiresAt", None)

            target["lastLoginAt"] = _now_iso()
            self._save_users_raw(users)
            return {"ok": True, "user": _public_user(target)}

    def _validate_credentials(self, username, password):
        uname = (username or "").strip().lstrip("@").lower()
        if not re.fullmatch(r"[a-z0-9._-]{3,32}", uname):
            raise ValueError("Kullanıcı adı 3-32 karakter uzunluğunda (harf, rakam, ., _, -) olmalıdır.")
        pwd = str(password or "")
        if len(pwd) < 4:
            raise ValueError("Şifre en az 4 karakter olmalıdır.")
        return uname, pwd

    def register_request(self, username, password, display_name="", note=""):
        """Instant open registration: user enters in preview-only mode until admin grants VIP."""
        uname, pwd = self._validate_credentials(username, password)
        with self._lock:
            users = self._load_users_raw()
            if any((u.get("username") or "").lower() == uname for u in users):
                raise ValueError("Bu kullanıcı adı zaten kayıtlı.")
            entry = {
                "id": f"u_{uuid.uuid4().hex[:10]}",
                "username": uname,
                "displayName": (display_name or "").strip()[:60] or uname,
                "passwordHash": generate_password_hash(pwd),
                "role": "user",
                "status": "approved",
                "membershipPlan": "free",
                "membershipExpiresAt": None,
                "permissions": _normalize_permissions({"canRecord": True, "canDownload": True, "canViewVault": False}, "user"),
                "note": (note or "").strip()[:160],
                "createdAt": _now_iso(),
                "lastLoginAt": _now_iso(),
            }
            users.append(entry)
            self._save_users_raw(users)
            return _public_user(entry)

    @staticmethod
    def _apply_membership_fields(target, plan_id, custom_days=None, extend=True):
        if target.get("role") == "admin" or target.get("id") == "admin":
            target["membershipPlan"] = "unlimited"
            target["membershipExpiresAt"] = None
            return
        pid = str(plan_id or "free").strip().lower()
        if pid in ("free", "none", "revoke", "cancel"):
            target["membershipPlan"] = "free"
            target["membershipExpiresAt"] = None
            return
        if pid == "unlimited":
            target["membershipPlan"] = "unlimited"
            target["membershipExpiresAt"] = None
            return

        if pid in _PLAN_BY_ID:
            days = int(_PLAN_BY_ID[pid]["days"])
        elif pid == "custom" or custom_days is not None:
            days = max(1, min(3650, int(custom_days or 1)))
            pid = "custom"
        else:
            raise ValueError(f"Geçersiz üyelik paketi: {plan_id}")

        now = datetime.now(timezone.utc)
        base = now
        if extend:
            cur_exp = _parse_iso_dt(target.get("membershipExpiresAt"))
            if cur_exp is not None and cur_exp > now:
                base = cur_exp
        new_exp = base + timedelta(days=days)
        target["membershipPlan"] = pid
        target["membershipExpiresAt"] = new_exp.isoformat().replace("+00:00", "Z")

    def grant_membership(self, user_id, plan_id, custom_days=None, extend=True):
        uid = (user_id or "").strip()
        with self._lock:
            users = self._load_users_raw()
            target = next((u for u in users if u.get("id") == uid), None)
            if not target:
                raise ValueError("Kullanıcı bulunamadı.")
            self._apply_membership_fields(target, plan_id, custom_days=custom_days, extend=extend)
            target["status"] = "approved"
            self._save_users_raw(users)
            return _public_user(target)

    def admin_create_user(self, username, password, display_name="", role="user", permissions=None, note="", plan_id="free", custom_days=None):
        uname, pwd = self._validate_credentials(username, password)
        clean_role = "admin" if role == "admin" else "user"
        with self._lock:
            users = self._load_users_raw()
            if any((u.get("username") or "").lower() == uname for u in users):
                raise ValueError("Bu kullanıcı adı zaten kayıtlı.")
            entry = {
                "id": f"u_{uuid.uuid4().hex[:10]}",
                "username": uname,
                "displayName": (display_name or "").strip()[:60] or uname,
                "passwordHash": generate_password_hash(pwd),
                "role": clean_role,
                "status": "approved",
                "membershipPlan": "unlimited" if clean_role == "admin" else "free",
                "membershipExpiresAt": None,
                "permissions": _normalize_permissions(permissions, clean_role),
                "note": (note or "").strip()[:160],
                "createdAt": _now_iso(),
                "lastLoginAt": "",
            }
            if clean_role != "admin" and plan_id and str(plan_id).strip().lower() not in ("free", "none", ""):
                self._apply_membership_fields(entry, plan_id, custom_days=custom_days, extend=False)
            users.append(entry)
            self._save_users_raw(users)
            return _public_user(entry)

    def get_user(self, user_id):
        uid = (user_id or "").strip()
        if not uid:
            return None
        with self._lock:
            for u in self._load_users_raw():
                if u.get("id") == uid:
                    return _public_user(u)
        return None

    def list_users(self):
        with self._lock:
            users = self._load_users_raw()
        out = []
        for u in users:
            pub = _public_user(u)
            ud = self.get_user_data(pub["id"])
            pub["favoriteCreatorsCount"] = len(ud.get("favoriteCreators") or [])
            pub["favoriteVideosCount"] = len(ud.get("favoriteVideos") or [])
            out.append(pub)
        return out

    def update_user(
        self,
        user_id,
        status=None,
        role=None,
        permissions=None,
        display_name=None,
        password=None,
        note=None,
        plan_id=None,
        custom_days=None,
    ):
        uid = (user_id or "").strip()
        with self._lock:
            users = self._load_users_raw()
            target = next((u for u in users if u.get("id") == uid), None)
            if not target:
                raise ValueError("Kullanıcı bulunamadı.")

            is_primary = uid == "admin"
            if status is not None:
                st = str(status).strip().lower()
                if st not in ("approved", "pending", "suspended"):
                    raise ValueError("Geçersiz hesap durumu.")
                if is_primary and st != "approved":
                    raise ValueError("Ana yönetici hesabı askıya alınamaz.")
                target["status"] = st

            if role is not None:
                rl = "admin" if role == "admin" else "user"
                if is_primary and rl != "admin":
                    raise ValueError("Ana yönetici rolü değiştirilemez.")
                target["role"] = rl

            effective_role = target.get("role") or "user"
            if permissions is not None or effective_role == "admin":
                base_perms = permissions if permissions is not None else target.get("permissions")
                target["permissions"] = _normalize_permissions(base_perms, effective_role)

            if display_name is not None and str(display_name).strip():
                target["displayName"] = str(display_name).strip()[:60]
            if note is not None:
                target["note"] = str(note).strip()[:160]
            if password is not None and str(password).strip():
                if len(str(password)) < 4:
                    raise ValueError("Şifre en az 4 karakter olmalıdır.")
                target["passwordHash"] = generate_password_hash(str(password))

            if plan_id is not None:
                self._apply_membership_fields(target, plan_id, custom_days=custom_days, extend=True)

            self._save_users_raw(users)
            return _public_user(target)

    def delete_user(self, user_id):
        uid = (user_id or "").strip()
        if uid == "admin":
            raise ValueError("Ana yönetici hesabı silinemez.")
        with self._lock:
            users = self._load_users_raw()
            kept = [u for u in users if u.get("id") != uid]
            if len(kept) == len(users):
                return False
            self._save_users_raw(kept)
        data_file = self._user_data_path(uid)
        if os.path.exists(data_file):
            try:
                os.remove(data_file)
            except Exception:
                pass
        return True

    # ------------------------------------------------------------------
    # Per-User Workspace (Favorite Creators, Favorite Videos, History)
    # ------------------------------------------------------------------
    def _user_data_path(self, user_id):
        safe = re.sub(r"[^a-zA-Z0-9_-]", "_", str(user_id or "default"))
        return os.path.join(self.user_data_dir, f"{safe}.json")

    def get_user_data(self, user_id):
        path = self._user_data_path(user_id)
        default = {"favoriteCreators": [], "favoriteVideos": [], "watchHistory": []}
        with self._lock:
            if not os.path.exists(path):
                return default
            try:
                with open(path, encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    return {
                        "favoriteCreators": list(raw.get("favoriteCreators") or []),
                        "favoriteVideos": list(raw.get("favoriteVideos") or []),
                        "watchHistory": list(raw.get("watchHistory") or []),
                    }
            except Exception:
                pass
        return default

    def _save_user_data(self, user_id, data):
        _atomic_write_json(self._user_data_path(user_id), data)

    def toggle_favorite_creator(self, user_id, platform, username, nickname="", avatar_url=""):
        plat = (platform or "tiktok").strip().lower()
        clean_user = (username or "").strip().lstrip("@")
        if not clean_user:
            raise ValueError("Yayıncı kullanıcı adı gerekli.")
        ul = clean_user.lower()

        with self._lock:
            data = self.get_user_data(user_id)
            creators = data["favoriteCreators"]
            idx = next(
                (
                    i
                    for i, it in enumerate(creators)
                    if (it.get("platform") or "").lower() == plat and (it.get("username") or "").lower() == ul
                ),
                -1,
            )
            if idx >= 0:
                creators.pop(idx)
                favorited = False
            else:
                creators.insert(
                    0,
                    {
                        "platform": plat,
                        "username": clean_user,
                        "nickname": (nickname or clean_user).strip(),
                        "avatarUrl": (avatar_url or "").strip(),
                        "addedAt": _now_iso(),
                    },
                )
                data["favoriteCreators"] = creators[:200]
                favorited = True
            self._save_user_data(user_id, data)
            return {"favorited": favorited, "items": data["favoriteCreators"]}

    def toggle_favorite_video(self, user_id, video_summary):
        if not isinstance(video_summary, dict) or not video_summary.get("documentId"):
            raise ValueError("Geçerli video bilgisi gerekli.")
        doc_id = str(video_summary["documentId"]).strip()
        with self._lock:
            data = self.get_user_data(user_id)
            vids = data["favoriteVideos"]
            idx = next((i for i, v in enumerate(vids) if v.get("documentId") == doc_id), -1)
            if idx >= 0:
                vids.pop(idx)
                favorited = False
            else:
                vids.insert(0, dict(video_summary))
                data["favoriteVideos"] = vids[:150]
                favorited = True
            self._save_user_data(user_id, data)
            return {"favorited": favorited, "items": data["favoriteVideos"]}

    def record_watch_history(self, user_id, video_summary):
        if not isinstance(video_summary, dict) or not video_summary.get("documentId"):
            return []
        doc_id = str(video_summary["documentId"]).strip()
        with self._lock:
            data = self.get_user_data(user_id)
            hist = [v for v in data["watchHistory"] if v.get("documentId") != doc_id]
            hist.insert(0, dict(video_summary))
            data["watchHistory"] = hist[:60]
            self._save_user_data(user_id, data)
            return data["watchHistory"]

    def clear_user_list(self, user_id, kind):
        valid_kinds = ("favoriteVideos", "favoriteCreators", "watchHistory")
        if kind not in valid_kinds:
            raise ValueError("Geçersiz liste türü.")
        with self._lock:
            data = self.get_user_data(user_id)
            data[kind] = []
            self._save_user_data(user_id, data)
            return []

    # ------------------------------------------------------------------
    # In-Site Membership & Support Messaging (User <-> Admin)
    # ------------------------------------------------------------------
    def _load_messages_raw(self):
        if not os.path.exists(self.messages_file):
            return []
        try:
            with open(self.messages_file, encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict) and isinstance(raw.get("messages"), list):
                return raw["messages"]
            if isinstance(raw, list):
                return raw
        except Exception:
            pass
        return []

    def _save_messages_raw(self, msgs):
        _atomic_write_json(self.messages_file, {"messages": msgs[-1000:]})

    def send_message(self, user_id, text, sender="user", plan_id="", username="", display_name=""):
        uid = (user_id or "").strip()
        clean_txt = (text or "").strip()
        if not uid:
            raise ValueError("Kullanıcı bilgisi gerekli.")
        if not clean_txt:
            raise ValueError("Mesaj metni boş olamaz.")
        clean_txt = clean_txt[:1000]
        clean_sender = "admin" if sender == "admin" else "user"
        clean_plan = str(plan_id or "").strip().lower()
        if clean_plan not in _PLAN_BY_ID:
            clean_plan = ""

        with self._lock:
            u = self.get_user(uid)
            uname = username or (u or {}).get("username") or uid
            dname = display_name or (u or {}).get("displayName") or uname
            msgs = self._load_messages_raw()
            entry = {
                "id": f"m_{uuid.uuid4().hex[:10]}",
                "userId": uid,
                "username": uname,
                "displayName": dname,
                "sender": clean_sender,
                "planId": clean_plan,
                "text": clean_txt,
                "createdAt": _now_iso(),
                "readByAdmin": clean_sender == "admin",
                "readByUser": clean_sender == "user",
            }
            msgs.append(entry)
            self._save_messages_raw(msgs)
            return entry

    def list_user_messages(self, user_id, mark_read=True):
        uid = (user_id or "").strip()
        with self._lock:
            msgs = self._load_messages_raw()
            changed = False
            user_msgs = []
            for m in msgs:
                if m.get("userId") == uid:
                    if mark_read and m.get("sender") == "admin" and not m.get("readByUser"):
                        m["readByUser"] = True
                        changed = True
                    user_msgs.append(dict(m))
            if changed:
                self._save_messages_raw(msgs)
            return user_msgs

    def unread_count_for_user(self, user_id):
        uid = (user_id or "").strip()
        with self._lock:
            msgs = self._load_messages_raw()
            return sum(
                1
                for m in msgs
                if m.get("userId") == uid and m.get("sender") == "admin" and not m.get("readByUser")
            )

    def mark_thread_read_by_admin(self, user_id):
        uid = (user_id or "").strip()
        with self._lock:
            msgs = self._load_messages_raw()
            changed = False
            for m in msgs:
                if m.get("userId") == uid and m.get("sender") == "user" and not m.get("readByAdmin"):
                    m["readByAdmin"] = True
                    changed = True
            if changed:
                self._save_messages_raw(msgs)

    def list_all_threads_for_admin(self):
        with self._lock:
            msgs = self._load_messages_raw()
            users_map = {_public_user(u)["id"]: _public_user(u) for u in self._load_users_raw()}
        threads = {}
        for m in msgs:
            uid = m.get("userId") or ""
            if not uid:
                continue
            th = threads.get(uid)
            if th is None:
                uobj = users_map.get(uid)
                th = {
                    "userId": uid,
                    "username": (uobj or {}).get("username") or m.get("username") or uid,
                    "displayName": (uobj or {}).get("displayName") or m.get("displayName") or uid,
                    "membership": (uobj or {}).get("membership") or _compute_membership(None),
                    "latestPlanId": "",
                    "latestAt": m.get("createdAt") or "",
                    "unreadCount": 0,
                    "messages": [],
                }
                threads[uid] = th
            th["messages"].append(dict(m))
            if m.get("planId"):
                th["latestPlanId"] = m["planId"]
            if (m.get("createdAt") or "") > th["latestAt"]:
                th["latestAt"] = m["createdAt"]
            if m.get("sender") == "user" and not m.get("readByAdmin"):
                th["unreadCount"] += 1

        thread_list = sorted(threads.values(), key=lambda t: t.get("latestAt") or "", reverse=True)
        unread_total = sum(t["unreadCount"] for t in thread_list)
        return {"threads": thread_list, "unreadTotal": unread_total}
