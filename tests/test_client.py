from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest

from krex import (
    CarType,
    CongestionLevel,
    CoordinateSystem,
    Direction,
    KrexAuthError,
    KrexClient,
    KrexInvalidParameterError,
    KrexNotFoundError,
    KrexParseError,
    RestAreaWeather,
    RoadOperator,
    TCSType,
    TimeUnit,
)


class FakeResponse:
    def __init__(self, payload: dict[str, Any], status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code
        self.text = str(payload)

    def json(self) -> dict[str, Any]:
        return self._payload


class FakeSession:
    def __init__(self, payload: dict[str, Any] | list[dict[str, Any]]) -> None:
        self.payload = payload
        self.calls: list[dict[str, Any]] = []

    @property
    def last_params(self) -> dict[str, Any]:
        return self.calls[-1]["params"]

    @property
    def last_url(self) -> str:
        return self.calls[-1]["url"]

    async def get(self, url: str, *, params: dict[str, Any], timeout: float) -> FakeResponse:
        self.calls.append({"url": url, "params": params, "timeout": timeout})
        if isinstance(self.payload, list):
            index = min(len(self.calls) - 1, len(self.payload) - 1)
            return FakeResponse(self.payload[index])
        return FakeResponse(self.payload)


def ex_payload(items: Any) -> dict[str, Any]:
    return {"code": "SUCCESS", "pageNo": "1", "numOfRows": "1000", "count": "1", "list": items}


def go_payload(items: Any) -> dict[str, Any]:
    return {
        "response": {
            "header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE"},
            "body": {"items": {"item": items}, "pageNo": "1", "numOfRows": "10", "totalCount": "1"},
        }
    }


