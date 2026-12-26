"""실제 Chromium·Tesseract 및 가상 뷰어로 진행하는 독립 시험. 네트워크와 계정을 사용하지 않는다."""
import os
from playwright.sync_api import sync_playwright
from worker import capture, recognize, Stop

SAMPLE = """<!doctype html><html lang="ko"><meta charset="utf-8">
<style>body{font-family:"Noto Sans CJK KR",sans-serif;font-size:22px;line-height:1.9;margin:26px}
button{position:fixed;bottom:10px;right:4px}small{position:absolute;bottom:28px}</style>
<div id="txt">인터넷 연결 없이 휴대폰으로 책을 읽습니다.<br>아침이 밝아오자 아이들은 강가로 나갔다.<br>
푸른 하늘 아래에서 산책을 시작했다.<br>가벼운 바람이 불어왔다.</div>
<small id="num">총 2페이지 중에서 1페이지</small>
<button aria-label="다음 페이지"
 onclick="txt.textContent='두 번째 화면입니다. 맑은 날입니다.';num.innerText='총 2페이지 중에서 2페이지'">›</button>
</html>"""


def check():
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH') or None)
        page = browser.new_page(viewport={'width':540,'height':900}, device_scale_factor=2)
        html = SAMPLE
        page.route('**/*', lambda route: route.fulfill(body=html,content_type='text/html; charset=utf-8'))
        results = []
        def emit(kind, raw, **meta):
            assert kind == 'image'
            results.append((meta['current'],raw))

        capture(page, 1, 2, emit)
        assert [x[0] for x in results] == [1,2]
        text = recognize(results[0][1])
        assert '휴대폰' in text.replace(' ',''), text
        print('두 화면 저장, 한글 판독 확인')
        html = SAMPLE.replace('총 2페이지', '총 3페이지').replace('중에서 2페이지','중에서 3페이지')
        results.clear()
        capture(page, 1, 2, emit)
        assert [x[0] for x in results] == [1,3]
        html = SAMPLE.replace('중에서 1페이지', '중에서 2페이지')
        try:
            capture(page, 1, 2, emit)
        except Stop as exc:
            assert str(exc) == 'start'
        else:
            raise AssertionError('중간 쪽 시작 감지 실패')
        browser.close()
        print('두 쪽씩 이동, 첫 쪽 검사 확인')


if __name__ == '__main__':
    check()
