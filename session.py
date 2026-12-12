"""Manage account.json and session.json using pure HTTP requests (no browser popup needed)."""
import json
import os

import requests

from temp_email_register import UA, http_login_and_save_session, register

_DATA_DIR = os.environ.get("SESTOMPE_DATA_DIR") or os.path.dirname(os.path.abspath(__file__))
os.makedirs(_DATA_DIR, exist_ok=True)
ACCOUNT_FILE = os.path.join(_DATA_DIR, "account.json")
SESSION_FILE = os.path.join(_DATA_DIR, "session.json")


def get_account():
    if os.path.exists(ACCOUNT_FILE):
        try:
            with open(ACCOUNT_FILE, encoding="utf-8") as f:
                acc = json.load(f)
            if acc.get("email") and acc.get("password"):
                return acc
        except Exception:
            pass
    return register(save_session=True)


def has_valid_jwt():
    if not os.path.exists(SESSION_FILE):
        return False
    try:
        with open(SESSION_FILE, encoding="utf-8") as f:
            state = json.load(f)
        return any(
            c.get("name") == "strapi_jwt2" and c.get("value")
            for c in state.get("cookies", [])
        )
    except Exception:
        return False


def login_and_save_session():
    acc = get_account()
    try:
        return http_login_and_save_session(acc["email"], acc["password"], SESSION_FILE)
    except Exception:
        acc_new = register(save_session=True, save_to_disk=True)
        return acc_new.get("_session_state")


def ensure_session():
    if not os.path.exists(ACCOUNT_FILE):
        register(save_session=True)
    elif not has_valid_jwt():
        login_and_save_session()


def build_http_session():
    """Return a requests.Session preloaded with cookies from session.json."""
    ensure_session()
    s = requests.Session()
    s.headers.update({"User-Agent": UA})
    if os.path.exists(SESSION_FILE):
        with open(SESSION_FILE, encoding="utf-8") as f:
            state = json.load(f)
        for c in state.get("cookies", []):
            s.cookies.set(
                c["name"],
                c["value"],
                domain=c.get("domain") or ".livestreamrecorder.com",
                path=c.get("path") or "/",
            )
    return s


if __name__ == "__main__":
    ensure_session()
    print("Session ready:", SESSION_FILE)
