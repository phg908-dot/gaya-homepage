#!/usr/bin/env python3
"""네이버 블로그의 지난 글 목록을 public/data/blog.json 에 한 번 채워 넣는다. (정기 실행 아님)

  python3 scripts/seed_blog_archive.py            # 공개 목록(PostTitleListAsync)으로 전체 글을 읽어 저장
  python3 scripts/seed_blog_archive.py --dry-run  # 저장하지 않고 개수만 보여 줌

RSS는 최근 글 약 50개만 주기 때문에, 그 앞의 옛 글은 블로그의 공개 글 목록에서 가져온다.
저장하는 것은 제목·날짜·링크·카테고리뿐이다. (RSS에 있는 글은 요약·사진도 이미 들어 있다.)
부동산과 관계없는 카테고리는 site.json 의 blog.excludeCategories 로 뺀다. 제외 목록을 고친 뒤
이 스크립트를 다시 돌리면 목록이 그에 맞게 다시 채워진다. 이미 있는 글(요약·사진 포함)은 그대로 둔다.
표준 라이브러리만 사용한다.
"""
from __future__ import annotations

import collections
import html
import json
import math
import re
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote_plus

sys.path.insert(0, str(Path(__file__).resolve().parent))
import update_blog as ub  # noqa: E402

LIST_URL = ("https://blog.naver.com/PostTitleListAsync.naver?blogId={blog}&viewdate=&currentPage={page}"
            "&categoryNo=0&parentCategoryNo=&countPerPage={per}")
VIEW_URL = "https://blog.naver.com/PostView.naver?blogId={blog}&logNo={log}&categoryNo={cat}&from=postList"
PER_PAGE = 30
KST = timezone(timedelta(hours=9))
DATE_RE = re.compile(r"(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})")


def note(msg: str) -> None:
    print(msg, file=sys.stderr)