def test_client_loads_local_dotenv_keys_by_default(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("KEX_EX_API_KEY", raising=False)
    monkeypatch.delenv("DATA_GO_KR_SERVICE_KEY", raising=False)
    (tmp_path / ".env").write_text(
        "KEX_EX_API_KEY= ex key \nDATA_GO_KR_SERVICE_KEY=' go key '\n",
        encoding="utf-8",
    )

    client = KrexClient(retry_backoff=0, session=FakeSession(ex_payload([])))

    assert client.ex_api_key == "exkey"
    assert client.go_api_key == "gokey"


def test_explicit_client_keys_are_normalized_before_env_fallback(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("KEX_EX_API_KEY=env-key\n", encoding="utf-8")

    client = KrexClient(ex_api_key=" pasted \r\n key ", session=FakeSession(ex_payload([])))

    assert client.ex_api_key == "pastedkey"


async def test_aio_client_matches_sync_service_shape() -> None:
    session = FakeSession(
        ex_payload([{
            "conzoneId": "0010CZE010", "routeNo": "0010", "speed": "87.5",
            # 형식 변경 검사: 키는 있되 값이 빈 것은 정상 결측이다.
            "vdsId": None, "conzoneName": None, "routeName": None,
            "dirType": None, "congestionLevel": None, "updTime": None,
        }])
    )
    client = KrexClient(ex_api_key="ex-key", retry_backoff=0, session=session)

    page = await client.traffic.flow(route_no="0010")

    assert isinstance(client, KrexClient)
    assert page.items[0].conzone_id == "0010CZE010"
    assert session.last_url.endswith("/openapi/odtraffic/trafficAmountByRealtime")


def rest_weather_row(**overrides: Any) -> dict[str, Any]:
    row = {
        "sdate": "20210507",
        "stdHour": "12",
        "unitCode": "002 ",
        "unitName": "죽전휴게소",
        "routeNo": "0010",
        "routeName": "경부선",
        "updownTypeCode": "E",
        "xValue": "127.104165",
        "yValue": "37.332651",
        "addr": "경기도 용인시 수지구 풍덕천동 42-1",
        "measurement": "연천",
        "weatherContents": "비끝남",
        "tempValue": "14.500000",
        "humidityValue": "66.000000",
        "windValue": "4.400000",
        "windContents": "23",
        "rainfallValue": "8.900000",
        "rainfallstrengthValue": "-99.000000",
        "newsnowValue": "-99.000000",
        "snowValue": "-99.000000",
        "cloudValue": "9.000000",
        "dewValue": "8.200000",
    }
    row.update(overrides)
    return row


async def test_traffic_by_ic_builds_query_and_parses_types() -> None:
    session = FakeSession(
        ex_payload(
            [
                {
                    "stdDate": "20260430",
                    "stdTime": "1400",
                    "unitCode": "101",
                    "unitName": "서울",
                    "inoutType": "0",
                    "tcsType": "2",
                    "carType": "1",
                    "trafficAmout": "1,234",
                    "sumTm": "1400",
                    "sumDate": "20260430",
                }
            ]
        )
    )
    client = KrexClient(ex_api_key="ex-key", retry_backoff=0, session=session)

    page = await client.traffic.by_ic(
        ex_div_code=RoadOperator.KEC,
        unit_code="101",
        in_out="0",
        time_unit=TimeUnit.HOUR,
        tcs_type=TCSType.HIPASS,
        car_type=CarType.LIGHT,
    )

    assert session.last_url.endswith("/openapi/trafficapi/trafficIc")
    assert session.last_params["exDivCode"] == "00"
    assert session.last_params["inOutType"] == "0"
    assert session.last_params["tmType"] == "1"
    assert session.last_params["tcsType"] == "2"
    assert page.total_count == 1
    item = page.items[0]
    assert item.collected_date == date(2026, 4, 30)
    assert item.in_out is not None
    assert item.tcs_type is TCSType.HIPASS
    assert item.car_type is CarType.LIGHT
    assert item.traffic_volume == 1234


async def test_traffic_flow_accepts_single_dict_response() -> None:
    session = FakeSession(
        ex_payload(
            {
                "vdsId": None,
                "conzoneId": "0010CZE010",
                "conzoneName": "서울-수원",
                "routeNo": "0010",
                "routeName": "경부고속도로",
                "dirType": "0",
                "speed": "87.5",
                "tmFreeFlow": "100",
                "congestionLevel": "1",
                "updTime": "202604301405",
            }
        )
    )
    client = KrexClient(ex_api_key="ex-key", retry_backoff=0, session=session)

    page = await client.traffic.flow(route_no="0010")

    assert session.last_params == {"key": "ex-key", "type": "json"}
    flow = page.items[0]
    assert flow.direction is Direction.UP
    assert flow.congestion_level is CongestionLevel.SMOOTH
    assert flow.speed == pytest.approx(87.5)
    assert flow.free_flow_speed == pytest.approx(100.0)


def incident_row(**overrides: Any) -> dict[str, Any]:
    # 2026-06-11 /openapi/burstInfo/realTimeSms live 실측 row.
    row = {
        "accDate": "2023.09.27",
        "accHour": "09:11:24",
        "accTypeCode": "15",
        "accType": "이벤트/홍보",
        "startEndTypeCode": "대구방향",
        "smsText": "** 운전 중 휴대전화 사용 금지 **",
        "accProcessCode": "1",
        "accProcessNM": "진행",
        "accPointNM": "  ",
        "nosunNM": "0552",
        "roadNM": "대구부산선",
        "latitude": None,
        "altitude": None,
        "lateLength": None,
        "seriesNM": 1,
        "laneYn1": "N",
        "shldroadYn": "N",
    }
    row.update(overrides)
    return row


def incident_payload(rows: list[dict[str, Any]], count: int = 190) -> dict[str, Any]:
    # realTimeSms 응답에는 code 키가 없고 list 대신 realTimeSMSList 키가 온다.
    return {
        "count": count,
        "pageNo": 1,
        "numOfRows": len(rows),
        "pageSize": 64,
        "realTimeSMSList": rows,
    }


async def test_traffic_incident_calls_realtime_sms_and_parses_live_shape() -> None:
    session = FakeSession(incident_payload([incident_row()]))
    client = KrexClient(ex_api_key="ex-key", retry_backoff=0, session=session)

    page = await client.traffic.incident(acc_type_code="15", num_of_rows=1)

    assert session.last_url.endswith("/openapi/burstInfo/realTimeSms")
    assert session.last_params["accTypeCode"] == "15"
    assert session.last_params["numOfRows"] == 1
    assert "routeNo" not in session.last_params
    assert "incidentType" not in session.last_params
    assert page.total_count == 190
    assert page.page_no == 1
    incident = page.items[0]
    assert incident.occurred_date == "2023.09.27"
    assert incident.occurred_time == "09:11:24"
    assert incident.incident_type == "이벤트/홍보"
    assert incident.incident_type_code == "15"
    assert incident.direction == "대구방향"
    assert incident.message == "** 운전 중 휴대전화 사용 금지 **"
    assert incident.point_name is None  # 공백뿐인 accPointNM은 None으로 정규화.
    assert incident.route_no == "0552"
    assert incident.route_name == "대구부산선"
    assert incident.process_status == "진행"
    assert incident.process_status_code == "1"
    assert incident.latitude is None
    assert incident.longitude is None
    assert incident.congestion_length is None
    assert incident.series_no == 1
    assert incident.raw["laneYn1"] == "N"


async def test_traffic_incident_accepts_explicit_empty_snapshot() -> None:
    session = FakeSession(incident_payload([], count=0))
    client = KrexClient(ex_api_key="ex-key", retry_backoff=0, session=session)

    page = await client.traffic.incident()

    assert page.items == ()
    assert page.total_count == 0


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"message": "temporary error"},
        {"count": 0},
        {"count": 0, "realTimeSMSList": None},
        {"count": -1, "realTimeSMSList": []},
    ],
)
async def test_traffic_incident_rejects_non_authoritative_empty_payload(
    payload: dict[str, Any],
) -> None:
    session = FakeSession(payload)
    client = KrexClient(ex_api_key="ex-key", retry_backoff=0, session=session)

    with pytest.raises(KrexParseError, match="realTimeSms"):
        (await client.traffic.incident())


