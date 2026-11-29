build:
    cd hlmod-hl/build && cmake --build . --parallel

prepare:
    rm -Rf hlmod-hl/build
    mkdir -p hlmod-hl/build
    cd hlmod-hl/build && cmake -G "Ninja" ..

# VS2022 Community: "C:/Program Files/Microsoft Visual Studio/2022/Community/VC/Auxiliary/Build/vcvarsall.bat"
# VS2019 Community: "C:/Program Files (x86)/Microsoft Visual Studio/2019/Community/VC/Auxiliary/Build/vcvarsall.bat"
MSVC_VARS_SCRIPT := "C:/Program Files (x86)/Microsoft Visual Studio/2019/Community/VC/Auxiliary/Build/vcvarsall.bat"

prepare-win:
    #!cmd.exe /C
    IF EXIST hlmod-hl\build rmdir /s /q hlmod-hl\build
    mkdir hlmod-hl\build
    cd hlmod-hl\build && "{{MSVC_VARS_SCRIPT}}" x64 && cmake -G "Ninja" .. -DCMAKE_TOOLCHAIN_FILE=D:/vcpkg/scripts/buildsystems/vcpkg.cmake -DVCPKG_TARGET_TRIPLET=x64-windows -DCMAKE_BUILD_TYPE=Release

prepare-win-debug:
    #!cmd.exe /C
    IF EXIST hlmod-hl\build rmdir /s /q hlmod-hl\build
    mkdir hlmod-hl\build
    cd hlmod-hl\build && "{{MSVC_VARS_SCRIPT}}" x64 && cmake -G "Ninja" .. -DCMAKE_TOOLCHAIN_FILE=D:/vcpkg/scripts/buildsystems/vcpkg.cmake -DVCPKG_TARGET_TRIPLET=x64-windows -DCMAKE_BUILD_TYPE=Debug

build-win:
    #!cmd.exe /C
    cd hlmod-hl\build && "{{MSVC_VARS_SCRIPT}}" x64 && cmake --build . --parallel

build-win-debug:
    @just build-win

run:
    PYTHONPATH=/home/nerd/code/hlmod/.venv hlmod-hl/build/bin/hl PatchMe.hl

run-win:
    #!cmd.exe /C
    hlmod-hl\build\bin\hl.exe PatchMe.hl

# Dev loop: run `hl BYTECODE` and restart it whenever mods/*.py changes.
dev bytecode="PatchMe.hl":
    python3 tools/dev.py {{bytecode}}

# Isolated custom Haxe fixtures; never loads mods from the working directory.
test: test-framework test-bridge test-value test-events test-harmony test-devloop test-sdk test-repl test-interfaces test-heaps test-patches test-uncaught test-profiler

# Linux only: ASAN+UBSAN build of hl (hlmod-hl/build-asan) and every native suite under it; see docs/building.md
test-sanitize *args:
    python3 tests/sanitize/run.py {{args}}

# Linux only: stock hl under valgrind memcheck
test-valgrind *args:
    python3 tests/sanitize/valgrind.py {{args}}

test-bridge:
    python3 tests/bridge/run.py

test-uncaught:
    python3 tests/uncaught/run.py

test-profiler:
    python3 tests/profiler/run.py

test-interfaces:
    python3 tests/interfaces/run.py

test-heaps:
    python3 tests/heaps/run.py

test-patches:
    python3 tests/patches/run.py

test-value:
    python3 tests/value/run.py

test-events:
    python3 tests/events/run.py

test-repl:
    python3 tests/repl/run.py

test-harmony:
    python3 tests/harmony/run.py

test-devloop:
    python3 tests/devloop/run.py

test-sdk:
    cd sdk && uv run python3 -m unittest discover -s tests

test-framework:
    python3 -m unittest discover -s tests/framework

# Requires a Pyright binary, for example: uvx --from pyright which pyright
test-editor pyright="pyright":
    python3 tests/editor/run.py --pyright {{pyright}}

bench:
    python3 tests/performance/run.py

hlsteam-common:
    mkdir -p hlsteam/native/include/steam
    mkdir -p hlsteam/native/lib/win32
    mkdir -p hlsteam/native/lib/osx64
    mkdir -p hlsteam/native/lib/linux32
    mkdir -p hlsteam/native/lib/linux64
    cp ./Steamworks-SDK/public/steam/*.h hlsteam/native/include/steam
    cp ./Steamworks-SDK/redistributable_bin/steam_api.dll hlsteam/native/lib/win32 > /dev/null
    cp ./Steamworks-SDK/redistributable_bin/steam_api.lib hlsteam/native/lib/win32 > /dev/null
    cp ./Steamworks-SDK/redistributable_bin/osx/libsteam_api.dylib hlsteam/native/lib/osx64 > /dev/null
    cp ./Steamworks-SDK/redistributable_bin/linux32/libsteam_api.so hlsteam/native/lib/linux32 > /dev/null
    cp ./Steamworks-SDK/redistributable_bin/linux64/libsteam_api.so hlsteam/native/lib/linux64 > /dev/null
    cp ./hlmod-hl/src/hl.h hlsteam/native/include > /dev/null

hlsteam:
    @just hlsteam-common
    cd hlsteam && make HASHLINK_SRC=../hlmod-hl
    cp hlsteam/steam.hdll hlmod-hl/build/bin/steam.hdll
    cp ./Steamworks-SDK/redistributable_bin/linux64/libsteam_api.so hlmod-hl/build/bin/libsteam_api.so

hlsteam-win:
    #!cmd.exe /C
    @just hlsteam-common
    set HASHLINK_SRC=..\hlmod-hl & "{{MSVC_VARS_SCRIPT}}" x64 & cd hlsteam & msbuild hlsteam.vcxproj /t:Clean /p:Configuration=Release /p:Platform=x64 & msbuild hlsteam.vcxproj /p:Configuration=Release /p:Platform=x64
    @just hlsteam-win-copy

hlsteam-win-copy:
    cp hlsteam/x64/Release/steam.hdll hdll/steam.hdll
    cp Steamworks-SDK/redistributable_bin/win64/steam_api64.dll hlmod-hl/build/bin/

hlchroma:
    #!cmd.exe /C
    # windows only! Release: a Debug build imports VCRUNTIME140D.dll and
    # ucrtbased.dll, which no user machine has, so the hdll fails to load.
    rm -Rf hlchroma/build
    cd hlchroma && mkdir build && cd build && cmake -G "Ninja" -DCMAKE_BUILD_TYPE=Release .. && cmake --build . --parallel && cd ..\..\
    cp hlchroma\build\chroma.hdll hdll\

hldiscord:
    #!cmd.exe /C
    rm -Rf hldiscord/build
    cd hldiscord && mkdir build && cd build && cmake -G "Ninja" -DCMAKE_BUILD_TYPE=Release .. && cmake --build . --parallel && cd ..\..\
    cp hldiscord\build\discord.hdll hdll\


pull:
    cd hlmod-hl && git pull origin master
    git pull

push:
    cd hlmod-hl && git push HEAD:master
    git push