import hashlib
import io
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

from conan import ConanFile
from conan.errors import ConanException, ConanInvalidConfiguration
from conan.tools.env import Environment
from conan.tools.files import copy, download, get, save
from conan.tools.microsoft import VCVars
from conan.tools.system.package_manager import Apt

from windows import WindowsBuild
from linux import LinuxBuild
from macos import MacosBuild

# Each version: [mono/skia commit, HarfBuzzSharp version, commit of the mono/SkiaSharp tag].
VERSIONS = json.loads((Path(__file__).parent / "versions.json").read_text())
# The git blob SHAs of the mono/SkiaSharp build files that the recipes were checked against.
UPSTREAM_BUILD = json.loads((Path(__file__).parent / "upstream-build.json").read_text())
# The HarfBuzzSharp project and the translation unit it compiles, which the SkiaSharp 4 Windows build uses.
WINDOWS_HARFBUZZ = ("native/windows/libHarfBuzzSharp/libHarfBuzzSharp.vcxproj",
                    "native/windows/libHarfBuzzSharp/harfbuzz-subset-msvc.cc")

class SkiaSharpConan(WindowsBuild, LinuxBuild, MacosBuild, ConanFile):
    name = "skiasharp"
    package_type = "static-library"
    # SkiaSharp and Skia; licenses/ in the payload holds the license files of every component in the archives.
    license = ("MIT", "BSD-3-Clause")
    homepage = "https://github.com/mono/skia"
    description = "SkiaSharp and HarfBuzzSharp static libraries"

    settings = "os", "arch", "compiler", "build_type"
    options = {"libc": ["glibc", "musl"]}
    default_options = {"libc": "glibc"}
    # Build beside an isolated source copy: GN then emits stable relative paths
    # instead of Conan's revision-dependent ../skias<hash>/s paths.
    # https://github.com/google/skia/blob/chrome/m150/tools/git-sync-deps
    exports_sources = "git-sync-deps"
    exports = "windows.py", "linux.py", "macos.py", "versions.json", "upstream-build.json"

    def set_version(self):
        # No default here: Taskfile.yml always passes --version, defaulting to the version scripts/repo_versions.py reads.
        if str(self.version) not in VERSIONS:
            raise ConanException(f"Unsupported SkiaSharp version: {self.version}; pass --version with one of "
                                 f"{', '.join(VERSIONS)} (native/skiasharp/versions.json)")

    def config_options(self):
        if self.settings.os != "Linux":
            self.options.rm_safe("libc")

    def validate(self):
        if str(self.version) not in VERSIONS:
            raise ConanInvalidConfiguration(f"Unsupported SkiaSharp version: {self.version}")
        if str(self.settings.os) not in ("Windows", "Linux", "Macos"):
            raise ConanInvalidConfiguration("This recipe supports Windows, Linux and macOS")
        if self.settings.os == "Macos" and self.settings.arch != "armv8":
            raise ConanInvalidConfiguration("SkiaSharp on macOS requires arm64")
        if str(self.settings.arch) not in self._arch:
            raise ConanInvalidConfiguration("Only x64 and arm64 are supported")

    @property
    def _modern(self):
        return str(self.version).startswith("4.")

    _arch = {
        "x86_64": "x64",
        "armv8": "arm64",
    }
    # License files of the third_party/externals checkouts, at the revisions that Skia's DEPS pins.
    _external_licenses = {
        "d3d12allocator": ("LICENSE.txt",),
        "dng_sdk": ("LICENSE",),
        "expat": ("expat/COPYING",),
        "freetype": ("LICENSE.TXT", "docs/FTL.TXT"),
        "harfbuzz": ("COPYING",),
        "libjpeg-turbo": ("LICENSE.md", "README.ijg"),
        "libpng": ("LICENSE",),
        "libwebp": ("COPYING", "PATENTS"),
        "piex": ("LICENSE",),
        "spirv-cross": ("LICENSE",),
        "vulkanmemoryallocator": ("LICENSE.txt",),
        "wuffs": ("LICENSE",),
        "zlib": ("LICENSE",),
    }
    # Skia directories whose objects compile a header-only external.
    _external_wrappers = {
        "third_party/vulkanmemoryallocator": "vulkanmemoryallocator",
        "src/gpu/vk/vulkanmemoryallocator": "vulkanmemoryallocator",
    }

    @property
    def _skia_libraries(self):
        libraries = ("SkiaSharp", "skia", "skottie", "sksg", "skshaper", "skresources")
        # m153 moved skjson out of skottie into a separate static archive.
        return libraries + (("jsonreader",) if self._modern else ())

    @property
    def _skia_root(self):
        return Path(self.source_folder) / "skia"

    @property
    def _skia_build(self):
        return Path(self.build_folder) / "out/skia"

    @property
    def _harfbuzz_build(self):
        return Path(self.build_folder) / "out/harfbuzz"

    @property
    def _target_arch(self):
        return self._arch[str(self.settings.arch)]

    def export_sources(self):
        copy(
            self,
            "libHarfBuzzSharp.vcxproj.in",
            src=str(Path(self.recipe_folder).parent.parent / "scripts"),
            dst=self.export_sources_folder,
        )

    def system_requirements(self):
        if self.settings.os == "Linux" and shutil.which("apt-get"):
            Apt(self).install(["clang", "ninja-build"], update=True)

    def source(self):
        get(
            self,
            f"https://github.com/mono/skia/archive/{VERSIONS[str(self.version)][0]}.tar.gz",
            destination=str(self._skia_root),
            strip_root=True,
            keep_permissions=True,
        )
        copy(
            self,
            "git-sync-deps",
            src=self.export_sources_folder,
            dst=str(self._skia_root / "tools"),
            overwrite_equal=True,
        )

        os.environ["GIT_SYNC_DEPS_SKIP_EMSDK"] = "1"
        for attempt in range(3):
            result = self.run(
                f'"{sys.executable}" tools/git-sync-deps',
                cwd=str(self._skia_root),
                ignore_errors=True,
            )
            if result == 0:
                break
            if attempt < 2:
                # Already checked-out commits are reused by git-sync-deps.
                self.output.warning("Dependency download failed; retrying source synchronization")
                time.sleep(3 * (attempt + 1))
        else:
            raise ConanException("git-sync-deps failed")
        if self._modern:
            self._download_windows_harfbuzz()

    def _download_windows_harfbuzz(self):
        commit, reviewed = VERSIONS[str(self.version)][2], UPSTREAM_BUILD.get(str(self.version), {})
        for path in WINDOWS_HARFBUZZ:
            target = Path(self.source_folder) / Path(path).name
            download(self, f"https://raw.githubusercontent.com/mono/SkiaSharp/{commit}/{path}", str(target))
            data = target.read_bytes()
            blob = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
            if blob != reviewed.get(path):
                raise ConanException(f"mono/SkiaSharp {path} at {commit} is blob {blob}, but "
                                     f"upstream-build.json records {reviewed.get(path)} for {self.version}")

    def generate(self):
        env = Environment()
        env.define("SCCACHE_BASEDIRS", self.build_folder)
        env.define("SCCACHE_DIRECT", "false")
        env.vars(self).save_script("build_env")
        if self.settings.os == "Windows":
            VCVars(self).generate()

    def build(self):
        self._skia_build.mkdir(parents=True, exist_ok=True)
        self._harfbuzz_build.mkdir(parents=True, exist_ok=True)
        if self.settings.os == "Windows":
            self._build_windows()
        elif self.settings.os == "Macos":
            self._build_macos()
        else:
            self._build_linux()
        versions = io.StringIO()
        if self.settings.os == "Windows":
            clang = Path(os.environ.get("LLVM_HOME", "C:/Program Files/LLVM")) / "bin/clang-cl.exe"
            self.run(f'"{clang}" --version', stdout=versions, env="conanbuild")
            self.run("cl", stdout=versions, stderr=versions, ignore_errors=True, env="conanbuild")
        else:
            # GN compiles Linux with $CC (linux.py); macOS always uses the clang of the Command Line Tools.
            compiler = os.environ.get("CC") if self.settings.os == "Linux" else None
            self.run(f"{compiler or 'clang'} --version", stdout=versions, env="conanbuild")
            if self.settings.os == "Macos":
                self.run("xcrun --sdk macosx --show-sdk-version", stdout=versions)
        save(self, str(Path(self.build_folder) / "toolchain.txt"), versions.getvalue())

    def package(self):
        extension = ".lib" if self.settings.os == "Windows" else ".a"
        prefix = "" if self.settings.os == "Windows" else "lib"
        for library in self._skia_libraries:
            name = f"{prefix}{library}{extension}"
            copy(
                self,
                name,
                src=str(self._skia_build),
                dst=str(Path(self.package_folder) / "lib"),
                keep_path=False,
            )

        if self.settings.os == "Windows":
            platform = "x64" if self.settings.arch == "x86_64" else "ARM64"
            source = self._harfbuzz_build / "bin" / platform / "Release"
            name = "libHarfBuzzSharp.lib"
        else:
            source = self._harfbuzz_build
            name = "libHarfBuzzSharp.a"
        copy(
            self,
            name,
            src=str(source),
            dst=str(Path(self.package_folder) / "lib"),
            keep_path=False,
        )

        output = Path(self.package_folder) / "lib"
        for name in (f"{prefix}SkiaSharp{extension}", f"libHarfBuzzSharp{extension}"):
            if not (output / name).is_file():
                raise ConanException(f"Required archive was not produced: {name}")
        if self._modern and not (output / f"{prefix}jsonreader{extension}").is_file():
            raise ConanException("Required SkiaSharp 4 jsonreader archive was not produced")
        if self._modern and self.settings.os == "Linux":
            root = Path(os.environ["ROOTFS_DIR"])
            candidates = list((root / "usr/lib").glob("**/libc++.a")) + list((root / "usr/lib64").glob("libc++.a"))
            if len(candidates) != 1:
                raise ConanException(f"Expected one target libc++.a, found: {candidates}")
            copy(self, "libc++.a", src=str(candidates[0].parent), dst=str(output / "cxx"))
        copy(self, "args.gn", src=str(self._skia_build), dst=str(output))
        copy(self, "args.gn", src=str(self._harfbuzz_build), dst=str(output / "harfbuzz"))
        if self.settings.os == "Macos":
            copy(self, "gn-*.json", src=str(self._skia_build), dst=str(output))
            copy(self, "gn-*.json", src=str(self._harfbuzz_build), dst=str(output / "harfbuzz"))
        copy(self, "toolchain.txt", src=self.build_folder, dst=str(output), keep_path=False)
        licenses = {"skia/LICENSE": self._skia_root / "LICENSE"}
        for external in sorted(self._compiled_externals()):
            for path in self._external_licenses[external]:
                licenses[f"{external}/{Path(path).name}"] = self._skia_root / "third_party/externals" / external / path
        for name, source in licenses.items():
            if not source.is_file():
                raise ConanException(f"License file not found: {source}")
            target = output / "licenses" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
        hashes = {}
        for file in sorted(output.glob("**/*")):
            if file.is_file():
                with file.open("rb") as stream:
                    digest = hashlib.sha256()
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(chunk)
                hashes[file.relative_to(output).as_posix()] = digest.hexdigest()
        toolchain = (Path(self.build_folder) / "toolchain.txt").read_text()
        manifest = {"skiaSharp": str(self.version), "harfBuzzSharp": VERSIONS[str(self.version)][1],
                    "sourceCommit": VERSIONS[str(self.version)][0], "arch": self._target_arch,
                    "compiler": str(self.settings.compiler), "compilerVersion": self._clang_major(toolchain),
                    "sha256": hashes}
        if self.settings.os == "Linux":
            manifest["libc"] = str(self.options.libc)
        save(self, str(output / "manifest.json"), json.dumps(manifest, indent=2) + "\n")

    @staticmethod
    def _clang_major(toolchain):
        # The major version of the clang that build() ran, from the toolchain.txt it wrote: the Windows profiles
        # do not follow the LLVM that install-llvm provides (Linux and macOS Task pass the same major as
        # compiler.version).
        clang = re.search(r"clang version (\d+)\.", toolchain)
        if clang is None:
            raise ConanException(f"toolchain.txt names no clang version:\n{toolchain}")
        return clang.group(1)

    def _compiled_externals(self):
        # GN writes each object below obj/ at the directory of its source, so the objects of a build name
        # the externals that the archives contain for this version, platform and set of GN arguments.
        # libHarfBuzzSharp is HarfBuzz on every platform, but on Windows MSBuild writes its object to
        # obj/<platform>/Release/libHarfBuzzSharp/, a path that does not name the harfbuzz checkout.
        externals = {"harfbuzz"}
        unmapped = set()
        for build in (self._skia_build, self._harfbuzz_build):
            objects = build / "obj"
            for file in objects.rglob("*"):
                if file.suffix not in (".o", ".obj") or not file.is_file():
                    continue
                directory = file.parent.relative_to(objects).as_posix()
                parts = directory.split("/")
                wrapper = next((name for prefix, name in self._external_wrappers.items()
                                if directory == prefix or directory.startswith(prefix + "/")), None)
                if parts[:2] == ["third_party", "externals"] and len(parts) > 2:
                    externals.add(parts[2])
                elif wrapper is not None:
                    externals.add(wrapper)
                elif "third_party" in parts:
                    unmapped.add(directory)
        unmapped |= {f"third_party/externals/{name}" for name in externals - self._external_licenses.keys()}
        if unmapped:
            raise ConanException("The archives contain third-party objects without a license in "
                                 f"_external_licenses or _external_wrappers: {', '.join(sorted(unmapped))}")
        return externals

    def package_info(self):
        self.cpp_info.includedirs = []
        self.cpp_info.bindirs = []
        prefix = "" if self.settings.os == "Windows" else "lib"
        self.cpp_info.libs = [
            f"{prefix}{library}" for library in self._skia_libraries
        ] + ["libHarfBuzzSharp"]

    def _version_args(self):
        if self._modern:
            # The shared native-shared.cake of the SkiaSharp 4 tags disables RAW/DNG decoding on every platform.
            return ["skia_use_partition_alloc = false", "skia_enable_graphite = true",
                    "skia_use_dng_sdk = false", "skia_use_piex = false"]
        return ["skia_use_piex = true", "skia_use_sfntly = false"]

    @staticmethod
    def _format_gn_list(values):
        return f"[ {', '.join(values)} ]" if values else "[]"

    @staticmethod
    def _gn_text(lines):
        if wrapper := os.environ.get("HOSTFORGE_COMPILER_CACHE"):
            lines = [*lines, f"cc_wrapper = {json.dumps(wrapper.replace(chr(92), '/'))}"]
        return "\n".join(lines) + "\n"
