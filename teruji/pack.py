import hashlib
import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from stat import S_ISREG

import yaml

FORMAT = 1
KINDS = {"api-backend"}
MIN_HIDDEN = 2
FILE_KEYS = {"desc", "labels", "vars", "steps"}
STEP_KEYS = {"desc", "req", "db", "exec", "test", "bind"}
PLAIN = {f"tag:yaml.org,2002:{t}" for t in ("map", "seq", "str", "int", "float", "bool", "null", "timestamp", "merge")}
ADDED = 1_000_000  # characters that the aliases of one file may add to it
LARGEST = 5_000_000  # bytes of one file. As YAML that can take 200 times as much memory
PERSON, PROMISES = "person", "promises.md"  # the source of a rule that no doc holds, and the file with their words


class PackError(Exception):
    pass


@dataclass(frozen=True)
class Scenario:
    id: str
    rule: str
    path: Path
    hidden: bool

    @property
    def desc(self) -> str:
        return yaml.safe_load(self.path.read_text())["desc"]


def load_yaml(text: str):
    """The data of a text that Teruji did not write.

    An alias has a few characters and stands for a part of any size, which can hold aliases too. What they stand for is
    counted before anything is built.
    """
    sizes, parts = {}, [[None, 0]]
    for event in yaml.parse(text, Loader=yaml.CSafeLoader):
        if isinstance(event, yaml.CollectionStartEvent):
            sizes[event.anchor] = math.inf  # until it ends, because a part can hold itself
            parts.append([event.anchor, 1])
            continue
        if isinstance(event, yaml.CollectionEndEvent):
            anchor, size = parts.pop()
        elif isinstance(event, yaml.ScalarEvent):
            anchor, size = event.anchor, len(event.value) + 1
        elif isinstance(event, yaml.AliasEvent):
            anchor, size = None, sizes.get(event.anchor, 0)
        else:
            continue
        sizes[anchor] = size
        parts[-1][1] += size
        if parts[-1][1] > len(text) + ADDED:  # at once, because the next line can make it ten times as much
            raise yaml.YAMLError(f"its aliases stand for more than {ADDED:,} characters")
    return yaml.load(text, Loader=yaml.CSafeLoader)


def require_little(size: int, name: str, most: int = LARGEST) -> None:
    if size > most:
        raise PackError(f"{name}: more than {most / 10**6:g} MB. Teruji does not read that much")


def readable(path: Path, most: int = LARGEST) -> Path:
    """The same path, if the file there can be read to its end.

    A named pipe has none, and a file of zeros can be larger than the disk that it is on.
    """
    about = path.stat()
    if not S_ISREG(about.st_mode):
        raise PackError(f"{path.name}: not a file")
    require_little(about.st_size, path.name, most)
    return path


def read_yaml(path: Path) -> dict:
    try:
        data = load_yaml(readable(path).read_text())
    except (OSError, yaml.YAMLError) as exc:
        raise PackError(f"{path.name}: {exc}") from None
    if not isinstance(data, dict):
        raise PackError(f"{path.name}: expected a mapping")
    return data


def squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def named_steps(steps) -> bool:
    return isinstance(steps, dict) and all(isinstance(n, str) and isinstance(s, dict) for n, s in steps.items())


