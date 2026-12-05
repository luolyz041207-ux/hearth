"""慢启动的后端：故意晚 6 秒才监听，验证壳的等待循环。"""
import http.server, json, sys, time

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 7994
DELAY = float(sys.argv[2]) if len(sys.argv) > 2 else 6.0
time.sleep(DELAY)


class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"messages": []}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


http.server.HTTPServer(("127.0.0.1", PORT), H).serve_forever()
