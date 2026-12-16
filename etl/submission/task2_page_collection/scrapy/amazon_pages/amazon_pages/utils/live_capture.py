"""Small single-page pilot recorder, not a retry/recovery scheduler."""
from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import json
import os
import time
import uuid
import logging
import traceback
from pathlib import Path
from urllib.parse import urlsplit
from amazon_pages.utils.state_io import replace_file

from protego import Protego

UTC = dt.timezone.utc


def now():
    return dt.datetime.now(UTC).isoformat()


def atomic_bytes(path, body):
    path = Path(path)
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    waits = (0.1, 0.3, 0.6)
    for attempt in range(4):
        step = "mkdir"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            step = "open_temporary"
            with temp.open("wb") as stream:
                step = "write"
                stream.write(body)
                step = "flush"
                stream.flush()
                step = "fsync"
                os.fsync(stream.fileno())
            step = "replace"
            replace_file(temp, path)
            if attempt:
                logging.getLogger(__name__).warning("atomic_write_recovered target=%s attempts=%s", path, attempt + 1)
            return {"attempts": attempt + 1}
        except OSError as exc:
            exc.atomic_write_context = {"step": step, "target": str(path), "temporary": str(temp),
                                        "attempts": attempt + 1}
            if isinstance(exc, PermissionError) and getattr(exc, "winerror", None) in (None, 5, 32, 33) and attempt < 3:
                time.sleep(waits[attempt])
                continue
            # Keep the old destination and staged bytes for inspection.
            raise


def error_details(error):
    """Call frames and OS diagnostics only: no exception text, locals or connection strings."""
    return {"type": type(error).__name__, "errno": getattr(error, "errno", None),
            "winerror": getattr(error, "winerror", None),
            "windows_replace_error": getattr(error, "windows_replace_error", None),
            "windows_replace_backup": getattr(error, "windows_replace_backup", None),
            "windows_restore_error": getattr(error, "windows_restore_error", None),
            "atomic_write": getattr(error, "atomic_write_context", None),
            "frames": [{"file": f.filename, "line": f.lineno, "function": f.name}
                       for f in traceback.extract_tb(error.__traceback__)]}


