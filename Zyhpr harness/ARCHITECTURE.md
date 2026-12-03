# Zyhpr harness: architecture, functions, Q&A

A terminal coding agent in Python. The model only reads and writes text; this program runs the loop
around it, executes the tools it asks for, and asks you before anything risky.

## 1. Architecture

```
            you (terminal)
               │  lines / answers
               ▼
  main.py ── Session ──► agent.py ── run_agent loop ──► llm.py ──HTTP──► provider (NIM, Groq, …)
     │          │             │                                   ◄── reply (text or tool_calls)
     │          │             └──► tools.py ── read_file / write_file / run_command / use_skill
     │          │                        │            └─ permission ─► ui.confirm
     │          ├─ sessions.py (save / resume chats)         skills.py (SKILL.md files)
     │          └─ providers.py (saved providers + keys)
     └─ ui.py: everything you see (rich output, chat bar, spinner, prompts)
```

| File | Job | Lines (approx.) |
|---|---|---|
| `main.py` | Starts up, reads `.env`, parses `-p` / `--yes`, runs chat mode, handles every slash command | 370 |
| `agent.py` | The agent loop, system prompt, subagents, compaction | 150 |
| `llm.py` | The single HTTP call to `/chat/completions` (urllib, no SDK) | 75 |
| `tools.py` | Tool schemas, the 4 tools, argument parsing, permission gate, output cutting | 165 |
| `skills.py` | Finds `skills/*/SKILL.md`, parses the header, fills `$ARGUMENTS` | 55 |
| `sessions.py` | Saves chats to `~/.zyhpr/sessions/`, lists and loads them | 60 |
| `providers.py` | Saved providers in `~/.zyhpr/providers.json`, presets, switching | 45 |
| `ui.py` | The only file that imports rich / prompt_toolkit; fancy and plain output | 470 |

### One turn, step by step

1. You type a line. `main.live_chat` hands it to a worker thread; the chat bar stays at the bottom.
2. `Session.handle` checks for a slash command. Plain text becomes `{"role": "user", ...}` in `messages`.
3. `agent.run_agent` loops (max 20 steps):
   1. `compact` summarises old history if it's over `LLM_CONTEXT_LIMIT`.
   2. `llm.call_llm` sends **all** messages + tool schemas.
   3. No `tool_calls` in the reply → that text is the answer. Done.
   4. Otherwise: append the assistant message exactly as received, run each tool through
      `tools.dispatch`, append one `{"role": "tool", "tool_call_id": ...}` per call, loop again.
4. `ui.answer` prints the answer; the session is saved.

### Two display modes

- **Plain** (stdout/stdin piped, e.g. the tests): plain lines, answer on stdout, traces on stderr,
  permission = `y`/`yes` on the next stdin line.
- **Fancy / live** (a real terminal): rich panels, `●` tool lines, diff previews, a fixed chat bar
  with spinner and status bar (prompt_toolkit), turns in a background thread.

The agent code never knows which mode is on; it only calls `ui.*` functions.

## 2. Functions

### main.py
| Function | What it does |
|---|---|
| `load_dotenv(path)` | Reads `KEY=VALUE` lines; never overrides a variable that's already set |
| `parse_argv(argv)` | Returns `(prompt, yes)` from `-p "..."` and `--yes` in any order |
| `main(argv)` | Loads config, checks it, then runs one-shot (`-p`) or chat mode |
| `live_chat(session)` | Fixed-chat-bar loop: prompt in main thread, turns in a worker, queueing, Esc/Ctrl+C |
| `Session.handle(line)` | Routes `/exit /clear /help /compact /provider /mode /effort /settings /sessions /resume /<skill>` or a normal message |
| `Session.turn(text)` | Adds the user message, runs the agent, prints the answer; on error/interrupt rolls the turn back |
| `Session.compact(focus)` | `/compact`: summarise the whole conversation now |
| `Session.provider(args)` / `ask_provider` | `/provider` list, add (asks URL, hidden key, model), use, remove |
| `Session.set_mode` / `cycle_mode` | `code` / `auto` / `plan`; Shift+Tab cycles |
| `Session.set_effort(level)` | Sets `reasoning_effort` (off/low/medium/high) |
| `Session.settings(args)` | Shows or changes timeouts and context limit for this session |
| `Session.resume(sid)` | Loads a saved chat back into `messages` |
| `Session.status()` / `context_pct()` | Text of the bottom bar; how full the context is |

