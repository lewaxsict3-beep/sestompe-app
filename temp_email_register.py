import json
import os
import random
import re
import string
import threading
import time

import requests

# ----------------------------------------------------------------------
# Multi-Provider Unlimited Free Temp-Mail Engine (Zero API Key Required)
# Verified working & accepted by livestreamrecorder.com from TR:
#   1. catchmail.io   -> https://api.catchmail.io/api/v1       (Zero-auth REST)
#   2. tempmail.plus  -> https://tempmail.plus/api/mails       (Zero-auth REST, 9 domains)
#   3. temp-mail.io   -> https://api.internal.temp-mail.io/api/v3 (REST v3, 7+ domains)
#   4. mail.tm        -> https://api.mail.tm                   (Hydra REST + JWT)
#   5. mail.gw        -> https://api.mail.gw                   (Hydra REST + JWT backup)
# ----------------------------------------------------------------------

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/156.0.0.0 Safari/537.36"
)

WWW_BASE = "https://www.livestreamrecorder.com"

# Current verified Next.js Server Action IDs (auto-healed dynamically if site redeploys)
_ACTION_LOCK = threading.Lock()
_WWW_ACTIONS = {
    "register": "60c224039ef5fd78f3de8c0424aa7ce680178527e4",
    "register_key": "k2f5e831ed88095d77e999341dda3e0b8",
    "login": "60493bdf2431b6fe817cacdd5af70566d6e234ff53",
    "updated_at": 0.0,
}

TEMPMAIL_PLUS_DOMAINS = [
    "fexpost.com",
    "mailto.plus",
    "fexbox.org",
    "mailbox.in.ua",
    "rover.info",
    "chitthi.in",
    "fextemp.com",
    "any.pink",
    "merepost.com",
]

# Runtime health & domain blocklist tracking
_PROVIDER_COOLDOWN_UNTIL = {}  # provider_id -> unix timestamp
_BLOCKED_DOMAINS = set()
_PROVIDER_STATS = {
    "catchmail.io": {"ok": 0, "fail": 0, "url": "https://api.catchmail.io/api/v1", "desc": "Sıfır Auth · Sınırsız JSON API"},
    "tempmail.plus": {"ok": 0, "fail": 0, "url": "https://tempmail.plus/api/mails", "desc": "Sıfır Auth · 9 Farklı Domain · Sınırsız"},
    "temp-mail.io": {"ok": 0, "fail": 0, "url": "https://api.internal.temp-mail.io/api/v3", "desc": "v3 REST API · 7+ Dinamik Domain · Sınırsız"},
    "mail.tm": {"ok": 0, "fail": 0, "url": "https://api.mail.tm", "desc": "Resmi Hydra JSON/JWT API · Sınırsız"},
    "mail.gw": {"ok": 0, "fail": 0, "url": "https://api.mail.gw", "desc": "Hydra JSON/JWT Yedek API · Sınırsız"},
}


def rand_str(n=10, chars=string.ascii_lowercase + string.digits):
    return "".join(random.choice(chars) for _ in range(n))


def generate_random_password(length=12):
    alphabet = string.ascii_letters + string.digits + "!@#$%&*"
    pwd = [
        random.choice(string.ascii_lowercase),
        random.choice(string.ascii_uppercase),
        random.choice(string.digits),
        random.choice("!@#$%&*"),
    ]
    pwd += [random.choice(alphabet) for _ in range(length - 4)]
    random.shuffle(pwd)
    return "".join(pwd)


