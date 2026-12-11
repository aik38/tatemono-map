"""One private-row selection contract for aggregation and rendering."""
from __future__ import annotations
import re
from datetime import date
import unicodedata


def room_identity(value):
    value = unicodedata.normalize("NFKC", value or "").strip().upper()
    value = re.sub(r"(?:号室|号)$", "", value).strip()
    if re.fullmatch(r"(?:[0-9]+[A-Z]?|[A-Z]+[0-9]+|[A-Z]+-[0-9]+)", value):
        return value
    return None


def incomplete_without_unit(row):
    # Missing price alone is not a rejection: the unit identity and both
    # essential numeric terms must all be absent before it is unpublishable.
    return row["rent_yen"] is None and row["area_sqm"] is None and not room_identity(row.get("room_label"))



def canonical_key(value, aliases):
    seen = set()
    while value in aliases and aliases[value] != value:
        if value in seen:
            raise ValueError("alias_cycle")
        seen.add(value)
        value = aliases[value]
    return value



def _acquisition_date(value):
    match = re.search(r"(?<![0-9])([0-9]{4})[-/]?([0-9]{2})[-/]?([0-9]{2})(?![0-9])", value or "")
    if match:
        try:
            return date(*map(int, match.groups()))
        except ValueError:
            pass
    return None

