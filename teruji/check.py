"""Checks a pack against the running app before anyone approves it."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from teruji.kit import Kit, Result
from teruji.pack import Pack, Scenario

WORKERS = 5


def falsifiable(result: Result) -> list[tuple[str, str]]:
    """Each way to falsify the proof steps of a clean run: the status, and the body when there is one."""
    found = []
    for record in result.traffic():
        if (record["step"] or "").startswith("proof"):
            found.append((record["step"], "status"))
            if record["status"] < 300 and record["body"] is not None and not record["race"]:
                found.append((record["step"], "body"))
    return sorted(set(found))


def check(kit: Kit, pack: Pack, src: Path, settled: set[str] | None = None, workers: int = WORKERS) -> dict:
    """Problems with the pack itself, rules the app already breaks, and scenarios that notice nothing.

    `settled` remembers scenarios that need no second look while a pack is being written.
    """
    report = {"problems": pack.problems(), "guesses": pack.guesses(src), "broken": [], "weak": []}
    if report["problems"]:
        return report
    build = kit.build(src, "check")
    if kit.snapshot(build) != kit.snapshot(build):
        report["problems"].append("two resets gave different data")
    settled = set() if settled is None else settled
    files = [pack.dir / name for name in ("app.yaml", pack.app["openapi"], "Dockerfile")]
    setup = "".join(p.read_text() for p in files if p.is_file())
    keys = {s: setup + s.path.read_text() for s in (*pack.scenarios, *pack.hidden)}
    everything = [s for s, key in keys.items() if key not in settled]

    def tampered(job: tuple[Scenario, tuple[str, str]]) -> str | None:
        scenario, how = job
        passed = kit.run(scenario, build, tamper=how).passed
        return f"{scenario.id}: still passes when the {how[1]} of {how[0]} is false" if passed else None

    with ThreadPoolExecutor(workers) as pool:
        results = dict(zip(everything, pool.map(lambda s: kit.run(s, build), everything), strict=True))
        for scenario, result in results.items():
            if not result.passed:
                validators = sorted({f["validator"] for f in result.failures})
                shown = kit.describe(result.evidence)
                report["broken"].append({"scenario": scenario.id, "validators": validators, "shown": shown})
        jobs = [(s, how) for s, r in results.items() if r.passed for how in falsifiable(r)]
        weak = list(pool.map(tampered, jobs))
    report["weak"] = [w for w in weak if w]
    unsure = {s for (s, _), w in zip(jobs, weak, strict=True) if w}
    settled |= {keys[s] for s, r in results.items() if r.passed and s not in unsure}
    report["runs"] = len(everything) + len(jobs)
    return report
