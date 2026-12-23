#!/usr/bin/env python3
"""Download and update Google Drive spreadsheet files via a Service Account.

Reads credentials from ``GOOGLE_SERVICE_ACCOUNT_JSON`` (raw JSON string,
base64-encoded JSON string, or path to a JSON key file). Never logs or prints
credential contents.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import requests
from google.auth.transport.requests import Request
from google.oauth2 import service_account

DRIVE_SCOPES = ["https://www.googleapis.com/auth/drive"]
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def extract_drive_file_id(value: str) -> str:
    """Extract a Google Drive file ID from a bare ID or Google Drive/Sheets URL."""
    s = (value or "").strip()
    if not s:
        raise ValueError("Drive file ID or URL is empty.")
    if "://" not in s:
        if re.fullmatch(r"[A-Za-z0-9_-]{10,}", s):
            return s
        raise ValueError(f"Invalid Google Drive file ID: {s!r}")

    match = re.search(r"/d/([A-Za-z0-9_-]{10,})", s)
    if match:
        return match.group(1)

    parsed = urlparse(s)
    qs = parse_qs(parsed.query)
    if "id" in qs and qs["id"] and re.fullmatch(r"[A-Za-z0-9_-]{10,}", qs["id"][0]):
        return qs["id"][0]

    raise ValueError(f"Could not extract Google Drive file ID from URL: {s!r}")


def _try_parse_json_obj(text: str) -> tuple[dict[str, Any] | None, str | None]:
    try:
        obj = json.loads(text, strict=False)
        if isinstance(obj, str):
            inner = obj.strip()
            if inner.startswith("{"):
                obj2 = json.loads(inner, strict=False)
                if isinstance(obj2, dict):
                    return obj2, None
        if isinstance(obj, dict):
            return obj, None
        return None, f"parsed type {type(obj).__name__}, expected dict"
    except json.JSONDecodeError as exc:
        return None, f"{exc.msg} (line {exc.lineno}, col {exc.colno})"


def _parse_service_account_info(raw_value: str) -> dict[str, Any]:
    val = (raw_value or "").lstrip("\ufeff").strip()
    if not val:
        raise RuntimeError("GOOGLE_SERVICE_ACCOUNT_JSON is empty.")

    candidate_path = Path(val)
    if "\n" not in val and len(val) < 512 and candidate_path.is_file():
        obj, err = _try_parse_json_obj(candidate_path.read_text(encoding="utf-8-sig"))
        if obj is not None:
            return obj
        raise RuntimeError(f"Service account file could not be parsed as JSON object: {err}")

    candidates = [val]
    if len(val) >= 2 and val[0] == "'" and val[-1] == "'":
        candidates.append(val[1:-1].strip())
    if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
        candidates.append(val[1:-1].strip())

    last_err: str | None = None
    for cand in candidates:
        obj, err = _try_parse_json_obj(cand)
        if obj is not None:
            return obj
        if cand.startswith("{"):
            last_err = err
        if cand.startswith('{\\"') or '\\"' in cand[:20]:
            unescaped = cand.replace('\\"', '"').replace("\\\\n", "\\n")
            obj2, err2 = _try_parse_json_obj(unescaped)
            if obj2 is not None:
                return obj2
            if last_err is None:
                last_err = err2

    # Try base64 decoding (stripping any embedded whitespace/newlines)
    b64_cand = re.sub(r"\s+", "", candidates[-1])
    try:
        decoded = base64.b64decode(b64_cand, validate=False).decode("utf-8", errors="ignore").lstrip("\ufeff").strip()
        if decoded.startswith("{"):
            obj, err = _try_parse_json_obj(decoded)
            if obj is not None:
                return obj
            last_err = err
    except Exception:
        pass

    diag = (
        f"len={len(val)}, starts_brace={val.startswith('{')}, "
        f"has_private_key={('private_key' in val)}, has_client_email={('client_email' in val)}"
    )
    if last_err:
        diag += f", json_error={last_err}"
    raise RuntimeError(
        f"GOOGLE_SERVICE_ACCOUNT_JSON could not be parsed as JSON, base64-encoded JSON, or a readable file path ({diag})."
    )


def load_service_account_credentials(env_var: str = "GOOGLE_SERVICE_ACCOUNT_JSON") -> tuple[service_account.Credentials, str]:
    raw_value = os.environ.get(env_var, "")
    if not raw_value.strip():
        raise RuntimeError(f"Environment variable {env_var} is not set.")
    info = _parse_service_account_info(raw_value)
    client_email = str(info.get("client_email", "(unknown service account)"))
    creds = service_account.Credentials.from_service_account_info(info, scopes=DRIVE_SCOPES)
    creds.refresh(Request())
    return creds, client_email


def _auth_headers(creds: service_account.Credentials) -> dict[str, str]:
    if not creds.token:
        creds.refresh(Request())
    return {"Authorization": f"Bearer {creds.token}"}


def _is_not_downloadable_error(resp: requests.Response) -> bool:
    if resp.status_code != 403:
        return False
    text = resp.text or ""
    return "fileNotDownloadable" in text or "Only files with binary content can be downloaded" in text


def download_file(file_ref: str, out_path: Path, env_var: str = "GOOGLE_SERVICE_ACCOUNT_JSON") -> None:
    file_id = extract_drive_file_id(file_ref)
    creds, client_email = load_service_account_credentials(env_var=env_var)
    headers = _auth_headers(creds)

    media_url = f"https://www.googleapis.com/drive/v3/files/{file_id}?alt=media&supportsAllDrives=true"
    resp = requests.get(media_url, headers=headers, timeout=60)
    if _is_not_downloadable_error(resp):
        export_url = (
            f"https://www.googleapis.com/drive/v3/files/{file_id}/export"
            f"?mimeType={XLSX_MIME}&supportsAllDrives=true"
        )
        resp = requests.get(export_url, headers=headers, timeout=60)

    if resp.status_code in (403, 404):
        raise RuntimeError(
            f"Drive download failed (HTTP {resp.status_code}) for file {file_id}. "
            f"Ensure the file is shared with {client_email} (Viewer or Editor)."
        )
    if not resp.ok:
        raise RuntimeError(f"Drive download failed (HTTP {resp.status_code}) for file {file_id}: {resp.text[:300]}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(out_path.parent), suffix=".xlsx.tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(resp.content)
        if not zipfile.is_zipfile(tmp_path):
            raise RuntimeError(f"Downloaded content for Drive file {file_id} is not a valid .xlsx archive.")
        os.replace(tmp_path, out_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)

    kb = len(resp.content) / 1024.0
    print(f"Downloaded Drive file {file_id} ({kb:.1f} KB) -> {out_path}")


def upload_file(file_ref: str, src_path: Path, env_var: str = "GOOGLE_SERVICE_ACCOUNT_JSON") -> None:
    file_id = extract_drive_file_id(file_ref)
    if not src_path.is_file() or not zipfile.is_zipfile(src_path):
        raise RuntimeError(f"Source file is missing or not a valid .xlsx archive: {src_path}")

    creds, client_email = load_service_account_credentials(env_var=env_var)
    headers = {
        **_auth_headers(creds),
        "Content-Type": XLSX_MIME,
    }
    data = src_path.read_bytes()
    upload_url = f"https://www.googleapis.com/upload/drive/v3/files/{file_id}?uploadType=media&supportsAllDrives=true"
    resp = requests.patch(upload_url, headers=headers, data=data, timeout=60)

    if resp.status_code in (403, 404):
        raise RuntimeError(
            f"Drive upload failed (HTTP {resp.status_code}) for file {file_id}. "
            f"Ensure the file is shared with {client_email} as Editor and the Google Drive API is enabled."
        )
    if not resp.ok:
        raise RuntimeError(f"Drive upload failed (HTTP {resp.status_code}) for file {file_id}: {resp.text[:300]}")

    kb = len(data) / 1024.0
    print(f"Updated Drive file {file_id} ({kb:.1f} KB)")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Sync .xlsx files with Google Drive via Service Account.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_dl = sub.add_parser("download", help="Download a Drive file (or export Google Sheet as .xlsx).")
    p_dl.add_argument("--file", required=True, help="Google Drive file ID or URL")
    p_dl.add_argument("--out", required=True, help="Destination local .xlsx path")

    p_up = sub.add_parser("upload", help="Update an existing Drive file in-place with a local .xlsx.")
    p_up.add_argument("--file", required=True, help="Google Drive file ID or URL")
    p_up.add_argument("--src", required=True, help="Source local .xlsx path")

    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        if args.command == "download":
            download_file(args.file, Path(args.out))
        elif args.command == "upload":
            upload_file(args.file, Path(args.src))
        return 0
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
