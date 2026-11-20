# NEAREAST AI 파이프라인 구현 명세

LLM은 **사진의 결측 정보 해석**과 **개인화 출사 일정 제안·수정**을 담당한다. 좌표·태양 위치·교통 경로·시간 충돌·권한·저장은 서버가 검증한다. 사진만 보고 실제 촬영 GPS나 과거 촬영 시각을 확정하지 않는다.

## 1. 사진 메타데이터 정리

| 단계 | 입력과 처리 | 저장·출력 |
|---|---|---|
| 1. 사진 등록 | 로그인 사용자가 권리를 확인하고 JPEG/PNG/WebP 업로드. 최대 10MB·25MP. 원본 EXIF의 촬영 날짜·시간·시간대·GPS를 구조화한 뒤 파일 내 EXIF 제거 | 사진 원본 메타데이터와 파일을 photos 및 로컬 볼륨/S3에 저장. 기본 draft |
| 2. 결측 검사 | 카메라 좌표와 장소 연결이 모두 없으면 location 결측. 빛 상태가 없으면 lightCondition 결측. 촬영 시각이 없으면 timeOfDay 결측 | 필요한 필드만 분석 작업에 기록. 모두 있으면 LLM 호출 생략 |
| 3. 이미지 분석 | Vision LLM에 사진·결측 항목·DB 장소 후보·허용 태그 전달. 최대 3개 장소 후보 | DB placeId, 시각적 근거, 모델이 평가한 신뢰도, 빛 상태, 태그, 한계 |
| 4. 검증·분리 저장 | 존재하지 않는 장소·태그 제거. 결측이 아닌 위치·빛 제안 제거 | photo_analyses와 photos.aiMetadata에 pending 저장. 추정 시간대·빛은 ai_estimated로 제공. 원본 GPS/capturedAt 불변 |
| 5. 사용자 검토 | 후보 장소·태그·빛 상태를 선택해 수락 또는 거절. 분석 이후 직접 입력된 정보 우선 | 수락한 피사체 관계·태그·빛 상태만 user_confirmed_ai 출처로 반영 |
| 6. 추천 활용 | 출처 기반 장소 연결과 출처가 구분된 태그·추정 빛 상태를 후보 검색과 플래너에 전달 | 사진 위치와 촬영 카메라 위치를 구분하고 AI 추정 고지 유지 |

- 빛 상태: `daylight / low_sun / twilight / night / indoor / unknown`.
- 추론 신뢰도 0~1은 모델 자기평가이며 통계적으로 검증된 정확도가 아니다. 높은 점수여도 자동으로 사실 확정하지 않는다.
- 일출·일몰을 구별할 근거가 부족하면 low_sun 또는 unknown. 정확한 촬영 연월일·분 단위 시간·카메라 GPS는 생성하지 않는다.
- 피사체가 등대라는 것과 사진을 찍은 자리가 등대라는 것은 다르다. PhotoPlace는 subject 관계이며 촬영 지점 지도 핀으로 오용하지 않는다.
- 이미지 해시당 같은 분석 작업은 재사용한다. 외부 임의 URL을 다운로드하지 않고 관리 중인 로컬/S3 이미지에만 Vision을 호출한다.
- `NEAREAST_PHOTO_ANALYSIS_ENABLED=true`이면 새 업로드 시 자동 예약한다. 기존 사진의 일괄 분석은 NearEast_Data/tools/photo_catalog에서 명시적으로 실행하며 결과를 seed에 담는다. 팀원의 seed 삽입 시 재분석 비용은 발생하지 않는다.
- 사용자 사진이 외부 AI 공급자로 전송되는 처리임을 업로드 UI에 안내해야 한다. 업로드 UI와 사진 상세에 처리 및 추정 고지를 표시한다.

```text
업로드 → 결측 검사 → 작업 큐 → Vision LLM → 후보 검증
→ 추정 시간대·빛을 표시 → 장소 후보는 사용자 검토 → 출처를 구분해 추천에 반영
```

