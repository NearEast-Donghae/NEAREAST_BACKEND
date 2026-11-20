# 사진·장소 seed

`catalog.seed.gz`, `manifest.json`, `images/`가 한 세트다. API는 PostgreSQL을 조회하며 seed 파일을 검색 DB로 사용하지 않는다.

- 기존 사진 ID 726건을 보존하고, 사용 가능한 실제 이미지 677장을 동봉했다.
- 원본 이미지가 404인 관광공사 사진 49건은 메타데이터를 보존하고 공개하지 않는다.
- 확보한 677장 모두 AI 분석을 완료했다. AI 시간대·설명·후보는 원본 정보와 분리해 저장한다.
- 현재 공개 가능 사진은 606건이다. 동해시 밖 사진·위치/이용조건 검토가 필요한 사진은 공개하지 않는다.
- 사진→장소 연결 582건은 피사체 관계이며 촬영 카메라 위치가 아니다.
- 카메라 좌표는 43건이며 검증 완료로 취급하지 않는다. 이 중 동해 권역 밖 좌표도 포함된다.
- 촬영 시각 240건, 월 단위 464건, 연 단위 6건, 일 단위 7건, 날짜 해석 불가 9건이다. 시간대가 명시된 것은 4건으로, 나머지 로컬 시각에 시간대를 임의 지정하지 않았다.

현재 집계와 개별 결측 목록은 `manifest.json`이 기준이다. 사진은 서비스용 JPEG로 변환했으며 원본 URL·원저작자·이용조건·EXIF/API 근거는 DB 메타데이터에 보존한다. 개인 계정·토큰·대화·여행 계획·사용자 업로드는 공유 seed에 넣지 않는다.

## 실행

```bash
docker compose up --build -d
docker compose exec backend python scripts/seed_data.py
```

Compose가 `alembic upgrade head`를 실행한다. seed 삽입은 OpenAI를 호출하지 않는다. 검사만 하려면 `python scripts/seed_data.py --dry-run`을 사용한다.

v2 seed는 신규 DB와 기존 v1 DB 모두 지원한다. 기존 값과 일치하는 항목만 보강하며 편집된 제목·메타데이터·공개 상태 및 사용자 데이터는 보존한다. 반복 실행 시 중복되지 않는다. `preservedEdits`에 표시된 값은 자동 덮어쓰지 않는다. 새 스키마에 맞는 코드와 seed를 함께 사용해야 한다.

## 원본과 추정 구분

- `capturedDate`, `capturedTime`, `capturedTimezone`, `capturedAtText`, `captureEvidence`: 원본 촬영 날짜/시간과 근거. 업로드일·수정일을 촬영일로 대체하지 않는다.
- `capturedAt`: 원본 시간대까지 확인된 정확한 datetime만 저장.
- `cameraLatitude/Longitude`: 원본 카메라 좌표. 장소 중심점으로 대체하지 않음.
- `photo_places`: 사진 속 장소 ID. source_title은 명시적인 제목에 근거한 연결.
- `aiMetadata`: 모델·시각적 근거·추정 시간대·신뢰도·한계. unknown은 판별 불가이며 날짜/GPS를 생성하지 않음.
- `photo_tags.provenance=ai_image`: AI 관찰 태그. 원본 키워드와 구분.

## 출처 및 재생성

관광공사 [관광사진 정보 API](https://www.data.go.kr/data/15101914/openapi.do)의 공공누리 1유형 안내와 현재 레코드·저작자·사진 접근을 확인했다. Commons는 개별 사진의 CC 이용조건과 저작자 표시를 유지한다. 공개 허용과 실제 촬영점·현재 출입 가능성 검증은 다르다.

수집·복구·분석·export 코드는 `NearEast_Data/tools/photo_catalog/`에 있다. 공개 수집 근거와 분석 캐시는 `NearEast_Data/sources/photo_catalog/enrichment.snapshot.gz`로 보존한다. 출력된 `NearEast_Data/photo_seed/` 내용을 이 폴더에 복사한다. 프론트·백엔드 런타임에서 대량 크롤링을 실행하지 않는다.
