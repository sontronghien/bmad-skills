"""Settings, credentials and HTTP client shared by bmad-jira-sync and bmad-jira-bug.

Each skill ships its own identical copy, so either installs alone. The project's settings are in
`_bmad/custom/jira.toml`; the token is never printed. Imported, not run: it calls Jira over the network because
Jira is what both skills are about.
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Optional

CONFIG_FILE = Path("_bmad") / "custom" / "jira.toml"
REPO_LABEL = "bmad"               # on every issue the sync owns or has adopted
UNATTENDED_ENV = "BMAD_UNATTENDED"


class JiraError(RuntimeError):
    pass


def git(cwd: Path, *args: str) -> Optional[str]:
    """Output of a git command, or None when it fails (no git, no repository, no match)."""
    try:
        run = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8")
    except OSError:
        return None
    return run.stdout if run.returncode == 0 else None


def project_root(start: Path) -> Path:
    """The nearest folder holding `_bmad/`; in a linked git worktree, also the main checkout's."""
    starts = [start]
    common = git(start, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if common:
        starts.append(Path(common.strip()).parent)
    for s in starts:
        for folder in (s, *s.parents):
            if (folder / "_bmad").is_dir():
                return folder
    raise JiraError(f"no _bmad/ folder at or above {start}: run this inside a BMad v7 project")


def load_settings(root: Path) -> dict:
    """The `[jira]` table of the project's settings file, checked."""
    path = root / CONFIG_FILE
    if not path.is_file():
        raise JiraError(f"{CONFIG_FILE} is missing: set up the Jira settings first (see the skill)")
    try:
        settings = tomllib.loads(path.read_text(encoding="utf-8-sig")).get("jira", {})
    except tomllib.TOMLDecodeError as e:
        raise JiraError(f"{CONFIG_FILE} is not valid TOML: {e}") from None
    site, project = str(settings.get("site", "")).rstrip("/"), str(settings.get("project", ""))
    url = urllib.parse.urlparse(site)
    if url.scheme != "https" or not url.hostname or url.path or url.username:
        raise JiraError(f"{CONFIG_FILE}: [jira] site must look like https://your-team.atlassian.net")
    if not re.fullmatch(r"[A-Z][A-Z0-9_]+", project):
        raise JiraError(f"{CONFIG_FILE}: [jira] project must be a Jira project key such as ABC")
    return {**settings, "site": site, "project": project}


def refuse_unattended(root: Path) -> None:
    """Jira is reached only from a session a person is in."""
    names = {UNATTENDED_ENV}
    try:
        names |= set(load_settings(root).get("unattended_env", []))
    except JiraError:
        pass   # the marker alone decides; the command itself reports the settings error
    found = sorted(n for n in names if os.environ.get(n) == "1")
    if found:
        raise JiraError(f"refusing to contact Jira in an unattended run ({found[0]}=1)")


def load_credentials(root: Path, settings: dict) -> tuple[str, str]:
    email, token = os.environ.get("JIRA_EMAIL"), os.environ.get("JIRA_API_TOKEN")
    name = settings.get("credentials_file", "jira.txt")
    path = root / name
    if (not email or not token) and path.exists():
        if git(root, "rev-parse", "--git-dir") is not None and git(root, "check-ignore", "-q", str(path)) is None:
            raise JiraError(f"{name} holds a token but git does not ignore it: add it to .gitignore first")
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            seps = [i for i in (line.find(":"), line.find("=")) if i > 0]
            if not seps:
                continue
            field, value = line[:min(seps)].strip().upper(), line[min(seps) + 1:].strip()
            if "EMAIL" in field:
                email = email or value
            elif "TOKEN" in field or "KEY" in field:
                token = token or value
    if not email or not token:
        raise JiraError(f"no Jira credentials: set JIRA_EMAIL and JIRA_API_TOKEN, or put JIRA_EMAIL=... and "
                        f"JIRA_API_TOKEN=... lines in {name} (git-ignored)")
    return email, token


class JiraClient:
    def __init__(self, site: str, email: str, token: str):
        self.site = site.rstrip("/")
        self._auth = "Basic " + base64.b64encode(f"{email}:{token}".encode()).decode()
        self.calls = 0

    def request(self, method: str, path: str, body: Optional[dict] = None) -> dict:
        """One API call. A failed POST is retried only on 429: a repeat after any other failure could create twice."""
        data = json.dumps(body).encode() if body is not None else None
        for attempt in range(6):
            req = urllib.request.Request(self.site + path, data=data, method=method, headers={
                "Authorization": self._auth, "Accept": "application/json", "Content-Type": "application/json"})
            self.calls += 1
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    raw = r.read()
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as e:
                if e.code == 429 or (e.code >= 500 and method != "POST"):
                    time.sleep(float(e.headers.get("Retry-After") or 2 ** attempt))
                    continue
                raise JiraError(f"{method} {path} -> HTTP {e.code}: {e.read()[:500].decode(errors='replace')}") from None
            except urllib.error.URLError as e:
                if attempt < 5 and method != "POST":
                    time.sleep(2 ** attempt)
                    continue
                raise JiraError(f"{method} {path} -> {e.reason}") from None
        raise JiraError(f"{method} {path} -> gave up after retries")


def utf8_output() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
