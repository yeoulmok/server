"""수집기 동시 받기 테스트 — DB·외부 API 없이.  실행: python tests/test_collector.py"""

import sys
import threading
import time
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import httpx  # noqa: E402

from app import collector as C  # noqa: E402


def st(i, source="hrfco", kind="rainfall"):
    return C.Station(i, source, str(1000 + i), kind)


def test_fetch_all_runs_in_parallel():
    stations = [st(i) for i in range(8)]

    def slow(s):
        time.sleep(0.2)
        return [(None, s.id)]

    t0 = time.monotonic()
    out = list(C.fetch_all(stations, slow, workers=8))
    took = time.monotonic() - t0
    assert len(out) == 8 and all(exc is None for _, _, exc in out)
    assert took < 0.8, took          # 하나씩이면 1.6초


def test_one_failure_does_not_stop_others():
    stations = [st(i) for i in range(5)]

    def maybe(s):
        if s.id == 2:
            raise ValueError("자료 없음")
        return [("t", s.id)]

    out = {s.id: (rows, exc) for s, rows, exc in C.fetch_all(stations, maybe, workers=3)}
    assert set(out) == {0, 1, 2, 3, 4}
    assert out[2][0] is None and isinstance(out[2][1], ValueError)
    assert out[4] == ([("t", 4)], None)


def test_workers_limit():
    live, peak, lock = [0], [0], threading.Lock()

    def track(s):
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        time.sleep(0.05)
        with lock:
            live[0] -= 1
        return []

    list(C.fetch_all([st(i) for i in range(12)], track, workers=3))
    assert peak[0] <= 3


def test_empty():
    assert list(C.fetch_all([], lambda s: [])) == []


def test_retry_once_then_give_up(monkeypatch_sleep=None):
    calls = []
    orig = C.time.sleep
    C.time.sleep = lambda s: None
    try:
        def boom():
            calls.append(1)
            raise httpx.ReadTimeout("느림")
        try:
            C.with_retry(boom, "x")
        except RuntimeError as e:
            assert C.brief_error(e) == "ReadTimeout"
        else:
            raise AssertionError
        assert len(calls) == 1 + C.MAX_RETRIES == 2
    finally:
        C.time.sleep = orig


def test_brief_error_hides_url():
    req = httpx.Request("GET", "https://api.hrfco.go.kr/SECRETKEY/waterlevel/list/10M/1.json")
    resp = httpx.Response(500, request=req)
    err = httpx.HTTPStatusError("Server error for url https://api.hrfco.go.kr/SECRETKEY/...",
                                request=req, response=resp)
    wrapped = RuntimeError("x")
    wrapped.__cause__ = err
    msg = C.brief_error(wrapped)
    assert msg == "HTTP 500" and "SECRET" not in msg


def test_hrfco_https():
    assert C.HRFCO_BASE.startswith("https://")


def test_kma_limit_2():
    assert C.SOURCE_LIMITS["kma"] == 2


class FakeKMA:
    """지난 시간이 20분 넘게 들어간 요청은 504, 아니면 10분 간격 자료."""

    def __init__(self, fail_over_min=15):
        self.fail_over_min, self.calls = fail_over_min, []

    def get(self, url, params, timeout=None):
        from datetime import datetime
        t1 = datetime.strptime(params["tm1"], "%Y%m%d%H%M")
        t2 = datetime.strptime(params["tm2"], "%Y%m%d%H%M")
        self.calls.append((t2 - t1).seconds // 60)
        if (t2 - t1).seconds // 60 > self.fail_over_min:
            return SimpleNamespace(status_code=504, content=b"<h1>504 Gateway Time-out</h1>")
        lines = ["# YYMMDDHHMI STN WD1 WS1 WDS WSS WD10 WS10 TA RE RN-15m RN-60m"]
        t = t1
        while t <= t2:
            lines.append(f"{t:%Y%m%d%H%M} 582 0 0 0 0 0 0 1.0 0 0.0 2.5")
            t += timedelta(minutes=1)
        return SimpleNamespace(status_code=200, content="\n".join(lines).encode())


def test_kma_live_recent_window_then_fallback():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    import os
    from app import kma_aws as K
    os.environ.setdefault("KMA_KEY", "test")
    now = datetime(2026, 11, 30, 15, 37, tzinfo=ZoneInfo("Asia/Seoul"))
    ok = FakeKMA(fail_over_min=60)
    rows = K.fetch_kma_aws(ok, C.Station(3, "kma", "582", "rainfall_1h"), now)
    assert ok.calls == [20] and [t.minute for t, _ in rows] == [10, 20, 30]
    flaky = FakeKMA(fail_over_min=15)       # 20분은 504 → 10분으로 다시
    rows = K.fetch_kma_aws(flaky, C.Station(3, "kma", "582", "rainfall_1h"), now)
    assert flaky.calls == [20, 10] and [t.minute for t, _ in rows] == [20, 30]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
