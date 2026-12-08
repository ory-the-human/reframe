"""Now showing, and pausing and moving a kiosk's slideshow. Run: python -m unittest"""

import io
import os
import tempfile
import time
import unittest
from unittest import mock

from PIL import Image

from reframe import agent, config, web
from reframe.frames import registry

NEW, OLD = "0.5.0", "0.4.5"


class SlideshowControlTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["DATA_DIR"] = self.tmp.name
        os.environ.pop("WEB_PASSWORD", None)
        web._save_password(None)
        self.cfg = config.load()
        self.frame = registry.add(self.cfg, "k", "cozyla_adb", address="192.0.2.5:5555", key="kkey",
                                  kiosk={"provisioned_at": 1, "start_url": "http://server:1992/show/kkey"})
        agent.ensure_key(self.cfg, self.frame)
        self.web_frame = registry.add(self.cfg, "w", "web")
        web.app.secret_key = b"test"
        self.client = web.app.test_client()
        self.media = registry.web_media_dir(self.cfg.data_dir, self.frame.id)
        self.media.mkdir(parents=True)
        Image.new("RGB", (2000, 1000), "red").save(self.media / "p1.jpg")
        Image.new("RGB", (300, 200), "blue").save(self.media / "p2.jpg")
        (self.media / "v1.mp4").write_bytes(b"not really a video")

    def tearDown(self):
        for timer in list(agent._pokes.values()):
            timer.cancel()
        agent._pokes.clear()
        self.tmp.cleanup()

    def fresh(self):
        return registry.find(registry.load_all(self.cfg), self.frame.id)

    def report(self, **fields):
        body = {"agent_version": NEW, "ip": "192.0.2.5", "events_port": 1993, **fields}
        r = self.client.post("/agent/v1/report", json=body, headers={"Authorization": "Bearer " + self.frame.agent_key})
        self.assertEqual(r.status_code, 200)
        return r.get_json()

    def config(self):
        return self.client.get("/agent/v1/config", headers={"Authorization": "Bearer " + self.frame.agent_key}).get_json()

    def act(self, action, frame=None):
        return self.client.post(f"/api/v1/frames/{(frame or self.frame).id}/slideshow", json={"action": action})

    def view(self, frame=None):
        return self.client.get(f"/api/v1/frames/{(frame or self.frame).id}").get_json()["slideshow"]

    def showing(self, name="p1.jpg", kind="photo", since=1796000000):
        return {"slideshow": {"showing": {"id": name, "kind": kind, "since": since}, "paused": False}}

    # The view

    def test_the_view_has_no_control_for_browser_frames_and_older_agents(self):
        off = {"control": False, "paused": False, "showing": None}
        self.assertEqual(self.view(self.web_frame), off)
        self.assertEqual(self.view(), off)  # no report yet
        self.report(agent_version=OLD, **self.showing())
        self.assertEqual(self.view(), off)
        self.report()
        self.assertEqual(self.view(), {"control": True, "paused": False, "showing": None})
        state = self.client.get("/api/v1/state").get_json()
        self.assertEqual({f["name"]: f["slideshow"]["control"] for f in state["frames"]}, {"k": True, "w": False})

    def test_the_view_shows_what_the_frame_reports(self):
        self.report(**self.showing())
        self.assertEqual(self.view()["showing"], {"id": "p1.jpg", "kind": "photo", "since": 1796000000,
                                                  "url": f"/api/v1/frames/{self.frame.id}/showing"})
        for bad in ({"id": "../x", "kind": "photo"}, {"id": "p1.jpg", "kind": "slide"}, {"id": 3, "kind": "photo"}, "p1.jpg", None):
            self.report(slideshow={"showing": bad, "paused": False})
            self.assertIsNone(self.view()["showing"], bad)

    # Pause

    def test_pause_is_kept_in_the_agent_config(self):
        self.report()
        before = self.config()
        self.assertEqual(before["slideshow"], {"paused": False})
        with mock.patch.object(agent, "poke") as poke:
            r = self.act("pause")
        self.assertEqual(r.status_code, 202, r.get_data(as_text=True))
        self.assertEqual([c.args[1].id for c in poke.call_args_list], [self.frame.id])  # the config changed
        paused = self.config()
        self.assertEqual(paused["slideshow"], {"paused": True})
        self.assertNotEqual(paused["version"], before["version"])
        self.assertTrue(self.fresh().paused)
        self.assertTrue(self.view()["paused"])
        self.assertEqual(self.act("pause").status_code, 202)  # again: no change
        self.assertEqual(self.config()["version"], paused["version"])
        self.assertEqual(self.act("play").status_code, 202)
        self.assertEqual(self.config(), before)
        self.assertFalse(self.view()["paused"])

    def test_pause_doesnt_undo_other_edits(self):
        self.report()
        stale = self.fresh()
        self.client.patch(f"/api/v1/frames/{self.frame.id}", json={"name": "Kitchen"})
        agent.slideshow_action(self.cfg, stale, "pause")
        self.assertEqual((self.fresh().name, self.fresh().paused), ("Kitchen", True))

    # Next and previous

    def test_next_and_previous_go_out_once_in_the_report_reply(self):
        self.report()
        with mock.patch.object(agent, "poke") as poke:
            self.assertEqual(self.act("next").status_code, 202)
            self.assertEqual(self.act("previous").status_code, 202)
        self.assertEqual(len(poke.call_args_list), 2)
        reply = self.report()
        actions = reply["slideshow_actions"]
        self.assertEqual([a["action"] for a in actions], ["next", "previous"])
        self.assertRegex(actions[0]["id"], r"^a-[0-9a-f]{6}$")
        self.assertNotEqual(actions[0]["id"], actions[1]["id"])
        self.assertEqual(set(actions[0]), {"id", "action"})
        self.assertNotIn("slideshow_actions", self.report())
        self.assertEqual(self.config()["slideshow"], {"paused": False})  # not in the config

    def test_next_and_previous_the_frame_didnt_fetch_in_time_are_dropped(self):
        self.report()
        now = time.time()
        with mock.patch.object(agent, "poke"):
            self.act("next")
        with mock.patch.object(agent.time, "time", return_value=now + agent.ACTION_SECONDS + 1):
            self.assertNotIn("slideshow_actions", self.report())

    def test_the_web_page_pauses_and_moves_the_slideshow(self):
        self.report(**self.showing())
        page = self.client.get(f"/frames/{self.frame.id}").get_data(as_text=True)
        for label in ("Previous", "Pause", "Next"):
            self.assertIn(f">{label}</button>", page)
        self.assertIn(f"/frames/{self.frame.id}/showing.jpg?t=1796000000", page)
        with mock.patch.object(agent, "poke") as poke:
            r = self.client.post(f"/frames/{self.frame.id}/slideshow", data={"action": "pause"})
            self.assertEqual(r.status_code, 302)
            self.client.post(f"/frames/{self.frame.id}/slideshow", data={"action": "next"})
        self.assertEqual(len(poke.call_args_list), 2)
        self.assertTrue(self.fresh().paused)
        self.assertIn(">Play</button>", self.client.get(f"/frames/{self.frame.id}").get_data(as_text=True))
        self.assertEqual([a["action"] for a in self.report()["slideshow_actions"]], ["next"])
        self.assertEqual(self.client.post(f"/frames/{self.frame.id}/slideshow", data={"action": "skip"}).status_code, 400)
        web_page = self.client.get(f"/frames/{self.web_frame.id}").get_data(as_text=True)
        self.assertNotIn(">Pause</button>", web_page)

    # Errors

    def test_frames_that_cant_get_409_and_bad_actions_400(self):
        r = self.act("pause", self.web_frame)
        self.assertEqual((r.status_code, r.json["error"]["code"]), (409, "no_control"))
        self.assertEqual(self.act("next").json["error"]["code"], "no_control")  # no report yet
        self.report(agent_version=OLD)
        self.assertEqual(self.act("next").status_code, 409)
        self.report()
        for bad in ("skip", None, 3, ["next"]):
            r = self.act(bad)
            self.assertEqual((r.status_code, r.json["error"]["code"]), (400, "bad_request"), bad)
        r = self.client.post(f"/api/v1/frames/{self.frame.id}/slideshow", json={"action": "next", "extra": 1})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.client.post("/api/v1/frames/nope/slideshow", json={"action": "next"}).status_code, 404)

    # The image on screen

    def test_showing_serves_a_jpeg_of_the_photo_with_an_etag(self):
        path = f"/api/v1/frames/{self.frame.id}/showing"
        self.report()
        self.assertEqual(self.client.get(path).json["error"]["code"], "not_found")
        self.report(**self.showing("p1.jpg"))
        r = self.client.get(path)
        self.assertEqual((r.status_code, r.mimetype), (200, "image/jpeg"))
        etag = r.headers["ETag"]
        with Image.open(io.BytesIO(r.data)) as img:
            self.assertEqual(img.size, (1280, 640))
        self.assertEqual(self.client.get(path, headers={"If-None-Match": etag}).status_code, 304)
        self.report(**self.showing("p2.jpg"))
        r = self.client.get(path)
        self.assertNotEqual(r.headers["ETag"], etag)
        with Image.open(io.BytesIO(r.data)) as img:
            self.assertEqual(img.size, (300, 200))  # never made bigger
        self.report(**self.showing("gone.jpg"))
        self.assertEqual(self.client.get(path).status_code, 404)
        self.assertEqual(self.client.get(f"/frames/{self.frame.id}/showing.jpg").status_code, 404)

    def test_showing_a_video_serves_a_still(self):
        def still(src, dest, max_px):
            self.assertEqual((src.name, max_px), ("v1.mp4", 1280))
            Image.new("RGB", (640, 360), "green").save(dest, "JPEG")

        self.report(**self.showing("v1.mp4", "video"))
        with mock.patch.object(web.video, "still", side_effect=still) as made:
            r = self.client.get(f"/api/v1/frames/{self.frame.id}/showing")
            self.assertEqual((r.status_code, r.mimetype), (200, "image/jpeg"))
            self.client.get(f"/frames/{self.frame.id}/showing.jpg")
        self.assertEqual(made.call_count, 1)  # kept
        self.report(**self.showing("p1.jpg"))
        with mock.patch.object(web.video, "still", side_effect=RuntimeError("ffmpeg isn't installed")):
            self.report(**self.showing("v1.mp4", "video"))
            (self.media / "v1.mp4").touch()
            os.utime(self.media / "v1.mp4", (time.time() + 10, time.time() + 10))
            self.assertEqual(self.client.get(f"/api/v1/frames/{self.frame.id}/showing").status_code, 404)

    # Reports

    def test_frequent_reports_keep_one_history_sample_a_minute(self):
        now = time.time()
        for dt in (0, 15, 30, 60, 75):
            with mock.patch.object(agent.time, "time", return_value=now + dt):
                self.report()
        self.assertEqual([s["t"] - int(now) for s in agent.load(self.cfg, self.frame.id)["history"]], [0, 60])


if __name__ == "__main__":
    unittest.main()
