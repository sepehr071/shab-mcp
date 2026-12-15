"""Shab's public rental pages, suggestions and per-property calendar."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal
from urllib.parse import quote

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from .http import SITE, fetch
from .registry import tool

API = "https://api.shab.ir/api/fa/sandbox/v_1_4/house"
HouseId = Annotated[int, Field(ge=1, le=99999999, description="Numeric house_id from shb_search.")]
Limit = Annotated[int, Field(ge=1, le=24)]
_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def _text(value):
    return " ".join(str(value or "").translate(_DIGITS).split())


def _region_name(value):
    return re.sub(r"[\s\u200c-]", "", _text(value).replace("ي", "ی").replace("ك", "ک"))


async def _page(url, params=None):
    raw = await fetch(url, params)
    m = re.search(r'<script\b[^>]*\bid="__NEXT_DATA__"[^>]*>(.*?)</script>', raw, re.S)
    if not m:
        raise ToolError("The page did not include its public data. Try again later.")
    try:
        props = json.loads(m[1])["props"]["pageProps"]
    except (ValueError, TypeError, KeyError) as exc:
        raise ToolError("The page returned unexpected data.") from exc
    if not isinstance(props, dict):
        raise ToolError("The page did not return a public data object.")
    return props


async def _json(path, params):
    try:
        data = json.loads(await fetch(API + path, params))
    except ValueError as exc:
        raise ToolError("Shab returned invalid JSON.") from exc
    if not isinstance(data, dict):
        raise ToolError("Unexpected Shab data.")
    return data


def _price(obj):
    if not obj:
        return None
    if obj.get("currency_name") != "تومان":
        raise ToolError("Unknown Shab currency.")
    return obj["amount"]


@tool("Find cities and provinces")
async def shb_places(
    query: Annotated[str, Field(min_length=1, max_length=70, description="Persian destination, e.g. شیراز.")],
    limit: Limit = 8,
) -> dict:
    """Find Shab city and province names and counts, including nearby destinations."""
    if not query.strip():
        raise ToolError("Enter a city or province.")
    data = await _json("/suggestions", {"phrase": query.strip()})
    if not isinstance(data.get("regions"), list):
        raise ToolError("Shab returned no destination data.")
    places = []
    for group in ("regions", "near_regions"):
        rows = data.get(group) or []
        if not isinstance(rows, list):
            raise ToolError("Unexpected Shab destination list.")
        for region in rows:
            if not isinstance(region, dict) or not isinstance(region.get("name"), str):
                raise ToolError("Unexpected Shab destination.")
            if region.get("type") in ("city", "province"):
                places.append(
                    {
                        "kind": region["type"],
                        "name": region["name"],
                        "province": (region.get("province") or {}).get("name"),
                        "listed": region.get("houses_count"),
                        "nearby": group == "near_regions",
                    }
                )
    return {"places": places[:limit]}


@tool("Browse rental listings")
async def shb_search(
    name: Annotated[str, Field(min_length=1, max_length=70, description="Persian name from shb_places, e.g. تهران.")],
    kind: Literal["city", "province"] = "city",
    setting: Literal["pool", "coastal", "forest"] | None = None,
    page: Annotated[int, Field(ge=1, le=500)] = 1,
    limit: Limit = 6,
) -> dict:
    """List Shab houses for a destination with optional pool, coastal or forest filter.

    Each upstream page has up to 24 listings. The limit trims that page.
    """
    name = name.strip()
    if not re.fullmatch(r"[\w \u200c-]+", name):
        raise ToolError("Enter a destination name, without a URL or punctuation.")
    params = {"page": page}
    if setting:
        params[setting] = 1
    data = (await _page(f"{SITE}/search/{kind}/{quote(name, safe='')}", params)).get("data") or {}
    if not isinstance(data, dict) or not isinstance(data.get("list"), list):
        raise ToolError("Shab returned no listing data.")
    region = data.get("region_data")
    # A regional search can include nearby properties. Verify the search area, not each property's city.
    if (region or data["list"]) and (
        not isinstance(region, dict)
        or not isinstance(region.get(kind), str)
        or _region_name(region[kind]) != _region_name(name)
        or (kind == "province" and region.get("city"))
    ):
        raise ToolError("Shab did not confirm the requested destination. Check its name and kind with shb_places.")
    pagination = data.get("pagination")
    if not isinstance(pagination, dict) or not isinstance(pagination.get("total"), int):
        raise ToolError("Shab returned no listing count.")
    if str(pagination.get("current_page", 1)) != str(page):
        raise ToolError("Shab did not return the requested page.")
    results = []
    for h in data["list"][:limit]:
        location = h.get("location") or {}
        results.append(
            {
                "house_id": h["id"],
                "title": _text(h["title"]),
                "type": h.get("type"),
                "city": location.get("city"),
                "province": location.get("province"),
                "area_m2": h.get("building_area"),
                "rooms": h.get("rooms"),
                "max_guests": h.get("max_accommodates"),
                "beds": h.get("total_beds"),
                "price_toman": _price((h.get("pricing") or {}).get("price_after_discount")),
                "rating": h.get("rank"),
                "review_count": h.get("reviews"),
                "url": f"{SITE}/houses/show/{h['id']}",
            }
        )
    total = pagination["total"] if results or region else 0
    return {"page": page, "total": total, "houses": results}


async def _house(house_id):
    house = (await _page(f"{SITE}/houses/show/{house_id}")).get("data") or {}
    if house.get("id") != house_id or not house.get("title"):
        raise ToolError("Shab did not return this property.")
    return house


@tool("Rental rules and facilities")
async def shb_house(house_id: HouseId) -> dict:
    """Read rules, check-in hours, capacity, facilities, displayed price and guest rating."""
    h = await _house(house_id)
    rules = h["rules"]["records"]
    location = h.get("location") or {}
    groups = (h.get("features") or {}).get("filled_categories") or {}
    amenities = [
        item["feature_label"]
        for group in groups.values()
        for item in group
        if item.get("is_active") and item.get("feature_label")
    ]
    return {
        "house_id": house_id,
        "title": _text(h["title"]),
        "type": h.get("type_fa"),
        "city": location.get("city"),
        "province": location.get("province"),
        "area_m2": h.get("building_area"),
        "price_toman": _price(h["pricing"].get("price_to_show")),
        "rating": (h.get("rates") or {}).get("rank"),
        "review_count": h.get("reviews_count"),
        "included_guests": rules.get("accommodates"),
        "max_guests": rules.get("max_accommodates"),
        "checkin": rules.get("checkin"),
        "checkout": rules.get("checkout"),
        **{k: bool(rules[k]) for k in ("pets_allowed", "ceremony_allowed", "smoking") if rules.get(k) is not None},
        "amenities": amenities[:60],
        "url": f"{SITE}/houses/show/{house_id}",
    }


@tool("Preview Shab guest reviews")
async def shb_reviews(house_id: HouseId) -> dict:
    """Show up to six public reviews previewed on the property page."""
    h = await _house(house_id)
    return {
        "house_id": house_id,
        "total": h.get("reviews_count"),
        "reviews": [
            {
                "rating": r.get("point_average"),
                "date": _text(r.get("created_at"))[:10],
                "excerpt": _text(r.get("comment"))[:160],
            }
            for r in (h.get("reviews") or [])[:6]
        ],
    }


def g2j(gy: int, gm: int, gd: int) -> tuple[int, int, int]:
    """Gregorian date to Persian (Jalali) date."""
    gdm = (0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334)
    gy2 = gy + 1 if gm > 2 else gy
    days = 355666 + 365 * gy + (gy2 + 3) // 4 - (gy2 + 99) // 100 + (gy2 + 399) // 400 + gd + gdm[gm - 1]
    jy = -1595 + 33 * (days // 12053)
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    if days < 186:
        return jy, 1 + days // 31, 1 + days % 31
    return jy, 7 + (days - 186) // 30, 1 + (days - 186) % 30


@tool("Monthly booking calendar")
async def shb_calendar(
    house_id: HouseId,
    month: Annotated[
        str | None, Field(description="Jalali YYYY-MM, e.g. 1405-09. Defaults to the current Tehran month.")
    ] = None,
) -> dict:
    """Show the published nightly prices and availability for one Jalali month."""
    if month is None:
        now = datetime.now(timezone(timedelta(hours=3, minutes=30)))
        y, m, _ = g2j(now.year, now.month, now.day)
        month = f"{y}-{m:02}"
    elif not re.fullmatch(r"14[0-9]{2}-(0[1-9]|1[0-2])", month):
        raise ToolError("Use a Jalali year and month, e.g. 1405-09.")
    y, m = map(int, month.split("-"))
    params = {"from_date": month + "-01", "to_date": f"{y + m // 12}-{m % 12 + 1:02}-01"}
    data = await _json(f"/{house_id}/calendar", params)
    records = (data.get("data") or {}).get("records")
    if not isinstance(records, dict) or not isinstance(records.get(month), list):
        raise ToolError("Shab returned no calendar for this property and month.")
    last_day = 31 if m <= 6 else 30
    # Esfand follows the same 33-year cycle as g2j for the supported years 1400–1499.
    if m == 12 and y % 33 not in (1, 5, 9, 13, 17, 22, 26, 30):
        last_day = 29
    nights = []
    seen = set()
    for row in records[month]:
        day = row.get("day")
        if type(day) is not int or not 1 <= day <= last_day or day in seen:
            raise ToolError("Shab returned an invalid or repeated calendar day.")
        seen.add(day)
        price = row.get("price") or {}
        amount = _price(price)
        nights.append(
            {
                "date": f"{month}-{day:02}",
                "price_toman": price.get("price_after_discount", amount),
                "bookable": row.get("is_bookable"),
                "instant": row.get("is_instant"),
                "min_nights": row.get("min_book_day"),
            }
        )
    return {"house_id": house_id, "month": month, "nights": nights}
