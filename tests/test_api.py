"""The JSON API at /api/v1. Run: python -m unittest"""

import dataclasses
import os
import tempfile
import unittest
from base64 import b64encode
from unittest import mock

from reframe import agent, api, config, web
from reframe.frames import registry
from reframe.sources import local


def inline_thread(target, args, daemon):
    return mock.Mock(start=lambda: target(*args))


class ApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["DATA_DIR"] = self.tmp.name
        os.environ.pop("WEB_PASSWORD", None)
        web._save_password(None)
        self.cfg = config.load()
        self.a, self.b = (local.add(self.cfg, n) for n in "AB")
        web.app.secret_key = b"test"
        web._kiosk_jobs.clear()
        web._frame_checks.clear()
        api._ambient_albums.clear()
        self.client = web.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def post(self, path, body=None):
        return self.client.post("/api/v1" + path, json=body or {})

    def patch(self, path, body):
        return self.client.patch("/api/v1" + path, json=body)

    def get(self, path, **kw):
        return self.client.get("/api/v1" + path, **kw)

    def saved(self, frame):
        return registry.find(registry.load_all(self.cfg), frame.id)

    def kiosk_frame(self, name="k"):
        frame = registry.add(self.cfg, name, "cozyla_adb", address="10.0.0.9", key="secret",
                             kiosk={"provisioned_at": 1, "start_url": "http://10.0.0.2:1992/show/secret", "profile": "cozyla"})
        agent.ensure_key(self.cfg, frame)
        return self.saved(frame)

    def assert_error(self, reply, status, code):
        self.assertEqual(reply.status_code, status, reply.get_data(as_text=True))
        self.assertEqual(reply.json["error"]["code"], code)
        self.assertTrue(reply.json["error"]["message"])

    def test_polls_dont_ask_google_for_the_albums_each_time(self):
        cfg = dataclasses.replace(self.cfg, source="google_ambient")
        listed = ([{"id": "g1", "name": "G", "service": "google_ambient"}], None)
        with mock.patch.object(config, "load", return_value=cfg), \
             mock.patch.object(web, "_all_albums", return_value=listed) as asked:
            self.get("/state")
            self.get("/state")
            self.assertEqual(asked.call_count, 1)
            self.get("/albums")
            self.assertEqual(asked.call_count, 2)

    def test_state_has_the_server_frames_and_albums(self):
        frame = registry.add(self.cfg, "f", "web", albums=[self.a])
        state = self.get("/state").json
        self.assertEqual(set(state), {"server", "frames", "albums", "albums_error"})
        self.assertEqual(state["server"]["version"], web.updates.server_version())
        self.assertEqual(state["server"]["agent_version"], web.kiosk.agent_release(self.cfg)["version"])
        self.assertEqual(state["server"]["sync"], {"running": False, "minutes": 60, "last": None})
        [f] = state["frames"]
        self.assertEqual((f["id"], f["name"], f["kind"], f["kiosk"], f["every_album"], f["albums"]),
                         (frame.id, "f", "web", False, False, [self.a]))
        self.assertEqual(f["status"], {"state": "off", "text": "Not synced yet"})
        self.assertEqual(f["settings"]["display_interval"], "15")
        self.assertNotIn("screen_dark", f["settings"])  # kiosks only
        self.assertIn("/show/", f["slideshow_url"])
        self.assertEqual([(a["id"], a["service"], a["photos"], a["frames"]) for a in state["albums"]],
                         [(self.a["id"], "local", 0, [frame.id]), (self.b["id"], "local", 0, [])])
        self.assertEqual(self.get("/frames").json["frames"], state["frames"])
        self.assertEqual(self.get(f"/frames/{frame.id}").json, f)
        self.assertEqual(self.get("/albums").json["albums"], state["albums"])
        self.assertEqual(self.get("/server").json, state["server"])

    def test_polls_get_304_until_something_changes(self):
        frame = registry.add(self.cfg, "f", "web")
        first = self.get("/state")
        etag = first.headers["ETag"]
        self.assertEqual(self.get("/state", headers={"If-None-Match": etag}).status_code, 304)
        self.patch(f"/frames/{frame.id}", {"settings": {"display_interval": 20}})
        changed = self.get("/state", headers={"If-None-Match": etag})
        self.assertEqual(changed.status_code, 200)
        self.assertNotEqual(changed.headers["ETag"], etag)

    def test_agent_reports_show_on_the_frame(self):
        frame = self.kiosk_frame()
        f = self.get(f"/frames/{frame.id}").json
        self.assertEqual((f["kiosk"], f["profile"], f["agent"], f["status"]["text"]), (True, "cozyla", None, "No report yet"))
        self.assertIn("screen_dark", f["settings"])
        agent.save_report(self.cfg, frame, {"agent_version": "0.4.5", "uptime_seconds": 60, "temperatures": {"cpu": 41.5}})
        f = self.get(f"/frames/{frame.id}").json
        self.assertEqual((f["agent"]["agent_version"], f["agent"]["online"], f["agent"]["temp"]), ("0.4.5", True, 41.5))
        self.assertIsInstance(f["agent"]["reported_at"], int)
        self.assertNotIn("history", f["agent"])
        self.assertEqual(f["status"], {"state": "ok", "text": "Online"})
        with mock.patch.object(agent.time, "time", return_value=f["agent"]["reported_at"] + 3600):
            self.assertEqual(self.get(f"/frames/{frame.id}").json["status"], {"state": "off", "text": "Offline"})

    def test_settings_are_validated_like_the_web_form(self):
        frame = registry.add(self.cfg, "f", "web", display={"display_layout": "single"})
        reply = self.patch(f"/frames/{frame.id}", {"name": "renamed", "settings": {"display_interval": 20, "display_shuffle": False,
                                                                                    "display_date": True, "display_layout": None}})
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply.json["name"], "renamed")
        self.assertEqual(reply.json["own_settings"], ["display_interval", "display_shuffle"])
        self.assertEqual(self.saved(frame).display, {"display_interval": "20", "display_shuffle": "no"})
        for settings, message in (({"display_interval": "1"}, config.FRAME_SETTING["display_interval"].check("1")),
                                  ({"screen_schedule": "late"}, config.FRAME_SETTING["screen_schedule"].check("late")),
                                  ({"nope": "1"}, "no frame setting 'nope'")):
            reply = self.patch(f"/frames/{frame.id}", {"settings": settings})
            self.assert_error(reply, 400, "invalid")
            self.assertEqual(reply.json["error"]["message"], message)
        self.assertEqual(self.saved(frame).display, {"display_interval": "20", "display_shuffle": "no"})
        registry.add(self.cfg, "other", "web")
        self.assert_error(self.patch(f"/frames/{frame.id}", {"name": "Other"}), 400, "invalid")
        self.assert_error(self.patch(f"/frames/{frame.id}", {"kind": "folder"}), 400, "bad_request")
        self.assert_error(self.patch("/frames/f-none", {"name": "x"}), 404, "not_found")

    def test_albums_are_shown_and_hidden_like_on_the_frame_page(self):
        frame = registry.add(self.cfg, "f", "web")
        reply = self.post(f"/frames/{frame.id}/albums", {"album": self.b["id"], "show": False})
        self.assertEqual(reply.json["albums"], [self.a])
        self.assert_error(self.post(f"/frames/{frame.id}/albums", {"album": self.a["id"], "show": False}), 409, "conflict")
        self.assert_error(self.post(f"/frames/{frame.id}/albums", {"album": "nope", "show": True}), 404, "not_found")
        self.assert_error(self.post(f"/frames/{frame.id}/albums", {"album": self.a["id"]}), 400, "bad_request")
        web._pending.clear()
        self.assertEqual(self.post(f"/frames/{frame.id}/albums", {"every": True}).json["every_album"], True)
        self.assertEqual(list(web._pending), [None])

    def test_a_frames_albums_are_set_in_one_call(self):
        frame = registry.add(self.cfg, "f", "web")
        put = lambda body: self.client.put(f"/api/v1/frames/{frame.id}/albums", json=body)
        web._pending.clear()
        reply = put({"albums": [self.b["id"], self.a["id"], self.b["id"]]})
        self.assertEqual(reply.json["albums"], [self.b, self.a])
        self.assertEqual(set(web._pending), {self.a["id"], self.b["id"]})
        web._pending.clear()
        self.assertEqual(put({"albums": [self.a["id"]]}).json["albums"], [self.a])
        self.assertEqual(list(web._pending), [])  # nothing new to copy
        self.assert_error(put({"albums": []}), 400, "bad_request")
        self.assert_error(put({"albums": [self.a["id"]], "every": True}), 400, "bad_request")
        self.assert_error(put({"albums": ["nope"]}), 404, "not_found")
        self.assertEqual(self.saved(frame).albums, [self.a])
        self.assertTrue(put({"every": True}).json["every_album"])
        self.assertEqual(list(web._pending), [None])

    def test_adding_frames(self):
        reply = self.post("/frames", {"kind": "web", "name": "Hall"})
        self.assertEqual(reply.status_code, 201)
        self.assertEqual(reply.headers["Location"], f"/api/v1/frames/{reply.json['id']}")
        self.assertEqual((reply.json["kind"], reply.json["every_album"]), ("web", True))
        self.assert_error(self.post("/frames", {"kind": "web", "name": "hall"}), 400, "invalid")
        self.assert_error(self.post("/frames", {"kind": "tv", "name": "x"}), 400, "bad_request")
        self.assert_error(self.post("/frames", {"kind": "folder", "name": "x"}), 400, "invalid")  # needs a folder

    def test_slideshow_links_use_the_frames_address_without_the_ui_prefix(self):
        frame = registry.add(self.cfg, "f", "web")
        config.save_settings({"public_url": "http://10.0.0.2:1992/"})
        reply = self.get(f"/frames/{frame.id}", base_url="http://localhost/x")
        self.assertEqual(reply.json["slideshow_url"], f"http://10.0.0.2:1992/show/{frame.key}")

    def test_adding_a_cozyla_frame_starts_its_kiosk_setup_and_reports_progress(self):
        reply = self.post("/frames", {"kind": "kiosk", "name": "x", "address": "10.0.0.9"})
        self.assert_error(reply, 400, "invalid")
        self.assertIn("localhost", reply.json["error"]["message"])
        self.assertEqual(registry.load_all(self.cfg), [])
        config.save_settings({"public_url": "http://10.0.0.2:1992"})

        def provision(cfg, frame_id, address, server, key, agent_key, state, save, progress):
            progress("Installing the agent", 50)
            self.assertEqual(self.get(f"/frames/{frame_id}/kiosk").json["job"]["step"], "Installing the agent")
            return {"provisioned_at": 1, "start_url": f"{server}/show/{key}"}

        with mock.patch.object(web.threading, "Thread", side_effect=inline_thread), \
             mock.patch.object(web.kiosk, "provision", side_effect=provision):
            reply = self.post("/frames", {"kind": "kiosk", "name": "ok", "address": "10.0.0.9"})
        self.assertEqual(reply.status_code, 201)
        self.assertEqual(reply.json["kind"], "cozyla_adb")
        status = self.get(f"/frames/{reply.json['id']}/kiosk").json
        self.assertEqual(status["kiosk"], True)
        self.assertEqual({k: status["job"][k] for k in ("action", "pct", "done", "result")},
                         {"action": "setup", "pct": 100, "done": True, "result": "ok is now a reframe kiosk."})
        web_frame = registry.add(self.cfg, "w", "web")
        self.assert_error(self.post(f"/frames/{web_frame.id}/kiosk/provision"), 400, "bad_request")

    def test_deleting_frames(self):
        frame = registry.add(self.cfg, "f", "web")
        kiosk = self.kiosk_frame()
        self.assertEqual(self.client.delete(f"/api/v1/frames/{frame.id}").status_code, 204)
        self.assert_error(self.client.delete(f"/api/v1/frames/{frame.id}"), 404, "not_found")
        self.assert_error(self.client.delete(f"/api/v1/frames/{kiosk.id}"), 409, "kiosk")
        self.assertEqual([f.id for f in registry.load_all(self.cfg)], [kiosk.id])

    def test_screenshots_and_reboots_go_through_the_agent(self):
        frame, plain = self.kiosk_frame(), registry.add(self.cfg, "plain", "web")
        self.assert_error(self.post(f"/frames/{plain.id}/screenshot"), 409, "no_agent")
        self.assert_error(self.post(f"/frames/{plain.id}/reboot"), 409, "no_agent")
        self.assert_error(self.get(f"/frames/{frame.id}/screenshot.png"), 404, "not_found")
        self.assertEqual(self.post(f"/frames/{frame.id}/screenshot").status_code, 202)
        self.assertEqual(self.post(f"/frames/{frame.id}/reboot").status_code, 202)
        f = self.get(f"/frames/{frame.id}").json
        self.assertEqual((f["screenshot"], f["reboot_requested"]), ({"at": None, "requested": True}, True))
        agent.save_screenshot(self.cfg, frame, b"\x89PNG fake")
        with self.get(f"/frames/{frame.id}/screenshot.png") as reply:
            self.assertEqual((reply.status_code, reply.mimetype, reply.data), (200, "image/png", b"\x89PNG fake"))

    def test_check(self):
        frame = registry.add(self.cfg, "f", "web")
        with mock.patch.object(web.frames, "build") as build:
            build.return_value.check.return_value = {"photos": 0}
            self.assertEqual(self.post(f"/frames/{frame.id}/check").json, {"ok": True, "info": {"photos": 0}})
            build.return_value.check.side_effect = OSError("unreachable")
            self.assertEqual(self.post(f"/frames/{frame.id}/check").json, {"ok": False, "error": "unreachable"})
        self.assertEqual(self.get(f"/frames/{frame.id}").json["check"], {"ok": False, "error": "unreachable"})

    def test_sync_all_or_one_album(self):
        with mock.patch.object(web.threading, "Thread") as thread:
            self.assertEqual(self.post("/sync").status_code, 202)
            self.assertEqual(thread.call_args.kwargs["args"], ("now",))
            self.assertEqual(self.post("/sync", {"album": self.a["id"]}).status_code, 202)
            self.assertEqual(thread.call_args.kwargs["args"], ("album", self.a["id"]))
            self.assert_error(self.post("/sync", {"album": "nope"}), 404, "not_found")
            with web._sync_lock:
                self.assert_error(self.post("/sync"), 409, "busy")
                self.assertTrue(self.get("/server").json["sync"]["running"])

    def test_agent_update_needs_one_to_approve(self):
        self.assert_error(self.post("/updates/agent"), 409, "no_update")

    def test_frame_settings_describe_every_setting(self):
        settings = {s["key"]: s for s in self.get("/frame-settings").json["settings"]}
        self.assertEqual(list(settings), [s.key for s in config.FRAME_SETTINGS])
        self.assertEqual((settings["display_interval"]["min"], settings["display_interval"]["max"]), (3, 3600))
        self.assertEqual(settings["display_shuffle"]["options"], {"yes": "On", "no": "Off"})
        self.assertEqual(settings["screen_dark"]["applies"], "kiosk")

    def test_errors_are_json(self):
        self.assert_error(self.get("/nope"), 404, "not_found")
        self.assert_error(self.client.put("/api/v1/sync", json={}), 405, "method_not_allowed")
        self.assert_error(self.client.post("/api/v1/sync", data="[1]", content_type="application/json"), 400, "bad_request")
        with mock.patch.object(web.sync, "last_run", side_effect=OSError("disk gone")), self.assertLogs(web.app.logger):
            reply = self.get("/state")
        self.assert_error(reply, 500, "server_error")
        self.assertEqual(reply.json["error"]["message"], "OSError: disk gone")
        self.assertEqual(self.client.get("/nope").mimetype, "text/html")  # pages keep their error pages


