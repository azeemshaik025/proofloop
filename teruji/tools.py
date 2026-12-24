"""What Teruji needs on a computer: Docker, which must run, and runn, which it fetches itself."""

import hashlib
import io
import os
import platform
import shutil
import subprocess
import tarfile
import zipfile
from collections.abc import Callable
from urllib.request import urlopen

from teruji.kit import CACHE, TOOLS, SetupError

VERSION = "1.12.0"
# Written here, so that a changed download is noticed even if its list of checksums was changed too
RUNN = {
    "darwin_amd64": "81055331a4b5db99f98ab81fd709d77e956869cffc866cb25a5bc90b65720754",
    "darwin_arm64": "ad17d221ca24a47d3bc07a1dec552dab19c8da07a466633cbe292756bed15b43",
    "linux_amd64": "953eb87d78d149ae89233842f5e16d7430781db784f763c48890ecef6f331f22",
    "linux_arm64": "fdd65e5fe0ae184e7ddff436ebd47eb317d93eccea4c36e5f8badfe735753be1",
}


def ready(say: Callable[[str], None]) -> None:
    check_docker()
    fetch_runn(say)


def check_docker() -> None:
    try:
        done = subprocess.run(["docker", "version"], capture_output=True, text=True, timeout=30)
    except FileNotFoundError:
        raise SetupError(
            "Teruji needs Docker, and there is no `docker` command on this computer. "
            "Install Docker, for example Colima or Docker Desktop, start it and run this again."
        ) from None
    except subprocess.TimeoutExpired:
        done = None
    if done is None or done.returncode:
        # Docker's own last line, because it can also be there and refuse this user
        said = (done.stderr.strip().splitlines() or ["nothing"])[-1] if done else "nothing for 30 seconds"
        raise SetupError(f"Docker is installed but does not answer. Start it and run this again. Docker says: {said}")


def fetch_runn(say: Callable[[str], None]) -> None:
    folder = CACHE / "bin"
    if shutil.which("runn", path=os.pathsep.join([os.environ["PATH"], str(TOOLS), str(folder)])):
        return
    machine = {"x86_64": "amd64", "amd64": "amd64", "arm64": "arm64", "aarch64": "arm64"}.get(platform.machine())
    build = f"{platform.system().lower()}_{machine}"
    releases = "https://github.com/k1LoW/runn/releases"
    if build not in RUNN:
        raise SetupError(f"Teruji cannot fetch runn for this computer. Install runn {VERSION} yourself: {releases}")
    zipped = build.startswith("darwin")
    say(f"Fetching runn {VERSION}, which sends the test requests")
    url = f"{releases}/download/v{VERSION}/runn_v{VERSION}_{build}.{'zip' if zipped else 'tar.gz'}"
    try:
        with urlopen(url, timeout=60) as answer:
            data = answer.read()
    except OSError as exc:
        raise SetupError(f"could not fetch {url}: {exc}") from None
    if hashlib.sha256(data).hexdigest() != RUNN[build]:
        raise SetupError(f"{url} is not the file that Teruji expects, so it was not installed")
    if zipped:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            program = archive.read("runn")
    else:
        with tarfile.open(fileobj=io.BytesIO(data)) as archive:
            program = archive.extractfile("runn").read()
    folder.mkdir(parents=True, exist_ok=True)
    partial = folder / f".runn-{os.getpid()}"
    partial.write_bytes(program)
    partial.chmod(0o755)
    partial.rename(folder / "runn")
