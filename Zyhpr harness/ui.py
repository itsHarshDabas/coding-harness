# All terminal input/output. The only module that imports rich.
import contextlib
import difflib
import json
import os
import queue
import sys
import threading
import time

for _stream in (sys.stdout, sys.stderr):
    try:  # Windows pipes default to cp1252; box chars / model text must not crash us
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

try:
    from rich.console import Console
    from rich.markdown import Markdown
    from rich.panel import Panel
    from rich.rule import Rule
    from rich.syntax import Syntax
    from rich.table import Table
    from rich.text import Text
    HAVE_RICH = True
except ImportError:
    HAVE_RICH = False

try:  # fixed bottom chat bar + input history; without it the prompt falls back to rich's console.input
    from prompt_toolkit import PromptSession
    from prompt_toolkit.filters import Condition
    from prompt_toolkit.history import InMemoryHistory
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.patch_stdout import patch_stdout
    from prompt_toolkit.styles import Style
except ImportError:
    PromptSession = None

FANCY = HAVE_RICH and sys.stdin.isatty() and sys.stdout.isatty()
LIVE = FANCY and PromptSession is not None  # chat bar stays at the bottom; turns run in a worker thread
if LIVE:
    try:  # e.g. Git Bash/mintty on Windows has no console buffer: fall back to the plain rich prompt
        from prompt_toolkit.output import create_output
        create_output()
    except Exception:
        LIVE = False
# force_terminal: output passes through prompt_toolkit's stdout proxy, which rich can't detect as a TTY
console = Console(highlight=False, force_terminal=True) if FANCY else None
status = lambda: ""          # set by main: text of the bottom bar
on_shift_tab = lambda: None  # set by main: cycle the mode
cancel = threading.Event()   # set by esc / ctrl+c: the running turn stops at its next check
_prompt = None
_busy = None                 # (label, start time) while the model works, shown above the chat bar
_question = None             # set while a permission answer is awaited from the chat bar
_secret = False              # the awaited answer is a secret (API key): hide it and keep it out of history
_answers = queue.Queue()
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

ACCENT = "#2dd4bf"  # teal
# tool name -> (display name, argument shown in the call line)
LABELS = {"read_file": ("Read", "path"), "write_file": ("Write", "path"), "run_command": ("Bash", "command"),
          "use_skill": ("Skill", "name"), "run_subagent": ("Task", "task")}
ALWAYS_ALLOW = set()  # tools the user approved with "don't ask again" (fancy mode only)
_tokens = [0, 0]      # prompt / completion tokens for the current turn


# -- input ----------------------------------------------------------------

# One line from the user, or None at EOF. No prompt = the main chat prompt.
def read_line(prompt=None):
    if FANCY:
        try:
            if prompt is None:
                if LIVE:
                    return _main_prompt()
                console.print(Rule(style="dim"))
                prompt = "> "
            return console.input(Text(prompt, style="bold " + ACCENT))
        except EOFError:
            return None
    line = sys.stdin.readline()
    return line.rstrip("\r\n") if line else None


# The chat bar: spinner / question line, then "> " input, then the status bar. It never leaves the bottom;
# output from the worker thread prints above it (see live()). shift+tab cycles the mode, esc interrupts.
def _main_prompt():
    global _prompt
    if _prompt is None:
        keys = KeyBindings()

        @keys.add("s-tab")
        def _(event):
            on_shift_tab()
            event.app.invalidate()

        @keys.add("escape", eager=True)
        def _(event):
            interrupt()

        class History(InMemoryHistory):
            def append_string(self, string):
                if not _secret:
                    super().append_string(string)

        _prompt = PromptSession(key_bindings=keys, refresh_interval=0.1, history=History(), style=Style.from_dict({
            "prompt": "bold " + ACCENT, "busy": ACCENT, "hint": "#6b7280", "question": "bold #fbbf24",
            "bottom-toolbar": "noreverse bg:#0b2b28 " + ACCENT,
        }))
    return _prompt.prompt(_message, bottom_toolbar=_toolbar, is_password=Condition(lambda: _secret))


