import json
import os
import secrets
import re
from urllib.parse import urlparse
from pathlib import Path

from flask import jsonify, render_template, session, send_file
from framework import F, Job
from plugin import PluginModuleBase

from .client import Error, AuthError, Client, parse_cookies, series_id
from .core import DEFAULTS, Engine, config
from .storage import atomic_bytes
from .mobile import Mobile


class ModuleBasic(PluginModuleBase):
    db_default = dict(DEFAULTS, db_version='1')

    def __init__(self, P):
        super().__init__(P, name='basic', first_menu='works', scheduler_desc='카카오소설 기다무 순차 다운로드')
        self.engine = Engine(Path(F.config['path_data']) / 'db' / 'kakao_novel_downloader.db')
        self.cookie_path = self.engine.db_path.parent / 'kakao_novel_downloader_cookie.json'
        self.engine.client_factory = self.make_client
        self.mobile = Mobile(self.engine)

    def raw_config(self):
        values = {k: self.P.ModelSetting.get(k) or v for k, v in DEFAULTS.items()}
        values['download_path'] = values['download_path'] or str(Path(F.config['path_data']) / 'downloads' / 'kakao_novel')
        return values

    def read_cookie(self):
        try:
            return self.cookie_path.read_text(encoding='utf-8')
        except OSError:
            raise Error('설정에서 로그인 쿠키를 먼저 저장하세요.') from None

    def make_client(self, cookie, **kwargs):
        expected = cookie
        failed = False

        def save_refreshed(current):
            nonlocal expected, failed
            try:
                # 모든 호출은 엔진의 작업 잠금 안에서 실행합니다.
                # 새로 입력하거나 지운 쿠키를 이전 세션이 덮어쓰지 않습니다.
                if self.cookie_path.read_text(encoding='utf-8') != expected:
                    return False
                atomic_bytes(self.cookie_path, current.encode('utf-8'), 0o600)
                expected = current
                failed = False
            except OSError:
                if not failed:
                    self.engine.event(None, '[쿠키] 자동 저장 실패: 저장 경로와 권한을 확인하세요.', 'warning')
                    failed = True
                return False
            self.engine.event(None, '[쿠키] 서버 갱신 내용 자동 저장 완료 · 다음 실행부터 사용')
            return True

        return Client(cookie, on_cookies=save_refreshed, **kwargs)

    def sync_schedule(self, cfg):
        name = self.get_scheduler_name()
        if F.scheduler.is_include(name):
            F.scheduler.remove_job(name)
        if cfg['basic_auto_start']:
            job = Job(self.P.package_name, name, str(cfg['basic_interval']),
                      self.scheduler_function, '카카오소설 기다무 순차 다운로드')
            F.scheduler.add_job_instance(job, run=False)
        self.engine.event(None, '[스케줄] ' + ('등록: %s분 간격' % cfg['basic_interval'] if cfg['basic_auto_start'] else '자동 확인 꺼짐'))

    def plugin_load(self):
        try:
            self.sync_schedule(config(self.raw_config()))
        except Exception as exc:
            self.P.logger.warning('카카오소설 스케줄 등록 실패: %s', type(exc).__name__)
            self.engine.event(None, '[스케줄] 등록 실패: ' + type(exc).__name__, 'error')

    def plugin_unload(self):
        self.engine.stop()
        if F.scheduler.is_include(self.get_scheduler_name()):
            F.scheduler.remove_job(self.get_scheduler_name())

    def scheduler_function(self):
        with F.app.app_context():
            self.engine.event(None, '[스케줄] 호출됨')
            try:
                cfg = config(self.raw_config())
                if not cfg['basic_auto_start']:
                    self.engine.event(None, '[스케줄] 건너뜀: 자동 확인 꺼짐')
                    return
                if self.engine.active:
                    self.engine.event(None, '[스케줄] 건너뜀: 다른 작업 진행 중', 'warning')
                    return
                cfg['_mobile_schedule'] = self.mobile
                self.engine.start(cfg, self.read_cookie(), source='스케줄')
            except Exception as exc:
                self.engine.event(None, '[스케줄] 시작 실패: ' + (str(exc) if isinstance(exc, Error) else type(exc).__name__), 'error')

    def process_menu(self, sub, req):
        if sub not in ('works', 'add', 'mobile', 'copy', 'setting', 'history', 'logs'):
            sub = 'works'
        if not session.get('kakao_novel_csrf'):
            session['kakao_novel_csrf'] = secrets.token_urlsafe(32)
        return render_template('kakao_novel_downloader_basic.html', page=sub,
            package_name=self.P.package_name, cfg=self.raw_config(),
            csrf=session['kakao_novel_csrf'], socket_dir=str(self.mobile.directory), cookie_saved=self.cookie_path.is_file())

    def process_command(self, command, arg1=None, arg2=None, arg3=None, req=None):
        expected = session.get('kakao_novel_csrf', '')
        given = req.form.get('csrf_token', '') if req is not None else ''
        if req is None or req.method != 'POST' or not expected or not secrets.compare_digest(expected, given):
            return jsonify(ret='error', msg='페이지를 새로고침한 후 다시 시도하세요.'), 403
        try:
            if command == 'visit':
                # 페이지를 실제로 열었을 때 한 번만 확인한다. 4초마다 갱신되는 상태 조회와 분리.
                if not self.cookie_path.is_file():
                    return jsonify(ret='success', msg='쿠키 미설정 · 저장해 둔 파일은 받을 수 있습니다.')
                with self.engine.connect() as db:
                    row = db.execute('SELECT sid FROM catalog ORDER BY rowid DESC LIMIT 1').fetchone()
                if not row:
                    # 처음 등록하기 전에도 공식 사이트 방문으로 Set-Cookie를 확인한다.
                    with self.engine.operation():
                        cli = self.make_client(self.read_cookie())
                        try:
                            cli.visit_home()
                        finally:
                            cli.close()
                    return jsonify(ret='success', msg='카카오페이지 접속 완료 · 작품 등록 후 로그인 검증 가능')
                if self.engine.active:
                    return jsonify(ret='success', msg='작업 중 · 응답에서 갱신된 쿠키를 저장합니다.')
                with self.engine.operation():
                    previous = self.read_cookie()
                    cli = self.make_client(previous)
                    try:
                        cli.timeout = (3, 6)
                        cli.visit_home()
                        cli.tickets(row['sid'])
                    finally:
                        cli.close()
                    updated = previous != self.read_cookie()
                return jsonify(ret='success', msg='로그인 조회 성공 · ' + ('쿠키 갱신됨' if updated else '기존 쿠키 유지'))
            if command == 'mobile_shelf':
                return jsonify(ret='success', **self.mobile.shelf())
            if command == 'mobile_ping':
                self.mobile.ping()
                return jsonify(ret='success', msg='도우미에 연결되었습니다.')
            if command == 'mobile_catalog':
                return jsonify(ret='success', data=self.mobile.lookup(arg1,self.read_cookie))
            if command == 'work_images':
                return jsonify(ret='success', **self.mobile.details(series_id(arg1), self.read_cookie if arg2=='refresh' else None))
            if command == 'work_ocr':
                self.mobile.start(config(self.raw_config()), pending_sid=series_id(arg1))
                return jsonify(ret='success',msg='저장된 회차 중 미변환 이미지만 OCR로 처리합니다.')
            if command in ('mobile_run', 'mobile_plan'):
                plan = self.mobile.plans(json.loads(arg1 or '{}'))
                if command == 'mobile_plan':
                    self.mobile.save_plan(plan)
                    return jsonify(ret='success', msg='이미지 저장 설정을 적용했습니다. 자동 확인은 작품과 전체 스케줄이 모두 켜져 있을 때 실행됩니다.')
                self.mobile.start(config(self.raw_config()), self.read_cookie, plan)
                return jsonify(ret='success', msg='회차별 열람권 확인과 화면 저장을 시작합니다.')
            if command == 'mobile_cancel':
                self.mobile.remove_plan(int(arg1))
                return jsonify(ret='success', msg='이미지 예약을 해제했습니다. 기존 TXT 설정이 적용됩니다.')
            if command == 'mobile_ocr':
                self.mobile.start(config(self.raw_config()), ocr_only=(int(arg1), int(arg2)))
                return jsonify(ret='success', msg='저장된 화면을 한글로 판독합니다. 카카오에 접속하지 않습니다.')
            if command in ('mobile_file','mobile_combine'):
                cfg = config(self.raw_config())
                if command == 'mobile_combine':
                    path, name = self.mobile.combine(cfg,json.loads(arg1 or '{}'))
                else:
                    path, name = self.mobile.artifact(cfg, int(arg1), int(arg2), arg3)
                response = send_file(path, mimetype='application/octet-stream', as_attachment=True,
                                     download_name=name, conditional=False, etag=False)
                response.headers['Cache-Control'] = 'private, no-store'
                response.headers['X-Content-Type-Options'] = 'nosniff'
                return response
            if command == 'browse_path':
                path = Path(os.path.normpath(str(arg1 or '/').strip() or '/'))
                if not path.is_absolute():
                    raise Error('폴더 선택은 /로 시작하는 컨테이너 내부 경로를 입력하세요.')
                # 아직 생성되지 않은 저장 폴더는 접근 가능한 상위 폴더에서 탐색합니다.
                while not (path.is_dir() and os.access(str(path), os.R_OK | os.X_OK)):
                    if path == path.parent:
                        raise Error('열 수 있는 상위 폴더가 없습니다. FF 폴더 접근 권한을 확인하세요.')
                    path = path.parent
                return jsonify(ret='success', path=str(path))
            if command == 'copy_list':
                return jsonify(ret='success', rules=self.engine.copier.rules())
            if command == 'copy_save':
                with self.engine.operation():
                    rule = self.engine.copier.save(json.loads(arg1 or '{}'))
                return jsonify(ret='success', rule=rule, msg='복사 규칙을 저장했습니다.')
            if command == 'copy_preview':
                with self.engine.operation():
                    result = self.engine.copier.preview(json.loads(arg1 or '{}'))
                return jsonify(ret='success', **result)
            if command == 'copy_run':
                self.engine.start_copy(int(arg1))
                return jsonify(ret='success', msg='기존 TXT 복사를 시작했습니다. 아래 진행 상태를 확인하세요.')
            if command == 'copy_remove':
                with self.engine.operation():
                    self.engine.copier.remove(int(arg1))
                return jsonify(ret='success', msg='복사 규칙만 삭제했습니다. 원본과 복사본은 유지됩니다.')
            if command == 'logs':
                with self.engine.connect() as db:
                    rows = [dict(r) for r in db.execute(
                        "SELECT * FROM logs WHERE (?='' OR message LIKE ?) ORDER BY id DESC LIMIT 1000",
                        ('schedule' if arg1 == 'schedule' else '', '%[스케줄]%' if arg1 == 'schedule' else '%'))]
                return jsonify(ret='success', rows=rows,
                    scheduled=F.scheduler.is_include(self.get_scheduler_name()),
                    enabled=config(self.raw_config())['basic_auto_start'],
                    interval=config(self.raw_config())['basic_interval'], active=self.engine.active)
            if command == 'status':
                snapshot = self.engine.snapshot()
                self.mobile.annotate(snapshot['works'])
                return jsonify(ret='success', **snapshot,
                               scheduled=F.scheduler.is_include(self.get_scheduler_name()))
            if command == 'history':
                return jsonify(ret='success', rows=self.engine.history(int(arg1) if arg1 else None))
            if command == 'viewer_check':
                sid = series_id(arg1)
                match = re.fullmatch(r'/content/[1-9]\d*/viewer/([1-9]\d{0,14})/?', urlparse(str(arg1).strip()).path)
                if not match:
                    raise Error('카카오페이지에서 회차를 연 뒤 해당 뷰어 주소를 입력하세요.')
                pid = int(match[1])
                with self.engine.operation():
                    cli = self.make_client(self.read_cookie())
                    try:
                        _, parts = cli.text_parts(sid, pid)
                    finally:
                        cli.close()
                return jsonify(ret='success', msg='회차 %s · 텍스트 뷰어, 본문 %d개 조각. 실제 파일 저장 여부는 실행 시 확인됩니다.' % (pid, len(parts)))
            if command == 'analyze':
                return jsonify(ret='success', data=self.engine.analyze(arg1, self.read_cookie()))
            if command == 'cached':
                return jsonify(ret='success', data=self.engine.cached(int(arg1)))
            if command == 'register':
                raw = json.loads(arg1 or '{}')
                self.engine.register(int(raw['sid']), int(raw['start_pid']), raw.get('end_pid'),
                                     raw.get('waitfree') is True)
                return jsonify(ret='success', msg='작품을 저장했습니다. 내 작품에서 실행하세요.')
            if command == 'recover':
                sid, pid = int(arg1), int(arg2)
                if sid <= 0 or pid <= 0:
                    raise Error('작품 및 회차 번호를 확인하세요.')
                cfg = config(self.raw_config())
                cfg['_recover_pid'] = pid
                self.engine.start(cfg, self.read_cookie(), sid, source='회차 복구')
                return jsonify(ret='success', msg='새 이용권 없이 중단된 회차만 다시 확인합니다.')
            if command == 'run':
                cfg = config(self.raw_config())
                cfg['_work_images'] = self.mobile
                self.engine.start(cfg, self.read_cookie(), int(arg1) if arg1 else None)
                return jsonify(ret='success', msg='다운로드를 시작했습니다.')
            if command == 'stop':
                self.engine.stop()
                return jsonify(ret='success', msg='중지를 요청했습니다. 진행 중인 네트워크 응답을 기다릴 수 있습니다.')
            if command == 'toggle':
                self.engine.toggle(int(arg1), arg2 == '1')
                return jsonify(ret='success', msg='자동 처리 대상 설정을 변경했습니다.')
            if command == 'remove':
                self.engine.remove(int(arg1))
                return jsonify(ret='success', msg='작품 목록에서 해제했습니다. 파일과 이력은 유지됩니다.')
            if command == 'acknowledge':
                self.engine.acknowledge(int(arg1), int(arg2))
                return jsonify(ret='success', msg='다음 실행에서 재확인합니다.')
            if command == 'epub':
                with self.engine.operation():
                    path = self.engine.export(int(arg1))
                return jsonify(ret='success', msg='EPUB 저장: ' + path if path else '검증된 TXT 파일이 없습니다.')
            if command == 'verify':
                with self.engine.operation():
                    cli = self.make_client(self.read_cookie())
                    try:
                        cli.tickets(series_id(arg1))
                    finally:
                        cli.close()
                return jsonify(ret='success', msg='해당 작품의 로그인 이용권 조회에 성공했습니다.')
            if command == 'save':
                raw = json.loads(arg1 or '{}')
                cfg = config(raw)
                cookie = str(raw.get('cookie') or '').strip()
                if len(cookie) > 200000:
                    raise Error('쿠키 입력이 너무 큽니다.')
                clean = json.dumps(parse_cookies(cookie), ensure_ascii=False) if cookie else None
                with self.engine.operation():
                    if raw.get('clear_cookie') is True:
                        if self.cookie_path.exists():
                            self.cookie_path.unlink()
                    elif clean:
                        atomic_bytes(self.cookie_path, clean.encode('utf-8'), 0o600)
                    for key, value in cfg.items():
                        self.P.ModelSetting.set(key, str(value))
                    self.sync_schedule(cfg)
                return jsonify(ret='success', msg='설정과 스케줄을 저장했습니다.', cookie_saved=self.cookie_path.is_file())
            raise Error('지원하지 않는 명령입니다.')
        except Error as exc:
            if isinstance(exc, AuthError) and command in ('visit','verify','mobile_catalog'):
                from .alerts import notify
                notify(self.engine,0,'login','로그인 또는 접근권을 확인하세요.')
            return jsonify(ret='error', msg=str(exc))
        except (TypeError, KeyError, ValueError):
            return jsonify(ret='error', msg='입력 형식이 올바르지 않습니다.')
        except Exception as exc:
            # 쿠키, API 본문, 서명 URL이 예외 문자열에 들어갈 수 있어 종류만 기록.
            self.P.logger.error('카카오소설 명령 처리 실패 [%s]: %s', command, type(exc).__name__)
            return jsonify(ret='error', msg='처리 실패: ' + type(exc).__name__ + '. 저장 경로와 FF 로그를 확인하세요.')
