"""여러 대학의 비교과 목록을 읽어 univ-programs/auto.json 에 저장합니다. 읽는 대학은 아래 SOURCES 에 있습니다.

실행:  py tools/collect.py        (설치할 패키지 없음, 파이썬 3.9 이상)

- 로그인 없이 공개된 목록만 읽고, robots.txt 가 막으면 읽지 않습니다.
- 한 대학이 실패하면 그 대학은 지난번 결과를 그대로 두고, 끝에 실패를 알립니다(종료 코드 1).
- 자동으로 알 수 없는 내용(참여 조건, 주의할 점 등)은 tools/notes.json 에 적으면 합쳐집니다.
"""
import html
import http.cookiejar
import json
import re
import ssl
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
    ("취업·진로", r"면접|취준|입사지원서|자기소개서|자소서|이력서|서류|취업|채용|포트폴리오|NCS|인적성|현직자"),
    ("AI·데이터", r"(?<![A-Za-z])AI(?![A-Za-z])|인공지능|데이터|파이썬|[Pp]ython|PYTHON|제미나이|Gemini|클로드|GPT|코딩|알고리즘|프롬프트|자율주행"),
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
_ssl = ssl.create_default_context()
_chain = Path(__file__).resolve().parent / "chain.pem"  # 인증서 일부를 빠뜨리고 보내는 사이트(경상국립대)용. 보안 검사는 그대로 합니다
if _chain.exists():
    _ssl.load_verify_locations(_chain)
_web = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
                                   urllib.request.HTTPSHandler(context=_ssl))


def fetch(url, data=None, headers=None):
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
    return _open(url, data, headers)


def _open(url, data=None, headers=None):
    body = urllib.parse.urlencode(data).encode() if data else None
    host = urllib.parse.urlsplit(url).netloc
    for left in (2, 1, 0):
        time.sleep(max(0.0, _last.get(host, 0.0) + WAIT - time.monotonic()))
        try:
            req = urllib.request.Request(url, data=body, headers={"User-Agent": UA, **(headers or {})})
            with _web.open(req, timeout=30) as r:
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


def span(s):
    """'2026.12.30 00:00 ~ 2027.01.18 23:59' 같은 신청기간을 [시작, 마감]으로 바꿉니다"""
    d = re.findall(r"(20\d\d)[-.](\d\d?)[-.](\d\d?)\.?(?:\s*\([월화수목금토일]\))?(?:\s+(\d\d:\d\d))?", s)
    if len(d) != 2:
        return None
    a, b = (f"{y}-{int(m):02d}-{int(n):02d}" + (f"T{t}" if t else "") for y, m, n, t in d)
    return [a.removesuffix("T00:00"), b]


def runs(s):
    """교육기간. 끝나는 날이 시작보다 빠르면 원문의 오타이므로 비워 둡니다"""
    d = days(s)
    return d if len(d) == 2 and d[0] <= d[1] else None


def num(s):
    return int(re.sub(r"\D", "", s) or 0)


def plain(t):
    return re.sub(r"<!--.*?-->", "", t, flags=re.S)


def dd(card, name):
    """<dt>이름</dt><dd>값</dd> 에서 값을 꺼냅니다"""
    m = re.search(rf"<dt>\s*(?:<b>)?\s*{name}\s*(?:</b>)?[^<]*</dt>\s*<dd[^>]*>(.*?)</dd>", card, re.S)
    return text(m[1]) if m else ""


def tidy(t):
    """제목 앞뒤의 그림 문자와 별표를 지웁니다"""
    t = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D]", "", t)
    return re.sub(r"\s+", " ", re.sub(r"^[\s*]+", "", t)).strip()


GRAD = "대학원생 대상입니다."


def field(title):
    return next((f for f, rx in FIELDS if re.search(rx, title, re.I if f != "AI·데이터" else 0)), "학습·기타")


def mode(title):
    if re.search(r"온라인.{0,6}(?<!비)(?:대면|오프라인)|오프라인.{0,6}온라인", title):
        return MIX
    if re.search(r"비대면|온라인|ZOOM|줌\b", title, re.I):
        return ON
    return OFF if re.search(r"대면|견학|탐방|캠프\b.*박", title) else None


def item(title, apply, run=None, count=None, **more):
    p = {"t": title, "f": field(title), "a": apply}
    if run:
        p["e"] = run
    if count and count[1] > 0:
        p["n"] = count
    m = more.pop("m", None) or mode(title) or mode(more.get("h") or "")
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


