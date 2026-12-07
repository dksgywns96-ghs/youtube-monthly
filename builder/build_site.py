#!/usr/bin/env python3
"""공개용 정적 사이트를 만든다(보기 전용, 사이트에 API 키 없음).
- 이미 공개된 데이터를 먼저 풀어 이어 받는다(매일 GitHub 자동 실행과 내 컴퓨터가 서로 덮어쓰지 않게).
- 이번 달 + 지난 N개월 x 7개 탭 x (전체·애니메이션) 목록을 하루 사용량 한도(MAX_UNITS) 안에서 채우고 갱신한다.
  순서: 이번 달 '전체'(하루마다) → 이번 달 '애니메이션'(이틀마다) → 아직 없거나 중간에 끊긴 지난달.
- 사용: SITE_PASSWORD=... [YOUTUBE_API_KEY=...] [MAX_UNITS=9000] [SITE_DIR=출력폴더] python3 build_site.py [개월수=6]
"""
import glob, json, os, shutil, subprocess, sys
from datetime import datetime
import server as S

os.environ["SITE_PASSWORD"] = os.environ.get("SITE_PASSWORD", "").strip()
if not os.environ["SITE_PASSWORD"]:
    sys.exit("SITE_PASSWORD 환경변수(공개 사이트 비밀번호)가 필요해요.")
n = int(sys.argv[1]) if len(sys.argv) > 1 else 6
MAX_UNITS = int(os.environ.get("MAX_UNITS", "9000"))  # 하루 10,000 중 이만큼만 씀(나머지는 내 컴퓨터 앱용)
REFRESH_HOURS = {"0": 20, "anim": 44}  # 이번 달 목록을 다시 가져오는 간격
COST = {"0": 830, "anim": 420}  # 목록 하나 가져올 때 대략 드는 사용량
PREBUILT_GENRES = list(REFRESH_HOURS)
out = os.path.abspath(os.environ.get("SITE_DIR") or os.path.join(S.BASE, "site"))
plain = os.path.join(S.BASE, "plain", "data")  # 암호화 전 원본(공개 안 됨)
def node(*a):
    if subprocess.run(["node", os.path.join(S.BASE, "encrypt_site.mjs"), *a]).returncode:
        sys.exit("멈췄어요: 공개 사이트 데이터를 열거나 저장하지 못했어요(비밀번호 확인). 사용량은 쓰지 않았고, 공개된 목록도 그대로예요.")

# 1) 이미 공개된 데이터 이어 받기(더 최근에 가져온 쪽을 남김)
restored = os.path.join(S.BASE, "plain", "restored")
shutil.rmtree(restored, ignore_errors=True)
if os.path.exists(os.path.join(out, "data", "meta.json")):
    node("--decrypt", os.path.join(out, "data"), restored)
for f in glob.glob(os.path.join(restored, "*.json")):
    name = os.path.basename(f)[:-5]
    if name == "manifest":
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


todo = []
for g in PREBUILT_GENRES:  # 이번 달: 오래된 것만 다시
    for r in S.REGIONS:
        d = load_cache(cur, r, g)
        if not d or d.get("partial") or S.data_age(d) > REFRESH_HOURS[g] * 3600:
            todo.append((cur, r, g))
for mo in past:  # 지난달: 없거나 중간에 끊긴 것만
    for g in PREBUILT_GENRES:
        for r in S.REGIONS:
            d = load_cache(mo, r, g)
            if not d or d.get("partial"):
                todo.append((mo, r, g))
print(f"가져올 목록 {len(todo)}개, 오늘 쓸 수 있는 양 {MAX_UNITS - S.quota_used()}")

# 3) 한도 안에서 가져오기
for mo, r, g in todo:
    if S.quota_used() + COST[g] > MAX_UNITS:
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
    print("OK" if not d.get("partial") else "일부만", mo, r, g, len(d["items"]))
    if d.get("partial"):
        break

# 4) 원본 파일 만들기(캐시에 있는 이번 달·지난 N개월 전부)
shutil.rmtree(plain, ignore_errors=True)
os.makedirs(plain)
months = set()
for mo in [cur] + past:
    for g in PREBUILT_GENRES:
        for r in S.REGIONS:
            d = load_cache(mo, r, g)
            if not d:
                continue
            d.pop("cached", None)
            with open(os.path.join(plain, f"{mo}_{r}" + ("" if g == "0" else f"_g{g}") + ".json"), "w", encoding="utf-8") as fh:
                json.dump(d, fh, ensure_ascii=False, separators=(",", ":"))
            if g == "0":
                months.add(mo)
manifest = {"regions": S.REGIONS, "genres": {k: v for k, v in S.GENRES.items() if k in PREBUILT_GENRES},
            "prebuilt": PREBUILT_GENRES, "months": sorted(months, reverse=True), "built": now.isoformat(),
            "quota": {"day": S.quota_day(), "used": S.quota_used()}}
with open(os.path.join(plain, "manifest.json"), "w", encoding="utf-8") as fh:
    json.dump(manifest, fh, ensure_ascii=False)
print("원본 준비 완료:", manifest["months"], "오늘 사용량", S.quota_used())

# 5) 암호화 + 페이지 파일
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
