"""
Tests for the BUILT one-file script (smart_replays.py), run without OBS and without Windows.

OBS (`obspython`), `winsound` and `ctypes.windll` are replaced by small fakes, so what is checked is the real merged
script: names that collide or are missing after `build_script.py` show up here as errors.
Not covered: the Tk pop-up window itself, real OBS property rendering, real winsound playback, the real registry.

Run from the repository root:   python -m unittest discover -s tests -v
"""

import ctypes
import importlib.util
import io
import json
import sys
import tempfile
import time
import types
import unittest
import wave
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


class FakeSettings:
    """obs_data_t stand-in: user values over defaults."""

    def __init__(self):
        self.values = {}
        self.defaults = {}

    def get(self, name, fallback):
        return self.values.get(name, self.defaults.get(name, fallback))


class FakeObs(types.ModuleType):
    """Only the obs_data_* calls the script uses on the tested paths are real; everything else is a MagicMock."""

    def __init__(self):
        super().__init__("obspython")
        self.saved = []
        self.get_version = "31.0.1"

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        m = mock.MagicMock(name=name)
        setattr(self, name, m)
        return m

    def obs_get_version_string(self):
        return self.get_version

    def obs_data_get_bool(self, s, n):
        return bool(s.get(n, False))

    def obs_data_get_string(self, s, n):
        return s.get(n, "")

    def obs_data_get_int(self, s, n):
        return int(s.get(n, 0))

    def obs_data_set_default_bool(self, s, n, v):
        s.defaults[n] = v

    obs_data_set_default_string = obs_data_set_default_int = obs_data_set_default_bool

    def obs_frontend_replay_buffer_active(self):
        return True

    def obs_frontend_replay_buffer_save(self):
        self.saved.append(True)


