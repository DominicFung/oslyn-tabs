"""Local HTTP server for the page-turn desk.

Binds to 127.0.0.1 and nothing else. There is no authentication because the
socket is not reachable from another machine. Do not put this behind a proxy.
"""

from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import sys
import threading
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from dashboard.paths import audio_ext, part_number, relative_under, require_id
from dashboard.runs import RunManager
from dashboard.s3io import upload_take
from dashboard.takes import TakeStore

STATIC = Path(__file__).resolve().parent / "static"
LOOPBACK = {"127.0.0.1", "::1"}


class App:
    def __init__(self, ml_root: Path, data_dir: Path, runs_dir: Path):
        self.ml_root = Path(ml_root)
        self.takes = TakeStore(Path(data_dir))
        self.runs = RunManager(Path(runs_dir), self.ml_root)
        self.takes.ensure()
        self.s3_lock = threading.Lock()
        from dashboard.infer import LiveDesk

        self.live = LiveDesk()

    @property
    def config_path(self) -> Path:
        return self.ml_root / "config" / "default.yaml"


class DeskHandler(BaseHTTPRequestHandler):
    server_version = "TurnDesk/0.1"
    protocol_version = "HTTP/1.1"

    @property
    def app(self) -> App:
        return self.server.app  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:
        path = self.path.split("?", 1)[0]
        if path.endswith("/log") or path.endswith("/health"):
            return
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    def do_GET(self) -> None:
        self._handle()

    def do_POST(self) -> None:
        self._handle()

    def do_PUT(self) -> None:
        self._handle()

    def _handle(self) -> None:
        if self.client_address[0] not in LOOPBACK:
            self._json(403, {"error": "This desk is only available on this machine."})
            return
        try:
            self._route()
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
        except FileNotFoundError as exc:
            self._json(404, {"error": str(exc)})
        except Exception:
            traceback.print_exc()
            self._json(500, {"error": "The desk hit an error. The terminal has the detail."})

    def _parts(self) -> tuple[list[str], dict[str, list[str]]]:
        parsed = urllib.parse.urlsplit(self.path)
        parts = [urllib.parse.unquote(part) for part in parsed.path.split("/") if part]
        query = urllib.parse.parse_qs(parsed.query)
        return parts, query

    def _route(self) -> None:
        parts, query = self._parts()
        method = self.command
        if not parts:
            if method != "GET":
                raise ValueError("Open the desk with a browser.")
            self._send_file(STATIC / "index.html")
            return
        if parts[0] == "static" and len(parts) == 2 and method == "GET":
            self._send_file(self._static(parts[1]))
            return
        if parts[0] == "favicon.ico":
            self._json(204, {})
            return
        if parts[0] != "api":
            raise FileNotFoundError("Not found.")
        self._api(method, parts[1:], query)

    def _api(self, method: str, parts: list[str], query: dict[str, list[str]]) -> None:
        app = self.app
        if parts == ["health"] and method == "GET":
            self._json(200, {"ok": True, "bind": "127.0.0.1"})
            return
        if parts == ["config"] and method == "GET":
            self._json(200, _config_payload(app))
            return
        if parts == ["songs"] and method == "GET":
            self._json(200, {"songs": app.takes.list_songs()})
            return
        if parts == ["songs"] and method == "POST":
            self._json(200, {"song": app.takes.save_song(self._read_json())})
            return
        if len(parts) == 2 and parts[0] == "songs" and method == "GET":
            self._json(200, {"song": app.takes.get_song(parts[1])})
            return
        if parts == ["charts", "preview"] and method == "POST":
            self._json(200, _preview_chart(self._read_json()))
            return
        if parts == ["takes"] and method == "GET":
            song = query.get("songId", [""])[0] or None
            rows, hidden = app.takes.list_takes(song)
            self._json(200, {"takes": rows, "hidden": hidden})
            return
        if parts == ["takes", "chunk"] and method == "POST":
            self._json(200, app.takes.write_chunk(self._read_json()))
            return
        if parts == ["dataset", "rebuild"] and method == "POST":
            count = app.takes.publish()
            self._json(200, {"takes": count})
            return
        if len(parts) == 3 and parts[0] == "takes" and method == "GET":
            self._json(200, {"take": app.takes.detail(parts[1], parts[2])})
            return
        if len(parts) == 4 and parts[0] == "takes" and parts[3] == "notes" and method == "POST":
            body = self._read_json()
            self._json(200, app.takes.set_notes(parts[1], parts[2], body.get("tags"), bool(body.get("excluded"))))
            return
        if len(parts) == 4 and parts[0] == "takes" and parts[3] == "preview" and method == "POST":
            body = self._read_json()
            seed = int(body.get("seed") or 1)
            self._json(200, _preview_audio(app, parts[1], parts[2], seed))
            return
        if (
            len(parts) == 6
            and parts[0] == "takes"
            and parts[3] == "parts"
            and parts[5] == "audio"
            and method == "PUT"
        ):
            ext = audio_ext(query.get("ext", ["webm"])[0])
            name = app.takes.write_audio(parts[1], parts[2], part_number(parts[4]), ext, self._read_body(80_000_000))
            self._json(200, {"audio": name})
            return
        if len(parts) == 5 and parts[0] == "takes" and parts[3] == "audio" and method == "GET":
            self._send_file(app.takes.audio_file(parts[1], parts[2], parts[4]))
            return
        if len(parts) == 4 and parts[0] == "takes" and parts[3] == "mix.wav" and method == "GET":
            payload, rate = _mix_wav(app, parts[1], parts[2])
            self._bytes(200, payload, "audio/wav")
            return
        if parts == ["models"] and method == "GET":
            from dashboard.infer import list_models

            self._json(200, {"models": list_models(app.ml_root)})
            return
        if parts == ["try"] and method == "POST":
            self._json(200, _try_take(app, self._read_json()))
            return
        if parts == ["try", "live"] and method == "POST":
            self._json(200, _try_live(app, self._read_json()))
            return
        if parts == ["runs"] and method == "GET":
            self._json(200, {"runs": app.runs.list_runs()})
            return
        if parts == ["runs"] and method == "POST":
            body = self._read_json()
            kind = str(body.get("kind") or "")
            self._json(200, {"run": app.runs.start(kind, body)})
            return
        if len(parts) == 2 and parts[0] == "runs" and method == "GET":
            self._json(200, {"run": app.runs.get(parts[1])})
            return
        if len(parts) == 3 and parts[0] == "runs" and parts[2] == "log" and method == "GET":
            offset = int(query.get("offset", ["0"])[0] or 0)
            self._json(200, app.runs.read_log(parts[1], offset))
            return
        if len(parts) == 3 and parts[0] == "runs" and parts[2] == "stop" and method == "POST":
            self._json(200, {"run": app.runs.stop(parts[1])})
            return
        if parts == ["s3", "upload"] and method == "POST":
            self._json(200, _upload(app, self._read_json()))
            return
        if parts == ["s3", "export"] and method == "POST":
            body = self._read_json()
            body["kind"] = "export_s3"
            self._json(200, {"run": app.runs.start("export_s3", body)})
            return
        if parts == ["s3", "refresh"] and method == "POST":
            body = self._read_json()
            self._json(200, {"run": _start_refresh(app, body)})
            return
        if parts == ["s3", "sync"] and method == "POST":
            body = self._read_json()
            try:
                run = _start_refresh(app, body)
            except ValueError as exc:
                if "already running" in str(exc):
                    current = next((item for item in app.runs.list_runs() if item.get("status") == "running"), None)
                    self._json(200, {"busy": True, "run": current, "error": str(exc)})
                    return
                raise
            self._json(200, {"busy": False, "run": run})
            return
        if len(parts) == 4 and parts[0] == "takes" and parts[3] == "delete" and method == "POST":
            self._json(200, _delete_take(app, parts[1], parts[2], self._read_json()))
            return
        raise FileNotFoundError("Not found.")

    def _read_body(self, limit: int) -> bytes:
        length = self.headers.get("Content-Length")
        if length is None:
            raise ValueError("Missing Content-Length.")
        try:
            count = int(length)
        except ValueError as exc:
            raise ValueError("Missing Content-Length.") from exc
        if count < 0 or count > limit:
            raise ValueError("Request is too large.")
        return self.rfile.read(count) if count else b""

    def _read_json(self, limit: int = 4_000_000) -> dict[str, Any]:
        raw = self._read_body(limit)
        if not raw:
            return {}
        try:
            payload = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError("Expected JSON.") from exc
        if not isinstance(payload, dict):
            raise ValueError("Expected a JSON object.")
        return payload

    def _json(self, status: int, payload: dict[str, Any]) -> None:
        if status == 204:
            body = b""
        else:
            body = json.dumps(payload).encode("utf-8")
        self._bytes(status, body, "application/json; charset=utf-8")

    def _bytes(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _static(self, name: str) -> Path:
        if "/" in name or "\\" in name or name.startswith("."):
            raise FileNotFoundError("Not found.")
        path = (STATIC / name).resolve()
        if STATIC.resolve() not in path.parents:
            raise FileNotFoundError("Not found.")
        if not path.is_file():
            raise FileNotFoundError("Not found.")
        return path

    def _send_file(self, path: Path) -> None:
        if not path.is_file():
            raise FileNotFoundError("Not found.")
        data = path.read_bytes()
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if path.suffix == ".js":
            content_type = "text/javascript; charset=utf-8"
        elif path.suffix == ".css":
            content_type = "text/css; charset=utf-8"
        elif path.suffix == ".html":
            content_type = "text/html; charset=utf-8"
        self._bytes(200, data, content_type)


def _config_payload(app: App) -> dict[str, Any]:
    import torch

    from turn.config import load_config

    cfg = load_config(app.config_path if app.config_path.is_file() else None)
    devices = ["auto", "cpu"]
    mps = getattr(torch.backends, "mps", None)
    if mps is not None and mps.is_available():
        devices.append("mps")
    if torch.cuda.is_available():
        devices.append("cuda")
    keys = (
        "epochs", "batch_size", "lr", "device", "holdout_song", "holdout_fraction",
        "threshold", "cooldown_ms", "hop_ms", "sample_rate",
    )
    return {"devices": devices, "defaults": {key: cfg.get(key) for key in keys}}


def _preview_chart(body: dict[str, Any]) -> dict[str, Any]:
    from turn.chords import semitones_between, transpose_chart

    from dashboard.charts import build_chart, transpose_pages
    from dashboard.takes import clean_chords, clean_pages

    sheet = str(body.get("chordSheet") or "")
    if len(sheet) > 100_000:
        raise ValueError("That chord sheet is too long.")
    chart_key = str(body.get("chartKey") or body.get("key") or "C").strip() or "C"
    key = str(body.get("key") or chart_key).strip() or chart_key
    if sheet.strip():
        built = build_chart(sheet, chart_key, key)
        return {"pages": built["pages"], "chords": built["chords"], "key": built["key"], "chartKey": built["chartKey"]}
    chords = clean_chords(body.get("chords"))
    pages = clean_pages(body.get("pages"))
    shift = semitones_between(chart_key, key)
    if shift and chords:
        chords, _shifted = transpose_chart(chords, chart_key, shift)
        pages = clean_pages(transpose_pages(pages, shift))
    return {"pages": pages, "chords": chords, "key": key, "chartKey": chart_key}


def _load_cfg_wave(app: App, song_id: str, session_id: str) -> tuple[Any, dict[str, Any], dict[str, Any]]:
    from turn.audio import load_aligned_wave
    from turn.config import load_config

    record = app.takes.load_record(song_id, session_id)
    cfg = load_config(app.config_path if app.config_path.is_file() else None)
    try:
        wave = load_aligned_wave(record, cfg, None)
    except RuntimeError as exc:
        raise ValueError(str(exc)) from exc
    return wave, record, cfg


def _mix_wav(app: App, song_id: str, session_id: str) -> tuple[bytes, int]:
    from dashboard.wavio import encode_wav

    wave, _record, cfg = _load_cfg_wave(app, song_id, session_id)
    return encode_wav(wave, int(cfg["sample_rate"])), int(cfg["sample_rate"])


def _preview_audio(app: App, song_id: str, session_id: str, seed: int) -> dict[str, Any]:
    from dashboard.preview import augmentation_preview
    from dashboard.wavio import encode_wav

    wave, record, cfg = _load_cfg_wave(app, song_id, session_id)
    preview = augmentation_preview(
        wave,
        list(record.get("events") or []),
        list(record.get("chords") or []),
        str(record.get("key") or "C"),
        cfg,
        seed,
        int(cfg["sample_rate"]),
    )
    wav = encode_wav(preview["wave"], int(cfg["sample_rate"]))
    return {
        "knobs": preview["knobs"],
        "key": preview["key"],
        "events": preview["events"],
        "wavBase64": base64.b64encode(wav).decode("ascii"),
    }


def _model_path(app: App, raw: object) -> Path:
    return relative_under(app.ml_root, str(raw or ""))


def _try_take(app: App, body: dict[str, Any]) -> dict[str, Any]:
    from dashboard.infer import trace_take

    song_id = require_id(body.get("songId"), "songId")
    session_id = require_id(body.get("sessionId"), "sessionId")
    path = _model_path(app, body.get("model"))
    record = app.takes.load_record(song_id, session_id)
    device = str(body.get("device") or "cpu")
    traced = trace_take(path, record, device, app.config_path)
    traced["songId"] = song_id
    traced["sessionId"] = session_id
    return traced


def _try_live(app: App, body: dict[str, Any]) -> dict[str, Any]:
    token = require_id(body.get("token"), "token")
    path = _model_path(app, body.get("model"))
    chords = body.get("chords")
    key = str(body.get("key") or "")
    if body.get("songId") and not chords:
        song = app.takes.get_song(str(body.get("songId")))
        chords = song.get("chords") or []
        key = key or str(song.get("key") or "C")
    if not isinstance(chords, list):
        chords = []
    return app.live.push(
        token,
        str(body.get("pcm") or ""),
        int(body.get("sampleRate") or 16000),
        int(body.get("page") or 0),
        chords,
        key or "C",
        path,
        bool(body.get("reset")),
        str(body.get("device") or "cpu"),
        app.config_path,
    )


def _start_refresh(app: App, body: dict[str, Any]) -> dict[str, Any]:
    if not app.s3_lock.acquire(blocking=False):
        raise ValueError("A job is already running. Stop it before starting another.")
    try:
        run = app.runs.start("refresh_s3", body)
    except Exception:
        app.s3_lock.release()
        raise

    def watch(run_id: str) -> None:
        try:
            app.runs.wait(run_id, timeout=60 * 60)
        except TimeoutError:
            pass
        finally:
            app.s3_lock.release()

    threading.Thread(target=watch, args=(run["id"],), name=f"s3-{run['id']}", daemon=True).start()
    return run


def _delete_take(app: App, song_id: str, session_id: str, body: dict[str, Any]) -> dict[str, Any]:
    if not body.get("confirm"):
        raise ValueError("Confirm the delete before removing this take.")
    song_id = require_id(song_id, "songId")
    session_id = require_id(session_id, "sessionId")
    bucket = str(body.get("bucket") or os.environ.get("OSLYN_BUCKET", "")).strip()
    profile = str(body.get("profile") or os.environ.get("AWS_PROFILE", "")).strip()
    region = str(body.get("region") or "us-east-1").strip() or "us-east-1"
    if not bucket:
        raise ValueError("Set a bucket name or OSLYN_BUCKET.")
    if any(item.get("status") == "running" for item in app.runs.list_runs()):
        raise ValueError("A job is already running. Stop it before deleting a take.")
    if not app.s3_lock.acquire(blocking=False):
        raise ValueError("A sync is running. Try again when it finishes.")
    try:
        from turn.export_data import _client
        from turn.trash import soft_delete_remote

        try:
            client = _client(profile, region)
        except SystemExit as exc:
            message = exc.code if isinstance(exc.code, str) and exc.code else "AWS profile was not found."
            raise ValueError(message) from exc
        remote = soft_delete_remote(client, bucket, song_id, session_id, app.takes.root)
        removed = app.takes.remove_local_take(song_id, session_id)
        return {"remote": remote, "removed": removed}
    finally:
        app.s3_lock.release()


def _upload(app: App, body: dict[str, Any]) -> dict[str, Any]:
    song_id = require_id(body.get("songId"), "songId")
    session_id = require_id(body.get("sessionId"), "sessionId")
    detail = app.takes.detail(song_id, session_id)
    bucket = str(body.get("bucket") or os.environ.get("OSLYN_BUCKET", "")).strip()
    profile = str(body.get("profile") or os.environ.get("AWS_PROFILE", "")).strip()
    region = str(body.get("region") or os.environ.get("AWS_REGION") or "us-east-1").strip()
    return upload_take(
        app.takes.take_dir(song_id, session_id),
        bucket,
        profile,
        region,
        song_id,
        session_id,
        str(detail.get("recordedAt") or ""),
    )


class DeskServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, port: int, app: App):
        super().__init__(("127.0.0.1", port), DeskHandler)
        self.app = app


def make_server(port: int, app: App) -> DeskServer:
    """Listen on the loopback interface. Any other address is refused."""
    return DeskServer(port, app)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Local page-turn training dashboard.")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--data", default="data", help="Dataset directory. Takes land in <data>/takes.")
    parser.add_argument("--runs", default="runs", help="Training job history. Gitignored.")
    args = parser.parse_args(argv)
    root = Path.cwd()
    if not (root / "turn").is_dir() or not (root / "dashboard").is_dir():
        root = Path(__file__).resolve().parents[1]
        os.chdir(root)
    data = Path(args.data)
    runs = Path(args.runs)
    if not data.is_absolute():
        data = root / data
    if not runs.is_absolute():
        runs = root / runs
    app = App(root, data, runs)
    try:
        server = make_server(args.port, app)
    except OSError as exc:
        raise SystemExit(f"Could not listen on 127.0.0.1:{args.port}. {exc}") from exc
    url = f"http://127.0.0.1:{server.server_address[1]}"
    print(f"Turn desk  {url}")
    print(f"data  {data}")
    print(f"runs  {runs}")
    print("Listening on 127.0.0.1 only.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
