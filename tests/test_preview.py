import base64
from io import BytesIO
from zipfile import ZipFile

import pytest
from PIL import Image, PngImagePlugin

from core.carver import FileCarver
from core.preview import TEXT_LIMIT, build_preview
from core.recovery import RecoveryManager, RecoveryStatus
from core.scanner import ScanResult
from web import app as webapp


def candidate(extension, size, *, offset=0, metadata=None):
    return ScanResult(offset=offset, size=size, file_type=extension, extension=extension,
                      confidence=.95, signature_matched='test', metadata=metadata or {})


def test_preview_reads_logical_order_and_respects_initialized_length(tmp_path):
    image = tmp_path / 'source.img'
    image.write_bytes(b'abcdEFGHijkl')
    carver = FileCarver(str(tmp_path / 'out'))
    result = candidate('txt', 8, metadata={
        'filesystem': 'exFAT', 'valid_data_length': 5, 'source_device': str(image),
        'source_extents': [{'offset': 4, 'length': 4}, {'offset': 0, 'length': 4}],
    })
    assert carver.read_candidate_prefix(str(image), result, 3) == b'EFG'
    assert carver.read_candidate_prefix(str(image), result, 8) == b'EFGHa\0\0\0'
    result = candidate('txt', 9, metadata={
        'source_device': str(image), 'cluster_size': 2, 'partition_offset': 2,
        'data_runs': [{'lcn': 2, 'length_clusters': 1}, {'lcn': None, 'length_clusters': 1},
                      {'lcn': 0, 'length_clusters': 3}], 'ntfs_sizes': {'initialized': 7},
    })
    assert carver.read_candidate_prefix(str(image), result, 9) == b'GH\0\0cdE\0\0'
    result = candidate('txt', 6, metadata={'resident_data_b64': 'YWJjZGVm'})
    assert carver.read_candidate_prefix(str(image), result, 2) == b'ab'
    assert not list((tmp_path / 'out').iterdir())


def test_preview_formats_and_content_limits(tmp_path):
    carver = FileCarver(str(tmp_path / 'out'))
    source = tmp_path / 'source.img'
    original = Image.new('RGBA', (900, 400), (40, 80, 150, 127))
    info = PngImagePlugin.PngInfo()
    info.add_text('Comment', 'private original metadata')
    buffer = BytesIO()
    original.save(buffer, 'PNG', pnginfo=info)
    data = buffer.getvalue()
    source.write_bytes(b'prefix' + data)
    preview = build_preview(carver, str(source), candidate('png', len(data), offset=6))
    assert (preview['kind'], preview['width'], preview['height']) == ('image', 900, 400)
    with Image.open(BytesIO(base64.b64decode(preview['png_base64']))) as thumbnail:
        assert max(thumbnail.size) == 720
        assert 'Comment' not in thumbnail.info

    content = ('<script>literal</script>\n' * 5000).encode('utf-16')
    source.write_bytes(content)
    preview = build_preview(carver, str(source), candidate('svg', len(content)))
    assert preview['kind'] == 'text' and preview['truncated']
    assert preview['text'].startswith('<script>literal</script>')
    assert len(preview['text']) < TEXT_LIMIT

    with ZipFile(source, 'w') as archive:
        archive.writestr('../../view.html', '<script>literal</script>')
    preview = build_preview(carver, str(source), candidate('zip', source.stat().st_size))
    assert preview['kind'] == 'archive'
    assert preview['entries'][0]['name'] == '../../view.html'
    assert not (tmp_path / 'view.html').exists()
    assert build_preview(carver, str(source), candidate('png', source.stat().st_size))['reason'] == 'unreadable'
    assert build_preview(carver, str(source), candidate('png', 17 * 1024 * 1024))['reason'] == 'limit'
    assert build_preview(carver, str(source), candidate('pdf', 100))['reason'] == 'unsupported'


@pytest.mark.parametrize('status', [RecoveryStatus.COMPLETED, RecoveryStatus.CANCELLED])
def test_preview_api_uses_only_current_job_candidates(tmp_path, monkeypatch, status):
    source = tmp_path / 'source'
    source.mkdir()
    text = source / 'document.txt'
    text.write_text('Evidence', encoding='utf-8')
    manager = RecoveryManager(output_dir=str(tmp_path / 'output'), logs_dir=str(tmp_path / 'logs'))
    job = manager.start_scan_only(str(source))
    job.status = status
    monkeypatch.setattr(webapp, 'recovery_manager', manager)
    monkeypatch.setattr(webapp, '_operation_worker', None)

    with webapp.app.test_client() as client:
        response = client.post('/api/scan/preview', json={'job_id': job.id, 'index': 0, 'path': 'ignored'})
        assert response.status_code == 200
        assert response.get_json()['preview'] == {'kind': 'text', 'text': 'Evidence', 'truncated': False}
        assert 'no-store' in response.headers['Cache-Control']
        assert not list(manager.carver.output_dir.rglob('*'))
        assert client.post('/api/scan/preview', json={'job_id': 'old', 'index': 0}).status_code == 409
        assert client.post('/api/scan/preview', json={'job_id': job.id, 'index': -1}).status_code == 400
        text.unlink()
        response = client.post('/api/scan/preview', json={'job_id': job.id, 'index': 0})
        assert response.get_json()['preview']['reason'] == 'unreadable'
