"""Live LLM endpoint status for the DM Console.

GET /ai/status + POST /ai/status/test surface, per role (dm/npc/battle/
strategist), the endpoint the running server actually uses, the model, the
masked key source and the last recorded call error. Providers also record
``last_error`` on failed ``send_message`` calls (cleared on success).
"""
import os
import sys
from unittest.mock import patch

import pytest
import yaml

WEBAPP_DIR = os.path.join(os.path.dirname(__file__), '..', '..', 'webapp')
if WEBAPP_DIR not in sys.path:
    sys.path.insert(0, WEBAPP_DIR)

from webapp import ai_config  # noqa: E402
from webapp import llm_handler as lh  # noqa: E402
from webapp.ai_config import AiConfig  # noqa: E402
from webapp.llm_handler import LLMHandler, LlamaCppProvider  # noqa: E402


@pytest.fixture
def layers(tmp_path):
    campaign = tmp_path / 'campaign'
    campaign.mkdir()
    webapp_file = tmp_path / 'webapp.ai.yaml'

    def make(campaign_data=None, webapp_data=None):
        if campaign_data is not None:
            (campaign / '.ai.yaml').write_text(yaml.safe_dump(campaign_data))
        if webapp_data is not None:
            webapp_file.write_text(yaml.safe_dump(webapp_data))
        config = AiConfig(str(campaign), webapp_path=webapp_file)
        ai_config.set_ai_config(config)
        return config

    yield make
    ai_config.set_ai_config(None)


class _FakeResponse:
    def __init__(self, status_code=200, payload=None, text=''):
        self.status_code = status_code
        self._payload = payload if payload is not None else {'data': [{'id': 'm1'}]}
        self.text = text

    def json(self):
        return self._payload

    def raise_for_status(self):
        import requests
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(
                f"{self.status_code} Client Error for url")


class TestProviderLastError:
    def test_llama_cpp_records_then_clears_last_error(self, monkeypatch):
        provider = LlamaCppProvider({'base_url': 'http://example:8080', 'model': 'm'})
        monkeypatch.setattr(lh.requests, 'post',
                            lambda *a, **k: _FakeResponse(500))
        out = provider.send_message([{'role': 'user', 'content': 'hi'}])
        assert out.startswith('Error communicating with llama.cpp')
        assert provider.last_error is not None
        assert '500' in provider.last_error['message']
        assert provider.last_error['url'] == 'http://example:8080/v1/chat/completions'

        monkeypatch.setattr(
            lh.requests, 'post',
            lambda *a, **k: _FakeResponse(200, {'choices': [{'message': {'content': 'ok'}}]}))
        out = provider.send_message([{'role': 'user', 'content': 'hi'}])
        assert out == 'ok'
        assert provider.last_error is None

    def test_provider_info_includes_endpoint_and_last_error(self):
        handler = LLMHandler()
        provider = LlamaCppProvider({'base_url': 'http://x:1', 'model': 'm'})
        provider.last_error = {'message': 'boom', 'url': 'http://x:1/v1/chat/completions', 'at': 1.0}
        handler.current_provider = provider
        with patch.object(handler, 'get_available_models', return_value=['m']):
            info = handler.get_provider_info()
        assert info['base_url'] == 'http://x:1'
        assert info['api_key_configured'] is True
        assert info['last_error']['message'] == 'boom'


class TestLiveStatus:
    def test_roles_endpoints_and_fallbacks(self, layers):
        layers({'combat': {'strategist_provider': 'dm'}})
        handler = LLMHandler()
        dm = LlamaCppProvider({'base_url': 'http://dm-host:8080', 'model': 'dm-model'})
        handler.current_provider = dm
        status = ai_config.live_status(handler)
        roles = status['roles']
        assert set(roles) == {'dm', 'npc', 'battle', 'strategist'}
        assert roles['dm']['base_url'] == 'http://dm-host:8080'
        assert roles['dm']['model'] == 'dm-model'
        # npc / battle slots unset: live provider is the DM instance, noted.
        assert roles['npc']['base_url'] == 'http://dm-host:8080'
        assert 'falls back' in roles['npc']['note']
        assert roles['battle']['profile'] == 'dm'
        assert roles['strategist']['profile'] == 'dm'
        assert roles['npc']['api_key'] == 'set'

    def test_npc_slot_reported_separately(self, layers):
        layers({'providers': {'npc': {'provider': 'llama_cpp',
                                      'base_url': 'http://npc-host:8011',
                                      'model': 'npc-model'}}})
        handler = LLMHandler()
        handler.current_provider = LlamaCppProvider({'base_url': 'http://dm-host:8080'})
        handler.npc_provider = LlamaCppProvider({'base_url': 'http://npc-host:8011',
                                                 'model': 'npc-model'})
        roles = ai_config.live_status(handler)['roles']
        assert roles['npc']['base_url'] == 'http://npc-host:8011'
        assert roles['npc']['model'] == 'npc-model'
        assert 'note' not in roles['npc']

    def test_live_error_shown_and_key_env_flagged(self, layers, monkeypatch):
        monkeypatch.delenv('MISSING_TEST_KEY', raising=False)
        layers({'providers': {'dm': {'provider': 'llama_cpp',
                                     'base_url': 'http://h:1',
                                     'api_key_env': 'MISSING_TEST_KEY'}}})
        handler = LLMHandler()
        dm = LlamaCppProvider({'base_url': 'http://h:1'})
        dm.api_key = None
        dm.last_error = {'message': '404 Client Error', 'url': 'http://h:1/v1/chat/completions',
                         'at': 1.0}
        handler.current_provider = dm
        roles = ai_config.live_status(handler)['roles']
        assert roles['dm']['last_error']['message'] == '404 Client Error'
        assert 'unset!' in roles['dm']['api_key']


