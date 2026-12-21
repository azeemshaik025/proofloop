"""Scores the framework on copies of an app with planted bugs, and on copies with harmless changes."""

import importlib.util
import json
import random
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from http.client import HTTPConnection
from pathlib import Path

from atf.kit import Kit
from atf.kit.proxy import decode
from atf.loop import Settings
from atf.pack import Pack
from atf.repo import Repo
from atf.store import Store

GRADER_TRIES = 3  # a race can go right by chance
SEED = 20261222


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
            except (AssertionError, KeyError, TypeError) as exc:
                return f"{type(exc).__name__}: {exc}"[:500] or "failed"
    return ""


class Exam:
    def __init__(self, copies: list[Copy], pack: Pack, app: Path, work: Path) -> None:
        self.copies, self.pack, self.app, self.work = {c.id: c for c in copies}, pack, app, work.resolve()
        self.work.mkdir(parents=True, exist_ok=True)
        self.store_path = self.work / "atf.db"

    def repo(self, copy: Copy | None, name: str) -> tuple[Repo, str]:
        """A repository whose only commit is the app with this copy's change."""
        path = self.work / "repos" / f"{name}.git"
        repo = Repo.create(path)
        if not repo.has("main"):
            base = repo.commit(None, self.app, "Blog API")
            src = repo.export(base, self.work / "tmp" / name)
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
            run_id = f"{self.work.name}-{copy.id}-{n}"
            grade = self.work / run_id / "grade.json"
            store = Store(self.store_path)
            if grade.exists():
                return
            spent = store.row("select coalesce(sum(usd), 0) as usd from costs")["usd"]
            if spent + parallel * settings.max_usd > budget:
                return
            repo, head = self.repo(copy, f"{copy.id}-{n}")
            if not store.row("select id from runs where id = ?", run_id):
                store.start_run(run_id, str(self.pack.dir), str(repo.path), head, asdict(settings))
            started = time.time()
            outcome = run_pack(store, run_id, self.pack, repo, self.work / run_id)
            result = {"outcome": outcome, "seconds": round(time.time() - started), "grade": None}
            if copy.grade and repo.has("stabilized"):
                with Kit(self.pack, f"{run_id}-grade", self.work / run_id / "grading") as kit:
                    src = repo.export(repo.sha("stabilized"), self.work / run_id / "graded")
                    result["grade"] = passes(kit, kit.build(src, "graded"), copy) or "passes"
            grade.write_text(json.dumps(result))
            print(f"{time.strftime('%H:%M')} {run_id}: {outcome}, {result['seconds']} s, ${store.spent(run_id):.2f}, "
                  f"grader: {result['grade']}", flush=True)  # fmt: skip

        def safe(job: tuple[Copy, int]) -> None:
            try:
                one(job)
            except Exception as exc:
                print(f"{job[0].id}-{job[1]}: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)

        with ThreadPoolExecutor(parallel) as pool:
            list(pool.map(safe, jobs))

    def results(self) -> list[dict]:
        """One row per finished run."""
        store, found = Store(self.store_path), []
        for path in sorted(self.work.glob("*/grade.json")):
            run_id = path.parent.name
            copy_id, n = run_id.removeprefix(f"{self.work.name}-").rsplit("-", 1)
            if copy_id not in self.copies:
                continue
            bugs = store.rows("select * from bugs where run_id = ?", run_id)
            merged = sum(b["state"] == "merged" for b in bugs)
            grade = json.loads(path.read_text())
            found.append(
                {
                    "copy": self.copies[copy_id], "round": int(n), "found": any(b["label"] for b in bugs),
                    "merged": merged, "parked": sum(b["state"] == "parked" for b in bugs),
                    "fixed": merged > 0 and grade["grade"] == "passes",
                    "wrong": merged > 0 and grade["grade"] != "passes",
                    "stopped": grade["outcome"] != "settled", "usd": store.spent(run_id), **grade,
                }
            )  # fmt: skip
        return found


def score(rows: list[dict], copies: list[Copy]) -> str:
    """The scores of the spec, from the runs that finished."""
    rounds = max((r["round"] for r in rows), default=0)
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
        f"{len(rows)} runs of {len(tried) + len(clean)} copies in up to {rounds} rounds. "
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
    stopped = [f"{r['copy'].id}-{r['round']} ({r['outcome'][:80]})" for r in rows if r["stopped"]]
    for title, names in (("Never found", missed), ("Runs disagree", split), ("False alarms", [c.id for c in alarms]),
                         ("Did not settle", stopped)):  # fmt: skip
        if names:
            out += ["", f"{title}: {', '.join(names)}."]
    return "\n".join(out) + "\n"
