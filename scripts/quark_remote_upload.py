#!/usr/bin/env python3
"""Download files from remote URLs and upload them whole to Quark Drive.

Unofficial tool. It talks to the same HTTP endpoints the Quark web/PC
clients use. Quark may change these endpoints or rate-limit accounts;
use at your own risk and only with your own account.

Flow:
  1. `login`  - QR-code login with the Quark app; the session cookie is
                stored locally (mode 0600), never printed.
  2. `fetch`  - download one or more URLs (resumable), then upload each
                file whole to a Quark folder and verify it in the listing.
  3. `upload` - upload local files.
  4. `list`   - list a Quark folder.

Only dependency: requests. QR rendering uses `qrcode` if installed,
otherwise the login URL is printed for manual QR generation.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import sys
import time
import urllib.parse
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from email.utils import formatdate
from pathlib import Path

import requests

API = "https://drive.quark.cn/1/clouddrive"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) quark-cloud-drive/2.5.20 Chrome/100.0.4896.160 "
    "Electron/18.3.5.4-b478491100 Safari/537.36 Channel/pckk_other_ch"
)
OSS_UA = "aliyun-sdk-js/6.6.1 Chrome 98.0.4758.80 on Windows 10 64-bit"
DEFAULT_STATE = Path.home() / ".config" / "quark-remote-upload"
CHUNK = 8 * 1024 * 1024


def log(msg: str) -> None:
    print(msg, flush=True)


# --------------------------------------------------------------------------
# Session / QR login
# --------------------------------------------------------------------------
class Quark:
    def __init__(self, state_dir: Path):
        self.state_dir = state_dir
        self.cookie_file = state_dir / "cookie.txt"
        self.session = requests.Session()
        self.session.headers.update(
            {"User-Agent": UA, "Referer": "https://pan.quark.cn"}
        )

    # -- cookie persistence -------------------------------------------------
    def load_cookie(self) -> bool:
        if self.cookie_file.exists():
            cookie = self.cookie_file.read_text().strip()
            if cookie:
                self.session.headers["Cookie"] = cookie
                return True
        return False

    def save_cookie(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        cookie = "; ".join(
            f"{c.name}={c.value}"
            for c in self.session.cookies
            if "quark.cn" in (c.domain or "")
        )
        if not cookie:
            raise RuntimeError("login finished but no quark.cn cookie was set")
        self.cookie_file.write_text(cookie)
        os.chmod(self.cookie_file, 0o600)
        self.session.headers["Cookie"] = cookie

    # -- QR login ------------------------------------------------------------
    def qr_login(self, qr_png: Path | None, timeout: int = 300) -> None:
        r = self.session.get(
            "https://uop.quark.cn/cas/ajax/getTokenForQrcodeLogin",
            params={"client_id": "532", "v": "1.2", "request_id": str(uuid.uuid4())},
            timeout=30,
        )
        data = r.json()
        token = data["data"]["members"]["token"]
        params = {
            "token": token,
            "client_id": "532",
            "ssb": "weblogin",
            "uc_param_str": "",
            "uc_biz_str": "S:custom|OPT:SAREA@0|OPT:IMMERSIVE@1|OPT:BACK_BTN_STYLE@0",
        }
        qr_url = "https://su.quark.cn/4_eMHBJ?" + urllib.parse.urlencode(params)
        if qr_png is not None:
            try:
                import qrcode

                qrcode.make(qr_url).save(qr_png)
                log(f"QR image saved to {qr_png} - scan it with the Quark app")
            except ImportError:
                log("`qrcode` package not installed; encode this URL as a QR code:")
                log(qr_url)
        else:
            log("Encode this URL as a QR code and scan it with the Quark app:")
            log(qr_url)

        deadline = time.time() + timeout
        while time.time() < deadline:
            r = self.session.get(
                "https://uop.quark.cn/cas/ajax/getServiceTicketByQrcodeToken",
                params={
                    "client_id": "532",
                    "v": "1.2",
                    "token": token,
                    "request_id": str(uuid.uuid4()),
                },
                timeout=30,
            )
            data = r.json()
            ticket = (data.get("data") or {}).get("members", {}).get("service_ticket")
            if ticket:
                self.session.get(
                    "https://pan.quark.cn/account/info",
                    params={"st": ticket, "lw": "scan"},
                    timeout=30,
                )
                self.save_cookie()
                log("login ok, cookie saved locally (0600)")
                return
            time.sleep(2)
        raise RuntimeError("QR login timed out")

    # -- generic API ---------------------------------------------------------
    def api(self, path: str, body: dict) -> dict:
        r = self.session.post(
            API + path, params={"pr": "ucpro", "fr": "pc"}, json=body, timeout=60
        )
        data = r.json()
        if data.get("code") not in (0, None):
            raise RuntimeError(
                f"{path} code={data.get('code')} message={data.get('message')}"
            )
        return data

    def list_folder(self, pdir_fid: str = "0", size: int = 200) -> list[dict]:
        r = self.session.get(
            API + "/file/sort",
            params={
                "pr": "ucpro",
                "fr": "pc",
                "pdir_fid": pdir_fid,
                "_page": "1",
                "_size": str(size),
                "_fetch_total": "1",
            },
            timeout=30,
        )
        data = r.json()
        if data.get("code") not in (0, None):
            raise RuntimeError(f"list failed: {data.get('message')}")
        return data.get("data", {}).get("list", [])

    # -- upload --------------------------------------------------------------
    def _auth(self, pre: dict, meta: str) -> str:
        resp = self.api(
            "/file/upload/auth",
            {
                "auth_info": pre["auth_info"],
                "auth_meta": meta,
                "task_id": pre["task_id"],
            },
        )
        return resp["data"]["auth_key"]

    def upload(self, path: Path, pdir_fid: str = "0", retries: int = 3) -> dict:
        size = path.stat().st_size
        name = path.name
        md5, sha1 = hashlib.md5(), hashlib.sha1()
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(CHUNK), b""):
                md5.update(chunk)
                sha1.update(chunk)

        now = int(time.time() * 1000)
        pre_resp = self.api(
            "/file/upload/pre",
            {
                "ccp_hash_update": True,
                "dir_name": "",
                "file_name": name,
                "format_type": "application/octet-stream",
                "l_created_at": now,
                "l_updated_at": now,
                "pdir_fid": pdir_fid,
                "size": size,
            },
        )
        pre = pre_resp["data"]
        part_size = pre_resp.get("metadata", {}).get("part_size") or 10 * 1024 * 1024

        # NOTE: sha1 must be the real SHA-1. Some open-source clients pass the
        # MD5 here; the OSS callback then fails with CallbackFailed (400) at
        # commit time after the whole file has been transferred.
        hash_resp = self.api(
            "/file/update/hash",
            {"md5": md5.hexdigest(), "sha1": sha1.hexdigest(), "task_id": pre["task_id"]},
        )
        if hash_resp["data"].get("finish"):
            self.api(
                "/file/upload/finish",
                {"obj_key": pre["obj_key"], "task_id": pre["task_id"]},
            )
            log(f"{name}: instant upload (already on server)")
            return {"name": name, "size": size, "instant": True}

        host = pre["upload_url"].split("://", 1)[-1]
        obj_url = f"https://{pre['bucket']}.{host}/{pre['obj_key']}"
        etags: list[str] = []
        uploaded = 0
        part_no = 1
        started = time.time()
        with path.open("rb") as f:
            while uploaded < size:
                part = f.read(part_size)
                if not part:
                    break
                etag = self._upload_part(pre, obj_url, part_no, part, retries)
                etags.append(etag)
                uploaded += len(part)
                part_no += 1
                pct = uploaded * 100 // size
                rate = uploaded / max(time.time() - started, 0.001) / 1e6
                log(f"{name}: {pct}% ({rate:.2f} MB/s)")

        self._commit(pre, obj_url, etags)
        self.api(
            "/file/upload/finish",
            {"obj_key": pre["obj_key"], "task_id": pre["task_id"]},
        )
        log(f"{name}: done")
        return {"name": name, "size": size, "instant": False}

    def _upload_part(
        self, pre: dict, obj_url: str, part_no: int, part: bytes, retries: int
    ) -> str:
        mime = "application/octet-stream"
        last_err: Exception | None = None
        for attempt in range(1, retries + 1):
            try:
                t = formatdate(usegmt=True)
                meta = (
                    f"PUT\n\n{mime}\n{t}\nx-oss-date:{t}\n"
                    f"x-oss-user-agent:{OSS_UA}\n"
                    f"/{pre['bucket']}/{pre['obj_key']}"
                    f"?partNumber={part_no}&uploadId={pre['upload_id']}"
                )
                auth_key = self._auth(pre, meta)
                r = requests.put(
                    obj_url,
                    params={"partNumber": part_no, "uploadId": pre["upload_id"]},
                    data=part,
                    headers={
                        "Authorization": auth_key,
                        "Content-Type": mime,
                        "Referer": "https://pan.quark.cn",
                        "x-oss-date": t,
                        "x-oss-user-agent": OSS_UA,
                    },
                    timeout=300,
                )
                if r.status_code != 200:
                    raise RuntimeError(f"part {part_no}: HTTP {r.status_code}")
                return r.headers["Etag"]
            except Exception as e:  # noqa: BLE001 - retry any transient failure
                last_err = e
                log(f"part {part_no} attempt {attempt} failed: {e}")
                time.sleep(min(2**attempt, 30))
        raise RuntimeError(f"part {part_no} failed after {retries} tries: {last_err}")

    def _commit(self, pre: dict, obj_url: str, etags: list[str]) -> None:
        body = (
            '<?xml version="1.0" encoding="UTF-8"?>\n<CompleteMultipartUpload>\n'
            + "".join(
                f"<Part>\n<PartNumber>{i + 1}</PartNumber>\n<ETag>{e}</ETag>\n</Part>\n"
                for i, e in enumerate(etags)
            )
            + "</CompleteMultipartUpload>"
        )
        content_md5 = base64.b64encode(hashlib.md5(body.encode()).digest()).decode()
        callback_b64 = base64.b64encode(
            json.dumps(pre["callback"], separators=(",", ":")).encode()
        ).decode()
        t = formatdate(usegmt=True)
        meta = (
            f"POST\n{content_md5}\napplication/xml\n{t}\n"
            f"x-oss-callback:{callback_b64}\nx-oss-date:{t}\n"
            f"x-oss-user-agent:{OSS_UA}\n"
            f"/{pre['bucket']}/{pre['obj_key']}?uploadId={pre['upload_id']}"
        )
        auth_key = self._auth(pre, meta)
        r = requests.post(
            obj_url,
            params={"uploadId": pre["upload_id"]},
            data=body.encode(),
            headers={
                "Authorization": auth_key,
                "Content-MD5": content_md5,
                "Content-Type": "application/xml",
                "Referer": "https://pan.quark.cn",
                "x-oss-callback": callback_b64,
                "x-oss-date": t,
                "x-oss-user-agent": OSS_UA,
            },
            timeout=300,
        )
        if r.status_code != 200:
            raise RuntimeError(f"commit failed: HTTP {r.status_code} {r.text[:200]}")


# --------------------------------------------------------------------------
# Download (resumable)
# --------------------------------------------------------------------------
def download(url: str, dest_dir: Path, retries: int = 5) -> Path:
    name = urllib.parse.unquote(urllib.parse.urlparse(url).path.rsplit("/", 1)[-1])
    if not name:
        raise ValueError(f"cannot derive file name from {url}")
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / name
    part = dest.with_suffix(dest.suffix + ".part")

    for attempt in range(1, retries + 1):
        have = part.stat().st_size if part.exists() else 0
        headers = {"Range": f"bytes={have}-"} if have else {}
        try:
            with requests.get(url, headers=headers, stream=True, timeout=60) as r:
                if r.status_code == 416:  # already complete
                    break
                r.raise_for_status()
                mode = "ab" if (have and r.status_code == 206) else "wb"
                if mode == "wb":
                    have = 0
                total = have + int(r.headers.get("Content-Length") or 0)
                done = have
                started = time.time()
                with part.open(mode) as f:
                    for chunk in r.iter_content(CHUNK):
                        f.write(chunk)
                        done += len(chunk)
                        if total:
                            rate = (done - have) / max(time.time() - started, 0.001) / 1e6
                            log(f"{name}: download {done * 100 // total}% ({rate:.2f} MB/s)")
            break
        except Exception as e:  # noqa: BLE001
            log(f"{name}: download attempt {attempt} failed: {e}")
            if attempt == retries:
                raise
            time.sleep(min(2**attempt, 30))
    part.replace(dest)
    log(f"{name}: downloaded ({dest.stat().st_size} bytes)")
    return dest


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--state-dir", type=Path, default=DEFAULT_STATE,
                    help="where the session cookie is stored")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("login", help="QR-code login with the Quark app")
    p.add_argument("--qr-png", type=Path, default=Path("quark-login-qr.png"))

    p = sub.add_parser("fetch", help="download URLs, then upload them whole")
    p.add_argument("urls", nargs="+")
    p.add_argument("--dest-dir", type=Path, default=Path("downloads"))
    p.add_argument("--pdir-fid", default="0", help="target folder id (0 = root)")
    p.add_argument("--jobs", type=int, default=3, help="parallel uploads")

    p = sub.add_parser("upload", help="upload local files")
    p.add_argument("files", nargs="+", type=Path)
    p.add_argument("--pdir-fid", default="0")
    p.add_argument("--jobs", type=int, default=3)

    p = sub.add_parser("list", help="list a Quark folder")
    p.add_argument("--pdir-fid", default="0")

    args = ap.parse_args(argv)
    quark = Quark(args.state_dir)

    if args.cmd == "login":
        quark.qr_login(args.qr_png)
        return 0

    if not quark.load_cookie():
        print("not logged in - run `login` first", file=sys.stderr)
        return 2

    if args.cmd == "list":
        for f in quark.list_folder(args.pdir_fid):
            print(f"{f.get('file_name')}\t{f.get('size')}")
        return 0

    if args.cmd == "fetch":
        files = [download(u, args.dest_dir) for u in args.urls]
    else:
        files = args.files

    results, failures = [], []
    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        futures = {pool.submit(quark.upload, f, args.pdir_fid): f for f in files}
        for fut in as_completed(futures):
            try:
                results.append(fut.result())
            except Exception as e:  # noqa: BLE001
                failures.append((futures[fut].name, str(e)))
                log(f"{futures[fut].name}: FAILED {e}")

    # Verify against the real listing instead of trusting upload responses.
    listing = {f.get("file_name"): f.get("size") for f in quark.list_folder(args.pdir_fid)}
    for r in results:
        ok = listing.get(r["name"]) == r["size"]
        log(f"verify {r['name']}: {'ok' if ok else 'MISMATCH'} "
            f"(local {r['size']}, remote {listing.get(r['name'])})")
        if not ok:
            failures.append((r["name"], "size mismatch in listing"))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
