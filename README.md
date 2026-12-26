<div align="center">
<h1 style="text-align: center; font-size: 50px">Smart Replays</h1>
</div>

Smart Replays is an OBS script whose main purpose is to save clips with different names and to separate folders depending on the application being recorded (imitating NVIDIA Shadow Play functionality).
This script also has additional functionality, such as sound and pop-up notifications, auto-restart of the replay buffer, etc.

![overview](https://github.com/user-attachments/assets/82c8e163-ae2a-4ace-90ca-f4c052aa67e3)

<div align="center">
<p style="text-align: center; font-size: 30px"><b>⭐ Like this script? ⭐</b></p>
<p style="text-align: center; font-size: 20px"><b>😎Consider giving the repository a star 😎</b></p>
</div>


> [!WARNING]  
> This script is designed for Windows OS only


# Table of content
* [⭐ Features](#features)
* [⚙️ Requirements](#requirements)
* [🔷 More about this script](#more-about-script)


# Features

* [Automatic clip name changing and saving in to separate folder depending on](#clip-naming-and-saving)
    - the name of an active app (.exe file name) at the moment of clip saving
    - the name of an app (.exe file name) that was active most of the time during the clip recording
    - the name of the current scene
* [Game names from Steam / Epic Games / GOG instead of .exe names (opt-in)](#game-names)
* [Ability to set hotkeys for each of the modes above](#hotkeys)
* [Ability to set clip file name template](#clip-filename-template)
* [Ability to set custom clip names for individual applications/folders](#custom-names)
* [Sound notifications with the ability to set your own sound (a built-in sound is used by default)](#sound-notifications)
* [Pop-up NVIDIA-like notifications with themes](#pop-up-notifications)
* [Every naming feature can be switched off to keep OBS's own file names](#keeping-obs-file-names)
* [Cyclic restart of replay buffer](#cyclic-buffer-restarting)
* [Automatic restarting the replay buffer after clip saving](#restarting-the-replay-buffer-after-saving-a-clip)


# Requirements
OS: Windows 10 or higher
Python 3.10 or higher
The script does not require any third-party libraries, however, Python must be installed together with `Tkinter`.

![python_installing](https://github.com/user-attachments/assets/1d798ed9-2284-4759-9180-e7486012e1e7)

<hr />

# More about script
## Clip naming and saving
The main purpose of the script is to automatically change clip names depending on the recorded window, as well as to sort clips into folders.

![different_folders](https://github.com/user-attachments/assets/b5db2e73-d717-4379-87d5-c1ca0ee83587)
![names](https://github.com/user-attachments/assets/355a0772-bdd0-42ac-975f-95d252dafa0c)

There are 3 modes of clip title naming:
* by the name of an active app (.exe file name) at the moment of clip saving
* by the name of an app (.exe file name) that was active most of the time during the clip recording
* by the name of the current OBS scene

![different_modes](https://github.com/user-attachments/assets/b0755804-ccdf-424b-99b7-991d82364b3f)

## Game names
Executable names rarely match game titles (`project8.exe` is *Deadlock*). When **Use game names from Steam / Epic Games / GOG** is enabled, the script reads the install records of the launchers and names a clip after the game whose install folder contains the active `.exe`:
* Steam: `steamapps\appmanifest_*.acf` of every Steam library (listed in `libraryfolders.vdf`);
* Epic Games: `%ProgramData%\Epic\EpicGamesLauncher\Data\Manifests\*.item`;
* GOG Galaxy: `HKLM\SOFTWARE\WOW6432Node\GOG.com\Games`.

Priority: your [custom names](#custom-names) first, then the launcher's game name, then the `.exe` name. Characters that are not allowed in file names are replaced (`DOOM: The Dark Ages` -> `DOOM - The Dark Ages`). The optional **Also use installed programs from Windows** switch adds the Windows "Uninstall" list, which most other clients (EA app, Ubisoft Connect, Battle.net, Riot, Rockstar, Wargaming, HoYoPlay...) fill in for their games; it can also contain non-game apps, so it is off by default and has the lowest priority. Anything not found keeps its `.exe` name; add a custom name for it. The list is read once, in the background, when the script loads (or when you enable the option). Nothing is scanned while you play or save a clip; a game installed later needs the **Rescan installed games** button or an OBS restart.
This option is off by default.

## Keeping the game's name after switching away
Optional (off by default): **Keep the game's name after switching away**. The script notes how long a game (an application in a folder known to the game list above) has been the active window. If, when you save a clip, the active window is not a game (Brave, Explorer, Discord...), a game that you have played for at least N minutes (default 30) and that is still running names the clip instead. Browsers, Explorer and launchers are never treated as games. A game that has not been the active window for 2 hours stops counting, and a game that has exited is forgotten. A game the list doesn't know is not tracked; the option also makes game names apply while you are in the game. It works with both "active app" modes: in "most recorded" mode the game wins over a browser that dominated the buffer.

## Keeping OBS file names
Each part can be switched off independently:
* **Use file name template** off: the clip keeps the file name OBS gave it.
* **Keep OBS's file name, but replace its prefix with the clip name**: `Replay_2026-12-20(Sunday)_10-07-41-[1920x1080@180].mp4` becomes `Apex Legends_2026-12-20(Sunday)_10-07-41-[1920x1080@180].mp4`. Use this when your OBS file name format has parts the script's template can't produce (resolution, FPS). Set the prefix to your OBS *Replay Buffer Filename Prefix*; a name that doesn't start with it is left unchanged. The file name template wins if both are on.
* **Sort clips into folders** off: no per-application folder.
* **Use aliases** off: custom names are ignored.
* **Enable hotkeys** off: the script's hotkeys do nothing.

With the template and the folder sorting both off and the base path equal to OBS's recording path, the clip is not touched at all.
All of these switches (and game names) are off by default, so a fresh install leaves OBS's clips alone until you opt in.

## When the application can't be identified
The script asks Windows for the executable of the active window with the smallest access right that gives the path (`PROCESS_QUERY_LIMITED_INFORMATION`, no right to read the process's memory). If that is denied (some anti-cheats and elevated programs), it falls back to the executable's file name from a process snapshot, and, if even that fails, to the name of the current scene, so a clip is never left unnamed. Microsoft Store (UWP) apps are resolved to the real app instead of `ApplicationFrameHost`.
Window titles are only used through your own rules and are never written to the log. Add a rule to the aliases list:
```
title: Minecraft > Minecraft
```
It applies when the active window's title contains the text (case-insensitive). Useful for programs like `javaw.exe`. An alias for an executable or folder wins over a title rule, and a title rule wins over the game name.

## Locked clips
If the clip file is briefly locked after saving (antivirus, a sync client), the move is retried after 0.5, 1, 2 and 4 seconds without blocking OBS. If it stays locked the clip keeps the file name OBS gave it, which counts as saved. The notification is shown after the final result.

## Last clip hotkey
Optional (off by default). Set **Enable the last clip hotkey** and bind "[Smart Replays] Copy / open the last clip" in File -> Settings -> Hotkeys. The action is chosen in the script settings: copy the file to the clipboard (paste it into Discord or Explorer), show it in Explorer, or open it in the default player. Showing and opening are skipped while a fullscreen window is active, because they would minimize the game.

## Clip cleanup
Optional (off by default, group **Clip cleanup**). Deletes clips older than N days and/or keeps the total size under a limit, oldest first.
* Only clips saved by this script **while the group is checked** are ever deleted: it keeps a list of them in `%APPDATA%\obs-smart-replays\saved_clips.json`. Your other recordings in the same folder are never touched.
* Clips saved in the last hour and the latest clip are never deleted. A hard link of a deleted clip in the links folder is deleted too.
* The default action is **Dry run**: the Script Log shows what would be deleted. Switch to **Delete permanently** when the list looks right (there is no Recycle Bin).
* It runs in the background at script start and after clip saves, at most once an hour. **Run cleanup now** starts it immediately.

## Hotkeys
You can register any hotkeys for any of the modes.
Pressing the hotkeys will save the clip in the corresponding mode without changing the mode globally.

![hotkeys](https://github.com/user-attachments/assets/0eee6b68-f1c3-4fd8-8acd-19ec5b5b7c48)


## Clip filename template
You can set a template for the clip file name by using variables with the clip name and save time.
You can read more about variables and their values in the template input field hint or at the [link](https://docs.python.org/3/library/datetime.html#strftime-and-strptime-format-codes).


## Custom names
Sometimes the names of the executable files may not match the names of the applications (for example, a clip that recorded the desktop will be saved with the name `explorer` because the desktop executable is called `explorer.exe`)

Or you may not be happy with the current name of the executable and want to replace it with your own.

In this case, you can set up custom names for the applications or folders where the applications are located.

To do this, add an entry of the following format to the list
```
C:\path\to\executable\or\folder > CustomName
```

For example:
```
C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe > Browser
C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe > Browser
C:\Program Files (x86)\Steam\steamapps > SteamGames
C:\Program Files (x86)\Steam\steamapps\common\Deadlock > DeadLock
```
Following on from the example above, if you record _Microsoft Edge_ or _Brave Browser_, the clip name and save folder will be `Browser`.

If you record any games that are in the _Steam_ folder, the clip will be saved in the `SteamGames` folder
However, if you record _Deadlock_ game (more precisely, the application located in the `C:\Program Files (x86)\Steam\steamapps\common\Deadlock folder`), the clip will be saved in the `SteamGames` folder. 

The script provides the ability to import and export a list of custom names.

![custom_names_list](https://github.com/user-attachments/assets/03879677-4e50-4d44-a680-0c7448c05c12)


## Sound notifications
You can set custom `.wav` sounds on successful and unsuccessful clip saves.
If the path is empty (or the file doesn't exist) a built-in sound is played: a short rising chime on success, a lower falling one on failure. The **Play** buttons let you try them.

![sound_notifications](https://github.com/user-attachments/assets/d6fdb925-58ab-4453-9c80-9b30957d7e79)


## Pop-up notifications
You can enable pop-up notifications, which are the same as Nvidia Shadow Play (or not ._.)

The **Theme** list changes their colors: *NVIDIA (default)*, *Light*, *Midnight blue*, *Amethyst* or *Custom colors* (background, message text, success and failure accents as `#RRGGBB`). The **Preview** buttons show a pop-up with the current settings. The pop-up never takes focus from the game and ignores mouse clicks, is sharp on scaled (HiDPI) displays, and appears on the monitor of the active window. A topmost window can't be drawn over true exclusive fullscreen, so the sound notification is the reliable one there.

![popup_success](https://github.com/user-attachments/assets/0a4cc1bb-4780-4c86-918a-efeaf2b023f5)

![popup_failure](https://github.com/user-attachments/assets/7a774432-ac16-4ee8-bfd9-9f402675168a)


## Cyclic buffer restarting
Long running of the replay buffer in OBS may cause unpleasant consequences, such as long clip saving, OBS interface freezing, etc.

If you face similar problems, you can enable cyclic restart of the replay buffer. 

Note that this mode “looks” at the time of the last mouse or keyboard input. If no input is made within the time specified in the OBS Replay Buffer settings (`Settings` -> `Output` -> `Maximum Replay Time`), the script will automatically restart the replay buffer. In the opposite case the restart will be delayed for the maximum replay time.


## Restarting the replay buffer after saving a clip
OBS doesn't know the time the clip was saved. This means that after saving OBS continues recording without clearing the buffer, which may be inconvenient for some people.

For example, the clip length you have set is 60 seconds. You recorded for 60 seconds and saved the clip: the first clip will be 60 seconds long.
After 20 seconds, you save the clip again. Logically, the second clip should be 20 seconds long, but no, it will also be 60 seconds long, capturing the last 40 seconds of the first clip.
This script function helps to solve this problem.


<div align="center">
<p style="text-align: center; font-size: 30px"><b>⭐ Like this script? ⭐</b></p>
<p style="text-align: center; font-size: 20px"><b>😎Consider giving the repository a star 😎</b></p>
</div>

## Releases
Pushing a tag such as `v1.1.0` (it must match `VERSION` in `modular/globals.py`) runs the tests, rebuilds `smart_replays.py` with `build_script.py`, checks that the committed file is up to date and attaches it to a GitHub release.
