"""일괄 재현 결과(data/backtest/summary.csv)로 통계 근거 뽑기 — 네트워크·DB 없음.

  python -m app.stats_report                 # 화면에 표
  python -m app.stats_report --csv 경로      # 다른 결과 파일

뽑는 것
1. 사건 단위 성능 + 95% 신뢰구간 (Wilson) : 잡은 비율(탐지율), 맞춘 비율(정밀도)
2. 같은 수위계·같은 날은 한 사건으로 묶은 값 (계곡 여러 곳이 수위계를 같이 쓰면 사건이 부풀려짐)
3. 연도별 (2024 / 2025) : 해마다 비슷하면 우연이 아니라는 근거
4. 미리 알린 시간 (수위 최고 시각 - 첫 주의) : 중앙값·사분위
5. 규칙별 기여 : 비 규칙 / 수위 30분 상승 / 수위 붙잡기 중 무엇이 잡았나
6. 수위계가 없다고 치면 : A 계곡을 B 방식(비 + AI)과 비 규칙만으로 판정했을 때 성능
   → 수위계 없는 B 계곡 70곳을 얼마나 믿을 수 있는지. 채점은 실제 수위로 하니까 순환이 없음

주의 : 1~3번의 "적중"은 수위 규칙이 같은 수위계를 보고 울린 경우도 포함 → 수위 규칙 쪽은
       어느 정도 정의상 맞게 나옴. 순환 없는 성능은 6번.
"""

from __future__ import annotations

import argparse
import csv
from collections import Counter
from math import sqrt
from pathlib import Path

CSV_PATH = Path("data/backtest/summary.csv")
VALLEYS_CSV = Path(__file__).resolve().parents[1] / "db" / "valleys.csv"


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """비율 k/n의 95% 신뢰구간. 표본이 작거나 비율이 0·1 근처여도 범위를 벗어나지 않음."""
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def minutes(hhmm: str) -> int | None:
    if not hhmm or hhmm == "-":
        return None
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def rates(cnt: Counter) -> dict:
    hit, miss, fa = cnt["적중"], cnt["놓침"], cnt["헛경보"]
    return {"hit": hit, "miss": miss, "fa": fa, "quiet": cnt["조용"],
            "detect": (hit, hit + miss), "precision": (hit, hit + fa)}


def pct(k: int, n: int) -> str:
    if n == 0:
        return "-"
    lo, hi = wilson(k, n)
    return f"{k}/{n} = {k / n:.1%}  (95% 신뢰구간 {lo:.1%} ~ {hi:.1%})"


def quartiles(xs: list[int]) -> tuple[float, float, float]:
    s = sorted(xs)

    def q(p):
        i = (len(s) - 1) * p
        lo, hi = int(i), min(int(i) + 1, len(s) - 1)
        return s[lo] + (s[hi] - s[lo]) * (i - lo)
    return q(0.25), q(0.5), q(0.75)


