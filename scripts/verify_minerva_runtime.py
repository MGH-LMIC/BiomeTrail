#!/usr/bin/env python3
"""Verify root/subpath ingress and actual runtime data in-process, without a browser.

Reads an immutable package and built static assets. Each mount gets fresh temporary state/quota.
No biological/permission census, model calls, listener or production control is used.
"""
from __future__ import annotations
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import platform
import re
import subprocess
import sys
from urllib.parse import unquote, urlencode

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.minerva_runtime_local import runtime_app


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


async def check_mount(package, static, scratch, base, prefix):
    manifest = json.loads((package / 'snapshot.json').read_text())
    snapshot = digest(package / 'snapshot.json')
    static_manifest = json.loads((static / 'manifest.json').read_text())
    assert all('QueryPanel-' not in name for name in static_manifest['files'])
    calls = []
    with runtime_app(package / 'snapshot.json', package / 'data', static, scratch,
                     base_path=base, api_prefix=prefix, port=18089) as app:
        async def get(path, query=b'', expected=200, json_body=True):
            sent = []
            async def receive():
                return {'type': 'http.request', 'body': b'', 'more_body': False}
            async def send(message): sent.append(message)
            scope = {'type': 'http', 'http_version': '1.1', 'method': 'GET', 'scheme': 'http',
                     'path': unquote(path), 'raw_path': path.encode(), 'query_string': query,
                     'headers': [(b'host', b'127.0.0.1:18089'), (b'accept-encoding', b'gzip')],
                     'client': ('127.0.0.1', 40000), 'server': ('127.0.0.1', 18089)}
            await app(scope, receive, send)
            start = sent[0]; headers = dict(start['headers'])
            body = b''.join(m.get('body', b'') for m in sent[1:])
            assert start['status'] == expected, (path, start['status'], body[:200])
            is_health = path.endswith('/healthz')
            if expected == 200 and not is_health:
                assert headers[b'x-public-snapshot-sha256'].decode() == snapshot
            calls.append({'path': path, 'query_ascii': query.decode(), 'status': start['status'],
                          'response_bytes': len(body), 'response_sha256': hashlib.sha256(body).hexdigest(),
                          'snapshot_header': headers.get(b'x-public-snapshot-sha256', b'').decode(),
                          'cache_control': headers.get(b'cache-control', b'').decode(),
                          'content_encoding': headers.get(b'content-encoding', b'').decode()})
            return (json.loads(body) if json_body else body), headers

        async def api(route, **params):
            result, _ = await get(prefix + route, urlencode(params).encode())
            return result

        html, _ = await get(base, b'layout=blueprint&panel=ask&ask=1', json_body=False)
        assert html == (static / 'public.html').read_bytes()
        refs = re.findall(r'(?:src|href)="([^"]+)"', html.decode())
        asset_refs = [ref for ref in refs if '/assets/' in ref]
        assert asset_refs and all(ref.startswith(base + 'assets/') for ref in asset_refs)
        asset_hashes = {}
        for name in static_manifest['files']:
            if name == 'public.html': continue
            body, _ = await get(base + name, json_body=False)
            assert body == (static / name).read_bytes()
            asset_hashes[name] = hashlib.sha256(body).hexdigest()
        assert any('Dashboard-' in name for name in asset_hashes), 'Existing non-Ask lazy chunk must remain'
        catalog = await api('/public/catalog')
        assert catalog == {k: manifest[k] for k in ('version', 'attribution', 'counts', 'permissions')}
        search = await api('/search', query='muciniphila')
        selected = next(r for r in search['results'] if r['name'] == 'a. muciniphila' and r['label'] == 'Microbe')
        card = await api('/entity/card', idx=selected['idx'])
        assert card['found'] and not card['ambiguous'] and len(card['cards']) == 1
        identity = card['cards'][0]
        assert identity['grounding'] == 'NCBITaxon:239935' and 'Microbe' in identity['classes']
        assert identity['taxon_rank'] is None
        exact = await api('/entity/card', curie=identity['grounding'])
        assert exact['cards'] == card['cards']
        absent = await api('/entity/card', curie='NCBITaxon:999999999')
        assert not absent['found'] and absent['cards'] == []
        ego = await api('/graph/ego', ids_json=json.dumps([identity['name']]), depth=1, per_node=10, cap=20)
        assert not ego['meta']['unresolved'] and 0 < len(ego['links']) <= 20
        assert any(l['source'] == 'a. muciniphila' and l['target'] == 'acetate' for l in ego['links'])
        evidence = await api('/evidence', src='a. muciniphila', dst='acetate')
        assert (evidence['src'], evidence['dst']) == ('a. muciniphila', 'acetate')
        assert evidence['src_grounding'] == identity['grounding']
        counts = {'permitted_quote': 0, 'citation_only': 0}
        for edge in evidence['edges']:
            for key in ('ev_pmids', 'ev_sentences', 'ev_conditions', 'ev_substrates'):
                assert len(edge[key]) == len(edge['public_receipts'])
            for i, receipt in enumerate(edge['public_receipts']):
                status = receipt['permission_status']; counts[status] += 1
                assert receipt['pmid'] == edge['ev_pmids'][i]
                assert receipt['source_url'] and receipt['permission_reason']
                if status == 'citation_only':
                    assert all(not edge[key][i] for key in ('ev_sentences', 'ev_conditions', 'ev_substrates'))
                else:
                    assert edge['ev_sentences'][i] and receipt['license'] and receipt['authors']
        assert counts == {'permitted_quote': 29, 'citation_only': 3}
        geometry, headers = await get(prefix + '/graph/full', b'release=' + snapshot.encode(), json_body=False)
        assert hashlib.sha256(geometry).hexdigest() == manifest['files']['data/geometry.bin.gz']['sha256']
        assert headers[b'content-encoding'] == b'gzip'
        assert headers[b'cache-control'] == b'public, max-age=300, s-maxage=86400'
        await get(prefix + '/graph/full', b'release=' + b'0'*64, expected=400)
        await get(prefix + '/graph/full', b'release=%30' + b'0'*63, expected=400)
        for route in ('/ask', '/ask/', '/ask/options', '/ask/nl', '/ask/produces', '/ask/path'):
            await get(prefix + route, expected=404)
        quota = await api('/quota'); assert quota['ask_available'] is False
        for route in ('/stats', '/model-systems', '/evidence-levels', '/traversals',
                      '/graph/landmarks', '/dashboard/literature', '/dashboard/graph_profile'):
            await api(route)
        await api('/graph', traversal='scfa_chain', limit=20)
        await get(prefix + '/healthz')
        await get(base + 'data/graph.sqlite', expected=404)
        # A literal encoded ampersand stays within the search value; it never becomes a new parameter.
        escaped, _ = await get(prefix + '/search', b'query=muciniphila%26limit%3D999')
        assert escaped == {'results': []}
        if base != '/':
            _, redirect = await get(base[:-1], b'focus=a.%20muciniphila', expected=308)
            assert redirect[b'location'] == base.encode() + b'?focus=a.%20muciniphila'
            await get('/api/search', b'query=muciniphila', expected=404)
            await get('/assets/absent.js', expected=404)
        state = app.public_app.state_path
        state.write_text(json.dumps({'enabled': True, 'snapshot_sha256': 'f'*64}))
        await get(prefix + '/public/catalog', expected=503)
        state.unlink()
        await get(prefix + '/public/catalog', expected=503)
        state.write_text(json.dumps({'enabled': True, 'snapshot_sha256': snapshot}))
        (state.parent / 'quota.sqlite').unlink()
        await get(prefix + '/public/catalog', expected=503)
    assert not state.parent.exists()
    return {'result': 'PASS', 'base_path': base, 'api_prefix': prefix,
            'static_manifest_sha256': digest(static / 'manifest.json'), 'static_files_sha256': asset_hashes,
            'entry_sha256': hashlib.sha256(html).hexdigest(), 'identity': {'name': identity['name'], 'grounding': identity['grounding'], 'taxon_rank': None},
            'neighborhood': {'nodes': len(ego['nodes']), 'links': len(ego['links']), 'meta': ego['meta']},
            'directed_evidence': {'src': evidence['src'], 'dst': evidence['dst'], **counts},
            'temporary_state_quota_removed': True, 'requests': calls}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('package', 'root-static', 'subpath-static', 'scratch', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    args = parser.parse_args()
    assert not args.output.exists(), 'Use a fresh output path; preserve prior records'
    subprocess.run(['git', '-C', str(ROOT), 'diff', '--exit-code', 'fc0609090952f56b2c1a11fb10cba8c981d6cb3c', '--', 'app/public'], check=True, stdout=subprocess.DEVNULL)
    p = args.package.resolve()
    witness = {name: digest(p / name) for name in ('snapshot.json', 'data/graph.sqlite', 'data/geometry.bin.gz')}
    mounts = []
    for static, base, prefix in [(args.root_static, '/', '/api'), (args.subpath_static, '/biometrail/', '/biometrail/api')]:
        mounts.append(asyncio.run(check_mount(p, static.resolve(), args.scratch.resolve(), base, prefix)))
    assert witness == {name: digest(p / name) for name in witness}
    result = {'result': 'PASS', 'scope': 'Real-data in-process ASGI integration only; NOT browser acceptance',
              'published_backend_base': 'fc0609090952f56b2c1a11fb10cba8c981d6cb3c',
              'backend_tracked_files_unchanged': True, 'data_hashes': witness, 'data_unchanged': True,
              'python': sys.version, 'platform': platform.platform(), 'mounts': mounts,
              'fresh_requests': sum(len(m['requests']) for m in mounts),
              'validator_sha256': digest(__file__), 'local_ingress_sha256': digest(ROOT / 'scripts/minerva_runtime_local.py'),
              'browser_acceptance': 'NOT EXECUTED by this ASGI-only verifier; see separate browser acceptance record.',
              'not_repeated': ['Full permission census', 'Full geometry topology census', 'Historical frontend/Python suites', 'Scientific evaluation'],
              'limitations': ['Entry and all manifest assets/lazy chunks were served and matched bytes, but JavaScript execution/rendering was not exercised.',
                              'No production nginx/TLS/hostname/visitor identity or capacity validation.',
                              'Exact stored identity only; rank remains null.', 'No new permission or institutional authorization established.']}
    args.output.write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps({'result': result['result'], 'scope': result['scope'], 'requests': result['fresh_requests'], 'output': str(args.output)}))


if __name__ == '__main__': main()
