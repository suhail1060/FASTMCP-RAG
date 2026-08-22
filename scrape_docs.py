"""
Fetch FastMCP docs (.md versions) and save locally, preserving folder structure.

Usage:
    python scrape_docs.py

Requires:
    pip install requests
"""

import time
from pathlib import Path

import requests

BASE_URL = "https://gofastmcp.com"
URLS_FILE = "urls.txt"
OUTPUT_DIR = Path("corpus")


def main():
    with open(URLS_FILE) as f:
        paths = [line.strip() for line in f if line.strip()]

    OUTPUT_DIR.mkdir(exist_ok=True)

    ok, failed = 0, []

    for path in paths:
        url = f"{BASE_URL}/{path}.md"
        out_file = OUTPUT_DIR / f"{path}.md"
        out_file.parent.mkdir(parents=True, exist_ok=True)

        try:
            resp = requests.get(url, timeout=15)
            resp.raise_for_status()
            out_file.write_text(resp.text, encoding="utf-8")
            print(f"OK   {path}  ({len(resp.text)} chars)")
            ok += 1
        except requests.RequestException as e:
            print(f"FAIL {path}  -> {e}")
            failed.append(path)

        time.sleep(0.3)  # be polite to the server

    print(f"\nDone. {ok} succeeded, {len(failed)} failed.")
    if failed:
        print("Failed paths:")
        for p in failed:
            print(f"  - {p}")


if __name__ == "__main__":
    main()