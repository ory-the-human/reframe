"""Backups: what's in them, retention, the shared photo store, restore, the web UI and the CLI.
Run: python -m unittest"""

import contextlib
import io
import json
import os
import sqlite3
import tarfile
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from PIL import Image

from reframe import backups, cli, config, sealed, sync, web
from reframe.frames import registry
from reframe.sources import Album, local


def at(y, m, d, h=3, minute=0):
    return datetime(y, m, d, h, minute).timestamp()


def fake(ts, kind="auto"):
    return {"id": str(ts), "created": ts, "kind": kind}


def days(start, end, h=3):
    t, out = start, []
    while t <= end:
        out.append(fake(datetime(t.year, t.month, t.day, h).timestamp()))
        t += timedelta(days=1)
    return out


class InlineThread:
    """Runs a background job straight away, so tests see its result."""

    def __init__(self, target, args=(), kwargs=None, daemon=None):
        self.target, self.args, self.kwargs = target, args, kwargs or {}

    def start(self):
        self.target(*self.args, **self.kwargs)


class RetentionTest(unittest.TestCase):
    def kept(self, backups_, choice):
        return sorted(datetime.fromtimestamp(b["created"]).strftime("%m-%d %H") for b in backups_
                      if b["id"] in backups.keep(backups_, choice))

    def test_full_keeps_7_daily_4_weekly_3_monthly(self):
        history = days(datetime(2026, 9, 1), datetime(2026, 12, 1))  # Dec 1 is a Tuesday
        self.assertEqual(self.kept(history, "full"), [
            "10-01 03", "11-01 03",                                  # monthly: Oct 1, Nov 1 (and Dec 1)
            "11-09 03", "11-16 03", "11-23 03",                      # weekly: Mondays (and Nov 30)
            "11-25 03", "11-26 03", "11-27 03", "11-28 03", "11-29 03", "11-30 03", "12-01 03",  # daily
        ])

    def test_one_of_each(self):
        history = days(datetime(2026, 9, 1), datetime(2026, 12, 1))
        self.assertEqual(self.kept(history, "one"), ["11-30 03", "12-01 03"])
        history = days(datetime(2026, 9, 1), datetime(2026, 12, 20))  # a Sunday
        self.assertEqual(self.kept(history, "one"), ["12-01 03", "12-14 03", "12-20 03"])

    def test_periods_without_backups_dont_count(self):
        history = days(datetime(2026, 11, 1), datetime(2026, 11, 10)) + [fake(at(2026, 12, 1))]
        kept = self.kept(history, "full")
        self.assertEqual(kept[-1], "12-01 03")
        self.assertIn("11-05 03", kept)  # still among the last 7 days that have a backup
        self.assertIn("11-01 03", kept)

    def test_the_last_backup_of_a_day_is_its_daily(self):
        history = days(datetime(2026, 12, 1), datetime(2026, 12, 16)) + [fake(at(2026, 12, 16, 20), "manual")]
        kept = self.kept(history, "full")
        self.assertIn("12-16 20", kept)
        self.assertNotIn("12-16 03", kept)

    def test_pre_restore_backups_keep_the_two_newest_and_off_keeps_everything(self):
        history = [fake(at(2026, 12, 1)), *(fake(at(2026, 11, d), "pre-restore") for d in (1, 2, 3))]
        self.assertEqual(self.kept(history, "one"), ["11-02 03", "11-03 03", "12-01 03"])
        self.assertEqual(len(self.kept(history, "off")), 4)


