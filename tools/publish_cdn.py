#!/usr/bin/env python3
"""Publish MoziToolKit release/beta packages to Cloudflare R2 and maintain index.json.

Features (pure Python stdlib, zero third-party deps):
1. Runs `bext server-generate` (`arasaka-ltd/bext-rs`) on `dist/*.zip` to produce a
   spec-compliant v1 Blender Extension Repository `index.json` (with exact SHA-256
   `archive_hash` and `archive_size`).
2. Rewrites `archive_url` entries to `https://<cdn_host>/<prefix>/releases/<version>/<zip>`.
3. Uploads `.zip` artifacts to Cloudflare R2 with immutable caching headers
   (`public, max-age=31536000, immutable`).
4. Merges with existing `index.json` while keeping ONLY the newest SemVer version per
   overlapping `(id, platforms, blender_version, python_versions)` compatibility slot
   (Blender's `bl_pkg` forbids overlapping duplicate IDs and overwrites earlier matches
   in `data[]` with later ones). Uploads `index.json` with
   `no-cache, max-age=0, s-maxage=0, must-revalidate` so Cloudflare edge always
   revalidates via ETag across all Blender query-string variants
   (`?platform=...&blender_version=...&python_version=...`).
5. Retains the newest `keep_betas` beta versions and `keep_releases` stable releases
   in R2 storage (`<prefix>/releases/<ver>/`) for direct downloads/rollbacks while
   pruning older beta prefixes to conserve bucket storage.
6. Purges `index.json` from Cloudflare Zone edge cache and verifies `success=true`.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET


DEFAULT_CDN_BASE = "https://assets.mozi1924.com"
DEFAULT_PREFIX = "mozitoolkit"
DEFAULT_KEEP_BETAS = 3
DEFAULT_KEEP_RELEASES = 3
ARCHIVE_CACHE_CONTROL = "public, max-age=31536000, immutable"
# Blender appends ?platform=...&blender_version=...&python_version=... to index.json.
# Cloudflare single-file purge only matches exact URLs (including query string), so
# index.json must revalidate via ETag on every request instead of using a long s-maxage.
INDEX_CACHE_CONTROL = "no-cache, max-age=0, s-maxage=0, must-revalidate"

_SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-(beta|dev)\.(\d+))?$")


def semver_sort_key(version: str) -> tuple[int, int, int, int, int]:
    """Order SemVer versions newest-first (`release > beta.N > dev.N`)."""
    m = _SEMVER_RE.fullmatch(version.strip())
    if not m:
        return (0, 0, 0, -1, 0)
    major, minor, patch = int(m.group(1)), int(m.group(2)), int(m.group(3))
    pre_kind = m.group(4)
    pre_num = int(m.group(5) or 0)
    # Stable release outranks prereleases for the same X.Y.Z
    rank = 2 if pre_kind is None else (1 if pre_kind == "beta" else 0)
    return (major, minor, patch, rank, pre_num)


def is_beta_version(version: str) -> bool:
    return bool(re.search(r"-beta\.\d+$", version.strip()))


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _s3_signing_key(secret_key: str, date_stamp: str, region: str = "auto", service: str = "s3") -> bytes:
    k_date = _hmac_sha256(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, service)
    return _hmac_sha256(k_service, "aws4_request")


@dataclass
class R2Client:
    """Minimal S3 SigV4 HTTP client for Cloudflare R2."""

    endpoint_url: str
    bucket: str
    access_key_id: str
    secret_access_key: str
    region: str = "auto"

    def _request(
        self,
        method: str,
        object_key: str = "",
        *,
        query: dict[str, str] | None = None,
        body: bytes = b"",
        headers: dict[str, str] | None = None,
    ) -> tuple[int, bytes]:
        parsed = urllib.parse.urlparse(self.endpoint_url.rstrip("/"))
        base_path = parsed.path.rstrip("/")
        clean_key = object_key.lstrip("/")
        quoted_key = urllib.parse.quote(clean_key, safe="/-_.~")
        canonical_uri = f"{base_path}/{self.bucket}" + (f"/{quoted_key}" if quoted_key else "")

        sorted_query = sorted((k, v) for k, v in (query or {}).items())
        canonical_qs = "&".join(
            f"{urllib.parse.quote(k, safe='-_.~')}={urllib.parse.quote(v, safe='-_.~')}"
            for k, v in sorted_query
        )

        now = datetime.now(timezone.utc)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = now.strftime("%Y%m%d")
        payload_hash = hashlib.sha256(body).hexdigest()

        req_headers = {
            "host": parsed.netloc,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        for k, v in (headers or {}).items():
            req_headers[k.lower()] = v

        signed_header_names = sorted(req_headers.keys())
        canonical_headers = "".join(f"{name}:{req_headers[name].strip()}\n" for name in signed_header_names)
        signed_headers = ";".join(signed_header_names)

        canonical_request = "\n".join(
            [
                method.upper(),
                canonical_uri,
                canonical_qs,
                canonical_headers,
                signed_headers,
                payload_hash,
            ]
        )
        scope = f"{date_stamp}/{self.region}/s3/aws4_request"
        string_to_sign = "\n".join(
            [
                "AWS4-HMAC-SHA256",
                amz_date,
                scope,
                hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
            ]
        )
        sig_key = _s3_signing_key(self.secret_access_key, date_stamp, self.region, "s3")
        signature = hmac.new(sig_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

        auth = (
            f"AWS4-HMAC-SHA256 Credential={self.access_key_id}/{scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        )
        full_url = f"{parsed.scheme}://{parsed.netloc}{canonical_uri}"
        if canonical_qs:
            full_url += f"?{canonical_qs}"

        send_headers = {k: v for k, v in req_headers.items() if k != "host"}
        send_headers["Authorization"] = auth

        req = urllib.request.Request(full_url, data=body if method.upper() in ("PUT", "POST") else None, headers=send_headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            err_body = exc.read()
            if exc.code == 404:
                return 404, err_body
            raise RuntimeError(
                f"R2 {method} {object_key or self.bucket} failed (HTTP {exc.code}): "
                f"{err_body.decode('utf-8', errors='replace')}"
            ) from exc

    def get_object_optional(self, key: str) -> bytes | None:
        status, data = self._request("GET", key)
        if status == 404:
            return None
        return data

    def put_bytes(self, key: str, data: bytes, *, content_type: str, cache_control: str) -> None:
        self._request(
            "PUT",
            key,
            body=data,
            headers={
                "content-type": content_type,
                "cache-control": cache_control,
                "content-length": str(len(data)),
            },
        )

    def delete_object(self, key: str) -> None:
        self._request("DELETE", key)

    def list_keys(self, prefix: str) -> list[str]:
        keys: list[str] = []
        token: str | None = None
        while True:
            query = {"list-type": "2", "prefix": prefix}
            if token:
                query["continuation-token"] = token
            _, raw_xml = self._request("GET", "", query=query)
            root = ET.fromstring(raw_xml)
            ns = ""
            if root.tag.startswith("{"):
                ns = root.tag.split("}", 1)[0] + "}"
            for contents in root.findall(f"{ns}Contents"):
                k_el = contents.find(f"{ns}Key")
                if k_el is not None and k_el.text:
                    keys.append(k_el.text)
            truncated = root.find(f"{ns}IsTruncated")
            if truncated is not None and (truncated.text or "").lower() == "true":
                next_tok = root.find(f"{ns}NextContinuationToken")
                token = next_tok.text if next_tok is not None else None
                if not token:
                    break
            else:
                break
        return keys


def find_bext_binary(explicit: str | None = None) -> str:
    """Locate the `bext` executable (`arasaka-ltd/bext-rs`)."""
    candidates: list[str] = []
    if explicit:
        candidates.append(explicit)
    env_bin = os.environ.get("BEXT_BIN", "").strip()
    if env_bin:
        candidates.append(env_bin)
    which_bin = shutil.which("bext")
    if which_bin:
        candidates.append(which_bin)

    exe_name = "bext.exe" if os.name == "nt" else "bext"
    repo_parent = Path(__file__).resolve().parents[2]
    for profile in ("release", "debug"):
        candidates.append(str(repo_parent / "bext-rs" / "target" / profile / exe_name))

    for cand in candidates:
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    raise RuntimeError(
        "`bext` CLI not found in PATH, BEXT_BIN, or ../bext-rs/target/{release,debug}/bext. "
        "Install from https://github.com/arasaka-ltd/bext-rs/releases."
    )


def generate_extension_index(
    dist_dir: Path,
    *,
    bext_bin: str | None = None,
    version: str,
    cdn_base: str,
    prefix: str,
) -> tuple[dict, list[Path]]:
    """Run `bext server-generate` on dist/*.zip and rewrite archive_url."""
    zips = sorted(dist_dir.glob("*.zip"))
    if not zips:
        raise RuntimeError(f"No .zip artifacts found in {dist_dir}")

    resolved_bext = find_bext_binary(bext_bin)

    with tempfile.TemporaryDirectory(prefix="mtk-ext-repo-") as tmp:
        stage = Path(tmp)
        for zp in zips:
            shutil.copy2(zp, stage / zp.name)

        cmd = [resolved_bext, "server-generate", "--repo-dir", str(stage)]
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.returncode != 0:
            raise RuntimeError(
                f"bext server-generate failed ({res.returncode}):\n{res.stdout}\n{res.stderr}"
            )

        index_path = stage / "index.json"
        if not index_path.is_file():
            raise RuntimeError(f"bext server-generate did not create {index_path}")

        repo_data = json.loads(index_path.read_text(encoding="utf-8"))
        base = cdn_base.rstrip("/")
        clean_prefix = prefix.strip("/")
        for entry in repo_data.get("data", []):
            archive_name = Path(str(entry.get("archive_url") or "")).name
            entry_ver = str(entry.get("version") or version).strip()
            entry["archive_url"] = f"{base}/{clean_prefix}/releases/{entry_ver}/{archive_name}"
        return repo_data, zips


def _parse_blender_version(value: str | None, *, default: tuple[int, int, int]) -> tuple[int, int, int]:
    if not value:
        return default
    parts = [int(p) for p in re.findall(r"\d+", str(value))[:3]]
    while len(parts) < 3:
        parts.append(0)
    return (parts[0], parts[1], parts[2])


def _python_versions_overlap(a: list[str] | None, b: list[str] | None) -> bool:
    if not a or not b:
        return True
    for pa in a:
        pa_s = str(pa).strip()
        for pb in b:
            pb_s = str(pb).strip()
            if pa_s == pb_s or pa_s.startswith(pb_s + ".") or pb_s.startswith(pa_s + "."):
                return True
    return False


def _entries_overlap_in_blender(a: dict, b: dict) -> bool:
    """Return True if two index.json entries conflict under Blender's repository rules.

    Blender's `bl_pkg.cli.blender_ext.pkg_manifest_detect_duplicates` requires
    entries with the same extension `id` to have non-overlapping platforms,
    Blender version ranges (`[min, max)`), or Python versions. Otherwise
    `repository_parse_data_filtered` overwrites earlier entries with later ones.
    """
    if str(a.get("id") or "") != str(b.get("id") or ""):
        return False
    plats_a = {str(p) for p in (a.get("platforms") or []) if p}
    plats_b = {str(p) for p in (b.get("platforms") or []) if p}
    if plats_a and plats_b and plats_a.isdisjoint(plats_b):
        return False
    a_min = _parse_blender_version(a.get("blender_version_min"), default=(0, 0, 0))
    a_max = _parse_blender_version(a.get("blender_version_max"), default=(9999, 0, 0))
    b_min = _parse_blender_version(b.get("blender_version_min"), default=(0, 0, 0))
    b_max = _parse_blender_version(b.get("blender_version_max"), default=(9999, 0, 0))
    if not (a_min < b_max and b_min < a_max):
        return False
    return _python_versions_overlap(a.get("python_versions"), b.get("python_versions"))


def merge_and_prune_index(
    new_repo: dict,
    existing_repo: dict | None,
    *,
    keep_betas: int = DEFAULT_KEEP_BETAS,
    keep_releases: int = DEFAULT_KEEP_RELEASES,
) -> tuple[dict, set[str]]:
    """Merge new entries into existing index.json without overlapping duplicates.

    Blender's Extension Repository v1 client resolves each extension `id` by
    iterating `data[]` and keeping the last compatible match. Putting multiple
    overlapping versions (e.g. beta.2 and beta.1 for the same platform) in
    `index.json` causes older trailing entries to overwrite newer ones.

    Therefore `index.json` retains ONLY the highest SemVer entry for each
    overlapping compatibility slot (preferring `new_repo` entries on ties),
    while older archives may still remain in R2 storage via
    `select_retained_r2_versions`.
    """
    new_entries = list(new_repo.get("data") or [])
    old_entries = list((existing_repo or {}).get("data") or [])

    candidates: list[tuple[tuple[int, int, int, int, int], int, dict]] = []
    for priority, entries in ((1, new_entries), (0, old_entries)):
        for entry in entries:
            ver = str(entry.get("version") or "").strip()
            if not ver or "-dev." in ver:
                continue
            if is_beta_version(ver) and keep_betas <= 0:
                continue
            if not is_beta_version(ver) and keep_releases <= 0:
                continue
            candidates.append((semver_sort_key(ver), priority, entry))

    # Highest SemVer first; prefer newly generated entry on equal version.
    candidates.sort(
        key=lambda item: (
            item[0],
            item[1],
            str(item[2].get("id") or ""),
            ",".join(sorted(str(p) for p in (item[2].get("platforms") or []))),
        ),
        reverse=True,
    )

    active_entries: list[dict] = []
    for _ver_key, _priority, entry in candidates:
        if any(_entries_overlap_in_blender(entry, kept) for kept in active_entries):
            continue
        active_entries.append(entry)

    # Sort deterministically (ascending by version so even non-overlapping entries are ordered cleanly).
    active_entries.sort(
        key=lambda e: (
            str(e.get("id") or ""),
            semver_sort_key(str(e.get("version") or "")),
            ",".join(sorted(str(p) for p in (e.get("platforms") or []))),
        )
    )

    active_versions = {str(e.get("version") or "").strip() for e in active_entries if e.get("version")}
    merged = {
        "version": str(new_repo.get("version") or "v1"),
        "blocklist": list(new_repo.get("blocklist") or []),
        "data": active_entries,
    }
    return merged, active_versions


def select_retained_r2_versions(
    existing_keys: list[str],
    *,
    prefix: str,
    active_versions: set[str],
    keep_betas: int = DEFAULT_KEEP_BETAS,
    keep_releases: int = DEFAULT_KEEP_RELEASES,
) -> set[str]:
    """Return release versions to retain in R2 storage under `<prefix>/releases/<ver>/`.

    Always preserves every version referenced by active `index.json`, plus up to
    `keep_betas` newest beta versions and `keep_releases` newest stable releases
    discovered in R2 so direct download links and rollbacks remain available.
    """
    clean_prefix = prefix.strip("/")
    releases_root = f"{clean_prefix}/releases/"
    discovered: set[str] = set(active_versions)
    for key in existing_keys:
        if not key.startswith(releases_root):
            continue
        rest = key[len(releases_root) :]
        ver = rest.split("/", 1)[0].strip()
        if ver:
            discovered.add(ver)

    all_versions = sorted(discovered, key=semver_sort_key, reverse=True)
    kept_betas = [v for v in all_versions if is_beta_version(v)][: max(0, keep_betas)]
    kept_releases = [v for v in all_versions if not is_beta_version(v) and "-dev." not in v][
        : max(0, keep_releases)
    ]
    return set(active_versions) | set(kept_betas) | set(kept_releases)


def find_stale_beta_keys(existing_keys: list[str], *, prefix: str, kept_versions: set[str]) -> list[str]:
    """Return R2 object keys under `<prefix>/releases/<ver>/` whose beta version is no longer kept."""
    clean_prefix = prefix.strip("/")
    releases_root = f"{clean_prefix}/releases/"
    stale: list[str] = []
    for key in existing_keys:
        if not key.startswith(releases_root):
            continue
        rest = key[len(releases_root) :]
        ver = rest.split("/", 1)[0]
        if is_beta_version(ver) and ver not in kept_versions:
            stale.append(key)
    return stale


def purge_cloudflare_urls(*, zone_id: str, api_token: str, urls: list[str]) -> dict:
    """Purge specific URLs from Cloudflare edge cache and assert API success."""
    endpoint = f"https://api.cloudflare.com/client/v4/zones/{zone_id}/purge_cache"
    payload = json.dumps({"files": urls}).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=payload,
        headers={
            "Authorization": f"Bearer {api_token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            result = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Cloudflare cache purge failed (HTTP {exc.code}): {body}") from exc
    if not isinstance(result, dict) or not result.get("success"):
        raise RuntimeError(f"Cloudflare cache purge returned unsuccessful response: {result}")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist-dir", type=Path, default=Path("dist"))
    parser.add_argument("--version", default=None, help="Published addon version (e.g. 2.0.0-beta.1 or 2.0.0)")
    parser.add_argument("--bext", default=None, help="Path to `bext` binary for `server-generate` (auto-detected if omitted)")
    parser.add_argument("--cdn-base", default=DEFAULT_CDN_BASE)
    parser.add_argument("--prefix", default=DEFAULT_PREFIX)
    parser.add_argument("--bucket", default=os.environ.get("R2_BUCKET", "public-assets"))
    parser.add_argument("--keep-betas", type=int, default=DEFAULT_KEEP_BETAS)
    parser.add_argument("--keep-releases", type=int, default=DEFAULT_KEEP_RELEASES)
    parser.add_argument("--dry-run", action="store_true", help="Generate index.json locally without uploading to R2")
    parser.add_argument("--out-index", type=Path, default=None, help="Optional local path to write merged index.json")
    parser.add_argument("--upload-asset", type=Path, default=None, help="Upload a single static asset (e.g. .mtkcache) to R2 instead of publishing dist zips")
    parser.add_argument("--asset-key", default=None, help="Target R2 object key when --upload-asset is specified")
    args = parser.parse_args()

    if args.upload_asset is not None:
        if not args.upload_asset.is_file():
            raise FileNotFoundError(f"Asset file not found: {args.upload_asset}")
        if not args.asset_key:
            raise RuntimeError("--asset-key is required with --upload-asset")
        required_env = ("R2_ENDPOINT", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")
        missing = [name for name in required_env if not os.environ.get(name)]
        if missing:
            raise RuntimeError(f"Missing required R2 secret environment variable(s): {', '.join(missing)}")
        client = R2Client(
            endpoint_url=os.environ["R2_ENDPOINT"],
            bucket=args.bucket,
            access_key_id=os.environ["R2_ACCESS_KEY_ID"],
            secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"],
        )
        key = args.asset_key.lstrip("/")
        payload = args.upload_asset.read_bytes()
        print(f"[publish_cdn] Uploading asset {args.upload_asset.name} ({len(payload)} bytes) -> r2://{args.bucket}/{key}")
        client.put_bytes(
            key,
            payload,
            content_type="application/octet-stream",
            cache_control=ARCHIVE_CACHE_CONTROL,
        )
        print(f"[publish_cdn] Asset available at {args.cdn_base.rstrip('/')}/{key}")
        return 0

    if not args.version:
        raise RuntimeError("--version is required unless --upload-asset is used")

    new_repo, zips = generate_extension_index(
        args.dist_dir,
        bext_bin=args.bext,
        version=args.version,
        cdn_base=args.cdn_base,
        prefix=args.prefix,
    )

    clean_prefix = args.prefix.strip("/")
    index_key = f"{clean_prefix}/index.json"
    public_index_url = f"{args.cdn_base.rstrip('/')}/{index_key}"

    if args.dry_run:
        merged, kept = merge_and_prune_index(
            new_repo,
            None,
            keep_betas=args.keep_betas,
            keep_releases=args.keep_releases,
        )
        if args.out_index:
            args.out_index.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
        print(f"[publish_cdn] DRY RUN: {len(zips)} zip(s), kept versions={sorted(kept)}, index -> {public_index_url}")
        return 0

    required_env = ("R2_ENDPOINT", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")
    missing = [name for name in required_env if not os.environ.get(name)]
    if missing:
        raise RuntimeError(f"Missing required R2 secret environment variable(s): {', '.join(missing)}")

    client = R2Client(
        endpoint_url=os.environ["R2_ENDPOINT"],
        bucket=args.bucket,
        access_key_id=os.environ["R2_ACCESS_KEY_ID"],
        secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"],
    )

    # 1. Upload all platform zips with immutable caching headers
    for zp in zips:
        obj_key = f"{clean_prefix}/releases/{args.version}/{zp.name}"
        print(f"[publish_cdn] Uploading {zp.name} -> r2://{args.bucket}/{obj_key}")
        client.put_bytes(
            obj_key,
            zp.read_bytes(),
            content_type="application/zip",
            cache_control=ARCHIVE_CACHE_CONTROL,
        )

    # 2. Fetch existing index.json, merge (single latest entry per compatibility slot), and upload
    existing_raw = client.get_object_optional(index_key)
    existing_repo = json.loads(existing_raw.decode("utf-8")) if existing_raw else None
    merged, active_versions = merge_and_prune_index(
        new_repo,
        existing_repo,
        keep_betas=args.keep_betas,
        keep_releases=args.keep_releases,
    )
    index_bytes = (json.dumps(merged, indent=2) + "\n").encode("utf-8")
    if args.out_index:
        args.out_index.write_bytes(index_bytes)
    print(f"[publish_cdn] Uploading {index_key} (active versions: {sorted(active_versions)})")
    client.put_bytes(
        index_key,
        index_bytes,
        content_type="application/json; charset=utf-8",
        cache_control=INDEX_CACHE_CONTROL,
    )

    # 3. Rolling cleanup of older beta prefixes in R2 (retain recent betas for rollback/direct links)
    all_keys = client.list_keys(f"{clean_prefix}/releases/")
    retained_versions = select_retained_r2_versions(
        all_keys,
        prefix=clean_prefix,
        active_versions=active_versions,
        keep_betas=args.keep_betas,
        keep_releases=args.keep_releases,
    )
    stale_keys = find_stale_beta_keys(all_keys, prefix=clean_prefix, kept_versions=retained_versions)
    for stale_key in stale_keys:
        print(f"[publish_cdn] Pruning stale beta object: {stale_key}")
        client.delete_object(stale_key)

    # 4. Purge Cloudflare edge cache for index.json
    zone_id = os.environ.get("CF_ZONE_ID", "").strip()
    api_token = os.environ.get("CF_API_TOKEN", "").strip()
    if zone_id and api_token:
        res = purge_cloudflare_urls(zone_id=zone_id, api_token=api_token, urls=[public_index_url])
        print(f"[publish_cdn] Purged Cloudflare edge cache for {public_index_url}: success={res.get('success')}")
    else:
        print("[publish_cdn] Skipping Cloudflare cache purge (CF_ZONE_ID / CF_API_TOKEN not set).")

    return 0


if __name__ == "__main__":
    sys.exit(main())
