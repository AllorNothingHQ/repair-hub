"""Labor and part lines on work orders and estimates: input checks, stock, edit and delete."""
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import (
    Customer,
    Estimate,
    EstimateLaborLine,
    EstimatePartLine,
    InventoryPart,
    LaborLine,
    PartLine,
    Technician,
    WorkOrder,
)
from .tests import make_staff, make_vehicle


class LineTestCase(TestCase):
    def setUp(self):
        self.client.force_login(make_staff())
        self.customer = Customer.objects.create(name="Test Customer")
        self.vehicle = make_vehicle()
        self.wo = WorkOrder.objects.create(customer=self.customer, vehicle=self.vehicle, complaint="Brakes")
        self.estimate = Estimate.objects.create(customer=self.customer, vehicle=self.vehicle)
        self.part = InventoryPart.objects.create(
            part_number="BP-100", description="Brake Pad Set", quantity_on_hand=5, default_price=45
        )

    def post(self, name, *args, **data):
        return self.client.post(reverse(f"shop:{name}", args=args), data, follow=True)

    def stock(self):
        return InventoryPart.objects.get(pk=self.part.pk).quantity_on_hand


class LineInputTests(LineTestCase):
    def test_text_in_a_number_field_gives_a_message_not_an_error_page(self):
        labor = {"description": "Diag", "hours": "1", "rate": "90"}
        part = {"description": "Pads", "quantity": "1", "unit_price": "45"}
        cases = [
            (name, pk, {**good, field: bad})
            for name, pk, good, fields in (
                ("workorder_add_labor", self.wo.pk, labor, ("hours", "rate")),
                ("workorder_add_part", self.wo.pk, part, ("quantity", "unit_price", "inventory_part")),
                ("estimate_add_labor", self.estimate.pk, labor, ("hours", "rate")),
                ("estimate_add_part", self.estimate.pk, part, ("quantity", "unit_price")),
            )
            for field in fields
            for bad in ("abc", "$45", "NaN", "99999999999")
        ]
        for name, pk, data in cases:
            with self.subTest(name=name, data=data):
                resp = self.post(name, pk, **data)
                self.assertEqual(resp.status_code, 200)
                self.assertContains(resp, "msg-error")
        for model in (LaborLine, PartLine, EstimateLaborLine, EstimatePartLine):
            self.assertEqual(model.objects.count(), 0)
        self.assertEqual(self.stock(), 5)

    def test_empty_number_fields_keep_their_defaults(self):
        self.post("workorder_add_labor", self.wo.pk, description="Diag", hours="", rate="")
        self.post("workorder_add_part", self.wo.pk, description="Pads", quantity="", unit_price="")
        self.post("estimate_add_part", self.estimate.pk, description="Pads", quantity="", unit_price="")
        labor, part = self.wo.labor_lines.get(), self.wo.part_lines.get()
        self.assertEqual((labor.hours, labor.rate), (0, 0))
        self.assertEqual((part.quantity, part.unit_price), (1, 0))
        self.assertEqual(self.estimate.part_lines.get().quantity, 1)

    def test_stocked_part_fills_in_what_was_left_empty(self):
        self.post("workorder_add_part", self.wo.pk, inventory_part=self.part.pk, quantity="1")
        self.post("workorder_add_part", self.wo.pk, inventory_part=self.part.pk, quantity="1", unit_price="0")
        first, free = self.wo.part_lines.order_by("pk")
        self.assertEqual((first.part_number, first.description, first.unit_price), ("BP-100", "Brake Pad Set", 45))
        self.assertEqual(free.unit_price, 0)

    def test_a_discount_line_is_still_possible(self):
        self.post("workorder_add_part", self.wo.pk, description="Coupon", quantity="1", unit_price="-10")
        self.assertEqual(self.wo.part_lines.get().unit_price, Decimal("-10"))


class StockTests(LineTestCase):
    def test_part_of_a_stocked_part_is_refused(self):
        for quantity in ("0.5", "1.5"):
            resp = self.post("workorder_add_part", self.wo.pk, inventory_part=self.part.pk, quantity=quantity)
            self.assertContains(resp, "whole number")
        self.assertEqual(self.wo.part_lines.count(), 0)
        self.assertEqual(self.stock(), 5)

    def test_whole_number_is_taken_from_stock(self):
        self.post("workorder_add_part", self.wo.pk, inventory_part=self.part.pk, quantity="2.00")
        self.assertEqual(self.stock(), 3)

    def test_part_typed_by_hand_can_have_a_fraction(self):
        self.post("workorder_add_part", self.wo.pk, description="Oil, quart", quantity="4.5", unit_price="8")
        self.assertEqual(self.wo.part_lines.get().quantity, Decimal("4.5"))