class BackupTestCase(unittest.TestCase):
    def setUp(self):
        self.tmps = []
        self.cfg = self.fresh()
        os.environ.pop("WEB_PASSWORD", None)
        web._backup_job.clear()

    def tearDown(self):
        for t in self.tmps:
            t.cleanup()

    def fresh(self, **settings) -> config.Config:
        tmp = tempfile.TemporaryDirectory()
        self.tmps.append(tmp)
        os.environ["DATA_DIR"] = tmp.name
        # Automatic backups are off by default; most tests need retention on.
        config.save_settings({"backup_keep": "full", **settings})
        web._save_password(None)
        return config.load()

    def use(self, cfg):
        os.environ["DATA_DIR"] = str(cfg.data_dir)
        return config.load()

    def photo(self, album, name, color="red"):
        path = local.album_dir(self.cfg, album["id"]) / name
        Image.new("RGB", (40, 30), color).save(path, "JPEG")
        return path

    def seed(self):
        """Every kind of file the code writes in the data dir, and one sync to a browser frame."""
        d = self.cfg.data_dir
        config.save_settings({"public_url": "http://192.168.1.10:1992"})
        self.album = local.add(self.cfg, "Uploads")
        self.photo(self.album, "a.jpg", "red")
        self.photo(self.album, "b.jpg", "blue")
        (local.album_dir(self.cfg, self.album["id"]) / ".upload-1234").write_bytes(b"half")
        (d / "albums.json").write_text(json.dumps({"albums": [{"id": "AF1", "name": "Linked", "url": "https://photos.app.goo.gl/x", "key": "k"}]}))
        self.frame = registry.add(self.cfg, "Kitchen", "web", albums=[{"id": self.album["id"], "name": "Uploads"}])
        (d / "token.json").write_text("{}")
        (d / "kiosk").mkdir()
        (d / "kiosk" / "f-1-user_settings.xml").write_text("<map/>")
        (d / ".android").mkdir()
        (d / ".android" / "adbkey").write_text("adb private key")
        for skipped in ("cache/a.apk", "thumbs/t.jpg", f"agents/{self.frame.id}.json", f"agents/{self.frame.id}-screenshot.png",
                        "samples/s.jpg", "snapshot-1.json", "web_secret", "reframe.env"):
            (d / skipped).parent.mkdir(parents=True, exist_ok=True)
            (d / skipped).write_text("x")
        summary = sync.run(self.cfg)
        self.assertEqual(summary["frames"][0]["albums"][0]["added"], 2)

    def media(self, cfg=None):
        return sorted(p.name for p in registry.web_media_dir((cfg or self.cfg).data_dir, self.frame.id).iterdir())

    def ids(self, cfg=None):
        cfg = cfg or self.cfg
        return sorted(i.id for i in local.LocalSource(cfg).list_album(Album(self.album["id"], "Uploads")).items)

    def contents(self, backup_id, cfg=None):
        """The manifest and data files of a backup."""
        cfg = cfg or self.cfg
        with open(backups.folder(cfg) / f"{backup_id}.rfb", "rb") as f, tempfile.TemporaryFile() as t:
            sealed.unseal(f, t, backups.keys(cfg))
            t.seek(0)
            with tarfile.open(fileobj=t) as tar:
                return {m.name: tar.extractfile(m).read() for m in tar.getmembers()}