# ---------------------------------------------------------------- 서울대
def snu():
    url = "https://extra.snu.ac.kr/ptfol/pgm/index.do?currentPageNo="
    out, seen = [], set()
    for page in range(1, MAX_PAGES + 1):
        cards = re.split(r'class="lica_gp"', plain(fetch(url + str(page))))[1:]
        live = 0
        for c in cards:
            key = re.search(r"global\.write\('(\w+)'", c)
            name = re.search(r'class="tit ellipsis"[^>]*>(.*?)</a>', c, re.S)
            state = re.search(r'class="label_box">(.*?)</div>', c, re.S)
            if not (key and name and state and "신청기간" in c):
                raise Changed("프로그램 칸의 모양이 바뀌었습니다")
            if key[1] in seen:
                continue
            seen.add(key[1])
            ap = span(dd(c, "신청기간"))
            if not ap or not re.search("모집중|모집대기|마감임박", state[1]):
                continue
            live += 1
            n = {k: num(v) for v, k in re.findall(r"<strong[^>]*>([\d,]*)</strong><span[^>]*>(신청|정원)</span>", c)}
            who, how = dd(c, "신청신분"), dd(c, "운영방식")
            out.append(item(tidy(text(name[1])), ap, runs(dd(c, "활동기간")), [n.get("신청", 0), n.get("정원", 0)],
                            m=MIX if "온라인" in how and "오프라인" in how.replace("온라인", "", 1) or "혼합" in how or "병행" in how
                            else OFF if "오프라인" in how else ON if "온라인" in how else None,
                            w=GRAD if re.search("석사|박사", who) and "학사" not in who and "학부" not in who else None))
        if not live:
            break
    if not seen:
        raise Changed("프로그램을 하나도 찾지 못했습니다")
    return out


# ---------------------------------------------------------------- 고려대
def korea():
    base = "https://kuchive.korea.ac.kr/ptfol/imng/icmpNsbjtPgm/5a2da4784090946376d0733cab816f04/findIcmpNsbjtPgmList.do"
    out, seen = [], set()
    for page in range(1, MAX_PAGES + 1):
        cards = re.split(r'class="cont_box"', plain(fetch(f"{base}?paginationInfo.currentPageNo={page}")))[1:]
        fresh = 0
        for c in cards:
            key = re.search(r'"encSddpbSeq":"(\w+)"', c)
            name = re.search(r'class="tit ellipsis[^>]*>(.*?)</a>', c, re.S)
            if not (key and name and "신청기간" in c):
                continue
            if key[1] in seen:
                continue
            seen.add(key[1])
            ap = span(dd(c, "신청기간"))
            if not ap:
                continue
            p = item(tidy(text(name[1])), ap, runs(dd(c, "운영기간")), [num(dd(c, "신청자")), num(dd(c, "모집정원"))],
                     w=GRAD if "대학원" in dd(c, "신청대상") and "학부" not in dd(c, "신청대상") else None)
            fresh += not closed(p)
            out.append(p)
        if not fresh:
            break
    if not seen:
        raise Changed("프로그램을 하나도 찾지 못했습니다")
    return out


# ---------------------------------------------------------------- 한국외대
def hufs():
    base = "https://job.hufs.ac.kr/job/imng/icmpNsbjtPgm/findIcmpNsbjtPgmList.do"
    out, seen = [], set()
    for page in range(1, MAX_PAGES + 1):
        cards = re.split(r'class="t_img_w"', plain(fetch(f"{base}?paginationInfo.currentPageNo={page}")))[1:]
        fresh = 0
        for c in cards:
            key = re.search(r'"encSddpbSeq":"(\w+)"', c)
            name = re.search(r'class="text02"><a[^>]*>(.*?)</a>', c, re.S)
            if not (key and name and "신청기간" in c):
                raise Changed("프로그램 칸의 모양이 바뀌었습니다")
            if key[1] in seen:
                continue
            seen.add(key[1])
            ap = span(dd(c, "신청기간"))
            if not ap:
                continue
            n = {k: num(v) for k, v in re.findall(r"<b>(신청자|모집정원)</b>\s*:\s*<strong>([\d,]*)</strong>", c)}
            p = item(tidy(text(name[1])), ap, runs(dd(c, "교육기간")), [n.get("신청자", 0), n.get("모집정원", 0)],
                     u=base.replace("PgmList", "PgmInfo") + "?encSddpbSeq=" + key[1])
            out.append(p)
            if closed(p):
                continue
            fresh += 1
            place = re.search(r"교육장소/강사 (.*?)\s*/", text(plain(fetch(p["u"]))))  # 목록에는 장소가 없습니다
            if place and place[1]:
                p["h"] = place[1][:60]
                if mode(place[1]):
                    p["m"] = mode(place[1])
        if not fresh:  # 모집 중인 것이 먼저 나옵니다
            break
    if not seen:
        raise Changed("프로그램을 하나도 찾지 못했습니다")
    return out


