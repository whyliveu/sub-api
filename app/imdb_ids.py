import csv
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Dict, List, Tuple

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
FILMS_CSV = DATA_DIR / "films.csv"
OUTPUT_CSV = DATA_DIR / "films_with_imdb.csv"
CACHE_FILE = DATA_DIR / "imdb_cache.json"
OMDB_URL = "https://www.omdbapi.com/"


class OmdbError(Exception):
    pass


def load_cache() -> Dict[str, Dict[str, str]]:
    if not CACHE_FILE.exists():
        return {}
    try:
        with CACHE_FILE.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except json.JSONDecodeError:
        return {}


def save_cache(cache: Dict[str, Dict[str, str]]) -> None:
    with CACHE_FILE.open("w", encoding="utf-8") as handle:
        json.dump(cache, handle, ensure_ascii=False, indent=2)


def cache_key(title: str, year: str) -> str:
    return f"{title} ({year})"


def fetch_imdb_id(api_key: str, title: str, year: str) -> str:
    params = {
        "apikey": api_key,
        "t": title,
        "y": year,
        "type": "movie",
    }
    query = urllib.parse.urlencode(params)
    request = urllib.request.Request(f"{OMDB_URL}?{query}", headers={"User-Agent": "IMDB-ID-Fetcher/1.0"})
    with urllib.request.urlopen(request, timeout=20) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if payload.get("Response") == "False":
        raise OmdbError(payload.get("Error", "Unknown OMDb error"))
    imdb_id = payload.get("imdbID")
    if not imdb_id:
        raise OmdbError("IMDb ID missing in OMDb response")
    return imdb_id


def fetch_with_retries(
    api_key: str,
    title: str,
    year: str,
    retries: int = 3,
    base_sleep: float = 1.5,
) -> Tuple[str, str]:
    last_error = ""
    for attempt in range(1, retries + 1):
        try:
            imdb_id = fetch_imdb_id(api_key, title, year)
            return imdb_id, "ok"
        except (urllib.error.URLError, urllib.error.HTTPError, OmdbError, ValueError) as exc:
            last_error = str(exc)
            if attempt < retries:
                time.sleep(base_sleep * attempt)
    return "", last_error


def load_films() -> List[Dict[str, str]]:
    with FILMS_CSV.open("r", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        return [row for row in reader]


def main() -> None:
    api_key = os.environ.get("OMDB_API_KEY")
    if not api_key:
        raise SystemExit(
            "OMDB_API_KEY is not set. Get a free key at https://www.omdbapi.com/apikey.aspx "
            "and run: OMDB_API_KEY=your_key python -m app.imdb_ids"
        )

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    cache = load_cache()
    films = load_films()

    rows = []
    for film in films:
        title = film["title"].strip()
        year = film["year"].strip()
        key = cache_key(title, year)
        cached = cache.get(key)
        if cached and cached.get("imdb_id"):
            imdb_id = cached["imdb_id"]
            status = "cached"
        else:
            imdb_id, status = fetch_with_retries(api_key, title, year)
            cache[key] = {
                "imdb_id": imdb_id,
                "status": status,
            }
        rows.append({
            "era": film["era"],
            "title": title,
            "year": year,
            "imdb_id": imdb_id,
            "imdb_status": status,
        })

    save_cache(cache)

    with OUTPUT_CSV.open("w", encoding="utf-8", newline="") as handle:
        fieldnames = ["era", "title", "year", "imdb_id", "imdb_status"]
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    print(f"Saved {len(rows)} rows to {OUTPUT_CSV}")


if __name__ == "__main__":
    main()
