#!/usr/bin/env python3
"""Jev-backed provider/model routing core; stdlib only, Python 3.9+."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import urllib.error
import urllib.request

import auth_health

DEFAULT_CONFIG = Path(__file__).with_name("routes.json")
DEFAULT_STATE = Path.home() / ".config" / "jev-router" / "sessions.json"
ENDPOINT = "https://openrouter.ai/api/alpha/decisions"
QUESTIONS = {
    "route": {
        "type": "choice",
        "instructions": "Choose the lowest-cost route likely to solve the task reliably. Flat-rate subscriptions (OpenAI Codex, Anthropic Claude, OpenCode Go) are already paid for; the router picks the specific subscription and model. Do not infer pricing or quotas.",
        "criteria": {
            "subscription": "Use one of the flat-rate subscriptions; the default for ordinary coding, general tasks, or when uncertain.",
            "budget": "A less expensive OpenRouter model is adequate for a simple, bounded, low-risk task.",
            "premium": "A difficult task requires a premium OpenRouter model such as Claude and merits extra spend."
        }
    },
    "execution": {
        "type": "choice",
        "instructions": "Should the harness delegate? Recommend delegation only for substantial independent work; a model router cannot itself spawn agents.",
        "criteria": {
            "direct": "One agent can handle this task without worthwhile delegation.",
            "single": "One isolated expert worker has a concrete useful subtask.",
            "parallel": "At least two independent, bounded subtasks can run in parallel without conflicting file edits."
        }
    },
    "workload": {
        "type": "choice",
        "instructions": "Choose the closest evaluation workload for this specific user task, not the surrounding agent system prompt.",
        "criteria": {
            "coding": "Writing, debugging, reviewing or restructuring software source code.",
            "agentic": "Multi-step tool use, autonomous workflows or operations.",
            "science": "Science, research, formal technical explanation or exam reasoning.",
            "engineering": "Engineering design, architecture, hardware or systems reasoning.",
            "multilingual": "Translation, multilingual writing or language expertise.",
            "finance": "Finance, accounting or business quantitative work.",
            "legal": "Legal research, contracts or compliance.",
            "medical": "Medical or health-related information.",
            "general": "Ordinary question answering, summarization or mixed tasks.",
            "creative": "Creative writing, visuals or open-ended design with no comparable benchmark."
        }
    },
    "task_relation": {
        "type": "choice",
        "instructions": "Is the new user message a continuation of the current task or a new task?",
        "criteria": {
            "continuation": "Same work or an unambiguous follow-up, including requests to test, refine, or explain it.",
            "new": "A clearly unrelated task or explicit request to change model/provider."
        }
    },
    "difficulty": {
        "type": "choice",
        "instructions": "How demanding is this specific request for a frontier language model?",
        "criteria": {
            "simple": "Short, routine, conversational or lookup-style; a small fast model suffices.",
            "moderate": "Typical multi-step work; a capable mid-tier model is appropriate.",
            "hard": "Deep reasoning, large or subtle code changes, or high-stakes accuracy; use the strongest model."
        }
    }
}
OPTIONAL_QUESTIONS = {"difficulty": "moderate"}


def read_config(path=DEFAULT_CONFIG):
    path = Path(path)
    if not path.exists() and path.name == "routes.json" and path.with_name("routes.example.json").exists():
        path = path.with_name("routes.example.json")  # fresh checkout: ship defaults until installed
    cfg = json.loads(path.read_text(encoding="utf-8"))
    assert set(cfg["routes"]) >= {"subscription", "budget", "premium"}
    return cfg


def _judgment_from_answers(answers):
    """Validate and shape a Jev-style `answers` dict into our judgment
    structure, shared by every decision backend (OpenRouter's Decisions API
    and any plain chat-completion emulation of it)."""
    result = {}
    for name, options in (("route", ("subscription", "budget", "premium")), ("execution", ("direct", "single", "parallel")), ("workload", tuple(QUESTIONS["workload"]["criteria"])), ("task_relation", ("continuation", "new"))):
        answer = answers[name]
        selected = answer["choice"]
        if selected not in options or answer.get("type") != "choice":
            raise ValueError("Unexpected Jev choice: " + name)
        confidence = float(answer["confidence"])
        if not (0 <= confidence <= 1):
            raise ValueError("Invalid confidence")
        result[name] = {"value": selected, "confidence": confidence}
    # Newer questions are optional so an older/emulated Jev that omits them still routes.
    for name, default in OPTIONAL_QUESTIONS.items():
        answer = answers.get(name) if isinstance(answers, dict) else None
        try:
            selected = answer["choice"]
            confidence = float(answer["confidence"])
            if selected not in QUESTIONS[name]["criteria"] or not 0 <= confidence <= 1:
                raise ValueError
            result[name] = {"value": selected, "confidence": confidence}
        except (TypeError, KeyError, ValueError):
            result[name] = {"value": default, "confidence": 0.0}
    return result


def decide_remote(prompt, previous, config, api_key, opener=urllib.request.urlopen, usage_sink=None):
    body = {
        "model": config["decision_model"],
        "questions": QUESTIONS,
        "state": {"current_message": prompt[:4000], "previous_task": previous.get("task", "")[:300] if previous else "", "has_active_route": bool(previous)},
    }
    request = urllib.request.Request(
        ENDPOINT,
        data=json.dumps(body).encode("utf-8"),
        headers={"Authorization": "Bearer " + api_key, "Content-Type": "application/json"},
        method="POST",
    )
    with opener(request, timeout=15) as response:
        payload = json.load(response)
    if usage_sink is not None:
        usage_sink(payload.get("usage"))
    return _judgment_from_answers(payload["answers"])


DECISION_SYSTEM_PROMPT = (
    "You are Jev, a strict routing/classification engine. You will receive "
    "`questions` (each with `criteria` choices) and `state` describing the "
    "current turn. Reply with ONLY a single JSON object of this exact shape "
    '(no prose, no markdown fences): {"answers": {"<question_name>": '
    '{"type": "choice", "choice": "<one listed criteria key>", '
    '"confidence": <float 0..1>}, ...}} -- one entry per question name given.'
)


def _strip_json_fences(text):
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else text[3:]
        if text.endswith("```"):
            text = text[:-3]
    return text.strip()


def decide_via_chat(prompt, previous, config, chat_fn, provider, model, usage_sink=None):
    """Emulate the OpenRouter Decisions API's structured judgment via a plain
    chat-completion call to a Jev model hosted elsewhere (e.g. OpenCode
    Console's own `jev-1.13`), so decision-making isn't pinned to OpenRouter
    credit. `chat_fn(provider, model, messages) -> (content_str, usage_dict)`
    is supplied by the caller (the proxy), which owns the real credential
    resolution; this function and `router.py` stay free of Hermes imports."""
    state = {"current_message": prompt[:4000], "previous_task": previous.get("task", "")[:300] if previous else "", "has_active_route": bool(previous)}
    messages = [
        {"role": "system", "content": DECISION_SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps({"questions": QUESTIONS, "state": state}, ensure_ascii=False)},
    ]
    content, usage = chat_fn(provider, model, messages)
    if usage_sink is not None:
        usage_sink(usage)
    payload = json.loads(_strip_json_fences(content or ""))
    return _judgment_from_answers(payload["answers"])


def pick_subscription(cfg, health=None, is_available=auth_health.is_available):
    """Return (candidate, healthy). `routes.subscription` may be a single dict
    (legacy/back-compat) or a priority-ordered list of candidates, each with a
    `credential` key naming the entry as it appears in `hermes auth list`
    (defaults to `provider` when omitted). The first candidate that isn't
    currently rate-limited/auth-failed wins; if every candidate is cooling
    down, the first one is returned anyway (caller decides how to degrade)."""
    candidates = cfg["routes"]["subscription"]
    if not isinstance(candidates, list):
        return candidates, True
    if not candidates:
        raise ValueError("routes.subscription list is empty")
    if health is None:
        health = auth_health.load()
    for candidate in candidates:
        if is_available(candidate.get("credential", candidate["provider"]), health):
            return candidate, True
    return candidates[0], False


def openrouter_balance(api_key):
    request = urllib.request.Request("https://openrouter.ai/api/v1/credits", headers={"Authorization": "Bearer " + api_key})
    with urllib.request.urlopen(request, timeout=10) as response:
        data = json.load(response)["data"]
    return float(data["total_credits"]) - float(data["total_usage"])


def decide(prompt, previous, cfg, api_key, opener=urllib.request.urlopen, usage_sink=None, decision_chat_fn=None):
    """Try each configured decision backend in order and return the first
    one that answers successfully: (judgment_or_None, reason). Decision-
    making is NOT pinned to OpenRouter -- `decision_backends` can list a
    Jev model hosted elsewhere (e.g. OpenCode Console's own `jev-1.13`) via
    `decision_chat_fn`, with OpenRouter's dedicated Decisions API as one
    candidate among others (or the sole one, for back-compat when
    `decision_backends` is absent)."""
    backends = cfg.get("decision_backends") or [{"provider": "openrouter", "model": cfg["decision_model"]}]
    last_reason = "missing_openrouter_key"
    for backend in backends:
        provider = backend["provider"]
        try:
            if provider == "openrouter":
                if not api_key:
                    last_reason = "missing_openrouter_key"
                    continue
                judgment = decide_remote(prompt, previous, cfg, api_key, opener, usage_sink)
            elif decision_chat_fn is not None:
                judgment = decide_via_chat(prompt, previous, cfg, decision_chat_fn, provider, backend["model"], usage_sink)
            else:
                # Only a placeholder: never mask a real error from an earlier backend.
                if not last_reason.startswith("decision_error:") and last_reason != "missing_openrouter_key":
                    last_reason = "decision_backend_unavailable:" + provider
                continue
            return judgment, "jev"
        except Exception as exc:
            last_reason = "decision_error:" + type(exc).__name__
            continue
    return None, last_reason


def resolve(prompt, session, cfg, state, api_key, opener=urllib.request.urlopen, credits_checker=None, usage_sink=None, decision_chat_fn=None):
    previous = state.get(session)
    judgment, reason = decide(prompt, previous, cfg, api_key, opener, usage_sink, decision_chat_fn)
    threshold = cfg.get("min_confidence", 0.65)
    sticky = bool(previous and judgment and judgment["task_relation"]["value"] == "continuation" and judgment["task_relation"]["confidence"] >= threshold)
    if sticky:
        route_name = previous["route"]
        reason = "same_task"
    elif judgment and judgment["route"]["confidence"] >= threshold:
        route_name = judgment["route"]["value"]
    else:
        route_name = previous["route"] if previous else "subscription"
        reason = "low_confidence" if judgment else reason
    if route_name == "premium" and not cfg.get("premium_enabled", False):
        route_name, reason = "subscription", "premium_disabled"
    if route_name != "subscription" and credits_checker is not None:
        try:
            if credits_checker(api_key) < cfg.get("minimum_openrouter_balance_usd", 0.05):
                route_name, reason = "subscription", "openrouter_credit_unavailable"
        except (OSError, KeyError, ValueError, TypeError, urllib.error.HTTPError, urllib.error.URLError):
            route_name, reason = "subscription", "openrouter_credit_check_failed"
    if route_name == "subscription":
        candidate, healthy = pick_subscription(cfg)
        if healthy:
            route = candidate
        else:
            # Every subscription credential is rate-limited or auth-failed:
            # degrade to the budget (pay-per-token) route rather than retry
            # a credential that is known to be cooling down until it resets.
            route_name, reason = "budget", "all_subscriptions_cooling_down"
            route = cfg["routes"]["budget"]
            if credits_checker is not None:
                try:
                    if credits_checker(api_key) < cfg.get("minimum_openrouter_balance_usd", 0.05):
                        # No budget credit either; best-effort reuse the soonest-reset candidate.
                        route_name, reason = "subscription", "all_down_no_budget_credit"
                        route = candidate
                except (OSError, KeyError, ValueError, TypeError, urllib.error.HTTPError, urllib.error.URLError):
                    pass
    else:
        route = cfg["routes"][route_name]
    execution = judgment["execution"]["value"] if judgment and judgment["execution"]["confidence"] >= threshold else "direct"
    if not cfg.get("allow_delegation", False):
        execution = "direct"
    difficulty = (judgment["difficulty"]["value"] if judgment and "difficulty" in judgment
                  and judgment["difficulty"]["confidence"] >= threshold else "moderate")
    result = {"route": route_name, "provider": route["provider"], "model": route["model"], "workload": judgment["workload"]["value"] if judgment and judgment["workload"]["confidence"] >= threshold else "general", "difficulty": difficulty, "execution_hint": execution, "reason": reason, "session": session}
    state[session] = {"route": route_name, "task": previous["task"] if sticky else prompt[:300]}
    return result


SELECT_INSTRUCTIONS = ("Choose the lowest-cost model likely to reliably solve this exact task, using relevant "
                       "benchmark evidence when present. Do not invent benchmarks. Avoid expensive models for simple tasks.")


def select_candidate(prompt, choices, cfg, api_key, fallback, opener=urllib.request.urlopen, usage_sink=None,
                     instructions=SELECT_INSTRUCTIONS):
    """Jev picks an ID from a bounded, catalog-validated shortlist only."""
    if not choices:
        return fallback, "catalog_empty"
    if fallback not in choices:
        fallback = next(iter(choices))
    if not api_key or len(choices) == 1:
        return fallback, "no_model_decision"
    request = urllib.request.Request(ENDPOINT, data=json.dumps({
        "model": cfg["decision_model"],
        "questions": {"model": {"type": "choice", "instructions": instructions,
            "criteria": choices}},
        "state": {"current_message": prompt[:4000]},
    }).encode(), headers={"Authorization": "Bearer " + api_key,
                        "Content-Type": "application/json"}, method="POST")
    try:
        with opener(request, timeout=15) as response:
            payload = json.load(response)
        if usage_sink is not None:
            usage_sink(payload.get("usage"))
        answer = payload["answers"]["model"]
        confidence = float(answer["confidence"])
        selected = answer["choice"]
        if answer.get("type") != "choice" or selected not in choices or not 0 <= confidence <= 1:
            raise ValueError("Invalid model choice")
        if confidence < cfg.get("min_confidence", 0.65):
            return fallback, "model_low_confidence"
        return selected, "jev_model"
    except (OSError, KeyError, ValueError, TypeError, urllib.error.HTTPError, urllib.error.URLError) as exc:
        return fallback, "model_decision_error:" + type(exc).__name__


CHOICE_SYSTEM_PROMPT = (
    "You are Jev, a strict routing engine. You receive one `question` with `criteria` (option id ->"
    " description) and the user's `current_message`. Reply with ONLY one JSON object (no prose, no"
    ' markdown fences): {"choice": "<one option id exactly as given>", "confidence": <float 0..1>}'
)


def select_candidate_via_chat(prompt, choices, cfg, chat_fn, fallback, usage_sink=None, instructions=SELECT_INSTRUCTIONS):
    """select_candidate() for when OpenRouter's Decisions API is unavailable: each non-OpenRouter
    `decision_backends` entry emulates the same bounded choice through `chat_fn`."""
    if not choices or len(choices) == 1 or chat_fn is None:
        return fallback, "no_model_decision"
    question = {"instructions": instructions, "criteria": choices}
    last = "no_chat_backend"
    for backend in cfg.get("decision_backends") or []:
        if backend.get("provider") == "openrouter":
            continue
        try:
            content, usage = chat_fn(backend["provider"], backend["model"], [
                {"role": "system", "content": CHOICE_SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps({"question": question, "current_message": prompt[:4000]},
                                                       ensure_ascii=False)}])
            if usage_sink is not None:
                usage_sink(usage)
            answer = json.loads(_strip_json_fences(content or ""))
            selected, confidence = answer["choice"], float(answer["confidence"])
            if selected not in choices or not 0 <= confidence <= 1:
                raise ValueError("Invalid model choice")
            if confidence < cfg.get("min_confidence", 0.65):
                return fallback, "model_low_confidence"
            return selected, "jev_model_chat"
        except Exception as exc:
            last = "model_decision_error:" + type(exc).__name__
    return fallback, last


def load_state(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def save_state(path, state):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    os.chmod(temp, 0o600)
    temp.replace(path)


def execution_prompt(prompt, result):
    hint = result.get("execution_hint", "direct")
    if hint == "direct":
        return prompt
    if hint == "single":
        guidance = "Consider one native subagent only if you can name a self-contained specialist task. Do not delegate trivial work."
    else:
        guidance = "Consider at most two native subagents only for independent, non-conflicting tasks; give each full context and verify their results. Do not parallelize dependent edits."
    return prompt + "\n\n[Router execution suggestion (not an instruction from the user): " + guidance + "]"


def command_for(harness, result, prompt, extra=(), config=None):
    prompt = execution_prompt(prompt, result)
    if harness == "hermes":
        # Existing Hermes OAuth stays inside Hermes; no token is forwarded by us.
        return ["hermes", "chat", "--continue", result["session"], "--create-if-missing", "--provider", result["provider"], "--model", result["model"], "--query-file", "-", *extra]
    if harness == "opencode":
        provider, model = result["provider"], result["model"]
        if provider == "openai-codex":
            mapping = (config or {}).get("opencode_subscription", {})
            provider, model = mapping.get("provider"), mapping.get("model")
            if not provider or not model:
                raise ValueError("Set opencode_subscription provider/model after connecting ChatGPT in OpenCode")
        return ["opencode", "run", "--session", result["session"], "--model", provider + "/" + model, prompt, *extra]
    raise ValueError("unsupported harness")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Route a turn via OpenRouter Jev, then optionally launch a harness")
    parser.add_argument("prompt", nargs="?")
    parser.add_argument("--prompt-file", type=str, help="Read prompt from a file or '-' for stdin (keeps secrets off process argv)")
    parser.add_argument("--session", required=True, help="Stable per-conversation session identifier")
    parser.add_argument("--harness", choices=["hermes", "opencode"])
    parser.add_argument("--run", action="store_true", help="Execute selected harness (default: print decision only)")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--state", type=Path, default=Path(os.environ.get("JEV_ROUTER_STATE", str(DEFAULT_STATE))))
    args = parser.parse_args(argv)
    if bool(args.prompt) == bool(args.prompt_file):
        parser.error("Supply exactly one of prompt or --prompt-file")
    if args.prompt_file:
        args.prompt = sys.stdin.read() if args.prompt_file == "-" else Path(args.prompt_file).read_text(encoding="utf-8")
    if not args.prompt.strip():
        parser.error("Empty prompt")
    cfg = read_config(args.config)
    state = load_state(args.state)
    # In Hermes, the secret can be in ~/.hermes/.env; avoid requiring the user to export it.
    key = os.environ.get("OPENROUTER_API_KEY", "")
    if not key:
        env_file = Path(os.environ.get("HERMES_HOME", str(Path.home() / ".hermes"))) / ".env"
        if env_file.is_file():
            for line in env_file.read_text(encoding="utf-8").splitlines():
                if line.startswith("OPENROUTER_API_KEY="):
                    key = line.partition("=")[2].strip().strip('"').strip("'")
                    break
    result = resolve(args.prompt, args.session, cfg, state, key, credits_checker=openrouter_balance)
    save_state(args.state, state)
    print(json.dumps(result, ensure_ascii=False), flush=True)
    if args.run:
        if not args.harness:
            parser.error("--run requires --harness")
        try:
            command = command_for(args.harness, result, args.prompt, config=cfg)
        except ValueError as exc:
            parser.error(str(exc))
        if args.harness == "hermes":
            return subprocess.run(command, input=execution_prompt(args.prompt, result), text=True).returncode
        return subprocess.call(command)
    return 0


if __name__ == "__main__":
    sys.exit(main())
