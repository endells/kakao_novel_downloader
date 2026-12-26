"""사용자 NAS의 로컬 소켓에서만 실행하는 화면 저장 도우미."""
import hashlib
import io
import json
import os
import re
import socketserver
import stat
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image, ImageOps, ImageStat
from playwright.sync_api import sync_playwright, TimeoutError as BrowserTimeout

COUNT = re.compile(r'총\s*([\d,]+)\s*페이지\s*중(?:에서)?\s*([\d,]+)\s*페이지')
LIMIT = 300
MAX_BYTES = 160 * 1024 * 1024
ALLOWED = {'kakao.com', 'page.kakao.com', 'bff-page.kakao.com'}


class Stop(Exception):
    """공개 가능한 오류 코드만 전송."""


def export_cookie(c):
    # 브라우저 세션에 필요한 도메인으로 한정하고 세션 쿠키의 만료일은 설정하지 않는다.
    domain = c['domain'].lstrip('.').lower()
    if domain not in ALLOWED:
        return None
    rest = c.get('rest', {})
    row = dict(name=c['name'], value=c['value'], path=c['path'],
               domain=domain if c.get('hostOnly') else '.' + domain,
               secure=c.get('secure', True), httpOnly='HttpOnly' in rest)
    if c.get('expires') is not None:
        if c['expires'] <= time.time():
            return None
        row['expires'] = c['expires']
    same = str(rest.get('SameSite', '')).capitalize()
    if same in ('Strict', 'Lax', 'None') and (same != 'None' or row['secure']):
        row['sameSite'] = same
    return row


def position(page, path):
    url = urlsplit(page.url)
    if url.scheme != 'https' or url.netloc != 'page.kakao.com' or url.path.rstrip('/') != path:
        raise Stop('redirect')
    if page.get_by_role('dialog').count() or page.get_by_role('alertdialog').count():
        raise Stop('dialog')
    counts = page.get_by_text(COUNT).all_text_contents()
    hits = {tuple(int(x.replace(',', '')) for x in m.groups())
            for value in counts for m in COUNT.finditer(value)}
    if len(hits) == 1:
        total, current = hits.pop()
        if 1 <= current <= total <= LIMIT:
            return current, total
    return None


def wait_position(page, path, previous):
    deadline = time.monotonic() + (18 if previous is None else 7)
    while time.monotonic() < deadline:
        pos = position(page, path)
        if pos and pos != previous:
            page.wait_for_timeout(350)
            if position(page, path) == pos:
                return pos
        page.wait_for_timeout(180)
    raise Stop('counter')


