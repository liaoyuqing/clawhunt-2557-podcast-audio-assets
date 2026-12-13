# Podcast audio assets

Upload registration, metadata probing and sha256 deduplication for podcast
audio of a membership space platform. A client asks for a presigned URL,
PUTs the file straight into the S3 compatible bucket, notifies the service and
polls until ffprobe has written duration, bitrate and sample rate back to the
database.

Stack: Python 3.11, FastAPI, SQLAlchemy 2, Alembic, PostgreSQL 16, boto3 and
the ffprobe binary.

## 验收对照

| 验收项 | 实现 | 自动化证据 |
| --- | --- | --- |
| AC1 三分钟音频上传后元数据正确 | `app/pipeline.py`, `app/probe.py` | `tests/test_pipeline_integration.py` |
| AC2 非法类型 / 超限体积返回 422 与错误码 | `app/api/audio_assets.py` | `tests/test_upload_url.py` |
| AC3 同一文件重复上传只保留一条记录 | `app/api/audio_assets.py`, `app/models.py` | `tests/test_dedup.py`, `tests/test_concurrency.py` |
| AC4 仓库无硬编码密钥 / endpoint | 全部配置走环境变量 | `scripts/check_secrets.sh` |

## Layout

```
app/                    API, models, storage adapter, probing pipeline
migrations/             Alembic environment and the audio_assets revision
scripts/generate_test_audio.py   synthesises the fixtures with ffmpeg
scripts/verify_chain.py          manual end to end check, prints a JSON report
scripts/check_secrets.sh         AC4 pattern scan over tree and history
tests/                  pytest suite (SQLite and PostgreSQL runs)
docs/evidence/          captured output of every command quoted below
```

## Quick start with docker compose

```bash
docker compose up -d                 # PostgreSQL 16 + S3 compatible storage
python -m venv .venv
. .venv/bin/activate                 # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                 # then fill the database URL and the two storage credentials
alembic upgrade head
uvicorn app.main:app --port 8000
```

`docker compose` brings up two services: `postgres` (PostgreSQL 16) and
`object-storage`, an S3 compatible server. Inside the compose network the
storage endpoint is the service name with port 9000, which is what
`.env.example` uses (`S3_ENDPOINT_URL`). If the API process runs outside that
network, point `S3_ENDPOINT_URL` at the published port address of your own
setup; the code never contains an address.

The published image name for the storage service is a community maintained
build of the same server, because the upstream open source distribution
channel was retired. The application only speaks the S3 API: replacing the
image with your own deployment or with the customer bucket is a change of
`S3_ENDPOINT_URL`, `S3_BUCKET`, `S3_ACCESS_KEY` and `S3_SECRET_KEY` and nothing
else.

## Environment variables

| Variable | Required | Default | Meaning |
| --- | --- | --- | --- |
| `DATABASE_URL` | yes | - | SQLAlchemy URL, for example the PostgreSQL service of the compose stack |
| `S3_ENDPOINT_URL` | yes | - | S3 API endpoint of the bucket |
| `S3_BUCKET` | yes | - | bucket that stores the audio objects |
| `S3_ACCESS_KEY` | yes | - | access key of the storage account |
| `S3_SECRET_KEY` | yes | - | secret key of the storage account |
| `S3_REGION` | no | `us-east-1` | signing region |
| `S3_ADDRESSING_STYLE` | no | `path` | `path` or `virtual` bucket addressing |
| `PRESIGN_EXPIRES_SECONDS` | no | `900` | lifetime of the upload URL (60-3600) |
| `MAX_UPLOAD_BYTES` | no | `314572800` | upload ceiling, capped at 300 MiB |
| `FFPROBE_BIN` | no | `ffprobe` | ffprobe executable |
| `PROBE_TIMEOUT_SECONDS` | no | `30` | hard timeout for one ffprobe run |
| `PROBE_TEMP_DIR` | no | system temp | directory for the staged upload copy |
| `LOG_LEVEL` | no | `INFO` | application log level |

Credentials and endpoints have no code defaults: a process started without
them fails at start up instead of talking to an unconfigured bucket.

## Database

`audio_assets` holds one row per uploaded object:

- identity and audit columns: `id` (uuid), `org_id`, `site_id`, `created_at`,
  `created_by`, `updated_at`, `deleted_at` (soft delete)
- object identity: `storage_key` (unique), `original_filename`, `mime_type`,
  `size_bytes`
- probed metadata: `duration_sec` (numeric 10,3), `bitrate_kbps`, `sample_rate`,
  `sha256` (indexed)
- lifecycle: `status`, `failure_reason`

Check constraints restrict `status` to `uploading`, `processing`, `ready`,
`failed` and `mime_type` to `audio/mpeg`, `audio/mp4`, `audio/x-m4a`.
`alembic upgrade head` creates the table and its indexes on PostgreSQL 16
(migration `0002_sha256_unique` adds the last two):

