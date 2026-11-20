# HTML 시나리오와 API 연결

기본 주소: `http://localhost:8020/api/v1`. Swagger: `http://localhost:8020/docs`.
`docs/openapi.json`은 `python scripts/export_openapi.py`로 생성한 계약이다. 입력/출력 이름은 camelCase다.

| 화면 | 요청 |
|---|---|
| 회원가입 | POST /users `{email,nickname,password}` |
| 로그인 | POST /sessions → accessToken, expiresAt |
| 로그아웃 | DELETE /sessions/current |
| 프로필 | GET, PATCH /users/me |
| 회원 탈퇴 | DELETE /users/me (계정·세션·보관·대화·일정·올린 사진과 원본 파일 삭제) |
| 사진 온보딩 후보 | GET /photos?collection=catalog, GET /tags |
| 비슷한 사진 | GET /similar-photos?photoId=a&photoId=b&limit=12 (태그·AI 설명의 장면 특성 기준, 장소명은 빼고 비교, 한 장소 최대 2장) |
| 온보딩 완료/복원 | PUT, GET /users/me/onboarding |
| 직접 취향 변경 | PUT, GET /users/me/preferences |
| 지도 추천 사진 | GET /users/me/photo-recommendations?tagId=sea |
| 지도 장소 | GET /places?west=129&south=37&east=130&north=38&kind=station |
| 장소 상세·출처 | GET /places/{placeId}, GET /places/{placeId}/sources |
| 특정 장소/키워드 사진 | GET /photos?placeId=station_donghae&tagId=sea |
| 전시회 | GET /photos?collection=community&sort=popular (저장한 사람이 많은 순) |
| 사진 업로드 | POST /photos (multipart file, title, rightsConfirmed) → 비공개 초안 |
| 업로드 정보 입력·공개 | PATCH /photos/{photoId} |
| 사진 정보/이미지 | GET /photos/{photoId}, GET /photos/{photoId}/image |
| 보관함 → 내가 올린 사진 | GET /photos?mine=true&publicationStatus=draft (상태 생략 시 전체) |
| 공개 중지 | DELETE /photos/{photoId} |
| 좋아요 | PUT /photos/{photoId}/likes/me, DELETE 동일 경로 |
| 사진 보관 | PUT/DELETE /users/me/saved-photos/{photoId}, GET /users/me/saved-photos |
| 장소 보관 | PUT/DELETE /users/me/saved-places/{placeId}, GET /users/me/saved-places |
| 대화 목록·생성 | GET, POST /conversations |
| 대화 상세·조건 교체·삭제 | GET, PUT, DELETE /conversations/{id} (상세에는 다시 열 때 쓰는 `tripPhotoIds`, `activeTurnId` 포함) |
| 메시지 기록·복원 | POST, GET /conversations/{id}/messages |
| AI 응답 요청 | POST /conversations/{id}/responses `{messageId}` |
| 계획 저장·목록 | POST, GET /plans |
| 계획 상세·교체·삭제 | GET, PUT, DELETE /plans/{id} |
| 유효한 행사 | GET /events |
| 외부 기능 연결 상태 | GET /capabilities |
| 경로 미리보기 | POST /routes `{placeIds, mode, optimize, departureAt}` (mode: walk·car·public_transit, TMAP 경로, 실패 구간은 직선거리로 표시) |
| Neary 대화 | POST /conversations/{id}/turns `{clientRequestId, content, tripPhotoIds?}` → 202, GET /conversations/{id}/turns/{turnId} ([계약](agent.md)) |

## 프론트 연결 규칙

- 보관함은 `여행 계획 / 저장한 사진·장소 / 내가 올린 사진`으로 구분한다. 내 업로드는 좋아요·저장 여부와 관계없이 소유자 기준으로 조회한다. `publicationStatus`는 published(공개), draft(미공개), hidden(공개 중지/비공개)이고 mine=true일 때만 비공개 상태 필터를 사용할 수 있다. 현재 로그인한 사용자의 사진만 반환한다.
- 업로드 완료 후 보관함의 ‘내가 올린 사진’으로 이동한다. 기본 미공개 상태를 보여주고 PATCH /photos/{id}의 publicationStatus=published로 공개한다. 비공개 전환은 hidden을 사용한다. 이 변경에 DB 마이그레이션은 필요하지 않다.

