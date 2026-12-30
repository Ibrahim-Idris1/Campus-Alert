import json
import os
import tempfile
import unittest
from unittest.mock import patch

from app import create_app, send_termii_batch


class CampusAlertBackendTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.app = create_app(
            {
                "TESTING": True,
                "DATABASE_PATH": os.path.join(self.temp_dir.name, "test.sqlite3"),
                "SECRET_KEY": "test-secret",
                "ADMIN_NAME": "Test Admin",
                "ADMIN_SERIAL_NUMBER": "ADM-001",
                "ADMIN_PHONE_NUMBER": "08011111111",
                "ADMIN_PASSWORD": "test-admin-password",
            }
        )
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp_dir.cleanup()

    def register_student(self, name, matric, department, courses):
        return self.client.post(
            "/api/auth/register",
            json={
                "name": name,
                "matric_number": matric,
                "phone": "08012345678",
                "department": department,
                "level": "300",
                "courses": courses,
                "course_count": len(courses),
                "password": "student-password",
            },
        )

    def login_admin(self):
        return self.client.post(
            "/api/auth/admin/login",
            json={
                "name": "Test Admin",
                "serial_number": "ADM-001",
                "phone": "08011111111",
                "password": "test-admin-password",
            },
        )

    def test_registration_login_and_role_protected_dashboard(self):
        registration = self.register_student(
            "Ada Student", "FUD/2025/001", "Information Technology", ["CSC301"]
        )
        self.assertEqual(registration.status_code, 201)
        duplicate = self.register_student(
            "Another Name", "FUD/2025/001", "Information Technology", ["CSC301"]
        )
        self.assertEqual(duplicate.status_code, 409)

        login = self.client.post(
            "/api/auth/login",
            json={
                "name": "Ada Student",
                "matric_number": "fud/2025/001",
                "password": "student-password",
            },
        )
        self.assertEqual(login.status_code, 200)
        self.assertEqual(login.json["redirect"], "student-dashboard.html")
        dashboard = self.client.get("/api/student/dashboard")
        self.assertEqual(dashboard.status_code, 200)
        self.assertEqual(dashboard.json["courses"], ["CSC301"])

    def test_academic_notice_only_targets_students_with_selected_courses(self):
        self.register_student("Ada Student", "FUD/2025/001", "Computing", ["CSC301"])
        self.register_student("Bola Student", "FUD/2025/002", "Computing", ["CSC305"])
        self.login_admin()

        response = self.client.post(
            "/api/admin/announcements",
            json={
                "announcement_date": "2026-12-30",
                "courses": ["CSC301"],
                "schedules": {
                    "CSC301": {
                        "date": "2026-12-31",
                        "time": "08:00",
                        "venue": "Lecture Theatre 1",
                    }
                },
            },
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json["recipient_count"], 1)
        self.assertEqual(response.json["sms_status"], "not_configured")

        self.client.post("/api/auth/logout", json={})
        self.client.post(
            "/api/auth/login",
            json={
                "name": "Ada Student",
                "matric_number": "FUD/2025/001",
                "password": "student-password",
            },
        )
        self.assertEqual(
            len(self.client.get("/api/student/notifications").json["notifications"]), 1
        )

    def test_department_emergency_uses_matching_students(self):
        self.register_student("Ada Student", "FUD/2025/001", "Information Technology", ["CSC301"])
        self.register_student("Bola Student", "FUD/2025/002", "Computer Science", ["CSC301"])
        self.login_admin()
        response = self.client.post(
            "/api/admin/emergency-alerts",
            json={
                "title": "Urgent Notice",
                "message": "Please follow campus safety instructions.",
                "target_type": "department",
                "target_detail": "information-technology",
            },
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json["recipient_count"], 1)

    def test_protected_api_and_pages_require_the_correct_role(self):
        self.assertEqual(self.client.get("/api/admin/dashboard").status_code, 401)
        response = self.client.get("/admin-dashboard.html")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/admin-login.html")

    def test_termii_batch_uses_server_credentials_and_provider_payload(self):
        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return b'{"code":"ok","message_id":"message-123"}'

        with patch.dict(
            os.environ,
            {
                "TERMII_API_KEY": "test-api-key",
                "TERMII_SENDER_ID": "CampusAlert",
                "TERMII_BASE_URL": "https://termii.example",
                "TERMII_CHANNEL": "generic",
            },
        ):
            with patch("app.urllib.request.urlopen", return_value=FakeResponse()) as urlopen:
                status, provider_id = send_termii_batch(
                    ["2348012345678"], "Campus Alert test"
                )
        self.assertEqual(status, "accepted")
        self.assertEqual(provider_id, "message-123")
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://termii.example/api/sms/send")
        body = json.loads(request.data)
        self.assertEqual(body["api_key"], "test-api-key")
        self.assertEqual(body["to"], ["2348012345678"])
        self.assertEqual(body["channel"], "generic")


if __name__ == "__main__":
    unittest.main()
