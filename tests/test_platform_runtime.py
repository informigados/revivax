import io
import json
import os
from pathlib import Path
import socket
import subprocess
import time
from urllib.error import URLError
from urllib.request import Request, urlopen
import zipfile

import pytest

from core import __version__
from core import runtime_paths
from web.app import _normalize_scan_target_input


def test_user_data_directory_is_platform_specific(monkeypatch, tmp_path):
    monkeypatch.delenv("REVIVAX_HOME", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(runtime_paths.sys, "platform", "darwin")
    assert runtime_paths.get_runtime_root() == tmp_path / "Library" / "Application Support" / "RevivaX"
    monkeypatch.setattr(runtime_paths.sys, "platform", "linux")
    monkeypatch.setenv("XDG_DATA_HOME", "relative/path")
    assert runtime_paths.get_runtime_root() == tmp_path / ".local" / "share" / "revivax"
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg data"))
    assert runtime_paths.get_runtime_root() == tmp_path / "xdg data" / "revivax"
    monkeypatch.setenv("REVIVAX_HOME", str(tmp_path / "runtime"))
    assert runtime_paths.get_runtime_root() == tmp_path / "runtime"


@pytest.mark.skipif(os.name == "nt", reason="POSIX file type")
def test_posix_scan_accepts_mount_paths_and_rejects_named_pipes(tmp_path):
    path = tmp_path.resolve()
    assert _normalize_scan_target_input(str(path)) == str(path)
    image = path / "image.dd"
    image.write_bytes(b"image data")
    assert _normalize_scan_target_input(str(image)) == str(image)
    fifo = path / "pipe"
    os.mkfifo(fifo)
    with pytest.raises(ValueError):
        _normalize_scan_target_input(str(fifo))


@pytest.mark.skipif(not os.environ.get("REVIVAX_TEST_EXECUTABLE"), reason="packaged smoke test")
def test_packaged_image_scan_and_repair(tmp_path):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("example.txt", "Recovery fixture")
    image = tmp_path / "source.img"
    image.write_bytes(data.getvalue().split(b"PK\x01\x02", 1)[0])
    output = tmp_path / "recovered"

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    env = {**os.environ, "REVIVAX_HOME": str(tmp_path / "runtime")}
    if os.name == "nt":
        env["__COMPAT_LAYER"] = "RunAsInvoker"

    def api(endpoint, payload=None):
        body = json.dumps(payload).encode() if payload is not None else None
        request = Request(url + endpoint, data=body, headers={"Content-Type": "application/json"})
        with urlopen(request, timeout=2) as response:
            return json.load(response)

    def wait_for(probe):
        deadline = time.monotonic() + 30
        while process.poll() is None and time.monotonic() < deadline:
            try:
                value = probe()
                if value:
                    return value
            except URLError:
                pass
            time.sleep(0.1)
        pytest.fail(f"Packaged application did not complete the operation on port {port}.")

    def page_ready():
        with urlopen(url, timeout=2) as response:
            return __version__.encode() in response.read()

    with subprocess.Popen(
        [os.environ["REVIVAX_TEST_EXECUTABLE"], "--no-browser", "--port", str(port)],
        env=env,
    ) as process:
        try:
            wait_for(page_ready)
            scan = api("/api/scan/start", {"drive": str(image), "mode": "deep", "file_types": ["zip"]})
            job_id = scan["job_id"]
            wait_for(lambda: api("/api/scan/progress")["progress"]["status"] == "completed")
            assert api(f"/api/scan/results?job_id={job_id}")["total"] == 1
            assert api("/api/recover/start", {
                "indices": [0], "job_id": job_id, "output_dir": str(output), "attempt_repair": True,
            })["success"]
            result, = wait_for(lambda: api("/api/recover/results")["results"])
            assert Path(result["recovered_path"]).read_bytes() == image.read_bytes()
            with zipfile.ZipFile(result["repair"]["repaired_path"]) as archive:
                assert archive.read("example.txt") == b"Recovery fixture"
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)
