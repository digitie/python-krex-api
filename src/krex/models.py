"""python-krex-api가 반환하는 공개 Pydantic 모델."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, datetime
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict

from .codes import (
    CarType,
    CongestionLevel,
    CoordinateSystem,
    Direction,
    DiscountType,
    FlowDirection,
    IOType,
    MenuSeason,
    ServiceAreaClass,
    TCSType,
)

T = TypeVar("T")


class KrexModel(BaseModel):
    """불변 공개 응답 모델의 공통 기반 클래스."""

    model_config = ConfigDict(frozen=True, use_enum_values=False)


class Page(KrexModel, Generic[T]):
    """읽기 전용 페이지네이션 컨테이너.

    다른 `KrexModel`과 달리 `__iter__`는 pydantic 표준 (필드명, 값) 순회가
    아니라 `items`를 순회하도록 오버라이드되어 있다. 따라서 `dict(page)`는
    동작하지 않는다(각 item을 (key, value) 쌍으로 잘못 언패킹하려다 실패한다).
    필드 dict가 필요하면 `page.model_dump()`를 사용할 것.
    """

    items: tuple[T, ...]
    page_no: int | None = None
    num_of_rows: int | None = None
    total_count: int | None = None
    raw: dict[str, Any] | None = None

    def __iter__(self) -> Iterator[T]:  # type: ignore[override]
        return iter(self.items)

    def __len__(self) -> int:
        return len(self.items)

    def __bool__(self) -> bool:
        return bool(self.items)

    @property
    def first(self) -> T | None:
        return self.items[0] if self.items else None

    @property
    def is_empty(self) -> bool:
        return not self.items


class ApiCatalogItem(KrexModel):
    function: str
    dataset_name: str
    provider: str
    service_key_url: str | None = None
    endpoint: str | None = None
    method: str = "GET"
    return_type: str
    description: str
    dataset_id: str | None = None
    live_verified: bool | None = None
    fixture_supported: bool = False


class DrowsyShelter(KrexModel):
    """전국졸음쉼터표준데이터 한 행. 같은 위치라도 노선 방향을 구분한다."""

    facility_type: Literal["rest_area"] = "rest_area"
    name: str
    route_no: str
    route_name: str
    direction: str
    latitude: float
    longitude: float
    parking_spaces: int | None
    has_toilet: bool | None
    amenities: str | None
    cctv_count: int | None
    road_address: str | None
    lot_address: str | None
    reference_date: date
    raw: dict[str, Any]


class RawCoordinate(KrexModel):
    x: float
    y: float
    system: CoordinateSystem = CoordinateSystem.UNKNOWN


class TrafficByIc(KrexModel):
    collected_date: date | None
    collected_time: str | None
    unit_code: str
    unit_name: str | None
    in_out: IOType | None
    tcs_type: TCSType | None
    car_type: CarType | None
    traffic_volume: int | None
    raw: dict[str, Any]


class TrafficFlow(KrexModel):
    """0405 VDS 관측값. 시각은 KST YYYYMMDDHHMM 문자열이며 음수 속도는 None이다.

    방향은 FlowDirection.START(S)/END(E)로 제공한다. 같은 콘존의 여러
    VDS 행을 합치지 않으며 VDS ID는 vds_id와 raw에, 원본 등급·방향은 raw에 보존한다.
    """

    conzone_id: str | None
    conzone_name: str | None
    route_no: str | None
    route_name: str | None
    direction: FlowDirection | Direction | None
    speed: float | None
    free_flow_speed: float | None
    congestion_level: CongestionLevel | None
    updated_at: str | None
    raw: dict[str, Any]
    vds_id: str | None = None


class Incident(KrexModel):
    """0611 실시간 문자정보(`/openapi/burstInfo/realTimeSms`) 돌발 row.

    `direction`은 `startEndTypeCode` 키로 오는 "대구방향" 같은 한국어 텍스트라
    `Direction` enum이 아닌 일반 문자열로 둔다.
    """

    occurred_date: str | None
    occurred_time: str | None
    incident_type: str | None
    incident_type_code: str | None
    direction: str | None
    message: str | None
    point_name: str | None
    route_no: str | None
    route_name: str | None
    process_status: str | None
    process_status_code: str | None
    latitude: float | None
    longitude: float | None
    congestion_length: float | None
    series_no: int | None
    raw: dict[str, Any]


class TollFee(KrexModel):
    start_unit_code: str
    start_unit_name: str | None
    end_unit_code: str
    end_unit_name: str | None
    car_type: CarType | None
    discount_type: DiscountType | None
    route_count: int | None
    total_length_km: float | None
    travel_time_min: int | None
    toll_fee: int | None
    toll_fee_night: int | None
    toll_fee_rush: int | None
    raw: dict[str, Any]


class Tollgate(KrexModel):
    unit_code: str
    unit_name: str
    route_no: str | None
    route_name: str | None
    ex_div_code: str | None
    x: float | None
    y: float | None
    head_office_code: str | None
    branch_office_code: str | None
    raw: dict[str, Any]
    raw_coordinate: RawCoordinate | None = None


class RestArea(KrexModel):
    name: str
    route_name: str | None
    direction: str | None
    lat: float | None
    lon: float | None
    has_gas_station: bool | None
    has_lpg_station: bool | None
    has_ev_charger: bool | None
    phone_number: str | None
    reference_date: date | None
    raw: dict[str, Any]


class RestAreaRouteFacility(KrexModel):
    route_code: str | None
    service_area_code: str
    service_area_code2: str | None = None
    route_name: str | None
    direction: str | None
    service_area_name: str | None
    phone_number: str | None
    address: str | None = None
    brand: str | None = None
    convenience: str | None = None
    has_maintenance: bool | None
    is_truck_rest_area: bool | None
    representative_food: str | None
    raw: dict[str, Any]


class RestAreaFuelPrice(KrexModel):
    route_code: str | None
    service_area_code: str
    service_area_code2: str | None = None
    route_name: str | None
    direction: str | None
    oil_company: str | None
    has_lpg: bool | None
    service_area_name: str | None
    phone_number: str | None
    address: str | None = None
    gasoline_price: int | None
    diesel_price: int | None
    lpg_price: int | None
    raw: dict[str, Any]


class RestAreaWeather(KrexModel):
    observed_at: datetime
    sdate: str
    std_hour: str
    unit_code: str
    unit_name: str
    route_no: str | None
    route_name: str | None
    direction_code: str | None
    lat: float | None
    lon: float | None
    address: str | None
    measurement_station: str | None
    weather: str | None
    temperature: float | None
    humidity: float | None
    wind_speed: float | None
    wind_direction_code: str | None
    rainfall: float | None
    rainfall_strength: float | None
    new_snow: float | None
    snow: float | None
    cloud: float | None
    dew_point: float | None
    raw: dict[str, Any]
    raw_coordinate: RawCoordinate | None = None

    @property
    def longitude(self) -> float | None:
        return self.lon

    @property
    def latitude(self) -> float | None:
        return self.lat


class RestAreaFoodMenu(KrexModel):
    """0502 휴게소 푸드메뉴현황 한 행(`/openapi/restinfo/restBestfoodList`).

    `std_rest_code`(`stdRestCd`)는 0615 `svarCd`·0124 `stdRestCd`와 같은 휴게소 표준 코드다.
    """

    std_rest_code: str
    rest_area_name: str | None
    rest_code: str | None
    seq: str
    """메뉴 일련번호. 2026-11-27 실측 7,291행에서 전역 고유였다."""
    food_name: str
    price: int | None
    description: str | None
    ingredients: str | None
    is_recommended: bool | None
    is_best: bool | None
    is_premium: bool | None
    season: MenuSeason | None
    app_listed: bool | None
    route_code: str | None
    route_name: str | None
    address: str | None
    menu_updated_on: date | None
    source_updated_on: date | None
    raw: dict[str, Any]


class RestAreaCode(KrexModel):
    """0615 휴게소코드정보(하이쉼마루) 한 행(`/openapi/restinfo/hiwaySvarInfoList`).

    `std_rest_code`(`svarCd`)는 0502 `stdRestCd`·0124 `stdRestCd`와 같은 6자리 표준 코드다.
    `service_area_code`(`bsopAdtnlFcltCd`)는 다른 모델의 `serviceAreaCode`와 같은
    `A…`(휴게소)/`B…`(주유소) 코드인데,
    졸음쉼터 등 일부 행(2026-11-27 57행)은 `svarCd`를 그대로 되풀이한다.
    좌표는 없다. 상하행·휴게소/주유소는 각각 별개 레코드다. `facility_class`가 휴게소(`0`)여도
    졸음쉼터·주차장·쉼터가 섞여 있고, 주유소(`1`)에는 충전소·시험용 행이 섞여 있다.
    """

    std_rest_code: str
    name: str
    facility_class: ServiceAreaClass | None
    direction: Direction | None
    route_code: str | None
    route_name: str | None
    service_area_code: str | None
    address: str | None
    postal_code: str | None
    phone_number: str | None
    head_office_code: str | None
    head_office_name: str | None
    branch_office_code: str | None
    branch_office_name: str | None
    raw: dict[str, Any]


class RestAreaLocation(KrexModel):
    """0124 휴게소 기준정보 한 행(`/openapi/locationinfo/locationinfoRest`). 휴게소만 있다."""

    unit_code: str
    unit_name: str
    std_rest_code: str | None
    service_area_code: str | None
    route_no: str | None
    route_name: str | None
    lat: float | None
    lon: float | None
    raw: dict[str, Any]


class Route(KrexModel):
    route_no: str
    route_name: str
    short_name: str | None = None