async def test_traffic_incident_maps_altitude_key_to_longitude() -> None:
    # 포털 명세상 '돌발시작이정경도'가 altitude 키로 내려온다.
    session = FakeSession(
        incident_payload(
            [
                incident_row(
                    latitude="35.123456",
                    altitude="128.654321",
                    lateLength="2.5",
                    accPointNM="동대구",
                )
            ],
            count=1,
        )
    )
    client = KrexClient(ex_api_key="ex-key", retry_backoff=0, session=session)

    page = await client.traffic.incident()

    assert "accTypeCode" not in session.last_params  # 미지정 선택 파라미터는 전송 안 함.
    incident = page.items[0]
    assert incident.latitude == pytest.approx(35.123456)
    assert incident.longitude == pytest.approx(128.654321)
    assert incident.congestion_length == pytest.approx(2.5)
    assert incident.point_name == "동대구"


async def test_tollfee_between_tollgates_parses_money_and_distance() -> None:
    session = FakeSession(
        ex_payload(
            [
                {
                    "startUnitCode": "101",
                    "startUnitName": "서울",
                    "endUnitCode": "105",
                    "endUnitName": "수원",
                    "carType": "1",
                    "discountType": "0",
                    "routeCount": "1",
                    "totalLength": "31.2",
                    "travelTime": "28",
                    "tollFee": "2,300",
                    "tollFeeNight": "1,800",
                    "tollFeeRush": "2,100",
                }
            ]
        )
    )
    client = KrexClient(ex_api_key="ex-key", retry_backoff=0, session=session)

    page = await client.tollfee.between_tollgates(
        start_unit_code="101",
        end_unit_code="105",
        car_type="1",
    )

    assert session.last_params["startUnitCode"] == "101"
    assert session.last_params["endUnitCode"] == "105"
    assert page.items[0].total_length_km == pytest.approx(31.2)
    assert page.items[0].toll_fee == 2300


async def test_tollgate_list_preserves_code_strings() -> None:
    session = FakeSession(
        ex_payload(
            [
                {
                    "unitCode": "007",
                    "unitName": "테스트TG",
                    "routeNo": "0010",
                    "routeName": "경부고속도로",
                    "xValue": "127.1",
                    "yValue": "37.2",
                    "exDivCode": None,
                    "headOfficeCode": "",
                    "branchOfficeCode": "",
                }
            ]
        )
    )
    client = KrexClient(ex_api_key="ex-key", retry_backoff=0, session=session)

    tollgate = (await client.tollfee.tollgate_list()).items[0]

    assert tollgate.unit_code == "007"
    assert tollgate.x == pytest.approx(127.1)
    assert tollgate.raw_coordinate is not None
    assert tollgate.raw_coordinate.system is CoordinateSystem.WGS84


