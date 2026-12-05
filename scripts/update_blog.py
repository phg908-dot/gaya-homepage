#!/usr/bin/env python3
"""네이버 블로그 RSS를 public/data/blog.json 으로 누적 저장한다.

표준 라이브러리만 사용한다. 글을 가져오지 못하면 기존 파일을 그대로 둔다.
RSS는 최근 글 약 50개만 주므로, 링크(글 주소)를 기준으로 기존 목록과 합친다.
새 글은 추가하고, 이미 있는 글은 RSS 내용으로 갱신하고, RSS에서 빠진 옛 글은 그대로 둔다.
내용이 같으면 파일을 다시 쓰지 않아, 반복 실행해도 빈 커밋이 생기지 않는다.
발행 전 예약 글은 넣지 않는다. 대표 사진이 있으면 그 주소만 저장한다.
부동산과 관계없는 카테고리는 site.json 의 blog.excludeCategories 에 적어 두고 뺀다.
제목·요약에 전화번호나 지번(번지)처럼 보이는 글자가 있으면 그 글(요약)은 저장하지 않는다.
"""
from __future__ import annotations

import html
import json
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "public" / "data" / "site.json"
OUT = ROOT / "public" / "data" / "blog.json"
DEFAULT_RSS = "https://rss.blog.naver.com/gayayangpyeong.xml"
DEFAULT_BLOG = "https://blog.naver.com/gayayangpyeong"
UA = "Mozilla/5.0 (compatible; GayaHomepage/1.0; +https://phg908-dot.github.io/gaya-homepage/)"
MAX_POSTS = 1000  # 안전 상한. 이 수를 넘으면 가장 오래된 글부터 뺀다
LINK_RE = re.compile(r"https?://blog\.naver\.com/([^/?#\s]+)/(\d+)")
IMG_RE = re.compile(r"""<img\b[^>]*?\bsrc\s*=\s*(['"])(.*?)\1""", re.I | re.S)
PSTATIC_RE = re.compile(r"^https://(?:[a-z0-9-]+\.)*pstatic\.net/", re.I)
OFFICE_TEL = "010-3406-0071"
PHONE_RE = re.compile(r"(?<!\d)0\d{1,2}[-.\s]?\d{3,4}[-.\s]?\d{4}(?!\d)")
# 지번: '123번지', '리·동 123-4'. 평수·㎡·금액은 걸리지 않게 '숫자-숫자' 또는 '번지'만 본다
LOT_RE = re.compile(r"\d{1,4}\s*번지|[가-힣]{1,6}(?:리|동|읍|면)\s*(?:산\s*)?\d{1,4}-\d{1,3}(?![\d-])|(?<!\d)\d{1,4}-\d{1,3}\s*번지?")


def note(msg: str) -> None:
    print(msg, file=sys.stderr)


def fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/rss+xml, application/xml, text/xml"})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            if r.status != 200:
                raise RuntimeError(f"블로그 RSS 응답 {r.status}")
            return r.read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"블로그 RSS 응답 {e.code}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise RuntimeError(f"블로그 RSS를 읽지 못했습니다: {e}") from e


def clean_link(url: str) -> str:
    m = LINK_RE.search(html.unescape(url or ""))
    if m:
        return f"https://blog.naver.com/{m.group(1)}/{m.group(2)}"
    return (url or "").split("?")[0].strip()


def summary_text(raw: str) -> str:
    text = re.sub(r"<[^>]+>", " ", raw or "")
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > 140:
        text = text[:140].rstrip() + "…"
    return text


def parse_pub(raw: str):
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        return parsedate_to_datetime(raw)
    except (TypeError, ValueError, OverflowError):
        return None


def published_iso(raw: str) -> str:
    dt = parse_pub(raw)
    if dt is not None:
        # 한국 시각의 날짜를 그대로 쓴다. UTC로 바꾸면 아침 글이 전날로 보인다.
        return dt.date().isoformat()
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", raw or "")
    return m.group(0) if m else ""


def already_public(raw: str) -> bool:
    """예약 글은 발행 시각이 지난 뒤에만 싣는다. 시각을 모르면 빼지 않는다."""
    dt = parse_pub(raw)
    if dt is None:
        return True
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt <= datetime.now(timezone.utc)


def pub_timestamp(raw: str) -> float:
    dt = parse_pub(raw)
    if dt is None:
        return 0.0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    try:
        return dt.timestamp()
    except (OverflowError, OSError, ValueError):
        return 0.0


def safe_image(url: str) -> str:
    """네이버 글 사진만 허용한다. 작은 썸네일(type=s1~s3)은 카드에서 잘 보이도록 키운다."""
    url = html.unescape(str(url or "")).strip()
    if url.startswith("//"):
        url = "https:" + url
    if not PSTATIC_RE.match(url) or re.search(r"[\s\"'<>]", url):
        return ""
    return re.sub(r"([?&]type=)s[123](?=&|$)", r"\1w2", url)


