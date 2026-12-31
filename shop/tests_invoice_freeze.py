"""An issued invoice keeps its amounts: later changes to the tax rate, the customer or the lines must not move it."""
import datetime
import json
import tempfile
from decimal import Decimal
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from django.urls import reverse

from .models import Customer, Invoice, LaborLine, PartLine, ShopSettings, WorkOrder
from .tests import make_staff, make_vehicle


def set_tax_rate(rate):
    settings_obj = ShopSettings.get_solo()
    settings_obj.tax_rate_percent = Decimal(rate)
    settings_obj.save()


class InvoiceFreezeTests(TestCase):
    def setUp(self):
        self.staff = make_staff()
        self.client.force_login(self.staff)
        set_tax_rate("10.00")
        self.customer = Customer.objects.create(name="Test Customer")
        self.wo = WorkOrder.objects.create(customer=self.customer, vehicle=make_vehicle(), complaint="Brakes")
        self.labor = LaborLine.objects.create(work_order=self.wo, description="Labor", hours=1, rate=Decimal("100"))
        PartLine.objects.create(work_order=self.wo, description="Pads", quantity=2, unit_price=Decimal("25"))

    def issue(self):
        self.client.post(reverse("shop:workorder_create_invoice", args=[self.wo.pk]))
        return Invoice.objects.get(work_order=self.wo)

    def assertStill165(self, invoice):
        invoice = Invoice.objects.get(pk=invoice.pk)
        self.assertEqual(invoice.balance_due, Decimal("165.00"))
        self.assertEqual(invoice.work_order.labor_total, Decimal("100.00"))
        self.assertEqual(invoice.work_order.parts_total, Decimal("50.00"))
        self.assertEqual(invoice.work_order.tax_total, Decimal("15.00"))
        self.assertEqual(invoice.work_order.grand_total, Decimal("165.00"))

    def test_tax_rate_change_leaves_issued_invoice_alone(self):
        invoice = self.issue()
        set_tax_rate("20.00")
        self.assertStill165(invoice)

    def test_tax_exempt_toggle_leaves_issued_invoice_alone(self):
        invoice = self.issue()
        self.client.post(reverse("shop:customer_toggle_tax_exempt", args=[self.customer.pk]))
        self.assertStill165(invoice)
        self.assertNotContains(self.client.get(self.wo.get_absolute_url()), "(tax-exempt)")

    def test_line_change_behind_the_apps_back_leaves_issued_invoice_alone(self):
        invoice = self.issue()
        LaborLine.objects.filter(pk=self.labor.pk).update(rate=Decimal("999"))
        self.assertStill165(invoice)

    def test_every_page_shows_the_issued_total(self):
        invoice = self.issue()
        set_tax_rate("20.00")
        for url in (
            reverse("shop:invoice_detail", args=[invoice.pk]),
            self.wo.get_absolute_url(),
            self.wo.get_portal_url(),
            reverse("shop:workorder_list"),
        ):
            self.assertContains(self.client.get(url), "$165.00", msg_prefix=url)
        csv_text = self.client.get(reverse("shop:export_invoices_csv")).content.decode()
        self.assertIn("100.00,50.00,15.00,165.00,0.00,165.00", csv_text)
        reports = self.client.get(reverse("shop:reports"))
        self.assertEqual(reports.context["total_revenue"], Decimal("165.00"))
        self.assertEqual(reports.context["outstanding_balance"], Decimal("165.00"))

    def test_the_rate_used_is_stored(self):
        self.assertEqual(self.issue().tax_rate_percent, Decimal("10.00"))

    def test_exempt_invoice_stays_exempt(self):
        self.customer.tax_exempt = True
        self.customer.save()
        invoice = self.issue()
        self.customer.tax_exempt = False
        self.customer.save()
        self.assertEqual(Invoice.objects.get(pk=invoice.pk).balance_due, Decimal("150.00"))
        self.assertContains(self.client.get(self.wo.get_absolute_url()), "(tax-exempt)")

    def test_work_order_without_invoice_still_follows_the_rate(self):
        set_tax_rate("20.00")
        self.assertEqual(WorkOrder.objects.get(pk=self.wo.pk).grand_total, Decimal("180.00"))

    def test_lines_of_an_invoiced_work_order_are_locked(self):
        self.issue()
        for name, data in (
            ("workorder_add_labor", {"description": "Late", "hours": 1, "rate": 5}),
            ("workorder_add_part", {"description": "Late", "quantity": 1, "unit_price": 5}),
        ):
            resp = self.client.post(reverse(f"shop:{name}", args=[self.wo.pk]), data, follow=True)
            self.assertContains(resp, "lines are locked")
        self.assertEqual((self.wo.labor_lines.count(), self.wo.part_lines.count()), (1, 1))
        page = self.client.get(self.wo.get_absolute_url())
        self.assertNotContains(page, "Add Labor")
        self.assertNotContains(page, "Add Part")

    def test_admin_locks_the_lines_too(self):
        admin_user = get_user_model().objects.create_superuser("boss", password="pw")
        self.client.force_login(admin_user)
        url = reverse("admin:shop_workorder_change", args=[self.wo.pk])
        self.assertContains(self.client.get(url), 'name="labor_lines-0-rate"')
        self.issue()
        page = self.client.get(url)
        self.assertNotContains(page, 'name="labor_lines-0-rate"')
        self.assertNotContains(page, 'name="part_lines-0-unit_price"')

    def test_old_json_backup_does_not_turn_invoices_into_zero(self):
        """A backup from before this change has no stored totals; the app must not show $0.00 for it."""
        invoice = self.issue()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "old.json"
            call_command("dumpdata", "shop.invoice", output=str(path), verbosity=0)
            rows = json.loads(path.read_text())
            for row in rows:
                for field in ("labor_total", "parts_total", "tax_rate_percent", "tax_exempt", "tax_total", "total"):
                    row["fields"].pop(field, None)
            path.write_text(json.dumps(rows))
            Invoice.objects.all().delete()
            call_command("loaddata", str(path), verbosity=0)
        self.assertEqual(Invoice.objects.get(pk=invoice.pk).balance_due, Decimal("165.00"))


