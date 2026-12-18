# tekken8_analyzer

PC 게임 메모리 연결 없이도 독립적으로 철권 8(Tekken 8) 리플레이 데이터를 저장·분류·분석할 수 있는 **코어 분석 엔진**, **데스 매치 패턴 적응 분석기**, **레오(Leo) 프레임 데이터베이스** 및 **CLI 리포트 도구** 프로젝트입니다.  
Python 3.12 표준 라이브러리(`sqlite3`, `json`, `pathlib`, `urllib`, `html.parser`, `argparse`)와 `pytest`만으로 동작하도록 설계되었습니다.

## 디렉토리 구조

```text
tekken8_analyzer/
├── data/
│   ├── schema.sql                  # SQLite3 테이블 및 제약 조건 정의 (matches, raw_frames, turn_events, online_matches, move_evasion_notes)
│   ├── leo_tactical_overrides.json # 비정형 전술 속성(자세/딜캐 가능 여부/CW·CCW 추적·약점, 난이도) 오버라이드
│   ├── leo_moves.json              # Wavu Wiki/TekkenDocs 원천 데이터와 전술 속성이 병합된 레오 DB (25종)
│   ├── leo_moves_meta.json         # 프레임 데이터 동기화 소스 URL, 패치 버전, 동기화 시각 메타데이터
│   ├── leo_game_move_ids.json      # 연습 모드 실측 Tekken 8 내부 move_id 매핑 (sync_frame_data.py로 덮어쓰지 않음)
│   ├── jin_moves.json              # Wavu Wiki 기준 진(Jin) 딜캐 가능 기술(-10F↓) 100% 전수 + 핵심 주력기 DB (110종)
│   ├── jin_moves_meta.json         # 진 프레임 데이터 동기화 메타 및 딜캐 프레임 구간별 통계
│   ├── jin_game_move_ids.json      # 연습 모드 실측 진(Jin) 내부 move_id 매핑 템플릿
│   └── memory_offsets.ini          # T8-FrameOfDestruction 기반 Tekken 8 읽기 전용 메모리 오프셋
├── db/
│   ├── __init__.py
│   └── database.py                 # SQLite3 초기화(init_db)·자동 마이그레이션, 리플레이·온라인 전적·캐릭터별 move_id 매핑 CRUD
├── parser/
│   ├── __init__.py
│   ├── move_classifier.py          # 캐릭터별 기술/실측 ID 로더, 연타 1타 충돌 해소, 전술군 분류, CW/CCW 횡신 카운터
│   └── turn_extractor.py           # 60fps raw_frames 중복/히트스톱/가드 자세/p2_move_id 추출 및 turn_events 변환 파서
├── analyzer/
│   ├── __init__.py
│   ├── core_engine.py              # 유리 프레임 eDMG 계산, 상대 기술명 매칭 딜캐 누락 탐지, 리즈닝 감사 엔진
│   ├── deathmatch_analyzer.py      # 데스 매치 초·후반 패턴 고착 탐지 및 최근 반응 기반 역파훼 추천
│   ├── matchup_analyzer.py         # Wavu Wank 기반 캐릭터별 승률, 취약 매치업 Top N, 연전(1/2/3판+) 적응력 분석
│   ├── matchup_prep.py             # Wavu Wiki(tracksLeft/Right·notes SS/SW) + Okizeme.gg 영상 연동 실전 파훼표 생성기
│   ├── usage_profiler.py           # raw_frames 기준 P1/P2 기술 사용 빈도·연타 1타 중복 해소·미등록 move_id 탐지기
│   └── report_generator.py         # 레오 전술 치트시트(일반/CH 분리 비고, 정밀 딜캐) 및 P1+P2 매치 분석 리포트 생성기
├── docs/
│   └── phase2_memory_research.md   # Phase 2 외부 읽기 전용 메모리 로거를 위한 T8-FrameOfDestruction 오프셋 조사
├── tracker/
│   ├── __init__.py
│   └── wavu_wank_client.py         # Wavu Wank PS5 Tekken Fight ID 전적·레이팅(μ, σ²) 조회 및 파싱 클라이언트
├── ui/
│   ├── __init__.py
│   ├── server.py                   # Python 표준 라이브러리 ThreadingHTTPServer 기반 로컬 API(/api/replay/analyze 등)·캐릭터별 매핑 서버
│   └── static/
│       ├── index.html              # 4탭 실전 파훼표·표기법 레전드·전적·레오 치트시트·P1/P2 리플레이 빈도/매핑 단일 페이지 UI
│       ├── styles.css              # 외부 CDN 없는 다크 테마 실전용 스타일시트
│       └── app.js                  # Okizeme 540p 영상, 파훼표/치트시트 빠른 필터, P1/P2 사용 빈도 바 차트 & move_id 매핑
├── collector/
│   ├── __init__.py
│   ├── offsets.py                  # memory_offsets.ini 16진수 파싱, GitHub 동기화, .bak 백업 갱신
│   ├── memory_reader.py            # Windows ReadProcessMemory 읽기 전용 리더, PE 버전 체크, 포인터 체인 진단, opponent_side 안전 검증
│   ├── offset_finder.py            # 패치 대응 읽기 전용 오프셋 자동 탐색기 (AoB .text 스캔 + 라이브 링버퍼 스캔)
│   ├── calibrator.py               # 연습 모드 레오/상대(진 등) 대화형 move_id 캘리브레이터 (--punishable-only, 비공격/<=2F 필터)
│   └── recorder.py                 # 실시간 P1/P2 move_id 프로브(--p2-char/--raw/--debug), 포인터 진단, 60Hz SQLite 녹화기
├── scripts/
│   ├── __init__.py
│   └── sync_frame_data.py          # Wavu Wiki/TekkenDocs 레오 및 상대(--char Jin 딜캐기 100% 전수) 프레임 데이터 동기화
├── tests/
│   ├── __init__.py
│   ├── test_phase1.py              # Phase 1 코어 엔진 및 DB 제약 검증 pytest 단위 테스트
│   ├── test_sync_frame_data.py     # 로컬 HTML/JSON fixture 기반 오프라인 동기화·병합 단위 테스트
│   ├── test_phase2.py              # Phase 2 턴 추출, 데스 매치 분석, 리포트 및 CLI 테스트
│   ├── test_phase3.py              # Phase 3/3.5/3.6 자세별 딜캐·Wavu Wank 매치업 트래커 테스트
│   ├── test_phase3_7.py            # Phase 3.7 사거리 필터 및 문맥·결과 교차 리즈닝 감사 테스트
│   ├── test_phase4a.py             # Phase 4-A 레오 데이터 보정 및 Okizeme 연동 파훼표(prep) 테스트
│   ├── test_phase4b_ui.py          # Phase 4-B 로컬 웹 GUI 서버·API 캐시·보안·UI CLI 테스트
│   ├── test_phase4c.py             # Phase 4-C ws+1+2, 프레임 풀이, SS/SW 파싱, 실측 태깅 DB/API 테스트
│   ├── test_phase4d.py             # Phase 4-D 기술 사용 빈도 프로파일러, 미등록 move_id 매핑 및 UI 필터 테스트
│   ├── test_phase5a_probe.py       # Phase 5-A 읽기 전용 메모리 프로브 및 리플레이 녹화기 테스트
│   ├── test_phase5b_offset_finder.py # Phase 5-B PE 버전 불일치 감지 및 읽기 전용 오프셋 탐색기 테스트
│   ├── test_phase5c_calibration.py # Phase 5-C 레오 move_id 캘리브레이션, 비공격/1-2F 노이즈 필터, opponent_side 안전 검증 테스트
│   ├── test_phase5d_jin_punish.py  # Phase 5-D 진 딜캐 가능 기술 100% 전수 수록, 레오 기상/서서 반격, calibrate-opponent 테스트
│   └── test_phase5e_opponent_analysis.py # Phase 5-E P2 상대 기술 빈도/놓친 딜캐 기술명, 캐릭터별 매핑 분리, 연타 1타 중복 해소 테스트
├── cli.py                          # 치트시트, 데모, sync-wank, matchups, prep, ui, probe, calibrate-leo, calibrate-opponent, find-offsets, record CLI
└── README.md
```

