# tekken8_analyzer

PC 게임 메모리 연결 없이도 독립적으로 철권 8(Tekken 8) 리플레이 데이터를 저장·분류·분석할 수 있는 **코어 분석 엔진**, **데스 매치 패턴 적응 분석기**, **레오(Leo) 프레임 데이터베이스** 및 **CLI 리포트 도구** 프로젝트입니다.  
Python 3.12 표준 라이브러리(`sqlite3`, `json`, `pathlib`, `urllib`, `html.parser`, `argparse`)와 `pytest`만으로 동작하도록 설계되었습니다.

## 디렉토리 구조

```text
tekken8_analyzer/
├── data/
│   ├── schema.sql                  # SQLite3 테이블 및 제약 조건 정의 (matches, raw_frames, turn_events)
│   ├── leo_tactical_overrides.json # 비정형 전술 속성(CW/CCW 추적·약점, 난이도, 기술명) 오버라이드
│   ├── leo_moves.json              # Wavu Wiki/TekkenDocs 원천 데이터와 전술 속성이 병합된 레오 DB (18종)
│   └── leo_moves_meta.json         # 프레임 데이터 동기화 소스 URL, 패치 버전, 동기화 시각 메타데이터
├── db/
│   ├── __init__.py
│   └── database.py                 # SQLite3 초기화(init_db) 및 CRUD 헬퍼 함수
├── parser/
│   ├── __init__.py
│   ├── move_classifier.py          # 기술 전술군 분류, 난이도 필터, CW/CCW 횡신 카운터 및 방어 추천
│   └── turn_extractor.py           # 60fps raw_frames 중복/히트스톱 제거 및 turn_events 변환 파서
├── analyzer/
│   ├── __init__.py
│   ├── core_engine.py              # 유리 프레임 eDMG 계산, 딜캐 누락 탐지, 리즈닝 감사 엔진
│   ├── deathmatch_analyzer.py      # 데스 매치 초·후반 패턴 고착 탐지 및 최근 반응 기반 역파훼 추천
│   └── report_generator.py         # 레오 전술 치트시트 및 매치 분석 마크다운 리포트 생성기
├── scripts/
│   ├── __init__.py
│   └── sync_frame_data.py          # Wavu Wiki(1순위) / TekkenDocs(2순위) 기반 레오 프레임 데이터 동기화
├── tests/
│   ├── __init__.py
│   ├── test_phase1.py              # Phase 1 코어 엔진 및 DB 제약 검증 pytest 단위 테스트
│   ├── test_sync_frame_data.py     # 로컬 HTML/JSON fixture 기반 오프라인 동기화·병합 단위 테스트
│   └── test_phase2.py              # Phase 2 턴 추출, 데스 매치 분석, 리포트 및 CLI 테스트
├── cli.py                          # 레오 치트시트 및 6판 데스 매치 시뮬레이션 리포트 CLI
└── README.md
```

## 핵심 모듈 요약

### 1. `data/` & `db/`
- **`data/schema.sql`**: `matches`, `raw_frames`, `turn_events` 테이블을 정의합니다. 동일 매치 내 프레임 중복 저장을 방지하기 위해 `raw_frames`에 `UNIQUE(match_id, game_frame_count)` 제약을 적용했습니다.
- **`db/database.py`**: `init_db(db_path)`를 통해 외래키(`PRAGMA foreign_keys = ON`)를 활성화하고 스키마를 초기화합니다.
- **`data/leo_tactical_overrides.json` & `data/leo_moves.json`**: 레오의 실전 주력기(원투 `1,2`, 왼어퍼 `df+1`, 좌장 `b+1+4`, 중단 호밍기 `df+3`, 하단 견제 `db+4`, 오른어퍼 `df+2`, 컷킥 `uf+4`, 무릎 `f+4`, 파황권 `b+1,4`, 질풍권 `ff+2`, 파산고 `qcf+1`, 숄더 `f+1+2`, 기상 `ws+4,1+2`, 기상 어퍼 `ws+2`, 쌍장(파워 크러시) `1+2` 등 총 18개)의 신뢰 소스 프레임 데이터와 전술 속성을 병합해 저장합니다.

### 2. `parser/`
- **`move_classifier.py`**: 기술을 7개 전술 기능군으로 분류(`classify_move`), 실행 난이도 필터링(`filter_practical_moves`), CW/CCW 횡신 추적기 추천(`recommend_step_counter`), 방어 횡신 추천(`recommend_defensive_step`)을 제공합니다.
- **`turn_extractor.py`**: `extract_turns(raw_frames, moves_map)`로 `game_frame_count` 오름차순 정렬 및 중복 제거, 히트스톱 정지 구간 제외, 경계 프레임 기반 `frame_adv = p2_rem_recovery - p1_rem_recovery` 역산 후 `turn_events`로 변환합니다.

### 3. `analyzer/`
- **`core_engine.py`**: `+1~+9` 유리 프레임 기대 대미지(`calculate_advantage_ev`), `-10F` 이하 가드 후 딜캐 누락(`detect_missed_punishes`), 리즈닝 감사(`audit_reasoning`)를 수행합니다.
- **`deathmatch_analyzer.py`**: `analyze_adaptation`으로 데스 매치 초반/후반 적중률 변화와 15%p 이상 하락 기능군(`stagnated_buckets`)을 탐지하고, `recommend_counter_adjustment`로 최근 교전 반응(50% 이상 편향 시 CW/CCW/개기기/서서 가드)에 맞춘 역파훼 기술을 추천합니다.
- **`report_generator.py`**: `generate_static_leo_cheatsheet`와 `generate_match_report`를 통해 자세 이행(`KNK`/`BOK`)·`Heat Engager` 비고가 포함된 마크다운 치트시트와 종합 분석 리포트를 생성합니다.

### 4. `scripts/sync_frame_data.py` (프레임 데이터 동기화)
- 1순위 Wavu Wiki(Cargo API → HTML movelist 폴백), 2순위 TekkenDocs API 순으로 레오 프레임 데이터를 조회해 `data/leo_tactical_overrides.json`과 커맨드 기준으로 병합합니다.
- 동기화 결과는 `data/leo_moves.json`에 저장되며, 출처 URL·패치 버전·동기화 시각은 `data/leo_moves_meta.json`에 기록됩니다.

```bash
python3 scripts/sync_frame_data.py
```

## CLI 사용법

```bash
# 레오 실전 전술 치트시트 출력 (실전 난이도 3 이하 필터링)
python3 cli.py cheatsheet

# 시뮬레이션된 6판 데스 매치 raw_frames -> SQLite 적재 -> 종합 분석 리포트 출력
python3 cli.py demo
```

## 테스트 실행 방법

프로젝트 루트 디렉토리(`/home/antigravity/Rainyzoo/tekken8_analyzer`)에서 아래 명령을 실행합니다.

```bash
pytest -v
```