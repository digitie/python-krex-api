# API coverage

2026-11-15 실제 응답8352행 중 방향 공백1행으로 전체 파싱이 실패한 경계를 재현했다.
공백/NULL은 기존 Optional 방향의 결측으로 처리하고 전체 목록·count를 보존한다.
오프라인 정상/결측·미지 코드 거부 시험과 실제 운영 저장 수용은 구분한다.

상태 기준일: 2026-09-19 (`traffic.flow` 검증 갱신)

이 문서는 섞이기 쉬운 세 가지 상태를 분리한다.

- **이 저장소에 문서화됨**: `endpoints.md`에 등재됨.
- **구현됨**: `KrexClient` method로 노출됨.
- **Live 검증됨**: `tests/test_live_ex.py`에서 실제 provider를 호출해 확인함.

0405는 2026-09-19에 인증 요청 총 3회로 조사·검증했다. 마지막 공개
`traffic.flow(num_of_rows=20000)` 호출은 8,370행/69개 노선을 모두 파싱했다.
기점 방향 4,188행, 종점 방향 4,182행, 음수 속도 결측 1,520행이었다.
개수는 해당 시점의 관측값이며 고정 계약이 아니다. 인증키나 인증 URL은 저장하지 않았다.
이후 추가한 `flow_all()`과 공개 `vds_id`는 같은 실제 응답 표본 및 가짜 세션으로
검증했다. 추가 실호출은 하지 않았으며 새 메서드의 직접 실호출 검증 상태는 미검증이다.

이 프로젝트는 `data.ex.co.kr`와 `data.go.kr`에 흩어진 한국도로공사 API 전체를 아직 완전히 감싼 wrapper가 아니다. 현재 저장소에 문서화된 endpoint set을 typed client로 제공하고, 더 넓은 공식 coverage는 backlog로 명시한다.

## 현재 저장소 coverage

