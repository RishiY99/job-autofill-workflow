#!/usr/bin/env python3
"""
Safe parallel job-application form autofiller.

STRICT SAFETY GUARANTEES:
  1. NEVER submits any form or clicks Submit / Apply / Next / Continue / Proceed /
     Send / Finish / Confirm buttons — not even to advance to a new page.
  2. NEVER bypasses logins, CAPTCHAs, or anti-bot verification checks. Instead,
     pauses the tab, records it in data/action_required.json, alerts the user in
     the terminal (and desktop notification if available), and waits for the user
     to handle it manually in the visible browser window.
  3. Opens tabs simultaneously (configurable concurrency) in a visible Chrome/
     Chromium browser so the user can review and submit each tab themselves.
  4. Calculates a field-fill confidence / accuracy score per tab. If accuracy is
     below 99.0% (or any required field is unfilled or uncertain), writes exact
     unfilled field details + screenshot path to data/fallback_queue.json so the
     AI assistant (fallback) can draft/fill the rest.

Designed to run locally on the user's machine (with a visible browser window).
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
SCREENSHOT_DIR = DATA_DIR / "screenshots"
DATA_DIR.mkdir(parents=True, exist_ok=True)
SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)

# Buttons/links we must NEVER click under any circumstances.
FORBIDDEN_ACTION_RE = re.compile(
    r"\b(submit|apply|send|next|continue|proceed|save\s*(&|and)\s*continue|"
    r"review\s*(&|and)\s*submit|finish|confirm|complete|register|post\s+application)\b",
    re.I,
)

# Keywords signaling a login gate.
LOGIN_TEXT_RE = re.compile(
    r"\b(sign\s*in\s+to\s+apply|log\s*in\s+to\s+apply|login\s+required|"
    r"create\s+an?\s+account\s+to\s+apply|continue\s+with\s+google|"
    r"sign\s+in\s+with\s+linkedin|please\s+sign\s+in|log\s+in\s+to\s+continue)\b",
    re.I,
)

LOGIN_URL_RE = re.compile(r"/(login|signin|sign-in|log-in|auth|oauth|sso|register|signup)\b", re.I)

# Keywords/selectors signaling CAPTCHA / human verification.
CAPTCHA_TEXT_RE = re.compile(
    r"\b(verify\s+you\s+are\s+(?:a\s+)?human|i(?:'m|\s+am)\s+not\s+a\s+robot|"
    r"just\s+a\s+moment|security\s+check|human\s+verification|"
    r"complete\s+the\s+captcha|checking\s+your\s+browser)\b",
    re.I,
)


def notify_user(title: str, message: str) -> None:
    """Print loud terminal alert and trigger optional OS desktop notification."""
    banner = "=" * 72
    print(f"\n{banner}\n[ACTION REQUIRED] {title}\n{message}\n{banner}\n", flush=True)
    # Try desktop notification quietly on Linux/macOS
    try:
        if sys.platform.startswith("linux") and shutil.which("notify-send"):
            subprocess.Popen(["notify-send", title, message], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif sys.platform == "darwin" and shutil.which("osascript"):
            safe_t = title.replace('"', "'")
            safe_m = message.replace('"', "'")
            subprocess.Popen(
                ["osascript", "-e", f'display notification "{safe_m}" with title "{safe_t}"'],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
    except Exception:
        pass


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


# ---------------------------------------------------------------------------
# Field matching rules (profile.json -> value, confidence, field_key)
# ---------------------------------------------------------------------------

def build_profile_index(profile: dict[str, Any]) -> dict[str, Any]:
    """Flatten common profile fields into normalized lookups."""
    personal = profile.get("personal", {})
    links = profile.get("links", {})
    work = profile.get("experience", {})
    prefs = profile.get("preferences", {})
    edu = profile.get("education", {})
    screening = profile.get("screening_defaults", {})

    first = personal.get("first_name", "").strip()
    last = personal.get("last_name", "").strip()
    full_name = personal.get("full_name", "").strip() or f"{first} {last}".strip()
    if not first and full_name:
        parts = full_name.split()
        first = parts[0]
        last = " ".join(parts[1:]) if len(parts) > 1 else ""

    return {
        "full_name": full_name,
        "first_name": first,
        "last_name": last,
        "email": personal.get("email", ""),
        "phone": personal.get("phone", ""),
        "phone_country_code": personal.get("phone_country_code", "+91"),
        "city": personal.get("city", ""),
        "state": personal.get("state", ""),
        "country": personal.get("country", "India"),
        "postal_code": personal.get("postal_code", ""),
        "address": personal.get("address", ""),
        "location_full": personal.get("location_full") or ", ".join(x for x in [personal.get("city", ""), personal.get("state", ""), personal.get("country", "India")] if x),
        "linkedin": links.get("linkedin", ""),
        "github": links.get("github", ""),
        "portfolio": links.get("portfolio", ""),
        "website": links.get("portfolio") or links.get("website") or links.get("github", ""),
        "twitter": links.get("twitter", ""),
        "current_company": work.get("current_company", ""),
        "current_title": work.get("current_title", ""),
        "total_experience_years": str(work.get("total_years", "1")),
        "react_experience_years": str(work.get("react_years", work.get("total_years", "1"))),
        "notice_period": work.get("notice_period", ""),
        "notice_period_days": str(work.get("notice_period_days", "")),
        "current_ctc": str(prefs.get("current_ctc", "")),
        "expected_ctc": str(prefs.get("expected_ctc", "")),
        "preferred_locations": ", ".join(prefs.get("preferred_locations", [])) if isinstance(prefs.get("preferred_locations"), list) else str(prefs.get("preferred_locations", "")),
        "willing_to_relocate": prefs.get("willing_to_relocate", ""),
        "work_authorization": screening.get("authorized_to_work_india", ""),
        "requires_sponsorship": screening.get("requires_sponsorship", ""),
        "highest_degree": edu.get("degree", ""),
        "college": edu.get("college", ""),
        "graduation_year": str(edu.get("graduation_year", "")),
        "cgpa": str(edu.get("cgpa", "")),
        "skills": ", ".join(profile.get("skills", [])) if isinstance(profile.get("skills"), list) else str(profile.get("skills", "")),
        "summary": profile.get("summary", ""),
        "cover_letter": profile.get("cover_letter_default", ""),
        "date_of_birth": personal.get("date_of_birth", ""),
        "gender": personal.get("gender", ""),
        "languages": personal.get("languages", ""),
        "us_shift_comfortable": screening.get("comfortable_with_us_shift") or prefs.get("us_shift_comfortable", ""),
        "resume_path": profile.get("resume_path", ""),
        "custom_answers": profile.get("custom_answers", {}),
    }


FIELD_PATTERNS: list[tuple[str, re.Pattern[str], float]] = [
    ("email", re.compile(r"\be[\s\-]?mail\b", re.I), 0.99),
    ("phone", re.compile(r"\b(phone|mobile|contact\s*(?:no|number)|tel(?:ephone)?|whatsapp)\b", re.I), 0.98),
    ("first_name", re.compile(r"\b(first\s*name|fname|given\s*name)\b", re.I), 0.99),
    ("last_name", re.compile(r"\b(last\s*name|lname|surname|family\s*name)\b", re.I), 0.99),
    ("full_name", re.compile(r"\b(full\s*name|your\s*name|candidate\s*name|^name$)\b", re.I), 0.98),
    ("linkedin", re.compile(r"\blinked\s*in\b", re.I), 0.99),
    ("github", re.compile(r"\bgit\s*hub\b", re.I), 0.99),
    ("portfolio", re.compile(r"\b(portfolio|personal\s*(?:site|website|url)|work\s*samples?|projects?\s*url)\b", re.I), 0.96),
    ("website", re.compile(r"\b(website|blog|homepage|url)\b", re.I), 0.90),
    ("current_company", re.compile(r"\b(current\s*(?:company|employer|organization)|most\s*recent\s*(?:company|employer)|company\s*name)\b", re.I), 0.96),
    ("current_title", re.compile(r"\b(current\s*(?:title|role|designation|position)|job\s*title)\b", re.I), 0.96),
    ("react_experience_years", re.compile(r"\b(years?.*react|react.*(?:exp|years?))\b", re.I), 0.95),
    ("total_experience_years", re.compile(r"\b(total\s*(?:years?\s*(?:of\s*)?)?experience|years?\s*of\s*experience|work\s*experience|\byoe\b)\b", re.I), 0.95),
    ("notice_period", re.compile(r"\b(notice\s*period|how\s*soon\s*can\s*you\s*join|earliest\s*start|joining\s*time|availability)\b", re.I), 0.95),
    ("current_ctc", re.compile(r"\b(current\s*(?:ctc|salary|compensation|package|pay))\b", re.I), 0.96),
    ("expected_ctc", re.compile(r"\b(expected\s*(?:ctc|salary|compensation|package|pay)|salary\s*expectation|desired\s*salary)\b", re.I), 0.96),
    ("city", re.compile(r"\b(current\s*city|city|town)\b", re.I), 0.95),
    ("state", re.compile(r"\b(state|province|region)\b", re.I), 0.92),
    ("country", re.compile(r"\b(country|nation)\b", re.I), 0.95),
    ("postal_code", re.compile(r"\b(pin\s*code|zip\s*code|postal\s*code)\b", re.I), 0.97),
    ("address", re.compile(r"\b(street\s*address|mailing\s*address|residential\s*address|address)\b", re.I), 0.90),
    ("location_full", re.compile(r"\b(current\s*location|your\s*location|where\s*are\s*you\s*(?:based|located))\b", re.I), 0.93),
    ("date_of_birth", re.compile(r"\b(date\s*of\s*birth|\bdob\b|birth\s*date)\b", re.I), 0.98),
    ("gender", re.compile(r"\b(gender|sex)\b", re.I), 0.96),
    ("languages", re.compile(r"\b(languages?\s*(?:spoken|known)?)\b", re.I), 0.93),
    ("college", re.compile(r"\b(university|college|institute|school)\b", re.I), 0.92),
    ("highest_degree", re.compile(r"\b(degree|qualification|education\s*level|highest\s*education)\b", re.I), 0.92),
    ("graduation_year", re.compile(r"\b(graduation\s*year|passing\s*year|year\s*of\s*passing|batch)\b", re.I), 0.94),
    ("cgpa", re.compile(r"\b(cgpa|gpa|percentage|grade)\b", re.I), 0.93),
    ("cover_letter", re.compile(r"\b(cover\s*letter|why\s*(?:do\s*you\s*want|should\s*we\s*hire)|introduce\s*yourself|additional\s*info)\b", re.I), 0.80),
    ("summary", re.compile(r"\b(summary|bio|about\s*(?:you|yourself))\b", re.I), 0.85),
    ("skills", re.compile(r"\b(skills|tech\s*stack|technologies|key\s*skills)\b", re.I), 0.90),
    ("willing_to_relocate", re.compile(r"\b(relocat(?:e|ion))\b", re.I), 0.92),
    ("us_shift_comfortable", re.compile(r"\b(us\s*shift|night\s*shift|us\s*overlap|us\s*time\s*zone)\b", re.I), 0.92),
    ("requires_sponsorship", re.compile(r"\b(visa\s*sponsor|sponsorship)\b", re.I), 0.95),
    ("work_authorization", re.compile(r"\b(authorized\s*to\s*work|legally\s*authorized|work\s*permit|eligible\s*to\s*work)\b", re.I), 0.93),
]


def match_field(hint: str, field_type: str, idx: dict[str, Any]) -> tuple[str | None, str, float]:
    """Return (profile_key, value, confidence) for a given field descriptor."""
    h = (hint or "").strip()
    if field_type == "file" and re.search(r"\b(resume|cv|upload)\b", h, re.I):
        rp = idx.get("resume_path", "")
        if rp and Path(rp).expanduser().is_file():
            return "resume_path", str(Path(rp).expanduser().resolve()), 0.99
        return "resume_path", "", 0.0

    if field_type == "email" and idx.get("email"):
        return "email", idx["email"], 0.99
    if field_type == "tel" and idx.get("phone"):
        return "phone", idx["phone"], 0.98

    # Check exact/substring custom answers first
    for q_pat, ans in (idx.get("custom_answers") or {}).items():
        if q_pat and q_pat.lower() in h.lower() and ans:
            return f"custom:{q_pat}", str(ans), 0.96

    for key, pat, conf in FIELD_PATTERNS:
        if pat.search(h):
            val = str(idx.get(key) or "").strip()
            if val:
                return key, val, conf
            return key, "", 0.0

    return None, "", 0.0


# ---------------------------------------------------------------------------
# Browser inspection & safe autofill helpers
# ---------------------------------------------------------------------------

async def detect_gates(page) -> tuple[str | None, str]:
    """Detect login walls or human verification challenges WITHOUT bypassing them."""
    url = page.url or ""
    try:
        body_text = (await page.evaluate("() => (document.body ? document.body.innerText : '').slice(0, 6000)")) or ""
    except Exception:
        body_text = ""

    # CAPTCHA / human verification iframes & text
    try:
        has_captcha_frame = await page.evaluate("""() => {
            const iframes = Array.from(document.querySelectorAll('iframe'));
            return iframes.some(f => {
                const s = ((f.src || '') + ' ' + (f.title || '')).toLowerCase();
                return s.includes('recaptcha') || s.includes('hcaptcha') || s.includes('turnstile') || s.includes('captcha');
            }) || !!document.querySelector('.cf-turnstile, .g-recaptcha, .h-captcha, #challenge-running');
        }""")
    except Exception:
        has_captcha_frame = False

    if has_captcha_frame or CAPTCHA_TEXT_RE.search(body_text):
        # Ignore harmless invisible recaptcha badge if real form inputs are present unless challenge text shows
        if CAPTCHA_TEXT_RE.search(body_text) or "challenge" in body_text.lower():
            return "NEEDS_HUMAN_VERIFICATION", "Detected CAPTCHA / human verification challenge. Complete it manually in the browser tab."

    # Login gate
    try:
        has_password = await page.evaluate("() => !!document.querySelector('input[type=\"password\"]:not([disabled])')")
    except Exception:
        has_password = False

    if has_password or LOGIN_URL_RE.search(url) or LOGIN_TEXT_RE.search(body_text):
        if has_password or LOGIN_URL_RE.search(url):
            return "NEEDS_LOGIN", f"Detected login page ({url}). Sign in manually in the browser tab."
        # Soft check: only flag login text if no obvious application form fields are visible
        try:
            visible_inputs = await page.evaluate(
                "() => document.querySelectorAll('input[type=\"text\"], input[type=\"email\"], input[type=\"file\"], textarea').length"
            )
        except Exception:
            visible_inputs = 0
        if visible_inputs == 0:
            return "NEEDS_LOGIN", "Detected sign-in prompt before application form. Sign in manually in the browser tab."

    return None, ""


async def inject_safety_banner(page, job: dict[str, Any], status: str, accuracy: float | None = None) -> None:
    """Inject a non-intrusive top status banner reminding user automation NEVER submits."""
    acc_str = f" | Autofill Accuracy: {accuracy:.1f}%" if accuracy is not None else ""
    msg = (
        f"SAFE AUTOFILL PAUSED [{status}]{acc_str} — "
        f"{job.get('title', '')} @ {job.get('company', '')} | "
        f"Review all fields before clicking Next/Submit yourself."
    )
    color = "#14532d" if (accuracy is not None and accuracy >= 99.0 and status == "READY_FOR_REVIEW") else "#7c2d12"
    try:
        await page.evaluate(
            """([msg, bg]) => {
                let el = document.getElementById('__safe_autofill_banner__');
                if (!el) {
                    el = document.createElement('div');
                    el.id = '__safe_autofill_banner__';
                    el.style.cssText = 'position:fixed;top:0;left:0;right:0;z-index:2147483647;padding:10px 16px;font:600 13px/1.4 system-ui,sans-serif;color:#fff;text-align:center;box-shadow:0 2px 10px rgba(0,0,0,0.25);';
                    document.body && document.body.prepend(el);
                }
                el.style.background = bg;
                el.textContent = msg;
            }""",
            [msg, color],
        )
    except Exception:
        pass


async def extract_fields(page) -> list[dict[str, Any]]:
    """Discover all visible interactive form fields in the page."""
    return await page.evaluate("""() => {
        const isVisible = (el) => {
            if (el.type === 'file') return true;
            const style = window.getComputedStyle(el);
            if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
            const r = el.getBoundingClientRect();
            return r.width > 0 && r.height > 0;
        };
        const getLabel = (el) => {
            if (el.id) {
                const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                if (lbl && lbl.innerText.trim()) return lbl.innerText.trim();
            }
            const parentLbl = el.closest('label');
            if (parentLbl && parentLbl.innerText.trim()) return parentLbl.innerText.trim();
            if (el.getAttribute('aria-label')) return el.getAttribute('aria-label').trim();
            const ariaBy = el.getAttribute('aria-labelledby');
            if (ariaBy) {
                const ref = document.getElementById(ariaBy);
                if (ref && ref.innerText.trim()) return ref.innerText.trim();
            }
            const group = el.closest('fieldset, .field, .form-group, .application-question, [data-qa]');
            if (group) {
                const q = group.querySelector('legend, label, .label, .question-text, h3, h4');
                if (q && q.innerText.trim()) return q.innerText.trim();
            }
            return el.placeholder || el.name || el.id || '';
        };

        const els = Array.from(document.querySelectorAll('input, textarea, select'));
        const results = [];
        els.forEach((el, i) => {
            const type = (el.type || el.tagName.toLowerCase()).toLowerCase();
            if (['hidden', 'submit', 'button', 'reset', 'image', 'search', 'password'].includes(type)) return;
            if (el.disabled || el.readOnly) return;
            if (!isVisible(el)) return;

            el.setAttribute('data-autofill-idx', String(i));
            const label = getLabel(el).replace(/\\s+/g, ' ').slice(0, 180);
            const hint = [label, el.placeholder || '', el.name || '', el.id || '', el.getAttribute('aria-label') || ''].join(' ').trim();
            const options = el.tagName === 'SELECT'
                ? Array.from(el.options).map(o => ({ text: o.text.trim(), value: o.value }))
                : [];
            const required = el.required || el.getAttribute('aria-required') === 'true' || label.includes('*');

            results.push({
                idx: i,
                tag: el.tagName.toLowerCase(),
                type,
                name: el.name || '',
                id: el.id || '',
                label,
                hint,
                required,
                value: el.value || '',
                options,
            });
        });
        return results;
    }""")


async def fill_tab(
    page,
    job: dict[str, Any],
    profile_idx: dict[str, Any],
    tab_number: int,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Load and safely autofill a single tab. NEVER clicks Submit/Next/Apply."""
    url = job.get("apply_url") or job.get("job_url") or ""
    result: dict[str, Any] = {
        "tab": tab_number,
        "job_id": job.get("id"),
        "title": job.get("title"),
        "company": job.get("company"),
        "source": job.get("source"),
        "url": url,
        "final_url": url,
        "status": "PENDING",
        "accuracy_percent": 0.0,
        "total_fields": 0,
        "filled_fields": 0,
        "unfilled_fields": [],
        "notes": "",
        "screenshot": "",
    }

    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=35000)
        await page.wait_for_timeout(1500)
    except Exception as e:
        result["status"] = "LOAD_ERROR"
        result["notes"] = str(e)[:200]
        return result

    result["final_url"] = page.url

    # Prevent accidental form submission via script/enter while reviewing
    try:
        await page.evaluate("""() => {
            document.addEventListener('submit', (e) => {
                if (window.__AUTOFILL_BLOCK_SUBMIT__) {
                    e.preventDefault();
                    e.stopImmediatePropagation();
                    console.warn('Blocked automatic form submit.');
                }
            }, true);
            window.__AUTOFILL_BLOCK_SUBMIT__ = true;
        }""")
    except Exception:
        pass

    # 1. Gate check (login / human verification)
    gate, gate_msg = await detect_gates(page)
    if gate:
        result["status"] = gate
        result["notes"] = gate_msg
        shot = SCREENSHOT_DIR / f"tab_{tab_number}_{gate.lower()}.png"
        try:
            await page.screenshot(path=str(shot), full_page=False)
            result["screenshot"] = str(shot)
        except Exception:
            pass
        await inject_safety_banner(page, job, gate)
        notify_user(f"Tab {tab_number}: {gate}", f"{job.get('title')} @ {job.get('company')}\n{gate_msg}\nURL: {page.url}")
        return result

    # 2. Extract visible form fields
    fields = await extract_fields(page)
    result["total_fields"] = len(fields)

    if len(fields) == 0:
        # Often a job detail page where the user must click "Apply" to reveal the form.
        # Remember: we NEVER click Apply/Next/Submit automatically!
        result["status"] = "NEEDS_USER_TO_OPEN_FORM"
        result["notes"] = (
            "No visible application form inputs on this page (likely a job description page). "
            "Please click 'Apply' yourself in this tab, then re-run autofill on open tabs."
        )
        await inject_safety_banner(page, job, "CLICK APPLY TO OPEN FORM")
        return result

    filled_count = 0
    unfilled: list[dict[str, Any]] = []

    for f in fields:
        # Skip radio/checkbox groups if we don't have a high-confidence match
        prof_key, val, conf = match_field(f["hint"], f["type"], profile_idx)
        sel = f'[data-autofill-idx="{f["idx"]}"]'
        loc = page.locator(sel).first

        if not prof_key or not val or conf < 0.85:
            reason = "no_profile_match" if not prof_key else ("missing_profile_value" if not val else f"low_confidence({conf:.2f})")
            unfilled.append({
                "label": f["label"],
                "type": f["type"],
                "name": f["name"],
                "required": f["required"],
                "options": [o["text"] for o in f.get("options", [])[:20]],
                "suggested_key": prof_key,
                "reason": reason,
            })
            if not dry_run:
                try:
                    await loc.evaluate("el => { el.style.outline = '2px solid #f59e0b'; el.style.backgroundColor = '#fffbeb'; }")
                except Exception:
                    pass
            continue

        # Attempt safe fill
        did_fill = False
        if not dry_run:
            try:
                if f["type"] == "file":
                    await loc.set_input_files(val)
                    did_fill = True
                elif f["tag"] == "select":
                    val_l = val.lower()
                    matched_opt = None
                    for opt in f.get("options", []):
                        ot = (opt.get("text") or "").strip().lower()
                        ov = (opt.get("value") or "").strip().lower()
                        if val_l == ot or val_l == ov or (len(val_l) >= 3 and val_l in ot):
                            matched_opt = opt.get("value")
                            break
                    if matched_opt is not None:
                        await loc.select_option(value=matched_opt)
                        did_fill = True
                elif f["type"] in ("radio", "checkbox"):
                    # Leave unchecked unless explicit match; safer for fallback
                    did_fill = False
                else:
                    await loc.fill(val)
                    did_fill = True

                if did_fill:
                    await loc.evaluate("el => { el.style.outline = '2px solid #16a34a'; el.style.backgroundColor = '#f0fdf4'; }")
            except Exception as e:
                did_fill = False
                unfilled.append({
                    "label": f["label"],
                    "type": f["type"],
                    "name": f["name"],
                    "required": f["required"],
                    "options": [o["text"] for o in f.get("options", [])[:20]],
                    "suggested_key": prof_key,
                    "reason": f"fill_error:{str(e)[:80]}",
                })
                continue
        else:
            did_fill = True

        if did_fill:
            filled_count += 1
        else:
            unfilled.append({
                "label": f["label"],
                "type": f["type"],
                "name": f["name"],
                "required": f["required"],
                "options": [o["text"] for o in f.get("options", [])[:20]],
                "suggested_key": prof_key,
                "reason": "option_not_matched",
            })

    # Re-enable native submit listener ONLY after user reviews (actually let's remove our block flag so user's own click works!)
    try:
        await page.evaluate("() => { window.__AUTOFILL_BLOCK_SUBMIT__ = false; }")
    except Exception:
        pass

    accuracy = (filled_count / len(fields)) * 100.0 if fields else 0.0
    result["filled_fields"] = filled_count
    result["accuracy_percent"] = round(accuracy, 2)
    result["unfilled_fields"] = unfilled

    if accuracy >= 99.0 and not unfilled:
        result["status"] = "READY_FOR_REVIEW"
        result["notes"] = "All detected fields filled (>=99%). Review and click Next/Submit yourself."
    else:
        result["status"] = "NEEDS_FALLBACK"
        result["notes"] = (
            f"Accuracy {accuracy:.1f}% is below 99%. {len(unfilled)} field(s) exported to "
            "data/fallback_queue.json for AI fallback completion."
        )
        shot = SCREENSHOT_DIR / f"tab_{tab_number}_fallback.png"
        try:
            await page.screenshot(path=str(shot), full_page=True)
            result["screenshot"] = str(shot)
        except Exception:
            pass

    await inject_safety_banner(page, job, result["status"], accuracy)
    return result