def refresh_www_action_ids():
    """Dynamically discover register & login Next.js Server Action IDs from www.livestreamrecorder.com."""
    with _ACTION_LOCK:
        # Avoid hammering if refreshed within the last 15 seconds
        if time.time() - _WWW_ACTIONS["updated_at"] < 15:
            return dict(_WWW_ACTIONS)

        headers = {"User-Agent": UA}
        scripts = []
        try:
            reg_html = requests.get(f"{WWW_BASE}/register/email-password", headers=headers, timeout=15).text
            m_id = re.search(r'name="\$ACTION_1:0"\s+value="([^"]+)"', reg_html)
            if m_id:
                parsed_val = json.loads(m_id.group(1).replace("&quot;", '"'))
                if parsed_val.get("id"):
                    _WWW_ACTIONS["register"] = parsed_val["id"]
            m_key = re.search(r'name="\$ACTION_KEY"\s+value="([^"]+)"', reg_html)
            if m_key:
                _WWW_ACTIONS["register_key"] = m_key.group(1)
            for sc in re.findall(r'src="(/_next/static/chunks/[^"]+\.js)"', reg_html):
                if sc not in scripts:
                    scripts.append(sc)
        except Exception:
            pass

        try:
            log_html = requests.get(f"{WWW_BASE}/login/email-password", headers=headers, timeout=15).text
            for sc in re.findall(r'src="(/_next/static/chunks/[^"]+\.js)"', log_html):
                if sc not in scripts:
                    scripts.append(sc)
        except Exception:
            pass

        for sc in scripts:
            try:
                js = requests.get(WWW_BASE + sc, headers=headers, timeout=10).text
                for m in re.finditer(
                    r'createServerReference\)\("([0-9a-f]{40,44})",[^,]+,[^,]+,[^,]+,"([^"]+)"\)',
                    js,
                ):
                    aid, fn_name = m.group(1), m.group(2)
                    if fn_name == "register":
                        _WWW_ACTIONS["register"] = aid
                    elif fn_name == "login":
                        _WWW_ACTIONS["login"] = aid
            except Exception:
                continue

        _WWW_ACTIONS["updated_at"] = time.time()
        return dict(_WWW_ACTIONS)


def get_www_action_ids(force_refresh=False):
    if force_refresh:
        return refresh_www_action_ids()
    with _ACTION_LOCK:
        return dict(_WWW_ACTIONS)


# ----------------------------------------------------------------------
# Individual Unlimited Temp-Mail Provider Drivers
# ----------------------------------------------------------------------
def _create_catchmail():
    if "catchmail.io" in _BLOCKED_DOMAINS:
        raise RuntimeError("catchmail.io domaini engelli")
    address = f"{rand_str(11)}@catchmail.io"
    # Quick probe to ensure API responds 200
    r = requests.get(
        "https://api.catchmail.io/api/v1/mailbox",
        params={"address": address},
        headers={"User-Agent": UA},
        timeout=8,
    )
    r.raise_for_status()
    return {
        "provider": "catchmail.io",
        "api_base": "https://api.catchmail.io/api/v1",
        "address": address,
        "mail_password": "",
        "token": "",
    }


def _poll_catchmail(mailbox):
    addr = mailbox["address"]
    r = requests.get(
        "https://api.catchmail.io/api/v1/mailbox",
        params={"address": addr},
        headers={"User-Agent": UA},
        timeout=10,
    )
    if r.status_code == 429:
        return []
    r.raise_for_status()
    msgs = r.json().get("messages") or []
    if not msgs:
        return []
    mid = msgs[0]["id"]
    rm = requests.get(
        f"https://api.catchmail.io/api/v1/message/{mid}",
        params={"mailbox": addr},
        headers={"User-Agent": UA},
        timeout=10,
    )
    rm.raise_for_status()
    data = rm.json()
    body_obj = data.get("body") if isinstance(data.get("body"), dict) else {}
    return [
        {
            "id": mid,
            "subject": data.get("subject") or msgs[0].get("subject") or "",
            "html": body_obj.get("html") or data.get("html") or "",
            "text": body_obj.get("text") or data.get("text") or json.dumps(data),
        }
    ]


def _create_tempmail_plus():
    avail = [d for d in TEMPMAIL_PLUS_DOMAINS if d not in _BLOCKED_DOMAINS]
    if not avail:
        raise RuntimeError("tempmail.plus uygun domain kalmadi")
    domain = random.choice(avail)
    address = f"{rand_str(11)}@{domain}"
    r = requests.get(
        "https://tempmail.plus/api/mails",
        params={"email": address, "limit": 5, "epin": ""},
        headers={"User-Agent": UA},
        timeout=8,
    )
    r.raise_for_status()
    return {
        "provider": "tempmail.plus",
        "api_base": "https://tempmail.plus/api/mails",
        "address": address,
        "mail_password": "",
        "token": "",
    }


