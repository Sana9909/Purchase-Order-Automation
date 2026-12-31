"""faster pages and checks with many old orders

Counts each booked order's accuracy once, instead of on every visit to the Admin page, and adds the indexes
that the load test showed to be missing.
"""
import sqlalchemy as sa
from alembic import op
revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('purchase_orders', sa.Column('fields_total', sa.Integer()))
    op.add_column('purchase_orders', sa.Column('fields_right', sa.Integer()))
    # The same counting as workflow.score.
    op.execute("""
        WITH f AS (
          SELECT v.po_id, v.line_no, v.name, max(v.value) FILTER (WHERE v.source = 'ai') AS ai, max(v.value) FILTER (WHERE v.current) AS final
          FROM field_values v JOIN purchase_orders p ON p.id = v.po_id AND p.state = 'booked'
          WHERE v.name IN ('po_number','ship_to','currency','total','sku','quantity','unit','price','delivery_date')
          GROUP BY v.po_id, v.line_no, v.name)
        UPDATE purchase_orders p SET fields_total = c.total, fields_right = c.good
        FROM (SELECT po_id, count(*) AS total, count(*) FILTER (WHERE ai = final) AS good FROM f
              WHERE ai IS NOT NULL OR final IS NOT NULL GROUP BY po_id) c
        WHERE c.po_id = p.id""")
    op.execute("UPDATE purchase_orders SET fields_total = 0, fields_right = 0 WHERE state = 'booked' AND fields_total IS NULL")
    op.create_index('ix_emails_received_at', 'emails', ['received_at'])
    op.create_index('ix_sap_calls_created_at', 'sap_calls', ['created_at'])
    op.create_index('ix_review_tasks_open', 'review_tasks', ['opened_at'], postgresql_where=sa.text('closed_at IS NULL'))
    op.create_index('ix_po_line_items_history', 'po_line_items', ['sku', 'po_id'], postgresql_include=['quantity', 'price'])
    op.drop_index('ix_po_line_items_sku', 'po_line_items')  # the index above does its work


def downgrade():
    op.create_index('ix_po_line_items_sku', 'po_line_items', ['sku'])
    op.drop_index('ix_po_line_items_history', 'po_line_items')
    op.drop_index('ix_review_tasks_open', 'review_tasks')
    op.drop_index('ix_sap_calls_created_at', 'sap_calls')
    op.drop_index('ix_emails_received_at', 'emails')
    op.drop_column('purchase_orders', 'fields_right')
    op.drop_column('purchase_orders', 'fields_total')
