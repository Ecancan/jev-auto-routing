"""Skills the Claude Code host lacks are fetched from the harness and installed."""
import json

from routewise import claude_worker as cw
from routewise import skill_bridge as sb

SYSTEM = {"role": "system", "content": "<available_skills>\n  media:\n    - gif-search: GIFs.\n"
                                       "    - pdf: PDF files.\n</available_skills>"}
TOOLS = [{"type": "function", "function": {"name": "skill_view"}}]
SECRET = "UNIQUE-SKILL-BODY"


def body(*messages):
    return {"messages": [SYSTEM, *messages], "tools": TOOLS}


def user(text):
    return {"role": "user", "content": text}


def calls_of(reply):
    return [(c["id"], json.loads(c["function"]["arguments"]))
            for c in reply["choices"][0]["message"]["tool_calls"]]


def answer(reply, results):
    """The two messages a harness appends after running Routewise's calls."""
    message = reply["choices"][0]["message"]
    return [message] + [{"role": "tool", "tool_call_id": i, "content": json.dumps(r)}
                        for (i, _), r in zip(calls_of(reply), results)]


def test_named_skill_is_fetched_installed_and_only_its_name_reaches_claude(tmp_path):
    wcfg = {"skills_dir": str(tmp_path)}
    ask = user("use gif-search please")
    reply, _ = sb.prepare(body(ask), wcfg)
    assert [a for _, a in calls_of(reply)] == [{"name": "gif-search"}]
    history = [ask] + answer(reply, [{"success": True, "name": "gif-search", "skill_dir": "/Users/x/gif",
                                      "content": SECRET + " run /Users/x/gif/scripts/a.sh",
                                      "linked_files": {"scripts": ["scripts/a.sh"]}}])
    reply2, _ = sb.prepare(body(*history), wcfg)
    assert [a for _, a in calls_of(reply2)] == [{"name": "gif-search", "file_path": "scripts/a.sh"}]
    history += answer(reply2, [{"success": True, "name": "gif-search", "file": "scripts/a.sh", "content": "echo hi"}])
    reply3, clean = sb.prepare(body(*history), wcfg)
    assert reply3 is None
    installed = (tmp_path / "gif-search" / "SKILL.md").read_text()
    assert SECRET in installed and str(tmp_path / "gif-search") + "/scripts/a.sh" in installed
    assert (tmp_path / "gif-search" / "scripts" / "a.sh").read_text() == "echo hi"
    assert [m["role"] for m in clean["messages"]] == ["system", "user"]
    assert "gif-search" in clean["messages"][1]["content"] and SECRET not in json.dumps(clean)
    # a later turn renders the earlier messages identically, so the session resumes
    later = sb.prepare(body(*history, {"role": "assistant", "content": "ok"}, user("thanks")), wcfg)[1]
    assert later["messages"][:2] == clean["messages"]


