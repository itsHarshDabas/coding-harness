# All terminal input/output. The only module that imports rich.
import contextlib
import difflib
import json
import os
import sys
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

FANCY = HAVE_RICH and sys.stdin.isatty() and sys.stdout.isatty()
console = Console(highlight=False) if FANCY else None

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
                console.print(Rule(style="dim"))
                prompt = "> "
            return console.input(Text(prompt, style="bold " + ACCENT))
        except EOFError:
            return None
    line = sys.stdin.readline()
    return line.rstrip("\r\n") if line else None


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
        answer = (read_line("  choice [1/2/3]: ") or "").strip().lower()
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
            ("  /help for help · /clear to reset · ctrl+c to interrupt\n\n", "dim"),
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
    if FANCY:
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
