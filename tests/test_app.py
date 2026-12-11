import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from app import create_app
from database import User, db
from models.task import Task
from werkzeug.security import check_password_hash


class TaskManagementAppTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        database_path = Path(self.temporary_directory.name) / "test_tasks.db"
        self.app = create_app(
            {
                "TESTING": True,
                "SECRET_KEY": "test-key",
                "SQLALCHEMY_DATABASE_URI": f"sqlite:///{database_path.as_posix()}",
            }
        )
        self.client = self.app.test_client()

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.engine.dispose()
        self.temporary_directory.cleanup()

    def csrf_token(self, client, path):
        client.get(path)
        with client.session_transaction() as session:
            return session["_csrf_token"]

    def post_form(self, client, path, data, follow_redirects=True):
        form_data = dict(data)
        token_path = "/dashboard" if path == "/logout" or path.startswith("/delete_task/") else path
        form_data["_csrf_token"] = self.csrf_token(client, token_path)
        return client.post(path, data=form_data, follow_redirects=follow_redirects)

    def register(self, client, email="alex@example.com"):
        return self.post_form(
            client,
            "/register",
            {"username": "Alex", "email": email, "password": "secure-pass"},
        )

    def login(self, client, email="alex@example.com"):
        return self.post_form(
            client,
            "/login",
            {"email": email, "password": "secure-pass"},
        )

    def create_task(self, client, title, priority="Medium", due_date=""):
        return self.post_form(
            client,
            "/add_task",
            {
                "title": title,
                "description": f"Notes for {title}",
                "priority": priority,
                "due_date": due_date,
            },
        )

    def test_authentication_and_protected_dashboard(self):
        response = self.client.get("/dashboard")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.location)

        self.register(self.client)
        with self.app.app_context():
            user = User.query.filter_by(email="alex@example.com").one()
            self.assertTrue(check_password_hash(user.password, "secure-pass"))
            self.assertNotEqual(user.password, "secure-pass")

        response = self.login(self.client)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Your dashboard", response.data)
        response = self.post_form(self.client, "/logout", {})
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Sign in to Taskflow", response.data)

    def test_task_crud_filters_dashboard_and_due_date_views(self):
        self.register(self.client)
        self.login(self.client)
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        today = date.today().isoformat()
        in_three_days = (date.today() + timedelta(days=3)).isoformat()

        self.create_task(self.client, "Release checklist", "High", yesterday)
        self.create_task(self.client, "Prepare launch plan", "Medium", in_three_days)
        self.create_task(self.client, "Review design", "Low", today)
        self.create_task(self.client, "Archive notes", "Low")

        with self.app.app_context():
            overdue_task_id = Task.query.filter_by(title="Release checklist").one().id
            completed_task = Task.query.filter_by(title="Archive notes").one()
            task_id = completed_task.id
        self.post_form(
            self.client,
            f"/edit_task/{task_id}",
            {
                "title": "Archive notes",
                "description": "Completed notes",
                "priority": "Low",
                "status": "Completed",
                "due_date": "",
            },
        )

        response = self.client.get(
            "/dashboard?q=Release&status=Pending&priority=High"
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Release checklist", response.data)
        self.assertNotIn(b"Prepare launch plan", response.data)

        response = self.client.get("/dashboard")
        self.assertIn(b"25%", response.data)
        self.assertIn(b"1 overdue task", response.data)
        self.assertIn(b"Due today", response.data)
        self.assertIn(b"Next 7 days", response.data)

        sorted_response = self.client.get("/dashboard?sort=due_date")
        sorted_html = sorted_response.get_data(as_text=True)
        task_positions = [
            sorted_html.index(title)
            for title in (
                "Release checklist",
                "Review design",
                "Prepare launch plan",
                "Archive notes",
            )
        ]
        self.assertEqual(task_positions, sorted(task_positions))
        empty_response = self.client.get("/dashboard?q=does-not-exist")
        self.assertIn(b"No matching tasks", empty_response.data)

        with self.app.app_context():
            due_soon = Task.query.filter_by(title="Prepare launch plan").one()
            self.assertEqual(due_soon.due_date, date.fromisoformat(in_three_days))
        self.assertIn(b"Prepare launch plan", self.client.get("/dashboard?when=upcoming").data)
        self.assertIn(b"Review design", self.client.get("/dashboard?when=today").data)
        overdue_response = self.client.get("/dashboard?when=overdue")
        self.assertIn(b"Release checklist", overdue_response.data)
        self.assertNotIn(b"Archive notes", overdue_response.data)

        response = self.post_form(
            self.client,
            f"/delete_task/{overdue_task_id}",
            {},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        with self.app.app_context():
            self.assertIsNone(Task.query.filter_by(title="Release checklist").first())

    def test_users_cannot_access_another_users_tasks(self):
        self.register(self.client)
        self.login(self.client)
        self.create_task(self.client, "Private task")
        with self.app.app_context():
            task_id = Task.query.filter_by(title="Private task").one().id

        other_client = self.app.test_client()
        self.register(other_client, email="sam@example.com")
        self.login(other_client, email="sam@example.com")
        self.assertEqual(other_client.get(f"/edit_task/{task_id}").status_code, 404)
        self.assertEqual(
            self.post_form(other_client, f"/delete_task/{task_id}", {}).status_code,
            404,
        )
        with self.app.app_context():
            self.assertIsNotNone(Task.query.filter_by(title="Private task").first())

    def test_validation_duplicate_registration_and_csrf(self):
        self.register(self.client)
        duplicate = self.post_form(
            self.client,
            "/register",
            {"username": "Other", "email": "ALEX@example.com", "password": "secure-pass"},
            follow_redirects=True,
        )
        self.assertIn(b"already registered", duplicate.data)
        self.login(self.client)

        missing_token = self.client.post("/add_task", data={"title": "No token"})
        self.assertEqual(missing_token.status_code, 400)
        invalid_date = self.post_form(
            self.client,
            "/add_task",
            {
                "title": "Broken date",
                "description": "",
                "priority": "High",
                "due_date": "not-a-date",
            },
            follow_redirects=True,
        )
        self.assertIn(b"valid due date", invalid_date.data)
        with self.app.app_context():
            self.assertIsNone(Task.query.filter_by(title="Broken date").first())

    def test_all_page_templates_render_for_the_expected_routes(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Make room for", response.data)
        self.assertEqual(self.client.get("/login").status_code, 200)
        self.assertEqual(self.client.get("/register").status_code, 200)
        self.register(self.client)
        self.login(self.client)
        self.assertEqual(self.client.get("/dashboard").status_code, 200)
        self.assertEqual(self.client.get("/add_task").status_code, 200)
        self.create_task(self.client, "Template task")
        with self.app.app_context():
            task_id = Task.query.filter_by(title="Template task").one().id
        edit_response = self.client.get(f"/edit_task/{task_id}")
        self.assertEqual(edit_response.status_code, 200)
        self.assertIn("Template task", edit_response.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
