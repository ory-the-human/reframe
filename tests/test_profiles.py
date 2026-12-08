"""Frame profiles: picking one at kiosk setup, restoring older kiosks, the agent's config, and
Cozyla frames that aren't kiosks yet. Run: python -m unittest"""

import os
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from reframe import agent, cli, config, sync, web
from reframe.frames import FrameError, kiosk, profiles, registry
from reframe.frames.cozyla_adb import CozylaAdbFrame

from test_sync import FakeSource

COZYLA_PROPS = {"ro.product.model": "Cozyla CD-3X341F", "ro.build.version.sdk": "23",
                "ro.product.manufacturer": "Cozyla", "ro.build.version.release": "6.0.1"}
COZYLA_RC = "on boot\n    # setprop service.adb.tcp.port 1\n    setprop service.adb.tcp.port 5555\n"


class FakeFrame:
    """A rooted Android frame as kiosk.py sees it over adb."""

    def __init__(self, props=COZYLA_PROPS, files=None, installed=("com.cozyla.frame",)):
        self.props = dict(props)
        self.files = {"/init.sun8i.rc": COZYLA_RC, **(files or {})}
        self.installed = set(installed)
        self.disabled: set[str] = set()
        self.settings = {"kill_background_services_list": "com.android.foo"}
        self.home = "com.cozyla.frame"
        self.log: list[str] = []

    def focused(self):
        pkg = self.home if self.home not in self.disabled else "uk.nktnet.webviewkiosk"
        return f"  mFocusedActivity: ActivityRecord{{1 u0 {pkg}/.Main t1}}\n"

    def sh(self, _kiosk, command, timeout=60):
        self.log.append(command)
        if command == "id -u":
            return "0\n"
        if m := re.fullmatch(r"getprop (\S+)", command):
            return self.props.get(m.group(1), "") + "\n"
        if m := re.fullmatch(r"\[ -e (\S+) \] && echo yes \|\| echo no", command):
            path = m.group(1)
            there = path in self.files or (path == kiosk.KIOSK_PREFS_DIR and kiosk.KIOSK_PKG in self.installed)
            return "yes\n" if there else "no\n"
        if m := re.fullmatch(r"cat (\S+)", command):
            if m.group(1) == "/data/system/users/0/package-restrictions.xml":
                return "".join(f'<pkg name="{p}" enabled="2" />' for p in self.disabled)
            if m.group(1) not in self.files:
                raise FrameError(f"`{command}` failed: No such file")
            return self.files[m.group(1)]
        if command == "pm list packages -d":
            return "".join(f"package:{p}\n" for p in self.disabled)
        if m := re.fullmatch(r"pm list packages (\S+)", command):
            return f"package:{m.group(1)}\n" if m.group(1) in self.installed else ""
        if m := re.fullmatch(r"pm (disable|enable) (\S+)", command):
            (self.disabled.add if m.group(1) == "disable" else self.disabled.discard)(m.group(2))
            return ""
        if m := re.fullmatch(r"settings get system (\S+)", command):
            return self.settings.get(m.group(1), "null") + "\n"
        if m := re.fullmatch(r"settings put system (\S+) (\S+)", command):
            self.settings[m.group(1)] = m.group(2)
            return ""
        if m := re.fullmatch(r"settings delete system (\S+)", command):
            self.settings.pop(m.group(1), None)
            return ""
        if command.startswith("dumpsys package"):
            return "userId=10050 versionName=0.0.1\n"
        if command == "dumpsys activity activities":
            return self.focused()
        if command == "ps":
            return "u0_a50 1 app.reframe.agent\n" if "app.reframe.agent" in self.installed else ""
        return ""

    def run(self, _adb, *args, timeout=60):
        self.log.append(" ".join(args))
        if args[0] == "install":
            self.installed.add(kiosk.AGENT_PKG if Path(args[-1]).name == "agent.apk" else kiosk.KIOSK_PKG)
        elif args[0] == "uninstall":
            self.installed.discard(args[1])
        elif args[0] == "pull":
            Path(args[2]).write_text(self.files.get(args[1], "<map />"))
        return ""


class ProfileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["DATA_DIR"] = self.tmp.name
        os.environ.pop("WEB_PASSWORD", None)
        web._save_password(None)
        self.cfg = config.load()
        self.saved: list[dict] = []

    def tearDown(self):
        self.tmp.cleanup()

    def on(self, fake):
        apk = Path(self.tmp.name) / "x.apk"
        apk.write_text("")
        return mock.patch.multiple(kiosk.Kiosk, sh=lambda k, c, timeout=60: fake.sh(k, c, timeout)), \
            mock.patch.object(CozylaAdbFrame, "run", lambda a, *args, timeout=60: fake.run(a, *args, timeout=timeout)), \
            mock.patch.object(kiosk, "kiosk_apk", return_value=Path(self.tmp.name) / "kiosk.apk"), \
            mock.patch.object(kiosk, "agent_apk", return_value=Path(self.tmp.name) / "agent.apk"), \
            mock.patch.object(kiosk.time, "sleep")

    def provision(self, fake, state=None):
        a, b, c, d, e = self.on(fake)
        with a, b, c, d, e:
            return kiosk.provision(self.cfg, "f-1", "x:5555", "http://s:1992", "key", "akey", state or {}, self.saved.append)

    def deprovision(self, fake, state):
        a, b, c, d, e = self.on(fake)
        with a, b, c, d, e:
            kiosk.deprovision(self.cfg, "f-1", "x:5555", state)

    def test_detect_picks_the_cozyla_and_refuses_the_rest(self):
        self.assertIs(profiles.detect("Cozyla CD-3X341F\n", "23\n"), profiles.COZYLA)
        self.assertIs(profiles.detect("Cozyla_CD_3X341F", "23"), profiles.COZYLA)  # as adb devices -l spells it
        for model, sdk in (("Cozyla_CD_3X341F", "25"), ("Frameo_10", "23")):
            with self.assertRaisesRegex(FrameError, "docs/adding-frames.md"):
                profiles.detect(model, sdk)

    def test_init_rc_check_wants_an_uncommented_port(self):
        self.assertTrue(profiles.rc_opens_adb(COZYLA_RC))
        self.assertFalse(profiles.rc_opens_adb("on boot\n    # setprop service.adb.tcp.port 5555\n"))
        self.assertFalse(profiles.rc_opens_adb("setprop service.adb.tcp.port -1\nsetprop service.adb.tcp.port 0\n"))

    def test_setup_on_an_unknown_frame_changes_nothing(self):
        fake = FakeFrame(props={**COZYLA_PROPS, "ro.product.model": "Frameo_10"})
        with self.assertRaisesRegex(FrameError, "can't set up this frame.*Frameo_10.*docs/adding-frames.md"):
            self.provision(fake)
        self.assertEqual(self.saved, [])
        self.assertFalse([c for c in fake.log if not c.startswith(("id ", "getprop"))])

    def test_setup_records_the_profile_and_generic_original_state(self):
        fake = FakeFrame()
        record = self.provision(fake)
        self.assertEqual((record["profile"], record["android_sdk"], record["close_adb"]), ("cozyla", 23, True))
        self.assertEqual(record["original"]["vendor_pkg"], "com.cozyla.frame")
        self.assertTrue(record["original"]["vendor_installed"] and record["original"]["vendor_enabled"])
        self.assertEqual(self.saved[0]["close_adb"], True)  # saved before the agent starts
        self.assertEqual(fake.settings["kill_background_services_list"], "com.android.foo,app.reframe.agent,uk.nktnet.webviewkiosk")
        self.assertIn("com.cozyla.frame", fake.disabled)
        self.assertLess(fake.log.index("cat /init.sun8i.rc"), fake.log.index("pm disable com.cozyla.frame"))

    def test_without_adb_at_boot_the_agent_leaves_adb_open(self):
        fake = FakeFrame()
        fake.files["/init.sun8i.rc"] = "on boot\n    start adbd\n"
        frame = registry.add(self.cfg, "k", "cozyla_adb", address="x:5555")
        frame.kiosk = self.provision(fake)
        self.assertFalse(frame.kiosk["close_adb"])
        self.assertFalse(agent.agent_config(self.cfg, frame)["close_adb"])
        del fake.files["/init.sun8i.rc"]
        self.assertFalse(self.provision(fake, frame.kiosk)["close_adb"])

    def test_restore_of_a_kiosk_set_up_before_profiles(self):
        fake = FakeFrame(installed=("com.cozyla.frame", kiosk.KIOSK_PKG, kiosk.AGENT_PKG))
        fake.disabled.add("com.cozyla.frame")
        fake.settings["kill_background_services_list"] = "app.reframe.agent,uk.nktnet.webviewkiosk"
        old = {"provisioned_at": 1, "start_url": "http://s:1992/show/key",
               "original": {"cozyla_installed": True, "cozyla_enabled": True, "kiosk_installed": False,
                            "agent_installed": False, "keep_alive": None}}
        self.deprovision(fake, old)
        self.assertNotIn("com.cozyla.frame", fake.disabled)
        self.assertEqual(fake.installed, {"com.cozyla.frame"})
        self.assertNotIn("kill_background_services_list", fake.settings)
        self.assertIn("pm enable com.cozyla.frame", fake.log)

    def test_setup_again_keeps_the_old_keys_and_restore_still_reads_them(self):
        fake = FakeFrame()
        old = {"provisioned_at": 1, "password": "pw",
               "original": {"cozyla_installed": True, "cozyla_enabled": True, "kiosk_installed": False}}
        record = self.provision(fake, old)
        self.assertEqual(record["profile"], "cozyla")
        self.assertIn("cozyla_installed", record["original"])  # so an older server can still restore it
        self.assertEqual(profiles.vendor_state(record["original"]), ("com.cozyla.frame", True, True))
        self.deprovision(fake, record)
        self.assertNotIn("com.cozyla.frame", fake.disabled)
        self.assertEqual(fake.settings["kill_background_services_list"], "com.android.foo")

    def test_agent_config_of_a_kiosk_set_up_before_profiles(self):
        frame = registry.add(self.cfg, "k", "cozyla_adb", address="x:5555")
        frame.key = "key"
        frame.kiosk = {"provisioned_at": 1, "start_url": "http://s:1992/show/key",
                       "original": {"cozyla_installed": True, "cozyla_enabled": True}}
        body = agent.agent_config(self.cfg, frame)
        self.assertEqual(body["keep_disabled"], ["com.cozyla.frame"])
        self.assertEqual(body["keep_alive_setting"], "kill_background_services_list")
        self.assertIs(body["close_adb"], True)
        frame.kiosk["original"] = {"vendor_pkg": "com.cozyla.frame", "vendor_installed": False, "vendor_enabled": False}
        self.assertEqual(agent.agent_config(self.cfg, frame)["keep_disabled"], [])

    def test_a_cozyla_frame_that_isnt_a_kiosk_is_skipped_with_a_prompt(self):
        frame = registry.add(self.cfg, "plain", "cozyla_adb", address="x:5555")
        source = FakeSource()
        source.content = {"a": ["1"]}
        sync.run(self.cfg, source)  # creates the db
        db = sqlite3.connect(self.cfg.data_dir / "state.sqlite")
        db.execute("INSERT INTO items (frame_id, album_id, media_id, frame_path, first_seen, last_seen) "
                   "VALUES (?, 'a', 'old', '/sdcard/x/old.jpg', 0, 0)", (frame.id,))
        db.commit()
        source.content = {"a": ["2"]}
        with mock.patch.object(CozylaAdbFrame, "run", side_effect=AssertionError("no adb")):
            summary = sync.run(self.cfg, source)
        result = summary["frames"][0]
        self.assertEqual((result["error"], result["albums"]), ("", []))
        self.assertIn("kiosk", result["note"])
        self.assertEqual(db.execute("SELECT media_id FROM items WHERE frame_id = ?", (frame.id,)).fetchall(), [("old",)])
        db.close()

        web.app.secret_key = b"test"
        client = web.app.test_client()
        page = client.get(f"/frames/{frame.id}").get_data(as_text=True)
        self.assertIn("Needs setup", page)
        self.assertIn("gets no photos", page)
        self.assertIn("Needs kiosk setup", client.get("/").get_data(as_text=True))
        self.assertNotIn("cozyla_adb", client.get("/frames/new").get_data(as_text=True))

        out = []
        with mock.patch("builtins.print", lambda *a: out.append(" ".join(map(str, a)))):
            cli._show_frame(self.cfg, frame)
        self.assertTrue(any("not set up as a kiosk" in line for line in out))


if __name__ == "__main__":
    unittest.main()
