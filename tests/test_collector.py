"""수집기 동시 받기 테스트 — DB·외부 API 없이.  실행: python tests/test_collector.py"""

import sys
import threading
import time
from pathlib import Path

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


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
