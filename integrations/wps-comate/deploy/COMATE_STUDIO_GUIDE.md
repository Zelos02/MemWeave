# 从合成演示到 Comate Studio 组织专家

这套部署文件独立于根目录部署。以下步骤供发布负责人在获准开通后执行。M1 仅验证离线配置和本地模拟，不包含公网部署、凭证录入、专家发布或实拍。界面路径及试用参数按赛题任务书整理，操作前以组织权限、平台实际页面和大赛通知为准。

## 1. 准备香港 ECS 并核验访问边界

按赛程在 2027 年 1 月底至 2 月初再开通中国香港 2核2G ECS，覆盖 3 月 21 日截止和 3 月 31 日前专家线上评审。参照 [.env.comate.example](.env.comate.example) 核实试用、流量、地域及域名要求。开通前设预算告警，核对续费和公网流量计费。

1. 在独立主机安装 Docker 与 Compose，准备已核验的应用和 Caddy 镜像。将本目录的公开模板和构建文件复制到主机专用部署目录。域名解析指向该主机，安全组只对外开放 TCP 80、443。管理通道单独限制来源。不要开放 8000。
2. 将示例环境模板复制成部署目录外的 `../comate.conf`，替换为自己控制的完整域名，不填协议或路径。将 MEMWEAVE_IMAGE 固定到审核过的镜像摘要。保持 local，Caddy 经 80/443 自动申请证书，证书与 SQLite 分卷持久化。应用只读根文件系统，数据卷需允许镜像内 UID 10001 写入。
3. 将令牌样本复制到独立受限目录。为三种角色分别生成独立的至少 32 字节随机值，保留三个唯一 id 和 upc-campus 限定。占位符全部拒绝认证。设置 MEMWEAVE_TOKENS_HOST_FILE 指向新文件，确保仅部署管理员与容器 UID 10001 可读。不要启用旧式全局密钥，也不要把凭证放进配置截图、客户端共享 JSON、文档或技能包。连接器只配 write，审计用 read，admin 留在运维侧。

在部署目录中检查并启动已准备好的镜像。单文件保持默认 local 模式，未指定预设时走 BM25，提供零构建的 `local-fast` 体验。

```sh
docker compose --env-file ../comate.conf -f docker-compose.comate.yml config --quiet
docker compose --env-file ../comate.conf -f docker-compose.comate.yml up -d --pull never --no-build
docker compose --env-file ../comate.conf -f docker-compose.comate.yml ps
```

先看 memweave 为 healthy，再从独立客户端确认 HTTPS 证书链和主机名有效。用受控 API 客户端的加密凭证栏填 Bearer Token，关闭请求头日志和录屏。下表的相对路径都基于该 HTTPS 域名。

|检查|预期|
|---|---|
|GET /readyz 和 /healthz|200，就绪检查中数据库正常|
|GET /metrics、GET /|分别为 403、404|
|无凭证 POST /mcp|401|
|read 凭证调用 tools/list 和同租户资源读取|200，能读取授权范围内的资源|
|read 凭证调用写工具|403，不能持久化|
|write 凭证在 upc-campus 的空白合成任务中写入并回读|成功，核对 result.isError 为 false、版本和来源|
|在同一请求中仅将 tenant_id 改为未授权值|403，拒绝跨租户|

可将下方 JSON 作为 POST /mcp 的请求体，设置 Content-Type 为 application/json。HTTP MCP 使用单次请求。不要向其他租户写探测数据。

```json
{"jsonrpc":"2.0","id":1,"method":"resources/read","params":{"uri":"memweave://scopes/upc-campus/demo-user/jinshan-cup-2026/campus-demo-1/task/state"}}
```

若收到 502，先检查应用健康和只读令牌文件的读取权限。401 检查凭证是否仍为示例值，403 复核角色与租户。核对失败应停止发布。共享 write 凭证只能隔离租户，不能鉴别每位评委。租户内只放合成数据，按评委分配任务；需要强用户隔离时分开部署并分配凭证。

## 可选升级 `local-hybrid`（CPU E5 离线语义检索）

