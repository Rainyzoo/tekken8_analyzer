# tekken8_analyzer

PC 게임 메모리 연결 없이도 독립적으로 철권 8(Tekken 8) 리플레이 데이터를 저장·분류·분석할 수 있는 **Phase 1 코어 분석 엔진** 및 **레오(Leo) 프레임 데이터베이스** 프로젝트입니다.  
Python 3.12 표준 라이브러리(`sqlite3`, `json`, `pathlib`)와 `pytest`만으로 동작하도록 설계되었습니다.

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
│   └── move_classifier.py          # 기술 전술군 분류, 난이도 필터, CW/CCW 횡신 카운터 및 방어 추천
├── analyzer/
│   ├── __init__.py
│   └── core_engine.py              # 유리 프레임 eDMG 계산, 딜캐 누락 탐지, 리즈닝 감사 엔진
├── scripts/
│   ├── __init__.py
│   └── sync_frame_data.py          # Wavu Wiki(1순위) / TekkenDocs(2순위) 기반 레오 프레임 데이터 동기화
├── tests/
│   ├── __init__.py
│   ├── test_phase1.py              # Phase 1 전체 기능 및 DB 제약 검증 pytest 단위 테스트
│   └── test_sync_frame_data.py     # 로컬 HTML/JSON fixture 기반 오프라인 동기화·병합 단위 테스트
└── README.md
```

## 핵심 모듈 요약

### 1. `data/` & `db/`
- **`data/schema.sql`**: `matches`, `raw_frames`, `turn_events` 테이블을 정의합니다. 동일 매치 내 프레임 중복 저장을 방지하기 위해 `raw_frames`에 `UNIQUE(match_id, game_frame_count)` 제약을 적용했습니다.
- **`db/database.py`**: `init_db(db_path)`를 통해 외래키(`PRAGMA foreign_keys = ON`)를 활성화하고 스키마를 초기화합니다.
- **`data/leo_tactical_overrides.json` & `data/leo_moves.json`**: 레오의 실전 주력기(원투 `1,2`, 왼어퍼 `df+1`, 좌장 `b+1+4`, 중단 호밍기 `df+3`, 하단 견제 `db+4`, 오른어퍼 `df+2`, 컷킥 `uf+4`, 무릎 `f+4`, 파황권 `b+1,4`, 질풍권 `ff+2`, 파산고 `qcf+1`, 숄더 `f+1+2`, 기상 `ws+4,1+2`, 기상 어퍼 `ws+2`, 쌍장(파워 크러시) `1+2` 등 총 18개)의 신뢰 소스 프레임 데이터와 전술 속성을 병합해 저장합니다.

### 2. `parser/move_classifier.py`
- `classify_move(move)`: 기술을 7개 전술 기능군(`fast_poke`, `homing`, `evasive_armor`, `low_poke`, `mid_poke`, `heavy_mixup`, `other`)으로 분류합니다.
- `filter_practical_moves(moves, max_difficulty=3)`: 실행 난이도 기준 실전용 기술을 필터링합니다.
- `recommend_step_counter(moves, target_step_dir, max_startup=18)`: 상대의 시계(`cw`)/반시계(`ccw`) 횡신을 잡는 발동 빠른 추적기를 추천합니다.
- `recommend_defensive_step(frame_adv, opp_move)`: 불리 프레임과 상대 기술의 횡 약점을 조합해 `sidestep_cw`, `sidestep_ccw`, `step_guard`, `guard_only` 중 방어 선택지를 제시합니다.

### 3. `analyzer/core_engine.py`
- `calculate_advantage_ev(events, moves_map)`: 유리 프레임(`+1 ~ +9`) 턴을 전술 기능군별로 집계하여 `count`, `pick_rate(%)`, `success_rate(%)`, `edmg`(평균 순대미지)를 산출합니다.
- `detect_missed_punishes(events, moves_map)`: 가드 후 상대 불리 프레임이 `-10` 이하일 때 무대응 또는 발동이 느린 기술 입력으로 인한 딜레이 캐치 누락을 탐지합니다.
- `audit_reasoning(events, moves_map)`: 각 턴의 선택에 대해 `unjustified_risk`, `autopilot_repeat`, `valid_read` 판정과 추론 의도(`inferred_intent`)를 평가합니다.

### 4. `scripts/sync_frame_data.py` (프레임 데이터 동기화)
- 1순위 Wavu Wiki(Cargo API → HTML movelist 폴백), 2순위 TekkenDocs API 순으로 레오 프레임 데이터를 조회해 `data/leo_tactical_overrides.json`과 커맨드 기준으로 병합합니다.
- 동기화 결과는 `data/leo_moves.json`에 저장되며, 출처 URL·패치 버전·동기화 시각은 `data/leo_moves_meta.json`에 기록됩니다.

```bash
python3 scripts/sync_frame_data.py
```

## 테스트 실행 방법

프로젝트 루트 디렉토리(`/home/antigravity/Rainyzoo/tekken8_analyzer`)에서 아래 명령을 실행합니다.

```bash
pytest -v
```