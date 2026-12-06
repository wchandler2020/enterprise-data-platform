/* =====================================================================
   create_source_tables.sql
   Project : Enterprise Data Integration & Analytics Platform
   Purpose : Build the EnterpriseBanking source (OLTP) database.
   Target  : SQL Server 2019+ (local Developer Edition).
             Also runs on Azure SQL Database in Milestone 2 -- there, skip
             section 1 (CREATE DATABASE / USE) and connect to the DB directly.
   Re-runnable: YES. Drops and recreates the four tables (all rows are lost).
   ===================================================================== */


/* ---------------------------------------------------------------------
   1. Database
   --------------------------------------------------------------------- */
IF DB_ID(N'EnterpriseBanking') IS NULL
    CREATE DATABASE EnterpriseBanking;
GO

USE EnterpriseBanking;
GO


/* ---------------------------------------------------------------------
   2. Drop existing tables (children first, so FKs don't block the drop)
   --------------------------------------------------------------------- */
DROP TABLE IF EXISTS dbo.Transactions;
DROP TABLE IF EXISTS dbo.Accounts;
DROP TABLE IF EXISTS dbo.Customers;
DROP TABLE IF EXISTS dbo.Branches;
GO


/* ---------------------------------------------------------------------
   3. Tables

   Design notes
   - IDs are assigned by the data generator (no IDENTITY), so a seeded run
     always produces the same data. That makes test results repeatable.
   - Every table has last_modified. Milestone 5 uses it as the watermark
     for incremental extracts ("give me rows changed since last run").
   - Some constraints are INTENTIONALLY missing so the bad records we
     generate can actually land in the table:
       * Customers.email is nullable and not UNIQUE  -> missing emails, duplicate people
       * Transactions has NO foreign key to Accounts  -> orphaned transactions
       * Transactions.transaction_date is VARCHAR     -> mixed date formats
       * Transactions.amount has no CHECK             -> zero / negative / absurd amounts
     This mirrors a legacy system that never enforced these rules, which is
     exactly why the Silver layer has to.
   --------------------------------------------------------------------- */

CREATE TABLE dbo.Branches (
    branch_id      INT            NOT NULL,
    branch_name    NVARCHAR(100)  NOT NULL,
    city           NVARCHAR(100)  NULL,
    state          CHAR(2)        NULL,
    region         VARCHAR(20)    NULL,      -- NORTHEAST / SOUTHEAST / MIDWEST / SOUTHWEST / WEST
    opened_date    DATE           NULL,
    created_at     DATETIME2(3)   NOT NULL CONSTRAINT DF_Branches_created_at    DEFAULT SYSUTCDATETIME(),
    last_modified  DATETIME2(3)   NOT NULL CONSTRAINT DF_Branches_last_modified DEFAULT SYSUTCDATETIME(),
    CONSTRAINT PK_Branches PRIMARY KEY (branch_id)
);

CREATE TABLE dbo.Customers (
    customer_id    INT            NOT NULL,
    first_name     NVARCHAR(50)   NULL,      -- may contain leading/trailing spaces
    last_name      NVARCHAR(50)   NULL,
    email          NVARCHAR(255)  NULL,      -- may be NULL or blank
    phone          VARCHAR(20)    NULL,
    city           NVARCHAR(100)  NULL,
    state          CHAR(2)        NULL,
    created_at     DATETIME2(3)   NOT NULL CONSTRAINT DF_Customers_created_at    DEFAULT SYSUTCDATETIME(),
    last_modified  DATETIME2(3)   NOT NULL CONSTRAINT DF_Customers_last_modified DEFAULT SYSUTCDATETIME(),
    CONSTRAINT PK_Customers PRIMARY KEY (customer_id)
);

CREATE TABLE dbo.Accounts (
    account_id     INT            NOT NULL,
    customer_id    INT            NOT NULL,
    branch_id      INT            NOT NULL,
    account_type   VARCHAR(20)    NOT NULL,  -- CHECKING / SAVINGS / MONEY_MARKET / CD
    balance        DECIMAL(18,2)  NOT NULL,
    status         VARCHAR(20)    NOT NULL,  -- ACTIVE / DORMANT / CLOSED / FROZEN
    opened_date    DATE           NULL,
    created_at     DATETIME2(3)   NOT NULL CONSTRAINT DF_Accounts_created_at    DEFAULT SYSUTCDATETIME(),
    last_modified  DATETIME2(3)   NOT NULL CONSTRAINT DF_Accounts_last_modified DEFAULT SYSUTCDATETIME(),
    CONSTRAINT PK_Accounts PRIMARY KEY (account_id),
    CONSTRAINT FK_Accounts_Customers FOREIGN KEY (customer_id) REFERENCES dbo.Customers (customer_id),
    CONSTRAINT FK_Accounts_Branches  FOREIGN KEY (branch_id)   REFERENCES dbo.Branches  (branch_id)
);

CREATE TABLE dbo.Transactions (
    transaction_id    BIGINT         NOT NULL,
    account_id        INT            NOT NULL,  -- NO FK on purpose (see design notes)
    transaction_date  VARCHAR(30)    NULL,      -- text on purpose: mixed formats arrive here
    amount            DECIMAL(18,2)  NULL,
    transaction_type  VARCHAR(20)    NULL,      -- DEBIT / CREDIT / TRANSFER / FEE
    channel           VARCHAR(20)    NULL,      -- ATM / ONLINE / MOBILE / BRANCH
    status            VARCHAR(20)    NULL,      -- POSTED / PENDING / FAILED / REVERSED
    created_at        DATETIME2(3)   NOT NULL CONSTRAINT DF_Transactions_created_at    DEFAULT SYSUTCDATETIME(),
    last_modified     DATETIME2(3)   NOT NULL CONSTRAINT DF_Transactions_last_modified DEFAULT SYSUTCDATETIME(),
    CONSTRAINT PK_Transactions PRIMARY KEY (transaction_id)
);
GO


