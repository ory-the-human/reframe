"""The web UI's album picking on frame and album pages. Run: python -m unittest"""

import io
import os
import tempfile
import unittest
from base64 import b64encode
from unittest import mock

from PIL import Image

from reframe import config, web
from reframe.frames import registry
from reframe.sources import local


class WebTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["DATA_DIR"] = self.tmp.name
        os.environ.pop("WEB_PASSWORD", None)
        web._save_password(None)
        self.cfg = config.load()
        self.a, self.b, self.c = (local.add(self.cfg, n) for n in "ABC")
        web.app.secret_key = b"test"
        self.client = web.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def albums(self, frame):
        return [a["id"] for a in registry.find(registry.load_all(self.cfg), frame.id).albums]

    def toggle(self, frame, album, on):
        return self.client.post(f"/frames/{frame.id}/albums", data={"album": album["id"], "show": ["no", "yes"] if on else ["no"]})

    def test_turning_an_album_off_on_an_every_album_frame_lists_the_others(self):
        every = registry.add(self.cfg, "every", "web")
        self.toggle(every, self.b, False)
        self.assertEqual(self.albums(every), [self.a["id"], self.c["id"]])
        self.toggle(every, self.b, True)
        self.assertEqual(self.albums(every), [self.a["id"], self.c["id"], self.b["id"]])

    def test_a_frames_only_album_cant_be_turned_off_and_every_clears_the_list(self):
        only = registry.add(self.cfg, "only", "web", albums=[self.b])
        self.toggle(only, self.b, False)
        self.assertEqual(self.albums(only), [self.b["id"]])  # empty would mean every album
        self.client.post(f"/frames/{only.id}/albums", data={"every": ["no", "yes"]})
        self.assertEqual(self.albums(only), [])

    def test_saving_frame_settings_keeps_its_albums(self):
        frame = registry.add(self.cfg, "f", "web", albums=[self.a])
        self.client.post(f"/frames/{frame.id}", data={"kind": "web", "name": "renamed"})
        self.assertEqual(self.albums(frame), [self.a["id"]])

    def test_frame_settings_save_only_what_the_form_carries_and_differs_from_the_default(self):
        frame = registry.add(self.cfg, "f", "web", display={"display_layout": "single"})
        self.client.post(f"/frames/{frame.id}", data={"display_interval": "20", "display_shuffle": ["no"], "display_date": ["no", "yes"]})
        saved = registry.find(registry.load_all(self.cfg), frame.id).display
        self.assertEqual(saved, {"display_layout": "single", "display_interval": "20", "display_shuffle": "no"})
        self.client.post(f"/frames/{frame.id}", data={"display_interval": "1"})
        self.assertEqual(registry.find(registry.load_all(self.cfg), frame.id).display["display_interval"], "20")

    def test_frame_settings_reach_the_slideshow_and_agent_unchanged(self):
        frame = registry.add(self.cfg, "f", "cozyla_adb", address="x:5555", display={"screen_schedule": "20:30-08:00", "display_sound": "yes"})
        self.assertEqual(registry.display_for(self.cfg, frame), {"interval": 15, "volume": 50, "layout": "pair", "orientation": "auto",
                                                                 "shuffle": True, "fill": "blur", "date": True, "sound": True})
        self.assertEqual(registry.screen_for(self.cfg, frame), {"schedule": {"off": "20:30", "on": "08:00"}, "dark": True, "dark_lux": 5, "dark_seconds": 30, "brightness": None})
        self.assertTrue(registry.converts_videos(self.cfg, frame))

    def test_thumbnails_only_from_the_media_folders(self):
        folder = local.album_dir(self.cfg, self.a["id"])
        folder.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (600, 400), "red").save(folder / "p.jpg")
        reply = self.client.get(f"/thumb/albums/{self.a['id']}/p.jpg")
        self.assertEqual((reply.status_code, reply.mimetype, Image.open(io.BytesIO(reply.data)).size), (200, "image/jpeg", (240, 160)))
        for rel in ("web_secret", f"albums/{self.a['id']}/../../web_secret"):
            self.assertEqual(self.client.get(f"/thumb/{rel}").status_code, 404, rel)

    def test_album_sync_and_automatic_syncs_after_album_changes(self):
        frame = registry.add(self.cfg, "f", "web", albums=[self.a])
        with mock.patch.object(web.threading, "Thread") as thread:
            r = self.client.post(f"/albums/{self.b['id']}/sync")
        self.assertEqual(r.headers["Location"], f"/albums/{self.b['id']}")
        self.assertEqual(thread.call_args.kwargs["args"], ("album", self.b["id"]))
        web._pending.clear()
        self.toggle(frame, self.b, True)
        self.assertEqual(list(web._pending), [self.b["id"]])
        web._pending[self.b["id"]] = 0
        web._last_sync = 1e12  # no full sync due
        with mock.patch.object(web, "_run_sync", return_value=False) as run:
            config.save_settings({"sync_minutes": "0"})
            web._tick()
            run.assert_not_called()  # automatic sync off
            config.save_settings({"sync_minutes": "60"})
            web._tick()
            run.assert_called_once_with("album changed", self.b["id"])
            self.assertIn(self.b["id"], web._pending)  # busy: kept for the next tick
            run.return_value = True
            web._tick()
        self.assertEqual(web._pending, {})

    def test_a_new_frame_syncs_even_with_automatic_syncs_off(self):
        config.save_settings({"sync_minutes": "0"})
        web._pending_frames.clear()
        r = self.client.post("/frames/new?kind=web", data={"name": "Hall"})
        frame = registry.load_all(self.cfg)[-1]
        self.assertEqual(r.status_code, 302)
        self.assertEqual(list(web._pending_frames), [frame.id])
        with mock.patch.object(web, "_run_sync", return_value=False) as run:
            web._tick()
            run.assert_called_once_with("new frame", frame=frame.id)
            self.assertIn(frame.id, web._pending_frames)  # busy: kept for the next tick
            run.return_value = True
            web._tick()
        self.assertEqual(web._pending_frames, {})

    def test_adding_a_cozyla_frame_sets_it_up_as_a_kiosk(self):
        def add(name):
            return self.client.post("/frames/new", data={"kind": "kiosk", "name": name, "address": "10.0.0.9"})

        self.assertNotIn(b"Location", add("x").data)  # no address frames can reach: refused
        self.assertEqual(registry.load_all(self.cfg), [])
        config.save_settings({"public_url": "http://10.0.0.2:1992"})
        inline = lambda target, args, daemon: mock.Mock(start=lambda: target(*args))
        with mock.patch.object(web.threading, "Thread", side_effect=inline), \
             mock.patch.object(web.kiosk, "provision", return_value={"provisioned_at": 1}) as provision:
            r = add("ok")
            provision.side_effect = web.frames.FrameError("could not connect")
            add("bad")
        ok, bad = registry.load_all(self.cfg)
        self.assertEqual(r.headers["Location"], f"/frames/{ok.id}")
        self.assertEqual((ok.kind, ok.address, ok.is_kiosk), ("cozyla_adb", "10.0.0.9:5555", True))
        self.assertEqual(provision.call_args.args[3], "http://10.0.0.2:1992")
        self.assertEqual(bad.kiosk, {})
        page = self.client.get(f"/frames/{bad.id}").data
        self.assertIn(b"could not connect", page)
        self.assertIn(b"Set up as kiosk", page)

    def test_pages_render(self):
        frame = registry.add(self.cfg, "f", "web", albums=[self.a])
        adb = registry.add(self.cfg, "g", "cozyla_adb", address="x:5555")
        for path in ("/", "/settings", f"/frames/{frame.id}", f"/frames/{adb.id}", "/frames/new", "/frames/new?kind=cozyla_adb", f"/albums/{self.a['id']}"):
            self.assertEqual(self.client.get(path).status_code, 200, path)

    def test_nav_highlights_the_current_frame_under_a_prefix(self):
        frame, _ = registry.add(self.cfg, "f", "web"), registry.add(self.cfg, "g", "web")
        page = self.client.get(f"/frames/{frame.id}", base_url="http://localhost/x").get_data(as_text=True)
        self.assertEqual(page.count('class="item on"'), 1)
        self.assertIn(f'class="item on" href="/x/frames/{frame.id}"', page)

    def test_old_album_data_without_a_service_still_loads(self):
        from reframe.sources import get_source, share_link
        share_link._save(self.cfg, [{"id": "AF1Qip", "name": "Trip", "url": "https://photos.app.goo.gl/x", "key": "k"}])
        self.assertEqual({a.id: a.service for a in get_source(self.cfg).albums()},
                         {"AF1Qip": "share_link", **{x["id"]: "local" for x in (self.a, self.b, self.c)}})
        page = self.client.get("/").get_data(as_text=True)
        for text in ("Google Photos album (link)", "Local album", "Link external album…", "Add local album…",
                     '<option value="immich" disabled>', '<option value="google_signin" disabled>'):
            self.assertIn(text, page)
        self.assertNotIn("Photo source", self.client.get("/settings").get_data(as_text=True))
        self.assertEqual(self.client.post("/albums/add", data={"service": "immich", "url": "x"}).status_code, 302)
        self.assertEqual(len(share_link.saved_albums(self.cfg)), 1)


