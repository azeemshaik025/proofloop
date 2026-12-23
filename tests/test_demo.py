from teruji import demo
from teruji.pack import Pack


def test_the_sample_is_a_repository_with_one_planted_bug(tmp_path, monkeypatch):
    # A new computer has no name for commits
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")
    for name in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
        monkeypatch.delenv(name, raising=False)
    pack, repo = demo.make(tmp_path / "try")
    assert repo.git("log", "--format=%s by %an").splitlines() == [
        "Let anyone read a draft by Teruji",
        "Blog API by Teruji",
    ]
    assert repo.git("diff", "--stat", "HEAD~1").count("|") == 1
    changed = [line for line in repo.diff("HEAD~1", "HEAD").splitlines() if line[0] in "+-" and line[1] not in "+-"]
    assert len(changed) == 2 and "visible_to(request.user)" in changed[0] and "all()" in changed[1]
    assert repo.git("status", "--porcelain") == ""
    # Suggestions are written into the pack, so it is a copy as well
    assert Pack(pack).dir == (tmp_path / "try/pack").resolve() and Pack(pack).changed_since_lock() == []
    # A fix is a commit too
    repo.commit(repo.sha("HEAD"), repo.export(repo.sha("HEAD"), tmp_path / "tree"), "Fix")
