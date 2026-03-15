"""
Pipeline for every URL:
   Get message from telegram group  →  Selenium 
   Send text to Groq (free, Llama-3)  →  JSON with title/location/description/requirements
   Save to PostgreSQL


"""

import os
import re
import json
import time
import asyncio

import requests
import psycopg2
from bs4 import BeautifulSoup
from groq import Groq
from telethon import TelegramClient
from urllib.parse import urlparse, parse_qs

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from dotenv import load_dotenv
load_dotenv()


TELEGRAM_API_ID   = int(os.getenv("TELEGRAM_API_ID"))
TELEGRAM_API_HASH = os.getenv("TELEGRAM_API_HASH")
TELEGRAM_GROUP    = os.getenv("TELEGRAM_GROUP")
MESSAGE_LIMIT     = 10   

GROQ_API_KEY      = os.getenv("GROQ_API_KEY")
GROQ_MODEL        = os.getenv("GROQ_MODEL")  

IGNORE_KEYWORDS = ["advertising", "donation", "boosting", "paypal", "reach us out", "support"]


 
telegram_client = TelegramClient("session", TELEGRAM_API_ID, TELEGRAM_API_HASH)
 
groq_client = Groq(api_key=GROQ_API_KEY)
 
http = requests.Session()
http.headers.update({
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )
})
 

 
conn = psycopg2.connect(
    dbname=os.getenv("DB_NAME"),
    user=os.getenv("DB_USER"),
    password=os.getenv("DB_PASSWORD"),
    host=os.getenv("DB_HOST"),
    port=os.getenv("DB_PORT")
)
cur = conn.cursor()


#build of postgrsql tables in db (when you download posgrase you ccan do in the pgadmin4)
cur.execute("""
CREATE TABLE IF NOT EXISTS messages (
    message_id BIGINT PRIMARY KEY,
    date       TIMESTAMP,
    text       TEXT,
    link       TEXT
);
""")
cur.execute("""
CREATE TABLE IF NOT EXISTS jobs (
    telegram_message_id BIGINT,
    url          TEXT UNIQUE,
    title        TEXT,
    location     TEXT,
    description  TEXT,
    requirements TEXT
);
""")
conn.commit()
 
 
_driver = None
 
def get_driver():
    global _driver
    if _driver is None:
        opts = Options()
        opts.add_argument("--start-maximized")
        opts.add_argument("--disable-blink-features=AutomationControlled")
        opts.add_argument(
            "user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        )
        _driver = webdriver.Chrome(options=opts)
        _driver.execute_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
        )
    return _driver
 
 

 
def _soup_to_text(html: str) -> str:
    """Strip all HTML tags and collapse blank lines → clean plain text."""
    soup = BeautifulSoup(html, "html.parser")
    # remove noise elements
    for tag in soup(["script", "style", "nav", "header", "footer",
                     "noscript", "aside", "iframe"]):
        tag.decompose()
    text = soup.get_text(separator="\n", strip=True)
    return re.sub(r"\n{3,}", "\n\n", text)
 
 
# it removes the cookies in site 
 