class AuthTest(unittest.TestCase):
    PAGE = {"Accept": "text/html"}
    tearDown = WebTest.tearDown

    def setUp(self):
        WebTest.setUp(self)
        os.environ["WEB_PASSWORD"] = "pw"
        self.addCleanup(os.environ.pop, "WEB_PASSWORD", None)
        self.thumb = f"/thumb/albums/{self.a['id']}/p.jpg"

    def test_page_loads_go_to_the_login_page_and_other_requests_get_a_bare_401(self):
        reply = self.client.get("/settings?x=1", headers=self.PAGE)
        self.assertEqual((reply.status_code, reply.location), (302, "/login?next=/settings?x%3D1"))
        reply = self.client.get(self.thumb)
        self.assertEqual(reply.status_code, 401)
        self.assertNotIn("WWW-Authenticate", reply.headers)

    @mock.patch("reframe.web.time.sleep")
    def test_login_and_logout(self, sleep):
        reply = self.client.post("/login?next=/settings", data={"password": "nope"})
        self.assertIn(b"Wrong password", reply.data)
        sleep.assert_called_once()
        self.assertEqual(self.client.get("/", headers=self.PAGE).status_code, 302)
        self.assertEqual(self.client.post("/login?next=//evil.com", data={"password": "pw"}).location, "/")
        self.assertEqual(self.client.post("/login?next=/settings", data={"password": "pw"}).location, "/settings")
        self.assertIn(b"Log out", self.client.get("/").data)
        self.client.post("/logout")
        self.assertEqual(self.client.get(self.thumb).status_code, 401)

    def test_login_under_a_prefix_returns_to_the_prefixed_page(self):
        x = "http://localhost/x"
        self.assertEqual(self.client.get("/settings", headers=self.PAGE, base_url=x).location, "/x/login?next=/settings")
        self.assertEqual(self.client.post("/login?next=/settings", data={"password": "pw"}, base_url=x).location, "/x/settings")

    def test_basic_auth_still_works_for_scripts(self):
        def get(password):
            return self.client.get("/", headers={"Authorization": "Basic " + b64encode(f"x:{password}".encode()).decode()})

        self.assertEqual(get("pw").status_code, 200)
        reply = get("nope")
        self.assertEqual(reply.status_code, 401)
        self.assertNotIn("WWW-Authenticate", reply.headers)

    def test_slideshows_stay_open_and_no_password_means_no_login(self):
        self.assertEqual(self.client.get("/show/nokey", headers=self.PAGE).status_code, 404)
        os.environ.pop("WEB_PASSWORD")
        self.assertNotIn(b"Log out", self.client.get("/").data)
        self.assertEqual(self.client.get("/login").location, "/")


