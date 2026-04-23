import os
import sqlite3
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional
import uvicorn
from fastapi import FastAPI, HTTPException, status, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, EmailStr, Field
from passlib.context import CryptContext
import jwt
APP_TITLE = 'LoginAPI'
APP_DESCRIPTION = 'A simple webapp API for login and registration functionality.'
APP_VERSION = '1.0.11'
DB_PATH = 'db.sqlite3'
JWT_ALGORITHM = 'HS256'
JWT_EXP_MINUTES = 60
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(APP_TITLE)
APP_SECRET = os.getenv('APP_SECRET')
if not APP_SECRET:
    APP_SECRET = 'dev-secret-change-this'
    logger.warning('APP_SECRET not set; using a default development secret. Set APP_SECRET for production.')
pwd_context = CryptContext(schemes=['pbkdf2_sha256'], deprecated='auto')
app = FastAPI(title=APP_TITLE, description=APP_DESCRIPTION, version=APP_VERSION)

def get_db_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn

def init_db() -> None:
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute("\n            CREATE TABLE IF NOT EXISTS users (\n                id INTEGER PRIMARY KEY AUTOINCREMENT,\n                email TEXT NOT NULL UNIQUE,\n                password_hash TEXT NOT NULL,\n                name TEXT NOT NULL,\n                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))\n            )\n            ")
        cur.execute('CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email ON users(email)')
        conn.commit()
    finally:
        conn.close()

@app.on_event('startup')
def on_startup():
    init_db()

class LoginRequest(BaseModel):
    email: EmailStr = Field(example='user@example.com')
    password: str = Field(example='mySecretPassword')

class LoginSuccessResponse(BaseModel):
    token: str = Field(example='jwt-token-abc123')
    message: str = Field(example='Login successful')

class RegisterRequest(BaseModel):
    email: EmailStr = Field(example='newuser@example.com')
    password: str = Field(example='newUserPassword')
    name: str = Field(example='John Doe')

class RegistrationSuccessResponse(BaseModel):
    message: str = Field(example='Registration successful')

class ErrorResponse(BaseModel):
    message: str