def load_script():
    fake_obs = FakeObs()
    fake_winsound = types.ModuleType("winsound")
    fake_winsound.SND_FILENAME, fake_winsound.SND_ASYNC, fake_winsound.SND_NODEFAULT = 0x20000, 1, 2
    fake_winsound.PlaySound = mock.MagicMock()
    sys.modules["obspython"] = fake_obs
    sys.modules["winsound"] = fake_winsound
    if not hasattr(ctypes, "windll"):
        ctypes.windll = mock.MagicMock()
    try:
        import tkinter  # noqa: F401  (only imported by the script; the pop-up window is not tested here)
    except ImportError:
        sys.modules["tkinter"] = mock.MagicMock()

    spec = importlib.util.spec_from_file_location("smart_replays_under_test", ROOT / "smart_replays.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, fake_obs, fake_winsound


sr, OBS, WINSOUND = load_script()


def fresh_settings(**overrides) -> FakeSettings:
    s = FakeSettings()
    sr.script_defaults(s)
    s.values.update(overrides)
    sr.VARIABLES.script_settings = s
    return s


class SanitizeTests(unittest.TestCase):
    def test_launcher_titles(self):
        cases = {
            "DOOM: The Dark Ages": "DOOM - The Dark Ages",
            "Marvel\u2019s Spider-Man": "Marvel\u2019s Spider-Man",
            "Cyberpunk 2077\u2122": "Cyberpunk 2077",
            "What/If|100%?": "What-If-100",
            "  Trailing dots...  ": "Trailing dots",
            "A\x00B\tC": "AB C",
        }
        for raw, expected in cases.items():
            self.assertEqual(sr.sanitize_game_name(raw), expected, raw)

    def test_result_never_contains_forbidden_characters(self):
        out = sr.sanitize_game_name('<>:"/\\|?*% x')
        self.assertFalse(any(c in out for c in sr.CONSTANTS.FILENAME_PROHIBITED_CHARS), out)

    def test_reserved_and_empty_and_long(self):
        self.assertEqual(sr.sanitize_game_name("CON"), "CON_")
        self.assertEqual(sr.sanitize_game_name("???"), "")
        self.assertLessEqual(len(sr.sanitize_game_name("x" * 500)), sr.GAME_NAME_MAX_LENGTH)


class VdfTests(unittest.TestCase):
    NEW_LIBRARYFOLDERS = '''"libraryfolders"
{
\t"0"
\t{
\t\t"path"\t\t"C:\\\\Program Files (x86)\\\\Steam"
\t\t"label"\t\t""
\t\t"apps"
\t\t{
\t\t\t"228980"\t\t"123"
\t\t}
\t}
\t"1"
\t{
\t\t"path"\t\t"D:\\\\SteamLibrary"
\t}
}'''
    OLD_LIBRARYFOLDERS = '''"LibraryFolders"
{
\t"TimeNextStatsReport"\t\t"1700000000"
\t"ContentStatsID"\t\t"123"
\t"1"\t\t"E:\\\\Games\\\\Steam"
}'''
    ACF = '''"AppState"
{
\t"appid"\t\t"1422450"
\t"Universe"\t\t"1"
\t"name"\t\t"Deadlock"
\t"installdir"\t\t"Deadlock"
\t"UserConfig"
\t{
\t\t"language"\t\t"english"
\t}
}'''

    def test_new_layout(self):
        self.assertEqual(sr.parse_steam_library_paths(self.NEW_LIBRARYFOLDERS),
                         ["C:\\Program Files (x86)\\Steam", "D:\\SteamLibrary"])

    def test_old_layout_ignores_non_numeric_keys(self):
        self.assertEqual(sr.parse_steam_library_paths(self.OLD_LIBRARYFOLDERS), ["E:\\Games\\Steam"])

    def test_appmanifest(self):
        self.assertEqual(sr.parse_steam_appmanifest(self.ACF), ("Deadlock", "Deadlock"))
        self.assertIsNone(sr.parse_steam_appmanifest('"AppState" { "appid" "1" }'))

    def test_malformed_input_raises_value_error(self):
        for bad in ('"a" {', '}', '"a"', '{ "a" "b" }'):
            with self.assertRaises(ValueError, msg=bad):
                sr.parse_vdf(bad)


class GameIndexTests(unittest.TestCase):
    def test_exe_deep_inside_install_folder_resolves(self):
        idx = sr.GameIndex()
        idx.add(sr.GameEntry("Deadlock", r"D:\SteamLibrary\steamapps\common\Deadlock", "steam"))
        hit = idx.lookup(r"d:/steamlibrary/steamapps/common/deadlock/game/bin/win64/project8.exe")
        self.assertEqual(hit.name, "Deadlock")
        self.assertIsNone(idx.lookup(r"D:\SteamLibrary\steamapps\common\Other\x.exe"))
        self.assertIsNone(idx.lookup(r"D:\SteamLibrary\steamapps\common\DeadlockExtra\x.exe"))

    def test_drive_root_and_empty_entries_are_rejected(self):
        idx = sr.GameIndex()
        self.assertFalse(idx.add(sr.GameEntry("Bad", "D:\\", "gog")))
        self.assertFalse(idx.add(sr.GameEntry("Bad", "", "gog")))
        self.assertEqual(len(idx), 0)

    def test_lower_priority_number_wins(self):
        idx = sr.GameIndex()
        idx.add(sr.GameEntry("Some DLC", r"C:\Games\X", "epic", 2))
        idx.add(sr.GameEntry("X", r"C:\Games\X", "epic", 0))
        idx.add(sr.GameEntry("Later DLC", r"C:\Games\X", "epic", 2))
        self.assertEqual(idx.lookup(r"C:\Games\X\x.exe").name, "X")


class DiscoveryTests(unittest.TestCase):
    def test_steam_two_libraries(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            root, lib2 = tmp / "Steam", tmp / "SteamLibrary"
            for lib in (root, lib2):
                (lib / "steamapps" / "common").mkdir(parents=True)
            vdf = '"libraryfolders" { "0" { "path" "%s" } "1" { "path" "%s" } }' % (
                str(root).replace("\\", "\\\\"), str(lib2).replace("\\", "\\\\"))
            (root / "steamapps" / "libraryfolders.vdf").write_text(vdf, encoding="utf-8")
            (root / "steamapps" / "appmanifest_1.acf").write_text(
                '"AppState" { "name" "Game One" "installdir" "GameOne" }', encoding="utf-8")
            (lib2 / "steamapps" / "appmanifest_2.acf").write_text(
                '"AppState" { "name" "Game: Two" "installdir" "Two" }', encoding="utf-8")
            (lib2 / "steamapps" / "appmanifest_3.acf").write_text("garbage {", encoding="utf-8")

            entries = sr.discover_steam_games(root)
            self.assertEqual(sorted(e.name for e in entries), ["Game One", "Game: Two"])

            cache = sr.GameIndexCache([lambda: sr.discover_steam_games(root)])
            cache.get()
            exe = lib2 / "steamapps" / "common" / "Two" / "bin" / "two.exe"
            self.assertEqual(cache.lookup(exe), "Game - Two")  # sanitized for use as a folder / file name

    def test_missing_steam_is_not_an_error(self):
        self.assertEqual(sr.discover_steam_games(Path("/definitely/not/here")), [])

    def test_epic_items(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "a.item").write_text(json.dumps({
                "DisplayName": "Epic Game", "InstallLocation": "C:\\Epic\\EpicGame",
                "AppName": "Main", "MainGameAppName": "Main", "AppCategories": ["public", "games"]}),
                encoding="utf-8-sig")
            (Path(tmp) / "b.item").write_text(json.dumps({
                "DisplayName": "Epic Game DLC", "InstallLocation": "C:\\Epic\\EpicGame",
                "AppName": "Dlc", "MainGameAppName": "Main"}), encoding="utf-8")
            (Path(tmp) / "c.item").write_text("not json", encoding="utf-8")
            (Path(tmp) / "d.item").write_text(json.dumps({"DisplayName": "No location"}), encoding="utf-8")

            entries = sr.discover_epic_games(tmp)
            self.assertEqual(len(entries), 2)
            idx = sr.build_game_index([lambda: entries])
            self.assertEqual(idx.lookup("C:\\Epic\\EpicGame\\Binaries\\Win64\\g.exe").name, "Epic Game")

    def test_failing_discoverer_does_not_block_others(self):
        def boom():
            raise RuntimeError("registry exploded")

        idx = sr.build_game_index([boom, lambda: [sr.GameEntry("Ok", r"C:\Ok", "gog")]])
        self.assertEqual(idx.lookup(r"C:\Ok\ok.exe").name, "Ok")


class WindowsProgramsTests(unittest.TestCase):
    def test_record_filtering(self):
        p = sr.parse_uninstall_record
        ok = p({"DisplayName": "VALORANT", "InstallLocation": '"C:\\Riot Games\\VALORANT\\"', "Publisher": "Riot Games"})
        self.assertEqual((ok.name, ok.install_dir, ok.source), ("VALORANT", "C:\\Riot Games\\VALORANT", "windows"))
        bad = [
            {"DisplayName": "Microsoft Visual C++ 2015 Redistributable", "InstallLocation": "C:\\X"},
            {"DisplayName": "Steam App 1422450", "InstallLocation": "C:\\X"},
            {"DisplayName": "Hidden", "InstallLocation": "C:\\X", "SystemComponent": 1},
            {"DisplayName": "Office", "InstallLocation": "C:\\X", "Publisher": "Microsoft Corporation"},
            {"DisplayName": "No folder", "InstallLocation": ""},
            {"DisplayName": "Broad", "InstallLocation": "C:\\Program Files"},
            {"DisplayName": "Broad", "InstallLocation": "C:\\Program Files (x86)\\"},
            {"DisplayName": "Root", "InstallLocation": "D:\\"},
            {"DisplayName": None, "InstallLocation": "C:\\X"},
        ]
        for rec in bad:
            self.assertIsNone(p(rec), rec)

    def test_launcher_entries_beat_windows_entries_and_option_is_switchable(self):
        recs = [{"DisplayName": "Windows Name", "InstallLocation": "C:\\G\\Game"}]
        idx = sr.build_game_index([lambda: [sr.GameEntry("Steam Name", "C:\\G\\Game", "steam")],
                                   lambda: sr.discover_windows_programs(recs)])
        self.assertEqual(idx.lookup("C:\\G\\Game\\g.exe").name, "Steam Name")

        cache = sr.GameIndexCache()
        self.assertTrue(cache.configure(False))
        self.assertFalse(cache.configure(False))
        self.assertEqual(len(cache._discoverers), 3)
        self.assertTrue(cache.configure(True))
        self.assertEqual(len(cache._discoverers), 4)


class GameIndexCacheTests(unittest.TestCase):
    def test_lookup_never_scans(self):
        calls = []

        def discover():
            calls.append(1)
            return [sr.GameEntry("G", r"C:\G", "steam")]

        cache = sr.GameIndexCache([discover])
        self.assertIsNone(cache.lookup(r"C:\G\g.exe"))  # not built yet: no scan, no answer
        self.assertEqual(calls, [])
        cache.get()
        self.assertEqual(cache.lookup(r"C:\G\g.exe"), "G")
        self.assertIsNone(cache.lookup(r"C:\Unknown\u.exe"))
        self.assertEqual(len(calls), 1, "a miss must not rescan")
        cache.get(force=True)
        self.assertEqual(len(calls), 2)

    def test_prewarm_builds_once_in_background(self):
        calls = []
        cache = sr.GameIndexCache([lambda: calls.append(1) or [sr.GameEntry("G", r"C:\G", "steam")]])
        self.assertTrue(cache.prewarm())
        deadline = time.monotonic() + 5
        while cache._index is None and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(cache.lookup(r"C:\G\g.exe"), "G")
        self.assertFalse(cache.prewarm())
        self.assertEqual(len(calls), 1)

    def test_script_update_prewarms_only_when_enabled(self):
        with mock.patch.object(sr.GAME_INDEX_CACHE, "prewarm") as prewarm:
            sr.script_update(fresh_settings())
            prewarm.assert_not_called()
            sr.script_update(fresh_settings(**{sr.PN.PROP_CLIPS_DETECT_GAME_NAMES: True}))
            prewarm.assert_called_once()

    def test_describe(self):
        cache = sr.GameIndexCache([lambda: [sr.GameEntry("A", r"C:\A", "steam"), sr.GameEntry("B", r"C:\B", "gog")]])
        self.assertIn("not been scanned", cache.describe())
        cache.get()
        self.assertIn("2 installed games", cache.describe())


class ClipNameTests(unittest.TestCase):
    # POSIX-style paths: on the Linux machine running these tests, Path(r"C:\x") is a single odd file name.
    EXE = Path("/games/steamapps/common/Deadlock/game/bin/win64/project8.exe")

    def test_priority_alias_then_game_then_exe(self):
        aliases = {Path("/games/steamapps/common/Deadlock"): "DeadLock"}
        self.assertEqual(sr.resolve_process_clip_name(self.EXE, aliases, lambda p: "From Launcher"), "DeadLock")
        self.assertEqual(sr.resolve_process_clip_name(self.EXE, {}, lambda p: "From Launcher"), "From Launcher")
        self.assertEqual(sr.resolve_process_clip_name(self.EXE, {}, lambda p: None), "project8")
        self.assertEqual(sr.resolve_process_clip_name(self.EXE, {}, None), "project8")

    def test_failing_lookup_falls_back_to_exe_name(self):
        def boom(_):
            raise OSError("disk gone")

        self.assertEqual(sr.resolve_process_clip_name(self.EXE, {}, boom), "project8")

    def test_gen_clip_base_name_honours_switches(self):
        aliases = {Path("/games/steamapps/common/Deadlock"): "DeadLock"}
        sr.VARIABLES.aliases = aliases
        lookup = mock.Mock(return_value="From Launcher")
        with mock.patch.object(sr, "get_foreground_app", return_value=sr.AppSample(path=str(self.EXE))), \
                mock.patch.object(sr.GAME_INDEX_CACHE, "lookup", lookup):
            fresh_settings(**{sr.PN.PROP_CLIPS_USE_ALIASES: True})
            self.assertEqual(sr.gen_clip_base_name(sr.ClipNamingModes.CURRENT_PROCESS), "DeadLock")
            lookup.assert_not_called()

            fresh_settings(**{sr.PN.PROP_CLIPS_USE_ALIASES: False})
            self.assertEqual(sr.gen_clip_base_name(sr.ClipNamingModes.CURRENT_PROCESS), "project8")

            fresh_settings(**{sr.PN.PROP_CLIPS_USE_ALIASES: False, sr.PN.PROP_CLIPS_DETECT_GAME_NAMES: True})
            self.assertEqual(sr.gen_clip_base_name(sr.ClipNamingModes.CURRENT_PROCESS), "From Launcher")
        sr.VARIABLES.aliases = {}


class MoveClipTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.clip = self.base / "Replay 2025-01-01 12-00-00.mkv"
        self.clip.write_bytes(b"clip")
        self.addCleanup(self._tmp.cleanup)
        patches = [
            mock.patch.object(sr, "get_last_replay_file_name", side_effect=lambda: str(self.clip)),
            mock.patch.object(sr, "get_foreground_app",
                              return_value=sr.AppSample(path="/games/Some Game/some_game.exe")),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        sr.VARIABLES.aliases = {}

    def settings(self, **kw):
        on = {sr.PN.PROP_CLIPS_USE_TEMPLATE: True, sr.PN.PROP_CLIPS_SAVE_TO_FOLDER: True,
              sr.PN.PROP_CLIPS_USE_ALIASES: True, sr.PN.PROP_CLIPS_ENABLE_HOTKEYS: True}
        return fresh_settings(**{sr.PN.PROP_CLIPS_BASE_PATH: str(self.base),
                                 sr.PN.PROP_CLIPS_FILENAME_TEMPLATE: "%NAME_clip", **on, **kw})

    def test_factory_defaults_leave_the_clip_untouched(self):
        fresh_settings(**{sr.PN.PROP_CLIPS_BASE_PATH: str(self.base)})
        _, new_path = sr.move_clip_file(sr.ClipNamingModes.CURRENT_PROCESS)
        self.assertEqual(new_path, self.clip)
        self.assertEqual([p.name for p in self.base.iterdir()], [self.clip.name])

    def test_all_features_on_rename_and_sort(self):
        self.settings()
        _, new_path = sr.move_clip_file(sr.ClipNamingModes.CURRENT_PROCESS)
        self.assertEqual(new_path, self.base / "some_game" / "some_game_clip.mkv")
        self.assertTrue(new_path.is_file())
        self.assertFalse(self.clip.exists())

    def test_template_off_keeps_obs_file_name_but_still_sorts(self):
        self.settings(**{sr.PN.PROP_CLIPS_USE_TEMPLATE: False})
        _, new_path = sr.move_clip_file(sr.ClipNamingModes.CURRENT_PROCESS)
        self.assertEqual(new_path, self.base / "some_game" / "Replay 2025-01-01 12-00-00.mkv")

    def test_replace_prefix_keeps_the_rest_of_the_obs_name(self):
        self.clip.rename(self.base / "Replay_2026-12-20(Sunday)_10-07-41-[1920x1080@180].mp4")
        self.clip = self.base / "Replay_2026-12-20(Sunday)_10-07-41-[1920x1080@180].mp4"
        self.settings(**{sr.PN.PROP_CLIPS_USE_TEMPLATE: False, sr.PN.PROP_CLIPS_SAVE_TO_FOLDER: False,
                         sr.PN.PROP_CLIPS_REPLACE_PREFIX: True})
        _, new_path = sr.move_clip_file(sr.ClipNamingModes.CURRENT_PROCESS)
        self.assertEqual(new_path.name, "some_game_2026-12-20(Sunday)_10-07-41-[1920x1080@180].mp4")
        self.assertEqual(new_path.parent, self.base)

    def test_replace_prefix_leaves_other_names_alone_and_template_wins(self):
        self.settings(**{sr.PN.PROP_CLIPS_USE_TEMPLATE: False, sr.PN.PROP_CLIPS_SAVE_TO_FOLDER: False,
                         sr.PN.PROP_CLIPS_REPLACE_PREFIX: True, sr.PN.PROP_CLIPS_PREFIX_TO_REPLACE: "Other"})
        _, new_path = sr.move_clip_file(sr.ClipNamingModes.CURRENT_PROCESS)
        self.assertEqual(new_path, self.clip)  # "Replay 2025-..." does not start with "Other"
        self.settings(**{sr.PN.PROP_CLIPS_SAVE_TO_FOLDER: False, sr.PN.PROP_CLIPS_REPLACE_PREFIX: True,
                         sr.PN.PROP_CLIPS_PREFIX_TO_REPLACE: "Replay"})
        _, new_path = sr.move_clip_file(sr.ClipNamingModes.CURRENT_PROCESS)
        self.assertEqual(new_path.name, "some_game_clip.mkv")

    def test_replace_filename_prefix(self):
        f = sr.replace_filename_prefix
        self.assertEqual(f("replay_x", "Replay", "Apex"), "Apex_x")
        self.assertEqual(f("Replay", " Replay ", "Apex"), "Apex")
        for args in (("Clip_x", "Replay", "Apex"), ("Replay_x", "", "Apex"), ("Replay_x", "Replay", "")):
            self.assertIsNone(f(*args))

    def test_everything_off_leaves_the_clip_untouched(self):
        self.settings(**{sr.PN.PROP_CLIPS_USE_TEMPLATE: False, sr.PN.PROP_CLIPS_SAVE_TO_FOLDER: False})
        with mock.patch.object(sr, "gen_clip_base_name") as gen:
            _, new_path = sr.move_clip_file(sr.ClipNamingModes.CURRENT_PROCESS)
            gen.assert_not_called()
        self.assertEqual(new_path, self.clip)
        self.assertEqual(sorted(p.name for p in self.base.iterdir()), [self.clip.name])  # no "(1)" copy

    def test_template_on_folder_off_collision_gets_a_suffix(self):
        (self.base / "some_game_clip.mkv").write_bytes(b"old")
        self.settings(**{sr.PN.PROP_CLIPS_SAVE_TO_FOLDER: False})
        _, new_path = sr.move_clip_file(sr.ClipNamingModes.CURRENT_PROCESS)
        self.assertEqual(new_path.name, "some_game_clip (1).mkv")

    def test_hotkeys_switch(self):
        sr.CONSTANTS.CLIPS_FORCE_MODE_LOCK.acquire(False) and sr.CONSTANTS.CLIPS_FORCE_MODE_LOCK.release()
        OBS.saved.clear()
        self.settings(**{sr.PN.PROP_CLIPS_ENABLE_HOTKEYS: False})
        sr.save_buffer_with_force_mode(sr.ClipNamingModes.CURRENT_SCENE)
        self.assertEqual(OBS.saved, [])
        self.assertFalse(sr.CONSTANTS.CLIPS_FORCE_MODE_LOCK.locked())

        self.settings()
        sr.save_buffer_with_force_mode(sr.ClipNamingModes.CURRENT_SCENE)
        self.assertEqual(OBS.saved, [True])
        sr.CONSTANTS.CLIPS_FORCE_MODE_LOCK.release()
        sr.VARIABLES.force_mode = None


class DefaultsTests(unittest.TestCase):
    def test_new_features_are_opt_in(self):
        s = fresh_settings()
        for name in (sr.PN.PROP_CLIPS_SAVE_TO_FOLDER, sr.PN.PROP_CLIPS_ENABLE_HOTKEYS,
                     sr.PN.PROP_CLIPS_USE_TEMPLATE, sr.PN.PROP_CLIPS_USE_ALIASES):
            self.assertFalse(s.get(name, None), name)
        self.assertFalse(s.get(sr.PN.PROP_CLIPS_DETECT_GAME_NAMES, None))
        self.assertFalse(s.get(sr.PN.PROP_NOTIFY_CLIPS_ON_SUCCESS, None))
        self.assertFalse(s.get(sr.PN.PROP_POPUP_CLIPS_ON_SUCCESS, None))
        self.assertEqual(s.get(sr.PN.PROP_POPUP_THEME, None), "nvidia")

    def test_all_property_names_are_unique(self):
        names = [v for k, v in vars(sr.PropertiesNames).items() if not k.startswith("_")]
        self.assertEqual(len(names), len(set(names)))

    def test_script_properties_builds_without_errors(self):
        fresh_settings()
        sr.script_properties()


class SoundTests(unittest.TestCase):
    def test_synthesized_wav_is_valid_and_not_clipped(self):
        for kind in (sr.SOUND_SUCCESS, sr.SOUND_FAILURE):
            data = sr.default_sound_bytes(kind)
            with wave.open(io.BytesIO(data)) as w:
                self.assertEqual((w.getnchannels(), w.getsampwidth(), w.getframerate()), (1, 2, 44100))
                frames = w.readframes(w.getnframes())
                self.assertGreater(w.getnframes() / w.getframerate(), 0.3)
                self.assertLess(w.getnframes() / w.getframerate(), 1.0)
            import array
            pcm = array.array("h", frames)
            self.assertGreater(max(abs(x) for x in pcm), 10000)
            self.assertLess(max(abs(x) for x in pcm), 32767 * 0.6)
            self.assertLess(abs(pcm[-1]), 200, "the sound must fade to silence (no click)")

    def test_synthesis_is_deterministic_and_rejects_bad_notes(self):
        self.assertEqual(sr.default_sound_bytes("success"), sr.default_sound_bytes("success"))
        with self.assertRaises(ValueError):
            sr.synthesize_wav(())
        with self.assertRaises(ValueError):
            sr.synthesize_wav(((0.0, 0.1),))
        with self.assertRaises(ValueError):
            sr.default_sound_bytes("nope")

    def test_pick_sound_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            mine = Path(tmp) / "mine.wav"
            mine.write_bytes(b"RIFF")
            cache = Path(tmp) / "cache"
            self.assertEqual(sr.pick_sound_file(str(mine), "success", cache), (mine, False))
            for custom in ("", "   ", None, str(Path(tmp) / "missing.wav")):
                path, is_default = sr.pick_sound_file(custom, "success", cache)
                self.assertTrue(is_default)
                self.assertTrue(path.is_file())
            self.assertEqual(sr.ensure_default_sound_file("success", cache),
                             sr.ensure_default_sound_file("success", cache))
            self.assertEqual([p.suffix for p in cache.iterdir()].count(".tmp"), 0)

    def test_play_notification_sound_uses_custom_then_default(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(sr, "play_sound") as play:
            mine = Path(tmp) / "mine.wav"
            mine.write_bytes(b"RIFF")
            fresh_settings(**{sr.PN.PROP_NOTIFY_CLIPS_ON_SUCCESS_PATH: str(mine)})
            sr.play_notification_sound(True)
            play.assert_called_with(mine)

            fresh_settings()
            sr.play_notification_sound(False)
            played = play.call_args[0][0]
            self.assertTrue(Path(played).is_file())
            self.assertTrue(Path(played).name.startswith("failure_"))

    def test_play_sound_flags(self):
        sr.play_sound(r"C:\x.wav")
        WINSOUND.PlaySound.assert_called_with(
            r"C:\x.wav", WINSOUND.SND_FILENAME | WINSOUND.SND_ASYNC | WINSOUND.SND_NODEFAULT)


class PopupThemeTests(unittest.TestCase):
    def test_default_theme_equals_the_previous_hardcoded_look(self):
        t = sr.resolve_popup_theme("nvidia")
        self.assertEqual((t.bg, t.success, t.failure), ("#000000", "#78B900", "#C00000"))

    def test_every_preset_is_valid_and_distinct_from_the_transparency_key(self):
        for theme_id, (label, theme) in sr.POPUP_THEMES.items():
            for color in (theme.bg, theme.text, theme.success, theme.failure):
                self.assertEqual(sr.normalize_hex_color(color, "#123456"), color.upper(), (theme_id, color))
                self.assertNotEqual(color.upper(), sr.POPUP_TRANSPARENT_KEY.upper())

    def test_normalize_hex_color(self):
        n = sr.normalize_hex_color
        self.assertEqual(n("#abcdef", "#111111"), "#ABCDEF")
        self.assertEqual(n(" 78b900 ", "#111111"), "#78B900")
        for bad in ("", "#12345", "#1234567", "red", "#GGGGGG", None, 5):
            self.assertEqual(n(bad, "#111111"), "#111111", bad)
        self.assertEqual(n("#000001", "#111111"), "#000000")

    def test_custom_theme_falls_back_per_color(self):
        t = sr.resolve_popup_theme("custom", "#112233", "nonsense", "#445566", "")
        self.assertEqual((t.bg, t.text, t.success, t.failure), ("#112233", "#FFFFFF", "#445566", "#C00000"))

    def test_unknown_theme_id_uses_default(self):
        self.assertEqual(sr.resolve_popup_theme("does-not-exist"), sr.resolve_popup_theme("nvidia"))
        self.assertEqual(sr.resolve_popup_theme(None), sr.resolve_popup_theme("nvidia"))

    def test_json_round_trip_and_garbage(self):
        t = sr.resolve_popup_theme("midnight")
        self.assertEqual(sr.theme_from_json(sr.theme_to_json(t)), t)
        for garbage in (None, "", "{", "[]", "123", '{"bg": 5}'):
            self.assertEqual(sr.theme_from_json(garbage), sr.resolve_popup_theme("nvidia"), garbage)

    def test_show_popup_passes_theme_and_accent_to_the_popup_process(self):
        fresh_settings(**{sr.PN.PROP_POPUP_THEME: "light"})
        with mock.patch.object(sr, "get_obs_config", return_value="C:\\Python"), \
                mock.patch.object(sr.subprocess, "Popen") as popen:
            sr.show_popup("Clip not saved", "More in the logs.", False)
        argv = popen.call_args[0][0]
        self.assertEqual(argv[2:4], ["Clip not saved", "More in the logs."])
        self.assertEqual(argv[4], "#C62828")
        self.assertEqual(sr.theme_from_json(argv[5]), sr.resolve_popup_theme("light"))


class AppIdentityTests(unittest.TestCase):
    def test_dominant_sample_counts_by_application_and_prefers_the_newest_on_ties(self):
        a1, a2 = sr.AppSample(path="C:\\G\\a.exe", title="new"), sr.AppSample(path="C:\\G\\A.EXE", title="old")
        b = sr.AppSample(path="C:\\G\\b.exe")
        nameless = sr.AppSample(title="only a title")
        self.assertEqual(sr.dominant_sample([b, a1, a2, nameless]), a1)  # a: 2 samples (case-insensitive) vs b: 1
        self.assertEqual(sr.dominant_sample([b, a1]), b)  # tie: the newest sample (first in the list) wins
        self.assertIsNone(sr.dominant_sample([nameless, sr.AppSample()]))
        self.assertIsNone(sr.dominant_sample([]))

    def test_exe_name_is_used_when_the_path_is_unknown(self):
        sample = sr.AppSample(exe_name="Game.exe")
        self.assertEqual(sample.key, "game.exe")
        self.assertTrue(sr.AppSample().is_empty)
        self.assertFalse(sr.AppSample(title="x").is_empty)

    def test_match_title_rule(self):
        rules = [("minecraft", "Minecraft"), ("Valo", "Valorant")]
        self.assertEqual(sr.match_title_rule("Minecraft 1.20.1 - Singleplayer", rules), "Minecraft")
        self.assertEqual(sr.match_title_rule("VALORANT", rules), "Valorant")
        self.assertIsNone(sr.match_title_rule("Notepad", rules))
        self.assertIsNone(sr.match_title_rule("", rules))


class DetectionFallbackTests(unittest.TestCase):
    EXE = "/games/steamapps/common/Deadlock/project8.exe"

    def test_priority_alias_title_game_exe_name(self):
        r = sr.resolve_sample_clip_name
        aliases = {Path("/games/steamapps/common/Deadlock"): "DeadLock"}
        rules = [("minecraft", "Minecraft")]
        game = lambda p: "From Launcher"
        full = sr.AppSample(path=self.EXE, title="Minecraft")
        self.assertEqual(r(full, aliases, rules, game), "DeadLock")  # alias beats title rule
        self.assertEqual(r(full, {}, rules, game), "Minecraft")  # title rule beats the game name
        self.assertEqual(r(sr.AppSample(path=self.EXE, title="x"), {}, rules, game), "From Launcher")
        self.assertEqual(r(sr.AppSample(path=self.EXE), {}, rules, None), "project8")

    def test_blocked_path_falls_back_to_exe_name_then_title_rule_then_nothing(self):
        r = sr.resolve_sample_clip_name
        rules = [("minecraft", "Minecraft")]
        self.assertEqual(r(sr.AppSample(exe_name="Some Game.exe", title="x"), {}, rules, None), "Some Game")
        self.assertEqual(r(sr.AppSample(exe_name="javaw.exe", title="Minecraft 1.20"), {}, rules, None), "Minecraft")
        self.assertEqual(r(sr.AppSample(title="Minecraft 1.20"), {}, rules, None), "Minecraft")
        self.assertIsNone(r(sr.AppSample(title="Unknown window"), {}, rules, None))
        self.assertIsNone(r(sr.AppSample(), {}, rules, None))

    def test_unidentifiable_application_uses_the_scene_name_instead_of_failing(self):
        fresh_settings()
        sr.VARIABLES.title_rules = []
        with mock.patch.object(sr, "get_foreground_app", return_value=sr.AppSample()), \
                mock.patch.object(sr, "get_current_scene_name", return_value="My Scene"):
            self.assertEqual(sr.gen_clip_base_name(sr.ClipNamingModes.CURRENT_PROCESS), "My Scene")

    def test_most_recorded_mode_uses_the_history_samples(self):
        fresh_settings(**{sr.PN.PROP_CLIPS_USE_ALIASES: True})
        sr.VARIABLES.aliases = {}
        sr.VARIABLES.title_rules = [("minecraft", "Minecraft")]
        game = sr.AppSample(exe_name="javaw.exe", title="Minecraft 1.20")
        other = sr.AppSample(path="/apps/chrome.exe", title="tab")
        sr.VARIABLES.clip_exe_history = sr.deque([other, game, game], maxlen=10)
        try:
            self.assertEqual(sr.gen_clip_base_name(sr.ClipNamingModes.MOST_RECORDED_PROCESS), "Minecraft")
        finally:
            sr.VARIABLES.clip_exe_history = None
            sr.VARIABLES.title_rules = []

    def test_title_rules_are_loaded_and_validated_with_the_aliases(self):
        def alias_list(*values):
            return {sr.PN.PROP_ALIASES_LIST: [{"value": v} for v in values]}

        sr.load_aliases(alias_list("title: Minecraft > Minecraft", "C:\\Games\\x.exe > X"))
        self.assertEqual(sr.VARIABLES.title_rules, [("Minecraft", "Minecraft")])
        self.assertEqual(list(sr.VARIABLES.aliases.values()), ["X"])
        for bad, error in (("title:  > Name", sr.AliasInvalidFormat),
                           ("title: a > Bad:Name", sr.AliasInvalidCharacters)):
            with self.assertRaises(error):
                sr.load_aliases(alias_list(bad))
        with self.assertRaises(sr.AliasPathAlreadyExists):
            sr.load_aliases(alias_list("title: Abc > A", "TITLE: abc > B"))
        sr.load_aliases({})
        sr.VARIABLES.title_rules = []


class FileOpsTests(unittest.TestCase):
    def test_retryable_errors(self):
        self.assertTrue(sr.is_retryable_move_error(PermissionError(13, "denied")))
        sharing = OSError(13, "sharing violation")
        sharing.winerror = 32
        self.assertTrue(sr.is_retryable_move_error(sharing))
        self.assertFalse(sr.is_retryable_move_error(FileNotFoundError(2, "gone")))
        self.assertFalse(sr.is_retryable_move_error(ValueError("x")))

    def test_hdrop_payload_layout(self):
        import struct
        payload = sr.build_hdrop_payload("C:\\Clips\\a b.mp4")
        p_files, x, y, f_nc, f_wide = struct.unpack("<IiiII", payload[:20])
        self.assertEqual((p_files, x, y, f_nc, f_wide), (20, 0, 0, 0, 1))
        self.assertEqual(payload[20:].decode("utf-16-le"), "C:\\Clips\\a b.mp4\0\0")

    def test_rect_covers(self):
        monitor = (0, 0, 1920, 1080)
        self.assertTrue(sr.rect_covers((0, 0, 1920, 1080), monitor))
        self.assertTrue(sr.rect_covers((-8, -8, 1928, 1088), monitor))
        self.assertFalse(sr.rect_covers((100, 100, 1000, 800), monitor))
        self.assertFalse(sr.rect_covers((0, 0, 1920, 1040), monitor))  # leaves the taskbar visible


class SaveRetryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.clip = self.base / "Replay_x.mkv"
        self.clip.write_bytes(b"clip")
        for p in (mock.patch.object(sr, "get_last_replay_file_name", side_effect=lambda: str(self.clip)),
                  mock.patch.object(sr, "get_foreground_app",
                                    return_value=sr.AppSample(path="/games/Some Game/some_game.exe")),
                  mock.patch.object(sr, "notify"),
                  mock.patch.object(sr, "maybe_start_cleanup")):
            p.start()
            self.addCleanup(p.stop)
        fresh_settings(**{sr.PN.PROP_CLIPS_BASE_PATH: str(self.base), sr.PN.PROP_CLIPS_SAVE_TO_FOLDER: True,
                          sr.PN.PROP_RESTART_BUFFER: False})
        sr.VARIABLES.pending_moves = []
        sr.VARIABLES.pending_timer_active = False
        sr.VARIABLES.last_clip_path = None
        sr.VARIABLES.force_mode = None
        sr.VARIABLES.aliases = {}
        OBS.timer_add.reset_mock()
        OBS.timer_remove.reset_mock()
        self.addCleanup(lambda: setattr(sr.VARIABLES, "pending_moves", []))

    def save(self):
        sr.on_buffer_save_callback(OBS.OBS_FRONTEND_EVENT_REPLAY_BUFFER_SAVED)

    def make_all_pending_due(self):
        for p in sr.VARIABLES.pending_moves:
            p.due = 0

    def test_locked_clip_is_retried_then_moved(self):
        real_rename = sr.os.rename
        calls = []

        def flaky(src, dst):
            calls.append(1)
            if len(calls) < 3:
                raise PermissionError(13, "locked by antivirus")
            return real_rename(src, dst)

        with mock.patch.object(sr.os, "rename", side_effect=flaky):
            self.save()
            self.assertEqual(len(sr.VARIABLES.pending_moves), 1)
            self.assertTrue(self.clip.exists())
            sr.notify.assert_not_called()  # no notification before the final result
            OBS.timer_add.assert_called_once()

            self.make_all_pending_due()
            sr.process_pending_moves()
            self.assertEqual(len(sr.VARIABLES.pending_moves), 1)  # second failure: another retry, longer delay
            self.make_all_pending_due()
            sr.process_pending_moves()

        self.assertEqual(sr.VARIABLES.pending_moves, [])
        OBS.timer_remove.assert_called()
        self.assertFalse(sr.VARIABLES.pending_timer_active)
        moved = self.base / "some_game" / "Replay_x.mkv"
        self.assertTrue(moved.is_file())
        sr.notify.assert_called_once()
        self.assertTrue(sr.notify.call_args[0][0])
        self.assertEqual(sr.VARIABLES.last_clip_path, moved)

    def test_clip_that_stays_locked_keeps_its_obs_name_and_counts_as_saved(self):
        with mock.patch.object(sr.os, "rename", side_effect=PermissionError(13, "locked")):
            self.save()
            for _ in range(len(sr.RETRY_DELAYS_S) + 1):
                self.make_all_pending_due()
                sr.process_pending_moves()
        self.assertEqual(sr.VARIABLES.pending_moves, [])
        self.assertTrue(self.clip.is_file())
        sr.notify.assert_called_once()
        self.assertTrue(sr.notify.call_args[0][0])
        self.assertEqual(sr.notify.call_args[0][1], self.clip)

    def test_other_errors_are_not_retried(self):
        with mock.patch.object(sr.os, "rename", side_effect=FileNotFoundError(2, "gone")):
            self.save()
        self.assertEqual(sr.VARIABLES.pending_moves, [])
        sr.notify.assert_called_once()
        self.assertFalse(sr.notify.call_args[0][0])

    def test_force_mode_lock_is_released_even_when_planning_fails(self):
        sr.CONSTANTS.CLIPS_FORCE_MODE_LOCK.acquire()
        sr.VARIABLES.force_mode = sr.ClipNamingModes.CURRENT_SCENE
        with mock.patch.object(sr, "plan_clip_move", side_effect=ValueError("bad template")):
            self.save()
        self.assertFalse(sr.CONSTANTS.CLIPS_FORCE_MODE_LOCK.locked())
        self.assertIsNone(sr.VARIABLES.force_mode)
        self.assertFalse(sr.notify.call_args[0][0])

    def test_hard_link_failure_does_not_fail_the_save(self):
        fresh_settings(**{sr.PN.PROP_CLIPS_BASE_PATH: str(self.base), sr.PN.PROP_CLIPS_SAVE_TO_FOLDER: True,
                          sr.PN.PROP_RESTART_BUFFER: False, sr.PN.PROP_CLIPS_CREATE_LINKS: True,
                          sr.PN.PROP_CLIPS_LINKS_FOLDER_PATH: str(self.base / "links")})
        with mock.patch.object(sr, "create_hard_link", side_effect=OSError("no links here")):
            self.save()
        self.assertTrue((self.base / "some_game" / "Replay_x.mkv").is_file())
        self.assertTrue(sr.notify.call_args[0][0])

    def test_stop_pending_moves(self):
        with mock.patch.object(sr.os, "rename", side_effect=PermissionError(13, "locked")):
            self.save()
        self.assertEqual(len(sr.VARIABLES.pending_moves), 1)
        sr.stop_pending_moves()
        self.assertEqual(sr.VARIABLES.pending_moves, [])
        self.assertFalse(sr.VARIABLES.pending_timer_active)


class LastClipTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.clip = Path(self._tmp.name) / "c.mp4"
        self.clip.write_bytes(b"x")
        sr.VARIABLES.last_clip_path = self.clip
        sr.VARIABLES.pending_moves = []

    def run_action(self, **settings):
        fresh_settings(**settings)
        sr.last_clip_hotkey_action(True)

    def test_disabled_by_default(self):
        with mock.patch.object(sr, "copy_file_to_clipboard") as copy:
            self.run_action()
            copy.assert_not_called()

    def test_copy_works_even_in_fullscreen_and_ignores_key_release(self):
        with mock.patch.object(sr, "copy_file_to_clipboard", return_value=True) as copy, \
                mock.patch.object(sr, "is_foreground_fullscreen", return_value=True):
            fresh_settings(**{sr.PN.PROP_LASTCLIP_ENABLE: True})
            sr.last_clip_hotkey_action(False)
            copy.assert_not_called()
            sr.last_clip_hotkey_action(True)
            copy.assert_called_once_with(self.clip)

    def test_reveal_and_open_are_skipped_in_fullscreen(self):
        for action in (sr.LastClipActions.REVEAL_IN_EXPLORER, sr.LastClipActions.OPEN_FILE):
            with mock.patch.object(sr, "is_foreground_fullscreen", return_value=True), \
                    mock.patch.object(sr.subprocess, "Popen") as popen, \
                    mock.patch.object(sr.os, "startfile", create=True) as startfile:
                self.run_action(**{sr.PN.PROP_LASTCLIP_ENABLE: True, sr.PN.PROP_LASTCLIP_ACTION: action.value})
                popen.assert_not_called()
                startfile.assert_not_called()

    def test_reveal_and_open_outside_fullscreen(self):
        with mock.patch.object(sr, "is_foreground_fullscreen", return_value=False), \
                mock.patch.object(sr.subprocess, "Popen") as popen, \
                mock.patch.object(sr.os, "startfile", create=True) as startfile:
            self.run_action(**{sr.PN.PROP_LASTCLIP_ENABLE: True,
                               sr.PN.PROP_LASTCLIP_ACTION: sr.LastClipActions.REVEAL_IN_EXPLORER.value})
            self.assertEqual(popen.call_args[0][0], f'explorer /select,"{self.clip}"')
            self.run_action(**{sr.PN.PROP_LASTCLIP_ENABLE: True,
                               sr.PN.PROP_LASTCLIP_ACTION: sr.LastClipActions.OPEN_FILE.value})
            startfile.assert_called_once_with(str(self.clip))

    def test_nothing_happens_without_a_clip_or_while_it_is_still_moving(self):
        with mock.patch.object(sr, "copy_file_to_clipboard") as copy:
            sr.VARIABLES.last_clip_path = self.clip.with_name("missing.mp4")
            self.run_action(**{sr.PN.PROP_LASTCLIP_ENABLE: True})
            sr.VARIABLES.last_clip_path = self.clip
            sr.VARIABLES.pending_moves = [object()]
            self.run_action(**{sr.PN.PROP_LASTCLIP_ENABLE: True})
            copy.assert_not_called()
        sr.VARIABLES.pending_moves = []


DAY = 86400


class CleanupPlanTests(unittest.TestCase):
    NOW = 100 * DAY

    def cand(self, name, age_days, size=10):
        return sr.CleanupCandidate(name, size, self.NOW - age_days * DAY)

    def test_age_rule(self):
        clips = [self.cand("old", 40), self.cand("edge", 29), self.cand("new", 1)]
        names = [c.path for c in sr.plan_cleanup(clips, self.NOW, 30, 0)]
        self.assertEqual(names, ["old"])

    def test_size_rule_deletes_the_oldest_first_until_under_the_cap(self):
        clips = [self.cand("a", 5, 40), self.cand("b", 4, 40), self.cand("c", 3, 40), self.cand("d", 2, 40)]
        names = [c.path for c in sr.plan_cleanup(clips, self.NOW, 0, 100)]
        self.assertEqual(names, ["a", "b"])  # 160 -> 80 <= 100

    def test_rules_combine_without_double_counting(self):
        clips = [self.cand("old", 40, 50), self.cand("b", 5, 50), self.cand("c", 4, 50)]
        names = [c.path for c in sr.plan_cleanup(clips, self.NOW, 30, 100)]
        self.assertEqual(names, ["old"])  # after the age rule 100 <= 100 remains

    def test_nothing_is_chosen_with_both_rules_off(self):
        self.assertEqual(sr.plan_cleanup([self.cand("old", 999)], self.NOW, 0, 0), [])

    def test_recent_and_protected_clips_are_never_chosen(self):
        recent = sr.CleanupCandidate("recent", 10 ** 9, self.NOW - 60)
        protected = self.cand("protected", 90, 10)
        chosen = sr.plan_cleanup([recent, protected, self.cand("old", 90)], self.NOW, 30, 1,
                                 protect_seconds=3600, protected_paths=["protected"])
        self.assertEqual([c.path for c in chosen], ["old"])


class CleanupRunTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.manifest = sr.ClipManifest(self.root / "state" / "saved_clips.json")
        self.now = time.time()

    def clip(self, name, age_days, tracked=True, size=10):
        path = self.root / "clips" / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"x" * size)
        stamp = self.now - age_days * DAY
        sr.os.utime(path, (stamp, stamp))
        if tracked:
            self.manifest.add(path, stamp)
        return path

    def test_only_tracked_clips_are_ever_deleted(self):
        old_tracked = self.clip("old_tracked.mp4", 60)
        old_foreign = self.clip("full_recording.mkv", 60, tracked=False)
        new_tracked = self.clip("new_tracked.mp4", 1)
        report = sr.run_cleanup(self.manifest, self.now, 30, 0, dry_run=False)
        self.assertFalse(old_tracked.exists())
        self.assertTrue(old_foreign.exists())
        self.assertTrue(new_tracked.exists())
        self.assertEqual(report.deleted, [str(old_tracked)])
        self.assertEqual(self.manifest.paths(), [str(new_tracked)])

    def test_dry_run_deletes_nothing(self):
        old = self.clip("old.mp4", 60)
        report = sr.run_cleanup(self.manifest, self.now, 30, 0, dry_run=True)
        self.assertTrue(old.exists())
        self.assertEqual([c.path for c in report.selected], [str(old)])
        self.assertEqual(report.deleted, [])
        self.assertEqual(self.manifest.paths(), [str(old)])

    def test_hard_link_is_deleted_with_its_clip_but_other_files_are_not(self):
        old = self.clip("old.mp4", 60)
        links = self.root / "links"
        links.mkdir()
        sr.os.link(old, links / "old.mp4")
        (links / "unrelated.mp4").write_bytes(b"y")
        sr.run_cleanup(self.manifest, self.now, 30, 0, dry_run=False, links_folder=links)
        self.assertFalse((links / "old.mp4").exists())
        self.assertTrue((links / "unrelated.mp4").exists())

    def test_a_same_named_file_that_is_not_the_link_is_left_alone(self):
        old = self.clip("old.mp4", 60)
        links = self.root / "links"
        links.mkdir()
        (links / "old.mp4").write_bytes(b"a different file")
        sr.run_cleanup(self.manifest, self.now, 30, 0, dry_run=False, links_folder=links)
        self.assertFalse(old.exists())
        self.assertTrue((links / "old.mp4").exists())

    def test_missing_files_are_forgotten_and_errors_do_not_stop_the_run(self):
        gone = self.clip("gone.mp4", 60)
        gone.unlink()
        locked = self.clip("locked.mp4", 60)
        fine = self.clip("fine.mp4", 60)

        def remove(path):
            if path == str(locked):
                raise PermissionError("in use")
            sr.os.remove(path)

        report = sr.run_cleanup(self.manifest, self.now, 30, 0, dry_run=False, remove=remove)
        self.assertEqual(report.deleted, [str(fine)])
        self.assertEqual(len(report.errors), 1)
        self.assertEqual(report.pruned, 1)
        self.assertEqual(self.manifest.paths(), [str(locked)])

    def test_a_manifest_entry_that_is_a_folder_is_never_deleted(self):
        folder = self.root / "clips" / "looks_like_a_clip.mp4"
        folder.mkdir(parents=True)
        self.manifest.add(folder, self.now - 90 * DAY)
        report = sr.run_cleanup(self.manifest, self.now, 30, 0, dry_run=False)
        self.assertTrue(folder.is_dir())
        self.assertEqual(report.selected, [])

    def test_manifest_survives_a_restart_and_a_corrupt_file(self):
        clip = self.clip("a.mp4", 1)
        again = sr.ClipManifest(self.root / "state" / "saved_clips.json")
        self.assertEqual(again.paths(), [str(clip)])
        (self.root / "state" / "saved_clips.json").write_text("{not json", encoding="utf-8")
        self.assertEqual(sr.ClipManifest(self.root / "state" / "saved_clips.json").paths(), [])

    def test_start_cleanup_gating(self):
        fresh_settings()
        with mock.patch.object(sr, "Thread") as thread:
            sr.VARIABLES.cleanup_running = False
            sr.VARIABLES.cleanup_last_run = None
            self.assertFalse(sr.maybe_start_cleanup())  # group unchecked
            thread.assert_not_called()

            fresh_settings(**{sr.PN.GR_CLEANUP_SETTINGS: True, sr.PN.PROP_CLEANUP_MAX_SIZE_GB: 5})
            self.assertTrue(sr.maybe_start_cleanup())
            kwargs = thread.call_args.kwargs["kwargs"]
            self.assertTrue(kwargs["dry_run"])  # the default action is a dry run
            self.assertEqual((kwargs["max_age_days"], kwargs["max_total_bytes"]), (30, 5 * 1024 ** 3))
            self.assertFalse(sr.maybe_start_cleanup(), "a second start while running must be refused")

            sr.VARIABLES.cleanup_running = False
            self.assertFalse(sr.maybe_start_cleanup(), "automatic runs are limited to once an hour")
            self.assertTrue(sr.maybe_start_cleanup(force=True))
        sr.VARIABLES.cleanup_running = False
        sr.VARIABLES.cleanup_last_run = None

    def test_track_saved_clip_only_when_enabled(self):
        with mock.patch.object(sr.CLIP_MANIFEST, "add") as add:
            fresh_settings()
            sr.track_saved_clip("x.mp4")
            add.assert_not_called()
            fresh_settings(**{sr.PN.GR_CLEANUP_SETTINGS: True})
            sr.track_saved_clip("x.mp4")
            add.assert_called_once_with("x.mp4")


class PopupLayoutTests(unittest.TestCase):
    def test_geometry_matches_the_previous_primary_monitor_layout(self):
        self.assertEqual(sr.compute_popup_geometry(0, 0, 1920, 1080), (300, 90, 1620, 108))

    def test_geometry_on_a_secondary_monitor(self):
        w, h, x, y = sr.compute_popup_geometry(-2560, 200, 2560, 1440)
        self.assertEqual((w, h), (400, 120))
        self.assertEqual((x, y), (-2560 + 2560 - 400, 200 + 144))

    def test_font_pixels_equal_points_at_96_dpi_and_are_negative(self):
        self.assertEqual(sr.font_pixels(18), -24)
        self.assertEqual(sr.font_pixels(0), -1)

    def test_new_hotkey_and_groups_are_registered_in_the_properties(self):
        fresh_settings()
        sr.script_properties()
        names = [c.args[1] if len(c.args) > 1 else c.kwargs.get("name") for c in OBS.obs_properties_add_group.call_args_list]
        self.assertIn(sr.PN.GR_CLEANUP_SETTINGS, names)


class GameSessionTrackerTests(unittest.TestCase):
    GAME = ("/games/apex.exe", "Apex Legends", 100, "/games/apex.exe")

    def play(self, tracker, seconds, game=GAME, start=0.0):
        for i in range(int(seconds)):
            tracker.observe(game, start + i)
        return start + seconds

    def test_only_foreground_time_counts_and_gaps_are_capped(self):
        tracker = sr.GameSessionTracker()
        now = self.play(tracker, 600)
        for i in range(600):  # 10 minutes in the browser
            tracker.observe(None, now + i)
        now += 600
        tracker.observe(self.GAME, now + 3600)  # OBS was frozen for an hour: counts as one capped tick
        session = tracker.sessions[self.GAME[0]]
        self.assertAlmostEqual(session.foreground_s, 599 + sr.GameSessionTracker.MAX_TICK_S, delta=1)

    def test_sticky_needs_the_play_time_a_running_process_and_a_recent_foreground(self):
        tracker = sr.GameSessionTracker()
        now = self.play(tracker, 29 * 60)
        alive = lambda s: True
        self.assertIsNone(tracker.sticky(now, 1800, alive))  # 29 minutes: not yet
        now = self.play(tracker, 120, start=now)
        self.assertEqual(tracker.sticky(now, 1800, alive).name, "Apex Legends")
        self.assertIsNone(tracker.sticky(now + 3 * 3600, 1800, alive))  # not in front for 3 hours
        self.assertEqual(tracker.sticky(now + 3600, 1800, alive).name, "Apex Legends")

    def test_a_game_that_exited_is_forgotten(self):
        tracker = sr.GameSessionTracker()
        now = self.play(tracker, 2000)
        self.assertIsNone(tracker.sticky(now, 1800, lambda s: False))
        self.assertEqual(tracker.sessions, {})
        self.assertIsNone(tracker.sticky(now, 1800, lambda s: True))  # and it doesn't come back

    def test_a_restarted_game_starts_from_zero_and_the_latest_game_wins(self):
        tracker = sr.GameSessionTracker()
        now = self.play(tracker, 2000)
        restarted = ("/games/apex.exe", "Apex Legends", 555, "/games/apex.exe")
        now = self.play(tracker, 60, game=restarted, start=now)
        self.assertIsNone(tracker.sticky(now, 1800, lambda s: True))

        other = ("/games/other.exe", "Other Game", 7, "/games/other.exe")
        tracker = sr.GameSessionTracker()
        now = self.play(tracker, 2000)
        now = self.play(tracker, 2000, game=other, start=now)
        self.assertEqual(tracker.sticky(now, 1800, lambda s: True).name, "Other Game")


class StickyGameNamingTests(unittest.TestCase):
    GAME_EXE = "/games/EA Games/Apex/r5apex_dx12.exe"
    BRAVE = "/apps/Brave/brave.exe"

    def setUp(self):
        sr.VARIABLES.aliases = {}
        sr.VARIABLES.title_rules = []
        sr.VARIABLES.game_tracker = sr.GameSessionTracker()
        self.lookup = lambda path: "Apex Legends" if "apex" in str(path).lower() else None
        for p in (mock.patch.object(sr.GAME_INDEX_CACHE, "lookup", side_effect=lambda p: self.lookup(p)),
                  mock.patch.object(sr, "is_process_running", return_value=True),
                  mock.patch.object(sr, "get_current_scene_name", return_value="Scene")):
            p.start()
            self.addCleanup(p.stop)
        self.now = 1000.0

    def play_apex(self, minutes):
        sample = sr.AppSample(path=self.GAME_EXE, pid=42)
        for i in range(int(minutes * 60)):
            sr.VARIABLES.game_tracker.observe((sample.key, "Apex Legends", 42, self.GAME_EXE), self.now + i)
        self.now += minutes * 60

    def name_with(self, foreground_path, mode=sr.ClipNamingModes.CURRENT_PROCESS, **settings):
        fresh_settings(**settings)
        with mock.patch.object(sr, "get_foreground_app", return_value=sr.AppSample(path=foreground_path, pid=9)), \
                mock.patch.object(sr.time, "monotonic", return_value=self.now):
            return sr.gen_clip_base_name(mode)

    def test_browser_in_front_after_a_long_game_session_keeps_the_game_name(self):
        self.play_apex(31)
        self.assertEqual(self.name_with(self.BRAVE, **{sr.PN.PROP_STICKY_GAME_ENABLE: True}), "Apex Legends")

    def test_explorer_and_the_desktop_too(self):
        self.play_apex(31)
        for exe in ("C:/Windows/explorer.exe", self.BRAVE):
            self.assertEqual(self.name_with(exe, **{sr.PN.PROP_STICKY_GAME_ENABLE: True}), "Apex Legends")

    def test_short_session_option_off_or_game_closed_use_the_normal_name(self):
        self.play_apex(10)
        self.assertEqual(self.name_with(self.BRAVE, **{sr.PN.PROP_STICKY_GAME_ENABLE: True}), "brave")
        self.play_apex(25)
        self.assertEqual(self.name_with(self.BRAVE), "brave")  # option off
        with mock.patch.object(sr, "is_process_running", return_value=False):
            self.assertEqual(self.name_with(self.BRAVE, **{sr.PN.PROP_STICKY_GAME_ENABLE: True}), "brave")

    def test_minutes_setting_is_respected(self):
        self.play_apex(12)
        settings = {sr.PN.PROP_STICKY_GAME_ENABLE: True, sr.PN.PROP_STICKY_GAME_MINUTES: 10}
        self.assertEqual(self.name_with(self.BRAVE, **settings), "Apex Legends")

    def test_the_game_in_front_is_named_normally_and_another_game_wins_over_a_remembered_one(self):
        self.play_apex(40)
        self.lookup = lambda path: {"apex": "Apex Legends", "other": "Other Game"}.get(
            next((k for k in ("apex", "other") if k in str(path).lower()), ""))
        settings = {sr.PN.PROP_STICKY_GAME_ENABLE: True}
        self.assertEqual(self.name_with(self.GAME_EXE, **settings), "Apex Legends")  # same name in the game itself
        self.assertEqual(self.name_with("/games/other/other.exe",
                                        **{**settings, sr.PN.PROP_CLIPS_DETECT_GAME_NAMES: True}), "Other Game")

    def test_most_recorded_mode_prefers_the_game_over_a_browser_dominating_the_buffer(self):
        self.play_apex(40)
        browser = sr.AppSample(path=self.BRAVE, pid=9)
        sr.VARIABLES.clip_exe_history = sr.deque([browser] * 50, maxlen=900)
        try:
            self.assertEqual(self.name_with(self.BRAVE, mode=sr.ClipNamingModes.MOST_RECORDED_PROCESS,
                                            **{sr.PN.PROP_STICKY_GAME_ENABLE: True}), "Apex Legends")
        finally:
            sr.VARIABLES.clip_exe_history = None

    def test_identify_game(self):
        lookup = lambda p: "Apex Legends"
        self.assertEqual(sr.identify_game(sr.AppSample(path=self.GAME_EXE), {}, lookup), "Apex Legends")
        self.assertEqual(sr.identify_game(sr.AppSample(path=self.GAME_EXE),
                                          {Path("/games/EA Games"): "Apex"}, lookup), "Apex")
        for exe in ("C:/x/Brave.exe", "C:/Windows/EXPLORER.EXE", "C:/x/Discord.exe"):
            self.assertIsNone(sr.identify_game(sr.AppSample(path=exe), {}, lookup), exe)  # even if a list knows them
        self.assertIsNone(sr.identify_game(sr.AppSample(exe_name="game.exe"), {}, lookup))
        self.assertIsNone(sr.identify_game(sr.AppSample(path=self.GAME_EXE), {}, lambda p: None))

        def boom(_):
            raise OSError("x")

        self.assertIsNone(sr.identify_game(sr.AppSample(path=self.GAME_EXE), {}, boom))

    def test_the_timer_feeds_the_tracker_only_when_the_option_is_on(self):
        sample = sr.AppSample(path=self.GAME_EXE, pid=42)
        with mock.patch.object(sr, "get_foreground_app", return_value=sample):
            sr.VARIABLES.clip_exe_history = sr.deque(maxlen=10)
            try:
                fresh_settings()
                sr.append_clip_exe_history()
                self.assertEqual(sr.VARIABLES.game_tracker.sessions, {})
                fresh_settings(**{sr.PN.PROP_STICKY_GAME_ENABLE: True})
                sr.append_clip_exe_history()
                self.assertEqual([s.name for s in sr.VARIABLES.game_tracker.sessions.values()], ["Apex Legends"])
            finally:
                sr.VARIABLES.clip_exe_history = None


if __name__ == "__main__":
    unittest.main()
