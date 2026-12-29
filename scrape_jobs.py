#!/usr/bin/env python3
"""
Multi-source job scraper for React / Frontend / Web Developer roles.

Targets:
  - Roles: React Developer, Frontend Developer, Web Developer (and closely related UI/Next.js/JS roles)
  - Experience: ~1 year (0-2 yrs / fresher / junior; stretch 2 yrs tagged separately)
  - Locations: Pune, Mumbai (incl. Navi Mumbai / Thane), or Remote (India / Worldwide eligible)

Iterates ALL available pages per source until exhausted (no new unique items,
empty page, or missing next link). Uses only public APIs / RSS / standard HTML
and never bypasses logins, CAPTCHAs, or anti-bot walls.

Outputs (under ./data/):
  - jobs.json            : Deduplicated matched jobs with direct form/apply URLs
  - jobs_all_raw.json    : All scraped jobs with filter status & reasons
  - scrape_summary.json  : Per-source page counts, job counts, and errors
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import html
import json
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
SSL_CTX = ssl.create_default_context()


def http_get(url: str, timeout: int = 18, retries: int = 2, delay: float = 0.35) -> str:
    """Fetch URL with polite headers and basic retry/backoff."""
    last_err: Exception | None = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": USER_AGENT,
                    "Accept": "application/json,text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Accept-Language": "en-US,en;q=0.9",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as resp:
                raw = resp.read()
                charset = resp.headers.get_content_charset() or "utf-8"
                return raw.decode(charset, errors="replace")
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code in (404, 403, 401):
                raise
            if e.code == 429:
                wait = (attempt + 1) * 3.0
                time.sleep(wait)
            else:
                time.sleep(delay * (attempt + 1))
        except Exception as e:
            last_err = e
            time.sleep(delay * (attempt + 1))
    assert last_err is not None
    raise last_err


def clean_text(text: str | None) -> str:
    if not text:
        return ""
    text = html.unescape(text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def normalize_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


# ---------------------------------------------------------------------------
# Filtering logic (role, experience ~1 yr, location Pune / Mumbai / Remote)
# ---------------------------------------------------------------------------

ROLE_INCLUDE_RE = re.compile(
    r"\b("
    r"react(?:\.?js)?|reactjs|next(?:\.?js)?|nextjs|"
    r"front[\s\-]?end|frontend|"
    r"web[\s\-]?dev(?:eloper)?|web[\s\-]?engineer|"
    r"ui[\s\-]?dev(?:eloper)?|ui[\s\-]?engineer|"
    r"javascript[\s\-]?dev(?:eloper)?|typescript[\s\-]?dev(?:eloper)?|"
    r"mern(?:\s+stack)?|full[\s\-]?stack.*react|react.*full[\s\-]?stack"
    r")\b",
    re.I,
)

SENIOR_TITLE_RE = re.compile(
    r"\b("
    r"senior|sr\.?|lead|staff|principal|architect|manager|director|head\s+of|"
    r"vp\b|vice\s+president|chief|iii\b|iv\b|l[456]\b|sde[\s\-]?[234]|"
    r"founding\s+engineer"
    r")\b",
    re.I,
)

JUNIOR_TITLE_RE = re.compile(
    r"\b(junior|jr\.?|entry[\s\-]?level|fresher|associate|trainee|graduate|intern(?:ship)?|sde[\s\-]?1|sde[\s\-]?i|l1\b|level\s*1)\b",
    re.I,
)

DISQUALIFY_ROLE_RE = re.compile(
    r"\b("
    r"backend[\s\-]?only|back[\s\-]?end\s+(?:developer|engineer)|"
    r"data\s+(?:engineer|scientist|analyst)|devops|sre\b|machine\s+learning|ml\s+engineer|"
    r"qa\s+engineer|test\s+engineer|automation\s+test|salesforce|sap\b|word\s*press\s+only|"
    r"php\s+developer|java\s+developer|\.net\s+developer|ruby\s+on\s+rails|golang|"
    r"ios\s+developer|android\s+developer|flutter|unity|blockchain|solidity|"
    r"graphic\s+designer|product\s+manager|project\s+manager|sales|marketing|hr\b|recruiter|"
    r"customer\s+support|business\s+analyst|accountant|seo\b|content\s+writer"
    r")\b",
    re.I,
)

EXCLUDED_REMOTE_ONLY_RE = re.compile(
    r"\b("
    r"us[\s\-]?only|usa[\s\-]?only|united\s+states\s+only|north\s+america\s+only|"
    r"canada\s+only|uk\s+only|united\s+kingdom\s+only|eu\s+only|europe\s+only|"
    r"emea\s+only|latam\s+only|latin\s+america\s+only|australia\s+only|germany\s+only|"
    r"france\s+only|brazil\s+only|mexico\s+only|philippines\s+only|poland\s+only|"
    r"japan\s+only|singapore\s+only|colombia\s+only|argentina\s+only|spain\s+only|"
    r"netherlands\s+only|italy\s+only|sweden\s+only|ireland\s+only|portugal\s+only|"
    r"must\s+be\s+located\s+in\s+the\s+(?:us|usa|uk|eu|united\s+states|canada)|"
    r"us\s+citizens?\s+only|u\.s\.\s+only|eligible\s+to\s+work\s+in\s+the\s+(?:us|uk|eu)"
    r")\b",
    re.I,
)


def parse_experience_range(text: str) -> tuple[float | None, float | None, str]:
    """Extract (min_years, max_years, raw_match) from free text."""
    if not text:
        return None, None, ""
    t = text.lower()
    if re.search(r"\b(fresher|0\s*years?|no\s+experience|entry[\s\-]?level)\b", t):
        m = re.search(r"(\d+)\s*(?:-|–|to)\s*(\d+)\s*(?:\+\s*)?(?:yrs?|years?)", t)
        if m:
            return float(m.group(1)), float(m.group(2)), m.group(0)
        return 0.0, 1.0, "Fresher / 0-1 yr"

    # Range: e.g. "0-2 years", "1 - 3 yrs", "1 to 2 years"
    m = re.search(r"\b(\d+(?:\.\d+)?)\s*(?:-|–|to)\s*(\d+(?:\.\d+)?)\s*\+?\s*(?:yrs?|years?)\b", t)
    if m:
        lo, hi = float(m.group(1)), float(m.group(2))
        if hi <= 20:
            return lo, hi, m.group(0)

    # Single with plus/experience context: "1+ years", "3 years of experience", "minimum 2 years"
    m = re.search(
        r"(?:min(?:imum)?\.?|at\s+least)?\s*(\d+(?:\.\d+)?)\s*\+?\s*(?:yrs?|years?)\s*(?:of\s+)?(?:exp(?:erience)?|professional|hands[\s\-]?on|working|in\s+react|in\s+front)?",
        t,
    )
    if m:
        val = float(m.group(1))
        if val <= 20 and re.search(r"\+|exp|experience|min|at least|professional|hands", m.group(0)):
            return val, None, m.group(0).strip()

    return None, None, ""


def classify_location(
    location_text: str,
    is_remote_flag: bool = False,
    location_restrictions: list[str] | None = None,
    description_snippet: str = "",
) -> tuple[bool, list[str], str]:
    """Return (matched, matched_tags, reason)."""
    loc_l = (location_text or "").lower()
    tags: list[str] = []

    if re.search(r"\bpune\b", loc_l):
        tags.append("Pune")
    if re.search(r"\b(mumbai|navi\s+mumbai|thane|bom\b|mmr\b)\b", loc_l):
        tags.append("Mumbai")

    if tags:
        if is_remote_flag or re.search(r"\b(remote|work\s+from\s+home|wfh|hybrid)\b", loc_l):
            tags.append("Remote/Hybrid")
        return True, tags, f"location_match:{','.join(tags)}"

    # Remote evaluation
    mentions_remote = is_remote_flag or bool(
        re.search(r"\b(remote|work\s+from\s+home|wfh|anywhere|worldwide|distributed)\b", loc_l)
    )
    if not mentions_remote:
        return False, [], f"location_not_pune_mumbai_remote:{location_text[:50]}"

    # Check explicit country restrictions list (e.g. Himalayas / Wellfound)
    if location_restrictions:
        norm_r = [r.strip().lower() for r in location_restrictions if r and r.strip()]
        if norm_r:
            allows_india_or_world = any(
                k in item
                for item in norm_r
                for k in ["india", "worldwide", "anywhere", "global", "apac", "asia", "ind"]
            )
            if not allows_india_or_world:
                return False, [], f"remote_restricted:{','.join(location_restrictions[:4])}"
            return True, ["Remote (India/Global)"], "remote_restriction_allows_india"

    # Check free-text country restrictions
    combined = f"{location_text or ''} {(description_snippet or '')[:500]}".lower()
    if EXCLUDED_REMOTE_ONLY_RE.search(location_text or ""):
        if not re.search(r"\b(india|worldwide|anywhere|global|apac)\b", loc_l):
            return False, [], f"remote_region_excluded:{location_text[:50]}"

    # If location_text explicitly names only foreign countries/states without India/Worldwide
    if loc_l and not re.search(
        r"\b(india|worldwide|anywhere|global|international|all\s+countries|emea|apac|asia|remote)\b",
        loc_l,
    ):
        pass  # handled below

    foreign_only_hint = re.search(
        r"\b(united\s+states|usa|u\.s\.|canada|united\s+kingdom|uk|europe|germany|france|"
        r"netherlands|spain|portugal|poland|brazil|mexico|australia|new\s+zealand|"
        r"colombia|argentina|philippines|japan|ireland|sweden|denmark|finland|norway|"
        r"switzerland|austria|belgium|italy|romania|ukraine|latam|emea|north\s+america|"
        r"san\s+francisco|new\s+york|austin|seattle|london|berlin|toronto|nyc|california|texas)\b",
        loc_l,
    )
    allows_india_global = bool(
        re.search(r"\b(india|worldwide|anywhere|global|international|all\s+countries|apac|asia)\b", loc_l)
    )
    if foreign_only_hint and not allows_india_global:
        return False, [], f"remote_foreign_location:{location_text[:50]}"

    if EXCLUDED_REMOTE_ONLY_RE.search(combined) and not allows_india_global:
        return False, [], "remote_desc_restricted_region"

    if re.search(r"\b(india|work\s+from\s+home|wfh)\b", loc_l):
        return True, ["Remote (India)"], "remote_india"
    if allows_india_global:
        return True, ["Remote (Worldwide)"], "remote_worldwide"
    return True, ["Remote (Check Eligibility)"], "remote_unspecified_region"


def evaluate_job(job: dict[str, Any], include_stretch: bool = True) -> dict[str, Any]:
    """Attach filtering metadata (`matched`, `fit_tier`, `match_reasons`, `reject_reason`)."""
    title = job.get("title") or ""
    desc = job.get("description") or ""
    tags_text = " ".join(str(t) for t in (job.get("tags") or []) if t)
    loc_text = job.get("location") or ""
    is_remote = bool(job.get("is_remote"))
    loc_restrictions = [str(r) for r in (job.get("location_restrictions") or []) if r]

    # 1. Role check
    role_hit = bool(ROLE_INCLUDE_RE.search(title))
    if not role_hit:
        # Allow generic "Software Engineer" only if tags/desc strongly highlight React/Frontend
        if re.search(r"\b(software\s+(?:engineer|developer)|web\s+engineer|full[\s\-]?stack)\b", title, re.I):
            if re.search(r"\b(react|next\.?js|frontend|front-end)\b", tags_text, re.I):
                role_hit = True
    if not role_hit:
        return {**job, "matched": False, "fit_tier": "rejected", "reject_reason": "role_mismatch"}

    if DISQUALIFY_ROLE_RE.search(title) and not re.search(r"\b(react|front[\s\-]?end|web\s+dev)\b", title, re.I):
        return {**job, "matched": False, "fit_tier": "rejected", "reject_reason": "disqualified_role"}

    # 2. Location check
    loc_ok, loc_tags, loc_reason = classify_location(
        loc_text, is_remote_flag=is_remote, location_restrictions=loc_restrictions, description_snippet=desc
    )
    if not loc_ok:
        return {**job, "matched": False, "fit_tier": "rejected", "reject_reason": loc_reason}

    # 3. Experience check (~1 year)
    min_exp = job.get("min_exp")
    max_exp = job.get("max_exp")
    exp_text = job.get("experience_text") or ""
    if min_exp is None and max_exp is None:
        # Try explicit experience field first, then description
        min_exp, max_exp, parsed = parse_experience_range(exp_text)
        if not parsed:
            min_exp, max_exp, parsed = parse_experience_range(desc[:2000])
        if parsed and not exp_text:
            exp_text = parsed

    seniority_list = " ".join(str(s) for s in (job.get("seniority") or []) if s).lower()
    is_senior_title = bool(SENIOR_TITLE_RE.search(title))
    is_senior_meta = bool(re.search(r"\b(senior|lead|principal|staff|director|executive|mid[\s\-]?senior)\b", seniority_list))
    is_junior_title = bool(JUNIOR_TITLE_RE.search(title))

    fit_tier = "unspecified"
    exp_reason = "exp_unspecified"

    if is_senior_title:
        return {
            **job,
            "min_exp": min_exp,
            "max_exp": max_exp,
            "experience_text": exp_text,
            "matched": False,
            "fit_tier": "rejected",
            "reject_reason": "senior_title",
        }

    if min_exp is not None:
        if min_exp <= 1.0:
            fit_tier = "exact_1yr"
            exp_reason = f"exp_ok({min_exp}-{max_exp or '+'})"
        elif min_exp <= 2.0 and include_stretch:
            fit_tier = "stretch_2yr"
            exp_reason = f"exp_stretch({min_exp}-{max_exp or '+'})"
        else:
            return {
                **job,
                "min_exp": min_exp,
                "max_exp": max_exp,
                "experience_text": exp_text,
                "matched": False,
                "fit_tier": "rejected",
                "reject_reason": f"exp_too_high({min_exp})",
            }
    elif is_junior_title or re.search(r"\b(entry|junior|fresher|associate)\b", seniority_list):
        fit_tier = "exact_1yr"
        exp_reason = "junior_or_entry_meta"
    elif is_senior_meta:
        return {
            **job,
            "min_exp": min_exp,
            "max_exp": max_exp,
            "experience_text": exp_text,
            "matched": False,
            "fit_tier": "rejected",
            "reject_reason": f"seniority_meta({seniority_list})",
        }
    else:
        fit_tier = "unspecified_non_senior"
        exp_reason = "exp_not_stated_non_senior"

    # Compute priority score
    score = 0
    if fit_tier == "exact_1yr":
        score += 50
    elif fit_tier == "stretch_2yr":
        score += 25
    else:
        score += 15
    if "Pune" in loc_tags or "Mumbai" in loc_tags:
        score += 30
    elif "Remote (India)" in loc_tags:
        score += 25
    elif "Remote (Worldwide)" in loc_tags or "Remote (India/Global)" in loc_tags:
        score += 20
    else:
        score += 10
    if re.search(r"\breact\b", title, re.I):
        score += 20
    elif re.search(r"\bfront[\s\-]?end\b", title, re.I):
        score += 15
    else:
        score += 10

    return {
        **job,
        "min_exp": min_exp,
        "max_exp": max_exp,
        "experience_text": exp_text or ("Junior / Entry-level" if is_junior_title else "Not specified"),
        "location_tags": loc_tags,
        "fit_tier": fit_tier,
        "match_score": score,
        "match_reasons": [loc_reason, exp_reason],
        "matched": True,
        "reject_reason": "",
    }


# ---------------------------------------------------------------------------
# Source Scrapers (each returns (jobs_list, stats_dict))
# ---------------------------------------------------------------------------

def scrape_internshala(max_pages_per_query: int = 50, fetch_details: bool = True) -> tuple[list[dict], dict]:
    """Scrape ALL pages of Internshala job listings for React/Frontend/Web in Pune, Mumbai, WFH."""
    queries = [
        ("pune_mumbai_fe_react_web", "https://internshala.com/jobs/front-end-development,react,web-development-jobs-in-pune,mumbai/"),
        ("pune_web", "https://internshala.com/jobs/web-development-jobs-in-pune/"),
        ("mumbai_web", "https://internshala.com/jobs/web-development-jobs-in-mumbai/"),
        ("wfh_fe_react_web", "https://internshala.com/jobs/work-from-home-front-end-development,react,web-development-jobs/"),
        ("all_react", "https://internshala.com/jobs/react-jobs/"),
        ("all_fe", "https://internshala.com/jobs/front-end-development-jobs/"),
    ]
    seen_ids: set[str] = set()
    jobs: list[dict] = []
    pages_fetched = 0
    errors: list[str] = []

    for label, base_url in queries:
        for page in range(1, max_pages_per_query + 1):
            url = base_url if page == 1 else f"{base_url}page-{page}/"
            try:
                page_html = http_get(url)
                pages_fetched += 1
            except Exception as e:
                errors.append(f"{label} p{page}: {e}")
                break

            soup = BeautifulSoup(page_html, "html.parser")
            cards = soup.select("div.individual_internship[id^='individual_internship_']")
            if not cards:
                break

            new_on_page = 0
            for card in cards:
                jid = card.get("internshipid") or card.get("id", "").replace("individual_internship_", "")
                if not jid or jid in seen_ids:
                    continue
                seen_ids.add(jid)
                new_on_page += 1

                title_el = card.select_one("a.job-title-href, h2.job-internship-name a, .heading_4_5 a")
                title = clean_text(title_el.get_text()) if title_el else ""
                href = title_el.get("href", "") if title_el else card.get("data-href", "")
                if href and href.startswith("/"):
                    job_url = f"https://internshala.com{href}"
                else:
                    job_url = href

                comp_el = card.select_one(".company-name, p.company-name")
                company = clean_text(comp_el.get_text()) if comp_el else ""

                loc_els = card.select(".locations a, .locations span")
                loc_parts = []
                for le in loc_els:
                    txt = clean_text(le.get_text())
                    if txt and txt not in loc_parts:
                        loc_parts.append(txt)
                location = ", ".join(loc_parts)
                is_remote = bool(re.search(r"work\s+from\s+home|remote", location, re.I))

                salary_el = card.select_one(".stipend, span.stipend")
                salary = clean_text(salary_el.get_text()) if salary_el else ""

                # Experience often sits in .row-1-item with ic-16-briefcase or "year(s)" text
                exp_text = ""
                for item in card.select(".row-1-item"):
                    txt = clean_text(item.get_text())
                    if re.search(r"[₹$£€]|/year|lpa|month", txt, re.I):
                        continue
                    if re.search(r"year|fresher|experience", txt, re.I):
                        exp_text = txt
                        break

                summary_el = card.select_one(".about_job .text, .job_skills, .status-li")
                desc_parts = [clean_text(x.get_text()) for x in card.select(".about_job .text, .round_tabs_container .round_tabs")]
                description = " | ".join(p for p in desc_parts if p)

                min_exp, max_exp, parsed_exp = parse_experience_range(f"{exp_text} {title} {job_url}")
                if not exp_text and parsed_exp:
                    exp_text = parsed_exp

                posted_el = card.select_one(".status-success, .status-inactive, .status-info, .detail-row-2 span")
                posted_at = clean_text(posted_el.get_text()) if posted_el else ""

                jobs.append({
                    "source": "internshala",
                    "source_id": str(jid),
                    "title": title,
                    "company": company,
                    "location": location,
                    "is_remote": is_remote,
                    "location_restrictions": ["India"] if is_remote else [],
                    "experience_text": exp_text,
                    "min_exp": min_exp,
                    "max_exp": max_exp,
                    "salary": salary,
                    "tags": [clean_text(x.get_text()) for x in card.select(".round_tabs_container .round_tabs")[:10]],
                    "description": description,
                    "job_url": job_url,
                    "apply_url": job_url,  # Internshala application form lives on the job detail page
                    "posted_at": posted_at,
                    "requires_login": True,
                })

            if new_on_page == 0:
                break
            time.sleep(0.45)

    # Optionally enrich experience from detail pages for jobs missing exp (only Pune/Mumbai/WFH candidates)
    if fetch_details:
        candidates = [j for j in jobs if j["min_exp"] is None and ROLE_INCLUDE_RE.search(j["title"]) and not SENIOR_TITLE_RE.search(j["title"])]
        def enrich(job: dict) -> None:
            try:
                dhtml = http_get(job["job_url"], timeout=10, retries=1)
                m = re.search(r"(\d+\s*(?:-|–|to)\s*\d+\s*years?|\bfresher\b|\d+\+\s*years?\s*(?:of\s*)?experience)", dhtml, re.I)
                if m:
                    job["experience_text"] = m.group(1)
                    mn, mx, _ = parse_experience_range(m.group(1))
                    job["min_exp"] = mn
                    job["max_exp"] = mx
            except Exception:
                pass
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            list(ex.map(enrich, candidates[:80]))

    return jobs, {"source": "internshala", "pages_fetched": pages_fetched, "raw_count": len(jobs), "errors": errors[:5]}


def scrape_wellfound(max_pages_per_query: int = 10) -> tuple[list[dict], dict]:
    """Scrape Wellfound SSR Apollo state across role/location pages."""
    urls = [
        ("wf_fe_pune", "https://wellfound.com/role/l/frontend-engineer/pune"),
        ("wf_fe_mumbai", "https://wellfound.com/role/l/frontend-engineer/mumbai"),
        ("wf_react_pune", "https://wellfound.com/role/l/react-developer/pune"),
        ("wf_react_mumbai", "https://wellfound.com/role/l/react-developer/mumbai"),
        ("wf_web_pune", "https://wellfound.com/role/l/web-developer/pune"),
        ("wf_web_mumbai", "https://wellfound.com/role/l/web-developer/mumbai"),
        ("wf_react_india", "https://wellfound.com/role/l/react-developer/india"),
        ("wf_fe_india", "https://wellfound.com/role/l/frontend-engineer/india"),
        ("wf_web_india", "https://wellfound.com/role/l/web-developer/india"),
        ("wf_fe_remote", "https://wellfound.com/role/r/frontend-engineer"),
        ("wf_react_remote", "https://wellfound.com/role/r/react-developer"),
    ]
    seen_ids: set[str] = set()
    jobs: list[dict] = []
    pages_fetched = 0
    errors: list[str] = []

    for label, base_url in urls:
        for page in range(1, max_pages_per_query + 1):
            url = base_url if page == 1 else f"{base_url}?page={page}"
            try:
                page_html = http_get(url)
                pages_fetched += 1
            except Exception as e:
                errors.append(f"{label} p{page}: {e}")
                break

            m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page_html, re.S)
            if not m:
                break
            try:
                data = json.loads(m.group(1))
            except json.JSONDecodeError:
                break

            ap = data.get("props", {}).get("pageProps", {}).get("apolloState", {})
            dm = ap.get("data", ap) if isinstance(ap, dict) else {}
            if not dm:
                break

            # Map job ref -> startup info
            job_to_startup: dict[str, dict] = {}
            for k, v in dm.items():
                if k.startswith("StartupResult:") and isinstance(v, dict):
                    for hj in v.get("highlightedJobListings") or []:
                        ref = hj.get("__ref") if isinstance(hj, dict) else None
                        if ref:
                            job_to_startup[ref] = v

            new_on_page = 0
            for k, v in dm.items():
                if not k.startswith("JobListingSearchResult:") or not isinstance(v, dict):
                    continue
                jid = str(v.get("id") or k.split(":")[-1])
                if jid in seen_ids:
                    continue
                seen_ids.add(jid)
                new_on_page += 1

                startup = job_to_startup.get(k, {})
                company = startup.get("name", "")
                slug = v.get("slug", "")
                job_url = f"https://wellfound.com/jobs/{jid}-{slug}" if slug else f"https://wellfound.com/jobs/{jid}"
                loc_names = v.get("locationNames") or []
                accepted_remote = v.get("acceptedRemoteLocationNames") or []
                is_remote = bool(v.get("remote"))
                loc_str = ", ".join(loc_names)
                if is_remote:
                    loc_str = f"{loc_str} (Remote: {', '.join(accepted_remote) if accepted_remote else 'Remote'})".strip()

                min_exp = v.get("yearsExperienceMin")
                max_exp = v.get("yearsExperienceMax")
                exp_text = ""
                if min_exp is not None and max_exp is not None:
                    exp_text = f"{min_exp}-{max_exp} years"
                elif min_exp is not None:
                    exp_text = f"{min_exp}+ years"
                elif max_exp is not None:
                    exp_text = f"0-{max_exp} years"

                posted_ts = v.get("liveStartAt")
                posted_at = (
                    dt.datetime.fromtimestamp(posted_ts, tz=dt.timezone.utc).strftime("%Y-%m-%d")
                    if isinstance(posted_ts, (int, float))
                    else ""
                )

                jobs.append({
                    "source": "wellfound",
                    "source_id": jid,
                    "title": v.get("title") or v.get("primaryRoleTitle") or "",
                    "company": company,
                    "location": loc_str,
                    "is_remote": is_remote,
                    "location_restrictions": accepted_remote if (is_remote and accepted_remote) else [],
                    "experience_text": exp_text,
                    "min_exp": float(min_exp) if min_exp is not None else None,
                    "max_exp": float(max_exp) if max_exp is not None else None,
                    "salary": v.get("compensation") or "",
                    "tags": [v.get("primaryRoleTitle", ""), v.get("jobType", "")],
                    "description": startup.get("highConcept", ""),
                    "job_url": job_url,
                    "apply_url": job_url,
                    "posted_at": posted_at,
                    "requires_login": True,
                })

            if new_on_page == 0:
                break
            time.sleep(0.5)

    return jobs, {"source": "wellfound", "pages_fetched": pages_fetched, "raw_count": len(jobs), "errors": errors[:5]}


def scrape_remotive() -> tuple[list[dict], dict]:
    """Scrape Remotive public API for react, frontend, web developer."""
    terms = ["react", "frontend", "front end", "web developer"]
    seen: set[str] = set()
    jobs: list[dict] = []
    errors: list[str] = []
    pages = 0
    for term in terms:
        url = f"https://remotive.com/api/remote-jobs?search={urllib.parse.quote(term)}"
        try:
            data = json.loads(http_get(url))
            pages += 1
        except Exception as e:
            errors.append(f"{term}: {e}")
            continue
        for j in data.get("jobs") or []:
            jid = str(j.get("id", ""))
            if not jid or jid in seen:
                continue
            seen.add(jid)
            loc = j.get("candidate_required_location") or "Remote"
            jobs.append({
                "source": "remotive",
                "source_id": jid,
                "title": j.get("title", ""),
                "company": j.get("company_name", ""),
                "location": loc,
                "is_remote": True,
                "location_restrictions": [loc] if loc else [],
                "experience_text": "",
                "min_exp": None,
                "max_exp": None,
                "salary": j.get("salary") or "",
                "tags": j.get("tags") or [],
                "description": clean_text(j.get("description", ""))[:2500],
                "job_url": j.get("url", ""),
                "apply_url": j.get("url", ""),
                "posted_at": (j.get("publication_date") or "")[:10],
                "requires_login": False,
            })
        time.sleep(0.3)
    return jobs, {"source": "remotive", "pages_fetched": pages, "raw_count": len(jobs), "errors": errors}


def scrape_remoteok() -> tuple[list[dict], dict]:
    """Scrape RemoteOK public JSON feed."""
    jobs: list[dict] = []
    errors: list[str] = []
    try:
        data = json.loads(http_get("https://remoteok.com/api"))
    except Exception as e:
        return [], {"source": "remoteok", "pages_fetched": 0, "raw_count": 0, "errors": [str(e)]}
    for j in data:
        if not isinstance(j, dict) or "position" not in j:
            continue
        sal = ""
        if j.get("salary_min") or j.get("salary_max"):
            sal = f"${j.get('salary_min', '')} - ${j.get('salary_max', '')}"
        jobs.append({
            "source": "remoteok",
            "source_id": str(j.get("id", "")),
            "title": j.get("position", ""),
            "company": j.get("company", ""),
            "location": j.get("location") or "Worldwide Remote",
            "is_remote": True,
            "location_restrictions": [],
            "experience_text": "",
            "min_exp": None,
            "max_exp": None,
            "salary": sal,
            "tags": j.get("tags") or [],
            "description": clean_text(j.get("description", ""))[:2500],
            "job_url": j.get("url", ""),
            "apply_url": j.get("apply_url") or j.get("url", ""),
            "posted_at": (j.get("date") or "")[:10],
            "requires_login": False,
        })
    return jobs, {"source": "remoteok", "pages_fetched": 1, "raw_count": len(jobs), "errors": errors}


def scrape_jobicy() -> tuple[list[dict], dict]:
    """Scrape Jobicy public remote jobs API across relevant tags."""
    tags = ["react", "frontend", "front-end", "web-developer", "javascript"]
    seen: set[str] = set()
    jobs: list[dict] = []
    errors: list[str] = []
    pages = 0
    for tag in tags:
        url = f"https://jobicy.com/api/v2/remote-jobs?count=50&tag={urllib.parse.quote(tag)}"
        try:
            data = json.loads(http_get(url))
            pages += 1
        except Exception as e:
            errors.append(f"{tag}: {e}")
            continue
        for j in data.get("jobs") or []:
            jid = str(j.get("id", ""))
            if not jid or jid in seen:
                continue
            seen.add(jid)
            sal = ""
            if j.get("salaryMin") or j.get("salaryMax"):
                sal = f"{j.get('salaryCurrency', '')} {j.get('salaryMin', '')}-{j.get('salaryMax', '')} {j.get('salaryPeriod', '')}".strip()
            level = j.get("jobLevel") or ""
            geo = j.get("jobGeo") or "Anywhere"
            jobs.append({
                "source": "jobicy",
                "source_id": jid,
                "title": clean_text(j.get("jobTitle", "")),
                "company": clean_text(j.get("companyName", "")),
                "location": f"Remote ({geo})",
                "is_remote": True,
                "location_restrictions": [g.strip() for g in geo.split(",") if g.strip()],
                "seniority": [level] if level else [],
                "experience_text": level,
                "min_exp": None,
                "max_exp": None,
                "salary": sal,
                "tags": j.get("jobIndustry") if isinstance(j.get("jobIndustry"), list) else [],
                "description": clean_text(j.get("jobDescription") or j.get("jobExcerpt") or "")[:2500],
                "job_url": j.get("url", ""),
                "apply_url": j.get("url", ""),
                "posted_at": (j.get("pubDate") or "")[:10],
                "requires_login": False,
            })
        time.sleep(0.3)
    return jobs, {"source": "jobicy", "pages_fetched": pages, "raw_count": len(jobs), "errors": errors}


def scrape_arbeitnow(max_pages: int = 15) -> tuple[list[dict], dict]:
    """Scrape Arbeitnow paginated public API until exhausted (or max_pages)."""
    jobs: list[dict] = []
    errors: list[str] = []
    seen: set[str] = set()
    url: str | None = "https://www.arbeitnow.com/api/job-board-api?page=1"
    pages = 0
    while url and pages < max_pages:
        try:
            data = json.loads(http_get(url))
            pages += 1
        except Exception as e:
            errors.append(f"p{pages+1}: {e}")
            break
        batch = data.get("data") or []
        if not batch:
            break
        new_count = 0
        for j in batch:
            slug = j.get("slug", "")
            if not slug or slug in seen:
                continue
            seen.add(slug)
            new_count += 1
            posted_ts = j.get("created_at")
            posted_at = (
                dt.datetime.fromtimestamp(posted_ts, tz=dt.timezone.utc).strftime("%Y-%m-%d")
                if isinstance(posted_ts, (int, float))
                else ""
            )
            jobs.append({
                "source": "arbeitnow",
                "source_id": slug,
                "title": j.get("title", ""),
                "company": j.get("company_name", ""),
                "location": j.get("location", ""),
                "is_remote": bool(j.get("remote")),
                "location_restrictions": [],
                "experience_text": "",
                "min_exp": None,
                "max_exp": None,
                "salary": "",
                "tags": j.get("tags") or [],
                "description": clean_text(j.get("description", ""))[:2500],
                "job_url": j.get("url", ""),
                "apply_url": j.get("url", ""),
                "posted_at": posted_at,
                "requires_login": False,
            })
        if new_count == 0:
            break
        url = (data.get("links") or {}).get("next")
        time.sleep(0.25)
    return jobs, {"source": "arbeitnow", "pages_fetched": pages, "raw_count": len(jobs), "errors": errors}


def scrape_himalayas(max_pages_per_query: int = 10) -> tuple[list[dict], dict]:
    """Scrape Himalayas search API for React, Frontend, Web Developer (worldwide/India)."""
    queries = ["react developer", "frontend developer", "web developer"]
    seen: set[str] = set()
    jobs: list[dict] = []
    errors: list[str] = []
    pages = 0
    for q in queries:
        for page in range(1, max_pages_per_query + 1):
            url = f"https://himalayas.app/jobs/api/search?q={urllib.parse.quote(q)}&page={page}"
            try:
                data = json.loads(http_get(url))
                pages += 1
            except Exception as e:
                errors.append(f"{q} p{page}: {e}")
                break
            batch = data.get("jobs") or []
            if not batch:
                break
            new_count = 0
            for j in batch:
                guid = j.get("guid") or j.get("applicationLink") or ""
                if not guid or guid in seen:
                    continue
                seen.add(guid)
                new_count += 1
                restrictions = j.get("locationRestrictions") or []
                seniority = j.get("seniority") or []
                sal = ""
                if j.get("minSalary") or j.get("maxSalary"):
                    sal = f"{j.get('currency', '')} {j.get('minSalary', '')}-{j.get('maxSalary', '')} {j.get('salaryPeriod', '')}".strip()
                posted_ts = j.get("pubDate")
                posted_at = (
                    dt.datetime.fromtimestamp(posted_ts, tz=dt.timezone.utc).strftime("%Y-%m-%d")
                    if isinstance(posted_ts, (int, float))
                    else ""
                )
                loc_label = "Worldwide Remote" if not restrictions else f"Remote ({', '.join(restrictions[:5])}{'...' if len(restrictions) > 5 else ''})"
                jobs.append({
                    "source": "himalayas",
                    "source_id": guid,
                    "title": j.get("title", ""),
                    "company": j.get("companyName", ""),
                    "location": loc_label,
                    "is_remote": True,
                    "location_restrictions": restrictions,
                    "seniority": seniority,
                    "experience_text": ", ".join(seniority),
                    "min_exp": None,
                    "max_exp": None,
                    "salary": sal,
                    "tags": j.get("categories") or [],
                    "description": clean_text(j.get("excerpt") or j.get("description") or "")[:2500],
                    "job_url": guid,
                    "apply_url": j.get("applicationLink") or guid,
                    "posted_at": posted_at,
                    "requires_login": False,
                })
            if new_count == 0:
                break
            time.sleep(0.25)
    return jobs, {"source": "himalayas", "pages_fetched": pages, "raw_count": len(jobs), "errors": errors[:5]}


def scrape_hasjob() -> tuple[list[dict], dict]:
    """Scrape Hasjob India startup jobs public JSON API."""
    jobs: list[dict] = []
    errors: list[str] = []
    try:
        data = json.loads(http_get("https://hasjob.co/"))
    except Exception as e:
        return [], {"source": "hasjob", "pages_fetched": 0, "raw_count": 0, "errors": [str(e)]}
    for group in data.get("grouped") or []:
        for p in group.get("posts") or []:
            rel = p.get("url", "")
            full_url = f"https://hasjob.co{rel}" if rel.startswith("/") else rel
            loc = p.get("location") or ""
            jobs.append({
                "source": "hasjob",
                "source_id": rel,
                "title": p.get("headline", ""),
                "company": p.get("company_name", ""),
                "location": loc,
                "is_remote": bool(re.search(r"remote|anywhere|wfh|work\s+from\s+home", loc, re.I)),
                "location_restrictions": ["India"] if re.search(r"india", loc, re.I) else [],
                "experience_text": "",
                "min_exp": None,
                "max_exp": None,
                "salary": "",
                "tags": [],
                "description": "",
                "job_url": full_url,
                "apply_url": full_url,
                "posted_at": (p.get("date") or "")[:10],
                "requires_login": False,
            })
    return jobs, {"source": "hasjob", "pages_fetched": 1, "raw_count": len(jobs), "errors": errors}


def scrape_wwr_rss() -> tuple[list[dict], dict]:
    """Scrape WeWorkRemotely front-end & full-stack RSS feeds."""
    feeds = [
        "https://weworkremotely.com/categories/remote-front-end-programming-jobs.rss",
        "https://weworkremotely.com/categories/remote-full-stack-programming-jobs.rss",
    ]
    seen: set[str] = set()
    jobs: list[dict] = []
    errors: list[str] = []
    pages = 0
    for feed_url in feeds:
        try:
            xml_text = http_get(feed_url)
            pages += 1
            root = ET.fromstring(xml_text)
        except Exception as e:
            errors.append(f"{feed_url}: {e}")
            continue
        for item in root.findall(".//item"):
            link = (item.findtext("link") or "").strip()
            if not link or link in seen:
                continue
            seen.add(link)
            raw_title = (item.findtext("title") or "").strip()
            if ":" in raw_title:
                company, title = [x.strip() for x in raw_title.split(":", 1)]
            else:
                company, title = "", raw_title
            region = (item.findtext("region") or "").strip()
            country = (item.findtext("country") or "").strip()
            loc = ", ".join(x for x in [region, country] if x) or "Worldwide Remote"
            desc = clean_text(item.findtext("description") or "")
            skills = [s.strip() for s in (item.findtext("skills") or "").split(",") if s.strip()]
            jobs.append({
                "source": "weworkremotely",
                "source_id": item.findtext("guid") or link,
                "title": title,
                "company": company,
                "location": f"Remote ({loc})",
                "is_remote": True,
                "location_restrictions": [loc] if loc else [],
                "experience_text": "",
                "min_exp": None,
                "max_exp": None,
                "salary": "",
                "tags": skills,
                "description": desc[:2500],
                "job_url": link,
                "apply_url": link,
                "posted_at": (item.findtext("pubDate") or "")[:16],
                "requires_login": False,
            })
    return jobs, {"source": "weworkremotely", "pages_fetched": pages, "raw_count": len(jobs), "errors": errors}


def deduplicate(jobs: list[dict]) -> list[dict]:
    """Deduplicate by URL first, then (company, title) keeping highest-scored entry."""
    by_key: dict[str, dict] = {}
    for j in sorted(jobs, key=lambda x: x.get("match_score", 0), reverse=True):
        url_key = (j.get("job_url") or "").split("?")[0].rstrip("/").lower()
        ct_key = f"{normalize_key(j.get('company', ''))}::{normalize_key(j.get('title', ''))}"
        if url_key and url_key in by_key:
            continue
        if ct_key != "::" and ct_key in by_key:
            continue
        if url_key:
            by_key[url_key] = j
        if ct_key != "::":
            by_key[ct_key] = j
    # Return unique values preserving sort order
    seen_obj: set[int] = set()
    unique: list[dict] = []
    for v in by_key.values():
        if id(v) not in seen_obj:
            seen_obj.add(id(v))
            unique.append(v)
    return unique


def main() -> None:
    parser = argparse.ArgumentParser(description="Scrape React/Frontend/Web Dev jobs (~1 yr, Pune/Mumbai/Remote).")
    parser.add_argument("--no-details", action="store_true", help="Skip fetching Internshala detail pages for experience.")
    parser.add_argument("--strict-1yr", action="store_true", help="Exclude stretch 2-year roles from jobs.json.")
    parser.add_argument("--max-pages", type=int, default=50, help="Max pages per query for paginated HTML boards (default: 50).")
    parser.add_argument("--api-max-pages", type=int, default=12, help="Max pages per query for large APIs like Arbeitnow/Himalayas (default: 12).")
    args = parser.parse_args()

    print("Starting multi-source job scrape...", flush=True)
    scrapers = [
        ("internshala", lambda: scrape_internshala(max_pages_per_query=args.max_pages, fetch_details=not args.no_details)),
        ("wellfound", lambda: scrape_wellfound(max_pages_per_query=min(args.max_pages, 10))),
        ("hasjob", scrape_hasjob),
        ("remotive", scrape_remotive),
        ("remoteok", scrape_remoteok),
        ("jobicy", scrape_jobicy),
        ("weworkremotely", scrape_wwr_rss),
        ("arbeitnow", lambda: scrape_arbeitnow(max_pages=args.api_max_pages)),
        ("himalayas", lambda: scrape_himalayas(max_pages_per_query=args.api_max_pages)),
    ]

    all_raw: list[dict] = []
    source_stats: list[dict] = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as ex:
        fut_map = {ex.submit(fn): name for name, fn in scrapers}
        for fut in concurrent.futures.as_completed(fut_map):
            name = fut_map[fut]
            try:
                jobs, stat = fut.result()
                all_raw.extend(jobs)
                source_stats.append(stat)
                print(
                    f"  [OK] {name:16s} pages={stat['pages_fetched']:3d} raw={stat['raw_count']:4d} errors={len(stat['errors'])}",
                    flush=True,
                )
            except Exception as e:
                source_stats.append({"source": name, "pages_fetched": 0, "raw_count": 0, "errors": [str(e)]})
                print(f"  [ERR] {name:15s} {e}", flush=True)

    evaluated = [evaluate_job(j, include_stretch=not args.strict_1yr) for j in all_raw]
    matched_raw = [j for j in evaluated if j.get("matched")]
    matched_unique = deduplicate(matched_raw)

    # Sort best matches first: exact_1yr + Pune/Mumbai/Remote India + React
    matched_unique.sort(key=lambda x: (-x.get("match_score", 0), x.get("source", ""), x.get("title", "")))

    # Build clean output for the form-filling workflow
    clean_jobs: list[dict] = []
    for idx, j in enumerate(matched_unique, start=1):
        clean_jobs.append({
            "id": idx,
            "source": j["source"],
            "title": j["title"],
            "company": j["company"],
            "location": j["location"],
            "location_tags": j.get("location_tags", []),
            "experience": j.get("experience_text", ""),
            "fit_tier": j["fit_tier"],
            "match_score": j.get("match_score", 0),
            "salary": j.get("salary", ""),
            "posted_at": j.get("posted_at", ""),
            "job_url": j.get("job_url", ""),
            "apply_url": j.get("apply_url") or j.get("job_url", ""),
            "requires_login": bool(j.get("requires_login")),
            "match_reasons": j.get("match_reasons", []),
            "tags": [t for t in (j.get("tags") or []) if t],
            "status": "pending",
        })

    # Write outputs
    scraped_at = dt.datetime.now(dt.timezone.utc).isoformat()
    jobs_out = DATA_DIR / "jobs.json"
    raw_out = DATA_DIR / "jobs_all_raw.json"
    summary_out = DATA_DIR / "scrape_summary.json"

    jobs_out.write_text(json.dumps({
        "generated_at": scraped_at,
        "criteria": {
            "roles": ["React Developer", "Frontend Developer", "Web Developer"],
            "experience_years": 1,
            "locations": ["Pune", "Mumbai", "Remote (India/Worldwide)"],
        },
        "total_matched": len(clean_jobs),
        "jobs": clean_jobs,
    }, indent=2, ensure_ascii=False), encoding="utf-8")

    # Compact raw archive without full descriptions to keep file reasonable
    raw_compact = [
        {k: v for k, v in j.items() if k != "description"}
        for j in evaluated
    ]
    raw_out.write_text(json.dumps(raw_compact, indent=2, ensure_ascii=False), encoding="utf-8")

    # Breakdown stats
    by_source: dict[str, int] = {}
    by_tier: dict[str, int] = {}
    by_loc: dict[str, int] = {}
    for j in clean_jobs:
        by_source[j["source"]] = by_source.get(j["source"], 0) + 1
        by_tier[j["fit_tier"]] = by_tier.get(j["fit_tier"], 0) + 1
        for lt in j["location_tags"]:
            by_loc[lt] = by_loc.get(lt, 0) + 1

    summary = {
        "generated_at": scraped_at,
        "total_raw_scraped": len(all_raw),
        "total_matched_before_dedup": len(matched_raw),
        "total_matched_unique": len(clean_jobs),
        "by_source": by_source,
        "by_fit_tier": by_tier,
        "by_location_tag": by_loc,
        "source_details": sorted(source_stats, key=lambda s: s["source"]),
    }
    summary_out.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")

    print("\n=== SCRAPE SUMMARY ===", flush=True)
    print(f"Total raw scraped : {len(all_raw)}", flush=True)
    print(f"Total matched     : {len(clean_jobs)} (unique)", flush=True)
    print(f"By source         : {by_source}", flush=True)
    print(f"By fit tier       : {by_tier}", flush=True)
    print(f"By location tag   : {by_loc}", flush=True)
    print(f"Saved             : {jobs_out}", flush=True)


if __name__ == "__main__":
    main()
