# Zyhpr harness - a terminal coding agent.
import os
import sys

import agent
import skills as skills_mod
import tools
import ui
from llm import LLMError

COMMANDS = [("/help", "show this help"), ("/clear", "forget the conversation"), ("/exit", "quit")]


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
    def __init__(self):
        self.skills = skills_mod.find_skills()
        self.messages = [agent.system_prompt(self.skills)]

    # Process one user line. Returns "exit", "unknown", "error" or None.
    def handle(self, line):
        if line.startswith("/"):
            name, _, args = line[1:].partition(" ")
            if name == "exit":
                return "exit"
            if name == "clear":
                self.messages[:] = [self.messages[0]]
                ui.info("Conversation cleared.")
                return None
            if name == "help":
                ui.help(COMMANDS, self.skills)
                return None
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
            return None
        except LLMError as e:
            ui.error(str(e))
        except KeyboardInterrupt:
            ui.info("(interrupted)")
        del self.messages[checkpoint:]  # drop the half-finished turn so the history stays valid
        return "error"


def main(argv):
    here = os.path.dirname(os.path.abspath(__file__))
    # Never load the worked-on project's .env: an untrusted repo could redirect LLM_BASE_URL and steal the key.
    load_dotenv(os.path.join(here, ".env"))          # Zyhpr harness/.env (your key lives here)
    load_dotenv(os.path.join(here, "..", ".env"))    # repo root, as in docs/setup.md
    prompt, tools.AUTO_YES = parse_argv(argv)
    if not os.environ.get("LLM_BASE_URL") or not os.environ.get("LLM_MODEL"):
        ui.error("Error: please set LLM_BASE_URL and LLM_MODEL in \"%s\"." % os.path.join(here, ".env"))
        return 1
    if "your_key_here" in os.environ.get("LLM_API_KEY", ""):
        ui.error("Error: LLM_API_KEY is still the placeholder. Paste your real key into \"%s\"."
                 % os.path.join(here, ".env"))
        return 1

    session = Session()
    if prompt is not None:
        return 0 if session.handle(prompt) in (None, "exit") else 1

    ui.banner(os.environ["LLM_MODEL"], os.getcwd(), len(session.skills))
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


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as e:  # last resort: never show a stack trace
        print("Error: %s: %s" % (type(e).__name__, e), file=sys.stderr)
        sys.exit(1)