| index | definition | purpose |
| --- | --- | --- |
| `ix_audio_assets_sha256` | `(sha256)` | plain lookup used by the duplicate query |
| `ux_audio_assets_sha256_ready` | unique on `(sha256)` where `sha256 IS NOT NULL AND status = 'ready' AND deleted_at IS NULL` | at most one live ready asset per digest |
| `ux_audio_assets_sha256_inflight` | unique on `(sha256)` where `sha256 IS NOT NULL AND status = 'processing' AND deleted_at IS NULL` | at most one request at a time may claim a digest for probing |

Both are partial unique indexes, supported by PostgreSQL 16 and by SQLite, so
the same arbitration runs in the SQLite test run and against the real server.

Lifecycle: `uploading` -> `processing` -> `ready`, with `failed` reachable
from either transitional state. A row never stays in `processing` after a
probe failure; the failure code is stored in `failure_reason`.

## API

### POST /api/admin/podcast/audio-assets/upload-url

```json
{
  "original_filename": "episode-0001.mp3",
  "mime_type": "audio/mpeg",
  "size_bytes": 2881035,
  "org_id": null,
  "site_id": null,
  "created_by": "editor-42"
}
```

Returns `201` with `asset_id`, `storage_key`,
`podcast/audio/<year>/<month>/<uuid>.<ext>`, `upload_url`, `method`, `expires_in`
and `required_headers`. The URL is a SigV4 presigned PUT with `ExpiresIn=900`;
`Content-Type` and `Content-Length` are part of the signature, so the storage
server rejects a body of another size or type. A row with status `uploading` is
committed before the URL is returned.

Validation failures answer `422` with a stable code:

| Status | `code` | Meaning |
| --- | --- | --- |
| 422 | `MIME_NOT_ALLOWED` | content type outside the three accepted audio types (the response lists them in `allowed`) |
| 422 | `FILE_EMPTY` | `size_bytes` is zero or negative |
| 422 | `FILE_TOO_LARGE` | `size_bytes` above the ceiling, response carries `limit_bytes` and `requested_bytes` |
| 422 | `VALIDATION_ERROR` | the payload did not match the schema |

### POST /api/admin/podcast/audio-assets/{asset_id}/complete

The client calls this after the PUT. The service issues a `HEAD` on the object
and compares size and content type, streams the object to a temporary file
while hashing it, and either deduplicates or queues the probe:

| Status | Body | Meaning |
| --- | --- | --- |
| 202 | `status` = `processing` | object accepted, ffprobe runs in the background |
| 200 | `deduplicated` = `true` | the same bytes are already `ready` under another id: the new object is deleted, the duplicate row is removed and the existing asset is returned |
| 200 | `status` = `ready` | the asset was already probed, the call is idempotent |
| 422 | `OBJECT_MISSING` | nothing was uploaded under the storage key |
| 422 | `EMPTY_OBJECT` | the stored object has zero bytes |
| 422 | `SIZE_MISMATCH` | stored size differs from the declared size |
| 422 | `CONTENT_TYPE_MISMATCH` | stored content type differs from the declared type |
| 422 | `ASSET_NOT_FOUND` | unknown or soft deleted asset id |
| 422 | `ASSET_NOT_UPLOADING` | the row already failed; the response repeats `status` and `failure_reason` |

`GET /api/admin/podcast/audio-assets/{asset_id}` returns the row and is the
polling endpoint; `GET /api/admin/podcast/audio-assets?limit=50` lists recent
assets. `GET /healthz` is the liveness probe.

### Probe failure codes

| `failure_reason` | Raised when |
| --- | --- |
| `OBJECT_MISSING` | the object disappeared between `HEAD` and download |
| `EMPTY_OBJECT` | the staged copy is empty |
| `DOWNLOAD_FAILED` | the storage server rejected the read |
| `SIZE_MISMATCH` | declared and stored size differ |
| `PROBE_TIMEOUT` | ffprobe exceeded `PROBE_TIMEOUT_SECONDS` |
| `PROBE_FAILED` | ffprobe exited non zero, returned malformed JSON, reported no duration or no audio stream |
| `CHECKSUM_MISMATCH` | the staged copy does not match the checksum recorded earlier |

## Deduplication

Deduplication is keyed on the sha256 of the uploaded bytes. `complete` streams
the object once to hash it and then tries to claim the digest by writing
`sha256` and `status = 'processing'`; the partial unique indexes above decide
who wins, not the order of two `SELECT` statements.

