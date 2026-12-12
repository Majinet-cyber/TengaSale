"""Cut a Tenga release (local files only: never tags, pushes or deploys).

  python manage.py release --notes "Fixed ..."                 # propose next patch (dry run)
  python manage.py release --notes "..." --notes "..." --yes   # write VERSION + releases.json
  python manage.py release --minor --notes "..." --yes         # new features
  python manage.py release --major --notes "..." --yes         # breaking changes
  python manage.py release --check [--against origin/feature/tengasale-mvp]
"""
import json
import subprocess
from datetime import date

from django.core.management.base import BaseCommand, CommandError

from core import release


def bump(version: str, part: str) -> str:
    major, minor, patch = release.parse(version)
    if part == "major":
        return f"{major + 1}.0.0"
    if part == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


class Command(BaseCommand):
    help = "Propose and record the next Tenga release, or check the release files."

    def add_arguments(self, parser):
        level = parser.add_mutually_exclusive_group()
        level.add_argument("--minor", action="store_true", help="New features (default is a patch).")
        level.add_argument("--major", action="store_true", help="Breaking changes.")
        parser.add_argument("--notes", action="append", default=[], help="A plain-language change (1 to 3).")
        parser.add_argument("--date", default="", help="Release date YYYY-MM-DD (default today).")
        parser.add_argument("--yes", action="store_true", help="Write the files. Without it, only propose.")
        parser.add_argument("--check", action="store_true", help="Validate VERSION and releases.json.")
        parser.add_argument("--against", default="", help="Git ref the release must be newer than (with --check).")

    def handle(self, *args, **opts):
        if opts["check"]:
            return self.check_release(opts["against"])
        current = release.read_version()
        part = "major" if opts["major"] else "minor" if opts["minor"] else "patch"
        nxt = bump(current, part)
        notes = [n.strip() for n in opts["notes"] if n.strip()]
        if not 1 <= len(notes) <= release.MAX_NOTES:
            raise CommandError(f"Give 1 to {release.MAX_NOTES} --notes in plain language.")
        when = opts["date"] or date.today().isoformat()
        try:
            date.fromisoformat(when)
        except ValueError as exc:
            raise CommandError("--date must be YYYY-MM-DD") from exc
        releases = release.read_releases()
        entry = {"version": nxt, "date": when, "notes": notes}
        problems = release.validate(nxt, [entry, *releases])
        if problems:
            raise CommandError("\n".join(problems))
        self.stdout.write(f"Current release: {current}\nNext ({part}): {nxt}  {when}")
        for note in notes:
            self.stdout.write(f"  - {note}")
        if not opts["yes"]:
            self.stdout.write("Dry run. Add --yes to write VERSION and releases.json.")
            return
        base = release.base_dir()
        (base / "releases.json").write_text(json.dumps({"releases": [entry, *releases]}, indent=2) + "\n", encoding="utf-8")
        (base / "VERSION").write_text(nxt + "\n", encoding="utf-8")
        release.current.cache_clear()
        self.stdout.write(self.style.SUCCESS(f"Recorded Tenga v{nxt}. Commit VERSION and releases.json with the change."))

    def check_release(self, against):
        problems = release.validate()
        version = release.read_version()
        if against:
            try:
                old = subprocess.run(["git", "show", f"{against}:tengasale/VERSION"], cwd=release.base_dir(),
                                     capture_output=True, text=True, timeout=10)
            except Exception as exc:
                raise CommandError(f"Could not read {against}: {exc}") from exc
            if old.returncode == 0 and old.stdout.strip():
                previous = old.stdout.strip()
                if release.parse(version) <= release.parse(previous):
                    problems.append(f"VERSION {version} is not newer than {previous} on {against}: bump it with `manage.py release`.")
        if problems:
            raise CommandError("Release check failed:\n- " + "\n- ".join(problems))
        self.stdout.write(self.style.SUCCESS(f"Release files OK: Tenga v{version}."))
