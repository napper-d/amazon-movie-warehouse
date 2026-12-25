"""Loopback-only demo for R4. Reuses the same adapter and catalog as runner."""
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapter import Adapter, CATALOG, GRAPH, QUERIES, resolve_title
from bench.catalog import default_params
from verify import ALL

DEMO = ALL + ["G03"]


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, obj):
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/catalog":
            return self.reply(200, {q: [CATALOG[q]["title"], default_params(CATALOG[q])] for q in DEMO})
        if self.path != "/":
            return self.send_error(404)
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write((GRAPH/"demo/index.html").read_bytes())

    def do_POST(self):
        if self.path != "/query" or self.headers.get_content_type() != "application/json":
            return self.send_error(400)
        try:
            length = int(self.headers["Content-Length"])
            if not 0 < length <= 8192:
                raise ValueError("Invalid size")
            req = json.loads(self.rfile.read(length))
            q, params = req["query_id"], req["params"]
            if q not in DEMO or not isinstance(params,dict):
                raise ValueError("Invalid request")
            for k in ("limit","top_n"):
                if k in params and not 1<=int(params[k])<=100:
                    raise ValueError("演示页返回行数范围为 1 至 100")
            started = time.perf_counter()
            rows = db.execute(q,params)
            ms = round((time.perf_counter()-started)*1000,3)
            result = dict(ok=True, engine="graph", query_id=q, rows=rows, row_count=len(rows), engine_ms=ms)
            # Local demo only. Keep the benchmark response and its timing independent of this drill-down.
            if q == "B05" and len(rows) == 1:
                key = resolve_title(params.get("keyword", "Harry"))["alias_key"]
                result["lineage"] = db.session.run(
                    QUERIES["B05_lineage"], key=key, id=rows[0]["entity_id"]
                ).data()
            self.reply(200, result)
        except (KeyError,TypeError,ValueError) as exc:
            self.reply(400,dict(ok=False,error=str(exc)))
        except Exception as exc:
            self.reply(500,dict(ok=False,error=type(exc).__name__))


if __name__ == "__main__":
    db = Adapter()
    db.connect()
    try:
        with HTTPServer(("127.0.0.1",18765), Handler) as server:
            print("http://127.0.0.1:18765")
            server.serve_forever()
    finally:
        db.close()
