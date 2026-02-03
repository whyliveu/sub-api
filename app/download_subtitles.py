import csv
import gzip
import io
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
FILMS_CSV = DATA_DIR / "films_with_imdb.csv"
SUBTITLE_DIR = DATA_DIR / "subtitles"
REPORT_CSV = DATA_DIR / "subtitle_download_report.csv"

API_BASE = "https://api.opensubtitles.com/api/v1"


@dataclass
class SubtitleCandidate:
    score: float
    file_id: int
    file_name: str
    downloads: int
    hearing_impaired: bool


def sanitize_filename(value: str) -> str:
    value = value.replace("/", "-").replace("\\", "-")
    value = re.sub(r"\s+", " ", value).strip()
    return value


def load_films() -> List[Dict[str, str]]:
    with FILMS_CSV.open("r", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        return [row for row in reader]


def request_json(
    url: str,
    method: str,
    headers: Dict[str, str],
    payload: Optional[Dict[str, str]] = None,
    params: Optional[Dict[str, str]] = None,
    timeout: int = 20,
) -> Dict[str, object]:
    if params:
        query = urllib.parse.urlencode(params)
        url = f"{url}?{query}"
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers = {**headers, "Content-Type": "application/json"}
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def request_bytes(url: str, headers: Dict[str, str], timeout: int = 60) -> bytes:
    request = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def login(headers: Dict[str, str], username: Optional[str], password: Optional[str]) -> Optional[str]:
    if not username or not password:
        return None
    payload = request_json(
        f"{API_BASE}/login",
        method="POST",
        headers=headers,
        payload={"username": username, "password": password},
        timeout=20,
    )
    return payload.get("token")


def fetch_candidates(headers: Dict[str, str], imdb_id: str) -> List[SubtitleCandidate]:
    payload = request_json(
        f"{API_BASE}/subtitles",
        method="GET",
        headers=headers,
        params={
            "imdb_id": imdb_id,
            "languages": "en",
        },
        timeout=20,
    )
    candidates: List[SubtitleCandidate] = []
    for item in payload.get("data", []):
        attributes = item.get("attributes", {})
        hearing_impaired = bool(attributes.get("hearing_impaired"))
        downloads = int(attributes.get("download_count") or 0)
        for file_entry in attributes.get("files", []) or []:
            file_id = file_entry.get("file_id")
            if file_id is None:
                continue
            file_name = file_entry.get("file_name") or ""
            score = 0.0
            if hearing_impaired:
                score += 50
            if file_name.lower().endswith(".srt") or file_entry.get("format") == "srt":
                score += 30
            score += min(downloads, 20000) / 1000
            candidates.append(
                SubtitleCandidate(
                    score=score,
                    file_id=int(file_id),
                    file_name=file_name,
                    downloads=downloads,
                    hearing_impaired=hearing_impaired,
                )
            )
    return sorted(candidates, key=lambda item: item.score, reverse=True)


def request_download(headers: Dict[str, str], file_id: int) -> Tuple[str, str]:
    payload = request_json(
        f"{API_BASE}/download",
        method="POST",
        headers=headers,
        payload={"file_id": file_id},
        timeout=20,
    )
    link = payload.get("link")
    file_name = payload.get("file_name") or ""
    if not link:
        raise RuntimeError("Download link missing from OpenSubtitles response")
    return link, file_name


def save_subtitle(content: bytes, target_path: Path) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    if content.startswith(b"PK"):
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            srt_names = [name for name in archive.namelist() if name.lower().endswith(".srt")]
            if not srt_names:
                raise RuntimeError("ZIP does not contain .srt files")
            srt_name = max(srt_names, key=lambda name: archive.getinfo(name).file_size)
            with archive.open(srt_name) as handle:
                target_path.write_bytes(handle.read())
        return
    if content.startswith(b"\x1f\x8b"):
        decompressed = gzip.decompress(content)
        target_path.write_bytes(decompressed)
        return
    target_path.write_bytes(content)


def download_subtitle(headers: Dict[str, str], imdb_id: str, target_path: Path) -> Tuple[str, str]:
    candidates = fetch_candidates(headers, imdb_id)
    if not candidates:
        raise RuntimeError("No English subtitles found")
    best = candidates[0]
    link, file_name = request_download(headers, best.file_id)
    content = request_bytes(link, headers=headers, timeout=60)
    save_subtitle(content, target_path)
    return file_name, f"score={best.score:.2f} downloads={best.downloads} hearing_impaired={best.hearing_impaired}"


def main() -> None:
    api_key = os.environ.get("OPENSUBTITLES_API_KEY")
    if not api_key:
        raise SystemExit(
            "OPENSUBTITLES_API_KEY is not set. Create an API key in your OpenSubtitles.com profile "
            "and run: OPENSUBTITLES_API_KEY=your_key python -m app.download_subtitles"
        )

    username = os.environ.get("OPENSUBTITLES_USERNAME")
    password = os.environ.get("OPENSUBTITLES_PASSWORD")

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SUBTITLE_DIR.mkdir(parents=True, exist_ok=True)

    films = load_films()
    report_rows: List[Dict[str, str]] = []

    headers = {
        "Api-Key": api_key,
        "User-Agent": "SubtitleFetcher/1.0",
    }
    token = login(headers, username, password)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    else:
        print(
            "No OPENSUBTITLES_USERNAME/OPENSUBTITLES_PASSWORD provided. "
            "Some downloads may fail without a login token."
        )

    for film in films:
        era = film["era"]
        title = film["title"].strip()
        year = film["year"].strip()
        imdb_id = film.get("imdb_id", "").strip()
        if not imdb_id:
            report_rows.append({
                "era": era,
                "title": title,
                "year": year,
                "imdb_id": imdb_id,
                "status": "skipped",
                "message": "Missing IMDb ID",
                "subtitle_path": "",
                "source_file_name": "",
            })
            continue

        safe_title = sanitize_filename(title)
        target_path = SUBTITLE_DIR / era / f"{safe_title} ({year}).srt"

        try:
            file_name, detail = download_subtitle(headers, imdb_id, target_path)
            status = "downloaded"
            message = detail
            subtitle_path = str(target_path)
        except Exception as exc:  # noqa: BLE001
            status = "error"
            message = str(exc)
            subtitle_path = ""
            file_name = ""

        report_rows.append({
            "era": era,
            "title": title,
            "year": year,
            "imdb_id": imdb_id,
            "status": status,
            "message": message,
            "subtitle_path": subtitle_path,
            "source_file_name": file_name,
        })
        time.sleep(0.5)

    with REPORT_CSV.open("w", encoding="utf-8", newline="") as handle:
        fieldnames = [
            "era",
            "title",
            "year",
            "imdb_id",
            "status",
            "message",
            "subtitle_path",
            "source_file_name",
        ]
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(report_rows)

    print(f"Saved report to {REPORT_CSV}")


if __name__ == "__main__":
    main()
