# Compatibility shim for Python 3.13 where stdlib imghdr was removed.
def what(file, h=None):
    data = h
    if data is None:
        try:
            with open(file, 'rb') as fh:
                data = fh.read(32)
        except Exception:
            return None
    if not data:
        return None
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'png'
    if data.startswith(b'\xff\xd8'):
        return 'jpeg'
    if data.startswith(b'GIF87a') or data.startswith(b'GIF89a'):
        return 'gif'
    if data.startswith(b'BM'):
        return 'bmp'
    return None