async def test_restarea_standard_data_uses_go_key_and_parses_bool() -> None:
    session = FakeSession(
        go_payload(
            [
                {
                    "restAreaNm": "죽전휴게소",
                    "routeNm": "경부고속도로",
                    "directionContent": "서울방향",
                    "lcLatitude": "37.332",
                    "lcLongitude": "127.104",
                    "gasStnYn": "Y",
                    "lpgStnYn": "N",
                    "evChargYn": "Y",
                    "phoneNumber": "031-000-0000",
                    "referenceDate": "2026-04-30",
                }
            ]
        )
    )
    client = KrexClient(go_api_key="go-key", retry_backoff=0, session=session)

    rest_area = (await client.restarea.list_all(route_name="경부고속도로")).items[0]

    assert session.last_url == "https://api.data.go.kr/openapi/tn_pubr_public_rest_area_api"
    assert session.last_params["serviceKey"] == "go-key"
    assert session.last_params["type"] == "json"
    assert "_type" not in session.last_params
    assert rest_area.name == "죽전휴게소"
    assert rest_area.has_gas_station is True
    assert rest_area.has_lpg_station is False
    assert rest_area.reference_date == date(2026, 4, 30)
    assert rest_area.lon == pytest.approx(127.104)
    assert rest_area.lat == pytest.approx(37.332)


async def test_restarea_list_all_parses_entrpsNm_field() -> None:
    session = FakeSession(
        go_payload(
            [
                {
                    "entrpsNm": "강릉(강릉)",
                    "routeNm": "동해고속도로",
                    "directionContent": "강릉방향",
                    "lcLatitude": "37.751",
                    "lcLongitude": "128.876",
                    "gasStnYn": "Y",
                    "lpgStnYn": "N",
                    "evChargYn": "N",
                    "phoneNumber": "",
                    "referenceDate": "",
                }
            ]
        )
    )
    client = KrexClient(go_api_key="go-key", retry_backoff=0, session=session)

    rest_area = (await client.restarea.list_all()).items[0]

    assert rest_area.name == "강릉(강릉)"
    assert rest_area.route_name == "동해고속도로"
    assert rest_area.has_gas_station is True


async def test_restarea_list_all_parses_2026_09_standard_field_names() -> None:
    """2026-09 기준일 판 실측 행 — 노선·방향·주유/LPG/전기충전 필드 이름이 바뀌었다."""
    session = FakeSession(
        go_payload(
            [
                {
                    "entrpsNm": "강릉(강릉)",
                    "roadKnd": "고속국도",
                    "roadRouteNo": "50",
                    "roadRouteNm": "영동선",
                    "roadRouteDrc": "하행",
                    "latitude": "37.758206",
                    "longitude": "128.806648",
                    "oltYn": "Y",
                    "lpgYn": "N",
                    "elctyYn": "Y",
                    "phoneNumber": "033-648-8850",
                    "referenceDate": "2026-09-17",
                }
            ]
        )
    )
    client = KrexClient(go_api_key="go-key", retry_backoff=0, session=session)

    rest_area = (await client.restarea.list_all()).items[0]

    assert rest_area.route_name == "영동선"
    assert rest_area.direction == "하행"
    assert rest_area.has_gas_station is True
    assert rest_area.has_lpg_station is False
    assert rest_area.has_ev_charger is True
    assert rest_area.lat == pytest.approx(37.758206)
    assert rest_area.lon == pytest.approx(128.806648)


async def test_restarea_weather_builds_query_and_parses_typed_rows() -> None:
    session = FakeSession(ex_payload([rest_weather_row()]))
    client = KrexClient(ex_api_key="road-key", retry_backoff=0, session=session)

    page = await client.restarea.weather(sdate="20210507", std_hour=12)

    assert session.last_url.endswith("/openapi/restinfo/restWeatherList")
    assert session.last_params["key"] == "road-key"
    assert session.last_params["sdate"] == "20210507"
    assert session.last_params["stdHour"] == "12"
    item = page.items[0]
    assert isinstance(item, RestAreaWeather)
    assert item.observed_at.isoformat() == "2021-05-07T12:00:00+09:00"
    assert item.unit_code == "002"
    assert item.unit_name == "죽전휴게소"
    assert item.route_no == "0010"
    assert item.route_name == "경부선"
    assert item.address == "경기도 용인시 수지구 풍덕천동 42-1"
    assert item.weather == "비끝남"
    assert item.temperature == 14.5
    assert item.humidity == 66.0
    assert item.wind_speed == 4.4
    assert item.rainfall == 8.9
    assert item.rainfall_strength is None
    assert item.new_snow is None
    assert item.snow is None
    assert item.longitude == pytest.approx(127.104165)
    assert item.latitude == pytest.approx(37.332651)
    assert item.raw["xValue"] == "127.104165"


