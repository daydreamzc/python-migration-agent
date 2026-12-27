"""Fetch the two pinned PyPI source distributions into new, separate directories."""

import hashlib
import io
import json
import shutil
import tarfile
import tempfile
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent / "fixtures"
SOURCES = {
    "xarray": (
        "2025.12.0",
        "73f6a6fadccc69c4d45bdd70821a47c72de078a8a0313ff8b1e97cd54ac59fed",
    ),
    "seaborn": (
        "0.12.2",
        "374645f36509d0dcab895cba5b47daf0586f77bfe3b36c97c607db7da5be0139",
    ),
}


def fetch(name, version, digest):
    destination = ROOT / name
    if destination.exists():
        print(f"Existing source directory preserved: {destination}")
        return
    with urlopen(
        f"https://pypi.org/pypi/{name}/{version}/json", timeout=30
    ) as response:
        files = json.load(response)["urls"]
    entry = next(file for file in files if file["packagetype"] == "sdist")
    with urlopen(entry["url"], timeout=90) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"Digest mismatch: {name}")
    with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
        stage = Path(temporary) / name
        stage.mkdir()
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
            for member in archive:
                if not member.isfile():
                    continue
                path = stage.joinpath(*Path(member.name).parts[1:])
                if not path.resolve().is_relative_to(stage.resolve()):
                    raise ValueError("Unexpected archive member")
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("wb") as target:
                    shutil.copyfileobj(archive.extractfile(member), target)
        stage.rename(destination)
    print(name, version, digest)


if __name__ == "__main__":
    ROOT.mkdir(exist_ok=True)
    for package, (release, sha) in SOURCES.items():
        fetch(package, release, sha)