class CreateTest(BackupTestCase):
    def test_holds_exactly_the_allowlist_and_never_the_key(self):
        self.seed()
        header = backups.run(self.cfg)
        files = self.contents(header["id"])
        self.assertEqual(sorted(files), sorted(["manifest.json"] + [f"data/{p}" for p in (
            "settings.json", "frames.json", "albums.json", "local_albums.json", "token.json", "state.sqlite",
            "kiosk/f-1-user_settings.xml", ".android/adbkey")]))
        manifest = json.loads(files["manifest.json"])
        self.assertEqual(sorted(p["path"] for p in manifest["photos"]),
                         [f"albums/{self.album['id']}/a.jpg", f"albums/{self.album['id']}/b.jpg"])
        self.assertIn(b"photos.app.goo.gl", files["data/albums.json"])

        text = backups.key(self.cfg)
        raw = sealed.parse_key(text)
        for path in backups.folder(self.cfg).rglob("*"):
            if path.is_file():
                data = path.read_bytes()
                self.assertFalse(text.encode() in data or raw in data or text.replace("-", "").encode() in data, path)

    def test_sqlite_is_copied_consistently(self):
        self.seed()
        db = sqlite3.connect(self.cfg.data_dir / "state.sqlite")
        db.execute("INSERT INTO runs (started) VALUES (1)")
        db.commit()
        db.execute("INSERT INTO runs (started) VALUES (2)")  # left uncommitted
        try:
            header = backups.run(self.cfg)
        finally:
            db.close()
        with tempfile.NamedTemporaryFile() as f:
            f.write(self.contents(header["id"])["data/state.sqlite"])
            f.flush()
            started = {r[0] for r in sqlite3.connect(f.name).execute("SELECT started FROM runs")}
        self.assertIn(1, started)
        self.assertNotIn(2, started)

    def test_photos_are_stored_once(self):
        self.seed()
        backups.run(self.cfg)
        with mock.patch.object(backups, "_store", wraps=backups._store) as store:
            backups.run(self.cfg)
            self.assertEqual(store.call_count, 0)  # unchanged photos aren't read again
            self.photo(self.album, "c.jpg", "green")
            backups.run(self.cfg)
            self.assertEqual(store.call_count, 1)
        self.assertEqual(len(list((backups.folder(self.cfg) / "store").glob("*/*"))), 3)
        # Same day: retention keeps the day's last (the daily) and first (the week's and month's).
        self.assertEqual(len(backups.list_backups(self.cfg)), 2)

    def test_without_local_photos(self):
        self.seed()
        config.save_settings({"backup_local_photos": "no"})
        header = backups.run(config.load())
        self.assertFalse(header["photos_included"])
        self.assertFalse((backups.folder(self.cfg) / "store").exists())

    def test_retention_prunes_at_the_next_run_and_off_prunes_nothing(self):
        self.seed()
        for day in (16, 17, 18):  # Wednesday to Friday
            with mock.patch("reframe.backups.time.time", return_value=at(2026, 12, day)):
                backups.run(self.cfg)
        config.save_settings({"backup_keep": "one"})
        cfg = config.load()
        self.assertEqual(backups.status(cfg)["will_delete"], 1)  # Dec 17; Dec 16 is the week's and month's first
        self.assertEqual(len(backups.list_backups(cfg)), 3)
        with mock.patch("reframe.backups.time.time", return_value=at(2026, 12, 19)):
            backups.run(cfg)
        self.assertEqual(len(backups.list_backups(cfg)), 2)

        config.save_settings({"backup_keep": "off"})
        for day in (20, 21):
            with mock.patch("reframe.backups.time.time", return_value=at(2026, 12, day)):
                backups.run(config.load())
        self.assertEqual(len(backups.list_backups(cfg)), 4)

    def test_deleting_a_backup_prunes_photos_only_it_had(self):
        self.seed()
        first = backups.run(self.cfg)
        (local.album_dir(self.cfg, self.album["id"]) / "a.jpg").unlink()
        self.photo(self.album, "c.jpg", "green")
        backups.run(self.cfg)
        store = backups.folder(self.cfg) / "store"
        self.assertEqual(len(list(store.glob("*/*"))), 3)
        backups.delete(self.cfg, first["id"])
        self.assertEqual(len(list(store.glob("*/*"))), 2)
        self.assertEqual(len(json.loads((backups.folder(self.cfg) / "hashes.json").read_text())), 2)

    def test_off_by_default(self):
        self.assertEqual(config.SETTINGS["backup_keep"][1], "off")

    def test_due(self):
        cfg = self.cfg
        self.assertFalse(backups.due(cfg, at(2026, 12, 1, 2, 59)))
        self.assertTrue(backups.due(cfg, at(2026, 12, 1, 3)))
        with mock.patch("reframe.backups.time.time", return_value=at(2026, 12, 1, 3)):
            backups.run(cfg)
        self.assertFalse(backups.due(cfg, at(2026, 12, 1, 23)))
        self.assertTrue(backups.due(cfg, at(2026, 12, 2, 3)))
        config.save_settings({"backup_keep": "off"})
        self.assertFalse(backups.due(config.load(), at(2026, 12, 2, 3)))
        config.save_settings({"backup_keep": "full"})
        backups._save_state(cfg, last={"at": at(2026, 12, 2, 3), "error": "disk full"})
        self.assertFalse(backups.due(config.load(), at(2026, 12, 2, 3, 30)))
        self.assertTrue(backups.due(config.load(), at(2026, 12, 2, 4, 1)))


