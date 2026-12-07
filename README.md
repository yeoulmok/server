# 여울목 서버 — 계곡 급류 사전경보

계곡 상류의 비와 하류의 수위를 5분마다 받아서 계곡마다 경보 단계를 정하고, 앱에 푸시 알림과 설명을 보내는 서버입니다.
강릉과학산업진흥원 「My AI 랩」 프로젝트 (팀 여울목: 이해원 서버·데이터, 이서연 iOS 앱).

```
상류에 비 → 몇 시간 뒤 계곡 물이 불어남 → 고립·휩쓸림 사고
              ↑ 이 사이에 알리는 게 목표
```

- 앱: [App Store — 여울목: 계곡 홍수 알림](https://apps.apple.com/kr/app/id6835930285)
- 운영 주소: `https://yeoulmok.ihaewon.com/api/...`
- 대상: 계곡 126곳 (수위계가 있는 A 55곳, 비로만 판정하는 B 70곳, 시연용 1곳)

## 구조

```
관측소 (한강홍수통제소·기상청)
   │ 10분 자료
   ▼
collector ──▶ observations ──▶ judge ──▶ valley_status ──▶ api ──▶ iOS 앱
 5분마다         (Postgres)      5분마다     + push_log       FastAPI
                                   │
                                   ├─ APNs 푸시 (단계가 오를 때, 안전 복귀 1회)
                                   └─ Claude API 경보 설명 (주의 이상일 때)
```

| 컨테이너 | 하는 일 | 코드 |
|---|---|---|
| `db` | Postgres 16 | `db/schema.sql`, `db/migrations/` |
| `collector` | 관측소 약 140곳 수집 (동시 8곳, 기상청 2곳씩), 한 바퀴 1분 이내 | `app/collector.py`, `app/kma_aws.py` |
| `judge` | 계곡별 판정, 푸시, AI 설명 | `app/judge.py`, `app/push.py`, `app/explain.py`, `app/estimate.py` |
| `api` | 앱용 REST API, 질문 답변 | `app/main.py`, `app/api_valleys.py`, `app/api_devices.py`, `app/ask.py` |

모두 `python:3.12-slim` 이미지에 코드 폴더를 붙여(`-v ~/yeoulmok:/app`) 실행합니다. 외부 공개는 Cloudflare Tunnel.

## 판정 규칙

| 단계 | 상류 1시간 강수 | 하류 30분 수위 상승 |
|---|---|---|
| 주의 | 15mm | 0.10m |
| 위험 | 25mm | 0.20m |
| 대피 | 40mm | 0.30m |

- 강수·수위 중 하나라도 넘으면 그 단계 (높은 쪽).
- **수위 붙잡기**: 지금 수위 − 최근 24시간 최저 ≥ 0.30m 이면 최소 주의 (비가 그친 뒤 높게 머무는 물).
- **수위계 없는 계곡(B)**: 24시간 강수 ≥ 17mm **그리고** 예측 모델(LightGBM)이 3시간 내 상승 ≥ 0.07m로 추정하면 주의.
- 자료가 30분 넘게 없으면 `unknown`(판정 불가). 예측 모델은 경보를 올리기만 하고 내리지 않습니다.
- 생성형 AI(Claude)는 단계를 정하지 않고 설명만 씁니다. 응답에 넘겨준 사실에 없는 숫자나 다른 단계 이름이 있으면 버리고 정해 둔 문구를 씁니다.
- 계곡별 수위 기준은 `valley_thresholds` (섬강유원지 0.25/0.50/0.75m).
- 수위계 없는 계곡에서 72시간 강수가 비어 예측 모델을 못 돌려도, 24시간 강수를 만들 수 있으면 17mm 규칙만으로 판정합니다.
- 푸시는 단계가 오를 때. 경보 뒤 복귀 알림 없이 1시간 안에 같은 단계 이하로 다시 오르면 보내지 않습니다 (기준선 근처 5분 반복 방지).
- 밤 22~06시: 주의·안전 복귀는 무음, 위험·대피는 소리 + time-sensitive.

## API

| 메서드 | 주소 | 설명 |
|---|---|---|
| GET | `/api/health` | 살아 있는지 |
| GET | `/api/valleys?q&province&city&limit&offset` | 계곡 목록 + 지금 상태 (limit 없으면 전부) |
| GET | `/api/regions` | 도·시군별 계곡 수 |
| GET | `/api/valleys/{id}` | 경보 상세: 관측 근거, 기준값, AI 설명, 행동 요령, 출처 |
| GET | `/api/valleys/{id}/history` | 단계 변화 기록 |
| POST | `/api/valleys/{id}/ask` | "여기 들어가도 돼요?" 질문 답변 (기기당 1시간 10번) |
| POST | `/api/devices` | 기기 등록 (로그인 없음, `device_id` 발급) |
| PATCH | `/api/devices` | APNs 토큰 등 수정 |
| GET | `/api/me/valleys` | 내가 구독한 계곡 |
| PUT / DELETE | `/api/me/subscriptions/{id}` | 구독 / 해제 |

기기 구분은 헤더 `X-Device-Id`. Postman 모음: `docs/postman/`.

## 실행

비밀값은 저장소 밖 `~/secrets/yeoulmok.env`에만 둡니다 (값은 이 저장소에 없음).

```
HRFCO_KEY  KMA_KEY  TOUR_KEY  VWORLD_KEY  SAFEMAP_KEY  ANTHROPIC_API_KEY
POSTGRES_USER  POSTGRES_PASSWORD  POSTGRES_DB
APNS_KEY_ID  APNS_TEAM_ID  APNS_TOPIC  APNS_ENV  APNS_KEY_PATH
```

```bash
# db: postgres:16 컨테이너, 네트워크 yeoulmok-net. 처음 한 번 db/schema.sql → db/migrations/ 순서로 적용

# collector / judge / api 는 같은 모양, 마지막 명령만 다름
docker run -d --name collector --restart unless-stopped --network yeoulmok-net --env-file ~/secrets/yeoulmok.env \
  -e DB_HOST=db -v ~/yeoulmok:/app -w /app python:3.12-slim \
  sh -c "pip install -r requirements.txt && python -m app.collector"
#   judge : ... -v ~/secrets/apns.p8:/run/secrets/apns.p8:ro ... python -m app.judge
#   api   : ... -p 8000:8000 ... uvicorn app.main:app --host 0.0.0.0 --port 8000

docker exec -i db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < db/migrations/<파일>.sql   # 마이그레이션
docker exec collector python -m app.valleys apply     # db/valleys.csv → DB (계곡 추가·관측소 연결)
```

코드 반영: `git pull && docker restart <컨테이너>`. env 파일이나 `-v`를 바꾸면 `docker rm -f` 후 다시 `run`.

## 계곡 고르기

`db/valleys.csv` 한 줄 = 계곡 하나. 후보는 자동으로 찾습니다.

- `python -m app.safemap --merge --all` — 행정안전부 물놀이 관리지역(사고 수·위험구역)에서 강원 전체 후보
- `python -m app.safemap --merge --top` — 강원 밖 시도마다 사고 많은 곳 1곳
- `python -m app.candidates --classify` — A/B 분류: 같은 하천 이름 + 8km 안 수위계면 A. 큰 강 본류 제외

## 검증

| 명령 | 내용 |
|---|---|
| `python -u -m app.backtest` | 2024·2025년 6~9월, 계곡마다 큰비 날 3일을 실제 10분 자료로 다시 판정 |
| `python -m app.stats_report` | 위 결과로 신뢰구간·독립 사건·연도별·미리 알린 시간 |
| `python -u -m app.water_stats` | 계곡별 "비 없을 때 출렁임" vs "큰비 때 오름" → 수위 기준 점검 |
| `python -u -m app.whatif` | 후보 기준으로만 다시 계산 (DB 안 바꿈) |
| `python -m app.replay run 8/22 --quick --speed 30` | 시연 계곡에 실제 큰비 자료 재생 |

**결과 (2026-11-30, 같은 수위계·같은 날은 한 사건, 독립 사건 125번)**

| 판정 방식 | 잡은 비율 (실제로 오른 것 중) | 맞춘 비율 (울린 것 중 진짜) |
|---|---|---|
| 비 + 수위 (A 계곡) | 99.1% (95% 신뢰구간 94.9~99.8) | 89.9% (83.2~94.1) |
| 비 + 예측 모델 (수위계 없이) | 89.8% (82.7~94.2) | 88.2% (80.8~93.0) |
| 비 규칙만 | 87.0% (79.4~92.1) | 88.7% (81.2~93.4) |

- 미리 알린 시간(수위 최고 − 첫 주의): 중앙값 4.8시간, 가운데 절반 2.3~7.5시간.
- 2024년 98.4%, 2025년 100%로 연도별로 비슷함.

## 알려진 한계

- A 계곡 99%에는 수위 규칙이 같은 수위계로 울리고 그 수위계로 채점한 경우가 섞여 있음 → 순환 없는 성능은 수위계를 뺀 약 90%.
- 계곡당 큰비 사건이 1~5번이라 계곡별 기준값을 따로 정하기엔 표본이 적음.
- 대표 계곡 금대리의 수위계(동부교)는 2024·2025년 10분 자료가 없어 일괄 재현에서 빠짐.
- 일부 기상청 지점(339·340·335·332)은 과거 자료가 없어 해당 계곡은 재현에서 판정 불가 (실시간에는 사용).
- 예측 모델은 6~9월 자료로만 학습.
- 운영 중 알림이 맞았는지(실제로 물이 불었는지) 확인할 현장 자료가 없음 → 운영 적중률은 못 잼. 알림 횟수·판정 변화만 셈.
- 관측소 자료가 늦거나 비면 '판정 불가'로만 표시 (예: 2026.12.7 금강 수위계 4곳 동시 결측). 출처 쪽 문제는 서버에서 못 고침.
- 수위계 없는 계곡에서 72시간 강수가 비면 AI 없이 24시간 17mm 규칙만 씀 → 그 동안은 헛경보가 늘 수 있고, 24시간보다 앞서 온 비는 못 봄.
- 반영은 컨테이너 재시작 방식이라 api가 몇 초 끊김.
- 이 서비스는 판단을 돕는 정보이며 공식 재난 경보가 아닙니다. 현장 통제와 공식 안내를 먼저 따라 주세요.

## 자료 출처

한강홍수통제소 수위·강수, 기상청 API허브(AWS 매분자료·초단기예보), 행정안전부 물놀이 관리지역(재난안전데이터 공유플랫폼), 한국관광공사 TourAPI, 브이월드.

## 테스트

```bash
for t in tests/test_*.py; do python $t; done
```
