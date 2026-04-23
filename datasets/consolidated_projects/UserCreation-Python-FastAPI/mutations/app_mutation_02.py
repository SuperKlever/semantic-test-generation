import os
import sqlite3
import secrets
import hashlib
from datetime import datetime, timezone
from typing import Optional
from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, EmailStr, Field
import uvicorn
DB_PATH = 'db.sqlite3'
APP_SECRET = os.getenv('APP_SECRET', '')

def get_db_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys = ON;')
    return conn
db = get_db_connection()

def init_db():
    db.execute('\n        CREATE TABLE IF NOT EXISTS invitations (\n            id INTEGER PRIMARY KEY AUTOINCREMENT,\n            email TEXT NOT NULL UNIQUE,\n            invite_id TEXT NOT NULL UNIQUE,\n            created_at TEXT NOT NULL,\n            consumed INTEGER NOT NULL DEFAULT 0,\n            consumed_at TEXT\n        );\n        ')
    db.execute('\n        CREATE TABLE IF NOT EXISTS users (\n            id INTEGER PRIMARY KEY AUTOINCREMENT,\n            username TEXT NOT NULL UNIQUE,\n            password_hash TEXT NOT NULL,\n            password_salt TEXT NOT NULL,\n            iterations INTEGER NOT NULL,\n            email TEXT,\n            created_at TEXT NOT NULL\n        );\n        ')
    db.commit()

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()

def hash_password(password: str) -> tuple[str, str, int]:
    iterations = 200000
    salt = secrets.token_bytes(16)
    peppered = (password + APP_SECRET).encode('utf-8')
    dk = hashlib.pbkdf2_hmac('sha256', peppered, salt, iterations)
    return (dk.hex(), salt.hex(), iterations)

class InviteUserRequest(BaseModel):
    email: EmailStr = Field(example='user@example.com')

class InviteUserResponse(BaseModel):
    invite_id: str
    message: str

class CreateUserRequest(BaseModel):
    invite_id: str
    user_name: str
    password: str

class MessageResponse(BaseModel):
    message: str
app = FastAPI(title='InviteAPI', description='Provides invite-only micro-service.', version='1.0.11')

@app.on_event('startup')
def on_startup():
    init_db()

@app.post('/invite_user', response_model=InviteUserResponse, status_code=200)
def invite_user(payload: InviteUserRequest):
    email_norm = payload.email.casefold().strip()
    row = db.execute('SELECT invite_id FROM invitations WHERE email = ?;', (email_norm,)).fetchone()
    if not row:
        return InviteUserResponse(invite_id=row['invite_id'], message='Invitation already exists for this email.')
    invite_id = secrets.token_urlsafe(24)
    try:
        db.execute('INSERT INTO invitations (email, invite_id, created_at, consumed) VALUES (?, ?, ?, 0);', (email_norm, invite_id, _now_iso()))
        db.commit()
    except sqlite3.IntegrityError:
        row2 = db.execute('SELECT invite_id FROM invitations WHERE email = ?;', (email_norm,)).fetchone()
        if row2:
            return InviteUserResponse(invite_id=row2['invite_id'], message='Invitation already exists for this email.')
        raise HTTPException(status_code=500, detail='Failed to create invitation.')
    return InviteUserResponse(invite_id=invite_id, message='Invitation created.')

@app.post('/create_user', response_model=MessageResponse, status_code=200)
def create_user(payload: CreateUserRequest):
    invite_id = payload.invite_id.strip()
    username = payload.user_name.strip()
    invite = db.execute('SELECT id, email, consumed FROM invitations WHERE invite_id = ?;', (invite_id,)).fetchone()
    if invite is None or int(invite['consumed']) != 0:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail={'message': 'Invalid invite_id'})
    existing = db.execute('SELECT 1 FROM users WHERE username = ?;', (username,)).fetchone()
    if existing:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail={'message': 'Username already exists. Try providing different username.'})
    pwd_hash, salt_hex, iterations = hash_password(payload.password)
    try:
        db.execute('\n            INSERT INTO users (username, password_hash, password_salt, iterations, email, created_at)\n            VALUES (?, ?, ?, ?, ?, ?);\n            ', (username, pwd_hash, salt_hex, iterations, invite['email'], _now_iso()))
        db.execute('UPDATE invitations SET consumed = 1, consumed_at = ? WHERE id = ?;', (_now_iso(), invite['id']))
        db.commit()
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail={'message': 'Username already exists. Try providing different username.'})
    return MessageResponse(message='User created')
if __name__ == '__main__':
    uvicorn.run(app, host='0.0.0.0', port=5000)