- 단일 HTML은 localStorage 시연이다. 실제 인증·사진·계획 API로 연결하는 프론트 작업은 별도다.
- 비밀번호는 빈 값으로 실제 로그인할 수 없다. HTML만 빈 로그인 시연이었다. 실제 가입은 이메일 형식·닉네임·8~128자 비밀번호를 받고 Argon2id로 해싱한다. 이메일 인증은 요구하지 않는다.
- 인증 요청에는 `Authorization: Bearer <accessToken>`을 넣는다. 토큰은 민감정보이므로 URL이나 로그에 넣지 않는다. 서버에는 토큰 원문 대신 SHA-256만 저장한다. 프론트의 영구 토큰 저장 방식은 별도 보안 결정이 필요하다.
- 지도·공개 사진은 비로그인 조회가 가능하다. 개인 취향·좋아요·저장·업로드·채팅·계획에는 로그인이 필요하다. 프론트는 HTML처럼 입구에서 로그인을 요구해도 된다.
- 사진과 전시회 화면은 같은 photoId를 사용한다. 좋아요는 토글 POST가 아니라 PUT/DELETE로 보내 재시도로 개수가 늘어나지 않게 한다.
- 사진 정보 오버레이는 상세 조회 응답의 source를 사용한다. source=null이면 출처 버튼을 표시하지 않는다. 메시지도 citations=[]이면 출처 버튼을 표시하지 않는다.
- 공개 위치 상태와 좌표를 함께 읽는다. null 위치는 지도에 찍지 않는다. approximate를 확정 촬영 지점처럼 안내하지 않는다. 사진 클릭 시 photo_places의 피사체 장소로 지도를 움직인다면 ‘사진 속 장소’로 표시한다.
- 전시회 `collection=community`에는 사용자 업로드만 표시한다. 초기에는 실제 사용자 업로드가 없으므로 비어 있는 것이 정상이다. 가짜 사용자 사진이나 좋아요는 seed에 없다.
- 목록은 limit/offset 페이지네이션이며 최대 limit=100이다. total이 없는 페이지 응답은 total=null이다.
- 공개 API에 출력하는 텍스트는 일반 문자열이다. 프론트에서 원시 HTML로 삽입하지 않는다.

## 사진 업로드 후 공개 예시

```json
{
  "title": "항구의 아침",
  "tagIds": ["harbor", "sunrise", "calm"],
  "subjectPlaceIds": ["station_mukhohang"],
  "cameraLatitude": 37.536,
  "cameraLongitude": 129.114,
  "locationText": "사용자가 직접 확인해 입력한 촬영 위치",
  "capturedAt": "2026-11-20T07:00:00+09:00",
  "publicationStatus": "published"
}
```

위 좌표는 입력 형태를 설명하는 예시이며 검증된 촬영 지점 안내가 아니다. 좌표는 두 필드를 함께 보내고, 지우려면 둘 다 null로 보낸다. 업로더는 verified나 licensed 상태를 직접 지정할 수 없다.

## 채팅에서 계획으로

1. 선택한 사진 ID와 이번 여행 조건을 POST /conversations의 travelConditions에 넣는다.
2. POST /conversations/{id}/messages로 자연어 요청을 저장한다. clientRequestId는 프론트 UUID다. 같은 키·같은 본문 재요청은 같은 메시지를 반환한다.
3. POST /conversations/{id}/responses가 주입된 TravelAgent를 호출한다. 현재 기본 어댑터는 미연결이므로 **503 agent_not_configured**를 반환한다. 사용자의 원문 메시지는 보존된다.
4. 어댑터는 최대 최근 20메시지·24,000자와 구조화된 여행 조건, 저장 취향을 받는다. 명시 조건을 자연어에서 추출/갱신하는 기능은 어댑터 구현 단계다.
5. 선택한 장소·사진으로 만든 계획을 POST /plans에 저장한다. 이 저장 API는 경로 생성 API가 아니며 실제 이동 검증 완료 상태를 클라이언트가 위조할 수 없다.
6. 재편집은 PUT /plans/{id}에 expectedRevision을 포함한다. 충돌하면 409를 받고 최신 계획을 다시 읽는다.

여행 조건의 transportMode는 `public_transit`, `car`, null이다. startsAt/endsAt는 타임존이 있는 ISO8601, requiredPlaceIds·selectedPhotoIds·preferredTagIds·excludedTagIds를 함께 지원한다. 차후 경로 생성 시에는 이동수단과 시간·출발지를 확정하고 대중교통의 환승/운행 또는 자차의 주차/주차 후 도보를 확인해야 한다.

컨트롤러는 HTTP 계약, 서비스는 업무 로직, db/entities.py는 저장 모델, DTO는 요청/응답 검증을 담당한다. AI 구현은 modules/agent/ports.py, 교통/일정 생성은 modules/plans/ports.py를 구현해 연결한다.

## AI 파이프라인 추가 API

사진 분석/검토, 비동기 계획 제안, 자연어 수정, 확정 저장과 빛 계산은 [AI 파이프라인 계약](ai-pipelines.md#rest-계약)을 참고한다. 사진의 AI 추정 정보와 불확실성 고지를 표시하고, 계획 작업은 202 응답 후 GET /ai-jobs/{id}로 상태를 조회한다. completed여도 result.feasible=false 또는 needsInput이면 확정 버튼을 활성화하지 않는다. failed이면 errorCode를 안내한다. 계획 상세의 aiProposal은 해당 revision의 근거와 사진 후보이며, 수동 편집하면 null이 될 수 있다.
