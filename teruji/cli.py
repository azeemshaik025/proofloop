import argparse
import secrets
import sys
import time
from contextlib import nullcontext
from dataclasses import asdict, fields
from pathlib import Path

from teruji.agents import MODELS, Agents
from teruji.check import check
from teruji.discover import discover
from teruji.exam import Exam, load, score
from teruji.fix import Fixer
from teruji.kit import AppWontStart, Kit, SetupError
from teruji.loop import Loop, Settings
from teruji.pack import Pack, PackError
from teruji.profile import draft
from teruji.repo import Repo
from teruji.report import report
from teruji.store import Store
from teruji.suggest import Suggester


def cmd_run(args) -> int:
    args.state.mkdir(parents=True, exist_ok=True)
    store = Store(args.state / "teruji.db")
    settings = {f.name: getattr(args, f.name) for f in fields(Settings) if getattr(args, f.name) is not None}
    if args.resume:
        row = store.row("select * from runs where id = ?", args.resume)
        if not row:
            raise PackError(f"no run {args.resume}")
        run_id, pack, repo = args.resume, Pack(row["pack"]), Repo(row["repo"])
    else:
        if not (args.pack and args.repo):
            raise PackError("needs --pack and --repo, or --resume")
        pack, repo = Pack(args.pack), Repo(args.repo)
        run_id = time.strftime("%m%d-%H%M-") + secrets.token_hex(2)
    pack.require_lock()
    if not args.resume:
        base = repo.sha(args.ref)
        if repo.has("stabilized") and not repo.contains(base, "stabilized"):
            raise PackError("`stabilized` has fixes that are not in this commit: use --ref stabilized")
        store.start_run(run_id, str(pack.dir), str(repo.path), base, asdict(Settings(**settings)))
    store.reopen(run_id, settings)
    print(f"run {run_id}", flush=True)
    work, models = args.state / run_id, {r: getattr(args, r) for r in MODELS}
    run_pack(store, run_id, pack, repo, work, models, not args.no_fix, not args.no_suggest)
    text = report(store, run_id)
    (work / "report.md").write_text(text)
    print(text)
    return 0


def run_pack(
    store: Store, run_id: str, pack: Pack, repo: Repo, work: Path, models: dict, fix: bool = True,
    suggest: bool = False,
) -> str:  # fmt: skip
    with Kit(pack, run_id, work / "evidence") as kit, Agents(run_id, models) if fix else nullcontext() as agents:
        fixer = Fixer(agents, pack.rules, pack.app["source"]) if fix else None
        suggester = Suggester(agents, pack) if fix and suggest else None
        return Loop(store, run_id, kit, repo, pack.scenarios, work, fixer, pack.hidden, suggester).run()


def cmd_report(args) -> int:
    print(report(Store(args.state / "teruji.db"), args.run))
    return 0


def cmd_approve(args) -> int:
    pack = Pack(args.pack)
    with Kit(pack, f"check-{secrets.token_hex(2)}", args.state / "check") as kit:
        found = check(kit, pack, Path(args.source))
    broken = {b["scenario"]: b for b in found["broken"]}
    for scenario in (*pack.scenarios, *pack.hidden):
        if scenario.id in broken:
            print(f"The app breaks this now: {scenario.id} ({scenario.desc})")
    print(f"{len(pack.rules)} promises, {len(pack.scenarios)} tests, {len(pack.hidden)} hidden tests\n")
    for rule_id, rule in pack.rules.items():
        guess = "  GUESS, not in its source" if rule_id in found["guesses"] else ""
        print(f"{rule_id}{guess}\n  {rule['source']}: {rule['quote']}")
        for scenario in (*pack.scenarios, *pack.hidden):
            if scenario.rule == rule_id:
                print(f"  - {scenario.desc}{' (hidden)' if scenario.hidden else ''}")
    stop = [*found["problems"], *found["weak"]]
    if stop:
        print("\nCannot be approved:\n" + "\n".join(f"- {p}" for p in stop))
        return 1
    if not args.yes and input("\nApprove this pack? [y/N] ").strip().lower() != "y":
        return 1
    pack.lock()
    print("Approved and locked.")
    return 0


def cmd_pack(args) -> int:
    if args.out.exists() and any(args.out.iterdir()):
        raise PackError(f"{args.out} is not empty")
    name, repo = f"pack-{secrets.token_hex(2)}", Repo(args.repo)
    work = args.state / name
    source = repo.export(repo.sha(args.ref), work / "src")
    with Agents(name, {"profiler": args.profiler}) as agents:
        ready, answers = draft(
            agents, source, args.out, work, lambda pack: Kit(pack, name, work / "runs"), args.max_usd
        )
    print(f"{answers[-1].data['summary'] if answers[-1].data else answers[-1].problem}\n")
    print(f"{len(answers)} rounds, ${answers[-1].total_usd:.2f}. Notes: {work}")
    print(f"Next: teruji approve {args.out} --source {source}" if ready else "The pack still has problems.")
    return 0 if ready else 1


def cmd_discover(args) -> int:
    pack, name = Pack(args.pack), f"discover-{secrets.token_hex(2)}"
    with Kit(pack, name, args.state / name / "evidence") as kit:
        found, need_more = discover(kit, pack, args.source, args.state / name, args.seed, args.examples)
    print(f"{len(found)} proposed tests that fail now. To accept one, name its rule and move it to `scenarios`.")
    print("\n".join(found))
    if need_more:
        print("\nThese failed only after other requests:\n" + "\n".join(need_more))
    return 0


