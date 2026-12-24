"""Which Teruji this is, for `teruji --version` and for bug reports."""

import json
from importlib.metadata import distribution


def version() -> str:
    """An install from git has the same number for every commit, so it names the commit too."""
    installed = distribution("teruji")
    commit = json.loads(installed.read_text("direct_url.json") or "{}").get("vcs_info", {}).get("commit_id")
    return f"{installed.version} ({commit[:7]})" if commit else installed.version