## 핵심 모듈 요약

### 1. `data/` & `db/`
- **`data/schema.sql`**: `matches`, `raw_frames`, `turn_events`(`guard_stance`, `p2_move_id` 포함), `online_matches`, `move_evasion_notes`(사용자 실측 `SSR/SWR/SSL/SWL` 영구 저장), `custom_move_mappings`(캐릭터별 미등록 `move_id` 커스텀 매핑, `UNIQUE(character, move_id)`) 테이블을 정의합니다. 동일 매치 내 프레임 중복 저장 방지를 위해 `raw_frames`에 `UNIQUE(match_id, game_frame_count)` 제약을 적용했습니다.
- **`db/database.py`**: `init_db(db_path)`로 외래키(`PRAGMA foreign_keys = ON`)와 스키마를 초기화하고, 구버전 `tekken8.db`의 `custom_move_mappings`/`turn_events`를 데이터 손실 없이 자동 마이그레이션합니다. `upsert_online_match` / `get_online_matches`, `get_evasion_notes` / `upsert_evasion_note` / `delete_evasion_note`, 캐릭터 분리형 `get_custom_move_mappings` / `list_custom_move_mappings` / `upsert_custom_move_mapping` / `delete_custom_move_mapping`을 제공합니다.
- **`data/leo_tactical_overrides.json` & `data/leo_moves.json`**: 레오의 실전 주력기 및 핵심 딜캐기(`1,4`, `2,2`, `uf+1,2`, `f+2,2`, `b+2,1+2`, 13F 기상 딜캐 `ws+1+2` 늑고고, 16F 원거리 딜캐·히트 인게이저 `db+2,4` 배참권용각 등 총 25개)의 원천 프레임 수치(`on_hit_raw`, `on_ch_raw`, `damage`), `stance`(`standing`/`ws`), `can_punish`, `max_reach`, `tracking_source`(`wavu_wiki`/`manual_override`)를 병합해 저장합니다.

