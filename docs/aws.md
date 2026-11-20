# AWS 배포 설계

현재는 로컬 Docker/PostgreSQL과 S3 SDK 계약 테스트까지 검증했다. AWS 리소스는 생성하지 않았다.
`deploy/*.example.json`은 계정·리소스·도메인을 교체해야 하는 템플릿이다.

```mermaid
flowchart LR
  Browser[Frontend] -->|HTTPS| ALB[ALB + ACM]
  ALB --> API[ECS Fargate API :8000]
  API -->|TLS / private subnet| RDS[RDS PostgreSQL 17]
  API -->|IAM task role| S3[Private S3 photos]
  API -->|60 second signed URL| Browser
  SM[Secrets Manager] -->|task execution role| API
  Release[One-off migration and seed tasks] --> RDS
  Release --> S3
```

## 저장 및 접근

- API 컨테이너에 사용자 상태나 운영 사진을 보관하지 않는다. 세션·좋아요·대화·계획은 RDS, 바이너리는 S3에 둔다. 태스크를 늘려도 로그인·보관함이 공유된다.
- 로컬 `compose.yaml`은 개발 전용이다. 운영에서 Docker DB나 `55440` 호스트 포트를 공개하지 않는다. RDS는 private subnet, DB 보안 그룹은 API/마이그레이션 태스크 보안 그룹의 5432만 허용한다.
- S3 Block Public Access를 켜고 Object Ownership은 Bucket owner enforced로 설정한다. API는 ACL 없이 암호화된 오브젝트를 저장한다. 정적 AWS access key 대신 task role을 사용한다.
- 사진 URL은 DB에 presigned URL로 저장하지 않는다. API가 공개 상태/소유권을 확인한 뒤 60초 GET URL을 발급한다. 기존 발급 URL은 비공개 전환 뒤에도 만료 시점까지 유효할 수 있다.
- 업로드는 MVP에서 API 경유 10MB/25MP 제한, 파일 검사·JPEG 재인코딩 후 S3 저장이다. EXIF GPS는 제거하고 사용자가 동의해 입력한 위치만 공개한다. 대규모 확장 시 S3 임시 prefix 업로드 → SQS 검사 워커 → 공개 승인으로 교체할 수 있다.
- 미공개 사진을 `<img>`로 표시할 때는 인증 헤더를 붙인 fetch 후 Blob URL을 사용한다. 공개 사진은 일반 이미지 URL로 조회할 수 있다.
- 사용자 업로드 사진은 원저작자 소유이며, 서비스에 올렸다는 이유로 CC 라이선스를 부여하지 않는다. DELETE는 공개 중지다. 영구 삭제·보관기간·버전 삭제 정책은 운영 정책 확정 후 추가해야 한다.

## 이미지와 인증서

1. 일반 Dockerfile로 검증한 이미지를 빌드한다.
2. `docker build -f deploy/Dockerfile.aws --build-arg BASE_IMAGE=neareast-photo-mvp-backend:latest -t neareast-photo-aws .`로 공식 RDS CA를 포함한다.
3. 배포 환경과 같은 CPU 아키텍처로 빌드하고 ECR의 고정 태그/digest로 배포한다.
4. RDS 연결은 `NEAREAST_DB_SSL_MODE=verify-full`, 인증서 경로는 템플릿대로 설정한다. CA 교체 시 이미지를 다시 빌드한다.

## 배포 순서

1. VPC, private RDS, private S3, ECR, ECS cluster, ALB/ACM, Secrets Manager, CloudWatch log group을 준비한다.
2. API task role에는 `deploy/s3-task-policy.example.json`의 해당 버킷 prefix 권한만 준다. Execution role에는 이미지 pull·로그·지정 DB secret 조회 권한을 준다.
3. 별도 DB 마이그레이션 계정으로 일회성 ECS task `alembic upgrade head`를 실행하고 종료 코드 0을 확인한다. API 프로세스마다 migration을 실행하지 않는다.
4. 같은 이미지와 S3 설정으로 `python scripts/seed_data.py`를 일회성 실행한다. seed가 포함한 14개 이미지도 S3로 적재된다. 새 release ID는 데이터 보강 배포 단위로 관리한다.
5. DML만 허용한 런타임 DB 계정으로 API 서비스를 배포하고 ALB health path를 `/health/ready`로 설정한다. HTTPS만 외부 공개한다.
6. CORS는 실제 프론트 도메인만 허용한다. API docs는 기본 비공개로 두고 로그인·회원가입·업로드에 WAF rate-based rule을 적용한다. 현재 앱에는 분산 rate limiter가 없다.
7. RDS 자동 백업/PITR, S3 버전·수명주기, 로그 보존기간, 경보를 설정한다. DB에는 한 태스크당 최대 10개 연결이 생기므로 태스크 수와 RDS max_connections를 함께 조정한다.

Secrets Manager 값을 바꾼 후에는 새 ECS 태스크를 배포해야 환경변수가 갱신된다. 비밀번호·Bearer 토큰·본문을 로그에 넣지 않는다. 이 앱은 HTTP access log를 기본 비활성화한다.

운영 출시 전 추가 확인: 도메인/비용, 백업 복구, 업로드 신고/삭제 절차, 이메일 복구, WAF 제한, LLM·경로·행사 데이터 공급자. 현재 서비스 구조를 만들었다는 의미이며 이러한 운영 설정까지 배포 완료된 것은 아니다.

공식 근거: [ECS task IAM role](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/task-iam-roles.html), [S3 presigned URLs](https://docs.aws.amazon.com/AmazonS3/latest/userguide/using-presigned-url.html), [RDS PostgreSQL TLS](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/PostgreSQL.Concepts.General.SSL.html).

## AI 워커 추가

API와 동일 이미지의 독립 ECS 서비스로 `deploy/ecs-worker.example.json`을 사용한다. 명령은 `python -m neareast_api.worker`이며 외부 수신 포트/ALB는 필요 없다. API와 같은 RDS, S3 prefix, IAM 권한을 사용하고 Secrets Manager의 OpenAI·TMAP 키를 주입한다. private subnet에서 NAT 등 외부 HTTPS egress가 있어야 한다. 기본 워커 수는 1이며 작업 lease/행 잠금으로 확장할 수 있다. 운영 알림은 오래된 queued/running 작업, failed 증가, 종료 태스크를 기준으로 별도 구성해야 한다.

마이그레이션 `0002_ai_planning` 완료 후 API와 워커를 배포한다. 자동 사진 분석을 활성화할 때는 사용자 사진의 외부 AI 처리 안내를 프론트에 함께 배포한다. 작업 결과에는 사용자 요청과 사진 추정이 있으므로 DB 접근·보관 정책을 사용자 콘텐츠와 동일하게 적용한다.
