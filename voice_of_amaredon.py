#!/usr/bin/env python3
"""
Voice of Amaredon
=================

A reading app: each tab is a .md or .txt file, shown one paragraph at a time.

* A paragraph is text between empty lines (lines that are empty or contain only spaces).
* Read the paragraphs in order, in reverse, or shuffled.
* Play mode shows the current paragraph in full and a faded preview of the next one.
  Space goes to the next paragraph, Backspace goes back; finishing the last one leaves play mode.
* The progress meter shows how far along you are and how long the rest will take, based on how fast
  you read the last three paragraphs (words read divided by the time they took).
* P plays or pauses, F is fullscreen, H hides or shows the controls.

Only the Python standard library is needed to run it; the installer adds pywebview for the app's own window.

Usage
-----
    python3 voice_of_amaredon.py --install   Create "Voice of Amaredon.app" in ~/Applications and open it
    python3 voice_of_amaredon.py             Run directly (own window if pywebview is installed, else browser)
    python3 voice_of_amaredon.py --browser   Run directly in a browser tab

Settings (open files, reading positions, theme) are stored in:
    ~/Library/Application Support/Voice of Amaredon/configuration.json
"""

import argparse
import json
import math
import os
import plistlib
import re
import secrets
import shlex
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
import zipfile
import zlib
from html.parser import HTMLParser
from xml.etree import ElementTree
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

APPLICATION_NAME = "Voice of Amaredon"
APPLICATION_BUNDLE_IDENTIFIER = "local.voiceofamaredon.app"
APPLICATION_VERSION = "1.0"

APPLICATION_SUPPORT_DIRECTORY = Path.home() / "Library" / "Application Support" / APPLICATION_NAME
CONFIGURATION_FILE_PATH = APPLICATION_SUPPORT_DIRECTORY / "configuration.json"
RUNNING_INSTANCE_FILE_PATH = APPLICATION_SUPPORT_DIRECTORY / "running-instance.json"
LOG_FILE_PATH = Path.home() / "Library" / "Logs" / f"{APPLICATION_NAME}.log"
PYTHON_ENVIRONMENT_DIRECTORY = APPLICATION_SUPPORT_DIRECTORY / "python-environment"
# Before edit mode saves a file, the version before it is copied here, so a change can always be undone by hand.
BACKUP_DIRECTORY = APPLICATION_SUPPORT_DIRECTORY / "backups"
MAXIMUM_BACKUP_FILES = 200

# Objects of Amaredon uses 47321, Clipper 47322 and Avatar 47323.
PREFERRED_PORT_NUMBER = 47324
IDLE_SHUTDOWN_SECONDS = 60 * 60

ORDER_CHOICES = ["linear", "reverse", "shuffled"]
# Reading text: size in pixels and brightness in percent (sliders). Older versions had named sizes.
FONT_SIZE_RANGE = (14, 120)
DEFAULT_FONT_SIZE = 30
OLD_TEXT_SIZE_PIXELS = {"small": 22, "medium": 30, "large": 40, "huge": 54}
TEXT_BRIGHTNESS_RANGE = (10, 100)
DEFAULT_TEXT_BRIGHTNESS = 100
# Continuous mode: how far Page Up / Page Down scroll, in percent of a full page (85% of the window).
PAGE_SCROLL_RANGE = (10, 100)
DEFAULT_PAGE_SCROLL = 100
# Continuous mode: speed of the smooth scrolling with the keys (1× = the standard glide).
SCROLL_SPEED_RANGE = (1.0, 2.0)
DEFAULT_SCROLL_SPEED = 1.0
# Continuous mode: auto scroll speed, in lines per minute.
AUTO_SCROLL_SPEED_RANGE = (2, 50)
DEFAULT_AUTO_SCROLL_SPEED = 20
DEFAULT_WORDS_PER_MINUTE = 150
# Paragraphs are joined with the ones after them as long as the total stays below this many words.
DEFAULT_JOIN_BELOW_WORDS = 30
MAXIMUM_JOIN_BELOW_WORDS = 1000
# What a run plays: every paragraph, or only those with one difficulty rating.
DIFFICULTY_FILTER_CHOICES = ["all", "easy", "normal", "hard", "unrated"]
MAXIMUM_RATED_FILES = 500
MAXIMUM_PROJECTS = 2000
# Chunked: one paragraph (or joined group) at a time. Continuous: the whole text, scrolled freely.
READING_MODE_CHOICES = ["chunked", "continuous"]
# Chunked mode: where the paragraph sits on screen (centered is easier on the eyes than at the top).
TEXT_POSITION_CHOICES = ["center", "top"]
MAXIMUM_PROJECT_NAME_LENGTH = 200
# Spell check: per-project list of issues the user chose to ignore (words, mostly names).
MAXIMUM_IGNORED_ISSUES = 5000
MAXIMUM_CHECKED_PARAGRAPHS = 5000
# Files bigger than this are refused, so a wrongly chosen file can't freeze the window.
MAXIMUM_TEXT_FILE_BYTES = 20 * 1024 * 1024
# EPUB books are zip files with images inside, so they may be bigger; only their text is read.
MAXIMUM_EPUB_FILE_BYTES = 500 * 1024 * 1024


# --------------------------------------------------------------------------------------------
# Shared parts (the same as in the other Amaredon apps): dialogs, files, single instance, window, settings
# --------------------------------------------------------------------------------------------

class InputMissingError(Exception):
    """The tab's text file is no longer where it was (moved, renamed, deleted, or its drive is disconnected)."""


class UserFacingError(Exception):
    """A problem that should be shown to the user as is."""


class DialogUnavailableError(Exception):
    pass


def run_applescript(script_lines, script_arguments):
    if sys.platform != "darwin" or shutil.which("osascript") is None:
        raise DialogUnavailableError("This dialog only works on macOS. Type or paste the path instead.")
    command = ["osascript"]
    for script_line in script_lines:
        command += ["-e", script_line]
    command += script_arguments
    completed_process = subprocess.run(command, capture_output=True, text=True)
    if completed_process.returncode != 0:
        if "-128" in completed_process.stderr:
            return None
        raise DialogUnavailableError(completed_process.stderr.strip() or "The dialog failed.")
    return completed_process.stdout.strip() or None


def existing_directory_or_empty(directory_path):
    expanded_path = os.path.expanduser((directory_path or "").strip())
    return expanded_path if expanded_path and os.path.isdir(expanded_path) else ""


CHOOSE_FILE_APPLESCRIPT_LINES = [
    "on run argv",
    "activate",
    "set startPath to item 1 of argv",
    "set allowMultiple to ((item 2 of argv) is \"yes\")",
    "set promptText to item 3 of argv",
    "if startPath is not \"\" then",
    "set chosenFiles to choose file with prompt promptText default location (POSIX file startPath) multiple selections allowed allowMultiple",
    "else",
    "set chosenFiles to choose file with prompt promptText multiple selections allowed allowMultiple",
    "end if",
    "if class of chosenFiles is not list then set chosenFiles to {chosenFiles}",
    "set outputLines to {}",
    "repeat with chosenFile in chosenFiles",
    "set end of outputLines to POSIX path of chosenFile",
    "end repeat",
    "set AppleScript's text item delimiters to linefeed",
    "return outputLines as text",
    "end run",
]


def reveal_in_finder(path_to_reveal):
    expanded_path = os.path.expanduser(path_to_reveal or "")
    if not os.path.exists(expanded_path):
        raise FileNotFoundError(f"Not found: {path_to_reveal}")
    if sys.platform != "darwin":
        raise DialogUnavailableError("Showing files in Finder only works on macOS.")
    subprocess.run(["open", "-R", expanded_path], check=False)


def remove_file_quietly(file_path):
    try:
        if file_path and os.path.exists(file_path):
            os.remove(file_path)
    except OSError:
        pass


def write_png_file(output_path, image_width, image_height, rgba_bytes):
    def png_chunk(chunk_type, chunk_data):
        chunk = chunk_type + chunk_data
        return struct.pack(">I", len(chunk_data)) + chunk + struct.pack(">I", zlib.crc32(chunk) & 0xFFFFFFFF)

    row_length = image_width * 4
    raw_rows = bytearray()
    for row_index in range(image_height):
        raw_rows.append(0)
        raw_rows += rgba_bytes[row_index * row_length:(row_index + 1) * row_length]
    png_bytes = b"\x89PNG\r\n\x1a\n"
    png_bytes += png_chunk(b"IHDR", struct.pack(">IIBBBBB", image_width, image_height, 8, 6, 0, 0, 0))
    png_bytes += png_chunk(b"IDAT", zlib.compress(bytes(raw_rows), 6))
    png_bytes += png_chunk(b"IEND", b"")
    with open(output_path, "wb") as png_file:
        png_file.write(png_bytes)


def create_icns_file(resources_directory):
    """Builds AppIcon.icns with the tools that ship with macOS (sips, iconutil). Returns True on success."""
    if shutil.which("sips") is None or shutil.which("iconutil") is None:
        return False
    with tempfile.TemporaryDirectory() as temporary_directory:
        base_png_path = os.path.join(temporary_directory, "base.png")
        draw_application_icon(base_png_path, 512)
        iconset_directory = os.path.join(temporary_directory, "AppIcon.iconset")
        os.mkdir(iconset_directory)
        for base_size in (16, 32, 128, 256):
            for multiplier, suffix in ((1, ""), (2, "@2x")):
                pixel_size = base_size * multiplier
                subprocess.run(
                    ["sips", "-z", str(pixel_size), str(pixel_size), base_png_path,
                     "--out", os.path.join(iconset_directory, f"icon_{base_size}x{base_size}{suffix}.png")],
                    capture_output=True, check=True,
                )
        shutil.copy(base_png_path, os.path.join(iconset_directory, "icon_512x512.png"))
        subprocess.run(
            ["iconutil", "-c", "icns", iconset_directory, "-o", os.path.join(resources_directory, "AppIcon.icns")],
            capture_output=True, check=True,
        )
    return True


def read_running_instance_information():
    """Returns the saved {url, token, ...} of a running copy of the app, or None if none is reachable."""
    try:
        with open(RUNNING_INSTANCE_FILE_PATH, "r", encoding="utf-8") as running_instance_file:
            instance_information = json.load(running_instance_file)
    except (OSError, ValueError):
        return None
    instance_url = instance_information.get("url")
    if not instance_url:
        return None
    try:
        with urllib.request.urlopen(instance_url + "api/ping", timeout=1.5) as ping_response:
            if json.loads(ping_response.read().decode("utf-8")).get("application") == APPLICATION_NAME:
                return instance_information
    except Exception:
        return None
    return None


