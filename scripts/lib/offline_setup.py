"""Install the Windows x64 加速安装版 (accelerated prebuilt bundle).

Default: install the 71 bundled wheels with no index, then install only the 8
PyMuPDF-family / PyMuPDF-exclusive wheels from a domestic mirror (falling back to
official PyPI), or from the directory in KB_PYMUPDF_WHEEL_DIR. Models come from
the bundle and never touch the network.

Legacy full offline bundle: if the wheelhouse contains all three PyMuPDF-family
wheels (normally also onnxruntime etc.), install all 79 locked wheels with no index
(requires cleared license terms).
"""
import collections
import codecs
import hashlib
from importlib import metadata as importlib_metadata
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time


HERE = Path(__file__).resolve().parent
LOCK_NAME = "requirements-win-py312.lock"
PYMUPDF_FAMILY = frozenset({"pymupdf", "pymupdf4llm", "pymupdf-layout"})
ONLINE_ONLY_PACKAGES = PYMUPDF_FAMILY | frozenset({
    "onnxruntime", "flatbuffers", "protobuf", "psutil", "tabulate",
})
PYMUPDF_WHEEL_DIR_ENV = "KB_PYMUPDF_WHEEL_DIR"
MIRROR_INDEX = "https://pypi.tuna.tsinghua.edu.cn/simple"
OFFICIAL_INDEX = "https://pypi.org/simple"
ONLINE_INDEXES = (("清华镜像", MIRROR_INDEX), ("官方 PyPI", OFFICIAL_INDEX))
STATUS_PREFIX = "[加速安装]"


def normalize_name(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def split_lock(text):
    """Split the Windows lock into bundled-local lines and online-only lines."""
    local, online, seen = [], [], set()
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        requirement = line.split(" --hash=sha256:", 1)[0].strip()
        if "==" not in requirement:
            raise ValueError("Unpinned requirement in Windows lock: " + line[:120])
        name = requirement.split("==", 1)[0]
        key = normalize_name(name)
        seen.add(key)
        (online if key in ONLINE_ONLY_PACKAGES else local).append(line)
    missing = ONLINE_ONLY_PACKAGES - seen
    if missing:
        raise ValueError("Online package set missing from Windows lock: " + ", ".join(sorted(missing)))
    return local, online


def pymupdf_wheels_in(bundle):
    """Return the normalized PyMuPDF-family names present in bundle/wheelhouse."""
    present = set()
    for path in (bundle / "wheelhouse").glob("*.whl"):
        key = normalize_name(path.name.split("-", 1)[0])
        if key in PYMUPDF_FAMILY:
            present.add(key)
    return present


def config_path():
    override = (os.environ.get("KB_RAG_CONFIG") or "").strip()
    if override:
        return Path(os.path.expanduser(override))
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "kb-rag" / "config.json"
    xdg = (os.environ.get("XDG_CONFIG_HOME") or "").strip()
    base = Path(os.path.expanduser(xdg)) if xdg else Path.home() / ".config"
    return base / "kb-rag" / "config.json"


def resolve_hf_cache():
    """Same precedence as the engine's shared data-root resolution (`root show`).

    Explicit environment variables win, then config.json (hf_hub_cache, else the
    data_root layout), then huggingface_hub's own default.  The installer exports
    HF_HUB_CACHE from `root show`, so the normal path is the first branch.
    """
    for key in ("HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE"):
        value = (os.environ.get(key) or "").strip()
        if value:
            return Path(os.path.expanduser(value))
    home = (os.environ.get("HF_HOME") or "").strip()
    if home:
        return Path(os.path.expanduser(home)) / "hub"
    cfg = {}
    try:
        raw = json.loads(config_path().read_text(encoding="utf-8-sig"))
        if isinstance(raw, dict):
            cfg = raw
    except Exception:
        cfg = {}
    explicit = cfg.get("hf_hub_cache")
    if isinstance(explicit, str) and explicit.strip():
        return Path(os.path.expanduser(explicit.strip()))
    data_root = cfg.get("data_root")
    if isinstance(data_root, str) and data_root.strip():
        return Path(os.path.expanduser(data_root.strip())) / "models" / "huggingface" / "hub"
    from huggingface_hub.constants import HF_HUB_CACHE
    return Path(HF_HUB_CACHE)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def install_models(bundle, cache):
    for role, model in json.loads((HERE / "models.lock.json").read_text()).items():
        name = model["name"]
        if os.environ.get("KB_" + role.upper() + "_MODEL", name) != name:
            raise ValueError("Custom model overrides are incompatible with this bundle")
        status("校验随包模型：" + role)
        repo = cache / ("models--" + name.replace("/", "--"))
        ref = repo / "refs/main"
        revision = model["revision"]
        if ref.exists() and ref.read_text().strip() != revision:
            raise ValueError("Existing model revision differs. Use a separate HF_HUB_CACHE.")
        for filename, expected in model["files"].items():
            src = bundle / "models" / role / filename
            dest = repo / "snapshots" / revision / filename
            if dest.exists():
                if digest(dest) != expected:
                    raise ValueError("Conflicting cached file: " + str(dest))
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
                staged = Path(tmp) / "part"
                shutil.copyfile(src, staged)
                if digest(staged) != expected:
                    raise ValueError("Bundle checksum mismatch: " + filename)
                staged.rename(dest)
        if not ref.exists():
            ref.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=ref.parent) as tmp:
                staged = Path(tmp) / "main"
                staged.write_text(revision, encoding="ascii")
                staged.rename(ref)


