# Saved model providers (name -> base_url, api_key, model) in ~/.zyhpr/providers.json, readable by you only.
import json
import os
import re

PATH = os.path.join(os.path.expanduser("~"), ".zyhpr", "providers.json")
NAME = re.compile(r"^[a-z0-9_-]{1,30}$")
# name -> (base URL, a tool-capable default model); /provider add <name> pre-fills these
PRESETS = {
    "nvidia": ("https://integrate.api.nvidia.com/v1", "nvidia/nemotron-3.5-super-vl-120b-a12b"),
    "groq": ("https://api.groq.com/openai/v1", "openai/gpt-oss-120b"),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai", "gemini-2.5-flash"),
    "openrouter": ("https://openrouter.ai/api/v1", "openrouter/free"),
    "ollama": ("http://localhost:11434/v1", "qwen2.5-coder:7b"),
}


def load():
    try:
        with open(PATH, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("providers"), dict):
            return data
    except (OSError, ValueError):
        pass
    return {"active": None, "providers": {}}


# Owner-only: the file holds API keys. Write-then-rename so a crash can't corrupt it.
def save(data):
    folder = os.path.dirname(PATH)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    os.chmod(folder, 0o700)
    fd = os.open(PATH + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(PATH + ".tmp", PATH)


# llm.py reads these env vars on every request, so switching takes effect on the next call.
def apply(name, p):
    os.environ.update(LLM_BASE_URL=p["base_url"], LLM_API_KEY=p.get("api_key", ""), LLM_MODEL=p["model"],
                      ZYHPR_PROVIDER=name)