# A free-text question (e.g. while adding a provider). secret=True hides what is typed. "" if cancelled / EOF.
def ask(question, secret=False):
    global _secret
    if LIVE:
        _secret = secret
        try:
            return _ask(question).strip()
        finally:
            _secret = False
    if FANCY:
        try:
            return console.input(Text(question + ": ", style="bold " + ACCENT), password=secret).strip()
        except EOFError:
            return ""
    sys.stderr.write(question + ": ")
    sys.stderr.flush()
    return (read_line() or "").strip()


def _message():
    if _question:
        return [("class:question", "? " + _question + "\n"), ("class:prompt", "> ")]
    if _busy:
        label, start = _busy
        frame = SPINNER[int(time.monotonic() * 10) % len(SPINNER)]
        hint = "cancelling…" if cancel.is_set() else "esc to interrupt · messages you send now are queued"
        return [("class:busy", "%s %s " % (frame, label)),
                ("class:hint", "(%ds · %s)\n" % (time.monotonic() - start, hint)), ("class:prompt", "> ")]
    return [("class:prompt", "> ")]


def _toolbar():
    try:
        return " " + status()
    except Exception:  # status reads history the worker is appending to; never let the bar crash the prompt
        return ""


# Run the chat-bar loop body with all output redirected above the bar.
def live():
    return patch_stdout(raw=True)


# Stop the running turn: the agent loop, a running command and a pending permission question all check this.
def interrupt():
    cancel.set()
    if _question:
        _answers.put(None)


def question_pending():
    return _question is not None


def give_answer(line):
    _answers.put(line)


# Ask before a risky tool runs. Only y/yes (any case) allows it; EOF or anything else denies.
def confirm(name, args):
    if FANCY:
        if name in ALWAYS_ALLOW:
            return True
        title = LABELS.get(name, (name,))[0]
        if name == "write_file":
            path = str(args.get("path", ""))
            body, question = _write_preview(path, str(args.get("content", "")))
            # Text (not a markup string) + absolute path, so a crafted path can't hide or restyle itself
            head = Text(question + " " + _visible(os.path.abspath(path)) + "?", style="bold")
        else:
            body = Text("$ " + _visible(args.get("command", "")), style="bold")
            head = Text("Do you want to run this command?", style="bold")
        options = Text.assemble(
            ("❯ 1. ", ACCENT), "Yes\n",
            ("  2. ", "dim"), "Yes, and don't ask again for %s this session\n" % title,
            ("  3. ", "dim"), "No, tell the model what to do differently")
        console.print(Panel(_stack(body, Text(""), head, options), title=Text(" %s " % title, style="bold"),
                            title_align="left", border_style=ACCENT, padding=(0, 1)))
        answer = (_ask("choice [1/2/3]") if LIVE else read_line("  choice [1/2/3]: ") or "").strip().lower()
        if answer == "2":
            ALWAYS_ALLOW.add(name)
            return True
        return answer in ("1", "y", "yes")
    # Never truncate what the user is approving; escape control chars so nothing can hide.
    if name == "run_command":
        shown = "$ " + _visible(args.get("command", ""))
    else:
        content = str(args.get("content", ""))
        shown = "%s (%d chars):\n%s" % (_visible(args.get("path", "")), len(content),
                                        "\n".join(_visible(l) for l in content.split("\n")))
    sys.stderr.write("About to %s:\n%s\nAllow? [y/N] " % (name, shown))
    sys.stderr.flush()
    answer = read_line()
    return (answer or "").strip().lower() in ("y", "yes")


# Called from the worker thread: show the question in the chat bar and wait for the next line typed there.
def _ask(question):
    global _question
    while not _answers.empty():  # drop stale answers
        _answers.get_nowait()
    _question = question
    try:
        return "" if cancel.is_set() else (_answers.get() or "")
    finally:
        _question = None