### agent.py
| Function | What it does |
|---|---|
| `system_prompt(skills)` | Role, rules, working folder, skill list (names + descriptions only), plan-mode note, `AGENTS.md` |
| `run_agent(messages, depth)` | **The agent loop** (above). `depth > 0` = subagent, which gets no `run_subagent` tool |
| `run_subagent(task, depth)` | Fresh history `[system, task]`, runs its own loop, returns only the final answer |
| `estimate_tokens(messages)` | ~characters / 4 |
| `context_limit()` | `LLM_CONTEXT_LIMIT`, default 100,000 |
| `compact(messages)` | Auto: over the limit → summarise everything before the newest user message |
| `summarise(messages, end, focus)` | One extra LLM call; replaces old messages with a summary pair. Empty summary = history untouched |
| `_check_cancel()` | Stops the turn if Esc / Ctrl+C was pressed |

### llm.py
| Function | What it does |
|---|---|
| `call_llm(messages, tools)` | POST `<LLM_BASE_URL>/chat/completions` with `Authorization: Bearer <key>`. Retries 429 for ≤ 5 s total; retries once without `reasoning_effort` if the provider rejects it; turns every failure into `LLMError` |
| `_error_message(e)` | Pulls the provider's error message out of the response body |

### tools.py
| Function | What it does |
|---|---|
| `schemas(with_subagent)` | The JSON tool definitions sent with every request |
| `read_file(path)` | Returns file text (no permission needed) |
| `write_file(path, content)` | Creates folders, replaces the file (permission needed) |
| `run_command(command)` | Shell command in the project folder; returns exit code + stdout + stderr; timeout, Esc and output limit (permission needed) |
| `_kill_tree(proc)` | Kills the command *and its children* (`taskkill /T` on Windows) |
| `use_skill(name)` | Returns the skill's folder path + instructions |
| `parse_args(raw)` | JSON string → dict, or an error message |
| `dispatch(name, args)` | Unknown tool / missing args → `Error`; plan mode blocks writes; asks permission; runs the tool; never raises; cuts to 10,000 chars |
| `cut(text)` | Truncates long results with a note |

### skills.py, sessions.py, providers.py
| Function | What it does |
|---|---|
| `skills.find_skills()` | Project `skills/` plus folders added with `/skills add`; the project wins on a name clash |
| `skills.scan(root)` | Skills in one folder: the folder itself (has `SKILL.md`) or its subfolders |
| `skills.load_dirs / save_dirs` | Added folders, saved in `~/.zyhpr/skill_dirs.json` |
| `skills._parse(text)` | Splits the `---` header (`name:`, `description:`) from the body, no YAML library |
| `skills.render(skill, args)` | `Skill folder: skills/x` + body, with `$ARGUMENTS` filled in or `ARGUMENTS: …` appended |
| `sessions.new_id / save / list_here / load` | Chat files in `~/.zyhpr/sessions/`, owner-only, write-then-rename, ids can't escape the folder |
| `providers.load / save / apply` | Provider file (owner-only); `apply` sets the `LLM_*` env vars that `llm.py` reads on every call |

