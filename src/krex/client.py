"""한국도로공사 OpenAPI 고수준 클라이언트."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, TypeVar, cast

from ._convert import (
    strip_or_none,
    to_bool_yn,
    to_date_or_none,
    to_float_or_none,
    to_int_or_none,
)
from ._drift import RowSchema, SchemaDriftMode, check_schema_drift, validate_schema_drift_mode
from ._env import get_local_env_value
from ._http import DEFAULT_MAX_RPS, KrexHttp, NormalizedPayload, normalize_api_key
from ._ratelimit import AsyncTokenBucket
from .catalog import get_api_catalog, get_api_catalog_item
from .codes import (
    ROUTE_NAMES,
    CarType,
    CongestionLevel,
    CoordinateSystem,
    Direction,
    DiscountType,
    FlowDirection,
    IOType,
    KrexCode,
    MenuSeason,
    RoadOperator,
    ServiceAreaClass,
    TCSType,
    TimeUnit,
    coerce_code,
)
from .debug import DebugRun, exception_to_debug_error, jsonable, safe_debug_value
from .exceptions import (
    KrexError,
    KrexInvalidParameterError,
    KrexNotFoundError,
    KrexParseError,
    KrexPartialParseError,
)
from .models import (
    ApiCatalogItem,
    DrowsyShelter,
    Incident,
    Page,
    RawCoordinate,
    RestArea,
    RestAreaCode,
    RestAreaFoodMenu,
    RestAreaFuelPrice,
    RestAreaLocation,
    RestAreaRouteFacility,
    RestAreaWeather,
    Route,
    TollFee,
    Tollgate,
    TrafficByIc,
    TrafficFlow,
)

T = TypeVar("T")
E = TypeVar("E", bound=KrexCode)

#: 0502·0124는 `numOfRows`를 99로 자른다(2026-11-27 실측). 더 큰 값을 받으면 호출자가
#: `total_count / n`으로 페이지 수를 셀 때 행을 놓치므로 거부한다.
EX_MAX_ROWS = 99
KST = timezone(timedelta(hours=9), "KST")
_MAX_LATEST_WEATHER_LOOKBACK_HOURS = 240


class KrexClient:
    """Krex OpenAPI 호출 진입점.

    엔드포인트 문서(`endpoints.md`)와 메서드 이름이 비슷하게 보이도록
    `traffic`, `tollfee`, `restarea`, `facility`, `admin`, `reference`
    네임스페이스를 제공합니다.
    """

    def __init__(
        self,
        ex_api_key: str | None = None,
        go_api_key: str | None = None,
        *,
        timeout: float = 10.0,
        strict_no_data: bool = True,
        max_retries: int = 2,
        retry_backoff: float = 0.5,
        session: Any | None = None,
        max_rps: float = DEFAULT_MAX_RPS,
        rate_limiter: AsyncTokenBucket | None = None,
        schema_drift: SchemaDriftMode = "raise",
    ) -> None:
        """`schema_drift`: 원천 필드 키가 한 페이지의 모든 행에서 사라졌을 때의 처리.

        기본 ``"raise"``는 :class:`~krex.KrexSchemaDriftError`(``KrexParseError`` 하위)를 낸다.
        ``"warn"``은 :class:`~krex.KrexSchemaDriftWarning` 경고만 내고 결과를 돌려준다 — 그
        필드는 None으로 채워지므로 수집을 멈출 수 없는 소비자만 쓴다.
        """
        self.schema_drift = validate_schema_drift_mode(schema_drift)
        self.ex_api_key = normalize_api_key(ex_api_key) or normalize_api_key(
            get_local_env_value("KEX_EX_API_KEY")
        )
        self.go_api_key = normalize_api_key(go_api_key) or normalize_api_key(
            get_local_env_value("DATA_GO_KR_SERVICE_KEY")
        )
        self.strict_no_data = strict_no_data
        self.rate_limiter = (
            rate_limiter if rate_limiter is not None else AsyncTokenBucket(max_rps, capacity=1)
        )
        self._http = KrexHttp(
            self.ex_api_key,
            self.go_api_key,
            timeout=timeout,
            max_retries=max_retries,
            retry_backoff=retry_backoff,
            session=session,
            rate_limiter=self.rate_limiter,
            max_rps=max_rps,
        )
        self.traffic = TrafficService(self)
        self.tollfee = TollfeeService(self)
        self.restarea = RestareaService(self)
        self.facility = FacilityService(self)
        self.admin = AdminService(self)
        self.reference = ReferenceService(self)
        self.closed = False

    @classmethod
    def from_env(cls, **kwargs: Any) -> KrexClient:
        return cls(**kwargs)

    async def debug_call(self, function: str, **params: Any) -> DebugRun:
        """외부 Debug UI가 사용할 수 있는 단일 함수 실행 정보를 반환합니다."""

        trace = [f"resolve {function}"]
        catalog_item = get_api_catalog_item(function)
        catalog = jsonable(catalog_item) if catalog_item is not None else None
        if catalog_item is not None:
            trace.append(f"catalog dataset: {catalog_item.dataset_name}")
            if catalog_item.service_key_url:
                trace.append(f"service key URL: {catalog_item.service_key_url}")
        parsed: Any = None
        processed: Any = None
        error: dict[str, Any] | None = None
        secrets = (self.ex_api_key, self.go_api_key)
        with self._http.capture_calls():
            self._http.last_request = None
            self._http.last_response = None
            try:
                method = self._resolve_debug_function(function)
                trace.append("call public client method")
                value = method(**params)
                parsed = await value if inspect.isawaitable(value) else value
                processed = parsed
                trace.append("call completed")
            except Exception as exc:  # noqa: BLE001 - 디버그 UI는 예외를 화면에 보여줘야 합니다.
                error = exception_to_debug_error(exc)
                trace.append(f"error: {type(exc).__name__}")
            return DebugRun(
                function=function,
                input=safe_debug_value(dict(params), secrets),
                request=safe_debug_value(self._http.last_request or {}, secrets),
                response=safe_debug_value(self._http.last_response or {}, secrets),
                parsed=safe_debug_value(parsed, secrets),
                processed=safe_debug_value(processed, secrets),
                trace=trace,
                catalog=catalog,
                error=safe_debug_value(error, secrets),
            )

    def _resolve_debug_function(self, function: str) -> Callable[..., Any]:
        parts = function.split(".")
        if len(parts) != 2 or any(part.startswith("_") or not part for part in parts):
            raise KrexInvalidParameterError("function must look like 'namespace.method'")
        if get_api_catalog_item(function) is None:
            raise KrexInvalidParameterError(f"unknown debug function: {function}")
        namespace = getattr(self, parts[0], None)
        method = getattr(namespace, parts[1], None)
        if not callable(method):
            raise KrexInvalidParameterError(f"unknown debug function: {function}")
        return cast(Callable[..., Any], method)

    async def aclose(self) -> None:
        await self._http.aclose()
        self.closed = True

    async def __aenter__(self) -> KrexClient:
        return self

    async def __aexit__(self, *_exc_info: Any) -> None:
        await self.aclose()

    async def _page_ex(
        self,
        path: str,
        params: dict[str, Any],
        parser: Callable[[dict[str, Any]], T],
        schema: RowSchema | None = None,
    ) -> Page[T]:
        try:
            try:
                payload = await self._http.get_ex(path, _clean(params))
            except KrexNotFoundError:
                if self.strict_no_data:
                    raise
                return Page(items=())
            page = _parse_page(payload, parser)
            if schema is not None:
                check_schema_drift(payload.items, schema, endpoint=path, mode=self.schema_drift)
            return page
        except KrexError as exc:
            self._http.protect_error(exc)
            raise exc from None

    async def _page_go(
        self,
        url: str,
        params: dict[str, Any],
        parser: Callable[[dict[str, Any]], T],
        schema: RowSchema | None = None,
        *,
        standard: bool = False,
    ) -> Page[T]:
        try:
            try:
                payload = await self._http.get_go(url, _clean(params), standard=standard)
            except KrexNotFoundError:
                if self.strict_no_data:
                    raise
                return Page(items=())
            page = _parse_page(payload, parser)
            if schema is not None:
                check_schema_drift(payload.items, schema, endpoint=url, mode=self.schema_drift)
            return page
        except KrexError as exc:
            self._http.protect_error(exc)
            raise exc from None


@dataclass(frozen=True, slots=True)
class TrafficService:
    _client: KrexClient

    async def by_ic(
        self,
        *,
        ex_div_code: RoadOperator | str,
        unit_code: str,
        in_out: IOType | str,
        time_unit: TimeUnit | str,
        tcs_type: TCSType | str,
        car_type: CarType | str,
        num_of_rows: int = 1000,
        page_no: int = 1,
    ) -> Page[TrafficByIc]:
        try:
            _require(unit_code, "unit_code")
            _require_positive_int(num_of_rows, "num_of_rows")
            _require_positive_int(page_no, "page_no")
            return await self._client._page_ex(
                "/openapi/trafficapi/trafficIc",
                {
                    "exDivCode": coerce_code(RoadOperator, ex_div_code, "ex_div_code"),
                    "unitCode": unit_code,
                    "inOutType": coerce_code(IOType, in_out, "in_out"),
                    "tmType": coerce_code(TimeUnit, time_unit, "time_unit"),
                    "tcsType": coerce_code(TCSType, tcs_type, "tcs_type"),
                    "carType": coerce_code(CarType, car_type, "car_type"),
                    "numOfRows": num_of_rows,
                    "pageNo": page_no,
                },
                _traffic_by_ic,
                _TRAFFIC_BY_IC,
            )
        except KrexError as exc:
            self._client._http.protect_error(exc)
            raise exc from None

    async def by_route(
        self,
        *,
        route_no: str,
        time_unit: TimeUnit | str,
        direction: Direction | str | None = None,
        car_type: CarType | str | None = None,
        std_date: str | None = None,
        num_of_rows: int = 1000,
        page_no: int = 1,
    ) -> Page[dict[str, Any]]:
        try:
            _require(route_no, "route_no")
            _require_positive_int(num_of_rows, "num_of_rows")
            _require_positive_int(page_no, "page_no")
            return await self._client._page_ex(
                "/openapi/trafficapi/trafficRoute",
                {
                    "routeNo": route_no,
                    "tmType": coerce_code(TimeUnit, time_unit, "time_unit"),
                    "dirType": _optional_code(Direction, direction, "direction"),
                    "carType": _optional_code(CarType, car_type, "car_type"),
                    "stdDate": std_date,
                    "numOfRows": num_of_rows,
                    "pageNo": page_no,
                },
                dict,
            )
        except KrexError as exc:
            self._client._http.protect_error(exc)
            raise exc from None

    async def flow(
        self,
        *,
        route_no: str | None = None,
        conzone_id: str | None = None,
        direction: FlowDirection | str | None = None,
        num_of_rows: int = 1000,
        page_no: int = 1,
    ) -> Page[TrafficFlow]:
        """0405 전체 응답을 한 번 조회한 뒤 로컬 필터와 페이지 분할을 적용한다."""
        try:
            if isinstance(direction, Direction):
                raise KrexInvalidParameterError(
                    "flow direction requires FlowDirection, not Direction"
                )
            direction_code = _optional_code(FlowDirection, direction, "direction")
            for name, value in (("num_of_rows", num_of_rows), ("page_no", page_no)):
                if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                    raise KrexInvalidParameterError(f"{name} must be a positive integer")
            for name, filter_value in (("route_no", route_no), ("conzone_id", conzone_id)):
                if filter_value is not None and (
                    not isinstance(filter_value, str) or not filter_value.strip()
                ):
                    raise KrexInvalidParameterError(f"{name} must be a non-empty string")
            page = await self.flow_all()
            items = tuple(
                item for item in page.items
                if (route_no is None or item.route_no == route_no)
                and (conzone_id is None or item.conzone_id == conzone_id)
                and (direction_code is None or item.direction == direction_code)
            )
            start = (page_no - 1) * num_of_rows
            return Page(
                items=items[start:start + num_of_rows],
                page_no=page_no,
                num_of_rows=num_of_rows,
                total_count=len(items),
                raw=page.raw,
            )
        except KrexError as exc:
            self._client._http.protect_error(exc)
            raise exc from None

    async def flow_all(self) -> Page[TrafficFlow]:
        """0405 전체 응답 한 개를 검증해 반환한다. 필터·페이지 분할·집계는 하지 않는다.

        각 VDS 행을 보존하며 공통 HTTP 재시도 정책은 그대로 적용한다.
        공급자가 모든 행의 수집시각을 같게 보장한다는 뜻은 아니다.
        """
        try:
            try:
                payload = await self._client._http.get_ex(
                    "/openapi/odtraffic/trafficAmountByRealtime"
                )
            except KrexNotFoundError:
                if self._client.strict_no_data:
                    raise
                return Page(items=(), total_count=0)
            # 형식 변경 검사를 행 파싱보다 먼저 한다 — 키 이름이 바뀌어 일부 행만 파싱에 실패하면
            # KrexPartialParseError(소비자가 격리할 수 있는 행 단위 오류)로 가려지지 않게.
            check_schema_drift(
                payload.items, _TRAFFIC_FLOW,
                endpoint="/openapi/odtraffic/trafficAmountByRealtime",
                mode=self._client.schema_drift,
            )
            page = _parse_traffic_flow_page(payload)
            return Page(items=page.items, total_count=page.total_count, raw=page.raw)
        except KrexError as exc:
            self._client._http.protect_error(exc)
            raise exc from None

    async def incident(
        self,
        *,
        acc_type_code: str | None = None,
        num_of_rows: int = 1000,
        page_no: int = 1,
    ) -> Page[Incident]:
        """0611 실시간 문자정보(돌발) 조회.

        구 `/openapi/trafficapi/incident`는 포털에서 제거되어 항상 404를
        반환하므로 `/openapi/burstInfo/realTimeSms`를 호출한다.
        """

        try:
            _require_positive_int(num_of_rows, "num_of_rows")
            _require_positive_int(page_no, "page_no")
            return _validate_realtime_sms_page(
                await self._client._page_ex(
                    "/openapi/burstInfo/realTimeSms",
                    {
                        "accTypeCode": acc_type_code,
                        "numOfRows": num_of_rows,
                        "pageNo": page_no,
                    },
                    _incident,
                    _INCIDENT,
                )
            )
        except KrexError as exc:
            self._client._http.protect_error(exc)
            raise exc from None

    async def vds_raw(self, **params: Any) -> Page[dict[str, Any]]:
        try:
            return await self._client._page_ex("/openapi/trafficapi/vdsRaw", params, dict)
        except KrexError as exc:
            self._client._http.protect_error(exc)
            raise exc from None

    async def avc_raw(self, *, vds_id: str, std_date: str, **params: Any) -> Page[dict[str, Any]]:
        try:
            _require(vds_id, "vds_id")
            _require(std_date, "std_date")
            query = dict(params)
            query["vdsId"] = vds_id
            query["stdDate"] = std_date
            return await self._client._page_ex("/openapi/trafficapi/avcRaw", query, dict)
        except KrexError as exc:
            self._client._http.protect_error(exc)
            raise exc from None


@dataclass(frozen=True, slots=True)
class TollfeeService:
    _client: KrexClient

    async def between_tollgates(
        self,
        *,
        start_unit_code: str,
        end_unit_code: str,
        car_type: CarType | str,
        discount_type: DiscountType | str | None = None,
        num_of_rows: int = 100,
        page_no: int = 1,
    ) -> Page[TollFee]:
        try:
            _require(start_unit_code, "start_unit_code")
            _require(end_unit_code, "end_unit_code")
            _require_positive_int(num_of_rows, "num_of_rows")
            _require_positive_int(page_no, "page_no")
            return await self._client._page_ex(
                "/openapi/tollfee/tollFeeBetweenTcs",
                {
                    "startUnitCode": start_unit_code,
                    "endUnitCode": end_unit_code,
                    "carType": coerce_code(CarType, car_type, "car_type"),
                    "discountType": _optional_code(DiscountType, discount_type, "discount_type"),
                    "numOfRows": num_of_rows,
                    "pageNo": page_no,
                },
                _toll_fee,
                _TOLL_FEE,
            )
        except KrexError as exc:
            self._client._http.protect_error(exc)
            raise exc from None

    async def tollgate_list(self, *, num_of_rows: int = 1000, page_no: int = 1) -> Page[Tollgate]:
        try:
            _require_positive_int(num_of_rows, "num_of_rows")
            _require_positive_int(page_no, "page_no")
            return await self._client._page_ex(
                "/openapi/business/openapibusinessunit",
                {"numOfRows": num_of_rows, "pageNo": page_no},
                _tollgate,
                _TOLLGATE,
            )
        except KrexError as exc:
            self._client._http.protect_error(exc)
            raise exc from None


@dataclass(frozen=True, slots=True)
class RestareaService:
    _client: KrexClient

    async def route_facilities(
        self,
        *,
        route_name: str | None = None,
        direction: str | None = None,
        service_area_name: str | None = None,
        route_code: str | None = None,
        service_area_code: str | None = None,
        num_of_rows: int = 1000,
        page_no: int = 1,
    ) -> Page[RestAreaRouteFacility]:
        try:
            _require_positive_int(num_of_rows, "num_of_rows")
            _require_positive_int(page_no, "page_no")
            return await self._client._page_ex(
                "/openapi/business/serviceAreaRoute",
                {
                    "routeName": route_name,
                    "direction": direction,
                    "serviceAreaName": service_area_name,
                    "routeCode": route_code,
                    "serviceAreaCode": service_area_code,
                    "numOfRows": num_of_rows,
                    "pageNo": page_no,
                },
                _rest_area_route_facility,
                _REST_AREA_ROUTE_FACILITY,
            )
        except KrexError as exc:
            self._client._http.protect_error(exc)
            raise exc from None

    async def list_all(
        self,
        *,
        rest_area_name: str | None = None,
        route_name: str | None = None,
        num_of_rows: int = 1000,
        page_no: int = 1,
    ) -> Page[RestArea]:
        try:
            _require_positive_int(num_of_rows, "num_of_rows")
            _require_positive_int(page_no, "page_no")
            return await self._client._page_go(
                "https://api.data.go.kr/openapi/tn_pubr_public_rest_area_api",
                {
                    "restAreaNm": rest_area_name,
                    "routeNm": route_name,
                    "numOfRows": num_of_rows,
                    "pageNo": page_no,
                },
                _rest_area,
                _REST_AREA,
                standard=True,
            )
        except KrexError as exc:
            self._client._http.protect_error(exc)
            raise exc from None

    async def weather(
        self,
        *,
        sdate: str | date | datetime,
        std_hour: str | int,
    ) -> Page[RestAreaWeather]:
        try:
            try:
                formatted_sdate = _format_sdate(sdate)
                formatted_hour = _format_hour(std_hour)
            except ValueError as exc:
                raise KrexInvalidParameterError(str(exc)) from None
            return await self._client._page_ex(
                "/openapi/restinfo/restWeatherList",
                {"sdate": formatted_sdate, "stdHour": formatted_hour},
                parse_rest_area_weather,
                _REST_AREA_WEATHER,
            )
        except KrexError as exc:
            self._client._http.protect_error(exc)
            raise exc from None

    async def latest_weather(
        self,
        *,
        when: datetime | None = None,
        lookback_hours: int = 48,
    ) -> Page[RestAreaWeather]:
        """`when` 이전 시간대부터 과거로 조회해 비어 있지 않은 첫 페이지를 반환합니다.

        `when`이 naive datetime이면 이미 KST인 것으로 간주합니다. UTC 등 다른
        시간대의 naive datetime을 넘기면 실제 시각과 최대 9시간 오차가
        발생하므로, tzinfo가 있는 datetime을 넘기는 것을 권장합니다.
        """

        try:
            if isinstance(lookback_hours, bool) or not isinstance(lookback_hours, int):
                raise KrexInvalidParameterError("lookback_hours must be an integer")
            if lookback_hours < 0:
                raise KrexInvalidParameterError("lookback_hours must be >= 0")
            if lookback_hours > _MAX_LATEST_WEATHER_LOOKBACK_HOURS:
                raise KrexInvalidParameterError(
                    f"lookback_hours must be <= {_MAX_LATEST_WEATHER_LOOKBACK_HOURS}"
                )
            base = _as_kst(when) if when is not None else datetime.now(KST)
            base = base.replace(minute=0, second=0, microsecond=0)
            last_raw: dict[str, Any] | None = None
            for offset in range(lookback_hours + 1):
                target = base - timedelta(hours=offset)
                try:
                    page = await self.weather(sdate=target, std_hour=target.hour)
                except KrexNotFoundError:
                    continue
                if page.items:
                    return page
                last_raw = page.raw
            return Page(items=(), raw=last_raw)
        except KrexError as exc:
            self._client._http.protect_error(exc)
            raise exc from None

    async def food_menus(
        self,
        *,
        std_rest_code: str | None = None,
        rest_area_name: str | None = None,
        route_code: str | None = None,
        num_of_rows: int = EX_MAX_ROWS,
        page_no: int = 1,
    ) -> Page[RestAreaFoodMenu]:
        """0502 휴게소 푸드메뉴현황.

        서버는 한 페이지 99행까지만 준다 — 99를 넘으면 거부한다.
        """
        try:
            _require_max_rows(num_of_rows)
            _require_positive_int(page_no, "page_no")
            return await self._client._page_ex(
                "/openapi/restinfo/restBestfoodList",
                {
                    "stdRestCd": std_rest_code,
                    "stdRestNm": rest_area_name,
                    "routeCd": route_code,
                    "numOfRows": num_of_rows,
                    "pageNo": page_no,
                },
                _rest_area_food_menu,
                _REST_AREA_FOOD_MENU,
            )
        except KrexError as exc:
            self._client._http.protect_error(exc)
            raise exc from None

    async def service_area_codes(
        self,
        *,
        std_rest_code: str | None = None,
        route_code: str | None = None,
    ) -> Page[RestAreaCode]:
        """0615 휴게소코드정보(하이쉼마루).

        서버가 페이지 인자를 무시하고 전체(약 583행)를 한 번에 준다.
        """
        try:
            return await self._client._page_ex(
                "/openapi/restinfo/hiwaySvarInfoList",
                {"svarCd": std_rest_code, "routeCd": route_code},
                _rest_area_code,
                _REST_AREA_CODE,
            )
        except KrexError as exc:
            self._client._http.protect_error(exc)
            raise exc from None

    async def locations(
        self,
        *,
        route_no: str | None = None,
        num_of_rows: int = EX_MAX_ROWS,
        page_no: int = 1,
    ) -> Page[RestAreaLocation]:
        """0124 휴게소 기준정보(경위도). 휴게소만 있다.

        서버 한 페이지 상한이 99행이라 넘으면 거부한다.
        """
        try:
            _require_max_rows(num_of_rows)
            _require_positive_int(page_no, "page_no")
            return await self._client._page_ex(
                "/openapi/locationinfo/locationinfoRest",
                {"routeNo": route_no, "numOfRows": num_of_rows, "pageNo": page_no},
                _rest_area_location,
                _REST_AREA_LOCATION,
            )
        except KrexError as exc:
            self._client._http.protect_error(exc)
            raise exc from None

    async def fuel_prices(
        self,
        *,
        route_name: str | None = None,
        direction: str | None = None,
        oil_company: str | None = None,
        service_area_name: str | None = None,
        route_code: str | None = None,
        service_area_code: str | None = None,
        num_of_rows: int = 1000,
        page_no: int = 1,
    ) -> Page[RestAreaFuelPrice]:
        try:
            _require_positive_int(num_of_rows, "num_of_rows")
            _require_positive_int(page_no, "page_no")
            return await self._client._page_ex(
                "/openapi/business/curStateStation",
                {
                    "routeName": route_name,
                    "direction": direction,
                    "oilCompany": oil_company,
                    "serviceAreaName": service_area_name,
                    "routeCode": route_code,
                    "serviceAreaCode": service_area_code,
                    "numOfRows": num_of_rows,
                    "pageNo": page_no,
                },
                _rest_area_fuel_price,
                _REST_AREA_FUEL_PRICE,
            )
        except KrexError as exc:
            self._client._http.protect_error(exc)
            raise exc from None

    async def convenience_facilities(
        self,
        *,
        direction: str | None = None,
        service_area_name: str | None = None,
        route_code: str | None = None,
        service_area_code: str | None = None,
        num_of_rows: int = 1000,
        page_no: int = 1,
    ) -> Page[dict[str, Any]]:
        try:
            _require_positive_int(num_of_rows, "num_of_rows")
            _require_positive_int(page_no, "page_no")
            return await self._client._page_ex(
                "/openapi/business/conveniServiceArea",
                {
                    "direction": direction,
                    "serviceAreaName": service_area_name,
                    "routeCode": route_code,
                    "serviceAreaCode": service_area_code,
                    "numOfRows": num_of_rows,
                    "pageNo": page_no,
                },
                dict,
            )
        except KrexError as exc:
            self._client._http.protect_error(exc)
            raise exc from None

    async def parking(self, **params: Any) -> Page[dict[str, Any]]:
        try:
            return await self._client._page_ex("/openapi/restinfo/restParking", params, dict)
        except KrexError as exc:
            self._client._http.protect_error(exc)
            raise exc from None

    async def wifi(self, **params: Any) -> Page[dict[str, Any]]:
        try:
            return await self._client._page_ex("/openapi/restinfo/restWifi", params, dict)
        except KrexError as exc:
            self._client._http.protect_error(exc)
            raise exc from None

    async def restroom(self, **params: Any) -> Page[dict[str, Any]]:
        try:
            return await self._client._page_ex("/openapi/restinfo/restRestroom", params, dict)
        except KrexError as exc:
            self._client._http.protect_error(exc)
            raise exc from None

    async def disabled_facility(self, **params: Any) -> Page[dict[str, Any]]:
        try:
            return await self._client._page_ex("/openapi/restinfo/restDisabled", params, dict)
        except KrexError as exc:
            self._client._http.protect_error(exc)
            raise exc from None

    async def bus_transit(self, **params: Any) -> Page[dict[str, Any]]:
        try:
            return await self._client._page_ex("/openapi/restinfo/restBus", params, dict)
        except KrexError as exc:
            self._client._http.protect_error(exc)
            raise exc from None


_SHELTER_COLUMNS = [
    "SHLTR_NM", "CTPRVN_NM", "SIGNGU_NM", "ROAD_KND", "ROAD_ROUTE_NM", "ROAD_ROUTE_NO",
    "ROAD_ROUTE_DRC", "RDNMADR", "LNMADR", "LATITUDE", "LONGITUDE", "TOT_ET", "PRKPLCE_CO",
    "TOILET_YN", "CCTV_CO", "ETC_CVNTL", "INSTITUTION_NM", "PHONE_NUMBER", "REFERENCE_DATE",
]
_SHELTER_SCHEMA = RowSchema({key: (key,) for key in _SHELTER_COLUMNS})


def _parse_shelter(row: dict[str, Any]) -> DrowsyShelter:
    def required(key: str) -> str:
        value = row.get(key)
        if not isinstance(value, str) or not value.strip():
            raise KrexParseError(f"졸음쉼터 필수 문자열 오류: {key}")
        return value.strip()

    def optional_text(key: str) -> str | None:
        value = row.get(key)
        if value is not None and not isinstance(value, str):
            raise KrexParseError(f"졸음쉼터 선택 문자열 오류: {key}")
        return strip_or_none(value)

    def count(key: str) -> int | None:
        value = strip_or_none(row.get(key))
        if value is None:
            return None
        if not value.isdecimal():
            raise KrexParseError(f"졸음쉼터 수량 오류: {key}")
        return int(value)

    try:
        lat = float(required("LATITUDE"))
        lon = float(required("LONGITUDE"))
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise KrexParseError("졸음쉼터 좌표 범위 오류")
        return DrowsyShelter(
            name=required("SHLTR_NM"), route_no=required("ROAD_ROUTE_NO"),
            route_name=required("ROAD_ROUTE_NM"), direction=required("ROAD_ROUTE_DRC"),
            latitude=lat, longitude=lon, parking_spaces=count("PRKPLCE_CO"),
            has_toilet=to_bool_yn(row.get("TOILET_YN")), cctv_count=count("CCTV_CO"),
            amenities=optional_text("ETC_CVNTL"),
            road_address=optional_text("RDNMADR"),
            lot_address=optional_text("LNMADR"),
            reference_date=date.fromisoformat(required("REFERENCE_DATE")), raw=row,
        )
    except ValueError as exc:
        raise KrexParseError("졸음쉼터 행 변환 오류") from exc


@dataclass(frozen=True, slots=True)
class FacilityService:
    _client: KrexClient

    async def tollgate_info(self, **params: Any) -> Page[dict[str, Any]]:
        try:
            return await self._client._page_go(
                "https://apis.data.go.kr/B552061/TollgateInfoService/getTollgateInfo",
                params,
                dict,
            )
        except KrexError as exc:
            self._client._http.protect_error(exc)
            raise exc from None

    async def drowsy_shelters(self) -> Page[DrowsyShelter]:
        """한국도로공사 전국 졸음쉼터 전체 목록을 키 없이 조회한다."""
        data = await self._client._http.get_shelter_download(_SHELTER_COLUMNS)
        check_schema_drift(
            data.items, _SHELTER_SCHEMA, endpoint="15028203", mode=self._client.schema_drift
        )
        return Page[DrowsyShelter](
            items=tuple(_parse_shelter(row) for row in data.items),
            total_count=data.total_count, page_no=1, num_of_rows=data.num_of_rows,
        )

    async def drowsy_shelter(self, **params: Any) -> Page[dict[str, Any]]:
        try:
            return await self._client._page_ex("/openapi/restinfo/drowsyShelter", params, dict)
        except KrexError as exc:
            self._client._http.protect_error(exc)
            raise exc from None

    async def shoulder_lane(self, **params: Any) -> Page[dict[str, Any]]:
        try:
            return await self._client._page_go(
                "https://apis.data.go.kr/B552061/ShoulderLaneService/getShoulderLane",
                params,
                dict,
            )
        except KrexError as exc:
            self._client._http.protect_error(exc)
            raise exc from None


@dataclass(frozen=True, slots=True)
class AdminService:
    _client: KrexClient

    async def procurement_contracts(self, **params: Any) -> Page[dict[str, Any]]:
        try:
            return await self._client._page_go(
                "https://apis.data.go.kr/B552061/ProcurementContractService/getContracts",
                params,
                dict,
            )
        except KrexError as exc:
            self._client._http.protect_error(exc)
            raise exc from None


@dataclass(frozen=True, slots=True)
class ReferenceService:
    _client: KrexClient

    def api_catalog(
        self,
        *,
        provider: str | None = None,
        namespace: str | None = None,
    ) -> tuple[ApiCatalogItem, ...]:
        return get_api_catalog(provider=provider, namespace=namespace)

    def routes(self) -> tuple[Route, ...]:
        return tuple(
            Route(route_no=code, route_name=name, short_name=name.replace("고속도로", "선"))
            for code, name in ROUTE_NAMES.items()
        )

    def common_codes(self) -> dict[str, dict[str, str]]:
        return {
            "car_type": {item.value: item.label for item in CarType},
            "tcs_type": {item.value: item.label for item in TCSType},
            "road_operator": {item.value: item.label for item in RoadOperator},
            "in_out": {item.value: item.label for item in IOType},
            "time_unit": {item.value: item.label for item in TimeUnit},
            "direction": {item.value: item.label for item in Direction},
            "flow_direction": {item.value: item.label for item in FlowDirection},
            "congestion": {item.value: item.label for item in CongestionLevel},
            "discount": {item.value: item.label for item in DiscountType},
            "menu_season": {item.value: item.label for item in MenuSeason},
            "service_area_class": {item.value: item.label for item in ServiceAreaClass},
            "coordinate_system": {item.value: item.label for item in CoordinateSystem},
        }


def _parse_page(
    payload: NormalizedPayload,
    parser: Callable[[dict[str, Any]], T],
    *,
    partial_error_code: str = "PARTIAL_PARSE_ERROR",
    partial_error_prefix: str = "response contains invalid records",
) -> Page[T]:
    parsed = []
    first_error: tuple[Exception, dict[str, Any]] | None = None
    for row in payload.items:
        try:
            parsed.append(parser(row))
        except (KeyError, TypeError, ValueError) as exc:
            if first_error is None:
                first_error = (exc, row)
    if first_error is not None:
        if not parsed:
            error, error_row = first_error
            raise KrexParseError(
                f"failed to parse response record: {error}", response=error_row
            ) from error
        raise KrexPartialParseError(
            f"{partial_error_prefix} "
            f"(received_rows={len(payload.items)}, parsed_rows={len(parsed)}, "
            f"invalid_rows={len(payload.items) - len(parsed)})",
            code=partial_error_code,
            response=payload.raw,
            items=tuple(parsed),
            received_rows=len(payload.items),
        )
    return Page(
        items=tuple(parsed),
        page_no=payload.page_no,
        num_of_rows=payload.num_of_rows,
        total_count=payload.total_count,
        raw=payload.raw,
    )


def _validate_realtime_sms_page(page: Page[Incident]) -> Page[Incident]:
    """실시간 문자정보의 명시적 snapshot envelope를 검증한다.

    이 endpoint는 정상 응답에도 ``code``가 없으므로 EX 공통 success-code만으로는
    오류 본문과 빈 snapshot을 구분할 수 없다. ``realTimeSMSList``와 non-negative
    ``count``가 함께 있을 때만 호출자가 authoritative snapshot으로 사용할 수 있다.
    """
    raw = page.raw
    if not isinstance(raw, dict) or "realTimeSMSList" not in raw:
        raise KrexParseError(
            "realTimeSms response did not contain realTimeSMSList",
            response=raw,
        )
    raw_items = raw["realTimeSMSList"]
    if not isinstance(raw_items, (dict, list)):
        raise KrexParseError(
            "realTimeSms.realTimeSMSList must be an object or list of objects",
            response=raw,
        )
    if "count" not in raw or page.total_count is None or page.total_count < 0:
        raise KrexParseError(
            "realTimeSms response did not contain a non-negative count",
            response=raw,
        )
    if len(page.items) > page.total_count:
        raise KrexParseError(
            "realTimeSms item count exceeded response count",
            response=raw,
        )
    return page


# --- 원천 키 표 -------------------------------------------------------------------
# 파서마다 "모델 필드 → 원천 키(alias)" 표 하나를 두고 파서와 형식 변경 검사가 같이 쓴다
# (`_drift.py`). 새 alias는 표에만 더한다. 2026-12-02 실응답으로 키 집합을 대조했다
# (`tests/data/schema-drift/`; 0405·0508은 `tests/fixtures/`, 0502·0615·0124는
# `tests/data/restarea-food/` 실응답). 표본이 없는 표는 `verified=False`다.

_TRAFFIC_BY_IC = RowSchema({
    "collected_date": ("stdDate", "collectedDate", "sumDate"),
    "collected_time": ("stdTime", "collectedTime", "sumTm"),
    "unit_code": ("unitCode",),
    "unit_name": ("unitName",),
    "in_out": ("inOutType", "inoutType"),
    "tcs_type": ("tcsType",),
    "car_type": ("carType",),
    "traffic_volume": ("trafficVol", "trafficVolume", "trafficAmout"),
})

_TRAFFIC_FLOW = RowSchema(
    {
        "vds_id": ("vdsId",),
        "conzone_id": ("conzoneId", "conzoneID"),
        "conzone_name": ("conzoneName",),
        "route_no": ("routeNo",),
        "route_name": ("routeName",),
        # 현행 `updownTypeCode`(S/E)와 과거 `dirType`/`directionCode`.
        "direction": ("updownTypeCode", "dirType", "directionCode"),
        "speed": ("speed", "avgSpeed"),
        "free_flow_speed": ("tmFreeFlow", "freeFlowSpeed"),
        # 현행 `grade`와 과거 `congestionLevel`/`conzoneGrade`.
        "congestion_level": ("grade", "congestionLevel", "conzoneGrade"),
        # 현행 `stdDate`+`stdHour`와 과거 `updTime` 계열.
        "updated_at": ("stdDate", "stdHour", "updTime", "updateTime", "updatedAt"),
    },
    # 현행 0405는 자유속도를 주지 않는다(endpoints.md, 2026-09-19 공식 메타데이터) — 늘 None.
    optional=frozenset({"free_flow_speed"}),
)

_INCIDENT = RowSchema({
    "occurred_date": ("accDate",),
    "occurred_time": ("accHour",),
    "incident_type": ("accType",),
    "incident_type_code": ("accTypeCode",),
    "direction": ("startEndTypeCode",),
    "message": ("smsText",),
    "point_name": ("accPointNM",),
    "route_no": ("nosunNM",),
    "route_name": ("roadNM",),
    "process_status": ("accProcessNM",),
    "process_status_code": ("accProcessCode",),
    "latitude": ("latitude",),
    # 포털 명세상 '돌발시작이정경도'(경도)가 `altitude` 키로 내려온다. 고도가 아니다.
    "longitude": ("altitude",),
    "congestion_length": ("lateLength",),
    "series_no": ("seriesNM",),
})

# 통행료 두 표는 미검증이다: `tollFeeBetweenTcs`·`openapibusinessunit`이 2026-12-02 HTTP 404라
# 실응답을 뜨지 못했다. 원천 문서·기존 파서 이름이다(`_drift.py`의 승격 절차).
_TOLL_FEE = RowSchema({
    "start_unit_code": ("startUnitCode",),
    "start_unit_name": ("startUnitName",),
    "end_unit_code": ("endUnitCode",),
    "end_unit_name": ("endUnitName",),
    "car_type": ("carType",),
    "discount_type": ("discountType",),
    "route_count": ("routeCount",),
    "total_length_km": ("totalLength", "totalLengthKm"),
    "travel_time_min": ("travelTime", "travelTimeMin"),
    "toll_fee": ("tollFee",),
    "toll_fee_night": ("tollFeeNight",),
    "toll_fee_rush": ("tollFeeRush",),
}, verified=False)

_TOLLGATE = RowSchema({
    "unit_code": ("unitCode",),
    "unit_name": ("unitName",),
    "route_no": ("routeNo",),
    "route_name": ("routeName",),
    "ex_div_code": ("exDivCode",),
    "x": ("xValue", "x"),
    "y": ("yValue", "y"),
    "head_office_code": ("headOfficeCode",),
    "branch_office_code": ("branchOfficeCode",),
}, verified=False)

_REST_AREA = RowSchema({
    "name": ("entrpsNm", "restAreaNm", "serviceAreaName"),
    # data.go.kr 표준데이터는 2026-09 기준일 판부터 필드 이름을 바꿨다
    # (`roadRouteNm`·`roadRouteDrc`·`oltYn`·`lpgYn`·`elctyYn`). 옛 이름도 계속 읽는다.
    "route_name": ("roadRouteNm", "routeNm", "routeName"),
    "direction": ("roadRouteDrc", "directionContent", "direction"),
    "lat": ("lat", "latitude", "lcLatitude", "위도", "ycoord"),
    "lon": ("lon", "longitude", "lng", "lcLongitude", "경도", "xcoord"),
    "has_gas_station": ("oltYn", "gasStnYn"),
    "has_lpg_station": ("lpgYn", "lpgStnYn"),
    "has_ev_charger": ("elctyYn", "evChargYn"),
    "phone_number": ("phoneNumber", "tel"),
    "reference_date": ("referenceDate",),
})

_REST_AREA_ROUTE_FACILITY = RowSchema(
    {
        "route_code": ("routeCode",),
        "service_area_code": ("serviceAreaCode",),
        "service_area_code2": ("serviceAreaCode2",),
        "route_name": ("routeName",),
        "direction": ("direction",),
        "service_area_name": ("serviceAreaName",),
        "phone_number": ("telNo", "phoneNumber", "tel"),
        "address": ("svarAddr", "addr", "address"),
        "brand": ("brand",),
        "convenience": ("convenience",),
        "has_maintenance": ("maintenanceYn",),
        "is_truck_rest_area": ("truckSaYn",),
        "representative_food": ("batchMenu", "representativeFood"),
    },
    # 2026-12-02 실응답 99행 어디에도 `batchMenu`가 없다(대체 키도 없음) — 원천이 대표음식을
    # 더 주지 않는 것으로 본다. 늘 None이다. 대표음식은 0502 `food_menus()`의 `is_best`로 본다.
    optional=frozenset({"representative_food"}),
)

_REST_AREA_FUEL_PRICE = RowSchema({
    "route_code": ("routeCode",),
    "service_area_code": ("serviceAreaCode",),
    "service_area_code2": ("serviceAreaCode2",),
    "route_name": ("routeName",),
    "direction": ("direction",),
    "oil_company": ("oilCompany",),
    "has_lpg": ("lpgYn",),
    "service_area_name": ("serviceAreaName",),
    "phone_number": ("telNo", "phoneNumber", "tel"),
    "address": ("svarAddr", "addr", "address"),
    "gasoline_price": ("gasolinePrice",),
    "diesel_price": ("diselPrice", "dieselPrice"),
    "lpg_price": ("lpgPrice",),
})

# 2026-12-02 19시 실응답(187행, `tests/data/schema-drift/restWeatherList.json`)으로 대조했다.
_REST_AREA_WEATHER = RowSchema({
    "x": ("xValue", "x"),
    "y": ("yValue", "y"),
    "sdate": ("sdate",),
    "std_hour": ("stdHour",),
    "unit_code": ("unitCode",),
    "unit_name": ("unitName",),
    "route_no": ("routeNo",),
    "route_name": ("routeName",),
    "direction_code": ("updownTypeCode", "directionCode"),
    "address": ("svarAddr", "addr", "address"),
    "measurement_station": ("measurement", "measurementStation"),
    "weather": ("weatherContents", "weather"),
    "temperature": ("tempValue", "temperature"),
    "humidity": ("humidityValue", "humidity"),
    "wind_speed": ("windValue", "windSpeed"),
    "wind_direction_code": ("windContents", "windDirectionCode"),
    "rainfall": ("rainfallValue", "rainfall"),
    "rainfall_strength": (
        "rainfallstrengthValue", "rainfallStrengthValue", "rainfallStrength",
    ),
    "new_snow": ("newsnowValue", "newSnow"),
    "snow": ("snowValue", "snow"),
    "cloud": ("cloudValue", "cloud"),
    "dew_point": ("dewValue", "dewPoint"),
})

_REST_AREA_FOOD_MENU = RowSchema({
    "std_rest_code": ("stdRestCd",),
    "rest_area_name": ("stdRestNm",),
    "rest_code": ("restCd",),
    "seq": ("seq",),
    "food_name": ("foodNm",),
    "price": ("foodCost",),
    "description": ("etc",),
    "ingredients": ("foodMaterial",),
    "is_recommended": ("recommendyn",),
    "is_best": ("bestfoodyn",),
    "is_premium": ("premiumyn",),
    "season": ("seasonMenu",),
    "app_listed": ("app",),
    "route_code": ("routeCd",),
    "route_name": ("routeNm",),
    "address": ("svarAddr",),
    "menu_updated_on": ("lastDtime",),
    "source_updated_on": ("lsttmAltrDttm",),
})

_REST_AREA_CODE = RowSchema({
    "std_rest_code": ("svarCd",),
    "name": ("svarNm",),
    "facility_class": ("svarGsstClssCd",),
    "direction": ("gudClssCd",),
    "route_code": ("routeCd",),
    "route_name": ("routeNm",),
    "service_area_code": ("bsopAdtnlFcltCd",),
    "address": ("svarAddr",),
    "postal_code": ("pstnoCd",),
    "phone_number": ("rprsTelNo",),
    "head_office_code": ("hdqrCd",),
    "head_office_name": ("hdqrNm",),
    "branch_office_code": ("mtnofCd",),
    "branch_office_name": ("mtnofNm",),
})

_REST_AREA_LOCATION = RowSchema({
    "x": ("xValue",),
    "y": ("yValue",),
    "unit_code": ("unitCode",),
    "unit_name": ("unitName",),
    "std_rest_code": ("stdRestCd",),
    "service_area_code": ("serviceAreaCode",),
    "route_no": ("routeNo",),
    "route_name": ("routeName",),
})


def _traffic_by_ic(row: dict[str, Any]) -> TrafficByIc:
    s = _TRAFFIC_BY_IC
    return TrafficByIc(
        collected_date=to_date_or_none(_get(row, *s["collected_date"])),
        collected_time=strip_or_none(_get(row, *s["collected_time"])),
        unit_code=str(_required(row, *s["unit_code"])).strip(),
        unit_name=strip_or_none(_get(row, *s["unit_name"])),
        in_out=_enum_or_none(IOType, _get(row, *s["in_out"])),
        tcs_type=_enum_or_none(TCSType, _get(row, *s["tcs_type"])),
        car_type=_enum_or_none(CarType, _get(row, *s["car_type"])),
        traffic_volume=to_int_or_none(_get(row, *s["traffic_volume"])),
        raw=row,
    )


def _parse_traffic_flow_page(payload: NormalizedPayload) -> Page[TrafficFlow]:
    """0405는 전체 목록을 반환하므로 누락된 목록·건수·부분 파싱을 거부한다."""
    raw = payload.raw
    raw_items = raw.get("list")
    count = raw.get("count")
    if not isinstance(raw_items, (dict, list)) or raw_items == {}:
        raise KrexParseError("traffic flow response must contain a list or record", response=raw)
    if (
        isinstance(count, bool)
        or not isinstance(count, (int, str))
        or not str(count).isascii()
        or not str(count).isdigit()
        or int(count) != len(payload.items)
    ):
        raise KrexParseError("traffic flow count must match the complete list", response=raw)
    return _parse_page(
        payload,
        _traffic_flow,
        partial_error_code="TRAFFIC_FLOW_INVALID_RECORDS",
        partial_error_prefix="traffic flow response contains invalid records",
    )


def _traffic_flow(row: dict[str, Any]) -> TrafficFlow:
    # 방향·등급·시각은 현행 키와 과거 키의 해석이 달라 아래에서 키별로 읽는다(`_TRAFFIC_FLOW` 주석).
    s = _TRAFFIC_FLOW
    conzone_id = strip_or_none(_required(row, *s["conzone_id"]))
    direction: FlowDirection | Direction | None = _enum_or_none(
        Direction, _get(row, "dirType", "directionCode")
    )
    if "updownTypeCode" in row:
        # 0405의 S/E는 South/East가 아니라 기점/종점 방향이다.
        # 제공기관의 공백/NULL은 방향 결측이며 미지의 비어 있지 않은 코드는 거부한다.
        flow_direction = strip_or_none(row["updownTypeCode"])
        direction = FlowDirection(flow_direction) if flow_direction is not None else None
    congestion_level = _enum_or_none(
        CongestionLevel, _get(row, "congestionLevel", "conzoneGrade")
    )
    if "grade" in row:
        raw_grade = strip_or_none(row["grade"])
        if raw_grade is None:
            congestion_level = None
        else:
            congestion_level = {
                "0": None, "1": CongestionLevel.SMOOTH,
                "2": CongestionLevel.SLOW, "3": CongestionLevel.STOP,
            }[raw_grade]
    updated_at = strip_or_none(_get(row, "updTime", "updateTime", "updatedAt"))
    if "stdDate" in row or "stdHour" in row:
        day = str(_required(row, "stdDate")).strip()
        hour = str(_required(row, "stdHour")).strip()
        if (
            len(day) != 8 or len(hour) != 4
            or not (day + hour).isascii() or not (day + hour).isdigit()
        ):
            raise ValueError("traffic flow stdDate/stdHour must be YYYYMMDD/HHMM")
        updated_at = datetime.strptime(day + hour, "%Y%m%d%H%M").strftime("%Y%m%d%H%M")
    speed = to_float_or_none(_get(row, *s["speed"]))
    if speed is not None and speed < 0:
        speed = None
    return TrafficFlow(
        vds_id=strip_or_none(_get(row, *s["vds_id"])),
        conzone_id=conzone_id,
        conzone_name=strip_or_none(_get(row, *s["conzone_name"])),
        route_no=strip_or_none(_get(row, *s["route_no"])),
        route_name=strip_or_none(_get(row, *s["route_name"])),
        direction=direction,
        speed=speed,
        free_flow_speed=to_float_or_none(_get(row, *s["free_flow_speed"])),
        congestion_level=congestion_level,
        updated_at=updated_at,
        raw=row,
    )


def _incident(row: dict[str, Any]) -> Incident:
    s = _INCIDENT
    return Incident(
        occurred_date=strip_or_none(_get(row, *s["occurred_date"])),
        occurred_time=strip_or_none(_get(row, *s["occurred_time"])),
        incident_type=strip_or_none(_get(row, *s["incident_type"])),
        incident_type_code=strip_or_none(_get(row, *s["incident_type_code"])),
        direction=strip_or_none(_get(row, *s["direction"])),
        message=strip_or_none(_get(row, *s["message"])),
        point_name=strip_or_none(_get(row, *s["point_name"])),
        route_no=strip_or_none(_get(row, *s["route_no"])),
        route_name=strip_or_none(_get(row, *s["route_name"])),
        process_status=strip_or_none(_get(row, *s["process_status"])),
        process_status_code=strip_or_none(_get(row, *s["process_status_code"])),
        latitude=to_float_or_none(_get(row, *s["latitude"])),
        longitude=to_float_or_none(_get(row, *s["longitude"])),
        congestion_length=to_float_or_none(_get(row, *s["congestion_length"])),
        series_no=to_int_or_none(_get(row, *s["series_no"])),
        raw=row,
    )


def _toll_fee(row: dict[str, Any]) -> TollFee:
    s = _TOLL_FEE
    return TollFee(
        start_unit_code=str(_required(row, *s["start_unit_code"])),
        start_unit_name=strip_or_none(_get(row, *s["start_unit_name"])),
        end_unit_code=str(_required(row, *s["end_unit_code"])),
        end_unit_name=strip_or_none(_get(row, *s["end_unit_name"])),
        car_type=_enum_or_none(CarType, _get(row, *s["car_type"])),
        discount_type=_enum_or_none(DiscountType, _get(row, *s["discount_type"])),
        route_count=to_int_or_none(_get(row, *s["route_count"])),
        total_length_km=to_float_or_none(_get(row, *s["total_length_km"])),
        travel_time_min=to_int_or_none(_get(row, *s["travel_time_min"])),
        toll_fee=to_int_or_none(_get(row, *s["toll_fee"])),
        toll_fee_night=to_int_or_none(_get(row, *s["toll_fee_night"])),
        toll_fee_rush=to_int_or_none(_get(row, *s["toll_fee_rush"])),
        raw=row,
    )


def _tollgate(row: dict[str, Any]) -> Tollgate:
    s = _TOLLGATE
    x = to_float_or_none(_get(row, *s["x"]))
    y = to_float_or_none(_get(row, *s["y"]))
    raw_coordinate = _raw_coordinate(x, y)
    return Tollgate(
        unit_code=str(_required(row, *s["unit_code"])),
        unit_name=str(_required(row, *s["unit_name"])),
        route_no=strip_or_none(_get(row, *s["route_no"])),
        route_name=strip_or_none(_get(row, *s["route_name"])),
        ex_div_code=strip_or_none(_get(row, *s["ex_div_code"])),
        x=x,
        y=y,
        head_office_code=strip_or_none(_get(row, *s["head_office_code"])),
        branch_office_code=strip_or_none(_get(row, *s["branch_office_code"])),
        raw=row,
        raw_coordinate=raw_coordinate,
    )


def _rest_area(row: dict[str, Any]) -> RestArea:
    s = _REST_AREA
    lon, lat = _wgs84_from_lon_lat(
        to_float_or_none(_get(row, *s["lon"])), to_float_or_none(_get(row, *s["lat"]))
    )
    return RestArea(
        name=str(_required(row, *s["name"])),
        route_name=strip_or_none(_get(row, *s["route_name"])),
        direction=strip_or_none(_get(row, *s["direction"])),
        lat=lat,
        lon=lon,
        has_gas_station=to_bool_yn(_get(row, *s["has_gas_station"])),
        has_lpg_station=to_bool_yn(_get(row, *s["has_lpg_station"])),
        has_ev_charger=to_bool_yn(_get(row, *s["has_ev_charger"])),
        phone_number=strip_or_none(_get(row, *s["phone_number"])),
        reference_date=to_date_or_none(_get(row, *s["reference_date"])),
        raw=row,
    )


def _rest_area_route_facility(row: dict[str, Any]) -> RestAreaRouteFacility:
    s = _REST_AREA_ROUTE_FACILITY
    return RestAreaRouteFacility(
        route_code=strip_or_none(_get(row, *s["route_code"])),
        service_area_code=str(_required(row, *s["service_area_code"])),
        service_area_code2=strip_or_none(_get(row, *s["service_area_code2"])),
        route_name=strip_or_none(_get(row, *s["route_name"])),
        direction=strip_or_none(_get(row, *s["direction"])),
        service_area_name=strip_or_none(_get(row, *s["service_area_name"])),
        phone_number=strip_or_none(_get(row, *s["phone_number"])),
        address=strip_or_none(_get(row, *s["address"])),
        brand=strip_or_none(_get(row, *s["brand"])),
        convenience=strip_or_none(_get(row, *s["convenience"])),
        has_maintenance=to_bool_yn(_get(row, *s["has_maintenance"])),
        is_truck_rest_area=to_bool_yn(_get(row, *s["is_truck_rest_area"])),
        representative_food=strip_or_none(_get(row, *s["representative_food"])),
        raw=row,
    )


def _rest_area_fuel_price(row: dict[str, Any]) -> RestAreaFuelPrice:
    s = _REST_AREA_FUEL_PRICE
    return RestAreaFuelPrice(
        route_code=strip_or_none(_get(row, *s["route_code"])),
        service_area_code=str(_required(row, *s["service_area_code"])),
        service_area_code2=strip_or_none(_get(row, *s["service_area_code2"])),
        route_name=strip_or_none(_get(row, *s["route_name"])),
        direction=strip_or_none(_get(row, *s["direction"])),
        oil_company=strip_or_none(_get(row, *s["oil_company"])),
        has_lpg=to_bool_yn(_get(row, *s["has_lpg"])),
        service_area_name=strip_or_none(_get(row, *s["service_area_name"])),
        phone_number=strip_or_none(_get(row, *s["phone_number"])),
        address=strip_or_none(_get(row, *s["address"])),
        gasoline_price=to_int_or_none(_get(row, *s["gasoline_price"])),
        diesel_price=to_int_or_none(_get(row, *s["diesel_price"])),
        lpg_price=to_int_or_none(_get(row, *s["lpg_price"])),
        raw=row,
    )


def parse_rest_area_weather(row: dict[str, Any]) -> RestAreaWeather:
    """휴게소 기상 원문 한 행을 HTTP client와 동일한 DTO로 다시 해석한다.

    응답 code/list/페이지 완결성은 이 행만으로 검증하지 않는다. 원래 raw,
    선행 0 코드, KST 시각과 결측 처리 규칙을 유지하며 네트워크를 호출하지 않는다.
    한 행만 보므로 형식 변경(schema drift) 검사도 하지 않는다 — 그것은 페이지 단위다.
    """
    s = _REST_AREA_WEATHER
    x = _weather_float_or_none(_get(row, *s["x"]))
    y = _weather_float_or_none(_get(row, *s["y"]))
    lon, lat = _wgs84_from_lon_lat(x, y)
    sdate = _required(row, *s["sdate"])
    std_hour = _required(row, *s["std_hour"])
    return RestAreaWeather(
        observed_at=_parse_rest_area_weather_observed_at(sdate, std_hour),
        sdate=_format_sdate(sdate),
        std_hour=_format_hour(std_hour),
        unit_code=str(_required(row, *s["unit_code"])).strip(),
        unit_name=str(_required(row, *s["unit_name"])).strip(),
        route_no=strip_or_none(_get(row, *s["route_no"])),
        route_name=strip_or_none(_get(row, *s["route_name"])),
        direction_code=strip_or_none(_get(row, *s["direction_code"])),
        lat=lat,
        lon=lon,
        address=strip_or_none(_get(row, *s["address"])),
        measurement_station=strip_or_none(_get(row, *s["measurement_station"])),
        weather=strip_or_none(_get(row, *s["weather"])),
        temperature=_weather_float_or_none(_get(row, *s["temperature"])),
        humidity=_weather_float_or_none(_get(row, *s["humidity"])),
        wind_speed=_weather_float_or_none(_get(row, *s["wind_speed"])),
        wind_direction_code=strip_or_none(_get(row, *s["wind_direction_code"])),
        rainfall=_weather_float_or_none(_get(row, *s["rainfall"])),
        rainfall_strength=_weather_float_or_none(_get(row, *s["rainfall_strength"])),
        new_snow=_weather_float_or_none(_get(row, *s["new_snow"])),
        snow=_weather_float_or_none(_get(row, *s["snow"])),
        cloud=_weather_float_or_none(_get(row, *s["cloud"])),
        dew_point=_weather_float_or_none(_get(row, *s["dew_point"])),
        raw=row,
        raw_coordinate=_raw_coordinate(x, y),
    )


def _rest_area_food_menu(row: dict[str, Any]) -> RestAreaFoodMenu:
    s = _REST_AREA_FOOD_MENU
    return RestAreaFoodMenu(
        std_rest_code=str(_required(row, *s["std_rest_code"])).strip(),
        rest_area_name=strip_or_none(_get(row, *s["rest_area_name"])),
        rest_code=strip_or_none(_get(row, *s["rest_code"])),
        seq=str(_required(row, *s["seq"])).strip(),
        food_name=str(_required(row, *s["food_name"])).strip(),
        price=to_int_or_none(_get(row, *s["price"])),
        description=strip_or_none(_get(row, *s["description"])),
        ingredients=strip_or_none(_get(row, *s["ingredients"])),
        is_recommended=to_bool_yn(_get(row, *s["is_recommended"])),
        is_best=to_bool_yn(_get(row, *s["is_best"])),
        is_premium=to_bool_yn(_get(row, *s["is_premium"])),
        season=_enum_or_none(MenuSeason, _upper_or_none(_get(row, *s["season"]))),
        app_listed=to_bool_yn(_get(row, *s["app_listed"])),
        route_code=strip_or_none(_get(row, *s["route_code"])),
        route_name=strip_or_none(_get(row, *s["route_name"])),
        address=strip_or_none(_get(row, *s["address"])),
        menu_updated_on=to_date_or_none(_get(row, *s["menu_updated_on"])),
        source_updated_on=to_date_or_none(_get(row, *s["source_updated_on"])),
        raw=row,
    )


def _rest_area_code(row: dict[str, Any]) -> RestAreaCode:
    s = _REST_AREA_CODE
    return RestAreaCode(
        std_rest_code=str(_required(row, *s["std_rest_code"])).strip(),
        name=str(_required(row, *s["name"])).strip(),
        facility_class=_enum_or_none(ServiceAreaClass, _get(row, *s["facility_class"])),
        direction=_enum_or_none(Direction, _get(row, *s["direction"])),
        route_code=strip_or_none(_get(row, *s["route_code"])),
        route_name=strip_or_none(_get(row, *s["route_name"])),
        service_area_code=strip_or_none(_get(row, *s["service_area_code"])),
        address=strip_or_none(_get(row, *s["address"])),
        postal_code=strip_or_none(_get(row, *s["postal_code"])),
        phone_number=strip_or_none(_get(row, *s["phone_number"])),
        head_office_code=strip_or_none(_get(row, *s["head_office_code"])),
        head_office_name=strip_or_none(_get(row, *s["head_office_name"])),
        branch_office_code=strip_or_none(_get(row, *s["branch_office_code"])),
        branch_office_name=strip_or_none(_get(row, *s["branch_office_name"])),
        raw=row,
    )


def _rest_area_location(row: dict[str, Any]) -> RestAreaLocation:
    s = _REST_AREA_LOCATION
    lon, lat = _wgs84_from_lon_lat(
        to_float_or_none(_get(row, *s["x"])), to_float_or_none(_get(row, *s["y"]))
    )
    return RestAreaLocation(
        unit_code=str(_required(row, *s["unit_code"])).strip(),
        unit_name=str(_required(row, *s["unit_name"])).strip(),
        std_rest_code=strip_or_none(_get(row, *s["std_rest_code"])),
        service_area_code=strip_or_none(_get(row, *s["service_area_code"])),
        route_no=strip_or_none(_get(row, *s["route_no"])),
        route_name=strip_or_none(_get(row, *s["route_name"])),
        lat=lat,
        lon=lon,
        raw=row,
    )


def _require_positive_int(value: int, field: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise KrexInvalidParameterError(f"{field} must be a positive integer")


def _require_max_rows(num_of_rows: int) -> None:
    if (
        isinstance(num_of_rows, bool)
        or not isinstance(num_of_rows, int)
        or not 1 <= num_of_rows <= EX_MAX_ROWS
    ):
        raise KrexInvalidParameterError(f"num_of_rows must be between 1 and {EX_MAX_ROWS}")


def _clean(params: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in params.items() if value is not None}


def _require(value: str | None, field: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise KrexInvalidParameterError(f"{field} must not be empty")


def _as_kst(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=KST)
    return value.astimezone(KST)


def _format_sdate(value: Any) -> str:
    if isinstance(value, datetime):
        return _as_kst(value).strftime("%Y%m%d")
    if isinstance(value, date):
        return value.strftime("%Y%m%d")
    text = str(value).strip()
    if len(text) != 8 or not text.isascii() or not text.isdigit():
        raise ValueError("sdate must be YYYYMMDD")
    date(int(text[:4]), int(text[4:6]), int(text[6:8]))
    return text


def _format_hour(value: Any) -> str:
    text = str(value).strip()
    if text == "":
        raise ValueError("std_hour must not be empty")
    hour = int(text)
    if not 0 <= hour <= 23:
        raise ValueError("std_hour must be between 0 and 23")
    return f"{hour:02d}"


def _parse_rest_area_weather_observed_at(sdate: Any, std_hour: Any) -> datetime:
    raw = f"{_format_sdate(sdate)}{_format_hour(std_hour)}"
    return datetime.strptime(raw, "%Y%m%d%H").replace(tzinfo=KST)


def _weather_float_or_none(value: Any) -> float | None:
    try:
        number = to_float_or_none(value)
    except ValueError:
        return None
    if number is None or number <= -99.0:
        return None
    return number


def _optional_code(enum_type: type[E], value: E | str | None, field: str) -> str | None:
    if value is None:
        return None
    return coerce_code(enum_type, value, field)


def _upper_or_none(value: Any) -> str | None:
    text = strip_or_none(value)
    return text.upper() if text is not None else None


def _enum_or_none(enum_type: type[E], value: Any) -> E | None:
    text = strip_or_none(value)
    if text is None:
        return None
    return enum_type(text)


def _get(row: dict[str, Any], *names: str) -> Any:
    fallback: Any = None
    fallback_found = False
    for name in names:
        if name not in row:
            continue
        value = row[name]
        if strip_or_none(value) is not None:
            return value
        if not fallback_found:
            fallback = value
            fallback_found = True
    return fallback


def _required(row: dict[str, Any], *names: str) -> Any:
    value = _get(row, *names)
    if strip_or_none(value) is None:
        joined = "/".join(names)
        raise ValueError(f"{joined} is required")
    return value


def _wgs84_from_lon_lat(lon: float | None, lat: float | None) -> tuple[float | None, float | None]:
    if lon is not None and lat is not None and 124 <= lon <= 132 and 33 <= lat <= 39:
        return lon, lat
    return None, None


def _raw_coordinate(x: float | None, y: float | None) -> RawCoordinate | None:
    if x is None or y is None:
        return None
    system = (
        CoordinateSystem.WGS84
        if _wgs84_from_lon_lat(x, y) != (None, None)
        else CoordinateSystem.UNKNOWN
    )
    return RawCoordinate(x=x, y=y, system=system)
