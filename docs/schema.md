# 출사 MVP 데이터 모델

FastAPI 초기 커밋 `0ff20e7`의 `api / core / db / modules`, Alembic, Docker 구조에서 출발했다. 기존 작업 트리나 Git 이력·사용자 DB는 복사하지 않았다.

## 설계 기준

감성 출사가 공통 목적이고 철도는 여러 소재 중 하나다. 태그 차원은 소재(subject), 분위기(mood), 구도(composition), 시간(time), 계절(season)이다. 사진이나 장소 하나에 여러 태그를 붙일 수 있다.

온보딩은 추천 초기값이다. `user_preferences.origin`으로 onboarding / explicit / behavior를 분리한다. 현재 구현은 onboarding과 explicit 가중치를 사용하고, 같은 태그는 explicit가 우선한다. 좋아요·저장은 별도 사실 기록이다. 향후 행동 가중치 작업이 이 기록을 읽을 수 있지만 지금 자동 학습된다고 주장하지 않는다.

여행 조건은 사용자 고정 속성이 아니라 대화·계획에 저장된다. 대중교통(public_transit), 자차(car), 미선택(null)을 지원한다. 현재 요청 → 대화 조건 → 저장 취향 순서로 적용하도록 인터페이스를 분리했다. 저장 API는 미선택 초안을 허용하고 실제 경로 생성기는 출발·도착 시각/장소와 이동수단을 먼저 확정해야 한다.

## 테이블 22개

| 영역 | 테이블 | 역할 |
|---|---|---|
| 계정 | users, auth_sessions | 이메일/닉네임, Argon2id 비밀번호, 해시된 만료형 세션 토큰 |
| 분류·근거 | tags, sources | 다차원 키워드, 원본 URL·라이선스·갱신일·메타데이터 |
| 장소 | places, place_tags, place_sources | 관광지·역·가게 등, 장소 좌표와 근거 |
| 사진 | photos, photo_tags, photo_places | 이미지 저장 키·촬영 메타데이터·피사체 관계 |
| 취향 | user_preferences, onboarding_selections | 초기 선택과 명시적 취향을 분리 |
| 개인 기록 | photo_likes, photo_saves, place_saves | 사용자+대상 복합 PK로 중복 방지 |
| 대화 | conversations, messages | 세션별 메시지·사진 첨부·출처·요청 멱등키 |
| 여행 | travel_plans, plan_stops, plan_legs | 일정/방문장소/구간별 교통·geometry·검증 근거 |
| 시의성 | events | 행사 회차 기간·취소 상태·확인일·유효기간 |
| 데이터 배포 | seed_releases | 공개 seed 버전·체크섬·적재 기록 |

```mermaid
erDiagram
    users ||--o{ auth_sessions : authenticates
    users ||--o{ user_preferences : prefers
    tags ||--o{ user_preferences : classifies
    users ||--o{ onboarding_selections : chooses
    photos ||--o{ onboarding_selections : initializes
    sources ||--o{ photos : attributes
    sources ||--o{ place_sources : supports
    places ||--o{ place_sources : cites
    photos ||--o{ photo_tags : classified
    tags ||--o{ photo_tags : describes
    places ||--o{ place_tags : classified
    tags ||--o{ place_tags : describes
    photos ||--o{ photo_places : depicts
    places ||--o{ photo_places : relates
    users ||--o{ photo_likes : likes
    photos ||--o{ photo_likes : receives
    users ||--o{ photo_saves : saves
    photos ||--o{ photo_saves : saved
    users ||--o{ place_saves : saves
    places ||--o{ place_saves : saved
    users ||--o{ conversations : owns
    conversations ||--o{ messages : contains
    users ||--o{ travel_plans : owns
    conversations |o--o{ travel_plans : originates
    travel_plans ||--o{ plan_stops : visits
    travel_plans ||--o{ plan_legs : connects
    places ||--o{ plan_stops : snapshots
    places |o--o{ events : hosts
```

## 사진 메타데이터

