"""Reading Kamernet's public pages.

Respects robots.txt: only allowed pages are requested, never the disallowed API endpoints.
This module is imported by the always-on watcher, so it sticks to the standard library.
"""

from __future__ import annotations

import json
import logging
import re
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

from radar.http import Client, HttpError

if TYPE_CHECKING:
    from radar.profile import SearchConfig

log = logging.getLogger(__name__)

BASE_URL = "https://kamernet.nl"
SITEMAP_URL = f"{BASE_URL}/sitemap/listings"

_BUILD_ID_RE = re.compile(r'"buildId":"([^"]+)"')
_SORT_MAP = {"newest": 1, "price_asc": 2, "price_desc": 3}

# Kamernet's rent/size/radius URL params are indexes into fixed ladders, not
# real-world values: raw euros/m²/km silently disable or distort the filter
# (e.g. maxRent=2300 is out of range and dropped; minSize=25 means "90 m²").
MAX_RENT_LADDER: list[int] = [*range(0, 1600, 100), 1750, *range(2000, 6250, 250)]
MIN_SIZE_LADDER: list[int] = [0, 6, *range(8, 42, 2), 45, 50, 60, 70, 80, 90, 100]
RADIUS_KM_TO_ID: dict[int, int] = {0: 1, 1: 2, 2: 3, 5: 4, 10: 5, 20: 6}


def _max_rent_param(euros: int) -> int | None:
    """euros → maxRent ladder index; rounds UP so no affordable listing is excluded.

    Returns None when the budget exceeds the ladder (no server-side filtering).
    """
    for index, step in enumerate(MAX_RENT_LADDER):
        if step >= euros:
            return index
    return None


def _min_size_param(m2: int) -> int | None:
    """m² → minSize id (ladder index + 1); rounds DOWN so no matching listing is excluded."""
    candidates = [i for i, step in enumerate(MIN_SIZE_LADDER) if step <= m2]
    if not candidates:
        return None
    return candidates[-1] + 1


def _radius_param(km: int) -> int:
    """km → radius id; rounds UP to the nearest radius Kamernet supports (max 20 km)."""
    for supported in sorted(RADIUS_KM_TO_ID):
        if supported >= km:
            return RADIUS_KM_TO_ID[supported]
    return RADIUS_KM_TO_ID[20]


def _search_query(search: SearchConfig) -> str:
    params: dict[str, Any] = {
        "pageNo": 1,
        "radius": _radius_param(search.radius_km),
        "searchView": 1,
        "sort": _SORT_MAP.get(search.sort, 1),
    }
    if search.max_rent > 0:
        rent_index = _max_rent_param(search.max_rent)
        if rent_index is not None:
            params["maxRent"] = rent_index
    if search.min_size > 0:
        size_id = _min_size_param(search.min_size)
        if size_id is not None and size_id > 1:  # id 1 = 0 m² = no filter
            params["minSize"] = size_id
    return urlencode(params)


def build_search_url(search: SearchConfig) -> str:
    """Build a Kamernet search URL from profile search config (real-world units)."""
    return f"{BASE_URL}/huren/{search.city_slug}?{_search_query(search)}"


def extract_object(text: str, key: str) -> dict | None:
    """Decode only the JSON object stored under `key`.

    Every Kamernet page carries ~1,600 translation strings. Decoding just the object we
    need skips them, which saves most of the parse time and memory.
    """
    marker = f'"{key}":'
    start = text.find(marker)
    if start < 0:
        return None
    try:
        value, _ = json.JSONDecoder().raw_decode(text, start + len(marker))
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