# New file: highlighted content. Existing file: a red/green unified diff.
def _write_preview(path, content):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            old = f.read()
    except OSError:
        return Syntax(content, Syntax.guess_lexer(path, code=content), line_numbers=True, word_wrap=True), "Create"
    diff = "\n".join(difflib.unified_diff(old.splitlines(), content.splitlines(), "a/" + path, "b/" + path, lineterm=""))
    return Syntax(diff or "(no changes)", "diff", word_wrap=True), "Overwrite"


def _stack(*items):
    grid = Table.grid()
    for item in items:
        grid.add_row(item)
    return grid


# -- output ---------------------------------------------------------------

def banner(model, cwd, skill_count):
    if FANCY:
        body = Text.assemble(
            ("◆ ", ACCENT), ("Welcome to Zyhpr", "bold"), "\n\n",
            ("  /help for help · /clear to reset · esc to interrupt · shift+tab: mode\n\n", "dim"),
            ("  cwd:    ", "dim"), _visible(cwd), "\n",
            ("  model:  ", "dim"), _visible(model), "\n",
            ("  skills: ", "dim"), str(skill_count))
        console.print(Panel(body, border_style=ACCENT, expand=False, padding=(0, 1)))


# Spinner text that re-renders with the elapsed seconds, like "⠋ Thinking… (4s · ctrl+c to interrupt)".
class _Elapsed:
    def __init__(self, label):
        self.label, self.start = label, time.monotonic()

    def __rich__(self):
        return Text.assemble((self.label, ACCENT),
                             (" (%ds · ctrl+c to interrupt)" % (time.monotonic() - self.start), "dim"))


@contextlib.contextmanager
def thinking(label="Thinking…"):
    global _busy
    if LIVE:  # spinner lives in the chat bar, not in a rich Live region
        prev, _busy = _busy, (label, time.monotonic())
        try:
            yield
        finally:
            _busy = prev
    elif FANCY:
        with console.status(_Elapsed(label), spinner="dots", spinner_style=ACCENT):
            yield
    else:
        yield


def tool_call(name, args, indent=0):
    if FANCY:
        title, key = LABELS.get(name, (name, None))
        arg = _visible(args.get(key, "")) if key else _short_args(args)
        line = Text("    " * indent)
        line.append("● ", style="green")
        line.append(title, style="bold")
        line.append("(%s)" % (arg if len(arg) <= 100 else arg[:99] + "…"))
        console.print(line)
    else:
        print("%s-> %s(%s)" % ("  " * indent, name, _short_args(args)), file=sys.stderr)


# The "  ⎿  ..." line(s) under a tool call: a one-line summary, or the first lines of output.
def tool_result(name, args, result, indent=0):
    if not FANCY:
        return
    lines, style = _result_lines(name, args, result)
    pad = "    " * indent
    out = Text()
    for i, l in enumerate(lines):
        out.append(pad + ("  ⎿  " if i == 0 else "     ") + _visible(l)[:200] + "\n", style=style)
    console.print(out, end="")


def _result_lines(name, args, result):
    if result.startswith(("Error", "Permission denied")):
        return result.splitlines()[:3] or [result], "red"
    if name == "read_file":
        return ["Read %d lines" % len(result.splitlines())], "dim"
    if name == "use_skill":
        return ["Loaded skill %s" % args.get("name", "")], "dim"
    if name == "write_file":
        return [result], "dim"
    body = result.splitlines()
    style = "dim"
    if name == "run_command" and body:
        code = body[0].replace("exit code:", "").strip()
        body = [l for l in body[1:] if l.strip() and l not in ("stdout:", "stderr:")] or ["(no output)"]
        if code != "0":
            body.insert(0, "exit code " + code)
            style = "red"
    if len(body) > 4:
        body = body[:4] + ["… +%d lines" % (len(body) - 4)]
    return body or ["(empty)"], style


