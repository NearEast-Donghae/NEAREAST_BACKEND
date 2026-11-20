# NEAREAST 출사 여행 API

동해 감성 출사 HTML 시나리오용 독립 백엔드. 기존 FastAPI 초기 커밋 `0ff20e7`의 모듈 구조에서 출발했다. 기존 NearEast_Backend 저장소와 DB는 수정하지 않는다.

GitHub 저장소는 `NearEast-Donghae/NEAREAST_BACKEND`다. 최초 개발 컴퓨터의 로컬 폴더명은 `NEAREAST_BACK`이며, 기존 철도 서비스 저장소 `NearEast-Donghae/NEAREAST_BACK`과는 별개다. 이 저장소를 새로 clone하면 기본 폴더명은 `NEAREAST_BACKEND`가 된다.

## 로컬 실행

`.env.example`을 `.env`로 복사하고 `NEAREAST_DB_PASSWORD`를 설정한다. 개발 검증용 로컬 `.env`는 이미 생성해 두었지만 Git에는 포함하지 않는다.

```bash
docker compose up --build -d
docker compose exec backend python scripts/seed_data.py
```

첫 명령이 DB 대기와 Alembic upgrade head를 수행한다. 두 번째 명령은 사진 메타데이터·장소·태그 및 동봉 이미지를 적재한다. 재실행 가능하다.

- Swagger: http://localhost:8020/docs
- API: http://localhost:8020/api/v1
- 상태: http://localhost:8020/health/ready
- 로컬 PostgreSQL: localhost:55440
- Compose 프로젝트: neareast-photo-mvp, 볼륨도 기존 서비스와 분리됨

포트 변경은 `.env`의 NEAREAST_HTTP_PORT/NEAREAST_DB_PORT. 이 폴더에서 명령을 실행한다. 기존 프로젝트명 옵션을 붙이지 않는다.

### 경로(TMAP) 사용법

거리·시간은 TMAP 응답에서만 가져온다. 키는 환경변수 `NEAREAST_TMAP_API_KEY`(또는 `NEAREAST_TMAP_APP_KEY`)로만 받고, 백엔드에서만 호출한다.

```bash
# 담은 장소를 순서대로 잇는 경로 (로그인 필요)
curl -X POST localhost:8020/api/v1/routes -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"placeIds":["a","b","c"],"mode":"walk","optimize":false}'
```

- `mode`는 `walk`(기본)·`car`·`public_transit`이다. 자차는 모든 구간을 자차 경로로 조회한다. 대중교통은 버스를 기다릴 거리가 아닌 직선 700m 이하 구간만 도보 경로를 쓴다. 구간마다 실제 쓴 수단을 `mode`로 돌려준다. 대중교통 구간은 `segments`에 도보·버스·열차 구간이 순서대로 들어간다.
- 대중교통은 시각에 따라 답이 달라 `departureAt`(없으면 지금)을 받는다. `NEAREAST_TMAP_TRANSIT_API_KEY`가 따로 필요하다.
- 자전거 경로는 TMAP에 API가 없어 지원하지 않는다.
- 구간마다 `source`가 `tmap`(실제 경로) 또는 `straight_line`(직선거리, 경로 아님)이다. 직선 구간은 시간을 주지 않고, 하나라도 섞이면 `totalDurationSeconds`는 `null`이다.
- 도보(`walk`)에서 직선거리 2km를 넘는 구간은 TMAP을 부르지 않고 `travelHint: "drive"`로만 표시한다.
- 키 오류·한도 초과·경로 없음이면 그 구간만 직선거리로 주고 `fallbackReason`에 코드를 남긴다. 키는 로그에 남기지 않는다.
- `optimize: true`는 첫 장소를 고정하고 나머지 순서를 다시 정한다. 순서 비교에는 TMAP을 호출하지 않고, 이미 저장된 경로 시간과 직선거리만 쓴다. 호출은 정해진 순서의 구간 수만큼만 한다.
- 도보 경로는 `route_cache`에 저장해 같은 구간을 다시 호출하지 않는다. 장소 좌표가 바뀌면 새로 조회한다.

데모 전에 사진이 연결된 장소와 역 사이의 도보 구간을 미리 저장해 둔다.

```bash
docker compose exec backend python scripts/warm_routes.py --dry-run   # 호출 수만 확인
docker compose exec backend python scripts/warm_routes.py             # 실제 저장
docker compose exec backend python scripts/warm_routes.py --limit 200 # 하루 한도에 맞춰 나눠 실행
```

