"""API tokens, the server id and discovery. Run: python -m unittest"""

import io
import json
import os
import re
import sys
import tempfile
import unittest
from base64 import b64encode
from contextlib import redirect_stdout
from unittest import mock

from reframe import cli, config, discovery, tokens, web


class TokenTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["DATA_DIR"] = self.tmp.name
        os.environ["WEB_PASSWORD"] = "pw"
        self.addCleanup(os.environ.pop, "WEB_PASSWORD", None)
        self.cfg = config.load()
        web.app.secret_key = b"test"
        self.client = web.app.test_client()

    def bearer(self, token):
        return {"Authorization": f"Bearer {token}"}

    def test_a_token_is_made_once_and_only_its_hash_is_kept(self):
        token = tokens.create(self.cfg, "  Home   Assistant ")
        self.assertRegex(token, r"^rf_[A-Za-z0-9_-]{43}$")
        saved = (self.cfg.data_dir / "api_tokens.json").read_text()
        self.assertNotIn(token, saved)
        self.assertEqual(oct((self.cfg.data_dir / "api_tokens.json").stat().st_mode & 0o777), "0o600")
        [t] = tokens.list_tokens(self.cfg)
        self.assertEqual((t["name"], t["last_used"]), ("Home Assistant", None))
        self.assertNotEqual(tokens.create(self.cfg, "Script"), token)
        with self.assertRaises(tokens.TokenError):
            tokens.create(self.cfg, "home assistant")
        with self.assertRaises(tokens.TokenError):
            tokens.create(self.cfg, " ")

    def test_a_token_grants_the_api(self):
        token = tokens.create(self.cfg, "HA")
        self.assertEqual(self.client.get("/api/v1/state", headers=self.bearer(token)).status_code, 200)
        reply = self.client.post("/api/v1/sync", json={"album": "nope"}, headers=self.bearer(token))
        self.assertEqual(reply.status_code, 404)

    def test_a_bad_or_revoked_token_gets_401(self):
        token = tokens.create(self.cfg, "HA")
        for bad in ("rf_nope", "nope", "", token + "x"):
            reply = self.client.get("/api/v1/state", headers=self.bearer(bad))
            self.assertEqual((reply.status_code, reply.json["error"]["code"]), (401, "unauthorized"))
        self.assertTrue(tokens.revoke(self.cfg, "ha"))
        self.assertFalse(tokens.revoke(self.cfg, "ha"))
        reply = self.client.get("/api/v1/state", headers=self.bearer(token))
        self.assertEqual((reply.status_code, reply.json["error"]["code"]), (401, "unauthorized"))

    def test_the_password_still_works(self):
        tokens.create(self.cfg, "HA")
        basic = {"Authorization": "Basic " + b64encode(b"x:pw").decode()}
        self.assertEqual(self.client.get("/api/v1/state", headers=basic).status_code, 200)

    def test_a_token_opens_nothing_but_the_api(self):
        token = tokens.create(self.cfg, "HA")
        for path in ("/", "/settings", "/frames/new"):
            self.assertEqual(self.client.get(path, headers=self.bearer(token)).status_code, 401, path)
        self.assertEqual(self.client.post("/settings/tokens", data={"name": "x"}, headers=self.bearer(token)).status_code, 401)
        self.assertEqual(self.client.get("/agent/v1/config", headers=self.bearer(token)).status_code, 401)

    def test_without_a_password_tokens_arent_needed_but_a_bad_one_is_refused(self):
        os.environ.pop("WEB_PASSWORD")
        web._save_password(None)
        self.assertEqual(self.client.get("/api/v1/state").status_code, 200)
        token = tokens.create(self.cfg, "HA")
        self.assertEqual(self.client.get("/api/v1/state", headers=self.bearer(token)).status_code, 200)
        self.assertEqual(self.client.get("/api/v1/state", headers=self.bearer("rf_nope")).status_code, 401)

    def test_last_used_is_saved_at_most_once_a_minute(self):
        token = tokens.create(self.cfg, "HA")
        with mock.patch.object(tokens.time, "time", return_value=1000.0), \
             mock.patch.object(tokens, "_save", wraps=tokens._save) as save:
            self.assertEqual(tokens.check(self.cfg, token), "HA")
            self.assertEqual(save.call_count, 1)
            for _ in range(5):
                tokens.check(self.cfg, token)
            self.assertEqual(save.call_count, 1)
        self.assertEqual(tokens.list_tokens(self.cfg)[0]["last_used"], 1000.0)
        with mock.patch.object(tokens.time, "time", return_value=1059.0):
            tokens.check(self.cfg, token)
        self.assertEqual(tokens.list_tokens(self.cfg)[0]["last_used"], 1000.0)
        with mock.patch.object(tokens.time, "time", return_value=1060.0):
            tokens.check(self.cfg, token)
        self.assertEqual(tokens.list_tokens(self.cfg)[0]["last_used"], 1060.0)

    def test_settings_shows_a_new_token_once_and_revokes_it(self):
        self.client.post("/login", data={"password": "pw"})
        page = self.client.post("/settings/tokens", data={"name": "Home Assistant"}).get_data(as_text=True)
        [token] = re.findall(r"rf_[A-Za-z0-9_-]{43}", page)
        self.assertEqual(tokens.check(self.cfg, token), "Home Assistant")
        page = self.client.get("/settings").get_data(as_text=True)
        self.assertIn("Home Assistant", page)
        self.assertNotIn(token, page)
        self.client.post("/settings/tokens/revoke", data={"name": "Home Assistant"})
        self.assertEqual(tokens.list_tokens(self.cfg), [])
        self.assertEqual(self.client.get("/settings/tokens").status_code, 302)

    def test_cli(self):
        def run(*args):
            out = io.StringIO()
            with mock.patch.object(sys, "argv", ["reframe", "token", *args]), redirect_stdout(out), \
                 mock.patch.object(sys, "stderr", io.StringIO()):
                cli.main()
            return out.getvalue()

        token = run("create", "Home Assistant").strip()
        self.assertEqual(tokens.check(self.cfg, token), "Home Assistant")
        self.assertIn("Home Assistant", run("list"))
        self.assertIn("Revoked", run("revoke", "Home Assistant"))
        self.assertIn("No API tokens", run())
        with self.assertRaises(SystemExit):
            run("revoke", "Home Assistant")


class ServerIdTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["DATA_DIR"] = self.tmp.name
        os.environ.pop("WEB_PASSWORD", None)
        web._save_password(None)
        self.cfg = config.load()

    def test_the_id_is_made_once_and_kept(self):
        sid = discovery.server_id(self.cfg)
        self.assertRegex(sid, r"^s-[0-9a-f]{12}$")
        self.assertEqual(discovery.server_id(self.cfg), sid)
        self.assertEqual(json.loads((self.cfg.data_dir / "server.json").read_text()), {"id": sid})
        self.assertEqual(web.app.test_client().get("/api/v1/server").json["id"], sid)


class DiscoveryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["DATA_DIR"] = self.tmp.name
        self.cfg = config.load()
        self.addCleanup(discovery._running.clear)

    def test_the_announcement(self):
        with mock.patch.object(discovery, "_addresses", return_value=["192.168.1.10"]):
            info = discovery._info(self.cfg, "0.0.0.0", 1992, "0.1.9")
        self.assertEqual(info.type, "_reframe._tcp.local.")
        self.assertTrue(info.name.startswith("reframe on "))
        self.assertEqual(info.port, 1992)
        self.assertEqual(info.parsed_addresses(), ["192.168.1.10"])
        self.assertEqual(info.properties, {b"id": discovery.server_id(self.cfg).encode(), b"version": b"0.1.9", b"api": b"/api/v1"})

    def test_a_failure_is_one_warning(self):
        import zeroconf

        with mock.patch.object(discovery, "_addresses", return_value=["192.168.1.10"]), \
             mock.patch.object(zeroconf, "Zeroconf", side_effect=OSError("no multicast")), \
             self.assertLogs("reframe.discovery", "WARNING") as logs:
            discovery.start(self.cfg, "0.0.0.0", 1992, "0.1.9").join()
        self.assertEqual(len(logs.output), 1)
        discovery.stop()

    def test_it_can_be_turned_off(self):
        with mock.patch.dict(os.environ, {"DISCOVERY": "0"}), mock.patch.object(discovery, "_register") as register:
            self.assertIsNone(discovery.start(self.cfg, "0.0.0.0", 1992, "0.1.9"))
        register.assert_not_called()

    def test_the_server_starts_when_discovery_fails_and_says_goodbye_on_shutdown(self):
        import signal
        import waitress

        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        zc = mock.Mock()
        zc.register_service.side_effect = RuntimeError("boom")
        with mock.patch.object(discovery, "_addresses", return_value=["192.168.1.10"]), \
             mock.patch("zeroconf.Zeroconf", return_value=zc), \
             mock.patch.object(web, "_sync_loop"), \
             mock.patch.object(waitress, "serve") as serve, \
             self.assertLogs("reframe.discovery", "WARNING"):
            web.serve("127.0.0.1", 0)
        serve.assert_called_once()
        zc.close.assert_called_once()

        zc = mock.Mock()
        with mock.patch.object(discovery, "_addresses", return_value=["192.168.1.10"]), \
             mock.patch("zeroconf.Zeroconf", return_value=zc), \
             mock.patch.object(web, "_sync_loop"), mock.patch.object(waitress, "serve"):
            web.serve("127.0.0.1", 0)
        zc.register_service.assert_called_once()
        zc.unregister_service.assert_called_once()
        zc.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
