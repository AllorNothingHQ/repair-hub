"""Stores the totals on the invoice, and freezes every existing invoice at the amounts shown before this change.

Until now an invoice was computed from the current tax rate, tax-exempt flag and lines each time it was shown.
"""
from decimal import ROUND_HALF_UP, Decimal

from django.db import migrations, models


def cents(amount):
    return Decimal(amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def freeze(apps, schema_editor):
    settings_obj = apps.get_model("shop", "ShopSettings").objects.filter(pk=1).first()
    shop_rate = settings_obj.tax_rate_percent if settings_obj else Decimal("0.00")

    invoices = (
        apps.get_model("shop", "Invoice")
        .objects.filter(total__isnull=True)
        .select_related("work_order__customer")
        .prefetch_related("work_order__labor_lines", "work_order__part_lines", "payments")
    )
    for invoice in invoices:
        order = invoice.work_order
        labor = sum((line.hours * line.rate for line in order.labor_lines.all()), Decimal("0"))
        parts = sum((line.quantity * line.unit_price for line in order.part_lines.all()), Decimal("0"))
        invoice.tax_exempt = order.customer.tax_exempt
        invoice.tax_rate_percent = Decimal("0.00") if invoice.tax_exempt else shop_rate
        tax = (labor + parts) * invoice.tax_rate_percent / Decimal("100")
        # Each amount is rounded by itself, as the page did it. The total comes from the exact sum, so it can
        # differ by one cent from the rounded parts, but it is the total that was shown.
        invoice.labor_total = cents(labor)
        invoice.parts_total = cents(parts)
        invoice.tax_total = cents(tax)
        invoice.total = cents(labor + parts + tax)

        # A fraction of a cent kept some fully paid invoices from being marked paid. They have no payment form
        # any more, so this is the only place that can still mark them.
        payments = list(invoice.payments.all())
        if not invoice.paid and payments and sum(p.amount for p in payments) >= invoice.total:
            invoice.paid = True
            invoice.paid_date = max(p.paid_date for p in payments)
        invoice.save()


class Migration(migrations.Migration):

    dependencies = [
        ("shop", "0004_shopsettings_calendar_feed_token"),
    ]

    operations = [
        migrations.AddField(
            model_name="invoice",
            name="labor_total",
            field=models.DecimalField(decimal_places=2, editable=False, max_digits=12, null=True),
        ),
        migrations.AddField(
            model_name="invoice",
            name="parts_total",
            field=models.DecimalField(decimal_places=2, editable=False, max_digits=12, null=True),
        ),
        migrations.AddField(
            model_name="invoice",
            name="tax_exempt",
            field=models.BooleanField(editable=False, null=True),
        ),
        migrations.AddField(
            model_name="invoice",
            name="tax_rate_percent",
            field=models.DecimalField(decimal_places=2, editable=False, max_digits=5, null=True),
        ),
        migrations.AddField(
            model_name="invoice",
            name="tax_total",
            field=models.DecimalField(decimal_places=2, editable=False, max_digits=12, null=True),
        ),
        migrations.AddField(
            model_name="invoice",
            name="total",
            field=models.DecimalField(decimal_places=2, editable=False, max_digits=12, null=True),
        ),
        migrations.RunPython(freeze, migrations.RunPython.noop),
    ]