async def run_workflow(args: argparse.Namespace) -> None:
    from playwright.async_api import async_playwright

    jobs_path = Path(args.jobs)
    profile_path = Path(args.profile)

    if not jobs_path.is_file():
        print(f"ERROR: jobs file not found: {jobs_path}. Run scrape_jobs.py first.", file=sys.stderr)
        sys.exit(1)
    if not profile_path.is_file():
        print(
            f"ERROR: profile file not found: {profile_path}. "
            "Copy profile.template.json to profile.json and fill in your personal info.",
            file=sys.stderr,
        )
        sys.exit(1)

    jobs_data = load_json(jobs_path)
    jobs: list[dict[str, Any]] = jobs_data.get("jobs", jobs_data) if isinstance(jobs_data, dict) else jobs_data
    profile: dict[str, Any] = load_json(profile_path)
    if args.resume:
        profile["resume_path"] = args.resume
    profile_idx = build_profile_index(profile)

    # Filter jobs
    selected = [j for j in jobs if j.get("status", "pending") == "pending"]
    if args.source:
        wanted = {s.strip().lower() for s in args.source.split(",")}
        selected = [j for j in selected if j.get("source", "").lower() in wanted]
    if args.limit > 0:
        selected = selected[: args.limit]

    if not selected:
        print("No matching pending jobs found.")
        return

    print(
        f"Opening {len(selected)} job tab(s) simultaneously in batches of "
        f"{len(selected) if args.all_at_once else args.concurrency}...\n"
        "SAFETY MODE ON: Script will NEVER submit forms or click Next/Apply/Continue.\n",
        flush=True,
    )

    user_data_dir = Path(args.user_data_dir).expanduser().resolve()
    user_data_dir.mkdir(parents=True, exist_ok=True)

    async with async_playwright() as p:
        launch_kwargs: dict[str, Any] = {
            "user_data_dir": str(user_data_dir),
            "headless": args.headless,
            "viewport": {"width": 1366, "height": 860},
            "args": ["--start-maximized"],
        }
        if args.chrome_channel:
            launch_kwargs["channel"] = args.chrome_channel

        context = await p.chromium.launch_persistent_context(**launch_kwargs)
        pages_map: list[tuple[Any, dict[str, Any], int]] = []

        batch_size = len(selected) if args.all_at_once else max(1, args.concurrency)
        all_results: list[dict[str, Any]] = []

        for start in range(0, len(selected), batch_size):
            batch = selected[start : start + batch_size]
            tasks = []
            batch_entries = []
            for offset, job in enumerate(batch):
                tab_num = start + offset + 1
                page = await context.new_page()
                batch_entries.append((page, job, tab_num))
                pages_map.append((page, job, tab_num))
                tasks.append(fill_tab(page, job, profile_idx, tab_num, dry_run=args.dry_run))

            results = await asyncio.gather(*tasks)
            all_results.extend(results)

            # Save reports after each batch
            action_needed = [r for r in all_results if r["status"] in ("NEEDS_LOGIN", "NEEDS_HUMAN_VERIFICATION")]
            fallback_needed = [r for r in all_results if r["status"] in ("NEEDS_FALLBACK", "NEEDS_USER_TO_OPEN_FORM")]

            save_json(DATA_DIR / "autofill_report.json", {
                "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                "total_processed": len(all_results),
                "results": all_results,
            })
            save_json(DATA_DIR / "action_required.json", action_needed)
            save_json(DATA_DIR / "fallback_queue.json", fallback_needed)

            print(f"\n--- Batch {start // batch_size + 1} Summary ---")
            for r in results:
                print(
                    f"  Tab {r['tab']:2d} | {r['status']:26s} | acc={r['accuracy_percent']:5.1f}% "
                    f"| filled={r['filled_fields']}/{r['total_fields']} | {r['company']} — {r['title']}"
                )

            if action_needed or fallback_needed:
                print(
                    f"\nSaved: data/action_required.json ({len(action_needed)}) | "
                    f"data/fallback_queue.json ({len(fallback_needed)})"
                )

            if args.headless:
                continue

            # Interactive pause: let user solve CAPTCHAs, log in, click Apply to reveal forms,
            # review filled fields, and click Next/Submit themselves!
            while True:
                cmd = input(
                    "\n[PAUSED] Options: [r] Re-run autofill on paused tabs | "
                    "[n] Open next batch | [q] Quit & close browser > "
                ).strip().lower()
                if cmd == "r":
                    retry_tasks = []
                    for page, job, tab_num in batch_entries:
                        retry_tasks.append(fill_tab(page, job, profile_idx, tab_num, dry_run=args.dry_run))
                    retry_results = await asyncio.gather(*retry_tasks)
                    by_tab = {r["tab"]: r for r in all_results}
                    for rr in retry_results:
                        by_tab[rr["tab"]] = rr
                    all_results = [by_tab[k] for k in sorted(by_tab)]
                    action_needed = [r for r in all_results if r["status"] in ("NEEDS_LOGIN", "NEEDS_HUMAN_VERIFICATION")]
                    fallback_needed = [r for r in all_results if r["status"] in ("NEEDS_FALLBACK", "NEEDS_USER_TO_OPEN_FORM")]
                    save_json(DATA_DIR / "autofill_report.json", {
                        "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                        "total_processed": len(all_results),
                        "results": all_results,
                    })
                    save_json(DATA_DIR / "action_required.json", action_needed)
                    save_json(DATA_DIR / "fallback_queue.json", fallback_needed)
                    for r in retry_results:
                        print(
                            f"  Tab {r['tab']:2d} | {r['status']:26s} | acc={r['accuracy_percent']:5.1f}% "
                            f"| filled={r['filled_fields']}/{r['total_fields']} | {r['company']} — {r['title']}"
                        )
                elif cmd == "q":
                    await context.close()
                    return
                else:
                    break

        await context.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Safe parallel job form autofiller (NEVER submits automatically).")
    parser.add_argument("--jobs", default=str(DATA_DIR / "jobs.json"), help="Path to scraped jobs.json")
    parser.add_argument("--profile", default=str(ROOT / "profile.json"), help="Path to personal profile.json")
    parser.add_argument("--resume", default="", help="Override resume file path (PDF/DOCX)")
    parser.add_argument("--concurrency", type=int, default=5, help="Simultaneous tabs per batch (default: 5)")
    parser.add_argument("--all-at-once", action="store_true", help="Open ALL selected links simultaneously")
    parser.add_argument("--limit", type=int, default=0, help="Max jobs to open (0 = all)")
    parser.add_argument("--source", default="", help="Comma-separated sources to include (e.g. remotive,remoteok)")
    parser.add_argument("--user-data-dir", default=str(ROOT / "browser_profile"), help="Persistent browser profile folder for logins")
    parser.add_argument("--chrome-channel", default="", help="Use installed browser channel (e.g. 'chrome' or 'msedge')")
    parser.add_argument("--dry-run", action="store_true", help="Detect fields & compute accuracy without typing into inputs")
    parser.add_argument("--headless", action="store_true", help="Run headless (only for dry-run testing; use headed mode for real review)")
    args = parser.parse_args()
    asyncio.run(run_workflow(args))


if __name__ == "__main__":
    main()