async def test_restarea_weather_accepts_single_object_and_missing_sentinel() -> None:
    session = FakeSession(ex_payload(rest_weather_row(xValue="-99.000000", yValue="-99.000000")))
    client = KrexClient(ex_api_key="road-key", retry_backoff=0, session=session)

    item = (await client.restarea.weather(sdate="20210507", std_hour="12")).items[0]

    assert item.raw_coordinate is None
    assert item.longitude is None
    assert item.latitude is None


async def test_restarea_latest_weather_looks_back_until_non_empty() -> None:
    # 비어 있는 시간대는 실응답처럼 count=0이다(2026-12-02 실측). count>0인데 비면 envelope drift다.
    empty = ex_payload([]) | {"count": "0"}
    session = FakeSession([empty, ex_payload([rest_weather_row(stdHour="11")])])
    client = KrexClient(ex_api_key="road-key", retry_backoff=0, session=session)

    page = await client.restarea.latest_weather(
        when=datetime(2021, 5, 7, 12, 30),
        lookback_hours=2,
    )

    assert page.items[0].std_hour == "11"
    assert session.calls[0]["params"]["stdHour"] == "12"
    assert session.calls[1]["params"]["stdHour"] == "11"


async def test_restarea_weather_validates_date_and_hour() -> None:
    client = KrexClient(ex_api_key="road-key", retry_backoff=0, session=FakeSession(ex_payload([])))

    with pytest.raises(KrexInvalidParameterError):
        (await client.restarea.weather(sdate="2021-05-07", std_hour=12))
    with pytest.raises(KrexInvalidParameterError):
        (await client.restarea.weather(sdate="20260230", std_hour=12))
    with pytest.raises(KrexInvalidParameterError):
        (await client.restarea.weather(sdate="20210507", std_hour=24))
    with pytest.raises(KrexInvalidParameterError):
        (await client.restarea.latest_weather(lookback_hours=-1))
    with pytest.raises(KrexInvalidParameterError):
        (await client.restarea.latest_weather(lookback_hours=True))


async def test_restarea_weather_error_code_and_shape_errors() -> None:
    auth_client = KrexClient(
        ex_api_key="bad-key",
        retry_backoff=0,
        session=FakeSession(
            {"code": "INVALID_KEY", "message": "인증키가 유효하지 않습니다.", "list": None}
        ),
    )
    shape_client = KrexClient(
        ex_api_key="road-key",
        retry_backoff=0,
        session=FakeSession({"code": "SUCCESS", "list": "bad"}),
    )

    with pytest.raises(KrexAuthError) as raised:
        (await auth_client.restarea.weather(sdate="20210507", std_hour=12))
    assert "bad-key" not in str(raised.value)
    with pytest.raises(KrexParseError):
        (await shape_client.restarea.weather(sdate="20210507", std_hour=12))


async def test_restarea_route_facilities_parse_service_area_master_fields() -> None:
    session = FakeSession(
        ex_payload(
            {
                "routeCode": "0010",
                "serviceAreaCode": "A0001",
                "routeName": "경부고속도로",
                "direction": "서울",
                "serviceAreaName": "죽전휴게소",
                "telNo": "031-000-0000",
                "serviceAreaCode2": "000139",
                "svarAddr": "경기 용인시 수지구",
                "ADM_CD": "4146510100",
                "brand": "투썸플레이스",
                "convenience": "수유실|쉼터",
                "maintenanceYn": "X",
                "truckSaYn": "N",
                "batchMenu": "죽전라면",
            }
        )
    )
    client = KrexClient(ex_api_key="ex-key", retry_backoff=0, session=session)

    facility = (
        await client.restarea.route_facilities(
            route_code="0010",
            service_area_code="A0001",
        )
    ).items[0]

    assert session.last_url.endswith("/openapi/business/serviceAreaRoute")
    assert session.last_params["routeCode"] == "0010"
    assert session.last_params["serviceAreaCode"] == "A0001"
    assert facility.service_area_code == "A0001"
    assert facility.service_area_code2 == "000139"
    assert facility.service_area_name == "죽전휴게소"
    assert facility.address == "경기 용인시 수지구"
    assert facility.brand == "투썸플레이스"
    assert facility.convenience == "수유실|쉼터"
    assert facility.has_maintenance is False
    assert facility.is_truck_rest_area is False
    assert facility.representative_food == "죽전라면"


