import http.server, json, sys

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 7999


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