def first_image(raw: str) -> str:
    for match in IMG_RE.finditer(raw or ""):
        src = safe_image(match.group(2))
        if src:
            return src
    return ""


def norm_category(raw: str) -> str:
    """네이버 카테고리 이름의 줄바꿈 없는 공백(nbsp)·겹친 공백을 한 칸 공백으로."""
    return re.sub(r"\s+", " ", raw or "").strip()


def exclude_set(site: dict) -> frozenset:
    """site.json 의 blog.excludeCategories 에 적힌 카테고리(제외 대상)."""
    blog = site.get("blog") if isinstance(site.get("blog"), dict) else {}
    raw = blog.get("excludeCategories")
    return frozenset(norm_category(str(c)) for c in raw) if isinstance(raw, list) else frozenset()


def has_private(text: str) -> bool:
    """전화번호(사무소 번호 제외)나 지번처럼 보이면 True."""
    text = (text or "").replace(OFFICE_TEL, "")
    return bool(PHONE_RE.search(text) or LOT_RE.search(text))


def allowed(post: dict, exclude=frozenset()) -> bool:
    """저장해도 되는 글인지: 제외 카테고리가 아니고, 제목에 개인정보·지번이 없을 것."""
    if norm_category(post.get("category", "")) in exclude:
        return False
    return not has_private(post.get("title", ""))


def sort_key(post: dict):
    m = LINK_RE.search(post.get("link", ""))
    return (post.get("published") or "", int(m.group(2)) if m else 0)


def merge_posts(old: list, new: list, exclude=frozenset()) -> list:
    """링크 기준으로 합친다. 새 글 추가, 있는 글은 new 값으로 갱신(new에 없는 값은 old 유지),
    RSS에서 빠진 옛 글은 유지. 제외 카테고리는 기존 글에서도 뺀다. 최신순."""
    by_link: dict[str, dict] = {}
    for post in list(old) + list(new):
        if not isinstance(post, dict):
            continue
        link = clean_link(post.get("link") or "")
        if not link or not post.get("title"):
            continue
        merged = dict(by_link.get(link, {}))
        merged.update({k: v for k, v in post.items() if v not in (None, "")})
        merged["link"] = link
        by_link[link] = merged
    posts = []
    for post in by_link.values():
        post["category"] = norm_category(post.get("category", ""))
        if not allowed(post, exclude):
            continue
        if has_private(post.get("summary", "")):
            post.pop("summary", None)
        posts.append(post)
    posts.sort(key=sort_key, reverse=True)
    return posts[:MAX_POSTS]


def parse_rss(body: bytes, exclude=frozenset()) -> list[dict]:
    root = ET.fromstring(body)
    posts = []
    seen = set()
    for item in root.iter("item"):
        title = "".join(item.findtext("title") or "").strip()
        link = clean_link(item.findtext("guid") or item.findtext("link") or "")
        pub_raw = item.findtext("pubDate") or ""
        if not title or not link or link in seen or not already_public(pub_raw):
            continue
        seen.add(link)
        description = item.findtext("description") or ""
        post = {
            "title": title,
            "link": link,
            "published": published_iso(pub_raw),
            "category": norm_category(item.findtext("category") or ""),
            "summary": summary_text(description),
            "_ts": pub_timestamp(pub_raw),
        }
        image = first_image(description)
        if image:
            post["image"] = image
        if not allowed(post, exclude):
            continue
        posts.append(post)
    posts.sort(key=lambda p: p.get("_ts") or 0, reverse=True)
    for post in posts:
        post.pop("_ts", None)
    return posts


def load_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def same_posts(a: list, b: list) -> bool:
    def key(p):
        return (p.get("link"), p.get("title"), p.get("summary"), p.get("published"), p.get("category"), p.get("image") or "")
    return [key(p) for p in a] == [key(p) for p in b]


def main() -> int:
    site = load_json(SITE)
    blog = site.get("blog") if isinstance(site.get("blog"), dict) else {}
    rss = str(blog.get("rss") or DEFAULT_RSS).strip()
    blog_url = str(blog.get("url") or DEFAULT_BLOG).strip()
    exclude = exclude_set(site)
    fresh = parse_rss(fetch(rss), exclude)
    if not fresh:
        note("블로그 RSS에 글이 없습니다. 기존 목록을 유지합니다.")
        return 1
    old = load_json(OUT)
    posts = merge_posts(old.get("posts") or [], fresh, exclude)
    if same_posts(old.get("posts") or [], posts) and old.get("blogUrl") == blog_url:
        print(f"변경 없음 ({len(posts)}개)")
        return 0
    out = {
        "blogUrl": blog_url,
        "updated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "posts": posts,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"블로그 글 {len(posts)}개를 저장했습니다")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        note(f"블로그 수집 실패: {exc}")
        sys.exit(1)
