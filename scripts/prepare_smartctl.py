"""Stage the pinned smartmontools release for a native RevivaX build."""

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
from tempfile import TemporaryDirectory
from urllib.request import urlopen


VERSION = "7.5"
RELEASE = "https://github.com/smartmontools/smartmontools/releases/download/RELEASE_7_5"
SOURCE = f"smartmontools-{VERSION}.tar.gz"
WINDOWS = f"smartmontools-{VERSION}.win32-setup.exe"
# Verified against the official detached signatures and the fingerprint
# 0C9577FD2C4CFCB4B9A599640A30812EFF3AEFF5 before pinning this release.
SHA256 = {
    SOURCE: "690b83ca331378da9ea0d9d61008c4b22dde391387b9bbad7f29387f2595f76e",
    WINDOWS: "896337fcc253220614cf8cdbd5cf2321c5aa326a37a04160a672a281e6104c70",
}


def verify_sha256(path, expected):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest() == expected


def fetch(name, work, upstream=None):
    target = work / name
    if upstream:
        shutil.copy2(upstream / name, target)
    else:
        with urlopen(f"{RELEASE}/{name}", timeout=45) as response, target.open("xb") as stream:
            shutil.copyfileobj(response, stream)
    if not verify_sha256(target, SHA256[name]):
        raise ValueError(f"SHA-256 mismatch for {name}")
    return target


def windows_extractor(explicit):
    candidate = explicit or os.environ.get("REVIVAX_7ZIP") or shutil.which("7z")
    if candidate:
        return candidate
    for root in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
        if root:
            path = Path(root) / "7-Zip" / "7z.exe"
            if path.is_file():
                return str(path)
    raise FileNotFoundError("7-Zip is required to build the Windows package")


def prepare(output, upstream=None, extractor=None):
    from sys import platform

    with TemporaryDirectory(prefix="revivax-smart-build-") as temporary:
        work = Path(temporary)
        source_archive = fetch(SOURCE, work, upstream)
        source_folder = work / f"smartmontools-{VERSION}"
        with tarfile.open(source_archive, "r:gz") as archive:
            with archive.extractfile(f"{source_folder.name}/COPYING") as license_file:
                license_text = license_file.read()
        executable = "smartctl.exe" if os.name == "nt" else "smartctl"
        if os.name == "nt":
            installer = fetch(WINDOWS, work, upstream)
            subprocess.run(
                [windows_extractor(extractor), "x", "-y", f"-o{work}", str(installer),
                 "bin/smartctl.exe", "bin/drivedb.h"],
                check=True, timeout=60,
            )
            binary = work / "bin" / executable
            database = work / "bin" / "drivedb.h"
        elif platform == "darwin" or platform.startswith("linux"):
            # The complete tarball was checked against the signed upstream release.
            subprocess.run(["tar", "-xzf", str(source_archive), "-C", str(work)], check=True, timeout=60)
            subprocess.run(
                ["./configure", "--without-libcap-ng", "--without-libsystemd", "--with-nvme-devicescan"],
                cwd=source_folder, check=True, timeout=180,
            )
            subprocess.run(
                ["make", f"-j{min(os.cpu_count() or 1, 4)}", "smartctl"],
                cwd=source_folder, check=True, timeout=600,
            )
            binary = source_folder / executable
            database = source_folder / "drivedb.h"
        else:
            raise OSError(f"No RevivaX package for {platform}")

        completed = subprocess.run([str(binary), "--version"], capture_output=True, text=True, check=True, timeout=10)
        if not completed.stdout.startswith(f"smartctl {VERSION} "):
            raise ValueError("Unexpected smartctl version")
        output.mkdir(parents=True, exist_ok=True)
        shutil.copy2(binary, output / executable)
        shutil.copy2(database, output / "drivedb.h")
        shutil.copy2(source_archive, output / SOURCE)
        (output / "SMARTMONTOOLS-COPYING.txt").write_bytes(license_text)
        print(completed.stdout.splitlines()[0])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("build/smartmontools"))
    parser.add_argument("--upstream-dir", type=Path)
    parser.add_argument("--seven-zip")
    args = parser.parse_args()
    prepare(args.output, args.upstream_dir, args.seven_zip)
