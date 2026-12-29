"""Prepare an isolated audio environment. Credentials are only read in a private TTY."""
import os
import argparse
import subprocess
import sys
import venv
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from runtime import data_dir, private_dir, configure, SERVICE, WORKSPACE_RE


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--credentials", action="store_true", help="Save Beijing Qwen credentials to macOS Keychain")
    parser.add_argument("--check", action="store_true", help="Check installed dependencies only")
    args = parser.parse_args()
    home = data_dir()
    private_dir(home)
    folder = home / "venv"
    if folder.is_symlink():
        sys.exit("拒绝使用符号链接作为虚拟环境。")
    py = folder / "bin" / "python"
    marker = folder / ".installing"
    if not args.check:
        folder.mkdir(mode=0o700, exist_ok=True)
        marker.touch(exist_ok=True)
    if not py.is_file() and not args.check:
        venv.EnvBuilder(with_pip=True).create(str(folder))
    if not py.is_file():
        sys.exit("语音环境尚未安装。")
    if not args.check:
        env = {k: v for k, v in os.environ.items() if k not in ("DASHSCOPE_API_KEY","PYTHONPATH")}
        subprocess.run([str(py), "-I", "-m", "pip", "install", "--disable-pip-version-check",
                        "--only-binary=:all:", "-r", str(HERE / "requirements.txt")], env=env, check=True)
    subprocess.run([str(py), "-I", "-c", "import numpy, sounddevice, websockets.sync.client"], check=True)
    if not args.check:
        marker.unlink(missing_ok=True)
    elif marker.exists():
        sys.exit("上次安装未完成，请重新运行安装脚本。")
    if args.credentials:
        if sys.platform != "darwin" or not sys.stdin.isatty() or not sys.stdout.isatty():
            sys.exit("请在自己的 Mac 本地终端中配置钥匙串。不要将密钥发给 Agent。")
        if Path(sys.prefix).resolve() != folder.resolve():
            os.execv(str(py), [str(py), "-I", "-B", str(Path(__file__).resolve()), "--check", "--credentials"])
        import getpass
        from keyring.backends.macOS import Keyring
        ws = input("北京工作空间 ID > ").strip()
        if not WORKSPACE_RE.fullmatch(ws):
            sys.exit("工作空间 ID 格式不正确。")
        key = getpass.getpass("API Key（不回显）> ").strip()
        if not key or not key.isascii() or not key.isprintable() or " " in key:
            sys.exit("密钥格式不正确。")
        Keyring().set_password(SERVICE, ws, key)
        configure(home, workspace=ws, keychain=True)
    print("语音依赖检查通过。运行 $hearmore doctor 查看状态。本次没有录音或请求模型。")


if __name__ == "__main__":
    if sys.version_info < (3,10) and "--check" not in sys.argv:
        sys.exit("需要 Python 3.10 或更新版本。")
    try:
        main()
    except (OSError, subprocess.CalledProcessError):
        sys.exit("请检查 Python venv、安装网络和本地文件权限。")
    except Exception:
        sys.exit("本机准备失败。请检查系统钥匙串和状态目录。")
