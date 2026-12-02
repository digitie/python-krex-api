"""원천 형식 변경(schema drift) 검사.

2026-12 사고: data.go.kr 휴게소 표준데이터가 2026-09 판부터 `routeNm`→`roadRouteNm` 등으로 필드
이름을 바꿨는데 파서가 옛 이름만 읽어 215건 전부 노선·방향·주유소 여부가 오류 없이 None이 됐다.
이 시험은 같은 부류의 실패가 이제 예외로 드러나는지 본다.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

import krex.client as krex_client
from krex import (
    KrexClient,
    KrexInvalidParameterError,
    KrexParseError,
    KrexSchemaDriftError,
    KrexSchemaDriftWarning,
)
from krex._drift import RowSchema, check_schema_drift
from tests.test_client import FakeSession, ex_payload

DATA = Path(__file__).parent / "data"
LIVE = DATA / "schema-drift"

#: python-krex-api#22 이전 `_rest_area`가 읽던 키 — 옛 이름만 안다.
_OLD_NAME_ONLY_REST_AREA = RowSchema({
    "name": ("entrpsNm", "restAreaNm", "serviceAreaName"),
    "route_name": ("routeNm", "routeName"),
    "direction": ("directionContent", "direction"),
    "lat": ("lat", "latitude", "lcLatitude", "위도", "ycoord"),
    "lon": ("lon", "longitude", "lng", "lcLongitude", "경도", "xcoord"),
    "has_gas_station": ("gasStnYn",),
    "has_lpg_station": ("lpgStnYn",),
    "has_ev_charger": ("evChargYn",),
    "phone_number": ("phoneNumber", "tel"),
    "reference_date": ("referenceDate",),
})


def load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


Call = Callable[[KrexClient], Awaitable[Any]]

#: (실응답 표본, 호출) — 표본은 2026-12-02(`schema-drift/`)·2026-11-27(`restarea-food/`) 실응답.
SAMPLES: list[tuple[Path, Call]] = [
    (LIVE / "trafficIc.json", lambda c: c.traffic.by_ic(
        ex_div_code="00", unit_code="101", in_out="0", time_unit="1",
        tcs_type="2", car_type="1",
    )),
    (LIVE / "realTimeSms.json", lambda c: c.traffic.incident()),
    (LIVE / "serviceAreaRoute.json", lambda c: c.restarea.route_facilities()),
    (LIVE / "curStateStation.json", lambda c: c.restarea.fuel_prices()),
    (LIVE / "rest_area_std.json", lambda c: c.restarea.list_all()),
    (DATA / "restarea-food" / "0502-restBestfoodList.json", lambda c: c.restarea.food_menus()),
    (DATA / "restarea-food" / "0615-hiwaySvarInfoList.json",
     lambda c: c.restarea.service_area_codes()),
    (DATA / "restarea-food" / "0124-locationinfoRest.json", lambda c: c.restarea.locations()),
    (LIVE / "restWeatherList.json",
     lambda c: c.restarea.weather(sdate="20261202", std_hour=19)),
]


@pytest.mark.parametrize("path, call", SAMPLES, ids=lambda v: getattr(v, "stem", ""))
async def test_current_alias_tables_match_live_samples(path: Path, call: Call) -> None:
    """지금 원천 키 집합과 파서 alias 표가 어긋나 있지 않다(기본 raise 모드로 통과)."""
    session = FakeSession(load(path))
    async with KrexClient(ex_api_key="ex", go_api_key="go", session=session) as client:
        page = await call(client)
    assert len(page.items) > 0


async def test_live_samples_for_flow_and_weather_have_no_drift() -> None:
    flow = load(Path(__file__).parent / "fixtures" / "traffic-flow" / "live-sample.json")
    weather = load(Path(__file__).parent / "fixtures" / "restarea-weather" / "weather-normal.json")
    async with KrexClient(ex_api_key="ex", session=FakeSession(flow["response"]["body"])) as c:
        assert len((await c.traffic.flow_all()).items) > 0
    async with KrexClient(ex_api_key="ex", session=FakeSession(weather["response"]["body"])) as c:
        assert len((await c.restarea.weather(sdate="20210507", std_hour=12)).items) > 0


async def test_old_name_only_parser_would_have_raised_on_2026_09_rest_area_format(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#22 이전 파서(옛 이름만)를 2026-12-02 실응답에 돌리면 조용히 None 대신 예외가 난다."""
    payload = load(LIVE / "rest_area_std.json")
    monkeypatch.setattr(krex_client, "_REST_AREA", _OLD_NAME_ONLY_REST_AREA)
    async with KrexClient(go_api_key="go", session=FakeSession(payload)) as client:
        with pytest.raises(KrexSchemaDriftError) as caught:
            await client.restarea.list_all()
    error = caught.value
    assert isinstance(error, KrexParseError)
    assert error.code == "SCHEMA_DRIFT"
    assert set(error.missing_fields) == {
        "route_name", "direction", "has_gas_station", "has_lpg_station", "has_ev_charger",
    }
    assert error.missing_fields["route_name"] == ("routeNm", "routeName")
    assert error.endpoint.endswith("/tn_pubr_public_rest_area_api")
    # 새 이름은 "처음 보는 키"로 같이 실린다 — 무엇으로 바뀌었는지 바로 보인다.
    assert {"roadRouteNm", "roadRouteDrc", "oltYn"} <= set(error.unknown_keys)
    assert error.response is None


