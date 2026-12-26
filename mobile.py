"""휴대폰용 PNG / CBZ / OCR. 기존 TXT·대여 이력과 독립적으로 동작한다."""
import io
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

from .client import Error, AuthError, KST, series_id
from .alerts import notify, destinations
from .storage import atomic_bytes, digest, safe_name

FAILURES = {
    'redirect': '로그인 또는 다른 화면으로 이동했습니다. 카카오페이지에서 로그인과 열람권을 확인하세요.',
    'dialog': '안내 또는 결제 창이 표시되어 중지했습니다. 이용권은 요청하지 않았습니다.',
    'counter': '쪽수 표시를 확인할 수 없거나 순서가 변경됐습니다. 페이지 보기 설정을 확인하세요.',
    'access': '뷰어 접근이 거부되었습니다. 카카오페이지에서 열람 여부를 확인하세요.',
    'start': '첫 쪽에서 시작하지 않았습니다. 공식 뷰어에서 첫 쪽으로 이동해 주세요.',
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
                        raise Error(FAILURES.get(meta.get('code'), '브라우저 도우미 실행 실패. 설치 상태를 확인하세요.'))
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
                CREATE TABLE IF NOT EXISTS mobile_plans(
                    sid INTEGER PRIMARY KEY, first INTEGER, last INTEGER, ocr INTEGER);
            """)

    def ping(self):
        with exchange(self.sock, dict(op='ping')) as receive:
            if receive()[0]['kind'] != 'ready':
                raise Error(BAD)

    def shelf(self):
        with self.e.connect() as db:
            rows = [dict(r) for r in db.execute("""
                SELECT sid,pid,number,series,title,saved,screens,ocr_saved,ocr_note
                FROM mobile_files ORDER BY saved DESC,number DESC""")]
            txt = [dict(r) for r in db.execute("""
                SELECT e.sid,e.pid,e.number,e.title,e.updated AS saved,w.title AS series
                FROM episodes e LEFT JOIN works w ON e.sid=w.sid
                WHERE e.status='completed' ORDER BY e.updated DESC,e.number DESC""")]
            plans = [dict(r) for r in db.execute('SELECT * FROM mobile_plans ORDER BY sid')]
        return dict(images=rows, texts=txt, plans=plans)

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

    def combine(self, cfg, raw):
        """사용자가 선택한 동일 작품의 회차를 순서대로 검증해 UTF-8로 합친다."""
        sid = series_id(raw['sid'])
        ids = raw['items']
        if not isinstance(ids,list) or not 1 <= len(ids) <= 500:
            raise Error('한 번에 1~500개 회차를 선택하세요.')
        indexed = {}
        for item in ids:
            pid, kind = int(item['pid']), item['kind']
            if pid in indexed or kind not in ('ocr','txt'):
                raise Error('중복 회차 또는 지원하지 않는 형식입니다.')
            row = self.record(sid,pid) if kind == 'ocr' else self.e.episode_record(sid,pid)
            if not row:
                raise Error('회차 이력이 변경되었습니다. 목록을 갱신하세요.')
            indexed[pid] = (row,kind)
        with self.e.connect() as db:
            data = db.execute('SELECT data FROM catalog WHERE sid=?',(sid,)).fetchone()
        book = json.loads(data[0]) if data else {}
        numbers = {ep['pid']:ep['number'] for ep in book.get('episodes',[])}
        rows = sorted(indexed.values(),key=lambda x:(numbers.get(x[0]['pid'],x[0]['number']),x[0]['pid']))
        out = io.BytesIO()
        out.write(b'\xef\xbb\xbf')
        for row, kind in rows:
            src,_ = self.artifact(cfg, sid, row['pid'], kind)
            if out.tell()+src.stat().st_size > 24*1024*1024:
                raise Error('합본이 24MB를 넘습니다. 회차를 나누어 받으세요.')
            out.write((row['title']+'\n\n').encode('utf-8'))
            out.write(src.read_text(encoding='utf-8-sig').strip().encode('utf-8'))
            out.write(b'\n\n\n')
        out.seek(0)
        title = short(book.get('title') or sid)
        return out, '%s_%d개_회차.txt' % (title,len(rows))

    def plans(self, raw):
        if raw.get('allow') is not True:
            raise Error('이미지로 저장할 수 있는 회차인지 확인해 주세요.')
        sid = series_id(raw['sid'])
        first, last = int(raw['first']), int(raw['last'] or 0)
        self.selection(self.e.cached(sid), first, last)
        return dict(sid=sid, first=first, last=last, ocr=int(raw.get('ocr') is True))

    def save_plan(self, plan):
        with self.e.operation(), self.e.connect() as db:
            db.execute('INSERT OR REPLACE INTO mobile_plans VALUES(:sid,:first,:last,:ocr)', plan)

    def remove_plan(self, sid):
        with self.e.operation(), self.e.connect() as db:
            db.execute('DELETE FROM mobile_plans WHERE sid=?', (sid,))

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

    def capture(self, cli, cfg, catalog, ep):
        from .core import now
        sid, pid = catalog['sid'], ep['pid']
        root = Path(cfg['download_path']).resolve()
        base = inside(root / 'mobile' / str(sid), root)
        base.mkdir(parents=True, exist_ok=True)
        target = inside(base / ('%05d_%s [%s]' % (ep['number'], short(ep['title']), pid)), base)
        if target.exists():
            raise Error('같은 회차 폴더가 이미 있습니다. 기존 파일을 보호하기 위해 중지했습니다.')
        tmp = Path(tempfile.mkdtemp(prefix='.part-', dir=str(base)))
        count, last, total, size = 0, 0, None, 0
        try:
            cookies = [c for c in json.loads(cli.cookie_snapshot()) if c.get('domain','').lstrip('.')
                       in ('kakao.com', 'page.kakao.com', 'bff-page.kakao.com')]
            req = dict(op='capture', sid=sid, pid=pid, cookies=cookies)
            archive = tmp / 'pages.cbz'
            with exchange(self.sock, req) as read, zipfile.ZipFile(archive, 'x', zipfile.ZIP_STORED) as z:
                while True:
                    self.check()
                    header, raw = read()
                    kind = header['kind']
                    if kind == 'cookies':
                        cli.apply_browser_cookies(header['before'], header['after'])
                        continue
                    if kind == 'done':
                        if not count or last != total:
                            raise Error(BAD)
                        break
                    if kind != 'image' or raw[:8] != b'\x89PNG\r\n\x1a\n' or raw[16:24] != struct.pack('>II',1080,1800):
                        raise Error(BAD)
                    current, pages = header['current'], header['total']
                    if (total not in (None, pages) or not last < current <= pages <= 300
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
        self.progress('회차별 열람권 확인 중', sid=sid)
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
        count = 0
        for ep in selected:
            self.check()
            pid = ep['pid']
            existing = self.record(sid, pid)
            if existing and (not plan['ocr'] or existing['ocr_sha']):
                continue
            if count >= cfg['max_per_title']:
                return '이번 실행 한도에 도달했습니다. 같은 범위로 이어받을 수 있습니다.'
            self.progress('화면 준비 중', episode=ep['title'])
            if not existing:
                if ep['access'] not in ('free', 'owned', 'rented'):
                    if alerts and (cli.tickets(sid).get('waitfree') or {}).get('charged_complete') is True:
                        notify(self.e,sid,'charged%d' % pid,'기다무 충전 완료 · 대상 회차를 확인하세요.')
                    return ep['title'] + ' · 열람권 확인 필요. 구매나 대여를 요청하지 않았습니다.'
                self.capture(cli, cfg, catalog, ep)
                self.e.event(sid, '[휴대폰] PNG·CBZ 저장 완료 · ' + ep['title'])
            if plan['ocr']:
                note = self.ocr(cfg, sid, pid)
                self.e.event(sid, '[휴대폰] OCR 완료 · ' + ep['title'] + ' ' + note)
            count += 1
            with self.e.lock:
                self.e.state['completed'] += 1
        if count and alerts:
            notify(self.e,sid,'saved','휴대폰용 파일 저장 완료 %d개' % count)
        return '저장 완료' if count else '이미 저장한 범위입니다.'

    def start(self, cfg, read_cookie=None, plan=None, ocr_only=None):
        from .core import now
        guard = self.e.operation()
        guard.__enter__()

        def work():
            cli = None
            try:
                self.ping()
                if ocr_only:
                    note = self.ocr(cfg, *ocr_only)
                    self.progress('한글 OCR 완료 ' + note, status='done', completed=1)
                else:
                    cli = self.e.client_factory(read_cookie(), stop=self.e.stop_event)
                    msg = self.run(cli, cfg, plan)
                    self.progress(msg, status='done')
                self.e.event(sid, '[휴대폰] ' + self.e.state['message'])
            except Exception as exc:
                if isinstance(exc,AuthError):
                    notify(self.e,0,'login','로그인 또는 접근권을 확인하세요.')
                msg = str(exc) if isinstance(exc, Error) else '처리 실패 · ' + type(exc).__name__
                self.progress(msg, status='stopped' if self.e.stop_event.is_set() else 'error')
                self.e.event(sid, '[휴대폰] ' + msg, 'warning')
            finally:
                try:
                    if cli:
                        cli.close()
                finally:
                    self.progress(self.e.state['message'], finished=now())
                    guard.__exit__(None, None, None)
        try:
            sid = ocr_only[0] if ocr_only else plan['sid']
            self.e.stop_event.clear()
            self.progress('도우미 연결 중', status='running', started=now(), finished='',
                          episode='', completed=0, sid=sid)
            self.e.thread = threading.Thread(target=work, daemon=True, name='mobile-reader')
            self.e.thread.start()
        except Exception:
            guard.__exit__(None,None,None)
            raise
