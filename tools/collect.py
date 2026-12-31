"""충북대, 영남대, 인천대의 비교과 목록을 읽어 univ-programs/auto.json 에 저장합니다.

실행:  py tools/collect.py        (설치할 패키지 없음, 파이썬 3.9 이상)

- 로그인 없이 공개된 목록만 읽고, robots.txt 가 막으면 읽지 않습니다.
- 한 대학이 실패하면 그 대학은 지난번 결과를 그대로 두고, 끝에 실패를 알립니다(종료 코드 1).
- 자동으로 알 수 없는 내용(참여 조건, 주의할 점 등)은 tools/notes.json 에 적으면 합쳐집니다.
"""
import html
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "univ-programs" / "auto.json"
NOTES = Path(__file__).resolve().parent / "notes.json"
KST = timezone(timedelta(hours=9))
UA = "Mozilla/5.0 (compatible; univ-programs-collector)"
WAIT = 1.0  # 같은 사이트에 다시 요청하기 전에 쉬는 시간(초)
MAX_PAGES = 15

ON, OFF, MIX = "온라인", "오프라인", "혼합"
# 위에서부터 차례로 맞춰 보고 처음 맞는 분야로 정합니다
FIELDS = [
    ("자격증", r"자격증|자격 ?취득|자격 ?과정|컴퓨터활용능력|컴활|ADsP|SQLD|6 ?시그마|산업기사|기사 (?:필기|실기)|전산회계"),
    ("취업·진로", r"면접|취준|입사지원서|자기소개서|자소서|이력서|취업|채용|포트폴리오|NCS|인적성|현직자"),
    ("AI·데이터", r"(?<![A-Za-z])AI(?![A-Za-z])|인공지능|데이터|파이썬|python|GPT|코딩|알고리즘|프롬프트|자율주행"),
    ("어학", r"토익|토플|오픽|OPIc|TOEIC|영어|일본어|중국어|한국어|어학"),
    ("상담·심리", r"상담|마음|심리|대인관계|희망드림"),
    ("창업", r"창업|스타트업|특허"),
    ("취업·진로", r"직무|진로|커리어|기업|반도체|모빌리티|미래자동차|실무"),
]
FIELD_NAMES = {f for f, _ in FIELDS} | {"학습·기타"}


class Changed(Exception):
    """사이트 구조가 바뀌어 목록을 읽지 못했을 때"""


_robots = {}
_last = {}  # 사이트마다 마지막으로 요청한 때


def fetch(url, data=None):
    p = urllib.parse.urlsplit(url)
    base = f"{p.scheme}://{p.netloc}"
    if base not in _robots:
        rp = urllib.robotparser.RobotFileParser()
        try:
            text = _open(base + "/robots.txt")
            rp.parse([] if "<html" in text.lower() else text.splitlines())
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            rp.parse([])
        _robots[base] = rp
    if not _robots[base].can_fetch(UA, url):
        raise PermissionError("사이트가 자동 수집을 막았습니다(robots.txt)")
    return _open(url, data)


