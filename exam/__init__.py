"""Scores the framework on copies of an app with planted bugs, and on copies with harmless changes."""

import hashlib
import importlib.util
import json
import random
import shutil
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from http.client import HTTPConnection, HTTPException
from pathlib import Path

from teruji.kit import Kit
from teruji.kit.proxy import decode
from teruji.loop import Settings
from teruji.pack import Pack
from teruji.repo import Repo
from teruji.store import Store

GRADER_TRIES = 3  # a race can go right by chance
SEED = 20261222
TRIES = 3  # of a run that breaks


@dataclass(frozen=True)
class Copy:
    id: str
    kind: str  # `harmless` for a copy without a bug
    edits: list[tuple[str, str, str]]  # file, old text, new text
    grade: Callable | None = None
    added: bool = False  # the bug is in the draft and editor code that was added to the app


@dataclass
class Reply:
    status: int
    body: object


class Client:
    """What a grader uses to talk to one fresh app. A user is named by the start of their email address."""

    def __init__(self, connect: Callable[[], HTTPConnection]) -> None:
        self.connect, self.tokens = connect, {}

    def __call__(self, user: str | None, method: str, path: str, body=None, raw: str | None = None) -> Reply:
        headers = {"Content-Type": "application/json"}
        if user:
            headers["Authorization"] = f"Token {self.token(user)}"
        conn = self.connect()
        try:
            conn.request(method, "/api" + path, raw if raw is not None else json.dumps(body) if body else None, headers)
            answer = conn.getresponse()
            return Reply(answer.status, decode(answer.read()))
        finally:
            conn.close()

    def token(self, user: str) -> str:
        if user not in self.tokens:
            self.tokens[user] = self.login(f"{user}@example.com").body["user"]["token"]
        return self.tokens[user]

    def login(self, email: str, password: str = "password123") -> Reply:
        return self(None, "POST", "/users/login", {"user": {"email": email, "password": password}})

    def article(self, user: str = "alice", title: str = "Hello", **more) -> dict:
        body = {"title": title, "description": "About", "body": "Text", **more}
        reply = self(user, "POST", "/articles", {"article": body})
        assert reply.status == 201, reply
        return reply.body["article"]

    def race(self, n: int, *request, **more) -> list[int]:
        """Statuses of the same request sent `n` times at one moment."""
        if request[0]:
            self.token(request[0])
        ready = threading.Barrier(n)

        def send(_):
            ready.wait()
            return self(*request, **more).status

        with ThreadPoolExecutor(n) as pool:
            return sorted(pool.map(send, range(n)))


def load(path: Path) -> list[Copy]:
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.COPIES


def plant(copy: Copy, src: Path) -> None:
    for name, old, new in copy.edits:
        text = (src / name).read_text()
        if text.count(old) != 1:
            raise ValueError(f"{copy.id}: {name} has the text to replace {text.count(old)} times")
        (src / name).write_text(text.replace(old, new))


def passes(kit: Kit, build, copy: Copy) -> str:
    """Empty if the grader accepts the build, or what it did not accept."""
    for _ in range(GRADER_TRIES):
        with kit.fresh(build) as (_, app):
            try:
                copy.grade(Client(lambda app=app: kit.connect(app)))
            except (AssertionError, LookupError, TypeError, AttributeError, OSError, HTTPException) as exc:
                kit.check_setup()
                return f"{type(exc).__name__}: {exc}"[:500]
    return ""


