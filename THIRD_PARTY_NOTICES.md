# 第三方组件与许可证清单（THIRD_PARTY_NOTICES）

适用版本：`dsh-kb-rag@1.7.2`（引擎 `VERSION = "3.8.0"`）。清单日期：2026-12-22；加速安装版口径更新：2026-12-24。

> 本文件是**组件清单（inventory）**，不是法律意见，也不构成任何担保、合规结论或对第三方许可证的重新授权。各组件许可证以其上游原文为准；标有 `[待核对]` 的条目尚未从许可证原文核实。**公开发布、尤其再分发第三方 wheel 前，请法务/维护者逐项确认。**

## 1. kb-rag 自身

kb-rag（本仓库及其 npm 分发 `dsh-kb-rag`）以 MIT License 发布，Copyright (c) 2026 kb-rag contributors，全文见 [LICENSE](LICENSE)。本清单只覆盖随 kb-rag 一起分发、安装或下载的第三方组件；kb-rag 自身代码不因引用这些组件而改为它们的许可证。

## 2. 分发形态与范围

| 分发物 | 内置内容 | 第三方组件是否随包再分发 | 本清单中的对应范围 |
|---|---|---|---|
| npm 包 `dsh-kb-rag@1.7.2`（`npm-package/`） | kb-rag 代码、安装器、`requirements*.txt`、两份锁/元数据文件；不内置 Python 解释器、wheel 或模型权重 | 否（安装器按 `requirements*.txt` 从 PyPI 安装，模型在运行时从 Hugging Face 下载） | 仅列出依赖名称/范围与来源；`peerDependencies`（`@deepseek-ai/cordis`、`@deepseek-ai/dsh-tools`）由 DSH 宿主提供，不在本包内，未列入本清单 |
| Windows 加速安装版（由 `scripts/build_offline_bundle.py` 默认组装） | 插件 tgz、安装脚本、**71 个 wheel**（`offline/wheelhouse/`，Windows x64 / CPython 3.12，不含 PyMuPDF 及其独占依赖 8 个）、**两个 BAAI 模型**的锁定文件（`offline/models/{embed,rerank}/`）；ZIP 根另含本 notice（若构建时存在）。这 8 个锁定包（`pymupdf==2.2`、`pymupdf4llm==2.2`、`pymupdf_layout==2.2`、`onnxruntime==1.32.0`、`flatbuffers==25.12.19`、`protobuf==7.36.2`、`psutil==7.2.2`、`tabulate==0.10.0`）不在包内，由安装器按锁文件在运行时优先从国内镜像、失败切官方 PyPI 下载，或由用户用 `KB_PYMUPDF_WHEEL_DIR` 提供本地 wheel | **是，但仅 71 个 wheel 与模型权重被实体复制进 ZIP**；上述 8 个在线 wheel 不随包再分发 | 第 3 节直接依赖 + 第 4 节模型 + 第 7 节全量锁文件附录；完整离线模式 `--include-pymupdf` 才会把 79 个 wheel 全部实体复制进 ZIP，其许可风险见第 5 节 |
| kb-paper 可选依赖（`requirements-paper.txt`，默认不安装） | `PyYAML>=6.0`、`python-docx>=1.1` | 仅当用户执行 `-WithPaper` / `--with-paper` 或手动 `pip install -r requirements-paper.txt` 时安装 | 第 3 节列两包及 `lxml`。注意：`PyYAML` 已由锁文件固定在加速安装版内（6.0.4）；`python-docx`/`lxml` 不在 Windows 锁与加速安装版中 |

输入文件与真源：

- 直接依赖范围：[requirements.txt](requirements.txt)、[requirements-paper.txt](requirements-paper.txt)
- Windows x64 锁（79 个带 SHA-256 的 wheel 条目；加速安装版内置 71 个）：[scripts/lib/requirements-win-py312.lock](scripts/lib/requirements-win-py312.lock)
- 模型锁定（两个模型、revision 与逐文件 SHA-256）：[scripts/lib/models.lock.json](scripts/lib/models.lock.json)

## 3. 关键直接依赖与重要传递依赖

“锁版本”指 Windows x64 锁文件固定的版本：加速安装版内置 71 个；PyMuPDF 及其独占依赖 8 个（`pymupdf`、`pymupdf4llm`、`pymupdf_layout`、`onnxruntime`、`flatbuffers`、`protobuf`、`psutil`、`tabulate`）由安装器按同一锁文件优先从国内镜像、失败切官方 PyPI 安装，或用户用 `KB_PYMUPDF_WHEEL_DIR` 提供本地 wheel；共用依赖 `numpy` / `networkx` / `pyyaml` / `packaging` 仍随包离线。“requirements 约束”指 npm 安装路径的声明范围（实际解析版本由 pip 决定，可能高于锁版本）。许可证列优先取 PyPI JSON 的 `license_expression`，其次取 `license` 字段或 `classifier`，并注明来源。

