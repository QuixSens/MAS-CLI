"""HTTP range server for TV playback tests:  python rangeserver.py <port> <folder> [KB/s]  (default ~6000 KB/s)"""
import http.server, os, re, sys, time
ROOT = sys.argv[2]
RATE = float(sys.argv[3]) if len(sys.argv) > 3 else 6000.0   # KB/s
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        p = os.path.join(ROOT, self.path.lstrip('/').split('?')[0])
        if not os.path.isfile(p): self.send_error(404); return
        size = os.path.getsize(p); rng = self.headers.get('Range'); start, end = 0, size - 1
        if rng:
            m = re.match(r'bytes=(\d*)-(\d*)', rng)
            if m.group(1): start = int(m.group(1))
            if m.group(2): end = int(m.group(2))
            self.send_response(206); self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
        else: self.send_response(200)
        self.send_header('Accept-Ranges', 'bytes'); self.send_header('Content-Length', str(end - start + 1))
        self.send_header('Content-Type', 'video/x-matroska'); self.end_headers()
        try:
            with open(p, 'rb') as f:
                f.seek(start); left = end - start + 1
                while left > 0:
                    b = f.read(min(65536, left))
                    if not b: break
                    self.wfile.write(b); left -= len(b)
                    time.sleep(len(b) / 1024.0 / RATE)
        except (BrokenPipeError, ConnectionResetError): pass
    def log_message(self, *a): pass
http.server.ThreadingHTTPServer(('0.0.0.0', int(sys.argv[1])), H).serve_forever()
