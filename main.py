import os
import requests
import time
from bs4 import BeautifulSoup
from urllib.parse import urljoin, urlparse, urlunparse
from collections import deque
from datetime import datetime
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
import pandas as pd


MAX_DEPTH = 3
MAX_PAGES = 200
REQUEST_TIMEOUT = 10
DELAY_BETWEEN_REQUESTS = 1.0
USER_AGENT = "Mozilla/5.0 (compatible; DeepLinkScraper/1.1)"
ALLOW_SUBDOMAINS = True
STRIP_QUERY = True
OUTPUT_DIR = "output"
OUTPUT_FILE = "books2.xlsx"


def is_valid_link(link: str) -> bool:
    """Filter unwanted link types"""
    if not link:
        return False
    return not link.startswith(("#", "mailto:", "tel:", "javascript:"))


def normalize_url(base_url: str, link: str) -> str:
    """Convert relative URL to absolute and normalize/clean components"""
    absolute = urljoin(base_url, link)
    parsed = urlparse(absolute)

    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    path = parsed.path or "/"

    if scheme == "http" and netloc.endswith(":80"):
        netloc = netloc[:-3]
    if scheme == "https" and netloc.endswith(":443"):
        netloc = netloc[:-4]

    query = "" if STRIP_QUERY else parsed.query

    normalized = parsed._replace(
        scheme=scheme,
        netloc=netloc,
        path=path,
        query=query,
        fragment=""
    )
    return urlunparse(normalized)


def build_session() -> requests.Session:
    retry = Retry(
        total=3,
        connect=3,
        read=3,
        backoff_factor=0.5,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET",),
        raise_on_status=False,
    )

    adapter = HTTPAdapter(max_retries=retry)
    session = requests.Session()
    session.headers.update({
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml",
    })
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


SESSION = build_session()


def fetch_html(url: str) -> str | None:
    """Fetch page HTML safely"""
    try:
        response = SESSION.get(url, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()

        content_type = response.headers.get("Content-Type", "")
        if "text/html" not in content_type:
            return None

        return response.text
    except requests.RequestException as exc:
        print(f"[WARN] Failed to fetch {url} → {exc}")
        return None


def parse_rating(tag: BeautifulSoup) -> str:
    rating_tag = tag.find("p", class_="star-rating")
    if not rating_tag:
        return ""
    classes = rating_tag.get("class", [])
    for cls in classes:
        if cls != "star-rating":
            return cls
    return ""


def parse_book_list_page(html: str, page_url: str) -> tuple[list[dict], str | None]:
    soup = BeautifulSoup(html, "html.parser")
    items = []

    for article in soup.select("article.product_pod"):
        title_tag = article.select_one("h3 a")
        price_tag = article.select_one("p.price_color")
        availability_tag = article.select_one("p.instock.availability")
        image_tag = article.select_one("div.image_container img")

        if not title_tag:
            continue

        product_url = urljoin(page_url, title_tag.get("href", ""))
        image_url = ""
        if image_tag and image_tag.get("src"):
            image_url = urljoin(page_url, image_tag.get("src"))

        item = {
            "title": title_tag.get("title") or title_tag.get_text(strip=True),
            "price": price_tag.get_text(strip=True) if price_tag else "",
            "availability": availability_tag.get_text(strip=True) if availability_tag else "",
            "rating": parse_rating(article),
            "product_url": product_url,
            "image_url": image_url,
            "source_page": page_url,
        }
        items.append(item)

    next_link = soup.select_one("ul.pager li.next a")
    next_url = urljoin(page_url, next_link.get("href")) if next_link else None
    return items, next_url


def scrape_books(seed_url: str, max_pages: int = 50) -> list[dict]:
    page_url = seed_url
    all_items: list[dict] = []
    pages_visited = 0

    while page_url and pages_visited < max_pages:
        html = fetch_html(page_url)
        if not html:
            break

        items, next_url = parse_book_list_page(html, page_url)
        all_items.extend(items)
        pages_visited += 1

        page_url = next_url
        time.sleep(DELAY_BETWEEN_REQUESTS)

    return all_items


def save_to_excel(items: list[dict], output_dir: str, output_file: str) -> str:
    os.makedirs(output_dir, exist_ok=True)
    output_path = os.path.join(output_dir, output_file)
    df = pd.DataFrame(items)
    df.to_excel(output_path, index=False)
    return output_path


def scrape_links(seed_url: str, max_depth: int = 3) -> dict:
    """Main crawler logic (BFS, depth-aware)"""

    base_domain = urlparse(seed_url).netloc.lower()

    visited = set()
    queue = deque([(seed_url, 0)])
    queued = {seed_url}

    internal_links = set()
    external_links = set()

    while queue:
        current_url, depth = queue.popleft()

        if depth > max_depth:
            continue
        if len(visited) >= MAX_PAGES:
            break
        if current_url in visited:
            continue

        visited.add(current_url)

        html = fetch_html(current_url)
        if not html:
            continue

        soup = BeautifulSoup(html, "html.parser")

        for tag in soup.find_all("a", href=True):
            raw_link = tag["href"].strip()

            if not is_valid_link(raw_link):
                continue

            clean_url = normalize_url(current_url, raw_link)
            parsed = urlparse(clean_url)

            if parsed.scheme not in {"http", "https"}:
                continue

            is_internal = parsed.netloc == base_domain
            if ALLOW_SUBDOMAINS and parsed.netloc.endswith(f".{base_domain}"):
                is_internal = True

            if is_internal:
                internal_links.add(clean_url)

                if clean_url not in visited and clean_url not in queued:
                    queue.append((clean_url, depth + 1))
                    queued.add(clean_url)
            else:
                external_links.add(clean_url)

        time.sleep(DELAY_BETWEEN_REQUESTS)

    return {
        "source_url": seed_url,
        "crawl_metadata": {
            "max_depth": max_depth,
            "total_pages_visited": len(visited),
            "max_pages": MAX_PAGES,
            "timestamp": datetime.utcnow().isoformat() + "Z"
        },
        "links": {
            "internal": sorted(internal_links),
            "external": sorted(external_links)
        }
    }


if __name__ == "__main__":
    SEED_URL = "https://books.toscrape.com/"

    items = scrape_books(
        seed_url=SEED_URL,
        max_pages=MAX_PAGES
    )

    output_path = save_to_excel(items, OUTPUT_DIR, OUTPUT_FILE)

    print("\n✅ SCRAPE COMPLETED")
    print("Source URL:", SEED_URL)
    print("Pages Visited:", min(MAX_PAGES, max(1, len({i["source_page"] for i in items}))))
    print("Items Collected:", len(items))
    print("Excel File:", output_path)


