"""Assemble a Windows x64 prebuilt/offline bundle from an npm pack tarball and verified artifacts.

Inputs in the asset directory:
  wheelhouse/        pip download --only-binary=:all: --require-hashes -r
                     scripts/lib/requirements-win-py312.lock -d wheelhouse
  models/<role>/     the files in scripts/lib/models.lock.json, by revision

No implicit downloads, home directory scans, or copying of unlisted model/cache files.

Default output is a prebuilt "加速安装版": it contains the two models and every
locked wheel EXCEPT PyMuPDF and its exclusive dependencies (pymupdf / pymupdf4llm /
pymupdf_layout / onnxruntime / flatbuffers / protobuf / psutil / tabulate; 8 wheels).
offline_setup.py installs the bundled 71 wheels from the local wheelhouse and asks
pip for only those 8 online wheels from the package index. Shared dependencies
(numpy / networkx / pyyaml / packaging) stay in the bundle. This avoids
redistributing PyMuPDF's AGPL/commercial wheel while keeping almost all of the
download and install time saving.

Pass --include-pymupdf only when PyMuPDF's license terms are cleared, to produce
the legacy fully offline bundle instead.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import tarfile
from zipfile import ZipFile, ZIP_DEFLATED, ZIP_STORED


NOTICE_NAME = "THIRD_PARTY_NOTICES.md"
REPO_NOTICE = Path(__file__).resolve().parent.parent / NOTICE_NAME
PYMUPDF_FAMILY = frozenset({"pymupdf", "pymupdf4llm", "pymupdf-layout"})
ONLINE_ONLY_PACKAGES = PYMUPDF_FAMILY | frozenset({
    "onnxruntime", "flatbuffers", "protobuf", "psutil", "tabulate",
})


def normalize_wheel_name(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def checksum(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def wheel_entries(wheels_lock, include_pymupdf=False):
    """Yield (name==version, sha256) pairs that this build mode bundles."""
    for line in wheels_lock.splitlines():
        if not line or line.startswith("#"):
            continue
        requirement, expected = line.split(" --hash=sha256:")
        package_name = requirement.split("==", 1)[0]
        if not include_pymupdf and normalize_wheel_name(package_name) in ONLINE_ONLY_PACKAGES:
            continue
        yield requirement, expected


def artifacts(root, wheels_lock, models_lock, include_pymupdf=False):
    wheels = root / "wheelhouse"
    by_hash = {checksum(f): f for f in wheels.glob("*.whl")}
    for requirement, expected in wheel_entries(wheels_lock, include_pymupdf=include_pymupdf):
        path = by_hash.get(expected)
        if not path or not path.name.startswith(requirement.replace("==", "-") + "-"):
            raise ValueError("Missing wheel or checksum mismatch: " + requirement)
        yield path
    for role, entry in models_lock.items():
        for name, expected in entry["files"].items():
            path = root / "models" / role / name
            if not path.resolve().is_relative_to(root.resolve()) or checksum(path) != expected:
                raise ValueError("Invalid model asset: " + name)
            yield path


def build(package, assets, output, notice=None, include_pymupdf=False):
    # The notice is a repository-root file and is not part of the npm package's
    # "files" allowlist by default.  Read it from the checkout; if the checkout
    # has none, fall back to a copy shipped inside the tarball (if any).
    notice_path = Path(notice) if notice is not None else REPO_NOTICE
    notice_bytes = notice_path.read_bytes() if notice_path.is_file() else None
    with tarfile.open(package, "r:gz") as npm:
        def data(name):
            return npm.extractfile("package/" + name).read()

        meta = json.loads(data("package.json"))
        version = meta["version"]
        if meta["name"] != "dsh-kb-rag" or not re.fullmatch(r"\d+\.\d+\.\d+", version):
            raise ValueError("Expected a versioned dsh-kb-rag package")
        inputs = list(artifacts(
            assets, data("scripts/lib/requirements-win-py312.lock").decode("ascii"),
            json.loads(data("scripts/lib/models.lock.json")), include_pymupdf=include_pymupdf))
        bundled_wheels = sum(1 for path in inputs if path.suffix == ".whl")
        expected_wheels = 79 if include_pymupdf else 71
        if bundled_wheels != expected_wheels:
            raise ValueError("Unexpected wheel count: %d (expected %d)" % (bundled_wheels, expected_wheels))
        with ZipFile(output, "x", compression=ZIP_DEFLATED, compresslevel=1) as bundle:
            bundle.write(package, f"dsh-kb-rag-{version}.tgz", compress_type=ZIP_STORED)
            include = {"install.cmd", "kb_engine.py", "requirements.txt", "LICENSE",
                       "scripts/install.ps1", "requirements-paper.txt"}
            wrote_notice = False
            if notice_bytes is not None:
                bundle.writestr(NOTICE_NAME, notice_bytes)
                wrote_notice = True
            for member in npm:
                name = member.name.removeprefix("package/")
                if not member.isfile() or ".." in Path(name).parts:
                    continue
                if name == NOTICE_NAME:
                    if not wrote_notice:
                        bundle.writestr(name, data(name))
                        wrote_notice = True
                    continue
                if name in include or name.startswith(("scripts/lib/", "skills/")):
                    bundle.writestr(name, data(name))
            if include_pymupdf:
                first_line = f"kb-rag {version} · Windows x64 完整离线安装包（全部 79 wheel）"
                intro = ("适用于 CPython 3.12 x64。安装器会尝试找到 DSH 自带的 Python。\n"
                         "本包包含检索依赖和两个模型，不含 DSH 应用或 Python 安装程序。\n")
                step2 = ("2. 双击 install.cmd。等待临时 PDF 通过入库、混合检索和重排验收。\n")
                license_note = "第三方组件与许可证清单见根目录 THIRD_PARTY_NOTICES.md。\n"
            else:
                first_line = f"kb-rag {version} · Windows x64 加速安装版"
                intro = ("适用于 CPython 3.12 x64。安装器会尝试找到 DSH 自带的 Python。\n"
                         "本包预置 71 个 wheel（大部分检索依赖）和两个模型，不含 DSH 应用、Python 安装程序，也不含 PyMuPDF 及其独占依赖的 8 个 wheel。\n"
                         "首次安装需要联网一次：安装器优先从国内镜像、失败切换官方 PyPI，下载 PyMuPDF 系 8 个锁定 wheel（约 80 MB）；其余 wheel 与模型均从本包读取。已安装的锁定版本会跳过。\n")
                step2 = ("2. 双击 install.cmd。安装器先装本包依赖，再只联网安装 PyMuPDF 系依赖（前台显示下载进度、失败原因与重试状态），然后校验两个模型并做临时 PDF 验收。\n"
                         "   若目标机必须完全离线：在另一台机器下载在线锁中的 8 个匹配 wheel（pymupdf==2.2、pymupdf4llm==2.2、pymupdf_layout==2.2、onnxruntime==1.32.0、flatbuffers==25.12.19、protobuf==7.36.2、psutil==7.2.2、tabulate==0.10.0），\n"
                         "   把所在目录设为环境变量 KB_PYMUPDF_WHEEL_DIR，再运行 install.cmd。\n")
                license_note = "第三方组件与许可证清单见根目录 THIRD_PARTY_NOTICES.md（本包不含 PyMuPDF 系 8 个 wheel）。\n"
            bundle.writestr("START-HERE.txt", f"""{first_line}

