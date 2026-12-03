# All terminal input/output. The only module that imports rich.
import contextlib
import json
import os
import sys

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


# -- input ----------------------------------------------------------------

# One line from the user, or None at EOF.
def read_line(prompt="› "):
    if FANCY:
        try:
            return console.input(Text(prompt, style="bold cyan"))
        except EOFError:
            return None
    line = sys.stdin.readline()
    return line.rstrip("\r\n") if line else None


# Ask before a risky tool runs. Only y/yes (any case) allows it; EOF or anything else denies.
def confirm(name, args):
    if FANCY:
        if name == "write_file":
            path = str(args.get("path", ""))
            lexer = Syntax.guess_lexer(path, code=str(args.get("content", "")))
            body = Syntax(str(args.get("content", "")), lexer, line_numbers=True, word_wrap=True)
            # Text (not a markup string) + absolute path, so a crafted path can't hide or restyle itself
            title = Text("write_file  " + _visible(os.path.abspath(path)))
            console.print(Panel(body, title=title, title_align="left", border_style="yellow"))
        elif name == "run_command":
            console.print(Panel(Text("$ " + _visible(args.get("command", "")), style="bold yellow"),
                                title="run_command", title_align="left", border_style="yellow"))
        answer = read_line("Allow %s? [y/N] " % name)
    else:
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


# -- output ---------------------------------------------------------------

def banner(model, cwd, skill_count):
    if FANCY:
        console.print(Rule(Text("Zyhpr harness", style="bold magenta")))
        console.print(Text("model %s · %s · %d skill(s) · /help for commands" % (model, cwd, skill_count), style="dim"))


@contextlib.contextmanager
def thinking(label="thinking…"):
    if FANCY:
        with console.status(Text(label, style="dim"), spinner="dots"):
            yield
    else:
        yield


def tool_call(name, args, indent=0):
    pad = "  " * indent
    if FANCY:
        console.print(Text("%s→ %s(%s)" % (pad, name, _short_args(args)), style="cyan"))
    else:
        print("%s-> %s(%s)" % (pad, name, _short_args(args)), file=sys.stderr)


def tool_result(result, indent=0):
    if not FANCY:
        return
    lines = result.splitlines() or [""]
    shown = "\n".join("  " * indent + "  " + l[:160] for l in lines[:3])
    if len(lines) > 3:
        shown += "\n%s  (+%d lines)" % ("  " * indent, len(lines) - 3)
    console.print(Text(shown, style="red dim" if result.startswith("Error") else "dim"))


def answer(text):
    text = text or ""
    if FANCY:
        console.print(Markdown(text) if text.strip() else Text("(empty reply)", style="dim"))
    else:
        print(text, flush=True)


def usage(data):
    if not data:
        return
    msg = "tokens: in %s · out %s" % (data.get("prompt_tokens", "?"), data.get("completion_tokens", "?"))
    if FANCY:
        console.print(Text(msg, style="dim"), justify="right")
    else:
        print(msg, file=sys.stderr)


def info(msg):
    if FANCY:
        console.print(Text(msg, style="yellow"))
    else:
        print(msg, flush=True)


def error(msg):
    if FANCY:
        console.print(Panel(Text(msg), border_style="red", title="error", title_align="left"))
    else:
        print(msg, file=sys.stderr, flush=True)


def help(commands, skills):
    if FANCY:
        table = Table(show_header=False, box=None, padding=(0, 2))
        for name, desc in commands:
            table.add_row(Text(name, style="bold cyan"), Text(desc))
        for s in skills.values():
            table.add_row(Text("/" + s["name"], style="bold green"), Text(s["description"]))
        console.print(Panel(table, title="commands", title_align="left"))
    else:
        for name, desc in commands:
            print("%s - %s" % (name, desc))
        if skills:
            print("Skills:")
            for s in skills.values():
                print("/%s - %s" % (s["name"], s["description"]))
        sys.stdout.flush()


def subagent(task, indent):
    if FANCY:
        console.print(Text("%s┌ subagent: %s" % ("  " * indent, task[:100]), style="magenta"))
    else:
        print("-> subagent: %s" % task[:100], file=sys.stderr)


# Full text with control characters (ESC, CR, ...) escaped so they can't rewrite the prompt.
def _visible(value):
    return "".join(c if c.isprintable() or c == " " else c.encode("unicode_escape").decode() for c in str(value))


def _short_args(args):
    s = json.dumps(args, ensure_ascii=False) if isinstance(args, dict) else str(args)
    return s if len(s) <= 120 else s[:117] + "..."


if __name__ == "__main__":
    # Self-check: plain mode must not eat [markup] or wrap long lines.
    import io
    FANCY = False
    buf, real = io.StringIO(), sys.stdout
    sys.stdout = buf
    long_line = "x" * 200
    answer("[bold]kept[/bold] " + long_line)
    sys.stdout = real
    assert buf.getvalue() == "[bold]kept[/bold] " + long_line + "\n", buf.getvalue()
    print("ui self-check ok")
