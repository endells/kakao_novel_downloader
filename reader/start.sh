#!/bin/sh
# NAS 호스트에서 실행. FF의 실제 소켓 폴더 소유자를 사용한다.
set -eu
if [ "$#" -ne 1 ] || [ ! -d "$1" ] || [ "$(basename "$1")" != kakao_mobile ]; then
    echo '사용법: sh reader/start.sh /NAS의/FF데이터/db/kakao_mobile' >&2
    echo '먼저 플러그인을 설치하고 FF를 재시작한 다음 폴더를 확인하세요.' >&2
    exit 2
fi
SOCKET_DIR=$(CDPATH='' cd "$1" && pwd -P)
FF_UID=$(stat -c %u "$SOCKET_DIR")
FF_GID=$(stat -c %g "$SOCKET_DIR")
export SOCKET_DIR FF_UID FF_GID
cd "$(dirname "$0")"
if docker compose version >/dev/null 2>&1; then
    set -- docker compose
elif command -v docker-compose >/dev/null 2>&1; then
    set -- docker-compose
else
    echo 'Docker Compose를 찾을 수 없습니다.' >&2
    exit 1
fi
echo "연결 폴더 $SOCKET_DIR, 도우미 계정 $FF_UID:$FF_GID"
"$@" -p kakao-mobile -f compose.yaml up -d --build
"$@" -p kakao-mobile -f compose.yaml ps
