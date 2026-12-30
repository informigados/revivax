"""Generate reproducible recovery fixtures and measure byte-for-byte results."""

import argparse
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import platform
import struct
import threading
import time
import zlib
from zipfile import ZipFile, ZipInfo

import psutil

from core import __version__
from core.carver import FileCarver
from core.scanner import DiskScanner, ScanMode


def digest(path):
    with path.open('rb') as stream:
        return sha256_stream(stream)


def sha256_stream(stream):
    value = sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b''):
        value.update(block)
    return value.hexdigest()


def png_chunk(kind, payload=b''):
    content = kind + payload
    return struct.pack('>I', len(payload)) + content + struct.pack('>I', zlib.crc32(content))


def fixtures(root):
    archive = BytesIO()
    with ZipFile(archive, 'w') as package:
        package.writestr(ZipInfo('fixture.txt'), b'RevivaX benchmark version 1\n')
    zip_file = archive.getvalue()
    header = b'\x89PNG\r\n\x1a\n' + png_chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 2, 0, 0, 0))
    first = header + png_chunk(b'tEXt', b'Note\x00' + b'x' * 462)
    assert len(first) == 512
    tail = png_chunk(b'IDAT', zlib.compress(b'\x00\x04\x80\xa0')) + png_chunk(b'IEND')
    png = first + tail
    raw = bytes(4096) + zip_file + bytes(4096) + png + bytes(4096)

    fat = bytearray(8192)
    fat[:3] = b'\xeb\x58\x90'
    struct.pack_into('<HBHB', fat, 11, 512, 1, 1, 1)
    fat[21] = 0xf8
    struct.pack_into('<II', fat, 32, 16, 1)
    struct.pack_into('<IH', fat, 44, 2, 1)
    fat[82:90], fat[510:512] = b'FAT32   ', b'\x55\xaa'
    struct.pack_into('<III', fat, 512, 0x0ffffff8, 0x0fffffff, 0x0fffffff)
    fat[1024:1036] = b'\xe5ELETED ZIP\x20'
    struct.pack_into('<HI', fat, 1050, 3, len(zip_file))
    fat[1536:1536 + len(zip_file)] = zip_file

    scenarios = {
        'intact': (raw, [('fixture.zip', zip_file), ('picture.png', png)], []),
        'deleted-fat32': (fat, [('fixture.zip', zip_file)], []),
        'fragmented': (bytes(4096) + first + bytes(512) + tail + bytes(2048), [('picture.png', png)], []),
        'overwritten': (bytes(4096) + first + bytes(len(tail)) + bytes(2048), [], [png]),
        'damaged-partition-table': (bytes(446) + b'\0\0\0\0\x83' + bytes(61) + raw, [('fixture.zip', zip_file), ('picture.png', png)], []),
    }
    manifest = {'version': 1, 'cases': {}}
    root.mkdir(parents=True, exist_ok=True)
    for name, (image, expected, damaged) in scenarios.items():
        path = root / f'{name}.img'
        path.write_bytes(image)
        manifest['cases'][name] = {
            'image': path.name, 'image_sha256': digest(path),
            'expected': [{'name': filename, 'sha256': sha256(data).hexdigest()} for filename, data in expected],
            'overwritten_originals': [sha256(data).hexdigest() for data in damaged],
        }
    return manifest


def score(extracted, case):
    expected = {item['sha256']: item['name'] for item in case['expected']}
    files = [item for item in extracted.rglob('*') if item.is_file() and not item.is_symlink()]
    found = [(digest(item), item.name) for item in files]
    hits = {checksum for checksum, _ in found if checksum in expected}
    return {
        'expected': len(expected), 'exact': len(hits), 'files': len(files),
        'expected_names_matched': len({checksum for checksum, name in found if expected.get(checksum) == name}),
        'nonmatching_outputs': sum(checksum not in expected for checksum, _ in found),
        'duplicate_exact_outputs': sum(checksum in expected for checksum, _ in found) - len(hits),
    }


def run_revivax(root, destination, name, case):
    output = destination / name
    output.mkdir(parents=True)
    path = root / case['image']
    process = psutil.Process()
    samples = [process.memory_info().rss]
    stop = threading.Event()

    def sample_memory():
        while not stop.wait(.05):
            samples.append(process.memory_info().rss)

    worker = threading.Thread(target=sample_memory, daemon=True)
    started = time.perf_counter()
    worker.start()
    try:
        rows = DiskScanner().scan_drive(str(path), ScanMode.DEEP, ['zip', 'png'])
        results = FileCarver(str(output)).carve_multiple(str(path), rows)
    finally:
        stop.set()
        worker.join()
    samples.append(process.memory_info().rss)
    return {**score(output, case), 'candidates': len(rows),
            'failed_extractions': sum(not item.success for item in results),
            'seconds': round(time.perf_counter() - started, 4), 'sampled_peak_rss_bytes': max(samples)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path, help='New directory for fixtures and results')
    parser.add_argument('--fixtures-only', action='store_true')
    parser.add_argument('--compare', type=Path, help='Existing results, in subdirectories named after fixture cases')
    parser.add_argument('--tool', help='Product, version, edition and scan mode for comparison results')
    args = parser.parse_args()
    if args.compare and not args.tool:
        parser.error('--compare requires --tool')
    args.directory.mkdir(parents=True, exist_ok=False)
    inputs = args.directory / 'images'
    manifest = fixtures(inputs)
    (args.directory / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    if args.fixtures_only:
        return
    started = time.perf_counter()
    cases = {name: run_revivax(inputs, args.directory / 'recovered', name, case)
             for name, case in manifest['cases'].items()}
    report = {'version': 1, 'os': platform.platform(), 'architecture': platform.machine(),
              'tool': f'RevivaX {__version__}, deep scan', 'cases': cases,
              'elapsed_seconds': round(time.perf_counter() - started, 4)}
    if args.compare:
        report['comparison'] = {'tool': args.tool, 'cases': {
            name: score(args.compare / name, case) for name, case in manifest['cases'].items()
        }}
    (args.directory / 'benchmark.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    for name, result in cases.items():
        print(f"{name}: {result['exact']}/{result['expected']} byte-identical, {result['nonmatching_outputs']} other outputs")


if __name__ == '__main__':
    main()
