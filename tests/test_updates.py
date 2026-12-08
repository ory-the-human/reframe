"""The daily release check, agent approval and the frame's update hint. Run: python -m unittest"""

import os
import tempfile
import unittest
from unittest import mock

import requests

from reframe import agent, config, updates, web
from reframe.frames import kiosk, registry


def release(tag, body="", apk=None):
    assets = []
    if apk:
        v = tag[7:]
        assets = [{"name": f"reframe-agent-{v}.apk", "digest": f"sha256:{apk}",
                   "browser_download_url": f"{updates.DOWNLOADS}{tag}/reframe-agent-{v}.apk"}]
    return {"tag_name": tag, "draft": False, "prerelease": False, "body": body, "html_url": f"https://x/{tag}", "assets": assets}


def github(*releases):
    return mock.patch("reframe.updates.requests.get", return_value=mock.Mock(json=lambda: list(releases), raise_for_status=lambda: None))


@mock.patch("reframe.updates.server_version", return_value="0.1.5")
class UpdatesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["DATA_DIR"] = self.tmp.name
        os.environ.pop("WEB_PASSWORD", None)
        web._save_password(None)
        os.environ.pop("AGENT_APK", None)
        self.cfg = config.load()

    def tearDown(self):
        self.tmp.cleanup()

    def test_check_finds_newer_releases_and_only_approves_compatible_agents(self, _):
        with github(release("v0.1.5"), release("v0.1.6"), release("agent-v9.0.0", "sha256: a\nmin_server: 0.2.0", apk="a")):
            updates.check(self.cfg)
        s = updates.status(self.cfg)
        self.assertEqual(s["server"]["version"], "0.1.6")
        self.assertEqual((s["agent"]["version"], s["agent"]["compatible"]), ("9.0.0", False))
        self.assertIsNone(updates.approve(self.cfg))
        with github(release("v0.1.5"), release("agent-v9.0.0", "sha256: a", apk="a")):
            updates.check(self.cfg)
        self.assertIsNone(updates.status(self.cfg)["server"])
        self.assertFalse(updates.status(self.cfg)["agent"]["compatible"])  # no min_server
        with mock.patch("reframe.updates.requests.get", side_effect=requests.ConnectionError("down")):
            updates.check(self.cfg)
        self.assertIn("down", updates.status(self.cfg)["error"])

    def test_approved_agent_is_served_until_a_newer_pin_and_auto_update_approves(self, _):
        frame = registry.add(self.cfg, "f", "folder", folder=self.tmp.name)
        before = agent.agent_config(self.cfg, frame)
        with github(release("agent-v9.0.0", "min_server: 0.1.5", apk="b" * 64)):
            with mock.patch.dict(os.environ, {"CHECK_UPDATES": "no", "AUTO_UPDATE_AGENT": "yes"}):
                updates.tick(config.load())
                self.assertIsNone(updates.load(self.cfg).get("agent"))
            with mock.patch.dict(os.environ, {"AUTO_UPDATE_AGENT": "yes"}):
                updates.tick(config.load())
        after = agent.agent_config(self.cfg, frame)
        self.assertEqual((after["agent"]["version"], after["agent"]["sha256"]), ("9.0.0", "b" * 64))
        self.assertNotEqual(before["version"], after["version"])
        self.assertIsNone(updates.status(self.cfg)["agent"])
        with mock.patch.object(kiosk, "AGENT_VERSION", "9.1.0"):
            self.assertEqual(kiosk.agent_release(self.cfg)["version"], "9.1.0")

    def test_general_page_approval_and_the_kiosk_hint(self, _):
        kiosk_frame = registry.add(self.cfg, "k", "folder", folder=self.tmp.name)
        kiosk_frame.kiosk = {"start_url": "http://192.168.0.10:1992/show/abc", "provisioned_at": 1}
        registry.update(self.cfg, kiosk_frame)
        browser = registry.add(self.cfg, "b", "web")
        with github(release("agent-v9.0.0", "min_server: 0.1.0", apk="c" * 64)):
            updates.check(self.cfg)
        client = web.app.test_client()
        page = client.get("/").get_data(as_text=True)
        self.assertIn("Agent 9.0.0 is available", page)
        self.assertIn("Update kiosk frames automatically", page)
        self.assertEqual(web._playlist(self.cfg, kiosk_frame)["update"], "http://192.168.0.10:1992")
        self.assertNotIn("update", web._playlist(self.cfg, browser))
        client.post("/updates/agent")
        self.assertEqual(kiosk.agent_release(self.cfg)["version"], "9.0.0")
        self.assertNotIn("update", web._playlist(self.cfg, kiosk_frame))


if __name__ == "__main__":
    unittest.main()