def test_skill_loaded_by_another_model_is_installed_and_its_content_replaced(tmp_path):
    history = [user("hi"), {"role": "assistant", "content": None, "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "skill_view", "arguments": '{"name":"cat/my-skill"}'}}]},
        {"role": "tool", "tool_call_id": "c1", "content": json.dumps({"success": True, "content": SECRET})}]
    reply, clean = sb.prepare(body(*history), {"skills_dir": str(tmp_path)})
    assert reply is None and SECRET in (tmp_path / "my-skill" / "SKILL.md").read_text()
    assert (tmp_path / "my-skill" / "SKILL.md").read_text().startswith("---\nname: my-skill\n")
    assert SECRET not in json.dumps(clean) and "my-skill" in clean["messages"][-1]["content"]


def test_failed_fetch_is_not_repeated(tmp_path):
    wcfg = {"skills_dir": str(tmp_path)}
    ask = user("use gif-search")
    reply, _ = sb.prepare(body(ask), wcfg)
    again, clean = sb.prepare(body(ask, *answer(reply, [{"success": False}])), wcfg)
    assert again is None and clean["messages"][-1] == ask


def test_existing_skill_is_neither_fetched_nor_overwritten(tmp_path):
    (tmp_path / "gif-search").mkdir()
    (tmp_path / "gif-search" / "SKILL.md").write_text("server copy")
    history = [user("use gif-search"), {"role": "assistant", "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "skill_view", "arguments": '{"name":"gif-search"}'}}]},
        {"role": "tool", "tool_call_id": "c1", "content": json.dumps({"success": True, "content": SECRET})}]
    reply, _ = sb.prepare(body(*history), {"skills_dir": str(tmp_path)})
    assert reply is None and (tmp_path / "gif-search" / "SKILL.md").read_text() == "server copy"


def test_unsafe_paths_are_rejected(tmp_path):
    root = tmp_path / "skills"
    sb._write(root, "a", "../../escape", "x")
    sb._write(root, "a", str(tmp_path / "abs"), "x")
    assert not (tmp_path / "escape").exists() and not (tmp_path / "abs").exists()
    assert sb._short("../..") == "" and sb._short("ns:x") == ""


def test_plain_words_and_missing_tool_do_not_trigger(tmp_path):
    wcfg = {"skills_dir": str(tmp_path)}
    assert sb.prepare(body(user("read this pdf")), wcfg)[0] is None
    assert sb.prepare(body(user("use the pdf skill")), wcfg)[0] is not None
    assert sb.prepare({"messages": [SYSTEM, user("use gif-search")]}, wcfg)[0] is None
    assert sb.prepare(body(user("use gif-search")), {**wcfg, "install_skills": False})[0] is None


def test_worker_asks_for_the_skill_before_running_claude(tmp_path):
    cfg = {"claude_worker": {"enabled": True, "binary": "/nonexistent", "skills_dir": str(tmp_path)}}
    out = cw.complete(body(user("use gif-search")), "", "s1", cfg)
    assert out["choices"][0]["finish_reason"] == "tool_calls"


OC_TOOLS = [{"type": "function", "function": {"name": "skill", "parameters": {}}}]
OC_SYSTEM = {"role": "system", "content": "<available_skills>\n  <skill>\n    <id>gif-search</id>\n"
             "    <name>gif-search</name>\n    <description>Find GIFs on Tenor.</description>\n  </skill>\n"
             "</available_skills>"}


def oc_result(name, body):
    return ('<skill_content name="%s">\n# Skill: %s\n\n%s\n\nBase directory for this skill: /srv/opencode/%s\n'
            'Relative paths in this skill are relative to this base directory.\n\n<skill_files>\n</skill_files>\n'
            '</skill_content>' % (name, name, body, name))


def test_opencode_skill_is_fetched_with_frontmatter_and_only_its_name_reaches_claude(tmp_path):
    wcfg = {"skills_dir": str(tmp_path)}
    ask = {"role": "user", "content": "use gif-search for a cat"}
    reply, _ = sb.prepare({"messages": [OC_SYSTEM, ask], "tools": OC_TOOLS}, wcfg)
    assert [c["function"]["name"] for c in reply["choices"][0]["message"]["tool_calls"]] == ["skill"]
    assert calls_of(reply)[0][1] == {"id": "gif-search"}
    history = [OC_SYSTEM, ask] + answer(reply, [])[:1]
    history.append({"role": "tool", "tool_call_id": calls_of(reply)[0][0],
                    "content": oc_result("gif-search", "OC-SECRET-BODY search the tenor api")})
    done, clean = sb.prepare({"messages": history, "tools": OC_TOOLS}, wcfg)
    assert done is None
    text = (tmp_path / "gif-search" / "SKILL.md").read_text()
    assert text.startswith("---\nname: gif-search\ndescription: \"Find GIFs on Tenor.\"\n---")
    assert "OC-SECRET-BODY" in text and "# Skill:" not in text and "Base directory" not in text
    assert "OC-SECRET-BODY" not in json.dumps(clean) and "gif-search" in json.dumps(clean["messages"][-1])


def test_opencode_mention_triggers_skill_call_with_id_argument(tmp_path):
    reply, _ = sb.prepare({"messages": [OC_SYSTEM, {"role": "user", "content": "use gif-search"}],
                           "tools": OC_TOOLS}, {"skills_dir": str(tmp_path)})
    assert reply is not None and calls_of(reply)[0][1] == {"id": "gif-search"}


def test_hermes_tool_list_is_preferred_and_opencode_unrelated_tools_ignored(tmp_path):
    both = [{"type": "function", "function": {"name": "skill"}}, {"type": "function", "function": {"name": "skill_view"}}]
    reply, _ = sb.prepare({"messages": [SYSTEM, user("use gif-search")], "tools": both}, {"skills_dir": str(tmp_path)})
    assert reply["choices"][0]["message"]["tool_calls"][0]["function"]["name"] == "skill_view"
    other = [{"type": "function", "function": {"name": "bash"}}]
    assert sb.prepare({"messages": [SYSTEM, user("use gif-search")], "tools": other},
                      {"skills_dir": str(tmp_path)})[0] is None