| Method | Source | Return | 구현 | Live 검증 | 메모 |
|---|---|---|---:|---:|---|
| `traffic.by_ic()` | `data.ex.co.kr` | `Page[TrafficByIc]` | Yes | Yes | 실제 응답은 top-level `trafficIc`와 `trafficAmout` 같은 field variant를 사용한다. |
| `traffic.by_route()` | `data.ex.co.kr` | `Page[dict]` | Yes | Yes | Empty success가 `count=0`, `list=[]`일 수 있다. |
| `traffic.flow()` | `data.ex.co.kr` | `Page[TrafficFlow]` | Yes | Yes | 2026-09-19 공식 0405 `odtraffic/trafficAmountByRealtime`와 실제 8,370행 확인. 필터·페이지 분할은 로컬 처리. `S/E`는 기점/종점, 시각은 `stdDate/stdHour`, 음수 속도는 결측. 2행 표본으로 오프라인 재현. |
| `traffic.flow_all()` | `data.ex.co.kr` | `Page[TrafficFlow]` | Yes | Yes | 동일 엔드포인트의 전체 응답을 한 번 조회하고 모든 VDS 행을 반환한다. `flow()`가 재사용한다. `tests/test_live_ex.py`에서 직접 live 검증 완료. |
| `traffic.incident()` | `data.ex.co.kr` | `Page[Incident]` | Yes | Yes | 구 `trafficapi/incident`는 404로 제거 확인. `burstInfo/realTimeSms`(apiId 0611)로 repoint, 2026-06-11 live 검증 (count=190). 경도는 `altitude` 키로 온다. `realTimeSMSList`와 0 이상인 `count`가 없는 HTTP 200 본문은 파싱 오류로 거부한다. |
| `traffic.vds_raw()` | `data.ex.co.kr` | `Page[dict]` | Yes | No | High-volume raw endpoint이므로 live test는 date/time range를 좁힌다. |
| `traffic.avc_raw()` | `data.ex.co.kr` | `Page[dict]` | Yes | No | `vds_id`, `std_date`가 필요하다. |
| `tollfee.between_tollgates()` | `data.ex.co.kr` | `Page[TollFee]` | Yes | No | 과거 live probe에서 404. Path 보정 필요 가능성이 있다. |
| `tollfee.tollgate_list()` | `data.ex.co.kr` | `Page[Tollgate]` | Yes | No | Public model은 있으나 live path는 unverified. |
| `restarea.route_facilities()` | `data.ex.co.kr` | `Page[RestAreaRouteFacility]` | Yes | Yes | Krex OpenAPI guide URL: `/openapi/business/serviceAreaRoute`. |
| `restarea.list_all()` | `data.go.kr` | `Page[RestArea]` | Yes | Yes | Standard-data endpoint는 `_type=json`이 아니라 `type=json`을 쓴다. `tests/test_live_async_go.py`에서 2026-09 필드 및 페이지네이션 live 검증 완료. |
| `restarea.weather()` / `latest_weather()` | `data.ex.co.kr` | `Page[RestAreaWeather]` | Yes | Yes | `pykma` expressway weather support에서 port함. `tests/test_live_ex.py`에서 live 검증 완료. |
| `restarea.fuel_prices()` | `data.ex.co.kr` | `Page[RestAreaFuelPrice]` | Yes | Yes | 실제 price에는 `원` suffix가 포함될 수 있다. |
| `restarea.convenience_facilities()` | `data.ex.co.kr` | `Page[dict]` | Yes | Yes | Schema promotion 전까지 raw로 유지한다. |
| `restarea.food_menus()` | `data.ex.co.kr` | `Page[RestAreaFoodMenu]` | Yes | Yes | 0502 `restBestfoodList`. 2026-11-27 실응답 7,291행 확인. 옛 `food_price()`(`restMenuList`, 404)는 제거. |
| `restarea.service_area_codes()` | `data.ex.co.kr` | `Page[RestAreaCode]` | Yes | Yes | 0615 `hiwaySvarInfoList`. 페이지 인자를 무시하고 전체 583행. |
| `restarea.locations()` | `data.ex.co.kr` | `Page[RestAreaLocation]` | Yes | Yes | 0124 `locationinfoRest`. 휴게소만 203행. 일부 좌표가 크게 어긋난다. |
| `restarea.parking()` | `data.ex.co.kr` | `Page[dict]` | Yes | No | Unit-tested wrapper. |
| `restarea.wifi()` | `data.ex.co.kr` | `Page[dict]` | Yes | No | Unit-tested wrapper. |
| `restarea.restroom()` | `data.ex.co.kr` | `Page[dict]` | Yes | No | Unit-tested wrapper. |
| `restarea.disabled_facility()` | `data.ex.co.kr` | `Page[dict]` | Yes | No | 실제 응답 확보 전까지 raw wrapper. |
| `restarea.bus_transit()` | `data.ex.co.kr` | `Page[dict]` | Yes | No | 실제 응답 확보 전까지 raw wrapper. |
| `facility.tollgate_info()` | `data.go.kr` | `Page[dict]` | Yes | No | Typed model 승격 전 현재 data.go.kr guide 확인 필요. |
| `facility.drowsy_shelters()` | `data.go.kr` | `Page[DrowsyShelter]` | Yes | Yes | 전국 표준데이터 15028203, 무인증. |
| `facility.drowsy_shelter()` | `data.ex.co.kr` | `Page[dict]` | Yes | No | `endpoints.md`에 representative로 표시. |
| `facility.shoulder_lane()` | `data.go.kr` | `Page[dict]` | Yes | No | Typed model 승격 전 URL 확인 필요. |
| `admin.procurement_contracts()` | `data.go.kr` | `Page[dict]` | Yes | No | Dataset ID `15128076`; raw wrapper. |
| `reference.api_catalog()` / `get_api_catalog()` | local | `tuple[ApiCatalogItem, ...]` | Yes | N/A | 구현 method의 dataset name, provider, endpoint, service-key 신청 링크. |
| `reference.common_codes()` | local | `dict[str, dict[str, str]]` | Yes | N/A | Live API가 아닌 local enum label. |
| `reference.routes()` | local | `tuple[Route, ...]` | Yes | N/A | 전체 route master가 아닌 작은 built-in sample. |

## 요약

| Category | Count |
|---|---:|
| `endpoints.md`에 문서화된 method | 29 |
| `KrexClient` namespace에 구현된 method | 30 |
| Typed public model을 반환하는 method | 13 |
| Raw `dict` record를 반환하는 method | 13 |
| Local reference helper | 3 |
| Provider live 검증 완료 method | 14 |

## 더 넓은 공식 API backlog

한국도로공사 공식 데이터는 여러 portal에 존재한다.

