"""기준 바꿔 보기 — 서버 기준(DB)은 그대로 두고, 후보 기준으로만 다시 계산해서 비교한다.

  python -u -m app.whatif                        # water_stats 제안이 지금과 다른 계곡 전부 + 수위계 빼기 후보
  python -u -m app.whatif --valley "사정동 유등천"

계곡마다 두 가지를 지금 기준 / 후보 기준으로 나란히 본다.
1. 비 없을 때 울린 횟수 (2024·2025 여름 10분 수위 전체) — 헛경보가 얼마나 줄어드나
2. 큰비 날 재현 (backtest와 같은 날) — 놓침이 생기나, 첫 주의가 늦어지나

후보 기준 = data/water_stats/summary.csv의 "제안_주의" (위험·대피는 2배·3배).
"B" 후보 = 수위계를 판정에서 빼고 비 + 예측 모델로만 (채점은 그대로 실제 수위로).
"""
from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from app import backtest as B
from app import estimate as est_mod
from app import judge as J
from app import reconstruct as R
from app import replay
from app import water_stats as W

KST = B.KST
SUMMARY = W.OUT
B_CANDIDATES = {
    "북평동 전천": "비 없을 때 0.10m 70번·붙잡기 113번 (바다 인접)",
    "건산리 탐진강": "평소 출렁임 0.13m, 비 없이 붙잡기 12번",
    "하장면 당곡천": "비 없이 0.30m 상승 4번 (값이 튐)",
}
OUT = Path("data/whatif/summary.csv")


@dataclass
class Plan:
    name: str
    caution: Decimal | None      # None이면 B(수위계 빼기)
    why: str = ""


def scaled(thresholds: list[J.Threshold], caution: Decimal) -> list[J.Threshold]:
    """수위 기준만 caution / 2배 / 3배로 바꾼 사본 (비 기준은 그대로)."""
    mult = {"caution": 1, "danger": 2, "evacuate": 3}
    return [replace(t, water_rise_m=caution * mult[t.level]) if t.level in mult else t for t in thresholds]


def b_verdict(s: B.Score) -> str:
    """수위계를 판정에서 뺐을 때 채점 : 비 + 예측 모델의 첫 주의(first_caution)로, 실제 수위는 그대로."""
    if s.rise is None:
        return s.verdict
    rose = s.rise >= B.RISE_HIT_M
    warned = s.first_caution is not None and (s.peak_at is None or s.first_caution <= s.peak_at)
    if rose:
        return "적중" if warned else "놓침"
    return "헛경보" if s.first_caution is not None else "조용"


def dry_fires(water: dict, hourly: dict, caution: Decimal) -> tuple[int, int]:
    """주의 기준 caution으로 2년 동안 울린 묶음 수 (전체, 비 없을 때)."""
    rises = W.rises_30m(water)
    return W.count_fires(rises, caution, lambda t: W.is_dry(t, hourly))


def load_plans(names: set[str] | None) -> list[Plan]:
    plans: list[Plan] = []
    with SUMMARY.open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            name = r["계곡"]
            if names and name not in names:
                continue
            if name in B_CANDIDATES:
                plans.append(Plan(name, None, B_CANDIDATES[name]))
                continue
            try:
                c = Decimal(r["제안_주의"])
            except Exception:  # noqa: BLE001
                continue
            if c != W.CURRENT["caution"]:
                plans.append(Plan(name, c, r["메모"]))
    return plans


def fetch_day(v, day: date, client):
    start = datetime(day.year, day.month, day.day, tzinfo=KST)
    end = start + timedelta(hours=23, minutes=50)
    if v.rain_source == "kma":
        from app.kma_aws import fetch_range

        series, kind = fetch_range(v.rain_code, start - R.PAD, end, client=client), J.KIND_RAIN_1H
    else:
        series, kind = replay.fetch(v.rain_code, "rainfall", start - R.PAD, end, client=client), J.KIND_RAIN_10M
    water = replay.fetch(v.water_code, "waterlevel", start - timedelta(hours=24), end, client=client)
    return series, kind, start, end, water


def _t(x) -> str:
    return f"{x:%H:%M}" if x else "-"


