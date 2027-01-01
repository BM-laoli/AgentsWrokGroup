"""Concurrent browser API clients against real Node/Pi and a controlled local SSE endpoint."""
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
import unittest
from unittest.mock import patch
from uuid import uuid4

import webapp
from orbit.room import snapshot
from orbit.scheduler import Scheduler
from orbit.store import Store
from tests.test_webapp import serving


class GatedModel(BaseHTTPRequestHandler):
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        ctx = json.loads(request['messages'][-1]['content'])
        label = ctx['history'][-1]['text'].split()[-1]
        self.server.calls.append(ctx)
        self.server.arrived[label].set()
        if not self.server.release[label].wait(45):
            return self.send_error(504)
        action = dict(type='message', to='林一', text='reply-' + label)
        delta = dict(role='assistant', content=json.dumps(action))
        chunk = dict(choices=[dict(index=0, delta=delta, finish_reason='stop')])
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.end_headers()
        self.wfile.write(f'data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n'.encode())


class RoomTests(unittest.TestCase):
    def test_research_server_isolated_workspace_and_restart(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        original = directory / 'original'
        original.mkdir()
        (original / 'tomato_potato.py').write_text('x = 0\n', encoding='utf8')
        self.enterContext(patch('webapp.demo.ROOT', original))
        directory = directory / "research"
        options = webapp.research_options(directory)
        target = options['root'] / 'tomato_potato.py'
        self.assertTrue(target.is_file())
        target.write_text('x = 123\n', encoding='utf8')
        self.assertEqual(webapp.research_options(directory), options)
        self.assertEqual(target.read_text(encoding='utf8'), 'x = 123\n')
        with serving(webapp.make_server(0, **options)) as self.app:
            with self.request('status') as response:
                status = json.load(response)
            self.assertEqual(status['workspace'], str(target.parent))
            self.assertFalse(status['config']['has_key'])
            self.assertTrue(status['multi_task'])
            self.app.store.credentials = lambda: dict(api_key='local-test-key')
            with patch('orbit.agent.pi', side_effect=[
                dict(type='tool', name='read_file'),
                dict(type='message', to='林一', text='ok'),
            ]) as model:
                with self.request('run', dict(at='Byte', text='读取')) as response:
                    response.read()
                self.assertEqual(model.call_args.args[0]['observations'][0]['content'].encode('utf8'),
                                 target.read_bytes())
                self.assertEqual((original / target.name).read_text(encoding='utf8'), 'x = 0\n')

    def test_concurrent_edits_retry_from_new_revision_and_handoff(self):
        # Both tasks read v1. The loser must reread before submitting its patch.
        group = uuid4().hex
        both_read = Barrier(2, timeout=10)
        folder = Path(self.enterContext(TemporaryDirectory()))
        path = folder / 'tomato_potato.py'
        path.write_text('a = 0\nb = 0\n', encoding='utf8')
        store = Store(folder / 'room.db')
        store.credentials = lambda: {}
        delivered = {}

        def model(request, credentials):
            msg = request['history'][-1]['text']
            key = msg.split()[-1]
            if request['agent'] == 'Pico':
                delivered[key] = request['history']
                return dict(type='message', to='林一', text='收到 ' + key)
            obs = request['observations']
            if not obs or 'error' in obs[-1]:
                return dict(type='tool', name='read_file')
            if len(obs) == 1:
                both_read.wait()
            if obs[-1]['name'] == 'read_file':
                return dict(type='tool', name='edit_file',
                            edits=[dict(old=key + ' = 0', new=key + ' = 1')])
            return dict(type='message', to='Pico', text='复核 ' + key)

        self.enterContext(patch('orbit.agent.pi', side_effect=model))
        q = self.enterContext(closing(Scheduler(store, {'Byte': 2})))
        for key in 'ab':
            q.submit(key, group, 'Byte', key, root=folder)
        q.start()
        for key in 'ab':
            self.assertEqual(list(q.stream(key))[-1]['type'], 'done')
        rows, active = snapshot(store.path, group)
        self.assertFalse(active)
        self.assertEqual(path.read_text(encoding='utf8'), 'a = 1\nb = 1\n')
        self.assertEqual(sum('重读' in e.get('error', '') for e in rows), 1)
        for key, other in (('a', 'b'), ('b', 'a')):
            own = [e for e in rows if e['task_id'] == key]
            self.assertEqual(len({e['run_id'] for e in own}), 2)
            self.assertEqual(own[-1]['text'], '@林一 收到 ' + key)
            self.assertEqual(delivered[key][-1]['text'], '@Pico 复核 ' + key)
            self.assertNotIn('@Byte ' + other, [m['text'] for m in delivered[key]])
            for e in rows:
                if e['task_id'] == other and e.get('call_id'):
                    self.assertNotIn(e['call_id'], str(delivered[key]))

    @contextmanager
    def request(self, path, body=None):
        with closing(HTTPConnection(*self.app.server_address, timeout=30)) as conn:
            if body is None:
                conn.request('GET', '/api/' + path)
            else:
                conn.request('POST', '/api/' + path, json.dumps(body), {'Content-Type': 'application/json'})
            with conn.getresponse() as response:
                self.assertEqual(response.status, 200)
                yield response

    def post(self, path, body):
        with self.request(path, body) as res:
            return json.load(res)

    def test_same_room_parallel_pi_stop_resume_and_replay(self):
        with TemporaryDirectory() as folder, serving(ThreadingHTTPServer(('127.0.0.1', 0), GatedModel)) as model, \
                serving(webapp.make_server(0, Path(folder) / 'test.sqlite')) as self.app:
            labels = 'ABCDE'
            model.calls = []
            model.release = {x: Event() for x in labels}
            model.arrived = {x: Event() for x in labels}
            self.app.store.save_config(f'http://127.0.0.1:{model.server_port}/v1', 'mock', 'local-test-key')
            keys = {x: uuid4().hex for x in labels}
            thread = ''
            try:
                for x in labels:
                    ack = self.post('submit', dict(thread=thread, text=x, at='Byte', request_id=keys[x]))
                    if thread:
                        self.assertEqual(ack['thread'], thread)
                    thread = ack['thread']
                    self.assertEqual(ack['task_id'], keys[x])
                for x in 'ABC':
                    self.assertTrue(model.arrived[x].wait(30), x)
                events = []
                with self.request('watch/' + thread) as response:
                    for line in response:
                        frame = json.loads(line)
                        if frame['type'] == 'tasks':
                            self.assertEqual([t['state'] for t in frame['active']], ['running']*3 + ['queued']*2)
                            self.assertEqual([t['task_id'] for t in frame['active']], list(keys.values()))
                            break
                        if 'seq' in frame:
                            events.append(frame)
                    else:
                        self.fail('no active snapshot')
                after = events[-1]['seq']
                self.post('stop', dict(request_id=keys['D']))
                model.release['B'].set()
                self.assertTrue(model.arrived['E'].wait(30))
                self.assertFalse(model.arrived['D'].is_set())
            finally:
                for gate in model.release.values():
                    gate.set()
            with self.request(f'watch/{thread}?after={after}') as response:
                tail = [json.loads(line) for line in response]
            self.assertEqual(tail[-2:], [dict(type='tasks', active=[]), dict(type='done')])
            events.extend(e for e in tail if 'seq' in e)
            seqs = [e['seq'] for e in events]
            self.assertEqual(seqs, sorted(set(seqs)))
            self.assertEqual(len(model.calls), 4)
            self.assertTrue(all(len(c['history']) == 1 for c in model.calls))
            for x in 'ABCE':
                rows = [e for e in events if e['task_id'] == keys[x]]
                self.assertEqual(len({e['run_id'] for e in rows}), 1)
                self.assertEqual([e['text'] for e in rows if e['type']=='message'],
                                 ['@Byte ' + x, '@林一 reply-' + x])
            self.assertEqual([e['task_id'] for e in events if e['type']=='error'], [keys['D']])
            with self.request('run', dict(thread=thread, text='B', at='Byte', request_id=keys['B'])) as res:
                replay = [json.loads(line) for line in res]
            self.assertEqual([e['text'] for e in replay if e['type']=='message'], ['@Byte B','@林一 reply-B'])
            self.assertEqual(len(model.calls), 4)
