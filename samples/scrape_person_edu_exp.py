#!/usr/bin/env python3
"""
Trimmed copy of samples/scrape_person.py: LinkedIn only, education + experience
only, and only the fields candidate filtering needs.

Skips resume parsing, GitHub analysis, readiness evaluation, and the about /
accomplishments / skills / interests / contacts sections - each of those costs
extra page loads per profile, which adds up (and draws LinkedIn throttling)
when run over hundreds of candidates.

Also importable: samples/search_product_engineer_tier1.py calls
scrape_education_experience() for every candidate inside its single browser
session.

Usage:
    python samples/scrape_person_edu_exp.py --url https://www.linkedin.com/in/someone/
"""
import argparse
import asyncio
import json
import re
from typing import Any, Dict

from linkedin_scraper.core.browser import BrowserManager
from linkedin_scraper.scrapers.person import PersonScraper

EXPERIENCE_FIELDS = ("position_title", "institution_name", "from_date", "to_date", "duration", "employment_type")
EDUCATION_FIELDS = ("institution_name", "degree", "from_date", "to_date")


async def scrape_education_experience(scraper: PersonScraper, url: str) -> Dict[str, Any]:
    """Load a profile and return name, location, experiences and educations (needed fields only).

    Same calls PersonScraper.scrape() makes for these sections, minus the rest.
    The URL gets a trailing slash because the details-page fallbacks inside
    _get_experiences/_get_educations use urljoin, which drops the last path
    segment otherwise. Hidden-member URLs (/in/ACo...) redirect to the real
    profile; resolved_url records where LinkedIn landed.
    """
    profile_url = url.rstrip("/") + "/"
    await scraper.navigate_and_wait(profile_url)
    await scraper.ensure_logged_in()
    await scraper.page.wait_for_selector("main", timeout=10000)
    await scraper.wait_and_focus(1)

    match = re.search(r"https://www\.linkedin\.com/in/([^/?#]+)", scraper.page.url)
    resolved_url = (
        f"https://www.linkedin.com/in/{match.group(1)}"
        if match and not match.group(1).startswith("ACo")
        else url.rstrip("/")
    )

    name, location = await scraper._get_name_and_location()

    # Experience/Education render lazily; scroll before reading them.
    await scraper.scroll_page_to_half()
    await scraper.wait_and_focus(1.0)
    await scraper.scroll_page_to_bottom(pause_time=1.0, max_scrolls=5)
    await scraper.wait_and_focus(1.0)

    # Use the resolved vanity URL: details pages built from a /in/ACo... URL don't load.
    base_url = resolved_url + "/"
    experiences = await scraper._get_experiences(base_url)
    educations = await scraper._get_educations(base_url)

    return {
        "url": url,
        "resolved_url": resolved_url,
        "name": name,
        "location": location,
        "experiences": [{f: getattr(e, f) for f in EXPERIENCE_FIELDS} for e in experiences],
        "educations": [{f: getattr(e, f) for f in EDUCATION_FIELDS} for e in educations],
    }


async def main():
    parser = argparse.ArgumentParser(description="Scrape only education + experience from a LinkedIn profile")
    parser.add_argument("--url", required=True, help="LinkedIn profile URL")
    parser.add_argument("--session", default="linkedin_session.json", help="Session file path")
    args = parser.parse_args()

    async with BrowserManager(headless=False) as browser:
        await browser.load_session(args.session)
        print("✓ Session loaded")
        data = await scrape_education_experience(PersonScraper(browser.page), args.url)

    print(json.dumps(data, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