/* ---------------------------------------------------------------------
   4. Indexes
   - SQL Server does NOT index foreign-key columns automatically, so we
     add them for the joins we'll profile.
   - last_modified indexes let the incremental extract
     (WHERE last_modified > @watermark) seek instead of scanning the table.
   --------------------------------------------------------------------- */
CREATE INDEX IX_Accounts_customer_id      ON dbo.Accounts     (customer_id);
CREATE INDEX IX_Accounts_branch_id        ON dbo.Accounts     (branch_id);
CREATE INDEX IX_Transactions_account_id   ON dbo.Transactions (account_id);

CREATE INDEX IX_Branches_last_modified     ON dbo.Branches     (last_modified);
CREATE INDEX IX_Customers_last_modified    ON dbo.Customers    (last_modified);
CREATE INDEX IX_Accounts_last_modified     ON dbo.Accounts     (last_modified);
CREATE INDEX IX_Transactions_last_modified ON dbo.Transactions (last_modified);
GO


/* ---------------------------------------------------------------------
   5. Triggers: keep last_modified honest on UPDATE
   - A DEFAULT only fires on INSERT. Without these triggers, an UPDATE
     would leave last_modified unchanged and the incremental load in
     Milestone 5 would silently miss the change.
   - If the UPDATE sets last_modified itself (the generator does this to
     backdate history), the trigger respects that value.
   --------------------------------------------------------------------- */
CREATE OR ALTER TRIGGER dbo.TR_Branches_last_modified ON dbo.Branches AFTER UPDATE AS
BEGIN
    SET NOCOUNT ON;
    IF UPDATE(last_modified) RETURN;
    UPDATE t SET last_modified = SYSUTCDATETIME()
      FROM dbo.Branches AS t JOIN inserted AS i ON i.branch_id = t.branch_id;
END;
GO

CREATE OR ALTER TRIGGER dbo.TR_Customers_last_modified ON dbo.Customers AFTER UPDATE AS
BEGIN
    SET NOCOUNT ON;
    IF UPDATE(last_modified) RETURN;
    UPDATE t SET last_modified = SYSUTCDATETIME()
      FROM dbo.Customers AS t JOIN inserted AS i ON i.customer_id = t.customer_id;
END;
GO

CREATE OR ALTER TRIGGER dbo.TR_Accounts_last_modified ON dbo.Accounts AFTER UPDATE AS
BEGIN
    SET NOCOUNT ON;
    IF UPDATE(last_modified) RETURN;
    UPDATE t SET last_modified = SYSUTCDATETIME()
      FROM dbo.Accounts AS t JOIN inserted AS i ON i.account_id = t.account_id;
END;
GO

CREATE OR ALTER TRIGGER dbo.TR_Transactions_last_modified ON dbo.Transactions AFTER UPDATE AS
BEGIN
    SET NOCOUNT ON;
    IF UPDATE(last_modified) RETURN;
    UPDATE t SET last_modified = SYSUTCDATETIME()
      FROM dbo.Transactions AS t JOIN inserted AS i ON i.transaction_id = t.transaction_id;
END;
GO


/* ---------------------------------------------------------------------
   6. CHECKPOINT A -- structure
   Expected:
     table_name    column_count  fk_count  index_count  trigger_count
     Accounts      9             2         4            1
     Branches      8             0         2            1
     Customers     9             0         2            1
     Transactions  9             0         3            1
   --------------------------------------------------------------------- */
SELECT
    t.name AS table_name,
    (SELECT COUNT(*) FROM sys.columns      c  WHERE c.object_id         = t.object_id)                AS column_count,
    (SELECT COUNT(*) FROM sys.foreign_keys fk WHERE fk.parent_object_id = t.object_id)                AS fk_count,
    (SELECT COUNT(*) FROM sys.indexes      ix WHERE ix.object_id        = t.object_id AND ix.type > 0) AS index_count,
    (SELECT COUNT(*) FROM sys.triggers     tr WHERE tr.parent_id        = t.object_id)                AS trigger_count
FROM sys.tables AS t
WHERE t.schema_id = SCHEMA_ID(N'dbo')
ORDER BY t.name;
GO


/* ---------------------------------------------------------------------
   7. CHECKPOINT B -- the trigger actually works
   Inserts a test row with an old last_modified, updates it, checks that
   the trigger bumped the timestamp, then rolls everything back.
   Expected: trigger_check = PASS, and no test row left behind.
   --------------------------------------------------------------------- */
BEGIN TRAN;
    INSERT INTO dbo.Branches (branch_id, branch_name, state, region, last_modified)
    VALUES (-1, N'Trigger Test', 'IL', 'MIDWEST', '2000-01-01');

    UPDATE dbo.Branches SET branch_name = N'Trigger Test (updated)' WHERE branch_id = -1;

    SELECT branch_id, branch_name, last_modified,
           CASE WHEN last_modified > '2000-01-02' THEN 'PASS' ELSE 'FAIL' END AS trigger_check
      FROM dbo.Branches
     WHERE branch_id = -1;
ROLLBACK;
GO

SELECT @@VERSION AS sql_server_version;
GO