def _open(url, data=None):
    body = urllib.parse.urlencode(data).encode() if data else None
    host = urllib.parse.urlsplit(url).netloc
    for left in (2, 1, 0):
        time.sleep(max(0.0, _last.get(host, 0.0) + WAIT - time.monotonic()))
        try:
            req = urllib.request.Request(url, data=body, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read(5_000_000).decode(r.headers.get_content_charset() or "utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code < 500 or not left:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if not left:
                raise
        finally:
            _last[host] = time.monotonic()
        time.sleep(3)


def text(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def days(s):
    """글 속의 날짜를 모두 2027-01-05 꼴로 뽑습니다"""
    return [f"{y}-{int(m):02d}-{int(d):02d}" for y, m, d in re.findall(r"(20\d\d)[-.](\d\d?)[-.](\d\d?)", s)]


def field(title):
    return next((f for f, rx in FIELDS if re.search(rx, title, re.I if f != "AI·데이터" else 0)), "학습·기타")


def mode(title):
    if re.search(r"비대면|온라인|ZOOM|줌\b", title, re.I):
        return ON
    return OFF if re.search(r"대면|견학|탐방|캠프\b.*박", title) else None


def item(title, apply, run=None, count=None, **more):
    p = {"t": title, "f": field(title), "a": apply}
    if run:
        p["e"] = run
    if count and count[1] > 0:
        p["n"] = count
    m = more.pop("m", None) or mode(title)
    if m:
        p["m"] = m
    p.update({k: v for k, v in more.items() if v})
    return p


# ---------------------------------------------------------------- 충북대
def chungbuk():
    url = "https://cieat.chungbuk.ac.kr/ncrProgramAppl/a/m/getProgramApplListAjax.do"
    seen, out = set(), []
    for page in range(1, MAX_PAGES + 1):
        t = fetch(url, {"pageIndex": page, "ablityCategory": "ALL", "listType": "CARD", "sortType": "npiReqEndDate"})
        cards = re.split(r'<(?:div|li)[^>]*class="[^"]*program_lisbox', t)[1:]
        fresh = 0
        for c in cards:
            key = re.search(r'data-param1="(NCR\d+)"', c)
            name = re.search(r"<dt>(.*?)</dt>", c, re.S)
            when = re.search(r"모집기간</span>\s*<span>(.*?)</span>", c, re.S)
            if not (key and name and when):
                raise Changed("프로그램 카드의 모양이 바뀌었습니다")
            if key[1] in seen:
                continue
            seen.add(key[1])
            fresh += 1
            ap = re.findall(r"(20\d\d-\d\d-\d\d)(?:\s*(\d\d?)시)?", text(when[1]))
            if len(ap) != 2:
                continue
            (s, sh), (e, eh) = ap
            start = s if not sh or int(sh) == 0 else f"{s}T{int(sh):02d}:00"
            end = e if not eh or int(eh) == 24 else f"{e}T{int(eh):02d}:00"
            run = re.search(r"활동기간</span>\s*<span>(.*?)</span>", c, re.S)
            run = days(run[1]) if run else []
            n = re.search(r"([\d,]*)명\s*/\s*([\d,]+)명", text(c))  # 신청자가 없으면 앞 칸이 비어 있습니다
            title = re.sub(r"<strong>.*?</strong>", "", name[1], flags=re.S)
            title = re.sub(r"^\[국립대학육성사업\]\s*", "", text(title))
            out.append(item(title, [start, end], run[:2] if len(run) == 2 else None,
                            [int(x.replace(",", "") or 0) for x in n.groups()] if n else None))
        if not cards or not fresh:
            break
        # 마감일이 늦은 것부터/빠른 것부터 어느 쪽이든, 모두 지난 쪽이 나오면 멈춥니다
        if page > 1 and all(closed(p) for p in out[-fresh:]):
            break
    if not seen:
        raise Changed("프로그램을 하나도 찾지 못했습니다")
    return out


# ---------------------------------------------------------------- 영남대
def yeungnam():
    base = "https://join.yu.ac.kr/front_new/index.php?g_page=program&m_page=program01"
    t = fetch(base + "&programIng=in")
    total = re.search(r'total_num">전체 <span class="red">(\d+)<', t)
    cards = re.split(r'<div class="program_con[ "]', t)[1:]
    if not total or (int(total[1]) and not cards):
        raise Changed("목록의 모양이 바뀌었습니다")
    if len(cards) < int(total[1]):
        raise Changed(f"{total[1]}개 중 {len(cards)}개만 보입니다. 다음 쪽이 생겼는지 확인하세요")
    out = []
    for c in cards:
        idx, name = re.search(r"P_IDX=(\d+)", c), re.search(r'pro_title">(.*?)</p>', c, re.S)
        if not (idx and name):
            raise Changed("프로그램 칸의 모양이 바뀌었습니다")
        # 정원이 없는 글은 일정 안내나 정책 홍보여서 뺍니다
        cap = re.search(r"모집인원\s*:\s*(\d+)명\s*/\s*(\d+)명", text(c))
        if not cap or max(map(int, cap.groups())) == 0:
            continue
        u = f"{base}&act=view.new&P_IDX={idx[1]}"
        d = fetch(u)
        ap = re.search(r"접수기간 :</strong>\s*(\S+) (\d\d:\d\d) ~ (\S+) (\d\d:\d\d)", d)
        if not ap:
            raise Changed("상세 화면의 모양이 바뀌었습니다")
        end = f"{ap[3]}T{ap[4]}"
        place = re.search(r"장소 :</strong>(.*?)</li>", d, re.S)
        slots = re.findall(r'class="P_Date"[^>]*>(.*?)</li>', d, re.S)
        run = sorted(x for s in slots for x in days(s))
        cnt = {k: json.loads(v) for k, v in re.findall(r"var (P_\w+Json) = (\{.*?\});", d)}
        nums = [list(map(int, v.split("||"))) for k in ("P_CntJson", "P_OCntJson") for v in cnt.get(k, {}).values()
                if re.fullmatch(r"\d+\|\|\d+", v)]
        off, on = ("Y" in cnt.get(k, {}).values() for k in ("P_OfflineJson", "P_OnlineJson"))
        tel = re.search(r"문의\D{0,30}(0\d{1,2}-\d{3,4}-\d{4})", text(d[d.find("detail_cont"):]))
        out.append(item(text(name[1]), [f"{ap[1]}T{ap[2]}", end], [run[0], run[-1]] if run else None,
                        [sum(x[0] for x in nums), sum(x[1] for x in nums)] if nums else None,
                        m=MIX if on and off else ON if on else OFF if off else None,
                        h=text(place[1])[:60] if place else None, p=tel and tel[1], u=u))
    return out


# ---------------------------------------------------------------- 인천대
def incheon():
    url = "https://job.inu.ac.kr/job/11783/subview.do"
    out, rows_seen = [], 0
    for page in range(1, MAX_PAGES + 1):
        t = fetch(f"{url}?page={page}")
        rows = [r for r in re.findall(r"<tr>(.*?)</tr>", t, re.S) if "encSddpbSeq" in r]
        live = 0
        for r in rows:
            td = [text(x) for x in re.findall(r"<td[^>]*>(.*?)</td>", r, re.S)]
            if len(td) != 7:
                raise Changed("표의 칸 수가 바뀌었습니다")
            state, _, title, ap, run, cap, cnt = td
            rows_seen += 1
            if state in ("종료", "마감"):
                continue
            live += 1
            ap, run = days(ap), days(run)
            if len(ap) != 2:
                continue
            shut = "모집 마감" in title or "모집마감" in title
            title = re.sub(r"[★☆]+[^★☆]*(?:모집|마감)[^★☆]*[★☆]+", "", title)
            title = re.sub(r"^\s*자격증\s*[ㆍ·]\s*업무스킬 교육_", "", title)
            title = re.sub(r"\s+", " ", re.sub(r"[★☆]", "", title).replace("_", ": ")).strip()
            nums = [int(cnt), int(cap)] if cnt.isdigit() and cap.isdigit() else None
            out.append(item(title, ap, run if len(run) == 2 else None, nums, full=1 if shut else None))
        if not rows or not live:  # 모집 중인 것이 먼저 나옵니다
            break
    if not rows_seen:
        raise Changed("프로그램을 하나도 찾지 못했습니다")
    return out


SOURCES = {"충북대": chungbuk, "영남대": yeungnam, "인천대": incheon}


def closed(p):
    end = p["a"][1]
    end = datetime.fromisoformat(end if "T" in end else end + "T23:59").replace(tzinfo=KST)
    return end < datetime.now(KST)


def add_notes(school, items, notes):
    flat = lambda s: re.sub(r"\s+", "", s).lower()
    for n in notes:
        if n["s"] != school:
            continue
        for p in items:
            if flat(n["has"]) in flat(p["t"]):
                p.update({k: v for k, v in n.items() if k not in ("s", "has")})


def check(p):
    for d in p["a"] + p.get("e", []):
        datetime.fromisoformat(d)
    if not p["t"] or p["f"] not in FIELD_NAMES or not p.get("u", "https://").startswith("https://"):
        raise ValueError(f"값이 이상합니다: {p}")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    old = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    notes = json.loads(NOTES.read_text(encoding="utf-8")) if NOTES.exists() else []
    result, failed = {}, []
    pool = ThreadPoolExecutor(len(SOURCES))  # 서로 다른 사이트라 동시에 읽습니다
    jobs = {school: pool.submit(read) for school, read in SOURCES.items()}
    for school, job in jobs.items():
        try:
            items = [p for p in job.result() if not closed(p)]
            add_notes(school, items, notes)
            for p in items:
                check(p)
            items.sort(key=lambda p: (p["a"][1], p["t"]))
            result[school] = {"checked": datetime.now(KST).strftime("%Y-%m-%d"), "items": items}
            print(f"{school}: {len(items)}개")
        except Exception as e:  # 한 곳이 실패해도 나머지는 계속합니다
            failed.append(school)
            if school in old:
                result[school] = old[school]
            print(f"{school}: 실패 - {type(e).__name__}: {e}"
                  + (f" ({old[school]['checked']} 결과를 그대로 둡니다)" if school in old else ""))
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    tmp.replace(OUT)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
