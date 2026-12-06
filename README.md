# TicketTrail

![CI](https://github.com/biancaharri0412-png/ticket-trail-api/actions/workflows/ci.yml/badge.svg)

TicketTrail is a help desk API for small organizations such as schools, clinics, and offices. People send support requests, staff fix them, and managers see how the work is going.

**Learner:** Bianca Harrison · **Student number:** 9945 · **Supervisor:** Mr. Jeff

## Problem

Small organizations often take support requests by email and WhatsApp. Requests get lost, nobody knows who is working on what, and managers cannot see how well support is going. TicketTrail keeps every request in one place, with a clear owner and a full history of changes.

## Features

- Register and log in with an email and password (token login)
- Four user roles, each with its own permissions
- Create and track tickets with a category and a priority
- A fixed ticket workflow: Open, In Progress, Waiting, Resolved, Closed
- Assign tickets to agents
- Comments, plus private internal notes for staff only
- File attachments, checked for type and size
- A full history of every change to a ticket
- Search, filters, sorting, and pages on ticket lists
- Summary reports for managers
- Admin tools for users, roles, and categories
- Tickets are hidden, not erased, when an administrator removes them
- Login attempts are limited to stop password guessing

## User Roles

| Role | What they can do |
| --- | --- |
| Requester | Create tickets. See, comment on, and close their own tickets. Edit their own ticket while it is Open. |
| Agent | See assigned and unassigned tickets. Pick up unassigned tickets. Set In Progress, Waiting, or Resolved on their own tickets. Add internal notes. See their own report numbers. |
| Manager | See and edit all tickets. Assign tickets to agents. Set any status. View team reports. |
| Administrator | Everything a manager can do, plus manage users, roles, and categories, remove tickets, and override the workflow. |

New accounts are always Requesters. Only an administrator can change a role.

## Tech Stack

| Part | Technology |
| --- | --- |
| Language | Python 3.14 |
| Framework | Django 5.2 and Django REST Framework |
| Database | SQLite for development. PostgreSQL is planned for production. |
| Frontend | None. This is an API only. Documentation is at `/api/docs/` (Swagger). |
| Login | Token authentication |
| Testing | Django test framework, with coverage.py |
| Automation | GitHub Actions runs the tests on every push |

## Setup

### Requirements

- Python 3.14
- Git

### Installation

```bash
git clone https://github.com/biancaharri0412-png/ticket-trail-api.git
cd ticket-trail-api
python -m venv venv
# Windows
venv\Scripts\activate
# macOS / Linux
source venv/bin/activate
pip install -r requirements.txt
```

On Windows PowerShell, if activation is blocked, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once, then try again.

### Environment variables

Copy the example file and fill in your own values:

```bash
cp .env.example .env
```

On Windows PowerShell, use `Copy-Item .env.example .env` instead.

| Variable | Purpose |
| --- | --- |
| `DJANGO_SECRET_KEY` | Django secret key |
| `DJANGO_DEBUG` | `True` for development, `False` for production |
| `DJANGO_ALLOWED_HOSTS` | Comma-separated host names |
| `DB_ENGINE`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT` | Database connection |

To make a new secret key, run:

```bash
python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"
```

Paste the result into `.env` between single quotes: `DJANGO_SECRET_KEY='your-key-here'`.

### Database and demo data

```bash
python manage.py migrate
python manage.py createsuperuser
```

No demo data file is included yet.

### Run the application

```bash
python manage.py runserver
```

- Swagger documentation: http://127.0.0.1:8000/api/docs/
- Admin site: http://127.0.0.1:8000/admin/
- API base address: http://127.0.0.1:8000/api/v1/

## Using the API

1. Register with `POST /api/v1/auth/register/`, or log in with `POST /api/v1/auth/login/`. Both return a token.
2. Send the token with every request in this header: `Authorization: Token <your token>`.
3. In Swagger, click **Authorize**, type `Token`, a space, then your token.

Main endpoints:

| Address | Purpose |
| --- | --- |
| `/api/v1/tickets/` | List and create tickets |
| `/api/v1/tickets/{id}/status/` | Change a ticket's status |
| `/api/v1/tickets/{id}/assign/` | Assign a ticket |
| `/api/v1/tickets/{id}/comments/` | List and add comments |
| `/api/v1/tickets/{id}/attachments/` | List and upload files |
| `/api/v1/tickets/{id}/history/` | View the change history (staff only) |
| `/api/v1/reports/summary/` | Summary numbers (staff only) |
| `/api/v1/users/` | Manage users (administrator only) |

## Running the Tests

```bash
python manage.py test
```

The project has 169 automated tests. To see how much of the code they cover (currently about 98%):

```bash
coverage run manage.py test
coverage report --skip-empty --omit="*/tests.py,*/migrations/*,manage.py"
```

The same checks run automatically on GitHub for every push and pull request.

## Demo Accounts

Demo accounts are not published here. To try each role, log in to the admin site with your superuser account and add one user for each role. Ask your supervisor, Mr. Jeff, for the demo login details. Do not publish passwords in this file.

## Project Documents

| Document | Location |
| --- | --- |
| Proposal | `docs/` |
| Requirements (SRS) | `docs/` |
| Work Breakdown Structure | `docs/` |
| Design (ERD, workflow diagram, use case model) | `docs/` |
| Test plan | `docs/` |

## Screenshots

Screenshots of the Swagger documentation will be added here.