def _poll_tempmail_plus(mailbox):
    addr = mailbox["address"]
    r = requests.get(
        "https://tempmail.plus/api/mails",
        params={"email": addr, "limit": 10, "epin": ""},
        headers={"User-Agent": UA},
        timeout=10,
    )
    if r.status_code == 429:
        return []
    r.raise_for_status()
    ml = r.json().get("mail_list") or []
    if not ml:
        return []
    mid = ml[0]["mail_id"]
    rm = requests.get(
        f"https://tempmail.plus/api/mails/{mid}",
        params={"email": addr, "epin": ""},
        headers={"User-Agent": UA},
        timeout=10,
    )
    rm.raise_for_status()
    data = rm.json()
    return [
        {
            "id": mid,
            "subject": data.get("subject") or ml[0].get("subject") or "",
            "html": data.get("html") or "",
            "text": data.get("text") or "",
        }
    ]


def _create_tempmail_io():
    # Fetch available domains so we skip any blocked domain cleanly
    headers = {"User-Agent": UA, "Accept": "application/json"}
    r_dom = requests.get(
        "https://api.internal.temp-mail.io/api/v3/domains",
        headers=headers,
        timeout=8,
    )
    domain = None
    if r_dom.status_code == 200:
        doms = [
            d.get("name")
            for d in (r_dom.json().get("domains") or [])
            if d.get("name") and d.get("name") not in _BLOCKED_DOMAINS
        ]
        if doms:
            domain = random.choice(doms)

    payload = {"min_name_length": 10, "max_name_length": 12}
    if domain:
        payload["domain"] = domain

    r = requests.post(
        "https://api.internal.temp-mail.io/api/v3/email/new",
        json=payload,
        headers=headers,
        timeout=10,
    )
    r.raise_for_status()
    j = r.json()
    address = j["email"]
    if address.split("@")[-1] in _BLOCKED_DOMAINS:
        raise RuntimeError(f"temp-mail.io domain engelli: {address}")
    return {
        "provider": "temp-mail.io",
        "api_base": "https://api.internal.temp-mail.io/api/v3",
        "address": address,
        "mail_password": "",
        "token": j.get("token") or "",
    }


def _poll_tempmail_io(mailbox):
    addr = mailbox["address"]
    r = requests.get(
        f"https://api.internal.temp-mail.io/api/v3/email/{addr}/messages",
        headers={"User-Agent": UA, "Accept": "application/json"},
        timeout=10,
    )
    if r.status_code == 429:
        return []
    r.raise_for_status()
    msgs = r.json()
    if not isinstance(msgs, list) or not msgs:
        return []
    m = msgs[0]
    return [
        {
            "id": m.get("id") or "",
            "subject": m.get("subject") or "",
            "html": m.get("body_html") or "",
            "text": m.get("body_text") or "",
        }
    ]


def _create_hydra_mail(provider_name, api_base):
    r = requests.get(f"{api_base}/domains", headers={"User-Agent": UA}, timeout=(4, 10))
    if r.status_code == 429:
        raise RuntimeError(f"{provider_name} rate limit (429)")
    r.raise_for_status()
    domains = [
        d["domain"]
        for d in (r.json().get("hydra:member") or [])
        if d.get("domain") and d["domain"] not in _BLOCKED_DOMAINS
    ]
    if not domains:
        raise RuntimeError(f"{provider_name} uygun domain bulunamadi")
    domain = random.choice(domains)
    address = f"{rand_str(10)}@{domain}"
    mail_password = generate_random_password(14)

    ra = requests.post(
        f"{api_base}/accounts",
        json={"address": address, "password": mail_password},
        headers={"User-Agent": UA},
        timeout=12,
    )
    ra.raise_for_status()

    rt = requests.post(
        f"{api_base}/token",
        json={"address": address, "password": mail_password},
        headers={"User-Agent": UA},
        timeout=12,
    )
    rt.raise_for_status()
    return {
        "provider": provider_name,
        "api_base": api_base,
        "address": address,
        "mail_password": mail_password,
        "token": rt.json()["token"],
    }