async def test_old_name_only_parser_warn_mode_reproduces_the_silent_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = load(LIVE / "rest_area_std.json")
    monkeypatch.setattr(krex_client, "_REST_AREA", _OLD_NAME_ONLY_REST_AREA)
    client = KrexClient(go_api_key="go", session=FakeSession(payload), schema_drift="warn")
    async with client:
        with pytest.warns(KrexSchemaDriftWarning, match="route_name"):
            page = await client.restarea.list_all()
    assert page.items and all(item.route_name is None for item in page.items)


async def test_current_parser_reads_2026_09_rest_area_format() -> None:
    session = FakeSession(load(LIVE / "rest_area_std.json"))
    async with KrexClient(go_api_key="go", session=session) as c:
        page = await c.restarea.list_all()
    assert all(item.route_name and item.direction for item in page.items)
    assert all(item.has_gas_station is not None for item in page.items)


def fuel_row(**overrides: Any) -> dict[str, Any]:
    row = load(LIVE / "curStateStation.json")["list"][0]
    row.update(overrides)
    return row


async def test_empty_value_is_not_drift() -> None:
    rows = [fuel_row(telNo="", svarAddr=None, lpgPrice=" ")]
    async with KrexClient(ex_api_key="ex", session=FakeSession(ex_payload(rows))) as c:
        item = (await c.restarea.fuel_prices()).items[0]
    assert item.phone_number is None and item.address is None and item.lpg_price is None


async def test_key_missing_from_some_rows_is_sparse_not_drift() -> None:
    first, second = fuel_row(), fuel_row()
    del second["telNo"]
    payload = ex_payload([first, second]) | {"count": "2"}
    async with KrexClient(ex_api_key="ex", session=FakeSession(payload)) as c:
        page = await c.restarea.fuel_prices()
    assert page.items[1].phone_number is None


async def test_key_missing_from_every_row_raises_with_keys_not_values() -> None:
    rows = [fuel_row(), fuel_row()]
    for row in rows:
        row["gasPrice"] = row.pop("gasolinePrice")
    payload = ex_payload(rows) | {"count": "2"}
    async with KrexClient(ex_api_key="secret-ex", session=FakeSession(payload)) as c:
        with pytest.raises(KrexSchemaDriftError) as caught:
            await c.restarea.fuel_prices()
    error = caught.value
    assert error.missing_fields == {"gasoline_price": ("gasolinePrice",)}
    assert error.unknown_keys == ("gasPrice",)
    assert error.endpoint == "/openapi/business/curStateStation"
    text = str(error)
    assert "gasPrice" in text and "secret-ex" not in text
    assert rows[0]["gasPrice"] not in text and rows[0]["serviceAreaName"] not in text


async def test_empty_page_is_not_judged() -> None:
    payload = {"code": "SUCCESS", "count": "0", "list": []}
    async with KrexClient(ex_api_key="ex", session=FakeSession(payload)) as c:
        assert (await c.restarea.fuel_prices()).items == ()


async def test_new_extra_key_alone_does_not_fail() -> None:
    rows = [fuel_row(brandNewField="x")]
    async with KrexClient(ex_api_key="ex", session=FakeSession(ex_payload(rows))) as c:
        assert len((await c.restarea.fuel_prices()).items) == 1


async def test_required_field_missing_keeps_existing_parse_error() -> None:
    """필수 필드가 모든 행에서 없으면 예전처럼 행 파싱 실패(`KrexParseError`)가 먼저 난다."""
    rows = [fuel_row()]
    del rows[0]["serviceAreaCode"]
    async with KrexClient(ex_api_key="ex", session=FakeSession(ex_payload(rows))) as c:
        with pytest.raises(KrexParseError) as caught:
            await c.restarea.fuel_prices()
    assert not isinstance(caught.value, KrexSchemaDriftError)
    assert str(caught.value).startswith("failed to parse response record")


async def test_incident_drift_is_detected() -> None:
    payload = copy.deepcopy(load(LIVE / "realTimeSms.json"))
    for row in payload["realTimeSMSList"]:
        row["lon"] = row.pop("altitude")
    async with KrexClient(ex_api_key="ex", session=FakeSession(payload)) as c:
        with pytest.raises(KrexSchemaDriftError) as caught:
            await c.traffic.incident()
    assert caught.value.missing_fields == {"longitude": ("altitude",)}


