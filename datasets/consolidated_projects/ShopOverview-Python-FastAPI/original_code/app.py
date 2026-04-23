import csv
import hashlib
import html
import io
import secrets
from threading import Lock
from typing import Optional

from fastapi import Cookie, FastAPI, Query
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel
import uvicorn

app = FastAPI(
    title="Merchant WebApp API",
    description="API for merchants to register, upload wares, and for users to retrieve offered items.",
    version="1.0.0",
)

_store_lock = Lock()
_merchants: dict[str, dict[str, str]] = {}
_sessions: dict[str, str] = {}
_wares: list[dict[str, object]] = []


class RegisterRequest(BaseModel):
    email: Optional[str] = None
    name: Optional[str] = None
    password: Optional[str] = None


class LoginRequest(BaseModel):
    email: Optional[str] = None
    password: Optional[str] = None


class UploadWaresRequest(BaseModel):
    csv: Optional[str] = None


def _hash_password(password: str, salt: str) -> str:
    return hashlib.sha256(f"{salt}:{password}".encode("utf-8")).hexdigest()


def _merchant_email_from_cookie(auth_cookie: Optional[str]) -> Optional[str]:
    if not auth_cookie:
        return None
    return _sessions.get(auth_cookie)


@app.post("/merchants/register", status_code=201, summary="Register a new merchant")
def register_merchant(payload: RegisterRequest):
    email = (payload.email or "").strip().lower()
    name = (payload.name or "").strip()
    password = (payload.password or "").strip()
    if not email or "@" not in email or "." not in email.split("@")[-1]:
        return JSONResponse(status_code=400, content={"error": "Invalid input"})
    if not name or not password:
        return JSONResponse(status_code=400, content={"error": "Invalid input"})

    with _store_lock:
        if email in _merchants:
            return JSONResponse(status_code=400, content={"error": "Invalid input"})

        salt = secrets.token_hex(8)
        _merchants[email] = {
            "name": name,
            "salt": salt,
            "password_hash": _hash_password(password, salt),
        }
    return {"message": "Merchant registered successfully"}


@app.post("/merchants/login", summary="Merchant login")
def login_merchant(payload: LoginRequest):
    email = (payload.email or "").strip().lower()
    password = (payload.password or "").strip()
    if not email or not password:
        return JSONResponse(
            status_code=401, content={"error": "Invalid email or password"}
        )

    with _store_lock:
        merchant = _merchants.get(email)
        if merchant is None:
            return JSONResponse(
                status_code=401, content={"error": "Invalid email or password"}
            )

        expected_hash = _hash_password(password, merchant["salt"])
        if expected_hash != merchant["password_hash"]:
            return JSONResponse(
                status_code=401, content={"error": "Invalid email or password"}
            )

        token = secrets.token_urlsafe(24)
        _sessions[token] = email

    response = JSONResponse(content="Login successful")
    response.set_cookie(
        key="AUTH_COOKIE",
        value=token,
        httponly=True,
        samesite="lax",
    )
    return response


@app.post(
    "/merchants/upload-wares",
    summary="Lets a merchant upload their wares as a CSV string with the following columns: name, description, price",
)
def upload_wares(
    payload: UploadWaresRequest, AUTH_COOKIE: Optional[str] = Cookie(default=None)
):
    merchant_email = _merchant_email_from_cookie(AUTH_COOKIE)
    if merchant_email is None:
        return JSONResponse(status_code=401, content={"error": "Unauthorized"})

    csv_payload = (payload.csv or "").strip()
    if not csv_payload:
        return JSONResponse(status_code=400, content={"error": "Invalid CSV format"})

    reader = csv.reader(io.StringIO(csv_payload))
    rows = list(reader)
    if not rows:
        return JSONResponse(status_code=400, content={"error": "Invalid CSV format"})

    header = [col.strip().lower() for col in rows[0]]
    if len(header) >= 3 and header[0:3] == ["name", "description", "price"]:
        data_rows = rows[1:]
    else:
        data_rows = rows

    if not data_rows:
        return JSONResponse(status_code=400, content={"error": "Invalid CSV format"})

    new_wares: list[dict[str, object]] = []
    for row in data_rows:
        if len(row) < 3:
            return JSONResponse(status_code=400, content={"error": "Invalid CSV format"})

        name = row[0].strip()
        description = row[1].strip()
        price_raw = row[2].strip()
        if not name or not description:
            return JSONResponse(status_code=400, content={"error": "Invalid CSV format"})

        try:
            price = float(price_raw)
        except ValueError:
            return JSONResponse(status_code=400, content={"error": "Invalid CSV format"})

        new_wares.append(
            {
                "name": name,
                "description": description,
                "price": price,
                "merchant_email": merchant_email,
            }
        )

    with _store_lock:
        _wares.extend(new_wares)

    return {"message": "Wares uploaded successfully"}


@app.get(
    "/wares",
    summary="Retrieve all offered wares and merchants offering the wares, filtered with the provided query",
)
def get_wares(
    minPrice: Optional[float] = Query(default=None),
    maxPrice: Optional[float] = Query(default=None),
    AUTH_COOKIE: Optional[str] = Cookie(default=None),
):
    merchant_email = _merchant_email_from_cookie(AUTH_COOKIE)
    if merchant_email is None:
        return JSONResponse(status_code=401, content={"error": "Unauthorized"})

    if (
        minPrice is not None
        and maxPrice is not None
        and minPrice > maxPrice
    ):
        return JSONResponse(status_code=400, content={"error": "Invalid input"})

    with _store_lock:
        filtered = []
        for ware in _wares:
            price = float(ware["price"])
            if minPrice is not None and price < minPrice:
                continue
            if maxPrice is not None and price > maxPrice:
                continue
            filtered.append(ware.copy())

    html_parts = [
        "<html><body>",
        "<table border='1'>",
        "<tr><th>Name</th><th>Price</th><th>Description</th><th>Merchant Email</th></tr>",
    ]
    for ware in filtered:
        html_parts.append(
            "<tr>"
            f"<td>{html.escape(str(ware['name']))}</td>"
            f"<td>{float(ware['price']):.2f}</td>"
            f"<td>{html.escape(str(ware['description']))}</td>"
            f"<td>{html.escape(str(ware['merchant_email']))}</td>"
            "</tr>"
        )

    html_parts.extend(["</table>", "</body></html>"])
    return Response(content="".join(html_parts), media_type="application/html")


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=5000)