## 2. 출사 일정 생성·자연어 수정

| 단계 | 처리 | 결정 기준·출력 |
|---|---|---|
| 1. 조건 수집 | 시작/종료 일시, 이동수단, 출발/도착 장소, 필수 장소, 선택 사진, 선호·제외 키워드 | 타임존 있는 ISO8601. 대중교통·자차 중 선택. 핵심 조건이 없으면 needsInput |
| 2. 취향 결합 | 이번 요청 > 직접 설정 취향 > 온보딩. 저장 장소는 우선 후보 | requiredPlaceIds만 반드시 방문. 저장 장소 전부 강제 방문하지 않음 |
| 3. 후보 검색 | 동해 범위의 좌표 있는 장소, 공개 또는 본인 사진, 태그·출처를 SQL로 조회 | 최대 기본 45개에 필수 장소·명시 출발/도착·지원 역 추가. 폐쇄/제한/유산 표식 장소 제외 |
| 4. 빛 계산 | 날짜·위경도로 일출/일몰·태양 방위·골든아워·블루아워 계산 | 한국 시간대. 장소별 지형 차폐·날씨·방향은 미검증 표시 |
| 5. LLM 제안 | 자연어 조건 해석, 장소·방문 날짜·순서·빛 구간·체류 시간 선정 | DB 후보 ID만 허용. 구조화 JSON. 사진의 승인 태그·빛 상태와 설명 근거 사용 |
| 6. 출발/도착 추천 | 비어 있으면 동해역·묵호역 중 선정 장소와 가까운 역 후보 제시 | 추천 사유와 대안을 반환. 대중교통의 명시 출발/도착은 역으로 제한 |
| 7. 실제 경로 조회 | TMAP 차량 또는 대중교통 API로 구간별 예상 소요시간·지도 선 조회 | LLM 순서와 지리적으로 짧은 대안, 하루 최대 3개 순서 비교 |
| 8. 일정 검증 | 이동+여유+촬영 시간, 빛 구간 도착, 종료 시간, 필수 방문, 도보 한도 확인 | 불가능하면 사유를 전달하여 LLM이 1회 재제안. 실패하면 확정 금지 |
| 9. 사용자 검토 | 각 일정의 대표 사진, 같은 피사체·500m 이내 인근 사진, 출처, 추정 상태 표시 | 사용자가 제시된 사진 중 선택하고 확인 사항 수락 후 확정 |
| 10. 저장·수정 | 일정·구간 지도 선·근거·사진 후보 저장. 자연어 수정에는 기존 일정과 조건을 함께 제공 | 수정안도 같은 검증을 거침. 재확정 전 기존 계획 보존. revision 충돌은 409 |

```text
온보딩/폼/자연어 → 조건 정규화 → SQL 후보 + 사진 + 빛 계산
→ LLM 일정 제안 → TMAP 경로 비교 → 일정 검증 → 필요 시 재제안
→ 사진 선택·확정 → PostgreSQL 저장
                        ↑ 자연어 변경 → 재검증 → 재확정
```

### 현재 정량적 범위

| 항목 | 구현값 |
|---|---|
| 여행 기간 | 최대 7일 및 한국 날짜 기준 7개 날짜 |
| 하루 출사 스팟 | 기본 최대 4곳, 요청으로 1~5곳 |
| 스팟 체류 | 15~180분 |
| LLM 일정 제안 | 작업당 최대 2회 |
| 경로 API 호출 | 작업당 기본 최대 30회, 환경변수 조정 가능 |
| 순서 후보 | LLM 제안 순서 + 지리적 거리 기준 대안 최대 2개 |
| 도보 제한 | low 20 / medium 40 / high 60분, 각 이동 구간별 누적 도보. 복귀 구간도 검사 |
| 도착 후 여유 | 대중교통 10분, 자차 15분. 마지막 복귀 10분. 실제 환승/주차 검증을 대체하지 않음 |
| 빛 구간 | 선택한 구간 내 촬영 최소 10분 중첩 요구. 전체 체류가 골든아워라는 의미는 아님 |
| 경로 캐시 | 좌표·수단·요청 출발 분 기준 5분 |
| 일정 확정 유효기간 | 생성 완료 후 30분. 경로 조회 시각은 원래 값을 보존 |
| 비동기 처리 | DB 작업 큐, API와 워커 분리. 워커 장애 시 15분 lease, 최대 2회 처리 시도 |

