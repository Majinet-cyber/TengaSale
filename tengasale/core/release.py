"""One source of truth for the running Tenga release.

VERSION (major.minor.patch) and releases.json live in the repository and change
only through `manage.py release`. The build id comes from the deployed commit
(Render sets RENDER_GIT_COMMIT for every worker of a deploy), so all workers of a
release agree, restarts stay quiet and an admin edit can never advertise an update.
"""
import hashlib
import json
import os
import re
import subprocess
from functools import lru_cache
from pathlib import Path

from django.conf import settings

SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
MAX_NOTES = 3


def base_dir() -> Path:
    return Path(settings.BASE_DIR)


def read_version(path: Path | None = None) -> str:
    text = (path or base_dir() / "VERSION").read_text(encoding="utf-8").strip()
    if not SEMVER.match(text):
        raise ValueError(f"VERSION must be major.minor.patch, got {text!r}")
    return text


def read_releases(path: Path | None = None) -> list[dict]:
    data = json.loads((path or base_dir() / "releases.json").read_text(encoding="utf-8"))
    return data.get("releases", [])


def parse(version: str) -> tuple[int, int, int]:
    match = SEMVER.match(version)
    if not match:
        raise ValueError(f"Not a release number: {version!r}")
    return tuple(int(part) for part in match.groups())


def _git_head() -> str:
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=base_dir(), capture_output=True, text=True, timeout=3)
        return out.stdout.strip() if out.returncode == 0 else ""
    except Exception:
        return ""


def compute_build_id(environ=os.environ) -> str:
    """Short, stable build id. Render's commit first; locally the git commit; else a
    hash of the release files, so the same code always yields the same id."""
    commit = (environ.get("TENGA_BUILD_ID") or environ.get("RENDER_GIT_COMMIT") or "").strip()
    if commit:
        return commit[:12]
    head = _git_head()
    if head:
        return head[:12]
    digest = hashlib.sha1()
    for name in ("VERSION", "releases.json"):
        try:
            digest.update((base_dir() / name).read_bytes())
        except OSError:
            pass
    return "local-" + digest.hexdigest()[:8]


@lru_cache(maxsize=1)
def current() -> dict:
    """The release this process is serving. Computed once per process."""
    version = read_version()
    notes = next((r for r in read_releases() if r.get("version") == version), {})
    return {
        "version": version,
        "build": compute_build_id(),
        "date": notes.get("date", ""),
        "notes": list(notes.get("notes", []))[:MAX_NOTES],
    }


def public_payload() -> dict:
    """Only public release metadata from the serving build."""
    release = current()
    return {"version": release["version"], "build": release["build"], "date": release["date"],
            "notes": release["notes"], "has_notes": bool(release["notes"])}


def history() -> list[dict]:
    return [{"version": r["version"], "date": r.get("date", ""), "notes": r.get("notes", [])[:MAX_NOTES]}
            for r in read_releases()]


def validate(version: str | None = None, releases: list[dict] | None = None) -> list[str]:
    """Problems with the release files; empty when they are consistent."""
    problems = []
    try:
        version = version or read_version()
    except ValueError as exc:
        return [str(exc)]
    releases = read_releases() if releases is None else releases
    seen = set()
    previous = None
    for entry in releases:
        number = entry.get("version", "")
        try:
            parsed = parse(number)
        except ValueError as exc:
            problems.append(str(exc))
            continue
        if number in seen:
            problems.append(f"Release {number} is listed twice (numbers are never reused).")
        seen.add(number)
        if previous and parsed >= previous:
            problems.append(f"Releases must be newest first and strictly decreasing ({number} after a lower number).")
        previous = parsed
        if not entry.get("date"):
            problems.append(f"Release {number} has no date.")
        if not 1 <= len(entry.get("notes", [])) <= MAX_NOTES:
            problems.append(f"Release {number} needs 1 to {MAX_NOTES} plain-language notes.")
    if not releases or releases[0].get("version") != version:
        problems.append(f"VERSION {version} must be the newest entry in releases.json.")
    return problems


def ensure_release_record():
    """Mirror the serving release into AppVersion (notes and read status only).

    Idempotent: never re-broadcasts, never edits an existing record's notes."""
    from core.models import AppVersion

    release = current()
    record, _ = AppVersion.objects.get_or_create(
        version=release["version"],
        defaults={"title": f"Tenga v{release['version']}", "notes": "\n".join(release["notes"])},
    )
    return record
