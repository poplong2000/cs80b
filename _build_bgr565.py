"""用 Cython + Zig 直接编译 bgr565.pyx -> vendor/bgr565*.pyd。
绕过 setuptools（Windows 上它硬编码 MSVC/mingw32），手动走 cython + zig cc 两步。
只在构建时需要，运行时不需要 Cython/Zig。"""
import os
import subprocess
import sys
import sysconfig

BUILD = r"C:\Users\XTO\AppData\Local\cs80-build"
HERE = r"C:\cs80b"
sys.path.insert(0, BUILD)
sys.path.insert(0, r"C:\cs80b\vendor")

import numpy as np
from Cython.Build import cythonize
from setuptools.extension import Extension

zig = os.path.join(BUILD, "ziglang", "zig.exe")
cache = r"C:\Users\XTO\AppData\Local\cs80-zigcache"
os.environ["ZIG_GLOBAL_CACHE_DIR"] = cache

inc = [
    sysconfig.get_paths()["include"],
    os.path.join(os.path.dirname(sysconfig.get_paths()["include"]), "Include"),
    np.get_include(),
]
lib = r"C:\Program Files\WorkBuddy\resources\vendor\python\libs"

ext = Extension(
    "bgr565",
    [os.path.join(HERE, "bgr565.pyx")],
    include_dirs=inc,
)
cythonize([ext], compiler_directives={"language_level": 3},
          build_dir=os.path.join(HERE, "_build"), force=True)
src = os.path.join(HERE, "_build", "cs80b", "bgr565.c")
obj = os.path.join(HERE, "_build", "bgr565.o")
out = os.path.join(HERE, "vendor", "bgr565.pyd")

includes = sum((["-I" + p] for p in inc), [])
cmd_cc = [zig, "cc", "-target", "x86_64-windows-gnu", "-O3", "-w", "-c",
          src, "-o", obj] + includes + ["-DNPY_NO_DEPRECATED_API=NPY_1_7_API_VERSION"]
print("CC:", " ".join(cmd_cc))
subprocess.run(cmd_cc, check=True)

cmd_link = [zig, "cc", "-target", "x86_64-windows-gnu", "-shared",
            obj, "-o", out, "-L" + lib, "-lpython313"]
print("LINK:", " ".join(cmd_link))
subprocess.run(cmd_link, check=True)
print("built:", out, os.path.getsize(out), "bytes")
