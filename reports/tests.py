"""Tests for the reports app: who may see the summary and whether the numbers are right."""
from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from tickets.models import Ticket
from tickets.tests import TicketAPITestCase

Status = Ticket.Status
Priority = Ticket.Priority
Role = User.Role


class SummaryReportTests(TicketAPITestCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("report-summary")

    def get_report(self, user):
        self.login_as(user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        return response.data

    def resolved_ticket(self, hours, **fields):
        """A resolved ticket that took exactly this many hours to resolve."""
        ticket = self.make_ticket(status=Status.RESOLVED, **fields)
        created = timezone.now() - timedelta(days=2)
        Ticket.objects.filter(pk=ticket.pk).update(
            created_at=created, resolved_at=created + timedelta(hours=hours)
        )
        return ticket

    # ---- who may see the report ----------------------------------------
    def test_anonymous_visitors_cannot_see_the_report(self):
        self.assertEqual(self.client.get(self.url).status_code, 401)

    def test_requesters_cannot_see_the_report(self):
        self.login_as(self.requester)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_agents_managers_and_admins_can_see_the_report(self):
        for user in (self.agent, self.manager, self.admin):
            with self.subTest(role=user.role):
                self.login_as(user)
                self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_the_report_is_read_only(self):
        self.login_as(self.manager)
        for method in (self.client.post, self.client.patch, self.client.delete):
            with self.subTest(method=method.__name__):
                self.assertEqual(method(self.url).status_code, 405)

    # ---- totals for managers and administrators -------------------------
    def test_manager_sees_totals_for_all_tickets(self):
        self.make_ticket()
        self.make_ticket(
            status=Status.IN_PROGRESS,
            priority=Priority.HIGH,
            assignee=self.agent,
            category=self.other_category,
        )
        self.make_ticket(status=Status.CLOSED)
        data = self.get_report(self.manager)
        self.assertEqual(data["scope"], "all tickets")
        self.assertEqual(data["total"], 3)
        self.assertEqual(
            data["by_status"],
            {"open": 1, "in_progress": 1, "waiting": 0, "resolved": 0, "closed": 1},
        )
        self.assertEqual(
            data["by_priority"], {"low": 0, "medium": 2, "high": 1, "urgent": 0}
        )
        self.assertEqual(data["by_category"], {"Hardware": 2, "Software": 1})

    def test_admin_sees_the_same_scope_as_a_manager(self):
        self.make_ticket()
        self.make_ticket(assignee=self.agent)
        data = self.get_report(self.admin)
        self.assertEqual(data["scope"], "all tickets")
        self.assertEqual(data["total"], 2)

    def test_removed_tickets_are_not_counted(self):
        self.make_ticket()
        self.make_ticket(is_deleted=True)
        self.assertEqual(self.get_report(self.manager)["total"], 1)

    def test_an_empty_system_gives_zeros_and_no_average(self):
        data = self.get_report(self.manager)
        self.assertEqual(data["total"], 0)
        self.assertEqual(sum(data["by_status"].values()), 0)
        self.assertEqual(sum(data["by_priority"].values()), 0)
        self.assertIsNone(data["average_resolution_hours"])
        self.assertEqual(data["unassigned_open"], 0)

    # ---- average resolution time ----------------------------------------
    def test_average_resolution_time_is_in_hours(self):
        self.resolved_ticket(2)
        self.resolved_ticket(4)
        self.make_ticket()  # an unresolved ticket must not affect the average
        self.assertEqual(self.get_report(self.manager)["average_resolution_hours"], 3.0)

    # ---- unassigned and workload (managers and administrators) -----------
    def test_unassigned_open_counts_only_open_tickets_nobody_has_taken(self):
        self.make_ticket()                                     # counts
        self.make_ticket(status=Status.CLOSED)                 # closed: no
        self.make_ticket(assignee=self.agent)                  # assigned: no
        self.make_ticket(is_deleted=True)                      # removed: no
        self.assertEqual(self.get_report(self.manager)["unassigned_open"], 1)

    def test_agent_workload_counts_only_unfinished_tickets(self):
        self.make_ticket(assignee=self.agent)                                  # open
        self.make_ticket(assignee=self.agent, status=Status.IN_PROGRESS)       # counts
        self.make_ticket(assignee=self.agent, status=Status.WAITING)           # counts
        self.make_ticket(assignee=self.agent, status=Status.RESOLVED)          # finished
        self.make_ticket(assignee=self.agent, status=Status.CLOSED)            # finished
        self.make_ticket(assignee=self.agent, is_deleted=True)                 # removed
        data = self.get_report(self.manager)
        workload = {row["id"]: row for row in data["agent_workload"]}
        self.assertEqual(workload[self.agent.pk]["open_tickets"], 3)
        self.assertEqual(workload[self.agent.pk]["full_name"], self.agent.full_name)
        self.assertEqual(workload[self.other_agent.pk]["open_tickets"], 0)

    def test_workload_lists_the_busiest_staff_member_first(self):
        self.make_ticket(assignee=self.agent)
        self.make_ticket(assignee=self.agent)
        data = self.get_report(self.manager)
        self.assertEqual(data["agent_workload"][0]["id"], self.agent.pk)

    def test_workload_includes_only_active_agents_and_managers(self):
        inactive = self.make_user("gone@example.com", Role.AGENT, is_active=False)
        data = self.get_report(self.manager)
        ids = {row["id"] for row in data["agent_workload"]}
        self.assertIn(self.agent.pk, ids)
        self.assertIn(self.manager.pk, ids)
        self.assertNotIn(self.requester.pk, ids)
        self.assertNotIn(self.admin.pk, ids)
        self.assertNotIn(inactive.pk, ids)

    # ---- agents only see their own numbers -------------------------------
    def test_agent_sees_totals_for_their_own_tickets_only(self):
        self.make_ticket(assignee=self.agent)
        self.make_ticket(assignee=self.other_agent)
        self.make_ticket()  # unassigned
        data = self.get_report(self.agent)
        self.assertEqual(data["scope"], "your assigned tickets")
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["by_status"]["open"], 1)

    def test_agent_does_not_get_team_wide_numbers(self):
        self.make_ticket()
        data = self.get_report(self.agent)
        self.assertNotIn("unassigned_open", data)
        self.assertNotIn("agent_workload", data)

    def test_agent_average_uses_only_their_own_tickets(self):
        self.resolved_ticket(2, assignee=self.agent)
        self.resolved_ticket(10, assignee=self.other_agent)
        self.assertEqual(self.get_report(self.agent)["average_resolution_hours"], 2.0)