- `imageUrl`은 안정적인 API 주소 또는 기존 원본 주소다. 사용자 사진과 동봉 사진은 바이너리를 DB에 넣지 않고 로컬/S3 `storageKey`로 관리한다. `contentHash`, 파일 크기, MIME, 너비/높이를 저장할 수 있다.
- `photographer`, `licenseName`, `licenseUrl`, `attribution`, `sourceId`로 원저작자와 재사용 조건을 유지한다. 사진을 올린 서비스 사용자와 저작자 필드는 구분한다.
- 촬영 시각이 `202505`처럼 월까지만 있으면 `capturedAtText`와 `capturedAtPrecision=month`로 보존한다. 임의의 날짜나 자정을 채우지 않는다. 업로드의 명시적 촬영시각은 타임존을 필수로 받는다.
- `cameraLatitude/Longitude`는 카메라 위치다. 피사체가 동해역이라는 사실은 `photo_places(relation=subject)`에 들어가며, 역 좌표를 카메라 위치로 복제하지 않는다. relation은 subject/camera/nearby로 확장된다.
- `locationStatus`, `locationMethod`, `locationAccuracyMeters`, `locationSourceUrl`, `locationCheckedAt`으로 위치 품질을 구분한다. 사용자 입력만으로 verified로 승격하지 않는다.
- `cameraMetadata`에는 카메라·렌즈·초점거리·조리개·셔터·ISO 등 가변 항목을 수용한다. `rawMetadata`에는 출처가 제공한 원본 필드를 보존한다. 원본 JSONB와 저장 키는 일반 사진 응답에서 제외한다.
- DB는 좌표 쌍·범위, 신뢰도 범위, 라이선스 미검토 사진의 공개 차단을 제약조건으로 검사한다. `publicationStatus`는 draft/published/hidden이고 업로드 기본값은 draft다.
- 사진을 hidden 처리하면 공개 조회·공개 이미지 접근·타인 보관함에서 제외한다. 소유자는 복구할 수 있다. 영구삭제와 신고 관리 UI는 이 MVP 골격에 포함하지 않았다.

## 계획과 실시간 근거

사용자가 저장한 일정은 `verificationStatus=unverified`다. `plan_stops.placeSnapshot`은 저장 당시 이름·주소·위치를 보존한다. 재저장에는 `expectedRevision`이 필요해 다른 화면의 변경을 덮어쓰지 않는다.

실제 경로 어댑터는 `RouteProvider.findRoute`로 분리했다. `plan_legs`에 이동수단·거리·시간·GeoJSON geometry·공급자·조회시각·만료시각·근거를 저장할 수 있다. LLM이 설명을 썼다는 이유로 이동 가능 검증을 완료 처리하지 않는다.

행사는 반복 축제 이름 하나가 아닌 실제 개최 회차로 저장한다. 기본 이벤트 API는 confirmed이고 현재 종료되지 않았으며 validUntil이 지나지 않은 회차만 반환한다. 수집 워커/실시간 운행 API는 아직 연결하지 않았다.

공간 조회는 PostgreSQL 좌표 범위 필터다. PostGIS 공간 인덱스, 사진 밀도 집계, 안전한 출사 위치 검증은 후속 확장이다. photo_places가 많아도 촬영 위치의 밀도로 간주하지 않는다.

## AI 파이프라인 확장 (0002_ai_planning)

기존 22개 테이블에 3개를 추가하여 총 25개다.

| 테이블 | 역할 |
|---|---|
| ai_jobs | 소유자별 비동기 분석·계획 작업. 입력, 상태, 결과 JSONB, 오류 코드, lease, 확정 계획 참조. kind+requestKey 유일 |
| photo_analyses | 사진 해시·모델·결측 항목·추정·근거·검토 상태. 원본 photos 메타데이터와 분리 |
| route_cache | 좌표·교통수단·출발 분 단위 키의 경로 응답과 조회·만료 시각 |

확정한 AI 계획은 기존 travel_plans/plan_stops/plan_legs에 저장한다. 해당 revision의 사진 후보·빛 계산·추정 고지는 연결된 ai_jobs 결과로 보존한다. 수동 변경으로 revision이 바뀌면 예전 AI 제안을 최신 일정 근거로 노출하지 않는다.