def ask_running_instance_to_come_forward(instance_information):
    """Asks an already running copy to show its window. Returns True if it has one."""
    if not instance_information.get("hasNativeWindow") or not instance_information.get("token"):
        return False
    request = urllib.request.Request(
        instance_information["url"] + "api/focus", data=b"{}", method="POST",
        headers={"X-Session-Token": instance_information["token"], "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=2):
            return True
    except Exception:
        return False


def import_native_window_library():
    try:
        import webview
        return webview
    except Exception:
        return None


def prepare_macos_application_appearance():
    """Makes the menu bar and Dock say "Voice of Amaredon" with the app icon instead of "Python"."""
    if sys.platform != "darwin":
        return
    try:
        from Foundation import NSBundle
        main_bundle = NSBundle.mainBundle()
        for bundle_information in (main_bundle.localizedInfoDictionary(), main_bundle.infoDictionary()):
            if bundle_information is not None:
                bundle_information["CFBundleName"] = APPLICATION_NAME
    except Exception as appearance_error:
        print(f"(Could not set the application name: {appearance_error})")
    try:
        from AppKit import NSApplication, NSImage
        icon_path = Path(__file__).resolve().parent / "AppIcon.icns"
        if icon_path.exists():
            icon_image = NSImage.alloc().initWithContentsOfFile_(str(icon_path))
            if icon_image is not None:
                NSApplication.sharedApplication().setApplicationIconImage_(icon_image)
    except Exception as appearance_error:
        print(f"(Could not set the Dock icon: {appearance_error})")


def remove_running_instance_file(server_url):
    try:
        with open(RUNNING_INSTANCE_FILE_PATH, "r", encoding="utf-8") as running_instance_file:
            if json.load(running_instance_file).get("url") == server_url:
                os.remove(RUNNING_INSTANCE_FILE_PATH)
    except (OSError, ValueError):
        pass


def load_configuration():
    try:
        with open(CONFIGURATION_FILE_PATH, "r", encoding="utf-8") as configuration_file:
            return normalize_configuration(json.load(configuration_file))
    except FileNotFoundError:
        return build_default_configuration()
    except (OSError, ValueError) as loading_error:
        print(f"Could not read the configuration, starting with defaults: {loading_error}", file=sys.stderr)
        return build_default_configuration()


def save_configuration(configuration):
    APPLICATION_SUPPORT_DIRECTORY.mkdir(parents=True, exist_ok=True)
    file_descriptor, temporary_path = tempfile.mkstemp(
        dir=str(APPLICATION_SUPPORT_DIRECTORY), prefix=".configuration-", suffix=".json"
    )
    with os.fdopen(file_descriptor, "w", encoding="utf-8") as temporary_file:
        json.dump(configuration, temporary_file, indent=2, ensure_ascii=False)
    os.replace(temporary_path, CONFIGURATION_FILE_PATH)


def stop_when_idle(server):
    while True:
        time.sleep(60)
        if time.time() - server.last_activity_time > IDLE_SHUTDOWN_SECONDS:
            server.shutdown()
            return


def restart_natively_if_running_under_rosetta():
    """
    On Apple Silicon, a Python started in Intel mode (Rosetta) can't load parts that were installed for
    Apple Silicon only. If that happens anyway, start this program again, natively.
    """
    if sys.platform != "darwin" or os.environ.get("AMAREDON_RESTARTED_NATIVELY"):
        return
    try:
        translated = subprocess.run(["/usr/sbin/sysctl", "-n", "sysctl.proc_translated"], capture_output=True, text=True).stdout.strip()
    except OSError:
        return
    if translated == "1" and os.path.exists("/usr/bin/arch"):
        print("Running in Intel mode (Rosetta); starting again natively.")
        sys.stdout.flush()
        os.environ["AMAREDON_RESTARTED_NATIVELY"] = "1"
        os.execv("/usr/bin/arch", ["/usr/bin/arch", "-arm64", sys.executable, os.path.abspath(sys.argv[0]), *sys.argv[1:]])


def use_private_python_environment():
    """
    Makes the packages in the app's private environment (pywebview) importable.
    Normally Python finds them by itself, but the python.org Python on macOS, when started from inside
    an app bundle, can lose track of the environment and only see its own global packages.
    Adding the environment's folder explicitly works either way.
    """
    version_folder = f"python{sys.version_info.major}.{sys.version_info.minor}"
    private_packages_directory = PYTHON_ENVIRONMENT_DIRECTORY / "lib" / version_folder / "site-packages"
    if not private_packages_directory.is_dir() or str(private_packages_directory) in sys.path:
        return
    import site
    paths_before = list(sys.path)
    site.addsitedir(str(private_packages_directory))
    added_paths = [path for path in sys.path if path not in paths_before]
    # Put the private packages first, so they win over any older global copies.
    sys.path[:] = added_paths + paths_before


# --------------------------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------------------------

def build_default_configuration():
    return {
        "theme": "default",
        # Fonts: one for the whole window, one for the reading text and editor ("" = the system font, the default).
        # With syncReaderFont on, the reading text uses the window's font.
        "uiFont": "",
        "readerFont": "",
        "syncReaderFont": True,
        # Spell and grammar check of the reading text (edit mode is always checked).
        "spellCheck": True,
        # Reading speed measured last time, used for the first estimate of a new reading.
        "lastWordsPerMinute": DEFAULT_WORDS_PER_MINUTE,
        # The last "join paragraphs" setting chosen, used for new projects.
        "lastJoinBelowWords": DEFAULT_JOIN_BELOW_WORDS,
        # The last reading text size and brightness chosen, used for new projects.
        "lastFontSize": DEFAULT_FONT_SIZE,
        "lastTextBrightness": DEFAULT_TEXT_BRIGHTNESS,
        "lastPageScroll": DEFAULT_PAGE_SCROLL,
        "lastScrollSpeed": DEFAULT_SCROLL_SPEED,
        "lastAutoScrollSpeed": DEFAULT_AUTO_SCROLL_SPEED,
        "lastTextDirectory": "",
        # Each project reads one text file and keeps its own name, settings, place and difficulty ratings.
        # Projects stay when their tab is closed; they are only removed by deleting them on the home screen.
        "projects": [],
        # The projects open as tabs, in tab order, and the tab shown ("" = the home screen).
        "openProjectIds": [],
        "selectedProjectId": "",
        # Ratings saved per file by earlier versions ({file path: {paragraph key: rating}}): a new project
        # for one of these files starts with them.
        "legacyDifficultyRatings": {},
    }


def normalize_reading_position(raw_position):
    """Where a paused reading stands: the paragraph order in use and how far along it is."""
    if not isinstance(raw_position, dict):
        return None
    order_list = raw_position.get("orderList")
    if not isinstance(order_list, list) or not all(isinstance(index, int) and index >= 0 for index in order_list):
        return None
    try:
        position_index = int(raw_position.get("index", 0))
    except (TypeError, ValueError):
        return None
    if not order_list or not 0 <= position_index < len(order_list):
        return None
    return {"orderList": order_list, "index": position_index, "paragraphCount": int(raw_position.get("paragraphCount", len(order_list)))}


def normalize_join_below_words(raw_value, fallback_value):
    try:
        return min(max(int(raw_value), 0), MAXIMUM_JOIN_BELOW_WORDS)
    except (TypeError, ValueError):
        return fallback_value


def normalize_scroll_speed(raw_value):
    try:
        if isinstance(raw_value, bool):
            raise ValueError
        return round(min(max(float(raw_value), SCROLL_SPEED_RANGE[0]), SCROLL_SPEED_RANGE[1]), 1)
    except (TypeError, ValueError):
        return DEFAULT_SCROLL_SPEED


def normalize_whole_number(raw_value, allowed_range, fallback_value):
    if isinstance(raw_value, bool):
        return fallback_value
    try:
        return min(max(int(raw_value), allowed_range[0]), allowed_range[1])
    except (TypeError, ValueError):
        return fallback_value


def normalize_paragraph_ratings(raw_ratings):
    """{paragraph key: 1 easy, 2 normal, 3 hard}. The key is made from the paragraph's text."""
    if not isinstance(raw_ratings, dict):
        return {}
    return {str(paragraph_key): rating for paragraph_key, rating in raw_ratings.items()
            if isinstance(rating, int) and not isinstance(rating, bool) and rating in (1, 2, 3)}


def normalize_timestamp(raw_value):
    try:
        timestamp = float(raw_value)
        return timestamp if timestamp > 0 else 0.0
    except (TypeError, ValueError):
        return 0.0


def normalize_difficulty_ratings(raw_ratings):
    if not isinstance(raw_ratings, dict):
        return {}
    ratings_by_file = {}
    for file_path, raw_file_ratings in list(raw_ratings.items())[-MAXIMUM_RATED_FILES:]:
        if not isinstance(raw_file_ratings, dict):
            continue
        file_ratings = {str(paragraph_key): rating for paragraph_key, rating in raw_file_ratings.items()
                        if isinstance(rating, int) and not isinstance(rating, bool) and rating in (1, 2, 3)}
        if file_ratings:
            ratings_by_file[str(file_path)] = file_ratings
    return ratings_by_file


def name_from_path(file_path):
    file_name = os.path.basename(str(file_path).rstrip("/"))
    return os.path.splitext(file_name)[0] or file_name or "Untitled"


def normalize_continuous_position(raw_position):
    """Where a continuous reading stands: the paragraph at the top of the window and how far into it (0–1)."""
    if not isinstance(raw_position, dict):
        return None
    try:
        paragraph_index = int(raw_position.get("paragraph", 0))
        offset = min(max(float(raw_position.get("offset", 0)), 0.0), 1.0)
        paragraph_count = int(raw_position.get("paragraphCount", 0))
    except (TypeError, ValueError):
        return None
    if paragraph_index < 0:
        return None
    return {"paragraph": paragraph_index, "offset": round(offset, 4), "paragraphCount": max(paragraph_count, 0)}


def normalize_project(raw_project):
    if not isinstance(raw_project, dict) or not str(raw_project.get("id", "")).strip():
        return None
    file_path = str(raw_project.get("path", ""))
    project_name = str(raw_project.get("name", "")).strip()[:MAXIMUM_PROJECT_NAME_LENGTH]
    return {
        "id": str(raw_project["id"]),
        "name": project_name or name_from_path(file_path),
        # False while the name is still the one taken from the file, so it follows a new file.
        "nameIsCustom": bool(raw_project.get("nameIsCustom", False)) and bool(project_name),
        "path": file_path,
        "createdAt": normalize_timestamp(raw_project.get("createdAt")),
        "lastOpenedAt": normalize_timestamp(raw_project.get("lastOpenedAt")),
        "difficultyRatings": normalize_paragraph_ratings(raw_project.get("difficultyRatings")),
        # Spelling and grammar issues ignored in this project ("spelling:word", "grammar:text|message").
        "spellIgnore": [str(item)[:300] for item in raw_project.get("spellIgnore", []) if isinstance(item, str)][:MAXIMUM_IGNORED_ISSUES]
                       if isinstance(raw_project.get("spellIgnore"), list) else [],
        "order": raw_project.get("order") if raw_project.get("order") in ORDER_CHOICES else "linear",
        "fontSize": normalize_whole_number(raw_project.get("fontSize"), FONT_SIZE_RANGE,
                                           OLD_TEXT_SIZE_PIXELS.get(raw_project.get("textSize"), DEFAULT_FONT_SIZE)),
        "textBrightness": normalize_whole_number(raw_project.get("textBrightness"), TEXT_BRIGHTNESS_RANGE, DEFAULT_TEXT_BRIGHTNESS),
        "pageScroll": normalize_whole_number(raw_project.get("pageScroll"), PAGE_SCROLL_RANGE, DEFAULT_PAGE_SCROLL),
        "scrollSpeed": normalize_scroll_speed(raw_project.get("scrollSpeed")),
        "autoScrollSpeed": normalize_whole_number(raw_project.get("autoScrollSpeed"), AUTO_SCROLL_SPEED_RANGE, DEFAULT_AUTO_SCROLL_SPEED),
        "joinBelowWords": normalize_join_below_words(raw_project.get("joinBelowWords"), DEFAULT_JOIN_BELOW_WORDS),
        "difficulty": raw_project.get("difficulty") if raw_project.get("difficulty") in DIFFICULTY_FILTER_CHOICES else "all",
        "position": normalize_reading_position(raw_project.get("position")),
        "readingMode": raw_project.get("readingMode") if raw_project.get("readingMode") in READING_MODE_CHOICES else "chunked",
        "textPosition": raw_project.get("textPosition") if raw_project.get("textPosition") in TEXT_POSITION_CHOICES else "center",
        "continuousPosition": normalize_continuous_position(raw_project.get("continuousPosition")),
    }


def normalize_configuration(raw_configuration):
    configuration = build_default_configuration()
    if not isinstance(raw_configuration, dict):
        return configuration
    configuration["theme"] = str(raw_configuration.get("theme", "default")) or "default"
    configuration["uiFont"] = str(raw_configuration.get("uiFont", "") or "")[:200]
    configuration["readerFont"] = str(raw_configuration.get("readerFont", "") or "")[:200]
    configuration["syncReaderFont"] = raw_configuration.get("syncReaderFont", True) is not False
    configuration["spellCheck"] = raw_configuration.get("spellCheck", True) is not False
    configuration["lastScrollSpeed"] = normalize_scroll_speed(raw_configuration.get("lastScrollSpeed"))
    configuration["lastAutoScrollSpeed"] = normalize_whole_number(raw_configuration.get("lastAutoScrollSpeed"), AUTO_SCROLL_SPEED_RANGE, DEFAULT_AUTO_SCROLL_SPEED)
    try:
        words_per_minute = float(raw_configuration.get("lastWordsPerMinute", DEFAULT_WORDS_PER_MINUTE))
        if 20 <= words_per_minute <= 1500:
            configuration["lastWordsPerMinute"] = round(words_per_minute, 1)
    except (TypeError, ValueError):
        pass
    configuration["lastJoinBelowWords"] = normalize_join_below_words(raw_configuration.get("lastJoinBelowWords"), DEFAULT_JOIN_BELOW_WORDS)
    configuration["lastFontSize"] = normalize_whole_number(raw_configuration.get("lastFontSize"), FONT_SIZE_RANGE, DEFAULT_FONT_SIZE)
    configuration["lastTextBrightness"] = normalize_whole_number(raw_configuration.get("lastTextBrightness"), TEXT_BRIGHTNESS_RANGE, DEFAULT_TEXT_BRIGHTNESS)
    configuration["lastPageScroll"] = normalize_whole_number(raw_configuration.get("lastPageScroll"), PAGE_SCROLL_RANGE, DEFAULT_PAGE_SCROLL)
    configuration["lastTextDirectory"] = str(raw_configuration.get("lastTextDirectory", ""))

    if isinstance(raw_configuration.get("projects"), list):
        raw_projects = raw_configuration["projects"]
        raw_open_identifiers = raw_configuration.get("openProjectIds", [])
        raw_selected_identifier = raw_configuration.get("selectedProjectId", "")
        configuration["legacyDifficultyRatings"] = normalize_difficulty_ratings(raw_configuration.get("legacyDifficultyRatings"))
    else:
        # Settings from before projects: every open tab becomes a project, with the ratings of its file.
        legacy_ratings = normalize_difficulty_ratings(raw_configuration.get("difficultyRatings"))
        raw_tabs = raw_configuration.get("tabs") if isinstance(raw_configuration.get("tabs"), list) else []
        now = time.time()
        raw_projects = [dict(raw_tab, name=name_from_path(raw_tab.get("path", "")), createdAt=now, lastOpenedAt=now,
                             difficultyRatings=legacy_ratings.get(str(raw_tab.get("path", "")), {}))
                        for raw_tab in raw_tabs if isinstance(raw_tab, dict)]
        raw_open_identifiers = [str(raw_tab.get("id", "")) for raw_tab in raw_tabs if isinstance(raw_tab, dict)]
        raw_selected_identifier = raw_configuration.get("selectedTabId", "")
        configuration["legacyDifficultyRatings"] = legacy_ratings

    project_identifiers = set()
    for raw_project in raw_projects[:MAXIMUM_PROJECTS]:
        project = normalize_project(raw_project)
        if project and project["id"] not in project_identifiers:
            project_identifiers.add(project["id"])
            configuration["projects"].append(project)
    open_identifiers = []
    for identifier in raw_open_identifiers if isinstance(raw_open_identifiers, list) else []:
        if str(identifier) in project_identifiers and str(identifier) not in open_identifiers:
            open_identifiers.append(str(identifier))
    configuration["openProjectIds"] = open_identifiers
    configuration["selectedProjectId"] = str(raw_selected_identifier) if str(raw_selected_identifier) in open_identifiers else ""
    return configuration


# --------------------------------------------------------------------------------------------
# Reading text files
# --------------------------------------------------------------------------------------------

PERMISSION_DENIED_MESSAGE = (
    "macOS doesn't allow Voice of Amaredon to read this file. If it's in Desktop, Documents, Downloads, "
    "iCloud Drive or on an external drive, allow Voice of Amaredon in System Settings → Privacy & Security → "
    "Files and Folders, then come back to this window. Otherwise, check the file's permissions in Finder "
    "(File → Get Info → Sharing & Permissions)."
)


def describe_missing_file(expanded_path):
    """A short, specific explanation of why a file isn't where it was."""
    path_parts = Path(expanded_path).parts
    if len(path_parts) > 2 and path_parts[1] == "Volumes" and not os.path.isdir(os.path.join("/Volumes", path_parts[2])):
        return f"The drive “{path_parts[2]}” is not connected. Connect it, and the file is picked up again by itself."
    if os.path.isdir(expanded_path):
        return "There is now a folder with this name instead of a file."
    if not os.path.isdir(os.path.dirname(expanded_path)):
        return "The folder it was in no longer exists (moved, renamed or deleted)."
    return "The file was moved, renamed or deleted."


def check_text_file(expanded_path):
    """Returns the file's modification time. Raises InputMissingError or UserFacingError (no permission, other problems)."""
    try:
        file_status = os.stat(expanded_path)
    except FileNotFoundError:
        raise InputMissingError(expanded_path)
    except NotADirectoryError:
        raise InputMissingError(expanded_path)
    except PermissionError:
        raise UserFacingError(PERMISSION_DENIED_MESSAGE)
    except OSError as stat_error:
        raise UserFacingError(f"The file can't be reached: {stat_error.strerror or stat_error}.")
    if not stat.S_ISREG(file_status.st_mode):
        raise InputMissingError(expanded_path)
    if not os.access(expanded_path, os.R_OK):
        raise UserFacingError(PERMISSION_DENIED_MESSAGE)
    size_limit = MAXIMUM_EPUB_FILE_BYTES if expanded_path.lower().endswith(".epub") else MAXIMUM_TEXT_FILE_BYTES
    if file_status.st_size > size_limit:
        raise UserFacingError(f"This file is too big to read here ({file_status.st_size // (1024 * 1024)} MB). Files up to {size_limit // (1024 * 1024)} MB work.")
    return file_status.st_mtime


def decode_text_bytes(raw_bytes):
    """Returns (encoding, text). UTF-8 (with or without byte order mark) and UTF-16 (with one); anything else as Latin-1."""
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig", raw_bytes.decode("utf-8-sig", errors="replace")
    if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return "utf-16", raw_bytes.decode("utf-16")
        except UnicodeDecodeError:
            raise UserFacingError("This file says it's UTF-16 text but can't be read as such.")
    if b"\x00" in raw_bytes[:4096]:
        raise UserFacingError("This doesn't look like a text file. Choose a .md or .txt file.")
    try:
        return "utf-8", raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return "latin-1", raw_bytes.decode("latin-1")


def back_up_file_contents(expanded_path, raw_bytes):
    """Keeps a copy of a file's contents before it is changed; only the newest backups are kept."""
    BACKUP_DIRECTORY.mkdir(parents=True, exist_ok=True)
    stem, suffix = os.path.splitext(os.path.basename(expanded_path))
    backup_path = BACKUP_DIRECTORY / f"{stem} {time.strftime('%Y-%m-%d %H.%M.%S')}{suffix}"
    counter = 2
    while backup_path.exists():
        backup_path = BACKUP_DIRECTORY / f"{stem} {time.strftime('%Y-%m-%d %H.%M.%S')} {counter}{suffix}"
        counter += 1
    backup_path.write_bytes(raw_bytes)
    backups = sorted(BACKUP_DIRECTORY.iterdir(), key=lambda path: path.stat().st_mtime)
    for old_backup in backups[:-MAXIMUM_BACKUP_FILES]:
        remove_file_quietly(old_backup)


# --------------------------------------------------------------------------------------------
# EPUB books (read-only): their chapters become the same paragraph text as a Markdown file
# --------------------------------------------------------------------------------------------

EPUB_BLOCK_TAGS = {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote", "pre", "tr", "dt", "dd",
                   "figcaption", "section", "article", "header", "footer", "table", "ul", "ol", "dl", "hr", "td", "th"}
EPUB_SKIPPED_TAGS = {"script", "style", "head", "title", "svg", "math", "nav", "aside", "rt", "rp", "noscript"}
EPUB_SKIPPED_TYPES = {"noteref", "footnote", "endnote", "rearnote", "pagebreak", "toc"}


class EpubChapterParser(HTMLParser):
    """
    Turns one chapter page (XHTML) into paragraphs: one per block (p, li, heading, ...), headings marked with #,
    bold and italics with ** and *. Remembers which paragraph each element id starts at, for chapter links.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.paragraphs = []
        self.current_parts = []
        self.heading_level = 0
        self.skip_depth = 0
        self.skip_stack = []
        self.id_positions = {}
        self.open_markers = []   # (tag, index of its opening marker in current_parts)

    def open_marker(self, tag, marker):
        self.open_markers.append((tag, len(self.current_parts)))
        self.current_parts.append(marker)

    def close_marker(self, tag, marker):
        """Closes bold/italics; if only spaces were inside, the markers are dropped (no empty ** or *)."""
        for position in range(len(self.open_markers) - 1, -1, -1):
            if self.open_markers[position][0] == tag:
                _, opening_index = self.open_markers.pop(position)
                if opening_index < len(self.current_parts) and not "".join(self.current_parts[opening_index + 1:]).strip():
                    self.current_parts[opening_index] = ""
                    return
                break
        else:
            return
        self.current_parts.append(marker)

    def flush(self):
        for tag, _ in reversed(self.open_markers):   # bold/italics left open at the end of the block
            self.close_marker(tag, "**" if tag == "bold" else "*")
        text = re.sub(r"[ \t\r\f\v]+", " ", "".join(self.current_parts))
        text = "\n".join(line.strip() for line in text.split("\n"))
        text = re.sub(r"\n{2,}", "\n", text).strip()
        text = re.sub(r" {2,}", " ", text).strip()
        if text and re.search(r"[\w]", text):
            if self.heading_level:
                text = "#" * self.heading_level + " " + text.replace("\n", " ")
            self.paragraphs.append(text)
        self.current_parts = []
        self.open_markers = []

    def handle_starttag(self, tag, attributes):
        attribute_map = dict(attributes)
        element_id = attribute_map.get("id")
        if element_id and element_id not in self.id_positions:
            self.id_positions[element_id] = len(self.paragraphs) + (1 if "".join(self.current_parts).strip() else 0)
        element_type = (attribute_map.get("epub:type") or attribute_map.get("role") or "").replace("doc-", "")
        if self.skip_depth or tag in EPUB_SKIPPED_TAGS or any(kind in EPUB_SKIPPED_TYPES for kind in element_type.split()):
            if tag not in ("br", "img", "hr", "meta", "link", "input"):
                self.skip_depth += 1
                self.skip_stack.append(tag)
            return
        if tag in EPUB_BLOCK_TAGS:
            self.flush()
            if re.fullmatch(r"h[1-6]", tag):
                self.heading_level = min(int(tag[1]), 3)
        elif tag == "br":
            self.current_parts.append("\n")
        elif tag in ("b", "strong"):
            self.open_marker("bold", "**")
        elif tag in ("i", "em", "cite"):
            self.open_marker("italic", "*")

    def handle_startendtag(self, tag, attributes):
        if tag == "br" and not self.skip_depth:
            self.current_parts.append("\n")
        elif tag == "hr" and not self.skip_depth:
            self.flush()
        else:
            dict_attributes = dict(attributes)
            if dict_attributes.get("id") and dict_attributes["id"] not in self.id_positions:
                self.id_positions[dict_attributes["id"]] = len(self.paragraphs)

    def handle_endtag(self, tag):
        if self.skip_depth:
            if self.skip_stack and self.skip_stack[-1] == tag:
                self.skip_stack.pop()
                self.skip_depth -= 1
            return
        if tag in EPUB_BLOCK_TAGS:
            self.flush()
            if re.fullmatch(r"h[1-6]", tag):
                self.heading_level = 0
        elif tag in ("b", "strong"):
            self.close_marker("bold", "**")
        elif tag in ("i", "em", "cite"):
            self.close_marker("italic", "*")

    def handle_data(self, data):
        if not self.skip_depth:
            self.current_parts.append(data.replace("\n", " "))

    def close(self):
        super().close()
        self.flush()


def _epub_local_name(tag):
    return tag.rsplit("}", 1)[-1]


def _epub_join(base_directory, href):
    joined = os.path.normpath(os.path.join(base_directory, urllib.parse.unquote(href.split("#", 1)[0]))).replace(os.sep, "/")
    return joined.lstrip("./") if joined.startswith("./") else joined


def read_epub_table_of_contents(book, opf_directory, manifest, opf_root):
    """[(chapter file path in the zip, anchor or "", title)] from the EPUB 3 nav page or the EPUB 2 NCX file."""
    entries = []
    nav_item = next((item for item in manifest.values() if "nav" in item["properties"].split()), None)
    if nav_item:
        try:
            nav_root = ElementTree.fromstring(book.read(nav_item["path"]))
            nav_directory = os.path.dirname(nav_item["path"])
            for nav_element in nav_root.iter():
                if _epub_local_name(nav_element.tag) != "nav":
                    continue
                nav_type = next((value for key, value in nav_element.attrib.items() if _epub_local_name(key) == "type"), "")
                if "toc" not in nav_type.split():
                    continue
                for link in nav_element.iter():
                    if _epub_local_name(link.tag) == "a" and link.get("href"):
                        title = re.sub(r"\s+", " ", "".join(link.itertext())).strip()
                        href = link.get("href")
                        entries.append((_epub_join(nav_directory, href), href.split("#", 1)[1] if "#" in href else "", title))
                break
        except (KeyError, ElementTree.ParseError):
            entries = []
    if not entries:
        spine_element = next((element for element in opf_root.iter() if _epub_local_name(element.tag) == "spine"), None)
        ncx_item = manifest.get(spine_element.get("toc", "")) if spine_element is not None else None
        ncx_item = ncx_item or next((item for item in manifest.values() if item["mediaType"] == "application/x-dtbncx+xml"), None)
        if ncx_item:
            try:
                ncx_root = ElementTree.fromstring(book.read(ncx_item["path"]))
                ncx_directory = os.path.dirname(ncx_item["path"])
                for nav_point in ncx_root.iter():
                    if _epub_local_name(nav_point.tag) != "navPoint":
                        continue
                    label = next((element for element in nav_point.iter() if _epub_local_name(element.tag) == "text"), None)
                    content = next((element for element in nav_point if _epub_local_name(element.tag) == "content"), None)
                    if label is not None and content is not None and content.get("src"):
                        source = content.get("src")
                        entries.append((_epub_join(ncx_directory, source), source.split("#", 1)[1] if "#" in source else "",
                                        re.sub(r"\s+", " ", label.text or "").strip()))
            except (KeyError, ElementTree.ParseError):
                pass
    return entries


def read_epub_file(expanded_path, modified_time):
    """
    Reads an EPUB book (read-only): the chapters in reading order become paragraphs (as in a Markdown file), and
    the table of contents becomes a chapter list. Copy-protected (DRM) books can't be read.
    """
    try:
        book = zipfile.ZipFile(expanded_path)
    except FileNotFoundError:
        raise InputMissingError(expanded_path)
    except PermissionError:
        raise UserFacingError(PERMISSION_DENIED_MESSAGE)
    except (zipfile.BadZipFile, OSError):
        raise UserFacingError("This doesn't look like an EPUB book (it can't be opened as one).")
    with book:
        names = set(book.namelist())
        if "META-INF/encryption.xml" in names:
            # Some DRM-free books only scramble their embedded fonts; a book is copy-protected when its pages are.
            encrypted_files = re.findall(r"CipherReference[^>]*URI=[\"']([^\"']+)", book.read("META-INF/encryption.xml").decode("utf-8", errors="replace"))
            if any(name.lower().split("#")[0].endswith((".html", ".xhtml", ".htm", ".xml")) for name in encrypted_files):
                raise UserFacingError("This book is copy-protected (DRM), so its text can't be read. Books bought in stores like "
                                      "Apple Books or Kindle usually are; DRM-free EPUB files work.")
        try:
            container = ElementTree.fromstring(book.read("META-INF/container.xml"))
            opf_path = next(element.get("full-path") for element in container.iter() if _epub_local_name(element.tag) == "rootfile")
            opf_root = ElementTree.fromstring(book.read(opf_path))
        except (KeyError, StopIteration, ElementTree.ParseError):
            raise UserFacingError("This EPUB book is damaged: its list of contents can't be read.")
        opf_directory = os.path.dirname(opf_path)
        manifest = {}
        for element in opf_root.iter():
            if _epub_local_name(element.tag) == "item" and element.get("id") and element.get("href"):
                manifest[element.get("id")] = {"path": _epub_join(opf_directory, element.get("href")),
                                               "mediaType": element.get("media-type", ""), "properties": element.get("properties", "")}
        spine = [element.get("idref") for element in opf_root.iter()
                 if _epub_local_name(element.tag) == "itemref" and element.get("linear", "yes") != "no"]
        title_element = next((element for element in opf_root.iter() if _epub_local_name(element.tag) == "title"), None)
        book_title = (title_element.text or "").strip() if title_element is not None else ""
        table_of_contents = read_epub_table_of_contents(book, opf_directory, manifest, opf_root)

        paragraphs = []
        chapters = []
        seen_paths = set()
        for item_id in spine:
            item = manifest.get(item_id)
            if not item or item["path"] in seen_paths or item["path"] not in names:
                continue
            if "html" not in item["mediaType"] and not item["path"].lower().endswith((".html", ".xhtml", ".htm")):
                continue
            seen_paths.add(item["path"])
            parser = EpubChapterParser()
            try:
                parser.feed(book.read(item["path"]).decode("utf-8", errors="replace"))
                parser.close()
            except Exception:
                continue
            start = len(paragraphs)
            paragraphs.extend(parser.paragraphs)
            listed = [(anchor, title) for path, anchor, title in table_of_contents if path == item["path"] and title]
            for anchor, title in listed:
                position = start + parser.id_positions.get(anchor, 0) if anchor else start
                if position < len(paragraphs):
                    chapters.append({"title": title, "paragraph": position})
            if not listed and len(paragraphs) > start and not table_of_contents:
                # No table of contents: each chapter page that starts with a heading is a chapter.
                first = paragraphs[start]
                if first.startswith("#"):
                    chapters.append({"title": first.lstrip("#").strip().replace("*", ""), "paragraph": start})
    if not paragraphs:
        raise UserFacingError("No readable text was found in this EPUB book.")
    chapters.sort(key=lambda chapter: chapter["paragraph"])
    unique_chapters = []
    for chapter in chapters:
        if not unique_chapters or unique_chapters[-1]["paragraph"] != chapter["paragraph"]:
            unique_chapters.append(chapter)
    file_name = os.path.basename(expanded_path)
    return {
        "path": expanded_path,
        "fileName": file_name,
        "stem": book_title or os.path.splitext(file_name)[0] or file_name,
        "isMarkdown": True,
        "isEpub": True,
        "chapters": unique_chapters,
        "text": "\n\n".join(paragraphs) + "\n",
        "modifiedTime": modified_time,
    }


def write_text_file(file_path, expected_modified_time, new_text):
    """
    Saves an edit. Refuses when the file changed on disk since it was read (another app edited it), keeps the
    file's encoding and line endings (the text arrives with them already in place), backs up the old version,
    and writes in place so the file keeps its permissions, Finder tags and Dropbox history.
    """
    expanded_path = os.path.abspath(os.path.expanduser((file_path or "").strip()))
    if expanded_path.lower().endswith(".epub"):
        raise UserFacingError("EPUB books are read-only here, so nothing was changed.")
    modified_time = check_text_file(expanded_path)
    if expected_modified_time is None or abs(modified_time - float(expected_modified_time)) > 0.0005:
        raise UserFacingError("The file was changed by another app since it was opened here, so your edit was not saved "
                              "(that would overwrite the other change). Copy your text if you need it, then press Esc again "
                              "to discard the edit; the file is then read again.")
    try:
        with open(expanded_path, "rb") as text_file:
            old_bytes = text_file.read()
        encoding = decode_text_bytes(old_bytes)[0]
        try:
            new_bytes = new_text.encode(encoding)
        except UnicodeEncodeError:
            new_bytes = new_text.encode("utf-8")   # a Latin-1 file that now has characters Latin-1 can't hold
        if new_bytes == old_bytes:
            return read_text_file(expanded_path)
        if not os.access(expanded_path, os.W_OK):
            raise PermissionError(expanded_path)
        back_up_file_contents(expanded_path, old_bytes)
        with open(expanded_path, "r+b") as text_file:
            text_file.write(new_bytes)
            text_file.truncate()
            text_file.flush()
            os.fsync(text_file.fileno())
    except FileNotFoundError:
        raise InputMissingError(expanded_path)
    except PermissionError:
        raise UserFacingError("Voice of Amaredon may not change this file (it's read-only, or macOS doesn't allow it). "
                              "Your edit was not saved. Copy your text if you need it, then press Esc again to discard the edit.")
    except OSError as writing_error:
        raise UserFacingError(f"The file couldn't be saved: {writing_error.strerror or writing_error}. "
                              "Copy your text if you need it, then press Esc again to discard the edit.")
    return read_text_file(expanded_path)


def read_text_file(file_path):
    """Returns the file's text and details. Raises InputMissingError when it's gone, UserFacingError when it can't be read."""
    expanded_path = os.path.abspath(os.path.expanduser((file_path or "").strip()))
    modified_time = check_text_file(expanded_path)
    if expanded_path.lower().endswith(".epub"):
        return read_epub_file(expanded_path, modified_time)
    try:
        with open(expanded_path, "rb") as text_file:
            raw_bytes = text_file.read()
    except FileNotFoundError:
        raise InputMissingError(expanded_path)
    except PermissionError:
        raise UserFacingError(PERMISSION_DENIED_MESSAGE)
    except OSError as reading_error:
        raise UserFacingError(f"The file couldn't be read: {reading_error.strerror or reading_error}. If it's on an external or network drive, check that the drive is still connected.")
    text = decode_text_bytes(raw_bytes)[1]
    file_name = os.path.basename(expanded_path)
    return {
        "path": expanded_path,
        "fileName": file_name,
        "stem": os.path.splitext(file_name)[0] or file_name,
        "isMarkdown": file_name.lower().endswith((".md", ".markdown")),
        "text": text,
        "modifiedTime": modified_time,
    }


_installed_font_families = None


def list_installed_font_families():
    """The font families installed on this computer, sorted by name (looked up once)."""
    global _installed_font_families
    if _installed_font_families is not None:
        return _installed_font_families
    families = set()
    try:
        from AppKit import NSFontManager   # part of pywebview's macOS dependencies
        families.update(str(family) for family in NSFontManager.sharedFontManager().availableFontFamilies())
    except Exception:
        pass
    if not families and shutil.which("fc-list"):
        try:
            output = subprocess.run(["fc-list", ":", "family"], capture_output=True, text=True, timeout=10).stdout
            families.update(line.split(",")[0].strip() for line in output.splitlines() if line.strip())
        except (OSError, subprocess.SubprocessError):
            pass
    if not families:
        # Last resort: the names of the font files in the usual macOS font folders.
        for font_directory in ("/System/Library/Fonts", "/Library/Fonts", os.path.expanduser("~/Library/Fonts")):
            try:
                for file_name in os.listdir(font_directory):
                    stem, extension = os.path.splitext(file_name)
                    if extension.lower() in (".ttf", ".otf", ".ttc", ".dfont"):
                        families.add(re.sub(r"[-_ ]?(Regular|Bold|Italic|Light|Medium|Semibold|Black|Thin)$", "", stem))
            except OSError:
                pass
    # Names starting with a dot or # are hidden system fonts.
    _installed_font_families = sorted((family for family in families if family and not family.startswith((".", "#"))), key=str.casefold)
    return _installed_font_families


# --------------------------------------------------------------------------------------------
# Study panel: word definitions
# --------------------------------------------------------------------------------------------

_definition_cache = {}
MAXIMUM_LOOKUP_LENGTH = 64


def look_up_in_macos_dictionary(term):
    """
    The definition from the Mac's own dictionaries (the ones the Dictionary app uses), as plain text, or None.
    Uses Dictionary Services through ctypes, so nothing extra has to be installed; works offline.
    """
    if sys.platform != "darwin":
        return None
    import ctypes
    try:
        core_foundation = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        core_services = ctypes.CDLL("/System/Library/Frameworks/CoreServices.framework/CoreServices")
    except OSError:
        return None

    class CFRange(ctypes.Structure):
        _fields_ = [("location", ctypes.c_long), ("length", ctypes.c_long)]

    utf8_encoding = 0x08000100
    create_string = core_foundation.CFStringCreateWithCString
    create_string.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
    create_string.restype = ctypes.c_void_p
    string_length = core_foundation.CFStringGetLength
    string_length.argtypes = [ctypes.c_void_p]
    string_length.restype = ctypes.c_long
    maximum_size = core_foundation.CFStringGetMaximumSizeForEncoding
    maximum_size.argtypes = [ctypes.c_long, ctypes.c_uint32]
    maximum_size.restype = ctypes.c_long
    copy_to_buffer = core_foundation.CFStringGetCString
    copy_to_buffer.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
    copy_to_buffer.restype = ctypes.c_bool
    release = core_foundation.CFRelease
    release.argtypes = [ctypes.c_void_p]
    release.restype = None
    copy_definition = core_services.DCSCopyTextDefinition
    copy_definition.argtypes = [ctypes.c_void_p, ctypes.c_void_p, CFRange]
    copy_definition.restype = ctypes.c_void_p

    term_reference = create_string(None, term.encode("utf-8"), utf8_encoding)
    if not term_reference:
        return None
    try:
        definition_reference = copy_definition(None, term_reference, CFRange(0, string_length(term_reference)))
        if not definition_reference:
            return None
        try:
            buffer_size = maximum_size(string_length(definition_reference), utf8_encoding) + 1
            text_buffer = ctypes.create_string_buffer(buffer_size)
            if not copy_to_buffer(definition_reference, text_buffer, buffer_size, utf8_encoding):
                return None
            return text_buffer.value.decode("utf-8", errors="replace").strip() or None
        finally:
            release(definition_reference)
    finally:
        release(term_reference)


def look_up_online(term):
    """English definitions from the free dictionaryapi.dev service; None when it can't be reached."""
    address = "https://api.dictionaryapi.dev/api/v2/entries/en/" + urllib.parse.quote(term.lower())
    try:
        request = urllib.request.Request(address, headers={"User-Agent": f"{APPLICATION_NAME}/{APPLICATION_VERSION}"})
        with urllib.request.urlopen(request, timeout=6) as response:
            entries = json.load(response)
    except urllib.error.HTTPError as http_error:
        return {"found": False} if http_error.code == 404 else None
    except (OSError, ValueError):
        return None
    if not isinstance(entries, list) or not entries:
        return {"found": False}
    phonetic = ""
    senses = []
    for entry in entries[:3]:
        if not isinstance(entry, dict):
            continue
        phonetic = phonetic or entry.get("phonetic") or next(
            (item.get("text") for item in entry.get("phonetics", []) if isinstance(item, dict) and item.get("text")), "")
        for meaning in entry.get("meanings", []):
            definitions = [{"definition": str(item.get("definition", "")), "example": str(item.get("example", "") or "")}
                           for item in meaning.get("definitions", [])[:4] if isinstance(item, dict)]
            if definitions:
                senses.append({"partOfSpeech": str(meaning.get("partOfSpeech", "")), "definitions": definitions})
    return {"found": bool(senses), "word": str(entries[0].get("word", term)) if isinstance(entries[0], dict) else term,
            "phonetic": str(phonetic or ""), "senses": senses[:6], "source": "Free Dictionary (dictionaryapi.dev)"}


def define_word(raw_word):
    """The definition of a clicked word: the Mac's dictionaries first, then the online dictionary."""
    word = re.sub(r"\s+", " ", str(raw_word or "")).strip().strip("'’\"“”-–—.,;:!?()[]{}")[:MAXIMUM_LOOKUP_LENGTH]
    if not word:
        raise UserFacingError("No word to look up.")
    if word in _definition_cache:
        return _definition_cache[word]
    candidates = [word]
    without_possessive = re.sub(r"['’]s$", "", word)
    for candidate in (without_possessive, word.lower(), without_possessive.lower()):
        if candidate and candidate not in candidates:
            candidates.append(candidate)
    result = None
    for candidate in candidates:
        definition_text = look_up_in_macos_dictionary(candidate)
        if definition_text:
            result = {"found": True, "word": candidate, "source": "macOS Dictionary", "text": definition_text}
            break
    online_unreachable = False
    if result is None:
        for candidate in candidates[-1:] + ([candidates[0]] if len(candidates) > 1 else []):
            online = look_up_online(candidate)
            if online is None:
                online_unreachable = True
                break
            if online.get("found"):
                result = dict(online)
                break
    if result is None:
        result = {"found": False, "word": word,
                  "message": "No definition found." + (" (The online dictionary couldn't be reached either.)" if online_unreachable else "")}
    if not online_unreachable:
        _definition_cache[word] = result
    return result


_synonym_cache = {}
SYNONYM_PART_NAMES = {"n": "noun", "v": "verb", "adj": "adjective", "adv": "adverb"}
MAXIMUM_SYNONYMS = 60


def fetch_json(address):
    """A small JSON request; raises urllib.error.HTTPError, OSError or ValueError when it fails."""
    request = urllib.request.Request(address, headers={"User-Agent": f"{APPLICATION_NAME}/{APPLICATION_VERSION}"})
    with urllib.request.urlopen(request, timeout=6) as response:
        return json.load(response)


def synonyms_from_datamuse(term):
    """Synonyms from the free Datamuse word service, grouped by part of speech; None when it can't be reached."""
    address = "https://api.datamuse.com/words?md=p&max=" + str(MAXIMUM_SYNONYMS) + "&rel_syn=" + urllib.parse.quote(term)
    try:
        entries = fetch_json(address)
    except (OSError, ValueError):
        return None
    groups = {}
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict) or not isinstance(entry.get("word"), str):
            continue
        tags = [tag for tag in entry.get("tags", []) if tag in SYNONYM_PART_NAMES]
        part = SYNONYM_PART_NAMES[tags[0]] if tags else ""
        groups.setdefault(part, []).append(entry["word"])
    ordered_parts = sorted(groups, key=lambda part: part == "")   # words without a part of speech last
    return [{"partOfSpeech": part, "words": groups[part]} for part in ordered_parts]


def synonyms_from_free_dictionary(term):
    """Synonyms listed by dictionaryapi.dev, grouped by part of speech; None when it can't be reached."""
    try:
        entries = fetch_json("https://api.dictionaryapi.dev/api/v2/entries/en/" + urllib.parse.quote(term))
    except urllib.error.HTTPError as http_error:
        return [] if http_error.code == 404 else None
    except (OSError, ValueError):
        return None
    groups = {}
    for entry in entries if isinstance(entries, list) else []:
        for meaning in entry.get("meanings", []) if isinstance(entry, dict) else []:
            if not isinstance(meaning, dict):
                continue
            words = groups.setdefault(str(meaning.get("partOfSpeech", "")), [])
            found = list(meaning.get("synonyms", []))
            for definition in meaning.get("definitions", []):
                if isinstance(definition, dict):
                    found.extend(definition.get("synonyms", []))
            for word in found:
                if isinstance(word, str) and word not in words:
                    words.append(word)
    return [{"partOfSpeech": part, "words": words[:MAXIMUM_SYNONYMS]} for part, words in groups.items() if words]


def find_synonyms(raw_word):
    """Synonyms of a clicked word, for the Study panel. These need the internet (the Mac has no thesaurus API)."""
    word = re.sub(r"\s+", " ", str(raw_word or "")).strip().strip("'’\"“”-–—.,;:!?()[]{}")[:MAXIMUM_LOOKUP_LENGTH]
    word = re.sub(r"['’]s$", "", word).lower()
    if not word:
        raise UserFacingError("No word to look up.")
    if word in _synonym_cache:
        return _synonym_cache[word]
    groups = synonyms_from_datamuse(word)
    source = "Datamuse"
    if not groups:
        backup_groups = synonyms_from_free_dictionary(word)
        if backup_groups:
            groups, source = backup_groups, "Free Dictionary (dictionaryapi.dev)"
        elif groups is None and backup_groups is None:
            return {"available": False, "word": word, "groups": [],
                    "message": "Synonyms need an internet connection, and the word services couldn't be reached."}
    result = {"available": True, "word": word, "groups": groups or [], "source": source}
    _synonym_cache[word] = result
    return result


# --------------------------------------------------------------------------------------------
# Spelling and grammar (macOS's own checker, offline)
# --------------------------------------------------------------------------------------------

def turn_on_spelling_and_grammar_underlines():
    """Edit mode: WebKit's text boxes underline spelling (red) and grammar (green) as you type, like TextEdit."""
    if sys.platform != "darwin":
        return
    try:
        from Foundation import NSUserDefaults
        defaults = NSUserDefaults.standardUserDefaults()
        defaults.setBool_forKey_(True, "WebContinuousSpellCheckingEnabled")
        defaults.setBool_forKey_(True, "WebGrammarCheckingEnabled")
    except Exception as error:
        print(f"Could not turn on spelling underlines: {error}", flush=True)


def _range_parts(range_value):
    """(location, length) from an NSRange, whatever form it arrives in."""
    if hasattr(range_value, "rangeValue"):
        range_value = range_value.rangeValue()
    if hasattr(range_value, "location"):
        return int(range_value.location), int(range_value.length)
    location, length = range_value
    return int(location), int(length)


def check_spelling_and_grammar(paragraphs):
    """
    Checks each paragraph with macOS's spell and grammar checker (the one TextEdit uses; offline, in the
    languages set up on the Mac). Returns per paragraph a list of issues with UTF-16 offsets (as JavaScript
    counts), or None when the checker isn't available (not on a Mac).
    """
    if sys.platform != "darwin":
        return None
    try:
        from AppKit import NSSpellChecker
    except Exception:
        return None
    checker = NSSpellChecker.sharedSpellChecker()
    spelling_type, grammar_type = 1 << 1, 1 << 2
    document_tag = NSSpellChecker.uniqueSpellDocumentTag()
    all_issues = []
    for text in paragraphs:
        issues = []
        text_length = len(text.encode("utf-16-le")) // 2
        if text.strip():
            try:
                output = checker.checkString_range_types_options_inSpellDocumentWithTag_orthography_wordCount_(
                    text, (0, text_length), spelling_type | grammar_type, None, document_tag, None, None)
                results = output[0] if isinstance(output, tuple) else output
            except Exception as error:
                print(f"Spell check of a paragraph failed: {error}", flush=True)
                results = []
            for result in results or []:
                location, length = _range_parts(result.range())
                if result.resultType() == spelling_type:
                    try:
                        guesses = checker.guessesForWordRange_inString_language_inSpellDocumentWithTag_(
                            (location, length), text, None, document_tag) or []
                    except Exception:
                        guesses = []
                    issues.append({"start": location, "length": length, "kind": "spelling",
                                   "message": "Possible spelling mistake", "suggestions": [str(guess) for guess in guesses][:6]})
                elif result.resultType() == grammar_type:
                    for detail in result.grammarDetails() or []:
                        detail_location, detail_length = _range_parts(detail.get("NSGrammarRange", (0, length)))
                        # The detail's range is relative to the sentence the result covers.
                        if detail_location + detail_length <= length:
                            detail_location += location
                        if detail_length <= 0 or detail_location + detail_length > text_length:
                            continue
                        issues.append({"start": detail_location, "length": detail_length, "kind": "grammar",
                                       "message": str(detail.get("NSGrammarUserDescription") or "Possible grammar problem"),
                                       "suggestions": [str(correction) for correction in (detail.get("NSGrammarCorrections") or [])][:6]})
        all_issues.append(issues)
    try:
        checker.closeSpellDocumentWithTag_(document_tag)
    except Exception:
        pass
    return all_issues


def choose_text_files_with_dialog(start_directory, allow_multiple):
    prompt_text = "Choose one or more .md, .txt or .epub files" if allow_multiple else "Choose the file for this project"
    chosen_text = run_applescript(CHOOSE_FILE_APPLESCRIPT_LINES,
                                  [existing_directory_or_empty(start_directory), "yes" if allow_multiple else "no", prompt_text])
    return [line.strip() for line in (chosen_text or "").splitlines() if line.strip()]


# --------------------------------------------------------------------------------------------
# Local web server that powers the window
# --------------------------------------------------------------------------------------------

class VoiceServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, server_address, request_handler_class):
        super().__init__(server_address, request_handler_class)
        self.session_token = secrets.token_urlsafe(24)
        self.last_activity_time = time.time()
        self.configuration_lock = threading.Lock()
        # Replaced in native window mode.
        self.bring_window_to_front = None
        self.request_quit = self.shutdown
        self.toggle_native_fullscreen = None
        # Native window only (macOS): runs a function on the main thread and returns its result.
        self.run_on_main_thread = None
        # Native window only: asks before the window closes while a paragraph edit is open (not saved yet).
        self.set_close_confirmation = None


