"""Who a listing is for, and what looks off about it.

Rule for matching: only a stated conflict rules a listing out. Most adverts say nothing
about gender, status or registration, and treating silence as a "no" would hide nearly
everything.
"""

from __future__ import annotations

from radar.profile import Tenant

MALE, FEMALE = 1, 2
STATUS_BITS = {"student": 1 | 2, "working": 2 | 4}


def conflicts(listing: dict, tenant: Tenant) -> list[str]:
    """Reasons this tenant is explicitly excluded. Empty list = send the notification."""
    reasons = []
    tags = listing.get("tags") or {}

    wanted = listing.get("tenant_gender")
    if tenant.gender == "male" and (wanted == FEMALE or tags.get("gender") == "women_only"):
        reasons.append("women only")
    if tenant.gender == "female" and (wanted == MALE or tags.get("gender") == "men_only"):
        reasons.append("men only")

    status = listing.get("tenant_status")
    if status and tenant.status in STATUS_BITS and not status & STATUS_BITS[tenant.status]:
        reasons.append(f"not for {tenant.status} tenants")

    if tenant.age:
        low, high = listing.get("min_age") or 0, listing.get("max_age") or 99
        if not low <= tenant.age <= high:
            reasons.append(f"age {low}-{high} only")

    if tenant.needs_registration and (
        listing.get("registration_allowed") is False or tags.get("registration") == "not_possible"
    ):
        reasons.append("no registration")

    if not tenant.speaks_dutch and tags.get("language") == "dutch_only":
        reasons.append("Dutch speakers only")
    return reasons


def warnings(listing: dict) -> list[str]:
    """Things worth knowing before replying. Shown in notifications, never used to filter."""
    found = []
    tags = listing.get("tags") or {}
    rent, deposit = listing.get("totalRentalPrice") or 0, listing.get("deposit") or 0
    # Good Landlordship Act: at most two months' basic rent for contracts from 1 July 2023.
    # We compare with the total rent, so this only fires when it is over by any reading.
    if rent and deposit > 2 * rent:
        found.append(f"Deposit of €{deposit} is more than the legal maximum of two months' rent")
    if tags.get("registration") == "not_possible" or listing.get("registration_allowed") is False:
        found.append("You cannot register at this address")
    if tags.get("registration") == "costs_extra":
        found.append("Landlord charges extra if you want to register")
    if listing.get("listingType") == 1 and (listing.get("surfaceArea") or 0) > 40:
        found.append(f"{listing['surfaceArea']} m² is probably the whole home, not the room")
    if extra := listing.get("extra_costs"):
        found.append(f"€{extra} per month in extra costs on top of the rent")
    return found
