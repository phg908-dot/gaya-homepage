"""scripts/build.py · scripts/update_videos.py 단위 테스트 (표준 라이브러리만 사용)

    python3 -m unittest discover -s tests -p "test_*.py"     (site/ 폴더에서)
"""
import importlib.util
import json
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

SITE = Path(__file__).resolve().parent.parent


def load(name):
    spec = importlib.util.spec_from_file_location(name, SITE / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


build = load("build")
uv = load("update_videos")
ub = load("update_blog")
seed = load("seed_blog_archive")

BASE = {
    "no": 5001, "status": "거래중", "title": "테스트 토지", "type": "토지", "deal": "매매", "price": 10000,
    "region": {"sido": "경기도", "sigungu": "양평군", "eupmyeon": "지평면", "ri": "옥현리"},
    "land": {"area": 500, "jimok": "답", "zoning": "계획관리지역"}, "building": None,
}


def norm(**kw):
    warns = []
    d = dict(BASE, **kw)
    return build.normalize_all([d], warns)[0], warns


class Normalize(unittest.TestCase):
    def test_complete_listing_is_publishable(self):
        l, _ = norm()
        self.assertEqual(build.listing_problems(l), [])
        self.assertTrue(build.publishable(l))

    def test_text_price_is_blocked(self):
        for bad in ("협의", "비공개", "1억~1억2천"):
            l, _ = norm(price=bad)
            self.assertFalse(build.publishable(l), bad)

    def test_zero_price_is_blocked(self):
        self.assertFalse(build.publishable(norm(price=0)[0]))

    def test_numeric_strings_are_coerced(self):
        l, _ = norm(no="5002", price="32,000")
        self.assertEqual((l["no"], l["price"]), (5002, 32000))
        self.assertTrue(build.publishable(l))

    def test_status_spelling(self):
        self.assertEqual(norm(status="계약 완료")[0]["status"], "계약완료")
        self.assertEqual(norm(status="거래완료")[0]["status"], "계약완료")
        self.assertFalse(build.publishable(norm(status="보류")[0]))

    def test_duplicate_numbers_are_blocked(self):
        ls = build.normalize_all([dict(BASE), dict(BASE)], [])
        self.assertTrue(all(not build.publishable(l) for l in ls))

    def test_bad_coordinates_are_dropped(self):
        l, w = norm(lat='1" onmouseover="x', lng=127.6)
        self.assertIsNone(l["lat"])
        self.assertTrue(w)

    def test_photo_and_video_cleanup(self):
        l, _ = norm(photos=["javascript:alert(1)", "../x.jpg", "images/a.jpg"], videoIds=["https://youtu.be/abcdefghijk", "x"])
        self.assertEqual(l["photos"], ["images/a.jpg"])
        self.assertEqual(l["videoIds"], ["abcdefghijk"])

    def test_residential_needs_rooms_but_shop_does_not(self):
        b = {"area": 50, "totalFloors": 2, "approvalDate": "2010-01-01", "direction": "남향", "baths": 1, "parking": 1, "moveIn": "즉시입주", "maintenance": "없음"}
        self.assertIn("건축물 방 수", build.listing_problems(norm(type="전원주택", building=b)[0]))
        self.assertNotIn("건축물 방 수", build.listing_problems(norm(type="상가", building=b)[0]))

    def test_ri_required_in_eup_myeon(self):
        l, _ = norm(region=dict(BASE["region"], ri=""))
        self.assertTrue(any("리(里)" in x for x in build.listing_problems(l)))

    HOUSE = {"use": "단독주택", "area": 84.5, "totalFloors": 1, "approvalDate": "2015-03-20", "direction": "남향(거실 기준)",
             "rooms": 3, "baths": 2, "parking": 2, "moveIn": "즉시입주", "maintenance": "없음"}

    def test_jibun_private_by_default(self):
        # 지번 비공개 원칙: 지번이 없어도 게시 가능, 입력돼 있어도 showJibun 이 true 일 때만 표시
        l, _ = norm(type="전원주택", building=self.HOUSE)
        self.assertEqual(build.listing_problems(l), [])
        l, _ = norm(type="전원주택", building=self.HOUSE, region=dict(BASE["region"], jibun="123-4"))
        self.assertTrue(build.region_text(l["region"]).endswith("옥현리"))
        l, _ = norm(type="전원주택", building=self.HOUSE, region=dict(BASE["region"], jibun="123-4", showJibun=True))
        self.assertTrue(build.region_text(l["region"]).endswith("옥현리 123-4"))

    def test_direction_is_building_facing(self):
        l, _ = norm(type="전원주택", building=dict(self.HOUSE, direction="남향"))
        self.assertEqual(build.listing_problems(l), [])
        self.assertEqual(build.direction_text("남향"), "남향(건물 정면 기준)")
        self.assertEqual(build.direction_text("남향(거실 기준)"), "남향(거실 기준)")

    def test_value_formats(self):
        hide = dict(BASE["region"])
        bad = {"moveIn": "협의", "maintenance": "월 25만원"}
        for k, v in bad.items():
            l, _ = norm(type="전원주택", region=hide, building=dict(self.HOUSE, **{k: v}))
            self.assertTrue(build.listing_problems(l), k)
        l, _ = norm(type="전원주택", region=hide, building=dict(self.HOUSE, moveIn="11월 중순", maintenance="월 25만원(일반관리비 15만원, 사용료 10만원)"))
        self.assertEqual(build.listing_problems(l), [])

    def test_videos_of_unpublished_listings_are_dropped(self):
        vids = [{"id": "aaaaaaaaaaa", "title": "매물번호 1001"}, {"id": "bbbbbbbbbbb", "title": "매물번호 1001, 1005"},
                {"id": "ccccccccccc", "title": "양평 이야기"}, {"id": "ddddddddddd", "title": "No.9999"},
                {"id": "eeeeeeeeeee", "title": "번호 없음"}]
        kept, dropped = build.filter_videos(vids, {1005}, {"eeeeeeeeeee"})
        # 1005(게시 안 하는 매물) 언급 영상과 차단 영상만 빠지고, 목록에 없는 번호(9999)는 그대로
        self.assertEqual([v["id"] for v in kept], ["aaaaaaaaaaa", "ccccccccccc", "ddddddddddd"])

    def test_listing_video_classification(self):
        yes = ["지평역 걸어서 450m! 양평 지평면 토지 660㎡(200평) 2억3천 #양평토지",
               "정원과 밭까지 2,538㎡(768평) 양평 전원주택｜가야공인중개사 박홍균"]
        no = ["농지 전수조사, 포상금 상한 10배의 정확한 뜻", "3억 전원주택이 정말 3천이 됐을까? 경매 최저가 계산",
              "약 8,763만 원이 약 1억 6,787만 원으로", "농지 화장실 10제곱미터·주차장 25제곱미터", "지평막걸리 파는 곳"]
        for t in yes:
            self.assertTrue(build.is_listing_video({"id": "a" * 11, "title": t}), t)
        for t in no:
            self.assertFalse(build.is_listing_video({"id": "a" * 11, "title": t}), t)
        self.assertTrue(build.is_listing_video({"id": "a" * 11, "title": "(급매)양평 임야에 접한 숲세권 양평전원주택지 매매"}))
        self.assertTrue(build.is_listing_video({"id": "a" * 11, "title": "개울 옆 땅", "description": "◑ 소재지 : 경기도 양평군"}))
        self.assertFalse(build.is_listing_video({"id": "a" * 11, "title": "(매매완료)6천인하! 양평전원주택급매"}))
        self.assertTrue(build.video_age_ok({"published": "2026-01-10"}, 12, today=build.date(2026, 10, 16)))
        self.assertFalse(build.video_age_ok({"published": "2024-12-05"}, 12, today=build.date(2026, 10, 16)))
        self.assertTrue(build.is_listing_video({"id": "b" * 11, "title": "막걸리"}, force_in={"b" * 11}))
        self.assertFalse(build.is_listing_video({"id": "c" * 11, "title": yes[0]}, force_out={"c" * 11}))
        # 구분 글자를 붙인 매물번호 (대165·망1132): 제목에 면적·가격이 없어도 매물 영상으로 본다
        self.assertTrue(build.is_listing_video({"id": "a" * 11, "title": "가야 매물 No.대165 | 단지 옆 큰 연못, 대평리 새 건물"}))
        self.assertTrue(build.is_listing_video({"id": "a" * 11, "title": "가야 매물 No.망1132 | 하늘에서 본 양평 망미리 땅"}))
        self.assertEqual(build.cited_numbers({"title": "가야 매물 No.대165"}), {165})
        self.assertEqual(build.cited_numbers({"title": "매물번호 1001, 1002"}), {1001, 1002})
        self.assertEqual(build.cited_numbers({"title": "농지 화장실 10제곱미터·주차장 25제곱미터"}), set())

    def test_video_category_uses_title_not_hashtag(self):
        # 해시태그의 전원주택, 설명의 대지는 종류를 바꾸지 않는다. 전원주택지는 땅이다.
        cases = [
            ("전기 많이 써도 월 약 5천 원? 양평 용문 전원주택 2,538㎡(768평)",
             "대지 660㎡(200평)와 농지 1,878㎡", "주택"),
            ("지평 시내 대지 1억2천! 양평군 지평면 토지 330㎡(100평) #양평토지 #양평전원주택",
             "", "토지"),
            ("개울 옆 양평 지평 전원주택지 1,855㎡(562평) 2억3천 #양평토지",
             "", "토지"),
            ("양평 전원주택 3억대 | 잔디마당 남향 2층 단독주택 | 대지228평 건평53평",
             "", "주택"),
            ("양평 지평면 주택 전세", "", "전·월세"),
            ("양평 토지 월세", "", "전·월세"),
            ("양평 지평면 농가주택 매매", "", ""),
            ("(급매)양평 임야에 접한 숲세권 양평전원주택지 매매", "", "토지"),
        ]
        for title, desc, want in cases:
            got = build.video_category({"title": title, "description": desc})
            self.assertEqual(got, want, title)

    def test_video_card_phone_is_not_inside_watch_link(self):
        html = build.static_video_card({"id": "abcdefghijk", "title": "지평면 토지 330㎡", "published": "2026-10-02"})
        self.assertIn('class="btn navy card-call call-only" href="tel:01034060071">전화하기', html)
        self.assertIn('이 매물 문의하기', html)
        self.assertIn('pc-only pc-ask', html)
        overlay = re.search(r'<a class="card-link".*?</a>', html, re.S).group(0)
        self.assertNotIn("tel:", overlay)
        self.assertLess(html.index("</h3></div></div><p class=\"card-actions\">"), html.index("tel:01034060071"))

    def test_video_ask_uses_listing_code(self):
        html = build.video_ask_html({"title": "토지", "description": "매물번호 망미160 | 160평"})
        self.assertIn(build.quote("매물번호 망미160 문의드립니다."), html)
        self.assertIn("sms:01034060071?&amp;body=", html)
        self.assertEqual(build.listing_code({"title": "매물번호350 양평"}), "350")
        self.assertEqual(build.listing_code({"title": "양평 토지", "description": "매물번호를 말씀해 주세요"}), "")

    def test_jsonld_cannot_break_out_of_script(self):
        out = build.ld_json({"name": "<!--<script></script>&"})
        self.assertNotIn("<", out)
        self.assertNotIn(">", out)

    def test_video_number_linking(self):
        ls = build.normalize_all([dict(BASE, no=1001), dict(BASE, no=1002)], [])
        vids = [{"id": "abcdefghijk", "title": "매물번호 1001, 1002", "description": ""},
                {"id": "bbbbbbbbbbb", "title": "piano 1001", "description": ""}]
        build.link_videos(ls, vids)
        self.assertEqual([l["videoIds"] for l in ls], [["abcdefghijk"], ["abcdefghijk"]])


def jpeg_with_gps(orientation=6):
    """GPS IFD 포인터와 회전값이 들어간 최소 JPEG"""
    entries = [(0x0112, 3, 1, struct.pack(">HH", orientation, 0)), (0x8825, 4, 1, struct.pack(">I", 0))]
    ifd = struct.pack(">H", len(entries)) + b"".join(struct.pack(">HHI", t, ty, c) + v for t, ty, c, v in entries) + struct.pack(">I", 0)
    tiff = b"MM\x00\x2a" + struct.pack(">I", 8) + ifd + b"GPSDATA-37.47N"
    app1 = b"Exif\x00\x00" + tiff
    return b"\xff\xd8" + b"\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + b"\xff\xda\x00\x02SCAN\xff\xd9"


class Photos(unittest.TestCase):
    def test_jpeg_gps_removed_orientation_kept(self):
        out = build.strip_jpeg(jpeg_with_gps(6))
        self.assertNotIn(b"GPSDATA", out)
        self.assertIn(b"Exif", out)
        app1 = out[out.index(b"Exif"):]
        self.assertEqual(build._jpeg_orientation(app1), 6)
        self.assertTrue(out.endswith(b"SCAN\xff\xd9"))

    def test_jpeg_upright_drops_exif(self):
        self.assertNotIn(b"Exif", build.strip_jpeg(jpeg_with_gps(1)))

    def test_png_text_removed(self):
        def chunk(t, d):
            return struct.pack(">I", len(d)) + t + d + b"\x00\x00\x00\x00"
        png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", b"x" * 13) + chunk(b"tEXt", b"GPS\x0037.4") + chunk(b"IDAT", b"d") + chunk(b"IEND", b"")
        out = build.strip_png(png)
        self.assertNotIn(b"tEXt", out)
        self.assertIn(b"IDAT", out)


class Build(unittest.TestCase):
    def test_prod_build_excludes_and_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copytree(SITE / "public", Path(tmp) / "public", ignore=shutil.ignore_patterns("listing"))
            shutil.copytree(SITE / "scripts", Path(tmp) / "scripts")
            lp = Path(tmp) / "public/data/listings.json"
            lp.write_text(json.dumps([dict(BASE, no=6001, region=dict(BASE["region"], jibun="비밀-123")), dict(BASE, no=6002, price="협의"), dict(BASE, no=6003, status="계약완료")], ensure_ascii=False))
            r = subprocess.run([sys.executable, "scripts/build.py", "--prod"], cwd=tmp, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            pub = json.loads((Path(tmp) / "dist/data/listings.json").read_text())
            self.assertEqual([l["no"] for l in pub], [6001])
            self.assertTrue(all("_issues" not in l for l in pub))
            dist = Path(tmp) / "dist"
            leaked = [f for f in dist.rglob("*") if f.is_file() and f.suffix in (".html", ".json") and "비밀-123" in f.read_text(encoding="utf-8", errors="ignore")]
            self.assertEqual(leaked, [], "지번(비공개)이 배포 파일에 노출되면 안 됨")
            sp = Path(tmp) / "public/data/site.json"
            s = json.loads(sp.read_text())
            s["office"]["regNo"] = ""
            sp.write_text(json.dumps(s, ensure_ascii=False))
            r = subprocess.run([sys.executable, "scripts/build.py", "--prod"], cwd=tmp, capture_output=True, text=True)
            self.assertEqual(r.returncode, 1, "사무소 명시사항이 비면 배포 중단")

    def test_static_first_paint_for_crawlers(self):
        """JS 없이도 매물 링크·현황·사무소 정보가 보이고, 매물 없는 종류의 빠른 링크는 빠진다"""
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copytree(SITE / "public", Path(tmp) / "public", ignore=shutil.ignore_patterns("listing"))
            shutil.copytree(SITE / "scripts", Path(tmp) / "scripts")
            (Path(tmp) / "public/data/listings.json").write_text(json.dumps(
                [dict(BASE, no=6101, urgent=True, region=dict(BASE["region"], jibun="비밀-9")), dict(BASE, no=6102, title="<b>둘째</b>")], ensure_ascii=False))
            r = subprocess.run([sys.executable, "scripts/build.py", "--prod"], cwd=tmp, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            html = (Path(tmp) / "dist/index.html").read_text(encoding="utf-8")
            self.assertLess(html.index('id="l6101"'), html.index('id="l6102"'), "급매가 먼저 (home.js 정렬과 같음)")
            self.assertIn('<h3><a href="listing/6102.html">&lt;b&gt;둘째&lt;/b&gt;</a></h3>', html)
            self.assertIn("<li><b>2</b><span>거래 가능 매물</span></li>", html)
            self.assertIn('data-type="주택"', html)
            self.assertIn('data-type="토지"', html)
            self.assertIn('data-type="전·월세"', html)
            self.assertNotIn('data-type="전원주택"', html)
            self.assertNotIn("농가주택", html)
            self.assertNotIn('data-type="상가"', html)
            self.assertIn('id="listHeading">매물</span>', html)
            self.assertNotIn("비밀-9", html)
            o = json.loads((SITE / "public/data/site.json").read_text())["office"]
            self.assertIn(f'<dd data-office="address">{o["address"]}', html)
            self.assertIn('<div class="empty" id="emptyNone" hidden>', html)
            self.assertIn("양평 지평 부동산", html)
            self.assertIn("양평 가야부동산", html)
            # 매물 글이 없으면 현장 영상을 매물 자리에 넣고, 0건 빈 목록은 만들지 않는다
            (Path(tmp) / "public/data/listings.json").write_text("[]")
            subprocess.run([sys.executable, "scripts/build.py", "--prod"], cwd=tmp, capture_output=True, text=True)
            html = (Path(tmp) / "dist/index.html").read_text(encoding="utf-8")
            self.assertIn('id="listHeading">매물 영상', html)
            self.assertIn("youtube.com/watch", html)
            self.assertIn('id="emptyNone" hidden', html)
            self.assertNotIn(">0건<", html)

    def test_site_url_and_photo_paths(self):
        self.assertIsNone(build.site_url_problem({"siteUrl": "https://a.github.io/repo"}))
        self.assertIn("비어", build.site_url_problem({"siteUrl": ""}))
        self.assertIn("https://", build.site_url_problem({"siteUrl": "www.example.kr"}))
        self.assertEqual(build.url_path("images/1001 거실.jpg"), "images/1001%20%EA%B1%B0%EC%8B%A4.jpg")
        self.assertEqual(build.url_path("images/1002%20a.jpg"), "images/1002%20a.jpg")
        ld = build.agent_ld({"office": {"name": "가야공인중개사사무소"}, "naver": {"searchName": "양평 가야부동산"}, "youtube": {"name": "양평가야부동산"}})
        self.assertEqual(ld["alternateName"], ["양평 가야부동산", "양평가야부동산"])

    @unittest.skipUnless(importlib.util.find_spec("PIL"), "Pillow 없음")
    def test_big_photos_are_shrunk_and_rotated(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as tmp:
            im = Image.new("RGB", (4000, 3000), "white")
            exif = Image.Exif()
            exif[0x0112] = 6  # 세로로 찍은 사진
            im.save(Path(tmp) / "big.jpg", "JPEG", exif=exif.tobytes())
            Image.new("RGB", (800, 600)).save(Path(tmp) / "small.jpg", "JPEG")
            n, warns = build.shrink_photos(Path(tmp))
            self.assertEqual((n, warns), (1, []))
            with Image.open(Path(tmp) / "big.jpg") as out:
                self.assertEqual(out.size, (1200, 1600), "회전이 픽셀에 반영되고 긴 변 1600px")
                self.assertNotIn(0x0112, out.getexif())
            with Image.open(Path(tmp) / "small.jpg") as out:
                self.assertEqual(out.size, (800, 600))


RSS = b"""<?xml version="1.0"?><feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns:media="http://search.yahoo.com/mrss/" xmlns="http://www.w3.org/2005/Atom">
<entry><yt:videoId>NEWvideo001</yt:videoId><title>T1</title><published>2026-10-15T09:00:00+00:00</published><media:group><media:description>D</media:description></media:group></entry>
<entry><yt:videoId>KEEPvideo01</yt:videoId><title>T2</title><published>2026-01-01T09:00:00+00:00</published><media:group><media:description></media:description></media:group></entry>
</feed>"""


class Videos(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "public/data").mkdir(parents=True)
        (root / "public/data/site.json").write_text(json.dumps({"youtube": {"handle": "@x", "channelId": "UC" + "a" * 22}}))
        (root / "public/data/videos.json").write_text(json.dumps({"videos": [
            {"id": "KEEPvideo01", "title": "old", "description": "old desc", "published": "2026-01-01T09:00:00+00:00", "isShort": False},
            {"id": "GONEvideo01", "title": "gone", "description": "", "published": "2025-01-01T09:00:00+00:00", "isShort": False}]}))
        self.saved = (uv.SITE, uv.OUT, uv.http, uv.time.sleep)
        uv.SITE, uv.OUT = root / "public/data/site.json", root / "public/data/videos.json"
        uv.time.sleep = lambda s: None

    def tearDown(self):
        uv.SITE, uv.OUT, uv.http, uv.time.sleep = self.saved
        self.tmp.cleanup()

    def fake(self, url, follow=True, timeout=20, data=None):
        if "feeds/videos.xml" in url:
            return 200, RSS
        if "/shorts/" in url or "youtubei/v1/next" in url:
            return 0, b""  # 네트워크 오류 흉내 → 판단 보류
        if "oembed" in url:
            return (404, b"") if "GONE" in url else (200, b'{"title": "x"}')
        raise AssertionError(url)

    def test_merge_prune_and_network_errors(self):
        uv.http = self.fake
        self.assertEqual(uv.main(), 0)
        out = json.loads(uv.OUT.read_text())
        ids = [v["id"] for v in out["videos"]]
        self.assertEqual(ids, ["NEWvideo001", "KEEPvideo01"])
        keep = out["videos"][1]
        self.assertEqual((keep["title"], keep["description"]), ("T2", ""), "피드의 빈 설명도 반영")
        self.assertIsNone(out["videos"][0]["isShort"], "판단 불가는 None 으로 남겨 다음에 재시도")
        self.assertNotIn("links", keep, "설명란을 못 읽었으면 링크 칸을 만들지 않아 다음에 다시 시도")

    def test_channel_page_fallback_when_rss_404(self):
        vids_page = {"contents": {"tabs": [{"richGridRenderer": {"contents": [
            {"richItemRenderer": {"content": {"videoRenderer": {"videoId": "AAAAAAAAAA1", "title": {"runs": [{"text": "지평면 전원주택 매물번호 1001"}]}}}}},
            {"richItemRenderer": {"content": {"videoRenderer": {"videoId": "KEEPvideo01", "title": {"runs": [{"text": "새 제목"}]}}}}}]}}]}}
        shorts_page = {"contents": [{"shortsLockupViewModel": {"entityId": "shorts-shelf-item-SSSSSSSSSS1",
            "onTap": {"innertubeCommand": {"reelWatchEndpoint": {"videoId": "SSSSSSSSSS1"}}},
            "overlayMetadata": {"primaryText": {"content": "토지 쇼츠"}}}}]}
        page = lambda d: ("<html><script>var ytInitialData = " + json.dumps(d, ensure_ascii=False) + ";</script></html>").encode()
        watch = b'<html>"publishDate":"2026-10-15T09:00:00-07:00" "shortDescription":"\\ub9e4\\ubb3c\\ubc88\\ud638 1001\\n\\uc124\\uba85"</html>'

        def fake(url, follow=True, timeout=20, data=None):
            if "youtubei/v1/" in url:
                return 0, b""  # 내부 요청 실패 → HTML 경로 사용
            if "feeds/videos.xml" in url:
                return 404, b""
            if url.endswith("/videos?hl=ko&gl=KR"):
                return 200, page(vids_page)
            if url.endswith("/shorts?hl=ko&gl=KR"):
                return 200, page(shorts_page)
            if "/watch?v=" in url:
                return 200, watch
            if "oembed" in url:
                return (404, b"") if "GONE" in url else (200, b'{"title": "x"}')
            raise AssertionError(url)
        uv.http = fake
        self.assertEqual(uv.main(), 0)
        out = {v["id"]: v for v in json.loads(uv.OUT.read_text())["videos"]}
        self.assertEqual(set(out), {"AAAAAAAAAA1", "KEEPvideo01", "SSSSSSSSSS1"})
        self.assertTrue(out["SSSSSSSSSS1"]["isShort"])
        self.assertFalse(out["AAAAAAAAAA1"]["isShort"])
        self.assertEqual(out["AAAAAAAAAA1"]["published"], "2026-10-15T09:00:00-07:00")
        self.assertIn("매물번호 1001", out["AAAAAAAAAA1"]["description"])

    def test_innertube_browse_and_next(self):
        browse_videos = {"contents": [{"lockupViewModel": {"contentId": "LLLLLLLLLL1", "contentType": "LOCKUP_CONTENT_TYPE_VIDEO",
            "metadata": {"lockupMetadataViewModel": {"title": {"content": "양평 지평면 토지 660㎡(200평) 2억3천 #양평토지"}}}}}]}
        nxt = {"contents": {"twoColumnWatchNextResults": {"results": {"results": {"contents": [
            {"videoPrimaryInfoRenderer": {"dateText": {"simpleText": "2026. 10. 3."}}},
            {"videoSecondaryInfoRenderer": {"attributedDescription": {
                "content": "매물번호 1001 설명\n글로 자세히 보기(블로그): https://blog.naver.com/gayayangpyeong...\n#양평토지",
                "commandRuns": [
                    {"startIndex": 30, "length": 40, "onTap": {"innertubeCommand": {"urlEndpoint": {
                        "url": "https://www.youtube.com/redirect?event=video_description&redir_token=X&q=https%3A%2F%2Fblog.naver.com%2Fgayayangpyeong%2F224427678503&v=LLLLLLLLLL1"}}}},
                    {"startIndex": 80, "length": 5, "onTap": {"innertubeCommand": {"commandMetadata": {"webCommandMetadata": {"url": "/hashtag/양평토지"}}}}}]}}}]}}}}}

        def fake(url, follow=True, timeout=20, data=None):
            if "feeds/videos.xml" in url:
                return 404, b""
            if url.startswith("https://www.youtube.com/youtubei/v1/browse"):
                body = json.loads(data)
                return (200, json.dumps(browse_videos).encode()) if body["params"].startswith("EgZ2aWRlb3") else (200, b"{}")
            if url.startswith("https://www.youtube.com/youtubei/v1/next"):
                return 200, json.dumps(nxt, ensure_ascii=False).encode()
            if "/shorts?" in url:
                return 200, b"<html></html>"
            if "oembed" in url:
                return (404, b"") if "GONE" in url else (200, b'{"title": "x"}')
            raise AssertionError(url)
        uv.http = fake
        self.assertEqual(uv.main(), 0)
        out = {v["id"]: v for v in json.loads(uv.OUT.read_text())["videos"]}
        self.assertFalse(out["LLLLLLLLLL1"]["isShort"])
        self.assertEqual(out["LLLLLLLLLL1"]["published"], "2026-10-03")
        self.assertIn("매물번호 1001", out["LLLLLLLLLL1"]["description"])
        self.assertEqual(out["LLLLLLLLLL1"]["links"], ["https://blog.naver.com/gayayangpyeong/224427678503"],
                         "화면에 잘려 보이는 블로그 주소 대신 링크의 원래 주소, 해시태그 링크는 제외")
        keep = out["KEEPvideo01"]
        self.assertIn("매물번호 1001 설명", keep["description"], "예전 영상도 설명란을 다시 읽어 바뀐 내용 반영")
        self.assertEqual(keep["links"], ["https://blog.naver.com/gayayangpyeong/224427678503"])

    def test_refresh_ignores_url_display_differences(self):
        self.assertTrue(uv._same_text("글: https://blog.naver.com/gayayangpyeong/224427678503 끝", "글: https://blog.naver.com/gayayangpyeong... 끝"))
        self.assertFalse(uv._same_text("매매가 2억 3,000만 원", "매매가 2억 1,000만 원"))
        self.assertEqual(uv.text_links("블로그 https://blog.naver.com/a/1 와 https://blog.naver.com/gayayangpyeong... 그리고 https://youtu.be/x"),
                         ["https://blog.naver.com/a/1"])

    def test_real_network_failure_does_not_raise(self):
        self.assertEqual(uv.http("http://127.0.0.1:9/", timeout=2)[0], 0)


class Blog(unittest.TestCase):
    def test_parse_rss_strips_html_and_query(self):
        ub = load("update_blog")
        raw = """<?xml version="1.0"?><rss version="2.0"><channel>
          <item>
            <title><![CDATA[양평 지평 토지 이야기]]></title>
            <link><![CDATA[https://blog.naver.com/gayayangpyeong/224429812285?fromRss=true&trackingCode=rss]]></link>
            <guid>https://blog.naver.com/gayayangpyeong/224429812285</guid>
            <category><![CDATA[지평·양평 매물]]></category>
            <description><![CDATA[현장에 가 봤습니다. <img src="https://example.com/a.jpg" /> <img src="https://blogthumb.pstatic.net/photo.jpg?type=s3" /> 길이 좋습니다.]]></description>
            <pubDate>Thu, 15 Oct 2026 07:00:00 +0900</pubDate>
          </item>
          <item>
            <title>같은 글</title>
            <link>https://blog.naver.com/gayayangpyeong/224429812285?fromRss=true</link>
            <pubDate>Thu, 15 Oct 2026 07:00:00 +0900</pubDate>
          </item>
          <item>
            <title>아직 발행 전</title>
            <link>https://blog.naver.com/gayayangpyeong/224499999999</link>
            <pubDate>Fri, 01 Jan 2099 07:00:00 +0900</pubDate>
            <description>예약</description>
          </item>
        </channel></rss>""".encode()
        posts = ub.parse_rss(raw)
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]["link"], "https://blog.naver.com/gayayangpyeong/224429812285")
        self.assertEqual(posts[0]["published"], "2026-10-15")
        self.assertNotIn("<", posts[0]["summary"])
        self.assertNotIn("pstatic", posts[0]["summary"])
        self.assertIn("현장에 가 봤습니다", posts[0]["summary"])
        self.assertEqual(posts[0]["category"], "지평·양평 매물")
        self.assertEqual(posts[0]["image"], "https://blogthumb.pstatic.net/photo.jpg?type=w2")

    def test_same_day_order_and_unsafe_image(self):
        ub = load("update_blog")
        raw = """<?xml version="1.0"?><rss><channel>
          <item>
            <title>오전에 올린 글</title>
            <link>https://blog.naver.com/gayayangpyeong/11</link>
            <pubDate>Thu, 01 Oct 2026 01:00:00 +0900</pubDate>
            <description><![CDATA[<img src="javascript:alert(1)"><img src="http://blogthumb.pstatic.net/a.jpg">글]]></description>
          </item>
          <item>
            <title>오후에 올린 글</title>
            <link>https://blog.naver.com/gayayangpyeong/22</link>
            <pubDate>Thu, 01 Oct 2026 18:30:00 +0900</pubDate>
            <description>나중</description>
          </item>
        </channel></rss>""".encode()
        posts = ub.parse_rss(raw)
        self.assertEqual([p["title"] for p in posts], ["오후에 올린 글", "오전에 올린 글"])
        self.assertNotIn("image", posts[1])
        self.assertEqual(ub.safe_image("https://phinf.pstatic.net/a.jpg?type=f480x480"), "https://phinf.pstatic.net/a.jpg?type=f480x480")

    def test_static_blog_keeps_fallback_without_feed(self):
        html = '<div class="blog-list" id="blogList"><!--blog-fallback--><a class="blog-card" href="https://blog.naver.com/gayayangpyeong/224429812285">옛 글</a><!--/blog-fallback--></div>'
        self.assertIn("옛 글", build.place_blog(html, []))
        filled = build.place_blog(html, [{
            "title": "새 글 <b>",
            "link": "https://blog.naver.com/gayayangpyeong/9",
            "published": "2026-10-18",
            "category": "지평·양평 이야기",
            "summary": "요약",
            "image": "https://blogthumb.pstatic.net/a.jpg?type=w2",
        }, {
            "title": "다른 사이트",
            "link": "https://example.com/x",
            "image": "https://evil.example/a.jpg",
        }])
        self.assertNotIn("옛 글", filled)
        self.assertNotIn("blog-fallback", filled)
        self.assertIn("새 글 &lt;b&gt;", filled)
        self.assertIn('referrerpolicy="no-referrer"', filled)
        self.assertIn("blogthumb.pstatic.net/a.jpg?type=w2", filled)
        self.assertNotIn("evil.example", filled)
        self.assertNotIn("example.com/x", filled)
        bare = build.static_blog([{"title": "사진 없음", "link": "https://blog.naver.com/gayayangpyeong/8", "image": "javascript:alert(1)"}])
        self.assertNotIn("<img", bare)
        self.assertNotIn("javascript", bare)


EXCL = frozenset({"양평 맛집", "양평 Life"})


def post(no, day, cat="토지", **kw):
    return dict({"title": f"글 {no}", "link": f"https://blog.naver.com/gayayangpyeong/{no}", "published": day, "category": cat}, **kw)


class BlogArchive(unittest.TestCase):
    def test_merge_adds_updates_and_keeps_old(self):
        old = [post(1, "2025-01-01"), post(2, "2025-02-01", summary="옛 요약", image="https://blogthumb.pstatic.net/a.jpg?type=w2")]
        new = [post(2, "2025-02-01", title="바뀐 제목"), post(3, "2026-03-01")]
        merged = ub.merge_posts(old, new)
        self.assertEqual([m["link"].rsplit("/", 1)[1] for m in merged], ["3", "2", "1"], "최신순, RSS에서 빠진 옛 글(1)도 유지")
        two = merged[1]
        self.assertEqual(two["title"], "바뀐 제목", "이미 있는 글은 새 값으로 갱신")
        self.assertEqual(two["summary"], "옛 요약", "새 값에 없는 요약·사진은 옛 값 유지")
        self.assertIn("image", two)
        self.assertEqual(len(merged), 3, "같은 링크는 한 번만")

    def test_merge_normalizes_link_and_sorts_same_day_by_log_number(self):
        merged = ub.merge_posts([post(11, "2026-10-01")], [post(22, "2026-10-01"), dict(post(11, "2026-10-01"), link="https://blog.naver.com/gayayangpyeong/11?fromRss=true")])
        self.assertEqual([m["link"].rsplit("/", 1)[1] for m in merged], ["22", "11"])

    def test_excluded_categories_are_dropped_everywhere(self):
        merged = ub.merge_posts([post(1, "2025-01-01", "양평 맛집"), post(2, "2025-01-02")], [post(3, "2026-01-01", "양평 Life"), post(4, "2026-01-02", "규제·허가")], EXCL)
        self.assertEqual(sorted(m["link"].rsplit("/", 1)[1] for m in merged), ["2", "4"], "기존 글에도 제외 규칙 적용")
        raw = """<rss><channel>
          <item><title>맛집 글</title><link>https://blog.naver.com/gayayangpyeong/5</link><category>양평 맛집</category><pubDate>Thu, 15 Oct 2026 07:00:00 +0900</pubDate></item>
          <item><title>토지 글</title><link>https://blog.naver.com/gayayangpyeong/6</link><category>토지</category><pubDate>Thu, 15 Oct 2026 08:00:00 +0900</pubDate></item>
        </channel></rss>""".encode()
        self.assertEqual([x["title"] for x in ub.parse_rss(raw, EXCL)], ["토지 글"])
        self.assertEqual(len(ub.parse_rss(raw)), 2, "제외 목록이 없으면 모두")

    def test_category_names_are_normalized(self):
        self.assertEqual(ub.norm_category("땅·집짓기\xa0정보 "), "땅·집짓기 정보")
        site = {"blog": {"excludeCategories": ["땅·집짓기\xa0정보"]}}
        self.assertEqual(ub.exclude_set(site), frozenset({"땅·집짓기 정보"}))
        self.assertEqual(ub.exclude_set({}), frozenset())
        self.assertEqual(ub.exclude_set({"blog": {"excludeCategories": "x"}}), frozenset())

    def test_no_phone_or_lot_number_is_stored(self):
        for bad in ["연락처 010-1234-5678 매물", "지평면 망미리 123-4 토지", "산 12-3번지 임야", "양평 45번지 대지"]:
            self.assertTrue(ub.has_private(bad), bad)
        for fine in ["지평역 450m 대지 100평 1억 2천만 원", "전화 010-3406-0071 로 문의", "2026-10-15 소식", "토지 3,742㎡(1,132평) 평당 26만 원", "청량리 기차 47분"]:
            self.assertFalse(ub.has_private(fine), fine)
        merged = ub.merge_posts([], [post(1, "2026-01-01", title="망미리 55-1 땅"), post(2, "2026-01-02", summary="전화 010-1111-2222 로"), post(3, "2026-01-03", summary="안전한 요약")])
        self.assertEqual([m["link"].rsplit("/", 1)[1] for m in merged], ["3", "2"], "제목에 지번이 있는 글은 저장하지 않음")
        self.assertNotIn("summary", merged[1], "요약에 전화번호가 있으면 요약만 버림")
        self.assertEqual(merged[0]["summary"], "안전한 요약")

    def test_main_accumulates_without_losing_old_posts(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, site = Path(tmp) / "blog.json", Path(tmp) / "site.json"
            site.write_text(json.dumps({"blog": {"url": "https://blog.naver.com/gayayangpyeong", "rss": "http://x/rss", "excludeCategories": ["양평 맛집"]}}, ensure_ascii=False))
            out.write_text(json.dumps({"blogUrl": "https://blog.naver.com/gayayangpyeong", "posts": [post(1, "2020-01-01"), post(2, "2020-01-02", "양평 맛집")]}, ensure_ascii=False))
            rss = """<rss><channel><item><title>새 글</title><link>https://blog.naver.com/gayayangpyeong/9</link><category>토지</category><pubDate>Thu, 15 Oct 2026 07:00:00 +0900</pubDate><description>요약</description></item></channel></rss>""".encode()
            saved = (ub.SITE, ub.OUT, ub.fetch)
            ub.SITE, ub.OUT, ub.fetch = site, out, lambda url: rss
            try:
                self.assertEqual(ub.main(), 0)
                links = [p["link"].rsplit("/", 1)[1] for p in json.loads(out.read_text())["posts"]]
                self.assertEqual(links, ["9", "1"], "새 글 추가, 옛 글 유지, 제외 카테고리 정리")
                before = out.read_text()
                self.assertEqual(ub.main(), 0)
                self.assertEqual(out.read_text(), before, "내용이 같으면 파일을 다시 쓰지 않음")
                ub.fetch = lambda url: b"<rss><channel></channel></rss>"
                self.assertEqual(ub.main(), 1, "RSS가 비어 있으면 기존 목록 유지")
                self.assertEqual(out.read_text(), before)
            finally:
                ub.SITE, ub.OUT, ub.fetch = saved

    def test_seed_parses_public_list(self):
        listing = ('{"resultCode":"S","postList":[{"logNo":"224504505676","title":"%EC%A7%80%ED%8F%89+%ED%86%A0%EC%A7%80+%26+%ED%85%8C%EC%8A%A4%ED%8A%B8","categoryNo":"47","addDate":"21\uc2dc\uac04 \uc804","openType":"2","isPostNotOpen":"0","isPostBlocked":0},'
                   '{"logNo":"220625987812","title":"%EC%98%9B+%EA%B8%80+%26%2339%3B%EB%94%B0%EC%98%B4%ED%91%9C%26%2339%3B","categoryNo":"45","addDate":"2016. 2. 13.","openType":"2","isPostNotOpen":"0","isPostBlocked":0},'
                   '{"logNo":"1","title":"x","categoryNo":"1","addDate":"2016. 2. 1.","openType":"0","isPostNotOpen":"0","isPostBlocked":0}],'
                   '"totalCount":"3","countPerPage":"30","pagingHtml":"<div class=\\\'blog2_paginate\\\'></div>"}')
        total, rows = seed.parse_list(listing)
        self.assertEqual(total, 3)
        self.assertEqual([r["logNo"] for r in rows], ["224504505676", "220625987812"], "비공개 글은 뺀다")
        self.assertEqual(rows[0]["title"], "지평 토지 & 테스트")
        self.assertEqual(rows[1]["title"], "옛 글 '따옴표'")

    def test_seed_dates_and_categories(self):
        now = datetime(2026, 12, 5, 20, 0, tzinfo=timezone(timedelta(hours=9)))
        self.assertEqual(seed.parse_add_date("2026. 11. 3.", now), "2026-11-03")
        self.assertEqual(seed.parse_add_date("21시간 전", now), "2026-12-04")
        self.assertEqual(seed.parse_add_date("2시간 전", now), "2026-12-05")
        self.assertEqual(seed.parse_add_date("3일 전", now), "2026-12-02")
        self.assertEqual(seed.parse_add_date("???", now), "")
        view = '<a href="x?categoryNo=40&a=1">지평·양평 이야기</a> ... <a href="y?categoryNo=4&b=2">양평\xa0전원 생활</a><a href="z?categoryNo=4">전체글 보기</a>'
        self.assertEqual(seed.category_from_view(view, "4"), "양평 전원 생활", "4번이 40번에 걸리지 않음")
        self.assertEqual(seed.category_from_view(view, "40"), "지평·양평 이야기")
        self.assertEqual(seed.category_from_view(view, "9"), "")
        rows = [{"logNo": "7", "title": "토지 글", "categoryNo": "47", "addDate": "2020. 1. 2."}]
        self.assertEqual(seed.build_posts("gayayangpyeong", rows, {"47": "토지"}),
                         [{"title": "토지 글", "link": "https://blog.naver.com/gayayangpyeong/7", "published": "2020-01-02", "category": "토지"}])

    def test_seed_main_end_to_end_keeps_rss_extras_and_applies_exclusions(self):
        def entry(no, cat, date, title):
            return {"logNo": str(no), "title": title, "categoryNo": cat, "addDate": date}
        rows = [entry(30, "47", "2026. 11. 3.", "새 토지 글"), entry(20, "11", "2018. 1. 1.", "맛집 글"), entry(10, "45", "2017. 1. 1.", "옛 공사 글"), entry(5, "38", "2016. 1. 1.", "망미리 12-3 지번 글")]
        with tempfile.TemporaryDirectory() as tmp:
            out, site = Path(tmp) / "blog.json", Path(tmp) / "site.json"
            site.write_text(json.dumps({"blog": {"url": "https://blog.naver.com/gayayangpyeong", "rss": "http://x/rss", "excludeCategories": ["양평 맛집"]}}, ensure_ascii=False))
            out.write_text(json.dumps({"posts": [post(30, "2026-11-03", "토지", summary="RSS 요약", image="https://blogthumb.pstatic.net/a.jpg?type=w2")]}, ensure_ascii=False))
            sub = seed.ub  # seed 스크립트가 불러 쓰는 update_blog (load()로 따로 읽은 ub 와는 다른 객체)
            saved = (sub.SITE, sub.OUT, seed.fetch_all, seed.category_names)
            sub.SITE, sub.OUT = site, out
            seed.fetch_all = lambda blog: rows
            seed.category_names = lambda blog, r, rss: {"47": "토지", "11": "양평 맛집", "45": "토목·건축·조경", "38": "규제·허가"}
            try:
                self.assertEqual(seed.main(), 0)
                posts = json.loads(out.read_text())["posts"]
                self.assertEqual([p["link"].rsplit("/", 1)[1] for p in posts], ["30", "10"], "맛집·지번 글은 빠지고 최신순")
                self.assertEqual(posts[0]["summary"], "RSS 요약", "이미 있는 글의 요약·사진은 그대로")
                self.assertNotIn("summary", posts[1])
                self.assertEqual(set(posts[1]), {"title", "link", "published", "category"}, "옛 글은 제목·날짜·링크·카테고리만")
                before = out.read_text()
                self.assertEqual(seed.main(), 0)
                self.assertEqual([p["link"] for p in json.loads(out.read_text())["posts"]], [p["link"] for p in json.loads(before)["posts"]], "다시 돌려도 같은 결과")
            finally:
                sub.SITE, sub.OUT, seed.fetch_all, seed.category_names = saved

    def test_checked_in_blog_json_obeys_the_rules(self):
        site = json.loads((SITE / "public/data/site.json").read_text(encoding="utf-8"))
        exclude = ub.exclude_set(site)
        self.assertTrue(exclude, "site.json blog.excludeCategories 가 있어야 함")
        data = json.loads((SITE / "public/data/blog.json").read_text(encoding="utf-8"))
        posts = data["posts"]
        links = [p["link"] for p in posts]
        self.assertEqual(len(links), len(set(links)), "링크 중복 없음")
        self.assertEqual(posts, sorted(posts, key=ub.sort_key, reverse=True), "최신순")
        for p in posts:
            self.assertTrue(p["link"].startswith("https://blog.naver.com/"), p)
            self.assertNotIn(p["category"], exclude, p["title"])
            self.assertFalse(ub.has_private(p["title"] + " " + p.get("summary", "")), p["title"])
            self.assertTrue(set(p) <= {"title", "link", "published", "category", "summary", "image"}, p)


class BlogPage(unittest.TestCase):
    def test_sitemap_and_prod_build_include_blog_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copytree(SITE / "public", Path(tmp) / "public", ignore=shutil.ignore_patterns("listing"))
            shutil.copytree(SITE / "scripts", Path(tmp) / "scripts")
            r = subprocess.run([sys.executable, "scripts/build.py", "--prod"], cwd=tmp, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            dist = Path(tmp) / "dist"
            self.assertTrue((dist / "blog.html").is_file())
            self.assertIn("/blog.html</loc>", (dist / "sitemap.xml").read_text(encoding="utf-8"))
            blog = (dist / "blog.html").read_text(encoding="utf-8")
            self.assertIn('rel="canonical" href="https://phg908-dot.github.io/gaya-homepage/blog.html"', blog)
            self.assertIn("네이버 블로그에서 보기", blog)
            home = (dist / "index.html").read_text(encoding="utf-8")
            self.assertIn('href="blog.html">블로그 글 더보기', home)
            self.assertEqual(home.count('class="blog-card"'), 6, "홈 첫 화면은 최근 6개 그대로")


if __name__ == "__main__":
    unittest.main()
