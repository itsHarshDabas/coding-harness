# Tool schemas, implementations and dispatch. Every tool returns a string and never raises.
import json
import os
import signal
import subprocess
import time

import skills as skills_mod
import ui

MAX_RESULT = 10000
MODES = ("code", "auto", "plan")
MODE = "code"  # code: ask before write/run · auto: approve all (--yes) · plan: write_file blocked


def _schema(tool_name, description, /, **params):  # positional-only: use_skill has a "name" param
    return {
        "type": "function",
        "function": {
            "name": tool_name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {k: {"type": "string", "description": v} for k, v in params.items()},
                "required": list(params),
            },
        },
    }


SCHEMAS = [
    _schema("read_file", "Read a text file from the project and return its contents.",
            path="File path, relative to the project folder."),
    _schema("write_file", "Create or overwrite a file with the given content. Missing folders are created.",
            path="File path, relative to the project folder.", content="The full new file content."),
    _schema("run_command", "Run a shell command in the project folder. Returns exit code, stdout and stderr.",
            command="The shell command to run."),
    _schema("use_skill", "Load a skill's instructions by name (see the skills list in the system prompt).",
            name="The skill name."),
]
SUBAGENT_SCHEMA = _schema(
    "run_subagent",
    "Hand a self-contained task to a helper agent with a fresh, empty conversation. "
    "Returns only its final answer. Use it for big side tasks that would clutter this conversation.",
    task="A complete description of the task; the helper sees nothing else.")


def schemas(with_subagent):
    return SCHEMAS + ([SUBAGENT_SCHEMA] if with_subagent else [])


def cut(text):
    if len(text) <= MAX_RESULT:
        return text
    return text[:MAX_RESULT] + "\n[output truncated: %d more characters]" % (len(text) - MAX_RESULT)


# -- implementations --------------------------------------------------------

def read_file(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def write_file(path, content):
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(content)
    return "Wrote %d characters to %s" % (len(content), path)


def run_command(command):
    timeout = float(os.environ.get("LLM_COMMAND_TIMEOUT") or 30)
    if os.name == "nt":
        group = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    else:
        group = {"start_new_session": True}
    # stdin=DEVNULL: the command must never eat the user's chat/permission lines
    proc = subprocess.Popen(command, shell=True, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, **group)
    deadline = time.monotonic() + timeout
    try:
        while True:  # short waits so esc in the chat bar can stop the command too
            try:
                out, err = proc.communicate(timeout=min(0.2, max(0.01, deadline - time.monotonic())))
                break
            except subprocess.TimeoutExpired:
                if ui.cancel.is_set() or time.monotonic() >= deadline:
                    _kill_tree(proc)
                    try:
                        proc.communicate(timeout=5)
                    except subprocess.TimeoutExpired:
                        pass
                    if ui.cancel.is_set():
                        raise KeyboardInterrupt
                    return "Error: command timed out after %g seconds and was stopped." % timeout
    except KeyboardInterrupt:
        _kill_tree(proc)  # its own process group doesn't get Ctrl+C, so stop it before giving up the turn
        raise
    return "exit code: %d\nstdout:\n%s\nstderr:\n%s" % (
        proc.returncode, out.decode("utf-8", errors="replace"), err.decode("utf-8", errors="replace"))


def _kill_tree(proc):
    # Killing only the shell leaves its children holding our pipes open, so kill the whole tree.
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        proc.kill()


def use_skill(name):
    found = skills_mod.find_skills()
    if name not in found:
        return "Error: unknown skill %r. Available skills: %s" % (name, ", ".join(found) or "none")
    return skills_mod.render(found[name])


IMPLS = {"read_file": read_file, "write_file": write_file, "run_command": run_command, "use_skill": use_skill}
NEEDS_PERMISSION = {"write_file", "run_command"}


# Arguments arrive as a JSON string. Return (dict, error_message_or_None).
def parse_args(raw):
    try:
        args = json.loads(raw) if isinstance(raw, str) and raw.strip() else (raw or {})
    except ValueError as e:
        return {}, "Error: arguments are not valid JSON (%s)" % e
    if not isinstance(args, dict):
        return {}, "Error: arguments must be a JSON object"
    return args, None


def dispatch(name, args):
    if name not in IMPLS:
        return "Error: unknown tool %r. Available tools: %s" % (name, ", ".join(IMPLS))
    params = SCHEMAS[[s["function"]["name"] for s in SCHEMAS].index(name)]["function"]["parameters"]["required"]
    missing = [p for p in params if p not in args]
    if missing:
        return "Error: missing argument(s) for %s: %s" % (name, ", ".join(missing))
    if MODE == "plan" and name == "write_file":
        return "Error: plan mode is on, so files can't be changed. Present your plan to the user instead."
    if name in NEEDS_PERMISSION and MODE != "auto" and not ui.confirm(name, args):
        return "Permission denied: the user denied this %s call. Do not retry it; ask the user what to do instead." % name
    try:
        return cut(IMPLS[name](**{p: str(args[p]) for p in params}))
    except Exception as e:  # a tool must never crash the loop
        return cut("Error: %s: %s" % (type(e).__name__, e))
