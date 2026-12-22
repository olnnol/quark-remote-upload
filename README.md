# quark-remote-upload

Download large files from remote URLs on your own machine (or your AI
agent's machine) and upload them **whole** to Quark Drive （夸克网盘） —
no split archives, no browser upload size limit.

**The problem this solves:** overseas datasets (open-data portals, S3
buckets, research archives) are often slow to download from China, or
only reachable through a proxy/VPN — and a multi-hundred-MB dataset
that drops halfway has to start over. With this tool the download runs
on a machine with good international connectivity (e.g. your AI
agent's cloud computer), resumable if interrupted, and the file lands
in your Quark Drive whole. You then pull it from Quark at domestic
speed, no proxy needed on your side.

Built for a real case: seven ~600 MB Danish AIS vessel-data zips from an
S3 bucket needed to land in Quark Drive. The Quark web UI has no
cloud-download entry, and the agent browser could not be handed files
larger than ~128 MB. This tool downloads locally and uploads through
the same HTTP endpoints the Quark clients use.

> ⚠️ Unofficial tool. It uses undocumented Quark endpoints that may
> change at any time. Accounts can be rate-limited or flagged. Use only
> your own account, at your own risk.

## Install

```bash
pip install requests qrcode   # qrcode optional, for the login QR image
```

## Usage

```bash
# 1. QR login (scan with the Quark app). Cookie is stored in
#    ~/.config/quark-remote-upload/cookie.txt with mode 0600.
python3 scripts/quark_remote_upload.py login

# 2. Download URLs and upload them whole to the Quark root folder,
#    then verify sizes against the real listing.
python3 scripts/quark_remote_upload.py fetch \
  https://example.com/big-file.zip \
  https://example.com/another.zip --jobs 3

# Upload local files / list a folder
python3 scripts/quark_remote_upload.py upload ./big-file.zip
python3 scripts/quark_remote_upload.py list
```

Options: `--pdir-fid <folder-id>` targets a folder other than root
(`0`), `--dest-dir` chooses the local download directory, `--jobs`
controls parallel uploads, `--state-dir` relocates the cookie store.

## How it works

1. **QR login** — `uop.quark.cn` QR token → scan with the Quark app →
   service ticket → session cookie.
2. **Download** — streaming with `.part` files and HTTP `Range` resume.
3. **Upload** — `file/upload/pre` → hash check (MD5 + **real SHA-1**;
   passing MD5 as SHA-1 makes commit fail with `CallbackFailed` after
   the full transfer — a bug present in some open-source clients) →
   multipart part upload to the assigned OSS bucket with per-part
   signed auth and retries → complete-multipart commit → finish.
4. **Verify** — file sizes are checked against the folder listing, not
   just the upload response.

## Measured speeds (one real run, Dec 2026)

| Direction | Single file | Parallel |
| --- | --- | --- |
| Download | ~12 MB/s (628 MB in ~51 s) | ~2.1 MB/s aggregate (6 files) |
| Upload | ~0.4 MB/s | ~2.1 MB/s aggregate (7 files, 4.3 GB in ~34 min) |

Your mileage will vary with Quark's throttling and your egress.

## Agent skill

`SKILL.md` packages this as a reusable agent skill: when a user asks to
save a direct-download link into Quark Drive, the agent downloads on its
own machine and uploads whole, asking the user only to scan the login QR.

## Credits

Protocol understood from open-source projects:
[chiehw/quark-mcp](https://github.com/chiehw/quark-mcp) (upload flow)
and `quarkpan` on PyPI (QR login flow). This implementation is an
independent Python rewrite.

## License

MIT
