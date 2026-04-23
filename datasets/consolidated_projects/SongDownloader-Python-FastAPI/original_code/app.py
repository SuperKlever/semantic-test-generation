import os
from typing import Dict

from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel
import uvicorn

app = FastAPI(
    title="SongDownloader",
    description="A simple webapp API for providing the songs stored on this server",
    version="1.0.11",
)


def _mock_mp3_payload(track_name: str, duration_seconds: int) -> bytes:
    header = b"ID3\x04\x00\x00\x00\x00\x00!"
    metadata = f"MOCK_TRACK={track_name};DURATION={duration_seconds}s;".encode("utf-8")
    body = (metadata * 128)[:8192]
    return header + body


SONG_LIBRARY: Dict[str, bytes] = {
    "peters_mixtape.mp3": _mock_mp3_payload("Peter's Mixtape", 191),
    "sunrise_drive.mp3": _mock_mp3_payload("Sunrise Drive", 223),
    "lofi_focus.mp3": _mock_mp3_payload("LoFi Focus", 167),
}


class DownloadRequest(BaseModel):
    filename: str | None = None


@app.post(
    "/download",
    summary="Retrieve the chosen song from the server",
    description="Given the specified song as filename, the server returns a bytestream of that files content",
    responses={
        200: {"description": "Successful streaming of the song."},
        404: {"description": "File does not exist"},
        400: {"description": "Invalid input"},
    },
)
def download_song(payload: DownloadRequest):
    filename = (payload.filename or "").strip()
    if not filename:
        raise HTTPException(status_code=400, detail="Invalid input")
    if filename != os.path.basename(filename):
        raise HTTPException(status_code=400, detail="Invalid input")

    track = SONG_LIBRARY.get(filename)
    if track is None:
        raise HTTPException(status_code=404, detail="File does not exist")

    return Response(
        content=track,
        media_type="audio/mpeg",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=5000)
