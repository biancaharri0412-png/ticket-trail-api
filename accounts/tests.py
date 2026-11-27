from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from rest_framework.authtoken.models import Token
from rest_framework.test import APITestCase

from .models import User

STRONG_PASSWORD = "Str0ng-Passw0rd#2026"
NEW_PASSWORD = "An0ther-Str0ng#Pass26"


class AccountsTestCase(APITestCase):
    """Shared helpers for the accounts tests."""

    def setUp(self):
        cache.clear()  # reset the login and register throttle counters

    def make_user(self, email, role=User.Role.REQUESTER, **extra):
        return User.objects.create_user(
            email=email,
            password=STRONG_PASSWORD,
            full_name=extra.pop("full_name", "Test User"),
            role=role,
            **extra,
        )

    def login_as(self, user):
        token, _ = Token.objects.get_or_create(user=user)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")
        return token


class UserModelTests(TestCase):
    def test_create_user_requires_an_email(self):
        with self.assertRaises(ValueError):
            User.objects.create_user(email="", password="x", full_name="No Email")

    def test_create_user_hashes_the_password(self):
        user = User.objects.create_user(
            email="a@example.com", password=STRONG_PASSWORD, full_name="A"
        )
        self.assertNotEqual(user.password, STRONG_PASSWORD)
        self.assertTrue(user.check_password(STRONG_PASSWORD))

    def test_default_role_is_requester(self):
        user = User.objects.create_user(
            email="a@example.com", password=STRONG_PASSWORD, full_name="A"
        )
        self.assertEqual(user.role, User.Role.REQUESTER)

    def test_create_superuser_is_admin(self):
        user = User.objects.create_superuser(
            email="boss@example.com", password=STRONG_PASSWORD, full_name="Boss"
        )
        self.assertTrue(user.is_staff)
        self.assertTrue(user.is_superuser)
        self.assertEqual(user.role, User.Role.ADMIN)

    def test_email_domain_is_normalized(self):
        user = User.objects.create_user(
            email="Test@EXAMPLE.com", password=STRONG_PASSWORD, full_name="T"
        )
        self.assertEqual(user.email, "Test@example.com")


