"""Read-only Routewise usage report for the /routewise command.

Talks only to the Routewise server (``/api/usage``, ``/api/limits`` and, for
``/routewise good|bad``, ``/api/feedback``); no model call, no prompt data. The
only write is the explicit verdict on the last delivered answer. Missing data is reported as
unavailable/unknown, never as zero usage.

Configuration (first match wins):
  base URL  ROUTEWISE_STATUS_URL env, else ``base_url`` in $HERMES_HOME/routewise-status.json
  token     ROUTEWISE_REMOTE_API_KEY / ROUTEWISE_API_KEY env, else the same keys in $HERMES_HOME/.env
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

TIMEOUT = 8
HELP = ("/routewise (son 24s) · /routewise 7d · /routewise 12h · /routewise models "
        "(en çok kullanılan 8 model) · /routewise limits · /routewise good|bad "
        "(son yanıtı değerlendir) · /routewise help")
FEEDBACK_ARGS = {"good": "good", "iyi": "good", "+": "good", "bad": "bad", "kötü": "bad", "kotu": "bad", "-": "bad"}


def _home() -> Path:
    return Path(os.environ.get("HERMES_HOME", str(Path.home() / ".hermes")))


def _env_file_value(name):
    try:
        for line in (_home() / ".env").read_text().splitlines():
            if line.startswith(name + "="):
                return line.split("=", 1)[1].strip().strip("\"'")
    except OSError:
        pass
    return ""


def settings():
    url = os.environ.get("ROUTEWISE_STATUS_URL", "").strip()
    if not url:
        try:
            url = str(json.loads((_home() / "routewise-status.json").read_text()).get("base_url", "")).strip()
        except (OSError, ValueError, AttributeError):
            url = ""
    token = ""
    for name in ("ROUTEWISE_REMOTE_API_KEY", "ROUTEWISE_API_KEY"):
        token = os.environ.get(name, "").strip() or _env_file_value(name)
        if token:
            break
    url = url.rstrip("/")
    if url.endswith("/v1"):
        url = url[:-3]
    return url, token


def _get(url, token, path, opener=urllib.request.urlopen):
    req = urllib.request.Request(url + path, headers={"Authorization": "Bearer " + token,
                                                      "User-Agent": "routewise-status/1.0"})
    with opener(req, timeout=TIMEOUT) as response:
        return json.load(response)


def _post(url, token, path, payload, opener=urllib.request.urlopen):
    req = urllib.request.Request(url + path, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Authorization": "Bearer " + token, "Content-Type": "application/json",
                                          "User-Agent": "routewise-status/1.0"})
    with opener(req, timeout=TIMEOUT) as response:
        return json.load(response)


def feedback(verdict, url, token, opener=urllib.request.urlopen, session=""):
    payload = {"verdict": verdict}
    if session:
        payload["session"] = session
    try:
        result = _post(url, token, "/api/feedback", payload, opener)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return "Değerlendirilecek bir yanıt bulunamadı (Routewise henüz yanıt teslim etmedi)."
        return f"Routewise sunucusu hata döndürdü (HTTP {exc.code})."
    except (OSError, ValueError):
        return "Routewise sunucusuna ulaşılamadı."
    word = "olumlu" if verdict == "good" else "olumsuz"
    return f"Kaydedildi: {result.get('provider', '?')}/{result.get('model', '?')} yanıtı {word} işaretlendi."


def _tok(n):
    n = int(n or 0)
    return f"{n/1e6:.1f}M" if n >= 1e6 else f"{n/1e3:.1f}k" if n >= 1e3 else str(n)


def _window(arg):
    if arg.endswith("d") and arg[:-1].isdigit():
        return int(arg[:-1]) * 24
    if arg.endswith("h") and arg[:-1].isdigit():
        return int(arg[:-1])
    return 24


def _when(value):
    """Epoch seconds or ISO-8601 -> 'dd.mm HH:MM' (local), else None."""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return time.strftime("%d.%m %H:%M", time.localtime(value))
    if isinstance(value, str) and value:
        try:
            from datetime import datetime
            return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone().strftime("%d.%m %H:%M")
        except ValueError:
            return None
    return None


def _age(ts):
    minutes = max(0, int((time.time() - ts) // 60))
    return f"{minutes}dk" if minutes < 120 else f"{minutes // 60}s"


def _limits_lines(limits):
    out = []
    if not isinstance(limits, dict) or not limits:
        return ["Kota: bilinmiyor (sunucu limit verisi döndürmedi)"]
    for provider, windows in sorted(limits.items()):
        windows = windows.get("windows") if isinstance(windows, dict) else windows
        parts, observed = [], None
        for w in windows or []:
            pct = w.get("used_percent")
            spend = w.get("spend_usd")
            if isinstance(spend, dict):
                bits = [f"{name} ${float(spend[key]):.2f}" for key, name in (("day", "bugün"), ("week", "hafta"), ("month", "ay"))
                        if isinstance(spend.get(key), (int, float))]
                if bits:
                    parts.append("harcama " + ", ".join(bits))
                continue
            if isinstance(pct, (int, float)) and not isinstance(pct, bool):
                text = f"{w.get('label', '?')} %{pct:.0f}"
                if isinstance(w.get("balance_usd"), (int, float)):
                    text += f" — ${float(w['balance_usd']):.2f} kaldı"
                    if isinstance(w.get("total_usd"), (int, float)):
                        text += f" / ${float(w['total_usd']):.2f}"
                if w.get("detail"):
                    text += f" ({w['detail']})"
                reset = _when(w.get("reset_at"))
                parts.append(text + (f" (sıfırlanma {reset})" if reset else ""))
                observed = w.get("observed_at") or observed
        line = f"• {provider}: " + (", ".join(parts) if parts else "bilinmiyor")
        if observed:
            line += f" · son ölçüm {_age(observed)} önce"
        out.append(line)
    return out


def build(arg: str = "", opener=urllib.request.urlopen) -> str:
    arg = (arg or "").strip().lower()
    if arg in ("help", "-h", "--help", "yardım"):
        return HELP
    url, token = settings()
    if not url or not token:
        return ("Routewise ayarı eksik: ROUTEWISE_STATUS_URL (veya $HERMES_HOME/routewise-status.json) "
                "ve ROUTEWISE_REMOTE_API_KEY gerekli.")
    if arg in FEEDBACK_ARGS:
        return feedback(FEEDBACK_ARGS[arg], url, token, opener)
    try:
        # "models"/"limits" (older spellings "modeller"/"limitler" still accepted)
        if arg.startswith("limit"):
            return "\n".join(["Routewise — kota pencereleri"] + _limits_lines(_get(url, token, "/api/limits", opener)))
        hours = _window(arg)
        by = "model" if arg.startswith("model") else "provider"
        usage = _get(url, token, f"/api/usage?hours={hours}&by={by}", opener)
        limits = None if by == "model" else _get(url, token, "/api/limits", opener)
    except urllib.error.HTTPError as exc:
        return f"Routewise sunucusu hata döndürdü (HTTP {exc.code})."
    except (OSError, ValueError):
        return "Routewise sunucusuna ulaşılamadı."
    if not usage.get("available"):
        return "Routewise ledger bulunamadı (sunucuda henüz kayıt yok)."
    hours = usage.get("hours", 24)
    label = f"{hours // 24}g" if hours % 24 == 0 else f"{hours}s"
    out = [f"Routewise — son {label}" + (" · models" if by == "model" else "")]
    last = usage.get("last_success")
    if last:
        out.append("Son tamamlanan: %s / %s (%s)" % (last["provider"], last["model"],
                                                    time.strftime("%d.%m %H:%M", time.localtime(last["ts"]))))
    out.append(f"Routing kararı: {usage.get('decisions', 0)}")
    rows = usage.get("rows") or []
    if not rows:
        out.append("Bu aralıkta inference kaydı yok.")
    for r in rows:
        name = f"{r['provider']}/{r['model']}" if r.get("model") else r["provider"]
        cost = f" · ${r['cost_usd']:.4f}" if r.get("cost_usd") else ""
        out.append(f"• {name}: {r['calls']} çağrı ({r['ok']} ok, {r['errors']} hata) · "
                   f"{_tok(r['input_tokens'])} in / {_tok(r['output_tokens'])} out{cost}")
    if limits is not None:
        out.append("Kota:")
        out.extend("  " + line for line in _limits_lines(limits))
    out.append("Not: yalnız Routewise ledger kayıtları; sağlanmayan kota 'bilinmiyor' gösterilir.")
    return "\n".join(out)
