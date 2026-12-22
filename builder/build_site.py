#!/usr/bin/env python3
"""공개용 정적 사이트를 만든다(보기 전용, 사이트에 API 키 없음).
- 이미 공개된 데이터를 먼저 풀어 이어 받는다(매일 GitHub 자동 실행과 내 컴퓨터가 서로 덮어쓰지 않게).
- 이번 달 + 지난 N개월 x 7개 탭 x (전체·애니메이션) 목록을 하루 사용량 한도(MAX_UNITS) 안에서 채우고 갱신한다.
  후보: 검색(search.list) + 인기 급상승 + 큰 채널 새 영상(server.extra_candidates · 2026-12-07).
  순서: 이번 달 '전체'(하루마다) → 지난달 '전체' 다시 받기 → 이번 달 '애니메이션'(이틀마다) → 지난달 '애니메이션'
        → 더 지난 달 중 덜 찬 것(최근 달부터).
  지난달 다시 받기: 달이 끝난 뒤 3일째 · 7일째에 한 번씩 전체로 다시(조회수 갱신), 그 뒤엔 고정.
  덜 찬 달: 없음 · 중간에 끊김 · 옛 형식(pool 없음) · 달이 끝나기 전에 받은 채로 굳은 달 → 다시 채움.
- 사용: SITE_PASSWORD=... [YOUTUBE_API_KEY=...] [MAX_UNITS=9000] [SITE_DIR=출력폴더] python3 build_site.py [개월수=6]
"""
import glob, json, os, shutil, subprocess, sys
from datetime import datetime, timedelta, timezone
os.environ["YM_EXTRA"] = "1"  # 검색 밖 후보(인기 급상승 · 큰 채널 새 영상) 켜기
import server as S

os.environ["SITE_PASSWORD"] = os.environ.get("SITE_PASSWORD", "").strip()
if not os.environ["SITE_PASSWORD"]:
    sys.exit("SITE_PASSWORD 환경변수(공개 사이트 비밀번호)가 필요해요.")
n = int(sys.argv[1]) if len(sys.argv) > 1 else 6
MAX_UNITS = int(os.environ.get("MAX_UNITS", "9000"))  # 하루 10,000 중 이만큼만 씀(나머지는 내 컴퓨터 앱용)
REFRESH_HOURS = {"0": 20, "anim": 44, "20": 72}  # 이번 달 목록을 다시 가져오는 간격
COST = {"0": 825, "anim": 425, "20": 425}  # 모든 구간을 검색할 때 대략 드는 사용량(실제 확인은 S.plan_cost · 짧은 검색이면 훨씬 적음)
EXTRA_COST = 600  # 하루 한 번: 인기 급상승 6개국(약 100) + 큰 채널 · 기준 채널 새 영상(RSS 먼저 · 안 되면 채널당 1) 여유 포함
PREBUILT_GENRES = list(REFRESH_HOURS)
out = os.path.abspath(os.environ.get("SITE_DIR") or os.path.join(S.BASE, "site"))
OUT_DIR = out  # 12/17: 아래 코드에서 out 이름이 덮여도 저장 위치는 바뀌지 않게(그날 빌드 실패 까닭)
plain = os.path.join(S.BASE, "plain", "data")  # 암호화 전 원본(공개 안 됨)
def node(*a):
    if subprocess.run(["node", os.path.join(S.BASE, "encrypt_site.mjs"), *a]).returncode:
        sys.exit("멈췄어요: 공개 사이트 데이터를 열거나 저장하지 못했어요(비밀번호 확인). 사용량은 쓰지 않았고, 공개된 목록도 그대로예요.")

# 1) 이미 공개된 데이터 이어 받기(더 최근에 가져온 쪽을 남김)
restored = os.path.join(S.BASE, "plain", "restored")
shutil.rmtree(restored, ignore_errors=True)
if os.path.exists(os.path.join(out, "data", "meta.json")):
    node("--decrypt", os.path.join(out, "data"), restored)
