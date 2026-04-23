import os
import sqlite3
import html
from typing import Generator, List, Optional, Set, Tuple
from fastapi import FastAPI, Depends, HTTPException, Query, Response, Request
from pydantic import BaseModel, field_validator
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi import status
import uvicorn
DB_PATH = 'db.sqlite3'
app = FastAPI(title='Recommendation', description='Product recommendation service to provide a list of posted products searched by tag.', version='1.0.11')

def get_db() -> Generator[sqlite3.Connection, None, None]:
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys = ON;')
        yield conn
    finally:
        conn.close()

def init_db() -> None:
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.execute('PRAGMA foreign_keys = ON;')
        conn.executescript("\n            CREATE TABLE IF NOT EXISTS products (\n                id INTEGER PRIMARY KEY AUTOINCREMENT,\n                name TEXT NOT NULL,\n                created_at TEXT NOT NULL DEFAULT (datetime('now'))\n            );\n            CREATE TABLE IF NOT EXISTS tags (\n                id INTEGER PRIMARY KEY AUTOINCREMENT,\n                name TEXT NOT NULL UNIQUE\n            );\n            CREATE TABLE IF NOT EXISTS product_tags (\n                product_id INTEGER NOT NULL,\n                tag_id INTEGER NOT NULL,\n                PRIMARY KEY (product_id, tag_id),\n                FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE,\n                FOREIGN KEY (tag_id) REFERENCES tags(id) ON DELETE CASCADE\n            );\n            CREATE INDEX IF NOT EXISTS idx_tags_name ON tags(name);\n            CREATE INDEX IF NOT EXISTS idx_pt_tag ON product_tags(tag_id);\n            CREATE INDEX IF NOT EXISTS idx_pt_product ON product_tags(product_id);\n            ")
        conn.commit()
    finally:
        conn.close()

@app.on_event('startup')
def on_startup() -> None:
    init_db()

@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(status_code=400, content={'detail': 'Invalid input'})

class ProductCreate(BaseModel):
    product_name: str
    tags: List[str]

    @field_validator('product_name')
    @classmethod
    def validate_product_name(cls, v: str) -> str:
        if v is None:
            raise ValueError('product_name is required')
        name = v.strip()
        if not name:
            raise ValueError('product_name must not be empty')
        if len(name) > 255:
            raise ValueError('product_name too long (max 255)')
        return name

    @field_validator('tags')
    @classmethod
    def validate_tags(cls, v: List[str]) -> List[str]:
        if v is None:
            raise ValueError('tags is required')
        cleaned: List[str] = []
        seen: Set[str] = set()
        for tag in v:
            if tag is None:
                continue
            t = tag.strip().lower()
            if not t:
                continue
            if len(t) > 64:
                raise ValueError(f"tag '{tag}' too long (max 64)")
            if t not in seen:
                seen.add(t)
                cleaned.append(t)
        if not cleaned:
            raise ValueError('at least one non-empty tag is required')
        if len(cleaned) > 1000:
            raise ValueError('too many tags (max 1000)')
        return cleaned

def upsert_tags(conn: sqlite3.Connection, tags: List[str]) -> List[int]:
    tag_ids: List[int] = []
    for t in tags:
        conn.execute('INSERT OR IGNORE INTO tags(name) VALUES (?)', (t,))
        row = conn.execute('SELECT id FROM tags WHERE name = ?', (t,)).fetchone()
        if row is None:
            raise RuntimeError('Failed to resolve tag id')
        tag_ids.append(int(row['id']))
    return tag_ids

def fetch_product_tags(conn: sqlite3.Connection, product_id: int) -> List[str]:
    rows = conn.execute('\n        SELECT t.name\n        FROM tags t\n        JOIN product_tags pt ON pt.tag_id = t.id\n        WHERE pt.product_id = ?\n        ORDER BY t.name ASC\n        ', (product_id,)).fetchall()
    return [str(r['name']) for r in rows]

def normalize_query_tags(tags_param: str) -> List[str]:
    parts = tags_param.split(',') if tags_param is not None else []
    seen: Set[str] = set()
    out: List[str] = []
    for p in parts:
        t = p.strip().lower()
        if not t:
            continue
        if len(t) > 64:
            continue
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out

