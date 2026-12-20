"""전국졸음쉼터표준데이터의 두 요청과 방향별 반환 계약."""

import json
import os
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from krex import DrowsyShelter, KrexClient, KrexParseError, KrexSchemaDriftError
from krex.exceptions import KrexError

SAMPLE = Path(__file__).parent / "data/schema-drift/drowsy_shelters.json"


def sample():
    return json.loads(SAMPLE.read_text(encoding="utf-8"))


async def download(rows, count=2, override=None):
    limiter = AsyncMock()
    def handle(request):
        assert request.url.host == "www.data.go.kr"
        assert not {"authorization", "cookie", "x-api-key"}.intersection(request.headers)
        params = request.url.params
        assert "key" not in params and "serviceKey" not in params
        if override:
            response = override(request.url.path)
            if response is not None:
                return response
        if request.url.path == "/download/columList.json":
            assert dict(params) == {"pk": "15028203", "ext": "JSON"}
            table = {
                "svcTableNm": "tn_pubr_public_drowsy_shelter_svc",
                "colNmList": list(sample()[0]),
            }
            return httpx.Response(200, json={"totalCount": count, "tableVO": table})
        assert request.url.path == "/download/standard.json"
        assert params["publicDataPk"] == "15028203"
        assert params["page"] == "1" and params["perPage"] == "10000"
        assert "ROAD_ROUTE_NO" in params.get_list("colNmList")
        return httpx.Response(200, json=rows)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handle), auth=("test", "test"), follow_redirects=True,
        cookies={"session": "test"}, headers={"X-Api-Key": "test"},
        params={"serviceKey": "test", "key": "test"},
    ) as session:
        async with KrexClient("unused", "unused", session=session, rate_limiter=limiter) as client:
            page = await client.facility.drowsy_shelters()
            assert limiter.acquire.await_count == 2
            assert client._http.last_response["body"] == {"totalCount": count}
            return page


async def test_preserves_directions_at_same_location():
    page = await download(sample())
    assert len(page) == page.total_count == 2
    a, b = page.items
    assert isinstance(a, DrowsyShelter)
    assert (a.latitude, a.longitude) == (b.latitude, b.longitude)
    assert a.direction != b.direction
    assert a.facility_type == "rest_area"
    assert a.reference_date == date(2026, 2, 25)
    assert a.has_toilet is True and a.parking_spaces == int(a.raw["PRKPLCE_CO"])
    assert a.amenities is a.cctv_count is None


async def test_one_row_and_optional_values():
    row = dict(
        sample()[0],
        ROAD_ROUTE_NO="0010",
        TOILET_YN="N",
        ETC_CVNTL="파고라",
        CCTV_CO="0",
        PRKPLCE_CO="",
    )
    stop = (await download([row], 1)).first
    assert stop.route_no == "0010" and stop.has_toilet is False
    assert stop.amenities == "파고라" and stop.cctv_count == 0
    assert stop.parking_spaces is None and stop.raw == row


@pytest.mark.parametrize(
    "rows,count",
    [
        ([], 0),
        ([], 10001),
        ([], True),
        (sample(), 3),
        ({"error": "실패"}, 1),
        ([None], 1),
    ],
)
async def test_rejects_invalid_or_incomplete_snapshot(rows, count):
    with pytest.raises(KrexParseError):
        await download(rows, count)


@pytest.mark.parametrize(
    "change",
    [
        {"LATITUDE": "nan"},
        {"LONGITUDE": "181"},
        {"SHLTR_NM": " "},
        {"PRKPLCE_CO": "-1"},
        {"ROAD_ROUTE_NO": 1},
        {"TOILET_YN": "?"},
    ],
)
async def test_bad_row_rejects_whole_snapshot(change):
    rows = sample()
    rows[1].update(change)
    with pytest.raises(KrexParseError):
        await download(rows)


async def test_missing_column_is_not_missing_amenity():
    rows = sample()
    for row in rows:
        del row["TOILET_YN"]
    with pytest.raises(KrexSchemaDriftError):
        await download(rows)


@pytest.mark.live
@pytest.mark.skipif(os.getenv("KEX_LIVE") != "1", reason="KEX_LIVE=1 필요")
async def test_live_nationwide_shelters():
    async with KrexClient(max_retries=0) as client:
        page = await client.facility.drowsy_shelters()
    assert len(page) == page.total_count > 0
    assert all(s.name and s.direction and s.route_no for s in page)
    print(
        "전체·좌표·주차면",
        len(page),
        len({(s.latitude, s.longitude) for s in page}),
        sum(s.parking_spaces or 0 for s in page),
    )


@pytest.mark.parametrize("key", ["ETC_CVNTL", "RDNMADR", "LNMADR"])
@pytest.mark.parametrize("value", [{"error": "missing"}, ["가"], False, 1])
async def test_invalid_text_rejects_whole_snapshot(key, value):
    rows = sample()
    rows[1][key] = value
    with pytest.raises(KrexParseError):
        await download(rows)


async def test_optional_blank_text():
    row = dict(sample()[0], ETC_CVNTL="  ", RDNMADR="", LNMADR=None)
    stop = (await download([row], 1)).first
    assert stop.amenities is stop.road_address is stop.lot_address is None


@pytest.mark.parametrize("stage", ["columList", "standard"])
@pytest.mark.parametrize("case", ["redirect", "large", "nested", "compressed"])
async def test_download_limits(stage, case, monkeypatch):
    from krex import _http

    monkeypatch.setattr(_http, "_SHELTER_LIMITS", {"std_header": 16384, "std_rows": 16384})
    seen = []

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            if case == "nested":
                yield b"[" * 6000 + b"]" * 6000
                return
            yield b" " * 16384
            yield b"!"
            pytest.fail("상한 이후 본문을 읽음")

        async def aclose(self):
            seen.append("closed")

    def override(path):
        seen.append(path)
        if path != f"/download/{stage}.json":
            return None
        if case == "redirect":
            return httpx.Response(302, headers={"Location": "https://example.org/"})
        headers = {"Content-Encoding": "gzip"} if case == "compressed" else {}
        return httpx.Response(200, stream=Body(), headers=headers)

    with pytest.raises(KrexError if case == "redirect" else KrexParseError):
        await download(sample(), override=override)
    expected = ["/download/columList.json"]
    if stage == "standard":
        expected.append("/download/standard.json")
    if case != "redirect":
        expected.append("closed")
    assert seen == expected
