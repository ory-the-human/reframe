"""Running as a Home Assistant add-on: options, the address frames use, and Ingress. Run: python -m unittest"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from werkzeug.test import Client

from reframe import addon, config, updates, web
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
        self.ingress = Client(addon.Ingress(web.app))

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def via_ingress(self, path, method="GET", remote=addon.SUPERVISOR_IP, **kw):
        headers = {"X-Ingress-Path": PREFIX, "Accept": "text/html", **kw.pop("headers", {})}
        return self.ingress.open(path, method=method, headers=headers, environ_base={"REMOTE_ADDR": remote}, **kw)

    # Options and addresses

    def test_options_set_the_password_and_the_address_frames_use(self):
        Path(self.tmp.name, "options.json").write_text(json.dumps({"web_password": "pw"}))
        info = {"ingress": True, "ingress_port": 63001}
        with mock.patch.object(addon, "OPTIONS", Path(self.tmp.name, "options.json")), \
                mock.patch.object(addon, "options", lambda: json.loads(Path(self.tmp.name, "options.json").read_text())), \
                mock.patch.object(addon, "lan_address", return_value="192.168.0.20"), \
                mock.patch.object(addon, "self_info", return_value=info):
            self.assertEqual(addon.configure(1992), 63001)
        self.assertEqual(os.environ["WEB_PASSWORD"], "pw")
        self.assertEqual(os.environ["PUBLIC_URL"], "http://192.168.0.20:1992")
        self.assertEqual(config.load().public_url, "http://192.168.0.20:1992")

    def test_no_password_option_means_none_and_no_ingress_means_no_port(self):
        with mock.patch.object(addon, "options", return_value={}), \
                mock.patch.object(addon, "lan_address", return_value=None), \
                mock.patch.object(addon, "self_info", return_value={}):
            self.assertIsNone(addon.configure(1992))
        self.assertNotIn("WEB_PASSWORD", os.environ)
        self.assertNotIn("PUBLIC_URL", os.environ)

    def test_unreadable_options_are_none(self):
        self.assertEqual(addon.options(Path(self.tmp.name, "missing.json")), {})
        Path(self.tmp.name, "bad.json").write_text("[1]")
        self.assertEqual(addon.options(Path(self.tmp.name, "bad.json")), {})

    def test_home_assistant_offers_server_updates(self):
        with mock.patch.object(updates, "load", return_value={"server": {"version": "99.0.0"}}):
            self.assertIsNone(updates.status(self.cfg)["server"])
            with mock.patch.dict(os.environ, {"SUPERVISOR_TOKEN": ""}):
                self.assertEqual(updates.status(self.cfg)["server"]["version"], "99.0.0")

    # Ingress

    def test_only_the_supervisor_reaches_the_ingress_port(self):
        self.assertEqual(self.via_ingress("/", remote="192.168.0.5").status_code, 403)

    def test_ingress_pages_skip_the_password_and_link_under_the_prefix(self):
        page = self.via_ingress("/")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn(f'href="{PREFIX}/settings"', html)
        self.assertIn(f'class="item on" href="{PREFIX}/"', html)
        settings = self.via_ingress("/settings").get_data(as_text=True)
        self.assertIn(f'class="item on" href="{PREFIX}/settings"', settings)
        # Not through Ingress, the password still applies.
        plain = Client(web.app).get("/", headers={"Accept": "text/html"})
        self.assertEqual(plain.status_code, 302)

    def test_ingress_posts_come_from_home_assistants_address(self):
        frame = registry.add(self.cfg, "Hall", "web")
        ok = self.via_ingress(f"/frames/{frame.id}/check", "POST",
                              headers={"Origin": "http://homeassistant.local:8123", "X-Forwarded-Host": "homeassistant.local:8123"})
        self.assertEqual(ok.status_code, 302)
        self.assertTrue(ok.headers["Location"].startswith(f"{PREFIX}/frames/"))
        bad = self.via_ingress(f"/frames/{frame.id}/check", "POST",
                               headers={"Origin": "http://evil.example", "X-Forwarded-Host": "homeassistant.local:8123"})
        self.assertEqual(bad.status_code, 403)

    def test_frame_links_use_the_address_frames_use(self):
        frame = registry.add(self.cfg, "Hall", "web")
        with mock.patch.dict(os.environ, {"PUBLIC_URL": "http://192.168.0.20:1992"}):
            html = self.via_ingress(f"/frames/{frame.id}").get_data(as_text=True)
        self.assertIn(f"http://192.168.0.20:1992/show/{frame.key}", html)
        self.assertNotIn(f"{PREFIX}/show/", html)

    def test_without_an_address_ingress_says_to_set_one(self):
        with web.app.test_request_context("/", environ_base={addon.INGRESS: True}):
            with self.assertRaises(web.frames.FrameError) as e:
                web._public_base(self.cfg)
        self.assertIn("Address frames use", str(e.exception))
