# Third-party model notices · 第三方模型声明

[Setup](../README_EN.md) · [本地预设与缓存](LOCAL_PRESETS.md) · [Runtime manifest](../src/memweave/local_embed.py)

MemWeave is distributed under Apache-2.0. The optional model artifacts are distributed separately. The Python package contains no weights. Runtime inference uses cached files only. Model preparation requires explicit authorization or a local source directory.

## Sources and licenses

| Model | Upstream and export | Pinned revision | License |
| --- | --- | --- | --- |
| E5 small, 384 dimensions, ~135 MB | [intfloat/multilingual-e5-small](https://huggingface.co/intfloat/multilingual-e5-small) | [`614241f622f53c4eeff9890bdc4f31cfecc418b3`](https://huggingface.co/intfloat/multilingual-e5-small/tree/614241f622f53c4eeff9890bdc4f31cfecc418b3) | MIT |
| BGE-M3, 1,024 dimensions, ~585 MB | [BAAI/bge-m3](https://huggingface.co/BAAI/bge-m3), ONNX export by [Xenova](https://huggingface.co/Xenova/bge-m3) | [`4de13258303883538bd53b696b452bf8099f0858`](https://huggingface.co/Xenova/bge-m3/tree/4de13258303883538bd53b696b452bf8099f0858) | MIT |

The E5 files come from the pinned intfloat repository. Both BGE files come from the pinned Xenova export and are cached under `BAAI/bge-m3`. Attribution and copyright remain with the respective upstream authors. Before mirroring or redistributing, check the notices at those revisions, carry forward the original copyright and permission notices, and retain additional notices for any included components. The table below identifies expected files and does not establish that a release has been published.

## Expected GitHub Release assets for `models-v1`

The release filename is a transport name. When preparing the local cache, the CLI places the original filename directly inside the model folder. It verifies the complete bytes of each file against the runtime manifest regardless of source. The two `tokenizer.json` files are different.

| Model | Release asset | Upstream path | SHA-256 |
| --- | --- | --- | --- |
| E5 | `e5-small-model_qint8_avx512_vnni.onnx` | `onnx/model_qint8_avx512_vnni.onnx` | `dd476dd0c2514e9b9be83aeb3853fac0763e0bdf4a71645407587d77c48a2d88` |
| E5 | `e5-small-tokenizer.json` | `tokenizer.json` | `0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39` |
| BGE-M3 | `bge-m3-model_int8.onnx` | `onnx/model_int8.onnx` | `a206e10e995aa2a833924bcd725ba5dd6c3425cd34bac3cf2b5677cd2a1c51d6` |
| BGE-M3 | `bge-m3-tokenizer.json` | `tokenizer.json` | `6710678b12670bc442b99edc952c4d996ae309a7020c1fa0096dd245c2faf790` |

发布前按固定提交核对权重、分词器与原始版权声明，保留上游许可及第三方通知。文件改名不改变内容。若本地校验失败，请停止分发并核对来源。仓库的 Apache-2.0 许可仅适用于本项目相应代码。

## MIT License terms

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
