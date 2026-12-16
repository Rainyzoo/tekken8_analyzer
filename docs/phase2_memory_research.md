# Phase 2 PC 메모리 오프셋 사전 조사 (`T8-FrameOfDestruction` 기준)

본 문서는 PC판 철권 8 설치 직후 **DLL 주입 없이(Read-Only External Process Reader)** `raw_frames` 테이블을 수집하는 Phase 2 로거를 설계하기 위해 공개 프로젝트 [`nullentrypoint/T8-FrameOfDestruction`](https://github.com/nullentrypoint/T8-FrameOfDestruction)의 소스와 오프셋 설정을 조사한 결과입니다.

---

## 1. 대상 프로세스 및 기준 패치 정보

| 항목 | 조사 결과 | 비고 |
|---|---|---|
| **대상 프로세스명** | `Polaris-Win64-Shipping.exe` | UE5 기반 철권 8 Windows 클라이언트 |
| **기준 저장소 / 커밋** | `nullentrypoint/T8-FrameOfDestruction` (`af90e59`, 2026-11-25) | `config/memory_address.ini` 최신 갱신 커밋 `159b1ba` (2026-11-21) |
| **패치 대응 버전** | **Tekken 8 Patch 3.03.02** | `pe_timestamp = 0x6af749a0`, `image_size = 0xa79b000`, `expected_module_address = 0x7ff725390000` |
| **프레임 버퍼 구조** | 32슬롯 롤백 링버퍼 (`rollback_frame_offset = 0x1c440`) | 각 슬롯의 `frame_count (0x1824)` 최댓값 슬롯이 최신 시뮬레이션 프레임 |
| **로컬 사이드 판별** | `opponent_side = 0x9bdc7d8 -> +0x4` | 값이 `1`이면 로컬 플레이어가 P1, `0`이면 P2 (`GameReader.h` 기준 스왑 필요) |
| **레오 캐릭터 ID** | `MoveInfoEnums::CharacterCodes::LEO = 16` | `PlayerDataAddress.char_id (0x168)` |

> [!WARNING]
> 스팀 PC판 최신 패치가 `3.03.02` 이후 버전(예: 3.03.03 이상)일 경우 `player_data_pointer_offset`, `opponent_side` 등 RVA 베이스 포인터가 변경될 수 있으므로, 로거 시작 시 PE `TimeDateStamp` / `SizeOfImage` 검증 후 오프셋 재확인 절차를 반드시 포함해야 합니다.

---

## 2. `config/memory_address.ini` ↔ `raw_frames` 스키마 1:1 매핑표

베이스 체인:
- **Player Data Base:** `Module("Polaris-Win64-Shipping.exe") + [0x959a320 -> 0x10 -> 0x68 -> 0x8 -> 0x88]`
- **롤백 슬롯 선택:** `slot_addr = player_data_base + (i * 0x1c440)` (`i = 0..31`) 중 `frame_count (0x1824)` 내림차순 0번 슬롯
- **P1 / P2 블록 구분:** 기본 오프셋 `+0x0` vs `+0xe220` (`p2_data_offset`), `opponent_side == 0`이면 P1/P2 스왑

| `raw_frames` 컬럼 | `T8-FrameOfDestruction` 오프셋 (타입) | 계산 / 변환 방식 | 확보 상태 |
|---|---|---|---|
| `game_frame_count` | `[GameDataAddress] frame_count = 0x1824` (`int32`) | 최신 롤백 슬롯의 4바이트 프레임 카운터 그대로 사용 | **즉시 가능** |
| `p1_move_id`, `p2_move_id` | `[PlayerDataAddress] move_id = 0x550` (`int32`) | 내부 애니메이션/기술 ID (`0x3e0` `move_pointer` 참고 가능) | **즉시 가능** (단, 레오 ID↔커맨드 매핑표 별도 작성 필요) |
| `p1_rem_recovery`, `p2_rem_recovery` | `recovery = 0x5e4`, `move_timer = 0x390` (`int32`) | `frames_til_next_move = recovery - move_timer` (`actionable_frame = 0x5e8` 보조 활용) | **즉시 가능** |
| `p1_state_flags`, `p2_state_flags` | `simple_move_state = 0x688`, `complex_move_state = 0x6d4`, `hit_outcome = 0x634`, `stun_type = 0x68c`, `attack_startup = 0xdae0` | 아래 열거형 조합으로 Phase 1/2 비트 플래그 변환:<br>• `FLAG_CROUCH`: `simple_state in {5, 6, 7}` (`CROUCH*`) 또는 `hit_outcome` 앉은 피격/가드<br>• `FLAG_GUARD` / `FLAG_BLOCKSTUN`: `complex_state == 11 (BLOCK)` / `hit_outcome in {1, 2}`<br>• `FLAG_HITSTUN` / `FLAG_COUNTER`: `hit_outcome in {12..19}` / `{10, 11}` (`stun_type == 0x100` 교차 확인)<br>• `FLAG_ATTACK`: `attack_startup > 0` 또는 공격 상태<br>• `FLAG_STEP_*`: `complex_state in {15 (SS), 28 (SW)}` | **부분 가능** (`SS`/`SW` CW↔CCW 방향 판별은 추가 확인 필요) |
| `p1_hp`, `p2_hp` | `[PlayerDataAddress] damage_taken = 0x1608` (`int32`) | 기본 라운드 HP(`180`) 기준 `180 - damage_taken` 역산 | **부분 가능** (최대 체력 180 고정 가정·회복 가능 체력 미포함) |
| `distance` | `[SpatialPlayerData] contact_position = 0x3620`, `attack_hitbox_position = 0x29d0` (`float XYZ`) | `contact_position`은 피격/가드 접촉 시점에만 갱신·캐시되므로 상시 거리/가드백 종료 거리 산출에는 부적합 | **추가 조사 필요** (상시 캐릭터 루트 좌표 미포함) |

참고용 기타 유용 오프셋(`memory_address.ini`):
- `attack_type = 0x511` (`HIGH=10485765`, `MID=8388610`, `LOW=2097153`, `SMID=1048579`, `THROW=6291466`)
- `published_frame_advantage = 0x23d4` (프레임 이득 교차 검증용)
- `facing = 0x3ab4` (화면 좌/우 위치: `raw_facing ^ is_player_player_one`)
- `input_direction = 0x2934`, `input_attack = 0x3fec` (커맨드/횡신 방향 판독 보조)

---

## 3. 바로 확보 가능한 필드 vs PC판 설치 후 추가 확인 필요 필드

### A. 바로 확보 가능한 필드 (`memory_address.ini`만으로 수집 가능)
1. **`game_frame_count` (`0x1824`)**: 32슬롯 롤백 버퍼 정렬로 프레임 유실·중복 없이 `UNIQUE(match_id, game_frame_count)` 적재 가능.
2. **`p1_move_id` / `p2_move_id` (`0x550`)** + **`char_id` (`0x168`)** + **`opponent_side` (`0x9bdc7d8 -> 0x4`)**: P1/P2 스왑 정규화까지 바로 구현 가능.
3. **`p1_rem_recovery` / `p2_rem_recovery` (`0x5e4 - 0x390`)**: 가드 경직·히트 경직·공격 잔여 경직을 정확히 계산해 `frame_adv` 및 딜캐 창 역산 가능.
4. **`FLAG_CROUCH`, `FLAG_BLOCKSTUN`, `FLAG_HITSTUN`, `FLAG_COUNTER`, `FLAG_ATTACK`**: `simple_move_state(0x688)`, `complex_move_state(0x6d4)`, `hit_outcome(0x634)` 조합으로 바로 매핑 가능.

### B. PC판 실행 후 추가 확인(리버스 엔지니어링/캘리브레이션)이 필요한 필드
1. **실시간 캐릭터 루트 XYZ 좌표 (`distance` 산출용):**
   - `T8-FrameOfDestruction`은 오버레이 링 표시용 `contact_position (0x3620)`과 `attack_hitbox_position (0x29d0)`만 정의하고 있어, 중립 대치 및 **가드 경직 종료 시점(`p1_rem_recovery == 0`)의 양 캐릭터 간 거리(`distance`)** 를 계산할 상시 캐릭터 루트 좌표(mm 단위 XYZ 또는 2D 거리) 오프셋을 트레이닝 모드에서 Cheat Engine 등으로 추가 확인해야 합니다.
2. **횡신 방향(`FLAG_STEP_CW` vs `FLAG_STEP_CCW`) 정밀 분기:**
   - `complex_move_state`는 `SS(15)`와 `SW(28)`만 구분할 뿐 시계/반시계 방향을 직접 구분하지 않습니다. 따라서 스텝 시작 직전 `input_direction (0x2934)` (`u`/`d`)과 `facing (0x3ab4)`(좌측/우측 사이드) 조합이 실제 CW/CCW와 일치하는지 PC판 트레이닝 모드에서 검증해야 합니다.
3. **레오(`char_id == 16`) 내부 `move_id` ↔ `data/leo_moves.json` ID 매핑 테이블:**
   - 게임 메모리 `move_id (0x550)`는 엔진 내부 숫자(또는 `move_pointer (0x3e0)` 기반 고유값)이므로, `data/leo_moves.json`의 `move_id`(`101~123`)와 1:1로 매핑하는 `data/leo_internal_move_ids.json` 딕셔너리를 트레이닝 모드 1회 녹화로 구축해야 합니다.
4. **잔여 체력(`p1_hp`/`p2_hp`) 및 회복 가능 체력:**
   - `damage_taken (0x1608)`으로 대략적인 손실 체력은 바로 계산할 수 있으나, 정확한 현재 HP / 회복 가능 체력(white gauge) 오프셋은 필요 시 별도 검증합니다.

---

## 4. Python `ReadProcessMemory` 기반 외부 읽기 전용 로거 아키텍처 (오프라인 리플레이 전용)

안티치트 충돌 및 온라인 변조 위험을 원천 차단하기 위해 DLL 인젝션·D3D12 훅·메모리 쓰기를 **일절 사용하지 않는 순수 외부 읽기 전용(Read-Only) 파이프라인**으로 설계합니다.

```text
Polaris-Win64-Shipping.exe (오프라인 리플레이 재생 / 연습 모드 전용)
        │  OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION)
        ▼
[tracker/win32_memory_reader.py]  (Python 3.12 ctypes + kernel32.ReadProcessMemory)
  ├─ config/memory_address.ini 로드 (패치별 오프셋 외부화 + PE 헤더 검증)
  ├─ 120Hz 폴링 루프 → 32개 롤백 슬롯 중 최신(또는 확정) frame_count 선택
  └─ game_frame_count 변경 시에만 RawFrame 레코드 생성 (중복 프레임 컷)
        │  메모리 내 버퍼링 (배치 단위 INSERT OR IGNORE)
        ▼
[db/database.py] -> SQLite3 `raw_frames` 테이블
        │
        ▼
[parser/turn_extractor.py] -> [analyzer/core_engine.py] -> [analyzer/report_generator.py]
```

### 구현 원칙
1. **최소 권한 Win32 API (`ctypes`):** `PROCESS_VM_READ (0x0010) | PROCESS_QUERY_INFORMATION (0x0400)` 권한만 요청하고 `WriteProcessMemory`, `CreateRemoteThread`, `dinput8.dll`/MinHook 등은 일절 사용하지 않습니다.
2. **오프라인 리플레이·프랙티스 전용 안전장치:** 매치/리플레이 재생 상태(`player_data_base_address != 0`, 로컬 리플레이 또는 연습 모드)에서만 읽기를 수행하고, 온라인 랭크 매치 실시간 오버레이/입력 보조 용도로는 동작하지 않도록 제한합니다.
3. **INI 기반 무중단 패치 대응:** 오프셋을 코드에 하드코딩하지 않고 `T8-FrameOfDestruction` 포맷의 `memory_address.ini`를 그대로 파싱해 패치 업데이트 시 INI 파일만 교체해 대응합니다.
4. **롤백 & 고주사율 중복 제거:** 120Hz 폴링으로 60fps 프레임을 누락 없이 읽되, `game_frame_count` 기준 중복 제거 및 `raw_frames`의 `UNIQUE(match_id, game_frame_count)` 제약으로 기존 `extract_turns` → `core_engine` 파이프라인에 즉시 연결합니다.
