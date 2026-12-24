"""Scores Teruji on the copies in a file. For those who work on Teruji: it is not in the package.

uv run python -m exam exam/blog.py --pack packs/blog --source targets/blog --name blog
"""

import argparse
import sys
from dataclasses import fields
from pathlib import Path

from exam import Exam, load, score
from teruji.agents import MODELS
from teruji.cli import add_settings, run_pack, say
from teruji.loop import Settings
from teruji.pack import Pack
from teruji.tools import ready


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m exam", description=__doc__.splitlines()[0])
    parser.add_argument("copies", type=Path, help="Python file with the planted bugs and their graders")
    parser.add_argument("--pack", type=Path, required=True, help="folder with the promises and their tests")
    parser.add_argument("--source", type=Path, required=True, help="folder with the correct app")
    parser.add_argument("--name", required=True, help="folder for the results. The same name continues")
    parser.add_argument("--state", type=Path, default=Path("state"), help="folder where the results are kept")
    parser.add_argument("--verify", action="store_true", help="only check the graders")
    parser.add_argument("--rounds", type=int, default=3, help="runs of each copy. 0 only prints the score")
    parser.add_argument("--parallel", type=int, default=1, help="copies tested at the same time")
    parser.add_argument("--budget", type=float, default=50, help="most dollars for the whole exam")
    add_settings(parser)
    args = parser.parse_args()
    ready(say)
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


if __name__ == "__main__":
    sys.exit(main())