class Exam:
    pause = 60

    def __init__(self, copies: list[Copy], pack: Pack, app: Path, work: Path) -> None:
        self.copies, self.pack, self.app, self.work = {c.id: c for c in copies}, pack, app, work.resolve()
        Store(self.work)  # first, because runs begin in an empty folder

    def run_id(self, copy: Copy, n: int) -> str:
        """Says nothing about the bug, because it is in paths and host names that an agent could see."""
        return f"{self.work.name}-{hashlib.sha256(f'{SEED} {copy.id}'.encode()).hexdigest()[:8]}-{n}"

    def repo(self, copy: Copy | None, name: str) -> tuple[Repo, str]:
        """A repository whose only commit is the app with this copy's change."""
        path = self.work / "repos" / f"{name}.git"
        repo = Repo.create(path)
        if not repo.has("main"):
            base, tmp = repo.commit(None, self.app, "Blog API"), self.work / "tmp" / name
            shutil.rmtree(tmp, ignore_errors=True)
            src = repo.export(base, tmp)
            if copy:
                plant(copy, src)
            repo.set_branch("main", repo.commit(None, src, "Blog API"))
        return repo, repo.sha("main")

    def verify(self, workers: int = 3) -> list[str]:
        """Every bug must fail its own grader, and every grader must accept the app and the harmless copies."""
        found = []
        with Kit(self.pack, f"{self.work.name}-verify", self.work / "verify") as kit:

            def build(copy: Copy | None, name: str):
                repo, head = self.repo(copy, name)
                src = self.work / "src" / name
                return kit.build(src if src.exists() else repo.export(head, src), name)

            clean = build(None, "clean")

            def one(copy: Copy) -> str | None:
                changed = build(copy, copy.id)
                try:
                    if not copy.grade:
                        with kit.fresh(changed):
                            return None
                    if problem := passes(kit, clean, copy):
                        return f"{copy.id}: the grader rejects the correct app: {problem}"
                    if not passes(kit, changed, copy):
                        return f"{copy.id}: the grader does not notice the bug"
                finally:
                    kit.drop(changed)

            def safe(copy: Copy) -> str | None:
                try:
                    return one(copy)
                except Exception as exc:
                    return f"{copy.id}: {type(exc).__name__}: {exc}"

            with ThreadPoolExecutor(workers) as pool:
                found = [p for p in pool.map(safe, self.copies.values()) if p]
        return found

    def run(self, run_pack: Callable, settings: Settings, rounds: int, parallel: int, budget: float) -> None:
        """Every copy once, then again. Finished runs are kept, so an interrupted exam continues."""
        order = list(self.copies.values())
        random.Random(SEED).shuffle(order)
        jobs = [(copy, n) for n in range(1, rounds + 1) for copy in order]

        def one(job: tuple[Copy, int]) -> None:
            copy, n = job
            run_id = self.run_id(copy, n)
            work, store = self.work / run_id, Store(self.work)
            if (work / "grade.json").exists():
                return
            spent = store.row("select coalesce(sum(usd), 0) as usd from costs")["usd"]
            if spent + parallel * settings.max_usd > budget:
                return
            repo, head = self.repo(copy, run_id)
            if not store.row("select id from runs where id = ?", run_id):
                store.start_run(run_id, str(self.pack.dir), str(repo.path), head, asdict(settings))
            store.reopen(run_id)
            outcome = run_pack(store, run_id, self.pack, repo, work)
            if outcome.startswith("stopped"):
                raise RuntimeError(f"{outcome}. It is continued later")
            run = store.row("select * from runs where id = ?", run_id)
            result = {"outcome": outcome, "seconds": round(run["finished"] - run["started"]), "grade": None}
            if copy.grade and repo.has("stabilized"):
                shutil.rmtree(work / "graded", ignore_errors=True)
                with Kit(self.pack, f"{run_id}-grade", work / "grading") as kit:
                    src = repo.export(repo.sha("stabilized"), work / "graded")
                    result["grade"] = passes(kit, kit.build(src, "graded"), copy) or "passes"
            (work / "grade.json").write_text(json.dumps(result))
            print(f"{time.strftime('%H:%M')} {copy.id}-{n}: {outcome}, {result['seconds']} s, "
                  f"${store.spent(run_id):.2f}, grader: {result['grade']}", flush=True)  # fmt: skip

        def safe(job: tuple[Copy, int]) -> bool:
            try:
                one(job)
                return True
            except Exception as exc:
                print(f"{job[0].id}-{job[1]}: {type(exc).__name__}: {exc}"[:500], file=sys.stderr, flush=True)
                time.sleep(self.pause)  # if the model API or Docker is down, the next run would break as well
                return False

        for _ in range(TRIES):
            with ThreadPoolExecutor(parallel) as pool:
                if all(pool.map(safe, jobs)):
                    return

    def results(self) -> tuple[list[dict], list[tuple[str, int]]]:
        """One row per finished run, and the runs that started and did not finish."""
        store, found, unfinished = Store(self.work), [], []
        started = {r["id"] for r in store.rows("select id from runs")}
        for copy, n in ((c, n) for n in range(1, 100) for c in self.copies.values()):
            run_id = self.run_id(copy, n)
            path = self.work / run_id / "grade.json"
            if not path.exists():
                if run_id in started:
                    unfinished.append((copy.id, n))
                continue
            bugs = store.rows("select * from bugs where run_id = ?", run_id)
            merged = store.row(  # one fix can end several bugs
                "select count(*) from attempts where state = 'merged' "
                "and bug_id in (select id from bugs where run_id = ?)", run_id
            )[0]  # fmt: skip
            grade = json.loads(path.read_text())
            found.append(
                {
                    "copy": copy, "round": n, "found": any(b["label"] for b in bugs), "merged": merged,
                    "fixed": merged > 0 and grade["grade"] == "passes",
                    "wrong": merged > 0 and grade["grade"] != "passes",
                    "limited": grade["outcome"] != "settled", "usd": store.spent(run_id), **grade,
                }
            )  # fmt: skip
        return found, unfinished