{intro}\
1. 把整个 ZIP 解压到较短的本地路径，保留 offline 文件夹。
{step2}\
3. 在 DSH 中确认已安装并启用匹配版本的插件，再完全退出并重开 DSH。
   dsh-kb-rag-{version}.tgz 是同版本的 DSH 插件包，可手动安装。脚本不修改桌面插件注册。
4. 新建会话，输入 /kb status。先导入一篇带文字层的 PDF，核对答案引用的段落和页码。

如果已经在 DSH 中加载此版本，也可以先把 offline 文件夹放进
<DSH_HOME>/kb-rag/ 下，输入 /kb setup 完成安装。两种方式任选其一。
失败时请检查 <DSH_HOME>/kb-rag/logs/install-summary.json，解决后重新运行。
{license_note}\
""".replace("\n", "\r\n").encode("utf-8-sig"))
            for path in inputs:
                kind = ZIP_STORED if path.suffix == ".whl" else ZIP_DEFLATED
                bundle.write(path, "offline/" + path.relative_to(assets).as_posix(), compress_type=kind)
    with ZipFile(output) as bundle:
        bad = bundle.testzip()
        if bad:
            raise ValueError("Archive verification failed: " + bad)
    print(f"{output.name}  {output.stat().st_size} bytes  SHA256 {checksum(output)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("assets", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--include-pymupdf", action="store_true",
                        help="Build the legacy fully offline bundle including PyMuPDF wheels; only with cleared license terms")
    args = parser.parse_args()
    build(args.package, args.assets, args.output, include_pymupdf=args.include_pymupdf)