def cmd_exam(args) -> int:
    pack, copies = Pack(args.pack), load(args.copies)
    exam = Exam(copies, pack, args.source, args.state / args.name)
    if args.verify:
        problems = exam.verify()
        print("\n".join(problems) or f"All {len(copies)} copies are ready.")
        return 1 if problems else 0
    if args.rounds:
        pack.require_lock()
        settings = Settings(**{f.name: getattr(args, f.name) for f in fields(Settings)})
        models = {r: getattr(args, r) for r in MODELS}

        def run(*job) -> str:
            return run_pack(*job, models)

        exam.run(run, settings, args.rounds, args.parallel, args.budget)
    text = score(*exam.results(), copies)
    (exam.work / "score.md").write_text(text)
    print(text)
    return 0


SETTINGS_HELP = {
    "workers": "tests that run at the same time",
    "passes": "times each test must pass while looking for bugs",
    "hidden_passes": "times each hidden test must pass in the last search. 0 skips it",
    "max_usd": "most dollars the run spends on AI",
    "max_hours": "hours before the run stops",
    "fixers": "AIs that each try to fix a bug",
    "turns": "most turns in one AI conversation",
    "fixer_usd": "most dollars for one AI conversation",
    "resubmissions": "times a rejected fix may be tried again",
}


def add_settings(command) -> None:
    for f in fields(Settings):
        command.add_argument(
            f"--{f.name.replace('_', '-')}", type=f.type, default=f.default, help=SETTINGS_HELP[f.name]
        )
    for role, model in MODELS.items():
        command.add_argument(f"--{role}", metavar="MODEL", default=model, help=f"model for the {role}")


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="teruji", description="Tests your promises, and keeps a fix only if every test passes, hidden tests too"
    )
    parser.add_argument("--state", type=Path, default=Path("state"), help="folder where runs are kept")
    commands = parser.add_subparsers(required=True)

    run = commands.add_parser("run", help="test your promises and fix what is broken")
    run.add_argument("--pack", type=Path, help="folder with your promises and their tests")
    run.add_argument("--repo", type=Path, help="git repository of the app")
    run.add_argument("--ref", default="HEAD", help="commit to start from")
    run.add_argument("--resume", metavar="RUN", help="continue a stopped run. Limits given here replace its old ones")
    add_settings(run)
    run.set_defaults(**{f.name: None for f in fields(Settings)})  # so that a resumed run knows which ones were given
    run.add_argument("--no-fix", action="store_true", help="only find bugs")
    run.add_argument("--no-suggest", action="store_true", help="do not look for missing tests around each fix")
    run.set_defaults(call=cmd_run)

    show = commands.add_parser("report", help="print the report of a run")
    show.add_argument("run", help="the id that the run printed when it started")
    show.set_defaults(call=cmd_report)

    make = commands.add_parser("pack", help="write promises and tests from your docs with AI, and try them")
    make.add_argument("out", type=Path, help="new folder for your promises and their tests")
    make.add_argument("--repo", type=Path, required=True, help="git repository of the app")
    make.add_argument("--ref", default="HEAD", help="commit to read")
    make.add_argument("--max-usd", type=float, default=10, help="most dollars to spend on AI")
    make.add_argument("--profiler", metavar="MODEL", default=MODELS["profiler"], help="model that writes them")
    make.set_defaults(call=cmd_pack)

    approve = commands.add_parser("approve", help="try your promises and tests, show them, and lock them")
    approve.add_argument("pack", type=Path, help="folder with your promises and their tests")
    approve.add_argument("--source", type=Path, required=True, help="folder with the app's code")
    approve.add_argument("--yes", action="store_true", help="approve without asking")
    approve.set_defaults(call=cmd_approve)

    find = commands.add_parser("discover", help="propose more tests from random requests, made by Schemathesis")
    find.add_argument("pack", type=Path, help="folder with your promises and their tests")
    find.add_argument("--source", type=Path, required=True, help="folder with the app's code")
    find.add_argument("--seed", type=int, default=1, help="seed for the random requests")
    find.add_argument("--examples", type=int, default=25, help="random requests per operation")
    find.set_defaults(call=cmd_discover)

    test = commands.add_parser("exam", help="score Teruji on copies of an app with planted bugs")
    test.add_argument("copies", type=Path, help="Python file with the planted bugs and their graders")
    test.add_argument("--pack", type=Path, required=True, help="folder with your promises and their tests")
    test.add_argument("--source", type=Path, required=True, help="folder with the correct app")
    test.add_argument("--name", required=True, help="folder for the results. The same name continues")
    test.add_argument("--verify", action="store_true", help="only check the graders")
    test.add_argument("--rounds", type=int, default=3, help="runs of each copy. 0 only prints the score")
    test.add_argument("--parallel", type=int, default=1, help="copies tested at the same time")
    test.add_argument("--budget", type=float, default=50, help="most dollars for the whole exam")
    add_settings(test)
    test.set_defaults(call=cmd_exam)

    args = parser.parse_args()
    try:
        return args.call(args)
    except (PackError, SetupError, AppWontStart) as exc:
        print(f"teruji: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
