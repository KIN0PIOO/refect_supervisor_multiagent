# Supervisor Multi-Agent Pipeline

Oracle 데이터 이관, MyBatis SQL 변환, SQL 튜닝을 하나의 파이프라인으로 자동화하는 멀티 에이전트 시스템입니다.  
**Supervisor Agent**가 LLM 기반 의사결정으로 3개의 전문 에이전트를 오케스트레이션합니다.

---

## 전체 구조

```
┌─────────────────────────────────────────────────────────────────┐
│                      Supervisor Agent                           │
│        (LLM + ReAct 패턴 · LangGraph 상태 머신)                  │
│                                                                 │
│   DB 폴링 → LLM 판단 → Tool 호출 → 대기 → 반복                   │
└──────────────┬──────────────┬──────────────┬────────────────────┘
               │              │              │
               ▼              ▼              ▼
     ┌──────────────┐ ┌──────────────┐ ┌──────────────┐
     │  Mig Agent   │ │  SQL Agent   │ │ Tuning Agent │
     │ 데이터 이관  │ │  SQL 변환    │ │  SQL 튜닝    │
     └──────┬───────┘ └──────┬───────┘ └──────┬───────┘
            │                │                │
            ▼                ▼                ▼
     NEXT_MIG_INFO    NEXT_SQL_INFO    NEXT_SQL_INFO
     (STATUS:READY)   (STATUS:PASS)   (TUNED_TEST:PASS)
```

---

## Supervisor Agent

> **역할**: DB의 대기 작업을 주기적으로 폴링하고, LLM이 직접 어떤 에이전트를 실행할지 판단합니다.

### 동작 방식

Supervisor는 단순한 스케줄러가 아닌 **LLM이 직접 도구를 선택하는 ReAct 패턴** 오케스트레이터입니다.

```
1. Poll   — NEXT_MIG_INFO, NEXT_SQL_INFO 전체 대기 작업 목록 조회
2. Decide — LLM이 우선순위·상태·제약 조건을 고려해 어떤 Tool을 호출할지 결정
3. Call   — run_data_migration / run_sql_conversion / run_sql_tuning 중 하나 호출
4. Loop   — 더 이상 처리할 작업이 없을 때까지 2-3 반복
5. Wait   — 5초 대기 후 1로 돌아감
```

### 오케스트레이션 규칙 (LLM 시스템 프롬프트)

| 규칙 | 내용 |
|------|------|
| 재시도 제한 | `RETRY >= 3`인 Migration 작업은 건너뜀 |
| 우선순위 | `PRIORITY` 컬럼 오름차순으로 처리 |
| 이관 한도 | 한 사이클에 Migration 작업은 최대 `PLANNER_MAX_MIG_PER_CYCLE`건 |
| 튜닝 직렬화 | Tuning Agent는 한 사이클에 1건만 dispatch (동시 튜닝 방지) |
| 독립 실행 | SQL Agent는 Migration 완료 여부와 무관하게 독립 실행 |
| 종료 | 처리할 작업이 없으면 대기 상태로 전환 |

### 사용 가능한 Tools

```python
run_data_migration(map_id: str)        # Mig Agent 실행
run_sql_conversion(row_id: str)        # SQL Agent 실행
run_sql_tuning(row_ids: list[str])     # Tuning Agent 실행
```

---

## Mig Agent (데이터 이관)

> **역할**: `NEXT_MIG_INFO` 테이블의 대기 작업을 처리해 Oracle 간 데이터를 이관합니다.

### 처리 흐름

```
NEXT_MIG_INFO (STATUS=READY)
        │
        ▼
1. Fetch DDL      — 소스·타겟 테이블 스키마 조회
        │
        ▼
2. Check Deps     — 선행 작업 완료 여부 확인
        │
        ▼
3. Generate SQL   — LLM이 매핑 규칙 기반으로 이관 SQL 생성
        │
        ▼
4. Execute SQL    — Oracle에서 이관 SQL 실행
        │
        ▼
5. Verify         — 소스·타겟 row count 비교 검증
        │
        ▼
NEXT_SQL_INFO 생성 (STATUS=READY) → SQL Agent로 인계
```

### 핵심 동작

- **재시도**: 실패 시 LLM에 오류 피드백 후 재생성, 최대 3회
- **카운터**: 처리 시마다 `BATCH_CNT` 증가
- **결과 상태**: `STATUS` 컬럼에 `PASS` / `FAIL` / `SKIP` 저장
- **연쇄**: 이관 성공 후 `NEXT_SQL_INFO`에 `STATUS='READY'` 행 자동 생성

---

## SQL Agent (SQL 변환)

