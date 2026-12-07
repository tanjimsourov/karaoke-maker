"""Local playback-only static server with byte ranges for audio/video seeking."""
import argparse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re


class MediaHandler(SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header('Accept-Ranges', 'bytes')
        super().end_headers()

    def send_head(self):
        self.byte_range = None
        value = self.headers.get('Range')
        path = Path(self.translate_path(self.path))
        if not value or not path.is_file():
            return super().send_head()
        match = re.fullmatch(r'bytes=(\d*)-(\d*)', value)
        size = path.stat().st_size
        if not match or not size:
            self.send_error(416)
            return None
        start, end = match.groups()
        if start:
            start, end = int(start), min(int(end) if end else size - 1, size - 1)
        elif end:
            start, end = max(0, size - int(end)), size - 1
        else:
            self.send_error(416)
            return None
        if not 0 <= start <= end < size:
            self.send_error(416)
            return None
        stream = path.open('rb')
        stream.seek(start)
        self.byte_range = end - start + 1
        self.send_response(206)
        self.send_header('Content-Type', self.guess_type(str(path)))
        self.send_header('Content-Length', str(self.byte_range))
        self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
        self.end_headers()
        return stream

    def copyfile(self, source, outputfile):
        remaining = self.byte_range
        if remaining is None:
            return super().copyfile(source, outputfile)
        while remaining:
            data = source.read(min(64 * 1024, remaining))
            if not data:
                break
            outputfile.write(data)
            remaining -= len(data)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--directory', type=Path, required=True)
    p.add_argument('--port', type=int, default=0)
    args = p.parse_args()
    root = args.directory.resolve()
    if not root.is_dir():
        p.error('Directory not found')
    server = ThreadingHTTPServer(('127.0.0.1', args.port), partial(MediaHandler, directory=str(root)))
    print(f'PLAYBACK_URL=http://127.0.0.1:{server.server_port}', flush=True)
    server.serve_forever()


if __name__ == '__main__':
    main()
