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
