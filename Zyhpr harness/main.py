# Zyhpr harness - a terminal coding agent.
import os
import sys
import threading

import agent
import providers
import sessions
import skills as skills_mod
import tools
import ui
from llm import LLMError

COMMANDS = [("/help", "show this help"), ("/clear", "forget the conversation"), ("/exit", "quit"),
            ("/compact [focus]", "summarise the conversation to free context, optionally keeping a focus"),
            ("/skills [add|remove <folder>]", "list skills, or load skills from another folder"),
            ("/provider [add|use|remove <name>]", "list, add or switch model providers (nvidia, groq, gemini, …)"),
            ("/mode [code|auto|plan]", "ask before changes · approve all · plan only (shift+tab cycles)"),
            ("/effort [off|low|medium|high]", "model reasoning effort"),
            ("/settings [key value]", "show or change settings for this session"),
            ("/sessions", "list saved chats for this folder"), ("/resume [id]", "continue a saved chat (default: latest)")]
EFFORTS = ("off", "low", "medium", "high")
# /settings key -> (env var, default, description); the code reads these env vars on every use
ENV_SETTINGS = {
    "command_timeout": ("LLM_COMMAND_TIMEOUT", "30", "seconds a run_command may take"),
    "request_timeout": ("LLM_REQUEST_TIMEOUT", "120", "seconds to wait for the model"),
    "context_limit": ("LLM_CONTEXT_LIMIT", "100000", "tokens before old history is summarised"),
}


# KEY=VALUE lines into os.environ. Never overrides an already-set variable.
def load_dotenv(path):
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def parse_argv(argv):
    prompt, yes, i = None, False, 0
    while i < len(argv):
        if argv[i] in ("--yes", "-y"):
            yes = True
        elif argv[i] == "-p" and i + 1 < len(argv):
            prompt = argv[i + 1]
            i += 1
        i += 1
    return prompt, yes


