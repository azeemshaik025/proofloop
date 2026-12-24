"""Checks a pack against the running app before anyone approves it."""

import hashlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from teruji.kit import Kit, Result
from teruji.pack import Pack, Scenario

WORKERS = 5
# A falsified run is asked only whether the scenario still passes: nothing compares it with the API description or
# looks at the tables. So these keys of app.yaml cannot change how it ends
UNFALSIFIED = ("openapi", "ignore_tables", "docs")


def falsifiable(result: Result) -> list[tuple[str, str]]:
    """Each way to falsify the proof steps of a clean run: the status, and the body with the headers when there is
    a body."""
    found = []
    for record in result.traffic():
        if (record["step"] or "").startswith("proof"):
            found.append((record["step"], "status"))
            if record["status"] < 300 and record["body"] is not None and not record["race"]:
                found.append((record["step"], "body"))
    return sorted(set(found))


def unnoticed(how: tuple[str, str]) -> str:
    """What a scenario did not notice, for the one who wrote it."""
    step, what = how
    false = f"the status of {step} is false" if what == "status" else f"the body and the headers of {step} are false"
    return f"still passes when {false}"


def crashed(result: Result) -> bool:
    """Whether the app answered a proof step with a server error, after every step before it had worked."""
    proof, setup = [], []
    for record in result.traffic():
        (proof if (record["step"] or "").startswith("proof") else setup).append(record)
    worked = all(r["status"] < 500 for r in setup) and all(
        f.get("step", "proof").startswith("proof") for f in result.failures
    )
    return worked and any(r["status"] >= 500 and "error" not in r for r in proof)


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def check(
    kit: Kit, pack: Pack, src: Path, settled: set[str] | None = None, workers: int = WORKERS, version: str = ""
) -> dict:
    """Problems with the pack itself, rules the app already breaks, and scenarios that notice nothing.

    `settled` remembers scenarios that need no second look. With another `version` of the code they run again, but
    nobody has to falsify their answers again.
    """
    report = {"problems": pack.problems(), "guesses": pack.guesses(src), "broken": [], "weak": []}
    if report["problems"]:
        return report
    build = kit.build(src, "check")
    tables = kit.snapshot(build)
    if not tables:
        report["problems"].append(
            "the database has no tables after the app has started, so the app keeps its data somewhere else. "
            "Set `env` and `migrate` so that it uses {db_url}, or {db_host}, {db_port}, {db_user}, {db_password} "
            "and {db_name}"
        )
        return report
    again = kit.snapshot(build)
    if differ := sorted(t for t in tables | again if tables.get(t) != again.get(t)):
        report["problems"].append(f"two resets gave different data: {', '.join(differ)}")
    settled = set() if settled is None else settled

    def text(name: str) -> str:
        return (pack.dir / name).read_text() if (pack.dir / name).is_file() else ""

    setup = text("app.yaml") + text(pack.app["openapi"]) + text("Dockerfile")
    proof = yaml.safe_dump({k: v for k, v in pack.app.items() if k not in UNFALSIFIED}) + text("Dockerfile")
    keys = {s: digest(setup + s.path.read_text()) for s in (*pack.scenarios, *pack.hidden)}
    proven = {s: digest(proof + s.path.read_text()) for s in keys}
    everything = [s for s, key in keys.items() if key + version not in settled]

    def tampered(job: tuple[Scenario, tuple[str, str]]) -> str | None:
        scenario, how = job
        passed = kit.run(scenario, build, tamper=how).passed
        return f"{scenario.id}: {unnoticed(how)}" if passed else None

    with ThreadPoolExecutor(workers) as pool:
        results = dict(zip(everything, pool.map(lambda s: kit.run(s, build), everything), strict=True))
        for scenario, result in results.items():
            if not result.passed:
                validators = sorted({f["validator"] for f in result.failures})
                shown = kit.describe(result.evidence)
                report["broken"].append(
                    {"scenario": scenario.id, "validators": validators, "shown": shown, "crashed": crashed(result)}
                )
        jobs = [(s, how) for s, r in results.items() if r.passed and proven[s] not in settled for how in falsifiable(r)]
        weak = list(pool.map(tampered, jobs))
    report["weak"] = [w for w in weak if w]
    unsure = {s for (s, _), w in zip(jobs, weak, strict=True) if w}
    done = [s for s, r in results.items() if r.passed and s not in unsure]
    settled |= {key for s in done for key in (proven[s], keys[s] + version)}
    report["runs"] = len(everything) + len(jobs)
    return report