### 2. `parser/`
- **`move_classifier.py`**: 캐릭터별 프레임/실측 ID 로더(`load_character_moves`, `load_character_game_move_ids`, `build_character_moves_map`), 연타 1타 공유 충돌 해소(`build_moves_map`, `extract_string_sequences`), 7개 전술 기능군 분류(`classify_move`), 실행 난이도 필터링(`filter_practical_moves`), CW/CCW 횡신 추적기 추천(`recommend_step_counter`), 방어 횡신 추천(`recommend_defensive_step`)을 제공합니다.
- **`turn_extractor.py`**: `extract_turns(raw_frames, moves_map)`로 `game_frame_count` 오름차순 정렬 및 중복 제거, 히트스톱 정지 구간 제외, `FLAG_CROUCH` 기반 `guard_stance` 및 가드된 상대 기술 `p2_move_id` 판별, 경계 프레임 `frame_adv = p2_rem_recovery - p1_rem_recovery` 역산 후 `turn_events`로 변환합니다.

### 3. `analyzer/` & `tracker/`
- **`core_engine.py`**: `+1~+9` 유리 프레임 기대 대미지(`calculate_advantage_ev`), 사거리·자세·상대 앉아 회복·상대 기술명(`opponent_move_command`, `recommended_leo_punish`)을 반영한 `-10F` 이하 가드 후 딜캐 누락(`evaluate_punish_opportunities`/`detect_missed_punishes`), 문맥·결과 교차 리즈닝 감사(`audit_reasoning`)를 수행합니다.
- **`deathmatch_analyzer.py`**: `analyze_adaptation`으로 데스 매치 초반/후반 적중률 변화와 15%p 이상 하락 기능군(`stagnated_buckets`)을 탐지하고, `recommend_counter_adjustment`로 최근 교전 반응(50% 이상 편향 시 CW/CCW/개기기/서서 가드)에 맞춘 역파훼 기술을 추천합니다.
- **`usage_profiler.py`**: `analyze_move_usage`로 `raw_frames` 기준 P1(레오) 및 P2(상대 `opponent_usage`) 기술 발동 횟수·비중, 연타 `[1타 -> 2타]` 중복 집계 해소, `turns` 결합 효율, 상대 캐릭터별 TOP 5, DB 미등록 `move_id` 샘플 프레임을 추출합니다.
- **`report_generator.py`**: `generate_static_leo_cheatsheet`와 `generate_match_report`를 통해 일반 히트/CH(`on_hit_raw`/`on_ch_raw`)가 분리된 비고, 상대 기술명이 병기된 딜캐 누락 표(`Jin d+2 (-14F) 가드 후 딜캐 누락`), P1/P2 기술 사용 빈도 TOP 10 & 미등록 `move_id` 섹션을 포함한 종합 매치 리포트를 생성합니다.
- **`tracker/wavu_wank_client.py`**: `normalize_fight_id`, `parse_wank_payload`, `fetch_player_history`로 Wavu Wank(`wank.wavu.wiki`)의 PS5 Tekken Fight ID 플레이어 레이팅(`μ`, `σ²`) 및 온라인 매치 전적을 수집·파싱합니다.
- **`analyzer/matchup_analyzer.py`**: `analyze_matchups`와 `generate_matchup_report`로 캐릭터별 승률, 공동 순위를 포함한 취약 매치업 Top N, 상대 레이팅 5구간 손익(`Δμ`), 최근 N전 vs 전체·시간순 구간 추세, 풀세트(3:2 / 2:3) 클러치 승률, 동일 상대 연전(1판차 vs 2판차 vs 3판차+) 적응력을 분석합니다.
- **`analyzer/matchup_prep.py`**: `fetch_opponent_moves`, `fetch_okizeme_videos`, `infer_sidestep_info`, `explain_frame_notation`, `build_matchup_prep`, `render_matchup_prep_markdown`으로 상대 기술의 한글 판정/타수·시각 단서·프레임 기호 한글 풀이·SS/SW 자동 파싱 및 출처 분리·레오 확정 딜캐·프레임 구간별 전체 딜캐 표(`10F`~`15F+`)·Okizeme.gg 영상 링크를 통합한 실전 파훼표를 생성합니다.

