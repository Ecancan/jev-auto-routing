"""Headless subscription sign-in started from the dashboard.

The router host has no browser, so each supported CLI runs its device-code
flow in the background; the dashboard shows the verification URL and the
one-time code (a device code is not a credential) and polls until the CLI
exits. Nothing secret is read or returned: only the URL, the short code and
whether the CLI now reports itself as signed in.

``codex login --device-auth`` deletes ``~/.codex/auth.json`` as soon as it
starts, so the previous file is copied aside first and put back if the new
sign-in does not complete.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import paths

URL_RE = re.compile(r"https://[^\s\"'<>]+")
CODE_RE = re.compile(r"\b[A-Z0-9]{4}-[A-Z0-9]{4,5}\b")
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
TIMEOUT_SECONDS = 15 * 60

PROVIDERS = {
    "openai-codex": {"label": "ChatGPT / Codex", "binary": "codex", "args": ["login", "--device-auth"],
                     "credential_file": Path(".codex") / "auth.json"},
    "opencode-go": {"label": "OpenCode Go", "binary": "opencode-console", "args": ["login"],
                    "credential_file": None},
}

_LOCK = threading.Lock()
_JOBS: dict[str, dict] = {}
_PROCS: dict = {}


def _executable(name):
    found = shutil.which(name)
    if found:
        return found
    for base in (paths.HOME / ".local" / "bin", Path("/usr/local/bin")):
        candidate = base / name
        if os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def available(provider) -> bool:
    spec = PROVIDERS.get(provider)
    return bool(spec and _executable(spec["binary"]))


def _parse(text):
    clean = ANSI_RE.sub("", text)
    urls = URL_RE.findall(clean)
    codes = CODE_RE.findall(clean)
    url = next((u for u in urls if "device" in u), urls[0] if urls else None)
    return url, (codes[0] if codes else None)


def _public(job):
    if not job:
        return {"state": "idle"}
    return {key: job.get(key) for key in ("state", "url", "code", "started_at", "finished_at", "message")}


def status(provider):
    with _LOCK:
        return _public(_JOBS.get(provider))


def start(provider, *, runner=None, timeout=TIMEOUT_SECONDS):
    spec = PROVIDERS.get(provider)
    if not spec:
        raise ValueError("Device sign-in is not supported for " + str(provider))
    exe = _executable(spec["binary"]) if runner is None else spec["binary"]
    if not exe:
        raise ValueError(spec["binary"] + " is not installed on the router host")
    with _LOCK:
        job = _JOBS.get(provider)
        if job and job["state"] == "waiting":
            return _public(job)
        backup = None
        cred = spec["credential_file"]
        if cred is not None:
            target = paths.HOME / cred
            if target.is_file():
                backup = target.with_name(target.name + ".routewise-bak")
                shutil.copy2(target, backup)
                os.chmod(backup, 0o600)
        job = {"state": "starting", "url": None, "code": None, "started_at": int(time.time()),
               "finished_at": None, "message": None}
        _JOBS[provider] = job
    proc = (runner or subprocess.Popen)([exe, *spec["args"]], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        stdin=subprocess.DEVNULL, text=True, bufsize=1)
    with _LOCK:
        _PROCS[provider] = proc
    ready = threading.Event()

    def pump():
        text = ""
        try:
            for line in proc.stdout or ():
                text += line
                url, code = _parse(text)
                with _LOCK:
                    if url and not job["url"]:
                        job["url"] = url
                    if code and not job["code"]:
                        job["code"] = code
                    if job["url"] and job["code"] and job["state"] == "starting":
                        job["state"] = "waiting"
                        ready.set()
        finally:
            try:
                rc = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                rc = -1
            with _LOCK:
                _PROCS.pop(provider, None)
                job["finished_at"] = int(time.time())
                if job["state"] == "cancelled":
                    pass
                elif rc == 0:
                    job["state"], job["message"] = "complete", "Signed in. Routing picks it up on the next request"
                else:
                    job["state"], job["message"] = "failed", "Sign-in did not complete"
                if backup is not None and cred is not None:
                    target = paths.HOME / cred
                    if rc != 0 and not target.exists() and backup.exists():
                        shutil.copy2(backup, target)
                        os.chmod(target, 0o600)
                        job["message"] += "; the previous sign-in was restored"
                    try:
                        backup.unlink()
                    except OSError:
                        pass
            ready.set()

    threading.Thread(target=pump, daemon=True).start()
    ready.wait(20)
    return status(provider)


def cancel(provider):
    """Stop a pending sign-in; for Codex the previous credentials are restored."""
    with _LOCK:
        job = _JOBS.get(provider)
        proc = _PROCS.get(provider)
        if job and job["state"] in ("starting", "waiting"):
            job["state"], job["message"] = "cancelled", "Sign-in cancelled"
            if proc is not None:
                try:
                    proc.kill()
                except OSError:
                    pass
        return _public(job)
