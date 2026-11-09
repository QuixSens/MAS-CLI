# Android mobile — readiness report and development plan

Status: **plan only. No mobile code has been written** (awaiting your approval of the audit + this plan).

## 1. Recommended architecture

Mobile is a **third shell over the same core**, exactly like the TV app is a second shell:

```
shared core (unchanged)          Android shared module (NEW, extracted from today's `app`)         shells
src/watchtracker  ─┐             :core-android                                                    :tv     (exists: D-pad UI, TV player UI)
src/watchweb      ─┼─ Chaquopy → App/backend boot, PyEvents/PlayerBridge, Media3 engine setup,    :mobile (new: touch UI, phone player UI)
web/ (React)      ─┘             SoundProfiles, PlayerPrefs, subtitle pipeline, WebView host
```

Why this and not the alternatives:

| Option | Verdict |
|---|---|
| Reuse the TV app as-is on phones | **No.** `PlayerActivity` (1,215 lines) fuses engine and TV remote UI; D-pad focus model, 10-foot sizes, armv7-only ABI and `leanback` launcher entry are TV-specific. |
| Separate app that copies the TV code | **No.** Duplicates the player engine, backend boot and bridge; two copies drift. |
| **Shared `:core-android` + `:tv` + `:mobile` modules** | **Yes.** The backend, API, database, tracking, providers and the whole React app are already shared; only the thin Kotlin engine needs extracting. |
| Cross-platform rewrite (Flutter/Compose Multiplatform) | No. Throws away a working, verified web UI and Python backend. |

### Shared vs platform-specific

| Layer | Shared by TV + mobile | TV only | Mobile only |
|---|---|---|---|
| Backend (Python) | `watchtracker`, `watchweb`, providers, SQLite, tracking rules | — | — |
| UI | React app, API client, pages | `html.tv` layout + `web/src/tv/nav.ts` (D-pad focus) | phone layout (the base CSS already has `max-width` breakpoints; needs a `html.phone` pass), touch targets |
| Kotlin engine | `App`/`android_host` boot, `PyEvents`, `PlayerBridge`, Media3 player construction, `SoundProfiles` + DSP, `PlayerPrefs`, subtitle styling | — | — |
| Kotlin UI | — | `MainActivity` (immersive WebView, exit dialog), `PlayerActivity` key handling, `TvSeekBar`, side panel | touch player (gestures, rotation, PiP), system back gesture, optional MediaSession/notification |
| Native | Rust bridge `.so` source | armeabi-v7a build | **arm64-v8a** build (and optionally x86_64 for an emulator) |

### Required structural work (needs your approval before it starts)

1. Extract `:core-android` from `android/app` and split `PlayerActivity` into engine (`PlayerController`) + TV UI. Verify on the TV with `tests/tv` that nothing regressed (the audit driver exists for exactly this).
2. Neutralise names that say "tv" in shared code: `watchweb/tvplayer.py`, `watchtracker/tvtracker.py` → `androidplayer`/`androidtracker` (keep import shims), `WTNative`, log tags. Keep `applicationId com.watchtracker.tv` for the TV app (changing it forces an uninstall = history loss); mobile gets `com.watchtracker.mobile`.
3. Add ABI-specific bridge builds: `aarch64-linux-android` (rust-std archive already downloaded in `tmp/downloads`), keep `armv7`.
4. Chaquopy for arm64: confirm every pinned wheel in `android/python-requirements.txt` has an arm64 build (pydantic-core is the usual risk; the TV already needed shims for pydantic).

## 2. Development software and versions

| Item | Already available | Version | Status |
|---|---|---|---|
| JDK | `tools\android\jdk` (portable) | OpenJDK 21.0.13 | ready (system `java` is Java 8 and is not used) |
| Gradle / AGP / Kotlin | wrapper + pinned plugins | Gradle 8.14.6, AGP 8.13.2, Kotlin 2.2.21, Chaquopy 17.2.0 | ready, builds verified in this audit |
| Android SDK | `tools\android\sdk` | platform 36, build-tools 35.0.0 + 36.0.0, platform-tools 37.0.1, cmdline-tools | ready |
| NDK | same | r29 (29.0.14206865) | ready |
| Rust | `tools\rust` | 1.99.1; installed targets: Windows gnullvm + armv7-linux-androideabi. Std archives for aarch64 / i686 / x86_64 android are in `tmp\downloads` but **not installed** | **one step missing:** install the aarch64 std when mobile starts (do not delete those archives until then) |
| Node / npm | `D:\Softwares\NodeJS` | 20.20.1 | ready |
| Git | `D:\Softwares\Git` | 2.53 | ready; repo initialised in this audit |
| Android Studio | **not installed** | — | optional (see below) |
| Emulator + system image | **not installed** | — | optional; not recommended as the primary target |
| Physical phone | **not connected** | — | **needed** |

Nothing was installed during this audit: the portable toolchain already builds Android apps (proved by repeated `assembleDebug` runs and TV installs). Installing Android Studio would be a convenience (layout inspector, profiler, Compose previews), ~1.5 GB plus ~1 GB of caches; **I will install it only if you approve.** VS Code (already installed) is sufficient for Kotlin editing with the CLI build.

## 3. Physical device: required — please do this when you are ready

An emulator is a poor fit: the app embeds Python (Chaquopy) and a Rust bridge, so an emulator needs an extra x86_64 build of both, and it cannot judge touch feel, rotation, Picture-in-Picture, battery, or real network/DNS behaviour. A real arm64 phone exercises the same binaries users get.

Please (only the phone; the TV stays as is):
1. Settings → About phone → tap **Build number** 7×.
2. Settings → System → Developer options → enable **USB debugging** (and *Install via USB* if your phone has it).
3. Connect the phone to this laptop with a **data** USB cable; choose "File transfer" if asked.
4. Accept **"Allow USB debugging?"** on the phone (tick "Always allow").
5. Tell me; I will check `adb devices` and then read model/Android version/ABI. (Wireless debugging works too, but USB is more reliable here.)

Windows currently shows no Android USB device attached, so none is authorised yet.

## 4. Roadmap

| Step | Work | Exit criterion |
|---|---|---|
| M0 | Approval of this plan; connect phone | `adb devices` lists the phone |
| M1 | Extract `:core-android`, split engine/TV UI, rename shared "tv" modules (with shims) | TV passes the full `tests/tv` audit + Kotlin tests + `tests/web` unchanged |
| M2 | arm64 bridge + Chaquopy arm64 + new `:mobile` shell that boots the backend and shows the existing web UI | App launches on the phone, search + browse work |
| M3 | Phone UI pass in React (`html.phone`): bottom nav or compact top bar, touch targets, safe areas, rotation | Every page usable one-handed; screenshots reviewed |
| M4 | Touch player: gestures, rotation, PiP, background pause (the fix made for TV applies), headset/BT keys | Playback matrix as in the TV audit passes on the phone |
| M5 | Downloads/storage, notifications (optional), release signing (own keystore), store-less distribution | Signed APK installs over a debug-free build |
| M6 | Real-device audit (re-use `tests/tv/tvdev.py`, generalised) and regression of desktop + TV | Same report format as this audit |

Estimated risk order: arm64 Python wheels (M2) > extracting the engine without regressing the TV (M1) > phone layout polish (M3).