def http_text(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": ub.UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def blog_id_of(url: str) -> str:
    m = re.search(r"blog\.naver\.com/([^/?#\s]+)", url or "")
    return m.group(1) if m else "gayayangpyeong"


def parse_add_date(raw: str, now: datetime | None = None) -> str:
    """'2026. 11. 30.' → 2026-11-30. '21시간 전'·'3일 전'·'어제' 같은 상대 표현은 지금 시각(KST) 기준으로 계산."""
    raw = (raw or "").strip()
    m = DATE_RE.search(raw)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    now = (now or datetime.now(KST)).astimezone(KST)
    m = re.match(r"(\d+)\s*(분|시간|일)\s*전", raw)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        delta = {"분": timedelta(minutes=n), "시간": timedelta(hours=n), "일": timedelta(days=n)}[unit]
        return (now - delta).date().isoformat()
    if raw == "어제":
        return (now - timedelta(days=1)).date().isoformat()
    return ""


def clean_title(raw: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(unquote_plus(raw or ""))).strip()


def parse_list(text: str) -> tuple[int, list[dict]]:
    """PostTitleListAsync 응답 → (전체 글 수, 글 목록). 응답의 pagingHtml 에 \\' 가 섞여 있어 먼저 고친다."""
    data = json.loads(text.replace("\\'", "'"))
    if data.get("resultCode") != "S":
        raise RuntimeError(f"블로그 목록 응답이 이상합니다: {data.get('resultCode')}")
    rows = []
    for p in data.get("postList") or []:
        if str(p.get("openType", "2")) != "2" or str(p.get("isPostNotOpen", "0")) != "0" or str(p.get("isPostBlocked", "0")) != "0":
            continue  # 공개 글만
        log = str(p.get("logNo") or "")
        title = clean_title(p.get("title") or "")
        if not log or not title:
            continue
        rows.append({"logNo": log, "title": title, "categoryNo": str(p.get("categoryNo") or ""), "addDate": str(p.get("addDate") or "")})
    return int(data.get("totalCount") or 0), rows


def fetch_all(blog: str) -> list[dict]:
    total, rows = parse_list(http_text(LIST_URL.format(blog=blog, page=1, per=PER_PAGE)))
    for page in range(2, math.ceil(total / PER_PAGE) + 1):
        time.sleep(0.4)
        rows += parse_list(http_text(LIST_URL.format(blog=blog, page=page, per=PER_PAGE)))[1]
    seen, out = set(), []
    for r in rows:
        if r["logNo"] not in seen:
            seen.add(r["logNo"])
            out.append(r)
    if total and len(out) < total:
        note(f"주의: 전체 {total}편 중 {len(out)}편만 읽었습니다(비공개 글 제외일 수 있음)")
    return out


def category_from_view(page_html: str, cat_no: str) -> str:
    """글 화면에서 그 글의 카테고리 이름을 찾는다. (categoryNo=4 가 40 에 걸리지 않게 뒤 숫자를 막는다)"""
    for m in re.finditer(r"categoryNo=%s(?![0-9])[^>]*>([^<]{1,40})<" % re.escape(cat_no), page_html):
        name = ub.norm_category(html.unescape(m.group(1)))
        if name and name != "전체글 보기":
            return name
    return ""


def category_names(blog: str, rows: list[dict], rss: str) -> dict[str, str]:
    """categoryNo → 이름. RSS(글 주소 대조)에서 먼저 찾고, 못 찾은 번호만 글 화면에서 읽는다."""
    names: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    try:
        for post in ub.parse_rss(ub.fetch(rss)):
            log = post["link"].rsplit("/", 1)[-1]
            for r in rows:
                if r["logNo"] == log and post.get("category"):
                    names[r["categoryNo"]][post["category"]] += 1
    except Exception as exc:  # RSS를 못 읽어도 글 화면으로 알아낸다
        note(f"RSS에서 카테고리 이름을 읽지 못했습니다: {exc}")
    out = {no: c.most_common(1)[0][0] for no, c in names.items()}
    for r in rows:
        no = r["categoryNo"]
        if no in out:
            continue
        time.sleep(0.4)
        try:
            out[no] = category_from_view(http_text(VIEW_URL.format(blog=blog, log=r["logNo"], cat=no)), no)
        except Exception as exc:
            note(f"카테고리 {no} 이름을 읽지 못했습니다: {exc}")
            out[no] = ""
        if not out[no]:
            note(f"카테고리 {no} 의 이름을 알 수 없습니다. 이 번호의 글은 카테고리 없이 저장합니다")
    return out


def build_posts(blog: str, rows: list[dict], names: dict[str, str], now: datetime | None = None) -> list[dict]:
    posts = []
    for r in rows:
        post = {
            "title": r["title"],
            "link": f"https://blog.naver.com/{blog}/{r['logNo']}",
            "published": parse_add_date(r["addDate"], now),
            "category": ub.norm_category(names.get(r["categoryNo"], "")),
        }
        posts.append(post)
    return posts


def main() -> int:
    dry = "--dry-run" in sys.argv
    site = ub.load_json(ub.SITE)
    blog_cfg = site.get("blog") if isinstance(site.get("blog"), dict) else {}
    blog_url = str(blog_cfg.get("url") or ub.DEFAULT_BLOG).strip()
    blog = blog_id_of(blog_url)
    exclude = ub.exclude_set(site)
    rows = fetch_all(blog)
    names = category_names(blog, rows, str(blog_cfg.get("rss") or ub.DEFAULT_RSS).strip())
    posts = build_posts(blog, rows, names)
    kept = [p for p in posts if ub.allowed(p, exclude)]
    dropped = collections.Counter(p["category"] or "(카테고리 없음)" for p in posts if p not in kept)
    old = ub.load_json(ub.OUT)
    # 이미 있는 글(RSS의 요약·사진 포함)이 목록 값보다 우선한다
    merged = ub.merge_posts(kept, old.get("posts") or [], exclude)
    print(f"공개 글 {len(posts)}편 중 {len(kept)}편을 목록에 넣습니다 (저장 후 총 {len(merged)}편)")
    for name, n in dropped.most_common():
        print(f"  제외 {name}: {n}편")
    if merged:
        print(f"  가장 오래된 글: {merged[-1].get('published')}  가장 새 글: {merged[0].get('published')}")
    if dry:
        print("(--dry-run: 저장하지 않았습니다)")
        return 0
    out = {"blogUrl": blog_url, "updated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "posts": merged}
    ub.OUT.parent.mkdir(parents=True, exist_ok=True)
    ub.OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{ub.OUT} 에 저장했습니다")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        note(f"블로그 지난 글 채우기 실패: {exc}")
        sys.exit(1)