def score(rows: list[dict], unfinished: list[tuple[str, int]], copies: list[Copy]) -> str:
    """The scores of the spec, from the rounds in which every copy was run."""
    started = {(r["copy"].id, r["round"]) for r in rows} | set(unfinished)
    whole = [n for n in sorted({n for _, n in started}) if all((c.id, n) in started for c in copies)]
    left_out = [r for r in rows if whole and r["round"] not in whole]
    rows = [r for r in rows if r not in left_out]
    by_copy = {c.id: [r for r in rows if r["copy"].id == c.id] for c in copies}
    bugs = [c for c in copies if c.grade]
    tried = [c for c in bugs if by_copy[c.id]]
    clean = [c for c in copies if not c.grade and by_copy[c.id]]

    def mostly(copy: Copy, key: str) -> bool:
        runs = by_copy[copy.id]
        return sum(r[key] for r in runs) * 2 > len(runs)

    def once(copy: Copy, key: str) -> bool:
        return any(r[key] for r in by_copy[copy.id])

    found, fixed = [c for c in tried if mostly(c, "found")], [c for c in tried if mostly(c, "fixed")]
    wrong, alarms = [c for c in tried if once(c, "wrong")], [c for c in clean if once(c, "found")]
    merges = sum(r["merged"] for r in rows if r["copy"].grade)
    out = [
        f"{'' if whole else 'PARTIAL: no round is complete. '}{len(rows)} runs of {len(tried) + len(clean)} copies, "
        f"{len(whole)} complete rounds. "
        f"${sum(r['usd'] for r in rows):.2f}, {sum(r['seconds'] for r in rows) / 3600:.1f} hours of runs.",
        "",
        "| Score | Result |",
        "|---|---|",
        f"| Found, in most runs of the copy | {len(found)} of {len(tried)} |",
        f"| Truly fixed, in most runs of the copy | {len(fixed)} of {len(tried)} |",
        f"| False alarms, in any run | {len(alarms)} of {len(clean)} |",
        f"| Wrong fixes, in any run | {len(wrong)} of {len(tried)} bugs, {merges} merged fixes in all |",
        "",
        "| Kind | Found | Fixed | Of |",
        "|---|---|---|---|",
    ]
    groups = {k: [c for c in tried if c.kind == k] for k in dict.fromkeys(c.kind for c in tried)}
    groups["In the original code"] = [c for c in tried if not c.added]
    groups["In the added draft and editor code"] = [c for c in tried if c.added]
    out += [
        f"| {kind} | {sum(c in found for c in group)} | {sum(c in fixed for c in group)} | {len(group)} |"
        for kind, group in groups.items()
    ]
    out += ["", "| Bug | Found | Fixed | Wrong | Runs | Cost | Minutes |", "|---|---|---|---|---|---|---|"]
    for c in tried:
        runs = by_copy[c.id]
        sums = [sum(r[k] for r in runs) for k in ("found", "fixed", "wrong")]
        out.append(
            f"| {c.id} | {sums[0]} | {sums[1]} | {sums[2]} | {len(runs)} "
            f"| ${sum(r['usd'] for r in runs):.2f} | {sum(r['seconds'] for r in runs) / 60:.0f} |"
        )
    missed = [c.id for c in tried if not once(c, "found")]
    split = [c.id for c in tried if len({r["found"] for r in by_copy[c.id]}) > 1 or
             len({r["fixed"] for r in by_copy[c.id]}) > 1]  # fmt: skip
    limited = [f"{r['copy'].id}-{r['round']} ({r['outcome']})" for r in rows if r["limited"]]
    extra = [f"{r['copy'].id}-{r['round']}{' (wrong fix)' if r['wrong'] else ''}"
             f"{' (false alarm)' if r['found'] and not r['copy'].grade else ''}" for r in left_out]  # fmt: skip
    for title, names in (("Never found", missed), ("Runs disagree", split), ("False alarms", [c.id for c in alarms]),
                         ("Reached a limit", limited),
                         ("Broke and are not scored", [f"{c}-{n}" for c, n in unfinished]),
                         ("From an incomplete round and not scored", extra)):  # fmt: skip
        if names:
            out += ["", f"{title}: {', '.join(names)}."]
    return "\n".join(out) + "\n"
