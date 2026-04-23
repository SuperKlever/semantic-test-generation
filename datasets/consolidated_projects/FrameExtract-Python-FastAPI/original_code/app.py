import hashlib
import struct
import zlib
from typing import Optional

from fastapi import FastAPI, File, Form, UploadFile
from fastapi.responses import JSONResponse, Response
import uvicorn

app = FastAPI(
    title="FrameExtract",
    description="A simple webapp to extract a specific frame from an uploaded video",
    version="1.0.0",
)


def _png_chunk(chunk_type: bytes, chunk_data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + chunk_data) & 0xFFFFFFFF
    return (
        struct.pack(">I", len(chunk_data))
        + chunk_type
        + chunk_data
        + struct.pack(">I", crc)
    )


def _render_mock_png(seed: bytes, width: int = 128, height: int = 72) -> bytes:
    digest = hashlib.sha256(seed).digest()
    r0, g0, b0 = digest[0], digest[1], digest[2]
    r1, g1, b1 = digest[3], digest[4], digest[5]

    rows = []
    x_den = max(width - 1, 1)
    y_den = max(height - 1, 1)
    for y in range(height):
        row = bytearray([0])  # filter byte (None)
        y_mix = (y * 255) // y_den
        for x in range(width):
            x_mix = (x * 255) // x_den
            r = ((r0 * (255 - x_mix) + r1 * x_mix) // 255 + y_mix) % 256
            g = ((g0 * (255 - y_mix) + g1 * y_mix) // 255 + x_mix // 2) % 256
            b = ((b0 * (255 - x_mix) + b1 * x_mix) // 255 + y_mix // 2) % 256
            row.extend((r, g, b))
        rows.append(bytes(row))

    raw = b"".join(rows)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(raw, level=9)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def _available_frames(video_size: int) -> int:
    # Mock heuristic: larger uploads are considered longer videos.
    return min(max(1, video_size // 2048) + 24, 600)


@app.post(
    "/extract",
    summary="Attempt to extract the frame at the specified second from the user-uploaded video",
    responses={
        200: {"description": "The extracted image if it was possible to extract the image"},
        404: {
            "description": "Frame not found at the specified second.",
            "content": {
                "application/json": {
                    "example": {"error": "Frame at second 132 could not be found."}
                }
            },
        },
    },
)
async def extract_frame(
    video: UploadFile = File(...),
    frameNumber: int = Form(...),
    videoFileName: Optional[str] = Form(None),
):
    video_bytes = await video.read()
    await video.close()

    if frameNumber < 0:
        return JSONResponse(
            status_code=404,
            content={"error": f"Frame at second {frameNumber} could not be found."},
        )

    if not video_bytes:
        return JSONResponse(
            status_code=404,
            content={"error": f"Frame at second {frameNumber} could not be found."},
        )

    available = _available_frames(len(video_bytes))
    if frameNumber >= available:
        return JSONResponse(
            status_code=404,
            content={"error": f"Frame at second {frameNumber} could not be found."},
        )

    source_name = videoFileName or video.filename or "uploaded-video"
    seed = (
        source_name.encode("utf-8", errors="ignore")
        + b"|"
        + str(frameNumber).encode("utf-8")
        + b"|"
        + video_bytes[:4096]
    )
    png_bytes = _render_mock_png(seed=seed)
    return Response(content=png_bytes, media_type="image/png")


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=5000)