# 기준 채널 목록: 이 컴퓨터에 원본(ref_channels.json)이 있으면 그것, 없으면(GitHub 자동 실행) 공개 저장소의 암호화본을 풀어 씀
REF_PLAIN = os.path.join(restored, "ref_channels.json")
if not os.path.exists(S.REF_FILE) and os.path.exists(REF_PLAIN):
    S.REF_FILE = REF_PLAIN
print("기준 채널", len(S.ref_channels()), "곳")
try:  # 바깥 순위 큰 영상(맥 explain_monthly 가 암호화해 올림 · 2026-12-14) → '전 세계' 후보 길 o
    with open(os.path.join(restored, "outside.json"), encoding="utf-8") as fh:
        _o = json.load(fh)
    S.OUTSIDE, S.OUTSIDE_REG = _o.get("ids", []), {k: v for k, v in (_o.get("regions") or {}).items() if k in S.REGIONS and k != "ALL"}
except (OSError, ValueError):
    S.OUTSIDE, S.OUTSIDE_REG = [], {}
print("바깥 큰 영상 후보", len(S.OUTSIDE), "개 · 나라 탭", {k: len(v) for k, v in S.OUTSIDE_REG.items()})
for f in glob.glob(os.path.join(restored, "*.json")):
    name = os.path.basename(f)[:-5]
    if name in ("manifest", "ref_channels", "explain", "outside"):  # outside = 맥이 만드는 바깥 큰 영상 후보  # explain = 맥이 만드는 한국어 설명(explain_monthly.py)
        continue
    with open(f, encoding="utf-8") as fh:
        d = json.load(fh)
    cp = os.path.join(S.CACHE_DIR, name + ".v2.json")
    try:
        with open(cp, encoding="utf-8") as fh:
            mine = json.load(fh)
    except (OSError, ValueError):
        mine = None
    if not mine or mine.get("fetchedAt", "") < d.get("fetchedAt", ""):
        with open(cp, "w", encoding="utf-8") as fh:
            json.dump(d, fh, ensure_ascii=False)

# 2) 가져올 목록 정하기
now = datetime.now(S.KST)
cur = now.strftime("%Y-%m")
past, y, m = [], now.year, now.month
for _ in range(n):
    m -= 1
    if m == 0:
        y, m = y - 1, 12
    past.append(f"{y}-{m:02d}")