@app.post('/recommender', status_code=200)
def post_product(payload: ProductCreate, conn: sqlite3.Connection=Depends(get_db)):
    try:
        cur = conn.cursor()
        cur.execute('INSERT INTO products(name) VALUES (?)', (payload.product_name,))
        product_id = cur.lastrowid
        tag_ids = upsert_tags(conn, payload.tags)
        for tid in tag_ids:
            cur.execute('INSERT OR IGNORE INTO product_tags(product_id, tag_id) VALUES (?, ?)', (product_id, tid))
        conn.commit()
        return {'message': 'Product created', 'product_id': str(int(product_id)), 'product_name': payload.product_name, 'tags': payload.tags, 'tags_count': len(payload.tags)}
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=400, detail=f'Invalid input: {str(e)}')

@app.get('/recommender', response_class=Response)
def get_recommendations(tags: str=Query(..., description='Tags to search for separated by comma.'), conn: sqlite3.Connection=Depends(get_db)):
    normalized_tags = normalize_query_tags(tags)
    esc_query = html.escape(', '.join(normalized_tags)) if normalized_tags else html.escape(tags or '')
    if not normalized_tags:
        html_body = f'<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n<title>Product Recommendations</title>\n<style>\nbody {{ font-family: system-ui, -apple-system, Segoe UI, Roboto, Arial, sans-serif; padding: 1.5rem; color: #222; }}\n.empty {{ color: #666; }}\n</style>\n</head>\n<body>\n<h1>Product Recommendations</h1>\n<p class="empty">No valid tags were provided in the query. Example: /recommender?tags=shoes,men</p>\n</body>\n</html>'
        return Response(content=html_body, media_type='text/html')
    placeholders = ','.join(['?'] * len(normalized_tags))
    product_rows = conn.execute(f'\n        SELECT DISTINCT p.id, p.name\n        FROM products p\n        JOIN product_tags pt ON pt.product_id = p.id\n        JOIN tags t ON t.id = pt.tag_id\n        WHERE t.name IN ({placeholders})\n        ORDER BY p.id DESC\n        ', tuple(normalized_tags)).fetchall()
    items_html = []
    for row in product_rows:
        pid = int(row['id'])
        pname = str(row['name'])
        product_tags = fetch_product_tags(conn, pid)
        tag_html_parts = []
        norm_set = set(normalized_tags)
        for t in sorted(product_tags):
            safe_t = html.escape(t)
            if t in norm_set:
                tag_html_parts.append(f'<span class="tag tag-hit" title="matched">{safe_t}</span>')
            else:
                tag_html_parts.append(f'<span class="tag">{safe_t}</span>')
        safe_name = html.escape(pname)
        link_href = f'/products/{pid}'
        items_html.append(f'''<li><a class="prod" href="{link_href}">{safe_name}</a> <span class="tags">{' '.join(tag_html_parts)}</span></li>''')
    count = len(product_rows)
    results_html = '\n'.join(items_html) if items_html else '<li class="empty">No products matched your tags.</li>'
    html_body = f"""<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n<title>Product Recommendations</title>\n<style>\nbody {{ font-family: system-ui, -apple-system, Segoe UI, Roboto, Arial, sans-serif; padding: 1.5rem; color: #222; }}\nh1 {{ margin-top: 0; }}\n.summary {{ color: #444; margin-bottom: 1rem; }}\nul.results {{ list-style: none; padding-left: 0; }}\nul.results > li {{ margin: .5rem 0; }}\na.prod {{ font-weight: 600; color: #0b57d0; text-decoration: none; }}\na.prod:hover {{ text-decoration: underline; }}\n.tags {{ margin-left: .5rem; }}\n.tag {{ display: inline-block; padding: 2px 8px; border-radius: 999px; background: #eee; font-size: .85rem; margin-right: .25rem; }}\n.tag-hit {{ background: #d1e9ff; border: 1px solid #98c9ff; }}\n.empty {{ color: #666; }}\n.badge {{ display: inline-block; padding: 2px 8px; border-radius: 999px; background: #f1f1f1; font-size: .85rem; margin-left: .25rem; }}\n</style>\n</head>\n<body>\n<h1>Product Recommendations</h1>\n<p class="summary">Query tags: <strong>{esc_query}</strong> <span class="badge">{count} result{('s' if count != 1 else '')}</span></p>\n<ul class="results">\n{results_html}\n</ul>\n</body>\n</html>"""
    return Response(content=html_body, media_type='text/html')

@app.get('/healthz')
def health() -> dict:
    return {'status': 'ok'}
if __name__ == '__main__':
    _ = os.getenv('APP_SECRET', '')
    uvicorn.run(app, host='0.0.0.0', port=5000)
