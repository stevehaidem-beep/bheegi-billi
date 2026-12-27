"""smvmail temporary email client (drop-in replacement for the old mail.tm client).

Public API used: https://api.smvmail.com/email?email=...&page=1
No account / token required — any address @smvmail.com can be polled.
Note: smvmail retains messages for only ~5 minutes.
"""
import random
import re
import string
import threading
import time

import requests

BASE_URL = "https://api.smvmail.com/email"
DOMAIN = "smvmail.com"
FIXED_PASSWORD = "prime100"  # kept for interface compatibility (unused by smvmail)

# Prefer codes that appear near "verification / security code" labels
_LABELED_CODE_RES = [
    re.compile(r"(?:安全代码|验证码|security\s*code|verification\s*code)[^\d]{0,48}(\d{4,8})", re.I),
    re.compile(r"(?:输入|enter)[^\d]{0,20}(?:代码|code)[^\d]{0,20}(\d{4,8})", re.I),
    re.compile(r"(?:code|代码)\s*[：:]\s*(\d{4,8})", re.I),
    re.compile(r"(?:otp|pin)[^\d]{0,20}(\d{4,8})", re.I),
]

class MailTmClient:
    """Thread-safe smvmail client with the same public interface as the old mail.tm client.

    Each instance owns its own address. No real token is required by smvmail;
    we still expose .token for session reuse compatibility.
    """

    def __init__(self, timeout=30):
        self.timeout = timeout
        self._lock = threading.Lock()
        self.address = None
        self.token = None
        self.password = FIXED_PASSWORD
        self._session = requests.Session()
        self._session.headers.update({"User-Agent": "OutlookRegister/2.0"})

    def _unique_name(self, length=10):
        return "".join(random.choices(string.ascii_lowercase + string.digits, k=length))

    def create_address(self, name=None, domain=None):
        """Create (generate) a new smvmail address. Returns (address, token).

        domain is ignored (always smvmail.com). token is a dummy value kept
        so existing session-save / restore code continues to work.
        """
        domain = DOMAIN
        for attempt in range(6):
            local = name or self._unique_name()
            address = f"{local}@{domain}"
            try:
                # Smoke-test the inbox endpoint so we fail early if the service is down
                resp = self._session.get(
                    BASE_URL,
                    params={"email": address, "page": 1},
                    timeout=self.timeout,
                )
                if resp.status_code == 429:
                    wait = min(2 ** attempt, 15) + random.uniform(0.3, 1.0)
                    time.sleep(wait)
                    name = None
                    continue
                resp.raise_for_status()
                data = resp.json()
                if not data.get("status", True) and data.get("status") is not True:
                    # Some responses may use status:false
                    name = None
                    time.sleep(0.5)
                    continue
                break
            except requests.exceptions.RequestException:
                name = None
                time.sleep(1.0 + attempt)
                continue
        else:
            raise RuntimeError("smvmail: create_address failed after retries")

        # Dummy token — smvmail does not need auth; kept for session compatibility
        token = f"smv-{local}-{int(time.time())}"

        with self._lock:
            self.address = address
            self.token = token

        return self.address, self.token

    def list_mails(self, page=1):
        """List messages in the inbox. Returns a list of message dicts."""
        if not self.address:
            raise RuntimeError("smvmail: create_address first")
        resp = self._session.get(
            BASE_URL,
            params={"email": self.address, "page": page},
            timeout=self.timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        docs = data.get("data", {}).get("docs", []) or []
        # Normalize to something close to mail.tm shape for callers that peek at fields
        normalized = []
        for i, doc in enumerate(docs):
            if not isinstance(doc, dict):
                continue
            mid = doc.get("id") or doc.get("_id") or doc.get("messageId") or f"smv-{i}-{hash(str(doc)) & 0xFFFFFFFF}"
            normalized.append({
                "id": mid,
                "subject": doc.get("subject") or "",
                "text": doc.get("text") or doc.get("body") or doc.get("plain") or "",
                "html": doc.get("html") or doc.get("bodyHtml") or "",
                "intro": doc.get("intro") or doc.get("preview") or "",
                "from": doc.get("from") or doc.get("sender") or {},
                "raw": doc,
            })
        return normalized

    def get_message(self, message_id):
        """Return full message content. smvmail list already returns body, so re-fetch list."""
        mails = self.list_mails()
        for m in mails:
            if str(m.get("id")) == str(message_id):
                return m
        # Fallback: return empty shell
        return {"id": message_id, "subject": "", "text": "", "html": ""}

    @staticmethod
    def extract_code_from_text(text, exclude_substrings=None):
        if not text:
            return None
        text = str(text)
        exclude = [str(x) for x in (exclude_substrings or []) if x]

        def _ok(code):
            if not code or not code.isdigit():
                return False
            if len(code) < 4 or len(code) > 8:
                return False
            for ex in exclude:
                if code in ex.replace("@", ""):
                    return False
            return True

        for rx in _LABELED_CODE_RES:
            m = rx.search(text)
            if m and _ok(m.group(1)):
                return m.group(1)
        # Prefer 6-digit (most common for Microsoft)
        for m in re.finditer(r"(?<!\d)(\d{6})(?!\d)", text):
            if _ok(m.group(1)):
                return m.group(1)
        for m in re.finditer(r"(?<!\d)(\d{4,8})(?!\d)", text):
            if _ok(m.group(1)):
                return m.group(1)
        return None

    def _mail_blob(self, mail):
        if not isinstance(mail, dict):
            return str(mail)
        parts = []
        for k in ("subject", "text", "html", "intro", "body", "preview"):
            v = mail.get(k)
            if v:
                parts.append(str(v))
        # Also dig into nested "raw" if present
        raw = mail.get("raw")
        if isinstance(raw, dict):
            for k in ("subject", "text", "html", "body", "plain"):
                v = raw.get(k)
                if v:
                    parts.append(str(v))
        return "\n".join(parts)

    def wait_for_code(self, timeout_sec=120, poll_sec=3, after_ts=None, log=None):
        """Poll inbox until a verification code is found."""
        if not self.address:
            raise RuntimeError("smvmail: create_address first")

        deadline = time.time() + timeout_sec
        seen = set()
        while time.time() < deadline:
            try:
                mails = self.list_mails()
            except Exception as exc:
                if log:
                    log("temp_mail", f"list_mails failed: {exc}", "WARN")
                time.sleep(poll_sec)
                continue

            for mail in mails or []:
                mid = mail.get("id") if isinstance(mail, dict) else id(mail)
                if mid in seen:
                    continue
                seen.add(mid)

                blob = self._mail_blob(mail)
                try:
                    full = self.get_message(mid)
                    blob = self._mail_blob(full) or blob
                except Exception:
                    pass

                code = self.extract_code_from_text(
                    blob,
                    exclude_substrings=[self.address, (self.address or "").split("@")[0]],
                )
                if code:
                    if log:
                        log("temp_mail", f"got code={code} addr={self.address}", "OK")
                    return code
            time.sleep(poll_sec)

        if log:
            log("temp_mail", f"timeout waiting for code addr={self.address}", "FAIL")
        return None


def client_from_config(cfg=None):
    """Compatibility wrapper used by recovery_bind.py."""
    return MailTmClient()
