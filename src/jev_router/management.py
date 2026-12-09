"""Local authenticated management; never returns credential material."""
import copy
import hmac
import json
import math
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request

from . import paths
from .evolution import metrics as evolution_metrics_mod
from .evolution import store as evolution_store

LOCK = threading.RLock()
SESSIONS = {}
VERIFIED_KEYS = {}



def clear_cache(cls):
    cls.states.clear()
    from . import catalog
    with catalog._LOCK:
        catalog._CACHE.clear()

STORE = paths.credentials_store()


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path == STORE:
        os.chmod(path.parent, 0o700)
    fd, name = tempfile.mkstemp(prefix='.' + path.name, dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w') as f:
            json.dump(value, f, indent=2)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def stored_key():
    try:
        return json.loads(STORE.read_text()).get('openrouter', '')
    except (OSError, ValueError):
        return ''


def validate(cfg):
    if not isinstance(cfg, dict) or not isinstance(cfg.get('routes'), dict):
        raise ValueError('routes must be an object')
    if not set(cfg['routes']) >= {'subscription', 'budget', 'premium'}:
        raise ValueError('subscription, budget and premium routes are required')
    model_re = r'[A-Za-z0-9][A-Za-z0-9._:/+\-]{0,199}'
    if not isinstance(cfg.get('decision_model'), str) or not re.fullmatch(model_re, cfg['decision_model']):
        raise ValueError('invalid decision model')
    routed_providers = ('openrouter', 'openai-codex', 'anthropic', 'opencode-console', 'opencode-go', 'claude-code')

    def _is_claude(model):
        return 'claude' in model.lower()

    def _is_gpt(model):
        low = model.lower()
        bare = low.split('/', 1)[-1]
        return (bare.startswith('gpt-') or bare.startswith('gpt ')
                or '/gpt-' in low or 'chatgpt' in low)

    def _check_family(provider, model):
        # Strict family routing (user rule): Claude models ONLY via the
        # anthropic provider, GPT/ChatGPT models ONLY via openai-codex.
        # No OpenRouter or OpenCode route may carry a Claude or GPT id:
        # silently bill the wrong plan as the wrong family.
        # The Claude Code worker (provider claude-code) is the Claude family too.
        if provider not in ('anthropic', 'claude-code') and _is_claude(model):
            raise ValueError('Claude models must use anthropic: ' + model)
        if provider != 'openai-codex' and _is_gpt(model):
            raise ValueError('GPT models must use openai-codex: ' + model)
    for name, route in cfg['routes'].items():
        candidates = route if isinstance(route, list) else [route]
        if name == 'subscription' and not candidates:
            raise ValueError('subscription route needs at least one candidate')
        for candidate in candidates:
            if not isinstance(candidate, dict) or candidate.get('provider') not in routed_providers:
                raise ValueError('unsupported provider in route ' + name)
            if not isinstance(candidate.get('model'), str) or not re.fullmatch(model_re, candidate['model']):
                raise ValueError('invalid model for ' + name)
            _check_family(candidate['provider'], candidate['model'])
            if candidate['provider'] == 'openrouter' and '/' not in candidate['model']:
                raise ValueError('OpenRouter requires vendor/model')
            if 'credential' in candidate and (not isinstance(candidate['credential'], str)
                                              or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._\-]{0,99}', candidate['credential'])):
                raise ValueError('invalid credential name for ' + name)
    if 'decision_backends' in cfg:
        backends = cfg['decision_backends']
        if not isinstance(backends, list) or not backends:
            raise ValueError('decision_backends must be a non-empty list')
        for backend in backends:
            if not isinstance(backend, dict) or backend.get('provider') not in routed_providers:
                raise ValueError('unsupported provider in decision_backends')
            if not isinstance(backend.get('model'), str) or not re.fullmatch(model_re, backend['model']):
                raise ValueError('invalid model in decision_backends')
            _check_family(backend['provider'], backend['model'])
    if 'allowed_hosts' in cfg:
        hosts = cfg['allowed_hosts']
        if not isinstance(hosts, list) or len(hosts) > MAX_ALLOWED_HOSTS:
            raise ValueError('allowed_hosts must be a list of at most %d DNS names' % MAX_ALLOWED_HOSTS)
        for name in hosts:
            if not isinstance(name, str) or name != name.lower() or not HOSTNAME_RE.fullmatch(name):
                raise ValueError('allowed_hosts entries must be lowercase DNS names (no wildcard, port or IP)')
        if len(set(hosts)) != len(hosts):
            raise ValueError('allowed_hosts contains duplicates')
    for field in ('premium_enabled', 'allow_delegation', 'fallback_free_only'):
        if field in cfg and type(cfg[field]) is not bool:
            raise ValueError(field + ' must be boolean')
    if 'routing_mode' in cfg and cfg['routing_mode'] not in ('subscription_pool', 'legacy'):
        raise ValueError('routing_mode must be subscription_pool or legacy')
    for field in ('min_confidence', 'minimum_openrouter_balance_usd'):
        value = cfg.get(field, 0)
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0 or (field == 'min_confidence' and value > 1):
            raise ValueError('invalid ' + field)
    if not isinstance(cfg.get('model_selection', {}), dict):
        raise ValueError('model_selection must be object')
    for policy in cfg.get('model_selection', {}).values():
        if not isinstance(policy, dict):
            raise ValueError('invalid selection policy')
        for field, value in policy.items():
            if field == 'allow_free':
                if type(value) is not bool:
                    raise ValueError('allow_free must be boolean')
            elif field in ('minimum_context', 'max_input_usd_per_million', 'max_output_usd_per_million'):
                if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                    raise ValueError('invalid selection limit')
    return cfg


def run(args):
    executable = shutil.which(args[0])
    if not executable:
        return None
    try:
        return subprocess.run([executable, *args[1:]], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None


def status(handler):
    # Output is parsed internally; CLI text, account identifiers and tokens never leave this module.
    codex = run(['hermes', 'auth', 'status', 'openai-codex'])
    codex_ok = bool(codex and codex.returncode == 0 and re.search(r'(?im)^\s*openai-codex:? logged in\s*$', codex.stdout))
    claude_help = run(['claude', '--help'])
    claude_supports_auth = bool(claude_help and claude_help.returncode == 0 and re.search(r'(?m)^\s+auth(?:\s|$)', claude_help.stdout))
    claude = run(['claude', 'auth', 'status']) if claude_supports_auth else None
    native = None
    if claude:
        try:
            native = json.loads(claude.stdout).get('loggedIn') is True
        except (ValueError, AttributeError):
            pass
    gateway = run(['hermes', 'gateway', 'status'])
    models = run(['opencode', 'models', '--standalone'])
    import hashlib
    verified_at = VERIFIED_KEYS.get(hashlib.sha256(handler.key.encode()).hexdigest(), 0) if handler.key else 0
    verified = time.time() - verified_at < 300
    return {
        'openrouter': {'configured': bool(handler.key), 'verified': verified, 'verified_at': verified_at or None, 'state': 'key_verified' if verified else 'configured' if handler.key else 'unavailable', 'access_mode': 'api', 'routed': True, 'note': 'Use Verify to validate key; presence is not connectivity.'},
        'openai-codex': {'configured': codex_ok, 'verified': codex_ok, 'state': 'cli_verified' if codex_ok else 'unverified', 'access_mode': 'subscription', 'routed': True, 'note': 'Hermes auxiliary adapter dependency; auth status is not inference verification.'},
        'claude-subscription': {'configured': native is True, 'verified': native is True, 'state': 'cli_verified' if native else 'cli_error' if claude and claude.returncode != 0 else 'unverified' if claude else 'unavailable', 'access_mode': 'subscription', 'routed': False, 'note': ('Native CLI auth available. ' if claude_supports_auth else 'Installed CLI is missing, incompatible, or too old for auth status; update native Claude Code. ') + 'Official experimental DirectSDK exists (Hermes >=0.21.4); this router bridge is not implemented/selectable. Third-party calls may draw paid extra usage. No plugin installed or defaults changed.'},
        'hermes-gateway': {'state': 'launchd_running' if gateway and gateway.returncode == 0 and 'Gateway is supervised by launchd (PID ' in gateway.stdout else 'unverified', 'verified': bool(gateway and gateway.returncode == 0 and 'Gateway is supervised by launchd (PID ' in gateway.stdout), 'note': 'Read-only launchd process status; no restart. This is not an inference health check.'},
        'opencode': {'state': 'model_registered' if models and models.returncode == 0 and 'jev-auto/auto' in models.stdout else 'unverified', 'verified': bool(models and models.returncode == 0 and 'jev-auto/auto' in models.stdout), 'note': 'Model registration only; not a live inference check.'},
    }


def evolution_report(query):
    """Read-only aggregate first-pass acceptance metrics, grouped by actual
    provider/model/workload; see evolution/metrics.py. Returns ONLY aggregate
    rows -- no transcript, prompt, session text or per-message payload ever
    appears here. ``days`` sizes both equal-length comparison windows
    (default 7, i.e. last 7 complete days vs. the prior 7); ``min_sample``
    (default evolution.metrics.DEFAULT_MIN_SAMPLE) is echoed per row and
    suppresses delta_pp when either window's sample is below it."""
    def _int_param(name, default):
        values = query.get(name)
        if not values:
            return default
        try:
            return max(1, int(values[0]))
        except (TypeError, ValueError):
            return default

    days = _int_param('days', 7)
    min_sample = _int_param('min_sample', evolution_metrics_mod.DEFAULT_MIN_SAMPLE)
    day_seconds = 86400
    window_end = (int(time.time()) // day_seconds) * day_seconds  # last complete UTC day boundary
    window_start = window_end - days * day_seconds
    prior_window_end = window_start
    prior_window_start = prior_window_end - days * day_seconds
    rows = evolution_store.fetch_outcomes_in_window(prior_window_start)
    return {
        'rows': evolution_metrics_mod.compute_aggregate(
            rows, window_start=window_start, window_end=window_end,
            prior_window_start=prior_window_start, prior_window_end=prior_window_end,
            min_sample=min_sample,
        ),
    }


HOSTNAME_RE = re.compile(r'(?=.{1,253}\Z)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])?\Z')
MAX_ALLOWED_HOSTS = 20


def allowed_hosts(h):
    """Operator-approved DNS names (e.g. a Tailscale Services name) besides loopback."""
    hosts = getattr(h, 'cfg', {}).get('allowed_hosts', [])
    return [x for x in hosts if isinstance(x, str)]


def strict_loopback(h):
    """True only for 127.0.0.1/localhost/::1 on the router's own port."""
    from urllib.parse import urlsplit
    host = h.headers.get('Host', '')
    try:
        parsed = urlsplit('http://' + host)
        if parsed.hostname not in ('127.0.0.1', 'localhost', '::1') or parsed.port != h.server.server_port:
            return False
    except ValueError:
        return False
    origin = h.headers.get('Origin')
    return not origin or origin == 'http://' + host


def allowed_host_request(h):
    """Exact-match an allow-listed DNS name served over HTTPS:443 (Tailscale Serve).

    No wildcards, no IP literals, no other ports; Origin must match the same host.
    """
    from urllib.parse import urlsplit
    host = h.headers.get('Host', '')
    try:
        parsed = urlsplit('https://' + host)
        name, port = parsed.hostname, parsed.port
    except ValueError:
        return False
    if not name or name not in allowed_hosts(h) or port not in (None, 443):
        return False
    origin = h.headers.get('Origin')
    return not origin or origin == 'https://' + host


def local_request(h):
    return strict_loopback(h) or allowed_host_request(h)


def authorized(h):
    from http.cookies import SimpleCookie
    if not h.local_token:
        return False
    if hmac.compare_digest(h.headers.get('Authorization', ''), 'Bearer ' + h.local_token):
        return True
    try:
        cookie = SimpleCookie(h.headers.get('Cookie', ''))
        session = cookie.get('jev_session')
        return bool(session and SESSIONS.get(session.value, 0) > time.time())
    except Exception:
        return False


# Read-only usage metadata (no prompts, no secrets) may be viewed without the token; every
# management read/write stays authenticated. The loopback Host/Origin check still applies.
PUBLIC_READS = frozenset({'/api/stats'})


def get(h):
    if not local_request(h):
        h.send_json(403, {'error': {'message': 'loopback host required'}})
        return True
    parsed = urllib.parse.urlsplit(h.path)
    path = parsed.path
    if path in PUBLIC_READS:
        return False
    if not authorized(h):
        h.send_json(401, {'error': {'message': 'Sign in with local proxy token'}})
        return True
    if path == '/api/integrations/status':
        h.send_json(200, status(h)); return True
    if path == '/api/evolution':
        h.send_json(200, evolution_report(urllib.parse.parse_qs(parsed.query))); return True
    return False


def post(h, body):
    cls = type(h)
    if h.path == '/api/session':
        if not h.local_token or not hmac.compare_digest(str(body.get('token', '')), h.local_token):
            h.send_json(401, {'error': {'message': 'invalid token'}}); return True
        token = secrets.token_urlsafe(32)
        with LOCK:
            now = time.time()
            for expired in list(SESSIONS):
                if SESSIONS[expired] < now:
                    del SESSIONS[expired]
            SESSIONS[token] = now + 3600
        h.send_response(200)
        secure = '' if strict_loopback(h) else '; Secure'
        h.send_header('Set-Cookie', 'jev_session=' + token + '; HttpOnly; SameSite=Strict; Path=/; Max-Age=3600' + secure)
        h.send_header('Content-Length', '2'); h.send_header('Content-Type', 'application/json'); h.send_header('Cache-Control', 'no-store')
        h.end_headers(); h.wfile.write(b'{}'); return True
    if h.path == '/api/logout':
        from http.cookies import SimpleCookie
        cookie = SimpleCookie(h.headers.get('Cookie', ''))
        session = cookie.get('jev_session')
        if session:
            SESSIONS.pop(session.value, None)
        h.send_json(200, {'status':'signed_out'}); return True
    if h.path == '/api/config':
        allowed = {'routes','model_selection','decision_model','premium_enabled','minimum_openrouter_balance_usd','min_confidence','allow_delegation','decision_backends','allowed_hosts','fallback_free_only','routing_mode'}
        if set(body) - allowed:
            raise ValueError('unknown editable field')
        if 'allowed_hosts' in body and not strict_loopback(h):
            # The trust boundary may only be widened from the machine itself.
            h.send_json(403, {'error': {'message': 'allowed_hosts can only be changed from loopback'}}); return True
        with LOCK:
            cfg = copy.deepcopy(cls.cfg)
            for key, value in body.items():
                if key == 'routes' and isinstance(value, dict):
                    # Preserve per-route extension fields; complete required set still mandatory.
                    cfg[key] = {name: {**cfg['routes'].get(name, {}), **route} if isinstance(route, dict) else route for name, route in value.items()}
                else:
                    cfg[key] = value
            validate(cfg)
            atomic_json(cls.config_path, cfg)
            cls.cfg = cfg
            clear_cache(cls)
        h.send_json(200, {'status':'updated','config': cfg}); return True
    if h.path == '/api/integrations/openrouter':
        key = body.get('api_key')
        if body.get('remove') is True:
            with LOCK:
                atomic_json(STORE, {})
                cls.key = ''
                clear_cache(cls)
            h.send_json(200, {'status':'removed', 'note':'Runtime key disabled; external environment unchanged.'}); return True
        if not isinstance(key, str) or not re.fullmatch(r'sk-or-[A-Za-z0-9_-]{16,240}', key):
            raise ValueError('invalid OpenRouter key format')
        verify_key(key)
        with LOCK:
            atomic_json(STORE, {'openrouter':key})
            cls.key = key
            clear_cache(cls)
        h.send_json(200, {'status':'saved','verified':True}); return True
    if h.path == '/api/integrations/openrouter/verify':
        verify_key(h.key)
        h.send_json(200, {'verified':True}); return True
    if h.path in ('/api/integrations/openai-codex/connect', '/api/integrations/claude-subscription/connect'):
        args = ['hermes','auth','add','openai-codex'] if 'openai-codex' in h.path else ['claude','auth','login']
        executable = shutil.which(args[0])
        if not executable:
            raise ValueError('Required native CLI is not installed')
        if args[0] == 'claude':
            help_result = run(['claude', '--help'])
            if not help_result or help_result.returncode != 0 or not re.search(r'(?m)^\s+auth(?:\s|$)', help_result.stdout):
                raise ValueError('Native Claude CLI is incompatible or too old for auth login; update Claude Code first')
        command = shlex.join([executable, *args[1:]])
        script = 'tell application "Terminal" to do script ' + json.dumps(command)
        subprocess.run(['osascript','-e',script], check=True, capture_output=True, timeout=10)
        h.send_json(200, {'status':'login_terminal_opened','note':'Complete native login, then refresh status.'}); return True
    return False


def verify_key(key):
    if not key:
        raise ValueError('No OpenRouter key configured')
    req = urllib.request.Request('https://openrouter.ai/api/v1/key', headers={'Authorization':'Bearer '+key})
    with urllib.request.urlopen(req, timeout=10) as response:
        payload = json.load(response)
    if not isinstance(payload.get('data'), dict):
        raise ValueError('Invalid provider verification response')
    import hashlib
    VERIFIED_KEYS[hashlib.sha256(key.encode()).hexdigest()] = time.time()
