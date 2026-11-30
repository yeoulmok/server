"""기준 바꿔 보기(app/whatif.py) 테스트 — DB·네트워크 없이.  실행: python tests/test_whatif.py"""

import csv
import sys
import tempfile
from datetime import date, datetime
from decimal import Decimal as D
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import backtest as B  # noqa: E402
from app import judge as J  # noqa: E402
from app import whatif as WI  # noqa: E402

KST = ZoneInfo("Asia/Seoul")


def t(h, m=0):
    return datetime(2025, 7, 1, h, m, tzinfo=KST)


def test_scaled_only_water():
    base = [J.Threshold("caution", D("15"), D("0.10")), J.Threshold("danger", D("25"), D("0.20")),
            J.Threshold("evacuate", D("40"), D("0.30"))]
    out = WI.scaled(base, D("0.15"))
    assert [x.water_rise_m for x in out] == [D("0.15"), D("0.30"), D("0.45")]
    assert [x.rain_1h_mm for x in out] == [D("15"), D("25"), D("40")]
    assert base[0].water_rise_m == D("0.10")          # 원본은 그대로


def score(first, rise, peak, verdict="적중"):
    s = B.Score(date(2025, 7, 1), D("20"), first, "caution", first)
    s.rise, s.peak_at, s.verdict = rise, peak, verdict
    return s


def test_b_verdict():
    assert WI.b_verdict(score(t(10), D("0.5"), t(13))) == "적중"
    assert WI.b_verdict(score(None, D("0.5"), t(13))) == "놓침"
    assert WI.b_verdict(score(t(14), D("0.5"), t(13))) == "놓침"       # 최고 뒤에 울림
    assert WI.b_verdict(score(t(9), D("0.02"), t(13), "헛경보")) == "헛경보"
    assert WI.b_verdict(score(None, D("0.02"), t(13), "조용")) == "조용"


def test_load_plans_changed_and_b():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "summary.csv"
        with p.open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["계곡", "제안_주의", "메모"])
            w.writerow(["사정동 유등천", "0.15", "올림"])
            w.writerow(["서곡리 용수골 계곡", "0.10", "맞음"])
            w.writerow(["북평동 전천", "0.25", "어려움"])
            w.writerow(["유천리 송천", "0.05", "내림"])
        WI.SUMMARY = p
        plans = {pl.name: pl.caution for pl in WI.load_plans(None)}
    assert plans == {"사정동 유등천": D("0.15"), "북평동 전천": None, "유천리 송천": D("0.05")}


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