async def test_restarea_fuel_prices_parse_money_and_lpg_flag() -> None:
    session = FakeSession(
        ex_payload(
            [
                {
                    "routeCode": "0010",
                    "serviceAreaCode": "A0001",
                    "routeName": "경부고속도로",
                    "direction": "서울",
                    "oilCompany": "EX-OIL",
                    "lpgYn": "Y",
                    "serviceAreaName": "죽전휴게소",
                    "telNo": "031-000-0000",
                    "serviceAreaCode2": "000139",
                    "svarAddr": "경기 용인시 수지구",
                    "gasolinePrice": "1,710원",
                    "diselPrice": "1,599원",
                    "lpgPrice": "1,010원",
                }
            ]
        )
    )
    client = KrexClient(ex_api_key="ex-key", retry_backoff=0, session=session)

    fuel = (await client.restarea.fuel_prices(oil_company="EX-OIL")).items[0]

    assert session.last_url.endswith("/openapi/business/curStateStation")
    assert session.last_params["oilCompany"] == "EX-OIL"
    assert fuel.service_area_code == "A0001"
    assert fuel.service_area_code2 == "000139"
    assert fuel.oil_company == "EX-OIL"
    assert fuel.has_lpg is True
    assert fuel.address == "경기 용인시 수지구"
    assert fuel.gasoline_price == 1710
    assert fuel.diesel_price == 1599
    assert fuel.lpg_price == 1010


async def test_restarea_fuel_prices_treat_x_price_as_missing() -> None:
    session = FakeSession(
        ex_payload(
            [
                {
                    "routeCode": "0010",
                    "serviceAreaCode": "A0001",
                    "routeName": "경부고속도로",
                    "direction": "서울",
                    "oilCompany": "EX-OIL",
                    "lpgYn": "N",
                    "serviceAreaName": "죽전휴게소",
                    "gasolinePrice": "X",
                    "diselPrice": "-",
                    "lpgPrice": "N/A",
                    "serviceAreaCode2": None,
                    "telNo": None,
                    "svarAddr": None,
                }
            ]
        )
    )
    client = KrexClient(ex_api_key="ex-key", retry_backoff=0, session=session)

    fuel = (await client.restarea.fuel_prices(oil_company="EX-OIL")).items[0]

    assert fuel.gasoline_price is None
    assert fuel.diesel_price is None
    assert fuel.lpg_price is None


async def test_restarea_convenience_facilities_stays_raw_until_schema_is_verified() -> None:
    session = FakeSession(ex_payload([{"serviceAreaCode": "A0001", "unknownFacility": "Y"}]))
    client = KrexClient(ex_api_key="ex-key", retry_backoff=0, session=session)

    page = await client.restarea.convenience_facilities(service_area_name="죽전휴게소")

    assert session.last_url.endswith("/openapi/business/conveniServiceArea")
    assert session.last_params["serviceAreaName"] == "죽전휴게소"
    assert page.items[0] == {"serviceAreaCode": "A0001", "unknownFacility": "Y"}


async def test_no_data_can_return_empty_page_when_configured() -> None:
    session = FakeSession({"code": "NO_DATA", "message": "empty"})
    client = KrexClient(ex_api_key="ex-key", retry_backoff=0, strict_no_data=False, session=session)

    page = await client.traffic.flow(route_no="9999")

    assert page.items == ()


async def test_no_data_raises_by_default() -> None:
    session = FakeSession({"code": "NO_DATA", "message": "empty"})
    client = KrexClient(ex_api_key="ex-key", retry_backoff=0, session=session)

    with pytest.raises(KrexNotFoundError):
        (await client.traffic.flow(route_no="9999"))


