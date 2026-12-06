"""
generate_source_data.py

Loads synthetic data into the EnterpriseBanking SQL Server database, with
deliberate data-quality defects mixed in for the Silver layer to handle.

    Branches        50 rows
    Customers    5,000 rows  (about 3% are duplicate people under a new customer_id)
    Accounts    10,000 rows
    Transactions 100,000 rows

Run from the repo root with the edp environment active:
    python scripts/generate_source_data.py

Re-runnable: empties the four tables first. Same SEED -> same data every run
(as long as the Faker version in requirements-dev.txt doesn't change).
All timestamps are UTC.
"""

import random
from collections import Counter
from datetime import date, datetime, time, timedelta
from decimal import Decimal

import pyodbc
from faker import Faker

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

SEED = 42
N_BRANCHES = 50
N_CUSTOMERS = 5_000          # total rows, duplicates included
N_ACCOUNTS = 10_000
N_TRANSACTIONS = 100_000
BATCH_SIZE = 10_000

# Date windows
CUSTOMER_START, CUSTOMER_END = datetime(2015, 1, 1), datetime(2024, 6, 30)
ACCOUNT_OPEN_END = date(2024, 12, 31)
TXN_START, TXN_END = datetime(2025, 1, 1), datetime(2026, 11, 30, 23, 59, 59)

# Defect rates (share of rows)
CUST_DUPLICATE_RATE = 0.03
CUST_MISSING_EMAIL_RATE = 0.05
CUST_WHITESPACE_RATE = 0.05
CUST_NULL_RATE = 0.01
ACCT_NULL_OPENED_RATE = 0.01
TXN_ORPHAN_RATE = 0.01
TXN_INVALID_AMOUNT_RATE = 0.01
TXN_NULL_AMOUNT_RATE = 0.005
TXN_MESSY_TYPE_RATE = 0.02
TXN_NULL_FIELD_RATE = 0.01
HOT_ACCOUNT_SHARE = 0.10     # 10% of accounts...
HOT_TRAFFIC_SHARE = 0.50     # ...receive about 50% of transactions (skew for later Spark exercises)

# ---------------------------------------------------------------------------
# Reference data
# ---------------------------------------------------------------------------
REGIONS = {
    "NORTHEAST": ["CT", "ME", "MA", "NH", "RI", "VT", "NJ", "NY", "PA"],
    "MIDWEST":   ["IL", "IN", "MI", "OH", "WI", "IA", "KS", "MN", "MO", "NE", "ND", "SD"],
    "SOUTHEAST": ["DE", "FL", "GA", "MD", "NC", "SC", "VA", "WV", "AL", "KY", "MS", "TN", "AR", "LA"],
    "SOUTHWEST": ["AZ", "NM", "OK", "TX"],
    "WEST":      ["CO", "ID", "MT", "NV", "UT", "WY", "AK", "CA", "HI", "OR", "WA"],
}
STATE_REGION = {s: r for r, states in REGIONS.items() for s in states}
STATES = list(STATE_REGION)

ACCOUNT_TYPES = (["CHECKING", "SAVINGS", "MONEY_MARKET", "CD"], [55, 30, 10, 5])
ACCOUNT_STATUS = (["ACTIVE", "DORMANT", "CLOSED", "FROZEN"], [85, 8, 5, 2])
TXN_TYPES = (["DEBIT", "CREDIT", "TRANSFER", "FEE"], [55, 30, 10, 5])
TXN_CHANNELS = (["MOBILE", "ONLINE", "ATM", "BRANCH"], [40, 25, 20, 15])
TXN_STATUS = (["POSTED", "PENDING", "FAILED", "REVERSED"], [90, 5, 4, 1])

defects = Counter()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def pick(options_weights):
    options, weights = options_weights
    return random.choices(options, weights=weights, k=1)[0]


def random_datetime(start, end):
    """Whole-second timestamp between start and end."""
    return start + timedelta(seconds=random.randint(0, int((end - start).total_seconds())))


def money(value):
    return Decimal(str(round(value, 2)))


def pad(text):
    """Add stray leading/trailing spaces."""
    if not text:
        return text
    return " " * random.randint(1, 3) + text + " " * random.randint(0, 3)


