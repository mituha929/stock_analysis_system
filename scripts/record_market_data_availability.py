"""Attach reviewed availability evidence to exact saved report versions."""
import argparse
from contextlib import closing
from datetime import date, datetime, timezone
import json
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import AwareDatetime, Field, model_validator

from app.rules.schemas import StrictModel
from scripts.collect_market_history import TAIPEI
from scripts.import_market_data import connect_mysql
from scripts.market_data_store import MarketDataStore


class AvailabilityProof(StrictModel):
    report_key: str = Field(min_length=1, max_length=96)
    revision: int = Field(ge=1, strict=True)
    raw_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    available_at: AwareDatetime
    availability_url: str = Field(max_length=1000)
    published_at: AwareDatetime | None = None
    announcement_url: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def verify_metadata(self):
        if self.available_at > datetime.now(timezone.utc):
            raise ValueError("availability_time_in_future")
        if bool(self.published_at) != bool(self.announcement_url):
            raise ValueError("announcement_requires_time_and_separate_source")
        if self.published_at and self.published_at > self.available_at:
            raise ValueError("announcement_after_availability")
        for url in (self.availability_url, self.announcement_url):
            if url is None:
                continue
            parts = urlsplit(url)
            host = parts.hostname or ""
            if (parts.scheme != "https" or parts.username or parts.password
                    or not any(host == domain or host.endswith("." + domain)
                               for domain in ("twse.com.tw", "tpex.org.tw"))):
                raise ValueError("availability_requires_official_https_evidence")
        return self


def utc_sql(value):
    return (value.astimezone(timezone.utc).replace(tzinfo=None).isoformat(sep=" ", timespec="microseconds")
            if value is not None else None)


def normalize_sql_time(value):
    if value is None:
        return None
    parsed = datetime.fromisoformat(value) if isinstance(value, str) else value
    return parsed.isoformat(sep=" ", timespec="microseconds")


def period_start_for_availability(dataset, period):
    if dataset == "revenue":
        year, month = map(int, period.split("-"))
        return date(year + month // 12, month % 12 + 1, 1)
    if dataset in {"income", "balance"}:
        year, quarter = map(int, period.split("-Q"))
        return date(year + quarter // 4, (quarter * 3) % 12 + 1, 1)
    return date.fromisoformat(period)


def record_proofs(store, proofs):
    changed = 0
    store.begin()
    try:
        with closing(store.connection.cursor()) as cursor:
            for proof in proofs:
                store.execute(cursor, """
                    SELECT s.dataset, s.period, p.raw_sha256, p.source_metadata, p.published_at, p.available_at
                    FROM market_data_series s JOIN market_data_snapshots p ON p.report_key = s.report_key
                    WHERE p.report_key = ? AND p.revision = ?
                """ + (" FOR UPDATE" if store.mysql else ""), (proof.report_key, proof.revision))
                row = cursor.fetchone()
                if row is None or row[2] != proof.raw_sha256:
                    raise ValueError("availability_report_version_mismatch")
                dataset, period, _, source_metadata, published, available = row
                if proof.available_at.astimezone(TAIPEI).date() < period_start_for_availability(dataset, period):
                    raise ValueError("availability_precedes_report_period_end")
                metadata = json.loads(source_metadata)
                evidence = {"availability_url": proof.availability_url, "announcement_url": proof.announcement_url,
                            "raw_sha256": proof.raw_sha256}
                proposed = utc_sql(proof.published_at), utc_sql(proof.available_at), evidence
                if available is not None or published is not None:
                    prior = normalize_sql_time(published), normalize_sql_time(available), metadata.get("availability_evidence")
                    if prior != proposed:
                        raise ValueError("availability_evidence_already_recorded")
                    continue
                store.execute(cursor, """
                    SELECT 1 FROM market_data_snapshots
                    WHERE report_key = ? AND available_at = ? AND revision <> ?
                """, (proof.report_key, proposed[1], proof.revision))
                if cursor.fetchone():
                    raise ValueError("availability_time_ambiguous_for_versions")
                metadata["availability_evidence"] = evidence
                store.execute(cursor, """
                    UPDATE market_data_snapshots SET published_at = ?, available_at = ?, source_metadata = ?
                    WHERE report_key = ? AND revision = ?
                """, (*proposed[:2], json.dumps(metadata, ensure_ascii=False), proof.report_key, proof.revision))
                changed += 1
        store.connection.commit()
    except BaseException:
        store.connection.rollback()
        raise
    return changed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--apply-mysql", action="store_true")
    parser.add_argument("--confirm-database")
    args = parser.parse_args()
    if args.apply_mysql != bool(args.confirm_database):
        parser.error("MySQL writes require --apply-mysql --confirm-database")
    try:
        items = json.loads(args.manifest.read_text(encoding="utf-8"))
        if not isinstance(items, list) or not 1 <= len(items) <= 100:
            raise ValueError("availability_manifest_requires_1_to_100_entries")
        proofs = [AvailabilityProof.model_validate(item) for item in items]
        if not args.apply_mysql:
            print(json.dumps({"mode": "plan", "versions": len(proofs)}))
            return 0
        with closing(connect_mysql(args.confirm_database)) as db:
            print(json.dumps({"recorded": record_proofs(MarketDataStore(db, mysql=True), proofs)}))
        return 0
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Availability evidence rejected: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