class RestoreTest(BackupTestCase):
    def test_same_machine(self):
        self.seed()
        before_ids, before_albums = self.ids(), (self.cfg.data_dir / "local_albums.json").read_text()
        header = backups.run(self.cfg)

        local.rename(self.cfg, self.album["id"], "Renamed")
        self.photo(self.album, "c.jpg", "green")
        (self.cfg.data_dir / "token.json").unlink()
        (self.cfg.data_dir / "device.json").write_text("{}")
        hall = registry.add(self.cfg, "Hall", "web")
        sync.run(self.cfg)
        self.assertEqual(len(self.media()), 3)
        config.save_settings({"backup_local_photos": "no"})  # the safety backup has photos anyway

        result = backups.restore(config.load(), header["id"])
        d = self.cfg.data_dir
        self.assertFalse(result["adopted_key"] or result["own_key_kept"])
        self.assertEqual((d / "local_albums.json").read_text(), before_albums)
        self.assertTrue((d / "token.json").exists())
        self.assertFalse((d / "device.json").exists())
        self.assertEqual(self.ids(), before_ids)  # same mtimes: frames keep their copies
        self.assertFalse(registry.web_media_dir(d, hall.id).exists())
        self.assertEqual(len(self.media()), 2)  # c.jpg's copy isn't the backup's
        self.assertTrue((d / "cache" / "a.apk").exists())  # skipped files are left alone

        safety = [b for b in backups.list_backups(self.cfg) if b["kind"] == "pre-restore"]
        self.assertEqual([b["photo_count"] for b in safety], [3])
        self.assertEqual(list(backups.folder(self.cfg).glob(".restore-*")), [])

        summary = sync.run(config.load())
        [album] = summary["frames"][0]["albums"]
        self.assertEqual((album["added"], album["kept"], album["removed"]), (0, 2, 0))

    def test_fresh_install_adopts_the_key_and_frames_get_photos_again(self):
        self.seed()
        header = backups.run(self.cfg)
        text = backups.key(self.cfg)
        bundle = Path(self.tmps[0].name) / "download.tar"
        backups.export(self.cfg, header["id"], bundle)
        with tarfile.open(bundle) as tar:
            names = tar.getnames()
        blobs = sorted(p["blob"] for p in backups.manifest(self.cfg, header["id"])["photos"])
        self.assertEqual(names, ["reframe-backup.json", "backup.rfb"] + [f"photos/{b}" for b in blobs])

        new = self.fresh()
        with self.assertRaisesRegex(sealed.WrongKey, "another key"):
            backups.restore(new, str(bundle))
        with self.assertRaisesRegex(sealed.WrongKey, "doesn't fit"):
            backups.restore(new, str(bundle), sealed.new_key())
        self.assertEqual(sorted(p.name for p in new.data_dir.iterdir()), ["settings.json", "web_password.json"])  # only what fresh() wrote

        result = backups.restore(new, str(bundle), text.lower().replace("-", " "))
        self.assertTrue(result["adopted_key"])
        self.assertEqual(backups.key(new), text)
        self.assertEqual(self.ids(new), self.ids(self.use(self.cfg)))
        new = self.use(new)
        summary = sync.run(new)
        self.assertEqual(summary["frames"][0]["albums"][0]["added"], 2)
        self.assertEqual(self.media(new), self.media(self.cfg))

    def test_a_server_with_its_own_key_keeps_it(self):
        self.seed()
        header = backups.run(self.cfg)
        bundle = backups.export(self.cfg, header["id"], Path(self.tmps[0].name))
        text = backups.key(self.cfg)
        other = self.fresh()
        own = backups.key(other)
        result = backups.restore(other, str(bundle), text)
        self.assertTrue(result["own_key_kept"])
        self.assertEqual(backups.key(other), own)
        [safety] = [b for b in backups.list_backups(other)]
        self.assertEqual(safety["kind"], "pre-restore")
        self.assertEqual(safety["key_id"], backups.keys(other).key_id)

    def test_a_damaged_backup_changes_nothing(self):
        self.seed()
        header = backups.run(self.cfg)
        blob = next((backups.folder(self.cfg) / "store").glob("*/*"))
        data = bytearray(blob.read_bytes())
        data[-1] ^= 1
        blob.write_bytes(bytes(data))
        local.rename(self.cfg, self.album["id"], "Renamed")
        with self.assertRaises(sealed.Damaged):
            backups.restore(self.cfg, header["id"])
        self.assertEqual(local.saved_albums(self.cfg)[0]["name"], "Renamed")
        self.assertEqual(len(backups.list_backups(self.cfg)), 1)  # no safety backup either
        self.assertEqual(list(backups.folder(self.cfg).glob(".restore-*")), [])

    def test_a_backup_without_photos_leaves_the_photos_here(self):
        self.seed()
        config.save_settings({"backup_local_photos": "no"})
        header = backups.run(config.load())
        self.photo(self.album, "c.jpg", "green")
        backups.restore(config.load(), header["id"])
        self.assertEqual(sorted(p.name for p in local.album_dir(self.cfg, self.album["id"]).glob("*.jpg")), ["a.jpg", "b.jpg", "c.jpg"])

    def test_waits_for_a_running_sync_and_keeps_syncs_out(self):
        self.seed()
        header = backups.run(self.cfg)
        steps, stage = [], backups._stage

        def staging(*args):
            with self.assertRaises(sync.SyncBusy):
                sync.run(self.cfg)
            return stage(*args)

        with mock.patch.object(backups, "_stage", staging):
            with sync.exclusive(self.cfg):
                worker = threading.Thread(target=backups.restore, args=(self.cfg, header["id"], "", lambda s, p: steps.append(s)))
                worker.start()
                time.sleep(0.3)
                self.assertTrue(worker.is_alive())
                self.assertEqual(steps, ["Waiting for the running sync to finish"])
            worker.join(10)
        self.assertIn("Restoring", steps)

    def test_an_interrupted_restore_is_finished_at_start(self):
        self.seed()
        before = (self.cfg.data_dir / "local_albums.json").read_text()
        header = backups.run(self.cfg)
        local.rename(self.cfg, self.album["id"], "Renamed")
        (self.cfg.data_dir / "kiosk" / "f-1-user_settings.xml").write_text("<changed/>")
        with mock.patch.object(backups, "_replace_dir", side_effect=OSError("power cut")):
            with self.assertRaises(OSError):
                backups.restore(self.cfg, header["id"])
        [staging] = backups.folder(self.cfg).glob(".restore-*")
        self.assertTrue((staging / "journal.json").exists())
        backups.recover(self.cfg)
        self.assertEqual((self.cfg.data_dir / "local_albums.json").read_text(), before)
        self.assertEqual((self.cfg.data_dir / "kiosk" / "f-1-user_settings.xml").read_text(), "<map/>")
        self.assertEqual(len(self.media()), 2)
        self.assertEqual(list(backups.folder(self.cfg).glob(".restore-*")), [])

    def test_moved_data_dir_paths_are_rewritten(self):
        self.seed()
        db = sqlite3.connect(self.cfg.data_dir / "state.sqlite")
        for (path,) in db.execute("SELECT frame_path FROM items").fetchall():
            db.execute("UPDATE items SET frame_path = ? WHERE frame_path = ?", ("/elsewhere/frames/x/" + Path(path).name, path))
        db.commit()
        db.close()
        header = backups.run(self.cfg)
        backups.restore(self.cfg, header["id"])
        db = sqlite3.connect(self.cfg.data_dir / "state.sqlite")
        paths = [r[0] for r in db.execute("SELECT frame_path FROM items")]
        db.close()
        self.assertEqual(len(paths), 2)
        self.assertTrue(all(p.startswith(str(registry.web_media_dir(self.cfg.data_dir, self.frame.id))) for p in paths), paths)


