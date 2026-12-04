"""Tax & Indian GST compliance database tables and repositories."""

from backend.db.tax.tables import (
    tax_discrepancies_table,
    tax_filing_attempts_table,
    tax_metadata,
    tax_periods_table,
    tax_reconciliations_table,
    tax_return_drafts_table,
    tax_return_versions_table,
)

__all__ = [
    "tax_discrepancies_table",
    "tax_filing_attempts_table",
    "tax_metadata",
    "tax_periods_table",
    "tax_reconciliations_table",
    "tax_return_drafts_table",
    "tax_return_versions_table",
]