# ---------------------------------------------------------------- 숭실대
def soongsil():
    t = fetch("https://job.ssu.ac.kr/service/careerProgram/careerProgramList.do")
    try:
        rows = json.loads(t)["list"]
    except (ValueError, KeyError, TypeError):
        raise Changed("목록의 형식이 바뀌었습니다") from None
    if not rows:
        raise Changed("프로그램을 하나도 찾지 못했습니다")
    out = []
    for r in rows:
        ap = span(f"{r['aplFrDt']} ~ {r['aplToDt']}")
        if not ap or r["applyChk"] == "종료":
            continue
        who = r.get("userCdCmnSub") or ""
        out.append(item(tidy(text(r["pgmNm"])), ap, runs(f"{r['eduFrDt']} ~ {r['eduToDt']}"), [r["aplCount"] or 0, r["pcapy"] or 0],
                        to="only" if who == "학생" else None,
                        w="신청 화면에 ‘마감’으로 표시되어 있습니다." if r["applyChk"] == "마감" else None))
    if rows and not any(r["applyChk"] == "종료" for r in rows):
        raise Changed("첫 쪽이 모두 모집 중입니다. 다음 쪽이 있는지 확인하세요")
    return out


# ---------------------------------------------------------------- 서울과기대
def seoultech():
    base = "https://job.seoultech.ac.kr/program/education/"
    out, seen = [], set()
    for page in range(1, 6):
        cards = re.split(r'<div class="item">', plain(fetch(f"{base}?page={page}&size=100")))[1:]
        live = 0
        for c in cards:
            idx = re.search(r"idx=(\d+)", c)
            name = re.search(r'class="title"><a[^>]*>(.*?)</a>', c, re.S)
            ap = re.search(r"신청기간 :(.*?)</span>", c, re.S)
            n = re.search(r"신청\(대기\).*?(\d+)\((\d+)\).*?모집정원.*?(\d+)", text(c))
            if not (idx and name and ap and n):
                raise Changed("프로그램 칸의 모양이 바뀌었습니다")
            if idx[1] in seen:
                continue
            seen.add(idx[1])
            ap, state = span(ap[1]), text(c).split()[-1]
            if not ap or state in ("종료", "마감"):
                continue
            live += 1
            run = re.search(r"교육기간 :(.*?)</span>", c, re.S)
            title = tidy(text(name[1]))
            full = "(마감)" in title
            out.append(item(title.replace("(마감)", "").strip(), ap, runs(run[1]) if run else None,
                            None if full else [int(n[1]), int(n[3])], full=1 if full else None, u=f"{base}?do=view&idx={idx[1]}"))
        if not live:  # 모집 중인 것이 먼저 나옵니다
            break
    if not seen:
        raise Changed("프로그램을 하나도 찾지 못했습니다")
    return out