def _poll_hydra_mail(mailbox):
    api_base = mailbox["api_base"]
    headers = {"Authorization": f"Bearer {mailbox['token']}", "User-Agent": UA}
    r = requests.get(f"{api_base}/messages", headers=headers, timeout=12)
    if r.status_code == 429:
        return []
    r.raise_for_status()
    msgs = r.json().get("hydra:member") or []
    if not msgs:
        return []
    mid = msgs[0]["id"]
    rm = requests.get(f"{api_base}/messages/{mid}", headers=headers, timeout=12)
    rm.raise_for_status()
    data = rm.json()
    html = data.get("html") or []
    return [
        {
            "id": mid,
            "subject": data.get("subject") or "",
            "html": " ".join(html) if isinstance(html, list) else str(html),
            "text": data.get("text") or "",
        }
    ]


PROVIDER_DRIVERS = [
    ("temp-mail.io", _create_tempmail_io, _poll_tempmail_io),
    ("tempmail.plus", _create_tempmail_plus, _poll_tempmail_plus),
    ("catchmail.io", _create_catchmail, _poll_catchmail),
    ("mail.tm", lambda: _create_hydra_mail("mail.tm", "https://api.mail.tm"), _poll_hydra_mail),
    ("mail.gw", lambda: _create_hydra_mail("mail.gw", "https://api.mail.gw"), _poll_hydra_mail),
]


def get_providers_summary():
    """Return live status of all configured unlimited temp-mail APIs."""
    now = time.time()
    out = []
    for name, _, _ in PROVIDER_DRIVERS:
        st = _PROVIDER_STATS.get(name, {})
        cd_until = _PROVIDER_COOLDOWN_UNTIL.get(name, 0)
        cooling = cd_until > now
        out.append(
            {
                "name": name,
                "url": st.get("url", ""),
                "desc": st.get("desc", ""),
                "ok": st.get("ok", 0),
                "fail": st.get("fail", 0),
                "status": "cooldown" if cooling else "ready",
                "cooldownRemaining": max(0, int(cd_until - now)),
            }
        )
    return out


def create_temp_mailbox(preferred_provider=None, exclude_providers=None):
    """Create a disposable mailbox across 5 unlimited free temp-mail APIs with smart rotation & failover."""
    exclude = set(exclude_providers or [])
    now = time.time()

    drivers = list(PROVIDER_DRIVERS)
    # Shuffle top fast providers so load is spread evenly across APIs and domains
    fast_pool = [d for d in drivers if d[0] != "mail.gw"]
    slow_pool = [d for d in drivers if d[0] == "mail.gw"]
    random.shuffle(fast_pool)
    ordered = fast_pool + slow_pool

    if preferred_provider:
        ordered.sort(key=lambda x: 0 if x[0] == preferred_provider else 1)

    last_err = None
    for pass_idx in range(2):
        for name, creator, poller in ordered:
            if name in exclude:
                continue
            if pass_idx == 0 and _PROVIDER_COOLDOWN_UNTIL.get(name, 0) > now:
                continue
            try:
                mb = creator()
                mb["_poller"] = poller
                return mb
            except Exception as e:
                last_err = e
                _PROVIDER_STATS[name]["fail"] = _PROVIDER_STATS[name].get("fail", 0) + 1
                # Put unreachable API on a short cooldown (120s for connection refused, 20s otherwise)
                cd = 180 if "Connection" in type(e).__name__ else 20
                _PROVIDER_COOLDOWN_UNTIL[name] = time.time() + cd
                continue

    raise RuntimeError(f"Hicbir temp-mail API uzerinden kutu acilamadi: {last_err}")


