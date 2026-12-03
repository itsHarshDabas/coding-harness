# Saved chats: one JSON file per session in ~/.zyhpr/sessions, listed per project folder.
import json
import os
import time

DIR = os.path.join(os.path.expanduser("~"), ".zyhpr", "sessions")


def new_id():
    return time.strftime("%Y%m%d-%H%M%S")


# Save everything except the system prompt (it's rebuilt on resume). Write-then-rename so a crash can't corrupt it.
def save(sid, messages):
    # Owner-only: chats can hold file contents and command output (no-op on Windows, where the profile is private)
    os.makedirs(DIR, mode=0o700, exist_ok=True)
    os.chmod(DIR, 0o700)
    path = os.path.join(DIR, sid + ".json")
    fd = os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"id": sid, "cwd": os.getcwd(), "updated": time.time(), "messages": messages[1:]}, f)
    os.replace(path + ".tmp", path)


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("messages"), list):
            return data
    except (OSError, ValueError):
        pass
    return None


# Sessions saved from the current folder, newest first: [{"id", "updated", "turns", "title"}].
def list_here():
    if not os.path.isdir(DIR):
        return []
    rows = []
    for name in os.listdir(DIR):
        data = _read(os.path.join(DIR, name)) if name.endswith(".json") else None
        if not data or data.get("cwd") != os.getcwd():
            continue
        users = [m for m in data["messages"] if isinstance(m, dict) and m.get("role") == "user"]
        title = str(users[0].get("content") or "") if users else ""
        rows.append({"id": data.get("id", name[:-5]), "updated": data.get("updated", 0),
                     "turns": len(users), "title": " ".join(title.split())[:60]})
    return sorted(rows, key=lambda r: r["updated"], reverse=True)


# Messages of a saved session (without the system prompt), or None.
def load(sid):
    if not sid or os.sep in sid or "/" in sid or ".." in sid:
        return None  # ids are plain names; never let them point outside DIR
    data = _read(os.path.join(DIR, sid + ".json"))
    return [m for m in data["messages"] if isinstance(m, dict) and "role" in m] if data else None