def format_txn_date(ts):
    """Legacy system: dates arrive as text in several formats."""
    r = random.random()
    if r < 0.80:
        return ts.strftime("%Y-%m-%d %H:%M:%S")   # ISO (the "good" format)
    if r < 0.90:
        defects["txn_date_us_format"] += 1
        return ts.strftime("%m/%d/%Y %H:%M")      # 12/05/2026 10:30
    if r < 0.95:
        defects["txn_date_compact"] += 1
        return ts.strftime("%Y%m%d")              # 20261205
    if r < 0.98:
        defects["txn_date_mon_name"] += 1
        return ts.strftime("%d-%b-%Y")            # 05-Dec-2026
    if r < 0.99:
        defects["txn_date_null"] += 1
        return None
    defects["txn_date_garbage"] += 1
    return random.choice(["N/A", "00/00/0000", "TBD", ""])


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------
def build_branches(fake):
    rows = []
    for branch_id in range(1, N_BRANCHES + 1):
        state = random.choice(STATES)
        city = fake.city()
        opened = fake.date_between(date(2000, 1, 1), date(2018, 12, 31))
        created = datetime.combine(opened, time(9, 0, 0))
        rows.append([branch_id, f"{city} Branch", city, state, STATE_REGION[state],
                     opened, created, created])
    return rows


def build_customers(fake):
    n_dupes = int(N_CUSTOMERS * CUST_DUPLICATE_RATE)
    n_unique = N_CUSTOMERS - n_dupes
    rows = []

    # Real people
    for customer_id in range(1, n_unique + 1):
        first, last = fake.first_name(), fake.last_name()
        email = f"{first}.{last}{random.randint(1, 999)}@{fake.free_email_domain()}".lower()
        created = random_datetime(CUSTOMER_START, CUSTOMER_END)
        rows.append([customer_id, first, last, email, fake.numerify("(###) ###-####"),
                     fake.city(), random.choice(STATES), created, created])

    # Duplicate people: same person re-registered later under a new customer_id
    for customer_id in range(n_unique + 1, N_CUSTOMERS + 1):
        src = random.choice(rows[:n_unique])
        dup = list(src)
        dup[0] = customer_id
        variant = random.random()
        if variant < 0.4:
            dup[3] = src[3].upper()            # same email, different case
        elif variant < 0.7:
            dup[1] = pad(src[1])               # same name, stray spaces
        dup[7] = dup[8] = src[7] + timedelta(days=random.randint(1, 700))
        rows.append(dup)
        defects["customer_duplicate"] += 1

    # Damage applied across all rows
    for row in rows:
        if random.random() < CUST_MISSING_EMAIL_RATE:
            row[3] = random.choice([None, ""])
            defects["customer_missing_email"] += 1
        if random.random() < CUST_WHITESPACE_RATE:
            row[1], row[2] = pad(row[1]), pad(row[2])
            defects["customer_whitespace"] += 1
        if random.random() < CUST_NULL_RATE:
            row[random.choice([2, 5, 6])] = None   # last_name, city or state
            defects["customer_unexpected_null"] += 1

    return rows, n_unique


def build_accounts(customers, n_unique):
    created_by_customer = {row[0]: row[7] for row in customers}
    rows = []
    for account_id in range(1, N_ACCOUNTS + 1):
        # Every real person gets at least one account; the rest are spread randomly
        customer_id = account_id if account_id <= n_unique else random.randint(1, N_CUSTOMERS)
        status = pick(ACCOUNT_STATUS)
        balance = money(0) if status == "CLOSED" else money(min(random.lognormvariate(8, 1.3), 2_500_000))

        cust_created = created_by_customer[customer_id].date()
        span = max((ACCOUNT_OPEN_END - cust_created).days, 0)
        opened = cust_created + timedelta(days=random.randint(0, span))
        created = datetime.combine(opened, time(random.randint(8, 17), random.randint(0, 59)))

        if random.random() < ACCT_NULL_OPENED_RATE:
            opened = None
            defects["account_null_opened_date"] += 1

        rows.append([account_id, customer_id, random.randint(1, N_BRANCHES), pick(ACCOUNT_TYPES),
                     balance, status, opened, created, created])
    return rows