def step_problems(name: str, step: dict) -> list[str]:
    """What would let a step reach more than the app: runn has other kinds of step, and a name ends up in a shell."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        return [f"step {name!r}: a name has only letters, digits, `_` and `-`"]
    found = [f"step {name}: unknown key `{k}`" for k in step.keys() - STEP_KEYS]
    if "exec" in step and not (
        isinstance(step["exec"], dict)
        and step["exec"].get("command") == "race"
        and step["exec"].keys() == {"command", "stdin"}
    ):
        found.append(f"step {name}: `exec` may only run `race` with `stdin`")
    return found


def spec_problems(path: Path) -> list[str]:
    """What could make a reader of the OpenAPI file fetch something else, from this computer: a `$ref` that leaves it.

    runn reads the file itself, so what it may understand in another way than this check is refused as well.
    """
    if not path.is_file():
        return []  # `problems` says that it is missing
    try:
        todo = [yaml.compose(readable(path).read_text(), Loader=yaml.CSafeLoader)]
    except (OSError, ValueError, yaml.YAMLError) as exc:
        return [f"{path.name}: {exc}"]
    found, outside, seen = set(), set(), set()
    while todo:
        node = todo.pop()
        if node is None or id(node) in seen:  # an anchor can put a part inside itself
            continue
        seen.add(id(node))
        if node.tag not in PLAIN:
            found.add(f"`{node.tag.replace('tag:yaml.org,2002:', '!!')}` is not plain data")
        if isinstance(node, yaml.MappingNode):
            keys = Counter(key.value for key, _ in node.value if isinstance(key, yaml.ScalarNode))
            found |= {f"the key `{key}` is there twice" for key, times in keys.items() if times > 1}
            outside |= {
                value.value
                for key, value in node.value
                if key.value == "$ref" and isinstance(value, yaml.ScalarNode) and not value.value.startswith("#")
            }
            todo += [part for pair in node.value for part in pair]
        elif isinstance(node, yaml.SequenceNode):
            todo += node.value
    if outside:
        found.add(f"a `$ref` must start with `#`. These leave the file: {', '.join(sorted(outside)[:3])}")
    return [f"{path.name}: {p}" for p in sorted(found)]


def file_problems(path: Path, rules: dict) -> list[str]:
    try:
        data = read_yaml(path)
    except PackError as exc:
        return [str(exc)]
    found = [f"unknown key `{k}`" for k in data.keys() - FILE_KEYS]
    if not isinstance(data.get("desc"), str):
        found.append("needs a `desc`")
    labels = data.get("labels")
    if not (isinstance(labels, list) and len(labels) == 1 and labels[0] in rules):
        found.append("`labels` must hold the id of one rule")
    steps = data.get("steps")
    if not named_steps(steps):
        return [f"{path.name}: {p}" for p in [*found, "`steps` must be a mapping of named steps"]]
    for name, step in steps.items():
        found += step_problems(name, step)
        if name.startswith("proof") and not ("test" in step and ("req" in step or "exec" in step)):
            found.append(f"step {name}: a proof step needs a request and a `test`")
    if not any(name.startswith("proof") for name in steps):
        found.append("needs a step whose name starts with `proof`")
    return [f"{path.name}: {p}" for p in found]


def profile_of(pack: Path) -> Path | None:
    """The profile that a pack is made from, which writes it anew at every check. Other packs have none."""
    folder = pack.resolve().parent
    return folder if (folder / "promises").is_dir() else None


class Pack:
    """`discovered/` holds suggestions that wait for a person. Nothing runs them, so the lock does not cover them."""

    def __init__(self, path: Path | str) -> None:
        self.dir = Path(path).resolve()
        if not (self.dir / "app.yaml").is_file():
            raise PackError(f"there is no profile in {self.dir}: it has no app.yaml")
        self.app = read_yaml(self.dir / "app.yaml")
        if self.app.get("format", FORMAT) != FORMAT:
            raise PackError(f"app.yaml: format {self.app['format']} is not supported, only {FORMAT}")
        if self.app.get("kind", "api-backend") not in KINDS:
            raise PackError(f"app.yaml: kind {self.app['kind']} is not supported, only {', '.join(sorted(KINDS))}")
        self.rules = read_yaml(self.dir / "rules.yaml")
        self.scenarios = self.load("scenarios", hidden=False)
        self.hidden = self.load("hidden", hidden=True)

    def load(self, folder: str, hidden: bool) -> list[Scenario]:
        found = []
        for path in sorted((self.dir / folder).glob("*.yml")):
            labels = read_yaml(path).get("labels") or [""]
            found.append(Scenario(path.stem, str(labels[0]), path, hidden))
        return found

    def guesses(self, source: Path) -> list[str]:
        """Rules whose quote is not in the file they name, or not among the words that a person said."""
        texts: dict[str, str] = {}
        found, size = [], 0
        for rule_id, rule in self.rules.items():
            name = rule.get("source", "")
            root = self.dir if name == PERSON else source
            path = (root / (PROMISES if name == PERSON else name)).resolve()
            if name not in texts:
                inside = path.is_relative_to(root.resolve()) and path.is_file()
                texts[name] = squash(readable(path).read_text()) if inside else ""
                size += len(texts[name])
                require_little(size, "the sources in rules.yaml together", 10 * LARGEST)
            if not rule.get("quote") or squash(rule["quote"]) not in texts[name]:
                found.append(rule_id)
        return found

    def problems(self) -> list[str]:
        found = [p for s in (*self.scenarios, *self.hidden) for p in file_problems(s.path, self.rules)]
        for key in ("port", "health", "migrate", "env", "openapi", "source"):
            if key not in self.app:
                found.append(f"app.yaml: needs `{key}`")
        if "openapi" in self.app and not (self.dir / self.app["openapi"]).is_file():
            found.append(f"app.yaml: {self.app['openapi']} is missing")
        found += spec_problems(self.dir / str(self.app.get("openapi")))
        prelude = self.app.get("prelude") or {}
        if not named_steps(prelude):
            found.append("app.yaml: `prelude` must be a mapping of named steps")
        else:
            found += [f"app.yaml: {p}" for name, step in prelude.items() for p in step_problems(name, step)]
        for rule in self.rules:
            shown = sum(s.rule == rule for s in self.scenarios)
            hidden = sum(s.rule == rule for s in self.hidden)
            if not shown:
                found.append(f"rule {rule}: needs a scenario")
            if hidden < MIN_HIDDEN:
                found.append(f"rule {rule}: needs {MIN_HIDDEN} hidden variants, has {hidden}")
        names = [s.id for s in (*self.scenarios, *self.hidden)]
        found += [f"{n}: used by a scenario and a hidden variant" for n in {n for n in names if names.count(n) > 1}]
        return found

    def digests(self) -> dict[str, str]:
        return {
            str(p.relative_to(self.dir)): hashlib.sha256(readable(p).read_bytes()).hexdigest()
            for p in sorted(self.dir.rglob("*"))
            if p.is_file() and p.name not in {"pack.lock", ".DS_Store"} and p.parent != self.dir / "discovered"
        }

    def lock(self) -> None:
        """Same layout as `sha256sum`."""
        (self.dir / "pack.lock").unlink(missing_ok=True)  # if it is a link, what it leads to stays as it is
        (self.dir / "pack.lock").write_text("".join(f"{d}  {name}\n" for name, d in self.digests().items()))

    def changed_since_lock(self) -> list[str]:
        """Files that differ from what was approved. Raises if nothing was approved."""
        path = self.dir / "pack.lock"
        if not path.is_file():
            raise PackError("the pack is not approved: run `teruji approve`")
        lines = readable(path).read_text().splitlines()
        locked = {name: digest for digest, name in (line.split("  ", 1) for line in lines)}
        now = self.digests()
        return sorted(n for n in locked.keys() | now.keys() if locked.get(n) != now.get(n))

    def require_lock(self) -> None:
        if changed := self.changed_since_lock():
            raise PackError(f"changed since approval: {', '.join(changed)}")
