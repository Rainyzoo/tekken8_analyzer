# tekken8_analyzer

PC 게임 메모리 연결 없이도 독립적으로 철권 8(Tekken 8) 리플레이 데이터를 저장·분류·분석할 수 있는 **Phase 1 코어 분석 엔진** 및 **레오(Leo) 프레임 데이터베이스** 프로젝트입니다.  
Python 3.12 표준 라이브러리(`sqlite3`, `json`, `pathlib`)와 `pytest`만으로 동작하도록 설계되었습니다.

## 디렉토리 구조

```text
tekken8_analyzer/
├── data/
│   ├── schema.sql          # SQLite3 테이블 및 제약 조건 정의 (matches, raw_frames, turn_events)
│   └── leo_moves.json      # 철권 8 레오(Leo) 주력기 18종 프레임 및 횡신 메타데이터
├── db/
│   ├── __init__.py
│   └── database.py         # SQLite3 초기화(init_db) 및 CRUD 헬퍼 함수
├── parser/
│   ├── __init__.py
│   └── move_classifier.py  # 기술 전술군 분류, 난이도 필터, CW/CCW 횡신 카운터 및 방어 추천
├── analyzer/
│   ├── __init__.py
│   └── core_engine.py      # 유리 프레임 eDMG 계산, 딜캐 누락 탐지, 리즈닝 감사 엔진
├── tests/
│   ├── __init__.py
│   └── test_phase1.py      # Phase 1 전체 기능 및 DB 제약 검증 pytest 단위 테스트
└── README.md
```

## 핵심 모듈 요약

### 1. `data/` & `db/`
- **`data/schema.sql`**: `matches`, `raw_frames`, `turn_events` 테이블을 정의합니다. 동일 매치 내 프레임 중복 저장을 방지하기 위해 `raw_frames`에 `UNIQUE(match_id, game_frame_count)` 제약을 적용했습니다.
- **`db/database.py`**: `init_db(db_path)`를 통해 외래키(`PRAGMA foreign_keys = ON`)를 활성화하고 스키마를 초기화합니다.
- **`data/leo_moves.json`**: 레오의 실전 주력기(원투 `1,2`, 왼어퍼 `df+1`, 좌장 `b+1+4`, 중단 호밍기 `df+3`, 하단 견제 `db+4`, 오른어퍼 `df+2`, 컷킥 `uf+4`, 무릎 `f+4`, 파황권 `b+1,4`, 질풍권 `ff+2`, 파산고 `qcf+1`, 파워 크러시 `f+1+2`, 기상 `ws+4,1+2`, 기상 어퍼 `ws+2`, 쌍장 `1+2` 등 총 18개)의 발동, 판정, 가드/히트/카운터 프레임, CW/CCW 추적 및 약점, 실행 난이도를 포함합니다.

### 2. `parser/move_classifier.py`
- `classify_move(move)`: 기술을 7개 전술 기능군(`fast_poke`, `homing`, `evasive_armor`, `low_poke`, `mid_poke`, `heavy_mixup`, `other`)으로 분류합니다.
- `filter_practical_moves(moves, max_difficulty=3)`: 실행 난이도 기준 실전용 기술을 필터링합니다.
- `recommend_step_counter(moves, target_step_dir, max_startup=18)`: 상대의 시계(`cw`)/반시계(`ccw`) 횡신을 잡는 발동 빠른 추적기를 추천합니다.
- `recommend_defensive_step(frame_adv, opp_move)`: 불리 프레임과 상대 기술의 횡 약점을 조합해 `sidestep_cw`, `sidestep_ccw`, `step_guard`, `guard_only` 중 방어 선택지를 제시합니다.

### 3. `analyzer/core_engine.py`
- `calculate_advantage_ev(events, moves_map)`: 유리 프레임(`+1 ~ +9`) 턴을 전술 기능군별로 집계하여 `count`, `pick_rate(%)`, `success_rate(%)`, `edmg`(평균 순대미지)를 산출합니다.
- `detect_missed_punishes(events, moves_map)`: 가드 후 상대 불리 프레임이 `-10` 이하일 때 무대응 또는 발동이 느린 기술 입력으로 인한 딜레이 캐치 누락을 탐지합니다.
- `audit_reasoning(events, moves_map)`: 각 턴의 선택에 대해 `unjustified_risk`, `autopilot_repeat`, `valid_read` 판정과 추론 의도(`inferred_intent`)를 평가합니다.

## 테스트 실행 방법

프로젝트 루트 디렉토리(`/home/antigravity/Rainyzoo/tekken8_analyzer` 또는 저장소 루트)에서 아래 명령을 실행합니다.

```bash
pytest -v
```

또는 Python 모듈 실행 방식으로도 동일하게 검증할 수 있습니다.

```bash
python3 -m pytest -v
```