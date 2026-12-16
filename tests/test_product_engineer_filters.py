from datetime import date

import pytest

from linkedin_scraper.scrapers.people_search import PeopleSearchScraper
from linkedin_scraper.sourcing.product_engineer_filters import (
    full_time_months,
    graduation_year,
    heuristic_is_startup,
    is_bangalore,
    match_college,
    oss_signals,
    parse_experience_item,
    title_roles,
)

pytestmark = pytest.mark.unit

TODAY = date(2026, 10, 30)


@pytest.mark.parametrize(
    "institution,expected",
    [
        ("Indian Institute of Technology, Bombay", "IIT"),
        ("IIT (BHU) Varanasi", "IIT"),
        ("Indian Institute of Technology (Indian School of Mines), Dhanbad", "IIT"),
        ("National Institute of Technology, Tiruchirappalli", "NIT"),
        ("NIT Warangal", "NIT"),
        ("NITK Surathkal", "NIT"),
        ("Visvesvaraya National Institute of Technology", "NIT"),
        ("International Institute of Information Technology Hyderabad", "IIIT"),
        ("Indraprastha Institute of Information Technology, Delhi", "IIIT"),
        ("IIIT Allahabad", "IIIT"),
        ("Delhi Technological University", "DTU"),
        ("Delhi College of Engineering", "DTU"),
        ("Netaji Subhas Institute of Technology", "NSIT/NSUT"),
        ("NSUT Delhi", "NSIT/NSUT"),
        ("Birla Institute of Technology and Science, Pilani", "BITS"),
        ("BITS Pilani, Goa Campus", "BITS"),
        ("Indian Institute of Science (IISc)", "IISc"),
        # pitfalls
        ("NIIT University", None),
        ("Birla Institute of Technology, Mesra", None),
        ("Indian Institute of Science Education and Research, Pune", None),
        ("Kalinga Institute of Industrial Technology", None),
        ("Vellore Institute of Technology", None),
    ],
)
def test_match_college(institution, expected):
    assert match_college(institution) == expected


def test_non_degree_programmes_rejected():
    assert match_college("IIT Madras", "BS in Data Science and Applications") is None
    assert match_college("IIIT Bangalore", "PG Diploma in Data Science") is None
    assert match_college("upGrad - IIIT Bangalore") is None
    assert match_college("IIT Madras", "Bachelor of Technology - BTech") == "IIT"


def test_single_role_card():
    roles = parse_experience_item(
        ["Product Engineer", "Razorpay · Full-time", "Jan 2023 - Present · 3 yrs 10 mos", "Bengaluru · On-site"],
        TODAY,
    )
    assert len(roles) == 1
    r = roles[0]
    assert (r.title, r.company, r.employment_type) == ("Product Engineer", "Razorpay", "full-time")
    assert r.start == (2023, 1) and r.end == (2026, 10) and r.is_current


def test_grouped_card_lists_every_role():
    roles = parse_experience_item(
        [
            "Acme Labs", "Full-time · 3 yrs", "Bengaluru, Karnataka, India",
            "Senior Product Engineer", "Jan 2025 - Present · 1 yr 10 mos",
            "Product Engineer", "Aug 2023 - Dec 2024 · 1 yr 5 mos", "Built billing.",
        ],
        TODAY,
    )
    assert [r.title for r in roles] == ["Senior Product Engineer", "Product Engineer"]
    assert all(r.company == "Acme Labs" and r.employment_type == "full-time" for r in roles)


def test_intern_title_does_not_count():
    roles = parse_experience_item(["Product Engineer Intern", "Foo · Internship", "May 2022 - Jul 2022"], TODAY)
    assert title_roles(roles) == []
    assert full_time_months(roles) == 0


def test_full_time_months_merges_overlaps_and_clips_college():
    roles = (
        parse_experience_item(["SDE", "A · Full-time", "Jan 2021 - Dec 2022"], TODAY)
        + parse_experience_item(["Product Developer", "B · Full-time", "Jun 2022 - Jun 2023"], TODAY)
    )
    assert full_time_months(roles) == 30  # Jan 2021 .. Jun 2023
    assert full_time_months(roles, grad_year=2022) == 13  # clipped to Jun 2022 .. Jun 2023


def test_graduation_year_uses_earliest_degree():
    assert graduation_year([{"to_date": "2020"}, {"to_date": "2024"}, {"to_date": None}]) == 2020


def test_location_and_signals():
    assert is_bangalore(None, "Bengaluru, Karnataka, India")
    assert not is_bangalore("Mysuru, Karnataka")
    sig = oss_signals(["Google Summer of Code '21 @ CNCF", None, "loves cooking"])
    assert sig.gsoc and sig.open_source and sig.evidence


def test_startup_heuristic():
    assert heuristic_is_startup("Infosys Ltd", ["startup"] * 3) == (False, "on large-company blocklist")
    assert heuristic_is_startup("Foo", ["Foo raised Series A", "Foo, a Bangalore startup"])[0]


def test_search_url_extra_params():
    url = PeopleSearchScraper._build_search_url(None, "product engineer IIT", None, {"geoUrn": '["105214831"]'})
    assert "geoUrn=%5B%22105214831%22%5D" in url and "keywords=product+engineer+IIT" in url


def test_roles_from_person_scraper_experiences():
    from linkedin_scraper.sourcing.product_engineer_filters import roles_from_experiences

    roles = roles_from_experiences(
        [
            {"position_title": "Product Engineer", "institution_name": "Razorpay", "from_date": "Jan 2023", "to_date": "Present", "employment_type": "Full-time"},
            {"position_title": "SDE Intern", "institution_name": "Foo", "from_date": "May 2022 – Jul 2022", "to_date": "", "employment_type": None},
            {"position_title": "Undated", "institution_name": "Bar", "from_date": None, "to_date": None},
        ],
        TODAY,
    )
    assert [r.company for r in roles] == ["Razorpay", "Foo"]
    assert roles[0].is_current and roles[0].employment_type == "full-time"
    assert roles[1].start == (2022, 5) and not roles[1].is_full_time
    assert [r.title for r in title_roles(roles)] == ["Product Engineer"]
