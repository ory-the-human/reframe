"""The agent endpoints for the local slideshow, settings set on the frame, screenshots and reboots. Run: python -m unittest"""

import base64
import os
import tempfile
import unittest

from reframe import agent, config, web
from reframe.frames import kiosk as kiosk_module
from reframe.frames import registry


class AgentTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["DATA_DIR"] = self.tmp.name
        os.environ.pop("WEB_PASSWORD", None)
        web._save_password(None)
        self.cfg = config.load()
        frame = registry.add(self.cfg, "k", "cozyla_adb", address="10.0.0.5:5555")
        frame.key = "showkey"
        frame.kiosk = {"provisioned_at": 1, "start_url": "http://server:1992/show/showkey"}
        registry.update(self.cfg, frame)
        self.frame = frame
        self.auth = {"Authorization": "Bearer " + agent.ensure_key(self.cfg, frame)}
        web.app.secret_key = b"test"
        self.client = web.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def report(self, body=None):
        return self.client.post("/agent/v1/report", json=body or {}, headers=self.auth).get_json()

    def test_slideshow_needs_the_key_and_lists_the_files(self):
        media = registry.web_media_dir(self.cfg.data_dir, self.frame.id)
        media.mkdir(parents=True)
        (media / "a.jpg").write_bytes(b"jpg")
        (media / "b.mp4").write_bytes(b"mp4")
        self.assertEqual(self.client.get("/agent/v1/slideshow").status_code, 401)
        self.assertEqual(self.client.get("/agent/v1/slideshow", headers={"Authorization": "Bearer nope"}).status_code, 401)
        body = self.client.get("/agent/v1/slideshow", headers=self.auth).get_json()
        self.assertEqual([(i["name"], i["type"]) for i in body["items"]], [("a.jpg", "image"), ("b.mp4", "video")])
        self.assertIn("/show/showkey", body["page"])
        self.assertEqual(self.client.get("/agent/v1/media/b.mp4", headers=self.auth).data, b"mp4")

    def test_home_url_switches_once_the_agent_serves_locally(self):
        def kiosk():
            return self.client.get("/agent/v1/config", headers=self.auth).get_json()

        before = kiosk()
        self.assertEqual(before["kiosk"]["home_url"], "http://server:1992/show/showkey")
        self.report({"agent_version": "0.2.0"})
        self.assertEqual(kiosk()["version"], before["version"])
        reply = self.report({"local_port": 1992})
        after = kiosk()
        self.assertEqual(after["kiosk"]["home_url"], "http://127.0.0.1:1992/show/showkey")
        self.assertEqual(before["kiosk"]["settings"]["web_content.home_url"], kiosk_module.waiting_url("http://server:1992/show/showkey"))
        self.assertEqual(after["kiosk"]["settings"]["web_content.home_url"], kiosk_module.waiting_url("http://127.0.0.1:1992/show/showkey"))
        self.assertEqual(after["kiosk"]["settings"]["web_lifecycle.refresh_on_loading_error_interval_seconds"], 10)
        self.assertNotEqual(after["version"], before["version"])
        self.assertEqual(reply["config_version"], after["version"])

    def test_kiosk_home_is_a_waiting_page_for_the_slideshow(self):
        url = kiosk_module.waiting_url("http://127.0.0.1:1992/show/showkey")
        # Webview Kiosk's own check for data: URLs (inputValidation.kt, 0.26.28).
        self.assertRegex(url, r"^data:(?:[a-zA-Z0-9!#$&.+\-^_]+/[a-zA-Z0-9!#$&.+\-^_]+)?(?:;base64)?,.*")
        self.assertTrue(url.startswith("data:text/html;base64,"))
        self.assertLess(len(url), 8192)
        page = base64.b64decode(url.split(",", 1)[1]).decode()
        self.assertIn('var target = "http://127.0.0.1:1992/show/showkey";', page)
        self.assertIn("unplug the frame", page)
        self.assertNotIn("$", page)
        server = base64.b64decode(kiosk_module.waiting_url("http://server:1992/show/showkey").split(",", 1)[1]).decode()
        self.assertIn("Waiting for the reframe server at server:1992", server)
        odd = base64.b64decode(kiosk_module.waiting_url('http://h/show/a"</script>').split(",", 1)[1]).decode()
        self.assertIn('"http://h/show/a\\"<\\/script>"', odd)

    def test_frame_page_still_names_where_the_slideshow_plays(self):
        os.environ["WEB_PASSWORD"] = "pw"
        self.client.post("/login", data={"password": "pw"})
        self.assertIn("Played from this server", self.client.get(f"/frames/{self.frame.id}").get_data(as_text=True))
        self.report({"local_port": 1992})
        self.assertIn("Played from the frame&#39;s own copy", self.client.get(f"/frames/{self.frame.id}").get_data(as_text=True))

    def test_fix_details_are_kept_and_shown(self):
        crash = "2026-12-02 10:00:00 data_app_crash (text, 99 bytes)\nProcess: uk.nktnet.webviewkiosk\n<b>" + "x" * 3000
        self.report({"fixes": [
            {"at": 1795000000, "what": "The slideshow had stopped; restarted the kiosk", "detail": crash},
            {"at": 1795000001, "what": "Turned com.cozyla.frame off again", "detail": 5},
        ]})
        fixes = agent.health(self.cfg, self.frame)["fixes"]
        self.assertEqual(len(fixes[1]["detail"]), agent.FIX_DETAIL)
        self.assertNotIn("detail", fixes[0])
        os.environ["WEB_PASSWORD"] = "pw"
        self.client.post("/login", data={"password": "pw"})
        page = self.client.get(f"/frames/{self.frame.id}").get_data(as_text=True)
        self.assertIn("The slideshow had stopped; restarted the kiosk", page)
        self.assertIn("Process: uk.nktnet.webviewkiosk\n&lt;b&gt;", page)

    def test_screenshot_is_flagged_once_and_stored(self):
        self.client.post(f"/frames/{self.frame.id}/screenshot")
        self.assertTrue(self.report().get("screenshot"))
        self.assertNotIn("screenshot", self.report())
        self.client.post("/agent/v1/screenshot", data=b"png", headers=self.auth)
        self.assertEqual(self.client.get(f"/frames/{self.frame.id}/screenshot.png").data, b"png")

    def test_reboot_is_flagged_once(self):
        self.client.post(f"/frames/{self.frame.id}/reboot")
        self.assertTrue(self.report().get("reboot"))
        self.assertNotIn("reboot", self.report())

    def test_settings_from_the_frame_are_saved(self):
        change = {"interval": 20, "sound": True, "volume": 60}
        self.assertEqual(self.client.post("/agent/v1/display", json=change).status_code, 401)
        self.client.post("/agent/v1/display", json=change, headers=self.auth)
        saved = registry.find(registry.load_all(self.cfg), self.frame.id).display
        self.assertEqual((saved["display_interval"], saved["display_sound"], saved["display_volume"]), ("20", "yes", "60"))

    def test_slideshow_carries_the_frames_settings(self):
        self.client.post("/agent/v1/display", json={"interval": 20, "sound": True, "volume": 60}, headers=self.auth)
        display = self.client.get("/agent/v1/slideshow", headers=self.auth).get_json()["display"]
        self.assertEqual((display["interval"], display["sound"], display["volume"]), (20, True, 60))

    def address(self):
        return registry.find(registry.load_all(self.cfg), self.frame.id).address

    def test_reported_ip_updates_the_address(self):
        stale = registry.find(registry.load_all(self.cfg), self.frame.id)
        self.frame.name = "renamed"  # edited in the UI after the report's copy was loaded
        registry.update(self.cfg, self.frame)
        agent.save_report(self.cfg, stale, {"ip": "10.0.0.9"})
        saved = registry.find(registry.load_all(self.cfg), self.frame.id)
        self.assertEqual((saved.address, saved.name), ("10.0.0.9:5555", "renamed"))

    def test_bad_or_missing_ip_keeps_the_address(self):
        self.report({"ip": "nope"})
        self.report({})
        self.assertEqual(self.address(), "10.0.0.5:5555")


if __name__ == "__main__":
    unittest.main()
