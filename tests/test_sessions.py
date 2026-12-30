from pathlib import Path

import pytest

from core.recovery import RecoveryManager
from core.scanner import ScanMode
from web import app as webapp


@pytest.fixture
def sessions(tmp_path, monkeypatch):
    manager = RecoveryManager(output_dir=str(tmp_path / 'recovered'), logs_dir=str(tmp_path / 'logs'))
    monkeypatch.setattr(webapp, 'recovery_manager', manager)
    monkeypatch.setattr(webapp, '_operation_worker', None)
    return manager


def test_completed_folder_session_reopens_and_blocks_changed_candidates(tmp_path, sessions):
    source = tmp_path / 'source'
    source.mkdir()
    notes = source / 'Código.txt'
    notes.write_text('expected content', encoding='utf-8')
    original = sessions.start_scan_only(str(source))
    restarted = RecoveryManager(output_dir=str(tmp_path / 'recovered'), logs_dir=str(tmp_path / 'logs'))
    assert restarted.list_scan_sessions() == [original.id]
    job = restarted.open_scan_session(original.id)
    assert job.session_access == 'local'
    assert job.scan_results[0].metadata['modified_source'] == 'folder'
    assert restarted.can_read_session(job, job.scan_results)
    results = restarted.carve_selected(str(source), job.scan_results)
    assert Path(results[0].recovered_path).read_text(encoding='utf-8') == 'expected content'
    notes.write_text('changed content', encoding='utf-8')
    assert not restarted.can_read_session(job, job.scan_results)


def test_cancelled_image_session_exports_imports_and_rejects_a_substituted_image(tmp_path, sessions, monkeypatch):
    from io import BytesIO
    from zipfile import ZipFile

    output = BytesIO()
    with ZipFile(output, 'w') as archive:
        archive.writestr('readme.txt', 'bytes for session test')
    source = tmp_path / 'image.img'
    source.write_bytes(bytes(512) + output.getvalue())
    scan = sessions.scanner.scan_drive

    def stop_after_finding(*args, **kwargs):
        results = scan(*args, **kwargs)
        sessions.scanner.stop()
        return results

    monkeypatch.setattr(sessions.scanner, 'scan_drive', stop_after_finding)
    job = sessions.start_scan_only(str(source), ScanMode.DEEP, ['zip'])
    assert job.scan_status == 'cancelled'
    with webapp.app.test_client() as client:
        assert client.get('/api/sessions').get_json()['sessions'] == [job.id]
        bundle = client.post('/api/sessions/export', json={'job_id': job.id}).get_json()['session']
        assert bundle['status'] == 'cancelled'
        assert 'snapshot' not in bundle and len(bundle['rows']) == 1
        bundle['rows'][0]['metadata']['source_device'] = str(tmp_path / 'other.img')
        assert client.post('/api/sessions/import', json=bundle).get_json()['success']
        assert 'source_device' not in sessions.get_current_job().scan_results[0].metadata
        assert client.get('/api/scan/results').get_json()['session_readable'] is False
        assert client.post('/api/scan/preview', json={'index': 0, 'job_id': job.id}).get_json()['preview']['reason'] == 'sessionUnavailable'
        assert client.post('/api/recover/start', json={'indices': [0], 'job_id': job.id}).status_code == 409
        assert client.post('/api/sessions/open', json={'id': job.id}).status_code == 200
        assert client.post('/api/scan/preview', json={'index': 0, 'job_id': job.id}).get_json()['preview']['kind'] == 'archive'
        source.write_bytes(bytes(source.stat().st_size))
        assert client.get('/api/scan/results').get_json()['session_readable'] is False
        assert client.post('/api/recover/start', json={'indices': [0], 'job_id': job.id}).status_code == 409
        assert client.post('/api/sessions/open', json={'id': '../image'}).status_code == 400
        bundle['rows'][0]['offset'] = -1
        assert client.post('/api/sessions/import', json=bundle).status_code == 400


def test_session_library_manages_imports_without_replacing_local_scans(tmp_path, sessions):
    source = tmp_path / 'source'
    source.mkdir()
    (source / 'sample.txt').write_text('sample', encoding='utf-8')
    job = sessions.start_scan_only(str(source))
    with webapp.app.test_client() as client:
        history = client.get('/api/sessions?page=50').get_json()
        assert history['page'] == 1 and history['total'] == 1
        assert history['sessions'][0]['row_count'] == 1
        assert history['sessions'][0]['source'] == str(source)
        assert client.get('/api/scan/results').get_json()['results'][0]['file_state'] == 'active'
        bundle = client.post('/api/sessions/export', json={'id': job.id}).get_json()['session']
        bundle['rows'][0]['metadata']['source_device'] = '/dev/not-a-source'
        imported = client.post('/api/sessions/import?save=1', json=bundle).get_json()['job_id']
        assert imported != job.id and sessions.get_current_job() is job
        assert client.get('/api/sessions?page=1').get_json()['sessions'][0]['review_only'] is True
        assert client.post('/api/sessions/open', json={'id': imported}).status_code == 200
        assert not client.get('/api/scan/results').get_json()['session_readable']
        assert 'source_device' not in sessions.get_current_job().scan_results[0].metadata
        assert client.post('/api/sessions/delete', json={'id': '../outside'}).status_code == 400
        assert client.post('/api/sessions/delete', json={'id': imported}).status_code == 200
        assert client.post('/api/sessions/open', json={'id': imported}).status_code == 400
        assert client.get('/api/sessions').get_json()['sessions'] == [job.id]
        assert (source / 'sample.txt').read_text(encoding='utf-8') == 'sample'


def test_session_library_rejects_symlinked_documents(tmp_path, sessions):
    identifier = '20261230_123456_123456'
    target = tmp_path / 'outside.json'
    target.write_text('{}', encoding='utf-8')
    sessions.sessions_dir.mkdir()
    try:
        (sessions.sessions_dir / f'{identifier}.json').symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip('symlinks are unavailable')

    with webapp.app.test_client() as client:
        assert client.get('/api/sessions').get_json()['sessions'] == []
        assert client.post('/api/sessions/open', json={'id': identifier}).status_code == 400
        assert client.post('/api/sessions/delete', json={'id': identifier}).status_code == 400
    assert target.read_text(encoding='utf-8') == '{}'