_PROGRESS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)\s*(kB|MB|GB|B)\b")
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def status(message):
    print(STATUS_PREFIX + " " + message, flush=True)


def _strip_ansi(text):
    return _ANSI_RE.sub("", text).strip()


def _progress_text(text):
    match = _PROGRESS_RE.search(text)
    if not match:
        return ""
    return "%s/%s %s" % (match.group(1), match.group(2), match.group(3))


def _online_requirements(online_lines):
    pairs = []
    for line in online_lines:
        requirement = line.split(" --hash=sha256:", 1)[0].strip()
        name, version = requirement.split("==", 1)
        pairs.append((name, version))
    return pairs


def online_installed_state(online_lines, version_getter=None):
    """Return (missing_names, mismatched_description_strings)."""
    if version_getter is None:
        version_getter = importlib_metadata.version
    missing, mismatched = [], []
    for name, expected in _online_requirements(online_lines):
        try:
            installed = version_getter(name)
        except importlib_metadata.PackageNotFoundError:
            missing.append(name)
            continue
        if installed != expected:
            mismatched.append("%s %s!=%s" % (name, installed, expected))
    return missing, mismatched


def _failure_reason(tail, code):
    for raw in reversed(tail):
        line = _strip_ansi(raw)
        if line.upper().startswith("ERROR:") or "Could not find" in line or "Read timed out" in line:
            clean = re.sub(r"https?://\S+", "<index>", line)
            clean = re.sub(r"\s+", " ", clean).strip()
            return clean[:180]
    return "pip 退出码 %d" % code


def _run_pip_streamed(cmd, env):
    """Run pip, reprinting normal lines and turning its progress bar into safe status lines.

    Returns (exit_code, tail_lines_for_failure_reason). Progress output is never
    logged raw (it carries carriage returns); final failure reasons are sanitized
    of URLs before they enter a user-facing status line.
    """
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            env=env, bufsize=0)
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    tail = collections.deque(maxlen=40)
    buf = ""
    last_emit = 0.0
    last_progress = ""

    def handle(piece):
        nonlocal last_emit, last_progress
        line = _strip_ansi(piece).strip()
        if not line:
            return
        progress = _progress_text(line)
        if progress:
            now = time.monotonic()
            done, _, total = progress.split(" ")[0].partition("/")
            complete = done == total
            if progress != last_progress and (complete or now - last_emit >= 0.4):
                status("PyMuPDF 下载进度 " + progress)
                last_emit = now
                last_progress = progress
            return
        tail.append(line)
        print(line, flush=True)

    try:
        while True:
            chunk = os.read(proc.stdout.fileno(), 4096)
            if not chunk:
                break
            buf += decoder.decode(chunk)
            parts = re.split(r"[\r\n]+", buf)
            buf = parts.pop()
            for piece in parts:
                handle(piece)
        buf += decoder.decode(b"", final=True)
        if buf.strip():
            handle(buf)
        return proc.wait(), list(tail)
    finally:
        if proc.poll() is None:
            proc.kill()