def test_invalid_mode_is_rejected() -> None:
    with pytest.raises(KrexInvalidParameterError):
        KrexClient(ex_api_key="ex", schema_drift="ignore")  # type: ignore[arg-type]


def test_optional_field_must_exist_in_schema() -> None:
    with pytest.raises(ValueError):
        RowSchema({"a": ("a",)}, optional=frozenset({"b"}))


def test_unknown_keys_are_capped_and_echo_keys_ignored() -> None:
    row = {f"k{i:02d}": 1 for i in range(40)} | {"numOfRows": 1, "pageNo": 1}
    with pytest.raises(KrexSchemaDriftError) as caught:
        check_schema_drift([row], RowSchema({"a": ("a",)}), endpoint="/x")
    unknown = caught.value.unknown_keys
    assert len(unknown) == KrexSchemaDriftError.MAX_UNKNOWN_KEYS
    assert "numOfRows" not in unknown and unknown[0] == "k00"


def test_every_parser_table_field_is_a_model_field() -> None:
    """표의 필드 이름이 모델 필드와 어긋나면(오타) 검사 메시지가 틀린 이름을 가리킨다."""
    from krex import models

    pairs = {
        "_TRAFFIC_BY_IC": models.TrafficByIc, "_TRAFFIC_FLOW": models.TrafficFlow,
        "_INCIDENT": models.Incident, "_TOLL_FEE": models.TollFee,
        "_TOLLGATE": models.Tollgate, "_REST_AREA": models.RestArea,
        "_REST_AREA_ROUTE_FACILITY": models.RestAreaRouteFacility,
        "_REST_AREA_FUEL_PRICE": models.RestAreaFuelPrice,
        "_REST_AREA_WEATHER": models.RestAreaWeather,
        "_REST_AREA_FOOD_MENU": models.RestAreaFoodMenu,
        "_REST_AREA_CODE": models.RestAreaCode,
        "_REST_AREA_LOCATION": models.RestAreaLocation,
    }
    for name, model in pairs.items():
        schema: RowSchema = getattr(krex_client, name)
        model_fields = set(model.model_fields) | {"x", "y"}
        assert set(schema.fields) <= model_fields, name


async def test_ex_envelope_without_list_field_but_positive_count_is_not_empty() -> None:
    payload = {"code": "SUCCESS", "count": "3", "rows": {"a": 1}}
    async with KrexClient(ex_api_key="ex", session=FakeSession(payload)) as c:
        with pytest.raises(KrexParseError) as caught:
            await c.restarea.fuel_prices()
    assert caught.value.code == "ENVELOPE_DRIFT"


async def test_go_envelope_without_items_but_positive_total_is_not_empty() -> None:
    payload = {"response": {
        "header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE"},
        "body": {"totalCount": "215", "pageNo": "1", "numOfRows": "10", "rows": []},
    }}
    async with KrexClient(go_api_key="go", session=FakeSession(payload)) as c:
        with pytest.raises(KrexParseError) as caught:
            await c.restarea.list_all()
    assert caught.value.code == "ENVELOPE_DRIFT"


async def test_go_empty_items_past_last_page_stays_empty() -> None:
    payload = {"response": {
        "header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE"},
        "body": {"totalCount": "215", "pageNo": "99", "numOfRows": "10", "items": ""},
    }}
    async with KrexClient(go_api_key="go", session=FakeSession(payload)) as c:
        assert (await c.restarea.list_all()).items == ()


#: 실응답 표본이 없어 `verified=False`인 표. 승격하면 여기서 뺀다(`_drift.py` 절차).
UNVERIFIED_SCHEMAS = {"_TOLL_FEE", "_TOLLGATE"}


def test_unverified_schema_set_is_explicit() -> None:
    tables = {
        name: value for name, value in vars(krex_client).items()
        if isinstance(value, RowSchema)
    }
    assert {name for name, table in tables.items() if not table.verified} == UNVERIFIED_SCHEMAS


async def test_drift_error_is_not_retryable() -> None:
    rows = [fuel_row()]
    rows[0]["gasPrice"] = rows[0].pop("gasolinePrice")
    async with KrexClient(ex_api_key="ex", session=FakeSession(ex_payload(rows))) as c:
        with pytest.raises(KrexSchemaDriftError) as caught:
            await c.restarea.fuel_prices()
    assert caught.value.retryable is False
    assert KrexSchemaDriftError.retryable is False


def tollgate_row(**overrides: Any) -> dict[str, Any]:
    row = {
        "unitCode": "101", "unitName": "서울", "routeNo": "0010", "routeName": "경부선",
        "exDivCode": "00", "xValue": "127.1", "yValue": "37.4",
        "headOfficeCode": "1", "branchOfficeCode": "2",
    }
    row.update(overrides)
    return row


