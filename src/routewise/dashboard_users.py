"""Dashboard operator accounts: e-mail + password, stored hashed in a 0600 file.

The dashboard no longer accepts the proxy bearer token as a sign-in. API
clients (Hermes, OpenCode, the /routewise status plugin) still authenticate
with ``Authorization: Bearer <routewise-token>``; people use these accounts.

Storage: ``<state_dir>/dashboard-users.json``::

    {"users": {"ops@example.com": {"hash": "pbkdf2_sha256$<iter>$<salt>$<digest>",
                                   "must_change_password": false,
                                   "created_at": 1796000000, "password_changed_at": ...}}}

First start with no file seeds a single account from
``ROUTEWISE_DASHBOARD_EMAIL`` / ``ROUTEWISE_DASHBOARD_PASSWORD``. The
seeded password is flagged ``must_change_password`` so the UI keeps asking
for a new one until it is changed.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import tempfile
import threading
import time
from pathlib import Path

from . import paths

ALGORITHM = "pbkdf2_sha256"
ITERATIONS = 310_000
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 256
MAX_USERS = 20
DEFAULT_EMAIL = "admin@routewise.local"
DEFAULT_PASSWORD = "routewise"
EMAIL_RE = re.compile(r"[^@\s]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}")

_LOCK = threading.RLock()


def users_file() -> Path:
    return paths.state_dir() / "dashboard-users.json"


def normalize_email(email) -> str:
    return str(email or "").strip().lower()


def valid_email(email: str) -> bool:
    return bool(EMAIL_RE.fullmatch(email))


def hash_password(password: str, *, iterations: int = ITERATIONS, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    enc = lambda b: base64.b64encode(b).decode("ascii")  # noqa: E731
    return f"{ALGORITHM}${iterations}${enc(salt)}${enc(digest)}"


def check_password(password: str, encoded: str) -> bool:
    try:
        algorithm, iterations, salt, digest = encoded.split("$")
        if algorithm != ALGORITHM:
            return False
        expected = base64.b64decode(digest)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), base64.b64decode(salt), int(iterations))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


# A fixed hash used to spend the same time on unknown e-mails as on known ones.
_DUMMY_HASH = hash_password("routewise-timing-equaliser", iterations=ITERATIONS, salt=b"\0" * 16)


def _write(data: dict) -> None:
    path = users_file()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(prefix="." + path.name, dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def _read() -> dict:
    try:
        data = json.loads(users_file().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        # A corrupt file must never silently re-seed the default password.
        raise RuntimeError("dashboard users file is unreadable: %s" % type(exc).__name__) from exc
    users = data.get("users") if isinstance(data, dict) else None
    return users if isinstance(users, dict) else {}


def ensure_seeded() -> None:
    """Create the first account when no users file exists yet."""
    with _LOCK:
        if users_file().exists():
            return
        email = normalize_email(paths.env("ROUTEWISE_DASHBOARD_EMAIL") or DEFAULT_EMAIL)
        password = paths.env("ROUTEWISE_DASHBOARD_PASSWORD") or DEFAULT_PASSWORD
        if not valid_email(email):
            raise RuntimeError("ROUTEWISE_DASHBOARD_EMAIL is not a valid e-mail address")
        now = int(time.time())
        _write({"users": {email: {"hash": hash_password(password), "must_change_password": True,
                                  "created_at": now, "password_changed_at": None}}})


def load() -> dict:
    ensure_seeded()
    with _LOCK:
        return _read()


def authenticate(email, password) -> str | None:
    """Return the normalised e-mail on success, ``None`` otherwise (constant-ish time)."""
    email = normalize_email(email)
    if not isinstance(password, str) or not password or len(password) > MAX_PASSWORD_LENGTH:
        return None
    user = load().get(email)
    if not user:
        check_password(password, _DUMMY_HASH)
        return None
    return email if check_password(password, user.get("hash", "")) else None


def public_view(email: str) -> dict | None:
    user = load().get(email)
    if not user:
        return None
    return {"email": email, "must_change_password": bool(user.get("must_change_password")),
            "created_at": user.get("created_at"), "password_changed_at": user.get("password_changed_at")}


def list_users() -> list:
    return [v for v in (public_view(email) for email in sorted(load())) if v]


def validate_password(password, *, email: str = "") -> None:
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError("Password must be at least %d characters" % MIN_PASSWORD_LENGTH)
    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError("Password is too long")
    if email and password.strip().lower() == email:
        raise ValueError("Password must differ from the e-mail address")


def change_password(email: str, current: str, new: str) -> None:
    with _LOCK:
        users = load()
        user = users.get(email)
        if not user or not check_password(str(current or ""), user.get("hash", "")):
            raise PermissionError("Current password is incorrect")
        validate_password(new, email=email)
        if check_password(new, user["hash"]):
            raise ValueError("New password must differ from the current one")
        user.update(hash=hash_password(new), must_change_password=False, password_changed_at=int(time.time()))
        _write({"users": users})


def add_user(email, password):
    email = normalize_email(email)
    if not valid_email(email):
        raise ValueError("Enter a valid e-mail address")
    validate_password(password, email=email)
    with _LOCK:
        users = load()
        if email in users:
            raise ValueError("An account with this e-mail already exists")
        if len(users) >= MAX_USERS:
            raise ValueError("At most %d accounts are allowed" % MAX_USERS)
        users[email] = {"hash": hash_password(password), "must_change_password": True,
                        "created_at": int(time.time()), "password_changed_at": None}
        _write({"users": users})
    return public_view(email)


def reset_password(email, password):
    """Operator-set password for another account; that user must change it on next sign-in."""
    email = normalize_email(email)
    validate_password(password, email=email)
    with _LOCK:
        users = load()
        if email not in users:
            raise ValueError("No such account")
        users[email].update(hash=hash_password(password), must_change_password=True,
                            password_changed_at=int(time.time()))
        _write({"users": users})
    return public_view(email)


def remove_user(email, *, acting: str) -> None:
    email = normalize_email(email)
    with _LOCK:
        users = load()
        if email not in users:
            raise ValueError("No such account")
        if email == acting:
            raise ValueError("You cannot remove the account you are signed in with")
        if len(users) <= 1:
            raise ValueError("At least one account must remain")
        del users[email]
        _write({"users": users})


class LoginThrottle:
    """Failed sign-ins: at most ``limit`` per e-mail and ``global_limit`` overall per window."""

    def __init__(self, limit=5, global_limit=30, window=300):
        self.limit, self.global_limit, self.window = limit, global_limit, window
        self.failures: dict[str, list[float]] = {}
        self.lock = threading.Lock()

    def _recent(self, key, now):
        kept = [t for t in self.failures.get(key, []) if now - t < self.window]
        if kept:
            self.failures[key] = kept
        else:
            self.failures.pop(key, None)
        return kept

    def blocked(self, email: str, now: float | None = None) -> bool:
        now = now or time.time()
        with self.lock:
            return (len(self._recent(email, now)) >= self.limit
                    or len(self._recent("*", now)) >= self.global_limit)

    def fail(self, email: str, now: float | None = None) -> None:
        now = now or time.time()
        with self.lock:
            for key in (email, "*"):
                self.failures.setdefault(key, []).append(now)

    def succeed(self, email: str) -> None:
        with self.lock:
            self.failures.pop(email, None)


def cli(argv=None) -> int:
    """``routewise dashboard-user`` — list accounts or set a password from a terminal."""
    import argparse
    import getpass
    import sys
    parser = argparse.ArgumentParser(prog="routewise dashboard-user", description="Manage dashboard accounts")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    setp = sub.add_parser("set-password", help="create the account if missing, then set its password")
    setp.add_argument("email")
    setp.add_argument("--password-stdin", action="store_true", help="read the password from stdin")
    setp.add_argument("--keep-change-flag", action="store_true",
                      help="leave must_change_password set so the UI asks for a new password")
    args = parser.parse_args(argv)
    if args.cmd == "list":
        for user in list_users():
            print(user["email"], "(must change password)" if user["must_change_password"] else "")
        return 0
    email = normalize_email(args.email)
    password = sys.stdin.readline().rstrip("\n") if args.password_stdin else getpass.getpass("New password: ")
    validate_password(password, email=email)
    with _LOCK:
        users = load() if users_file().exists() else {}
        if not valid_email(email):
            raise SystemExit("invalid e-mail")
        now = int(time.time())
        entry: dict = users.get(email) or {"created_at": now}
        entry.update(hash=hash_password(password), must_change_password=bool(args.keep_change_flag),
                     password_changed_at=now)
        users[email] = entry
        _write({"users": users})
    print("password set for", email)
    return 0