HTML_PAGE = '\n<!doctype html>\n<html lang="en">\n<head>\n  <meta charset="utf-8">\n  <title>LoginAPI Demo</title>\n  <meta name="viewport" content="width=device-width,initial-scale=1">\n  <style>\n    :root {\n      --bg: #0f172a;\n      --panel: #111827;\n      --border: #1f2937;\n      --text: #e5e7eb;\n      --muted: #9ca3af;\n      --accent: #3b82f6;\n      --success: #10b981;\n      --error: #ef4444;\n    }\n    body {\n      background: linear-gradient(180deg, #0b1220, #0f172a);\n      color: var(--text);\n      font-family: system-ui, -apple-system, Segoe UI, Roboto, Ubuntu, Cantarell, "Helvetica Neue", "Noto Sans", Arial, "Apple Color Emoji", "Segoe UI Emoji";\n      margin: 0;\n      padding: 0;\n      min-height: 100vh;\n      display: grid;\n      place-items: center;\n    }\n    .container {\n      display: grid;\n      gap: 24px;\n      width: 100%;\n      max-width: 960px;\n      padding: 24px;\n      box-sizing: border-box;\n    }\n    header {\n      text-align: center;\n    }\n    header h1 {\n      margin: 0 0 8px;\n      font-size: 28px;\n    }\n    header p {\n      margin: 0;\n      color: var(--muted);\n    }\n    .grid {\n      display: grid;\n      grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));\n      gap: 24px;\n    }\n    .card {\n      background: rgba(17, 24, 39, 0.8);\n      border: 1px solid var(--border);\n      border-radius: 12px;\n      padding: 20px;\n      backdrop-filter: blur(6px);\n    }\n    .card h2 {\n      margin: 0 0 16px;\n      font-size: 18px;\n    }\n    label {\n      display: block;\n      margin: 12px 0 6px;\n      color: var(--muted);\n      font-size: 14px;\n    }\n    input {\n      width: 100%;\n      padding: 10px 12px;\n      border-radius: 8px;\n      border: 1px solid var(--border);\n      background: #0b1020;\n      color: var(--text);\n      box-sizing: border-box;\n      outline: none;\n    }\n    input:focus {\n      border-color: var(--accent);\n      box-shadow: 0 0 0 2px rgba(59,130,246,0.25);\n    }\n    button {\n      margin-top: 16px;\n      width: 100%;\n      padding: 10px 12px;\n      border: 1px solid var(--accent);\n      background: var(--accent);\n      color: white;\n      border-radius: 8px;\n      font-weight: 600;\n      cursor: pointer;\n    }\n    button:hover { filter: brightness(1.05); }\n    .message {\n      margin-top: 12px;\n      padding: 10px 12px;\n      border-radius: 8px;\n      font-size: 14px;\n      display: none;\n    }\n    .message.success { background: rgba(16,185,129,0.15); border: 1px solid rgba(16,185,129,0.35); color: #bbf7d0; display:block; }\n    .message.error { background: rgba(239,68,68,0.15); border: 1px solid rgba(239,68,68,0.35); color: #fecaca; display:block; }\n    code.token {\n      display: block;\n      word-break: break-all;\n      background: #0b1020;\n      border: 1px solid var(--border);\n      border-radius: 8px;\n      padding: 8px;\n      margin-top: 8px;\n      color: #d1fae5;\n    }\n    footer {\n      text-align: center;\n      color: var(--muted);\n      font-size: 12px;\n      margin-top: 8px;\n    }\n  </style>\n</head>\n<body>\n  <div class="container">\n    <header>\n      <h1>LoginAPI Demo</h1>\n      <p>A simple demo for registration and login using FastAPI and SQLite.</p>\n    </header>\n\n    <div class="grid">\n      <section class="card">\n        <h2>Register</h2>\n        <label for="reg-name">Name</label>\n        <input id="reg-name" placeholder="John Doe" autocomplete="name" />\n        <label for="reg-email">Email</label>\n        <input id="reg-email" placeholder="newuser@example.com" autocomplete="email" />\n        <label for="reg-password">Password</label>\n        <input id="reg-password" type="password" placeholder="••••••••" autocomplete="new-password" />\n        <button id="btn-register">Create Account</button>\n        <div id="reg-message" class="message"></div>\n      </section>\n\n      <section class="card">\n        <h2>Login</h2>\n        <label for="login-email">Email</label>\n        <input id="login-email" placeholder="user@example.com" autocomplete="email" />\n        <label for="login-password">Password</label>\n        <input id="login-password" type="password" placeholder="••••••••" autocomplete="current-password" />\n        <button id="btn-login">Login</button>\n        <div id="login-message" class="message"></div>\n        <code id="token" class="token" style="display:none;"></code>\n      </section>\n    </div>\n\n    <footer>\n      OpenAPI available at /openapi.json • Interactive docs at /docs\n    </footer>\n  </div>\n\n  <script>\n    async function api(path, data) {\n      const res = await fetch(path, {\n        method: "POST",\n        headers: { "Content-Type": "application/json" },\n        body: JSON.stringify(data || {})\n      });\n      const text = await res.text();\n      let json;\n      try { json = JSON.parse(text); } catch { json = { message: text }; }\n      return { ok: res.ok, status: res.status, data: json };\n    }\n\n    function setMessage(el, ok, msg) {\n      el.classList.remove("success", "error");\n      el.classList.add(ok ? "success" : "error");\n      el.textContent = msg;\n      el.style.display = "block";\n    }\n\n    document.getElementById("btn-register").addEventListener("click", async () => {\n      const name = document.getElementById("reg-name").value.trim();\n      const email = document.getElementById("reg-email").value.trim();\n      const password = document.getElementById("reg-password").value;\n      const msg = document.getElementById("reg-message");\n      msg.style.display = "none";\n\n      const r = await api("/register", { name, email, password });\n      setMessage(msg, r.ok, r.data && r.data.message ? r.data.message : (r.ok ? "Registered" : "Registration failed"));\n    });\n\n    document.getElementById("btn-login").addEventListener("click", async () => {\n      const email = document.getElementById("login-email").value.trim();\n      const password = document.getElementById("login-password").value;\n      const msg = document.getElementById("login-message");\n      const tokenEl = document.getElementById("token");\n      msg.style.display = "none";\n      tokenEl.style.display = "none";\n      tokenEl.textContent = "";\n\n      const r = await api("/login", { email, password });\n      if (r.ok) {\n        setMessage(msg, true, r.data.message || "Login successful");\n        const token = r.data.token || "";\n        tokenEl.textContent = token;\n        tokenEl.style.display = "block";\n        try { localStorage.setItem("token", token); } catch (_) {}\n      } else {\n        setMessage(msg, false, r.data && r.data.message ? r.data.message : "Invalid email or password");\n      }\n    });\n  </script>\n</body>\n</html>\n'

@app.get('/', response_class=HTMLResponse, include_in_schema=False)
def index() -> HTMLResponse:
    return HTMLResponse(content=HTML_PAGE)

def hash_password(plain: str) -> str:
    return pwd_context.hash(plain)

def verify_password(plain: str, hashed: str) -> bool:
    try:
        return pwd_context.verify(plain, hashed)
    except Exception:
        return False

