"""Local authenticated management; never returns credential material."""
from contextlib import closing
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

from . import dashboard_users, device_login, paths
from .evolution import metrics as evolution_metrics_mod
from .evolution import store as evolution_store
from .evolution import live as evolution_live

LOCK = threading.RLock()
SESSIONS = {}  # cookie value -> {"email": str, "exp": float}
SESSION_SECONDS = 12 * 3600
THROTTLE = dashboard_users.LoginThrottle()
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
    if 'evolution' in cfg:
        validate_evolution(cfg['evolution'])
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
    if 'pool' in cfg:
        validate_pool(cfg['pool'], routed_providers)
    if 'claude_worker' in cfg:
        validate_claude_worker(cfg['claude_worker'])
    if 'anthropic_direct' in cfg and type(cfg['anthropic_direct']) is not bool:
        raise ValueError('anthropic_direct must be true or false')
    if 'matrix_refresh' in cfg:
        refresh = cfg['matrix_refresh']
        if not isinstance(refresh, dict) or set(refresh) - {'max_age_seconds'}:
            raise ValueError('matrix_refresh only accepts max_age_seconds')
        age = refresh.get('max_age_seconds', 86400)
        if type(age) is not int or age < 0 or age > 30 * 86400:
            raise ValueError('matrix_refresh.max_age_seconds must be 0 (off) to 2592000')
    return cfg


def _number(value, name, low=0.0, high=None, integer=False):
    kinds = (int,) if integer else (int, float)
    if type(value) not in kinds or not math.isfinite(value) or value < low or (high is not None and value > high):
        raise ValueError('invalid ' + name)


POOL_NUMBERS = {'share_alpha': (0, 10), 'share_prior_tokens': (0, 10_000_000), 'limit_used_soft': (0, 1),
                'limit_used_hard': (0, 1), 'limit_alpha': (0, 10), 'pace_alpha': (0, 10),
                'recency_penalty': (0, 1), 'imputed_penalty': (0, 1)}
POOL_INTS = {'shortlist_size': (1, 20), 'per_subscription': (1, 10), 'recency_window': (0, 200)}
CREDENTIAL_RE = r'[A-Za-z0-9][A-Za-z0-9._\-]{0,99}'


def validate_pool(pool, providers):
    if not isinstance(pool, dict):
        raise ValueError('pool must be an object')
    known = {'matrix', 'subscriptions', 'target_share', 'cost_weight', *POOL_NUMBERS, *POOL_INTS}
    if set(pool) - known:
        raise ValueError('unknown pool field: ' + ', '.join(sorted(set(pool) - known)))
    if 'matrix' in pool and (not isinstance(pool['matrix'], str) or not re.fullmatch(r'[A-Za-z0-9._/-]{1,200}', pool['matrix'])):
        raise ValueError('invalid pool.matrix path')
    subs = pool.get('subscriptions', [])
    if not isinstance(subs, list) or len(subs) > 10:
        raise ValueError('pool.subscriptions must be a list')
    for sub in subs:
        if not isinstance(sub, dict) or sub.get('provider') not in providers:
            raise ValueError('unsupported provider in pool.subscriptions')
        if 'credential' in sub and (not isinstance(sub['credential'], str) or not re.fullmatch(CREDENTIAL_RE, sub['credential'])):
            raise ValueError('invalid credential in pool.subscriptions')
    share = pool.get('target_share', {})
    if not isinstance(share, dict):
        raise ValueError('pool.target_share must be an object')
    for provider, value in share.items():
        if provider not in providers:
            raise ValueError('unsupported provider in pool.target_share')
        _number(value, 'target share', 0, 1)
    if share and abs(sum(share.values()) - 1) > 0.01:
        raise ValueError('pool.target_share must add up to 1')
    weights = pool.get('cost_weight', {})
    if not isinstance(weights, dict) or set(weights) - {'simple', 'moderate', 'hard'}:
        raise ValueError('pool.cost_weight accepts simple, moderate and hard')
    for value in weights.values():
        _number(value, 'cost weight', 0, 10)
    for field, (low, high) in POOL_NUMBERS.items():
        if field in pool:
            _number(pool[field], 'pool.' + field, low, high)
    for field, (low, high) in POOL_INTS.items():
        if field in pool:
            _number(pool[field], 'pool.' + field, low, high, integer=True)
    if pool.get('limit_used_soft', 0) > pool.get('limit_used_hard', 1):
        raise ValueError('pool.limit_used_soft must not exceed limit_used_hard')