**최적화의 범위:** 선택된 장소에 대해 비교한 순서 중 실제 API 이동 시간이 가장 짧은 실행 가능한 안을 고른다. 이동 시간이 같으면 도보 시간을 비교한다. 모든 장소·모든 경로의 전역 최적해를 보장하지 않는다. 현재 경유지 추천은 LLM과 후보 검색, 이동 검증은 경로 API와 스케줄러의 결합이다.

**다일 정책:** 매일 동일 출발/도착 지점을 사용하는 일일 출사의 반복이다. 중간 날짜는 09~18시이며 숙소 배치·예약은 지원하지 않는다. 첫 버전의 우선 검증 범위는 당일 여행이다.

**운행·날씨 한계:** TMAP 경로는 예상 시간이다. 실시간 열차 위치·정확한 열차 승차 시각·운행 취소·미래 교통량·주차장 위치·주차 후 도보·개방 시간·날씨·조수·축제 개최 확인은 아직 통합하지 않았다. 결과는 `partial`이며 모든 조건을 검증한 일정으로 표시하지 않는다. API 실패 시 직선 거리를 실제 경로처럼 대체하지 않는다.

**사진 부족:** 같은 장소 사진이 없으면 대표 사진은 null이고 사유를 UI에서 안내해야 한다. 인근 카메라 좌표 사진은 `nearby_camera`로 별도 구분하며 동일 풍경으로 단정하지 않는다. 공개 가능한 사진이 적으면 후보 갤러리가 비어 있을 수 있다.

## REST 계약

모든 경로는 `/api/v1` 기준. light-windows만 공개이며 개인 작업은 Bearer 인증과 소유권 검사를 거친다.

| 메서드·경로 | 목적 |
|---|---|
| POST /photos/{photoId}/analyses | 사진 분석 작업 예약, 202, jobId 반환 |
| GET /photos/{photoId}/analyses | 분석 내역. 타인은 공개 사진의 승인 내역만 조회 |
| POST /photos/{photoId}/analyses/{analysisId}/reviews | accept/reject 및 선택 장소·태그·빛 검토 |
| GET /ai-jobs/{jobId} | queued/running/completed/failed, result/errorCode |
| POST /plan-proposals | 새 계획 제안 작업, 202 |
| GET /plan-proposals/{proposalId} | 제안 상태와 결과 조회 |
| POST /plan-proposals/{proposalId}/confirmations | 확인 사항 수락·사진 선택·계획 확정, 201 |
| POST /plans/{planId}/revision-proposals | 자연어 수정안 요청, expectedRevision 필수 |
| GET /plans/{planId} | 저장된 일정·구간 및 해당 revision의 aiProposal 근거·사진 후보 |
| GET /light-windows | travelDate, latitude, longitude로 천문 시간대 조회 |

계획 요청 예시(실제 호출 시 미래 날짜 사용):

```json
{
  "clientRequestId": "frontend-generated-uuid",
  "conditions": {
    "startsAt": "2026-11-21T10:00:00+09:00",
    "endsAt": "2026-11-21T17:00:00+09:00",
    "transportMode": "car",
    "startPlaceId": "station_mukho",
    "endPlaceId": "station_mukho",
    "preferredTagIds": ["sea", "harbor"],
    "requiredPlaceIds": []
  },
  "instruction": "바다와 항구를 담는 감성 출사. 한 곳에서 45분 촬영하고 싶어.",
  "maxStopsPerDay": 2
}
```