def wait_for_mailbox_message(mailbox, timeout=45, poll_interval=1.8):
    """Poll the given mailbox using its provider driver until a message arrives."""
    poller = mailbox.get("_poller")
    if poller is None:
        prov = mailbox.get("provider")
        for n, _, p in PROVIDER_DRIVERS:
            if n == prov:
                poller = p
                break
    if poller is None:
        raise RuntimeError(f"Bilinmeyen temp-mail saglayicisi: {mailbox.get('provider')}")

    waited = 0.0
    while waited < timeout:
        try:
            msgs = poller(mailbox)
            if msgs:
                return msgs[0]
        except Exception:
            pass
        time.sleep(poll_interval)
        waited += poll_interval
    raise TimeoutError(f"Dogrulama maili {timeout}sn icinde gelmedi ({mailbox.get('provider')})")


def extract_verification_link(msg):
    html = msg.get("html") or ""
    if isinstance(html, list):
        html = " ".join(html)
    body = f"{html} {msg.get('text') or ''}"
    urls = re.findall(r"https?://[^\s\"'<>\\)]+", body)
    if not urls:
        raise ValueError("Mail icinde dogrulama linki bulunamadi")
    for u in urls:
        clean = u.replace("&amp;", "&").rstrip(".,;)")
        if re.search(r"verif|confirm|activate|token", clean, re.I):
            return clean
    return urls[0].replace("&amp;", "&").rstrip(".,;)")


def http_login_and_save_session(
    email, password, session_file="session.json", save_to_disk=True
):
    """Log in via Next.js Server Action HTTP POST and save cookies to session.json.
    Automatically refreshes Next.js login action ID if the site redeployed.
    """
    last_text = ""
    for attempt in range(2):
        acts = get_www_action_ids(force_refresh=(attempt > 0))
        login_action_id = acts["login"]

        s = requests.Session()
        files = {
            "_1_$ACTION_REF_1": (None, ""),
            "_1_$ACTION_1:0": (None, json.dumps({"id": login_action_id, "bound": "$@1"})),
            "_1_$ACTION_1:1": (None, "[null]"),
            "_1_email": (None, email),
            "_1_password": (None, password),
            "0": (None, '[null,"$K1"]'),
        }
        headers = {
            "accept": "text/x-component",
            "next-action": login_action_id,
            "origin": WWW_BASE,
            "referer": f"{WWW_BASE}/login/email-password",
            "user-agent": UA,
        }
        r = s.post(
            f"{WWW_BASE}/login/email-password",
            files=files,
            headers=headers,
            timeout=25,
        )
        last_text = r.text[:250]

        if r.status_code == 404 or r.headers.get("x-nextjs-action-not-found"):
            continue

        cookies_list = []
        for c in s.cookies:
            cookies_list.append(
                {
                    "name": c.name,
                    "value": c.value,
                    "domain": c.domain or ".livestreamrecorder.com",
                    "path": c.path or "/",
                }
            )

        if any(c["name"] == "strapi_jwt2" for c in cookies_list):
            state = {"cookies": cookies_list, "origins": []}
            if save_to_disk and session_file:
                with open(session_file, "w", encoding="utf-8") as f:
                    json.dump(state, f, indent=2)
                print("Session saved to", session_file)
            return state

    raise RuntimeError(f"Giris yapilamadi (JWT cerezi donmedi). Yanit: {last_text}")


