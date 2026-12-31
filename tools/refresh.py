"""손으로 고치는 8개 대학(univ-programs/hand.json)의 갱신을 돕습니다. 집이나 회사 PC에서 실행합니다.

  python tools/refresh.py               대진대를 새로 읽고, 충남대·동서대의 새 공지를 보여 주고, 끝난 프로그램을 지웁니다
  python tools/refresh.py 확인 충남대    그 대학을 오늘 확인했다고 적습니다(공지를 실제로 읽은 다음에만)

아주대·성균관대·경일대·성신여대는 자동 수집을 막아 둔 곳이라 접속하지 않습니다. 받은 목록으로만 고칩니다.
"""
import json
import re
import sys
from datetime import datetime

import collect as c

HAND = c.ROOT / "univ-programs" / "hand.json"
BLOCKED = ("아주대", "성균관대", "경일대", "성신여대")
# 공지 목록 주소, 글 주소, 글 번호를 찾는 규칙
NOTICES = {
    "충남대": ("https://job.cnu.ac.kr/job/local/notice.do", "https://job.cnu.ac.kr/job/local/notice.do?mode=view&articleNo=", r"articleNo=(\d+)[^>]*>(.*?)</a>"),
    "동서대": ("https://uni.dongseo.ac.kr/job/index.php?pCode=MN3000084", "https://uni.dongseo.ac.kr/job/index.php?pCode=MN3000084&mode=view&idx=", r"idx=(\d+)[^>]*>(.*?)</a>"),
}


def save(d):
    for v in d.values():
        for p in v["items"]:
            c.check(p)
    tmp = HAND.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    tmp.replace(HAND)


def notices(school):
    """(글 번호, 제목) 목록. 새 글부터"""
    page, _, rx = NOTICES[school]
    found = {int(n): c.text(t) for n, t in re.findall(rx, c.plain(c.fetch(page)), re.S) if c.text(t)}
    if not found:
        raise c.Changed("공지 목록의 모양이 바뀌었습니다")
    return sorted(found.items(), reverse=True)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    d = json.loads(HAND.read_text(encoding="utf-8"))
    today = datetime.now(c.KST).strftime("%Y-%m-%d")
    if len(sys.argv) > 2 and sys.argv[1] == "확인":
        for s in sys.argv[2:]:
            if s in NOTICES:
                d[s]["seen"] = max(d[s].get("seen", 0), notices(s)[0][0])
            d[s]["checked"] = today
            print(f"{s}: {today} 확인으로 적었습니다")
        return save(d)

    print("[끝나서 지운 것]")
    for s, v in d.items():
        gone = [p for p in v["items"] if c.closed(p)]
        v["items"] = [p for p in v["items"] if not c.closed(p)]
        for p in gone:
            print(f"  {s}: {p['t']}")

    print("[대진대]")
    try:
        items = [p for p in c.daejin() if not c.closed(p) and not c.over(p)]
        c.add_notes("대진대", items, json.loads(c.NOTES.read_text(encoding="utf-8")))
        old = {p["t"] for p in d["대진대"]["items"]}
        d["대진대"] = {"checked": today, "items": sorted(items, key=lambda p: (p["a"][1], p["t"]))}
        print(f"  {len(items)}개를 읽었습니다. 새로 나온 것: {', '.join(p['t'] for p in items if p['t'] not in old) or '없음'}")
    except Exception as e:  # 못 읽으면 지난 내용을 둡니다
        print(f"  실패({type(e).__name__}: {e}). {d['대진대']['checked']} 내용을 그대로 둡니다")

    for s, (_, link, _) in NOTICES.items():
        print(f"[{s}] 지난번에 본 뒤 올라온 공지")
        try:
            new = [(n, t) for n, t in notices(s) if n > d[s].get("seen", 0)]
            for n, t in new:
                print(f"  {t}\n    {link}{n}")
            if not new:
                print("  없음")
        except Exception as e:
            print(f"  실패({type(e).__name__}: {e})")
    print("[호남대] 프로그램으로 접속되지 않습니다. 브라우저로 https://job.honam.ac.kr/JobProgramInfo 를 여세요")

    print("[목록을 받아야 하는 곳]")
    for s in BLOCKED:
        ends = sorted(p["a"][1][:10] for p in d[s]["items"])
        print(f"  {s}: {d[s]['checked']} 확인, 남은 것 {len(ends)}개" + (f", 마지막 마감 {ends[-1]}" if ends else ""))
    save(d)


if __name__ == "__main__":
    main()