async def test_invalid_public_params_fail_before_http_call() -> None:
    session = FakeSession(ex_payload([]))
    client = KrexClient(ex_api_key="ex-key", retry_backoff=0, session=session)

    with pytest.raises(KrexInvalidParameterError):
        (
            await client.tollfee.between_tollgates(
                start_unit_code="", end_unit_code="105", car_type="1"
            )
        )
    with pytest.raises(KrexInvalidParameterError):
        (
            await client.traffic.by_ic(
                ex_div_code="00",
                unit_code="101",
                in_out="0",
                time_unit="9",
                tcs_type="2",
                car_type="1",
            )
        )
    with pytest.raises(KrexInvalidParameterError):
        (
            await client.tollfee.between_tollgates(
                start_unit_code="   ", end_unit_code="105", car_type="1"
            )
        )
    with pytest.raises(KrexInvalidParameterError):
        (await client.restarea.food_menus(num_of_rows=True))
    with pytest.raises(KrexInvalidParameterError):
        (await client.restarea.fuel_prices(page_no=0))
    with pytest.raises(KrexInvalidParameterError):
        (await client.restarea.fuel_prices(num_of_rows=0))
    assert session.calls == []


async def test_malformed_model_record_raises_parse_error() -> None:
    session = FakeSession(ex_payload([{"unitName": "missing unit code"}]))
    client = KrexClient(ex_api_key="ex-key", retry_backoff=0, session=session)

    with pytest.raises(KrexParseError):
        (await client.tollfee.tollgate_list())


def test_reference_codes_are_local_and_preserve_leading_zero_routes() -> None:
    client = KrexClient(ex_api_key="unused")

    routes = client.reference.routes()
    codes = client.reference.common_codes()

    assert routes[0].route_no == "0010"
    assert codes["car_type"]["1"] == "1종"
    assert "flow_direction" in codes
    assert "menu_season" in codes
    assert "service_area_class" in codes
    assert "coordinate_system" in codes


async def test_raw_and_generic_namespaces_build_expected_urls() -> None:
    session = FakeSession(ex_payload([{"any": "value"}]))
    client = KrexClient(ex_api_key="ex-key", go_api_key="go-key", retry_backoff=0, session=session)

    assert (await client.traffic.by_route(route_no="0010", time_unit="1")).items[0] == {
        "any": "value"
    }
    assert session.last_url.endswith("/openapi/trafficapi/trafficRoute")

    (await client.traffic.vds_raw(vdsId="V001"))
    assert session.last_url.endswith("/openapi/trafficapi/vdsRaw")

    (await client.traffic.avc_raw(vds_id="V001", std_date="20260430", vdsId="EVIL", stdDate="0000"))
    assert session.last_params["vdsId"] == "V001"
    assert session.last_params["stdDate"] == "20260430"
    assert session.last_url.endswith("/openapi/trafficapi/avcRaw")

    (await client.restarea.parking(serviceAreaName="죽전"))
    assert session.last_url.endswith("/openapi/restinfo/restParking")

    (await client.restarea.wifi())
    assert session.last_url.endswith("/openapi/restinfo/restWifi")

    (await client.restarea.restroom())
    assert session.last_url.endswith("/openapi/restinfo/restRestroom")

    (await client.restarea.disabled_facility())
    assert session.last_url.endswith("/openapi/restinfo/restDisabled")

    (await client.restarea.bus_transit())
    assert session.last_url.endswith("/openapi/restinfo/restBus")

    (await client.facility.drowsy_shelter())
    assert session.last_url.endswith("/openapi/restinfo/drowsyShelter")


async def test_data_go_generic_namespaces_build_expected_urls() -> None:
    session = FakeSession(go_payload([{"any": "value"}]))
    client = KrexClient(go_api_key="go-key", retry_backoff=0, session=session)

    (await client.facility.tollgate_info())
    assert session.last_url.endswith("/TollgateInfoService/getTollgateInfo")
    assert session.last_params["_type"] == "json"

    (await client.facility.shoulder_lane())
    assert session.last_url.endswith("/ShoulderLaneService/getShoulderLane")

    (await client.admin.procurement_contracts())
    assert session.last_url.endswith("/ProcurementContractService/getContracts")
