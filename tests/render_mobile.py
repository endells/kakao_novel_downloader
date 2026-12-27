"""테스트용 HTML만 만든다. 사용자의 FF 설정이나 저장된 데이터는 읽지 않는다."""
import sys
from pathlib import Path
from jinja2 import ChoiceLoader, DictLoader, FileSystemLoader, Environment

if __name__ == '__main__':
    base = '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">{% block content %}{% endblock %}'
    env = Environment(loader=ChoiceLoader([DictLoader({'base.html':base}),
        FileSystemLoader(str(Path(__file__).parents[1]/'templates'))]),autoescape=True)
    print(env.get_template('kakao_novel_downloader_basic.html').render(
        page=sys.argv[1] if len(sys.argv)>1 else 'mobile',package_name='kakao_novel_downloader',csrf='fixture',cookie_saved=True,socket_dir='temp'))