WORKER_PERMISSION_MODES = ('default', 'acceptEdits', 'plan', 'bypassPermissions')
WORKER_DIFFICULTIES = ('simple', 'medium', 'hard')
WORKLOADS = ('coding', 'agentic', 'science', 'engineering', 'multilingual', 'finance', 'legal', 'medical', 'general', 'creative')
TOOL_RE = r'[A-Za-z][A-Za-z0-9_]{0,63}(\([^()\n]{1,120}\))?'


EVOLUTION_ROUTING_MODES = ('off', 'shadow', 'on')


def validate_evolution(evo):
    """``evolution``: live_labeling (bool, default true) and routing_mode
    (off/shadow/on, default shadow -- outcome-aware routing is measured, not applied)."""
    if not isinstance(evo, dict):
        raise ValueError('evolution must be an object')
    known = {'live_labeling', 'routing_mode'}
    if set(evo) - known:
        raise ValueError('unknown evolution field: ' + ', '.join(sorted(set(evo) - known)))
    if 'live_labeling' in evo and not isinstance(evo['live_labeling'], bool):
        raise ValueError('evolution.live_labeling must be true or false')
    if 'routing_mode' in evo and evo['routing_mode'] not in EVOLUTION_ROUTING_MODES:
        raise ValueError('evolution.routing_mode must be off, shadow or on')


def validate_claude_worker(worker):
    if not isinstance(worker, dict):
        raise ValueError('claude_worker must be an object')
    known = {'enabled', 'binary', 'workdir', 'model', 'permission_mode', 'allowed_tools', 'disallowed_tools',
             'max_turns', 'timeout_seconds', 'workloads', 'min_difficulty', 'max_transcript_chars', 'max_result_chars',
             'pool_with_tools'}
    if set(worker) - known:
        raise ValueError('unknown claude_worker field: ' + ', '.join(sorted(set(worker) - known)))
    for flag in ('enabled', 'pool_with_tools'):
        if flag in worker and type(worker[flag]) is not bool:
            raise ValueError('claude_worker.%s must be boolean' % flag)
    for field in ('binary', 'workdir'):
        value = worker.get(field, '')
        if not isinstance(value, str) or (value and not re.fullmatch(r'[~/][A-Za-z0-9._/ -]{0,255}', value)):
            raise ValueError('claude_worker.%s must be an absolute path or empty' % field)
    model = worker.get('model', '')
    if not isinstance(model, str) or (model and not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/+\-]{0,199}', model)):
        raise ValueError('invalid claude_worker.model')
    if model and 'claude' not in model.lower() and model not in ('sonnet', 'opus', 'haiku'):
        raise ValueError('claude_worker.model must be a Claude model')
    if worker.get('permission_mode', 'acceptEdits') not in WORKER_PERMISSION_MODES:
        raise ValueError('claude_worker.permission_mode must be one of ' + ', '.join(WORKER_PERMISSION_MODES))
    if worker.get('min_difficulty', 'medium') not in WORKER_DIFFICULTIES:
        raise ValueError('claude_worker.min_difficulty must be simple, medium or hard')
    for field in ('allowed_tools', 'disallowed_tools'):
        tools = worker.get(field, [])
        if not isinstance(tools, list) or len(tools) > 50 or any(not isinstance(t, str) or not re.fullmatch(TOOL_RE, t) for t in tools):
            raise ValueError('claude_worker.%s must be tool names like Read or Bash(git:*)' % field)
    workloads = worker.get('workloads', [])
    if not isinstance(workloads, list) or any(w not in WORKLOADS for w in workloads):
        raise ValueError('claude_worker.workloads must come from: ' + ', '.join(WORKLOADS))
    for field, low, high in (('max_turns', 1, 500), ('timeout_seconds', 30, 6 * 3600),
                             ('max_transcript_chars', 1000, 1_000_000), ('max_result_chars', 1000, 1_000_000)):
        if field in worker:
            _number(worker[field], 'claude_worker.' + field, low, high, integer=True)


