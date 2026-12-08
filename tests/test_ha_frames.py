"""Home Assistant frames: the `ha` kind, cards checking in, and the slideshow through the API. Run: python -m unittest"""

import hashlib
import os
import tempfile
import unittest
from base64 import b64encode
from pathlib import Path
from unittest import mock

from PIL import Image

from reframe import api, config, sync, tokens, viewers, web
from reframe.frames import registry
from reframe.sources import local


class HaFrameTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["DATA_DIR"] = self.tmp.name
        os.environ.pop("WEB_PASSWORD", None)
        web._save_password(None)
        self.cfg = config.load()
        self.a, self.b = (local.add(self.cfg, n) for n in "AB")
        web.app.secret_key = b"test"
        web._pending.clear()
        web._pending_frames.clear()
        api._ambient_albums.clear()
        viewers._seen.clear()
        self.client = web.app.test_client()

    def tearDown(self):
        viewers._seen.clear()
        self.tmp.cleanup()

    def post(self, path, body=None):
        return self.client.post("/api/v1" + path, json=body or {})

    def get(self, path, **kw):
        return self.client.get("/api/v1" + path, **kw)

    def add(self, name="Living room", **body):
        reply = self.post("/frames", {"kind": "ha", "name": name, **body})
        self.assertEqual(reply.status_code, 201, reply.get_data(as_text=True))
        return reply.json

    def check_in(self, frame_id, viewer="card-1", showing=None):
        return self.post(f"/frames/{frame_id}/viewers", {"viewer": viewer, "showing": showing})

    def assert_error(self, reply, status, code):
        self.assertEqual(reply.status_code, status, reply.get_data(as_text=True))
        self.assertEqual(reply.json["error"]["code"], code)

    def media(self, frame_id):
        path = registry.web_media_dir(self.cfg.data_dir, frame_id)
        path.mkdir(parents=True, exist_ok=True)
        return path

    # The kind

    def test_a_home_assistant_frame_is_a_slideshow_without_a_link_screen_or_agent(self):
        f = self.add()
        self.assertEqual((f["kind"], f["kind_label"], f["kiosk"], f["every_album"]), ("ha", "Home Assistant", False, True))
        self.assertEqual((f["slideshow_url"], f["screen"], f["agent"], f["screenshot"]), (None, None, None, None))
        self.assertEqual(f["viewers"], {"count": 0, "last_seen": None})
        self.assertEqual(f["status"], {"state": "off", "text": "Not on screen"})
        self.assertEqual(f["slideshow"], {"control": True, "paused": False, "showing": None,
                                          "timeline": {"start": mock.ANY, "paused_at": None}})
        self.assertIn("display_interval", f["settings"])
        self.assertIn("photo_size", f["settings"])
        self.assertFalse([k for k in f["settings"] if k.startswith("screen_") or k in ("display_sound", "display_volume")])
        saved = registry.find(registry.load_all(self.cfg), f["id"])
        self.assertEqual((saved.key, saved.target), ("", "Home Assistant dashboard"))
        self.assertIsInstance(web.frames.build(self.cfg, saved), web.frames.WebFrame)
        self.assertIsNone(registry.by_key(registry.load_all(self.cfg), ""))
        # Other frames have no viewers.
        other = self.post("/frames", {"kind": "web", "name": "Hall"}).json
        self.assertIsNone(other["viewers"])
        self.assertTrue(other["slideshow_url"])

    def test_a_home_assistant_frame_gets_its_photos_like_a_browser_frame(self):
        f = self.add(albums=[self.a["id"]])
        Image.new("RGB", (40, 30), "red").save(local.album_dir(self.cfg, self.a["id"]) / "a.jpg", "JPEG")
        Image.new("RGB", (40, 30), "blue").save(local.album_dir(self.cfg, self.b["id"]) / "b.jpg", "JPEG")
        summary = sync.run(self.cfg)
        self.assertEqual(summary["frames"][0]["albums"][0]["added"], 1)
        self.assertEqual(len(list(self.media(f["id"]).iterdir())), 1)
        self.assertEqual(self.get(f"/frames/{f['id']}").json["status"], {"state": "off", "text": "Not on screen"})

    def test_a_sync_problem_still_shows(self):
        f = self.add()
        frame = registry.find(registry.load_all(self.cfg), f["id"])
        viewers.check_in(f["id"], "c", None)
        synced = {"error": "disk full", "albums": []}
        self.assertEqual(web._frame_status(frame, None, synced), ("error", "Sync failed"))
        self.assertEqual(web._frame_status(frame, None, None), ("ok", "Showing on 1 screen"))

    # Creating with albums

    def test_frames_are_created_with_their_albums(self):
        f = self.add(albums=[self.b["id"], self.a["id"], self.b["id"]])
        self.assertEqual(f["albums"], [self.b, self.a])
        hall = self.post("/frames", {"kind": "web", "name": "Hall", "albums": [self.a["id"]]}).json
        self.assertEqual(hall["albums"], [self.a])
        every = self.add("Kitchen")
        self.assertTrue(every["every_album"])
        # Each new frame gets its own sync, not one of its albums on every frame.
        self.assertEqual(set(web._pending_frames), {f["id"], hall["id"], every["id"]})
        self.assertEqual(web._pending, {})

    def test_bad_albums_add_no_frame(self):
        self.assert_error(self.post("/frames", {"kind": "ha", "name": "x", "albums": ["nope"]}), 404, "not_found")
        for albums in ([], "A", [1], None):
            self.assert_error(self.post("/frames", {"kind": "ha", "name": "x", "albums": albums}), 400, "bad_request")
        with mock.patch.object(web, "_album_choices", return_value=([], "offline")):
            self.assert_error(self.post("/frames", {"kind": "ha", "name": "x", "albums": [self.a["id"]]}), 409, "conflict")
        self.assertEqual(registry.load_all(self.cfg), [])

    # Viewers

    def test_cards_check_in_and_count_for_three_minutes(self):
        f = self.add()
        photo = {"id": "p1.jpg", "kind": "photo", "since": 1796000000}
        with mock.patch.object(viewers.time, "time", return_value=1796000000.0):
            self.assertEqual(self.check_in(f["id"], "card-1", photo).status_code, 204)
            view = self.get(f"/frames/{f['id']}").json
        self.assertEqual(view["viewers"], {"count": 1, "last_seen": 1796000000})
        self.assertEqual(view["status"], {"state": "ok", "text": "Showing on 1 screen"})
        self.assertEqual(view["slideshow"]["showing"], {**photo, "url": f"/api/v1/frames/{f['id']}/showing"})
        video = {"id": "v1.mp4", "kind": "video", "since": 1796000060}
        with mock.patch.object(viewers.time, "time", return_value=1796000060.0):
            self.check_in(f["id"], "card-2", video)
            view = self.get(f"/frames/{f['id']}").json
        self.assertEqual(view["viewers"], {"count": 2, "last_seen": 1796000060})
        self.assertEqual(view["status"]["text"], "Showing on 2 screens")
        self.assertEqual(view["slideshow"]["showing"]["id"], "v1.mp4")  # the latest card's
        with mock.patch.object(viewers.time, "time", return_value=1796000000.0 + 181):
            view = self.get(f"/frames/{f['id']}").json
        self.assertEqual(view["viewers"]["count"], 1)
        with mock.patch.object(viewers.time, "time", return_value=1796000060.0 + 181):
            view = self.get("/state").json["frames"][0]
        self.assertEqual(view["viewers"], {"count": 0, "last_seen": 1796000060})
        self.assertEqual(view["status"], {"state": "off", "text": "Not on screen"})
        self.assertIsNone(view["slideshow"]["showing"])

    def test_a_card_counts_once_and_may_show_nothing_yet(self):
        f = self.add()
        self.check_in(f["id"], "card-1", {"id": "a.jpg", "kind": "photo", "since": 1796000000})
        self.check_in(f["id"], "card-1", None)
        view = self.get(f"/frames/{f['id']}").json
        self.assertEqual(view["viewers"]["count"], 1)
        self.assertIsNone(view["slideshow"]["showing"])
        self.assertEqual(self.post(f"/frames/{f['id']}/viewers", {"viewer": "card-2"}).status_code, 204)

    def test_check_ins_are_checked(self):
        f = self.add()
        web_frame = self.post("/frames", {"kind": "web", "name": "Hall"}).json
        self.assert_error(self.check_in(web_frame["id"]), 409, "not_ha")
        self.assert_error(self.check_in("nope"), 404, "not_found")
        for viewer in ("", "x" * 65, "a b", "a/b", 7, None):
            self.assert_error(self.check_in(f["id"], viewer), 400, "bad_request")
        for showing in ({"id": "a.jpg", "kind": "gif", "since": 1}, {"id": "", "kind": "photo", "since": 1},
                        {"id": "../a.jpg", "kind": "photo", "since": 1}, {"id": "a.jpg", "kind": "photo"},
                        {"id": "a.jpg", "kind": "photo", "since": True}, {"id": "a.jpg", "kind": "photo", "since": 1, "x": 1}, "a.jpg"):
            self.assert_error(self.check_in(f["id"], "c", showing), 400, "bad_request")
        self.assert_error(self.post(f"/frames/{f['id']}/viewers", {"viewer": "c", "other": 1}), 400, "bad_request")
        self.assertEqual(self.get(f"/frames/{f['id']}").json["viewers"]["count"], 0)
        # A card whose clock is wrong: the server's time.
        with mock.patch.object(viewers.time, "time", return_value=1796000000.0):
            self.check_in(f["id"], "c", {"id": "a.jpg", "kind": "photo", "since": 5})
        self.assertEqual(viewers.view(f["id"], now=1796000000.0)["showing"]["since"], 1796000000)

    def test_now_showing_is_a_picture_of_what_the_cards_show(self):
        f = self.add()
        Image.new("RGB", (2000, 1000), "red").save(self.media(f["id"]) / "p1.jpg")
        self.assertEqual(self.get(f"/frames/{f['id']}/showing").status_code, 404)
        self.check_in(f["id"], "c", {"id": "p1.jpg", "kind": "photo", "since": 1796000000})
        reply = self.get(f"/frames/{f['id']}/showing")
        self.assertEqual((reply.status_code, reply.mimetype), (200, "image/jpeg"))

    def test_viewers_are_forgotten_with_the_frame(self):
        f = self.add()
        self.check_in(f["id"])
        self.assertEqual(self.client.delete(f"/api/v1/frames/{f['id']}").status_code, 204)
        self.assertNotIn(f["id"], viewers._seen)

    def test_many_cards_are_capped(self):
        for i in range(viewers.MAX_VIEWERS + 5):
            viewers.check_in("f-1", f"c{i}", None, now=1796000000.0 + i)
        self.assertEqual(len(viewers._seen["f-1"]), viewers.MAX_VIEWERS)
        self.assertNotIn("c0", viewers._seen["f-1"])

    # Playlist and media through the API

    def test_the_playlist_is_the_slideshow_pages(self):
        f = self.add()
        Image.new("RGB", (40, 30), "red").save(self.media(f["id"]) / "a.jpg")
        (self.media(f["id"]) / "v.mp4").write_bytes(b"video")
        reply = self.get(f"/frames/{f['id']}/playlist")
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply.json["page_version"], web.PAGE_VERSION)
        self.assertEqual(reply.json["display"]["interval"], 15)
        self.assertEqual([(i["name"], i["type"]) for i in reply.json["items"]], [("a.jpg", "image"), ("v.mp4", "video")])
        again = self.get(f"/frames/{f['id']}/playlist", headers={"If-None-Match": reply.headers["ETag"]})
        self.assertEqual(again.status_code, 304)
        hall = registry.add(self.cfg, "Hall", "web")
        page = self.client.get(f"/show/{hall.key}/playlist").json
        self.assertEqual(self.get(f"/frames/{hall.id}/playlist").json, page)
        folder = registry.add(self.cfg, "Share", "folder", folder="/frame")
        self.assert_error(self.get(f"/frames/{folder.id}/playlist"), 409, "no_slideshow")
        self.assert_error(self.get("/frames/nope/playlist"), 404, "not_found")

    def test_media_with_ranges(self):
        f = self.add()
        (self.media(f["id"]) / "v.mp4").write_bytes(b"0123456789")
        whole = self.get(f"/frames/{f['id']}/media/v.mp4")
        self.assertEqual((whole.status_code, whole.data, whole.mimetype), (200, b"0123456789", "video/mp4"))
        self.assertTrue(whole.headers["ETag"])
        self.assertEqual(whole.headers["Accept-Ranges"], "bytes")
        part = self.get(f"/frames/{f['id']}/media/v.mp4", headers={"Range": "bytes=2-5"})
        self.assertEqual((part.status_code, part.data, part.headers["Content-Range"]), (206, b"2345", "bytes 2-5/10"))
        same = self.get(f"/frames/{f['id']}/media/v.mp4", headers={"If-None-Match": whole.headers["ETag"]})
        self.assertEqual(same.status_code, 304)
        self.assert_error(self.get(f"/frames/{f['id']}/media/missing.jpg"), 404, "not_found")
        self.assertEqual(self.get(f"/frames/{f['id']}/media/..%2Fframes.json").status_code, 404)
        folder = registry.add(self.cfg, "Share", "folder", folder="/frame")
        self.assert_error(self.get(f"/frames/{folder.id}/media/v.mp4"), 409, "no_slideshow")

    def test_playlist_and_media_need_the_api_token_or_password(self):
        f = self.add()
        (self.media(f["id"]) / "v.mp4").write_bytes(b"0123456789")
        token = tokens.create(self.cfg, "ha")
        os.environ["WEB_PASSWORD"] = "pw"
        try:
            for path in ("playlist", "media/v.mp4"):
                self.assert_error(self.get(f"/frames/{f['id']}/{path}"), 401, "unauthorized")
                self.assert_error(self.get(f"/frames/{f['id']}/{path}", headers={"Authorization": "Bearer nope"}), 401, "unauthorized")
                self.assertEqual(self.get(f"/frames/{f['id']}/{path}", headers={"Authorization": "Bearer " + token}).status_code, 200)
                basic = "Basic " + b64encode(b"x:pw").decode()
                self.assertEqual(self.get(f"/frames/{f['id']}/{path}", headers={"Authorization": basic}).status_code, 200)
            check_in = self.client.post(f"/api/v1/frames/{f['id']}/viewers", json={"viewer": "c", "showing": None},
                                        headers={"Authorization": "Bearer " + token})
            self.assertEqual(check_in.status_code, 204)
        finally:
            os.environ.pop("WEB_PASSWORD")

    # The engine

    def test_the_engine_is_served_without_a_password(self):
        os.environ["WEB_PASSWORD"] = "pw"
        try:
            reply = self.client.get(f"/static/slideshow-engine.js?v={web.PAGE_VERSION}")
        finally:
            os.environ.pop("WEB_PASSWORD")
        self.assertEqual(reply.status_code, 200)
        self.assertIn("javascript", reply.mimetype)
        source = reply.get_data(as_text=True)
        self.assertIn("function start(root, options)", source)
        self.assertTrue(source.endswith("export { start };\n"))

    def test_the_page_and_the_agents_copy_carry_the_engine_inline(self):
        hall = registry.add(self.cfg, "Hall", "web")
        page = self.client.get(f"/show/{hall.key}").get_data(as_text=True)
        self.assertIn("function start(root, options)", page)
        self.assertNotIn("export {", page)
        self.assertNotIn("/static/", page)  # the agent's offline copy has no server to ask
        self.assertEqual(page.count("</script>"), 1)
        engine = Path(web.__file__).parent / "static" / "slideshow-engine.js"
        html = Path(web.__file__).parent / "templates" / "slideshow.html"
        self.assertEqual(web.PAGE_VERSION, hashlib.sha256(html.read_bytes() + engine.read_bytes()).hexdigest()[:12])

    def test_an_engine_that_cant_be_inlined_is_caught(self):
        for bad in ("var a;\n", "var a = '</script>';\nexport { start };\n", "import x from 'y';\nexport { start };\n"):
            with mock.patch.object(Path, "read_text", return_value=bad):
                with self.assertRaises(RuntimeError):
                    web._engine_script()

    # The web UI

    def test_adding_one_on_the_add_frame_page_with_an_album(self):
        page = self.client.get("/frames/new?kind=ha").get_data(as_text=True)
        self.assertIn('name="album"', page)
        self.assertIn("Every album", page)
        reply = self.client.post("/frames/new", data={"kind": "ha", "name": "Den", "album": self.b["id"]})
        self.assertEqual(reply.status_code, 302)
        [frame] = registry.load_all(self.cfg)
        self.assertEqual((frame.kind, frame.albums), ("ha", [self.b]))
        self.client.post("/frames/new", data={"kind": "ha", "name": "Hall", "album": ""})
        self.assertEqual(registry.find(registry.load_all(self.cfg), "Hall").albums, [])
        # Other kinds don't take an album here.
        self.client.post("/frames/new", data={"kind": "web", "name": "Web", "album": self.a["id"]})
        self.assertEqual(registry.find(registry.load_all(self.cfg), "Web").albums, [])

    def test_its_page_says_where_its_shown_and_how_to_add_the_card(self):
        f = self.add()
        page = self.client.get(f"/frames/{f['id']}").get_data(as_text=True)
        self.assertIn("Not on screen", page)
        self.assertIn("Shown once a dashboard shows it", page)
        self.assertIn("reframe frame", page)
        self.assertNotIn("Slideshow link", page)
        self.assertNotIn("Turn off at night", page)
        Image.new("RGB", (40, 30), "red").save(self.media(f["id"]) / "p1.jpg")
        self.check_in(f["id"], "b", None)
        self.check_in(f["id"], "a", {"id": "p1.jpg", "kind": "photo", "since": 1796000000})
        page = self.client.get(f"/frames/{f['id']}").get_data(as_text=True)
        self.assertIn("Showing on 2 screens", page)
        self.assertIn(f"/frames/{f['id']}/showing.jpg", page)
        self.assertIn('value="next"', page)
        # Next on the page moves the timeline every card follows.
        start = registry.find(registry.load_all(self.cfg), f["id"]).timeline["start"]
        self.client.post(f"/frames/{f['id']}/slideshow", data={"action": "next"})
        self.assertLess(registry.find(registry.load_all(self.cfg), f["id"]).timeline["start"], start)


if __name__ == "__main__":
    unittest.main()
