"""A Home Assistant frame's shared timeline: slides, where it is, and moving it. Run: python -m unittest"""

import os
import tempfile
import unittest
from unittest import mock

from PIL import Image

from reframe import config, timeline, web
from reframe.frames import registry

DISPLAY = {"interval": 10, "shuffle": False, "layout": "single", "orientation": "auto"}


class SlidesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = __import__("pathlib").Path(self.tmp.name)
        timeline._probed.clear()

    def tearDown(self):
        self.tmp.cleanup()

    def photo(self, name, size=(40, 30)):
        Image.new("RGB", size, "red").save(self.dir / name, "JPEG")
        return {"name": name, "type": "image"}

    def video(self, name):
        (self.dir / name).write_bytes(b"v")
        return {"name": name, "type": "video"}

    def test_photos_in_order_for_their_interval(self):
        media = [self.photo("b.jpg"), self.photo("a.jpg")]
        self.assertEqual(timeline.slides("f-1", self.dir, media, DISPLAY),
                         [{"items": ["a.jpg"], "seconds": 10}, {"items": ["b.jpg"], "seconds": 10}])

    def test_shuffled_the_same_way_every_time_and_stable_as_photos_come(self):
        media = [self.photo(f"{i}.jpg") for i in range(20)]
        shuffle = {**DISPLAY, "shuffle": True}
        first = [s["items"][0] for s in timeline.slides("f-1", self.dir, media, shuffle)]
        self.assertEqual(first, [s["items"][0] for s in timeline.slides("f-1", self.dir, media, shuffle)])
        self.assertNotEqual(first, sorted(first))
        self.assertNotEqual(first, [s["items"][0] for s in timeline.slides("f-2", self.dir, media, shuffle)])
        more = [s["items"][0] for s in timeline.slides("f-1", self.dir, media + [self.photo("new.jpg")], shuffle)]
        self.assertEqual([n for n in more if n != "new.jpg"], first)

    def test_portrait_photos_pair_up_on_a_landscape_frame(self):
        media = [self.photo("a.jpg", (30, 40)), self.photo("b.jpg", (30, 40)), self.photo("c.jpg", (30, 40)),
                 self.photo("d.jpg"), self.photo("e.jpg", (30, 40))]
        pairs = {**DISPLAY, "layout": "pair"}
        self.assertEqual([s["items"] for s in timeline.slides("f", self.dir, media, pairs)],
                         [["a.jpg", "b.jpg"], ["c.jpg"], ["d.jpg"], ["e.jpg"]])
        # On a portrait frame, landscape ones do.
        portrait = {**pairs, "orientation": "portrait"}
        media.append(self.photo("f.jpg"))
        self.assertEqual([s["items"] for s in timeline.slides("f", self.dir, media, portrait)],
                         [["a.jpg"], ["b.jpg"], ["c.jpg"], ["d.jpg"], ["e.jpg"], ["f.jpg"]])
        media.insert(4, self.photo("d2.jpg"))
        self.assertIn(["d.jpg", "d2.jpg"], [s["items"] for s in timeline.slides("f", self.dir, media, portrait)])

    def test_a_video_lasts_as_long_as_it_plays(self):
        media = [self.video("a.mp4"), self.video("b.mp4"), self.video("c.mp4")]
        lengths = {"a.mp4": 12.345, "b.mp4": None, "c.mp4": 3600.0}
        with mock.patch.object(timeline, "_duration", side_effect=lambda p: lengths[p.name]) as probe:
            got = timeline.slides("f", self.dir, media, DISPLAY)
            timeline.slides("f", self.dir, media, DISPLAY)
        self.assertEqual([s["seconds"] for s in got], [12.35, timeline.VIDEO_UNKNOWN_SECONDS, timeline.VIDEO_MAX_SECONDS])
        self.assertEqual(probe.call_count, 3)  # each file once

    def test_position(self):
        slides = [{"items": ["a"], "seconds": 10}, {"items": ["b"], "seconds": 5}]
        self.assertEqual(timeline.position(slides, {"start": 100, "paused_at": None}, 100), (0, 0))
        self.assertEqual(timeline.position(slides, {"start": 100, "paused_at": None}, 112), (1, 2))
        self.assertEqual(timeline.position(slides, {"start": 100, "paused_at": None}, 116), (0, 1))  # around again
        self.assertEqual(timeline.position(slides, {"start": 100, "paused_at": 103}, 500), (0, 3))
        self.assertEqual(timeline.position([], {"start": 100, "paused_at": None}, 116), (0, 0))


class ActTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["DATA_DIR"] = self.tmp.name
        self.cfg = config.load()
        self.frame = registry.add(self.cfg, "Living room", "ha")
        self.slides = [{"items": ["a"], "seconds": 10}, {"items": ["b"], "seconds": 5}, {"items": ["c"], "seconds": 10}]

    def tearDown(self):
        self.tmp.cleanup()

    def where(self, now):
        saved = registry.find(registry.load_all(self.cfg), self.frame.id)
        return timeline.position(self.slides, saved.timeline, now)

    def act(self, action, now):
        return timeline.act(self.cfg, self.frame, action, self.slides, now=now)

    def test_starts_when_first_asked(self):
        with mock.patch.object(timeline.time, "time", return_value=1000.0):
            self.assertEqual(timeline.state(self.cfg, self.frame), {"start": 1000.0, "paused_at": None})
        self.assertEqual(self.where(1012), (1, 2))

    def test_next_and_previous_go_to_a_slide_start(self):
        registry.set_timeline(self.cfg, self.frame, {"start": 1000.0, "paused_at": None})
        self.act("next", 1003)
        self.assertEqual(self.where(1003), (1, 0))
        self.act("next", 1004)
        self.assertEqual(self.where(1004), (2, 0))
        self.act("previous", 1006)
        self.assertEqual(self.where(1006), (1, 0))
        self.act("previous", 1006)
        self.act("previous", 1006)
        self.assertEqual(self.where(1006), (2, 0))  # around the end

    def test_pause_holds_the_spot_and_play_goes_on_from_it(self):
        registry.set_timeline(self.cfg, self.frame, {"start": 1000.0, "paused_at": None})
        self.assertEqual(self.act("pause", 1003), {"start": 1000.0, "paused_at": 1003.0})
        self.act("pause", 1050)  # already paused
        self.assertEqual(self.where(2000), (0, 3))
        self.act("next", 2000)  # moves while paused
        self.assertEqual(self.where(3000), (1, 0))
        self.act("play", 3000)
        self.assertEqual(self.where(3001), (1, 1))
        self.assertEqual(self.act("play", 3002)["paused_at"], None)


class ApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["DATA_DIR"] = self.tmp.name
        os.environ.pop("WEB_PASSWORD", None)
        web._save_password(None)
        self.cfg = config.load()
        web.app.secret_key = b"test"
        self.client = web.app.test_client()
        self.frame = registry.add(self.cfg, "Living room", "ha")
        media = registry.web_media_dir(self.cfg.data_dir, self.frame.id)
        media.mkdir(parents=True)
        for name in ("a.jpg", "b.jpg"):
            Image.new("RGB", (40, 30), "red").save(media / name, "JPEG")

    def tearDown(self):
        self.tmp.cleanup()

    def playlist(self, **kw):
        return self.client.get(f"/api/v1/frames/{self.frame.id}/playlist", **kw)

    def test_the_playlist_has_the_timeline_and_the_clock_outside_the_etag(self):
        first = self.playlist()
        t = first.json["timeline"]
        self.assertEqual(sorted(s["items"] for s in t["slides"]), [["a.jpg"], ["b.jpg"]])
        self.assertIsNone(t["paused_at"])
        self.assertAlmostEqual(t["now"], __import__("time").time(), delta=5)
        self.assertEqual(self.playlist(headers={"If-None-Match": first.headers["ETag"]}).status_code, 304)
        reply = self.client.post(f"/api/v1/frames/{self.frame.id}/slideshow", json={"action": "pause"})
        self.assertEqual(reply.status_code, 202)
        paused = self.playlist(headers={"If-None-Match": first.headers["ETag"]})
        self.assertEqual(paused.status_code, 200)
        self.assertIsNotNone(paused.json["timeline"]["paused_at"])
        view = self.client.get(f"/api/v1/frames/{self.frame.id}").json["slideshow"]
        self.assertEqual((view["control"], view["paused"]), (True, True))
        self.assertEqual(view["timeline"], {k: paused.json["timeline"][k] for k in ("start", "paused_at")})

    def test_next_moves_the_timeline(self):
        start = self.playlist().json["timeline"]["start"]
        self.assertEqual(self.client.post(f"/api/v1/frames/{self.frame.id}/slideshow", json={"action": "next"}).status_code, 202)
        self.assertLess(self.playlist().json["timeline"]["start"], start)

    def test_other_frames_have_no_timeline(self):
        other = registry.add(self.cfg, "Hall", "web")
        self.assertNotIn("timeline", self.client.get(f"/api/v1/frames/{other.id}/playlist").json)
        self.assertNotIn("timeline", self.client.get(f"/api/v1/frames/{other.id}").json["slideshow"])
