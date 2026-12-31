"""Totals are whole cents, so paying the amount shown always closes the invoice."""
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from .models import Customer, Estimate, EstimateLaborLine, Invoice, LaborLine, PartLine, WorkOrder
from .tests import make_staff, make_vehicle
from .tests_invoice_freeze import set_tax_rate


class RoundingTests(TestCase):
    def setUp(self):
        self.client.force_login(make_staff())
        self.customer = Customer.objects.create(name="Test Customer")
        self.vehicle = make_vehicle()
        self.wo = WorkOrder.objects.create(customer=self.customer, vehicle=self.vehicle, complaint="Brakes")

    def test_tax_is_rounded_half_up_to_cents(self):
        set_tax_rate("8.24")
        LaborLine.objects.create(work_order=self.wo, description="Labor", hours=1, rate=Decimal("10"))
        self.assertEqual(self.wo.tax_total, Decimal("0.82"))
        self.assertEqual(self.wo.grand_total, Decimal("10.82"))
        set_tax_rate("0.25")
        self.assertEqual(self.wo.tax_total, Decimal("0.03"))  # 0.025

    def test_line_totals_are_cents_so_the_lines_add_up(self):
        for _ in range(2):
            LaborLine.objects.create(work_order=self.wo, description="L", hours=Decimal("0.25"), rate=Decimal("90.02"))
        PartLine.objects.create(work_order=self.wo, description="P", quantity=Decimal("0.5"), unit_price=Decimal("0.05"))
        self.assertEqual([line.line_total for line in self.wo.labor_lines.all()], [Decimal("22.51")] * 2)  # 22.505
        self.assertEqual(self.wo.labor_total, Decimal("45.02"))
        self.assertEqual(self.wo.parts_total, Decimal("0.03"))
        self.assertEqual(self.wo.grand_total, Decimal("45.05"))

    def test_paying_the_amount_shown_marks_the_invoice_paid(self):
        set_tax_rate("8.24")
        LaborLine.objects.create(work_order=self.wo, description="Labor", hours=1, rate=Decimal("10"))
        self.client.post(reverse("shop:workorder_create_invoice", args=[self.wo.pk]))
        invoice = Invoice.objects.get()
        self.client.post(reverse("shop:invoice_add_payment", args=[invoice.pk]), {"amount": "10.82", "method": "cash"})
        invoice = Invoice.objects.get()
        self.assertEqual(invoice.balance_due, Decimal("0.00"))
        self.assertTrue(invoice.paid)

    def test_estimate_uses_the_same_rounding(self):
        set_tax_rate("8.24")
        estimate = Estimate.objects.create(customer=self.customer, vehicle=self.vehicle)
        EstimateLaborLine.objects.create(estimate=estimate, description="L", hours=Decimal("0.25"), rate=Decimal("90.02"))
        self.assertEqual(estimate.labor_total, Decimal("22.51"))
        self.assertEqual(estimate.tax_total, Decimal("1.85"))
        self.assertEqual(estimate.grand_total, Decimal("24.36"))