| 组件 | requirements 约束 | Windows 锁版本 | 许可证（核对结果） | 版权/维护方与来源 | 核对状态 |
|---|---|---|---|---|---|
| **PyMuPDF**（`pymupdf`） | `PyMuPDF>=1.24` | **2.2** | **AGPL-3.0 或 Artifex 商业许可（双许可，二选一）**：`Dual Licensed - GNU AFFERO GPL 3.0 or Artifex Commercial License` | Artifex Software, Inc.；[PyPI](https://pypi.org/project/pymupdf/2.2/) · [源码](https://github.com/pymupdf/pymupdf) · [官方 License and Copyright](https://pymupdf.readthedocs.io/en/latest/about.html#license-and-copyright) | 已核实（PyPI、wheel `METADATA`/`COPYING`/`GNU_AFFERO_GPL_3.0.txt`、官方文档）。**不在加速安装版内；高风险见第 5 节** |
| `pymupdf4llm` | —（由 PyMuPDF 2.2 依赖引入） | 2.2 | `[待核对]`：空兼容包（wheel 仅 1,026 字节、3 个 dist-info 条目，无代码、无许可证元数据/文件） | Artifex 生态；[PyPI](https://pypi.org/project/pymupdf4llm/2.2/) | 已检查 wheel 内容；许可证未声明 |
| `pymupdf_layout` | —（由 PyMuPDF 2.2 依赖引入） | 2.2 | `[待核对]`：空兼容包（wheel 仅 1,043 字节、3 个 dist-info 条目，无代码、无许可证元数据/文件） | Artifex 生态；[PyPI](https://pypi.org/project/pymupdf_layout/2.2/) | 已检查 wheel 内容；许可证未声明 |
| `numpy` | `numpy>=1.24` | 2.5.5 | `BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0`（组合表达式） | NumPy Developers；[numpy.org](https://numpy.org) · [源码](https://github.com/numpy/numpy) | 已核实（PyPI `license_expression`） |
| `faiss-cpu`（`faiss_cpu`） | `faiss-cpu>=1.8` | 1.16.1 | `MIT`（PyPI `license_expression`；本机 1.15.0 同） | Meta AI Research；[faiss](https://github.com/facebookresearch/faiss) | 已核实（PyPI + 本机 1.15.0 元数据） |
| `sentence-transformers`（`sentence_transformers`） | `sentence-transformers>=3.0` | 6.3.0 | `Apache-2.0` | Nils Reimers、Tom Aarsen / Hugging Face；[SBERT](https://www.SBERT.net) · [源码](https://github.com/huggingface/sentence-transformers/) | 已核实（PyPI + 本机 5.7.0 元数据） |
| `torch` | —（`sentence-transformers` 传递依赖） | 2.15.0 | `Apache-2.0 AND Apache-2.0 WITH LLVM-exception AND BSD-2-Clause AND BSD-3-Clause AND BSL-1.0 AND ISC AND MIT AND Zlib`（组合表达式） | PyTorch Team；[pytorch.org](https://pytorch.org) · [源码](https://github.com/pytorch/pytorch) | 已核实（PyPI `license_expression`；本机 2.14.1+cu130 为同族组合表达式） |
| `transformers` | —（传递依赖） | 5.26.0 | `Apache-2.0`（PyPI `license`：`Apache 2.0 License`） | The Hugging Face team 及贡献者；[源码](https://github.com/huggingface/transformers) | 已核实（PyPI；本机 5.15.0 同） |
| `huggingface_hub` | —（传递依赖） | 2.6.0 | `Apache-2.0` | Hugging Face, Inc.；[源码](https://github.com/huggingface/huggingface_hub) | 已核实（PyPI；本机 1.27.0 同） |
| `tokenizers` | —（传递依赖） | 0.23.3 | `Apache-2.0`（PyPI classifier：Apache Software License） | Hugging Face；[源码](https://github.com/huggingface/tokenizers) | 已核实（PyPI；本机 0.22.2 classifier 相同） |
| `safetensors` | —（传递依赖） | 0.8.0 | `Apache-2.0`（PyPI classifier：Apache Software License） | Hugging Face；[源码](https://github.com/huggingface/safetensors) | 已核实（PyPI；本机 0.8.0 同版本同 classifier） |
| `Pillow`（`pillow`） | `Pillow>=10` | 13.0.0 | `MIT-CMU`（SPDX；PyPI `license_expression`） | Jeffrey A. Clark 等 Pillow 贡献者；[python-pillow.org](https://python-pillow.org) · [源码](https://github.com/python-pillow/Pillow) | 已核实（PyPI 13.0.0；本机 10.4.0 元数据写作 `HPND`，同属 PIL 历史许可族） |
| `mcp` | `mcp>=1.2.0,<2` | 1.30.0 | `MIT` | Model Context Protocol（Linux Foundation 项目）；PyPI author：Anthropic, PBC.；[源码](https://github.com/modelcontextprotocol/python-sdk) | 已核实（PyPI 1.30.0 `MIT` + MIT classifier；本机 2.1.1 同为 MIT） |
| `PyYAML`（`pyyaml`） | 可选 `PyYAML>=6.0`；Windows 锁亦包含（传递依赖） | 6.0.4 | `MIT` | Kirill Simonov；[pyyaml.org](https://pyyaml.org/) · [源码](https://github.com/yaml/pyyaml) | 已核实（PyPI；本机 6.0.1 为 MIT） |
| `python-docx`（`python_docx`） | 可选 `python-docx>=1.1` | 不在 Windows 锁/加速安装版内（按需安装） | `MIT` | Steve Canny；[源码](https://github.com/python-openxml/python-docx) | 已核实（PyPI 当前 1.2.0 `MIT` + MIT classifier；本机 1.2.0 同） |
| `lxml` | —（`python-docx` 传递依赖） | 不在 Windows 锁/加速安装版内（按需安装） | `BSD-3-Clause` | lxml dev team；[lxml.de](https://lxml.de/) · [源码](https://github.com/lxml/lxml) | 已核实（PyPI 当前 6.2.1 `BSD-3-Clause`；本机 5.2.1 / 6.1.3 同） |
| `onnxruntime` | —（PyMuPDF 2.2 独占依赖） | 1.32.0 | `MIT` | Microsoft Corporation；[onnxruntime.ai](https://onnxruntime.ai) · [源码](https://github.com/microsoft/onnxruntime) | 已核实（PyPI + 本机 1.31.1 MIT）；**不在加速安装版内，随 PyMuPDF 在线安装** |
| `scikit-learn`（`scikit_learn`） | —（`sentence-transformers` 传递依赖） | 1.9.1 | `BSD-3-Clause` | scikit-learn developers；[scikit-learn.org](https://scikit-learn.org) | 已核实（PyPI `license_expression`；本机 1.5.1 为 BSD classifier） |
| `scipy` | —（传递依赖） | 1.18.1 | `BSD-3-Clause`（PyPI `license` 字段为 BSD 三条款全文；classifier：BSD License） | SciPy Developers；[scipy.org](https://scipy.org/) · [源码](https://github.com/scipy/scipy) | 已核实（PyPI；本机 1.13.1 为 BSD classifier） |
| `certifi` | —（`huggingface_hub`/`httpx` 传递依赖） | 2026.10.23 | `MPL-2.0` | Kenneth Reitz；[源码](https://github.com/certifi/python-certifi) | 已核实（PyPI `license` + MPL classifier）。**弱 copyleft，需复核，见第 5 节** |
| `tqdm` | —（传递依赖） | 4.70.1 | `MPL-2.0 AND MIT` | tqdm developers；[源码](https://github.com/tqdm/tqdm) | 已核实（PyPI `license`）。**MPL-2.0 部分需复核，见第 5 节** |
| `regex` | —（传递依赖） | 2026.12.2 | `Apache-2.0 AND CNRI-Python` | Matthew Barnett；[源码](https://github.com/mrabarnett/mrab-regex) | 已核实（PyPI `license_expression`） |
| `packaging` | —（传递依赖） | 26.4 | `Apache-2.0 OR BSD-2-Clause` | PyPA；[源码](https://github.com/pypa/packaging) | 已核实（PyPI `license_expression`） |
| `typing_extensions` | —（传递依赖） | 4.16.0 | `PSF-2.0` | Python Software Foundation；[源码](https://github.com/python/typing_extensions) | 已核实（PyPI `license_expression`） |

其余 57 个锁定 wheel 的版本、许可证与来源见第 6 节全量附录。许可证全文未随本文件附带：请以对应版本上游仓库 / 发行包内的 `LICENSE`、`COPYING`、`*.dist-info/licenses/` 为准。

## 4. 模型（随 Windows 加速安装版再分发）

| 模型 | 用途 | 锁定 revision | 加速安装版包含的文件（`models.lock.json`） | 许可证 | 版权/来源与核对依据 |
|---|---|---|---|---|---|
| **BAAI/bge-small-zh-v1.5** | 嵌入（embedding） | `7999e1d3359715c523056ef9478215996d62a620` | 10 个：`config.json`、`config_sentence_transformers.json`、`model.safetensors`、`modules.json`、`sentence_bert_config.json`、`special_tokens_map.json`、`tokenizer.json`、`tokenizer_config.json`、`vocab.txt`、`1_Pooling/config.json` | **MIT** | 北京智源人工智能研究院（BAAI）/ FlagEmbedding；[模型卡（锁定 revision）](https://huggingface.co/BAAI/bge-small-zh-v1.5/blob/7999e1d3359715c523056ef9478215996d62a620/README.md) · [FlagEmbedding MIT LICENSE](https://github.com/FlagOpen/FlagEmbedding/blob/master/LICENSE)。依据：HF 模型卡 YAML `license: mit`，正文“FlagEmbedding is licensed under the MIT License… The released models can be used for commercial purposes free of charge.”；HF API 2026-12-22 返回 `sha` = 上述 revision 且 `cardData.license = "mit"`；本机 HF 缓存同一 revision 的 `README.md` 也以 `license: mit` 开头 |
| **BAAI/bge-reranker-base** | 重排（reranker） | `2cfc18c9415c912f9d8155881c133215df768a70` | 6 个：`config.json`、`model.safetensors`、`special_tokens_map.json`、`tokenizer.json`、`tokenizer_config.json`、`sentencepiece.bpe.model` | **MIT** | 北京智源人工智能研究院（BAAI）/ FlagEmbedding；[模型卡（锁定 revision）](https://huggingface.co/BAAI/bge-reranker-base/blob/2cfc18c9415c912f9d8155881c133215df768a70/README.md) · [FlagEmbedding MIT LICENSE](https://github.com/FlagOpen/FlagEmbedding/blob/master/LICENSE)。依据：HF API 2026-12-22 返回 `sha` = 上述 revision 且 `cardData.license = "mit"`；按锁定 revision 读取的 `README.md` 含 `license: mit` 与同一段 MIT 声明；本机缓存同一 revision 但没有 README，故以 HF 原始文件为准 |

说明：

- 预置安装器 `scripts/lib/offline_setup.py` 只复制 `models.lock.json` 列出的文件（并逐个校验 SHA-256），**模型卡 `README.md` 与独立 `LICENSE` 文件不在加速安装版内**；两模型仓库也没有单独的 `LICENSE` 文件（按锁定 revision 请求返回 404），许可证声明位于模型卡 README。若需在加速安装版内附带许可证文本，应从锁定 revision 的模型卡/FlagEmbedding LICENSE 另行取用并纳入构建。
- 两模型的权重文件较大（本机同 revision 缓存：embed `model.safetensors` 95,827,648 字节；rerank `model.safetensors` 1,112,206,140 字节；加速安装版逐文件 SHA-256 以 `models.lock.json` 为准）。
- 用户通过环境变量替换的自定义模型不在本清单范围，需用户自行确认其许可证。

## 5. 高风险与需人工确认事项

> **加速安装版（默认）不再包含 PyMuPDF 及其独占依赖的 8 个 wheel。** 安装器按锁文件从 Python 包索引安装 `pymupdf==2.2` 等，或由用户用 `KB_PYMUPDF_WHEEL_DIR` 提供。若另行制作或发布含 PyMuPDF wheel 的完整离线包（`scripts/build_offline_bundle.py --include-pymupdf`），仍需先完成法务确认、取得 Artifex 商业许可或替换为许可证合适的 PDF 组件。

1. **PyMuPDF（`pymupdf==2.2`）——强 copyleft / 双许可（最高优先级）**
   - PyPI 2.2 元数据 `License`：`Dual Licensed - GNU AFFERO GPL 3.0 or Artifex Commercial License`；`pymupdf-2.2-cp311-abi3-win_amd64.whl`（63,054,304 字节）内的 `pymupdf-2.2.dist-info/COPYING` 即此句，并附 `licenses/GNU_AFFERO_GPL_3.0.txt`（34,520 字节）。
   - 官方文档 <https://pymupdf.readthedocs.io/en/latest/about.html#license-and-copyright> 写明 PyMuPDF 与 MuPDF 同时以开源 AGPL 和商业许可提供，无法满足 AGPL 要求时应联系 Artifex 获取商业许可（Copyright © 2015-2026 Artifex）。
   - 旧的完整离线包（`--include-pymupdf`）会直接再分发该 wheel，并作为安装后实际执行 PDF 解析/渲染的组件；AGPL 的源码提供、许可证保留、网络交互相关义务是否被触发、由谁承担，**必须由维护者/法务确认**。默认加速安装版不包含这些 wheel，用户从官方发行源或本地 wheel 目录取得；本清单不构成法律意见，其他 bundled wheel 的义务仍需履行。可选处置：取得 Artifex 商业许可；或替换 PDF 解析组件；或取得明确的法律意见后再构建完整离线包。
   - kb-rag 自身的 MIT 许可不会覆盖或替代 PyMuPDF 的许可证。
2. **PyMuPDF 2.2 附带的两个空兼容包（`pymupdf4llm==2.2`、`pymupdf_layout==2.2`）**：wheel 为 1,026 / 1,043 字节的纯元数据空包（`METADATA` 描述为 “empty package … avoid a pip bug”），无代码、无许可证声明与许可证文件，PyPI 也无 license 字段/classifier。其许可证归属标为 `[待核对]`，应与 PyMuPDF 的上游条款一并确认。
3. **MPL-2.0（文件级弱 copyleft）**：`certifi==2026.10.23`（`MPL-2.0`）与 `tqdm==4.70.1`（`MPL-2.0 AND MIT`）。随加速安装版再分发时通常需保留许可证/版权声明，并对 MPL 覆盖的文件履行可获取源码要求；具体以 MPL-2.0 原文与法务判断为准，建议在发布前确认。
4. **组合许可证 / 内嵌第三方组件**：`numpy`、`torch`、`regex` 等带多项组合表达式；二进制 wheel 往往还内置原生库与其许可证（例如 PyMuPDF 内含 MuPDF，其他 wheel 也可能内置 OpenBLAS、压缩/图像库或运行时组件）。本次只核对了 PyPI/本机元数据**并实际解包检查了 PyMuPDF 的三个 wheel**，**没有逐个解包审计随包的 71 个 wheel 内的所有第三方原生组件**（`[待核对]`）。随加速安装版再分发前应保留各 wheel 内 `*.dist-info/licenses/` 与 `COPYING` 等许可证文本，必要时逐包复核。
5. **元数据歧义（已在附录按原文标注）**：`colorama`、`jinja2`（PyPI classifier 仅写 `BSD License`）、`mpmath`、`sympy`（`license: BSD`）、`scipy`（`license` 为 BSD 三条款全文）、`pywin32`（`PSF`）等未给出 SPDX 表达式；附录保留元数据原词，具体条款以各上游 `LICENSE` 原文为准（`[待核对]`：精确 SPDX 标识）。

## 6. 核对方法、已核实/待核对与本机对照

### 6.1 来源与方法（2026-12-22）

- **锁文件**：`scripts/lib/requirements-win-py312.lock` 共 79 个 `name==version --hash=sha256:…` 条目；`scripts/lib/models.lock.json` 共 2 个模型、16 个文件哈希。
- **PyPI JSON API**：对 79 个锁版本逐一请求 `https://pypi.org/pypi/<name>/<version>/json`，79/79 成功；取 `license`、`license_expression`、`classifiers`（License 类）、`project_urls`、`author` 等字段。附录按锁文件顺序列出，每行 `包名` 链接到对应 PyPI 版本页，`上游` 取自元数据中的 Source/Repository/Homepage。
- **本机 `importlib.metadata`（仅作交叉核对，不是加速安装版版本）**：本机默认 `python`（Anaconda 发行版，CPython 3.12.7）安装了 79 个锁包中的 73 个，但只有 11 个版本与锁一致；DSH 自带运行时 Python 3.12.14 仅命中 3 个。因此第 3 节“锁版本”的许可证一律以**该锁定版本的 PyPI 元数据**为准，本机版本只用于观察许可证写法是否延续。典型对照：PyMuPDF 1.28.2（同样写明 AGPL/商业双许可）对 2.2；numpy 1.26.4 对 2.5.5；faiss-cpu 1.15.0 对 1.16.1；sentence-transformers 5.7.0 对 6.3.0；torch 2.14.1+cu130 对 2.15.0；transformers 5.15.0 对 5.26.0；huggingface-hub 1.27.0 对 2.6.0；tokenizers 0.22.2 对 0.23.3；safetensors 0.8.0（同版本）；Pillow 10.4.0（`HPND`）对 13.0.0（`MIT-CMU`）；mcp 2.1.1（`MIT`）对 1.30.0（`MIT`）；PyYAML 6.0.1（`MIT`）对 6.0.4（`MIT`）；python-docx 1.2.0（`MIT`，锁外可选）；lxml 5.2.1/6.1.3（`BSD-3-Clause`，锁外可选；PyPI 当前 6.2.1 同为 BSD-3-Clause）。
- **wheel 实查**：下载 `pymupdf==2.2` 的 `cp311-abi3-win_amd64` wheel 与 `pymupdf4llm==2.2`、`pymupdf_layout==2.2` 的 pure-python wheel 到临时目录，读取 `METADATA`、`COPYING`、`licenses/` 与文件列表（未写入仓库，未安装）。
- **模型**：对两个模型请求 Hugging Face API（`/api/models/{id}`），核对返回的 `sha` 与锁文件 revision 一致、`cardData.license=mit`；读取锁定 revision 的原始 `README.md`；本机 HF 缓存 `refs/main` 与锁一致，embed 缓存的 README 含 `license: mit`。GitHub license API 因未认证限流（HTTP 403）**未用于**本次核对；`pymupdf` 官方文档页作为许可证声明补充来源。
- **未做的事**：未逐一下载/解包 79 个 wheel；未获取每个上游仓库的 LICENSE 全文；未做法律意见判断。这些不改变“这是 inventory 而非法律意见”的定位。

### 6.2 待核对（`[待核对]`）汇总

- `pymupdf4llm==2.2`、`pymupdf_layout==2.2`：许可证未声明（空兼容包）。
- 随包的 71 个 wheel 内**可能内嵌的原生第三方组件**及其许可证文本：本次未逐包解包核对。
- 元数据未给 SPDX 精确标识的条目：`colorama`、`jinja2`（BSD classifier）、`mpmath`、`sympy`（`BSD`）、`pywin32`（`PSF`）、`scipy`（BSD 三条款全文）、`flatbuffers`（`Apache 2.0`）等；附录原样保留元数据措辞。
- 上游 LICENSE 全文/版权行未逐项摘录；版权列给出的是元数据维护方或公开项目名，具体版权声明以各上游 LICENSE 为准。
- npm 路径按 `requirements*.txt` 动态解析的版本可能高于锁版本，其许可证随新版本变化，本清单不保证覆盖未来解析到的版本。

### 6.3 发布前检查建议

- 公开发布 npm 包 / 加速安装版前：确认是否把本文件纳入对应分发包（npm 主包目前未列入 `files`，源码归档/加速安装版根目录会附带）；加速安装版不含 PyMuPDF 及其独占依赖的 8 个 wheel；若要发布含 PyMuPDF 的完整离线包，先确认其许可证处置已获批准。
- 再分发前：加速安装版请保留各 bundled wheel 的许可证文件与模型卡许可证文本，并按第 5 节复核其余组件的义务；仅完整离线包需要处理随包再分发 PyMuPDF wheel 的问题。运行 `python tools/check_third_party_notices.py` 校验本文件与锁文件一致（若该工具存在）。

## 7. 全量附录：Windows x64 锁 79 个 wheel（加速安装版内置 71 个，PyMuPDF 及其独占依赖 8 个由用户安装）

以下为 `scripts/lib/requirements-win-py312.lock` 的全量条目，按锁文件顺序；版本即锁文件精确版本，许可证列取自该版本 PyPI JSON 元数据（2026-12-22 查询），`上游` 取自元数据项目链接。未给出 SPDX 表达式的条目保留元数据原始措辞或标注 `[待核对]`。

| # | 包（链接到 PyPI 版本页） | 锁定版本 | 许可证（PyPI 元数据） | 上游 |
|---|---|---|---|---|
| 1 | [annotated_doc](https://pypi.org/project/annotated_doc/0.0.7/) | 0.0.7 | MIT | [上游](https://github.com/fastapi/annotated-doc) |
| 2 | [annotated_types](https://pypi.org/project/annotated_types/0.8.0/) | 0.8.0 | MIT | [上游](https://github.com/annotated-types/annotated-types) |
| 3 | [anyio](https://pypi.org/project/anyio/4.16.0/) | 4.16.0 | MIT | [上游](https://github.com/agronholm/anyio) |
| 4 | [attrs](https://pypi.org/project/attrs/26.1.0/) | 26.1.0 | MIT | [上游](https://github.com/python-attrs/attrs) |
| 5 | [certifi](https://pypi.org/project/certifi/2026.10.23/) | 2026.10.23 | MPL-2.0 | [上游](https://github.com/certifi/python-certifi) |
| 6 | [cffi](https://pypi.org/project/cffi/2.1.1/) | 2.1.1 | MIT-0 | [上游](https://github.com/python-cffi/cffi) |
| 7 | [click](https://pypi.org/project/click/8.5.1/) | 8.5.1 | BSD-3-Clause | [上游](https://github.com/pallets/click/) |
| 8 | [cloudpickle](https://pypi.org/project/cloudpickle/3.1.3/) | 3.1.3 | BSD-3-Clause | [上游](https://github.com/cloudpipe/cloudpickle) |
| 9 | [colorama](https://pypi.org/project/colorama/0.4.6/) | 0.4.6 | BSD（classifier：BSD License） | [上游](https://github.com/tartley/colorama) |
| 10 | [cryptography](https://pypi.org/project/cryptography/50.0.2/) | 50.0.2 | Apache-2.0 OR BSD-3-Clause | [上游](https://github.com/pyca/cryptography/) |
| 11 | [faiss_cpu](https://pypi.org/project/faiss_cpu/1.16.1/) | 1.16.1 | MIT | [上游](https://github.com/facebookresearch/faiss) |
| 12 | [filelock](https://pypi.org/project/filelock/4.3.3/) | 4.3.3 | MIT | [上游](https://github.com/tox-dev/filelock) |
| 13 | [flatbuffers](https://pypi.org/project/flatbuffers/25.12.19/) | 25.12.19 | Apache 2.0 | [上游](https://github.com/google/flatbuffers) |
| 14 | [fsspec](https://pypi.org/project/fsspec/2026.9.0/) | 2026.9.0 | BSD-3-Clause | [上游](https://github.com/fsspec/filesystem_spec) |
| 15 | [h11](https://pypi.org/project/h11/0.16.0/) | 0.16.0 | MIT | [上游](https://github.com/python-hyper/h11) |
| 16 | [hf_xet](https://pypi.org/project/hf_xet/1.8.0/) | 1.8.0 | Apache-2.0 | [上游](https://github.com/huggingface/xet-core.git) |
| 17 | [httpcore](https://pypi.org/project/httpcore/1.0.9/) | 1.0.9 | BSD-3-Clause | [上游](https://github.com/encode/httpcore) |
| 18 | [httpcore2](https://pypi.org/project/httpcore2/2.18.0/) | 2.18.0 | BSD-3-Clause | [上游](https://github.com/pydantic/httpx2/blob/main/src/httpcore2) |
| 19 | [httpx](https://pypi.org/project/httpx/0.28.1/) | 0.28.1 | BSD-3-Clause | [上游](https://github.com/encode/httpx) |
| 20 | [httpx2](https://pypi.org/project/httpx2/2.18.0/) | 2.18.0 | BSD-3-Clause | [上游](https://github.com/pydantic/httpx2) |
| 21 | [httpx_sse](https://pypi.org/project/httpx_sse/0.4.3/) | 0.4.3 | MIT | [上游](https://github.com/florimondmanca/httpx-sse) |
| 22 | [huggingface_hub](https://pypi.org/project/huggingface_hub/2.6.0/) | 2.6.0 | Apache-2.0 | [上游](https://github.com/huggingface/huggingface_hub) |
| 23 | [idna](https://pypi.org/project/idna/3.20/) | 3.20 | BSD-3-Clause | [上游](https://github.com/kjd/idna) |
| 24 | [jinja2](https://pypi.org/project/jinja2/3.1.6/) | 3.1.6 | BSD（classifier：BSD License） | [上游](https://github.com/pallets/jinja/) |
| 25 | [joblib](https://pypi.org/project/joblib/1.6.0/) | 1.6.0 | BSD-3-Clause | [上游](https://github.com/joblib/joblib) |
| 26 | [jsonschema](https://pypi.org/project/jsonschema/4.26.0/) | 4.26.0 | MIT | [上游](https://github.com/python-jsonschema/jsonschema) |
| 27 | [jsonschema_specifications](https://pypi.org/project/jsonschema_specifications/2025.9.1/) | 2025.9.1 | MIT | [上游](https://github.com/python-jsonschema/jsonschema-specifications) |
| 28 | [kernels](https://pypi.org/project/kernels/0.19.1/) | 0.19.1 | Apache-2.0 | [上游](https://github.com/huggingface/kernels) |
| 29 | [markdown_it_py](https://pypi.org/project/markdown_it_py/4.3.0/) | 4.3.0 | MIT（classifier：MIT License） | [上游](https://github.com/executablebooks/markdown-it-py) |
| 30 | [markupsafe](https://pypi.org/project/markupsafe/3.0.4/) | 3.0.4 | BSD-3-Clause | [上游](https://github.com/pallets/markupsafe/) |
| 31 | [mcp](https://pypi.org/project/mcp/1.30.0/) | 1.30.0 | MIT | [上游](https://github.com/modelcontextprotocol/python-sdk) |
| 32 | [mdurl](https://pypi.org/project/mdurl/0.1.2/) | 0.1.2 | MIT（classifier：MIT License） | [上游](https://github.com/executablebooks/mdurl) |
| 33 | [mpmath](https://pypi.org/project/mpmath/1.3.0/) | 1.3.0 | BSD | [上游](https://github.com/fredrik-johansson/mpmath) |
| 34 | [narwhals](https://pypi.org/project/narwhals/2.30.0/) | 2.30.0 | MIT | [上游](https://github.com/narwhals-dev/narwhals) |
| 35 | [networkx](https://pypi.org/project/networkx/3.7/) | 3.7 | BSD-3-Clause | [上游](https://github.com/networkx/networkx) |
| 36 | [numpy](https://pypi.org/project/numpy/2.5.5/) | 2.5.5 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | [上游](https://github.com/numpy/numpy) |
| 37 | [onnxruntime](https://pypi.org/project/onnxruntime/1.32.0/) | 1.32.0 | MIT License | [上游](https://onnxruntime.ai) |
| 38 | [packaging](https://pypi.org/project/packaging/26.4/) | 26.4 | Apache-2.0 OR BSD-2-Clause | [上游](https://github.com/pypa/packaging) |
| 39 | [pillow](https://pypi.org/project/pillow/13.0.0/) | 13.0.0 | MIT-CMU | [上游](https://github.com/python-pillow/Pillow) |
| 40 | [protobuf](https://pypi.org/project/protobuf/7.36.2/) | 7.36.2 | 3-Clause BSD License | [上游](https://developers.google.com/protocol-buffers/) |
| 41 | [psutil](https://pypi.org/project/psutil/7.2.2/) | 7.2.2 | BSD-3-Clause | [上游](https://github.com/giampaolo/psutil) |
| 42 | [pycparser](https://pypi.org/project/pycparser/3.12/) | 3.12 | BSD-3-Clause | [上游](https://github.com/eliben/pycparser) |
| 43 | [pydantic](https://pypi.org/project/pydantic/2.14.3/) | 2.14.3 | MIT | [上游](https://github.com/pydantic/pydantic) |
| 44 | [pydantic_core](https://pypi.org/project/pydantic_core/2.50.4/) | 2.50.4 | MIT | [上游](https://github.com/pydantic/pydantic/tree/main/pydantic-core) |
| 45 | [pydantic_settings](https://pypi.org/project/pydantic_settings/2.16.3/) | 2.16.3 | MIT | [上游](https://github.com/pydantic/pydantic-settings) |
| 46 | [pygments](https://pypi.org/project/pygments/2.21.0/) | 2.21.0 | BSD-2-Clause | [上游](https://github.com/pygments/pygments) |
| 47 | [pyjwt](https://pypi.org/project/pyjwt/2.15.1/) | 2.15.1 | MIT | [上游](https://github.com/jpadilla/pyjwt) |
| 48 | [pymupdf](https://pypi.org/project/pymupdf/2.2/) | 2.2 | Dual Licensed - GNU AFFERO GPL 3.0 or Artifex Commercial License | [上游](https://github.com/pymupdf/pymupdf) |
| 49 | [pymupdf4llm](https://pypi.org/project/pymupdf4llm/2.2/) | 2.2 | [待核对]（空兼容包，无许可证元数据） | — |
| 50 | [pymupdf_layout](https://pypi.org/project/pymupdf_layout/2.2/) | 2.2 | [待核对]（空兼容包，无许可证元数据） | — |
| 51 | [python_dotenv](https://pypi.org/project/python_dotenv/1.2.4/) | 1.2.4 | BSD-3-Clause | [上游](https://github.com/theskumar/python-dotenv) |
| 52 | [python_multipart](https://pypi.org/project/python_multipart/0.0.34/) | 0.0.34 | Apache-2.0 | [上游](https://github.com/Kludex/python-multipart) |
| 53 | [pywin32](https://pypi.org/project/pywin32/312/) | 312 | PSF | [上游](https://github.com/mhammond/pywin32) |
| 54 | [pyyaml](https://pypi.org/project/pyyaml/6.0.4/) | 6.0.4 | MIT | [上游](https://github.com/yaml/pyyaml) |
| 55 | [referencing](https://pypi.org/project/referencing/0.37.0/) | 0.37.0 | MIT | [上游](https://github.com/python-jsonschema/referencing) |
| 56 | [regex](https://pypi.org/project/regex/2026.12.2/) | 2026.12.2 | Apache-2.0 AND CNRI-Python | [上游](https://github.com/mrabarnett/mrab-regex) |
| 57 | [rich](https://pypi.org/project/rich/15.0.0/) | 15.0.0 | MIT | [上游](https://github.com/Textualize/rich) |
| 58 | [rpds_py](https://pypi.org/project/rpds_py/2026.9.1/) | 2026.9.1 | MIT | [上游](https://github.com/crate-py/rpds) |
| 59 | [safetensors](https://pypi.org/project/safetensors/0.8.0/) | 0.8.0 | Apache-2.0（classifier：Apache Software License） | [上游](https://github.com/huggingface/safetensors) |
| 60 | [scikit_learn](https://pypi.org/project/scikit_learn/1.9.1/) | 1.9.1 | BSD-3-Clause | [上游](https://github.com/scikit-learn/scikit-learn) |
| 61 | [scipy](https://pypi.org/project/scipy/1.18.1/) | 1.18.1 | BSD-3-Clause（PyPI license 文本） | [上游](https://github.com/scipy/scipy) |
| 62 | [sentence_transformers](https://pypi.org/project/sentence_transformers/6.3.0/) | 6.3.0 | Apache-2.0 | [上游](https://github.com/huggingface/sentence-transformers/) |
| 63 | [setuptools](https://pypi.org/project/setuptools/84.2.1/) | 84.2.1 | MIT | [上游](https://github.com/pypa/setuptools) |
| 64 | [shellingham](https://pypi.org/project/shellingham/1.5.4/) | 1.5.4 | ISC License | [上游](https://github.com/sarugaku/shellingham) |
| 65 | [sse_starlette](https://pypi.org/project/sse_starlette/3.7.0/) | 3.7.0 | BSD-3-Clause | [上游](https://github.com/sysid/sse-starlette) |
| 66 | [starlette](https://pypi.org/project/starlette/1.10.0/) | 1.10.0 | BSD-3-Clause | [上游](https://github.com/Kludex/starlette) |
| 67 | [sympy](https://pypi.org/project/sympy/1.14.0/) | 1.14.0 | BSD | [上游](https://github.com/sympy/sympy) |
| 68 | [tabulate](https://pypi.org/project/tabulate/0.10.0/) | 0.10.0 | MIT | [上游](https://github.com/astanin/python-tabulate) |
| 69 | [threadpoolctl](https://pypi.org/project/threadpoolctl/3.8.0/) | 3.8.0 | BSD-3-Clause | [上游](https://github.com/joblib/threadpoolctl) |
| 70 | [tokenizers](https://pypi.org/project/tokenizers/0.23.3/) | 0.23.3 | Apache-2.0（classifier：Apache Software License） | [上游](https://github.com/huggingface/tokenizers) |
| 71 | [tomlkit](https://pypi.org/project/tomlkit/0.15.3/) | 0.15.3 | MIT | [上游](https://github.com/python-poetry/tomlkit) |
| 72 | [torch](https://pypi.org/project/torch/2.15.0/) | 2.15.0 | Apache-2.0 AND Apache-2.0 WITH LLVM-exception AND BSD-2-Clause AND BSD-3-Clause AND BSL-1.0 AND ISC AND MIT AND Zlib | [上游](https://github.com/pytorch/pytorch) |
| 73 | [tqdm](https://pypi.org/project/tqdm/4.70.1/) | 4.70.1 | MPL-2.0 AND MIT | [上游](https://github.com/tqdm/tqdm) |
| 74 | [transformers](https://pypi.org/project/transformers/5.26.0/) | 5.26.0 | Apache 2.0 License | [上游](https://github.com/huggingface/transformers) |
| 75 | [truststore](https://pypi.org/project/truststore/0.10.5/) | 0.10.5 | MIT | [上游](https://github.com/sethmlarson/truststore) |
| 76 | [typer](https://pypi.org/project/typer/0.29.3/) | 0.29.3 | MIT | [上游](https://github.com/fastapi/typer) |
| 77 | [typing_extensions](https://pypi.org/project/typing_extensions/4.16.0/) | 4.16.0 | PSF-2.0 | [上游](https://github.com/python/typing_extensions) |
| 78 | [typing_inspection](https://pypi.org/project/typing_inspection/0.4.5/) | 0.4.5 | MIT | [上游](https://github.com/pydantic/typing-inspection) |
| 79 | [uvicorn](https://pypi.org/project/uvicorn/0.54.0/) | 0.54.0 | BSD-3-Clause | [上游](https://github.com/Kludex/uvicorn) |