### 4. `ui/` (로컬 웹 GUI)
- 추가 패키지·외부 CDN 없이 `http.server.ThreadingHTTPServer`와 단일 페이지 다크 테마 프론트엔드(`index.html`, `styles.css`, `app.js`)로 동작합니다.
- **4개 탭 + 표기법 레전드 구성:** 상단 접이식 `표기법 레전드 (?)`(방향·버튼·자세 / 프레임 기호 / SS·SW 방향), `파훼표 (Matchup Prep)`(빠른 필터 칩 · 프레임 툴팁 · 출처별 횡신 배지 · 우측 고정 540p Okizeme 영상 플레이어 · 실측 `SSR/SWR/SSL/SWL` SQLite 태깅), `내 전적 & 취약 매치업`(Wavu Wank 동기화, 파훼표 바로 열기, SVG `μ` 그래프), `레오 치트시트`(선자세/기상/딜캐 필터 + 25종 전체 DB), `리플레이 분석 (Demo / Phase 2)`(`/api/replay/analyze` 연동, P1 레오 + P2 상대 기술 사용 빈도 TOP 막대 차트, 놓친 딜캐 상대 기술명 표시, P1/P2 캐릭터별 미등록 `move_id` 즉시 매핑 및 SQLite 저장).

### 5. `scripts/sync_frame_data.py` (프레임 데이터 동기화)
- 1순위 Wavu Wiki(Cargo API `tracksLeft -> tracks_ccw` / `tracksRight -> tracks_cw` 연동 → HTML movelist 폴백), 2순위 TekkenDocs API 순으로 레오 프레임 데이터를 조회해 `data/leo_tactical_overrides.json`과 커맨드 기준으로 병합합니다.
- `--char Jin` 지정 시 Wavu Wiki Cargo에서 진의 모든 딜캐 가능 기술(`-10F` 이하 100% 전수)과 핵심 주력기를 조회해 레오 확정 반격(`leo_punish`, `punish_stance`, `punish_window`, `punish_note`)과 함께 `data/jin_moves.json`에 저장합니다.

