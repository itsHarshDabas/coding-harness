# Plan: TUI coding harness in Python + `rich`

Goal: build the harness described in `README.md` / `docs/phase-0..5.md`, passing
`python tests/run.py all` (and `5`), with a `rich`-based terminal UI on top.

## 1. Constraints from the codebase (non-negotiable)

From `docs/contract.md` and `tests/framework.py`:

- Started as `python harness/main.py` inside an empty temp folder (cwd = user's project).
- Env: `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, `LLM_COMMAND_TIMEOUT` (30), `LLM_CONTEXT_LIMIT`.
  `.env` never overrides an already-set variable (starter's `load_dotenv` already does this).
- Modes: `-p "prompt"` one-shot; no `-p` = chat reading **stdin line by line**; `--yes` anywhere.
- The answer must appear in **stdout** as a plain substring (tests: `"FINAL-..." in ctx.stdout`).
- Never print `Traceback (most recent call last)`. API errors → message with status code, exit != 0.
- 429: retry, total wait <= 5 s. Loop cap ~20 steps (tests fail above 50 requests).
- Tools (exact names/args): `read_file(path)`, `write_file(path, content)`,
  `run_command(command)`, `use_skill(name)`, optional `run_subagent(task)`.
  Errors return text containing `Error`; denials return text containing `denied`; cut results at ~10k chars.
- Permission answer = **next stdin line**; `y`/`yes` (any case) runs, anything else or EOF denies.
- Slash commands: `/exit`, `/clear`, `/help` (lists commands + skills), `/<skill> args`, else `Unknown command: /word`.
- Rules: libraries are allowed, but the API call and agent loop must be hand-written
  (keep `urllib` from the starter; no LangChain/OpenAI SDK).

## 2. The one design decision that matters

The tests pipe stdin/stdout. `rich` behaves differently there, and three things can break tests:

1. **Markup injection**: model text like `[bold]` or `[/x]` gets parsed as rich markup, which hides
   text or raises `MarkupError`. → Always print model/tool text with `markup=False`, or as `Text`/`Markdown`.
2. **Line wrapping**: when not a TTY, rich wraps at 80 columns, which can split an expected string.
   → In non-TTY mode print the final answer with plain `print()`, not a `rich` panel.
3. **Windows encoding**: a piped stdout on Windows is often cp1252, and box characters (`─`) raise
   `UnicodeEncodeError` → Traceback. → `sys.stdout.reconfigure(encoding="utf-8", errors="replace")` at start.

**Rule:** `fancy = sys.stdout.isatty() and sys.stdin.isatty()`.
- `fancy=True` (a human at a terminal): panels, spinner, syntax-highlighted diffs, prompts.
- `fancy=False` (tests, pipes): plain lines. Same logic, different printer.

All output goes through one small `ui.py`, so the agent code never knows which mode is active.

## 3. File layout (`harness/`)

```
harness/
  main.py      arg parsing, .env, mode selection, chat loop, slash commands   (~120 lines)
  llm.py       call_llm(): urllib POST, error handling, 429 retry            (~60)
  agent.py     run_agent(messages, tools): the loop, step cap, compaction    (~80)
  tools.py     tool schemas + implementations + dispatch + truncation        (~150)
  skills.py    find skills/*/SKILL.md, parse header, render $ARGUMENTS       (~60)
  ui.py        the only file that imports rich; fancy vs plain printers      (~120)
```

Start by copying `starter/python/main.py` → `harness/main.py`, and `harness.example.json` → `harness.json`.
Split into files only when `main.py` gets hard to read. One file is also fine for the evaluation.

## 4. TUI design (`ui.py`, fancy mode)

Use plain `rich` only (`Console`, `Panel`, `Markdown`, `Syntax`, `Status`, `Prompt`, `Table`, `Rule`).
Do not add `textual`. A scrolling REPL is what Claude Code looks like, and it keeps stdin
line-based, as the contract requires.

| Event | Fancy rendering | Plain rendering |
|---|---|---|
| Startup | Header `Rule` with model, cwd, skill count | nothing |
| User prompt | `Prompt.ask("[bold cyan]›")` | `input()` (no prompt text) |
| Waiting for LLM | `console.status("thinking…")` spinner | nothing |
| Tool call | dim line `→ read_file(path="a.txt")` | `-> read_file({...})` to stderr |
| Tool result | collapsed: first 3 lines + `(+N lines)` in dim | nothing |
| `write_file` permission | `Panel` with `Syntax(content)` (lexer from extension), then `Confirm` | `Allow write_file a.txt? [y/N]` + `input()` |
| `run_command` permission | `Panel` with `$ command` in yellow, then `Confirm` | same as above |
| Final answer | `Markdown(answer)` | `print(answer)` |
| Token usage | right-aligned dim `in 123 · out 45` | stderr |
| Errors | red `Panel("Error 401: …")` | `print("Error 401: …", file=sys.stderr)` |
| `/help` | `Table` of commands + skills | plain lines `/name - description` |

Permission prompts must read **one line from stdin** and treat EOF as "no". Wrap `input()`
in `try/except EOFError` in both modes. `rich.prompt.Confirm` re-asks on invalid input, which
breaks "anything else = deny", so use a custom `console.input()` + check instead.

Ctrl+C: catch `KeyboardInterrupt` in the chat loop. During a request, cancel that turn; at the
prompt, exit with code 0.

## 5. Build order (each step ends green on its tests)

| Step | Phase | Work | Verify |
|---|---|---|---|
| 0 | setup | copy starter, `harness.json`, `.env`; `pip install rich` | `python harness/main.py` |
| 1 | 0 | `-p`, HTTPError/URLError → message + exit 1, 429 retry <= 5 s, usage to stderr | `python tests/run.py 0` |
| 2 | 1 | `read_file` schema + impl, single tool round-trip (assistant msg copied exactly: role/content/tool_calls) | `run.py 1` |
| 3 | 2 | agent loop (cap 20), tool errors as `Error:` strings, system prompt, chat mode, `/exit` `/clear` `/help`, unknown command | `run.py 2` |
| 4 | — | **add `ui.py`**: move every print/input behind it; plain mode first, then fancy | `run.py 0 1 2` still green; try manually in a terminal |
| 5 | 3 | `write_file` (mkdirs), `run_command` (subprocess, shell, timeout, cut to 10k), permission via `ui.confirm` + `--yes` | `run.py 3` |
| 6 | 4 | skills scan, list in system prompt, `/skill args`, `use_skill` tool, `$ARGUMENTS`; copy `examples/skills` to try | `run.py 4`, then `run.py all` |
| 7 | 5 | `run_subagent` (fresh history, no recursion), `AGENTS.md` in system prompt, compaction over `LLM_CONTEXT_LIMIT` (chars/4 estimate, keep newest user msg) | `run.py 5` |
| 8 | — | try it against a real model in `examples/playground` (fix the bugs there) | manual |

UI goes in at step 4, not step 0. Getting the contract right first keeps the rich layer from
hiding test failures. After step 4, every new feature adds its fancy rendering in the same step.

## 6. Key implementation notes

- **Agent loop** (`agent.py`): `for step in range(20)`: call → if no `tool_calls`, return content;
  else append `{"role","content","tool_calls"}` exactly, run each call through `dispatch()`,
  append `{"role":"tool","tool_call_id","content"}`. After 20 steps return a "step limit reached" message.
- **dispatch()**: `json.loads(arguments)` inside try; unknown name → `Error: unknown tool`; any
  exception → `f"Error: {e}"`; then truncate to 10k with `"\n[...truncated N chars]"`.
- **run_command**: `subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=T,
  cwd=os.getcwd())`; on `TimeoutExpired` return `"Error: command timed out after T s"`.
  On Windows, decode with `errors="replace"`.
- **Skills**: parse the header by hand (`key: value` between `---` lines; no YAML library). Loaded text =
  `f"Skill folder: skills/{folder}\n\n{body}"` with `$ARGUMENTS` replaced or `ARGUMENTS: ...` appended.
- **Subagent**: call the same `run_agent()` with `[system, {"role":"user","content":task}]` and a tools
  list without `run_subagent`. In fancy mode, indent its trace under a `Panel(title="subagent")`.
- **Compaction**: before each call, if `sum(len(json.dumps(m)))/4 > limit`, summarize everything
  between the system message and the newest user message with one extra LLM call, and replace
  those messages with a single user message `"Summary of earlier conversation: …"`.

## 7. Testing

- `tests/run.py` is the main safety net. Run `python tests/run.py all` after every step, `-v` on failure.
- The tests only cover plain mode. Fancy mode needs a manual check in a real terminal:
  one chat, one denied write, one approved command, `/help`, a skill.
- One small self-check for `ui.py`: print a string containing `[bold]` and an 120-char line in
  plain mode and assert both come back unchanged (guards risks 1 and 2 in section 2).

## 8. Out of scope (add only if asked)

Streaming tokens, `edit_file`/`list_files` tools, a full-screen `textual` app, command history,
and multi-provider config. None of these are needed for the tests or the evaluation.
