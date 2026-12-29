from radar.match import conflicts, warnings
from radar.profile import Tenant


def test_silence_is_not_a_conflict():
    tenant = Tenant(gender="male", status="student", age=22, needs_registration=True, speaks_dutch=False)
    assert conflicts({}, tenant) == []


def test_gender_from_form_field_or_text():
    man = Tenant(gender="male")
    assert conflicts({"tenant_gender": 2}, man) == ["women only"]
    assert conflicts({"tenant_gender": 8, "tags": {"gender": "women_only"}}, man) == ["women only"]
    assert conflicts({"tenant_gender": 2}, Tenant(gender="female")) == []
    assert conflicts({"tenant_gender": 2}, Tenant()) == []


def test_status_bits():
    student, working = Tenant(status="student"), Tenant(status="working")
    assert conflicts({"tenant_status": 4}, student) == ["not for student tenants"]
    assert conflicts({"tenant_status": 2}, student) == []  # working students count as both
    assert conflicts({"tenant_status": 2}, working) == []
    assert conflicts({"tenant_status": 1}, working) == ["not for working tenants"]


def test_age_registration_and_language():
    tenant = Tenant(age=41, needs_registration=True, speaks_dutch=False)
    listing = {
        "min_age": 18,
        "max_age": 30,
        "tags": {"registration": "not_possible", "language": "dutch_only"},
    }
    assert conflicts(listing, tenant) == ["age 18-30 only", "no registration", "Dutch speakers only"]


def test_deposit_warning_only_above_two_months():
    assert warnings({"totalRentalPrice": 1000, "deposit": 2000}) == []
    assert "legal maximum" in warnings({"totalRentalPrice": 1000, "deposit": 2500})[0]


def test_whole_home_size_entered_for_a_room():
    assert warnings({"listingType": 1, "surfaceArea": 85})
    assert warnings({"listingType": 1, "surfaceArea": 14}) == []
    assert warnings({"listingType": 2, "surfaceArea": 85}) == []
