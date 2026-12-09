"""
export_source_to_parquet.py

Exports the four EnterpriseBanking tables from local SQL Server to Parquet
files, so they can be uploaded to a Databricks volume (Free Edition can't
reach a SQL Server on your PC over JDBC).

Why Parquet and not CSV:
  - Keeps real types: DECIMAL(18,2) stays decimal, timestamps stay timestamps.
  - Keeps NULL and '' (empty string) as different values. CSV can't, and our
    missing-email defect uses both on purpose.
  - Keeps leading/trailing spaces exactly as stored.

Run from the repo root with the edp environment active:
    python scripts/export_source_to_parquet.py

Output: data/export/<table>.parquet  (data/ is git-ignored)
"""

from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pyodbc

# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------
CONN_STR = (
    "Driver={ODBC Driver 18 for SQL Server};"
    "Server=localhost,1433;"
    "Database=EnterpriseBanking;"
    "Trusted_Connection=yes;"
    "TrustServerCertificate=yes;"
)
TABLES = ["Branches", "Customers", "Accounts", "Transactions"]
OUTPUT_DIR = Path("data/export")

# Python type pyodbc returns -> Parquet (Arrow) type
TYPE_MAP = {
    int: pa.int64(),
    str: pa.string(),
    date: pa.date32(),
    datetime: pa.timestamp("ms", tz="UTC"),   # our SQL Server timestamps are UTC
    bool: pa.bool_(),
}


def arrow_field(column_description):
    """Build a Parquet column definition from pyodbc's cursor.description entry."""
    name, py_type, _display, _internal, precision, scale, nullable = column_description
    if py_type is Decimal:
        arrow_type = pa.decimal128(precision, scale)   # DECIMAL(18,2) stays DECIMAL(18,2)
    else:
        arrow_type = TYPE_MAP[py_type]
    return pa.field(name, arrow_type, nullable=bool(nullable))


def rows_to_arrow(description, rows):
    schema = pa.schema([arrow_field(col) for col in description])
    columns = list(zip(*rows)) if rows else [[] for _ in schema]
    arrays = [pa.array(values, type=field.type) for values, field in zip(columns, schema)]
    return pa.Table.from_arrays(arrays, schema=schema)


def export_table(conn, table):
    cur = conn.cursor()
    cur.execute(f"SELECT * FROM dbo.{table} ORDER BY 1")   # ORDER BY 1 = primary key
    rows = cur.fetchall()
    arrow_table = rows_to_arrow(cur.description, rows)

    path = OUTPUT_DIR / f"{table.lower()}.parquet"
    pq.write_table(arrow_table, path)
    return path, arrow_table.num_rows


def main():
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    conn = pyodbc.connect(CONN_STR)
    try:
        print("Exporting...")
        for table in TABLES:
            path, n = export_table(conn, table)
            print(f"  {table:<13} {n:>8,} rows -> {path}")
    finally:
        conn.close()

    # Checkpoint: read the files back and confirm NULL vs '' survived
    customers = pq.read_table(OUTPUT_DIR / "customers.parquet", columns=["email"]).column("email")
    null_emails = customers.null_count
    blank_emails = sum(1 for v in customers.to_pylist() if v is not None and v.strip() == "")
    print(f"\nCustomers email: {null_emails} NULL + {blank_emails} blank = {null_emails + blank_emails} missing")

    schema = pq.read_schema(OUTPUT_DIR / "transactions.parquet")
    print("\nTransactions schema:")
    for field in schema:
        print(f"  {field.name:<18} {field.type}")


if __name__ == "__main__":
    main()
