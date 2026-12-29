"""views, school_today() and the invoice discount guard

Revision ID: 0002
Revises: 0001
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHOOL_TODAY = """
CREATE FUNCTION school_today() RETURNS date
LANGUAGE sql STABLE AS $$
    SELECT (now() AT TIME ZONE COALESCE(
        (SELECT timezone FROM school_settings WHERE id = 1), 'Asia/Kolkata'))::date
$$
"""

# net = SUM(lines) - discount ; paid = SUCCESS payments ; refunded = COMPLETED refunds
# outstanding = net - paid + refunded, never shown below 0 (balance keeps the raw value).
V_INVOICE_BALANCE = """
CREATE VIEW v_invoice_balance AS
SELECT
    i.id AS invoice_id,
    i.invoice_number,
    i.student_id,
    i.academic_year_id,
    i.fee_period,
    i.due_date,
    i.status,
    g.gross,
    i.discount_amount,
    g.gross - i.discount_amount AS net_amount,
    COALESCE(p.paid, 0) AS paid_amount,
    COALESCE(r.refunded, 0) AS refunded_amount,
    (g.gross - i.discount_amount) - COALESCE(p.paid, 0) + COALESCE(r.refunded, 0) AS balance,
    GREATEST((g.gross - i.discount_amount) - COALESCE(p.paid, 0) + COALESCE(r.refunded, 0), 0)
        AS outstanding,
    CASE
        WHEN i.status <> 'ISSUED' THEN NULL
        WHEN (g.gross - i.discount_amount) - COALESCE(p.paid, 0) + COALESCE(r.refunded, 0) <= 0
            THEN 'PAID'
        WHEN COALESCE(p.paid, 0) - COALESCE(r.refunded, 0) > 0 THEN 'PARTIALLY_PAID'
        ELSE 'UNPAID'
    END AS payment_status,
    (i.status = 'ISSUED'
        AND (g.gross - i.discount_amount) - COALESCE(p.paid, 0) + COALESCE(r.refunded, 0) > 0
        AND i.due_date < school_today()) AS is_overdue
FROM invoices i
CROSS JOIN LATERAL (
    SELECT COALESCE(SUM(l.amount), 0) AS gross FROM invoice_lines l WHERE l.invoice_id = i.id
) g
LEFT JOIN LATERAL (
    SELECT SUM(pm.amount) AS paid FROM payments pm
    WHERE pm.invoice_id = i.id AND pm.status = 'SUCCESS'
) p ON true
LEFT JOIN LATERAL (
    SELECT SUM(rf.amount) AS refunded
    FROM refunds rf JOIN payments pm2 ON pm2.id = rf.payment_id
    WHERE pm2.invoice_id = i.id AND rf.status = 'COMPLETED'
) r ON true
"""

# Pending fees = ISSUED invoices with outstanding > 0 (E4).
V_STUDENT_FEE_SUMMARY = """
CREATE VIEW v_student_fee_summary AS
SELECT
    s.id AS student_id,
    COUNT(b.invoice_id) AS issued_invoices,
    COALESCE(SUM(b.net_amount), 0) AS total_net,
    COALESCE(SUM(b.paid_amount), 0) AS total_paid,
    COALESCE(SUM(b.refunded_amount), 0) AS total_refunded,
    COALESCE(SUM(b.outstanding), 0) AS total_outstanding,
    COALESCE(SUM(b.outstanding) FILTER (WHERE b.is_overdue), 0) AS overdue_outstanding,
    COUNT(*) FILTER (WHERE b.outstanding > 0) AS pending_invoices
FROM students s
LEFT JOIN v_invoice_balance b ON b.student_id = s.id AND b.status = 'ISSUED'
GROUP BY s.id
"""

# CHECK (discount_amount <= gross) cannot see another table, so a deferred constraint trigger
# checks it at COMMIT (invoice and its lines may be written in any order in one transaction).
DISCOUNT_GUARD = """
CREATE FUNCTION check_invoice_discount() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    inv uuid;
    disc numeric;
    gross numeric;
BEGIN
    IF TG_TABLE_NAME = 'invoices' THEN
        inv := NEW.id;
    ELSIF TG_OP = 'DELETE' THEN
        inv := OLD.invoice_id;
    ELSE
        inv := NEW.invoice_id;
    END IF;
    SELECT i.discount_amount INTO disc FROM invoices i WHERE i.id = inv;
    IF FOUND THEN
        SELECT COALESCE(SUM(amount), 0) INTO gross FROM invoice_lines WHERE invoice_id = inv;
        IF disc > gross THEN
            RAISE EXCEPTION 'discount_amount % exceeds invoice gross %', disc, gross
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NULL;
END
$$
"""


def upgrade() -> None:
    op.execute(SCHOOL_TODAY)
    op.execute(V_INVOICE_BALANCE)
    op.execute(V_STUDENT_FEE_SUMMARY)
    op.execute(DISCOUNT_GUARD)
    op.execute(
        "CREATE CONSTRAINT TRIGGER trg_invoices_discount AFTER INSERT OR UPDATE ON invoices "
        "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_invoice_discount()"
    )
    op.execute(
        "CREATE CONSTRAINT TRIGGER trg_invoice_lines_discount "
        "AFTER INSERT OR UPDATE OR DELETE ON invoice_lines "
        "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_invoice_discount()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER trg_invoice_lines_discount ON invoice_lines")
    op.execute("DROP TRIGGER trg_invoices_discount ON invoices")
    op.execute("DROP FUNCTION check_invoice_discount()")
    op.execute("DROP VIEW v_student_fee_summary")
    op.execute("DROP VIEW v_invoice_balance")
    op.execute("DROP FUNCTION school_today()")
