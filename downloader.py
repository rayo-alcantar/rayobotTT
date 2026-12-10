import requests
import shutil

def download_file(url: str, file_path: str) -> None:
    headers = {"User-Agent": "RayoBotTT/1.0"}
    with requests.get(url, headers=headers, stream=True, timeout=60) as r:
        r.raise_for_status()
        with open(file_path, "wb") as f:
            shutil.copyfileobj(r.raw, f)
