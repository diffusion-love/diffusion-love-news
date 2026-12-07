"""A small S3 client (SigV4, standard library only) for the Cloudflare R2 bucket of the news feed.

Used by publish_r2.py and gc_r2.py. It covers exactly what they need: get, put, delete and a
paginated list. One keep-alive HTTPS connection per thread; 5xx, 429 and dropped connections are
retried with backoff. No proxy handling: it talks to <account>.r2.cloudflarestorage.com directly.
"""
from __future__ import annotations

import datetime
import hashlib
import hmac
import http.client
import os
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Iterator
from urllib.parse import quote

DEFAULT_BUCKET = "diffusion-love-news"
REGION = "auto"
SERVICE = "s3"
RETRIES = 5
S3_NS = "{http://s3.amazonaws.com/doc/2006-03-01/}"


class R2Error(RuntimeError):
    pass


def load_env_file(path: str) -> None:
    """KEY=VALUE lines into os.environ; variables that are already set win."""
    for line in Path(path).expanduser().read_text(encoding="utf-8-sig").splitlines():
        if "=" not in line or line.lstrip().startswith("#"):
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def sign(method: str, path: str, query: str, headers: dict[str, str], payload_hash: str, amz_date: str,
         key_id: str, secret: str, region: str = REGION, service: str = SERVICE) -> dict[str, str]:
    """Return `headers` plus x-amz-date, x-amz-content-sha256 and Authorization (AWS SigV4).

    `path` is the already percent-encoded canonical URI; `query` the canonical query string."""
    day = amz_date[:8]
    out = {k.lower(): v.strip() for k, v in headers.items()}
    out["x-amz-date"] = amz_date
    out["x-amz-content-sha256"] = payload_hash
    names = sorted(out)
    canon_headers = "".join(f"{n}:{out[n]}\n" for n in names)
    signed = ";".join(names)
    canonical = f"{method}\n{path}\n{query}\n{canon_headers}\n{signed}\n{payload_hash}"
    scope = f"{day}/{region}/{service}/aws4_request"
    to_sign = f"AWS4-HMAC-SHA256\n{amz_date}\n{scope}\n{hashlib.sha256(canonical.encode()).hexdigest()}"
    k = _hmac(("AWS4" + secret).encode(), day)
    for part in (region, service, "aws4_request"):
        k = _hmac(k, part)
    signature = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    out["authorization"] = f"AWS4-HMAC-SHA256 Credential={key_id}/{scope}, SignedHeaders={signed}, Signature={signature}"
    return out


class R2Client:
    def __init__(self, account_id: str, key_id: str, secret: str, bucket: str = DEFAULT_BUCKET):
        self.host = f"{account_id}.r2.cloudflarestorage.com"
        self.key_id, self.secret, self.bucket = key_id, secret, bucket
        self._local = threading.local()

    @classmethod
    def from_env(cls) -> "R2Client | None":
        """None when a credential is missing (callers exit 2)."""
        account = os.environ.get("R2_ACCOUNT_ID", "")
        key_id = os.environ.get("R2_ACCESS_KEY_ID", "")
        secret = os.environ.get("R2_SECRET_ACCESS_KEY", "")
        if not (account and key_id and secret):
            return None
        return cls(account, key_id, secret, os.environ.get("R2_BUCKET", DEFAULT_BUCKET))

    def _conn(self) -> http.client.HTTPSConnection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._local.conn = http.client.HTTPSConnection(self.host, timeout=60)
        return conn

    def _drop(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
        self._local.conn = None

    def _request(self, method: str, key: str, query: dict[str, str] | None = None, body: bytes = b"",
                 headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], bytes]:
        path = f"/{self.bucket}" + (f"/{quote(key, safe='/-_.~')}" if key else "")
        canon_query = "&".join(f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}" for k, v in sorted((query or {}).items()))
        payload_hash = hashlib.sha256(body).hexdigest()
        last: Exception | None = None
        for attempt in range(RETRIES):
            amz = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            signed = sign(method, path, canon_query, {"host": self.host, **(headers or {})}, payload_hash, amz,
                          self.key_id, self.secret)
            signed.pop("host")
            try:
                conn = self._conn()
                conn.request(method, path + (f"?{canon_query}" if canon_query else ""), body=body or None,
                             headers={**signed, "Content-Length": str(len(body))})
                resp = conn.getresponse()
                data = resp.read()
            except (OSError, http.client.HTTPException) as e:
                last = e
                self._drop()
            else:
                if resp.status < 500 and resp.status != 429:
                    return resp.status, {k.lower(): v for k, v in resp.getheaders()}, data
                last = R2Error(f"{method} {key or '/'}: HTTP {resp.status} {data[:200]!r}")
                self._drop()
            time.sleep(0.5 * 2 ** attempt)
        raise R2Error(f"{method} {key or '/'} failed after {RETRIES} attempts: {last}")

    def get_object(self, key: str) -> bytes | None:
        status, _, data = self._request("GET", key)
        if status == 404:
            return None
        if status != 200:
            raise R2Error(f"GET {key}: HTTP {status} {data[:200]!r}")
        return data

    def put_object(self, key: str, body: bytes, content_type: str, content_encoding: str | None = None,
                   cache_control: str | None = None) -> None:
        headers = {"content-type": content_type}
        if content_encoding:
            headers["content-encoding"] = content_encoding
        if cache_control:
            headers["cache-control"] = cache_control
        status, _, data = self._request("PUT", key, body=body, headers=headers)
        if status not in (200, 201):
            raise R2Error(f"PUT {key}: HTTP {status} {data[:200]!r}")

    def delete_object(self, key: str) -> None:
        status, _, data = self._request("DELETE", key)
        if status not in (200, 204, 404):
            raise R2Error(f"DELETE {key}: HTTP {status} {data[:200]!r}")

    def list_objects(self, prefix: str) -> Iterator[tuple[str, datetime.datetime, int]]:
        """(key, last_modified UTC, size) of every object under the prefix."""
        token = ""
        while True:
            query = {"list-type": "2", "prefix": prefix, "max-keys": "1000"}
            if token:
                query["continuation-token"] = token
            status, _, data = self._request("GET", "", query)
            if status != 200:
                raise R2Error(f"LIST {prefix}: HTTP {status} {data[:200]!r}")
            root = ET.fromstring(data)
            for node in root.findall(f"{S3_NS}Contents"):
                modified = datetime.datetime.fromisoformat(node.findtext(f"{S3_NS}LastModified", "").replace("Z", "+00:00"))
                yield node.findtext(f"{S3_NS}Key", ""), modified, int(node.findtext(f"{S3_NS}Size", "0"))
            if root.findtext(f"{S3_NS}IsTruncated", "false") != "true":
                return
            token = root.findtext(f"{S3_NS}NextContinuationToken", "")
