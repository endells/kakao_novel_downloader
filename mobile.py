"""NAS용 PNG / CBZ / OCR. TXT와 저장 이력을 분리하고 대여 기록은 공유한다."""
import io
import re
from urllib.parse import urlparse
import json
import shutil
import socket
import struct
import tempfile
import threading
import zipfile
from contextlib import contextmanager
from pathlib import Path
from datetime import datetime, timedelta

from .client import Error, ApiError, AuthError, KST, series_id
from .alerts import notify, destinations
from .storage import atomic_bytes, digest, safe_name

FAILURES = {
    'redirect': '로그인 또는 다른 화면으로 이동했습니다. 카카오페이지에서 로그인과 열람권을 확인하세요.',
    'dialog': '안내 또는 결제 창이 표시되어 중지했습니다. 카카오페이지에서 대여 내역을 확인하세요.',
    'counter': '쪽수 표시가 사라지거나 바뀌었습니다. 뷰어의 페이지 보기를 확인하세요.',
    'early_end': '본문이 끝나기 전에 종료 안내가 나타났습니다. 저장을 보류했습니다.',
    'total_changed': '전체 쪽수가 달라졌습니다. 뷰어 글자 크기와 페이지 보기를 확인하세요.',
    'sequence': '페이지 이동 순서가 달라져 저장을 보류했습니다.',
    'stalled': '다음 화면으로 넘어가지 않았습니다. 뷰어를 확인해 주세요.',
    'access': '뷰어 접근이 거부되었습니다. 카카오페이지에서 열람 여부를 확인하세요.',
    'start': '구버전 도우미에서 회차가 중간 쪽으로 열렸습니다. NAS에서 이미지 도우미를 v0.3.2 이상으로 다시 빌드하세요.',
    'rewind': '첫 쪽 자동 이동 실패 · 공식 뷰어에서 처음으로 버튼을 눌러 1쪽을 확인하고 다시 실행하세요.',
    'empty': '빈 화면 또는 로딩 상태가 계속돼 저장하지 않았습니다.',
    'duplicate': '동일한 화면이 반복돼 회차 저장을 중단했습니다.',
    'next': '마지막 쪽 이전에 다음 페이지를 찾을 수 없습니다.',
    'large': '회차 한도(300쪽 또는 PNG 합계 160MB)를 초과했습니다.',
    'timeout': '화면 로드 시간이 초과됐습니다.',
    'login': '로그인 정보가 만료되었습니다. 다시 로그인한 뒤 쿠키를 입력하세요.',
    'ocr': '한글 OCR 실행 실패. 도우미의 Tesseract 한글 데이터와 메모리를 확인하세요.',
}
BAD = '도우미 응답이 올바르지 않습니다. 플러그인과 같은 버전으로 다시 빌드하세요.'
OFF = '브라우저 도우미 연결 실패. 설치 안내의 소켓 경로와 UID를 확인하세요.'


@contextmanager
def exchange(path, request, payload=b''):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        try:
            sock.settimeout(3)
            sock.connect(str(path))
            sock.settimeout(95 if request['op'] != 'ping' else 2)
            sock.sendall(json.dumps(request).encode() + b'\n' + payload)
        except OSError:
            raise Error(OFF) from None
        with sock.makefile('rb') as stream:
            def read():
                try:
                    meta = json.loads(stream.readline(1024 * 1024))
                    size = int(meta['size'])
                    if not 0 <= size <= 10 * 1024 * 1024:
                        raise Error(BAD)
                    raw = stream.read(size)
                    if len(raw) != size:
                        raise Error(BAD)
                    if meta['kind'] == 'error':
                        stage = {'open':'뷰어 열기','first':'첫 쪽 이동','capture':'화면 저장',
                                 'turn':'다음 쪽 이동'}.get(meta.get('stage'))
                        cur, end = meta.get('current'), meta.get('total')
                        if stage and type(cur) is int and type(end) is int and 1 <= cur <= end <= 300:
                            stage += ' %d/%d쪽' % (cur,end)
                        reason = FAILURES.get(meta.get('code'), '도우미 실행 실패. 설치 상태를 확인하세요.')
                        raise Error((stage + ' · ' if stage else '') + reason)
                    return meta, raw
                except (KeyError, TypeError, ValueError, OSError):
                    raise Error('도우미 응답이 끊겼습니다. 컨테이너 상태를 확인하세요.') from None
            yield read


