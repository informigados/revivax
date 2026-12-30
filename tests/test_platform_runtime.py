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
from core.io import devices
from core.scanner import DiskScanner, ScanMode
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


def test_linux_topology_follows_partition_and_device_mapper_backing(tmp_path):
    first = tmp_path / "sda"
    partition = first / "sda2"
    second = tmp_path / "sdb"
    mapper = tmp_path / "dm-0"
    (first / "slaves").mkdir(parents=True)
    (second / "slaves").mkdir(parents=True)
    partition.mkdir()
    (partition / "partition").write_text("2")
    (mapper / "slaves").mkdir(parents=True)
    if os.name == "nt":
        # Windows often disallows unprivileged symlink creation. The partition
        # normalization still verifies the common-disk identity.
        assert devices._linux_backing_devices(partition) == {first}
    else:
        (mapper / "slaves" / "sda2").symlink_to(partition, target_is_directory=True)
        (mapper / "slaves" / "sdb").symlink_to(second, target_is_directory=True)
        assert devices._linux_backing_devices(mapper) == {first, second}


def test_macos_apfs_snapshots_share_physical_stores(monkeypatch):
    rows = {
        "disk1s1s1": {"PartOfWhole": "disk1"},
        "disk2s2": {"ParentWholeDisk": "disk2"},
        "disk2": {"VirtualOrPhysical": "Physical"},
        "disk3s2": {"ParentWholeDisk": "disk3"},
        "disk3": {"VirtualOrPhysical": "Physical"},
    }
    monkeypatch.setattr(devices, "_diskutil", lambda *args: rows[args[-1]])
    mapping = devices._mac_apfs_stores([{
        "ContainerReference": "disk1",
        "PhysicalStores": [{"DeviceIdentifier": "disk2s2"}, {"DeviceIdentifier": "disk3s2"}],
        "Volumes": [{"DeviceIdentifier": "disk1s1"}],
    }])
    assert devices._mac_backing_devices("disk1s1s1", mapping) == {"disk2", "disk3"}
    assert devices._mac_backing_devices("disk2s2", mapping) == {"disk2"}


def test_native_write_destination_fails_closed(monkeypatch, tmp_path):
    monkeypatch.setattr(devices.sys, "platform", "linux")
    disk = devices.NativeDisk("/dev/fake", 1024, 512, 17, "fixture")
    monkeypatch.setattr(devices, "_linux_sysfs", lambda _id: Path("same-physical-disk"))
    monkeypatch.setattr(devices, "_linux_backing_devices", lambda node: {node})
    assert devices.destination_is_on_disk(disk, tmp_path / "new")

    def inaccessible(_device_id):
        raise FileNotFoundError("topology is unavailable")

    monkeypatch.setattr(devices, "_linux_sysfs", inaccessible)
    assert devices.destination_is_on_disk(disk, tmp_path / "new")


def test_device_aliases_must_resolve_inside_device_directory(monkeypatch, tmp_path):
    root = tmp_path / "dev"
    aliases = root / "disk" / "by-id"
    aliases.mkdir(parents=True)
    device = root / "sda"
    device.touch()
    outside = tmp_path / "outside"
    outside.touch()
    try:
        (aliases / "valid").symlink_to(device)
        (aliases / "external").symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are unavailable")
    monkeypatch.setattr(devices, "DEV_ROOT", root)

    assert devices._device_entry(aliases / "valid") == device
    assert devices._device_entry(aliases / "external") is None
    assert devices._device_entry(root / ".." / "outside") is None
    with pytest.raises(ValueError):
        devices._device_entry(outside)


@pytest.mark.skipif(not os.environ.get("REVIVAX_NATIVE_TEST_DISK"), reason="disposable POSIX disk fixture")
def test_native_device_fixture():
    source = os.environ["REVIVAX_NATIVE_TEST_DISK"]
    data = Path(os.environ["REVIVAX_NATIVE_TEST_IMAGE"]).read_bytes()
    disk = devices.native_disk(source)
    assert disk and disk.size == len(data)
    with devices.open_native_disk(disk)[0] as handle:
        handle.seek(509)
        assert handle.read(32) == data[509:541]
    rows = DiskScanner().scan_drive(source, ScanMode.DEEP, ["zip"])
    assert [(item.offset, item.extension) for item in rows] == [(512, "zip")]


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
            assert api("/api/smart/status")["engine"] == "bundled"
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

            samples = tmp_path / 'preview-samples'
            samples.mkdir()
            (samples / 'notes.txt').write_text('Read-only preview fixture', encoding='utf-8')
            scan = api('/api/scan/start', {'drive': str(samples), 'file_types': ['txt']})
            job_id = scan['job_id']
            wait_for(lambda: api('/api/scan/progress')['progress']['status'] == 'completed')
            preview = api('/api/scan/preview', {'job_id': job_id, 'index': 0})['preview']
            assert preview == {'kind': 'text', 'text': 'Read-only preview fixture', 'truncated': False}
            assert job_id in api('/api/sessions')['sessions']
            bundle = api('/api/sessions/export', {'job_id': job_id})['session']
            assert api('/api/sessions/import', bundle)['success']
            assert api('/api/scan/results')['session_readable'] is False
            assert api('/api/sessions/open', {'id': job_id})['success']
            assert api('/api/scan/results')['session_readable'] is True
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)
