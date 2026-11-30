"""관측 데이터 수집기.

stations 테이블을 읽어 source/kind별로 외부 API를 호출하고,
최근 1시간치 관측값을 observations 테이블에 upsert한다.

- run_once(): 1회 수집 (systemd timer에서 호출할 진입점)
- main():     5분 간격 반복 루프

11/30 : 계곡 126곳이 되자 한 바퀴가 409초 → 1685초까지 늘어남 (관측소를 하나씩 차례로 불러서).
        → 여러 관측소를 동시에 받기(COLLECT_WORKERS, 기본 8), 재시도 1번만, HRFCO는 https,
          계곡에 연결된 관측소만. 받기는 스레드에서, DB 저장은 한 곳(메인)에서만.

실행:  python -m app.collector          # 루프
       python -m app.collector --once   # 1회
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Callable, Iterable
from zoneinfo import ZoneInfo

import httpx
import psycopg

from app.kma_aws import fetch_kma_aws

log = logging.getLogger("collector")

KST = ZoneInfo("Asia/Seoul")

INTERVAL_SECONDS = 5 * 60
LOOKBACK = timedelta(hours=1)
MAX_RETRIES = 1          # 첫 시도 실패 후 재시도 횟수. 1시간치를 매번 다시 받으니 다음 회차가 메워 줌
RETRY_DELAY_SECONDS = 3
WORKERS = int(os.environ.get("COLLECT_WORKERS", "8"))   # 동시에 받는 관측소 수 (너무 크면 차단될 수 있음)
# 출처별 동시 요청 한도. 기상청은 8곳 동시에 부르니 37곳 중 24~33곳 실패 (11/30) → 2곳씩
SOURCE_LIMITS = {"kma": int(os.environ.get("KMA_WORKERS", "2"))}
HTTP_TIMEOUT = httpx.Timeout(15.0, connect=5.0)

HRFCO_BASE = "https://api.hrfco.go.kr"   # http는 느리고 큰 응답에서 끊김 (5단계 I)
KMA_BASE = "https://apihub.kma.go.kr/api/typ01/url"
KMA_HOURLY_PATH = "kma_sfctm3.php"          # 지상관측 시간자료(기간)
KMA_RAIN_COLUMN = os.environ.get("KMA_RAIN_COLUMN", "RN_1HR")
KMA_MISSING = {Decimal("-99.9")}

# HRFCO 응답에서 kind별 값 필드
HRFCO_VALUE_FIELD = {"waterlevel": "wl", "rainfall": "rf"}


@dataclass(frozen=True)
class Station:
    id: int
    source: str
    code: str
    kind: str


# 수집 결과 한 건: (관측시각, 값 또는 None)
Obs = tuple[datetime, Decimal | None]


# ---------------------------------------------------------------------------
# 공통 유틸
# ---------------------------------------------------------------------------

def _env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"환경변수 {name}가 비어 있음")
    return value


def _to_decimal(raw: object) -> Decimal | None:
    """빈 값·공백·'-' 등은 None. 0으로 바꾸지 않는다."""
    if raw is None:
        return None
    text = str(raw).strip()
    if text in ("", "-", "--", "null", "None"):
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def _floor_minutes(dt: datetime, step: int) -> datetime:
    return dt.replace(minute=dt.minute - dt.minute % step, second=0, microsecond=0)


def with_retry(fn: Callable[[], list[Obs]], label: str) -> list[Obs]:
    """fn을 실행하고 실패하면 RETRY_DELAY_SECONDS 간격으로 MAX_RETRIES번 재시도."""
    last_exc: Exception | None = None
    for attempt in range(1 + MAX_RETRIES):
        try:
            return fn()
        except Exception as exc:  # 네트워크·파싱 오류 모두 재시도 대상
            last_exc = exc
            if attempt < MAX_RETRIES:
                log.warning("%s 실패 (%d/%d): %s — %ds 후 재시도",
                            label, attempt + 1, 1 + MAX_RETRIES, brief_error(exc), RETRY_DELAY_SECONDS)
                time.sleep(RETRY_DELAY_SECONDS)
    raise RuntimeError(f"{label}: {1 + MAX_RETRIES}회 시도 모두 실패") from last_exc


# ---------------------------------------------------------------------------
# 한강홍수통제소 (HRFCO)
# ---------------------------------------------------------------------------

def fetch_hrfco(client: httpx.Client, station: Station, now: datetime) -> list[Obs]:
    end = _floor_minutes(now, 10)
    start = end - LOOKBACK
    fmt = "%Y%m%d%H%M"  # 10M 간격은 12자리
    url = (f"{HRFCO_BASE}/{_env('HRFCO_KEY')}/{station.kind}/list/10M/"
           f"{station.code}/{start.strftime(fmt)}/{end.strftime(fmt)}.json")

    resp = client.get(url)
    resp.raise_for_status()
    payload = resp.json()

    rows = payload.get("content")
    if rows is None:
        # 키 오류 등은 content 없이 메시지만 오는 경우가 있음
        raise ValueError(f"응답에 content 없음: {str(payload)[:200]}")

    field = HRFCO_VALUE_FIELD[station.kind]
    result: list[Obs] = []
    for row in rows:
        ymdhm = str(row.get("ymdhm", "")).strip()
        if len(ymdhm) != 12:
            continue
        observed_at = datetime.strptime(ymdhm, fmt).replace(tzinfo=KST)
        result.append((observed_at, _to_decimal(row.get(field))))
    return result


# ---------------------------------------------------------------------------
# 기상청 API허브 지상관측 시간자료
# ---------------------------------------------------------------------------

def _parse_kma_text(text: str, column: str) -> list[tuple[str, str]]:
    """공백 구분 텍스트에서 (관측시각 문자열, column 값) 목록을 뽑는다.

    '#'로 시작하는 주석 줄 중 column 이름이 들어 있는 줄을 헤더로 보고
    열 위치를 찾는다. 열 순서를 하드코딩하지 않기 위함.
    """
    col_idx: int | None = None
    out: list[tuple[str, str]] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            tokens = stripped.lstrip("#").split()
            if column in tokens:
                col_idx = tokens.index(column)
            continue
        if col_idx is None:
            raise ValueError(f"응답 헤더에서 {column} 열을 찾지 못함")
        parts = stripped.split()
        if len(parts) <= col_idx:
            continue
        out.append((parts[0], parts[col_idx]))
    return out


def fetch_kma(client: httpx.Client, station: Station, now: datetime) -> list[Obs]:
    end = now.replace(minute=0, second=0, microsecond=0)
    start = end - LOOKBACK
    fmt = "%Y%m%d%H%M"
    params = {
        "tm1": start.strftime(fmt),
        "tm2": end.strftime(fmt),
        "stn": station.code,
        "help": "1",   # 열 이름 헤더를 받기 위해 1
        "authKey": _env("KMA_KEY"),
    }
    resp = client.get(f"{KMA_BASE}/{KMA_HOURLY_PATH}", params=params)
    resp.raise_for_status()
    text = resp.content.decode("euc-kr", errors="replace")

    result: list[Obs] = []
    for tm, raw in _parse_kma_text(text, KMA_RAIN_COLUMN):
        try:
            observed_at = datetime.strptime(tm[:12], fmt).replace(tzinfo=KST)
        except ValueError:
            continue
        value = _to_decimal(raw)
        if value is not None and (value in KMA_MISSING or value < 0):
            value = None  # 결측(-99.9 등). 강수량은 음수가 나올 수 없음
        result.append((observed_at, value))
    return result


FETCHERS: dict[tuple[str, str], Callable[[httpx.Client, Station, datetime], list[Obs]]] = {
    ("hrfco", "waterlevel"): fetch_hrfco,
    ("hrfco", "rainfall"): fetch_hrfco,
    ("kma", "rainfall"): fetch_kma,
    ("kma", "rainfall_1h"): fetch_kma_aws,
}


# ---------------------------------------------------------------------------
# DB
# ---------------------------------------------------------------------------

def connect() -> psycopg.Connection:
    return psycopg.connect(
        host=_env("DB_HOST"),
        user=_env("POSTGRES_USER"),
        password=_env("POSTGRES_PASSWORD"),
        dbname=_env("POSTGRES_DB"),
        connect_timeout=10,
        # 관측소별 save()가 각자 커밋되도록. 중간에 죽어도 앞서 저장한 건 남는다.
        autocommit=True,
    )


def load_stations(conn: psycopg.Connection, linked_only: bool = False) -> list[Station]:
    """linked_only=True면 계곡에 연결된 관측소만 (판정에 안 쓰는 옛 관측소는 안 부름)."""
    sql = "SELECT id, source, code, kind FROM stations"
    if linked_only:
        sql += " s WHERE EXISTS (SELECT 1 FROM valley_stations vs WHERE vs.station_id = s.id)"
    with conn.cursor() as cur:
        cur.execute(sql + " ORDER BY source, kind, id")
        return [Station(*row) for row in cur.fetchall()]


UPSERT_SQL = """
INSERT INTO observations (station_id, observed_at, value, collected_at)
VALUES (%s, %s, %s, now())
ON CONFLICT (station_id, observed_at)
DO UPDATE SET value = COALESCE(EXCLUDED.value, observations.value), collected_at = EXCLUDED.collected_at
"""


def save(conn: psycopg.Connection, station: Station, rows: Iterable[Obs]) -> int:
    params = [(station.id, observed_at, value) for observed_at, value in rows]
    if not params:
        return 0
    with conn.transaction():
        with conn.cursor() as cur:
            cur.executemany(UPSERT_SQL, params)
    return len(params)


# ---------------------------------------------------------------------------
# 실행
# ---------------------------------------------------------------------------

def _group(stations: list[Station]) -> dict[tuple[str, str], list[Station]]:
    groups: dict[tuple[str, str], list[Station]] = {}
    for st in stations:
        groups.setdefault((st.source, st.kind), []).append(st)
    return groups


def brief_error(exc: BaseException) -> str:
    """로그용 짧은 오류. HRFCO 키가 주소에 들어 있어서 주소가 찍히는 메시지는 쓰지 않는다."""
    cause = exc.__cause__ or exc
    if isinstance(cause, httpx.HTTPStatusError):
        return f"HTTP {cause.response.status_code}"
    if isinstance(cause, httpx.HTTPError):
        return type(cause).__name__
    return f"{type(cause).__name__}: {str(cause)[:150]}"


def fetch_all(stations: list[Station], fetch: Callable[[Station], list[Obs]],
              workers: int = WORKERS):
    """관측소마다 fetch(st)를 동시에 실행. 끝나는 대로 (관측소, 결과 또는 None, 오류 또는 None)를 내보낸다.

    하나가 실패해도 나머지는 계속. DB 저장은 부르는 쪽(메인 스레드)에서 한다.
    """
    if not stations:
        return
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {pool.submit(fetch, st): st for st in stations}
        for fut in as_completed(futures):
            st = futures[fut]
            try:
                yield st, fut.result(), None
            except Exception as exc:  # noqa: BLE001
                yield st, None, exc


def run_once() -> dict[str, int]:
    """1회 수집. 관측소 하나가 실패해도 나머지는 계속 진행한다."""
    now = datetime.now(KST)
    stats = {"ok": 0, "failed": 0, "skipped": 0, "rows": 0}

    with connect() as conn, httpx.Client(timeout=HTTP_TIMEOUT) as client:
        targets: list[Station] = []
        for (source, kind), group in _group(load_stations(conn, linked_only=True)).items():
            if source == "replay":
                continue                      # 시연용 재생 관측소 (app/replay.py가 직접 씀)
            if FETCHERS.get((source, kind)) is None:
                log.warning("지원하지 않는 조합 source=%s kind=%s (%d곳) 건너뜀",
                            source, kind, len(group))
                stats["skipped"] += len(group)
                continue
            targets.extend(group)

        gates = {src: threading.Semaphore(n) for src, n in SOURCE_LIMITS.items()}

        def one(st: Station) -> list[Obs]:
            label = f"{st.source}/{st.kind} {st.code}(id={st.id})"
            call = lambda: with_retry(lambda: FETCHERS[(st.source, st.kind)](client, st, now), label)  # noqa: E731
            gate = gates.get(st.source)
            if gate is None:
                return call()
            with gate:
                return call()

        # 기상청을 앞에 두면 느린 기상청이 먼저 시작해서 전체가 빨리 끝남
        targets.sort(key=lambda st: st.source != "kma")
        log.info("관측소 %d곳 수집 시작 (동시에 %d곳씩, 기상청은 %d곳씩)", len(targets), WORKERS,
                 SOURCE_LIMITS["kma"])
        failed: list[str] = []
        for st, rows, exc in fetch_all(targets, one):
            if exc is not None:
                stats["failed"] += 1
                failed.append(f"{st.source}:{st.code}")
                log.warning("%s/%s %s(id=%s) 수집 실패: %s", st.source, st.kind, st.code, st.id,
                            brief_error(exc))
                continue
            try:
                stats["rows"] += save(conn, st, rows)
                stats["ok"] += 1
            except Exception:
                stats["failed"] += 1
                failed.append(f"{st.source}:{st.code}")
                log.exception("%s(id=%s) 저장 실패", st.code, st.id)

    log.info("수집 완료: 성공 %(ok)d, 실패 %(failed)d, 건너뜀 %(skipped)d, 저장 %(rows)d건", stats)
    if failed:
        log.info("실패 관측소: %s", ", ".join(sorted(failed)))
    return stats


def backfill(code: str, hours: int) -> int:
    """HRFCO 관측소(code)의 지난 `hours`시간 10분 자료를 받아 저장. 저장한 칸 수를 돌려준다."""
    from app.replay import fetch                # HRFCO 10분 자료를 하루씩 나눠 받는 함수 재사용

    end = _floor_minutes(datetime.now(KST), 10)
    start = end - timedelta(hours=hours)
    total = 0
    with connect() as conn:
        targets = [st for st in load_stations(conn) if st.source == "hrfco" and st.code == code]
        if not targets:
            log.error("관측소 %s 없음 (DB stations에 먼저 추가)", code)
            return 0
        for st in targets:
            rows = fetch(st.code, st.kind, start, end)
            n = save(conn, st, sorted(rows.items()))
            filled = sum(v is not None for v in rows.values())
            log.info("%s(%s): %s ~ %s, %d칸 저장 (값 있는 칸 %d)", st.code, st.kind,
                     f"{start:%m/%d %H:%M}", f"{end:%m/%d %H:%M}", n, filled)
            total += n
    return total


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    if "--backfill" in sys.argv:
        # 새 관측소의 지난 자료를 한 번에 받기 (예: AI가 72시간 강수를 봐야 하는 계곡)
        #   python -m app.collector --backfill 10064070 [시간, 기본 73]
        i = sys.argv.index("--backfill")
        code = sys.argv[i + 1]
        hours = int(sys.argv[i + 2]) if len(sys.argv) > i + 2 else 73
        sys.exit(0 if backfill(code, hours) else 1)

    if "--once" in sys.argv:
        stats = run_once()
        sys.exit(1 if stats["ok"] == 0 and stats["failed"] > 0 else 0)

    while True:
        started = time.monotonic()
        try:
            run_once()
        except Exception:
            # DB 접속 실패 등 회차 전체 오류도 루프는 유지
            log.exception("수집 회차 전체 실패")
        elapsed = time.monotonic() - started
        log.info("회차 걸린 시간 %.0f초 (5분 = 300초 넘으면 관측소가 너무 많음)", elapsed)
        time.sleep(max(0.0, INTERVAL_SECONDS - elapsed))


if __name__ == "__main__":
    main()