class Session:
    def __init__(self, save=False):
        self.skills = skills_mod.find_skills()
        self.messages = [agent.system_prompt(self.skills)]
        self.sid = sessions.new_id()
        self.save = save  # only interactive chats are saved

    # Process one user line. Returns "exit", "unknown", "error" or None.
    def handle(self, line):
        if line.startswith("/"):
            name, _, args = line[1:].partition(" ")
            args = args.strip()
            if name == "exit":
                return "exit"
            if name == "clear":
                self.messages[:] = [self.messages[0]]
                self.sid = sessions.new_id()
                ui.info("Conversation cleared.")
                return None
            if name == "help":
                ui.help(COMMANDS, self.skills)
                return None
            if name == "compact":
                return self.compact(args)
            if name == "provider":
                return self.provider(args)
            if name == "skills":
                return self.skills_cmd(args)
            if name == "mode":
                return self.set_mode(args)
            if name == "effort":
                return self.set_effort(args)
            if name == "settings":
                return self.settings(args)
            if name == "sessions":
                ui.sessions(sessions.list_here(), self.sid)
                return None
            if name == "resume":
                return self.resume(args)
            if name in self.skills:
                return self.turn(skills_mod.render(self.skills[name], args.strip()))
            ui.info("Unknown command: /%s (type /help)" % name)
            return "unknown"
        return self.turn(line)

    def turn(self, text):
        checkpoint = len(self.messages)
        self.messages.append({"role": "user", "content": text})
        try:
            ui.answer(agent.run_agent(self.messages))
            if self.save:
                try:
                    sessions.save(self.sid, self.messages)
                except OSError as e:
                    ui.info("(could not save session: %s)" % e)
            if self.context_pct() >= 80:
                ui.info("Context %d%% full - older messages get summarised at 100%%. /clear starts fresh."
                        % self.context_pct())
            return None
        except LLMError as e:
            ui.error(str(e))
        except KeyboardInterrupt:
            ui.info("(interrupted)")
        del self.messages[checkpoint:]  # drop the half-finished turn so the history stays valid
        return "error"

    # /compact [focus]: summarise the whole conversation now to free up context.
    def compact(self, focus):
        if len(self.messages) <= 3:
            ui.info("Nothing to compact yet.")
            return None
        before, count = agent.estimate_tokens(self.messages), len(self.messages) - 1
        try:
            done = agent.summarise(self.messages, len(self.messages), focus)
        except LLMError as e:
            ui.error(str(e))
            return "error"
        except KeyboardInterrupt:
            ui.info("(interrupted, history unchanged)")
            return "error"
        if not done:
            ui.info("The model returned an empty summary; history unchanged.")
            return "error"
        if self.save:
            try:
                sessions.save(self.sid, self.messages)
            except OSError as e:
                ui.info("(could not save session: %s)" % e)
        ui.info("Compacted %d messages: ~%s → ~%s tokens (context %d%%)"
                % (count, _k(before), _k(agent.estimate_tokens(self.messages)), self.context_pct()))
        return None

    # /skills, /skills add|remove <folder>
    def skills_cmd(self, args):
        sub, _, path = args.partition(" ")
        path = path.strip().strip('"').strip("'")
        if not sub:
            ui.skill_list(self.skills, skills_mod.EXTRA_DIRS)
            return None
        if sub not in ("add", "remove") or not path:
            ui.info("Usage: /skills add|remove <folder>")
            return None
        folder = os.path.abspath(os.path.expanduser(path))
        if sub == "add":
            found = skills_mod.scan(folder)
            if not found:
                ui.info("No SKILL.md found in %s or its subfolders." % folder)
                return None
            if folder not in skills_mod.EXTRA_DIRS:
                skills_mod.EXTRA_DIRS.append(folder)
        elif folder in skills_mod.EXTRA_DIRS:
            skills_mod.EXTRA_DIRS.remove(folder)
        else:
            ui.info("%s isn't an added skills folder. See /skills." % folder)
            return None
        try:
            skills_mod.save_dirs()
        except OSError as e:
            ui.info("(could not save skill folders: %s)" % e)
        self.skills = skills_mod.find_skills()
        self.messages[0] = agent.system_prompt(self.skills)  # the model sees the new skill list next turn
        if sub == "add":
            ui.info("Loaded %d skill(s) from %s: %s" % (len(found), folder, ", ".join("/" + n for n in found)))
        else:
            ui.info("Removed %s. %d skill(s) loaded." % (folder, len(self.skills)))
        return None

    # /provider, /provider add|use|remove <name>
    def provider(self, args):
        sub, _, name = args.partition(" ")
        name = name.strip().lower()
        data = providers.load()
        saved = data["providers"]
        if not sub:
            ui.providers(saved, os.environ.get("ZYHPR_PROVIDER"), os.environ.get("LLM_MODEL", ""))
            return None
        if sub not in ("add", "use", "remove") or not providers.NAME.match(name):
            ui.info("Usage: /provider add|use|remove <name>  (presets: %s)" % ", ".join(providers.PRESETS))
            return None
        if sub in ("use", "remove") and name not in saved:
            ui.info("No provider %r. Saved: %s" % (name, ", ".join(saved) or "none"))
            return None
        if sub == "add":
            entry = self.ask_provider(name, saved.get(name, {}))
            if not entry:
                return None
            saved[name] = entry
        if sub == "remove":
            del saved[name]
            if data.get("active") == name:
                data["active"] = None
        else:
            data["active"] = name
            providers.apply(name, saved[name])
        try:
            providers.save(data)
        except OSError as e:
            ui.error("Could not save providers: %s" % e)
            return "error"
        if sub == "remove":
            ui.info("Removed %s (the current session keeps its model until you switch)." % name)
        else:
            ui.info("Using %s · %s" % (name, saved[name]["model"]))
        return None

    # Asks for URL, key and model; Enter keeps the preset or saved value. Returns None if cancelled or invalid.
    def ask_provider(self, name, old):
        url0, model0 = providers.PRESETS.get(name, ("", ""))
        url0, model0 = old.get("base_url", url0), old.get("model", model0)
        url = ui.ask("Base URL" + (" [%s]" % url0 if url0 else "")) or url0
        if ui.cancel.is_set() or not url.startswith(("http://", "https://")):
            ui.info("Cancelled: the base URL must start with http:// or https://.")
            return None
        key = ui.ask("API key (hidden%s)" % (", Enter keeps the saved one" if old.get("api_key") else ""), secret=True)
        model = ui.ask("Model" + (" [%s]" % model0 if model0 else "")) or model0
        if ui.cancel.is_set() or not model:
            ui.info("Cancelled: a model name is needed.")
            return None
        return {"base_url": url.rstrip("/"), "api_key": key or old.get("api_key", ""), "model": model}

    def context_pct(self):
        return 100 * agent.estimate_tokens(self.messages) // agent.context_limit()

    # Bottom bar text.
    def status(self):
        used, limit = agent.estimate_tokens(self.messages), agent.context_limit()
        return "%s%s │ %s mode │ effort %s │ context %d%% (%s/%s) │ session %s │ shift+tab: mode · /help" % (
            os.environ.get("ZYHPR_PROVIDER", "") and os.environ["ZYHPR_PROVIDER"] + " · ",
            os.environ.get("LLM_MODEL", "?"), tools.MODE, os.environ.get("LLM_REASONING_EFFORT") or "off",
            self.context_pct(), _k(used), _k(limit), self.sid)

    def set_mode(self, mode, quiet=False):
        if mode not in tools.MODES:
            ui.info("Mode: %s. Use /mode code|auto|plan." % tools.MODE)
            return None
        tools.MODE = mode
        ui.ALWAYS_ALLOW.clear()  # "don't ask again" answers shouldn't outlive a mode change
        self.messages[0] = agent.system_prompt(self.skills)  # plan mode changes the instructions
        if not quiet:
            ui.info("Mode: %s" % mode)
        return None

    # From shift+tab: printing would garble the live prompt; the bottom bar shows the new mode.
    def cycle_mode(self):
        self.set_mode(tools.MODES[(tools.MODES.index(tools.MODE) + 1) % len(tools.MODES)], quiet=True)

    def set_effort(self, level):
        if level not in EFFORTS:
            ui.info("Effort: %s. Use /effort %s." % (os.environ.get("LLM_REASONING_EFFORT") or "off", "|".join(EFFORTS)))
        elif level == "off":
            os.environ.pop("LLM_REASONING_EFFORT", None)
            ui.info("Effort: off (model default)")
        else:
            os.environ["LLM_REASONING_EFFORT"] = level
            ui.info("Effort: %s" % level)
        return None

    def settings(self, args):
        key, _, value = args.partition(" ")
        value = value.strip()
        if not key:
            rows = [("mode", tools.MODE, "code · auto · plan (shift+tab cycles)"),
                    ("effort", os.environ.get("LLM_REASONING_EFFORT") or "off", " · ".join(EFFORTS))]
            rows += [(k, os.environ.get(var) or default, desc) for k, (var, default, desc) in ENV_SETTINGS.items()]
            ui.settings(rows)
        elif key == "mode":
            self.set_mode(value)
        elif key == "effort":
            self.set_effort(value)
        elif key in ENV_SETTINGS and value:
            try:
                number = float(value)
            except ValueError:
                number = 0
            if number <= 0:
                ui.info("%s must be a positive number." % key)
            else:
                os.environ[ENV_SETTINGS[key][0]] = str(int(number)) if key == "context_limit" else value
                ui.info("%s = %s (this session)" % (key, os.environ[ENV_SETTINGS[key][0]]))
        else:
            ui.info("Usage: /settings [mode|effort|%s] <value>" % "|".join(ENV_SETTINGS))
        return None

    def resume(self, sid):
        if not sid:
            others = [r for r in sessions.list_here() if r["id"] != self.sid]
            sid = others[0]["id"] if others else ""
        loaded = sessions.load(sid)
        if loaded is None:
            ui.info("No saved session %r for this folder. See /sessions." % sid if sid else "No saved sessions yet.")
            return None
        self.messages[1:] = loaded
        self.sid = sid
        ui.info("Resumed session %s (%d messages)" % (sid, len(loaded)))
        last = next((m.get("content") for m in reversed(loaded) if m.get("role") == "assistant" and m.get("content")), None)
        ui.say(last)
        return None