评委侧 0 安装模型。香港 2核2G ECS 负责检索，E5 INT8 ONNX 与分词器共约 135 MB，仅挂载到应用容器。按约 300–450 MB RSS 为推理预留内存，另为系统、Docker、代理、应用和并发请求留余量。这些是规划估算，需在目标主机用 `docker stats --no-stream` 复核。纯 `.zip` 沙盒限 80 MB，始终用标准库账本降级演示，不能打包模型或宣称执行过向量检索。

### 准备并核验缓存

先确认模型许可、预算、CPU 和依赖兼容性。以下外部传输、下载和镜像构建均须由获准的发布负责人另行执行。两种准备方法任选其一，缓存根为 `/srv/memweave/models`。

1. **上传已验文件**。在服务器给部署用户预建 `/srv/memweave/models/intfloat/multilingual-e5-small`，仅允许管理员写。在本地缓存根运行下列命令，将 `hk-ecs` 换成已核验的 SSH 别名。确认第一行的 `cached` 为 true 再上传。

   ```sh
   memweave model status --model e5 --cache-dir . --json
   scp intfloat/multilingual-e5-small/model_qint8_avx512_vnni.onnx intfloat/multilingual-e5-small/tokenizer.json hk-ecs:/srv/memweave/models/intfloat/multilingual-e5-small/
   ```

2. **授权后在主机下载**。使用与镜像版本一致的 MemWeave CLI 运行 `memweave model download e5 --yes --cache-dir /srv/memweave/models`。下载需要网络，服务运行时不依赖模型下载。

无论来源，在服务器复核固定 SHA-256。两项均须显示 OK。文件或摘要不符就停止升级。确保容器 UID/GID 10001 可遍历目录并读取文件，例如目录属组 10001、权限 0750，文件属组 10001、权限 0640。只读挂载会覆盖镜像内目录的属主和权限。

```sh
(
  cd /srv/memweave/models/intfloat/multilingual-e5-small || exit 1
  sha256sum --check <<'HASHES'
dd476dd0c2514e9b9be83aeb3853fac0763e0bdf4a71645407587d77c48a2d88  model_qint8_avx512_vnni.onnx
0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39  tokenizer.json
HASHES
)
```

### 叠加、实测与回退

在 `../comate.conf` 启用模板末尾三项，将 `MEMWEAVE_MODELS_HOST_DIR` 指向上面的缓存根。主机目录必须已存在，叠加文件禁止自动创建。保持 `MEMWEAVE_MODE=local`，线程数从 2 开始。真实令牌文件使用绝对路径，和运行配置、模型、数据库一起放在构建上下文之外。部署目录只保留公开模板和构建文件。确认基础镜像已固定摘要，派生镜像名与其不同。保留当前 Compose 项目名和数据卷，停写并完成可恢复备份后再切换。

先检查合并配置，在获准访问依赖源的构建环境中构建一次。派生镜像沿用原入口、健康检查和非 root 用户。可在受控环境预构建并按摘要交付主机，跳过主机构建。下列命令分步执行，任一步异常都应停止。

```sh
docker compose -f docker-compose.comate.yml -f docker-compose.comate.hybrid.yml --env-file ../comate.conf config --quiet
docker compose -f docker-compose.comate.yml -f docker-compose.comate.hybrid.yml --env-file ../comate.conf build memweave
docker compose -f docker-compose.comate.yml -f docker-compose.comate.hybrid.yml --env-file ../comate.conf run --rm --no-deps --pull never memweave model status --model e5 --cache-dir /models --json
```

确认 `ready` 为 true，四项依赖可用，两个文件均通过校验。容器内 `MEMWEAVE_LOCAL_PRESET=local-hybrid`、`MEMWEAVE_LOCAL_EMBED_CACHE_DIR=/models`，模型只读。继续执行双文件启动并复核状态。

```sh
docker compose -f docker-compose.comate.yml -f docker-compose.comate.hybrid.yml --env-file ../comate.conf up -d --pull never --no-build
docker compose -f docker-compose.comate.yml -f docker-compose.comate.hybrid.yml --env-file ../comate.conf ps
docker stats --no-stream
```