class TestEndpointProbe:
    def test_llama_cpp_probe_ok(self):
        provider = LlamaCppProvider({'base_url': 'http://example:8080'})
        import requests  # ai_config.test_live_endpoint does a lazy import
        with patch.object(requests, 'get',
                          lambda url, **k: _FakeResponse(200, {'data': [{'id': 'alpha'}]})):
            result = ai_config.test_live_endpoint(provider)
        assert result['ok'] is True
        assert result['url'] == 'http://example:8080/v1/models'
        assert result['models'] == ['alpha']

    def test_probe_failure_records_http_error(self):
        provider = LlamaCppProvider({'base_url': 'http://example:8080'})
        import requests
        with patch.object(requests, 'get',
                          lambda url, **k: _FakeResponse(404, text='not found')):
            result = ai_config.test_live_endpoint(provider)
        assert result['ok'] is False
        assert '404' in result['error']

    def test_shared_instances_probed_once(self):
        handler = LLMHandler()
        dm = LlamaCppProvider({'base_url': 'http://dm:1'})
        handler.current_provider = dm
        calls = []

        def fake_probe(provider):
            calls.append(provider)
            return {'ok': True, 'url': 'u', 'error': None, 'models': []}

        with patch.object(ai_config, 'test_live_endpoint', fake_probe):
            results = ai_config.test_live_providers(handler)
        assert len(calls) == 1
        assert results['dm']['ok'] is True
        assert results['npc'].get('shared') is True


class TestAiStatusRoutes:
    @pytest.fixture
    def client(self, layers):
        os.environ.setdefault('TEMPLATE_DIR', os.path.abspath(
            os.path.join(os.path.dirname(__file__), '..', '..', 'templates')))
        from webapp.app import app
        layers({'providers': {'dm': {'provider': 'llama_cpp',
                                     'base_url': 'http://route-test:9999',
                                     'model': 'route-model'}}})
        client = app.test_client()
        with client.session_transaction() as sess:
            sess['username'] = 'dm'
        return client

    def _patch_handler(self, monkeypatch):
        import webapp.blueprints.ai as ai_module
        handler = LLMHandler()
        dm = LlamaCppProvider({'base_url': 'http://route-test:9999', 'model': 'route-model'})
        dm.last_error = {'message': '404 Client Error', 'url': 'u', 'at': 1.0}
        handler.current_provider = dm
        monkeypatch.setattr(ai_module, 'get_llm_handler', lambda: handler)
        return handler

    def test_get_status_returns_roles(self, client, monkeypatch):
        self._patch_handler(monkeypatch)
        res = client.get('/ai/status')
        assert res.status_code == 200
        body = res.get_json()
        assert body['success'] is True
        dm = body['roles']['dm']
        assert dm['base_url'] == 'http://route-test:9999'
        assert dm['model'] == 'route-model'
        assert dm['last_error']['message'] == '404 Client Error'
        assert 'strategist' in body['roles']

    def test_post_status_test(self, client, monkeypatch):
        self._patch_handler(monkeypatch)
        with patch.object(ai_config, 'test_live_endpoint',
                          lambda provider: {'ok': True, 'url': 'u', 'error': None,
                                            'models': ['route-model']}):
            res = client.post('/ai/status/test')
        assert res.status_code == 200
        body = res.get_json()
        assert body['success'] is True
        assert body['results']['dm']['ok'] is True

    def test_requires_dm(self, client, monkeypatch):
        self._patch_handler(monkeypatch)
        with client.session_transaction() as sess:
            sess['username'] = 'not-a-dm'
        assert client.get('/ai/status').status_code == 403
        assert client.post('/ai/status/test').status_code == 403