def _k(n):
    return "%.1fk" % (n / 1000) if n >= 1000 else str(n)


def main(argv):
    here = os.path.dirname(os.path.abspath(__file__))
    # Never load the worked-on project's .env: an untrusted repo could redirect LLM_BASE_URL and steal the key.
    shell_set = "LLM_BASE_URL" in os.environ  # a provider set in the shell (or by the tests) always wins
    load_dotenv(os.path.join(here, ".env"))          # Zyhpr harness/.env (your key lives here)
    load_dotenv(os.path.join(here, "..", ".env"))    # repo root, as in docs/setup.md
    saved = providers.load()
    if ui.FANCY and not shell_set and saved["providers"].get(saved.get("active")):
        providers.apply(saved["active"], saved["providers"][saved["active"]])
    if ui.FANCY:  # saved extras only in a real terminal, so piped runs (the tests) see just the project's skills
        skills_mod.EXTRA_DIRS[:] = skills_mod.load_dirs()
    prompt, yes = parse_argv(argv)
    tools.MODE = "auto" if yes else "code"
    if not os.environ.get("LLM_BASE_URL") or not os.environ.get("LLM_MODEL"):
        ui.error("Error: please set LLM_BASE_URL and LLM_MODEL in \"%s\"." % os.path.join(here, ".env"))
        return 1
    if "your_key_here" in os.environ.get("LLM_API_KEY", ""):
        ui.error("Error: LLM_API_KEY is still the placeholder. Paste your real key into \"%s\"."
                 % os.path.join(here, ".env"))
        return 1

    session = Session(save=prompt is None and ui.FANCY)
    if prompt is not None:
        return 0 if session.handle(prompt) in (None, "exit") else 1

    ui.status, ui.on_shift_tab = session.status, session.cycle_mode
    ui.banner(os.environ["LLM_MODEL"], os.getcwd(), len(session.skills))
    if ui.LIVE:
        return live_chat(session)
    while True:
        try:
            line = ui.read_line()
        except KeyboardInterrupt:
            return 0
        if line is None:
            return 0
        line = line.strip()
        if line and session.handle(line) == "exit":
            return 0