def register(save_session=True, save_to_disk=True, preferred_provider=None):
    """Register + verify + login a fresh account using multi-provider temp-mail failover."""
    tried_providers = []
    last_err = None

    for reg_attempt in range(6):
        try:
            mb = create_temp_mailbox(
                preferred_provider=preferred_provider if reg_attempt == 0 else None,
                exclude_providers=tried_providers if len(tried_providers) < 4 else None,
            )
        except Exception as e:
            last_err = e
            break

        provider_name = mb["provider"]
        email = mb["address"]
        domain = email.split("@")[-1]
        username = rand_str(8, string.ascii_lowercase) + rand_str(3, string.digits)
        password = generate_random_password(12)

        print(f"[TempMail:{provider_name}] Email: {email} | User: {username}")

        # Submit Next.js registration form (with automatic Action ID refresh on 404)
        reg_ok = False
        resp_text = ""
        for act_try in range(2):
            acts = get_www_action_ids(force_refresh=(act_try > 0))
            reg_id = acts["register"]
            reg_key = acts["register_key"]

            files = {
                "_1_$ACTION_REF_1": (None, ""),
                "_1_$ACTION_1:0": (None, json.dumps({"id": reg_id, "bound": "$@1"})),
                "_1_$ACTION_1:1": (None, "[null]"),
                "_1_$ACTION_KEY": (None, reg_key),
                "_1_username": (None, username),
                "_1_email": (None, email),
                "_1_password": (None, password),
                "0": (None, '[null,"$K1"]'),
            }
            headers = {
                "accept": "text/x-component",
                "accept-language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
                "next-action": reg_id,
                "origin": WWW_BASE,
                "referer": f"{WWW_BASE}/register/email-password",
                "user-agent": UA,
            }
            resp = requests.post(
                f"{WWW_BASE}/register/email-password",
                files=files,
                headers=headers,
                timeout=25,
            )
            resp_text = resp.text
            if resp.status_code == 404 or resp.headers.get("x-nextjs-action-not-found"):
                continue
            if '"success":true' in resp_text:
                reg_ok = True
            break

        if not reg_ok:
            if "disposable" in resp_text.lower() or "temporary" in resp_text.lower() or "not allowed" in resp_text.lower():
                print(f"[TempMail] Domain engellendi ({domain}), baska API/domain'e geciliyor...")
                _BLOCKED_DOMAINS.add(domain)
                _PROVIDER_STATS[provider_name]["fail"] = _PROVIDER_STATS[provider_name].get("fail", 0) + 1
                continue
            last_err = RuntimeError(f"Kayit yaniti basarisiz ({provider_name}): {resp_text[:180]}")
            tried_providers.append(provider_name)
            continue

        # Poll for verification email (fast ~3.5s on catchmail / tempmail.plus / temp-mail.io)
        try:
            msg = wait_for_mailbox_message(mb, timeout=42, poll_interval=1.6)
            link = extract_verification_link(msg)
            v = requests.get(link, headers={"user-agent": UA}, timeout=25)
            print(f"[TempMail:{provider_name}] Dogrulandi ({v.status_code}): {email}")
            _PROVIDER_STATS[provider_name]["ok"] = _PROVIDER_STATS[provider_name].get("ok", 0) + 1
        except Exception as e:
            print(f"[TempMail:{provider_name}] Mail bekleme hatasi ({e}), diger API deneniyor...")
            _PROVIDER_STATS[provider_name]["fail"] = _PROVIDER_STATS[provider_name].get("fail", 0) + 1
            tried_providers.append(provider_name)
            last_err = e
            continue

        account = {
            "email": email,
            "username": username,
            "password": password,
            "mail_provider": provider_name,
            "mail_api": mb["api_base"],
        }
        if save_to_disk:
            data_dir = os.environ.get("SESTOMPE_DATA_DIR") or os.path.dirname(os.path.abspath(__file__))
            os.makedirs(data_dir, exist_ok=True)
            with open(os.path.join(data_dir, "account.json"), "w", encoding="utf-8") as f:
                json.dump(account, f, indent=2)
            print("Saved account.json")

        if save_session:
            data_dir = os.environ.get("SESTOMPE_DATA_DIR") or os.path.dirname(os.path.abspath(__file__))
            session_state = http_login_and_save_session(
                email, password, session_file=os.path.join(data_dir, "session.json"), save_to_disk=save_to_disk
            )
            account["_session_state"] = session_state

        return account

    raise RuntimeError(f"Yeni temp-mail hesabi olusturulamadi: {last_err}")


if __name__ == "__main__":
    register(save_session=True, save_to_disk=True)
