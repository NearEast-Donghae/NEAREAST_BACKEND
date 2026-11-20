# 개발 원칙

클래스 PascalCase, 변수/함수 camelCase, 상수 UPPER_SNAKE_CASE. Python 파일/모듈 이름은 snake_case. 컨트롤러/DTO/서비스/Entity 역할을 구분한다. 프레임워크가 요구하는 __tablename__, __call__, Alembic upgrade/downgrade 이름은 그대로 사용한다.

스키마 변경은 새 Alembic revision으로 관리한다. API import나 요청 중 create_all을 실행하지 않는다. tests에서만 격리된 SQLite 스키마를 만들며 Docker PostgreSQL로 migration/seed도 별도 검증한다.

새 도메인은 modules 하위에 추가하고 api/router.py에 연결한다. 인증은 currentUser, 공개 읽기는 optionalUser를 사용한다. 사용자 소유 리소스는 requireOwner로 범위를 제한한다.

입력 DTO는 미정의 필드를 거부한다. 비밀번호/토큰/원본 드라이버 예외를 HTTP 응답에 노출하지 않는다. 사용자 문자열은 HTML로 간주하지 않는다.

세션/여행/사진의 사용자별 접근 권한, 재요청, 결측치, 실제 공개 상태와 시간표 검증 상태를 중심으로 테스트한다. AI와 경로 공급자는 계약에 맞춰 주입하고 외부 서비스가 없을 때 가짜 정상 응답을 만들지 않는다.

Git 접두사: Feat, Add, Fix, Docs, Style, Refactor, Test, Deploy, Conf, Chore. 메시지는 `Feat : 출사 사진 저장 API 구현` 형태다.