def load_cache(mo, r, g):
    try:
        with open(S.cache_path(mo, r, g), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def month_end(mo):
    y, m = map(int, mo.split("-"))
    return datetime(y + (m == 12), m % 12 + 1, 1, tzinfo=S.KST)


def fetched(d):
    try:
        return datetime.fromisoformat(d["fetchedAt"])
    except (KeyError, ValueError, TypeError):
        return datetime(2000, 1, 1, tzinfo=S.KST)


def past_needs(mo, d):
    """지난달 목록을 다시 받아야 하나: 없음 · 끊김 · 옛 형식 · 달이 끝난 뒤 3일째/7일째 갱신 전."""
    if not d or d.get("partial") or "pool" not in d:
        return True
    end = month_end(mo)
    late = (14,) if d.get("region") == "ALL" and str(d.get("genre", "0")) == "0" else ()  # 전 세계 · 전체는 14일째 한 번 더(늦게 크는 롱폼 · 2026-12-14 총괄 승인 · 후보 조회수만 · 약 25단위)
    for k in (3, 7) + late:  # 달이 끝난 뒤 k일째(한국시간 0시)
        due = end + timedelta(days=k - 1)
        if now >= due and fetched(d) < due:
            return True
    return False


def cur_needs(g, d):
    return not d or d.get("partial") or S.data_age(d) > REFRESH_HOURS[g] * 3600


todo = []
todo += [(cur, r, "0") for r in S.REGIONS if cur_needs("0", load_cache(cur, r, "0"))]
todo += [(past[0], r, "0") for r in S.REGIONS if past_needs(past[0], load_cache(past[0], r, "0"))]
todo += [(cur, r, "anim") for r in S.REGIONS if cur_needs("anim", load_cache(cur, r, "anim"))]
todo += [(past[0], r, "anim") for r in S.REGIONS if past_needs(past[0], load_cache(past[0], r, "anim"))]
todo += [(cur, r, "20") for r in S.REGIONS if cur_needs("20", load_cache(cur, r, "20"))]
todo += [(past[0], r, "20") for r in S.REGIONS if past_needs(past[0], load_cache(past[0], r, "20"))]
# 2.5) 더 지난 달(2026-12-08 · 총괄 지시 · 대시보드 '전체 기간(2024~)' 바탕)
#  이번 달 · 지난달 다음 순서: ① 애니 · 게임 '전 세계'를 최근 달부터 2024-01 까지 거꾸로 ② 애니 · 게임 KR · US · JP
#  ③ 나머지(2~6달 전 '전체' 다시 채우기 · IN · ID · MX 애니 · 게임). 6달보다 오래된 달은 애니 · 게임 4곳만 · 한 번 채우면 다시 받지 않음(끊긴 것만)
DEEP_FROM = os.environ.get("YM_DEEP_FROM", "2024-01")
deep, y, m = [], int(past[-1][:4]), int(past[-1][5:])
while True:
    m -= 1
    if m == 0:
        y, m = y - 1, 12
    if f"{y}-{m:02d}" < DEEP_FROM:
        break
    deep.append(f"{y}-{m:02d}")


def older_needs(mo, d):
    if mo in deep:
        return not d or d.get("partial") or not d.get("items")
    return past_needs(mo, d)


# 2.4) 2~6달 전 '전 세계 · 전체' 를 먼저 새 형식(TOP 100 + 후보)으로(2026-12-14 · 총괄 지시 · 옛 형식 50개라 9월 1.14억 영상이 빠졌음) · 최근 달부터
todo += [(mo, "ALL", "0") for mo in past[1:] if past_needs(mo, load_cache(mo, "ALL", "0"))]
for r in ("ALL", "KR", "US", "JP"):
    for mo in past[1:] + deep:
        todo += [(mo, r, g) for g in ("anim", "20") if older_needs(mo, load_cache(mo, r, g))]
for mo in past[1:]:
    for g in PREBUILT_GENRES:
        todo += [(mo, r, g) for r in S.REGIONS if (mo, r, g) not in todo and past_needs(mo, load_cache(mo, r, g))]
# 2.6) 12/22 총괄 일감(씨앗 dqCGNrQ6N_o · 9월 '전체' 옛 형식): 이번 달 목록이 매일 한도를 다 써서 2~6달 전 '전체' 옛 형식(후보 없음)이
#  차례가 오지 않았어요(12/14부터 그대로). 하루 1개만 이번 달 '전체' 바로 뒤로 당겨요(약 825단위 · 이번 달 나라 목록 1개가 하루 늦어짐 · 한도는 그대로).
_old = [(mo, "ALL", "0") for mo in past[1:] if "pool" not in (load_cache(mo, "ALL", "0") or {"pool": 1})]
if _old and _old[0] in todo:
    todo.remove(_old[0])
    _at = todo.index((cur, "ALL", "0")) + 1 if (cur, "ALL", "0") in todo else 0
    todo.insert(_at, _old[0])
    print("옛 형식 '전체' 먼저 다시 만들기", _old[0][0], "· 남은 옛 형식", len(_old) - 1)
print(f"가져올 목록 {len(todo)}개, 오늘 쓸 수 있는 양 {MAX_UNITS - S.quota_used()}")

# 3) 검색 밖 후보를 먼저 한 번 가져옴(하루 한 번 · 오늘 '전체' 목록을 받을 달만)
for mo in dict.fromkeys(mo for mo, r, g in todo if mo in (cur, past[0])):
    if S.quota_used() + EXTRA_COST + COST["0"] > MAX_UNITS:
        break
    try:
        print("기준 채널 새 영상", mo, len(S.ref_uploads(mo)), "· RSS", S.RSS_STATE["rss"], "곳 · API", S.RSS_STATE["api"], "곳")
        if any(m == mo and g == "0" for m, r, g in todo):
            for r in S.REGIONS:
                if r != "ALL":
                    S.trending(r)
            print("검색 밖 후보", mo, "큰 채널 새 영상", len(S.channel_uploads(mo)), "· RSS", S.RSS_STATE["rss"], "곳 · API", S.RSS_STATE["api"], "곳")
        print("· 사용량", S.quota_used())
    except S.ApiError as e:
        print("검색 밖 후보 건너뜀", mo, e.code)
        break

# 4) 한도 안에서 가져오기
done = []  # 오늘 새로 받은 목록(놓침률 기록용)
for mo, r, g in todo:
    if S.quota_used() + S.plan_cost(mo, g, load_cache(mo, r, g), r) > MAX_UNITS:
        print("오늘 쓸 양을 다 써서 여기서 멈춰요. 나머지는 다음 날 이어서 가져와요.")
        break
    try:
        d = S.get_month(mo, r, refresh=True, genre=g)
    except S.ApiError as e:
        print("건너뜀", mo, r, g, e)
        if e.code == "quota":
            print("유튜브 하루 사용량이 끝났어요. 나머지는 다음 날 이어서 가져와요.")
            break
        continue
    print("OK" if not d.get("partial") else "일부만", mo, r, g, len(d["items"]), "· 검색 구간", d.get("searched"), "· 사용량", S.quota_used())
    if not d.get("cached"):
        done.append((mo, r, g, d))
    if d.get("partial"):
        break

# 4.5) 기획용 표시(2026-12-08 · 할당량 0 · 이미 받은 목록만 씀)
#  gain: 하루 상승량(직전 공개 목록과 조회수 차이를 하루로 환산) · newIds: 직전 목록에 없던 영상(NEW)
#  newCh: 지난달 같은 목록에 없던 채널(새 채널) · rbx: '로블록스 애니만' 거르기(ref_channels.py 와 같은 낱말 · 어린이용 채널 뺌)
import re as _re
RBX_RE = _re.compile(r"roblox|brookhaven|obby|bloxburg|blox|rbx|로블록스|ロブロックス|roblux|piggy|doors|adopt me", _re.I)
try:
    with open(S.REF_FILE, encoding="utf-8") as fh:
        _refs = json.load(fh).get("channels", [])
except (OSError, ValueError):
    _refs = []
REF_RBX = {c["id"] for c in _refs if c.get("id") and c.get("type") == "roblox" and not c.get("kids")}
REF_KIDS = {c["id"] for c in _refs if c.get("id") and c.get("kids")}


def _prev_month(mo):
    y, m = map(int, mo.split("-"))
    return f"{y - (m == 1)}-{(m - 2) % 12 + 1:02d}"


def plan_marks(mo, r, g, d):
    name = f"{mo}_{r}" + ("" if g == "0" else f"_g{g}") + ".json"
    try:
        with open(os.path.join(restored, name), encoding="utf-8") as fh:
            prev = json.load(fh)
    except (OSError, ValueError):
        prev = None
    if prev and prev.get("fetchedAt") and d.get("fetchedAt") and prev["fetchedAt"] < d["fetchedAt"]:
        try:
            hours = (datetime.fromisoformat(d["fetchedAt"]) - datetime.fromisoformat(prev["fetchedAt"])).total_seconds() / 3600
        except ValueError:
            hours = 0
        pv = {x["id"]: x.get("views") or 0 for x in prev.get("items", [])}
        if hours >= 6:
            d["gain"] = {x["id"]: round((x["views"] - pv[x["id"]]) * 24 / hours) for x in d["items"] if x["id"] in pv}
            d["gainHours"] = round(hours)
        d["newIds"] = [x["id"] for x in d["items"] if x["id"] not in pv]
    # 같은 목록을 다시 받지 않은 날은 직전 값(gain · newIds)을 그대로 둠
    last = load_cache(_prev_month(mo), r, g)
    if last and last.get("items"):
        old = {x.get("channelId") for x in last["items"]}
        d["newCh"] = sorted({x.get("channelId") for x in d["items"] if x.get("channelId") and x.get("channelId") not in old})
    end = month_end(mo)  # 마감: 달이 끝난 뒤 3일째(한국시간 0시) 이후에 다시 읽은 조회수(2026-12-08)
    if fetched(d) >= end + timedelta(days=2) and not d.get("partial"):
        d["closed"] = True
    d["rbx"] = [x["id"] for x in d["items"] if x.get("channelId") not in REF_KIDS and (
        x.get("channelId") in REF_RBX or RBX_RE.search(x.get("title", "") + " " + " ".join(x.get("tags") or [])))]
    return d


# 4.6) 놓침률 기록(2026-12-08 · 할당량 0 · 공개 저장소 data/miss_log.json · 숫자만, 영상 · 채널 이름 없음)
#  via: TOP 100 이 처음 찾은 길별 개수(s 검색 · t 인기 급상승 · x 7개 탭 밖 나라 급상승(전 세계만 · 12/14) · r 기준 채널 새 영상 · c 큰 채널 새 영상 · p 예전 후보(길 모름))
#  searchMiss: 길을 아는 TOP 100 가운데 검색이 아닌 길로만 처음 들어온 비율(%) = 검색만 썼다면 놓쳤을 몫
#  trend: 그날 인기 급상승에 있던 그 달 · 그 탭 영상 수 · trendInTop: 그중 TOP 100 에 든 수 · threshold: 100위 조회수
#  known: 길을 아는 TOP 100 수(옛 목록은 p 가 많고, 모든 구간 검색을 몇 번 거치면 줄어요)
LOG = os.path.join(out, "data", "miss_log.json")
try:
    with open(LOG, encoding="utf-8") as fh:
        mlog = json.load(fh)
except (OSError, ValueError):
    mlog = {"about": "월별 인기 영상 놓침률 기록(build_site.py 4.6) · 숫자만", "rows": []}
for mo, r, g, d in done:
    items = d.get("items", [])
    via = d.get("via") or {}
    cnt = {}
    for x in items:
        k = via.get(x["id"], "p")
        cnt[k] = cnt.get(k, 0) + 1
    known = sum(v for k, v in cnt.items() if k != "p")
    tr = {x["id"]: x["views"] for x in items}
    th = items[-1]["views"] if len(items) >= S.TOP_N else 0
    lo, hi = S.month_range(mo)
    tids = set()
    for rr in ([x for x in S.REGIONS if x != "ALL"] if r == "ALL" else [r]):
        tids |= {row[0] for row in (S._extra_load().get("trend", {}).get(rr) or []) if lo <= row[1] < hi and S._trend_ok(row, g)}
    mlog["rows"].append({
        "at": d.get("fetchedAt", "")[:16], "list": f"{mo}_{r}" + ("" if g == "0" else f"_g{g}"),
        # searchMiss(12/14 고침): 모든 구간 검색 날만 = TOP 100 중 이번 검색이 못 찾은 비율 · 짧은 검색 날은 None
        #  (옛 계산은 12/8 전부터 있던 후보가 급상승 · 채널 길로 먼저 적혀 부풀었음 → viaMiss 로 남김)
        "top": len(items), "via": cnt,
        "searchMiss": round(100 - 100 * d["searchHit"] / len(items), 1) if items and "searchHit" in d else None,
        "viaMiss": round(100 * (known - cnt.get("s", 0)) / known, 1) if known else None,
        "known": known, "trend": len(tids), "trendInTop": len(tids & set(tr)),
        "full": d.get("fullAt") == d.get("fetchedAt"), "partial": bool(d.get("partial")), "threshold": th})
cut = (now - timedelta(days=90)).isoformat()[:10]
mlog["rows"] = [x for x in mlog["rows"] if x.get("at", "") >= cut]
mlog["updated"] = now.isoformat()[:16]
os.makedirs(os.path.dirname(LOG), exist_ok=True)
with open(LOG, "w", encoding="utf-8") as fh:
    json.dump(mlog, fh, ensure_ascii=False, indent=0)
print("놓침률 기록", len(done), "줄 · 검색 놓침(%)", [x["searchMiss"] for x in mlog["rows"][-len(done):]] if done else "-")

# 4.5) 채널 구독자 수(2026-12-15 · 총괄 승인 · 대시보드 '숨은 아웃라이어 · N배' 배지용 · 전용 키 안)
#  줄마다 subscribers(숨김 채널은 null) · subsAt(읽은 날). 이미 공개된 값은 다시 쓰고, 처음 보는 채널 +
#  이번 달 · 지난달 목록의 채널 중 3일 지난 것만 channels.list(50곳당 1단위)로 읽음. 한도(MAX_UNITS)를 넘기면 거기서 멈춤.
SUBS_REFRESH_D = 3


def fill_subscribers(lists):
    known = {}
    for f in glob.glob(os.path.join(restored, "*.json")):
        try:
            with open(f, encoding="utf-8") as fh:
                its = json.load(fh).get("items", [])
        except (OSError, ValueError, AttributeError):
            continue
        for it in its if isinstance(its, list) else []:
            c, at = it.get("channelId"), it.get("subsAt")
            if c and at and at > known.get(c, (None, ""))[1]:
                known[c] = (it.get("subscribers"), at)
    for _mo, d in lists:
        for it in d.get("items", []) + (d.get("recent") or []):
            c, at = it.get("channelId"), it.get("subsAt")
            if c and at and at > known.get(c, (None, ""))[1]:
                known[c] = (it.get("subscribers"), at)
    today = now.strftime("%Y-%m-%d")
    old_cut = (now - timedelta(days=SUBS_REFRESH_D)).strftime("%Y-%m-%d")
    fresh = {it.get("channelId") for mo, d in lists if mo in (cur, past[0]) for it in d.get("items", []) + (d.get("recent") or [])}
    need = []
    for _mo, d in lists:
        for it in d.get("items", []) + (d.get("recent") or []):
            c = it.get("channelId")
            if c and c not in need and (c not in known or (c in fresh and known[c][1] < old_cut)):
                need.append(c)
    need.sort(key=lambda c: (c in known, c not in fresh))  # 처음 보는 채널 → 이번 달·지난달 순
    got = 0
    for i in range(0, len(need), 50):
        if S.quota_used() + 1 > MAX_UNITS:
            break
        part = need[i:i + 50]
        try:
            v = S.yt_get("channels", {"part": "statistics", "id": ",".join(part), "maxResults": 50})
        except S.ApiError as e:
            print("구독자 수 읽기 멈춤", e.code)
            break
        S.quota_add(1)
        for x in v.get("items", []):
            st = x.get("statistics", {})
            known[x["id"]] = (None if st.get("hiddenSubscriberCount") else int(st.get("subscriberCount", 0)), today)
            got += 1
    filled = 0
    for _mo, d in lists:
        for it in d.get("items", []) + (d.get("recent") or []):
            k = known.get(it.get("channelId"))
            if k:
                it["subscribers"], it["subsAt"] = k
                filled += 1
    print("구독자 수", f"새로 읽은 채널 {got}/{len(need)} · 값 있는 줄 {filled} · 사용량 {S.quota_used()}")


# 5) 원본 파일 만들기(캐시에 있는 이번 달·지난 N개월 전부)
shutil.rmtree(plain, ignore_errors=True)
os.makedirs(plain)
months = set()
deep_have = {}  # 되짚은 달: {달: ["ALL_ganim", ...]}
_lists = []
for mo in [cur] + past + deep:
    for g in PREBUILT_GENRES:
        for r in S.REGIONS:
            d = load_cache(mo, r, g)
            if d:
                _lists.append((mo, r, g, d))
try:
    fill_subscribers([(mo, d) for mo, r, g, d in _lists])
except Exception as e:  # 구독자 수가 실패해도 목록은 그대로 올림
    print("구독자 수 건너뜀", type(e).__name__, str(e)[:120])
# 5.5) 광고를 뺀 지난 달 목록의 빈자리를 저장된 후보(pool)로 채움(12/16 총괄 승인 · 한 번만 · 합계 ≤50단위 · search.list 0)
#  지난 달(이번 달 제외) 중 광고를 빼면 100개가 안 되는 목록만 · pool 에서 목록에 없는 후보 앞 50개를 videos.list 로 읽어 그 달에 올린 것만 더함.
#  채운 목록은 d["adRefill"] 에 날짜를 적어 다시 하지 않음. 채운 영상도 아래에서 광고 기준(좋아요 숨김 · 0 = 모름)으로 거름.
REFILL_MAX = 50


def refill_ads(lists):
    used = 0
    done = []
    for mo, r, g, d in lists:
        if mo == cur or d.get("adRefill"):
            continue
        keep, ad_out = S.drop_ads(d.get("items", []))
        if not ad_out or len(keep) >= S.TOP_N:
            continue
        have = {z["id"] for z in d.get("items", [])}
        cand = [v for v in d.get("pool") or [] if v not in have][:50]
        if not cand:
            continue
        if used + 1 > REFILL_MAX or S.quota_used() + 1 > MAX_UNITS:
            break
        try:
            v = S.yt_get("videos", {"part": "snippet,statistics,contentDetails,player", "id": ",".join(cand), "maxWidth": "720"})
        except S.ApiError as e:
            print("빈자리 채우기 멈춤", e.code)
            break
        S.quota_add(1)
        used += 1
        add = []
        for x in v.get("items", []):
            sn = x.get("snippet", {})
            if (sn.get("publishedAt") or "")[:7] != mo:
                continue
            if g == "20" and S.ANIM_RE.search(sn.get("title", "") + " " + " ".join(sn.get("tags") or [])):
                continue
            add.append(S.video_item(x))
        add = S.drop_ads(add)[0]
        d["items"] = sorted(d.get("items", []) + add, key=lambda z: -z["views"])
        d["adRefill"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        done.append(f"{mo}_{r}_{g}+{len(add)}")
    print("광고 빈자리 채우기", f"{used}단위", " ".join(done))


try:
    refill_ads(_lists)
except Exception as e:  # 실패해도 목록은 그대로 올림
    print("광고 빈자리 채우기 건너뜀", type(e).__name__, str(e)[:120])
# 12/16 사용자 지시: 광고 추정은 처음부터 뺌(모든 달 · 나라 · 분류 · 우리 팀 제외 · API 0).
# 빈자리: 새로 검색한 목록은 fetch_month 가 다음 영상으로 채움 · 옛 달 '전체(ALL)' 목록은 같은 달 · 분류 다른 나라 목록의 영상으로 채움.
n_ad, short_lists = set(), []
_by_mg = {}
for mo, r, g, d in _lists:
    _by_mg.setdefault((mo, g), []).append((r, d))
for mo, r, g, d in _lists:
    try:  # 12/17 저장 전 점검: 광고 빼기에서 오류가 나도 그 목록은 원래대로 저장(새로 가져온 자료를 잃지 않음)
        d.pop("cached", None)
        its, ad_out = S.drop_ads(d.get("items", []))
        n_ad.update(z["id"] for z in ad_out)
        if ad_out:
            d["adOut"] = list(dict.fromkeys((d.get("adOut") or []) + [z["id"] for z in ad_out]))[:100]
        if r == "ALL" and len(its) < S.TOP_N:
            have = {z["id"] for z in its}
            extra = {}
            for r2, d2 in _by_mg.get((mo, g), []):
                if r2 == "ALL":
                    continue
                for z in d2.get("items", []):
                    if z["id"] not in have and (z["id"] not in extra or z["views"] > extra[z["id"]]["views"]):
                        extra[z["id"]] = z
            add = [z for z in sorted(extra.values(), key=lambda z: -z["views"]) if not S.drop_ads([z])[1]]
            its = sorted(its + [dict(z) for z in add[:S.TOP_N - len(its)]], key=lambda z: -z["views"])
        for it in its:
            it["ad_suspect"] = False
        d["items"] = its[:S.TOP_N]
        if isinstance(d.get("recent"), list):
            d["recent"] = S.drop_ads(d["recent"])[0]
        if ad_out and len(d["items"]) < S.TOP_N:
            short_lists.append(f"{mo}_{r}_{g}:{len(d['items'])}")
    except Exception as e:
        print("광고 빼기 건너뜀", mo, r, g, type(e).__name__, str(e)[:120])
    d = plan_marks(mo, r, g, d)
    with open(os.path.join(plain, f"{mo}_{r}" + ("" if g == "0" else f"_g{g}") + ".json"), "w", encoding="utf-8") as fh:
        json.dump(d, fh, ensure_ascii=False, separators=(",", ":"))
    if g == "0":
        months.add(mo)
    elif mo in deep:
        deep_have.setdefault(mo, []).append(f"{r}_g{g}")
print("광고 추정 뺌", len(n_ad), "개 영상 · 100개 못 채운 목록", len(short_lists), " ".join(short_lists[:40]))
manifest = {"regions": S.REGIONS, "genres": {k: v for k, v in S.GENRES.items() if k in PREBUILT_GENRES},
            "prebuilt": PREBUILT_GENRES, "months": sorted(months, reverse=True), "built": now.isoformat(),
            "deep": {"from": DEEP_FROM, "have": dict(sorted(deep_have.items(), reverse=True)),
                     "want": len(deep) * 8, "done": sum(len(v) for v in deep_have.values())},
            "quota": {"day": S.quota_day(), "used": S.quota_used(), "limit": MAX_UNITS}}
if MAX_UNITS == 0:  # 목록을 가져오지 않는 실행(기준채널_올리기)은 직전 자동 갱신의 사용량 · 시각을 그대로 둠
    try:
        with open(os.path.join(restored, "manifest.json"), encoding="utf-8") as fh:
            prev = json.load(fh)
        manifest["quota"], manifest["built"] = prev.get("quota", manifest["quota"]), prev.get("built", manifest["built"])
    except (OSError, ValueError):
        pass
with open(os.path.join(plain, "manifest.json"), "w", encoding="utf-8") as fh:
    json.dump(manifest, fh, ensure_ascii=False)
if os.path.exists(S.REF_FILE):  # 기준 채널 목록은 암호화해서만 공개 저장소에 둠(평문은 올리지 않음)
    shutil.copy(S.REF_FILE, os.path.join(plain, "ref_channels.json"))
print("원본 준비 완료:", manifest["months"], "오늘 사용량", S.quota_used())

# 5.9) 저장 전 점검(12/17): 저장 위치가 글자인지 · 원본 목록 수가 공개된 것보다 줄지 않았는지. 이상하면 올리지 않고 멈춤(공개된 목록 그대로).
def _n_lists(d):
    try:
        return len([f for f in os.listdir(d) if f.endswith(".json") and f.split(".")[0] not in ("manifest", "ref_channels", "explain", "outside", "miss_log")])
    except OSError:
        return 0
_bad = []
if not isinstance(OUT_DIR, str) or not OUT_DIR:
    _bad.append("저장 위치 이상")
_np, _nr = _n_lists(plain), _n_lists(restored)
if _np < _nr * 0.9:
    _bad.append(f"목록 수 줄어듦 {_np} < 공개 {_nr}")
print("저장 전 점검", "통과" if not _bad else "멈춤", f"목록 {_np} · 공개 {_nr}", " · ".join(_bad))
if _bad:
    sys.exit("멈췄어요: 저장 전 점검 실패 — 공개된 목록은 그대로예요.")
out = OUT_DIR
# 6) 암호화 + 페이지 파일
node(plain, os.path.join(out, "data"))
for f in ("index.html", "search_terms.json"):
    src = os.path.join(S.BASE, f)
    if os.path.exists(src) and os.path.abspath(src) != os.path.join(out, f):
        shutil.copy(src, os.path.join(out, f))
open(os.path.join(out, ".nojekyll"), "w").close()
# 매일 자동 실행(GitHub)이 쓸 빌드 파일도 함께 올림(키·비밀번호·캐시는 넣지 않음)
bdir = os.path.join(out, "builder")
if os.path.abspath(S.BASE) != bdir:
    os.makedirs(bdir, exist_ok=True)
    for f in ("server.py", "build_site.py", "encrypt_site.mjs", "search_terms.json"):
        shutil.copy(os.path.join(S.BASE, f), os.path.join(bdir, f))
print("암호화된 사이트 완료")
