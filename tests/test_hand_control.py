"""Holding a kiosk's screen on or off, its brightness, and the pings that bring changes at once. Run: python -m unittest"""

import os
import tempfile
import time
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo
from pathlib import Path
from unittest import mock

from reframe import api, agent, config, sync, web
from reframe.frames import registry
from test_sync import FakeSource

NEW, OLD = "0.5.0", "0.4.5"


class HandControlTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["DATA_DIR"] = self.tmp.name
        os.environ.pop("WEB_PASSWORD", None)
        self.cfg = config.load()
        self.frame = self.kiosk("k", "192.0.2.5")
        web.app.secret_key = b"test"
        self.client = web.app.test_client()
        # Pokes have their own tests below.
        patcher = mock.patch.object(agent, "poke")
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def kiosk(self, name, ip):
        frame = registry.add(self.cfg, name, "cozyla_adb", address=f"{ip}:5555", key=name + "key",
                             kiosk={"provisioned_at": 1, "start_url": f"http://server:1992/show/{name}key"})
        agent.ensure_key(self.cfg, frame)
        return frame

    def fresh(self, frame=None):
        return registry.find(registry.load_all(self.cfg), (frame or self.frame).id)

    def report(self, frame=None, **fields):
        frame = frame or self.frame
        body = {"agent_version": NEW, "ip": frame.address.split(":")[0], "events_port": 1993, **fields}
        return self.client.post("/agent/v1/report", json=body, headers={"Authorization": "Bearer " + frame.agent_key}).get_json()

    def config(self, frame=None):
        frame = frame or self.frame
        return self.client.get("/agent/v1/config", headers={"Authorization": "Bearer " + frame.agent_key}).get_json()

    # The night's schedule

    def test_turning_the_night_off_keeps_its_hours(self):
        setting = config.FRAME_SETTING["screen_schedule"]
        for value in ("always", "23:00-07:00", "always 22:30-06:45"):
            self.assertIsNone(setting.check(value), value)
        for value in ("always 23:00-23:00", "always23:00-07:00", "always 25:00-07:00", "never"):
            self.assertIsNotNone(setting.check(value), value)
        self.assertIsNone(setting.typed("always 22:30-06:45"))  # always on
        self.assertEqual(config.schedule_hours("always 22:30-06:45"), ("22:30", "06:45"))

        page = f"/frames/{self.frame.id}"
        self.client.post(page, data={"screen_schedule": ["no", "yes"], "screen_off_at": "22:30", "screen_on_at": "06:45"})
        self.assertEqual(self.fresh().display["screen_schedule"], "22:30-06:45")
        self.assertEqual(self.config()["screen"]["schedule"], {"off": "22:30", "on": "06:45"})
        self.client.post(page, data={"screen_schedule": "no", "screen_off_at": "22:30", "screen_on_at": "06:45"})
        self.assertEqual(self.fresh().display["screen_schedule"], "always 22:30-06:45")
        self.assertIsNone(self.config()["screen"]["schedule"])
        html = self.client.get(page).get_data(as_text=True)
        self.assertIn('value="22:30"', html)  # the hours stay on the page, to turn back on
        self.assertIn('value="06:45"', html)
        self.client.post(page, data={"screen_schedule": ["no", "yes"], "screen_off_at": "22:30", "screen_on_at": "06:45"})
        self.assertEqual(self.fresh().display["screen_schedule"], "22:30-06:45")

    # Brightness

    def test_the_view_has_the_reported_brightness_as_a_percent_and_the_light(self):
        self.assertIsNone(api._screen_view(self.cfg, self.fresh(), agent.health(self.cfg, self.fresh()))["brightness"])
        self.report(screen={"on": True, "brightness": 77, "lux": 12.5})
        view = api._screen_view(self.cfg, self.fresh(), agent.health(self.cfg, self.fresh()))
        self.assertEqual((view["brightness"], view["lux"]), (30, 12.5))  # 30 % was sent as 77
        self.report(screen={"on": True, "brightness": "x", "lux": True})
        view = api._screen_view(self.cfg, self.fresh(), agent.health(self.cfg, self.fresh()))
        self.assertEqual((view["brightness"], view["lux"]), (None, None))

    def test_brightness_is_null_by_default_and_a_percentage_when_set(self):
        self.assertIsNone(self.config()["screen"]["brightness"])
        before = self.config()["version"]
        r = self.client.patch(f"/api/v1/frames/{self.frame.id}", json={"settings": {"screen_brightness": 80}})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertEqual(r.json["settings"]["screen_brightness"], "80")
        after = self.config()
        self.assertEqual(after["screen"]["brightness"], 80)
        self.assertNotEqual(after["version"], before)
        for bad in (0, 101, "dim"):
            self.assertEqual(self.client.patch(f"/api/v1/frames/{self.frame.id}", json={"settings": {"screen_brightness": bad}}).status_code, 400)
        self.client.patch(f"/api/v1/frames/{self.frame.id}", json={"settings": {"screen_brightness": None}})
        self.assertIsNone(self.config()["screen"]["brightness"])

    def test_brightness_is_a_kiosk_screen_setting_on_the_page(self):
        setting = config.FRAME_SETTING["screen_brightness"]
        self.assertEqual((setting.group, setting.applies, setting.name), ("Screen", "kiosk", "brightness"))
        page = self.client.get(f"/frames/{self.frame.id}").get_data(as_text=True)
        self.assertIn('name="screen_brightness" value="" min="1" max="100" placeholder="Frame&#39;s own"', page)
        web_frame = registry.add(self.cfg, "w", "web")
        self.assertNotIn("screen_brightness", self.client.get(f"/frames/{web_frame.id}").get_data(as_text=True))

    # Holds

    def test_a_hold_goes_into_the_config_until_the_agent_reports_it_ended(self):
        self.report()
        before = self.config()
        self.assertIsNone(before["screen"]["hold"])
        hold = agent.set_hold(self.cfg, self.fresh(), False)
        self.assertRegex(hold["id"], r"^h-[0-9a-f]{6}$")
        self.assertEqual((hold["on"], hold["until"]), (False, None))
        held = self.config()
        self.assertEqual(held["screen"]["hold"], hold)
        self.assertNotEqual(held["version"], before["version"])
        self.report(screen={"on": False, "why": "hold", "hold": hold["id"], "hold_ended": "h-000000"})
        self.assertEqual(self.config()["screen"]["hold"], hold)
        reply = self.report(screen={"on": True, "why": "schedule", "hold": None, "hold_ended": hold["id"]})
        self.assertIsNone(self.fresh().hold)
        self.assertEqual(reply["config_version"], before["version"])

    def test_a_new_hold_replaces_the_old_one(self):
        self.report()
        first = agent.set_hold(self.cfg, self.fresh(), False)
        second = agent.set_hold(self.cfg, self.fresh(), False)
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(self.fresh().hold, second)

    def test_a_hold_ends_when_its_time_has_passed(self):
        self.report()
        now = time.time()
        hold = agent.set_hold(self.cfg, self.fresh(), True, now + 60)
        self.assertEqual(hold["until"], int(now + 60))
        with mock.patch.object(agent.time, "time", return_value=now + 61):
            self.assertIsNone(self.config()["screen"]["hold"])
        self.assertIsNone(self.fresh().hold)
        agent.set_hold(self.cfg, self.fresh(), True, now + 60)
        with mock.patch.object(agent.time, "time", return_value=now + 61):
            self.report()
        self.assertIsNone(self.fresh().hold)
        with self.assertRaises(agent.FrameError):
            agent.set_hold(self.cfg, self.fresh(), True, now - 1)

    def test_only_agents_from_0_5_0_take_holds(self):
        with self.assertRaises(agent.FrameError):
            agent.set_hold(self.cfg, self.fresh(), False)  # no report yet
        for version, ok in ((OLD, False), ("0.5.0", True), ("0.10.1", True), ("0.5.1-dev", True), ("local", False)):
            self.report(agent_version=version)
            self.assertEqual(agent.hand_control(self.cfg, self.fresh()), ok, version)
        self.report(agent_version=OLD)
        page = self.client.get(f"/frames/{self.frame.id}").get_data(as_text=True)
        self.assertNotIn('name="to"', page)
        self.client.post(f"/frames/{self.frame.id}/screen", data={"to": "off"})
        self.assertIsNone(self.fresh().hold)
        self.assertIn("needs agent 0.5.0 or later", self.client.get(f"/frames/{self.frame.id}").get_data(as_text=True))

    def test_the_frame_page_turns_the_screen_off_and_back_to_the_schedule(self):
        self.report(screen={"on": True, "why": "schedule"})
        page = self.client.get(f"/frames/{self.frame.id}").get_data(as_text=True)
        self.assertIn('<input type="hidden" name="to" value="off"><button class="btn ">Turn off</button>', page)
        self.assertIn('<input type="hidden" name="to" value="on"><button class="btn ">Turn on</button>', page)
        self.assertNotIn("Back to schedule", page)
        self.assertIn("Schedule", page)
        self.client.post(f"/frames/{self.frame.id}/screen", data={"to": "off"})
        hold = self.fresh().hold
        self.assertFalse(hold["on"])
        self.assertIn("Turning off once the frame checks in", self.client.get(f"/frames/{self.frame.id}").get_data(as_text=True))
        self.report(screen={"on": False, "why": "hold", "hold": hold["id"]})
        page = self.client.get(f"/frames/{self.frame.id}").get_data(as_text=True)
        self.assertIn("Set by you until you go back to the schedule", page)
        self.assertIn("Back to schedule", page)
        self.client.post(f"/frames/{self.frame.id}/screen", data={"to": "schedule"})
        self.assertIsNone(self.fresh().hold)

    def test_screen_text_says_why(self):
        self.report(screen={"on": True, "why": "schedule"})
        self.assertEqual(agent.screen(self.cfg, self.fresh(), agent.health(self.cfg, self.frame))["text"], "On: schedule")
        self.report(screen={"on": False, "why": "dark"})
        self.assertEqual(agent.screen(self.cfg, self.fresh(), agent.health(self.cfg, self.frame))["text"], "Off: the room is dark")
        hold = agent.set_hold(self.cfg, self.fresh(), False)
        self.report(screen={"on": False, "why": "hold", "hold": hold["id"]})
        frame = self.fresh()
        frame.display["screen_schedule"] = "23:00-07:00"
        registry.update(self.cfg, frame)
        self.assertEqual(agent.screen(self.cfg, self.fresh(), agent.health(self.cfg, self.frame))["text"],
                         "Off: set by you until the schedule switches at " + agent.next_switch({"off": "23:00", "on": "07:00"}, None))
        frame.display.pop("screen_schedule")
        registry.update(self.cfg, frame)
        self.assertEqual(agent.screen(self.cfg, self.fresh(), agent.health(self.cfg, self.frame))["text"],
                         "Off: set by you until you go back to the schedule")

    def test_the_next_switch_is_on_the_frames_clock(self):
        night = {"off": "23:00", "on": "07:00"}
        at = lambda hhmm: datetime(2026, 12, 4, *map(int, hhmm.split(":")), tzinfo=ZoneInfo("Europe/Amsterdam")).timestamp()
        self.assertEqual(agent.next_switch(night, "Europe/Amsterdam", at("12:00")), "23:00")
        self.assertEqual(agent.next_switch(night, "Europe/Amsterdam", at("23:00")), "07:00")  # it switched just now
        self.assertEqual(agent.next_switch(night, "Europe/Amsterdam", at("03:00")), "07:00")
        self.assertEqual(agent.next_switch(night, "America/Chicago", at("12:00")), "07:00")  # 05:00 there
        self.assertEqual(agent._when(at("20:30"), "Europe/Amsterdam", at("12:00")), "20:30")
        self.assertEqual(agent._when(at("20:30") + 86400, "Europe/Amsterdam", at("12:00")), "Dec 05 20:30")

    # The API

    def test_api_sets_and_clears_a_hold(self):
        path = f"/api/v1/frames/{self.frame.id}/screen"
        self.report(agent_version=OLD, screen={"on": True, "why": "schedule"})
        r = self.client.put(path, json={"on": False, "until": None})
        self.assertEqual((r.status_code, r.json["error"]["code"]), (409, "agent_too_old"))
        view = self.client.get(f"/api/v1/frames/{self.frame.id}").json["screen"]
        self.assertEqual(view, {"on": True, "why": "schedule", "text": "On: schedule", "hold": None,
                                "hold_pending": False, "brightness": None, "lux": None, "hand_control": False})
        self.report(screen={"on": True, "why": "schedule"})
        until = int(time.time()) + 3600
        r = self.client.put(path, json={"on": False, "until": until})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertEqual((r.json["screen"]["hold"]["on"], r.json["screen"]["hold"]["until"]), (False, until))
        self.assertTrue(r.json["screen"]["hand_control"])
        self.assertTrue(r.json["screen"]["hold_pending"])  # the frame hasn't reported it yet
        self.assertEqual(self.fresh().hold, r.json["screen"]["hold"])
        self.report(screen={"on": False, "why": "hold", "hold": self.fresh().hold["id"]})
        self.assertFalse(self.client.get(f"/api/v1/frames/{self.frame.id}").json["screen"]["hold_pending"])
        for bad in ({"on": "off"}, {"on": False, "until": "soon"}, {"on": False, "until": True}, {"on": False, "colour": 1}):
            self.assertEqual(self.client.put(path, json=bad).status_code, 400, bad)
        self.assertEqual(self.client.put(path, json={"on": True, "until": 5}).json["error"]["code"], "invalid")
        r = self.client.delete(path)
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(r.json["screen"]["hold"])
        self.assertIsNone(self.fresh().hold)

    def test_api_refuses_frames_without_an_agent(self):
        web_frame = registry.add(self.cfg, "w", "web")
        r = self.client.put(f"/api/v1/frames/{web_frame.id}/screen", json={"on": False})
        self.assertEqual((r.status_code, r.json["error"]["code"]), (409, "no_agent"))
        self.assertIsNone(self.client.get(f"/api/v1/frames/{web_frame.id}").json["screen"])
        self.assertEqual(self.client.put("/api/v1/frames/nope/screen", json={"on": False}).status_code, 404)


class PokeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["DATA_DIR"] = self.tmp.name
        os.environ.pop("WEB_PASSWORD", None)
        self.cfg = config.load()
        web.app.secret_key = b"test"
        self.client = web.app.test_client()
        self.a, self.b = (HandControlTest.kiosk(self, n, ip) for n, ip in (("a", "192.0.2.5"), ("b", "192.0.2.6")))
        for f in (self.a, self.b):
            HandControlTest.report(self, f)

    def tearDown(self):
        for timer in list(agent._pokes.values()):
            timer.cancel()
        agent._pokes.clear()
        self.tmp.cleanup()

    def wait(self):
        for timer in list(agent._pokes.values()):
            timer.join()

    def test_pokes_within_300_ms_go_as_one(self):
        with mock.patch.object(agent.requests, "post") as post:
            for _ in range(3):
                agent.poke(self.cfg, self.a)
            agent.poke(self.cfg, self.b)
            self.assertEqual(post.call_count, 0)  # not straight away
            self.wait()
            self.assertEqual(sorted(c.args[0] for c in post.call_args_list),
                             ["http://192.0.2.5:1993/v1/poke", "http://192.0.2.6:1993/v1/poke"])
            self.assertEqual(post.call_args.kwargs, {"timeout": 2})
            agent.poke(self.cfg, self.a)
            self.wait()
            self.assertEqual(post.call_count, 3)

    def test_a_failed_poke_is_only_logged(self):
        with mock.patch.object(agent.requests, "post", side_effect=agent.requests.ConnectionError("refused")) as post, \
             self.assertLogs("reframe.agent", "DEBUG") as logs:
            agent.poke(self.cfg, self.a)
            self.wait()
        self.assertEqual(post.call_count, 1)
        self.assertIn("refused", logs.output[0])

    def test_frames_without_an_events_port_arent_poked(self):
        for port in (None, True, "1993", 0, 70000):
            HandControlTest.report(self, self.a, events_port=port)
            with mock.patch.object(agent.threading, "Timer") as timer:
                agent.poke(self.cfg, self.a)
            timer.assert_not_called()

    def poked(self, action):
        with mock.patch.object(agent, "poke") as poke:
            action()
        return sorted(c.args[1].name for c in poke.call_args_list)

    def test_reports_dont_poke(self):
        self.assertEqual(self.poked(lambda: HandControlTest.report(self, self.a, screen={"hold_ended": "h-123456"})), [])

    def test_frame_settings_and_renames_poke_that_frame(self):
        self.assertEqual(self.poked(lambda: self.client.post(f"/frames/{self.a.id}", data={"screen_dark_lux": "9"})), ["a"])
        self.assertEqual(self.poked(lambda: self.client.post(f"/frames/{self.a.id}", data={"display_interval": "40"})), ["a"])
        self.assertEqual(self.poked(lambda: self.client.post(f"/frames/{self.a.id}", data={"name": "a2"})), ["a2"])
        self.assertEqual(self.poked(lambda: self.client.post(f"/frames/{self.b.id}", data={"screen_dark_lux": "9"})), ["b"])
        # Nothing new for the agent.
        self.assertEqual(self.poked(lambda: self.client.post(f"/frames/{self.b.id}", data={"screen_dark_lux": "9"})), [])
        self.assertEqual(self.poked(lambda: self.client.patch(f"/api/v1/frames/{self.b.id}",
                                                              json={"settings": {"screen_brightness": 50}})), ["b"])

    def test_defaults_poke_the_frames_they_change(self):
        frame = registry.find(registry.load_all(self.cfg), self.b.id)
        frame.display["screen_dark_lux"] = "7"
        registry.update(self.cfg, frame)
        self.assertEqual(self.poked(lambda: self.client.post("/settings", data={"screen_dark_lux": "12"})), ["a"])
        self.assertEqual(self.poked(lambda: self.client.post("/settings", data={"screen_brightness": "40"})), ["a", "b"])

    def test_holds_poke(self):
        path = f"/api/v1/frames/{self.a.id}/screen"
        self.assertEqual(self.poked(lambda: self.client.put(path, json={"on": False})), ["a"])
        self.assertEqual(self.poked(lambda: self.client.delete(path)), ["a"])
        self.assertEqual(self.poked(lambda: self.client.delete(path)), [])
        self.assertEqual(self.poked(lambda: self.client.post(f"/frames/{self.a.id}/screen", data={"to": "on"})), ["a"])

    def test_screenshot_and_reboot_requests_poke(self):
        self.assertEqual(self.poked(lambda: self.client.post(f"/frames/{self.a.id}/screenshot")), ["a"])
        self.assertEqual(self.poked(lambda: self.client.post(f"/api/v1/frames/{self.b.id}/reboot", json={})), ["b"])

    def test_a_sync_that_changes_a_frames_files_pokes_it(self):
        registry.add(self.cfg, "f", "folder", folder=str(Path(self.tmp.name) / "f"))
        source = FakeSource()
        source.content = {"x": ["1"]}
        self.assertEqual(self.poked(lambda: sync.run(self.cfg, source)), ["a", "b"])
        self.assertEqual(self.poked(lambda: sync.run(self.cfg, source)), [])
        source.content = {"x": ["2"]}
        self.assertEqual(self.poked(lambda: sync.run(self.cfg, source, dry_run=True)), [])
        self.assertEqual(self.poked(lambda: sync.run(self.cfg, source)), ["a", "b"])


if __name__ == "__main__":
    unittest.main()
