"""Download every Geocorr 2022 crosswalk permutation into crosswalks/.

Usage:
    python -m pipeline.download                    # all 546 jobs, 4 workers
    python -m pipeline.download --workers 6
    python -m pipeline.download --only CensusBlockGroup,CensusTract --weights Population
    python -m pipeline.download --dry-run

Resumable: jobs whose output file already exists are skipped.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import logging
import random
import re
import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import httpx
import truststore

from pipeline.registry import (
    GEOGRAPHY_BY_TOKEN,
    STATES,
    WEIGHT_BY_TOKEN,
    WEIGHTS,
    Geography,
    Weight,
    crosswalk_filename,
    pairs,
)

BASE_URL = "https://mcdc.missouri.edu"
BROKER_URL = f"{BASE_URL}/cgi-bin/broker"
OUT_DIR = Path(__file__).resolve().parent.parent / "crosswalks"
MANIFEST_NAME = "_manifest.jsonl"
USER_AGENT = "US-Geography-Crosswalk/1.0 (research crosswalk downloader; polite, max 6 concurrent)"
MAX_WORKERS = 6
ATTEMPTS = 3
BROKER_TIMEOUT = httpx.Timeout(connect=30, read=1200, write=30, pool=30)

CSV_LINK_RE = re.compile(r'href="(/temp/geocorr2022_\d+\.csv)\s*"')
SAS_ERROR_RE = re.compile(r"^ERROR[^:]*:.*$", re.MULTILINE)

log = logging.getLogger("geocorr")


class GeocorrError(Exception):
    """Geocorr returned a page without a CSV link (SAS error) or an invalid CSV."""


@dataclass(frozen=True)
class Job:
    source: Geography
    target: Geography
    weight: Weight

    @property
    def filename(self) -> str:
        return crosswalk_filename(self.source, self.target, self.weight)


def build_params(job: Job, states: tuple[str, ...] = STATES) -> list[tuple[str, str]]:
    """Form fields exactly as the browser submits them.

    The SAS backend fails if any field is missing, so empty fields are sent too.
    `nozerob` is deliberately absent: this unticks "Ignore census blocks with a value of 0".
    """
    params = [
        ("_PROGRAM", "apps.geocorr2022.sas"),
        ("_SERVICE", "MCDC_long"),
        ("_debug", "0"),
    ]
    params += [("state", s) for s in states]
    params += [
        ("g1_", job.source.code),
        ("g2_", job.target.code),
        ("wtvar", job.weight.code),
        ("fileout", "1"),
        ("filefmt", "csv"),
        ("lstfmt", "html"),
        ("title", ""),
        ("counties", ""),
        ("metros", ""),
        ("places", ""),
        ("oropt", ""),
        ("latitude", ""),
        ("longitude", ""),
        ("distance", ""),
        ("kiloms", "0"),
        ("locname", ""),
    ]
    return params


def extract_csv_link(html: str) -> str:
    match = CSV_LINK_RE.search(html)
    if match:
        return BASE_URL + match.group(1)
    text = re.sub(r"<[^>]+>", "", html)
    errors = SAS_ERROR_RE.findall(text)[:3]
    raise GeocorrError("no CSV link in Geocorr response" + (f": {errors}" if errors else ""))


def decode_csv(content: bytes) -> str:
    """Geocorr labels CSVs as UTF-8 but sends cp1252 (e.g. "A\\xf1asco"); normalize to str."""
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        return content.decode("cp1252")


def validate_csv(text: str, job: Job) -> int:
    """Check the header row matches the job; return the number of data rows."""
    reader = csv.reader(io.StringIO(text))
    header = next(reader, [])
    expected = {c.column for c in job.source.components + job.target.components}
    expected |= {job.weight.code, "afact"}
    missing = expected - set(header)
    if missing:
        raise GeocorrError(f"CSV header {header} missing columns {sorted(missing)}")
    next(reader, None)  # label row
    rows = sum(1 for _ in reader)
    if rows == 0:
        raise GeocorrError("CSV has no data rows")
    return rows


def is_state_nested(geo: Geography) -> bool:
    """True when every area lies inside one state, so per-state requests give identical afacts."""
    return geo.components[0].column in ("state", "county")


def chunk_states(n: int) -> list[tuple[str, ...]]:
    size = -(-len(STATES) // n)
    return [STATES[i:i + size] for i in range(0, len(STATES), size)]


class CircuitBreaker:
    """Pauses all workers after consecutive server failures so we never hammer Geocorr."""

    def __init__(self, threshold: int = 3, cooldown: float = 120.0):
        self.threshold = threshold
        self.cooldown = cooldown
        self._failures = 0
        self._resume_at = 0.0
        self._lock = threading.Lock()

    def wait(self) -> None:
        while True:
            with self._lock:
                delay = self._resume_at - time.monotonic()
            if delay <= 0:
                return
            time.sleep(min(delay, 5))

    def success(self) -> None:
        with self._lock:
            self._failures = 0

    def failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._failures >= self.threshold:
                log.warning("circuit open: %d consecutive failures, pausing %ss",
                            self._failures, self.cooldown)
                self._resume_at = time.monotonic() + self.cooldown
                self._failures = 0


class Downloader:
    def __init__(self, out_dir: Path = OUT_DIR, split_states: int = 1):
        self.out_dir = out_dir
        self.manifest = out_dir / MANIFEST_NAME
        self.split_states = split_states
        self.breaker = CircuitBreaker()
        self._manifest_lock = threading.Lock()
        self._local = threading.local()

    def _client(self) -> httpx.Client:
        if not hasattr(self._local, "client"):
            # OS trust store: Geocorr's certificate (renewed 2026-10-29) chains to emSign Root TLS
            # CA - G1, which macOS trusts but certifi did not include as of 2026.10.23.
            self._local.client = httpx.Client(
                timeout=BROKER_TIMEOUT, headers={"User-Agent": USER_AGENT}, follow_redirects=True,
                verify=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT),
            )
        return self._local.client

    def _fetch(self, job: Job, states: tuple[str, ...]) -> tuple[str, str]:
        """One Geocorr request with retries; returns (csv_url, csv_text)."""
        last_exc: Exception | None = None
        for attempt in range(1, ATTEMPTS + 1):
            self.breaker.wait()
            try:
                client = self._client()
                page = client.get(BROKER_URL, params=build_params(job, states))
                page.raise_for_status()
                csv_url = extract_csv_link(page.text)
                resp = client.get(csv_url)
                resp.raise_for_status()
                self.breaker.success()
                return csv_url, decode_csv(resp.content)
            except GeocorrError:
                raise  # deterministic SAS error: retrying won't help
            except (httpx.HTTPError, OSError) as exc:
                last_exc = exc
                self.breaker.failure()
                backoff = 10 * 2 ** (attempt - 1) + random.uniform(0, 5)
                log.warning("%s attempt %d/%d failed (%r); retrying in %.0fs",
                            job.filename, attempt, ATTEMPTS, exc, backoff)
                time.sleep(backoff)
        raise GeocorrError(f"failed after {ATTEMPTS} attempts: {last_exc!r}")

    def run_job(self, job: Job) -> dict:
        started = time.monotonic()
        target = self.out_dir / job.filename
        record = {
            "file": job.filename,
            "source": job.source.code,
            "target": job.target.code,
            "weight": job.weight.code,
        }
        try:
            groups = [STATES]
            if self.split_states > 1:
                if not is_state_nested(job.source):
                    raise GeocorrError(
                        f"cannot split states for cross-state source {job.source.token}")
                groups = chunk_states(self.split_states)

            texts, urls = [], []
            for states in groups:
                url, text = self._fetch(job, states)
                urls.append(url)
                texts.append(text)
            # Keep both header rows from the first chunk only.
            text = texts[0] + "".join(t.split("\n", 2)[2] for t in texts[1:])
            rows = validate_csv(text, job)

            part = target.with_suffix(".csv.part")
            part.write_text(text, encoding="utf-8")
            part.replace(target)
            record.update(status="ok", rows=rows, bytes=len(text.encode()),
                          sha256=hashlib.sha256(text.encode()).hexdigest(), urls=urls)
        except Exception as exc:  # recorded in the manifest; the run continues
            record.update(status="error", error=str(exc))
        record["seconds"] = round(time.monotonic() - started, 1)
        record["finished_at"] = datetime.now(timezone.utc).isoformat()
        with self._manifest_lock, self.manifest.open("a") as fh:
            fh.write(json.dumps(record) + "\n")
        return record


def select_jobs(only: list[str] | None, weights: list[str] | None) -> list[Job]:
    weight_objs = [WEIGHT_BY_TOKEN[w] for w in weights] if weights else list(WEIGHTS)
    if only:
        unknown = [t for t in only if t not in GEOGRAPHY_BY_TOKEN]
        if unknown:
            raise SystemExit(f"unknown geographies: {unknown}")
    jobs = []
    for source, target in pairs():
        if only and not (source.token in only and target.token in only):
            continue
        jobs += [Job(source, target, w) for w in weight_objs]
    return jobs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workers", type=int, default=4, help=f"parallel requests (1-{MAX_WORKERS})")
    parser.add_argument("--only", help="comma-separated geography tokens; pairs among these only")
    parser.add_argument("--weights", help="comma-separated weight tokens")
    parser.add_argument("--split-states", type=int, default=1,
                        help="split each request into N state groups (state-nested sources only)")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    workers = max(1, min(args.workers, MAX_WORKERS))
    jobs = select_jobs(args.only.split(",") if args.only else None,
                       args.weights.split(",") if args.weights else None)

    OUT_DIR.mkdir(exist_ok=True)
    pending = [j for j in jobs if not (OUT_DIR / j.filename).exists()]
    log.info("%d jobs selected, %d already downloaded, %d pending, %d workers",
             len(jobs), len(jobs) - len(pending), len(pending), workers)
    if args.dry_run:
        for job in pending:
            print(job.filename)
        return 0

    downloader = Downloader(OUT_DIR, split_states=args.split_states)
    failed = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(downloader.run_job, job): job for job in pending}
        for done, future in enumerate(as_completed(futures), 1):
            rec = future.result()
            if rec["status"] == "ok":
                log.info("[%d/%d] ok %s (%d rows, %ss)", done, len(pending), rec["file"],
                         rec["rows"], rec["seconds"])
            else:
                failed += 1
                log.error("[%d/%d] FAILED %s: %s", done, len(pending), rec["file"], rec["error"])
    log.info("done: %d ok, %d failed", len(pending) - failed, failed)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