async def test_unverified_field_alone_only_warns_even_in_raise_mode(
    caplog: pytest.LogCaptureFixture,
) -> None:
    row = tollgate_row()
    del row["headOfficeCode"]
    async with KrexClient(ex_api_key="ex", session=FakeSession(ex_payload([row]))) as c:
        with pytest.warns(KrexSchemaDriftWarning, match=r"head_office_code.*\[미검증\]"):
            page = await c.tollfee.tollgate_list()
    assert page.items[0].head_office_code is None
    assert any("[미검증]" in record.getMessage() for record in caplog.records)


async def test_verified_and_unverified_missing_together_raise_with_marker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mixed = RowSchema(
        dict(krex_client._REST_AREA_FUEL_PRICE.fields),
        unverified=frozenset({"lpg_price"}),
    )
    monkeypatch.setattr(krex_client, "_REST_AREA_FUEL_PRICE", mixed)
    rows = [fuel_row()]
    del rows[0]["lpgPrice"]
    rows[0]["gasPrice"] = rows[0].pop("gasolinePrice")
    async with KrexClient(ex_api_key="ex", session=FakeSession(ex_payload(rows))) as c:
        with pytest.raises(KrexSchemaDriftError) as caught:
            await c.restarea.fuel_prices()
    assert caught.value.unverified_fields == ("lpg_price",)
    assert "lpg_price<-lpgPrice[미검증]" in str(caught.value)
    assert "gasoline_price<-gasolinePrice[" not in str(caught.value)


async def test_every_drift_is_logged_with_names_only(caplog: pytest.LogCaptureFixture) -> None:
    """warnings 기본 필터는 같은 위치 반복을 한 번만 보이므로 logger에 매번 남긴다."""
    rows = [fuel_row()]
    rows[0]["gasPrice"] = rows[0].pop("gasolinePrice")
    client = KrexClient(
        ex_api_key="ex", session=FakeSession(ex_payload(rows)), schema_drift="warn"
    )
    with caplog.at_level("WARNING", logger="krex"):
        async with client:
            with pytest.warns(KrexSchemaDriftWarning):
                for _ in range(3):
                    await client.restarea.fuel_prices()
    logged = [r for r in caplog.records if r.name == "krex" and "schema drift" in r.getMessage()]
    assert len(logged) == 3
    assert all(rows[0]["serviceAreaName"] not in r.getMessage() for r in logged)


async def test_flow_all_checks_drift_before_partial_parse_error() -> None:
    """키 이름 변경이 일부 행 파싱 실패(KrexPartialParseError, 격리 가능)로 가려지지 않는다."""
    flow = load(Path(__file__).parent / "fixtures" / "traffic-flow" / "live-sample.json")
    payload = copy.deepcopy(flow["response"]["body"])
    for row in payload["list"]:
        row["vdsCode"] = row.pop("vdsId")
    payload["list"][0]["grade"] = "9"  # 이 행만 파싱 실패
    async with KrexClient(ex_api_key="ex", session=FakeSession(payload)) as c:
        with pytest.raises(KrexSchemaDriftError) as caught:
            await c.traffic.flow_all()
    assert caught.value.missing_fields == {"vds_id": ("vdsId",)}


@pytest.mark.parametrize("listed", [None, [], ""])
async def test_ex_empty_list_within_declared_range_is_drift(listed: Any) -> None:
    payload = {"code": "SUCCESS", "count": "226", "pageNo": "2", "numOfRows": "99",
               "list": listed}
    async with KrexClient(ex_api_key="ex", session=FakeSession(payload)) as c:
        with pytest.raises(KrexSchemaDriftError) as caught:
            await c.restarea.fuel_prices(page_no=2)
    error = caught.value
    assert error.code == "ENVELOPE_DRIFT" and error.retryable is False
    assert error.response is None


async def test_ex_empty_list_past_last_page_stays_empty() -> None:
    payload = {"code": "SUCCESS", "count": "226", "pageNo": "4", "numOfRows": "99", "list": []}
    async with KrexClient(ex_api_key="ex", session=FakeSession(payload)) as c:
        assert (await c.restarea.fuel_prices(page_no=4)).items == ()


async def test_go_empty_items_within_declared_range_is_drift() -> None:
    payload = {"response": {
        "header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE"},
        "body": {"totalCount": "215", "pageNo": "1", "numOfRows": "10", "items": ""},
    }}
    async with KrexClient(go_api_key="go", session=FakeSession(payload)) as c:
        with pytest.raises(KrexSchemaDriftError) as caught:
            await c.restarea.list_all()
    assert caught.value.code == "ENVELOPE_DRIFT" and caught.value.response is None
