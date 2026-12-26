"""설치자가 명시적으로 등록한 알림 채널만 사용한다. 작품명·쿠키·본문은 발송하지 않는다."""
import os
import re
import time

import requests


def destinations():
    token = os.environ.get('KND_TELEGRAM_TOKEN','')
    chat = os.environ.get('KND_TELEGRAM_CHAT','')
    if re.fullmatch(r'\d+:[\w-]+',token) and re.fullmatch(r'-?\d+',chat):
        yield ('Telegram','https://api.telegram.org/bot'+token+'/sendMessage',{'chat_id':chat},'text')
    url = os.environ.get('KND_DISCORD_WEBHOOK','')
    if re.fullmatch(r'https://discord\.com/api/webhooks/\d+/[\w.-]+',url):
        yield ('Discord',url,{'allowed_mentions':{'parse':[]}},'content')


def notify(engine, sid, code, message):
    for channel, url, data, field in destinations():
        try:
            key='%s/%d/%s' % (channel,sid,code)
            with engine.connect() as db:
                db.execute('CREATE TABLE IF NOT EXISTS mobile_alerts (id TEXT PRIMARY KEY, sent INTEGER)')
                last=db.execute('SELECT sent FROM mobile_alerts WHERE id=?',(key,)).fetchone()
                if last and last[0] > time.time()-43200:
                    continue
            data[field]='카카오소설 · '+message + (' (작품 %s)' % sid if sid else '')
            result = requests.post(url, json=data, allow_redirects=False, timeout=(3,5))
            if not 200 <= result.status_code < 300:
                raise ValueError()
            with engine.connect() as db:
                db.execute('DELETE FROM mobile_alerts WHERE sent<?',(time.time()-86400,))
                db.execute('INSERT OR REPLACE INTO mobile_alerts VALUES(?,?)',(key,int(time.time())))
        except Exception:
            engine.event(sid or None,'[휴대폰] '+channel+' 알림 전송 실패 · 연결과 설정을 확인하세요.','warning')