重复第 1 节的权限检查。在独立合成任务中写入新记录，用不同措辞召回，核对检索诊断是否实际使用向量以及来源是否一致。仅凭 healthy 不能判定语义检索生效，也不能假定旧记录已有向量。若内存不足、依赖缺失或检索降级，暂停写入，按第 1 节的单文件命令切回基础镜像并再次验证，不要删除数据卷。

## 2. 建立连接

登录 [Comate Studio](https://comate.wps.cn/studio)，选择参赛组织，再打开「连接指南」。

1. **创建连接模板（API / MCP）**。优先选 MCP，使用 HTTPS 域名加 `/mcp`，按客户端要求选择 HTTP 并测试发现 tools/list。若仅有 API 模板，则单独定义 POST `/api/v1/context/relations` 及其作用域和 query 参数。API 模板只提供已定义接口，不能假定它能发现资源和提示词。
2. **创建连接凭证（Bearer Token）**。绑定模板，填写专属 write 凭证的令牌值。核对平台是否自动添加 Bearer 前缀，防止重复。避免将 admin 提供给专家。
3. **创建连接器**。选择同一模板和凭证，取名 memweave。仅允许参赛组织使用。用合成作用域重复读、越权拒绝和确认后写入。记录脱敏结果，不保存敏感请求头。

## 3. 分开验证技能包和桌面连接

在「技能管理」上传 `memweave-wps-comate-skill.zip`（平台限额 80 MB，本项目要求小于 1 MB），核对顶层 SKILL.md 与 scripts、references 目录。用未挂载连接器的测试会话运行三个推荐提问，确认展示 embedded_fallback、两处冲突、三处冲突和两项追问。若无 Python 执行权限，改在本地解压复验并披露限制。

桌面 WPS Comate EDU 按 [接入说明](../README.md) 将片段手动合并到 `~/.wpscomate/agent/mcp.json`，重载后确认发现 memweave。云端不能使用桌面回环地址。分别记下服务端和离线样本的任务范围，切换时禁止自动同步。

## 4. 发布组织专家

进入「数字员工 → 组织专家 → 新建专家」，粘贴[专家人设、开场白和三条提问](../references/expert_persona_and_sop.md)。挂载技能包和已验证的连接器，预览时确认默认先访问真实服务。另用无连接的测试副本演示离线流程。发布前按通知核对 **可见范围：指定范围—选择组委会**。请组委会范围内的测试账户复查可见性，并确认范围外无法使用。权限配置不可用时暂缓发布。

## 5. 10 分钟录屏脚本

录制 1920×1080、1080P MP4，建议 30 fps、视频约 3.4 Mbps、音频 128 kbps，留出容器开销，最终检查文件 ≤ 300 MB。

|时间|操作和口述|屏幕核验点|
|---|---|---|
|00:00–00:45|展示赛题、四元组和合成数据声明|隐藏通知、账户、域名和凭证|
|00:45–02:00|挂载连接器，查看当前任务和只读资源|工具发现和实际模式|
|02:00–04:00|差旅报销案例，展示预算变化与材料要求|现行 1500、拟报 2200、两处冲突|
|04:00–06:00|切到项目任务，用历史查预算并核验来源|2600 超限、北京出差、纯离线冲突|
|06:00–07:00|在新任务只问报销流程|先问身份、校区|
|07:00–08:15|确认变更，再提交一次旧版本|版本增加、拒绝审计、现值未被覆盖|
|08:15–09:15|无连接会话运行随包演示并展示 WPS 批注草稿|embedded_fallback 和逐字证据|
|09:15–10:00|检查可见范围并总结局限|仅组委会、未同步、无敏感内容|

赛前逐项确认域名证书、就绪状态、租户拒绝、上传包摘要、离线重放、演示数据库可恢复、评委访问范围和视频时长大小。评审结束后撤销连接器凭证，核对保留期限，回收临时资源及付费实例。