def load(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig") as f:
        return [r for r in csv.DictReader(f) if r["분류"] == "A"]


def gauge_of() -> dict[str, str]:
    with VALLEYS_CSV.open(encoding="utf-8") as f:
        return {r["name"]: r["water_code"] for r in csv.DictReader(f)}


def dedupe(rows: list[dict], gauges: dict[str, str]) -> list[dict]:
    """같은 수위계·같은 날은 하나만 (첫 줄)."""
    seen, out = set(), []
    for r in rows:
        key = (gauges.get(r["계곡"], r["계곡"]), r["날짜"])
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    return out


def lead_times(rows: list[dict]) -> tuple[list[int], int]:
    """적중 사건의 (수위 최고 - 첫 주의) 분. 주의가 그날 00:00부터 이미 켜져 있던 건 따로 셈 (실제론 더 이름)."""
    out, already = [], 0
    for r in rows:
        if r["채점"] != "적중":
            continue
        # 첫 주의 = 비 경로(여울목 주의)와 수위 경로(비+수위 주의) 중 이른 쪽
        cands = [m for m in (minutes(r["여울목 주의"]), minutes(r["비+수위 주의"])) if m is not None]
        first, peak = (min(cands) if cands else None), minutes(r["수위 최고 시각"])
        if first is None or peak is None:
            continue
        if first == 0:
            already += 1
            continue
        if peak >= first:
            out.append(peak - first)
    return out, already


def contributions(rows: list[dict]) -> Counter:
    c = Counter()
    for r in rows:
        if r["채점"] != "적중":
            continue
        rain = r["규칙만 주의"] not in ("", "-")
        water = r["비+수위 주의"] not in ("", "-")
        hold = r["평소대비 규칙(24h최저+0.3m)"] not in ("", "-")
        c["비 규칙도 울림"] += rain
        c["비 규칙은 안 울림 → 수위 규칙이 잡음"] += (not rain) and (water or hold)
        c["붙잡기 규칙도 울림"] += hold
    return c


def score_path(rows: list[dict], col: str) -> Counter:
    """열 col의 첫 주의만으로 다시 채점. 실제로 오름(적중·놓침 사건) / 안 오름(헛경보·조용 사건)은 그대로."""
    c = Counter()
    for r in rows:
        rose = r["채점"] in ("적중", "놓침")
        first, peak = minutes(r[col]), minutes(r["수위 최고 시각"])
        warned_in_time = first is not None and (peak is None or first <= peak)
        if rose:
            c["적중" if warned_in_time else "놓침"] += 1
        else:
            c["헛경보" if first is not None else "조용"] += 1
    return c


def report_counter(cnt: Counter, title: str) -> None:
    r = rates(cnt)
    n = sum(cnt.values())
    print(f"\n[{title}]  사건 {n}번  적중 {r['hit']} / 놓침 {r['miss']} / 헛경보 {r['fa']} / 조용 {r['quiet']}")
    print(f"  잡은 비율 (실제로 오른 것 중) : {pct(*r['detect'])}")
    print(f"  맞춘 비율 (울린 것 중 진짜)   : {pct(*r['precision'])}")


def report(rows: list[dict], title: str) -> None:
    r = rates(Counter(x["채점"] for x in rows))
    print(f"\n[{title}]  사건 {len(rows)}번  적중 {r['hit']} / 놓침 {r['miss']} / 헛경보 {r['fa']} / 조용 {r['quiet']}")
    print(f"  잡은 비율 (실제로 오른 것 중) : {pct(*r['detect'])}")
    print(f"  맞춘 비율 (울린 것 중 진짜)   : {pct(*r['precision'])}")


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="python -m app.stats_report")
    p.add_argument("--csv", type=Path, default=CSV_PATH)
    a = p.parse_args(argv)

    rows = load(a.csv)
    scored = [r for r in rows if r["채점"] != "수위 자료 없음"]
    print(f"비+수위(A) 계곡 재현 {len(rows)}번, 수위 자료 있는 것 {len(scored)}번")

    report(scored, "1. 전체")
    report(dedupe(scored, gauge_of()), "2. 같은 수위계·같은 날 하나로 묶음 (독립 사건)")
    for y in ("2024", "2025"):
        report([r for r in scored if r["날짜"].startswith(y)], f"3. {y}년만")

    lt, already = lead_times(scored)
    print("\n[4. 미리 알린 시간]  수위 최고 시각 - 첫 주의")
    if lt:
        q1, med, q3 = quartiles(lt)
        print(f"  {len(lt)}번 : 중앙값 {med / 60:.1f}시간, 가운데 절반 {q1 / 60:.1f}~{q3 / 60:.1f}시간, "
              f"1시간 이상 {sum(x >= 60 for x in lt)}번 ({sum(x >= 60 for x in lt) / len(lt):.0%})")
    print(f"  그날 0시부터 이미 주의였던 적중 {already}번 (실제 미리 알린 시간은 더 김, 위에서 뺌)")

    print("\n[5. 무엇이 잡았나]  적중 사건 기준")
    for k, v in contributions(scored).items():
        print(f"  {k} : {v}번")

    indep = dedupe(scored, gauge_of())
    report_counter(score_path(indep, "여울목 주의"), "6-1. 수위계 없다고 치면 — B 방식 (비 + AI), 독립 사건")
    report_counter(score_path(indep, "규칙만 주의"), "6-2. 수위계 없다고 치면 — 비 규칙만, 독립 사건")


if __name__ == "__main__":
    main()
