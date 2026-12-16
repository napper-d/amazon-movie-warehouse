"""Verify frozen-source preservation, grouping invariants, offline replay and optional UI."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import urllib.request
import uuid

TASK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TASK / 'tools'))
import review_clean_demo as demo


def browser_check():
    import websocket
    profile = demo.OUT / 'browser_qa' / uuid.uuid4().hex
    profile.mkdir(parents=True)
    chrome = Path('C:/Program Files/Google/Chrome/Application/chrome.exe')
    proc = subprocess.Popen([str(chrome), '--headless=new', '--disable-gpu', '--no-first-run',
        '--no-default-browser-check', '--disable-background-networking', '--remote-debugging-port=0',
        '--remote-allow-origins=http://localhost', '--user-data-dir=' + str(profile), 'about:blank'],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
    ws = None
    try:
        port_file = profile / 'DevToolsActivePort'
        deadline = time.monotonic() + 20
        while not port_file.exists():
            if time.monotonic() > deadline:
                raise TimeoutError('Chrome debug port unavailable')
            time.sleep(.1)
        port = port_file.read_text().splitlines()[0]
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        targets = json.load(opener.open(f'http://127.0.0.1:{port}/json/list', timeout=5))
        page = next(t for t in targets if t['type'] == 'page')
        ws = websocket.create_connection(page['webSocketDebuggerUrl'], timeout=8,
            origin='http://localhost', http_proxy_host=None)
        seq = 0
        def call(method, params=None):
            nonlocal seq
            seq += 1
            ws.send(json.dumps(dict(id=seq, method=method, params=params or {})))
            while True:
                message = json.loads(ws.recv())
                if message.get('id') == seq:
                    if 'error' in message:
                        raise RuntimeError(message['error'])
                    return message.get('result', {})
        def js(expression):
            value = call('Runtime.evaluate', dict(expression=expression, returnByValue=True, awaitPromise=True))
            assert 'exceptionDetails' not in value, value
            return value.get('result', {}).get('value')
        call('Emulation.setDeviceMetricsOverride', dict(width=1440, height=1080, deviceScaleFactor=1, mobile=False))
        call('Page.navigate', dict(url=(demo.OUT / 'demo.html').resolve().as_uri()))
        deadline = time.monotonic() + 15
        while not js("document.querySelectorAll('[data-tab]').length===4"):
            if time.monotonic() > deadline:
                raise TimeoutError('Demo did not render')
            time.sleep(.1)
        assert js("document.querySelectorAll('.index button').length") > 0
        js("document.getElementById('filter').value='normalized';document.getElementById('filter').dispatchEvent(new Event('change'))")
        assert js("document.getElementById('detail').textContent.includes('清洗后重复')")
        source_ids = js("Array.from(document.querySelectorAll('#pair-detail [data-source-id]'),e=>e.dataset.sourceId)")
        assert len(source_ids) == len(set(source_ids)) == 2
        assert all('movies.txt.gz#' in value for value in source_ids)
        assert js("document.querySelector('.logical-result strong').textContent") == 'lr:106015'
        assert js("document.getElementById('detail').textContent.includes('不是Amazon站内评论ID')")
        (demo.OUT / 'preview_desktop.png').write_bytes(base64.b64decode(call('Page.captureScreenshot', dict(format='png'))['data']))
        js("document.querySelector('[data-tab=reviews]').click()")
        assert js("document.querySelectorAll('.index button').length") == 50
        second_id = js("document.querySelectorAll('.index button')[1].dataset.key")
        js("document.querySelectorAll('.index button')[1].click()")
        assert js("document.getElementById('detail').textContent").find('movies.txt.gz#' + second_id) >= 0
        js("document.getElementById('next').click()")
        assert js("document.querySelector('.pager span').textContent") == '2/20'
        js("document.getElementById('search').value='106015';document.getElementById('search').dispatchEvent(new Event('input'))")
        assert js("document.getElementById('detail').textContent.includes('源记录 106015')")
        js("document.getElementById('filter').value='quality';document.getElementById('filter').dispatchEvent(new Event('change'))")
        assert js("document.querySelector('.empty').textContent.includes('未发现')")
        js("document.querySelector('[data-tab=rules]').click()")
        assert js("document.querySelectorAll('tbody tr').length") >= 12
        js("document.querySelector('[data-tab=source]').click()")
        assert js("document.getElementById('main').textContent.includes('25361')")
        call('Emulation.setDeviceMetricsOverride', dict(width=390, height=844, deviceScaleFactor=1, mobile=True))
        js("document.querySelector('[data-tab=groups]').click()")
        assert js('document.documentElement.scrollWidth<=window.innerWidth'), 'mobile horizontal overflow'
        (demo.OUT / 'preview_mobile.png').write_bytes(base64.b64decode(call('Page.captureScreenshot', dict(format='png'))['data']))
        return dict(desktop=True, mobile=True, filters=True, pagination=True, search=True,
            empty_state=True, rules=True, provenance=True, distinct_source_ids=True,
            source_to_logical_mapping=True, review_selection=True)
    finally:
        if ws:
            try:
                ws.send(json.dumps(dict(id=999999, method='Browser.close')))
            except Exception:
                pass
            ws.close()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait(timeout=8)


def main(browser=False):
    frozen = json.loads((demo.OUT / 'input_reviews.json').read_text(encoding='utf-8'))
    original_hash = demo.digest(frozen)
    demo.run()
    first = hashlib.sha256((demo.OUT / 'results.json').read_bytes()).hexdigest()
    demo.run()
    assert first == hashlib.sha256((demo.OUT / 'results.json').read_bytes()).hexdigest()
    assert original_hash == demo.digest(json.loads((demo.OUT / 'input_reviews.json').read_text(encoding='utf-8')))
    c = sqlite3.connect(demo.OUT / 'reviews.sqlite')
    actual = dict(c.execute('SELECT source_row_num,raw_payload FROM clean_review'))
    assert all(json.loads(actual[r['source_row_num']]) == r for r in frozen)
    assert c.execute('SELECT count(*) FROM review_mapping').fetchone()[0] == 1000
    assert not c.execute('PRAGMA foreign_key_check').fetchall()
    data = json.loads((demo.OUT / 'results.json').read_text(encoding='utf-8'))
    by = {r['source_row_num']: r for r in data['reviews']}
    for decision in data['decisions']:
        a, b = by[decision['left']], by[decision['right']]
        assert demo.classify(a, b) == decision['case']
        assert a['logical_id'] == b['logical_id']
    assert set(d['case'] for d in data['decisions']) == {'exact', 'normalized'}
    assert data['stats']['raw_reviews'] == data['stats']['logical_reviews'] + data['stats']['collapsed_rows']
    assert all(min(g['members']) == int(g['logical_id'].split(':')[1]) for g in data['groups'])
    c.close()
    result = dict(raw_source_preserved=True, source_records=1000, frozen_input_unchanged=True,
        repeated_results_identical=True, all_real_cases=True, foreign_keys=True,
        count_conservation=True, all_decisions_supported=True, boundary_tests=len(demo.verify_boundaries()))
    if browser:
        result['browser'] = browser_check()
    demo.dump(demo.OUT / 'acceptance.json', result)
    print(json.dumps(result))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--browser', action='store_true')
    main(parser.parse_args().browser)
