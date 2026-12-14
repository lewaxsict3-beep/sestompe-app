import os
import tempfile
import unittest
from unittest.mock import patch

from werkzeug.security import generate_password_hash


class PublicSiteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        environment = patch.dict(os.environ, {
            "SESTOMPE_NO_BG_WORKERS": "1",
            "SESTOMPE_DATA_DIR": tmp.name,
            "SESTOMPE_LIVE_DIR": os.path.join(tmp.name, "live"),
            "SESTOMPE_ADMIN_PASS": "local-only-testing",
            "RENDER": "",
        })
        environment.start()
        cls.addClassCleanup(environment.stop)
        offline = patch("socket.socket.connect", side_effect=AssertionError("Network disabled"))
        offline.start()
        cls.addClassCleanup(offline.stop)
        import app
        cls.site = app

    def setUp(self):
        self.client = self.site.app.test_client()

    def test_public_routes(self):
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        for plan in self.site.MEMBERSHIP_PLANS:
            self.assertIn(plan["priceLabel"], page.get_data(as_text=True))
        self.assertIn(b'mode=register', page.data)
        self.assertEqual(self.client.get("/health").json, {"ok": True, "status": "alive"})
        for route in ["/api/me", "/api/backup/status", "/api/cloud/tracked", "/api/admin/users"]:
            self.assertEqual(self.client.get(route).status_code, 401)
        self.assertTrue(self.client.get("/?tab=saved").location.startswith("/login?"))

    def test_account(self):
        form = {"username": "newuser", "password": "test-only"}
        self.assertTrue(self.client.post("/register", json=form).json["ok"])
        self.assertIn(b'id="homeSections"', self.client.get("/").data)
        self.assertEqual(self.client.get("/api/admin/users").status_code, 403)
        self.assertNotIn("recordingsDir", self.client.get("/health").json)
        self.client.get("/logout")
        self.assertEqual(self.client.get("/api/me").status_code, 401)
        self.assertEqual(self.client.post("/login", data={**form, "next": "/?tab=pricing"}).location, "/?tab=pricing")

    def test_legacy_admin(self):
        with tempfile.TemporaryDirectory() as data:
            manager = self.site.UserManager(data)
            users = manager._load_users_raw()
            users[0]["passwordHash"] = generate_password_hash("sestompe123")
            manager._save_users_raw(users)
            manager = self.site.UserManager(data, "new-test-secret")
            self.assertFalse(manager.verify_admin_password("sestompe123"))
            self.assertFalse(manager.authenticate("admin", "sestompe123")["ok"])
            self.assertTrue(manager.verify_admin_password("new-test-secret"))
            self.assertTrue(manager.authenticate("admin", "new-test-secret")["ok"])