> **역할**: 레거시 MyBatis SQL을 Oracle 호환 TO-BE SQL로 변환하고 row count 검증을 수행합니다.

### 처리 흐름

```
NEXT_SQL_INFO (STATUS: READY / PENDING / FAIL / NULL)
        │
        ▼
1. Generate TO-BE SQL  — LLM이 FR_SQL_TEXT 또는 EDIT_FR_SQL 기반으로 변환
        │
        ▼
2. Extract Bind Params — SQL 내 바인드 파라미터(:param) 추출
        │
        ▼
3. Generate Bind SQL   — 실제 바인드 값을 가져올 쿼리 생성
        │
        ▼
4. Build Bind Sets     — 대표 테스트 케이스 3개 수집
        │
        ▼
5. Generate Test SQL   — 바인드 셋을 적용한 검증 쿼리 생성
        │
        ▼
6. Execute & Validate  — 원본 SQL vs TO-BE SQL row count 비교
        │
        ▼
STATUS=PASS, TUNED_TEST=READY → Tuning Agent로 인계
```

### 핵심 동작

- **RAG 미사용**: 기본 변환만 수행 (튜닝 룰 적용 없음)
- **결과 컬럼**: `TO_SQL_TEXT`, `STATUS`, `TUNED_TEST`, `BIND_SQL`, `BIND_SET`
- **검증 기준**: 원본 SQL과 TO-BE SQL의 row count 일치 여부
- **독립 실행**: Migration 결과와 무관하게 `NEXT_SQL_INFO` 상태만 보고 실행

---

## Tuning Agent (SQL 튜닝)

> **역할**: RAG(검색 증강 생성)로 관련 튜닝 룰을 조회해 TO-BE SQL의 성능을 최적화합니다.

### 처리 흐름

```
NEXT_SQL_INFO (TUNED_TEST: READY / FAIL, BATCH_CNT < 30)
        │
        ▼
1. Retrieve Rules  — FAISS 임베딩으로 tobe_rule_catalog에서 관련 룰 Top-K 조회
        │
        ▼
2. Tune SQL        — LLM이 룰을 적용해 TO_SQL_TEXT → 튜닝 SQL 생성
        │
        ▼
3. Generate Test   — 튜닝 SQL 검증용 쿼리 생성
        │
        ▼
4. Execute & Validate — TO_SQL_TEXT vs TUNED_SQL row count 비교
        │
        ▼
TUNED_SQL 저장, TUNED_TEST = PASS / FAIL
```

### 핵심 동작

- **RAG 엔진**: FAISS CPU 인덱스 + `BAAI/bge-m3` 임베딩 모델
- **멀티 이터레이션**: `TOBE_SQL_TUNING_MAX_ITERATIONS >= 2`이면 직전 튜닝 결과를 다음 반복 입력으로 사용
- **재시도 기준**: `BATCH_CNT < 30`인 `FAIL` 작업은 다음 사이클에서 재시도
- **직렬 실행**: Supervisor가 한 사이클에 1건만 dispatch
- **결과 컬럼**: `TUNED_SQL`, `TUNED_TEST`, `BLOCK_RAG_CONTENT`

---

## DB 상태 흐름

```
NEXT_MIG_INFO                       NEXT_SQL_INFO
─────────────                       ─────────────
STATUS=READY                        (Mig Agent가 생성)
   │                                STATUS=READY
   │  Mig Agent                        │
   ▼                                   │  SQL Agent
STATUS=PASS  ─────────────────────►    ▼
                                    STATUS=PASS
                                    TUNED_TEST=READY
                                       │
                                       │  Tuning Agent
                                       ▼
                                    TUNED_TEST=PASS
                                    TUNED_SQL 저장
```

### 주요 컬럼

| 컬럼 | 관리 에이전트 | 설명 |
|------|-------------|------|
| `STATUS` | SQL Agent | TO-BE SQL 검증 결과 (`PASS` / `FAIL`) |
| `TO_SQL_TEXT` | SQL Agent | 변환된 TO-BE SQL |
| `BIND_SQL` | SQL Agent | 바인드 값 추출 SQL |
| `BIND_SET` | SQL Agent | 테스트용 바인드 값 JSON |
| `TUNED_SQL` | Tuning Agent | 최종 튜닝 SQL |
| `TUNED_TEST` | Tuning Agent | 튜닝 상태 (`READY` / `PASS` / `FAIL`) |
| `BLOCK_RAG_CONTENT` | Tuning Agent | 프롬프트에 사용된 RAG 룰 JSON |
| `BATCH_CNT` | SQL·Tuning Agent | 처리 횟수 (30 초과 시 재시도 중단) |

---

