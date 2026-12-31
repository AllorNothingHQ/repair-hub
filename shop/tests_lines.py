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


class LineEditAndDeleteTests(LineTestCase):
    def setUp(self):
        super().setUp()
        self.labor = LaborLine.objects.create(work_order=self.wo, description="Diagg", hours=1, rate=90)
        self.post("workorder_add_part", self.wo.pk, inventory_part=self.part.pk, quantity="2")
        self.pads = self.wo.part_lines.get()  # 3 left in stock
        self.est_labor = EstimateLaborLine.objects.create(estimate=self.estimate, description="Diagg", hours=1, rate=90)
        self.est_part = EstimatePartLine.objects.create(estimate=self.estimate, description="Padz", quantity=1, unit_price=45)

    def test_edit_labor(self):
        page = self.client.get(reverse("shop:workorder_line_edit", args=[self.wo.pk, "labor", self.labor.pk]))
        self.assertContains(page, 'value="Diagg"')
        self.post("workorder_line_edit", self.wo.pk, "labor", self.labor.pk, description="Diag", hours="1.5", rate="100")
        self.labor.refresh_from_db()
        self.assertEqual((self.labor.description, self.labor.hours, self.labor.rate), ("Diag", Decimal("1.5"), 100))

    def test_edit_part_moves_only_the_difference_in_stock(self):
        args = (self.wo.pk, "part", self.pads.pk)
        self.post("workorder_line_edit", *args, description="Pads", quantity="4", unit_price="45")
        self.assertEqual(self.stock(), 1)
        self.post("workorder_line_edit", *args, description="Pads", quantity="1", unit_price="45")
        self.assertEqual(self.stock(), 4)
        self.post("workorder_line_edit", *args, description="Front pads", quantity="1", unit_price="50")
        self.assertEqual(self.stock(), 4)
        self.pads.refresh_from_db()
        self.assertEqual((self.pads.description, self.pads.inventory_part_id), ("Front pads", self.part.pk))

    def test_bad_edit_changes_nothing(self):
        for quantity in ("1.5", "abc"):
            resp = self.post(
                "workorder_line_edit", self.wo.pk, "part", self.pads.pk,
                description="Pads", quantity=quantity, unit_price="45",
            )
            self.assertContains(resp, "number")
            self.assertContains(resp, f'value="{quantity}"')
        self.pads.refresh_from_db()
        self.assertEqual((self.pads.quantity, self.stock()), (2, 3))

    def test_delete_part_returns_it_to_stock(self):
        self.post("workorder_line_delete", self.wo.pk, "part", self.pads.pk)
        self.assertEqual(self.wo.part_lines.count(), 0)
        self.assertEqual(self.stock(), 5)

    def test_old_line_with_a_fraction(self):
        """Before whole numbers were required, 1.5 took one part from stock, so one goes back."""
        old = PartLine.objects.create(
            work_order=self.wo, inventory_part=self.part, description="Padz", quantity=Decimal("1.5"), unit_price=45
        )
        self.post(
            "workorder_line_edit", self.wo.pk, "part", old.pk, description="Pads", quantity="1.50", unit_price="45"
        )
        old.refresh_from_db()
        self.assertEqual((old.description, self.stock()), ("Pads", 3))
        self.post("workorder_line_delete", self.wo.pk, "part", old.pk)
        self.assertEqual(self.stock(), 4)

    def test_delete_labor(self):
        self.post("workorder_line_delete", self.wo.pk, "labor", self.labor.pk)
        self.assertEqual(self.wo.labor_lines.count(), 0)

    def test_delete_needs_a_post(self):
        self.client.get(reverse("shop:workorder_line_delete", args=[self.wo.pk, "part", self.pads.pk]))
        self.client.get(reverse("shop:estimate_line_delete", args=[self.estimate.pk, "part", self.est_part.pk]))
        self.assertEqual((self.wo.part_lines.count(), self.estimate.part_lines.count()), (1, 1))

    def test_line_must_belong_to_the_work_order_in_the_address(self):
        other = WorkOrder.objects.create(customer=self.customer, vehicle=self.vehicle, complaint="Other")
        for name in ("workorder_line_edit", "workorder_line_delete"):
            self.assertEqual(self.post(name, other.pk, "part", self.pads.pk).status_code, 404)
            self.assertEqual(self.post(name, self.wo.pk, "nonsense", self.pads.pk).status_code, 404)

    def test_other_technicians_and_customers_are_refused(self):
        users = get_user_model().objects
        tech = users.create_user("tech", password="pw")
        Technician.objects.create(user=tech, name="Tech")
        for user in (tech, users.create_user("cust", password="pw")):
            self.client.force_login(user)
            for name in ("workorder_line_edit", "workorder_line_delete"):
                self.assertEqual(self.post(name, self.wo.pk, "part", self.pads.pk).status_code, 403)
            for name in ("estimate_line_edit", "estimate_line_delete"):
                self.assertEqual(self.post(name, self.estimate.pk, "part", self.est_part.pk).status_code, 403)

    def test_invoiced_lines_are_locked(self):
        self.post("workorder_create_invoice", self.wo.pk)
        data = {"description": "Late", "quantity": "1", "unit_price": "1"}
        self.assertContains(self.post("workorder_line_edit", self.wo.pk, "part", self.pads.pk, **data), "are locked")
        self.assertContains(self.post("workorder_line_delete", self.wo.pk, "part", self.pads.pk), "are locked")
        self.pads.refresh_from_db()
        self.assertEqual((self.pads.quantity, self.stock()), (2, 3))
        self.assertNotContains(self.client.get(self.wo.get_absolute_url()), "/edit/")

    def test_edit_and_delete_estimate_lines(self):
        self.post("estimate_line_edit", self.estimate.pk, "labor", self.est_labor.pk, description="Diag", hours="2", rate="90")
        self.est_labor.refresh_from_db()
        self.assertEqual((self.est_labor.description, self.est_labor.hours), ("Diag", 2))
        self.post("estimate_line_delete", self.estimate.pk, "part", self.est_part.pk)
        self.assertEqual(self.estimate.part_lines.count(), 0)
        self.assertEqual(self.stock(), 3)

    def test_estimate_the_customer_approved_is_locked(self):
        for status in ("approved", "converted"):
            Estimate.objects.filter(pk=self.estimate.pk).update(status=status)
            self.assertContains(self.post("estimate_line_delete", self.estimate.pk, "part", self.est_part.pk), "are locked")
            self.assertContains(
                self.post("estimate_line_edit", self.estimate.pk, "part", self.est_part.pk, description="x"), "are locked"
            )
            self.assertContains(self.post("estimate_add_labor", self.estimate.pk, description="Late", hours="1", rate="1"), "are locked")
            page = self.post("estimate_add_part", self.estimate.pk, description="Late", quantity="1", unit_price="1")
            self.assertContains(page, "are locked")
            self.assertNotContains(page, "Add Labor")
            self.assertNotContains(page, "Add Part")
        self.assertEqual(self.estimate.labor_lines.count(), 1)
        self.assertEqual(self.estimate.part_lines.get().description, "Padz")

    def test_pages_offer_edit_and_delete(self):
        for name, page, pk, line in (
            ("workorder", self.wo, self.wo.pk, self.pads),
            ("estimate", self.estimate, self.estimate.pk, self.est_part),
        ):
            html = self.client.get(page.get_absolute_url())
            for action in ("edit", "delete"):
                self.assertContains(html, reverse(f"shop:{name}_line_{action}", args=[pk, "part", line.pk]))