def build_transactions():
    all_accounts = range(1, N_ACCOUNTS + 1)
    hot_accounts = random.sample(all_accounts, int(N_ACCOUNTS * HOT_ACCOUNT_SHARE))
    rows = []
    for transaction_id in range(1, N_TRANSACTIONS + 1):
        if random.random() < TXN_ORPHAN_RATE:
            account_id = random.randint(N_ACCOUNTS + 1, N_ACCOUNTS + 500)   # doesn't exist
            defects["txn_orphan_account"] += 1
        elif random.random() < HOT_TRAFFIC_SHARE:
            account_id = random.choice(hot_accounts)
        else:
            account_id = random.choice(all_accounts)

        ts = random_datetime(TXN_START, TXN_END)
        txn_type = pick(TXN_TYPES)
        amount = money(random.uniform(1, 50)) if txn_type == "FEE" else money(random.lognormvariate(4, 1.1) + 1)

        r = random.random()
        if r < TXN_INVALID_AMOUNT_RATE:
            amount = random.choice([Decimal("0.00"), -amount, Decimal("9999999.99")])
            defects["txn_invalid_amount"] += 1
        elif r < TXN_INVALID_AMOUNT_RATE + TXN_NULL_AMOUNT_RATE:
            amount = None
            defects["txn_null_amount"] += 1

        if random.random() < TXN_MESSY_TYPE_RATE:
            txn_type = pad(txn_type.lower())    # " debit "
            defects["txn_messy_type"] += 1

        channel = pick(TXN_CHANNELS)
        status = pick(TXN_STATUS)
        if random.random() < TXN_NULL_FIELD_RATE:
            if random.random() < 0.5:
                channel = None
            else:
                status = None
            defects["txn_unexpected_null"] += 1

        rows.append([transaction_id, account_id, format_txn_date(ts), amount,
                     txn_type, channel, status, ts, ts])
    return rows


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------
INT = (pyodbc.SQL_INTEGER, 0, 0)
BIGINT = (pyodbc.SQL_BIGINT, 0, 0)
DATE = (pyodbc.SQL_TYPE_DATE, 10, 0)
TS = (pyodbc.SQL_TYPE_TIMESTAMP, 23, 3)
DEC = (pyodbc.SQL_DECIMAL, 18, 2)


def wstr(n):
    return (pyodbc.SQL_WVARCHAR, n, 0)


def vstr(n):
    return (pyodbc.SQL_VARCHAR, n, 0)


TABLES = {
    "Branches": (
        "branch_id, branch_name, city, state, region, opened_date, created_at, last_modified",
        [INT, wstr(100), wstr(100), vstr(2), vstr(20), DATE, TS, TS],
    ),
    "Customers": (
        "customer_id, first_name, last_name, email, phone, city, state, created_at, last_modified",
        [INT, wstr(50), wstr(50), wstr(255), vstr(20), wstr(100), vstr(2), TS, TS],
    ),
    "Accounts": (
        "account_id, customer_id, branch_id, account_type, balance, status, opened_date, created_at, last_modified",
        [INT, INT, INT, vstr(20), DEC, vstr(20), DATE, TS, TS],
    ),
    "Transactions": (
        "transaction_id, account_id, transaction_date, amount, transaction_type, channel, status, created_at, last_modified",
        [BIGINT, INT, vstr(30), DEC, vstr(20), vstr(20), vstr(20), TS, TS],
    ),
}


def load(conn, table, rows):
    columns, input_sizes = TABLES[table]
    placeholders = ", ".join("?" * len(input_sizes))
    sql = f"INSERT INTO dbo.{table} ({columns}) VALUES ({placeholders})"

    cur = conn.cursor()
    cur.fast_executemany = True           # send rows in bulk instead of one round trip each
    for start in range(0, len(rows), BATCH_SIZE):
        cur.setinputsizes(input_sizes)    # fixed types, so a NULL in row 1 can't confuse pyodbc
        cur.executemany(sql, rows[start:start + BATCH_SIZE])
        print(f"  {table}: {min(start + BATCH_SIZE, len(rows)):,} / {len(rows):,}")
    conn.commit()


def empty_tables(conn):
    cur = conn.cursor()
    cur.execute("TRUNCATE TABLE dbo.Transactions")   # no FKs point at these two,
    cur.execute("TRUNCATE TABLE dbo.Accounts")       # so TRUNCATE is allowed
    cur.execute("DELETE FROM dbo.Customers")         # referenced by Accounts FK -> DELETE
    cur.execute("DELETE FROM dbo.Branches")
    conn.commit()


def main():
    random.seed(SEED)
    Faker.seed(SEED)
    fake = Faker("en_US")

    print("Building data...")
    branches = build_branches(fake)
    customers, n_unique = build_customers(fake)
    accounts = build_accounts(customers, n_unique)
    transactions = build_transactions()

    print("Loading SQL Server...")
    conn = pyodbc.connect(CONN_STR)
    try:
        empty_tables(conn)
        load(conn, "Branches", branches)
        load(conn, "Customers", customers)
        load(conn, "Accounts", accounts)
        load(conn, "Transactions", transactions)

        print("\nRow counts in SQL Server:")
        for table in TABLES:
            count = conn.execute(f"SELECT COUNT(*) FROM dbo.{table}").fetchone()[0]
            print(f"  {table:<13} {count:>8,}")
    finally:
        conn.close()

    print("\nDefects injected (Silver must handle these):")
    for name, count in sorted(defects.items()):
        print(f"  {name:<28} {count:>6,}")


if __name__ == "__main__":
    main()