## 프론트엔드 (Streamlit 대시보드)

Streamlit 기반 웹 UI로 에이전트 실행 현황을 실시간으로 모니터링하고 제어합니다.

### 페이지 구성

| 페이지 | 설명 |
|--------|------|
| **Dashboard** | 전체 현황 요약 + AI 챗봇 (자연어로 DB 조회) |
| **Mig Agent Monitor** | Migration 작업 목록·상태·SQL 로그 조회 |
| **SQL Agent Monitor** | SQL 변환 작업·생성된 TO-BE SQL·바인드 정보 조회 |
| **Tuning Agent Monitor** | 튜닝 진행 현황·적용된 RAG 룰 조회 |
| **Job Detail** | 개별 작업 상세 정보 (SQL 전문·바인드 셋·오류 내역) |
| **RAG Rule Manager** | 튜닝 룰 카탈로그 업로드·편집 |
| **System Health** | DB 연결·LLM 연결·테이블 상태 점검 |
| **Settings** | 환경 변수 관리 및 에이전트 프로세스 재시작 |

### 에이전트 제어 (사이드바)

```
[Start]  — main.py 서브프로세스 실행
[Pause]  — runtime/agent.pause 플래그 생성 (일시 정지)
[Resume] — 플래그 삭제 (재개)
[Stop]   — SIGTERM 전송 (종료)
```

---

## 기술 스택

| 영역 | 기술 |
|------|------|
| 언어 | Python 3.8+ |
| 멀티 에이전트 | LangGraph 0.2+ (상태 그래프) |
| LLM | LangChain + OpenAI / Anthropic (설정 가능) |
| 벡터 DB | FAISS CPU (RAG 임베딩) |
| 데이터베이스 | Oracle DB (oracledb 2.1+, Thick/Thin 모드) |
| 프론트엔드 | Streamlit 1.35+ |
| 데이터 처리 | Pandas 2.0+, Plotly 5.18+ |
| 스케줄링 | APScheduler 3.10+ |
| 설정 관리 | python-dotenv |

---

## 설치 및 실행

### 1. 의존성 설치

```bash
pip install -r requirements.txt
```

### 2. 환경 변수 설정

`.env` 파일을 생성하고 아래 값을 입력합니다.

```env
# Oracle DB
DB_USER=
DB_PASS=
DB_HOST=localhost
DB_PORT=1521
DB_SID=xe
ORACLE_CLIENT_PATH=          # Thick 모드 사용 시 Oracle Client 경로

# 대상 테이블
MAPPING_RULE_TABLE=NEXT_MIG_INFO
MAPPING_RULE_DETAIL_TABLE=NEXT_MIG_INFO_DTL
RESULT_TABLE=NEXT_SQL_INFO

# LLM (openai 또는 anthropic)
LLM_PROVIDER=openai
LLM_API_KEY=
LLM_MODEL=gpt-4o-mini
LLM_BASE_URL=                # 커스텀 엔드포인트 사용 시
LLM_MAX_TOKENS=4096

# RAG 임베딩
RAG_EMBED_BASE_URL=
RAG_EMBED_API_KEY=
RAG_EMBED_MODEL=BAAI/bge-m3
TOBE_RULE_CATALOG_PATH=data/rag/tobe_rule_catalog.json
TOBE_SQL_TUNING_TOP_K=3
TOBE_SQL_TUNING_MAX_ITERATIONS=1

# Supervisor 설정
PLANNER_MAX_MIG_PER_CYCLE=5
```

### 3. 에이전트 실행

```bash
python main.py
```

### 4. 대시보드 실행

```bash
streamlit run app/app.py
```

---

## 프로젝트 구조

```
.
├── main.py                        # 에이전트 시스템 진입점
├── requirements.txt
├── app/                           # Streamlit 대시보드
│   ├── app.py
│   ├── pages/                     # 모니터링·관리 페이지
│   └── utils/                     # DB 조회·에이전트 제어 유틸
└── server/
    ├── agents/
    │   ├── supervisor/            # Supervisor Agent (LangGraph ReAct)
    │   ├── migration/             # Mig Agent
    │   ├── sql_conversion/        # SQL Agent
    │   └── sql_tuning/            # Tuning Agent
    ├── services/
    │   ├── migration/             # 이관 비즈니스 로직
    │   └── sql/                   # SQL 변환·튜닝 파이프라인
    ├── repositories/              # DB 접근 레이어
    ├── core/                      # DB 연결·LLM 클라이언트·로거
    ├── tools/                     # Supervisor Tool 정의
    └── config/
        ├── settings.py
        └── prompts/               # LLM 프롬프트 템플릿 (JSON)
```
