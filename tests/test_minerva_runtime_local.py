"""Routing checks use a recording upstream; isolation checks use the existing tiny test fixture.

The real-data browser run is separate. These unit fixtures are never its data source.
"""
import json
from pathlib import Path

import pytest
from test_minerva_local import request
from test_public_app import release  # noqa: F401; unit-only fixture

from scripts.minerva_runtime_local import RuntimeProxy, runtime_app, PUBLIC_ROUTES


@pytest.mark.parametrize('base,prefix', [('/', '/api'), ('/biometrail/', '/biometrail/api')])
def test_every_initial_route_and_assets_maps_without_losing_query_or_response(base, prefix):
    captured = []
    async def upstream(scope, receive, send):
        captured.append(scope)
        await send({'type': 'http.response.start', 'status': 206, 'headers': [(b'x-public-snapshot-sha256', b'a'*64), (b'content-encoding', b'gzip'), (b'cache-control', b'public, max-age=300')]})
        await send({'type': 'http.response.body', 'body': b'unchanged'})
    proxy = RuntimeProxy(upstream, base_path=base, api_prefix=prefix)
    routes = [(prefix + p[4:], p) for p in PUBLIC_ROUTES] + [(prefix + '/healthz', '/healthz'), (base, '/'), (base + 'assets/app.js', '/assets/app.js')]
    query = b'query=a%2Eb%20%26%20c&release=' + b'a'*64
    for incoming, outgoing in routes:
        status, headers, body = request(proxy, incoming, query=query)
        assert (status, body) == (206, b'unchanged')
        assert captured[-1]['raw_path'] == outgoing.encode()
        assert captured[-1]['query_string'] == query
        assert headers[b'content-encoding'] == b'gzip'
        assert headers[b'x-public-snapshot-sha256'] == b'a'*64
        assert headers[b'cache-control'] == b'public, max-age=300'


@pytest.mark.parametrize('base,prefix', [('/', '/api'), ('/biometrail/', '/biometrail/api')])
@pytest.mark.parametrize('suffix', ['/ask', '/ask/', '/ask/options', '/ask/nl', '/ask/produces', '/ask/path'])
def test_all_ask_routes_never_reach_upstream(base, prefix, suffix):
    async def upstream(*_): pytest.fail('Ask reached upstream')
    assert request(RuntimeProxy(upstream, base_path=base, api_prefix=prefix), prefix + suffix)[0] == 404


def test_identity_is_loopback_only_and_spoofable_headers_are_not_forwarded():
    captured=[]
    async def upstream(scope, receive, send):
        captured.append(scope)
        await send({'type':'http.response.start','status':200,'headers':[]})
        await send({'type':'http.response.body','body':b'{}'})
    app=RuntimeProxy(upstream)
    headers=[(b'host',b'localhost:8079'),(b'x-real-ip',b'8.8.8.8'),(b'cookie',b'private'),(b'authorization',b'private'),(b'x-gemini-key',b'private'),(b'accept-encoding',b'gzip, br')]
    assert request(app,'/api/search',headers=headers)[0]==200
    assert captured[0]['headers']==[(b'host',b'handoff.test'),(b'x-real-ip',b'127.0.0.1'),(b'accept-encoding',b'gzip, br')]
    assert request(app,'/api/search',client='192.0.2.10')[0]==403
    assert request(app,'/api/search',headers=[(b'host',b'evil.test')])[0]==421
    assert request(app,'/api/search',method='POST')[0]==405


@pytest.mark.parametrize('path', ['/snapshot.json','/data/graph.sqlite','/api/export','/api/search/','/%61pi/search','/assets/../snapshot.json'])
def test_noncontract_path_is_rejected(path):
    async def upstream(*_): pytest.fail('Outside contract')
    assert request(RuntimeProxy(upstream),path)[0] in (400,404)


@pytest.mark.parametrize('base,prefix', [('/biometrail/','/biometrail'),('/', '/assets'),('/a/b/','/a'),('/','//api')])
def test_namespace_collisions_fail(base,prefix):
    with pytest.raises(ValueError): RuntimeProxy(None,base_path=base,api_prefix=prefix)


def test_real_runtime_constructor_isolates_state_and_ledger_and_preserves_inputs(release, tmp_path):
    # Existing fixture used only to exercise constructor/error paths at small cost.
    before={p:p.read_bytes() for p in (release['snapshot_path'],release['data_dir']/'graph.sqlite',release['data_dir']/'geometry.bin.gz')}
    scratch=tmp_path/'checks';scratch.mkdir()
    with runtime_app(release['snapshot_path'],release['data_dir'],release['static_dir'],scratch) as app:
        public=app.public_app
        assert public.ask_socket is None
        assert public.store.uri.endswith('?mode=ro&immutable=1')
        state=public.state_path
        assert state.parent.parent==scratch and state!=release['state_path']
        assert request(app,'/api/public/catalog')[0]==200
        state.write_text(json.dumps({'enabled':True,'snapshot_sha256':'f'*64}))
        assert request(app,'/api/public/catalog')[0]==503
        state.unlink()
        assert request(app,'/api/public/catalog')[0]==503
        state.write_text(json.dumps({'enabled':True,'snapshot_sha256':public.snapshot_sha256}))
        (state.parent/'quota.sqlite').unlink()
        assert request(app,'/api/public/catalog')[0]==503
    assert not state.parent.exists()
    assert all(p.read_bytes()==raw for p,raw in before.items())


def test_default_http_port_accepts_browser_host_without_port():
    async def upstream(scope, receive, send):
        await send({'type':'http.response.start','status':200,'headers':[]})
        await send({'type':'http.response.body','body':b'{}'})
    proxy=RuntimeProxy(upstream,port=80)
    for host in (b'127.0.0.1',b'localhost',b'127.0.0.1:80'):
        assert request(proxy,'/api/public/catalog',headers=[(b'host',host)])[0]==200
    assert request(RuntimeProxy(upstream,port=8079),'/api/public/catalog',headers=[(b'host',b'localhost')])[0]==421