class ApiAuthTest(unittest.TestCase):
    tearDown = ApiTest.tearDown
    post = ApiTest.post

    def setUp(self):
        ApiTest.setUp(self)
        os.environ["WEB_PASSWORD"] = "pw"
        self.addCleanup(os.environ.pop, "WEB_PASSWORD", None)

    def basic(self, password):
        return {"Authorization": "Basic " + b64encode(f"x:{password}".encode()).decode()}

    def test_the_web_password_is_needed_and_no_login_page(self):
        for headers in ({}, {"Accept": "text/html"}, self.basic("nope")):
            reply = self.client.get("/api/v1/state", headers=headers)
            self.assertEqual((reply.status_code, reply.json["error"]["code"]), (401, "unauthorized"))
        self.assertEqual(self.client.get("/api/v1/state", headers=self.basic("pw")).status_code, 200)
        self.client.post("/login", data={"password": "pw"})
        self.assertEqual(self.client.get("/api/v1/state").status_code, 200)

    def test_posts_need_json_so_other_sites_cant_send_them(self):
        with mock.patch.object(web.threading, "Thread") as thread:
            self.client.post("/login", data={"password": "pw"})
            reply = self.client.post("/api/v1/sync", data={"x": "1"})
            self.assertEqual((reply.status_code, reply.json["error"]["code"]), (415, "json_required"))
            reply = self.client.post("/api/v1/sync", data="{}", content_type="text/plain")
            self.assertEqual(reply.status_code, 415)
            reply = self.client.post("/api/v1/sync", json={}, headers={"Origin": "http://evil.example"})
            self.assertEqual((reply.status_code, reply.json["error"]["code"]), (403, "cross_origin"))
            thread.assert_not_called()
            self.assertEqual(self.client.post("/api/v1/sync", data="", content_type="application/json").status_code, 202)


if __name__ == "__main__":
    unittest.main()
