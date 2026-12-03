"""Photo sizes and video multiples per frame, and syncing again when they change. Run: python -m unittest"""

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from reframe import agent, config, frames, sync, video
from reframe.frames import registry
from reframe.sources import Album, Listing, MediaItem

OLD_SCHEMA = """
CREATE TABLE items (
    frame_id TEXT NOT NULL, album_id TEXT NOT NULL, media_id TEXT NOT NULL, frame_path TEXT NOT NULL,
    first_seen REAL NOT NULL, last_seen REAL NOT NULL, missing_runs INTEGER NOT NULL DEFAULT 0, taken TEXT,
    PRIMARY KEY (frame_id, album_id, media_id)
);
"""


class Source:
    kind = "fake"

    def __init__(self, content):
        self.content = content  # album id -> item ids; ids starting with v are videos
        self.fetched: list[tuple[str, int]] = []

    def albums(self):
        return [Album(a, a.upper()) for a in self.content]

    def list_album(self, album):
        items = [MediaItem(id=i, mime_type="video/mp4" if i.startswith("v") else "image/jpeg") for i in self.content[album.id]]
        return Listing(album=album, items=items, complete=True)

    def fetch(self, item, dest, max_px):
        self.fetched.append((item.id, max_px))
        dest.write_text(f"{item.id}@{max_px}")


def fake_convert(src, max_px, multiple):
    dest = src.with_suffix(".conv.mp4")
    dest.write_text(f"{src.read_text()}/{multiple}")
    return dest


class SizesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["DATA_DIR"] = self.tmp.name
        self.cfg = config.load()

    def tearDown(self):
        self.tmp.cleanup()

    def kiosk(self, name="k"):
        frame = registry.add(self.cfg, name, "cozyla_adb", address="10.0.0.5:5555")
        frame.key = "showkey-" + name
        frame.kiosk = {"provisioned_at": 1, "start_url": "http://server:1992/show/" + frame.key}
        registry.update(self.cfg, frame)
        agent.ensure_key(self.cfg, frame)
        return frame

    def reload(self, frame):
        return registry.find(registry.load_all(self.cfg), frame.id)

    def set(self, frame, **display):
        frame = self.reload(frame)
        frame.display.update(display)
        registry.update(self.cfg, frame)
        return frame

    def report_screen(self, frame, **screen):
        agent.save_report(self.cfg, self.reload(frame), {"screen": {"on": True, **screen}})

    def files(self, frame):
        media = registry.web_media_dir(self.cfg.data_dir, frame.id)
        return {p.name: p.read_text() for p in media.iterdir()} if media.exists() else {}

    def sync(self, source):
        with mock.patch.object(sync.video, "convert", side_effect=fake_convert):
            summary = sync.run(self.cfg, source)
        self.assertEqual(summary["error"], "")
        return summary

    # Resolution order

    def test_type_defaults(self):
        k = self.kiosk()
        web = registry.add(self.cfg, "w", "web")
        folder = registry.add(self.cfg, "f", "folder", folder=str(Path(self.tmp.name) / "f"))
        adb = registry.add(self.cfg, "a", "cozyla_adb", address="10.0.0.6:5555")
        self.assertEqual([frames.photo_size(self.cfg, f) for f in (k, web, folder, adb)], [1280, 1920, 1920, 1280])
        self.assertEqual([frames.video_multiple(self.cfg, f) for f in (k, web, folder, adb)], [32, 2, 2, 32])
        self.assertEqual([frames.build(self.cfg, f).max_px for f in (k, web, folder, adb)], [1280, 1920, 1920, 1280])

    def test_setting_then_agent_report_then_default(self):
        k = self.kiosk()
        self.assertEqual(frames.photo_size(self.cfg, k), 1280)
        self.report_screen(k, width=1080, height=1920)
        self.assertEqual(frames.photo_size(self.cfg, k), 1920)
        k = self.set(k, photo_size="1024", video_multiple="16")
        self.assertEqual(frames.photo_size(self.cfg, k), 1024)
        self.assertEqual(frames.video_multiple(self.cfg, k), 16)
        self.assertEqual(frames.build(self.cfg, k).max_px, 1024)
        # A server-wide default counts as set too; the frame's own value wins over it.
        config.save_settings({"photo_size": "2000"})
        self.cfg = config.load()
        self.assertEqual(frames.photo_size(self.cfg, k), 1024)
        k = self.reload(k)
        k.display.pop("photo_size")
        registry.update(self.cfg, k)
        self.assertEqual(frames.photo_size(self.cfg, k), 2000)

    def test_the_settings_check_their_values(self):
        size, multiple = config.FRAME_SETTING["photo_size"], config.FRAME_SETTING["video_multiple"]
        self.assertIsNone(size.check(""))
        self.assertIsNotNone(size.check("100"))
        self.assertIsNotNone(size.check("big"))
        self.assertIsNone(size.typed(""))
        self.assertEqual(size.typed("1600"), 1600)
        self.assertIsNone(multiple.check("32"))
        self.assertIsNotNone(multiple.check("3"))

    # The agent's report

    def test_reported_screen_size_is_validated(self):
        k = self.kiosk()
        self.assertIsNone(agent.screen_size(self.cfg, k.id))
        self.report_screen(k)  # an agent that doesn't send it
        self.assertIsNone(agent.screen_size(self.cfg, k.id))
        self.report_screen(k, width=800, height=1280)
        self.assertEqual(agent.screen_size(self.cfg, k.id), (800, 1280))
        for bad in ({"width": 0, "height": 1280}, {"width": -800, "height": 1280}, {"width": 800.5, "height": 1280},
                    {"width": "800", "height": 1280}, {"width": True, "height": 1280}, {"width": 800},
                    {"width": 800, "height": 10 ** 6}):
            self.report_screen(k, **bad)
            self.assertIsNone(agent.screen_size(self.cfg, k.id), bad)
            self.assertEqual(frames.photo_size(self.cfg, k), 1280)

    def test_report_endpoint_keeps_the_size(self):
        from reframe import web

        k = self.kiosk()
        os.environ.pop("WEB_PASSWORD", None)
        client = web.app.test_client()
        client.post("/agent/v1/report", json={"screen": {"on": True, "width": 1280, "height": 800}},
                    headers={"Authorization": "Bearer " + self.reload(k).agent_key})
        self.assertEqual(agent.screen_size(self.cfg, k.id), (1280, 800))

    # ffmpeg

    def test_video_filter_uses_the_multiple(self):
        self.assertIn("crop=trunc(iw/32)*32:trunc(ih/32)*32", video.video_filter(1280, 32))
        self.assertIn("crop=trunc(iw/2)*2:trunc(ih/2)*2", video.video_filter(1920, 2))
        self.assertIn("iw*1920/max(iw\\,ih)", video.video_filter(1920, 2))
        self.assertIn("crop=trunc(iw/2)*2", video.video_filter(1920, 1))  # yuv420p needs even sides
        with mock.patch.object(video.subprocess, "run") as run:
            video.convert(Path("/x/in.mp4"), 1280, 16)
        args = run.call_args[0][0]
        self.assertIn("crop=trunc(iw/16)*16:trunc(ih/16)*16", args[args.index("-vf") + 1])

    def test_sync_converts_with_the_frames_multiple(self):
        k = self.kiosk()
        web = registry.add(self.cfg, "w", "web")
        self.sync(Source({"a": ["v1"]}))
        self.assertEqual(self.files(k), {"v1.mp4": "v1@1280/32"})
        self.assertEqual(self.files(web), {"v1.mp4": "v1@1920/2"})

    # Syncing again only when the size changes

    def test_changed_size_syncs_again_once(self):
        k = self.kiosk()
        source = Source({"a": ["p1", "v1"], "b": ["p1"]})
        self.sync(source)
        self.assertEqual(self.files(k), {"p1.jpg": "p1@1280", "v1.mp4": "v1@1280/32"})
        source.fetched.clear()
        self.sync(source)
        self.assertEqual(source.fetched, [])  # same size: nothing done

        self.report_screen(k, width=1080, height=1920)
        summary = self.sync(source)
        # p1 is in two albums but has one file, made again once, under a new name.
        self.assertEqual(sorted(source.fetched), [("p1", 1920), ("v1", 1920)])
        self.assertEqual(self.files(k), {"p1.1920.jpg": "p1@1920", "v1.1920-32.mp4": "v1@1920/32"})
        self.assertEqual(sum(a["resized"] for a in summary["frames"][0]["albums"]), 2)
        self.assertEqual(sync.counts(self.cfg), {k.id: 2})
        source.fetched.clear()
        self.sync(source)
        self.assertEqual(source.fetched, [])

        # Only the multiple changes: only the video is made again.
        self.set(k, video_multiple="16")
        self.sync(source)
        self.assertEqual(source.fetched, [("v1", 1920)])
        self.assertEqual(self.files(k), {"p1.1920.jpg": "p1@1920", "v1.1920-16.mp4": "v1@1920/16"})

        # Removing still finds the renamed files.
        source.content = {"a": ["p2"], "b": ["p2"]}
        for _ in range(sync.REMOVE_AFTER_RUNS + sync.MASS_EXTRA_RUNS):
            self.sync(source)
        self.assertEqual(self.files(k), {"p2.jpg": "p2@1920"})

    def test_videos_left_as_they_come_are_not_made_again(self):
        f = registry.add(self.cfg, "w", "web", display={"convert_videos": "no"})
        source = Source({"a": ["v1"]})
        self.sync(source)
        self.set(f, photo_size="800")
        source.fetched.clear()
        self.sync(source)
        self.assertEqual(source.fetched, [])

    def test_upgrade_keeps_files_made_at_the_old_fixed_size(self):
        k = self.kiosk()
        media = registry.web_media_dir(self.cfg.data_dir, k.id)
        media.mkdir(parents=True)
        db = sqlite3.connect(self.cfg.data_dir / "state.sqlite")
        db.executescript(OLD_SCHEMA)
        for album, media_id, name in (("a", "p1", "p1.jpg"), ("a", "v1", "v1.mp4"), ("b", "p1", "p1.jpg")):
            (media / name).write_text("old")
            db.execute("INSERT INTO items VALUES (?, ?, ?, ?, 0, 0, 0, NULL)", (k.id, album, media_id, str(media / name)))
        db.commit()
        db.close()

        source = Source({"a": ["p1", "v1"], "b": ["p1"]})
        self.sync(source)
        self.assertEqual(source.fetched, [])  # 1280, and 32 for videos, is what they got
        self.report_screen(k, width=800, height=1280)  # an agent that reports the panel
        self.sync(source)
        self.assertEqual(source.fetched, [])
        db = sync._db(self.cfg)
        self.assertEqual({tuple(r) for r in db.execute("SELECT media_id, size FROM items")}, {("p1", "1280"), ("v1", "1280/32")})
        db.close()

        # Once it's recorded, a change still makes them again.
        self.set(k, photo_size="1600")
        self.sync(source)
        self.assertEqual(sorted(source.fetched), [("p1", 1600), ("v1", 1600)])

    def test_upgrade_doesnt_convert_a_browser_frames_videos_again(self):
        # They were cropped to 32 before; the new default of 2 isn't worth converting them all again.
        web = registry.add(self.cfg, "w", "web")
        media = registry.web_media_dir(self.cfg.data_dir, web.id)
        media.mkdir(parents=True)
        db = sqlite3.connect(self.cfg.data_dir / "state.sqlite")
        db.executescript(OLD_SCHEMA)
        (media / "v1.mp4").write_text("old")
        db.execute("INSERT INTO items VALUES (?, 'a', 'v1', ?, 0, 0, 0, NULL)", (web.id, str(media / "v1.mp4")))
        db.commit()
        db.close()

        source = Source({"a": ["v1"]})
        self.sync(source)
        self.assertEqual(source.fetched, [])

    def test_failed_resize_keeps_the_old_file_and_tries_again(self):
        k = self.kiosk()
        source = Source({"a": ["p1"]})
        self.sync(source)
        self.set(k, photo_size="1600")
        with mock.patch.object(source, "fetch", side_effect=RuntimeError("down")):
            summary = self.sync(source)
        self.assertEqual(summary["frames"][0]["albums"][0]["failed"], 1)
        self.assertEqual(self.files(k), {"p1.jpg": "p1@1280"})
        self.sync(source)
        self.assertEqual(self.files(k), {"p1.1600.jpg": "p1@1600"})

    def test_dry_run_resizes_nothing(self):
        k = self.kiosk()
        source = Source({"a": ["p1"]})
        self.sync(source)
        self.set(k, photo_size="1600")
        with mock.patch.object(sync.video, "convert", side_effect=fake_convert):
            summary = sync.run(self.cfg, source, dry_run=True)
        self.assertEqual(summary["frames"][0]["albums"][0]["resized"], 1)
        self.assertEqual(self.files(k), {"p1.jpg": "p1@1280"})
        source.fetched.clear()
        self.sync(source)
        self.assertEqual(source.fetched, [("p1", 1600)])


if __name__ == "__main__":
    unittest.main()
