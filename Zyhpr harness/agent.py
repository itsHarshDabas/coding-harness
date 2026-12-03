# The agent loop, the system prompt, subagents and compaction.
import json
import os
import platform

import skills as skills_mod
import tools
import ui
from llm import LLMError, call_llm

SUMMARY_PREFIX = "Summary of the earlier conversation:\n"

MAX_STEPS = 20


def system_prompt(skills):
    parts = [
        "You are Zyhpr, a coding assistant working in the user's project folder: %s (OS: %s)." % (os.getcwd(), platform.system()),
        "Use tools to inspect and change the project instead of guessing. Read files before editing them; "
        "write_file replaces the whole file. Run tests or the program with run_command to check your work. "
        "write_file and run_command need the user's permission; if one is denied, do not retry it - "
        "explain and ask what to do. When the task is done, reply with a short plain-text summary.",
    ]
    if tools.MODE == "plan":
        parts.append("PLAN MODE is on: do not modify anything (write_file is blocked). Investigate with "
                     "read_file and read-only commands, then reply with a numbered step-by-step plan for the user to approve.")
    if skills:
        parts.append("Skills (load one with use_skill when it fits the task):\n" +
                     "\n".join("- %s: %s" % (s["name"], s["description"]) for s in skills.values()))
    if os.path.isfile("AGENTS.md"):
        try:
            with open("AGENTS.md", encoding="utf-8", errors="replace") as f:
                parts.append("Project instructions from AGENTS.md:\n" + f.read())
        except OSError:
            pass
    return {"role": "system", "content": "\n\n".join(parts)}


# Call the model, run requested tools, repeat until it answers in text. Mutates messages.
def run_agent(messages, depth=0):
    with_subagent = depth == 0
    for _ in range(MAX_STEPS):
        _check_cancel()
        compact(messages)
        with ui.thinking("Thinking…" if depth == 0 else "Subagent thinking…"):
            data = call_llm(messages, tools.schemas(with_subagent))
        _check_cancel()  # shortcut: an in-flight HTTP call can't be aborted, its reply is dropped here
        try:
            msg = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError):
            raise LLMError("Error: unexpected response from the API: %s" % json.dumps(data)[:300])
        ui.usage(data.get("usage"))

        calls = msg.get("tool_calls")
        entry = {"role": "assistant", "content": msg.get("content")}
        if calls:
            entry["tool_calls"] = calls
        messages.append(entry)
        if not calls:
            return msg.get("content") or ""
        ui.say(msg.get("content"))  # text the model wrote alongside its tool calls

        for call in calls:
            _check_cancel()
            fn = call.get("function") or {}
            name = fn.get("name", "")
            args, err = tools.parse_args(fn.get("arguments"))
            ui.tool_call(name, args, indent=depth)
            if err:
                result = err
            elif name == "run_subagent" and with_subagent:
                result = run_subagent(str(args.get("task", "")), depth + 1)
            else:
                result = tools.dispatch(name, args)
            ui.tool_result(name, args, result, indent=depth)
            messages.append({"role": "tool", "tool_call_id": call.get("id"), "content": result})
    return "Stopped: reached the limit of %d steps without a final answer." % MAX_STEPS


# esc / ctrl+c in the chat bar: abort the turn the same way a real Ctrl+C would (main rolls it back).
def _check_cancel():
    if ui.cancel.is_set():
        raise KeyboardInterrupt


def run_subagent(task, depth):
    if not task.strip():
        return "Error: run_subagent needs a non-empty task."
    fresh = [system_prompt(skills_mod.find_skills()), {"role": "user", "content": task}]
    return tools.cut(run_agent(fresh, depth=depth))


# -- compaction -------------------------------------------------------------

def estimate_tokens(messages):
    return len(json.dumps(messages, ensure_ascii=False)) // 4  # shortcut: ~4 chars/token, fine for a budget check


def context_limit():
    try:
        return max(1, int(os.environ.get("LLM_CONTEXT_LIMIT") or 100000))
    except ValueError:
        return 100000


# If the history is over LLM_CONTEXT_LIMIT, summarise everything before the newest user message.
def compact(messages):
    if estimate_tokens(messages) <= context_limit():
        return
    users = [i for i, m in enumerate(messages) if m.get("role") == "user"]
    if not users or users[-1] <= 1:
        return  # nothing older than the newest user message to compact
    last_user = users[-1]
    old = messages[1:last_user]
    if len(old) <= 2 and str(old[0].get("content", "")).startswith(SUMMARY_PREFIX):
        return  # only the previous summary is left; re-summarising it every step would just burn calls
    if summarise(messages, last_user):
        ui.info("(history compacted: %d messages summarised)" % len(old))


# Replace messages[1:end] with a summary pair. Returns False (history untouched) if the model gave no summary.
def summarise(messages, end, focus=""):
    old = messages[1:end]
    transcript = "\n".join("%s: %s" % (m.get("role"), m.get("content") or json.dumps(m.get("tool_calls")))
                           for m in old)
    instructions = ("Summarise this conversation between a user and a coding assistant. "
                    "Keep facts, decisions, file names and open tasks. Be brief.")
    if focus:
        instructions += " Pay special attention to: " + focus
    request = [{"role": "system", "content": instructions}, {"role": "user", "content": transcript[-40000:]}]
    with ui.thinking("Compacting history…"):
        data = call_llm(request)
    try:
        summary = (data["choices"][0]["message"].get("content") or "").strip()
    except (KeyError, IndexError, TypeError, AttributeError):
        summary = ""
    if not summary:
        return False
    messages[1:end] = [
        {"role": "user", "content": SUMMARY_PREFIX + summary},
        {"role": "assistant", "content": "Understood, I have the context."},
    ]
    return True
