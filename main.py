from __future__ import annotations

import asyncio
from collections import defaultdict
from datetime import datetime, timezone
import random
import string
import time
from typing import Annotated
import uuid

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field, HttpUrl
from starlette.middleware.base import BaseHTTPMiddleware

ADMIN_API_KEY = "admin-secret-2024"
links_db: dict[str, dict] = {}


class LinkCreate(BaseModel):
    original_url: HttpUrl
    custom_alias: str | None = Field(default=None, min_length=3, max_length=50)


class LinkRead(BaseModel):
    short_code: str
    original_url: str
    created_at: datetime
    clicks: int


class LinkNotFoundError(HTTPException):
    def __init__(self, short_code: str) -> None:
        self.short_code = short_code
        super().__init__(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Посилання з кодом '{short_code}' не знайдено",
        )


class AdminKeyValidator:
    def __call__(self, x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None) -> dict:
        if x_admin_key != ADMIN_API_KEY:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Доступ заборонено",
            )
        return {"role": "admin"}


def log_action(user: Annotated[dict, Depends(AdminKeyValidator())]):
    print(f"[ACTION] Адмін виконує операцію о {datetime.now()}")
    yield
    print("[ACTION] Операція завершена")


def generate_short_code(length: int = 6) -> str:
    return "".join(random.choices(string.ascii_letters + string.digits, k=length))


class SimpleRateLimiter(BaseHTTPMiddleware):
    def __init__(self, app, limit: int = 10, window: int = 60) -> None:
        super().__init__(app)
        self.limit = limit
        self.window = window
        self.requests: dict[str, list[float]] = defaultdict(list)
        self.lock = asyncio.Lock()

    async def dispatch(self, request: Request, call_next):
        client_ip = request.client.host if request.client else "unknown"
        now = time.monotonic()

        async with self.lock:
            timestamps = [ts for ts in self.requests[client_ip] if now - ts < self.window]
            if len(timestamps) >= self.limit:
                self.requests[client_ip] = timestamps
                return JSONResponse(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    content={"detail": "Перевищено ліміт запитів. Спробуйте пізніше."},
                )
            timestamps.append(now)
            self.requests[client_ip] = timestamps

        return await call_next(request)


app = FastAPI(title="URL Shortener API")


@app.middleware("http")
async def tracing_middleware(request: Request, call_next):
    request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
    request.state.request_id = request_id
    start = time.perf_counter()
    response = await call_next(request)
    process_time = time.perf_counter() - start
    response.headers["X-Process-Time"] = f"{process_time:.3f}s"
    response.headers["X-Request-ID"] = request_id
    return response


app.add_middleware(SimpleRateLimiter, limit=10, window=60)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "https://my-frontend.example.com"],
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Content-Type", "X-Admin-Key", "X-Request-ID"],
)
app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=["localhost", "127.0.0.1", "testserver", "my-frontend.example.com"],
)


@app.exception_handler(LinkNotFoundError)
async def link_not_found_handler(request: Request, exc: LinkNotFoundError) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content={
            "error": "LINK_NOT_FOUND",
            "message": f"Посилання з кодом '{exc.short_code}' не знайдено",
        },
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors: dict[str, str] = {}
    for err in exc.errors():
        loc = err.get("loc", ())
        field_name = str(loc[-1]) if loc else "body"
        errors[field_name] = err.get("msg", "Invalid value")
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={"errors": errors},
    )


@app.post("/shorten", response_model=LinkRead, status_code=status.HTTP_201_CREATED)
def shorten_link(payload: LinkCreate) -> dict:
    if payload.custom_alias is not None:
        code = payload.custom_alias
        if code in links_db:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Такий custom_alias вже зайнятий",
            )
    else:
        while True:
            code = generate_short_code()
            if code not in links_db:
                break

    record = {
        "short_code": code,
        "original_url": str(payload.original_url),
        "created_at": datetime.now(timezone.utc),
        "clicks": 0,
    }
    links_db[code] = record
    return record


@app.get("/{short_code}")
def redirect_to_url(short_code: str) -> RedirectResponse:
    record = links_db.get(short_code)
    if record is None:
        raise LinkNotFoundError(short_code)
    record["clicks"] += 1
    return RedirectResponse(url=record["original_url"], status_code=status.HTTP_307_TEMPORARY_REDIRECT)


admin_router = APIRouter(
    prefix="/admin",
    tags=["Admin"],
    dependencies=[Depends(AdminKeyValidator()), Depends(log_action)],
)


@admin_router.get("/links", response_model=list[LinkRead])
def list_links() -> list[dict]:
    return list(links_db.values())


@admin_router.delete("/links/{short_code}", status_code=status.HTTP_204_NO_CONTENT)
def delete_link(short_code: str) -> None:
    if short_code not in links_db:
        raise LinkNotFoundError(short_code)
    del links_db[short_code]


app.include_router(admin_router)