class SearchPoller:
    """Polls page 1 of a search.

    Prefers the JSON data route behind the page, a third smaller than the HTML. Its URL
    contains Kamernet's build id, which changes on each of their deploys; a 404 means the
    id is stale, so we read the HTML page once to learn the new one.
    """

    def __init__(self, client: Client, search: SearchConfig) -> None:
        self.client = client
        self.search = search
        self.build_id: str | None = None

    def poll(self) -> dict:
        """Return {"listings": [...], "market": {...}}; raises HttpError on failure."""
        text = self._fetch()
        block = extract_object(text, "findListingsResponse")
        if block is None:
            self.build_id = None
            raise HttpError("no listings block in response (page layout changed?)")
        listings = (block.get("listings") or []) + (block.get("topAdListings") or [])
        seekers = re.search(r'"activeTenantsCount":(\d+)', text)
        return {
            "listings": _apply_profile_filters(listings, self.search),
            "market": {
                "search_total": block.get("total"),
                "seekers": int(seekers.group(1)) if seekers else None,
                "avg_rent": extract_object(text, "cityAverageRentPerMonth"),
            },
        }

    def _fetch(self) -> str:
        if self.build_id:
            url = (
                f"{BASE_URL}/_next/data/{self.build_id}/nl/huren/"
                f"{self.search.city_slug}.json?{_search_query(self.search)}"
            )
            try:
                return self.client.get(url).decode("utf-8", "replace")
            except HttpError as exc:
                if exc.status != 404:
                    raise
                log.info("kamernet deployed a new build, refreshing build id")
                self.build_id = None
        text = self.client.get(build_search_url(self.search)).decode("utf-8", "replace")
        match = _BUILD_ID_RE.search(text)
        self.build_id = match.group(1) if match else None
        return text


def _apply_profile_filters(listings: list[dict], search: SearchConfig) -> list[dict]:
    """Enforce the profile's exact criteria client-side.

    The server-side ladder params round inclusively (rent up, size down) and
    sponsored top ads ignore filters entirely, so listings just outside the
    profile's bounds can still come back. Items missing a field are kept.
    """
    result = listings
    if search.listing_types:
        allowed = set(search.listing_types)
        result = [item for item in result if item.get("listingType") in allowed]
    if search.max_rent > 0:
        result = [
            item
            for item in result
            if not item.get("totalRentalPrice") or item["totalRentalPrice"] <= search.max_rent
        ]
    if search.min_size > 0:
        result = [
            item for item in result if not item.get("surfaceArea") or item["surfaceArea"] >= search.min_size
        ]
    return result


# ── Detail pages ──


def listing_url(listing: dict) -> str:
    return f"{BASE_URL}/huren/{listing.get('citySlug', '')}/{listing.get('streetSlug', '')}/{listing.get('listingId')}"


def _bits(values: list[int] | None) -> int | None:
    """[1, 4] → 5. Kamernet's multi-select ids are powers of two, so they pack into one int."""
    return sum(set(values)) if values else None


def _count(listing_id_value: int | None) -> int | None:
    """Housemate counts are stored as id = count + 1."""
    return listing_id_value - 1 if listing_id_value else None


