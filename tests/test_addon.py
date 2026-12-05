"""Running as a Home Assistant add-on: options, the frames' address, Ingress. Run: python -m unittest"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from werkzeug.test import Client

from reframe import addon, config, discovery, updates, web
from reframe.frames import registry

PREFIX = "/api/hassio_ingress/abc123"


class AddonTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"DATA_DIR": self.tmp.name, "SUPERVISOR_TOKEN": "t", "WEB_PASSWORD": "secret"})
        self.env.start()
        os.environ.pop("PUBLIC_URL", None)
        self.cfg = config.load()
        web.app.secret_key = b"test"
        self.ingress = Client(addon.ingress(web.app))

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def via_ingress(self, path, method="GET", remote=addon.SUPERVISOR_IP, headers=None):
        headers = {"X-Ingress-Path": PREFIX, "Accept": "text/html", **(headers or {})}
        return self.ingress.open(path, method=method, headers=headers, environ_base={"REMOTE_ADDR": remote})

    def test_options_set_the_password_and_the_frames_address(self):
        options = Path(self.tmp.name, "options.json")
        options.write_text(json.dumps({"web_password": "pw"}))
        info = mock.Mock(**{"json.return_value": {"data": {"ingress_port": 63001}}})
        with mock.patch.object(addon, "OPTIONS", options), \
                mock.patch.object(discovery, "_addresses", return_value=["192.168.0.20"]), \
                mock.patch.object(addon.requests, "get", return_value=info):
            self.assertEqual(addon.configure(1992), 63001)
        self.assertEqual(os.environ["WEB_PASSWORD"], "pw")
        self.assertEqual(config.load().public_url, "http://192.168.0.20:1992")
        config.save_settings({"public_url": "http://10.0.0.5:1992"})
        self.assertEqual(config.load().public_url, "http://10.0.0.5:1992")

    def test_ingress_only_serves_the_supervisor_under_its_path(self):
        self.assertEqual(self.via_ingress("/", remote="192.168.0.5").status_code, 403)
        page = self.via_ingress("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn(f'href="{PREFIX}/settings"', page.get_data(as_text=True))

    def test_ingress_posts_must_come_from_home_assistants_page(self):
        frame = registry.add(self.cfg, "Hall", "web")
        ha = {"X-Forwarded-Host": "homeassistant.local:8123"}
        ok = self.via_ingress(f"/frames/{frame.id}/check", "POST", headers={**ha, "Origin": "http://homeassistant.local:8123"})
        self.assertEqual(ok.status_code, 302)
        self.assertTrue(ok.headers["Location"].startswith(f"{PREFIX}/frames/"))
        bad = self.via_ingress(f"/frames/{frame.id}/check", "POST", headers={**ha, "Origin": "http://evil.example"})
        self.assertEqual(bad.status_code, 403)

    def test_no_server_update_notice_as_an_addon(self):
        with mock.patch.object(updates, "load", return_value={"server": {"version": "99.0.0"}}):
            self.assertIsNone(updates.status(self.cfg)["server"])
