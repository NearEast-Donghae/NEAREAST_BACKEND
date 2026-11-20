# Neary 대화 에이전트

Neary는 사용자의 말을 듣고 도구를 골라 호출한 뒤 답한다. 장소·사진·거리·시간·일정은 전부 도구가 DB와 TMAP에서 가져오고, 모델은 무엇을 호출할지와 문장만 정한다.

## 1. 대화 흐름

1. `POST /conversations`로 대화를 만든다(기존 API).
2. `POST /conversations/{conversationId}/turns`로 말을 보낸다. 바로 `202`와 턴 id가 돌아온다.
3. `GET /conversations/{conversationId}/turns/{turnId}`를 `status`가 `completed`나 `failed`가 될 때까지 0.7~1초 간격으로 조회한다. 보통 3~5초 안에 끝난다.
4. 지난 대화는 `GET /conversations/{conversationId}/messages`로 다시 불러온다. 답변의 `attachments`에 카드가 그대로 들어 있다.
5. 대화를 다시 열 때는 `GET /conversations/{conversationId}`도 함께 조회한다. `tripPhotoIds`는 그 대화에 담아 둔 사진(지워졌거나 숨긴 사진은 빠진다)이고, `activeTurnId`는 아직 답하고 있는 턴이다. 값이 있으면 3번처럼 그 턴을 조회해 답을 이어 받는다. 답할 프로세스가 죽은 턴은 `null`로 온다.

### 말 보내기

```http
POST /api/v1/conversations/{conversationId}/turns
{ "clientRequestId": "uuid", "content": "묵호역 주변 사진 스팟 알려줘", "tripPhotoIds": ["..."] }
```

- `clientRequestId`: 재시도용 키. 같은 값으로 다시 보내면 이미 만든 턴을 돌려주고 다시 실행하지 않는다. 내용이 다르면 `409`.
- `tripPhotoIds`(선택): 화면에서 담은 사진 목록. 보내면 서버의 목록을 이 값으로 맞춘다. 생략하면 서버 목록을 그대로 쓴다. 최대 30개.

### 턴 조회 응답

```json
{
  "turnId": "…", "conversationId": "…", "status": "completed", "errorCode": null,
  "userMessageId": "…",
  "message": { "id": "…", "role": "assistant", "content": "묵호역 주변에서 사진 스팟 7곳을 찾았어요.", "attachments": [ { "type": "spots", "…": "…" } ] },
  "suggestions": ["이 중 3곳으로 일정 짜줘"],
  "degraded": false,
  "tripPhotoIds": ["…"]
}
```

- `status`: `running` → `completed` 또는 `failed`.
- `suggestions`: 사용자가 다음에 누를 만한 말(0~3개). 그대로 다음 `content`로 보내면 된다.
- `tripPhotoIds`: 이 턴이 끝난 뒤의 담은 사진 목록. Neary가 담거나 뺐을 수 있으니 화면 목록을 이 값으로 바꾼다.
- `degraded`: 모델이 응답하지 못해 규칙만으로 답한 경우 `true`. 이때 `errorCode`에 원인이 들어간다.

## 2. 카드

`message.attachments`의 각 항목이 카드다. 문장에는 목록을 싣지 않으므로 카드를 그려야 결과가 보인다.

| `type` | 언제 | 주요 필드 |
|---|---|---|
| `photos` | 사진 검색, 닮은 사진 | `title`, `items[]`(`photoId`, `title`, `placeId`, `placeName`, `distanceMeters`, `locationPrecision`, `imageUrl`), `radiusMeters`, `widenedFromMeters` |
| `spots` | 스팟·맛집·카페·숙소 검색 | `title`, `category`, `items[]`(`placeId`, `name`, `category`, `distanceMeters`, `walkSeconds`, `photoCount`, `photoIds`, `latitude`, `longitude`) |
| `place` | 장소 설명 | `placeId`, `name`, `description`, `photoIds`, `light`(`sunrise`, `sunset`, `morningGolden`, `eveningGolden`) |
| `trip` | 담기·빼기 | `photoIds`, `places[]`, `added`, `removed` |
| `route` | 경로 미리보기 | `POST /routes` 응답 전체 + `places[]`, `onTheWay[]` |
| `plan_proposal` | 일정 생성·수정 요청 | `jobId`, `status`, `basePlanId`(수정일 때) |

