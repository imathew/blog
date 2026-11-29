#!/usr/bin/env python3
"""Automated verification tests for the built Hugo static site."""

from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import sys
import unittest
from urllib.parse import unquote, urlparse
import xml.etree.ElementTree as ET


SITE_ROOT = Path(__file__).resolve().parent.parent
BUILD_DIR = Path(os.environ.get("HUGO_OUTPUT_DIR", SITE_ROOT / "public")).resolve()
SITE_DOMAIN = "www.mathewinkson.com"
ALLOWED_EXTERNAL_SCRIPT_HOSTS = {"analytics.umami.is"}
REQUIRED_FILES = [
    "index.html",
    "404.html",
    "robots.txt",
    "sitemap.xml",
    "index.xml",
    "site.webmanifest",
]


class PageHTMLParser(HTMLParser):
    """Collect structural metadata, IDs, links, assets, and scripts from an HTML page."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.has_html = False
        self.has_head = False
        self.has_body = False
        self.has_main = False
        self.title_parts: list[str] = []
        self._in_title = False
        self.ids: set[str] = set()
        self.links: list[tuple[str, str]] = []  # (attr, url)
        self.json_ld_blocks: list[str] = []
        self.scripts: list[dict[str, str]] = []
        self._current_script_attrs: dict[str, str] | None = None
        self._current_script_body: list[str] = []
        self._code_depth = 0
        self.text_outside_code: list[str] = []
        self.has_skip_link = False
        self.navs_missing_label: int = 0
        self.imgs_missing_alt: int = 0
        self.aria_hidden_links: int = 0
        self.unnamed_links: list[str] = []
        self._a_stack: list[dict[str, object]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        tag_lower = tag.lower()

        if tag_lower == "html":
            self.has_html = True
        elif tag_lower == "head":
            self.has_head = True
        elif tag_lower == "body":
            self.has_body = True
        elif tag_lower == "main":
            self.has_main = True
        elif tag_lower == "title":
            self._in_title = True
        elif tag_lower in {"code", "pre"}:
            self._code_depth += 1
        elif tag_lower == "nav":
            if not (attr_map.get("aria-label") or attr_map.get("aria-labelledby")):
                self.navs_missing_label += 1
        elif tag_lower == "img":
            if "alt" not in attr_map:
                self.imgs_missing_alt += 1
            if self._a_stack and attr_map.get("alt", "").strip():
                self._a_stack[-1]["has_img_alt"] = True
        elif tag_lower == "a":
            if attr_map.get("href") == "#main-content":
                self.has_skip_link = True
            if attr_map.get("aria-hidden", "").lower() == "true":
                self.aria_hidden_links += 1
            self._a_stack.append(
                {
                    "href": attr_map.get("href", ""),
                    "label": attr_map.get("aria-label", "").strip() or attr_map.get("title", "").strip(),
                    "text": [],
                    "has_img_alt": False,
                }
            )

        if "id" in attr_map and attr_map["id"]:
            self.ids.add(attr_map["id"])

        for attr_name in ("href", "src"):
            if attr_name in attr_map and attr_map[attr_name]:
                self.links.append((f"{tag_lower}[{attr_name}]", attr_map[attr_name]))

        if "srcset" in attr_map and attr_map["srcset"]:
            for entry in attr_map["srcset"].split(","):
                parts = entry.strip().split()
                if parts:
                    self.links.append((f"{tag_lower}[srcset]", parts[0]))

        if tag_lower == "script":
            self._current_script_attrs = attr_map
            self._current_script_body = []

    def handle_endtag(self, tag: str) -> None:
        tag_lower = tag.lower()
        if tag_lower == "title":
            self._in_title = False
        elif tag_lower == "a" and self._a_stack:
            a_info = self._a_stack.pop()
            text = "".join(a_info["text"]).strip()  # type: ignore[arg-type]
            if a_info["href"] and not (text or a_info["label"] or a_info["has_img_alt"]):
                self.unnamed_links.append(str(a_info["href"]))
        elif tag_lower in {"code", "pre"} and self._code_depth > 0:
            self._code_depth -= 1
        elif tag_lower == "script" and self._current_script_attrs is not None:
            body = "".join(self._current_script_body).strip()
            script_type = self._current_script_attrs.get("type", "").lower()
            if script_type == "application/ld+json":
                self.json_ld_blocks.append(body)
            else:
                self.scripts.append(
                    {
                        "src": self._current_script_attrs.get("src", ""),
                        "type": script_type,
                        "inline": body,
                    }
                )
            self._current_script_attrs = None
            self._current_script_body = []

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)
        if self._a_stack:
            self._a_stack[-1]["text"].append(data)  # type: ignore[union-attr]
        if self._current_script_attrs is not None:
            self._current_script_body.append(data)
        elif self._code_depth == 0:
            self.text_outside_code.append(data)


def resolve_local_path(raw_url: str, source_html: Path) -> tuple[Path | None, str]:
    """Resolve an internal URL to a file path under BUILD_DIR and return (path, fragment)."""
    parsed = urlparse(raw_url)
    path_str = unquote(parsed.path)

    if parsed.scheme in {"http", "https"}:
        if parsed.netloc.lower() != SITE_DOMAIN:
            return None, ""
    elif parsed.scheme:
        return None, ""
    elif raw_url.startswith("//"):
        return None, ""

    if not path_str:
        return source_html, unquote(parsed.fragment)

    if path_str.startswith("/"):
        rel = path_str.lstrip("/")
        candidate = BUILD_DIR / rel
    else:
        candidate = (source_html.parent / path_str).resolve()

    if candidate.is_file():
        return candidate, unquote(parsed.fragment)
    if candidate.is_dir():
        index_file = candidate / "index.html"
        if index_file.is_file():
            return index_file, unquote(parsed.fragment)
    # Handle extensionless URLs that map to .html or /index.html
    html_candidate = candidate.with_suffix(".html")
    if html_candidate.is_file():
        return html_candidate, unquote(parsed.fragment)
    index_candidate = candidate / "index.html"
    if index_candidate.is_file():
        return index_candidate, unquote(parsed.fragment)

    return candidate, unquote(parsed.fragment)


class SiteTests(unittest.TestCase):
    """Validate built Hugo output, links, feeds, structured data, and Azure config."""

    parsed_pages: dict[Path, PageHTMLParser] = {}
    html_files: list[Path] = []

    @classmethod
    def setUpClass(cls) -> None:
        if not BUILD_DIR.is_dir():
            raise RuntimeError(f"Build output directory does not exist: {BUILD_DIR}")
        cls.html_files = sorted(BUILD_DIR.rglob("*.html"))
        for html_file in cls.html_files:
            parser = PageHTMLParser()
            parser.feed(html_file.read_text(encoding="utf-8"))
            parser.close()
            cls.parsed_pages[html_file] = parser

    def test_required_files_exist_and_non_empty(self) -> None:
        for rel_path in REQUIRED_FILES:
            target = BUILD_DIR / rel_path
            with self.subTest(file=rel_path):
                self.assertTrue(target.is_file(), f"Missing required file: {rel_path}")
                self.assertGreater(target.stat().st_size, 0, f"Empty required file: {rel_path}")

    def test_html_structure_and_no_template_artifacts(self) -> None:
        self.assertGreater(len(self.html_files), 10, "Expected built site to contain HTML pages")
        for html_file, parser in self.parsed_pages.items():
            rel = html_file.relative_to(BUILD_DIR)
            raw = html_file.read_text(encoding="utf-8")
            with self.subTest(page=str(rel)):
                is_redirect = 'http-equiv="refresh"' in raw.lower()
                self.assertTrue(parser.has_html, "Missing <html> tag")
                self.assertTrue(parser.has_head, "Missing <head> tag")
                if not is_redirect:
                    self.assertTrue(parser.has_body, "Missing <body> tag")
                if rel.name != "404.html" and not is_redirect:
                    self.assertTrue(parser.has_main, "Missing <main> tag")
                if rel.name == "404.html":
                    self.assertIn("noindex", raw.lower(), "404.html must include noindex robots meta")
                title = "".join(parser.title_parts).strip()
                self.assertTrue(title, "Missing or empty <title>")
                self.assertNotIn("ZgotmplZ", raw, "Found Go template sanitization error ZgotmplZ")
                outside_code = "".join(parser.text_outside_code)
                self.assertIsNone(
                    re.search(r"\{\{[^}]*\}\}", outside_code),
                    "Found unrendered template delimiters outside code blocks",
                )

    def test_accessibility_landmarks_and_links(self) -> None:
        for html_file, parser in self.parsed_pages.items():
            rel = html_file.relative_to(BUILD_DIR)
            raw = html_file.read_text(encoding="utf-8")
            if 'http-equiv="refresh"' in raw.lower():
                continue
            with self.subTest(page=str(rel)):
                self.assertTrue(parser.has_skip_link, "Missing skip-to-content link (#main-content)")
                self.assertIn("main-content", parser.ids, "Missing #main-content target")
                self.assertEqual(0, parser.navs_missing_label, "Found <nav> missing aria-label/aria-labelledby")
                self.assertEqual(0, parser.imgs_missing_alt, "Found <img> missing alt attribute")
                self.assertEqual(0, parser.aria_hidden_links, "Found focusable <a> with aria-hidden='true'")
                self.assertEqual([], parser.unnamed_links, f"Found <a> missing accessible name: {parser.unnamed_links}")

    def test_json_ld_valid(self) -> None:
        found_json_ld = 0
        for html_file, parser in self.parsed_pages.items():
            rel = html_file.relative_to(BUILD_DIR)
            for idx, block in enumerate(parser.json_ld_blocks):
                found_json_ld += 1
                with self.subTest(page=str(rel), block=idx):
                    data = json.loads(block)
                    self.assertIn("@context", data)
                    self.assertIn("@type", data)
        self.assertGreater(found_json_ld, 0, "Expected JSON-LD structured data blocks")

    def test_minimal_javascript_policy(self) -> None:
        for html_file, parser in self.parsed_pages.items():
            rel = html_file.relative_to(BUILD_DIR)
            for script in parser.scripts:
                src = script["src"]
                with self.subTest(page=str(rel), src=src or "<inline>"):
                    self.assertTrue(src, f"Unexpected inline <script> found on {rel}")
                    parsed = urlparse(src)
                    if parsed.scheme in {"http", "https"} or src.startswith("//"):
                        self.assertIn(
                            parsed.netloc.lower(),
                            ALLOWED_EXTERNAL_SCRIPT_HOSTS,
                            f"Disallowed external script host: {src}",
                        )

    def test_internal_links_assets_and_anchors(self) -> None:
        broken: list[str] = []
        for html_file, parser in self.parsed_pages.items():
            rel = html_file.relative_to(BUILD_DIR)
            for source_attr, raw_url in parser.links:
                if raw_url.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
                    if raw_url.startswith("#") and len(raw_url) > 1:
                        frag = unquote(raw_url[1:])
                        if frag not in parser.ids:
                            broken.append(f"{rel} ({source_attr}): missing local anchor #{frag}")
                    continue

                target_path, fragment = resolve_local_path(raw_url, html_file)
                if target_path is None:
                    continue

                if not target_path.is_file():
                    broken.append(
                        f"{rel} ({source_attr}): {raw_url} -> missing {target_path.relative_to(BUILD_DIR) if target_path.is_relative_to(BUILD_DIR) else target_path}"
                    )
                    continue

                if fragment and target_path in self.parsed_pages:
                    if fragment not in self.parsed_pages[target_path].ids:
                        broken.append(
                            f"{rel} ({source_attr}): {raw_url} -> missing anchor #{fragment} in {target_path.relative_to(BUILD_DIR)}"
                        )

        self.assertEqual([], broken, "Broken internal links/assets/anchors:\n" + "\n".join(broken))

    def test_xml_feeds_and_sitemap(self) -> None:
        xml_files = sorted(BUILD_DIR.rglob("*.xml"))
        self.assertIn(BUILD_DIR / "sitemap.xml", xml_files)
        for xml_file in xml_files:
            rel = xml_file.relative_to(BUILD_DIR)
            with self.subTest(xml=str(rel)):
                tree = ET.parse(xml_file)
                root = tree.getroot()
                if xml_file.name == "sitemap.xml":
                    locs = [el.text.strip() for el in root.iter() if el.tag.endswith("loc") and el.text]
                    self.assertGreater(len(locs), 10, "Sitemap has unexpectedly few URLs")
                    self.assertFalse(any(loc.endswith("/404.html") for loc in locs), "Sitemap must exclude 404.html")
                    for loc in locs:
                        target_path, _ = resolve_local_path(loc, xml_file)
                        self.assertIsNotNone(target_path, f"Unexpected non-site URL in sitemap: {loc}")
                        assert target_path is not None
                        self.assertTrue(target_path.is_file(), f"Sitemap URL missing from build: {loc}")
                else:
                    channel = root.find("channel")
                    self.assertIsNotNone(channel, f"RSS feed {rel} missing <channel>")
                    assert channel is not None
                    title_el = channel.find("title")
                    self.assertIsNotNone(title_el)
                    assert title_el is not None and title_el.text is not None
                    self.assertNotIn("About me on", title_el.text)
                    items = [el for el in root.iter() if el.tag == "item"]
                    self.assertGreater(len(items), 0, f"RSS feed {rel} contains no <item> entries")
                    for item in items:
                        link_el = item.find("link")
                        desc_el = item.find("description")
                        if link_el is not None and link_el.text:
                            self.assertFalse(link_el.text.endswith("/404.html"), "RSS must exclude 404.html")
                            self.assertFalse(link_el.text.endswith("/license/"), "RSS must exclude non-post pages")
                        if desc_el is not None and desc_el.text:
                            self.assertNotIn('class="lazyframe"', desc_el.text)

    def test_static_webapp_config(self) -> None:
        config_path = SITE_ROOT / "staticwebapp.config.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))

        headers = config.get("globalHeaders", {})
        for required_header in ("X-Content-Type-Options", "X-Frame-Options", "Permissions-Policy", "Referrer-Policy"):
            self.assertIn(required_header, headers, f"Missing security header: {required_header}")

        rewrite_404 = config.get("responseOverrides", {}).get("404", {}).get("rewrite")
        self.assertTrue(rewrite_404, "Missing 404 rewrite in staticwebapp.config.json")
        target_404, _ = resolve_local_path(rewrite_404, BUILD_DIR / "index.html")
        self.assertIsNotNone(target_404)
        assert target_404 is not None
        self.assertTrue(target_404.is_file(), f"404 rewrite target missing: {rewrite_404}")

        for route in config.get("routes", []):
            redirect = route.get("redirect")
            if redirect and redirect.startswith("/"):
                target, _ = resolve_local_path(redirect, BUILD_DIR / "index.html")
                self.assertIsNotNone(target)
                assert target is not None
                self.assertTrue(target.is_file(), f"Redirect target missing in build: {redirect}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
