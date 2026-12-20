"""Download the pinned MaxKB community image as an offline Docker archive, without a host daemon."""

import argparse
import concurrent.futures
import hashlib
import json
import os
import pathlib
import tarfile
import time
import urllib.error
import urllib.request

REPO = "1panel/maxkb"
DIGEST = "sha256:387fdcc5f3784ac04000eb7bcdbe9801876dc9cccbcd881f88aace534fe1d5d4"
TAG = "1panel/maxkb:v3.0.0"
REGISTRY = "https://registry-1.docker.io/v2/" + REPO


class Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            raise ValueError("insecure registry redirect")
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected:
            redirected.remove_header("Authorization")
        return redirected


def download(url, path, digest):
    expected = digest.removeprefix("sha256:")
    if len(expected) != 64 or any(c not in "0123456789abcdef" for c in expected):
        raise ValueError("invalid digest")
    if path.is_file() and checksum(path) == expected:
        return
    partial = path.with_suffix(".partial")
    for attempt in range(3):
        try:
            auth = "https://auth.docker.io/token?service=registry.docker.io&scope=repository:" + REPO + ":pull"
            with urllib.request.urlopen(auth, timeout=25) as response:
                token = json.load(response)["token"]
            req = urllib.request.Request(
                url,
                headers={
                    "Accept": "application/vnd.oci.image.manifest.v1+json,application/vnd.docker.distribution.manifest.v2+json"
                },
            )
            req.add_unredirected_header("Authorization", "Bearer " + token)
            offset = partial.stat().st_size if partial.exists() else 0
            if offset:
                req.add_header("Range", "bytes=%d-" % offset)
            with urllib.request.build_opener(Redirect()).open(req, timeout=70) as src:
                if src.status == 206 and not src.headers.get("Content-Range", "").startswith(f"bytes {offset}-"):
                    raise ValueError("unexpected partial range")
                with partial.open("ab" if src.status == 206 else "wb") as output:
                    for chunk in iter(lambda: src.read(1024 * 1024), b""):
                        output.write(chunk)
            if checksum(partial) != expected:
                partial.unlink()
                raise ValueError("wrong sha256")
            os.replace(partial, path)
            print(path.name[:12], path.stat().st_size, flush=True)
            return
        except (OSError, ValueError) as exc:
            status = getattr(exc, "code", type(exc).__name__)
            print("download", path.name[:12], "status", status, flush=True)
            if status == 416:
                if partial.exists() and checksum(partial) == expected:
                    os.replace(partial, path)
                    return
                partial.unlink(missing_ok=True)
            if attempt == 2 or status in (403, 404, 429):
                raise RuntimeError(f"registry unavailable ({status})") from None
            time.sleep(3 * (attempt + 1))


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def build(folder):
    folder.mkdir(exist_ok=True, parents=True)
    manifest = folder / "oci.json"
    download(f"{REGISTRY}/manifests/{DIGEST}", manifest, DIGEST)
    spec = json.loads(manifest.read_bytes())
    entries = [spec["config"], *spec["layers"]]

    def blob(entry):
        digest = entry["digest"]
        path = folder / digest.split(":")[1]
        download(f"{REGISTRY}/blobs/{digest}", path, digest)
        if path.stat().st_size != entry["size"]:
            raise ValueError("bad layer length")
        return path

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        files = list(pool.map(blob, entries))
    names = [files[0].name + ".json", *[p.name + "/layer.tar" for p in files[1:]]]
    meta = folder / "manifest.json"
    meta.write_text(json.dumps([{"Config": names[0], "RepoTags": [TAG], "Layers": names[1:]}]), encoding="utf-8")
    target = folder / "maxkb.tar"
    with tarfile.open(target.with_suffix(".tmp"), "w") as archive:
        archive.add(meta, arcname="manifest.json")
        for p, name in zip(files, names):
            archive.add(p, arcname=name)
    target.with_suffix(".tmp").replace(target)
    print("Verified image", TAG, target.stat().st_size, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=pathlib.Path)
    build(parser.parse_args().folder)
