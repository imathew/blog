#!/usr/bin/env python3
"""On-demand external link checker for the built Hugo site."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from html.parser import HTMLParser
import os
from pathlib import Path
import sys
import urllib.error
import urllib.request
from urllib.parse import urlparse


SITE_ROOT = Path(__file__).resolve().parent.parent
BUILD_DIR = Path(os.environ.get("HUGO_OUTPUT_DIR", SITE_ROOT / "public")).resolve()
SITE_DOMAIN = "www.mathewinkson.com"
USER_AGENT = "Mozilla/5.0 (compatible; BlogLinkChecker/1.0; +https://www.mathewinkson.com/)"
TIMEOUT_SECONDS = 12


class LinkCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.urls: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "a":
            return
        for key, value in attrs:
            if key.lower() == "href" and value:
                self.urls.append(value)


def check_url(url: str) -> tuple[str, int | str]:
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
            return url, resp.status
    except urllib.error.HTTPError as err:
        if err.code in {403, 405, 429}:
            req_get = urllib.request.Request(url, method="GET", headers={"User-Agent": USER_AGENT})
            try:
                with urllib.request.urlopen(req_get, timeout=TIMEOUT_SECONDS) as resp:
                    return url, resp.status
            except urllib.error.HTTPError as get_err:
                return url, get_err.code
            except Exception as exc:  # noqa: BLE001
                return url, str(exc)
        return url, err.code
    except Exception as exc:  # noqa: BLE001
        return url, str(exc)


def main() -> int:
    if not BUILD_DIR.is_dir():
        print(f"Build directory not found: {BUILD_DIR}. Run ./scripts/test.sh or hugo first.", file=sys.stderr)
        return 2

    url_sources: dict[str, set[str]] = {}
    for html_file in sorted(BUILD_DIR.rglob("*.html")):
        collector = LinkCollector()
        collector.feed(html_file.read_text(encoding="utf-8"))
        collector.close()
        rel = str(html_file.relative_to(BUILD_DIR))
        for raw in collector.urls:
            normalized = f"https:{raw}" if raw.startswith("//") else raw
            parsed = urlparse(normalized)
            if parsed.scheme in {"http", "https"} and parsed.netloc.lower() != SITE_DOMAIN:
                url_sources.setdefault(normalized, set()).add(rel)

    print(f"Checking {len(url_sources)} unique external URLs...")
    failures: list[tuple[str, int | str, list[str]]] = []
    with ThreadPoolExecutor(max_workers=12) as pool:
        futures = {pool.submit(check_url, url): url for url in sorted(url_sources)}
        for fut in as_completed(futures):
            url, status = fut.result()
            if not (isinstance(status, int) and 200 <= status < 400):
                failures.append((url, status, sorted(url_sources[url])))

    if failures:
        print(f"\nFound {len(failures)} failing external URLs:")
        for url, status, sources in sorted(failures):
            print(f"  [{status}] {url} (from: {', '.join(sources[:3])})")
        return 1

    print("All external URLs returned 2xx/3xx.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
