"""Validate the README's local Markdown links on a case-sensitive CI checkout."""
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[2]
README = ROOT / "README.md"
LINK = re.compile(r"!?\[[^\]\n]*\]\((<[^>]+>|[^\s()]+)\)")
HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*#*\s*$", re.MULTILINE)
FENCE = re.compile(r"^```.*?^```[^\n]*", re.MULTILINE | re.DOTALL)


def anchors(path):
    seen = set()
    for title in HEADING.findall(FENCE.sub("", path.read_text(encoding="utf-8-sig"))):
        slug = re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-")
        candidate, index = slug, 1
        while candidate in seen:
            candidate = f"{slug}-{index}"
            index += 1
        seen.add(candidate)
    return seen


def main():
    errors = []
    source = FENCE.sub("", README.read_text(encoding="utf-8-sig"))
    for target in LINK.findall(source):
        link = urlsplit(target.strip("<>"))
        if link.scheme or link.netloc:
            continue
        path = (ROOT / unquote(link.path).lstrip("/")).resolve() if link.path else README
        if not path.is_relative_to(ROOT) or not path.exists():
            errors.append(f"Missing or outside the repository: {target}")
        elif link.fragment and path.suffix.lower() == ".md" and unquote(link.fragment) not in anchors(path):
            errors.append(f"Missing Markdown heading: {target}")
    if errors:
        raise SystemExit("\n".join(errors))
    print("README local links and image paths resolve.")


if __name__ == "__main__":
    main()