def short(value):
    return safe_name(value).encode('utf-8')[:135].decode('utf-8', 'ignore').rstrip('. ') or 'book'


def inside(path, base):
    path, base = Path(path), Path(base)
    if path.is_symlink() or base.resolve() not in path.resolve().parents:
        raise Error('저장 경로가 변경되었거나 허용 범위를 벗어났습니다.')
    return path


class Mobile:
    def __init__(self, engine):
        self.e = engine
        self.directory = engine.db_path.parent / 'kakao_mobile'
        self.directory.mkdir(mode=0o700, exist_ok=True)
        if self.directory.is_symlink():
            raise Error('도우미 연결 폴더는 심볼릭 링크를 사용할 수 없습니다.')
        self.sock = self.directory / 'reader.sock'
        with engine.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS mobile_files(
                    sid INTEGER, pid INTEGER, number INTEGER, series TEXT, title TEXT,
                    folder TEXT, saved TEXT, screens INTEGER, checksum TEXT,
                    ocr_saved TEXT, ocr_sha TEXT, ocr_note TEXT,
                    PRIMARY KEY(sid,pid));
                CREATE TABLE IF NOT EXISTS image_results(
                    sid INTEGER PRIMARY KEY, updated TEXT, level TEXT, message TEXT);
                CREATE TABLE IF NOT EXISTS mobile_plans(
                    sid INTEGER PRIMARY KEY, first INTEGER, last INTEGER, ocr INTEGER,
                    waitfree INTEGER NOT NULL DEFAULT 0);
            """)
            if 'waitfree' not in {r[1] for r in db.execute('PRAGMA table_info(mobile_plans)')}:
                db.execute('ALTER TABLE mobile_plans ADD COLUMN waitfree INTEGER NOT NULL DEFAULT 0')

            # 이전 예약의 자동 실행 여부는 해당 작품의 기존 값을 따른다.
            if 'enabled' not in {r[1] for r in db.execute('PRAGMA table_info(mobile_plans)')}:
                db.execute('ALTER TABLE mobile_plans ADD COLUMN enabled INTEGER')

    def target(self, value):
        """전체 주소의 작품·회차 쌍, 또는 이미 조회한 회차의 소속을 확인한다."""
        raw = str(value or '').strip()
        number = series_id(raw)
        if not raw.isdecimal():
            match = re.fullmatch(r'/content/[1-9]\d{0,14}(?:/viewer/([1-9]\d{0,14}))?/?',
                                 urlparse(raw).path)
            if not match:
                raise Error('작품 또는 회차의 전체 주소를 확인하세요.')
            return number, int(match[1]) if match[1] else None
        with self.e.connect() as db:
            # 처음 설치한 버전의 저장 이력과 목록도 그대로 사용한다.
            hits = {row[0] for row in db.execute("""
                SELECT sid FROM episodes WHERE pid=?1
                UNION SELECT sid FROM mobile_files WHERE pid=?1
                UNION SELECT sid FROM works WHERE ?1 IN (start_pid, end_pid, blocked_pid)
                UNION SELECT sid FROM mobile_plans WHERE ?1 IN (first, last)
                """, (number,))}
            known_series = db.execute("""SELECT sid FROM catalog WHERE sid=?1
                                     UNION SELECT sid FROM works WHERE sid=?1""", (number,)).fetchone()
            for row in db.execute("SELECT sid,data FROM catalog WHERE instr(data,?)>0",(raw,)):
                if any(ep['pid']==number for ep in json.loads(row['data'])['episodes']):
                    hits.add(row['sid'])
        if len(hits)>1 or (known_series and hits):
            raise Error('여러 작품과 일치하는 번호입니다. 작품 또는 회차의 전체 주소를 붙여 넣으세요.')
        if hits:
            return hits.pop(), number
        return number, None

    def lookup(self, value, read_cookie):
        sid, pid = self.target(value)
        with self.e.operation():
            cli = self.e.client_factory(read_cookie())
            try:
                try:
                    data = self.e._catalog(cli, sid)
                except ApiError as exc:
                    if exc.code == -205 and pid is None and str(value).strip().isdecimal():
                        raise Error('작품 목록 조회 거부 (코드 -205). 입력한 번호가 회차 ID라면 '
                                    '작품 화면에서 선택하거나 /content/작품ID/viewer/회차ID/ 전체 주소를 넣으세요.') from None
                    raise
                if pid is not None and not any(ep['pid']==pid for ep in data['episodes']):
                    raise Error('조회된 작품 목록에 입력한 회차가 없습니다. 전체 주소를 확인하세요.')
                # 부가 정보인 기다무 상태 조회 실패로 성공한 목록 조회까지 무효화하지 않는다.
                try:
                    charged = (cli.tickets(sid).get('waitfree') or {}).get('charged_complete')
                except AuthError:
                    raise
                except Error:
                    charged = None
                return dict(sid=sid, title=data['title'], episodes=data['episodes'], selected_pid=pid,
                            waitfree_charged=charged if isinstance(charged,bool) else None)
            finally:
                cli.close()

    def annotate(self, works):
        """진행 화면의 짧은 상태 조회에 전체 카탈로그와 경로를 포함하지 않는다."""
        with self.e.connect() as db:
            plans = {r['sid']:dict(r) for r in db.execute('SELECT * FROM mobile_plans')}
            stats = {r['sid']:r for r in db.execute("""
                SELECT sid,COUNT(*) AS images,COUNT(ocr_sha) AS texts,
                       MAX(saved) AS saved,MAX(ocr_saved) AS converted
                FROM mobile_files GROUP BY sid""")}
            results = {r['sid']:dict(r) for r in db.execute('SELECT * FROM image_results')}
        for w in works:
            row = stats.get(w['sid'])
            w.update(image_plan=plans.get(w['sid']), image_result=results.get(w['sid']),
                     image_count=row['images'] if row else 0, ocr_count=row['texts'] if row else 0,
                     image_saved=row['saved'] if row else None, ocr_saved=row['converted'] if row else None)

    def details(self, sid, read_cookie=None):
        with self.e.connect() as db:
            work = db.execute('SELECT sid FROM works WHERE sid=?1 UNION SELECT sid FROM mobile_plans WHERE sid=?1',(sid,)).fetchone()
            if not work:
                raise Error('내 작품 목록을 새로고침하세요.')
            images = [dict(r) for r in db.execute("""
                SELECT pid,number,title,folder,screens,saved,ocr_saved,ocr_note
                FROM mobile_files WHERE sid=? ORDER BY number DESC,pid DESC""",(sid,))]
        if read_cookie:
            book = self.lookup('https://page.kakao.com/content/%s/' % sid,read_cookie)
        else:
            book = self.e.cached(sid)
        return dict(sid=sid,title=book['title'],episodes=book['episodes'], images=images)

    def outcome(self, sid, message, level='info'):
        from .core import now
        with self.e.connect() as db:
            db.execute('INSERT OR REPLACE INTO image_results VALUES(?,?,?,?)',
                       (sid, now(), level, message))
        self.e.event(sid,'[이미지] '+message, level)

    def pending(self, cfg, sid):
        """기존 CBZ가 있는 회차를 일괄 판독한다. 카카오 세션은 사용하지 않는다."""
        with self.e.connect() as db:
            ids = [r[0] for r in db.execute("""SELECT pid FROM mobile_files
                WHERE sid=? AND ocr_sha IS NULL ORDER BY number,pid""",(sid,))]
        if not ids:
            return '변환할 이미지가 없습니다.'
        for pid in ids[:cfg['max_per_title']]:
            self.check()
            note = self.ocr(cfg,sid,pid)
            self.e.event(sid,'[이미지] OCR 완료 · 회차 ID %s %s' % (pid,note))
            with self.e.lock:
                self.e.state['completed'] += 1
        remaining = len(ids)-self.e.state['completed']
        return 'OCR 완료 · 남은 회차 %d개' % remaining

    def ping(self):
        with exchange(self.sock, dict(op='ping')) as receive:
            reply, _ = receive()
            if reply['kind'] != 'ready':
                raise Error(BAD)
            version = reply.get('version')
            if reply.get('rewind') is True and isinstance(version,str) and re.fullmatch(r'\d{1,3}\.\d{1,3}\.\d{1,3}', version):
                if reply.get('final_spread') is True:
                    return '도우미 v%s 연결됨' % version
                return '도우미 v%s 연결됨 · 첫 쪽 자동 이동 지원 · 마지막 쪽 오류 수정은 v0.4.0으로 업데이트하세요.' % version
            return '구버전 도우미 연결됨 · 첫 쪽 자동 이동을 사용하려면 NAS에서 도우미를 다시 빌드하세요.'

    def shelf(self):
        with self.e.connect() as db:
            rows = [dict(r) for r in db.execute("""
                SELECT sid,pid,number,series,title,folder,saved,screens,ocr_saved,ocr_note
                FROM mobile_files ORDER BY saved DESC,number DESC""")]
            plans = [dict(r) for r in db.execute('SELECT sid,first,last,ocr,waitfree FROM mobile_plans ORDER BY sid')]
        return dict(images=rows, plans=plans)

    def dashboard(self):
        """이미지 계획만 조회한다. 마지막 저장 시각은 스케줄 점검 시각과 별도로 표시한다."""
        with self.e.connect() as db:
            plans = db.execute("""SELECT p.sid,p.first,p.last,p.waitfree,p.ocr,
                COALESCE(p.enabled,w.enabled,1) AS enabled,w.title,c.data,
                r.level,r.message,r.updated FROM mobile_plans p
                LEFT JOIN works w USING(sid) LEFT JOIN catalog c USING(sid)
                LEFT JOIN image_results r USING(sid) ORDER BY p.sid""").fetchall()
            legacy = [dict(r) for r in db.execute("""SELECT sid,title,start_pid,end_pid,blocked_pid FROM works
                WHERE sid NOT IN (SELECT sid FROM mobile_plans) ORDER BY title""")]
            rows = {}
            for r in db.execute("""SELECT sid,pid,number,title,saved,screens,ocr_saved,ocr_note
                    FROM mobile_files WHERE sid IN (SELECT sid FROM mobile_plans)
                    ORDER BY saved DESC,number DESC"""):
                rows.setdefault(r['sid'],{})[r['pid']] = dict(r)
        items = []
        for row in plans:
            p = dict(row)
            book = json.loads(p.pop('data') or '{}')
            p['title'] = book.get('title') or p['title'] or str(p['sid'])
            try:
                eps = self.selection(book,p['first'],p['last'])
            except (KeyError,Error):
                eps = []
            all_saved = rows.get(p['sid'],{})
            done = [all_saved[e['pid']] for e in eps if e['pid'] in all_saved]
            todo = next((e for e in eps if e['pid'] not in all_saved or
                         (p['ocr'] and not all_saved[e['pid']]['ocr_saved'])),None)
            p.update(total=len(eps), saved=len(done), converted=sum(bool(r['ocr_saved']) for r in done),
                     recent=max(done, key=lambda r:(r['saved'],r['number']), default=None),
                     start=eps[0] if eps else None, end=eps[-1] if eps else None, upcoming=todo)
            items.append(p)
        with self.e.lock:
            state = dict(self.e.state,active=self.e.active)
        return dict(items=items,legacy=legacy,state=state)

    def preview(self, cfg, sid, pid, index):
        """클라이언트로부터 경로를 받지 않는다. 등록된 회차의 번호가 붙은 화면만 표시한다."""
        item = self.record(sid,pid)
        if not item or not 1 <= index <= item['screens']:
            raise Error('저장된 화면을 찾지 못했습니다.')
        root = Path(cfg['download_path']).resolve()
        base = inside(root / 'mobile' / str(sid),root)
        folder = inside(Path(item['folder']),base)
        path = inside(folder / ('%04d.png' % index),folder)
        if folder.resolve().parent != base.resolve() or not path.is_file():
            raise Error('저장된 이미지가 없습니다. NAS 경로를 확인하세요.')
        with path.open('rb') as f:
            raw = f.read(10*1024*1024 + 1)
        if len(raw)>10*1024*1024 or raw[:8] != b'\x89PNG\r\n\x1a\n' or raw[16:24] != struct.pack('>II',1080,1800):
            raise Error('저장된 PNG를 확인하세요.')
        return io.BytesIO(raw)

    def record(self, sid, pid):
        with self.e.connect() as db:
            row = db.execute('SELECT * FROM mobile_files WHERE sid=? AND pid=?', (sid, pid)).fetchone()
        return dict(row) if row else None

    def artifact(self, cfg, sid, pid, kind):
        # 파일명이나 경로를 HTTP에서 받지 않는다. 현재 저장 루트와 DB 해시를 모두 확인한다.
        if kind == 'txt':
            row = self.e.episode_record(sid, pid)
            if not row or row['status'] != 'completed' or not row.get('path'):
                raise Error('저장된 TXT 이력이 없습니다.')
            path, sha = Path(row['path']), row['sha256']
            if path.suffix.lower() != '.txt':
                raise Error('TXT 파일이 아닙니다.')
        elif kind in ('cbz', 'ocr'):
            row = self.record(sid, pid)
            if not row:
                raise Error('저장된 이미지 이력이 없습니다.')
            path = Path(row['folder']) / ('pages.cbz' if kind == 'cbz' else 'ocr.txt')
            sha = row['checksum' if kind == 'cbz' else 'ocr_sha']
        else:
            raise Error('파일 형식을 확인하세요.')
        inside(path, cfg['download_path'])
        if not sha or not path.is_file() or digest(path) != sha:
            raise Error('파일이 없거나 저장 후 변경됐습니다. NAS 경로를 확인하세요.')
        name = '%05d_%s [%d]%s' % (row['number'], short(row['title']), pid,
                                    {'cbz':'.cbz','ocr':'.ocr.txt','txt':'.txt'}[kind])
        return path, name

    def plans(self, raw):
        if raw.get('allow') is not True:
            raise Error('이미지로 저장할 수 있는 회차인지 확인해 주세요.')
        sid = series_id(raw['sid'])
        first, last = int(raw['first']), int(raw['last'] or 0)
        self.selection(self.e.cached(sid), first, last)
        plan = dict(sid=sid, first=first, last=last, ocr=int(raw.get('ocr') is True),
                    waitfree=int(raw.get('waitfree') is True))
        if 'enabled' in raw:
            plan['enabled'] = int(raw['enabled'] is True)
        return plan

    def save_plan(self, plan):
        with self.e.operation(), self.e.connect() as db:
            db.execute('''INSERT INTO mobile_plans(sid,first,last,ocr,waitfree,enabled)
                VALUES(:sid,:first,:last,:ocr,:waitfree,:enabled)
                ON CONFLICT(sid) DO UPDATE SET first=excluded.first,last=excluded.last,
                    ocr=excluded.ocr,waitfree=excluded.waitfree,
                    enabled=COALESCE(excluded.enabled,mobile_plans.enabled)''',
                dict({'waitfree':0,'enabled':None}, **plan))

    def remove_plan(self, sid):
        with self.e.operation(), self.e.connect() as db:
            if db.execute('DELETE FROM mobile_plans WHERE sid=?', (sid,)).rowcount:
                # 해제만으로 기존 방식의 대여를 자동 재개하지 않는다.
                db.execute('UPDATE works SET enabled=0 WHERE sid=?',(sid,))

    @staticmethod
    def selection(catalog, first, last):
        eps = catalog['episodes']
        ids = [ep['pid'] for ep in eps]
        if first not in ids or (last and last not in ids):
            raise Error('회차를 찾지 못했습니다. 작품을 다시 조회하세요.')
        items = eps[ids.index(first):ids.index(last)+1 if last else None]
        if not items:
            raise Error('종료 회차가 시작 회차보다 앞에 있습니다.')
        return items

    def progress(self, message, **kwargs):
        with self.e.lock:
            self.e.state.update(message=message, **kwargs)

    def check(self):
        if self.e.stop_event.is_set():
            raise Error('중지 요청을 받았습니다. 완료된 파일은 유지됩니다.')

    @staticmethod
    def destination(cfg, sid, ep):
        pid = ep['pid']
        root = Path(cfg['download_path']).resolve()
        base = inside(root / 'mobile' / str(sid), root)
        base.mkdir(parents=True, exist_ok=True)
        target = inside(base / ('%05d_%s [%s]' % (ep['number'], short(ep['title']), pid)), base)
        if target.exists():
            raise Error('같은 회차 폴더가 이미 있습니다. 기존 파일을 보호하기 위해 중지했습니다.')
        return target

    def capture(self, cli, cfg, catalog, ep):
        from .core import now
        sid, pid = catalog['sid'], ep['pid']
        target = self.destination(cfg, sid, ep)
        tmp = Path(tempfile.mkdtemp(prefix='.part-', dir=str(target.parent)))
        count, last, total, size = 0, 0, None, 0
        try:
            cookies = [c for c in json.loads(cli.cookie_snapshot()) if c.get('domain','').lstrip('.')
                       in ('kakao.com', 'page.kakao.com', 'bff-page.kakao.com')]
            req = dict(op='capture', sid=sid, pid=pid, cookies=cookies, progress=True)
            rewind_from = None
            rewind_at = None
            archive = tmp / 'pages.cbz'
            with exchange(self.sock, req) as read, zipfile.ZipFile(archive, 'x', zipfile.ZIP_STORED) as z:
                while True:
                    self.check()
                    try:
                        header, raw = read()
                    except Error as exc:
                        if count:
                            detail = str(exc)
                            if last+1 == total and detail == FAILURES['counter']:
                                detail = '마지막 쪽 확인 실패. 도우미를 v0.4.0으로 업데이트하세요.'
                            raise Error('마지막 확인 %d/%d쪽 · 임시 %d장 · %s' % (last,total,count,detail)) from None
                        if rewind_at and rewind_at > 1:
                            raise Error('시작 %d쪽 · 현재 %d/%d쪽 · %s' % (rewind_from,rewind_at,total,exc)) from None
                        raise
                    kind = header['kind']
                    if kind == 'rewind':
                        current, pages = header.get('current'), header.get('total')
                        if (count or raw or type(current) is not int or type(pages) is not int
                                or not 1 <= current <= pages <= 300 or total not in (None, pages)
                                or (rewind_at is not None and current >= rewind_at)):
                            raise Error(BAD)
                        if rewind_from is None:
                            rewind_from = current
                            self.e.event(sid,'[이미지] 회차 ID %d · %d/%d쪽에서 열림 · 첫 쪽 이동 중' % (pid,current,pages))
                        rewind_at, total = current, pages
                        self.progress('%s · 첫 쪽으로 이동 중 · %d / %d쪽' % (ep['title'], current, pages))
                        if current == 1:
                            self.e.event(sid,'[이미지] 회차 ID %d · %d쪽에서 1쪽으로 이동 확인' % (pid,rewind_from))
                        continue
                    if kind == 'cookies':
                        cli.apply_browser_cookies(header['before'], header['after'])
                        continue
                    if kind == 'done':
                        # 1,3,…,N-1 순서와 종료 안내를 모두 확인한 경우에만 짝수 마지막 쪽 인정.
                        spread = (header.get('final_spread') is True and count > 1
                                  and last + 1 == total and count * 2 == total)
                        if not count or (last != total and not spread):
                            raise Error(BAD)
                        break
                    if kind != 'image' or raw[:8] != b'\x89PNG\r\n\x1a\n' or raw[16:24] != struct.pack('>II',1080,1800):
                        raise Error(BAD)
                    current, pages = header['current'], header['total']
                    if (rewind_at not in (None, 1) or total not in (None, pages) or not last < current <= pages <= 300
                            or (last == 0 and current != 1) or current-last > 2):
                        raise Error(BAD)
                    size += len(raw)
                    if size > 160 * 1024 * 1024:
                        raise Error(BAD)
                    count += 1
                    last, total = current, pages
                    self.progress('%s · %d / %d쪽' % (ep['title'], current, total))
                    filename = '%04d.png' % count
                    atomic_bytes(tmp / filename, raw, 0o600)
                    z.writestr(filename, raw)
            with zipfile.ZipFile(archive) as z:
                if z.testzip() is not None or len(z.namelist()) != count:
                    raise Error('CBZ 검증에 실패했습니다.')
            self.check()
            sha = digest(archive)
            tmp.rename(target)
            try:
                with self.e.connect() as db:
                    db.execute("""INSERT INTO mobile_files
                        (sid,pid,number,series,title,folder,saved,screens,checksum)
                        VALUES(?,?,?,?,?,?,?,?,?)""",
                        (sid,pid,ep['number'],catalog['title'],ep['title'],str(target),now(),count,sha))
            except Exception:
                target.rename(tmp)
                raise
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def ocr(self, cfg, sid, pid):
        from .core import now
        archive, _ = self.artifact(cfg, sid, pid, 'cbz')
        row = self.record(sid, pid)
        output = archive.parent / 'ocr.txt'
        if output.exists():
            if not row['ocr_sha'] or output.is_symlink() or digest(output) != row['ocr_sha']:
                raise Error('수정한 OCR 파일을 보호하기 위해 중단했습니다. 원본을 다른 이름으로 보관하세요.')
        paragraphs, empty = [], []
        with zipfile.ZipFile(archive) as z:
            for i in range(1, row['screens']+1):
                self.check()
                self.progress('한글 OCR · %d / %d 화면' % (i, row['screens']), episode=row['title'])
                name = '%04d.png' % i
                if z.getinfo(name).file_size > 10*1024*1024:
                    raise Error(BAD)
                png = z.read(name)
                with exchange(self.sock, dict(op='ocr', size=len(png)), png) as read:
                    meta, raw = read()
                    if meta['kind'] != 'text':
                        raise Error(BAD)
                    text = raw.decode('utf-8').strip()
                    if not text:
                        empty.append(str(i))
                    paragraphs.append(text or '[%d번째 화면 판독 불가]' % i)
        self.check()
        if len(empty) == len(paragraphs):
            raise Error('인식된 글자가 없습니다. CBZ의 원본 화면을 확인하세요.')
        atomic_bytes(output, ('\n\n'.join(paragraphs)+'\n').encode('utf-8'), 0o600)
        note = '판독 불가 화면 ' + ', '.join(empty) if empty else ''
        with self.e.connect() as db:
            db.execute('UPDATE mobile_files SET ocr_saved=?,ocr_sha=?,ocr_note=? WHERE sid=? AND pid=?',
                       (now(), digest(output), note, sid, pid))
        return note

    def run(self, cli, cfg, plan):
        sid = plan['sid']
        self.progress('회차별 열람권 확인 중', sid=sid,mode='image',episode='')
        old = self.e.cached(sid)
        catalog = self.e._catalog(cli, sid)
        selected = self.selection(catalog, plan['first'], plan['last'])
        alerts = any(destinations())
        if alerts:
            prior = {item['pid'] for item in old['episodes']}
            new = [item for item in selected if item['pid'] not in prior]
            if new:
                notify(self.e,sid,'new%d' % new[-1]['pid'],'신규 회차 %d개' % len(new))
            due = []
            for item in selected:
                if item.get('expires'):
                    expiry = datetime.fromisoformat(item['expires'].replace('Z','+00:00'))
                    expiry = expiry if expiry.tzinfo else expiry.replace(tzinfo=KST)
                    if datetime.now(KST) < expiry <= datetime.now(KST)+timedelta(hours=12):
                        due.append(item)
            if due:
                notify(self.e,sid,'due%d' % due[0]['pid'],'12시간 안에 대여 만료 예정 %d개' % len(due))
        with self.e.connect() as db:
            saved = {row['pid']:row['ocr_sha'] for row in db.execute(
                'SELECT pid,ocr_sha FROM mobile_files WHERE sid=?',(sid,))}
        count, used = 0, False
        for ep in selected:
            self.check()
            pid = ep['pid']
            existing = pid in saved
            if existing and (not plan['ocr'] or saved[pid]):
                continue
            if count >= cfg['max_per_title']:
                return '이번 실행 한도에 도달했습니다. 같은 범위로 이어받을 수 있습니다.'
            self.progress('화면 준비 중', episode=ep['title'],pid=pid)
            if not existing:
                if ep['access'] not in ('free', 'owned', 'rented'):
                    prefix = ep['title'] + ' · '
                    if ep['access'] != 'locked':
                        return prefix + '열람권 상태를 확인할 수 없습니다.'
                    ready = cli.ready(pid)
                    if (ready.get('single') or {}).get('is_done') is not True:
                        if not plan.get('waitfree'):
                            if alerts and (cli.tickets(sid).get('waitfree') or {}).get('charged_complete') is True:
                                notify(self.e,sid,'charged%d' % pid,'기다무 충전 완료 · 대상 회차를 확인하세요.')
                            return prefix + '열람권 확인 필요 · 이미지 기다무 사용 꺼짐'
                        if used:
                            return prefix + '이번 실행에서 기다무 1장 사용 완료 · 다음 실행에서 이어받습니다.'
                        row = self.e.episode_record(sid, pid)
                        if row and (row.get('ticket_uid') or row.get('path') or row['status'] in (
                                'ticket_pending','ticket_uncertain','rented','completed','missing','unsupported')):
                            return prefix + '이전 대여 또는 저장 이력이 있어 기다무를 사용하지 않았습니다. 카카오페이지에서 열람권을 확인하세요.'
                        # 조회 중 연결이 끊기거나 경로가 바뀌었다면 대여 요청 전에 중단한다.
                        self.ping()
                        try:
                            with tempfile.TemporaryFile(dir=str(self.destination(cfg,sid,ep).parent)) as probe:
                                probe.write(b'1')
                                probe.flush()
                        except OSError:
                            raise Error('이미지 저장 폴더에 쓸 수 없습니다. 기다무를 사용하지 않았습니다.') from None
                        self.check()
                        status, reason, uid = self.e.use_waitfree(cli, sid, ep, ready)
                        if not uid:
                            if status=='attention':
                                raise Error(prefix + reason)
                            return prefix + reason
                        used = True
                        cli.open_rental(sid, pid, uid)
                try:
                    self.capture(cli, cfg, catalog, ep)
                except Error as exc:
                    raise Error('%s · 회차 ID %d · %s' % (ep['title'],pid,exc)) from None
                self.e.event(sid, '[이미지] PNG·CBZ 저장 완료 · ' + ep['title'])
            if plan['ocr']:
                try:
                    note = self.ocr(cfg, sid, pid)
                except Error as exc:
                    raise Error('%s · 이미지 저장됨 · OCR 실패 · %s' % (ep['title'],exc)) from None
                self.e.event(sid, '[이미지] OCR 완료 · ' + ep['title'] + ' ' + note)
            count += 1
            with self.e.lock:
                self.e.state['completed'] += 1
        if count and alerts:
            notify(self.e,sid,'saved','NAS용 파일 저장 완료 %d개' % count)
        return ('이미지 작업 %d개 완료' % count + (' · 기다무 1장 사용' if used else '')) if count else '이미 저장한 범위입니다.'

    def start(self, cfg, read_cookie=None, plan=None, ocr_only=None, pending_sid=None):
        from .core import now
        guard = self.e.operation()
        guard.__enter__()

        def work():
            cli = None
            try:
                self.ping()
                if pending_sid is not None:
                    self.progress(self.pending(cfg,sid),status='done')
                elif ocr_only:
                    note = self.ocr(cfg, *ocr_only)
                    self.progress('한글 OCR 완료 ' + note, status='done', completed=1)
                else:
                    cli = self.e.client_factory(read_cookie(), stop=self.e.stop_event)
                    msg = self.run(cli, cfg, plan)
                    self.progress(msg, status='done')
                self.outcome(sid, self.e.state['message'])
            except Exception as exc:
                if isinstance(exc,AuthError):
                    notify(self.e,0,'login','로그인 또는 접근권을 확인하세요.')
                msg = str(exc) if isinstance(exc, Error) else '처리 실패 · ' + type(exc).__name__
                self.progress(msg, status='stopped' if self.e.stop_event.is_set() else 'error')
                self.outcome(sid, msg, 'warning')
            finally:
                try:
                    if cli:
                        cli.close()
                finally:
                    self.progress(self.e.state['message'], finished=now())
                    guard.__exit__(None, None, None)
        try:
            sid = pending_sid if pending_sid is not None else (ocr_only[0] if ocr_only else plan['sid'])
            self.e.stop_event.clear()
            self.progress('도우미 연결 중', status='running', started=now(), finished='',
                          episode='', completed=0, sid=sid,mode='image',pid=None)
            self.e.thread = threading.Thread(target=work, daemon=True, name='mobile-reader')
            self.e.thread.start()
        except Exception:
            guard.__exit__(None,None,None)
            raise