def parse_details(details: dict) -> dict:
    """Map a `listingDetails` block to the fields we store."""
    images = details.get("imageList") or []
    image = f"https://resources.kamernet.nl/image/{images[0]}" if images else None
    return {
        # Same keys as a search result, so a listing found via the sitemap works too.
        "listingId": details.get("listingId"),
        "listingType": details.get("listingTypeId"),
        "street": details.get("computedStreetName"),
        "city": details.get("computedCityName"),
        "citySlug": details.get("citySlug"),
        "streetSlug": details.get("streetSlug"),
        "furnishingId": details.get("furnishingId"),
        "totalRentalPrice": details.get("totalRentalPrice"),
        "surfaceArea": details.get("surfaceArea"),
        "utilitiesIncluded": details.get("utilitiesIncluded"),
        "availabilityStartDate": details.get("availabilityStartDate"),
        "availabilityEndDate": details.get("availabilityEndDate"),
        "fullPreviewImageUrl": image,
        # Detail-only fields.
        "detailed_description": details.get("dutchDescription") or details.get("englishDescription") or "",
        "detailed_title": details.get("dutchTitle") or details.get("englishTitle") or "",
        "deposit": details.get("deposit"),
        "num_bedrooms": details.get("numOfBedrooms"),
        "num_rooms": details.get("numOfRooms"),
        "postal_code": details.get("postalCode"),
        "house_number": details.get("houseNumber"),
        "house_number_addition": details.get("houseNumberAddition"),
        "latitude": details.get("postalCodeLat"),
        "longitude": details.get("postalCodeLong"),
        "energy_label_id": details.get("energyId"),
        "pets_allowed": details.get("candidatePetsAllowed"),
        "smoking_allowed": details.get("candidateSmokingAllowed"),
        "min_age": details.get("candidateMinAgeId"),
        "max_age": details.get("candidateMaxAgeId"),
        "suitable_for_persons": details.get("suitableForNumberOfPersons"),
        "registration_allowed": details.get("isRegistrationAllowed"),
        "tenant_gender": details.get("candidateGenderId"),
        "tenant_status": _bits(details.get("candidateStatusId")),
        "tenant_languages": _bits(details.get("desiredTenantLanguagesSpokenID")),
        "housemates": _count(details.get("housematesNumberId")),
        "housemates_gender": details.get("housematesGenderId"),
        "ideal_period": details.get("idealRentalPeriodId"),
        # Kamernet calls it agencyFee, but the site shows it as "extra costs" per month.
        "extra_costs": details.get("agencyFee") or None,
        "registration_cost": details.get("registrationCost"),
        "wws_points": details.get("wws_points"),
        "shared_bathroom": _is_shared(details.get("showerId")),
        "shared_kitchen": _is_shared(details.get("kitchenId")),
        "living_room": details.get("livingRoomId"),
        "internet": details.get("internetAvailableId"),
        "viewing_date": details.get("viewingDate"),
        "photo_count": len(images),
        "has_video": bool(details.get("videoIdList")),
        "landlord_id": details.get("landlordUserId"),
        "landlord_type": details.get("landlordTypeId"),
        "landlord_name": details.get("landlordDisplayName"),
        "landlord_member_since": details.get("landlordMemberSince"),
        "landlord_last_seen": details.get("landlordLastLoggedOn"),
        "landlord_response_rate": details.get("responseRate"),
        "landlord_response_time": details.get("responseTime"),
        "landlord_verified": details.get("isLandlordOBPBankVerified", False),
        "landlord_active_listings": details.get("activeListingsCount", 0),
        "create_date": details.get("createDate"),
        "publish_date": details.get("publishDate"),
        "additional_images": [f"https://resources.kamernet.nl/image/{i}" for i in images[:3]],
        "has_details": True,
    }


def _is_shared(value: int | None) -> bool | None:
    """1 = shared, 2 = private."""
    return {1: True, 2: False}.get(value or 0)


def fetch_details(url: str, client: Client) -> dict | None:
    """Fetch and parse one listing page. None when the listing is gone or unreadable."""
    try:
        text = client.get(url).decode("utf-8", "replace")
    except HttpError as exc:
        log.warning("detail fetch failed: %s", exc)
        return None
    details = extract_object(text, "listingDetails")
    return parse_details(details) if details else None


def enrich(listing: dict, client: Client) -> dict:
    """Merge detail-page fields into a search result (which wins on overlapping keys)."""
    if not listing.get("listingId") or not listing.get("streetSlug"):
        return listing
    details = fetch_details(listing_url(listing), client)
    if not details:
        return listing
    return {**details, **{k: v for k, v in listing.items() if v is not None}}


# ── Sitemap ──

_SITEMAP_RE = re.compile(
    r"<loc>(https://kamernet\.nl/huren/(kamer|appartement|studio|anti-?kraak|studentenwoning(?:en)?)-([^/<]+)"
    r"/[^/<]+/[^/<]*?-(\d+))</loc>.*?<lastmod>([^<]+)</lastmod>",
    re.DOTALL,
)
_SITEMAP_TYPES = {"kamer": 1, "appartement": 2, "studio": 4, "antikraak": 8}


def fetch_sitemap(client: Client) -> dict[int, dict]:
    """Every live listing in the country, from one ~110 KB request.

    Search results only tell you what is on page 1. The sitemap is what makes "is this
    listing still online?" answerable without crawling every results page.
    """
    text = client.get(SITEMAP_URL).decode("utf-8", "replace")
    return {
        int(m[4]): {
            "url": m[1],
            "type": _SITEMAP_TYPES.get(m[2].replace("-", ""), 16),
            "city_slug": m[3],
            "lastmod": m[5],
        }
        for m in _SITEMAP_RE.finditer(text)
    }