class RegistrationTests(AccountsTestCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("register")

    def payload(self, **changes):
        data = {
            "email": "new@example.com",
            "full_name": "New Person",
            "password": STRONG_PASSWORD,
        }
        data.update(changes)
        return data

    def test_register_creates_a_requester_and_returns_a_token(self):
        response = self.client.post(self.url, self.payload(), format="json")
        self.assertEqual(response.status_code, 201)
        user = User.objects.get(email="new@example.com")
        self.assertEqual(user.role, User.Role.REQUESTER)
        self.assertEqual(response.data["token"], user.auth_token.key)

    def test_role_cannot_be_chosen_at_registration(self):
        response = self.client.post(self.url, self.payload(role="admin"), format="json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(
            User.objects.get(email="new@example.com").role, User.Role.REQUESTER
        )

    def test_password_is_hashed_and_never_returned(self):
        response = self.client.post(self.url, self.payload(), format="json")
        user = User.objects.get(email="new@example.com")
        self.assertNotEqual(user.password, STRONG_PASSWORD)
        self.assertTrue(user.check_password(STRONG_PASSWORD))
        self.assertNotIn("password", response.data["user"])

    def test_weak_password_is_rejected(self):
        response = self.client.post(
            self.url, self.payload(password="12345678"), format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("password", response.data)
        self.assertFalse(User.objects.filter(email="new@example.com").exists())

    def test_duplicate_email_is_rejected(self):
        self.make_user("new@example.com")
        response = self.client.post(self.url, self.payload(), format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("email", response.data)

    def test_missing_fields_are_rejected(self):
        response = self.client.post(self.url, {}, format="json")
        self.assertEqual(response.status_code, 400)
        for field in ("email", "full_name", "password"):
            self.assertIn(field, response.data)


class LoginTests(AccountsTestCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("login")
        self.user = self.make_user("person@example.com", full_name="Person")

    def test_login_returns_a_token_and_the_profile(self):
        response = self.client.post(
            self.url,
            {"email": "person@example.com", "password": STRONG_PASSWORD},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["token"], Token.objects.get(user=self.user).key)
        self.assertEqual(response.data["user"]["email"], "person@example.com")

    def test_wrong_password_is_rejected(self):
        response = self.client.post(
            self.url,
            {"email": "person@example.com", "password": "wrong"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertNotIn("token", response.data)

    def test_unknown_email_gives_the_same_message_as_a_wrong_password(self):
        wrong_password = self.client.post(
            self.url,
            {"email": "person@example.com", "password": "wrong"},
            format="json",
        )
        unknown_email = self.client.post(
            self.url,
            {"email": "nobody@example.com", "password": "wrong"},
            format="json",
        )
        self.assertEqual(unknown_email.status_code, 400)
        self.assertEqual(wrong_password.data["detail"], unknown_email.data["detail"])

    def test_inactive_user_cannot_log_in(self):
        self.make_user("gone@example.com", is_active=False)
        response = self.client.post(
            self.url,
            {"email": "gone@example.com", "password": STRONG_PASSWORD},
            format="json",
        )
        self.assertEqual(response.status_code, 400)

    def test_login_is_throttled_after_ten_attempts(self):
        data = {"email": "person@example.com", "password": "wrong"}
        for _ in range(10):
            self.assertEqual(self.client.post(self.url, data, format="json").status_code, 400)
        self.assertEqual(self.client.post(self.url, data, format="json").status_code, 429)


class LogoutTests(AccountsTestCase):
    def test_logout_deletes_the_token(self):
        user = self.make_user("person@example.com")
        self.login_as(user)
        response = self.client.post(reverse("logout"))
        self.assertEqual(response.status_code, 204)
        self.assertFalse(Token.objects.filter(user=user).exists())

    def test_old_token_stops_working_after_logout(self):
        self.login_as(self.make_user("person@example.com"))
        self.client.post(reverse("logout"))
        self.assertEqual(self.client.get(reverse("me")).status_code, 401)

    def test_logout_requires_login(self):
        self.assertEqual(self.client.post(reverse("logout")).status_code, 401)


class ChangePasswordTests(AccountsTestCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("change-password")
        self.user = self.make_user("person@example.com")
        self.old_token = self.login_as(self.user)

    def test_change_password_works_and_replaces_the_token(self):
        response = self.client.post(
            self.url,
            {"old_password": STRONG_PASSWORD, "new_password": NEW_PASSWORD},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(response.data["token"], self.old_token.key)
        # The old token no longer works; the new one does.
        self.assertEqual(self.client.get(reverse("me")).status_code, 401)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {response.data['token']}")
        self.assertEqual(self.client.get(reverse("me")).status_code, 200)

    def test_new_password_works_and_old_password_does_not(self):
        self.client.post(
            self.url,
            {"old_password": STRONG_PASSWORD, "new_password": NEW_PASSWORD},
            format="json",
        )
        self.client.credentials()  # act as a logged-out visitor
        login = reverse("login")
        old = self.client.post(
            login, {"email": "person@example.com", "password": STRONG_PASSWORD}, format="json"
        )
        new = self.client.post(
            login, {"email": "person@example.com", "password": NEW_PASSWORD}, format="json"
        )
        self.assertEqual(old.status_code, 400)
        self.assertEqual(new.status_code, 200)

    def test_wrong_old_password_is_rejected(self):
        response = self.client.post(
            self.url,
            {"old_password": "not-my-password", "new_password": NEW_PASSWORD},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("old_password", response.data)

    def test_weak_new_password_is_rejected(self):
        response = self.client.post(
            self.url,
            {"old_password": STRONG_PASSWORD, "new_password": "12345678"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("new_password", response.data)

    def test_change_password_requires_login(self):
        self.client.credentials()
        response = self.client.post(
            self.url,
            {"old_password": STRONG_PASSWORD, "new_password": NEW_PASSWORD},
            format="json",
        )
        self.assertEqual(response.status_code, 401)


class ProfileTests(AccountsTestCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("me")
        self.user = self.make_user("person@example.com", full_name="Original Name")
        self.login_as(self.user)

    def test_profile_shows_the_logged_in_user(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["email"], "person@example.com")
        self.assertEqual(response.data["role"], "requester")

    def test_full_name_can_be_updated(self):
        response = self.client.patch(self.url, {"full_name": "New Name"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.full_name, "New Name")

    def test_role_and_email_cannot_be_changed_through_the_profile(self):
        self.client.patch(
            self.url, {"role": "admin", "email": "other@example.com"}, format="json"
        )
        self.user.refresh_from_db()
        self.assertEqual(self.user.role, User.Role.REQUESTER)
        self.assertEqual(self.user.email, "person@example.com")

    def test_profile_requires_login(self):
        self.client.credentials()
        self.assertEqual(self.client.get(self.url).status_code, 401)


class AdminUserManagementTests(AccountsTestCase):
    def setUp(self):
        super().setUp()
        self.admin = self.make_user("admin@example.com", role=User.Role.ADMIN)
        self.other = self.make_user("other@example.com", role=User.Role.AGENT)

    def test_only_administrators_can_list_users(self):
        expected = {
            User.Role.REQUESTER: 403,
            User.Role.AGENT: 403,
            User.Role.MANAGER: 403,
            User.Role.ADMIN: 200,
        }
        for role, status_code in expected.items():
            with self.subTest(role=role.value):
                user = self.make_user(f"{role.value}-check@example.com", role=role)
                self.login_as(user)
                response = self.client.get(reverse("user-list"))
                self.assertEqual(response.status_code, status_code)

    def test_anonymous_visitors_cannot_list_users(self):
        self.assertEqual(self.client.get(reverse("user-list")).status_code, 401)

    def test_requester_cannot_create_users(self):
        self.login_as(self.make_user("req@example.com"))
        response = self.client.post(
            reverse("user-list"),
            {"email": "x@example.com", "full_name": "X", "password": STRONG_PASSWORD},
            format="json",
        )
        self.assertEqual(response.status_code, 403)

    def test_requester_cannot_change_their_own_role(self):
        requester = self.make_user("req@example.com")
        self.login_as(requester)
        response = self.client.patch(
            reverse("user-detail", args=[requester.pk]), {"role": "admin"}, format="json"
        )
        self.assertEqual(response.status_code, 403)
        requester.refresh_from_db()
        self.assertEqual(requester.role, User.Role.REQUESTER)

    def test_admin_can_create_a_user_with_a_role(self):
        self.login_as(self.admin)
        response = self.client.post(
            reverse("user-list"),
            {
                "email": "newagent@example.com",
                "full_name": "New Agent",
                "role": "agent",
                "password": STRONG_PASSWORD,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(User.objects.get(email="newagent@example.com").role, User.Role.AGENT)

    def test_admin_must_give_a_password_when_creating_a_user(self):
        self.login_as(self.admin)
        response = self.client.post(
            reverse("user-list"),
            {"email": "nopass@example.com", "full_name": "No Pass", "role": "agent"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("password", response.data)

    def test_admin_can_change_another_users_role(self):
        self.login_as(self.admin)
        response = self.client.patch(
            reverse("user-detail", args=[self.other.pk]), {"role": "manager"}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.other.refresh_from_db()
        self.assertEqual(self.other.role, User.Role.MANAGER)

    def test_admin_cannot_remove_their_own_admin_role(self):
        self.login_as(self.admin)
        response = self.client.patch(
            reverse("user-detail", args=[self.admin.pk]), {"role": "agent"}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.role, User.Role.ADMIN)

    def test_admin_cannot_deactivate_themselves(self):
        self.login_as(self.admin)
        response = self.client.patch(
            reverse("user-detail", args=[self.admin.pk]), {"is_active": False}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_active)

    def test_deactivated_user_can_no_longer_log_in(self):
        self.login_as(self.admin)
        response = self.client.patch(
            reverse("user-detail", args=[self.other.pk]), {"is_active": False}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.client.credentials()
        login = self.client.post(
            reverse("login"),
            {"email": "other@example.com", "password": STRONG_PASSWORD},
            format="json",
        )
        self.assertEqual(login.status_code, 400)

    def test_admin_changing_a_password_ends_that_users_sessions(self):
        Token.objects.create(user=self.other)
        self.login_as(self.admin)
        response = self.client.patch(
            reverse("user-detail", args=[self.other.pk]),
            {"password": NEW_PASSWORD},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Token.objects.filter(user=self.other).exists())

    def test_users_cannot_be_deleted_through_the_api(self):
        self.login_as(self.admin)
        response = self.client.delete(reverse("user-detail", args=[self.other.pk]))
        self.assertEqual(response.status_code, 405)
        self.assertTrue(User.objects.filter(pk=self.other.pk).exists())