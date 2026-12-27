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


def check_ui(browser, png):
    import json
    from pathlib import Path
    from urllib.parse import parse_qs
    eps=[dict(pid=200+i,title='시즌5 '+str(326+i)+'화 테스트',number=1435+i,access='rented') for i in range(3)]
    book=dict(sid=101,title='긴 제목을 가진 시험 작품',episodes=eps)
    row=dict(sid=101,pid=201,series=book['title'],number=1436,title=eps[1]['title'],screens=2,
             saved='2026-12-27T00:00:00+09:00',ocr_saved='ok')
    item=dict(sid=101,title=book['title'],first=201,last=202,enabled=1,waitfree=1,ocr=1,total=2,
              saved=0,converted=0,start=eps[1],end=eps[2],upcoming=eps[1],recent=None,
              level='warning',message='시즌5 327화 · 회차 ID 201 · 마지막 확인 3/4쪽 · 임시 2장')
    pages={key:Path('/app/'+key+'.html') for key in ('mobile','works')}
    if not all(path.is_file() for path in pages.values()):
        return
    p=browser.new_page(viewport={'width':390,'height':844},is_mobile=True,has_touch=True,color_scheme='dark')
    p.set_default_timeout(6000)
    failures,actions,previews,plans=[],[],[],[]
    p.on('pageerror',lambda e:failures.append(str(e)))
    p.on('dialog',lambda d:d.accept())

    def serve(route):
        if route.request.method=='GET':
            key='mobile' if '/mobile' in route.request.url else 'works'
            return route.fulfill(body=pages[key].read_text(),content_type='text/html; charset=utf-8')
        args=parse_qs(route.request.post_data)
        cmd=args['command'][0]
        actions.append(cmd)
        data={'ret':'success','msg':'확인 완료'}
        if cmd=='mobile_shelf':
            data.update(images=[row,dict(row,sid=102,series='다른 작품')])
        elif cmd=='image_preview':
            previews.append([args['arg'+str(i)][0] for i in (1,2,3)])
            return route.fulfill(body=png,content_type='image/png')
        elif cmd=='image_status':
            data.update(items=[item],state=dict(active=False),legacy=[],interval=30,scheduled=True)
        elif cmd=='work_images':
            data.update(**book)
        elif cmd=='mobile_plan':
            plan=json.loads(args['arg1'][0])
            plans.append(plan)
            item.update(plan)
        elif cmd=='mobile_ping':
            data.update(msg='도우미 v0.4.0 연결됨')
        elif cmd=='mobile_catalog':
            data.update(data=dict(book,selected_pid=201))
        elif cmd not in ('visit','image_run'):
            failures.append(cmd)
        route.fulfill(content_type='application/json',body=json.dumps(data))

    def btn(label):
        return p.get_by_role('button',name=label,exact=True)

    def fits():
        assert p.evaluate('document.documentElement.scrollWidth<=innerWidth'),p.locator('body').inner_text()
        assert not failures,failures
        assert all(t not in p.locator('body').inner_text() for t in ('합본','TXT 받기','EPUB','TXT 범위 변경'))

    p.route('**/*',serve)
    p.goto('https://ff.test/basic/mobile?sid=101')
    btn('미리보기').wait_for()
    assert p.locator('#mb-count').inner_text()=='1회차'
    btn('미리보기').click()
    p.wait_for_function('document.querySelector("#mb-list img")?.naturalWidth===1080')
    btn('마지막 화면').click()
    btn('첫 화면').wait_for()
    assert previews==[['101','201','1'],['101','201','2']],previews
    fits()
    btn('닫기').click()
    p.locator('#mb-search').fill('다른 작품')
    assert not p.locator('#mb-list article').count()
    p.goto('https://ff.test/basic/works')
    btn('다시 시도').wait_for()
    btn('도우미 v0.4.0 연결됨').wait_for()
    assert '임시 2장' in p.locator('#im-list').inner_text()
    fits()
    btn('다시 시도').click()
    p.wait_for_function('!document.querySelector("#im-list button").disabled')
    assert 'image_run' in actions and not plans
    btn('설정').click()
    btn('최신 회차까지').wait_for()
    assert btn('직접 선택').get_attribute('aria-pressed')=='true'
    btn('최신 회차까지').click()
    p.locator('#im-allow').check()
    fits()
    btn('설정 저장').click()
    p.locator('#im-list').get_by_text('1436번 → 최신 회차까지').wait_for()
    assert plans==[dict(sid=101,first=201,last=0,ocr=True,enabled=True,waitfree=True,allow=True)],plans
    btn('＋ 작품 추가').click()
    p.locator('#im-url').fill('201')
    btn('조회').click()
    btn('한 회차').wait_for()
    assert btn('한 회차').get_attribute('aria-pressed')=='true'
    btn('시작 회차 선택').click()
    p.locator('#im-search').fill('328화')
    p.locator('#im-options .kn-choice').click()
    assert '328화' in p.locator('#im-first').inner_text()
    assert '1회차 선택' in p.locator('#im-summary').inner_text()
    fits()
    p.close()
    print('휴대폰 390px · 이미지 보관함 첫/끝 미리보기, 오류 재시도, 최신 회차 설정, 회차 검색 확인')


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
        # 마지막 본문을 넘겨도 쪽수가 그대로인 짝수 분량 두 쪽 보기.
        html = SAMPLE.replace('총 2페이지', '총 4페이지').replace('중에서 2페이지','중에서 3페이지')
        html = html.replace('onclick="txt.textContent=',"""onclick="if(this.dataset.turned){
          this.disabled=true;const home=document.createElement('button');home.textContent='작품홈 가기';
          document.body.append(home);return;}this.dataset.turned='1';txt.textContent=""")
        results.clear()
        assert capture(page,1,2,emit) is True
        assert [x[0] for x in results] == [1,3]
        sample_png=results[0][1]
        html=html.replace('총 4페이지','총 6페이지')
        results.clear()
        try:
            capture(page,1,2,emit)
        except Stop as exc:
            assert str(exc)=='early_end' and exc.details['current']==3,(str(exc),exc.details)
        else:
            raise AssertionError('끝나기 전 안내 화면을 완료로 오인')
        print('마지막 두 쪽을 한 번만 저장하고, 이른 종료 화면은 거부함')
        # 카카오 뷰어와 같은 버튼명으로 이어보기와 두 쪽 보기의 시작을 재현한다.
        resumed = SAMPLE.replace('중에서 1페이지', '중에서 2페이지')
        back = """<button style="left:8px;right:auto" aria-label="처음으로"
          onclick="num.innerText='총 2페이지 중에서 1페이지'">처음으로</button>"""
        html = resumed + back
        progress=[]
        results.clear()
        capture(page, 1, 2, emit, lambda n,t:progress.append((n,t)))
        assert progress == [(2,2),(1,2)] and [x[0] for x in results] == [1,2]
        html = SAMPLE.replace('총 2페이지', '총 3페이지').replace('중에서 2페이지','중에서 3페이지')
        html = html.replace('중에서 1페이지','중에서 3페이지') + """
          <button style="left:8px;right:auto" aria-label="이전 페이지"
          onclick="num.innerText='총 3페이지 중에서 '+(--pos)+'페이지'">이전</button>
          <script>let pos=3</script>"""
        progress.clear()
        results.clear()
        capture(page, 1, 2, emit, lambda n,t:progress.append(n))
        assert progress == [3,2,1] and [x[0] for x in results] == [1,3]
        print('이어보기에서 처음으로 이동, 이전 페이지로 한 쪽씩 복귀, 1쪽부터 저장 확인')
        for html,reason in [
            (resumed, 'rewind'),
            (resumed + back.replace('총 2페이지','총 3페이지'), 'counter'),
            (resumed + back.replace('num.innerText=',"location.href='/content/1/viewer/3/';num.innerText="), 'redirect'),
            (resumed + '<div role="dialog">대여 확인</div>', 'dialog'),
            (resumed + back.replace('처음으로','이전 회차'), 'rewind'),
        ]:
            results.clear()
            try:
                capture(page, 1, 2, emit)
            except Stop as exc:
                assert str(exc) == reason, (str(exc),reason)
            else:
                raise AssertionError('복귀 실패 감지 누락 '+reason)
            assert not results
        print('첫 쪽 미확인·쪽수 변경·회차 변경·대화 상자에서 저장 중단 확인')
        check_ui(browser,sample_png)
        browser.close()
        print('두 쪽씩 이동, 첫 쪽 검사 확인')


if __name__ == '__main__':
    check()
