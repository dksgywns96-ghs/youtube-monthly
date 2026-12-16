#!/usr/bin/env python3
"""유튜브 월별 인기 영상 - 로컬 서버 (표준 라이브러리만 사용)

- 데이터: YouTube Data API v3 (search.list 100유닛 + videos.list 1유닛 = 월 1회 조회에 약 101유닛)
- 키: api_key.txt 파일 또는 환경변수 YOUTUBE_API_KEY (채팅/코드에 적지 않음)
- 캐시: cache/ 폴더에 월별 JSON. 지난 달은 영구 보관, 이번 달은 6시간 후 갱신
"""
import csv
import io
import json
import random
import os
import re
import sys
import threading
import time
import xml.etree.ElementTree as ET
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))
KEY_FILE = os.path.join(BASE, "api_key.txt")
CACHE_DIR = os.path.join(BASE, "cache")
QUOTA_FILE = os.path.join(CACHE_DIR, "_quota.json")
API_BASE = os.environ.get("YT_API_BASE", "https://www.googleapis.com/youtube/v3")
PORT = int(os.environ.get("PORT", "8765"))
KST = timezone(timedelta(hours=9))
CURRENT_MONTH_TTL = 6 * 3600
REGIONS = {"ALL": "전 세계", "IN": "인도", "US": "미국", "ID": "인도네시아", "MX": "멕시코", "JP": "일본", "KR": "한국"}
WIDE_SLICES = 8  # 대조율 낮은 목록은 이번 달 모든 구간 검색을 8구간으로(2026-12-14 사용자 승인 · 총괄 전달 · 1단계)
WIDE_LISTS = {("ALL", "0"), ("IN", "0"), ("US", "0"), ("ID", "0")}  # 단계적으로 늘림 · 공개판 빌드(EXTRA)에서만
SLICES = 4  # 한 달을 4구간으로 나눠 구간마다 상위 50개를 모은 뒤 합쳐서 다시 순위를 매김(빠지는 영상을 줄이기 위해)
# 애니메이션 검색어(2026-12-08 · 제목에 animation 이 없는 로블록스 애니 · 게임 캐릭터 2차 창작 애니도 잡게 넓힘)
ANIM_Q = ("animation|cartoon|anime|애니메이션|애니|roblox animation|roblox story|roblox animated|roblox edit"
          "|minecraft animation|poppy playtime animation|fnaf animation|among us animation|skibidi")
# 게임 탭에서 뺄 '게임 캐릭터 애니'(애니메이션 탭으로 감 · 전체 탭은 그대로)
ANIM_RE = re.compile(r"animation|animated|animatic|anime|cartoon|애니|アニメ|skibidi", re.I)
TOP_N = 100  # 보여줄 순위 수
TERMS_FILE = os.path.join(BASE, "search_terms.json")
STATS_FILE = os.path.join(CACHE_DIR, "_term_stats.json")


def term_groups(region):
    """구간별로 쓸 검색어 묶음 4개. 국가 탭이면 그 나라 말 묶음을 항상 먼저, 나머지는 공통 묶음을 돌아가며."""
    try:
        with open(TERMS_FILE, encoding="utf-8") as f:
            t = json.load(f)
        reg, com = t.get("regions", {}).get(region, []), t.get("common", [])
    except (OSError, ValueError):
        reg, com = [], []
    com = com or [{"name": "기본", "q": "funny|cute|kids|baby|girl|boy|dog|cat|family|love"}]
    off = random.randrange(len(com))  # 새로 가져올 때마다 다른 묶음부터 → 여러 번 할수록 더 많이 찾음
    return [reg[i] if i < len(reg) else com[(off + i) % len(com)] for i in range(SLICES)]