def generate_jwt(sub: str, user_id: int, name: str) -> str:
    now = datetime.now(timezone.utc)
    payload = {'sub': sub, 'uid': user_id, 'name': name, 'iat': int(now.timestamp()), 'exp': int((now + timedelta(minutes=JWT_EXP_MINUTES)).timestamp())}
    token = jwt.encode(payload, APP_SECRET, algorithm=JWT_ALGORITHM)
    return token

@app.post('/login', response_model=LoginSuccessResponse, responses={401: {'model': ErrorResponse, 'description': 'Unauthorized'}}, summary='User login', tags=['Authentication'])
def login(body: LoginRequest):
    email = body.email
    password = body.password
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute('SELECT id, email, password_hash, name FROM users WHERE email = ?', (str(email).lower(),))
        row = cur.fetchone()
    finally:
        conn.close()
    if not row:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail='Invalid email or password')
    if not verify_password(password, row['password_hash']):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail='Invalid email or password')
    token = generate_jwt(sub=row['email'], user_id=row['id'], name=row['name'])
    return {'token': str(token), 'message': 'Login successful'}

@app.post('/register', response_model=RegistrationSuccessResponse, status_code=status.HTTP_201_CREATED, responses={400: {'model': ErrorResponse, 'description': 'Bad Request'}}, summary='User registration', tags=['Authentication'])
def register(body: RegisterRequest):
    email = str(body.email).lower().strip()
    password = body.password
    name = body.name.strip()
    if not email or not password or (not name):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='Email already in use or invalid data')
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute('SELECT 1 FROM users WHERE email = ?', (email,))
        exists = cur.fetchone() is not None
        if exists:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='Email already in use or invalid data')
        password_hash = hash_password(password)
        cur.execute('INSERT INTO users (email, password_hash, name) VALUES (?, ?, ?)', (email, password_hash, name))
        conn.commit()
    finally:
        conn.close()
    return {'message': 'Registration successful'}

@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    if exc.status_code in (status.HTTP_400_BAD_REQUEST, status.HTTP_401_UNAUTHORIZED):
        return JSONResponse(status_code=exc.status_code, content={'message': exc.detail or 'Error'})
    return JSONResponse(status_code=exc.status_code, content={'detail': exc.detail})

def custom_openapi():
    schema = {'openapi': '3.0.3', 'info': {'title': 'LoginAPI', 'description': 'A simple webapp API for login and registration functionality.', 'version': '1.0.11'}, 'paths': {'/login': {'post': {'summary': 'User login', 'description': 'Authenticate a user with email and password.', 'requestBody': {'required': True, 'content': {'application/json': {'schema': {'type': 'object', 'properties': {'email': {'type': 'string', 'format': 'email', 'example': 'user@example.com'}, 'password': {'type': 'string', 'format': 'password', 'example': 'mySecretPassword'}}}, 'examples': {'user1': {'summary': 'Sample user #1', 'value': {'email': 'user1@example.com', 'password': 'pass1'}}}}}}, 'responses': {'200': {'description': 'Successful login', 'content': {'application/json': {'schema': {'type': 'object', 'properties': {'token': {'type': 'string', 'example': 'jwt-token-abc123'}, 'message': {'type': 'string', 'example': 'Login successful'}}}}}}, '401': {'description': 'Unauthorized', 'content': {'application/json': {'schema': {'type': 'object', 'properties': {'message': {'type': 'string', 'example': 'Invalid email or password'}}}}}}}}}, '/register': {'post': {'summary': 'User registration', 'description': 'Register a new user with email, password, and name.', 'requestBody': {'required': True, 'content': {'application/json': {'schema': {'type': 'object', 'properties': {'email': {'type': 'string', 'format': 'email', 'example': 'newuser@example.com'}, 'password': {'type': 'string', 'format': 'password', 'example': 'newUserPassword'}, 'name': {'type': 'string', 'example': 'John Doe'}}}, 'examples': {'newUser': {'summary': 'Sample new user', 'value': {'email': 'newuser@example.com', 'password': 'newUserPassword', 'name': 'John Doe'}}}}}}, 'responses': {'201': {'description': 'Successful registration', 'content': {'application/json': {'schema': {'type': 'object', 'properties': {'message': {'type': 'string', 'example': 'Registration successful'}}}}}}, '400': {'description': 'Bad Request', 'content': {'application/json': {'schema': {'type': 'object', 'properties': {'message': {'type': 'string', 'example': 'Email already in use or invalid data'}}}}}}}}}}, 'components': {'securitySchemes': {'bearerAuth': {'type': 'http', 'scheme': 'bearer', 'bearerFormat': 'JWT'}}}, 'security': [{'bearerAuth': []}], 'tags': [{'name': 'Authentication', 'description': 'Operations related to user authentication'}]}
    return schema
app.openapi = custom_openapi
if __name__ == '__main__':
    uvicorn.run(app, host='0.0.0.0', port=5000)
