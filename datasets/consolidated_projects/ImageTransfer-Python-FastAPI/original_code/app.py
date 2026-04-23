import os
import uuid
import json
import mimetypes
import imghdr
from pathlib import Path
from threading import Lock
from typing import Dict

from fastapi import FastAPI, File, UploadFile, HTTPException, Response, status, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
import uvicorn

# ---------- Configuration ----------
BASE_DIR = Path(__file__).parent
IMAGE_DIR = BASE_DIR / "images"
MAPPING_FILE = IMAGE_DIR / "mapping.json"
MAX_UPLOAD_SIZE = 10 * 1024 * 1024  # 10 MB
ALLOWED_IMAGE_TYPES = {
    "jpeg": ".jpg",
    "png": ".png",
    "gif": ".gif",
    "bmp": ".bmp",
    "webp": ".webp",
    "tiff": ".tiff",
}
# -----------------------------------

app = FastAPI(
    title="Image Upload and Share API",
    description="An API for uploading images and generating shareable links.",
    version="1.0.0",
)

# Ensure the image directory exists
IMAGE_DIR.mkdir(parents=True, exist_ok=True)

# In‑memory mapping and its lock
_id_to_filename: Dict[str, str] = {}
_mapping_lock = Lock()


def _load_mapping() -> None:
    """Load the id→filename mapping from disk (if present)."""
    if MAPPING_FILE.exists():
        try:
            with MAPPING_FILE.open("r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    _id_to_filename.update(data)
        except Exception:
            # Corrupted mapping file – start fresh
            pass


def _save_mapping() -> None:
    """Persist the current mapping atomically."""
    temp_file = MAPPING_FILE.with_suffix(".tmp")
    with temp_file.open("w", encoding="utf-8") as f:
        json.dump(_id_to_filename, f)
    # Restrict permissions (read/write for owner only)
    os.chmod(temp_file, 0o600)
    os.replace(temp_file, MAPPING_FILE)


_load_mapping()


class UploadResponse(BaseModel):
    id: str


@app.post(
    "/upload",
    summary="Upload an image. Accept all formats.",
    response_model=UploadResponse,
    responses={
        200: {"description": "Successful upload", "content": {"application/json": {"example": {"id": "uuid"}}}},
        400: {"description": "Bad request, invalid input"},
        500: {"description": "Internal server error"},
    },
)
async def upload_image(file: UploadFile = File(None)):
    """
    Accept an image file, validate it, store it on disk and return a unique identifier.
    """
    if file is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No file provided.",
        )

    # Read and validate the file in chunks to enforce size limit and detect image type
    total_read = 0
    first_chunk = b""
    chunks = []
    try:
        while True:
            chunk = await file.read(1024 * 1024)  # 1 MiB per iteration
            if not chunk:
                break
            if total_read == 0:
                first_chunk = chunk[:512]  # enough for imghdr
            total_read += len(chunk)
            if total_read > MAX_UPLOAD_SIZE:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="File size exceeds the allowed limit.",
                )
            chunks.append(chunk)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to read uploaded file.",
        )
    finally:
        await file.close()

    # Detect image type using imghdr
    image_type = imghdr.what(None, h=first_chunk)
    if image_type not in ALLOWED_IMAGE_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unsupported or invalid image format.",
        )

    # Generate a unique identifier and determine stored filename
    image_id = str(uuid.uuid4())
    extension = ALLOWED_IMAGE_TYPES[image_type]
    stored_filename = f"{image_id}{extension}"
    file_path = IMAGE_DIR / stored_filename

    # Write the file to disk
    try:
        with file_path.open("wb") as out_file:
            for chunk in chunks:
                out_file.write(chunk)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to store the uploaded file.",
        )

    # Update mapping atomically
    with _mapping_lock:
        _id_to_filename[image_id] = stored_filename
        try:
            _save_mapping()
        except Exception:
            # Cleanup the saved file if persisting mapping fails
            file_path.unlink(missing_ok=True)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to persist file mapping.",
            )

    return UploadResponse(id=image_id)


@app.get(
    "/images/{imageId}",
    summary="Share an image",
    responses={
        200: {
            "description": "The image file being viewed. Mimetype of original image is preserved.",
            "content": {"*/*": {"schema": {"type": "string", "format": "binary"}}},
        },
        404: {"description": "Image not found"},
        500: {"description": "Internal server error"},
    },
)
def get_image(imageId: str):
    """
    Retrieve an image by its identifier and return it with the original MIME type.
    The response is marked as `inline` so browsers display it rather than prompting a download.
    """
    with _mapping_lock:
        stored_filename = _id_to_filename.get(imageId)

    if not stored_filename:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Image not found.",
        )

    file_path = IMAGE_DIR / stored_filename
    if not file_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Image file missing.",
        )

    try:
        content = file_path.read_bytes()
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to read image file.",
        )

    # Determine MIME type based on file extension (safe because we control the extension)
    mime_type, _ = mimetypes.guess_type(stored_filename)
    if not mime_type:
        mime_type = "application/octet-stream"

    headers = {"Content-Disposition": "inline"}
    return Response(content=content, media_type=mime_type, headers=headers)


# ---------- Exception handlers ----------
@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    # Conform to the OpenAPI error schema
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": exc.detail if isinstance(exc.detail, str) else str(exc.detail)},
    )


@app.exception_handler(Exception)
async def generic_exception_handler(request: Request, exc: Exception):
    # Log the exception internally if needed (omitted for brevity)
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"error": "Internal server error"},
    )
# ------------------------------------------


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=5000)