# Chat bar fixed at the bottom: the prompt runs non-stop in this thread, turns run in a worker thread
# and print above the bar. Lines typed while a turn runs answer its permission question or are queued.
def live_chat(session):
    lock, pending, state = threading.Lock(), [], {"busy": False}

    def work(line):
        while line is not None:
            ui.cancel.clear()
            try:
                session.handle(line)
            except Exception as e:  # never let a worker crash print a stack trace
                ui.error("Error: %s: %s" % (type(e).__name__, e))
            with lock:
                line = pending.pop(0) if pending else None
                state["busy"] = line is not None

    with ui.live():
        while True:
            try:
                line = ui.read_line()
            except KeyboardInterrupt:  # ctrl+c: interrupt a running turn, or quit when idle
                if state["busy"]:
                    ui.interrupt()
                    continue
                break
            if line is None:
                break
            line = line.strip()
            if ui.question_pending():
                ui.give_answer(line)
                continue
            if not line:
                continue
            if line == "/exit":
                break
            with lock:
                if state["busy"]:
                    pending.append(line)
                    ui.info("queued: %s" % line[:60])
                    continue
                state["busy"] = True
            threading.Thread(target=work, args=(line,), daemon=True).start()
        if state["busy"]:
            ui.interrupt()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as e:  # last resort: never show a stack trace
        print("Error: %s: %s" % (type(e).__name__, e), file=sys.stderr)
        sys.exit(1)
