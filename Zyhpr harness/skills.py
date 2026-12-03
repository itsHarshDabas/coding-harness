# Skills: skills/<folder>/SKILL.md with a `---` key: value header, loaded on demand.
import os

SKILLS_DIR = "skills"


# Return {name: {"name", "description", "folder", "body"}} for every skills/*/SKILL.md.
def find_skills():
    skills = {}
    if not os.path.isdir(SKILLS_DIR):
        return skills
    for folder in sorted(os.listdir(SKILLS_DIR)):
        path = os.path.join(SKILLS_DIR, folder, "SKILL.md")
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8") as f:
                header, body = _parse(f.read())
        except (OSError, UnicodeDecodeError):
            continue
        name = header.get("name") or folder
        skills[name] = {
            "name": name,
            "description": header.get("description", ""),
            "folder": SKILLS_DIR + "/" + folder,
            "body": body.strip(),
        }
    return skills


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