@mock.patch("reframe.web.time.sleep")
class PasswordTest(unittest.TestCase):
    PAGE = AuthTest.PAGE
    tearDown = WebTest.tearDown

    def setUp(self):
        WebTest.setUp(self)
        os.remove(os.path.join(self.tmp.name, "web_password.json"))  # not set up yet

    def login(self, password):
        client = web.app.test_client()
        client.post("/login", data={"password": password})
        return client.get("/", headers=self.PAGE).status_code == 200

    def test_first_visit_sets_a_password(self, sleep):
        self.assertEqual(self.client.get("/settings", headers=self.PAGE).location, "/setup?next=/settings")
        self.assertEqual(self.client.get("/api/v1/state").status_code, 401)
        self.assertEqual(self.client.post("/setup?next=/settings", data={"new": "a", "again": "a"}).location, "/settings")
        self.assertIn(b"Log out", self.client.get("/").data)
        self.client.post("/setup", data={"none": "yes"})  # taken: changes nothing
        self.assertFalse(self.login("nope"))
        self.assertTrue(self.login("a"))

    def test_no_password_choice_leaves_the_ui_open(self, sleep):
        self.client.post("/setup", data={"none": "yes"})
        page = web.app.test_client().get("/", headers=self.PAGE)
        self.assertEqual(page.status_code, 200)
        self.assertNotIn(b"Log out", page.data)

    def test_web_password_wins(self, sleep):
        os.environ["WEB_PASSWORD"] = "pw"
        self.addCleanup(os.environ.pop, "WEB_PASSWORD", None)
        self.assertEqual(self.client.get("/", headers=self.PAGE).location, "/login?next=/")
        self.client.post("/login", data={"password": "pw"})
        self.client.post("/settings/password", data={"current": "pw", "require": "no"})
        self.client.post("/settings/password", data={"current": "pw", "new": "b", "again": "b"})
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "web_password.json")))
        self.assertTrue(self.login("pw"))
        self.assertFalse(self.login("b"))

    def test_changing_the_password_needs_the_current_one_and_logs_out_others(self, sleep):
        self.client.post("/setup", data={"new": "a", "again": "a"})
        other = web.app.test_client()
        other.post("/login", data={"password": "a"})
        self.client.post("/settings/password", data={"current": "nope", "new": "b", "again": "b"})
        self.assertFalse(self.login("b"))
        self.client.post("/settings/password", data={"current": "a", "new": "b", "again": "b"})
        self.assertEqual(self.client.get("/", headers=self.PAGE).status_code, 200)
        self.assertEqual(other.get("/", headers=self.PAGE).status_code, 302)
        self.assertTrue(self.login("b"))


if __name__ == "__main__":
    unittest.main()