- `distanceMeters`는 직선거리다. `walkSeconds`는 저장된 TMAP 도보 시간이 있을 때만 들어가고 없으면 `null`이다.
- `locationPrecision`: `gps`(촬영 좌표), `place`(연결된 장소 좌표), `approximate`(동 단위).
- `widenedFromMeters`가 있으면 가까운 곳에 결과가 적어 범위를 넓힌 것이다.
- `plan_proposal`은 일정이 아직 만들어지는 중이다. 기존처럼 `GET /plan-proposals/{jobId}`를 조회하고, 확정은 `POST /plan-proposals/{jobId}/confirmations`로 한다.
- `route.onTheWay`: 두 장소 사이에 있어 가는 길에 들르기 좋은 사진 스팟. `extraMeters`는 직선거리 기준이다.

## 3. 오류와 상한

| 상황 | 응답 |
|---|---|
| 같은 대화에서 앞 턴이 아직 실행 중 | `409` `{"code": "turn_in_progress", "turnId"}` |
| 분당 턴 수 초과(기본 10) | `429` `{"code": "agent_rate_limited"}`, `Retry-After` |
| 하루 턴 수 초과(기본 300) | `429` `{"code": "agent_daily_limit_reached"}` |
| 턴 실행 중 서버가 내려감 | 조회 시 `status: failed`, `errorCode: turn_interrupted`. 새 `clientRequestId`로 다시 보낸다. |
| 모델 장애 | `status: completed`, `degraded: true`. "○○ 사진", "○○ 주변 스팟"은 규칙으로 답하고, 그 밖에는 잠시 후 다시 말해 달라고 답한다. |

한 턴은 모델 호출 5회, 도구 호출 8회, 45초를 넘지 않는다.

## 4. 도구

| 도구 | 쓰이는 말 | 하는 일 |
|---|---|---|
| `search_photos` | "묵호역 사진 줘봐" | 위치·태그·장면 묘사로 공개 사진 검색 |
| `search_spots` | "묵호역 주변 사진 스팟", "근처 맛집" | 사진 스팟·가볼 곳·식당·카페·숙소 검색 |
| `get_place` | "촛대바위 언제 가면 좋아?" | 장소 설명과 일출·일몰·빛 좋은 시간대 |
| `similar_photos` | "이런 느낌 더 보여줘" | 장면이 닮은 사진 |
| `update_trip` | "두 번째 사진 담아줘" | 담은 사진 목록 변경 |
| `preview_route` | "걸으면 얼마나 걸려?" | 구간별 거리·시간(TMAP), 가는 길 스팟 |
| `propose_plan` | "내일 10~17시 대중교통으로 일정 짜줘" | 기존 일정 생성 작업을 요청 |
| `revise_plan` | "등대는 빼고 다시 짜줘" | 확정한 일정의 수정안 요청 |

## 5. 모델에 맡기지 않는 것

- **위치 해석**: 장소 이름은 지명 사전으로 해석한다. 순서는 정확한 이름 → 별칭 → 권역 → 부분 일치 → 오타다. 여러 곳에 걸리면 선택지를 돌려주고, 답변이 선택지를 빠뜨리면 서버가 덧붙인다.
- **검색 범위**: 사용자의 표현으로 정한다. "주변·근처·인근"은 3km, "바로 앞·걸어서"는 800m, "~쪽·일대"는 권역 범위, "2km"·"걸어서 10분"은 그 값이다. 결과가 3개 미만이면 5km로 넓힌다.
- **일정 조건**: 날짜·시각·이동 방법은 사용자가 대화에서 직접 말한 경우에만 받는다. 모델이 채워 넣어도 사용자의 말에 근거가 없으면 일정을 요청하지 않고 되묻게 한다.
- **담기·비우기**: 도구를 호출하지 않고 "담았어요"라고 답하면 한 번 더 확인시킨다.
- **거리·시간**: TMAP 응답이나 저장된 값만 쓴다. 직선거리 구간에는 시간이 없다.

