"""Dump the listings table for spreadsheets and notebooks."""

from __future__ import annotations

import csv
import json
from typing import TextIO

from radar.db import Database

# Left out by default, so an export can be shared without exposing the people in it.
PERSONAL = {"landlord_name", "landlord_id", "house_number", "house_number_addition"}


def export(db: Database, fmt: str, out: TextIO, include_personal: bool = False) -> int:
    count = 0
    with db._cursor() as cur:
        cur.execute("SELECT * FROM listings ORDER BY listing_id")
        columns = [c.name for c in cur.description]
        keep = [i for i, name in enumerate(columns) if include_personal or name not in PERSONAL]
        writer = csv.writer(out) if fmt == "csv" else None
        if writer:
            writer.writerow([columns[i] for i in keep])
        for row in cur:
            count += 1
            if writer:
                writer.writerow([row[i] for i in keep])
            else:
                record = {columns[i]: row[i] for i in keep if row[i] is not None}
                out.write(json.dumps(record, default=str, ensure_ascii=False) + "\n")
    return count
