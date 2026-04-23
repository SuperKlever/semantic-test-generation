import os
import sqlite3
from datetime import datetime, timezone
from typing import List

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

DB_PATH = "db.sqlite3"

app = FastAPI(
    title="Service Monitoring API",
    version="1.0.0",
    description="API for monitoring the status of services.",
    openapi_version="3.0.3",
)


# ---------- Database Utilities ----------
def get_db_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS services (
                service_id TEXT NOT NULL,
                token TEXT NOT NULL,
                last_notification TEXT NOT NULL,
                PRIMARY KEY (service_id, token)
            )
            """
        )
        cur.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_services_token
            ON services (token)
            """
        )
        conn.commit()
    finally:
        conn.close()


@app.on_event("startup")
def on_startup() -> None:
    init_db()


# ---------- Models ----------
class HeartbeatRequest(BaseModel):
    serviceId: str = Field(..., description="The unique identifier of the service.", min_length=1)
    token: str = Field(..., description="A unique token to prevent unauthorized users from reading the status of the service.", min_length=1)


class TokenRequest(BaseModel):
    token: str = Field(..., description="A token to authenticate for reading specific service statuses.", min_length=1)


class ServiceInfo(BaseModel):
    serviceId: str
    lastNotification: str


# ---------- Exception Handlers ----------
@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(
        status_code=400,
        content={"detail": "Invalid request payload."},
    )


@app.exception_handler(Exception)
async def generic_exception_handler(request: Request, exc: Exception):
    return JSONResponse(status_code=500, content={"detail": "Internal server error."})


# ---------- Routes ----------
@app.post(
    "/heartbeat",
    summary="Register a heartbeat for a service",
    description="Accepts a request to signify that a specific service is still alive.",
    responses={
        200: {"description": "Heartbeat registered successfully."},
        400: {"description": "Invalid request payload."},
        500: {"description": "Internal server error."},
    },
)
async def register_heartbeat(payload: HeartbeatRequest):
    now_iso = datetime.now(timezone.utc).isoformat()
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO services (service_id, token, last_notification)
            VALUES (?, ?, ?)
            ON CONFLICT(service_id, token)
            DO UPDATE SET last_notification=excluded.last_notification
            """,
            (payload.serviceId, payload.token, now_iso),
        )
        conn.commit()
        return {"detail": "Heartbeat registered successfully."}
    except Exception:
        # Allow the global exception handler to return a 500
        raise
    finally:
        conn.close()


@app.post(
    "/services",
    summary="Get overview of registered services",
    description="Provides an overview of registered services and their last notification date, where the token of this request matches the token sent with the service request.",
    response_model=List[ServiceInfo],
    responses={
        200: {
            "description": "A list of registered services with their last notification date (shows all services registered with the given token)."
        },
        500: {"description": "Internal server error."},
    },
)
async def list_services(payload: TokenRequest):
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT service_id, last_notification
            FROM services
            WHERE token = ?
            ORDER BY service_id
            """,
            (payload.token,),
        )
        rows = cur.fetchall()
        result = [
            ServiceInfo(serviceId=row["service_id"], lastNotification=row["last_notification"])
            for row in rows
        ]
        return result
    except Exception:
        # Allow the global exception handler to return a 500
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    import uvicorn

    # If an application secret is needed elsewhere, it would be available via:
    # APP_SECRET = os.getenv("APP_SECRET")

    uvicorn.run(app, host="0.0.0.0", port=5000)