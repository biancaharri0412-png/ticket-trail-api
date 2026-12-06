"""Tests for the tickets app.

Covers models and database rules, ticket CRUD, who can see and change what,
assigning, the status workflow, comments and internal notes, history,
attachments, search and filters, and categories.
"""
import shutil
import tempfile
from datetime import timedelta

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.authtoken.models import Token
from rest_framework.test import APITestCase

from accounts.models import User

from .models import Attachment, Category, Comment, Ticket, TicketHistory

PASSWORD = "Str0ng-Passw0rd#2026"
Status = Ticket.Status
Role = User.Role

# Uploaded test files go into a temporary folder, never into the real media folder.
TEMP_MEDIA = tempfile.mkdtemp(prefix="tickettrail-test-media-")


def tearDownModule():
    shutil.rmtree(TEMP_MEDIA, ignore_errors=True)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------
class TicketAPITestCase(APITestCase):
    """Creates one user per role, two categories, and a few helper methods."""

    def setUp(self):
        cache.clear()  # reset the login and register throttle counters
        self.category = Category.objects.create(name="Hardware")
        self.other_category = Category.objects.create(name="Software")
        self.requester = self.make_user("requester@example.com", Role.REQUESTER)
        self.other_requester = self.make_user("requester2@example.com", Role.REQUESTER)
        self.agent = self.make_user("agent@example.com", Role.AGENT)
        self.other_agent = self.make_user("agent2@example.com", Role.AGENT)
        self.manager = self.make_user("manager@example.com", Role.MANAGER)
        self.admin = self.make_user("admin@example.com", Role.ADMIN)

    def make_user(self, email, role, **extra):
        return User.objects.create_user(
            email=email,
            password=PASSWORD,
            full_name=email.split("@")[0].title(),
            role=role,
            **extra,
        )

    def login_as(self, user):
        token, _ = Token.objects.get_or_create(user=user)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")

    def make_ticket(self, **fields):
        data = {
            "title": "Printer is broken",
            "description": "Paper keeps jamming",
            "requester": self.requester,
            "category": self.category,
        }
        data.update(fields)
        return Ticket.objects.create(**data)

    def ids(self, response):
        """The ticket ids in a paged list response."""
        return {item["id"] for item in response.data["results"]}

    def post_status(self, ticket, new_status):
        return self.client.post(
            reverse("ticket-change-status", args=[ticket.pk]),
            {"status": new_status},
            format="json",
        )

    def post_assign(self, ticket, assignee):
        return self.client.post(
            reverse("ticket-assign", args=[ticket.pk]),
            {"assignee": assignee.pk},
            format="json",
        )