class WebAndCliTest(BackupTestCase):
    def setUp(self):
        super().setUp()
        web.app.secret_key = b"test"
        self.client = web.app.test_client()

    def test_settings_page_back_up_download_and_upload(self):
        self.seed()
        page = self.client.get("/settings").get_data(as_text=True)
        self.assertIn("Automatic backups", page)
        self.assertIn(backups.key(self.cfg), page)
        self.assertIn("Not saved yet", page)
        self.assertIn("No backups yet", page)

        with mock.patch("reframe.web.threading.Thread", InlineThread):
            self.client.post("/backups/create")
        self.assertTrue(web._backup_job["done"], web._backup_job)
        self.assertNotIn("error", web._backup_job)
        [b] = backups.list_backups(self.cfg)
        page = self.client.get("/settings").get_data(as_text=True)
        self.assertIn("Backed up", page)
        self.assertIn(f"/backups/{b['id']}/download", page)

        resp = self.client.get(f"/backups/{b['id']}/download")
        data = resp.get_data()
        self.assertEqual(int(resp.headers["Content-Length"]), len(data))
        self.assertIn("attachment", resp.headers["Content-Disposition"])
        names = tarfile.open(fileobj=io.BytesIO(data)).getnames()
        self.assertEqual(names[:2], ["reframe-backup.json", "backup.rfb"])
        self.assertEqual(len(names), 4)

        key_file = self.client.get("/backups/key.txt").get_data(as_text=True)
        self.assertIn(backups.key(self.cfg), key_file)
        self.assertTrue(backups.status(self.cfg)["key_saved"])
        text = backups.key(self.cfg)

        new = self.fresh()
        wrong = self.client.post("/backups/upload", data=data, content_type="application/octet-stream",
                                 headers={"X-Backup-Key": sealed.new_key()})
        self.assertEqual(wrong.status_code, 400)
        self.assertIn("doesn't fit", wrong.get_json()["error"])
        with mock.patch("reframe.web.threading.Thread", InlineThread):
            ok = self.client.post("/backups/upload", data=data, content_type="application/octet-stream",
                                  headers={"X-Backup-Key": text})
        self.assertEqual(ok.get_json(), {"ok": True})
        self.assertNotIn("error", web._backup_job)
        self.assertEqual(backups.key(new), text)
        self.assertEqual(local.saved_albums(new)[0]["name"], "Uploads")
        self.assertEqual(list(backups.folder(new).glob(".upload-*")), [])

    def test_settings_save_and_restore_and_delete_buttons(self):
        self.seed()
        self.client.post("/settings", data={"backup_keep": "one"})
        self.client.post("/settings", data={"backup_local_photos": ["no", "yes"]})
        self.client.post("/settings", data={"backup_local_photos": ["no"]})
        cfg = config.load()
        self.assertEqual((cfg.backup_keep, cfg.backup_local_photos), ("one", "no"))
        header = backups.run(cfg)
        with mock.patch("reframe.web.threading.Thread", InlineThread):
            self.client.post(f"/backups/{header['id']}/restore")
        self.assertNotIn("error", web._backup_job)
        self.assertEqual(len(backups.list_backups(cfg)), 2)
        self.client.post(f"/backups/{header['id']}/delete")
        self.assertEqual([b["kind"] for b in backups.list_backups(cfg)], ["pre-restore"])

    def test_cli(self):
        self.seed()
        out = io.StringIO()

        def reframe(*argv):
            with mock.patch("sys.argv", ["reframe", "backup", *argv]), contextlib.redirect_stdout(out):
                cli.main()

        reframe("create")
        [b] = backups.list_backups(self.cfg)
        reframe("list")
        self.assertIn(b["id"], out.getvalue())
        reframe("key")
        text = backups.key(self.cfg)
        self.assertIn(text, out.getvalue())
        bundle = Path(self.tmps[0].name)
        reframe("export", b["id"], str(bundle))
        [file] = bundle.glob("reframe-backup-*.tar")

        new = self.fresh()
        with self.assertRaises(SystemExit):
            reframe("restore", str(file), "--yes")
        reframe("restore", str(file), "--key", text, "--yes")
        self.assertEqual(local.saved_albums(new)[0]["name"], "Uploads")
        self.use(self.cfg)
        reframe("delete", b["id"])
        self.assertEqual(backups.list_backups(self.cfg), [])


if __name__ == "__main__":
    unittest.main()