### ui.py (main ones)
| Function | What it does |
|---|---|
| `read_line()` / `_main_prompt()` | Plain stdin line, or the fixed chat bar (history, Shift+Tab, Esc, status bar) |
| `confirm(name, args)` | Permission question: diff/command panel with 1/2/3 options, or plain `y/N` |
| `ask(question, secret)` | Free-text question; `secret` hides input and keeps it out of history |
| `thinking(label)` | Spinner with elapsed seconds |
| `tool_call` / `tool_result` | `● Bash(cmd)` and `⎿ result` lines |
| `say` / `answer` / `usage` | Model text, final answer (Markdown), token totals |
| `help` / `settings` / `sessions` / `providers` | Tables for those commands |
| `interrupt()` | Sets the cancel flag checked by the agent loop and `run_command` |
| `_visible(value)` | Escapes control characters so a command can't hide itself in a prompt |

## 3. Safety decisions

- `write_file` and `run_command` ask first; "no" sends `denied` to the model instead of stopping.
- The approval prompt shows the **full** command / file content, with control characters escaped.
- Commands get no stdin (they can't steal your answers), a timeout, and the whole process tree is killed.
- The project's own `.env` is never loaded: a cloned repo could otherwise point `LLM_BASE_URL` at its
  own server and receive your key.
- Keys live in `.env` (git-ignored) or `~/.zyhpr/providers.json` (owner-only); never printed.
- Plan mode blocks writes; `auto` mode / `--yes` is the only way to skip questions.

## 4. Questions and answers

### Phase 0: Talking to the LLM
**What does the program send?** A `POST` to `<LLM_BASE_URL>/chat/completions`. Headers: `Content-Type: application/json`,
`Authorization: Bearer <key>`, a `User-Agent`. Body: JSON with `model`, `messages`, `tools` (and `reasoning_effort` if set).

**What does "stateless" mean?** The API remembers nothing between requests. To chat, we resend the whole history every time,
so requests grow and cost more tokens each turn.

**What is a token?** A piece of a word (~4 characters). You pay and wait per token, and the context window has a maximum,
so long histories get slow, expensive and eventually rejected.

**Why an environment variable for the key?** So it's never in the code or in git. `.env` is git-ignored, and real
environment variables always win over `.env`.

**stdout vs stderr?** stdout is the program's real output (the answer); stderr is for logs. Token counts go to stderr so
anyone piping the answer gets only the answer.

### Phase 1: Tools
**Does the model read the file?** No. It asks for `read_file("notes.txt")`; our program opens the file and sends the text
back as a `tool` message.

**What's in a tool definition?** `name`, `description`, and a JSON Schema of the parameters. The description is how the
model decides *when* to use it.

**What's in `messages` the first time and the second time?** First: system + user. Second: system + user + the assistant's
`tool_calls` message (copied exactly) + one `tool` message per call with the result.

**What is `tool_call_id` for?** It links each result to the call that asked for it. With two calls in one reply, the model
couldn't otherwise tell which result is which.

**Why return an error instead of crashing?** The model can read the error and fix its mistake (wrong path, missing argument).
A crash ends the whole task.

**Who decides no tool is needed for "2+2"?** The model. It replies with plain text and no `tool_calls`, which ends the loop.

### Phase 2: The agent loop
**When does the loop stop?** When the model replies without `tool_calls` (the model decides), or after 20 steps (we decide),
or when you press Esc.

**How does the chat remember three turns ago?** `Session.messages` keeps every message, and the whole list is sent each turn.

**Why `MAX_STEPS`?** A confused model can call tools forever, burning tokens and money. 20 steps is plenty for real tasks.

**Unknown tool / missing file?** `dispatch` returns `Error: unknown tool …` or `Error: FileNotFoundError …` as the tool result;
the loop continues and the model corrects itself.

**What's in the system prompt?** Who it is, the working folder and OS (so paths and commands are right), how to use tools,
the permission rule, the skill list, plan-mode notes and `AGENTS.md`.

**Why aren't slash commands sent to the model?** They're instructions to the program (`/clear`, `/exit`), not to the model.
Sending them would waste tokens and the model can't clear our memory anyway. Skills (`/greet`) are the exception: they *are*
sent, as instructions.

### Phase 3: Write, run, stay safe
**Why stderr and the exit code?** Errors are what the model needs most to fix things: a failing test prints to stderr and
exits non-zero.

**Why cut long output?** Every result stays in the history and is resent each turn. A million lines would blow the context
window and make every later request slow and expensive.

**Which tools ask permission?** `write_file` and `run_command` change things. `read_file` and `use_skill` only read.

**Why send "denied" instead of stopping?** The model can try another way or ask you what you want. Stopping throws away
the whole task.

**What if there were no permission questions?** The model could run `rm -rf`, overwrite your files, or `curl … | sh` a
script from the internet. Models make mistakes, and a prompt in a file it reads could trick it.

**Why a time limit?** `python -m http.server`, `npm run dev`, `ping -t`, or an `input()` prompt would never finish and
the agent would hang. We kill the command (and its children) after 30 s by default.

### Phase 4: Skills
**What is progressive disclosure?** Only names and descriptions go in the system prompt; the full instructions are loaded
when needed. Twenty full skills in every request would waste tokens and distract the model.

**What happens when I type `/explain calc.py`?** `handle` finds the `explain` skill, `render` fills `$ARGUMENTS` with
`calc.py` and adds the folder path, that text is sent as a **user** message, then the normal loop runs (it will probably
`read_file("calc.py")`).

**What if the model uses a skill itself?** It calls the `use_skill` tool; the same text comes back as a **tool result**
instead of a user message. The model chose it, not you.

**How does a skill's script run?** The skill text says where its folder is and what to run; the model calls `run_command`
(from Phase 3), which asks your permission.

**Skill vs tool?** A tool is code our program runs (an action). A skill is instructions in a text file that teach the model
how to do a kind of task, possibly using tools.

**Show me the skill you wrote.** *(Write one in `skills/<name>/SKILL.md` before the evaluation and explain why it helps.)*

### Phase 5: Stretch goals
**Why does a subagent save tokens?** It does the messy work (many reads, long outputs) in its own fresh history, and only its
short final answer enters the main history.

**What does the main agent see?** Only the subagent's final answer, as the `run_subagent` tool result.

**What if subagents could start subagents?** Unlimited nesting: runaway cost and possible endless recursion. Subagents don't get
the `run_subagent` tool.

**`AGENTS.md` vs a skill?** `AGENTS.md` is always in the system prompt: project rules (style, test command). A skill is loaded
only when a task needs it.

**Why does history grow, and what happens when it's too big?** Every message and tool result is kept and resent. Past the limit,
`compact` summarises older messages with one extra LLM call; `/compact` does it on demand.

**What's lost when compacting?** Exact wording, full file contents and command output. We keep facts, decisions, file names and
open tasks (that's the summary instruction), and always keep the newest user message.

**Why must a tool call and its result stay together?** The API rejects a `tool` message without the matching assistant `tool_calls`
message, and the other way round. Compaction only cuts right before a **user** message, so a pair is never split.

### Questions about the extras
**Why does the UI run turns in a background thread?** So the chat bar can stay at the bottom and keep taking input (answers,
Esc, queued messages) while the model works.

**How does Esc stop a turn?** It sets a flag. The agent loop checks it between steps, `run_command` checks it every 0.2 s and
kills the process, and a waiting permission question is answered "no". A request already sent can't be aborted; its reply is
dropped.

**Why does the half-finished turn get removed after an error?** An assistant `tool_calls` message without its tool results would
make every later request invalid.

**Why not use the OpenAI SDK or LangChain?** The rules say to write the API call and the loop yourself, and doing it by hand shows
what those libraries hide: it's one JSON POST and a `for` loop.

**How do you know it works?** `python tests/run.py all 5` (57 tests against a fake model server), the `ui.py` self-check, and
manual runs against NVIDIA NIM.
