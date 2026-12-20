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
        with mock.patch.object(sr, "get_active_window_pid", return_value=1), \
                mock.patch.object(sr, "get_executable_path", return_value=self.EXE), \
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
            mock.patch.object(sr, "get_active_window_pid", return_value=1),
            mock.patch.object(sr, "get_executable_path", return_value=Path("/games/Some Game/some_game.exe")),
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


if __name__ == "__main__":
    unittest.main()
