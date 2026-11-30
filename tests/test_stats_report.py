"""통계 근거(app/stats_report.py) 테스트.  실행: python tests/test_stats_report.py"""

import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import stats_report as S  # noqa: E402


def row(name, day, verdict, first="10:00", peak="13:00", rain="10:00", water="10:00", hold="-"):
    return {"계곡": name, "분류": "A", "날짜": day, "채점": verdict, "여울목 주의": first,
            "수위 최고 시각": peak, "규칙만 주의": rain, "비+수위 주의": water, "평소대비 규칙(24h최저+0.3m)": hold}


def test_wilson():
    lo, hi = S.wilson(117, 118)
    assert round(lo, 3) == 0.954 and round(hi, 3) == 0.999
    assert S.wilson(0, 0) == (0.0, 0.0)
    lo, hi = S.wilson(10, 10)
    assert hi == 1.0 and 0.6 < lo < 0.8


def test_dedupe_same_gauge_same_day():
    rows = [row("소금강", "2025-09-17", "적중"), row("퇴곡리", "2025-09-17", "적중"), row("소금강", "2025-09-13", "적중")]
    out = S.dedupe(rows, {"소금강": "1302666", "퇴곡리": "1302666"})
    assert len(out) == 2


def test_lead_times_skip_midnight():
    rows = [row("a", "d", "적중", "10:00", "13:30"), row("b", "d", "적중", "00:00", "05:00"),
            row("c", "d", "헛경보", "10:00", "-")]
    lt, already = S.lead_times(rows)
    assert lt == [210] and already == 1
    # 비 경로는 안 울렸고 수위 경로가 09:00에 울림 → 수위 경로 시각으로
    lt, _ = S.lead_times([row("d", "d", "적중", first="-", peak="12:00", water="09:00")])
    assert lt == [180]


def test_contributions():
    rows = [row("a", "d", "적중", rain="-", water="09:00"), row("b", "d", "적중", hold="11:00")]
    c = S.contributions(rows)
    assert c["비 규칙은 안 울림 → 수위 규칙이 잡음"] == 1 and c["비 규칙도 울림"] == 1 and c["붙잡기 규칙도 울림"] == 1


def test_rates_and_quartiles():
    r = S.rates(Counter({"적중": 3, "놓침": 1, "헛경보": 2}))
    assert r["detect"] == (3, 4) and r["precision"] == (3, 5)
    assert S.quartiles([60, 120, 180]) == (90.0, 120.0, 150.0)


def test_score_path_without_gauge():
    rows = [row("a", "d", "적중", first="10:00", peak="13:00"),     # 비 경로도 제때 → 적중
            row("b", "d", "적중", first="-", peak="13:00"),         # 수위로만 잡았던 것 → 놓침
            row("c", "d", "놓침", first="14:00", peak="13:00"),     # 최고 뒤에 울림 → 놓침
            row("e", "d", "헛경보", first="09:00", peak="-"),       # 안 올랐는데 울림 → 헛경보
            row("f", "d", "조용", first="-", peak="-")]
    c = S.score_path(rows, "여울목 주의")
    assert c == {"적중": 1, "놓침": 2, "헛경보": 1, "조용": 1}


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
