#!/usr/bin/env python3
"""Re-apply the Routewise call sites in Hermes agent/turn_context.py after a Hermes update."""
import sys
from pathlib import Path

ANCHOR = "    original_user_message = persist_user_message if persist_user_message is not None else user_message\n"
CALL = (
    "    # Local opt-in Routewise: select the actual provider before prompt and\n"
    "    # compaction construction. Inactive sessions are untouched. Fail closed if\n"
    "    # a selected route cannot be activated (never call the virtual endpoint).\n"
    "    from agent.jev_native import route_turn as _jev_route_turn\n"
    "    _jev_hint = _jev_route_turn(agent, original_user_message)\n"
)
MERGE_ANCHOR = (
    "        original_user_message=original_user_message, messages=messages,\n"
    "        conversation_history=conversation_history,\n"
    "    )\n"
)
MERGE = "    if _jev_hint:\n        plugin_user_context = \"\\n\\n\".join(x for x in (plugin_user_context, _jev_hint) if x)\n"

TARGETS = [
    Path.home() / ".hermes/hermes-agent/agent/turn_context.py",
    Path.home() / ".hermes/installs/3270433ef4ad7744/environments/af962252e2fe4de5bf896c6e7a87bfe9/workspace/agent/turn_context.py",
]
HOOK = Path.home() / ".hermes/hermes-agent/agent/jev_native.py"


def main():
    if not HOOK.exists():
        print("ERROR: agent/jev_native.py symlink is missing; recreate it -> routewise/hermes_native.py", file=sys.stderr)
        return 1
    for target in TARGETS:
        if not target.exists():
            print(f"skip (missing): {target}")
            continue
        text = target.read_text(encoding="utf-8")
        if "_jev_route_turn" in text:
            print(f"already patched: {target}")
            continue
        if text.count(ANCHOR) != 1 or text.count(MERGE_ANCHOR) != 1:
            print(f"ERROR: anchors changed after update; patch {target} by hand", file=sys.stderr)
            return 1
        text = text.replace(ANCHOR, ANCHOR + CALL, 1).replace(MERGE_ANCHOR, MERGE_ANCHOR + MERGE, 1)
        backup = target.with_name("turn_context.py.jev-backup")
        backup.write_text(target.read_text(encoding="utf-8"), encoding="utf-8")
        target.write_text(text, encoding="utf-8")
        print(f"patched: {target} (backup: {backup})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