def _dismiss_cookie_popup(driver) -> None:
    """
    Dismiss a cookie/GDPR popup in a single fast JavaScript call.
    Runs in ~100ms regardless of how many selectors are checked.
    """
    js = """
    const ACCEPT_SELECTORS = [
        '#onetrust-accept-btn-handler',
        '#accept-recommended-btn-handler',
        '#CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll',
        '#CybotCookiebotDialogBodyButtonAccept',
        '#didomi-notice-agree-button',
        '#truste-consent-button',
        '.osano-cm-accept-all',
        '.osano-cm-button--type_accept',
        '.cc-btn.cc-allow',
        '.cookie-accept',
        '.accept-cookies',
        '#accept-cookies',
        '#cookie-accept',
        '[data-testid*="accept-all"]',
        '[data-testid*="cookie-accept"]',
        '[class*="acceptCookie"]',
        '[id*="acceptCookie"]',
    ];
 
    const CLOSE_SELECTORS = [
        '.onetrust-close-btn-handler',
        '#onetrust-close-btn-container button',
        '#CybotCookiebotDialogBodyButtonDecline',
        '.osano-cm-dismiss',
        '.didomi-continue-without-agreeing',
        '[data-testid*="cookie-close"]',
        '[class*="cookie-close"]',
        '[id*="cookie-close"]',
    ];
 
    const ACCEPT_TEXTS = [
        'accept all', 'accept all cookies', 'accept cookies',
        'allow all', 'allow cookies', 'i accept', 'i agree',
        'agree', 'consent', 'ok', 'got it', 'confirm', 'accept',
    ];
 
    const CLOSE_TEXTS = [
        'close', 'dismiss', 'no thanks', 'not now', '×', 'x',
        'reject all', 'deny', 'decline',
        'continue without accepting',
    ];
 
    function tryClick(el) {
        if (el && el.offsetParent !== null) {  // visible check
            el.click();
            return true;
        }
        return false;
    }
 
    // 1. Try accept selectors
    for (const sel of ACCEPT_SELECTORS) {
        try {
            const el = document.querySelector(sel);
            if (tryClick(el)) return 'accepted:' + sel;
        } catch(e) {}
    }
 
    // 2. Try matching button/a text (accept phrases first)
    for (const texts of [ACCEPT_TEXTS, CLOSE_TEXTS]) {
        for (const el of document.querySelectorAll('button, a, [role="button"]')) {
            const t = (el.innerText || el.textContent || '').trim().toLowerCase();
            if (texts.includes(t)) {
                if (tryClick(el)) return 'text:' + t;
            }
        }
    }
 
    // 3. Try close selectors
    for (const sel of CLOSE_SELECTORS) {
        try {
            const el = document.querySelector(sel);
            if (tryClick(el)) return 'closed:' + sel;
        } catch(e) {}
    }
 
    // 4. aria-label close buttons
    for (const el of document.querySelectorAll('[aria-label]')) {
        const label = (el.getAttribute('aria-label') || '').toLowerCase();
        if (label.includes('close') || label.includes('dismiss') || label.includes('accept')) {
            if (tryClick(el)) return 'aria:' + label;
        }
    }
 
    return null;
    """
    try:
        result = driver.execute_script(js)
        if result:
            print(f"  → Cookie popup dismissed ({result})")
            time.sleep(0.3)
    except Exception:
        pass  # silently ignore — no popup is fine
 
 
def _text_from_selenium(url: str) -> str | None:
    """
    Renders the page in Chrome, strips noise, returns clean plain text.
    Used for any site not covered by an ATS API above.
    """
    print(f"  → Selenium render")
    try:
        driver = get_driver()
        driver.get(url)
        WebDriverWait(driver, 15).until(
            EC.presence_of_element_located((By.TAG_NAME, "body"))
        )
        time.sleep(2)
 
        if "403" in driver.title.lower() or "access denied" in driver.page_source.lower():
            print("  Blocked:", url)
            return None
 
        # Dismiss any cookie consent popup before reading the page
        _dismiss_cookie_popup(driver)
 
        return _soup_to_text(driver.page_source)
 
    except Exception as e:
        print(f"  Selenium failed: {e}")
        return None
 


 
SYSTEM_PROMPT = """\
You are a job posting parser.
The user will give you raw text from a job listing page.
Extract exactly these four fields and return ONLY a valid JSON object — no explanation, no markdown fences.
 
{
  "title":        "<job title as a short string>",
  "location":     "<city or country, or null if not found>",
  "description":  "<2-4 sentence summary of what the role involves. Use only plain text, no quotes inside the value.>",
  "requirements": "<key requirements as a newline-separated list. Use only plain text, no quotes inside the value.>"
}
 
Rules:
- String values must NOT contain double-quote characters. Replace any internal quotes with single quotes.
- If a field is missing, set its value to null (not "null", the JSON null).
- Do not wrap in markdown. Return raw JSON only.
"""
 
def _repair_and_parse(raw: str) -> dict | None:
    """
    Try multiple strategies to parse JSON that the LLM may have
    returned with minor formatting errors.
    """
    # Strategy 1: direct parse
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
 
    # Strategy 2: json-repair library (handles trailing commas, unescaped chars, etc.)
    try:
        from json_repair import repair_json
        return json.loads(repair_json(raw))
    except Exception:
        pass
 
    # Strategy 3: regex extraction — pull each field individually as last resort
    result = {}
    for field in ("title", "location", "description", "requirements"):
        # Match  "field": "value"  or  "field": null
        m = re.search(
            rf'"{field}"\s*:\s*(?:"((?:[^"\\]|\\.)*)"|null)',
            raw,
            re.DOTALL
        )
        if m:
            result[field] = m.group(1)   # None if it matched null
    return result if result else None
 
 
