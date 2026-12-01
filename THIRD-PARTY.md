# 第三方运行时

Windows x64 便携版包含 Python Software Foundation 发布的 CPython 3.14.10 Windows embeddable package。许可及第三方声明见包内 `runtime/LICENSE.txt`。

上游发行信息见 [Python 3.14.10 发布页](https://www.python.org/downloads/release/python-31410/)。嵌入包的原始 SHA-256 为 `90905e64a840557d8c1bc4f5b74db3d7ee85e3ffb217611cac1c7813acea4159`。

包中仅调整 `runtime/python314._pth` 以加入应用目录。Python 二进制和许可文件来自原始嵌入包。