# ---------------------------------------------------------------- 대진대, 한밭대 (같은 프로그램을 씁니다)
def ncr(host, form, pages):
    """form 은 목록 화면이 보내는 값, pages(전체 쪽수) 는 읽을 쪽 번호를 돌려줍니다"""
    url = f"https://{host}/ncrProgramAppl/a/m/getProgramApplListAjax.do"
    read = lambda n: plain(fetch(url, {"menu": "applList", "listType": "card", **form, "pageIndex": n}))
    first = read(1)
    total = re.search(r"Total</span>\s*([\d,]+)", first)
    per = len(re.findall(r'class="program_cardtype"', first))
    if not total or not per:
        raise Changed("목록의 모양이 바뀌었습니다")
    out, seen = [], set()
    for n in pages(-(-num(total[1]) // per)):
        for c in re.split(r'class="program_cardtype"', first if n == 1 else read(n))[1:]:
            key = re.search(r"fnGetProgramDetail\('(\w+)', '\w*', '([^']*)'", c)
            name = re.search(r"<dt>(.*?)</dt>", c, re.S)
            get = lambda k: (lambda m: text(m[1]) if m else "")(re.search(rf"<strong[^>]*>{k}</strong>(.*?)</dd>", c, re.S))
            if not (key and name and get("모집기간")):
                raise Changed("프로그램 카드의 모양이 바뀌었습니다")
            if key[1] in seen:
                continue
            seen.add(key[1])
            ap = span(get("모집기간"))
            if not ap or key[2] in ("운영종료", "운영중"):
                continue
            who = get("대상학적")
            cnt = re.search(r'progress_bartxt">\s*([\d,]*)\s*/\s*([\d,]+)명', c)
            out.append(item(tidy(text(name[1])), ap, runs(get("운영기간")), [num(cnt[1]), num(cnt[2])] if cnt else None,
                            to=None if not who or "지역청년" in who else "only",
                            full=1 if key[2] in ("신청마감", "대기신청") else None,
                            w=" ".join(x for x in ("지역청년도 신청할 수 있습니다." if "지역청년" in who else "",
                                                   "대기 신청을 받고 있습니다." if key[2] == "대기신청" else "") if x)))
    return out


def daejin():
    form = dict.fromkeys(("npiGradYn", "checkall_flag", "npiSubject", "npiYear", "npiAreaCd", "checkColShreg", "npiKeyId",
                          "npiStateDbCd", "npiStateDbNm", "encryptVal"), "") | {"viewType": "INSERT"}
    return ncr("job.daejin.ac.kr", form, lambda last: range(1, min(last, 8) + 1))


def hanbat():
    # 새로 올린 것이 맨 뒤에 붙습니다
    return ncr("job.hanbat.ac.kr", {"type": "client"}, lambda last: sorted({1, *range(max(1, last - 6), last + 1)}))


# ---------------------------------------------------------------- 울산대
def ulsan():
    site = "https://ustep.ulsan.ac.kr"
    tok = re.search(r'name="csrf-token" content="([^"]+)"', fetch(site + "/home/sub/prog-list"))
    if not tok:
        raise Changed("목록 화면의 모양이 바뀌었습니다")
    out, got = [], 0
    for page in range(1, MAX_PAGES + 1):
        ask = {"CMD": "LIST", "schType": "", "schText": "", "schOption": "option1", "schSkill": "", "schMile": "", "schInterest": "N",
               "PAGE": page, "PAGESIZE": 12, "USER_NO": "", "SVR_TYPE": "REAL", "schDept": ""}
        t = fetch(site + "/controller/homeDefault", {"_spnm": "PROG_LIST", "sp_param": json.dumps(ask)}, {"X-CSRF-TOKEN": tok[1]})
        try:
            rows = json.loads(t)["list"] or []
        except (ValueError, KeyError, TypeError):
            raise Changed("목록의 형식이 바뀌었습니다") from None
        for r in rows:
            got += 1
            ap = span(r["APPLY_DATE"])
            if not ap:
                continue
            title = tidy(r["PG_NM"]) + (f": {tidy(r['SUBJECT'])}" if r.get("SUBJECT") else "")
            out.append(item(title, ap, runs(r.get("SUBJECT_DATE") or ""), [num(str(r.get("APPLY_CNT2") or 0)), num(str(r.get("APPLY_CNT") or 0))],
                            u=f"{site}/home/sub/prog-detail?MA_IDX={int(r['MA_IDX'])}&SUB_IDX={int(r['SUB_IDX'])}"))
        if not rows or got >= num(str(rows[0].get("TOT_CNT") or 0)):
            break
    if not got:
        raise Changed("프로그램을 하나도 찾지 못했습니다")
    return out


# ---------------------------------------------------------------- 한라대
def halla():
    base = "https://job.halla.ac.kr/system/xbd/board.php?bo_table=hnsprogram"
    out = []
    for tab in ("", "&dday=plan"):  # 접수 중, 접수 예정
        t = plain(fetch(base + tab))
        total = re.search(r"Total </span>(?:&nbsp;)*<span[^>]*>(\d+)", t)
        cards = re.split(r'<div id="list_subject\d+"', t)[1:]
        if not total or len(cards) < int(total[1]):
            raise Changed("목록의 모양이 바뀌었거나 다음 쪽이 생겼습니다")
        for c in cards:
            link = re.search(r'wr_id=(\d+)"[^>]*>(.*?)</a>\s*</div>', c, re.S)
            ap = re.search(r"신청접수일 :(.*?)</div>", c, re.S)
            if not (link and ap):
                raise Changed("프로그램 칸의 모양이 바뀌었습니다")
            ap = span(text(ap[1]))
            if not ap:
                continue
            get = lambda k: (lambda m: text(m[1]) if m else "")(re.search(rf"{k} :</span>\s*<span[^>]*>(.*?)</span>", c, re.S))
            who, cap = get("참여대상"), num(get("참여정원"))
            out.append(item(tidy(text(link[2])), ap, h=get("일정 및 장소")[:60],
                            to=None if not who or re.search("졸업|지역|주민|청년|누구나|일반|타", who) else "only",
                            w=" ".join(x for x in (f"참여 대상: {who}." if who else "", f"정원 {cap}명." if cap else "") if x),
                            u=f"{base}&wr_id={link[1]}"))
    return out


# ---------------------------------------------------------------- 한남대
def hannam():
    url = "https://job.hnu.kr/user/Program/pro_prm.do"
    out, seen = [], set()
    for page in range(1, MAX_PAGES + 1):
        t = plain(fetch(url, {"CURR_PAGE": page, "VIEW_SIZE": 9, "CURRENT_MENU_CODE": "MENU0034", "TOP_MENU_CODE": "MENU0005"}))
        cards = re.split(r'class="progWrapL"', t)[1:]
        live = 0
        for c in cards:
            key, name = re.search(r"fnDetail\('(\d+)'\)", c), re.search(r"<h3[^>]*>(.*?)</h3>", c, re.S)
            when = re.search(r"모집기간 (.*?) 운영일시 (\S+ \S+(?: ~ \S+ \S+)?)", text(c))
            if not (key and name and when):
                raise Changed("프로그램 칸의 모양이 바뀌었습니다")
            if key[1] in seen:
                continue
            seen.add(key[1])
            ap = span(when[1])
            if not ap:
                continue
            who = re.search(r"모집대상 (.*?) 모집기간", text(c))
            n = re.search(r"신청현황 ([\d,]+) / ([\d,]+)", text(c))
            p = item(tidy(text(name[1])), ap, runs(when[2]), [num(n[1]), num(n[2])] if n else None,
                     w=f"모집 대상: {who[1]}." if who and who[1] else None,
                     u=f"https://job.hnu.kr/user/Program/pro_prm_view.do?PRM_SEQ={key[1]}&CURRENT_MENU_CODE=MENU0034&TOP_MENU_CODE=MENU0005")
            out.append(p)
            if closed(p):
                continue
            live += 1
            place = re.search(r" 장소 (.*?) 신청최대", text(plain(fetch(p["u"]))))
            if place and place[1]:
                p["h"] = place[1][:60]
                if mode(place[1]):
                    p["m"] = mode(place[1])
        if not live:
            break
    if not seen:
        raise Changed("프로그램을 하나도 찾지 못했습니다")
    return out


# ---------------------------------------------------------------- 경상국립대
def gyeongsang():
    url = "https://career.gnu.ac.kr/application/application-list/"
    rows = [r for r in re.findall(r"<tr[^>]*>(.*?)</tr>", plain(fetch(url)), re.S) if "mode=view" in r]
    if not rows:
        raise Changed("프로그램을 하나도 찾지 못했습니다")
    out = []
    for r in rows:
        td = re.findall(r"<td[^>]*>(.*?)</td>", r, re.S)
        link = re.search(r'href="(\?mode=view[^"]+)"', r)
        if len(td) != 6 or not link:
            raise Changed("표의 칸 수가 바뀌었습니다")
        ap = span(text(td[3]))
        if ap and "마감" not in text(td[5]):
            u = url + html.unescape(link[1])
            place = re.search(r">장소</th>\s*<td[^>]*>(.*?)</td>", plain(fetch(u)), re.S)
            out.append(item(tidy(text(td[2])), ap, runs(text(td[4])), h=text(place[1])[:60] if place else None, u=u))
    return out


SOURCES = {"충북대": chungbuk, "영남대": yeungnam, "인천대": incheon, "서울대": snu, "고려대": korea, "한국외대": hufs, "숭실대": soongsil,
           "서울과기대": seoultech, "한밭대": hanbat, "울산대": ulsan, "한라대": halla, "한남대": hannam}
# 아래 두 곳은 PC에서는 읽히지만 GitHub 서버에서는 읽히지 않아 뺐습니다. 해결되면 SOURCES 로 옮기세요
# 대진대(daejin): GitHub 서버에 응답하지 않음,  경상국립대(gyeongsang): tools/chain.pem 이 있어야 함
ONLY = {"서울대", "고려대", "한국외대"}  # 그 대학 학생만 신청할 수 있다고 적어 둔 곳


def over(p):
    """신청기간은 남았는데 교육이 이미 끝난 글(지난해 글을 그대로 둔 경우)"""
    return "e" in p and p["e"][1] < datetime.now(KST).strftime("%Y-%m-%d")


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
                p.update({k: v for k, v in n.items() if k not in ("s", "has")}
                         | ({"w": f"{n['w']} {p['w']}"} if "w" in n and "w" in p else {}))  # 알아둘 점은 이어 붙입니다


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
            items = [p for p in job.result() if not closed(p) and not over(p)]
            if school in ONLY:
                items = [{"to": "only", **p} for p in items]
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