def extract_with_llm(page_text: str) -> tuple[str, str, str, str]:
    """
    Send page_text to Groq and return (title, location, description, requirements).
    Falls back to (None, None, None, None) on any error.
    """
    try:
        response = groq_client.chat.completions.create(
            model=GROQ_MODEL,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user",   "content": page_text},
            ],
            temperature=0,
            max_tokens=600,
        )
        raw = response.choices[0].message.content.strip()
 
        # Strip accidental markdown fences
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$",          "", raw)
 
        data = _repair_and_parse(raw)
        if not data:
            print(f"  Could not parse LLM response:\n  {raw[:200]}")
            return None, None, None, None
 
        return (
            data.get("title"),
            data.get("location"),
            data.get("description"),
            data.get("requirements"),
        )
 
    except Exception as e:
        print(f"  Groq call failed: {e}")
        return None, None, None, None
 
 

 
def _smart_trim(text: str, max_chars: int = 4000) -> str:
    
    if len(text) <= max_chars:
        return text
 
    # Markers that typically appear just before the real job content starts
    content_markers = [
        "job description", "about the role", "about this role",
        "what you'll do", "what you will do", "responsibilities",
        "the role", "position overview", "role overview",
        "about the job", "about the position", "role description",
        "we are looking for", "we're looking for", "overview",
    ]
 
    lower = text.lower()
    earliest = len(text)
    for marker in content_markers:
        idx = lower.find(marker)
        if 0 < idx < earliest:
            earliest = idx
 
    # If we found a content marker, start from a bit before it
    if earliest < len(text):
        start = max(0, earliest - 200)
        chunk = text[start: start + max_chars]
        return chunk
 
    # Fallback: just take the first max_chars
    return text[:max_chars]
 
 
def extract_job_info(url: str) -> tuple[str, str, str, str]:
    page_text = _text_from_selenium(url)
    if not page_text:
        print("  Could not retrieve page text.")
        return None, None, None, None
 
    trimmed = _smart_trim(page_text)
    print(f"  → Sending {len(trimmed)} chars to Groq (page was {len(page_text)})...")
    return extract_with_llm(trimmed)
 
 
 
found_links: set[str] = set()
 
 

async def main():
    async with telegram_client:
        async for message in telegram_client.iter_messages(TELEGRAM_GROUP, limit=MESSAGE_LIMIT):
            msg_text = message.text or ""
 
            if any(kw.lower() in msg_text.lower() for kw in IGNORE_KEYWORDS):
                print(f"Ignored message {message.id}")
                continue
 
            links = re.findall(r"https?://\S+", msg_text)
 
            for link in links:
                link = link.rstrip(").,")
                link = re.sub(r"(\?|&)utm_[^&]+", "", link)   # strip tracking params
 
                if link in found_links:
                    continue
                found_links.add(link)
 
              
                title, location, description, requirements = extract_job_info(link)
 
                print(f"  title:    {title}")
                print(f"  location: {location}")
                print(f"  desc:     {(description or '')[:100]}")
                print(f"  req:      {(requirements or '')[:100]}")
 
                # ── Save message ──
                cur.execute("""
                    INSERT INTO messages (message_id, date, text, link)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (message_id) DO NOTHING
                """, (message.id, message.date, msg_text, link))
 
                # ── Save job — update if we already have a row with null data ──
                cur.execute("""
                    INSERT INTO jobs
                        (telegram_message_id, url, title, location, description, requirements)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (url) DO UPDATE SET
                        title        = COALESCE(EXCLUDED.title,        jobs.title),
                        location     = COALESCE(EXCLUDED.location,     jobs.location),
                        description  = COALESCE(EXCLUDED.description,  jobs.description),
                        requirements = COALESCE(EXCLUDED.requirements, jobs.requirements)
                """, (message.id, link, title, location, description, requirements))
 
                conn.commit()
                print(f"Saved: {title}")
 

asyncio.run(main())
 
cur.close()
conn.close()
if _driver:
    _driver.quit()