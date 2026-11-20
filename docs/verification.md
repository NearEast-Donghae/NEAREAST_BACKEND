# 초기 구조 검증 결과

2026-11-20, Python 3.12 / PostgreSQL 17 / 새 Compose 프로젝트 `neareast-photo-mvp`에서 확인했다.

| 검증 | 결과 |
|---|---|
| SQLite 시나리오 테스트 | 14 passed |
| 실제 PostgreSQL 별도 임시 스키마 테스트 | 동일 14 passed, 테스트 스키마 정리 완료 |
| Docker build / 자동 마이그레이션 | 성공 |
| alembic check | 추가 변경 없음 |
| seed dry-run / 적재 / 재적재 | 성공, 재실행 중복 없음, 편집 값 유지 |
| Docker readiness | 200 / healthy |
| 공개 사진 | 14건, 이미지 파일 HTTP 200 image/jpeg |
| 장소 | 135건 조회 |
| 전시회 사용자 사진 / 유효 행사 | 0건; 가짜 기록을 추가하지 않음 |
| OpenAPI | 29개 경로, 주요 요청·응답 DTO 포함 |
| Ruff / Python compile | 통과 |
| S3 어댑터 | SDK 계약 테스트 통과; 실제 AWS 요청 아님 |
| AWS 파생 이미지 | 로컬 빌드 성공, 공식 RDS CA 번들 로딩 성공 |
| credential 점검 | 기존 로컬 key 값 대조 및 패턴 검사에서 발견 없음 |
| gitignore | .env, .venv, storage, 개인 인증 파일, .aws 제외 확인 |

테스트는 가입·로그인·만료·로그아웃·해싱·타인 리소스 접근 차단·비밀번호 공백 보존·오류 응답 비밀번호 비노출·사진 업로드/검사/권리 확인/공개 중지·좋아요 멱등성·개인 보관함·온보딩/명시적 취향·메시지 멱등성과 최근 맥락·출처 없는 citation 제외·계획 버전 충돌·행사 유효기간·대용량 요청 차단·seed 재실행을 포함한다.

PostgreSQL 테스트 재실행 예시(PowerShell, 이 폴더에서):

```powershell
New-Item -ItemType Directory -Path storage -Force | Out-Null
$env:NEAREAST_TEST_POSTGRES = '1'
python -m pytest -q --basetemp=storage/pytest-postgres -p no:cacheprovider
Remove-Item Env:NEAREAST_TEST_POSTGRES
```

프레임워크 테스트 클라이언트의 httpx 사용 방식에 관한 deprecation warning 1개가 있다. 현재 고정한 버전의 테스트는 통과하며 라이브러리 교체는 별도 작업이다.

검증하지 않은 범위: 실제 AWS 계정/RDS/S3 연결, 외부 LLM, 대중교통/자차 공급자, 실시간 행사 수집, 프론트 연결, 부하/운영 백업 복구. 해당 기능이 이미 연결됐다고 표시하지 않는다. API의 `/api/v1/capabilities`에서도 확인 가능하다.

## AI 파이프라인 추가 검증 (2026-11-20)

- SQLite 전체 25개, 실제 PostgreSQL 임시 스키마 전체 동일 25개 통과. 후보 ID 응답 스키마 추가 후 영향 범위 AI 테스트 11개를 양쪽 DB에서 재실행해 통과했다.
- 실제 Docker API와 워커에서 OpenAI 이미지 분석 완료. 장소 후보·야간 조명 추정·불확실성·태그를 별도 저장하고 originalMetadataChanged=false 확인. 인식 정확도를 정답 데이터셋으로 평가한 결과는 아니다.
- 실제 OpenAI 계획 + TMAP 차량 API: 묵호역 → 묵호등대 → 묵호역, 사진 후보 4장, 경로 API 2회, feasible=true. 확정 후 PostgreSQL 저장·조회 확인.
- 자연어로 동일 장소의 촬영 시간을 45분 → 60분 변경. 수정안 생성·재확정으로 revision 1 → 2. 사진 후보와 근거를 재조회해 확인.
- 실제 TMAP 대중교통 API: 묵호역 → 동해역, 버스 111 경로, 예상 1,939초(도보 320초 포함), MultiLineString. 미래 실제 도착이나 특정 열차 승차 시각을 보장하는 검증은 아니다.
- 한국 시간대 아침 골든아워가 다음 날로 밀리는 Astral 경계 문제를 보정. 12개월 날짜 검사 및 계절별 회귀 테스트 통과.
- 실제 추가 호출에서 후보 밖 장소 ID 생성이 차단된 사례를 발견해, LLM의 JSON Schema를 현재 후보 ID enum으로 제한하고 검증 실패 시 재제안하도록 보완.
- Alembic head=0002_ai_planning, alembic check 변경 없음. 기존 seed dry-run은 이미 적재된 동일 release로 확인.
- 공개 대상 파일과 압축 seed에서 로컬 실제 비밀값 4개 대조·자격증명 패턴 검사: 발견 없음. .env, storage, .venv는 Git 제외.
- OpenAPI 37개 경로. Ruff 통과. 테스트 경고 1건은 Starlette/httpx 향후 호환성 안내이며 테스트 실패가 아니다.

이 검증은 백엔드 API 기준이다. 실제 프론트 UI 연결, 일반 대화 에이전트, AWS 운영 배포, 날씨·주차·영업·정확한 열차 시각 검증은 완료 범위에 포함하지 않는다.

최종 두 장소 실호출: 묵호역 출발 → 묵호등대 낮 방문 → 두 번째 바다 스팟 16:31 골든아워 방문 → 묵호역 복귀. 후보 ID 제한 후 feasible=true, 경로 API 5회, 2개 순서 비교. 각 스팟 사진 후보 4장·1장. 후보 사진 직접 선택 후 확정 저장까지 성공했다.
