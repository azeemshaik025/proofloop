import json
import sys

import pytest

from teruji import cli

FROM_GIT = {"url": "https://github.com/terujihq/teruji", "vcs_info": {"vcs": "git", "commit_id": "067a23c" + "e" * 33}}
CHECKOUT = {"url": "file:///code/teruji", "dir_info": {"editable": True}}


@pytest.mark.parametrize(
    ("direct_url", "shown"),
    [(None, "teruji 1.2.3"), (CHECKOUT, "teruji 1.2.3"), (FROM_GIT, "teruji 1.2.3 (067a23c)")],
    ids=["from a package index", "a checkout", "from git"],
)
def test_the_version_names_the_commit_of_an_install_from_git(tmp_path, monkeypatch, capsys, direct_url, shown):
    installed = tmp_path / "teruji-1.2.3.dist-info"
    installed.mkdir()
    (installed / "METADATA").write_text("Metadata-Version: 2.4\nName: teruji\nVersion: 1.2.3\n")
    if direct_url:
        (installed / "direct_url.json").write_text(json.dumps(direct_url))
    monkeypatch.syspath_prepend(tmp_path)
    monkeypatch.setattr(sys, "argv", ["teruji", "--version"])
    with pytest.raises(SystemExit) as stop:
        cli.main()
    assert (stop.value.code, capsys.readouterr().out) == (0, shown + "\n")