결과의 `suspicious`는 도보 거리가 직선거리의 3배를 넘는 구간으로, 대개 장소 좌표가 잘못 찍힌 곳이다.

Neary 일정의 이동 방법은 자차(`car`)·대중교통(`public_transit`)·도보(`walk`)다. 자차 일정은 모든 구간이 자차다. 대중교통 일정은 직선거리 700m 이하 구간만 도보로 먼저 조회하고, 걷기 한도를 넘으면 대중교통으로 다시 조회한다. 방문 순서 후보는 직선거리로만 순위를 매기고, 하루에 맞는 첫 순서가 나오면 다른 순서는 조회하지 않는다.

- **방문 순서**: 일출·일몰처럼 시간대가 정해진 장소가 없으면 지나쳤다 되돌아오지 않는 가장 짧은 순서를 쓴다. 그런 장소가 있으면 모델이 빛에 맞춰 고른 순서를 쓰되, 최단 순서보다 25% 넘게 돌아가면 최단 순서를 먼저 시도한다.
- **식사 시간**: 장소 사이를 이동하는 시점이 점심(11:30~13:30)이나 저녁(17:30~19:30)에 걸리면 그 자리에서 60분을 비워 둔다(`days[].breaks`). 식당은 정하지 않는다. 출발 후 90분 안에는 넣지 않고, 식사 시간을 넣어 하루에 안 맞으면 빼고 `mealBreaksOmitted: true`로 알린다. 도보 일정은 한 구간 걷기 한도가 30·60·90분(걷기 선호 낮음·보통·높음)이다.

### Neary 대화 에이전트

대화는 `POST /conversations/{id}/turns`로 보내고 `GET /conversations/{id}/turns/{turnId}`로 답을 받는다. 모델은 도구 8개(사진·스팟 검색, 장소 설명, 닮은 사진, 담기, 경로 미리보기, 일정 생성·수정) 중에서 고르기만 하고, 장소·거리·시간은 도구 결과에서만 나온다. 응답 형식, 카드, 오류, 설정은 [Neary 대화 에이전트](docs/agent.md)에 있다.

```bash
docker compose exec backend python scripts/embed_photos.py # 사진 임베딩 생성 (뜻으로 찾는 검색용, 바뀐 사진만)
docker compose exec backend python scripts/eval_agent.py   # 실제 모델로 도구 선택 정확도 측정
```

### 사진 장면 분석 (검토 후 반영)

공개 사진을 비전 모델로 보고 설명·시간대·계절·날씨·요소·분위기를 뽑는다. 결과는 검토 시트(`data/photos/ai_tags_review.csv`)로만 나가고, DB에는 사람이 `accepted`에 표시한 줄만 들어간다.

```bash
docker compose exec backend python scripts/analyze_photos.py --limit 30   # 먼저 30장
docker compose exec backend python scripts/analyze_photos.py              # 나머지 전부
# data/photos/ai_tags_review.csv를 열어 accepted 열에 y(반영) 또는 n(거절)을 적는다
docker compose exec backend python scripts/apply_ai_tags.py --dry-run     # 건수와 오류만 확인
docker compose exec backend python scripts/apply_ai_tags.py               # 반영하고 승인율 출력
```

- 모델에는 EXIF를 지운 768px 사본만 `detail: "low"`로 보낸다. 제목·장소·촬영 정보는 보내지 않는다.
- 시간대는 `새벽·아침·낮·골든아워·블루아워·밤·불명`, 계절은 `봄·여름·가을·겨울·불명`, 날씨는 `맑음·구름·흐림·비·눈·안개·불명`으로 고정이고 각각 confidence가 붙는다.
- EXIF 촬영 시각이 있는 사진은 그 시각의 해 높이로 계산한 시간대와 촬영 월의 계절을 쓴다(`timeOfDaySource`, `seasonSource`가 `exif`). 모델 답은 `aiTimeOfDay`, `aiSeason` 열에 따로 남는다. 촬영 월만 기록된 사진은 계절만 기록값을 쓴다(`recorded_date`).
- 이미 시트에 있는 사진은 다시 분석하지 않으므로 표시해 둔 줄이 유지된다. 다시 분석하려면 `--force`.
- 시트의 값은 검토하면서 고쳐도 된다. 목록에 없는 값이 있는 줄은 반영하지 않고 오류로 알려 준다.
- 반영하면 `photos.aiMetadata.scene`에 저장하고, 기존 태그에 대응하는 값만 `photo_tags`에 추가한다(provenance `ai_scene_reviewed`). 이미 있는 태그는 바꾸지 않는다.

