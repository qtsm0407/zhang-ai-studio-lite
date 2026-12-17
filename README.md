# 高中数学教学工作台 Lite

[![Linux](https://github.com/qtsm0407/zhang-ai-studio-lite/actions/workflows/linux.yml/badge.svg)](https://github.com/qtsm0407/zhang-ai-studio-lite/actions/workflows/linux.yml)

[![MCP and Office](https://github.com/qtsm0407/zhang-ai-studio-lite/actions/workflows/integrations.yml/badge.svg)](https://github.com/qtsm0407/zhang-ai-studio-lite/actions/workflows/integrations.yml)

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
sudo useradd --system --user-group --no-create-home --home-dir /opt/studio --shell /usr/sbin/nologin studio
sudo install -d -o studio -g studio -m 755 /opt/studio
cd /opt
sudo -u studio git clone https://github.com/qtsm0407/zhang-ai-studio-lite.git /opt/studio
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

## 远程 MCP

以下命令接续上面的单机部署，在 /opt/studio 执行。已有 Git 安装先私密备份工作目录与 `/etc/studio*.env`，再执行 `sudo -u studio git -C /opt/studio pull --ff-only`。如果提示本地数据冲突，请保留数据，避免强制覆盖。MCP 和 Office 可分别启用。两项都沿用工作台的 HTTPS 域名，无需增加公网端口。

### 安装与验证

```bash
cd /opt/studio
sudo -u studio .venv/bin/python -m pip install -r requirements-mcp.txt
sudo bash server/configure-mcp.sh
sudo install -m 644 server/studio.service server/studio-mcp.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now studio-mcp
sudo systemctl restart studio
sudo systemctl is-active studio-mcp studio
```

脚本在 /etc/studio-mcp.env 生成随机令牌，权限为 600。重复执行会保留已有配置。工作台和 MCP 服务读取同一份令牌，账号密码仍保存在原来的 /etc/studio.env。若之前手工设置过 WORKSPACE_MCP_TOKEN 或 WORKSPACE_MCP_UPSTREAM，请先从旧配置中移除重复项。

在可信终端执行 `sudo grep '^QB_MCP_TOKEN=' /etc/studio-mcp.env`，仅复制等号后的值到客户端的密钥存储。令牌不要放在 URL、仓库或对话记录中。

| 客户端设置 | 值 |
|---|---|
| 传输 | Streamable HTTP |
| 地址 | `https://math.example.org/api/mcp`，替换域名 |
| 请求头 | `Authorization: Bearer <令牌>` |
| 本机上游 | `http://127.0.0.1:8081/mcp`，仅供工作台使用 |

令牌只用于 /api/mcp，直接访问工作台资料和上传接口仍需网页登录。请使用能设置 Bearer 请求头的桌面或服务端客户端。浏览器跨域访问和仅支持 OAuth 的客户端不适用。连接后列出工具，调用 `topics` 并传入 `{"chapter":1}`，空题库也应返回分类词表。默认另有 `find`、`bank_search`、`bank_show`、`bank_validate`。资料和题目内容会返回给已授权客户端，请只接入可信客户端。

也可直接运行官方 SDK 连接检查，输入令牌后会列出工具并查询第一章词表。以下地址需要替换成已配置有效 HTTPS 证书的真实域名。

```bash
cd /opt/studio
.venv/bin/python server/check_mcp.py https://math.example.org/api/mcp
```

### 授权上传

默认禁止通过 MCP 上传资料和写入题库。要允许上传，执行 `sudoedit /etc/studio-mcp.env`，把 `QB_MCP_ENABLE_UPLOAD=0` 改成 `QB_MCP_ENABLE_UPLOAD=1`，再运行 `sudo systemctl restart studio-mcp` 并让客户端重新连接。新增的 `material_upload` 支持上传和显式替换文件，单文件最大 11 MiB。题库写入由独立的 `QB_MCP_ENABLE_WRITE` 控制，建议保持 0。网页上传不受此开关影响。

更换令牌时用 `openssl rand -hex 32` 生成新值，更新环境文件并执行 `sudo systemctl restart studio-mcp studio`，同时更新客户端。返回 401 时检查 Bearer 请求头，502 时查看 `sudo journalctl -u studio-mcp -n 50`。若要完全停用，先执行 `sudo systemctl disable --now studio-mcp`，再把 /etc/studio-mcp.env 改名为 /etc/studio-mcp.env.disabled 并重启 studio。

## Office 在线预览

工作台通过本机的 Gotenberg 将 Word 和 PowerPoint 转为 PDF，原件保留。支持 DOC、DOCX、PPT、PPTX，不提供在线编辑或 Excel 预览。服务器需能拉取 Docker 镜像。已安装 Docker Engine 时跳过安装 docker.io 的一行。

```bash
cd /opt/studio
sudo apt-get install -y docker.io
sudo systemctl enable --now docker
sudo bash server/office.sh
echo WORKSPACE_CONVERTER_URL=http://127.0.0.1:3001 | sudo tee /etc/studio-office.env
sudo install -m 644 server/studio.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl restart studio
if systemctl is-active --quiet studio-mcp; then sudo systemctl restart studio-mcp; fi
```

脚本创建名为 studio-office 的容器，只绑定 127.0.0.1:3001。转换器无需访问项目目录。若已有同名容器，脚本会沿用它。要暂停预览，可运行 `sudo docker stop studio-office`，恢复时重新执行 `sudo bash server/office.sh` 并补转失败文件。只上传可信的资料，密码保护、损坏的文件及缺少的特殊字体可能导致转换失败或排版差异。

检查服务时，`curl -fsS http://127.0.0.1:3001/health` 的返回结果应包含 `"status":"up"`。

登录工作台，上传一份中文 DOCX 和一份 PPTX，点击标题检查预览。后台转换完成后，等待中的预览窗口会自动打开 PDF。幻灯片以静态页面显示。已启用 MCP 上传时，经 MCP 上传的 Office 文件也使用同一转换器。

### 已有文件与故障排查

首次启用时，可在无人上传资料时补转已有文件。以下命令也会重试失败的转换并重建资料目录。

```bash
cd /opt/studio
curl -fsS http://127.0.0.1:3001/health
sudo -u studio env WORKSPACE_CONVERTER_URL=http://127.0.0.1:3001 .venv/bin/python workspace.py convert --retry-failed
```

若提示未启用，确认 /etc/studio-office.env 已保存并重启对应服务。若转换失败，检查 `sudo docker logs --tail 40 studio-office` 和 `sudo journalctl -u studio -n 50`。预览保存在 `预览/`，原件保存在 `上传/` 或已登记的资料目录。排障时不要公开含文件名和访问凭据的日志。

## 数据与维护

- 上传文件存放在 `上传/`。题库、分类标注、考试和教学资料直接写入工作目录。更改资料后可重启服务重建索引。
- 更新前停止服务并私密备份整个工作目录和单独的环境文件。部分空索引受 Git 跟踪，写入题目后会发生变化。请勿把部署目录推回公共仓库，也不要用全新检出覆盖数据。
- 适合个人使用。只导入可信的文件和 LaTeX 内容。学生资料应保存在受限的私有目录中。
- 可选 MCP 服务需要独立安装 `requirements-mcp.txt` 中的依赖并配置令牌。Office 在线预览需要本机转换服务。默认部署未启用这两项。
- Linux 回归测试使用 `python -m unittest discover -s tests`。在独立测试副本中可运行 `bash server/test.sh` 验证登录和题库接口。
