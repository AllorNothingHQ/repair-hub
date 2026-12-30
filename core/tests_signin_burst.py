"""Tries that arrive together cannot all pass the sign-in limit (AoN Sign-In S-RATE-5), and a request that ends without an
answer about the password or code does not use up a try."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TransactionTestCase
from django.urls import reverse

from core import signin
from core.aon_signin import PendingFullError, StepBusyError, totp_code
from core.models import TwoFactorCredential
from core.tests_signin import PASSWORD, browser, sign_in, submit
from core.views import STEP_COOKIE

User = get_user_model()
N = 30
WRONG_CODE = "12345a"
NEW_PASSWORD = "another good horse battery"
CHANGE = "/admin/password_change/"


def slow(result):
    """Stands in for a check that takes a moment."""
    def check(*_args, **_kwargs):
        time.sleep(0.05)
        if isinstance(result, Exception):
            raise result
        return result
    return check


def together(send, browsers):
    """One request from every browser at the same moment. Returns the answers."""
    gate = threading.Barrier(len(browsers))

    def one(client):
        try:
            gate.wait(60)
            return send(client)
        finally:
            connection.close()

    with ThreadPoolExecutor(len(browsers)) as pool:
        return list(pool.map(one, browsers))


class Prepared:
    """A browser that has opened the page, so that only the post itself is sent in the burst."""

    def __init__(self, url, like=None):
        self.client, self.url = browser(), url
        self.client.raise_request_exception = False
        if like is not None:
            self.client.cookies.update(like.cookies)
        self.page = self.client.get(url)

    def post(self, data):
        token = str(self.page.context["csrf_token"])
        return self.client.post(self.url, {**data, "csrfmiddlewaretoken": token})


class BurstTests(TransactionTestCase):
    """The checks are replaced by slow ones where the test settings would make them too fast to overlap."""

    def setUp(self):
        self.user = User.objects.create_user("staff", password=PASSWORD, is_staff=True, is_superuser=True)

    def check_burst(self, answers, wrong_text):
        texts = [r.content.decode() for r in answers]
        wrong = sum(wrong_text in t for t in texts)
        refused = sum("Too many tries" in t for t in texts)
        self.assertLessEqual(wrong, 10, f"{wrong} of {len(answers)} tries were checked")
        self.assertEqual(wrong + refused, len(answers), sorted({r.status_code for r in answers}))

    def second_step(self):
        credential = TwoFactorCredential.objects.create(user=self.user)
        self.codes = credential.enable(totp_code(credential.secret, time.time() - 30))
        return credential

    def signed_in_browser(self):
        client = browser()
        client.force_login(self.user)
        return client

    def test_wrong_passwords(self):
        ready = [Prepared(reverse("login")) for _ in range(N)]
        with mock.patch("django.contrib.auth.forms.authenticate", slow(None)):
            answers = together(lambda c: c.post({"username": "staff", "password": "not the password"}), ready)
        self.check_burst(answers, "Invalid username or password.")
        self.assertEqual(sign_in(browser(), "staff").status_code, 429)  # then even the right one waits

    def test_wrong_setup_codes(self):
        User.objects.update(password="")
        ready = [Prepared(reverse("first_login")) for _ in range(N)]
        data = {"code": "AAAA-AAAA-AAAA-AAAA", "password": NEW_PASSWORD, "password2": NEW_PASSWORD}
        with mock.patch.object(signin.SETUP, "use", slow(False)):
            answers = together(lambda c: c.post(data), ready)
        self.check_burst(answers, "That setup code is not right.")

    def test_wrong_codes(self):
        self.second_step()
        ready = []
        for _ in range(N):
            like = browser()
            like.cookies[STEP_COOKIE] = signin.STEPS.begin(signin.step_owner(self.user))
            ready.append(Prepared(reverse("two_factor_verify"), like))
        with mock.patch.object(TwoFactorCredential, "use_code", slow(None)), \
                mock.patch.object(TwoFactorCredential, "count_failure"):
            answers = together(lambda c: c.post({"code": WRONG_CODE}), ready)
        wrong = sum("Invalid code." in r.content.decode() for r in answers)
        self.assertLessEqual(wrong, 10, f"{wrong} of {N} tries were checked")
        self.assertEqual(wrong + sum(r.status_code == 302 for r in answers), N)  # too many: back to the sign-in page

    def test_wrong_answers_to_turn_the_second_step_off(self):
        self.second_step()
        like = self.signed_in_browser()
        for data, check in (({"password": "not the password", "code": WRONG_CODE}, "check_password"),
                            ({"password": PASSWORD, "code": WRONG_CODE}, "use_code")):
            with self.subTest(check):
                signin.LIMITER.success(signin.limit_key("192.168.1.50", "staff"))
                ready = [Prepared(reverse("two_factor_backup_codes"), like) for _ in range(N)]
                on = User if check == "check_password" else TwoFactorCredential
                with mock.patch.object(on, check, slow(None)), mock.patch.object(TwoFactorCredential, "count_failure"):
                    answers = together(lambda c: c.post(data), ready)
                self.check_burst(answers, "not right")

    def test_wrong_current_passwords(self):
        like = self.signed_in_browser()
        ready = [Prepared(CHANGE, like) for _ in range(N)]
        data = {"old_password": "not the password", "new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD}
        with mock.patch.object(User, "check_password", slow(False)):
            answers = together(lambda c: c.post(data), ready)
        self.check_burst(answers, "Your old password was entered incorrectly")


class NoTryUsedUpTests(TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create_user("staff", password=PASSWORD, is_staff=True, is_superuser=True)

    second_step = BurstTests.second_step
    signed_in_browser = BurstTests.signed_in_browser

    def test_a_refused_or_a_right_change_of_the_password(self):
        client = self.signed_in_browser()
        for new, status in ((("short", "short"), 200), ((NEW_PASSWORD, PASSWORD), 200)):
            for _ in range(6):
                resp = submit(client, CHANGE, {"old_password": PASSWORD, "new_password1": new[0], "new_password2": new[1]})
                self.assertEqual(resp.status_code, status)
        resp = submit(client, CHANGE, {"old_password": PASSWORD, "new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD})
        self.assertRedirects(resp, "/admin/password_change/done/", fetch_redirect_response=False)
        self.assertTrue(User.objects.get().check_password(NEW_PASSWORD))

    def test_ten_wrong_current_passwords_block_the_change(self):
        client = self.signed_in_browser()
        wrong = {"old_password": "not the password", "new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD}
        for _ in range(10):
            self.assertContains(submit(client, CHANGE, wrong), "Your old password was entered incorrectly")
        resp = submit(client, CHANGE, {**wrong, "old_password": PASSWORD})
        self.assertContains(resp, "Too many tries", status_code=429)
        self.assertTrue(User.objects.get().check_password(PASSWORD))

    def test_a_refused_or_busy_first_login(self):
        User.objects.update(password="")
        data = {"code": "AAAA-AAAA-AAAA-AAAA", "password": NEW_PASSWORD, "password2": NEW_PASSWORD}
        for error, status in ((signin.ClaimError("too short"), 400), (signin.SetupBusyError("busy"), 409)):
            with mock.patch.object(signin.SETUP, "use", slow(error)):
                for _ in range(12):
                    self.assertEqual(submit(browser(), reverse("first_login"), data).status_code, status)

    def test_no_room_for_another_second_step(self):
        self.second_step()
        with mock.patch.object(signin.STEPS, "begin", slow(PendingFullError("full"))):
            for _ in range(12):
                self.assertEqual(sign_in(browser(), "staff").status_code, 429)
        self.assertFalse(TwoFactorCredential.objects.get().is_locked)
        self.assertRedirects(sign_in(browser(), "staff"), reverse("two_factor_verify"), fetch_redirect_response=False)

    def test_a_busy_code_check(self):
        self.second_step()
        client = browser()
        sign_in(client, "staff")
        with mock.patch.object(signin.STEPS, "check", slow(StepBusyError("busy"))):
            for _ in range(12):
                self.assertEqual(submit(client, reverse("two_factor_verify"), {"code": WRONG_CODE}).status_code, 409)
        submit(client, reverse("two_factor_verify"), {"code": self.codes[0]})
        self.assertIn("_auth_user_id", client.session)

    def test_a_fault_during_the_check(self):
        self.second_step()
        like = self.signed_in_browser()
        fault = slow(RuntimeError("storage fault"))
        step = browser()
        step.cookies[STEP_COOKIE] = signin.STEPS.begin(signin.step_owner(self.user))
        calls = (
            ("django.contrib.auth.forms.authenticate", reverse("login"), None, {"username": "staff", "password": PASSWORD}),
            ("core.models.TwoFactorCredential.use_code", reverse("two_factor_verify"), step, {"code": WRONG_CODE}),
            ("core.models.TwoFactorCredential.use_code", reverse("two_factor_backup_codes"), like,
             {"password": PASSWORD, "code": WRONG_CODE}),
            ("django.contrib.auth.models.User.check_password", CHANGE, like,
             {"old_password": PASSWORD, "new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD}),
        )
        for target, url, cookies, data in calls:
            with self.subTest(url), mock.patch(target, fault):
                for _ in range(12):
                    self.assertEqual(Prepared(url, cookies).post(data).status_code, 500)
        self.assertRedirects(sign_in(browser(), "staff"), reverse("two_factor_verify"), fetch_redirect_response=False)