def atomic_json(path, value):
    atomic_bytes(path, (json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n").encode("utf-8"))


class PilotCapture:
    def __init__(self, root, run_id, target_url, ua):
        self.root = Path(root)
        self.run_dir = self.root / run_id
        self.run_dir.mkdir(parents=True, exist_ok=False)
        self.target_url, self.ua = target_url, ua
        self.origin = urlsplit(target_url).netloc
        self.pause_path = self.root / "source_pause.json"
        self.exchanges = []
        self.robots = None
        self.closed = False
        self.attempt_id = None
        self.last_product_response = None
        self.navigation_gate = None

    def event(self, **data):
        entry = {"at": now(), **data}
        with (self.run_dir / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
        return entry

    def check_pause(self):
        if self.pause_path.exists():
            data = json.loads(self.pause_path.read_text(encoding="utf-8"))
            if data.get("origin") == self.origin:
                from amazon_pages.utils.navigation_gate import SourcePausedError
                raise SourcePausedError("source_paused_requires_review")

    def pause(self, reason):
        if self.navigation_gate:
            from amazon_pages.utils.navigation_gate import NavigationGate
            NavigationGate(self.navigation_gate).stop(reason)
            if self.pause_path.exists():
                return
        atomic_json(self.pause_path, {"origin": self.origin, "reason": reason,
                                     "paused_at": now(), "run_dir": str(self.run_dir),
                                     "ua": self.ua, "resume": "explicit_review_required"})

    def request_started(self, request):
        sequence = len(self.exchanges) + 1
        # This hook runs before Scrapy's per-host delay queue. Do not claim
        # these timestamps are TCP send times or use them to prove spacing.
        record = {"sequence": sequence, "url": request.url, "queued_at": now(),
                  "kind": "robots" if request.meta.get("dont_obey_robotstxt") else "product",
                  "user_agent": request.headers.get(b"User-Agent", b"").decode("latin1")}
        if record["kind"] == "robots":
            record["robots_retry_index"] = request.meta.get("robots_retry_index", 0)
        self.exchanges.append(record)
        request.meta["pilot_exchange_index"] = sequence - 1
        self.event(event="request_queued", **record)

    def response_received(self, request, response):
        record = self.exchanges[request.meta["pilot_exchange_index"]]
        request.meta.update(known_http_status=response.status, known_final_url=response.url)
        began = time.monotonic()
        digest = hashlib.sha256(response.body).hexdigest()
        hash_seconds = time.monotonic()-began
        path = self.run_dir / f"{record['sequence']:03d}_{record['kind']}_{digest}.body.gz"
        began = time.monotonic()
        compressed = gzip.compress(response.body, mtime=0)
        compression_seconds = time.monotonic()-began
        began = time.monotonic()
        try:
            atomic_bytes(path, compressed)
        except OSError as exc:
            exc.http_status, exc.final_url = response.status, response.url
            raise
        record['persistence_timings'] = {'hash_seconds': hash_seconds, 'compression_seconds': compression_seconds,
                                        'snapshot_write_seconds': time.monotonic()-began}
        record.update(received_at=record.get("received_at", now()), requested_url=request.url,
                      url=response.url, http_status=response.status, body_sha256=digest,
                      storage_path=str(path.resolve()), stored_bytes=path.stat().st_size,
                      body_bytes=len(response.body), content_type=response.headers.get(b"Content-Type", b"").decode("latin1"),
                      response_headers={name: response.headers.get(name.encode(), b"").decode("latin1")
                                        for name in ("Content-Type", "Location", "Retry-After") if name.encode() in response.headers})
        if request.meta.get("browser_capture"):
            browser = request.meta["browser_capture"]
            if browser.get("snapshot_kind") == "rendered_dom":
                # The DOM is the primary gzip snapshot, not a second HTML file.
                browser.update(rendered_dom_path=str(path.resolve()), rendered_dom_storage_format="gzip")
                atomic_json(self.run_dir / f"{record['sequence']:03d}_browser.json", browser)
            record["browser_capture"] = browser
        self.event(event="response_saved", **record)
        if record["kind"] == "robots":
            text = response.body.decode("utf-8", errors="replace")
            # Rules may legitimately mention /errors_page/validateCaptcha in a
            # Disallow directive. Do not run product-page markers on rule paths.
            html_response = ("html" in record["content_type"].lower() or text.lstrip().startswith("<")
                             or any(tag in text.lower() for tag in ("<html", "<form", "<script")))
            valid = (response.status == 200 and "user-agent:" in text.lower() and not html_response
                     and urlsplit(response.url).netloc == self.origin
                     and request.meta.get("browser_capture", {}).get("main_document_finished") is not False)
            allowed = Protego.parse(text).can_fetch(self.target_url, self.ua) if valid else None
            self.robots = {**record, "valid_rules": valid, "allowed_for_target": allowed,
                           "parser": "protego", "target_url": self.target_url, "ua": self.ua}
            atomic_json(self.run_dir / "robots_decision.json", self.robots)
            if not valid or not allowed:
                self.pause("robots_disallowed" if valid else "robots_unavailable_or_unexpected_response")
        else:
            self.last_product_response = record
        return record

    def summary_data(self, **data):
        return {"at": now(), "target_url": self.target_url,
                    "attempt_id": self.attempt_id, "robots": self.robots, "exchanges": self.exchanges,
                    "scrapy_internal_retry": False,
                    "workflow_retry_limit": getattr(self, "workflow_retry_limit", 0),
                    "retry_index": getattr(self, "retry_index", 0),
                    "automatic_retry": getattr(self, "workflow_retry_limit", 0) > 0,
                    "robots_retry_limit": getattr(self, "robots_retry_limit", 0),
                    "robots_retries_used": getattr(self, "robots_retries_used", 0), **data}

    def summary(self, **data):
        atomic_json(self.run_dir / "result.json", self.summary_data(**data))
