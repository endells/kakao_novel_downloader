import json
from io import BytesIO
from types import SimpleNamespace
import socketserver
import struct
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from flask import request, session
from kakao_novel_downloader.client import Error, Client
from kakao_novel_downloader.core import Engine, config
from kakao_novel_downloader.mobile import Mobile
from test_core import FakeClient
import test_adapter

SECRET = '[{"name":"_kau","domain":".kakao.com","value":"fake-only"}]'


class Fixture(socketserver.StreamRequestHandler):
    def handle(self):
        def send(kind, raw=b'', **fields):
            self.wfile.write(json.dumps(dict(kind=kind, size=len(raw), **fields)).encode()+b'\n'+raw)

        cmd=json.loads(self.rfile.readline())
        self.server.requests.append(cmd)
        if cmd['op']=='ping':
            send('ready')
        elif cmd['op']=='ocr':
            self.rfile.read(cmd['size'])
            send('text','서버 접속 없이 읽기'.encode())
        elif cmd['op']=='capture':
            for n in self.server.positions:
                data=b'\x89PNG\r\n\x1a\n'+b'\0'*8+struct.pack('>II',1080,1800)+bytes([n])
                send('image',data,current=n,total=3)
            send('done')


class StoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cli = FakeClient()
        self.cli.cookie_snapshot = lambda:SECRET
        self.cli.eps[0]['access']='owned'
        self.cli.eps[1]['access']='rented'
        self.e = Engine(self.root/'db',lambda *a,**kw:self.cli)
        self.m = Mobile(self.e)
        self.cfg = config({'download_path':str(self.root/'books')})
        try:
            self.server = socketserver.UnixStreamServer(str(self.m.sock), Fixture)
        except PermissionError:
            # 일부 격리된 테스트 환경에서는 AF_UNIX가 비활성화되어 동일 프레임을 메모리로 검증한다.
            self.server = SimpleNamespace()
            def connect(path):
                if path!=str(self.root/'kakao_mobile'/'reader.sock'):
                    raise OSError()
            def send(packet):
                request=object.__new__(Fixture)
                request.server=self.server
                request.rfile,request.wfile=BytesIO(packet),BytesIO()
                request.handle()
                request.wfile.seek(0)
                conn.makefile.return_value=request.wfile
            mock=patch('kakao_novel_downloader.mobile.socket.socket')
            conn=mock.start().return_value.__enter__.return_value
            conn.connect.side_effect=connect
            conn.sendall.side_effect=send
            self.addCleanup(mock.stop)
        else:
            self.thread = threading.Thread(target=self.server.serve_forever,args=(0.02,),daemon=True)
            self.thread.start()
            self.addCleanup(self.server.server_close)
            self.addCleanup(self.server.shutdown)
        self.server.requests=[]
        self.server.positions=[1,3]
        self.e.analyze(5,SECRET)
        self.req=dict(sid=5,first=1,last=3,ocr=True,allow=True)
        self.plan=self.m.plans(self.req)

    def test_all_files_and_duplicate(self):
        msg=self.m.run(self.cli,self.cfg,self.plan)
        self.assertIn('열람권',msg)
        self.assertEqual([],self.cli.ticket_calls)
        self.assertEqual([],self.cli.open_calls)
        self.assertEqual([],self.cli.text_calls)
        path,name=self.m.artifact(self.cfg,5,1,'cbz')
        self.assertTrue(name.endswith('.cbz'))
        with zipfile.ZipFile(path) as z:
            self.assertEqual(['0001.png','0002.png'],z.namelist())
            for filename in z.namelist():
                self.assertEqual(z.read(filename), (path.parent/filename).read_bytes())
        self.assertIn('서버 접속 없이', self.m.artifact(self.cfg,5,1,'ocr')[0].read_text())
        old=self.m.shelf()
        self.m.run(self.cli,self.cfg,self.plan)
        self.assertEqual(old,self.m.shelf())
        self.assertEqual(2,len([r for r in self.server.requests if r['op']=='capture']))
        self.assertNotIn('fake-only',str(old))
        self.assertEqual([],self.e.history())

    def test_no_ocr_until_requested_no_account_needed(self):
        self.m.run(self.cli,self.cfg,dict(self.plan,last=1,ocr=0))
        saved=self.m.record(5,1)['saved']
        self.server.requests.clear()
        self.m.start(self.cfg,ocr_only=(5,1))
        self.e.thread.join(4)
        self.assertFalse(self.e.active)
        self.assertEqual('done',self.e.state['status'])
        self.assertEqual(saved,self.m.record(5,1)['saved'])
        self.assertNotIn('cookies',str(self.server.requests))
        self.assertTrue(self.m.record(5,1)['ocr_sha'])
        out=self.m.artifact(self.cfg,5,1,'ocr')[0]
        out.write_text('직접 편집')
        with self.assertRaises(Error):
            self.m.ocr(self.cfg,5,1)
        self.assertEqual('직접 편집',out.read_text())

    def test_wrong_root_unapproved_and_broken_stream(self):
        for change in ({'allow':False},{'first':2,'last':1},{'last':55}):
            with self.assertRaises(Error):
                self.m.plans(dict(self.req,**change))
        self.server.positions=[1]
        with self.assertRaises(Error):
            self.m.run(self.cli,self.cfg,self.plan)
        self.assertFalse(list(self.root.rglob('*.png')))
        self.assertFalse(self.m.shelf()['images'])
        self.server.positions=[1,2,3]
        self.m.run(self.cli,self.cfg,self.plan)
        with self.assertRaises(Error):
            self.m.artifact(dict(self.cfg,download_path=str(self.root/'elsewhere')),5,1,'cbz')
        with self.assertRaises(Error):
            self.m.artifact(self.cfg,5,1,'../')
        path,_=self.m.artifact(self.cfg,5,1,'cbz')
        path.write_bytes(b'changed')
        with self.assertRaises(Error):
            self.m.artifact(self.cfg,5,1,'cbz')

    def test_schedule_never_spends_waitfree_for_mobile(self):
        self.e.register(5,1,4,True)
        self.m.save_plan(self.plan)
        self.e.run(dict(self.cfg,_mobile_schedule=self.m),SECRET)
        self.assertEqual([],self.cli.ticket_calls)
        self.assertEqual([],self.cli.text_calls)
        self.assertEqual(2,len(self.m.shelf()['images']))
        self.m.remove_plan(5)
        self.assertEqual([],self.m.shelf()['plans'])

    def test_combined_text_sorted_no_duplicates(self):
        self.m.run(self.cli,self.cfg,self.plan)
        raw=dict(sid=5,items=[dict(pid=n,kind='ocr') for n in (2,1)])
        out,filename=self.m.combine(self.cfg,raw)
        body=out.read().decode('utf-8-sig')
        self.assertLess(body.index('회차 1'),body.index('회차 2'))
        self.assertTrue(filename.endswith('.txt'))
        raw['items'][0]['pid']=1
        with self.assertRaises(Error):
            self.m.combine(self.cfg,raw)

    def test_inaccessible_worker_does_not_mark_complete(self):
        self.m.sock=self.root/'none'
        self.m.start(self.cfg,lambda: SECRET,self.plan)
        self.e.thread.join(3)
        self.assertEqual('error',self.e.state['status'])
        self.assertFalse(self.m.shelf()['images'])
        self.assertFalse(self.e.active)


