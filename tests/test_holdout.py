"""기준 정하는 방법 검증(app/holdout.py) 테스트 — 가짜 수위·강수.  실행: python tests/test_holdout.py"""

import sys
from datetime import datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import holdout as H  # noqa: E402

KST = ZoneInfo("Asia/Seoul")


def year(noise_step, storm_rise, y=2025):
    """6~7월 10분 수위: 평소엔 noise_step씩 오르내리고, 7/10 비 오는 날 storm_rise만큼 30분에 오름."""
    water, hourly = {}, {}
    t = datetime(y, 6, 1, tzinfo=KST)
    end = datetime(y, 7, 31, tzinfo=KST)
    lvl, i = D("1.00"), 0
    while t < end:
        storm = t.date() == datetime(y, 7, 10).date() and 9 <= t.hour < 14
        if storm and t.hour == 10 and t.minute in (0, 10, 20):
            lvl += storm_rise / 3
        elif not storm:
            lvl = D("1.00") + (noise_step if i % 6 < 3 else D(0))
        water[t] = lvl
        if t.minute == 0:
            hourly[t] = D("30") if storm else D("0")
        t += timedelta(minutes=10)
        i += 1
    return H.YearData(water, hourly)


def test_fit_quiet_gauge_keeps_010():
    assert H.fit(year(D("0.01"), D("0.6"))) == D("0.10")


def test_fit_noisy_gauge_raises():
    assert H.fit(year(D("0.12"), D("0.9"))) >= D("0.25")


def test_check_counts_storm_and_dry():
    d = year(D("0.01"), D("0.6"))
    ch = H.check(d, D("0.10"))
    assert ch.storm_rose == 1 and ch.storm_caught == 1 and ch.dry_fires == 0
    assert H.check(d, D("0.90")).storm_caught == 0


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
