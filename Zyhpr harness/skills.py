# Skills: <folder>/SKILL.md with a `---` key: value header, loaded on demand.
import json
import os

SKILLS_DIR = "skills"
EXTRA_DIRS = []  # absolute folders added with /skills add
CONFIG = os.path.join(os.path.expanduser("~"), ".zyhpr", "skill_dirs.json")


# Return {name: {"name", "description", "folder", "body"}}. The project's skills/ wins on a name clash.
def find_skills():
    skills = {}
    for root in [SKILLS_DIR] + EXTRA_DIRS:
        for name, skill in scan(root).items():
            skills.setdefault(name, skill)
    return skills


# Skills in one folder: either the folder is a skill itself (has SKILL.md) or it holds skill folders.
def scan(root):
    if os.path.isfile(os.path.join(root, "SKILL.md")):
        folders = [root]
    elif os.path.isdir(root):
        folders = [os.path.join(root, f) for f in sorted(os.listdir(root))]
    else:
        return {}
    skills = {}
    for folder in folders:
        try:
            with open(os.path.join(folder, "SKILL.md"), encoding="utf-8") as f:
                header, body = _parse(f.read())
        except (OSError, UnicodeDecodeError):
            continue
        name = header.get("name") or os.path.basename(folder)
        skills[name] = {
            "name": name,
            "description": header.get("description", ""),
            "folder": folder.replace("\\", "/"),  # "skills/x" for project skills, absolute for added folders
            "body": body.strip(),
        }
    return skills


def load_dirs():
    try:
        with open(CONFIG, encoding="utf-8") as f:
            dirs = json.load(f)
        return [d for d in dirs if isinstance(d, str)] if isinstance(dirs, list) else []
    except (OSError, ValueError):
        return []


def save_dirs():
    os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
    with open(CONFIG, "w", encoding="utf-8") as f:
        json.dump(EXTRA_DIRS, f, indent=2)


def _parse(text):
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    header = {}
    for i, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            return header, "\n".join(lines[i + 1:])
        key, sep, value = line.partition(":")
        if sep:
            header[key.strip()] = value.strip().strip('"').strip("'")
    return {}, text  # no closing ---: treat the whole file as the body


# The text sent to the model when a skill is loaded.
def render(skill, args=""):
    body = skill["body"]
    if "$ARGUMENTS" in body:
        body = body.replace("$ARGUMENTS", args)
    elif args:
        body += "\n\nARGUMENTS: " + args
    return "Skill folder: %s\n\n%s" % (skill["folder"], body)