class WebTests(unittest.TestCase):
    setUp=test_adapter.AdapterTests.setUp
    tearDown=test_adapter.AdapterTests.tearDown
    call=test_adapter.AdapterTests.call

    def test_file_response_and_access(self):
        from kakao_novel_downloader.storage import digest
        cfg=self.mod.raw_config()
        p=Path(cfg['download_path'])/'novel.txt'
        p.parent.mkdir(parents=True)
        p.write_text('테스트')
        ep=dict(number=1,title='첫 회',pid=2)
        self.mod.engine.record(1,ep,'completed',path=str(p),sha256=digest(p))
        with self.app.test_request_context('/',method='POST',data={'csrf_token':'ok'}):
            session['kakao_novel_csrf']='ok'
            response=self.mod.process_command('mobile_file','1','2','txt',request)
            self.assertIn('attachment',response.headers['Content-Disposition'])
            self.assertIn('no-store',response.headers['Cache-Control'])
            response.direct_passthrough=False
            self.assertEqual('테스트',response.get_data(as_text=True))
            response.close()
        self.assertEqual(403,self.call('mobile_file',token='')[1])
        self.assertEqual('success',self.call('mobile_shelf').get_json()['ret'])

    def test_visit_is_read_only_and_saves_rotated_cookie(self):
        self.mod.cookie_path.write_text(SECRET)
        with self.mod.engine.connect() as db:
            db.execute('INSERT INTO catalog VALUES(?,?)',(123,'{}'))
        def check(cli,sid):
            self.assertEqual(123,sid)
            cli.session.cookies.set('_kau','new-value',domain='.kakao.com')
        with patch.object(Client,'visit_home') as visit,patch.object(Client,'tickets',check),patch.object(Client,'rent_waitfree') as rent:
            result=self.call('visit').get_json()
            self.assertIn('갱신됨',result['msg'])
            self.assertIn('new-value',self.mod.read_cookie())
            self.assertNotIn('new-value',str(result))
            rent.assert_not_called()
            visit.assert_called_once()
        self.assertNotIn('new-value',str(self.mod.engine.snapshot()))

    def test_visit_rotates_page_cookie_before_ticket_probe(self):
        self.mod.cookie_path.write_text(SECRET)
        cli=self.mod.make_client(SECRET)
        from unittest.mock import MagicMock
        def rotate(*args,**kwargs):
            cli.session.cookies.set('_kau','page-only',domain='.kakao.com')
            r=MagicMock()
            r.__enter__.return_value.status_code=200
            return r
        with patch.object(cli.session,'get',side_effect=rotate):
            cli.visit_home()
        self.assertIn('page-only',self.mod.read_cookie())
        cli.close()

    def test_optional_alerts_deduplicate_no_credentials_in_message(self):
        from kakao_novel_downloader.alerts import notify
        with patch.dict('os.environ',{'KND_TELEGRAM_TOKEN':'123:fake','KND_TELEGRAM_CHAT':'1234',
                                      'KND_DISCORD_WEBHOOK':''}),patch('requests.post') as post:
            post.return_value.status_code=200
            for _ in range(2):
                notify(self.mod.engine,12,'login','확인 필요')
            post.assert_called_once()
            self.assertNotIn('fake',str(post.call_args.kwargs))

    def test_browser_cookie_sync_and_expiry(self):
        self.mod.cookie_path.write_text(SECRET)
        cli=self.mod.make_client(SECRET)
        prev=json.loads(SECRET)[0]
        prev.update(path='/',secure=True,expires=-1)
        changed=dict(prev,value='changed',httpOnly=True,sameSite='Lax')
        cli.apply_browser_cookies([prev],[changed,dict(prev,domain='other.com',value='leak')])
        row=json.loads(self.mod.read_cookie())[0]
        self.assertEqual('changed',row['value'])
        self.assertEqual('Lax',row['rest']['SameSite'])
        self.assertIsNone(row['expires'])
        self.assertNotIn('leak',self.mod.read_cookie())
        cli.apply_browser_cookies([changed],[])
        self.assertEqual([],json.loads(self.mod.read_cookie()))
        cli.close()
