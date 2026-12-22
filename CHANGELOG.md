# 변경 기록

## 2026-12-02 — 원천 형식 변경 감지(schema drift)

- **형식 변경 감지**: 응답 행이 1개 이상인데, 모델이 원천에서 읽는 필드의 알려진 키(alias)가 **모든 행에서
  하나도 없으면** `KrexSchemaDriftError`(`KrexParseError` 하위, `code="SCHEMA_DRIFT"`)를 낸다. 휴게소 표준데이터가
  `routeNm`→`roadRouteNm`으로 이름을 바꿨을 때 215건이 오류 없이 None이 된 사고(#22)를 같은 부류까지 막는다.
  키가 있고 값이 빈 것(`""`, null)·일부 행에서만 없는 희소 필드·0행 응답은 정상이다. 새 키가 보이는 것만으로는
  실패하지 않고, 실패 메시지와 `unknown_keys`에 같이 싣는다. 값은 싣지 않는다(`response`도 비움).
- 대상: 모델을 돌려주는 모든 엔드포인트(`traffic.by_ic`·`flow`·`flow_all`·`incident`, `tollfee.*`,
  `restarea.list_all`·`route_facilities`·`fuel_prices`·`weather`·`latest_weather`·`food_menus`·
  `service_area_codes`·`locations`). `dict`를 그대로 돌려주는 엔드포인트는 원문을 그대로 주므로 대상이 아니다.
- 파서마다 "모델 필드 → 원천 키" 표(`RowSchema`)를 두고 파서와 검사가 같은 표를 쓴다. 새 alias는 표에만 더한다.
- `KrexClient(schema_drift="raise"|"warn")`, 기본 `"raise"`. `"warn"`은 `KrexSchemaDriftWarning`만 내고 결과를
  돌려준다(그 필드는 None) — 수집을 멈출 수 없는 소비자용이다.
- **동작 변경(계약 변경)**: 0405 실시간 소통의 모든 행에서 `vdsId`가 사라지면 예전에는 `vds_id=None`으로
  받아들였고(2026-11-15 계약 "과거 응답의 필드 누락은 None") 이제는 `KrexSchemaDriftError`다. 현행 응답은 모든
  행에 `vdsId`를 주므로, 전 행에서 사라지는 것은 바로 잡아야 할 형식 변경이다. 예전 동작이 필요하면
  `schema_drift="warn"`(경고 + None).
- `KrexSchemaDriftError.retryable`은 늘 `False`다. 같은 응답을 다시 받아도 같은 결정적 오류이므로 재시도하지
  않는다(소비자는 `retryable`을 보고 재조회를 건너뛴다).
- **미검증 표**: 실응답 표본을 뜨지 못한 표는 `verified=False`다(지금은 2026-12-02 HTTP 404인 통행료 두 표,
  `tollfee.between_tollgates`·`tollgate_list`). 미검증 필드만 사라지면 모드와 무관하게 경고만 내고, 검증 필드와
  함께 사라지면 메시지에 `[미검증]`, 예외의 `unverified_fields`에 실린다. 승격 절차는 `src/krex/_drift.py` 머리말.
- 모든 형식 변경을 logger `krex`에 매번 WARNING으로 남긴다(키 이름만). `warnings` 기본 필터는 같은 위치 반복을
  한 번만 보이기 때문이다.
- 검사 제외(늘 None): `TrafficFlow.free_flow_speed`(현행 0405가 주지 않음), `RestAreaRouteFacility.representative_food`
  (2026-12-02 실응답 99행 어디에도 `batchMenu`가 없다 — 원천이 더 주지 않는다).
- **envelope 검사**: 성공 코드·양수 건수인데 선언 범위 안의 페이지(`(pageNo-1)*numOfRows < 건수`)가 비었으면 —
  목록 키가 없거나 `null`·`""`·`[]`로 와도 — 빈 결과 대신 `KrexSchemaDriftError(code="ENVELOPE_DRIFT")`다
  (`response=None`, `retryable=False`, 모드와 무관하게 예외). 마지막 페이지 너머의 빈 페이지만 정상 빈 결과다.
- 0405 `flow_all()`은 형식 변경 검사를 행 파싱보다 먼저 한다 — 키 이름 변경이 일부 행 파싱 실패
  (`KrexPartialParseError`, 소비자가 격리할 수 있는 오류)로 가려지지 않는다.
- 휴게소 날씨(0508) 표는 2026-12-02 실응답(187행)으로 다시 대조했다(`tests/data/schema-drift/restWeatherList.json`).
- 2026-12-02 실응답 표본(`tests/data/schema-drift/`: 0611·trafficIc·serviceAreaRoute·curStateStation·휴게소
  표준데이터)으로 현재 alias 표가 원천 키 집합과 맞는지 오프라인으로 검사한다. #22 이전 파서(옛 이름만)를
  새 판 응답에 돌리면 `KrexSchemaDriftError`가 난다는 회귀 시험을 둔다.

## 2026-12-02 — 휴게소 기준정보 새 필드 이름

- `restarea.list_all()`(data.go.kr 표준 `tn_pubr_public_rest_area_api`)이 2026-09 기준일 판의 새 필드 이름을 읽는다:
  `roadRouteNm`(노선)·`roadRouteDrc`(방향, 상행/하행)·`oltYn`(주유소)·`lpgYn`·`elctyYn`. 지금까지 옛 이름만 읽어
  215개 휴게소 모두 노선·방향·주유/LPG/전기충전 여부가 `None`이었다. 옛 이름도 계속 읽는다.
- 소비자 주의: 방향 값이 `상행`/`하행`이다(옛 표본은 `강릉방향` 같은 행선지형).

## 2026-11-27 — 휴게소 푸드메뉴·코드·기준정보

- **깨는 변경**: `restarea.food_price()`와 `FoodPrice`를 지웠다. 경로 `/openapi/restinfo/restMenuList`는
  404라 쓸 수 있는 소비자가 없었다.
- `restarea.food_menus()` → `Page[RestAreaFoodMenu]`: 0502 `/openapi/restinfo/restBestfoodList`.
  메뉴명·가격·대표(`is_best`)/추천/프리미엄·계절(`MenuSeason`)·메뉴 수정일. 한 페이지 99행 상한.
- `restarea.service_area_codes()` → `Page[RestAreaCode]`: 0615 `/openapi/restinfo/hiwaySvarInfoList`.
  표준 코드(`std_rest_code` = `svarCd`)·`A…`/`B…` 코드(`service_area_code`, 다른 모델과 같은 이름)·노선·
  상하행(`Direction`)·휴게소/주유소(`ServiceAreaClass`)·본부/지사 코드. 서버가 페이지 인자를 무시하고 전체를 준다.
- `restarea.locations()` → `Page[RestAreaLocation]`: 0124 `/openapi/locationinfo/locationinfoRest`.
- 0502·0124는 서버가 한 페이지를 99행으로 자른다. `num_of_rows`가 99를 넘으면 `KrexInvalidParameterError`다.
- 파싱은 다른 파서와 같이 엄격하다. 모르는 코드·값이 있는 행은 빠지고(전부면 `KrexParseError`) None으로 바꾸지 않는다.
- 세 응답 모두 2026-11-27 실응답 표본(`tests/data/restarea-food/`)으로 오프라인 검증하고, live 시험을 하나씩 둔다.

## 2026-11-24 — 실시간 소통 부분 파싱의 유효 행 제공

- 0405 `traffic.flow_all()`/`flow()`의 일부 행 파싱 실패는 계속 `KrexParseError`
  (`code=TRAFFIC_FLOW_INVALID_RECORDS`)로 실패한다. 예외 타입만 그 하위 클래스
  `KrexPartialParseError`로 좁혔다 — 기존 `except KrexParseError`는 그대로 동작한다.
- 무효 행을 격리하기로 한 소비자는 `KrexPartialParseError.items`(파싱된 행, 원문 순서)와
  `received_rows`/`parsed_rows`/`invalid_rows`를 읽는다. 무효 행 값은 싣지 않는다.
- 결정적 오류다. 같은 응답을 다시 요청할 근거로 쓰지 않는다. 목록 누락·건수 불일치 같은
  구조 오류는 하위 클래스가 아닌 `KrexParseError` 그대로다.

## 2026-10-23 — 원문 재해석 API 공개

기존 파서를 `parse_rest_area_weather`로 공개하고 HTTP client도 같은 함수를 사용한다.
DTO·raw·코드·시각·기존 오류 의미를 유지하며 네트워크 호출은 추가하지 않는다.
[단일 행/장소 계약과 신뢰 경계](docs/raw-replay.md)를 명시하고 오프라인 회귀를 추가했다.


## 2026-10-10 — 기본 User-Agent

- 라이브러리가 직접 만드는 HTTPX session이 `User-Agent: python-krex-api/<version>`을 보낸다
  (버전은 설치된 package metadata, `krex._http.DEFAULT_USER_AGENT`). data.ex.co.kr WAF가 2026-10-08
  13:35 KST 무렵부터 `python-httpx/*`·`curl/*` 기본 UA를 키·경로와 무관하게 `400 Request Blocked`
  (`KrexBadRequestError`)로 막는다. 같은 IP에서 이 UA는 통과한다(n150 실측).
- `session=`으로 주입한 session은 바꾸지 않는다 — 헤더를 포함한 호출자 설정이 그대로 쓰인다.

## 2026-09-19 — 실시간 소통 조회 복구

- 인자 없는 `traffic.flow_all()`이 한 응답의 모든 행을 `Page[TrafficFlow]`로 반환한다.
  `flow()`는 이를 재사용한 뒤 기존 로컬 필터·페이지 분할을 적용한다.
  `TrafficFlow.vds_id: str | None = None`에 공식 `vdsId`를 보존한다.
  실제 표본으로 필드명을 검증했고, 같은 콘존의 여러 VDS를 합치지 않는다.
- `traffic.flow()`를 공식 0405 `/openapi/odtraffic/trafficAmountByRealtime`로 수정했다.
  서버가 제공하지 않는 필터·페이지 인자는 로컬 처리하며 기존 이름·기본값을 유지한다.
- `stdDate/stdHour`를 기존 `updated_at` 문자열로 조합하고 음수 속도는 결측 처리한다.
  `grade=3`은 `CongestionLevel.STOP`으로 매핑하며 `timeAvg`를 자유속도로 사용하지 않는다.
- `FlowDirection.START/END`를 공개했다. 현행 `S/E`는 기점/종점이므로
  `flow(direction=...)`에서 기존 `Direction`과 `0/1`을 거부한다.
  `TrafficFlow.direction`은 현행 `FlowDirection`과 과거 응답의 `Direction`을 지원한다.
- 목록·건수 및 모든 행을 검증하고 잘못된 응답을 빈 성공이나 일부 성공으로 숨기지 않는다.
  실제 응답에서 추출한 인증정보 없는 2행 표본과 회귀 테스트를 추가했다.

## 2026-09-14 — native async와 공통 TPS

KrexClient와 서비스·debug를 native async로 전환하고 동기 bridge/Async 접두사/aio를 제거했다. 공통 AsyncTokenBucket과 max_rps/rate_limiter를 공개한다. 기존 기본 5 TPS·capacity=1과 재시도 과금을 보존하고 리다이렉트·동시 디버그·주입 세션 수명을 함께 처리한다.

이 프로젝트의 주요 변경 사항을 기록한다.

## 0.1.0 - 2026-04-30

초기 package scaffold와 첫 구현 pass.

### 추가

- `traffic`, `tollfee`, `restarea`, `facility`, `admin`, `reference` namespace를 가진 `KrexClient`.
- Retry와 provider error-code mapping을 포함한 `data.ex.co.kr`/`data.go.kr` HTTP helper.
- `TrafficByIc`, `TrafficFlow`, `Incident`, `TollFee`, `Tollgate`, `RestArea`, `FoodPrice`, `Route`, `Page` 등 주요 response model.
- 차량 유형, TCS 유형, 도로 운영자, 방향, traffic time unit, congestion level, discount type을 위한 안정 enum code table.
- API 문자열 값 변환 helper: 날짜, 숫자, Y/N flag, 단일 item response normalization.
- Query construction, parsing, local validation, body-level provider error, retry behavior, malformed response를 다루는 network-free pytest suite.
- `README.md`, `endpoints.md`, `codes.md`, `error-codes.md`, `SKILL.md`, `AGENTS.md`, `CONTRIBUTING.md`, `CHANGELOG.md` 문서 세트.
- 기존 remote `LICENSE`를 보존하고 package metadata를 GPL-3.0-or-later에 맞춤.

### 검증

- `python -m compileall src/krex tests`
- `python -m pytest`
- `python -m pytest --cov=krex --cov-fail-under=90`
- `python -m mypy src/krex`

초기 local environment에는 `ruff`가 없었다.

## Unreleased

- Python 기준을 3.12로 올렸다(`requires-python >=3.12`). 쓰는 앱이 모두 3.12다. CI도 3.12 하나로 돌린다. 공개 API와 해석 결과는 그대로다.

### 추가

- `KEX_LIVE=1`과 local `KEX_EX_API_KEY`로 opt-in되는 live `data.ex.co.kr` test.
- 외부 form/validator를 위한 `KrexCode.values()`, `labels()`, `choices()`, `from_label()` helper.
- `restarea.disabled_facility()`와 `restarea.bus_transit()` raw wrapper.
- 문서화, 구현, typed/raw, live verification 상태를 추적하는 `API_COVERAGE.md`.
- `CoordinateSystem`, `RawCoordinate` 공개 좌표 type.
- `Page`의 sequence-like helper: iteration, `len(page)`, truthiness, `first`, `is_empty`.
- Rest area와 rest-area weather에 `lat`/`lon` field를 제공하고, tollgate/rest-area weather의 모호한 원본 좌표는 `raw_coordinate`로 보존.
- Frozen instance, validation, `model_dump()`, JSON schema를 지원하는 Pydantic v2 공개 response model.
- 한글 Python docstring과 프로젝트 기준 상대 경로 문서 규칙.
- Windows `rg.exe` access-denied fallback과 PowerShell UTF-8 read 규칙.
- `restarea.route_facilities()`, `restarea.fuel_prices()`, `restarea.convenience_facilities()`.
- `RestAreaRouteFacility`, `RestAreaFuelPrice` Pydantic model.

### 수정

- `traffic.incident()`를 존재하지 않는 `/openapi/trafficapi/incident`(항상 404)에서 실시간 문자정보(apiId 0611) `/openapi/burstInfo/realTimeSms`로 repoint. 파라미터를 `acc_type_code` 선택값으로 교체하고, `Incident` 모델을 live 실측 row(accDate/accHour/accType/smsText/startEndTypeCode/위경도 등)에 맞춰 재정렬. 경도는 포털 명세상 `altitude` 키로 온다. `realTimeSMSList` 목록 키 추출 지원. (#8)
- `KrexClient`에서 `session=None`을 명시해도 `KrexHttp`가 실제 httpx client를 만들도록 수정.
- `KrexHttp` repr에서 API key를 숨김.
- `data.ex.co.kr` 기본 base URL을 HTTPS로 변경.
- `trafficIc` 같은 endpoint-named top-level array response를 정규화.
- 실제 `trafficIc` field variant(`sumDate`, `sumTm`, `inoutType`, `trafficAmout`) 처리.
- Empty success response의 `count=0`을 `Page.total_count == 0`으로 보존.
- `1,994원`, O/X boolean flag 같은 실제 Krex 휴게소 API 값을 변환 helper가 처리.
- Rest-area route facility parsing에서 `serviceAreaName`이 비어 있어도 code와 facility metadata가 있으면 허용.
- 4인 전문 리뷰어 서브에이전트의 적대적 코드 리뷰로 발견·검증된 버그 수정: `_parse_page`가 페이지의
  행 하나만 파싱에 실패해도 전체 페이지를 버려서, 실시간 사고정보(`traffic.incident()`) 응답 중
  무관한 필드 하나가 깨지면 나머지 정상 사고까지 전부 사라지던 문제(개별 행 파싱 실패는 건너뛰고,
  전부 실패했을 때만 예외를 던지도록 수정), `_get()`의 다중 키 fallback이 값이 아니라 키 존재
  여부만 확인해 `entrpsNm`이 빈 문자열이면 값이 채워진 `restAreaNm`으로 넘어가지 않고 전체 휴게소
  목록 조회가 실패하던 문제 등. GitHub Actions CI(`lint`/`typecheck`/`test`) 추가.