def _pip_env_offline():
    return dict(os.environ, PIP_CONFIG_FILE=os.devnull, NO_COLOR="1")


def _run_pip_offline(bundle, lock_path):
    subprocess.run([sys.executable, "-m", "pip", "--isolated", "install",
                    "--no-index", "--disable-pip-version-check", "--no-input",
                    "--only-binary=:all:", "--require-hashes", "--no-compile",
                    "--find-links", str(bundle / "wheelhouse"),
                    "-r", str(lock_path)], check=True, env=_pip_env_offline())


def _online_install_command(online_lock):
    cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
           "--no-input", "--only-binary=:all:", "--require-hashes", "--no-compile",
           "--no-deps", "--timeout", "30", "--retries", "1", "--progress-bar", "on",
           "-r", str(online_lock)]
    return cmd


def _install_online_entries(online_lines):
    missing, mismatched = online_installed_state(online_lines)
    total = len(online_lines)
    if not missing and not mismatched:
        status("PyMuPDF 系依赖已满足锁定版本（%d/%d），跳过下载。" % (total, total))
        return
    status("PyMuPDF 系依赖需要安装：缺 %d 个，版本不符 %d 个（共 %d 个锁定包）。" % (len(missing), len(mismatched), total))

    with tempfile.TemporaryDirectory(prefix="kbrag-pymupdf-lock-") as tmp:
        online_lock = Path(tmp) / "requirements-win-py312-online.lock"
        online_lock.write_text("\n".join(online_lines) + "\n", encoding="utf-8", newline="\n")
        custom_dir = (os.environ.get(PYMUPDF_WHEEL_DIR_ENV) or "").strip()
        if custom_dir:
            wheel_dir = Path(os.path.expanduser(custom_dir)).resolve()
            if not wheel_dir.is_dir():
                status("PyMuPDF 本地 wheel 目录无效（%s 不是目录）；请修正或取消该变量后重试。" % PYMUPDF_WHEEL_DIR_ENV)
                raise RuntimeError("%s is not a directory" % PYMUPDF_WHEEL_DIR_ENV)
            status("使用 KB_PYMUPDF_WHEEL_DIR 本地 wheel 目录安装 %d 个锁定包（不联网）。" % total)
            print("PyMuPDF wheel 目录：" + str(wheel_dir), flush=True)
            cmd = _online_install_command(online_lock) + ["--no-index", "--find-links", str(wheel_dir)]
            code, tail = _run_pip_streamed(cmd, dict(os.environ, NO_COLOR="1"))
            if code != 0:
                reason = _failure_reason(tail, code)
                msg = "PyMuPDF 本地 wheel 目录安装失败（%s）；请检查目录内 wheel 是否与锁定版本一致，或取消 %s 后联网安装。" % (reason, PYMUPDF_WHEEL_DIR_ENV)
                status(msg)
                raise RuntimeError(msg)
            missing, mismatched = online_installed_state(online_lines)
            if missing or mismatched:
                msg = "本地目录安装后版本校验未通过：缺 %s，不符 %s。" % (", ".join(missing) or "无", "; ".join(mismatched) or "无")
                status(msg)
                raise RuntimeError(msg)
            status("PyMuPDF 系依赖已从本地 wheel 目录安装完成（%d/%d）。" % (total, total))
            return

        cache_dir = Path(sys.prefix).parent / "pip-cache-py312"
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            cache_dir = None
        cache_args = ["--cache-dir", str(cache_dir)] if cache_dir is not None else ["--no-cache-dir"]
        candidates = []
        custom_index = (os.environ.get("KB_PYMUPDF_INDEX_URL") or "").strip().rstrip("/")
        if custom_index:
            candidates.append(("自定义镜像", custom_index))
        for label, url in ONLINE_INDEXES:
            if all(url.rstrip("/") != existing.rstrip("/") for _, existing in candidates):
                candidates.append((label, url))

        last_reason = ""
        for index, (label, url) in enumerate(candidates, 1):
            status("PyMuPDF 在线安装尝试 %d/%d：%s（8 个锁定 wheel，约 80 MB）" % (index, len(candidates), label))
            env = dict(os.environ, NO_COLOR="1")
            cmd = _online_install_command(online_lock) + cache_args + ["--index-url", url]
            code, tail = _run_pip_streamed(cmd, env)
            if code == 0:
                missing, mismatched = online_installed_state(online_lines)
                if not missing and not mismatched:
                    status("PyMuPDF 系依赖安装成功（%d/%d，来源：%s）。" % (total, total, label))
                    return
                last_reason = "pip 返回 0 但版本校验未通过（缺 %s；不符 %s）" % (", ".join(missing) or "无", "; ".join(mismatched) or "无")
            else:
                last_reason = _failure_reason(tail, code)
            if index < len(candidates):
                status("PyMuPDF 获取失败（%s：%s）；切换下一来源重试。" % (label, last_reason))
                time.sleep(1.0)
            else:
                msg = ("PyMuPDF 安装失败（%s：%s）；已尝试全部来源。此前已安装的本地依赖和模型保留，"
                       "请检查网络后重新运行安装器续装。" % (label, last_reason))
                status(msg)
                raise RuntimeError(msg)