## 구성

```text
src/neareast_api/
  api/                  REST 라우팅·응답 계약·상태 확인
  core/                 설정·인증·DB 연결·로컬/S3 저장소
  db/                   SQLAlchemy 모델·공개 seed importer
  modules/
    auth/               가입·로그인·프로필
    catalog/            장소·사진·출처·행사
    preferences/        온보딩·태그 취향·사진 추천
    library/            좋아요·사진/장소 보관함
    conversations/      대화 세션·메시지·출처·최근 맥락
    plans/              여행별 조건·일정 저장·교통 어댑터 계약
    enrichment/         결측 사진 메타데이터 분석·검토
    planning/           LLM 출사 일정·빛 계산·TMAP 경로·자연어 수정
    agent/              AI 에이전트 연결 계약
  worker.py             PostgreSQL 작업 큐 처리
alembic/                초기 22개 + AI 작업 관련 3개 테이블
seeds/                  사진 카탈로그 seed·관리 이미지·출처 및 보강 근거
scripts/                적재·OpenAPI 내보내기
tests/                 시나리오·권한·seed·S3 계약 테스트
deploy/                AWS ECS/IAM 템플릿·RDS CA 이미지
```

## 구현 범위

계정과 개인 데이터 분리, 사진 업로드/공개/좋아요/저장, 다중 태그, 온보딩 기반 추천, 장소 지도 범위 조회, 전시회 필터, 세션별 대화 저장, 여행 계획 CRUD가 동작한다. 사진에 나온 장소와 카메라 좌표는 별도 필드/관계다. 이동수단은 여행마다 대중교통/자차/미선택으로 저장한다.

사진 결측 정보 Vision 분석, LLM 출사 계획 제안·자연어 수정, 천문 시간대 계산, TMAP 차량/대중교통 경로 조회, 일정 검증·확정 저장을 구현했다. API와 워커는 별도 컨테이너다. 설정과 단계별 계약은 [AI 파이프라인](docs/ai-pipelines.md)을 따른다. 원본 GPS·촬영 시각은 AI가 덮어쓰지 않으며 추정 정보는 별도 저장·검토한다.

일반 대화용 TravelAgent는 아직 미연결이라 `/conversations/{id}/responses`는 503을 반환한다. 자연어 계획은 `/plan-proposals` 및 `/plans/{id}/revision-proposals`를 사용한다. 행사·날씨 수집, 정확한 열차 승차 시각 검증, 일반 정보 대화와 계획을 통합하는 에이전트 연결은 미구현이다. AI 일정도 모든 조건을 검증한 상태가 아닌 partial로 표시한다.

AWS는 ECS/Fargate + RDS PostgreSQL + 비공개 S3를 고려했다. 로컬 파일/S3 어댑터와 IAM role 기반 SDK, RDS TLS 옵션을 제공한다. 실제 AWS 배포는 수행하지 않았다.

## 문서

- [DB 설계](docs/schema.md)
- [메타데이터·출사 계획 파이프라인](docs/ai-pipelines.md)
- [화면별 API·연동 규칙](docs/api.md)
- [Neary 대화 에이전트](docs/agent.md)
- [AWS 배포 설계](docs/aws.md)
- [seed 출처·결측치](seeds/README.md)
- [데이터 집계](seeds/manifest.json)
- [OpenAPI 계약](docs/openapi.json)

## 개발·검증

Python 3.12 환경에서:

```bash
python -m venv .venv
# 운영체제에 맞게 .venv 활성화
python -m pip install -c requirements.lock -e ".[dev]"
python -m pytest -q
python -m ruff check src scripts tests
python scripts/export_openapi.py
```

```bash
docker compose exec backend alembic check
docker compose exec backend python scripts/seed_data.py --dry-run
```

API 런타임은 파일 검색·대량 임베딩·크롤링을 수행하지 않는다. 정적 데이터는 seed → PostgreSQL, 사용자 상태는 PostgreSQL, 사진 파일은 로컬 볼륨 또는 S3에 저장한다.