```bash
python3 scripts/sync_frame_data.py
python3 scripts/sync_frame_data.py --char Jin
```

## CLI 사용법

```bash
# 로컬 웹 GUI 대시보드 실행 (파훼표 영상 플레이어 + 전적/레이팅 차트 + 레오 치트시트)
python3 cli.py ui --db /tmp/tekken8.db --fight-id 3NJA-AGe2-fn68

# 브라우저 자동 열기 없이 지정 포트로 실행
python3 cli.py ui --host 127.0.0.1 --port 8765 --db data/tekken8.db --no-open

# [Windows PC 전용] 읽기 전용 메모리 실시간 프로브 (--p2-char 생략 시 메모리 p2_char_id 자동 감지, --raw/--debug 지원)
py cli.py probe --offsets data/memory_offsets.ini --db data/tekken8.db --p2-char Jin --debug

# [Windows PC 전용] 연습 모드(1P 레오)에서 25종 주력기 실제 move_id 대화형 캘리브레이션 (--missing-only / --only df+1 지원)
py cli.py calibrate-leo --offsets data/memory_offsets.ini --output data/leo_game_move_ids.json --missing-only

# [Windows PC 전용] 연습 모드에서 상대(예: 진) 딜캐 가능 기술(-10F↓) move_id 캘리브레이션
py cli.py calibrate-opponent --char Jin --punishable-only --missing-only --side p2

# [Windows PC 전용] 패치 후 연습 모드 상태에서 읽기 전용 오프셋 자동 탐색 및 .bak 백업 후 INI 갱신
py cli.py find-offsets --offsets data/memory_offsets.ini --radius-mb 16 --write

# [Windows PC 전용] ~60Hz 읽기 전용 리플레이/연습 모드 녹화 -> SQLite 적재 및 P1+P2 사용 빈도 요약
py cli.py record --db data/tekken8.db --p2-char Jin --offsets data/memory_offsets.ini

# 레오 실전 전술 치트시트 출력 (실전 난이도 3 이하 필터링, 선자세/앉아 딜캐 분리)
python3 cli.py cheatsheet

# 시뮬레이션된 6판 데스 매치 raw_frames -> SQLite 적재 -> 종합 분석 리포트 출력
python3 cli.py demo

# Wavu Wank에서 본인 PS5 Tekken Fight ID 온라인 전적을 SQLite DB로 동기화
python3 cli.py sync-wank --fight-id XXXX-XXXX-XXXX --db data/tekken8.db

# 저장된 온라인 전적 기반 취약 매치업(공동 순위 Top N), 레이팅 구간 손익, 최근 N전 추세 & 연전 분석
python3 cli.py matchups --char Leo --min-games 3 --top 3 --recent 50 --db data/tekken8.db

# 네트워크 없이 샘플 온라인 전적으로 매치업/추세/클러치 분석 리포트 미리보기
python3 cli.py matchups --demo --top 3 --recent 10

# 특정 상대 캐릭터의 시각 단서 + Okizeme.gg 영상 연동 파훼표 생성 (실시간 Wavu + Okizeme 조회)
python3 cli.py prep --opp Heihachi --limit 5

# 여러 캐릭터 동시 지정 및 파일 저장
python3 cli.py prep --opp Heihachi,Leroy,"Armor King",Jun --limit 8 --out /tmp/prep_notes.md

# Wavu Wank 취약 매치업 목록을 불러와 자동으로 파훼표 일괄 생성
python3 cli.py prep --from-weakest --fight-id XXXX-XXXX-XXXX --char Leo --min-games 3 --top 3 --db /tmp/tekken8.db --limit 6

# 네트워크 없이 오프라인 Heihachi 샘플로 파훼표 미리보기
python3 cli.py prep --demo --limit 5
```

## 테스트 실행 방법

프로젝트 루트 디렉토리(`/home/antigravity/Rainyzoo/tekken8_analyzer`)에서 아래 명령을 실행합니다.

```bash
pytest -v
```