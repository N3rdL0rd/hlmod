---
sidebar_position: 3
---

# Building

`hlmod-hl` is a fork of HashLink with a CPython interpreter and a hooking engine built into the VM. There is no prebuilt upstream `hl` binary to add Python to, so building hlmod means building the whole virtual machine from source, as you would stock HashLink, with an embedded Python runtime linked into the executable.

:::note

You can download the latest nightlies for Linux and Windows from [the nightly.link](https://nightly.link/N3rdL0rd/hlmod/workflows/nightly/main). OSX builds are NOT supported.

:::

If you want to cross-compile locally, you can use [act](https://github.com/nektos/act).

You'll need to first satisfy all the build requirements in HL's README:

## HL Dependencies on Linux/OSX

HashLink is distributed with some graphics libraries allowing to develop various applications, you can manually disable the libraries you want to compile in Makefile.
Here's the dependencies that you install in order to compile all the libraries:

- fmt: libpng-dev libturbojpeg-dev libvorbis-dev
- openal: libopenal-dev
- sdl: libsdl2-dev libglu1-mesa-dev
- ssl: libmbedtls-dev
- uv: libuv1-dev
- sqlite: libsqlite3-dev
- hlmod: python3-dev

To install all dependencies on the latest **Ubuntu**, for example:

`sudo apt-get install libpng-dev libturbojpeg-dev libvorbis-dev libopenal-dev libsdl2-dev libglu1-mesa-dev libmbedtls-dev libuv1-dev libsqlite3-dev python3-dev`

For 16.04, see [this note](https://github.com/HaxeFoundation/hashlink/issues/147).

To install all dependencies on the latest **Fedora**, for example:

`sudo dnf install libpng-devel turbojpeg-devel libvorbis-devel openal-soft-devel SDL2-devel mesa-libGLU-devel mbedtls-devel libuv-devel python-devel sqlite-devel`

**And on OSX:**

`brew bundle` to install the dependencies listed in [Brewfile](https://github.com/N3rdL0rd/hlmod/blob/main/Brewfile).

The `python3-dev`/`python-devel` package is the only dependency specific to hlmod; everything above it is a stock HashLink dependency. The `hl` executable links against Python directly.

## HL Dependencies on Windows

To build all of HashLink libraries it is required to download several additional distributions, read each library README file (in hashlink/libs/xxx/README.md) for additional information.

In short you'll probably need:

- [SDL2-devel](https://github.com/libsdl-org/SDL/releases/download/release-2.30.12/SDL2-devel-2.30.12-VC.zip), extract to `<hashlink>/include/sdl`
- [openal-soft](https://github.com/kcat/openal-soft/releases/download/1.23.1/openal-soft-1.23.1-bin.zip), extract to `<hashlink>/include/openal`

You'll also need Ninja installed, do `choco install ninja` or `scoop install ninja`, depending on your package manage of choice. If you're a winget nerd, try `winget install Ninja-build.Ninja`. As well as this, `vcpkg` should be installed somewhere. The Windows Justfile recipe uses `D:\vcpkg` by default; it can point anywhere.

:::note

`video.hdll` is not built.

:::

## Compiling

:::warning

macOS is not supported. The supported targets are Linux (glibc) and Windows (MSVC). musl, Cygwin and MSYS2 are unsupported. MinGW nightly builds are provided but unsupported and may be broken.

:::

The Justfile has recipes in it to handle this for you:

- `prepare` and `build` on Linux
- `prepare-win` and `build-win` on Windows

Basically, this boils down to:

```sh
# For linux
mkdir -p hlmod-hl/build
pushd hlmod-hl/build
cmake -G "Ninja" ..
cmake --build . --parallel
popd
```

or

```cmd
mkdir hlmod-hl\build
"C:/Program Files (x86)/Microsoft Visual Studio/2019/Community/VC/Auxiliary/Build/vcvarsall.bat" x64
@rem Make sure to change D:/vcpkg to wherever you installed vcpkg!
cmake -G "Ninja" .. -DCMAKE_TOOLCHAIN_FILE=D:/vcpkg/scripts/buildsystems/vcpkg.cmake -DVCPKG_TARGET_TRIPLET=x64-windows
cmake --build . --parallel
cd ..
cd ..
```

Then, binaries will be at `hlmod-hl/build/bin`, as normal.

## Developing hlmod

```sh
just build
just test            # every suite except test-editor and bench
```

Individual suites:

```sh
just test-framework  # pure Python, no HL runtime required
just test-bridge     # conversions, subclasses, GC ownership
just test-interfaces # implementing a Haxe interface from Python
just test-heaps      # Heaps filesystem overlay
just test-value      # enums, dynamic objects, references, inspection
just test-events     # core events, composed hooks, mod lifecycle
just test-harmony    # prefix/postfix patches, native-hook decoder
just test-devloop    # tools/dev.py restart-on-change
just test-sdk        # hlmod SDK CLI
just test-repl       # native REPL protocol
just test-editor     # Pyright check of the generated SDK (needs Pyright)
just bench           # dispatch, collector and broadcast timings
```

`test-editor` and `bench` are not part of `just test`: the first needs a Pyright binary, the second reports timings instead of pass/fail. Sanitizer and valgrind runs are described in [Sanitizers](./contributing/sanitizers.md).

:::note

The `hl` JIT VM binary expects a `./mods` directory relative to its working directory by default (override with `HLMOD_MODS_DIR`). Distribute `mods/hlobj.py`, `mods/hlvalues.py`, the `mods/modcore/` package and the `.pyi` files with your mods. Proxies under `mods/stubs/` are generated for the loaded bytecode; do not copy them between applications. `hl --generate-stubs game.hl` writes the SDK without running the game. `hl --hlmod-version` prints the runtime version and exits without starting a game.

:::