def main(argv=None) -> None:
    import httpx

    from app import candidates as C
    from app import valleys as V

    p = argparse.ArgumentParser(prog="python -m app.whatif", description="후보 기준으로만 다시 계산 (DB 안 바꿈)")
    p.add_argument("--valley", help="쉼표로 여러 곳")
    p.add_argument("--years", default="2024,2025")
    a = p.parse_args(argv)
    years = [int(y) for y in a.years.split(",")]
    names = {n.strip() for n in a.valley.split(",")} if a.valley else None

    plans = load_plans(names)
    by_name = {v.name: v for v in V.load_csv()}
    model = est_mod.load_model()
    rows_out, total = [], {"dry_before": 0, "dry_after": 0, "miss_before": 0, "miss_after": 0}
    print(f"후보 {len(plans)}곳 (서버 기준은 안 바꿈)")
    with httpx.Client(timeout=30) as c:
        stations = C.all_stations(c)
        rain_cache: dict[str, dict] = {}
        for pl in plans:
            v = by_name.get(pl.name)
            if v is None or not v.water_code:
                print(f"\n■ {pl.name}: 목록에 없거나 수위계 없음 → 건너뜀")
                continue
            hourly = {}
            for code in B.event_stations(v, stations):
                if code not in rain_cache:
                    rain_cache[code] = B.hourly_rain(code, years, c)
                if B.has_data(rain_cache[code]):
                    hourly = rain_cache[code]
                    break
            water_all = W.water_range(v.water_code, years, c)

            label = "수위계 빼고 비만(B)" if pl.caution is None else f"주의 0.10 → {pl.caution}m"
            print(f"\n■ {pl.name}  [{label}]  {pl.why}")
            fb = dry_fires(water_all, hourly, W.CURRENT["caution"])
            fa = (0, 0) if pl.caution is None else dry_fires(water_all, hourly, pl.caution)
            print(f"  비 없을 때 주의 울림 (2년) : {fb[1]}번 → {fa[1]}번   (전체 {fb[0]} → {fa[0]})")

            base = R.load_thresholds(v.name)
            trial = base if pl.caution is None else scaled(base, pl.caution)
            miss_b = miss_a = 0
            for day, _ in B.pick_events(hourly, 3):
                try:
                    series, kind, start, end, water = fetch_day(v, day, c)
                    sb = B.score_day(day, R.run(series, kind, start, end, base, model, water), water)
                    sa = B.score_day(day, R.run(series, kind, start, end, trial, model, water), water)
                except Exception as ex:  # noqa: BLE001
                    print(f"  {day} 재현 실패 ({type(ex).__name__})")
                    continue
                va = b_verdict(sa) if pl.caution is None else sa.verdict
                first_a = sa.first_caution if pl.caution is None else sa.with_water_first
                miss_b += sb.verdict == "놓침"
                miss_a += va == "놓침"
                mark = "" if sb.verdict == va else "   ← 바뀜"
                print(f"  {day}  실제 +{sb.rise if sb.rise is not None else '-'}m 최고 {_t(sb.peak_at)}"
                      f"  | 지금 {sb.verdict} (주의 {_t(sb.with_water_first)})  → 후보 {va} (주의 {_t(first_a)}){mark}")
                rows_out.append([pl.name, label, day, sb.rise, _t(sb.peak_at), sb.verdict, _t(sb.with_water_first),
                                 va, _t(first_a), fb[1], fa[1]])
            total["dry_before"] += fb[1]
            total["dry_after"] += fa[1]
            total["miss_before"] += miss_b
            total["miss_after"] += miss_a
            ok = miss_a <= miss_b and fa[1] < fb[1]
            print(f"  → {'바꿔도 됨' if ok else '바꾸면 안 됨' if miss_a > miss_b else '얻는 게 없음'}"
                  f" (놓침 {miss_b} → {miss_a}, 비 없을 때 울림 {fb[1]} → {fa[1]})")

    print(f"\n합계: 비 없을 때 울림 {total['dry_before']} → {total['dry_after']}번, "
          f"큰비 날 놓침 {total['miss_before']} → {total['miss_after']}번")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["계곡", "후보", "날짜", "실제 상승(m)", "수위 최고", "지금 채점", "지금 첫 주의", "후보 채점", "후보 첫 주의",
                    "비 없을 때 울림(지금)", "비 없을 때 울림(후보)"])
        w.writerows(rows_out)
    print(f"CSV: {OUT}")


if __name__ == "__main__":
    main()