def _bullet(text):
    grid = Table.grid(padding=(0, 1))
    grid.add_row(Text("●"), Markdown(text) if text.strip() else Text("(empty reply)", style="dim"))
    console.print()
    console.print(grid)


# Model text that came with tool calls ("Let me run the tests"). Fancy only; plain stdout stays answer-only.
def say(text):
    if FANCY and text and text.strip():
        _bullet(text)


def answer(text):
    text = text or ""
    if FANCY:
        _bullet(text)
        if _tokens[0] or _tokens[1]:
            console.print(Text("  %d in · %d out tokens" % tuple(_tokens), style="dim"))
        _tokens[:] = [0, 0]
    else:
        print(text, flush=True)


def usage(data):
    if not data:
        return
    if FANCY:  # summed per turn and shown under the answer
        _tokens[0] += data.get("prompt_tokens") or 0
        _tokens[1] += data.get("completion_tokens") or 0
    else:
        print("tokens: in %s · out %s" % (data.get("prompt_tokens", "?"), data.get("completion_tokens", "?")),
              file=sys.stderr)


def info(msg):
    if FANCY:
        console.print(Text("  ⎿  " + msg, style="dim"))
    else:
        print(msg, flush=True)


def error(msg):
    if FANCY:
        console.print(Text("● " + msg, style="bold red"))
    else:
        print(msg, file=sys.stderr, flush=True)


def help(commands, skills):
    if FANCY:
        table = Table(show_header=False, box=None, padding=(0, 2))
        for name, desc in commands:
            table.add_row(Text(name, style="bold " + ACCENT), Text(desc, style="dim"))
        for s in skills.values():
            table.add_row(Text("/" + s["name"], style="bold green"), Text(s["description"], style="dim"))
        console.print(Panel(table, title=Text(" Commands ", style="bold"), title_align="left",
                            border_style="dim", expand=False))
    else:
        for name, desc in commands:
            print("%s - %s" % (name, desc))
        if skills:
            print("Skills:")
            for s in skills.values():
                print("/%s - %s" % (s["name"], s["description"]))
        sys.stdout.flush()


# rows: [(key, value, description)]
def settings(rows):
    if FANCY:
        table = Table(show_header=False, box=None, padding=(0, 2))
        for key, value, desc in rows:
            table.add_row(Text(key, style="bold " + ACCENT), Text(str(value), style="bold"), Text(desc, style="dim"))
        console.print(Panel(table, title=Text(" Settings ", style="bold"), title_align="left", border_style="dim",
                            subtitle=Text(" /settings <key> <value> · this session only ", style="dim"),
                            subtitle_align="left", expand=False))
    else:
        for key, value, desc in rows:
            print("%s = %s  (%s)" % (key, value, desc))
        sys.stdout.flush()


def skill_list(skills, extra_dirs):
    if not skills:
        info("No skills loaded. Put them in skills/<name>/SKILL.md or run /skills add <folder>")
    elif FANCY:
        table = Table(box=None, padding=(0, 2), header_style="dim")
        for col in ("skill", "description", "folder"):
            table.add_column(col)
        for s in skills.values():
            table.add_row(Text("/" + s["name"], style="bold " + ACCENT), Text(s["description"]),
                          Text(s["folder"], style="dim"))
        console.print(Panel(table, title=Text(" Skills ", style="bold"), title_align="left", border_style="dim",
                            subtitle=Text(" /skills add|remove <folder> ", style="dim"), subtitle_align="left",
                            expand=False))
    else:
        for s in skills.values():
            print("/%s - %s (%s)" % (s["name"], s["description"], s["folder"]))
    for d in extra_dirs:
        info("added folder: %s" % d)
    if not FANCY:
        sys.stdout.flush()