class FreezeMigrationTests(TransactionTestCase):
    """Runs the migration on a database in the old layout, filled with old data."""

    before = [("shop", "0004_shopsettings_calendar_feed_token")]
    after = [("shop", "0005_invoice_stored_totals")]

    def setUp(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        executor.migrate(self.before)
        self.old = executor.loader.project_state(self.before + [node for node in latest if node[0] != "shop"]).apps
        make = self.old.get_model("vehicles", "Make").objects.create(name="TestMake")
        model = self.old.get_model("vehicles", "VehicleModel").objects.create(make=make, name="TestModel")
        self.vehicle = self.old.get_model("vehicles", "Vehicle").objects.create(year=2018, make=make, model=model)

    def make(self, number, *, hours="1", rate="100", parts=(), exempt=False, paid=False, payments=()):
        get = self.old.get_model
        customer = get("shop", "Customer").objects.create(name=f"Customer {number}", tax_exempt=exempt)
        wo = get("shop", "WorkOrder").objects.create(customer=customer, vehicle_id=self.vehicle.pk, complaint="x")
        get("shop", "LaborLine").objects.create(work_order=wo, description="L", hours=Decimal(hours), rate=Decimal(rate))
        for quantity, price in parts:
            get("shop", "PartLine").objects.create(
                work_order=wo, description="P", quantity=Decimal(quantity), unit_price=Decimal(price)
            )
        invoice = get("shop", "Invoice").objects.create(work_order=wo, invoice_number=number, paid=paid)
        for amount, day in payments:
            payment = get("shop", "PaymentRecord").objects.create(invoice=invoice, amount=Decimal(amount))
            get("shop", "PaymentRecord").objects.filter(pk=payment.pk).update(paid_date=day)
        return invoice.pk

    def migrate(self, rate):
        if rate is not None:
            self.old.get_model("shop", "ShopSettings").objects.create(pk=1, tax_rate_percent=Decimal(rate))
        MigrationExecutor(connection).migrate(self.after)

    def amounts(self, pk):
        i = Invoice.objects.get(pk=pk)
        return tuple(str(v) for v in (i.labor_total, i.parts_total, i.tax_rate_percent, i.tax_total, i.total))

    def test_old_invoices_are_frozen_at_the_amounts_shown(self):
        day = datetime.date(2026, 3, 4)
        plain = self.make("T-1", parts=[("2", "25")])
        exempt = self.make("T-2", exempt=True)
        # 10.00 + 8.24% = 10.824, shown as 10.82; paid 10.82 but never marked paid
        stuck = self.make("T-3", rate="10", payments=[("5.00", datetime.date(2026, 3, 1)), ("5.82", day)])
        # 0.25 h x 90.01 = 22.5025, tax 1.854206: shown 22.50, 1.85 and total 24.36
        cents = self.make("T-4", hours="0.25", rate="90.01")
        partly = self.make("T-5", payments=[("60.00", day)])
        # marked paid, but the amount shown today is higher than what was paid
        moved = self.make("T-6", paid=True, payments=[("100.00", day)])
        no_invoice = self.old.get_model("shop", "WorkOrder").objects.create(
            customer=self.old.get_model("shop", "Customer").objects.create(name="Open"),
            vehicle_id=self.vehicle.pk,
            complaint="open",
        )
        self.migrate("8.24")

        expected = {
            plain: ("100.00", "50.00", "8.24", "12.36", "162.36"),
            exempt: ("100.00", "0.00", "0.00", "0.00", "100.00"),
            stuck: ("10.00", "0.00", "8.24", "0.82", "10.82"),
            cents: ("22.50", "0.00", "8.24", "1.85", "24.36"),
            partly: ("100.00", "0.00", "8.24", "8.24", "108.24"),
            moved: ("100.00", "0.00", "8.24", "8.24", "108.24"),
        }
        for pk, amounts in expected.items():
            self.assertEqual(self.amounts(pk), amounts)

        set_tax_rate("50.00")
        Customer.objects.update(tax_exempt=True)
        for pk, amounts in expected.items():
            self.assertEqual(self.amounts(pk), amounts)
            self.assertEqual(str(Invoice.objects.get(pk=pk).work_order.grand_total), amounts[-1])

        paid = {pk: (i.paid, i.paid_date) for pk, i in Invoice.objects.in_bulk().items()}
        self.assertEqual(paid[stuck], (True, day))
        self.assertEqual(paid[partly], (False, None))
        self.assertEqual(paid[moved], (True, None))
        self.assertEqual(paid[plain], (False, None))
        self.assertFalse(hasattr(WorkOrder.objects.get(pk=no_invoice.pk), "invoice"))
        self.assertTrue(Invoice.objects.get(pk=exempt).tax_exempt)
        self.assertFalse(Invoice.objects.get(pk=plain).tax_exempt)

    def test_without_a_settings_row_the_rate_is_zero(self):
        pk = self.make("T-1")
        self.migrate(None)
        self.assertEqual(self.amounts(pk), ("100.00", "0.00", "0.00", "0.00", "100.00"))
