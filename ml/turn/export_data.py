"""Download Follow me / Train me takes and write a local dataset.

Audio stays under the output directory, which is gitignored. Credentials come
from the local AWS profile (or the default chain). Nothing in this file is a
secret, and nothing here creates AWS resources.

Listing ``follow-recordings/<songId>/`` needs ``s3:ListBucket``. The Amplify
SSR role only allows ``s3:PutObject`` on that prefix, so those credentials
get AccessDenied on list. A known take prefix can still be fetched with
GetObject, and if the signed request is denied the public object URL is tried,
because the bucket is created with public read.
"""

from __future__ import annotations

import json
import os
import shutil
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from turn.chart import parse_chord_sheet
from turn.chords import semitones_between, transpose_chart
from turn.manifest import discover_takes, group_take_folders, load_take_directory, song_id_from_key

LIST_DENIED = (
    "AccessDenied listing s3://{bucket}/{prefix}. "
    "Listing takes needs s3:ListBucket on the bucket for follow-recordings/ "
    "and s3:GetObject on follow-recordings/*. "
    "The Amplify SSR role only allows s3:PutObject on follow-recordings/*, "
    "so that role, and any user without ListBucket, gets AccessDenied. "
    "Use a profile that can list the bucket (the repo's local profile is a1), "
    "or pass --prefix for one take folder you already know. "
    "GetObject of a known key can still succeed when the bucket's public read policy allows it."
)


class AccessDenied(RuntimeError):
    pass


def list_denied_message(bucket: str, prefix: str) -> str:
    return LIST_DENIED.format(bucket=bucket, prefix=prefix)


def _safe(value: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in value).strip("._")
    return cleaned or "take"


def _relative(path: Path, root: Path) -> str:
    try:
        return str(path.resolve().relative_to(root.resolve()))
    except ValueError:
        return str(path.resolve())


def _public_record(record: dict[str, Any], root: Path) -> dict[str, Any]:
    audio = []
    for item in record.get("audio") or []:
        audio.append({"path": _relative(Path(item["path"]), root), "start_ms": item.get("start_ms", 0)})
    fetched = record.get("fetched_chart") or ""
    if fetched:
        fetched = _relative(Path(fetched), root)
    return {
        "id": record.get("id"),
        "song_id": record.get("song_id"),
        "session_id": record.get("session_id"),
        "title": record.get("title") or "",
        "key": record.get("key") or "C",
        "chart_key": record.get("chart_key") or record.get("key") or "C",
        "capo": record.get("capo"),
        "mode": record.get("mode") or "",
        "duration_ms": int(record.get("duration_ms") or 0),
        "events": record.get("events") or [],
        "chords": record.get("chords") or [],
        "audio": audio,
        "chart_source": record.get("chart_source") or "missing",
        "fetched_chart": fetched,
        "finished": bool(record.get("finished")),
    }


def chords_from_payload(payload: dict[str, Any]) -> tuple[list[dict[str, Any]], str] | None:
    if isinstance(payload.get("chords"), list) and payload["chords"]:
        key = str(payload.get("key") or payload.get("chordSheetKey") or "C")
        return list(payload["chords"]), key
    sheet = payload.get("chordSheet")
    if isinstance(sheet, str) and sheet.strip():
        key = str(payload.get("chordSheetKey") or payload.get("key") or "C")
        return parse_chord_sheet(sheet), key
    return None


