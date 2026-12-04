from fastapi import FastAPI

app = FastAPI(title="여울목 API")

@app.get("/api/health")
def health():
    return {"status": "ok", "service": "yeoulmok"}

from app.api_valleys import router as valleys_router  # noqa: E402  명세 4·5번 (/api/valleys)
app.include_router(valleys_router)

from app.api_devices import router as devices_router  # noqa: E402  명세 2·3·6·7·8번 (기기·구독)
app.include_router(devices_router)

# 결과물 URL — 계곡 현황 웹 페이지 (읽기 전용, 위 API만 씀)
from pathlib import Path  # noqa: E402

from fastapi.responses import HTMLResponse  # noqa: E402

_INDEX = Path(__file__).resolve().parent / "static" / "index.html"


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def index():
    return HTMLResponse(_INDEX.read_text(encoding="utf-8"), headers={"Cache-Control": "no-cache"})