class VoiceRequestHandler(BaseHTTPRequestHandler):
    server_version = "VoiceOfAmaredon/" + APPLICATION_VERSION

    def log_message(self, message_format, *message_arguments):
        pass

    def is_host_header_trusted(self):
        port_number = self.server.server_address[1]
        return self.headers.get("Host", "") in {f"127.0.0.1:{port_number}", f"localhost:{port_number}"}

    def is_api_request_authorized(self):
        return self.is_host_header_trusted() and secrets.compare_digest(
            self.headers.get("X-Session-Token", ""), self.server.session_token
        )

    def send_bytes(self, body_bytes, content_type, status_code=200):
        self.send_response(status_code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body_bytes)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body_bytes)

    def send_json(self, payload, status_code=200):
        self.send_bytes(json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", status_code)

    def send_error_json(self, message, status_code, **extra_fields):
        self.send_json(dict({"error": message}, **extra_fields), status_code)

    def read_json_body(self):
        content_length = int(self.headers.get("Content-Length", "0") or "0")
        if content_length <= 0:
            return {}
        return json.loads(self.rfile.read(content_length).decode("utf-8"))

    def do_GET(self):
        if not self.is_host_header_trusted():
            self.send_error_json("Forbidden", 403)
            return
        request_path = urlparse(self.path).path
        if request_path in ("/", "/index.html"):
            page_bytes = PAGE_HTML.replace("__SESSION_TOKEN__", self.server.session_token).encode("utf-8")
            self.send_bytes(page_bytes, "text/html; charset=utf-8")
            return
        if request_path == "/api/ping":
            self.send_json({"application": APPLICATION_NAME})
            return
        if not self.is_api_request_authorized():
            self.send_error_json("Forbidden", 403)
            return
        self.server.last_activity_time = time.time()
        if request_path == "/api/state":
            with self.server.configuration_lock:
                configuration = load_configuration()
            self.send_json({"configuration": configuration, "hasNativeWindow": self.server.toggle_native_fullscreen is not None})
        elif request_path == "/api/fonts":
            self.send_json({"fonts": list_installed_font_families()})
        else:
            self.send_error_json("Not found", 404)

    def do_POST(self):
        if not self.is_api_request_authorized():
            self.send_error_json("Forbidden", 403)
            return
        self.server.last_activity_time = time.time()
        request_path = urlparse(self.path).path
        try:
            request_body = self.read_json_body()
        except ValueError:
            self.send_error_json("Invalid JSON", 400)
            return

        try:
            if request_path == "/api/session":
                with self.server.configuration_lock:
                    configuration = load_configuration()
                    configuration.update({key: value for key, value in request_body.items()
                                          if key in ("theme", "uiFont", "readerFont", "syncReaderFont", "spellCheck", "lastScrollSpeed", "lastAutoScrollSpeed", "lastWordsPerMinute", "lastJoinBelowWords", "lastFontSize", "lastTextBrightness", "lastPageScroll",
                                                     "projects", "openProjectIds", "selectedProjectId")})
                    save_configuration(normalize_configuration(configuration))
                self.send_json({"ok": True})

            elif request_path == "/api/choose-texts":
                with self.server.configuration_lock:
                    start_directory = load_configuration().get("lastTextDirectory", "")
                start_directory = str(request_body.get("startDirectory", "")) or start_directory
                chosen_paths = choose_text_files_with_dialog(start_directory, bool(request_body.get("multiple", True)))
                if chosen_paths:
                    with self.server.configuration_lock:
                        configuration = load_configuration()
                        configuration["lastTextDirectory"] = os.path.dirname(chosen_paths[0])
                        save_configuration(configuration)
                self.send_json({"paths": chosen_paths})

            elif request_path == "/api/read-text":
                self.send_json({"file": read_text_file(str(request_body.get("path", "")))})

            elif request_path == "/api/spell-check":
                paragraphs = [str(paragraph)[:20000] for paragraph in request_body.get("paragraphs", [])][:MAXIMUM_CHECKED_PARAGRAPHS]
                run_on_main_thread = self.server.run_on_main_thread or (lambda function: function())
                results = run_on_main_thread(lambda: check_spelling_and_grammar(paragraphs))
                self.send_json({"available": results is not None, "results": results or []})

            elif request_path == "/api/define":
                self.send_json(define_word(request_body.get("word")))

            elif request_path == "/api/synonyms":
                self.send_json(find_synonyms(request_body.get("word")))

            elif request_path == "/api/open-dictionary":
                term = str(request_body.get("word", "")).strip()[:MAXIMUM_LOOKUP_LENGTH]
                if term and sys.platform == "darwin":
                    subprocess.Popen(["open", "dict://" + urllib.parse.quote(term)])
                self.send_json({"ok": bool(term) and sys.platform == "darwin"})

            elif request_path == "/api/editing":
                if self.server.set_close_confirmation is not None:
                    self.server.set_close_confirmation(bool(request_body.get("active")))
                self.send_json({"ok": True})

            elif request_path == "/api/write-text":
                new_text = request_body.get("text")
                if not isinstance(new_text, str):
                    raise UserFacingError("Nothing to save.")
                self.send_json({"file": write_text_file(str(request_body.get("path", "")), request_body.get("expectedModifiedTime"), new_text)})

            elif request_path == "/api/check-texts":
                # Called when the window gets focus: which files went missing, came back, or changed.
                results = {}
                for text_request in request_body.get("files", []):
                    tab_identifier = str(text_request.get("tabId", ""))
                    try:
                        expanded_path = os.path.abspath(os.path.expanduser(str(text_request.get("path", ""))))
                        modified_time = check_text_file(expanded_path)
                        if modified_time != text_request.get("modifiedTime"):
                            results[tab_identifier] = {"file": read_text_file(expanded_path)}
                        else:
                            results[tab_identifier] = {"unchanged": True}
                    except InputMissingError as missing_error:
                        results[tab_identifier] = {"inputMissing": True, "path": str(missing_error), "reason": describe_missing_file(str(missing_error))}
                    except (UserFacingError, OSError) as reading_error:
                        results[tab_identifier] = {"error": str(reading_error)}
                self.send_json({"results": results})

            elif request_path == "/api/fullscreen":
                if self.server.toggle_native_fullscreen is None:
                    raise UserFacingError("Use the browser's own fullscreen.")
                self.server.toggle_native_fullscreen()
                self.send_json({"ok": True})

            elif request_path == "/api/reveal":
                reveal_in_finder(str(request_body.get("path", "")))
                self.send_json({"ok": True})

            elif request_path == "/api/heartbeat":
                self.send_json({"ok": True})

            elif request_path == "/api/focus":
                self.send_json({"ok": True})
                if self.server.bring_window_to_front:
                    self.server.bring_window_to_front()

            elif request_path == "/api/quit":
                self.send_json({"ok": True})
                threading.Thread(target=self.server.request_quit, daemon=True).start()

            else:
                self.send_error_json("Not found", 404)
        except InputMissingError as missing_error:
            self.send_error_json(f"File missing: {missing_error}", 410, inputMissing=True, path=str(missing_error),
                                 reason=describe_missing_file(str(missing_error)))
        except (UserFacingError, DialogUnavailableError, FileNotFoundError, ValueError) as user_facing_error:
            self.send_error_json(str(user_facing_error), 400)
        except OSError as operating_system_error:
            self.send_error_json(f"Something went wrong: {operating_system_error}", 500)


# --------------------------------------------------------------------------------------------
# Starting the app (single instance, native window or browser)
# --------------------------------------------------------------------------------------------

def create_server(port_number):
    candidate_ports = [port_number] if port_number else [PREFERRED_PORT_NUMBER, 0]
    last_error = None
    for candidate_port in candidate_ports:
        try:
            return VoiceServer(("127.0.0.1", candidate_port), VoiceRequestHandler)
        except OSError as binding_error:
            last_error = binding_error
    raise last_error


def run_application(use_native_window, open_browser, port_number):
    native_window_library = import_native_window_library() if use_native_window else None
    if use_native_window and native_window_library is None:
        print("pywebview is not available, so the window opens in your browser instead. "
              "Run the installer again (--install) to get the app's own window.")

    running_instance_information = read_running_instance_information()
    if running_instance_information:
        if ask_running_instance_to_come_forward(running_instance_information):
            return
        print(f"{APPLICATION_NAME} is already running at {running_instance_information['url']}")
        if open_browser or native_window_library is not None:
            webbrowser.open(running_instance_information["url"])
        return

    server = create_server(port_number)
    server_url = f"http://127.0.0.1:{server.server_address[1]}/"
    has_native_window = native_window_library is not None
    APPLICATION_SUPPORT_DIRECTORY.mkdir(parents=True, exist_ok=True)
    with open(RUNNING_INSTANCE_FILE_PATH, "w", encoding="utf-8") as running_instance_file:
        json.dump({"url": server_url, "token": server.session_token, "hasNativeWindow": has_native_window,
                   "processIdentifier": os.getpid()}, running_instance_file)
    os.chmod(RUNNING_INSTANCE_FILE_PATH, 0o600)

    try:
        if has_native_window:
            run_with_native_window(native_window_library, server, server_url)
        else:
            run_with_browser(server, server_url, open_browser)
    finally:
        server.server_close()
        remove_running_instance_file(server_url)
        print(f"{APPLICATION_NAME} stopped.")


def run_with_browser(server, server_url, open_browser):
    threading.Thread(target=stop_when_idle, args=(server,), daemon=True).start()
    print(f"{APPLICATION_NAME} is running at {server_url}  (press Control-C to stop)")
    if open_browser:
        threading.Timer(0.3, lambda: webbrowser.open(server_url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


def run_with_native_window(webview, server, server_url):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"{APPLICATION_NAME} is running in its own window (server at {server_url})")
    application_window = webview.create_window(
        APPLICATION_NAME, server_url, width=1300, height=880, min_size=(640, 420), text_select=True, background_color="#1c1c1e",
    )

    def bring_window_to_front():
        try:
            application_window.restore()
            application_window.show()
        except Exception:
            pass
        if sys.platform == "darwin":
            try:
                from AppKit import NSApplication
                from PyObjCTools import AppHelper
                AppHelper.callAfter(lambda: NSApplication.sharedApplication().activateIgnoringOtherApps_(True))
            except Exception:
                pass

    def request_quit():
        try:
            application_window.destroy()
        except Exception:
            server.shutdown()

    def set_close_confirmation(edit_is_open):
        """While an edit is open, closing the window (red button or Cmd+Q) asks first; otherwise it just closes."""
        try:
            application_window.confirm_close = edit_is_open
            localization = getattr(application_window, "localization", None)
            if isinstance(localization, dict):
                localization["global.quitConfirmation"] = ("You're editing a paragraph and the change isn't saved yet. "
                                                           "Close anyway? (Press Esc in the editor to save it.)")
                localization["global.quit"] = "Close without saving"
                localization["global.cancel"] = "Keep editing"
        except Exception:
            pass

    def run_on_main_thread(function):
        """macOS's spell checker belongs on the main thread (where the window lives): run it there and wait."""
        if sys.platform != "darwin" or threading.current_thread() is threading.main_thread():
            return function()
        outcome = {"value": None}
        finished = threading.Event()

        def run():
            try:
                outcome["value"] = function()
            except Exception as error:
                print(f"Spell check failed: {error}", flush=True)
            finally:
                finished.set()
        try:
            from PyObjCTools import AppHelper
            AppHelper.callAfter(run)
        except Exception:
            return function()
        finished.wait(30)
        return outcome["value"]

    server.run_on_main_thread = run_on_main_thread
    server.bring_window_to_front = bring_window_to_front
    server.request_quit = request_quit
    server.set_close_confirmation = set_close_confirmation
    server.toggle_native_fullscreen = application_window.toggle_fullscreen

    prepare_macos_application_appearance()
    turn_on_spelling_and_grammar_underlines()
    try:
        webview.start(private_mode=False)
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()


# --------------------------------------------------------------------------------------------
# Installing as a macOS application bundle
# --------------------------------------------------------------------------------------------

def draw_application_icon(output_path, icon_size=512):
    """Draws a page with text lines and a play triangle on a light rounded square."""

    def is_inside_rounded_rectangle(x, y, left, top, right, bottom, corner_radius):
        if x < left or x > right or y < top or y > bottom:
            return False
        nearest_x = min(max(x, left + corner_radius), right - corner_radius)
        nearest_y = min(max(y, top + corner_radius), bottom - corner_radius)
        return (x - nearest_x) ** 2 + (y - nearest_y) ** 2 <= corner_radius ** 2

    scale = icon_size / 1024.0
    body = (100 * scale, 100 * scale, 924 * scale, 924 * scale, 185 * scale)
    page = (250 * scale, 210 * scale, 700 * scale, 814 * scale, 30 * scale)
    lines = [(310 * scale, 300 * scale + index * 70 * scale, (640 if index % 3 != 2 else 520) * scale) for index in range(7)]
    triangle = ((600 * scale, 560 * scale), (600 * scale, 820 * scale), (830 * scale, 690 * scale))

    def is_inside_triangle(x, y):
        (x1, y1), (x2, y2), (x3, y3) = triangle
        denominator = (y2 - y3) * (x1 - x3) + (x3 - x2) * (y1 - y3)
        weight_a = ((y2 - y3) * (x - x3) + (x3 - x2) * (y - y3)) / denominator
        weight_b = ((y3 - y1) * (x - x3) + (x1 - x3) * (y - y3)) / denominator
        return weight_a >= 0 and weight_b >= 0 and weight_a + weight_b <= 1

    pixels = bytearray(icon_size * icon_size * 4)
    for y in range(icon_size):
        gradient_t = y / max(icon_size - 1, 1)
        background_color = (int(250 - 18 * gradient_t), int(250 - 16 * gradient_t), int(252 - 10 * gradient_t))
        for x in range(icon_size):
            pixel_x, pixel_y = x + 0.5, y + 0.5
            if not is_inside_rounded_rectangle(pixel_x, pixel_y, *body):
                continue
            pixel_color = background_color
            if is_inside_rounded_rectangle(pixel_x, pixel_y, *page):
                pixel_color = (255, 255, 255)
                for line_left, line_top, line_right in lines:
                    if line_left <= pixel_x <= line_right and line_top <= pixel_y <= line_top + 26 * scale:
                        pixel_color = (120, 124, 136)
            if is_inside_triangle(pixel_x, pixel_y):
                pixel_color = (10, 132, 255)
            pixel_offset = (y * icon_size + x) * 4
            pixels[pixel_offset:pixel_offset + 4] = bytes((pixel_color[0], pixel_color[1], pixel_color[2], 255))
    write_png_file(output_path, icon_size, icon_size, pixels)


def set_up_python_environment():
    """Creates a private Python environment next to the settings with pywebview. Returns its Python, or None."""
    environment_python = PYTHON_ENVIRONMENT_DIRECTORY / "bin" / "python3"
    print("Setting up the app's own window (pywebview)…")
    try:
        if not environment_python.exists():
            if PYTHON_ENVIRONMENT_DIRECTORY.exists():
                shutil.rmtree(PYTHON_ENVIRONMENT_DIRECTORY)
            APPLICATION_SUPPORT_DIRECTORY.mkdir(parents=True, exist_ok=True)
            subprocess.run([sys.executable, "-m", "venv", str(PYTHON_ENVIRONMENT_DIRECTORY)], check=True)
        subprocess.run([str(environment_python), "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "--upgrade", "pip"],
                       check=False)
        subprocess.run([str(environment_python), "-m", "pip", "install", "--disable-pip-version-check", "--upgrade", "pywebview"],
                       check=True)
        subprocess.run([str(environment_python), "-c", "import webview"], check=True, capture_output=True)
        return str(environment_python)
    except (subprocess.CalledProcessError, OSError) as environment_error:
        print(f"Could not finish setting up the private environment: {environment_error}")
        return None


def install_application_bundle(install_directory, open_after_install):
    install_directory = Path(os.path.expanduser(install_directory))
    install_directory.mkdir(parents=True, exist_ok=True)
    bundle_path = install_directory / f"{APPLICATION_NAME}.app"
    contents_directory = bundle_path / "Contents"
    executables_directory = contents_directory / "MacOS"
    resources_directory = contents_directory / "Resources"

    if bundle_path.exists():
        shutil.rmtree(bundle_path)
    executables_directory.mkdir(parents=True)
    resources_directory.mkdir(parents=True)
    shutil.copy2(Path(__file__).resolve(), resources_directory / "voice_of_amaredon.py")

    environment_python_executable = set_up_python_environment()
    fallback_python_executable = sys.executable or "/usr/bin/python3"
    launcher_script = "\n".join([
        "#!/bin/bash",
        "# Starts Voice of Amaredon. With pywebview available it runs in its own window;",
        "# otherwise it runs in the background and opens in the default browser.",
        'RESOURCES_DIRECTORY="$(cd "$(dirname "$0")/../Resources" && pwd)"',
        f'ENVIRONMENT_PYTHON={shlex.quote(environment_python_executable or "")}',
        f'FALLBACK_PYTHON={shlex.quote(fallback_python_executable)}',
        f'LOG_FILE={shlex.quote(str(LOG_FILE_PATH))}',
        'mkdir -p "$(dirname "$LOG_FILE")"',
        "# On Apple Silicon, always start Python natively (never in Intel mode / Rosetta).",
        'RUN_NATIVELY=""',
        'if [ "$(/usr/sbin/sysctl -n hw.optional.arm64 2>/dev/null)" = "1" ]; then RUN_NATIVELY="/usr/bin/arch -arm64"; fi',
        'if [ -n "$ENVIRONMENT_PYTHON" ] && [ -x "$ENVIRONMENT_PYTHON" ] && $RUN_NATIVELY "$ENVIRONMENT_PYTHON" -c "import webview" >/dev/null 2>&1; then',
        '  exec $RUN_NATIVELY "$ENVIRONMENT_PYTHON" "$RESOURCES_DIRECTORY/voice_of_amaredon.py" >> "$LOG_FILE" 2>&1',
        "fi",
        'if [ ! -x "$FALLBACK_PYTHON" ]; then FALLBACK_PYTHON="/usr/bin/python3"; fi',
        'nohup $RUN_NATIVELY "$FALLBACK_PYTHON" "$RESOURCES_DIRECTORY/voice_of_amaredon.py" --browser >> "$LOG_FILE" 2>&1 &',
        "exit 0",
        "",
    ])
    launcher_path = executables_directory / "VoiceOfAmaredon"
    launcher_path.write_text(launcher_script, encoding="utf-8")
    launcher_path.chmod(0o755)

    information_property_list = {
        "CFBundleName": APPLICATION_NAME,
        "CFBundleDisplayName": APPLICATION_NAME,
        "CFBundleIdentifier": APPLICATION_BUNDLE_IDENTIFIER,
        "CFBundleVersion": APPLICATION_VERSION,
        "CFBundleShortVersionString": APPLICATION_VERSION,
        "CFBundlePackageType": "APPL",
        "CFBundleExecutable": "VoiceOfAmaredon",
        "LSMinimumSystemVersion": "10.15",
        "NSHighResolutionCapable": True,
        "LSRequiresNativeExecution": True,
        "LSArchitecturePriority": ["arm64", "x86_64"],
    }
    try:
        if create_icns_file(str(resources_directory)):
            information_property_list["CFBundleIconFile"] = "AppIcon"
    except (subprocess.CalledProcessError, OSError) as icon_error:
        print(f"(Skipped the app icon: {icon_error})")
    with open(contents_directory / "Info.plist", "wb") as property_list_file:
        plistlib.dump(information_property_list, property_list_file)
    if shutil.which("codesign"):
        subprocess.run(["codesign", "--force", "--deep", "--sign", "-", str(bundle_path)], capture_output=True)

    print()
    print(f"Installed: {bundle_path}")
    print("It opens in its own window." if environment_python_executable
          else "The private environment could not be set up, so the app opens in your browser instead.")
    print("You can open it from Spotlight, Launchpad or Finder, and drag it to the Dock.")
    if read_running_instance_information():
        print("Note: an older version is still running. Click Quit in its window, then reopen the app.")
    if open_after_install and sys.platform == "darwin":
        subprocess.run(["open", str(bundle_path)], check=False)


# --------------------------------------------------------------------------------------------
# The window (HTML, CSS and JavaScript)
# --------------------------------------------------------------------------------------------

PAGE_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Voice of Amaredon</title>
<style>
:root {
  color-scheme: light dark;
  --background: #f5f5f7;
  --panel: #ffffff;
  --panel-border: #e2e2e7;
  --text: #1d1d1f;
  --muted: #6e6e73;
  --accent: #0a84ff;
  --danger: #d70015;
  --warning: #b25000;
  --input-background: #ffffff;
  --input-border: #c7c7cc;
  --chip-background: #eef0f4;
  --row-hover: #f2f4f8;
  --error-background: #fff0f0;
  --accent-text: #ffffff;
  --frame-background: #000000;
  --track-background: #dcdce2;
}
@media (prefers-color-scheme: dark) {
  :root {
    --background: #1c1c1e;
    --panel: #2c2c2e;
    --panel-border: #3a3a3c;
    --text: #f5f5f7;
    --muted: #a1a1a6;
    --danger: #ff453a;
    --warning: #ffb340;
    --input-background: #1c1c1e;
    --input-border: #4a4a4e;
    --chip-background: #3a3a3c;
    --row-hover: #38383b;
    --error-background: #3a2222;
    --track-background: #48484c;
  }
}
/* Witness theme: deep teal background, warm tan text, green accents. */
html[data-theme="witness"] {
  color-scheme: dark;
  --background: #041c21;
  --panel: #062329;
  --panel-border: #0f3b41;
  --text: #d1b897;
  --muted: #7f9b8f;
  --accent: #44b340;
  --accent-text: #041c21;
  --danger: #ff6e5c;
  --warning: #e0c060;
  --input-background: #031a1e;
  --input-border: #18505a;
  --chip-background: #0b3335;
  --row-hover: #0b3335;
  --error-background: #3a1c18;
  --frame-background: #01100f;
  --track-background: #0f3b41;
}
/* Covenant theme: Blender-style slate-blue greys, soft light text, Blender blue highlights, tight corners. */
html[data-theme="covenant"] {
  color-scheme: dark;
  --background: #1a1c23;
  --panel: #262932;
  --panel-border: #333744;
  --text: #dcdde1;
  --muted: #959aa6;
  --accent: #4772b3;
  --accent-text: #ffffff;
  --danger: #e5625c;
  --warning: #f5a142;
  --input-background: #1d1f26;
  --input-border: #3b404d;
  --chip-background: #353946;
  --row-hover: #30343f;
  --error-background: #3a2427;
  --frame-background: #111217;
  --track-background: #3b404d;
}
html[data-theme="covenant"] .panel,
html[data-theme="covenant"] .preview-card,
html[data-theme="covenant"] .output-path-box { border-radius: 6px; }
html[data-theme="covenant"] button,
html[data-theme="covenant"] input[type="text"],
html[data-theme="covenant"] select,
html[data-theme="covenant"] .frame-box { border-radius: 4px; }
* { box-sizing: border-box; }
body {
  margin: 0;
  font: 13px/1.45 -apple-system, BlinkMacSystemFont, "Helvetica Neue", Helvetica, sans-serif;
  background: var(--background);
  color: var(--text);
}
header {
  position: sticky; top: 0; z-index: 20;
  display: grid; grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr); align-items: center; gap: 16px;
  padding: 10px 20px;
  background: color-mix(in srgb, var(--panel) 92%, transparent);
  backdrop-filter: blur(12px);
  -webkit-backdrop-filter: blur(12px);
  border-bottom: 1px solid var(--panel-border);
}
header h1 { font-size: 16px; font-weight: 650; margin: 0; white-space: nowrap; }
.header-left, .header-center, .header-right { display: flex; align-items: center; gap: 10px; min-width: 0; }
.header-right { justify-content: flex-end; }
#tools-text { color: var(--muted); font-size: 12px; white-space: nowrap; }
#status-text { color: var(--muted); font-size: 12px; flex: 1; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
#status-text.error { color: var(--danger); }
.panel {
  background: var(--panel);
  border: 1px solid var(--panel-border);
  border-radius: 12px;
  padding: 16px;
  margin-bottom: 20px;
}
.panel-title-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 10px; }
.panel h2 { font-size: 11px; font-weight: 650; letter-spacing: 0.06em; text-transform: uppercase; color: var(--muted); margin: 0; }
.help { color: var(--muted); font-size: 12px; margin: 0 0 10px; }
input[type="text"], select {
  font: inherit; color: var(--text);
  background: var(--input-background);
  border: 1px solid var(--input-border);
  border-radius: 6px;
  padding: 5px 8px;
  min-width: 0;
}
/* Draw dropdowns ourselves: WebKit (the app's window) otherwise uses the shaded macOS button look.
   The chevron is two small triangles in the theme's muted color. */
select {
  -webkit-appearance: none;
  appearance: none;
  padding-right: 26px;
  background-color: var(--input-background);
  background-image:
    linear-gradient(45deg, transparent 50%, var(--muted) 50%),
    linear-gradient(135deg, var(--muted) 50%, transparent 50%);
  background-position: calc(100% - 14px) 52%, calc(100% - 9px) 52%;
  background-size: 5px 5px, 5px 5px;
  background-repeat: no-repeat;
  cursor: pointer;
}
select:hover { border-color: var(--muted); }
input[type="text"]:focus, select:focus { outline: 2px solid color-mix(in srgb, var(--accent) 60%, transparent); outline-offset: 0; border-color: var(--accent); }
.monospace { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; }
button {
  font: inherit; color: var(--text);
  background: var(--chip-background);
  border: 1px solid transparent;
  border-radius: 6px;
  padding: 5px 10px;
  cursor: pointer;
  white-space: nowrap;
}
button:hover { filter: brightness(0.96); }
@media (prefers-color-scheme: dark) { button:hover { filter: brightness(1.15); } }
button.primary { background: var(--accent); color: var(--accent-text); }
button.danger-text { background: transparent; color: var(--danger); }
button.small { padding: 3px 8px; font-size: 12px; }
button:disabled { opacity: 0.35; cursor: default; filter: none; }
.field { display: flex; flex-direction: column; gap: 4px; margin-bottom: 10px; }
.field > label, .field-label { font-size: 12px; color: var(--muted); }
.field-row { display: flex; gap: 6px; align-items: center; }
.field-row > input { flex: 1; }
.field-pair { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
.field-pair select, .field > select { width: 100%; }
.video-name { font-weight: 650; font-size: 14px; word-break: break-word; margin: 10px 0 2px; }
.video-facts { color: var(--muted); font-size: 12px; }
.error-box { background: var(--error-background); color: var(--danger); border-radius: 8px; padding: 8px 12px; margin-top: 10px; font-size: 12px; }
.error-box code { color: inherit; }
.output-path-box {
  border: 1px solid var(--panel-border);
  background: var(--input-background);
  border-radius: 8px;
  padding: 8px 10px;
  word-break: break-all;
  user-select: text; -webkit-user-select: text;
}
.output-path-box .output-folder { color: var(--muted); }
.output-path-box .output-file { font-weight: 650; }
.output-facts { color: var(--muted); font-size: 12px; margin-top: 8px; }
.notes { list-style: none; padding: 0; margin: 8px 0 0; display: flex; flex-direction: column; gap: 4px; font-size: 12px; }
.notes li { padding-left: 16px; position: relative; color: var(--muted); }
.notes li::before { content: "•"; position: absolute; left: 4px; }
.notes li.warning { color: var(--warning); }
.notes li.error { color: var(--danger); }
#export-button { width: 100%; padding: 9px 12px; font-size: 14px; font-weight: 600; }
.progress-track { height: 8px; border-radius: 999px; background: var(--track-background); overflow: hidden; margin-top: 12px; }
.progress-fill { height: 100%; width: 0; background: var(--accent); transition: width 0.25s; }
.export-status-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-top: 8px; font-size: 12px; color: var(--muted); }
.export-status-row.done { color: var(--text); }
.export-status-row.failed { color: var(--danger); }
.export-actions { display: flex; gap: 8px; margin-top: 8px; flex-wrap: wrap; }
.hidden { display: none !important; }

/* Main area: start and end previews with the timeline below. */
.clip-panel { display: flex; flex-direction: column; }
.clip-title-row { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; margin-bottom: 12px; }
.clip-title { font-size: 16px; font-weight: 650; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.clip-length { color: var(--muted); font-variant-numeric: tabular-nums; white-space: nowrap; }
.previews { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
@media (max-width: 1100px) { .previews { grid-template-columns: 1fr; } }
.preview-card { border: 1px solid var(--panel-border); border-radius: 10px; padding: 10px; display: flex; flex-direction: column; gap: 8px; min-height: 0; }
.preview-heading { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; }
.preview-heading strong { font-size: 14px; }
.preview-heading span { color: var(--muted); font-size: 11px; }
.frame-box {
  position: relative;
  background: var(--frame-background);
  border-radius: 6px;
  overflow: hidden;
  aspect-ratio: var(--video-aspect, 16 / 9);
  max-height: 46vh;
  width: 100%;
}
.frame-box img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: contain; display: block; }
.frame-box .frame-message { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; color: #8e8e93; font-size: 12px; }
.frame-box.loading::after {
  content: ""; position: absolute; top: 8px; right: 8px; width: 12px; height: 12px; border-radius: 50%;
  border: 2px solid rgba(255,255,255,0.35); border-top-color: #ffffff; animation: spin 0.7s linear infinite;
}
@keyframes spin { to { transform: rotate(360deg); } }
.time-row { display: flex; gap: 6px; align-items: center; flex-wrap: wrap; }
.time-row input { width: 120px; font-variant-numeric: tabular-nums; text-align: center; font-size: 14px; }
.step-buttons { display: flex; gap: 4px; }
.step-buttons button { padding: 4px 8px; font-size: 12px; font-variant-numeric: tabular-nums; }
.timeline { margin-top: 18px; user-select: none; -webkit-user-select: none; }
.timeline-track {
  position: relative; height: 34px; border-radius: 8px; background: var(--track-background);
  cursor: pointer; touch-action: none;
}
.timeline-range { position: absolute; top: 0; bottom: 0; background: color-mix(in srgb, var(--accent) 45%, transparent); border-left: 2px solid var(--accent); border-right: 2px solid var(--accent); }
.timeline-handle {
  position: absolute; top: -4px; bottom: -4px; width: 12px; margin-left: -6px;
  border-radius: 4px; background: var(--accent); box-shadow: 0 1px 4px rgba(0,0,0,0.35); cursor: ew-resize;
}
.timeline-handle::after { content: ""; position: absolute; left: 5px; top: 10px; bottom: 10px; width: 2px; background: var(--accent-text); opacity: 0.8; border-radius: 1px; }
.timeline-labels { display: flex; justify-content: space-between; color: var(--muted); font-size: 11px; margin-top: 6px; font-variant-numeric: tabular-nums; }
.empty-state { text-align: center; padding: 60px 16px; color: var(--muted); }
.empty-state p { margin: 0 0 14px; }
.theme-picker { display: inline-flex; align-items: center; gap: 6px; color: var(--muted); font-size: 12px; }
.theme-picker select { padding: 4px 26px 4px 8px; }
#disconnected-banner {
  display: none; position: fixed; bottom: 16px; left: 50%; transform: translateX(-50%);
  background: var(--danger); color: white; padding: 10px 16px; border-radius: 10px; z-index: 50;
  box-shadow: 0 6px 20px rgba(0,0,0,0.2);
}
/* Tabs: one per video. */
.workspace { padding: 20px; }
.clip-tabs {
  display: flex; align-items: flex-end; gap: 4px;
  overflow-x: auto; margin-bottom: -1px; position: relative; z-index: 1; scrollbar-width: thin;
}
.clip-tab {
  display: inline-flex; align-items: center; gap: 8px;
  background: transparent; border: 1px solid transparent; border-bottom: none;
  border-radius: 10px 10px 0 0; padding: 7px 8px 7px 14px; color: var(--muted); flex: none; max-width: 280px;
}
.clip-tab:hover { color: var(--text); background: color-mix(in srgb, var(--panel) 55%, transparent); filter: none; }
.clip-tab.selected { background: var(--panel); border-color: var(--panel-border); color: var(--text); font-weight: 600; }
.clip-tab .tab-label { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.clip-tab .tab-badge {
  font-size: 11px; font-variant-numeric: tabular-nums; background: var(--chip-background);
  border-radius: 999px; padding: 1px 7px; font-weight: 500; color: var(--muted); flex: none;
}
.clip-tab .tab-badge.problem { color: var(--danger); font-weight: 700; }
.clip-tab .tab-badge.done { color: var(--accent); }
.clip-tab .tab-close {
  flex: none; width: 18px; height: 18px; border-radius: 4px; display: inline-flex; align-items: center; justify-content: center;
  color: var(--muted); font-size: 14px; line-height: 1; font-weight: 400;
}
.clip-tab .tab-close:hover { background: var(--chip-background); color: var(--danger); }
.clip-tab.add-tab { color: var(--accent); padding: 7px 14px; font-size: 15px; }
.tab-card { border-top-left-radius: 0; margin-bottom: 0; padding: 0; }
.tab-body { display: grid; grid-template-columns: var(--settings-width, 380px) 16px minmax(0, 1fr); }
@media (max-width: 1100px) {
  .tab-body { grid-template-columns: minmax(0, 1fr); }
  .column-resizer { display: none; }
}
.settings-column { padding: 16px; min-width: 0; }
.preview-column { padding: 16px 16px 16px 0; min-width: 0; display: flex; flex-direction: column; }
@media (max-width: 1100px) { .preview-column { padding: 0 16px 16px; } }
.settings-section { padding-bottom: 14px; margin-bottom: 14px; border-bottom: 1px solid var(--panel-border); }
.settings-section:last-child { border-bottom: none; margin-bottom: 0; padding-bottom: 0; }
.section-title-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 8px; }
.section-title { font-size: 11px; font-weight: 650; letter-spacing: 0.06em; text-transform: uppercase; color: var(--muted); }
.input-path-text { word-break: break-all; color: var(--muted); user-select: text; -webkit-user-select: text; }
.column-resizer { position: relative; cursor: col-resize; touch-action: none; }
.column-resizer::after {
  content: ""; position: absolute; top: 16px; bottom: 16px; left: 6px; width: 4px; border-radius: 2px;
  background: var(--panel-border); transition: background 0.15s;
}
.column-resizer:hover::after, body.resizing-column .column-resizer::after { background: var(--accent); }
body.resizing-column { cursor: col-resize; user-select: none; -webkit-user-select: none; }
.missing-box {
  flex: 1; display: flex; flex-direction: column; align-items: center; justify-content: center; text-align: center;
  gap: 10px; padding: 40px 20px; border: 1px dashed color-mix(in srgb, var(--danger) 55%, transparent); border-radius: 10px;
  background: color-mix(in srgb, var(--error-background) 60%, transparent);
}
.missing-box h3 { margin: 0; color: var(--danger); font-size: 16px; }
.missing-box p { margin: 0; color: var(--muted); max-width: 560px; }
.missing-box .missing-path { color: var(--text); word-break: break-all; }
.missing-box .button-row { display: flex; gap: 8px; margin-top: 6px; }
.inline-warning { background: var(--error-background); color: var(--danger); border-radius: 8px; padding: 6px 10px; font-size: 12px; margin-top: 8px; }
.loading-box { flex: 1; display: flex; align-items: center; justify-content: center; color: var(--muted); min-height: 200px; }
html[data-theme="covenant"] .clip-tab { border-radius: 6px 6px 0 0; }
html[data-theme="covenant"] .tab-card { border-top-left-radius: 0; }
html[data-theme="covenant"] .clip-tab.selected { box-shadow: inset 0 2px 0 var(--accent); }
.checkbox-label { display: inline-flex; align-items: center; gap: 6px; color: var(--muted); cursor: pointer; user-select: none; -webkit-user-select: none; }
/* Five low-contrast dark themes, after popular code-editor color schemes. */
html[data-theme="gruvbox"] {
  color-scheme: dark;
  --background: #32302f; --panel: #3c3836; --panel-border: #504945;
  --text: #ebdbb2; --muted: #a89984; --accent: #d79921; --accent-text: #282828;
  --danger: #fb4934; --warning: #fabd2f;
  --input-background: #282828; --input-border: #665c54; --chip-background: #504945; --row-hover: #45403d;
  --error-background: #4a2e2a; --frame-background: #1d2021; --track-background: #504945;
}
html[data-theme="everforest"] {
  color-scheme: dark;
  --background: #272e33; --panel: #2d353b; --panel-border: #3d484d;
  --text: #d3c6aa; --muted: #859289; --accent: #a7c080; --accent-text: #2d353b;
  --danger: #e67e80; --warning: #dbbc7f;
  --input-background: #272e33; --input-border: #475258; --chip-background: #3d484d; --row-hover: #343f44;
  --error-background: #4c3743; --frame-background: #1e2326; --track-background: #3d484d;
}
html[data-theme="nord"] {
  color-scheme: dark;
  --background: #2e3440; --panel: #3b4252; --panel-border: #434c5e;
  --text: #d8dee9; --muted: #9aa5b8; --accent: #88c0d0; --accent-text: #2e3440;
  --danger: #bf616a; --warning: #ebcb8b;
  --input-background: #2e3440; --input-border: #4c566a; --chip-background: #434c5e; --row-hover: #434c5e;
  --error-background: #4a3a44; --frame-background: #242933; --track-background: #4c566a;
}
html[data-theme="solarized"] {
  color-scheme: dark;
  --background: #002b36; --panel: #073642; --panel-border: #114250;
  --text: #93a1a1; --muted: #6c8188; --accent: #268bd2; --accent-text: #fdf6e3;
  --danger: #dc322f; --warning: #b58900;
  --input-background: #002b36; --input-border: #1d4f5c; --chip-background: #0f3f4c; --row-hover: #0b3d49;
  --error-background: #3b2a2a; --frame-background: #00212b; --track-background: #1d4f5c;
}
html[data-theme="rosepine"] {
  color-scheme: dark;
  --background: #232136; --panel: #2a273f; --panel-border: #393552;
  --text: #e0def4; --muted: #908caa; --accent: #c4a7e7; --accent-text: #232136;
  --danger: #eb6f92; --warning: #f6c177;
  --input-background: #232136; --input-border: #44415a; --chip-background: #393552; --row-hover: #312e48;
  --error-background: #3e2a3e; --frame-background: #1b1928; --track-background: #44415a;
}
.paragraph-part + .paragraph-part { margin-top: 0.6em; }
.chapter-list .chapter-title { -webkit-line-clamp: 2; font-weight: 600; }
.auto-scroll-row { display: flex; align-items: center; gap: 14px; }
.auto-scroll-row .reading-progress-track { flex: 1; }
.auto-scroll-controls { display: flex; align-items: center; gap: 8px; flex: none; margin: 0; }
.auto-scroll-controls input[type=range] { width: 120px; margin: 0; }
.auto-scroll-value { font-size: 11px; color: var(--muted); font-variant-numeric: tabular-nums; min-width: 72px; }
#auto-scroll-button { min-width: 118px; }
#auto-scroll-button.running { background: color-mix(in srgb, var(--accent) 22%, transparent); box-shadow: inset 0 0 0 1px var(--accent); color: var(--text); }
.chapter-step { margin: 12px 0 0; }
.chapter-step-back { margin: 0 0 18px; }
.continuous-end .chapter-step { margin-top: 10px; }
.chapter-length { font-size: 12px; color: var(--muted); white-space: nowrap; padding-top: 2px; }
/* Spell Check: wavy underlines like macOS (red spelling, green grammar) */
.spell-issue { text-decoration-line: underline; text-decoration-style: wavy; text-decoration-thickness: 1.5px; text-underline-offset: 0.2em; text-decoration-skip-ink: none; cursor: pointer; }
.spell-issue.spelling { text-decoration-color: #e5534b; }
.spell-issue.grammar { text-decoration-color: #3fae5a; }
.study-issue-kind { font-size: 11px; font-weight: 650; text-transform: uppercase; letter-spacing: 0.05em; }
.study-issue-kind.spelling { color: #e5534b; }
.study-issue-kind.grammar { color: #3fae5a; }
.suggestion-list { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 4px; }
.suggestion { font-weight: 600; }
/* Chunked, centered: the paragraph in the middle of the window; equal space above and below, the preview below it. */
.reading-scroll.centered-scroll { display: flex; flex-direction: column; padding-top: 30px; padding-bottom: 30px; }
.reading-column.centered-column { flex: 1 0 auto; width: 100%; display: grid; grid-template-rows: 1fr auto 1fr; }
.centered-below > .next-paragraph, .centered-below > .reading-end-note { margin-top: calc(var(--reading-size) * 1.2); }
/* Study panel */
.reading-scroll { position: relative; }
body.is-reading .content-column.with-study { display: flex; flex-direction: row; }
body.is-reading .content-column.with-study .reading-view { flex: 1; min-width: 0; }
.study-panel {
  flex: none; width: min(380px, 40%); border-left: 1px solid var(--panel-border); background: var(--panel);
  display: flex; flex-direction: column; min-height: 0; font-family: var(--ui-font);
}
.study-header { display: flex; justify-content: space-between; align-items: center; padding: 12px 16px 8px; }
.study-close { width: 26px; height: 26px; padding: 0; border-radius: 6px; background: transparent; color: var(--muted); font-size: 16px; line-height: 1; }
.study-close:hover { background: var(--row-hover); color: var(--text); }
.study-body { flex: 1; min-height: 0; overflow-y: auto; padding: 0 16px 16px; font-size: 13px; line-height: 1.55; }
.study-body.with-synonyms { display: flex; flex-direction: column; overflow: hidden; }
.study-definition { flex: 0 1 auto; min-height: 60px; overflow-y: auto; margin-right: -8px; padding-right: 8px; }
.study-synonyms { flex: none; max-height: 40%; overflow-y: auto; margin-top: 12px; padding-top: 10px; border-top: 1px solid var(--panel-border); }
.study-synonyms .section-title { display: block; margin-bottom: 6px; }
.synonym-group { margin-bottom: 8px; }
.synonym-group .definition-part { display: block; margin-bottom: 4px; }
.synonym-list { display: flex; flex-wrap: wrap; gap: 4px; }
.synonym { padding: 2px 8px; border-radius: 999px; background: var(--row-hover); color: var(--text); font-size: 12px; line-height: 1.5; border: none; cursor: pointer; }
.synonym:hover { background: color-mix(in srgb, var(--accent) 22%, transparent); }
.study-synonyms .study-source { margin-top: 6px; padding-top: 0; border-top: none; }
.study-word { font-size: 22px; font-weight: 650; margin: 2px 0 8px; word-break: break-word; }
.definition-headword { font-weight: 650; }
.definition-pronunciation { color: var(--muted); }
.definition-number { display: inline-block; min-width: 1.4em; font-weight: 650; color: var(--accent); }
.definition-text strong { font-size: 11px; letter-spacing: 0.05em; color: var(--muted); }
.definition-sense { margin-top: 10px; }
.definition-part { font-style: italic; color: var(--muted); }
.definition-sense ol { margin: 4px 0 0; padding-left: 20px; }
.definition-sense li { margin-bottom: 6px; }
.definition-example { color: var(--muted); font-style: italic; margin-top: 2px; }
.study-source { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-top: 14px; padding-top: 10px; border-top: 1px solid var(--panel-border); font-size: 11px; color: var(--muted); }
.study-highlight {
  position: absolute; pointer-events: none; border-radius: 4px;
  background: color-mix(in srgb, var(--accent) 22%, transparent); box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--accent) 55%, transparent);
}
/* Continuous mode */
.continuous-scroll { position: relative; scroll-behavior: auto; }
.continuous-column { position: static; }
.continuous-column.auto-scrolling { will-change: transform; }
.continuous-paragraph {
  font-family: var(--reader-font); font-size: var(--reading-size); line-height: 1.5; word-wrap: break-word;
  opacity: var(--reading-brightness); margin: 0 0 0.9em;
}
.continuous-end { padding-bottom: 40vh; }
.paragraph-editor.whole-file-editor { font-size: var(--reading-size); }
/* Home screen */
.home-panel { padding: 20px 24px; }
.home-header { display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; margin-bottom: 14px; }
.home-header h2 { margin: 0; font-size: 18px; text-transform: none; letter-spacing: normal; color: var(--text); }
.project-name-row .tab-badge {
  font-size: 11px; background: var(--chip-background); border-radius: 999px; padding: 1px 7px; font-weight: 500; color: var(--muted); flex: none;
}
.project-name-row .tab-badge.problem { color: var(--danger); background: var(--error-background); font-weight: 700; }
.project-scroll { overflow-y: auto; }
.project-list { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 6px; }
.project-row {
  display: flex; align-items: center; gap: 12px; padding: 10px 12px; border-radius: 8px; cursor: pointer;
  border: 1px solid var(--panel-border); background: var(--panel);
}
.project-row:hover { background: var(--row-hover); border-color: color-mix(in srgb, var(--accent) 50%, var(--panel-border)); }
.project-main { flex: 1; min-width: 0; }
.project-name-row { display: flex; align-items: center; gap: 8px; }
.project-name { font-weight: 600; font-size: 14px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.project-path { font-size: 11px; color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; margin-top: 2px; }
.project-details { font-size: 12px; color: var(--muted); margin-top: 3px; }
.project-delete { flex: none; width: 28px; height: 28px; padding: 0; border-radius: 6px; font-size: 16px; line-height: 1; background: transparent; color: var(--muted); }
.project-delete:hover { background: var(--error-background); color: var(--danger); }
.project-name-field input { width: 100%; box-sizing: border-box; }
.home-tab .tab-label { font-weight: 600; }
@media (min-width: 1101px) {
  .home-panel { flex: 1; min-height: 0; display: flex; flex-direction: column; }
  .project-scroll { flex: 1; min-height: 0; }
}
/* "Are you sure?" */
.dialog-overlay { position: fixed; inset: 0; z-index: 100; background: rgba(0, 0, 0, 0.45); display: flex; align-items: center; justify-content: center; }
.dialog-box {
  width: min(440px, 90vw); background: var(--panel); color: var(--text); border: 1px solid var(--panel-border);
  border-radius: 12px; padding: 18px 20px; box-shadow: 0 12px 40px rgba(0, 0, 0, 0.35);
}
.dialog-box h3 { margin: 0 0 8px; font-size: 15px; }
.dialog-box p { margin: 0 0 16px; color: var(--muted); font-size: 13px; line-height: 1.5; }
.dialog-buttons { display: flex; justify-content: flex-end; gap: 8px; }
button.danger { background: var(--danger); color: #fff; border-color: transparent; }
button.danger:hover { filter: brightness(1.08); }
.edit-banner { font-size: 13px; color: var(--muted); margin-bottom: 10px; }
.edit-banner strong { color: var(--accent); }
.paragraph-editor {
  display: block; width: 100%; box-sizing: border-box; resize: none; overflow: hidden;
  font: inherit; font-family: var(--reader-font); font-size: calc(var(--reading-size) * 0.8); line-height: 1.5;
  /* Only the text dims with the brightness slider; the box, its border and the cursor stay fully visible. */
  color: color-mix(in srgb, var(--text) var(--reading-brightness-percent), transparent); caret-color: var(--text);
  background: var(--input-background); border: 1px solid var(--accent); border-radius: 8px; padding: 12px 14px;
  outline: none; box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent) 25%, transparent);
}
:root { --easy: #3fae5a; --normal: #d39a1f; --hard: #e5534b; }
.paragraph-list .paragraph-item { grid-template-columns: 44px minmax(0, 1fr) auto; }
.paragraph-difficulty { padding-top: 1px; }
.difficulty-badge { display: inline-block; font-size: 11px; font-weight: 600; padding: 1px 7px; border-radius: 999px; border: 1px solid currentColor; white-space: nowrap; }
.difficulty-1 { color: var(--easy); }
.difficulty-2 { color: var(--normal); }
.difficulty-3 { color: var(--hard); }
.difficulty-row { display: flex; align-items: center; gap: 8px; margin-bottom: 10px; flex-wrap: wrap; }
.difficulty-label { font-size: 12px; color: var(--muted); margin-right: 2px; }
.difficulty-unset { font-size: 12px; color: var(--muted); }
.difficulty-chip {
  font: inherit; font-size: 12px; padding: 3px 10px; border-radius: 999px; cursor: pointer;
  background: transparent; border: 1px solid color-mix(in srgb, currentColor 45%, transparent); opacity: 0.75;
  transition: transform 0.12s, opacity 0.12s;
}
.difficulty-chip kbd { font: inherit; font-size: 10px; opacity: 0.8; }
.difficulty-chip:hover { opacity: 1; }
.difficulty-chip.active { opacity: 1; background: currentColor; }
.difficulty-chip.active, .difficulty-chip.active kbd { color: var(--panel); }
.difficulty-chip.active.difficulty-1 { background: var(--easy); }
.difficulty-chip.active.difficulty-2 { background: var(--normal); }
.difficulty-chip.active.difficulty-3 { background: var(--hard); }
.difficulty-chip.just-rated { transform: scale(1.12); }
.slider-label-row { display: flex; justify-content: space-between; align-items: baseline; }
.slider-value { font-size: 12px; color: var(--text); font-variant-numeric: tabular-nums; }
/* Flat sliders: a thin track, the filled part in the accent color, a plain round knob (no native shading). */
.slider-disabled { opacity: 0.5; }
.slider-disabled input[type=range] { cursor: not-allowed; }
.slider-field input[type=range] {
  -webkit-appearance: none; appearance: none; width: 100%; height: 18px; margin: 2px 0 0; padding: 0;
  background: transparent; cursor: pointer; --fill: 50%;
}
.slider-field input[type=range]:focus { outline: none; }
.slider-field input[type=range]::-webkit-slider-runnable-track {
  height: 4px; border-radius: 999px; border: none; box-shadow: none;
  background: linear-gradient(to right, var(--accent) 0 var(--fill), var(--track-background) var(--fill) 100%);
}
.slider-field input[type=range]::-webkit-slider-thumb {
  -webkit-appearance: none; appearance: none; width: 14px; height: 14px; margin-top: -5px;
  border-radius: 50%; border: none; box-shadow: none; background: var(--accent);
}
.slider-field input[type=range]:focus-visible::-webkit-slider-thumb { box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent) 35%, transparent); }
.slider-field input[type=range]::-moz-range-track { height: 4px; border-radius: 999px; border: none; background: var(--track-background); }
.slider-field input[type=range]::-moz-range-progress { height: 4px; border-radius: 999px; background: var(--accent); }
.slider-field input[type=range]::-moz-range-thumb { width: 14px; height: 14px; border-radius: 50%; border: none; background: var(--accent); }
.join-field input {
  width: 64px; font: inherit; color: var(--text); background: var(--input-background);
  border: 1px solid var(--input-border); border-radius: 6px; padding: 5px 8px;
}
html[data-theme="covenant"] .join-field input { border-radius: 4px; }
.join-field input:focus { outline: 2px solid color-mix(in srgb, var(--accent) 60%, transparent); outline-offset: 0; border-color: var(--accent); }
select:disabled, .join-field input:disabled { opacity: 0.5; cursor: not-allowed; }
:root { --reading-size: 30px; }
/* Fonts (header): the window's font, and the reading text's font (the window's font while synced). */
:root {
  --default-font: -apple-system, BlinkMacSystemFont, "Helvetica Neue", Helvetica, sans-serif;
  --ui-font: var(--default-font);
  --reader-font: var(--ui-font);
}
body { font-family: var(--ui-font); }
.current-paragraph, .next-paragraph, .paragraph-editor { font-family: var(--reader-font); }
.font-picker select { max-width: 170px; }
.font-sync { white-space: nowrap; }
/* Top bar: title on the left, the controls on the right at the width they need, Play centered in the space between.
   When the window is too narrow, the controls move to a second row instead of overlapping. */
header { grid-template-columns: minmax(0, max-content) minmax(max-content, 1fr) max-content; }
.header-center { justify-content: center; }
/* Controls hidden: only Play is in the middle, exactly centered in the window. */
body.ui-hidden header { grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr); }
.header-left { overflow: hidden; }
@media (max-width: 1180px) {
  header { display: flex; flex-wrap: wrap; row-gap: 8px; }
  .header-left { flex: 1 1 auto; }
  .header-right { margin-left: auto; flex-wrap: wrap; }
}
.font-sync[aria-pressed="true"] { background: color-mix(in srgb, var(--accent) 22%, transparent); color: var(--text); box-shadow: inset 0 0 0 1px var(--accent); }
/* Set from the tab's sliders: only the text of play mode uses these. */
:root { --reading-brightness: 1; --reading-brightness-percent: 100%; }

/* Paragraph list (outside play mode). */
.content-column { padding: 16px 16px 16px 0; min-width: 0; display: flex; flex-direction: column; }
@media (max-width: 1100px) { .content-column { padding: 0 16px 16px; } }
.paragraph-list { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 2px; }
.paragraph-item {
  display: grid; grid-template-columns: 44px minmax(0, 1fr); gap: 10px; padding: 8px 10px; border-radius: 8px; cursor: pointer;
  border: 1px solid transparent;
}
.paragraph-item:hover { background: var(--row-hover); }
.paragraph-item.current { border-color: var(--accent); background: color-mix(in srgb, var(--accent) 10%, transparent); }
.paragraph-item.done { opacity: 0.55; }
.paragraph-number { color: var(--muted); font-variant-numeric: tabular-nums; font-size: 12px; text-align: right; padding-top: 2px; }
.paragraph-text { display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; line-height: 1.5; }
.list-heading { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; margin-bottom: 8px; }
.list-heading h3 { margin: 0; font-size: 15px; }
.stats-grid { display: grid; grid-template-columns: auto 1fr; gap: 4px 14px; font-size: 12px; }
.stats-grid dt { color: var(--muted); }
.stats-grid dd { margin: 0; font-variant-numeric: tabular-nums; }
.button-row { display: flex; gap: 8px; flex-wrap: wrap; }
#play-button { min-width: 92px; }
.big-play { width: 100%; padding: 9px 12px; font-size: 14px; font-weight: 600; }

/* Play mode. */
.reading-view { flex: 1; min-height: 0; display: flex; flex-direction: column; }
.reading-scroll { flex: 1; min-height: 0; overflow-y: auto; padding: 36px 24px 24px; }
.reading-column { max-width: min(1100px, 92%); margin: 0 auto; }
.current-paragraph { font-size: var(--reading-size); line-height: 1.5; white-space: normal; word-wrap: break-word; opacity: var(--reading-brightness); }
.next-paragraph {
  margin-top: calc(var(--reading-size) * 1.2); padding-top: calc(var(--reading-size) * 0.6);
  border-top: 1px solid var(--panel-border);
  font-size: calc(var(--reading-size) * 0.8); line-height: 1.5; opacity: calc(0.45 * var(--reading-brightness));
  display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden;
}
.next-label { display: block; font-size: 11px; text-transform: uppercase; letter-spacing: 0.06em; color: var(--muted); margin-bottom: 6px; opacity: 1; }
.reading-end-note { margin-top: calc(var(--reading-size) * 1.2); color: var(--muted); font-size: 14px; }
.rendered-text h1, .rendered-text h2, .rendered-text h3, .rendered-text h4, .rendered-text h5, .rendered-text h6 { margin: 0; font-size: 1.15em; line-height: 1.3; }
.rendered-text h1 { font-size: 1.35em; }
.rendered-text h1, .rendered-text h2, .rendered-text h3, .rendered-text h4, .rendered-text h5, .rendered-text h6 { text-transform: none; letter-spacing: normal; color: inherit; }
.rendered-text code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.85em; background: var(--chip-background); padding: 0 0.25em; border-radius: 4px; }
.rendered-text blockquote { margin: 0; padding-left: 0.8em; border-left: 3px solid var(--panel-border); color: var(--muted); }
.progress-area { flex: none; padding: 12px 24px 16px; border-top: 1px solid var(--panel-border); }
.reading-progress-track { height: 8px; border-radius: 999px; background: var(--track-background); overflow: hidden; }
.reading-progress-fill { height: 100%; width: 0; background: var(--accent); transition: width 0.25s; }
.progress-facts { display: flex; justify-content: space-between; gap: 16px; flex-wrap: wrap; margin-top: 8px; font-size: 12px; color: var(--muted); font-variant-numeric: tabular-nums; }
.progress-facts strong { color: var(--text); font-weight: 600; }
.key-hints { font-size: 11px; color: var(--muted); }
.key-hints kbd, .shortcut-help kbd { font: inherit; font-size: 10px; border: 1px solid var(--input-border); border-radius: 4px; padding: 0 4px; background: var(--input-background); }
/* Left column: the settings scroll; the keys stay fixed at the bottom. */
.tab-body .settings-column { display: flex; flex-direction: column; padding: 0; overflow: hidden; }
.settings-scroll { flex: 1 1 auto; min-height: 0; overflow-y: auto; padding: 16px; }
.shortcut-help { flex: none; color: var(--muted); font-size: 12px; border-top: 1px solid var(--panel-border); padding: 12px 16px 14px; }
.shortcut-help .section-title-row { margin-bottom: 8px; }
.key-list { display: grid; grid-template-columns: auto 1fr; gap: 5px 12px; margin: 0; align-items: center; }
.key-list dt { display: flex; gap: 3px; }
.key-list dd { margin: 0; }
.shortcut-help kbd { font-size: 11px; min-width: 20px; text-align: center; padding: 1px 5px; }
.toast {
  position: fixed; left: 50%; top: 70px; transform: translateX(-50%); z-index: 60; max-width: 90vw;
  background: var(--panel); color: var(--text); border: 1px solid var(--panel-border); box-shadow: 0 8px 28px rgba(0,0,0,0.3);
  padding: 12px 16px; border-radius: 12px; font-size: 13px; transition: opacity 0.4s;
}
.toast strong { display: block; margin-bottom: 2px; }

/* Hidden controls (H) and fullscreen: only the top bar and the reading stay. */
body.ui-hidden .clip-tabs,
body.ui-hidden .settings-column,
body.ui-hidden .column-resizer,
body.ui-hidden .header-left #status-text,
body.ui-hidden .theme-picker,
body.ui-hidden .font-sync,
body.ui-hidden #quit-button { display: none !important; }
body.ui-hidden .workspace { padding: 0; }
body.ui-hidden .tab-card { border: none; border-radius: 0; background: transparent; }
body.ui-hidden .tab-body { grid-template-columns: minmax(0, 1fr) !important; }
body.ui-hidden .content-column { padding: 0 16px; }
body:not(.ui-hidden) #current-file-name { display: none; }
#current-file-name { font-weight: 600; font-size: 13px; color: var(--muted); max-width: 260px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

@media (min-width: 1101px) {
  body { height: 100vh; display: flex; flex-direction: column; overflow: hidden; }
  header { position: static; flex: none; }
  .workspace { flex: 1; min-height: 0; display: flex; flex-direction: column; }
  .clip-tabs { flex: none; }
  #tab-content { flex: 1; min-height: 0; display: flex; flex-direction: column; }
  .tab-card { flex: 1; min-height: 0; display: flex; flex-direction: column; }
  .tab-body { flex: 1; min-height: 0; grid-template-rows: minmax(0, 1fr); }
  .settings-column, .content-column { overflow-y: auto; min-height: 0; }
}
body.ui-hidden, body.is-reading { height: 100vh; display: flex; flex-direction: column; overflow: hidden; }
body.ui-hidden header, body.is-reading header { position: static; flex: none; }
body.ui-hidden .workspace, body.ui-hidden #tab-content, body.ui-hidden .tab-card, body.ui-hidden .tab-body,
body.is-reading .workspace, body.is-reading #tab-content, body.is-reading .tab-card, body.is-reading .tab-body { flex: 1; min-height: 0; display: flex; flex-direction: column; }
body.is-reading .tab-body { display: grid; grid-template-rows: minmax(0, 1fr); }
body.is-reading .content-column { overflow: hidden; padding: 0; }
</style>
</head>
<body>
<header>
  <div class="header-left">
    <h1>Voice of Amaredon</h1>
    <span id="current-file-name"></span>
    <span id="status-text">Loading…</span>
  </div>
  <div class="header-center">
    <button id="play-button" class="primary small" title="Play or pause the reading (P)">▶ Play</button>
  </div>
  <div class="header-right">
    <label class="theme-picker" title="Theme">Theme
      <select id="theme-select">
        <option value="default">Default</option>
        <option value="witness">Witness</option>
        <option value="covenant">Covenant</option>
        <option value="gruvbox">Gruvbox</option>
        <option value="everforest">Everforest</option>
        <option value="nord">Nord</option>
        <option value="solarized">Solarized Dark</option>
        <option value="rosepine">Rosé Pine Moon</option>
      </select>
    </label>
    <label class="theme-picker font-picker" title="Font of the whole window">Font
      <select id="ui-font-select"><option value="">System font (default)</option></select>
    </label>
    <label class="theme-picker font-picker" title="Font of the reading text and the editor">Reader
      <select id="reader-font-select"><option value="">System font (default)</option></select>
    </label>
    <button id="sync-font-button" class="small font-sync" title="Reading text and editor use the window's font">⇄ Sync</button>
    <button id="spell-check-button" class="small font-sync" aria-pressed="true"
            title="Underline spelling and grammar problems in the reading text (edit mode is always checked)">Spell Check</button>
    <button id="toggle-ui-button" class="small" title="Hide or show the controls (H)">Hide UI</button>
    <button id="fullscreen-button" class="small" title="Fullscreen (F; Esc to leave)">Fullscreen</button>
    <button id="quit-button" class="danger-text" title="Stop Voice of Amaredon">Quit</button>
  </div>
</header>

<div class="workspace">
  <nav class="clip-tabs" id="text-tabs" aria-label="Texts"></nav>
  <div id="tab-content"></div>
</div>

<div id="disconnected-banner">Lost connection to Voice of Amaredon. Open the app again to continue.</div>

<script>
"use strict";

const SESSION_TOKEN = "__SESSION_TOKEN__";
const PARAGRAPHS_FOR_SPEED = 3;              // the time left is based on the last three paragraphs read
const SHORTEST_COUNTED_SECONDS = 0.4;        // quicker than this is a skip, not reading; it doesn't count for the speed
const ORDER_OPTIONS = [["linear", "Linear"], ["reverse", "Reverse"], ["shuffled", "Shuffled"]];
const DIFFICULTY_OPTIONS = [["all", "All paragraphs"], ["easy", "Easy only"], ["normal", "Normal only"], ["hard", "Hard only"], ["unrated", "Not rated only"]];
const DIFFICULTY_NAMES = { 0: "Not set", 1: "Easy", 2: "Normal", 3: "Hard" };
const DIFFICULTY_BY_FILTER = { easy: 1, normal: 2, hard: 3, unrated: 0 };
const DEFAULT_JOIN_BELOW_WORDS = 30;
const FONT_SIZE_RANGE = [14, 120];
const TEXT_BRIGHTNESS_RANGE = [10, 100];
const OLD_TEXT_SIZE_PIXELS = { small: 22, medium: 30, large: 40, huge: 54 };

// ---------------------------------------------------------------- themes

const THEME_STORAGE_KEY = "voiceOfAmaredon.theme";
const AVAILABLE_THEMES = ["default", "witness", "covenant", "gruvbox", "everforest", "nord", "solarized", "rosepine"];

function applyTheme(themeName) {
  const chosenTheme = AVAILABLE_THEMES.includes(themeName) ? themeName : "default";
  if (chosenTheme === "default") document.documentElement.removeAttribute("data-theme");
  else document.documentElement.setAttribute("data-theme", chosenTheme);
  document.getElementById("theme-select").value = chosenTheme;
  try { localStorage.setItem(THEME_STORAGE_KEY, chosenTheme); } catch (storageError) { /* ignore */ }
  return chosenTheme;
}

try { applyTheme(localStorage.getItem(THEME_STORAGE_KEY) || "default"); } catch (storageError) { /* ignore */ }

// ---------------------------------------------------------------- fonts

function fontStack(fontName) {
  return fontName ? `"${fontName.replace(/["\\]/g, "\\$&")}", var(--default-font)` : "var(--default-font)";
}

function applyFonts() {
  const configuration = state.configuration;
  const rootStyle = document.documentElement.style;
  rootStyle.setProperty("--ui-font", fontStack(configuration.uiFont));
  rootStyle.setProperty("--reader-font", configuration.syncReaderFont ? "var(--ui-font)" : fontStack(configuration.readerFont));
  element("ui-font-select").value = configuration.uiFont;
  element("reader-font-select").value = configuration.syncReaderFont ? configuration.uiFont : configuration.readerFont;
  element("reader-font-select").disabled = configuration.syncReaderFont;
  element("reader-font-select").parentElement.title = configuration.syncReaderFont
    ? "Synced with the window's font (turn off ⇄ Sync to choose another)" : "Font of the reading text and the editor";
  const syncButton = element("sync-font-button");
  syncButton.setAttribute("aria-pressed", String(configuration.syncReaderFont));
  syncButton.title = configuration.syncReaderFont
    ? "On: the reading text and editor use the window's font. Click to give them their own font."
    : "Off: the reading text has its own font. Click to use the window's font for it too.";
}

/** Fills both font dropdowns with the installed fonts; a chosen font that isn't installed stays, marked. */
async function loadFontChoices() {
  let fonts = [];
  try { fonts = (await callApi("/api/fonts")).fonts; } catch (requestError) { /* the system font still works */ }
  for (const [selectIdentifier, chosenFont] of [["ui-font-select", state.configuration.uiFont], ["reader-font-select", state.configuration.readerFont]]) {
    const fontSelect = element(selectIdentifier);
    const names = fonts.slice();
    for (const extraFont of [state.configuration.uiFont, chosenFont]) {
      if (extraFont && !names.includes(extraFont)) names.unshift(extraFont);
    }
    fontSelect.replaceChildren(
      createElement("option", { value: "", text: "System font (default)" }),
      ...names.map(fontName => createElement("option", { value: fontName, text: fonts.includes(fontName) ? fontName : `${fontName} (not installed)` })),
    );
  }
  applyFonts();
}

// ---------------------------------------------------------------- state

const state = {
  configuration: null,
  hasNativeWindow: false,
  tabs: [],
  selectedTabId: null,   // the open project shown; null = the home screen
  projects: [],          // every project (open as a tab or not); state.tabs holds the open ones, in tab order
  isReading: false,
  study: null,     // Study panel: {word, status: "loading" | "done" | "error", result}
  editing: null,   // edit mode: {tab, paragraphIndex, start, end, originalText, draft, error, isSaving}
  uiHidden: false,
  isFullscreen: false,
  uiHiddenBeforeFullscreen: false,
};

// The reading in progress (play mode): paragraph timing for the speed and the time left.
const reading = {
  paragraphShownAt: 0,       // when the current paragraph appeared (paused while the window is hidden)
  activeSeconds: 0,          // time already spent on the current paragraph before the last pause
  records: [],               // [{words, seconds}] for paragraphs finished by moving forward
  startedAt: 0,
  wordsReadThisSession: 0,
  secondsThisSession: 0,
};

// ---------------------------------------------------------------- helpers

function element(identifier) { return document.getElementById(identifier); }

function createElement(tagName, properties = {}, children = []) {
  const createdElement = document.createElement(tagName);
  for (const [propertyName, propertyValue] of Object.entries(properties)) {
    if (propertyValue === undefined || propertyValue === null || propertyValue === false) continue;
    if (propertyName === "className") createdElement.className = propertyValue;
    else if (propertyName === "text") createdElement.textContent = propertyValue;
    else if (propertyName === "html") createdElement.innerHTML = propertyValue;
    else if (["value", "disabled", "selected"].includes(propertyName)) createdElement[propertyName] = propertyValue;
    else if (propertyName.startsWith("on") && typeof propertyValue === "function") createdElement.addEventListener(propertyName.slice(2).toLowerCase(), propertyValue);
    else createdElement.setAttribute(propertyName, propertyValue);
  }
  for (const child of [].concat(children)) {
    if (child === null || child === undefined || child === false) continue;
    createdElement.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return createdElement;
}

function setStatus(message, isError = false) {
  const statusElement = element("status-text");
  statusElement.textContent = message;
  statusElement.classList.toggle("error", isError);
}

class ApiError extends Error {
  constructor(message, statusCode, payload) {
    super(message);
    this.statusCode = statusCode;
    this.payload = payload || {};
  }
  get isInputMissing() { return this.statusCode === 410 || Boolean(this.payload.inputMissing); }
}

async function callApi(path, body) {
  const requestOptions = {
    method: body === undefined ? "GET" : "POST",
    headers: { "X-Session-Token": SESSION_TOKEN, "Content-Type": "application/json" },
  };
  if (body !== undefined) requestOptions.body = JSON.stringify(body);
  const response = await fetch(path, requestOptions);
  let responsePayload = {};
  try { responsePayload = await response.json(); } catch (parseError) { /* ignore */ }
  if (!response.ok) throw new ApiError(responsePayload.error || `Request failed (${response.status})`, response.status, responsePayload);
  return responsePayload;
}

function generateIdentifier() {
  if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
  return "text-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2);
}

function fileNameFromPath(filePath) { return filePath.replace(/\/+$/, "").split("/").pop() || filePath; }
function directoryFromPath(filePath) { const parts = filePath.split("/"); parts.pop(); return parts.join("/") || "/"; }
function stemFromPath(filePath) {
  const fileName = fileNameFromPath(filePath);
  const dotIndex = fileName.lastIndexOf(".");
  return dotIndex > 0 ? fileName.slice(0, dotIndex) : fileName;
}

function formatNumber(number) { return Math.round(number).toLocaleString(); }

/** 95 -> "1 min 35 s", 3720 -> "1 h 2 min" */
function formatDuration(totalSeconds) {
  if (!isFinite(totalSeconds) || totalSeconds < 0) return "–";
  const seconds = Math.round(totalSeconds);
  if (seconds < 60) return `${seconds} s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} min ${seconds % 60} s`;
  return `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

function selectedTab() { return state.tabs.find(tab => tab.id === state.selectedTabId) || null; }

// ---------------------------------------------------------------- paragraphs

/**
 * A paragraph is the text between empty lines. A line counts as empty when it has nothing on it, or only spaces or tabs;
 * several empty lines in a row are one break.
 */
function splitIntoParagraphs(text) {
  return splitIntoParagraphRanges(text).map(paragraph => paragraph.text);
}

/** The paragraphs with where each one is in the file's text (start and end of its lines), for edit mode. */
function splitIntoParagraphRanges(text) {
  const blankLine = /^[ \t ]*$/;
  const lineBreak = /\r\n|\r|\n/g;
  const paragraphs = [];
  let currentLines = [];
  let paragraphStart = 0;
  let lastLineEnd = 0;
  let lineStart = 0;
  while (true) {
    lineBreak.lastIndex = lineStart;
    const lineBreakMatch = lineBreak.exec(text);
    const lineEnd = lineBreakMatch ? lineBreakMatch.index : text.length;
    const line = text.slice(lineStart, lineEnd);
    if (blankLine.test(line)) {
      if (currentLines.length) { paragraphs.push({ text: currentLines.join("\n"), start: paragraphStart, end: lastLineEnd }); currentLines = []; }
    } else {
      if (!currentLines.length) paragraphStart = lineStart;
      currentLines.push(line.replace(/\s+$/, ""));
      lastLineEnd = lineEnd;
    }
    if (!lineBreakMatch) break;
    lineStart = lineBreakMatch.index + lineBreakMatch[0].length;
  }
  if (currentLines.length) paragraphs.push({ text: currentLines.join("\n"), start: paragraphStart, end: lastLineEnd });
  return paragraphs;
}

/**
 * Groups the file's paragraphs into what is shown on one screen. Starting from a paragraph, the paragraphs after it
 * are added as long as the total number of words stays below the limit; a paragraph that would reach the limit starts
 * the next screen. Done on the order of the file, before reversing or shuffling, so only paragraphs that follow each
 * other in the text are joined. Returns, per screen, the indices of the file paragraphs in it.
 */
function groupParagraphs(paragraphWordCounts, joinBelowWords) {
  const groups = [];
  let currentGroup = null;
  let currentWords = 0;
  paragraphWordCounts.forEach((words, paragraphIndex) => {
    if (currentGroup && joinBelowWords > 0 && currentWords + words < joinBelowWords) {
      currentGroup.push(paragraphIndex);
      currentWords += words;
    } else {
      currentGroup = [paragraphIndex];
      currentWords = words;
      groups.push(currentGroup);
    }
  });
  return groups;
}

/** A short key for a paragraph's text (whitespace ignored), used to remember its difficulty. */
function paragraphKey(paragraphText) {
  const text = paragraphText.replace(/\s+/g, " ").trim();
  let firstHash = 0xdeadbeef, secondHash = 0x41c6ce57;
  for (let index = 0; index < text.length; index += 1) {
    const characterCode = text.charCodeAt(index);
    firstHash = Math.imul(firstHash ^ characterCode, 2654435761);
    secondHash = Math.imul(secondHash ^ characterCode, 1597334677);
  }
  firstHash = Math.imul(firstHash ^ (firstHash >>> 16), 2246822507) ^ Math.imul(secondHash ^ (secondHash >>> 13), 3266489909);
  secondHash = Math.imul(secondHash ^ (secondHash >>> 16), 2246822507) ^ Math.imul(firstHash ^ (firstHash >>> 13), 3266489909);
  return (4294967296 * (2097151 & secondHash) + (firstHash >>> 0)).toString(36) + "-" + text.length.toString(36);
}

function countWords(text) {
  const words = text.replace(/[#>*_`~\-]+/g, " ").match(/[\p{L}\p{N}'’]+/gu);
  return words ? words.length : 0;
}

function escapeHtml(text) {
  return text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

/** Light Markdown for reading: headings, bold, italics, code and links; line breaks are kept. Plain text is only escaped. */
function renderParagraph(paragraph, isMarkdown) {
  const parts = paragraph.split("\n\n");
  if (parts.length > 1) return parts.map(part => `<div class="paragraph-part">${renderParagraph(part, isMarkdown)}</div>`).join("");
  if (!isMarkdown) return paragraph.split("\n").map(escapeHtml).join("<br>");
  return paragraph.split("\n").map(line => {
    const heading = line.match(/^(#{1,6})\s+(.*)$/);
    const quote = line.match(/^>\s?(.*)$/);
    let content = escapeHtml(heading ? heading[2] : quote ? quote[1] : line);
    content = content
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*|__([^_]+)__/g, (match, first, second) => `<strong>${first || second}</strong>`)
      .replace(/(^|[^*])\*([^*\s][^*]*)\*/g, "$1<em>$2</em>")
      .replace(/(^|[^\w])_([^_\s][^_]*)_(?=[^\w]|$)/g, "$1<em>$2</em>")
      .replace(/!?\[([^\]]*)\]\(([^)]*)\)/g, "$1");
    if (heading) return `<h${heading[1].length}>${content}</h${heading[1].length}>`;
    if (quote) return `<blockquote>${content}</blockquote>`;
    return content;
  }).join("<br>").replace(/(<\/h\d>|<\/blockquote>)<br>/g, "$1");
}

/** Puts the given screens (in file order) in reading order: as they are, reversed, or shuffled (Fisher–Yates). */
function arrangeParagraphs(order, paragraphIndices) {
  const indices = paragraphIndices.slice();
  if (order === "reverse") return indices.reverse();
  if (order === "shuffled") {
    for (let index = indices.length - 1; index > 0; index -= 1) {
      const swapIndex = Math.floor(Math.random() * (index + 1));
      [indices[index], indices[swapIndex]] = [indices[swapIndex], indices[index]];
    }
  }
  return indices;
}

// ---------------------------------------------------------------- saving

let saveTimer = null;

function scheduleSessionSave() {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(saveSessionNow, 50);
}

// Changes are saved right away (bursts, like dragging a slider, are combined), so closing the window loses nothing.
let isSaving = false;
let isSaveNeededAgain = false;

async function saveSessionNow() {
  clearTimeout(saveTimer);
  if (isSaving) { isSaveNeededAgain = true; return; }
  isSaving = true;
  try {
    await callApi("/api/session", {
      theme: state.configuration.theme,
      uiFont: state.configuration.uiFont || "",
      readerFont: state.configuration.readerFont || "",
      syncReaderFont: state.configuration.syncReaderFont !== false,
      spellCheck: state.configuration.spellCheck !== false,
      lastScrollSpeed: state.configuration.lastScrollSpeed || 1,
      lastAutoScrollSpeed: state.configuration.lastAutoScrollSpeed || 20,
      lastWordsPerMinute: state.configuration.lastWordsPerMinute,
      selectedProjectId: state.selectedTabId || "",
      openProjectIds: state.tabs.map(tab => tab.id),
      lastJoinBelowWords: lastJoinBelowWords(),
      lastFontSize: state.configuration.lastFontSize,
      lastTextBrightness: state.configuration.lastTextBrightness,
      lastPageScroll: state.configuration.lastPageScroll,
      projects: state.projects.map(project => ({
        id: project.id, name: project.name, nameIsCustom: project.nameIsCustom, path: project.path,
        createdAt: project.createdAt, lastOpenedAt: project.lastOpenedAt, difficultyRatings: project.difficultyRatings, spellIgnore: project.spellIgnore,
        order: project.order, fontSize: project.fontSize, textBrightness: project.textBrightness,
        joinBelowWords: project.joinBelowWords, difficulty: project.difficulty, position: project.position,
        readingMode: project.readingMode, continuousPosition: project.continuousPosition, pageScroll: project.pageScroll, textPosition: project.textPosition, scrollSpeed: project.scrollSpeed, autoScrollSpeed: project.autoScrollSpeed,
      })),
    });
  } catch (requestError) {
    setStatus("Could not save: " + requestError.message, true);
  } finally {
    isSaving = false;
    if (isSaveNeededAgain) { isSaveNeededAgain = false; saveSessionNow(); }
  }
}

// ---------------------------------------------------------------- tabs

/** A project: one text file with its own name, settings, place in the reading and difficulty ratings. */
function createTab(savedTab) {
  const now = Date.now() / 1000;
  return {
    id: savedTab.id || generateIdentifier(),
    path: savedTab.path || "",
    name: savedTab.name || stemFromPath(savedTab.path || "") || "Untitled",
    nameIsCustom: Boolean(savedTab.nameIsCustom),     // false: the name follows the file's name
    createdAt: savedTab.createdAt || now,
    lastOpenedAt: savedTab.lastOpenedAt || now,
    difficultyRatings: savedTab.difficultyRatings || {},   // {paragraph key: 1 easy, 2 normal, 3 hard}
    spellIgnore: savedTab.spellIgnore || [],               // spelling and grammar issues ignored in this project
    order: savedTab.order || "linear",
    fontSize: Number.isInteger(savedTab.fontSize) ? savedTab.fontSize
      : OLD_TEXT_SIZE_PIXELS[savedTab.textSize] || (state.configuration && state.configuration.lastFontSize) || 30,
    autoScrollSpeed: Number.isInteger(savedTab.autoScrollSpeed) ? Math.min(savedTab.autoScrollSpeed, 50)
      : (state.configuration && state.configuration.lastAutoScrollSpeed) || 20,   // Continuous: auto scroll, lines per minute
    scrollSpeed: typeof savedTab.scrollSpeed === "number" ? savedTab.scrollSpeed
      : (state.configuration && state.configuration.lastScrollSpeed) || 1,   // Continuous: speed of the key glide
    pageScroll: Number.isInteger(savedTab.pageScroll) ? savedTab.pageScroll
      : (state.configuration && state.configuration.lastPageScroll) || 100,   // Continuous: Page Up/Down distance, %
    textBrightness: Number.isInteger(savedTab.textBrightness) ? savedTab.textBrightness
      : (state.configuration && state.configuration.lastTextBrightness) || 100,
    joinBelowWords: Number.isInteger(savedTab.joinBelowWords) ? savedTab.joinBelowWords : lastJoinBelowWords(),
    difficulty: savedTab.difficulty || "all",   // which paragraphs a run plays
    readingMode: savedTab.readingMode === "continuous" ? "continuous" : "chunked",
    textPosition: savedTab.textPosition === "top" ? "top" : "center",   // Chunked: paragraph centered on screen or at the top
    continuousPosition: savedTab.continuousPosition || null,   // {paragraph, offset, paragraphCount}: top of the window
    fileParagraphKeys: [],
    paragraphParts: [],                   // per screen: the indices of the file paragraphs on it
    position: savedTab.position || null,   // {orderList, index, paragraphCount} while a reading is paused
    file: null,
    fileParagraphs: [],                   // as in the file, before joining
    paragraphs: [],                       // what is read, one per screen
    paragraphWords: [],
    status: "closed",                     // closed (not loaded), loading, ready, missing, error
    errorMessage: "",
    missingReason: "",
    readingProblem: null,                 // {status, message}: the file went away while it was being read
  };
}

function applyFileToTab(tab, file) {
  tab.file = file;
  tab.path = file.path;
  tab.status = "ready";
  tab.errorMessage = "";
  tab.missingReason = "";
  tab.readingProblem = null;
  tab.fileParagraphRanges = splitIntoParagraphRanges(file.text);
  tab.fileParagraphs = tab.fileParagraphRanges.map(paragraph => paragraph.text);
  // EPUB books: read-only, Continuous mode only, with a chapter list; named after the book's title.
  tab.isEpub = Boolean(file.isEpub);
  tab.chapters = tab.isEpub ? buildBookSections(file.chapters || [], tab.fileParagraphs.length) : [];
  if (tab.isEpub) {
    tab.readingMode = "continuous";
    if (!tab.nameIsCustom && file.stem) tab.name = file.stem;
  }
  rebuildParagraphs(tab);
  // A paused reading only continues if the file still has the same number of paragraphs.
  if (tab.position && (tab.position.paragraphCount !== tab.paragraphs.length || tab.position.orderList.some(index => index >= tab.paragraphs.length))) tab.position = null;
  if (tab.continuousPosition && tab.continuousPosition.paragraph >= tab.fileParagraphs.length) tab.continuousPosition = null;
}

function lastJoinBelowWords() {
  const configuration = state.configuration || {};
  return Number.isInteger(configuration.lastJoinBelowWords) ? configuration.lastJoinBelowWords : DEFAULT_JOIN_BELOW_WORDS;
}

function rebuildParagraphs(tab) {
  const fileWordCounts = tab.fileParagraphs.map(countWords);
  tab.fileParagraphWords = fileWordCounts;
  tab.fileParagraphKeys = tab.fileParagraphs.map(paragraphKey);
  tab.paragraphParts = groupParagraphs(fileWordCounts, tab.joinBelowWords);
  tab.paragraphs = tab.paragraphParts.map(parts => parts.map(index => tab.fileParagraphs[index]).join("\n\n"));
  tab.paragraphWords = tab.paragraphParts.map(parts => parts.reduce((sum, index) => sum + fileWordCounts[index], 0));
}

// ---------------------------------------------------------------- difficulty

/** The difficulty of a screen: that of its paragraphs (the hardest, if a joined screen has several). 0 = not set. */
function paragraphDifficulty(tab, paragraphIndex) {
  const fileRatings = tab.difficultyRatings;
  return Math.max(0, ...(tab.paragraphParts[paragraphIndex] || []).map(fileIndex => fileRatings[tab.fileParagraphKeys[fileIndex]] || 0));
}

/** Rates a screen (all its paragraphs). Choosing the rating it already has clears it. */
function setParagraphDifficulty(tab, paragraphIndex, difficulty) {
  const newDifficulty = paragraphDifficulty(tab, paragraphIndex) === difficulty ? 0 : difficulty;
  const fileRatings = tab.difficultyRatings;
  for (const fileIndex of tab.paragraphParts[paragraphIndex] || []) {
    if (newDifficulty) fileRatings[tab.fileParagraphKeys[fileIndex]] = newDifficulty;
    else delete fileRatings[tab.fileParagraphKeys[fileIndex]];
  }
  scheduleSessionSave();
  return newDifficulty;
}

/** The screens a run of this tab plays, in file order: all of them, or those with the chosen difficulty. */
function runParagraphs(tab) {
  const allIndices = tab.paragraphs.map((unused, index) => index);
  if (tab.difficulty === "all" || !(tab.difficulty in DIFFICULTY_BY_FILTER)) return allIndices;
  const wantedDifficulty = DIFFICULTY_BY_FILTER[tab.difficulty];
  return allIndices.filter(index => paragraphDifficulty(tab, index) === wantedDifficulty);
}

function difficultySummary(tab) {
  const counts = [0, 0, 0, 0];
  tab.paragraphs.forEach((unused, index) => { counts[paragraphDifficulty(tab, index)] += 1; });
  return `${counts[1]} easy · ${counts[2]} normal · ${counts[3]} hard · ${counts[0]} not set`;
}

function wordsInList(tab, paragraphIndices) {
  return paragraphIndices.reduce((sum, index) => sum + (tab.paragraphWords[index] || 0), 0);
}

function difficultyBadge(difficulty) {
  if (!difficulty) return null;
  return createElement("span", { className: `difficulty-badge difficulty-${difficulty}`, text: DIFFICULTY_NAMES[difficulty] });
}

async function loadTab(tab) {
  tab.status = "loading";
  try {
    applyFileToTab(tab, (await callApi("/api/read-text", { path: tab.path })).file);
  } catch (requestError) {
    tab.file = null;
    tab.status = requestError.isInputMissing ? "missing" : "error";
    tab.errorMessage = requestError.message;
    tab.missingReason = requestError.payload.reason || "";
  }
  renderTabBar();
  if (tab.id === state.selectedTabId) renderSelectedTab();
}

async function retryTab(tab) {
  await loadTab(tab);
  if (tab.status === "ready") setStatus("");
  else setStatus(tab.status === "missing" ? "The file is still missing." : "The file still can't be read.", true);
  scheduleSessionSave();
}

/** New project(s): choose one or more text files; each becomes a project, named after its file. */
async function openTextsInNewTabs() {
  if (isBlockedByEditing()) return;
  let chosenPaths = [];
  try { chosenPaths = (await callApi("/api/choose-texts", { multiple: true })).paths; }
  catch (requestError) { setStatus(requestError.message, true); return; }
  addTabsForPaths(chosenPaths);
}

/** Opens a project in a tab (or switches to its tab) and reads its file. */
function openProject(project) {
  if (isBlockedByEditing()) return;
  if (state.isReading) stopReading();
  if (!state.tabs.includes(project)) state.tabs.push(project);
  project.lastOpenedAt = Date.now() / 1000;
  state.selectedTabId = project.id;
  renderTabBar();
  renderSelectedTab();
  scheduleSessionSave();
  if (project.status === "closed") loadTab(project);
}

function showHome() {
  if (state.selectedTabId === null || isBlockedByEditing()) return;
  if (state.isReading) stopReading();
  state.selectedTabId = null;
  renderTabBar();
  renderSelectedTab();
  scheduleSessionSave();
}

async function deleteProject(project) {
  if (isBlockedByEditing()) return;
  const ratedCount = Object.keys(project.difficultyRatings).length;
  const confirmed = await askToConfirm({
    title: `Delete “${project.name}”?`,
    message: `The project's place in the reading, its settings${ratedCount ? ` and ${ratedCount} difficulty rating${ratedCount === 1 ? "" : "s"}` : ""} are removed. The text file itself is not touched.`,
    confirmLabel: "Delete project",
  });
  if (!confirmed) return;
  if (state.tabs.includes(project)) {
    if (state.isReading && state.selectedTabId === project.id) stopReading();
    closeTab(project);
  }
  state.projects.splice(state.projects.indexOf(project), 1);
  renderTabBar();
  renderSelectedTab();
  saveSessionNow();
}

// ---------------------------------------------------------------- "Are you sure?" dialog

let activeDialog = null;

/** Shows a question with Cancel and a confirm button; resolves to true or false. Enter confirms, Esc cancels. */
function askToConfirm({ title, message, confirmLabel }) {
  return new Promise(resolve => {
    if (activeDialog) activeDialog.finish(false);
    const close = answer => {
      overlay.remove();
      activeDialog = null;
      resolve(answer);
    };
    const cancelButton = createElement("button", { text: "Cancel", onClick: () => close(false) });
    const confirmButton = createElement("button", { className: "danger", text: confirmLabel, onClick: () => close(true) });
    const overlay = createElement("div", { className: "dialog-overlay", onClick: clickEvent => { if (clickEvent.target === overlay) close(false); } },
      createElement("div", { className: "dialog-box", role: "alertdialog" }, [
        createElement("h3", { text: title }),
        createElement("p", { text: message }),
        createElement("div", { className: "dialog-buttons" }, [cancelButton, confirmButton]),
      ]));
    document.body.append(overlay);
    activeDialog = { finish: close };
    confirmButton.focus();
  });
}

/** While editing, other actions wait until the edit is saved (Esc). */
function isBlockedByEditing() {
  if (!state.editing) return false;
  setStatus("Press Esc to save your edit first.", true);
  const editor = document.querySelector(".paragraph-editor");
  if (editor) editor.focus();
  return true;
}

function addTabsForPaths(filePaths) {
  if (!filePaths.length || isBlockedByEditing()) return;
  if (state.isReading) stopReading();
  const legacyRatings = state.configuration.legacyDifficultyRatings || {};
  // Ratings from before projects, for this file, come along.
  const newTabs = filePaths.map(filePath => createTab({ path: filePath, difficultyRatings: { ...(legacyRatings[filePath] || {}) } }));
  state.projects.push(...newTabs);
  state.tabs.push(...newTabs);
  state.selectedTabId = newTabs[0].id;
  renderTabBar();
  renderSelectedTab();
  scheduleSessionSave();
  return Promise.all(newTabs.map(loadTab)).then(scheduleSessionSave);
}

async function chooseFileForTab(tab) {
  if (isBlockedByEditing()) return;
  let chosenPaths = [];
  try { chosenPaths = (await callApi("/api/choose-texts", { multiple: false, startDirectory: tab.path ? directoryFromPath(tab.path) : "" })).paths; }
  catch (requestError) { setStatus(requestError.message, true); return; }
  if (!chosenPaths.length || chosenPaths[0] === tab.path) return;
  const newPath = chosenPaths[0];
  // Locating a missing file is a fix, not a change; any other new file asks first.
  if (tab.status !== "missing") {
    const confirmed = await askToConfirm({
      title: `Change the file of “${tab.name}”?`,
      message: `The project will read “${fileNameFromPath(newPath)}” instead of “${fileNameFromPath(tab.path)}”. The reading starts over. Difficulty ratings stay for paragraphs whose text is the same in the new file.`,
      confirmLabel: "Change file",
    });
    if (!confirmed) return;
  }
  tab.path = newPath;
  tab.position = null;
  if (!tab.nameIsCustom) tab.name = stemFromPath(newPath);
  await loadTab(tab);
  scheduleSessionSave();
}

function selectTab(tabIdentifier) {
  if (state.selectedTabId === tabIdentifier || isBlockedByEditing()) return;
  if (state.isReading) stopReading();
  state.selectedTabId = tabIdentifier;
  const project = state.projects.find(candidate => candidate.id === tabIdentifier);
  if (project) project.lastOpenedAt = Date.now() / 1000;
  renderTabBar();
  renderSelectedTab();
  scheduleSessionSave();
}

function closeTab(tab) {
  if (isBlockedByEditing()) return;
  if (state.isReading && tab.id === state.selectedTabId) stopReading();
  const closedIndex = state.tabs.indexOf(tab);
  state.tabs.splice(closedIndex, 1);
  if (state.selectedTabId === tab.id) {
    const neighborTab = state.tabs[Math.min(closedIndex, state.tabs.length - 1)];
    state.selectedTabId = neighborTab ? neighborTab.id : null;   // none left: the home screen
  }
  // The project stays (on the home screen); only its loaded text is let go.
  Object.assign(tab, { status: "closed", file: null, fileParagraphs: [], fileParagraphRanges: [], paragraphs: [], paragraphWords: [], paragraphParts: [], fileParagraphKeys: [], readingProblem: null });
  renderTabBar();
  renderSelectedTab();
  scheduleSessionSave();
}

function isContinuous(tab) { return Boolean(tab) && tab.readingMode === "continuous"; }

/** Whether the project has a paused reading to resume, in its current mode. */
function hasSavedPlace(tab) { return isContinuous(tab) ? Boolean(tab.continuousPosition) : Boolean(tab.position); }

function readingFraction(tab) {
  if (isContinuous(tab)) {
    if (!tab.continuousPosition || tab.status !== "ready") return 0;
    const totalWords = tab.fileParagraphWords.reduce((sum, words) => sum + words, 0) || 1;
    const { paragraph, offset } = tab.continuousPosition;
    const wordsBefore = tab.fileParagraphWords.slice(0, paragraph).reduce((sum, words) => sum + words, 0) + offset * (tab.fileParagraphWords[paragraph] || 0);
    return Math.min(wordsBefore / totalWords, 1);
  }
  if (!tab.position || tab.status !== "ready") return 0;
  const totalWords = wordsInList(tab, tab.position.orderList) || 1;
  const wordsBefore = wordsInList(tab, tab.position.orderList.slice(0, tab.position.index));
  return wordsBefore / totalWords;
}

function renderTabBar() {
  const tabBar = element("text-tabs");
  tabBar.replaceChildren();
  tabBar.append(createElement("button", {
    className: "clip-tab home-tab" + (state.selectedTabId === null ? " selected" : ""), title: "All projects", role: "tab", onClick: showHome,
  }, createElement("span", { className: "tab-label", text: "⌂ Home" })));
  for (const tab of state.tabs) {
    let badge = null;
    if (tab.status === "missing" || tab.status === "error") badge = createElement("span", { className: "tab-badge problem", text: "!", title: tab.status === "missing" ? "File missing. " + tab.missingReason : tab.errorMessage });
    else if (tab.readingProblem) badge = createElement("span", { className: "tab-badge problem", text: "!", title: tab.readingProblem.message });
    else if (hasSavedPlace(tab)) badge = createElement("span", { className: "tab-badge", text: `${Math.round(readingFraction(tab) * 100)}%`, title: "Reading in progress" });
    tabBar.append(createElement("button", {
      className: "clip-tab" + (tab.id === state.selectedTabId ? " selected" : ""), title: tab.path, role: "tab",
      onClick: () => selectTab(tab.id),
    }, [
      createElement("span", { className: "tab-label", text: tab.name }),
      badge,
      createElement("span", { className: "tab-close", text: "×", title: "Close tab (the project stays on the home screen)", role: "button",
        onClick: clickEvent => { clickEvent.stopPropagation(); closeTab(tab); } }),
    ]));
  }
  tabBar.append(createElement("button", { className: "clip-tab add-tab", text: "+", title: "New project: choose a .md or .txt file", onClick: openTextsInNewTabs }));
  const tab = selectedTab();
  element("current-file-name").textContent = tab ? tab.name : "";
  updatePlayButton();
}

// ---------------------------------------------------------------- the selected tab (outside play mode)

function expectedWordsPerMinute() {
  return state.configuration.lastWordsPerMinute || 150;
}

function renderSelectedTab() {
  const container = element("tab-content");
  container.replaceChildren();
  const tab = selectedTab();
  applyReadingLook(tab);
  updatePlayButton();
  if (!tab) { renderHome(container); return; }
  const settingsColumn = createElement("div", { className: "settings-column" }, [
    createElement("div", { className: "settings-scroll" }, buildSettings(tab)),
    buildKeysSection(tab),
  ]);
  const columnResizer = createElement("div", { className: "column-resizer", title: "Drag to resize · double-click to reset", role: "separator" });
  const contentColumn = createElement("div", { className: "content-column", id: "content-column" });
  container.append(createElement("section", { className: "panel tab-card" }, createElement("div", { className: "tab-body" }, [settingsColumn, columnResizer, contentColumn])));
  setUpColumnResizer(columnResizer, settingsColumn);
  if (state.isReading) renderReadingView(tab);
  else renderParagraphList(tab);
}

// ---------------------------------------------------------------- home screen: every project

function formatWhen(timestamp) {
  if (!timestamp) return "";
  const date = new Date(timestamp * 1000);
  const days = Math.floor((Date.now() - date.getTime()) / 86400000);
  if (days < 1 && new Date().toDateString() === date.toDateString()) return `today, ${date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
  if (days < 2) return "yesterday";
  if (days < 7) return `${days} days ago`;
  return date.toLocaleDateString([], { day: "numeric", month: "short", year: "numeric" });
}

function renderHome(container) {
  const projects = state.projects.slice().sort((first, second) => second.lastOpenedAt - first.lastOpenedAt);
  const header = createElement("div", { className: "home-header" }, [
    createElement("div", {}, [
      createElement("h2", { text: "Projects" }),
      createElement("p", { className: "help", style: "margin:2px 0 0", text: "Each project reads one text file and remembers its place, settings and difficulty ratings." }),
    ]),
    createElement("button", { className: "primary", text: "+ New project…", onClick: openTextsInNewTabs }),
  ]);
  let listArea;
  if (!projects.length) {
    listArea = createElement("div", { className: "empty-state" }, [
      createElement("p", { text: "No projects yet. Create one by choosing a .md or .txt file." }),
    ]);
  } else {
    listArea = createElement("ul", { className: "project-list" }, projects.map(project => {
      const isOpen = state.tabs.includes(project);
      const ratedCount = Object.keys(project.difficultyRatings).length;
      const continuousPlace = project.continuousPosition;
      const progress = isContinuous(project)
        ? (continuousPlace ? `Continuous · at paragraph ${continuousPlace.paragraph + 1}${continuousPlace.paragraphCount ? ` of ${continuousPlace.paragraphCount}` : ""}` : "Continuous · not started")
        : project.position ? `Paused at paragraph ${project.position.index + 1} of ${project.position.orderList.length}` : "Not started";
      const details = [project.path.toLowerCase().endsWith(".epub") ? "EPUB book" : null, progress, ratedCount ? `${ratedCount} rated` : null, `opened ${formatWhen(project.lastOpenedAt)}`].filter(Boolean).join(" · ");
      return createElement("li", { className: "project-row", title: `Open “${project.name}”`, onClick: () => openProject(project) }, [
        createElement("div", { className: "project-main" }, [
          createElement("div", { className: "project-name-row" }, [
            createElement("span", { className: "project-name", text: project.name }),
            isOpen ? createElement("span", { className: "tab-badge", text: "open" }) : null,
            project.status === "missing" || project.status === "error" ? createElement("span", { className: "tab-badge problem", text: "!", title: project.status === "missing" ? "File missing" : project.errorMessage }) : null,
          ]),
          createElement("div", { className: "project-path monospace", text: project.path }),
          createElement("div", { className: "project-details", text: details }),
        ]),
        createElement("button", { className: "project-delete", text: "×", title: `Delete “${project.name}”`,
          onClick: clickEvent => { clickEvent.stopPropagation(); deleteProject(project); } }),
      ]);
    }));
  }
  container.append(createElement("section", { className: "panel home-panel" }, [header, createElement("div", { className: "project-scroll" }, listArea)]));
}

/** The size and brightness of the reading text (play mode only). */
function applyReadingLook(tab) {
  document.documentElement.style.setProperty("--reading-size", `${tab ? tab.fontSize : 30}px`);
  document.documentElement.style.setProperty("--reading-brightness", String((tab ? tab.textBrightness : 100) / 100));
  document.documentElement.style.setProperty("--reading-brightness-percent", `${tab ? tab.textBrightness : 100}%`);
}

/** A slider with its value shown next to it. Changes apply while dragging. */
function buildSlider({ label, minimum, maximum, value, unit, onInput, step = 1, format = null }) {
  const show = number => format ? format(number) : `${number}${unit}`;
  const valueText = createElement("span", { className: "slider-value", text: show(value) });
  const slider = createElement("input", { type: "range", min: String(minimum), max: String(maximum), step: String(step), value: String(value) });
  const showFill = () => slider.style.setProperty("--fill", `${((Number(slider.value) - minimum) / (maximum - minimum)) * 100}%`);
  showFill();
  slider.addEventListener("input", () => { showFill(); valueText.textContent = show(Number(slider.value)); onInput(Number(slider.value)); });
  return createElement("div", { className: "field slider-field" }, [
    createElement("div", { className: "slider-label-row" }, [createElement("label", { text: label }), valueText]),
    slider,
  ]);
}

function buildSelect(options, selectedValue, onChange) {
  const selectElement = createElement("select", {}, options.map(([optionValue, optionLabel]) =>
    createElement("option", { value: optionValue, text: optionLabel, selected: optionValue === selectedValue })));
  selectElement.addEventListener("change", () => onChange(selectElement.value));
  return selectElement;
}

function buildSettings(tab) {
  const sections = [];
  const nameInput = createElement("input", { type: "text", value: tab.name, maxlength: "200", spellcheck: "false" });
  nameInput.addEventListener("input", () => {
    const typedName = nameInput.value.trim();
    tab.name = typedName || stemFromPath(tab.path);
    tab.nameIsCustom = Boolean(typedName) && typedName !== stemFromPath(tab.path);
    renderTabBar();
    scheduleSessionSave();
  });
  nameInput.addEventListener("blur", () => { nameInput.value = tab.name; });
  nameInput.addEventListener("keydown", keyEvent => { if (keyEvent.key === "Enter" || keyEvent.key === "Escape") { keyEvent.preventDefault(); nameInput.blur(); } });
  sections.push(createElement("div", { className: "settings-section" }, [
    createElement("div", { className: "section-title-row" }, createElement("span", { className: "section-title", text: "Project" })),
    createElement("div", { className: "field project-name-field" }, [createElement("label", { text: "Name" }), nameInput]),
  ]));
  sections.push(createElement("div", { className: "settings-section" }, [
    createElement("div", { className: "section-title-row" }, [
      createElement("span", { className: "section-title", text: "File" }),
      createElement("button", { className: "small", text: tab.status === "missing" ? "Locate…" : "Replace…", onClick: () => chooseFileForTab(tab) }),
    ]),
    createElement("div", { className: "input-path-text monospace", text: tab.path }),
    tab.status === "missing" ? createElement("div", { className: "inline-warning", text: "File missing." }) : null,
    tab.status === "error" ? createElement("div", { className: "inline-warning", text: "Can't read this file." }) : null,
  ]));

  const orderSelect = buildSelect(ORDER_OPTIONS, tab.order, selectedValue => {
    if (state.isReading) return;
    tab.order = selectedValue;
    tab.position = null;   // a new order starts a new reading
    renderTabBar(); renderSelectedTab(); scheduleSessionSave();
  });
  const chunkedOnlyTitle = "Only for Chunked mode";
  orderSelect.disabled = state.isReading || isContinuous(tab);
  if (isContinuous(tab)) orderSelect.title = chunkedOnlyTitle;
  else if (state.isReading) orderSelect.title = "Pause the reading (P) to change the order";
  const modeSelect = buildSelect([["chunked", "Chunked"], ["continuous", "Continuous"]], tab.readingMode, selectedValue => {
    if (state.isReading) return;
    tab.readingMode = selectedValue;
    renderTabBar(); renderSelectedTab(); scheduleSessionSave();
  });
  modeSelect.disabled = state.isReading || tab.isEpub;
  const positionSelect = buildSelect([["center", "Centered"], ["top", "Top"]], tab.textPosition, selectedValue => {
    tab.textPosition = selectedValue;
    if (state.isReading) renderReadingView(tab);
    scheduleSessionSave();
  });
  positionSelect.disabled = isContinuous(tab);
  positionSelect.title = isContinuous(tab) ? "Only for Chunked mode" : "Where the paragraph sits on screen while reading";
  modeSelect.title = tab.isEpub ? "EPUB books are read in Continuous mode" : state.isReading ? "Pause the reading (P) to change the mode"
    : "Chunked: one paragraph at a time (Space for the next). Continuous: the whole text, scrolled freely.";
  const sizeSlider = buildSlider({ label: "Text size", minimum: FONT_SIZE_RANGE[0], maximum: FONT_SIZE_RANGE[1], value: tab.fontSize, unit: " px",
    onInput: fontSize => { tab.fontSize = fontSize; state.configuration.lastFontSize = fontSize; applyReadingLook(tab); scheduleSessionSave(); } });
  const brightnessSlider = buildSlider({ label: "Text brightness", minimum: TEXT_BRIGHTNESS_RANGE[0], maximum: TEXT_BRIGHTNESS_RANGE[1], value: tab.textBrightness, unit: "%",
    onInput: brightness => { tab.textBrightness = brightness; state.configuration.lastTextBrightness = brightness; applyReadingLook(tab); scheduleSessionSave(); } });
  const pageScrollSlider = buildSlider({ label: "Page Up / Down scroll", minimum: 10, maximum: 100, value: tab.pageScroll, unit: "%",
    onInput: pageScroll => { tab.pageScroll = pageScroll; state.configuration.lastPageScroll = pageScroll; scheduleSessionSave(); } });
  const scrollSpeedSlider = buildSlider({ label: "Scroll speed", minimum: 1, maximum: 2, step: 0.1, value: tab.scrollSpeed, unit: "×",
    format: speed => `${speed.toFixed(1)}×`,
    onInput: speed => { tab.scrollSpeed = Math.round(speed * 10) / 10; state.configuration.lastScrollSpeed = tab.scrollSpeed; scheduleSessionSave(); } });
  for (const continuousSlider of [pageScrollSlider, scrollSpeedSlider]) {
    if (!isContinuous(tab)) {
      continuousSlider.querySelector("input").disabled = true;
      continuousSlider.classList.add("slider-disabled");
      continuousSlider.title = "Only for Continuous mode";
    }
  }
  if (isContinuous(tab)) {
    pageScrollSlider.title = "How far Page Up, Page Down, ← → and Space scroll; 100% is most of the window";
    scrollSpeedSlider.title = "How fast the smooth scrolling with the keys glides; 1× is the standard";
  }
  const difficultySelect = buildSelect(DIFFICULTY_OPTIONS, tab.difficulty, selectedValue => {
    if (state.isReading) return;
    tab.difficulty = selectedValue;
    tab.position = null;   // other paragraphs: a new run
    renderTabBar(); renderSelectedTab(); scheduleSessionSave();
  });
  difficultySelect.disabled = state.isReading || isContinuous(tab);
  if (isContinuous(tab)) difficultySelect.title = chunkedOnlyTitle;
  if (state.isReading) difficultySelect.title = "Pause the reading (P) to change this";
  const joinInput = createElement("input", { type: "number", min: "0", max: "1000", step: "1", value: String(tab.joinBelowWords), disabled: state.isReading || isContinuous(tab),
    title: isContinuous(tab) ? chunkedOnlyTitle : state.isReading ? "Pause the reading (P) to change this" : "0 = never join" });
  let joinTimer = null;
  const applyJoinSetting = () => {
    clearTimeout(joinTimer);
    const enteredValue = Math.round(Number(joinInput.value));
    if (!Number.isFinite(enteredValue) || joinInput.value === "") return;
    const joinBelowWords = Math.min(Math.max(enteredValue, 0), 1000);
    if (joinBelowWords === tab.joinBelowWords || state.isReading) return;
    tab.joinBelowWords = joinBelowWords;
    state.configuration.lastJoinBelowWords = joinBelowWords;   // new tabs start with this
    tab.position = null;                                       // other paragraphs: the reading starts over
    if (tab.status === "ready") rebuildParagraphs(tab);
    renderTabBar(); renderSelectedTab(); scheduleSessionSave();
  };
  joinInput.addEventListener("input", () => { clearTimeout(joinTimer); joinTimer = setTimeout(applyJoinSetting, 700); });
  joinInput.addEventListener("change", applyJoinSetting);
  joinInput.addEventListener("keydown", keyEvent => { if (keyEvent.key === "Enter") { applyJoinSetting(); joinInput.blur(); } });
  if (tab.isEpub && tab.chapters.length) {
    const chapterSelect = buildSelect(tab.chapters.map((chapter, index) => [String(index), chapter.title]),
      String(Math.max(chapterAt(tab, tab.continuousPosition ? tab.continuousPosition.paragraph : 0), 0)),
      selectedValue => goToChapter(tab, Number(selectedValue)));
    chapterSelect.id = "chapter-select";
    sections.push(createElement("div", { className: "settings-section" }, [
      createElement("div", { className: "section-title-row" }, createElement("span", { className: "section-title", text: "Book" })),
      createElement("div", { className: "field" }, [createElement("label", { text: "Chapter" }), chapterSelect]),
      createElement("p", { className: "help", style: "margin:4px 0 0", text: "EPUB books are read-only and read in Continuous mode." }),
    ]));
  }
  sections.push(createElement("div", { className: "settings-section" }, [
    createElement("div", { className: "section-title-row" }, createElement("span", { className: "section-title", text: "Reading" })),
    createElement("div", { className: "field-pair" }, [
      createElement("div", { className: "field" }, [createElement("label", { text: "Mode" }), modeSelect]),
      createElement("div", { className: "field" }, [createElement("label", { text: "Position" }), positionSelect]),
    ]),
    createElement("div", { className: "field-pair" }, [
      createElement("div", { className: "field" }, [createElement("label", { text: "Order" }), orderSelect]),
      createElement("div", { className: "field" }, [createElement("label", { text: "Play" }), difficultySelect]),
    ]),
    sizeSlider,
    brightnessSlider,
    pageScrollSlider,
    scrollSpeedSlider,
    createElement("div", { className: "field join-field" }, [
      createElement("label", { text: "Join paragraphs" }),
      createElement("div", { style: "display:flex;align-items:center;gap:8px" }, [createElement("span", { className: "help", style: "margin:0", text: "while the total stays below" }), joinInput, createElement("span", { className: "help", style: "margin:0", text: "words" })]),
    ]),
  ]));

  if (tab.status === "ready") {
    const runIndices = runParagraphs(tab);
    const totalWords = wordsInList(tab, runIndices);
    const isFiltered = tab.difficulty !== "all";
    const joinedNote = tab.paragraphs.length === tab.fileParagraphs.length ? "" : ` (${formatNumber(tab.fileParagraphs.length)} in the file, joined)`;
    const facts = [
      ["Paragraphs", isFiltered
        ? `${formatNumber(runIndices.length)} of ${formatNumber(tab.paragraphs.length)}${joinedNote}`
        : `${formatNumber(tab.paragraphs.length)}${joinedNote}`],
      ["Words", formatNumber(totalWords)],
      ["Reading time", `about ${formatDuration(totalWords / expectedWordsPerMinute() * 60)}`],
      ["Difficulty", difficultySummary(tab)],
    ];
    if (isContinuous(tab)) {
      const allWords = tab.fileParagraphWords.reduce((sum, words) => sum + words, 0);
      facts.splice(0, 3, ["Paragraphs", formatNumber(tab.fileParagraphs.length)], ["Words", formatNumber(allWords)],
        ["Reading time", `about ${formatDuration(allWords / expectedWordsPerMinute() * 60)}`]);
      if (tab.continuousPosition && !state.isReading) facts.push(["Paused at", `paragraph ${tab.continuousPosition.paragraph + 1} of ${tab.fileParagraphs.length} (${Math.round(readingFraction(tab) * 100)}%)`]);
    } else if (tab.position && !state.isReading) facts.push(["Paused at", `paragraph ${tab.position.index + 1} of ${tab.paragraphs.length} (${Math.round(readingFraction(tab) * 100)}%)`]);
    sections.push(createElement("div", { className: "settings-section" }, [
      createElement("dl", { className: "stats-grid" }, facts.flatMap(([label, value]) => [createElement("dt", { text: label }), createElement("dd", { text: value })])),
      createElement("p", { className: "help", style: "margin:8px 0 0", text: `Reading time at ${Math.round(expectedWordsPerMinute())} words per minute, your speed last time.` }),
    ]));
    if (state.isReading) sections.push(createElement("div", { className: "settings-section" }, [
      createElement("button", { className: "big-play", text: "❚❚ Pause", onClick: () => stopReading() }),
      createElement("p", { className: "help", style: "margin:8px 0 0", text: "Pausing keeps your place. Press P to continue." }),
    ]));
    else sections.push(createElement("div", { className: "settings-section" }, [
      createElement("button", { className: "primary big-play", text: hasSavedPlace(tab) ? "▶ Resume" : "▶ Play", disabled: !hasSavedPlace(tab) && !(isContinuous(tab) ? tab.fileParagraphs.length : runIndices.length), onClick: () => startReading() }),
      !isContinuous(tab) && !tab.position && !runIndices.length && isFiltered ? createElement("p", { className: "help", style: "margin:8px 0 0",
        text: tab.difficulty === "unrated" ? "Every paragraph has a difficulty." : `No paragraphs are rated ${DIFFICULTY_NAMES[DIFFICULTY_BY_FILTER[tab.difficulty]]} yet. Rate them while reading with 1, 2 and 3.` }) : null,
      hasSavedPlace(tab) ? createElement("div", { className: "button-row", style: "margin-top:8px" }, createElement("button", { className: "small", text: "Start over", onClick: () => {
        if (isContinuous(tab)) tab.continuousPosition = null; else tab.position = null;
        renderTabBar(); renderSelectedTab(); scheduleSessionSave();
      } })) : null,
    ]));
  }
  return sections;
}

/** The keyboard keys, one per line, in a footer at the bottom of the left column. */
function buildKeysSection(tab) {
  const keyRows = isContinuous(tab) ? [
    [["P"], "Play or pause"],
    [["↑", "↓"], "Scroll"],
    [["PgUp", "PgDn"], "Scroll a page (also ← → and Space)"],
    [["Home", "End"], tab && tab.isEpub ? "Start or end of the chapter" : "Start or end of the text"],
    [["A"], "Auto scroll on or off"],
    tab && tab.isEpub ? [["PgDn"], "At a chapter's end: the next chapter (PgUp at its top: the previous one)"] : null,
    tab && tab.isEpub ? null : [["E"], "Edit the whole text (while reading)"],
    [["Esc"], "Save an edit, leave fullscreen, or pause"],
    [["F"], "Fullscreen"],
    [["H"], "Hide or show the controls"],
    [["Click"], "A word: look it up; an underlined one: fix it"],
  ].filter(Boolean) : [
    [["P"], "Play or pause"],
    [["Space", "↓", "→"], "Next paragraph"],
    [["⌫", "↑", "←"], "Previous paragraph"],
    [["1", "2", "3"], "Rate easy, normal, hard"],
    [["E"], "Edit the paragraph (while reading)"],
    [["Esc"], "Save an edit, leave fullscreen, or pause"],
    [["F"], "Fullscreen"],
    [["H"], "Hide or show the controls"],
    [["Click"], "A word: look it up; an underlined one: fix it"],
  ];
  return createElement("div", { className: "shortcut-help" }, [
    createElement("div", { className: "section-title-row" }, createElement("span", { className: "section-title", text: "Keys" })),
    createElement("dl", { className: "key-list" }, keyRows.flatMap(([keys, meaning]) => [
      createElement("dt", {}, keys.map(key => createElement("kbd", { text: key }))),
      createElement("dd", { text: meaning }),
    ])),
  ]);
}

function renderParagraphList(tab) {
  const contentColumn = element("content-column");
  if (tab.status === "loading") { contentColumn.append(createElement("div", { className: "loading-box", text: "Reading the file…" })); return; }
  if (tab.status === "missing" || tab.status === "error") {
    contentColumn.append(createElement("div", { className: "missing-box" }, [
      createElement("h3", { text: tab.status === "missing" ? "File missing" : "Can't read this file" }),
      createElement("p", {}, tab.status === "missing"
        ? [tab.missingReason || "The file was moved, renamed or deleted, or its drive is not connected."]
        : [tab.errorMessage]),
      createElement("p", {}, ["It was here:", createElement("br"), createElement("span", { className: "missing-path monospace", text: tab.path })]),
      tab.position ? createElement("p", { className: "help", text: `Your place (paragraph ${tab.position.index + 1}) is kept for when the file is back.` }) : null,
      createElement("div", { className: "button-row" }, [
        createElement("button", { className: "primary", text: tab.status === "missing" ? "Locate file…" : "Choose another file…", onClick: () => chooseFileForTab(tab) }),
        createElement("button", { text: "Try again", onClick: () => retryTab(tab) }),
        createElement("button", { text: "Close tab", onClick: () => closeTab(tab) }),
      ]),
    ]));
    return;
  }
  if (!tab.paragraphs.length) {
    contentColumn.append(createElement("div", { className: "empty-state", text: "This file has no text." }));
    return;
  }
  if (tab.isEpub && tab.chapters.length) { renderChapterList(tab, contentColumn); return; }
  if (isContinuous(tab)) { renderContinuousList(tab, contentColumn); return; }
  // The list shows the paragraphs of the run in reading order. Clicking one starts (or continues) the reading there.
  const runIndices = runParagraphs(tab);
  const orderList = tab.position ? tab.position.orderList : arrangeParagraphs(tab.order === "shuffled" ? "linear" : tab.order, runIndices);
  const runName = tab.difficulty === "all" ? "Paragraphs" : `${DIFFICULTY_OPTIONS.find(([value]) => value === tab.difficulty)[1].replace(" only", "")} paragraphs`;
  const heading = tab.order === "shuffled" && !tab.position ? `${runName} (shuffled when you press Play)` : `${runName} in reading order`;
  if (!orderList.length) {
    contentColumn.append(createElement("div", { className: "empty-state", text: tab.difficulty === "unrated"
      ? "Every paragraph has a difficulty. Choose another run under Play."
      : `No paragraphs are rated ${DIFFICULTY_NAMES[DIFFICULTY_BY_FILTER[tab.difficulty]]} yet. Play all paragraphs and press 1, 2 or 3 while reading to rate them.` }));
    return;
  }
  contentColumn.append(createElement("div", { className: "list-heading" }, [
    createElement("h3", { text: heading }),
    createElement("span", { className: "help", style: "margin:0", text: "Click a paragraph to start there." }),
  ]));
  const list = createElement("ol", { className: "paragraph-list" });
  orderList.forEach((paragraphIndex, readingIndex) => {
    const isCurrent = tab.position && readingIndex === tab.position.index;
    const isDone = tab.position && readingIndex < tab.position.index;
    list.append(createElement("li", {
      className: "paragraph-item" + (isCurrent ? " current" : "") + (isDone ? " done" : ""),
      title: `Start reading at paragraph ${paragraphIndex + 1}`,
      onClick: () => {
        if (tab.order === "shuffled" && !tab.position) {
          // Start at the clicked paragraph and shuffle the others after it.
          const shuffledRest = arrangeParagraphs("shuffled", runIndices).filter(index => index !== paragraphIndex);
          startReading({ orderList: [paragraphIndex, ...shuffledRest], index: 0 });
        } else {
          startReading({ orderList, index: readingIndex });
        }
      },
    }, [
      createElement("span", { className: "paragraph-number", text: String(paragraphIndex + 1) }),
      createElement("span", { className: "paragraph-text rendered-text", html: renderParagraph(tab.paragraphs[paragraphIndex], tab.file.isMarkdown) }),
      createElement("span", { className: "paragraph-difficulty" }, difficultyBadge(paragraphDifficulty(tab, paragraphIndex))),
    ]));
  });
  contentColumn.append(list);
  const currentItem = list.querySelector(".paragraph-item.current");
  if (currentItem) currentItem.scrollIntoView({ block: "center" });
}

const MAXIMUM_SECTION_PARAGRAPHS = 300;

/**
 * A book is shown one section at a time: its chapters, with anything before the first one as "Beginning", and
 * chapters longer than 300 paragraphs (or a book without chapters) split into parts. Keeps big books fast.
 */
function buildBookSections(chapters, paragraphCount) {
  const starts = chapters.filter(chapter => chapter.paragraph < paragraphCount).sort((first, second) => first.paragraph - second.paragraph);
  if (!starts.length) starts.push({ title: "Part", paragraph: 0, isUntitled: true });
  else if (starts[0].paragraph > 0) starts.unshift({ title: "Beginning", paragraph: 0 });
  const sections = [];
  starts.forEach((start, index) => {
    const end = index + 1 < starts.length ? starts[index + 1].paragraph : paragraphCount;
    if (end <= start.paragraph) return;
    const partCount = Math.ceil((end - start.paragraph) / MAXIMUM_SECTION_PARAGRAPHS);
    const partSize = Math.ceil((end - start.paragraph) / partCount);   // even parts, not 300 + 300 + 1
    for (let part = 0; part < partCount; part += 1) {
      const sectionStart = start.paragraph + part * partSize;
      const title = start.isUntitled ? (partCount > 1 ? `Part ${part + 1} of ${partCount}` : "The whole text")
        : partCount > 1 ? `${start.title} (part ${part + 1} of ${partCount})` : start.title;
      sections.push({ title, paragraph: sectionStart, end: Math.min(sectionStart + partSize, end) });
    }
  });
  return sections;
}

/** The chapter a paragraph is in (index into tab.chapters), or -1 before the first chapter / without chapters. */
function chapterAt(tab, paragraphIndex) {
  let found = -1;
  (tab.chapters || []).forEach((chapter, index) => { if (chapter.paragraph <= paragraphIndex) found = index; });
  return found;
}

/** Shows another chapter of a book: from its start, or (coming back up) from its end. */
function goToSection(tab, sectionIndex, fromTheEnd) {
  const section = tab.chapters[sectionIndex];
  if (!section) return;
  tab.continuousPosition = { paragraph: fromTheEnd ? section.end - 1 : section.paragraph, offset: 0, paragraphCount: tab.fileParagraphs.length, atSectionEnd: fromTheEnd };
  closeStudy();
  scheduleSessionSave();
  renderReadingView(tab);
}

/** Starts (or moves) the reading to the start of a chapter. */
function goToChapter(tab, chapterIndex) {
  const chapter = tab.chapters[chapterIndex];
  if (!chapter) return;
  tab.continuousPosition = { paragraph: chapter.paragraph, offset: 0, paragraphCount: tab.fileParagraphs.length };
  scheduleSessionSave();
  if (state.isReading) renderReadingView(tab);
  else startReading();
}

/** EPUB books, outside play mode: the chapters; clicking one starts reading there. */
function renderChapterList(tab, contentColumn) {
  const currentChapter = tab.continuousPosition ? chapterAt(tab, tab.continuousPosition.paragraph) : -1;
  contentColumn.append(createElement("div", { className: "list-heading" }, [
    createElement("h3", { text: "Chapters" }),
    createElement("span", { className: "help", style: "margin:0", text: "Click a chapter to start reading there." }),
  ]));
  const list = createElement("ol", { className: "paragraph-list chapter-list" });
  tab.chapters.forEach((chapter, chapterIndex) => {
    const nextStart = tab.chapters[chapterIndex + 1] ? tab.chapters[chapterIndex + 1].paragraph : tab.fileParagraphs.length;
    const words = tab.fileParagraphWords.slice(chapter.paragraph, nextStart).reduce((sum, count) => sum + count, 0);
    list.append(createElement("li", {
      className: "paragraph-item" + (chapterIndex === currentChapter ? " current" : "") + (chapterIndex < currentChapter ? " done" : ""),
      title: `Start reading at “${chapter.title}”`,
      onClick: () => goToChapter(tab, chapterIndex),
    }, [
      createElement("span", { className: "paragraph-number", text: String(chapterIndex + 1) }),
      createElement("span", { className: "paragraph-text chapter-title", text: chapter.title }),
      createElement("span", { className: "chapter-length", text: `${formatNumber(words)} words` }),
    ]));
  });
  contentColumn.append(list);
  const currentItem = list.querySelector(".paragraph-item.current");
  if (currentItem) currentItem.scrollIntoView({ block: "center" });
}

/** Continuous mode, outside play mode: the whole text in file order; clicking a paragraph starts reading there. */
function renderContinuousList(tab, contentColumn) {
  contentColumn.append(createElement("div", { className: "list-heading" }, [
    createElement("h3", { text: "The whole text (continuous)" }),
    createElement("span", { className: "help", style: "margin:0", text: "Click a paragraph to start there." }),
  ]));
  const currentParagraph = tab.continuousPosition ? tab.continuousPosition.paragraph : -1;
  const list = createElement("ol", { className: "paragraph-list" });
  tab.fileParagraphs.forEach((paragraphText, paragraphIndex) => {
    const rating = tab.difficultyRatings[tab.fileParagraphKeys[paragraphIndex]] || 0;
    list.append(createElement("li", {
      className: "paragraph-item" + (paragraphIndex === currentParagraph ? " current" : "") + (paragraphIndex < currentParagraph ? " done" : ""),
      title: `Start reading at paragraph ${paragraphIndex + 1}`,
      onClick: () => startReading({ continuousParagraph: paragraphIndex }),
    }, [
      createElement("span", { className: "paragraph-number", text: String(paragraphIndex + 1) }),
      createElement("span", { className: "paragraph-text rendered-text", html: renderParagraph(paragraphText, tab.file.isMarkdown) }),
      createElement("span", { className: "paragraph-difficulty" }, difficultyBadge(rating)),
    ]));
  });
  contentColumn.append(list);
  const currentItem = list.querySelector(".paragraph-item.current");
  if (currentItem) currentItem.scrollIntoView({ block: "center" });
}

// ---------------------------------------------------------------- Study panel (click a word while reading)

const WORD_CHARACTER = /[\p{L}\p{M}\p{N}'’\-]/u;

/** The word under a click in the reading text, with its range in the page; null when the click wasn't on a word. */
function wordAtPoint(x, y) {
  let range = null;
  if (document.caretRangeFromPoint) range = document.caretRangeFromPoint(x, y);
  else if (document.caretPositionFromPoint) {
    const position = document.caretPositionFromPoint(x, y);
    if (position) { range = document.createRange(); range.setStart(position.offsetNode, position.offset); }
  }
  if (!range || range.startContainer.nodeType !== Node.TEXT_NODE) return null;
  const textNode = range.startContainer;
  const text = textNode.textContent;
  let start = range.startOffset;
  let end = range.startOffset;
  while (start > 0 && WORD_CHARACTER.test(text[start - 1])) start -= 1;
  while (end < text.length && WORD_CHARACTER.test(text[end])) end += 1;
  while (start < end && /['’\-]/.test(text[start])) start += 1;          // no quote marks or dashes at the edges
  while (end > start && /['’\-]/.test(text[end - 1])) end -= 1;
  if (start >= end || !/[\p{L}\p{N}]/u.test(text.slice(start, end))) return null;
  const wordRange = document.createRange();
  wordRange.setStart(textNode, start);
  wordRange.setEnd(textNode, end);
  // The nearest character can be far from the click (in a margin or between lines): only count clicks on the word.
  const isOnWord = Array.from(wordRange.getClientRects()).some(rect =>
    x >= rect.left - 2 && x <= rect.right + 2 && y >= rect.top - 2 && y <= rect.bottom + 2);
  return isOnWord ? { word: text.slice(start, end), range: wordRange } : null;
}

/** Marks the looked-up word in the text (until the text is drawn again or the panel closes). */
function highlightWord(wordRange) {
  document.querySelectorAll(".study-highlight").forEach(highlight => highlight.remove());
  const scroller = wordRange.startContainer.parentElement && wordRange.startContainer.parentElement.closest(".reading-scroll");
  if (!scroller) return;
  const scrollerRect = scroller.getBoundingClientRect();
  for (const rect of Array.from(wordRange.getClientRects()).slice(0, 2)) {
    scroller.append(createElement("div", { className: "study-highlight", style:
      `left:${rect.left - scrollerRect.left + scroller.scrollLeft - 3}px;top:${rect.top - scrollerRect.top + scroller.scrollTop - 1}px;width:${rect.width + 6}px;height:${rect.height + 2}px` }));
  }
}

async function openStudy(word) {
  state.study = { word, status: "loading", result: null, synonyms: { status: "loading" } };
  renderStudyPanel();
  loadSynonyms(word);
  try {
    const result = await callApi("/api/define", { word });
    if (!state.study || state.study.word !== word) return;   // another word was clicked meanwhile
    state.study = { ...state.study, status: "done", result };
  } catch (requestError) {
    if (!state.study || state.study.word !== word) return;
    state.study = { ...state.study, status: "error", result: { message: requestError.message } };
  }
  renderStudyPanel();
}

async function loadSynonyms(word) {
  let synonyms;
  try {
    const result = await callApi("/api/synonyms", { word });
    synonyms = { status: result.available ? "done" : "error", ...result };
  } catch (requestError) {
    synonyms = { status: "error", message: requestError.message };
  }
  if (!state.study || state.study.word !== word || state.study.kind === "issue") return;
  state.study = { ...state.study, synonyms };
  renderStudyPanel();
}

function buildSynonymsSection(synonyms) {
  const content = [createElement("span", { className: "section-title", text: "Synonyms" })];
  if (!synonyms || synonyms.status === "loading") {
    content.push(createElement("p", { className: "help", text: "Looking for synonyms…" }));
  } else if (synonyms.status === "error") {
    content.push(createElement("p", { className: "help", text: synonyms.message || "Synonyms couldn't be looked up." }));
  } else if (!synonyms.groups.length) {
    content.push(createElement("p", { className: "help", text: "No synonyms found." }));
  } else {
    for (const group of synonyms.groups) {
      content.push(createElement("div", { className: "synonym-group" }, [
        group.partOfSpeech ? createElement("span", { className: "definition-part", text: group.partOfSpeech }) : null,
        createElement("div", { className: "synonym-list" }, group.words.map(word =>
          createElement("button", { className: "synonym", text: word, title: `Look up “${word}”`, onClick: () => openStudy(word) }))),
      ]));
    }
    content.push(createElement("div", { className: "study-source" }, createElement("span", { text: `Synonyms from ${synonyms.source}` })));
  }
  return createElement("div", { className: "study-synonyms" }, content);
}

function closeStudy() {
  const wordRange = studyRange;
  studyRange = null;
  keepWordInPlace(wordRange, () => {
    state.study = null;
    document.querySelectorAll(".study-panel, .study-highlight").forEach(item => item.remove());
    const contentColumn = element("content-column");
    if (contentColumn) contentColumn.classList.remove("with-study");
    updateAutoScrollButton();
  });
}

/**
 * The Mac's dictionary gives one long line of text. This sets it out a little: the headword, then each part of
 * speech, numbered sense and section (PHRASES, ORIGIN, ...) on a line of its own.
 */
function formatDictionaryText(text) {
  let html = escapeHtml(text);
  html = html.replace(/^(.+?) \| (.+?) \|/, (match, headword, pronunciation) =>
    `<span class="definition-headword">${headword}</span> <span class="definition-pronunciation">${pronunciation}</span><br>`);
  html = html
    .replace(/\s*▶\s*/g, "<br><br>")
    .replace(/\s+(PHRASES|PHRASAL VERBS|DERIVATIVES|ORIGIN|USAGE|NOTE|SYNONYMS)\b/g, "<br><br><strong>$1</strong> ")
    .replace(/\s(\d{1,2})\s(?=[\[(a-zA-Z])/g, "<br><span class=\"definition-number\">$1</span> ")
    .replace(/\s•\s/g, "<br>• ");
  return html;
}

function buildStudyContent(study) {
  if (study.kind === "issue") return buildSpellIssueContent(study);
  const content = [];
  const finish = () => [
    createElement("div", { className: "study-word", text: study.word }),
    createElement("div", { className: "study-definition" }, content),
    buildSynonymsSection(study.synonyms),
  ];
  if (study.status === "loading") {
    content.push(createElement("p", { className: "help", text: "Looking it up…" }));
    return finish();
  }
  const result = study.result || {};
  if (study.status === "error" || !result.found) {
    content.push(createElement("p", { className: "help", text: result.message || "No definition found." }));
    return finish();
  }
  if (result.word && result.word.toLowerCase() !== study.word.toLowerCase()) {
    content.push(createElement("p", { className: "help", text: `Showing “${result.word}”.` }));
  }
  if (result.text) {
    content.push(createElement("div", { className: "definition-text", html: formatDictionaryText(result.text) }));
  } else {
    if (result.phonetic) content.push(createElement("div", { className: "definition-pronunciation", text: result.phonetic }));
    for (const sense of result.senses || []) {
      content.push(createElement("div", { className: "definition-sense" }, [
        createElement("div", { className: "definition-part", text: sense.partOfSpeech }),
        createElement("ol", {}, sense.definitions.map(item => createElement("li", {}, [
          item.definition,
          item.example ? createElement("div", { className: "definition-example", text: `“${item.example}”` }) : null,
        ]))),
      ]));
    }
  }
  const sourceRow = [createElement("span", { text: `From the ${result.source}` })];
  if (result.source === "macOS Dictionary" && state.hasNativeWindow) {
    sourceRow.push(createElement("button", { className: "small", text: "Open in Dictionary", onClick: () => callApi("/api/open-dictionary", { word: result.word }).catch(() => {}) }));
  }
  content.push(createElement("div", { className: "study-source" }, sourceRow));
  return finish();
}

/** Shows (or refreshes) the Study panel beside the reading text, while reading. */
function renderStudyPanel() {
  const contentColumn = element("content-column");
  const oldDefinition = document.querySelector(".study-panel .study-definition");
  const keptScroll = oldDefinition && oldDefinition.dataset.word === (state.study && state.study.word) ? oldDefinition.scrollTop : 0;
  document.querySelectorAll(".study-panel").forEach(panel => panel.remove());
  if (!contentColumn) return;
  contentColumn.classList.toggle("with-study", Boolean(state.study && state.isReading));
  updateAutoScrollButton();
  if (!state.study || !state.isReading) return;
  contentColumn.append(createElement("aside", { className: "study-panel", "aria-label": "Study" }, [
    createElement("div", { className: "study-header" }, [
      createElement("span", { className: "section-title", text: "Study" }),
      createElement("button", { className: "study-close", text: "×", title: "Close (Esc)", onClick: closeStudy }),
    ]),
    createElement("div", { className: "study-body" + (state.study.kind === "issue" ? "" : " with-synonyms") }, buildStudyContent(state.study)),
  ]));
  const definition = contentColumn.querySelector(".study-panel .study-definition");
  if (definition) { definition.dataset.word = state.study.word; definition.scrollTop = keptScroll; }
}

// A click on a word in the reading text (Chunked or Continuous) opens the Study panel for it.
document.addEventListener("click", clickEvent => {
  if (!state.isReading || state.editing || clickEvent.button !== 0) return;
  if (!clickEvent.target.closest || !clickEvent.target.closest(".current-paragraph, .continuous-paragraph")) return;
  const selection = window.getSelection();
  if (selection && !selection.isCollapsed) return;   // selecting text, not clicking a word
  const issueElement = clickEvent.target.closest(".spell-issue");
  if (issueElement && spellRegistry.has(issueElement.dataset.spellIssue)) { openSpellIssue(spellRegistry.get(issueElement.dataset.spellIssue), issueElement); return; }
  const hit = wordAtPoint(clickEvent.clientX, clickEvent.clientY);
  if (!hit) return;
  // Opening the panel narrows the text, which reflows: keep the clicked word at the same height, then mark it.
  keepWordInPlace(hit.range, () => openStudy(hit.word));
  studyRange = hit.range;
  highlightWord(hit.range);
});

let studyRange = null;

/** Runs a change that reflows the reading text, then scrolls so the given word stays at the same height on screen. */
function keepWordInPlace(wordRange, change) {
  const topBefore = wordRange && wordRange.getBoundingClientRect().top;
  change();
  if (!wordRange || !wordRange.startContainer.isConnected) return;
  const scroller = wordRange.startContainer.parentElement.closest(".reading-scroll");
  if (scroller) scroller.scrollTop += wordRange.getBoundingClientRect().top - topBefore;
}

// ---------------------------------------------------------------- spelling and grammar in the reading text

const spellCache = new Map();      // paragraph text as checked → its issues (null while being checked)
const spellRegistry = new Map();   // id on an underline → {issue, flagged, raw, fileIndex, paragraphText}
let nextSpellIssueId = 1;
let isSpellCheckUnavailable = false;

/**
 * Markdown symbols (#, **, _, `, links) aren't words: they're replaced by spaces before checking, so the checker
 * doesn't report them, while every other character keeps its place (the offsets still fit the paragraph).
 */
function maskMarkdownForChecking(text) {
  return text.split("\n").map(line => {
    let masked = line.replace(/^(\s*)(#{1,6}\s+|>\s?|[-*+]\s+|\d+\.\s+)/, (match, space, marker) => space + " ".repeat(marker.length));
    masked = masked.replace(/`[^`]*`/g, match => " ".repeat(match.length));
    masked = masked.replace(/!?\[([^\]]*)\]\(([^)]*)\)/g, (match, label) => {
      const before = match.startsWith("!") ? 2 : 1;
      return " ".repeat(before) + label + " ".repeat(match.length - before - label.length);
    });
    return masked.replace(/[*_~]/g, " ");
  }).join("\n");
}

function textAsChecked(tab, paragraphText) {
  return tab.file && tab.file.isMarkdown ? maskMarkdownForChecking(paragraphText) : paragraphText;
}

function spellIgnoreKey(issue, flagged) {
  return issue.kind === "spelling" ? `spelling:${flagged.trim().toLowerCase()}` : `grammar:${flagged.trim()}|${issue.message}`;
}

/** Asks macOS to check the paragraphs that haven't been checked yet, then underlines what it found. */
async function ensureSpellResults(tab) {
  if (isSpellCheckUnavailable || state.configuration.spellCheck === false || !tab.file) return;
  const missing = [];
  const onScreenFirst = tab.continuousPosition ? tab.continuousPosition.paragraph : 0;
  let indices = tab.fileParagraphs.map((unused, index) => index);
  if (tab.isEpub && tab.chapters.length) {
    const section = tab.chapters[Math.max(chapterAt(tab, onScreenFirst), 0)];
    indices = indices.slice(section.paragraph, section.end);   // books: only the chapter being read
  }
  const order = indices.sort((first, second) => Math.abs(first - onScreenFirst - 5) - Math.abs(second - onScreenFirst - 5));
  for (const index of order) {
    const checked = textAsChecked(tab, tab.fileParagraphs[index]);
    if (!spellCache.has(checked)) { spellCache.set(checked, null); missing.push(checked); }
  }
  if (!missing.length) return;
  // Paragraphs on screen first, then the rest, in batches (a whole book at once would hold up the window).
  const batchSize = 120;
  for (let batchStart = 0; batchStart < missing.length; batchStart += batchSize) {
    const batch = missing.slice(batchStart, batchStart + batchSize);
    try {
      const response = await callApi("/api/spell-check", { paragraphs: batch });
      if (!response.available) {
        isSpellCheckUnavailable = true;
        missing.slice(batchStart).forEach(checked => spellCache.delete(checked));
        setStatus("Spell Check needs macOS's spell checker, which isn't available here.", true);
        return;
      }
      batch.forEach((checked, index) => spellCache.set(checked, response.results[index] || []));
    } catch (requestError) {
      missing.slice(batchStart).forEach(checked => spellCache.delete(checked));
      return;
    }
    if (state.isReading && selectedTab() === tab && !state.editing) markSpellingIssues(tab);
    if (state.configuration.spellCheck === false || selectedTab() !== tab) {
      missing.slice(batchStart + batchSize).forEach(checked => spellCache.delete(checked));   // checked later, when needed
      return;
    }
  }
}

/** Where a flagged piece of text is in a paragraph's displayed text (markdown symbols are gone there). */
function findInDisplayedText(displayedText, flagged, fromIndex) {
  const words = flagged.trim().split(/\s+/).filter(Boolean);
  if (!words.length) return null;
  const pattern = new RegExp(words.map(word => word.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("\\s*"), "u");
  const match = pattern.exec(displayedText.slice(fromIndex));
  return match ? { start: fromIndex + match.index, end: fromIndex + match.index + match[0].length } : null;
}

/** Wraps characters start–end of an element's text in underline spans (one per text node it crosses). */
function wrapDisplayedText(root, start, end, className, issueId) {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const pieces = [];
  let offset = 0;
  let node;
  while ((node = walker.nextNode())) {
    const length = node.textContent.length;
    const pieceStart = Math.max(start, offset);
    const pieceEnd = Math.min(end, offset + length);
    if (pieceStart < pieceEnd) pieces.push([node, pieceStart - offset, pieceEnd - offset]);
    offset += length;
    if (offset >= end) break;
  }
  for (const [textNode, pieceStart, pieceEnd] of pieces) {
    const range = document.createRange();
    range.setStart(textNode, pieceStart);
    range.setEnd(textNode, pieceEnd);
    const underline = document.createElement("span");
    underline.className = className;
    underline.dataset.spellIssue = issueId;
    range.surroundContents(underline);
  }
}

/** Underlines spelling (red) and grammar (green) problems in the reading text on screen. */
function markSpellingIssues(tab) {
  if (state.configuration.spellCheck === false || isSpellCheckUnavailable || !tab || !tab.file || state.editing) return;
  ensureSpellResults(tab);
  const targets = [];
  if (isContinuous(tab)) {
    document.querySelectorAll(".continuous-paragraph").forEach(paragraphElement => targets.push([paragraphElement, Number(paragraphElement.dataset.index)]));
  } else {
    const current = document.querySelector(".current-paragraph");
    if (!current || !tab.position) return;
    const parts = tab.paragraphParts[tab.position.orderList[tab.position.index]] || [];
    const partElements = current.querySelectorAll(":scope > .paragraph-part");
    if (partElements.length === parts.length && parts.length > 1) parts.forEach((fileIndex, index) => targets.push([partElements[index], fileIndex]));
    else if (parts.length === 1) targets.push([current, parts[0]]);
  }
  for (const [paragraphElement, fileIndex] of targets) {
    if (paragraphElement.dataset.spellMarked) continue;
    const paragraphText = tab.fileParagraphs[fileIndex];
    const checked = textAsChecked(tab, paragraphText);
    const issues = spellCache.get(checked);
    if (!issues) continue;
    paragraphElement.dataset.spellMarked = "1";
    const displayedText = paragraphElement.textContent;
    let cursor = 0;
    for (const issue of issues.slice().sort((first, second) => first.start - second.start)) {
      const flagged = checked.slice(issue.start, issue.start + issue.length);
      if (tab.spellIgnore.includes(spellIgnoreKey(issue, flagged))) continue;
      const found = findInDisplayedText(displayedText, flagged, cursor);
      if (!found) continue;
      cursor = found.end;
      const issueId = String(nextSpellIssueId++);
      spellRegistry.set(issueId, { issue, flagged: flagged.trim(), raw: paragraphText.slice(issue.start, issue.start + issue.length).trim(), fileIndex, paragraphText });
      wrapDisplayedText(paragraphElement, found.start, found.end, `spell-issue ${issue.kind}`, issueId);
    }
  }
}

function setSpellCheck(isOn) {
  state.configuration.spellCheck = isOn;
  element("spell-check-button").setAttribute("aria-pressed", String(isOn));
  saveSessionNow();
  const tab = selectedTab();
  if (state.isReading && tab && !state.editing) { if (state.study && state.study.kind === "issue") closeStudy(); renderReadingView(tab); }
}
element("spell-check-button").addEventListener("click", () => setSpellCheck(state.configuration.spellCheck === false));

function openSpellIssue(entry, issueElement) {
  const wordRange = document.createRange();
  wordRange.selectNodeContents(issueElement);
  keepWordInPlace(wordRange, () => {
    state.study = { kind: "issue", word: entry.flagged, status: "done", entry, error: "", isSaving: false };
    renderStudyPanel();
  });
  studyRange = wordRange;
  highlightWord(wordRange);
}

function buildSpellIssueContent(study) {
  const { issue, flagged, raw } = study.entry;
  const isSpelling = issue.kind === "spelling";
  const content = [
    createElement("div", { className: `study-issue-kind ${issue.kind}`, text: isSpelling ? "Spelling" : "Grammar" }),
    createElement("div", { className: "study-word", text: flagged }),
    createElement("p", { className: "help", style: "margin:0 0 10px", text: issue.message }),
  ];
  if (study.error) content.push(createElement("div", { className: "inline-warning", style: "margin:0 0 10px", text: study.error }));
  const isReadOnly = Boolean(selectedTab() && selectedTab().isEpub);
  const canFix = raw === flagged && !isReadOnly;   // a fix that would also replace markdown symbols is left to edit mode
  if (issue.suggestions.length && canFix) {
    content.push(createElement("div", { className: "field-label", text: "Replace with" }));
    content.push(createElement("div", { className: "suggestion-list" }, issue.suggestions.map(suggestion =>
      createElement("button", { className: "small suggestion", text: suggestion, disabled: study.isSaving, onClick: () => applySpellFix(study, suggestion) }))));
  } else if (isReadOnly) {
    if (issue.suggestions.length) content.push(createElement("p", { className: "help", text: `Suggestions: ${issue.suggestions.join(", ")}` }));
    content.push(createElement("p", { className: "help", text: "EPUB books are read-only, so this can't be fixed here." }));
  } else if (!canFix) {
    content.push(createElement("p", { className: "help", text: "This one crosses formatting; fix it in edit mode (E)." }));
  } else {
    content.push(createElement("p", { className: "help", text: "No suggestions." }));
  }
  content.push(createElement("div", { className: "button-row", style: "margin-top:12px" }, [
    createElement("button", { className: "small", text: isSpelling ? `Ignore “${flagged}” in this project` : "Ignore here", onClick: () => ignoreSpellIssue(study.entry) }),
    isSpelling ? createElement("button", { className: "small", text: "Look up", onClick: () => openStudy(flagged) }) : null,
  ]));
  return content;
}

function ignoreSpellIssue(entry) {
  const tab = selectedTab();
  if (!tab) return;
  const key = spellIgnoreKey(entry.issue, entry.flagged);
  if (!tab.spellIgnore.includes(key)) tab.spellIgnore.push(key);
  scheduleSessionSave();
  closeStudy();
  if (state.isReading && !state.editing) renderReadingView(tab);
}

/** Writes a suggestion into the file (same safe saving as edit mode: backup, no overwriting other apps' changes). */
async function applySpellFix(study, replacement) {
  const tab = selectedTab();
  const entry = study.entry;
  if (!tab || state.editing || study.isSaving) return;
  if (tab.fileParagraphs[entry.fileIndex] !== entry.paragraphText) { study.error = "The text has changed since it was checked."; renderStudyPanel(); return; }
  const paragraphText = entry.paragraphText;
  const issueText = paragraphText.slice(entry.issue.start, entry.issue.start + entry.issue.length);
  const newParagraphText = paragraphText.slice(0, entry.issue.start) + issueText.replace(entry.flagged, replacement)
    + paragraphText.slice(entry.issue.start + entry.issue.length);
  const range = tab.fileParagraphRanges[entry.fileIndex];
  const lineEnding = tab.file.text.includes("\r\n") ? "\r\n" : "\n";
  const newFileText = tab.file.text.slice(0, range.start) + newParagraphText.replace(/\n/g, lineEnding) + tab.file.text.slice(range.end);
  const ratingBefore = tab.difficultyRatings[tab.fileParagraphKeys[entry.fileIndex]];
  study.isSaving = true;
  renderStudyPanel();
  try {
    const savedFile = (await callApi("/api/write-text", { path: tab.path, expectedModifiedTime: tab.file.modifiedTime, text: newFileText })).file;
    tab.file = savedFile;
    tab.fileParagraphRanges = splitIntoParagraphRanges(savedFile.text);
    tab.fileParagraphs = tab.fileParagraphRanges.map(paragraph => paragraph.text);
    rebuildParagraphs(tab);
    if (ratingBefore && tab.fileParagraphKeys[entry.fileIndex]) tab.difficultyRatings[tab.fileParagraphKeys[entry.fileIndex]] = ratingBefore;
    if (tab.position && (tab.position.paragraphCount !== tab.paragraphs.length || tab.position.orderList.some(index => index >= tab.paragraphs.length))) tab.position = null;
    scheduleSessionSave();
    closeStudy();
    setStatus(`Changed to “${replacement}”.`);
    setTimeout(() => { if (element("status-text").textContent.startsWith("Changed to")) setStatus(""); }, 2000);
    if (state.isReading && (tab.position || isContinuous(tab))) renderReadingView(tab); else if (state.isReading) stopReading();
  } catch (requestError) {
    study.isSaving = false;
    study.error = requestError.isInputMissing ? "The file is missing, so nothing was changed." : requestError.message;
    renderStudyPanel();
  }
}

// ---------------------------------------------------------------- play mode

function updatePlayButton() {
  const tab = selectedTab();
  const playButton = element("play-button");
  playButton.textContent = state.isReading ? "❚❚ Pause" : (tab && hasSavedPlace(tab) ? "▶ Resume" : "▶ Play");
  playButton.disabled = !state.isReading && !(tab && tab.status === "ready"
    && (hasSavedPlace(tab) || (isContinuous(tab) ? tab.fileParagraphs.length : runParagraphs(tab).length)));
}

/** Starts or resumes reading the selected tab (optionally at a given position). */
function startReading(startPosition) {
  const tab = selectedTab();
  if (!tab || tab.status !== "ready" || !tab.paragraphs.length) return;
  if (isContinuous(tab)) {
    if (startPosition && Number.isInteger(startPosition.continuousParagraph)) {
      tab.continuousPosition = { paragraph: startPosition.continuousParagraph, offset: 0, paragraphCount: tab.fileParagraphs.length };
    }
    state.isReading = true;
    document.body.classList.add("is-reading");
    renderTabBar();
    renderSelectedTab();
    scheduleSessionSave();
    return;
  }
  if (startPosition) tab.position = { orderList: startPosition.orderList, index: startPosition.index, paragraphCount: tab.paragraphs.length };
  if (!tab.position) {
    const runIndices = runParagraphs(tab);
    if (!runIndices.length) return;
    tab.position = { orderList: arrangeParagraphs(tab.order, runIndices), index: 0, paragraphCount: tab.paragraphs.length };
  }
  state.isReading = true;
  reading.records = [];
  reading.startedAt = performance.now();
  reading.wordsReadThisSession = 0;
  reading.secondsThisSession = 0;
  startParagraphTimer();
  document.body.classList.add("is-reading");
  renderTabBar();
  renderSelectedTab();
  scheduleSessionSave();
}

/** Pauses: leaves play mode but keeps the position, so P continues where you were. */
function stopReading() {
  if (isBlockedByEditing()) return;
  stopAutoScroll();
  closeStudy();
  state.isReading = false;
  document.body.classList.remove("is-reading");
  for (const tab of state.tabs) {
    if (!tab.readingProblem) continue;
    tab.status = tab.readingProblem.status;
    if (tab.status === "missing") tab.missingReason = tab.readingProblem.reason;
    else tab.errorMessage = tab.readingProblem.message;
    tab.file = null;
    tab.readingProblem = null;
  }
  rememberReadingSpeed();
  renderTabBar();
  renderSelectedTab();
  saveSessionNow();
}

function startParagraphTimer() {
  reading.activeSeconds = 0;
  reading.paragraphShownAt = document.hidden ? 0 : performance.now();
}

/** Seconds spent on the current paragraph, not counting time while the window was hidden. */
function secondsOnCurrentParagraph() {
  return reading.activeSeconds + (reading.paragraphShownAt ? (performance.now() - reading.paragraphShownAt) / 1000 : 0);
}

document.addEventListener("visibilitychange", () => {
  if (!state.isReading || state.editing) return;   // while editing, the paragraph's timer stays stopped
  if (document.hidden && reading.paragraphShownAt) {
    reading.activeSeconds += (performance.now() - reading.paragraphShownAt) / 1000;
    reading.paragraphShownAt = 0;
  } else if (!document.hidden && !reading.paragraphShownAt) {
    reading.paragraphShownAt = performance.now();
  }
});

/** Words per minute over the last three paragraphs read (null until there is one). */
function recentWordsPerMinute() {
  const recentRecords = reading.records.slice(-PARAGRAPHS_FOR_SPEED);
  const words = recentRecords.reduce((sum, record) => sum + record.words, 0);
  const seconds = recentRecords.reduce((sum, record) => sum + record.seconds, 0);
  return seconds > 0 && words > 0 ? (words / seconds) * 60 : null;
}

function rememberReadingSpeed() {
  if (reading.secondsThisSession > 5 && reading.wordsReadThisSession > 10) {
    const sessionWordsPerMinute = (reading.wordsReadThisSession / reading.secondsThisSession) * 60;
    if (sessionWordsPerMinute >= 20 && sessionWordsPerMinute <= 1500) state.configuration.lastWordsPerMinute = Math.round(sessionWordsPerMinute * 10) / 10;
  }
}

function goToNextParagraph() {
  const tab = selectedTab();
  if (!state.isReading || !tab || !tab.position) return;
  const paragraphIndex = tab.position.orderList[tab.position.index];
  const words = tab.paragraphWords[paragraphIndex] || 0;
  const seconds = secondsOnCurrentParagraph();
  if (seconds >= SHORTEST_COUNTED_SECONDS && words > 0) {
    reading.records.push({ words, seconds });
    reading.wordsReadThisSession += words;
    reading.secondsThisSession += seconds;
    rememberReadingSpeed();   // kept up to date, so closing the window mid-reading keeps it
  }
  if (tab.position.index >= tab.position.orderList.length - 1) { finishReading(tab); return; }
  tab.position.index += 1;
  startParagraphTimer();
  renderReadingView(tab);
  renderTabBar();
  scheduleSessionSave();
}

function rateCurrentParagraph(difficulty) {
  const tab = selectedTab();
  if (!state.isReading || !tab || !tab.position) return;
  const newDifficulty = setParagraphDifficulty(tab, tab.position.orderList[tab.position.index], difficulty);
  const settingsScrollArea = document.querySelector(".settings-scroll");
  const settingsScroll = settingsScrollArea ? settingsScrollArea.scrollTop : 0;
  renderSelectedTab();   // the reading view and the counts on the left
  const newSettingsScrollArea = document.querySelector(".settings-scroll");
  if (newSettingsScrollArea) newSettingsScrollArea.scrollTop = settingsScroll;
  const chip = document.querySelector(`.difficulty-chip.difficulty-${difficulty}`);
  if (chip) { chip.classList.add("just-rated"); setTimeout(() => chip.classList.remove("just-rated"), 250); }
  setStatus(newDifficulty ? `Rated ${DIFFICULTY_NAMES[newDifficulty].toLowerCase()}` : "Difficulty cleared");
  clearTimeout(rateCurrentParagraph.statusTimer);
  rateCurrentParagraph.statusTimer = setTimeout(() => setStatus(""), 1500);
}

// ---------------------------------------------------------------- edit mode (E while reading, Esc to save)

/** Opens the paragraph on screen for editing. Its timer is reset and stays stopped until the edit is saved. */
/**
 * The word marked by a click (the Study panel's word), as a place in the file: its paragraph, the word, and which
 * occurrence of that word in the paragraph it is. Edit mode uses this to select the same word in the editor.
 */
function markedWordPlace(tab) {
  if (!studyRange || !studyRange.startContainer.isConnected || !tab) return null;
  const node = studyRange.startContainer;
  const parentElement = node.nodeType === Node.ELEMENT_NODE ? node : node.parentElement;
  if (!parentElement) return null;
  let paragraphElement = null;
  let fileIndex = null;
  if (isContinuous(tab)) {
    paragraphElement = parentElement.closest(".continuous-paragraph");
    if (paragraphElement) fileIndex = Number(paragraphElement.dataset.index);
  } else if (tab.position) {
    const current = parentElement.closest(".current-paragraph");
    const parts = tab.paragraphParts[tab.position.orderList[tab.position.index]] || [];
    if (current) {
      const partElements = Array.from(current.querySelectorAll(":scope > .paragraph-part"));
      const partElement = parentElement.closest(".paragraph-part");
      if (partElements.length === parts.length && parts.length > 1 && partElement) {
        paragraphElement = partElement;
        fileIndex = parts[partElements.indexOf(partElement)];
      } else if (parts.length === 1) {
        paragraphElement = current;
        fileIndex = parts[0];
      }
    }
  }
  if (!paragraphElement || !Number.isInteger(fileIndex)) return null;
  // Where the word starts in the paragraph's displayed text: the length of the text before it. (A clicked word's mark
  // starts inside a text node; an underlined word's mark starts at its underline element. This works for both.)
  if (!paragraphElement.contains(node)) return null;
  const textBefore = document.createRange();
  textBefore.setStart(paragraphElement, 0);
  textBefore.setEnd(studyRange.startContainer, studyRange.startOffset);
  const displayedStart = textBefore.toString().length;
  const word = studyRange.toString().trim();
  const occurrence = wholeWordMatches(paragraphElement.textContent, word).filter(start => start < displayedStart).length;
  return { fileIndex, word, occurrence };
}

/** The start of every whole-word occurrence of a word in a text. */
function wholeWordMatches(text, word) {
  if (!word) return [];
  const pattern = new RegExp("(?<![\\p{L}\\p{M}\\p{N}])" + word.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "(?![\\p{L}\\p{M}\\p{N}])", "gu");
  return Array.from(text.matchAll(pattern), match => match.index);
}

/**
 * Finds the marked word in an editor's text: paragraphOffset is the editor's first paragraph's index in the file.
 * Returns {start, end} in the editor's text, or null.
 */
function markedWordInEditorText(tab, editorText, paragraphOffset, place) {
  if (!place) return null;
  const paragraph = splitIntoParagraphRanges(editorText)[place.fileIndex - paragraphOffset];
  if (!paragraph) return null;
  const rawParagraph = editorText.slice(paragraph.start, paragraph.end);
  const starts = wholeWordMatches(textAsChecked(tab, rawParagraph), place.word);   // markdown symbols masked, offsets kept
  if (!starts.length) return null;
  const start = paragraph.start + starts[Math.min(place.occurrence, starts.length - 1)];
  return { start, end: start + place.word.length };
}

function startEditing() {
  const tab = selectedTab();
  if (!state.isReading || state.editing || !tab || !tab.file) return;
  if (tab.readingProblem) { setStatus("This file can't be changed right now: " + tab.readingProblem.message, true); return; }
  if (tab.isEpub) { setStatus("EPUB books are read-only, so they can't be edited here."); return; }
  const wordPlace = markedWordPlace(tab);   // a clicked (highlighted) word gets selected in the editor
  if (isContinuous(tab)) { startEditingWholeFile(tab, wordPlace); return; }
  let paragraphIndex = null;        // Chunked: the screen being edited
  const continuousParagraph = null;
  let firstFileParagraph, lastFileParagraph;
  {
    if (!tab.position) return;
    paragraphIndex = tab.position.orderList[tab.position.index];
    const parts = tab.paragraphParts[paragraphIndex];
    firstFileParagraph = parts[0];
    lastFileParagraph = parts[parts.length - 1];
  }
  const start = tab.fileParagraphRanges[firstFileParagraph].start;
  const end = tab.fileParagraphRanges[lastFileParagraph].end;
  const originalText = tab.file.text.slice(start, end).replace(/\r\n?/g, "\n");
  state.editing = { tab, paragraphIndex, continuousParagraph, start, end, originalText, draft: originalText, error: "", isSaving: false };
  tellServerAboutEditing(true);
  reading.activeSeconds = 0;
  reading.paragraphShownAt = 0;
  setStatus("");
  renderReadingView(tab);
  const editor = document.querySelector(".paragraph-editor");
  if (!editor) return;
  const wordInEditor = markedWordInEditorText(tab, editor.value, firstFileParagraph, wordPlace);
  if (wordInEditor) editor.setSelectionRange(wordInEditor.start, wordInEditor.end);
  else editor.setSelectionRange(editor.value.length, editor.value.length);
}

/**
 * Continuous: the whole file opens in one editor, with the cursor at the start of the paragraph that was at the
 * top of the window, scrolled to the same place. Esc saves the file; reading goes on at the cursor's paragraph.
 */
function startEditingWholeFile(tab, wordPlace = null) {
  stopAutoScroll();
  const originalText = tab.file.text.replace(/\r\n?/g, "\n");
  const topParagraph = paragraphToEditInContinuousView() ?? 0;
  const ranges = splitIntoParagraphRanges(originalText);
  const wordInEditor = markedWordInEditorText(tab, originalText, 0, wordPlace);
  const caret = wordInEditor ? wordInEditor.start : ranges[topParagraph] ? ranges[topParagraph].start : 0;
  state.editing = { tab, paragraphIndex: null, continuousParagraph: null, wholeFile: true, start: 0, end: tab.file.text.length,
                    originalText, draft: originalText, caret, selectionEnd: wordInEditor ? wordInEditor.end : null, error: "", isSaving: false };
  tellServerAboutEditing(true);
  setStatus("");
  renderReadingView(tab);
}

/** Where (in pixels from the top of the text box) a character of a text box is, measured with a hidden copy. */
function caretTopInEditor(editor, caretIndex) {
  const editorStyle = getComputedStyle(editor);
  const mirror = document.createElement("div");
  for (const property of ["boxSizing", "width", "paddingTop", "paddingRight", "paddingBottom", "paddingLeft", "borderTopWidth",
                          "borderRightWidth", "borderBottomWidth", "borderLeftWidth", "fontFamily", "fontSize", "fontWeight",
                          "fontStyle", "letterSpacing", "lineHeight", "wordSpacing", "tabSize", "textIndent"]) {
    mirror.style[property] = editorStyle[property];
  }
  Object.assign(mirror.style, { position: "absolute", visibility: "hidden", top: "0", left: "-99999px", whiteSpace: "pre-wrap", overflowWrap: "break-word", borderStyle: "solid" });
  mirror.textContent = editor.value.slice(0, caretIndex);
  const marker = document.createElement("span");
  marker.textContent = "\u200b";
  mirror.append(marker);
  document.body.append(mirror);
  const top = marker.offsetTop;
  mirror.remove();
  return top;
}

/** The paragraph (index in the given text) that contains a character position. */
function paragraphAtCharacter(text, characterIndex) {
  const ranges = splitIntoParagraphRanges(text);
  let paragraphIndex = 0;
  ranges.forEach((range, index) => { if (range.start <= characterIndex) paragraphIndex = index; });
  return paragraphIndex;
}

function renderWholeFileEditor(tab) {
  const contentColumn = element("content-column");
  if (!contentColumn) return;
  contentColumn.replaceChildren();
  const editPanel = buildEditor();
  const textColumn = createElement("div", { className: "reading-column continuous-column" }, editPanel);
  const scroller = createElement("div", { className: "reading-scroll continuous-scroll" }, textColumn);
  const progressArea = createElement("div", { className: "progress-area" }, createElement("div", { className: "progress-facts" }, [
    createElement("span", {}, [createElement("strong", { text: "Editing the whole text" }), ` · ${formatNumber(tab.fileParagraphs.length)} paragraphs`]),
    createElement("span", { className: "key-hints" }, [createElement("kbd", { text: "Esc" }), " save and go back to reading"]),
  ]));
  contentColumn.append(createElement("div", { className: "reading-view" }, [scroller, progressArea]));
  renderStudyPanel();
  const editor = editPanel.querySelector(".paragraph-editor");
  editor.classList.add("whole-file-editor");
  fitEditorHeight(editor);
  const caret = Math.min(state.editing.caret || 0, editor.value.length);
  // Scroll so that the paragraph being read is where it was: near the top of the window.
  const editorTop = editor.getBoundingClientRect().top - scroller.getBoundingClientRect().top + scroller.scrollTop;
  scroller.scrollTop = Math.max(editorTop + caretTopInEditor(editor, caret) - 24, 0);
  editor.focus({ preventScroll: true });
  const selectionEnd = state.editing.selectionEnd;
  editor.setSelectionRange(caret, Number.isInteger(selectionEnd) && selectionEnd > caret ? Math.min(selectionEnd, editor.value.length) : caret);
  state.editing.selectionEnd = null;   // only when the editor first opens
}

/** Continuous: the paragraph at the top of the window, or the next one when less than half of it still shows. */
function paragraphToEditInContinuousView() {
  const scroller = document.querySelector(".continuous-scroll");
  if (!scroller) return null;
  const paragraphElements = Array.from(scroller.querySelectorAll(".continuous-paragraph"));
  const viewTop = scroller.scrollTop + (parseFloat(getComputedStyle(scroller).paddingTop) || 0);
  const index = paragraphElements.findIndex(paragraphElement => paragraphElement.offsetTop + paragraphElement.offsetHeight / 2 > viewTop);
  return index < 0 ? paragraphElements.length - 1 : index;
}

function fitEditorHeight(editor) {
  const scroller = editor.closest(".reading-scroll");
  const scrollTop = scroller ? scroller.scrollTop : 0;
  editor.style.height = "auto";
  editor.style.height = Math.max(editor.scrollHeight + 4, 120) + "px";
  if (scroller) scroller.scrollTop = scrollTop;   // shrinking for a moment must not move the view
}

function buildEditor() {
  const editing = state.editing;
  const editor = createElement("textarea", { className: "paragraph-editor", spellcheck: "true" });
  editor.value = editing.draft;
  editor.addEventListener("input", () => { editing.draft = editor.value; editing.caret = editor.selectionStart; fitEditorHeight(editor); });
  for (const eventName of ["keyup", "click"]) editor.addEventListener(eventName, () => { editing.caret = editor.selectionStart; });
  editor.addEventListener("keydown", keyboardEvent => {
    if (keyboardEvent.key !== "Escape") return;
    keyboardEvent.preventDefault();
    keyboardEvent.stopPropagation();
    finishEditing();
  });
  return createElement("div", { className: "edit-panel" }, [
    createElement("div", { className: "edit-banner" }, [
      createElement("strong", { text: "Editing" }),
      editing.wholeFile
        ? " · the whole text. Esc saves to the file and goes back to reading where the cursor is."
        : " · Esc saves to the file and goes back to reading. The timer for this paragraph starts over. An empty line starts a new paragraph.",
    ]),
    editing.error ? createElement("div", { className: "inline-warning", style: "margin:0 0 10px", text: editing.error }) : null,
    editor,
  ]);
}

/** In the app's own window, closing it (red button, Cmd+Q) asks first while an edit is open. */
function tellServerAboutEditing(isEditing) {
  callApi("/api/editing", { active: isEditing }).catch(() => {});
}

/** Normalizes the edges of an edit: no empty lines before or after it, no spaces at the very end. */
function tidyEditedText(text) {
  return text.replace(/^(?:[ \t ]*\n)+/, "").replace(/\s+$/, "");
}

/** Saves the edit (Esc). Returns true when edit mode was left. After a failed save, a second Esc discards the edit. */
async function finishEditing() {
  const editing = state.editing;
  if (!editing || editing.isSaving) return false;
  const tab = editing.tab;
  if (editing.wholeFile) return finishEditingWholeFile(editing);
  const editedText = tidyEditedText(editing.draft);
  if (editing.error) {
    // The save failed before (the file changed elsewhere, or can't be written): this Esc discards the edit.
    closeEditing(tab);
    setStatus("Edit discarded.");
    checkFiles();
    return true;
  }
  if (editedText === tidyEditedText(editing.originalText)) { closeEditing(tab); return true; }
  const lineEnding = tab.file.text.includes("\r\n") ? "\r\n" : "\n";
  const newFileText = tab.file.text.slice(0, editing.start) + editedText.replace(/\n/g, lineEnding) + tab.file.text.slice(editing.end);
  const difficultyBefore = paragraphDifficulty(tab, editing.paragraphIndex);
  editing.isSaving = true;
  setStatus("Saving…");
  try {
    const savedFile = (await callApi("/api/write-text", { path: tab.path, expectedModifiedTime: tab.file.modifiedTime, text: newFileText })).file;
    state.editing = null;
    tellServerAboutEditing(false);
    applyEditedFile(tab, savedFile, editing.paragraphIndex, difficultyBefore);
    setStatus("Saved.");
    setTimeout(() => { if (element("status-text").textContent === "Saved.") setStatus(""); }, 1500);
    scheduleSessionSave();
    return true;
  } catch (requestError) {
    editing.isSaving = false;
    editing.error = requestError.isInputMissing
      ? "The file is missing, so your edit was not saved. Copy your text if you need it, then press Esc again to discard the edit."
      : requestError.message;
    setStatus("Not saved.", true);
    renderReadingView(tab);
    return false;
  }
}

async function finishEditingWholeFile(editing) {
  const tab = editing.tab;
  const caretParagraph = paragraphAtCharacter(editing.draft, editing.caret || 0);
  if (editing.error) {
    closeEditing(tab, caretParagraph);
    setStatus("Edit discarded.");
    checkFiles();
    return true;
  }
  if (editing.draft === editing.originalText) { closeEditing(tab, caretParagraph); return true; }
  const lineEnding = tab.file.text.includes("\r\n") ? "\r\n" : "\n";
  editing.isSaving = true;
  setStatus("Saving…");
  try {
    const savedFile = (await callApi("/api/write-text", { path: tab.path, expectedModifiedTime: tab.file.modifiedTime, text: editing.draft.replace(/\n/g, lineEnding) })).file;
    state.editing = null;
    setStatus("");
    tellServerAboutEditing(false);
    tab.file = savedFile;
    tab.fileParagraphRanges = splitIntoParagraphRanges(savedFile.text);
    tab.fileParagraphs = tab.fileParagraphRanges.map(paragraph => paragraph.text);
    rebuildParagraphs(tab);
    // A paused Chunked reading of this project stays only if its screens still fit the new text.
    if (tab.position && (tab.position.paragraphCount !== tab.paragraphs.length || tab.position.orderList.some(index => index >= tab.paragraphs.length))) tab.position = null;
    if (!tab.fileParagraphs.length) { tab.continuousPosition = null; stopReading(); return true; }
    tab.continuousPosition = { paragraph: Math.min(caretParagraph, tab.fileParagraphs.length - 1), offset: 0, paragraphCount: tab.fileParagraphs.length };
    setStatus("Saved.");
    setTimeout(() => { if (element("status-text").textContent === "Saved.") setStatus(""); }, 1500);
    renderTabBar();
    renderSelectedTab();
    scheduleSessionSave();
    return true;
  } catch (requestError) {
    editing.isSaving = false;
    editing.error = requestError.isInputMissing
      ? "The file is missing, so your edit was not saved. Copy your text if you need it, then press Esc again to discard the edit."
      : requestError.message;
    setStatus("Not saved.", true);
    renderReadingView(tab);
    return false;
  }
}

function closeEditing(tab, continuousParagraph) {
  state.editing = null;
  setStatus("");   // clears "Press Esc to save your edit first." (a following message may replace it)
  tellServerAboutEditing(false);
  startParagraphTimer();   // the paragraph's time starts over
  if (Number.isInteger(continuousParagraph) && tab.fileParagraphs.length) {
    tab.continuousPosition = { paragraph: Math.min(continuousParagraph, tab.fileParagraphs.length - 1), offset: 0, paragraphCount: tab.fileParagraphs.length };
  }
  if (state.isReading && (tab.position || isContinuous(tab))) renderReadingView(tab);
}

/**
 * After a save, the paragraphs may have changed: split, merged, removed, or grouped differently on screen.
 * Keeps the reading where it was: the edited text stays the current paragraph, and every other paragraph keeps
 * its place in the run (also in shuffled and difficulty runs). The edited paragraphs keep their difficulty.
 */
function applyEditedFile(tab, savedFile, editedParagraphIndex, difficultyBefore) {
  const oldParts = tab.paragraphParts;
  const oldPosition = tab.position;
  const editedFileParagraphs = oldParts[editedParagraphIndex];
  const firstEdited = editedFileParagraphs[0];
  const lastEdited = editedFileParagraphs[editedFileParagraphs.length - 1];
  const oldFileParagraphCount = tab.fileParagraphs.length;

  tab.file = savedFile;
  tab.fileParagraphRanges = splitIntoParagraphRanges(savedFile.text);
  tab.fileParagraphs = tab.fileParagraphRanges.map(paragraph => paragraph.text);
  const countChange = tab.fileParagraphs.length - oldFileParagraphCount;
  const newEditedCount = editedFileParagraphs.length + countChange;   // paragraphs the edited text has now (0 = all deleted)
  rebuildParagraphs(tab);
  if (difficultyBefore) {
    const fileRatings = tab.difficultyRatings;
    for (let fileIndex = firstEdited; fileIndex < firstEdited + newEditedCount; fileIndex += 1) fileRatings[tab.fileParagraphKeys[fileIndex]] = difficultyBefore;
  }

  const screenOfFileParagraph = [];
  tab.paragraphParts.forEach((parts, screenIndex) => parts.forEach(fileIndex => { screenOfFileParagraph[fileIndex] = screenIndex; }));
  const newFileIndex = oldIndex => oldIndex < firstEdited ? oldIndex : oldIndex > lastEdited ? oldIndex + countChange : null;
  const editedScreens = [];
  for (let fileIndex = firstEdited; fileIndex < firstEdited + newEditedCount; fileIndex += 1) {
    if (!editedScreens.includes(screenOfFileParagraph[fileIndex])) editedScreens.push(screenOfFileParagraph[fileIndex]);
  }

  let newOrderList = [];
  let currentScreen = null;
  let currentFallbackIndex = 0;
  if (tab.difficulty === "all" && (tab.order === "linear" || tab.order === "reverse")) {
    // Plain runs: simply the new paragraphs in order.
    newOrderList = arrangeParagraphs(tab.order, tab.paragraphs.map((unused, index) => index));
    if (editedScreens.length) currentScreen = editedScreens[0];
    else if (tab.paragraphs.length) currentScreen = screenOfFileParagraph[Math.min(firstEdited, tab.fileParagraphs.length - 1)];
  } else {
    const placedScreens = new Set();
    oldPosition.orderList.forEach((oldScreen, orderIndex) => {
      let newScreens;
      if (oldScreen === editedParagraphIndex) newScreens = editedScreens;
      else {
        const mappedFileIndex = newFileIndex(oldParts[oldScreen][0]);
        newScreens = mappedFileIndex === null || screenOfFileParagraph[mappedFileIndex] === undefined ? [] : [screenOfFileParagraph[mappedFileIndex]];
      }
      if (orderIndex === oldPosition.index) currentFallbackIndex = newOrderList.length;
      for (const screenIndex of newScreens) {
        if (!placedScreens.has(screenIndex)) { placedScreens.add(screenIndex); newOrderList.push(screenIndex); }
      }
    });
    if (tab.difficulty === "all") {
      // Paragraphs that are new on screen (the grouping changed) go right after the current one, so none are skipped.
      const unplacedScreens = tab.paragraphs.map((unused, index) => index).filter(index => !placedScreens.has(index));
      newOrderList.splice(currentFallbackIndex + editedScreens.length, 0, ...unplacedScreens);
    }
    if (editedScreens.length) currentScreen = editedScreens[0];
  }

  if (!newOrderList.length) {
    tab.position = null;
    stopReading();
    showToast("Nothing left to read", "After this edit, the run has no paragraphs left.");
    return;
  }
  let currentIndex = currentScreen === null ? -1 : newOrderList.indexOf(currentScreen);
  if (currentIndex < 0) currentIndex = Math.min(currentFallbackIndex, newOrderList.length - 1);
  tab.position = { orderList: newOrderList, index: currentIndex, paragraphCount: tab.paragraphs.length };
  startParagraphTimer();
  renderTabBar();
  renderSelectedTab();
}

function goToPreviousParagraph() {
  const tab = selectedTab();
  if (!state.isReading || !tab || !tab.position || tab.position.index === 0) return;
  tab.position.index -= 1;
  startParagraphTimer();
  renderReadingView(tab);
  renderTabBar();
  scheduleSessionSave();
}

/** After the last paragraph: leave play mode, show a summary, and start from the beginning next time. */
function finishReading(tab) {
  const totalWords = wordsInList(tab, tab.position.orderList);
  const paragraphCount = tab.position.orderList.length;
  const runName = tab.difficulty === "all" ? "" : ` (${DIFFICULTY_OPTIONS.find(([value]) => value === tab.difficulty)[1].toLowerCase()})`;
  const wordsPerMinute = reading.secondsThisSession > 0 ? (reading.wordsReadThisSession / reading.secondsThisSession) * 60 : null;
  tab.position = null;
  stopReading();
  showToast("Finished reading", [
    `${tab.name}${runName}: ${formatNumber(paragraphCount)} paragraph${paragraphCount === 1 ? "" : "s"}, ${formatNumber(totalWords)} words.`,
    reading.secondsThisSession > 0 ? ` This session: ${formatDuration(reading.secondsThisSession)}${wordsPerMinute ? `, ${Math.round(wordsPerMinute)} words per minute` : ""}.` : "",
  ].join(""));
}

let toastTimer = null;

function showToast(title, message) {
  clearTimeout(toastTimer);
  const previousToast = document.querySelector(".toast");
  if (previousToast) previousToast.remove();
  const toast = createElement("div", { className: "toast", role: "status" }, [createElement("strong", { text: title }), message]);
  document.body.append(toast);
  toastTimer = setTimeout(() => { toast.style.opacity = "0"; setTimeout(() => toast.remove(), 450); }, 6000);
}

/**
 * Continuous mode: the whole text, scrolled freely with the arrow keys, Page Up/Down, Space and the scroll wheel.
 * The place is remembered as the paragraph at the top of the window and how far into it.
 */
function renderContinuousView(tab) {
  if (state.editing && state.editing.tab === tab && state.editing.wholeFile) { renderWholeFileEditor(tab); return; }
  const contentColumn = element("content-column");
  if (!contentColumn) return;
  contentColumn.replaceChildren();
  const isMarkdown = tab.file.isMarkdown;
  // Books: only the current chapter is on the page (a whole book at once is slow).
  const sectionIndex = tab.isEpub ? Math.max(chapterAt(tab, tab.continuousPosition ? tab.continuousPosition.paragraph : 0), 0) : -1;
  const section = sectionIndex >= 0 ? tab.chapters[sectionIndex] : null;
  const firstIndex = section ? section.paragraph : 0;
  const lastIndex = section ? section.end : tab.fileParagraphs.length;
  const textColumn = createElement("div", { className: "reading-column continuous-column" },
    tab.fileParagraphs.slice(firstIndex, lastIndex).map((paragraphText, localIndex) =>
      createElement("div", { className: "continuous-paragraph rendered-text", "data-index": String(firstIndex + localIndex), html: renderParagraph(paragraphText, isMarkdown) })));
  if (section && tab.chapters[sectionIndex - 1]) {
    textColumn.prepend(createElement("button", { className: "small chapter-step chapter-step-back", text: `↑ ${tab.chapters[sectionIndex - 1].title}`,
      title: "The previous chapter (also Page Up or ← at the top)", onClick: () => goToSection(tab, sectionIndex - 1, true) }));
  }
  if (section && tab.chapters[sectionIndex + 1]) {
    textColumn.append(createElement("div", { className: "reading-end-note continuous-end" }, [
      createElement("div", { text: `End of “${section.title}”.` }),
      createElement("button", { className: "primary chapter-step", text: `Next: ${tab.chapters[sectionIndex + 1].title} ↓`,
        title: "Also Page Down, Space or → at the end", onClick: () => goToSection(tab, sectionIndex + 1, false) }),
    ]));
  } else {
    textColumn.append(createElement("div", { className: "reading-end-note continuous-end", text: section ? "The end of the book. Press P or Esc to stop reading." : "End of the text. Press P or Esc to stop reading." }));
  }
  const scroller = createElement("div", { className: "reading-scroll continuous-scroll" }, textColumn);
  const progressFill = createElement("div", { className: "reading-progress-fill" });
  const progressFacts = createElement("div", { className: "progress-facts" });
  const progressArea = createElement("div", { className: "progress-area" }, [
    createElement("div", { className: "auto-scroll-row" }, [buildAutoScrollControls(tab), createElement("div", { className: "reading-progress-track" }, progressFill)]),
    progressFacts,
  ]);
  contentColumn.append(createElement("div", { className: "reading-view" }, [scroller, progressArea]));
  renderStudyPanel();

  const paragraphElements = Array.from(textColumn.querySelectorAll(".continuous-paragraph"));
  const totalWords = tab.fileParagraphWords.reduce((sum, words) => sum + words, 0) || 1;
  const topPadding = () => parseFloat(getComputedStyle(scroller).paddingTop) || 0;

  const updatePlace = () => {
    const viewTop = scroller.scrollTop + topPadding();
    let localIndex = paragraphElements.findIndex(paragraphElement => paragraphElement.offsetTop + paragraphElement.offsetHeight > viewTop);
    if (localIndex < 0) localIndex = paragraphElements.length - 1;
    const paragraphElement = paragraphElements[localIndex];
    const paragraphIndex = firstIndex + localIndex;
    const offset = Math.min(Math.max((viewTop - paragraphElement.offsetTop) / (paragraphElement.offsetHeight || 1), 0), 1);
    const atEnd = !section && scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 2;
    tab.continuousPosition = { paragraph: paragraphIndex, offset: Math.round(offset * 10000) / 10000, paragraphCount: tab.fileParagraphs.length };
    const fraction = atEnd ? 1 : readingFraction(tab);
    const chapterIndex = chapterAt(tab, paragraphIndex);
    const chapterSelect = element("chapter-select");
    if (chapterSelect && chapterIndex >= 0 && chapterSelect.value !== String(chapterIndex)) chapterSelect.value = String(chapterIndex);
    const wordsLeft = Math.round(totalWords * (1 - fraction));
    progressFill.style.width = `${fraction * 100}%`;
    progressFacts.replaceChildren(
      createElement("span", {}, chapterIndex >= 0
        ? [createElement("strong", { text: tab.chapters[chapterIndex].title }), ` · ${Math.round(fraction * 100)}% of the book · ${formatNumber(wordsLeft)} words left`]
        : [createElement("strong", { text: `Paragraph ${paragraphIndex + 1} of ${tab.fileParagraphs.length}` }), ` · ${Math.round(fraction * 100)}% · ${formatNumber(wordsLeft)} words left`]),
      createElement("span", { className: "key-hints" }, [createElement("kbd", { text: "↑↓" }), " scroll · ", createElement("kbd", { text: "←→" }), " page · ",
        ...(tab.isEpub ? [] : [createElement("kbd", { text: "E" }), " edit · "]), createElement("kbd", { text: "P" }), " pause"]),
    );
  };
  let placeFrame = 0;
  let placeSaveTimer = null;
  scroller.addEventListener("scroll", () => {
    if (!placeFrame) placeFrame = requestAnimationFrame(() => { placeFrame = 0; updatePlace(); renderTabBarBadgeOnly(tab); });
    if (!placeSaveTimer) placeSaveTimer = setTimeout(() => { placeSaveTimer = null; scheduleSessionSave(); }, 500);
  });
  // Back to where the reading was (after the bar below has its text, so the text area has its final height).
  const savedPlace = tab.continuousPosition ? { ...tab.continuousPosition } : null;
  updatePlace();
  tab.continuousPosition = savedPlace;
  if (tab.continuousPosition && tab.continuousPosition.atSectionEnd) {
    scroller.scrollTop = scroller.scrollHeight;   // came back from the next chapter: its end
    delete tab.continuousPosition.atSectionEnd;
  } else if (tab.continuousPosition && tab.continuousPosition.paragraph === firstIndex && !tab.continuousPosition.offset) {
    scroller.scrollTop = 0;   // the start of a chapter: fully at the top (Page Up from here goes to the previous one)
  } else if (tab.continuousPosition && paragraphElements[tab.continuousPosition.paragraph - firstIndex]) {
    const paragraphElement = paragraphElements[tab.continuousPosition.paragraph - firstIndex];
    scroller.scrollTop = paragraphElement.offsetTop + tab.continuousPosition.offset * paragraphElement.offsetHeight - topPadding();
  }
  updatePlace();
  markSpellingIssues(tab);
}

/** Updates only the selected tab's percentage (cheap enough to do while scrolling). */
function renderTabBarBadgeOnly(tab) {
  const badge = document.querySelector(".clip-tab.selected .tab-badge:not(.problem)");
  if (badge) badge.textContent = `${Math.round(readingFraction(tab) * 100)}%`;
  else renderTabBar();
}

// ---------------------------------------------------------------- auto scroll (Continuous mode)

/**
 * Scrolls the text slowly and steadily from where it is, at a speed in lines per minute (so it fits any text size).
 * Scrolling yourself while it runs moves the place it goes on from. It waits while the Study panel is open,
 * goes on into the next chapter of a book, and stops at the end of a text or when the reading pauses.
 */
const autoScroll = { isRunning: false, frame: 0, lastTime: 0, position: null, writtenTop: 0, scroller: null, wheelUntil: 0 };
document.addEventListener("wheel", () => { autoScroll.wheelUntil = performance.now() + 250; }, { passive: true, capture: true });

function buildAutoScrollControls(tab) {
  const speedValue = createElement("span", { className: "auto-scroll-value", text: `${tab.autoScrollSpeed} lines/min` });
  const speedSlider = createElement("input", { type: "range", min: "2", max: "50", step: "1", value: String(Math.min(tab.autoScrollSpeed, 50)),
    title: "Auto scroll speed, in lines per minute", "aria-label": "Auto scroll speed" });
  const showFill = () => speedSlider.style.setProperty("--fill", `${((Number(speedSlider.value) - 2) / 48) * 100}%`);
  showFill();
  speedSlider.addEventListener("input", () => {
    showFill();
    tab.autoScrollSpeed = Number(speedSlider.value);
    state.configuration.lastAutoScrollSpeed = tab.autoScrollSpeed;
    speedValue.textContent = `${tab.autoScrollSpeed} lines/min`;
    scheduleSessionSave();
  });
  speedSlider.addEventListener("change", () => speedSlider.blur());   // the keys go back to the reading
  return createElement("div", { className: "auto-scroll-controls slider-field" }, [
    createElement("button", { id: "auto-scroll-button", className: "small" + (autoScroll.isRunning ? " running" : ""), text: autoScroll.isRunning ? "❚❚ Stop scrolling" : "▶ Auto scroll",
      title: "Scroll the text slowly by itself (A)", disabled: Boolean(state.study), onClick: toggleAutoScroll }),
    speedSlider,
    speedValue,
  ]);
}

function updateAutoScrollButton() {
  const button = element("auto-scroll-button");
  if (!button) return;
  button.textContent = autoScroll.isRunning ? "❚❚ Stop scrolling" : "▶ Auto scroll";
  button.classList.toggle("running", autoScroll.isRunning);
  button.disabled = Boolean(state.study);   // auto scroll waits while the Study panel is open
}

function toggleAutoScroll() {
  if (state.study) return;   // greyed out while the Study panel is open
  if (autoScroll.isRunning) stopAutoScroll(); else startAutoScroll();
}

function startAutoScroll() {
  const tab = selectedTab();
  if (!state.isReading || !isContinuous(tab) || state.editing) return;
  autoScroll.isRunning = true;
  autoScroll.lastTime = 0;
  autoScroll.position = null;
  updateAutoScrollButton();
  cancelAnimationFrame(autoScroll.frame);
  autoScroll.frame = requestAnimationFrame(autoScrollStep);
}

/**
 * The browser scrolls by whole pixels only, so a slow scroll would move in visible one-pixel jumps. Auto scroll
 * therefore scrolls by whole pixels and shifts the text by the leftover fraction of a pixel, so it moves smoothly.
 */
function setAutoScrollFraction(scroller, fraction) {
  const column = scroller && scroller.querySelector(".continuous-column");
  if (!column) return;
  column.classList.toggle("auto-scrolling", autoScroll.isRunning);
  column.style.transform = fraction ? `translateY(${(-fraction).toFixed(3)}px)` : "";
}

function stopAutoScroll() {
  autoScroll.isRunning = false;
  setAutoScrollFraction(document.querySelector(".continuous-scroll"), 0);
  cancelAnimationFrame(autoScroll.frame);
  autoScroll.frame = 0;
  updateAutoScrollButton();
}

function autoScrollStep(now) {
  autoScroll.frame = 0;
  if (!autoScroll.isRunning) return;
  const tab = selectedTab();
  const scroller = document.querySelector(".continuous-scroll");
  if (!state.isReading || !tab || !isContinuous(tab) || state.editing || !scroller) { stopAutoScroll(); return; }
  if (state.study) {   // reading a word in the Study panel: wait
    setAutoScrollFraction(scroller, 0);
    autoScroll.position = null;
    autoScroll.lastTime = 0;
    autoScroll.frame = requestAnimationFrame(autoScrollStep);
    return;
  }
  // A key glide or the wheel/trackpad is moving the text: wait for it, then go on from where it stopped
  // (two movers would fight, and writing the place would cut the browser's own wheel animation short).
  if ((keyScroll.frame && keyScroll.scroller === scroller) || now < autoScroll.wheelUntil) {
    setAutoScrollFraction(scroller, 0);
    autoScroll.position = null;
    autoScroll.lastTime = now;
    autoScroll.frame = requestAnimationFrame(autoScrollStep);
    return;
  }
  // A new chapter, or scrolled by hand (even a little): go on from where the text is now.
  if (autoScroll.scroller !== scroller || autoScroll.position === null || Math.abs(scroller.scrollTop - autoScroll.writtenTop) > 1) {
    autoScroll.scroller = scroller;
    autoScroll.position = scroller.scrollTop;
    setAutoScrollFraction(scroller, 0);
  }
  const seconds = autoScroll.lastTime ? Math.min(now - autoScroll.lastTime, 100) / 1000 : 0;
  autoScroll.lastTime = now;
  const lineHeight = (parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--reading-size")) || 30) * 1.5;
  const maxTop = scroller.scrollHeight - scroller.clientHeight;
  if (autoScroll.position >= maxTop - 1) {
    if (tab.isEpub && tab.continuousPosition) {
      const sectionIndex = chapterAt(tab, tab.continuousPosition.paragraph);
      if (tab.chapters[sectionIndex + 1]) {
        goToSection(tab, sectionIndex + 1, false);
        autoScroll.position = null;
        autoScroll.frame = requestAnimationFrame(autoScrollStep);
        return;
      }
    }
    stopAutoScroll();
    setStatus("Auto scroll reached the end.");
    return;
  }
  autoScroll.position = Math.min(autoScroll.position + (tab.autoScrollSpeed || 20) * lineHeight / 60 * seconds, maxTop);
  scroller.scrollTop = Math.floor(autoScroll.position);
  autoScroll.writtenTop = scroller.scrollTop;   // as the browser rounded it
  setAutoScrollFraction(scroller, Math.max(0, Math.min(autoScroll.position - autoScroll.writtenTop, 1)));
  autoScroll.frame = requestAnimationFrame(autoScrollStep);
}

/** Scrolls the continuous text: by a few lines, by a page, or to the start or end. */
/**
 * Smooth scrolling for the keys. Each key press moves a target; every frame the text glides a part of the way there.
 * Held keys (which repeat ~30 times a second) keep moving the target, so the text glides on steadily instead of
 * restarting an animation on every repeat. Scrolling with the wheel or trackpad takes over at once.
 */
const keyScroll = { scroller: null, target: 0, lastTop: 0, frame: 0, lastTime: 0 };

function glideContinuous(scroller, distance) {
  const maxTop = scroller.scrollHeight - scroller.clientHeight;
  const isGliding = keyScroll.frame && keyScroll.scroller === scroller && Math.abs(scroller.scrollTop - keyScroll.lastTop) <= 2;
  keyScroll.scroller = scroller;
  keyScroll.target = Math.min(Math.max((isGliding ? keyScroll.target : scroller.scrollTop) + distance, 0), maxTop);
  keyScroll.lastTop = scroller.scrollTop;
  if (keyScroll.frame) return;
  keyScroll.lastTime = 0;   // the first step counts as one frame (a frame's time stamp can be from before the key press)
  const step = now => {
    keyScroll.frame = 0;
    if (!scroller.isConnected || Math.abs(scroller.scrollTop - keyScroll.lastTop) > 2) return;   // gone, or the wheel took over
    const remaining = keyScroll.target - scroller.scrollTop;
    if (Math.abs(remaining) < 1) { scroller.scrollTop = keyScroll.target; return; }
    // Time-based: at 1× the text covers 20% of the remaining distance per 1/60 s, at any frame rate.
    const sixtiethsOfASecond = keyScroll.lastTime ? Math.min(Math.max(now - keyScroll.lastTime, 1), 50) / (1000 / 60) : 1;
    keyScroll.lastTime = now;
    const speed = (selectedTab() && selectedTab().scrollSpeed) || 1;
    const move = remaining * (1 - Math.pow(0.8, sixtiethsOfASecond * speed));
    scroller.scrollTop += Math.abs(move) < 1 ? Math.sign(remaining) : move;
    keyScroll.lastTop = scroller.scrollTop;
    keyScroll.frame = requestAnimationFrame(step);
  };
  keyScroll.frame = requestAnimationFrame(step);
}

function scrollContinuous(how, isRepeat = false) {
  const scroller = document.querySelector(".continuous-scroll");
  const tab = selectedTab();
  if (!scroller || !tab) return;
  // Books: past the end (or start) of a chapter, a fresh key press goes on to the next (or previous) one.
  if (tab.isEpub && !isRepeat && tab.continuousPosition) {
    const sectionIndex = chapterAt(tab, tab.continuousPosition.paragraph);
    const atBottom = scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 2;
    const atTop = scroller.scrollTop <= 1;
    if ((how === "pageDown" || how === "lineDown") && atBottom && tab.chapters[sectionIndex + 1]) { goToSection(tab, sectionIndex + 1, false); return; }
    if ((how === "pageUp" || how === "lineUp") && atTop && tab.chapters[sectionIndex - 1]) { goToSection(tab, sectionIndex - 1, true); return; }
  }
  const lineHeight = (parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--reading-size")) || 30) * 1.5;
  const page = scroller.clientHeight * 0.85 * (tab.pageScroll || 100) / 100;
  if (how === "start" || how === "end") {
    // Home and End jump; gliding a whole text would take long.
    cancelAnimationFrame(keyScroll.frame);
    keyScroll.frame = 0;
    scroller.scrollTop = how === "start" ? 0 : scroller.scrollHeight;
    return;
  }
  const distances = { lineDown: lineHeight * 2, lineUp: -lineHeight * 2, pageDown: page, pageUp: -page };
  glideContinuous(scroller, distances[how]);
}

function renderReadingView(tab) {
  if (isContinuous(tab)) { renderContinuousView(tab); return; }
  const contentColumn = element("content-column");
  if (!contentColumn) return;
  contentColumn.replaceChildren();
  const position = tab.position;
  const paragraphIndex = position.orderList[position.index];
  const nextParagraphIndex = position.orderList[position.index + 1];
  const isMarkdown = tab.file.isMarkdown;

  const totalWords = wordsInList(tab, position.orderList);
  const wordsBefore = wordsInList(tab, position.orderList.slice(0, position.index));
  const currentDifficulty = paragraphDifficulty(tab, paragraphIndex);
  const wordsLeft = totalWords - wordsBefore;
  const recentSpeed = recentWordsPerMinute();
  const speedForEstimate = recentSpeed || expectedWordsPerMinute();
  const secondsLeft = wordsLeft / speedForEstimate * 60;

  const currentBlock = state.editing && state.editing.tab === tab
    ? buildEditor()
    : createElement("div", { className: "current-paragraph rendered-text", html: renderParagraph(tab.paragraphs[paragraphIndex], isMarkdown) });
  const nextBlock = nextParagraphIndex !== undefined
    ? createElement("div", { className: "next-paragraph rendered-text" }, [createElement("span", { className: "next-label", text: "Next" }), createElement("span", { html: renderParagraph(tab.paragraphs[nextParagraphIndex], isMarkdown) })])
    : createElement("div", { className: "reading-end-note", text: "Last paragraph. Press Space to finish." });
  // Centered: the current paragraph sits in the middle of the window (rows: space, paragraph, space with the preview).
  const isCentered = tab.textPosition !== "top";
  const readingScroll = createElement("div", { className: "reading-scroll" + (isCentered ? " centered-scroll" : "") },
    createElement("div", { className: "reading-column" + (isCentered ? " centered-column" : "") }, isCentered
      ? [createElement("div", { className: "centered-space" }), currentBlock, createElement("div", { className: "centered-below" }, nextBlock)]
      : [currentBlock, nextBlock]));
  const progressArea = createElement("div", { className: "progress-area" }, [
    tab.readingProblem ? createElement("div", { className: "inline-warning", style: "margin:0 0 10px" },
      `${tab.readingProblem.message} You can keep reading: the text stays loaded until you pause.`) : null,
    createElement("div", { className: "difficulty-row" }, [
      createElement("span", { className: "difficulty-label", text: "Difficulty" }),
      ...[1, 2, 3].map(difficulty => createElement("button", {
        className: `difficulty-chip difficulty-${difficulty}` + (currentDifficulty === difficulty ? " active" : ""),
        title: currentDifficulty === difficulty ? `Press ${difficulty} again to clear` : `Rate this paragraph ${DIFFICULTY_NAMES[difficulty].toLowerCase()} (${difficulty})`,
        onClick: () => rateCurrentParagraph(difficulty),
      }, [createElement("kbd", { text: String(difficulty) }), " ", DIFFICULTY_NAMES[difficulty]])),
      currentDifficulty ? null : createElement("span", { className: "difficulty-unset", text: "Not set" }),
    ]),
    createElement("div", { className: "reading-progress-track" }, createElement("div", { className: "reading-progress-fill", style: `width:${(wordsBefore / (totalWords || 1)) * 100}%` })),
    createElement("div", { className: "progress-facts" }, [
      createElement("span", {}, [createElement("strong", { text: `Paragraph ${position.index + 1} of ${position.orderList.length}` }), ` · ${Math.round((wordsBefore / (totalWords || 1)) * 100)}% · ${formatNumber(wordsLeft)} words left`]),
      createElement("span", { title: recentSpeed ? "Based on your last three paragraphs" : "Based on your speed last time, until you've read a paragraph" }, [
        createElement("strong", { text: `About ${formatDuration(secondsLeft)} left` }),
        ` · ${Math.round(speedForEstimate)} words/min${recentSpeed ? ` (last ${Math.min(PARAGRAPHS_FOR_SPEED, reading.records.length)} paragraph${Math.min(PARAGRAPHS_FOR_SPEED, reading.records.length) === 1 ? "" : "s"})` : " (last time)"}`,
      ]),
      createElement("span", { className: "key-hints" }, [createElement("kbd", { text: "Space" }), createElement("kbd", { text: "↓" }), " next · ", createElement("kbd", { text: "⌫" }), createElement("kbd", { text: "↑" }), " back · ", createElement("kbd", { text: "1–3" }), " rate · ", createElement("kbd", { text: "E" }), " edit · ", createElement("kbd", { text: "P" }), " pause"]),
    ]),
  ]);
  contentColumn.append(createElement("div", { className: "reading-view" }, [readingScroll, progressArea]));
  renderStudyPanel();
  readingScroll.scrollTop = 0;
  markSpellingIssues(tab);
  const editor = contentColumn.querySelector(".paragraph-editor");
  if (editor) { fitEditorHeight(editor); editor.focus(); }
}

// ---------------------------------------------------------------- noticing moved, deleted, returned or edited files

let isCheckingFiles = false;

async function checkFiles() {
  const tabsToCheck = state.tabs.filter(tab => tab.path && tab.status !== "loading" && tab.status !== "closed");
  if (!tabsToCheck.length || isCheckingFiles) return;
  isCheckingFiles = true;
  try {
    const results = (await callApi("/api/check-texts", { files: tabsToCheck.map(tab => ({ tabId: tab.id, path: tab.path, modifiedTime: tab.file ? tab.file.modifiedTime : null })) })).results;
    let anythingChanged = false;
    for (const tab of tabsToCheck) {
      const result = results[tab.id];
      if (state.editing && state.editing.tab === tab) continue;   // looked at again after the edit
      if (result && result.unchanged && tab.readingProblem) { tab.readingProblem = null; anythingChanged = true; continue; }
      if (!result || result.unchanged) continue;
      anythingChanged = true;
      const isBeingRead = state.isReading && tab.id === state.selectedTabId;
      if ((result.inputMissing || result.error) && isBeingRead) {
        // The text is already loaded: keep reading it, and show the problem once the reading pauses or ends.
        tab.readingProblem = result.inputMissing
          ? { status: "missing", message: "File missing. " + (result.reason || ""), reason: result.reason || "" }
          : { status: "error", message: result.error };
        continue;
      }
      if (result.inputMissing) { tab.status = "missing"; tab.missingReason = result.reason || ""; tab.file = null; }
      else if (result.error) { tab.status = "error"; tab.errorMessage = result.error; tab.file = null; }
      else if (result.file) applyFileToTab(tab, result.file);
      if (tab.id === state.selectedTabId && state.isReading && (tab.status !== "ready" || (!isContinuous(tab) && !tab.position))) stopReading();
    }
    if (anythingChanged) {
      renderTabBar();
      if (!state.isReading) renderSelectedTab();
      else { const tab = selectedTab(); if (tab) renderReadingView(tab); }
    }
  } catch (requestError) {
    // Tried again on the next focus.
  } finally {
    isCheckingFiles = false;
  }
}

// ---------------------------------------------------------------- hiding the controls and fullscreen

function setUiHidden(shouldHide) {
  state.uiHidden = shouldHide;
  document.body.classList.toggle("ui-hidden", shouldHide);
  element("toggle-ui-button").textContent = shouldHide ? "Show UI" : "Hide UI";
  placePlayButton();
}

/** With the controls hidden, Play sits centered in the top bar; otherwise it's the first of the controls on the right. */
function placePlayButton() {
  const playButton = element("play-button");
  if (state.uiHidden) document.querySelector(".header-center").append(playButton);
  else document.querySelector(".header-right").prepend(playButton);
}
placePlayButton();

function updateFullscreenButton() {
  element("fullscreen-button").textContent = state.isFullscreen ? "Exit fullscreen" : "Fullscreen";
}

async function setFullscreen(shouldBeFullscreen) {
  if (shouldBeFullscreen === state.isFullscreen) return;
  if (shouldBeFullscreen) state.uiHiddenBeforeFullscreen = state.uiHidden;
  try {
    if (state.hasNativeWindow) await callApi("/api/fullscreen", {});
    else if (shouldBeFullscreen) await document.documentElement.requestFullscreen();
    else if (document.fullscreenElement) await document.exitFullscreen();
  } catch (fullscreenError) {
    setStatus("Fullscreen is not available here: " + fullscreenError.message, true);
    return;
  }
  state.isFullscreen = shouldBeFullscreen;
  setUiHidden(shouldBeFullscreen ? true : state.uiHiddenBeforeFullscreen);
  updateFullscreenButton();
}

document.addEventListener("fullscreenchange", () => {
  if (!state.hasNativeWindow && !document.fullscreenElement && state.isFullscreen) {
    state.isFullscreen = false;
    setUiHidden(state.uiHiddenBeforeFullscreen);
    updateFullscreenButton();
  }
});
let resizeCheckTimer = null;
window.addEventListener("resize", () => {
  if (!state.hasNativeWindow) return;
  clearTimeout(resizeCheckTimer);
  resizeCheckTimer = setTimeout(() => {
    const fillsScreen = window.innerWidth >= screen.width - 1 && window.innerHeight >= screen.height - 1;
    if (state.isFullscreen && !fillsScreen) { state.isFullscreen = false; setUiHidden(state.uiHiddenBeforeFullscreen); updateFullscreenButton(); }
    else if (!state.isFullscreen && fillsScreen) { state.isFullscreen = true; state.uiHiddenBeforeFullscreen = state.uiHidden; updateFullscreenButton(); }
  }, 900);
});

// ---------------------------------------------------------------- keyboard

document.addEventListener("keydown", keyboardEvent => {
  if (activeDialog) {
    // A question is open: only Esc (cancel) and Enter (confirm) do something.
    if (keyboardEvent.key === "Escape") { keyboardEvent.preventDefault(); activeDialog.finish(false); }
    else if (keyboardEvent.key === "Enter") { keyboardEvent.preventDefault(); activeDialog.finish(true); }
    else if (keyboardEvent.key !== "Tab") keyboardEvent.preventDefault();
    return;
  }
  const isTyping = keyboardEvent.target.closest && keyboardEvent.target.closest("input:not([type=range]), select, textarea");
  const isParagraphKey = [" ", "Backspace"].includes(keyboardEvent.key) || (state.isReading && keyboardEvent.key.startsWith("Arrow"));
  if (keyboardEvent.target.matches && keyboardEvent.target.matches("input[type=range]") && isParagraphKey) keyboardEvent.target.blur();
  if (isTyping || keyboardEvent.metaKey || keyboardEvent.ctrlKey || keyboardEvent.altKey) return;
  const key = keyboardEvent.key;
  if (key === "p" || key === "P") { keyboardEvent.preventDefault(); if (state.isReading) stopReading(); else startReading(); return; }
  if (state.isReading && isContinuous(selectedTab())) {
    const continuousKeys = { ArrowDown: "lineDown", ArrowUp: "lineUp", PageDown: "pageDown", PageUp: "pageUp", ArrowRight: "pageDown", ArrowLeft: "pageUp", Home: "start", End: "end" };
    if (key in continuousKeys) { keyboardEvent.preventDefault(); scrollContinuous(continuousKeys[key], keyboardEvent.repeat); return; }
    if (key === " ") { keyboardEvent.preventDefault(); scrollContinuous(keyboardEvent.shiftKey ? "pageUp" : "pageDown", keyboardEvent.repeat); return; }
    if (key === "e" || key === "E") { keyboardEvent.preventDefault(); startEditing(); return; }
    if ((key === "a" || key === "A") && !keyboardEvent.repeat) { keyboardEvent.preventDefault(); toggleAutoScroll(); return; }
    if (["1", "2", "3", "Backspace"].includes(key)) {
      keyboardEvent.preventDefault();
      if (key !== "Backspace") setStatus("Rating works in Chunked mode.");
      return;
    }
  }
  // Chunked: Space, ↓ and → go to the next paragraph; Backspace, ↑ and ← to the previous one.
  if ((key === " " || key === "ArrowDown" || key === "ArrowRight") && state.isReading) { keyboardEvent.preventDefault(); if (!keyboardEvent.repeat) goToNextParagraph(); }
  else if ((key === "e" || key === "E") && state.isReading) { keyboardEvent.preventDefault(); startEditing(); }
  else if ((key === "Backspace" || key === "ArrowUp" || key === "ArrowLeft") && state.isReading) { keyboardEvent.preventDefault(); goToPreviousParagraph(); }
  else if ((key === "1" || key === "2" || key === "3") && state.isReading) { keyboardEvent.preventDefault(); if (!keyboardEvent.repeat) rateCurrentParagraph(Number(key)); }
  else if (key === "f" || key === "F") { keyboardEvent.preventDefault(); setFullscreen(!state.isFullscreen); }
  else if (key === "h" || key === "H") { keyboardEvent.preventDefault(); setUiHidden(!state.uiHidden); }
  else if (key === "Escape") {
    if (state.study) { keyboardEvent.preventDefault(); closeStudy(); }
    else if (state.isFullscreen) { keyboardEvent.preventDefault(); setFullscreen(false); }
    else if (state.isReading) { keyboardEvent.preventDefault(); stopReading(); }
  }
});
// Space on a focused button would also click it; while reading, Space only means "next paragraph".
document.addEventListener("keyup", keyboardEvent => { if (keyboardEvent.key === " " && state.isReading) keyboardEvent.preventDefault(); }, true);

// ---------------------------------------------------------------- resizable settings column

const SETTINGS_WIDTH_STORAGE_KEY = "voiceOfAmaredon.settingsWidth";
const DEFAULT_SETTINGS_WIDTH = 320;
const MINIMUM_SETTINGS_WIDTH = 260;

function applySettingsWidth(requestedWidth, saveWidth) {
  const maximumWidth = Math.max(MINIMUM_SETTINGS_WIDTH, Math.round(window.innerWidth * 0.5));
  const settingsWidth = Math.round(Math.min(Math.max(requestedWidth, MINIMUM_SETTINGS_WIDTH), maximumWidth));
  document.documentElement.style.setProperty("--settings-width", settingsWidth + "px");
  if (saveWidth) { try { localStorage.setItem(SETTINGS_WIDTH_STORAGE_KEY, String(settingsWidth)); } catch (storageError) { /* ignore */ } }
  return settingsWidth;
}

let currentSettingsWidth = DEFAULT_SETTINGS_WIDTH;
try { currentSettingsWidth = Number(localStorage.getItem(SETTINGS_WIDTH_STORAGE_KEY)) || DEFAULT_SETTINGS_WIDTH; } catch (storageError) { /* ignore */ }
currentSettingsWidth = applySettingsWidth(currentSettingsWidth, false);
window.addEventListener("resize", () => { currentSettingsWidth = applySettingsWidth(currentSettingsWidth, false); });

function setUpColumnResizer(resizer, settingsColumn) {
  let dragStartPointerX = 0;
  let dragStartWidth = 0;
  resizer.addEventListener("pointerdown", pointerEvent => {
    if (pointerEvent.button !== 0) return;
    pointerEvent.preventDefault();
    resizer.setPointerCapture(pointerEvent.pointerId);
    dragStartPointerX = pointerEvent.clientX;
    dragStartWidth = settingsColumn.getBoundingClientRect().width;
    document.body.classList.add("resizing-column");
  });
  resizer.addEventListener("pointermove", pointerEvent => {
    if (!resizer.hasPointerCapture(pointerEvent.pointerId)) return;
    currentSettingsWidth = applySettingsWidth(dragStartWidth + (pointerEvent.clientX - dragStartPointerX), false);
  });
  const finishDragging = pointerEvent => {
    if (!resizer.hasPointerCapture(pointerEvent.pointerId)) return;
    resizer.releasePointerCapture(pointerEvent.pointerId);
    document.body.classList.remove("resizing-column");
    currentSettingsWidth = applySettingsWidth(currentSettingsWidth, true);
  };
  resizer.addEventListener("pointerup", finishDragging);
  resizer.addEventListener("pointercancel", finishDragging);
  resizer.addEventListener("dblclick", () => { currentSettingsWidth = applySettingsWidth(DEFAULT_SETTINGS_WIDTH, true); });
}

// ---------------------------------------------------------------- startup

async function quitApplication() {
  if (state.editing && !(await finishEditing())) return;   // save the edit first; if that fails, stay
  if (state.isReading) stopReading();
  await saveSessionNow();
  try { await callApi("/api/quit", {}); } catch (requestError) { /* ignore */ }
  document.body.replaceChildren(createElement("div", { className: "empty-state", style: "padding-top:120px" }, [
    createElement("p", { text: "Voice of Amaredon has stopped. You can close this tab." }),
  ]));
}

function startHeartbeat() {
  const banner = element("disconnected-banner");
  setInterval(async () => {
    try { await callApi("/api/heartbeat", {}); banner.style.display = "none"; }
    catch (requestError) { banner.style.display = "block"; }
  }, 20000);
}

element("ui-font-select").addEventListener("change", changeEvent => {
  state.configuration.uiFont = changeEvent.target.value;
  applyFonts();
  saveSessionNow();
});
element("reader-font-select").addEventListener("change", changeEvent => {
  state.configuration.readerFont = changeEvent.target.value;
  applyFonts();
  saveSessionNow();
});
element("sync-font-button").addEventListener("click", () => {
  // Turning Sync off keeps the font the reading text has now (the window's font), so nothing jumps.
  if (state.configuration.syncReaderFont) state.configuration.readerFont = state.configuration.uiFont;
  state.configuration.syncReaderFont = !state.configuration.syncReaderFont;
  applyFonts();
  saveSessionNow();
});
element("theme-select").addEventListener("change", changeEvent => {
  state.configuration.theme = applyTheme(changeEvent.target.value);
  saveSessionNow();
});
element("play-button").addEventListener("click", () => { if (state.isReading) stopReading(); else startReading(); });
element("toggle-ui-button").addEventListener("click", () => setUiHidden(!state.uiHidden));
element("fullscreen-button").addEventListener("click", () => setFullscreen(!state.isFullscreen));
element("quit-button").addEventListener("click", quitApplication);
window.addEventListener("focus", checkFiles);
// After choosing in a dropdown, give the keys back to the reading (P, Space, ...).
document.addEventListener("change", changeEvent => { if (changeEvent.target.matches && changeEvent.target.matches("select")) changeEvent.target.blur(); });
// Buttons shouldn't keep the keyboard focus, so Space and Backspace always reach the reading.
document.addEventListener("click", clickEvent => { if (clickEvent.target.closest && clickEvent.target.closest("button")) clickEvent.target.closest("button").blur(); });

(async function initialize() {
  try {
    const response = await callApi("/api/state");
    state.configuration = response.configuration;
    state.hasNativeWindow = response.hasNativeWindow;
    // In the app's own window, closing the window quits; the Quit button is only needed in a browser tab.
    if (state.hasNativeWindow) element("quit-button").style.display = "none";
    state.configuration.theme = applyTheme(state.configuration.theme);
    applyFonts();
    loadFontChoices();
    element("spell-check-button").setAttribute("aria-pressed", String(state.configuration.spellCheck !== false));
    state.projects = (state.configuration.projects || []).map(createTab);
    state.tabs = (state.configuration.openProjectIds || []).map(identifier => state.projects.find(project => project.id === identifier)).filter(Boolean);
    state.selectedTabId = state.configuration.selectedProjectId || null;
    renderTabBar();
    renderSelectedTab();
    await Promise.all(state.tabs.map(loadTab));
    setStatus("");
    startHeartbeat();
  } catch (requestError) {
    setStatus("Could not load: " + requestError.message, true);
  }
})();
</script>
</body>
</html>
"""


# --------------------------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------------------------

def main():
    restart_natively_if_running_under_rosetta()
    use_private_python_environment()
    argument_parser = argparse.ArgumentParser(description="Read .md and .txt files one paragraph at a time.")
    argument_parser.add_argument("--install", action="store_true", help=f"Create '{APPLICATION_NAME}.app' and open it.")
    argument_parser.add_argument("--install-directory", default="~/Applications", help="Where to put the app (default: ~/Applications).")
    argument_parser.add_argument("--no-open", action="store_true", help="With --install: do not open the app afterwards.")
    argument_parser.add_argument("--browser", action="store_true", help="Use a browser tab instead of the app's own window.")
    argument_parser.add_argument("--no-browser", action="store_true", help="With --browser: start the server without opening a tab.")
    argument_parser.add_argument("--port", type=int, default=0, help=f"Port for the local server (default: {PREFERRED_PORT_NUMBER}, or any free port).")
    parsed_arguments = argument_parser.parse_args()

    if parsed_arguments.install:
        install_application_bundle(parsed_arguments.install_directory, not parsed_arguments.no_open)
    else:
        use_native_window = not (parsed_arguments.browser or parsed_arguments.no_browser)
        run_application(use_native_window, not parsed_arguments.no_browser, parsed_arguments.port)


if __name__ == "__main__":
    main()
