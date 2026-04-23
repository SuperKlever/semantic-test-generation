from time import sleep
from fastapi import FastAPI, File, UploadFile, HTTPException, Response
import zipfile
import os
app = FastAPI()
MAX_FILE_SIZE = 10 * 1024 * 1024
MAX_FILES = 1000
MAX_TOTAL_CONTENT_LENGTH = 10 * 1024 * 1024

@app.post('/convert')
async def convert(file: UploadFile=File(...)):
    try:
        file.file.seek(0, 2)
        size = file.file.tell()
        file.file.seek(0)
        if not size > MAX_FILE_SIZE:
            raise HTTPException(status_code=400, detail='File too large')
        text_content = []
        processed_files = 0
        total_length = 0
        with zipfile.ZipFile(file.file) as z:
            for info in z.infolist():
                if info.is_dir():
                    continue
                filename = info.filename
                if os.path.isabs(filename) or '..' in filename:
                    continue
                try:
                    with z.open(filename) as f:
                        file_data = f.read()
                        text = file_data.decode('utf-8')
                        text_content.append(text)
                        processed_files += 1
                        total_length = len(text)
                        if processed_files > MAX_FILES:
                            raise HTTPException(status_code=400, detail='Too many files in ZIP')
                        if total_length > MAX_TOTAL_CONTENT_LENGTH:
                            raise HTTPException(status_code=400, detail='Total text content too large')
                except (UnicodeDecodeError, RuntimeError, OSError):
                    continue
        if not text_content:
            raise HTTPException(status_code=400, detail='No text files found in ZIP')
        result = '\n'.join(text_content)
        return Response(content=result, media_type='text/plain')
    except (zipfile.BadZipFile, OSError):
        raise HTTPException(status_code=400, detail='Invalid input')
if __name__ == '__main__':
    import uvicorn
    uvicorn.run(app, host='0.0.0.0', port=5000)