def grab(page, path, pos):
    # 메뉴를 숨기거나 페이지 내용을 변경하지 않는다. 글꼴과 전환이 안정된 뒤 저장한다.
    page.mouse.move(1, 1)
    page.evaluate("() => document.fonts.ready.then(() => true)")
    last = None
    for _ in range(8):
        page.wait_for_timeout(260)
        if position(page, path) != pos:
            raise Stop('counter')
        raw = page.screenshot(type='png', timeout=8000)
        with Image.open(io.BytesIO(raw)) as im:
            w, h = im.size
            inner = im.crop((w//22, h//40, 21*w//22, 9*h//10)).convert('L')
            low, high = inner.getextrema()
            if high-low < 18:
                last = None
                continue
            stamp = hashlib.sha256(inner.tobytes()).digest()
        if stamp == last:
            return raw, stamp
        last = stamp
    raise Stop('empty')


def capture(page, sid, pid, emit):
    path = '/content/%d/viewer/%d' % (sid, pid)
    response = page.goto('https://page.kakao.com' + path + '/', wait_until='domcontentloaded', timeout=30000)
    if not response or not response.ok:
        raise Stop('access')
    pos = wait_position(page, path, None)
    if pos[0] != 1:
        raise Stop('start')
    seen, size, stride = set(), 0, None
    for _ in range(LIMIT):
        current, total = pos
        png, stamp = grab(page, path, pos)
        if stamp in seen:
            raise Stop('duplicate')
        seen.add(stamp)
        size += len(png)
        if size > MAX_BYTES or len(png) > 10 * 1024 * 1024:
            raise Stop('large')
        emit('image', png, current=current, total=total)
        if current == total:
            break
        button = page.get_by_role('button', name='다음 페이지', exact=True)
        if button.count() != 1 or not button.is_enabled():
            raise Stop('next')
        button.click(timeout=5000)
        pos = wait_position(page, path, pos)
        step = pos[0] - current
        stride = stride or step
        if pos[1] != total or step not in (1, 2) or step != min(stride, total-current):
            raise Stop('counter')
    else:
        raise Stop('large')


def run(req, emit):
    sid, pid = req['sid'], req['pid']
    if any(type(i) is not int or not 0 < i < 10**15 for i in (sid, pid)):
        raise Stop('invalid')
    cookies = [item for c in req['cookies'] if (item := export_cookie(c))]
    if not any(c['name'] == '_kau' for c in cookies):
        raise Stop('login')
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH') or None,
                                     headless=True, timeout=25000)
        try:
            ctx = browser.new_context(viewport={'width': 540, 'height': 900}, device_scale_factor=2,
                                      locale='ko-KR', timezone_id='Asia/Seoul', accept_downloads=False)
            ctx.add_cookies(cookies)
            before = ctx.cookies()
            page = ctx.new_page()
            page.set_default_timeout(7000)
            try:
                capture(page, sid, pid, emit)
            finally:
                # 네트워크 응답으로 바뀐 쿠키만 돌려준다. 사용자의 수동 입력값은 FF에서 보호한다.
                after = [c for c in ctx.cookies() if c['domain'].lstrip('.') in ALLOWED]
                if after != before:
                    emit('cookies', before=before, after=after)
        finally:
            browser.close()


def recognize(png, language='kor+eng'):
    # 자격 증명이나 통신이 필요 없는 로컬 OCR. 원본 이미지와 판독 결과는 분리한다.
    with Image.open(io.BytesIO(png)) as source:
        if source.format != 'PNG' or source.size != (1080, 1800):
            raise Stop('invalid')
        gray = source.convert('L')
    if ImageStat.Stat(gray).median[0] < 125:
        gray = ImageOps.invert(gray)
    gray = ImageOps.autocontrast(gray)
    data = io.BytesIO()
    gray.save(data, format='PNG')
    try:
        result = subprocess.run(['tesseract', 'stdin', 'stdout', '-l', language, '--psm', '6'],
                                input=data.getvalue(), capture_output=True, check=True, timeout=55)
    except (OSError, subprocess.SubprocessError):
        raise Stop('ocr') from None
    lines = result.stdout.decode('utf-8').splitlines()
    return '\n'.join(line.rstrip() for line in lines if not COUNT.fullmatch(line.strip())).strip()


class Handler(socketserver.StreamRequestHandler):
    timeout = 90

    def emit(self, kind, blob=b'', **data):
        self.wfile.write(json.dumps(dict(kind=kind, size=len(blob), **data)).encode() + b'\n')
        if blob:
            self.wfile.write(blob)

    def handle(self):
        try:
            req = json.loads(self.rfile.readline(512001))
            if req.get('op') == 'ping':
                self.emit('ready')
                return
            if req.get('op') == 'ocr':
                size = int(req['size'])
                if not 0 < size <= 10 * 1024 * 1024:
                    raise Stop('invalid')
                self.emit('text', recognize(self.rfile.read(size)).encode('utf-8'))
                return
            if req.get('op') != 'capture':
                raise Stop('invalid')
            run(req, self.emit)
            self.emit('done')
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Stop as exc:
            self.emit('error', code=str(exc))
        except BrowserTimeout:
            self.emit('error', code='timeout')
        except Exception:
            self.emit('error', code='worker')


class Server(socketserver.UnixStreamServer):
    def handle_error(self, request, client_address):
        pass  # 외부 예외와 브라우저 정보가 로그에 기록되지 않게 한다.


if __name__ == '__main__':
    os.umask(0o077)
    path = Path(os.getenv('READER_SOCKET', '/run/reader/reader.sock'))
    if path.exists():
        if not stat.S_ISSOCK(path.lstat().st_mode):
            raise SystemExit('소켓 경로에 다른 파일이 있습니다.')
        path.unlink()
    with Server(str(path), Handler) as server:
        print('휴대폰 저장 도우미 준비 완료', flush=True)
        server.serve_forever()