- [고속도로 공공데이터 포털](https://data.ex.co.kr/link/linkList?linkId=1&pn=1)
- [공공데이터포털: 한국도로공사_LCS 운영이력](https://www.data.go.kr/data/15076799/openapi.do)
- [공공데이터포털: 한국도로공사_실시간 문자정보](https://www.data.go.kr/data/15076693/openapi.do)
- [공공데이터포털: 한국도로공사_전자조달 계약공개현황](https://www.data.go.kr/data/15128076/openapi.do)

“모든 KEX API를 지원한다”고 주장하려면 provider catalog pass가 필요하다. 최소한 dataset title, provider portal, dataset ID, 현재 request URL, 필수 parameter, response sample, 구현 상태, unit-test fixture 상태, live verification date를 기록해야 한다.

## 승격 규칙

| State | 의미 |
|---|---|
| `planned` | 공식 dataset은 확인했지만 wrapper가 아직 없다. |
| `raw-wrapper` | Method는 있고 `Page[dict]`를 반환한다. Path live verification이 남았을 수 있다. |
| `typed-wrapper` | Public Pydantic model/enum을 반환하고 parsing test가 있다. |
| `live-verified` | 실제 provider 호출이 통과했고 응답 특이점을 문서화했다. |
| `deprecated-or-broken` | Provider path가 404/405/HTML을 반환하거나 대체된 것으로 확인됐다. |

새 endpoint는 realistic fixture가 없는 한 `raw-wrapper`에서 시작한다. Response field가 test로 고정된 뒤에만 `typed-wrapper`로 승격한다.


## 비동기 호출과 공통 TPS

`KrexClient`와 모든 네트워크 서비스 메서드는 native async다. 조회와 디버그에는
`await`, 세션 관리에는 `async with` 또는 `await client.aclose()`를 사용한다.
동기 HTTP bridge, Async 접두사 클라이언트와 aio/adebug_call 별칭은 제거했다.
`reference.routes`, `reference.common_codes`, `reference.api_catalog`, 파싱과 코드표,
fixture 저장 등 로컬 유틸리티는 일반 함수다. 기존 서비스 인자·모델·선행 0 코드는 유지한다.

기존 TPS 변경의 기본값을 보존한다: `max_rps=5.0`, 버킷 `capacity=1`이다.
초기 버스트 없이 송신 사이에 최소 1/max_rps 간격을 둔다. 모든 서비스는 같은 버킷을
공유하고 각 재시도·리다이렉트·debug·latest_weather의 시간대 조회에도 토큰을 소비한다.

다른 라이브러리와 같은 구현의 `AsyncTokenBucket`을 `rate_limiter=`에 주입하면
여러 클라이언트가 요청 예산을 합산한다. 주입한 버킷이 max_rps보다 우선한다.
공통 버킷 클래스 자체의 기본 capacity는 max(1, max_rps)로 초기 burst를 허용하므로
Krex의 기본 간격을 유지하는 공유 버킷도 **capacity=1을 명시**한다.
버킷은 한 이벤트 루프에서 사용한다. 대기 취소는 토큰을 소비하지 않고 다음 대기자를 진행시킨다.

401/403/429는 즉시 실패한다. 5xx와 HTTPX 네트워크 오류는 기존 backoff를 유지하되
각 시도마다 새 토큰을 얻는다. 인자 검증 실패와 로컬 코드 조회는 토큰을 쓰지 않는다.
HTTPX 리다이렉트는 계측한다. Digest/custom Auth처럼 내부 추가 송신이 가능한 인증 세션은
첫 전송 전에 거부한다. 인증 없는 세션과 HTTPX 기본 BasicAuth를 지원한다. 사용자 정의
transport 내부의 연결 재시도는 라이브러리 밖의 동작이다.

내부 HTTP 세션은 첫 요청에서 생성하고 클라이언트 종료 시 닫는다. session에 주입한
비동기 세션은 호출자가 닫는다. 동기 get을 제공하는 세션은 거부한다.
디버그 기록은 ContextVar로 작업마다 격리하며 성공·실패·취소 뒤 복구한다.
원문으로 오류 분류·모델 파싱을 마친 후 예외와 진단 출력의 키를 마스킹한다.


사용 예제: [docs/async-tps.md](docs/async-tps.md).
# 2026-09-15 재신청 확인

전국휴게소 표준데이터는 활용 신청 후 HTTP 200 및 정상 코드 `00`을 반환했다.
최상위 `header`/`body` 응답과 기존 `response` 감싸기 응답을 모두 정규화한다.

## 로컬 재해석

`parse_rest_area_weather`는휴게소 기상의 기존 행 파서를 공개한다. 새 endpoint/live 검증을 추가하지 않는다. [신뢰 경계](docs/raw-replay.md).

## 졸음쉼터 실측 (Transport #427)

2026-12-20 WSL에서 한국도로공사 표준데이터(기준일 2026-02-25)를 키 없이 조회했다.
253행, 좌표 237쌍, 주차 3,931면, 화장실 Y 253행이다. 기타편의시설과 CCTV 수는
전부 공란이어서 파고라 유무 등은 알 수 없다. 단수형 대표 경로는 무인증 HTTP 400으로
지원 여부를 확정하지 않았다.

재현 명령은 `KEX_LIVE=1 python -m pytest -q -s -m live tests/test_drowsy_shelters.py`다.
두 단계에서 기본 인증·쿼리·쿠키 격리, 리디렉션 차단, 압축·용량 초과·깊은 중첩 거부를 검사한다.
편의시설·주소의 비문자열 거부와 방향별 행 보존도 회귀 시험에 포함한다.
WSL Python 3.12에서 해당 실측 1건, 오프라인 전체 325건과 하위 검사 14건,
compileall·mypy·Ruff를 통과했다. 같은 좌표의 당진 양방향 실측 2행에서 전화번호를 지워
회귀 표본으로 사용했다.
