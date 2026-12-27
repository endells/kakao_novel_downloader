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
            send('ready', **getattr(self.server,'capabilities',{}))
        elif cmd['op']=='ocr':
            self.rfile.read(cmd['size'])
            send('text','서버 접속 없이 읽기'.encode())
        elif cmd['op']=='capture':
            for n in getattr(self.server,'rewind',[]):
                send('rewind', current=n, total=3)
            if getattr(self.server,'failure',None):
                send('error', code=self.server.failure)
                return
            for n in self.server.positions:
                data=b'\x89PNG\r\n\x1a\n'+b'\0'*8+struct.pack('>II',1080,1800)+bytes([n])
                send('image',data,current=n,total=getattr(self.server,'total',3))
            if getattr(self.server,'turn_error',False):
                send('error',code='counter',stage='turn',current=n,total=self.server.total)
                return
            send('done',final_spread=getattr(self.server,'final_spread',False))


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

    def test_schedule_does_not_inherit_txt_waitfree(self):
        self.e.register(5,1,4,True)
        self.m.save_plan(self.plan)
        self.e.run(dict(self.cfg,_mobile_schedule=self.m),SECRET)
        self.assertEqual([],self.cli.ticket_calls)
        self.assertEqual([],self.cli.text_calls)
        self.assertEqual(2,len(self.m.shelf()['images']))
        self.m.remove_plan(5)
        self.assertEqual([],self.m.shelf()['plans'])

    def test_existing_plan_migration_needs_explicit_opt_in(self):
        with self.e.connect() as db:
            db.executescript("""DROP TABLE mobile_plans;
                CREATE TABLE mobile_plans(sid INTEGER PRIMARY KEY,first INTEGER,last INTEGER,ocr INTEGER);
                INSERT INTO mobile_plans VALUES(5,1,4,1);""")
        self.m = Mobile(self.e)
        self.assertEqual([dict(self.plan,last=4,waitfree=0)],self.m.shelf()['plans'])
        for val in (False,None,'true',1):
            self.assertEqual(0, self.m.plans(dict(self.req,waitfree=val))['waitfree'])
        self.m.save_plan(self.m.plans(dict(self.req,waitfree=True)))
        self.assertEqual(1,Mobile(self.e).shelf()['plans'][0]['waitfree'])

    def test_scheduled_images_use_one_waitfree_then_resume(self):
        self.e.register(5,1,4,False)
        self.m.save_plan(self.m.plans(dict(self.req,last=4,waitfree=True)))
        cfg = dict(self.cfg,_mobile_schedule=self.m)
        self.e.run(cfg,SECRET)
        self.assertEqual([3],self.cli.ticket_calls)
        self.assertEqual([3],self.cli.open_calls)
        self.assertEqual(3,len(self.m.shelf()['images']))
        self.assertEqual('rented',self.e.episode_record(5,3)['status'])
        self.assertNotIn('private-ticket',str(self.m.shelf())+str(self.e.snapshot()))
        self.e.run(cfg,SECRET)
        self.assertEqual([3],self.cli.ticket_calls)
        self.cli.charged = True
        self.e.run(dict(self.cfg,_work_images=self.m),SECRET,5)
        self.assertEqual([3,4],self.cli.ticket_calls)
        self.assertEqual([],self.cli.text_calls)
        self.assertEqual(4,len([r for r in self.m.shelf()['images'] if r['ocr_saved']]))

    def test_no_spending_without_charge_eligible_type_helper_and_folder(self):
        plan = dict(self.plan,first=3,waitfree=1)
        self.cli.charged=False
        self.assertIn('충전 대기',self.m.run(self.cli,self.cfg,plan))
        self.cli.charged=True
        self.cli.rental_type='RT01'
        self.assertIn('가능 여부',self.m.run(self.cli,self.cfg,plan))
        self.cli.rental_type='RT05'
        with patch.object(self.m,'ping',side_effect=Error('연결 실패')):
            with self.assertRaisesRegex(Error,'연결 실패'):
                self.m.run(self.cli,self.cfg,plan)
        with patch('kakao_novel_downloader.mobile.tempfile.TemporaryFile',side_effect=OSError()):
            with self.assertRaisesRegex(Error,'폴더'):
                self.m.run(self.cli,self.cfg,plan)
        self.assertEqual([],self.cli.ticket_calls)
        self.assertIsNone(self.e.episode_record(5,3))

    def test_image_rent_uncertain_blocks_txt_and_image_on_restart(self):
        self.e.register(5,3,3,True)
        plan = dict(self.plan,first=3,waitfree=1)
        self.cli.uncertain=True
        with self.assertRaisesRegex(Error,'불확실'):
            self.m.run(self.cli,self.cfg,plan)
        self.assertEqual('ticket_uncertain',self.e.episode_record(5,3)['status'])
        self.cli.uncertain=False
        self.assertIn('이력',Mobile(self.e).run(self.cli,self.cfg,plan))
        self.e.run(self.cfg,SECRET,5)
        self.assertEqual([3],self.cli.ticket_calls)
        self.assertIsNone(self.m.record(5,3))

    def test_image_retry_after_failed_capture_uses_existing_rental(self):
        plan = dict(self.plan,first=3,waitfree=1)
        with patch.object(self.m,'capture',side_effect=Error('캡처 실패')):
            with self.assertRaisesRegex(Error,'캡처 실패'):
                self.m.run(self.cli,self.cfg,plan)
        self.assertIsNone(self.m.record(5,3))
        self.cli.charged=True
        self.cli.eps[2]['access']='locked'
        self.assertIn('이력',self.m.run(self.cli,self.cfg,plan))
        self.cli.eps[2]['access']='rented'
        self.m.run(self.cli,self.cfg,plan)
        self.assertTrue(self.m.record(5,3)['ocr_saved'])
        self.assertEqual([3],self.cli.ticket_calls)

    def test_image_uses_active_rental_even_if_list_says_locked(self):
        plan = dict(self.plan,first=3,waitfree=1)
        with patch.object(self.cli,'ready',return_value={'single':{'is_done':True}}):
            self.m.run(self.cli,self.cfg,plan)
        self.assertTrue(self.m.record(5,3)['ocr_saved'])
        self.assertFalse(self.cli.ticket_calls)

    def test_image_preserves_prior_txt_records(self):
        plan = dict(self.plan,first=3,waitfree=1)
        for status in ('completed','unsupported','ticket_pending','rented','missing'):
            self.e.record(5,self.cli.eps[2],status)
            before=self.e.episode_record(5,3)
            self.assertIn('이력',self.m.run(self.cli,self.cfg,plan))
            self.assertEqual(before,self.e.episode_record(5,3))
        self.assertFalse(self.cli.ticket_calls)

    def test_image_shelf_and_preview(self):
        self.e.record(5,self.cli.eps[2],'completed',path='prior.txt')
        self.m.run(self.cli,self.cfg,self.plan)
        shelf=self.m.shelf()
        self.assertNotIn('texts',shelf)
        self.assertEqual(2,len(shelf['images']))
        folder=Path(self.m.record(5,1)['folder'])
        self.assertEqual((folder/'0002.png').read_bytes(),self.m.preview(self.cfg,5,1,2).getvalue())
        for sid,pid,index in [(5,1,0),(5,1,3),(5,3,1),(6,1,1)]:
            with self.assertRaises(Error):
                self.m.preview(self.cfg,sid,pid,index)
        (folder/'0002.png').unlink()
        (folder/'0002.png').symlink_to(folder/'0001.png')
        with self.assertRaises(Error):
            self.m.preview(self.cfg,5,1,2)

    def test_pair_needs_end_card_and_full_sequence(self):
        self.server.total=4
        plan=dict(self.plan,last=1)
        for positions,flag in [([1,3],False),([1],True),([1,2,3],True)]:
            self.server.positions=positions
            self.server.final_spread=flag
            with self.assertRaises(Error):
                self.m.run(self.cli,self.cfg,plan)
            self.assertIsNone(self.m.record(5,1))
        self.server.positions=[1,3]
        self.m.run(self.cli,self.cfg,plan)
        self.assertEqual(2,self.m.record(5,1)['screens'])

    def test_failure_contains_stage_and_uncommitted_screens(self):
        self.server.total=6
        self.server.turn_error=True
        with self.assertRaisesRegex(Error,'임시 2장.*다음 쪽 이동 3/6쪽'):
            self.m.run(self.cli,self.cfg,self.plan)
        self.assertFalse(self.m.shelf()['images'])
        self.assertFalse(list((self.root/'books'/'mobile'/'5').iterdir()))

    def test_latest_follows_new_episodes_and_keeps_fixed_range(self):
        cfg=dict(self.cfg,_mobile_schedule=self.m)
        self.cli.eps[2]['access']='free'
        third=self.cli.eps[2]
        self.cli.eps=self.cli.eps[:2]
        self.m.save_plan(self.m.plans(dict(self.req,last=2,enabled=True)))
        self.e.run(cfg,SECRET)
        self.cli.eps.append(third)
        self.e.run(cfg,SECRET)
        fixed=self.m.dashboard()['items'][0]
        self.assertEqual((2,2,None),(fixed['total'],fixed['saved'],fixed['upcoming']))
        self.m.save_plan(self.m.plans(dict(self.req,last=0,enabled=True)))
        self.assertEqual(3,self.m.dashboard()['items'][0]['upcoming']['pid'])
        self.e.run(cfg,SECRET)
        latest=Mobile(self.e).dashboard()['items'][0]
        self.assertEqual((0,3,3,3),(latest['last'],latest['saved'],latest['converted'],latest['recent']['pid']))
        self.assertEqual(3,len([r for r in self.server.requests if r['op']=='capture']))
        self.assertEqual([],self.cli.ticket_calls)

    def test_separate_run_buttons_and_disabled_image_schedule(self):
        self.e.register(5,1,2,True)
        self.m.save_plan(self.m.plans(dict(self.req,last=1,enabled=False)))
        self.e.analyze(6,SECRET)
        self.e.register(6,1,1,False)
        self.assertEqual([6],[w['sid'] for w in self.m.dashboard()['legacy']])
        self.e.run(dict(self.cfg,_work_images=self.m,_legacy_only=True),SECRET)
        self.assertEqual([1],self.cli.text_calls)
        self.e.run(dict(self.cfg,_mobile_schedule=self.m),SECRET)
        self.assertEqual([],self.server.requests)
        self.e.run(dict(self.cfg,_work_images=self.m,_images_only=True),SECRET,5)
        self.assertEqual([1],self.cli.text_calls)
        self.assertEqual(1,len(self.m.shelf()['images']))
        self.m.remove_plan(5)
        self.assertFalse(next(r for r in self.e.snapshot()['works'] if r['sid']==5)['enabled'])

    def test_number_lookup_uses_saved_product_id_not_series_id(self):
        from unittest.mock import Mock
        sid, pid = 88003101, 88003202
        self.cli.eps[1]['pid'] = pid
        self.e.analyze(sid, SECRET)
        self.cli.catalog = Mock(wraps=self.cli.catalog)
        book = self.m.lookup(str(pid), lambda: SECRET)
        self.cli.catalog.assert_called_once_with(sid)
        self.assertEqual((sid,pid),(book['sid'],book['selected_pid']))
        self.assertEqual((sid,pid),self.m.target(f'https://page.kakao.com/content/{sid}/viewer/{pid}/?a=b'))
        self.assertEqual((sid,None),self.m.target(str(sid)))
        self.assertNotIn('meta',book)
        self.assertEqual([],self.cli.ticket_calls)
        self.assertEqual([],self.server.requests)

    def test_unknown_id_error_and_ticket_lookup(self):
        from kakao_novel_downloader.client import ApiError, AuthError
        failure = ApiError('/api/gateway/api/v2/content/product/list',-205)
        with patch.object(self.cli,'catalog',side_effect=failure):
            with self.assertRaisesRegex(Error,'전체 주소'):
                self.m.lookup('87654',lambda:SECRET)
        with patch.object(self.cli,'tickets',side_effect=ApiError('/api/gateway/api/v1/ticket/my',-205)):
            self.assertIsNone(self.m.lookup('5',lambda:SECRET)['waitfree_charged'])
        with patch.object(self.cli,'tickets',side_effect=AuthError('로그인 만료')):
            with self.assertRaises(AuthError):
                self.m.lookup('5',lambda:SECRET)
        with self.assertRaisesRegex(Error,'회차가 없습니다'):
            self.m.lookup('https://page.kakao.com/content/5/viewer/1222/',lambda:SECRET)

    def test_ambiguous_number_never_selects_first(self):
        self.e.analyze(8,SECRET)
        with self.assertRaisesRegex(Error,'전체 주소'):
            self.m.target('2')
        self.assertEqual((8,2),self.m.target('https://page.kakao.com/content/8/viewer/2'))
        self.assertEqual([],self.cli.ticket_calls)

    def test_manual_respects_image_plan_even_at_blocked_episode(self):
        self.e.register(5,1,4,True)
        self.e.set_work(5,'unsupported','TXT 보류',2)
        self.m.save_plan(dict(self.plan,first=2,last=2))
        self.e.run(dict(self.cfg,_work_images=self.m),SECRET,5)
        work=self.e.snapshot()['works']
        self.m.annotate(work)
        self.assertEqual(1,work[0]['image_count'])
        self.assertEqual(1,work[0]['ocr_count'])
        self.assertEqual('unsupported',work[0]['status'])
        self.assertEqual(2,work[0]['blocked_pid'])
        self.assertEqual(2,self.m.details(5)['images'][0]['pid'])
        self.assertEqual([],self.cli.text_calls)
        self.assertEqual([],self.cli.ticket_calls)
        self.assertIn('완료',work[0]['image_result']['message'])

    def test_automatic_pause_manual_and_remove(self):
        self.e.register(5,1,4,True)
        self.m.save_plan(dict(self.plan,first=1,last=1))
        self.e.toggle(5,False)
        self.e.run(dict(self.cfg,_mobile_schedule=self.m),SECRET)
        self.e.run(dict(self.cfg,_work_images=self.m),SECRET)
        self.assertEqual([],self.server.requests)
        self.e.run(dict(self.cfg,_work_images=self.m),SECRET,5)
        self.assertEqual(1,len(self.m.shelf()['images']))
        self.e.remove(5)
        self.assertFalse(self.m.shelf()['plans'])
        self.assertEqual(1,len(self.m.shelf()['images']))

    def test_ocr_pending_without_login_skips_done(self):
        self.m.run(self.cli,self.cfg,dict(self.plan,ocr=0))
        self.m.ocr(self.cfg,5,1)
        self.server.requests.clear()
        self.e.client_factory=lambda *a,**kw:self.fail('offline OCR triggered network')
        self.m.start(self.cfg,pending_sid=5)
        self.e.thread.join(5)
        self.assertEqual('done',self.e.state['status'])
        self.assertEqual(1,self.e.state['completed'])
        self.assertEqual(['ping','ocr','ocr'],[r['op'] for r in self.server.requests])
        self.assertTrue(self.m.record(5,2)['ocr_saved'])

    def test_manual_failure_never_switches_to_text_or_waitfree(self):
        self.e.register(5,1,4,True)
        self.m.save_plan(self.plan)
        self.m.sock=self.root/'none'
        with self.assertRaises(Error):
            self.e.run(dict(self.cfg,_work_images=self.m),SECRET,5)
        self.assertEqual([],self.cli.text_calls)
        self.assertEqual([],self.cli.ticket_calls)
        work=self.e.snapshot()['works']
        self.m.annotate(work)
        self.assertEqual('warning',work[0]['image_result']['level'])

    def test_helper_capabilities_distinguish_old_version(self):
        self.assertIn('구버전', self.m.ping())
        self.server.capabilities = dict(version='0.3.2', rewind=True)
        self.assertIn('v0.3.2 연결됨 · 첫 쪽 자동 이동 지원',self.m.ping())

    def test_rewind_first_then_save_and_ocr_only_once(self):
        self.server.rewind=[3,2,1]
        plan = dict(self.plan,first=2,last=2,waitfree=1)
        self.m.run(self.cli,self.cfg,plan)
        self.m.run(self.cli,self.cfg,plan)
        self.assertTrue(self.server.requests[0]['progress'])
        self.assertEqual(['capture','ocr','ocr'],[r['op'] for r in self.server.requests])
        self.assertEqual(2,self.m.record(5,2)['screens'])
        self.assertTrue(self.m.record(5,2)['ocr_saved'])
        self.assertEqual([],self.cli.ticket_calls)
        self.assertIn('3쪽에서 1쪽으로 이동 확인', str(self.e.snapshot()['logs']))

    def test_rewind_failure_is_error_in_run_all_and_retries_without_ticket(self):
        self.e.register(5,2,2,True)
        self.m.save_plan(dict(self.plan,first=2,last=2,waitfree=1))
        self.server.rewind=[3,2]
        self.server.failure='rewind'
        self.e.start(dict(self.cfg,_work_images=self.m),SECRET)
        self.e.thread.join(5)
        snap = self.e.snapshot()
        self.assertEqual('error',snap['state']['status'])
        self.assertEqual('error',snap['logs'][0]['level'])
        self.assertIn('현재 2/3쪽',snap['logs'][0]['message'])
        self.assertNotIn('done',snap['logs'][0]['message'])
        self.assertEqual(0,snap['state']['completed'])
        self.assertIsNone(self.m.record(5,2))
        self.assertFalse(list(self.root.rglob('.part-*')))
        self.server.rewind=[3,1]
        self.server.failure=None
        self.e.start(dict(self.cfg,_mobile_schedule=self.m),SECRET)
        self.e.thread.join(5)
        self.assertEqual('done',self.e.state['status'])
        self.assertEqual(1,self.e.state['completed'])
        self.assertFalse(self.cli.ticket_calls)

    def test_mixed_results_distinguish_partial_failure(self):
        for sid in (5,6):
            self.e.analyze(sid,SECRET)
            self.e.register(sid,2,2,False)
            self.m.save_plan(dict(self.plan,sid=sid,first=2,last=2))
        with patch.object(self.m,'ping',side_effect=[Error('연결 끊김'),None]):
            self.e.start(dict(self.cfg,_mobile_schedule=self.m),SECRET)
            self.e.thread.join(5)
        self.assertEqual('partial',self.e.state['status'])
        self.assertEqual(1,self.e.state['completed'])
        self.assertIn('일부 완료',self.e.snapshot()['logs'][0]['message'])
        self.assertIsNone(self.m.record(5,2))
        self.assertTrue(self.m.record(6,2))

    def test_rewind_missing_first_or_wrong_direction_never_saved(self):
        for frames in ([3,2],[2,3],[3,3],[0],[4]):
            self.server.rewind=frames
            with self.assertRaises(Error):
                self.m.run(self.cli,self.cfg,dict(self.plan,first=2,last=2))
            self.assertIsNone(self.m.record(5,2))
        self.assertFalse(self.cli.ticket_calls)
        self.assertFalse(list(self.root.rglob('*.png')))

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

    def test_preview_and_removed_download_commands(self):
        with self.app.test_request_context('/',method='POST',data={'csrf_token':'ok'}):
            session['kakao_novel_csrf']='ok'
            with patch.object(self.mod.mobile,'preview',return_value=BytesIO(b'png-data')):
                response=self.mod.process_command('image_preview','1','2','1',request)
            self.assertEqual('image/png',response.mimetype)
            self.assertNotIn('attachment',response.headers.get('Content-Disposition',''))
            self.assertIn('no-store',response.headers['Cache-Control'])
            response.direct_passthrough=False
            self.assertEqual(b'png-data',response.get_data())
            response.close()
        self.assertEqual(403,self.call('image_preview',token='')[1])
        for cmd in ('mobile_file','mobile_combine','mobile_ocr','work_ocr'):
            self.assertEqual('error',self.call(cmd).get_json()['ret'])
        for cmd in ('mobile_shelf','image_status'):
            self.assertEqual('success',self.call(cmd).get_json()['ret'])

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
