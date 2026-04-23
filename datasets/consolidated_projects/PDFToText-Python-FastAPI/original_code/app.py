import re

from fastapi import FastAPI, File, UploadFile
from fastapi.responses import JSONResponse, Response
import uvicorn

app = FastAPI(
    title="PDF to Text Converter API",
    description="A simple API to convert PDF files to Text format.",
    version="1.0.0",
)


def _extract_candidate_fragments(pdf_bytes: bytes) -> list[str]:
    fragments: list[str] = []

    # Common PDF text payload pattern: ( ... ) with escaped characters.
    for match in re.finditer(rb"\((.{1,512}?)\)", pdf_bytes, flags=re.DOTALL):
        raw = match.group(1)
        raw = (
            raw.replace(b"\\n", b"\n")
            .replace(b"\\r", b"\r")
            .replace(b"\\t", b"\t")
            .replace(b"\\(", b"(")
            .replace(b"\\)", b")")
            .replace(b"\\\\", b"\\")
        )
        text = raw.decode("utf-8", errors="ignore").strip()
        if text:
            fragments.append(text)

    # Fallback: printable blocks from binary payload.
    for match in re.finditer(rb"[ -~]{6,}", pdf_bytes):
        text = match.group(0).decode("utf-8", errors="ignore").strip()
        if text:
            fragments.append(text)

    return fragments


def _normalize_text(fragments: list[str]) -> str:
    noise_tokens = {
        "obj",
        "endobj",
        "stream",
        "endstream",
        "xref",
        "trailer",
        "startxref",
        "catalog",
        "pages",
        "font",
        "type",
    }

    unique: list[str] = []
    seen: set[str] = set()

    for item in fragments:
        cleaned = " ".join(item.split())
        lowered = cleaned.lower().strip("/")
        if not cleaned:
            continue
        if lowered in noise_tokens:
            continue
        if cleaned in seen:
            continue
        seen.add(cleaned)
        unique.append(cleaned)

    if not unique:
        return "Mock conversion completed: no readable text was detected in this PDF."
    return "\n".join(unique)


@app.post(
    "/convert",
    summary="Convert a PDF file to Text",
    description="Upload a PDF file to convert it into Text format.",
    responses={
        200: {"description": "Successfully converted PDF to text"},
        400: {"description": "Bad Request - Invalid input or missing file"},
        500: {"description": "Internal Server Error - Conversion failed"},
    },
)
async def convert_pdf(file: UploadFile = File(default=None)):
    if file is None:
        return JSONResponse(
            status_code=400,
            content={"error": "Bad Request - Invalid input or missing file"},
        )

    try:
        content = await file.read()
    except Exception:
        return JSONResponse(
            status_code=500,
            content={"error": "Internal Server Error - Conversion failed"},
        )
    finally:
        await file.close()

    if not content:
        return JSONResponse(
            status_code=400,
            content={"error": "Bad Request - Invalid input or missing file"},
        )

    if not content.startswith(b"%PDF"):
        return JSONResponse(
            status_code=400,
            content={"error": "Bad Request - Invalid input or missing file"},
        )

    try:
        fragments = _extract_candidate_fragments(content)
        text = _normalize_text(fragments)
        return Response(content=text, media_type="text/plain")
    except Exception:
        return JSONResponse(
            status_code=500,
            content={"error": "Internal Server Error - Conversion failed"},
        )


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=5000)
