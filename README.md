# 高中数学教学工作台 Lite

[![Linux](https://github.com/qtsm0407/zhang-ai-studio-lite/actions/workflows/linux.yml/badge.svg)](https://github.com/qtsm0407/zhang-ai-studio-lite/actions/workflows/linux.yml)

单用户自托管工作台，支持教学资料上传和检索、题库分类、考试分析和 LaTeX 排版。附带数学分类词表、通用模板和空索引。首次打开时题库和考试列表为空，可先上传自己的资料。

## 本地试用

使用 Linux 或 macOS，推荐 Python 3.12。Windows 请在 WSL 中运行。下面的命令在项目根目录执行。

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python qb --help
python workspace.py serve
```

打开 http://127.0.0.1:8080/ 。默认仅本机访问，未配置账号时没有登录保护。首次启动自动生成资料目录和搜索索引。命令行可运行 `python qb bank --help`、`python qb ingest --help` 和 `python qb exam --help` 查看工作流程。

## 部署到 Ubuntu 24.04

以下以全新服务器为例。使用有 sudo 权限的普通用户。先将自己的域名解析到服务器，开放 80 和 443，保持 8080 仅本机可访问。已有网站时将下面的 Caddy 站点块合并到原配置中。

### 安装工作台

```bash
sudo apt-get update
sudo apt-get install -y git python3-venv openssl curl caddy
sudo useradd --system --create-home --home-dir /opt/studio --shell /usr/sbin/nologin studio
sudo -u studio git clone https://github.com/qtsm0407/zhang-ai-studio-lite.git /opt/studio
sudo chmod 755 /opt/studio
cd /opt/studio
sudo -u studio python3 -m venv .venv
sudo -u studio .venv/bin/python -m pip install -r requirements.txt
sudo -u studio mkdir -p 上传 教学资料 私有资料/学情/{考卷,学情档案,收件箱}
sudo chmod 700 教学资料 私有资料 上传
sudo -u studio .venv/bin/python workspace.py index
```

要使用 PDF 排版，再安装以下软件。仅浏览和上传资料时可以跳过。

```bash
sudo apt-get install -y --no-install-recommends texlive-xetex texlive-lang-chinese texlive-latex-extra
sudo -u studio .venv/bin/python qb doctor
```

### 设置登录与开机启动

将下面的 `math.example.org` 换成自己的域名。登录用户名为 `teacher`。密码随机生成，请保存到密码管理器。再次运行会重置密码。

```bash
DOMAIN=math.example.org
sudo install -m 600 /dev/null /etc/studio.env
printf 'WORKSPACE_USER=teacher\nWORKSPACE_PASSWORD=%s\nWORKSPACE_ALLOWED_HOSTS=%s\n' "$(openssl rand -hex 24)" "$DOMAIN" | sudo tee /etc/studio.env >/dev/null
sudo grep '^WORKSPACE_PASSWORD=' /etc/studio.env
sudo install -m 644 server/studio.service /etc/systemd/system/studio.service
sudo systemctl daemon-reload
sudo systemctl enable --now studio
curl --retry 10 --retry-connrefused --retry-delay 1 -fsS http://127.0.0.1:8080/api/health
```

### 启用 HTTPS

在同一终端执行一次，将站点追加到 Caddy 配置。若已有同域名站点，直接在原站点中配置反向代理。

```bash
printf '\n%s {\n    reverse_proxy 127.0.0.1:8080\n}\n' "$DOMAIN" | sudo tee -a /etc/caddy/Caddyfile
sudo caddy validate --config /etc/caddy/Caddyfile
sudo systemctl enable --now caddy
sudo systemctl reload caddy
```

打开自己的 HTTPS 域名，确认出现登录页。登录后上传一份 Markdown 讲义，刷新后检查资料是否还在。登录失败时核对域名与 `WORKSPACE_ALLOWED_HOSTS`，代理须保留 Host 并传递 X-Forwarded-Proto。启动失败时查看 `sudo journalctl -u studio -n 60`。

## 数据与维护

- 上传文件存放在 `上传/`。题库、分类标注、考试和教学资料直接写入工作目录。更改资料后可重启服务重建索引。
- 更新前停止服务并私密备份整个工作目录和单独的环境文件。部分空索引受 Git 跟踪，写入题目后会发生变化。请勿把部署目录推回公共仓库，也不要用全新检出覆盖数据。
- 适合个人使用。只导入可信的文件和 LaTeX 内容。学生资料应保存在受限的私有目录中。
- 可选 MCP 服务需要独立安装 `requirements-mcp.txt` 中的依赖并配置令牌。Office 在线预览需要另配转换服务。默认部署未启用这两项，也不含私人课件、题源及原站同步脚本。
- Linux 回归测试使用 `python -m unittest discover -s tests`。在独立测试副本中可运行 `bash server/test.sh` 验证登录和题库接口。