## 6. 의미 기반 검색 (임베딩)

사진마다 설명과 태그를 벡터로 만들어 두고, `search_photos`의 장면 묘사(`query`)와 `similar_photos`에서 뜻이 가까운 사진을 찾는다.

```bash
docker compose exec backend python scripts/embed_photos.py --dry-run   # 몇 장을 만들지만 확인
docker compose exec backend python scripts/embed_photos.py             # 새로 생겼거나 설명이 바뀐 사진만 생성
```

- **넣는 글**: AI 설명과 태그 이름이다. 장소의 고유 이름은 빼고 종류만 남긴다("묵호등대" → "등대", "묵호역" → "기차역"). 위치 검색은 좌표로 하고, 이름을 남기면 같은 장소 사진끼리만 닮아 보이기 때문이다.
- **낱말·태그 검색과 합친다**: 임베딩 점수는 그 검색어의 평균 점수보다 얼마나 높은지로 본다. 뜻만으로 찾은 사진은 그 차이가 뚜렷할 때만 결과에 넣고, 약한 차이는 이미 낱말이나 태그로 찾은 사진의 순서를 바꾸는 데만 쓴다. 관련 없는 검색어("우주선")가 엉뚱한 사진을 끌어오지 않게 하기 위해서다.
- **없어도 동작한다**: 임베딩을 만들지 않았거나 검색어 임베딩 호출이 실패하면 낱말·태그 검색만으로 답한다.
- **닮은 사진**: 임베딩이 있으면 뜻(60%)과 겹치는 태그(40%)로 고르고, 한 장소는 최대 2장만 넣는다. 없으면 기존 방식(낱말·태그)으로 고른다.
- **저장**: `photo_embeddings` 테이블(마이그레이션 0006)에 사진당 한 줄. pgvector 없이 JSON으로 저장하고 서버 메모리에서 비교한다. 606장 기준 검색 한 번의 비교는 0.02초다.
- **비용**: 606장 전체 생성에 약 52,000토큰, 7초. 검색어 하나는 수십 토큰이고 같은 검색어는 다시 호출하지 않는다.

## 7. 설정

| 변수 | 기본 | 뜻 |
|---|---|---|
| `NEAREAST_OPENAI_API_KEY` | (없음) | 없으면 규칙 응답만 동작한다. |
| `NEAREAST_AGENT_MODEL` | 빈 값 | 대화용 모델. 비우면 `NEAREAST_AI_MODEL`을 쓴다. |
| `NEAREAST_AGENT_TURNS_PER_MINUTE` | 10 | 사용자별 분당 턴 수 |
| `NEAREAST_AGENT_TURNS_PER_DAY` | 300 | 사용자별 하루 턴 수 |
| `NEAREAST_EMBEDDING_MODEL` | `text-embedding-3-large` | 임베딩 모델. 바꾸면 `embed_photos.py`를 다시 돌려야 한다. |
| `NEAREAST_EMBEDDING_DIMENSIONS` | 1024 | 벡터 크기 |

대화 상태(담은 사진, 진행 중 턴, 최근 일정 제안)는 `conversations.agentState`에 저장한다. 턴마다 호출한 도구, 걸린 시간, 토큰 수는 `ai_jobs.result.trace`에 남는다.

## 8. 평가

`scripts/agent_eval_cases.json`의 발화 46개를 실제 모델로 돌려 도구 선택을 채점한다. 검색은 실제 카탈로그를 읽고, 일정 생성과 TMAP 호출은 대역으로 바꿔 아무것도 쓰지 않는다.

```bash
docker compose exec backend python scripts/eval_agent.py                 # 설정된 모델
docker compose exec backend python scripts/eval_agent.py --model 모델ID  # 다른 모델과 비교
```

모델이나 프롬프트를 바꿀 때 돌려서 정확도·응답 시간·토큰 수를 비교한다.