def _install_bundled_then_pymupdf(bundle, lock_text):
    local_lines, online_lines = split_lock(lock_text)
    status("从本地 wheelhouse 安装 %d 个随包 wheel（离线，不需要网络）……" % len(local_lines))
    with tempfile.TemporaryDirectory(prefix="kbrag-local-lock-") as tmp:
        local_lock = Path(tmp) / "requirements-win-py312-local.lock"
        local_lock.write_text("\n".join(local_lines) + "\n", encoding="utf-8", newline="\n")
        _run_pip_offline(bundle, local_lock)
    status("本地 %d 个 wheel 已安装；继续处理 PyMuPDF 系依赖。" % len(local_lines))
    _install_online_entries(online_lines)


def main(bundle):
    if (sys.platform != "win32" or platform.python_implementation() != "CPython"
            or sys.version_info[:2] != (3, 12) or sys.maxsize <= 2**32
            or platform.machine().lower() not in ("amd64", "x86_64")):
        raise RuntimeError("This accelerated-install bundle requires Windows x64 and CPython 3.12 x64.")
    if sys.prefix == sys.base_prefix:
        raise RuntimeError("Accelerated-install bundle installation requires a private venv.")
    bundle = Path(bundle).resolve()
    lock_text = (HERE / LOCK_NAME).read_text(encoding="utf-8")
    family = pymupdf_wheels_in(bundle)
    if family == PYMUPDF_FAMILY:
        status("完整离线包：从本地 wheelhouse 安装全部 79 个锁定 wheel。")
        _run_pip_offline(bundle, HERE / LOCK_NAME)
    elif not family:
        _install_bundled_then_pymupdf(bundle, lock_text)
    else:
        raise RuntimeError(
            "wheelhouse 只含部分 PyMuPDF wheel（%s）。请使用加速安装版（8 个在线 wheel 都不含），"
            "或把 pymupdf / pymupdf4llm / pymupdf_layout 三个 wheel 放回 wheelhouse。" % ", ".join(sorted(family))
        )
    cache = resolve_hf_cache()
    print("Bundled model cache: " + str(cache), flush=True)
    install_models(bundle, cache)


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]).resolve())
    except Exception as exc:
        print(f"{STATUS_PREFIX} 安装失败：{exc}", file=sys.stderr)
        sys.exit(1)
