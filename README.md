# 高中数学教学工作台

用 qb 管理题库、分类和试卷，用本地工作台查找教学资料。此版本附带分类词表、空题库和通用排版模板，默认使用「日常小测」。

## 本地使用

在 Linux 或 macOS 上用 Python 3.11 及以上版本运行。Windows 用户可使用 WSL，程序的文件锁依赖 fcntl。

```bash
python3 qb --help
python3 qb bank --help
python3 workspace.py index
python3 workspace.py serve
```

浏览器访问 http://127.0.0.1:8080/ 。首次使用时没有题目或考试记录。可在配置.json 中调整资料目录。排版需另装 TeX 环境。MCP 是可选功能，依赖见 requirements-mcp.txt。

此版本不含原始教学资料、考试数据、个人部署配置或同步脚本。请将真实数据保存在本地，提交前检查 Git 暂存内容。