def effective_rentals(conn, diagnostics=None):
    metrics = diagnostics if diagnostics is not None else {}
    metrics.update(held_legacy=0, held_other=0, new_missing_terms_without_unit=0, duplicate_units_suppressed=0, exact_room_fallbacks=0)
    aliases = dict(conn.execute("SELECT alias_key,canonical_key FROM building_key_aliases"))
    ranks = dict(conn.execute("SELECT source,priority_rank FROM source_priority WHERE domain='rental' AND enabled=1"))
    rows = conn.execute("""
        SELECT l.* FROM listings l
        WHERE (l.ingest_run_id IN (SELECT ingest_run_id FROM current_ingest_snapshots)
          OR EXISTS (SELECT 1 FROM cloud_retained_listings h JOIN current_ingest_snapshots s
            ON s.source=h.scope_key AND s.ingest_run_id=h.ingest_run_id WHERE h.listing_key=l.listing_key)
          OR (l.ingest_run_id IS NULL AND NOT EXISTS (SELECT 1 FROM current_ingest_snapshots)))
        AND (EXISTS (SELECT 1 FROM cloud_retained_listings h JOIN current_ingest_snapshots s
            ON s.source=h.scope_key AND s.ingest_run_id=h.ingest_run_id WHERE h.listing_key=l.listing_key)
          OR NOT EXISTS (
          SELECT 1 FROM cloud_baseline_ownership o
          JOIN current_ingest_snapshots s ON s.source=o.scope_key
          WHERE o.listing_key=l.listing_key))
        AND NOT EXISTS (
          SELECT 1 FROM cloud_unit_overlaps o JOIN current_ingest_snapshots s
            ON s.source=o.scope_key AND s.ingest_run_id=o.ingest_run_id
          WHERE o.listing_key=l.listing_key)
        ORDER BY l.id DESC
    """).fetchall()
    has_holds = conn.execute("SELECT 1 FROM sqlite_master WHERE name='quality_listing_holds'").fetchone()
    holds = dict(conn.execute("SELECT listing_key,reason FROM quality_listing_holds WHERE resolved_at IS NULL")) if has_holds else {}
    # A former exact unit overlap remains evidence after a verified refresh
    # drops the unit. Only supersede dated legacy imports, never another
    # independently verified company snapshot (including a failed week's fallback).
    superseded = set()
    for key, updated, snapshot in conn.execute("""
        SELECT DISTINCT o.listing_key,l.updated_at,current.snapshot_key
        FROM cloud_unit_overlaps o
        JOIN current_ingest_snapshots s ON s.source=o.scope_key
        JOIN ingest_runs current ON current.id=s.ingest_run_id
        JOIN listings l ON l.listing_key=o.listing_key
        JOIN ingest_runs old ON old.id=l.ingest_run_id
        WHERE o.ingest_run_id<>s.ingest_run_id
          AND l.ingest_run_id IN (SELECT ingest_run_id FROM current_ingest_snapshots)
          AND (old.source='master_import' OR
               (old.source LIKE 'realpro:batch:%' AND old.snapshot_key NOT LIKE 'verified:%'))
          AND ((s.source LIKE 'ulucks:%' AND l.source_kind='ulucks')
            OR (s.source LIKE 'realpro:batch:%' AND l.source_kind='realpro'
                AND current.snapshot_key LIKE 'verified:%'))
    """):
        cutoff, listed = _acquisition_date(snapshot), _acquisition_date(updated)
        if cutoff and listed and listed < cutoff:
            superseded.add(key)
    grouped = {}
    for raw in rows:
        row = dict(raw)
        if row['listing_key'] in superseded:
            continue
        if row['listing_key'] in holds:
            metrics['held_legacy' if holds[row['listing_key']].startswith('legacy_') else 'held_other'] += 1
            continue
        if incomplete_without_unit(row):
            metrics['new_missing_terms_without_unit'] += 1
            continue
        if row['building_key']:
            row['building_key'] = canonical_key(row['building_key'], aliases)
            grouped.setdefault(row['building_key'], []).append(row)
    # An absent upper-provider room cannot revive an older lower-provider ad.
    # Only a newer, dated and complete active snapshot supplies that evidence.
    # Past building coverage alone cannot suppress a current lower-provider ad.
    coverage = {}
    for building, source, snapshot in conn.execute("""
        SELECT DISTINCT l.building_key,l.source_kind,current.snapshot_key
        FROM current_ingest_snapshots s
        JOIN ingest_runs current ON current.id=s.ingest_run_id
        JOIN ingest_runs history ON history.source=s.source AND history.id<>current.id
        JOIN listings l ON l.ingest_run_id=history.id
        WHERE s.source LIKE 'ulucks:%'
           OR (s.source LIKE 'realpro:batch:%' AND current.snapshot_key LIKE 'verified:%')
        UNION
        SELECT DISTINCT l.building_key,l.source_kind,current.snapshot_key
        FROM cloud_baseline_ownership o
        JOIN current_ingest_snapshots s ON s.source=o.scope_key
        JOIN ingest_runs current ON current.id=s.ingest_run_id
        JOIN listings l ON l.listing_key=o.listing_key
        WHERE s.source LIKE 'ulucks:%'
    """):
        observed = _acquisition_date(snapshot)
        if building and source in ranks and observed:
            known = coverage.setdefault(canonical_key(building, aliases), {})
            rank = ranks[source]
            known[rank] = max(observed, known.get(rank, observed))
    run_dates = {run: _acquisition_date(key) for run, key in conn.execute(
        "SELECT id,snapshot_key FROM ingest_runs")}
    selected = []
    for building, items in grouped.items():
        observations = coverage.get(building, {})
        eligible = []
        for row in items:
            observed = run_dates.get(row['ingest_run_id']) or _acquisition_date(row.get('updated_at'))
            rank = ranks.get(row['source_kind'])
            if rank is not None and observed and any(
                upper_rank < rank and observed < cutoff for upper_rank, cutoff in observations.items()
            ):
                continue
            eligible.append(row)
        # Active offers still use the existing building-wide provider priority.
        best = min((ranks[r['source_kind']] for r in eligible if r['source_kind'] in ranks), default=None)
        selected.extend(r for r in eligible if best is None or ranks.get(r['source_kind']) == best)
    # Deduplicate only explicit, literally equivalent units. Never collapse
    # anonymous offers by rent, area or layout. Keep one complete source row.
    units = {}
    anonymous = []
    for row in selected:
        room = room_identity(row.get('room_label'))
        if room is None:
            anonymous.append(row)
            continue
        key = (row['building_key'], room)
        old = units.get(key)
        if old is not None:metrics['duplicate_units_suppressed'] += 1
        def score(r):
            return (int(r['rent_yen'] is not None) + int(r['area_sqm'] is not None),
                    str(r.get('updated_at') or ''), r.get('id') or 0)
        if old is None or score(row) > score(old):
            units[key] = row
    return anonymous + list(units.values())