# saved: {name: {base_url, api_key, model}}. Keys are never shown, only whether one is set.
def providers(saved, active, current_model):
    if not saved:
        info("No saved providers. Add one: /provider add nvidia (or groq, gemini, openrouter, ollama, any name)")
        return
    rows = [(("● " if name == active else "  ") + name, p.get("model", ""), p.get("base_url", ""),
             "key set" if p.get("api_key") else "no key") for name, p in saved.items()]
    if FANCY:
        table = Table(box=None, padding=(0, 2), header_style="dim")
        for col in ("provider", "model", "base URL", "key"):
            table.add_column(col)
        for name, model, url, key in rows:
            table.add_row(Text(name, style="bold " + ACCENT), Text(model), Text(url, style="dim"), Text(key, style="dim"))
        console.print(Panel(table, title=Text(" Providers ", style="bold"), title_align="left", border_style="dim",
                            subtitle=Text(" /provider add|use|remove <name> · now: %s " % current_model, style="dim"),
                            subtitle_align="left", expand=False))
    else:
        for row in rows:
            print("  ".join(row))
        sys.stdout.flush()


# rows: [{"id", "updated", "turns", "title"}] newest first
def sessions(rows, current):
    if not rows:
        info("No saved sessions for this folder yet.")
        return
    if FANCY:
        table = Table(box=None, padding=(0, 2), header_style="dim")
        for col in ("id", "updated", "turns", "first message"):
            table.add_column(col)
        for r in rows[:20]:
            mark = " ●" if r["id"] == current else ""
            table.add_row(Text(r["id"] + mark, style="bold " + ACCENT),
                          time.strftime("%b %d %H:%M", time.localtime(r["updated"])), str(r["turns"]), Text(r["title"]))
        console.print(Panel(table, title=Text(" Sessions ", style="bold"), title_align="left", border_style="dim",
                            subtitle=Text(" /resume <id> ", style="dim"), subtitle_align="left", expand=False))
    else:
        for r in rows[:20]:
            print("%s  %d turns  %s" % (r["id"], r["turns"], r["title"]))
        sys.stdout.flush()


# Full text with control characters (ESC, CR, ...) escaped so they can't rewrite the prompt.
def _visible(value):
    return "".join(c if c.isprintable() or c == " " else c.encode("unicode_escape").decode() for c in str(value))


def _short_args(args):
    s = json.dumps(args, ensure_ascii=False) if isinstance(args, dict) else str(args)
    return s if len(s) <= 120 else s[:117] + "..."


if __name__ == "__main__":
    import io
    # Plain mode must not eat [markup] or wrap long lines.
    FANCY = False
    buf, real = io.StringIO(), sys.stdout
    sys.stdout = buf
    answer("[bold]kept[/bold] " + "x" * 200)
    sys.stdout = real
    assert buf.getvalue() == "[bold]kept[/bold] " + "x" * 200 + "\n", buf.getvalue()
    # Fancy mode renders every element without crashing, and "2" means always-allow.
    if HAVE_RICH:
        FANCY = True
        console = Console(width=100, file=io.StringIO(), force_terminal=True)
        banner("model", "/tmp", 2)
        with thinking():
            pass
        tool_call("run_command", {"command": "pytest -q"})
        tool_result("run_command", {}, "exit code: 1\nstdout:\na\nb\nc\nd\ne\nstderr:\n")
        tool_result("read_file", {}, "x\ny")
        usage({"prompt_tokens": 5, "completion_tokens": 2})
        answer("# hi [bold]")
        help([("/help", "h")], {"g": {"name": "g", "description": "[x]"}})
        error("API error 401")
        assert _result_lines("run_command", {}, "exit code: 1\nstdout:\n1\n2\n3\n4\n5\nstderr:\n")[0][-1] == "… +2 lines"
        console.input = lambda p: "2"
        assert confirm("run_command", {"command": "ls"}) and confirm("run_command", {"command": "rm x"})
        console.input = lambda p: "3"
        assert not confirm("write_file", {"path": "ui.py", "content": "new\n"})  # existing file -> diff preview
    print("ui self-check ok")