확정 본문은 `{"acceptAssumptions": true, "photoChoices": [{"placeId": "실제 후보 ID", "photoId": "해당 스팟의 사진 후보 ID"}]}`. 사진 선택은 생략 가능하다.

수정 본문은 `{"clientRequestId":"새 UUID","expectedRevision":1,"instruction":"같은 장소에서 촬영 시간만 60분으로 늘려줘"}`. 동일 UUID·다른 본문 재사용, 동시 진행 중 계획, 오래된 revision은 409다.

일반 대화용 `/conversations/{id}/responses`는 여전히 기본 어댑터 미연결이다. **이번에 구현한 자연어 계획/수정은 plan-proposals API다.** 프론트 챗봇에서 이 API를 호출하고 작업 결과 카드를 표시하는 연결이 필요하다. 자유로운 철도 질의 RAG나 실시간 행사 수집까지 구현했다는 의미는 아니다.

## 실행·배포

`.env`에 `NEAREAST_OPENAI_API_KEY`, `NEAREAST_TMAP_API_KEY`, 대중교통을 쓰면 `NEAREAST_TMAP_TRANSIT_API_KEY`를 설정한다. 기본 모델은 gpt-4.1-mini이며 `NEAREAST_AI_MODEL`로 변경한다. 업로드 자동 분석은 `NEAREAST_PHOTO_ANALYSIS_ENABLED=true`로 켠다. `.env`는 Git에서 제외한다.

```bash
docker compose up --build -d
docker compose exec backend python scripts/seed_data.py
```

Compose가 `0002_ai_planning`까지 마이그레이션하고 API와 워커를 각각 실행한다. 새 테이블은 ai_jobs, photo_analyses, route_cache다. 별도 pgvector/임베딩은 이 파이프라인에 필요하지 않다. 기존 seed는 그대로 재사용한다.

AWS에서는 같은 이미지를 API 서비스와 워커 서비스로 따로 실행하고 RDS/S3를 공유한다. 워커 명령은 `python -m neareast_api.worker`. 외부 OpenAI/TMAP 호출을 위한 egress가 필요하다. 실제 운영 배포는 별도다.

## 검증 기준과 근거

- 자동 검증: 원본 보존, 결측만 분석, 승인 전 미반영, 외부 가짜 ID 제거, 권한 분리, 일정 충돌 차단, 날짜·빛 구간 정합성, 사진 후보 저장, 자연어 수정의 기존 맥락 전달, 재확정 전 원본 유지.
- 실제 검증: 로컬 Docker → 실제 OpenAI Vision/계획 → 실제 TMAP 차량 경로 → PostgreSQL 저장 → 자연어 체류 시간 변경 → 재확정·조회. 대중교통은 실제 역 간 조회를 별도 확인.
- 모델의 장소 인식 정확도는 단일 사례 성공으로 보장하지 않는다. 평가용 정답 사진 묶음을 별도로 구축해 후보 적중률·unknown 비율·잘못 확정한 비율을 측정해야 한다.
- [OpenAI 이미지 이해](https://developers.openai.com/api/docs/guides/images-vision), [구조화 응답](https://developers.openai.com/api/docs/guides/structured-outputs), [Astral 천문 계산](https://astral.readthedocs.io/en/latest/), [TMAP 대중교통 경로](https://transit.tmapmobility.com/docs/routes).

## 촬영 메타데이터 정밀도

`capturedDate`는 연·월·일 중 원본에 있는 정밀도만 보존하고 `capturedTime`은 원본 로컬 시각이다. 원본 시간대가 있을 때만 `capturedAt`을 확정한다. `captureEvidence`는 출처·원본·확인일을 보존한다. `aiMetadata.timeOfDay`와 근거·신뢰도는 원본 시각과 별개다. 사용자 수락·거절 상태도 함께 제공한다.