- claim accepted: the row is probed in the background and the answer is `202`.
- unique violation, or an owner found before claiming: the winner is read back,
  the freshly uploaded object is deleted, the duplicate row is removed and the
  response is `200` with `deduplicated: true` plus the metadata of the existing
  asset. The lookup is retried after `rollback()`, so the recovery never reuses
  the failed transaction.
- the same call repeated for an already `ready` asset is idempotent and answers
  `200` with `deduplicated: false`.

Because the conflict is arbitrated by the database, five simultaneous
`complete` calls for the same bytes leave exactly one row and one object.

`tests/test_dedup.py` uploads the same three minute file twice and asserts that
the table holds exactly one row, that the duplicate object is gone from the
bucket and that the second asset id no longer resolves.
`tests/test_concurrency.py` runs five simultaneous `complete` calls behind a
barrier (at most one `202`, every other answer `200` with the same asset id, one
row, one surviving object), proves that the index rejects a second `ready` row
without any application code in the way, and forces the unique violation path on
its own so the recovery branch is covered deterministically.

## Tests

```bash
python -m pytest -q --no-header                    # everything that can run
python -m pytest -q --no-header -m "not integration"   # SQLite only, no storage needed
python -m pytest -q --no-header -m integration         # presigned PUT against the bucket
```

The integration cases need `S3_ENDPOINT_URL` and a reachable bucket; they skip
themselves otherwise. `TEST_DATABASE_URL` switches the whole suite to
PostgreSQL 16 instead of the throwaway SQLite file.

Captured results with this checkout:

- SQLite run, 37 passed in 15.45s, `docs/evidence/pytest-sqlite.txt`
- PostgreSQL 16 run, 37 passed in 533.96s, `docs/evidence/pytest-postgresql16.txt`
- Alembic downgrade to base and upgrade to head on PostgreSQL 16 ending at
  `0002_sha256_unique (head)`, `docs/evidence/alembic-postgresql16.txt`
- end to end chain report, `docs/evidence/ac1-upload-chain.txt`

The ffprobe comparison of AC1 is asserted in the suite: the duration stored by
the service and the duration ffprobe reports for the same local file may differ
by at most one second.

## Secret hygiene (AC4)

```bash
bash scripts/check_secrets.sh
```

Captured output of that command (`docs/evidence/grep-secrets.txt`):

```
worktree scan (git grep over the committed tree)
credential token prefixes (platform, github, aws)          hits=0
bearer header literals                                     hits=0
loopback or wildcard host literals                         hits=0
ipv4 literals                                              hits=0
http(s) endpoints assigned to a variable                   hits=0
literal secret material in source                          hits=0
hardcoded s3 bucket names                                  hits=0
windows drive paths                                        hits=0
unfinished markers (task markers)                          hits=0
raw commit identifiers in prose                            hits=0

credential file tracking
tracked .env files                                         hits=0

full history scan (every reachable commit)
credential token prefixes across all commits               hits=0
```

Every credential and endpoint is read from the environment:

The scan reads the committed tree and every reachable commit, so it belongs
after the first commit.

`.env` is never committed; `.env.example` carries empty credential values and
only the compose service name for the endpoint.

## ffprobe

`ffprobe` must be on `PATH` (or set `FFPROBE_BIN`). It ships with ffmpeg:
`apt install ffmpeg`, `brew install ffmpeg` or `choco install ffmpeg`. The
service runs
`ffprobe -v error -print_format json -show_format -show_streams <file>`,
reads `format.duration`, `format.bit_rate` and the audio stream `sample_rate`,
and stores bitrate in kbps.

## Integration points

- Program service: stores the returned `asset_id` on the episode row and reads
  `duration_sec` from the asset endpoint for playback metadata.
- Playback and CDN: the object lives under `storage_key`; grant read access
  through the bucket policy and CDN in front of that prefix.
- Transcoding: a `ready` row is the natural trigger for a follow-up job; the
  status column is the hand-off point.
- Platform gateway: admin routes are meant to sit behind the platform gateway,
  which supplies `org_id`, `site_id` and `created_by`.
- Storage swap: any S3 compatible bucket works; only the four storage variables
  change.

## Known boundaries

- The probe runs in process through FastAPI background tasks. A multi instance
  deployment should move it to a shared queue; the pipeline function is
  already independent of the request.
- `complete` downloads the object once to hash it. The staged copy is streamed
  in chunks, so memory stays flat, but the temporary directory needs room for
  one file of up to 300 MiB.
- Deduplication is arbitrated by the partial unique indexes on `sha256`, so
  repeated or concurrent `complete` calls for the same bytes keep a single
  asset. A request that loses the race deletes its own object and answers with
  the winner.
- Storage connectivity errors during `complete` surface as a server error and
  leave the row in `uploading`, where an operator can retry the call.
- The service does not authenticate callers itself; it expects the platform
  gateway to reject anonymous traffic.