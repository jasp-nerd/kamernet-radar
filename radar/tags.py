"""Facts that landlords only write in the free text, read by a decision model.

Decision models answer fixed questions with a probability per option instead of generating
text. One call covers every question below and costs about $0.000015 per listing with the
default model, so tagging a thousand listings is roughly one and a half cents.

Only questions with an answer you can point to in the text are asked. In a 60-advert test,
four different models agreed on 58 to 60 of them for these; softer questions ("is this a
sublet?") disagreed on a quarter of adverts, so they are left out.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import requests

log = logging.getLogger(__name__)

URL = "https://openrouter.ai/api/v1/decisions"
MIN_CONFIDENCE = 0.6

QUESTIONS: dict[str, dict[str, Any]] = {
    "gender": {
        "type": "choice",
        "instructions": "Does the advert restrict who may rent by gender?",
        "criteria": {
            "women_only": "only women / female tenants / vrouw / meisjes accepted or clearly preferred",
            "men_only": "only men / male tenants accepted or clearly preferred",
            "none": "no gender restriction is stated",
        },
    },
    "language": {
        "type": "choice",
        "instructions": "Does the advert say something about internationals or the Dutch language?",
        "criteria": {
            "dutch_only": "says Dutch speakers only, no internationals, or Dutch required",
            "internationals_welcome": "explicitly welcomes internationals or expats",
            "not_mentioned": "does not mention it",
        },
    },
    "registration": {
        "type": "choice",
        "instructions": (
            "Can the tenant register at the address with the municipality (inschrijven / BRP / registration)?"
        ),
        "criteria": {
            "possible": "the text says registration is possible, at no extra charge",
            "costs_extra": "the text says registration is possible only for a higher rent or a fee",
            "not_possible": "the text says registration is not possible or not allowed",
            "not_mentioned": "the text does not mention registration",
        },
    },
}


def _state(listing: dict) -> str:
    return (
        f"Dutch rental advert. Title: {listing.get('detailed_title') or ''}\n"
        f"Rent: {listing.get('totalRentalPrice')} euro per month\n\n"
        f"{(listing.get('detailed_description') or '')[:4000]}"
    )


def tag_listing(listing: dict, api_key: str, model: str) -> dict[str, str] | None:
    """Return e.g. {"gender": "women_only"}. Unmentioned facts are omitted, {} means none found.

    None means the call failed and the listing should be retried later.
    """
    if len(listing.get("detailed_description") or "") < 20:
        return {}
    try:
        resp = requests.post(
            URL,
            headers={"Authorization": f"Bearer {api_key}"},
            json={"model": model, "state": _state(listing), "questions": QUESTIONS},
            timeout=30,
        )
        resp.raise_for_status()
        answers = resp.json()["answers"]
    except (requests.RequestException, ValueError, KeyError) as exc:
        log.warning("tagging %s failed: %s", listing.get("listingId"), exc)
        return None
    return parse_answers(answers)


def parse_answers(answers: dict[str, dict]) -> dict[str, str]:
    tags = {}
    for name in QUESTIONS:
        answer = answers.get(name) or {}
        choice = answer.get("choice")
        confidence = (answer.get("probabilities") or {}).get(choice, answer.get("confidence", 1))
        if choice and choice not in ("none", "not_mentioned") and confidence >= MIN_CONFIDENCE:
            tags[name] = choice
    return tags


def tag_many(listings: list[dict], api_key: str, model: str, workers: int = 4) -> dict[int, dict | None]:
    with ThreadPoolExecutor(workers) as pool:
        results = pool.map(lambda item: tag_listing(item, api_key, model), listings)
        return {item["listingId"]: tags for item, tags in zip(listings, results, strict=True)}