def load_chart_file(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        return None
    return payload


def fetch_appsync_song(song_id: str) -> dict[str, Any] | None:
    endpoint = os.environ.get("OSLYN_APPSYNC_ENDPOINT", "").strip()
    api_key = os.environ.get("OSLYN_APPSYNC_API_KEY", "").strip()
    user_id = os.environ.get("OSLYN_USER_ID", "").strip()
    if not endpoint or not api_key or not user_id:
        return None
    band = os.environ.get("OSLYN_BAND_ID", "").strip()
    query = """
      query GetSongForSheet($songId: ID!, $userId: ID!, $bandId: ID) {
        getSong(songId: $songId, userId: $userId, bandId: $bandId) {
          songId
          title
          artist
          chordSheet
          chordSheetKey
        }
      }
    """
    variables: dict[str, Any] = {"songId": song_id, "userId": user_id}
    if band:
        variables["bandId"] = band
    request = urllib.request.Request(
        endpoint,
        data=json.dumps({"query": query, "variables": variables}).encode("utf-8"),
        headers={"content-type": "application/json", "x-api-key": api_key},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        print(f"chart fetch for {song_id} failed with HTTP {exc.code}")
        return None
    except urllib.error.URLError as exc:
        print(f"chart fetch for {song_id} failed: {exc.reason}")
        return None
    song = ((body or {}).get("data") or {}).get("getSong")
    if not isinstance(song, dict):
        errors = body.get("errors") if isinstance(body, dict) else None
        if errors:
            print(f"chart fetch for {song_id} returned no song")
        return None
    return song


def apply_chart(record: dict[str, Any], payload: dict[str, Any] | None, source: str, directory: Path) -> None:
    if payload is not None:
        target = directory / "fetched-chart.json"
        target.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        record["fetched_chart"] = str(target)
    if record.get("chords"):
        record["chart_source"] = "manifest"
        return
    parsed = chords_from_payload(payload) if payload else None
    if not parsed or not parsed[0]:
        record["chart_source"] = "missing"
        return
    chords, origin_key = parsed
    shift = semitones_between(origin_key, str(record.get("key") or origin_key))
    shifted, _key = transpose_chart(chords, origin_key, shift)
    record["chords"] = shifted
    record["chart_source"] = source


def _chart_for(song_id: str, charts_dir: Path | None) -> tuple[dict[str, Any] | None, str]:
    if charts_dir is not None:
        local = load_chart_file(charts_dir / f"{song_id}.json")
        if local:
            return local, "local"
    remote = fetch_appsync_song(song_id)
    if remote:
        return remote, "appsync"
    return None, ""


def _copy_tree(source: Path, dest: Path) -> None:
    if source.resolve() == dest.resolve():
        return
    dest.mkdir(parents=True, exist_ok=True)
    for path in source.iterdir():
        if path.is_file():
            shutil.copy2(path, dest / path.name)


def import_local(source: Path, out: Path, mode: str, charts_dir: Path | None) -> list[dict[str, Any]]:
    written: list[dict[str, Any]] = []
    for record in discover_takes(source):
        if mode and mode != "all" and record.get("mode") != mode:
            continue
        directory = Path(record.get("directory") or "")
        if not directory.is_dir():
            continue
        dest = out / "takes" / _safe(str(record.get("song_id") or "song")) / _safe(str(record.get("session_id") or directory.name))
        _copy_tree(directory, dest)
        loaded = load_take_directory(dest)
        if loaded is None:
            continue
        payload, chart_source = _chart_for(str(loaded.get("song_id") or ""), charts_dir)
        apply_chart(loaded, payload, chart_source, dest)
        written.append(_public_record(loaded, out))
    return written


def _http_get(bucket: str, key: str, region: str) -> bytes | None:
    url = f"https://{bucket}.s3.{region}.amazonaws.com/{quote(key, safe='/')}"
    try:
        with urllib.request.urlopen(url, timeout=120) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 404):
            return None
        raise


def _getter(client: Any, bucket: str, region: str) -> Callable[[str], bytes | None]:
    from botocore.exceptions import ClientError

    def read(key: str) -> bytes | None:
        try:
            response = client.get_object(Bucket=bucket, Key=key)
            body = response["Body"].read()
            return body if body else b""
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in ("NoSuchKey", "404", "NotFound"):
                return None
            if code in ("AccessDenied", "403"):
                public = _http_get(bucket, key, region)
                if public is None:
                    raise AccessDenied(
                        f"AccessDenied reading s3://{bucket}/{key}. "
                        "Signed GetObject was denied, and the public object URL was not readable. "
                        "The Amplify role can PutObject on follow-recordings/* only."
                    ) from exc
                return public
            raise

    return read


def _probe_files(read: Callable[[str], bytes | None], prefix: str) -> dict[str, bytes] | None:
    prefix = prefix if prefix.endswith("/") else f"{prefix}/"
    files: dict[str, bytes] = {}
    manifest = read(prefix + "manifest.json")
    if manifest is not None:
        files["manifest.json"] = manifest
        header = json.loads(manifest.decode("utf-8"))
        wanted: list[str] = []
        for chunk in header.get("chunks") or []:
            for field in ("session", "audio"):
                name = chunk.get(field)
                if isinstance(name, str):
                    wanted.append(name)
        named_parts = [name for name in wanted if name.startswith("part-") and name.endswith(".json")]
        if named_parts:
            for name in wanted:
                body = read(prefix + name)
                if body is not None:
                    files[name] = body
        else:
            for index in range(1, 48):
                name = f"part-{index:04d}.json"
                body = read(prefix + name)
                if body is None:
                    break
                files[name] = body
                audio_name = f"part-{index:04d}.webm"
                audio = read(prefix + audio_name)
                if audio is not None:
                    files[audio_name] = audio
        return files
    session = read(prefix + "session.json")
    if session is None:
        return None
    files["session.json"] = session
    for name in ("audio.webm", "audio.wav"):
        body = read(prefix + name)
        if body is not None:
            files[name] = body
    return files


def _write_files(dest: Path, files: dict[str, bytes]) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for name, body in files.items():
        target = dest / name
        if "/" in name or name.startswith("."):
            continue
        target.write_bytes(body)


def _finish_download(
    dest: Path,
    out: Path,
    charts_dir: Path | None,
    mode: str,
) -> dict[str, Any] | None:
    loaded = load_take_directory(dest)
    if loaded is None:
        return None
    if mode and mode != "all" and loaded.get("mode") != mode:
        return None
    payload, source = _chart_for(str(loaded.get("song_id") or ""), charts_dir)
    apply_chart(loaded, payload, source, dest)
    return _public_record(loaded, out)


def song_ids_from_keys(keys: list[str], root: str = "follow-recordings") -> list[str]:
    """Song ids that appear under ``root/``, in first-seen order.

    A jam take lives at ``follow-recordings/<songId>/<jamId>/<stamp>-<session>/``.
    The song id is the first segment after the root, not the jam id.
    """
    root_name = root.strip("/")
    found: list[str] = []
    seen: set[str] = set()
    for key in keys:
        parts = [part for part in key.split("/") if part]
        if root_name not in parts:
            continue
        index = parts.index(root_name)
        if index + 1 >= len(parts):
            continue
        song_id = parts[index + 1]
        if not song_id or song_id in seen:
            continue
        seen.add(song_id)
        found.append(song_id)
    return found


def local_take_dir(out: Path, folder: str, root: str = "follow-recordings") -> Path:
    """Where ``download_s3`` writes one take folder."""
    song_id = song_id_from_key(folder, root.strip("/"))
    leaf = folder.rstrip("/").split("/")[-1] if folder.strip("/") else "take"
    return out / "takes" / _safe(song_id or "song") / _safe(leaf or "take")


def local_take_exists(out: Path, folder: str, root: str = "follow-recordings") -> bool:
    dest = local_take_dir(out, folder, root)
    return (dest / "manifest.json").is_file() or (dest / "session.json").is_file()


def plan_refresh(keys: list[str], out: Path, root: str = "follow-recordings") -> dict[str, Any]:
    """Split remote take folders into ones already on disk and ones to fetch.

    This does not delete or write anything. A take counts as present when its
    local folder already has ``manifest.json`` or ``session.json``.
    """
    prefix = f"{root.strip('/')}/"
    folders = group_take_folders([key for key in keys if key.startswith(prefix)])
    download: list[str] = []
    skip: list[str] = []
    for folder in folders:
        if local_take_exists(out, folder, root):
            skip.append(folder)
        else:
            download.append(folder)
    return {
        "songs": song_ids_from_keys(keys, root),
        "remote": len(folders),
        "download": download,
        "skip": skip,
    }


def _mode_of_bytes(raw: bytes | None) -> str:
    if not raw:
        return "follow"
    try:
        header = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return "follow"
    if not isinstance(header, dict):
        return "follow"
    return str(header.get("mode") or "follow")


def _header_mode(files: dict[str, bytes]) -> str:
    return _mode_of_bytes(files.get("manifest.json") or files.get("session.json"))


def list_keys(client: Any, bucket: str, prefix: str) -> list[str]:
    from botocore.exceptions import ClientError

    keys: list[str] = []
    token = None
    while True:
        kwargs: dict[str, Any] = {"Bucket": bucket, "Prefix": prefix, "MaxKeys": 1000}
        if token:
            kwargs["ContinuationToken"] = token
        try:
            page = client.list_objects_v2(**kwargs)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in ("AccessDenied", "403"):
                raise AccessDenied(list_denied_message(bucket, prefix)) from exc
            raise
        for item in page.get("Contents") or []:
            key = item.get("Key")
            if key:
                keys.append(key)
        if not page.get("IsTruncated"):
            break
        token = page.get("NextContinuationToken")
    return keys


def _client(profile: str, region: str) -> Any:
    import boto3
    from botocore.exceptions import NoCredentialsError, ProfileNotFound

    try:
        if profile:
            session = boto3.Session(profile_name=profile, region_name=region)
        else:
            session = boto3.Session(region_name=region)
        return session.client("s3")
    except ProfileNotFound as exc:
        raise SystemExit(f"AWS profile {profile!r} was not found. Run `aws configure --profile {profile}`.") from exc
    except NoCredentialsError as exc:
        raise SystemExit("No AWS credentials. Run `aws configure --profile a1` and pass --profile a1.") from exc


def download_s3(
    song_ids: list[str],
    prefixes: list[str],
    bucket: str,
    profile: str,
    region: str,
    root: str,
    out: Path,
    mode: str,
    charts_dir: Path | None,
    *,
    skip_existing: bool = False,
    keep_other_modes: bool = True,
) -> list[dict[str, Any]]:
    from botocore.exceptions import NoCredentialsError

    try:
        client = _client(profile, region)
    except NoCredentialsError as exc:
        raise SystemExit("No AWS credentials. Run `aws configure --profile a1` and pass --profile a1.") from exc
    read = _getter(client, bucket, region)
    written: list[dict[str, Any]] = []
    folders: list[str] = []
    if prefixes:
        folders.extend(prefix if prefix.endswith("/") else f"{prefix}/" for prefix in prefixes)
    for song_id in song_ids:
        prefix = f"{root.strip('/')}/{song_id}/"
        try:
            keys = list_keys(client, bucket, prefix)
        except NoCredentialsError as exc:
            raise SystemExit("No AWS credentials. Run `aws configure --profile a1` and pass --profile a1.") from exc
        except AccessDenied:
            raise SystemExit(list_denied_message(bucket, prefix))
        folders.extend(group_take_folders(keys))
    seen: set[str] = set()
    for folder in folders:
        if folder in seen:
            continue
        seen.add(folder)
        if skip_existing and local_take_exists(out, folder, root):
            print(f"skip {folder} already local")
            continue
        if not keep_other_modes and mode and mode != "all":
            prefix = folder if folder.endswith("/") else f"{folder}/"
            try:
                header_bytes = read(prefix + "manifest.json")
                if header_bytes is None:
                    header_bytes = read(prefix + "session.json")
            except AccessDenied as exc:
                raise SystemExit(str(exc)) from exc
            if header_bytes is not None and _mode_of_bytes(header_bytes) != mode:
                print(f"skip {folder} mode {_mode_of_bytes(header_bytes)}")
                continue
        try:
            files = _probe_files(read, folder)
        except AccessDenied as exc:
            raise SystemExit(str(exc)) from exc
        if not files:
            print(f"no manifest or session under s3://{bucket}/{folder}")
            continue
        dest = local_take_dir(out, folder, root)
        if not keep_other_modes and mode and mode != "all" and _header_mode(files) != mode:
            print(f"skip {folder} mode {_header_mode(files)}")
            continue
        _write_files(dest, files)
        record = _finish_download(dest, out, charts_dir, mode)
        if record is not None:
            written.append(record)
            print(f"saved {record['id']} audio={len(record['audio'])} events={len(record['events'])} chart={record['chart_source']}")
    return written


def refresh_s3(
    bucket: str,
    profile: str,
    region: str,
    root: str,
    out: Path,
    mode: str,
    charts_dir: Path | None,
) -> list[dict[str, Any]]:
    """List every take under ``root/`` and download the ones not already in ``out``.

    Local take folders are left as they are. Listing needs ``s3:ListBucket``.
    The Amplify role does not have it, and that failure names the missing permission.
    """
    from botocore.exceptions import NoCredentialsError

    prefix = f"{root.strip('/')}/"
    try:
        client = _client(profile, region)
    except NoCredentialsError as exc:
        raise SystemExit("No AWS credentials. Run `aws configure --profile a1` and pass --profile a1.") from exc
    try:
        keys = list_keys(client, bucket, prefix)
    except NoCredentialsError as exc:
        raise SystemExit("No AWS credentials. Run `aws configure --profile a1` and pass --profile a1.") from exc
    except AccessDenied:
        raise SystemExit(list_denied_message(bucket, prefix))
    plan = plan_refresh(keys, out, root)
    print(
        f"refresh songs {len(plan['songs'])}  remote {plan['remote']}  "
        f"already local {len(plan['skip'])}  to download {len(plan['download'])}  mode {mode}"
    )
    for song_id in plan["songs"]:
        print(f"song {song_id}")
    for folder in plan["skip"]:
        print(f"skip {folder} already local")
    records: list[dict[str, Any]] = []
    if plan["download"]:
        records = download_s3(
            [],
            plan["download"],
            bucket,
            profile,
            region,
            root,
            out,
            mode,
            charts_dir,
            skip_existing=True,
            keep_other_modes=False,
        )
    print(f"refresh done  downloaded {len(records)}  skipped {len(plan['skip'])}  mode {mode}")
    return records


def write_dataset(records: list[dict[str, Any]], out: Path) -> Path:
    """Write ``dataset.jsonl``, replacing any earlier row with the same take id."""
    out.mkdir(parents=True, exist_ok=True)
    path = out / "dataset.jsonl"
    by_id: dict[str, dict[str, Any]] = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                previous = json.loads(line)
                by_id[str(previous.get("id"))] = previous
    for record in records:
        by_id[str(record.get("id"))] = record
    merged = list(by_id.values())
    lines = [json.dumps(record, ensure_ascii=False) for record in merged]
    path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    with_audio = sum(1 for record in merged if record.get("audio"))
    print(f"takes {len(merged)}  with_audio {with_audio}  wrote {path}")
    if merged and with_audio == 0:
        print("None of these takes have audio. Training needs the webm parts (ffmpeg decodes them).")
    return path


def main(argv: list[str] | None = None) -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Download takes and write ml/data/dataset.jsonl.")
    parser.add_argument("--song-id", action="append", default=[], help="Repeat for each song. Lists follow-recordings/<songId>/")
    parser.add_argument("--prefix", action="append", default=[], help="One take prefix. Does not need ListBucket if GetObject works.")
    parser.add_argument("--from-dir", default="", help="Build the dataset from takes already on disk.")
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="List every song under follow-recordings/ and download takes that are not already in --out.",
    )
    parser.add_argument("--bucket", default=os.environ.get("OSLYN_BUCKET", ""))
    parser.add_argument("--profile", default=os.environ.get("AWS_PROFILE", ""))
    parser.add_argument("--region", default=os.environ.get("AWS_REGION", "") or os.environ.get("AWS_DEFAULT_REGION", "") or "us-east-1")
    parser.add_argument("--root", default="follow-recordings")
    parser.add_argument("--out", default="data")
    parser.add_argument("--charts", default="", help="Directory of <songId>.json chart files.")
    parser.add_argument("--mode", default="all", choices=["all", "train", "follow"])
    args = parser.parse_args(argv)
    out = Path(args.out)
    charts = Path(args.charts) if args.charts else None
    records: list[dict[str, Any]] = []
    if args.from_dir:
        records.extend(import_local(Path(args.from_dir), out, args.mode, charts))
    if args.refresh or args.song_id or args.prefix:
        if not args.bucket:
            raise SystemExit("Pass --bucket or set OSLYN_BUCKET. The name is oslynstudio-S3Stack.bucketName in web/cdk-outputs.json.")
    if args.refresh:
        records.extend(refresh_s3(
            args.bucket,
            args.profile,
            args.region,
            args.root,
            out,
            args.mode,
            charts,
        ))
    if args.song_id or args.prefix:
        records.extend(download_s3(
            args.song_id,
            args.prefix,
            args.bucket,
            args.profile,
            args.region,
            args.root,
            out,
            args.mode,
            charts,
        ))
    if not args.from_dir and not args.song_id and not args.prefix and not args.refresh:
        raise SystemExit("Pass --song-id, --prefix, --from-dir, or --refresh.")
    write_dataset(records, out)


if __name__ == "__main__":
    main()
