"""Builds the live_engine_native wheel for the Pi and/or this Windows PC.

    python build.py pi          -> dist/*aarch64.whl
    python build.py windows     -> dist/*win_amd64.whl

Needs rustup and `pip install maturin ziglang` in the Python running this. Zig
stands in for the C compilers, so Visual Studio and a Pi toolchain aren't needed.
"""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOLCHAIN = "stable-x86_64-pc-windows-gnu"


def zig_cc(args: list[str]) -> int:
    # The cc crate passes a target name zig doesn't know.
    args = [a for a in args if not a.startswith("--target=")]
    return subprocess.call([sys.executable, "-m", "ziglang", "cc", "-target", "x86_64-windows-gnu", *args])


def build(target: str) -> None:
    import ziglang
    subprocess.check_call(["rustup", "toolchain", "install", TOOLCHAIN, "--profile", "minimal", "--no-self-update",
                           "-t", "aarch64-unknown-linux-gnu"])
    env = dict(os.environ, RUSTUP_TOOLCHAIN=TOOLCHAIN)
    sysroot = subprocess.check_output(["rustc", "--print", "sysroot"], env=env, text=True).strip()
    tools = Path(sysroot, "lib/rustlib/x86_64-pc-windows-gnu/bin/self-contained")
    env["PATH"] = os.pathsep.join([env["PATH"], str(tools), str(Path(ziglang.__file__).parent)])
    with tempfile.TemporaryDirectory() as tmp:
        for name, command in (("cc", f'"{sys.executable}" "{__file__}" --cc %*'),
                              ("ar", f'"{sys.executable}" -m ziglang ar %*'),
                              ("dlltool", f'"{sys.executable}" -m ziglang dlltool %*')):
            script = Path(tmp, f"{name}.bat")
            script.write_text(f"@echo off\n{command}\n")
            env[f"{name.upper()}_x86_64_pc_windows_gnu"] = str(script)
        env["CARGO_TARGET_X86_64_PC_WINDOWS_GNU_RUSTFLAGS"] = f"-C dlltool={Path(tmp, 'dlltool.bat').as_posix()}"
        args = {
            "pi": ["--zig", "--target", "aarch64-unknown-linux-gnu", "--compatibility", "manylinux_2_28"],
            "windows": ["-i", sys.executable],
        }[target]
        subprocess.check_call(
            [sys.executable, "-m", "maturin", "build", "--release", "--locked", "-o", str(HERE / "dist"), *args],
            cwd=HERE, env=env,
        )


if __name__ == "__main__":
    if sys.argv[1:2] == ["--cc"]:
        sys.exit(zig_cc(sys.argv[2:]))
    for name in sys.argv[1:] or sys.exit(__doc__):
        build(name)
