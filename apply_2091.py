#!/usr/bin/env python3
"""
Rewrites the Firefox Pause project for Geometry Dash 2.2091 / Geode v6.
Run it from inside your project folder (the one with mod.json in it):

    python3 apply_2091.py

It overwrites: mod.json, CMakeLists.txt, src/main.cpp, .github/workflows/build.yml
It does NOT touch the helper/ folder or your git history.
"""
import os, sys

if not os.path.exists("mod.json") or not os.path.isdir("src"):
    sys.exit("Run this from your project folder (it should contain mod.json and src/).")

FILES = {
    'mod.json': r'''{
	"geode": "6.1.0",
	"gd": {
		"win": "2.2091"
	},
	"id": "yourname.firefox-pause",
	"name": "Firefox Pause",
	"version": "v1.1.0",
	"developer": "yourname",
	"description": "Pauses Firefox media when you pass a chosen percent in a level.",
	"settings": {
		"enabled": {
			"type": "bool",
			"name": "Enabled",
			"default": true
		},
		"toggle-keybind": {
			"type": "keybind",
			"name": "Toggle keybind",
			"description": "Press this key to turn Firefox Pause on or off while playing.",
			"default": "F8",
			"category": "gameplay"
		},
		"practice-enabled": {
			"type": "bool",
			"name": "Enable in practice mode",
			"description": "If off, Firefox is never paused while you're in practice mode.",
			"default": true
		},
		"percent": {
			"type": "int",
			"name": "Pause at percent - from the start (current level)",
			"description": "Percent at which Firefox pauses when you play this level from the beginning. Remembered separately for each level.",
			"default": 50,
			"min": 1,
			"max": 100,
			"control": { "slider": true, "input": true }
		},
		"startpos-percent": {
			"type": "int",
			"name": "Pause at percent - from a Start Pos (current level)",
			"description": "Percent at which Firefox pauses when you start the level from a Start Pos instead of from the beginning. Remembered separately for each level.",
			"default": 50,
			"min": 1,
			"max": 100,
			"control": { "slider": true, "input": true }
		},
		"default-percent": {
			"type": "int",
			"name": "Default percent (new levels)",
			"description": "Used for levels you haven't set a percent for yet (both normal and Start Pos).",
			"default": 50,
			"min": 1,
			"max": 100,
			"control": { "slider": true, "input": true }
		},
		"resume-on-death": {
			"type": "bool",
			"name": "Resume on death/restart",
			"default": true
		},
		"resume-on-exit": {
			"type": "bool",
			"name": "Resume on level exit/complete",
			"default": true
		},
		"port": {
			"type": "int",
			"name": "Helper UDP port",
			"description": "Must match the port used by the Linux helper script.",
			"default": 48620,
			"min": 1024,
			"max": 65535
		}
	}
}
''',
    'CMakeLists.txt': r'''cmake_minimum_required(VERSION 3.21)
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_OSX_ARCHITECTURES "arm64;x86_64")
set(CMAKE_CXX_VISIBILITY_PRESET hidden)

project(FirefoxPause VERSION 1.1.0)

file(GLOB SOURCES src/*.cpp)
add_library(${PROJECT_NAME} SHARED ${SOURCES})

if (NOT DEFINED ENV{GEODE_SDK})
	message(FATAL_ERROR "Unable to find Geode SDK! Please define GEODE_SDK environment variable.")
endif()

# Lets clang build against a newer MSVC STL than it expects (CI runner quirk)
add_compile_definitions(_ALLOW_COMPILER_AND_STL_VERSION_MISMATCH)

add_subdirectory($ENV{GEODE_SDK} ${CMAKE_CURRENT_BINARY_DIR}/geode)

if (WIN32)
	target_link_libraries(${PROJECT_NAME} ws2_32)
endif()

setup_geode_mod(${PROJECT_NAME})
''',
    'src/main.cpp': r'''#include <Geode/Geode.hpp>
#include <Geode/modify/PlayLayer.hpp>
#include <Geode/modify/PauseLayer.hpp>
#include <Geode/loader/GameEvent.hpp>
#include <Geode/loader/SettingV3.hpp>
#include <Geode/ui/GeodeUI.hpp>

// Geode's precompiled header already includes windows.h, which pulls in the
// old winsock.h. Using winsock2.h on top of that causes redefinition errors,
// so stick to the winsock 1.1 API (socket/sendto/WSAStartup all exist there).
#include <winsock.h>

using namespace geode::prelude;

// Fire-and-forget UDP message to the native Linux helper on localhost.
static void sendCommand(char const* cmd) {
	static bool wsaReady = false;
	if (!wsaReady) {
		WSADATA data;
		if (WSAStartup(MAKEWORD(2, 2), &data) != 0) {
			log::warn("WSAStartup failed");
			return;
		}
		wsaReady = true;
	}

	SOCKET sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
	if (sock == INVALID_SOCKET) return;

	sockaddr_in addr{};
	addr.sin_family = AF_INET;
	addr.sin_port = htons(static_cast<u_short>(Mod::get()->getSettingValue<int64_t>("port")));
	addr.sin_addr.s_addr = inet_addr("127.0.0.1");

	sendto(sock, cmd, static_cast<int>(strlen(cmd)), 0,
	       reinterpret_cast<sockaddr*>(&addr), sizeof(addr));
	closesocket(sock);
}

// Flip the "enabled" setting (used by the keybind)
static void toggleFirefoxPause() {
	auto mod = Mod::get();
	bool nowEnabled = !mod->getSettingValue<bool>("enabled");
	mod->setSettingValue<bool>("enabled", nowEnabled);

	if (!nowEnabled) {
		// helper only resumes players it paused itself, so this is safe
		sendCommand("play");
	}

	Notification::create(
		nowEnabled ? "Firefox Pause: ON" : "Firefox Pause: OFF",
		nowEnabled ? NotificationIcon::Success : NotificationIcon::Warning,
		1.0f
	)->show();
}

// ---- per-level percent ----
// Key that identifies a level: its online ID, or its name for local/editor levels.
static std::string levelKeyFor(GJGameLevel* level) {
	if (!level) return "";
	int id = level->m_levelID.value();
	if (id > 0) return fmt::format("id-{}", id);
	return fmt::format("local-{}", std::string(level->m_levelName));
}

// Last values we wrote into the settings ourselves (so we don't mistake our
// own change for the user editing them).
static int64_t s_lastApplied = -1;
static int64_t s_lastAppliedStartPos = -1;

// Load this level's saved value (or the default) into one setting.
static void applyOne(GJGameLevel* level, char const* setting, char const* savedPrefix, int64_t& lastApplied) {
	auto mod = Mod::get();
	int64_t value = mod->getSettingValue<int64_t>("default-percent");

	auto key = levelKeyFor(level);
	if (!key.empty()) {
		int64_t saved = mod->getSavedValue<int64_t>(std::string(savedPrefix) + key, -1);
		if (saved >= 1 && saved <= 100) value = saved;
	}

	lastApplied = value;
	if (mod->getSettingValue<int64_t>(setting) != value) {
		mod->setSettingValue<int64_t>(setting, value);
	}
}

// Load this level's saved percents (normal + start pos) into the settings.
static void applyPercentForLevel(GJGameLevel* level) {
	applyOne(level, "percent", "level-percent-", s_lastApplied);
	applyOne(level, "startpos-percent", "level-startpos-percent-", s_lastAppliedStartPos);
}

class $modify(FirefoxPausePlayLayer, PlayLayer) {
	struct Fields {
		bool m_sentPause = false;
	};

	void setupHasCompleted() {
		PlayLayer::setupHasCompleted();
		applyPercentForLevel(m_level);
	}

	void resumeIfNeeded(char const* settingKey) {
		if (!m_fields->m_sentPause) return;
		m_fields->m_sentPause = false;
		if (Mod::get()->getSettingValue<bool>(settingKey)) {
			sendCommand("play");
		}
	}

	void postUpdate(float dt) {
		PlayLayer::postUpdate(dt);

		auto mod = Mod::get();
		if (!mod->getSettingValue<bool>("enabled")) {
			// turned off (e.g. via keybind): forget any pause we sent
			m_fields->m_sentPause = false;
			return;
		}
		if (m_fields->m_sentPause) return;
		if (m_player1 && m_player1->m_isDead) return;

		// optionally do nothing in practice mode
		if (m_isPracticeMode && !mod->getSettingValue<bool>("practice-enabled")) return;

		// separate percent when the level was started from a Start Pos
		char const* thresholdSetting = m_startPosObject ? "startpos-percent" : "percent";
		int threshold = static_cast<int>(mod->getSettingValue<int64_t>(thresholdSetting));
		if (this->getCurrentPercent() >= static_cast<float>(threshold)) {
			m_fields->m_sentPause = true;
			sendCommand("pause");
		}
	}

	void resetLevel() {
		resumeIfNeeded("resume-on-death");
		PlayLayer::resetLevel();
	}

	void levelComplete() {
		PlayLayer::levelComplete();
		resumeIfNeeded("resume-on-exit");
	}

	void onQuit() {
		resumeIfNeeded("resume-on-exit");
		PlayLayer::onQuit();
	}
};

// Keybind: toggle the mod on/off while playing
$on_game(Loaded) {
	listenForKeybindSettingPresses("toggle-keybind", [](Keybind const&, bool down, bool repeat, double) {
		if (down && !repeat) toggleFirefoxPause();
	});
}

// Save the percents per level whenever they're changed while inside a level
$on_mod(Loaded) {
	listenForSettingChanges<int64_t>("percent", [](int64_t value) {
		if (value == s_lastApplied) return;   // our own change
		auto pl = PlayLayer::get();
		if (!pl || !pl->m_level) return;      // not in a level
		auto key = levelKeyFor(pl->m_level);
		if (key.empty()) return;
		Mod::get()->setSavedValue<int64_t>("level-percent-" + key, value);
		s_lastApplied = value;
	});

	listenForSettingChanges<int64_t>("startpos-percent", [](int64_t value) {
		if (value == s_lastAppliedStartPos) return;   // our own change
		auto pl = PlayLayer::get();
		if (!pl || !pl->m_level) return;              // not in a level
		auto key = levelKeyFor(pl->m_level);
		if (key.empty()) return;
		Mod::get()->setSavedValue<int64_t>("level-startpos-percent-" + key, value);
		s_lastAppliedStartPos = value;
	});

	// If the default changes while in a level that has no saved percent, follow it
	listenForSettingChanges<int64_t>("default-percent", [](int64_t) {
		auto pl = PlayLayer::get();
		if (pl && pl->m_level) applyPercentForLevel(pl->m_level);
	});
}

// Pause-menu button: opens this mod's settings
class $modify(FirefoxPausePauseLayer, PauseLayer) {
	void customSetup() {
		PauseLayer::customSetup();

		CCSprite* spr = CCSprite::createWithSpriteFrameName("GJ_musicOnBtn_001.png");
		if (!spr) spr = ButtonSprite::create("FP");
		spr->setScale(0.8f);
		// dim the icon while the mod is turned off
		if (!Mod::get()->getSettingValue<bool>("enabled")) spr->setOpacity(120);

		auto btn = CCMenuItemSpriteExtra::create(
			spr, this, menu_selector(FirefoxPausePauseLayer::onFirefoxPauseSettings)
		);
		btn->setID("firefox-pause-settings"_spr);

		CCNode* menu = this->getChildByID("right-button-menu");
		if (!menu) {
			// couldn't find the vanilla menu: make our own in the bottom-right corner
			auto win = CCDirector::get()->getWinSize();
			auto newMenu = CCMenu::create();
			newMenu->setPosition({win.width - 30.f, 90.f});
			this->addChild(newMenu);
			menu = newMenu;
		}
		menu->addChild(btn);
		menu->updateLayout();
	}

	void onFirefoxPauseSettings(CCObject*) {
		openSettingsPopup(Mod::get(), false);
	}
};
''',
    '.github/workflows/build.yml': r'''name: Build Geode Mod

on:
  workflow_dispatch:
  push:
    branches:
      - "**"

jobs:
  build:
    name: Windows
    runs-on: windows-2022
    steps:
      - uses: actions/checkout@v4

      - name: Use LLVM 19
        shell: pwsh
        run: |
          choco install llvm --version=19.1.7 --allow-downgrade --force -y
          & "C:\Program Files\LLVM\bin\clang++.exe" --version

      # The build fails if mod.json's "geode" version doesn't match the SDK being
      # built against, so copy the current SDK version into mod.json first.
      - name: Match mod.json to the Geode SDK version
        shell: pwsh
        run: |
          try {
            $v = (Invoke-RestMethod "https://raw.githubusercontent.com/geode-sdk/geode/main/VERSION").ToString().Trim()
            if ($v -match '^\d+\.\d+\.\d+(-[0-9A-Za-z.]+)?$') {
              $t = Get-Content mod.json -Raw
              $t = $t -replace '"geode":\s*"[^"]*"', ('"geode": "' + $v + '"')
              Set-Content mod.json $t -NoNewline
              Write-Host "mod.json geode version set to $v"
            } else {
              Write-Host "Unexpected VERSION content '$v' - leaving mod.json alone"
            }
          } catch {
            Write-Host "Could not fetch the Geode VERSION - leaving mod.json alone"
          }

      - name: Build the mod
        uses: geode-sdk/build-geode-mod@main
        with:
          bindings: geode-sdk/bindings
          bindings-ref: main
          sdk: nightly
          combine: true
          target: Win64

  package:
    name: Package builds
    runs-on: ubuntu-latest
    needs: ["build"]
    steps:
      - uses: geode-sdk/build-geode-mod/combine@main
        id: build

      - uses: actions/upload-artifact@v4
        with:
          name: Build Output
          path: ${{ steps.build.outputs.build-output }}
''',
}

for path, content in FILES.items():
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", newline="\n") as f:
        f.write(content)
    print("wrote", path)

# remove the old one-off patch scripts, they are no longer needed
for old in ("patch_keybind.py", "patch_pausebutton.py", "patch_perlevel.py", "patch_startpos_practice.py"):
    if os.path.exists(old):
        os.remove(old)
        print("removed", old)

print("\nDone. Now run:  git add -A && git commit -m 'Update for GD 2.2091 / Geode v6' && git push")
