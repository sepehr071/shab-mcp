import pytest

pytestmark = [pytest.mark.live, pytest.mark.anyio]


async def test_live_shab(client):
    places = (await client.call_tool("shb_places", {"query": "تهران"})).structured_content["places"]
    city = next(x for x in places if x["kind"] == "city" and x["name"] == "تهران")
    data = (await client.call_tool("shb_search", {"name": city["name"], "limit": 4})).structured_content
    assert len(data["houses"]) == 4 and data["total"] >= 4
    first = data["houses"][0]
    args = {"house_id": first["house_id"]}
    house = (await client.call_tool("shb_house", args)).structured_content
    assert house["title"] == first["title"] and house["max_guests"] > 0
    reviews = (await client.call_tool("shb_reviews", args)).structured_content
    assert reviews["total"] >= len(reviews["reviews"])
    month = (await client.call_tool("shb_calendar", args)).structured_content
    assert month["nights"] and month["nights"][0]["date"].startswith(month["month"])
    year, number = map(int, month["month"].split("-"))
    following = f"{year + number // 12}-{number % 12 + 1:02}"
    nights = (await client.call_tool("shb_calendar", dict(args, month=following))).structured_content["nights"]
    assert nights and all(n["date"].startswith(following) for n in nights)


async def test_live_province(client):
    results = (
        await client.call_tool("shb_search", {"name": "گیلان", "kind": "province", "setting": "pool", "limit": 2})
    ).structured_content
    assert results["houses"] and results["total"] > 0
