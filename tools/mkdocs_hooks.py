"""
mkdocs 构建钩子：把仓库根目录的 AGENTS.md 嵌入文档站点。

所属阶段：S00 工程脚手架（文档站点，见 DECISIONS D007）
解决的坑：
  - AGENTS.md 必须放在仓库根目录（Agent 工具约定从根目录读取），但 mkdocs 只认 docs/ 里的文件。
  - AGENTS.md 里的链接是相对根目录写的（如 docs/PROGRESS.md），直接嵌进 docs/agents.md 会全部失效。
设计要点：
  - 只处理 agents.md 这一个页面，其他页面原样返回。
  - 用字符串替换修正链接前缀，不引入额外插件。
业界参考：
  - mkdocs 官方的 hooks 机制：https://www.mkdocs.org/user-guide/configuration/#hooks
"""

from pathlib import Path
from typing import Any

# 嵌入目标页面（相对 docs/ 的路径）
_TARGET_PAGE = "agents.md"


def on_page_markdown(markdown: str, page: Any, config: Any, files: Any) -> str:
    """mkdocs 在把每个页面的 Markdown 转成 HTML 之前调用本函数，返回值会替换页面原文。

    取舍：参数类型标成 Any，而不是 mkdocs 的具体类型，因为 mkdocs 没有提供完整的类型注解，
         这个文件也只是构建工具，不属于 harness 本体。
    """
    if page.file.src_path != _TARGET_PAGE:
        return markdown

    # config.config_file_path 是 mkdocs.yml 的路径，它所在目录就是仓库根目录。
    repo_root = Path(config.config_file_path).parent
    agents_md = (repo_root / "AGENTS.md").read_text(encoding="utf-8")

    # 坑：AGENTS.md 里写的是 "](docs/xxx.md)"，而嵌入后页面本身就在 docs/ 下，要去掉 "docs/" 前缀。
    return agents_md.replace("](docs/", "](")
