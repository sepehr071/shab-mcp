import json

import pytest
from conftest import fixture
from mcp.server.mcpserver.exceptions import ToolError

from shab_mcp import rentals

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("props", ["null", "[]"])
async def test_invalid_page_props(site, props):
    site["/page"] = '<script id="__NEXT_DATA__">{"props":{"pageProps":' + props + "}}</script>"
    with pytest.raises(ToolError):
        await rentals._page(rentals.SITE + "/page")


async def test_corrupt_region(site):
    site["/api/fa/sandbox/v_1_4/house/suggestions"] = '{"regions":[null]}'
    with pytest.raises(ToolError):
        await rentals.shb_places(query="تهران")


async def test_places_and_listing(client, site):
    site["/api/fa/sandbox/v_1_4/house/suggestions"] = fixture("places.json")
    site["/search/city/تهران"] = fixture("search.html").replace('"current_page": 1', '"current_page": "2"')
    places = (await client.call_tool("shb_places", {"query": "شیراز"})).structured_content["places"]
    assert places[0]["name"] == "شیراز" and places[0]["kind"] == "city" and places[1]["nearby"]
    r = (await client.call_tool("shb_search", {"name": "تهران", "setting": "pool", "page": 2})).structured_content
    q = site.calls[-1].url.params
    assert q["pool"] == "1" and q["page"] == "2"
    assert r["total"] == 494
    house = r["houses"][0]
    assert house["house_id"] == 42846 and house["price_toman"] == 7330000 and house["max_guests"] == 2
    assert "80" in house["title"]


async def test_mismatched_page(client, site):
    site["/search/city/تهران"] = fixture("search.html")
    assert (await client.call_tool("shb_search", {"name": "تهران", "page": 2})).is_error


def listing_for(region):
    text = fixture("search.html")
    data = json.loads(text.split(">", 1)[1].split("</script>")[0])
    listing = data["props"]["pageProps"]["data"]
    listing["region_data"] = region
    listing["list"][0]["location"] = {"city": "رشت", "province": "گیلان"}
    return '<script id="__NEXT_DATA__">' + json.dumps(data) + "</script>"


@pytest.mark.parametrize(
    "kind,name,region",
    [
        ("city", "شیراز", {"city": "تهران", "province": "تهران"}),
        ("province", "فارس", {"city": None, "province": "گیلان"}),
        ("province", "تهران", {"city": "تهران", "province": "تهران"}),
        ("city", "تهران", {"city": None, "province": "تهران"}),
        ("city", "تهران", None),
    ],
)
async def test_reject_substituted_destination(client, site, kind, name, region):
    site[f"/search/{kind}/{name}"] = listing_for(region)
    result = await client.call_tool("shb_search", {"name": name, "kind": kind})
    assert result.is_error and "destination" in result.content[0].text


@pytest.mark.parametrize(
    "kind,name,region",
    [
        ("city", "بندر انزلی", {"city": "بندرانزلی", "province": "گیلان"}),
        ("province", "گیلان", {"city": None, "province": "گیلان"}),
    ],
)
async def test_region_matches_independently_of_property_location(client, site, kind, name, region):
    site[f"/search/{kind}/{name}"] = listing_for(region)
    result = await client.call_tool("shb_search", {"name": name, "kind": kind})
    assert result.structured_content["houses"][0]["city"] == "رشت"


async def test_rules_and_reviews_share_one_request(client, site):
    site["/houses/show/42846"] = fixture("house.html")
    args = {"house_id": 42846}
    data = (await client.call_tool("shb_house", args)).structured_content
    assert data["amenities"] == ["صابون"]
    assert data["checkin"] == "14:00" and data["pets_allowed"] is False
    assert data["rating"] == 4.64 and data["price_toman"] == 7330000 and data["city"] == "تهران"
    feedback = (await client.call_tool("shb_reviews", args)).structured_content
    assert feedback["reviews"] == [{"rating": 4.4, "date": "1405-07-16", "excerpt": "خوب بود"}]
    assert len(site.calls) == 1


async def test_jalali_month(client, site):
    from shab_mcp.rentals import g2j

    assert g2j(2025, 3, 21) == (1404, 1, 1)
    assert g2j(2026, 12, 15) == (1405, 9, 24)
    site["/api/fa/sandbox/v_1_4/house/42846/calendar"] = fixture("calendar.json")
    args = {"house_id": 42846, "month": "1405-09"}
    nights = (await client.call_tool("shb_calendar", args)).structured_content["nights"]
    assert nights[0]["date"] == "1405-09-24" and nights[0]["price_toman"] == 7330000
    assert nights[0]["bookable"] is False and nights[1]["bookable"] is True
    assert (await client.call_tool("shb_calendar", dict(args, month="1405-12"))).is_error
    assert site.calls[-1].url.params["to_date"] == "1406-01-01"


async def test_jalali_year_boundary(client, site):
    site["/api/fa/sandbox/v_1_4/house/42846/calendar"] = fixture("calendar.json").replace("1405-09", "1405-12")
    result = await client.call_tool("shb_calendar", {"house_id": 42846, "month": "1405-12"})
    assert result.structured_content["nights"][0]["date"] == "1405-12-24"
    assert site.calls[-1].url.params["to_date"] == "1406-01-01"


@pytest.mark.parametrize(
    "month,day",
    [("1405-09", 31), ("1405-12", 30), ("1406-01", 0), ("1406-01", True), ("1406-01", 24)],
)
async def test_reject_invalid_or_duplicate_calendar_day(client, site, month, day):
    rows = json.loads(fixture("calendar.json"))["data"]["records"]["1405-09"]
    rows[1]["day"] = day
    site["/api/fa/sandbox/v_1_4/house/42846/calendar"] = json.dumps({"data": {"records": {month: rows}}})
    result = await client.call_tool("shb_calendar", {"house_id": 42846, "month": month})
    assert result.is_error


@pytest.mark.parametrize("month,day", [("1403-12", 30), ("1404-12", 29), ("1405-09", 30), ("1406-01", 31)])
async def test_calendar_month_end(client, site, month, day):
    rows = json.loads(fixture("calendar.json"))["data"]["records"]["1405-09"]
    rows[1]["day"] = day
    site["/api/fa/sandbox/v_1_4/house/42846/calendar"] = json.dumps({"data": {"records": {month: rows}}})
    result = await client.call_tool("shb_calendar", {"house_id": 42846, "month": month})
    assert result.structured_content["nights"][-1]["date"] == f"{month}-{day}"


async def test_empty_region(client, site):
    site["/search/city/unknown"] = (
        '<script id="__NEXT_DATA__">{"props":{"pageProps":{"data":{"list":[],"region_data":null,"pagination":{"total":1}}}}}</script>'
    )
    result = (await client.call_tool("shb_search", {"name": "unknown"})).structured_content
    assert result["total"] == 0 and result["houses"] == []


@pytest.mark.parametrize(
    ("key", "args"),
    [
        ("shb_search", {"name": "../login"}),
        ("shb_search", {"name": "تهران", "setting": "invalid"}),
        ("shb_calendar", {"house_id": 1, "month": "1405-13"}),
        ("shb_places", {"query": " "}),
        ("shb_house", {"house_id": 0}),
    ],
)
async def test_reject_invalid(client, site, key, args):
    assert (await client.call_tool(key, args)).is_error
    assert not site.calls


@pytest.mark.parametrize("body", ["not JSON", "{}"])
async def test_unknown_format(client, site, body):
    site["/houses/show/1"] = body
    assert (await client.call_tool("shb_house", {"house_id": 1})).is_error