def stats_add(found, top_ids):
    """묶음별로 '검색 횟수, 상위 목록에 든 영상 수'를 기록(어떤 검색어가 쓸모 있는지 판단용)."""
    try:
        with open(STATS_FILE, encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        st = {}
    top = set(top_ids)
    for name, ids in found.items():
        e = st.setdefault(name, {"searches": 0, "hits": 0})
        e["searches"] += ids[0]
        e["hits"] += len(top & ids[1])
    with open(STATS_FILE, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
GENRES = {"0": "전체", "anim": "애니메이션", "10": "음악", "20": "게임"}

# ---------- 검색 말고 다른 후보(2026-12-07 · 검색이 큰 영상을 놓치는 문제 보완) ----------
# 공개판 빌드(build_site.py)만 켬. 내 컴퓨터 앱은 사용량을 아끼려고 끔.
EXTRA = os.environ.get("YM_EXTRA") == "1"
TREND_MORE = ["BR", "PH", "VN", "TH", "TR", "EG", "SA"]  # '전 세계' 목록에만 더 섞는 인기 급상승 나라(길 x · 나라당 약 17 · 2026-12-14 놓침 줄이기)
RECENT_N = 50  # 이번 주 빠른 영상 칸(recent) 개수
POOL_N = 500  # 다음 갱신 때 조회수를 다시 확인할 후보 수(300 → 500 · 목록마다 videos.list +4 · 2026-12-14)
TREND_CATS = ["1", "2", "10", "15", "17", "20", "22", "23", "24", "25", "26", "27", "28"]  # 안 되는 분류는 건너뜀
TREND_PAGES = 4        # 인기 급상승 전체: 50개 x 4쪽 = 200개
CHANNEL_MAX = 1000     # 최근 목록에 자주 든 채널 수(업로드 목록 확인 · RSS 먼저 0 · 안 되면 1곳 1 · 2026-12-15 300→1000 총괄 승인)
EXTRA_FILE = os.path.join(CACHE_DIR, "_extra.json")  # 하루 동안 다시 쓰는 결과(태평양시 날짜 기준)
# 기준 채널(팀이 보는 분야 · ref_channels.py 로 만듦 · 공개 저장소에는 암호화해서만 둠). 빌드가 경로를 바꿀 수 있음.
REF_FILE = os.path.join(BASE, "ref_channels.json")
REF_TYPES = ("roblox", "minecraft", "animation")  # 매일 새 영상을 후보에 넣는 종류(기타 · 어린이용 · 우리 팀 채널은 뺌)
# 사용량 줄이기(2026-12-07 · 사용자 지시). 공개판 빌드(EXTRA)에서만 씀.
FULL_EVERY_H = 70   # 이번 달: 모든 구간 검색은 사흘마다(빌드 시각이 조금씩 달라 72 대신 70시간). 그 사이에는 최근 7일만 검색
RECENT_DAYS = 7
RSS_URL = "https://www.youtube.com/feeds/videos.xml?channel_id="  # 채널 공개 RSS(최근 15개 · 사용량 0)
RSS_GAP = 0.25      # RSS 를 천천히 나눠 부름(초)
RSS_MAX_FAIL = 8    # 연달아 이만큼 실패하면 그날은 RSS 를 그만 쓰고 예전 방식(playlistItems)으로
RSS_STATE = {"fail": 0, "rss": 0, "api": 0}
LOCK = threading.Lock()

os.makedirs(CACHE_DIR, exist_ok=True)


# ---------- 키 ----------
def read_key():
    k = os.environ.get("YOUTUBE_API_KEY", "").strip()
    if k:
        return k
    try:
        with open(KEY_FILE, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def save_key(k):
    fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(k.strip())


# ---------- 쿼터 기록(태평양시 자정 기준 하루 단위, 참고용) ----------
def quota_day():
    return (datetime.now(timezone.utc) - timedelta(hours=8)).strftime("%Y-%m-%d")


def quota_used():
    try:
        with open(QUOTA_FILE) as f:
            d = json.load(f)
        return d.get("used", 0) if d.get("day") == quota_day() else 0
    except (OSError, ValueError):
        return 0


def quota_add(n):
    data = {"day": quota_day(), "used": quota_used() + n}
    with open(QUOTA_FILE, "w") as f:
        json.dump(data, f)


# ---------- YouTube API ----------
class ApiError(Exception):
    def __init__(self, msg, code="api_error"):
        super().__init__(msg)
        self.code = code


def yt_get(path, params):
    key = read_key()
    if not key:
        raise ApiError("API 키가 없습니다.", "needs_key")
    params = dict(params, key=key)
    url = f"{API_BASE}/{path}?{urllib.parse.urlencode(params)}"
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            err = json.load(e)["error"]
            reason = (err.get("errors") or [{}])[0].get("reason", "")
            msg = err.get("message", "")
        except Exception:
            reason, msg = "", str(e)
        if reason in ("quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded"):
            raise ApiError("오늘 쓸 수 있는 무료 사용량을 다 썼어요. 내일(한국시간 오후 4~5시경 초기화) 다시 시도하세요. 이미 본 달은 저장돼 있어 계속 볼 수 있어요.", "quota")
        if reason in ("keyInvalid", "API_KEY_INVALID") or "API key not valid" in msg:
            raise ApiError("API 키가 올바르지 않아요. 키를 다시 확인해 주세요.", "bad_key")
        if reason in ("accessNotConfigured", "SERVICE_DISABLED") or "has not been used" in msg:
            raise ApiError("구글 콘솔에서 'YouTube Data API v3'를 '사용' 설정해야 해요.", "not_enabled")
        raise ApiError(f"YouTube 오류: {msg or e}")
    except urllib.error.URLError as e:
        raise ApiError(f"인터넷 연결을 확인해 주세요 ({e.reason})", "network")


def month_range(month):
    y, m = map(int, month.split("-"))
    start = datetime(y, m, 1, tzinfo=KST)
    end = datetime(y + (m == 12), m % 12 + 1, 1, tzinfo=KST)
    fmt = lambda d: d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return fmt(start), fmt(end)


# 12/16 총괄 일감(사용자 승인): '광고 추정' = 조회수 100만 이상 · 좋아요 ÷ 조회수 0.1% 미만(좋아요 숨김이면 안 붙임).
# 12/16 지난 자료 8,450줄로 세어 봄: 잘못 붙는 아동용(댓글 막힘 + 아동 말 · 또는 댓글 막힘 + 비율 0.02% 이상) · 뉴스 생방송은 뺌. 순위에서 빼지 않고 표시만.
AD_MIN_VIEWS = 1_000_000
AD_RATIO = 0.001
_AD_KID = re.compile(r"kid|nursery|rhyme|baby|toddler|children|cocomelon|키즈|동요|어린이|anak|子ども|こども|童谣|أطفال|niños|infantil", re.I)
_AD_LIVE = re.compile(r"live|en vivo|24/7|البث", re.I)


def ad_suspect(it):
    v, l = it.get("views") or 0, it.get("likes")
    if v < AD_MIN_VIEWS or not l or l / v >= AD_RATIO:  # 좋아요 0 · 없음 = 숨김일 수 있어 모름(빼지 않음)
        return False
    title = it.get("title") or ""
    if str(it.get("cat")) == "25" and (not it.get("duration") or _AD_LIVE.search(title)):
        return False
    if not it.get("comments"):
        text = " ".join([title, it.get("channel") or "", it.get("desc") or "", " ".join(it.get("tags") or [])])
        if _AD_KID.search(text) or l / v >= 0.0002:
            return False
    return True


def video_item(x):
    """videos.list 한 줄 → 목록 줄(fetch_month · 빌드의 빈자리 채우기가 같이 씀)."""
    vid = x["id"]
    sn, st = x.get("snippet", {}), x.get("statistics", {})
    th = sn.get("thumbnails", {})
    thumb = (th.get("medium") or th.get("high") or th.get("default") or {}).get("url", "")
    dur = parse_duration(x.get("contentDetails", {}).get("duration"))
    pl = x.get("player", {})
    vertical = int(pl.get("embedHeight") or 0) > int(pl.get("embedWidth") or 1)
    return {
        "id": vid, "title": sn.get("title", ""), "channel": sn.get("channelTitle", ""),
        "channelId": sn.get("channelId", ""), "thumb": thumb,
        "views": int(st.get("viewCount", 0)),
        "likes": int(st["likeCount"]) if "likeCount" in st else None,
        "comments": int(st["commentCount"]) if "commentCount" in st else None,
        "published": sn.get("publishedAt", ""), "duration": dur,
        "desc": (sn.get("description") or "")[:600], "tags": (sn.get("tags") or [])[:8],
        "cat": sn.get("categoryId", ""),
        "short": 0 < dur <= (180 if "embedHeight" in pl else 60) and (vertical if "embedHeight" in pl else True),
        "url": f"https://www.youtube.com/watch?v={vid}",
    }


def drop_ads(items):
    """12/16 사용자 지시: 광고 추정 영상은 순위를 매기기 전에 뺌(우리 팀 영상은 빼지 않음). (남길 것, 뺀 것)."""
    team = TEAM_IDS()
    keep, out = [], []
    for z in items:
        (out if ad_suspect(z) and z.get("channelId") not in team else keep).append(z)
    return keep, out


def parse_duration(iso):
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso or "")
    if not m:
        return 0
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


def month_windows(month, slices=None):
    y, m = map(int, month.split("-"))
    start = datetime(y, m, 1, tzinfo=KST)
    end = datetime(y + (m == 12), m % 12 + 1, 1, tzinfo=KST)
    end = min(end, datetime.now(KST))  # 진행 중인 달: 아직 안 온 날짜로 검색하면 유튜브가 거부함 -> 지금까지만 나눔
    span = end - start
    fmt = lambda d: d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    n = slices or SLICES
    return [(fmt(start + span * i / n), fmt(start + span * (i + 1) / n)) for i in range(n)]


def _extra_load():
    try:
        with open(EXTRA_FILE, encoding="utf-8") as f:
            d = json.load(f)
        if d.get("day") == quota_day():
            return d
    except (OSError, ValueError):
        pass
    return {"day": quota_day()}


def _extra_save(d):
    with open(EXTRA_FILE, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False)


def trending(region):
    """그 나라 인기 급상승(전체 200개 + 분류별 50개씩) 영상 번호와 올린 시각. 하루 한 번만 가져옴(나라당 약 17)."""
    d = _extra_load()
    t = d.setdefault("trend", {})
    if region in t:
        return t[region]
    out = {}

    def grab(params, pages):
        tok = None
        for _ in range(pages):
            try:
                v = yt_get("videos", {"part": "snippet", "chart": "mostPopular", "regionCode": region, "maxResults": 50,
                                      **params, **({"pageToken": tok} if tok else {})})
            except ApiError as e:
                if e.code == "quota":
                    raise
                return  # 그 나라에서 안 되는 분류 등은 건너뜀
            quota_add(1)
            for x in v.get("items", []):
                sn = x.get("snippet", {})
                # [번호, 올린 시각, 분류, 애니 여부] · 분류 · 애니 여부로 게임 · 애니 탭에도 섞음(2026-12-08)
                out[x["id"]] = [sn.get("publishedAt", ""), sn.get("categoryId", ""),
                                1 if ANIM_RE.search(sn.get("title", "") + " " + " ".join(sn.get("tags") or [])) else 0]
            tok = v.get("nextPageToken")
            if not tok:
                return

    grab({}, TREND_PAGES)
    for c in TREND_CATS:
        grab({"videoCategoryId": c}, 1)
    t[region] = [[k, *p] for k, p in out.items()]
    _extra_save(d)
    return t[region]


def _dt(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


def _fmt(d):
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def rss_uploads(cid):
    """채널 공개 RSS 의 최근 영상 [(번호, 올린 시각)]. 실패하면 None."""
    if RSS_STATE["fail"] >= RSS_MAX_FAIL:
        return None
    time.sleep(RSS_GAP)
    try:
        req = urllib.request.Request(RSS_URL + cid, headers={"User-Agent": "Mozilla/5.0 (youtube-monthly)"})
        with urllib.request.urlopen(req, timeout=15) as r:
            root = ET.fromstring(r.read())
    except Exception:
        RSS_STATE["fail"] += 1
        return None
    RSS_STATE["fail"] = 0
    ns = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}
    out = []
    for e in root.findall("a:entry", ns):
        v, p = e.findtext("yt:videoId", namespaces=ns), e.findtext("a:published", namespaces=ns)
        if v and p:
            out.append((v, p))
    return out


def month_uploads(cid, lo, hi):
    """채널이 그 달에 올린 영상 번호. RSS 먼저(무료) · 15개 안에 그 달이 다 안 들어가거나 RSS 가 안 되면 playlistItems(1)."""
    lo_d, hi_d = _dt(lo), _dt(hi)
    feed = rss_uploads(cid)
    if feed is not None:
        ds = [(v, _dt(p)) for v, p in feed]
        oldest = min((d for _, d in ds if d), default=None)
        if len(feed) < 15 or (oldest and oldest < lo_d):
            RSS_STATE["rss"] += 1
            return [v for v, d in ds if d and lo_d <= d < hi_d]
    v = yt_get("playlistItems", {"part": "contentDetails", "playlistId": "UU" + cid[2:], "maxResults": 50})
    quota_add(1)
    RSS_STATE["api"] += 1
    return [cd["videoId"] for x in v.get("items", []) for cd in [x.get("contentDetails", {})]
            if cd.get("videoId") and lo_d <= (_dt(cd.get("videoPublishedAt")) or lo_d - timedelta(1)) < hi_d]


def channel_uploads(month):
    """최근 석 달 목록에 자주 든 채널(상위 CHANNEL_MAX곳)의 업로드 목록에서 그 달에 올라온 영상.
    결과: {영상 번호: [그 채널이 들었던 탭들]}. 하루 · 달마다 한 번만 가져옴(채널당 1)."""
    d = _extra_load()
    u = d.setdefault("uploads", {})
    if month in u:
        return u[month]
    files = [(m.group(1), m.group(2), fn) for fn in os.listdir(CACHE_DIR)
             for m in [re.fullmatch(r"(\d{4}-\d{2})_([A-Z]+)(?:_g\w+)?\.v2\.json", fn)] if m]
    recent = sorted({mo for mo, _, _ in files if mo <= month}, reverse=True)[:3]
    cnt, regs = {}, {}
    for mo, reg, fn in files:
        if mo not in recent:
            continue
        try:
            with open(os.path.join(CACHE_DIR, fn), encoding="utf-8") as f:
                dd = json.load(f)
            items, via = dd.get("items", []), dd.get("via") or {}
        except (OSError, ValueError, AttributeError):
            continue
        for x in items:
            cid = x.get("channelId") or ""
            if cid.startswith("UC"):
                # 검색이 못 찾고 바깥 순위(o) · 탭 밖 나라 급상승(x)으로만 건진 영상의 채널은 앞자리(+100 · 2026-12-14 · 사용량 그대로)
                cnt[cid] = cnt.get(cid, 0) + (100 if via.get(x.get("id")) in ("o", "x") else 1)
                regs.setdefault(cid, set()).add(reg)
    lo, hi = month_range(month)
    vids = {}
    for cid in sorted(cnt, key=lambda c: -cnt[c])[:CHANNEL_MAX]:
        try:
            got = month_uploads(cid, lo, hi)
        except ApiError as e:
            if e.code == "quota":
                raise
            continue
        for v in got:
            vids[v] = sorted(regs[cid])
    u[month] = vids
    _extra_save(d)
    return vids


def REF_IDS():
    return {c["id"] for c in ref_channels()}


def TEAM_IDS():
    return {c["id"] for c in ref_channels() if c.get("team")}


def ref_channels():
    try:
        with open(REF_FILE, encoding="utf-8") as f:
            chs = json.load(f).get("channels", [])
    except (OSError, ValueError):
        return []
    # 우리 팀 채널도 넣음(2026-12-07 사용자 지시 · 영감 · 영상 조사용 · 순위 규칙은 같아 조회수가 높아야 Top 100)
    return [c for c in chs if str(c.get("id", "")).startswith("UC") and not c.get("kids")
            and (c.get("team") or c.get("type") in REF_TYPES)]


def ref_uploads(month):
    """기준 채널의 그 달 업로드. {영상 번호: 채널 나라}. 하루 · 달마다 한 번(채널당 1)."""
    d = _extra_load()
    u = d.setdefault("ref", {})
    if month in u:
        return u[month]
    lo, hi = month_range(month)
    vids = {}
    for c in ref_channels():
        try:
            got = month_uploads(c["id"], lo, hi)
        except ApiError as e:
            if e.code == "quota":
                raise
            continue
        for v in got:
            vids[v] = c.get("country", "")
    u[month] = vids
    _extra_save(d)
    return vids


def _trend_ok(row, genre):
    """인기 급상승 한 줄([번호, 올린 시각, 분류, 애니 여부] · 옛 형식은 [번호, 올린 시각])이 이 탭에 맞나."""
    cat = row[2] if len(row) > 2 else ""
    anim = row[3] if len(row) > 3 else 0
    return genre == "0" or (genre == "anim" and anim) or (genre == "20" and cat == "20" and not anim)


OUTSIDE = []  # 바깥 순위 큰 영상 번호(build_site.py 가 채움 · 2026-12-14)
OUTSIDE_REG = {}  # 나라 탭 후보 {KR: [번호…]}(chartslist 나라별 · 2026-12-14 총괄 승인)


def outside_rows(region="ALL"):
    """바깥 큰 영상의 [번호, 올린 시각, 분류, 애니 여부]. 목록마다 하루 한 번(50개당 1단위)."""
    src = OUTSIDE if region == "ALL" else OUTSIDE_REG.get(region, [])
    key = "outside" if region == "ALL" else "outside_" + region
    d = _extra_load()
    if key in d or not src:
        return d.get(key, [])
    rows = []
    for i in range(0, len(src), 50):
        v = yt_get("videos", {"part": "snippet", "id": ",".join(src[i:i + 50]), "maxResults": 50})
        quota_add(1)
        for x in v.get("items", []):
            sn = x.get("snippet", {})
            rows.append([x["id"], sn.get("publishedAt", ""), sn.get("categoryId", ""),
                         1 if ANIM_RE.search(sn.get("title", "") + " " + " ".join(sn.get("tags") or [])) else 0])
    d[key] = rows
    _extra_save(d)
    return rows


def extra_candidates(month, region, genre="0"):
    """검색 밖 후보 {영상 번호: 처음 찾은 길}. 길: t = 인기 급상승 · r = 기준 채널 새 영상 · c = 큰 채널 새 영상.
    - 인기 급상승(그 나라 · 전 세계는 여러 나라 합침): 모든 탭 · 모든 달(올린 날이 그 달인 것만 · 2026-12-08 게임 · 지난달 넓힘)
    - 기준 채널 새 영상(전체 · 애니 · 나라 탭은 채널 나라가 같을 때만) · 큰 채널 새 영상(전체만): 이번 달 · 지난달만"""
    if not EXTRA or genre not in ("0", "anim", "20"):
        return {}
    now = datetime.now(KST)
    prev = (now.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    lo, hi = month_range(month)
    out = {}
    try:
        for r in ([x for x in REGIONS if x != "ALL"] if region == "ALL" else [region]):
            for row in trending(r):
                if lo <= row[1] < hi and _trend_ok(row, genre):
                    out.setdefault(row[0], "t")
        if region == "ALL":  # x = 7개 탭 밖 나라의 인기 급상승(이 길로만 들어온 TOP 100 = 더해서 건진 영상)
            for r in TREND_MORE:
                for row in trending(r):
                    if lo <= row[1] < hi and _trend_ok(row, genre):
                        out.setdefault(row[0], "x")
        if True:  # o = 바깥 순위에서 본 큰 영상 · 모든 달(전 세계 = vosscore 등 · 나라 탭 = chartslist 그 나라 · 2026-12-14)
            for row in outside_rows(region):
                if lo <= row[1] < hi and _trend_ok(row, genre):
                    out.setdefault(row[0], "o")
        if month >= prev and genre in ("0", "anim"):
            for v, cc in ref_uploads(month).items():
                if region == "ALL" or cc == region:
                    out.setdefault(v, "r")
            if genre == "0":
                for v, rs in channel_uploads(month).items():
                    if region == "ALL" or region in rs:
                        out.setdefault(v, "c")
    except ApiError:
        pass  # 사용량이 끝나면 검색 결과만으로 만듦
    return out


def search_plan(month, old, now=None, region=None, genre="0"):
    """이번에 검색할 구간과 '모든 구간 검색'인지 (구간 목록, full). 공개판 빌드에서만 씀.
    - 처음 · 끊김 · 옛 형식: 모든 구간
    - 이번 달: 모든 구간은 사흘마다, 그 사이에는 최근 7일만(나머지는 저장해 둔 후보의 조회수만 다시 확인)
    - 지난달 마무리: 저장해 둔 후보 조회수만 다시 확인 + 마지막으로 받은 뒤(하루 겹침) 달 끝까지 올라온 영상만 검색"""
    now = now or datetime.now(KST)
    y, m = map(int, month.split("-"))
    start = datetime(y, m, 1, tzinfo=KST)
    end = datetime(y + (m == 12), m % 12 + 1, 1, tzinfo=KST)
    wide = now < end and (region, str(genre)) in WIDE_LISTS  # 이번 달 · 대조율 낮은 목록만 8구간
    sl = WIDE_SLICES if wide else None
    if not old or old.get("partial") or "pool" not in old:
        return month_windows(month, sl), True
    if now < end:
        full_at = _dt(old.get("fullAt") or old.get("fetchedAt"))
        if not full_at or now - full_at >= timedelta(hours=FULL_EVERY_H) or (wide and (old.get("fullSlices") or SLICES) < WIDE_SLICES):
            return month_windows(month, sl), True
        a = max(start, now - timedelta(days=RECENT_DAYS))
        return ([(_fmt(a), _fmt(now))] if a < now else []), False
    f = _dt(old.get("fetchedAt"))
    if not f:
        return month_windows(month), True
    if f >= end:
        return [], False
    a = max(start, f - timedelta(days=1))
    n = max(1, -(-int((end - a).total_seconds()) // (7 * 86400)))  # 7일보다 길면 나눠서 검색
    return [(_fmt(a + (end - a) * i / n), _fmt(a + (end - a) * (i + 1) / n)) for i in range(n)], False


def plan_cost(month, genre, old, region=None):
    """목록 하나 가져올 때 대략 드는 사용량(검색 100씩 + 조회수 확인 여유 25)."""
    wins = search_plan(month, old, region=region, genre=genre)[0] if EXTRA else month_windows(month)
    return len(wins) * (1 if genre in ("anim", "20") else 2) * 100 + 25


def fetch_month(month, region, genre="0", pool=(), windows=None, full=True, full_at=None, via=None, full_slices=None):
    """via: 예전에 적어 둔 '처음 찾은 길'(s 검색 · t 인기 급상승 · x 탭 밖 나라 급상승 · o 바깥 순위 · r 기준 채널 · c 큰 채널 · p 예전 후보(길 모름))."""
    via = dict(via or {})
    ids = []
    groups = term_groups(region)
    found = {}
    err = None  # 중간에 사용량이 끝나도 그때까지 찾은 것은 버리지 않음
    wins = month_windows(month) if windows is None else windows
    off = 0 if full else datetime.now(KST).timetuple().tm_yday  # 짧은 검색은 날마다 다른 검색어 묶음
    for wi, (after, before) in enumerate(wins):
      g = groups[(wi + off) % len(groups)]
      for extra in ([None] if genre in ("anim", "20") else [None, g]):  # 애니 · 게임은 구간마다 1번(사용량 절반) · 전체는 2번
        if err:
            break
        try:
          s = yt_get("search", {
            "part": "id", "type": "video", "order": "viewCount", "maxResults": 50,
            "publishedAfter": after, "publishedBefore": before,
            **({} if region == "ALL" else {"regionCode": region}),
            **({"q": ANIM_Q} if genre == "anim" else {} if genre == "0" else {"videoCategoryId": genre}),
            **({"q": extra["q"]} if extra else {}),
          })
        except ApiError as e:
            err = e
            break
        quota_add(100)
        got = [i["id"]["videoId"] for i in s.get("items", []) if i.get("id", {}).get("videoId")]
        e = found.setdefault(extra["name"] if extra else "검색어 없음", [0, set()])
        e[0] += 1
        e[1].update(got)
        ids += [v for v in got if v not in ids]
    n_search = len(ids)
    seen = set(ids)
    s_hit = set(ids)  # 이번 검색이 찾은 영상(모든 구간 검색일 때만 놓침률에 씀)
    for v in ids:
        via.setdefault(v, "s")
    ex = extra_candidates(month, region, genre) if not err else {}
    extra = [v for v in ex if v not in seen]
    for v in extra:
        via.setdefault(v, ex[v])
    ids += extra
    seen.update(extra)
    ids += [p for p in pool if p not in seen]
    for v in pool:
        via.setdefault(v, "p")  # 예전에 찾은 후보도 다시 확인(검색 결과가 매번 달라 빠지는 것 방지)
    items, ads_out = [], []
    if not ids and err:
        raise err
    if ids:
        by_id = {}
        for k in range(0, len(ids), 50):
            try:
                v = yt_get("videos", {"part": "snippet,statistics,contentDetails,player", "id": ",".join(ids[k:k + 50]), "maxWidth": "720"})
            except ApiError as e:
                err = err or e
                break
            quota_add(1)
            by_id.update({x["id"]: x for x in v.get("items", [])})
        if not by_id and err:  # 조회수 확인도 못 함 → 찾은 영상 번호만 들려 보내 다음에 다시 확인하게 함
            err.pool = ids
            raise err
        for vid in ids:
            x = by_id.get(vid)
            if not x:
                continue
            sn, st = x.get("snippet", {}), x.get("statistics", {})
            if genre == "20" and ANIM_RE.search(sn.get("title", "") + " " + " ".join(sn.get("tags") or [])):
                continue  # 게임 탭: 게임 캐릭터 애니는 빼고 플레이 · 트레일러 · 실황 중심
            items.append(video_item(x))
        items.sort(key=lambda z: -z["views"])
        items, ads_out = drop_ads(items)  # 광고 추정은 순위 전에 빼고 다음 영상으로 채움
        if not err:
            stats_add(found, [z["id"] for z in items[:TOP_N]])
    checked = {z["id"] for z in items}
    now_utc = datetime.now(timezone.utc)
    now_iso = now_utc.isoformat()
    # 이번 주 빠른 영상(2026-12-15 · 총괄 일감 · 사용량 0): 이번에 조회수를 확인한 후보 전부 중 올린 지 7일 안 영상을
    # 시간당 조회수(vph) 순으로 위 RECENT_N 개. TOP 100(이번 달 누적) 컷에 못 미치는 갓 올린 영상도 '이번 주' 화면에 나오게.
    recent = []
    for z in items:
        pub = _dt(z.get("published"))
        if pub and timedelta(0) < now_utc - pub <= timedelta(days=7):
            h = max(1.0, (now_utc - pub).total_seconds() / 3600)
            recent.append(dict(z, vph=round(z["views"] / h), ageH=round(h, 1)))
    recent.sort(key=lambda z: -z["vph"])
    recent = recent[:RECENT_N]
    keep = [z["id"] for z in items[:POOL_N]]
    keep += [z["id"] for z in recent if z["id"] not in set(keep)]  # 다음 갱신에도 다시 확인(시간당 값이 이어짐)
    return {"month": month, "region": region, "genre": genre, "fetchedAt": now_iso,
            "fullAt": now_iso if full and not err else full_at,  # 모든 구간을 끝까지 검색한 때
            "searched": len(wins),
            "fullSlices": len(wins) if full and not err else full_slices,  # 마지막 '모든 구간' 검색의 구간 수(4 또는 8)  # 이번에 검색한 구간 수
            # 모든 구간을 검색한 날만: TOP 100 가운데 이번 검색이 직접 찾은 수(놓침률 = 100 - 이 수 비율 · 2026-12-14)
            **({"searchHit": sum(1 for z in items[:TOP_N] if z["id"] in s_hit)} if full and not err else {}),
            "items": items[:TOP_N],
            "recent": recent,
            "adOut": [z["id"] for z in ads_out][:100],  # 뺀 광고 추정(원자료 기록 · 화면엔 안 나옴)  # 올린 지 7일 안 · 시간당 조회수 위 RECENT_N (items 와 같은 칸 + vph · ageH)
            "src": {"search": n_search, "extra": len(extra), "pool": len(ids) - n_search - len(extra)},  # 후보 출처(개수)
            **({"ref": [z["id"] for z in items[:TOP_N] if z["channelId"] in REF_IDS()],  # Top 100 중 기준 채널 영상
                "team": [z["id"] for z in items[:TOP_N] if z["channelId"] in TEAM_IDS()]} if EXTRA else {}),  # 그중 우리 팀 영상
            # 조회수 확인을 못 한 후보도 다음에 다시 확인하도록 남김
            "pool": keep + ([v for v in ids if v not in checked] if err else []),
            # 처음 찾은 길(후보 전부 · 다음 갱신에 이어 씀) · 놓침률 기록용(2026-12-08)
            "via": {v: via[v] for v in keep + ([v for v in ids if v not in checked] if err else []) if v in via},
            **({"partial": True} if err else {})}


# ---------- 캐시 ----------
def cache_path(month, region, genre="0"):
    return os.path.join(CACHE_DIR, f"{month}_{region}" + ("" if genre == "0" else f"_g{genre}") + ".v2.json")


def data_age(d, path=None):
    """목록을 가져온 뒤 지난 시간(초). 파일 수정 시각이 아니라 가져온 시각(fetchedAt) 기준."""
    try:
        return datetime.now(timezone.utc).timestamp() - datetime.fromisoformat(d["fetchedAt"]).timestamp()
    except (KeyError, ValueError, TypeError):
        return datetime.now().timestamp() - os.path.getmtime(path) if path else 1e12


def is_current_month(month):
    return month == datetime.now(KST).strftime("%Y-%m")


def get_month(month, region, refresh=False, genre="0"):
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month) or region not in REGIONS or genre not in GENRES:
        raise ApiError("월 또는 국가 값이 올바르지 않아요.", "bad_request")
    if month > datetime.now(KST).strftime("%Y-%m"):
        raise ApiError("아직 오지 않은 달이에요.", "bad_request")
    p = cache_path(month, region, genre)
    side = p + ".pool"  # 사용량이 끝나 조회수 확인을 못 한 후보 번호(다음에 다시 확인)
    with LOCK:
        old = None
        if os.path.exists(p):
            try:
                with open(p, encoding="utf-8") as f:
                    old = json.load(f)
            except (OSError, ValueError):
                old = None
        if old and not refresh and not old.get("partial"):
            age = data_age(old, p)
            if not (is_current_month(month) and age > CURRENT_MONTH_TTL):
                old["cached"] = True
                return old
        pool = (old.get("pool") or [x["id"] for x in old.get("items", [])]) if old else []
        try:
            with open(side, encoding="utf-8") as f:
                pool += [v for v in json.load(f) if v not in pool]
        except (OSError, ValueError):
            pass
        wins, full = search_plan(month, old, region=region, genre=genre) if EXTRA else (None, True)
        try:
            data = fetch_month(month, region, genre, pool, wins, full,
                               old and (old.get("fullAt") or old.get("fetchedAt")), (old or {}).get("via"),
                               (old or {}).get("fullSlices"))
        except ApiError as e:
            if getattr(e, "pool", None):
                with open(side, "w", encoding="utf-8") as f:
                    json.dump(list(dict.fromkeys(e.pool)), f)
            if old and e.code == "quota":  # 사용량이 끝났으면 저장해 둔 목록이라도 보여줌
                old["cached"] = True
                return old
            raise
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, p)
        if os.path.exists(side):
            os.remove(side)
        data["cached"] = False
        return data


def cached_months(region):
    out = []
    for fn in os.listdir(CACHE_DIR):
        m = re.fullmatch(r"(\d{4}-\d{2})_" + region + r"\.v2\.json", fn)
        if m:
            out.append(m.group(1))
    return sorted(out, reverse=True)


# ---------- 샘플(키 없이 화면 구경용) ----------
def demo_month(month, region):
    import random
    rnd = random.Random(month + region)
    items = []
    for i in range(50):
        v = int(rnd.uniform(3e6, 3e7) / (1 + i * 0.12))
        items.append({
            "id": f"demo{i}", "title": f"[샘플] {month} 인기 영상 예시 {i + 1}", "channel": f"샘플채널 {rnd.randint(1, 20)}",
            "channelId": "", "thumb": "", "views": v, "likes": int(v * rnd.uniform(0.01, 0.05)),
            "comments": int(v * rnd.uniform(0.0005, 0.004)), "published": f"{month}-{rnd.randint(1, 28):02d}T09:00:00Z",
            "duration": rnd.choice([30, 45, 200, 480, 900]), "short": False, "url": "https://www.youtube.com/",
        })
    items.sort(key=lambda z: -z["views"])
    for it in items:
        it["short"] = it["duration"] <= 60
    return {"month": month, "region": region, "fetchedAt": datetime.now(timezone.utc).isoformat(), "items": items, "cached": True, "demo": True}


# ---------- CSV ----------
def to_csv(data):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["순위", "제목", "채널", "조회수", "좋아요", "댓글수", "업로드일", "길이(초)", "Shorts", "링크"])
    for i, it in enumerate(data["items"], 1):
        w.writerow([i, it["title"], it["channel"], it["views"], "" if it["likes"] is None else it["likes"],
                    "" if it["comments"] is None else it["comments"], it["published"][:10], it["duration"],
                    "Y" if it["short"] else "", it["url"]])
    return ("﻿" + buf.getvalue()).encode("utf-8")  # 엑셀 한글 깨짐 방지(BOM)


# ---------- HTTP ----------
class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _host_ok(self):
        h = self.headers.get("Host", "").split(":")[0]
        return h in ("localhost", "127.0.0.1")

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "forbidden"})
        u = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        if u.path == "/search_terms.json":
            with open(TERMS_FILE, "rb") as f:
                return self._send(200, f.read())
        if u.path == "/api/video":  # 상세 팝업용(설명이 저장 안 된 예전 목록), 1 사용
            vid = q.get("id", "")
            if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
                return self._send(400, {"message": "잘못된 영상 주소"})
            try:
                v = yt_get("videos", {"part": "snippet", "id": vid})
                quota_add(1)
            except ApiError as e:
                return self._send(400, {"error": e.code, "message": str(e)})
            sn = (v.get("items") or [{}])[0].get("snippet", {})
            return self._send(200, {"desc": (sn.get("description") or "")[:600], "tags": (sn.get("tags") or [])[:8]})
        if u.path in ("/", "/index.html"):
            with open(os.path.join(BASE, "index.html"), "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        region = q.get("region", "ALL")
        if u.path == "/api/status":
            return self._send(200, {"hasKey": bool(read_key()), "quotaUsed": quota_used(), "quotaLimit": 10000,
                                    "regions": REGIONS, "genres": GENRES, "cached": cached_months(region if region in REGIONS else "ALL"),
                                    "thisMonth": datetime.now(KST).strftime("%Y-%m")})
        if u.path == "/api/explain":  # 한국어 설명(맥이 만든 cache/explain_store.json · 사용량 0)
            try:
                with open(os.path.join(CACHE_DIR, "explain_store.json"), encoding="utf-8") as f:
                    return self._send(200, json.load(f))
            except (OSError, ValueError):
                return self._send(200, {})
        if u.path == "/api/ranks":  # 다른 나라 동시 순위 배지용: 저장된 목록의 영상 번호만(새로 가져오지 않음 · 사용량 0)
            p = cache_path(q.get("month", ""), region, q.get("genre", "0"))
            if region not in REGIONS or not re.fullmatch(r"\d{4}-\d{2}", q.get("month", "")) or not os.path.exists(p):
                return self._send(200, {"ids": None})  # 저장된 목록 없음(오류 아님)
            with open(p, encoding="utf-8") as f:
                return self._send(200, {"ids": [x["id"] for x in json.load(f).get("items", [])]})
        if u.path in ("/api/videos", "/api/csv"):
            month = q.get("month", "")
            try:
                if q.get("demo") == "1":
                    data = demo_month(month, region)
                else:
                    data = get_month(month, region, q.get("refresh") == "1", q.get("genre", "0"))
            except ApiError as e:
                return self._send(400 if e.code != "quota" else 429, {"error": e.code, "message": str(e)})
            except Exception as e:  # noqa
                return self._send(500, {"error": "server", "message": f"예상치 못한 오류: {e}"})
            if u.path == "/api/csv":
                return self._send(200, to_csv(data), "text/csv; charset=utf-8",
                                  {"Content-Disposition": f'attachment; filename="youtube_{month}_{region}.csv"'})
            return self._send(200, data)
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._host_ok() or self.headers.get("Origin", "http://localhost").split("//")[-1].split(":")[0] not in ("localhost", "127.0.0.1"):
            return self._send(403, {"error": "forbidden"})
        if self.path != "/api/key":
            return self._send(404, {"error": "not found"})
        n = int(self.headers.get("Content-Length", "0") or 0)
        try:
            k = json.loads(self.rfile.read(min(n, 4096)))["key"].strip()
        except Exception:
            return self._send(400, {"message": "키를 읽지 못했어요."})
        if not re.fullmatch(r"[A-Za-z0-9_\-]{20,80}", k):
            return self._send(400, {"message": "키 모양이 이상해요. 'AIza'로 시작하는 긴 글자를 통째로 붙여넣어 주세요."})
        old = read_key()
        save_key(k)
        try:  # 1유닛짜리 호출로 키 확인
            yt_get("videos", {"part": "id", "id": "dQw4w9WgXcQ"})
            quota_add(1)
        except ApiError as e:
            if e.code in ("bad_key", "not_enabled"):
                if old:
                    save_key(old)
                else:
                    os.remove(KEY_FILE)
                return self._send(400, {"message": str(e)})
        self._send(200, {"ok": True})


if __name__ == "__main__":
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    print(f"서버 시작: http://localhost:{PORT}  (끄려면 Ctrl+C)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
