"""PostgreSQL-native canonical RLS & schema catalog extractor (Phase 7.2.5).

Extracts ACTUAL catalog definitions directly from a migrated PostgreSQL 16 database
using PostgreSQL system catalogs:
- ``pg_extension`` (extensions & versions)
- ``pg_class`` / ``pg_namespace`` (RLS-enabled tables discovered dynamically — no regex!)
- ``pg_attribute`` / ``pg_type`` / ``format_type()`` (exact PG types, modifiers, nullability)
- ``pg_constraint`` (primary keys, foreign keys w/ ON DELETE & ON UPDATE, unique constraints)
- ``pg_index`` / ``pg_indexes`` / ``pg_get_expr(indpred, indrelid)`` (indexes, order, predicates)
- ``pg_policies`` (exact rendered ``qual`` and ``with_check`` — NO hardcoded templates,
  NO parenthesis stripping!)

Usage:
  # Generate canonical manifest from a clean migrated PostgreSQL database:
  python scripts/generate_rls_catalog.py --database-url postgresql+psycopg://... \\
      --output docs/OPERATIONS/expected_rls_catalog.json

  # Verify a PostgreSQL database matches a committed manifest (exits non-zero on drift):
  python scripts/generate_rls_catalog.py --database-url postgresql+psycopg://... \\
      --verify docs/OPERATIONS/expected_rls_catalog.json
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT_PATH = REPO_ROOT / "docs" / "OPERATIONS" / "expected_rls_catalog.json"
MANIFEST_SCHEMA_VERSION = "phase7.2.5-pg16-v1"

_FK_ACTION_MAP = {
    "a": "NO ACTION",
    "r": "RESTRICT",
    "c": "CASCADE",
    "n": "SET NULL",
    "d": "SET DEFAULT",
}

_ROW_COUNT_CANDIDATES = [
    "organizations",
    "organization_memberships",
    "tickets",
    "conversations",
    "documents",
    "integration_instances",
    "webhook_deliveries",
    "audit_events",
]


def normalize_ws_only(expr: str | None) -> str:
    """Normalize ONLY whitespace while preserving EVERY parenthesis, cast & operator grouping."""
    if not expr:
        return ""
    return re.sub(r"\s+", " ", expr).strip()


def _normalize_pg_url(url: str) -> str:
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+psycopg://", 1)
    return url


def extract_pg_catalog(database_url: str, *, schema: str = "public") -> dict[str, Any]:
    """Extract deterministic canonical catalog JSON from a live PostgreSQL database."""
    url = _normalize_pg_url(database_url)
    if not url.startswith("postgresql+"):
        raise RuntimeError(
            "generate_rls_catalog.py requires a real PostgreSQL DATABASE_URL "
            "(SQLite reflection is NOT supported for canonical RLS manifests)."
        )

    engine = create_engine(url, future=True)
    try:
        with engine.connect() as conn:
            pg_version_num = int(conn.execute(text("SHOW server_version_num")).scalar_one())
            alembic_rev = (
                conn.execute(text("SELECT version_num FROM public.alembic_version LIMIT 1"))
                .scalar_one_or_none()
            )
            if not alembic_rev:
                raise RuntimeError("Missing alembic_version row; run 'alembic upgrade head' first.")

            # 1. Extensions (exclude built-in plpgsql unless present; record vector etc.)
            ext_rows = conn.execute(
                text(
                    """
                    SELECT extname, extversion
                    FROM pg_extension
                    WHERE extname <> 'plpgsql'
                    ORDER BY extname
                    """
                )
            ).mappings().all()
            extensions = [
                {"extname": str(r["extname"]), "extversion": str(r["extversion"])}
                for r in ext_rows
            ]

            # 2. Discover ALL tenant-owned tables dynamically via pg_class RLS flags.
            tbl_rows = conn.execute(
                text(
                    """
                    SELECT n.nspname AS schema_name,
                           c.relname AS table_name,
                           c.relrowsecurity AS rls_enabled,
                           c.relforcerowsecurity AS rls_forced
                    FROM pg_class c
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = :schema
                      AND c.relkind IN ('r', 'p')
                      AND (c.relrowsecurity = true OR c.relforcerowsecurity = true)
                    ORDER BY c.relname
                    """
                ),
                {"schema": schema},
            ).mappings().all()
            if not tbl_rows:
                raise RuntimeError(f"No RLS-enabled tables found in schema '{schema}'.")

            table_specs: list[dict[str, Any]] = []
            tenant_tables: list[str] = []

            for tr in tbl_rows:
                tbl = str(tr["table_name"])
                tenant_tables.append(tbl)

                # Columns (exact PostgreSQL type, modifier via format_type, nullability)
                col_rows = conn.execute(
                    text(
                        """
                        SELECT a.attname AS column_name,
                               format_type(a.atttypid, a.atttypmod) AS data_type,
                               a.attnotnull AS not_null
                        FROM pg_attribute a
                        JOIN pg_class c ON c.oid = a.attrelid
                        JOIN pg_namespace n ON n.oid = c.relnamespace
                        WHERE n.nspname = :schema
                          AND c.relname = :tbl
                          AND a.attnum > 0
                          AND NOT a.attisdropped
                        ORDER BY a.attnum
                        """
                    ),
                    {"schema": schema, "tbl": tbl},
                ).mappings().all()
                columns = [
                    {
                        "name": str(r["column_name"]),
                        "data_type": str(r["data_type"]),
                        "not_null": bool(r["not_null"]),
                    }
                    for r in col_rows
                ]

                # Primary key columns in exact key order
                pk_row = conn.execute(
                    text(
                        """
                        SELECT con.conname AS constraint_name,
                               ARRAY(
                                   SELECT a.attname
                                   FROM unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord)
                                   JOIN pg_attribute a
                                     ON a.attrelid = con.conrelid AND a.attnum = k.attnum
                                   ORDER BY k.ord
                               ) AS columns
                        FROM pg_constraint con
                        JOIN pg_class c ON c.oid = con.conrelid
                        JOIN pg_namespace n ON n.oid = c.relnamespace
                        WHERE n.nspname = :schema
                          AND c.relname = :tbl
                          AND con.contype = 'p'
                        """
                    ),
                    {"schema": schema, "tbl": tbl},
                ).mappings().first()
                primary_key = (
                    {
                        "name": str(pk_row["constraint_name"]),
                        "columns": [str(c) for c in pk_row["columns"]],
                    }
                    if pk_row
                    else None
                )

                # Foreign keys (columns, ref schema/table/columns, ON DELETE / ON UPDATE)
                fk_rows = conn.execute(
                    text(
                        """
                        SELECT con.conname AS constraint_name,
                               rn.nspname AS ref_schema,
                               rc.relname AS ref_table,
                               con.confdeltype::text AS del_type,
                               con.confupdtype::text AS upd_type,
                               ARRAY(
                                   SELECT a.attname
                                   FROM unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord)
                                   JOIN pg_attribute a
                                     ON a.attrelid = con.conrelid AND a.attnum = k.attnum
                                   ORDER BY k.ord
                               ) AS columns,
                               ARRAY(
                                   SELECT a.attname
                                   FROM unnest(con.confkey) WITH ORDINALITY AS k(attnum, ord)
                                   JOIN pg_attribute a
                                     ON a.attrelid = con.confrelid AND a.attnum = k.attnum
                                   ORDER BY k.ord
                               ) AS ref_columns
                        FROM pg_constraint con
                        JOIN pg_class c ON c.oid = con.conrelid
                        JOIN pg_namespace n ON n.oid = c.relnamespace
                        JOIN pg_class rc ON rc.oid = con.confrelid
                        JOIN pg_namespace rn ON rn.oid = rc.relnamespace
                        WHERE n.nspname = :schema
                          AND c.relname = :tbl
                          AND con.contype = 'f'
                        ORDER BY con.conname
                        """
                    ),
                    {"schema": schema, "tbl": tbl},
                ).mappings().all()
                foreign_keys = [
                    {
                        "name": str(r["constraint_name"]),
                        "columns": [str(c) for c in r["columns"]],
                        "ref_schema": str(r["ref_schema"]),
                        "ref_table": str(r["ref_table"]),
                        "ref_columns": [str(c) for c in r["ref_columns"]],
                        "on_delete": _FK_ACTION_MAP.get(str(r["del_type"]), str(r["del_type"])),
                        "on_update": _FK_ACTION_MAP.get(str(r["upd_type"]), str(r["upd_type"])),
                    }
                    for r in fk_rows
                ]

                # Unique constraints
                uq_rows = conn.execute(
                    text(
                        """
                        SELECT con.conname AS constraint_name,
                               ARRAY(
                                   SELECT a.attname
                                   FROM unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord)
                                   JOIN pg_attribute a
                                     ON a.attrelid = con.conrelid AND a.attnum = k.attnum
                                   ORDER BY k.ord
                               ) AS columns
                        FROM pg_constraint con
                        JOIN pg_class c ON c.oid = con.conrelid
                        JOIN pg_namespace n ON n.oid = c.relnamespace
                        WHERE n.nspname = :schema
                          AND c.relname = :tbl
                          AND con.contype = 'u'
                        ORDER BY con.conname
                        """
                    ),
                    {"schema": schema, "tbl": tbl},
                ).mappings().all()
                unique_constraints = [
                    {
                        "name": str(r["constraint_name"]),
                        "columns": [str(c) for c in r["columns"]],
                    }
                    for r in uq_rows
                ]

                # Indexes (uniqueness, exact key order, predicate, exact rendered indexdef)
                idx_rows = conn.execute(
                    text(
                        """
                        SELECT ic.relname AS index_name,
                               ix.indisunique AS is_unique,
                               ix.indisprimary AS is_primary,
                               pg_get_expr(ix.indpred, ix.indrelid) AS predicate,
                               pg_get_indexdef(ix.indexrelid) AS indexdef
                        FROM pg_index ix
                        JOIN pg_class tc ON tc.oid = ix.indrelid
                        JOIN pg_namespace tn ON tn.oid = tc.relnamespace
                        JOIN pg_class ic ON ic.oid = ix.indexrelid
                        WHERE tn.nspname = :schema
                          AND tc.relname = :tbl
                        ORDER BY ic.relname
                        """
                    ),
                    {"schema": schema, "tbl": tbl},
                ).mappings().all()
                indexes = [
                    {
                        "name": str(r["index_name"]),
                        "is_unique": bool(r["is_unique"]),
                        "is_primary": bool(r["is_primary"]),
                        "predicate": (
                            normalize_ws_only(str(r["predicate"]))
                            if r["predicate"] is not None
                            else None
                        ),
                        "indexdef": normalize_ws_only(str(r["indexdef"])),
                    }
                    for r in idx_rows
                ]

                # Policies (ACTUAL pg_policies definitions — NO templates, NO paren stripping!)
                pol_rows = conn.execute(
                    text(
                        """
                        SELECT policyname,
                               permissive,
                               cmd,
                               roles,
                               qual,
                               with_check
                        FROM pg_policies
                        WHERE schemaname = :schema
                          AND tablename = :tbl
                        ORDER BY policyname
                        """
                    ),
                    {"schema": schema, "tbl": tbl},
                ).mappings().all()
                policies = [
                    {
                        "policyname": str(r["policyname"]),
                        "permissive": str(r["permissive"]),
                        "cmd": str(r["cmd"]),
                        "roles": sorted(str(role) for role in r["roles"]),
                        "using_required": r["qual"] is not None,
                        "with_check_required": r["with_check"] is not None,
                        "qual": normalize_ws_only(str(r["qual"])) if r["qual"] is not None else None,
                        "with_check": (
                            normalize_ws_only(str(r["with_check"]))
                            if r["with_check"] is not None
                            else None
                        ),
                    }
                    for r in pol_rows
                ]

                table_specs.append(
                    {
                        "schema": schema,
                        "table": tbl,
                        "rls_enabled": bool(tr["rls_enabled"]),
                        "rls_forced": bool(tr["rls_forced"]),
                        "columns": columns,
                        "primary_key": primary_key,
                        "foreign_keys": foreign_keys,
                        "unique_constraints": unique_constraints,
                        "indexes": indexes,
                        "policy_count": len(policies),
                        "policies": policies,
                    }
                )
    finally:
        engine.dispose()

    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "generated_from": "postgresql_system_catalogs",
        "pg_major_version": pg_version_num // 10000,
        "alembic_revision": str(alembic_rev),
        "required_extensions": extensions,
        "tenant_tables": tenant_tables,
        "row_count_tables": [t for t in _ROW_COUNT_CANDIDATES if t in tenant_tables],
        "table_specs": table_specs,
    }


def _strip_volatile_fields(manifest: dict[str, Any]) -> dict[str, Any]:
    """Strip only extension patch versions when comparing schema/policy equivalence."""
    cleaned = json.loads(json.dumps(manifest))
    cleaned["required_extensions"] = [
        {"extname": e["extname"]} for e in cleaned.get("required_extensions", [])
    ]
    return cleaned


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Extract or verify canonical PostgreSQL RLS & schema catalog."
    )
    parser.add_argument(
        "--database-url",
        default=os.environ.get("DATABASE_URL", ""),
        help="PostgreSQL SQLAlchemy/libpq URL (defaults to DATABASE_URL env var).",
    )
    parser.add_argument(
        "--schema",
        default="public",
        help="Target PostgreSQL schema (default: public).",
    )
    parser.add_argument(
        "--output",
        default="",
        help="Write generated manifest JSON to this path.",
    )
    parser.add_argument(
        "--verify",
        default="",
        help="Verify live PostgreSQL catalog against this committed manifest JSON.",
    )
    args = parser.parse_args(argv)

    if not args.database_url:
        print("ERROR: --database-url or DATABASE_URL is required.", file=sys.stderr)
        return 2

    actual = extract_pg_catalog(args.database_url, schema=args.schema)

    if args.verify:
        expected_path = Path(args.verify)
        expected = json.loads(expected_path.read_text(encoding="utf-8"))
        exp_norm = json.dumps(_strip_volatile_fields(expected), indent=2, sort_keys=True)
        act_norm = json.dumps(_strip_volatile_fields(actual), indent=2, sort_keys=True)
        if exp_norm != act_norm:
            diff = "\n".join(
                difflib.unified_diff(
                    exp_norm.splitlines(),
                    act_norm.splitlines(),
                    fromfile=str(expected_path),
                    tofile="live_postgresql_catalog",
                    lineterm="",
                )
            )
            print("ERROR: PostgreSQL catalog drift detected:\n" + diff, file=sys.stderr)
            return 1
        print(
            f"OK: Live PostgreSQL catalog matches {expected_path} "
            f"({len(actual['table_specs'])} tables, revision={actual['alembic_revision']})."
        )
        return 0

    out_path = Path(args.output) if args.output else DEFAULT_OUTPUT_PATH
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(actual, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        f"Generated PostgreSQL-native catalog {out_path} "
        f"({len(actual['table_specs'])} tables, pg_major={actual['pg_major_version']}, "
        f"revision={actual['alembic_revision']})."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