def run(args):
    executable = shutil.which(args[0])
    if not executable:
        return None
    try:
        return subprocess.run([executable, *args[1:]], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None


def _codex_signed_in():
    result = run(['codex', 'login', 'status'])
    text = (getattr(result, 'stdout', '') or '') + (getattr(result, 'stderr', '') or '')
    if result and result.returncode == 0 and re.search(r'(?i)logged in', text) and not re.search(r'(?i)not logged in', text):
        return True
    hermes = run(['hermes', 'auth', 'status', 'openai-codex'])
    return bool(hermes and hermes.returncode == 0 and re.search(r'(?im)^\s*openai-codex:? logged in\s*$', hermes.stdout))


def _claude_signed_in():
    help_result = run(['claude', '--help'])
    if not (help_result and help_result.returncode == 0 and re.search(r'(?m)^\s+auth(?:\s|$)', help_result.stdout)):
        return None
    result = run(['claude', 'auth', 'status'])
    try:
        return json.loads(result.stdout).get('loggedIn') is True if result else None
    except (ValueError, AttributeError):
        return None


def status(handler):
    """Per-provider sign-in state. CLI text, account identifiers and tokens never leave this module."""
    import hashlib
    from . import go_subscription
    verified_at = VERIFIED_KEYS.get(hashlib.sha256(handler.key.encode()).hexdigest(), 0) if handler.key else 0
    verified = time.time() - verified_at < 300
    codex = _codex_signed_in()
    try:
        go = [label for label, _ in go_subscription.go_credentials()]
    except Exception:
        go = []
    claude = _claude_signed_in()
    return {
        'openrouter': {'label': 'OpenRouter', 'access_mode': 'api', 'state': 'key_verified' if verified else 'configured' if handler.key else 'missing',
                       'signed_in': bool(handler.key), 'verified': verified, 'verified_at': verified_at or None,
                       'note': 'API key for Jev decisions, budget and free models. Presence is not connectivity; use Verify'},
        'openai-codex': {'label': 'ChatGPT / Codex', 'access_mode': 'subscription', 'state': 'signed_in' if codex else 'signed_out',
                         'signed_in': bool(codex), 'device_login': device_login.available('openai-codex'),
                         'note': 'Codex CLI sign-in on the router host. Starting a new sign-in replaces the current one'},
        'opencode-go': {'label': 'OpenCode Go', 'access_mode': 'subscription', 'state': 'signed_in' if go else 'signed_out',
                        'signed_in': bool(go), 'credentials': go, 'device_login': device_login.available('opencode-go'),
                        'note': 'Go API key or OpenCode Console sign-in, tried in that order'},
        'claude-code': {'label': 'Claude Code', 'access_mode': 'subscription', 'state': 'signed_in' if claude else 'signed_out' if claude is False else 'cli_missing',
                        'signed_in': bool(claude), 'device_login': False,
                        'note': 'Used by the Claude Code worker; sign in on the host with the Claude CLI'},
    }


def system_info(h):
    """Read-only facts about this router: build, matrix, machine label, token fingerprint."""
    import hashlib
    import socket
    from . import matrix_refresh
    try:
        machine = json.loads(paths.dashboard_host().read_text())['machine']
    except (OSError, ValueError, KeyError, TypeError):
        machine = ''
    revision = run(['git', '-C', str(paths.repo_root()), 'rev-parse', '--short', 'HEAD'])
    return {
        'machine': machine,
        'hostname': socket.gethostname(),
        'revision': revision.stdout.strip() if revision and revision.returncode == 0 else None,
        'config_path': str(type(h).config_path),
        'token_fingerprint': hashlib.sha256(h.local_token.encode()).hexdigest()[:12] if h.local_token else None,
        'matrix': matrix_refresh.matrix_status(type(h).cfg),
        'session_hours': SESSION_SECONDS // 3600,
    }


def evolution_report(query):
    """Read-only aggregate first-pass acceptance metrics, grouped by actual
    provider/model/workload; see evolution/metrics.py. Returns ONLY aggregate
    rows -- no transcript, prompt, session text or per-message payload ever
    appears here. ``days`` sizes both equal-length comparison windows
    (default 7, i.e. the last 7 days vs. the 7 before); ``min_sample``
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
    window_end = int(time.time())  # rolling: today's answers count too
    window_start = window_end - days * day_seconds
    prior_window_end = window_start
    prior_window_start = prior_window_end - days * day_seconds
    with closing(evolution_store.connect()) as db:
        rows = evolution_store.fetch_first_pass_rows(db, prior_window_start)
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


def _session_cookie(h):
    from http.cookies import SimpleCookie
    try:
        morsel = SimpleCookie(h.headers.get('Cookie', '')).get('rw_session')
    except Exception:
        return None
    return morsel.value if morsel else None


def session_user(h):
    """E-mail of the signed-in dashboard account, or None (bearer API calls have no user)."""
    value = _session_cookie(h)
    if not value:
        return None
    with LOCK:
        entry = SESSIONS.get(value)
        if not entry or entry['exp'] <= time.time():
            SESSIONS.pop(value, None)
            return None
        return entry['email']


def bearer(h):
    return bool(h.local_token) and hmac.compare_digest(h.headers.get('Authorization', ''), 'Bearer ' + h.local_token)


def authorized(h):
    """API clients use the bearer token; people use an account session cookie."""
    return bearer(h) or session_user(h) is not None


def _drop_sessions(email, keep=None):
    with LOCK:
        for value in [v for v, e in SESSIONS.items() if e['email'] == email and v != keep]:
            del SESSIONS[value]


# Read-only usage metadata (no prompts, no secrets) may be viewed without signing in; every
# management read/write stays authenticated. The loopback Host/Origin check still applies.
PUBLIC_READS = frozenset({'/api/stats', '/api/activity'})
# Reachable without a session so the sign-in screen can work.
UNAUTHENTICATED_POSTS = frozenset({'/api/session', '/api/logout'})


def get(h):
    if not local_request(h):
        h.send_json(403, {'error': {'message': 'loopback host required'}})
        return True
    parsed = urllib.parse.urlsplit(h.path)
    path = parsed.path
    if path in PUBLIC_READS:
        return False
    if not authorized(h):
        h.send_json(401, {'error': {'message': 'Sign in to continue'}})
        return True
    if path == '/api/me':
        user = session_user(h)
        if not user:
            h.send_json(401, {'error': {'message': 'Sign in to continue'}}); return True
        h.send_json(200, dashboard_users.public_view(user) or {}); return True
    if path == '/api/users':
        h.send_json(200, {'users': dashboard_users.list_users()}); return True
    if path == '/api/system':
        h.send_json(200, system_info(h)); return True
    if path.startswith('/api/integrations/') and path.endswith('/device-login'):
        provider = path[len('/api/integrations/'):-len('/device-login')]
        h.send_json(200, device_login.status(provider)); return True
    if path == '/api/integrations/status':
        h.send_json(200, status(h)); return True
    if path == '/api/evolution':
        h.send_json(200, evolution_report(urllib.parse.parse_qs(parsed.query))); return True
    if path == '/api/evolution/live':
        query = urllib.parse.parse_qs(parsed.query)
        try:
            hours = int((query.get('hours') or ['168'])[0])
        except ValueError:
            hours = 168
        h.send_json(200, evolution_live.summary(hours)); return True
    return False


def post(h, body):
    cls = type(h)
    if h.path == '/api/session':
        # People sign in with an account; the proxy bearer token is for API clients only.
        email = dashboard_users.normalize_email(body.get('email'))
        if THROTTLE.blocked(email):
            h.send_json(429, {'error': {'message': 'Too many failed attempts. Try again in a few minutes'}}); return True
        user = dashboard_users.authenticate(email, body.get('password'))
        if not user:
            THROTTLE.fail(email)
            h.send_json(401, {'error': {'message': 'E-mail or password is incorrect'}}); return True
        THROTTLE.succeed(email)
        token = secrets.token_urlsafe(32)
        with LOCK:
            now = time.time()
            for expired in [v for v, e in SESSIONS.items() if e['exp'] < now]:
                del SESSIONS[expired]
            SESSIONS[token] = {'email': user, 'exp': now + SESSION_SECONDS}
        payload = json.dumps(dashboard_users.public_view(user)).encode()
        h.send_response(200)
        secure = '' if strict_loopback(h) else '; Secure'
        h.send_header('Set-Cookie', 'rw_session=%s; HttpOnly; SameSite=Strict; Path=/; Max-Age=%d%s' % (token, SESSION_SECONDS, secure))
        h.send_header('Content-Length', str(len(payload))); h.send_header('Content-Type', 'application/json'); h.send_header('Cache-Control', 'no-store')
        h.end_headers(); h.wfile.write(payload); return True
    if h.path == '/api/logout':
        value = _session_cookie(h)
        if value:
            with LOCK:
                SESSIONS.pop(value, None)
        h.send_json(200, {'status':'signed_out'}); return True
    if h.path == '/api/feedback':
        # Explicit verdict on the last delivered answer (/routewise good|bad). Metadata only:
        # verdict + optional session/turn ids; any free text in the body is ignored.
        verdict = str(body.get('verdict') or '').strip().lower()
        if verdict not in evolution_live.FEEDBACK_LABELS:
            h.send_json(400, {'error': {'message': "verdict must be 'good' or 'bad'"}}); return True
        result = evolution_live.record_feedback(verdict, session=str(body.get('session') or '')[:200],
                                                turn_id=str(body.get('turn_id') or '')[:200])
        if result is None:
            h.send_json(404, {'error': {'message': 'no delivered answer to attach feedback to'}}); return True
        h.send_json(200, {'status': 'recorded', **result}); return True
    if h.path == '/api/account/password':
        user = session_user(h)
        if not user:
            h.send_json(401, {'error': {'message': 'Sign in to change your password'}}); return True
        try:
            dashboard_users.change_password(user, body.get('current_password'), body.get('new_password'))
        except PermissionError as exc:
            h.send_json(403, {'error': {'message': str(exc)}}); return True
        _drop_sessions(user, keep=_session_cookie(h))
        h.send_json(200, {'status': 'password_changed', 'user': dashboard_users.public_view(user)}); return True
    if h.path == '/api/users':
        acting = session_user(h)
        if not acting:
            h.send_json(403, {'error': {'message': 'Accounts can only be managed from a signed-in session'}}); return True
        action = body.get('action')
        if action == 'add':
            user = dashboard_users.add_user(body.get('email'), body.get('password'))
        elif action == 'reset_password':
            user = dashboard_users.reset_password(body.get('email'), body.get('password'))
            _drop_sessions(user['email'])
        elif action == 'remove':
            dashboard_users.remove_user(body.get('email'), acting=acting)
            _drop_sessions(dashboard_users.normalize_email(body.get('email')))
            user = None
        else:
            raise ValueError('action must be add, reset_password or remove')
        h.send_json(200, {'status': 'ok', 'user': user, 'users': dashboard_users.list_users()}); return True
    if h.path == '/api/system':
        if set(body) - {'machine'}:
            raise ValueError('only the machine label can be changed here')
        machine = str(body.get('machine', '')).strip()
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}', machine):
            raise ValueError('Machine label: letters, numbers, space, dot, dash or underscore, up to 64')
        atomic_json(paths.dashboard_host(), {'machine': machine})
        h.send_json(200, system_info(h)); return True
    if h.path == '/api/matrix/refresh':
        from . import matrix_refresh
        started = matrix_refresh.force_refresh()
        h.send_json(200, {'started': started, **matrix_refresh.matrix_status(cls.cfg)}); return True
    if h.path.startswith('/api/integrations/') and h.path.endswith('/device-login'):
        provider = h.path[len('/api/integrations/'):-len('/device-login')]
        if body.get('cancel') is True:
            h.send_json(200, device_login.cancel(provider)); return True
        h.send_json(200, device_login.start(provider)); return True
    if h.path == '/api/config':
        allowed = {'routes','model_selection','decision_model','premium_enabled','minimum_openrouter_balance_usd','min_confidence','allow_delegation','decision_backends','allowed_hosts','fallback_free_only','routing_mode','pool','claude_worker','anthropic_direct','matrix_refresh','evolution'}
        if set(body) - allowed:
            raise ValueError('unknown editable field')
        if 'allowed_hosts' in body and not strict_loopback(h):
            # Widening the trust boundary needs a signed-in person (not just an API token), and a
            # remote session may never remove the host it is using right now.
            current = (urllib.parse.urlsplit('https://' + h.headers.get('Host', '')).hostname or '')
            if session_user(h) is None:
                h.send_json(403, {'error': {'message': 'allowed_hosts can only be changed by a signed-in account or from loopback'}}); return True
            if isinstance(body['allowed_hosts'], list) and current not in body['allowed_hosts']:
                h.send_json(400, {'error': {'message': 'Keep %s in the list; removing it would lock this session out' % current}}); return True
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
