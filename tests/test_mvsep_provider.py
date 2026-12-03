import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from mvsep_provider import MVSEPError, _assert_success, _safe_download_url


class MVSEPProviderTests(unittest.TestCase):
    def test_requires_explicit_result_and_https(self):
        self.assertEqual(_safe_download_url('https://de2.mvsep.com/output.mp3'), 'https://de2.mvsep.com/output.mp3')
        with self.assertRaises(MVSEPError):
            _safe_download_url('http://de2.mvsep.com/output.mp3')

    def test_sanitizes_service_error(self):
        with self.assertRaisesRegex(MVSEPError, 'не смог создать'):
            _assert_success({'success': False, 'data': {'message': 'secret token'}} , 'MVSEP не смог создать обработку.')



    def test_workflow_downloads_only_instrumental_and_reuses_valid_cache(self):
        from mvsep_provider import render
        fixture = Path(__file__).parent / 'fixtures' / 'silence-6s.mp3'
        payload = fixture.read_bytes()
        class Response:
            status_code = 200
            is_redirect = False
            def __init__(self, value=None, content=None): self.value, self.content = value, content
            def raise_for_status(self): pass
            def json(self): return self.value
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def iter_content(self, size): yield self.content
        class Session:
            def __init__(self): self.calls = []
            def get(self, url, **kwargs):
                self.calls.append(('get', url))
                if url.endswith('/app/user'):
                    return Response({'success': True, 'data': {'premium_enabled': 0, 'premium_minutes': 0}})
                if url.startswith('https://de2.mvsep.com/'):
                    return Response(content=payload)
                return Response({'success': True, 'status': 'done', 'data': {
                    'algorithm': 'MDX23C (vocals, instrumental)',
                    'files': [{'type': 'Vocals', 'url': 'https://de2.mvsep.com/vocals.mp3'},
                              {'type': 'Other', 'url': 'https://de2.mvsep.com/instrumental.mp3'}]}})
            def post(self, url, **kwargs):
                self.calls.append(('post', url))
                if url.endswith('/separation/create'):
                    return Response({'success': True, 'data': {'hash': 'job-1'}})
                raise AssertionError('unexpected POST')
        with tempfile.TemporaryDirectory() as folder:
            session = Session()
            result = render(fixture, folder, 'secret', duration=6, session=session, sleep=lambda _: None)
            self.assertTrue(Path(result).is_file())
            self.assertEqual(len([c for c in session.calls if c[0] == 'get' and c[1].startswith('https://de2')]), 1)
            self.assertEqual(session.calls[-1], ('get', 'https://de2.mvsep.com/instrumental.mp3'))
            before = len(session.calls)
            self.assertEqual(render(fixture, folder, '', duration=6, session=session), result)
            self.assertEqual(len(session.calls), before)

    def test_corrupt_http_200_result_is_rejected_and_not_cached(self):
        from mvsep_provider import render
        fixture = Path(__file__).parent / 'fixtures' / 'silence-6s.mp3'
        class Response:
            status_code = 200
            is_redirect = False
            def __init__(self, value=None, content=None): self.value, self.content = value, content
            def raise_for_status(self): pass
            def json(self): return self.value
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def iter_content(self, size): yield self.content
        class Session:
            def get(self, url, **kwargs):
                if url.endswith('/app/user'):
                    return Response({'success': True, 'data': {'premium_enabled': 0, 'premium_minutes': 0}})
                if url.startswith('https://de2.mvsep.com/'):
                    return Response(content=b'<html>temporary CDN error</html>')
                return Response({'success': True, 'status': 'done', 'data': {
                    'algorithm': 'MDX23C (vocals, instrumental)',
                    'files': [{'type': 'Vocals', 'url': 'https://de2.mvsep.com/vocals.mp3'},
                              {'type': 'Other', 'url': 'https://de2.mvsep.com/instrumental.mp3'}]}})
            def post(self, url, **kwargs): return Response({'success': True, 'data': {'hash': 'job-1'}})
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(MVSEPError, 'некорректный MP3'):
                render(fixture, folder, 'secret', duration=6, session=Session(), sleep=lambda _: None)
            self.assertFalse(list(Path(folder).glob('*.mp3')))

    def test_positive_enabled_premium_balance_blocks_upload(self):
        from mvsep_provider import render
        fixture = Path(__file__).parent / 'fixtures' / 'silence-6s.mp3'
        class Response:
            def raise_for_status(self): pass
            def json(self): return {'success': True, 'data': {'premium_enabled': 1, 'premium_minutes': 5}}
        class Session:
            def get(self, *args, **kwargs): return Response()
            def post(self, *args, **kwargs): raise AssertionError('upload must be blocked')
        with tempfile.TemporaryDirectory() as folder, self.assertRaises(MVSEPError):
            render(fixture, folder, 'secret', duration=6, session=Session())

if __name__ == '__main__':
    unittest.main()
