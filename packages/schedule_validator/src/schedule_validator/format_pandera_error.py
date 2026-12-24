import pandas as pd
import pandera.errors


def _dup_rows(exc: pandera.errors.SchemaError) -> str:
    df = exc.data if isinstance(exc.data, pd.DataFrame) else None
    cases = exc.failure_cases if isinstance(exc.failure_cases, pd.DataFrame) else None

    cols: list[str] = []
    if cases is not None and "column" in cases.columns:
        vals = cases["column"].dropna().unique().tolist()
        cols = [str(v) for v in vals]

    # If df is missing or empty, return failure_cases if available
    if df is None or df.empty:
        if cases is not None and not cases.empty:
            return cases.to_string(index=True)
        return ""

    # If duplicate columns are present in df, extract and show duplicate rows
    if cols and all(c in df.columns for c in cols):
        d = df[df.duplicated(cols, keep=False)].sort_values(cols)
        if not d.empty:
            return d.to_string(index=True)

    if cases is not None and not cases.empty:
        return cases.to_string(index=True)

    return ""


def format_pandera_error(table_name: str, exc: pandera.errors.SchemaError | pandera.errors.SchemaErrors) -> str:
    """Formats a SchemaError or SchemaErrors into a concise, actionable error string."""
    if isinstance(exc, pandera.errors.SchemaErrors):
        if exc.schema_errors:
            return "; ".join(format_pandera_error(table_name, err) for err in exc.schema_errors)
        return f"[{table_name}] Multiple schema validation errors: {exc}"

    col = exc.schema.name if hasattr(exc, "schema") and exc.schema else "unknown"
    reason = str(getattr(exc, "reason_code", "") or "")
    check = str(exc.check or "")

    # Column present in incoming DataFrame but not declared in the DataFrameModel schema
    if (
        "COLUMN_NOT_IN_SCHEMA" in str(exc)
        or "column_in_schema" in str(exc)
        or ("COLUMN_NOT_IN_DATAFRAME" not in str(exc) and "column" in str(exc).lower() and "not in" in str(exc).lower())
    ):
        # Safely extract incoming columns
        incoming = list(exc.data.columns) if isinstance(exc.data, pd.DataFrame) else []

        # Safely extract expected schema columns
        expected: list[str] = []
        if exc.schema is not None:
            if hasattr(exc.schema, "columns") and isinstance(exc.schema.columns, dict):
                # Standard DataFrameSchema has a .columns dictionary
                expected = list(exc.schema.columns.keys())
            elif hasattr(exc.schema, "__annotations__"):
                # DataFrameModel class fallback
                annotations = getattr(exc.schema, "__annotations__", {})
                expected = [k for k in annotations if k and k[0].islower()]

        extras = [c for c in incoming if c not in expected]
        missing = [c for c in expected if c not in incoming]
        return (
            f"[{table_name}] Column/schema mismatch:\n"
            f"  - Unexpected columns: {extras}\n"
            f"  - Missing expected: {missing}\n"
            f"  - Incoming columns: {incoming}"
        )

    if "COLUMN_NOT_IN_DATAFRAME" in str(exc) or "column_in_dataframe" in str(exc):
        available = list(exc.data.columns) if isinstance(exc.data, pd.DataFrame) else []
        return f"[{table_name}] Missing required column '{col}'. Available columns: {available}"

    if "contains null values" in str(exc):
        num_nulls = len(exc.failure_cases) if exc.failure_cases is not None else "unknown"
        first_idx = (
            exc.failure_cases.index[0] if exc.failure_cases is not None and not exc.failure_cases.empty else "N/A"
        )
        return (
            f"[{table_name}] Non-nullable column '{col}' contains {num_nulls} null value(s)\n"
            f"  First occurrence at index: {first_idx}"
        )

    if "expected_dtype" in str(exc) or "cannot coerce" in str(exc):
        return f"[{table_name}] Column '{col}' failed type coercion or data_model type check: {exc.reason_code or exc}."

    if "DUPLICATE" in reason.upper() or "unique" in check.lower():
        rows = _dup_rows(exc)
        key = check or col
        extra = f"\n{rows}" if rows else ""
        return f"[{table_name}] Duplicate rows for unique key '{key}'.{extra}"

    if exc.check:
        return (
            f"[{table_name}] Check '{exc.check}' failed for column/subset: "
            f"{exc.reason_code or 'check condition not met'}."
        )

    reason_line = str(exc).split("\n")[0]
    return f"[{table_name}] {reason_line}"
