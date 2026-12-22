"""Windows 加速安装版：71 随包 wheel + 8 个 PyMuPDF 系在线 wheel。

纯静态/纯函数断言，不安装任何 wheel、不联网、不加载模型：
  · 打包脚本默认排除 PyMuPDF 及其独占依赖 8 个 wheel，其余 71 个保留；--include-pymupdf 仍可选 79；
  · 共用依赖 numpy / networkx / pyyaml / packaging 不被误排除；
  · offline_setup 的 lock 拆分与打包脚本一致，在线集合与锁逐行 hash 保留；
  · 已安装版本检测（8/8 满足则跳过；缺/不符会报告）；
  · 镜像顺序（清华镜像 -> 官方 PyPI）、重试/失败原因 sanitize、进度行解析、pip 参数；
  · 用户可见文档与宿主状态输出使用「加速安装版」口径。
"""
from __future__ import annotations

import importlib.metadata
import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

SUITE = {"id": "prebuilt_bundle", "title": "Windows 加速安装版：71 wheel + 8 个 PyMuPDF 系在线 wheel",
         "tags": ["fast"], "needs_models": False}


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run(ctx):
    build = _load("kbe_build_prebuilt_bundle", REPO / "scripts" / "build_offline_bundle.py")
    setup = _load("kbe_offline_setup_under_test", REPO / "scripts" / "lib" / "offline_setup.py")
    lock = (REPO / "scripts" / "lib" / "requirements-win-py312.lock").read_text(encoding="utf-8")

    fast = list(build.wheel_entries(lock))
    full = list(build.wheel_entries(lock, include_pymupdf=True))
    names_fast = {build.normalize_wheel_name(req.split("==", 1)[0]) for req, _ in fast}
    names_full = {build.normalize_wheel_name(req.split("==", 1)[0]) for req, _ in full}
    skipped = names_full - names_fast
    expected_online = {"pymupdf", "pymupdf4llm", "pymupdf-layout", "onnxruntime", "flatbuffers",
                       "protobuf", "psutil", "tabulate"}
    ctx.check("随包锁定 wheel = 71 个", len(fast) == 71, len(fast))
    ctx.check("完整离线模式（--include-pymupdf）仍可选 79 个 wheel", len(full) == 79, len(full))
    ctx.check("默认排除 PyMuPDF 及其独占依赖 8 个包", skipped == expected_online, sorted(skipped))
    ctx.check("共用依赖 numpy / networkx / pyyaml / packaging 留在离线包",
              {"numpy", "networkx", "pyyaml", "packaging"} <= names_fast, "")
    ctx.check("随包 wheel 选择全部带 sha256 hash（--require-hashes 不会缺行）",
              all(isinstance(h, str) and len(h) == 64 for _, h in fast), "")

    local, online = setup.split_lock(lock)
    ctx.check("offline_setup 拆分 lock：本地 71 行 / 在线 8 行", len(local) == 71 and len(online) == 8,
              {"local": len(local), "online": len(online)})
    ctx.check("offline_setup 与打包脚本排除的是同一组 8 个包",
              {setup.normalize_name(line.split("==", 1)[0]) for line in local} == names_fast
              and {setup.normalize_name(line.split("==", 1)[0]) for line in online} == skipped,
              {"online": [line.split(" ")[0] for line in online]})
    ctx.check("拆分后的每一行都保留 --hash=sha256",
              all(" --hash=sha256:" in line for line in local + online), "")
    ctx.check("ONLINE_ONLY_PACKAGES 与打包脚本 ONLINE_ONLY_PACKAGES 常量一致",
              set(build.ONLINE_ONLY_PACKAGES) == set(setup.ONLINE_ONLY_PACKAGES) == expected_online,
              sorted(setup.ONLINE_ONLY_PACKAGES))

    expected_versions = dict(setup._online_requirements(online))
    ctx.check("在线锁 8 个版本均为固定版本（含 pymupdf==2.2）",
              expected_versions.get("pymupdf") == "2.2" and expected_versions.get("onnxruntime") == "1.32.0",
              expected_versions)

    def all_ok(name):
        return expected_versions[name]

    def one_missing(name):
        if name == "pymupdf":
            raise importlib.metadata.PackageNotFoundError(name)
        return expected_versions[name]

    def one_wrong(name):
        return "0.0.0" if name == "tabulate" else expected_versions[name]

    ctx.check("8/8 已安装锁定版本 -> 无需联网（missing/mismatch 均为空）",
              setup.online_installed_state(online, version_getter=all_ok) == ([], []), "")
    ctx.check("缺 PyMuPDF -> 报告缺 1 个",
              setup.online_installed_state(online, version_getter=one_missing)[0] == ["pymupdf"], "")
    ctx.check("已装版本不符 -> 报告不符（触发重新安装）",
              "tabulate 0.0.0!=0.10.0" in setup.online_installed_state(online, version_getter=one_wrong)[1], "")

    tmp = ctx.tmpdir("prebuilt_bundle")
    wheelhouse = tmp / "wheelhouse"
    wheelhouse.mkdir(parents=True, exist_ok=True)
    ctx.check("空 wheelhouse -> 加速安装版模式（PyMuPDF 不在包内）", setup.pymupdf_wheels_in(tmp) == set(),
              setup.pymupdf_wheels_in(tmp))
    for name in ("pymupdf-2.2-cp311-abi3-win_amd64.whl", "pymupdf4llm-2.2-py3-none-any.whl",
                 "pymupdf_layout-2.2-py3-none-any.whl"):
        (wheelhouse / name).write_bytes(b"")
    ctx.check("三个 PyMuPDF wheel 都在 -> 可走旧完整离线包分支",
              setup.pymupdf_wheels_in(tmp) == set(setup.PYMUPDF_FAMILY), sorted(set(setup.pymupdf_wheels_in(tmp))))
    (wheelhouse / "pymupdf4llm-2.2-py3-none-any.whl").unlink()
    ctx.check("只放部分 PyMuPDF wheel -> 被识别为不完整（不会误称完整离线）",
              setup.pymupdf_wheels_in(tmp) == {"pymupdf", "pymupdf-layout"}, sorted(setup.pymupdf_wheels_in(tmp)))

    setup_src = (REPO / "scripts" / "lib" / "offline_setup.py").read_text(encoding="utf-8")
    cmd = setup._online_install_command("LOCK")
    ctx.check("在线 pip 命令：--no-deps + --require-hashes + --only-binary=:all: + --timeout/--retries",
              "--no-deps" in cmd and "--require-hashes" in cmd and "--only-binary=:all:" in cmd
              and "--timeout" in cmd and "--retries" in cmd and "--progress-bar" in cmd, cmd)
    ctx.check("镜像顺序：清华镜像在前，官方 PyPI 在第二",
              setup.ONLINE_INDEXES[0][0] == "清华镜像"
              and "pypi.tuna.tsinghua.edu.cn/simple" in setup.ONLINE_INDEXES[0][1]
              and setup.ONLINE_INDEXES[1][0] == "官方 PyPI"
              and "pypi.org/simple" in setup.ONLINE_INDEXES[1][1], setup.ONLINE_INDEXES)
    ctx.check("进度行解析：63.1/63.1 MB，非进度行返回空",
              setup._progress_text("---- 63.1/63.1 MB 896.4 kB/s eta 0:00:00") == "63.1/63.1 MB"
              and setup._progress_text("Collecting foo") == "", "")
    reason = setup._failure_reason(
        ["WARNING: retry", "ERROR: Could not find a version (from https://user:secret@example.invalid/simple)"], 1)
    ctx.check("失败原因可读且去掉 URL（不把凭据/链接写进前台状态）",
              reason.startswith("ERROR: Could not find") and "https://" not in reason and "<index>" in reason, reason)
    ctx.check("源实现含：已安装跳过、轮换重试、进度/失败状态、断点缓存、本地 wheel 目录",
              all(tok in setup_src for tok in ("跳过下载", "切换下一来源重试", "PyMuPDF 下载进度",
                                                 "pip-cache-py312", "KB_PYMUPDF_WHEEL_DIR", "PyMuPDF 安装失败")), "")
    ctx.check("离线本地安装使用过滤后的 lock；在线使用 8 行锁（不再用完整 79 行重解析）",
              "requirements-win-py312-local.lock" in setup_src and "requirements-win-py312-online.lock" in setup_src, "")

    build_src = (REPO / "scripts" / "build_offline_bundle.py").read_text(encoding="utf-8")
    ctx.check("打包脚本支持 --include-pymupdf、默认称加速安装版，并写 71/80MB 口径",
              "--include-pymupdf" in build_src and "Windows x64 加速安装版" in build_src
              and "71 个 wheel" in build_src and "约 80 MB" in build_src and "KB_PYMUPDF_WHEEL_DIR" in build_src, "")
    notice = (REPO / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    ctx.check("第三方清单口径：71 wheel、在线 8 个、PyMuPDF AGPL 不随加速安装版再分发",
              "**71 个 wheel**" in notice and "8 个锁定包" in notice
              and "加速安装版（默认）不再包含 PyMuPDF 及其独占依赖的 8 个 wheel" in notice, "")
    ps1 = (REPO / "scripts" / "install.ps1").read_text(encoding="utf-8-sig")
    host_src = (REPO / "npm-package" / "lib" / "index.js").read_text(encoding="utf-8")
    ctx.check("安装器与宿主：加速安装版依赖安装、[加速安装] 状态行可显示，失败原因映射同源",
              "加速安装版" in ps1 and "加速安装版依赖安装" in ps1
              and "加速安装版依赖安装" in host_src and 'line.startsWith("[加速安装]")' in host_src, "")
    quick = (REPO / "QUICKSTART.md").read_text(encoding="utf-8")
    ctx.check("快速开始：71 个随包 wheel、8 个在线约 80 MB、清华镜像/官方回退与本地目录",
              "71 个 wheel" in quick and "约 80 MB" in quick and "清华镜像" in quick
              and "官方 PyPI" in quick and "KB_PYMUPDF_WHEEL_DIR" in quick, "")
    install_doc = (REPO / "docs" / "INSTALL.md").read_text(encoding="utf-8")
    ctx.check("安装文档列出 8 个在线包与缓存续装、自定义镜像参数",
              "onnxruntime==1.32.0" in install_doc and "tabulate==0.10.0" in install_doc
              and "pip-cache-py312" in install_doc and "-Mirror <url>" in install_doc, "")
