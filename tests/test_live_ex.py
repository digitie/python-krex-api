from __future__ import annotations

import os

import pytest

from krex import (
    CarType,
    FlowDirection,
    KrexClient,
    RoadOperator,
    ServiceAreaClass,
    TCSType,
    TimeUnit,
)
from krex._env import get_local_env_value


def _live_client(*, max_retries: int = 1) -> KrexClient:
    if os.getenv("KEX_LIVE") != "1":
        pytest.skip("set KEX_LIVE=1 to run live data.ex.co.kr tests")
    if not get_local_env_value("KEX_EX_API_KEY"):
        pytest.skip("KEX_EX_API_KEY is not set")
    return KrexClient.from_env(timeout=10, max_retries=max_retries, retry_backoff=0)


@pytest.mark.live
async def test_live_traffic_flow_parses_complete_snapshot() -> None:
    async with _live_client(max_retries=0) as client:
        try:
            page = await client.traffic.flow(num_of_rows=20000)
        except Exception as exc:
            # 공급자/네트워크 예외의 원문이나 인증 URL을 테스트 로그에 출력하지 않는다.
            raise AssertionError(f"live traffic flow failed: {type(exc).__name__}") from None
    assert page.items
    assert page.total_count == len(page.items)
    assert page.raw is not None and page.raw["count"] == page.total_count
    assert all(item.direction in {FlowDirection.START, FlowDirection.END, None} for item in page)
    assert all(item.updated_at and len(item.updated_at) == 12 for item in page)
    assert all(item.speed is None or item.speed >= 0 for item in page)
    assert all(item.free_flow_speed is None for item in page)
    print(
        f"parsed={len(page.items)}, routes={len({item.route_no for item in page})}, "
        f"missing_speed={sum(item.speed is None for item in page)}, "
        f"start={sum(item.direction is FlowDirection.START for item in page)}, "
        f"end={sum(item.direction is FlowDirection.END for item in page)}"
    )


@pytest.mark.live
async def test_live_data_ex_traffic_by_ic_parses_real_payload() -> None:
    async with _live_client() as client:
        page = await client.traffic.by_ic(
            ex_div_code=RoadOperator.KEC,
            unit_code="101",
            in_out="0",
            time_unit=TimeUnit.HOUR,
            tcs_type=TCSType.HIPASS,
            car_type=CarType.LIGHT,
            num_of_rows=2,
            page_no=1,
        )

        assert page.total_count is not None
        assert page.raw is not None
        assert page.raw["code"] == "SUCCESS"
        assert page.items
        first = page.items[0]
        assert first.unit_code == "101"
        assert first.unit_name
        assert first.collected_date is not None
        assert first.collected_time is not None
        assert first.traffic_volume is not None
        assert first.traffic_volume >= 0


@pytest.mark.live
async def test_live_data_ex_traffic_route_accepts_valid_key_even_when_empty() -> None:
    async with _live_client() as client:
        page = await client.traffic.by_route(
            route_no="0010",
            time_unit=TimeUnit.HOUR,
            num_of_rows=1,
            page_no=1,
        )

        assert page.raw is not None
        assert page.raw["code"] == "SUCCESS"
        assert page.total_count is not None


@pytest.mark.live
async def test_live_restarea_route_facilities_accepts_real_payload_shape() -> None:
    async with _live_client() as client:
        page = await client.restarea.route_facilities(num_of_rows=1, page_no=1)

        assert page.raw is not None
        assert page.raw["code"] == "SUCCESS"
        assert page.total_count is not None
        assert page.items
        first = page.items[0]
        assert first.service_area_code
        assert first.has_maintenance in {True, False, None}
        assert first.is_truck_rest_area in {True, False, None}


@pytest.mark.live
async def test_live_restarea_fuel_prices_parse_won_prices() -> None:
    async with _live_client() as client:
        page = await client.restarea.fuel_prices(num_of_rows=1, page_no=1)

        assert page.raw is not None
        assert page.raw["code"] == "SUCCESS"
        assert page.total_count is not None
        assert page.items
        first = page.items[0]
        assert first.service_area_code
        assert first.gasoline_price is None or first.gasoline_price >= 0
        assert first.diesel_price is None or first.diesel_price >= 0
        assert first.lpg_price is None or first.lpg_price >= 0


@pytest.mark.live
async def test_live_restarea_convenience_facilities_keeps_raw_payload() -> None:
    async with _live_client() as client:
        page = await client.restarea.convenience_facilities(num_of_rows=1, page_no=1)

        assert page.raw is not None
        assert page.raw["code"] == "SUCCESS"
        assert page.total_count is not None
        assert page.items
        assert "serviceAreaCode" in page.items[0]


@pytest.mark.live
async def test_live_restarea_food_menus_accepts_real_payload_shape() -> None:
    async with _live_client() as client:
        page = await client.restarea.food_menus(num_of_rows=3, page_no=1)

        assert page.total_count is not None and page.total_count > 0
        assert len(page.items) == 3  # 파싱 실패로 빠진 행이 없다
        first = page.items[0]
        assert len(first.std_rest_code) == 6 and first.food_name
        assert first.season is not None


@pytest.mark.live
async def test_live_restarea_service_area_codes_returns_everything_at_once() -> None:
    async with _live_client() as client:
        page = await client.restarea.service_area_codes()

        assert page.total_count is not None and len(page.items) == page.total_count
        classes = {item.facility_class for item in page.items}
        assert classes >= {ServiceAreaClass.REST_AREA, ServiceAreaClass.GAS_STATION}
        assert all(item.direction is not None for item in page.items)


@pytest.mark.live
async def test_live_restarea_locations_accepts_real_payload_shape() -> None:
    async with _live_client() as client:
        page1 = await client.restarea.locations(num_of_rows=2, page_no=1)
        page2 = await client.restarea.locations(num_of_rows=2, page_no=2)

        assert len(page1.items) == 2
        assert page1.items[0].std_rest_code and page1.items[0].lat is not None
        assert len(page2.items) == 2
        assert page1.items[0].unit_code != page2.items[0].unit_code


@pytest.mark.live
async def test_live_traffic_flow_all_returns_complete_snapshot() -> None:
    async with _live_client(max_retries=0) as client:
        page = await client.traffic.flow_all()

        assert page.items
        assert page.total_count == len(page.items)
        assert all(
            item.direction in {FlowDirection.START, FlowDirection.END, None} for item in page
        )


@pytest.mark.live
async def test_live_traffic_incident_parses_realtime_sms() -> None:
    async with _live_client() as client:
        page = await client.traffic.incident(num_of_rows=3, page_no=1)

        assert page.raw is not None
        assert "realTimeSMSList" in page.raw
        assert page.total_count is not None and page.total_count >= 0
        if page.items:
            first = page.items[0]
            assert first.message is not None or first.incident_type is not None


@pytest.mark.live
async def test_live_restarea_latest_weather_and_weather_roundtrip() -> None:
    async with _live_client() as client:
        latest = await client.restarea.latest_weather(lookback_hours=48)

        assert latest.items
        first = latest.items[0]
        assert first.unit_code and first.unit_name
        assert first.observed_at.utcoffset() is not None

        direct = await client.restarea.weather(sdate=first.sdate, std_hour=first.std_hour)
        assert direct.items
        assert direct.items[0].sdate == first.sdate
        assert direct.items[0].std_hour == first.std_hour