# ---------------------------------------------------------------------------
# Models and database rules
# ---------------------------------------------------------------------------
class TicketModelTests(TestCase):
    def setUp(self):
        self.category = Category.objects.create(name="Hardware")
        self.user = User.objects.create_user(
            email="user@example.com", password=PASSWORD, full_name="User"
        )

    def make_ticket(self, **fields):
        data = {
            "title": "Printer is broken",
            "description": "Paper keeps jamming",
            "requester": self.user,
            "category": self.category,
        }
        data.update(fields)
        return Ticket.objects.create(**data)

    def test_new_ticket_defaults(self):
        ticket = self.make_ticket()
        self.assertEqual(ticket.status, Status.OPEN)
        self.assertEqual(ticket.priority, Ticket.Priority.MEDIUM)
        self.assertFalse(ticket.is_deleted)
        self.assertIsNone(ticket.assignee)
        self.assertIsNone(ticket.resolved_at)

    def test_string_form_shows_id_and_title(self):
        ticket = self.make_ticket(title="VPN is down")
        self.assertEqual(str(ticket), f"#{ticket.pk} VPN is down")

    def test_workflow_allows_only_the_documented_moves(self):
        expected = {
            Status.OPEN: {Status.IN_PROGRESS, Status.CLOSED},
            Status.IN_PROGRESS: {Status.WAITING, Status.RESOLVED},
            Status.WAITING: {Status.IN_PROGRESS, Status.CLOSED},
            Status.RESOLVED: {Status.CLOSED, Status.OPEN},
            Status.CLOSED: set(),
        }
        for current, allowed in expected.items():
            ticket = Ticket(status=current)
            for target in Status:
                with self.subTest(move=f"{current.value} -> {target.value}"):
                    self.assertEqual(ticket.can_transition_to(target), target in allowed)

    def test_database_refuses_a_resolved_time_before_the_created_time(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.make_ticket(resolved_at=timezone.now() - timedelta(days=1))

    def test_a_category_with_tickets_cannot_be_deleted(self):
        self.make_ticket()
        with self.assertRaises(ProtectedError):
            self.category.delete()

    def test_a_user_with_tickets_cannot_be_deleted(self):
        self.make_ticket()
        with self.assertRaises(ProtectedError):
            self.user.delete()

    def test_a_ticket_with_history_cannot_be_deleted(self):
        ticket = self.make_ticket()
        TicketHistory.objects.create(
            ticket=ticket, changed_by=self.user, field="status",
            old_value="open", new_value="in_progress",
        )
        with self.assertRaises(ProtectedError):
            ticket.delete()


# ---------------------------------------------------------------------------
# Creating tickets
# ---------------------------------------------------------------------------
class TicketCreateTests(TicketAPITestCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("ticket-list")

    def payload(self, **changes):
        data = {
            "title": "Cannot log in",
            "description": "My password is rejected",
            "category": self.category.pk,
            "priority": "high",
        }
        data.update(changes)
        return data

    def test_create_ticket_sets_requester_and_open_status(self):
        self.login_as(self.requester)
        response = self.client.post(self.url, self.payload(), format="json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["requester"], self.requester.pk)
        self.assertEqual(response.data["status"], "open")
        self.assertEqual(response.data["priority"], "high")
        self.assertIsNone(response.data["assignee"])

    def test_priority_defaults_to_medium(self):
        self.login_as(self.requester)
        data = self.payload()
        del data["priority"]
        response = self.client.post(self.url, data, format="json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["priority"], "medium")

    def test_every_role_can_create_a_ticket(self):
        for user in (self.requester, self.agent, self.manager, self.admin):
            with self.subTest(role=user.role):
                self.login_as(user)
                response = self.client.post(self.url, self.payload(), format="json")
                self.assertEqual(response.status_code, 201)
                self.assertEqual(response.data["requester"], user.pk)

    def test_requester_status_and_assignee_cannot_be_chosen_by_the_client(self):
        self.login_as(self.requester)
        response = self.client.post(
            self.url,
            self.payload(
                requester=self.other_requester.pk,
                status="closed",
                assignee=self.agent.pk,
            ),
            format="json",
        )
        self.assertEqual(response.status_code, 201)
        ticket = Ticket.objects.get(pk=response.data["id"])
        self.assertEqual(ticket.requester, self.requester)
        self.assertEqual(ticket.status, Status.OPEN)
        self.assertIsNone(ticket.assignee)

    def test_missing_fields_are_rejected(self):
        self.login_as(self.requester)
        response = self.client.post(self.url, {}, format="json")
        self.assertEqual(response.status_code, 400)
        for field in ("title", "description", "category"):
            self.assertIn(field, response.data)

    def test_invalid_priority_is_rejected(self):
        self.login_as(self.requester)
        response = self.client.post(self.url, self.payload(priority="whenever"), format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("priority", response.data)

    def test_unknown_category_is_rejected(self):
        self.login_as(self.requester)
        response = self.client.post(self.url, self.payload(category=9999), format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("category", response.data)

    def test_anonymous_visitors_cannot_create_tickets(self):
        response = self.client.post(self.url, self.payload(), format="json")
        self.assertEqual(response.status_code, 401)


# ---------------------------------------------------------------------------
# Who can see which tickets
# ---------------------------------------------------------------------------
class TicketVisibilityTests(TicketAPITestCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("ticket-list")

    def test_anonymous_visitors_cannot_list_tickets(self):
        self.assertEqual(self.client.get(self.url).status_code, 401)

    def test_requester_sees_only_their_own_tickets(self):
        mine = self.make_ticket()
        self.make_ticket(requester=self.other_requester)
        self.login_as(self.requester)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.ids(response), {mine.pk})

    def test_requester_gets_404_for_someone_elses_ticket(self):
        theirs = self.make_ticket(requester=self.other_requester)
        self.login_as(self.requester)
        response = self.client.get(reverse("ticket-detail", args=[theirs.pk]))
        self.assertEqual(response.status_code, 404)

    def test_requester_can_open_their_own_ticket(self):
        mine = self.make_ticket()
        self.login_as(self.requester)
        response = self.client.get(reverse("ticket-detail", args=[mine.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["id"], mine.pk)

    def test_agent_sees_assigned_unassigned_and_self_raised_tickets_only(self):
        assigned_to_me = self.make_ticket(assignee=self.agent)
        unassigned = self.make_ticket()
        raised_by_me = self.make_ticket(requester=self.agent, assignee=self.other_agent)
        assigned_to_other = self.make_ticket(assignee=self.other_agent)
        self.login_as(self.agent)
        response = self.client.get(self.url)
        self.assertEqual(
            self.ids(response), {assigned_to_me.pk, unassigned.pk, raised_by_me.pk}
        )
        self.assertNotIn(assigned_to_other.pk, self.ids(response))

    def test_agent_gets_404_for_a_ticket_assigned_to_another_agent(self):
        theirs = self.make_ticket(assignee=self.other_agent)
        self.login_as(self.agent)
        response = self.client.get(reverse("ticket-detail", args=[theirs.pk]))
        self.assertEqual(response.status_code, 404)

    def test_manager_and_admin_see_every_ticket(self):
        tickets = {
            self.make_ticket().pk,
            self.make_ticket(requester=self.other_requester).pk,
            self.make_ticket(assignee=self.agent).pk,
        }
        for user in (self.manager, self.admin):
            with self.subTest(role=user.role):
                self.login_as(user)
                self.assertEqual(self.ids(self.client.get(self.url)), tickets)

    def test_removed_tickets_are_hidden_from_everyone(self):
        hidden = self.make_ticket(is_deleted=True, assignee=self.agent)
        for user in (self.requester, self.agent, self.manager, self.admin):
            with self.subTest(role=user.role):
                self.login_as(user)
                self.assertNotIn(hidden.pk, self.ids(self.client.get(self.url)))
                response = self.client.get(reverse("ticket-detail", args=[hidden.pk]))
                self.assertEqual(response.status_code, 404)


# ---------------------------------------------------------------------------
# Editing and removing tickets
# ---------------------------------------------------------------------------
class TicketEditTests(TicketAPITestCase):
    def url(self, ticket):
        return reverse("ticket-detail", args=[ticket.pk])

    def test_requester_can_edit_their_own_open_ticket(self):
        ticket = self.make_ticket()
        self.login_as(self.requester)
        response = self.client.patch(self.url(ticket), {"title": "New title"}, format="json")
        self.assertEqual(response.status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.title, "New title")

    def test_requester_cannot_edit_once_the_ticket_is_in_progress(self):
        ticket = self.make_ticket(status=Status.IN_PROGRESS)
        self.login_as(self.requester)
        response = self.client.patch(self.url(ticket), {"title": "Too late"}, format="json")
        self.assertEqual(response.status_code, 403)
        ticket.refresh_from_db()
        self.assertEqual(ticket.title, "Printer is broken")

    def test_requester_cannot_edit_someone_elses_ticket(self):
        ticket = self.make_ticket(requester=self.other_requester)
        self.login_as(self.requester)
        response = self.client.patch(self.url(ticket), {"title": "Hijacked"}, format="json")
        self.assertEqual(response.status_code, 404)

    def test_agent_cannot_edit_ticket_details(self):
        ticket = self.make_ticket(assignee=self.agent)
        self.login_as(self.agent)
        response = self.client.patch(self.url(ticket), {"title": "Changed"}, format="json")
        self.assertEqual(response.status_code, 403)

    def test_manager_and_admin_can_edit_any_ticket(self):
        ticket = self.make_ticket(status=Status.IN_PROGRESS)
        for user in (self.manager, self.admin):
            with self.subTest(role=user.role):
                self.login_as(user)
                response = self.client.patch(
                    self.url(ticket), {"title": f"By {user.role}"}, format="json"
                )
                self.assertEqual(response.status_code, 200)

    def test_status_assignee_and_requester_cannot_be_changed_by_editing(self):
        ticket = self.make_ticket()
        self.login_as(self.manager)
        response = self.client.patch(
            self.url(ticket),
            {
                "status": "closed",
                "assignee": self.agent.pk,
                "requester": self.other_requester.pk,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, Status.OPEN)
        self.assertIsNone(ticket.assignee)
        self.assertEqual(ticket.requester, self.requester)

    def test_changing_the_priority_is_recorded_in_the_history(self):
        ticket = self.make_ticket()
        self.login_as(self.manager)
        self.client.patch(self.url(ticket), {"priority": "urgent"}, format="json")
        entry = TicketHistory.objects.get(ticket=ticket, field="priority")
        self.assertEqual(entry.old_value, "medium")
        self.assertEqual(entry.new_value, "urgent")
        self.assertEqual(entry.changed_by, self.manager)

    def test_an_edit_that_changes_nothing_adds_no_history(self):
        ticket = self.make_ticket()
        self.login_as(self.manager)
        self.client.patch(self.url(ticket), {"description": "Only the text"}, format="json")
        self.assertEqual(TicketHistory.objects.filter(ticket=ticket).count(), 0)


class TicketDeleteTests(TicketAPITestCase):
    def url(self, ticket):
        return reverse("ticket-detail", args=[ticket.pk])

    def test_only_administrators_can_remove_tickets(self):
        ticket = self.make_ticket(assignee=self.agent)
        for user in (self.requester, self.agent, self.manager):
            with self.subTest(role=user.role):
                self.login_as(user)
                self.assertEqual(self.client.delete(self.url(ticket)).status_code, 403)
        ticket.refresh_from_db()
        self.assertFalse(ticket.is_deleted)

    def test_admin_removal_hides_the_ticket_but_keeps_it(self):
        ticket = self.make_ticket()
        self.login_as(self.admin)
        response = self.client.delete(self.url(ticket))
        self.assertEqual(response.status_code, 204)
        self.assertTrue(Ticket.objects.get(pk=ticket.pk).is_deleted)
        self.assertEqual(self.client.get(self.url(ticket)).status_code, 404)
        self.assertNotIn(ticket.pk, self.ids(self.client.get(reverse("ticket-list"))))

    def test_removal_is_recorded_in_the_history(self):
        ticket = self.make_ticket()
        self.login_as(self.admin)
        self.client.delete(self.url(ticket))
        entry = TicketHistory.objects.get(ticket=ticket, field="deleted")
        self.assertEqual(entry.new_value, "yes")
        self.assertEqual(entry.changed_by, self.admin)

    def test_a_removed_ticket_cannot_be_removed_again(self):
        ticket = self.make_ticket(is_deleted=True)
        self.login_as(self.admin)
        self.assertEqual(self.client.delete(self.url(ticket)).status_code, 404)


# ---------------------------------------------------------------------------
# Assigning tickets
# ---------------------------------------------------------------------------
class TicketAssignTests(TicketAPITestCase):
    def test_manager_can_assign_a_ticket_to_an_agent(self):
        ticket = self.make_ticket()
        self.login_as(self.manager)
        response = self.post_assign(ticket, self.agent)
        self.assertEqual(response.status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.assignee, self.agent)

    def test_admin_can_assign_a_ticket(self):
        ticket = self.make_ticket()
        self.login_as(self.admin)
        self.assertEqual(self.post_assign(ticket, self.agent).status_code, 200)

    def test_manager_can_assign_a_ticket_to_a_manager(self):
        ticket = self.make_ticket()
        self.login_as(self.manager)
        self.assertEqual(self.post_assign(ticket, self.manager).status_code, 200)

    def test_assigning_is_recorded_in_the_history(self):
        ticket = self.make_ticket()
        self.login_as(self.manager)
        self.post_assign(ticket, self.agent)
        entry = TicketHistory.objects.get(ticket=ticket, field="assignee")
        self.assertEqual(entry.old_value, "Unassigned")
        self.assertEqual(entry.new_value, self.agent.full_name)
        self.assertEqual(entry.changed_by, self.manager)

    def test_agent_can_pick_up_an_unassigned_ticket_for_themselves(self):
        ticket = self.make_ticket()
        self.login_as(self.agent)
        response = self.post_assign(ticket, self.agent)
        self.assertEqual(response.status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.assignee, self.agent)

    def test_agent_cannot_assign_a_ticket_to_another_agent(self):
        ticket = self.make_ticket()
        self.login_as(self.agent)
        response = self.post_assign(ticket, self.other_agent)
        self.assertEqual(response.status_code, 403)
        ticket.refresh_from_db()
        self.assertIsNone(ticket.assignee)

    def test_agent_cannot_take_a_ticket_that_is_already_assigned(self):
        ticket = self.make_ticket(assignee=self.agent)
        self.login_as(self.agent)
        self.assertEqual(self.post_assign(ticket, self.agent).status_code, 403)

    def test_requester_cannot_assign_tickets(self):
        ticket = self.make_ticket()
        self.login_as(self.requester)
        self.assertEqual(self.post_assign(ticket, self.agent).status_code, 403)

    def test_a_requester_cannot_be_the_assignee(self):
        ticket = self.make_ticket()
        self.login_as(self.manager)
        response = self.post_assign(ticket, self.other_requester)
        self.assertEqual(response.status_code, 400)
        self.assertIn("assignee", response.data)

    def test_an_inactive_agent_cannot_be_the_assignee(self):
        inactive = self.make_user("gone@example.com", Role.AGENT, is_active=False)
        ticket = self.make_ticket()
        self.login_as(self.manager)
        self.assertEqual(self.post_assign(ticket, inactive).status_code, 400)

    def test_a_closed_ticket_cannot_be_assigned(self):
        ticket = self.make_ticket(status=Status.CLOSED)
        self.login_as(self.manager)
        self.assertEqual(self.post_assign(ticket, self.agent).status_code, 400)

    def test_assigning_a_ticket_the_user_cannot_see_gives_404(self):
        ticket = self.make_ticket(requester=self.other_requester)
        self.login_as(self.requester)
        self.assertEqual(self.post_assign(ticket, self.agent).status_code, 404)

    def test_assignee_is_required(self):
        ticket = self.make_ticket()
        self.login_as(self.manager)
        response = self.client.post(
            reverse("ticket-assign", args=[ticket.pk]), {}, format="json"
        )
        self.assertEqual(response.status_code, 400)


# ---------------------------------------------------------------------------
# The status workflow
# ---------------------------------------------------------------------------
class TicketStatusTests(TicketAPITestCase):
    def test_a_ticket_can_travel_from_open_to_closed_with_a_full_history(self):
        ticket = self.make_ticket(assignee=self.agent)

        self.login_as(self.agent)
        self.assertEqual(self.post_status(ticket, "in_progress").status_code, 200)
        self.assertEqual(self.post_status(ticket, "resolved").status_code, 200)
        ticket.refresh_from_db()
        self.assertIsNotNone(ticket.resolved_at)

        self.login_as(self.requester)
        self.assertEqual(self.post_status(ticket, "closed").status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, Status.CLOSED)

        moves = [
            (h.old_value, h.new_value)
            for h in TicketHistory.objects.filter(ticket=ticket, field="status").order_by("id")
        ]
        self.assertEqual(
            moves,
            [("open", "in_progress"), ("in_progress", "resolved"), ("resolved", "closed")],
        )

    def test_agent_cannot_skip_a_step_in_the_workflow(self):
        ticket = self.make_ticket(assignee=self.agent)
        self.login_as(self.agent)
        response = self.post_status(ticket, "resolved")  # Open -> Resolved is not allowed
        self.assertEqual(response.status_code, 400)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, Status.OPEN)

    def test_agent_can_put_a_ticket_on_hold_and_resume_it(self):
        ticket = self.make_ticket(assignee=self.agent, status=Status.IN_PROGRESS)
        self.login_as(self.agent)
        self.assertEqual(self.post_status(ticket, "waiting").status_code, 200)
        self.assertEqual(self.post_status(ticket, "in_progress").status_code, 200)

    def test_agent_cannot_close_a_ticket(self):
        ticket = self.make_ticket(assignee=self.agent, status=Status.RESOLVED)
        self.login_as(self.agent)
        self.assertEqual(self.post_status(ticket, "closed").status_code, 403)

    def test_agent_cannot_change_a_ticket_that_is_not_assigned_to_them(self):
        unassigned = self.make_ticket()
        self.login_as(self.agent)
        self.assertEqual(self.post_status(unassigned, "in_progress").status_code, 403)

    def test_agent_gets_404_for_a_ticket_assigned_to_another_agent(self):
        theirs = self.make_ticket(assignee=self.other_agent)
        self.login_as(self.agent)
        self.assertEqual(self.post_status(theirs, "in_progress").status_code, 404)

    def test_requester_cannot_resolve_a_ticket(self):
        ticket = self.make_ticket(status=Status.IN_PROGRESS)
        self.login_as(self.requester)
        self.assertEqual(self.post_status(ticket, "resolved").status_code, 403)

    def test_requester_can_close_their_own_open_ticket(self):
        ticket = self.make_ticket()
        self.login_as(self.requester)
        self.assertEqual(self.post_status(ticket, "closed").status_code, 200)

    def test_requester_can_reopen_a_resolved_ticket(self):
        # The resolved time must not be earlier than the created time, so set it slightly ahead.
        ticket = self.make_ticket(
            status=Status.RESOLVED, resolved_at=timezone.now() + timedelta(minutes=1)
        )
        self.login_as(self.requester)
        response = self.post_status(ticket, "open")
        self.assertEqual(response.status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, Status.OPEN)
        self.assertIsNone(ticket.resolved_at)

    def test_requester_cannot_change_someone_elses_ticket(self):
        ticket = self.make_ticket(requester=self.other_requester)
        self.login_as(self.requester)
        self.assertEqual(self.post_status(ticket, "closed").status_code, 404)

    def test_setting_the_same_status_is_rejected(self):
        ticket = self.make_ticket()
        self.login_as(self.manager)
        self.assertEqual(self.post_status(ticket, "open").status_code, 400)

    def test_an_unknown_status_is_rejected(self):
        ticket = self.make_ticket()
        self.login_as(self.manager)
        self.assertEqual(self.post_status(ticket, "finished").status_code, 400)

    def test_manager_must_follow_the_workflow(self):
        ticket = self.make_ticket(status=Status.CLOSED)
        self.login_as(self.manager)
        self.assertEqual(self.post_status(ticket, "open").status_code, 400)

    def test_manager_can_make_an_allowed_move(self):
        ticket = self.make_ticket()
        self.login_as(self.manager)
        self.assertEqual(self.post_status(ticket, "in_progress").status_code, 200)

    def test_admin_can_override_the_workflow(self):
        ticket = self.make_ticket(status=Status.CLOSED)
        self.login_as(self.admin)
        response = self.post_status(ticket, "open")
        self.assertEqual(response.status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, Status.OPEN)

    def test_resolved_time_is_saved_when_a_ticket_is_resolved(self):
        ticket = self.make_ticket(assignee=self.agent, status=Status.IN_PROGRESS)
        self.login_as(self.agent)
        self.post_status(ticket, "resolved")
        ticket.refresh_from_db()
        self.assertIsNotNone(ticket.resolved_at)
        self.assertGreaterEqual(ticket.resolved_at, ticket.created_at)

    def test_anonymous_visitors_cannot_change_status(self):
        ticket = self.make_ticket()
        self.assertEqual(self.post_status(ticket, "closed").status_code, 401)


# ---------------------------------------------------------------------------
# Comments and internal notes
# ---------------------------------------------------------------------------
class TicketCommentTests(TicketAPITestCase):
    def setUp(self):
        super().setUp()
        self.ticket = self.make_ticket(assignee=self.agent)
        self.url = reverse("ticket-comments", args=[self.ticket.pk])

    def post_comment(self, body="Looking into it", **extra):
        return self.client.post(self.url, {"body": body, **extra}, format="json")

    def test_requester_can_comment_on_their_own_ticket(self):
        self.login_as(self.requester)
        response = self.post_comment("It is still broken")
        self.assertEqual(response.status_code, 201)
        comment = Comment.objects.get(pk=response.data["id"])
        self.assertEqual(comment.author, self.requester)
        self.assertEqual(comment.ticket, self.ticket)
        self.assertFalse(comment.is_internal)

    def test_the_author_cannot_be_chosen_by_the_client(self):
        self.login_as(self.requester)
        response = self.post_comment("Hello", author=self.manager.pk)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Comment.objects.get(pk=response.data["id"]).author, self.requester)

    def test_requester_cannot_write_an_internal_note(self):
        self.login_as(self.requester)
        response = self.post_comment("Secret", is_internal=True)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Comment.objects.count(), 0)

    def test_staff_can_write_internal_notes(self):
        for user in (self.agent, self.manager, self.admin):
            with self.subTest(role=user.role):
                self.login_as(user)
                response = self.post_comment("Staff only", is_internal=True)
                self.assertEqual(response.status_code, 201)
                self.assertTrue(response.data["is_internal"])

    def test_requester_sees_public_comments_but_not_internal_notes(self):
        Comment.objects.create(ticket=self.ticket, author=self.agent, body="Public reply")
        Comment.objects.create(
            ticket=self.ticket, author=self.agent, body="Private note", is_internal=True
        )
        self.login_as(self.requester)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual([c["body"] for c in response.data], ["Public reply"])

    def test_staff_see_internal_notes(self):
        Comment.objects.create(ticket=self.ticket, author=self.agent, body="Public reply")
        Comment.objects.create(
            ticket=self.ticket, author=self.agent, body="Private note", is_internal=True
        )
        for user in (self.agent, self.manager, self.admin):
            with self.subTest(role=user.role):
                self.login_as(user)
                self.assertEqual(len(self.client.get(self.url).data), 2)

    def test_users_cannot_read_or_write_comments_on_tickets_they_cannot_see(self):
        self.login_as(self.other_requester)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.post_comment().status_code, 404)
        self.login_as(self.other_agent)
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_an_empty_comment_is_rejected(self):
        self.login_as(self.requester)
        response = self.client.post(self.url, {}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("body", response.data)

    def test_anonymous_visitors_cannot_see_comments(self):
        self.assertEqual(self.client.get(self.url).status_code, 401)


# ---------------------------------------------------------------------------
# History
# ---------------------------------------------------------------------------
class TicketHistoryTests(TicketAPITestCase):
    def setUp(self):
        super().setUp()
        self.ticket = self.make_ticket(assignee=self.agent)
        TicketHistory.objects.create(
            ticket=self.ticket, changed_by=self.manager, field="assignee",
            old_value="Unassigned", new_value=self.agent.full_name,
        )
        self.url = reverse("ticket-history", args=[self.ticket.pk])

    def test_requester_cannot_read_the_history(self):
        self.login_as(self.requester)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_staff_can_read_the_history(self):
        for user in (self.agent, self.manager, self.admin):
            with self.subTest(role=user.role):
                self.login_as(user)
                response = self.client.get(self.url)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(len(response.data), 1)
                self.assertEqual(response.data[0]["field"], "assignee")
                self.assertEqual(response.data[0]["changed_by_name"], self.manager.full_name)

    def test_agent_cannot_read_the_history_of_a_ticket_they_cannot_see(self):
        self.login_as(self.other_agent)
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_history_cannot_be_changed_through_the_api(self):
        self.login_as(self.admin)
        for method in (self.client.post, self.client.patch, self.client.delete):
            with self.subTest(method=method.__name__):
                self.assertEqual(method(self.url).status_code, 405)


# ---------------------------------------------------------------------------
# Attachments
# ---------------------------------------------------------------------------
@override_settings(MEDIA_ROOT=TEMP_MEDIA)
class TicketAttachmentTests(TicketAPITestCase):
    def setUp(self):
        super().setUp()
        self.ticket = self.make_ticket(assignee=self.agent)
        self.url = reverse("ticket-attachments", args=[self.ticket.pk])

    def upload(self, name="notes.txt", content=b"hello", content_type="text/plain", ticket=None):
        url = reverse("ticket-attachments", args=[(ticket or self.ticket).pk])
        uploaded = SimpleUploadedFile(name, content, content_type=content_type)
        return self.client.post(url, {"file": uploaded}, format="multipart")

    def download_url(self, attachment_id, ticket=None):
        return reverse(
            "ticket-download-attachment",
            kwargs={"pk": (ticket or self.ticket).pk, "attachment_id": attachment_id},
        )

    def test_requester_can_upload_an_allowed_file(self):
        self.login_as(self.requester)
        response = self.upload("screenshot.png", b"\x89PNG fake", "image/png")
        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data["filename"].startswith("screenshot"))
        self.assertEqual(response.data["uploaded_by"], self.requester.pk)
        self.assertEqual(Attachment.objects.filter(ticket=self.ticket).count(), 1)

    def test_every_allowed_file_type_is_accepted(self):
        self.login_as(self.requester)
        for extension in (".pdf", ".png", ".jpg", ".jpeg", ".txt", ".csv", ".docx", ".xlsx"):
            with self.subTest(extension=extension):
                response = self.upload(f"file{extension}", b"data")
                self.assertEqual(response.status_code, 201)

    def test_uploading_is_recorded_in_the_history(self):
        self.login_as(self.requester)
        self.upload("report.pdf", b"%PDF-1.4", "application/pdf")
        entry = TicketHistory.objects.get(ticket=self.ticket, field="attachment")
        self.assertTrue(entry.new_value.startswith("report"))
        self.assertEqual(entry.changed_by, self.requester)

    def test_a_disallowed_file_type_is_rejected(self):
        self.login_as(self.requester)
        response = self.upload("virus.exe", b"MZ", "application/octet-stream")
        self.assertEqual(response.status_code, 400)
        self.assertIn("file", response.data)
        self.assertEqual(Attachment.objects.count(), 0)

    def test_a_file_without_an_extension_is_rejected(self):
        self.login_as(self.requester)
        self.assertEqual(self.upload("README", b"text").status_code, 400)

    def test_a_file_over_five_megabytes_is_rejected(self):
        self.login_as(self.requester)
        too_big = b"x" * (5 * 1024 * 1024 + 1)
        response = self.upload("big.pdf", too_big, "application/pdf")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Attachment.objects.count(), 0)

    def test_a_file_of_exactly_five_megabytes_is_accepted(self):
        self.login_as(self.requester)
        exact = b"x" * (5 * 1024 * 1024)
        self.assertEqual(self.upload("exact.pdf", exact, "application/pdf").status_code, 201)

    def test_uploading_without_a_file_is_rejected(self):
        self.login_as(self.requester)
        response = self.client.post(self.url, {}, format="multipart")
        self.assertEqual(response.status_code, 400)
        self.assertIn("file", response.data)

    def test_files_cannot_be_added_to_a_closed_ticket(self):
        closed = self.make_ticket(status=Status.CLOSED)
        self.login_as(self.requester)
        self.assertEqual(self.upload(ticket=closed).status_code, 400)

    def test_users_cannot_list_or_upload_on_tickets_they_cannot_see(self):
        self.login_as(self.other_requester)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.upload().status_code, 404)

    def test_the_list_shows_file_names_and_download_links_but_not_raw_paths(self):
        self.login_as(self.requester)
        created = self.upload("notes.txt", b"hello")
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)
        item = response.data[0]
        self.assertNotIn("file", item)
        self.assertTrue(item["filename"].startswith("notes"))
        self.assertTrue(item["download_url"].endswith(self.download_url(created.data["id"])))

    def test_a_user_who_can_see_the_ticket_can_download_the_file(self):
        self.login_as(self.requester)
        created = self.upload("notes.txt", b"secret text")
        for user in (self.requester, self.agent, self.manager, self.admin):
            with self.subTest(role=user.role):
                self.login_as(user)
                response = self.client.get(self.download_url(created.data["id"]))
                self.assertEqual(response.status_code, 200)
                self.assertIn("attachment", response["Content-Disposition"])
                self.assertEqual(b"".join(response.streaming_content), b"secret text")
                response.close()

    def test_a_user_who_cannot_see_the_ticket_cannot_download_its_files(self):
        self.login_as(self.requester)
        created = self.upload()
        self.login_as(self.other_requester)
        self.assertEqual(self.client.get(self.download_url(created.data["id"])).status_code, 404)
        self.login_as(self.other_agent)
        self.assertEqual(self.client.get(self.download_url(created.data["id"])).status_code, 404)

    def test_anonymous_visitors_cannot_download_files(self):
        self.login_as(self.requester)
        created = self.upload()
        self.client.credentials()
        self.assertEqual(self.client.get(self.download_url(created.data["id"])).status_code, 401)

    def test_a_file_cannot_be_downloaded_through_a_different_ticket(self):
        other_ticket = self.make_ticket(title="Other ticket")
        self.login_as(self.requester)
        created = self.upload(ticket=other_ticket)
        response = self.client.get(self.download_url(created.data["id"], ticket=self.ticket))
        self.assertEqual(response.status_code, 404)

    def test_downloading_a_file_that_does_not_exist_gives_404(self):
        self.login_as(self.requester)
        self.assertEqual(self.client.get(self.download_url(9999)).status_code, 404)


# ---------------------------------------------------------------------------
# Search, filters, sorting, and pages
# ---------------------------------------------------------------------------
class TicketListFeatureTests(TicketAPITestCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("ticket-list")
        self.login_as(self.manager)

    def test_filter_by_status(self):
        open_ticket = self.make_ticket()
        self.make_ticket(status=Status.CLOSED)
        response = self.client.get(self.url, {"status": "open"})
        self.assertEqual(self.ids(response), {open_ticket.pk})

    def test_filter_by_priority(self):
        urgent = self.make_ticket(priority=Ticket.Priority.URGENT)
        self.make_ticket(priority=Ticket.Priority.LOW)
        response = self.client.get(self.url, {"priority": "urgent"})
        self.assertEqual(self.ids(response), {urgent.pk})

    def test_filter_by_category(self):
        software = self.make_ticket(category=self.other_category)
        self.make_ticket()
        response = self.client.get(self.url, {"category": self.other_category.pk})
        self.assertEqual(self.ids(response), {software.pk})

    def test_filter_by_assignee(self):
        mine = self.make_ticket(assignee=self.agent)
        self.make_ticket(assignee=self.other_agent)
        response = self.client.get(self.url, {"assignee": self.agent.pk})
        self.assertEqual(self.ids(response), {mine.pk})

    def test_filters_can_be_combined(self):
        match = self.make_ticket(priority=Ticket.Priority.HIGH, status=Status.IN_PROGRESS)
        self.make_ticket(priority=Ticket.Priority.HIGH)
        self.make_ticket(status=Status.IN_PROGRESS)
        response = self.client.get(self.url, {"priority": "high", "status": "in_progress"})
        self.assertEqual(self.ids(response), {match.pk})

    def test_search_looks_in_titles_and_descriptions(self):
        by_title = self.make_ticket(title="VPN is down", description="Cannot work")
        by_description = self.make_ticket(title="No internet", description="The wifi is gone")
        self.make_ticket(title="Printer", description="Paper jam")
        self.assertEqual(self.ids(self.client.get(self.url, {"search": "vpn"})), {by_title.pk})
        self.assertEqual(
            self.ids(self.client.get(self.url, {"search": "wifi"})), {by_description.pk}
        )

    def test_sorting_by_creation_time(self):
        first = self.make_ticket(title="First")
        second = self.make_ticket(title="Second")
        third = self.make_ticket(title="Third")
        oldest_first = self.client.get(self.url, {"ordering": "created_at"})
        self.assertEqual(
            [t["id"] for t in oldest_first.data["results"]],
            [first.pk, second.pk, third.pk],
        )
        newest_first = self.client.get(self.url, {"ordering": "-created_at"})
        self.assertEqual(
            [t["id"] for t in newest_first.data["results"]],
            [third.pk, second.pk, first.pk],
        )

    def test_sorting_by_a_field_that_is_not_allowed_is_ignored(self):
        first = self.make_ticket(title="A ticket")
        second = self.make_ticket(title="B ticket")
        response = self.client.get(self.url, {"ordering": "title"})
        # "title" is not a sortable field, so the default order (newest first) applies.
        self.assertEqual(
            [t["id"] for t in response.data["results"]], [second.pk, first.pk]
        )

    def test_newest_tickets_come_first_by_default(self):
        first = self.make_ticket(title="First")
        second = self.make_ticket(title="Second")
        response = self.client.get(self.url)
        self.assertEqual(
            [t["id"] for t in response.data["results"]], [second.pk, first.pk]
        )

    def test_lists_are_split_into_pages_of_twenty(self):
        for number in range(25):
            self.make_ticket(title=f"Ticket {number}")
        first_page = self.client.get(self.url)
        self.assertEqual(first_page.data["count"], 25)
        self.assertEqual(len(first_page.data["results"]), 20)
        self.assertIsNotNone(first_page.data["next"])
        second_page = self.client.get(self.url, {"page": 2})
        self.assertEqual(len(second_page.data["results"]), 5)
        self.assertIsNone(second_page.data["next"])

    def test_filters_never_reveal_tickets_the_user_cannot_see(self):
        self.make_ticket(requester=self.other_requester, priority=Ticket.Priority.URGENT)
        self.login_as(self.requester)
        response = self.client.get(self.url, {"priority": "urgent"})
        self.assertEqual(response.data["count"], 0)


# ---------------------------------------------------------------------------
# Categories
# ---------------------------------------------------------------------------
class CategoryTests(TicketAPITestCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("category-list")

    def detail(self, category):
        return reverse("category-detail", args=[category.pk])

    def names(self, response):
        return {c["name"] for c in response.data["results"]}

    def test_any_logged_in_user_can_read_categories(self):
        for user in (self.requester, self.agent, self.manager, self.admin):
            with self.subTest(role=user.role):
                self.login_as(user)
                response = self.client.get(self.url)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(self.names(response), {"Hardware", "Software"})

    def test_anonymous_visitors_cannot_read_categories(self):
        self.assertEqual(self.client.get(self.url).status_code, 401)

    def test_only_administrators_can_create_categories(self):
        for user in (self.requester, self.agent, self.manager):
            with self.subTest(role=user.role):
                self.login_as(user)
                response = self.client.post(self.url, {"name": "Network"}, format="json")
                self.assertEqual(response.status_code, 403)
        self.login_as(self.admin)
        response = self.client.post(self.url, {"name": "Network"}, format="json")
        self.assertEqual(response.status_code, 201)
        self.assertTrue(Category.objects.filter(name="Network").exists())

    def test_only_administrators_can_edit_categories(self):
        self.login_as(self.manager)
        response = self.client.patch(self.detail(self.category), {"name": "Changed"}, format="json")
        self.assertEqual(response.status_code, 403)
        self.login_as(self.admin)
        response = self.client.patch(self.detail(self.category), {"name": "Devices"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.category.refresh_from_db()
        self.assertEqual(self.category.name, "Devices")

    def test_duplicate_category_names_are_rejected(self):
        self.login_as(self.admin)
        response = self.client.post(self.url, {"name": "Hardware"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("name", response.data)

    def test_a_category_in_use_cannot_be_deleted(self):
        self.make_ticket()
        self.login_as(self.admin)
        response = self.client.delete(self.detail(self.category))
        self.assertEqual(response.status_code, 409)
        self.assertTrue(Category.objects.filter(pk=self.category.pk).exists())

    def test_an_unused_category_can_be_deleted_by_an_administrator(self):
        self.login_as(self.admin)
        response = self.client.delete(self.detail(self.other_category))
        self.assertEqual(response.status_code, 204)
        self.assertFalse(Category.objects.filter(pk=self.other_category.pk).exists())

    def test_non_administrators_cannot_delete_categories(self):
        self.login_as(self.manager)
        response = self.client.delete(self.detail(self.other_category))
        self.assertEqual(response.status_code, 403)