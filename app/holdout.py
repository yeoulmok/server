"""기준 정하는 방법 검증 — 한 해 자료로 계곡별 수위 기준을 정하고, 정할 때 안 쓴 다른 해로 채점한다.

  python -u -m app.holdout                 # 2024로 정하고 2025로 채점, 그리고 반대로
  python -u -m app.holdout --valley 섬강유원지

방법 (water_stats와 같은 규칙: 주의 = max(비 없을 때 30분 상승 99.9% × 2, …), 0.05m 단위)
1. 정하는 해 자료만으로 계곡별 주의 기준을 정함
2. 채점하는 해에서 두 기준(지금 0.10m / 정한 기준)을 비교
   - 비 없을 때 울린 횟수 (헛경보)
   - 큰비 날 중 물이 실제로 불어난 날(그날 24시간 최저 대비 0.10m 이상)에 30분 상승 규칙이 울린 비율 (잡은 비율)
3. 두 해에 정한 기준이 같은지 (방법이 흔들리지 않는지)
DB·네트워크 기준값은 안 바꿈.
"""
from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from app import backtest as B
from app import water_stats as W

KST = B.KST
ROSE_M = Decimal("0.10")
OUT = Path("data/holdout/summary.csv")


@dataclass
class YearData:
    water: dict
    hourly: dict


@dataclass
class Check:
    dry_fires: int        # 비 없을 때 울림 묶음 수
    storm_rose: int       # 큰비 날 중 실제로 불어난 날
    storm_caught: int     # 그중 30분 상승 규칙이 울린 날


def fit(d: YearData) -> Decimal:
    """그 해 자료만으로 주의 기준."""
    rises = W.rises_30m(d.water)
    dry = [r for t, r in rises.items() if W.is_dry(t, d.hourly)]
    noise = W.percentile(dry, 99.9) if dry else None
    storm = [mx for mx, _ in storm_days(d)]
    return W.suggest(noise, storm)[0]["caution"]


def storm_days(d: YearData) -> list[tuple[Decimal, Decimal]]:
    """큰비 날마다 (그날 최대 30분 상승, 그날 최대 24시간 최저 대비 높이)."""
    rises = W.rises_30m(d.water)
    holds = W.hold_values(d.water)
    out = []
    for day, _ in B.pick_events(d.hourly, W.STORM_DAYS):
        s = datetime(day.year, day.month, day.day, tzinfo=KST)
        e = s + timedelta(days=1, hours=6)
        r = [v for t, v in rises.items() if s <= t < e]
        h = [v for t, v in holds.items() if s <= t < e]
        if r and h:
            out.append((max(r), max(h)))
    return out


def check(d: YearData, caution: Decimal) -> Check:
    rises = W.rises_30m(d.water)
    _, dry = W.count_fires(rises, caution, lambda t: W.is_dry(t, d.hourly))
    days = storm_days(d)
    rose = [(mx, h) for mx, h in days if h >= ROSE_M]
    return Check(dry, len(rose), sum(1 for mx, _ in rose if mx >= caution))


def _pct(k: int, n: int) -> str:
    return f"{k}/{n}" + (f" ({k / n:.0%})" if n else "")


def main(argv=None) -> None:
    import httpx

    from app import candidates as C
    from app import valleys as V

    p = argparse.ArgumentParser(prog="python -m app.holdout")
    p.add_argument("--valley")
    p.add_argument("--years", default="2024,2025", help="두 해, 쉼표로")
    a = p.parse_args(argv)
    y1, y2 = (int(y) for y in a.years.split(","))

    vs = [v for v in V.load_csv() if v.water_code and (not a.valley or a.valley in v.name)]
    seen: set[str] = set()
    vs = [v for v in vs if not (v.water_code in seen or seen.add(v.water_code))]   # 수위계 하나당 한 번
    tot = {k: [0, 0, 0, 0] for k in ("지금 0.10", "정한 기준")}   # 비 없을 때, 불어난 날, 잡은 날, 계곡 수
    same = n_fit = 0
    rows = []
    with httpx.Client(timeout=30) as c:
        stations = C.all_stations(c) if any(v.rain_source == "kma" for v in vs) else []
        cache: dict[tuple[str, int], dict] = {}
        for v in vs:
            data = {}
            for y in (y1, y2):
                hourly = {}
                for code in B.event_stations(v, stations):
                    if (code, y) not in cache:
                        cache[(code, y)] = B.hourly_rain(code, [y], c)
                    if B.has_data(cache[(code, y)]):
                        hourly = cache[(code, y)]
                        break
                data[y] = YearData(W.water_range(v.water_code, [y], c), hourly)
            if any(sum(x is not None for x in d.water.values()) < 1000 or not B.has_data(d.hourly) for d in data.values()):
                print(f"■ {v.name}: 두 해 중 자료 부족 → 건너뜀")
                continue
            f1, f2 = fit(data[y1]), fit(data[y2])
            n_fit += 1
            same += f1 == f2
            print(f"\n■ {v.name} (수위 {v.water_code})  {y1}년으로 정한 주의 {f1}m / {y2}년으로 정한 주의 {f2}m"
                  + ("  같음" if f1 == f2 else ""))
            for train, test, fitted in ((y1, y2, f1), (y2, y1, f2)):
                cur, new = check(data[test], W.CURRENT["caution"]), check(data[test], fitted)
                print(f"  {train}로 정하고 {test}로 채점 : 비 없을 때 울림 {cur.dry_fires} → {new.dry_fires}번,"
                      f" 큰비 날 잡음 {_pct(cur.storm_caught, cur.storm_rose)} → {_pct(new.storm_caught, new.storm_rose)}")
                for k, ch in (("지금 0.10", cur), ("정한 기준", new)):
                    t = tot[k]
                    t[0] += ch.dry_fires
                    t[1] += ch.storm_rose
                    t[2] += ch.storm_caught
                rows.append([v.name, v.water_code, train, test, fitted, cur.dry_fires, new.dry_fires,
                             cur.storm_rose, cur.storm_caught, new.storm_caught])

    print(f"\n수위계 {n_fit}곳 × 두 방향")
    print(f"  두 해에 정한 기준이 같은 곳 : {_pct(same, n_fit)}")
    for k, (dry, rose, caught, _) in tot.items():
        print(f"  {k:6} : 비 없을 때 울림 {dry}번, 큰비 날 30분 상승 규칙이 잡은 비율 {_pct(caught, rose)}")
    print("  (정할 때 안 쓴 해로만 채점 — 30분 상승 규칙만 본 값. 실제 경보는 비 규칙·붙잡기도 같이 울림)")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["계곡", "수위", "정한 해", "채점한 해", "정한 주의", "비없을때_지금", "비없을때_정한",
                    "불어난 큰비 날", "잡음_지금", "잡음_정한"])
        w.writerows(rows)
    print(f"CSV: {OUT}")


if __name__ == "__main__":
    main()
