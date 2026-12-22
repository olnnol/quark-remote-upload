---
name: quark-remote-upload
description: Download large files from remote URLs (e.g. overseas open-data sources) on the agent's own machine and upload them whole to the user's Quark Drive, bypassing browser upload size limits and split archives. Use when the user asks to save a direct-download link into Quark Drive （夸克网盘）, especially files larger than ~128 MB that a browser file-grant cannot carry.
---

# Quark Remote Upload

Move a remote file into Quark Drive without the user's computer and
without splitting the archive: download on the agent machine, upload
whole through Quark's client upload API. This solves the common pain
of overseas datasets that download slowly from China or need a proxy:
the agent machine fetches them over its own international link
(resumable), and the user pulls the finished file from Quark at
domestic speed with no proxy on their side.

## Why not the browser

- Quark web has no cloud-download / offline-download entry; only local
  file upload.
- Browser file grants cap out around 128 MB, so a ~600 MB archive
  cannot be handed to the browser whole.
- Page-script injection (fetch → Blob → file input) is unavailable in
  the controlled browser.

## Workflow

1. Confirm the target: URLs, destination folder (default Quark root).
   Do not split archives unless the user explicitly agrees.
2. Log in once via QR code:
   `python3 scripts/quark_remote_upload.py login --qr-png <path>`
   Send the QR image to the user; they scan it with the Quark app and
   confirm. The session cookie is stored locally with mode 0600.
   Never print, paste, or commit the cookie.
3. Fetch and upload:
   `python3 scripts/quark_remote_upload.py fetch <url> [<url> ...] --jobs 3`
   Downloads are resumable (`.part` + HTTP Range). Uploads are whole-file
   multipart with per-part retries. Progress lines include MB/s.
4. Verify: the script checks each file's size against the real folder
   listing. Report only verified results, with exact byte sizes.
5. Ask before deleting the local copies.

## Pitfalls learned the hard way

- The hash-check call needs the **real SHA-1**. Some open-source clients
  pass the MD5 as `sha1`; parts upload fine but commit fails with
  `CallbackFailed` (HTTP 203/400) after the whole transfer.
- Parallelism: single-file upload was ~0.4 MB/s; 7 files in parallel
  reached ~2.1 MB/s aggregate. Downloading many files in parallel can
  be slower in aggregate than one at a time (~12 MB/s single vs
  ~2.1 MB/s for 6 parallel in one test) - measure, don't assume.
- Quark accounts may show a restriction banner
  （账号涉嫌违规已被封禁） yet still accept uploads; only an actual
  upload attempt proves whether the account is blocked.
- This is an unofficial API. Endpoints can change and accounts can be
  rate-limited or flagged. Use only the user's own account, only when
  they ask, and say so plainly if a step is refused.

## References

Protocol understood from open-source projects (see README):
chiehw/quark-mcp (upload flow) and quarkpan on PyPI (QR login).
