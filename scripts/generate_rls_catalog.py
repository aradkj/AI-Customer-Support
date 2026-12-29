"""Generate canonical docs/OPERATIONS/expected_rls_catalog.json directly from migrations."""

import json
import os
import re
from pathlib import Path

from sqlalchemy import create_engine, inspect

from alembic import command
from alembic.config import Config

REPO_ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS_DIR = REPO_ROOT / "backend" / "alembic" / "versions"
OUTPUT_PATH = REPO_ROOT / "docs" / "OPERATIONS" / "expected_rls_catalog.json"

TARGET_MIGRATIONS = [
    "0002_phase1_core_tenant_auth",
    "0003_phase2_documents_knowledge_rag",
    "0004_phase3_providers_routing_usage",
    "0005_phase4_conversations_agent",
    "0006_phase5_ticketing_handoff",
    "0007_phase5_1_ticket_counters",
    "0008_phase6_integrations_events",
]


def _extract_rls_tables() -> dict[str, tuple[str, str]]:
    """Return mapping: table_name -> (migration_stem, tenant_column)."""
    tables: dict[str, tuple[str, str]] = {}
    for stem in TARGET_MIGRATIONS:
        path = MIGRATIONS_DIR / f"{stem}.py"
        txt = path.read_text(encoding="utf-8")
        if stem == "0002_phase1_core_tenant_auth":
            tables["organizations"] = (stem, "id")
        if stem == "0007_phase5_1_ticket_counters":
            tables["ticket_counters"] = (stem, "organization_id")
            continue
        m = re.search(r"_RLS_TABLES(?:_ORG_ID)?\s*=\s*\((.*?)\)", txt, re.S)
        if m:
            for tbl in re.findall(r'"([^"]+)"', m.group(1)):
                tables[tbl] = (stem, "organization_id")
    return tables


def build_manifest() -> dict:
    db_path = REPO_ROOT / "backend" / "_rls_manifest_tmp.db"
    if db_path.exists():
        db_path.unlink()
    old_db_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = f"sqlite:///{db_path.as_posix()}"
    engine = None
    try:
        from app.core.config import get_settings  # noqa: PLC0415

        get_settings.cache_clear()
        cfg = Config(str(REPO_ROOT / "backend" / "alembic.ini"))
        cfg.set_main_option("script_location", str(REPO_ROOT / "backend" / "alembic"))
        command.upgrade(cfg, "head")

        engine = create_engine(f"sqlite:///{db_path.as_posix()}")
        insp = inspect(engine)
        rls_map = _extract_rls_tables()

        table_specs = []
        for tbl_name in sorted(rls_map.keys()):
            mig_stem, tenant_col = rls_map[tbl_name]
            cols = [c["name"] for c in insp.get_columns(tbl_name)]
            pk = insp.get_pk_constraint(tbl_name).get("constrained_columns", [])
            idxs = sorted(
                idx["name"]
                for idx in insp.get_indexes(tbl_name)
                if idx.get("name") and not idx["name"].startswith("sqlite_")
            )
            norm_expr = (
                f"current_setting('app.rls_bypass',true)='true'"
                f"or{tenant_col}=current_setting('app.current_org_id',true)"
            )
            table_specs.append(
                {
                    "schema": "public",
                    "table": tbl_name,
                    "source_migration": mig_stem,
                    "tenant_column": tenant_col,
                    "rls_enabled": True,
                    "rls_forced": True,
                    "primary_key_columns": pk,
                    "required_columns": sorted(
                        set(pk + [tenant_col] + (["id"] if "id" in cols else []))
                    ),
                    "required_indexes": idxs,
                    "policies": [
                        {
                            "policyname": f"{tbl_name}_tenant_isolation",
                            "permissive": "PERMISSIVE",
                            "cmd": "ALL",
                            "roles": ["public"],
                            "using_required": True,
                            "with_check_required": True,
                            "normalized_using": norm_expr,
                            "normalized_with_check": norm_expr,
                            "normalized_using_alt": (
                                f"{tenant_col}=current_setting('app.current_org_id',true)"
                                f"orcurrent_setting('app.rls_bypass',true)='true'"
                            ),
                            "normalized_with_check_alt": (
                                f"{tenant_col}=current_setting('app.current_org_id',true)"
                                f"orcurrent_setting('app.rls_bypass',true)='true'"
                            ),
                        }
                    ],
                }
            )
    finally:
        if engine is not None:
            engine.dispose()
        if old_db_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = old_db_url
        try:
            from app.core.config import get_settings  # noqa: PLC0415

            get_settings.cache_clear()
        except Exception:
            pass
        if db_path.exists():
            db_path.unlink()

    return {
        "schema_version": "phase7.2.4-v1",
        "derived_from_migrations": TARGET_MIGRATIONS,
        "required_extensions": ["vector"],
        "tenant_tables": sorted(rls_map.keys()),
        "row_count_tables": [
            "organizations",
            "organization_memberships",
            "tickets",
            "conversations",
            "documents",
            "integration_instances",
            "webhook_deliveries",
            "audit_events",
        ],
        "table_specs": table_specs,
    }


if __name__ == "__main__":
    manifest = build_manifest()
    OUTPUT_PATH.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Generated {OUTPUT_PATH} with {len(manifest['table_specs'])} tenant table specs.")
